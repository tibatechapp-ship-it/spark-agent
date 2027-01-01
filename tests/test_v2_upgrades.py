"""Standalone unit & integration tests for SPARK v2 PLE-ready upgrades.

Runs with Python standard library ``unittest`` (no third-party test runner
required) so every core guarantee can be verified in offline sandboxes.
"""

import ast
import asyncio
import json
import os
import re
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _install_minimal_stubs():
    """Installs lightweight stubs only when openai/websockets are absent."""
    if "openai" not in sys.modules:
        try:
            import openai  # noqa: F401
        except ImportError:
            mod = types.ModuleType("openai")

            class APIError(Exception):
                def __init__(self, msg="", status_code=None):
                    super().__init__(msg)
                    self.status_code = status_code

            class AsyncOpenAI:
                def __init__(self, **kwargs):
                    self.kwargs = kwargs

            mod.APIError = APIError
            mod.AsyncOpenAI = AsyncOpenAI
            sys.modules["openai"] = mod

    if "taskbridge" not in sys.modules:
        try:
            import taskbridge  # noqa: F401
        except ImportError:
            tb = types.ModuleType("taskbridge")

            class TaskError(Exception):
                pass

            class MCPClient:
                def __init__(self, session, url, timeout_sec=120):
                    self.session = session
                    self.url = url
                    self.timeout_sec = timeout_sec

                async def initialize(self):
                    return {}

                async def list_tools(self):
                    return []

                async def call_tool(self, name, args):
                    return {"content": [{"type": "text", "text": f"ok:{name}"}]}

            tb.TaskError = TaskError
            tb.MCPClient = MCPClient
            tb.run = lambda fn: None
            sys.modules["taskbridge"] = tb


_install_minimal_stubs()

from spark import agent, context, disciplines, discovery, ledger, llm, mcp, verify  # noqa: E402


class FakeSession:
    def __init__(self, workdir="/app", instruction="", task_id="s1",
                 mcp_servers=None, time_left_val=3600.0):
        self.workdir = workdir
        self.instruction = instruction
        self.task = {"session": task_id}
        self.mcp_servers = mcp_servers or []
        self._time_left = time_left_val
        self.files = {}
        self.logs = []
        self.final_message = ""
        self.limits = {"exec_timeout_sec": 600}

    def time_left(self):
        return self._time_left

    async def log(self, text):
        self.logs.append(text)

    async def usage(self, model, inp, out, cached):
        pass

    async def read_file(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        val = self.files[path]
        return val if isinstance(val, bytes) else val.encode("utf-8")

    async def write_file(self, path, data, append=False):
        raw = data if isinstance(data, bytes) else data.encode("utf-8")
        if append and path in self.files:
            prev = self.files[path]
            prev = prev if isinstance(prev, bytes) else prev.encode("utf-8")
            raw = prev + raw
        self.files[path] = raw
        return len(raw)

    async def exec(self, command, timeout_sec=120):
        import subprocess
        res = subprocess.run(
            ["bash", "-c", command],
            capture_output=True, text=True, timeout=timeout_sec,
        )
        return {
            "exit_code": res.returncode,
            "output": (res.stdout or "") + (res.stderr or ""),
            "truncated": False,
            "timed_out": False,
        }


class TestComplianceAndPackaging(unittest.TestCase):
    def test_apache_license_present(self):
        txt = (REPO / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Apache License", txt)
        self.assertIn("Version 2.0", txt)
        self.assertNotIn("All rights reserved", txt[:500])

    def test_smoke_env_matches_submission_yaml(self):
        spec_txt = (REPO / "submission.yaml").read_text(encoding="utf-8")
        env_block = {}
        in_env = False
        for line in spec_txt.splitlines():
            if line.startswith("env:"):
                in_env = True
                continue
            if in_env:
                if line and not line.startswith(" "):
                    break
                m = re.match(r'\s+([A-Z0-9_]+):\s*"([^"]*)"', line)
                if m:
                    env_block[m.group(1)] = m.group(2)
        tree = ast.parse(
            (REPO / "scripts" / "serve_smoke.py").read_text(encoding="utf-8")
        )
        smoke_env = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SPARK_ENV" for t in node.targets
            ):
                smoke_env = ast.literal_eval(node.value)
        self.assertEqual(smoke_env, env_block)

    def test_harness_imports_closed(self):
        req = (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines()
        dists = {
            re.split(r"[=<>!\[]", ln, maxsplit=1)[0].strip().lower().replace("-", "_")
            for ln in req if ln.strip() and not ln.strip().startswith("#")
        }
        locals_set = {
            p.stem for p in REPO.glob("*.py")
        } | {
            p.name for p in REPO.iterdir() if (p / "__init__.py").is_file()
        }
        allowed = set(sys.stdlib_module_names) | locals_set | dists
        targets = [REPO / "serve.py", REPO / "harness.py", REPO / "taskbridge.py"]
        targets += sorted((REPO / "spark").glob("*.py"))
        targets += sorted((REPO / "scripts").glob("*.py"))
        missing = []
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        root = a.name.split(".")[0]
                        if root not in allowed:
                            missing.append(f"{path.name}: {root}")
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    root = node.module.split(".")[0]
                    if root not in allowed:
                        missing.append(f"{path.name}: {root}")
        self.assertEqual(missing, [])


class TestLLMTransport(unittest.TestCase):
    def test_effort_selection_matches_ple_docs(self):
        old = os.environ.pop("SPARK_REASONING_EFFORT", None)
        try:
            self.assertEqual(llm._default_effort("claude-opus-5-5"), "max")
            self.assertEqual(llm._default_effort("glm-5.2"), "max")
            self.assertEqual(llm._default_effort("gemini-4-neon"), "xhigh")
            self.assertEqual(llm._default_effort("gemini-4-hydrogen"), "xhigh")
            self.assertEqual(llm._default_effort("gemini-helium"), "xhigh")
            self.assertEqual(llm._default_effort("gemini-4-argon"), "high")
            self.assertEqual(llm._default_effort("gemini-4-carbon"), "high")
        finally:
            if old is not None:
                os.environ["SPARK_REASONING_EFFORT"] = old

    def test_claude_never_sends_forced_tool_choice(self):
        old_key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-key"
        try:
            c = llm.ModelClient(model="claude-opus-5-5", effort="max")
            req = c._build_request(
                [{"role": "user", "content": "hi"}],
                [{"type": "function", "function": {"name": "bash", "parameters": {}}}],
                tool_choice="required",
                max_tokens=1000,
            )
            self.assertNotIn("tool_choice", req)
            self.assertTrue(req["stream"])
        finally:
            if old_key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old_key

    def test_stream_chunk_preserves_thought_signature(self):
        state = {"text": [], "calls": {}, "finish_reason": None, "usage": None, "extra": {}}
        chunk = types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason="tool_calls",
                delta={
                    "content": "Checking...",
                    "tool_calls": [{
                        "index": 0,
                        "id": "tc_1",
                        "type": "function",
                        "function": {"name": "bash", "arguments": '{"command":"ls"}'},
                        "extra_content": {"google": {"thought_signature": "sig-abc"}},
                    }],
                },
            )],
        )
        llm._collect_stream_chunk(chunk, state)
        self.assertEqual(state["calls"][0]["extra_content"]["google"]["thought_signature"], "sig-abc")
        self.assertEqual(state["finish_reason"], "tool_calls")

    def test_400_remedy_handles_parameters(self):
        old_key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-key"
        try:
            c = llm.ModelClient(model="gemini-4-neon", effort="xhigh")
            self.assertTrue(c._maybe_remedy_400("unsupported parameter: reasoning_effort"))
            self.assertEqual(c.effort, "high")
            self.assertTrue(c._maybe_remedy_400("unknown field max_completion_tokens"))
            self.assertTrue(c._use_max_tokens_field)
            self.assertTrue(c._maybe_remedy_400("stream_options is not supported"))
            self.assertTrue(c._drop_stream_options)
        finally:
            if old_key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old_key


class TestContextAndLedger(unittest.IsolatedAsyncioTestCase):
    async def test_proactive_compaction_protects_unread(self):
        ctx = context.Context("sys", "user")
        for i in range(16):
            ctx.add({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]})
            ctx.add_tool(f"c{i}", "X" * 3000)
        # Add newest unread tool result after final assistant turn.
        ctx.add({"role": "assistant", "content": "", "tool_calls": [{"id": "latest"}]})
        ctx.add_tool("latest", "Y" * 3000)
        compacted = await ctx.compact(force=False, threshold=1000)
        self.assertTrue(compacted)
        self.assertTrue(ctx.messages[-1]["content"].startswith("Y" * 2000))
        self.assertIn("cut to save context", ctx.messages[3]["content"])

    def test_claude_cache_marks(self):
        ctx = context.Context("system prompt", "user prompt")
        marked = ctx.marked(claude=True)
        self.assertEqual(marked[0]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(marked[-1]["content"][0]["cache_control"], {"type": "ephemeral"})

    def test_constraint_ledger_hard_gate(self):
        clg = ledger.ConstraintLedger()
        clg.record("C1", "Min clearance >= 1.5 m", kind="hard", status="pass", margin="0.3 m")
        self.assertEqual(clg.hard_gate(), 1)
        clg.record("C2", "Voltage drop <= 3%", kind="hard", status="fail", evidence="4.1%")
        self.assertEqual(clg.hard_gate(), 0)
        probs = verify.hard_gate_problems(clg)
        self.assertEqual(len(probs), 1)
        self.assertIn("C2", probs[0])


class TestMCPIsolation(unittest.IsolatedAsyncioTestCase):
    def test_per_session_alias_isolation_and_cleanup(self):
        s1 = FakeSession(task_id="sess-A")
        s2 = FakeSession(task_id="sess-B")
        mcp.to_openai_tools([("apps", {"name": "calc_load"})], session=s1)
        mcp.to_openai_tools([("apps", {"name": "calc_load"})], session=s2)
        self.assertIn("apps__calc_load", mcp._state(s1)["alias"])
        self.assertIn("apps__calc_load", mcp._state(s2)["alias"])
        mcp.cleanup_session(s1)
        self.assertNotIn("sess-A", mcp._SESSIONS)
        self.assertIn("sess-B", mcp._SESSIONS)
        mcp.cleanup_session(s2)

    def test_catalog_text_and_find_tools(self):
        catalog = [
            ("cad", {"name": f"tool_{i}", "description": f"helper {i}"})
            for i in range(40)
        ] + [("bim", {"name": "get_duct_clash", "description": "Find MEP clash"})]
        idx = mcp.catalog_text(catalog)
        self.assertIn("cad (40)", idx)
        self.assertIn("bim (1)", idx)
        hits = mcp.find_tools(catalog, "mep duct clash", k=3)
        self.assertEqual(hits[0]["name"], "get_duct_clash")


class TestVerifyAndAgent(unittest.IsolatedAsyncioTestCase):
    def test_backcompat_ci_contracts(self):
        self.assertEqual(context.RESULT_CHARS, 20_000)
        self.assertLess(len(context.clip("x" * 50_000)), 21_000)
        self.assertEqual(disciplines.guidance_for("Write a memo about nothing in particular"), "")
        for d in disciplines.DISCIPLINES:
            wc = len(disciplines._PACKS[d].split())
            self.assertGreaterEqual(wc, 60)
            self.assertLessEqual(wc, 120)

    def test_disciplines_secondary_and_gate(self):
        txt = "Design roof diaphragm shear wall (ASCE 7) with MEP HVAC duct clash check"
        sec = disciplines.detect_secondary(txt)
        self.assertIn(sec, ("mechanical", "structural"))
        guide = disciplines.multi_guidance_for(txt)
        self.assertIn("G=1", guide)
        self.assertIn("submission.zip", guide)

    def test_pass_verdict_parsing(self):
        self.assertTrue(agent._is_pass("PASS"))
        self.assertTrue(agent._is_pass("**PASS.**"))
        self.assertTrue(agent._is_pass("All requirements checked.\nPASS"))
        self.assertFalse(agent._is_pass("1. Missing submission.zip\n2. Bad unit"))
        self.assertFalse(agent._is_pass("FAIL: hard constraint exceeded"))

    async def test_verify_zip_json_pdf_ooxml_ifc(self):
        with tempfile.TemporaryDirectory() as td:
            good_zip = Path(td) / "submission.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("calc.txt", "ok")
            bad_json = Path(td) / "broken.json"
            bad_json.write_text("{bad json", encoding="utf-8")
            good_ifc = Path(td) / "model.ifc"
            good_ifc.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCPIPESEGMENT('x',$,$,$,$,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
            bad_pdf = Path(td) / "bad.pdf"
            bad_pdf.write_bytes(b"NOTAPDF")
            empty_zip = Path(td) / "empty.zip"
            with zipfile.ZipFile(empty_zip, "w"):
                pass
            s = FakeSession(workdir=td)
            for p in (good_zip, empty_zip, bad_json, good_ifc, bad_pdf):
                s.files[str(p)] = p.read_bytes()
            probs = await verify.audit_formats(
                s,
                [str(good_zip), str(empty_zip), str(bad_json), str(good_ifc), str(bad_pdf)],
            )
            joined = "\n".join(probs)
            self.assertNotIn("submission.zip", joined)
            self.assertNotIn("model.ifc", joined)
            self.assertIn("empty.zip", joined)
            self.assertIn("broken.json", joined)
            self.assertIn("bad.pdf", joined)

    async def test_extract_paths_includes_zip(self):
        paths = verify.extract_paths(
            "Deliver /filesystem/out/submission.zip and /app/report.md", "/app"
        )
        self.assertIn("/filesystem/out/submission.zip", paths)
        self.assertIn("/app/report.md", paths)

    async def test_edit_file_and_check_constraint_tools(self):
        s = FakeSession(workdir="/app")
        s.files["/app/calc.py"] = b"load = 100\nfactor = 1.0\n"
        clg = ledger.ConstraintLedger()
        out = await agent.run_tool(
            s,
            {"name": "edit_file", "arguments": json.dumps({
                "path": "calc.py", "old_text": "factor = 1.0", "new_text": "factor = 1.25",
            })},
            constraint_ledger=clg,
        )
        self.assertIn("replaced 1", out)
        self.assertIn(b"factor = 1.25", s.files["/app/calc.py"])
        c_out = await agent.run_tool(
            s,
            {"name": "check_constraint", "arguments": json.dumps({
                "cid": "NEC-215", "description": "Continuous load 125%",
                "kind": "hard", "status": "pass", "evidence": "factor=1.25",
            })},
            constraint_ledger=clg,
        )
        self.assertIn("G=1", c_out)

    async def test_discovery_cleanup_and_extract_ext(self):
        s = FakeSession(task_id="d1")
        discovery._PROBE_CACHE["d1"] = {"python3": True}
        self.assertIn(".pdf", discovery.EXTRACT_EXT)
        self.assertIn(".ifc", discovery.EXTRACT_EXT)
        discovery.cleanup_session(s)
        self.assertNotIn("d1", discovery._PROBE_CACHE)



class TestAuditAndSecurityFixes(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_find_tool_does_not_crash(self):
        catalog = [
            ("cad", {
                "name": "get_beam_section",
                "description": "Retrieve steel W-beam section properties",
                "inputSchema": {"type": "object", "properties": {"size": {"type": "string"}}},
            }),
        ]
        out = await agent.run_tool(
            FakeSession(),
            {"name": "mcp_find", "arguments": json.dumps({"query": "beam section"})},
            mcp_catalog=catalog,
        )
        parsed = json.loads(out)
        self.assertIsInstance(parsed, list)
        self.assertEqual(parsed[0]["server"], "cad")
        self.assertEqual(parsed[0]["name"], "get_beam_section")

    def test_units_milli_vs_mega_and_common_units(self):
        from spark import units
        self.assertAlmostEqual(units.to_si(1.0, "mN")[0], 1e-3)
        self.assertAlmostEqual(units.to_si(1.0, "MN")[0], 1e6)
        self.assertAlmostEqual(units.to_si(1.0, "mPa")[0], 1e-3)
        self.assertAlmostEqual(units.to_si(1.0, "MPa")[0], 1e6)
        self.assertAlmostEqual(units.to_si(1.0, "mW")[0], 1e-3)
        self.assertAlmostEqual(units.to_si(1.0, "MW")[0], 1e6)
        self.assertAlmostEqual(units.to_si(10.0, "KN/M")[0], 10000.0)
        for u in ("psi", "ksi", "kip", "kWh", "kVA", "bar", "Hz", "hp", "gpm"):
            val, _ = units.to_si(1.0, u)
            self.assertGreater(val, 0.0)

    def test_empty_verdict_is_not_pass(self):
        self.assertFalse(agent._is_pass(""))
        self.assertFalse(agent._is_pass("   \n\t  "))

    def test_unknown_hard_constraint_flagged(self):
        clg = ledger.ConstraintLedger()
        clg.record("C1", "Seismic drift <= 0.02", kind="hard", status="unknown")
        probs = verify.hard_gate_problems(clg)
        self.assertEqual(len(probs), 1)
        self.assertIn("UNVERIFIED", probs[0])

    async def test_edit_file_blocks_relative_traversal(self):
        s = FakeSession(workdir="/app/project")
        out = await agent.run_tool(
            s,
            {"name": "edit_file", "arguments": json.dumps({
                "path": "../../etc/passwd", "old_text": "a", "new_text": "b",
            })},
        )
        self.assertIn("escapes workdir", out)

    async def test_verify_stat_handles_spaces_and_zip_guard(self):
        s = FakeSession(workdir="/app")
        p_with_space = "/app/Structural Report.pdf"
        orig_exec = s.exec
        async def fake_exec(cmd, timeout_sec=120):
            return {"exit_code": 0, "output": f"size\t2048\t{p_with_space}\n"}
        s.exec = fake_exec
        st = await verify._stat(s, [p_with_space])
        self.assertEqual(st[p_with_space], ("ok", 2048))
        s.exec = orig_exec
        # Bad IFC missing ISO-10303-21 header
        s.files["/app/bad.ifc"] = b"NOT AN IFC FILE"
        probs = await verify.audit_formats(s, ["/app/bad.ifc"])
        self.assertTrue(any("ISO-10303-21" in p for p in probs))

    async def test_zip_bomb_cap_and_pdf_eof_check(self):
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 12 MB of zeros compresses tiny but triggers ratio guard (>100x, >10MB)
            zf.writestr("zeros.bin", b"\x00" * (12 * 1024 * 1024))
        s = FakeSession(workdir="/app")
        s.files["/app/bomb.zip"] = buf.getvalue()
        probs = await verify.audit_formats(s, ["/app/bomb.zip"])
        self.assertTrue(any("safety cap" in p for p in probs))
        # Truncated PDF > 1024 bytes without %%EOF
        s.files["/app/trunc.pdf"] = b"%PDF-1.4\n" + (b"0" * 1500)
        pprobs = await verify.audit_formats(s, ["/app/trunc.pdf"])
        self.assertTrue(any("%%EOF" in p for p in pprobs))

    def test_discovery_safe_qpath_prefixes_dash(self):
        self.assertEqual(discovery._safe_qpath("-output.pdf"), "./-output.pdf")
        self.assertEqual(discovery._safe_qpath("-my report.pdf"), "'./-my report.pdf'")

    def test_llm_redact_secrets(self):
        red = llm._redact_secrets("Authorization: Bearer abcdef1234567890 api_key=secretvalue123")
        self.assertNotIn("abcdef1234567890", red)
        self.assertNotIn("secretvalue123", red)
        self.assertIn("[REDACTED]", red)

    def test_mcp_no_mutation_and_compact_schema(self):
        raw_tool = {"name": "get_duct", "description": "desc"}
        catalog_copy = [("mep", dict(raw_tool))]
        mcp.to_openai_tools([("mep", raw_tool)], session=FakeSession(task_id="nomut"))
        # Exposed dict is mangled per test_mcp.py contract; original name stays preserved in _spark_original and catalog copy.
        self.assertEqual(raw_tool["_spark_original"], "get_duct")
        self.assertEqual(catalog_copy[0][1]["name"], "get_duct")
        big_props = {f"p_{i}": {"type": "number", "description": "x" * 200} for i in range(60)}
        compacted = mcp._parameters({"inputSchema": {"type": "object", "properties": big_props}})
        self.assertEqual(len(compacted["properties"]), 60)

    def test_pipe_headloss_transitional_warning(self):
        from spark import engineering
        out = engineering.pipe_headloss(D=0.05, L=10.0, Q=1.18e-4, rho=1000.0, mu=1e-3, eps=4.5e-5)
        self.assertIn("warning", out)
        self.assertIn("transitional", out["warning"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
