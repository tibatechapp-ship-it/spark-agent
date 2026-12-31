"""Tests for top-tier PLE upgrades: vision, XLSX/IFC forensics, MEP/structural solvers."""

import asyncio
import base64
import io
import json
import os
import struct
import unittest
import zipfile
import zlib

from spark import agent, engineering, engverify, llm, verify, vision


def _tiny_png_bytes(width=2, height=2):
    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )
    raw = b"".join(b"\x00" + b"\x1e\x40\xaf\xff" * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _make_xlsx_bytes(cell_xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<?xml version="1.0"?><worksheet><sheetData><row r="1">{cell_xml}</row></sheetData></worksheet>',
        )
    return buf.getvalue()




def _one_page_pdf():
    """A minimal valid one-page PDF with the text 'SPARK TEST'."""
    out = bytearray(b"%PDF-1.4\n")
    offsets = []

    def add(body):
        offsets.append(len(out))
        out.extend(f"{len(offsets)} 0 obj\n".encode() + body + b"\nendobj\n")

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100]"
        b" /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    stream = b"BT /F1 12 Tf 10 50 Td (SPARK TEST) Tj ET"
    add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets) + 1}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>"
               f"\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return bytes(out)


class _FakeSession:
    """Minimal session: read_file over an in-memory dict, exec scripted."""

    def __init__(self, output="", files=None):
        self._output = output
        self.files = files or {}
        self.commands = []

    async def exec(self, cmd):
        self.commands.append(cmd)
        return {"output": self._output, "exit_code": 0}

    async def read_file(self, path):
        import taskbridge as _tb
        data = self.files.get(path)
        if data is None:
            raise _tb.TaskError(f"file not found: {path}")
        if len(data) > 10_000_000:
            raise _tb.TaskError(f"{path} is over the 10 MB read cap")
        return data


class TestVisionAndLLM(unittest.TestCase):
    def setUp(self):
        vision.clear_cache()

    def test_png_magic_and_dimensions(self):
        png = _tiny_png_bytes(4, 3)
        self.assertTrue(vision._check_magic(png, "image/png"))
        self.assertFalse(vision._check_magic(b"not-a-png", "image/png"))
        self.assertEqual(vision._image_dimensions(png, "image/png"), (4, 3))

    def test_safe_qpath_guards_dash(self):
        self.assertTrue(vision._safe_qpath("-drawing.pdf").startswith("./-"))

    def test_inspect_visual_returns_image_block(self):
        png = _tiny_png_bytes(8, 6)
        sess = _FakeSession(files={"plans/sheet1.png": png})
        res = asyncio.run(vision.inspect_visual(sess, "plans/sheet1.png"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["width"], 8)
        self.assertEqual(res["height"], 6)
        self.assertEqual(res["image_block"]["type"], "image_url")
        self.assertTrue(res["image_block"]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_inspect_visual_transports_large_image_via_read_file(self):
        # A real drawing far exceeds the evaluator's ~100 KB exec-output clip:
        # bytes must travel over read_file (10 MB) or they arrive destroyed.
        import struct
        from conftest import FakeSession as ClippingSession
        import tempfile, os as _os
        header = (_tiny_png_bytes(640, 480))[:33]
        big = header + b"\x00" * (150 * 1024)
        with tempfile.TemporaryDirectory() as td:
            path = _os.path.join(td, "plans", "sheet-A1.png")
            _os.makedirs(_os.path.dirname(path))
            with open(path, "wb") as fh:
                fh.write(big)
            sess = ClippingSession(workdir=td)
            res = asyncio.run(vision.inspect_visual(sess, "plans/sheet-A1.png"))
            self.assertTrue(res["ok"], res["summary"])
            self.assertEqual(res["size"], len(big))
            url = res["image_block"]["image_url"]["url"]
            self.assertGreater(len(url), 100_000)  # survived the exec clip intact

    def test_inspect_visual_pdf_failure_is_never_a_corrupt_image(self):
        from conftest import FakeSession as ClippingSession
        import tempfile, os as _os
        with tempfile.TemporaryDirectory() as td:
            path = _os.path.join(td, "drawing.pdf")
            with open(path, "wb") as fh:
                fh.write(b"%PDF-1.4\nfake but present\n")
            sess = ClippingSession(workdir=td)
            res = asyncio.run(vision.inspect_visual(sess, "drawing.pdf", page=1))
            # Corrupt PDF, or a container without a renderer: either way a clear
            # failure string — the transport never returns a clipped image.
            self.assertFalse(res["ok"])
            self.assertIn("failed for drawing.pdf", res["summary"])

    def test_inspect_visual_pdf_happy_path_when_renderer(self):
        import importlib.util, shutil, tempfile, os as _os
        if not (shutil.which("pdftoppm") or shutil.which("gs")
                or importlib.util.find_spec("pypdfium2")):
            self.skipTest("no PDF renderer on this machine")
        from conftest import FakeSession as ClippingSession
        pdf = _one_page_pdf()
        with tempfile.TemporaryDirectory() as td:
            path = _os.path.join(td, "drawing.pdf")
            with open(path, "wb") as fh:
                fh.write(pdf)
            sess = ClippingSession(workdir=td)
            res = asyncio.run(vision.inspect_visual(sess, "drawing.pdf", page=1))
            self.assertTrue(res["ok"], res["summary"])
            self.assertEqual(res["mime"], "image/png")
            self.assertEqual(res["page"], 1)
            self.assertTrue(
                res["image_block"]["image_url"]["url"].startswith(
                    "data:image/png;base64,"))
            raw = base64.b64decode(
                res["image_block"]["image_url"]["url"].split(",", 1)[1])
            self.assertTrue(vision._check_magic(raw, "image/png"))
            if shutil.which("pdftotext"):
                self.assertIn("SPARK", (res.get("text_hint") or "").upper())

    def test_inspect_visual_rejects_bad_extension(self):
        sess = _FakeSession()
        res = asyncio.run(vision.inspect_visual(sess, "notes/file.exe"))
        self.assertFalse(res["ok"])

    def test_llm_strip_images_fallback(self):
        msgs = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "check drawing"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        }]
        cleaned, changed = llm._strip_images(msgs)
        self.assertTrue(changed)
        self.assertEqual(cleaned[0]["content"][1]["type"], "text")

        old_key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-key"
        try:
            client = llm.ModelClient(model="gpt-oss-120b")
            applied = client._maybe_remedy_400("This model does not support image_url input")
            self.assertTrue(applied)
            self.assertTrue(client._drop_images)
        finally:
            if old_key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old_key


class TestDeliverableForensics(unittest.TestCase):
    def test_xlsx_error_scanner_catches_ref_and_div0(self):
        bad = _make_xlsx_bytes('<c r="B4" t="e"><v>#REF!</v></c><c r="C9"><v>#DIV/0!</v></c>')
        probs = verify.scan_xlsx_errors(bad, "boq.xlsx")
        self.assertEqual(len(probs), 1)
        self.assertIn("B4=#REF!", probs[0])
        self.assertIn("C9=#DIV/0!", probs[0])

    def test_xlsx_error_scanner_clean_sheet(self):
        clean = _make_xlsx_bytes('<c r="A1"><v>42.5</v></c>')
        self.assertEqual(verify.scan_xlsx_errors(clean, "ok.xlsx"), [])

    def test_placeholder_scanner(self):
        probs = verify.scan_placeholders("Final capacity: TBD kW. [INSERT TABLE]", "memo.md")
        self.assertEqual(len(probs), 1)
        self.assertIn("TBD", probs[0])
        self.assertEqual(verify.scan_placeholders("All calculations verified.", "memo.md"), [])

    def test_ifc_sanity_rejects_empty_stub(self):
        stub = "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;"
        probs = verify.check_ifc_sanity(stub, "model.ifc")
        self.assertTrue(any("ifc_empty" in p for p in probs))

        valid = (
            "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
            "#10=IFCPIPESEGMENT('abc',#1,$,$,$,$,$,$);\n"
            "ENDSEC;\nEND-ISO-10303-21;"
        )
        self.assertEqual(verify.check_ifc_sanity(valid, "model.ifc"), [])


class TestNewSolversAndClash(unittest.TestCase):
    def test_lmtd_heat_exchanger_verified(self):
        si = {
            "m_dot": 2.0, "cp": 4180.0,
            "T_h_in": 80.0, "T_h_out": 50.0,
            "T_c_in": 20.0, "T_c_out": 45.0,
            "U": 1200.0, "counterflow": 1.0,
        }
        out = engineering.lmtd_heat_exchanger(**si)
        checks, ok = engverify.verify("lmtd_heat_exchanger", si, out)
        self.assertTrue(ok, checks)

    def test_duct_friction_loss_verified(self):
        si = {
            "a": 0.6, "b": 0.4, "L": 30.0, "Q": 1.2,
            "rho": 1.2, "mu": 1.8e-5, "eps": 0.00015,
        }
        out = engineering.duct_friction_loss(**si)
        checks, ok = engverify.verify("duct_friction_loss", si, out)
        self.assertTrue(ok, checks)
        self.assertEqual(out["regime"], "turbulent")

    def test_steel_tension_lrfd_verified(self):
        si = {
            "Ag": 0.005, "An": 0.004,
            "Fy": 345e6, "Fu": 450e6,
            "U": 0.85, "Tu": 1100e3,
        }
        out = engineering.steel_tension_lrfd(**si)
        checks, ok = engverify.verify("steel_tension_lrfd", si, out)
        self.assertTrue(ok, checks)
        self.assertEqual(out["governing"], "rupture")
        self.assertTrue(out["passes"])

    def test_aabb_clash_check_detects_clash_and_clearance(self):
        boxes = [
            {"name": "pipe_A", "x0": 0, "y0": 0, "z0": 3.0, "x1": 5, "y1": 0.2, "z1": 3.2},
            {"name": "duct_B", "x0": 2, "y0": 0.1, "z0": 2.9, "x1": 3, "y1": 0.8, "z1": 3.5},
            {"name": "tray_C", "x0": 0, "y0": 0.25, "z0": 3.0, "x1": 5, "y1": 0.5, "z1": 3.1},
        ]
        res = engineering.aabb_clash_check(boxes, min_clearance=0.10)
        self.assertFalse(res["ok"])
        kinds = {(c["a"], c["b"]): c["kind"] for c in res["clashes"]}
        self.assertEqual(kinds[("pipe_A", "duct_B")], "hard_clash")
        self.assertEqual(kinds[("pipe_A", "tray_C")], "clearance_violation")




class TestAuditFixesRegression(unittest.TestCase):
    def test_context_estimates_and_strips_image_blocks(self):
        from spark import context
        ctx = context.Context("sys", "inspect plans")
        img_url = "data:image/png;base64," + ("A" * 100000)
        ctx.add({"role": "user", "content": [
            {"type": "text", "text": "drawing 1"},
            {"type": "image_url", "image_url": {"url": img_url}},
        ]})
        ctx.add({"role": "assistant", "content": "noted"})
        ctx.add({"role": "user", "content": "continue"})
        toks = ctx.estimate_prompt_tokens()
        self.assertGreaterEqual(toks, 1500)
        self.assertLess(toks, 4000)
        stripped = ctx.shorten(keep_recent=1)
        self.assertTrue(stripped)
        self.assertEqual(ctx.messages[2]["content"][1]["type"], "text")

    def test_llm_single_retry_controller(self):
        import inspect
        init_src = inspect.getsource(llm.ModelClient.__init__)
        self.assertIn("max_retries=0", init_src)
        # 1800 s per read: a max-effort turn can think silently for a
        # quarter hour before its first byte; 900 s cut exactly that
        # boundary and forced from-scratch retries on the task budget.
        self.assertIn("timeout=1800", init_src)

    def test_docx_placeholder_scanner(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Peak load TBD kW</w:t></w:r></w:p></w:body></w:document>',
            )
        probs = verify.scan_docx_placeholders(buf.getvalue(), "memo.docx")
        self.assertEqual(len(probs), 1)
        self.assertIn("TBD", probs[0])

    def test_units_hvac_btu_and_cfm(self):
        from spark import units
        self.assertAlmostEqual(units.to_si(1.0, "BTU")[0], 1055.05585262, places=4)
        self.assertAlmostEqual(units.to_si(60.0, "cfm")[0], 0.3048 ** 3, places=6)

    def test_vision_session_scoped_cache_key_and_verifier_state(self):
        import inspect
        src_solve = inspect.getsource(agent.solve)
        src_pipe = inspect.getsource(agent._run_pipeline)
        self.assertIn("verifier_state", src_pipe)
        self.assertIn("vision.clear_cache()", src_solve)


if __name__ == "__main__":
    unittest.main()
