"""HMAC-SHA256 message integrity between harness components.

Adapted from AgentX ``agentx/core/secure_channel.py`` (MIT). The envelope is
the sequential object ``{"ns", "sender", "seq", "payload", "mac"}``:

- the MAC covers canonical bytes (sorted keys, fixed separators, UTF-8), so
  the same message produces the same MAC on every side,
- constant-time comparison (``hmac.compare_digest``) against timing attacks,
- replay and ordering protection: ``seq`` must be exactly the sender's last
  received sequence + 1 (the first receiver starts at ``seq=1``),
- integrity only, not confidentiality — secret transport is a separate layer,
- the key is never printed or logged (``__repr__`` hides it).

Zero dependencies: ``hmac/hashlib/json/os`` only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional

SCHEMA = "spark-agentx-secure-msg/1"
NAMESPACE_DEFAULT = "spark-agentx-secure-msg/1"
MIN_SECRET_BYTES = 32
MAX_PAYLOAD_BYTES = 1_000_000

OK = "ok"
REASON_SHAPE = "shape"
REASON_NAMESPACE = "namespace"
REASON_MAC = "mac_mismatch"
REASON_REPLAY = "replay"
REASON_ORDER = "seq_order"
REASON_SIZE = "payload_too_large"


def canonical_bytes(obj: Any) -> bytes:
    """Contractual representation: sorted keys, fixed separators — hashed and signed."""
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def derive_key(secret: bytes, domain: str) -> bytes:
    """Per-use key derivation (domain separation) — deterministic HMAC."""
    return hmac.new(secret, domain.encode("utf-8"), hashlib.sha256).digest()


def secret_from_env(var: str = "SPARK_AGENTX_CHANNEL_KEY") -> bytes:
    """Key from the environment — clean error with no echo of the value."""
    raw = os.environ.get(var)
    if not raw:
        raise ValueError(f"environment variable {var} is missing — no channel without a key")
    if len(raw.encode("utf-8")) < MIN_SECRET_BYTES:
        raise ValueError(f"key {var} is shorter than {MIN_SECRET_BYTES} bytes")
    return raw.encode("utf-8")


@dataclass
class VerifyResult:
    ok: bool
    reason: str
    seq: int = 0


class SecureChannel:
    """A signing party: sequences and signs its messages; repr hides the key.

    Rotation: ``rotate(new_secret)`` returns a fresh party with the same
    sender/namespace and continues the sequence where the old one stopped —
    the receiver sees no ordering gap, and old-key messages are rejected as
    ``mac_mismatch`` automatically. The envelope schema does not change.
    """

    def __init__(self, secret: bytes, sender: str = "default",
                 namespace: str = NAMESPACE_DEFAULT,
                 initial_seq: int = 0) -> None:
        if not isinstance(secret, bytes) or len(secret) < MIN_SECRET_BYTES:
            raise ValueError("invalid channel secret (bytes >= 32 required)")
        if not isinstance(initial_seq, int) or isinstance(initial_seq, bool) or initial_seq < 0:
            raise ValueError("initial_seq must be an integer >= 0")
        self._key = derive_key(secret, namespace)
        self.sender = sender
        self.namespace = namespace
        self._seq = initial_seq

    def __repr__(self) -> str:  # the key never appears
        return f"SecureChannel(sender={self.sender!r}, seq={self._seq}, key=***)"

    def _mac(self, ns: str, sender: str, seq: int, payload: Any) -> str:
        body = canonical_bytes({"ns": ns, "sender": sender, "seq": seq, "payload": payload})
        return hmac.new(self._key, body, hashlib.sha256).hexdigest()

    def sign(self, payload: Any) -> Dict[str, Any]:
        """Sign and sequence — payload must be JSON-able; the size cap is enforced."""
        raw = canonical_bytes(payload)
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise ValueError(REASON_SIZE)
        self._seq += 1
        return {
            "ns": self.namespace,
            "sender": self.sender,
            "seq": self._seq,
            "payload": payload,
            "mac": self._mac(self.namespace, self.sender, self._seq, payload),
        }

    @property
    def seq(self) -> int:
        return self._seq

    def rotate(self, new_secret: bytes) -> "SecureChannel":
        """Key rotation: a new party with the same sender/namespace; the
        sequence continues without a gap."""
        return SecureChannel(new_secret, sender=self.sender,
                             namespace=self.namespace, initial_seq=self._seq)


class SecureInbox:
    """A receiving party: verifies envelope, replay, and ordering per sender.

    Rotation: ``rotate(new_secret)`` returns an inbox carrying the last
    received sequence of every sender — no ordering gap after rotation.
    Operational rule: drain stuck old-key messages into the old inbox first,
    then rotate the inbox and the signer together.
    """

    def __init__(self, secret: bytes, namespace: str = NAMESPACE_DEFAULT,
                 initial_last: Optional[Dict[str, int]] = None) -> None:
        self._key = derive_key(secret, namespace)
        self.namespace = namespace
        self._last: Dict[str, int] = {}
        if initial_last:
            for sender, value in initial_last.items():
                if not isinstance(sender, str) or not isinstance(value, int) \
                        or isinstance(value, bool) or value < 0:
                    raise ValueError("initial_last must be a sender->seq map of ints >= 0")
                self._last[sender] = value

    def __repr__(self) -> str:
        return f"SecureInbox(senders={sorted(self._last)}, key=***)"

    def receive(self, envelope: Dict[str, Any]) -> VerifyResult:
        """Checks in order: shape <- namespace <- size <- MAC <- sequence."""
        if not isinstance(envelope, dict):
            return VerifyResult(False, REASON_SHAPE)
        required = ("ns", "sender", "seq", "payload", "mac")
        if any(key not in envelope for key in required):
            return VerifyResult(False, REASON_SHAPE)
        ns, sender = envelope["ns"], envelope["sender"]
        seq, payload, mac = envelope["seq"], envelope["payload"], envelope["mac"]
        if not isinstance(sender, str) or not isinstance(seq, int) \
                or isinstance(seq, bool) or not isinstance(mac, str):
            return VerifyResult(False, REASON_SHAPE)
        if ns != self.namespace:
            return VerifyResult(False, REASON_NAMESPACE)
        try:
            payload_bytes = canonical_bytes(payload)
            if len(payload_bytes) > MAX_PAYLOAD_BYTES:
                return VerifyResult(False, REASON_SIZE)
            body = (
                b'{"ns":' + canonical_bytes(ns)
                + b',"payload":' + payload_bytes
                + b',"sender":' + canonical_bytes(sender)
                + b',"seq":' + canonical_bytes(seq) + b'}'
            )
        except (TypeError, ValueError):
            return VerifyResult(False, REASON_SHAPE)
        expected = hmac.new(self._key, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, mac):
            return VerifyResult(False, REASON_MAC, seq)
        last = self._last.get(sender, 0)
        if seq <= last:
            return VerifyResult(False, REASON_REPLAY, seq)
        if seq != last + 1:
            return VerifyResult(False, REASON_ORDER, seq)
        self._last[sender] = seq
        return VerifyResult(True, OK, seq)

    def rotate(self, new_secret: bytes) -> "SecureInbox":
        """Rotate the key, carrying the last received sequence per sender."""
        return SecureInbox(new_secret, namespace=self.namespace,
                           initial_last=dict(self._last))
