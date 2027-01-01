"""Tests for spark.disciplines: weighted detection and guidance packs."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark.disciplines import (  # pylint: disable=g-import-not-at-top
    DISCIPLINES,
    detect,
    guidance_for,
)

CASES = (
    # (instruction, expected discipline)
    # Electrical.
    ("Size the feeder cable and check voltage drop", "electrical"),
    ("Aggregate the panel loads per NEC 220 demand factors", "electrical"),
    (
        "Write the supplemental interconnection review memo for a solar"
        " application on a distribution feeder",
        "electrical",
    ),
    ("Check ampacity and conduit derating for the duct bank", "electrical"),
    (
        "Produce a conveyance study and cost workbook for seven 13.8 kV"
        " medium-voltage distribution circuits",
        "electrical",
    ),
    ("Prepare the single-line diagram for the switchgear", "electrical"),
    ("Advise whether permission to operate can issue for a PV site",
     "electrical"),
    # Structural.
    ("Check the seismic diaphragm shear capacity", "structural"),
    (
        "Calculate wind roof-diaphragm shears and shear-wall loads for a"
        " single-story data hall",
        "structural",
    ),
    ("Design the steel roof deck for gravity and lateral loads", "structural"),
    ("Verify the moment frame against the AISC load combinations",
     "structural"),
    ("Check beam deflection and column axial capacity", "structural"),
    # Civil.
    ("Grade the site and design the drainage", "civil"),
    ("Verify the long-term settlement of the spread footings on clay",
     "civil"),
    ("Check the emergency spillway capacity of the stormwater basin", "civil"),
    ("Decide whether the fill compaction meets the earthwork specification",
     "civil"),
    ("Audit a section of the engineer's estimate against the plans", "civil"),
    ("Prepare a construction method package for the frame extension over an"
     " occupied floor", "civil"),
    # Mechanical.
    ("Cooling tower heat rejection and pump flow", "mechanical"),
    ("Balance the heat load: Q equals mass flow times cp times delta T",
     "mechanical"),
    ("Create the cleaning, flushing, and passivation plan for the process"
     " cooling-water system", "mechanical"),
    ("Document the mesh-resolution basis of the large-eddy fire simulation",
     "mechanical"),
    ("Route the cable tray, busway, and chilled-water piping clash-free",
     "mechanical"),
    # Nothing distinctive.
    ("Write a memo about nothing in particular", "general"),
    ("", "general"),
    ("Summarize the meeting notes", "general"),
)


def test_detect_representative_instructions():
    for instruction, expected in CASES:
        assert detect(instruction) == expected, instruction


def test_detect_baseline_smoke_cases_hold():
    # These exact expectations are also asserted in test_smoke.py; keep them.
    assert detect("Size the feeder cable and check voltage drop") == "electrical"
    assert detect("Check the seismic diaphragm shear capacity") == "structural"
    assert detect("Grade the site and design the drainage") == "civil"
    assert detect("Cooling tower heat rejection and pump flow") == "mechanical"
    assert detect("Write a memo about nothing in particular") == "general"


def test_detect_short_terms_respect_word_boundaries():
    # "duct" must not fire inside "product"; "load" must not fire inside
    # "download"; a bare "less" must not fire the dropped "les" signal.
    assert detect("the product list and inventory") == "general"
    assert detect("download the archive") == "general"
    assert detect("settlement of no less than two inches") == "civil"
    assert detect("the duct tape and the fans") == "mechanical"


def test_detect_hyphenated_phrase_terms():
    # Phrase signals match their hyphenated spellings too.
    assert detect("chilled-water piping replacement") == "mechanical"
    assert detect("medium-voltage switching") == "electrical"


def test_detect_uses_paths_as_signal():
    assert detect("Issue the drawing revision",
                  ("dc_structural__eor/drawing.pdf",)) == "structural"
    assert detect("Complete the takeoff", ("mep_routing/plans.pdf",)) \
            == "mechanical"


def test_detect_return_domain():
    assert set(DISCIPLINES) == {
        "civil", "structural", "electrical", "mechanical", "coding",
        "research"
    }
    for instruction, _ in CASES:
        assert detect(instruction) in DISCIPLINES + ("general",)


def test_guidance_for_matches_detect():
    for instruction, expected in CASES:
        if expected in DISCIPLINES:
            assert guidance_for(instruction), instruction
        else:
            assert guidance_for(instruction) == "", instruction


def test_guidance_packs_are_compact_and_substantive():
    expectations = {
        "civil": ("Terzaghi", "Manning", "qult", "kN/m³"),
        "structural": ("ASCE 7", "AISC", "L/360", "kN"),
        "electrical": ("215.2", "310.15", "R·cosφ+X·sinφ", "kVA"),
        "mechanical": ("cp", "ASHRAE", "D*", "kW"),
    }
    for discipline, keys in expectations.items():
        pack = guidance_for(_probe_instruction(discipline))
        words = len(pack.split())
        assert 60 <= words <= 120, (discipline, words)
        for key in keys:
            assert key in pack, (discipline, key)
        assert "exact requested path" in pack, discipline
        assert "Safety-critical" in pack, discipline


def _probe_instruction(discipline):
    """Returns one instruction that detects as `discipline`."""
    probes = {
        "civil": "check the settlement and bearing capacity",
        "structural": "check the diaphragm and shear wall capacity",
        "electrical": "check the feeder voltage drop and ampacity",
        "mechanical": "check the chiller cooling load and pump head",
    }
    assert detect(probes[discipline]) == discipline
    return probes[discipline]


def test_prompt_and_guidance_include_clash_tool_and_unit_labels():
    from spark import disciplines, prompts

    assert "check_aabb_clash" in prompts.WORKER
    civil = disciplines.guidance_for("drainage channel sizing")
    assert "1/n" in civil and "US customary" in civil
    elec = disciplines.guidance_for("feeder voltage drop sizing")
    assert "X·sinφ" in elec


def test_detect_arabic_with_diacritics_and_no_false_positive():
    assert detect("تحقّق من التبريد والمضخات") == "mechanical"
    assert detect("حساب هبوط الجهد والتيار في الكابلات") == "electrical"
    assert detect("تصميم جدار قص خرساني وتحقق من الانبعاج") == "structural"
    assert detect("دراسة التربة وتصريف مياه الأمطار") == "civil"
    assert detect("اكتب ملخص الاجتماع فقط") == "general"
    assert detect("سداد الفواتير الشهرية") == "general"
