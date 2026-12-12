"""Inbound SmartMocksy webhook receiver with raw-body HMAC verification and deduplication."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.security import verify_smartmocksy_signature

router = APIRouter(tags=["webhooks"])


def _peek_metadata(raw_body: bytes) -> tuple[str | None, str | None, str | None]:
    """Best-effort extract (event_id, event_type, invitation_id) for delivery logging."""
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, None, None
    if not isinstance(parsed, dict):
        return None, None, None
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    return (
        parsed.get("event_id"),
        parsed.get("event_type"),
        data.get("invitation_id"),
    )


@router.post("/webhooks/smartmocksy")
async def receive_smartmocksy_webhook(request: Request) -> Any:
    settings = request.app.state.settings
    db = request.app.state.db
    broadcaster = request.app.state.broadcaster

    # CRITICAL: Read exact raw request bytes BEFORE any JSON parsing
    raw_body = await request.body()
    raw_text = raw_body.decode("utf-8", errors="replace")

    sig_header = request.headers.get("X-SmartMocksy-Signature")
    header_event_id = request.headers.get("X-SmartMocksy-Event-ID")
    header_event_type = request.headers.get("X-SmartMocksy-Event-Type")

    peek_event_id, peek_event_type, peek_invitation_id = _peek_metadata(raw_body)
    event_id_for_log = header_event_id or peek_event_id
    event_type_for_log = header_event_type or peek_event_type or "unknown"

    sig_result = verify_smartmocksy_signature(
        raw_body=raw_body,
        signature_header=sig_header,
        secret=settings.smartmocksy_webhook_secret,
    )

    # Optional test-mode toggle for Scenario #9 (retry backoff & manual replay)
    if settings.simulate_webhook_500:
        delivery = db.log_webhook_delivery(
            event_id=event_id_for_log,
            event_type=event_type_for_log,
            invitation_id=peek_invitation_id,
            signature_valid=sig_result.valid,
            is_duplicate=False,
            http_status=500,
            error_reason="Simulated 500 failure (test mode enabled)",
            raw_payload=raw_text,
        )
        broadcaster.publish("webhook_received", {"delivery": delivery})
        return JSONResponse(
            status_code=500,
            content={
                "error": "Simulated webhook failure (test mode enabled)",
                "event_id": event_id_for_log,
            },
        )

    if not sig_result.valid:
        delivery = db.log_webhook_delivery(
            event_id=event_id_for_log,
            event_type=event_type_for_log,
            invitation_id=peek_invitation_id,
            signature_valid=False,
            is_duplicate=False,
            http_status=401,
            error_reason=sig_result.reason,
            raw_payload=raw_text,
        )
        broadcaster.publish("webhook_received", {"delivery": delivery})
        return JSONResponse(
            status_code=401,
            content={"error": sig_result.reason or "Invalid webhook signature"},
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        delivery = db.log_webhook_delivery(
            event_id=event_id_for_log,
            event_type=event_type_for_log,
            invitation_id=peek_invitation_id,
            signature_valid=True,
            is_duplicate=False,
            http_status=400,
            error_reason="Invalid JSON body",
            raw_payload=raw_text,
        )
        broadcaster.publish("webhook_received", {"delivery": delivery})
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body"})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "Webhook payload must be a JSON object"})

    event_id = (
        header_event_id
        or payload.get("event_id")
        or f"evt_generated_{uuid.uuid4().hex[:12]}"
    )
    event_type = header_event_type or payload.get("event_type") or "unknown"
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    invitation_id = data.get("invitation_id")

    is_duplicate, received_at = db.record_verified_webhook_event(
        event_id=event_id,
        event_type=event_type,
        invitation_id=invitation_id,
        raw_payload=raw_text,
    )

    if is_duplicate:
        delivery = db.log_webhook_delivery(
            event_id=event_id,
            event_type=event_type,
            invitation_id=invitation_id,
            signature_valid=True,
            is_duplicate=True,
            http_status=200,
            error_reason=None,
            raw_payload=raw_text,
            received_at=received_at,
        )
        broadcaster.publish("webhook_received", {"delivery": delivery})
        return {
            "received": True,
            "duplicate": True,
            "event_id": event_id,
            "event_type": event_type,
        }

    updated_invitation = db.apply_webhook_to_invitation(
        event_type=event_type,
        data=data,
        smartmocksy_base_url=settings.smartmocksy_base_url,
    )
    delivery = db.log_webhook_delivery(
        event_id=event_id,
        event_type=event_type,
        invitation_id=invitation_id,
        signature_valid=True,
        is_duplicate=False,
        http_status=200,
        error_reason=None,
        raw_payload=raw_text,
        received_at=received_at,
    )

    broadcaster.publish("webhook_received", {"delivery": delivery})
    if updated_invitation is not None:
        broadcaster.publish(
            "invitation_updated",
            {
                "invitation_id": updated_invitation["invitation_id"],
                "status": updated_invitation["status"],
                "source": f"webhook:{event_type}",
            },
        )

    return {
        "received": True,
        "duplicate": False,
        "event_id": event_id,
        "event_type": event_type,
    }
