# Docker-based PLE evaluation

This runner packages the host tools (Docker CLI, Git, Bash, Python 3.12, uv, Docker Compose 2.30.3, Docker Buildx 0.19.3, and
Harbor 0.20.0 with websockets) in a reproducible Debian-based container. It uses the host Docker daemon
to launch the official isolated PLE task containers.

## Requirements

- Linux x86_64 host with the local Docker Engine 28.0.0+ running on `/var/run/docker.sock` (remote Docker contexts are rejected).
- At least 6 CPUs, 16.25 GiB RAM, and 50 GiB free on the local Docker data filesystem (8 CPUs / 32 GiB RAM recommended).
- Accepted access to the gated Hugging Face dataset.
- A private environment file containing `HF_TOKEN` for dataset download. Actual model runs additionally require `MODEL_PROXY_URL` and `MODEL_PROXY_KEY`; an optional judge endpoint may also be configured.
- A Google Cloud project with Vertex AI enabled and Application Default
  Credentials available to the host. Start the official `kit/model_proxy`
  on the host with `VERTEXAI_PROJECT` and `MODEL_PROXY_KEY`; the default
  endpoint is `http://localhost:4000`. The runner uses host networking so
  the proxy remains reachable from inside the tools container.
- The model proxy endpoint must be reachable from the host network. Do not
  commit the environment file, Google credentials, or any tokens to GitHub.

Create the private file outside this repository:

```bash
cp scripts/local.env.example "$HOME/ple-local.env"
chmod 600 "$HOME/ple-local.env"
# Edit $HOME/ple-local.env locally; never paste its values into chat or Git.
```

## Run

From the repository root:

```bash
PLE_ENV_FILE="$HOME/ple-local.env" bash scripts/docker_eval.sh --preflight-only
PLE_ENV_FILE="$HOME/ple-local.env" bash scripts/docker_eval.sh --checks-only
PLE_ENV_FILE="$HOME/ple-local.env" bash scripts/docker_eval.sh --commit
```

The preflight command verifies Docker prerequisites, immutable source pins, Hugging Face access, and all 29 downloaded task folders without making model calls; it requires only `HF_TOKEN`, not model-proxy credentials. The second command runs the 12 programmatic-check tasks (partial artifacts only). The final command runs the full 29-task public development set, validates and grades the resulting artifacts, commits the artifacts on a separate submission branch, and executes `kit check --env-file ... --cancel-test` on that commit. `--commit` uses the host Git identity (`user.name`, `user.email`) and fails before any task if it is missing. The runner reports `DONE` and prints the checked SHA only when the kit's `check.json` has `ready: true` and a passed `cancel` stage. Without `--commit`, the run stops at that gate with the artifacts left uncommitted in the workspace. The run is resumable
under `$HOME/ple-workspace`; keep that directory between runs.

The runner checks out the exact PLE evaluator commit and the immutable `eval/ple-candidate-v0.3.19` harness snapshot (`0a1bf70450b74e50c07b17aed6b913800f195e40`) recorded in `scripts/ple_29_tasks_manifest.json`; it verifies both SHA values before starting any task. It also downloads all task folders from the exact Hugging Face `tasks_revision` in that manifest, verifies each task's expected regular-file count, total byte size, and folder SHA-256, and passes the verified folders to every run, regrade, and artifact replay through `--tasks-dir`. This catches incomplete, expanded, or altered downloads before model evaluation and keeps the code and dataset under test stable while the runner branch continues to evolve. It refuses to overwrite tracked local changes or a non-empty non-Git PLE workspace.
Override it explicitly with `HARNESS_BRANCH` only when updating the
manifest pin and runner together in a reviewed change.

The manifest also records `harness_runtime_sha256`, computed by
`scripts/ple/harness_digest.py` over the runtime files (`serve.py`,
`harness.py`, `taskbridge.py`, `submission.yaml`, `requirements.txt`,
`LICENSE`, `spark/`, `configs/`). CI fails when the repository drifts from
that digest, and the runner fails when the candidate does. To re-pin, cut a
new immutable `eval/` branch and update the branch, commit, and digest in
the manifest, runner, wrapper, and tests together.

The Kaggle commit is the submission branch tip printed by the runner: the
candidate plus `artifacts/` (and any `--model-preset` change).

## Security boundary

Mounting `/var/run/docker.sock` gives the tools container root-equivalent
control over the host Docker daemon. Use this only on a dedicated, trusted
machine. The task containers are created by the official evaluator; the
runner itself uses host networking so a host-local model proxy can be reached.
Never mount personal directories or unrelated secrets into the runner.

## What this does not do

Building this image does not mean the PLE tasks have run. A successful run
must produce the official `artifacts/` directory and pass artifact grading
and `kit check --cancel-test`. Record the exact harness commit, PLE task revision, model
configuration, task-level outcomes, and artifact hashes with each evaluation.
