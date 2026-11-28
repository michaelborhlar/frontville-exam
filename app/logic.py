"""Grading, attempt life-cycle and serialisation helpers."""
import json
import random
import re
from datetime import datetime

from . import mailer
from .db import epoch_to_local, get_setting, now, tz

LETTERS = "ABCDEFGH"
CALC_MODES = ("none", "basic", "scientific")
EXAM_TYPES = ("Exam", "Test", "Quiz")


# ------------------------------------------------------------------ names / text

def clean_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def norm_name(s: str) -> str:
    return clean_name(s).lower()


def _norm_text(s) -> str:
    s = re.sub(r"\s+", " ", str(s).strip().lower())
    return s.strip(" .,;:!?\"'")


def _num(s):
    try:
        return float(s.replace(",", "").replace(" ", ""))
    except ValueError:
        return None


def short_correct(given: str, answer: str) -> bool:
    g = _norm_text(given)
    if not g:
        return False
    gn = _num(g)
    for alt in str(answer).split("|"):
        a = _norm_text(alt)
        if not a:
            continue
        if g == a:
            return True
        an = _num(a)
        if gn is not None and an is not None and abs(gn - an) < 1e-9:
            return True
    return False


def grade(q, given: str):
    """-> (is_correct | None, marks | None).  None means 'needs a human'."""
    if q["qtype"] == "theory" or not (q["answer"] or "").strip():
        return None, None
    if q["qtype"] == "mcq":
        ok = (given or "").strip().upper() == q["answer"].strip().upper()
    else:
        ok = short_correct(given, q["answer"])
    return (1 if ok else 0), (q["marks"] if ok else 0.0)


def grade_letter(pct: float) -> str:
    if pct >= 70: return "A"
    if pct >= 60: return "B"
    if pct >= 50: return "C"
    if pct >= 45: return "D"
    if pct >= 40: return "E"
    return "F"


# ------------------------------------------------------------------ serialisation

def fmt_label(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz()).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


def exam_status(e, t=None) -> str:
    t = t or now()
    if not e["published"]:
        return "draft"
    if t < e["start_at"]:
        return "scheduled"
    if t >= e["end_at"]:
        return "closed"
    return "live"


def exam_dict(e, qcount: int | None = None) -> dict:
    return {
        "id": e["id"], "title": e["title"], "exam_type": e["exam_type"], "subject": e["subject"] or "",
        "classes": json.loads(e["classes"] or "[]"), "instructions": e["instructions"] or "",
        "start": epoch_to_local(e["start_at"]), "end": epoch_to_local(e["end_at"]),
        "start_label": fmt_label(e["start_at"]), "end_label": fmt_label(e["end_at"]),
        "start_at": e["start_at"], "end_at": e["end_at"],
        "duration_min": e["duration_min"],
        "randomize_questions": bool(e["randomize_questions"]),
        "randomize_options": bool(e["randomize_options"]),
        "calculator": e["calculator"], "max_violations": e["max_violations"],
        "show_result": bool(e["show_result"]), "notify_emails": e["notify_emails"] or "",
        "published": bool(e["published"]), "status": exam_status(e),
        "question_count": qcount,
    }


def question_dict(q, with_answer=True) -> dict:
    d = {
        "id": q["id"], "position": q["position"], "qtype": q["qtype"], "text": q["text"],
        "options": json.loads(q["options"] or "[]"), "marks": q["marks"],
        "image": q["image"] or "",
    }
    if with_answer:
        d.update(answer=q["answer"] or "", explanation=q["explanation"] or "",
                 ai_suggested=bool(q["ai_suggested"]))
    return d


# ------------------------------------------------------------------ attempts

_NO_SHUFFLE = re.compile(r"\b(all|none|neither|both)\b.*\b(above|these|of them)\b|\bboth\b", re.I)


def build_orders(exam, questions) -> tuple[list[int], dict]:
    ids = [q["id"] for q in questions]
    if exam["randomize_questions"]:
        random.shuffle(ids)
    opt_orders = {}
    if exam["randomize_options"]:
        for q in questions:
            if q["qtype"] != "mcq":
                continue
            opts = json.loads(q["options"] or "[]")
            if any(_NO_SHUFFLE.search(o) for o in opts):
                continue
            keys = list(LETTERS[: len(opts)])
            random.shuffle(keys)
            opt_orders[str(q["id"])] = keys
    return ids, opt_orders


def attempt_payload(c, a, exam) -> dict:
    qs = {q["id"]: q for q in c.execute("SELECT * FROM questions WHERE exam_id=?", (exam["id"],))}
    order = json.loads(a["q_order"])
    opt_orders = json.loads(a["opt_orders"])
    saved = {r["question_id"]: r["answer"] for r in
             c.execute("SELECT question_id, answer FROM answers WHERE attempt_id=?", (a["id"],))}
    out = []
    for qid in order:
        q = qs.get(qid)
        if not q:
            continue
        opts = []
        if q["qtype"] == "mcq":
            texts = json.loads(q["options"] or "[]")
            keys = opt_orders.get(str(qid)) or list(LETTERS[: len(texts)])
            opts = [{"key": k, "text": texts[LETTERS.index(k)]} for k in keys
                    if LETTERS.index(k) < len(texts)]
        out.append({"id": q["id"], "type": q["qtype"], "text": q["text"], "image": q["image"] or "",
                    "marks": q["marks"], "options": opts, "answer": saved.get(qid, "")})
    return {
        "exam": {
            "id": exam["id"], "title": exam["title"], "type": exam["exam_type"],
            "subject": exam["subject"] or "", "instructions": exam["instructions"] or "",
            "calculator": exam["calculator"], "max_violations": exam["max_violations"],
            "show_result": bool(exam["show_result"]), "duration_min": exam["duration_min"],
        },
        "student": {"name": a["student_name"], "class": a["class"]},
        "deadline": a["deadline"], "started_at": a["started_at"], "server_now": now(),
        "violations": a["violations"], "questions": out,
    }


def recompute_attempt(c, attempt_id: int):
    """Re-grade every answer from the current answer key and refresh the totals."""
    a = c.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    qs = c.execute("SELECT * FROM questions WHERE exam_id=?", (a["exam_id"],)).fetchall()
    rows = {r["question_id"]: r for r in c.execute("SELECT * FROM answers WHERE attempt_id=?", (attempt_id,))}
    score = total = 0.0
    pending = 0
    for q in qs:
        total += q["marks"]
        r = rows.get(q["id"])
        if r is None or not (r["answer"] or "").strip():
            continue
        ok, marks = grade(q, r["answer"])
        if ok is None:  # theory or no key -> manual marks
            marks = r["marks"]
            if marks is None:
                pending += 1
            c.execute("UPDATE answers SET is_correct=NULL WHERE attempt_id=? AND question_id=?",
                      (attempt_id, q["id"]))
        else:
            c.execute("UPDATE answers SET is_correct=?, marks=? WHERE attempt_id=? AND question_id=?",
                      (ok, marks, attempt_id, q["id"]))
        score += marks or 0
    c.execute("UPDATE attempts SET score=?, total=?, pending_manual=? WHERE id=?",
              (score, total, pending, attempt_id))


def finalize_attempt(c, attempt_id: int, status: str, reason: str = ""):
    a = c.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if not a or a["status"] != "in_progress":
        return a
    submitted = min(now(), a["deadline"]) if status == "timed_out" else now()
    c.execute("UPDATE attempts SET status=?, finish_reason=?, submitted_at=? WHERE id=?",
              (status, reason, submitted, attempt_id))
    recompute_attempt(c, attempt_id)
    a = c.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    exam = c.execute("SELECT * FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
    mode = get_setting("email_mode", "each_answer", c)
    if mode != "off":
        to = mailer.recipients_for(c, exam)
        if to:
            detail = _answers_detail(c, a) if mode == "on_submit" else None
            subj, body = mailer.compose_summary_email(a, exam, detail)
            mailer.enqueue(c, to, subj, body)
    c.commit()
    return a


def _answers_detail(c, a) -> list[str]:
    qs = {q["id"]: q for q in c.execute("SELECT * FROM questions WHERE exam_id=?", (a["exam_id"],))}
    rows = {r["question_id"]: r for r in c.execute("SELECT * FROM answers WHERE attempt_id=?", (a["id"],))}
    lines = []
    for n, qid in enumerate(json.loads(a["q_order"]), 1):
        q = qs.get(qid)
        if not q:
            continue
        r = rows.get(qid)
        given = mailer.answer_text(q, r["answer"]) if r else "(no answer)"
        mark = "" if not r else {1: "  [CORRECT]", 0: "  [WRONG]", None: "  [needs marking]"}[r["is_correct"]]
        corr = mailer.answer_text(q, q["answer"]) if q["answer"] else "(not set)"
        lines.append(f"Q{n}. {q['text']}\n    Answer: {given}{mark}\n    Correct: {corr}")
    return lines


def sweep_expired(c) -> int:
    rows = c.execute("SELECT id FROM attempts WHERE status='in_progress' AND deadline < ?",
                     (now() - 2,)).fetchall()
    for r in rows:
        finalize_attempt(c, r["id"], "timed_out", "time_up")
    return len(rows)
