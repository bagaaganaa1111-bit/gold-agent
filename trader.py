"""Demo арилжаа: таамаг бүртгэх, орох, хамгаалах, хаах, тайлагнах."""
import json
import math
from datetime import datetime, timedelta

import config as C
import db
import factors
import net
import report
from broker import BrokerError, Unknown, api

NAME = {1: "ӨСӨХ талд", 2: "БУУРАХ талд"}


# ------------------------------------------------ төлөвлөгөө (цэвэр тооцоо)
def plan(score, base, bid, ask, atr, balance, spec):
    """Орох эсэх. (төлөвлөгөө, шалтгаан) буцаана: аль нэг нь None."""
    edge = score - base
    if abs(edge) < C.MIN_EDGE:
        return None, f"Давуу тал сул ({edge:+.1f}, хэрэгтэй нь ±{C.MIN_EDGE:g})"
    side = 1 if edge > 0 else 2
    p = (score if side == 1 else 100 - score) / 100
    stop = C.STOP_ATR * atr
    cost = (ask - bid) + C.COMMISSION_OZ                       # унц тутамд, орох ба гарах
    ev = (2 * p - 1) * stop - cost                              # stop ба зорилт ижил зайтай
    if ev <= 0:
        return None, f"Дундаж хүлээлт зардлын дараа эерэг биш ({ev:+.1f}$/унц)"
    if ask - bid > C.MAX_SPREAD:
        return None, f"Спред хэт өргөн ({ask - bid:.2f}$)"
    step, low = int(spec["stepVolume"]), int(spec["minVolume"])  # 100 = 1 унц
    oz = min(balance * C.RISK / (stop + cost), 2 * balance / ask)
    volume = min(math.floor(oz * 100 / step) * step, int(spec.get("maxVolume", 10 ** 9)))
    if volume < low:
        return None, "Эрсдэлийн хязгаарт хамгийн бага хэмжээ багтахгүй байна"
    oz = volume / 100
    return {"side": side, "p": p, "stop": stop, "volume": volume, "oz": oz, "entry": ask if side == 1 else bid,
            "win": oz * (stop - cost), "loss": oz * (stop + cost), "ev": oz * ev}, None


# ------------------------------------------------ хязгаарууд
def halted():
    return db.get("halt")


def halt(reason):
    db.put("halt", {"reason": reason, "at": C.now().isoformat()})


def day_key():
    """Арилжааны өдөр Нью-Йоркийн 17:00-д солигдоно."""
    return (C.now().astimezone(C.NY) + timedelta(hours=7)).date().isoformat()


def floating(pos):
    bid, ask, _ = api.quote()
    return sum((bid - p["price"] if p["side"] == 1 else p["price"] - ask) * p["volume"] / 100 for p in pos)


def check_limits(pos):
    """Өдрийн 3%, оргилоос 10%-ийн алдагдалд зогсоно."""
    equity = api.balance() + floating(pos)
    day = db.get("day")
    if not day or day["key"] != day_key():
        day = {"key": day_key(), "equity": equity}
        db.put("day", day)
    peak = max(db.get("peak", 0), equity)
    db.put("peak", peak)
    db.put("equity", equity)
    if equity <= peak * (1 - C.TOTAL_LIMIT):
        return "total", equity
    if equity <= day["equity"] * (1 - C.DAY_LIMIT):
        return "day", equity
    return None, equity


def near_news():
    now = C.now()
    r = db.q("SELECT name FROM events WHERE ts BETWEEN ? AND ?",
             ((now - timedelta(minutes=30)).isoformat(), (now + timedelta(minutes=30)).isoformat()))
    return r[0]["name"] if r else None


# ------------------------------------------------ таамаг, арилжаанд орох
def decide(slot, r):
    """Товлосон цагт: таамгаа ЗААВАЛ бүртгэнэ, нөхцөл биелвэл demo дээр орно."""
    bid, ask, age = api.quote()                                 # брокерын мэдээллийг түрүүлж авна: алдаа гарвал дахин оролдоно
    pos = api.positions()
    limit, equity = check_limits(pos)
    balance, atr, why = api.balance(), report.atr(), None
    with db.conn() as c:
        new = c.execute("INSERT OR IGNORE INTO forecasts(slot,ts,p,base,price,scores,version) VALUES(?,?,?,?,?,?,?)",
                        (slot, C.now().isoformat(), r["score"] / 100, r["base"] / 100, (bid + ask) / 2,
                         json.dumps({k: v["score"] for k, v in r["factors"].items()}), r["version"])).rowcount
    if not new:
        return
    if halted():
        why = f"Арилжаа зогссон: {halted()['reason']}"
    elif pos or db.q("SELECT 1 FROM trades WHERE status IN ('sending','open')"):
        why = "Нээлттэй арилжаа байгаа (нэг зэрэг 1)"
    elif limit:
        why = "Алдагдлын хязгаарт хүрсэн"
    elif near_news():
        why = f"Чухал мэдээтэй ойрхон: {near_news()}"
    elif r["have"] < 5:
        why = f"Өгөгдөл дутуу ({r['have']}/{len(r['factors'])})"
    elif age > 120 or not atr:
        why = "Үнэ эсвэл хэлбэлзлийн өгөгдөл хуучин"
    if not why:
        p, why = plan(r["score"], r["base"], bid, ask, atr, min(balance, equity), api.spec)
    if why:
        net.send(f"⚪ <b>Арилжаанд орсонгүй</b> ({slot[-5:]})\n{net.esc(why)}\nОноо: {r['score']:.0f}, ердийн түвшин {r['base']:.0f}")
        return
    enter(slot, r, p)


def enter(slot, r, p):
    with db.conn() as c:                                        # эхлээд бичнэ: унтарсан ч давхар захиалга гарахгүй
        tid = c.execute("INSERT INTO trades(slot,ts,side,p,volume,entry,stop,ev,factors,status) VALUES(?,?,?,?,?,?,?,?,?,'sending')",
                        (slot, C.now().isoformat(), p["side"], p["p"], p["volume"], p["entry"], p["stop"], p["ev"],
                         json.dumps({k: v["points"] for k, v in r["factors"].items()}))).lastrowid
    s = 1 if p["side"] == 1 else -1
    top = sorted(((v["points"] * s, k) for k, v in r["factors"].items()), reverse=True)
    pro = ", ".join(factors.NAMES[k] for v, k in top if v >= .5) or "—"
    con = ", ".join(factors.NAMES[k] for v, k in reversed(top) if v <= -.5) or "—"
    bal = db.get("equity") or 1
    try:
        net.send(f"🟡 <b>#{tid} XAU/USD, {NAME[p['side']]}</b> (demo)\nМагадлал: <b>{p['p'] * 100:.0f}%</b> <i>({'туршилтын' if r['version'] == 'guess' else 'түүхээр тохируулсан'})</i>\n"
                 f"Орох ~{p['entry']:,.1f} | Stop {p['entry'] - s * p['stop']:,.1f} | Зорилт {p['entry'] + s * p['stop']:,.1f}\n"
                 f"Хэмжээ: {p['oz']:g} унц\nАшиг <b>+${p['win']:.0f} (+{p['win'] / bal * 100:.1f}%)</b> | Алдагдал <b>−${p['loss']:.0f} (−{p['loss'] / bal * 100:.1f}%)</b>\n"
                 f"Дундаж хүлээлт: ~+${p['ev']:.1f}\n👍 {pro}\n👎 {con}\nХугацаа: дээд тал нь {C.HOLD_DAYS} арилжааны өдөр")
    except RuntimeError:
        pass                                                    # Telegram унасан ч demo арилжаа, бүртгэл үргэлжилнэ
    try:
        api.open(p["side"], p["volume"], p["stop"], p["stop"], f"ga-{tid}")
    except BrokerError as e:
        db.run("UPDATE trades SET status='rejected', note=? WHERE id=?", (str(e), tid))
        net.send(f"🔴 #{tid} захиалга татгалзагдлаа\n<i>{net.esc(str(e))}</i>")
        return
    except Unknown:
        pass                                                    # manage() байрлалаар тулгаж тогтооно
    manage()


# ------------------------------------------------ хяналт
def trading_days(since):
    d, n = since, 0
    while d < C.now():
        d += timedelta(days=1)
        n += d <= C.now() and d.astimezone(C.NY).weekday() < 5
    return n


def shut(t, pos, why):
    db.run("UPDATE trades SET note=? WHERE id=?", (why, t["id"]))
    try:
        api.close(pos["id"], pos["volume"])
    except Unknown:
        pass                                                    # дараагийн минутад тулгана


def manage():
    """Минут тутам: брокерын бодит байрлалтай тулгах, хамгаалах, хаах."""
    pos = {p["label"]: p for p in api.positions()}
    for t in db.q("SELECT * FROM trades WHERE status IN ('sending','open')"):
        p = pos.pop(f"ga-{t['id']}", None)
        opened = datetime.fromisoformat(t["ts"])
        if p and t["status"] == "sending":
            db.run("UPDATE trades SET status='open', position=?, entry=? WHERE id=?", (p["id"], p["price"] or t["entry"], t["id"]))
            net.send(f"🔵 #{t['id']} орлоо: {p['price']:,.2f}")
            t = db.q("SELECT * FROM trades WHERE id=?", (t["id"],))[0]
        if p:
            s = 1 if p["side"] == 1 else -1
            if not p["sl"] or not p["tp"]:                      # хамгаалалтгүй байрлал үлдээхгүй
                try:
                    api.protect(p["id"], p["price"] - s * t["stop"], p["price"] + s * t["stop"])
                except (BrokerError, Unknown):
                    shut(t, p, "хамгаалалт тавигдсангүй")
                    net.send(f"🛑 #{t['id']}: stop тавигдаагүй тул хаалаа")
            elif halted() and halted().get("close"):
                shut(t, p, "зогсоосон")
            elif trading_days(opened) >= C.HOLD_DAYS:
                shut(t, p, "хугацаа дууссан")
        elif t["status"] == "sending":
            if C.now() - opened > timedelta(minutes=3):          # явсан эсэх нь тодорхойгүй байсан: байрлал алга
                db.run("UPDATE trades SET status='rejected', note='байрлал үүсээгүй' WHERE id=?", (t["id"],))
                net.send(f"⚪ #{t['id']} захиалга биелээгүй")
        else:
            r = api.closed(t["position"], int(opened.timestamp() * 1000) - 60000)
            if r:
                finish(t, r)
    for label, p in pos.items():                                # бааз сэргээгдсэн г.м. үед эзэнгүй үлдсэн байрлал
        key = f"orphan:{p['id']}"
        if not db.get(key):
            db.put(key, 1)
            net.send(f"⚠️ Бүртгэлгүй demo байрлал ({net.esc(label)}) олдсон тул хааж байна")
        try:
            api.close(p["id"], p["volume"])
        except Unknown:
            pass
    open_now = api.positions()
    limit, equity = check_limits(open_now)
    if limit == "total" and not halted():
        halt("нийт алдагдал 10%-д хүрсэн")
        db.put("halt", {**db.get("halt"), "close": True})
        net.send(f"🛑 <b>Нийт алдагдал 10%-д хүрлээ.</b> Арилжааг зогсоож, байрлалыг хааж байна.\nҮлдэгдэл: ${equity:,.0f}")
    elif limit == "day" and db.get("day_alert") != day_key():
        db.put("day_alert", day_key())
        net.send("🟠 Өнөөдөр 3% алдсан тул маргааш хүртэл шинэ арилжаанд орохгүй.")


def finish(t, r):
    s = 1 if t["side"] == 1 else -1
    why = t["note"] or ("зорилтод хүрсэн" if (r["price"] - t["entry"]) * s > 0 else "stop-д хүрсэн")
    db.run("UPDATE trades SET status='closed', exit=?, pnl=?, closed=?, note=? WHERE id=?",
           (r["price"], r["pnl"], datetime.fromtimestamp(r["at"], C.UTC).isoformat(), why, t["id"]))
    up = r["price"] > t["entry"]
    f = json.loads(t["factors"])
    good = [factors.NAMES[k] for k, v in f.items() if abs(v) >= .5 and (v > 0) == up]
    bad = [factors.NAMES[k] for k, v in f.items() if abs(v) >= .5 and (v > 0) != up]
    bal = api.balance()
    n = db.q("SELECT COUNT(*) n, SUM(pnl>0) w, SUM(pnl) s FROM trades WHERE status='closed'")[0]
    net.send(f"{'✅' if r['pnl'] > 0 else '❌'} <b>#{t['id']} хаагдлаа: {r['pnl']:+.2f}$ ({r['pnl'] / (bal - r['pnl']) * 100:+.2f}%)</b>, зардал хассан\n"
             f"{t['entry']:,.2f} → {r['price']:,.2f}, {why}\nТаарсан: {', '.join(good) or '—'}\nТаараагүй: {', '.join(bad) or '—'}\n\n"
             f"Нийт {n['n']} арилжаа, {n['w']} ашигтай, {n['s']:+.2f}$. Үлдэгдэл ${bal:,.0f}")


def text():
    h = halted()
    out = ["💼 <b>Demo арилжаа</b>", f"🛑 Зогссон: {net.esc(h['reason'])}" if h else "🟢 Ажиллаж байна"]
    if db.get("equity"):
        out.append(f"Үлдэгдэл: ${db.get('equity'):,.0f}")
    for t in db.q("SELECT * FROM trades WHERE status IN ('sending','open')"):
        k = db.get("tick") or {}
        s = 1 if t["side"] == 1 else -1
        now = (k["bid"] if s == 1 else k["ask"]) if k else t["entry"]
        out.append(f"\n🔵 #{t['id']} {NAME[t['side']]}, {t['volume'] / 100:g} унц\n{t['entry']:,.2f} → {now:,.2f}: <b>{(now - t['entry']) * s * t['volume'] / 100:+.2f}$</b>")
    last = db.q("SELECT * FROM trades WHERE status='closed' ORDER BY closed DESC LIMIT 5")
    if last:
        out.append("\n<b>Сүүлийн арилжаанууд</b>")
        out += [f"{'✅' if t['pnl'] > 0 else '❌'} #{t['id']} {t['pnl']:+.2f}$, {net.esc(t['note'] or '')}" for t in last]
    return "\n".join(out)
