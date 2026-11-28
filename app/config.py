"""Paths and environment configuration."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "exam.db"
STATIC_DIR = BASE_DIR / "static"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))


def _load_secret() -> str:
    env = os.environ.get("SECRET_KEY")
    if env:
        return env
    if USE_PG:  # no persistent disk on free hosts: derive a stable key from the database URL
        import hashlib
        return hashlib.sha256(("frontville|" + DATABASE_URL).encode()).hexdigest()
    f = DATA_DIR / ".secret"
    if f.exists():
        return f.read_text().strip()
    s = secrets.token_hex(32)
    f.write_text(s)
    try:
        f.chmod(0o600)
    except OSError:
        pass
    return s


SECRET_KEY = _load_secret()

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "15"))
