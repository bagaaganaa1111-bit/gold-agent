"""python tests/test_history.py"""
import math
import random
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config as C
import db, factors, history as H, main, net, report


def world(seed, edge=0.0):
    """Санамсаргүй зах. edge>0 бол бодит өгөөж буурсны дараа алт өсдөг болгоно."""
    r = random.Random(seed)
    days, d = [], date(2004, 1, 1)
    while d < date(2026, 12, 20):
        if d.weekday() < 5: days.append(d.isoformat())
        d += timedelta(days=1)
    walk = lambda x, s: [x := x + r.gauss(0, s) for _ in days]
    real, vix, usd = walk(2, .05), [18 + 8 * math.sin(i / 90) + r.gauss(0, 1.5) for i in range(len(days))], [100 * math.exp(v) for v in walk(0, .004)]
    gold, p = {}, 1000.0
    for i, day in enumerate(days):
        s = factors.s_yield(real[max(0, i - 301):i - 1]) if edge and i > 70 else 0
        o = p * math.exp(r.gauss(0, .001)); p = o * math.exp(r.gauss(0, .009) + edge * (s or 0)); gold[day] = (o, p)
    z = lambda v: list(zip(days, v))
    cot = [(days[i], .2 + .15 * math.sin(i / 200) + r.gauss(0, .02)) for i in range(600, len(days), 5)]
    return gold, z(usd), z(real), z(vix), cot


class T(unittest.TestCase):
    def test_no_lookahead(s):
        w = world(1); a = H.build(*w)
        cut = a[3000]["d"]
        broke = [{k: ((v[0] * 3, v[1] * 3) if k > cut else v) for k, v in w[0].items()}] + \
                [[(k, v * 5 if k > cut else v) for k, v in q] for q in w[1:]]
        b = H.build(*broke)
        s.assertEqual([r["x"] for r in a[:3001]], [r["x"] for r in b[:3001]])
        # тухайн өдрийн өгөөж, VIX ч хараахан мэдэгдээгүй
        same = [w[0], w[1]] + [[(k, v * 5 if k == cut else v) for k, v in q] for q in w[2:4]] + [w[4]]
        s.assertEqual(a[3000]["x"], H.build(*same)[3000]["x"])

    def test_random_market_no_false_edge(s):
        wins = good = 0
        for seed in range(12):
            res = H.analyse(H.build(*world(seed)))
            wins += res["test"]["vs_base"][1] < 0
            good += sum(f["verdict"] == "good" for f in res["facts"].values())
        print(f"санамсаргүй 12 зах: хуурамч 'илт дээр' {wins}, хуурамч 🟢 {good}/60")
        s.assertLessEqual(wins, 1); s.assertLessEqual(good, 6)

    def test_real_edge_found(s):
        res = H.analyse(H.build(*world(3, .002)))
        s.assertEqual(res["facts"]["real_yield"]["verdict"], "good")
        s.assertEqual(max(res["weights"], key=res["weights"].get), "real_yield")
        s.assertLess(res["test"]["new"], res["test"]["base"])      # 3 жилийн шалгалт "илт дээр"-г батлахад богино байж болно

    def test_short_history(s):
        g, *o = world(2); g = {k: v for k, v in g.items() if k > "2018"}
        s.assertTrue(H.analyse(H.build(g, *o))["short"])
        with s.assertRaises(RuntimeError): H.analyse(H.build({k: v for k, v in g.items() if k > "2024"}, *o))

    def test_study_download(s):
        import types
        from datetime import datetime
        w = world(5)
        def bars(name, tf, n):
            src = w[0] if name == "XAUUSD" else {d: (v / 100, v / 100) for d, v in w[1]}
            return [(datetime.fromisoformat(d).replace(tzinfo=C.UTC).timestamp() - 7200, o, o, o, c) for d, (o, c) in src.items()]
        def fetch(url, p):
            sid = p.get("series_id")
            if sid: data = {"observations": [{"date": d, "value": str(v)} for d, v in (w[2] if sid == "DFII10" else w[3])] + [{"date": "2020-01-01", "value": "."}]}
            elif "release" in url: data = {"release_dates": [{"date": d} for d in list(w[0])[::21]]}
            else: data = [{"report_date_as_yyyy_mm_dd": d + "T00:00", "m_money_positions_long_all": str(int(v * 1e5) + 1000), "m_money_positions_short_all": "1000", "open_interest_all": "100000"} for d, v in w[4]]
            return types.SimpleNamespace(json=lambda: data)
        with mock.patch.object(H.api, "bars", bars), mock.patch.object(H.net, "fetch", fetch), \
             mock.patch.object(H, "PATH", Path(tempfile.mkdtemp()) / "h.db"):
            res = H.study()
            s.assertEqual(set(H.daily_bars("XAUUSD")), set(w[0]))      # огноо зөв таарна
            s.assertEqual((res["looks"], res["short"], len(res["events"])), (1, False, 4))
            s.assertEqual(H.load("result")["base"], res["base"])

    def test_flow_and_approval(s):
        d, sent = Path(tempfile.mkdtemp()), []
        for p in (mock.patch.multiple(C, DB_PATH=d / "g.db", BACKUP_DIR=d / "b", FRED_API_KEY="f", TELEGRAM_CHAT_ID="1"),
                  mock.patch.object(H, "PATH", d / "h.db"), mock.patch.object(sys, "argv", ["h"]),
                  mock.patch.object(net, "telegram"), mock.patch.object(net, "send", lambda t, **k: sent.append((t, k.get("markup"))))):
            p.start(); s.addCleanup(p.stop)
        w = world(3, .002); rows = H.build(*w); res = H.analyse(rows)
        res.update(events=H.event_moves(rows, {"Fed-ийн шийдвэр": H.FOMC}), looks=1); H.store(rows, res)
        H.main()
        s.assertLess(len(sent[0][0]), 4000); Path("/tmp/h.txt").write_text(sent[0][0])
        data = sent[0][1]["inline_keyboard"][0][0]["callback_data"]; s.assertLessEqual(len(data.encode()), 64)
        cb = lambda c, x: {"id": "9", "data": x, "message": {"chat": {"id": c}}}
        main.weights_choice(cb(666, data)); s.assertEqual(factors.active()["id"], "guess")
        main.weights_choice(cb(1, "use:old")); s.assertEqual(factors.active()["id"], "guess")
        main.weights_choice(cb(1, data)); s.assertEqual(factors.active()["weights"]["real_yield"], res["weights"]["real_yield"])
        s.assertIn("түүх-", report.factor_table())
        line = H.similar_line(rows[-1]["x"]); s.assertIn("Төстэй 20", line); print(line)


unittest.main()
