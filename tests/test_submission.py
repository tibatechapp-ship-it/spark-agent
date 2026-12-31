"""Submission gate tests: schema, dependencies, pins, and repo hygiene.

These checks mirror the kit's `submission.yaml` / `files` stages (kit/spec.py
and kit/README.md) plus the repository rules the portal enforces, so a
regression fails here before it fails at submit time:

- `submission.yaml` meets every field rule (name, model, placeholders, env),
- every import in the harness resolves to the standard library, the local
  package, or a dependency pinned in `requirements.txt` (nothing external
  can be installed at serve time),
- `requirements.txt` is exactly pinned (the evaluation build starts from
  scratch; unpinned builds are not reproducible),
- no `.env` is tracked (the entry declares a google-cloud model and carries
  no keys),
- tracked file sizes stay sane, and `artifacts/` -- absent until the owner
  runs the dev set -- is never gitignored,
- `LICENSE` exists and the vendored `taskbridge.py` keeps its Apache 2.0
  header.
"""

import ast
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
SPEC = REPO / "submission.yaml"

# kit/spec.py: NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,38}") with fullmatch
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,38}")
ENV_KEY_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
# (?<!\$) so the shell's own ${src} / ${port} expansions are left alone
PLACEHOLDER_RE = re.compile(r"(?<!\$)\{([a-z_]+)\}")
# kit/spec.py PLACEHOLDERS: which {placeholders} each field may use
PLACEHOLDERS = {"install": {"src"}, "serve": {"src", "port"},
                "env": {"src", "port"}}
ALLOWED_KEYS = {"name", "model_api", "model_base_url", "install", "serve", "env"}
MAX_SPEC_BYTES = 16 * 1024
# kit/models.py: variables the evaluator injects; env may not set any of them
RESERVED_ENV = frozenset({
    "PORT", "HOME", "USER",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "NODE_USE_ENV_PROXY",
    "MODEL_API", "MODEL_NAME", "MODEL_BASE_URL", "MODEL_API_KEY",
    "OPENAI_BASE_URL", "OPENAI_API_KEY",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY",
    "GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY",
})
# kit/models.py GOOGLE_CLOUD: the models the competition accepts
GOOGLE_CLOUD_MODELS = {
    "gemini-4-argon", "gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen",
    "gemini-helium", "gemini-3.8-flash", "gemini-3.1-pro-preview",
    "claude-opus-5-5", "gpt-oss-120b", "glm-5.2", "gemma-4-26b",
    "llama-4-maverick",
}
# docs/models.md: limits on individual artifact files, and a repo sanity bound
MAX_FILE_BYTES = 95 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024


def load_spec():
    return yaml.safe_load(SPEC.read_text(encoding="utf-8"))


def tracked_files():
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"],
        check=True, capture_output=True, text=True,
    ).stdout
    return [name for name in out.split("\0") if name]


def module_roots(path):
    """Yields (root_module, node) for every import in `path`, via ast only."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # `from . import x`: intra-package, always fine
                continue
            if node.module:
                yield node.module.split(".")[0], node


def local_modules():
    """Top-level importable names defined inside the repository."""
    names = set()
    for entry in REPO.iterdir():
        if entry.is_file() and entry.suffix == ".py":
            names.add(entry.stem)
        elif (entry / "__init__.py").is_file():
            names.add(entry.name)
    return names


def requirement_dists():
    """Distribution names from requirements.txt, PEP 503-normalized."""
    names = set()
    for line in requirements_lines():
        names.add(re.split(r"[=<>!\[]", line, maxsplit=1)[0]
                  .strip().lower().replace("-", "_"))
    return names


def requirements_lines():
    return [
        line.strip()
        for line in (REPO / "requirements.txt").read_text(
            encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


# ---------------------------------------------------------------- schema


def test_spec_parses_and_size():
    assert SPEC.is_file(), "submission.yaml must exist at the repository root"
    assert SPEC.stat().st_size <= MAX_SPEC_BYTES, (
        "submission.yaml is over the 16 KiB limit"
    )
    spec = load_spec()
    assert isinstance(spec, dict), "submission.yaml must be a YAML mapping"


def test_spec_keys_and_name():
    spec = load_spec()
    unknown = sorted(set(spec) - ALLOWED_KEYS)
    assert not unknown, f"unknown submission.yaml keys: {unknown}"
    assert isinstance(spec.get("name"), str)
    assert NAME_RE.fullmatch(spec["name"]), (
        "name must be 2-39 characters of a-z, 0-9 and '-', starting with a"
        " letter or digit"
    )


def test_spec_model_is_google_cloud():
    spec = load_spec()
    model_api = spec.get("model_api")
    assert isinstance(model_api, str)
    provider, _, model_id = model_api.partition("/")
    assert provider == "google-cloud", (
        "the competition accepts only google-cloud/<id> models"
    )
    assert model_id in GOOGLE_CLOUD_MODELS, (
        f"model_api {model_api} is not one of the Google-sponsored models"
    )
    assert "model_base_url" not in spec, (
        "model_base_url is only for openai-compatible/ entries"
    )


def test_spec_install_and_serve_placeholders():
    spec = load_spec()
    for key in ("install", "serve"):
        value = spec.get(key)
        if value is None:
            continue
        assert isinstance(value, str), f"{key} must be a shell command string"
        assert "\x00" not in value
        used = PLACEHOLDER_RE.findall(value)
        # kit semantics: {src}/{port} are only valid where kit expands them
        bad = sorted(m for m in used
                     if m in {"src", "port"} and m not in PLACEHOLDERS[key])
        assert not bad, f"{key}: placeholders {bad} are not available here"
        # our own, stricter rule: the commands use no other brace placeholders
        assert set(used) <= {"src", "port"}, (
            f"{key}: unexpected placeholders {sorted(set(used) - {'src', 'port'})}"
        )


def test_spec_serve_is_a_command_referencing_serve_py():
    spec = load_spec()
    serve = spec.get("serve")
    assert isinstance(serve, str) and serve.strip(), "serve is required"
    words = shlex.split(serve)  # raises when the quotes are unbalanced
    assert words, "serve must start the server"
    paths = [w for w in words if "{src}" in w]
    assert paths, "serve must reference {src}"
    for word in paths:
        target = REPO / word.replace("{src}", "").lstrip("/")
        assert target.exists(), f"serve references a missing file: {word}"


def test_spec_env_rules():
    spec = load_spec()
    env = spec.get("env") or {}
    assert isinstance(env, dict), 'env must be NAME: "value" pairs'
    for key, value in env.items():
        assert isinstance(key, str) and ENV_KEY_RE.fullmatch(key), (
            f"env.{key} is not an environment variable name"
        )
        assert key not in RESERVED_ENV, (
            f"env.{key} is set by the evaluator and cannot be overridden"
        )
        assert isinstance(value, str), (
            f'env.{key}: quote the value ({key}: "...")'
        )
        assert not set("\n\r\x00") & set(value) and "${" not in value


def test_spec_install_uses_pinned_requirements():
    spec = load_spec()
    install = spec.get("install") or ""
    assert "-r {src}/requirements.txt" in install, (
        "install must install requirements.txt (the build has no other source"
        " of dependencies)"
    )
    assert (REPO / "requirements.txt").is_file()


def test_smoke_env_mirrors_spec_env():
    """scripts/serve_smoke.py must exercise the env the serve container gets."""
    tree = ast.parse(
        (REPO / "scripts" / "serve_smoke.py").read_text(encoding="utf-8"))
    smoke_env = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "SPARK_ENV"
                        for t in node.targets)):
            smoke_env = ast.literal_eval(node.value)
    assert smoke_env is not None, "SPARK_ENV disappeared from serve_smoke.py"
    assert smoke_env == (load_spec().get("env") or {}), (
        "the smoke test env drifted from submission.yaml env"
    )


# ---------------------------------------------------- dependency closure


def test_harness_imports_resolve():
    """Every import is stdlib, local, or pinned in requirements.txt.

  Parsed with ast (never executed), so a missing dependency fails here
  instead of at serve time, where nothing can be installed.
  """
    allowed = (
        set(sys.stdlib_module_names) | local_modules() | requirement_dists()
    )
    harness = [REPO / "serve.py", REPO / "taskbridge.py"]
    harness += sorted((REPO / "spark").glob("*.py"))
    harness += sorted((REPO / "scripts").glob("*.py"))
    assert harness, "no harness files found"
    missing = []
    for path in harness:
        for root, node in module_roots(path):
            if root not in allowed:
                missing.append(f"{path.relative_to(REPO)}:{node.lineno}: {root}")
    assert not missing, (
        "imports outside requirements.txt + stdlib + this repository:\n  "
        + "\n  ".join(missing)
    )


def test_requirements_all_exact_pins():
    pattern = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][^\s]*$")
    bad = [line for line in requirements_lines() if not pattern.fullmatch(line)]
    assert not bad, (
        f"requirements.txt lines must be ==-pinned: {bad}"
    )


# ------------------------------------------------------- repo hygiene


def test_no_env_file_tracked():
    tracked = tracked_files()
    assert ".env" not in tracked, (
        "a tracked .env leaks keys; the google-cloud model needs none"
    )
    assert "LICENSE" in tracked, "LICENSE must be committed"


def test_tracked_sizes_sane():
    sizes = {}
    for name in tracked_files():
        path = REPO / name
        if path.is_file():  # skip stale entries (e.g. deleted but listed)
            sizes[name] = path.stat().st_size
    assert sizes, "nothing tracked?"
    total = sum(sizes.values())
    biggest = max(sizes, key=sizes.get)
    assert sizes[biggest] <= MAX_FILE_BYTES, (
        f"{biggest} is {sizes[biggest]} bytes (over 95 MiB)"
    )
    assert total < MAX_TOTAL_BYTES, f"tracked tree is {total} bytes in total"


def test_artifacts_not_gitignored():
    """artifacts/ must stay committable: the portal refuses commits without it."""
    ignored = [
        line.strip()
        for line in (REPO / ".gitignore").read_text(encoding="utf-8"
                                                    ).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    offenders = [
        pattern for pattern in ignored
        if pattern.rstrip("/").lstrip("/") in {"artifacts", "artifact"}
        or pattern.startswith("artifacts/")
    ]
    assert not offenders, f".gitignore must not exclude artifacts/: {offenders}"


def test_artifacts_dir_committed_when_present():
    """artifacts/ is graded from the submitted commit (docs/artifacts.md).

  Absent until the owner runs the dev set; when it exists it must be tracked
  (untracked means `git add -A` was skipped, and the portal refuses the
  commit).
  """
    artifacts = REPO / "artifacts"
    if not artifacts.is_dir():
        pytest.skip(
            "artifacts/ not generated yet: the owner must run "
            "`uv run python eval/run.py ../spark-agent`, commit everything "
            "(git add -A), and re-run kit check -- see OPERATIONS.md"
        )
    tracked = set(tracked_files())
    committed = [name for name in tracked if name.startswith("artifacts/")]
    assert committed, "artifacts/ exists but is not tracked by git"
    assert (artifacts / "manifest.json").is_file(), (
        "artifacts/manifest.json is missing; regenerate with eval/run.py"
    )


def test_license_and_taskbridge_header():
    license_text = (REPO / "LICENSE").read_text(encoding="utf-8")
    assert "All rights reserved" in license_text, (
        "the project license is proprietary (all rights reserved)"
    )
    assert "Apache License" not in license_text.split("4. THIRD-PARTY")[0], (
        "the proprietary LICENSE must not present itself as Apache-licensed"
    )
    notices = (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "Apache License" in notices and "Version 2.0" in notices, (
        "the Apache 2.0 text for the vendored taskbridge.py must be preserved"
    )
    header = "\n".join(
        (REPO / "taskbridge.py").read_text(encoding="utf-8").splitlines()[:16]
    )
    assert "Apache License" in header and "Version 2.0" in header, (
        "taskbridge.py is vendored from the PLE repo and must retain its"
        " Apache 2.0 header"
    )
