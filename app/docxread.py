"""Read a .docx the way a person sees it: real list numbers/letters, equations, marked answers, tables."""
import io
import re

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

_SUP = dict(zip("0123456789+-=()n i", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ ⁱ"))
_SUB = dict(zip("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"))
_SYMS = {"∗": "*", "−": "-", "⋅": "·", "∕": "/", "⁡": "", "⁢": "", "⁣": "", "⁤": ""}


def _loc(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


# ----------------------------------------------------------------------------- equations (OMML)

def _paren(s: str) -> str:
    s = s.strip()
    return s if re.fullmatch(r"[\w.²³¹⁰-₟]+", s) else f"({s})"


def _script(s: str, table: dict, mark: str) -> str:
    s = s.strip()
    if s and all(c in table for c in s):
        return "".join(table[c] for c in s)
    return f"{mark}{_paren(s)}" if len(s) > 1 else f"{mark}{s}"


def _kids(el, name):
    return [c for c in el if _loc(c) == name]


def _kid_text(el, name) -> str:
    k = _kids(el, name)
    return "".join(omml(c) for c in k[0]) if k else ""


def omml(el) -> str:
    """Turn an OMML element into readable text with Unicode maths (x², √, fractions as a/b)."""
    n = _loc(el)
    if n == "t":
        t = el.text or ""
        return "".join(_SYMS.get(c, c) for c in t)
    if n in ("oMath", "oMathPara", "e", "num", "den", "sub", "sup", "deg", "lim", "fName", "r", "oMathParaPr"):
        return "".join(omml(c) for c in el if _loc(c) not in ("rPr", "ctrlPr", "oMathParaPr"))
    if n == "f":
        num, den = _kid_text(el, "num"), _kid_text(el, "den")
        return f"{_paren(num)}/{_paren(den)}"
    if n == "sSup":
        return _paren(_kid_text(el, "e")) if False else _kid_text(el, "e") + _script(_kid_text(el, "sup"), _SUP, "^")
    if n == "sSub":
        return _kid_text(el, "e") + _script(_kid_text(el, "sub"), _SUB, "_")
    if n == "sSubSup":
        return (_kid_text(el, "e") + _script(_kid_text(el, "sub"), _SUB, "_") +
                _script(_kid_text(el, "sup"), _SUP, "^"))
    if n == "sPre":
        return (_script(_kid_text(el, "sub"), _SUB, "_") + _script(_kid_text(el, "sup"), _SUP, "^") +
                _kid_text(el, "e"))
    if n == "rad":
        deg, e = _kid_text(el, "deg").strip(), _kid_text(el, "e")
        body = e if re.fullmatch(r"[\w.]+", e.strip()) else f"({e})"
        if deg in ("", "2"):
            return "√" + body
        if deg == "3":
            return "∛" + body
        return f"{_script(deg, _SUP, '^')}√{body}"
    if n == "d":
        pr = _kids(el, "dPr")
        beg, end, sep = "(", ")", "|"
        if pr:
            for c in pr[0]:
                v = c.get(f"{M}val")
                if _loc(c) == "begChr" and v is not None:
                    beg = v
                elif _loc(c) == "endChr" and v is not None:
                    end = v
                elif _loc(c) == "sepChr" and v is not None:
                    sep = v
        parts = ["".join(omml(c) for c in e) for e in _kids(el, "e")]
        return beg + (sep if sep != "|" else ", ").join(parts) + end
    if n == "nary":
        pr = _kids(el, "naryPr")
        ch = "∫"
        if pr:
            for c in pr[0]:
                if _loc(c) == "chr" and c.get(f"{M}val"):
                    ch = c.get(f"{M}val")
        lo, hi = _kid_text(el, "sub"), _kid_text(el, "sup")
        rng = (f"[{lo}→{hi}]" if lo and hi else (f"[{lo}]" if lo else ""))
        return f"{ch}{rng} {_kid_text(el, 'e')}".strip()
    if n == "func":
        return _kid_text(el, "fName") + " " + _kid_text(el, "e")
    if n in ("limLow", "limUpp"):
        return _kid_text(el, "e") + "_" + _paren(_kid_text(el, "lim")) if n == "limLow" else \
               _kid_text(el, "e") + "^" + _paren(_kid_text(el, "lim"))
    if n == "acc":
        pr = _kids(el, "accPr")
        ch = "̂"
        if pr:
            for c in pr[0]:
                if _loc(c) == "chr" and c.get(f"{M}val"):
                    ch = c.get(f"{M}val")
        return _kid_text(el, "e") + ch
    if n == "bar":
        return _kid_text(el, "e") + "̄"
    if n in ("box", "borderBox", "phant", "groupChr"):
        return _kid_text(el, "e")
    if n == "eqArr":
        return "; ".join("".join(omml(c) for c in e) for e in _kids(el, "e"))
    if n == "m":
        rows = []
        for mr in _kids(el, "mr"):
            rows.append(", ".join("".join(omml(c) for c in e) for e in _kids(mr, "e")))
        return "[" + "; ".join(rows) + "]"
    return "".join(omml(c) for c in el if _loc(c) not in ("rPr", "ctrlPr"))


# ----------------------------------------------------------------------------- list numbering

def _fmt(n: int, fmt: str) -> str:
    if fmt == "decimal":
        return str(n)
    if fmt == "decimalZero":
        return f"{n:02d}"
    if fmt in ("lowerLetter", "upperLetter"):
        s, k = "", n
        while k > 0:
            k, r = divmod(k - 1, 26)
            s = chr(97 + r) + s
        return s.upper() if fmt == "upperLetter" else s
    if fmt in ("lowerRoman", "upperRoman"):
        vals = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"),
                (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]
        s, k = "", n
        for v, r in vals:
            while k >= v:
                s += r
                k -= v
        return s.upper() if fmt == "upperRoman" else s
    return str(n)


class Numbering:
    def __init__(self, doc):
        self.levels: dict[tuple[str, int], dict] = {}   # (numId, ilvl) -> {fmt, text, start}
        self.count: dict[str, list[int]] = {}
        self.style_num: dict[str, tuple[str, int]] = {}
        try:
            root = doc.part.numbering_part.element
        except Exception:
            root = None
        if root is not None:
            abstract = {}
            for a in root.iter(f"{W}abstractNum"):
                aid = a.get(f"{W}abstractNumId")
                lv = {}
                for l in a.iter(f"{W}lvl"):
                    i = int(l.get(f"{W}ilvl", "0"))
                    f = l.find(f"{W}numFmt")
                    t = l.find(f"{W}lvlText")
                    s = l.find(f"{W}start")
                    lv[i] = {"fmt": f.get(f"{W}val") if f is not None else "decimal",
                             "text": t.get(f"{W}val") if t is not None else "%1.",
                             "start": int(s.get(f"{W}val")) if s is not None else 1}
                abstract[aid] = lv
            for nm in root.iter(f"{W}num"):
                nid = nm.get(f"{W}numId")
                ref = nm.find(f"{W}abstractNumId")
                if ref is None:
                    continue
                for i, v in abstract.get(ref.get(f"{W}val"), {}).items():
                    self.levels[(nid, i)] = dict(v)
                for ov in nm.iter(f"{W}lvlOverride"):
                    i = int(ov.get(f"{W}ilvl", "0"))
                    so = ov.find(f"{W}startOverride")
                    if so is not None and (nid, i) in self.levels:
                        self.levels[(nid, i)]["start"] = int(so.get(f"{W}val"))
        try:  # numbering attached to paragraph styles (e.g. "List Number")
            for st in doc.styles.element.iter(f"{W}style"):
                pp = st.find(f"{W}pPr")
                npr = pp.find(f"{W}numPr") if pp is not None else None
                if npr is not None:
                    nid = npr.find(f"{W}numId")
                    il = npr.find(f"{W}ilvl")
                    if nid is not None:
                        self.style_num[st.get(f"{W}styleId")] = (nid.get(f"{W}val"), int(il.get(f"{W}val")) if il is not None else 0)
        except Exception:
            pass

    def label(self, p) -> str | None:
        ppr = p.find(f"{W}pPr")
        nid, il = None, 0
        if ppr is not None:
            npr = ppr.find(f"{W}numPr")
            if npr is not None:
                a, b = npr.find(f"{W}numId"), npr.find(f"{W}ilvl")
                nid = a.get(f"{W}val") if a is not None else None
                il = int(b.get(f"{W}val")) if b is not None else 0
            st = ppr.find(f"{W}pStyle")
            if nid is None and st is not None and st.get(f"{W}val") in self.style_num:
                nid, il = self.style_num[st.get(f"{W}val")]
        if nid is None or nid == "0":
            return None
        lv = self.levels.get((nid, il))
        if lv is None:
            return "•"
        if lv["fmt"] == "bullet":
            return "•"
        cnt = self.count.setdefault(nid, [0] * 9)
        cnt[il] = cnt[il] + 1 if cnt[il] else lv["start"]
        for k in range(il + 1, 9):
            cnt[k] = 0
        def sub(m):
            j = int(m.group(1)) - 1
            f = self.levels.get((nid, j), lv)
            return _fmt(cnt[j] or f["start"], f["fmt"])
        out = re.sub(r"%(\d)", sub, lv["text"])
        return out.strip() or "•"


# ----------------------------------------------------------------------------- paragraphs, tables

def _run_marked(r) -> bool:
    pr = r.find(f"{W}rPr")
    if pr is None:
        return False
    for tag in ("b", "u", "highlight"):
        e = pr.find(f"{W}{tag}")
        if e is not None and e.get(f"{W}val") not in ("0", "false", "none"):
            return True
    sh = pr.find(f"{W}shd")
    return sh is not None and sh.get(f"{W}fill") not in (None, "auto", "FFFFFF")


def para_text(p) -> tuple[str, bool]:
    """Text of a paragraph in reading order (including equations) and whether it is bold/underlined/highlighted."""
    parts, marked, plain = [], 0, 0

    def walk(el):
        nonlocal marked, plain
        for c in el:
            n = _loc(c)
            if n == "r":
                txt = ""
                for x in c:
                    xn = _loc(x)
                    if xn in ("t", "delText"):
                        txt += x.text or ""
                    elif xn == "tab":
                        txt += "\t"
                    elif xn in ("br", "cr"):
                        txt += "\n"
                    elif xn == "noBreakHyphen":
                        txt += "-"
                    elif xn == "sym":
                        ch = x.get(f"{W}char")
                        try:
                            txt += chr(int(ch, 16) - 0xF000) if ch and int(ch, 16) > 0xF000 else ""
                        except ValueError:
                            pass
                    elif xn == "drawing" or xn == "pict":
                        for tb in x.iter(f"{W}txbxContent"):
                            txt += " " + " ".join(para_text(pp)[0] for pp in tb.iter(f"{W}p"))
                parts.append(txt)
                if txt.strip():
                    if _run_marked(c):
                        marked += 1
                    else:
                        plain += 1
            elif n in ("oMath", "oMathPara"):
                parts.append(omml(c))
                plain += 1
            elif n in ("hyperlink", "smartTag", "sdt", "sdtContent", "ins", "fldSimple", "customXml"):
                walk(c)
    walk(p)
    text = "".join(parts)
    text = re.sub(r"[ \t ]+", " ", text).replace(" \n", "\n").strip()
    return text, bool(marked and not plain)


def docx_text(data: bytes) -> str:
    import docx

    d = docx.Document(io.BytesIO(data))
    num = Numbering(d)
    lines: list[tuple[str, bool, bool]] = []  # (text, marked, is_option_like)

    def add_par(p, prefix=""):
        t, marked = para_text(p)
        if not t:
            lines.append(("", False, False))
            return
        lab = num.label(p)
        if lab:
            t = f"{lab} {t}"
        opt = bool(re.match(r"^(?:[\(\[]?[A-Ha-h][\)\]\.]|\(?[ivx]+[\)\.]|•)\s", t))
        lines.append((prefix + t, marked, opt))

    def add_table(tbl):
        for tr in tbl.iterchildren(f"{W}tr"):
            cells = []
            for tc in tr.iterchildren(f"{W}tc"):
                bits = []
                for ch in tc.iterchildren():
                    if _loc(ch) == "p":
                        t, _ = para_text(ch)
                        lab = num.label(ch)
                        if t:
                            bits.append((lab + " " if lab else "") + t)
                    elif _loc(ch) == "tbl":
                        for sub in ch.iterchildren(f"{W}tr"):
                            bits.append(" | ".join(" ".join(para_text(p)[0] for p in tc2.iterchildren(f"{W}p")) for tc2 in sub.iterchildren(f"{W}tc")))
                cells.append(" / ".join(b for b in bits if b))
            lines.append((" | ".join(cells), False, False))

    for child in d.element.body.iterchildren():
        n = _loc(child)
        if n == "p":
            add_par(child)
        elif n == "tbl":
            add_table(child)
        elif n == "sdt":
            for p in child.iter(f"{W}p"):
                add_par(p)

    # Mark the option a teacher bolded/underlined/highlighted (likely the right answer), only inside groups
    # where it differs from its neighbours.
    i = 0
    while i < len(lines):
        if lines[i][2]:
            j = i
            while j < len(lines) and lines[j][2]:
                j += 1
            grp = lines[i:j]
            flagged = [k for k, g in enumerate(grp) if g[1]]
            if 0 < len(flagged) < len(grp):
                for k in flagged:
                    t, m, o = lines[i + k]
                    lines[i + k] = (t + "  [MARKED BY TEACHER]", m, o)
            i = j
        else:
            i += 1
    return "\n".join(t for t, _, _ in lines)
