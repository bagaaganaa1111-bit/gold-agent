"""pip install ctrader-open-api websockets;  python tests/test_trading.py"""
import json, sys, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import config as C
import broker, db, factors, learn, main, net, report, sources, trader
from fake_ctrader import Fake

SPEC = {"stepVolume": 100, "minVolume": 100}
R = lambda s, base=50.0, have=7: {"score": s, "base": base, "version": "guess", "have": have, "factors": {
    "trend": {"score": 1, "points": s - base, "text": ""}, "usd": {"score": -.3, "points": -1.5, "text": ""}}}


class T(unittest.TestCase):
    def setUp(s):
        d = Path(tempfile.mkdtemp()); s.f, s.sent, s.off = Fake(), [], timedelta()
        real = C.now
        ps = [mock.patch.multiple(C, DATA=d, ENV=d / "secrets.env", DB_PATH=d / "g.db", BACKUP_DIR=d / "b", TELEGRAM_CHAT_ID="1", CTRADER_CLIENT_ID="cid", CTRADER_SECRET="sec",
                                  CTRADER_ACCESS_TOKEN="ACCESS-1", CTRADER_REFRESH_TOKEN="REFRESH-1", CTRADER_LOGIN="", now=lambda: real() + s.off),
              mock.patch.object(broker, "HOST", f"ws://127.0.0.1:{s.f.port}"), mock.patch.object(broker, "TOKENS", d / "tokens.json"),
              mock.patch.object(net, "send", lambda t, **k: s.sent.append(t)), mock.patch.object(report, "atr", lambda n=14: 50.0)]
        s.api = broker.api = broker.Broker()
        ps += [mock.patch.object(trader, "api", s.api), mock.patch.object(sources, "api", s.api)]
        for p in ps: p.start(); s.addCleanup(p.stop)
        db.init()

    def tick(s, bid):
        s.f.price(bid); q = s.api.quotes[41]; q["bid"], q["ask"] = s.f.bid, s.f.ask

    def trade(s, i=1): return dict(db.q("SELECT * FROM trades WHERE id=?", (i,))[0])

    # --- тооцоо
    def test_plan(s):
        p, _ = trader.plan(58, 50, 3640, 3640.2, 50, 10000, SPEC)
        s.assertEqual((p["side"], p["volume"]), (1, 100)); s.assertLessEqual(p["loss"], 100)
        s.assertEqual(trader.plan(42, 50, 3640, 3640.2, 50, 10000, SPEC)[0]["side"], 2)
        for a in ((51, 50, 3640, 3640.2, 50, 10000), (50, 54, 3640, 3640.2, 50, 10000), (60, 50, 3640, 3642, 50, 10000), (60, 50, 3640, 3640.2, 50, 1000)):
            s.assertIsNone(trader.plan(*a, SPEC)[0])

    # --- бүтэн арилжаа
    def test_win(s):
        trader.decide("d 15:30", R(58))
        t = s.trade(); s.assertEqual((t["status"], t["entry"], s.f.orders), ("open", 3640.2, 1))
        s.assertIn("58%", s.sent[0]); s.assertEqual(list(s.f.pos.values())[0]["stopLoss"], 3565.2)
        trader.decide("d 15:30", R(58)); trader.decide("d 22:30", R(60)); s.assertEqual(s.f.orders, 1); s.assertIn("Нээлттэй", s.sent[-1])
        s.tick(3716); trader.manage(); t = s.trade()
        s.assertEqual((t["status"], t["pnl"], t["note"]), ("closed", 74.93, "зорилтод хүрсэн"))
        s.assertIn("✅", s.sent[-1]); Path("/tmp/tr.txt").write_text("\n---\n".join(s.sent) + "\n---\n" + trader.text())

    def test_short_loss(s):
        trader.decide("a 15:30", R(41)); s.tick(3720); trader.manage()
        t = s.trade(); s.assertEqual((t["side"], t["note"]), (2, "stop-д хүрсэн")); s.assertLess(t["pnl"], 0); s.assertGreater(t["pnl"], -100)

    # --- саатал: давхар захиалга гарахгүй
    def test_lost_after_send(s):
        s.f.mode = "lost_after"; trader.decide("a 15:30", R(58)); s.assertEqual((s.trade()["status"], s.f.orders), ("open", 1))

    def test_lost_before_fill(s):
        s.f.mode = "lost_before"; trader.decide("a 15:30", R(58)); s.assertEqual(s.trade()["status"], "sending")
        s.off = timedelta(minutes=4); trader.manage(); s.assertEqual((s.trade()["status"], s.f.orders), ("rejected", 1))

    def test_reject(s):
        s.f.mode = "reject"; trader.decide("a 15:30", R(58)); s.assertEqual(s.trade()["status"], "rejected"); s.assertIn("NOT_ENOUGH", s.sent[-1])

    def test_missing_stop_fixed(s):
        s.f.strip = True; trader.decide("a 15:30", R(58)); s.assertEqual(list(s.f.pos.values())[0]["stopLoss"], 3565.2)

    def test_restart_and_orphan(s):
        trader.decide("a 15:30", R(58)); s.api.drop(s.api.ws); trader.manage(); s.assertEqual(s.trade()["status"], "open")
        db.run("DELETE FROM trades"); trader.manage(); s.assertEqual(s.f.pos, {})
        s.f.pos[5] = {"positionId": 5, "positionStatus": 1, "swap": 0, "price": 3600.0, "tradeData": {"symbolId": 41, "volume": 100, "tradeSide": 1, "label": "manual"}}
        trader.manage(); s.assertIn(5, s.f.pos)                      # гараар нээснийг хөндөхгүй

    # --- хязгаар
    def test_stop_button(s):
        trader.decide("a 15:30", R(58)); ups = [{"update_id": 1, "message": {"chat": {"id": 1}, "text": "🛑 Зогсоох"}}]
        with mock.patch.object(main, "poll", side_effect=[ups, SystemExit]), s.assertRaises(SystemExit): main.telegram_loop()
        trader.manage(); trader.manage(); s.assertEqual((s.trade()["status"], s.trade()["note"]), ("closed", "зогсоосон"))
        trader.decide("b 15:30", R(58)); s.assertEqual(s.f.orders, 1); s.assertIn("Үргэлжлүүлэх", str(net.keyboard()))

    def test_day_and_total_limit(s):
        trader.manage(); s.f.balance = 960000; trader.manage(); trader.manage()
        s.assertEqual(sum("3%" in x for x in s.sent), 1); trader.decide("a 15:30", R(58)); s.assertEqual(s.f.orders, 0)
        s.f.balance = 890000; trader.manage(); s.assertIsNotNone(trader.halted()); s.assertIn("10%", s.sent[-1])

    def test_news_and_data_block(s):
        db.run("INSERT INTO events VALUES(?,?)", ((C.now() + timedelta(minutes=20)).isoformat(), "CPI")); trader.decide("a 15:30", R(58))
        db.run("DELETE FROM events"); trader.decide("b 15:30", R(58, have=3)); s.assertEqual(s.f.orders, 0)
        s.assertEqual(db.q("SELECT COUNT(*) n FROM forecasts")[0]["n"], 2)

    def test_time_exit(s):
        trader.decide("a 15:30", R(58)); s.off = timedelta(days=8); trader.manage(); trader.manage(); s.assertEqual(s.trade()["note"], "хугацаа дууссан")

    # --- холболт
    def test_live_refused(s):
        s.f.live = True
        with s.assertRaises(broker.NotDemo): s.api.connect()
        s.assertNotIn("live.", Path(broker.__file__).read_text())

    def test_token_refresh(s):
        s.f.token = "OTHER"; s.api.connect(); t = json.loads(broker.TOKENS.read_text()); s.assertEqual((t["access"], t["refresh"]), ("ACCESS-2", "REFRESH-2"))
        s.assertEqual(broker.TOKENS.stat().st_mode & 0o777, 0o600); s.assertNotIn("ACCESS-2", net.redact("x ACCESS-2"))
        s.api.drop(s.api.ws); s.api.connect(); s.assertEqual(s.f.log.count(2173), 1)

    def test_prices(s):
        sources.tick(); sources.prices_m15(); sources.prices_slow(); s.assertGreater(len(db.closes("XAUUSD")), 290); s.assertGreater(len(factors.dxy()), 250)

    # --- суралцах
    def test_learning(s):
        import random
        g = random.Random(4); now = C.now()
        for i in range(240):
            x = g.uniform(-1, 1); up = g.random() < .5 + .25 * x; ts = (now - timedelta(days=200) + timedelta(hours=16 * i)).isoformat()
            db.run("INSERT INTO forecasts VALUES(?,?,?,?,?,?,?,?,?)", (str(i), ts, .5 + .05 * x, .5, 3600, json.dumps({"usd": x}), "guess", int(up), 3600 + (5 if up else -5)))
        s.assertIn("240 таамаг", learn.weekly()); r = learn.improve(); s.assertIn("6.0", r[0]); s.assertLessEqual(len(r[1]["inline_keyboard"][0][0]["callback_data"].encode()), 64)
        Path("/tmp/wk.txt").write_text(learn.weekly() + "\n---\n" + r[0])
        with s.assertRaises(Exception): db.run("UPDATE forecasts SET p=.9")

    def test_settle(s):
        db.run("INSERT INTO forecasts(slot,ts,p,base,price,scores) VALUES('x','2026-12-01T07:30:00+00:00',.6,.5,100,'{}')")
        for i in range(2, 8): db.run("INSERT INTO prices VALUES('XAUUSD','D1',?,1,1,1,?)", (f"2026-12-{i:02d}T22:00:00+00:00", 100 + i))
        learn.settle(); s.assertEqual(tuple(db.q("SELECT up, exit FROM forecasts")[0]), (1, 106))

    # --- setup
    def test_setup_clean(s):
        s.assertEqual(main.clean("\x1b[200~abc123:X-_y\x1b[201~"), "abc123:X-_y"); s.assertEqual(main.clean("^[[200~".replace("^[", "\x1b") + "tok~ "), "tok")


unittest.main()
