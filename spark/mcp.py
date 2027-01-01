"""Session-isolated MCP tool bridge for task app servers.

Upgrades over v1:
- Per-session storage for aliases, mangled names, and initialized clients
  (fixes cross-session collision and unbounded memory leaks).
- ``cleanup_session(session)`` tears down session caches in ``finally:``.
- ``catalog_text()`` and ``find_tools()`` support large MCP catalogs
  (hundreds of tools / ~500 KB) via on-demand ``mcp_find`` / ``mcp_call``
  instead of statically discarding tools outside the top 30 keywords.
- Retains full backward compatibility with ``available``, ``list_tools``,
  ``select``, ``to_openai_tools``, and ``call``.
"""

import json
import os
import re

import taskbridge

from .agentx.resilience import CircuitBreaker

_TIMEOUT_SEC = 120
_MAX_DESC = 900
_MAX_SCHEMA = 6000
def _resolve_direct_limit():
    raw = os.environ.get("SPARK_MCP_DIRECT_LIMIT", "")
    if not raw:
        return 30
    try:
        value = int(raw)
    except ValueError:
        return 30
    return value if value >= 0 else 30


DIRECT_LIMIT = _resolve_direct_limit()

# Per-session isolated state: session_key -> {"clients": {}, "alias": {}, "mangled": set()}
_SESSIONS = {}

_AR_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})

_STOP = frozenset(
    "a an and are as at be been being but by for from had has have he her"
    " hers him his if in into is it its of on or our ours she so than that"
    " the their theirs them then there these they this those to us was we"
    " were what when where which who whom why will with would you your"
    .split()
)


def _session_key(session):
    task = getattr(session, "task", None)
    if isinstance(task, dict):
        sid = task.get("session")
        if isinstance(sid, str) and sid:
            return sid
    return "id:" + str(id(session))


def _state(session=None):
    key = "__global__" if session is None else _session_key(session)
    return _SESSIONS.setdefault(
        key, {
            "clients": {},
            "alias": {},
            "mangled": set(),
            "breaker": CircuitBreaker(failure_threshold=3, cooldown_solves=2),
        }
    )


def cleanup_session(session):
    """Releases all cached clients and alias tables for ``session``."""
    _SESSIONS.pop(_session_key(session), None)


def _servers(session):
    servers = getattr(session, "mcp_servers", None)
    if not isinstance(servers, list):
        return []
    return [s for s in servers if isinstance(s, dict)]


def _server_url(session, name):
    for server in _servers(session):
        if server.get("name") == name:
            url = server.get("url")
            if isinstance(url, str) and url:
                return url
    return None


async def _get_client(session, server_name, url=None):
    store = _state(session)["clients"]
    client = store.get(server_name)
    if client is None:
        if url is None:
            url = _server_url(session, server_name)
            if url is None:
                return None
        client = taskbridge.MCPClient(session, url, timeout_sec=_TIMEOUT_SEC)
        store[server_name] = client
    if not getattr(client, "_spark_init_done", False):
        try:
            await client.initialize()
            client._spark_init_done = True  # pylint: disable=protected-access
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log = getattr(session, "log", None)
            if log:
                try:
                    await log(
                        f"mcp: init {server_name} failed ({type(exc).__name__})"
                    )
                # The failure is already reported above; losing this log
                # line must not mask the original exception.
                except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                    pass
    return client


def available(session):
    """Whether the task provides usable MCP servers."""
    return bool(getattr(session, "mcp_servers", None))


async def list_tools(session):
    """Returns ``(server_name, tool_dict)`` pairs across all MCP servers."""
    pairs, seen = [], set()
    for server in _servers(session):
        name, url = server.get("name"), server.get("url")
        if not isinstance(name, str) or not name:
            continue
        if not isinstance(url, str) or not url:
            continue
        try:
            client = await _get_client(session, name, url)
            if client is None:
                continue
            for tool in await client.list_tools():
                if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                    if (name, tool["name"]) not in seen:
                        seen.add((name, tool["name"]))
                        pairs.append((name, tool))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log = getattr(session, "log", None)
            if log:
                try:
                    await log(
                        f"mcp: server {name} unavailable "
                        f"({type(exc).__name__}: {str(exc)[:120]})"
                    )
                # The failure is already reported above; losing this log
                # line must not mask the original exception.
                except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                    pass
    return pairs


def _tokens(text):
    norm = _AR_DIACRITICS.sub("", str(text).lower()).translate(_AR_FOLD)
    return set(re.findall(r"[a-z0-9\u0621-\u064A]+", norm))


def _name_tokens(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return set(re.findall(r"[a-z0-9]+", parts.lower()))


def _wanted(instruction):
    wanted = set()
    for token in _tokens(instruction):
        if len(token) < 2 or token in _STOP:
            continue
        wanted.add(token)
        if len(token) >= 5 and token.endswith("es"):
            wanted.add(token[:-2])
        elif len(token) >= 4 and token.endswith("s"):
            wanted.add(token[:-1])
    return wanted


_READ_VERBS = frozenset(
    "read get list search find view fetch lookup describe inspect count"
    " browse schema show query retrieve".split())
_WRITE_VERBS = frozenset(
    "create add update delete remove set edit write insert append send reply"
    " forward move copy rename replace clear drop import export upload apply"
    " modify merge split sort fill duplicate reorder exec execute run save"
    " post put patch submit assign close archive mark share change login"
    " logout admin or and".split())
_CORE = frozenset(
    "file files folder directory tree mail mails email emails message messages"
    " tab tabs content document documents pdf page pages csv text sheet"
    " spreadsheet work packages project projects events tables deck"
    " completedeck individualslide slide slides".split())
_MINOR = frozenset("formatting metadata style styles info server roles".split())


def _ordered_tokens(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return re.findall(r"[a-z0-9]+", parts.lower())


def is_read_tool(name):
    """Whether an MCP tool's name says it only reads."""
    tokens = _ordered_tokens(name)
    if not tokens or _WRITE_VERBS & set(tokens):
        return False
    return tokens[0] in _READ_VERBS or tokens[-1] == "schema"


def _core_rank(name):
    ordered = _ordered_tokens(name)
    tokens = set(ordered)
    verb = {"list": 0, "read": 0, "search": 1, "get": 1}.get(ordered[0], 2)
    return (0 if tokens & _CORE and not tokens & _MINOR else 1, verb, len(tokens))


def select(tools, instruction, k=None):
    """Picks the ``k`` tools most relevant to ``instruction``."""
    if k is None:
        k = DIRECT_LIMIT
    if k <= 0:
        return []
    wanted = _wanted(instruction)
    scored = []
    for index, pair in enumerate(tools):
        server, tool = (
            pair if isinstance(pair, tuple) and len(pair) == 2 else (None, {})
        )
        if not isinstance(tool, dict):
            continue
        name_tokens = _name_tokens(tool.get("name") or "")
        desc_tokens = _tokens(tool.get("description") or "")
        score = sum(
            3 if word in name_tokens else 2
            for word in wanted
            if word in name_tokens or word in desc_tokens
        )
        scored.append((-score, index, server, tool))
    scored.sort(key=lambda item: (item[0], item[1]))
    if len(scored) <= k or k < 8:
        return [(server, tool) for _, _, server, tool in scored[:k]]
    # Keyword overlap alone crowds out the basic readers of whole apps.
    # Reserve up to two thirds of the slots, one reader per app per round.
    readers = {}
    for neg, index, server, tool in scored:
        name = tool.get("_spark_original") or tool.get("name") or ""
        if is_read_tool(name):
            readers.setdefault(server, []).append((_core_rank(name), index))
    order = list(readers)
    for server in order:
        readers[server].sort()
    picked = []
    for depth in range(3):
        for server in order:
            if depth < len(readers[server]) and len(picked) < k * 2 // 3:
                if depth and readers[server][depth][0][0]:
                    continue
                picked.append(readers[server][depth][1])
    chosen = set(picked)
    by_index = {item[1]: item for item in scored}
    out = [by_index[i] for i in picked]
    out += [item for item in scored if item[1] not in chosen]
    return [(server, tool) for _, _, server, tool in out[:k]]


def select_readers(tools, instruction, k=None):
    """Picks read-only tools for the planning and review stages."""
    readers = [p for p in tools if isinstance(p, tuple) and len(p) == 2
               and isinstance(p[1], dict) and is_read_tool(
                   p[1].get("_spark_original") or p[1].get("name") or "")]
    return select(readers, instruction, k=k)


def catalog_text(tools, max_chars=16000):
    """Renders a compact index of all MCP tool names grouped by server."""
    grouped = {}
    for server, tool in tools:
        if isinstance(tool, dict) and tool.get("name"):
            orig = tool.get("_spark_original") or tool["name"]
            grouped.setdefault(str(server), []).append(orig)
    lines = []
    for server in sorted(grouped):
        names = ", ".join(sorted(grouped[server]))
        lines.append(f"- {server} ({len(grouped[server])}): {names}")
    text = "\n".join(lines)
    return text[:max_chars] + ("\n[...truncated...]" if len(text) > max_chars else "")


def find_tools(tools, query, k=12):
    """Searches the full MCP catalog and returns JSON-ready tool specs."""
    hits = select(tools, query, k=k)
    out = []
    for server, tool in hits:
        orig = tool.get("_spark_original") or tool.get("name")
        out.append({
            "server": server,
            "name": orig,
            "description": str(tool.get("description") or "")[:_MAX_DESC],
            "parameters": _parameters(tool),
        })
    return out


def _sanitize(text):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(text)).strip("_") or "x"


def _mangle(server, original, used, state):
    prefix = _sanitize(server)
    orig = _sanitize(original)
    if len(prefix) > 32:
        prefix = prefix[:32].rstrip("_-") or "s"
    base = f"{prefix}__{orig}"
    if len(base) > 64:
        base = f"{prefix}__{orig[: max(1, 64 - len(prefix) - 2)]}"
    name, attempt = base, 1
    while (
        name in used
        or (name in state["mangled"] and state["alias"].get(name) != (server, original))
    ):
        suffix = f"_{attempt}"
        name = base[: 64 - len(suffix)] + suffix
        attempt += 1
    used.add(name)
    state["mangled"].add(name)
    return name


def _parameters(tool):
    schema = tool.get("inputSchema")
    schema = dict(schema) if isinstance(schema, dict) else {}
    schema["type"] = "object"
    if not isinstance(schema.get("properties"), dict):
        schema["properties"] = {}
    required = schema.get("required")
    if isinstance(required, list) and all(isinstance(r, str) for r in required):
        schema["required"] = required
    else:
        schema.pop("required", None)
    if len(json.dumps(schema, default=str)) > _MAX_SCHEMA:
        compact_props = {
            k: ({"type": v.get("type", "string")} if isinstance(v, dict) else {})
            for k, v in schema.get("properties", {}).items()
        }
        schema = {"type": "object", "properties": compact_props}
        if len(json.dumps(schema, default=str)) > _MAX_SCHEMA:
            schema = {"type": "object", "properties": {}}
    return schema


def find(tools, query, k=10):
    """Searches the whole catalog by query, returning the best matches."""
    wanted = _wanted(query)
    exact = str(query or "").strip().lower()
    scored = []
    for index, pair in enumerate(tools):
        if not (isinstance(pair, tuple) and len(pair) == 2
                and isinstance(pair[1], dict)):
            continue
        server, tool = pair
        name = str(tool.get("_spark_original") or tool.get("name") or "")
        names = _name_tokens(name) | _name_tokens(server or "")
        desc = _tokens(tool.get("description") or "")
        score = sum(3 if w in names else 2 for w in wanted
                    if w in names or w in desc)
        if exact and exact in (name.lower(), f"{server}.{name}".lower()):
            score += 1000
        scored.append((-score, index, server, tool))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [(s, t) for _, _, s, t in scored[:k]]


def describe(hits, budget=18000):
    """JSON specs with parameter schemas, as many as fit in `budget`."""
    out, used = [], 0
    for server, tool in hits:
        name = tool.get("_spark_original") or tool.get("name")
        spec = {"server": server, "tool": name, "name": name,
                "description": str(tool.get("description") or "")[:600],
                "parameters": _parameters(tool)}
        size = len(json.dumps(spec, ensure_ascii=False, default=str))
        if out and used + size > budget:
            spec = {"server": server, "tool": name,
                    "note": "search mcp_find for this exact name to see its parameters"}
            size = 150
            if used + size > budget:
                break
        out.append(spec)
        used += size
    return json.dumps(out, ensure_ascii=False, default=str)


def to_openai_tools(tools, session=None):
    """Converts selected MCP tools to OpenAI tool definitions.

  Each tool's name is rewritten to its mangled ``server__tool`` form (on
  the tool dict itself, so the pipeline's exposed-name map stays in sync)
  and recorded in the alias table that :func:`call` resolves through.
  """
    state = _state(session)
    definitions = []
    used = set()
    for pair in tools:
        if not (isinstance(pair, tuple) and len(pair) == 2):
            continue
        server, tool = pair
        if not isinstance(tool, dict):
            continue
        original = tool.get("_spark_original") or tool.get("name")
        if not isinstance(original, str) or not original:
            continue
        server_name = str(server) if server else "mcp"
        if tool.get("_spark_original") and tool.get("name") in state["alias"]:
            mangled = tool.get("name")
            used.add(mangled)
        else:
            mangled = _mangle(server_name, original, used, state)
        state["alias"][mangled] = (server_name, original)
        tool["name"] = mangled
        tool["_spark_original"] = original
        description = str(tool.get("description") or "").strip()
        if not description:
            description = f"MCP tool {original} on server {server_name}."
        if len(description) > _MAX_DESC:
            description = description[:_MAX_DESC] + " [...]"
        definitions.append({
            "type": "function",
            "function": {
                "name": mangled,
                "description": description,
                "parameters": _parameters(tool),
            },
        })
    return definitions


def _result_text(result):
    if not isinstance(result, dict):
        return str(result)
    parts = []
    content = result.get("content")
    if isinstance(content, list):
        parts += [
            item["text"]
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
    if not parts and isinstance(result.get("structuredContent"), (dict, list)):
        parts.append(
            json.dumps(result["structuredContent"], ensure_ascii=False, default=str)
        )
    text = "\n".join(parts).strip()
    if not text:
        text = json.dumps(result, ensure_ascii=False, default=str)
    return ("error: " if result.get("isError") else "") + text


async def call_by_name(session, server_name, tool_name, arguments):
    """Calls an MCP tool directly using its original server and tool name."""
    circuit = str(server_name)
    breaker = _state(session)["breaker"]
    if not breaker.allow(circuit):
        breaker.tick()
        return (
            f"error: MCP server {server_name!r} temporarily skipped"
            " (circuit open after repeated failures)"
        )
    try:
        client = await _get_client(session, circuit)
        if client is None:
            return f"error: no MCP server named {server_name!r} is available"
        result = await client.call_tool(str(tool_name), arguments or {})
        breaker.record_success(circuit)
        return _result_text(result)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        breaker.record_failure(circuit, f"{type(exc).__name__}: {exc}")
        return f"error: MCP tool {server_name}.{tool_name} failed: {type(exc).__name__}: {exc}"


async def call(session, server, name, arguments):
    """Calls one exposed (mangled) MCP tool and returns its text result."""
    server_name = str(server) if server else ""
    original = name
    for st in (_state(session), _state(None)):
        mapped = st["alias"].get(name)
        if mapped and (not server_name or mapped[0] == server_name):
            server_name, original = mapped
            break
    return await call_by_name(session, server_name, original, arguments)
