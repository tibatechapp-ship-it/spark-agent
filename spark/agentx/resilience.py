"""Tick-based circuit breaker for isolating repeatedly failing call paths.

Adapted from AgentX ``agentx/core/resilience.py`` (MIT). Guarantees kept
verbatim from the original:

- zero dependencies (standard library only),
- no wall clock: every transition advances on explicit counts (``tick`` per
  solve), so the same event sequence yields the same hashable snapshot,
- clean, optional wrapping around any named call path,
- semantic failure (a verifier rejects the work) is not an operational
  failure: record only transport/execution faults.

State machine per name: CLOSED -> (failure_threshold consecutive failures)
OPEN -> (cooldown_solves ticks) HALF_OPEN -> one attempt; success returns to
CLOSED, failure returns to OPEN immediately.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"


@dataclass
class CircuitRecord:
    """State of one circuit — explicit counters, no time."""

    state: str = CLOSED
    consecutive_failures: int = 0
    opens: int = 0
    opened_at_tick: int = 0
    last_error: str = ""


class CircuitOpenError(RuntimeError):
    """Raised when a call is refused because its circuit is open."""

    def __init__(self, name: str) -> None:
        super().__init__(f"circuit open for {name!r}; refusing the call")
        self.name = name


class CircuitBreaker:
    """Registry of circuits: consecutive-failure threshold + numeric cooldown."""

    def __init__(self, failure_threshold: int = 3, cooldown_solves: int = 2) -> None:
        if failure_threshold < 1 or cooldown_solves < 1:
            raise ValueError("threshold and cooldown must be >= 1")
        self.failure_threshold = failure_threshold
        self.cooldown_solves = cooldown_solves
        self._tick = 0
        self._circuits: Dict[str, CircuitRecord] = {}

    def tick(self) -> int:
        """One logical time step: cooled-down OPEN circuits move to HALF_OPEN."""
        self._tick += 1
        for record in self._circuits.values():
            if record.state == OPEN and (
                self._tick >= record.opened_at_tick + self.cooldown_solves
            ):
                record.state = HALF_OPEN
        return self._tick

    def allow(self, name: str) -> bool:
        """May this call path be attempted on the current tick?"""
        record = self._circuits.get(name)
        if record is None:
            return True
        return record.state in (CLOSED, HALF_OPEN)

    def state(self, name: str) -> str:
        record = self._circuits.get(name)
        return record.state if record else CLOSED

    def record_success(self, name: str) -> None:
        record = self._circuits.setdefault(name, CircuitRecord())
        record.state = CLOSED
        record.consecutive_failures = 0
        record.last_error = ""

    def record_failure(self, name: str, error: str = "") -> None:
        record = self._circuits.setdefault(name, CircuitRecord())
        record.consecutive_failures += 1
        record.last_error = (error or "")[:200]
        if record.state == HALF_OPEN or (
            record.consecutive_failures >= self.failure_threshold
        ):
            record.state = OPEN
            record.opens += 1
            record.opened_at_tick = self._tick
            record.consecutive_failures = 0

    def snapshot(self) -> Dict[str, Any]:
        """Serializable, hashable state — keys always sorted."""
        circuits = {}
        for name in sorted(self._circuits):
            record = self._circuits[name]
            circuits[name] = {
                "state": record.state,
                "consecutive_failures": record.consecutive_failures,
                "opens": record.opens,
                "opened_at_tick": record.opened_at_tick,
                "last_error": record.last_error,
            }
        return {
            "schema": "spark-agentx-circuits/1",
            "failure_threshold": self.failure_threshold,
            "cooldown_solves": self.cooldown_solves,
            "tick": self._tick,
            "circuits": circuits,
        }


class GuardedRunner:
    """Wrap named call paths with the breaker: an open circuit refuses the
    call with :class:`CircuitOpenError` instead of hitting the failing path."""

    def __init__(self, breaker: CircuitBreaker) -> None:
        self.breaker = breaker

    def run(self, name: str, call: Callable[[], Any]) -> Any:
        if not self.breaker.allow(name):
            raise CircuitOpenError(name)
        try:
            result = call()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            self.breaker.record_failure(name, str(exc))
            raise
        self.breaker.record_success(name)
        return result
