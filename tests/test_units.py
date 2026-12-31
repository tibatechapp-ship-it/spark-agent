"""Unit-system tests: parsing, conversion, dimensions, and repairs.

Golden values hand-checked (e.g. 10 kN/m = 10 000 N/m; 200 000 N/mm^2
= 2e11 Pa).
"""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark.units import (  # pylint: disable=wrong-import-position
    UnitError,
    clean_unit,
    dim_ok,
    from_si,
    parse_unit,
    to_si,
)


def test_kn_per_m():
    value, dim = to_si(10, "kN/m")
    assert math.isclose(value, 10000.0)
    assert dim_ok(dim, (0, 1, -2, 0))


def test_n_per_mm2():
    value, dim = to_si(200000, "N/mm^2")
    assert math.isclose(value, 2e11)
    assert dim_ok(dim, (-1, 1, -2, 0))


def test_case_alias():
    assert math.isclose(to_si(10, "KN/M")[0], 10000.0)


def test_mm4():
    assert math.isclose(to_si(1, "mm^4")[0], 1e-12)


def test_ohm_per_km():
    value, dim = to_si(0.32, "ohm/km")
    assert math.isclose(value, 0.32 / 1000.0)
    assert dim_ok(dim, (1, 1, -3, -2))


def test_percent_and_slope():
    assert math.isclose(to_si(5, "%")[0], 0.05)
    assert math.isclose(to_si(1, "m/km")[0], 0.001)


def test_unknown_unit_raises():
    with pytest.raises(UnitError):
        to_si(1, "furlong")


def test_bad_expression_raises():
    with pytest.raises(UnitError):
        parse_unit("a/b/c")


def test_clean_unit_repairs():
    assert clean_unit("N/mm²") == "N/mm^2"
    assert clean_unit("kg·m") == "kg*m"
    assert clean_unit("m**3") == "m^3"


def test_from_si_round_trip():
    value, _ = from_si(45000.0, "kN*m")
    assert math.isclose(value, 45.0)
    back, _ = to_si(value, "kN*m")
    assert math.isclose(back, 45000.0)
