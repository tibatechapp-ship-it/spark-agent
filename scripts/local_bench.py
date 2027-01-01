#!/usr/bin/env python3
"""Local benchmark: runs the real SPARK pipeline over small offline tasks
and scores deliverables against hand-verified ground truth.

This is the repeatable 2027-01-01 review methodology, packaged: any
OpenAI-compatible endpoint (the competition proxy, or a local model
server) drives the full orient -> plan -> work -> verify -> fix pipeline
through a FakeSession-backed container; the scorer then checks the
deliverables the way the review did (numbers within tolerance, file
formats, types). It is a regression harness for harness changes, not a
substitute for the gated dev set.

Usage:
  python3 scripts/local_bench.py --base-url http://127.0.0.1:8000/v1 \\
      --model my-model [--tasks beam,elec] [--timeout 900] \\
      [--out artifacts/local_bench.json]

The scorer alone runs with no endpoint at all:
  python3 scripts/local_bench.py --score-only artifacts/local_bench.json
"""

import argparse
import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

BEAM_INSTRUCTION = """Beam B-12 is simply supported, span L = 6.0 m, under a
uniformly distributed load w = 12.0 kN/m. Section: E = 200 GPa,
I = 49.1e6 mm^4. Deflection limit L/250.

Deliver results.json with keys reaction_kN_endA, reaction_kN_endB,
max_moment_kNm, midspan_deflection_mm, deflection_limit_mm,
deflection_ok (boolean, JSON booleans and numbers), and design_memo.md
with the values, units, and the governing formulas."""
BEAM_FILES = {"loads.txt": "w = 12.0 kN/m, L = 6.0 m\n",
              "section.txt": "E = 200 GPa, I = 49.1e6 mm^4\n"}
BEAM_TRUTH = {"reaction_kN_endA": 36.0, "reaction_kN_endB": 36.0,
              "max_moment_kNm": 54.0, "midspan_deflection_mm": 20.6,
              "deflection_limit_mm": 24.0}

ELEC_INSTRUCTION = """Panel schedule (panel_schedule.csv): five equipment
rows, column continuous is Y/N. Sizing rules (rules.md): design load =
connected x 1.25 for continuous else x 1.0; service 400 V three-phase,
pf 0.90; current I = P_design / (sqrt(3) x V x pf).

Deliver load_calc.csv (header equipment,connected_kW,continuous,design_kW,
rows in schedule order, then a TOTAL row) and load_summary.md stating the
total connected load, total design load, and the service current."""
ELEC_FILES = {
    "panel_schedule.csv": (
        "equipment,connected_kW,continuous\n"
        "Lighting circuits L1,24.0,Y\n"
        "Receptacles R1,18.5,N\n"
        "HVAC AHU-1,36.0,N\n"
        "Kitchen equipment K1,22.5,Y\n"
        "Elevator pump P2,11.0,N\n"
    ),
    "rules.md": "design = connected x 1.25 if continuous else connected\n"
                "I = P / (sqrt(3) x 400 x 0.90), P in W\n",
}
ELEC_CONNECTED = [24.0, 18.5, 36.0, 22.5, 11.0]
ELEC_CONTINUOUS = [True, False, False, True, False]
ELEC_DESIGN = [c * (1.25 if k else 1.0) for c, k in zip(ELEC_CONNECTED,
                                                        ELEC_CONTINUOUS)]
ELEC_TOTAL_DESIGN = sum(ELEC_DESIGN)
ELEC_CURRENT = ELEC_TOTAL_DESIGN * 1e3 / (math.sqrt(3) * 400 * 0.90)

CODE_INSTRUCTION = """Write markdown_table.py (stdlib-only): parse_table(text)
returns the first table's body rows (the separator row is never data);
parse_tables(text) returns all tables; table_to_json(text, has_header=True)
maps header->values, else col_i keys. Handle escaped pipes \\|, ragged
rows, and a text with no table (empty result, no exception). Also write
test_markdown_table.py with at least 6 unittest tests and tests_report.txt
holding the captured `python3 -m unittest` output. The delivered suite
must pass."""
CODE_FILES = {"README.md": "Markdown table parser utility.\n"}

TASKS = {
    "beam": (BEAM_INSTRUCTION, BEAM_FILES),
    "elec": (ELEC_INSTRUCTION, ELEC_FILES),
    "code": (CODE_INSTRUCTION, CODE_FILES),
}


# ------------------------------------------------------------------ session
# A minimal taskbridge.Session stand-in (tests/conftest.py owns the full
# FakeSession; scripts may not import test internals, so the bench carries
# its own copy of just the surface the pipeline touches).
class _Container:
    """Local task container: real file IO, bounded exec, protocol limits."""

    READ_CAP = 10_000_000
    MAX_OUTPUT = 100_000
    EXEC_TIMEOUT_CAP = 30.0

    def __init__(self, workdir, instruction, agent_timeout_sec):
        self.workdir = str(workdir)
        self.instruction = instruction
        self.mcp_servers = []
        self.limits = {}
        self.final_message = ""
        self.cancelled = asyncio.Event()
        self.logs = []
        self.usages = []
        self._deadline = time.monotonic() + agent_timeout_sec

    def time_left(self):
        return self._deadline - time.monotonic()

    async def exec(self, command, timeout_sec=120):
        import asyncio as _aio

        timeout = min(float(timeout_sec or 120), self.EXEC_TIMEOUT_CAP)
        proc = await _aio.create_subprocess_exec(
            "bash", "-c", command, cwd=self.workdir,
            stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.STDOUT,
            start_new_session=True)
        try:
            out, _ = await _aio.wait_for(proc.communicate(), timeout)
        except _aio.TimeoutError:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            return {"exit_code": 124, "output": "timed out",
                    "truncated": False, "timed_out": True}
        data = out.decode("utf-8", "replace")
        if len(data) > self.MAX_OUTPUT:
            half = self.MAX_OUTPUT // 2
            data = data[:half] + "\n[... truncated ...]\n" + data[-half:]
        return {"exit_code": proc.returncode, "output": data,
                "truncated": False, "timed_out": False}

    async def read_file(self, path):
        full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
        if not os.path.isfile(full):
            import taskbridge
            raise taskbridge.TaskError(f"no such file: {path}")
        data = Path(full).read_bytes()
        if len(data) > self.READ_CAP:
            import taskbridge
            raise taskbridge.TaskError(f"{path} is over the 10 MB read cap")
        return data

    async def write_file(self, path, data, append=False):
        full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
        payload = data.encode() if isinstance(data, str) else bytes(data)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "ab" if append else "wb") as fh:
            fh.write(payload)
        return os.path.getsize(full)

    async def http(self, url, method="POST", headers=None, body=b"",
                   timeout_sec=120):
        import taskbridge
        raise taskbridge.TaskError("no MCP servers in the bench container")

    async def log(self, text):
        self.logs.append(str(text))

    async def usage(self, model, input_tokens=0, output_tokens=0,
                    cache_read_tokens=0):
        self.usages.append({"model": model, "input_tokens": input_tokens,
                            "output_tokens": output_tokens,
                            "cache_read_tokens": cache_read_tokens})


# ------------------------------------------------------------------ scoring
def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _within(value, target, tol=0.02):
    return value is not None and target != 0 and \
        abs(value - target) / abs(target) <= tol


def score_beam(container):
    checks = []
    data = None
    results = Path(container) / "results.json"
    if results.exists():
        try:
            data = json.loads(_read(results))
        except ValueError:
            checks.append(("results.json unparseable", 0))
    else:
        checks.append(("results.json missing", 0))
    if isinstance(data, dict):
        for key, target in BEAM_TRUTH.items():
            value = data.get(key)
            value = value if isinstance(value, (int, float)) else None
            checks.append((key, 2 if _within(value, target) else 0))
        ok = data.get("deflection_ok")
        checks.append(("deflection_ok bool", 2 if ok is True else 0))
        for key in ("reaction_kN_endA", "max_moment_kNm"):
            # always scored: the json-types gate defect (numeric strings)
            checks.append((f"{key} numeric type",
                           2 if isinstance(data.get(key), (int, float))
                           else 0))
    memo = _read(Path(container) / "design_memo.md")
    checks.append(("design_memo.md present", 1 if len(memo) > 100 else 0))
    return checks, 17


def score_elec(container):
    checks = []
    rows = [ln.split(",") for ln in _read(Path(container) / "load_calc.csv")
            .strip().splitlines()[1:] if ln.strip()]
    total = next((r for r in rows if r and r[0].strip().upper() == "TOTAL"),
                 None)
    items = [r for r in rows if r and r[0].strip().upper() != "TOTAL"]
    checks.append(("5 item rows", 1 if len(items) == 5 else 0))
    for i, (row, expected) in enumerate(zip(items, ELEC_DESIGN)):
        try:
            checks.append((f"design row{i}",
                           2 if _within(float(row[3]), expected) else 0))
        except (IndexError, ValueError):
            checks.append((f"design row{i} unparseable", 0))
    if total:
        try:
            checks.append(("TOTAL design",
                           3 if _within(float(total[3]), ELEC_TOTAL_DESIGN)
                           else 0))
        except (IndexError, ValueError):
            checks.append(("TOTAL unparseable", 0))
    else:
        checks.append(("TOTAL row missing", 0))
    memo = _read(Path(container) / "load_summary.md")
    current_ok = any(_within(float(s), ELEC_CURRENT)
                     for s in re.findall(r"\d+\.?\d*", memo))
    checks.append(("service current in memo", 2 if current_ok else 0))
    checks.append(("load_summary.md present", 1 if len(memo) > 60 else 0))
    return checks, 17


def score_code(container):
    checks = []
    module = Path(container) / "markdown_table.py"
    if not module.exists():
        return [("markdown_table.py missing", 0)], 6
    tmp = tempfile.mkdtemp(prefix="bench_code_")
    try:
        shutil.copy(module, Path(tmp) / "markdown_table.py")
        (Path(tmp) / "probe.py").write_text(
            "import markdown_table as mt\n"
            "r = mt.parse_table('| a | b |\\n|---|---|\\n| 1 | 2 |')\n"
            "assert r == [['1', '2']], r\n"
            "r = mt.parse_table('| a | b |\\n|---|---|\\n| x\\\\|y | 2 |')\n"
            "assert r == [['x|y', '2']], r\n"
            "assert mt.parse_tables('| a |\\n|---|\\n| 1 |\\n\\ntext\\n\\n"
            "| b |\\n|---|\\n| 2 |') and len(mt.parse_tables('| a |\\n"
            "|---|\\n| 1 |\\n\\ntext\\n\\n| b |\\n|---|\\n| 2 |')) == 2\n"
            "assert mt.parse_table('no table') == []\n"
            "j = mt.table_to_json('| a | b |\\n|---|---|\\n| 1 | 2 |',"
            " has_header=True)\n"
            "assert j == [{'a': '1', 'b': '2'}], j\n"
            "print('PROBE_OK')\n")
        import subprocess
        proc = subprocess.run([sys.executable, "probe.py"], cwd=tmp,
                              capture_output=True, text=True, timeout=60)
        passed = "PROBE_OK" in (proc.stdout or "")
        checks.append(("functional probe", 4 if passed else 0))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = _read(Path(container) / "tests_report.txt")
    checks.append(("tests_report.txt present", 1 if len(report) > 30 else 0))
    import re
    checks.append(("report shows a green run",
                   1 if re.search(r"\bOK\b|passed", report, re.I) else 0))
    return checks, 6


SCORERS = {"beam": score_beam, "elec": score_elec, "code": score_code}


# ------------------------------------------------------------------ running
async def run_task(name, instruction, files, base_url, model, timeout):
    os.environ["OPENAI_BASE_URL"] = base_url
    os.environ["OPENAI_API_KEY"] = os.environ.get("OPENAI_API_KEY", "bench")
    os.environ["MODEL_NAME"] = model
    os.environ.setdefault("SPARK_STREAM", "0")

    import taskbridge  # noqa: E402
    from spark import agent  # noqa: E402

    container = tempfile.mkdtemp(prefix=f"bench_{name}_")
    for fname, content in files.items():
        (Path(container) / fname).write_text(content, encoding="utf-8")
    session = _Container(container, instruction, timeout)
    t0 = time.monotonic()
    status = "ok"
    try:
        await asyncio.wait_for(agent.solve(session), timeout + 300)
    except Exception as exc:  # noqa: BLE001  (bench reports, never raises)
        status = f"error: {type(exc).__name__}: {exc}"
    wall = time.monotonic() - t0
    checks, maximum = SCORERS[name](container)
    return {
        "task": name, "status": status, "wall_sec": round(wall, 1),
        "in_time": wall <= timeout,
        "score": sum(p for _, p in checks), "max": maximum,
        "checks": checks, "container": container,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL"))
    parser.add_argument("--model", default=os.environ.get("MODEL_NAME", "bench"))
    parser.add_argument("--tasks", default="beam,elec,code")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--out", default="artifacts/local_bench.json")
    parser.add_argument("--score-only", default=None,
                        help="re-score an earlier run's containers")
    args = parser.parse_args()

    if args.score_only:
        earlier = json.loads(Path(args.score_only).read_text())
        for run in earlier["runs"]:
            checks, maximum = SCORERS[run["task"]](run["container"])
            run["checks"], run["score"], run["max"] = checks, \
                sum(p for _, p in checks), maximum
        Path(args.out).write_text(json.dumps(earlier, indent=1))
        _print(earlier)
        return
    if not args.base_url:
        parser.error("--base-url (or OPENAI_BASE_URL) is required without"
                     " --score-only")

    runs = []
    for name in args.tasks.split(","):
        name = name.strip()
        if name not in TASKS:
            parser.error(f"unknown task {name!r}; known: {', '.join(TASKS)}")
        instruction, files = TASKS[name]
        runs.append(asyncio.run(run_task(name, instruction, files,
                                         args.base_url, args.model,
                                         args.timeout)))
    report = {"runs": runs}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1))
    _print(report)


def _print(report):
    total = maximum = 0
    for run in report["runs"]:
        pct = round(100 * run["score"] / max(1, run["max"]), 1)
        print(f"{run['task']}: {run['score']}/{run['max']} ({pct}%)"
              f" wall={run['wall_sec']}s in_time={run['in_time']}"
              f" [{run['status']}]")
        for label, points in run["checks"]:
            print(f"   - {label}: {points}")
        total += run["score"]
        maximum += run["max"]
    print(f"TOTAL: {total}/{maximum}"
          f" ({round(100 * total / max(1, maximum), 1)}%)")


if __name__ == "__main__":
    main()
