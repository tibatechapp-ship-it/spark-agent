# Model options and PLE compliance

This guide separates **official-submission models** from **local-only comparison models**. Keep that distinction intact: a model that works in a local development run is not automatically eligible for the competition submission.

## 1. GLM 5.2 — eligible official model

The PLE model documentation at kit commit `40357c9` lists `google-cloud/glm-5.2` among twelve Google-sponsored models. The Kaggle evaluation page now lists fourteen, adding `claude-opus-5-6` and `claude-sonnet-5-6`. SPARK uses the OpenAI-compatible Chat Completions transport; `glm-5.2` is routed to `reasoning_effort: max` by default. A regression test now locks this behavior. The matching local comparison preset is `configs/models/glm-5.2.yaml`.

For an official submission, the only eligible GLM declaration is:

```yaml
model_api: google-cloud/glm-5.2
```

For a local run using the Google-sponsored gateway, authenticate with Google Cloud ADC, set `VERTEXAI_PROJECT` and `MODEL_PROXY_KEY`, start `kit/model_proxy/start.sh`, then set `MODEL_PROXY_URL` to the proxy URL (normally `http://localhost:4000`). Keep these values in the PLE-side env file, outside the SPARK repository. The PLE kit reads `MODEL_PROXY_URL` and `MODEL_PROXY_KEY` from the environment or `--env-file`; the proxy process itself needs the Google Cloud project and ADC. During official evaluation the evaluator supplies the model URL/key. Never put credentials in `submission.yaml`, source files, artifacts, or logs.

To use the supplied preset for a local dev run, copy `configs/models/glm-5.2.yaml` over `submission.yaml` only in a dedicated working copy, then run the PLE dev evaluator. Do not change the official branch's root `submission.yaml` merely to add the option.

## 2. ChatGPT / OpenAI API — local comparison only

PLE's current rules distinguish local experiments from official entries. OpenAI models can be used for local development runs through `model_api: openai/<model-id>`, but **an OpenAI model declaration is not accepted for official competition submission**. Select an exact model ID available to the OpenAI API account; do not assume a product/UI model label is an API model ID.

Use a separate working copy so the official SPARK branch and its submission declaration remain untouched:

```bash
cp -a spark-agent spark-agent-local-openai
cd spark-agent-local-openai
```

In that disposable copy only, change `submission.yaml` to:

```yaml
model_api: openai/<available-openai-model-id>
```

Store the API key in a file outside both repositories, for example `~/work/ple/local-openai.env`:

```bash
OPENAI_API_KEY=<your-openai-api-key>
```

Run the PLE dev evaluation using that external env file:

```bash
cd ~/work/ple
uv run python eval/run.py ../spark-agent-local-openai --env-file local-openai.env
```

Do not commit the disposable copy, its env file, or its local-only artifacts to the official submission branch. Keep API keys out of shell transcripts, logs, issue comments, and GitHub Actions output.

## 3. Comparing the models fairly

- Use the same SPARK harness commit, task set, tool permissions, timeout policy, and evaluation procedure for each model.
- Record the exact model API identifier, provider, run timestamp, harness commit SHA, per-task scores, aggregate score, failures, latency, and cost.
- The Kaggle evaluation page allows `artifacts/` generated with a local or personal API model, provided `submission.yaml` declares a sponsored model and the Writeup names the generating model and judge. Keep the API key out of the repository.
- For the official GLM comparison, use `google-cloud/glm-5.2` and the PLE-provided model gateway. Record which model generated each artifact.
- Do not train, fine-tune, or distill any model on PLE task data. Inference-time evaluation is permitted under the dataset conditions.
- Do not enable provider-hosted tools (web search, hosted code execution, file search, computer use, remote MCP, or similar). Use only the task-container tools exposed by the PLE harness.

## 4. Final submission gate

Before any official submission:

1. Set `submission.yaml` to one of the currently listed `google-cloud/<id>` models only.
2. Run `uv run python -m kit validate <entry>` and `uv run python -m kit check <entry> --env-file local.env --cancel-test`.
3. Generate dev-set artifacts, or document in the Writeup which model and commit produced them.
4. Run `uv run python -m kit artifacts <entry>` and, after committing, the final `kit check --env-file local.env --cancel-test`.
5. Confirm no local-provider credentials, local-only model declarations, or unapproved provider tools are present in the submitted commit.

Official model allowlist and local-model instructions: https://github.com/google-research/ple/blob/main/docs/models.md
Dataset inference-only condition: https://huggingface.co/datasets/google/physical-engineerings-last-exam
