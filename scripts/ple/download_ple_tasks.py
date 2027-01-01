#!/usr/bin/env python3
"""Download the exact public PLE task revision pinned by the SPARK manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


def tree_sha256(folder: Path) -> str:
    """Folder digest as PLE's eval/run.py computes it for `dev_set.yaml`."""
    files = sorted(
        (p.relative_to(folder).as_posix(), p)
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink()
    )
    listing = hashlib.sha256()
    for rel, path in files:
        if "__pycache__" in rel.split("/"):
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        listing.update(f"{digest.hexdigest()}  {rel}\n".encode())
    return listing.hexdigest()


def download(manifest_path: Path, env_file: Path, destination: Path) -> Path:
    """Downloads the manifest-pinned task folders and validates their presence."""
    try:
        from dotenv import dotenv_values
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "PLE task download dependencies are missing; run from the pinned "
            "PLE project with `uv run`"
        ) from exc

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    repo = manifest["tasks_repo"]
    revision = manifest["tasks_revision"]
    task_ids = [task["id"] for task in manifest["tasks"]]
    if len(task_ids) != manifest["total_tasks"] or len(set(task_ids)) != len(task_ids):
        raise ValueError("manifest task IDs are missing or duplicated")
    if not all(re.fullmatch(r"[a-z0-9-]+", task_id) for task_id in task_ids):
        raise ValueError("manifest contains an invalid task ID")
    if len(revision) != 40 or any(ch not in "0123456789abcdef" for ch in revision):
        raise ValueError("manifest tasks_revision must be an immutable 40-character SHA")

    values = dotenv_values(env_file)
    token = values.get("HF_TOKEN") or values.get("HUGGING_FACE_HUB_TOKEN")
    if not token:
        raise RuntimeError(
            f"HF_TOKEN or HUGGING_FACE_HUB_TOKEN is required in {env_file}"
        )

    destination.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=repo,
        repo_type="dataset",
        revision=revision,
        local_dir=str(destination),
        token=token,
        allow_patterns=[f"tasks/{task_id}/**" for task_id in task_ids],
    )

    tasks_dir = destination / "tasks"
    missing = [
        task_id for task_id in task_ids
        if not (tasks_dir / task_id / "task.toml").is_file()
    ]
    if missing:
        raise RuntimeError(
            "pinned dataset download is incomplete; missing task.toml for: "
            + ", ".join(missing)
        )
    linked = [
        task_id
        for task_id in task_ids
        if (tasks_dir / task_id).is_symlink()
        or any(path.is_symlink() for path in (tasks_dir / task_id).rglob("*"))
    ]
    if linked:
        raise RuntimeError(
            "pinned dataset contains symbolic links in: " + ", ".join(linked)
        )

    # The manifest records the expected regular-file count, byte total, and
    # folder digest for each task. Check them after download so a truncated,
    # expanded, or altered snapshot cannot silently proceed to evaluation.
    by_id = {task["id"]: task for task in manifest["tasks"]}
    mismatches = []
    for task_id in task_ids:
        task_root = tasks_dir / task_id
        regular_files = [path for path in task_root.rglob("*") if path.is_file()]
        actual_files = len(regular_files)
        actual_bytes = sum(path.stat().st_size for path in regular_files)
        expected_files = by_id[task_id].get("files")
        expected_bytes = by_id[task_id].get("bytes")
        if expected_files is not None and actual_files != expected_files:
            mismatches.append(
                f"{task_id}: files expected {expected_files}, got {actual_files}"
            )
        if expected_bytes is not None and actual_bytes != expected_bytes:
            mismatches.append(
                f"{task_id}: bytes expected {expected_bytes}, got {actual_bytes}"
            )
        expected_sha = by_id[task_id].get("sha256")
        if expected_sha is not None:
            actual_sha = tree_sha256(task_root)
            if actual_sha != expected_sha:
                mismatches.append(
                    f"{task_id}: sha256 expected {expected_sha}, got {actual_sha}"
                )
    if mismatches:
        raise RuntimeError(
            "pinned dataset content does not match manifest metadata: "
            + "; ".join(mismatches)
        )

    print(
        f"Verified {len(task_ids)} PLE tasks from {repo}@{revision} in {tasks_dir}",
        flush=True,
    )
    return tasks_dir


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    download(args.manifest, args.env_file, args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
