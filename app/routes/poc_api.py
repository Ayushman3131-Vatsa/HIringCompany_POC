"""POC browser-facing API routes (proxy SmartMocksy calls without exposing secrets)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings
from app.database import POCDatabase
from app.realtime import EventBroadcaster
from app.smartmocksy_client import SmartMocksyAPIError, SmartMocksyClient

router = APIRouter(prefix="/api/poc", tags=["poc"])


class CreateInvitationRequest(BaseModel):
    assessment_id: str = Field(..., min_length=1)
    assessment_title: str | None = None
    candidate_email: str = Field(..., min_length=3)
    candidate_name: str | None = None
    external_ref_id: str | None = None
    metadata: dict[str, Any] | None = None
    expiry_hours: int | None = Field(default=None, ge=1)
    send_email: bool = False
    return_url: str | None = None
    idempotency_key: str | None = None


class SimulateFailureRequest(BaseModel):
    enabled: bool


def _deps(request: Request) -> tuple[Settings, POCDatabase, SmartMocksyClient, EventBroadcaster]:
    state = request.app.state
    return state.settings, state.db, state.client, state.broadcaster


def _error_response(exc: SmartMocksyAPIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.detail,
            "status_code": exc.status_code,
            "upstream": exc.payload,
        },
    )


@router.get("/config")
async def get_config(request: Request) -> dict[str, Any]:
    settings, _, _, _ = _deps(request)
    return settings.public_status()


@router.post("/config/reload")
async def reload_config(request: Request) -> dict[str, Any]:
    settings, _, _, broadcaster = _deps(request)
    status = settings.reload_from_env_file()
    broadcaster.publish("config_updated", status)
    return status


@router.post("/webhooks/simulate-failure")
async def set_simulate_webhook_failure(
    body: SimulateFailureRequest,
    request: Request,
) -> dict[str, Any]:
    settings, _, _, broadcaster = _deps(request)
    settings.simulate_webhook_500 = body.enabled
    status = settings.public_status()
    broadcaster.publish("config_updated", status)
    return {"simulate_webhook_500": settings.simulate_webhook_500}


@router.get("/assessments")
async def list_assessments(
    request: Request,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Any:
    _, _, client, _ = _deps(request)
    try:
        return await client.list_assessments(limit=limit, offset=offset)
    except SmartMocksyAPIError as exc:
        return _error_response(exc)


@router.post("/invitations", status_code=201)
async def create_invitation(
    body: CreateInvitationRequest,
    request: Request,
) -> Any:
    settings, db, client, broadcaster = _deps(request)

    idempotency_key = (body.idempotency_key or "").strip() or str(uuid.uuid4())

    outbound_payload: dict[str, Any] = {
        "assessment_id": body.assessment_id,
        "candidate_email": body.candidate_email.strip(),
        "send_email": body.send_email,
    }
    if body.candidate_name and body.candidate_name.strip():
        outbound_payload["candidate_name"] = body.candidate_name.strip()
    if body.external_ref_id and body.external_ref_id.strip():
        outbound_payload["external_ref_id"] = body.external_ref_id.strip()
    if body.metadata:
        cleaned_meta = {
            k: v for k, v in body.metadata.items() if v is not None and str(v).strip() != ""
        }
        if cleaned_meta:
            outbound_payload["metadata"] = cleaned_meta
    if body.expiry_hours is not None:
        outbound_payload["expiry_hours"] = body.expiry_hours
    if body.return_url and body.return_url.strip():
        outbound_payload["return_url"] = body.return_url.strip()

    try:
        result = await client.create_invitation(
            payload=outbound_payload,
            idempotency_key=idempotency_key,
        )
    except SmartMocksyAPIError as exc:
        return _error_response(exc)

    upstream = result["data"]
    invitation_id = upstream.get("invitation_id")
    if not invitation_id:
        return JSONResponse(
            status_code=502,
            content={
                "error": "SmartMocksy response missing invitation_id",
                "status_code": 502,
                "upstream": upstream,
            },
        )

    saved = db.upsert_invitation(
        invitation_id=invitation_id,
        assessment_id=upstream.get("assessment_id") or body.assessment_id,
        assessment_title=upstream.get("assessment_title") or body.assessment_title,
        candidate_name=upstream.get("candidate_name") or outbound_payload.get("candidate_name"),
        candidate_email=upstream.get("candidate_email") or outbound_payload["candidate_email"],
        external_ref_id=upstream.get("external_ref_id") or outbound_payload.get("external_ref_id"),
        metadata=upstream.get("metadata")
        if upstream.get("metadata") is not None
        else outbound_payload.get("metadata"),
        invite_url=upstream.get("invite_url"),
        status=upstream.get("status") or "sent",
        idempotency_key=idempotency_key,
        expires_at=upstream.get("expires_at"),
        smartmocksy_base_url=settings.smartmocksy_base_url,
    )

    broadcaster.publish(
        "invitation_updated",
        {
            "invitation_id": invitation_id,
            "status": saved["status"],
            "source": "create",
        },
    )

    response_payload = {
        **upstream,
        "invitation": saved,
        "idempotency_key": idempotency_key,
        "idempotent_replayed": result["idempotent_replayed"],
        "idempotent_replayed_header": result["idempotent_replayed_header"],
        "upstream_status": result["status_code"],
    }
    return JSONResponse(
        status_code=result["status_code"],
        content=response_payload,
    )


@router.get("/invitations")
async def list_invitations(request: Request) -> dict[str, Any]:
    settings, db, _, _ = _deps(request)
    items = db.list_invitations(smartmocksy_base_url=settings.smartmocksy_base_url)
    return {"data": items, "total": len(items)}


@router.get("/invitations/{invitation_id}")
async def get_invitation(
    invitation_id: str,
    request: Request,
    sync: bool = Query(default=False),
) -> Any:
    settings, db, client, broadcaster = _deps(request)
    if sync:
        try:
            upstream = await client.get_invitation(invitation_id)
        except SmartMocksyAPIError as exc:
            return _error_response(exc)
        updated = db.apply_sync_payload(
            invitation_id,
            upstream,
            smartmocksy_base_url=settings.smartmocksy_base_url,
        )
        broadcaster.publish(
            "invitation_updated",
            {"invitation_id": invitation_id, "status": updated["status"], "source": "sync"},
        )
        return {"invitation": updated, "raw": upstream}

    record = db.get_invitation(
        invitation_id,
        smartmocksy_base_url=settings.smartmocksy_base_url,
    )
    if record is None:
        return JSONResponse(
            status_code=404,
            content={"error": f"Invitation {invitation_id} not found in local POC DB"},
        )
    return {"invitation": record}


@router.post("/invitations/{invitation_id}/sync")
async def sync_invitation(invitation_id: str, request: Request) -> Any:
    settings, db, client, broadcaster = _deps(request)
    try:
        upstream = await client.get_invitation(invitation_id)
    except SmartMocksyAPIError as exc:
        return _error_response(exc)

    updated = db.apply_sync_payload(
        invitation_id,
        upstream,
        smartmocksy_base_url=settings.smartmocksy_base_url,
    )
    broadcaster.publish(
        "invitation_updated",
        {"invitation_id": invitation_id, "status": updated["status"], "source": "sync"},
    )
    return {"invitation": updated, "raw": upstream}


@router.post("/invitations/{invitation_id}/cancel")
async def cancel_invitation(invitation_id: str, request: Request) -> Any:
    settings, db, client, broadcaster = _deps(request)
    try:
        upstream = await client.cancel_invitation(invitation_id)
    except SmartMocksyAPIError as exc:
        return _error_response(exc)

    updated = db.mark_cancelled(
        invitation_id,
        upstream,
        smartmocksy_base_url=settings.smartmocksy_base_url,
    )
    broadcaster.publish(
        "invitation_updated",
        {"invitation_id": invitation_id, "status": "cancelled", "source": "cancel"},
    )
    return {
        **upstream,
        "invitation": updated,
    }


@router.get("/invitations/{invitation_id}/report")
async def get_invitation_report(
    invitation_id: str,
    request: Request,
    format: str | None = Query(default=None),
) -> Any:
    _, _, client, _ = _deps(request)
    report_format = "json" if (format or "").strip().lower() == "json" else None

    try:
        report = await client.get_report(invitation_id, report_format=report_format)
    except SmartMocksyAPIError as exc:
        return _error_response(exc)

    if report_format == "json":
        return Response(
            content=report.content,
            media_type="application/json",
        )

    disposition = (
        report.content_disposition
        or f'attachment; filename="{invitation_id}-report.pdf"'
    )
    return Response(
        content=report.content,
        media_type=report.content_type or "application/pdf",
        headers={"Content-Disposition": disposition},
    )


@router.get("/webhooks")
async def list_webhooks(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    _, db, _, _ = _deps(request)
    deliveries = db.list_webhook_deliveries(limit=limit)
    verified = db.list_verified_webhook_events()
    return {
        "data": deliveries,
        "total": len(deliveries),
        "verified_event_count": len(verified),
    }


@router.get("/events")
async def sse_events(request: Request) -> StreamingResponse:
    _, _, _, broadcaster = _deps(request)

    async def event_stream():
        yield ": connected\n\n"
        async with broadcaster.subscribe() as queue:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield message
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
