"""Password hashing, signed tokens and a tiny login rate limiter."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque

from .config import SECRET_KEY


def hash_password(pw: str, iterations: int = 200_000) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), iterations)
    return f"pbkdf2${iterations}${salt}${dk.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(dk.hex(), h)
    except Exception:
        return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(payload: dict, ttl: int | None = None) -> str:
    body = dict(payload)
    if ttl:
        body["exp"] = int(time.time()) + ttl
    raw = _b64(json.dumps(body, separators=(",", ":")).encode())
    sig = _b64(hmac.new(SECRET_KEY.encode(), raw.encode(), hashlib.sha256).digest())
    return f"{raw}.{sig}"


def verify_token(token: str, kind: str) -> dict | None:
    try:
        raw, sig = token.split(".")
        good = _b64(hmac.new(SECRET_KEY.encode(), raw.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        body = json.loads(_unb64(raw))
        if body.get("k") != kind:
            return None
        if body.get("exp") and body["exp"] < time.time():
            return None
        return body
    except Exception:
        return None


# ---- login throttle: 8 failures / 10 minutes per client ----
_fails: dict[str, deque] = defaultdict(deque)
WINDOW, LIMIT = 600, 8


def login_blocked(client: str) -> bool:
    q = _fails[client]
    now = time.time()
    while q and q[0] < now - WINDOW:
        q.popleft()
    return len(q) >= LIMIT


def login_failed(client: str):
    _fails[client].append(time.time())


def login_ok(client: str):
    _fails.pop(client, None)
