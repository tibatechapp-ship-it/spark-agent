#!/usr/bin/env bash
# Turnkey runner to generate, verify, and package all 29 official PLE dev-set artifacts
# for tibatechapp-ship-it/spark-agent (branch: main).
#
# Run on Linux, macOS, or Windows (inside WSL 2 under ~, NOT /mnt/c).
# Requirements: git, Docker (>=6 CPUs, >=16.25 GB RAM, ample disk), uv,
#               accepted HF dataset license + HF_TOKEN, and model/judge credentials.
#
# Usage:
#   ./run_ple_29_tasks.sh                         # Run all 29 tasks + verify + package
#   ./run_ple_29_tasks.sh --checks-only           # Fast first pass: 12 programmatic-checks tasks
#   ./run_ple_29_tasks.sh --tasks id1,id2         # Run / resume specific tasks only
#   ./run_ple_29_tasks.sh --trials 2              # Set parallel Docker slots
#   ./run_ple_29_tasks.sh --artifacts-only        # Skip harness run; validate & grade existing artifacts/
#   ./run_ple_29_tasks.sh --regrade runs/<dir>    # Re-grade failed judge tasks from a finished run
#   ./run_ple_29_tasks.sh --model-preset <name>   # Apply preset from configs/models/ (claude-opus-5-5|gemini-4-neon|gemini-helium)
#   ./run_ple_29_tasks.sh --commit                # Automatically commit verified artifacts/ in spark-agent

set -euo pipefail

WORK_DIR="${PLE_WORK_DIR:-$HOME/ple-workspace}"
PLE_REPO_URL="https://github.com/google-research/ple.git"
HARNESS_REPO_URL="https://github.com/tibatechapp-ship-it/spark-agent.git"
HARNESS_BRANCH="${HARNESS_BRANCH:-main}"
PLE_DIR="$WORK_DIR/ple"
HARNESS_DIR="$WORK_DIR/spark-agent"
ENV_FILE="${PLE_ENV_FILE:-$PLE_DIR/local.env}"

CHECKS_ONLY=0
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
      MODEL_PRESET="${2:?--model-preset requires claude-opus-5-5|gemini-4-neon|gemini-helium}"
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

# 1. Verify required host tools
for cmd in git docker uv; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: '$cmd' is not installed or not on PATH." >&2
    exit 1
  fi
done

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is not running or not accessible." >&2
  exit 1
fi

mkdir -p "$WORK_DIR"

# 2. Clone or update official PLE evaluation repo and SPARK Agent harness
if [[ ! -d "$PLE_DIR/.git" ]]; then
  git clone --depth 1 "$PLE_REPO_URL" "$PLE_DIR"
fi

if [[ ! -d "$HARNESS_DIR/.git" ]]; then
  git clone "$HARNESS_REPO_URL" "$HARNESS_DIR"
fi

git -C "$HARNESS_DIR" fetch origin "$HARNESS_BRANCH"
git -C "$HARNESS_DIR" checkout "$HARNESS_BRANCH"
git -C "$HARNESS_DIR" pull --ff-only origin "$HARNESS_BRANCH"
git -C "$HARNESS_DIR" config core.autocrlf input

if [[ -n "$MODEL_PRESET" ]]; then
  PRESET_FILE="$HARNESS_DIR/configs/models/${MODEL_PRESET}.yaml"
  if [[ ! -f "$PRESET_FILE" ]]; then
    echo "ERROR: Unknown model preset: $MODEL_PRESET (expected: $PRESET_FILE)" >&2
    exit 1
  fi
  echo "Applying comparison preset $MODEL_PRESET -> $HARNESS_DIR/submission.yaml"
  cp "$PRESET_FILE" "$HARNESS_DIR/submission.yaml"
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Missing env file: $ENV_FILE" >&2
  echo "Create it from scripts/local.env.example (set HF_TOKEN, MODEL_PROXY_URL, MODEL_PROXY_KEY)." >&2
  exit 1
fi

# 3. Re-grade shortcut
if [[ -n "$REGRADE_DIR" ]]; then
  echo "==> Re-grading judge tasks in $REGRADE_DIR ..."
  (cd "$PLE_DIR" && uv run python eval/run.py --regrade "$REGRADE_DIR" --env-file "$ENV_FILE")
  exit 0
fi

# 4. Run eval/run.py to produce official artifacts/
if [[ "$ARTIFACTS_ONLY" -eq 0 ]]; then
  RUN_CMD=(uv run python eval/run.py "$HARNESS_DIR" --env-file "$ENV_FILE")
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
fi

# 5. Validate artifacts/ structure and git hygiene
echo "==> Checking artifacts/ rules ..."
(cd "$PLE_DIR" && uv run python -m kit artifacts "$HARNESS_DIR")

# 6. Grade committed/exported artifacts/ cleanly without re-running harness
echo "==> Grading exported artifacts/ ..."
(cd "$PLE_DIR" && uv run python eval/run.py --artifacts "$HARNESS_DIR" --env-file "$ENV_FILE")

# 7. Optional commit before final submission check
if [[ "$AUTO_COMMIT" -eq 1 ]]; then
  if [[ -n "$MODEL_PRESET" ]]; then
    echo "NOTE: --model-preset was set; staging artifacts/ only so temporary submission.yaml is not committed."
  fi
  if [[ -d "$HARNESS_DIR/artifacts" ]]; then
    git -C "$HARNESS_DIR" add artifacts/
    if ! git -C "$HARNESS_DIR" diff --cached --quiet; then
      git -C "$HARNESS_DIR" commit -m "feat(artifacts): add official PLE 29-task dev-set artifacts"
    fi
  else
    echo "NOTE: No artifacts/ directory to commit yet."
  fi
fi

# 8. Final official submission gate
echo "==> Running final official submission check (expect: 'ready to submit') ..."
(cd "$PLE_DIR" && uv run python -m kit check "$HARNESS_DIR")

echo ""
echo "DONE: Review output above for 'ready to submit' and push branch '$HARNESS_BRANCH' when verified."
