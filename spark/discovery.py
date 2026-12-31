"""Project file discovery inside the task container.

Everything runs over the competition protocol (``session.exec`` /
``session.read_file``), so nothing here needs tools beyond bash in the task
container. The baseline provides a recursive inventory and a safe text
preview; the engineering stage extends it with file classification (drawings,
tables, specifications, CAD/BIM, mail) and smarter previews per file type.
"""

import re

# Text-like extensions previewed with read_file; others are listed only.
TEXT_EXT = {
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml",
    ".log", ".ini", ".cfg", ".toml", ".eml", ".rst", ".js", ".ts", ".sql",
}
SKIP_DIRS = {"node_modules", ".git", "__pycache__"}


async def inventory(session):
  """Lists the project files under ``session.workdir``.

  Runs one ``find`` command (skipping bulky or irrelevant directories) and
  returns the paths relative to the workdir, sorted.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A list of file paths (strings), possibly empty if the listing fails.
  """
  prune = " ".join(f"-name {d} -prune -o" for d in sorted(SKIP_DIRS))
  result = await session.exec(
      f"find . {prune} -type f -print 2>/dev/null | head -n 500"
  )
  paths = [
      p.strip("./")
      for p in result["output"].splitlines()
      if p.strip() and not p.strip().startswith(".git/")
  ]
  return sorted(paths)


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


def classify(paths):
  """Groups file paths by role in an engineering project.

  Args:
    paths: File paths (strings).

  Returns:
    A dict of category name to path list. Categories: drawings, tables,
    documents, specifications, cad_bim, mail, data, other.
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
