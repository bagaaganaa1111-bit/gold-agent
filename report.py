"""Telegram мессежүүд."""
from datetime import datetime, timedelta

import config as C
import db
import factors
from net import esc


def ub(ts, fmt="%H:%M"):
    return datetime.fromisoformat(ts).astimezone(C.UB).strftime(fmt)


def factor_table(r=None):
    r = r or factors.compute()
    lines = []
    for k, v in sorted(r["factors"].items(), key=lambda x: -abs(x[1]["points"])):
        p = v["points"]
        icon = "⚪" if v["score"] is None or abs(p) < 0.5 else "🟢" if p > 0 else "🔴"
        val = "—" if v["score"] is None else f"{p:+.1f}"
        lines.append(f"{icon} {factors.NAMES[k]}: <b>{val}</b>\n     <i>{esc(v['text'])}</i>")
    s, d = r["score"], r["score"] - r["base"]
    side = "өсөх тал давуу" if d >= 3 else "буурах тал давуу" if d <= -3 else "тэнцвэртэй"
    note = ("Туршилтын оноо. Батлагдсан магадлал биш." if r["version"] == "guess" else
            f"Жин: түүхээр тохируулсан ({r['version']}), ердийн түвшин {r['base']:.0f}. Бодит цагт шалгаж байна.")
    return (f"🧭 <b>Хүчин зүйл</b> ({r['have']}/{len(r['factors'])} өгөгдөлтэй)\n" + "\n".join(lines) +
            f"\n\nНийт оноо: <b>{s:.0f}/100</b>, {side}\n<i>{note}</i>")


def price_line():
    t = db.get("tick")
    if not t:
        return "Үнэ хараахан ирээгүй"
    mid, text = (t["bid"] + t["ask"]) / 2, ""
    d = db.closes(C.GOLD_SYMBOL, "D1", 1)
    if d:
        text = f" ({(mid / d[-1] - 1) * 100:+.2f}%)"
    return f"💰 XAU/USD: <b>{mid:,.2f}</b>{text}, спред {t['ask'] - t['bid']:.2f}\n<i>{ub(t['ts'], '%m/%d %H:%M')} УБ</i>"


def atr(n=14):
    r = db.q("SELECT h,l,c FROM prices WHERE symbol=? AND tf='D1' ORDER BY ts DESC LIMIT ?", (C.GOLD_SYMBOL, n + 1))[::-1]
    if len(r) < n + 1:
        return None
    return sum(max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(r, r[1:])) / n


def events_text(hours=24):
    now = C.now()
    ev = db.q("SELECT * FROM events WHERE ts BETWEEN ? AND ? ORDER BY ts",
              (now.isoformat(), (now + timedelta(hours=hours)).isoformat()))
    return "\n".join(f"⏰ {ub(e['ts'], '%m/%d %H:%M')} {esc(e['name'])}" for e in ev) or "Томоохон мэдээ товлогдоогүй"


def news_text(limit=4):
    since = (C.now() - timedelta(hours=24)).isoformat()
    n = db.q("SELECT * FROM news WHERE ts>? ORDER BY COALESCE(impact,0) DESC, ts DESC LIMIT ?", (since, limit))
    out = []
    for r in n:
        icon = {1: "🟢", -1: "🔴"}.get(r["direction"], "⚪")
        title = esc(r["title"][:140])
        link = f'<a href="{esc(r["url"])}">{title}</a>' if r["url"].startswith("https://") else title
        out.append(f"{icon} {link}" + (f"\n     <i>{esc(r['reason'])}</i>" if r["reason"] else ""))
    return "\n".join(out) or "Холбогдох мэдээ алга"


def similar_text():
    try:
        import history
        return history.similar_line(factors.history_features())
    except Exception:                    # түүх судлаагүй эсвэл алдаатай бол тойм зогсохгүй
        return ""


def brief(r=None):
    a, sim = atr(), similar_text()
    return (f"📊 <b>Алтны тойм</b> {C.now().astimezone(C.UB):%Y-%m-%d %H:%M}\n\n{price_line()}" +
            (f"\nӨдрийн дундаж хэлбэлзэл: ±{a:.0f}$" if a else "") +
            f"\n\n{factor_table(r)}{sim}\n\n📅 <b>24 цагийн мэдээ</b>\n{events_text()}\n\n📰 <b>Гарчиг</b>\n{news_text()}")


JOB_NAMES = {"tick": "Үнэ, холболт", "trade": "Арилжааны хяналт", "m15": "15 минутын үнэ", "prices": "Үнийн түүх", "news": "Мэдээ",
             "fred": "Өгөөж, VIX", "cot": "Фьючерс (COT)", "calendar": "Календарь", "backup": "Нөөц хуулбар"}


def status():
    rows = {r["name"]: r for r in db.q("SELECT * FROM jobs")}
    out = []
    for k, name in JOB_NAMES.items():
        r = rows.get(k)
        if not r:
            out.append(f"⚪ {name}: ажиллаагүй")
        elif r["fails"]:
            out.append(f"🔴 {name}: {esc(r['error'] or '')[:120]}")
        else:
            out.append(f"🟢 {name}: {ub(r['last_ok'], '%m/%d %H:%M')}")
    n = db.q("SELECT COUNT(*) n FROM snapshots")[0]["n"]
    return ("⚙️ <b>Төлөв</b>\n" + "\n".join(out) +
            f"\n\nЗах зээл: {'нээлттэй' if C.market_open() else 'хаалттай'}\nХадгалсан бүртгэл: {n}"
            f"\nAI мэдээ ангилал: {'асаалттай' if C.ANTHROPIC_API_KEY else 'унтраалттай'}")
