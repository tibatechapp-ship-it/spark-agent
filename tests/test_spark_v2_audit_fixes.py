"""Regression tests for the 2027-01-01 Spark v2 independent audit fixes."""

import asyncio
import json
import os
import tempfile
import unittest

from spark import backoff, context, gates, memory, retrieval, runner


class TestUnicodeArabicRetrieval(unittest.TestCase):
    def test_arabic_terms_and_hamza_folding_match(self):
        idx = retrieval.ProjectIndex()
        idx.add_doc("تقرير_الخرسانة.md", "حساب عَزْمِ الانحناء وإجهاد الشد للكمرة")
        idx.add_doc("beam_en.md", "reinforced concrete beam bending moment")
        ar_hits = idx.search("عزم الانحناء")
        self.assertTrue(ar_hits, "Arabic query must return matching Arabic doc")
        self.assertEqual(ar_hits[0][1], "تقرير_الخرسانة.md")
        hamza_hits = idx.search("اجهاد الشد")
        self.assertTrue(hamza_hits, "Hamza-folded Arabic query must match")
        self.assertEqual(hamza_hits[0][1], "تقرير_الخرسانة.md")
        en_hits = idx.search("bending moment")
        self.assertEqual(en_hits[0][1], "beam_en.md")


class TestGatesAuditFixes(unittest.TestCase):
    def test_norm_text_folds_hamza_and_diacritics(self):
        self.assertEqual(
            gates._norm_text("أَحْمَدُ إِبْرَاهِيمَ الآلِيُّ"),
            "احمد ابراهيم الالي",
        )

    def test_arabic_short_circuit_and_hyphenated_lifecycle_signals(self):
        sc_gaps = gates.standard_calc_gaps("احسب تيار قصر الدائرة الكهربائية", [])
        self.assertTrue(any("short_circuit_current" in g for g in sc_gaps))
        lc_gaps = gates.standard_calc_gaps("Compute life-cycle cost of chiller", [])
        self.assertTrue(any("npv_euac" in g for g in lc_gaps))

    def test_si_prefix_case_sensitivity_and_flow_units(self):
        matches = gates._NUMBER_UNIT_RX.findall("10 MW and 10 mW and 0.95 m³/s")
        self.assertIn(("10", "MW"), matches)
        self.assertIn(("10", "mW"), matches)
        self.assertIn(("0.95", "m³/s"), matches)

    def test_nested_json_type_gaps_recursive(self):
        data = {
            "top_ok": True,
            "nested": {
                "midspan_deflection_mm": "20.6",
                "deflection_ok": "true",
            },
            "rows": [{"load_kN": "12.5"}],
        }
        gaps = gates._json_key_gaps("results.json", data)
        self.assertEqual(len(gaps), 3)
        self.assertTrue(any("nested.midspan_deflection_mm" in g for g in gaps))
        self.assertTrue(any("nested.deflection_ok" in g for g in gaps))
        self.assertTrue(any("rows[0].load_kN" in g for g in gaps))

    def test_verified_value_covers_all_25_solvers(self):
        from spark import engineering
        missing = set(engineering.TOOLS.keys()) - set(gates._PROBLEM_QUANTITIES.keys())
        self.assertEqual(missing, set(), f"Solvers missing from _PROBLEM_QUANTITIES: {missing}")
        for prob, keys in gates._PROBLEM_QUANTITIES.items():
            outs = engineering.TOOLS[prob]["outputs"]
            for key in keys:
                self.assertIn(key, outs, f"{prob}.{key} not in tool outputs")
                self.assertIn(key, gates._QUANTITY_LABELS, f"{key} missing from _QUANTITY_LABELS")

    def test_final_message_usable_intact(self):
        self.assertTrue(gates.final_message_usable("Summary: beam passed all checks."))
        self.assertFalse(gates.final_message_usable('{"tool_calls": []}'))
        self.assertFalse(gates.final_message_usable("   "))


class TestMemoryAndBackoffFixes(unittest.TestCase):
    def test_memory_filters_by_discipline_and_keeps_gaps(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mem.jsonl")
            memory.record(
                "task-struct", "structural", ["work", "verify"], False, 1,
                ["missing deflection check"], ["memo.md"], path=path,
            )
            memory.record(
                "task-elec", "electrical", ["work", "verify"], False, 1,
                ["voltage drop mismatch"], ["panel.csv"], path=path,
            )
            elec_lessons = memory.load_lessons(path=path, discipline="electrical")
            self.assertEqual(len(elec_lessons), 1)
            self.assertIn("voltage drop mismatch", elec_lessons[0])
            all_lessons = memory.load_lessons(path=path)
            self.assertEqual(len(all_lessons), 2)

    def test_backoff_atomic_write_keeps_newest_timestamp(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "backoff.json")
            self.assertTrue(backoff.note_429(path=path, now=1000.0))
            # Older concurrent writer must never roll back a newer 429 timestamp
            self.assertTrue(backoff.note_429(path=path, now=950.0))
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["last_429"], 1000.0)


class TestRunnerFixes(unittest.TestCase):
    def test_compaction_thresholds_unified(self):
        self.assertEqual(context.COMPACT_AT_TOKENS, runner.COMPACT_TOKENS)

    def test_parallel_safe_tools_defined(self):
        self.assertIn("read_file", runner.PARALLEL_SAFE_TOOLS)
        self.assertIn("solve_engineering", runner.PARALLEL_SAFE_TOOLS)
        self.assertNotIn("bash", runner.PARALLEL_SAFE_TOOLS)
        self.assertNotIn("write_file", runner.PARALLEL_SAFE_TOOLS)


class TestPipelineMemoryWiring(unittest.TestCase):
    def test_pipeline_does_not_pass_empty_gaps_list_to_memory(self):
        pipe_src = open(
            os.path.join(os.path.dirname(os.path.dirname(__file__)), "spark", "pipeline.py"),
            encoding="utf-8",
        ).read()
        self.assertIn('state.get("last_gaps")', pipe_src)
        self.assertIn("memory.lessons_block(discipline=", pipe_src)
