"""Tests for spark.mcp with a scripted JSON-RPC session.

The FakeSession speaks the protocol's http request/result shape: its
``request`` decodes the JSON-RPC body and answers with a scripted result,
so the module under test runs on top of the real ``taskbridge.MCPClient``
(loading the vendored module for TaskError only). Replies can be plain
JSON or SSE.
"""

import asyncio
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import taskbridge  # pylint: disable=g-import-not-at-top

from spark import mcp  # pylint: disable=g-import-not-at-top

SERVERS = [{"name": "apps", "url": "http://127.0.0.1:8000/mcp/"}]

TOOLS = [
    {
        "name": "search_mail",
        "description": "Search the project mailbox for messages",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "read_sheet",
        "description": "Read rows from a spreadsheet workbook",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_drawings",
        "description": "List CAD drawing sheets in the project",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class FakeSession:
    """Session double whose http() replies with scripted JSON-RPC results."""

    def __init__(self, session_id, servers=None, sse=False, fail_init=(),
                 call_error=False, call_is_error=False):
        self.task = {"session": session_id, "instruction": ""}
        self.workdir = "/app"
        self.mcp_servers = list(servers) if servers is not None else list(SERVERS)
        self.logs = []
        self.requests = []
        self._sse = sse
        self._fail_init = set(fail_init)
        self._call_error = call_error
        self._call_is_error = call_is_error

    async def log(self, text):
        self.logs.append(text)

    async def request(self, kind, **fields):
        self.requests.append((kind, fields))
        assert kind == "http"
        body = json.loads(base64.b64decode(fields["body_b64"]))
        method = body.get("method")
        server = next(
            s["name"] for s in self.mcp_servers
            if fields["url"].startswith(s["url"])
        )
        if server in self._fail_init:
            return {"ok": False, "error": "unreachable"}  # a dead server fails all
        if method == "initialize":
            return self._reply(
                {"Mcp-Session-Id": f"sid-{server}"},
                {
                    "jsonrpc": "2.0", "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": server, "version": "1"},
                    },
                },
            )
        if method == "notifications/initialized":
            return {"ok": True, "status": 202, "headers": {}, "body_b64": ""}
        if method == "tools/list":
            return self._reply(
                {}, {"jsonrpc": "2.0", "id": body["id"], "result": {"tools": TOOLS}}
            )
        if method == "tools/call":
            if self._call_error:
                return self._reply(
                    {},
                    {
                        "jsonrpc": "2.0", "id": body["id"],
                        "error": {"code": -32000, "message": "tool failed"},
                    },
                )
            text = (f"called {body['params']['name']} with "
                    f"{json.dumps(body['params'].get('arguments'))}")
            return self._reply(
                {},
                {
                    "jsonrpc": "2.0", "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": text}],
                        "isError": self._call_is_error,
                    },
                },
            )
        return {"ok": False, "error": f"unknown method {method}"}

    def _reply(self, headers, message):
        body = json.dumps(message)
        headers = dict(headers)
        if self._sse:
            body = f"event: message\ndata: {body}\n\n"
            headers["Content-Type"] = "text/event-stream"
        return {
            "ok": True, "status": 200, "headers": headers,
            "body_b64": base64.b64encode(body.encode()).decode(),
            "truncated": False,
        }

    async def http(self, url, method="POST", headers=None, body=b"",
                   timeout_sec=120):
        result = await self.request(
            "http", url=url, method=method, headers=dict(headers or {}),
            timeout_sec=timeout_sec,
            body_b64=base64.b64encode(body).decode(),
        )
        if not result.get("ok", True):
            raise taskbridge.TaskError(result.get("error"))
        return {
            "status": result["status"],
            "headers": result.get("headers") or {},
            "body": base64.b64decode(result.get("body_b64") or ""),
            "truncated": bool(result.get("truncated")),
        }


def run(coro):
    """Runs one coroutine to completion."""
    return asyncio.run(coro)


def bodies(session):
    """Returns the JSON-RPC request bodies the session received."""
    return [json.loads(base64.b64decode(f["body_b64"]))
            for _, f in session.requests]


def test_available():
    assert mcp.available(FakeSession("mcp-1")) is True
    assert mcp.available(FakeSession("mcp-2", servers=[])) is False


def test_list_tools_initializes_then_lists():
    session = FakeSession("mcp-3")
    pairs = run(mcp.list_tools(session))
    assert [tool["name"] for _, tool in pairs] == [
        "search_mail", "read_sheet", "list_drawings",
    ]
    assert all(server == "apps" for server, _ in pairs)
    sent = bodies(session)
    assert sent[0]["method"] == "initialize"
    assert sent[1]["method"] == "notifications/initialized"
    assert sent[2]["method"] == "tools/list"
    list_call = session.requests[2][1]
    headers = {k.lower(): v for k, v in list_call["headers"].items()}
    assert headers.get("mcp-session-id") == "sid-apps"
    assert headers.get("mcp-protocol-version") == "2025-06-18"


def test_list_tools_handles_sse_replies():
    session = FakeSession("mcp-4", sse=True)
    pairs = run(mcp.list_tools(session))
    assert len(pairs) == 3
    assert pairs[0][1]["inputSchema"]["required"] == ["query"]


def test_list_tools_partial_when_one_server_fails():
    servers = SERVERS + [{"name": "cad", "url": "http://127.0.0.1:9000/mcp/"}]
    session = FakeSession("mcp-5", servers=servers, fail_init=("cad",))
    pairs = run(mcp.list_tools(session))
    assert [server for server, _ in pairs] == ["apps"] * 3
    assert any("cad" in line for line in session.logs)


def test_list_tools_empty_without_servers():
    assert run(mcp.list_tools(FakeSession("mcp-6", servers=[]))) == []


def test_select_ranks_by_instruction_overlap():
    tools = [("apps", dict(tool)) for tool in TOOLS]
    ranked = mcp.select(tools, "search the mailbox for messages and read the"
                               " workbook")
    assert ranked[0][1]["name"] == "search_mail"
    assert ranked[1][1]["name"] == "read_sheet"
    assert ranked[2][1]["name"] == "list_drawings"


def test_select_caps_and_handles_empty_input():
    tools = [("apps", dict(tool)) for tool in TOOLS]
    assert len(mcp.select(tools, "mailbox", k=2)) == 2
    assert mcp.select(tools, "mailbox", k=0) == []
    # An empty instruction still yields the first k tools deterministically.
    assert [tool["name"] for _, tool in mcp.select(tools, "", k=2)] == [
        "search_mail", "read_sheet",
    ]


def test_select_never_exposes_a_huge_catalog():
    catalog = [
        ("apps", {"name": f"tool_{i}", "description": "does nothing relevant"})
        for i in range(500)
    ]
    assert len(mcp.select(catalog, "spreadsheet rows", k=30)) == 30
    # ...and a relevant tool still surfaces from inside the big catalog.
    catalog.append(("apps", {
        "name": "read_sheet", "description": "Read rows from a workbook",
    }))
    top = mcp.select(catalog, "read the spreadsheet workbook rows", k=30)
    assert top[0][1]["name"] == "read_sheet"


def test_to_openai_tools_mangles_names_and_converts_schemas():
    tools = [("apps", dict(tool)) for tool in TOOLS]
    definitions = mcp.to_openai_tools(tools)
    assert [d["function"]["name"] for d in definitions] == [
        "apps__search_mail", "apps__read_sheet", "apps__list_drawings",
    ]
    assert all(d["type"] == "function" for d in definitions)
    params = definitions[0]["function"]["parameters"]
    assert params["type"] == "object"
    assert params["properties"] == {"query": {"type": "string"}}
    assert params["required"] == ["query"]
    # The tool dicts themselves carry the mangled name, so the pipeline's
    # exposed-name map (agent.py) stays in sync.
    assert tools[0][1]["name"] == "apps__search_mail"
    # A missing schema becomes an empty object schema, never a crash.
    assert definitions[2]["function"]["parameters"] == {
        "type": "object", "properties": {},
    }


def test_to_openai_tools_is_idempotent_and_disambiguates():
    tools = [("apps", dict(tool)) for tool in TOOLS]
    first = mcp.to_openai_tools(tools)
    second = mcp.to_openai_tools(tools)  # same dicts, already mangled
    assert [d["function"]["name"] for d in second] == [
        d["function"]["name"] for d in first
    ]
    # Two distinct tools sharing one name get unique exposed names.
    pair = [("apps", {"name": "search_mail"}),
            ("apps", {"name": "search_mail"})]
    names = [d["function"]["name"] for d in mcp.to_openai_tools(pair)]
    assert len(set(names)) == 2 and names[0] == "apps__search_mail"


def test_call_round_trips_through_the_alias():
    session = FakeSession("mcp-7")
    pairs = run(mcp.list_tools(session))
    # Exactly how spark/agent.py wires the exposed tools:
    selected = mcp.select(pairs, "search mail")
    definitions = mcp.to_openai_tools(selected)
    mcp_map = {t["name"]: (server, t) for server, t in selected}
    assert set(mcp_map) == {d["function"]["name"] for d in definitions}
    assert all(len(n) <= 64 and n.replace("_", "a").replace("-", "a").isalnum()
               for n in mcp_map)  # OpenAI function-name rules
    exposed = definitions[0]["function"]["name"]
    assert exposed in mcp_map
    out = run(mcp.call(session, "apps", exposed, {"query": "interconnection"}))
    assert out == 'called search_mail with {"query": "interconnection"}'
    call = next(f for _, f in session.requests
                if json.loads(base64.b64decode(f["body_b64"])).get("method")
                == "tools/call")
    body = json.loads(base64.b64decode(call["body_b64"]))
    assert body["params"]["name"] == "search_mail"  # original name on the wire
    assert body["params"]["arguments"] == {"query": "interconnection"}
    assert call["headers"].get("Mcp-Session-Id") == "sid-apps"
    # The client is reused: initialize ran exactly once.
    assert sum(b["method"] == "initialize" for b in bodies(session)) == 1


def test_call_works_without_a_prior_list_tools():
    session = FakeSession("mcp-8")
    out = run(mcp.call(session, "apps", "search_mail", {"query": "x"}))
    assert out == 'called search_mail with {"query": "x"}'


def test_call_error_paths_return_strings():
    session = FakeSession("mcp-9", call_error=True)
    pairs = run(mcp.list_tools(session))
    definitions = mcp.to_openai_tools(pairs)
    exposed = definitions[0]["function"]["name"]
    out = run(mcp.call(session, "apps", exposed, {}))
    assert isinstance(out, str) and out.startswith("error:")

    flagged = FakeSession("mcp-10", call_is_error=True)
    pairs = run(mcp.list_tools(flagged))
    definitions = mcp.to_openai_tools(pairs)
    exposed = definitions[0]["function"]["name"]
    out = run(mcp.call(flagged, "apps", exposed, {}))
    assert out.startswith("error: called search_mail")

    unknown = FakeSession("mcp-11")
    out = run(mcp.call(unknown, "nope", "whatever", {}))
    assert isinstance(out, str) and out.startswith("error:")

    dead = FakeSession("mcp-12", fail_init=("apps",))
    out = run(mcp.call(dead, "apps", "search_mail", {}))
    assert isinstance(out, str) and out.startswith("error:")


def test_mangle_always_respects_64_char_limit_for_long_server():
    state = mcp._state(None)
    name = mcp._mangle("a" * 70, "some_very_long_tool_name_" * 2, set(), state)
    assert len(name) <= 64
    assert "__" in name


def test_call_by_name_circuit_breaker_opens_and_recovers():
    session = FakeSession("mcp-cb-1", call_error=True)
    # 3 consecutive transport/execution failures trip the breaker OPEN.
    for _ in range(3):
        out = run(mcp.call_by_name(session, "apps", "search_mail", {}))
        assert out.startswith("error: MCP tool")
    calls_before = len(session.requests)
    # Next 2 calls fail fast during cooldown without touching the server.
    for _ in range(2):
        out = run(mcp.call_by_name(session, "apps", "search_mail", {}))
        assert "circuit open" in out
    assert len(session.requests) == calls_before
    # After cooldown ticks, breaker enters HALF_OPEN and probes recovery.
    session._call_error = False
    out = run(mcp.call_by_name(session, "apps", "search_mail", {"query": "ok"}))
    assert out == 'called search_mail with {"query": "ok"}'
    assert mcp._state(session)["breaker"].state("apps") == "closed"
    mcp.cleanup_session(session)
