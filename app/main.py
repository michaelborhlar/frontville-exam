"""Frontville exam platform - API + static front ends."""
import csv
import io
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai, logic, mailer, reports
from .config import MAX_UPLOAD_MB, STATIC_DIR, UPLOAD_DIR, USE_PG
from .db import (conn, delete_file, epoch_to_local, get_classes, get_db, get_setting, rest_if_idle,
                 init_db, load_file, local_to_epoch, now, save_file, set_settings, touch)
from .security import (check_password, hash_password, login_blocked, login_failed, login_ok,
                       make_token, verify_token)

log = logging.getLogger("exam")


# --------------------------------------------------------------------------- lifespan

def _sweeper():
    while True:
        # On a free hosted database, rest when nobody has used the site for a while.
        rest_if_idle()
        try:
            c = conn()
            try:
                logic.sweep_expired(c)
            finally:
                c.close()
        except Exception:
            log.exception("sweeper")
        time.sleep(20)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    mailer.start_worker()
    threading.Thread(target=_sweeper, daemon=True, name="sweeper").start()
    yield


app = FastAPI(title="Frontville Exam Platform", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def _activity(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        touch()
    return await call_next(request)


@app.middleware("http")
async def no_cache_api(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/api/") or request.url.path in ("/", "/admin"):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


# --------------------------------------------------------------------------- auth deps

def admin_required(authorization: str = Header(None), c=Depends(get_db)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Please sign in.")
    body = verify_token(authorization[7:], "admin")
    if not body:
        raise HTTPException(401, "Your session has ended. Please sign in again.")
    if body.get("pv") != get_setting("admin_hash", "", c)[-12:]:
        raise HTTPException(401, "Password changed. Please sign in again.")
    return body


def attempt_required(x_attempt_token: str = Header(None), c=Depends(get_db)):
    body = verify_token(x_attempt_token or "", "attempt")
    if not body:
        raise HTTPException(401, "Exam session not found. Please start again.")
    a = c.execute("SELECT * FROM attempts WHERE id=?", (body["a"],)).fetchone()
    if not a:
        raise HTTPException(401, "Exam session not found.")
    return a


# --------------------------------------------------------------------------- models

class ExamIn(BaseModel):
    title: str
    exam_type: str = "Exam"
    subject: str = ""
    classes: list[str] = []
    instructions: str = ""
    start: str
    end: str
    duration_min: int = 30
    randomize_questions: bool = False
    randomize_options: bool = False
    calculator: str = "basic"
    max_violations: int = 3
    show_result: bool = False
    notify_emails: str = ""
    published: bool = True


class QuestionIn(BaseModel):
    qtype: str = "mcq"
    text: str
    options: list[str] = []
    answer: str = ""
    marks: float = 1
    image: str = ""
    explanation: str = ""
    ai_suggested: bool = False


class BulkIn(BaseModel):
    questions: list[QuestionIn]
    mode: str = "append"  # append | replace


class LoginIn(BaseModel):
    username: str
    password: str


class PasswordIn(BaseModel):
    current: str
    new_password: str = Field(min_length=6)
    new_username: str = ""


class SettingsIn(BaseModel):
    school_name: str | None = None
    classes: list[str] | None = None
    timezone: str | None = None
    email_mode: str | None = None
    notify_default: str | None = None
    mail_provider: str | None = None
    mail_api_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_security: str | None = None
    smtp_user: str | None = None
    smtp_pass: str | None = None
    smtp_from: str | None = None
    ai_provider: str | None = None
    ai_key: str | None = None
    ai_model: str | None = None
    ai_base_url: str | None = None


class LookupIn(BaseModel):
    name: str
    cls: str


class StartIn(BaseModel):
    name: str
    cls: str
    exam_id: int
    makeup_id: int | None = None
    device_id: str = ""


class AnswerIn(BaseModel):
    question_id: int
    answer: str = ""


class ViolationIn(BaseModel):
    kind: str = "left_page"


class MakeupIn(BaseModel):
    names: list[str]
    cls: str = ""
    start: str
    end: str
    note: str = ""


class MarksIn(BaseModel):
    question_id: int
    marks: float


# --------------------------------------------------------------------------- public

@app.get("/api/config")
def public_config(c=Depends(get_db)):
    return {
        "school_name": get_setting("school_name", "School", c),
        "logo_url": "/api/logo?v=" + (get_setting("logo_file", "", c) or "default"),
        "classes": get_classes(c),
        "server_now": now(),
    }


@app.get("/api/logo")
def logo(c=Depends(get_db)):
    f = get_setting("logo_file", "", c)
    hit = load_file(c, f) if f else None
    if hit:
        return Response(hit[1], media_type=hit[0], headers={"Cache-Control": "no-cache"})
    path = UPLOAD_DIR / f if f else None  # older installs kept the logo on disk
    if not path or not path.exists():
        path = STATIC_DIR / "default-logo.png"
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


def _student_inputs(c, name: str, cls: str):
    name = logic.clean_name(name)
    if len(name) < 2:
        raise HTTPException(400, "Please type your full name.")
    if len(name) > 70:
        raise HTTPException(400, "That name is too long.")
    if cls not in get_classes(c):
        raise HTTPException(400, "Please choose your class.")
    return name, logic.norm_name(name), cls


def _regular_attempt(c, exam_id, key, cls):
    return c.execute("SELECT * FROM attempts WHERE exam_id=? AND student_key=? AND class=? AND makeup_id IS NULL",
                     (exam_id, key, cls)).fetchone()


def _expire_if_needed(c, a):
    if a and a["status"] == "in_progress" and a["deadline"] <= now():
        logic.finalize_attempt(c, a["id"], "timed_out", "time_up")
        a = c.execute("SELECT * FROM attempts WHERE id=?", (a["id"],)).fetchone()
    return a


@app.post("/api/student/lookup")
def student_lookup(b: LookupIn, c=Depends(get_db)):
    name, key, cls = _student_inputs(c, b.name, b.cls)
    t = now()
    items = []

    def card(e, makeup=None, a=None):
        qn = c.execute("SELECT COUNT(*) n FROM questions WHERE exam_id=?", (e["id"],)).fetchone()["n"]
        end_at = makeup["end_at"] if makeup else e["end_at"]
        state = "new"
        if a:
            state = "in_progress" if a["status"] == "in_progress" else "done"
        return {"exam_id": e["id"], "makeup_id": makeup["id"] if makeup else None, "title": e["title"],
                "type": e["exam_type"], "subject": e["subject"] or "", "duration_min": e["duration_min"],
                "questions": qn, "closes": logic.fmt_label(end_at), "is_makeup": bool(makeup),
                "state": state, "instructions": e["instructions"] or "", "calculator": e["calculator"],
                "max_violations": e["max_violations"]}

    for e in c.execute("SELECT * FROM exams WHERE published=1 AND start_at<=? AND end_at>? ORDER BY start_at",
                       (t, t)).fetchall():
        classes = json.loads(e["classes"] or "[]")
        if classes and cls not in classes:
            continue
        if not c.execute("SELECT 1 FROM questions WHERE exam_id=? LIMIT 1", (e["id"],)).fetchone():
            continue
        a = _expire_if_needed(c, _regular_attempt(c, e["id"], key, cls))
        items.append(card(e, None, a))

    for m in c.execute("SELECT * FROM makeups WHERE student_key=? AND start_at<=? AND end_at>? "
                       "AND (class='' OR class=?) ORDER BY start_at", (key, t, t, cls)).fetchall():
        e = c.execute("SELECT * FROM exams WHERE id=? AND published=1", (m["exam_id"],)).fetchone()
        if not e or not c.execute("SELECT 1 FROM questions WHERE exam_id=? LIMIT 1", (e["id"],)).fetchone():
            continue
        a = None
        if m["attempt_id"]:
            a = _expire_if_needed(c, c.execute("SELECT * FROM attempts WHERE id=?", (m["attempt_id"],)).fetchone())
            if a and a["status"] != "in_progress":
                continue  # make-up already used
        items.append(card(e, m, a))

    return {"name": name, "class": cls, "exams": items, "server_now": t}


@app.post("/api/student/start")
def student_start(b: StartIn, c=Depends(get_db)):
    name, key, cls = _student_inputs(c, b.name, b.cls)
    t = now()
    exam = c.execute("SELECT * FROM exams WHERE id=? AND published=1", (b.exam_id,)).fetchone()
    if not exam:
        raise HTTPException(404, "That exam is not available.")
    makeup = None
    if b.makeup_id:
        makeup = c.execute("SELECT * FROM makeups WHERE id=? AND exam_id=?", (b.makeup_id, exam["id"])).fetchone()
        if not makeup or makeup["student_key"] != key or (makeup["class"] and makeup["class"] != cls):
            raise HTTPException(403, "This make-up is not for you.")
        w_start, w_end = makeup["start_at"], makeup["end_at"]
    else:
        classes = json.loads(exam["classes"] or "[]")
        if classes and cls not in classes:
            raise HTTPException(403, "This exam is not for your class.")
        w_start, w_end = exam["start_at"], exam["end_at"]
    if t < w_start or t >= w_end:
        raise HTTPException(403, "This exam is not open right now.")

    # existing attempt?
    if makeup:
        a = c.execute("SELECT * FROM attempts WHERE id=?", (makeup["attempt_id"],)).fetchone() if makeup["attempt_id"] else None
    else:
        a = _regular_attempt(c, exam["id"], key, cls)
    a = _expire_if_needed(c, a)
    if a:
        if a["status"] != "in_progress":
            raise HTTPException(409, "You have already finished this exam.")
        if a["device_id"] and b.device_id and a["device_id"] != b.device_id:
            raise HTTPException(409, "This exam is already open on another computer. "
                                     "Please call your teacher to unlock it.")
        c.execute("INSERT INTO events(attempt_id, kind, at) VALUES (?,?,?)", (a["id"], "resumed", t))
        if not a["device_id"] and b.device_id:
            c.execute("UPDATE attempts SET device_id=? WHERE id=?", (b.device_id, a["id"]))
        c.commit()
    else:
        questions = c.execute("SELECT * FROM questions WHERE exam_id=? ORDER BY position, id", (exam["id"],)).fetchall()
        if not questions:
            raise HTTPException(403, "This exam has no questions yet.")
        order, opt_orders = logic.build_orders(exam, questions)
        deadline = min(t + exam["duration_min"] * 60, w_end)
        cur = c.execute(
            "INSERT INTO attempts(exam_id, makeup_id, student_name, student_key, class, device_id, started_at, "
            "deadline, q_order, opt_orders) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (exam["id"], makeup["id"] if makeup else None, name, key, cls, b.device_id or None, t, deadline,
             json.dumps(order), json.dumps(opt_orders)))
        a = c.execute("SELECT * FROM attempts WHERE id=?", (cur.lastrowid,)).fetchone()
        if makeup:
            c.execute("UPDATE makeups SET attempt_id=? WHERE id=?", (a["id"], makeup["id"]))
        c.execute("INSERT INTO events(attempt_id, kind, at) VALUES (?,?,?)", (a["id"], "started", t))
        c.commit()

    payload = logic.attempt_payload(c, a, exam)
    payload["token"] = make_token({"k": "attempt", "a": a["id"]})
    return payload


def _live_attempt(c, a):
    a = _expire_if_needed(c, a)
    if a["status"] != "in_progress":
        raise HTTPException(409, "FINISHED")
    return a


@app.post("/api/attempt/answer")
def attempt_answer(b: AnswerIn, a=Depends(attempt_required), c=Depends(get_db)):
    a = _live_attempt(c, a)
    if b.question_id not in json.loads(a["q_order"]):
        raise HTTPException(400, "Unknown question.")
    q = c.execute("SELECT * FROM questions WHERE id=? AND exam_id=?", (b.question_id, a["exam_id"])).fetchone()
    if not q:
        raise HTTPException(400, "Unknown question.")
    given = (b.answer or "").strip()[:5000]
    if q["qtype"] == "mcq" and given:
        n = len(json.loads(q["options"] or "[]"))
        if given.upper() not in list(logic.LETTERS[:n]):
            raise HTTPException(400, "Invalid choice.")
        given = given.upper()
    prev = c.execute("SELECT * FROM answers WHERE attempt_id=? AND question_id=?", (a["id"], q["id"])).fetchone()
    if prev and prev["answer"] == given:
        return {"ok": True, "unchanged": True}
    ok, marks = logic.grade(q, given) if given else (None, None)
    t = now()
    if prev:
        c.execute("UPDATE answers SET answer=?, is_correct=?, marks=?, revisions=revisions+1, answered_at=? "
                  "WHERE attempt_id=? AND question_id=?", (given, ok, marks, t, a["id"], q["id"]))
    else:
        c.execute("INSERT INTO answers(attempt_id, question_id, answer, is_correct, marks, revisions, answered_at) "
                  "VALUES (?,?,?,?,?,?,?)", (a["id"], q["id"], given, ok, marks, 1, t))
    row = c.execute("SELECT * FROM answers WHERE attempt_id=? AND question_id=?", (a["id"], q["id"])).fetchone()

    if given and get_setting("email_mode", "each_answer", c) == "each_answer":
        exam = c.execute("SELECT * FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
        to = mailer.recipients_for(c, exam)
        if to:
            order = json.loads(a["q_order"])
            subj, body = mailer.compose_answer_email(a, exam, q, order.index(q["id"]) + 1, len(order),
                                                      row, row["revisions"])
            mailer.enqueue(c, to, subj, body)
    c.commit()
    return {"ok": True}


@app.post("/api/attempt/violation")
def attempt_violation(b: ViolationIn, a=Depends(attempt_required), c=Depends(get_db)):
    a = _live_attempt(c, a)
    exam = c.execute("SELECT * FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
    t = now()
    last = c.execute("SELECT at FROM events WHERE attempt_id=? AND kind NOT IN ('resumed','started') ORDER BY id DESC LIMIT 1",
                     (a["id"],)).fetchone()
    kind = (b.kind or "left_page")[:30]
    if last and t - last["at"] < 2 and kind != "started":
        return {"violations": a["violations"], "max": exam["max_violations"], "finished": False, "duplicate": True}
    c.execute("INSERT INTO events(attempt_id, kind, at) VALUES (?,?,?)", (a["id"], kind, t))
    c.execute("UPDATE attempts SET violations=violations+1 WHERE id=?", (a["id"],))
    a = c.execute("SELECT * FROM attempts WHERE id=?", (a["id"],)).fetchone()
    finished = False
    if exam["max_violations"] > 0 and a["violations"] >= exam["max_violations"]:
        logic.finalize_attempt(c, a["id"], "auto_submitted", "left_exam_page")
        finished = True
    c.commit()
    return {"violations": a["violations"], "max": exam["max_violations"], "finished": finished}


@app.post("/api/attempt/submit")
def attempt_submit(a=Depends(attempt_required), c=Depends(get_db)):
    if a["status"] == "in_progress":
        logic.finalize_attempt(c, a["id"], "timed_out" if a["deadline"] <= now() else "submitted",
                               "time_up" if a["deadline"] <= now() else "")
    return _finish_info(c, a["id"])


def _finish_info(c, attempt_id):
    a = c.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    exam = c.execute("SELECT * FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
    out = {"status": a["status"], "show_result": bool(exam["show_result"])}
    if exam["show_result"]:
        pct = a["score"] / a["total"] * 100 if a["total"] else 0
        out.update(score=a["score"], total=a["total"], percent=round(pct), pending=bool(a["pending_manual"]))
    return out


@app.get("/api/attempt/ping")
def attempt_ping(a=Depends(attempt_required), c=Depends(get_db)):
    a = _expire_if_needed(c, a)
    out = {"server_now": now(), "deadline": a["deadline"], "status": a["status"], "violations": a["violations"]}
    if a["status"] != "in_progress":
        out["result"] = _finish_info(c, a["id"])
    return out


# --------------------------------------------------------------------------- admin: auth

@app.post("/api/admin/login")
def admin_login(b: LoginIn, request: Request, c=Depends(get_db)):
    client = request.client.host if request.client else "x"
    if login_blocked(client):
        raise HTTPException(429, "Too many wrong tries. Please wait 10 minutes.")
    h = get_setting("admin_hash", "", c)
    if b.username.strip() != get_setting("admin_user", "admin", c) or not check_password(b.password, h):
        login_failed(client)
        raise HTTPException(401, "Wrong username or password.")
    login_ok(client)
    return {"token": make_token({"k": "admin", "pv": h[-12:]}, ttl=12 * 3600),
            "default_password": get_setting("admin_default_pw", "0", c) == "1"}


@app.post("/api/admin/password")
def admin_password(b: PasswordIn, _=Depends(admin_required), c=Depends(get_db)):
    if not check_password(b.current, get_setting("admin_hash", "", c)):
        raise HTTPException(400, "Current password is wrong.")
    vals = {"admin_hash": hash_password(b.new_password), "admin_default_pw": "0"}
    if b.new_username.strip():
        vals["admin_user"] = b.new_username.strip()
    set_settings(c, vals)
    h = vals["admin_hash"]
    return {"token": make_token({"k": "admin", "pv": h[-12:]}, ttl=12 * 3600)}


# --------------------------------------------------------------------------- admin: settings

def _outbox_stats(c):
    r = {s: 0 for s in ("pending", "sent", "failed")}
    for row in c.execute("SELECT status, COUNT(*) n FROM outbox GROUP BY status"):
        r[row["status"]] = row["n"]
    err = c.execute("SELECT last_error FROM outbox WHERE last_error!='' AND status!='sent' "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    r["last_error"] = err["last_error"] if err else ""
    return r


@app.get("/api/admin/settings")
def get_settings(_=Depends(admin_required), c=Depends(get_db)):
    g = lambda k, d="": get_setting(k, d, c)
    cfg = ai.ai_config()
    return {
        "school_name": g("school_name"), "classes": get_classes(c), "timezone": g("timezone"),
        "logo_url": "/api/logo?v=" + (g("logo_file") or "default"), "has_custom_logo": bool(g("logo_file")),
        "email_mode": g("email_mode"), "notify_default": g("notify_default"),
        "mail_provider": g("mail_provider", "smtp") or "smtp", "has_mail_api_key": bool(g("mail_api_key")),
        "smtp_host": g("smtp_host"), "smtp_port": int(g("smtp_port", "587") or 587),
        "smtp_security": g("smtp_security"), "smtp_user": g("smtp_user"), "smtp_from": g("smtp_from"),
        "has_smtp_pass": bool(g("smtp_pass")),
        "ai_provider": g("ai_provider"), "ai_model": g("ai_model"), "ai_base_url": g("ai_base_url"),
        "has_ai_key": bool(g("ai_key")), "ai_key_from_env": bool(not g("ai_key") and cfg["key"]),
        "ai_default_model": ("Automatic: newest free Gemini Flash model" if cfg["model"] == "auto" else cfg["model"]) if not g("ai_model") else "",
        "admin_user": g("admin_user"), "default_password": g("admin_default_pw") == "1",
        "email_ready": mailer.configured(c), "ai_ready": ai.ai_configured(),
        "outbox": _outbox_stats(c),
    }


@app.put("/api/admin/settings")
def put_settings(b: SettingsIn, _=Depends(admin_required), c=Depends(get_db)):
    v = {}
    if b.school_name is not None:
        if not b.school_name.strip():
            raise HTTPException(400, "School name cannot be empty.")
        v["school_name"] = b.school_name.strip()[:80]
    if b.classes is not None:
        cl = []
        for x in b.classes:
            x = x.strip()[:20]
            if x and x not in cl:
                cl.append(x)
        if not cl:
            raise HTTPException(400, "Add at least one class.")
        v["classes"] = json.dumps(cl)
    if b.timezone is not None:
        try:
            ZoneInfo(b.timezone)
        except Exception:
            raise HTTPException(400, "Unknown time zone. Example: Africa/Lagos")
        v["timezone"] = b.timezone
    if b.email_mode is not None:
        if b.email_mode not in ("each_answer", "on_submit", "off"):
            raise HTTPException(400, "Invalid email mode.")
        v["email_mode"] = b.email_mode
    for k in ("notify_default", "smtp_host", "smtp_user", "smtp_from", "ai_model", "ai_base_url"):
        val = getattr(b, k)
        if val is not None:
            v[k] = val.strip()
    if b.smtp_port is not None:
        v["smtp_port"] = b.smtp_port
    if b.smtp_security is not None:
        if b.smtp_security not in ("starttls", "ssl", "none"):
            raise HTTPException(400, "Invalid mail security option.")
        v["smtp_security"] = b.smtp_security
    if b.ai_provider is not None:
        if b.ai_provider not in ("gemini", "groq", "openai_compatible"):
            raise HTTPException(400, "Invalid AI provider.")
        v["ai_provider"] = b.ai_provider
    if b.mail_provider is not None:
        if b.mail_provider not in ("smtp", "brevo", "resend"):
            raise HTTPException(400, "Invalid email method.")
        v["mail_provider"] = b.mail_provider
    if b.mail_api_key:
        v["mail_api_key"] = b.mail_api_key.strip()
    if b.smtp_pass:  # blank = keep existing
        v["smtp_pass"] = b.smtp_pass.replace(" ", "")  # Gmail app passwords are shown with spaces
    if b.ai_key:
        v["ai_key"] = b.ai_key.strip()
    set_settings(c, v)
    return {"ok": True}


_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def _sniff_image(data: bytes):
    if data[:8] == b"\x89PNG\r\n\x1a\n": return ".png"
    if data[:3] == b"\xff\xd8\xff": return ".jpg"
    if data[:4] == b"GIF8": return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP": return ".webp"
    return None


async def _read_upload(f: UploadFile, max_mb: int) -> bytes:
    data = await f.read(max_mb * 1024 * 1024 + 1)
    if len(data) > max_mb * 1024 * 1024:
        raise HTTPException(413, f"File is too big (max {max_mb} MB).")
    if not data:
        raise HTTPException(400, "The file is empty.")
    return data


@app.post("/api/admin/logo")
async def upload_logo(file: UploadFile = File(...), _=Depends(admin_required), c=Depends(get_db)):
    data = await _read_upload(file, 3)
    ext = _sniff_image(data)
    if not ext:
        raise HTTPException(400, "Please upload a PNG, JPG or WEBP picture.")
    name = f"logo-{int(time.time())}{ext}"
    save_file(c, name, _MIME[ext], data)
    old = get_setting("logo_file", "", c)
    set_settings(c, {"logo_file": name})
    delete_file(c, old)
    return {"logo_url": "/api/logo?v=" + name}


@app.delete("/api/admin/logo")
def reset_logo(_=Depends(admin_required), c=Depends(get_db)):
    old = get_setting("logo_file", "", c)
    set_settings(c, {"logo_file": ""})
    delete_file(c, old)
    return {"ok": True}


@app.post("/api/admin/upload-image")
async def upload_question_image(file: UploadFile = File(...), _=Depends(admin_required), c=Depends(get_db)):
    data = await _read_upload(file, 5)
    ext = _sniff_image(data)
    if not ext:
        raise HTTPException(400, "Please upload a PNG, JPG, GIF or WEBP picture.")
    import secrets
    name = f"q-{secrets.token_hex(8)}{ext}"
    save_file(c, name, _MIME[ext], data)
    return {"url": f"/uploads/{name}"}


class TestEmailIn(BaseModel):
    to: str


@app.post("/api/admin/test-email")
def test_email(b: TestEmailIn, _=Depends(admin_required)):
    try:
        return {"ok": True, "message": mailer.send_test(b.to.strip())}
    except Exception as e:
        raise HTTPException(400, f"Could not send: {e}")


@app.post("/api/admin/test-ai")
def test_ai(_=Depends(admin_required)):
    try:
        return {"ok": True, "message": ai.test_ai()}
    except ai.AIError as e:
        raise HTTPException(400, str(e))


@app.post("/api/admin/outbox/clear")
def clear_outbox(_=Depends(admin_required), c=Depends(get_db)):
    c.execute("DELETE FROM outbox WHERE status IN ('sent','failed')")
    c.commit()
    return {"ok": True}


@app.post("/api/admin/outbox/retry")
def retry_outbox(_=Depends(admin_required), c=Depends(get_db)):
    c.execute("UPDATE outbox SET status='pending', attempts=0, next_try=0 WHERE status='failed'")
    c.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- admin: dashboard

@app.get("/api/admin/dashboard")
def dashboard(_=Depends(admin_required), c=Depends(get_db)):
    t = now()
    exams = c.execute("SELECT * FROM exams").fetchall()
    statuses = [logic.exam_status(e, t) for e in exams]
    live = [logic.exam_dict(e) for e, s in zip(exams, statuses) if s == "live"]
    upcoming = sorted([logic.exam_dict(e) for e, s in zip(exams, statuses) if s == "scheduled"],
                      key=lambda x: x["start_at"])[:5]
    day_start = t - 86400
    recent = c.execute(
        "SELECT a.*, e.title FROM attempts a JOIN exams e ON e.id=a.exam_id "
        "WHERE a.status!='in_progress' ORDER BY a.submitted_at DESC LIMIT 8").fetchall()
    return {
        "exams": len(exams), "live": len(live), "live_exams": live, "upcoming": upcoming,
        "in_progress": c.execute("SELECT COUNT(*) n FROM attempts WHERE status='in_progress'").fetchone()["n"],
        "submitted_24h": c.execute("SELECT COUNT(*) n FROM attempts WHERE status!='in_progress' AND submitted_at>?",
                                   (day_start,)).fetchone()["n"],
        "default_password": get_setting("admin_default_pw", "0", c) == "1",
        "email_ready": mailer.configured(c), "ai_ready": ai.ai_configured(),
        "email_mode": get_setting("email_mode", "each_answer", c),
        "outbox": _outbox_stats(c),
        "recent": [{"id": r["id"], "name": r["student_name"], "class": r["class"], "exam": r["title"],
                    "exam_id": r["exam_id"], "score": r["score"], "total": r["total"], "status": r["status"]}
                   for r in recent],
    }


# --------------------------------------------------------------------------- admin: exams

def _exam_values(b: ExamIn, c):
    if not b.title.strip():
        raise HTTPException(400, "Please give the exam a title.")
    try:
        s, e = local_to_epoch(b.start), local_to_epoch(b.end)
    except ValueError:
        raise HTTPException(400, "Please set a valid start and end date/time.")
    if e <= s:
        raise HTTPException(400, "The end must be after the start.")
    allowed = get_classes(c)
    classes = [x for x in b.classes if x in allowed]
    if not classes:
        raise HTTPException(400, "Choose at least one class.")
    return {
        "title": b.title.strip()[:150],
        "exam_type": b.exam_type if b.exam_type in logic.EXAM_TYPES else "Exam",
        "subject": b.subject.strip()[:60], "classes": json.dumps(classes),
        "instructions": b.instructions.strip()[:3000], "start_at": s, "end_at": e,
        "duration_min": max(1, min(int(b.duration_min), 600)),
        "randomize_questions": int(b.randomize_questions), "randomize_options": int(b.randomize_options),
        "calculator": b.calculator if b.calculator in logic.CALC_MODES else "basic",
        "max_violations": max(0, min(int(b.max_violations), 20)),
        "show_result": int(b.show_result), "notify_emails": b.notify_emails.strip()[:500],
        "published": int(b.published),
    }


def _get_exam(c, exam_id):
    e = c.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not e:
        raise HTTPException(404, "Exam not found.")
    return e


@app.get("/api/admin/exams")
def list_exams(_=Depends(admin_required), c=Depends(get_db)):
    rows = c.execute(
        "SELECT e.*, (SELECT COUNT(*) FROM questions q WHERE q.exam_id=e.id) qn, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.exam_id=e.id) an FROM exams e ORDER BY e.start_at DESC").fetchall()
    out = []
    for r in rows:
        d = logic.exam_dict(r, r["qn"])
        d["attempts"] = r["an"]
        out.append(d)
    return out


@app.post("/api/admin/exams")
def create_exam(b: ExamIn, _=Depends(admin_required), c=Depends(get_db)):
    v = _exam_values(b, c)
    v["created_at"] = now()
    cur = c.execute(f"INSERT INTO exams({','.join(v)}) VALUES ({','.join('?' * len(v))})", list(v.values()))
    c.commit()
    return logic.exam_dict(_get_exam(c, cur.lastrowid), 0)


@app.get("/api/admin/exams/{exam_id}")
def get_exam(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    e = _get_exam(c, exam_id)
    qn = c.execute("SELECT COUNT(*) n FROM questions WHERE exam_id=?", (exam_id,)).fetchone()["n"]
    d = logic.exam_dict(e, qn)
    d["attempts"] = c.execute("SELECT COUNT(*) n FROM attempts WHERE exam_id=?", (exam_id,)).fetchone()["n"]
    return d


@app.put("/api/admin/exams/{exam_id}")
def update_exam(exam_id: int, b: ExamIn, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    v = _exam_values(b, c)
    c.execute(f"UPDATE exams SET {','.join(k + '=?' for k in v)} WHERE id=?", [*v.values(), exam_id])
    c.commit()
    return logic.exam_dict(_get_exam(c, exam_id))


@app.delete("/api/admin/exams/{exam_id}")
def delete_exam(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    c.execute("DELETE FROM exams WHERE id=?", (exam_id,))
    c.commit()
    return {"ok": True}


@app.post("/api/admin/exams/{exam_id}/duplicate")
def duplicate_exam(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    e = _get_exam(c, exam_id)
    cols = ["title", "exam_type", "subject", "classes", "instructions", "start_at", "end_at", "duration_min",
            "randomize_questions", "randomize_options", "calculator", "max_violations", "show_result",
            "notify_emails"]
    vals = [e[k] for k in cols]
    vals[0] = e["title"] + " (copy)"
    cur = c.execute(f"INSERT INTO exams({','.join(cols)}, published, created_at) VALUES "
                    f"({','.join('?' * len(cols))}, 0, ?)", [*vals, now()])
    new_id = cur.lastrowid
    for q in c.execute("SELECT * FROM questions WHERE exam_id=? ORDER BY position, id", (exam_id,)).fetchall():
        c.execute("INSERT INTO questions(exam_id, position, qtype, text, options, answer, marks, image, explanation, "
                  "ai_suggested) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (new_id, q["position"], q["qtype"], q["text"], q["options"], q["answer"], q["marks"],
                   q["image"], q["explanation"], q["ai_suggested"]))
    c.commit()
    return {"id": new_id}


# --------------------------------------------------------------------------- admin: questions

def _q_values(q: QuestionIn) -> dict:
    cleaned = ai.clean_question({"type": q.qtype, "text": q.text, "options": q.options, "answer": q.answer,
                                 "marks": q.marks, "ai_suggested": q.ai_suggested}, True)
    if not cleaned:
        raise HTTPException(400, "A question needs some text.")
    if q.qtype == "mcq" and len([o for o in q.options if o.strip()]) < 2:
        raise HTTPException(400, "A multiple-choice question needs at least 2 options.")
    return {"qtype": cleaned["qtype"], "text": q.text.strip()[:4000],
            "options": json.dumps([o.strip() for o in q.options if o.strip()] if cleaned["qtype"] == "mcq" else []),
            "answer": cleaned["answer"] if cleaned["qtype"] == "mcq" else q.answer.strip()[:500],
            "marks": cleaned["marks"] if q.marks > 0 else 1, "image": q.image if q.image.startswith("/uploads/") else "",
            "explanation": q.explanation.strip()[:1000],
            "ai_suggested": int(q.ai_suggested and bool(cleaned["answer"] or q.answer))}


@app.get("/api/admin/exams/{exam_id}/questions")
def list_questions(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    return [logic.question_dict(q) for q in
            c.execute("SELECT * FROM questions WHERE exam_id=? ORDER BY position, id", (exam_id,))]


def _next_pos(c, exam_id):
    return (c.execute("SELECT COALESCE(MAX(position),0) m FROM questions WHERE exam_id=?", (exam_id,)).fetchone()["m"]) + 1


def _insert_q(c, exam_id, v):
    v = {**v, "exam_id": exam_id, "position": _next_pos(c, exam_id)}
    return c.execute(f"INSERT INTO questions({','.join(v)}) VALUES ({','.join('?' * len(v))})", list(v.values())).lastrowid


@app.post("/api/admin/exams/{exam_id}/questions")
def add_question(exam_id: int, b: QuestionIn, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    qid = _insert_q(c, exam_id, _q_values(b))
    c.commit()
    return logic.question_dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


@app.post("/api/admin/exams/{exam_id}/questions/bulk")
def bulk_questions(exam_id: int, b: BulkIn, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    if b.mode == "replace":
        if c.execute("SELECT 1 FROM attempts WHERE exam_id=? LIMIT 1", (exam_id,)).fetchone():
            raise HTTPException(400, "Students have already started this exam, so its questions cannot be replaced. "
                                     "Add the new questions instead.")
        c.execute("DELETE FROM questions WHERE exam_id=?", (exam_id,))
    n = 0
    for q in b.questions:
        try:
            _insert_q(c, exam_id, _q_values(q))
            n += 1
        except HTTPException:
            continue
    c.commit()
    return {"added": n}


@app.put("/api/admin/questions/{qid}")
def update_question(qid: int, b: QuestionIn, _=Depends(admin_required), c=Depends(get_db)):
    if not c.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone():
        raise HTTPException(404, "Question not found.")
    v = _q_values(b)
    c.execute(f"UPDATE questions SET {','.join(k + '=?' for k in v)} WHERE id=?", [*v.values(), qid])
    c.commit()
    return logic.question_dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


@app.delete("/api/admin/questions/{qid}")
def delete_question(qid: int, _=Depends(admin_required), c=Depends(get_db)):
    c.execute("DELETE FROM questions WHERE id=?", (qid,))
    c.commit()
    return {"ok": True}


class ReorderIn(BaseModel):
    ids: list[int]


@app.post("/api/admin/exams/{exam_id}/questions/reorder")
def reorder_questions(exam_id: int, b: ReorderIn, _=Depends(admin_required), c=Depends(get_db)):
    for pos, qid in enumerate(b.ids, 1):
        c.execute("UPDATE questions SET position=? WHERE id=? AND exam_id=?", (pos, qid, exam_id))
    c.commit()
    return {"ok": True}


@app.post("/api/admin/import")
async def import_questions(file: UploadFile = File(...), suggest_answers: bool = Form(True),
                           _=Depends(admin_required)):
    data = await _read_upload(file, MAX_UPLOAD_MB)
    from starlette.concurrency import run_in_threadpool
    try:
        res = await run_in_threadpool(ai.extract_questions, file.filename or "upload", data, suggest_answers)
    except ai.AIError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # corrupted file etc.
        log.exception("import failed")
        raise HTTPException(400, f"That file could not be read ({type(e).__name__}). Try saving it again as .docx or PDF.")
    if not res["questions"]:
        res["notes"].append("No questions could be found in this file.")
    return res


# --------------------------------------------------------------------------- admin: make-ups

@app.get("/api/admin/exams/{exam_id}/makeups")
def list_makeups(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    out = []
    t = now()
    for m in c.execute("SELECT * FROM makeups WHERE exam_id=? ORDER BY id DESC", (exam_id,)):
        a = c.execute("SELECT status, score, total FROM attempts WHERE id=?", (m["attempt_id"],)).fetchone() \
            if m["attempt_id"] else None
        state = "waiting"
        if a:
            state = "taking" if a["status"] == "in_progress" else "done"
        elif t >= m["end_at"]:
            state = "expired"
        elif t < m["start_at"]:
            state = "scheduled"
        else:
            state = "open"
        out.append({"id": m["id"], "name": m["student_name"], "class": m["class"], "note": m["note"],
                    "start": epoch_to_local(m["start_at"]), "end": epoch_to_local(m["end_at"]),
                    "start_label": logic.fmt_label(m["start_at"]), "end_label": logic.fmt_label(m["end_at"]),
                    "state": state, "score": a["score"] if a else None, "total": a["total"] if a else None})
    return out


@app.post("/api/admin/exams/{exam_id}/makeups")
def add_makeup(exam_id: int, b: MakeupIn, _=Depends(admin_required), c=Depends(get_db)):
    _get_exam(c, exam_id)
    try:
        s, e = local_to_epoch(b.start), local_to_epoch(b.end)
    except ValueError:
        raise HTTPException(400, "Please set a valid start and end date/time.")
    if e <= s:
        raise HTTPException(400, "The end must be after the start.")
    if e <= now():
        raise HTTPException(400, "The make-up window must end in the future.")
    if b.cls and b.cls not in get_classes(c):
        raise HTTPException(400, "Unknown class.")
    names = [logic.clean_name(n) for n in b.names if logic.clean_name(n)]
    if not names:
        raise HTTPException(400, "Type at least one student name.")
    for n in names:
        c.execute("INSERT INTO makeups(exam_id, student_name, student_key, class, start_at, end_at, note, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)", (exam_id, n, logic.norm_name(n), b.cls, s, e, b.note.strip()[:200], now()))
    c.commit()
    return {"added": len(names)}


@app.delete("/api/admin/makeups/{mid}")
def delete_makeup(mid: int, _=Depends(admin_required), c=Depends(get_db)):
    c.execute("DELETE FROM makeups WHERE id=? AND attempt_id IS NULL", (mid,))
    c.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- admin: results

def _result_row(a, makeup_flag=None):
    pct = a["score"] / a["total"] * 100 if a["total"] else 0
    ended = a["submitted_at"] or a["deadline"]
    return {
        "id": a["id"], "name": a["student_name"], "class": a["class"], "score": a["score"], "total": a["total"],
        "percent": round(pct, 1), "grade": logic.grade_letter(pct), "status": a["status"],
        "reason": a["finish_reason"], "violations": a["violations"], "pending_manual": bool(a["pending_manual"]),
        "makeup": a["makeup_id"] is not None, "locked": bool(a["device_id"]),
        "started": logic.fmt_label(a["started_at"]),
        "minutes": max(0, (ended - a["started_at"]) // 60) if a["status"] != "in_progress" else None,
    }


@app.get("/api/admin/exams/{exam_id}/results")
def exam_results(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    e = _get_exam(c, exam_id)
    logic.sweep_expired(c)
    rows = c.execute("SELECT * FROM attempts WHERE exam_id=? ORDER BY class, student_name", (exam_id,)).fetchall()
    res = reports.rank([_result_row(a) for a in rows])
    res += sorted((_result_row(a) for a in rows if a["status"] == "in_progress"), key=lambda r: (r["class"], r["name"]))
    done = [r for r in res if r["status"] != "in_progress"]
    avg = sum(r["percent"] for r in done) / len(done) if done else 0
    return {"exam": logic.exam_dict(e), "results": res,
            "summary": {"count": len(res), "finished": len(done), "average": round(avg, 1),
                        "highest": max((r["percent"] for r in done), default=0),
                        "lowest": min((r["percent"] for r in done), default=0),
                        "in_progress": len(res) - len(done)}}


@app.get("/api/admin/exams/{exam_id}/results.csv")
def results_csv(exam_id: int, token: str = "", c=Depends(get_db)):
    body = verify_token(token, "admin")
    if not body or body.get("pv") != get_setting("admin_hash", "", c)[-12:]:
        raise HTTPException(401, "Please sign in.")
    e = _get_exam(c, exam_id)
    logic.sweep_expired(c)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Position", "Name", "Class", "Score", "Out of", "Percent", "Grade", "Status", "Left page (times)",
                "Minutes used", "Make-up", "Needs marking"])
    allrows = c.execute("SELECT * FROM attempts WHERE exam_id=? ORDER BY class, student_name", (exam_id,)).fetchall()
    ordered = reports.rank([_result_row(a) for a in allrows]) + [_result_row(a) for a in allrows if a["status"] == "in_progress"]
    for r in ordered:
        w.writerow([r.get("position", ""), r["name"], r["class"], f"{r['score']:g}", f"{r['total']:g}", r["percent"], r["grade"],
                    r["status"].replace("_", " "), r["violations"], r["minutes"] if r["minutes"] is not None else "",
                    "yes" if r["makeup"] else "", "yes" if r["pending_manual"] else ""])
    fn = "".join(ch if ch.isalnum() else "_" for ch in e["title"])[:40] or "results"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fn}_results.csv"'})


def _report(exam_id: int, token: str, cls: str, c):
    body = verify_token(token, "admin")
    if not body or body.get("pv") != get_setting("admin_hash", "", c)[-12:]:
        raise HTTPException(401, "Please sign in.")
    e = _get_exam(c, exam_id)
    logic.sweep_expired(c)
    rows = c.execute("SELECT * FROM attempts WHERE exam_id=?", (exam_id,)).fetchall()
    rows = [_result_row(a) for a in rows if not cls or a["class"] == cls]
    ranked = reports.rank(rows)
    waiting = len([r for r in rows if r["status"] == "in_progress"])
    f = get_setting("logo_file", "", c)
    hit = load_file(c, f) if f else None
    logo = hit[1] if hit else None
    if not logo:
        p = UPLOAD_DIR / f if f else None
        logo = p.read_bytes() if p and p.is_file() else (STATIC_DIR / "default-logo.png").read_bytes()
    fn = "".join(ch if ch.isalnum() else "_" for ch in e["title"])[:40] or "results"
    if cls:
        fn += "_" + "".join(ch if ch.isalnum() else "_" for ch in cls)
    return get_setting("school_name", "School", c), logo, logic.exam_dict(e), ranked, waiting, fn


@app.get("/api/admin/exams/{exam_id}/results.pdf")
def results_pdf(exam_id: int, token: str = "", cls: str = "", c=Depends(get_db)):
    school, logo, ex, ranked, waiting, fn = _report(exam_id, token, cls, c)
    data = reports.build_pdf(school, logo, ex, ranked, cls, waiting)
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fn}_results.pdf"'})


@app.get("/api/admin/exams/{exam_id}/results.docx")
def results_docx(exam_id: int, token: str = "", cls: str = "", c=Depends(get_db)):
    school, logo, ex, ranked, waiting, fn = _report(exam_id, token, cls, c)
    data = reports.build_docx(school, logo, ex, ranked, cls, waiting)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="{fn}_results.docx"'})


@app.get("/api/admin/attempts/{aid}")
def attempt_detail(aid: int, _=Depends(admin_required), c=Depends(get_db)):
    a = c.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not a:
        raise HTTPException(404, "Not found.")
    qs = {q["id"]: q for q in c.execute("SELECT * FROM questions WHERE exam_id=?", (a["exam_id"],))}
    ans = {r["question_id"]: r for r in c.execute("SELECT * FROM answers WHERE attempt_id=?", (aid,))}
    items = []
    for n, qid in enumerate(json.loads(a["q_order"]), 1):
        q = qs.get(qid)
        if not q:
            continue
        r = ans.get(qid)
        items.append({"n": n, "question_id": qid, "type": q["qtype"], "text": q["text"],
                      "options": json.loads(q["options"] or "[]"), "correct": q["answer"] or "",
                      "given": r["answer"] if r else "", "is_correct": r["is_correct"] if r else None,
                      "marks": r["marks"] if r else None, "max": q["marks"], "answered": bool(r and r["answer"])})
    events = [{"kind": e["kind"], "at": logic.fmt_label(e["at"])} for e in
              c.execute("SELECT * FROM events WHERE attempt_id=? ORDER BY id", (aid,))]
    exam = c.execute("SELECT title FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
    return {"attempt": _result_row(a), "exam_title": exam["title"], "items": items, "events": events}


@app.put("/api/admin/attempts/{aid}/marks")
def set_marks(aid: int, b: MarksIn, _=Depends(admin_required), c=Depends(get_db)):
    q = c.execute("SELECT q.* FROM questions q JOIN attempts a ON a.exam_id=q.exam_id "
                  "WHERE a.id=? AND q.id=?", (aid, b.question_id)).fetchone()
    if not q:
        raise HTTPException(404, "Question not found.")
    if b.marks < 0 or b.marks > q["marks"]:
        raise HTTPException(400, f"Marks must be between 0 and {q['marks']:g}.")
    c.execute("UPDATE answers SET marks=? WHERE attempt_id=? AND question_id=?", (b.marks, aid, b.question_id))
    logic.recompute_attempt(c, aid)
    c.commit()
    return {"ok": True}


@app.post("/api/admin/attempts/{aid}/unlock")
def unlock_attempt(aid: int, _=Depends(admin_required), c=Depends(get_db)):
    c.execute("UPDATE attempts SET device_id=NULL WHERE id=?", (aid,))
    c.commit()
    return {"ok": True}


@app.post("/api/admin/attempts/{aid}/submit")
def force_submit(aid: int, _=Depends(admin_required), c=Depends(get_db)):
    logic.finalize_attempt(c, aid, "submitted", "admin")
    return {"ok": True}


@app.delete("/api/admin/attempts/{aid}")
def delete_attempt(aid: int, _=Depends(admin_required), c=Depends(get_db)):
    c.execute("UPDATE makeups SET attempt_id=NULL WHERE attempt_id=?", (aid,))
    c.execute("DELETE FROM attempts WHERE id=?", (aid,))
    c.commit()
    return {"ok": True}


@app.post("/api/admin/exams/{exam_id}/regrade")
def regrade(exam_id: int, _=Depends(admin_required), c=Depends(get_db)):
    ids = [r["id"] for r in c.execute("SELECT id FROM attempts WHERE exam_id=?", (exam_id,))]
    for i in ids:
        logic.recompute_attempt(c, i)
    c.commit()
    return {"regraded": len(ids)}


# --------------------------------------------------------------------------- static

@app.get("/uploads/{name}", include_in_schema=False)
def uploaded_file(name: str, c=Depends(get_db)):
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(404)
    hit = load_file(c, name)
    if hit:
        return Response(hit[1], media_type=hit[0], headers={"Cache-Control": "public, max-age=86400"})
    path = UPLOAD_DIR / name  # older installs kept pictures on disk
    if path.is_file():
        return FileResponse(path)
    raise HTTPException(404)


app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")


@app.get("/", include_in_schema=False)
def student_page():
    return FileResponse(STATIC_DIR / "student" / "index.html")


@app.get("/robots.txt", include_in_schema=False)
def robots():
    return Response("User-agent: *\nDisallow: /admin\n", media_type="text/plain")


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(STATIC_DIR / "admin" / "index.html")
