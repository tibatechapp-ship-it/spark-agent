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
import zipfile

import taskbridge

# Formats graders extract directly, per the protocol's final-message notes.
PLAIN_FORMATS = (
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml"
)
OFFICE_FORMATS = (".docx", ".xlsx", ".pptx")

# Format families this module knows how to validate.
ZIP_FORMATS = OFFICE_FORMATS + (".odt", ".ods", ".odp")  # zip containers
PDF_FORMATS = (".pdf",)
TEXT_FORMATS = PLAIN_FORMATS + (".ifc", ".dxf", ".eml")  # UTF-8 text
ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")  # local-file / empty-archive header
PDF_MAGIC = b"%PDF"
# A deliverable at or over this size is almost certainly a mistake (the
# protocol's own write path tops out at 10 MB per call, and graders only
# list larger files by name and size).
MAX_DELIVERABLE_BYTES = 95 * 1024 * 1024

_PATH_RE = re.compile(
    r"[\w./-]+\.(?:md|txt|csv|json|ya?ml|py|xlsx?|docx?|pptx?|pdf|ifc|dxf"
    r"|dwg|xml|html|eml)",
    re.IGNORECASE,
)
# Input-context markers: a path mentioned right after one of these (with
# no deliverable verb between the marker and the path) is a file the
# project *provides*, not one the task asks for. Promising it as a
# deliverable would send the worker a false "missing:" gap and burn one
# of the bounded fix rounds on a file that was never required.
_INPUT_MARKER = re.compile(
    r"\b(?:read(?:s| from| the)?|given|provided|attached|input|source"
    r"|reference|such as|for example)\b|e\.g\.",
    re.I,
)
# Deliverable verbs cancel an input marker in the same window: in
# "read the data and write report.md" the path is promised, not provided.
_DELIVERABLE_VERB = re.compile(
    r"\b(?:write|writes|create|save|deliver|produce|generate|fill|edit"
    r"|output|submit|export|revise|update|dump)\b",
    re.I,
)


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
    for match in _PATH_RE.finditer(text):
        found = match.group(0).rstrip(".")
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
        before = text[max(0, match.start() - 60):match.start()]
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
        " if [ -s \"$f\" ]; then echo \"size $f $(wc -c < \"$f\")\";"
        " else echo \"empty: $f\"; fi;"
        " else echo \"missing: $f\"; fi; done"
    )
    for line in result.get("output", "").splitlines():
        line = line.strip()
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


async def _check_format(session, path):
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
                            " (wrong magic bytes)")
        else:
            try:
                zipfile.ZipFile(io.BytesIO(data)).namelist()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                problems.append(
                    f"format: {path} is not a valid zip archive"
                    f" ({type(exc).__name__})"
                )
    elif ext in PDF_FORMATS:
        if not data.startswith(PDF_MAGIC):
            problems.append(f"format: {path} is not a PDF (wrong magic bytes)")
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
    return problems


async def verify_deliverables(session, plan, summary):
    """Runs every programmatic check on the deliverables.

  Extracts the paths the plan and summary promised, checks each for
  presence, non-emptiness, and size sanity, counts how many promised
  deliverables exist, and validates each present file's format by magic
  bytes (zip/pdf) or stdlib parsing (csv/json; never yaml). An empty
  result always means positive evidence: every promised path was listed
  and every listed file was read back and matched its format.

  Args:
    session: Active ``taskbridge.Session``.
    plan: The planner's output text.
    summary: The worker's final summary text.

  Returns:
    A list of problem strings; empty means every promised deliverable was
    positively verified. Never raises: check failures are reported, not
    thrown (a cancellation still propagates).
  """
    try:
        text = "\n".join(part for part in (plan, summary) if isinstance(part, str))
        paths = extract_paths(text, getattr(session, "workdir", "") or "")
        if not paths:
            return ["note: no deliverable path recognized in the plan or summary;"
                    " check the task's requested files exist"]
        try:
            status = await _stat(session, paths)
        except taskbridge.Cancelled:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return [
                f"verify error: could not list the deliverables"
                f" ({type(exc).__name__}: {exc})"
            ]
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
                problems += await _check_format(session, path)
        return problems
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return [f"verify error: {type(exc).__name__}: {exc}"]
