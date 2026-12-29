"""HTTP болон Telegram. Алдааны мөрөөс нууц түлхүүрийг арилгана."""
import html
import time

import requests

import config as C


def redact(text):
    text = str(text)
    for s in list(C.SECRETS):
        if s:
            text = text.replace(s, "***")
    return text


def fetch(url, params=None, method="GET", tries=3, **kw):
    err = None
    headers = kw.pop("headers", {})
    if "stlouisfed.org" not in url:            # FRED өөр нэртэй клиентэд серверээс хариу өгдөггүй: requests-ийн анхны нэрээр хандана
        headers = {"User-Agent": "gold-agent/1.0", **headers}
    for i in range(tries):
        try:
            r = requests.request(method, url, params=params, timeout=(8, 25), headers=headers, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            err = e
            code = getattr(e.response, "status_code", None)
            if code and code < 500 and code != 429:
                break
        if i + 1 < tries:
            time.sleep(2 * (i + 1))
    raise RuntimeError(redact(err)) from None




def keyboard():
    import db
    stop = "▶️ Үргэлжлүүлэх" if db.get("halt") else "🛑 Зогсоох"
    return {"keyboard": [["📊 Тойм", "💼 Арилжаа"], ["⚙️ Төлөв", stop]], "resize_keyboard": True}


esc = html.escape


def telegram(method, timeout=25, params=None, **payload):
    try:
        r = requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_TOKEN}/{method}",
                          json=params or payload, timeout=(8, timeout))
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise RuntimeError(redact(e)) from None
    if not data.get("ok"):
        raise RuntimeError(f"Telegram: {data.get('description')}")
    return data["result"]


def send(text, tries=3, markup=None):
    for i in range(tries):
        try:
            return telegram("sendMessage", chat_id=C.TELEGRAM_CHAT_ID, text=text[:4000], parse_mode="HTML",
                            disable_web_page_preview=True, reply_markup=markup or keyboard())
        except RuntimeError:
            if i + 1 == tries:
                raise
            time.sleep(3 * (i + 1))
