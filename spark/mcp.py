"""Task MCP server integration.

Some tasks expose project applications (documents, spreadsheets, email,
CAD) as local MCP tool servers reachable through the protocol's ``http``
request type. Catalogs can hold hundreds of tools (~500 KB), so
:func:`list_tools` gathers them once per session (initialize + tools/list
per server, reusing the Mcp-Session-Id and Mcp-Protocol-Version headers via
``taskbridge.MCPClient``), :func:`select` ranks them against the
instruction by keyword overlap, and :func:`to_openai_tools` exposes only
that subset to the model. Exposed tool names are mangled to
``server__tool`` for uniqueness and the mapping is recorded so :func:`call`
resolves the original name. Every failure becomes an empty result, a
partial catalog, or an error string — never an exception.
"""

import json
import re

import taskbridge

_TIMEOUT_SEC = 120    # per JSON-RPC request; the protocol caps http at 600
_MAX_DESC = 900       # characters of tool description exposed to the model
_MAX_SCHEMA = 6000    # characters of serialized inputSchema tolerated

_ALIAS = {}    # mangled tool name -> (server name, original tool name)
_MANGLED = set()
_CLIENTS = {}  # session key -> {server name: taskbridge.MCPClient}

_STOP = frozenset(
    "a an and are as at be been being but by for from had has have he her"
    " hers him his if in into is it its of on or our ours she so than that"
    " the their theirs them then there these they this those to us was we"
    " were what when where which who whom why will with would you your"
    .split()
)


def _session_key(session):
    """Returns a stable cache key for the session.

  Args:
    session: Active session object.

  Returns:
    The protocol session id when the task message carries one, else the
    object identity.
  """
    task = getattr(session, "task", None)
    if isinstance(task, dict):
        sid = task.get("session")
        if isinstance(sid, str) and sid:
            return sid
    return "id:" + str(id(session))


def _servers(session):
    """Returns the session's MCP server dicts."""
    servers = getattr(session, "mcp_servers", None)
    if not isinstance(servers, list):
        return []
    return [s for s in servers if isinstance(s, dict)]


def _server_url(session, name):
    """Looks up one server's URL by name.

  Args:
    session: Active session object.
    name: Server name from ``session.mcp_servers``.

  Returns:
    The server URL string, or None when absent.
  """
    for server in _servers(session):
        if server.get("name") == name:
            url = server.get("url")
            if isinstance(url, str) and url:
                return url
    return None


async def _get_client(session, server_name, url=None):
    """Returns an MCP client for the server, initializing it once.

  Args:
    session: Active session object.
    server_name: Server name from ``session.mcp_servers``.
    url: Optional known server URL (skips the lookup).

  Returns:
    An initialized (or at least initialization-attempted)
    ``taskbridge.MCPClient``, or None when the server is unknown.
  """
    store = _CLIENTS.setdefault(_session_key(session), {})
    client = store.get(server_name)
    if client is None:
        if url is None:
            url = _server_url(session, server_name)
            if url is None:
                return None
        client = taskbridge.MCPClient(session, url, timeout_sec=_TIMEOUT_SEC)
        store[server_name] = client
    if not getattr(client, "_spark_init_done", False):
        client._spark_init_done = True  # pylint: disable=protected-access
        try:
            await client.initialize()
        except Exception:  # pylint: disable=broad-exception-caught
            pass  # some servers need no session; the call is attempted anyway
    return client


def available(session):
    """Whether the task provides usable MCP servers.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    True when ``session.mcp_servers`` is non-empty.
  """
    return bool(getattr(session, "mcp_servers", None))


async def list_tools(session):
    """Returns the task's MCP tool catalog, or a partial/empty list.

  Performs the initialize handshake and ``tools/list`` for every server in
  ``session.mcp_servers`` (Streamable HTTP JSON-RPC through
  ``taskbridge.MCPClient``, which reuses the Mcp-Session-Id, passes
  Mcp-Protocol-Version, and parses JSON or SSE replies). A failing server
  contributes no tools; nothing is ever raised.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A list of ``(server_name, tool_dict)`` pairs.
  """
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
                    await log(f"mcp: server {name} unavailable"
                              f" ({type(exc).__name__}: {str(exc)[:120]})")
                except Exception:  # pylint: disable=broad-exception-caught
                    pass
    return pairs


def _tokens(text):
    """Lowercases and tokenizes text into alphanumeric words."""
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def _name_tokens(name):
    """Tokenizes a tool name, splitting snake_case and camelCase."""
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return set(re.findall(r"[a-z0-9]+", parts.lower()))


def _wanted(instruction):
    """Tokenizes the instruction, dropping stop words and simple plurals."""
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


def select(tools, instruction, k=30):
    """Picks the `k` tools most relevant to the instruction.

  Ranks by keyword overlap between the instruction and each tool's
  name + description (a name hit counts more than a description hit), so a
  catalog of hundreds of tools is never exposed whole.

  Args:
    tools: ``(server_name, tool_dict)`` pairs from :func:`list_tools`.
    instruction: The task instruction text.
    k: Maximum tools to return.

  Returns:
    The selected ``(server_name, tool_dict)`` pairs, best first.
  """
    if k <= 0:
        return []
    wanted = _wanted(instruction)
    scored = []
    for index, pair in enumerate(tools):
        server, tool = pair if isinstance(pair, tuple) and len(pair) == 2 else (None, {})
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
    return [(server, tool) for _, _, server, tool in scored[:k]]


def _sanitize(text):
    """Makes a name fragment safe for an OpenAI function name."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(text)).strip("_") or "x"


def _mangle(server, original, used):
    """Builds a unique ``server__tool`` name for an MCP tool.

  Args:
    server: Server name.
    original: Original tool name.
    used: Names minted by the current conversion call.

  Returns:
    A name of at most 64 characters, unique within `used` and across
    everything minted so far (collisions get a numeric suffix).
  """
    prefix = _sanitize(server)
    base = f"{prefix}__{_sanitize(original)}"
    if len(base) > 64:
        base = f"{prefix}__{_sanitize(original)[: max(1, 64 - len(prefix) - 2)]}"
    name, attempt = base, 1
    while (
        name in used
        or (name in _MANGLED and _ALIAS.get(name) != (server, original))
    ):
        suffix = f"_{attempt}"
        name = base[: 64 - len(suffix)] + suffix
        attempt += 1
    used.add(name)
    _MANGLED.add(name)
    return name


def _parameters(tool):
    """Normalizes an MCP inputSchema into an OpenAI parameters object."""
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
        schema = {"type": "object", "properties": {}}
    return schema


def to_openai_tools(tools):
    """Converts selected MCP tools to OpenAI tool definitions.

  Each tool's name is rewritten to its mangled ``server__tool`` form (on
  the tool dict itself, so the pipeline's exposed-name map stays in sync)
  and recorded in the alias table that :func:`call` resolves through.

  Args:
    tools: ``(server_name, tool_dict)`` pairs.

  Returns:
    A list of OpenAI function-tool definition dicts.
  """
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
        if tool.get("_spark_original") and tool.get("name") in _ALIAS:
            mangled = tool.get("name")  # already mangled by an earlier call
            used.add(mangled)
        else:
            mangled = _mangle(server_name, original, used)
        _ALIAS[mangled] = (server_name, original)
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
    """Formats a tools/call result dictionary as text.

  Args:
    result: The JSON-RPC result from ``MCPClient.call_tool``.

  Returns:
    The joined text content (or a JSON dump), prefixed with "error: " when
    the tool reported an error.
  """
    if not isinstance(result, dict):
        return str(result)
    parts = []
    content = result.get("content")
    if isinstance(content, list):
        parts += [
            item["text"] for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
    if not parts and isinstance(result.get("structuredContent"), (dict, list)):
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False,
                                default=str))
    text = "\n".join(parts).strip()
    if not text:
        text = json.dumps(result, ensure_ascii=False, default=str)
    return ("error: " if result.get("isError") else "") + text


async def call(session, server, name, arguments):
    """Calls one MCP tool and returns its text result.

  Resolves the mangled name back to the original tool, reuses (or creates
  and initializes) the server's client, and joins the result's text
  content. JSON and SSE replies are both handled by ``MCPClient``.

  Args:
    session: Active ``taskbridge.Session``.
    server: Server name from ``session.mcp_servers``.
    name: Exposed (mangled) tool name.
    arguments: JSON-serializable tool arguments.

  Returns:
    The tool's text output, or an error string.
  """
    server_name = str(server) if server else ""
    original = name
    mapped = _ALIAS.get(name)
    if mapped and (not server_name or mapped[0] == server_name):
        server_name, original = mapped
    try:
        client = await _get_client(session, server_name)
        if client is None:
            return f"error: no MCP server named {server_name!r} is available"
        result = await client.call_tool(original, arguments or {})
        return _result_text(result)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return f"error: MCP tool {name} failed: {type(exc).__name__}: {exc}"
