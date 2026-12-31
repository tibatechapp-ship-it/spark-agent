"""Evidence ledger: engineering values tied to their sources.

Every number the worker extracts from the project files can be recorded here
with its source path and location detail (page, sheet, cell, revision), so
verification can ask "where did this value come from?" and detect
conflicting values for the same quantity. The baseline is a small in-memory
store; the integration stage replaces it with a design adapted from the
AgentX fact ledger (facts without sources are rejected; conflicts are
reported, not silently resolved), keeping these signatures.
"""

import time


class Evidence:
  """One recorded value with its provenance."""

  def __init__(self, value, source_path, detail="", unit=None,
               discipline=None, recorded_at=None):
    self.value = value
    self.source_path = source_path
    self.detail = detail  # e.g. "page 12", "sheet E-204, Rev C", "B7"
    self.unit = unit
    self.discipline = discipline
    self.recorded_at = recorded_at or time.time()

  def to_dict(self):
    return {
        "value": self.value,
        "source_path": self.source_path,
        "detail": self.detail,
        "unit": self.unit,
        "discipline": self.discipline,
        "recorded_at": self.recorded_at,
    }


class FactLedger:
  """In-memory ledger of evidenced engineering values."""

  def __init__(self):
    self._items = []

  def add(self, value, source_path, detail="", unit=None, discipline=None):
    """Records a value; rejects facts without a source.

    Args:
      value: The value as a string or number.
      source_path: The file it came from (required, non-empty).
      detail: Where in the file (page, sheet, cell, revision).
      unit: The unit the value is expressed in.
      discipline: Discipline key, if known.

    Returns:
      The recorded :class:`Evidence`.

    Raises:
      ValueError: If `source_path` is empty.
    """
    if not source_path:
      raise ValueError("a fact without a source is not recorded")
    item = Evidence(str(value), source_path, detail, unit, discipline)
    self._items.append(item)
    return item

  def all(self):
    """Returns every recorded :class:`Evidence`, oldest first."""
    return list(self._items)

  def conflicts(self):
    """Finds values recorded twice from the same source+detail with
    different values.

    Returns:
      A list of ``(evidence_a, evidence_b)`` pairs.
    """
    out, seen = [], {}
    for item in self._items:
      key = (item.source_path, item.detail, item.unit)
      if key in seen and seen[key].value != item.value:
        out.append((seen[key], item))
      else:
        seen[key] = item
    return out

  def render(self, limit=100):
    """Renders the ledger as a compact markdown table for prompts.

    Args:
      limit: Maximum number of rows rendered.

    Returns:
      A markdown string "value | unit | source | detail", one row per fact.
    """
    rows = [
        f"| {i.value} | {i.unit or ''} | {i.source_path} | {i.detail or ''} |"
        for i in self._items[:limit]
    ]
    if not rows:
      return ""
    head = "| value | unit | source | detail |\n|---|---|---|---|"
    return head + "\n" + "\n".join(rows)
