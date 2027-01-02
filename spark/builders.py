"""Deliverable builders: valid XLSX, DOCX, and PDF files from structured data.

Task containers do not all carry openpyxl or python-docx, and a model that
writes Office XML by hand usually produces a file no reader opens. The
builders turn a JSON description into a file every reader opens, using the
Python standard library only, so the worker can deliver a spreadsheet, a
document, or a report in any container with any model.

Every builder validates the description first and raises :class:`BuilderError`
naming the offending item, so a wrong call comes back to the model as a
precise message instead of a corrupt file.
"""

import io
import math
import re
import unicodedata
import zipfile

MAX_SHEETS = 30
MAX_ROWS = 20_000
MAX_COLS = 256
MAX_CELLS = 500_000
MAX_TEXT = 32_767  # Excel's limit on one cell
MAX_BLOCKS = 2_000

XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CT_SHEET = ("application/vnd.openxmlformats-officedocument."
            "spreadsheetml.worksheet+xml")

BUILTIN_FORMATS = {"General": 0, "0": 1, "0.00": 2, "#,##0": 3,
                   "#,##0.00": 4, "0%": 9, "0.00%": 10, "0.00E+00": 11,
                   "#,##0 ;[Red]-#,##0 ": 37, "#,##0.00;[Red]-#,##0.00": 38,
                   "mm-dd-yy": 14, "yyyy-mm-dd": 14, "hh:mm AM/PM": 18}
BLOCK_TYPES = ("title", "heading", "subheading", "paragraph", "bullets",
               "numbered", "table", "page_break")


class BuilderError(ValueError):
    """A description the builders refuse; the message names the fix."""


# Characters XML 1.0 cannot carry; one of them makes the whole file unreadable.
_XML_INVALID = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
# Text that is unmistakably an Excel formula: =SUM(B2:B9), =B2*C2, =$D$4.
_BARE_FORMULA = re.compile(
    r"^=\s*(?:[A-Za-z][A-Za-z0-9.]*\(.*\)|\$?[A-Z]{1,3}\$?\d+(?:\s*[-+*/^]\s*\S+)?)\s*$",
    re.S)


def _xml(text):
    """Escapes text for an XML element body."""
    return (_XML_INVALID.sub("", str(text)).replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _attr(text):
    """Escapes text for a double-quoted XML attribute."""
    return _xml(text).replace('"', "&quot;")


def _text(value, where, limit=MAX_TEXT):
    """A required non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise BuilderError(f"{where} must be a non-empty string")
    if len(value) > limit:
        raise BuilderError(f"{where} is {len(value)} characters; the limit is {limit}")
    return value


def _display(value):
    """How a table cell or list item reads in a document."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    return str(value)


def _table(columns, rows, where):
    """Validates a table: `columns` names, `rows` no wider than `columns`.

    Short rows are padded with blanks (nothing is lost); a row with more
    cells than columns is refused because dropping cells would lose data.
    """
    if not isinstance(columns, list) or not columns:
        raise BuilderError(f"{where}.columns must be a non-empty list of names")
    columns = [_text(_display(c), f"{where}.columns[{i}]") for i, c in enumerate(columns)]
    if len(columns) > MAX_COLS:
        raise BuilderError(f"{where} has {len(columns)} columns; the limit is {MAX_COLS}")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise BuilderError(f"{where}.rows must be a list of rows")
    fixed = []
    for index, row in enumerate(rows):
        if not isinstance(row, list):
            raise BuilderError(f"{where}.rows[{index}] must be a list of cell values")
        if len(row) > len(columns):
            raise BuilderError(
                f"{where}.rows[{index}] has {len(row)} cells but the table has"
                f" {len(columns)} columns; add the missing column name or drop"
                " the extra cells")
        fixed.append([_display(c) for c in row] + [""] * (len(columns) - len(row)))
    return columns, fixed


def _blocks(blocks):
    """Validates document blocks and returns them normalized."""
    if not isinstance(blocks, list) or not blocks:
        raise BuilderError("blocks must be a non-empty list")
    if len(blocks) > MAX_BLOCKS:
        raise BuilderError(f"{len(blocks)} blocks; the limit is {MAX_BLOCKS}")
    out = []
    for index, block in enumerate(blocks):
        where = f"blocks[{index}]"
        if not isinstance(block, dict):
            raise BuilderError(f"{where} must be an object with a type")
        kind = block.get("type")
        if kind not in BLOCK_TYPES:
            raise BuilderError(
                f"{where}.type {kind!r} is unknown; use one of {', '.join(BLOCK_TYPES)}")
        item = {"type": kind}
        if kind == "table":
            item["columns"], item["rows"] = _table(
                block.get("columns"), block.get("rows"), where)
        elif kind in ("bullets", "numbered"):
            items = block.get("items")
            if not isinstance(items, list) or not items:
                raise BuilderError(f"{where}.items must be a non-empty list")
            item["items"] = [_text(_display(i), f"{where}.items[{i}]")
                             for i, i in enumerate(items)]
        elif kind != "page_break":
            item["text"] = _text(block.get("text"), f"{where}.text", 100_000)
        out.append(item)
    return out


# ----------------------------------------------------------------- XLSX

_COL_RE = re.compile(r"^[A-Z]{1,3}$")


def _column_index(key, width, where):
    """0-based column index from an index or a letter such as ``D``."""
    if isinstance(key, bool):
        raise BuilderError(f"{where} key {key!r} is not a column")
    if isinstance(key, int):
        index = key
    elif isinstance(key, str) and key.strip().isdigit():
        index = int(key.strip())
    elif isinstance(key, str) and _COL_RE.match(key.strip().upper()):
        index = 0
        for char in key.strip().upper():
            index = index * 26 + ord(char) - 64
        index -= 1
    else:
        raise BuilderError(f"{where} key {key!r} is not a column index or letter")
    if not 0 <= index < width:
        raise BuilderError(f"{where} names column {key!r}, outside 0..{width - 1}")
    return index


def _letters(index):
    """0-based column index to Excel letters: 0 -> A, 26 -> AA."""
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def _number(value, where):
    if not math.isfinite(value):
        raise BuilderError(f"{where}: {value} is not a finite number")
    return str(value) if isinstance(value, int) else repr(value)


def _cell(ref, value, style):
    """One ``<c>`` element; an empty string is left as a blank cell."""
    style_attr = f' s="{style}"' if style else ""
    if value is None or value == "":
        return ""
    where = f"cell {ref}"
    if isinstance(value, bool):
        return f'<c r="{ref}"{style_attr} t="b"><v>{int(value)}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{style_attr}><v>{_number(value, where)}</v></c>'
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise BuilderError(f"{where} has {len(value)} characters; the limit is {MAX_TEXT}")
        if _BARE_FORMULA.match(value):
            raise BuilderError(
                f"{where}: {value[:80]!r} as text would be stored as literal text;"
                ' send {"formula": "...", "value": <computed result>}')
        return (f'<c r="{ref}"{style_attr} t="inlineStr"><is><t xml:space="preserve">'
                f"{_xml(value)}</t></is></c>")
    if isinstance(value, dict) and "formula" in value:
        formula = _text(str(value["formula"] or "").strip().lstrip("="),
                        f"{where}.formula")
        cached = value.get("value")
        if cached is None:
            raise BuilderError(
                f"{where}: formula ={formula[:80]} needs its computed result as"
                ' "value", because readers that do not recalculate see an empty'
                " cell; or send the plain result instead")
        if isinstance(cached, (dict, list)):
            raise BuilderError(f"{where}.value must be a number, text, or true/false")
        if isinstance(cached, bool):
            return (f'<c r="{ref}"{style_attr} t="b"><f>{_xml(formula)}</f>'
                    f"<v>{int(cached)}</v></c>")
        if isinstance(cached, (int, float)):
            return (f'<c r="{ref}"{style_attr}><f>{_xml(formula)}</f>'
                    f"<v>{_number(cached, where + '.value')}</v></c>")
        return (f'<c r="{ref}"{style_attr} t="str"><f>{_xml(formula)}</f>'
                f"<v>{_xml(str(cached))}</v></c>")
    raise BuilderError(
        f"{where}: a cell is a number, text, true/false, null, or an object"
        " {formula, value}")


def spreadsheet_bytes(sheets):
    """An XLSX workbook from ``sheets``.

    Args:
      sheets: List of sheets. Each is an object with ``name``; optional
        ``columns`` (header names, also fixing the column count and freezing
        the header row), ``rows`` (lists of cells), and ``number_formats``
        (column index or letter to an Excel format code such as ``0.00``).
        A cell is a number, text, boolean, null, or ``{"formula": "=...",
        "value": 42}`` where ``value`` is the required result, so readers that do not
        recalculate still see it.

    Returns:
      The workbook's bytes.

    Raises:
      BuilderError: When a sheet or cell is invalid; the message names it.
    """
    if not isinstance(sheets, list) or not sheets:
        raise BuilderError("sheets must be a non-empty list")
    if len(sheets) > MAX_SHEETS:
        raise BuilderError(f"{len(sheets)} sheets; the limit is {MAX_SHEETS}")
    formats, parts, names, cells = [], [], [], 0
    for index, sheet in enumerate(sheets):
        where = f"sheets[{index}]"
        if not isinstance(sheet, dict):
            raise BuilderError(f"{where} must be an object with a name")
        name = _text(sheet.get("name"), f"{where}.name", 31)
        if re.search(r"[\[\]:*?/\\]", name) or name != name.strip():
            raise BuilderError(
                f"{where}.name {name!r} cannot start or end with a space or"
                " contain any of [ ] : * ? / \\")
        if name.lower() in names:
            raise BuilderError(f"{where}.name {name!r} is used twice; sheet names are unique")
        names.append(name.lower())
        columns = sheet.get("columns")
        if columns is not None and (not isinstance(columns, list) or not columns):
            raise BuilderError(f"{where}.columns must be a non-empty list when given")
        width = len(columns) if columns else 0
        rows = sheet.get("rows")
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise BuilderError(f"{where}.rows must be a list of rows")
        if len(rows) > MAX_ROWS:
            raise BuilderError(f"{where} has {len(rows)} rows; the limit is {MAX_ROWS}")
        for r, row in enumerate(rows):
            if not isinstance(row, list):
                raise BuilderError(f"{where}.rows[{r}] must be a list of cell values")
            width = max(width, len(row))
        if width > MAX_COLS:
            raise BuilderError(f"{where} needs {width} columns; the limit is {MAX_COLS}")
        cells += width * (len(rows) + (1 if columns else 0))
        if cells > MAX_CELLS:
            raise BuilderError(f"the workbook would hold over {MAX_CELLS} cells")
        column_formats = {}
        given = sheet.get("number_formats") or {}
        if not isinstance(given, dict):
            raise BuilderError(
                f"{where}.number_formats must map a column to a format code")
        for key, code in given.items():
            if not width:
                raise BuilderError(f"{where}.number_formats needs columns or rows")
            code = _text(str(code), f"{where}.number_formats[{key!r}]")
            column_formats[_column_index(key, width, f"{where}.number_formats")] = code
            if code not in formats:
                formats.append(code)
        custom = [f for f in formats if f not in BUILTIN_FORMATS]

        def style_for(col):
            """Cell style index for data cells of column `col`."""
            code = column_formats.get(col)
            return 0 if code is None else 2 + formats.index(code)

        sheet_rows, widths = [], [9.0] * width
        if columns:
            names_row = [_display(c) for c in columns]
            header = "".join(
                f'<c r="{_letters(c)}1" s="1" t="inlineStr"><is><t xml:space="preserve">'
                f"{_xml(n)}</t></is></c>" if n else ""
                for c, n in enumerate(names_row))
            sheet_rows.append(f'<row r="1">{header}</row>')
            for c, n in enumerate(names_row):
                widths[c] = max(widths[c], min(255.0, 1.15 * len(n) + 2))
        first_data = 2 if columns else 1
        for r, row in enumerate(rows):
            number = first_data + r
            cells_xml = []
            for c in range(width):
                value = row[c] if c < len(row) else None
                cells_xml.append(_cell(f"{_letters(c)}{number}", value, style_for(c)))
                text = "" if value is None else _display(
                    value["value"] if isinstance(value, dict) else value)
                widths[c] = max(widths[c], min(60.0, 1.15 * len(text) + 2))
            sheet_rows.append(f'<row r="{number}">{"".join(cells_xml)}</row>')
        ref = f"A1:{_letters(width - 1)}{first_data - 1 + len(rows)}" if width else "A1"
        view = ("<sheetViews><sheetView workbookViewId=\"0\"><pane ySplit=\"1\""
                " topLeftCell=\"A2\" activePane=\"bottomLeft\" state=\"frozen\"/>"
                "</sheetView></sheetViews>") if columns else ""
        cols = "".join(
            f'<col min="{c + 1}" max="{c + 1}" width="{widths[c]:.1f}" customWidth="1"/>'
            for c in range(width))
        parts.append(XML_DECL + (
            f'<worksheet xmlns="{NS_MAIN}"><dimension ref="{ref}"/>{view}'
            '<sheetFormatPr defaultRowHeight="15"/>'
            + (f"<cols>{cols}</cols>" if cols else "") + "<sheetData>"
            + "".join(sheet_rows) + "</sheetData></worksheet>"))
    style_xfs = ['<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',
                 '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0"'
                 ' applyFont="1" applyFill="1" applyBorder="1"/>']
    num_fmts = []
    for code in formats:
        if code in BUILTIN_FORMATS:
            fmt_id = BUILTIN_FORMATS[code]
        else:
            fmt_id = 164 + custom.index(code)
            num_fmts.append(f'<numFmt numFmtId="{fmt_id}" formatCode="{_attr(code)}"/>')
        style_xfs.append(
            f'<xf numFmtId="{fmt_id}" fontId="0" fillId="0" borderId="0" xfId="0"'
            ' applyNumberFormat="1"/>')
    styles = XML_DECL + (
        f'<styleSheet xmlns="{NS_MAIN}">'
        + (f'<numFmts count="{len(num_fmts)}">{"".join(num_fmts)}</numFmts>'
           if num_fmts else "")
        + '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF1F2A44"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE8ECF4"/>'
        '<bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border><left/><right/><top/><bottom style="thin"><color rgb="FF9AA5B8"/>'
        '</bottom><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(style_xfs)}">{"".join(style_xfs)}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>")
    sheet_entries = "".join(
        f'<sheet name="{_attr(s["name"])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
        for i, s in enumerate(sheets))
    workbook = XML_DECL + (
        f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}"><sheets>{sheet_entries}'
        "</sheets></workbook>")
    rels = XML_DECL + (
        f'<Relationships xmlns="{NS_PKG_REL}">' + "".join(
            f'<Relationship Id="rId{i + 1}" Type="{NS_REL}/worksheet"'
            f' Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(parts)))
        + f'<Relationship Id="rId{len(parts) + 1}" Type="{NS_REL}/styles"'
        ' Target="styles.xml"/></Relationships>')
    root_rels = XML_DECL + (
        f'<Relationships xmlns="{NS_PKG_REL}"><Relationship Id="rId1"'
        f' Type="{NS_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    types = XML_DECL + (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml"'
                  f' ContentType="{CT_SHEET}"/>' for i in range(len(parts)))
        + "</Types>")
    return _zip([("[Content_Types].xml", types), ("_rels/.rels", root_rels),
                 ("xl/workbook.xml", workbook),
                 ("xl/_rels/workbook.xml.rels", rels), ("xl/styles.xml", styles)]
                + [(f"xl/worksheets/sheet{i + 1}.xml", part)
                   for i, part in enumerate(parts)])


def _zip(parts):
    """An in-memory ZIP holding `parts` (name -> text) in the given order."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts:
            archive.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


# ----------------------------------------------------------- DOCX and PDF

def _run(text, bold=False):
    props = "<w:rPr><w:b/></w:rPr>" if bold else ""
    # Word shows a raw newline inside <w:t> as a space.
    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{_xml(ln)}</w:t>' for ln in lines)
    return f"<w:r>{props}{body}</w:r>"


def _para(text, style=None, bold=False, extra=""):
    style_xml = f'<w:pStyle w:val="{style}"/>' if style else ""
    return f"<w:p><w:pPr>{style_xml}{extra}</w:pPr>{_run(text, bold)}</w:p>"


def _doc_table(columns, rows):
    """A Word table with a repeating, shaded header row."""
    weights = [min(60, max([len(columns[i])] + [len(r[i]) for r in rows] + [6]))
               for i in range(len(columns))]
    # Every column gets a floor and the rest is shared, so the table fits the page.
    floor = min(1200, 9360 // len(columns))
    spare, total = 9360 - floor * len(columns), sum(weights)
    widths = [floor + int(spare * w / total) for w in weights]
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)

    def row(cells, header=False):
        out = "<w:tr>" + ("<w:trPr><w:tblHeader/></w:trPr>" if header else "")
        for i, cell in enumerate(cells):
            shade = '<w:shd w:val="clear" w:color="auto" w:fill="E8ECF4"/>' if header else ""
            out += (f'<w:tc><w:tcPr><w:tcW w:w="{widths[i]}" w:type="dxa"/>{shade}'
                    f"</w:tcPr>{_para(cell, bold=header)}</w:tc>")
        return out + "</w:tr>"

    return (f'<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/>'
            '<w:tblW w:w="0" w:type="auto"/></w:tblPr>'
            f"<w:tblGrid>{grid}</w:tblGrid>{row(columns, True)}"
            + "".join(row(r) for r in rows) + "</w:tbl>")


def _body(blocks):
    out = []
    for block in blocks:
        kind = block["type"]
        if kind == "table":
            out.append(_doc_table(block["columns"], block["rows"]))
        elif kind == "page_break":
            out.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        elif kind in ("bullets", "numbered"):
            for i, item in enumerate(block["items"]):
                mark = "• " if kind == "bullets" else f"{i + 1}. "
                out.append(_para(mark + item, "ListBullet"))
        else:
            style = {"title": "Title", "heading": "Heading1", "subheading": "Heading2",
                     "paragraph": "Normal"}[kind]
            out.append(_para(block["text"], style))
    return "".join(out)


_STYLES = XML_DECL + f'''<w:styles xmlns:w="{NS_W}">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:b/><w:sz w:val="40"/><w:szCs w:val="40"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/><w:qFormat/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:style>
<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders><w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/></w:tblBorders></w:tblPr></w:style>
</w:styles>'''


def document_bytes(title, blocks):
    """A DOCX file: `title`, then `blocks` (see :data:`BLOCK_TYPES`).

    Headings are real Word heading styles, tables have a repeating shaded
    header row and grid borders, and bullets use the List Bullet style.

    Args:
      title: Document title.
      blocks: Blocks: ``heading``/``subheading``/``paragraph`` with ``text``,
        ``bullets``/``numbered`` with ``items``, ``table`` with ``columns``
        and ``rows``, and ``page_break``.

    Returns:
      The document's bytes.

    Raises:
      BuilderError: When the title or a block is invalid.
    """
    title = _text(title, "title", 500)
    items = _blocks(blocks)
    types = XML_DECL + (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>")
    root_rels = XML_DECL + (
        f'<Relationships xmlns="{NS_PKG_REL}"><Relationship Id="rId1"'
        f' Type="{NS_REL}/officeDocument" Target="word/document.xml"/></Relationships>')
    doc_rels = XML_DECL + (
        f'<Relationships xmlns="{NS_PKG_REL}"><Relationship Id="rId1"'
        f' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"'
        ' Target="styles.xml"/></Relationships>')
    document = XML_DECL + (
        f'<w:document xmlns:w="{NS_W}"><w:body>'
        + _para(title, "Title") + _body(items)
        + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440"'
          ' w:right="1440" w:bottom="1440" w:left="1440" w:header="720"'
          ' w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
    return _zip([("[Content_Types].xml", types), ("_rels/.rels", root_rels),
                 ("word/document.xml", document), ("word/styles.xml", _STYLES),
                 ("word/_rels/document.xml.rels", doc_rels)])


# Helvetica advance widths (1/1000 em) for the printable ASCII range, from
# the font's AFM; used to wrap lines and size table columns exactly.
_WIDTHS = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333,
           278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278,
           584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278,
           500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944,
           667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556,
           278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500,
           278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
LEFT, RIGHT, TOP, BOTTOM = 72.0, 540.0, 738.0, 54.0  # Letter, one-inch margins
FILL = (0.91, 0.925, 0.957)  # E8ECF4, the header shade used elsewhere
INK = "0.1 0.12 0.2"  # 1A1F33, body text


def _tw(text, size, bold=False):
    """Width of `text` in points."""
    total = sum(_WIDTHS[ord(ch) - 32] if 32 <= ord(ch) <= 126 else 556 for ch in text)
    return total / 1000.0 * size * (1.06 if bold else 1.0)


# Engineering symbols outside WinAnsi, spelled out so "-5" never reads "?5".
_SYMBOLS = {
    "\u2212": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2015": "-",
    "\u2264": "<=", "\u2265": ">=", "\u2260": "!=", "\u2248": "~", "\u2243": "~",
    "\u226a": "<<", "\u226b": ">>", "\u2192": "->", "\u2190": "<-",
    "\u2194": "<->", "\u21d2": "=>", "\u221e": "inf", "\u221a": "sqrt",
    "\u2206": "Delta", "\u2205": "dia ", "\u2300": "dia ", "\u2126": "ohm",
    "\u2103": "\u00b0C", "\u2109": "\u00b0F", "\u2032": "'", "\u2033": '"',
    "\u2713": "yes", "\u2714": "yes", "\u2717": "no", "\u2718": "no",
    "\u208b": "-", "\u208a": "+",
    **{'α': 'alpha', 'β': 'beta', 'γ': 'gamma', 'δ': 'delta', 'ε': 'epsilon', 'ζ': 'zeta', 'η': 'eta', 'θ': 'theta', 'ι': 'iota', 'κ': 'kappa', 'λ': 'lambda', 'μ': 'mu', 'ν': 'nu', 'ξ': 'xi', 'ο': 'omicron', 'π': 'pi', 'ρ': 'rho', 'σ': 'sigma', 'ς': 'sigma', 'τ': 'tau', 'υ': 'upsilon', 'φ': 'phi', 'χ': 'chi', 'ψ': 'psi', 'ω': 'omega', 'Α': 'Alpha', 'Β': 'Beta', 'Γ': 'Gamma', 'Δ': 'Delta', 'Ε': 'Epsilon', 'Ζ': 'Zeta', 'Η': 'Eta', 'Θ': 'Theta', 'Ι': 'Iota', 'Κ': 'Kappa', 'Λ': 'Lambda', 'Μ': 'Mu', 'Ν': 'Nu', 'Ξ': 'Xi', 'Ο': 'Omicron', 'Π': 'Pi', 'Ρ': 'Rho', 'Σ': 'Sigma', 'Τ': 'Tau', 'Υ': 'Upsilon', 'Φ': 'Phi', 'Χ': 'Chi', 'Ψ': 'Psi', 'Ω': 'ohm'},
}


_SUPERSCRIPT = re.compile("[\u00b2\u00b3\u00b9\u2070-\u207f]+")
_PLAIN_SUPER = str.maketrans({"\u207b": "-", "\u207a": "+"})


def _exponent(match):
    run = match.group()
    if all(ch in "\u00b2\u00b3\u00b9" for ch in run):
        return run
    return "^" + unicodedata.normalize("NFKD", run.translate(_PLAIN_SUPER))


def _latin(text):
    """`text` in characters the PDF font can show."""
    out = []
    text = _SUPERSCRIPT.sub(_exponent, str(text).replace("\r\n", "\n"))
    for ch in text:
        if ch in "\t\r":
            out.append(" " if ch == "\t" else "\n")
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
            continue
        except UnicodeEncodeError:
            pass
        if ch in _SYMBOLS:
            out.append(_SYMBOLS[ch])
            continue
        # Sub- and superscripts, thin spaces, and ligatures have plain forms.
        plain = unicodedata.normalize("NFKD", ch)
        plain = "".join(c for c in plain if not unicodedata.combining(c))
        try:
            plain.encode("cp1252")
            out.append(plain or "?")
        except UnicodeEncodeError:
            out.append("?")
    return "".join(out)


def _wrap(text, width, size, bold=False):
    """Greedy word wrap; a word longer than `width` is split by character."""
    lines = []
    space = _tw(" ", size, bold)
    for paragraph in _latin(text).split("\n"):
        line, used = "", 0.0
        for word in paragraph.split(" "):
            if not word:
                continue
            size_w = _tw(word, size, bold)
            if line and used + space + size_w <= width:
                line, used = f"{line} {word}", used + space + size_w
                continue
            if line:
                lines.append(line)
            start, used = 0, 0.0
            if size_w > width:
                for at, ch in enumerate(word):
                    step = _tw(ch, size, bold)
                    if at > start and used + step > width:
                        lines.append(word[start:at])
                        start, used = at, 0.0
                    used += step
            else:
                used = size_w
            line = word[start:]
        lines.append(line)
    return lines


def _pdf_text(text):
    """A PDF literal string in WinAnsi; unmappable characters become '?'."""
    body = _latin(text).replace("\n", " ").replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return "(" + body + ")"


class _PdfPage:
    """Content stream of one page with a cursor; text is drawn with BT/Td."""

    def __init__(self):
        self.ops, self.y = [], TOP


def report_bytes(title, blocks):
    """A PDF report: `title`, then `blocks` (see :data:`BLOCK_TYPES`).

    Letter pages, Helvetica, wrapped text, shaded table headers that repeat
    when a table crosses a page, and a ``Page n of N`` footer. Text must be
    Latin; common engineering symbols are spelled out and other characters
    outside WinAnsi are replaced by ``?``.

    Args:
      title: Report title.
      blocks: The same block model as :func:`document_bytes`.

    Returns:
      The report's bytes.

    Raises:
      BuilderError: When the title or a block is invalid.
    """
    title = _text(title, "title", 500)
    items = _blocks(blocks)
    pages, page = [], _PdfPage()
    width = RIGHT - LEFT

    def new_page():
        nonlocal page
        pages.append(page)
        page = _PdfPage()

    def ensure(height):
        if page.y - height < BOTTOM and page.ops:
            new_page()

    def text_line(text, size, bold=False, x=LEFT, leading=None):
        ensure((leading or size * 1.35))
        font = "/F2" if bold else "/F1"
        page.ops.append(f"BT {INK} rg {font} {size} Tf {x:.1f} {page.y - size:.1f}"
                        f" Td {_pdf_text(text)} Tj ET")
        page.y -= leading or size * 1.35

    def rule():
        ensure(14)
        page.ops.append(f"0.6 0.65 0.72 RG 0.6 w {LEFT:.1f} {page.y - 6:.1f} m"
                        f" {RIGHT:.1f} {page.y - 6:.1f} l S")
        page.y -= 14

    def draw_table(columns, rows):
        weights = [max([_tw(_latin(columns[i]), 9.5, True)]
                        + [_tw(_latin(r[i]), 9.5) for r in rows] + [40]) + 14
                   for i in range(len(columns))]
        if sum(weights) <= width:
            widths = weights
        else:
            # One long column must not squeeze the others below their padding.
            floor = min(54.0, width / len(columns))
            extra = [max(0.0, min(w, width) - floor) for w in weights]
            spare, total = width - floor * len(columns), sum(extra)
            widths = [floor + (spare * e / total if total else spare / len(columns))
                      for e in extra]
        line_h, pad = 13.0, 4.0
        head = [_wrap(c, widths[i] - 2 * pad, 9.5, True) for i, c in enumerate(columns)]
        head_h = max(len(w) for w in head) * line_h + 2 * pad
        repeat = head_h <= (TOP - BOTTOM) / 2

        def draw_row(cells, header=False):
            wrapped = head if header else [
                _wrap(c, widths[i] - 2 * pad, 9.5) for i, c in enumerate(cells)]
            count = max(len(w) for w in wrapped)
            room = TOP - BOTTOM - (head_h if repeat and not header else 0)
            height = count * line_h + 2 * pad
            if page.y - height < BOTTOM and page.ops and (
                    height <= room or page.y - BOTTOM < 4 * line_h):
                new_page()
                if not header and repeat:
                    draw_part(head, True)
            # A row taller than a page continues on the next one.
            while count * line_h + 2 * pad > page.y - BOTTOM:
                fit = max(1, int((page.y - BOTTOM - 2 * pad) // line_h))
                if fit >= count:
                    break
                draw_part([w[:fit] for w in wrapped], header)
                wrapped, count = [w[fit:] for w in wrapped], count - fit
                new_page()
                if not header and repeat:
                    draw_part(head, True)
            draw_part(wrapped, header)

        def draw_part(wrapped, header):
            height = max(len(w) for w in wrapped) * line_h + 2 * pad
            top = page.y
            if header:
                page.ops.append(
                    f"{FILL[0]} {FILL[1]} {FILL[2]} rg {LEFT:.1f} {top - height:.1f}"
                    f" {width:.1f} {height:.1f} re f")
            x = LEFT
            for i, lines in enumerate(wrapped):
                y = top - pad - 9.5
                for line in lines:
                    page.ops.append(
                        f"BT {INK} rg {'/F2' if header else '/F1'} 9.5 Tf"
                        f" {x + pad:.1f} {y:.1f} Td {_pdf_text(line)} Tj ET")
                    y -= line_h
                x += widths[i]
            page.ops.append(
                f"0.6 0.65 0.72 RG 0.5 w {LEFT:.1f} {top - height:.1f} m"
                f" {RIGHT:.1f} {top - height:.1f} l S")
            page.y = top - height

        draw_row(columns, True)
        for row in rows:
            draw_row(row)
        page.y -= 10

    for line in _wrap(title, width, 19, True):
        text_line(line, 19, True, leading=26)
    rule()
    for block in items:
        kind = block["type"]
        if kind == "table":
            draw_table(block["columns"], block["rows"])
        elif kind == "page_break":
            if page.ops:
                new_page()
        elif kind in ("bullets", "numbered"):
            for i, item in enumerate(block["items"]):
                mark = "•  " if kind == "bullets" else f"{i + 1}. "
                lines = _wrap(mark + item, width - 18, 10.5)
                text_line(lines[0], 10.5, x=LEFT)
                for line in lines[1:]:
                    text_line(line, 10.5, x=LEFT + 18)
        else:
            size, bold, gap = {"heading": (13.5, True, 6), "subheading": (11.5, True, 4),
                               "title": (15, True, 6), "paragraph": (10.5, False, 0)}[kind]
            page.y -= gap
            for line in _wrap(block["text"], width, size, bold):
                text_line(line, size, bold)
    if page.ops or not pages:
        pages.append(page)

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        None,  # placeholder for the page tree, filled once pages are known
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    ]
    page_ids = []
    for number, item in enumerate(pages, 1):
        footer = (f"BT /F1 8.5 Tf 0.5 0.55 0.62 rg {LEFT:.1f} 30 Td {_pdf_text(title[:70])}"
                  f" Tj ET BT /F1 8.5 Tf 0.5 0.55 0.62 rg {RIGHT - 70:.0f} 30 Td"
                  f" (Page {number} of {len(pages)}) Tj ET")
        stream = ("\n".join(item.ops) + "\n" + footer).encode("cp1252", "replace")
        content_id = len(objects) + 1
        page_id = content_id + 1
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                       + stream + b"\nendstream")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources"
            f" << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>".encode())
        page_ids.append(page_id)
    objects[1] = (f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}]"
                  f" /Count {len(page_ids)} >>").encode()
    info_id = len(objects) + 1
    objects.append(
        f"<< /Title {_pdf_text(title)} /Producer (SPARK Agent) >>".encode("cp1252", "replace"))
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n0000000000 65535 f \n"
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += (b"trailer\n<< /Size " + str(len(objects) + 1).encode()
            + b" /Root 1 0 R /Info " + str(info_id).encode() + b" 0 R >>\nstartxref\n"
            + str(xref).encode() + b"\n%%EOF\n")
    return bytes(out)

