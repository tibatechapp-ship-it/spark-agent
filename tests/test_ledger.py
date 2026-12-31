"""FactLedger tests: quantity-aware conflicts, bounds, serialization."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark.ledger import (  # pylint: disable=wrong-import-position
    Evidence,
    FactLedger,
)


def test_sourceless_facts_rejected():
    ledger = FactLedger()
    for bad in ("", None):
        with pytest.raises(ValueError):
            ledger.add("1", bad)
    with pytest.raises(ValueError):
        FactLedger.from_dict({"facts": [{"value": "1", "source_path": ""}]})
    with pytest.raises(ValueError):
        FactLedger.from_dict({"facts": [{"source_path": "a.md"}]})  # no value


def test_evidence_constructor_contract():
    ev = Evidence("42", "a.md", "B7", "kW", "electrical", 123.0)
    assert (ev.value, ev.source_path, ev.detail, ev.unit, ev.discipline,
            ev.recorded_at) == ("42", "a.md", "B7", "kW", "electrical", 123.0)
    assert ev.quantity is None


def test_conflict_on_same_source_and_detail():
    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", unit="kW", discipline="electrical")
    ledger.add("42", "loads.xlsx", "B7", unit="kW")
    ledger.add("45", "loads.xlsx", "B7", unit="kW")
    conflicts = ledger.conflicts()
    assert len(conflicts) == 1
    assert conflicts[0][0].value == "42" and conflicts[0][1].value == "45"


def test_unit_is_not_part_of_the_quantity_key():
    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", unit="kW")
    ledger.add("45", "loads.xlsx", "B7", unit="kVA")
    assert len(ledger.conflicts()) == 1


def test_quantity_key_catches_cross_source_conflicts():
    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", quantity="feeder_load_kw")
    ledger.add("45", "panel-schedule.pdf", "page 3", quantity="feeder_load_kw")
    conflicts = ledger.conflicts()
    assert len(conflicts) == 1
    assert {conflicts[0][0].source_path, conflicts[0][1].source_path} == {
        "loads.xlsx", "panel-schedule.pdf"}


def test_quantity_key_same_value_no_conflict():
    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", quantity="feeder_load_kw")
    ledger.add("42", "panel-schedule.pdf", "page 3", quantity="feeder_load_kw")
    assert ledger.conflicts() == []


def test_quantity_key_whitespace_normalized():
    ledger = FactLedger()
    ledger.add("42", "a.md", quantity=" feeder_load ")
    ledger.add("45", "b.md", quantity="feeder_load")
    assert len(ledger.conflicts()) == 1


def test_different_sources_are_different_quantities():
    ledger = FactLedger()
    ledger.add("42", "a.md", "p1")
    ledger.add("45", "b.md", "p1")
    assert ledger.conflicts() == []


def test_numeric_spellings_are_one_value():
    ledger = FactLedger()
    ledger.add("42", "a.md", "1", quantity="load")
    ledger.add("42.0", "b.md", "2", quantity="load")
    ledger.add("4.2e1", "c.md", "3", quantity="load")
    assert ledger.conflicts() == []
    ledger.add("45", "d.md", "4", quantity="load")
    assert len(ledger.conflicts()) == 1


def test_conflict_pairs_per_distinct_value():
    ledger = FactLedger()
    for value in ("42", "45", "44", "45", "42.0"):
        ledger.add(value, "s.md", "B7")
    pairs = ledger.conflicts()
    assert len(pairs) == 2  # the first value against "45" and against "44"
    assert pairs[0][0].value == "42" and pairs[0][1].value == "45"
    assert pairs[1][0].value == "42" and pairs[1][1].value == "44"


def test_all_returns_a_copy_oldest_first():
    ledger = FactLedger()
    ledger.add("1", "a.md")
    ledger.add("2", "b.md")
    items = ledger.all()
    assert [i.value for i in items] == ["1", "2"]
    items.clear()
    assert len(ledger.all()) == 2


def test_roundtrip_preserves_facts_and_conflicts():
    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", unit="kW", discipline="electrical",
               quantity="feeder_load_kw")
    ledger.add("45", "panel.pdf", "p.3", quantity="feeder_load_kw")
    ledger.add("note", "memo.txt")
    data = ledger.to_dict()
    restored = FactLedger.from_dict(data)
    assert restored.to_dict() == data
    assert [e.value for e in restored.all()] == ["42", "45", "note"]
    assert restored.all()[0].quantity == "feeder_load_kw"
    assert restored.all()[0].recorded_at == ledger.all()[0].recorded_at
    assert len(restored.conflicts()) == 1


def test_from_dict_accepts_bare_list_and_empty():
    ledger = FactLedger.from_dict([{"value": "1", "source_path": "a.md"}])
    assert len(ledger.all()) == 1
    assert FactLedger.from_dict(None).all() == []
    assert FactLedger.from_dict({}).all() == []


def test_render_empty_and_capped():
    assert FactLedger().render() == ""
    ledger = FactLedger()
    for i in range(3):
        ledger.add(f"v{i}", "src.md", f"p{i}")
    out = ledger.render(limit=2)
    assert out.splitlines()[0] == "| value | unit | source | detail |"
    assert "v0" in out and "v1" in out and "v2" not in out
    assert "1 more fact not shown" in out
    assert ledger.render(limit=0) == ""


def test_size_cap_evicts_oldest():
    ledger = FactLedger(max_items=3)
    for i in range(5):
        ledger.add(str(i), f"src{i}.md")
    items = ledger.all()
    assert len(items) == 3
    assert [i.value for i in items] == ["2", "3", "4"]
    with pytest.raises(ValueError):
        FactLedger(max_items=0)


def test_from_dict_is_bounded():
    data = {
        "max_items": 2,
        "facts": [{"value": str(i), "source_path": f"s{i}"} for i in range(5)],
    }
    ledger = FactLedger.from_dict(data)
    assert [e.value for e in ledger.all()] == ["3", "4"]


def test_unit_aware_conflicts_normalize_compatible_units():
    ledger = FactLedger()
    ledger.add("1000", "a.xlsx", "B2", unit="W", quantity="power")
    ledger.add("1", "b.pdf", "p.1", unit="kW", quantity="power")
    assert ledger.conflicts() == []

    ledger2 = FactLedger()
    ledger2.add("10", "a.md", "s1", unit="m", quantity="span")
    ledger2.add("10", "b.md", "s2", unit="ft", quantity="span")
    assert len(ledger2.conflicts()) == 1


def test_unit_aware_conflicts_tolerate_rounding_but_catch_real_drift():
    rounded = FactLedger()
    rounded.add("10", "a.md", "s1", unit="m", quantity="span")
    rounded.add("32.8084", "b.md", "s2", unit="ft", quantity="span")
    assert rounded.conflicts() == []

    drift = FactLedger()
    drift.add("10", "a.md", "s1", unit="m", quantity="span")
    drift.add("10.01", "b.md", "s2", unit="m", quantity="span")
    assert len(drift.conflicts()) == 1

    dim_mismatch = FactLedger()
    dim_mismatch.add("10", "a.md", "s1", unit="m", quantity="span")
    dim_mismatch.add("10", "b.md", "s2", unit="kg", quantity="span")
    assert len(dim_mismatch.conflicts()) == 1
