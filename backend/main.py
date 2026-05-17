"""
Laura AI Agent - Main FastAPI App (Production)
LINE Webhook + Scheduler + File Handling
"""

import os
import datetime
import logging
import psycopg2
import psycopg2.extras
from contextlib import asynccontextmanager
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import google.generativeai as genai
from fastapi import FastAPI, Request, HTTPException, Header, Response
from fastapi.middleware.cors import CORSMiddleware
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi, MessagingApiBlob,
    ReplyMessageRequest, PushMessageRequest,
    TextMessage, FlexMessage, FlexContainer
)
from linebot.v3.webhooks import (
    MessageEvent,
    TextMessageContent,
    AudioMessageContent,
    FileMessageContent,
)
from dotenv import load_dotenv
from openai import OpenAI
from pypdf import PdfReader
import boto3

from ai_agent import get_ai_response, make_reminder_call, get_notification_preference
from briefing import build_daily_briefing

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
configuration = Configuration(access_token=os.getenv("LINE_CHANNEL_ACCESS_TOKEN"))
handler = WebhookHandler(os.getenv("LINE_CHANNEL_SECRET"))
genai.configure(api_key=os.getenv("GEMINI_API_KEY"))

# ---------------------------------------------------------
# DB
# ---------------------------------------------------------
def get_db_connection():
    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        database=os.getenv("POSTGRES_DB", "ai_agent_db"),
        user=os.getenv("POSTGRES_USER", "ai_admin"),
        password=os.getenv("POSTGRES_PASSWORD", "xpUs20!;%@QCCEf_qc"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        connect_timeout=5
    )

# ---------------------------------------------------------
# Scheduler: check & notify
# ---------------------------------------------------------
async def check_and_notify():
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:00")
    logger.info(f"[Scheduler] Checking at {now_str}")

    try:
        conn = get_db_connection()
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""
            SELECT s.id, s.user_id, s.title, s.notify_type,
                   p.phone_number, p.notify_type AS pref_notify
            FROM schedules s
            LEFT JOIN user_preferences p ON s.user_id = p.user_id
            WHERE s.appointment_time <= %s
        """, (now_str,))
        rows = cur.fetchall()

        if rows:
            with ApiClient(configuration) as api_client:
                line_bot_api = MessagingApi(api_client)
                for row in rows:
                    user_id = row["user_id"]
                    title = row["title"]
                    # ใช้ notify_type ของ schedule หรือ preference
                    notify_type = row["notify_type"] or row["pref_notify"] or "message"
                    phone = row["phone_number"]

                    msg = f"⏰ ถึงเวลาแล้วค่ะ!\n\n📌 {title}"

                    # 1. ส่ง LINE message เสมอ (ถ้าไม่ใช่ call-only)
                    if notify_type in ("message", "both"):
                        line_bot_api.push_message(
                            PushMessageRequest(
                                to=user_id,
                                messages=[TextMessage(text=msg)]
                            )
                        )
                        logger.info(f"[Notif] LINE message sent to {user_id}: {title}")

                    # 2. โทรแจ้งเตือน (ถ้าเลือก call หรือ both)
                    if notify_type in ("call", "both") and phone:
                        success = make_reminder_call(phone, title, schedule_id=str(row['id']))
                        if not success:
                            # fallback เป็น message ถ้าโทรไม่ได้
                            line_bot_api.push_message(
                                PushMessageRequest(
                                    to=user_id,
                                    messages=[TextMessage(text=f"📞 โทรไม่ได้ค่ะ\n{msg}")]
                                )
                            )

                    # ลบออกหลังแจ้งเตือนแล้ว
                    cur.execute("DELETE FROM schedules WHERE id = %s", (row["id"],))
                    conn.commit()

        cur.close()
        conn.close()
    except Exception as e:
        logger.error(f"[Scheduler] Error: {e}")

# ---------------------------------------------------------
# App Lifecycle
# ---------------------------------------------------------
async def send_daily_briefing():
    """ส่ง Daily Briefing ให้ทุก user ที่มี preference ตอน 7 โมงเช้า"""
    logger.info("[Briefing] Sending daily briefing...")
    try:
        conn = get_db_connection()
        cur  = conn.cursor()
        cur.execute("SELECT user_id FROM user_preferences")
        users = [r[0] for r in cur.fetchall()]
        cur.close(); conn.close()

        with ApiClient(configuration) as api_client:
            line_api = MessagingApi(api_client)
            for user_id in users:
                try:
                    msg = build_daily_briefing(user_id)
                    line_api.push_message(
                        PushMessageRequest(to=user_id, messages=[TextMessage(text=msg)])
                    )
                    logger.info(f"[Briefing] Sent to {user_id}")
                except Exception as e:
                    logger.error(f"[Briefing] Failed for {user_id}: {e}")
    except Exception as e:
        logger.error(f"[Briefing] Error: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler = AsyncIOScheduler(timezone="Asia/Bangkok")
    scheduler.add_job(check_and_notify,    "cron", minute="*")
    scheduler.add_job(send_daily_briefing, "cron", hour=7, minute=0)
    scheduler.start()
    logger.info("Scheduler started ✅ (notify every min, briefing at 07:00)")
    yield
    scheduler.shutdown()
    logger.info("Scheduler stopped")

app = FastAPI(title="Laura AI Agent", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------
# Health check
# ---------------------------------------------------------
@app.get("/")
async def health_check():
    return {
        "status": "ok",
        "agent": "Laura v2.0",
        "time": datetime.datetime.now().isoformat()
    }

@app.get("/health/db")
async def health_db():
    try:
        conn = get_db_connection()
        conn.close()
        return {"db": "ok"}
    except Exception as e:
        return {"db": "error", "detail": str(e)}

# ---------------------------------------------------------
# Webhook
# ---------------------------------------------------------
@app.post("/webhook")
async def line_webhook(request: Request, x_line_signature: str = Header(None)):
    body = await request.body()
    try:
        handler.handle(body.decode("utf-8"), x_line_signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    return "OK"

# ---------------------------------------------------------
# Text Handler
# ---------------------------------------------------------
@handler.add(MessageEvent, message=TextMessageContent)
def handle_text_message(event):
    user_message = event.message.text
    user_id = event.source.user_id
    logger.info(f"[Text] {user_id}: {user_message[:80]}")

    reply_text = get_ai_response(user_message, user_id)

    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message_with_http_info(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

# ---------------------------------------------------------
# Audio Handler (Whisper → AI)
# ---------------------------------------------------------
@handler.add(MessageEvent, message=AudioMessageContent)
def handle_audio_message(event):
    message_id = event.message.id
    user_id = event.source.user_id
    logger.info(f"[Audio] {user_id}, msg_id={message_id}")

    temp_path = f"/tmp/{message_id}.m4a"
    reply_text = "ขออภัยค่ะ ระบบแปลงเสียงมีปัญหาชั่วคราว"

    with ApiClient(configuration) as api_client:
        blob_api = MessagingApiBlob(api_client)
        audio_content = blob_api.get_message_content(message_id)

        with open(temp_path, "wb") as f:
            f.write(audio_content)

        try:
            with open(temp_path, "rb") as audio_file:
                transcription = openai_client.audio.transcriptions.create(
                    model="whisper-1",
                    file=audio_file,
                    language="th"
                )
            user_text = transcription.text
            logger.info(f"[Audio] Transcribed: {user_text}")

            # ส่งให้ AI ตอบเลย (ไม่แค่ echo กลับ)
            ai_reply = get_ai_response(user_text, user_id)
            reply_text = f"🎙️ '{user_text}'\n\n{ai_reply}"

        except Exception as e:
            logger.error(f"[Audio] Transcription error: {e}")
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

        MessagingApi(api_client).reply_message_with_http_info(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

# ---------------------------------------------------------
# File Handler
# ---------------------------------------------------------
def get_smart_folder_name(file_path: str) -> str:
    logger.info("[AI Categorizer] Analyzing file...")
    try:
        reader = PdfReader(file_path)
        text = reader.pages[0].extract_text()[:1500]
        model = genai.GenerativeModel("gemini-3.1-flash-lite-preview")
        prompt = f"""
วิเคราะห์เนื้อหาต่อไปนี้และตั้งชื่อโฟลเดอร์ภาษาอังกฤษที่เหมาะสมที่สุด 1-2 คำ
เช่น: resumes, invoices, contracts, research_papers, data_pipelines, ml_experiments,
      model_docs, project_proposals, meeting_notes, financial_reports, technical_specs
กฎ: ตอบแค่ชื่อโฟลเดอร์เดียว ตัวพิมพ์เล็ก ใช้ _ แทนช่องว่าง ห้ามมีคำอธิบาย

เนื้อหา: {text}
"""
        response = model.generate_content(prompt)
        folder = response.text.strip().lower().replace(" ", "_").replace("\n", "")
        return folder if folder else "general"
    except Exception as e:
        logger.warning(f"[AI Categorizer] Failed: {e}")
        return "general"

@handler.add(MessageEvent, message=FileMessageContent)
def handle_file_message(event):
    message_id = event.message.id
    file_name = event.message.file_name
    user_id = event.source.user_id
    logger.info(f"[File] {file_name} from {user_id}")

    with ApiClient(configuration) as api_client:
        blob_api = MessagingApiBlob(api_client)
        file_content = blob_api.get_message_content(message_id)

        os.makedirs("documents", exist_ok=True)
        local_path = os.path.join("documents", file_name)
        with open(local_path, "wb") as f:
            f.write(file_content)

        smart_folder = get_smart_folder_name(local_path)
        logger.info(f"[File] AI folder: {smart_folder}")

        upload_status = ""
        try:
            s3 = boto3.client(
                "s3",
                aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
                aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
                region_name=os.getenv("AWS_DEFAULT_REGION"),
            )
            bucket = os.getenv("AWS_S3_BUCKET_NAME")
            s3_path = f"users/{user_id}/{smart_folder}/{file_name}"
            s3.upload_file(local_path, bucket, s3_path)
            upload_status = f"จัดเก็บในโฟลเดอร์ `{smart_folder}` บน S3 แล้วค่ะ ☁️"
            logger.info(f"[S3] Uploaded: {s3_path}")
        except Exception as e:
            logger.error(f"[S3] Error: {e}")
            upload_status = "(เซฟลงเครื่องแล้ว แต่ S3 มีปัญหาค่ะ)"

        brain_status = ""
        try:
            from rag_engine import build_vector_db
            build_vector_db()
            brain_status = "อ่านเข้าสมองเรียบร้อยแล้วค่ะ 🧠"
        except Exception as e:
            logger.error(f"[RAG] Error: {e}")
            brain_status = "มีปัญหาตอนอ่านไฟล์นิดหน่อยค่ะ"

        reply_text = f"✅ ได้รับ '{file_name}' แล้วค่ะ\n{upload_status}\n{brain_status}"

        MessagingApi(api_client).reply_message_with_http_info(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

# ---------------------------------------------------------
# Twilio IVR Webhook — โทรแจ้งเตือนแบบโต้ตอบ
# กด 1 = รับทราบ (ลบนัดออก)  กด 2 = เลื่อน 15 นาที  กด 3 = เลื่อน 1 ชั่วโมง
# ---------------------------------------------------------
@app.post("/twilio/voice")
async def twilio_voice_incoming(request: Request):
    """Twilio เรียก endpoint นี้เมื่อโทรออกสำเร็จ — ส่ง TwiML กลับ"""
    form = await request.form()
    schedule_id = form.get("schedule_id", "")

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Gather numDigits="1" action="/twilio/gather?schedule_id={schedule_id}" method="POST" timeout="10">
    <Say language="th-TH" voice="Google.th-TH-Standard-A">
      สวัสดีค่ะ นี่คือลอร่า มีนัดหมายสำคัญค่ะ
      กด 1 เพื่อรับทราบ
      กด 2 เพื่อเลื่อนออกไป 15 นาที
      กด 3 เพื่อเลื่อนออกไป 1 ชั่วโมง
    </Say>
  </Gather>
  <Say language="th-TH" voice="Google.th-TH-Standard-A">ไม่ได้รับการตอบสนองค่ะ ลอร่าจะส่งข้อความแจ้งเตือนแทนนะคะ</Say>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@app.post("/twilio/gather")
async def twilio_gather(request: Request, schedule_id: str = ""):
    """รับผล keypress จาก Twilio"""
    form   = await request.form()
    digit  = form.get("Digits", "")
    called = form.get("To", "")
    logger.info(f"[Twilio IVR] schedule_id={schedule_id} digit={digit}")

    reply_text = ""

    if digit == "1":
        # รับทราบ — ลบนัดออก
        try:
            from ai_agent import _exec
            if schedule_id:
                row = _exec("SELECT user_id, title FROM schedules WHERE id=%s", (schedule_id,), fetch="one")
                if row:
                    _exec("DELETE FROM schedules WHERE id=%s", (schedule_id,))
                    reply_text = f"รับทราบแล้วค่ะ ลบนัด '{row['title']}' ออกจากระบบแล้ว"
        except Exception as e:
            logger.error(f"[Twilio IVR] delete error: {e}")
        twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say language="th-TH" voice="Google.th-TH-Standard-A">รับทราบแล้วค่ะ ขอบคุณคุณเค</Say>
  <Hangup/>
</Response>"""

    elif digit in ("2", "3"):
        minutes = 15 if digit == "2" else 60
        try:
            from ai_agent import _exec
            if schedule_id:
                row = _exec("SELECT user_id, title, appointment_time FROM schedules WHERE id=%s", (schedule_id,), fetch="one")
                if row:
                    new_time = row["appointment_time"] + datetime.timedelta(minutes=minutes)
                    _exec("UPDATE schedules SET appointment_time=%s WHERE id=%s", (new_time, schedule_id))
                    reply_text = f"เลื่อนนัด '{row['title']}' เป็น {new_time.strftime('%H:%M')} แล้วค่ะ"
                    # แจ้ง LINE ด้วย
                    with ApiClient(configuration) as api_client:
                        MessagingApi(api_client).push_message(
                            PushMessageRequest(
                                to=row["user_id"],
                                messages=[TextMessage(text=f"📅 เลื่อนนัด '{row['title']}' → {new_time.strftime('%H:%M')} ค่ะ")]
                            )
                        )
        except Exception as e:
            logger.error(f"[Twilio IVR] snooze error: {e}")
        label = "15 นาที" if digit == "2" else "1 ชั่วโมง"
        twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say language="th-TH" voice="Google.th-TH-Standard-A">เลื่อนออกไป {label} แล้วค่ะ</Say>
  <Hangup/>
</Response>"""

    else:
        twiml = """<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say language="th-TH" voice="Google.th-TH-Standard-A">ไม่เข้าใจคำสั่งค่ะ</Say>
  <Hangup/>
</Response>"""

    return Response(content=twiml, media_type="application/xml")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True, workers=1)