"""Tests for spark.discovery with a fake task session.

The FakeSession answers ``exec`` from a substring-matched script (first
matching needle wins) and ``read_file`` from an in-memory dict, mirroring
the shapes taskbridge returns. Async helpers run under ``asyncio.run`` so
the suite needs no pytest-asyncio configuration.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import taskbridge  # pylint: disable=g-import-not-at-top

from spark import discovery  # pylint: disable=g-import-not-at-top


class FakeSession:
    """Session double with canned exec/read_file outputs."""

    def __init__(self, session_id, exec_map=None, default_exec=None, files=None):
        self.task = {"session": session_id, "instruction": ""}
        self.workdir = "/app"
        self.exec_calls = []
        self.reads = []
        self._exec_map = exec_map or {}
        self._default = (
            {"exit_code": 0, "output": "", "truncated": False, "timed_out": False}
            if default_exec is None
            else default_exec
        )
        self._files = files or {}

    async def exec(self, command, timeout_sec=120):
        self.exec_calls.append(command)
        for needle, out in self._exec_map.items():
            if needle in command:
                if isinstance(out, Exception):
                    raise out
                if isinstance(out, dict):
                    return dict(out)
                return {
                    "exit_code": 0, "output": out, "truncated": False,
                    "timed_out": False,
                }
        if isinstance(self._default, Exception):
            raise self._default
        return dict(self._default)

    async def read_file(self, path):
        self.reads.append(path)
        if path in self._files:
            value = self._files[path]
            if isinstance(value, Exception):
                raise value
            return value
        raise taskbridge.TaskError(f"missing file: {path}")


def run(coro):
    """Runs one coroutine to completion."""
    return asyncio.run(coro)


def test_inventory_parses_sized_find_output():
    session = FakeSession("disc-1", exec_map={
        "-printf": "2048\t./docs/notes.txt\n96\t./a.csv\n1\t./.git/config\n",
        "-print": "./docs/notes.txt\n./a.csv\n",
    })
    paths = run(discovery.inventory(session))
    assert paths == ["a.csv", "docs/notes.txt"]
    assert any("-printf" in c and "head -n 500" in c for c in session.exec_calls)
    detailed = run(discovery.inventory_detailed(session))
    assert detailed == [
        {"path": "a.csv", "size": 96},
        {"path": "docs/notes.txt", "size": 2048},
    ]


def test_inventory_falls_back_when_find_cannot_print_sizes():
    # Busybox find rejects -printf with an error and a non-zero exit; the
    # plain listing runs next and paths still come back, unknown sizes.
    session = FakeSession("disc-2", exec_map={
        "-printf": {
            "exit_code": 1,
            "output": "find: unrecognized option: -printf",
            "truncated": False, "timed_out": False,
        },
        "-print": "./x.txt\n./y.md\n",
    })
    assert run(discovery.inventory(session)) == ["x.txt", "y.md"]
    detailed = run(discovery.inventory_detailed(session))
    assert [d["path"] for d in detailed] == ["x.txt", "y.md"]
    assert all(d["size"] is None for d in detailed)


def test_empty_listing_costs_one_request():
    # GNU find on an empty directory exits 0 with no output; that is a
    # valid empty listing, not an unsupported -printf, so no fallback find
    # may run (each extra request shifts protocol request numbering).
    session = FakeSession("disc-empty", default_exec={
        "exit_code": 0, "output": "", "truncated": False, "timed_out": False,
    })
    assert run(discovery.inventory(session)) == []
    assert len(session.exec_calls) == 1, session.exec_calls


def test_find_error_lines_are_not_paths():
    # A failing find (missing workdir) reports errors on stdout+stderr;
    # those lines must not be treated as project files.
    session = FakeSession("disc-err", default_exec={
        "exit_code": 1,
        "output": "find: '/app': No such file or directory",
        "truncated": False, "timed_out": False,
    })
    assert run(discovery.inventory(session)) == []


def test_inventory_survives_exec_failure():
    session = FakeSession("disc-3", default_exec=RuntimeError("container gone"))
    assert run(discovery.inventory(session)) == []
    assert run(discovery.inventory_detailed(session)) == []


def test_classify_buckets():
    groups = discovery.classify([
        "plans/S-101.pdf", "model/site.dwg", "data.ifc",
        "takeoff.xlsx", "rows.csv",
        "memo.docx", "slides.pptx",
        "notes.txt", "script.py",
        "mail.eml",
        "config.json", "site.dgn",
        "spec.specx",
    ])
    assert groups["drawings"] == ["plans/S-101.pdf", "model/site.dwg", "data.ifc"]
    assert groups["tables"] == ["takeoff.xlsx", "rows.csv"]
    assert groups["documents"] == ["memo.docx", "slides.pptx"]
    assert groups["mail"] == ["mail.eml"]
    assert groups["data"] == ["config.json", "site.dgn"]
    assert groups["specifications"] == ["spec.specx"]
    assert groups["other"] == ["notes.txt", "script.py"]


def test_probe_tools_parses_output():
    session = FakeSession("disc-4", exec_map={
        "command -v": "bin:pdftotext\nbin:python3\npy:openpyxl\npy:PyPDF2\n",
    })
    tools = run(discovery.probe_tools(session))
    assert set(tools) == set(discovery.PROBE_KEYS)
    assert tools["pdftotext"] and tools["python3"]
    assert tools["openpyxl"] and tools["pypdf"]  # PyPDF2 maps onto pypdf
    assert not tools["xlrd"] and not tools["unzip"] and not tools["pandas"]
    # Cached per session: a second probe issues no further exec.
    run(discovery.probe_tools(session))
    assert sum("command -v" in c for c in session.exec_calls) == 1


def test_probe_tools_reports_all_false_on_failure():
    session = FakeSession("disc-5", default_exec=RuntimeError("boom"))
    tools = run(discovery.probe_tools(session))
    assert not any(tools.values())


def test_probe_tools_cache_is_per_session():
    first = FakeSession("disc-6a", exec_map={"command -v": "bin:python3\n"})
    second = FakeSession("disc-6b", exec_map={"command -v": "bin:pdftotext\n"})
    run(discovery.probe_tools(first))
    run(discovery.probe_tools(second))
    again = run(discovery.probe_tools(first))
    assert again["python3"] and not again["pdftotext"]
    assert run(discovery.probe_tools(second))["pdftotext"]


def test_text_extract_reads_plain_text():
    session = FakeSession("disc-7", files={"notes.txt": b"hello world"})
    assert run(discovery.text_extract(session, "notes.txt")) == "hello world"
    assert session.reads == ["notes.txt"]


def test_text_extract_pdf_with_pdftotext():
    session = FakeSession("disc-8", exec_map={
        "command -v": "bin:pdftotext\nbin:python3\n",
        "pdftotext -layout": "SHEET S-101\nFLOOR PLAN\n",
    })
    out = run(discovery.text_extract(session, "plans/drawing.pdf"))
    assert "SHEET S-101" in out


def test_text_extract_pdf_degrades_without_tools():
    session = FakeSession("disc-9")
    out = run(discovery.text_extract(session, "plans/drawing.pdf"))
    assert out == "[binary or unlisted file: plans/drawing.pdf]"


def test_text_extract_xlsx_with_openpyxl():
    session = FakeSession("disc-10", exec_map={
        "command -v": "bin:python3\npy:openpyxl\n",
        "openpyxl": {
            "exit_code": 0, "output": "## sheet: Loads\nA\tB\n1\t2\n",
            "truncated": False, "timed_out": False,
        },
    })
    out = run(discovery.text_extract(session, "takeoff.xlsx"))
    assert "## sheet: Loads" in out
    assert "1\t2" in out


def test_text_extract_xlsx_degrades_when_extraction_fails():
    session = FakeSession("disc-11", exec_map={
        "command -v": "bin:python3\npy:openpyxl\n",
        "openpyxl": {
            "exit_code": 1, "output": "corrupt file",
            "truncated": False, "timed_out": False,
        },
    })
    out = run(discovery.text_extract(session, "takeoff.xlsx"))
    assert out == "[binary or unlisted file: takeoff.xlsx]"


def test_text_extract_never_raises():
    # Extraction command explodes; the placeholder still comes back.
    session = FakeSession("disc-12", exec_map={
        "command -v": "bin:python3\npy:openpyxl\n",
        "openpyxl": RuntimeError("crash"),
    })
    out = run(discovery.text_extract(session, "takeoff.xlsx"))
    assert out == "[binary or unlisted file: takeoff.xlsx]"


def test_text_extract_reads_ifc_as_text():
    session = FakeSession("disc-13",
                          files={"model.ifc": b"ISO-10303-21;\nEND-ISO-10303-21;"})
    out = run(discovery.text_extract(session, "model.ifc"))
    assert out.startswith("ISO-10303-21")


def test_text_extract_docx_via_unzip_fallback():
    session = FakeSession("disc-14", exec_map={
        "command -v": "bin:unzip\n",
        "unzip -p": "Memo body text\n",
    })
    out = run(discovery.text_extract(session, "memo.docx"))
    assert out == "Memo body text"


def test_text_extract_truncates_to_limit():
    session = FakeSession("disc-15", exec_map={
        "command -v": "bin:pdftotext\n",
        "pdftotext -layout": "x" * 10_000,
    })
    out = run(discovery.text_extract(session, "a.pdf", limit=100))
    assert out.endswith("[...truncated...]")
    assert len(out) <= 100 + len("\n[...truncated...]")


def test_preview_cuts_with_marker():
    session = FakeSession("disc-16", files={"a.txt": b"y" * 6000})
    out = run(discovery.preview(session, "a.txt", limit=100))
    assert out.endswith("[...preview cut...]")
    assert len(out) == 100 + len("\n[...preview cut...]")


def test_extract_ext_keeps_doc_and_eml():
    assert ".doc" in discovery.EXTRACT_EXT
    assert ".eml" in discovery.EXTRACT_EXT
    assert ".pdf" in discovery.EXTRACT_EXT
