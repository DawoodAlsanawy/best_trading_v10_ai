import json
import os
import re
import time
import logging
from datetime import datetime
from telegram_channel_viewer import channel

# ═══════════════════════ الإعدادات ═══════════════════════
CHANNEL_NAME  = "eazy_tradingb0t"
DATA_FILE     = "recommendations.json"
POLL_INTERVAL = 60          # ثوانٍ بين كل فحص
KEEP_RAW      = True        # احتفظ بالنص الخام للتأكد من صحة البيانات

# ═══════════════════════ اللوجر ═══════════════════════
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("monitor")


# ═══════════════════════ أدوات مساعدة ═══════════════════════
def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"recommendations": [], "last_message_id": 0, "last_updated": None}


def save_data(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)   # كتابة ذرّية لتفادي تلف الملف


def extract_message_id(url: str):
    m = re.search(r"/(\d+)$", url)
    return int(m.group(1)) if m else None


# ═══════════════════════ محلّل الرسالة ═══════════════════════
def parse_recommendation(text: str):
    """يُعيد dict إذا كانت الرسالة توصية، أو None إن كانت رسالة نظام."""
    if "توصية تداول رقم" not in text:
        return None

    rec = {}

    def _g(pattern, cast=str, default=None):
        m = re.search(pattern, text)
        if not m:
            return default
        try:
            return cast(m.group(1).strip())
        except (ValueError, TypeError):
            return default

    rec["recommendation_number"] = _g(r"توصية تداول رقم\s*#(\d+)", int)
    rec["symbol"]                = _g(r"العملة\s*:\s*([A-Z0-9]+/[A-Z0-9]+)")
    rec["timeframe"]             = _g(r"الفريم\s*:\s*([\d]+[hmd])")
    rec["signal_time_utc"]       = _g(r"توقيت الإشارة\s*:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC)")
    rec["publish_time_local"]    = _g(r"وقت النشر\s*:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \(UTC\+\d\))")

    rec["entry_price"]    = _g(r"سعر الدخول المقترح\s*:\s*([\d.]+)", float)
    rec["current_price"]  = _g(r"السعر الحالي بالسوق\s*:\s*([\d.]+)", float)
    rec["stop_loss"]      = _g(r"وقف الخسارة \(SL\)\s*:\s*([\d.]+)", float)
    rec["tp1"]            = _g(r"هدف جزئي \(TP1\)\s*:\s*([\d.]+)", float)
    rec["tp_final"]       = _g(r"الهدف النهائي \(TP\)\s*:\s*([\d.]+)", float)
    rec["breakeven_price"]= _g(r"نقل الوقف للتعادل\s*:\s*عند وصول السعر إلى ([\d.]+)", float)

    rec["leverage"]      = _g(r"الرافعة الموصى بها\s*:\s*(\d+)x", int)
    rec["risk_percent"]  = _g(r"نسبة المخاطرة\s*:\s*([\d.]+)%", float)

    rec["score"]      = _g(r"Score=([\-\d.]+)", float)
    rec["z_dev"]      = _g(r"Z-Dev=([+\-]?[\d.]+)σ", float)
    rec["gauge"]      = _g(r"Gauge=([\d.]+)", float)
    rec["t_info"]     = _g(r"T_info=([\d.]+)", float)
    rec["p_act"]      = _g(r"P_act=([\d.]+)%", float)
    rec["vol_sigma"]  = _g(r"Vol\(σ\)=([\d.]+)%", float)

    # اتجاه الصفقة
    if re.search(r"بيع\s*\(SELL", text):
        rec["direction"] = "SELL/SHORT"
    elif re.search(r"شراء\s*\(BUY", text):
        rec["direction"] = "BUY/LONG"
    else:
        rec["direction"] = None

    # السيولة (تحويل إلى رقم بالدولار)
    liq = re.search(r"السيولة \(24h ADV\)\s*:\s*\$([\d.]+)([KMB]?)", text)
    if liq:
        v, u = float(liq.group(1)), liq.group(2)
        mult = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[u]
        rec["liquidity_usd_24h"] = v * mult
    else:
        rec["liquidity_usd_24h"] = None

    # حساب المسافات كنسب مفيدة لاحقاً
    try:
        e, sl = rec["entry_price"], rec["stop_loss"]
        if e and sl:
            rec["sl_distance_percent"] = round((sl - e) / e * 100, 3)
    except (TypeError, ZeroDivisionError):
        pass

    return rec


# ═══════════════════════ دورة الفحص ═══════════════════════
def fetch_and_update():
    data = load_data()
    existing_urls = {r["url"] for r in data["recommendations"]}
    last_id = data.get("last_message_id", 0)

    try:
        ch = channel(CHANNEL_NAME)
        raw = ch.messages
    except Exception as e:
        log.error(f"فشل جلب الرسائل: {e}")
        return

    # ═══ الإصلاح الجوهري: تحويل النص إلى قائمة قواميس ═══
    if isinstance(raw, str):
        try:
            messages = json.loads(raw)
        except json.JSONDecodeError as e:
            log.error(f"تعذّر تحليل JSON: {e}")
            return
    elif isinstance(raw, list):
        messages = raw
    else:
        log.error(f"نوع غير متوقع من المكتبة: {type(raw)}")
        return

    added = 0
    max_id_seen = last_id

    for msg in messages:
        if not isinstance(msg, dict):   # حماية إضافية
            continue

        url = msg.get("url")
        if not url or url in existing_urls:
            continue

        msg_id = extract_message_id(url)
        rec = parse_recommendation(msg.get("content", ""))
        if rec is None:
            continue  # رسالة نظام / غير توصية

        rec["url"] = url
        rec["message_id"] = msg_id
        if KEEP_RAW:
            rec["raw_content"] = msg.get("content")

        data["recommendations"].append(rec)
        existing_urls.add(url)
        added += 1
        if msg_id and msg_id > max_id_seen:
            max_id_seen = msg_id

    if added:
        data["recommendations"].sort(key=lambda r: r.get("message_id") or 0)
        data["last_message_id"] = max_id_seen
        data["last_updated"] = datetime.now().isoformat(timespec="seconds")
        save_data(data)
        log.info(f"✓ أُضيفت {added} توصية جديدة | الإجمالي: {len(data['recommendations'])} | آخر ID: {max_id_seen}")
    else:
        log.info(f"لا جديد (آخر ID: {last_id})")


# ═══════════════════════ الحلقة الرئيسية ═══════════════════════
def main():
    log.info(f"بدء مراقبة القناة: @{CHANNEL_NAME}")
    log.info(f"ملف البيانات: {DATA_FILE} | الفاصل: {POLL_INTERVAL}s")

    try:
        while True:
            fetch_and_update()
            time.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        log.info("تم الإيقاف يدوياً.")


if __name__ == "__main__":
    main()
