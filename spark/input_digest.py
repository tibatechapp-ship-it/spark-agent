"""Quoted status notices from the extracted input text.

A project's correspondence and specifications often carry documents that
cancel or replace each other: a drawing set marked "superseded", a letter
that voids an earlier revision, an addendum that changes the numbers.
Work built on the cancelled document is wrong however well it is executed,
so before the plan exists the harness quotes those lines back to the model.

:func:`scan_inputs` walks the texts the discovery stage already extracted
for the retrieval index — the same sample, read once, never a second time
— and returns one :class:`Signal` per matching line: the path, the line
number, the verbatim quote (cut at :data:`QUOTE_LIMIT` characters), and a
kind. ``supersede`` is cancellation and replacement language, ``revision``
is addendum and change language; a line carrying both is a ``supersede``.
Repeated lines inside one file appear once, a line seen in two files
appears twice, ``supersede`` always sorts first, and the list is capped
(:data:`DEFAULT_LIMIT`).

:func:`render_digest` turns the signals into a neutral notice: a heading
that asks the model to verify the governing documents before relying on
any file, then one ``[kind] path:line: quote`` line per signal. It is a
quoted alert, never a judgment — nothing is deleted, no source is
excluded, and the pipeline only prepends the rendered text to the
planner's and the worker's message. ``SPARK_INPUT_DIGEST=0`` turns the
whole pass off (:func:`enabled`).
"""

import os
import re

# Cancellation and replacement language — the kind that voids a document.
SUPERSEDE_RE = re.compile(
    r"supersed|obsolete|void|cancelled|replaced by|not for construction"
    r"|ملغى|مستبدل",
    re.I,
)
# Change language — the kind that amends a governing document. RFI keeps
# word boundaries so common substrings (farfield, RFID) never fire; every
# other pattern is the plain professional vocabulary, as before.
REVISION_RE = re.compile(
    r"addendum|revision|\bRFI\b|record set|تعديل|إصدار",
    re.I,
)

# A quoted line is cut at this many characters.
QUOTE_LIMIT = 200

# Default cap on the number of signals returned.
DEFAULT_LIMIT = 40


class Signal:
    """One quoted status line found in an extracted input text.

    Attributes:
      path: The file the line was quoted from.
      line_no: The 1-based line number within that file's text.
      quote: The quoted line, stripped and cut at 200 characters.
      kind: ``"supersede"`` or ``"revision"``.
    """

    def __init__(self, path, line_no, quote, kind):
        self.path = path
        self.line_no = line_no
        self.quote = quote
        self.kind = kind


def enabled():
    """Whether the input digest runs (default on; ``SPARK_INPUT_DIGEST=0`` off)."""
    return os.environ.get("SPARK_INPUT_DIGEST", "1") not in (
        "", "0", "false", "no")


def _kind(line):
    """Returns the signal kind for `line`, or ``None`` when it matches nothing.

    Args:
      line: One line of extracted text.

    Returns:
      ``"supersede"`` (checked first — a line carrying both languages is
      a cancellation), ``"revision"``, or ``None``.
    """
    if SUPERSEDE_RE.search(line):
        return "supersede"
    if REVISION_RE.search(line):
        return "revision"
    return None


def scan_inputs(items, limit=DEFAULT_LIMIT):
    """Scans extracted input texts for status lines worth quoting back.

    Args:
      items: ``(path, text)`` pairs — the texts the discovery stage
        already extracted. No file is read here.
      limit: Maximum signals returned, applied after the supersede-first
        ordering so cancellations survive the cap.

    Returns:
      A list of :class:`Signal`: every ``supersede`` signal first, then
      every ``revision`` signal, each group in scan order (file order,
      then line order); repeated quotes inside one file appear once; the
      list is capped at `limit`.
    """
    found = []
    seen = {}
    for path, text in items:
        taken = seen.setdefault(str(path), set())
        for line_no, line in enumerate(str(text or "").splitlines(), 1):
            kind = _kind(line)
            if kind is None:
                continue
            quote = line.strip()[:QUOTE_LIMIT]
            if not quote or quote in taken:
                continue
            taken.add(quote)
            found.append(Signal(str(path), line_no, quote, kind))
    supersede = [s for s in found if s.kind == "supersede"]
    revision = [s for s in found if s.kind == "revision"]
    return (supersede + revision)[:limit]


def render_digest(signals):
    """Renders scanned signals as the neutral notice the roles receive.

    Args:
      signals: The :class:`Signal` list from :func:`scan_inputs`.

    Returns:
      The notice text — a heading that asks the model to verify the
      governing documents before relying on any file, then one
      ``[kind] path:line: quote`` line per signal — or ``""`` when
      there is nothing to quote, so callers inject nothing at all.
    """
    if not signals:
        return ""
    lines = [
        "## Input status notices",
        "",
        "Lines quoted below from the extracted input text mention a"
        " document that is superseded, cancelled, or revised. They are"
        " quoted status text only: verify the governing documents before"
        " relying on any file.",
    ]
    for s in signals:
        lines.append(f"[{s.kind}] {s.path}:{s.line_no}: {s.quote}")
    return "\n".join(lines)
