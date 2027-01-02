"""Input digest: quoted supersession and revision signals, and wiring.

Unit tests for :mod:`spark.input_digest` (a superseded line is quoted
verbatim with the right kind, clean text yields nothing, the cap keeps
supersede first, an Arabic cancellation line is caught, repeated lines
dedupe per file but not across files) plus end-to-end tests that the
pipeline prepends the rendered notice to the planner's and worker's
message — never the verifier's — and that ``SPARK_INPUT_DIGEST=0``
leaves every prompt untouched.
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # pylint: disable=wrong-import-position
import taskbridge  # pylint: disable=wrong-import-position

from spark import input_digest  # pylint: disable=wrong-import-position
from spark import llm as llm_mod  # pylint: disable=wrong-import-position
from spark.agent import solve  # pylint: disable=wrong-import-position


class FakeSession:
    """A taskbridge.Session double backed by a real directory and bash."""

    def __init__(self, instruction="Do the task.", workdir=None, budget=None):
        self.instruction = instruction
        self.workdir = workdir or str(Path.cwd())
        self.mcp_servers = []
        self.limits = {} if budget is None else {"agent_timeout_sec": budget}
        self.deadline = None if budget is None else time.monotonic() + budget
        self.final_message = ""
        self.cancelled = asyncio.Event()
        self.logs = []
        self.usage_reports = []
        self.commands = []
        self.files_read = []

    def time_left(self):
        return None if self.deadline is None else self.deadline - time.monotonic()

    async def exec(self, command, timeout_sec=120):
        self.commands.append(command)
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=self.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(proc.communicate(), timeout_sec)
        return {
            "exit_code": proc.returncode,
            "output": output.decode("utf-8", "replace"),
            "truncated": False,
            "timed_out": False,
        }

    def _resolve(self, path):
        p = Path(path)
        return p if p.is_absolute() else Path(self.workdir) / p

    async def read_file(self, path):
        self.files_read.append(path)
        p = self._resolve(path)
        if not p.is_file():
            raise taskbridge.TaskError(f"no such file: {path}")
        return p.read_bytes()

    async def write_file(self, path, content, append=False):
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode() if isinstance(content, str) else content
        if append and p.exists():
            data = p.read_bytes() + data
        p.write_bytes(data)
        return len(data)

    async def log(self, text):
        self.logs.append(text)

    async def usage(self, model, input_tokens, output_tokens, cached):
        self.usage_reports.append((model, input_tokens, output_tokens, cached))


class FakeModel:
    """Replaces llm.make_client with scripted Replies."""

    def __init__(self, script):
        self.script = list(script)
        self.messages_seen = []
        self.on_usage = None
        self.on_error = None
        self.time_left = None

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None):
        self.messages_seen.append([dict(m) for m in messages])
        if not self.script:
            raise AssertionError("unexpected model call")
        return self.script.pop(0)


def reply(text="", calls=None, finish_reason="stop"):
    """Builds a spark.llm.Reply with a valid assistant message as `turn`."""
    turn = {"role": "assistant", "content": text if text else None}
    if calls:
        turn["tool_calls"] = calls
    return llm_mod.Reply(
        text=text,
        tool_calls=calls or [],
        finish_reason=finish_reason,
        usage=(1, 2, 0),
        turn=turn,
    )


# ---------------------------------------------------------------------------
# scan_inputs
# ---------------------------------------------------------------------------

def test_superseded_line_quoted_verbatim_with_kind():
    signals = input_digest.scan_inputs([
        ("specs/drawing_set.txt",
         "COVER SHEET\nThis drawing is superseded by P-301 rev C.\n"),
    ])
    assert len(signals) == 1
    signal = signals[0]
    assert signal.kind == "supersede"
    assert signal.path == "specs/drawing_set.txt"
    assert signal.line_no == 2
    assert signal.quote == "This drawing is superseded by P-301 rev C."


def test_clean_text_yields_no_signals_and_empty_render():
    items = [("notes.txt", "Everything is in order here.\nNo problems.\n")]
    assert input_digest.scan_inputs(items) == []
    assert input_digest.render_digest([]) == ""


def test_cap_keeps_supersede_first():
    items = []
    for i in range(5):
        items.append((f"void_{i}.txt",
                      f"Sheet {i} is superseded by rev B-{i}.\n"))
    for i in range(45):
        items.append((f"rev_{i}.txt", f"Addendum {i} revised the loads.\n"))
    signals = input_digest.scan_inputs(items)
    assert len(signals) == 40  # the cap, not the 50 matches
    assert all(s.kind == "supersede" for s in signals[:5])
    assert signals[5].kind == "revision"


def test_arabic_cancellation_line_is_captured():
    signals = input_digest.scan_inputs([
        ("مراسلات/خطاب_إلغاء.txt",
         "سطر تمهيدي لا يحمل إشارة\nهذا المستند ملغى بموجب الخطاب اللاحق\n"),
    ])
    assert len(signals) == 1
    assert signals[0].kind == "supersede"
    assert signals[0].line_no == 2
    assert "ملغى" in signals[0].quote


def test_repeated_line_deduped_within_one_file_not_across_two():
    same = (
        "This drawing is superseded by P-401.\n"
        "Neutral line.\n"
        "This drawing is superseded by P-401.\n"
    )
    signals = input_digest.scan_inputs([("a.txt", same)])
    assert len(signals) == 1
    signals = input_digest.scan_inputs([("a.txt", same), ("b.txt", same)])
    assert len(signals) == 2
    assert {s.path for s in signals} == {"a.txt", "b.txt"}


def test_revision_kind_and_mixed_line_takes_supersede():
    signals = input_digest.scan_inputs([
        ("both.txt", "The addendum notes the void drawing is replaced.\n"),
        ("change.txt", "See RFI 114 for the clarification.\n"),
    ])
    assert [s.kind for s in signals] == ["supersede", "revision"]


def test_quote_is_cut_at_two_hundred_characters():
    line = "superseded " + "x" * 300
    signal = input_digest.scan_inputs([("long.txt", line + "\n")])[0]
    assert len(signal.quote) == 200


def test_render_format_is_neutral_and_quoted():
    signals = input_digest.scan_inputs([
        ("a.txt", "NOT FOR CONSTRUCTION\n"),
        ("b.txt", "Record set issued after Addendum 1.\n"),
    ])
    text = input_digest.render_digest(signals)
    assert text.startswith("## Input status notices")
    assert "[supersede] a.txt:1: NOT FOR CONSTRUCTION" in text
    assert "[revision] b.txt:1: Record set issued after Addendum 1." in text


def test_enabled_flag_follows_the_project_pattern(monkeypatch):
    monkeypatch.delenv("SPARK_INPUT_DIGEST", raising=False)
    assert input_digest.enabled()  # default on
    monkeypatch.setenv("SPARK_INPUT_DIGEST", "0")
    assert not input_digest.enabled()
    monkeypatch.setenv("SPARK_INPUT_DIGEST", "1")
    assert input_digest.enabled()


# ---------------------------------------------------------------------------
# pipeline wiring
# ---------------------------------------------------------------------------

def _large_project(tmp_path, cancelled_line):
    """17 text files (extraction runs at >15) with one status line."""
    for i in range(16):
        (tmp_path / f"filler_{i}.txt").write_text(f"filler note {i}\n")
    (tmp_path / "cancelled_notes.txt").write_text(
        "Plain opening line.\n" + cancelled_line + "\n")


@pytest.mark.asyncio
async def test_solve_prepends_digest_to_planner_and_worker_not_verifier(
    tmp_path, monkeypatch
):
    _large_project(tmp_path, "This drawing is superseded by rev D.")
    session = FakeSession("Summarize the project notes.",
                          workdir=str(tmp_path))
    model = FakeModel([
        reply("PLAN: read cancelled_notes.txt"),
        reply("Done, summarized the notes."),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    await solve(session)

    planner_user = model.messages_seen[0][1]["content"]
    worker_user = model.messages_seen[1][1]["content"]
    verifier_user = model.messages_seen[2][1]["content"]
    assert planner_user.startswith("## Input status notices")
    assert "[supersede] cancelled_notes.txt:2: This drawing is superseded by rev D." \
        in planner_user
    assert "Summarize the project notes." in planner_user
    assert worker_user.startswith("## Input status notices")
    assert "[supersede] cancelled_notes.txt:2:" in worker_user
    # The notice goes to the planner and the worker only — the verifier
    # reopens deliverables in a fresh context and never sees it.
    assert "Input status notices" not in verifier_user
    # The extraction happens once: no file is read a second time for the
    # retrieval index that shares the same texts.
    assert session.files_read.count("cancelled_notes.txt") == 1


@pytest.mark.asyncio
async def test_solve_with_digest_off_leaves_prompts_untouched(
    tmp_path, monkeypatch
):
    _large_project(tmp_path, "This drawing is superseded by rev D.")
    session = FakeSession("Summarize the project notes.",
                          workdir=str(tmp_path))
    model = FakeModel([
        reply("PLAN: read the notes"),
        reply("Done, summarized the notes."),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)
    monkeypatch.setenv("SPARK_INPUT_DIGEST", "0")

    await solve(session)

    for messages in model.messages_seen:
        assert "Input status notices" not in messages[1]["content"]
    assert model.messages_seen[0][1]["content"].startswith(
        "Summarize the project notes.")


@pytest.mark.asyncio
async def test_solve_with_clean_inputs_injects_nothing(
    tmp_path, monkeypatch
):
    _large_project(tmp_path, "A perfectly current drawing set.")
    session = FakeSession("Summarize the project notes.",
                          workdir=str(tmp_path))
    model = FakeModel([
        reply("PLAN: read the notes"),
        reply("Done, summarized the notes."),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    await solve(session)

    planner_user = model.messages_seen[0][1]["content"]
    assert planner_user.startswith("Summarize the project notes.")
    assert "Input status notices" not in planner_user
    assert not any("input digest" in line for line in session.logs)


def test_rfi_requires_word_boundaries():
    # "rfi" inside farfield (common CFD vocabulary) and RFID must not
    # fire; the standalone acronym — with any neighbor punctuation —
    # still reads as a revision reference.
    signals = input_digest.scan_inputs([
        ("cfd.txt", "Boundary: farfield freestream on the outer edge.\n"),
        ("badge.txt", "The RFID badge reader is at the door.\n"),
        ("rfi.txt", "See RFI 114 for the clarification.\n"),
    ])
    assert [s.path for s in signals] == ["rfi.txt"]
    assert signals[0].kind == "revision"
