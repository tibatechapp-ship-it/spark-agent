"""Full text of PDF and Office documents, including easily missed parts.

Extraction runs inside the task container with the standard library and
whatever PDF reader is installed. Comments, tracked changes, hidden
sheets, headers, and speaker notes are reported explicitly.
"""

import json
import shlex

_SCRIPT = r'''
import datetime, json, os, re, shutil, subprocess, sys, zipfile
import xml.etree.ElementTree as ET
cfg = json.loads(sys.argv[1])
path, out = cfg["path"], []
ext = os.path.splitext(path)[1].lower()

def tag(e):
    return e.tag.rsplit("}", 1)[-1]

spent = [0]

def xml(z, name):
    size = z.getinfo(name).file_size
    if size > 60_000_000:
        raise ValueError(name + " is too large")
    spent[0] += size
    if spent[0] > 256_000_000:
        raise ValueError("the archive's XML parts are too large in total")
    data = z.read(name)
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", data, re.I):
        raise ValueError("refusing XML with a DTD")
    return ET.fromstring(data)

def para(p):
    buf = []
    def walk(e, mode=""):
        t = tag(e)
        if t in ("ins", "del"):
            inner = []
            for c in e.iter():
                if tag(c) in ("t", "delText") and c.text:
                    inner.append(c.text)
            if inner:
                buf.append("[" + ("inserted" if t == "ins" else "deleted") + ": " + "".join(inner) + "]")
            return
        if t == "t" and e.text:
            buf.append(e.text)
        elif t == "tab":
            buf.append("\t")
        elif t in ("br", "cr"):
            buf.append("\n")
        for c in e:
            walk(c)
    walk(p)
    return "".join(buf).strip()

def paras(root):
    return [s for s in (para(e) for e in root.iter() if tag(e) == "p") if s]

def body(e):
    for c in e:
        t = tag(c)
        if t == "p":
            s = para(c)
            if s:
                out.append(s)
        elif t == "tbl":
            for row in c:
                if tag(row) == "tr":
                    out.append(" | ".join(" ".join(paras(cell)) for cell in row if tag(cell) == "tc"))
        else:
            body(c)

def num(n):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)]

def comments(z, names, pattern):
    for n in names:
        if re.search(pattern, n):
            for c in xml(z, n).iter():
                if tag(c) == "comment":
                    s = " ".join(e.text for e in c.iter() if tag(e) == "t" and e.text)
                    if s:
                        out.append("[comment " + (c.get("ref") or c.get("author") or "") + "] " + s)

BUILTIN = {9: "0%", 10: "0.00%", 14: "m/d/yyyy", 15: "d-mmm-yy", 16: "d-mmm",
           17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm",
           21: "h:mm:ss", 22: "m/d/yyyy h:mm", 45: "mm:ss", 46: "[h]:mm:ss",
           47: "mm:ss.0"}

def kind_of(code):
    first = code.split(";")[0]
    if re.search(r"\[(h+|m+|s+)\]", first, re.I):
        return "span"
    bare = re.sub(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]', "", first).lower()
    bare = bare.replace("general", "")
    if "%" in bare:
        return "pct"
    clock = bool(re.search(r"[hs]|am/pm|a/p", bare))
    day = bool(re.search(r"[yd]", bare)) or ("m" in bare and not clock)
    if day or clock:
        return ("date" if day else "") + ("time" if clock else "")
    return ""

def styles(z, names):
    if "xl/styles.xml" not in names:
        return []
    try:
        root = xml(z, "xl/styles.xml")
        codes, out = dict(BUILTIN), []
        for e in root.iter():
            if tag(e) == "numFmt":
                codes[int(e.get("numFmtId", "0"))] = e.get("formatCode", "")
        for group in root:
            if tag(group) == "cellXfs":
                out = [kind_of(codes.get(int(x.get("numFmtId", "0")), "")) for x in group]
        return out
    except Exception:
        return []

def shown(val, kind, is1904):
    try:
        v = float(val)
    except ValueError:
        return ""
    if kind == "pct":
        return f"{v * 100:.10g}%"
    if not 0 <= v < 2_958_466:
        return ""
    secs = round(v * 86400)
    if kind == "span":
        return f"{secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}"
    if kind == "time":
        secs %= 86400
        return f"{secs // 3600:02d}:{secs // 60 % 60:02d}:{secs % 60:02d}"
    if is1904:
        base = datetime.datetime(1904, 1, 1)
    elif v < 1 or 60 <= v < 61:
        return ""
    else:
        base = datetime.datetime(1899, 12, 31 if v < 60 else 30)
    when = base + datetime.timedelta(seconds=secs)
    return when.isoformat(sep=" ") if kind == "datetime" else when.date().isoformat()

try:
    if ext == ".pdf":
        first, last = cfg["first"], cfg["last"]
        if shutil.which("pdftotext"):
            cmd = ["pdftotext", "-layout", "-f", str(first)]
            if last:
                cmd += ["-l", str(last)]
            text = subprocess.run(cmd + [os.path.abspath(path), "-"], capture_output=True,
                                  timeout=90, check=True).stdout.decode("utf-8", "replace")
            pages = text.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
        else:
            from pypdf import PdfReader
            doc = PdfReader(path)
            pages = [p.extract_text() or "" for p in doc.pages[first - 1:last or None]]
        for i, p in enumerate(pages):
            out.append(f"## page {first + i}\n" + (p.strip() or "(no text layer; use inspect_visual)"))
    else:
        z = zipfile.ZipFile(path)
        if len(z.infolist()) > 20_000:
            raise ValueError("the archive has too many members")
        names = sorted(z.namelist(), key=num)
        if ext in (".docx", ".docm"):
            for n in names:
                if re.match(r"word/(header|footer)\d*\.xml$", n):
                    s = " ".join(paras(xml(z, n)))
                    if s:
                        out.append(f"[{n[5:-4]}] {s}")
            body(xml(z, "word/document.xml"))
            for n in ("word/footnotes.xml", "word/endnotes.xml"):
                if n in names:
                    out += ["[note] " + s for s in paras(xml(z, n))]
            comments(z, names, r"word/comments\.xml$")
        elif ext in (".pptx", ".pptm"):
            for n in names:
                if re.match(r"ppt/slides/slide\d+\.xml$", n):
                    out.append("## " + os.path.basename(n)[:-4])
                    out += paras(xml(z, n))
            for n in names:
                if re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", n):
                    out += ["[" + os.path.basename(n)[:-4] + "] " + s for s in paras(xml(z, n))]
        elif ext in (".xlsx", ".xlsm"):
            shared = []
            if "xl/sharedStrings.xml" in names:
                shared = ["".join(e.text or "" for e in si.iter() if tag(e) == "t")
                          for si in xml(z, "xl/sharedStrings.xml")]
            rels = {r.get("Id"): r.get("Target", "") for r in xml(z, "xl/_rels/workbook.xml.rels")}
            book, fmts = xml(z, "xl/workbook.xml"), styles(z, names)
            is1904 = any(tag(e) == "workbookPr" and e.get("date1904") in ("1", "true")
                         for e in book)
            for sh in book.iter():
                if tag(sh) != "sheet":
                    continue
                rid = next((v for k, v in sh.attrib.items() if k.endswith("}id")), "")
                target = rels.get(rid, "")
                target = target.lstrip("/") if target.startswith("/") else os.path.normpath("xl/" + target)
                hidden = " (hidden)" if sh.get("state", "visible") != "visible" else ""
                out.append(f"## sheet: {sh.get('name')}{hidden}")
                if target not in names:
                    continue
                for row in xml(z, target).iter():
                    if tag(row) != "row":
                        continue
                    cells = []
                    for c in row:
                        kind, val, f = c.get("t"), "", ""
                        for e in c:
                            if tag(e) == "v":
                                val = e.text or ""
                            elif tag(e) == "f":
                                f = e.text or ""
                            elif tag(e) == "is":
                                val = "".join(x.text or "" for x in e.iter() if tag(x) == "t")
                        if kind == "s" and val.isdigit() and int(val) < len(shared):
                            val = shared[int(val)]
                        elif kind in (None, "n") and val and fmts:
                            s = c.get("s", "0")
                            fk = fmts[int(s)] if s.isdigit() and int(s) < len(fmts) else ""
                            note = shown(val, fk, is1904) if fk else ""
                            if note:
                                val = f"{val} ({note})"
                        if f:
                            val = f"{val} [={f}]".strip()
                        if val:
                            cells.append(f"{c.get('r', '?')}={val}")
                    if cells:
                        out.append("\t".join(cells))
            comments(z, names, r"xl/(comments/)?comment\d*s?\d*\.xml$")
    full = "\n".join(out)
    data = full[:8_000_000].encode("utf-8", "replace")
    if len(full) > 8_000_000 or len(data) > 9_900_000:
        kept = data[:9_900_000].decode("utf-8", "ignore")
        mark = f"[truncated: only the first {len(kept)} of {len(full)} characters were extracted]\n"
        data = (mark + kept + "\n" + mark).encode("utf-8")
    with open(cfg["dest"], "wb") as fh:
        fh.write(data)
    print(json.dumps({"ok": True}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
'''

FORMATS = (".pdf", ".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm")


def _page(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


async def extract(session, path, first_page=1, last_page=0):
    """Returns the document's text; raises ValueError when extraction fails."""
    path = str(path or "")
    if not path.lower().endswith(FORMATS):
        raise ValueError("read_document handles " + ", ".join(FORMATS)
                         + "; use read_file or bash for this file")
    made = await session.exec("mktemp /tmp/spark_doc_XXXXXX")
    dest = str(made.get("output", "")).strip()
    if made.get("exit_code") != 0 or not dest.startswith("/tmp/spark_doc_"):  # nosec B108
        raise ValueError("could not create a scratch file")
    cfg = json.dumps({"path": path, "dest": dest,
                      "first": _page(first_page, 1) or 1,
                      "last": _page(last_page, 0)})
    try:
        res = await session.exec(
            f"python3 - {shlex.quote(cfg)} <<'SPARK_DOC'\n{_SCRIPT}\nSPARK_DOC")
        lines = str(res.get("output", "")).strip().splitlines()
        try:
            meta = json.loads(lines[-1])
        except (IndexError, ValueError) as exc:
            raise ValueError("extraction gave no result") from exc
        if not meta.get("ok"):
            raise ValueError(meta.get("error") or "extraction failed")
        return (await session.read_file(dest)).decode("utf-8", "replace")
    finally:
        try:
            await session.exec(f"rm -f {shlex.quote(dest)}")
        except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
            pass
