"""Task MCP server integration.

Some tasks expose project applications (documents, spreadsheets, email,
CAD) as local MCP tool servers reachable through the protocol's ``http``
request type. Catalogs can hold hundreds of tools (~500 KB), so the module
must discover, filter, and expose a relevant subset to the model instead of
dumping the whole catalog into the context.

The baseline is a stub that reports no MCP support, so the pipeline skips
MCP cleanly; the engineering stage implements it over
``taskbridge.MCPClient`` (Streamable HTTP JSON-RPC: initialize,
tools/list, tools/call, session header reuse, JSON or SSE replies),
keeping these signatures.
"""


def available(session):
  """Whether the task provides usable MCP servers.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    True when ``session.mcp_servers`` is non-empty.
  """
  return bool(getattr(session, "mcp_servers", None))


async def list_tools(session):
  """Returns the task's MCP tool catalog, or an empty list.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    A list of ``(server_name, tool_dict)`` pairs. Baseline: empty.
  """
  return []


def select(tools, instruction, k=30):
  """Picks the `k` tools most relevant to the instruction.

  Args:
    tools: ``(server_name, tool_dict)`` pairs from :func:`list_tools`.
    instruction: The task instruction text.
    k: Maximum tools to return.

  Returns:
    The selected ``(server_name, tool_dict)`` pairs. Baseline: empty.
  """
  return []


def to_openai_tools(tools):
  """Converts selected MCP tools to OpenAI tool definitions.

  Args:
    tools: ``(server_name, tool_dict)`` pairs.

  Returns:
    A list of OpenAI tool-definition dicts. Baseline: empty.
  """
  return []


async def call(session, server, name, arguments):
  """Calls one MCP tool and returns its text result.

  Args:
    session: Active ``taskbridge.Session``.
    server: Server name from ``session.mcp_servers``.
    name: Tool name.
    arguments: JSON-serializable tool arguments.

  Returns:
    The tool's text output, or an error string. Baseline: an error note.
  """
  return f"error: MCP is not available in this build (tool {name})"
