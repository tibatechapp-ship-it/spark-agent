"""Digest of the files that define SPARK's runtime behavior.

The evaluation manifest records this digest for the pinned candidate. CI
compares it with the working tree and the runner compares it with the
checked-out candidate, so a harness change cannot silently leave the
evaluation pinned to older code. Docs, tests, and runner scripts are
excluded because the commit that records the pin changes them.
"""

import hashlib
import sys
from pathlib import Path

RUNTIME_FILES = (
    "LICENSE",
    "harness.py",
    "requirements.txt",
    "serve.py",
    "submission.yaml",
    "taskbridge.py",
)
RUNTIME_DIRS = ("configs", "spark")


def runtime_files(root):
    root = Path(root)
    paths = [root / name for name in RUNTIME_FILES if (root / name).is_file()]
    for name in RUNTIME_DIRS:
        for path in (root / name).rglob("*"):
            if (path.is_file() and "__pycache__" not in path.parts
                    and path.suffix != ".pyc"):
                paths.append(path)
    return sorted(paths, key=lambda p: p.relative_to(root).as_posix())


def harness_digest(root):
    root = Path(root)
    digest = hashlib.sha256()
    for path in runtime_files(root):
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        digest.update(f"{path.relative_to(root).as_posix()}\0{content}\n".encode())
    return digest.hexdigest()


if __name__ == "__main__":
    print(harness_digest(sys.argv[1] if len(sys.argv) > 1 else "."))
