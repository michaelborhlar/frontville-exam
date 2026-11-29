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
        model = {"gemini": "gemini-2.5-flash", "groq": "llama-3.3-70b-versatile"}.get(provider, "")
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
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    out = []
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = Paragraph(child, d).text.strip()
            if not t:
                out.append("")
                continue
            numbered = child.find(f".//{ns}numPr") is not None
            out.append(("• " if numbered else "") + t)
        elif tag == "tbl":
            tbl = Table(child, d)
            for row in tbl.rows:
                seen, cells = set(), []
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    cells.append(cell.text.strip().replace("\n", " / "))
                out.append(" | ".join(cells))
    return "\n".join(out)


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
            notes.append("Old Word file (.doc) read. Pictures inside it are not read; check the questions.")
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
        return {"text": text, "notes": notes}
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

SYSTEM_PROMPT = """You are an exam-paper reader for a Nigerian secondary school (JSS1 to SSS1).
You receive the raw content of a teacher's document (it can be in ANY layout or template) and must
find every exam question in it and return them as clean structured JSON.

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

Rules:
- Decide for yourself what is a question. Ignore school names, titles, class, time allowed, general
  instructions, page numbers, headers/footers and the teacher's name. Never invent questions.
- type "mcq": a question with listed options (A,B,C,D / a,b,c,d / 1,2,3,4 / bullets). Put the option
  text in "options" WITHOUT the letter or number label. "answer" is the correct option LETTER
  ("A" for the first option, "B" for the second, ...).
- type "short": fill-in-the-blank or one-word / one-line answer questions (e.g. "The capital of Nigeria is ____").
  "options" is []. "answer" is the correct word/number; separate acceptable alternatives with "|".
- type "theory": questions needing a written/working-out answer (explain, describe, calculate and show
  working, essay). "options" is []. "answer" is a short model answer or null.
- Keep the question wording as written (fix only obvious spacing problems). Do not include the question
  number in "text". Write maths in plain text: x^2, sqrt(16), 3/4, 5 x 6.
- If several questions share a passage, table or instruction (e.g. "Read the passage below"), repeat that
  shared text at the start of each question that needs it so every question can stand alone.
- Find the correct answers if the document contains them anywhere (answer key, marking scheme, ticked or
  bold or underlined option, "Answer: B"). Match them to questions by the document's own numbering.
- {suggest_rule}
- "marks": use the mark given in the document, otherwise null.
- Keep questions in the document's order. Output valid JSON only, no commentary."""

SUGGEST_ON = ('If the document gives NO answer for a question, work out the most likely correct answer yourself '
              'and set "ai_suggested": true for that question. If you are not sure, leave "answer" null.')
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
        return f"AI model '{cfg['model']}' was not found. Change the model name in Settings → AI."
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


def _call_gemini(cfg, system, user_text, inline=None) -> str:
    url = f"{cfg['base']}/v1beta/models/{cfg['model']}:generateContent"
    parts = [{"text": user_text}]
    if inline:
        parts.insert(0, {"inline_data": {"mime_type": inline[0],
                                         "data": base64.b64encode(inline[1]).decode()}})
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    data = _post(url, body, {"x-goog-api-key": cfg["key"]}, cfg)
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "empty answer")
        raise AIError(f"The AI returned nothing ({reason}).")
    parts = (cands[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts)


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
    return f"{cfg['provider']} / {cfg['model']} replied: {out.strip()[:80]}"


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


def split_chunks(text: str, size: int = 22000) -> list[str]:
    if len(text) <= size:
        return [text]
    key_tail = ""
    ms = list(KEY_RE.finditer(text))
    if ms and ms[-1].start() > len(text) * 0.6:
        key_tail = text[ms[-1].start():][:4000]
    paras = re.split(r"\n\s*\n", text)
    chunks, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > size:
            chunks.append(cur)
            cur = ""
        cur += p + "\n\n"
    if cur.strip():
        chunks.append(cur)
    if key_tail:
        chunks = [c if key_tail[:50] in c else c + "\n\n[ANSWER KEY FROM END OF DOCUMENT]\n" + key_tail
                  for c in chunks]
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


def extract_questions(filename: str, data: bytes, suggest_answers: bool = True) -> dict:
    doc = read_document(filename, data)
    notes = list(doc.get("notes", []))
    cfg = ai_config()
    subject = None

    def finish(questions, method):
        cleaned = [c for c in (clean_question(q, suggest_answers) for q in questions) if c]
        return {"questions": cleaned, "subject": subject, "method": method, "notes": notes,
                "provider": cfg["provider"] if method == "ai" else None}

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

    if ai_configured():
        try:
            all_q = []
            for n, chunk in enumerate(split_chunks(text), 1):
                raw = _ask(cfg, system, "DOCUMENT:\n\n" + chunk)
                data_j = parse_json_loose(raw)
                qs = data_j.get("questions", []) if isinstance(data_j, dict) else data_j
                if isinstance(data_j, dict) and data_j.get("subject") and not subject:
                    subject = data_j["subject"]
                all_q.extend(qs)
            if all_q:
                return finish(all_q, "ai")
            notes.append("The AI found no questions, so the basic reader was used instead.")
        except AIError as e:
            notes.append(f"{e} The basic reader was used instead.")
    else:
        notes.append("AI is not set up yet, so the basic pattern reader was used. "
                     "Add a free key in Settings → AI for much better results.")

    return finish(basic_parse(text), "basic")
