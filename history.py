"""Түүхийн судалгаа. Аль хүчин зүйл алтны дараагийн 5 хоногийг үнэхээр заадгийг шалгана.
  python history.py           татаж, судалж, тайлан илгээх (дахин ажиллуулбал хадгалсан дүнг харуулна)
  python history.py --again   дахин судлах. Сүүлийн шалгалтыг хэдэн удаа үзсэнийг тоолно
AI ашиглахгүй: загвар түүхийг аль хэдийн мэддэг тул дүнг хуурамчаар сайжруулна.
"""
import json
import math
import sqlite3
import sys
from bisect import bisect_right
from datetime import date, datetime, timedelta

import numpy as np

import config as C
import db
import factors
import net
from broker import NotDemo, api

PATH = C.DB_PATH.with_name("history.db")
KEYS = ["trend", "risk", "usd", "real_yield", "positioning"]
H = 5                                   # таамаглах хугацаа, арилжааны өдөр
TRAIN_END, VALID_END = "2018-12-31", "2023-12-31"
COST = 0.0002                           # спред + шимтгэл + гулсалт (ойролцоогоор $0.7/унц)
SWAP_LONG = 0.00015                     # long байрлалын хоногийн хүү, таамаглал
# Засгийн газрын хаалтын үед COT хойшилсон тул тухайн үеийг ашиглахгүй
COT_GAPS = [("2013-10-01", "2013-11-15"), ("2018-12-22", "2019-03-15"), ("2025-10-01", "2026-01-31")]
# federalreserve.gov
FOMC = """2021-01-27 2021-03-17 2021-04-28 2021-06-16 2021-07-28 2021-09-22 2021-11-03 2021-12-15
2022-01-26 2022-03-16 2022-05-04 2022-06-15 2022-07-27 2022-09-21 2022-11-02 2022-12-14
2023-02-01 2023-03-22 2023-05-03 2023-06-14 2023-07-26 2023-09-20 2023-11-01 2023-12-13
2024-01-31 2024-03-20 2024-05-01 2024-06-12 2024-07-31 2024-09-18 2024-11-07 2024-12-18
2025-01-29 2025-03-19 2025-05-07 2025-06-18 2025-07-30 2025-09-17 2025-10-29 2025-12-10
2026-01-28 2026-03-18 2026-04-29 2026-06-17 2026-07-29 2026-09-16 2026-10-28 2026-12-09""".split()


# ---------------------------------------------------------------- өгөгдөл
def daily_bars(base):
    """Өдрийн лаа {огноо: (нээлт, хаалт)}. Лаа Нью-Йоркийн 17:00-д нээгддэг тул +7 цагаар арилжааны өдрийг олно."""
    out = {}
    for t, o, _, _, c in api.bars(base, "D1", 6000):
        d = (datetime.fromtimestamp(t, C.NY).replace(tzinfo=None) + timedelta(hours=7)).date()
        if d.weekday() < 5:
            out[d.isoformat()] = (o, c)
    if not out:
        raise RuntimeError(f"{base} түүх ирсэнгүй")
    return out


def fred_series(sid):
    r = net.fetch("https://api.stlouisfed.org/fred/series/observations",
                  {"series_id": sid, "api_key": C.FRED_API_KEY, "file_type": "json", "observation_start": "2003-01-01"})
    return sorted((o["date"], float(o["value"])) for o in r.json()["observations"] if o["value"] != ".")


def cot_series():
    r = net.fetch("https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
                  {"cftc_contract_market_code": "088691", "$limit": 5000, "$order": "report_date_as_yyyy_mm_dd"})
    return sorted((x["report_date_as_yyyy_mm_dd"][:10],
                   (int(x["m_money_positions_long_all"]) - int(x["m_money_positions_short_all"])) / int(x["open_interest_all"]))
                  for x in r.json())


def release_days(rid):
    r = net.fetch("https://api.stlouisfed.org/fred/release/dates",
                  {"release_id": rid, "api_key": C.FRED_API_KEY, "file_type": "json", "sort_order": "asc"})
    return sorted({x["date"][:7]: x["date"] for x in r.json()["release_dates"]}.values())   # сард нэг


def dollar_index(fx):
    w = {"EURUSD": -0.576, "USDJPY": 0.136, "GBPUSD": -0.119, "USDCAD": 0.091, "USDSEK": 0.042, "USDCHF": 0.036}
    days = sorted(set.intersection(*(set(v) for v in fx.values())))
    return [(d, 50.14348112 * math.prod(fx[s][d][1] ** p for s, p in w.items())) for d in days]


# ---------------------------------------------------------------- хүснэгт
def build(gold, usd, real, vix, cot):
    """Өдөр бүрийн хаалтад МЭДЭГДЭЖ БАЙСАН мэдээллээр оноо, дараагийн H өдрийн өгөөжийг тооцно.
    Бодит өгөөж, VIX нэг өдөр хоцорно. COT мягмарын байдал тул 6 хоногоор хойшлуулна (баасанд гардаг)."""
    days = sorted(gold)
    close = [gold[d][1] for d in days]
    dates = {n: [d for d, _ in s] for n, s in (("u", usd), ("r", real), ("v", vix), ("c", cot))}
    vals = {n: [v for _, v in s] for n, s in (("u", usd), ("r", real), ("v", vix), ("c", cot))}

    def past(n, limit, size, stale):
        i = bisect_right(dates[n], limit)
        if not i or (date.fromisoformat(limit) - date.fromisoformat(dates[n][i - 1])).days > stale:
            return []
        return vals[n][max(0, i - size):i]

    rows = []
    for i, d in enumerate(days):
        if i < 260:
            continue
        day = date.fromisoformat(d)
        prev = (day - timedelta(days=1)).isoformat()
        c = [] if any(a <= d <= b for a, b in COT_GAPS) else past("c", (day - timedelta(days=6)).isoformat(), 156, 10)
        v = past("v", prev, 300, 7)
        x = {"trend": factors.s_trend(close[i - 259:i + 1]), "risk": factors.s_vix(v),
             "usd": factors.s_usd(past("u", d, 300, 4)), "real_yield": factors.s_yield(past("r", prev, 300, 7)),
             "positioning": factors.s_positioning(c)[0]}
        # орох үнэ: маргаашийн нээлт. Гарах үнэ: H дахь өдрийн хаалт
        fwd = {h: math.log(close[i + h] / gold[days[i + 1]][0]) if i + h < len(days) else None for h in (1, H)}
        rows.append({"d": d, "x": x, "f1": fwd[1], "f": fwd[H], "bull": close[i] > sum(close[i - 199:i + 1]) / 200,
                     "vix": v[-1] if v else None, "move": abs(close[i] / close[i - 1] - 1), "i": i})
    return rows


# ---------------------------------------------------------------- статистик
def matrix(rows):
    return np.array([[0.0 if r["x"][k] is None else r["x"][k] for k in KEYS] for r in rows]), np.array([r["f"] for r in rows])


def ranks(a):
    _, inv, cnt = np.unique(a, return_inverse=True, return_counts=True)
    end = np.cumsum(cnt)
    return (end - (cnt - 1) / 2)[inv]


def ic(a, b):
    """Эрэмбийн корреляц: оноо өндөр үед алт дараа нь илүү өссөн үү."""
    if len(a) < 60 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return 0.0
    return float(np.corrcoef(ranks(a), ranks(b))[0, 1])


def blocks(n, rng, size=20):
    """Давхцсан 5 хоногууд хоорондоо хамааралтай тул дан өдрөөр биш, блокоор түүвэрлэнэ."""
    st = rng.integers(0, max(1, n - size), math.ceil(n / size))
    return (st[:, None] + np.arange(size)).ravel()[:n] % n


def interval(fn, n, reps=600, seed=7):
    rng = np.random.default_rng(seed)
    return np.percentile([fn(blocks(n, rng)) for _ in range(reps)], [2.5, 97.5])


def fit(X, y, lam):
    """Хоригтой (сөрөг биш жин) ridge. Буцаах утга нь агентын хувийн нэгж дэх жин."""
    base = y.mean()
    A, b = X.T @ X / len(y) + lam * np.eye(X.shape[1]), X.T @ (y - base) / len(y)
    w, step = np.zeros(X.shape[1]), 1 / np.linalg.eigvalsh(A)[-1]
    for _ in range(3000):
        w = np.maximum(0, w - step * (A @ w - b))
    return w * 100, base * 100


def predict(X, w, base):
    wd = dict(zip(KEYS, w))
    return np.array([factors.combine(dict(zip(KEYS, x)), wd, base)[0] for x in X]) / 100


def brier(p, y):
    return float(np.mean((p - y) ** 2))


def trade(p, base, f):
    """5 хоног тутам нэг, давхцахгүй виртуал арилжаа. Зардал, long-ийн хүү хассан."""
    net_r = [(math.expm1(f[i]) - COST - SWAP_LONG * 7) if p[i] >= base + .03 else (-math.expm1(f[i]) - COST)
             for i in range(0, len(p), H) if abs(p[i] - base) >= .03 - 1e-12]
    if not net_r:
        return {"n": 0, "win": 0, "avg": 0, "total": 0, "dd": 0}
    eq = np.cumprod(1 + np.array(net_r))
    return {"n": len(net_r), "win": float(np.mean(np.array(net_r) > 0) * 100), "avg": float(np.mean(net_r) * 100),
            "total": float((eq[-1] - 1) * 100), "dd": float((1 - eq / np.maximum.accumulate(np.r_[1, eq])[1:]).max() * 100)}


def split(rows):
    full = [r for r in rows if r["f"] is not None and sum(v is not None for v in r["x"].values()) >= 4]
    a = [r for r in full if r["d"] <= TRAIN_END]
    b = [r for r in full if TRAIN_END < r["d"] <= VALID_END]
    c = [r for r in full if r["d"] > VALID_END]
    short = len(a) < 1000 or len(b) < 250 or len(c) < 250
    if short:                                       # брокерын түүх богино бол хувиар хуваана
        n = len(full)
        if n < 1000:
            raise RuntimeError(f"Түүх хэт богино: {n} өдөр (1000-аас доошгүй хэрэгтэй)")
        a, b, c = full[:int(n * .55)], full[int(n * .55):int(n * .8)], full[int(n * .8):]
    return a[:-H], b[:-H], c, short                 # зааг дээрх 5 хоногийн үр дүн дараагийн хэсэг рүү орохгүй


def analyse(rows):
    tr, va, te, short = split(rows)
    pre = tr + va
    (Xt, ft), (Xv, fv), (Xp, fp), (Xe, fe) = map(matrix, (tr, va, pre, te))
    yt, yv, yp, ye = ((f > 0).astype(float) for f in (ft, fv, fp, fe))

    facts = {}
    for j, k in enumerate(KEYS):                    # дүгнэлтэд сүүлийн шалгалтын хугацааг ОРУУЛАХГҮЙ
        lo, hi = interval(lambda i: ic(Xp[i, j], fp[i]), len(fp))
        a, b = ic(Xt[:, j], ft), ic(Xv[:, j], fv)
        strong = np.abs(Xp[:, j]) > .3
        f1 = np.array([r["f1"] for r in pre])
        reg = {}
        for name, mask in (("өсөх үе", [r["bull"] for r in pre]), ("буурах үе", [not r["bull"] for r in pre]),
                           ("хямрал (VIX 25+)", [(r["vix"] or 0) > 25 for r in pre])):
            mask = np.array(mask)
            if mask.sum() >= 200:
                reg[name] = round(ic(Xp[mask, j], fp[mask]), 3)
        facts[k] = {"ic": round(ic(Xp[:, j], fp), 3), "lo": round(float(lo), 3), "hi": round(float(hi), 3),
                    "train": round(a, 3), "valid": round(b, 3), "ic1": round(ic(Xp[:, j], f1), 3),
                    "hit": round(float(np.mean((Xp[strong, j] > 0) == (fp[strong] > 0)) * 100), 1) if strong.sum() > 50 else None,
                    "n": int(strong.sum()), "regimes": reg,
                    "verdict": "good" if lo > 0 and a > 0 and b > 0 else "weak" if a > 0 and b > 0 else "none"}

    use = np.array([facts[k]["verdict"] != "none" for k in KEYS], float)
    grid = {}
    for lam in (.1, .3, 1, 3, 10, 100):
        w, base = fit(Xt * use, yt, lam)
        grid[lam] = brier(predict(Xv, w, base), yv)
    lam = min(grid, key=grid.get)
    w, base = fit(Xp * use, yp, lam)
    guess = [C.WEIGHTS[k] for k in KEYS]

    # --- Сүүлийн шалгалт: энэ мөрөөс дээш te ашиглаагүй ---
    pn, pg, pb = predict(Xe, w, base), predict(Xe, guess, 50.0), np.full(len(ye), base / 100)
    diff = lambda q: [round(float(v), 5) for v in interval(lambda i: brier(pn[i], ye[i]) - brier(q[i], ye[i]), len(ye))]
    knn = [(similar(x, rows, r["i"], base)[0], y) for x, r, y in list(zip([r["x"] for r in te], te, ye))[::H]]
    kp, ky = (np.array(v) for v in zip(*knn))
    test = {"from": te[0]["d"], "to": te[-1]["d"], "n": len(te), "up": round(float(ye.mean() * 100), 1),
            "new": brier(pn, ye), "guess": brier(pg, ye), "base": brier(pb, ye),
            "vs_base": diff(pb), "vs_guess": diff(pg), "trade": trade(pn, base / 100, fe), "trade_guess": trade(pg, .5, fe),
            "hold": round(float(math.expm1(fe[::H].sum()) * 100), 1),
            "knn": brier(kp, ky), "knn_base": brier(np.full(len(ky), base / 100), ky)}
    return {"facts": facts, "weights": {k: round(float(v), 1) for k, v in zip(KEYS, w)}, "base": round(float(base), 1),
            "lam": lam, "test": test, "short": short, "train": [tr[0]["d"], tr[-1]["d"], len(tr)],
            "valid": [va[0]["d"], va[-1]["d"], len(va)]}


def similar(x, rows, now_i, base, k=20):
    """Хамгийн төстэй k өдөр. Үр дүн нь now_i-аас өмнө мэдэгдсэн өдрүүдээс л сонгоно."""
    keys = [q for q in KEYS if x.get(q) is not None]
    if len(keys) < 4:
        return base / 100, []
    pool = [r for r in rows if r["i"] + H <= now_i and r["f"] is not None and all(r["x"][q] is not None for q in keys)]
    if len(pool) < 500:
        return base / 100, []
    dist = ((np.array([[r["x"][q] for q in keys] for r in pool]) - np.array([x[q] for q in keys])) ** 2).sum(1)
    out = []
    for j in np.argsort(dist, kind="stable"):
        if all(abs(pool[j]["i"] - o["i"]) >= 10 for o in out):      # нэг үйл явдлыг олон дахин тоолохгүй
            out.append(pool[j])
            if len(out) == k:
                break
    up = sum(o["f"] > 0 for o in out)
    return (up + 20 * base / 100) / (len(out) + 20), out


def event_moves(rows, days):
    mv = {r["d"]: r["move"] for r in rows}
    allev = set().union(*days.values())
    normal = np.mean([v for d, v in mv.items() if d not in allev]) * 100
    out = {"Ердийн өдөр": [round(float(normal), 2), len(mv)]}
    for name, ds in days.items():
        v = [mv[d] for d in ds if d in mv]
        if len(v) >= 20:
            out[name] = [round(float(np.mean(v) * 100), 2), len(v)]
    return out


# ---------------------------------------------------------------- хадгалалт, тайлан
def store(rows=None, result=None):
    PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(PATH, timeout=15)
    try:
        with c:
            c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
            for k, v in (("rows", rows), ("result", result)):
                if v is not None:
                    c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))
    finally:
        c.close()


def load(k):
    if not PATH.exists():
        return None
    c = sqlite3.connect(PATH, timeout=15)
    try:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None
    finally:
        c.close()


def similar_line(x):
    rows, res = load("rows"), load("result")
    if not rows or not res:
        return ""
    _, s = similar(x, rows, 10 ** 9, res["base"])
    if len(s) < 20:
        return ""
    f = [math.expm1(r["f"]) * 100 for r in s]
    t = res["test"]
    note = "" if t["knn"] < t["knn_base"] else "\n<i>Шалгалтад энэ арга таамаглалд тусалаагүй. Зөвхөн лавлагаа.</i>"
    return (f"\n\n📚 <b>Төстэй 20 өдөр</b>\n{H} хоногийн дараа {sum(v > 0 for v in f)} нь өссөн. "
            f"Дундаж {np.mean(f):+.1f}%, хамгийн муу {min(f):+.1f}%, хамгийн сайн {max(f):+.1f}%{note}")


def verdict(t):
    if t["vs_base"][1] < 0:
        return "🟢 Шинэ жин энгийн таамгаас <b>илт дээр</b> байлаа."
    if t["new"] < t["base"]:
        return "🟡 Бага зэрэг дээр ч <b>санамсаргүй байх боломжтой</b>."
    return "🔴 Хүчин зүйлс энгийн таамгаас <b>дээр байж чадсангүй</b>. Дохиог арилжааны үндэс болгож болохгүй."


def text(res):
    icon = {"good": "🟢", "weak": "🟡", "none": "🔴"}
    say = {"good": "тогтвортой заасан", "weak": "сул, баталгаагүй", "none": "заагаагүй"}
    t, old = res["test"], C.WEIGHTS
    lines = []
    for k, f in sorted(res["facts"].items(), key=lambda x: -x[1]["ic"]):
        hit = f", чиглэл {f['hit']:.0f}% таарсан" if f["hit"] is not None else ""
        lines.append(f"{icon[f['verdict']]} {factors.NAMES[k]}: {say[f['verdict']]}{hit}\n     жин {old[k]} → <b>{res['weights'][k]:g}</b>")
    ev = "\n".join(f"• {k}: ±{v[0]:.2f}%" for k, v in res["events"].items())
    short = "\n⚠️ Брокерын түүх богино тул он биш, хувиар хуваасан." if res["short"] else ""
    again = f"\n⚠️ Энэ хугацааг {res['looks']} дахь удаагаа шалгаж байна. Олон шалгах тусам дүнд итгэх итгэл буурна." if res["looks"] > 1 else ""
    tr = t["trade"]
    sim = (f"Виртуал {tr['n']} арилжаа: ашигтай {tr['win']:.0f}%, нийт <b>{tr['total']:+.1f}%</b>, их уналт −{tr['dd']:.1f}%"
           if tr["n"] else "Дохио хэт сул тул нэг ч арилжаа хийгээгүй")
    return (f"📚 <b>Түүхийн судалгаа</b>\nСурсан: {res['train'][0][:4]}–{res['train'][1][:4]}, тохируулсан: "
            f"{res['valid'][0][:4]}–{res['valid'][1][:4]}, шалгасан: {t['from'][:7]} – {t['to'][:7]}{short}{again}\n\n"
            f"<b>{H} хоногийн үнийг хэр заасан бэ</b>\n" + "\n".join(lines) +
            f"\n\n<b>Сүүлийн шалгалт</b> ({t['n']} өдөр)\nBrier: шинэ {t['new']:.4f}, хуучин жин {t['guess']:.4f}, "
            f"хүчин зүйлгүй {t['base']:.4f} (бага нь сайн)\n{sim}\nЗүгээр алт барьсан бол: {t['hold']:+.1f}%\n{verdict(t)}\n\n"
            f"<b>Мэдээний өдрийн дундаж хөдөлгөөн</b>\n{ev}\n\n"
            "<i>Төв банк, ETF, мэдээний гарчгийг түүхээр шалгаагүй. Өнгөрсөн дүн ирээдүйг баталгаажуулахгүй.</i>")


def propose(res):
    """Шинэ жин хуучнаас дээр гарсан үед л санал болгоно. Хэрэглэх эсэхийг хэрэглэгч шийднэ."""
    if res["test"]["new"] >= res["test"]["guess"]:
        return "\n\nШинэ жин одоогийнхоос дээр гараагүй тул <b>солихыг санал болгохгүй</b>.", None
    top = max(res["weights"].values())
    w = {**res["weights"], **{k: min(C.WEIGHTS[k], top) for k in ("central_bank", "etf")}}   # шалгаагүй нь давамгайлахгүй
    pid = f"түүх-{C.now():%m%d%H%M}"
    db.put("weights_proposed", {"id": pid, "weights": w, "base": res["base"]})
    return ("\n\nШинэ жинг хэрэглэх үү?",
            {"inline_keyboard": [[{"text": "✅ Хэрэглэх", "callback_data": f"use:{pid}"},
                                  {"text": "❌ Үлдээх", "callback_data": f"keep:{pid}"}]]})


def study():
    print("1/3 Түүх татаж байна (хэдэн минут болно)...")
    gold = daily_bars(C.GOLD_SYMBOL)
    usd = dollar_index({s: daily_bars(s) for s in C.FX})
    real, vix, cot = fred_series("DFII10"), fred_series("VIXCLS"), cot_series()
    days = {"Инфляц (CPI)": release_days(10), "Ажил эрхлэлт (NFP)": release_days(50), "Fed-ийн шийдвэр": FOMC}
    print(f"    Алт: {min(gold)} – {max(gold)}, {len(gold)} өдөр")
    print("2/3 Хүчин зүйлсийг тооцож байна...")
    rows = build(gold, usd, real, vix, cot)
    print("3/3 Шалгаж байна...")
    res = analyse(rows)
    res["events"] = event_moves(rows, days)
    res["looks"] = ((load("result") or {}).get("looks") or 0) + 1
    store(rows, res)
    return res


def main():
    if not C.FRED_API_KEY:
        sys.exit("⚠ FRED_API_KEY дутуу")
    db.init()
    res = None if "--again" in sys.argv else load("result")
    res = res or study()
    (C.DB_PATH.parent / "history_report.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    extra, markup = propose(res)
    try:
        net.send(text(res) + extra, markup=markup)
        print("✅ Тайланг Telegram руу илгээлээ")
    except RuntimeError as e:
        print("❌ Telegram:", net.redact(e), "\n", text(res))


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except (RuntimeError, OSError, NotDemo) as e:
        sys.exit(f"❌ {net.redact(e)}")
