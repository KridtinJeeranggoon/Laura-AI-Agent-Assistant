"""
google_services.py — Google Calendar & Tasks integration for Laura
"""

import os
import datetime
import logging
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/tasks",
]
TOKEN_FILE  = "token.json"
CREDS_FILE  = os.getenv("GOOGLE_CREDENTIALS_FILE", "google_credentials.json")

# ---------------------------------------------------------
# Auth — รองรับทั้ง Service Account (HF/server) และ OAuth (local dev)
# ---------------------------------------------------------
def _get_credentials() -> Credentials:
    """
    Priority:
    1. Service Account JSON (GOOGLE_SERVICE_ACCOUNT_FILE) — ใช้บน server/HF ไม่ต้อง browser
    2. OAuth token cache (token.json)                      — ใช้ local dev ครั้งแรก
    3. OAuth flow                                          — local dev เปิด browser
    """
    # 1. Service Account — เหมาะสำหรับ production / HF Spaces
    sa_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    if sa_file and os.path.exists(sa_file):
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(
            sa_file, scopes=SCOPES
        )
        logger.info("[GAuth] Using Service Account")
        return creds

    # 2. OAuth token cache (local dev หลังจาก authorize ครั้งแรก)
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if creds and creds.valid:
            return creds
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_FILE, "w") as f:
                f.write(creds.to_json())
            return creds

    # 3. OAuth browser flow — local dev เท่านั้น
    if not os.path.exists(CREDS_FILE):
        raise FileNotFoundError(
            "ไม่พบ Google credentials\n"
            "Production: ตั้ง GOOGLE_SERVICE_ACCOUNT_FILE\n"
            "Local dev: วาง google_credentials.json แล้วรันครั้งแรก"
        )
    flow  = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
    creds = flow.run_local_server(port=0)
    with open(TOKEN_FILE, "w") as f:
        f.write(creds.to_json())
    logger.info("[GAuth] OAuth flow complete — token saved")
    return creds

def _cal_service():
    return build("calendar", "v3", credentials=_get_credentials(), cache_discovery=False)

def _tasks_service():
    return build("tasks", "v1", credentials=_get_credentials(), cache_discovery=False)

# ---------------------------------------------------------
# Calendar Tools
# ---------------------------------------------------------
def sync_schedule_to_google_calendar(title: str, appointment_time: str, duration_minutes: int = 60) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายต้องการซิงค์นัดหมายไปที่ Google Calendar
    title: ชื่อนัดหมาย
    appointment_time: เวลา YYYY-MM-DD HH:MM:SS
    duration_minutes: ระยะเวลา (default 60 นาที)
    หมายเหตุ: Laura DB scheduler จะแจ้งเตือน — GCal ทำ popup/email reminder เพิ่มเติม
    """
    logger.info(f"[GCal] Syncing: {title} at {appointment_time}")
    try:
        service  = _cal_service()
        dt_start = datetime.datetime.strptime(appointment_time, "%Y-%m-%d %H:%M:%S")
        dt_end   = dt_start + datetime.timedelta(minutes=duration_minutes)
        tz       = os.getenv("TIMEZONE", "Asia/Bangkok")

        # เช็ค duplicate — หา event ชื่อเดียวกันในช่วงเวลาใกล้เคียง (±1 ชั่วโมง)
        window_start = (dt_start - datetime.timedelta(hours=1)).isoformat() + "+07:00"
        window_end   = (dt_start + datetime.timedelta(hours=1)).isoformat() + "+07:00"
        existing = service.events().list(
            calendarId="primary", timeMin=window_start, timeMax=window_end,
            singleEvents=True, q=title
        ).execute().get("items", [])

        dup = next((e for e in existing if title.lower() in e.get("summary","").lower()), None)
        if dup:
            link = dup.get("htmlLink","")
            return f"⚠️ มี '{title}' ใน Google Calendar อยู่แล้วค่ะ ไม่ได้เพิ่มซ้ำ\n{link}"

        event = {
            "summary": title,
            "start":   {"dateTime": dt_start.isoformat(), "timeZone": tz},
            "end":     {"dateTime": dt_end.isoformat(),   "timeZone": tz},
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": 10},
                    {"method": "email", "minutes": 30},
                ],
            },
        }
        created = service.events().insert(calendarId="primary", body=event).execute()
        link = created.get("htmlLink", "")
        return f"ซิงค์ '{title}' ไป Google Calendar เรียบร้อยแล้วค่ะ 📅\n{link}"
    except HttpError as e:
        logger.error(f"[GCal] HttpError: {e}")
        return f"เกิดข้อผิดพลาด Google Calendar ค่ะ ({e})"
    except Exception as e:
        logger.error(f"[GCal] Error: {e}")
        return f"เชื่อมต่อ Google Calendar ไม่ได้ค่ะ ({e})"

def get_today_google_calendar_events(days_ahead: int = 7) -> list[dict]:
    """ดึง events จาก Google Calendar ช่วง days_ahead วันข้างหน้า (default 7 วัน)"""
    try:
        service   = _cal_service()
        now       = datetime.datetime.now()
        time_min  = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat() + "+07:00"
        time_max  = (now + datetime.timedelta(days=days_ahead)).replace(
            hour=23, minute=59, second=59, microsecond=0
        ).isoformat() + "+07:00"

        result = service.events().list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            orderBy="startTime",
        ).execute()
        out = []
        for e in result.get("items", []):
            start = e["start"].get("dateTime", e["start"].get("date", ""))
            out.append({
                "id":    e.get("id", ""),
                "title": e.get("summary", "(ไม่มีชื่อ)"),
                "start": start,
            })
        return out
    except Exception as e:
        logger.error(f"[GCal] get_events error: {e}")
        return []

# ---------------------------------------------------------
# Tasks Tools
# ---------------------------------------------------------
def _get_or_create_tasklist(service, name: str = "Laura Tasks") -> str:
    """หาหรือสร้าง Tasklist ชื่อ 'Laura Tasks'"""
    lists = service.tasklists().list().execute().get("items", [])
    for tl in lists:
        if tl["title"] == name:
            return tl["id"]
    created = service.tasklists().insert(body={"title": name}).execute()
    return created["id"]

def add_google_task(title: str, due_date: Optional[str] = None, notes: str = "") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งให้จด to-do, รายการงาน, หรืองานที่ต้องทำ
    title: ชื่องาน
    due_date: วันกำหนดส่ง (YYYY-MM-DD) — ไม่จำเป็น
    notes: รายละเอียดเพิ่มเติม
    """
    logger.info(f"[GTasks] Add task: {title}")
    try:
        service  = _tasks_service()
        list_id  = _get_or_create_tasklist(service)
        existing = service.tasks().list(
            tasklist=list_id, showCompleted=False
        ).execute().get("items", [])

        # เช็ค duplicate — fuzzy match
        dup = next(
            (t for t in existing if title.lower() in t.get("title","").lower()
             or t.get("title","").lower() in title.lower()),
            None
        )
        if dup:
            return (
                f"⚠️ มีงาน '{dup['title']}' อยู่แล้วค่ะ ไม่ได้เพิ่มซ้ำ\n"
                f"ถ้าต้องการเขียนทับ บอกลอร่าให้ complete งานเก่าก่อนแล้วค่อยเพิ่มใหม่นะคะ"
            )

        task_body: dict = {"title": title, "notes": notes}
        if due_date:
            task_body["due"] = f"{due_date}T00:00:00.000Z"

        created = service.tasks().insert(tasklist=list_id, body=task_body).execute()
        due_str = f" (ครบกำหนด {due_date})" if due_date else ""
        return f"เพิ่มงาน '{title}'{due_str} ใน Google Tasks เรียบร้อยแล้วค่ะ ✅ [ID:{created.get('id','')}]"
    except Exception as e:
        logger.error(f"[GTasks] Error: {e}")
        return f"เกิดข้อผิดพลาด Google Tasks ค่ะ ({e})"

def get_pending_google_tasks() -> list[dict]:
    """ดึง tasks ที่ยังไม่เสร็จทั้งหมด (internal — สำหรับ Daily Briefing)"""
    try:
        service = _tasks_service()
        list_id = _get_or_create_tasklist(service)
        result  = service.tasks().list(
            tasklist=list_id, showCompleted=False, showHidden=False
        ).execute()
        tasks = result.get("items", [])
        return [
            {
                "title": t.get("title", "(ไม่มีชื่อ)"),
                "due":   t.get("due", ""),
                "notes": t.get("notes", ""),
            }
            for t in tasks
        ]
    except Exception as e:
        logger.error(f"[GTasks] get pending error: {e}")
        return []

def complete_google_task(title: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายบอกว่างานเสร็จแล้ว หรือ mark as done หรือสั่งลบงานออกจาก task list
    title: ชื่องาน หรือคำที่เจ้านายพูดถึง — ระบบ fuzzy match ให้
    """
    logger.info(f"[GTasks] Complete task: {title}")
    try:
        service  = _tasks_service()
        list_id  = _get_or_create_tasklist(service)
        all_tasks = service.tasks().list(tasklist=list_id, showCompleted=False).execute().get("items", [])

        if not all_tasks:
            return "ไม่มีงานค้างในระบบเลยค่ะ"

        keyword = title.lower().strip()
        matched = [t for t in all_tasks
                   if keyword in t.get("title","").lower()
                   or t.get("title","").lower() in keyword]

        if not matched:
            names = ", ".join(f"'{t.get('title','')}'" for t in all_tasks[:5])
            return f"ไม่พบงานที่ตรงกับ '{title}' ค่ะ\nงานที่มี: {names}"

        done = []
        for t in matched:
            service.tasks().patch(
                tasklist=list_id, task=t["id"], body={"status": "completed"}
            ).execute()
            done.append(t["title"])

        # verify: เช็คว่า task หายจาก pending list แล้ว
        remaining = service.tasks().list(tasklist=list_id, showCompleted=False).execute().get("items", [])
        still_there = [t for t in remaining if t["id"] in {m["id"] for m in matched}]
        if still_there:
            return f"⚠️ mark ไม่สมบูรณ์ค่ะ ยังเหลือ {len(still_there)} รายการ"

        return f"เสร็จแล้วค่ะ ✅ mark งาน: {', '.join(done)}"
    except Exception as e:
        logger.error(f"[GTasks] complete error: {e}")
        return f"เกิดข้อผิดพลาดค่ะ ({e})"

def delete_google_task(title: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งลบงานออกจาก Google Tasks (ไม่ใช่แค่ mark done)
    title: ชื่องานที่ต้องการลบถาวร
    """
    logger.info(f"[GTasks] Delete task: {title}")
    try:
        service   = _tasks_service()
        list_id   = _get_or_create_tasklist(service)
        all_tasks = service.tasks().list(tasklist=list_id, showCompleted=False).execute().get("items", [])
        keyword   = title.lower().strip()
        matched   = [t for t in all_tasks
                     if keyword in t.get("title","").lower()
                     or t.get("title","").lower() in keyword]
        if not matched:
            names = ", ".join(f"'{t.get('title','')}'" for t in all_tasks[:5])
            return f"ไม่พบงาน '{title}' ค่ะ\nที่มี: {names}"
        deleted = []
        for t in matched:
            service.tasks().delete(tasklist=list_id, task=t["id"]).execute()
            deleted.append(t["title"])
        return f"ลบงานออกแล้วค่ะ: {', '.join(deleted)} 🗑️"
    except Exception as e:
        logger.error(f"[GTasks] delete error: {e}")
        return f"เกิดข้อผิดพลาดค่ะ ({e})"