"""Deterministic techniques transferred from the AgentX project (MIT).

Adapted for SPARK Agent (Apache-2.0) with attribution in
``THIRD_PARTY_NOTICES.md``. Every module here keeps AgentX's core contract:

- zero runtime dependencies (standard library only),
- no wall-clock state: transitions advance on explicit counts/ticks, so the
  same event sequence always produces the same hashable snapshot,
- the unknown is declared, never fabricated.

Modules:
- ``determinism``    — two-clean-runs gate with volatile-key stripping.
- ``resilience``     — tick-based circuit breaker with a hashable snapshot.
- ``secure_channel`` — HMAC-SHA256 envelopes with anti-replay and rotation.
- ``language``       — Arabic diacritic stripping and five-language detection.
- ``trace``          — one JSONL run record per solve (``spark-agentx-trace/1``).
"""

__version__ = "0.1.0"
