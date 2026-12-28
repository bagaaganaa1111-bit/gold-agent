"""Хүчин зүйлсийн харьцуулалт. Оноо бүр -1..+1 (+ нь алтанд эерэг), жингээр үржиж нэгтгэнэ."""
import json
import math
from datetime import date, timedelta

import config as C
import db

NAMES = {"trend": "Тренд, момент", "risk": "Эрсдэл, мэдээ", "usd": "Доллар", "real_yield": "Бодит өгөөж",
         "central_bank": "Төв банк", "etf": "ETF урсгал", "positioning": "Фьючерсийн байрлал"}


def zmove(x, n=20):
    """Сүүлийн n өдрийн өөрчлөлт, ердийн хэлбэлзэлтэй нь харьцуулснаар."""
    if len(x) < 60:
        return None
    d = [b - a for a, b in zip(x[-251:-1], x[-250:])] if len(x) > 251 else [b - a for a, b in zip(x, x[1:])]
    mean = math.fsum(d) / len(d)
    sd = math.sqrt(math.fsum((v - mean) ** 2 for v in d) / len(d))
    return (x[-1] - x[-1 - n]) / (sd * math.sqrt(n)) if sd else 0.0


# --- Цэвэр томьёо: амьд болон түүхэн тооцоо хоёулаа эдгээрийг ашиглана ---
def s_trend(closes):
    z = zmove([math.log(v) for v in closes])
    if z is None:
        return None
    return 0.7 * math.tanh(z) + (0.3 if closes[-1] > sum(closes[-50:]) / 50 else -0.3)


def s_usd(index):
    z = zmove([math.log(v) for v in index])
    return None if z is None else -math.tanh(z)


def s_yield(values):
    z = zmove(values)
    return None if z is None else -math.tanh(z)


def s_vix(values):
    z = zmove(values, 5)
    return None if z is None else math.tanh(z)


def s_positioning(v):
    """Зөвхөн туйлын үед эсрэг дохио өгнө. Хоёр дахь утга нь 3 жилийн перцентиль."""
    v = v[-156:]
    if len(v) < 100:
        return None, None
    p = sum(x <= v[-1] for x in v) / len(v)
    return (-(p - 0.8) / 0.2 if p > 0.8 else (0.2 - p) / 0.2 if p < 0.2 else 0.0), p


def combine(scores, weights, base=50.0):
    """Оноо * жин, доллар ба өгөөжийн нийлбэр хязгаартай."""
    pts = {k: (0.0 if v is None else v * weights[k]) for k, v in scores.items()}
    both = pts.get("usd", 0) + pts.get("real_yield", 0)
    if abs(both) > C.RATES_USD_CAP:
        for k in ("usd", "real_yield"):
            pts[k] *= C.RATES_USD_CAP / abs(both)
    return max(30.0, min(70.0, base + sum(pts.values()))), pts


def _fresh(last_date, days):
    return (C.now().date() - date.fromisoformat(last_date[:10])).days <= days


def _price_fresh(sym):
    r = db.q("SELECT MAX(ts) t FROM prices WHERE symbol=? AND tf='D1'", (sym,))[0]["t"]
    return bool(r) and _fresh(r, 6)


def trend():
    x = db.closes(C.GOLD_SYMBOL)
    score = s_trend(x)
    if score is None or not _price_fresh(C.GOLD_SYMBOL):
        return None
    above = x[-1] > sum(x[-50:]) / 50
    pct = (x[-1] / x[-21] - 1) * 100
    return score, f"20 өдөрт {pct:+.1f}%, 50 өдрийн дунджаас {'дээш' if above else 'доош'}"


def dxy():
    """ICE долларын индексийн томьёогоор хослолуудаас тооцно."""
    w = {"EURUSD": -0.576, "USDJPY": 0.136, "GBPUSD": -0.119, "USDCAD": 0.091, "USDSEK": 0.042, "USDCHF": 0.036}
    if not all(_price_fresh(s) for s in w):
        return []
    data = {s: {r["ts"]: r["c"] for r in db.q(
        "SELECT ts, c FROM prices WHERE symbol=? AND tf='D1' ORDER BY ts DESC LIMIT 300", (s,))} for s in w}
    days = sorted(set.intersection(*(set(v) for v in data.values())))
    return [50.14348112 * math.prod(data[s][d] ** p for s, p in w.items()) for d in days]


def usd():
    x = dxy()
    score = s_usd(x) if x else None
    if score is None:
        return None
    return score, f"Индекс {x[-1]:.1f}, 20 өдөрт {(x[-1] / x[-21] - 1) * 100:+.1f}%"


def real_yield():
    s = db.series("DFII10")
    score = s_yield([v for _, v in s])
    if score is None or not _fresh(s[-1][0], 7):
        return None
    return score, f"{s[-1][1]:.2f}%, 20 өдөрт {s[-1][1] - s[-21][1]:+.2f}"


def risk():
    parts, text = [], []
    s = db.series("VIXCLS")
    vix = s_vix([v for _, v in s])
    if vix is not None and _fresh(s[-1][0], 7):
        parts.append(vix)
        text.append(f"VIX {s[-1][1]:.1f}")
    since = (C.now() - timedelta(hours=24)).isoformat()
    n = db.q("SELECT direction d, impact i FROM news WHERE ts>? AND impact>0", (since,))
    if n:
        parts.append(sum(r["d"] * r["i"] for r in n) / sum(r["i"] for r in n))
        text.append(f"{len(n)} мэдээ")
    return (sum(parts) / len(parts), ", ".join(text)) if parts else None


def positioning():
    s = db.series("COT_NET", 156)
    if len(s) < 100 or not _fresh(s[-1][0], 14):
        return None
    score, p = s_positioning([x for _, x in s])
    return score, f"3 жилийн {p * 100:.0f}-р перцентиль"


def _manual(key):
    def f():
        x = json.loads((C.BASE / "manual.json").read_text(encoding="utf-8-sig")).get(key) or {}
        if x.get("score") is None or not _fresh(x["as_of"], x.get("valid_days", 150)):
            return None
        return max(-1.0, min(1.0, float(x["score"]))), str(x.get("text", ""))
    return f


CALC = {"trend": trend, "risk": risk, "usd": usd, "real_yield": real_yield,
        "central_bank": _manual("central_bank"), "etf": _manual("etf"), "positioning": positioning}


def compute():
    out = {}
    for k, f in CALC.items():
        try:
            r = f()
        except Exception as e:
            r = None
            out[k] = {"text": f"алдаа: {type(e).__name__}"}
        if r is None:
            out[k] = {"score": None, "points": 0.0, "text": out.get(k, {}).get("text", "өгөгдөл алга/хуучирсан")}
        else:
            out[k] = {"score": round(r[0], 3), "points": 0.0, "text": r[1]}
    w = active()
    total, pts = combine({k: v["score"] for k, v in out.items()}, w["weights"], w["base"])
    for k, v in out.items():
        v["points"] = round(pts[k], 1)
    return {"score": round(total, 1), "base": w["base"], "version": w["id"], "factors": out,
            "have": sum(v["score"] is not None for v in out.values())}


def active():
    """Одоо хэрэглэж буй жин: таны зөвшөөрсөн, эсвэл анхны таамаг."""
    return db.get("weights") or {"id": "guess", "weights": C.WEIGHTS, "base": 50.0}


def history_features():
    """Төстэй өдөр хайхад зориулсан, мэдээгүй цэвэр оноо."""
    s = {k: [v for _, v in db.series(n)] for k, n in (("y", "DFII10"), ("v", "VIXCLS"), ("p", "COT_NET"))}
    x = dxy()
    return {"trend": s_trend(db.closes(C.GOLD_SYMBOL)), "risk": s_vix(s["v"]), "usd": s_usd(x) if x else None,
            "real_yield": s_yield(s["y"]), "positioning": s_positioning(s["p"])[0]}


def snapshot(slot):
    """Цагийн тэмдэгтэй, засах боломжгүй бүртгэл. Дараагийн шатанд таамгийг шалгах суурь болно."""
    t = db.get("tick")
    if not t:
        raise RuntimeError("Үнэ алга тул бүртгэл хийсэнгүй")
    r = compute()
    with db.conn() as c:
        c.execute("INSERT OR IGNORE INTO snapshots(ts,slot,price,score,factors) VALUES(?,?,?,?,?)",
                  (C.now().isoformat(), slot, (t["bid"] + t["ask"]) / 2, r["score"],
                   json.dumps({**r["factors"], "_weights": r["version"], "_base": r["base"]}, ensure_ascii=False)))
    return r
