#!/usr/bin/env bash
# Run the official PLE evaluator from an isolated tools container.
# The host Docker socket is intentionally mounted so the evaluator can create
# task containers. This grants the container root-equivalent control of Docker.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_DIR="${PLE_WORK_DIR:-$HOME/ple-workspace}"
ENV_FILE="${PLE_ENV_FILE:-$HOME/ple-local.env}"
IMAGE="${PLE_EVAL_IMAGE:-spark-agent-ple-eval:local}"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker CLI is required on the host." >&2
  exit 1
fi
if [[ -n "${DOCKER_HOST:-}" || -n "${DOCKER_CONTEXT:-}" ]]; then
  echo "ERROR: PLE runner requires the local default Docker daemon; DOCKER_HOST/DOCKER_CONTEXT overrides are unsupported." >&2
  exit 1
fi
if [[ ! -S /var/run/docker.sock ]]; then
  echo "ERROR: Local Docker socket /var/run/docker.sock is unavailable." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is unavailable or inaccessible." >&2
  exit 1
fi
DOCKER_ENDPOINT="$(docker context inspect "$(docker context show)" --format '{{(index .Endpoints "docker").Host}}')"
if [[ "$DOCKER_ENDPOINT" != "unix:///var/run/docker.sock" ]]; then
  echo "ERROR: Docker context is not the local /var/run/docker.sock endpoint." >&2
  exit 1
fi
DOCKER_SERVER_VERSION="$(docker version --format '{{.Server.Version}}')"
IFS=. read -r DOCKER_SERVER_MAJOR DOCKER_SERVER_MINOR _ <<< "$DOCKER_SERVER_VERSION"
if [[ -z "${DOCKER_SERVER_MAJOR:-}" ]] || (( DOCKER_SERVER_MAJOR < 28 )); then
  echo "ERROR: Docker Engine 28.0.0 or newer is required for PLE network isolation; found ${DOCKER_SERVER_VERSION:-unknown}." >&2
  exit 1
fi

# Fail early when the daemon cannot satisfy the benchmark's published minimum.
read -r DOCKER_CPUS DOCKER_MEMORY_BYTES < <(
  docker info --format '{{.NCPU}} {{.MemTotal}}'
)
if [[ -z "${DOCKER_CPUS:-}" || -z "${DOCKER_MEMORY_BYTES:-}" ]]; then
  echo "ERROR: Could not read Docker daemon CPU/RAM capacity." >&2
  exit 1
fi
if (( DOCKER_CPUS < 6 )); then
  echo "ERROR: Docker daemon exposes ${DOCKER_CPUS} CPUs; PLE requires at least 6." >&2
  exit 1
fi
MIN_MEMORY_BYTES=$(( (65 * 1024 * 1024 * 1024) / 4 ))
if (( DOCKER_MEMORY_BYTES < MIN_MEMORY_BYTES )); then
  echo "ERROR: Docker daemon exposes less than 16.25 GiB RAM; PLE requires at least 16.25 GiB." >&2
  exit 1
fi
DOCKER_ROOT="$(docker info --format '{{.DockerRootDir}}')"
if [[ ! -d "$DOCKER_ROOT" ]]; then
  echo "ERROR: Docker data root is not visible on the local host: $DOCKER_ROOT" >&2
  exit 1
fi
read -r _ _ DISK_AVAILABLE_KB _ < <(df -Pk "$DOCKER_ROOT" | tail -n 1)
MIN_DISK_KB=$(( 50 * 1024 * 1024 ))
if [[ -z "${DISK_AVAILABLE_KB:-}" ]] || (( DISK_AVAILABLE_KB < MIN_DISK_KB )); then
  echo "ERROR: Docker data root needs at least 50 GiB free disk space." >&2
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Missing private environment file: $ENV_FILE" >&2
  echo "Copy scripts/local.env.example outside the repository and fill it locally." >&2
  exit 1
fi

# Preflight downloads and verifies the gated dataset but makes no model calls,
# so it must not require proxy credentials. Never source or print secret values.
NEEDS_MODEL_CREDENTIALS=1
for arg in "$@"; do
  if [[ "$arg" == "--preflight-only" ]]; then
    NEEDS_MODEL_CREDENTIALS=0
  fi
done
REQUIRED_KEYS=(HF_TOKEN)
if [[ "$NEEDS_MODEL_CREDENTIALS" -eq 1 ]]; then
  REQUIRED_KEYS+=(MODEL_PROXY_URL MODEL_PROXY_KEY)
fi
for key in "${REQUIRED_KEYS[@]}"; do
  if ! grep -Eq "^[[:space:]]*(export[[:space:]]+)?${key}=[^[:space:]#].*" "$ENV_FILE"; then
    echo "ERROR: Required non-empty key $key is missing from $ENV_FILE." >&2
    exit 1
  fi
  if grep -Eq "^[[:space:]]*(export[[:space:]]+)?${key}=(REPLACE_WITH|CHANGE_ME)" "$ENV_FILE"; then
    echo "ERROR: $key still contains the example placeholder." >&2
    exit 1
  fi
done

mkdir -p "$WORK_DIR" "$WORK_DIR/home"
WORK_DIR="$(cd "$WORK_DIR" && pwd)"
ENV_FILE="$(cd "$(dirname "$ENV_FILE")" && pwd)/$(basename "$ENV_FILE")"
chmod 700 "$WORK_DIR"

# Forward the host Git identity so --commit works inside the container.
GIT_IDENTITY_ARGS=()
GIT_NAME="${GIT_AUTHOR_NAME:-$(git -C "$ROOT" config user.name || true)}"
GIT_EMAIL="${GIT_AUTHOR_EMAIL:-$(git -C "$ROOT" config user.email || true)}"
if [[ -n "$GIT_NAME" && -n "$GIT_EMAIL" ]]; then
  GIT_IDENTITY_ARGS=(
    --env "GIT_AUTHOR_NAME=$GIT_NAME" --env "GIT_AUTHOR_EMAIL=$GIT_EMAIL"
    --env "GIT_COMMITTER_NAME=$GIT_NAME" --env "GIT_COMMITTER_EMAIL=$GIT_EMAIL"
  )
fi

echo "==> Building SPARK PLE evaluation tools image: $IMAGE"
docker build -f "$ROOT/Dockerfile.eval" -t "$IMAGE" "$ROOT"

echo "==> Starting evaluation runner (workspace: $WORK_DIR)"
docker run --rm \
  --network host \
  --mount type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock \
  --mount "type=bind,src=$WORK_DIR,dst=$WORK_DIR" \
  --mount "type=bind,src=$ENV_FILE,dst=/run/secrets/ple.env,readonly" \
  --env "PLE_WORK_DIR=$WORK_DIR" \
  --env "PLE_ENV_FILE=/run/secrets/ple.env" \
  --env "HOME=$WORK_DIR/home" \
  --env "HARNESS_BRANCH=${HARNESS_BRANCH:-eval/ple-candidate-v0.3.21}" \
  --env "PLE_SUBMISSION_BRANCH=${PLE_SUBMISSION_BRANCH:-}" \
  "${GIT_IDENTITY_ARGS[@]}" \
  --workdir "$WORK_DIR" \
  "$IMAGE" "$@"
