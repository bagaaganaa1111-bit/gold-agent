"""Таамгийг бодит үнэтэй тулгаж хэмжих, 7 хоногийн ахиц, сарын сайжруулалт."""
import json
from datetime import timedelta

import config as C
import db
import net

H = 5


def settle():
    """5 арилжааны өдөр өнгөрсөн таамаг бүрийг дүгнэнэ. Арилжаанд ороогүй таамаг ч орно."""
    for f in db.q("SELECT * FROM forecasts WHERE up IS NULL"):
        b = db.q("SELECT ts,c FROM prices WHERE symbol=? AND tf='D1' AND ts>? ORDER BY ts LIMIT ?", (C.GOLD_SYMBOL, f["ts"], H))
        if len(b) == H:
            db.run("UPDATE forecasts SET up=?, exit=? WHERE slot=?", (int(b[-1]["c"] > f["price"]), b[-1]["c"], f["slot"]))


def brier(rows, key="p"):
    return sum((r[key] - r["up"]) ** 2 for r in rows) / len(rows) if rows else None


def stats():
    f = db.q("SELECT * FROM forecasts WHERE up IS NOT NULL ORDER BY ts")
    t = db.q("SELECT * FROM trades WHERE status='closed' ORDER BY closed")
    eq = peak = dd = 0.0
    for x in t:
        eq += x["pnl"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return f, t, dd


def weekly():
    f, t, dd = stats()
    week = (C.now() - timedelta(days=7)).isoformat()
    tw = [x for x in t if x["closed"] > week]
    out = [f"📈 <b>7 хоногийн ахиц</b> {C.now().astimezone(C.UB):%Y-%m-%d}\n",
           f"Энэ 7 хоног: {len(tw)} арилжаа, <b>{sum(x['pnl'] for x in tw):+.2f}$</b>",
           f"Нийт: {len(t)} арилжаа, {sum(x['pnl'] > 0 for x in t)} ашигтай, <b>{sum(x['pnl'] for x in t):+.2f}$</b>, их уналт −{dd:.2f}$"]
    if len(f) >= 10:
        half = len(f) // 2
        a, b, base = brier(f[:half]), brier(f[half:]), brier(f, "base")
        sure = [r for r in f if abs(r["p"] - r["base"]) >= .03]
        hit = sum((r["p"] > r["base"]) == bool(r["up"]) for r in sure)
        out += [f"\n<b>Таамгийн чанар</b> ({len(f)} таамаг)\nBrier: эхний хагас {a:.3f} → сүүлийн хагас {b:.3f} (бага нь сайн)",
                f"Хүчин зүйлгүй энгийн таамаг: {base:.3f}"]
        if sure:
            out.append(f"Чиглэл таарсан: {hit}/{len(sure)} ({hit / len(sure) * 100:.0f}%)")
        first = f[0]
        out.append(f"Зүгээр алт барьсан бол: {(f[-1]['exit'] / first['price'] - 1) * 100:+.1f}%")
        if len(f) < 200:
            v = f"⚪ <b>Дүгнэхэд эрт</b> ({len(f)}/200 таамаг). Тоо санамсаргүй хэлбэлзэж болно."
        elif brier(f) < base and b <= a:
            v = "🟢 <b>Сайжирч байна</b>, энгийн таамгаас дээр."
        elif brier(f) < base:
            v = "🟡 Энгийн таамгаас дээр ч сүүлийн үед муудсан."
        else:
            v = "🔴 Энгийн таамгаас <b>дээр биш</b>. Бодит мөнгө хэрэглэх үндэс алга."
        out.append("\n" + v)
    else:
        out.append(f"\n⚪ Дүгнэсэн таамаг {len(f)}. Таамаг бүр 5 арилжааны өдрийн дараа дүгнэгдэнэ.")
    return "\n".join(out)


def improve():
    """Сар бүр: жинг жижиг алхмаар шинэчилж, СҮҮЛИЙН 30% дээр хуучнаас дээр бол санал болгоно."""
    import numpy as np

    import factors
    f = db.q("SELECT * FROM forecasts WHERE up IS NOT NULL ORDER BY ts")
    if len(f) < 100:
        return None
    cur, keys = factors.active(), list(C.WEIGHTS)
    X = np.array([[json.loads(r["scores"]).get(k) or 0.0 for k in keys] for r in f])
    y = np.array([r["up"] for r in f], float)
    cut = int(len(f) * .7)
    train = slice(0, cut - 10)                                  # 5 өдөр давхцах таамгуудыг завсарлана (өдөрт 2)
    w0, base = np.array([cur["weights"][k] for k in keys]) / 100, cur["base"] / 100
    A = X[train].T @ X[train] / (cut - 10) + np.eye(len(keys))  # одоогийн жин рүү татна
    step = np.linalg.solve(A, X[train].T @ (y[train] - base - X[train] @ w0) / (cut - 10))
    w1 = np.clip(w0 + np.clip(step, -.01, .01), 0, .15)          # нэг удаад ±1 нэгжээс ихгүй

    def score(w):
        wd = {k: float(v) * 100 for k, v in zip(keys, w)}
        p = np.array([factors.combine(dict(zip(keys, x)), wd, cur["base"])[0] for x in X[cut:]]) / 100
        return float(np.mean((p - y[cut:]) ** 2))
    old, new = score(w0), score(w1)
    if new >= old:
        return "🔧 <b>Сарын сайжруулалт</b>\nШинэ жин хуучнаасаа дээр гарсангүй. Өөрчлөхгүй.", None
    pid = f"амьд-{C.now():%m%d%H%M}"
    db.put("weights_proposed", {"id": pid, "base": cur["base"], "weights": {k: round(float(v) * 100, 2) for k, v in zip(keys, w1)}})
    ch = "\n".join(f"{factors.NAMES[k]}: {a * 100:.1f} → <b>{b * 100:.1f}</b>" for k, a, b in zip(keys, w0, w1) if abs(a - b) > .0005)
    return (f"🔧 <b>Сарын сайжруулалт</b>\n{ch}\n\nСурахад ашиглаагүй {len(f) - cut} таамаг дээр Brier {old:.4f} → {new:.4f}\nХэрэглэх үү?",
            {"inline_keyboard": [[{"text": "✅ Хэрэглэх", "callback_data": f"use:{pid}"}, {"text": "❌ Үлдээх", "callback_data": f"keep:{pid}"}]]})


def scheduled():
    """Ням гарагийн 20:00-аас хойш 7 хоног бүр нэг удаа; сарын эхний ням гарагт сайжруулалт."""
    t = C.now().astimezone(C.UB)
    if t.weekday() != 6 or t.hour < 20:
        return
    wk = f"{t:%Y-%m-%d}"
    if db.get("weekly") != wk:
        net.send(weekly())
        db.put("weekly", wk)
    if t.day <= 7 and db.get("monthly") != f"{t:%Y-%m}":
        r = improve()
        if r:
            net.send(r[0], markup=r[1])
        db.put("monthly", f"{t:%Y-%m}")
