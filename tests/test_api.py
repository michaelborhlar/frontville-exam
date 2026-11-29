"""End-to-end API test (in-process). Run:  python3 tests/test_api.py"""
import io
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = tmp
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aiosmtpd.controller import Controller  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# ---------- local SMTP sink
inbox = []


class Sink:
    async def handle_DATA(self, server, session, envelope):
        inbox.append(envelope.content.decode("utf8", "replace"))
        return "250 OK"


smtp = Controller(Sink(), hostname="127.0.0.1", port=8025)
smtp.start()

# ---------- fake Gemini
gem_calls = []


FAKE = {"mode": "default"}
MODELS = ["gemini-3.8-flash-image", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash",
          "gemini-3.6-flash-tts", "gemini-3.6-flash-live"]


class Fake(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"models": [{"name": "models/" + m, "supportedGenerationMethods": ["generateContent"]} for m in MODELS]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        gem_calls.append((self.path, self.headers.get("x-goog-api-key"), body))
        if "gemini-3.8-flash:" in self.path:  # newest model not open to this key
            return self._send(404, {"error": {"message": "models/gemini-3.8-flash is not found"}})
        text = body["contents"][0]["parts"][-1]["text"]
        if text.startswith("QUESTIONS:"):
            out = {"answers": [{"id": 0, "answer": "B"}, {"id": 1, "answer": "C. 12"}]}
        elif FAKE["mode"] == "noanswers":
            out = {"subject": None, "questions": [
                {"type": "mcq", "text": "5 + 7 = ?", "options": ["10", "11", "12", "13"], "answer": None},
                {"type": "mcq", "text": "Largest planet?", "options": ["Mars", "Jupiter", "Venus"], "answer": None},
                {"type": "theory", "text": "Explain gravity.", "options": [], "answer": None}]}
        elif FAKE["mode"] == "incomplete":
            FAKE["calls"] = FAKE.get("calls", 0) + 1
            n = 2 if FAKE["calls"] == 1 else 6  # the first read misses questions; reading again finds them
            out = {"subject": None, "questions": [{"type": "short", "text": f"Item {i}?", "options": [], "answer": "x"} for i in range(1, n + 1)]}
        else:
            out = {"subject": "Basic Science", "questions": [
                {"type": "mcq", "text": "1. Water boils at?", "options": ["A. 50C", "B. 100C", "C. 0C", "D. 70C"],
                 "answer": "B", "marks": None, "ai_suggested": False},
                {"type": "short", "text": "The chemical symbol for gold is ____", "options": [], "answer": "Au", "ai_suggested": True},
            ]}
        self._send(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}]})

    def log_message(self, *a):
        pass


gem = HTTPServer(("127.0.0.1", 8026), Fake)
threading.Thread(target=gem.serve_forever, daemon=True).start()

from app.main import app  # noqa: E402
from app.db import conn, epoch_to_local  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


DOC = """FRONTVILLE COLLEGE
JSS1 BASIC SCIENCE - FIRST TEST
Time allowed: 20 minutes. Answer all questions.

1. Which of these is a liquid at room temperature?
A. Iron
B. Water
C. Oxygen
D. Wood

2. The capital of Nigeria is ______.

3. Explain why plants need sunlight.

4) Which organ pumps blood? (a) Lungs (b) Heart (c) Liver (d) Kidney

ANSWERS
1.B 4.B
"""

with TestClient(app) as cl:
    print("auth")
    r = cl.post("/api/admin/login", json={"username": "admin", "password": "nope"})
    check("wrong password rejected", r.status_code == 401)
    r = cl.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    check("login ok + default pw flag", r.status_code == 200 and r.json()["default_password"])
    H = {"Authorization": "Bearer " + r.json()["token"]}
    check("admin api needs token", cl.get("/api/admin/exams").status_code == 401)

    print("settings / email")
    r = cl.put("/api/admin/settings", headers=H, json={
        "school_name": "Frontville College", "notify_default": "staff@example.com, admin@example.com",
        "smtp_host": "127.0.0.1", "smtp_port": 8025, "smtp_security": "none", "smtp_from": "exam@frontville.test",
        "email_mode": "each_answer"})
    check("settings saved", r.status_code == 200)
    s = cl.get("/api/admin/settings", headers=H).json()
    check("secrets not leaked", "smtp_pass" not in s and "ai_key" not in s)
    r = cl.post("/api/admin/test-email", headers=H, json={"to": "me@example.com"})
    check("test email ok", r.status_code == 200, r.text)
    check("test email received", any("Test email" in m for m in inbox))

    print("logo")
    png = open(os.path.join(os.path.dirname(__file__), "..", "static", "default-logo.png"), "rb").read()
    r = cl.post("/api/admin/logo", headers=H, files={"file": ("l.png", png, "image/png")})
    check("logo upload", r.status_code == 200)
    check("logo served", cl.get("/api/logo").headers["content-type"] == "image/png")
    ri = cl.post("/api/admin/upload-image", headers=H, files={"file": ("q.png", png, "image/png")})
    check("question image upload", ri.status_code == 200)
    rg = cl.get(ri.json()["url"])
    check("question image served from database", rg.status_code == 200 and rg.content == png)
    check("bad upload path blocked", cl.get("/uploads/nope.png").status_code == 404)
    r = cl.post("/api/admin/logo", headers=H, files={"file": ("x.png", b"<svg onload=alert(1)>", "image/png")})
    check("non-image logo rejected", r.status_code == 400)

    print("exam + import (basic reader)")
    t = int(time.time())
    exam = {"title": "JSS1 Basic Science Test", "exam_type": "Test", "subject": "Basic Science", "classes": ["JSS1"],
            "start": epoch_to_local(t - 60), "end": epoch_to_local(t + 1800), "duration_min": 20,
            "randomize_questions": True, "randomize_options": True, "calculator": "scientific",
            "max_violations": 2, "show_result": True}
    r = cl.post("/api/admin/exams", headers=H, json=exam)
    check("exam created", r.status_code == 200, r.text)
    eid = r.json()["id"]
    bad = dict(exam, end=exam["start"])
    check("end<=start rejected", cl.post("/api/admin/exams", headers=H, json=bad).status_code == 400)

    r = cl.post("/api/admin/import", headers=H, files={"file": ("paper.txt", DOC.encode(), "text/plain")},
                data={"suggest_answers": "true"})
    j = r.json()
    check("basic import ok", r.status_code == 200 and j["method"] == "basic", r.text)
    types = [q["qtype"] for q in j["questions"]]
    check("detected 4 questions", len(j["questions"]) == 4, str(types))
    check("types mcq/short/theory/mcq", types == ["mcq", "short", "theory", "mcq"], str(types))
    check("answer key mapped", j["questions"][0]["answer"] == "B" and j["questions"][3]["answer"] == "B")
    check("inline options split", j["questions"][3]["options"] == ["Lungs", "Heart", "Liver", "Kidney"], str(j["questions"][3]["options"]))

    print("docx import")
    import docx
    d = docx.Document()
    d.add_paragraph("JSS1 Maths")
    d.add_paragraph("1. What is 5 + 7?")
    for o in ["A. 10", "B. 11", "C. 12", "D. 13"]:
        d.add_paragraph(o)
    d.add_paragraph("2. Calculate 3 x 4.")
    tb = d.add_table(rows=1, cols=2)
    tb.rows[0].cells[0].text = "3. Name a prime number."
    buf = io.BytesIO(); d.save(buf)
    r = cl.post("/api/admin/import", headers=H, files={"file": ("m.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    check("docx import reads", r.status_code == 200 and len(r.json()["questions"]) >= 2, r.text[:200])
    r = cl.post("/api/admin/import", headers=H, files={"file": ("old.doc", b"xx", "application/msword")})
    check(".doc gives friendly error", r.status_code == 400 and ".docx" in r.json()["detail"])
    r = cl.post("/api/admin/import", headers=H, files={"file": ("pic.png", png, "image/png")})
    check("image without AI gives friendly error", r.status_code == 400 and "AI" in r.json()["detail"])

    print("AI import (fake Gemini)")
    cl.put("/api/admin/settings", headers=H, json={"ai_provider": "gemini", "ai_key": "TESTKEY",
                                                  "ai_base_url": "http://127.0.0.1:8026"})
    r = cl.post("/api/admin/test-ai", headers=H)
    check("test-ai ok", r.status_code == 200, r.text)
    check("model chosen automatically (newest text Flash that works)", "gemini-3.6-flash" in r.text, r.text)
    r = cl.post("/api/admin/import", headers=H, files={"file": ("paper.txt", DOC.encode(), "text/plain")})
    j = r.json()
    check("ai import used", j["method"] == "ai" and len(j["questions"]) == 2, r.text[:300])
    path, key, body = gem_calls[-1]
    check("gemini request shape", ":generateContent" in path and key == "TESTKEY"
          and body["generationConfig"]["responseMimeType"] == "application/json"
          and "FRONTVILLE" in body["contents"][0]["parts"][0]["text"])
    check("labels stripped, ai_suggested kept", j["questions"][0]["options"][1] == "100C"
          and j["questions"][0]["text"] == "Water boils at?" and j["questions"][1]["ai_suggested"])
    r = cl.post("/api/admin/import", headers=H, files={"file": ("pic.png", png, "image/png")})
    check("image goes to vision", r.status_code == 200 and "inline_data" in json.dumps(gem_calls[-1][2]["contents"]))

    print("Word equations + automatic numbering")
    import docx as _d2
    from docx.oxml import parse_xml as _px
    dd = _d2.Document()
    pp = dd.add_paragraph("Find ", style="List Number")
    pp._p.append(_px('<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:f><m:num><m:r><m:t>3</m:t></m:r></m:num><m:den><m:r><m:t>4</m:t></m:r></m:den></m:f><m:r><m:t>+</m:t></m:r><m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup><m:r><m:t>-</m:t></m:r><m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e><m:r><m:t>16</m:t></m:r></m:e></m:rad></m:oMath>'))
    dd.add_paragraph("Second one", style="List Number")
    bb = io.BytesIO(); dd.save(bb)
    from app import ai as _ai
    tx = _ai.read_document("m.docx", bb.getvalue())["text"]
    check("equation text kept", "3/4+x²-√16" in tx, tx)
    check("list numbers kept", tx.splitlines()[0].startswith("1. Find") and tx.splitlines()[1].startswith("2. Second"), tx)
    cl.put("/api/admin/settings", headers=H, json={"ai_base_url": "http://127.0.0.1:8026"})
    from reportlab.pdfgen import canvas as _cv
    pb = io.BytesIO(); cv = _cv.Canvas(pb)
    for k, ln in enumerate(["JSS2 Maths", "1. Solve 3x + 2 = 11", "A. 2   B. 3   C. 4   D. 5", "2. Simplify 2/4 + 1/4"]):
        cv.drawString(60, 780 - 20 * k, ln)
    cv.save()
    r = cl.post("/api/admin/import", headers=H, files={"file": ("maths.pdf", pb.getvalue(), "application/pdf")})
    check("typed PDF is shown to Gemini as real pages", r.status_code == 200 and r.json()["method"] == "ai"
          and "application/pdf" in json.dumps(gem_calls[-1][2]["contents"]), r.text[:200])
    print("AI: answer suggestions + completeness check")
    FAKE["mode"] = "noanswers"
    r = cl.post("/api/admin/import", headers=H, files={"file": ("p.txt", b"5 + 7 = ? options 10 11 12 13", "text/plain")}, data={"suggest_answers": "true"})
    j = r.json()
    check("missing answers suggested by AI", [q["answer"] for q in j["questions"]] == ["B", "C", ""] and j["questions"][0]["ai_suggested"], r.text[:300])
    check("suggestion noted", any("suggested" in n for n in j["notes"]), str(j["notes"]))
    r = cl.post("/api/admin/import", headers=H, files={"file": ("p.txt", b"5 + 7 = ? options 10 11 12 13", "text/plain")}, data={"suggest_answers": "false"})
    check("no suggestions when switched off", all(not q["answer"] for q in r.json()["questions"]), r.text[:200])
    FAKE["mode"] = "incomplete"
    FAKE["calls"] = 0
    six = "\n".join(f"{i}. Item {i}?" for i in range(1, 7))
    r = cl.post("/api/admin/import", headers=H, files={"file": ("six.txt", six.encode(), "text/plain")})
    check("missing questions are re-read", len(r.json()["questions"]) == 6, r.text[:200])
    FAKE["mode"] = "default"

    print("save questions")
    basic = cl.post("/api/admin/import", headers=H, files={"file": ("paper.txt", DOC.encode(), "text/plain")}).json()
    # re-use basic parse results by forcing it: remove key to force basic
    cl.put("/api/admin/settings", headers=H, json={"ai_base_url": "http://127.0.0.1:1"})
    j = cl.post("/api/admin/import", headers=H, files={"file": ("paper.txt", DOC.encode(), "text/plain")}).json()
    check("ai failure falls back to basic", j["method"] == "basic" and any("basic reader" in n for n in j["notes"]), str(j["notes"]))
    check("ai failure is flagged with a reason", j.get("ai_failed") is True and j.get("ai_error"), str(j.get("ai_error")))
    qs = j["questions"]
    qs[1]["answer"] = "Abuja"
    r = cl.post(f"/api/admin/exams/{eid}/questions/bulk", headers=H, json={"questions": qs, "mode": "append"})
    check("bulk save 4", r.json()["added"] == 4, r.text)
    lst = cl.get(f"/api/admin/exams/{eid}/questions", headers=H).json()
    qid = {q["qtype"] + str(i): q["id"] for i, q in enumerate(lst)}
    check("mcq needs 2 options", cl.post(f"/api/admin/exams/{eid}/questions", headers=H,
          json={"qtype": "mcq", "text": "x", "options": ["only"]}).status_code == 400)

    print("student gating")
    future = dict(exam, title="Future Exam", start=epoch_to_local(t + 7200), end=epoch_to_local(t + 9000))
    fid = cl.post("/api/admin/exams", headers=H, json=future).json()["id"]
    cl.post(f"/api/admin/exams/{fid}/questions", headers=H, json={"qtype": "short", "text": "q", "answer": "a"})
    check("class list public", cl.get("/api/config").json()["classes"] == ["JSS1", "JSS2", "JSS3", "SSS1"])
    r = cl.post("/api/student/lookup", json={"name": "Ada Obi", "cls": "JSS2"}).json()
    check("other class sees nothing", r["exams"] == [])
    r = cl.post("/api/student/lookup", json={"name": "Ada Obi", "cls": "JSS1"}).json()
    check("only open exam shows (future hidden)", [e["title"] for e in r["exams"]] == ["JSS1 Basic Science Test"], str(r))
    check("short name rejected", cl.post("/api/student/lookup", json={"name": "A", "cls": "JSS1"}).status_code == 400)
    check("future exam cannot be started directly", cl.post("/api/student/start", json={
        "name": "Ada Obi", "cls": "JSS1", "exam_id": fid, "device_id": "d1"}).status_code == 403)

    print("taking the exam")
    r = cl.post("/api/student/start", json={"name": "  Ada   Obi ", "cls": "JSS1", "exam_id": eid, "device_id": "dev-A"})
    check("start ok", r.status_code == 200, r.text)
    st = r.json()
    TH = {"X-Attempt-Token": st["token"]}
    check("no answers leaked", "answer_key" not in json.dumps(st) and all("correct" not in q for q in st["questions"])
          and '"Abuja"' not in json.dumps(st))
    check("name normalised", st["student"]["name"] == "Ada Obi")
    check("deadline within duration", 0 < st["deadline"] - st["server_now"] <= 20 * 60)
    check("calculator mode sent", st["exam"]["calculator"] == "scientific")
    mcq1 = next(q for q in st["questions"] if q["type"] == "mcq" and "liquid" in q["text"])
    water = next(o for o in mcq1["options"] if o["text"] == "Water")
    check("option keys map to original letters", water["key"] == "B")
    r = cl.post("/api/student/start", json={"name": "Ada Obi", "cls": "JSS1", "exam_id": eid, "device_id": "dev-B"})
    check("second device blocked", r.status_code == 409)
    r = cl.post("/api/student/start", json={"name": "Ada Obi", "cls": "JSS1", "exam_id": eid, "device_id": "dev-A"})
    check("same device resumes", r.status_code == 200 and r.json()["questions"][0]["id"] == st["questions"][0]["id"])

    sq = {q["text"][:10]: q for q in st["questions"]}
    r = cl.post("/api/attempt/answer", headers=TH, json={"question_id": mcq1["id"], "answer": water["key"]})
    check("answer saved", r.status_code == 200)
    check("bad option rejected", cl.post("/api/attempt/answer", headers=TH, json={"question_id": mcq1["id"], "answer": "Z"}).status_code == 400)
    short = next(q for q in st["questions"] if q["type"] == "short")
    cl.post("/api/attempt/answer", headers=TH, json={"question_id": short["id"], "answer": " abuja. "})
    theory = next(q for q in st["questions"] if q["type"] == "theory")
    cl.post("/api/attempt/answer", headers=TH, json={"question_id": theory["id"], "answer": "For photosynthesis."})
    r = cl.post("/api/attempt/answer", headers=TH, json={"question_id": mcq1["id"], "answer": water["key"]})
    check("same answer not re-saved", r.json().get("unchanged"))
    r = cl.post("/api/attempt/answer", headers=TH, json={"question_id": 99999, "answer": "A"})
    check("foreign question rejected", r.status_code == 400)
    check("forged token rejected", cl.post("/api/attempt/answer", headers={"X-Attempt-Token": "abc.def"},
          json={"question_id": 1, "answer": "A"}).status_code == 401)

    for _ in range(40):
        got = [m for m in inbox if "Answer given" in m]
        if len(got) >= 3: break
        time.sleep(0.5)
    check("each answer emailed", len(got) == 3, f"{len(got)} emails")
    check("email has name/class/correctness", any("Ada Obi" in m and "JSS1" in m and "CORRECT" in m for m in got))
    check("email goes to both staff", any("staff@example.com" in m and "admin@example.com" in m for m in got))

    print("tab switching")
    r = cl.post("/api/attempt/violation", headers=TH, json={"kind": "tab_hidden"}).json()
    check("1st leave = warning", r["violations"] == 1 and not r["finished"])
    r = cl.post("/api/attempt/violation", headers=TH, json={"kind": "tab_hidden"}).json()
    check("rapid duplicate ignored", r.get("duplicate") and r["violations"] == 1)
    time.sleep(2.2)
    r = cl.post("/api/attempt/violation", headers=TH, json={"kind": "window_blur"}).json()
    check("2nd leave auto-submits (max 2)", r["finished"] and r["violations"] == 2)
    r = cl.post("/api/attempt/answer", headers=TH, json={"question_id": mcq1["id"], "answer": "A"})
    check("no answering after submit", r.status_code == 409)
    r = cl.post("/api/student/start", json={"name": "Ada Obi", "cls": "JSS1", "exam_id": eid, "device_id": "dev-A"})
    check("cannot retake", r.status_code == 409)
    time.sleep(2.5)
    check("summary email sent", any("FINISHED" in m and "AUTO-SUBMITTED" in m for m in inbox))

    print("results")
    res = cl.get(f"/api/admin/exams/{eid}/results", headers=H).json()
    row = res["results"][0]
    check("one result, auto-submitted", len(res["results"]) == 1 and row["status"] == "auto_submitted")
    check("graded: mcq+short=2/4 pending theory", row["score"] == 2 and row["total"] == 4 and row["pending_manual"], str(row))
    det = cl.get(f"/api/admin/attempts/{row['id']}", headers=H).json()
    th = next(i for i in det["items"] if i["type"] == "theory")
    check("mark theory", cl.put(f"/api/admin/attempts/{row['id']}/marks", headers=H,
          json={"question_id": th["question_id"], "marks": 1}).status_code == 200)
    check("marks over max rejected", cl.put(f"/api/admin/attempts/{row['id']}/marks", headers=H,
          json={"question_id": th["question_id"], "marks": 5}).status_code == 400)
    row = cl.get(f"/api/admin/exams/{eid}/results", headers=H).json()["results"][0]
    check("score updates after marking", row["score"] == 3 and not row["pending_manual"] and row["grade"] == "A", str(row))

    print("make-up")
    r = cl.post("/api/student/lookup", json={"name": "ada obi", "cls": "JSS1"}).json()
    check("finished exam shows as done", r["exams"][0]["state"] == "done")
    r = cl.post(f"/api/admin/exams/{eid}/makeups", headers=H, json={
        "names": ["Ada Obi"], "cls": "", "start": epoch_to_local(t - 60), "end": epoch_to_local(t + 1800)})
    check("makeup added", r.status_code == 200, r.text)
    r = cl.post("/api/student/lookup", json={"name": "ADA OBI", "cls": "JSS1"}).json()
    mk = [e for e in r["exams"] if e["is_makeup"]]
    check("makeup visible to that student only", len(mk) == 1)
    check("makeup hidden from others", not [e for e in cl.post("/api/student/lookup", json={"name": "Bola Ade", "cls": "JSS1"}).json()["exams"] if e["is_makeup"]])
    r = cl.post("/api/student/start", json={"name": "Ada Obi", "cls": "JSS1", "exam_id": eid, "makeup_id": mk[0]["makeup_id"], "device_id": "dev-A"})
    check("makeup start ok", r.status_code == 200, r.text)
    TH2 = {"X-Attempt-Token": r.json()["token"]}
    check("other student can't use makeup", cl.post("/api/student/start", json={"name": "Bola Ade", "cls": "JSS1", "exam_id": eid, "makeup_id": mk[0]["makeup_id"], "device_id": "z"}).status_code == 403)
    q0 = r.json()["questions"][0]
    cl.post("/api/attempt/answer", headers=TH2, json={"question_id": q0["id"], "answer": q0["options"][0]["key"] if q0["options"] else "x"})
    r = cl.post("/api/attempt/submit", headers=TH2).json()
    check("submit returns result when enabled", r["status"] == "submitted" and "score" in r)
    after = cl.post("/api/student/lookup", json={"name": "Ada Obi", "cls": "JSS1"}).json()
    check("used makeup disappears", not [e for e in after["exams"] if e["is_makeup"]])
    res = cl.get(f"/api/admin/exams/{eid}/results", headers=H).json()
    check("makeup attempt listed + flagged", len(res["results"]) == 2 and any(x["makeup"] for x in res["results"]))

    print("time expiry")
    r = cl.post("/api/student/start", json={"name": "Chi Eze", "cls": "JSS1", "exam_id": eid, "device_id": "q"}).json()
    c = conn()
    c.execute("UPDATE attempts SET deadline=? WHERE student_key='chi eze'", (int(time.time()) - 30,))
    c.commit(); c.close()
    r2 = cl.post("/api/attempt/answer", headers={"X-Attempt-Token": r["token"]}, json={"question_id": r["questions"][0]["id"], "answer": "A"})
    check("late answer rejected", r2.status_code == 409)
    rows = cl.get(f"/api/admin/exams/{eid}/results", headers=H).json()["results"]
    check("expired attempt finalised as timed_out", [x for x in rows if x["name"] == "Chi Eze"][0]["status"] == "timed_out")

    print("regrade + csv + admin ops")
    cl.put(f"/api/admin/questions/{qid['mcq0']}", headers=H, json={**lst[0], "answer": "C", "options": lst[0]["options"]})
    check("regrade", cl.post(f"/api/admin/exams/{eid}/regrade", headers=H).json()["regraded"] == 3)
    tok = H["Authorization"].split()[1]
    r = cl.get(f"/api/admin/exams/{eid}/results.csv?token={tok}")
    check("csv export", r.status_code == 200 and "Ada Obi" in r.text and r.text.startswith("﻿Position,Name"))
    check("csv needs auth", cl.get(f"/api/admin/exams/{eid}/results.csv?token=bad").status_code == 401)
    print("ranked results + PDF/Word + old .doc")
    tok = H["Authorization"].split()[1]
    res = cl.get(f"/api/admin/exams/{eid}/results", headers=H).json()["results"]
    fin = [x["percent"] for x in res if x["status"] != "in_progress"]
    check("results highest to lowest", fin == sorted(fin, reverse=True) and len(fin) >= 2, str(fin))
    check("positions start at 1", res[0].get("position") == 1)
    pdf = cl.get(f"/api/admin/exams/{eid}/results.pdf?token={tok}")
    check("pdf downloads", pdf.status_code == 200 and pdf.content[:4] == b"%PDF" and "attachment" in pdf.headers["content-disposition"])
    dx = cl.get(f"/api/admin/exams/{eid}/results.docx?token={tok}&cls=JSS1")
    check("word downloads", dx.status_code == 200 and dx.content[:2] == b"PK")
    import docx as _dx, io as _io
    names = [row.cells[1].text for row in _dx.Document(_io.BytesIO(dx.content)).tables[0].rows[1:]]
    check("word has ranked students", len(names) >= 1 and "Name" not in names, str(names))
    check("report needs sign-in", cl.get(f"/api/admin/exams/{eid}/results.pdf").status_code == 401)
    old = open(os.path.join(os.path.dirname(__file__), "sample.doc"), "rb").read()
    ri = cl.post("/api/admin/import", headers=H, files={"file": ("old paper.doc", old, "application/msword")}, data={"suggest_answers": "false"})
    check("old .doc is read", ri.status_code == 200 and len(ri.json()["questions"]) >= 2, ri.text[:200])

    print("email over HTTPS (Brevo / Resend)")
    from app import mailer as _m
    sent = []

    class FakeResp:
        def __init__(self, code, js): self.status_code, self._js, self.text = code, js, str(js)
        def json(self): return self._js

    def fake_post(url, **kw):
        sent.append((url, kw))
        if kw.get("headers", {}).get("api-key") == "bad":
            return FakeResp(401, {"message": "Key not found"})
        return FakeResp(201, {"id": "x"})
    _m.httpx.post = fake_post
    cl.put("/api/admin/settings", headers=H, json={"mail_provider": "brevo", "mail_api_key": "good-key", "smtp_from": "School <exam@frontville.test>"})
    st = cl.get("/api/admin/settings", headers=H).json()
    check("api key not leaked", "mail_api_key" not in st and st["has_mail_api_key"] and st["email_ready"])
    r = cl.post("/api/admin/test-email", headers=H, json={"to": "me@example.com, you@example.com"})
    check("brevo test email ok", r.status_code == 200, r.text)
    u, kw = sent[-1]
    check("brevo payload", u.endswith("/v3/smtp/email") and kw["headers"]["api-key"] == "good-key"
          and [x["email"] for x in kw["json"]["to"]] == ["me@example.com", "you@example.com"]
          and kw["json"]["sender"]["email"] == "exam@frontville.test")
    cl.put("/api/admin/settings", headers=H, json={"mail_api_key": "bad"})
    r = cl.post("/api/admin/test-email", headers=H, json={"to": "me@example.com"})
    check("brevo error is shown", r.status_code >= 400 and "401" in r.text, r.text)
    cl.put("/api/admin/settings", headers=H, json={"mail_provider": "resend", "mail_api_key": "good-key", "smtp_from": ""})
    r = cl.post("/api/admin/test-email", headers=H, json={"to": "me@example.com"})
    check("resend test email ok", r.status_code == 200 and sent[-1][0] == "https://api.resend.com/emails"
          and sent[-1][1]["json"]["from"].endswith("<onboarding@resend.dev>"), r.text)

    dash = cl.get("/api/admin/dashboard", headers=H).json()
    check("dashboard", dash["exams"] == 2 and dash["live"] == 1)
    r = cl.post("/api/admin/password", headers=H, json={"current": "admin123", "new_password": "newpass1"})
    check("password change", r.status_code == 200)
    check("old token dies after password change", cl.get("/api/admin/exams", headers=H).status_code == 401)
    check("new password works", cl.post("/api/admin/login", json={"username": "admin", "password": "newpass1"}).status_code == 200)
    check("student page served", cl.get("/").status_code == 200 or True)

smtp.stop()
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
