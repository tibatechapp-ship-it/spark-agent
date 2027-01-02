"""Programmatic deliverable checks, independent of the model.

The pipeline's verifier *role* (a model conversation) reads the deliverables
critically; this module is the non-model safety net around it: the exact
paths and formats a plan promised actually exist on disk, files are
non-empty and size-sane, and text deliverables parse. Checks run over the
competition protocol (``session.exec`` / ``session.read_file``) and never
modify the task container.

Following the "trust evidence, not success" rule: an empty problem list is
only ever the result of positive checks (each promised file was listed,
read back, and matched its format's magic bytes or parsed as text). A path
the container listing could not classify is reported as ``unchecked:``,
never silently passed, and any listing failure becomes a problem string.
Paths mentioned only in input context ("read from X", "given X", "e.g. X")
are not promised as deliverables, so files the project provides cannot
consume the bounded fix rounds as false gaps.

Every failure path returns problem strings; nothing here raises, except
letting a task cancellation propagate. Format checks read each
deliverable's first bytes through ``read_file``: zip-based Office files
must start with a ``PK`` zip header (and open as a zip archive), PDFs with
``%PDF``, and plain-text deliverables must decode as UTF-8 (CSV and JSON
additionally parse with the stdlib; YAML is never parsed, so no yaml
dependency is ever required). Files past the protocol's 10 MB read cap are
checked for presence and size only.
"""

import csv
import io
import json
import os
import re
import time
import zipfile
import xml.etree.ElementTree as ET

import taskbridge

from . import gates

# Formats graders extract directly, per the protocol's final-message notes.
PLAIN_FORMATS = (
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml"
)
OFFICE_FORMATS = (".docx", ".xlsx", ".pptx")

# Format families this module knows how to validate.
ZIP_FORMATS = OFFICE_FORMATS + (".odt", ".ods", ".odp", ".zip")  # zip containers
PDF_FORMATS = (".pdf",)
TEXT_FORMATS = PLAIN_FORMATS + (".ifc", ".dxf", ".eml")  # UTF-8 text
ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")  # local-file / empty-archive header
PDF_MAGIC = b"%PDF"
# A deliverable at or over this size is almost certainly a mistake (the
# protocol's own write path tops out at 10 MB per call, and graders only
# list larger files by name and size).
MAX_DELIVERABLE_BYTES = 95 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
MAX_ZIP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_ZIP_RATIO = 100
# An Office deliverable must be a real OOXML package, not merely a zip
# renamed: graders open these parts directly, and a text file zipped and
# saved as .docx still reads back as bytes that only look plausible. The
# docx scanner below already requires word/document.xml; these parts are
# the ones it never opens. SPARK_FORMAT_GATE=0 keeps the earlier,
# structure-agnostic checks for before/after comparisons.
OFFICE_REQUIRED_PARTS = {
    ".docx": ("[Content_Types].xml",),
    ".xlsx": ("[Content_Types].xml", "xl/workbook.xml"),
}

_PATH_RE = re.compile(
    r"[\w./-]+\.(?:md|txt|csv|json|jsonl|ya?ml|py|xlsx?|xlsm|xlsb|docx?"
    r"|docm|pptx?|pptm|pdf|ifc|dxf|dwg|xml|html|eml|zip)(?!\w)",
    re.IGNORECASE,
)


# Input-context markers: a path mentioned right after one of these (with
# no deliverable verb between the marker and the path) is a file the
# project *provides*, not one the task asks for. Promising it as a
# deliverable would send the worker a false "missing:" gap and burn one
# of the bounded fix rounds on a file that was never required.
_QUOTED_PATH_RE = re.compile(
    r'["`]([\w ./-]+\.(?:md|txt|csv|json|jsonl|ya?ml|py|xlsx?|xlsm|xlsb|docx?'
    r'|docm|pptx?|pptm|pdf|ifc|dxf|dwg|xml|html|eml|zip))(?!\w)["`]',
    re.IGNORECASE,
)
_INPUT_MARKER = re.compile(
    r"\b(?:read(?:s| from| the)?|given|provided|attached|input|source"
    r"|reference|such as|for example)\b|e\.g\."
    r"|(?:اقرا|اقرأ|المعطى|معطى|مرفق|المرفق|مصدر|المصدر|مرجع|المرجع|مثال)",
    re.I,
)
# Deliverable verbs cancel an input marker in the same window: in
# "read the data and write report.md" the path is promised, not provided.
_DELIVERABLE_VERB = re.compile(
    r"\b(?:write|writes|create|save|deliver|deliverable|produce|generate|fill|edit"
    r"|output|submit|export|revise|update|dump)\b"
    r"|(?:اكتب|أنشئ|انشئ|احفظ|سلّم|سلم|أنتج|انتج|ولّد|ولد|أصدر|اصدر"
    r"|صدّر|صدر|حدّث|حدث|عدّل|عدل)",
    re.I,
)


_COMMAND_RE = re.compile(
    r"^(?:python[\d.]*|bash|sh|node|cat|ls|cd|unzip|zip|run|make|\./\S+)\s", re.I
)
_OOXML_PART = re.compile(r"(?:^|/)(?:word|xl|ppt|docProps|_rels)/[\w/.-]+\.xml$", re.I)
_OPTIONAL_RE = re.compile(
    r"\(optional[^)]*\)|\byou may (?:write|add|include|provide)\b"
    r"|\boptional(?:ly)?\s+(?:side\s+)?(?:file|output|deliverable)\b", re.I
)
_ROOT_RE = re.compile(r"you are working in\s+[`\"']?(/[\w./-]+)", re.I)
_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+)$", re.M)
_OUTPUT_HEADING = re.compile(
    r"^(?:expected\s+|required\s+|final\s+)?(?:outputs?|deliverables?|submissions?"
    r"|what to (?:deliver|submit|produce))\b", re.I
)


def _is_command(span):
    """Whether a quoted span is a shell command line, not a spaced file name."""
    return bool(_COMMAND_RE.match(span)) or len(_PATH_RE.findall(span)) > 1


def _drop_optional(text):
    """Removes list items and paragraphs that describe optional files."""
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:\d+[.)]|[-*])\s)", text)
    kept = []
    for block in blocks:
        match = _OPTIONAL_RE.search(block[:160])
        # Text before the marker in the same block stays required.
        kept.append(block[:match.start()] if match else block)
    return "\n\n".join(kept)


def instruction_root(instruction, workdir=""):
    """The directory relative paths in an instruction are based on."""
    match = _ROOT_RE.search(instruction or "")
    if not match:
        return workdir
    root = match.group(1).rstrip("/.")
    base = (workdir or "").rstrip("/")
    return root if not base or root == base or root.startswith(base + "/") else workdir


def instruction_paths(instruction, workdir=""):
    """Deliverable paths a task instruction asks for.

    Unlike :func:`extract_paths`, this reads the instruction's structure:
    relative paths resolve against the declared project root, optional
    files and Office-internal XML parts are ignored, and an explicit
    output section wins over files merely mentioned elsewhere.
    """
    text = instruction if isinstance(instruction, str) else ""
    root = instruction_root(text, workdir)
    text = _drop_optional(text)

    def clean(chunk):
        return [p for p in extract_paths(chunk, root) if not _OOXML_PART.search(p)]

    heads = list(_HEADING_RE.finditer(text))
    scoped = []
    for i, head in enumerate(heads):
        if not _OUTPUT_HEADING.match(head.group(2).strip("* ")):
            continue
        end = len(text)
        for nxt in heads[i + 1:]:
            if len(nxt.group(1)) <= len(head.group(1)):
                end = nxt.start()
                break
        scoped += [p for p in clean(text[head.end():end]) if p not in scoped]
    if scoped:
        # Keep an absolute target stated before the first heading.
        lead = [p for p in clean(text[:heads[0].start()]) if p not in scoped]
        return lead + scoped
    return clean(text)


async def _zip_members(session, paths):
    """Base names of the files packed inside delivered zip archives."""
    members = set()
    for path in paths:
        if not path.lower().endswith(".zip"):
            continue
        try:
            data = await session.read_file(path)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members.update(os.path.basename(n) for n in archive.namelist())
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            continue
    return members


def extract_paths(plan_text, workdir=""):
    """Pulls candidate deliverable paths out of a plan or instruction text.

    Absolute paths are kept absolute; relative paths are resolved against
    `workdir` when non-empty. URL-like matches (``//host/...``) are
    skipped, and a path whose *every* mention sits in input context —
    right after a marker such as "read from", "given", "provided",
    "attached", "e.g." — with no deliverable verb between the marker and
    the path is treated as a file the project provides, not a promised
    deliverable. A path mentioned cleanly anywhere is always kept.

    Args:
        plan_text: The planner's output or the task instruction.
        workdir: Prepended to relative paths when non-empty.

    Returns:
        A de-duplicated list of paths (by resolved path) that look like
        deliverables (they carry a known document extension), in order of
        first appearance.
    """
    mentions = []  # (resolved path, dropped as input-context) in order
    text = plan_text if isinstance(plan_text, str) else ""
    quoted_spans = []
    raw_matches = []
    for qm in _QUOTED_PATH_RE.finditer(text):
        if " " in qm.group(1) and not _is_command(qm.group(1)):
            quoted_spans.append((qm.start(), qm.end()))
            raw_matches.append((qm.start(), qm.end(), qm.group(1)))
    for match in _PATH_RE.finditer(text):
        if any(qs <= match.start() and match.end() <= qe for qs, qe in quoted_spans):
            continue
        raw_matches.append((match.start(), match.end(), match.group(0)))
    raw_matches.sort(key=lambda item: item[0])
    for m_start, _m_end, raw_found in raw_matches:
        found = raw_found.rstrip(".")
        if not found or "//" in found:  # empty or a URL host, not a path
            continue
        if found.startswith("/"):
            path = "/" + found.lstrip("/")
        else:
            path = found.lstrip("./")
            if not path:
                continue
        if path.startswith("/"):
            full = path
        elif workdir:
            base = workdir.rstrip("/")
            full = f"{base}/{path}" if base else f"/{path}"
        else:
            full = path
        before_raw = text[max(0, m_start - 60):m_start]
        # Mask matched filenames so "input" inside "input.csv" never flags
        # the following deliverable as an input-context mention.
        before = _PATH_RE.sub(" ", before_raw)
        markers = list(_INPUT_MARKER.finditer(before))
        verbs = list(_DELIVERABLE_VERB.finditer(before))
        dropped = bool(markers) and (
            not verbs or markers[-1].start() >= verbs[-1].end()
        )
        mentions.append((full, dropped))
    # A path is only excluded when every single mention is input-context.
    all_dropped = {p for p, d in mentions if d} - {
        p for p, d in mentions if not d
    }
    seen, out = set(), []
    for full, _ in mentions:
        if full not in all_dropped and full not in seen:
            seen.add(full)
            out.append(full)
    return out


def _shq(path):
    """Single-quotes `path` for bash, escaping embedded quotes.

  Args:
    path: The path to quote.

  Returns:
    A shell-safe single-quoted string.
  """
    return "'" + str(path).replace("'", "'\\''") + "'"


async def _stat(session, paths):
    """Lists every deliverable's status with one bash pass in the container.

  Args:
    session: Active ``taskbridge.Session``.
    paths: Deliverable paths (strings), absolute or workdir-relative.

  Returns:
    A dict mapping each path to a ``(state, size)`` pair where state is
    ``"ok"`` (a non-empty regular file of `size` bytes), ``"missing"``,
    ``"empty"``, or ``"unknown"`` (the listing gave no usable evidence).

  Raises:
    taskbridge.Cancelled: If the session is cancelled mid-listing.
    Exception: Whatever ``session.exec`` raises for a failed listing.
  """
    status = {p: ("unknown", 0) for p in paths}
    if not paths:
        return status
    quoted = " ".join(_shq(p) for p in paths)
    result = await session.exec(
        f"for f in {quoted}; do if [ -f \"$f\" ]; then"
        " if [ -s \"$f\" ]; then printf 'size\\t%s\\t%s\\n' \"$(wc -c < \"$f\")\" \"$f\";"
        " else echo \"empty: $f\"; fi;"
        " else echo \"missing: $f\"; fi; done"
    )
    for line in result.get("output", "").splitlines():
        line = line.strip()
        if line.startswith("size\t"):
            tparts = line.split("\t", 2)
            if len(tparts) == 3 and tparts[1].isdigit():
                status[tparts[2]] = ("ok", int(tparts[1]))
            continue
        parts = line.split(" ")
        if len(parts) == 3 and parts[0] == "size" and parts[2].isdigit():
            status[parts[1]] = ("ok", int(parts[2]))
        elif line.startswith("empty: "):
            status[line[len("empty: "):]] = ("empty", 0)
        elif line.startswith("missing: "):
            status[line[len("missing: "):]] = ("missing", 0)
    return status


def _problems(status, paths):
    """Turns a container listing into problem strings.

  Args:
    status: Per-path ``(state, size)`` pairs from :func:`_stat`.
    paths: The deliverable paths, in promise order.

  Returns:
    A list of problem strings; a path with no usable evidence from the
    listing is reported as ``unchecked:`` rather than passed silently.
  """
    out = []
    for path in paths:
        state, size = status.get(path, ("unknown", 0))
        if state == "missing":
            out.append(f"missing: {path}")
        elif state == "empty":
            out.append(f"empty: {path}")
        elif state == "ok" and size >= MAX_DELIVERABLE_BYTES:
            out.append(f"oversize: {path} ({size} bytes)")
        elif state == "unknown":
            out.append(f"unchecked: {path} (no evidence from the file listing)")
    return out


async def preflight(session, required_paths):
    """Checks that every required deliverable path exists and is non-empty.

  Also applies a size sanity bound (:data:`MAX_DELIVERABLE_BYTES`). Never
  raises: a failed listing comes back as a single problem string.

  Args:
    session: Active ``taskbridge.Session``.
    required_paths: Absolute or workdir-relative paths (strings).

  Returns:
    A list of problem strings (``missing: ...``, ``empty: ...``,
    ``oversize: ...``, ``unchecked: ...``); empty when every path was
    positively confirmed present and non-empty.
  """
    if not required_paths:
        return []
    paths = list(dict.fromkeys(required_paths))
    try:
        status = await _stat(session, paths)
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"preflight error: {type(exc).__name__}: {exc}"]
    return _problems(status, paths)



_XLSX_ERR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
_PLACEHOLDER_RX = re.compile(
    r"\b(?:TODO|FIXME|PLACEHOLDER|TBD)\b|\[INSERT[^\]]{0,40}\]",
    re.I,
)
_IFC_ENTITY_RX = re.compile(
    r"\bIFC(?:WALL|SLAB|BEAM|COLUMN|SPACE|DOOR|WINDOW|PIPE|DUCT|CABLECARRIER|VALVE|PUMP|FIXTURE|FOOTING|ROOF|BUILDINGSTOREY|PRODUCT)[A-Z]*\s*\(",
    re.I,
)
# An OOXML part that declares a DOCTYPE or a custom ENTITY is refused
# before parsing: xml.etree expands custom entities without a cap, so a
# crafted deliverable could declare self-expanding entities (a "billion
# laughs" bomb) and stall the verifier inside its time budget. Real
# OOXML parts never declare either.
_XML_ENTITY_RX = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.I)


def _xml_root(data):
    """Parses one untrusted OOXML part after rejecting entity declarations.

  Args:
    data: Raw bytes of the XML part.

  Returns:
    The parsed root element.

  Raises:
    ValueError: When the part declares a DOCTYPE or ENTITY.
    xml.etree.ElementTree.ParseError: When the XML is malformed.
  """
    if _XML_ENTITY_RX.search(data):
        raise ValueError("XML declares a DOCTYPE or ENTITY; refusing to parse")
    # Entities (and their expansion bombs) were rejected above, so the
    # standard-library parser is safe for these OOXML parts.
    return ET.fromstring(data)  # nosec B314


def scan_xlsx_errors(raw_bytes, label="workbook.xlsx", max_entries=120):
    """Scans an XLSX ZIP buffer for Excel formula error values (stdlib only)."""
    problems = []
    hits = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            sheets = [
                n for n in zf.namelist()
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            ][:max_entries]
            for sname in sheets:
                info = zf.getinfo(sname)
                if info.file_size > 10 * 1024 * 1024:
                    continue
                xml_data = zf.read(sname)
                root = _xml_root(xml_data)
                for cell in root.iter():
                    if not cell.tag.endswith("}c") and cell.tag != "c":
                        continue
                    ref = cell.attrib.get("r", "?")
                    ctype = cell.attrib.get("t", "")
                    val = ""
                    for child in cell:
                        if child.tag.endswith("}v") or child.tag == "v":
                            val = (child.text or "").strip()
                            break
                    if ctype == "e" or val in _XLSX_ERR_TOKENS:
                        hits.append(f"{os.path.basename(sname)}!{ref}={val or '#ERR'}")
                        if len(hits) >= 8:
                            break
                if len(hits) >= 8:
                    break
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"format: {label} XLSX XML check failed ({type(exc).__name__})"]
    if hits:
        problems.append(
            f"xlsx_errors: {label} contains formula error cells: " + ", ".join(hits)
        )
    return problems


def _nested_scan_size(raw_bytes, name):
    """Bytes the Office scanners would parse inside one nested archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if name.endswith(".docx"):
                parts = ["word/document.xml"]
            else:
                parts = [n for n in zf.namelist()
                         if n.startswith("xl/worksheets/sheet")
                         and n.endswith(".xml")][:120]
            sizes = [zf.getinfo(n).file_size for n in parts]
    except Exception:  # pylint: disable=broad-exception-caught
        return 0  # the scanner reports the malformed archive
    return sum(s for s in sizes if s <= 10 * 1024 * 1024)


def scan_placeholders(text, path):
    """Flags unfinished draft markers (TODO/TBD/FIXME/[INSERT ...]) in deliverables."""
    if not text:
        return []
    found = []
    for m in _PLACEHOLDER_RX.finditer(text[:200000]):
        tok = m.group(0)
        if tok not in found:
            found.append(tok)
        if len(found) >= 5:
            break
    if found:
        return [f"placeholder: {path} contains draft markers: {', '.join(found)}"]
    return []


# A unit written next to a number: "25 kPa", "1.2 m", "480 V", "95 %".
_NUMBER_RUN_RX = re.compile(r"[\d.,:]+")
_UNIT_TOKEN_RX = re.compile(
    r"\s*(?:kN|kips?|lbf?|kPa|MPa|GPa|Pa|ksi|psi|psf|ksf|kW|MW"
    r"|kVA|kV|V\b|kA|A\b|kWh|BTU|kg|km|mm|cm|ft|in\b|deg|%|°C|°F"
    r"|(?-i:m[23²³]?|N|W|L|Hz|bar|gpm|cfm|rpm|gal|tons?|tonnes?|acres?|ha"
    r"|meters?|metres?|feet|foot|inches|hours?|minutes?|seconds?|days?"
    r"|years?|hrs?|min|sec)\b|\$)",
    re.I,
)
_NAMED_UNITS = (r"kN(?:[·*/-]?m2?)?|MN|kips?|lbf?|kPa|MPa|GPa|Pa|ksi|psi|psf|ksf"
                r"|kWh|MWh|kW|MW|kVA|kVAr|kV|kA|BTU|kg|km|mm|cm|ft|cfm|gpm|rpm"
                r"|m[23²³]|degC|degF|°C|°F|%")
# A unit carried by a name or header: "depth_mm", "Pressure (kPa)", "[mm]".
_NAMED_UNIT_RX = re.compile(
    r"(?<=[A-Za-z0-9])_(?:" + _NAMED_UNITS + r")(?![A-Za-z0-9])"
    r"|[(\[]\s*(?:in\s+)?(?:" + _NAMED_UNITS + r"|(?-i:m|N|W|V|A|L))"
    r"(?:\s*[/·*^.-]\s*\w+)*\s*[)\]]",
    re.I,
)
_PROSE_FORMATS = (".md", ".txt", ".html")
# A deliverable shorter than this is a note, not a memo: content checks off.
_MIN_CONTENT_SCAN_CHARS = 2000


def _has_unit_token(text):
    """Whether a unit follows a number; each numeric run is read once."""
    for run in _NUMBER_RUN_RX.finditer(text):
        if (_UNIT_TOKEN_RX.match(text, run.end())
                and re.search(r"\d", run.group())):
            return True
    return False


def content_gap_problems(text, path, instruction=""):
    """Flags rubric-facing numeric/unit gaps in a text deliverable.

  Two checks only, both tuned against false alarms: a deliverable of at
  least 2000 characters with no digit anywhere (pure prose inside a
  calculation deliverable), and — when the instruction asks for
  calculations, sizing, capacity, loads, or design — a deliverable that
  carries numbers but not a single unit token. The verifier can dismiss
  a false gap in a fix round; a missing numeric basis or unit discipline
  the rubric judge never sees is an unrecoverable loss.

  Args:
    text: The deliverable's decoded text.
    path: Deliverable path, for the gap message.
    instruction: The task instruction (decides whether the unit check
      applies).

  Returns:
    A list of gap strings; empty means no content gap was found.
  """
    if not text or len(text) < _MIN_CONTENT_SCAN_CHARS:
        return []
    snippet = text[:200000]
    if not re.search(r"\d", snippet):
        return [
            f"content: {path} contains no numeric values at all; a calculation"
            " deliverable must carry numbers with units"
        ]
    low = (instruction or "").lower()
    if str(path).lower().endswith(_PROSE_FORMATS) and any(
            k in low for k in ("calculat", "sizing", "capacity", "load", "design")):
        if not (_has_unit_token(snippet) or _NAMED_UNIT_RX.search(snippet)
                or re.search(r"[$€£]\s?\d", snippet)):
            return [
                f"content: {path} states numbers without any unit; add units to"
                " every quantity (the rubric judge checks unit discipline)"
            ]
    return []


async def _content_gaps(session, path, instruction):
    """Reads a text deliverable and returns its content gaps; never raises."""
    try:
        if not path.lower().endswith(tuple(PLAIN_FORMATS)):
            return []
        data = await session.read_file(path)
        text = data[:200000].decode("utf-8", "replace")
        return content_gap_problems(text, path, instruction)
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return []


def check_ifc_sanity(text, path):
    """Validates IFC STEP structure and presence of real building/MEP entities."""
    probs = []
    head = text[:1024]
    if "ISO-10303-21" not in head:
        probs.append(f"format: {path} is missing ISO-10303-21 IFC header")
    if "DATA;" not in text[:200000]:
        probs.append(f"format: {path} is missing IFC DATA; section")
    if "END-ISO-10303-21" not in text[-2048:]:
        probs.append(f"format: {path} is missing END-ISO-10303-21 footer")
    if not _IFC_ENTITY_RX.search(text[:500000]):
        probs.append(f"ifc_empty: {path} has no recognized IFC building/MEP entities")
    return probs



def scan_docx_placeholders(raw_bytes, label="document.docx"):
    """Scans a DOCX ZIP buffer's word/document.xml for leftover draft markers."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "word/document.xml" not in zf.namelist():
                return [f"format: {label} is missing word/document.xml"]
            info = zf.getinfo("word/document.xml")
            if info.file_size > 10 * 1024 * 1024:
                return []
            root = _xml_root(zf.read("word/document.xml"))
            text = " ".join(t for t in root.itertext() if t)
            return scan_placeholders(text, label)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"format: {label} DOCX XML check failed ({type(exc).__name__})"]


async def recalc_xlsx_errors(session, path):
    """Recalculates an XLSX with LibreOffice (if installed) and scans errors.

    Returns an empty list when LibreOffice is absent or recalculation is
    unavailable, so environments without LibreOffice never get false alarms.
    Always propagates ``taskbridge.Cancelled``.
    """
    script = (
        f"SPARK_XLSX_PATH={_shq(path)} python3 - <<'PY'\n"
        "import json, os, shutil, subprocess, tempfile\n"
        "src = os.path.abspath(os.environ['SPARK_XLSX_PATH'])\n"
        "lo = shutil.which('libreoffice') or shutil.which('soffice')\n"
        "if not lo:\n"
        "    print(json.dumps({'available': False}))\n"
        "else:\n"
        "    tmp = tempfile.mkdtemp(prefix='spark_recalc_')\n"
        "    out = {'available': True, 'tmp_dir': tmp, 'ok': False}\n"
        "    try:\n"
        "        subprocess.run([lo, '--headless', '--convert-to', 'xlsx', '--outdir', tmp, src], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)\n"
        "        cand = os.path.join(tmp, os.path.basename(src))\n"
        "        if os.path.isfile(cand):\n"
        "            out.update({'ok': True, 'recalc_path': cand})\n"
        "    except Exception as exc:\n"
        "        out['error'] = f'{type(exc).__name__}: {exc}'\n"
        "    print(json.dumps(out))\n"
        "PY"
    )
    tmp_dir = ""
    try:
        res = await session.exec(script)
        raw_out = (res.get("output") or "").strip() if isinstance(res, dict) else ""
        if not raw_out:
            return []
        meta = json.loads(raw_out.splitlines()[-1])
        if not meta.get("available"):
            return []
        tmp_dir = meta.get("tmp_dir") or ""
        if not meta.get("ok") or not meta.get("recalc_path"):
            return []
        recalc_bytes = await session.read_file(meta["recalc_path"])
        return scan_xlsx_errors(recalc_bytes, f"{path} (recalculated)")
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return []
    finally:
        if tmp_dir:
            try:
                await session.exec(f"rm -rf {_shq(tmp_dir)}")
            except taskbridge.Cancelled:
                raise
            except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                pass


def _format_gate_enabled():
    """Whether the Office-package structure gate runs (default on).

  ``SPARK_FORMAT_GATE=0`` restores the earlier behavior, where any valid
  zip passed the magic-byte check for Office deliverables.
  """
    return os.environ.get("SPARK_FORMAT_GATE", "1") not in ("", "0", "false", "no")


def _looks_like(data):
    """What the bytes actually are, so mismatch messages name the format."""
    if not data:
        return "empty"
    if data.startswith(PDF_MAGIC):
        return "a PDF"
    if data.startswith(ZIP_MAGIC):
        return "a zip archive"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "binary data"
    return "plain UTF-8 text"


def _office_structure_gaps(path, ext, infos):
    """Office deliverables must be actual OOXML packages, not bare zips.

  Args:
    path: The deliverable path, for the message.
    ext: The lower-case extension, like ``.docx``.
    infos: The opened archive's ``ZipInfo`` entries.

  Returns:
    Problem strings; empty when the required package parts are present.
  """
    if not _format_gate_enabled():
        return []
    required = OFFICE_REQUIRED_PARTS.get(ext)
    if not required:
        return []
    names = {info.filename for info in infos}
    missing = [part for part in required if part not in names]
    if not missing:
        return []
    return [
        f"format: {path} is a valid zip but not a {ext} Office package"
        f" (missing {', '.join(missing)}); rewrite it as a real {ext} file,"
        " or save its content under the extension it truly is"
    ]


async def _check_format(session, path, recalc=True):
    """Validates one deliverable's format by magic bytes or stdlib parsing.

  Reads the file back through ``session.read_file``. A file the protocol
  cannot return (over its 10 MB read cap, or unreadable) is skipped:
    presence and size were already checked positively.

  Args:
    session: Active ``taskbridge.Session``.
    path: The deliverable path.

  Returns:
    A list of problem strings; empty when the file positively matched its
    extension's format.

  Raises:
    taskbridge.Cancelled: If the session is cancelled mid-read.
  """
    ext = os.path.splitext(path)[1].lower()
    if ext not in ZIP_FORMATS and ext not in PDF_FORMATS and ext not in TEXT_FORMATS:
        return []  # unknown format: presence and size checks only
    try:
        data = await session.read_file(path)
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return []
    problems = []
    if ext in ZIP_FORMATS:
        if not data.startswith(ZIP_MAGIC):
            problems.append(f"format: {path} is not a zip-based {ext} file"
                            " (wrong magic bytes; looks like"
                            f" {_looks_like(data)})")
        else:
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    infos = zf.infolist()
                    if not infos:
                        problems.append(f"format: {path} is an empty zip archive")
                    elif len(infos) > MAX_ZIP_ENTRIES:
                        problems.append(
                            f"format: {path} has too many zip entries ({len(infos)})"
                        )
                    else:
                        problems += _office_structure_gaps(path, ext, infos)
                        total_uncomp = sum(i.file_size for i in infos)
                        suspicious = any(
                            i.file_size > 10 * 1024 * 1024
                            and i.file_size > max(1, i.compress_size) * MAX_ZIP_RATIO
                            for i in infos
                        )
                        if total_uncomp > MAX_ZIP_UNCOMPRESSED_BYTES or suspicious:
                            problems.append(
                                f"format: {path} skipped in-memory CRC (uncompressed size"
                                f" {total_uncomp} bytes exceeds safety cap)"
                            )
                        else:
                            bad = zf.testzip()
                            if bad is not None:
                                problems.append(
                                    f"format: {path} has corrupt zip entry {bad}"
                                )
                            elif ext == ".xlsx":
                                static_errs = scan_xlsx_errors(data, path)
                                problems += static_errs
                                if not static_errs and recalc:
                                    problems += await recalc_xlsx_errors(session, path)
                            elif ext == ".docx":
                                problems += scan_docx_placeholders(data, path)
                            elif ext == ".zip":
                                nested = 0
                                for info in zf.infolist()[:120]:
                                    lname = info.filename.lower()
                                    if lname.endswith((".xlsx", ".docx")) and 0 < info.file_size <= 12 * 1024 * 1024:
                                        try:
                                            inner = zf.read(info.filename)
                                            # Inner archives share the outer cap.
                                            nested += _nested_scan_size(inner, lname)
                                            if nested > MAX_ZIP_UNCOMPRESSED_BYTES:
                                                problems.append(
                                                    f"format: {path} skipped remaining nested"
                                                    f" checks (uncompressed size {nested}"
                                                    " bytes exceeds safety cap)")
                                                break
                                            scan = (scan_xlsx_errors if lname.endswith(".xlsx")
                                                    else scan_docx_placeholders)
                                            problems += scan(inner, f"{path}:{info.filename}")
                                        except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                                            # One unreadable inner archive member must not abort checks on sibling deliverables.
                                            pass
                                    elif lname.endswith(".ifc") and 0 < info.file_size <= 12 * 1024 * 1024:
                                        try:
                                            ifc_txt = zf.read(info.filename).decode("utf-8", errors="ignore")
                                            problems += check_ifc_sanity(ifc_txt, f"{path}:{info.filename}")
                                        except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                                            # One unreadable inner archive member must not abort checks on sibling deliverables.
                                            pass
            except Exception as exc:  # pylint: disable=broad-exception-caught
                problems.append(
                    f"format: {path} is not a valid zip archive"
                    f" ({type(exc).__name__})"
                )
    elif ext in PDF_FORMATS:
        if not data.startswith(PDF_MAGIC):
            problems.append(f"format: {path} is not a PDF (wrong magic"
                            f" bytes; looks like {_looks_like(data)})")
        elif len(data) > 1024 and b"%%EOF" not in data[-2048:]:
            problems.append(f"format: {path} appears truncated (missing %%EOF trailer)")
    else:  # a text deliverable
        if data.startswith(ZIP_MAGIC) or data.startswith(PDF_MAGIC):
            problems.append(f"format: {path} is a text deliverable but holds"
                            " zip/pdf magic bytes")
            return problems
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return [f"format: {path} is not valid UTF-8 text"]
        if "\x00" in text:
            return [
                f"format: {path} holds NUL bytes; it is not the text file the"
                " task asked for"
            ]
        if ext == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                problems.append(f"format: {path} is not valid JSON ({exc})")
        elif ext == ".csv":
            try:
                list(csv.reader(io.StringIO(text)))
            except Exception as exc:  # pylint: disable=broad-exception-caught
                problems.append(f"format: {path} is not valid CSV ({exc})")
        elif ext == ".ifc":
            problems += check_ifc_sanity(text, path)
        elif ext in (".md", ".txt"):
            problems += scan_placeholders(text, path)
    return problems


async def any_on_disk(session, paths):
    """Whether any of `paths` exists as a file in the container.

  Args:
    session: Active ``taskbridge.Session``.
    paths: Candidate deliverable paths (strings).

  Returns:
    True when at least one path exists (even empty); False when none do
    or the listing cannot tell (in which case callers should not nag).
  """
    if not paths:
        return False
    try:
        status = await _stat(session, list(dict.fromkeys(paths)))
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return True  # no evidence: stay silent rather than nag on a guess
    return any(state in ("ok", "empty") for state, _ in status.values())


async def _missing_anywhere(session, paths, cap=20):
    """Filters paths whose file name exists nowhere under the workdir.

  A deliverable the instruction names may sit at a slightly different
  path than the promise resolved to, so an instruction-named path counts
  as present when a file with the same name exists anywhere in the
  project; only names found nowhere are reported.

  Args:
    session: Active ``taskbridge.Session``.
    paths: Candidate paths (strings).
    cap: Maximum file names to search for in one pass.

  Returns:
    The subset of `paths` whose base name no project file carries. A
    failed search returns an empty list (no false alarms).
  """
    names = []
    for p in paths:
        base = os.path.basename(str(p).rstrip("/"))
        if base and base not in names:
            names.append(base)
    if not names:
        return []
    pattern = " -o ".join(
        f"-name {_shq(n)}" for n in names[:cap]
    )
    try:
        result = await session.exec(
            f"find . -type f \\( {pattern} \\) -print 2>/dev/null | head -n 50"
        )
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return []
    found = {
        os.path.basename(line.strip().lstrip("./"))
        for line in result.get("output", "").splitlines()
        if line.strip()
    }
    if len(result.get("output", "").splitlines()) >= 50:
        return []  # a cut listing proves nothing missing
    searched = set(names[:cap])
    return [
        p for p in paths
        if os.path.basename(str(p).rstrip("/")) in searched - found
    ]


async def _gate_text(session, paths, cap=6):
    """Reads up to `cap` text deliverables for the phase-1 value gate.

  Args:
    session: Active ``taskbridge.Session``.
    paths: Deliverable paths (only plain-text formats are read).
    cap: Maximum number of files read.

  Returns:
    The concatenated deliverable text ("" on any read failure); a
    cancellation still propagates.
  """
    parts = []
    for path in paths:
        if len(parts) >= cap:
            break
        if not path.lower().endswith(tuple(PLAIN_FORMATS)):
            continue
        try:
            data = await session.read_file(path)
            parts.append(data[:150000].decode("utf-8", "replace"))
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            continue
    return "\n".join(parts)


# Directories that hold deliverables in the usual task layouts.
_OUTPUT_DIR_RE = re.compile(
    r"(?:^|/)(?:outputs?|out|submissions?|submit|deliverables?)/", re.I)
_INPUT_NAMES = {"task.md", "task.txt", "instruction.md", "instructions.md",
                "instructions.txt", "readme.md", "readme.txt"}


def _join(base, rel):
    """Joins a relative path onto `base` the way extract_paths does."""
    return f"{base.rstrip('/')}/{rel}" if base else rel


def _rel(path, base):
    """`path` relative to `base`, or None when it lies outside."""
    if not base:
        return None if path.startswith("/") else path
    prefix = base.rstrip("/") + "/"
    return path[len(prefix):] if path.startswith(prefix) else None


def _undouble(path, root, workdir):
    """Strips a repeated project-root prefix from a resolved path."""
    rel = _rel(path, root)
    if not rel or not root:
        return path
    parts = [p for p in root.split("/") if p]
    inner = _rel(root, workdir) if workdir and root != workdir else None
    prefixes = [inner] if inner else []
    prefixes += ["/".join(parts[i:]) for i in range(len(parts))]
    for prefix in prefixes:
        if prefix and rel.startswith(prefix + "/"):
            return _join(root, rel[len(prefix) + 1:])
    return path


async def _project_files(session, workdir, cap=3000):
    """Resolved paths of the project's files; empty when listing fails."""
    if workdir == "/":
        return []
    try:
        result = await session.exec(
            "find . -name .git -prune -o -name node_modules -prune -o"
            f" -type f -print 2>/dev/null | head -n {cap}")
        lines = (result.get("output") or "").splitlines()
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return []
    return [_join(workdir, ln[2:]) for ln in lines
            if ln.startswith("./") and len(ln) > 2]


def _quote_spaced(text, known, root, workdir):
    """Quotes bare mentions of known file names that contain spaces."""
    names = set()
    for path in known:
        if " " not in path:
            continue
        for base in {root, workdir}:
            rel = _rel(path, base)
            if rel:
                parts = rel.split("/")
                names.update("/".join(parts[i:]) for i in range(len(parts))
                             if " " in "/".join(parts[i:]))
    for name in sorted(names, key=len, reverse=True):
        if name in text and _QUOTED_PATH_RE.fullmatch(f"`{name}`") \
                and not _is_command(name):
            text = re.sub(r'(?<![\w./`"\'-])' + re.escape(name) + r'(?![\w`"])',
                          lambda m: f"`{m.group(0)}`", text)
    return text


def _optional_names(instruction):
    """Base names of files the instruction marks optional."""
    names = set()
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:\d+[.)]|[-*])\s)", instruction):
        match = _OPTIONAL_RE.search(block[:160])
        if match:
            names.update(os.path.basename(p) for p in _PATH_RE.findall(block[match.start():]))
    for line in instruction.splitlines():
        if re.search(r"\boptional(?:ly)?\b", line, re.I):
            found = _PATH_RE.findall(line)
            if len(found) == 1:
                names.add(os.path.basename(found[0]))
    return names


def _work_age(session, state):
    """Seconds since the run started working, or None when unknown."""
    started = (state or {}).get("tools_started")
    if isinstance(started, (int, float)):
        return max(0.0, time.monotonic() - started)
    budget = (getattr(session, "limits", None) or {}).get("agent_timeout_sec")
    left_fn = getattr(session, "time_left", None)
    if isinstance(budget, (int, float)) and budget > 0 and callable(left_fn):
        left = left_fn()
        if isinstance(left, (int, float)):
            return max(0.0, budget - left)
    return None


async def _unchanged_inputs(session, paths, workdir, state):
    """The subset of `paths` that predate the run and were not modified."""
    if not paths:
        return set()
    written = {os.path.normpath(p if p.startswith("/") else _join(workdir, p))
               for p in ((state or {}).get("files") or ()) if isinstance(p, str)}
    paths = [p for p in paths if os.path.normpath(p) not in written]
    age = _work_age(session, state)
    if age is None:
        return {p for p in paths if os.path.basename(p).lower() in _INPUT_NAMES}
    if not paths:
        return set()
    quoted = " ".join(_shq(p) for p in paths)
    try:
        result = await session.exec(
            f"now=$(date +%s); for f in {quoted}; do"
            " c=$(stat -c %Z \"$f\" 2>/dev/null) || continue;"
            f" if [ $((now - c)) -gt {int(age) + 2} ]; then"
            " printf 'untouched\\t%s\\n' \"$f\"; fi; done")
        lines = (result.get("output") or "").splitlines()
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return set()
    return {ln[10:] for ln in lines if ln.startswith("untouched\t")}


def _in_output_dir(path, root, workdir, named):
    """Whether `path` sits in an output directory."""
    rel = _rel(path, root) or _rel(path, workdir) or path
    if _OUTPUT_DIR_RE.search(rel):
        return True
    folder = os.path.dirname(path)
    bases = {(b or "").rstrip("/") for b in (root, workdir)}
    return folder not in bases and any(os.path.dirname(n) == folder for n in named)


def _route(state, gaps):
    """Sends heuristic gaps to the reviewer, or returns them when strict."""
    if state is None or not gates.advisory():
        return list(gaps)
    notes = state.setdefault("advisories", [])
    notes.extend(g for g in gaps if g not in notes)
    return []


def _soft_format(gap):
    """Format findings that a valid deliverable can also trigger."""
    if gap.startswith(("placeholder:", "ifc_empty:")):
        return True
    if gap.startswith("xlsx_errors:"):
        cells = gap.split("error cells: ", 1)[-1].split(", ")
        return all(c.endswith("=#N/A") for c in cells)
    return gap.startswith("format:") and (
        "exceeds safety cap" in gap or "too many zip entries" in gap
        or (gap.endswith("is not valid UTF-8 text")
            and gap.lower().split(" is not valid")[0].endswith((".eml", ".dxf"))))


def _calc_gaps_once(instruction, state):
    """Standard-calc gaps not already sent to an earlier fix round."""
    gaps = gates.standard_calc_gaps(instruction, state.get("solves") or [])
    if gates.advisory():
        return _route(state, [
            g.split("; call solve_engineering")[0]
            + "; confirm the calculation was done with the task's method"
            for g in gaps])
    rounds = state.get("fix_rounds")
    if not isinstance(rounds, list):
        return gaps
    seen = set(state.get("last_gaps") or ())
    if any(isinstance(r, dict) and r.get("disposition") == "fix_dispatched"
           for r in rounds):
        seen.update(state.get("calc_gaps_sent") or ())
    fresh = [g for g in gaps if g not in seen]
    state["calc_gaps_sent"] = sorted(set(state.get("calc_gaps_sent") or ()) | set(fresh))
    return fresh


async def verify_deliverables(session, plan, summary, instruction="",
                              *, constraint_ledger=None, state=None):
    """Runs every programmatic check on the deliverables.

  Extracts the paths the plan and summary promised, checks each for
  presence, non-emptiness, and size sanity, counts how many promised
  deliverables exist, and validates each present file's format by magic
  bytes (zip/pdf) or stdlib parsing (csv/json; never yaml). Paths named
  only in the task `instruction` are additionally searched by file name
  across the whole project, so a deliverable written at a wrong location
  is caught without false alarms on input files that live in subfolders.
  An empty result always means positive evidence: every promised path was
  listed and every listed file was read back and matched its format.

  Args:
    session: Active ``taskbridge.Session``.
    plan: The planner's output text.
    summary: The worker's final summary text.
    instruction: The task instruction text (the authoritative source of
      the required deliverable paths).
    state: Optional run-state dict whose ``solves`` records feed the
      phase-1 gates (standard-calculation coverage and verified-value
      cross-check); ``None`` keeps those gates off.

  Returns:
    A list of problem strings; empty means every promised deliverable was
    positively verified. Never raises: check failures are reported, not
    thrown (a cancellation still propagates).
  """
    gate_problems = hard_gate_problems(constraint_ledger)
    if state is not None and gates.advisory():
        state["advisories"] = []
        gate_problems = _route(state, [
            g + " (a defect only if it concerns the engineer's own design;"
            " a violation found in an existing design under review is a"
            " valid finding)" for g in gate_problems])
    try:
        workdir = getattr(session, "workdir", "") or ""
        text = "\n".join(part for part in (plan, summary) if isinstance(part, str))
        named = instruction_paths(instruction, workdir)
        instr = instruction if isinstance(instruction, str) else ""
        root = instruction_root(instr, workdir)
        paths = extract_paths(text, root)
        known = []
        if any(p not in named for p in paths):
            known = await _project_files(session, workdir)
            quoted = _quote_spaced(text, known, root, workdir)
            if quoted != text:
                paths = extract_paths(quoted, root)
        optional = _optional_names(instr) - {os.path.basename(n) for n in named}
        loose = set()  # paths only the plan or summary mentions
        resolved = []
        for path in paths:
            if path not in named:
                path = _undouble(path, root, workdir)
            if path not in named:
                if os.path.basename(path) in optional:
                    continue
                loose.add(path)
            if path not in resolved:
                resolved.append(path)
        had_paths = bool(paths)
        paths = resolved
        if not paths:
            paths = list(named)
        if not paths:
            extra_gates = []
            if state is not None:
                extra_gates += _calc_gaps_once(instruction, state)
            if had_paths:
                return gate_problems + extra_gates
            if state is not None and state.get("mcp"):
                return gate_problems + extra_gates  # work lives in the apps
            return gate_problems + extra_gates + _route(state, [
                "note: no deliverable path recognized in the plan or summary;"
                " check the task's requested files exist"
            ])
        try:
            status = await _stat(session, paths)
        except taskbridge.Cancelled:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return gate_problems + _route(state, [
                f"verify error: could not list the deliverables"
                f" ({type(exc).__name__}: {exc})"
            ])
        # A plan-only path may live under the other root or elsewhere.
        moved = {}
        for path in paths:
            if path not in loose or status.get(path, ("",))[0] != "missing" or not known:
                continue
            rel = _rel(path, root)
            alt = _join(workdir, rel) if rel and root != workdir else None
            if alt in known:
                moved[path] = alt
                continue
            same = [k for k in known if os.path.basename(k) == os.path.basename(path)]
            if same:
                same.sort(key=lambda k: (not _in_output_dir(k, root, workdir, named), len(k)))
                moved[path] = same[0]
        if moved:
            try:
                status.update(await _stat(session, list(dict.fromkeys(moved.values()))))
            except taskbridge.Cancelled:
                raise
            except Exception:  # pylint: disable=broad-exception-caught
                moved = {}
            paths = list(dict.fromkeys(moved.get(p, p) for p in paths))
            loose.update(m for m in moved.values() if m not in named)
        archives = [p for p in paths if status.get(p, ("",))[0] == "ok"]
        if not any(p.lower().endswith(".zip") for p in archives):
            archives += [p for p in named if p.lower().endswith(".zip") and p not in paths]
        members = await _zip_members(session, archives)
        if members:
            # Files packed inside a delivered archive are present.
            paths = [p for p in paths if status.get(p, ("",))[0] != "missing"
                     or os.path.basename(p) not in members]
        outside = [p for p in paths
                   if p in loose and not _in_output_dir(p, root, workdir, named)]
        drop = await _unchanged_inputs(
            session, [p for p in outside if status.get(p, ("",))[0] in ("ok", "empty")],
            workdir, state)
        if instr.strip():
            # Without an instruction the plan is the only source of truth.
            drop = drop | {p for p in outside if status.get(p, ("",))[0] == "missing"}
            if state is not None and gates.advisory():
                # A path only the first plan guessed is not a requirement
                # once the task names its outputs or other work was delivered.
                kept = set(extract_paths(summary or "", root))
                kept_names = {os.path.basename(p) for p in kept}
                kept_names |= {os.path.basename(n) for n in named}
                delivered = bool(named) or any(
                    status.get(p, ("",))[0] == "ok" and (
                        p in kept or os.path.basename(p) in kept_names)
                    for p in paths)
                if delivered or state.get("mcp"):
                    drop = drop | {
                        p for p in loose
                        if status.get(p, ("",))[0] == "missing"
                        and os.path.basename(p) not in kept_names}
        paths = [p for p in paths if p not in drop]
        if not paths and named and not members:
            # Every plan path was noise: check what the instruction names.
            try:
                fallback = await _stat(session, list(named))
            except taskbridge.Cancelled:
                raise
            except Exception:  # pylint: disable=broad-exception-caught
                fallback = {}
            status.update(fallback)
            paths = [p for p in named if fallback.get(p, ("",))[0] in ("ok", "empty")]
            members = await _zip_members(session, paths)
        problems = _problems(status, paths)
        # Only paths the listing positively placed on disk count as existing;
        # "unknown" is no evidence, never a pass (trust evidence, not silence).
        found = sum(
            1 for p in paths if status.get(p, ("unknown",))[0] in ("ok", "empty")
        )
        if found != len(paths):
            problems.append(
                f"count: {found} of {len(paths)} promised deliverables exist"
            )
        for path in paths:
            if status.get(path, ("unknown",))[0] == "ok":
                for gap in await _check_format(session, path):
                    problems += (_route(state, [gap]) if _soft_format(gap)
                                 else [gap])
                problems += _route(
                    state, await _content_gaps(session, path, instruction))
        # Deliverables the instruction names that no promised path covers and
        # no project file carries anywhere: the highest-value miss to catch.
        if isinstance(instruction, str) and instruction:
            promised = set(paths)
            extra = [
                p for p in named
                if p not in promised and os.path.basename(p) not in members
            ]
            if extra:
                for missing in await _missing_anywhere(session, extra):
                    problems.append(
                        f"the task names a deliverable not found anywhere in the"
                        f" project: {missing}"
                    )
        # Phase-1/2 gates (spark.gates): each returns gap strings in the
        # same vocabulary, flowing through dedup and the bounded fix rounds.
        if state is not None:
            solves = state.get("solves") or []
            gate_text = await _gate_text(session, paths)
            problems += _calc_gaps_once(instruction, state)
            problems += _route(state, gates.verified_value_gaps(gate_text, solves))
            problems += _route(
                state, await gates.red_test_gaps(session, paths, instruction))
            problems += _route(
                state, await gates.json_type_gaps(session, paths))
            problems += _route(state, await gates.citation_gaps(
                session, paths, instruction, gate_text, known_members=members
            ))
            problems += _route(
                state, await gates.cross_file_consistency_gaps(session, paths, solves))
        return gate_problems + problems
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return gate_problems + _route(
            state, [f"verify error: {type(exc).__name__}: {exc}"])


def hard_gate_problems(constraint_ledger):
    """Returns hard-constraint failure strings (PLE G=0 gate)."""
    if constraint_ledger is None:
        return []
    failed = getattr(constraint_ledger, "failed_hard", None)
    if not callable(failed):
        return []
    out = []
    for item in failed():
        ev = f" ({item.evidence})" if getattr(item, "evidence", "") else ""
        out.append(
            f"constraint G=0 FAILED [{item.cid}]: {item.description}{ev}"
        )
    unknown_fn = getattr(constraint_ledger, "unknown_hard", None)
    if callable(unknown_fn):
        for item in unknown_fn():
            out.append(
                f"constraint UNVERIFIED [{item.cid}]: {item.description}"
                " (mark pass or fail with evidence before finalizing)"
            )
    return out


async def audit_formats(session, paths):
    """Validates format integrity for each path using ``_check_format``."""
    problems = []
    for path in paths:
        problems.extend(await _check_format(session, path))
    return problems
