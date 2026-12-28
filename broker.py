"""cTrader Open API (JSON, WebSocket). ЗӨВХӨН demo сервер: live хаяг энэ төсөлд байхгүй."""
import json
import os
import threading
import time
import uuid

import websocket

import config as C
from net import redact

HOST = "wss://demo.ctraderapi.com:5036"
TOKENS = C.DB_PATH.parent / "tokens.json"
APP, ACC, ORDER, SLTP, CLOSE, SYMS, SYM, TRADER, RECON = 2100, 2102, 2106, 2110, 2111, 2114, 2116, 2121, 2124
EXEC, SPOTS, SPOT, ORDER_ERR, BARS, ERR, ACCOUNTS, REFRESH, DEALS, HEART = 2126, 2127, 2131, 2132, 2137, 2142, 2149, 2173, 2179, 51
LOST = (2147, 2148, 2164)                     # токен хүчингүй / холболт тасарсан
PERIOD = {"M15": 7, "H1": 9, "D1": 12}
YEAR_MS = 365 * 86400 * 1000
SCALE = 100000


class BrokerError(RuntimeError):
    def __init__(self, code, text=""):
        super().__init__(f"cTrader: {code} {text}".strip())
        self.code = code


class Unknown(RuntimeError):
    """Захиалга явсан эсэх тодорхойгүй. Дахин илгээхгүй, байрлалаар тулгаж шалгана."""


class NotDemo(Exception):
    pass


def num(v, names=None):
    """JSON-д enum нэрээр эсвэл тоогоор ирж болно."""
    if isinstance(v, str) and names and v in names:
        return names[v]
    return int(v)


SIDE = {"BUY": 1, "SELL": 2}
FILL = {"ORDER_ACCEPTED": 2, "ORDER_FILLED": 3, "ORDER_REPLACED": 4, "ORDER_CANCELLED": 5, "ORDER_EXPIRED": 6,
        "ORDER_REJECTED": 7, "ORDER_CANCEL_REJECTED": 8, "SWAP": 9, "ORDER_PARTIAL_FILL": 11}


class Broker:
    def __init__(self):
        self.lock = threading.RLock()
        self.ws, self.account, self.symbols, self.spec = None, None, {}, {}
        self.waiting, self.quotes = {}, {}

    # ------------------------------------------------ холболт
    def _reader(self, ws):
        try:
            while True:
                m = json.loads(ws.recv())
                kind, p, mid = int(m.get("payloadType", 0)), m.get("payload") or {}, m.get("clientMsgId")
                if kind == SPOT:
                    q = self.quotes.setdefault(int(p["symbolId"]), {})
                    for k in ("bid", "ask"):
                        if p.get(k):
                            q[k] = int(p[k]) / SCALE
                    q["at"] = time.time()
                elif kind in LOST:
                    break
                elif mid in self.waiting:
                    slot = self.waiting[mid]
                    slot["got"].append((kind, p))
                    slot["event"].set()
        except Exception:
            pass
        if self.ws is ws:
            self.ws = None
        for s in list(self.waiting.values()):
            if s["ws"] is ws:
                s["dead"] = True
                s["event"].set()
        try:
            ws.close()
        except Exception:
            pass

    def _heart(self, ws):
        while self.ws is ws:
            time.sleep(10)
            try:
                ws.send(json.dumps({"payloadType": HEART, "payload": {}}))
            except Exception:
                return

    def _call(self, ws, kind, payload, timeout=20, final=None):
        mid = uuid.uuid4().hex
        slot = self.waiting[mid] = {"event": threading.Event(), "got": [], "ws": ws, "dead": False}
        try:
            ws.send(json.dumps({"clientMsgId": mid, "payloadType": kind, "payload": payload}))
            end = time.monotonic() + timeout
            while True:
                if not slot["event"].wait(max(0, end - time.monotonic())):
                    raise TimeoutError("cTrader хариу өгсөнгүй")
                slot["event"].clear()
                while slot["got"]:
                    k, p = slot["got"].pop(0)
                    if k in (ERR, ORDER_ERR, 50):
                        raise BrokerError(p.get("errorCode", "ERROR"), p.get("description", ""))
                    if final is None or final(k, p):
                        return p
                if slot["dead"]:
                    raise ConnectionError("cTrader холболт тасарлаа")
        except (OSError, websocket.WebSocketException) as e:
            if isinstance(e, TimeoutError):
                raise
            raise ConnectionError(redact(e)) from None
        finally:
            self.waiting.pop(mid, None)

    def _tokens(self):
        saved = json.loads(TOKENS.read_text()) if TOKENS.exists() else {}
        if saved.get("origin") != C.CTRADER_REFRESH_TOKEN:             # setup-аар шинэ токен орсон
            saved = {"origin": C.CTRADER_REFRESH_TOKEN, "access": C.CTRADER_ACCESS_TOKEN,
                     "refresh": C.CTRADER_REFRESH_TOKEN, "at": time.time()}
        return saved

    def _renew(self, ws, t):
        r = self._call(ws, REFRESH, {"refreshToken": t["refresh"]})
        t = {**t, "access": r["accessToken"], "refresh": r["refreshToken"], "at": time.time()}
        tmp = TOKENS.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(t, f)
        tmp.replace(TOKENS)                    # хуучин токен хүчингүй болдог тул эхлээд хадгална
        C.SECRETS.update((t["access"], t["refresh"]))
        return t

    def connect(self):
        with self.lock:
            if self.ws:
                return self.ws
            try:
                ws = websocket.create_connection(HOST, timeout=20)
            except (OSError, websocket.WebSocketException) as e:
                raise ConnectionError(f"cTrader холбогдсонгүй: {redact(e)}") from None
            ws.settimeout(60)                  # 60 сек чимээгүй бол тасарсан гэж үзнэ
            threading.Thread(target=self._reader, args=(ws,), daemon=True).start()
            try:
                self._call(ws, APP, {"clientId": C.CTRADER_CLIENT_ID, "clientSecret": C.CTRADER_SECRET})
                t = self._tokens()
                if time.time() - t["at"] > 20 * 86400:
                    t = self._renew(ws, t)
                try:
                    r = self._call(ws, ACCOUNTS, {"accessToken": t["access"]})
                except BrokerError:
                    t = self._renew(ws, t)
                    r = self._call(ws, ACCOUNTS, {"accessToken": t["access"]})
                C.SECRETS.update((t["access"], t["refresh"]))
                accs = r.get("ctidTraderAccount", [])
                demo = [a for a in accs if a.get("isLive") is not True]
                if C.CTRADER_LOGIN:
                    demo = [a for a in demo if str(a.get("traderLogin")) == C.CTRADER_LOGIN]
                if not demo:
                    raise NotDemo("Тохирох demo данс олдсонгүй. Агент зөвхөн demo дээр ажиллана.")
                self.account = int(demo[0]["ctidTraderAccountId"])
                self._call(ws, ACC, {"ctidTraderAccountId": self.account, "accessToken": t["access"]})
                s = self._call(ws, SYMS, {"ctidTraderAccountId": self.account})
                self.symbols = {x.get("symbolName", ""): int(x["symbolId"]) for x in s.get("symbol", []) if x.get("enabled", True)}
                gold = self.symbol(C.GOLD_SYMBOL)
                self.spec = self._call(ws, SYM, {"ctidTraderAccountId": self.account, "symbolId": [gold]})["symbol"][0]
                self.quotes.clear()
                self._call(ws, SPOTS, {"ctidTraderAccountId": self.account, "symbolId": [gold]})
            except BaseException:
                ws.close()
                raise
            self.ws = ws
            threading.Thread(target=self._heart, args=(ws,), daemon=True).start()
            return ws

    def ask(self, kind, timeout=20, **payload):
        """Уншилт: тасарсан бол нэг удаа дахин холбогдож асууна."""
        for i in (0, 1):
            ws = self.connect()
            try:
                return self._call(ws, kind, {"ctidTraderAccountId": self.account, **payload}, timeout)
            except (ConnectionError, TimeoutError):
                self.drop(ws)
                if i:
                    raise
            except BrokerError as e:
                if i or not any(w in e.code for w in ("TOKEN", "AUTH")):
                    raise
                self.drop(ws)                  # токен хуучирсан: дахин холбогдохдоо шинэчилнэ

    def drop(self, ws):
        if self.ws is ws:
            self.ws = None
        try:
            ws.close()
        except Exception:
            pass

    # ------------------------------------------------ уншилт
    def symbol(self, name):
        if name in self.symbols:
            return self.symbols[name]
        hit = sorted((n for n in self.symbols if n.startswith(name)), key=len)
        if not hit:
            raise RuntimeError(f"{name} хослол брокерт олдсонгүй")
        return self.symbols[hit[0]]

    def quote(self):
        """(bid, ask, хэдэн секундын өмнөх)"""
        self.connect()
        gold = self.symbol(C.GOLD_SYMBOL)
        for _ in range(50):
            q = self.quotes.get(gold, {})
            if q.get("bid") and q.get("ask"):
                return q["bid"], q["ask"], time.time() - q["at"]
            time.sleep(.2)
        raise RuntimeError("Алтны үнэ ирсэнгүй")

    def bars(self, name, tf, count):
        """Хаагдсан лаанууд [(unix, o, h, l, c)], хуучнаас шинэ рүү."""
        self.connect()
        sid, step = self.symbol(name), {"M15": 900, "H1": 3600, "D1": 86400}[tf]
        out, end = {}, int(time.time() * 1000)
        span = min(YEAR_MS, step * 1000 * 1000)
        while len(out) < count and end > 946684800000:
            r = self.ask(BARS, fromTimestamp=max(0, end - span), toTimestamp=end, period=PERIOD[tf], symbolId=sid)
            got = 0
            for b in r.get("trendbar", []):
                t, low = int(b["utcTimestampInMinutes"]) * 60, int(b.get("low", 0))
                if t in out or not low:
                    continue
                got += 1
                o, h, c = (low + int(b.get(k, 0)) for k in ("deltaOpen", "deltaHigh", "deltaClose"))
                out[t] = (t, o / SCALE, h / SCALE, low / SCALE, c / SCALE)
            if not got:
                break
            end -= span
            time.sleep(.25)                    # түүхийн хүсэлт секундэд 5-аас ихгүй
        now = time.time()
        return [v for k, v in sorted(out.items()) if k + step <= now][-count:]

    def balance(self):
        t = self.ask(TRADER)["trader"]
        return int(t["balance"]) / 10 ** int(t.get("moneyDigits", 2))

    def positions(self):
        out = []
        for p in self.ask(RECON).get("position", []):
            d = p["tradeData"]
            if int(d["symbolId"]) != self.symbol(C.GOLD_SYMBOL) or not str(d.get("label", "")).startswith("ga-"):
                continue                       # гараар нээсэн арилжаанд хүрэхгүй
            out.append({"id": int(p["positionId"]), "label": d["label"], "side": num(d["tradeSide"], SIDE),
                        "volume": int(d["volume"]), "price": float(p.get("price", 0)), "sl": p.get("stopLoss"), "tp": p.get("takeProfit")})
        return out

    def closed(self, position_id, since_ms):
        """Хаагдсан байрлалын цэвэр дүн, эсвэл None."""
        r = self.ask(DEALS, positionId=position_id, fromTimestamp=since_ms, toTimestamp=int(time.time() * 1000) + 60000)
        pnl, price, at, seen = 0.0, None, 0, False
        for d in r.get("deal", []):
            x = d.get("closePositionDetail")
            if not x:
                continue
            seen, k = True, 10 ** int(x.get("moneyDigits", d.get("moneyDigits", 2)))
            pnl += (int(x["grossProfit"]) + int(x["swap"]) + int(x["commission"]) - int(x.get("pnlConversionFee", 0))) / k
            if int(d["executionTimestamp"]) >= at:
                at, price = int(d["executionTimestamp"]), float(d.get("executionPrice", 0))
        return {"pnl": round(pnl, 2), "price": price, "at": at / 1000} if seen else None

    # ------------------------------------------------ захиалга (хэзээ ч автоматаар давтахгүй)
    def _act(self, kind, payload):
        ws = self.connect()

        def done(k, p):
            if k != EXEC:
                return False
            e = num(p.get("executionType", 0), FILL)
            if e in (5, 6, 7, 8):
                raise BrokerError(p.get("errorCode") or "REJECTED")
            return e in ((3,) if kind != SLTP else (3, 4))
        try:
            return self._call(ws, kind, {"ctidTraderAccountId": self.account, **payload}, 25, done)
        except (ConnectionError, TimeoutError) as e:
            self.drop(ws)
            raise Unknown(str(e)) from None

    def distance(self, dollars):
        """Зайг хослолын оронгоор бүхэлчилж, 1/100000 нэгжид шилжүүлнэ."""
        unit = 10 ** (5 - int(self.spec["digits"]))
        return max(unit, round(dollars * SCALE / unit) * unit)

    def open(self, side, volume, stop, target, label):
        return self._act(ORDER, {"symbolId": self.symbol(C.GOLD_SYMBOL), "orderType": 1, "tradeSide": side, "volume": volume,
                                 "relativeStopLoss": self.distance(stop), "relativeTakeProfit": self.distance(target),
                                 "label": label, "clientOrderId": label})

    def protect(self, position_id, sl, tp):
        d = int(self.spec["digits"])
        return self._act(SLTP, {"positionId": position_id, "stopLoss": round(sl, d), "takeProfit": round(tp, d)})

    def close(self, position_id, volume):
        return self._act(CLOSE, {"positionId": position_id, "volume": volume})


api = Broker()
