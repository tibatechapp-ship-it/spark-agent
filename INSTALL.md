# Installing and running locally

Everything here works offline: no Docker, no model API key, no competition
kit. The only things needed are Python 3.12 and [uv](https://docs.astral.sh/uv/)
(or plain `pip`).

## Setup

`scripts/serve_smoke.sh` builds (and refreshes) a venv under
`/tmp/spark-serve-smoke/venv` that mirrors the `install` command from
`submission.yaml` exactly:

```bash
scripts/serve_smoke.sh          # build venv + run the smoke (see below)
```

To build the same venv by hand (the `submission.yaml` install, with /tmp in
place of /opt/harness):

```bash
uv venv --python 3.12 /tmp/spark/venv
uv pip install --python /tmp/spark/venv/bin/python -r requirements.txt
```

Only two third-party packages are needed at serve time: `openai` and
`websockets` (pinned in `requirements.txt`). Everything else the harness
imports is the standard library — `tests/test_submission.py` enforces that
closure on every commit.

## Run the harness server

`serve.py` reads `PORT` (default 8765) and the model environment the
evaluator injects (`MODEL_NAME`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, ...).
With a dummy endpoint it starts and speaks protocol without any key:

```bash
PORT=8765 MODEL_NAME=claude-opus-5-5 \
OPENAI_BASE_URL=http://127.0.0.1:9/v1 OPENAI_API_KEY=dummy \
/tmp/spark/venv/bin/python serve.py
# -> listening on 8765
```

Connect a WebSocket client to `ws://127.0.0.1:8765`, send the task frame
(`docs/protocol.md` in the competition repo), answer the `exec`/`read_file`
requests it sends, and it runs the plan-work-verify pipeline.

## Offline serve smoke

```bash
scripts/serve_smoke.sh [--no-echo] [--agent-timeout 20]
```

What it does: picks a free port, starts `serve.py` from the venv with a
dummy model env, points `OPENAI_BASE_URL` at a local endpoint that answers
every request with HTTP 500, drives one task over the WebSocket protocol,
then reconnects with a malformed frame. Good output ends with:

```
[PASS] listen: serve.py printed 'listening on <port>' within 30 s
[PASS] task frame accepted: server sent 3 log/usage frame(s) after the task message
[PASS] protocol: answered 1 exec, 0 read_file, 0 write_file, 0 http request(s)
[PASS] model attempt: dummy endpoint received 9 request(s) to ['/v1/chat/completions']
[PASS] clean end: received 'done' after 20.0 s ...
[PASS] still serving: malformed first frame answered with a protocol error
[PASS] no crash: serve process still alive at teardown
RESULT: PASS (7/7 checks)
```

The serve output (including the model request lines, via `OPENAI_LOG=debug`)
is saved to `/tmp/spark-serve-smoke/serve.log`. A `done` frame at the end is
expected: with the model endpoint failing, the pipeline's step time budget
wraps the task up instead of hanging — that is the clean-degradation
behavior the serve container needs.

## Tests

```bash
python -m pip install pytest pytest-asyncio pyyaml   # once, dev-only
python -m pytest tests/
```

`tests/test_smoke.py` and the other suite files need no network or keys;
`tests/test_submission.py` checks `submission.yaml` against the kit's rules,
the dependency closure, requirement pins, and repository hygiene. For the
full submission workflow (kit check, dev set, artifacts, Kaggle Writeup), see
`OPERATIONS.md`.
