"""SQLite хадгалалт, нөөцлөлт, автомат сэргээлт."""
import json
import shutil
import sqlite3
from contextlib import contextmanager

import config as C

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices(symbol TEXT, tf TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL,
  PRIMARY KEY(symbol, tf, ts));
CREATE TABLE IF NOT EXISTS series(name TEXT, date TEXT, value REAL, first_seen TEXT, PRIMARY KEY(name, date));
CREATE TABLE IF NOT EXISTS news(id TEXT PRIMARY KEY, ts TEXT, source TEXT, title TEXT, url TEXT,
  direction INTEGER, impact INTEGER, reason TEXT);
CREATE TABLE IF NOT EXISTS events(ts TEXT, name TEXT, PRIMARY KEY(ts, name));
CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY, ts TEXT, slot TEXT UNIQUE, price REAL,
  score REAL, factors TEXT);
CREATE TABLE IF NOT EXISTS forecasts(slot TEXT PRIMARY KEY, ts TEXT, p REAL, base REAL, price REAL,
  scores TEXT, version TEXT, up INTEGER, exit REAL);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, slot TEXT UNIQUE, ts TEXT, side INTEGER, p REAL,
  volume INTEGER, entry REAL, stop REAL, ev REAL, factors TEXT, status TEXT, position INTEGER, exit REAL, pnl REAL,
  closed TEXT, note TEXT);
CREATE TRIGGER IF NOT EXISTS fc_fixed BEFORE UPDATE OF ts,p,base,price,scores ON forecasts
  BEGIN SELECT RAISE(ABORT, 'forecast is immutable'); END;
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS jobs(name TEXT PRIMARY KEY, last_ok TEXT, fails INTEGER DEFAULT 0, error TEXT);
CREATE TRIGGER IF NOT EXISTS snap_no_update BEFORE UPDATE ON snapshots
  BEGIN SELECT RAISE(ABORT, 'snapshot is immutable'); END;
CREATE TRIGGER IF NOT EXISTS snap_no_delete BEFORE DELETE ON snapshots
  BEGIN SELECT RAISE(ABORT, 'snapshot is immutable'); END;
"""


@contextmanager
def conn():
    c = sqlite3.connect(C.DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def _healthy(path):
    try:
        c = sqlite3.connect(path)
        try:
            return c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            c.close()
    except sqlite3.DatabaseError:
        return False


def init():
    """Баазыг нээнэ. Эвдэрсэн бол сүүлийн эрүүл нөөцөөс сэргээж, тайлбар буцаана."""
    C.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    C.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    note = None
    if C.DB_PATH.exists() and not _healthy(C.DB_PATH):
        stamp = C.now().strftime("%Y%m%d%H%M%S")
        for ext in ("", "-wal", "-shm"):
            p = C.DB_PATH.with_name(C.DB_PATH.name + ext)
            if p.exists():
                p.replace(p.with_name(f"broken-{stamp}-{p.name}"))
        good = next((b for b in sorted(C.BACKUP_DIR.glob("*.db"), reverse=True) if _healthy(b)), None)
        if good:
            shutil.copy(good, C.DB_PATH)
        note = f"Бааз эвдэрсэн байсныг {good.name if good else 'шинээр үүсгэж'} сэргээлээ"
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
    return note


def backup(keep=14):
    dst = C.BACKUP_DIR / f"{C.now():%Y-%m-%d}.db"
    src, out = sqlite3.connect(C.DB_PATH), sqlite3.connect(dst)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    for old in sorted(C.BACKUP_DIR.glob("*.db"))[:-keep]:
        old.unlink()


def get(k, default=None):
    with conn() as c:
        r = c.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def put(k, v):
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))


def q(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).fetchall()


def run(sql, args=()):
    with conn() as c:
        c.execute(sql, args)


def closes(symbol, tf="D1", n=300):
    return [r["c"] for r in q("SELECT c FROM prices WHERE symbol=? AND tf=? ORDER BY ts DESC LIMIT ?",
                              (symbol, tf, n))][::-1]


def series(name, n=800):
    return [(r["date"], r["value"]) for r in
            q("SELECT date, value FROM series WHERE name=? ORDER BY date DESC LIMIT ?", (name, n))][::-1]


def job_result(name, error=None):
    """Дараалсан алдааны тоог буцаана."""
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO jobs(name) VALUES(?)", (name,))
        if error is None:
            c.execute("UPDATE jobs SET last_ok=?, fails=0, error=NULL WHERE name=?", (C.now().isoformat(), name))
        else:
            c.execute("UPDATE jobs SET fails=fails+1, error=? WHERE name=?", (error[:300], name))
        return c.execute("SELECT fails FROM jobs WHERE name=?", (name,)).fetchone()[0]
