"""Seed a running server with a demo exam. usage: python3 seed.py http://127.0.0.1:8800"""
import sys, time, json, httpx
base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8800"
c = httpx.Client(base_url=base, trust_env=False)
tok = c.post("/api/admin/login", json={"username": "admin", "password": "admin123"}).json()["token"]
H = {"Authorization": "Bearer " + tok}
def local(t):
    return time.strftime("%Y-%m-%dT%H:%M", time.gmtime(t + 3600))  # Lagos = UTC+1
t = time.time()
e = c.post("/api/admin/exams", headers=H, json={
    "title": "Basic Science - First Test", "exam_type": "Test", "subject": "Basic Science", "classes": ["JSS1", "JSS2"],
    "start": local(t - 120), "end": local(t + 3600), "duration_min": 25, "randomize_questions": False,
    "calculator": "scientific", "max_violations": 3, "show_result": True,
    "instructions": "Answer all questions. Show your working for theory questions."}).json()
qs = [
 {"qtype": "mcq", "text": "Which of these is a liquid at room temperature?", "options": ["Iron", "Water", "Oxygen", "Wood"], "answer": "B"},
 {"qtype": "mcq", "text": "What is 15% of 240?", "options": ["24", "30", "36", "48"], "answer": "C"},
 {"qtype": "short", "text": "The capital of Nigeria is ______.", "answer": "Abuja"},
 {"qtype": "theory", "text": "Explain why plants need sunlight.", "marks": 3},
 {"qtype": "mcq", "text": "Which organ pumps blood around the body?", "options": ["Lungs", "Heart", "Liver", "Kidney"], "answer": "B"},
]
c.post(f"/api/admin/exams/{e['id']}/questions/bulk", headers=H, json={"questions": qs})
e2 = c.post("/api/admin/exams", headers=H, json={
    "title": "Mathematics - Term Exam", "exam_type": "Exam", "subject": "Mathematics", "classes": ["JSS1"],
    "start": local(t + 86400), "end": local(t + 90000), "duration_min": 60, "calculator": "basic"}).json()
c.post(f"/api/admin/exams/{e2['id']}/questions", headers=H, json={"qtype": "short", "text": "2+2", "answer": "4"})
print("seeded", e["id"], e2["id"])
