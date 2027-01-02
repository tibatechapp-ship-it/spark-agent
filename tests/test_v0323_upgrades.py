"""Tests for detention_storage, pv_backfeed, trapezoidal_spillway, and
cross-file numeric consistency checking."""

import asyncio
import json
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import taskbridge
from conftest import FakeSession
from spark import engineering, engverify, gates, tools


class TestNewEngineeringSolvers(unittest.TestCase):
    def test_detention_storage_golden_and_edge_cases(self):
        inp = {"Q_in": 1.2, "Q_out": 0.45, "t_duration": 1800.0}
        out = engineering.detention_storage(**inp)
        self.assertAlmostEqual(out["V_in"], 2160.0, places=9)
        self.assertAlmostEqual(out["V_out"], 810.0, places=9)
        self.assertAlmostEqual(out["S_required"], 1350.0, places=9)
        self.assertAlmostEqual(out["peak_reduction"], 0.625, places=9)
        checks, ok = engverify.verify("detention_storage", inp, out)
        self.assertTrue(ok, checks)

        # Sabotage check must fail independent verification.
        bad = dict(out, S_required=out["S_required"] + 50.0)
        self.assertFalse(engverify.verify("detention_storage", inp, bad)[1])

        # Q_out >= Q_in requires zero storage.
        zero_inp = {"Q_in": 0.5, "Q_out": 0.8, "t_duration": 600.0}
        zero_out = engineering.detention_storage(**zero_inp)
        self.assertEqual(zero_out["S_required"], 0.0)
        self.assertEqual(zero_out["peak_reduction"], 0.0)
        self.assertTrue(engverify.verify("detention_storage", zero_inp, zero_out)[1])

        for bad_val in (0.0, -1.0, float("nan"), float("inf")):
            with self.assertRaises(engineering.EngineeringError):
                engineering.detention_storage(bad_val, 0.2, 600.0)

    def test_pv_backfeed_golden_and_edge_cases(self):
        # 50 kW, 400 V_LL, 250 A bus, 200 A main, 1.25 continuous factor:
        # I_inv = 50000 / (sqrt(3)*400) = 72.16878 A
        # I_pv_ocpd = 1.25 * 72.16878 = 90.21098 A
        # allowable = 1.20*250 - 200 = 100 A -> margin = 9.78902 A (passes)
        inp = {
            "P_pv": 50_000.0,
            "V_LL": 400.0,
            "I_bus_rating": 250.0,
            "I_main_breaker": 200.0,
            "f_cont": 1.25,
        }
        out = engineering.pv_backfeed(**inp)
        expected_i = 50_000.0 / (math.sqrt(3.0) * 400.0)
        self.assertAlmostEqual(out["I_inv"], expected_i, places=6)
        self.assertAlmostEqual(out["I_pv_ocpd"], 1.25 * expected_i, places=6)
        self.assertAlmostEqual(out["allowable_pv_ocpd"], 100.0, places=9)
        self.assertAlmostEqual(out["bus_margin"], 100.0 - 1.25 * expected_i, places=6)
        self.assertAlmostEqual(out["bus_utilization"], (200.0 + 1.25 * expected_i) / 300.0, places=6)
        self.assertGreater(out["bus_margin"], 0.0)
        checks, ok = engverify.verify("pv_backfeed", inp, out)
        self.assertTrue(ok, checks)

        # Oversized PV yields negative bus_margin and utilization > 1.0.
        over = engineering.pv_backfeed(80_000.0, 400.0, 250.0, 200.0, 1.25)
        self.assertLess(over["bus_margin"], 0.0)
        self.assertGreater(over["bus_utilization"], 1.0)

        # Sabotage check must fail independent verification.
        bad = dict(out, bus_margin=out["bus_margin"] + 5.0)
        self.assertFalse(engverify.verify("pv_backfeed", inp, bad)[1])

        with self.assertRaises(engineering.EngineeringError):
            engineering.pv_backfeed(50_000.0, 400.0, 250.0, 200.0, 0.9)

    def test_trapezoidal_spillway_golden_and_quadrature(self):
        # Cipolletti slope z=0.25, C_w=1.84, L=2.0 m, H=0.5 m.
        inp = {"C_w": 1.84, "L": 2.0, "z": 0.25, "H": 0.5}
        out = engineering.trapezoidal_spillway(**inp)
        q_rect = 1.84 * 2.0 * (0.5 ** 1.5)
        q_sides = 0.8 * 1.84 * 0.25 * (0.5 ** 2.5)
        a_expected = (2.0 + 0.25 * 0.5) * 0.5
        self.assertAlmostEqual(out["Q_rect"], q_rect, places=9)
        self.assertAlmostEqual(out["Q_sides"], q_sides, places=9)
        self.assertAlmostEqual(out["Q_total"], q_rect + q_sides, places=9)
        self.assertAlmostEqual(out["A_flow"], a_expected, places=9)
        self.assertAlmostEqual(out["v_avg"], (q_rect + q_sides) / a_expected, places=9)
        checks, ok = engverify.verify("trapezoidal_spillway", inp, out)
        self.assertTrue(ok, checks)

        # z == 0 reduces identically to rectangular weir_discharge.
        rect_out = engineering.trapezoidal_spillway(1.84, 2.0, 0.0, 0.5)
        weir_out = engineering.weir_discharge(1.84, 2.0, 0.5)
        self.assertAlmostEqual(rect_out["Q_total"], weir_out["Q"], places=12)
        self.assertEqual(rect_out["Q_sides"], 0.0)
        self.assertTrue(engverify.verify("trapezoidal_spillway", {"C_w": 1.84, "L": 2.0, "z": 0.0, "H": 0.5}, rect_out)[1])

        # Classic V-notch limit (L -> 0): Q_V = (8/15)*Cd*sqrt(2g)*z*H^(5/2).
        cd, g, z_v, h_v = 0.60, 9.80665, 1.0, 0.4
        cw_v = (2.0 / 3.0) * cd * math.sqrt(2.0 * g)
        v_limit = engineering.trapezoidal_spillway(cw_v, 1e-9, z_v, h_v)
        q_v_exact = (8.0 / 15.0) * cd * math.sqrt(2.0 * g) * z_v * (h_v ** 2.5)
        self.assertAlmostEqual(v_limit["Q_sides"], q_v_exact, places=9)
        self.assertAlmostEqual(v_limit["Q_total"], q_v_exact, delta=1e-6)
        # Sabotage check: the old 1.2 coefficient must fail independent quadrature.
        wide_inp = {"C_w": 1.70, "L": 6.0, "z": 2.0, "H": 1.5}
        wide_out = engineering.trapezoidal_spillway(**wide_inp)
        self.assertTrue(engverify.verify("trapezoidal_spillway", wide_inp, wide_out)[1])
        old_q_sides = 1.2 * 1.70 * 2.0 * (1.5 ** 2.5)
        old_buggy = dict(wide_out, Q_sides=old_q_sides, Q_total=wide_out["Q_rect"] + old_q_sides)
        self.assertFalse(engverify.verify("trapezoidal_spillway", wide_inp, old_buggy)[1])
        bad = dict(out, Q_total=out["Q_total"] * 1.1)
        self.assertFalse(engverify.verify("trapezoidal_spillway", inp, bad)[1])

        with self.assertRaises(engineering.EngineeringError):
            engineering.trapezoidal_spillway(1.84, 2.0, -0.1, 0.5)

    def test_all_solvers_registered_in_engverify_and_gates(self):
        self.assertEqual(len(engineering.TOOLS), 28)
        self.assertEqual(set(engineering.TOOLS), set(engverify.INDEP))
        self.assertEqual(set(engineering.TOOLS), set(gates._PROBLEM_QUANTITIES))
        for prob, keys in gates._PROBLEM_QUANTITIES.items():
            outs = engineering.TOOLS[prob]["outputs"]
            for key in keys:
                self.assertIn(key, outs, f"{prob}.{key} missing from outputs")
                self.assertIn(key, gates._QUANTITY_LABELS, f"{key} missing from labels")

    def test_solve_engineering_e2e_dispatch(self):
        session = FakeSession()
        for prob, params in [
            ("detention_storage", {
                "Q_in": {"value": 1.2, "unit": "m^3/s"},
                "Q_out": {"value": 450, "unit": "L/s"},
                "t_duration": {"value": 30, "unit": "min"},
            }),
            ("pv_backfeed", {
                "P_pv": {"value": 50, "unit": "kW"},
                "V_LL": {"value": 400, "unit": "V"},
                "I_bus_rating": {"value": 250, "unit": "A"},
                "I_main_breaker": {"value": 200, "unit": "A"},
                "f_cont": 1.25,
            }),
            ("trapezoidal_spillway", {
                "C_w": 1.84,
                "L": {"value": 2000, "unit": "mm"},
                "z": 0.25,
                "H": {"value": 500, "unit": "mm"},
            }),
        ]:
            state = {"files": set(), "solves": []}
            raw = asyncio.run(tools.run_tool(
                session,
                {"name": "solve_engineering", "arguments": json.dumps({"problem": prob, "params": params})},
                {}, None, state, [],
            ))
            payload = json.loads(raw)
            self.assertEqual(payload.get("status"), "verified", f"{prob}: {payload}")
            self.assertEqual(len(state["solves"]), 1)
            self.assertEqual(state["solves"][0]["status"], "verified")


class TestCrossFileConsistencyGate(unittest.TestCase):
    def _run(self, files):
        session = FakeSession()
        for name, content in files.items():
            asyncio.run(session.write_file(name, content.encode("utf-8")))
        return asyncio.run(gates.cross_file_consistency_gaps(session, list(files.keys())))

    def test_detects_prose_conflict_across_files(self):
        gaps = self._run({
            "memo.md": "Computed midspan deflection is 20.6 mm under service load.",
            "report.md": "Summary: maximum deflection equals 26.0 mm.",
        })
        self.assertEqual(len(gaps), 1)
        self.assertIn("consistency:", gaps[0])
        self.assertIn("memo.md", gaps[0])
        self.assertIn("report.md", gaps[0])

    def test_accepts_unit_conversion_and_rounding_across_files(self):
        self.assertEqual(self._run({
            "memo.md": "Computed midspan deflection is 20.6 mm.",
            "report.md": "Maximum deflection equals 0.0206 m.",
        }), [])
        self.assertEqual(self._run({
            "memo.md": "Computed midspan deflection is 20.6 mm.",
            "results.json": json.dumps({"midspan_deflection_mm": 20.8}),
        }), [])

    def test_detects_json_vs_markdown_conflict_and_ignores_limits(self):
        gaps = self._run({
            "memo.md": "Computed midspan deflection is 20.6 mm. The allowable limit is 24.0 mm.",
            "results.json": json.dumps({"midspan_deflection_mm": 28.0, "deflection_limit_mm": 24.0}),
        })
        self.assertEqual(len(gaps), 1)
        self.assertIn("20.6", gaps[0])
        self.assertIn("28", gaps[0])

    def test_skips_ambiguous_multi_option_files(self):
        self.assertEqual(self._run({
            "options.md": "Option A deflection is 15.0 mm. Option B deflection is 22.0 mm.",
            "summary.md": "Selected deflection is 22.0 mm.",
        }), [])

    def test_propagates_cancellation(self):
        class CancelSession(FakeSession):
            async def read_file(self, path):
                raise taskbridge.Cancelled("stop")

        with self.assertRaises(taskbridge.Cancelled):
            asyncio.run(gates.cross_file_consistency_gaps(CancelSession(), ["a.md", "b.md"]))


if __name__ == "__main__":
    unittest.main()
