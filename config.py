"""Тохиргоо. Нууц түлхүүрүүд зөвхөн .env файлд байна."""
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent


def _load_env(path):
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


DATA = Path(os.environ.get("DATA_DIR", BASE / "data"))
ENV = DATA / "secrets.env"
_load_env(ENV)
E = os.environ.get

TELEGRAM_TOKEN = E("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = E("TELEGRAM_CHAT_ID", "")
FRED_API_KEY = E("FRED_API_KEY", "")
ANTHROPIC_API_KEY = E("ANTHROPIC_API_KEY", "")          # заавал биш
CLAUDE_MODEL = E("CLAUDE_MODEL", "claude-haiku-5-5")
CTRADER_CLIENT_ID = E("CTRADER_CLIENT_ID", "")
CTRADER_SECRET = E("CTRADER_SECRET", "")
CTRADER_ACCESS_TOKEN = E("CTRADER_ACCESS_TOKEN", "")
CTRADER_REFRESH_TOKEN = E("CTRADER_REFRESH_TOKEN", "")
CTRADER_LOGIN = E("CTRADER_LOGIN", "")                  # demo дансны дугаар
GOLD_SYMBOL = E("GOLD_SYMBOL", "XAUUSD")

SECRETS = {v for v in (TELEGRAM_TOKEN, FRED_API_KEY, ANTHROPIC_API_KEY, CTRADER_CLIENT_ID, CTRADER_SECRET,
                       CTRADER_ACCESS_TOKEN, CTRADER_REFRESH_TOKEN) if v}      # логоос арилгана

DB_PATH = DATA / "gold.db"
BACKUP_DIR = DATA / "backups"
LOG_PATH = DATA / "agent.log"

# --- Demo арилжааны хязгаар ---
RISK = 0.01            # нэг арилжаанд дансны 1%
DAY_LIMIT = 0.03       # өдөрт 3% алдвал тухайн өдөр орохгүй
TOTAL_LIMIT = 0.10     # оргилоос 10% унавал зогсоно
MIN_EDGE = 3.0         # ердийн түвшнээс хамгийн багадаа хэдэн хувиар зөрөх
STOP_ATR = 1.5         # stop ба зорилт: өдрийн дундаж хэлбэлзлийн 1.5 дахин
HOLD_DAYS = 5          # хамгийн уртдаа хэдэн арилжааны өдөр
MAX_SPREAD = 0.8       # $
COMMISSION_OZ = 0.07   # $7 / 100 унц, орох ба гарах

UB, NY, UTC = ZoneInfo("Asia/Ulaanbaatar"), ZoneInfo("America/New_York"), timezone.utc

BRIEF_AT = "08:00"
SNAPSHOT_AT = ["08:00", "15:30", "22:30"]
TRADE_AT = ["15:30", "22:30"]  # эдгээр цагт л арилжаанд орох эсэхээ шийднэ (УБ цаг)
LATE_LIMIT_MIN = 120                                    # унтарсан бол хэдэн минут хоцорч нөхөх

# Хүчин зүйл бүрийн дээд нөлөө (хувийн нэгж). ЭХЛЭЛИЙН ТААМАГ, history.py-аар шалгана.
WEIGHTS = {"trend": 8, "risk": 5, "usd": 5, "real_yield": 5,
           "central_bank": 3, "etf": 3, "positioning": 3}
RATES_USD_CAP = 8      # доллар + бодит өгөөж хамт хөдөлдөг тул нийлбэрийг хязгаарлана

FRED_SERIES = {"DFII10": "Бодит өгөөж", "DGS10": "10 жилийн өгөөж", "VIXCLS": "VIX"}
FX = ["EURUSD", "USDJPY", "GBPUSD", "USDCAD", "USDSEK", "USDCHF"]

FEEDS = {
    "Fed": "https://www.federalreserve.gov/feeds/press_monetary.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "FXStreet": "https://www.fxstreet.com/rss/news",
}

# FRED release_id -> нэр. Бүгд Нью-Йоркийн 08:30-д гардаг.
RELEASES = {10: "Инфляц (CPI)", 50: "Ажил эрхлэлт (NFP)", 54: "Инфляц (PCE)",
            46: "Үйлдвэрийн үнэ (PPI)", 53: "ДНБ (GDP)"}
# federalreserve.gov, шийдвэр гарах өдөр (Нью-Йорк 14:00). Жил бүр шинэчилнэ.
FOMC = ["2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
        "2027-07-28", "2027-09-15", "2027-10-27", "2027-11-17"]


def now():
    return datetime.now(UTC)


def market_open(t=None):
    """Алтны зах: Ням 18:00 - Баасан 17:00 (NY), өдөр бүр 17-18 цагт завсарлана."""
    t = (t or now()).astimezone(NY)
    wd, h = t.weekday(), t.hour
    if wd == 5 or (wd == 6 and h < 18) or (wd == 4 and h >= 17):
        return False
    return h != 17
