# Frontville College – Online Exam Platform

Students (JSS1–SSS1) type their name, tap their class and write timed exams/tests.
Staff manage everything from `/admin`.

## Run it
```
./run.sh            # Linux / Mac      (Windows: double-click run.bat)
```
Then open `http://localhost:8000` (students) and `http://localhost:8000/admin` (staff).
Python 3.10+ needed. **First login: `admin` / `admin123` – change it in Settings.**
To set it before first start: `ADMIN_USERNAME=... ADMIN_PASSWORD=... ./run.sh`

In a school lab, run it on one computer/server and open `http://<that-computer's-IP>:8000`
on the others. For internet use, put it on a VPS/Render/Railway behind HTTPS (a `Dockerfile` is included;
mount a volume at `/data` – it holds the database, uploads and your settings).

## First-time setup (Settings page)
1. **School** – logo, name, classes, time zone (default Africa/Lagos).
2. **AI** – paste a free Gemini key (aistudio.google.com) or Groq key (console.groq.com). Press *Test the AI*.
   Env alternative: `GEMINI_API_KEY` / `GROQ_API_KEY` + `AI_MODEL`.
3. **Email** – mail server + app password, staff addresses, *Send test email*.
4. Change the admin password.

## Typical use
Exams → New → set title, classes, start/end, minutes, calculator, shuffle, tab-leave limit → **Questions** tab →
upload the paper (docx/pdf/txt/photo) → tick/fix the questions → Add. Students see the exam only between
its start and end time. Results tab: marks, theory marking, CSV, printable result sheet.
Make-ups tab: only admin can give a named student a new window.

## Files
`app/` backend (FastAPI + SQLite) · `static/student` & `static/admin` front ends · `tests/` test scripts.
Back up the `data/` folder to keep everything.
