"""Read text from old Word files (.doc, Word 97-2003) without any external program."""
import io
import re
import struct

import olefile


class OldDocError(Exception):
    pass


def is_ole(data: bytes) -> bool:
    return data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _clean(t: str) -> str:
    # Keep the text a field shows (between 0x14 and 0x15), drop the field code (0x13..0x14).
    out, depth, skip = [], 0, []
    for ch in t:
        if ch == "\x13":
            depth += 1
            skip.append(True)
        elif ch == "\x14" and skip:
            skip[-1] = False
        elif ch == "\x15" and skip:
            skip.pop()
            depth -= 1
        elif not any(skip):
            out.append(ch)
    t = "".join(out)
    t = t.replace("\x07\x07", "\n").replace("\x07", "\t")
    t = t.replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n").replace("\x1e", "-").replace("\x1f", "")
    t = t.replace("\xa0", " ")
    t = re.sub(r"[\x00-\x08\x0e-\x1f\x01\x02\x08]", "", t)
    t = re.sub(r"\t+\n", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def doc_text(data: bytes) -> str:
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as e:
        raise OldDocError("This file is not a valid Word document.") from e
    try:
        if not ole.exists("WordDocument"):
            raise OldDocError("This does not look like a Word document.")
        wd = ole.openstream("WordDocument").read()
        if len(wd) < 0x1A8 or struct.unpack_from("<H", wd, 0)[0] != 0xA5EC:
            raise OldDocError("This Word file is too old (before Word 97). Please save it as .docx or PDF.")
        flags = struct.unpack_from("<H", wd, 0x0A)[0]
        if flags & 0x0100:
            raise OldDocError("This Word file is password protected. Remove the password, then upload again.")
        tname = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(tname):
            tname = "0Table" if tname == "1Table" else "1Table"
        table = ole.openstream(tname).read()
        ccp_text = struct.unpack_from("<i", wd, 0x4C)[0]
        fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x1A2)
        clx = table[fc_clx:fc_clx + lcb_clx]
        i = 0
        while i < len(clx) and clx[i] == 0x01:  # skip Prc entries
            i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
        if i >= len(clx) or clx[i] != 0x02:
            raise OldDocError("Could not find the text in this Word file.")
        lcb = struct.unpack_from("<I", clx, i + 1)[0]
        plc = clx[i + 5:i + 5 + lcb]
        n = (len(plc) - 4) // 12
        cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
        parts = []
        for k in range(n):
            fc = struct.unpack_from("<I", plc, 4 * (n + 1) + 8 * k + 2)[0]
            count = cps[k + 1] - cps[k]
            if cps[k] >= ccp_text:
                break
            count = min(count, ccp_text - cps[k])
            if fc & 0x40000000:
                off = (fc & 0x3FFFFFFF) // 2
                parts.append(wd[off:off + count].decode("cp1252", "replace"))
            else:
                parts.append(wd[fc:fc + 2 * count].decode("utf-16-le", "replace"))
        return _clean("".join(parts))
    finally:
        ole.close()
