---
title: Laura AI Agent
emoji: 🤍
colorFrom: purple
colorTo: indigo
sdk: docker
app_port: 7860
pinned: true
---

# Laura — Personal AI Secretary 🤍

> เลขาส่วนตัว AI สำหรับ Data & AI Engineer — บน LINE ผ่าน FastAPI + Gemini

---

## Features

| หมวด | ความสามารถ |
|------|-----------|
| 📅 Schedule | นัดหมาย / deadline / แจ้งเตือน (LINE message หรือ โทรศัพท์) |
| 📞 Twilio IVR | โทรแจ้งเตือน กด 1=รับทราบ / กด 2=เลื่อน 15 นาที / กด 3=เลื่อน 1 ชั่วโมง |
| 📁 File Mgmt | รับ / ค้นหา / ลบไฟล์ — AI จัดโฟลเดอร์อัตโนมัติ + sync S3 |
| 🧠 RAG | ค้นหาข้อมูลจาก PDF ที่อัปโหลดผ่าน Vector search (FAISS) |
| 📅 Google Calendar | sync นัด + ดึงตารางวันนี้ |
| ✅ Google Tasks | จัดการ to-do list |
| 🌅 Daily Briefing | ส่งทุกเช้า 07:00 — อากาศ + ตลาดหุ้น + ข่าว AI + ข่าวเศรษฐกิจ |
| 📈 Market Data | SET / S&P500 / NASDAQ / Gold / USD-THB / BTC realtime |
| 🤖 News | ข่าว AI & Tech + เศรษฐกิจ ผ่าน Gemini Google Search grounding |
| 🧪 Experiment Tracker | บันทึกผล ML run / model metrics → S3 |
| 🧠 Personal Memory | จำ food, habits, ความชอบ → แนะนำตาม preference |
| 🎙️ Voice | LINE audio → Whisper → AI Agent |

---

## Architecture

```
LINE User
   │
   ▼
FastAPI /webhook  ──────────────────────────────────────┐
   │                                                     │
   ▼                                                     ▼
Gemini Agent (gemini-2.5-flash-lite)            AsyncScheduler
  ├── 17 Tools                                    ├── check_and_notify (ทุก 1 นาที)
  │     ├── Schedule (DB)                         └── daily_briefing (07:00)
  │     ├── File (Local + S3)
  │     ├── RAG → FAISS → Semantic Search
  │     ├── Google Calendar / Tasks
  │     ├── News → Gemini Search Grounding
  │     ├── Market → Yahoo Finance
  │     ├── Experiment Tracker
  │     └── Personal Memory (JSONB)
  │
  └── Twilio IVR → /twilio/voice → /twilio/gather
```

---

## Tech Stack

| Layer | Tech |
|-------|------|
| Framework | FastAPI + Uvicorn |
| AI Agent | Google Gemini 2.5 Flash Lite (automatic function calling) |
| Embeddings | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |
| Vector DB | FAISS (CPU) |
| Database | PostgreSQL (Supabase) |
| Storage | AWS S3 |
| Notification | LINE Messaging API + Twilio Voice |
| Speech-to-Text | OpenAI Whisper-1 |
| Scheduler | APScheduler AsyncIO |
| Deploy | HuggingFace Spaces (Docker) + ngrok |

---

## Quick Start

### 1. Clone & Install
```bash
git clone https://huggingface.co/spaces/YOUR_NAME/laura-agent
cd laura-v2
pip install -r requirements.txt
```

### 2. Environment Variables
```bash
cp .env
# แก้ไขค่าใน .env ให้ครบ
```

### 3. Database
```bash
# รัน migrate.sql ใน Supabase SQL Editor
psql $DATABASE_URL < migrate.sql
```

### 4. Google Service Account
1. ไปที่ [Google Cloud Console](https://console.cloud.google.com)
2. Enable **Calendar API** และ **Tasks API**
3. สร้าง Service Account → Download JSON
4. ตั้ง `GOOGLE_SERVICE_ACCOUNT_FILE=path/to/sa.json`

### 5. Run Local
```bash
python app.py
# จะแสดง ngrok URL → นำไปใส่ใน LINE Developers Console
```

---

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `GEMINI_API_KEY` | ✅ | Google AI Studio API key |
| `OPENAI_API_KEY` | ✅ | สำหรับ Whisper STT |
| `LINE_CHANNEL_ACCESS_TOKEN` | ✅ | LINE Bot token |
| `LINE_CHANNEL_SECRET` | ✅ | LINE Bot secret |
| `POSTGRES_HOST` | ✅ | Supabase DB host |
| `POSTGRES_PASSWORD` | ✅ | DB password |
| `AWS_ACCESS_KEY_ID` | ✅ | S3 access |
| `AWS_SECRET_ACCESS_KEY` | ✅ | S3 secret |
| `AWS_S3_BUCKET_NAME` | ✅ | S3 bucket |
| `TWILIO_ACCOUNT_SID` | ⚡ | สำหรับโทรแจ้งเตือน |
| `TWILIO_AUTH_TOKEN` | ⚡ | Twilio auth |
| `TWILIO_PHONE_NUMBER` | ⚡ | เบอร์ Twilio |
| `NGROK_AUTHTOKEN` | ⚡ | ngrok tunnel |
| `NGROK_DOMAIN` | ➖ | Static domain (paid plan) |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | ⚡ | Google Calendar/Tasks |
| `OPENWEATHER_API_KEY` | ⚡ | สภาพอากาศใน briefing |
| `APP_BASE_URL` | ⚡ | Public URL สำหรับ Twilio callback |

✅ = จำเป็น / ⚡ = ต้องการสำหรับ feature นั้น / ➖ = optional

---

## Project Structure

```
laura-agent/
├── app.py                 # Entrypoint: ngrok + uvicorn
├── main.py                # FastAPI app + LINE webhook handlers
├── ai_agent.py            # Gemini agent + 17 tools + memory
├── rag_engine.py          # FAISS vector DB builder & search
├── google_services.py     # Google Calendar & Tasks
├── briefing.py            # Daily briefing + news + market
├── migrate.sql            # PostgreSQL schema
├── requirements.txt
├── Dockerfile
├── .env.example
└── documents/             # PDF storage (symlink → /data/documents)
```

---

## Conversation Examples

```
User: พรุ่งนี้บ่ายสองมีประชุม Design Review แจ้งเตือนโทรด้วย
Laura: บันทึกแล้วค่ะ 📞 จะโทรแจ้งเตือนตอน 14:00 พรุ่งนี้เลย

User: ผมชอบกาแฟดำไม่ใส่น้ำตาลนะ
Laura: จำแล้วนะคะ 🧠 เดี๋ยวถ้าคุณเคถามว่าจะดื่มอะไร ลอร่าจะแนะนำกาแฟดำเลย

User: ขี้เกียจคิดว่าจะกินอะไรดี
Laura: จากที่จำได้ คุณเคชอบกาแฟดำ 😄 ถ้าเป็นอาหารลองข้าวต้มหรือก๋วยเตี๋ยวไหมคะ บอกลอร่าด้วยนะคะว่าชอบอะไรบ้าง จะได้แนะนำได้ตรงกว่านี้

User: XGBoost รอบนี้ได้ AUC 0.91 F1 0.87
Laura: บันทึก experiment เรียบร้อยค่ะ 🧪 AUC 0.91 ถือว่าดีมากเลย
```

---

*Built with ❤️ using Gemini + FastAPI + LINE Bot SDK*
