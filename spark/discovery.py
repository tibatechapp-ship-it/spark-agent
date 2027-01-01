"""Project file discovery inside the task container.

Everything runs over the competition protocol (``session.exec`` /
``session.read_file``), so nothing here needs tools beyond bash in the task
container. :func:`inventory` lists the project files (the same ``find``
also captures sizes), :func:`inventory_detailed` exposes path and size
pairs, :func:`probe_tools` detects which extraction tools the container
offers (one exec, cached per session id), and :func:`text_extract` pulls
readable text out of PDFs, spreadsheets, and Office documents with whatever
is available — always degrading to :func:`preview` or a placeholder, never
raising.
"""

import os
import re
import shlex

# Text-like extensions previewed with read_file; others are listed only.
TEXT_EXT = {
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml",
    ".tsv", ".jsonl", ".log", ".ini", ".cfg", ".toml", ".eml", ".rst", ".js", ".ts", ".sql",
}
SKIP_DIRS = {"node_modules", ".git", "__pycache__"}

# Extensions text_extract can pull readable text from with the tools the
# container offers (PDF and Office carry most PLE engineering content).
EXTRACT_EXT = (
    ".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".pptx", ".eml",
    ".ifc", ".dxf",
)

# find -printf format: size <TAB> path. Busybox find lacks -printf, so a
# plain listing is the fallback when the sized listing comes back empty.
_PRINT_FORMAT = "-printf '%s\\t%p\\n'"

# Container tools probed by probe_tools, all reported as booleans.
PROBE_KEYS = (
    "pdftotext", "python3", "unzip", "libreoffice",  # binaries
    "openpyxl", "xlrd", "pandas", "docx", "pypdf", "pdfminer",  # modules
)

_PROBE_COMMAND = (
    "command -v pdftotext >/dev/null 2>&1 && echo bin:pdftotext;"
    "command -v python3 >/dev/null 2>&1 && echo bin:python3;"
    "command -v unzip >/dev/null 2>&1 && echo bin:unzip;"
    "command -v libreoffice >/dev/null 2>&1 && echo bin:libreoffice;"
    "for m in openpyxl xlrd pandas docx pypdf PyPDF2 pdfminer; do"
    ' python3 -c "import $m" >/dev/null 2>&1 && echo "py:$m"; done; true'
)

_PROBE_CACHE = {}


def _session_key(session):
    """Returns a stable cache key for the session.

  Args:
    session: Active session object.

  Returns:
    The protocol session id when the task message carries one, else the
    object identity.
  """
    task = getattr(session, "task", None)
    if isinstance(task, dict):
        sid = task.get("session")
        if isinstance(sid, str) and sid:
            return sid
    return "id:" + str(id(session))


def _find_command(sized):
    """Builds the recursive project-listing find command.

  Args:
    sized: Whether to emit "size<TAB>path" lines (GNU find) or bare paths.

  Returns:
    The bash command string.
  """
    prune = " ".join(f"-name {d} -prune -o" for d in sorted(SKIP_DIRS))
    listing = _PRINT_FORMAT if sized else "-print"
    return f"find . {prune} -type f {listing} 2>/dev/null | head -n 500"


def _parse_find(output):
    """Parses find output into (path, size or None) pairs.

  Args:
    output: Raw find output; sized lines are "size<TAB>path".

  Returns:
    A list of (path, size) tuples with "./" stripped and .git skipped.
  """
    entries = []
    for line in output.splitlines():
        line = line.rstrip("\r")
        if not line or line.startswith("find:"):
            continue  # blank or a find error ("find: '/x': No such file...")
        size, tab, path = line.partition("\t")
        if tab and size.isdigit():
            entry_size = int(size)
        else:
            path, entry_size = line, None
        if path.startswith("./"):
            path = path[2:]
        if path and not path.startswith(".git/"):
            entries.append((path, entry_size))
    return entries


async def inventory_detailed(session):
    """Lists the project files with their sizes.

  Runs one GNU ``find -printf``; the plain ``find`` fallback is used only
  when the sized form is unsupported (a non-zero exit or an error line
  such as busybox emits), not when the listing is legitimately empty —
  an empty project must not cost a second request.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A list of ``{"path": str, "size": int|None}`` dicts, possibly empty if
    the listing fails.
  """
    entries = []
    for sized in (True, False):
        try:
            result = await session.exec(_find_command(sized))
        except Exception:  # pylint: disable=broad-exception-caught
            return [{"path": p, "size": s} for p, s in sorted(entries)]
        output = result.get("output", "")
        entries = _parse_find(output)
        # The plain-find fallback is only for a find that cannot -printf
        # (non-zero exit or an error line); an empty listing is a valid
        # result and must not cost a second request.
        unsupported = result.get("exit_code") != 0 or "find: " in output
        if not sized or not unsupported:
            break
    return [{"path": p, "size": s} for p, s in sorted(entries)]


async def inventory(session):
    """Lists the project files under ``session.workdir``.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A list of file paths (strings), possibly empty if the listing fails.
  """
    return [entry["path"] for entry in await inventory_detailed(session)]


def spread(paths, k, query=""):
    """Up to `k` paths covering every folder, best name matches first."""
    paths = list(paths)
    if len(paths) <= k:
        return paths
    words = {w for w in re.findall(r"[a-z0-9]{3,}", str(query).lower())}
    folders = {}
    for p in paths:
        folders.setdefault(os.path.dirname(p), []).append(p)

    def hits(p):
        return len(words & set(re.findall(r"[a-z0-9]{3,}", p.lower())))

    groups = [sorted(g, key=lambda p: -hits(p)) for g in folders.values()]
    groups.sort(key=lambda g: -hits(g[0]))
    out, depth = [], 0
    while len(out) < k:
        for g in groups:
            if depth < len(g) and len(out) < k:
                out.append(g[depth])
        depth += 1
    return out


def listing(paths, k=80, query=""):
    """File list for prompts; a long one says what it leaves out."""
    if len(paths) <= k:
        return "\n".join(paths)
    shown = set(spread(paths, k, query))
    hidden = {}
    for p in paths:
        if p not in shown:
            folder = os.path.dirname(p) or "."
            hidden[folder] = hidden.get(folder, 0) + 1
    more = [f"- {f}/: {n} more" for f, n in sorted(hidden.items())]
    if len(more) > 60:
        more = more[:60] + [f"- ... and {len(more) - 60} other folders"]
    total = f"at least {len(paths)}" if len(paths) >= 500 else str(len(paths))
    return ("\n".join(p for p in paths if p in shown)
            + f"\n\n(Partial list: {k} of {total} files shown. List these"
            " folders with bash before relying on it:)\n" + "\n".join(more))


async def preview(session, path, limit=4000):
    """Returns a short text preview of one file, or a placeholder.

  Args:
    session: Active ``taskbridge.Session``.
    path: File path relative to the workdir or absolute.
    limit: Maximum characters returned.

  Returns:
    The file's first `limit` characters (invalid UTF-8 replaced), a one-line
    placeholder for non-text files, or an error note.
  """
    if not any(path.lower().endswith(ext) for ext in TEXT_EXT):
        return f"[binary or unlisted file: {path}]"
    try:
        content = (await session.read_file(path)).decode("utf-8", "replace")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return f"[could not read {path}: {type(exc).__name__}]"
    return content[:limit] + ("\n[...preview cut...]" if len(content) > limit else "")


def is_placeholder(text):
    """Whether `text` is one of this module's no-content notes."""
    return str(text).startswith(("[binary or unlisted file:",
                                 "[could not read ", "[could not extract "))


async def probe_tools(session):
    """Detects which extraction tools the task container offers.

  Runs one exec checking binaries (``command -v``) and Python modules, and
  caches the result per session id.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A dict mapping every name in :data:`PROBE_KEYS` to a boolean.
  """
    key = _session_key(session)
    if key in _PROBE_CACHE:
        return dict(_PROBE_CACHE[key])
    tools = {name: False for name in PROBE_KEYS}
    result = None
    try:
        result = await session.exec(_PROBE_COMMAND)
    except Exception:  # pylint: disable=broad-exception-caught
        # The container could not be probed: every tool stays False, so
        # extraction paths degrade to plain-text handling.
        result = None
    if result is not None:
        for line in (result.get("output") or "").splitlines():
            kind, _, name = line.strip().partition(":")
            if name == "PyPDF2":
                name = "pypdf"
            if kind in ("bin", "py") and name in tools:
                tools[name] = True
    _PROBE_CACHE[key] = tools
    return dict(tools)


def classify(paths):
    """Groups file paths by role in an engineering project.

  Args:
    paths: File paths (strings).

  Returns:
    A dict of category name to path list. Categories: drawings, tables,
    documents, specifications, mail, data, other.
  """
    buckets = {
        "drawings": (".dwg", ".dxf", ".ifc", ".pdf"),
        "tables": (".xlsx", ".xls", ".csv"),
        "documents": (".docx", ".doc", ".pptx", ".odt"),
        "specifications": (".spec", ".specx"),
        "mail": (".eml", ".msg"),
        "data": (".json", ".yaml", ".yml", ".xml", ".dgn"),
    }
    out = {k: [] for k in buckets} | {"other": []}
    for p in paths:
        for name, exts in buckets.items():
            if p.lower().endswith(exts):
                out[name].append(p)
                break
        else:
            out["other"].append(p)
    return out


def _clip(text, limit):
    """Trims extracted text to `limit` characters with a cut marker."""
    text = text.strip()
    return text[:limit] + ("\n[...truncated...]" if len(text) > limit else "")


async def _run(session, command):
    """Runs one extraction command, returning "" unless it succeeds.

  Args:
    session: Active session.
    command: Bash command string.

  Returns:
    The command's output, or "" on any failure.
  """
    try:
        result = await session.exec(command)
    except Exception:  # pylint: disable=broad-exception-caught
        return ""
    if result.get("exit_code") != 0 or result.get("timed_out"):
        return ""
    return result.get("output", "")


async def _plain_text(session, path, limit):
    """Reads a text-format file (IFC, DXF) directly, "" when unreadable."""
    try:
        content = (await session.read_file(path)).decode("utf-8", "replace")
    except Exception:  # pylint: disable=broad-exception-caught
        return ""
    return _clip(content, limit)


def _safe_qpath(path):
    """Shell-quotes a path and prefixes leading dashes with ``./``."""
    s = str(path)
    if s.startswith("-"):
        s = "./" + s
    return shlex.quote(s)


async def _pdf_text(session, path, tools, limit):
    """Extracts PDF text with pdftotext or a Python library, else ""."""
    qpath = _safe_qpath(path)
    cap = max(4 * limit, 8192)
    if tools.get("pdftotext"):
        out = await _run(
            session,
            f"pdftotext -layout -l 40 -- {qpath} - 2>/dev/null | head -c {cap}",
        )
        if out.strip():
            return _clip(out, limit)
    if tools.get("python3"):
        if tools.get("pypdf"):
            script = (
                "import sys\n"
                "try:\n"
                "    from pypdf import PdfReader\n"
                "except ImportError:\n"
                "    from PyPDF2 import PdfReader\n"
                'print("\\n".join((p.extract_text() or "")\n'
                "                for p in PdfReader(sys.argv[1]).pages[:30]))"
            )
            out = await _run(
                session,
                f"python3 -c {shlex.quote(script)} {qpath} 2>/dev/null"
                f" | head -c {cap}",
            )
            if out.strip():
                return _clip(out, limit)
        if tools.get("pdfminer"):
            script = (
                "import sys\n"
                "from pdfminer.high_level import extract_text\n"
                "print(extract_text(sys.argv[1], maxpages=30))"
            )
            out = await _run(
                session,
                f"python3 -c {shlex.quote(script)} {qpath} 2>/dev/null"
                f" | head -c {cap}",
            )
            if out.strip():
                return _clip(out, limit)
    return ""


async def _sheet_text(session, path, tools, limit, legacy):
    """Extracts spreadsheet text via openpyxl/xlrd/pandas, else ""."""
    if not (tools.get("python3") and (
        tools.get("openpyxl") and not legacy
        or tools.get("xlrd") and legacy
        or tools.get("pandas")
    )):
        return ""
    qpath = _safe_qpath(path)
    cap = max(4 * limit, 8192)
    if not legacy and tools.get("openpyxl"):
        script = (
            "import sys\n"
            "import openpyxl\n"
            "wb = openpyxl.load_workbook(sys.argv[1], read_only=True,"
            " data_only=True)\n"
            "for ws in wb.worksheets[:25]:\n"
            '    print("## sheet:", ws.title)\n'
            "    for i, row in enumerate(ws.iter_rows(values_only=True)):\n"
            "        if i >= 40:\n"
            '            print("[...more rows...]")\n'
            "            break\n"
            '        print("\\t".join("" if c is None else str(c) for c in row))'
        )
    elif legacy and tools.get("xlrd"):
        script = (
            "import sys\n"
            "import xlrd\n"
            "book = xlrd.open_workbook(sys.argv[1])\n"
            "for sh in book.sheets()[:25]:\n"
            '    print("## sheet:", sh.name)\n'
            "    for r in range(min(40, sh.nrows)):\n"
            '        print("\\t".join(str(c.value) for c in sh.row(r)))'
        )
    else:
        script = (
            "import sys\n"
            "import pandas as pd\n"
            "xl = pd.ExcelFile(sys.argv[1])\n"
            "for name in xl.sheet_names[:25]:\n"
            '    print("## sheet:", name)\n'
            "    print(xl.parse(name, header=None).head(40)\n"
            "          .to_string(index=False, header=False))"
        )
    out = await _run(
        session,
        f"python3 -c {shlex.quote(script)} {qpath} 2>/dev/null | head -c {cap}",
    )
    return _clip(out, limit) if out.strip() else ""


async def _docx_text(session, path, tools, limit):
    """Extracts Word text via python-docx, else an unzip XML strip."""
    qpath = _safe_qpath(path)
    cap = max(4 * limit, 8192)
    if tools.get("python3") and tools.get("docx"):
        script = (
            "import sys\n"
            "import docx\n"
            "d = docx.Document(sys.argv[1])\n"
            "for p in d.paragraphs:\n"
            "    if p.text.strip():\n"
            "        print(p.text)\n"
            "for t in d.tables:\n"
            "    for row in t.rows:\n"
            '        print("\\t".join(c.text for c in row.cells))'
        )
        out = await _run(
            session,
            f"python3 -c {shlex.quote(script)} {qpath} 2>/dev/null"
            f" | head -c {cap}",
        )
        if out.strip():
            return _clip(out, limit)
    if tools.get("unzip"):
        out = await _run(
            session,
            f"unzip -p {qpath} word/document.xml 2>/dev/null"
            " | sed -e 's/<w:p[^>]*>/\\n/g' -e 's/<[^>]*>//g'"
            f" | head -c {cap}",
        )
        if out.strip():
            return _clip(out, limit)
    return ""


async def _pptx_text(session, path, tools, limit):
    """Extracts slide text from PowerPoint via an unzip XML strip, else ""."""
    if not tools.get("unzip"):
        return ""
    qpath = _safe_qpath(path)
    cap = max(4 * limit, 8192)
    out = await _run(
        session,
        f"unzip -p {qpath} 'ppt/slides/slide*.xml' 2>/dev/null"
        " | sed -e 's|</a:t>|\\n|g' -e 's|<[^>]*>||g'"
        f" | head -c {cap}",
    )
    return _clip(out, limit) if out.strip() else ""


async def text_extract(session, path, limit=4000):
    """Best-effort text extraction for one project file.

  Dispatches on the file type to the best tool the container offers (see
  :func:`probe_tools`): pdftotext or pypdf/pdfminer for PDFs, openpyxl or
  xlrd or pandas for spreadsheets, python-docx or an unzip XML strip for
  Word and PowerPoint, plain reads for text, IFC, and DXF. Every failure
  degrades to :func:`preview` (or its placeholder) — this never raises.

  Args:
    session: Active ``taskbridge.Session``.
    path: File path relative to the workdir or absolute.
    limit: Maximum characters returned.

  Returns:
    Extracted text, a preview, or a "[...]" placeholder string.
  """
    ext = os.path.splitext(str(path))[1].lower()
    try:
        tools = await probe_tools(session)
        text = ""
        if ext == ".pdf":
            text = await _pdf_text(session, path, tools, limit)
        elif ext in (".xlsx", ".xlsm"):
            text = await _sheet_text(session, path, tools, limit, legacy=False)
        elif ext == ".xls":
            text = await _sheet_text(session, path, tools, limit, legacy=True)
        elif ext == ".docx":
            text = await _docx_text(session, path, tools, limit)
        elif ext == ".pptx":
            text = await _pptx_text(session, path, tools, limit)
        elif ext in (".ifc", ".dxf"):
            text = await _plain_text(session, path, limit)
        if text:
            return text
        return await preview(session, path, limit)
    except Exception:  # pylint: disable=broad-exception-caught
        try:
            return await preview(session, path, limit)
        except Exception:  # pylint: disable=broad-exception-caught
            return f"[could not extract {path}]"




def cleanup_session(session):
    """Releases cached probe results for ``session``."""
    _PROBE_CACHE.pop(_session_key(session), None)
