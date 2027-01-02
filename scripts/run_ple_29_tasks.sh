#!/usr/bin/env bash
# Turnkey runner to generate, verify, and package all 29 official PLE dev-set artifacts
# for tibatechapp-ship-it/spark-agent (candidate: eval/ple-candidate-v0.3.26).
#
# Executed inside Dockerfile.eval. On the host, use scripts/docker_eval.sh.
# Host requirements: Linux x86_64, Docker Engine 28+, >=6 CPUs, >=16.25 GiB
# RAM, >=50 GiB free Docker data disk, accepted HF license/token, model proxy.
# uv and Harbor are installed in the tools image.
#
# Usage (passed through scripts/docker_eval.sh):
#   scripts/docker_eval.sh                         # Run all 29 tasks + verify + package
#   scripts/docker_eval.sh --preflight-only        # Verify Docker, source pins, HF access, and task download
#   scripts/docker_eval.sh --checks-only           # First pass: 12 programmatic-check tasks
#   scripts/docker_eval.sh --tasks id1,id2         # Run / resume specific tasks only
#   scripts/docker_eval.sh --trials 2              # Set parallel Docker slots
#   scripts/docker_eval.sh --artifacts-only        # Skip harness run; validate & grade existing artifacts/
#   scripts/docker_eval.sh --regrade runs/<dir>    # Re-grade failed judge tasks from a finished run
#   scripts/docker_eval.sh --model-preset <name>   # Apply preset from configs/models/
#   scripts/docker_eval.sh --commit                # Commit verified artifacts on submission branch

set -euo pipefail

WORK_DIR="${PLE_WORK_DIR:-$HOME/ple-workspace}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLE_REPO_URL="https://github.com/google-research/ple.git"
HARNESS_REPO_URL="https://github.com/tibatechapp-ship-it/spark-agent.git"
HARNESS_BRANCH="${HARNESS_BRANCH:-eval/ple-candidate-v0.3.26}"
PLE_DIR="$WORK_DIR/ple"
HARNESS_DIR="$WORK_DIR/spark-agent"
ENV_FILE="${PLE_ENV_FILE:-$PLE_DIR/local.env}"

CHECKS_ONLY=0
PREFLIGHT_ONLY=0
ARTIFACTS_ONLY=0
AUTO_COMMIT=0
MODEL_PRESET=""
TASKS_ARG=""
TRIALS_ARG=""
REGRADE_DIR=""

CHECKS_TASKS="data-hall-mep-routing,data-hall-mep-routing-offset,data-center-site-model,frame-extension-method,mv-conveyance-study,data-hall-device-takeoff,division-26-specifications,heat-rejection-life-cycle-cost,cooling-water-flush-plan,wind-diaphragm-shear,seismic-diaphragm-shear,roof-deck-design"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --checks-only)
      CHECKS_ONLY=1
      shift
      ;;
    --preflight-only)
      PREFLIGHT_ONLY=1
      shift
      ;;
    --tasks)
      TASKS_ARG="${2:?--tasks requires comma-separated task IDs}"
      shift 2
      ;;
    --trials)
      TRIALS_ARG="${2:?--trials requires a positive integer}"
      shift 2
      ;;
    --artifacts-only)
      ARTIFACTS_ONLY=1
      shift
      ;;
    --regrade)
      REGRADE_DIR="${2:?--regrade requires runs/<name>-<time> path}"
      shift 2
      ;;
    --env-file)
      ENV_FILE="${2:?--env-file requires a path}"
      shift 2
      ;;
    --model-preset)
      MODEL_PRESET="${2:?--model-preset requires claude-opus-5-5|gemini-4-neon|gemini-helium|glm-5.2}"
      shift 2
      ;;
    --commit)
      AUTO_COMMIT=1
      shift
      ;;
    -h|--help)
      sed -n '2,20p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$PREFLIGHT_ONLY" -eq 1 && ( "$CHECKS_ONLY" -eq 1 || "$ARTIFACTS_ONLY" -eq 1 || -n "$TASKS_ARG" || -n "$REGRADE_DIR" ) ]]; then
  echo "ERROR: --preflight-only cannot be combined with task, artifact, or regrade modes." >&2
  exit 2
fi

# 1. Verify required host tools
for cmd in git docker uv harbor; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: '$cmd' is not installed or not on PATH." >&2
    exit 1
  fi
done

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is not running or not accessible." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: Docker Compose v2 plugin is required inside the runner image." >&2
  exit 1
fi

if ! docker buildx version >/dev/null 2>&1; then
  echo "ERROR: Docker buildx plugin is required; eval/run.py builds task images with BuildKit." >&2
  exit 1
fi

mkdir -p "$WORK_DIR"

# 2. Clone or update the exact official PLE evaluator revision and SPARK harness.
EXPECTED_PLE_COMMIT="40357c967e22240509792623c54ffd4a61e044d3"
if [[ ! -d "$PLE_DIR/.git" ]]; then
  if [[ -d "$PLE_DIR" ]] && [[ -n "$(find "$PLE_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    echo "ERROR: $PLE_DIR exists and is not an empty Git worktree; refusing to initialize over it." >&2
    exit 1
  fi
  mkdir -p "$PLE_DIR"
  git -C "$PLE_DIR" init
  git -C "$PLE_DIR" remote add origin "$PLE_REPO_URL"
fi
if ! git -C "$PLE_DIR" diff --quiet || ! git -C "$PLE_DIR" diff --cached --quiet; then
  echo "ERROR: PLE evaluator worktree has tracked local changes; refusing to discard them." >&2
  exit 1
fi
git -C "$PLE_DIR" fetch --depth 1 origin "$EXPECTED_PLE_COMMIT"
git -C "$PLE_DIR" checkout --detach FETCH_HEAD
ACTUAL_PLE_COMMIT="$(git -C "$PLE_DIR" rev-parse HEAD)"
if [[ "$ACTUAL_PLE_COMMIT" != "$EXPECTED_PLE_COMMIT" ]]; then
  echo "ERROR: PLE evaluator HEAD ($ACTUAL_PLE_COMMIT) does not match pinned commit ($EXPECTED_PLE_COMMIT)." >&2
  exit 1
fi

if [[ ! -d "$HARNESS_DIR/.git" ]]; then
  git clone "$HARNESS_REPO_URL" "$HARNESS_DIR"
fi

# Refresh the checked-out harness branch explicitly. A plain checkout can leave a
# stale local main behind even after fetch updates origin/main.
if ! git -C "$HARNESS_DIR" diff --quiet || ! git -C "$HARNESS_DIR" diff --cached --quiet; then
  echo "ERROR: Harness worktree has tracked local changes; refusing to discard them." >&2
  exit 1
fi
git -C "$HARNESS_DIR" fetch --prune origin "+refs/heads/$HARNESS_BRANCH:refs/remotes/origin/$HARNESS_BRANCH"
git -C "$HARNESS_DIR" config core.autocrlf input

# The manifest pins the exact harness commit used for reproducible evaluation.
EXPECTED_HARNESS_COMMIT="59013084dfca5c3962f5196aed9fb03c86653861"
REMOTE_HARNESS_COMMIT="$(git -C "$HARNESS_DIR" rev-parse "origin/$HARNESS_BRANCH")"
if [[ "$REMOTE_HARNESS_COMMIT" != "$EXPECTED_HARNESS_COMMIT" ]]; then
  echo "ERROR: Candidate branch $HARNESS_BRANCH points to $REMOTE_HARNESS_COMMIT, not the pinned commit $EXPECTED_HARNESS_COMMIT." >&2
  exit 1
fi
git -C "$HARNESS_DIR" checkout --detach "$EXPECTED_HARNESS_COMMIT"
ACTUAL_HARNESS_COMMIT="$(git -C "$HARNESS_DIR" rev-parse HEAD)"
if [[ "$ACTUAL_HARNESS_COMMIT" != "$EXPECTED_HARNESS_COMMIT" ]]; then
  echo "ERROR: Harness HEAD ($ACTUAL_HARNESS_COMMIT) does not match pinned manifest commit ($EXPECTED_HARNESS_COMMIT)." >&2
  echo "Update the manifest and runner pin together in a reviewed commit before evaluating." >&2
  exit 1
fi

# Refuse to evaluate a candidate whose runtime code differs from the digest
# recorded beside this runner (CI checks the same digest against the repo).
EXPECTED_RUNTIME_DIGEST="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["harness_runtime_sha256"])' "$SCRIPT_DIR/ple_29_tasks_manifest.json")"
ACTUAL_RUNTIME_DIGEST="$(python3 "$SCRIPT_DIR/ple/harness_digest.py" "$HARNESS_DIR")"
if [[ "$ACTUAL_RUNTIME_DIGEST" != "$EXPECTED_RUNTIME_DIGEST" ]]; then
  echo "ERROR: Candidate runtime digest $ACTUAL_RUNTIME_DIGEST does not match the manifest ($EXPECTED_RUNTIME_DIGEST)." >&2
  echo "Cut a new candidate and update the manifest and runner pin together." >&2
  exit 1
fi
echo "==> Evaluating candidate $HARNESS_BRANCH at $ACTUAL_HARNESS_COMMIT"

# Fail before a multi-hour run if --commit has no Git identity.
if [[ "$AUTO_COMMIT" -eq 1 ]]; then
  if ! git -C "$HARNESS_DIR" var GIT_AUTHOR_IDENT >/dev/null 2>&1 || ! git -C "$HARNESS_DIR" var GIT_COMMITTER_IDENT >/dev/null 2>&1; then
    echo "ERROR: --commit needs a Git identity. Set user.name and user.email (git config --global) on the host." >&2
    exit 1
  fi
fi

# Keep the immutable candidate branch untouched. Generated artifacts and
# optional model-preset changes belong on a separate submission branch.
SUBMISSION_BRANCH="${PLE_SUBMISSION_BRANCH:-submission/ple-dev-set-$(date -u +%Y%m%d-%H%M%S)}"
if ! git -C "$HARNESS_DIR" check-ref-format --branch "$SUBMISSION_BRANCH" >/dev/null; then
  echo "ERROR: Invalid PLE_SUBMISSION_BRANCH: $SUBMISSION_BRANCH" >&2
  exit 1
fi
if git -C "$HARNESS_DIR" show-ref --verify --quiet "refs/heads/$SUBMISSION_BRANCH"; then
  git -C "$HARNESS_DIR" switch "$SUBMISSION_BRANCH"
  if ! git -C "$HARNESS_DIR" merge-base --is-ancestor "$EXPECTED_HARNESS_COMMIT" HEAD; then
    echo "ERROR: Existing submission branch is not based on the pinned candidate commit." >&2
    exit 1
  fi
else
  git -C "$HARNESS_DIR" switch -c "$SUBMISSION_BRANCH"
fi

if [[ -n "$MODEL_PRESET" ]]; then
  PRESET_FILE="$HARNESS_DIR/configs/models/${MODEL_PRESET}.yaml"
  if [[ ! -f "$PRESET_FILE" ]]; then
    echo "ERROR: Unknown model preset '$MODEL_PRESET' on candidate $EXPECTED_HARNESS_COMMIT (missing: $PRESET_FILE)." >&2
    echo "If this preset was added on main after the pinned candidate commit, update the candidate pin first." >&2
    exit 1
  fi
  echo "Applying comparison preset $MODEL_PRESET -> $HARNESS_DIR/submission.yaml"
  cp "$PRESET_FILE" "$HARNESS_DIR/submission.yaml"
  if [[ "$AUTO_COMMIT" -eq 0 && "$PREFLIGHT_ONLY" -eq 0 ]]; then
    echo "WARNING: --model-preset modified submission.yaml without --commit; kit check requires a clean committed tree." >&2
  fi
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Missing env file: $ENV_FILE" >&2
  echo "Create it from scripts/local.env.example (set HF_TOKEN, MODEL_PROXY_URL, MODEL_PROXY_KEY)." >&2
  exit 1
fi

# Download exactly the dataset revision recorded by the immutable candidate manifest.
TASKS_REVISION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["tasks_revision"])' "$SCRIPT_DIR/ple_29_tasks_manifest.json")"
DATASET_DIR="$WORK_DIR/ple-dataset-$TASKS_REVISION"
TASKS_DIR="$DATASET_DIR/tasks"
echo "==> Downloading pinned PLE task revision $TASKS_REVISION ..."
(cd "$PLE_DIR" && uv run python "$SCRIPT_DIR/ple/download_ple_tasks.py" \
  --manifest "$SCRIPT_DIR/ple_29_tasks_manifest.json" \
  --env-file "$ENV_FILE" \
  --destination "$DATASET_DIR")

if [[ "$PREFLIGHT_ONLY" -eq 1 ]]; then
  echo "PREFLIGHT PASSED: Docker, pinned PLE/harness commits, HF access, and all 29 task folders are ready."
  exit 0
fi

# 3. Re-grade shortcut
if [[ -n "$REGRADE_DIR" ]]; then
  echo "==> Re-grading judge tasks in $REGRADE_DIR ..."
  (cd "$PLE_DIR" && uv run python eval/run.py --regrade "$REGRADE_DIR" --env-file "$ENV_FILE" --tasks-dir "$TASKS_DIR")
  exit 0
fi

# 4. Run eval/run.py to produce official artifacts/
if [[ "$ARTIFACTS_ONLY" -eq 0 ]]; then
  RUN_CMD=(uv run python eval/run.py "$HARNESS_DIR" --env-file "$ENV_FILE" --tasks-dir "$TASKS_DIR")
  if [[ "$CHECKS_ONLY" -eq 1 ]]; then
    RUN_CMD+=(--tasks "$CHECKS_TASKS")
  elif [[ -n "$TASKS_ARG" ]]; then
    RUN_CMD+=(--tasks "$TASKS_ARG")
  fi
  if [[ -n "$TRIALS_ARG" ]]; then
    RUN_CMD+=(--trials "$TRIALS_ARG")
  fi

  echo "==> Running: ${RUN_CMD[*]}"
  (cd "$PLE_DIR" && "${RUN_CMD[@]}")

  # A subset run is a calibration/recovery pass, not a complete 29-task
  # submission. Do not grade partial artifacts or report final readiness.
  if [[ "$CHECKS_ONLY" -eq 1 || -n "$TASKS_ARG" ]]; then
    echo "PARTIAL RUN COMPLETE: subset tasks finished; full artifact grading and kit check are intentionally deferred."
    echo "Run this script without --checks-only/--tasks to produce and validate the complete 29-task artifacts/."
    exit 0
  fi
fi

# 5. Validate artifacts/ structure and git hygiene
echo "==> Checking artifacts/ rules ..."
(cd "$PLE_DIR" && uv run python -m kit artifacts "$HARNESS_DIR")

# 6. Grade committed/exported artifacts/ cleanly without re-running harness
echo "==> Grading exported artifacts/ ..."
(cd "$PLE_DIR" && uv run python eval/run.py --artifacts "$HARNESS_DIR" --env-file "$ENV_FILE" --tasks-dir "$TASKS_DIR")

# 7. Optional commit before final submission check
if [[ "$AUTO_COMMIT" -eq 1 ]]; then
  git -C "$HARNESS_DIR" add -A
  if ! git -C "$HARNESS_DIR" diff --cached --quiet; then
    git -C "$HARNESS_DIR" commit -m "feat(artifacts): add official PLE 29-task dev-set artifacts"
  fi
fi

# 8. Final official submission gate (same command as OPERATIONS.md step 6)
echo "==> Running final official submission check (expect: 'ready to submit') ..."
ENTRY_NAME="$(sed -n 's/^name:[[:space:]]*\([a-z0-9-]*\).*/\1/p' "$HARNESS_DIR/submission.yaml")"
KIT_REPORT="$HOME/.cache/plebench/${ENTRY_NAME:?submission.yaml has no name}/check.json"
rm -f "$KIT_REPORT"
(cd "$PLE_DIR" && uv run python -m kit check "$HARNESS_DIR" --env-file "$ENV_FILE" --cancel-test)

# kit check exits 0 even when the entry is unready (for example uncommitted
# artifacts), so require an explicit ready verdict and a passed cancel stage.
if ! python3 - "$KIT_REPORT" <<'PYEOF'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        report = json.load(fh)
except (OSError, ValueError) as exc:
    sys.exit(f"ERROR: Cannot read kit report {sys.argv[1]}: {exc}")
stages = {s.get("name"): s.get("status") for s in report.get("stages", [])}
if stages.get("cancel") != "pass":
    sys.exit(f"ERROR: cancel stage did not pass (status: {stages.get('cancel', 'missing')}).")
if report.get("ready") is not True:
    sys.exit(f"ERROR: kit check did not report ready (reason: {report.get('unready') or 'unknown'}).")
PYEOF
then
  echo "NOT READY: fix the reason above. If artifacts are uncommitted, commit them in $HARNESS_DIR on '$SUBMISSION_BRANCH' and rerun with PLE_SUBMISSION_BRANCH='$SUBMISSION_BRANCH' and --artifacts-only (or use --commit)." >&2
  exit 1
fi

FINAL_COMMIT="$(git -C "$HARNESS_DIR" rev-parse HEAD)"
echo ""
echo "DONE: ready to submit. Candidate $ACTUAL_HARNESS_COMMIT; checked commit $FINAL_COMMIT."
echo "When verified, push submission branch '$SUBMISSION_BRANCH' and use $FINAL_COMMIT in the Kaggle Writeup."
