#!/usr/bin/env bash
# Start the exam platform on http://localhost:8000
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
python3 -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
