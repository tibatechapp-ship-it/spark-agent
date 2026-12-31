"""Dimensional analysis and unit conversion (stdlib only, offline).

Quantities are expressed in SI base dimensions as exponent tuples over
``(length, mass, time, current)``. :func:`parse_unit` factors a unit
expression such as ``"kN/m"``, ``"N/mm^2"``, or ``"ohm/km"`` into a
multiplier to SI and its dimension; :func:`to_si` / :func:`from_si` convert
values; :func:`dim_ok` compares dimensions; :func:`clean_unit` repairs
common spellings (``"KN/M"``, unicode superscripts ``"²"``, the dot
separator ``"·"``) before parsing.

Adapted from a contributed unit engine; every formula here is covered by
tests in ``tests/test_units.py`` with hand-checked values.
"""

import re


class UnitError(ValueError):
    """Raised for an unknown unit or a malformed unit expression."""


ZERO = (0.0, 0.0, 0.0, 0.0)  # exponents of (L, M, T, A)
BASE = {
    "": (1.0, ZERO), "1": (1.0, ZERO), "-": (1.0, ZERO),
    "%": (1e-2, ZERO),
    "m": (1.0, (1, 0, 0, 0)), "mm": (1e-3, (1, 0, 0, 0)),
    "cm": (1e-2, (1, 0, 0, 0)), "km": (1e3, (1, 0, 0, 0)),
    "in": (0.0254, (1, 0, 0, 0)), "ft": (0.3048, (1, 0, 0, 0)),
    "s": (1.0, (0, 0, 1, 0)), "min": (60.0, (0, 0, 1, 0)),
    "h": (3600.0, (0, 0, 1, 0)),
    "kg": (1.0, (0, 1, 0, 0)), "g": (1e-3, (0, 1, 0, 0)),
    "t": (1e3, (0, 1, 0, 0)),
    "N": (1.0, (1, 1, -2, 0)), "kN": (1e3, (1, 1, -2, 0)),
    "MN": (1e6, (1, 1, -2, 0)),
    "Pa": (1.0, (-1, 1, -2, 0)), "kPa": (1e3, (-1, 1, -2, 0)),
    "MPa": (1e6, (-1, 1, -2, 0)), "GPa": (1e9, (-1, 1, -2, 0)),
    "W": (1.0, (2, 1, -3, 0)), "kW": (1e3, (2, 1, -3, 0)),
    "MW": (1e6, (2, 1, -3, 0)),
    "J": (1.0, (2, 1, -2, 0)), "kJ": (1e3, (2, 1, -2, 0)),
    "A": (1.0, (0, 0, 0, 1)),
    "V": (1.0, (2, 1, -3, -1)), "kV": (1e3, (2, 1, -3, -1)),
    "ohm": (1.0, (2, 1, -3, -2)), "Ω": (1.0, (2, 1, -3, -2)),
    "L": (1e-3, (3, 0, 0, 0)), "l": (1e-3, (3, 0, 0, 0)),
    "cP": (1e-3, (-1, 1, -1, 0)),
}
_CI = {k.casefold(): v for k, v in BASE.items()}
_TOK = re.compile(r"([A-Za-zΩ%]+|1)(?:\^(-?\d+(?:\.\d+)?))?")


def _lookup(name):
    """Returns the ``(factor, dimension)`` of a unit name, case-insensitively.

  Args:
    name: Unit token (e.g. ``"kN"`` or ``"KN"``).

  Returns:
    The ``(factor, dimension)`` tuple.

  Raises:
    UnitError: If the name is unknown.
  """
    if name in BASE:
        return BASE[name]
    if name.casefold() in _CI:
        return _CI[name.casefold()]
    raise UnitError("unknown unit: " + name)


def parse_unit(unit):
    """Factors a unit expression into a multiplier to SI and its dimension.

  Accepts products with ``*``, one division ``/``, and exponents with
  ``^`` (e.g. ``"kg/m^3"``, ``"N/mm^2"``, ``"ohm/km"``).

  Args:
    unit: Unit expression string ("" or "1" for dimensionless).

  Returns:
    A ``(factor, dimension)`` tuple: ``value_si = value * factor``.

  Raises:
    UnitError: On an unknown unit or malformed expression.
  """
    u = unit.strip()
    if u in BASE:
        return BASE[u]
    parts = u.split("/")
    if len(parts) > 2:
        raise UnitError("bad unit expression: " + unit)
    factor, dim = 1.0, [0.0] * 4
    sides = ((parts[0], 1.0), (parts[1] if len(parts) == 2 else "", -1.0))
    for side, sign in sides:
        if side == "":
            continue
        for tok in side.split("*"):
            m = _TOK.fullmatch(tok.strip())
            if not m:
                raise UnitError("bad unit token: " + tok)
            name, exp = m.group(1), float(m.group(2) or 1.0)
            f, d = _lookup(name)
            factor *= f ** (sign * exp)
            for i in range(4):
                dim[i] += sign * exp * d[i]
    return factor, tuple(dim)


def to_si(value, unit):
    """Converts `value` in `unit` to SI.

  Args:
    value: Numeric value.
    unit: Unit expression string.

  Returns:
    A ``(value_si, dimension)`` tuple.
  """
    f, d = parse_unit(unit)
    return float(value) * f, d


def from_si(value, unit):
    """Converts an SI `value` into `unit`.

  Args:
    value: Numeric value in SI.
    unit: Unit expression string.

  Returns:
    A ``(value_in_unit, dimension)`` tuple.
  """
    f, d = parse_unit(unit)
    return float(value) / f, d


def dim_ok(got, expected):
    """Whether two dimension tuples agree.

  Args:
    got: Dimension tuple to check.
    expected: Dimension tuple expected.

  Returns:
    True when the tuples match within floating-point tolerance.
  """
    return all(abs(a - b) < 1e-9 for a, b in zip(got, expected))


def clean_unit(u):
    """Repairs common unit spellings before parsing.

  Normalizes unicode superscripts (``"²"`` to ``"^2"``), ``"**"`` to
  ``"^"``, and the dot separator ``"·"`` to ``"*"``, and strips spaces;
  case errors are handled by :func:`_lookup` itself.

  Args:
    u: Unit string as written by a model or a file.

  Returns:
    The cleaned unit string.
  """
    return (u.replace("²", "^2").replace("³", "^3").replace("⁴", "^4")
             .replace("**", "^").replace("·", "*").replace(" ", ""))
