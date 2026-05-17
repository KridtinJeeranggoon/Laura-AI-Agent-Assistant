"""
Laura AI Agent - Production Grade
เลขาส่วนตัว AI สำหรับ Data & AI Engineer
"""

import os
import datetime
import psycopg2
import psycopg2.extras
import google.generativeai as genai
from dotenv import load_dotenv
import boto3
import logging
from typing import Optional
from twilio.rest import Client as TwilioClient

from rag_engine import search_knowledge_base
from google_services import (
    sync_schedule_to_google_calendar,
    add_google_task,
    complete_google_task,
)
from briefing import (log_experiment, get_recent_experiments, _get_ai_news_gemini, _get_economy_news_gemini,
                       compare_experiments, set_experiment_baseline, export_experiments_csv)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

genai.configure(api_key=os.getenv("GEMINI_API_KEY"))

chat_sessions: dict = {}
_last_msg_time: dict = {}          # user_id → timestamp of last message
_RATE_LIMIT_SECONDS = 2            # ป้องกัน double-send ใน 2 วินาที

# ---------------------------------------------------------
# DB helpers (internal — ไม่ expose ให้ Gemini เรียกตรง)
# ---------------------------------------------------------
def _get_conn():
    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        database=os.getenv("POSTGRES_DB", "ai_agent_db"),
        user=os.getenv("POSTGRES_USER", "ai_admin"),
        password=os.getenv("POSTGRES_PASSWORD", "xpUs20!;%@QCCEf_qc"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        connect_timeout=5,
    )

def _exec(sql: str, params: tuple = (), fetch: str = "none"):
    """Run a single SQL statement. fetch = 'one' | 'all' | 'none' (returns rowcount)"""
    conn = _get_conn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            if fetch == "one":
                result = cur.fetchone()
            elif fetch == "all":
                result = cur.fetchall()
            else:
                result = cur.rowcount
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

# ---------------------------------------------------------
# Tool: get_schedules_db
# ---------------------------------------------------------
def get_schedules_db() -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายถามว่ามีนัดอะไรบ้าง ต้องการดูตารางงาน หรือจะลบนัดแต่จำชื่อไม่ได้
    รวมข้อมูลจากทุกแหล่ง: Laura DB + Google Calendar + Google Tasks
    """
    logger.info("[Tool] get_schedules_db")
    sections = []

    # 1. Laura DB schedules
    try:
        rows = _exec(
            "SELECT id, title, appointment_time, notify_type FROM schedules ORDER BY appointment_time ASC",
            fetch="all",
        )
        if rows:
            lines = ["📅 นัดหมายใน Laura (DB):"]
            for r in rows:
                icon = "📞" if r["notify_type"] == "call" else "📩" if r["notify_type"] == "both" else "💬"
                t = r["appointment_time"]
                time_str = t.strftime("%d/%m/%Y %H:%M") if hasattr(t, "strftime") else str(t)
                lines.append(f"  • [ID:{r['id']}] {r['title']} — {time_str} {icon}")
            sections.append("\n".join(lines))
        else:
            sections.append("📅 ไม่มีนัดหมายใน Laura DB")
    except Exception as e:
        logger.error(f"get_schedules_db DB error: {e}")
        sections.append(f"📅 Laura DB: ดึงไม่ได้ ({e})")

    # 2. Google Calendar — วันนี้ถึง 7 วันข้างหน้า
    try:
        from google_services import get_today_google_calendar_events
        events = get_today_google_calendar_events()
        if events:
            lines = ["\n🗓️ Google Calendar (7 วันข้างหน้า):"]
            for e in events:
                lines.append(f"  • {e['start'][:16].replace('T',' ')} — {e['title']}")
            sections.append("\n".join(lines))
        else:
            sections.append("\n🗓️ Google Calendar: ไม่มีกิจกรรมใน 7 วันข้างหน้า")
    except Exception as e:
        logger.warning(f"GCal fetch skipped: {e}")

    # 3. Google Tasks
    try:
        from google_services import get_pending_google_tasks
        tasks = get_pending_google_tasks()
        if tasks:
            lines = ["\n✅ Google Tasks (งานค้าง):"]
            for t in tasks[:10]:
                due = f" [ครบ {t['due'][:10]}]" if t.get("due") else ""
                lines.append(f"  • {t['title']}{due}")
            if len(tasks) > 10:
                lines.append(f"  … และอีก {len(tasks)-10} รายการ")
            sections.append("\n".join(lines))
        else:
            sections.append("\n✅ Google Tasks: ไม่มีงานค้าง")
    except Exception as e:
        logger.warning(f"GTasks fetch skipped: {e}")

    return "\n".join(sections) if sections else "ไม่มีข้อมูลกิจกรรมเลยค่ะ"

# ---------------------------------------------------------
# Tool: create_schedule_db
# ---------------------------------------------------------
def create_schedule_db(user_id: str, title: str, appointment_time: str, notify_type: str = "message") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งให้นัดหมาย, ตั้ง deadline, ตั้งเตือน, หรือบันทึกงาน
    user_id: LINE user ID ของเจ้านาย
    title: ชื่อกิจกรรม/งาน/นัดหมาย
    appointment_time: เวลาในรูปแบบ YYYY-MM-DD HH:MM:SS
    notify_type: วิธีแจ้งเตือน 'message' หรือ 'call' หรือ 'both' (default: message)
    """
    logger.info(f"[Tool] create_schedule_db user={user_id} title={title} time={appointment_time} notify={notify_type}")
    try:
        # ดึง preference ของ user
        pref = _exec(
            "SELECT notify_type, phone_number FROM user_preferences WHERE user_id = %s",
            (user_id,), fetch="one"
        )

        if pref:
            # มี preference แล้ว — ใช้เลย (ถ้า caller ไม่ได้ override)
            if notify_type == "message":
                notify_type = pref["notify_type"]
            first_time = False
        else:
            # ยังไม่เคยตั้งค่าเลย — บันทึกแบบ message ก่อน แล้วแจ้งให้รู้
            first_time = True
            notify_type = "message"

        existing = _exec(
            "SELECT id FROM schedules WHERE user_id = %s AND title = %s AND appointment_time = %s",
            (user_id, title, appointment_time), fetch="one"
        )
        if existing:
            return f"มีนัดหมาย '{title}' นี้ในระบบแล้วค่ะ"

        _exec(
            "INSERT INTO schedules (user_id, title, appointment_time, notify_type) VALUES (%s, %s, %s, %s)",
            (user_id, title, appointment_time, notify_type)
        )
        icon = "📞" if notify_type == "call" else "📩" if notify_type == "both" else "💬"
        msg = f"บันทึก '{title}' เวลา {appointment_time} เรียบร้อยแล้วค่ะ {icon}"

        if first_time:
            msg += (
                "\n\n⚙️ ลอร่าสังเกตว่าเจ้านายยังไม่ได้ตั้งค่าการแจ้งเตือนนะคะ "
                "ตอนนี้ใช้แบบ 'ข้อความ LINE' ไปก่อน\n"
                "ถ้าอยากให้โทรแจ้งด้วย พิมพ์ได้เลยค่ะ เช่น:\n"
                "  'แจ้งเตือนแบบโทร เบอร์ +66812345678'"
            )
        return msg
    except Exception as e:
        logger.error(f"create_schedule_db error: {e}")
        return f"เกิดข้อผิดพลาด Database ค่ะ ({e})"

# ---------------------------------------------------------
# Tool: delete_schedule_db
# ---------------------------------------------------------
def delete_schedule_db(title: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งยกเลิก, ลบ, หรือเคลียร์นัดหมาย
    title: ชื่อ หรือ คำที่เจ้านายพูดถึง — ระบบจะ fuzzy match ให้อัตโนมัติ
    """
    logger.info(f"[Tool] delete_schedule_db title={title}")
    try:
        # ดึงทั้งหมดมาก่อน แล้ว fuzzy match ในฝั่ง Python
        rows = _exec(
            "SELECT id, title FROM schedules ORDER BY appointment_time ASC",
            fetch="all"
        )
        if not rows:
            return "ไม่มีนัดหมายในระบบเลยค่ะ"

        # match ถ้า title ที่พูดอยู่ใน record หรือ record อยู่ใน title ที่พูด (case-insensitive)
        keyword = title.lower().strip()
        matched = [r for r in rows if keyword in r["title"].lower() or r["title"].lower() in keyword]

        if not matched:
            all_titles = ", ".join(f"'{r['title']}'" for r in rows)
            return f"ไม่พบนัดหมายที่ตรงกับ '{title}' ค่ะ\nรายการที่มีทั้งหมด: {all_titles}"

        # ลบทุกรายการที่ match
        deleted_titles = []
        for r in matched:
            result = _exec("DELETE FROM schedules WHERE id = %s", (r["id"],))
            if result > 0:
                deleted_titles.append(r["title"])

        if not deleted_titles:
            return f"พยายามลบแล้วแต่ไม่สำเร็จค่ะ กรุณาลองใหม่"

        # verify: ดึงอีกครั้งเพื่อยืนยันว่าลบแล้วจริง
        verify = _exec(
            "SELECT id FROM schedules WHERE id = ANY(%s)",
            ([r["id"] for r in matched],), fetch="all"
        )
        if verify:
            return f"⚠️ ลบไม่สมบูรณ์ค่ะ ยังเหลืออยู่ {len(verify)} รายการ"

        return f"ลบนัดหมายเรียบร้อยแล้วค่ะ: {', '.join(deleted_titles)}"
    except Exception as e:
        logger.error(f"delete_schedule_db error: {e}")
        return f"เกิดข้อผิดพลาด Database ค่ะ ({e})"

# ---------------------------------------------------------
# Tool: set_notification_preference_db
# ---------------------------------------------------------
def set_notification_preference_db(user_id: str, notify_type: str, phone_number: str = "") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายต้องการเปลี่ยนวิธีรับการแจ้งเตือน
    notify_type: 'message' = ข้อความ LINE, 'call' = โทรศัพท์, 'both' = ทั้งคู่
    phone_number: เบอร์โทรศัพท์รูปแบบ E.164 เช่น +66812345678 (ต้องใส่ถ้าเลือก call หรือ both)
    """
    logger.info(f"[Tool] set_notification_preference user={user_id} type={notify_type} phone={phone_number}")
    if notify_type not in ("message", "call", "both"):
        return "ประเภทการแจ้งเตือนต้องเป็น message, call หรือ both เท่านั้นค่ะ"
    if notify_type in ("call", "both") and not phone_number:
        return "กรุณาระบุเบอร์โทรศัพท์ (รูปแบบ +66XXXXXXXXX) ด้วยนะคะ"
    try:
        _exec("""
            INSERT INTO user_preferences (user_id, notify_type, phone_number)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET notify_type = EXCLUDED.notify_type,
                phone_number = EXCLUDED.phone_number,
                updated_at = NOW()
        """, (user_id, notify_type, phone_number or None))

        labels = {"message": "ข้อความ LINE 💬", "call": "โทรศัพท์ 📞", "both": "ทั้ง LINE และโทร 📩"}
        return f"ตั้งค่าแจ้งเตือนแบบ {labels[notify_type]} เรียบร้อยแล้วค่ะ"
    except Exception as e:
        logger.error(f"set_notification_preference_db error: {e}")
        return f"เกิดข้อผิดพลาด Database ค่ะ ({e})"

# ---------------------------------------------------------
# Tool: find_file_smart
# ---------------------------------------------------------
def find_file_smart(user_id: str, search_query: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งให้หาไฟล์ ถามว่ามีไฟล์อะไรบ้าง หรืออยากดาวน์โหลดไฟล์
    ดึงรายการจาก AWS S3 โดยตรง (รองรับ HuggingFace ที่ local storage รีเซตทุก restart)
    user_id: LINE user ID
    search_query: คำที่ใช้เรียกไฟล์ หรือ 'ทั้งหมด' เพื่อดูทุกไฟล์
    """
    logger.info(f"[Tool] find_file_smart user={user_id} query={search_query}")
    try:
        s3 = boto3.client(
            "s3",
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
            region_name=os.getenv("AWS_DEFAULT_REGION"),
        )
        bucket = os.getenv("AWS_S3_BUCKET_NAME")
        prefix = f"users/{user_id}/"
        resp   = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)

        if "Contents" not in resp:
            return "ไม่พบไฟล์ใดๆ บน S3 ค่ะ"

        all_objects = [
            {"key": obj["Key"], "name": obj["Key"].split("/")[-1],
             "size_kb": round(obj["Size"]/1024, 1),
             "modified": obj["LastModified"].strftime("%Y-%m-%d")}
            for obj in resp["Contents"]
            if not obj["Key"].endswith("/") and obj["Key"].split("/")[-1]
        ]

        # filter ตาม search_query (ถ้าไม่ใช่ 'ทั้งหมด')
        keyword = search_query.lower().strip()
        if keyword not in ("ทั้งหมด", "all", ""):
            matched = [o for o in all_objects if keyword in o["name"].lower()]
        else:
            matched = all_objects

        if not matched:
            names = [o["name"] for o in all_objects[:10]]
            return f"ไม่พบไฟล์ที่ตรงกับ '{search_query}' ค่ะ\nไฟล์ทั้งหมดที่มี: {names}"

        # สร้าง presigned URL สำหรับดาวน์โหลด (หมดอายุ 1 ชั่วโมง)
        lines = [f"พบ {len(matched)} ไฟล์ค่ะ:"]
        for o in matched[:8]:
            url = s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": o["key"]},
                ExpiresIn=3600,
            )
            lines.append(f"  📄 {o['name']} ({o['size_kb']} KB) [{o['modified']}]")
            lines.append(f"     🔗 {url}")
        if len(matched) > 8:
            lines.append(f"  … และอีก {len(matched)-8} ไฟล์")
        return "\n".join(lines)
    except Exception as e:
        logger.error(f"find_file_smart error: {e}")
        return f"ค้นหาไฟล์บน S3 ไม่ได้ค่ะ ({e})"

# ---------------------------------------------------------
# Tool: delete_file_local_s3
# ---------------------------------------------------------
def delete_file_local_s3(user_id: str, file_name: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายสั่งลบไฟล์
    file_name: ชื่อไฟล์เต็ม (รวมนามสกุล)
    """
    logger.info(f"[Tool] delete_file_local_s3 user={user_id} file={file_name}")
    results = []

    local_path = os.path.join("documents", file_name)
    if os.path.exists(local_path):
        os.remove(local_path)
        results.append("ลบจากเครื่องสำเร็จ")
    else:
        results.append("ไม่พบไฟล์ในเครื่อง")

    try:
        s3 = boto3.client(
            "s3",
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
            region_name=os.getenv("AWS_DEFAULT_REGION"),
        )
        bucket = os.getenv("AWS_S3_BUCKET_NAME")
        resp = s3.list_objects_v2(Bucket=bucket, Prefix=f"users/{user_id}/")
        target_key = next(
            (obj["Key"] for obj in resp.get("Contents", []) if file_name in obj["Key"]),
            None,
        )
        if target_key:
            s3.delete_object(Bucket=bucket, Key=target_key)
            results.append("ลบจาก AWS S3 สำเร็จ")
        else:
            results.append("ไม่พบไฟล์บน S3")
    except Exception as e:
        results.append(f"S3 Error: {e}")

    try:
        from rag_engine import build_vector_db
        build_vector_db()
        results.append("อัปเดต RAG สำเร็จ")
    except Exception:
        pass

    return f"จัดการเรียบร้อยค่ะ: {', '.join(results)}"

# ---------------------------------------------------------
# Twilio: Ring & Hang-up (internal — ไม่ใช่ Gemini tool)
# ---------------------------------------------------------
def make_reminder_call(phone_number: str, title: str, schedule_id: str = "") -> bool:
    """
    โทรแจ้งเตือนผ่าน Twilio แบบ IVR โต้ตอบได้
    กด 1=รับทราบ  2=เลื่อน 15 นาที  3=เลื่อน 1 ชั่วโมง
    """
    try:
        client = TwilioClient(
            os.getenv("TWILIO_ACCOUNT_SID"),
            os.getenv("TWILIO_AUTH_TOKEN"),
        )
        base_url = os.getenv("APP_BASE_URL", "https://yourdomain.com")
        call = client.calls.create(
            url=f"{base_url}/twilio/voice?schedule_id={schedule_id}",
            to=phone_number,
            from_=os.getenv("TWILIO_PHONE_NUMBER"),
        )
        logger.info(f"[Twilio] IVR Call SID={call.sid} → {phone_number} (schedule_id={schedule_id})")
        return True
    except Exception as e:
        logger.error(f"[Twilio] Call failed: {e}")
        return False

# ---------------------------------------------------------
# Internal: get preference (used by main.py scheduler)
# ---------------------------------------------------------
def get_notification_preference(user_id: str) -> dict:
    try:
        row = _exec(
            "SELECT notify_type, phone_number FROM user_preferences WHERE user_id = %s",
            (user_id,), fetch="one"
        )
        if row:
            return dict(row)
    except Exception as e:
        logger.error(f"get_notification_preference error: {e}")
    return {"notify_type": "message", "phone_number": None}

# ---------------------------------------------------------
# Main AI Response
def get_latest_news(topic: str = "AI") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายถามข่าวล่าสุด, ข่าว AI, ข่าว Tech, หรืออะไรที่เกิดขึ้นวันนี้
    topic: หัวข้อที่ต้องการ เช่น AI, Tech, startup
    """
    logger.info(f"[Tool] get_latest_news topic={topic}")
    return _get_ai_news_gemini()

def get_economy_news(topic: str = "เศรษฐกิจ") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายถามข่าวเศรษฐกิจ, หุ้น, ดอกเบี้ย Fed, ค่าเงิน, ราคาทอง
    topic: หัวข้อที่ต้องการ เช่น หุ้น, Fed, ดอกเบี้ย, ทอง, bitcoin
    """
    logger.info(f"[Tool] get_economy_news topic={topic}")
    return _get_economy_news_gemini()

# ---------------------------------------------------------
# Session cache เก็บทั้ง model และวันที่สร้าง เพื่อ rebuild เมื่อวันเปลี่ยน
# structure: { user_id: {"chat": ChatSession, "date": "YYYY-MM-DD", "turn": int} }
# ---------------------------------------------------------

_TIME_KEYWORDS = (
    "ตี","โมง","บ่าย","เที่ยง","เย็น","ทุ่ม","คืน","นาที","ชั่วโมง",
    "วันนี้","พรุ่งนี้","มะรืน","อาทิตย์","จันทร์","อังคาร","พุธ",
    "พฤหัส","ศุกร์","เสาร์","อาทิตย์","เดือน","ปี","วัน",
    "นัด","deadline","ตั้งเตือน","remind","schedule","เลื่อน",
)
MAX_TURNS = 10   # เก็บ history สูงสุด 10 คู่ (user+assistant)

def _needs_time_context(msg: str) -> bool:
    return any(kw in msg for kw in _TIME_KEYWORDS)

# ---------------------------------------------------------
# Personal Memory Tools
# ---------------------------------------------------------
def remember_user_info(user_id: str, category: str, info: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายบอกข้อมูลส่วนตัว เช่น ชอบอะไร ไม่ชอบอะไร กินอะไรบ่อย
    category: หมวดหมู่ เช่น food_likes, food_dislikes, habits, hobbies, work_prefs, misc
    info: ข้อมูลที่ต้องการจำ เช่น "ชอบกาแฟดำไม่มีน้ำตาล"
    """
    logger.info(f"[Memory] remember user={user_id} cat={category} info={info}")
    try:
        row = _exec(
            "SELECT personal_notes FROM user_preferences WHERE user_id=%s",
            (user_id,), fetch="one"
        )
        notes = dict(row["personal_notes"]) if row and row["personal_notes"] else {}
        bucket = notes.get(category, [])
        if isinstance(bucket, str):
            bucket = [bucket]
        if info not in bucket:
            bucket.append(info)
        notes[category] = bucket
        import json
        _exec("""
            INSERT INTO user_preferences (user_id, personal_notes)
            VALUES (%s, %s::jsonb)
            ON CONFLICT (user_id) DO UPDATE
            SET personal_notes = %s::jsonb, updated_at = NOW()
        """, (user_id, json.dumps(notes, ensure_ascii=False),
               json.dumps(notes, ensure_ascii=False)))
        return f"จำแล้วนะคะ: [{category}] {info} 🧠"
    except Exception as e:
        logger.error(f"[Memory] remember error: {e}")
        return f"จำไม่ได้ค่ะ เกิดข้อผิดพลาด ({e})"

def forget_user_info(user_id: str, category: str, info: str = "") -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายบอกให้ลืมข้อมูลบางอย่าง หรืออัปเดตข้อมูลเก่า
    category: หมวดหมู่ที่ต้องการลบ
    info: ข้อมูลที่ต้องการลบ (ถ้าว่างจะลบทั้ง category)
    """
    logger.info(f"[Memory] forget user={user_id} cat={category} info={info}")
    try:
        import json
        row = _exec(
            "SELECT personal_notes FROM user_preferences WHERE user_id=%s",
            (user_id,), fetch="one"
        )
        if not row or not row["personal_notes"]:
            return "ไม่พบข้อมูลที่จะลบค่ะ"
        notes = dict(row["personal_notes"])
        if not info:
            notes.pop(category, None)
            msg = f"ลืม category '{category}' ทั้งหมดแล้วค่ะ"
        else:
            bucket = notes.get(category, [])
            notes[category] = [x for x in bucket if x != info]
            msg = f"ลืม '{info}' จาก [{category}] แล้วค่ะ"
        _exec("""
            UPDATE user_preferences SET personal_notes=%s::jsonb, updated_at=NOW()
            WHERE user_id=%s
        """, (json.dumps(notes, ensure_ascii=False), user_id))
        return msg
    except Exception as e:
        logger.error(f"[Memory] forget error: {e}")
        return f"เกิดข้อผิดพลาดค่ะ ({e})"

def get_user_memory(user_id: str) -> str:
    """
    ใช้ Tool นี้เมื่อเจ้านายถามว่าลอร่าจำอะไรได้บ้าง หรือเพื่อดึง context ส่วนตัว
    """
    try:
        row = _exec(
            "SELECT personal_notes FROM user_preferences WHERE user_id=%s",
            (user_id,), fetch="one"
        )
        if not row or not row["personal_notes"]:
            return "ลอร่ายังไม่มีข้อมูลส่วนตัวของเจ้านายเลยค่ะ บอกลอร่าได้นะคะ 🤍"
        notes = row["personal_notes"]
        lines = ["🧠 สิ่งที่ลอร่าจำได้:"]
        labels = {
            "food_likes":    "🍜 ชอบกิน",
            "food_dislikes": "🚫 ไม่ชอบกิน",
            "habits":        "⏰ นิสัย",
            "hobbies":       "🎮 งานอดิเรก",
            "work_prefs":    "💻 การทำงาน",
            "misc":          "📝 อื่นๆ",
        }
        for cat, items in notes.items():
            label = labels.get(cat, f"[{cat}]")
            if isinstance(items, list):
                lines.append(f"  {label}: {', '.join(items)}")
            else:
                lines.append(f"  {label}: {items}")
        return "\n".join(lines)
    except Exception as e:
        logger.error(f"[Memory] get error: {e}")
        return "ดึงข้อมูลไม่ได้ค่ะ"

def _load_user_memory(user_id: str) -> str:
    """โหลด memory สำหรับใส่ใน system prompt (internal)"""
    try:
        row = _exec(
            "SELECT personal_notes FROM user_preferences WHERE user_id=%s",
            (user_id,), fetch="one"
        )
        if not row or not row["personal_notes"]:
            return ""
        notes = row["personal_notes"]
        parts = []
        for cat, items in notes.items():
            v = ", ".join(items) if isinstance(items, list) else str(items)
            parts.append(f"{cat}:{v}")
        return "memory={" + "; ".join(parts) + "}"
    except Exception:
        return ""

def _build_system_prompt(user_id: str, now: datetime.datetime) -> str:
    today_date = now.strftime("%Y-%m-%d")
    weekday_th = ["จันทร์","อังคาร","พุธ","พฤหัสบดี","ศุกร์","เสาร์","อาทิตย์"][now.weekday()]
    tomorrow   = (now + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    memory     = _load_user_memory(user_id)
    mem_line   = f"\n{memory}" if memory else ""
    return (
        f"คุณคือ 'ลอร่า' เลขาส่วนตัว AI อบอุ่น เป็นกันเอง สำหรับ Data & AI Engineer "
        f"(LINE ID:{user_id}, วันนี้={today_date} วัน{weekday_th}, พรุ่งนี้={tomorrow}){mem_line}\n"
        "กฎ: "
        "1)ดูนัด/ตาราง/เหลืออะไรบ้าง→get_schedules_db(รวม DB+GCal+GTasks) "
        "2)นัด/deadline/เตือน→create_schedule_db "
        "3)ลบนัดใน Laura DB→delete_schedule_db(fuzzy match) "
        "4)เพิ่ม to-do→add_google_task(เช็คซ้ำอัตโนมัติ) "
        "5)งานเสร็จ→complete_google_task "
        "6)ลบงานถาวรจาก Tasks→delete_google_task "
        "7)ซิงค์ปฏิทิน→sync_schedule_to_google_calendar "
        "8)หาไฟล์/ดูรายการ/ดาวน์โหลดไฟล์→find_file_smart(user_id, query) ดึงจาก S3 พร้อม link "
        "9)ลบไฟล์→delete_file_local_s3 "
        "10)ถามเอกสาร→search_knowledge_base "
        "11)เปลี่ยนแจ้งเตือน→set_notification_preference_db "
        "12)ข่าว AI/Tech→get_latest_news "
        "13)ข่าวเศรษฐกิจ/หุ้น→get_economy_news "
        "14)ผล experiment→log_experiment "
        "15)ดู run log→get_recent_experiments "
        "16)เปรียบเทียบ model→compare_experiments "
        "17)ตั้ง baseline→set_experiment_baseline "
        "18)export experiment→export_experiments_csv "
        "19)จำข้อมูลส่วนตัว→remember_user_info "
        "20)ลืม/แก้ memory→forget_user_info "
        "21)ดู memory→get_user_memory\n"
        "สำคัญ: ก่อนลบ/เพิ่ม ให้ get_schedules_db ก่อนเสมอ "
        "ถ้า tool แจ้งว่าไม่พบ/มีแล้ว ห้ามทำต่อ แจ้งเจ้านายตรงๆ\n"
        "เวลา: 'ตีN'=0N:00, 'NทุNm'=(N+18):00, 'อีกXนาที'=ปัจจุบัน+X, ไม่มีนาที→:00\n"
        "บุคลิก: คุยเล่นได้ อบอุ่น ตอบสั้นกระชับ ถ้าถามว่า'กินอะไรดี'ให้แนะนำจาก food_likes ใน memory "
        "ถ้าเจ้านายบอกอะไรที่เป็นข้อมูลส่วนตัว→remember_user_info ทันทีโดยไม่ต้องถาม"
    )

def _trim_history(chat, max_turns: int):
    """ตัด history เก่าออก เหลือแค่ max_turns คู่ล่าสุด"""
    try:
        hist = chat.history
        if len(hist) > max_turns * 2:
            chat.history = hist[-(max_turns * 2):]
    except Exception:
        pass

_ALL_TOOLS = None  # lazy init เพื่อไม่ import ซ้ำ

def _get_tools():
    global _ALL_TOOLS
    if _ALL_TOOLS is None:
        _ALL_TOOLS = [
            create_schedule_db, delete_schedule_db, get_schedules_db,
            search_knowledge_base, find_file_smart, delete_file_local_s3,
            set_notification_preference_db,
            sync_schedule_to_google_calendar, add_google_task, complete_google_task,
            log_experiment, get_recent_experiments,
            compare_experiments, set_experiment_baseline, export_experiments_csv,
            get_latest_news, get_economy_news,
            remember_user_info, forget_user_info, get_user_memory,
        ]
    return _ALL_TOOLS

def get_ai_response(user_message: str, user_id: str) -> str:
    now        = datetime.datetime.now()
    today_date = now.strftime("%Y-%m-%d")

    # Rate limit — ป้องกัน double-send
    last = _last_msg_time.get(user_id)
    if last and (now - last).total_seconds() < _RATE_LIMIT_SECONDS:
        logger.warning(f"[RateLimit] {user_id} blocked")
        return ""   # ส่ง empty string กลับ → handler จะ skip reply
    _last_msg_time[user_id] = now
    session    = chat_sessions.get(user_id)

    # สร้าง session ใหม่เฉพาะ: ครั้งแรก หรือ วันเปลี่ยน (midnight reset)
    if session is None or session["date"] != today_date:
        prompt = _build_system_prompt(user_id, now)
        model  = genai.GenerativeModel(
            model_name="gemini-3.1-flash-lite-preview",
            tools=_get_tools(),
            system_instruction=prompt,
        )
        chat_sessions[user_id] = {
            "chat":  model.start_chat(enable_automatic_function_calling=True),
            "date":  today_date,
            "turns": 0,
        }
        session = chat_sessions[user_id]
        logger.info(f"[Session] New session for {user_id} (date={today_date})")

    chat = session["chat"]

    # Trim history ทุก 10 turns เพื่อไม่ให้ context บวม
    session["turns"] += 1
    if session["turns"] % MAX_TURNS == 0:
        _trim_history(chat, MAX_TURNS)
        logger.info(f"[Session] Trimmed history for {user_id}")

    # Stamp เวลาเฉพาะถ้าข้อความพูดเรื่องเวลา — ไม่ทำทุก message
    if _needs_time_context(user_message):
        current_time = now.strftime("%H:%M")
        tomorrow     = (now + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        msg_to_send  = f"[now={today_date} {current_time}, tmr={tomorrow}] {user_message}"
    else:
        msg_to_send = user_message

    try:
        response = chat.send_message(msg_to_send)
        try:
            return response.text
        except Exception:
            return "ลอร่าจัดการเรียบร้อยแล้วค่ะ!"
    except Exception as e:
        logger.error(f"AI Error: {e}")
        chat_sessions.pop(user_id, None)
        return "ขออภัยค่ะ ระบบมีปัญหาชั่วคราว ลองใหม่อีกครั้งนะคะ"