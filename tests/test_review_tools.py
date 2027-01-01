"""Regression tests for deliverable checks, gates, solvers, and tools."""

import io
import json
import math
import zipfile

import pytest
from conftest import FakeSession

import taskbridge
from spark import disciplines, engineering, engverify, gates, tools, verify


def _put(root, rel, data="done\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)
    return str(path)


def _zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- verify
async def test_doubled_root_and_other_root(tmp_path):
    root = tmp_path / "proj"
    _put(root, "output/a.md")
    _put(tmp_path, "output/b.md")
    instr = f"You are working in `{root}`. Write `output/a.md`."
    sess = FakeSession(workdir=tmp_path)
    plan = "Write proj/output/a.md and output/b.md"
    assert await verify.verify_deliverables(sess, plan, "", instruction=instr) == []
    problems = await verify.verify_deliverables(
        sess, "Write proj/output/c.md", "", instruction=instr)
    assert f"missing: {root}/output/c.md" in problems


async def test_known_spaced_name_and_basename_fallback(tmp_path):
    _put(tmp_path, "output/final report.md")
    _put(tmp_path, "output/calc.md")
    sess = FakeSession(workdir=tmp_path)
    instr = "Write output/main.md"
    _put(tmp_path, "output/main.md")
    plan = "Write output/final report.md and out/calc.md"
    assert await verify.verify_deliverables(sess, plan, "", instruction=instr) == []
    # The located file is the one actually checked.
    _put(tmp_path, "output/calc.md", "TODO\n")
    problems = await verify.verify_deliverables(sess, plan, "", instruction=instr)
    assert len(problems) == 1 and "output/calc.md" in problems[0]


async def test_preexisting_inputs_are_skipped(tmp_path, monkeypatch):
    _put(tmp_path, "output/main.md")
    _put(tmp_path, "task.md", "TODO\n")
    _put(tmp_path, "docs/spec.md", "TODO\n")
    sess = FakeSession(workdir=tmp_path)
    instr = "Write output/main.md"
    assert await verify.verify_deliverables(
        sess, "task.md then output/main.md", "", instruction=instr) == []
    # ctime cannot be backdated, so pretend the work starts in the future.
    monkeypatch.setattr(verify, "_work_age", lambda *_: -100.0)
    plan = "docs/spec.md then output/main.md"
    assert await verify.verify_deliverables(
        sess, plan, "", instruction=instr, state={"solves": []}) == []
    state = {"solves": [], "files": {"docs/spec.md"}}
    problems = await verify.verify_deliverables(sess, plan, "", instruction=instr, state=state)
    assert any("spec.md" in p for p in problems + state.get("advisories", []))


async def test_optional_and_stray_missing_paths(tmp_path):
    _put(tmp_path, "output/main.md")
    sess = FakeSession(workdir=tmp_path)
    instr = "Write output/main.md\n\n2. Log (optional side file)\nWrite output/log.json."
    plan = "Write output/main.md, output/log.json and scratch/helper.py"
    assert await verify.verify_deliverables(sess, plan, "", instruction=instr) == []
    assert await verify.verify_deliverables(sess, "helper.py", "", instruction=instr) == []
    problems = await verify.verify_deliverables(
        sess, "Write submission/x.md", "", instruction=instr)
    assert any(p.startswith("missing:") and p.endswith("submission/x.md") for p in problems)


async def test_missing_instruction_file_still_reported(tmp_path):
    sess = FakeSession(workdir=tmp_path)
    problems = await verify.verify_deliverables(
        sess, "helper.py", "", instruction="Write report.md")
    assert len(problems) == 1 and "report.md" in problems[0]


async def test_zip_members_count_as_cited_files(tmp_path):
    _put(tmp_path, "output/sub.zip", _zip({"inner/counts.csv": "a\n1\n"}))
    _put(tmp_path, "output/memo.md", "See counts.csv for details.\n")
    sess = FakeSession(workdir=tmp_path)
    problems = await verify.verify_deliverables(
        sess, "Write output/sub.zip and output/memo.md", "",
        instruction="Cite sources. Write output/sub.zip and output/memo.md",
        state={"solves": []})
    assert problems == []


_NUMBERS = "The demand is 1250 against a capacity of 2100 for the table. " * 40


def test_unit_check_scope_and_named_units():
    instr = "Calculate the load"
    for ext in ("md", "txt", "html"):
        assert verify.content_gap_problems(_NUMBERS, f"r.{ext}", instr)
    for ext in ("csv", "json", "py", "xml", "yaml"):
        assert verify.content_gap_problems(_NUMBERS, f"r.{ext}", instr) == []
    for header in ("| depth_mm |", "| Pressure (kPa) |", "| Moment [kN·m] |"):
        assert verify.content_gap_problems(header + _NUMBERS, "r.md", instr) == []
    assert verify.content_gap_problems("Option (a) " + _NUMBERS, "r.md", instr)


# ---------------------------------------------------------------- solvers
def _box(name, x0, x1):
    return {"name": name, "x0": x0, "y0": 0, "z0": 0, "x1": x1, "y1": 1, "z1": 1}


def test_aabb_tolerance():
    a = _box("a", 0, 1)
    assert engineering.aabb_clash_check([a, _box("b", 1, 2)])["ok"]
    assert engineering.aabb_clash_check([a, _box("b", 0.9995, 2)])["ok"]
    assert engineering.aabb_clash_check([a, _box("b", 0.9, 2)])["clashes"][0]["kind"] == "hard_clash"
    assert engineering.aabb_clash_check([a, _box("b", 0.9, 2)], tolerance=0.2)["ok"]
    touching = engineering.aabb_clash_check([a, _box("b", 1, 2)], min_clearance=0.1)
    assert touching["clashes"][0]["kind"] == "clearance_violation"
    with pytest.raises(engineering.EngineeringError):
        engineering.aabb_clash_check([a], tolerance=-1)


@pytest.mark.parametrize("flow", [1.2, 0.005])
def test_duct_uses_equivalent_velocity(flow):
    p = {"a": 0.8, "b": 0.3, "L": 30.0, "Q": flow, "rho": 1.2, "mu": 1.8e-5, "eps": 0.00015}
    out = engineering.duct_friction_loss(**p)
    de = out["D_eq"]
    v_eq = flow / (math.pi * de ** 2 / 4)
    assert out["v"] == pytest.approx(flow / 0.24)
    assert out["Re"] == pytest.approx(1.2 * v_eq * de / 1.8e-5)
    assert out["dP"] == pytest.approx(out["f"] * (30 / de) * 1.2 * v_eq ** 2 / 2)
    checks, ok = engverify.verify("duct_friction_loss", p, out)
    assert ok, checks


# ---------------------------------------------------------------- tools
async def _call(sess, name, args, state=None):
    return await tools.run_tool(sess, {"name": name, "arguments": json.dumps(args)}, state=state)


async def test_aabb_tool_tolerance():
    schema = next(t["function"] for t in tools.TOOLS if t["function"]["name"] == "check_aabb_clash")
    assert "tolerance" in schema["parameters"]["properties"]
    assert "tolerance" not in schema["parameters"]["required"]
    boxes = json.dumps([_box("a", 0, 1), _box("b", 0.9, 2)])
    out = await _call(None, "check_aabb_clash", {"boxes_json": boxes, "tolerance": 0.2})
    assert json.loads(out)["ok"]


async def test_report_units_parsing():
    base = {"problem": "hydrostatic_wall", "params": {"rho": 1000, "b": 4, "h": 2.5}}
    out = json.loads(await _call(None, "solve_engineering",
                                 {**base, "report_units": '{"F_total": "kN"}'}))
    assert out["answer_display"]["F_total"]["unit"] == "kN"
    for bad in ("kN", "[1]", ["kN"], 5):
        out = json.loads(await _call(None, "solve_engineering", {**base, "report_units": bad}))
        assert out["answer_display"] == {}


async def test_run_tool_catches_unexpected_errors():
    class Boom:
        def __init__(self, exc):
            self.exc = exc

        async def read_file(self, _path):
            raise self.exc

    out = await _call(Boom(RuntimeError("down")), "read_file", {"path": "x"})
    assert out.startswith("error:") and "down" in out
    with pytest.raises(taskbridge.Cancelled):
        await _call(Boom(taskbridge.Cancelled()), "read_file", {"path": "x"})


# ---------------------------------------------------------------- gates
def _solve(problem="beam_udl", **outputs):
    return {"problem": problem, "status": "verified", "outputs": outputs}


def test_value_gate_groups_solves():
    solves = [_solve(delta_max=0.010), _solve(delta_max=0.020)]
    assert gates.verified_value_gaps("Deflection: 20 mm", solves) == []
    assert len(gates.verified_value_gaps("Deflection: 50 mm", solves)) == 1


def test_value_gate_skips_dimensionless():
    assert gates.verified_value_gaps("Factor of safety: 300 %",
                                     [_solve("terzaghi_bearing", FS=2.0)]) == []


def test_value_gate_matching():
    flow = [_solve("weir_discharge", Q=1.0)]
    assert gates.verified_value_gaps("Overflow: 5 m3/s", flow) == []
    assert gates.verified_value_gaps("Flow: 5 m3/s", flow)
    react = [_solve(R_A=10000.0)]
    assert gates.verified_value_gaps("Reaction: 50 kN/m2", react) == []
    defl = [_solve(delta_max=0.010)]
    assert gates.verified_value_gaps("Deflection: 50 mm/s", defl) == []
    assert gates.verified_value_gaps("Plate 99 mm. Deflection: 10 mm, then 80 mm", defl) == []
    assert gates.verified_value_gaps("Plate 10 mm. Deflection: 80 mm", defl)


def _families(text):
    return " ".join(gates.standard_calc_gaps(text, []))


def test_calc_gate_signals():
    assert all(want for _, _, want in gates._FAMILY_SIGNALS)
    assert not _families("Check the weird flow")
    assert "weir_discharge" in _families("Find the weir flow")
    assert not _families("Use LRFD load combinations per ASCE 7.")
    assert not _families("Perform a hydrostatic test of the pipe and record the force.")
    assert not _families("Hydrostatic pressure in the tank is 3 bar; find the force.")
    assert "hydrostatic_wall" in _families("Find the hydrostatic force on the tank wall.")
    assert "column_buckling" in _families("Find the critical buckling load of the column.")


@pytest.mark.usefixtures('strict_gates')
async def test_repeated_calc_gap_sent_once(tmp_path):
    _put(tmp_path, "r.md")
    sess = FakeSession(workdir=tmp_path)
    instr = "Write r.md with the weir discharge."
    state = {"solves": [], "files": set(), "last_gaps": [], "fix_rounds": []}
    first = await verify.verify_deliverables(sess, "r.md", "", instruction=instr, state=state)
    assert any(g.startswith("standard-calc:") for g in first)
    state["last_gaps"] = first
    state["fix_rounds"].append({"disposition": "fix_dispatched"})
    assert await verify.verify_deliverables(sess, "r.md", "", instruction=instr, state=state) == []
    state["last_gaps"] = ["other"]
    assert await verify.verify_deliverables(sess, "r.md", "", instruction=instr, state=state) == []


# ---------------------------------------------------------------- disciplines
def test_discipline_role_and_repetition():
    text = ("You are the electrical estimator for a data hall. The MEP drawing set"
            " shows a duct smoke detector and the device schedule.")
    assert disciplines.detect(text) == "electrical"
    assert disciplines.detect("Work in `/fs/batch__electrical_task17__x`.") == "electrical"
    once = dict((d, s) for s, d in disciplines.ranked("feeder"))["electrical"]
    many = dict((d, s) for s, d in disciplines.ranked("feeder " * 50))["electrical"]
    assert once < many <= once + 2
    assert disciplines.ranked("mep") == [(1, "mechanical")]
