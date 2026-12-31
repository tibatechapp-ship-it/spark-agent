"""Tests for v0.3.x refinements: PDF crop zoom, LibreOffice XLSX recalc,
and four PLE-priority verified engineering solvers (20 total)."""

import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # pylint: disable=wrong-import-position
import taskbridge  # pylint: disable=wrong-import-position

from spark import agent, engineering, engverify, prompts, verify, vision  # pylint: disable=wrong-import-position


def _make_xlsx(cell_xml):
    buf = io.BytesIO()
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{cell_xml}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


@pytest.mark.parametrize("name,inp,expected", [
    (
        "npv_euac",
        {"C0": 100000.0, "A": 12000.0, "S": 10000.0, "r": 0.06, "n": 20},
        {"pv_factor": 11.469921, "crf": 0.087185, "npv_cost": 234521.007354, "euac": 20446.610128},
    ),
    (
        "rankine_earth_pressure",
        {"gamma": 18000.0, "H": 5.0, "phi_deg": 30.0},
        {"K_a": 1.0 / 3.0, "K_p": 3.0, "P_a": 75000.0, "P_p": 675000.0,
         "y_bar": 5.0 / 3.0, "M_base_active": 125000.0},
    ),
    (
        "weir_discharge",
        {"C_w": 1.70, "L": 10.0, "H": 0.8},
        {"Q": 12.16421, "q_unit": 1.216421, "H_crit_broad": 0.8 * 2.0 / 3.0},
    ),
    (
        "fds_mesh_ratio",
        {"Q_kW": 2500.0, "dx": 0.1, "rho": 1.204, "cp": 1005.0, "T_inf": 293.15},
        {"D_star": 1.383214, "ratio": 13.832135},
    ),
])
def test_new_solvers_golden_and_verified(name, inp, expected):
    out = engineering.TOOLS[name]["fn"](**inp)
    for k, exp in expected.items():
        assert out[k] == pytest.approx(exp, rel=1e-5)
    checks, ok = engverify.verify(name, inp, out)
    assert ok, f"verification failed for {name}: {checks}"


@pytest.mark.parametrize("name,inp,bad_key", [
    ("npv_euac", {"C0": 100000.0, "A": 12000.0, "S": 10000.0, "r": 0.06, "n": 20}, "npv_cost"),
    ("rankine_earth_pressure", {"gamma": 18000.0, "H": 5.0, "phi_deg": 30.0}, "P_a"),
    ("weir_discharge", {"C_w": 1.70, "L": 10.0, "H": 0.8}, "Q"),
    ("fds_mesh_ratio", {"Q_kW": 2500.0, "dx": 0.1, "rho": 1.204, "cp": 1005.0, "T_inf": 293.15}, "D_star"),
])
def test_new_solvers_sabotage_detected(name, inp, bad_key):
    out = dict(engineering.TOOLS[name]["fn"](**inp))
    out[bad_key] *= 1.05
    _, ok = engverify.verify(name, inp, out)
    assert not ok


def test_new_solvers_invalid_inputs_raise():
    with pytest.raises(engineering.EngineeringError):
        engineering.npv_euac(100, 10, 0, 1.5, 10)
    with pytest.raises(engineering.EngineeringError):
        engineering.rankine_earth_pressure(18000, 5, 65)
    with pytest.raises(engineering.EngineeringError):
        engineering.weir_discharge(0, 10, 1)
    with pytest.raises(engineering.EngineeringError):
        engineering.fds_mesh_ratio(1000, 0, 1.2, 1005, 293)


def test_vision_normalize_crop_and_schema():
    assert vision.MAX_DPI == 300
    assert vision._normalize_crop(None) is None
    assert vision._normalize_crop("[0.1, 0.2, 0.8, 0.9]") == (0.1, 0.2, 0.8, 0.9)
    for bad in ([0, 0, 1.2, 1], [0.5, 0.5, 0.51, 0.9], [0.8, 0.2, 0.1, 0.9], "not-json", [0.1, 0.2]):
        with pytest.raises(ValueError):
            vision._normalize_crop(bad)
    tool_names = {t["function"]["name"]: t for t in agent.TOOLS}
    assert "crop" in tool_names["inspect_visual"]["function"]["parameters"]["properties"]
    assert "crop" in prompts.WORKER


@pytest.mark.asyncio
async def test_vision_inspect_pdf_crop_happy_path():
    # Minimal valid 1x1 PNG header bytes
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    vision.clear_cache()

    class _FakeVisSession:
        task_id = "crop-test"

        def __init__(self):
            self.execs = []

        async def exec(self, cmd):
            self.execs.append(cmd)
            if "rm -rf" in cmd:
                return {"output": "", "exit_code": 0}
            return {
                "output": json.dumps({
                    "ok": True,
                    "tmp_dir": "/tmp/spark_vis_x",
                    "render_path": "/tmp/spark_vis_x/crop.png",
                    "size": len(png),
                    "page_count": 3,
                    "crop_applied": True,
                    "text_hint": "TITLE BLOCK",
                }),
                "exit_code": 0,
            }

        async def read_file(self, _path):
            return png

    sess = _FakeVisSession()
    res = await vision.inspect_visual(sess, "/app/drawing.pdf", page=2, dpi=260, crop=[0.6, 0.7, 1.0, 1.0])
    assert res["ok"] is True
    assert res["crop"] == [0.6, 0.7, 1.0, 1.0]
    assert "crop=[0.6, 0.7, 1.0, 1.0]" in res["summary"]
    assert any("crop" in c and "0.6" in c for c in sess.execs)


@pytest.mark.asyncio
async def test_recalc_xlsx_errors_behaviour():
    bad_xlsx = _make_xlsx('<row r="1"><c r="A1" t="e"><v>#DIV/0!</v></c></row>')

    class _NoLoSession:
        async def exec(self, _cmd):
            return {"output": json.dumps({"available": False}), "exit_code": 0}

    assert await verify.recalc_xlsx_errors(_NoLoSession(), "/app/a.xlsx") == []

    class _LoErrSession:
        async def exec(self, cmd):
            if "rm -rf" in cmd:
                return {"output": "", "exit_code": 0}
            return {
                "output": json.dumps({
                    "available": True,
                    "ok": True,
                    "tmp_dir": "/tmp/spark_recalc_1",
                    "recalc_path": "/tmp/spark_recalc_1/a.xlsx",
                }),
                "exit_code": 0,
            }

        async def read_file(self, _path):
            return bad_xlsx

    errs = await verify.recalc_xlsx_errors(_LoErrSession(), "/app/a.xlsx")
    assert len(errs) == 1 and "#DIV/0!" in errs[0]

    class _CancelSession:
        async def exec(self, _cmd):
            raise taskbridge.Cancelled("stop")

    with pytest.raises(taskbridge.Cancelled):
        await verify.recalc_xlsx_errors(_CancelSession(), "/app/a.xlsx")
