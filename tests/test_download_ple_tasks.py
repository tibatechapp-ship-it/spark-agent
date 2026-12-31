"""Tests for deterministic, manifest-pinned PLE task downloads."""

import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from scripts.ple.download_ple_tasks import download


def _files(tmp_path, token="hf-test"):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({
            "tasks_repo": "google/physical-engineerings-last-exam",
            "tasks_revision": "a" * 40,
            "total_tasks": 2,
            "tasks": [\n                {"id": "task-one", "files": 1, "bytes": 12},\n                {"id": "task-two", "files": 1, "bytes": 12},\n            ],
        }),
        encoding="utf-8",
    )
    env_file = tmp_path / "local.env"
    env_file.write_text("HF_TOKEN=placeholder\n", encoding="utf-8")
    return manifest, env_file


def _mock_hub(monkeypatch, token, create_tasks=True):
    calls = {}
    dotenv = ModuleType("dotenv")
    dotenv.dotenv_values = lambda _path: {"HF_TOKEN": token}
    hub = ModuleType("huggingface_hub")

    def snapshot_download(**kwargs):
        calls.update(kwargs)
        if create_tasks:
            root = Path(kwargs["local_dir"]) / "tasks"
            for task_id in ("task-one", "task-two"):
                folder = root / task_id
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "task.toml").write_text("version = 1\n", encoding="utf-8")

    hub.snapshot_download = snapshot_download
    monkeypatch.setitem(sys.modules, "dotenv", dotenv)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    return calls


def test_download_uses_manifest_revision_and_validates_all_task_folders(
    tmp_path, monkeypatch
):
    manifest, env_file = _files(tmp_path)
    calls = _mock_hub(monkeypatch, "hf-test")
    destination = tmp_path / "dataset"

    tasks_dir = download(manifest, env_file, destination)

    assert tasks_dir == destination / "tasks"
    assert calls["repo_id"] == "google/physical-engineerings-last-exam"
    assert calls["repo_type"] == "dataset"
    assert calls["revision"] == "a" * 40
    assert calls["token"] == "hf-test"
    assert calls["allow_patterns"] == [
        "tasks/task-one/**",
        "tasks/task-two/**",
    ]


def test_download_rejects_missing_hugging_face_token(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    _mock_hub(monkeypatch, None)

    with pytest.raises(RuntimeError, match="HF_TOKEN"):
        download(manifest, env_file, tmp_path / "dataset")


def test_download_rejects_incomplete_dataset_revision(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    _mock_hub(monkeypatch, "hf-test", create_tasks=False)

    with pytest.raises(RuntimeError, match="incomplete"):
        download(manifest, env_file, tmp_path / "dataset")


def test_download_rejects_path_like_task_ids(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["tasks"][0]["id"] = "../outside"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    _mock_hub(monkeypatch, "hf-test")

    with pytest.raises(ValueError, match="invalid task ID"):
        download(manifest, env_file, tmp_path / "dataset")


def test_download_rejects_task_file_count_mismatch(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["tasks"][0]["files"] = 2
    manifest.write_text(json.dumps(data), encoding="utf-8")
    _mock_hub(monkeypatch, "hf-test")

    with pytest.raises(RuntimeError, match="files expected 2, got 1"):
        download(manifest, env_file, tmp_path / "dataset")


def test_download_rejects_task_byte_total_mismatch(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["tasks"][0]["bytes"] = 13
    manifest.write_text(json.dumps(data), encoding="utf-8")
    _mock_hub(monkeypatch, "hf-test")

    with pytest.raises(RuntimeError, match="bytes expected 13, got 12"):
        download(manifest, env_file, tmp_path / "dataset")
