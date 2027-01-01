"""Indentation style guard: first-party Python is PEP 8 four-space.

A line is a *code* line when it starts outside any open bracket and is
not the interior of a multi-line string; those must never indent by
exactly two spaces (the old Google-style convention this repository
mixed in). Bracket-continuation lines are exempt: their indentation is
alignment, not block structure, and module-level literals keep their
own layout. Leading tabs are rejected outright.
"""

import glob
import io
import os
import tokenize

BRACKETS_OPEN, BRACKETS_CLOSE = "([{", ")]}"


def _first_party_files():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for pattern in ("spark/*.py", "tests/*.py", "scripts/*.py", "serve.py", "harness.py"):
        yield from sorted(glob.glob(os.path.join(root, pattern)))


def _code_line_violations(src):
    """Yields (line_no, text) for code lines indented by exactly 2 spaces."""
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    interior = set()
    for t in toks:
        if t.end[0] > t.start[0]:
            interior.update(range(t.start[0], t.end[0]))
    in_bracket, stack, prev, violations = {}, [], None, []
    for t in toks:
        row0 = t.start[0] - 1
        if row0 != prev:
            in_bracket[row0] = bool(stack)
            prev = row0
        if t.type == tokenize.OP and t.string in BRACKETS_OPEN:
            stack.append(row0)
        elif t.type == tokenize.OP and t.string in BRACKETS_CLOSE:
            if stack:
                stack.pop()
    for i, line in enumerate(src.splitlines()):
        stripped = line.lstrip()
        if not stripped or i in interior:
            continue
        indent = line[: len(line) - len(stripped)]
        if "\t" in indent:
            violations.append((i + 1, "tab indent: " + stripped[:50]))
        elif len(indent) == 2 and not in_bracket.get(i):
            violations.append((i + 1, "2-space code indent: " + stripped[:50]))
    return violations


def test_no_two_space_code_indent_anywhere():
    failures = []
    for path in _first_party_files():
        with open(path, encoding="utf-8") as handle:
            failures += [f"{os.path.basename(path)}:{n}: {text}" for
                         n, text in _code_line_violations(handle.read())]
    assert not failures, "PEP 8 four-space violations:\n" + "\n".join(
        failures[:20])
