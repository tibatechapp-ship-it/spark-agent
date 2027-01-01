"""Evidence ledger: engineering values tied to their sources.

Every number the worker extracts from the project files can be recorded here
with its source path and location detail (page, sheet, cell, revision), so
verification can ask "where did this value come from?" and detect
conflicting values for the same quantity. The design is adapted from the
AgentX fact ledger: a fact without a source is rejected outright and every
fact keeps its provenance as an auditable trail. AgentX silently overwrites
a repeated fact (last write wins); that part is deliberately not adopted —
conflicts are reported here, never silently resolved.

Facts group by *quantity*: an explicit ``quantity`` key when the caller
knows what is being measured (e.g. ``"feeder_load_kw"``), else the
``(source_path, detail)`` the fact was recorded under. The same quantity
recorded with two different values is a conflict wherever the values came
from, and numeric spellings of equal magnitude (``"42"``, ``"42.0"``,
``"4.2e1"``) count as one value. The store is bounded — the oldest facts
are evicted past ``max_items`` — so a 6-hour task cannot grow it without
limit, and the whole ledger round-trips through ``to_dict`` /
``from_dict``.
"""

import math
import time

from . import units

#: Facts kept at once; ``render`` caps what reaches a prompt anyway.
DEFAULT_MAX_ITEMS = 500


def _clean_quantity(quantity):
    """Normalizes an explicit quantity key (stripped; blank becomes ``None``)."""
    if quantity is None:
        return None
    return str(quantity).strip() or None


def _quantity_key(item):
    """Returns the key that groups facts about one quantity."""
    if item.quantity:
        return ("q", item.quantity)
    return ("s", item.source_path, item.detail)


def _values_differ(a, b):
    """Whether two recorded values disagree.

  Values are compared as recorded, but two strings that parse as equal
  numbers (``"42"`` vs ``"42.0"``) are the same value; anything that does
  not parse as a number compares as text. Conflicts are for a reviewer to
  resolve, so an ambiguous pair is reported rather than silently merged.
  """
    if a == b:
        return False
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return True
    if math.isnan(fa) and math.isnan(fb):
        return False
    return fa != fb


def _items_differ(a, b):
    """Compares two Evidence items, normalizing compatible units when possible."""
    ua, ub = (a.unit or "").strip(), (b.unit or "").strip()
    if ua and ub and ua != ub:
        try:
            ta = units.convert_temperature(a.value, ua, "K")
            tb = units.convert_temperature(b.value, ub, "K")
            if ta is not None and tb is not None:
                return not math.isclose(ta, tb, abs_tol=0.05)
        except (TypeError, ValueError):
            pass
    if ua and ub:
        try:
            va, da = units.to_si(float(a.value), units.clean_unit(ua))
            vb, db = units.to_si(float(b.value), units.clean_unit(ub))
        except (TypeError, ValueError, units.UnitError):
            return _values_differ(a.value, b.value)
        if not units.dim_ok(da, db):
            return True
        # 0.01% relative tolerance avoids false conflicts from routine
        # engineering unit rounding (e.g. 10 m vs 32.8084 ft) while catching
        # real discrepancies (e.g. 10 m vs 10.01 m).
        return not math.isclose(va, vb, rel_tol=1e-4, abs_tol=1e-9)
    return _values_differ(a.value, b.value)


class Evidence:
    """One recorded value with its provenance."""

    def __init__(self, value, source_path, detail="", unit=None,
                 discipline=None, recorded_at=None, quantity=None):
        self.value = value
        self.source_path = source_path
        self.detail = detail  # e.g. "page 12", "sheet E-204, Rev C", "B7"
        self.unit = unit
        self.discipline = discipline
        self.recorded_at = recorded_at or time.time()
        self.quantity = quantity  # explicit quantity key, e.g. "feeder_load_kw"

    def to_dict(self):
        return {
            "value": self.value,
            "source_path": self.source_path,
            "detail": self.detail,
            "unit": self.unit,
            "discipline": self.discipline,
            "recorded_at": self.recorded_at,
            "quantity": self.quantity,
        }


class FactLedger:
    """In-memory ledger of evidenced engineering values."""

    def __init__(self, max_items=None):
        """Builds an empty ledger.

    Args:
      max_items: Maximum facts kept; the oldest are evicted past it.
        Defaults to :data:`DEFAULT_MAX_ITEMS`.

    Raises:
      ValueError: If ``max_items`` is less than 1.
    """
        self._max_items = DEFAULT_MAX_ITEMS if max_items is None else int(max_items)
        if self._max_items < 1:
            raise ValueError("max_items must be at least 1")
        self._items = []

    def add(self, value, source_path, detail="", unit=None, discipline=None,
            quantity=None):
        """Records a value; rejects facts without a source.

    Args:
      value: The value as a string or number.
      source_path: The file it came from (required, non-empty).
      detail: Where in the file (page, sheet, cell, revision).
      unit: The unit the value is expressed in.
      discipline: Discipline key, if known.
      quantity: Explicit quantity key. When given, facts recorded under it
        conflict with each other across sources; when omitted, the
        ``(source_path, detail)`` above is the quantity key.

    Returns:
      The recorded :class:`Evidence`.

    Raises:
      ValueError: If `source_path` is empty.
    """
        if not source_path:
            raise ValueError("a fact without a source is not recorded")
        item = Evidence(
            str(value), source_path, detail, unit, discipline,
            quantity=_clean_quantity(quantity),
        )
        if len(self._items) >= self._max_items:
            del self._items[0]  # bounded: drop the oldest fact
        self._items.append(item)
        return item

    def all(self):
        """Returns every recorded :class:`Evidence`, oldest first."""
        return list(self._items)

    def conflicts(self):
        """Finds quantities recorded with more than one distinct value.

    Facts group by quantity key (see :meth:`add`). Within a group the
    first-recorded entry is paired with the first entry of every other
    distinct value, so two spellings of one number yield no pair while
    three distinct values yield two.

    Returns:
      A list of ``(evidence_a, evidence_b)`` pairs.
    """
        groups = {}
        for item in self._items:
            groups.setdefault(_quantity_key(item), []).append(item)
        out = []
        for entries in groups.values():
            if len(entries) < 2:
                continue
            first, others = entries[0], []
            for item in entries[1:]:
                if _items_differ(first, item) and all(
                    _items_differ(item, other) for other in others):
                    others.append(item)
            out.extend((first, other) for other in others)
        return out

    def keyed_conflicts(self):
        """Conflicts between facts that share an explicit quantity key.

        One page or sheet holds many different quantities, so a shared
        location alone is no evidence of disagreement.
        """
        return [(a, b) for a, b in self.conflicts() if a.quantity]

    def resolve(self, quantity=None, source_path="", detail=""):
        """Drops earlier values of one quantity before its settled value."""
        key = (("q", _clean_quantity(quantity)) if _clean_quantity(quantity)
               else ("s", source_path, detail))
        self._items = [i for i in self._items if _quantity_key(i) != key]

    def to_dict(self):
        """Serializes the whole ledger (facts in recording order plus the cap)."""
        return {
            "max_items": self._max_items,
            "facts": [item.to_dict() for item in self._items],
        }

    @classmethod
    def from_dict(cls, data):
        """Rebuilds a ledger from :meth:`to_dict` output (or a bare facts list).

    Entries are validated exactly like :meth:`add`: an entry without a
    source (or without a value) is rejected. When the payload holds more
    facts than the cap, the oldest are dropped first, matching eviction.

    Args:
      data: A dict as produced by :meth:`to_dict`, a list of fact dicts,
        or ``None`` for an empty ledger.

    Returns:
      A new :class:`FactLedger`.

    Raises:
      ValueError: If any entry lacks a value or a non-empty source.
    """
        if isinstance(data, list):
            facts, max_items = data, None
        else:
            data = data or {}
            facts = data.get("facts") or []
            max_items = data.get("max_items")
        ledger = cls(max_items=max_items)
        for entry in facts:
            if not isinstance(entry, dict) or "value" not in entry:
                raise ValueError("a fact entry must be an object with 'value'")
            if not entry.get("source_path"):
                raise ValueError("a fact without a source is not recorded")
            if len(ledger._items) >= ledger._max_items:
                del ledger._items[0]
            ledger._items.append(Evidence(
                str(entry["value"]), entry["source_path"],
                detail=entry.get("detail") or "",
                unit=entry.get("unit"),
                discipline=entry.get("discipline"),
                recorded_at=entry.get("recorded_at"),
                quantity=_clean_quantity(entry.get("quantity")),
            ))
        return ledger

    def render(self, limit=100):
        """Renders the ledger as a compact markdown table for prompts.

    Args:
      limit: Maximum number of rows rendered.

    Returns:
      A markdown string "value | unit | source | detail", one row per fact
      oldest first, with a count note when facts are left out; "" when the
      ledger is empty or `limit` is not positive.
    """
        if not self._items or limit <= 0:
            return ""
        shown = self._items[:limit]
        if any(i.quantity for i in shown):
            rows = [f"| {i.quantity or ''} | {i.value} | {i.unit or ''} |"
                    f" {i.source_path} | {i.detail or ''} |" for i in shown]
            table = ("| quantity | value | unit | source | detail |\n"
                     "|---|---|---|---|---|\n" + "\n".join(rows))
            hidden = len(self._items) - len(shown)
            return table + (f"\n\n({hidden} more fact"
                            f"{'s' if hidden != 1 else ''} not shown)"
                            if hidden > 0 else "")
        rows = [
            f"| {i.value} | {i.unit or ''} | {i.source_path} | {i.detail or ''} |"
            for i in shown
        ]
        head = "| value | unit | source | detail |\n|---|---|---|---|"
        table = head + "\n" + "\n".join(rows)
        hidden = len(self._items) - len(shown)
        if hidden > 0:
            table += f"\n\n({hidden} more fact{'s' if hidden != 1 else ''} not shown)"
        return table


VALID_STATUSES = ("pass", "fail", "unknown")


class ConstraintCheck:
    """One engineering safety/code/feasibility constraint record."""

    def __init__(self, cid, description, kind="hard", status="unknown",
                 evidence="", margin=None):
        self.cid = str(cid).strip()
        self.description = str(description).strip()
        kind = str(kind).lower().strip()
        self.kind = kind if kind in ("hard", "finding") else "soft"
        st = str(status).lower().strip()
        st = {"passed": "pass", "passes": "pass", "ok": "pass",
              "failed": "fail", "fails": "fail"}.get(st, st)
        self.status = st if st in VALID_STATUSES else "unknown"
        self.evidence = str(evidence or "").strip()
        self.margin = None if margin is None else str(margin).strip()

    def to_dict(self):
        return {
            "cid": self.cid,
            "description": self.description,
            "kind": self.kind,
            "status": self.status,
            "evidence": self.evidence,
            "margin": self.margin,
        }


class ConstraintLedger:
    """Tracks hard (G=0 gate) and soft (p) engineering constraints.

  PLE scores constraint-and-objective items as s = 0.4*p + 0.6*G*O'.
  A single failed hard safety or feasibility constraint zeroes G and
  caps the deliverable at 0.4. Recording checks here lets the verifier
  block premature PASS verdicts whenever any hard constraint fails.
  """

    def __init__(self):
        self._checks = {}

    def record(self, cid, description, kind="hard", status="unknown",
               evidence="", margin=None):
        if not str(cid or "").strip():
            raise ValueError("a constraint check requires a non-empty id")
        item = ConstraintCheck(
            cid, description, kind=kind, status=status,
            evidence=evidence, margin=margin,
        )
        self._checks[item.cid] = item
        return item

    def all(self):
        return list(self._checks.values())

    def failed_hard(self):
        return [
            c for c in self._checks.values()
            if c.kind == "hard" and c.status == "fail"
        ]

    def unknown_hard(self):
        return [
            c for c in self._checks.values()
            if c.kind == "hard" and c.status == "unknown"
        ]

    def hard_gate(self):
        """Returns 1 when no hard constraint has failed, else 0."""
        return 0 if self.failed_hard() else 1

    def pass_fraction(self):
        """Fraction of recorded constraints currently marked pass."""
        total = len(self._checks)
        if not total:
            return 1.0
        passed = sum(1 for c in self._checks.values() if c.status == "pass")
        return passed / total

    def to_dict(self):
        return {
            "hard_gate": self.hard_gate(),
            "pass_fraction": round(self.pass_fraction(), 4),
            "constraints": [c.to_dict() for c in self._checks.values()],
        }

    def render(self, limit=80):
        if not self._checks or limit <= 0:
            return ""
        rows = [
            f"| {c.cid} | {c.kind} | {c.status} | {c.description[:80]} | {c.evidence[:80]} |"
            for c in list(self._checks.values())[:limit]
        ]
        return (
            "| id | kind | status | constraint | evidence |\n"
            "|---|---|---|---|---|\n" + "\n".join(rows)
        )
