"""SQLite storage, settings and time helpers."""
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import DB_PATH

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

SECRET_KEYS = {"smtp_pass", "ai_key", "admin_hash"}


def conn() -> sqlite3.Connection:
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


def init_db():
    from .security import hash_password

    c = conn()
    c.executescript(SCHEMA)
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


def get_setting(key: str, default: str = "", c: sqlite3.Connection | None = None) -> str:
    own = c is None
    c = c or conn()
    try:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default
    finally:
        if own:
            c.close()


def set_settings(c: sqlite3.Connection, values: dict):
    for k, v in values.items():
        c.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, str(v)),
        )
    c.commit()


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
