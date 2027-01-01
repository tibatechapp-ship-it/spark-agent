"""PLE development-set manifest and immutable source-pin integrity tests."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "ple_29_tasks_manifest.json"
RUNNER = ROOT / "scripts" / "run_ple_29_tasks.sh"


def _pin(runner_text, variable):
    prefix = variable + '="'
    line = next((line for line in runner_text.splitlines()
                 if line.startswith(prefix)), None)
    assert line is not None, f"runner must declare {variable}"
    value = line[len(prefix):-1] if line.endswith('"') else ""
    assert re.fullmatch(r"[0-9a-f]{40}", value), (
        f"{variable} must be an immutable 40-character SHA"
    )
    return value


def test_manifest_matches_declared_29_task_set():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    tasks = manifest["tasks"]
    ids = [task["id"] for task in tasks]
    assert manifest["total_tasks"] == 29
    assert len(tasks) == 29
    assert len(set(ids)) == 29
    assert all(re.fullmatch(r"[a-z0-9-]+", task_id) for task_id in ids)
    assert all(re.fullmatch(r"[0-9a-f]{64}", task["sha256"]) for task in tasks)
    assert manifest["dataset_version"]
    assert re.fullmatch(r"[0-9a-f]{40}", manifest["tasks_revision"])


def test_harness_pin_matches_manifest():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runner = RUNNER.read_text(encoding="utf-8")
    assert _pin(runner, "EXPECTED_HARNESS_COMMIT") == manifest["harness_commit"]
    assert manifest["harness_branch"] == "eval/ple-candidate-v0.3.16"
    assert 'HARNESS_BRANCH="${HARNESS_BRANCH:-eval/ple-candidate-v0.3.16}"' in runner
    wrapper = (ROOT / "scripts" / "docker_eval.sh").read_text(encoding="utf-8")
    assert 'HARNESS_BRANCH=${HARNESS_BRANCH:-eval/ple-candidate-v0.3.16}' in wrapper


def test_ple_evaluator_pin_matches_manifest():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runner = RUNNER.read_text(encoding="utf-8")
    assert _pin(runner, "EXPECTED_PLE_COMMIT") == manifest["ple_repo_commit"]
    assert manifest["ple_repo"] == "google-research/ple"


def test_checks_only_subset_is_exactly_twelve_manifest_tasks():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runner = RUNNER.read_text(encoding="utf-8")
    match = re.search(r'^CHECKS_TASKS="([^"]+)"$', runner, re.MULTILINE)
    assert match, "runner must declare the checks-only task subset"
    selected = match.group(1).split(",")
    known = {task["id"] for task in manifest["tasks"]}
    assert len(selected) == 12
    assert len(set(selected)) == 12
    assert set(selected) <= known


def test_subset_runs_do_not_claim_full_artifact_readiness():
    runner = RUNNER.read_text(encoding="utf-8")
    partial_guard = runner.index(
        'if [[ "$CHECKS_ONLY" -eq 1 || -n "$TASKS_ARG" ]]; then'
    )
    full_artifact_gate = runner.index("# 5. Validate artifacts/ structure")
    assert partial_guard < full_artifact_gate
    assert "PARTIAL RUN COMPLETE" in runner[partial_guard:full_artifact_gate]


def test_runner_downloads_from_its_own_pinned_manifest():
    runner = RUNNER.read_text(encoding="utf-8")
    assert '"$SCRIPT_DIR/ple_29_tasks_manifest.json"' in runner
    assert "$HARNESS_DIR/scripts/ple_29_tasks_manifest.json" not in runner


def test_generated_artifacts_use_a_separate_submission_branch():
    runner = RUNNER.read_text(encoding="utf-8")
    assert 'git -C "$HARNESS_DIR" switch -c "$SUBMISSION_BRANCH"' in runner
    assert "push submission branch" in runner
    assert "push branch '$HARNESS_BRANCH'" not in runner


def test_submission_branch_resume_checks_candidate_ancestry():
    runner = RUNNER.read_text(encoding="utf-8")
    assert 'git -C "$HARNESS_DIR" switch "$SUBMISSION_BRANCH"' in runner
    assert "merge-base --is-ancestor" in runner


def test_candidate_is_checked_out_detached_at_the_pinned_sha():
    runner = RUNNER.read_text(encoding="utf-8")
    assert 'git -C "$HARNESS_DIR" checkout --detach "$EXPECTED_HARNESS_COMMIT"' in runner
    assert 'git -C "$HARNESS_DIR" rev-parse "origin/$HARNESS_BRANCH"' in runner


def test_preflight_mode_exits_after_pinned_dataset_download():
    runner = RUNNER.read_text(encoding="utf-8")
    guard = runner.index('if [[ "$PREFLIGHT_ONLY" -eq 1 ]]; then')
    regrade = runner.index("# 3. Re-grade shortcut")
    assert guard < regrade
    assert "PREFLIGHT PASSED" in runner[guard:regrade]
    assert "--preflight-only" in runner


def test_preflight_does_not_require_model_proxy_credentials():
    wrapper = (ROOT / "scripts" / "docker_eval.sh").read_text(encoding="utf-8")
    assert 'if [[ "$arg" == "--preflight-only" ]]' in wrapper
    assert "REQUIRED_KEYS=(HF_TOKEN)" in wrapper
    assert "REQUIRED_KEYS+=(MODEL_PROXY_URL MODEL_PROXY_KEY)" in wrapper


def test_pinned_candidate_matches_repository_runtime():
    import sys
    sys.path.insert(0, str(ROOT))
    from scripts.ple.harness_digest import harness_digest

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["harness_runtime_sha256"] == harness_digest(ROOT), (
        "Harness runtime code changed after the evaluation candidate was "
        "pinned. Cut a new candidate and update the pin "
        "(docs/DOCKER_EVALUATION.md)."
    )
    runner = RUNNER.read_text(encoding="utf-8")
    assert '"$SCRIPT_DIR/ple/harness_digest.py" "$HARNESS_DIR"' in runner
    dockerfile = (ROOT / "Dockerfile.eval").read_text(encoding="utf-8")
    assert "scripts/ple/harness_digest.py" in dockerfile


def test_final_gate_matches_operations_runbook(tmp_path):
    import subprocess
    import sys

    runner = RUNNER.read_text(encoding="utf-8")
    operations = (ROOT / "OPERATIONS.md").read_text(encoding="utf-8")
    assert 'kit check "$HARNESS_DIR" --env-file "$ENV_FILE" --cancel-test' in runner
    final = operations[operations.index("## 6."):operations.index("## 7.")]
    assert "kit check ../spark-agent --env-file local.env --cancel-test" in final
    assert final.index("git commit") < final.index("python -m kit check")

    gate = runner.split("<<'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
    report = tmp_path / "check.json"

    def passes(payload):
        report.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.run([sys.executable, "-c", gate, str(report)],
                              capture_output=True).returncode == 0

    ok = [{"name": "cancel", "status": "pass"}]
    assert passes({"ready": True, "stages": ok})
    assert not passes({"ready": False, "unready": "uncommitted", "stages": ok})
    assert not passes({"ready": True, "stages": []})
    assert not passes({"ready": True, "stages": [{"name": "cancel", "status": "skip"}]})
    report.unlink()
    assert subprocess.run([sys.executable, "-c", gate, str(report)],
                          capture_output=True).returncode != 0


def test_runner_image_ships_buildx_for_task_image_builds():
    dockerfile = (ROOT / "Dockerfile.eval").read_text(encoding="utf-8")
    assert "cli-plugins/docker-buildx" in dockerfile
    assert "docker buildx version" in RUNNER.read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "docker-eval.yml").read_text(encoding="utf-8")
    assert "DOCKER_BUILDKIT=1 docker build" in workflow
