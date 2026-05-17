"""
briefing.py — Daily Briefing & ML Experiment Tracker for Laura
รวม: อากาศ + ตลาดหุ้น + ข่าว AI + ข่าวเศรษฐกิจ + นัด + งานค้าง
"""

import os
import re
import json
import datetime
import logging
import xml.etree.ElementTree as ET
from typing import Optional

import requests
import google.generativeai as genai
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)
genai.configure(api_key=os.getenv("GEMINI_API_KEY"))

# ---------------------------------------------------------
# Weather
# ---------------------------------------------------------
def _get_weather_summary() -> str:
    key  = os.getenv("OPENWEATHER_API_KEY", "")
    city = os.getenv("WEATHER_CITY", "Bangkok")
    if not key:
        return "🌡️ (ไม่ได้ตั้ง OPENWEATHER_API_KEY)"
    try:
        r = requests.get(
            "https://api.openweathermap.org/data/2.5/weather",
            params={"q": city, "appid": key, "units": "metric", "lang": "th"},
            timeout=5,
        )
        d     = r.json()
        desc  = d["weather"][0]["description"]
        temp  = round(d["main"]["temp"])
        feels = round(d["main"]["feels_like"])
        humid = d["main"]["humidity"]
        wind  = round(d["wind"]["speed"] * 3.6)  # m/s → km/h
        return f"🌡️ {city}: {desc}, {temp}°C (รู้สึก {feels}°C) 💧{humid}% 💨{wind}km/h"
    except Exception as e:
        logger.warning(f"[Weather] {e}")
        return "🌡️ ดึงสภาพอากาศไม่ได้"

# ---------------------------------------------------------
# Market Data  (Yahoo Finance unofficial JSON — ไม่ต้องใช้ API key)
# ---------------------------------------------------------
_SYMBOLS = {
    "SET":    "%5ESET",        # ตลาดหุ้นไทย
    "S&P500": "%5EGSPC",       # S&P 500
    "NASDAQ": "%5EIXIC",       # NASDAQ
    "Gold":   "GC%3DF",        # ทองคำ Futures
    "USD/THB":"USDTHB%3DX",    # อัตราแลกเปลี่ยน
    "BTC":    "BTC-USD",       # Bitcoin
}

def _get_market_summary() -> str:
    results = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for name, symbol in _SYMBOLS.items():
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=2d"
            r   = requests.get(url, headers=headers, timeout=6)
            data = r.json()
            meta = data["chart"]["result"][0]["meta"]
            price  = meta.get("regularMarketPrice", 0)
            prev   = meta.get("previousClose", price)
            change = price - prev
            pct    = (change / prev * 100) if prev else 0
            arrow  = "▲" if change >= 0 else "▼"
            sign   = "+" if change >= 0 else ""

            # Format ตามประเภท
            if name in ("USD/THB",):
                results.append(f"  {name}: {price:.2f} ({sign}{pct:.2f}%)")
            elif name in ("BTC",):
                results.append(f"  {name}: ${price:,.0f} {arrow}{sign}{pct:.2f}%")
            elif name in ("Gold",):
                results.append(f"  {name}: ${price:,.1f} {arrow}{sign}{pct:.2f}%")
            else:
                results.append(f"  {name}: {price:,.2f} {arrow}{sign}{pct:.2f}%")
        except Exception as e:
            logger.warning(f"[Market] {name}: {e}")
            results.append(f"  {name}: ดึงไม่ได้")

    if not results:
        return "📈 ดึงข้อมูลตลาดไม่ได้วันนี้ค่ะ"
    return "📈 ตลาดวันนี้:\n" + "\n".join(results)

# ---------------------------------------------------------
# News via Gemini Web Search
# ใช้ Gemini + Google Search grounding ดึงข่าวจริงๆ ของวันนี้
# ---------------------------------------------------------
# Cache ข่าว 6 ชั่วโมง — briefing เรียกหลายครั้งต่อวันไม่เสีย token ซ้ำ
_news_cache: dict = {}   # key: "ai"|"econ", value: {"text": str, "ts": datetime}
_NEWS_TTL_HOURS = 6

def _from_cache(key: str) -> str | None:
    entry = _news_cache.get(key)
    if entry and (datetime.datetime.now() - entry["ts"]).seconds < _NEWS_TTL_HOURS * 3600:
        logger.info(f"[NewsCache] HIT {key}")
        return entry["text"]
    return None

def _set_cache(key: str, text: str):
    _news_cache[key] = {"text": text, "ts": datetime.datetime.now()}

def _fetch_news_via_grounding(topic_prompt: str) -> str:
    """
    เรียก Gemini พร้อม Google Search grounding
    - ใส่วันที่จริงใน prompt เพื่อบังคับให้ดึงข่าวล่าสุด
    - ใช้ resp.text (SDK >=0.7 รวม parts อัตโนมัติ) แทน candidates[0]
    - max_output_tokens จำกัดไว้ป้องกัน truncate
    """
    today = datetime.datetime.now().strftime("%Y-%m-%d")   # เช่น 2026-05-16

    search_tool = genai.protos.Tool(
        google_search=genai.protos.GoogleSearch()
    )
    model = genai.GenerativeModel(
        model_name="gemini-3.1-flash-lite-preview",          # Lite ไม่รองรับ grounding
        tools=[search_tool],
        generation_config=genai.GenerationConfig(
            max_output_tokens=512,               # ป้องกัน response ยาวเกิน
            temperature=0.2,                     # ลด hallucination
        ),
    )
    # ระบุวันที่ชัดเจน + บังคับ search ข่าวใหม่
    full_prompt = (
        f"วันนี้คือ {today} กรุณาค้นหาข่าวจริงจาก internet แล้วสรุป\n"
        f"{topic_prompt}\n"
        "สำคัญ: ต้องเป็นข่าวที่เกิดขึ้นใน 24-48 ชั่วโมงล่าสุดเท่านั้น "
        "ห้ามใช้ข้อมูลจาก knowledge cutoff ถ้าไม่มีข่าวใหม่ให้บอกตรงๆ"
    )
    resp = model.generate_content(full_prompt)
    return resp.text.strip()   # .text รวม parts ทั้งหมดอัตโนมัติ

def _get_ai_news_gemini() -> str:
    """ดึงข่าว AI + Tech ผ่าน Gemini Google Search grounding (cache 6h)"""
    cached = _from_cache("ai")
    if cached:
        return cached
    try:
        topic = (
            "สรุปข่าว AI และ Technology ที่สำคัญที่สุด 3 เรื่อง "
            "แต่ละเรื่อง 1 บรรทัด ภาษาไทย ไม่เกิน 90 ตัวอักษร "
            "รูปแบบ: • [ชื่อบริษัท/องค์กร]: สรุปประเด็นหลัก "
            "ห้ามมีคำนำ ห้ามมีคำลงท้าย ตอบแค่ 3 bullet"
        )
        text   = _fetch_news_via_grounding(topic)
        result = f"🤖 ข่าว AI & Tech:\n{text}"
        _set_cache("ai", result)
        return result
    except Exception as e:
        logger.warning(f"[NewsAI] Gemini grounding failed: {e} → RSS fallback")
        return _get_ai_news_rss_fallback()

def _get_economy_news_gemini() -> str:
    """ดึงข่าวเศรษฐกิจ + การเงิน ผ่าน Gemini Google Search grounding (cache 6h)"""
    cached = _from_cache("econ")
    if cached:
        return cached
    try:
        topic = (
            "สรุปข่าวเศรษฐกิจ การเงิน และตลาดหุ้นที่สำคัญที่สุด 3 เรื่อง "
            "ครอบคลุม: ดอกเบี้ย Fed, ตลาดหุ้นไทย SET, ค่าเงินบาท, ราคาทอง "
            "แต่ละเรื่อง 1 บรรทัด ภาษาไทย ไม่เกิน 90 ตัวอักษร "
            "รูปแบบ: • [หัวข้อ]: ตัวเลข/สรุปประเด็น "
            "ห้ามมีคำนำ ห้ามมีคำลงท้าย ตอบแค่ 3 bullet"
        )
        text   = _fetch_news_via_grounding(topic)
        result = f"💹 ข่าวเศรษฐกิจ:\n{text}"
        _set_cache("econ", result)
        return result
    except Exception as e:
        logger.warning(f"[NewsEcon] Gemini grounding failed: {e} → RSS fallback")
        return _get_economy_news_rss_fallback()

# ---------------------------------------------------------
# RSS Fallback (ไม่ต้อง API key — ใช้ GNews public RSS)
# ---------------------------------------------------------
def _parse_rss(url: str, limit: int = 3) -> list[str]:
    """Parse RSS feed และคืน list ของ title"""
    try:
        r    = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        root = ET.fromstring(r.content)
        items = root.findall(".//item")[:limit]
        return [
            re.sub(r"<[^>]+>", "", item.findtext("title", "")).strip()
            for item in items
        ]
    except Exception as e:
        logger.warning(f"[RSS] {url}: {e}")
        return []

def _get_ai_news_rss_fallback() -> str:
    feeds = [
        "https://news.google.com/rss/search?q=artificial+intelligence+AI&hl=en-US&gl=US&ceid=US:en",
        "https://techcrunch.com/feed/",
    ]
    titles = []
    for f in feeds:
        titles.extend(_parse_rss(f, 2))
        if len(titles) >= 3:
            break
    if not titles:
        return "🤖 ดึงข่าว AI ไม่ได้วันนี้ค่ะ"
    bullets = "\n".join(f"  • {t[:80]}" for t in titles[:3])
    return f"🤖 ข่าว AI & Tech:\n{bullets}"

def _get_economy_news_rss_fallback() -> str:
    feeds = [
        "https://news.google.com/rss/search?q=เศรษฐกิจ+หุ้น&hl=th&gl=TH&ceid=TH:th",
        "https://news.google.com/rss/search?q=stock+market+economy&hl=en-US&gl=US&ceid=US:en",
    ]
    titles = []
    for f in feeds:
        titles.extend(_parse_rss(f, 2))
        if len(titles) >= 3:
            break
    if not titles:
        return "💹 ดึงข่าวเศรษฐกิจไม่ได้วันนี้ค่ะ"
    bullets = "\n".join(f"  • {t[:80]}" for t in titles[:3])
    return f"💹 ข่าวเศรษฐกิจ:\n{bullets}"

# ---------------------------------------------------------
# "On This Day" in Tech / AI  (ข้อเท็จจริงน่ารู้ประจำวัน)
# ---------------------------------------------------------
def _get_daily_insight() -> str:
    """ถาม Gemini ข้อเท็จจริงน่ารู้เกี่ยวกับ AI/Data ประจำวัน — ไม่ใช้ web search"""
    try:
        model = genai.GenerativeModel("gemini-3.1-flash-lite-preview")
        today = datetime.datetime.now().strftime("%d %B")
        prompt = (
            f"วันที่ {today} มีอะไรน่ารู้เกี่ยวกับ AI, Data Engineering, หรือ Tech "
            "ตอบ 1 ประโยค ภาษาไทย กระชับ น่าสนใจ ไม่เกิน 100 ตัวอักษร "
            "ห้ามมีคำนำหรือประโยคขึ้นต้นว่า 'ในวันที่' ตอบเลย"
        )
        resp = model.generate_content(prompt)
        return f"💡 รู้ไหมว่า: {resp.text.strip()}"
    except Exception as e:
        logger.warning(f"[Insight] {e}")
        return ""

# ---------------------------------------------------------
# Daily Briefing Builder (ครบทุก section)
# ---------------------------------------------------------
def build_daily_briefing(user_id: str) -> str:
    """
    สร้าง Daily Briefing ครบรอบเช้า
    รวม: อากาศ + ตลาด + ข่าว AI + ข่าวเศรษฐกิจ + นัด + งานค้าง + daily insight
    """
    now      = datetime.datetime.now()
    greeting = _greeting(now.hour)
    lines    = [f"{greeting} คุณเคคะ 🌅", f"📆 วันนี้ {_thai_date(now)}", ""]

    # 1. Weather
    lines.append(_get_weather_summary())
    lines.append("")

    # 2. Market
    lines.append(_get_market_summary())
    lines.append("")

    # 3. AI & Tech News
    lines.append(_get_ai_news_gemini())
    lines.append("")

    # 4. Economy News
    lines.append(_get_economy_news_gemini())
    lines.append("")

    # 5. Google Calendar
    try:
        from google_services import get_today_google_calendar_events
        events = get_today_google_calendar_events()
        if events:
            lines.append("📅 นัดวันนี้ (Google Calendar):")
            for e in events:
                lines.append(f"  • {_fmt_iso(e['start'])} — {e['title']}")
        else:
            lines.append("📅 ไม่มีนัดใน Google Calendar วันนี้ค่ะ")
    except Exception as e:
        logger.warning(f"[Briefing] GCal: {e}")
    lines.append("")

    # 6. Pending Tasks
    try:
        from google_services import get_pending_google_tasks
        tasks = get_pending_google_tasks()
        if tasks:
            lines.append(f"📋 งานค้าง ({len(tasks)} รายการ):")
            for t in tasks[:5]:
                due = f" (ครบ {t['due'][:10]})" if t.get("due") else ""
                lines.append(f"  • {t['title']}{due}")
            if len(tasks) > 5:
                lines.append(f"  … และอีก {len(tasks)-5} รายการ")
        else:
            lines.append("📋 งานสะอาด ไม่มีค้าง! 🎉")
    except Exception as e:
        logger.warning(f"[Briefing] GTasks: {e}")
    lines.append("")

    # 7. DB Schedules today
    try:
        from ai_agent import _exec
        rows = _exec(
            """SELECT title, appointment_time FROM schedules
               WHERE user_id=%s
               AND appointment_time BETWEEN %s AND %s
               ORDER BY appointment_time""",
            (user_id,
             now.strftime("%Y-%m-%d 00:00:00"),
             now.strftime("%Y-%m-%d 23:59:59")),
            fetch="all"
        )
        if rows:
            lines.append("⏰ นัดหมายในระบบวันนี้:")
            for r in rows:
                t = r["appointment_time"].strftime("%H:%M")
                lines.append(f"  • {t} — {r['title']}")
            lines.append("")
    except Exception as e:
        logger.warning(f"[Briefing] DB: {e}")

    # 8. Daily Insight
    insight = _get_daily_insight()
    if insight:
        lines.append(insight)
        lines.append("")

    lines.append("─────────────────────")
    lines.append("มีอะไรให้ลอร่าจัดการเพิ่มไหมคะ? 🤍")
    return "\n".join(lines)

# ---------------------------------------------------------
# Helpers
# ---------------------------------------------------------
def _greeting(hour: int) -> str:
    if hour < 12: return "อรุณสวัสดิ์"
    if hour < 17: return "สวัสดีตอนบ่าย"
    return "สวัสดีตอนเย็น"

def _thai_date(dt: datetime.datetime) -> str:
    days = ["จันทร์","อังคาร","พุธ","พฤหัสบดี","ศุกร์","เสาร์","อาทิตย์"]
    return f"วัน{days[dt.weekday()]}ที่ {dt.day}/{dt.month}/{dt.year+543}"

def _fmt_iso(iso: str) -> str:
    try:
        return datetime.datetime.fromisoformat(iso.replace("Z","")).strftime("%H:%M")
    except Exception:
        return iso[:10]

# ---------------------------------------------------------
# ML Experiment Tracker
# ---------------------------------------------------------
EXPERIMENTS_FILE = "experiments_log.jsonl"

# ---------------------------------------------------------
# Experiment Tracker — Full Feature
# ---------------------------------------------------------

def _load_all_experiments() -> list[dict]:
    """โหลด experiments ทั้งหมดจาก JSONL"""
    if not os.path.exists(EXPERIMENTS_FILE):
        return []
    entries = []
    with open(EXPERIMENTS_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except Exception:
                    pass
    return entries

def _parse_metric_value(entry: dict, key: str) -> float | None:
    """ดึงค่า metric จาก entry — รองรับทั้ง JSON string และ plain float"""
    # ลอง parse จาก metrics field ก่อน
    if entry.get("metrics"):
        try:
            m = json.loads(entry["metrics"]) if isinstance(entry["metrics"], str) else entry["metrics"]
            for k, v in m.items():
                if key.lower() in k.lower():
                    return float(v)
        except Exception:
            pass
    # fallback: regex หาตัวเลขจาก result_summary
    pattern = rf"{key}[\s:=]+([0-9]+\.?[0-9]*)"
    match = re.search(pattern, entry.get("result_summary", ""), re.IGNORECASE)
    if match:
        return float(match.group(1))
    return None

def log_experiment(
    experiment_name: str,
    model_or_pipeline: str,
    result_summary: str,
    metrics: str = "",
    notes: str = "",
) -> str:
    """
    ใช้ Tool นี้เมื่อคุณเคพูดถึงผล experiment, model run, pipeline, หรือ training
    เช่น 'XGBoost ได้ AUC 0.87' หรือ 'pipeline run วันนี้เสร็จแล้ว'
    experiment_name: ชื่อ experiment หรือ run
    model_or_pipeline: ชื่อ model หรือ pipeline
    result_summary: สรุปผล เช่น 'AUC 0.87, loss 0.34'
    metrics: JSON string ของ metrics เช่น '{"auc":0.87,"f1":0.81}'
    notes: หมายเหตุ เช่น hyperparams, dataset version
    """
    logger.info(f"[ExpTracker] Logging: {experiment_name}")
    entry = {
        "timestamp":         datetime.datetime.now().isoformat(),
        "experiment_name":   experiment_name,
        "model_or_pipeline": model_or_pipeline,
        "result_summary":    result_summary,
        "metrics":           metrics,
        "notes":             notes,
    }
    with open(EXPERIMENTS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    _upload_experiment_log_to_s3()

    # เช็ค baseline alert อัตโนมัติ
    alert = _check_baseline_alert(entry)
    msg = (
        f"บันทึก experiment '{experiment_name}' เรียบร้อยแล้วค่ะ 🧪\n"
        f"  Model: {model_or_pipeline}\n"
        f"  ผล: {result_summary}"
    )
    if alert:
        msg += f"\n\n{alert}"
    return msg

def get_recent_experiments(limit: int = 5) -> str:
    """
    ใช้ Tool นี้เมื่อคุณเคถามว่า experiment ล่าสุดเป็นยังไง หรือขอดู run log
    limit: จำนวน record ล่าสุดที่ต้องการ (default 5)
    """
    logger.info(f"[ExpTracker] Get recent {limit}")
    entries = _load_all_experiments()
    if not entries:
        return "ยังไม่มี experiment ที่บันทึกไว้ค่ะ"
    recent = entries[-limit:]
    out = [f"🧪 Experiment log ล่าสุด {len(recent)} รายการ:"]
    for e in recent:
        ts = e["timestamp"][:16].replace("T", " ")
        out.append(f"  [{ts}] {e['experiment_name']} | {e['model_or_pipeline']} | {e['result_summary']}")
        if e.get("notes"):
            out.append(f"    📝 {e['notes']}")
    return "\n".join(out)

def compare_experiments(metric: str = "auc") -> str:
    """
    ใช้ Tool นี้เมื่อคุณเคถามว่า model ไหนดีที่สุด หรืออยากเปรียบเทียบ runs
    metric: ชื่อ metric ที่ใช้เปรียบเทียบ เช่น auc, f1, accuracy, loss, rmse
    """
    logger.info(f"[ExpTracker] Compare by metric={metric}")
    entries = _load_all_experiments()
    if not entries:
        return "ยังไม่มี experiment ที่บันทึกไว้ค่ะ"

    scored = []
    for e in entries:
        val = _parse_metric_value(e, metric)
        if val is not None:
            scored.append((val, e))

    if not scored:
        return f"ไม่พบ metric '{metric}' ในบันทึกค่ะ ลองใช้ชื่ออื่น เช่น auc, f1, loss, accuracy"

    # สำหรับ loss/rmse/mse ยิ่งน้อยยิ่งดี
    lower_is_better = any(k in metric.lower() for k in ["loss","rmse","mse","mae","error"])
    scored.sort(key=lambda x: x[0], reverse=not lower_is_better)

    lines = [f"🏆 เปรียบเทียบ {metric.upper()} ({len(scored)} runs):"]
    medals = ["🥇","🥈","🥉"]
    for i, (val, e) in enumerate(scored[:5]):
        medal = medals[i] if i < 3 else f"  {i+1}."
        ts = e["timestamp"][:10]
        lines.append(f"  {medal} {val:.4f} — {e['model_or_pipeline']} ({e['experiment_name']}) [{ts}]")

    best_val, best_e = scored[0]
    lines.append(f"\n✅ Best: {best_e['model_or_pipeline']} ด้วย {metric}={best_val:.4f}")
    if best_e.get("notes"):
        lines.append(f"   📝 Config: {best_e['notes']}")
    return "\n".join(lines)

def set_experiment_baseline(metric: str, threshold: float) -> str:
    """
    ใช้ Tool นี้เมื่อคุณเคต้องการตั้ง baseline/target สำหรับ metric
    ลอร่าจะแจ้งเตือนอัตโนมัติเมื่อ run ใหม่ดีกว่า baseline
    metric: ชื่อ metric เช่น auc, f1, accuracy
    threshold: ค่า baseline เช่น 0.85
    """
    logger.info(f"[ExpTracker] Set baseline {metric}={threshold}")
    baseline_file = "experiment_baselines.json"
    try:
        baselines = json.loads(open(baseline_file).read()) if os.path.exists(baseline_file) else {}
    except Exception:
        baselines = {}
    baselines[metric.lower()] = threshold
    with open(baseline_file, "w") as f:
        json.dump(baselines, f)
    return f"ตั้ง baseline {metric.upper()} = {threshold} เรียบร้อยแล้วค่ะ 🎯\nลอร่าจะแจ้งเตือนทันทีถ้า run ใหม่ทำได้ดีกว่านี้"

def export_experiments_csv() -> str:
    """
    ใช้ Tool นี้เมื่อคุณเคอยากได้ summary เป็น CSV หรือ Excel
    ส่งออกเป็น CSV พร้อม path ให้ดาวน์โหลด
    """
    logger.info("[ExpTracker] Export CSV")
    entries = _load_all_experiments()
    if not entries:
        return "ยังไม่มี experiment ที่จะ export ค่ะ"
    try:
        import csv, io
        fieldnames = ["timestamp","experiment_name","model_or_pipeline","result_summary","metrics","notes"]
        out_path = "experiments_export.csv"
        with open(out_path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig สำหรับ Excel
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(entries)
        # upload S3 ด้วย
        _upload_file_to_s3(out_path, f"experiments/{out_path}")
        return (
            f"Export {len(entries)} records เป็น CSV เรียบร้อยแล้วค่ะ 📊\n"
            f"  ไฟล์: {out_path}\n"
            f"  (อัปโหลด S3 แล้วด้วย)"
        )
    except Exception as e:
        return f"Export ไม่ได้ค่ะ ({e})"

def _check_baseline_alert(new_entry: dict) -> str:
    """เช็ค baseline แล้วคืน alert string ถ้าทำได้ดีกว่า (internal)"""
    baseline_file = "experiment_baselines.json"
    if not os.path.exists(baseline_file):
        return ""
    try:
        baselines = json.loads(open(baseline_file).read())
        alerts = []
        for metric, threshold in baselines.items():
            val = _parse_metric_value(new_entry, metric)
            if val is None:
                continue
            lower_is_better = any(k in metric for k in ["loss","rmse","mse","mae","error"])
            beat = val < threshold if lower_is_better else val > threshold
            if beat:
                direction = "ลดลงจาก" if lower_is_better else "สูงกว่า"
                alerts.append(f"🎉 {metric.upper()} = {val:.4f} {direction} baseline {threshold}!")
        return "\n".join(alerts)
    except Exception:
        return ""

def _upload_experiment_log_to_s3():
    _upload_file_to_s3(EXPERIMENTS_FILE, f"experiments/{EXPERIMENTS_FILE}")

def _upload_file_to_s3(local_path: str, s3_key: str):
    try:
        import boto3
        s3 = boto3.client(
            "s3",
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
            region_name=os.getenv("AWS_DEFAULT_REGION"),
        )
        s3.upload_file(local_path, os.getenv("AWS_S3_BUCKET_NAME"), s3_key)
    except Exception as e:
        logger.warning(f"[ExpTracker] S3 upload skipped: {e}")