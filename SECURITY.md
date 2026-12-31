# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.3.x | ✅ |

## Reporting a vulnerability

Please report privately using GitHub's **Report a vulnerability** option on
the **Security** tab of this repository. Do not open public issues for
security problems.

Include, where possible:

- steps to reproduce,
- the affected file(s) or code path,
- the impact you see.

We aim to respond within 72 hours. Please do not run exploits against
infrastructure you do not own.

## Scope notes

- This harness runs inside the competition's isolated containers; it
  executes model-directed commands in a sandboxed task container by design.
- The repository must never contain credentials: the competition entry
  needs no API keys, and model endpoints are injected by the evaluator at
  runtime.
