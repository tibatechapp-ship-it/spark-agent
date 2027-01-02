# OPERATIONS — owner runbook: check, run the dev set, and submit

This is the exact path from this repository to a scored submission. Steps
0–2 can be done anywhere (they are proven to pass offline, in this bundle);
steps 3–8 need the owner's Linux x86_64 machine with Docker, a GCP project,
and a Hugging Face account. Every command is copy-pasteable; `<angle>`
placeholders are the only edits.

State of this bundle (verified offline): `submission.yaml` passes
`python -m kit validate`; the `install` command was simulated with uv and
`import serve` succeeds with only `requirements.txt` + stdlib;
`scripts/serve_smoke.sh` proves the server binds, speaks the protocol,
attempts the model call, and degrades cleanly (`RESULT: PASS (7/7 checks)`).
What is NOT done here: `kit check` against a `google-cloud` model, a dev-set
run with that model, and the Kaggle Writeup submission.

## Current submission artifacts

`artifacts/` holds the unmodified export of `eval/run.py` (kit `40357c9`),
produced by SPARK v0.3.21 (`ae6efda`) with `grok-4.7` through a personal API
key and a 15M-token cap per task. Tasks were graded locally, with `grok-4.7`
as judge for `rubric` and `checks-judge` tasks. `submission.yaml` keeps the
official `google-cloud/claude-opus-5-5` and the default token cap. The
earlier Granite artifact was replaced. The Writeup in
`docs/writeup/submission/` records coverage and local scores; its figures
still show only the earlier Granite runs. To submit, follow section 7 with
the SHA of the commit that contains the artifacts. The Kaggle evaluation
page allows artifacts made with a personal API model when the Writeup names
the model and judge. The steps below describe a run with a sponsored model.

## 0. Deadline and submission budget (read first)

- Deadline: **2027-01-05 23:59 UTC**. Direct submission on ple-bench.com is
  closed; the official entry is a Kaggle Writeup plus a GitHub commit that
  contains `artifacts/`.
- Kaggle accepts Writeup edits until the deadline. Un-submitted drafts are
  not judged. Keep one Writeup current rather than waiting for a perfect
  last-day rewrite.
- With 4 days left: finish the 29-task dev set and submit the first
  Writeup by **2027-01-02** at the latest. That leaves time to regenerate
  `artifacts/` after a harness fix and update the pinned commit SHA.
- The dev-set run itself can take many hours (29 tasks; most finish sooner
  than the 6 h/task cap) and pre-builds ~17 GB of world images once. Budget
  a full day for it.
- Stage 1 also requires a Writeup of at most 2,000 words covering the five
  rubric criteria, plus three figures: architecture, score versus cost, and
  a failure breakdown on the 29 public tasks. Those figures can only be
  drawn after a real scored run.

## 1. Prerequisites

| Need | What |
|---|---|
| Machine | Linux x86_64, local Docker daemon (a remote `DOCKER_HOST` is rejected), ~50 GB free disk (base + world images + task caches), 8+ CPUs / 32 GB RAM recommended |
| uv | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Hugging Face | Account with access granted to [`google/physical-engineerings-last-exam`](https://huggingface.co/datasets/google/physical-engineerings-last-exam) (click "Request access" on the dataset page while signed in), plus a **read token** (`HF_TOKEN`) |
| Google Cloud | A project with Vertex AI enabled (the local model proxy bills this project), `gcloud` CLI installed |
| Kaggle | The participant's account on the Kaggle competition *Google - Agent Harness on Physical-Engineering's Last Exam* |
| Entry repo | This repository, pushed to GitHub as **spark-agent** (public, or private + the competition's GitHub App installed). It must be its own repository, not a subfolder of the `ple` clone. It contains no `.env` — the `google-cloud` model needs no key, and none may ever be committed. |

## 2. One-time setup

```bash
mkdir -p ~/work && cd ~/work
git clone https://github.com/google-research/ple.git        # the competition repo
git clone <your-github-url>/spark-agent.git                 # this entry, beside it
cd spark-agent && git status        # must be clean; note the branch you will submit
cd ../ple
uv tool install harbor==0.20.0 --with websockets            # required by eval/run.py
gcloud auth application-default login                       # for the model proxy
```

Offline preflight (no Docker or keys needed; safe to re-run anytime):

```bash
cd ~/work/spark-agent
python -m pip install -r requirements.txt -r requirements-dev.txt   # dev-only, once
python -m pytest tests/                # expect: 662 passed, 1 skipped, 5 subtests passed
# skip: the PDF-renderer happy path on machines without pdftoppm/ghostscript
scripts/serve_smoke.sh                 # expect: RESULT: PASS (7/7 checks)
cd ~/work/ple
uv run python -m kit validate ../spark-agent
# expect: ok: spark-agent, google-cloud/claude-opus-5-5 (Claude Opus 5.5); egress none
```

## 3. Start the local model proxy (each work session)

```bash
cd ~/work/ple
export VERTEXAI_PROJECT=<your-gcp-project>
export MODEL_PROXY_KEY=$(openssl rand -hex 24)
kit/model_proxy/start.sh &              # serves google-cloud models on http://localhost:4000
export MODEL_PROXY_URL=http://localhost:4000
```

Keep these three variables plus the HF token in `~/work/ple/local.env` (the
`ple` repo gitignores `*.env` — never put this file inside `spark-agent`)
and pass `--env-file local.env` instead of exporting:

```bash
cat > ~/work/ple/local.env <<'EOF'
MODEL_PROXY_URL=http://localhost:4000
MODEL_PROXY_KEY=<the hex key you generated>
HF_TOKEN=<hf read token>
VERTEXAI_PROJECT=<your-gcp-project>
EOF
```

The same proxy also serves as the LLM judge for rubric tasks (the kit
requests `claude-opus-5-5-judge` automatically), so no separate judge setup
is needed.

## 4. kit check (first pass)

```bash
cd ~/work/ple
uv run python -m kit check ../spark-agent --env-file local.env --cancel-test
```

Stages run in order: `submission.yaml`, `model` (settings), `files`,
`build`, `model` (connectivity), `listen`, `smoke`, `mcp`, `cancel`,
`artifacts`. Expected on this first pass: every stage passes **except**
`artifacts`, which warns about the 28 missing tasks and the files changed
since the local run — that is expected at this point and is fixed by step 5. A stage failure means a real
problem: see the triage table below. Logs land in
`~/.cache/plebench/spark-agent/` (`build.log`, `serve.log`, `egress.log`,
`relay.log`, `check.json`).

## 5. Run the dev set (writes `artifacts/`)

```bash
cd ~/work/ple
uv run python eval/run.py ../spark-agent --env-file local.env
```

- Needs the proxy from step 3 running, Docker, Harbor (step 2), and
  internet to `huggingface.co` on first run.
- Writes `runs/spark-agent-<time>/` inside the `ple` clone (never inside
  the entry) and exports `../spark-agent/artifacts/`.
- A subset run (`--tasks`) keeps earlier task folders, so a folder from the
  `grok-4.7` run can survive. Check `artifacts/manifest.json` afterwards.
- Follow progress: `tail -f runs/<run>/attempt1/harbor.log`.
- Rerun one task: `uv run python eval/run.py ../spark-agent --env-file
  local.env --tasks <task-id>`. Re-grade only (after a judge failure):
  `uv run python eval/run.py --regrade runs/<run> --env-file local.env`.

## 5b. Model selection (one line in `submission.yaml`)

For the current official model allowlist and local-only model comparison rules, see [`docs/MODEL_OPTIONS_AND_PLE_COMPLIANCE.md`](docs/MODEL_OPTIONS_AND_PLE_COMPLIANCE.md). `google-cloud/glm-5.2` is an eligible official choice with a ready preset at `configs/models/glm-5.2.yaml`; OpenAI/ChatGPT API models are for local comparison only and must not be declared in the submitted entry.

Kaggle now lists 14 sponsored models, including `claude-opus-5-6` and
`claude-sonnet-5-6`, which kit commit `40357c9` does not know yet.

Earlier notes in this runbook, with no source recorded, put the models roughly
at: `gemini-4-neon` 0.52 (best), `claude-opus-5-5` 0.47–0.49,
`gemini-helium` 0.48 (at ~$3/task — outstanding value for local runs),
`gemini-4-carbon` 0.47, `gemini-4-hydrogen` 0.44, `gemini-4-argon` 0.41.
The harness itself shifts a given model by up to ~±0.05 on average (more
for some Gemini pairings).

Recommended path: run the dev set on `claude-opus-5-5` (declared
now), `gemini-4-neon`, and optionally
`glm-5.2` using its preset
(copying each preset into `submission.yaml` in the same isolated working
entry before that run) and compare scores. Submit the better one. The rules
allow one submission per team; the Writeup can be un-submitted, edited, and
re-submitted until the deadline. Both models reach the harness through the same env vars —
no code changes. `SPARK_REASONING_EFFORT` overrides the reasoning level
if you ever need to (defaults: max for Claude/GLM, xhigh for
Neon/Hydrogen/Helium, high for the rest).

## 6. Validate artifacts, commit everything, final kit check

```bash
cd ~/work/ple
uv run python -m kit artifacts ../spark-agent    # must accept artifacts/

cd ../spark-agent
git add -A && git commit -m "Harness + dev artifacts"

cd ../ple
uv run python -m kit check ../spark-agent --env-file local.env --cancel-test
# THIS run must end with: ready to submit (uncommitted files prevent it)

cd ../spark-agent
git push
git rev-parse HEAD        # record this SHA; it is the submission
```

The Docker runner (`scripts/docker_eval.sh --commit`, see
`docs/DOCKER_EVALUATION.md`) performs steps 5–6 against the pinned
candidate and ends with the same `kit check --cancel-test` gate. It prints
the checked commit SHA only when the kit reports ready and the cancel stage
passed. Use that SHA; any later commit needs the gate again.

Rules the submitted commit must satisfy (the two commands above cover the
kit checks): `artifacts/` is an unpacked directory committed in the **same
commit** as the harness (`manifest.json` hashes every harness file; later
changes draw a warning and must be documented in the Writeup); no file over 95 MiB, no
symlinks, no Git LFS; at most 512 MiB / 10,000 files in `artifacts/`; no
archive like `artifacts.zip` instead of the directory; everything committed
(no stray working-tree changes). The Writeup must name the GitHub URL and
the 40-character SHA of that commit.

## 7. Submit the Kaggle Writeup

Generate the figures and a draft from the real run results first; see
[`docs/writeup/README.md`](docs/writeup/README.md).

1. Join the competition, open its Writeups tab, and click New Writeup (or
   edit the existing one).
2. Put the GitHub repository URL under Project Links and the commit SHA
   from step 6 (or of the partial submission) at the top of the Writeup,
   replacing `PASTE_THE_40_CHARACTER_SHA_HERE`.
3. Cover the five Stage 1 criteria, attach the cover image in the Media
   Gallery, replace each `[Figure N: ...]` marker with its image, and keep
   the text within 2,000 words.
4. Click Submit. An un-submitted draft is not judged. Re-submit after any
   later harness or `artifacts/` commit, and update the SHA.

Record for the participant: submission SHA, date, and the local dev score
from `eval/run.py`. Organizers re-score `artifacts/` with the official judge.

## 8. Failure triage

| Symptom (stage / refusal) | Fix |
|---|---|
| `submission.yaml` stage fails | Compare against `submission.yaml` here; `uv run python -m kit validate ../spark-agent` prints the exact problem. `tests/test_submission.py` checks the same rules offline |
| `model` (settings) stage: no `MODEL_PROXY_URL`/`MODEL_PROXY_KEY` | Start the proxy (step 3) or pass `--env-file local.env` |
| `model` (settings) stage: judge key without base URL | Unset `JUDGE_API_KEY` or also set `JUDGE_BASE_URL` (we need neither: the proxy judges) |
| `files` stage: looks like an API key / private key in a file | Remove it; keys live only in `local.env` outside the entry, never in the repo |
| `files` stage: uncommitted changes | `git add -A && git commit` in `spark-agent` (the kit stages the working tree) |
| `files` stage: CRLF warnings / `core.symlinks=false` | `git config core.autocrlf input` in the entry; keep the entry on a Linux filesystem |
| `build` stage fails | Read `~/.cache/plebench/spark-agent/build.log`; reproduce with `uv run python -m kit check ../spark-agent --rebuild`. Our `install` is a plain `uv venv` + pinned `requirements.txt`, already simulated offline |
| `build`: could not clone | Check the pushed commit SHA and that the GitHub App can read the repo (private repos) |
| `model` stage (connectivity) fails: 401 | `MODEL_PROXY_KEY` does not match the key given to `kit/model_proxy/start.sh` |
| `model` stage: 403 for the model | The gateway key works only for the declared model; check `model_api` matches what the harness calls |
| `listen` fails: server never listened | `serve.py` must bind `0.0.0.0:$PORT` within 120 s (it does; see `scripts/serve_smoke.sh`) |
| `smoke` fails: connection refused / 403 from a host | The serve container reaches only the model endpoint; make sure HTTP clients use `HTTPS_PROXY` (the OpenAI SDK does) |
| `smoke`/`mcp` task scores 0 | Inspect `~/.cache/plebench/spark-agent/serve.log` and `relay.log`; rerun `eval/run.py --tasks <id>` |
| `cancel` (with `--cancel-test`) fails | Harness must send `done` after `cancel`; the pipeline's time-budget wrap-up handles this |
| `artifacts` stage: not generated / not committed | Run step 5, then step 6 (`git add -A`) |
| `artifacts` stage: harness changed after artifacts were made | A warning only. Rerun step 5, or document the change in the Writeup |
| Submission refuses: *no artifacts/ folder* / *an archive* / *Git LFS tracks* | Step 6 rules: unpacked directory, no LFS (`git lfs untrack` if ever used) |
| Submission refuses: *no dev task in artifacts/ has usable artifacts* | `uv run python -m kit artifacts ../spark-agent` lists the per-task failures; rerun those tasks with `--tasks` |
| Submission refuses: *.env ...* | The entry must not contain `.env`; remove it (a public repo with `.env` is rejected outright) |
| Dev task counts 0: *missing* or *refused* | Rerun that task (`--tasks <id>`); check the deliverable paths it wrote |
| `socket closed`, `harness:AgentTimeoutError` | Harness must send `done` before `agent_timeout_sec`; the pipeline's step budgets do this — check `serve.log` for where time went |
| Low score despite completing | Check exact deliverable paths/filenames in each task and that `done.final_message` summarizes what was produced and where |
| LLM judge fails during the dev run | Fix the judge setup (proxy/key), then `uv run python eval/run.py --regrade runs/<run> --env-file local.env` (no re-run of the harness) |

## 9. Fair-play reminders (violations are audited and disqualified)

- `artifacts/` must be the unaltered output of this harness on the dev set;
  never edit it by hand or precompute answers.
- The declared `model_api` (`google-cloud/claude-opus-5-5`) must be the
  model the harness calls; the evaluation key works for that model alone.
- No keys in the repository, ever; no network-restriction bypassing; no
  retaining task contents after a run.
