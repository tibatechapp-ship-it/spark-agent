"""Guards for the generated README banner (``docs/assets/hero.svg``).

The banner is embedded by GitHub as an image, so its motion must be pure
SVG (no scripts), every chip on its belt must be something the harness or
the benchmark really has, and the committed file must be what
``scripts/make_hero.py`` produces.
"""

import importlib.util
import json
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "docs" / "assets" / "hero.svg"
NS = "{http://www.w3.org/2000/svg}"


def _generator():
    spec = importlib.util.spec_from_file_location(
        "make_hero", ROOT / "scripts" / "make_hero.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hero_is_well_formed_animated_and_script_free():
    root = ET.parse(HERO).getroot()

    assert root.tag == NS + "svg"
    assert root.get("viewBox") == "0 0 1280 420"
    assert not root.findall(".//" + NS + "script")
    animated = {element.get("attributeName") for element in root.iter()
                if element.tag in (NS + "animate", NS + "animateTransform")}
    assert "transform" in animated  # the belt scrolls
    assert "stroke-dashoffset" in animated  # the pipeline pulse travels
    assert "opacity" in animated  # stages light up as the pulse passes
    assert HERO.stat().st_size < 60_000


def test_belt_chips_are_real():
    module = _generator()
    texts = [text for text, _ in module.BELT]
    assert len(texts) == len(set(texts)), "chips repeat inside one belt copy"

    # Benchmark chips name domains of the 29 official dev-set tasks.
    manifest = json.loads(
        (ROOT / "scripts" / "ple_29_tasks_manifest.json").read_text(encoding="utf-8"))
    task_ids = " ".join(task["id"] for task in manifest["tasks"])
    assert len(manifest["tasks"]) == 29 and "29 OFFICIAL TASKS" in texts
    for keyword in ("mep-routing", "fire-", "frame", "diaphragm", "foundation",
                    "footing", "mv-conveyance", "lv-cable", "heat-rejection",
                    "site-model", "spillway", "estimate", "solar",
                    "permission-to-operate"):
        assert keyword in task_ids, f"no official task backs '{keyword}'"

    # Capability chips name modules or design principles that exist.
    for name in ("engverify.py", "units.py", "ledger.py", "vision.py",
                 "checkpoint.py", "scaffold.py"):
        assert (ROOT / "spark" / name).is_file(), name


def test_hero_matches_its_generator(tmp_path):
    module = _generator()
    out = tmp_path / "hero.svg"
    module.OUT = out
    module.main()
    assert out.read_bytes() == HERO.read_bytes(), (
        "docs/assets/hero.svg was edited by hand; run scripts/make_hero.py"
    )
