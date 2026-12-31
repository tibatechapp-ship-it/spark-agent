"""Engineering-tool tests: golden values, sabotage detection, and dispatch.

Golden values were hand-verified independently (M = wL²/8 = 45 kN·m;
Manning Q = 6.683 m³/s; three-phase S = √3·400·50 = 34 641 VA; pump
P = ρgQH/η = 14 014 W; Euler P = π²EI/L² = 10.31 MN). Sabotage tests
prove the independent verification catches corrupted results.
"""

import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark import agent, engineering, engverify, units  # pylint: disable=wrong-import-position
from spark.engineering import EngineeringError  # pylint: disable=wrong-import-position

GOLD = {
    "beam_udl": ({"w": 1e4, "L": 6.0, "E": 2e11, "I": 8.36e-5},
                 {"R_A": 30000.0, "R_B": 30000.0, "M_max": 45000.0,
                  "delta_max": 0.010092703349282297}),
    "column_buckling": ({"E": 2e11, "I": 8.36e-5, "L": 4.0, "K": 1.0},
                        {"P_cr": 10313736.59913838, "L_eff": 4.0}),
    "manning_channel": ({"b": 3.0, "y": 1.2, "n": 0.013, "S": 0.001},
                        {"Q": 6.68290020277471, "v": 1.8563611674374196,
                         "R_h": 0.6666666666666665,
                         "Fr": 0.5410499338492228}),
    "concrete_takeoff": ({"L": 10.0, "W": 8.0, "t": 0.25, "waste": 0.05},
                         {"V_wet": 21.0, "V_dry": 32.34,
                          "cement_kg": 6652.8,
                          "cement_bags_50kg": 134.0}),
    "three_phase_power": ({"V_LL": 400.0, "I": 50.0, "pf": 0.85},
                          {"P": 29444.863728670913,
                           "Q": 18248.28759089466,
                           "S": 34641.016151377546}),
    "voltage_drop": ({"V_LL": 400.0, "I": 50.0, "pf": 0.85, "L": 120.0,
                      "R_p": 0.00032, "X_p": 0.00008},
                     {"dV": 3.2646658201338794,
                      "drop_frac": 0.008161664550334699}),
    "pump_power": ({"Q": 0.05, "H": 20.0, "rho": 1000.0, "eta": 0.7},
                   {"P_hydraulic": 9810.0,
                    "P_shaft": 14014.285714285716}),
    "pipe_headloss": ({"D": 0.1, "L": 100.0, "Q": 0.02, "rho": 1000.0,
                       "mu": 0.001, "eps": 4.5e-5},
                      {"v": 2.546479089470325, "Re": 254647.90894703253,
                       "f": 0.018269236488115046,
                       "h_f": 6.0381183778759695}),
    "cantilever_udl": ({"w": 5000.0, "L": 3.0, "E": 2e11, "I": 1e-4},
                       {"R_fixed": 15000.0, "M_fixed": 22500.0,
                        "delta_free": 0.00253125}),
    "beam_point": ({"P": 10000.0, "L": 6.0, "E": 2e11, "I": 1e-4,
                    "a": 2.0},
                   {"R_A": 6666.666666666667, "R_B": 3333.3333333333335,
                    "M_max": 13333.333333333334,
                    "delta_load": 0.0017777777777777779}),
    "hydrostatic_wall": ({"rho": 1000.0, "b": 4.0, "h": 2.5},
                         {"F_total": 122625.0,
                          "y_cp": 1.6666666666666667,
                          "M_base": 102187.5}),
    "orifice_flow": ({"Cd": 0.62, "D": 0.05, "H": 2.0},
                     {"A": 0.001963495408493621,
                      "v_ideal": 6.26418390534633,
                      "Q": 0.007625811728386438,
                      "v_jet": 3.8837940213147246}),
    "feeder_losses": ({"I": 150.0, "L": 100.0, "R_p": 4e-4, "V_LL": 400.0,
                       "pf": 0.9},
                      {"P_loss": 2700.0, "P_delivered": 93530.74360871936,
                       "loss_frac": 0.02886751345948129}),
    "terzaghi_bearing": ({"c": 1e4, "q_sur": 2e4, "gamma": 18000.0,
                          "B": 2.0, "phi_deg": 30.0, "q_applied": 1.5e5},
                         {"N_c": 30.139627791519086,
                          "N_q": 18.401122218708668,
                          "N_gamma": 22.402486271104557,
                          "q_ult": 1072663.4751692463,
                          "q_net": 1052663.4751692463,
                          "FS": 7.151089834461642}),
    "consolidation_settlement": ({"Cc": 0.4, "e0": 0.9, "H": 4.0,
                                  "sigma0": 1e5, "d_sigma": 5e4},
                                 {"S": 0.14828737604688946,
                                  "strain": 0.037071844011722366}),
    "diaphragm_force": ({"wpx": 2e6, "SDS": 0.6, "Ie": 1.0, "C_sd": 0.18},
                        {"Fpx": 360000.0, "Cp": 0.18, "Cp_min": 0.12,
                         "Cp_max": 0.24}),
    "cable_ampacity": ({"I_load": 100.0, "I_base": 200.0, "f_cont": 1.25,
                        "f_temp": 0.91, "f_adj": 0.8},
                       {"required": 125.0, "available": 145.6,
                        "margin": 20.599999999999994,
                        "utilization": 0.8585164835164836}),
    "short_circuit_current": ({"V_LL": 480.0, "Z": 0.05, "xr": 3.0},
                              {"I_sc": 5542.562584220407,
                               "I_peak": 10589.005475219668}),
}
LAMINAR = {"D": 0.05, "L": 30.0, "Q": 0.0005, "rho": 900.0, "mu": 0.05,
           "eps": 4.5e-5}


def test_golden_all_tools():
    for name, (si, expected) in GOLD.items():
        out = engineering.TOOLS[name]["fn"](**si)
        for key, want in expected.items():
            assert math.isclose(out[key], want, rel_tol=1e-9), (name, key)


def test_laminar_golden():
    out = engineering.TOOLS["pipe_headloss"]["fn"](**LAMINAR)
    assert out["regime"] == "laminar"
    assert math.isclose(out["h_f"], 0.553770512151209, rel_tol=1e-9)


def test_invalid_inputs_raise():
    with pytest.raises(EngineeringError):
        engineering.TOOLS["pump_power"]["fn"](Q=0.05, H=20, rho=1000, eta=1.5)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["beam_udl"]["fn"](w=-1, L=6, E=2e11, I=8.36e-5)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["three_phase_power"]["fn"](V_LL=400, I=50, pf=0)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["beam_point"]["fn"](P=10, L=6, E=2e11, I=1e-4,
                                              a=6)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["orifice_flow"]["fn"](Cd=1.2, D=0.05, H=2)


def test_verify_passes_all_tools():
    cases = dict(GOLD)
    cases["pipe_headloss"] = (LAMINAR, {})
    for name, (si, _) in cases.items():
        out = engineering.TOOLS[name]["fn"](**si)
        checks, ok = engverify.verify(name, si, out)
        assert ok, [c for c in checks if not c["passed"]]


@pytest.mark.parametrize("problem,output_key,scale", [
    ("beam_udl", "M_max", 1.1),
    ("pump_power", "P_shaft", 0.9),
    ("voltage_drop", "dV", 1.5),
    ("manning_channel", "Q", 1.2),
    ("cantilever_udl", "delta_free", 1.1),
    ("beam_point", "M_max", 1.15),
    ("hydrostatic_wall", "F_total", 1.2),
    ("orifice_flow", "Q", 0.85),
    ("feeder_losses", "P_loss", 1.5),
    ("terzaghi_bearing", "q_ult", 1.2),
    ("consolidation_settlement", "S", 1.1),
    ("diaphragm_force", "Fpx", 1.15),
    ("cable_ampacity", "available", 1.2),
    ("short_circuit_current", "I_sc", 1.5),
])
def test_sabotage_detected(problem, output_key, scale):
    si, _ = GOLD[problem]
    out = engineering.TOOLS[problem]["fn"](**si)
    out[output_key] *= scale
    _, ok = engverify.verify(problem, si, out)
    assert not ok, f"corrupted {problem}.{output_key} was not caught"


class _FakeSession:
    """Minimal session for run_tool dispatch (no container access needed)."""

    workdir = "/app"

    def __init__(self):
        self.written = {}

    async def exec(self, command, timeout_sec=120):
        return {"exit_code": 0, "output": "", "truncated": False,
                "timed_out": False}

    async def read_file(self, path):
        return b""

    async def write_file(self, path, content, append=False):
        self.written[path] = content
        return len(content)


def _fn(name, **args):
    return {"name": name, "arguments": json.dumps(args)}


BEAM_ARGS = {
    "problem": "beam_udl",
    "params": {"w": {"value": 10, "unit": "kN/m"},
               "L": {"value": 6, "unit": "m"},
               "E": {"value": 200, "unit": "GPa"},
               "I": {"value": 8.36e-5, "unit": "m^4"}},
    "report_units": {"M_max": "kN*m", "delta_max": "mm"},
}


async def test_solve_engineering_verified_with_display():
    session, state = _FakeSession(), {"files": set(), "solves": []}
    result = await agent.run_tool(session, _fn("solve_engineering", **BEAM_ARGS), state=state)
    payload = json.loads(result)
    assert payload["status"] == "verified"
    assert math.isclose(payload["answer_si"]["M_max"], 45000.0)
    assert math.isclose(payload["answer_display"]["M_max"]["value"], 45.0)
    assert math.isclose(payload["answer_display"]["delta_max"]["value"],
                        10.0927, rel_tol=1e-3)
    assert state["solves"][0]["problem"] == "beam_udl"
    assert state["solves"][0]["status"] == "verified"


async def test_solve_engineering_unit_repair():
    args = json.loads(json.dumps(BEAM_ARGS))
    args["params"]["E"] = {"value": 200000, "unit": "N/mm²"}
    result = await agent.run_tool(_FakeSession(), _fn("solve_engineering", **args))
    assert json.loads(result)["status"] == "verified"


async def test_solve_engineering_dimension_error():
    args = json.loads(json.dumps(BEAM_ARGS))
    args["params"]["w"] = {"value": 10, "unit": "kN"}
    result = await agent.run_tool(_FakeSession(), _fn("solve_engineering", **args))
    assert result.startswith("error:")
    assert "dimension" in result


async def test_solve_engineering_missing_param():
    args = {"problem": "pump_power", "params": {"Q": 0.05}}
    result = await agent.run_tool(_FakeSession(), _fn("solve_engineering", **args))
    assert result.startswith("error:")
    assert "missing parameter" in result


async def test_solve_engineering_invalid_eta():
    args = {"problem": "pump_power",
            "params": {"Q": 0.05, "H": 20, "rho": 1000, "eta": 1.5}}
    result = await agent.run_tool(_FakeSession(), _fn("solve_engineering", **args))
    assert result.startswith("error:")


async def test_solve_engineering_unknown_problem():
    result = await agent.run_tool(
        _FakeSession(), _fn("solve_engineering", problem="warp_drive", params={})
    )
    assert result.startswith("error:")
    assert "unknown problem" in result


async def test_check_units_and_mismatch():
    result = await agent.run_tool(
        _FakeSession(),
        _fn("check_units", **{"value": 200000, "from_unit": "N/mm^2",
                                 "to_unit": "GPa"}),
    )
    assert math.isclose(json.loads(result)["value"], 200.0)
    result = await agent.run_tool(
        _FakeSession(),
        _fn("check_units", **{"value": 5, "from_unit": "kN", "to_unit": "kW"}),
    )
    assert result.startswith("error: dimension mismatch")


async def test_list_engineering_tools():
    result = await agent.run_tool(
        _FakeSession(), _fn("list_engineering_tools")
    )
    catalog = json.loads(result)
    assert set(catalog) == set(engineering.TOOLS)
    assert catalog["beam_udl"]["discipline"] == "structural"


async def test_footer_lists_files_and_verifications():
    state = {"files": set(), "solves": []}
    session = _FakeSession()
    await agent.run_tool(session, _fn("write_file", path="/app/r.md",
                                      content="x"), state=state)
    await agent.run_tool(session, _fn("solve_engineering", **BEAM_ARGS), state=state)
    bad = {"problem": "pump_power",
           "params": {"Q": 0.05, "H": 20, "rho": 1000, "eta": 1.5}}
    await agent.run_tool(session, _fn("solve_engineering", **bad), state=state)
    footer = agent._evidence_footer(state)
    assert "/app/r.md" in footer
    assert "beam_udl" in footer and "independent checks passed" in footer
    assert "do not trust" in footer
    assert agent._evidence_footer(None) == ""


def test_diaphragm_envelope_governing():
    # C_sd inside the envelope computes; C_sd above it clamps to the max.
    out = engineering.TOOLS["diaphragm_force"]["fn"](
        wpx=2e6, SDS=0.6, Ie=1.0, C_sd=0.60)
    assert out["governing"] == "max_envelope"
    assert math.isclose(out["Cp_max"], 0.24, rel_tol=1e-9)
    assert math.isclose(out["Fpx"], 480000.0, rel_tol=1e-9)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["diaphragm_force"]["fn"](
            wpx=2e6, SDS=0.6, Ie=1.0, C_sd=0.0)
    with pytest.raises(EngineeringError):
        engineering.TOOLS["terzaghi_bearing"]["fn"](
            c=0, q_sur=0, gamma=18e3, B=2, phi_deg=50.0, q_applied=1e5)


def test_sim_error_metrics_golden_and_invariants():
    out = engineering.sim_error_metrics(
        [100.0, 101.0, 99.0, 100.5], [100.5, 100.5, 99.5, 100.0])
    assert out["n"] == 4
    assert math.isclose(out["rmse"], 0.5, rel_tol=1e-12)
    assert out["bias"] == 0.0
    assert math.isclose(out["mae"], 0.5, rel_tol=1e-12)
    assert out["verdict"] == "converged"
    with pytest.raises(EngineeringError):
        engineering.sim_error_metrics([1.0, 2.0], [1.0])
    with pytest.raises(EngineeringError):
        engineering.sim_error_metrics([1.0], [1.0])
    biased = engineering.sim_error_metrics(
        [10.0, 10.0, 10.0, 10.0], [11.0, 11.0, 11.0, 11.0])
    assert math.isclose(biased["bias"], 1.0, rel_tol=1e-12)
    assert biased["verdict"] in ("marginal", "not_converged")


async def test_sim_error_metrics_tool_dispatch():
    session = _FakeSession()
    call = _fn("sim_error_metrics",
               observed_json="[100, 101, 99]",
               predicted_json="[100.5, 100.5, 99.5]")
    out = json.loads(await agent.run_tool(session, call))
    assert math.isclose(out["rmse"], 0.5, rel_tol=1e-12)
    call = _fn("sim_error_metrics", observed_json="[]",
               predicted_json="[1, 2]")
    assert "error" in await agent.run_tool(session, call)


def test_terzaghi_phi_zero_continuous_with_prandtl_limit():
    zero = engineering.terzaghi_bearing(
        c=1e4, q_sur=2e4, gamma=18000.0, B=2.0, phi_deg=0.0, q_applied=5e4)
    tiny = engineering.terzaghi_bearing(
        c=1e4, q_sur=2e4, gamma=18000.0, B=2.0, phi_deg=1e-6, q_applied=5e4)
    assert math.isclose(zero["N_c"], math.pi + 2.0, rel_tol=1e-9)
    assert math.isclose(zero["N_c"], tiny["N_c"], rel_tol=1e-5)
    checks, ok = engverify.verify(
        "terzaghi_bearing",
        {"c": 1e4, "q_sur": 2e4, "gamma": 18000.0, "B": 2.0,
         "phi_deg": 0.0, "q_applied": 5e4},
        zero,
    )
    assert ok, checks


def test_npv_euac_zero_discount_rate():
    inp = {"C0": 100000.0, "A": 10000.0, "S": 20000.0, "r": 0.0, "n": 10}
    out = engineering.npv_euac(**inp)
    assert math.isclose(out["pv_factor"], 10.0, rel_tol=1e-9)
    assert math.isclose(out["crf"], 0.1, rel_tol=1e-9)
    assert math.isclose(out["npv_cost"], 180000.0, rel_tol=1e-9)
    assert math.isclose(out["euac"], 18000.0, rel_tol=1e-9)
    checks, ok = engverify.verify("npv_euac", inp, out)
    assert ok, checks


def test_fds_mesh_ratio_warns_on_probable_wrong_units():
    warned = engineering.fds_mesh_ratio(
        Q_kW=2500.0, dx=0.1, rho=1.204, cp=1.005, T_inf=20.0)
    assert "warning" in warned
    assert "Kelvin" in warned["warning"] and "J/(kg*K)" in warned["warning"]
    clean = engineering.fds_mesh_ratio(
        Q_kW=2500.0, dx=0.1, rho=1.204, cp=1005.0, T_inf=293.15)
    assert "warning" not in clean


def test_duct_verifier_catches_sabotaged_deq():
    inp = {"a": 0.4, "b": 0.3, "L": 10.0, "Q": 0.5,
           "rho": 1.2, "mu": 1.8e-5, "eps": 1.5e-4}
    out = dict(engineering.duct_friction_loss(**inp))
    _, ok_good = engverify.verify("duct_friction_loss", inp, out)
    assert ok_good
    out["D_eq"] *= 1.05
    checks, ok_bad = engverify.verify("duct_friction_loss", inp, out)
    assert not ok_bad
    assert any(c["name"] == "huebscher_deq" and not c["passed"] for c in checks)


def test_footer_surfaces_source_conflicts_and_caps_at_five():
    from spark.ledger import FactLedger

    state = {"files": {"/app/report.md"}, "solves": []}
    lg = FactLedger()
    for i in range(6):
        lg.add("10", f"a{i}.md", unit="m", quantity=f"span_{i}")
        lg.add("12", f"b{i}.md", unit="m", quantity=f"span_{i}")
    footer = agent._evidence_footer(state, conflicts=lg.conflicts())
    assert "Unresolved source conflicts (review required):" in footer
    assert "span_0 (10 m [a0.md] vs 12 m [b0.md])" in footer
    assert "(+1 more)" in footer


def test_footer_reports_verification_status():
    state_pass = {
        "files": {"/app/out.md"},
        "solves": [],
        "fix_rounds": [{"disposition": "fix_dispatched", "deduped": 1},
                       {"disposition": "pass", "deduped": 0}],
    }
    f_pass = agent._evidence_footer(state_pass)
    assert "Verification: passed (after 1 fix round(s))" in f_pass

    state_open = {
        "files": {"/app/out.md"},
        "solves": [],
        "fix_rounds": [{"disposition": "budget_exhausted", "deduped": 2}],
    }
    f_open = agent._evidence_footer(state_open)
    assert "Verification: 2 open gap(s) remaining" in f_open
