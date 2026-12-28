"""Хуурамч cTrader сервер. Хүсэлт, хариу бүрийг албан ёсны protobuf тодорхойлолтоор хатуу шалгана."""
import json, threading, time, random
from google.protobuf.json_format import ParseDict
from ctrader_open_api.messages import OpenApiMessages_pb2 as M
from websockets.sync.server import serve

T = {2100: ("ApplicationAuthReq", "ApplicationAuthRes"), 2102: ("AccountAuthReq", "AccountAuthRes"), 2106: ("NewOrderReq", None),
     2110: ("AmendPositionSLTPReq", None), 2111: ("ClosePositionReq", None), 2114: ("SymbolsListReq", "SymbolsListRes"),
     2116: ("SymbolByIdReq", "SymbolByIdRes"), 2121: ("TraderReq", "TraderRes"), 2124: ("ReconcileReq", "ReconcileRes"),
     2127: ("SubscribeSpotsReq", "SubscribeSpotsRes"), 2137: ("GetTrendbarsReq", "GetTrendbarsRes"),
     2149: ("GetAccountListByAccessTokenReq", "GetAccountListByAccessTokenRes"), 2173: ("RefreshTokenReq", "RefreshTokenRes"),
     2179: ("DealListByPositionIdReq", "DealListByPositionIdRes")}
RES = {2100: 2101, 2102: 2103, 2114: 2115, 2116: 2117, 2121: 2122, 2124: 2125, 2127: 2128, 2137: 2138, 2149: 2150, 2173: 2174, 2179: 2180}


class Fake:
    def __init__(s):
        s.bid, s.ask, s.balance, s.pos, s.deals, s.nid = 3640.0, 3640.2, 1000000, {}, {}, 100
        s.token, s.live, s.mode, s.orders, s.log, s.strip = "ACCESS-1", False, "ok", 0, [], False
        s.srv = serve(s.handle, "127.0.0.1", 0); s.port = s.srv.socket.getsockname()[1]
        threading.Thread(target=s.srv.serve_forever, daemon=True).start()

    def price(s, bid):
        s.bid, s.ask = bid, bid + .2
        for p in list(s.pos.values()):
            up = p["tradeData"]["tradeSide"] == 1; x = s.bid if up else s.ask
            if p.get("stopLoss") and ((x <= p["stopLoss"]) if up else (x >= p["stopLoss"])): s.shut(p, p["stopLoss"])
            elif p.get("takeProfit") and ((x >= p["takeProfit"]) if up else (x <= p["takeProfit"])): s.shut(p, p["takeProfit"])

    def shut(s, p, x):
        d = p["tradeData"]; sg = 1 if d["tradeSide"] == 1 else -1; oz = d["volume"] / 100
        g, c = round((x - p["price"]) * sg * oz * 100), -round(oz * 7)
        s.balance += g + c; now = int(time.time() * 1000)
        s.deals[p["positionId"]] = [dict(dealId=1, orderId=1, positionId=p["positionId"], volume=d["volume"], filledVolume=d["volume"], symbolId=41,
            createTimestamp=now, executionTimestamp=now, executionPrice=x, tradeSide=3 - d["tradeSide"], dealStatus=2, moneyDigits=2,
            closePositionDetail=dict(entryPrice=p["price"], grossProfit=g, swap=0, commission=c, balance=s.balance, moneyDigits=2))]
        s.pos.pop(p["positionId"], None)

    def handle(s, ws):
        authed = False
        def out(kind, name, p, mid=None):
            ParseDict(p, getattr(M, "ProtoOA" + name)())
            ws.send(json.dumps({"payloadType": kind, "payload": p, **({"clientMsgId": mid} if mid else {})}))
        for raw in ws:
            m = json.loads(raw); k, p, mid = m["payloadType"], m["payload"], m.get("clientMsgId")
            if k == 51: continue
            ParseDict(p, getattr(M, "ProtoOA" + T[k][0])())          # үл таних/буруу талбар байвал алдаа
            if mid is None: raise AssertionError
            s.log.append(k); a = {"ctidTraderAccountId": 7}
            if k == 2149 and p["accessToken"] != s.token:
                out(2142, "ErrorRes", {"errorCode": "CH_ACCESS_TOKEN_INVALID"}, mid); continue
            if k == 2173: s.token = "ACCESS-2"
            if k == 2127:
                out(2128, T[k][1], a, mid)
                out(2131, "SpotEvent", {**a, "symbolId": 41, "bid": round(s.bid * 1e5), "ask": round(s.ask * 1e5)}); continue
            if k == 2106:
                s.orders += 1
                if s.mode == "reject": out(2132, "OrderErrorEvent", {**a, "errorCode": "NOT_ENOUGH_MONEY"}, mid); continue
                assert p["volume"] % 100 == 0 and p["relativeStopLoss"] % 1000 == 0 and "stopLoss" not in p
                sg = 1 if p["tradeSide"] == 1 else -1; e = s.ask if sg == 1 else s.bid; s.nid += 1
                q = {"positionId": s.nid, "positionStatus": 1, "swap": 0, "price": e, "tradeData": {"symbolId": 41, "volume": p["volume"],
                     "tradeSide": p["tradeSide"], "label": p["label"]}}
                if not s.strip: q.update(stopLoss=round(e - sg * p["relativeStopLoss"] / 1e5, 2), takeProfit=round(e + sg * p["relativeTakeProfit"] / 1e5, 2))
                if s.mode != "lost_before": s.pos[s.nid] = q
                if s.mode.startswith("lost"): ws.close(); return
                out(2126, "ExecutionEvent", {**a, "executionType": 2}, mid); out(2126, "ExecutionEvent", {**a, "executionType": 3, "position": q}, mid); continue
            if k == 2110:
                s.pos[p["positionId"]].update(stopLoss=p["stopLoss"], takeProfit=p["takeProfit"]); out(2126, "ExecutionEvent", {**a, "executionType": 4}, mid); continue
            if k == 2111:
                q = s.pos[p["positionId"]]; s.shut(q, s.bid if q["tradeData"]["tradeSide"] == 1 else s.ask)
                out(2126, "ExecutionEvent", {**a, "executionType": 2}, mid); out(2126, "ExecutionEvent", {**a, "executionType": 3}, mid); continue
            r = {2100: {}, 2102: a, 2121: {**a, "trader": {**a, "balance": s.balance, "depositAssetId": 1, "moneyDigits": 2}},
                 2149: {"accessToken": s.token, "ctidTraderAccount": [{"ctidTraderAccountId": 7, "isLive": s.live, "traderLogin": 12345678}]},
                 2173: {"accessToken": s.token, "tokenType": "bearer", "expiresIn": 2628000, "refreshToken": "REFRESH-2"},
                 2114: {**a, "symbol": [{"symbolId": 41 if n == "XAUUSD" else i, "symbolName": n, "enabled": True} for i, n in enumerate(["XAUUSD", "EURUSD", "USDJPY", "GBPUSD", "USDCAD", "USDSEK", "USDCHF"])]},
                 2116: {**a, "symbol": [{"symbolId": 41, "digits": 2, "pipPosition": 1, "minVolume": 100, "stepVolume": 100, "maxVolume": 10000000, "lotSize": 10000}]},
                 2124: {**a, "position": list(s.pos.values())}, 2179: {**a, "deal": s.deals.get(p.get("positionId"), [])}}.get(k)
            if k == 2137: r = s.bars(p)
            out(RES[k], T[k][1], r, mid)

    def bars(s, p):
        step = {7: 15, 9: 60, 12: 1440}[p["period"]]; assert p["toTimestamp"] - p["fromTimestamp"] <= 31622400000
        out, t = [], p["toTimestamp"] // 60000 // step * step
        base = 3640 if p["symbolId"] == 41 else 1.1
        while t * 60000 >= p["fromTimestamp"] and t * 60000 > time.time() * 1000 - 3 * 366 * 86400000:
            g = random.Random(t * 7 + p["symbolId"]); lo = round(base * (1 + g.uniform(-.01, .01)) * 1e5)
            out.append({"volume": 1, "low": lo, "deltaOpen": round(base * 300), "deltaClose": round(base * 500), "deltaHigh": round(base * 800), "utcTimestampInMinutes": t}); t -= step
        return {"ctidTraderAccountId": 7, "period": p["period"], "timestamp": p["toTimestamp"], "trendbar": out[::-1]}
