"""Determinism gate: two clean runs, canonical comparison, hashed evidence.

Adapted from AgentX ``agentx/gates.py`` (MIT). The contract: run a callable
twice from a clean state, strip the declared volatile keys (timing clocks —
the decision never lives there), compare the canonical forms by SHA-256.
A full match proves determinism; any difference fails the gate with the
first differing paths for diagnosis.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

VOLATILE_KEYS = frozenset({
    # Declared timing clocks — never part of a decision payload.
    "engine_ms", "ms", "avg_ms", "elapsed", "created_utc", "duration_ms",
    "avg_ms_per_solve", "time_s", "total_time_s", "uptime_s",
    "generated_at_utc", "timestamp_utc", "wall_seconds", "started_utc_epoch",
    "peak_rss_bytes",  # allocation layout, not a decision
})


def strip_volatile(obj: Any) -> Any:
    """Deep-strip declared volatile keys at every level of the tree."""
    if isinstance(obj, dict):
        return {
            key: strip_volatile(value)
            for key, value in sorted(obj.items())
            if key not in VOLATILE_KEYS
        }
    if isinstance(obj, (list, tuple)):
        return [strip_volatile(value) for value in obj]
    return obj


def payload_sha256(obj: Any) -> str:
    """SHA-256 of the canonical form (sorted keys, tight separators)."""
    canonical = json.dumps(
        strip_volatile(obj), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def diff_paths(a: Any, b: Any, prefix: str = "", limit: int = 8) -> list[str]:
    """First differing paths — quick diagnosis when the gate fails."""
    if limit <= 0:
        return []
    out: list[str] = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            remaining = limit - len(out)
            if remaining <= 0:
                break
            if key not in a or key not in b:
                out.append(f"{prefix}.{key}: missing-side")
            else:
                out.extend(diff_paths(a[key], b[key], f"{prefix}.{key}", remaining))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{prefix}: length {len(a)} != {len(b)}")
        for index, (x, y) in enumerate(zip(a, b)):
            remaining = limit - len(out)
            if remaining <= 0:
                break
            out.extend(diff_paths(x, y, f"{prefix}[{index}]", remaining))
    elif a != b:
        out.append(f"{prefix}: {str(a)[:60]!r} != {str(b)[:60]!r}")
    return out[:limit]


def determinism_gate(
    run_once: Callable[[], dict[str, Any]], label: str
) -> dict[str, Any]:
    """Run ``run_once`` twice and compare the canonical forms by hash.

    ``run_once`` must build its own state (a fresh engine, a fresh ledger);
    the gate knows nothing about its internals, so it applies to any
    reference set.
    """
    a = strip_volatile(run_once())
    b = strip_volatile(run_once())
    sha_a, sha_b = payload_sha256(a), payload_sha256(b)
    matched = sha_a == sha_b
    return {
        "gate": "determinism",
        "label": label,
        "runs": 2,
        "matched": matched,
        "sha_run1": sha_a,
        "sha_run2": sha_b,
        "diff_paths": [] if matched else diff_paths(a, b),
    }
