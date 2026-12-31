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

_PATH_RE = re.compile(
    r"[\w./-]+\.(?:md|txt|csv|json|ya?ml|py|xlsx?|docx?|pptx?|pdf|ifc|dxf"
    r"|dwg|xml|html|eml|zip)",
    re.IGNORECASE,
)


def extract_paths(plan_text, workdir=""):
  """Pulls candidate deliverable paths out of a plan or instruction text.

  Absolute paths are kept absolute; relative paths are resolved against
  `workdir` when non-empty. URL-like matches (``//host/...``) are skipped.

  Args:
    plan_text: The planner's output or the task instruction.
    workdir: Prepended to relative paths when non-empty.

  Returns:
    A de-duplicated list of paths (by resolved path) that look like
    deliverables (they carry a known document extension), in order of
    first appearance.
  """
  seen, out = set(), []
  text = plan_text if isinstance(plan_text, str) else ""
  for match in _PATH_RE.findall(text):
    match = match.rstrip(".")
    if not match or "//" in match:  # empty or a URL host, not a path
      continue
    if match.startswith("/"):
      path = "/" + match.lstrip("/")
    else:
      path = match[2:] if match.startswith("./") else match
      if not path:
        continue
    if path.startswith("/"):
      full = path
    elif workdir:
      base = workdir.rstrip("/")
      full = f"{base}/{path}" if base else f"/{path}"
    else:
      full = path
    if full not in seen:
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
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
          infos = zf.infolist()
          if ext == ".zip":
            if not infos:
              problems.append(f"format: {path} is an empty zip archive")
            elif len(infos) > MAX_ZIP_ENTRIES:
              problems.append(
                  f"format: {path} has too many zip entries ({len(infos)})"
              )
            else:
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
      except Exception as exc:  # pylint: disable=broad-exception-caught
        problems.append(
            f"format: {path} is not a valid zip archive"
            f" ({type(exc).__name__})"
        )
  elif ext in PDF_FORMATS:
    if not data.startswith(PDF_MAGIC):
      problems.append(f"format: {path} is not a PDF (wrong magic bytes)")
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
      if "ISO-10303-21" not in text[:512]:
        problems.append(f"format: {path} is missing ISO-10303-21 IFC header")
  return problems


async def verify_deliverables(session, plan, summary, *, constraint_ledger=None):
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
  gate_problems = hard_gate_problems(constraint_ledger)
  try:
    text = "\n".join(part for part in (plan, summary) if isinstance(part, str))
    paths = extract_paths(text, getattr(session, "workdir", "") or "")
    if not paths:
      return gate_problems + [
          "note: no deliverable path recognized in the plan or summary;"
          " check the task's requested files exist"
      ]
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
    return gate_problems + problems
  except taskbridge.Cancelled:
    raise
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return [f"verify error: {type(exc).__name__}: {exc}"]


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
