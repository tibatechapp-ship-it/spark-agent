"""The SPARK tool surface: schemas, tool dispatch, and unit normalization.

:data:`TOOLS` and its role variants are the OpenAI function-tool
definitions offered to each role; :func:`run_tool` executes one call in
the task container and always answers with a string (a tool failure is
an error message for the model, never a raised exception). Deterministic
engineering calls are normalized to SI and dimension-checked by
:func:`_param_si` before they reach a solver.
"""

import asyncio
import inspect
import math
import json
import os
import time

import taskbridge

from . import (builders, context, documents, engineering, engverify, guards, mcp,
               units, vision)


def _tool(name, _description, /, *, required=None, **params):
    """Builds an OpenAI function-tool definition.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: Parameter names the model must send (defaults to all of
      them).
    **params: Parameter names mapped to JSON Schema type strings.

  Returns:
    An OpenAI tool-definition dict.
  """
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": _description,
            "parameters": {
                "type": "object",
                "properties": {k: {"type": v} for k, v in params.items()},
                "required": list(required) if required else list(params),
            },
        },
    }


_BLOCK_SCHEMA = {"type": "object", "properties": {"type": {"type": "string", "enum": ["title", "heading", "subheading", "paragraph", "bullets", "numbered", "table", "page_break"]}, "text": {"type": "string", "description": "For heading, subheading, paragraph."}, "items": {"type": "array", "items": {"type": "string"}, "description": "For bullets, numbered."}, "columns": {"type": "array", "items": {"type": "string"}, "description": "For table."}, "rows": {"type": "array", "items": {"type": "array", "items": {"description": "A number, text, true/false, or null."}}, "description": "For table: one list of cells per row."}}}
BUILDERS = {
    "write_spreadsheet": (".xlsx", "sheets"),
    "write_document": (".docx", "blocks"),
    "write_pdf": (".pdf", "blocks"),
}


def _builder_tools():
    """The three structured deliverable writers, with nested schemas."""
    cell = {"description": "A number, text, true/false, null, or an object"
                       " {formula, value} where value is the computed result."}
    sheet = {"type": "object", "properties": {
        "name": {"type": "string"},
        "columns": {"type": "array", "items": {"type": "string"},
                    "description": "Header names; they fix the column count and freeze."},
        "rows": {"type": "array", "items": {"type": "array", "items": cell}},
        "number_formats": {"type": "object", "description": "Column index or"
                           " letter to an Excel format code, e.g. {\"3\": \"0.00\"}."}},
        "required": ["name"]}
    common = (" Needs no library or code. It replaces any file at the path, so"
              " edit a provided template with python3 instead. Reopen the file"
              " afterwards with read_document to check its content.")
    return [
        {"type": "function", "function": {
            "name": "write_spreadsheet",
            "description": ("Write a valid .xlsx workbook from structured data."
                " Use it for new spreadsheet deliverables. Send numbers as JSON"
                " numbers, not text. Every formula needs a value:"
                " {\"formula\": \"=SUM(D2:D10)\", \"value\": 150} where value"
                " is the result you computed, so readers that do not recalculate"
                " still see it." + common),
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Destination ending in .xlsx."},
                "sheets": {"type": "array", "items": sheet}},
                "required": ["path", "sheets"]}}},
        {"type": "function", "function": {
            "name": "write_document",
            "description": ("Write a valid .docx document from a title and blocks:"
                " heading, subheading, paragraph, bullets, numbered, table (columns"
                " and rows), page_break. Use it for new memos, letters, and reports"
                " in Word format." + common),
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Destination ending in .docx."},
                "title": {"type": "string"},
                "blocks": {"type": "array", "items": _BLOCK_SCHEMA}},
                "required": ["path", "title", "blocks"]}}},
        {"type": "function", "function": {
            "name": "write_pdf",
            "description": ("Write a valid multi-page .pdf report from a title and"
                " the same blocks as write_document: wrapped text, bullets, and"
                " tables with repeating headers. Text must be Latin. Use it for"
                " new text-and-table PDF deliverables." + common),
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Destination ending in .pdf."},
                "title": {"type": "string"},
                "blocks": {"type": "array", "items": _BLOCK_SCHEMA}},
                "required": ["path", "title", "blocks"]}}},
    ]


TOOLS = [
    _tool(
        "bash",
        "Run a bash command and return its exit code and output. Default"
        " timeout 120 s; pass timeout_sec (up to 600) for long runs such"
        " as optimizers or mesh solves.",
        command="string",
        timeout_sec="integer",
        required=("command",),
    ),
    _tool(
        "read_file",
        "Read a text file. Long files are clipped; pass offset (character"
        " position, from 0) and optionally limit to read them in full,"
        " page by page.",
        path="string",
        offset="integer",
        limit="integer",
        required=("path",),
    ),
    _tool(
        "write_file",
        "Create or overwrite a file; parent folders are created. Pass"
        " append=true to add content at the end, for files too large for"
        " one call.",
        path="string",
        content="string",
        append="boolean",
        required=("path", "content"),
    ),
    *_builder_tools(),
    _tool(
        "record_fact",
        "Record a key engineering value you took from a project file, so"
        " your numbers can be traced and checked. Use it for every number"
        " your deliverables rely on: the value, the source file path,"
        " where in the file it is (page, sheet, cell, revision), and its"
        " unit; and a specific key naming that one quantity, such as"
        " feeder_F2_load_kw. Reuse a key only for the same quantity from"
        " another source. Pass resolves=true when this value settles a"
        " disagreement recorded under the same key.",
        value="string",
        source="string",
        detail="string",
        unit="string",
        quantity="string",
        resolves="boolean",
        required=("value", "source"),
    ),
    {
        "type": "function",
        "function": {
            "name": "solve_engineering",
            "description": (
                "Deterministic engineering calculation with independent"
                " verification and unit checking. params maps each"
                " parameter to an object {value, unit} (or a bare number"
                " in SI); report_units optionally names output units to"
                " report alongside SI. Returns JSON: status"
                " verified/needs_review, answer_si, answer_display,"
                " formulas, assumptions, and the verification checks. Use"
                " numbers from a result only when its status is verified."
                " verified means the arithmetic is right; check the"
                " assumptions against the method the task prescribes."
                " Covers 25 solvers: beam UDL, cantilever UDL, point-load"
                " beam, column buckling, steel tension LRFD, diaphragm force"
                " (ASCE 7), hydrostatic wall, Manning channel, concrete"
                " takeoff, Rankine earth pressure, weir discharge, bearing"
                " capacity (terzaghi_bearing), consolidation settlement,"
                " three-phase power, voltage drop, feeder losses, cable"
                " ampacity, short-circuit current, LMTD heat exchanger, pump"
                " power, pipe head loss, duct friction, orifice flow,"
                " lifecycle NPV/EUAC, and FDS mesh ratio."
                " Call list_engineering_tools for the full catalog."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "problem": {
                        "type": "string",
                        "enum": sorted(engineering.TOOLS),
                    },
                    "params": {"type": "object"},
                    "report_units": {"type": "object"},
                },
                "required": ["problem", "params"],
            },
        },
    },
    _tool(
        "check_units",
        "Convert a value between units with dimensional checking (e.g."
        " 200 N/mm^2 to GPa, 1 m/km to %, or 20 degC to degF).",
        value="number",
        from_unit="string",
        to_unit="string",
    ),
    _tool(
        "list_engineering_tools",
        "Catalog of the deterministic engineering tools: parameters,"
        " example units, outputs, formulas, and assumptions for each.",
    ),
    _tool(
        "edit_file",
        "Replace an exact unique substring inside a text file without"
        " rewriting the whole file.",
        path="string",
        old_text="string",
        new_text="string",
    ),
    _tool(
        "check_constraint",
        "Record a constraint check. status must be pass, fail, or unknown."
        " kind=hard (default) or soft is for limits YOUR OWN design must"
        " meet. Use kind=finding for a violation you discovered in an"
        " existing design you were asked to review or report on.",
        cid="string",
        description="string",
        kind="string",
        status="string",
        evidence="string",
        margin="string",
        required=("cid", "description", "status"),
    ),
    _tool(
        "inspect_visual",
        "Render a PDF drawing page or inspect a PNG/JPEG/WEBP/GIF image"
        " visually (attaches a high-detail multimodal image block for the"
        " next turn plus extracted text preview). Pass crop as a JSON list"
        " [x0,y0,x1,y1] in 0..1 to zoom into a table or title block.",
        path="string",
        page="integer",
        dpi="integer",
        crop="string",
        required=("path",),
    ),
    _tool(
        "check_aabb_clash",
        "Check pairwise 3D axis-aligned bounding-box clashes and minimum"
        " clearance (metres) for MEP/BIM routing items. boxes_json must be"
        " a JSON array of objects with name, x0, y0, z0, x1, y1, z1."
        " A hard clash needs overlap on every axis above tolerance"
        " (metres, default 0.001). mode picks how clearance is measured:"
        " euclidean (default, straight-line), axis (largest single-axis"
        " gap, as when boxes are inflated), or facing (gap only between"
        " boxes that overlap on the other two axes). Match the task's rule.",
        boxes_json="string",
        min_clearance="number",
        tolerance="number",
        mode="string",
        required=("boxes_json",),
    ),
    _tool(
        "sim_error_metrics",
        "Convergence/error metrics for paired simulation runs (CFD/FDS grid"
        " studies, measured-vs-predicted). observed_json and predicted_json"
        " are equal-length JSON arrays of numbers; returns RMSE, bias, MAE,"
        " max abs error, relative RMSE, and a generic verdict (converged below"
        " 5%, marginal below 15%; the task's own tolerance governs)."
        " Quantify convergence before citing any simulation result.",
        observed_json="string",
        predicted_json="string",
        required=("observed_json", "predicted_json"),
    ),
    _tool(
        "read_document",
        "Extract the text of a PDF, DOCX, XLSX, or PPTX file, including"
        " comments, tracked changes, hidden sheets, formulas, headers, and"
        " notes. first_page and last_page limit a PDF; offset pages through"
        " long output.",
        path="string",
        first_page="integer",
        last_page="integer",
        offset="integer",
        required=("path",),
    ),
]
MCP_CATALOG_TOOLS = [
    _tool(
        "mcp_find",
        "Search the deferred MCP tool catalog by keyword to discover"
        " server name, tool name, and parameter schema.",
        query="string",
    ),
    _tool(
        "mcp_call",
        "Call any MCP tool discovered via mcp_find by server name,"
        " tool name, and JSON object arguments.",
        server="string",
        tool="string",
        arguments="string",
    ),
]
READ_ONLY = TOOLS[:2]
PLANNER_TOOLS = READ_ONLY + [
    t for t in TOOLS if t["function"]["name"] in ("inspect_visual", "read_document")
]


def _flag(value):
    return value is True or str(value).strip().lower() in ("true", "1", "yes")


def _read_page(text, offset, limit):
    """One page of a long text, with the offset of the next page."""
    start = max(0, int(offset or 0))
    size = context.RESULT_CHARS - 200
    if limit:
        size = max(1, min(size, int(limit)))
    if start >= len(text) and text:
        return f"[offset {start} is past the end of the file ({len(text)} characters)]"
    end = min(len(text), start + size)
    more = (f"next offset={end}" if end < len(text) else "end of file")
    return f"[characters {start}-{end} of {len(text)}; {more}]\n{text[start:end]}"
_SI_TOOL_NAMES = {
    "solve_engineering", "check_units", "list_engineering_tools",
    "inspect_visual", "check_aabb_clash", "sim_error_metrics",
    "read_document",
}
VERIFIER_TOOLS = READ_ONLY + [
    t for t in TOOLS if t["function"]["name"] in _SI_TOOL_NAMES
]


def _param_si(name, raw, expected_dim):
    """Normalizes one engineering parameter to SI with a dimension check.

  Accepts ``{"value": v, "unit": u}``, a ``[v, u]`` pair, or a bare SI
  number; unit spellings are repaired by :func:`spark.units.clean_unit`
  (case is handled by the lookup itself).

  Args:
    name: Parameter name, for error messages.
    raw: The parameter as the model sent it.
    expected_dim: Dimension tuple the parameter must carry.

  Returns:
    The parameter's value in SI.

  Raises:
    units.UnitError: If the unit is unknown or dimensionally wrong.
  """
    if isinstance(raw, dict):
        val, unit = raw.get("value"), raw.get("unit") or ""
    elif isinstance(raw, (list, tuple)) and len(raw) > 1:
        val, unit = raw[0], raw[1]
    else:
        val, unit = raw, ""
    if not unit:
        # A bare number carries no dimension to check; the tool contract says
        # bare numbers are SI.
        return float(val)
    val_si, dim = units.to_si(val, units.clean_unit(str(unit)))
    if not units.dim_ok(dim, expected_dim):
        raise units.UnitError(
            "parameter %s: unit %r has dimension %s, expected %s"
            % (name, unit, tuple(dim), tuple(expected_dim))
        )
    return val_si


def _thermal_si(name, raw):
    """SI value of a solver input given with a temperature or power unit
    the four-dimension engine cannot express; None for every other input."""
    val, unit = ((raw.get("value"), raw.get("unit")) if isinstance(raw, dict)
                 else (raw[0], raw[1]))
    unit = str(unit)
    if name in ("T_h_in", "T_h_out", "T_c_in", "T_c_out", "T_inf"):
        return units.convert_temperature(val, unit, "K")
    if name == "Q_kW":
        watts, dim = units.to_si(val, units.clean_unit(unit))
        if not units.dim_ok(dim, (2, 1, -3, 0)):
            raise units.UnitError(f"parameter Q_kW: {unit!r} is not a power unit")
        return watts / 1000.0
    if name in ("cp", "U"):
        scaled = units.per_kelvin(unit)
        if scaled is not None:
            factor, dim = scaled
            want = (2, 0, -2, 0) if name == "cp" else (0, 1, -3, 0)
            if not units.dim_ok(dim, want):
                raise units.UnitError(f"parameter {name}: wrong unit {unit!r}")
            return float(val) * factor
    return None


async def _build(session, name, args, state):
    """Writes one structured deliverable; errors come back as text for the model."""
    ext, key = BUILDERS[name]
    path = str(args.get("path") or "")
    if not path.lower().endswith(ext):
        return f"error: {name} writes {ext} files, and {path!r} does not end with {ext}"
    if not isinstance(args.get(key), list):
        return f"error: {name} needs a {key} list"
    if key == "sheets":
        data = builders.spreadsheet_bytes(args[key])
        summary = "; ".join(
            f"{sheet['name']}: {len(sheet.get('rows') or [])} rows x"
            f" {len(sheet.get('columns') or []) or max((len(r) for r in sheet.get('rows') or []), default=0)}"
            " columns" for sheet in args[key][:6])
    else:
        title = args.get("title")
        if not isinstance(title, str) or not title.strip():
            return f"error: {name} needs a title"
        data = (builders.document_bytes if ext == ".docx" else builders.report_bytes)(
            title, args[key])
        summary = (f"{len(args[key])} blocks,"
                   f" {sum(1 for b in args[key] if isinstance(b, dict) and b.get('type') == 'table')} tables")
    wrote = await session.write_file(path, data)
    vision.clear_cache()
    if state is not None:
        state["files"].add(path)
    return f"wrote {path} ({ext[1:]}: {summary}; {wrote} bytes); reopen it to check the content"


async def run_tool(session, fn, mcp_map=None, ledger=None, state=None,
                   mcp_catalog=None, constraint_ledger=None):
    """Executes one tool call in the task container and returns its output.

  Rewrites ``fn["arguments"]`` as canonical JSON (or ``"{}"`` if invalid) so
  the conversation history stays valid for strict endpoints. A
  ``record_fact`` call appends to `ledger` when one is active; a
  ``write_file`` or ``solve_engineering`` call records evidence in `state`
  when one is active. Any tool failure is returned as an error string for
  the model, never raised.

  Args:
    session: Active ``taskbridge.Session``.
    fn: Function-call dict with ``name`` and ``arguments``.
    mcp_map: Optional mapping of exposed MCP tool name to ``(server,
      tool_dict)``.
    ledger: Optional :class:`spark.ledger.FactLedger` that receives
      ``record_fact`` calls.
    state: Optional run-state dict receiving evidence for the final
      summary footer (files written, computations solved).
    mcp_catalog: Optional full ``(server, tool)`` catalog for the
      ``mcp_find`` fallback tool.

  Returns:
    The clipped tool output or an error string.
  """
    name = fn["name"]
    try:
        args = json.loads(fn["arguments"] or "{}")
        if not isinstance(args, dict):
            raise TypeError("not a JSON object")
        fn["arguments"] = json.dumps(args, allow_nan=False)
    except (TypeError, ValueError) as exc:
        fn["arguments"] = "{}"
        return (
            f"error: the arguments are not a JSON object ({exc}); send the call"
            " again"
        )
    try:
        if isinstance(state, dict) and "tools_started" not in state:
            # Files untouched since the first tool call predate the work.
            state["tools_started"] = time.monotonic()
        if name == "bash":
            timeout = args.get("timeout_sec")
            if isinstance(timeout, str):
                try:
                    timeout = float(timeout)
                except ValueError:
                    timeout = None
            if (not isinstance(timeout, (int, float)) or not timeout > 0
                    or math.isinf(timeout)):
                timeout = 120
            cap = (getattr(session, "limits", None) or {}).get(
                "exec_timeout_sec"
            ) or 600
            left = session.time_left()
            if left is not None:
                cap = min(cap, max(1, int(left) - 2))
                mark = (state or {}).get("wrap_at") if isinstance(state, dict) else None
                if mark and left - mark > 30:
                    # Leave the stage time to read the result and answer.
                    cap = min(cap, max(60, int(left - mark)))
            try:
                result = await session.exec(
                    args["command"], timeout_sec=max(1, min(int(timeout), cap))
                )
            finally:
                if guards.may_write(args["command"]):
                    vision.clear_cache()  # a regenerated plot must be re-read
            return context.clip(f"exit code {result['exit_code']}\n{result['output']}")
        if name == "read_file":
            data = await session.read_file(args["path"])
            if b"\x00" in data[:8192]:
                return (
                    f"[binary file {args['path']}: not shown as text; inspect it"
                    " with bash or extract it with a python3 tool"
                    + (" or read_document]" if str(args["path"]).lower().endswith(
                        documents.FORMATS) else "]")
                )
            text = data.decode("utf-8", "replace")
            if args.get("offset") is not None or args.get("limit"):
                return _read_page(text, args.get("offset"), args.get("limit"))
            if len(text) > context.RESULT_CHARS:
                return (f"[long file, {len(text)} characters; read it in full"
                        " with read_file offset=0 and following pages]\n"
                        + context.clip(text))
            return text
        if name == "read_document":
            text = await documents.extract(
                session, args["path"], args.get("first_page") or 1,
                args.get("last_page") or 0)
            if not text.strip():
                return "[no text found in this document]"
            if args.get("offset") is not None or len(text) > context.RESULT_CHARS:
                return _read_page(text, args.get("offset"), None)
            return text
        if name == "write_file":
            if _flag(args.get("append")):
                wrote = await session.write_file(
                    args["path"], args["content"], append=True)
            else:
                wrote = await session.write_file(args["path"], args["content"])
            vision.clear_cache()
            if state is not None:
                state["files"].add(args["path"])
            return f"wrote {wrote} bytes to {args['path']}"
        if name in BUILDERS:
            return await _build(session, name, args, state)
        if name == "record_fact":
            if ledger is None:
                return "error: no fact ledger is active in this step"
            kwargs = {
                "detail": str(args.get("detail") or ""),
                "unit": str(args["unit"]) if args.get("unit") else None,
            }
            # `quantity` is an optional ledger extension: pass it only when the
            # active ledger implementation understands it.
            if args.get("quantity"):
                params = inspect.signature(ledger.add).parameters
                if "quantity" in params:
                    kwargs["quantity"] = str(args["quantity"])
            if _flag(args.get("resolves")) and hasattr(ledger, "resolve"):
                ledger.resolve(args.get("quantity"), str(args["source"]),
                               kwargs["detail"])
            item = ledger.add(str(args["value"]), str(args["source"]), **kwargs)
            note = f"recorded: {item.value}"
            if item.unit:
                note += f" {item.unit}"
            note += f" from {item.source_path}"
            return f"{note} ({item.detail})" if item.detail else note
        if name == "solve_engineering":
            problem = str(args.get("problem") or "?")

            def _record_fail(exc):
                if state is not None:
                    state["solves"].append({
                        "problem": problem,
                        "status": "failed",
                        "checks_passed": 0,
                        "error": f"{type(exc).__name__}: {exc}",
                    })

            try:
                if problem not in engineering.TOOLS:
                    raise ValueError(
                        "unknown problem %r; call list_engineering_tools for the"
                        " catalog" % problem
                    )
                spec = engineering.TOOLS[problem]
                params = args.get("params") or {}
                if isinstance(params, str):
                    params = json.loads(params)
                if not isinstance(params, dict):
                    raise TypeError(
                        "params must be an object of parameter names to values"
                    )
                si = {}
                temps = [params.get(k) for k in
                         ("T_h_in", "T_h_out", "T_c_in", "T_c_out")
                         if k in spec["params"]]
                tagged = {bool(t.get("unit") if isinstance(t, dict) else
                               isinstance(t, (list, tuple)) and len(t) > 1
                               and t[1]) for t in temps}
                if len(tagged) > 1:
                    raise ValueError("give a unit for every temperature or"
                                     " for none of them")
                for pname, dim in spec["params"].items():
                    if pname not in params:
                        raise ValueError(
                            f"missing parameter {pname} for {problem}; expected:"
                            f" {', '.join(spec['params'])}"
                        )
                    raw_p = params[pname]
                    has_unit = (
                        (isinstance(raw_p, dict) and bool(raw_p.get("unit")))
                        or (isinstance(raw_p, (list, tuple)) and len(raw_p) > 1 and bool(raw_p[1]))
                    )
                    thermal = (_thermal_si(pname, raw_p)
                               if has_unit else None)
                    val_si = (_param_si(pname, raw_p, dim) if thermal is None
                              else thermal)
                    if pname.endswith("_deg") and has_unit:
                        val_si = math.degrees(val_si)
                    si[pname] = val_si
                out = spec["fn"](**si)
                checks, ok = engverify.verify(problem, si, out)
                display = {}
                report = args.get("report_units")
                if isinstance(report, str):
                    try:
                        report = json.loads(report)
                    except ValueError:
                        report = None
                if not isinstance(report, dict):
                    report = {}
                for key, unit in report.items():
                    try:
                        factor, dim = units.parse_unit(units.clean_unit(str(unit)))
                        expected = spec["outputs"].get(key)
                        if key in out and expected is not None and units.dim_ok(
                            dim, expected
                        ):
                            display[key] = {"value": out[key] / factor, "unit": unit}
                    except units.UnitError:
                        pass  # a wrong report unit is skipped, never trusted
                if state is not None:
                    state["solves"].append({
                        "problem": problem,
                        "status": "verified" if ok else "needs_review",
                        "checks_passed": sum(1 for c in checks if c["passed"]),
                        # Numeric outputs kept for the phase-1 verified-value
                        # gate (spark.gates.verified_value_gaps); capped and
                        # filtered so clash/mesh reports never bloat state.
                        "outputs": {k: v for k, v in list(out.items())[:12]
                                    if isinstance(v, (int, float))
                                    and not isinstance(v, bool)},
                    })
                return context.clip(json.dumps({
                    "status": "verified" if ok else "needs_review",
                    "problem": problem,
                    "discipline": spec["discipline"],
                    "answer_si": out,
                    "answer_display": display,
                    "formulas": spec["formulas"],
                    "assumptions": spec["assumptions"],
                    "checks": checks,
                }, ensure_ascii=False))
            except (units.UnitError, engineering.EngineeringError, ValueError,
                    TypeError, KeyError, ArithmeticError) as exc:
                _record_fail(exc)
                return f"error: {type(exc).__name__}: {exc}"
        if name == "check_units":
            temp = units.convert_temperature(
                args["value"], args["from_unit"], args["to_unit"])
            if temp is not None:
                return json.dumps({"value": temp, "unit": args["to_unit"],
                                   "note": "absolute temperature conversion"})
            value, dim = units.to_si(
                args["value"], units.clean_unit(str(args["from_unit"]))
            )
            factor, dim2 = units.parse_unit(
                units.clean_unit(str(args["to_unit"]))
            )
            if not units.dim_ok(dim, dim2):
                return f"error: dimension mismatch {dim} vs {dim2}"
            return json.dumps({"value": value / factor, "unit": args["to_unit"]})
        if name == "list_engineering_tools":
            return context.clip(json.dumps({
                k: {
                    "discipline": v["discipline"],
                    "example_units": v["example_units"],
                    "outputs": sorted(v["outputs"]),
                    "formulas": v["formulas"],
                    "assumptions": v["assumptions"],
                }
                for k, v in engineering.TOOLS.items()
            }, ensure_ascii=False))
        if name == "edit_file":
            raw_path = str(args["path"])
            workdir = getattr(session, "workdir", "") or ""
            if os.path.isabs(raw_path):
                full = os.path.normpath(raw_path)
                if workdir:
                    base = os.path.normpath(workdir)
                    if full != base and not full.startswith(base + os.sep):
                        return (
                            f"error: absolute path {raw_path!r} escapes workdir {base!r};"
                            " pass a path inside the project directory"
                        )
            elif workdir:
                base = os.path.normpath(workdir)
                full = os.path.normpath(os.path.join(base, raw_path))
                if full != base and not full.startswith(base + os.sep):
                    return (
                        f"error: relative path {raw_path!r} escapes workdir {base!r};"
                        " pass a path inside the project directory"
                    )
            else:
                full = os.path.normpath(raw_path)
            data = (await session.read_file(full)).decode("utf-8")
            old_text = str(args["old_text"])
            new_text = str(args["new_text"])
            if not old_text:
                return "error: old_text must not be empty"
            count = data.count(old_text)
            if count == 0:
                return f"error: old_text not found in {full}"
            if count > 1:
                return (
                    f"error: old_text matched {count} places in {full}; include"
                    " more surrounding context"
                )
            updated = data.replace(old_text, new_text, 1)
            wrote = await session.write_file(full, updated)
            if state is not None:
                state["files"].add(full)
            return f"replaced 1 occurrence in {full} ({wrote} bytes)"
        if name == "inspect_visual":
            res = await vision.inspect_visual(
                session,
                args.get("path", ""),
                page=args.get("page", 1),
                dpi=args.get("dpi", vision.DEFAULT_DPI),
                crop=args.get("crop"),
            )
            if res.get("ok") and res.get("image_block") and state is not None:
                imgs = state.setdefault("pending_images", [])
                if len(imgs) < vision.MAX_IMAGES_PER_TURN:
                    label = f"{res.get('path')} (p.{res.get('page', 1)})"
                    if res.get("crop"):
                        label += f" crop={res['crop']}"
                    imgs.append({
                        "label": label,
                        "block": res["image_block"],
                    })
                else:
                    return (
                        res.get("summary", "inspect_visual ok")
                        + f" [note: image not attached because"
                        f" {vision.MAX_IMAGES_PER_TURN} images are"
                        " already queued for this turn; call again separately]"
                    )
            return res.get("summary", "inspect_visual failed")
        if name == "check_aabb_clash":
            raw_boxes = args.get("boxes_json", "[]")
            boxes = json.loads(raw_boxes) if isinstance(raw_boxes, str) else raw_boxes
            if not isinstance(boxes, list):
                return "check_aabb_clash error: boxes_json must be a JSON list"
            extra = {}
            if args.get("tolerance") is not None:
                extra["tolerance"] = args["tolerance"]
            if args.get("mode"):
                extra["mode"] = str(args["mode"])
            result = engineering.aabb_clash_check(
                boxes, min_clearance=args.get("min_clearance", 0.0), **extra
            )
            if len(result["clashes"]) > 200:
                result = dict(result, clashes=result["clashes"][:200],
                              note="only the first 200 clashes are listed")
            return json.dumps(result, ensure_ascii=False)
        if name == "sim_error_metrics":
            parsed = []
            for key in ("observed_json", "predicted_json"):
                raw = args.get(key, "[]")
                vals = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(vals, list) or not vals:
                    return f"sim_error_metrics error: {key} must be a non-empty JSON list"
                parsed.append(vals)
            result = engineering.sim_error_metrics(parsed[0], parsed[1])
            return json.dumps(result, ensure_ascii=False)
        if name == "check_constraint":
            if constraint_ledger is None:
                return "error: no constraint ledger is active in this step"
            item = constraint_ledger.record(
                args["cid"],
                args["description"],
                kind=args.get("kind") or "hard",
                status=args["status"],
                evidence=args.get("evidence") or "",
                margin=args.get("margin"),
            )
            gate = constraint_ledger.hard_gate()
            return f"constraint {item.cid} [{item.kind}]={item.status} (G={gate})"
        if mcp_map and name in mcp_map:
            server, _ = mcp_map[name]
            vision.clear_cache()
            return context.clip(await mcp.call(session, server, name, args))
        if name == "mcp_find":
            if not mcp_catalog:
                return "no deferred MCP catalog available"
            hits = mcp.find(mcp_catalog, str(args.get("query") or ""), k=10)
            if not hits:
                return "no matching MCP tools found"
            return mcp.describe(hits)
        if name == "mcp_call":
            server = str(args.get("server") or "")
            tool = str(args.get("tool") or "")
            if not server or not tool:
                return "error: mcp_call needs server and tool names (see mcp_find)"
            raw_args = args.get("arguments") or {}
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(parsed, dict):
                return "error: arguments must be a JSON object"
            if (isinstance(state, dict) and state.get("mcp_read_only")
                    and not any(str(s) == server and tool in (
                        t.get("name"), t.get("_spark_original"))
                        for s, t in mcp_catalog or [])):
                return ("error: refused, this stage is read-only. Use"
                        " mcp_find to see the tools available here.")
            vision.clear_cache()
            return context.clip(await mcp.call(session, server, tool, parsed))
        return f"error: there is no tool named {name}"
    # ValueError also covers content with an unpaired surrogate.
    except (taskbridge.TaskError, KeyError, ValueError, TypeError, OSError,
            asyncio.TimeoutError) as exc:
        return f"error: {type(exc).__name__}: {exc}"
    except Exception as exc:  # pylint: disable=broad-exception-caught
        if isinstance(exc, taskbridge.Cancelled):
            raise
        return f"error: {type(exc).__name__}: {exc}"
