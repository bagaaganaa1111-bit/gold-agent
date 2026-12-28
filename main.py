"""Алтны агент. Ажиглаж, таамаглаж, DEMO дансан дээр арилжаалж, үр дүнгээсээ сурна.
  python main.py          ажиллуулах
  python main.py setup    түлхүүрүүдийг асууж, шалгаж хадгалах
  python main.py doctor   бүх холболтыг шалгах
"""
import logging
import os
import re
import socket
import sys
import threading
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from statistics import pstdev

import config as C
import db
import factors
import learn
import net
import report
import sources
import trader
from broker import NotDemo

log = logging.getLogger("gold")
HANG_LIMIT = 600                    # сек. Гацвал процессыг хааж, Docker дахин асаана
beat = time.monotonic()

# нэр: (функц, хэдэн минут тутам, зөвхөн зах нээлттэй үед)
JOBS = {
    "tick": (sources.tick, 1, True),
    "trade": (trader.manage, 1, True),
    "m15": (lambda: (sources.prices_m15(), sharp_move()), 15, True),
    "prices": (lambda: (sources.prices_slow(), learn.settle()), 60, False),
    "news": (sources.news, 60, False),
    "fred": (sources.fred, 360, False),
    "cot": (sources.cot, 360, False),
    "calendar": (sources.calendar, 720, False),
    "backup": (db.backup, 1440, False),
}
ALERT_AFTER = {"tick": 10, "trade": 5}         # хэдэн удаа дараалан алдвал мэдэгдэх (бусад нь 3)


def safe_send(text):
    try:
        net.send(text)
        return True
    except Exception as e:
        log.error("Telegram: %s", net.redact(e))
        return False


def sharp_move():
    x = db.closes(C.GOLD_SYMBOL, "M15", 300)
    last_bar = db.q("SELECT MAX(ts) t FROM prices WHERE symbol=? AND tf='M15'", (C.GOLD_SYMBOL,))[0]["t"]
    if len(x) < 100 or C.now() - datetime.fromisoformat(last_bar) > timedelta(minutes=45):
        return
    ret = [b / a - 1 for a, b in zip(x, x[1:])]
    sd = pstdev(ret[:-1])
    last = db.get("sharp_at")
    quiet = last and C.now() - datetime.fromisoformat(last) < timedelta(hours=1)
    if sd and abs(ret[-1]) > 4 * sd and not quiet:
        if safe_send(f"⚡ <b>Огцом хөдөлгөөн</b>\n15 минутад {ret[-1] * 100:+.2f}% (ердийнхөөс {abs(ret[-1]) / sd:.0f} дахин их)\n\n"
                     f"{report.price_line()}\n\n{report.news_text(2)}"):
            db.put("sharp_at", C.now().isoformat())


def event_reminder():
    now = C.now()
    for e in db.q("SELECT * FROM events WHERE ts BETWEEN ? AND ?",
                  (now.isoformat(), (now + timedelta(minutes=30)).isoformat())):
        key = f"rem:{e['ts']}:{e['name']}"
        if not db.get(key) and safe_send(f"⏰ <b>{report.ub(e['ts'])}</b> {net.esc(e['name'])}\n"
                                         "Үнэ огцом хөдөлж, спред тэлж болзошгүй."):
            db.put(key, 1)


def scheduled():
    """Товлосон бүртгэл, өглөөний тойм. Богино хугацаанд унтарсан бол нөхнө."""
    local = C.now().astimezone(C.UB)
    if not C.market_open():
        return
    for at in C.SNAPSHOT_AT:
        h, m = map(int, at.split(":"))
        due = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if not timedelta(0) <= local - due < timedelta(minutes=C.LATE_LIMIT_MIN):
            continue
        slot = f"{due:%Y-%m-%d %H:%M}"
        tick = db.get("tick")
        if not tick or C.now() - datetime.fromisoformat(tick["ts"]) > timedelta(minutes=30):
            continue                                   # баярын өдөр / үнэ хуучин
        if not db.q("SELECT 1 FROM snapshots WHERE slot=?", (slot,)):
            factors.snapshot(slot)
        if at in C.TRADE_AT and not db.q("SELECT 1 FROM forecasts WHERE slot=?", (slot,)):
            trader.decide(slot, factors.compute())
        if at == C.BRIEF_AT and db.get("brief") != slot and safe_send(report.brief()):
            db.put("brief", slot)


def idle(why):
    """Засах хүртэл хүлээнэ. Гарвал Docker тасралтгүй дахин асаах байсан."""
    global beat
    log.critical("%s. Засаад дахин асаана: docker compose restart", why)
    while True:
        beat = time.monotonic()
        time.sleep(60)


def run_job(name):
    fn, _, _ = JOBS[name]
    limit = ALERT_AFTER.get(name, 3)
    try:
        fn()
    except NotDemo as e:
        safe_send(f"🛑 {net.esc(str(e))}\nАгент зогслоо.")
        idle(str(e))
    except Exception as e:
        err = net.redact(e)
        log.warning("%s: %s", name, err)
        if db.job_result(name, err) == limit:
            safe_send(f"🔴 <b>{report.JOB_NAMES[name]}</b> ажиллахгүй байна\n<i>{net.esc(err[:200])}</i>\nӨөрөө дахин оролдсоор байна.")
            db.put(f"down:{name}", 1)
    else:
        db.job_result(name)
        if db.get(f"down:{name}"):
            db.put(f"down:{name}", 0)
            safe_send(f"🟢 <b>{report.JOB_NAMES[name]}</b> сэргэлээ")


def watchdog():
    while True:
        time.sleep(15)
        if time.monotonic() - beat > HANG_LIMIT:
            log.critical("Гацсан тул дахин эхлүүлнэ")
            os._exit(1)


def poll(offset):
    p = {"allowed_updates": ["message", "callback_query"]}
    if offset:
        p["offset"] = offset
    return net.telegram("getUpdates", timeout=40, params={**p, "timeout": 25})


def weights_choice(cb):
    """Түүхийн судалгааны санал болгосон жинг зөвхөн эзний зөвшөөрлөөр солино."""
    if str(cb.get("message", {}).get("chat", {}).get("id")) != C.TELEGRAM_CHAT_ID:
        return
    action, _, pid = cb.get("data", "").partition(":")
    p = db.get("weights_proposed")
    if not p or p["id"] != pid:
        text = "Энэ санал хүчингүй болсон байна."
    elif action == "use":
        db.put("weights_before", db.get("weights"))
        db.put("weights", p)
        db.put("weights_proposed", None)
        text = "✅ Шинэ жинг хэрэглэж эхэллээ. Буцаах бол /butsaah гэж бичнэ."
    else:
        db.put("weights_proposed", None)
        text = "Хуучин жин хэвээр үлдлээ."
    try:
        net.telegram("answerCallbackQuery", callback_query_id=cb["id"])
    except RuntimeError:
        pass
    safe_send(text)


def telegram_loop():
    offset = None
    while True:
        try:
            for u in poll(offset):
                offset = u["update_id"] + 1
                if u.get("callback_query"):
                    weights_choice(u["callback_query"])
                    continue
                msg = u.get("message") or {}
                if not msg:
                    continue
                if str(msg.get("chat", {}).get("id")) != C.TELEGRAM_CHAT_ID:
                    continue                           # зөвхөн эзэнд хариулна
                text = msg.get("text", "")
                if "Зогсоох" in text or text.startswith("/stop"):
                    trader.halt("таны тушаалаар")
                    db.put("halt", {**db.get("halt"), "close": True})
                    safe_send("🛑 Зогсоолоо. Нээлттэй demo арилжаа байвал 1–2 минутад хаана (зах хаалттай бол нээгдмэгц).")
                elif "Үргэлжлүүлэх" in text:
                    db.put("halt", None)
                    db.put("peak", db.get("equity") or 0)          # уналтын тооллого шинээр эхэлнэ
                    safe_send("▶️ Арилжаа үргэлжилнэ.")
                elif "Арилжаа" in text:
                    safe_send(trader.text())
                elif text.startswith("/butsaah"):
                    db.put("weights", db.get("weights_before"))
                    safe_send("↩️ Өмнөх жин рүү буцлаа.")
                elif "Төлөв" in text:
                    safe_send(report.status())
                else:
                    safe_send(report.brief())
        except Exception as e:
            log.warning("Telegram: %s", net.redact(e))
            time.sleep(10)


NEED = ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "FRED_API_KEY", "CTRADER_CLIENT_ID", "CTRADER_SECRET",
        "CTRADER_ACCESS_TOKEN", "CTRADER_REFRESH_TOKEN")


def check_config():
    miss = [k for k in NEED if not getattr(C, k)]
    if miss:
        return "Дутуу: " + ", ".join(miss) + ". Эхлээд: docker compose run --rm agent python main.py setup"


def clean(s):
    """Консол хуулсан текстэд ^[[200~ ... ~ гэх мэт илүү тэмдэгт нэмдэг тул арилгана."""
    s = re.sub(r"\x1b?\[?20[01]~", "", s.replace("\x1b", ""))
    return re.sub(r"[^\x21-\x7e]", "", s).strip("~\"'")


def setup():
    """Нэг нэгээр асууж, тухай бүр шалгаад хадгална. Дэлгэц дээр юу ч харагдахгүй."""
    from getpass import getpass
    print("Утгаа хуулж тавиад Enter дарна. Дэлгэц дээр харагдахгүй нь хэвийн.\nБайгаа утгыг хэвээр үлдээх бол шууд Enter.\n")

    def ask(key, label, test):
        while True:
            v = clean(getpass(f"{label}: ")) or getattr(C, key)
            if not v:
                print("  Хоосон байна.")
                continue
            setattr(C, key, v)
            C.SECRETS.add(v)
            try:
                note = test() or ""
                print(f"  ✅ {len(v)} тэмдэгт {note}")
                save_env()
                return
            except Exception as e:
                setattr(C, key, "")
                print(f"  ❌ {net.redact(e)[:150]}\n  Дахин оруулна уу.")

    ask("TELEGRAM_TOKEN", "1/6 Telegram ботын токен", lambda: "@" + net.telegram("getMe")["username"])
    if not C.TELEGRAM_CHAT_ID:
        print("  → Одоо Telegram дээр ботоо нээгээд «Сайн уу» гэж бичнэ (3 минут хүлээнэ)...")
        end = time.time() + 180
        while time.time() < end and not C.TELEGRAM_CHAT_ID:
            for u in poll(None):
                m = u.get("message") or {}
                if m.get("chat", {}).get("type") == "private":
                    C.TELEGRAM_CHAT_ID = str(m["chat"]["id"])
                    print(f"  ✅ {m['chat'].get('first_name', '')}")
                    break
        if not C.TELEGRAM_CHAT_ID:
            sys.exit("  Мессеж ирсэнгүй. setup-ыг дахин ажиллуулна уу.")
        save_env()
    ask("FRED_API_KEY", "2/6 FRED түлхүүр", lambda: net.fetch("https://api.stlouisfed.org/fred/series",
        {"series_id": "DFII10", "api_key": C.FRED_API_KEY, "file_type": "json"}, tries=1) and "")
    size = lambda k: lambda: None if len(getattr(C, k)) >= 20 else (_ for _ in ()).throw(ValueError("Хэт богино, дутуу хуулагдсан байна"))
    ask("CTRADER_CLIENT_ID", "3/6 cTrader Client ID", size("CTRADER_CLIENT_ID"))
    ask("CTRADER_SECRET", "4/6 cTrader Client Secret", size("CTRADER_SECRET"))
    ask("CTRADER_ACCESS_TOKEN", "5/6 cTrader Access token", size("CTRADER_ACCESS_TOKEN"))
    ask("CTRADER_REFRESH_TOKEN", "6/6 cTrader Refresh token", size("CTRADER_REFRESH_TOKEN"))
    from broker import api
    try:
        api.connect()
        print(f"\n✅ cTrader demo холбогдлоо, үлдэгдэл ${api.balance():,.2f}\nДараа нь:  docker compose up -d")
    except Exception as e:
        sys.exit(f"\n❌ {net.redact(e)}\nCTRADER-ийн 4 утгыг шалгаад setup-ыг дахин ажиллуулна уу.")


def save_env():
    C.DATA.mkdir(parents=True, exist_ok=True)
    fd = os.open(C.ENV, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.writelines(f"{k}={getattr(C, k)}\n" for k in (*NEED, "CTRADER_LOGIN", "ANTHROPIC_API_KEY") if getattr(C, k))


def doctor():
    if check_config():
        sys.exit(check_config())
    db.init()
    bad = 0
    for name in ("tick", "trade", "prices", "m15", "fred", "cot", "calendar", "news"):
        fn = sources.prices_m15 if name == "m15" else JOBS[name][0]
        try:
            fn()
            db.job_result(name)
            print("✅", report.JOB_NAMES[name])
        except Exception as e:
            bad += 1
            print("❌", report.JOB_NAMES[name], "-", net.redact(e))
    try:
        net.send(report.brief())
        print("✅ Telegram (тойм илгээлээ)")
    except Exception as e:
        bad += 1
        print("❌ Telegram -", net.redact(e))
    print("\nБүгд хэвийн." if not bad else f"\n{bad} асуудал байна.")
    sys.exit(1 if bad else 0)


def main():
    global beat
    if check_config():
        idle(check_config())
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47921))
    except OSError:
        print("Агент аль хэдийн ажиллаж байна.")
        sys.exit(1)
    note = db.init()
    log.info("Эхэллээ")
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=telegram_loop, daemon=True).start()
    last_start = db.get("started")
    if note or not last_start or C.now() - datetime.fromisoformat(last_start) > timedelta(minutes=30):
        safe_send("✅ Агент аслаа" + (f"\n⚠️ {net.esc(note)}" if note else ""))
    db.put("started", C.now().isoformat())
    due = dict.fromkeys(JOBS, 0.0)
    while True:
        for name, (_, minutes, need_open) in JOBS.items():
            beat = time.monotonic()
            if time.monotonic() < due[name] or (need_open and not C.market_open()):
                continue
            run_job(name)
            fails = db.q("SELECT fails FROM jobs WHERE name=?", (name,))[0]["fails"]
            due[name] = time.monotonic() + 60 * (min(minutes, 5 * fails) if fails else minutes)
        for fn in (scheduled, event_reminder, learn.scheduled):
            try:
                fn()
            except Exception as e:
                log.exception("%s: %s", fn.__name__, net.redact(e))
        beat = time.monotonic()
        time.sleep(5)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    C.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(C.LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"), logging.StreamHandler()])
    {"setup": setup, "doctor": doctor}.get(sys.argv[1] if len(sys.argv) > 1 else "", main)()
