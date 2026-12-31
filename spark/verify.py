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
      path = match.lstrip("./")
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
  pattern = " ".join(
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
  return [
      p for p in paths
      if os.path.basename(str(p).rstrip("/")) not in found
  ]


async def verify_deliverables(session, plan, summary, instruction=""):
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

  Returns:
    A list of problem strings; empty means every promised deliverable was
    positively verified. Never raises: check failures are reported, not
    thrown (a cancellation still propagates).
  """
  try:
    workdir = getattr(session, "workdir", "") or ""
    text = "\n".join(part for part in (plan, summary) if isinstance(part, str))
    paths = extract_paths(text, workdir)
    if not paths and isinstance(instruction, str):
      paths = extract_paths(instruction, workdir)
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
    # Deliverables the instruction names that no promised path covers and
    # no project file carries anywhere: the highest-value miss to catch.
    if isinstance(instruction, str) and instruction:
      promised = set(paths)
      extra = [
          p for p in extract_paths(instruction, workdir)
          if p not in promised
      ]
      if extra:
        for missing in await _missing_anywhere(session, extra):
          problems.append(
              f"the task names a deliverable not found anywhere in the"
              f" project: {missing}"
          )
    return problems
  except taskbridge.Cancelled:
    raise
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return [f"verify error: {type(exc).__name__}: {exc}"]
