"""Email outbox: messages are saved first, then a background worker sends them.

Saving first means a slow or failing mail server never slows a student down, and nothing
is lost if the server restarts.
"""
import logging
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

import httpx

from .db import conn, get_setting, now, rest_if_idle

log = logging.getLogger("mailer")


def smtp_cfg(c=None) -> dict:
    return {
        "provider": get_setting("mail_provider", "smtp", c) or "smtp",
        "api_key": get_setting("mail_api_key", "", c).strip(),
        "host": get_setting("smtp_host", "", c).strip(),
        "port": int(get_setting("smtp_port", "587", c) or 587),
        "security": get_setting("smtp_security", "starttls", c),
        "user": get_setting("smtp_user", "", c).strip(),
        "password": get_setting("smtp_pass", "", c),
        "sender": get_setting("smtp_from", "", c).strip(),
        "school": get_setting("school_name", "Exam Platform", c),
    }


def configured(c=None) -> bool:
    cfg = smtp_cfg(c)
    if cfg["provider"] == "brevo":
        return bool(cfg["api_key"] and cfg["sender"])
    if cfg["provider"] == "resend":
        return bool(cfg["api_key"])
    return bool(cfg["host"] and (cfg["sender"] or cfg["user"]))


def _split(to: str) -> list[str]:
    return [x.strip() for x in str(to).replace(";", ",").split(",") if "@" in x]


def _send_http(cfg: dict, to: str, subject: str, body: str):
    """Send over HTTPS (port 443), which free hosts such as Render do not block."""
    rcpt = _split(to)
    if not rcpt:
        raise RuntimeError("No valid recipient address.")
    if cfg["provider"] == "brevo":
        name, addr = parseaddr(cfg["sender"])
        r = httpx.post("https://api.brevo.com/v3/smtp/email", timeout=25, trust_env=True,
                       headers={"api-key": cfg["api_key"], "accept": "application/json"},
                       json={"sender": {"name": name or cfg["school"], "email": addr},
                             "to": [{"email": x} for x in rcpt], "subject": subject, "textContent": body})
    else:  # resend
        sender = cfg["sender"] or "onboarding@resend.dev"
        r = httpx.post("https://api.resend.com/emails", timeout=25, trust_env=True,
                       headers={"Authorization": "Bearer " + cfg["api_key"]},
                       json={"from": f"{cfg['school']} <{parseaddr(sender)[1]}>", "to": rcpt,
                             "subject": subject, "text": body})
    if r.status_code >= 300:
        try:
            msg = r.json().get("message") or r.text
        except Exception:
            msg = r.text
        raise RuntimeError(f"{cfg['provider']} said {r.status_code}: {str(msg)[:200]}")


def recipients_for(c, exam_row) -> list[str]:
    raw = (exam_row["notify_emails"] or "").strip() or get_setting("notify_default", "", c)
    out = []
    for part in raw.replace(";", ",").replace("\n", ",").split(","):
        p = part.strip()
        if "@" in p and p not in out:
            out.append(p)
    return out


def enqueue(c, to_list: list[str], subject: str, body: str):
    if not to_list:
        return
    c.execute(
        "INSERT INTO outbox(to_addr, subject, body, status, created_at, next_try) VALUES (?,?,?,?,?,?)",
        (", ".join(to_list), subject[:200], body, "pending", now(), 0),
    )


def _build(cfg: dict, to: str, subject: str, body: str) -> EmailMessage:
    m = EmailMessage()
    sender = cfg["sender"] or cfg["user"]
    m["From"] = formataddr((cfg["school"], sender))
    m["To"] = to
    m["Subject"] = subject
    m.set_content(body)
    return m


def _session(cfg: dict):
    ctx = ssl.create_default_context()
    if cfg["security"] == "ssl":
        s = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=25, context=ctx)
    else:
        s = smtplib.SMTP(cfg["host"], cfg["port"], timeout=25)
        s.ehlo()
        if cfg["security"] == "starttls":
            s.starttls(context=ctx)
            s.ehlo()
    if cfg["user"]:
        s.login(cfg["user"], cfg["password"])
    return s


def send_test(to: str) -> str:
    cfg = smtp_cfg()
    if not configured():
        raise RuntimeError("Email is not set up yet. Fill in the email details first.")
    if cfg["provider"] != "smtp":
        _send_http(cfg, to, "Test email from the exam platform",
                   "If you can read this, exam emails will reach you. ✓")
        return f"Test email sent to {to}"
    s = _session(cfg)
    try:
        s.send_message(_build(cfg, to, "Test email from the exam platform",
                              "If you can read this, exam emails will reach you. ✓"))
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return f"Test email sent to {to}"


def _worker():
    while True:
        busy = False
        try:
            if configured():
                c = conn()
                try:
                    rows = c.execute(
                        "SELECT * FROM outbox WHERE status='pending' AND next_try<=? ORDER BY id LIMIT 25",
                        (now(),),
                    ).fetchall()
                    if rows:
                        busy = True
                        cfg = smtp_cfg(c)
                        http = cfg["provider"] != "smtp"
                        try:
                            s = None if http else _session(cfg)
                        except Exception as e:  # login / connection failure -> back off all
                            for r in rows:
                                _fail(c, r, f"Mail server error: {e}")
                            c.commit()
                            rows = []
                            s = None
                        for r in rows:
                            try:
                                if http:
                                    _send_http(cfg, r["to_addr"], r["subject"], r["body"])
                                else:
                                    s.send_message(_build(cfg, r["to_addr"], r["subject"], r["body"]))
                                c.execute("UPDATE outbox SET status='sent', sent_at=?, last_error='' WHERE id=?",
                                          (now(), r["id"]))
                            except Exception as e:
                                _fail(c, r, str(e))
                            c.commit()
                            time.sleep(0.25)
                        if s:
                            try:
                                s.quit()
                            except Exception:
                                pass
                finally:
                    c.close()
        except Exception:
            log.exception("mail worker")
        if busy or not rest_if_idle():
            time.sleep(0.5 if busy else 2)


def _fail(c, row, err: str):
    attempts = row["attempts"] + 1
    status = "failed" if attempts >= 6 else "pending"
    c.execute("UPDATE outbox SET attempts=?, status=?, last_error=?, next_try=? WHERE id=?",
              (attempts, status, err[:300], now() + 60 * attempts, row["id"]))


_started = False


def start_worker():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_worker, daemon=True, name="mail-worker").start()


# ------------------------------------------------------------ message composers

def _fmt_time(ts, tzfn):
    from datetime import datetime
    return datetime.fromtimestamp(ts, tzfn()).strftime("%d %b %Y, %I:%M:%S %p")


def answer_text(question, given: str, opt_order=None) -> str:
    """Human readable version of an answer."""
    import json
    if not given:
        return "(no answer)"
    if question["qtype"] == "mcq":
        opts = json.loads(question["options"] or "[]")
        idx = "ABCDEFGH".find(given.upper())
        if 0 <= idx < len(opts):
            return f"{given.upper()}. {opts[idx]}"
    return given


def compose_answer_email(attempt, exam, question, number: int, total_q: int, ans_row, revisions: int):
    from .db import tz
    given = ans_row["answer"]
    result = {1: "CORRECT", 0: "WRONG", None: "needs marking (theory)"}[ans_row["is_correct"]]
    correct = answer_text(question, question["answer"]) if question["answer"] else "(not set)"
    subj = (f"[{exam['title']}] {attempt['student_name']} ({attempt['class']}) "
            f"- Q{number}/{total_q}: {result}")
    body = (
        f"Student : {attempt['student_name']}\n"
        f"Class   : {attempt['class']}\n"
        f"Exam    : {exam['title']} ({exam['exam_type']})\n"
        f"Question {number} of {total_q}\n\n"
        f"{question['text']}\n\n"
        f"Answer given   : {answer_text(question, given)}\n"
        f"Correct answer : {correct}\n"
        f"Result         : {result}\n"
        f"{'(answer changed - revision ' + str(revisions) + ')' if revisions > 1 else ''}\n"
        f"Time           : {_fmt_time(ans_row['answered_at'], tz)}\n"
    )
    return subj, body


def compose_summary_email(attempt, exam, answers_detail: list[str] | None):
    from .db import tz
    status = {"submitted": "Submitted by student", "auto_submitted": "AUTO-SUBMITTED (left exam page)",
              "timed_out": "Time ran out"}.get(attempt["status"], attempt["status"])
    pct = (attempt["score"] / attempt["total"] * 100) if attempt["total"] else 0
    taken = max(0, (attempt["submitted_at"] or attempt["started_at"]) - attempt["started_at"]) // 60
    subj = (f"[{exam['title']}] FINISHED: {attempt['student_name']} ({attempt['class']}) "
            f"{attempt['score']:g}/{attempt['total']:g}")
    body = (
        f"Student  : {attempt['student_name']}\n"
        f"Class    : {attempt['class']}\n"
        f"Exam     : {exam['title']} ({exam['exam_type']})\n"
        f"Status   : {status}\n"
        f"Score    : {attempt['score']:g} / {attempt['total']:g}  ({pct:.0f}%)"
        f"{'  - theory questions still need marking' if attempt['pending_manual'] else ''}\n"
        f"Time used: {taken} minute(s)\n"
        f"Times student left the exam page: {attempt['violations']}\n"
        f"Finished : {_fmt_time(attempt['submitted_at'] or now(), tz)}\n"
    )
    if answers_detail:
        body += "\n----- ALL ANSWERS -----\n" + "\n".join(answers_detail) + "\n"
    return subj, body
