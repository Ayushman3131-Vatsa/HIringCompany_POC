"""HMAC-SHA256 webhook signature verification and helper utilities."""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

DEFAULT_REPLAY_TOLERANCE_SECONDS = 300


@dataclass(frozen=True)
class SignatureCheckResult:
    valid: bool
    reason: str | None = None
    timestamp: int | None = None


def parse_signature_header(header_value: str) -> tuple[str | None, list[str]]:
    """Parse `t=<unix_seconds>,v1=<hex_hmac_sha256>` header into (t_raw, [v1, ...])."""
    timestamp_raw: str | None = None
    v1_signatures: list[str] = []

    for part in header_value.split(","):
        segment = part.strip()
        if not segment or "=" not in segment:
            continue
        key, val = segment.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "t" and timestamp_raw is None:
            timestamp_raw = val
        elif key == "v1" and val:
            v1_signatures.append(val)

    return timestamp_raw, v1_signatures


def compute_signature(raw_body: bytes, secret: str, timestamp: int | str) -> str:
    """Compute HMAC_SHA256(secret, f"{t}.".encode() + raw_body).hexdigest()."""
    signing_payload = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(
        secret.encode("utf-8"),
        signing_payload,
        hashlib.sha256,
    ).hexdigest()


def build_smartmocksy_signature(
    raw_body: bytes,
    secret: str,
    timestamp: int | None = None,
) -> str:
    """Build a valid `X-SmartMocksy-Signature` header value (for testing)."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    digest = compute_signature(raw_body, secret, ts)
    return f"t={ts},v1={digest}"


def verify_smartmocksy_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
    tolerance_seconds: int = DEFAULT_REPLAY_TOLERANCE_SECONDS,
    now: int | None = None,
) -> SignatureCheckResult:
    """Verify SmartMocksy HMAC-SHA256 signature against raw request bytes.

    Rules:
    1. Parse `t` and `v1` from `X-SmartMocksy-Signature`.
    2. Reject if `abs(now - int(t)) > 300` (5-minute replay window).
    3. Compute `HMAC_SHA256(secret, f"{t}.".encode() + raw_body).hexdigest()`.
    4. Compare using constant-time `hmac.compare_digest`.
    """
    if not secret:
        return SignatureCheckResult(
            valid=False,
            reason="SMARTMOCKSY_WEBHOOK_SECRET is not configured on POC backend",
        )

    if not signature_header or not signature_header.strip():
        return SignatureCheckResult(
            valid=False,
            reason="Missing X-SmartMocksy-Signature header",
        )

    t_raw, v1_signatures = parse_signature_header(signature_header)
    if t_raw is None:
        return SignatureCheckResult(
            valid=False,
            reason="Missing timestamp (t) in X-SmartMocksy-Signature header",
        )

    try:
        timestamp = int(t_raw)
    except ValueError:
        return SignatureCheckResult(
            valid=False,
            reason="Invalid non-integer timestamp (t) in X-SmartMocksy-Signature header",
        )

    if not v1_signatures:
        return SignatureCheckResult(
            valid=False,
            reason="Missing v1 signature in X-SmartMocksy-Signature header",
        )

    current_time = int(time.time()) if now is None else int(now)
    delta = abs(current_time - timestamp)
    if delta > tolerance_seconds:
        return SignatureCheckResult(
            valid=False,
            reason=f"Signature timestamp outside {tolerance_seconds}s replay window (delta={delta}s)",
            timestamp=timestamp,
        )

    expected = compute_signature(raw_body, secret, t_raw).lower()
    matched = any(
        hmac.compare_digest(candidate.lower(), expected) for candidate in v1_signatures
    )
    if not matched:
        return SignatureCheckResult(
            valid=False,
            reason="HMAC-SHA256 signature mismatch",
            timestamp=timestamp,
        )

    return SignatureCheckResult(valid=True, timestamp=timestamp)
