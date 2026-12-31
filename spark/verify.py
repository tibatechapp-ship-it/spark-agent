"""Programmatic deliverable checks, independent of the model.

The pipeline's verifier *role* (a model conversation) reads the deliverables
critically; this module is the non-model safety net around it: the exact
paths and formats a plan promised actually exist on disk, files are
non-empty, and text deliverables parse. Checks run over the competition
protocol (``session.exec`` / ``session.read_file``) and never modify the
task container. The verification stage extends this into a full
pre-flight/verify/recompute battery; keep these signatures.
"""

# Formats graders extract directly, per the protocol's final-message notes.
PLAIN_FORMATS = (
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml"
)
OFFICE_FORMATS = (".docx", ".xlsx", ".pptx")


def extract_paths(plan_text, workdir=""):
  """Pulls candidate deliverable paths out of a plan or instruction text.

  Args:
    plan_text: The planner's output or the task instruction.
    workdir: Prepended to relative paths when non-empty.

  Returns:
    A de-duplicated list of paths that look like deliverables (have a known
    document extension), in order of first appearance.
  """
  import re

  seen, out = set(), []
  for match in re.findall(r"[\w./-]+\.(?:md|txt|csv|json|ya?ml|py|xlsx?|docx?|pptx?|pdf|ifc|dxf|dwg|xml|html|eml)", plan_text):
    path = match.lstrip("./")
    if path not in seen:
      seen.add(path)
      out.append(f"{workdir}/{path}" if workdir and not path.startswith("/") else path)
  return out


async def preflight(session, required_paths):
  """Checks that every required deliverable path exists and is non-empty.

  Args:
    session: Active ``taskbridge.Session``.
    required_paths: Absolute or workdir-relative paths (strings).

  Returns:
    A list of problem strings ("missing: ...", "empty: ..."); empty when
    everything is present.
  """
  if not required_paths:
    return []
  quoted = " ".join(f"'{p}'" for p in required_paths)
  result = await session.exec(
      f"for f in {quoted}; do if [ ! -f \"$f\" ]; then echo \"missing: $f\";"
      " elif [ ! -s \"$f\" ]; then echo \"empty: $f\"; fi; done"
  )
  return [
      line for line in result["output"].splitlines()
      if line.startswith(("missing:", "empty:"))
  ]


async def verify_deliverables(session, plan, summary):
  """Runs every programmatic check on the deliverables.

  The baseline extracts promised paths from the plan and checks presence
  and size; the verification stage extends it (format validation, text
    parsing, spot recomputation hooks) keeping this signature.

  Args:
    session: Active ``taskbridge.Session``.
    plan: The planner's output text.
    summary: The worker's final summary text.

  Returns:
    A list of problem strings; empty means no programmatic problem found.
    Never raises: check failures are reported, not thrown.
  """
  try:
    paths = extract_paths(plan + "\n" + summary, session.workdir)
    problems = await preflight(session, paths)
    if problems:
      return problems
    if not paths:
      return ["note: no deliverable path recognized in the plan or summary;"
              " check the task's requested files exist"]
    return []
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return [f"verify error: {type(exc).__name__}: {exc}"]
