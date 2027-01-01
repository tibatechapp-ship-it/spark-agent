"""Deliverable detection on instruction layouts seen in real tasks."""

import io
import zipfile

from conftest import FakeSession

from spark import verify


def test_output_section_wins_over_inputs():
    text = ("# Title\n\n## Inputs\n\n- `site.json`: geometry\n- `docs/example.ifc`: sample\n\n"
            "## Verification\n\n`python3 client.py out/model.ifc` fails; see `Task.md`.\n\n"
            "## Expected output\n\nSubmit `out/model.ifc`.\n")
    assert verify.instruction_paths(text, "/w") == ["/w/out/model.ifc"]
    assert verify.extract_paths("run `python3 client.py out/model.ifc`") == ["client.py", "out/model.ifc"]


def test_optional_files_are_not_required():
    text = ("Write out/main.py. You may write out/extra.json.\n\n"
            "6. Log (optional side file)\nWrite out/log.json next to it.\n")
    assert verify.instruction_paths(text) == ["out/main.py"]


async def test_zip_members_and_nested_root(tmp_path):
    root = tmp_path / "proj"
    (root / "output").mkdir(parents=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("counts.csv", "a,b\n1,2\n")
    (root / "output" / "submission.zip").write_bytes(buf.getvalue())
    text = (f"You are working in `{root}`. Write to `{root}/output/submission.zip`.\n\n"
            "Hand back `output/submission.zip` containing `counts.csv` and `basis.md`.")
    sess = FakeSession(workdir=tmp_path)
    assert verify.instruction_paths(text, str(tmp_path))[0] == f"{root}/output/submission.zip"
    problems = await verify.verify_deliverables(
        sess, "Produce output/submission.zip with counts.csv", "", instruction=text)
    assert len(problems) == 1 and problems[0].endswith("basis.md"), problems
