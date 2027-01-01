"""Regression tests for PR #23: safe env parsing, canonical loop keys, runner CLI."""

import asyncio
from pathlib import Path

from spark import budget, context, llm, runner


def test_budget_env_helpers_guard_invalid_values(monkeypatch):
    monkeypatch.setenv("SPARK_PLAN_SHARE", "")
    assert budget._env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5) == 0.15
    monkeypatch.setenv("SPARK_PLAN_SHARE", "oops")
    assert budget._env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5) == 0.15
    monkeypatch.setenv("SPARK_PLAN_SHARE", "nan")
    assert budget._env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5) == 0.15
    monkeypatch.setenv("SPARK_PLAN_SHARE", "0.95")
    assert budget._env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5) == 0.15
    monkeypatch.setenv("SPARK_PLAN_SHARE", "0.20")
    assert budget._env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5) == 0.20

    monkeypatch.setenv("SPARK_MAX_FIX_ROUNDS", "bad")
    assert budget._env_int("SPARK_MAX_FIX_ROUNDS", 2, lo=0, hi=10) == 2
    monkeypatch.setenv("SPARK_MAX_FIX_ROUNDS", "-3")
    assert budget._env_int("SPARK_MAX_FIX_ROUNDS", 2, lo=0, hi=10) == 0
    monkeypatch.setenv("SPARK_MAX_FIX_ROUNDS", "99")
    assert budget._env_int("SPARK_MAX_FIX_ROUNDS", 2, lo=0, hi=10) == 10


def test_llm_max_output_tokens_and_effort_default(monkeypatch):
    monkeypatch.delenv("SPARK_MAX_OUTPUT_TOKENS", raising=False)
    assert llm._resolve_max_output_tokens() == 32000
    monkeypatch.setenv("SPARK_MAX_OUTPUT_TOKENS", "invalid")
    assert llm._resolve_max_output_tokens() == 32000
    monkeypatch.setenv("SPARK_MAX_OUTPUT_TOKENS", "0")
    assert llm._resolve_max_output_tokens() == 32000
    monkeypatch.setenv("SPARK_MAX_OUTPUT_TOKENS", "16384")
    assert llm._resolve_max_output_tokens() == 16384
    assert llm._default_effort("glm-5.2") == "max"
    assert llm._default_effort("gemini-helium") == "xhigh"
    assert llm._default_effort("other-model") == "high"


def test_runner_loop_call_key_canonicalizes_json():
    k1 = runner._loop_call_key({"name": "bash", "arguments": '{"a": 1, "b": 2}'})
    k2 = runner._loop_call_key({"name": "bash", "arguments": '{"b":2,"a":1}'})
    k3 = runner._loop_call_key({"name": "bash", "arguments": {"b": 2, "a": 1}})
    assert k1 == k2 == k3
    assert runner._loop_call_key({"name": "bash", "arguments": " raw "}) == ("bash", "raw")


def test_runner_loop_detector_catches_reordered_json_args(monkeypatch):
    monkeypatch.setattr(runner, "LOOP_LIMIT", 2)
    calls_seq = [
        ("bash", '{"command": "fail", "timeout_sec": 10}'),
        ("bash", '{"timeout_sec":10,"command":"fail"}'),
    ]
    step = {"i": 0}

    class _Client:
        async def chat(self, _msgs, _tools, tool_choice="auto", max_tokens=None):
            idx = step["i"]
            step["i"] += 1
            if idx >= len(calls_seq):
                return llm.Reply(
                    "Done", [], "stop", None, {"role": "assistant", "content": "Done"}
                )
            name, args = calls_seq[idx]
            tc = {
                "id": f"c{idx}",
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
            return llm.Reply(
                "", [tc], "tool_calls", None,
                {"role": "assistant", "content": "", "tool_calls": [tc]},
            )

    async def fake_run_tool(*_args, **_kwargs):
        return "exit code 2\nbad"

    class _Session:
        def time_left(self):
            return 600.0

        async def log(self, _text):
            return None

    monkeypatch.setattr(runner, "run_tool", fake_run_tool)
    ctx = context.Context("sys", "task")
    assert asyncio.run(runner.run_role(_Session(), _Client(), ctx, [], 30.0)) == "Done"
    nudges = [
        m for m in ctx.messages
        if m.get("role") == "user"
        and "repeated the exact same failing call" in str(m.get("content"))
    ]
    assert len(nudges) == 1


def test_run_ple_script_mentions_glm_and_dirty_warning():
    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "run_ple_29_tasks.sh"
    ).read_text(encoding="utf-8")
    assert "glm-5.2" in script
    assert "without --commit" in script
    assert "predates" in script or "after the pinned candidate commit" in script
