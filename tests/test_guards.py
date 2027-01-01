"""Guards on uninspected verdicts, read-only roles, inputs and fix rounds."""
import pytest

import asyncio
import json

from conftest import FakeModel, FakeSession, reply
from spark import context, discovery, guards, pipeline, runner, tools


def call(name, **args):
    return reply(calls=[(name, args)])


def run(monkeypatch, tmp_path, task, script, gaps=None):
    async def checks(*_a, **_k):
        return list(gaps.pop(0)) if gaps else []

    monkeypatch.setattr(pipeline.verify, "verify_deliverables", checks)
    session = FakeSession(workdir=tmp_path, instruction=task)
    model = FakeModel(script)
    state = {"files": set(), "solves": [], "last_gaps": []}

    async def go():
        paths = await discovery.inventory(session)
        return await pipeline._run_pipeline(
            session, model, task, paths, "", [], {}, [], None, None, state,
            lambda s: 0, lambda w: True)

    out = asyncio.run(go())
    assert model.exhausted == 0
    return out, state, model


WRITE = call("write_file", path="report.md", content="draft 1")
READ = call("read_file", path="report.md")


# (a) verifier

@pytest.mark.usefixtures('strict_gates')
def test_blind_pass_is_not_a_clean_pass(monkeypatch, tmp_path):
    out, state, model = run(monkeypatch, tmp_path, "Write report.md.", [
        reply("plan"), WRITE, reply("done"), reply("PASS"), reply("PASS")])
    assert "without opening any file" in model.messages_seen[-1][-1]["content"]
    rec = state["fix_rounds"][-1]
    assert rec["disposition"] == "uninspected_pass" and rec["uninspected_pass"]
    assert "Verification: not confirmed" in out and "passed" not in out


@pytest.mark.usefixtures('strict_gates')
def test_pass_after_opening_counts(monkeypatch, tmp_path):
    out, state, _ = run(monkeypatch, tmp_path, "Write report.md.", [
        reply("plan"), WRITE, reply("done"), reply("PASS"), READ, reply("PASS")])
    assert state["fix_rounds"][-1]["disposition"] == "pass"
    assert "Verification: passed" in out


def test_inspection_detection():
    for name, args, result, want in [
    ("read_file", {"path": "a"}, "text", True),
    ("read_file", {"path": "a"}, "error: missing", False),
    ("bash", {"command": "ls -la && echo ok"}, "exit code 0\na", False),
    ("bash", {"command": "cd x; head -5 a.csv"}, "exit code 0\n1", True),
    ("bash", {"command": "cat a"}, "exit code 1\ncat: a: No such file", False),
    ("solve_engineering", {}, "{}", False),
]:
        assert guards.inspected(name, args, result) is want


# (b) read-only planner

def test_writes_are_refused():
    for command in [
    "echo hi > out.txt", "cat a >> b", "cat > o.md <<EOF\nhello\nEOF",
    "ls; rm -f a", "mkdir -p out", "cat a | tee b", "sed -i 's/a/b/' f",
    "find . -name '*.x' -delete", "find . -exec rm {} \\;", "echo $(touch x)",
    "bash -c 'cp a b'", "python3 -c \"open('o','w').write('x')\"",
    "python3 - <<'EOF'\nfrom pathlib import Path\nPath('o').write_text('x')\nEOF",
    "python3 run.py", "pdftotext a.pdf", "unzip a.zip", "sort -o f f",
    "awk '{print > \"o\"}' f", "xargs -I {} mv {} /tmp",
]:
        assert guards.write_reason(command)


def test_reads_are_allowed():
    for command in [
    "ls -la", "cat docs/a.md | head -20", "grep -n 'a > b' f 2>/dev/null",
    "find . -type f 2>&1 | sort | uniq -c", "pdftotext -layout a.pdf - | head",
    "unzip -p a.docx word/document.xml", "awk '$2 > 5 {print $1}' f",
    "sed -n '1,20p' f", "for f in *.csv; do wc -l \"$f\"; done",
    "python3 -c \"import json; d=json.load(open('a.json')); print(d['a'] > 2)\"",
    "python3 - <<'EOF'\nimport sys\nwith open('a.csv', 'r') as f:\n"
    "    sys.stdout.write(f.read())\nEOF",
    "cd sub && head -c 100 f", "echo $((2 > 1))", "tar -tf a.tar",
    "cat f | python3 -m json.tool",
]:
        assert guards.write_reason(command) is None


def test_planner_cannot_write(monkeypatch, tmp_path):
    _, _, model = run(monkeypatch, tmp_path, "Write report.md.", [
        call("bash", command="echo x > report.md"),
        call("write_file", path="report.md", content="x"),
        reply("plan"), WRITE, reply("done"), READ, reply("PASS")])
    assert "read-only" in model.messages_seen[1][-1]["content"]
    assert "read-only" in model.messages_seen[2][-1]["content"]
    assert (tmp_path / "report.md").read_text() == "draft 1"


def test_worker_shell_still_writes(tmp_path):
    session = FakeSession(workdir=tmp_path)
    ctx = context.Context("s", "t")
    ctx.on_tool = lambda *a: None
    model = FakeModel([call("bash", command="echo x > o"), reply("ok")])
    asyncio.run(runner.run_role(session, model, ctx, tools.TOOLS, 0))
    assert (tmp_path / "o").exists()


# (c) declared inputs

TASK = ("## Inputs\n\n- `site.json`: geometry.\n- `docs/spec.md`: rules.\n"
        "- `old.csv`: unusable in this run.\n- `helper.py`: client.\n"
        "- `output/model.json`: starter.\n\n## Expected output\n\n"
        "Submit `output/model.json`.\n")
FILES = ["site.json", "docs/spec.md", "old.csv", "helper.py", "output/model.json"]


def test_declared_inputs_from_section():
    files, folder = guards.declared_inputs(TASK, FILES, ["output/model.json"])
    assert files == ["site.json", "docs/spec.md"] and not folder


def test_declared_inputs_from_cue_and_folder():
    text = "You are working in `/fs/p`. Docs are there (read `task.md` first)."
    assert guards.declared_inputs(text, ["p/task.md"], [], "/fs")[0] == ["p/task.md"]
    text = "Intro.\n\nInputs (under input/)\n\nSeven sheets.\n\nGoal\n\nBuild it."
    assert guards.declared_inputs(text, ["input/a.png", "b.txt"]) == (
        [], ["input/a.png"])
    assert guards.declared_inputs("Write report.md.", ["report.md"],
                                  ["report.md"]) == ([], [])


def test_input_tracker_credits_indirect_reads():
    tracker = guards.InputTracker(["site.json", "docs/spec.md"])
    tracker.observe("bash", {"command": "ls site.json"})
    tracker.observe("write_file", {"path": "r.md", "content": "see site.json"})
    assert len(tracker.missing()) == 2
    tracker.observe("write_file", {"path": "go.py", "content": "open('site.json')"})
    tracker.observe("bash", {"command": "python3 go.py"})
    assert tracker.missing() == ["docs/spec.md"]
    tracker.observe("bash", {"command": "cat docs/*.md"})
    assert tracker.objection() is None


def test_worker_is_sent_back_for_unread_input(monkeypatch, tmp_path):
    (tmp_path / "loads.csv").write_text("a,1\n")
    task = "## Inputs\n- `loads.csv`\n\n## Deliverable\nWrite `report.md`."
    _, _, model = run(monkeypatch, tmp_path, task, [
        call("read_file", path="loads.csv"), reply("plan"),
        WRITE, reply("done"), call("read_file", path="loads.csv"),
        reply("done again"), READ, reply("PASS")])
    assert "loads.csv" in model.messages_seen[4][-1]["content"]


# (d) fix rounds

def test_unchanged_fix_round_is_sent_back(monkeypatch, tmp_path):
    _, state, model = run(monkeypatch, tmp_path, "Write report.md.", [
        reply("plan"), WRITE, reply("done"), reply("1. gap"),
        reply("Updated report.md: draft 2"),
        call("write_file", path="report.md", content="draft 2"),
        reply("fixed"), READ, reply("PASS")])
    assert "None of your deliverables changed" in json.dumps(model.messages_seen[5])
    assert (tmp_path / "report.md").read_text() == "draft 2"
    assert "unchanged_after_fix" not in state["fix_rounds"][-1]


@pytest.mark.usefixtures('strict_gates')
def test_persistently_unchanged_fix_is_reported(monkeypatch, tmp_path):
    out, state, _ = run(monkeypatch, tmp_path, "Write report.md.", [
        reply("plan"), WRITE, reply("done"), reply("1. gap"),
        reply("fixed it"), WRITE, reply("fixed it"), reply("1. gap"),
        reply("fixed"), reply("fixed")], gaps=[["bad"], ["bad"]])
    assert state["fix_rounds"][-1]["unchanged_after_fix"]
    assert "left the deliverables unchanged" in out


# Final review regressions

def py(code):
    return "python3 - <<'EOF'\n" + code + "\nEOF"


def test_common_inspection_is_allowed():
    for command in [
        "pip list", "pip3 show ezdxf | head", "python3 -m pip freeze",
        "command -v soffice libreoffice", "git log --oneline -5",
        "python3 -m zipfile -l a.zip", "unzip -Z1 a.zip", "gzip -dc a.gz",
        "pdfimages -list a.pdf", "yq -o json . a.yaml",
        "awk '{print $1 \" > \" $2}' f", "awk '{print ($1 > 5)}' f",
        "python3 <<< 'print(1)'", "python3 -uc 'print(1)'",
        py("print(df.to_csv(index=False))"),
        py("print(df.rename(columns={'a': 'b'}).to_json(orient='records'))"),
        py("print(df['x'].str.extract(r'(\\d+)'))"),
        py("json.dump(d, sys.stdout, indent=2)"),
        py("import importlib.util, shutil\n"
           "print(importlib.util.find_spec('ezdxf'), shutil.which('gs'))"),
    ]:
        assert guards.write_reason(command) is None, command


def test_lookalike_writes_stay_refused():
    for command in [
        "pip install x", "python3 -m pip install x", "git checkout .",
        "git log --output=f", "gzip a", "command rm a", "yq -i .a=1 f",
        "xmllint -o out f", "python3 <<< \"open('o','w')\"",
        "awk '{print $1 | \"sh\"}' f", "source ./setup.sh",
        py("df.to_csv('o.csv')"), py("df.to_json(path_or_buf='o')"),
        py("os.rename('a', 'b')"), py("Path('a').rename('b')"),
        py("json.dump(d, fh)"), py("import shutil\nshutil.copy('a', 'b')"),
        py("import importlib\nimportlib.import_module('x')"), py("eval('1')"),
        py("z.extract('a')"),
    ]:
        assert guards.write_reason(command), command


def test_guard_parsing_stays_bounded():
    import time
    start = time.monotonic()
    blob = "a" * 60000
    guards.InputTracker(["x.csv"]).observe("bash", {"command": "cat " + blob + " *"})
    guards.declared_inputs(blob, ["x.csv"])
    guards.write_reason("awk '" + "print " * 20000 + "' f")
    assert guards.reads_content("$(" * 3000)
    assert time.monotonic() - start < 5


def test_more_indirect_reads_are_credited():
    for command in ["cat docs/*", "grep -n -r load .",
                    py("import glob\nx = a*b\nglob.glob(p)")]:
        tracker = guards.InputTracker(["docs/spec.md"])
        tracker.observe("bash", {"command": command})
        assert not tracker.missing(), command
    tracker = guards.InputTracker(["docs/spec.md", "b.csv"])
    tracker.observe("write_file", {"path": "util.py", "content": "open('spec.md')"})
    tracker.observe("write_file", {"path": "go.py", "content": "import util"})
    tracker.observe("bash", {"command": "python3 go.py"})
    tracker.observe("record_fact", {"source": "b.csv"})
    assert not tracker.missing()


def test_output_sections_are_not_inputs():
    text = "Inputs:\n- a.csv\nOutputs:\n- b.csv\n"
    assert guards.declared_inputs(text, ["a.csv", "b.csv"])[0] == ["a.csv"]
    text = "## Inputs and outputs\n- a.csv\n"
    assert guards.declared_inputs(text, ["a.csv"])[0] == []


SUMMARY = "1. Deliverables: report.md. 2. Key results: 12 kN. " * 6


def test_short_reply_to_reminder_keeps_summary(monkeypatch, tmp_path):
    (tmp_path / "loads.csv").write_text("a,1\n")
    task = "## Inputs\n- `loads.csv`\n\n## Deliverable\nWrite `report.md`."
    out, _, model = run(monkeypatch, tmp_path, task, [
        reply("plan"), WRITE, reply(SUMMARY), reply("Used it earlier."),
        READ, reply("PASS")])
    assert "complete summary" in model.messages_seen[3][-1]["content"]
    assert SUMMARY.strip() in out and "Used it earlier." in out


def test_summary_survives_failure_after_reminder():
    async def guard(_):
        return guards.Reminder("look again")

    ctx = context.Context("s", "t")
    ctx.finish_guard = guard
    model = FakeModel([reply(SUMMARY), call("bash", command="true"),
                       reply(""), reply(""), reply(""), reply("")])
    out = asyncio.run(runner.run_role(FakeSession(), model, ctx, tools.TOOLS, 0,
                                      final=True))
    assert out == SUMMARY


def test_nonzero_inspection_and_unknown_writers():
    assert guards.inspected("bash", {"command": "cat a | head"},
                            "exit code 141\nrow")
    assert not guards.inspected("bash", {"command": "nope a"},
                                "exit code 127\nnope: not found")
    assert guards.may_write("./generate --all")
    assert not guards.may_write("cat a | grep b")


@pytest.mark.usefixtures('strict_gates')
def test_later_real_fix_clears_stale_note(monkeypatch, tmp_path):
    out, state, _ = run(monkeypatch, tmp_path, "Write report.md.", [
        reply("plan"), WRITE, reply("done"), reply("1. gap"),
        reply("fixed"), reply("fixed"), reply("1. gap"),
        call("write_file", path="report.md", content="draft 2"), reply("ok")])
    assert "unchanged_after_fix" not in state["fix_rounds"][-1]
    assert "not re-checked" in out and "unchanged" not in out
