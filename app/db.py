"""SQLite storage, settings and time helpers."""
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import DATABASE_URL, DB_PATH, USE_PG

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS exams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  exam_type TEXT NOT NULL DEFAULT 'Exam',
  subject TEXT DEFAULT '',
  classes TEXT NOT NULL DEFAULT '[]',
  instructions TEXT DEFAULT '',
  start_at INTEGER NOT NULL,
  end_at INTEGER NOT NULL,
  duration_min INTEGER NOT NULL DEFAULT 30,
  randomize_questions INTEGER NOT NULL DEFAULT 0,
  randomize_options INTEGER NOT NULL DEFAULT 0,
  calculator TEXT NOT NULL DEFAULT 'basic',
  max_violations INTEGER NOT NULL DEFAULT 3,
  show_result INTEGER NOT NULL DEFAULT 0,
  notify_emails TEXT DEFAULT '',
  published INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  position INTEGER NOT NULL DEFAULT 0,
  qtype TEXT NOT NULL DEFAULT 'mcq',
  text TEXT NOT NULL,
  options TEXT NOT NULL DEFAULT '[]',
  answer TEXT DEFAULT '',
  marks REAL NOT NULL DEFAULT 1,
  image TEXT DEFAULT '',
  explanation TEXT DEFAULT '',
  ai_suggested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_questions_exam ON questions(exam_id, position);

CREATE TABLE IF NOT EXISTS makeups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  student_name TEXT NOT NULL,
  student_key TEXT NOT NULL,
  class TEXT DEFAULT '',
  start_at INTEGER NOT NULL,
  end_at INTEGER NOT NULL,
  note TEXT DEFAULT '',
  attempt_id INTEGER,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_makeups_key ON makeups(student_key);

CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
  makeup_id INTEGER,
  student_name TEXT NOT NULL,
  student_key TEXT NOT NULL,
  class TEXT NOT NULL,
  device_id TEXT,
  started_at INTEGER NOT NULL,
  deadline INTEGER NOT NULL,
  submitted_at INTEGER,
  status TEXT NOT NULL DEFAULT 'in_progress',
  finish_reason TEXT DEFAULT '',
  q_order TEXT NOT NULL DEFAULT '[]',
  opt_orders TEXT NOT NULL DEFAULT '{}',
  violations INTEGER NOT NULL DEFAULT 0,
  score REAL NOT NULL DEFAULT 0,
  total REAL NOT NULL DEFAULT 0,
  pending_manual INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_attempt_regular
  ON attempts(exam_id, student_key, class) WHERE makeup_id IS NULL;
CREATE INDEX IF NOT EXISTS idx_attempts_exam ON attempts(exam_id);

CREATE TABLE IF NOT EXISTS answers (
  attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
  question_id INTEGER NOT NULL,
  answer TEXT DEFAULT '',
  is_correct INTEGER,
  marks REAL,
  revisions INTEGER NOT NULL DEFAULT 1,
  answered_at INTEGER NOT NULL,
  PRIMARY KEY (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  to_addr TEXT NOT NULL,
  subject TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  next_try INTEGER NOT NULL DEFAULT 0,
  last_error TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  sent_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, next_try);

CREATE TABLE IF NOT EXISTS files (
  name TEXT PRIMARY KEY,
  mime TEXT NOT NULL,
  data BLOB NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "school_name": "Frontville College",
    "logo_file": "",
    "classes": json.dumps(["JSS1", "JSS2", "JSS3", "SSS1"]),
    "timezone": "Africa/Lagos",
    "admin_user": "admin",
    "admin_hash": "",
    "admin_default_pw": "0",
    "email_mode": "each_answer",  # each_answer | on_submit | off
    "notify_default": "",
    "mail_provider": "smtp",  # smtp | brevo | resend (brevo/resend send over HTTPS)
    "mail_api_key": "",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_security": "starttls",  # starttls | ssl | none
    "smtp_user": "",
    "smtp_pass": "",
    "smtp_from": "",
    "ai_provider": "gemini",  # gemini | groq | openai_compatible
    "ai_key": "",
    "ai_model": "",
    "ai_base_url": "",
}

SECRET_KEYS = {"smtp_pass", "ai_key", "admin_hash", "mail_api_key"}


# ---------- Postgres (optional): used when DATABASE_URL is set, e.g. a free Neon database ----------
# A small adapter makes psycopg behave like the sqlite3 API the rest of the code uses
# (c.execute(...).fetchone(), "?" placeholders, cur.lastrowid, c.commit(), c.close()).

_ID_TABLES = {"exams", "questions", "makeups", "attempts", "events", "outbox"}
_pool = None
_pool_lock = threading.Lock()


def _pg_sql(sql: str) -> tuple[str, bool]:
    sql = sql.replace("%", "%%").replace("?", "%s")
    head = sql.lstrip()[:30].upper()
    if head.startswith("INSERT OR IGNORE"):
        sql = re.sub(r"(?i)INSERT\s+OR\s+IGNORE", "INSERT", sql, count=1).rstrip().rstrip(";")
        sql += " ON CONFLICT DO NOTHING"
    want_id = False
    m = re.match(r"(?is)\s*INSERT\s+INTO\s+(\w+)", sql)
    if m and m.group(1).lower() in _ID_TABLES and "RETURNING" not in sql.upper():
        sql = sql.rstrip().rstrip(";") + " RETURNING id"
        want_id = True
    return sql, want_id


class _PgCursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount

    def fetchone(self):
        return self._cur.fetchone() if self._cur.description else None

    def fetchall(self):
        return self._cur.fetchall() if self._cur.description else []

    def __iter__(self):
        return iter(self.fetchall())


class _PgConn:
    def __init__(self, raw, pool):
        self._raw, self._pool = raw, pool

    def execute(self, sql: str, params=()):
        sql, want_id = _pg_sql(sql)
        cur = self._raw.cursor()
        cur.execute(sql, tuple(params) if params else None)
        lastid = None
        if want_id:
            r = cur.fetchone()
            lastid = r["id"] if r else None
        return _PgCursor(cur, lastid)

    def executescript(self, script: str):
        self._raw.cursor().execute(script)
        self._raw.commit()

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        if self._raw is None:
            return
        raw, self._raw = self._raw, None
        try:
            raw.rollback()
        except Exception:
            pass
        self._pool.putconn(raw)


def _get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool

                url = DATABASE_URL
                if url.startswith("postgres://"):
                    url = "postgresql://" + url[len("postgres://"):]
                _pool = ConnectionPool(
                    url,
                    min_size=1,
                    max_size=int(os.environ.get("DB_POOL_MAX", "8")),
                    kwargs={"row_factory": dict_row, "autocommit": False},
                    check=ConnectionPool.check_connection,  # Neon sleeps; drop dead connections
                    max_idle=240,
                    max_lifetime=1800,
                    timeout=40,
                    open=True,
                )
                _pool.wait(timeout=60)
    return _pool


def pg_schema() -> str:
    t = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    t = re.sub(r"\bINTEGER\b", "BIGINT", t)
    t = re.sub(r"\bREAL\b", "DOUBLE PRECISION", t)
    return t.replace(" BLOB ", " BYTEA ")


def conn():
    if USE_PG:
        pool = _get_pool()
        return _PgConn(pool.getconn(), pool)
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=NORMAL")
    return c


def get_db():
    """FastAPI dependency."""
    c = conn()
    try:
        yield c
    finally:
        c.close()


# ---------- activity tracking: lets background threads rest when nobody is using the site,
# so a free Neon database can go to sleep (and Render's free web service too).
_last_activity = time.time()


def touch():
    global _last_activity
    _last_activity = time.time()


def idle_seconds() -> float:
    return time.time() - _last_activity


def rest_if_idle() -> bool:
    """Background threads call this each loop. With Postgres and no visitors for 30 min,
    sleep up to 15 min (waking at once when someone shows up). Returns True if it rested."""
    if not USE_PG or idle_seconds() <= 1800:
        return False
    end = time.time() + 900
    while time.time() < end and idle_seconds() > 1800:
        time.sleep(5)
    return True


def init_db():
    from .security import hash_password

    c = conn()
    c.executescript(pg_schema() if USE_PG else SCHEMA)
    for k, v in DEFAULT_SETTINGS.items():
        c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    row = c.execute("SELECT value FROM settings WHERE key='admin_hash'").fetchone()
    if not row or not row["value"]:
        user = os.environ.get("ADMIN_USERNAME", "admin")
        pw = os.environ.get("ADMIN_PASSWORD")
        default = "0"
        if not pw:
            pw, default = "admin123", "1"
        c.execute("UPDATE settings SET value=? WHERE key='admin_user'", (user,))
        c.execute("UPDATE settings SET value=? WHERE key='admin_hash'", (hash_password(pw),))
        c.execute("UPDATE settings SET value=? WHERE key='admin_default_pw'", (default,))
    c.commit()
    c.close()


def get_setting(key: str, default: str = "", c=None) -> str:
    own = c is None
    c = c or conn()
    try:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default
    finally:
        if own:
            c.close()


def set_settings(c, values: dict):
    for k, v in values.items():
        c.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, str(v)),
        )
    c.commit()


# ---------- uploaded pictures live in the database (survives hosts with no persistent disk)

def save_file(c, name: str, mime: str, data: bytes):
    c.execute("INSERT INTO files(name, mime, data) VALUES (?,?,?) "
              "ON CONFLICT(name) DO UPDATE SET mime=excluded.mime, data=excluded.data", (name, mime, data))
    c.commit()


def delete_file(c, name: str):
    if name:
        c.execute("DELETE FROM files WHERE name=?", (name,))
        c.commit()


def load_file(c, name: str):
    row = c.execute("SELECT mime, data FROM files WHERE name=?", (name,)).fetchone()
    return (row["mime"], bytes(row["data"])) if row else None


def get_classes(c=None) -> list[str]:
    try:
        v = json.loads(get_setting("classes", "[]", c))
        return [str(x) for x in v] or ["JSS1", "JSS2", "JSS3", "SSS1"]
    except ValueError:
        return ["JSS1", "JSS2", "JSS3", "SSS1"]


# ---------- time helpers (everything stored as UTC epoch seconds) ----------

def tz():
    name = get_setting("timezone", "Africa/Lagos")
    try:
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=1))


def local_to_epoch(s: str) -> int:
    s = s.strip().replace(" ", "T")[:16]
    dt = datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=tz())
    return int(dt.timestamp())


def epoch_to_local(e: int) -> str:
    return datetime.fromtimestamp(int(e), tz()).strftime("%Y-%m-%dT%H:%M")


def now() -> int:
    return int(time.time())
