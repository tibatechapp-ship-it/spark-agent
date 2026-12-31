"""Tests for the AgentX-transferred techniques (spark.agentx.*)."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

import pytest

from spark.agentx import determinism, language, resilience, secure_channel, trace


class TestDeterminism(unittest.TestCase):
    def test_matching_runs_pass_with_equal_hashes(self):
        counter = {"n": 0}

        def run():
            counter["n"] += 1
            return {"verdict": "pass", "engine_ms": 100 + counter["n"], "files": ["a.txt"]}

        gate = determinism.determinism_gate(run, "verify-layer")
        self.assertTrue(gate["matched"])
        self.assertEqual(gate["sha_run1"], gate["sha_run2"])
        self.assertNotIn("engine_ms", gate["diff_paths"])

    def test_real_difference_fails_with_paths(self):
        counter = {"n": 0}

        def run():
            counter["n"] += 1
            return {"verdict": "pass" if counter["n"] == 1 else "fail",
                    "elapsed": counter["n"]}

        gate = determinism.determinism_gate(run, "broken")
        self.assertFalse(gate["matched"])
        self.assertTrue(any(path.startswith(".verdict") for path in gate["diff_paths"]))
        self.assertNotIn(".elapsed", gate["diff_paths"],
                         "declared volatile keys must be stripped before comparison")

    def test_volatile_keys_are_stripped_deeply(self):
        payload = {"a": {"engine_ms": 1, "b": [{"created_utc": 2, "ok": 3}]}}
        stripped = determinism.strip_volatile(payload)
        self.assertEqual(stripped, {"a": {"b": [{"ok": 3}]}})


class TestResilience(unittest.TestCase):
    def test_opens_after_threshold_and_half_opens_after_cooldown(self):
        breaker = resilience.CircuitBreaker(failure_threshold=3, cooldown_solves=2)
        for _ in range(3):
            breaker.record_failure("llm", "timeout")
        self.assertEqual(breaker.state("llm"), resilience.OPEN)
        self.assertFalse(breaker.allow("llm"))
        breaker.tick(); breaker.tick()
        self.assertEqual(breaker.state("llm"), resilience.HALF_OPEN)
        self.assertTrue(breaker.allow("llm"))
        breaker.record_success("llm")
        self.assertEqual(breaker.state("llm"), resilience.CLOSED)

    def test_half_open_failure_reopens_immediately(self):
        breaker = resilience.CircuitBreaker(failure_threshold=3, cooldown_solves=1)
        for _ in range(3):
            breaker.record_failure("llm")
        breaker.tick()
        breaker.record_failure("llm", "still down")
        self.assertEqual(breaker.state("llm"), resilience.OPEN)

    def test_snapshot_is_deterministic_and_hashable(self):
        a = resilience.CircuitBreaker()
        b = resilience.CircuitBreaker()
        for breaker in (a, b):
            breaker.tick()
            breaker.record_failure("worker")
            breaker.record_success("verify")
        self.assertEqual(a.snapshot(), b.snapshot())
        self.assertTrue(determinism.payload_sha256(a.snapshot()) ==
                        determinism.payload_sha256(b.snapshot()))

    def test_guarded_runner_refuses_open_circuit(self):
        breaker = resilience.CircuitBreaker(failure_threshold=1)
        guarded = resilience.GuardedRunner(breaker)
        with self.assertRaises(ZeroDivisionError):
            guarded.run("worker", lambda: 1 / 0)
        self.assertEqual(breaker.state("worker"), resilience.OPEN)
        with self.assertRaises(resilience.CircuitOpenError):
            guarded.run("worker", lambda: "unreachable")

    def test_invalid_configuration_is_refused(self):
        with self.assertRaises(ValueError):
            resilience.CircuitBreaker(failure_threshold=0)


class TestSecureChannel(unittest.TestCase):
    def setUp(self):
        self.secret = b"k" * 32
        self.channel = secure_channel.SecureChannel(self.secret, sender="worker")
        self.inbox = secure_channel.SecureInbox(self.secret)

    def test_round_trip(self):
        envelope = self.channel.sign({"deliverable": "calc.pdf"})
        result = self.inbox.receive(envelope)
        self.assertTrue(result.ok)
        self.assertEqual(result.reason, secure_channel.OK)

    def test_replay_is_rejected(self):
        envelope = self.channel.sign({"x": 1})
        self.assertTrue(self.inbox.receive(envelope).ok)
        self.assertEqual(self.inbox.receive(envelope).reason, secure_channel.REASON_REPLAY)

    def test_gap_is_rejected_as_ordering(self):
        self.assertTrue(self.inbox.receive(self.channel.sign({"x": 1})).ok)
        self.assertTrue(self.inbox.receive(self.channel.sign({"x": 2})).ok)
        self.channel.sign({"x": 3})  # seq 3 is signed but never delivered
        self.assertEqual(
            self.inbox.receive(self.channel.sign({"x": 4})).reason,
            secure_channel.REASON_ORDER,
        )

    def test_wrong_key_is_mac_mismatch(self):
        envelope = self.channel.sign({"x": 1})
        forged_inbox = secure_channel.SecureInbox(b"other" * 8)
        self.assertEqual(forged_inbox.receive(envelope).reason, secure_channel.REASON_MAC)

    def test_rotation_carries_the_sequence(self):
        self.assertTrue(self.inbox.receive(self.channel.sign({"x": 1})).ok)
        rotated = self.channel.rotate(b"n" * 32)
        self.assertEqual(rotated.seq, 1)
        rotated_inbox = self.inbox.rotate(b"n" * 32)
        self.assertTrue(rotated_inbox.receive(rotated.sign({"x": 2})).ok)
        self.assertEqual(
            rotated_inbox.receive(self.channel.sign({"x": 3})).reason,
            secure_channel.REASON_MAC,
        )

    def test_repr_never_leaks_the_key(self):
        self.assertNotIn(self.secret.decode(), repr(self.channel))
        self.assertNotIn(self.secret.decode(), repr(self.inbox))

    def test_short_secret_and_oversized_payload_are_refused(self):
        with self.assertRaises(ValueError):
            secure_channel.SecureChannel(b"short")
        with self.assertRaises(ValueError):
            self.channel.sign("x" * (secure_channel.MAX_PAYLOAD_BYTES + 1))


class TestLanguage(unittest.TestCase):
    def test_language_detection(self):
        cases = {
            "احسب ردة فعل الجسر تحت حمولة 60 kN": "ar",
            "Compute the beam reaction under a 60 kN load": "en",
            "احسب reaction ثم write the memo": "mixed",
            "Calculer la réaction du pont sous une charge": "fr",
            "¿Cuál es la carga máxima de la viga?": "es",
        }
        for text, expected in cases.items():
            with self.subTest(text=text[:30]):
                self.assertEqual(language.detect_task_language(text), expected)

    def test_diacritics_stripping_is_keyword_safe(self):
        with_diacritics = language.strip_diacritics("مُهَنْدِس")
        self.assertEqual(with_diacritics, "مهندس")


class TestTrace(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get(trace.TRACE_ENV)
        os.environ.pop(trace.TRACE_ENV, None)

    def tearDown(self):
        if self._old is not None:
            os.environ[trace.TRACE_ENV] = self._old
        else:
            os.environ.pop(trace.TRACE_ENV, None)

    def test_disabled_by_default(self):
        self.assertIsNone(trace.record("t", language="en", discipline="structural",
                                       stages=["plan"], verify_pass=True, fix_rounds=0,
                                       delivered_files=[]))

    def test_opt_in_record_and_summary(self):
        path = Path(self._tmp())
        os.environ[trace.TRACE_ENV] = str(path)
        first = trace.record("t", language="en", discipline="structural",
                             stages=["orient", "plan", "work", "verify"],
                             verify_pass=True, fix_rounds=0, delivered_files=["a.txt"])
        self.assertIsNotNone(first)
        self.assertEqual(first["schema"], trace.TRACE_SCHEMA)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[0])["task_id"], "t")
        agg = trace.summary([json.loads(line) for line in lines])
        self.assertEqual(agg["solves"], 1)
        self.assertEqual(agg["verify_pass"], 1)

    @staticmethod
    def _tmp() -> str:
        import tempfile
        fd, name = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        os.unlink(name)
        return name


if __name__ == "__main__":
    unittest.main()


def test_language_ignores_uppercase_engineering_acronyms():
    assert language.detect_task_language(
        "Check the LES mesh resolution and EST timestamp"
    ) == "en"
    assert language.detect_task_language(
        "Vérifier les résultats dans le modèle"
    ) == "fr"
    assert language.detect_task_language(
        "تحقق من LES mesh resolution"
    ) == "mixed"


def test_diff_paths_strictly_respects_limit_nested():
    a = {f"k{i}": {f"n{j}": j for j in range(5)} for i in range(5)}
    b = {f"k{i}": {f"n{j}": j + 1 for j in range(5)} for i in range(5)}
    diffs = determinism.diff_paths(a, b, limit=4)
    assert len(diffs) == 4


def test_secure_channel_single_pass_mac_matches_canonical():
    secret = b"k" * 32
    ch = secure_channel.SecureChannel(secret, sender="worker")
    inbox = secure_channel.SecureInbox(secret)
    env = ch.sign({"nested": [1, {"z": "عربي", "a": True}], "x": 3.5})
    res = inbox.receive(env)
    assert res.ok and res.reason == secure_channel.OK and res.seq == 1


@pytest.mark.asyncio
async def test_pipeline_trace_unwritable_path_never_crashes(monkeypatch, tmp_path):
    from spark import pipeline

    # Point SPARK_TRACE_PATH to an existing directory so open(..., "ab") raises IsADirectoryError.
    monkeypatch.setenv("SPARK_TRACE_PATH", str(tmp_path))
    monkeypatch.setattr(pipeline.llm, "make_client", lambda: None)

    class _DummySession:
        workdir = "/app"
        instruction = "Check beam capacity"
        final_message = ""
        task = {"id": "trace-safe-test"}
        mcp_servers = []

        def time_left(self):
            return 600.0

        async def log(self, _msg):
            return None

        async def usage(self, *_args):
            return None

        async def exec(self, _cmd, **_kwargs):
            return {"exit_code": 0, "output": ""}

    out = await pipeline.solve(_DummySession())
    assert "interrupted" in out.lower() or "files" in out.lower()
