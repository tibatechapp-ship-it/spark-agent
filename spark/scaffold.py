"""Last-resort deliverables: a promised path never ends the run empty.

The deliverable heartbeat asks the model to write a first version of every
deliverable early. A weak, rate-limited, or unreachable model may never get
there, and a deliverable that is missing scores zero no matter what else the
run established. When the run wraps up with an instruction-named deliverable
path that holds no file (or an empty one), SPARK writes a minimal file of the
right format at that path.

The file invents nothing. It states that the deliverable was not completed,
lists the files the run did produce, and points to the final message's
evidence footer (verified computations and constraint checks). A non-empty
file is never touched, and formats SPARK cannot build validly are skipped.
"""

import csv
import io
import json
import os
import textwrap
import zipfile

import taskbridge

from . import verify

NOTICE = (
    "SPARK did not complete this deliverable within the task budget. The "
    "harness wrote this file in place of the deliverable so that its path "
    "is not missing. It holds no engineering results; rely on no value in it."
)
TEXT_EXT = (".md", ".txt", ".rst", ".log")
SUPPORTED = TEXT_EXT + (".json", ".csv", ".tsv", ".docx", ".xlsx", ".pdf")
MAX_LISTED = 40
XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def _xml(text):
    """Escapes text for an XML element body or attribute."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _lines(path, produced):
    """The plain-text statement every format carries, one item per line."""
    listed = [str(p) for p in list(produced)[:MAX_LISTED]]
    lines = [
        f"{os.path.basename(str(path).rstrip('/'))}: not completed",
        "",
        NOTICE,
        "",
        "Files the run produced:",
    ]
    lines += [f"- {p}" for p in listed] or ["- (none)"]
    lines += [
        "",
        "The run's final message carries the evidence footer: computations "
        "that were verified independently and the constraint checks recorded.",
    ]
    return lines


def _text(path, produced):
    """Markdown or plain text: the first line is the title."""
    lines = _lines(path, produced)
    return "\n".join(["# " + lines[0]] + lines[1:]) + "\n"


def _json(path, produced):
    """A JSON object that any parser reads; no schema of the task is faked."""
    return json.dumps(
        {"status": "incomplete", "deliverable": str(path), "notice": NOTICE,
         "files_produced": [str(p) for p in list(produced)[:MAX_LISTED]]},
        indent=2, ensure_ascii=False) + "\n"


def _table(path, produced, delimiter):
    """CSV or TSV with one status row and the files the run produced."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(["status", "deliverable", "notice"])
    writer.writerow(["incomplete", str(path), NOTICE])
    for item in list(produced)[:MAX_LISTED]:
        writer.writerow(["file_produced", str(item), ""])
    return buf.getvalue()


def _zip(parts):
    """An in-memory ZIP holding `parts` (name -> text), deterministic order."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts:
            archive.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


def _docx(path, produced):
    """A minimal valid Word document built with the standard library only."""
    lines = _lines(path, produced)
    paragraphs = []
    for index, line in enumerate(lines):
        if not line:
            paragraphs.append("<w:p/>")
            continue
        run = f'<w:r><w:t xml:space="preserve">{_xml(line)}</w:t></w:r>'
        if index == 0:
            run = f"<w:r><w:rPr><w:b/></w:rPr>{run[5:]}"
        paragraphs.append(f"<w:p>{run}</w:p>")
    types = XML_DECL + (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types"><Default Extension="rels" ContentType="application/'
        'vnd.openxmlformats-package.relationships+xml"/><Default '
        'Extension="xml" ContentType="application/xml"/><Override '
        'PartName="/word/document.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>")
    rels = XML_DECL + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships"><Relationship Id="rId1" Type="http://'
        'schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="word/document.xml"/></Relationships>')
    document = XML_DECL + (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
        '2006/main"><w:body>' + "".join(paragraphs) +
        '<w:sectPr/></w:body></w:document>')
    return _zip([("[Content_Types].xml", types), ("_rels/.rels", rels),
                 ("word/document.xml", document)])


def _xlsx(path, produced):
    """A minimal valid workbook with one sheet, standard library only."""
    rows = [("status", "incomplete"), ("deliverable", str(path)),
            ("notice", NOTICE)]
    rows += [("file_produced", str(item)) for item in list(produced)[:MAX_LISTED]]
    sheet_rows = []
    for number, (left, right) in enumerate(rows, 1):
        cells = "".join(
            f'<c r="{col}{number}" t="inlineStr"><is><t xml:space="preserve">'
            f"{_xml(value)}</t></is></c>"
            for col, value in (("A", left), ("B", right)))
        sheet_rows.append(f'<row r="{number}">{cells}</row>')
    types = XML_DECL + (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types"><Default Extension="rels" ContentType="application/'
        'vnd.openxmlformats-package.relationships+xml"/><Default '
        'Extension="xml" ContentType="application/xml"/><Override '
        'PartName="/xl/workbook.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="'
        'application/vnd.openxmlformats-officedocument.spreadsheetml.'
        'worksheet+xml"/></Types>')
    rels = XML_DECL + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships"><Relationship Id="rId1" Type="http://'
        'schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="xl/workbook.xml"/></Relationships>')
    workbook = XML_DECL + (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
        '2006/main" xmlns:r="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships"><sheets><sheet name="Status" '
        'sheetId="1" r:id="rId1"/></sheets></workbook>')
    sheet_rels = XML_DECL + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships"><Relationship Id="rId1" Type="http://'
        'schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
    sheet = XML_DECL + (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
        '2006/main"><sheetData>' + "".join(sheet_rows) +
        "</sheetData></worksheet>")
    return _zip([("[Content_Types].xml", types), ("_rels/.rels", rels),
                 ("xl/workbook.xml", workbook),
                 ("xl/_rels/workbook.xml.rels", sheet_rels),
                 ("xl/worksheets/sheet1.xml", sheet)])


def _pdf_string(text):
    """A PDF literal string: latin-1 only, parentheses and escapes quoted."""
    clean = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in text)
    return "(" + clean.replace("\\", r"\\").replace("(", r"\(").replace(
        ")", r"\)") + ")"


def _pdf(path, produced):
    """A one-page PDF with the statement in Helvetica, built by hand."""
    wrapped = []
    for line in _lines(path, produced):
        wrapped.extend(textwrap.wrap(line, 92) or [""])
    content = ["BT", "/F1 11 Tf", "14 TL", "72 730 Td"]
    content += [("T* " if index else "") + _pdf_string(line) + " Tj"
                for index, line in enumerate(wrapped[:52])]
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += (b"trailer\n<< /Size " + str(len(objects) + 1).encode()
            + b" /Root 1 0 R >>\nstartxref\n" + str(xref).encode()
            + b"\n%%EOF\n")
    return bytes(out)


def build(path, produced=()):
    """Bytes of the file written at `path`, or None when it cannot be built.

  Args:
    path: Deliverable path; its extension selects the format.
    produced: Paths of the files the run wrote, listed in the file.

  Returns:
    File bytes for text, JSON, CSV/TSV, DOCX, XLSX, and PDF paths, else None.
  """
    ext = os.path.splitext(str(path).rstrip("/"))[1].lower()
    if ext in TEXT_EXT:
        return _text(path, produced).encode("utf-8")
    if ext == ".json":
        return _json(path, produced).encode("utf-8")
    if ext == ".csv":
        return _table(path, produced, ",").encode("utf-8")
    if ext == ".tsv":
        return _table(path, produced, "\t").encode("utf-8")
    if ext == ".docx":
        return _docx(path, produced)
    if ext == ".xlsx":
        return _xlsx(path, produced)
    if ext == ".pdf":
        return _pdf(path, produced)
    return None


def note(paths):
    """The sentence the final message adds when deliverables were not completed."""
    if not paths:
        return ""
    return (
        "Deliverables not completed: " + ", ".join(str(p) for p in paths[:20])
        + ". The run ended without these files, so the harness wrote a file "
        "at each path that says so; those files hold no results. The rest of "
        "this message says what the run did establish."
    )


async def _held_elsewhere(session, paths, declared, produced):
    """Missing `paths` whose file the project already holds somewhere else.

    Real tasks name the members of a delivered zip, or a file that lives in
    a subfolder, by bare name. The verifier counts those as present, so
    writing a stand-in and reporting them undelivered would be false.
    """
    if not paths:
        return set()
    workdir = getattr(session, "workdir", "") or ""
    root = verify.instruction_root(getattr(session, "instruction", "") or "", workdir)
    roots = {os.path.normpath(b or ".") for b in (root, workdir)}
    bare = [p for p in paths if os.path.normpath(os.path.dirname(p) or ".") in roots]
    known = await verify._project_files(session, workdir) if bare else []
    archives = [p for p in dict.fromkeys([*declared, *produced, *(
        k for k in known if verify._OUTPUT_DIR_RE.search(verify._rel(k, workdir) or k))])
        if p.lower().endswith(".zip")]
    held = set()
    if archives:
        status = await verify._stat(session, archives)
        present = [p for p in archives if status.get(p, ("",))[0] == "ok"]
        members = await verify._zip_members(session, present)
        held = {p for p in paths if os.path.basename(p) in members}
        if present and not members:
            held.update(bare)  # an unreadable archive may hold them
    names = {os.path.basename(k) for k in known}
    return held | {p for p in bare if os.path.basename(p) in names}


async def fill(session, paths, produced=()):
    """Writes a last-resort file at each of `paths` that is missing or empty.

  Args:
    session: Active ``taskbridge.Session``.
    paths: Deliverable paths (strings), absolute or workdir-relative.
    produced: Paths of the files the run wrote, listed in each file.

  Returns:
    The paths written, in order. Paths that hold a non-empty file, whose
    file sits in a delivered zip or (for a bare name) elsewhere in the
    project, whose
    status the container could not report, or whose format has no builder
    are left alone. A write the container rejects is skipped, not raised.

  Raises:
    taskbridge.Cancelled: If the session is cancelled while listing or
      writing; callers decide whether anything can still be delivered.
  """
    declared = list(dict.fromkeys(str(p) for p in paths))
    produced = [str(p) for p in produced]
    wanted = [p for p in declared
              if os.path.splitext(p.rstrip("/"))[1].lower() in SUPPORTED]
    if not wanted:
        return []
    status = await verify._stat(session, wanted)
    held = await _held_elsewhere(
        session, [p for p in wanted if status.get(p, ("",))[0] == "missing"],
        declared, produced)
    written = []
    for path in wanted:
        state, _size = status.get(path, ("unknown", 0))
        if state not in ("missing", "empty") or path in held:
            continue
        data = build(path, produced)
        if data is None:
            continue
        try:
            await session.write_file(path, data)
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            continue
        written.append(path)
    return written
