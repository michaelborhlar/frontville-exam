"""Reads uploaded documents and turns them into exam questions.

Pipeline:  file -> text (docx / pdf / txt / odt / html ...)  -> AI -> clean question list.
Images and scanned PDFs are sent straight to Gemini (vision).
If no AI is configured, or the AI call fails, a pattern-based reader is used so the
admin is never left with nothing.
"""
import base64
import io
import json
import os
import re
import time
import zipfile

import httpx

from .db import get_setting


class AIError(Exception):
    pass


IMG_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif",
}
PLAIN_EXT = {".txt", ".md", ".text", ".csv", ".tsv", ".json", ".log"}

# --------------------------------------------------------------------------- config


def ai_config() -> dict:
    provider = get_setting("ai_provider", "gemini") or "gemini"
    key = get_setting("ai_key", "")
    if not key:
        key = (
            os.environ.get("AI_API_KEY")
            or os.environ.get("GEMINI_API_KEY" if provider == "gemini" else "GROQ_API_KEY", "")
            or ""
        )
    model = get_setting("ai_model", "") or os.environ.get("AI_MODEL", "")
    base = get_setting("ai_base_url", "") or os.environ.get("AI_BASE_URL", "")
    if not model:
        model = {"gemini": "auto", "groq": "llama-3.3-70b-versatile"}.get(provider, "")
    if not base:
        base = {
            "gemini": "https://generativelanguage.googleapis.com",
            "groq": "https://api.groq.com/openai/v1",
        }.get(provider, "")
    return {"provider": provider, "key": key, "model": model, "base": base.rstrip("/")}


def ai_configured() -> bool:
    cfg = ai_config()
    return bool(cfg["key"] and cfg["model"] and cfg["base"])


# --------------------------------------------------------------------------- file -> text


def _docx_text(data: bytes) -> str:
    from .docxread import docx_text
    return docx_text(data)


def _odt_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("content.xml").decode("utf8", "ignore")
    xml = re.sub(r"</text:(p|h)>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    return _unescape(xml)


def _unescape(s: str) -> str:
    import html
    return html.unescape(s)


def _html_text(data: bytes) -> str:
    s = data.decode("utf8", "ignore")
    s = re.sub(r"(?is)<(script|style).*?</\1>", "", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t]+", " ", _unescape(s))


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for p in reader.pages:
        try:
            pages.append(p.extract_text() or "")
        except Exception:
            pages.append("")
    return "\n\n".join(pages)


def read_document(filename: str, data: bytes) -> dict:
    """Returns {'text': str} or {'inline': (mime, bytes)} for vision, plus 'notes'."""
    ext = os.path.splitext(filename.lower())[1]
    notes: list[str] = []
    # Trust what is inside the file over its name (e.g. a .docx saved as .doc, or an old .doc).
    if ext in (".doc", ".dot", ".docx", ".dotx", ".docm", ""):
        from .olddoc import OldDocError, doc_text, is_ole
        if data[:2] == b"PK":
            ext = ".docx"
        elif data[:5] == b"{\\rtf":
            ext = ".rtf"
        elif is_ole(data):
            try:
                text = doc_text(data)
            except OldDocError as e:
                raise AIError(str(e))
            if len(text) < 20:
                raise AIError("No readable text was found in this Word file. If the questions are pictures, "
                              "take clear photos or save the file as PDF and upload that.")
            notes.append("Old Word file (.doc) read. Pictures and equations made with the equation tool inside old .doc files cannot be read. If your paper has maths, open it in Word, save it as .docx and upload that.")
            return {"text": text, "notes": notes}
        elif ext in (".doc", ".dot") and data[:1] in (b"<", b"\xef"):
            ext = ".html"
    if ext in IMG_MIME:
        return {"inline": (IMG_MIME[ext], data), "notes": notes}
    if ext == ".pdf":
        text = _pdf_text(data)
        if len(text.strip()) < 40:
            notes.append("This PDF looks scanned (no selectable text), so it was read as pictures.")
            return {"inline": ("application/pdf", data), "notes": notes}
        return {"text": text, "pdf": ("application/pdf", data), "notes": notes}
    if ext == ".docx" or ext == ".dotx":
        return {"text": _docx_text(data), "notes": notes}
    if ext == ".odt":
        return {"text": _odt_text(data), "notes": notes}
    if ext in (".html", ".htm"):
        return {"text": _html_text(data), "notes": notes}
    if ext in PLAIN_EXT or ext == "":
        for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
            try:
                return {"text": data.decode(enc), "notes": notes}
            except Exception:
                continue
    if ext == ".rtf":
        s = data.decode("latin-1", "ignore")
        s = re.sub(r"\\par[d]?", "\n", s)
        s = re.sub(r"\\'[0-9a-f]{2}", "", s)
        s = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", s)
        return {"text": s, "notes": notes}
    raise AIError(f"'{ext or 'this'}' files are not supported. Use Word (.docx), PDF, text, or a picture.")


# --------------------------------------------------------------------------- prompt

SYSTEM_PROMPT = """You are an expert exam-paper reader for a Nigerian secondary school (JSS1 to SSS1).
You receive the raw text (or pictures) of a teacher's document. The layout is UNPREDICTABLE: it may come from
Word, PDF or a photo, with broken line breaks, tables, columns, missing numbers, typos, mixed styles. Do not rely
on a fixed pattern. READ it the way an experienced teacher would, understand what is a question and what belongs
to it, and return every question as clean structured JSON.

Return ONLY JSON in exactly this shape:
{"subject": string or null,
 "questions": [
   {"type": "mcq" | "short" | "theory",
    "text": string,
    "options": [string, ...],
    "answer": string or null,
    "marks": number or null,
    "ai_suggested": boolean}
 ]}

HOW TO READ
- Find EVERY question, in the document's order. Never skip, merge or invent questions. If the numbering shows
  questions 1 to 40, you must return 40 (unless the document itself skips a number).
- Ignore school name, title, class, time allowed, general instructions ("Answer all questions"), section headings
  ("Section A"), page numbers, headers/footers and the teacher's name. A section heading's instruction
  (e.g. "Choose the correct option", "Fill in the gaps") tells you the TYPE of the questions below it.
- Options come in many forms: "A. B. C. D.", "(a) (b) (c) (d)", "a) b)", "i. ii. iii.", "1. 2. 3.", bullets, one
  per line, several on one line, in a table, or in columns. Recognise all of them. Options belong to the question
  right above them. A long question can have text on several lines: join it into one sentence.
- Options are NEVER part of "text". Put each option's words in "options" WITHOUT its letter/number label and
  without trailing punctuation that is only part of the layout. Keep the original order. A 5th option (E) is fine.
- Options such as "All of the above" or "None of the above" are normal options: keep them.
- If several questions share a passage, diagram description, table or instruction ("Read the passage below and
  answer questions 5 to 8"), copy that shared text at the start of each question that needs it so every
  question stands alone.
- Keep wording faithful. Fix only obvious spacing/typo damage from PDF extraction (e.g. broken words, "fi rst",
  stray hyphens at line ends). Do not rewrite or improve the question. Remove the question number from "text".
- MATHS: copy every formula, number, unit and symbol exactly. Write it as readable plain text with Unicode symbols
  so it looks right everywhere: powers x², x³, 10⁴ (use x^(n+1) when the power is longer), roots √16 and √(x+1),
  fractions 3/4 and (x+1)/(x-1), × ÷ ± ≤ ≥ ≠ ≈ π θ °, angles ∠ABC, triangles △ABC, subscripts H₂O or a_n, percent %,
  naira ₦. Never use LaTeX or dollar signs. Do not solve or simplify anything in the question text. Mixed numbers
  like 2 1/3 stay as written. If part of a formula is unreadable, write your best reading rather than leaving it out.
- A line ending with "[MARKED BY TEACHER]" means the teacher bolded, underlined or highlighted that option in the
  document: treat it as the correct answer if the document gives no other key, and remove the marker text.

TYPES
- "mcq": has listed options. "answer" = the correct option LETTER ("A" for the first option, "B" the second...).
- "short": fill-in-the-blank, one-word, true/false without options, or one-line answer. "options" is []. "answer" is
  the correct word or number; separate acceptable alternatives with "|".
- "theory": needs a written or worked answer (explain, describe, list, define, calculate showing working, essay).
  "options" is []. "answer" is null (or a very short model answer if the document gives one).

ANSWERS IN THE DOCUMENT
- Look everywhere for answers and use them: an answer key at the end ("1. B  2. D", "1-B", "Answers: 1B 2C",
  a table of number/answer), "Answer: C" under a question, a ticked/starred/bold/underlined/circled/highlighted
  option, "Ans." lines, or a marking scheme. Match them to questions using the document's own numbering.
  For an mcq, convert the answer to the option LETTER even if the key gives the option's words.
- A key may give answers for fill-in questions by number as well. Use it.
- {suggest_rule}
- "marks": use the mark stated for that question (or its section) if there is one, otherwise null.

Output valid JSON only, no commentary, no markdown fences."""

SUGGEST_ON = ('If the document gives NO answer for an mcq or short question, solve it yourself as a careful '
              'teacher would and ALWAYS give your best answer (for an mcq the option letter), with "ai_suggested": '
              'true. Only leave "answer" null for theory questions. Never leave an mcq without an answer.')
SUGGEST_OFF = 'If the document gives no answer for a question, set "answer" to null. "ai_suggested" is always false.'

# --------------------------------------------------------------------------- HTTP / providers


def _friendly(r: httpx.Response, cfg: dict) -> str:
    msg = ""
    try:
        j = r.json()
        if isinstance(j, list) and j:
            j = j[0]
        err = j.get("error", j) if isinstance(j, dict) else {}
        msg = err.get("message", "") if isinstance(err, dict) else str(err)
    except Exception:
        msg = r.text[:200]
    if r.status_code in (401, 403) or "API key" in msg:
        return "The AI key was rejected. Check the key in Settings → AI."
    if r.status_code == 404:
        return f"AI model '{cfg['model']}' was not found. Leave the model box empty in Settings → AI to pick one automatically."
    if r.status_code == 429:
        return "The free AI limit has been reached for now. Wait a minute and try again."
    return f"AI service error ({r.status_code}): {msg[:200]}"


def _post(url: str, body: dict, headers: dict, cfg: dict) -> dict:
    last = "AI service did not respond."
    for i in range(3):
        try:
            r = httpx.post(url, json=body, headers=headers, timeout=150)
        except httpx.HTTPError as e:
            last = f"Could not reach the AI service ({type(e).__name__})."
            time.sleep(2 * (i + 1))
            continue
        if r.status_code == 200:
            return r.json()
        last = _friendly(r, cfg)
        if r.status_code in (429, 500, 502, 503, 504) and i < 2:
            time.sleep(5 * (i + 1))
            continue
        raise AIError(last)
    raise AIError(last)


_NOT_TEXT = re.compile(r"image|tts|live|audio|embed|native|computer|robot|vision|learnlm|gemma|imagen|veo|aqa|"
                       r"thinking|exp|dialog|research|banana|deep", re.I)
_FLASH = re.compile(r"^gemini-(\d+(?:\.\d+)?)-flash(-lite)?(-preview[\w\-.]*)?$")
_model_cache: dict = {}


def _candidate_models(cfg) -> list[str]:
    """Newest working Flash models for this key, best first (cached for an hour)."""
    hit = _model_cache.get(cfg["key"])
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    found, token = [], ""
    for _ in range(5):
        url = f"{cfg['base']}/v1beta/models?pageSize=200" + (f"&pageToken={token}" if token else "")
        try:
            r = httpx.get(url, headers={"x-goog-api-key": cfg["key"]}, timeout=30)
        except httpx.HTTPError as e:
            raise AIError(f"Could not reach the AI service ({type(e).__name__}).")
        if r.status_code != 200:
            raise AIError(_friendly(r, cfg))
        j = r.json()
        for m in j.get("models", []):
            name = str(m.get("name", "")).replace("models/", "")
            if "generateContent" in (m.get("supportedGenerationMethods") or []) and not _NOT_TEXT.search(name):
                mm = _FLASH.match(name)
                if mm:
                    ver = tuple(int(x) for x in mm.group(1).split("."))
                    found.append((ver, not mm.group(3), not mm.group(2), name))
        token = j.get("nextPageToken") or ""
        if not token:
            break
    # newest version first; inside a version: stable before preview, full Flash before Flash-Lite
    found.sort(reverse=True)
    names = [f[3] for f in found] or ["gemini-flash-latest", "gemini-2.5-flash"]
    _model_cache[cfg["key"]] = (time.time(), names)
    return names


def _gemini_body(model, system, parts):
    gen = {"responseMimeType": "application/json", "maxOutputTokens": 32768}
    if not model.startswith("gemini-3"):  # Gemini 3 works best at its default temperature
        gen["temperature"] = 0.1
    return {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}], "generationConfig": gen}


def _call_gemini(cfg, system, user_text, inline=None) -> str:
    parts = [{"text": user_text}]
    if inline:
        parts.insert(0, {"inline_data": {"mime_type": inline[0],
                                         "data": base64.b64encode(inline[1]).decode()}})
    auto = cfg["model"] == "auto"
    models = _candidate_models(cfg)[:4] if auto else [cfg["model"]]
    data, last_err = None, None
    for model in models:
        url = f"{cfg['base']}/v1beta/models/{model}:generateContent"
        try:
            data = _post(url, _gemini_body(model, system, parts), {"x-goog-api-key": cfg["key"]},
                         dict(cfg, model=model))
            if auto:  # remember the one that worked
                _model_cache[cfg["key"]] = (time.time(), [model] + [m for m in _candidate_models(cfg) if m != model])
                cfg["used_model"] = model
            break
        except AIError as e:
            last_err = e
            if auto and ("not found" in str(e).lower() or "not available" in str(e).lower()):
                continue  # this model is not open to this key: try the next one
            raise
    if data is None:
        _model_cache.pop(cfg["key"], None)
        raise last_err or AIError("No Gemini model could be used with this key.")
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "empty answer")
        raise AIError(f"The AI returned nothing ({reason}).")
    parts = (cands[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def _call_openai_compat(cfg, system, user_text) -> str:
    url = f"{cfg['base']}/chat/completions"
    body = {
        "model": cfg["model"],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
    }
    data = _post(url, body, {"Authorization": f"Bearer {cfg['key']}"}, cfg)
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError):
        raise AIError("The AI returned an unexpected answer.")


def _ask(cfg, system, user_text, inline=None) -> str:
    if cfg["provider"] == "gemini":
        return _call_gemini(cfg, system, user_text, inline)
    if inline:
        raise AIError("Pictures and scanned PDFs need the Gemini provider. "
                      "Use a typed Word/PDF/text file, or switch to Gemini in Settings → AI.")
    return _call_openai_compat(cfg, system, user_text)


def test_ai() -> str:
    cfg = ai_config()
    if not (cfg["key"] and cfg["model"] and cfg["base"]):
        raise AIError("AI is not set up yet. Add a key in Settings → AI.")
    out = _ask(cfg, 'Reply with JSON only: {"ok": true, "word": "ready"}', "Say ready as JSON.")
    return f"{cfg['provider']} / {cfg.get('used_model') or cfg['model']} replied: {out.strip()[:80]}"


# --------------------------------------------------------------------------- JSON handling


def parse_json_loose(text: str):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        return json.loads(text)
    except ValueError:
        pass
    # salvage complete question objects from truncated output
    dec = json.JSONDecoder()
    k = text.find('"questions"')
    start = text.find("[", k if k >= 0 else 0)
    if start < 0:
        raise AIError("The AI answer could not be read. Try again.")
    i, items = start + 1, []
    while True:
        while i < len(text) and text[i] in " \n\r\t,":
            i += 1
        if i >= len(text) or text[i] != "{":
            break
        try:
            obj, j = dec.raw_decode(text, i)
        except ValueError:
            break
        items.append(obj)
        i = j
    if not items:
        raise AIError("The AI answer could not be read. Try again.")
    return {"questions": items}


LABEL_RE = re.compile(r"^\s*\(?[A-Ha-h1-8][\)\.:]\s+|^\s*\([A-Ha-h]\)\s*")


def strip_label(s: str) -> str:
    return LABEL_RE.sub("", str(s)).strip()


def clean_question(q: dict, suggest: bool = True) -> dict | None:
    if not isinstance(q, dict):
        return None
    text = str(q.get("text") or q.get("question") or "").strip()
    text = re.sub(r"^\s*(?:Q(?:uestion)?\s*)?\d{1,3}\s*[\.\):\-]\s+", "", text)
    if not text:
        return None
    t = str(q.get("type") or q.get("qtype") or "mcq").lower().replace(" ", "_")
    if t in ("mcq", "multiple_choice", "objective", "choice", "multiplechoice"):
        t = "mcq"
    elif t in ("short", "fill", "fill_in", "fill_in_the_blank", "blank", "short_answer", "one_word"):
        t = "short"
    elif t in ("theory", "essay", "long", "long_answer", "subjective"):
        t = "theory"
    else:
        t = "mcq"
    options = [strip_label(o) for o in (q.get("options") or []) if str(o).strip()]
    options = options[:8]
    ans = q.get("answer")
    if isinstance(ans, list):
        ans = "|".join(str(a) for a in ans)
    ans = "" if ans is None else str(ans).strip()

    if t == "mcq" and len(options) < 2:
        t = "short" if "___" in text or "…" in text else "theory"
        options = []
    if t == "mcq":
        letter = ""
        m = re.match(r"^\(?([A-Ha-h])\)?[\.\):]?$", ans)
        if m:
            letter = m.group(1).upper()
        elif ans:
            m2 = re.match(r"^\(?([A-Ha-h])[\)\.:]\s", ans)
            if m2:
                letter = m2.group(1).upper()
            else:
                for idx, o in enumerate(options):
                    if o.strip().lower() == ans.lower():
                        letter = "ABCDEFGH"[idx]
                        break
        if letter and ("ABCDEFGH".index(letter) >= len(options)):
            letter = ""
        ans = letter
    else:
        options = []

    marks = q.get("marks")
    try:
        marks = float(marks)
        if marks <= 0 or marks > 100:
            marks = 1.0
    except (TypeError, ValueError):
        marks = 1.0
    return {
        "qtype": t,
        "text": text,
        "options": options,
        "answer": ans,
        "marks": marks,
        "image": "",
        "explanation": "",
        "ai_suggested": bool(q.get("ai_suggested")) and bool(ans) and suggest,
    }


# --------------------------------------------------------------------------- chunking


KEY_RE = re.compile(r"(?im)^\s*(?:answers?(?:\s*key)?|answer\s*sheet|marking\s*scheme|solutions?)\s*[:\-]?\s*$"
                    r"|^\s*(?:answers?|answer\s*key|marking\s*scheme)\s*[:\-]")


_NUM_LINE = re.compile(r"(?m)^\s*(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[\.\):\-]\s*\S")


def split_chunks(text: str, size: int = 12000) -> list[str]:
    """Cut a long document at the start of a numbered question (never in the middle of one)."""
    if len(text) <= size:
        return [text]
    key_tail = ""
    ms = list(KEY_RE.finditer(text))
    if ms and ms[-1].start() > len(text) * 0.6:
        key_tail = text[ms[-1].start():][:4000]
        text = text[:ms[-1].start()]
    chunks, cur, n = [], [], 0
    for line in text.split("\n"):
        starts_q = bool(_NUM_LINE.match(line)) and not re.match(r"^\s*[\(\[]?[A-Ha-h][\)\]\.]\s", line)
        if n >= size and (starts_q or n >= size * 1.5):
            chunks.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += len(line) + 1
    if cur and "\n".join(cur).strip():
        chunks.append("\n".join(cur))
    if key_tail:
        chunks = [c + "\n\n[ANSWER KEY FROM END OF DOCUMENT]\n" + key_tail for c in chunks]
    return chunks


# --------------------------------------------------------------------------- fallback reader

Q_START = re.compile(r"^\s*(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[\.\):\-]\s*(.+)$", re.I)
OPT_LINE = re.compile(r"^\s*[\(\[]?([A-Ha-h])[\)\]\.:]\s+(.+)$")
ANS_LINE = re.compile(r"^\s*(?:answer|ans|correct answer)\s*[:\-=]\s*\(?([A-Ha-h])\)?\b", re.I)
ANS_LINE_TEXT = re.compile(r"^\s*(?:answer|ans|correct answer)\s*[:\-=]\s*(.+)$", re.I)
INLINE_OPTS = re.compile(r"\(?\b([A-Ha-h])[\)\.]\s+")


def basic_parse(text: str) -> list[dict]:
    lines = [re.sub(r"^•\s*", "", l.rstrip()) for l in text.replace("\r", "").split("\n")]
    # answer key at the end:  1.B 2.C   or   1-B, 2-C
    key: dict[int, str] = {}
    key_idx = None
    for i, l in enumerate(lines):
        if re.match(r"^\s*(answers?(\s*key)?|marking\s*scheme)\s*[:\-]?\s*$", l, re.I) or \
           re.match(r"^\s*(answers?|answer\s*key)\s*[:\-]\s*\d", l, re.I):
            key_idx = i
    if key_idx is not None:
        blob = " ".join(lines[key_idx:])
        for m in re.finditer(r"(\d{1,3})\s*[\.\):\-]?\s*\(?([A-Ha-h])\)?(?=[\s,;.]|$)", blob):
            key[int(m.group(1))] = m.group(2).upper()
        lines = lines[:key_idx]

    blocks, cur = [], None
    for l in lines:
        m = Q_START.match(l)
        if m and not OPT_LINE.match(l):
            if cur:
                blocks.append(cur)
            cur = {"num": int(m.group(1)), "lines": [m.group(2).strip()]}
        elif cur is not None and l.strip():
            cur["lines"].append(l.strip())
    if cur:
        blocks.append(cur)

    out = []
    for b in blocks:
        stem, options, answer = [], [], ""
        for l in b["lines"]:
            am = ANS_LINE.match(l)
            at = ANS_LINE_TEXT.match(l)
            om = OPT_LINE.match(l)
            if am:
                answer = am.group(1).upper()
            elif at:
                answer = at.group(1).strip()
            elif len(INLINE_OPTS.findall(l)) >= 2 and not options:
                parts = INLINE_OPTS.split(l)
                if parts[0].strip():
                    stem.append(parts[0].strip())
                options.extend(p.strip() for p in parts[2::2])
            elif om:
                options.append(om.group(2).strip())
            elif options:
                options[-1] += " " + l
            else:
                stem.append(l)
        q = {"type": "mcq" if len(options) >= 2 else ("short" if "___" in " ".join(stem) else "theory"),
             "text": " ".join(stem).strip(), "options": options,
             "answer": answer or key.get(b["num"], ""), "marks": 1}
        c = clean_question(q, suggest=False)
        if c:
            out.append(c)
    return out


# --------------------------------------------------------------------------- main entry


SUGGEST_SYSTEM = """You are a careful, experienced Nigerian secondary school teacher (JSS1 to SSS1).
You are given exam questions without answers. For each one give the single best correct answer.
- mcq: answer with the option LETTER only ("A" is the first option, "B" the second, ...).
- short: answer with the correct word or number only (use "|" between acceptable alternatives).
Work each question out properly before answering. If a question is ambiguous, choose the most likely intended answer.
Return ONLY JSON: {"answers": [{"id": number, "answer": string}]} with one entry for every id given."""


def _suggest_answers(cfg, items: list[dict]) -> int:
    """Fill in missing answers for mcq/short questions. Returns how many were filled."""
    todo = [(n, q) for n, q in enumerate(items)
            if q["qtype"] in ("mcq", "short") and not q["answer"]]
    filled = 0
    for k in range(0, len(todo), 25):
        batch = todo[k:k + 25]
        payload = []
        for n, q in batch:
            e = {"id": n, "type": q["qtype"], "question": q["text"]}
            if q["qtype"] == "mcq":
                e["options"] = [f"{'ABCDEFGH'[j]}. {o}" for j, o in enumerate(q["options"])]
            payload.append(e)
        raw = _ask(cfg, SUGGEST_SYSTEM, "QUESTIONS:\n" + json.dumps(payload, ensure_ascii=False))
        data = parse_json_loose(raw)
        arr = data.get("answers", []) if isinstance(data, dict) else data
        for a in arr if isinstance(arr, list) else []:
            try:
                n = int(a.get("id"))
            except (TypeError, ValueError, AttributeError):
                continue
            q = items[n] if 0 <= n < len(items) else None
            if not q or q["answer"] or q["qtype"] not in ("mcq", "short"):
                continue
            ans = str(a.get("answer") or "").strip()
            if q["qtype"] == "mcq":
                c = clean_question({"type": "mcq", "text": q["text"], "options": q["options"], "answer": ans})
                ans = c["answer"] if c else ""
            if ans:
                q["answer"], q["ai_suggested"] = ans, True
                filled += 1
    return filled




def _expected_count(chunk: str) -> int:
    nums = {int(m.group(1)) for m in _NUM_LINE.finditer(chunk)}
    nums = {n for n in nums if n <= 200}
    if len(nums) < 5:
        return 0
    top = max(nums)
    return top if len(nums) >= 0.7 * top else len(nums)


def _read_chunk(cfg, system, chunk):
    raw = _ask(cfg, system, "DOCUMENT:\n\n" + chunk)
    data_j = parse_json_loose(raw)
    qs = data_j.get("questions", []) if isinstance(data_j, dict) else data_j
    subj = data_j.get("subject") if isinstance(data_j, dict) else None
    return (qs if isinstance(qs, list) else []), subj


def _read_text(cfg, system, text, size):
    out, subject = [], None
    for chunk in split_chunks(text, size):
        qs, subj = _read_chunk(cfg, system, chunk)
        subject = subject or subj
        out.extend(qs)
    return out, subject


def extract_questions(filename: str, data: bytes, suggest_answers: bool = True) -> dict:
    doc = read_document(filename, data)
    notes = list(doc.get("notes", []))
    cfg = ai_config()
    subject = None

    def finish(questions, method, **extra):
        cleaned = [c for c in (clean_question(q, suggest_answers) for q in questions) if c]
        if method == "ai" and suggest_answers:
            try:
                n = _suggest_answers(cfg, cleaned)
                if n:
                    notes.append(f"The file had no answers for {n} question{'s' if n != 1 else ''}, "
                                 f"so the AI suggested them. Please check those.")
            except AIError as e:
                notes.append(f"Answers could not be suggested by the AI ({e})")
        return {"questions": cleaned, "subject": subject, "method": method, "notes": notes,
                "provider": cfg["provider"] if method == "ai" else None,
                "model": cfg.get("used_model") or (cfg["model"] if cfg["model"] != "auto" else None),
                **extra}

    system = SYSTEM_PROMPT.replace("{suggest_rule}", SUGGEST_ON if suggest_answers else SUGGEST_OFF)

    if "inline" in doc:
        if not ai_configured():
            raise AIError("Pictures and scanned PDFs need AI. Add a free Gemini key in Settings → AI, "
                          "or upload a typed Word/PDF/text file.")
        raw = _ask(cfg, system, "Read this document and return the questions as JSON.", doc["inline"])
        data_j = parse_json_loose(raw)
        qs = data_j.get("questions", []) if isinstance(data_j, dict) else data_j
        subject = data_j.get("subject") if isinstance(data_j, dict) else None
        return finish(qs, "ai")

    text = doc["text"]
    if not text.strip():
        raise AIError("No readable text was found in that file.")

    ai_error = ""
    if ai_configured():
        try:
            want = _expected_count(text)
            best: list = []

            def take(qs, subj=None):
                nonlocal best, subject
                if len(qs) > len(best):
                    best = qs
                subject = subject or subj

            def enough():
                return bool(best) and (not want or len(best) >= 0.9 * want)

            if "pdf" in doc and cfg["provider"] == "gemini":
                # Let the AI look at the real pages: it reads maths, columns and tables far better than extracted text.
                try:
                    raw = _ask(cfg, system, "Read this document and return the questions as JSON.", doc["pdf"])
                    dj = parse_json_loose(raw)
                    q1 = dj.get("questions", []) if isinstance(dj, dict) else dj
                    take(q1 if isinstance(q1, list) else [], dj.get("subject") if isinstance(dj, dict) else None)
                except AIError as e:
                    notes.append(f"Reading the PDF pages directly did not work ({e}). Used its text instead.")
            if not enough():
                qs, subj = _read_text(cfg, system, text, 12000)
                take(qs, subj)
            if not enough() and want:  # still missing questions: read in smaller pieces
                qs, subj = _read_text(cfg, system, text, 4500)
                take(qs, subj)
            if best:
                if want and len(best) < 0.85 * want:
                    notes.append(f"The paper seems to have about {want} questions but only {len(best)} were found. "
                                 f"Please check for missing ones.")
                return finish(best, "ai")
            ai_error = "The AI did not find any questions in this file."
        except AIError as e:
            ai_error = str(e)
        notes.append("The basic reader was used instead.")
        return finish(basic_parse(text), "basic", ai_failed=True, ai_error=ai_error)
    notes.append("AI is not set up yet, so the basic pattern reader was used. "
                 "Add a free key in Settings → AI for much better results.")
    return finish(basic_parse(text), "basic", ai_failed=False, ai_error="")
