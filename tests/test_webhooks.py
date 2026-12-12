"""Tests for HMAC-SHA256 verification, replay window, deduplication, and webhook lifecycle updates."""

from __future__ import annotations

import json
import time
from typing import Any

from app.security import build_smartmocksy_signature
from tests.conftest import TEST_WEBHOOK_SECRET


def _post_signed_webhook(
    client,
    payload: dict[str, Any],
    *,
    secret: str = TEST_WEBHOOK_SECRET,
    timestamp: int | None = None,
    raw_bytes: bytes | None = None,
    signature_override: str | None = None,
    include_signature: bool = True,
):
    body = raw_bytes if raw_bytes is not None else json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-SmartMocksy-Event-ID": payload["event_id"],
        "X-SmartMocksy-Event-Type": payload["event_type"],
    }
    if include_signature:
        headers["X-SmartMocksy-Signature"] = (
            signature_override
            if signature_override is not None
            else build_smartmocksy_signature(body, secret, timestamp=timestamp)
        )
    return client.post("/webhooks/smartmocksy", content=body, headers=headers)


def test_webhook_test_ping_valid_and_logged(poc_env):
    client, _, _, _ = poc_env
    payload = {
        "event_id": "evt_test_ping_001",
        "event_type": "webhook.test",
        "occurred_at": "2026-12-12T12:00:00Z",
        "data": {"message": "ping"},
    }
    resp = _post_signed_webhook(client, payload)
    assert resp.status_code == 200
    assert resp.json()["received"] is True
    assert resp.json()["duplicate"] is False

    logs = client.get("/api/poc/webhooks").json()["data"]
    assert len(logs) == 1
    assert logs[0]["event_id"] == "evt_test_ping_001"
    assert logs[0]["event_type"] == "webhook.test"
    assert logs[0]["signature_valid"] is True
    assert logs[0]["is_duplicate"] is False
    assert logs[0]["http_status"] == 200


def test_webhook_uses_raw_body_bytes_not_reserialized_json(poc_env):
    client, _, _, _ = poc_env
    # Deliberately non-canonical formatting (extra spaces, unsorted keys)
    raw = b'{\n  "event_type" : "webhook.test",\n  "event_id" : "evt_raw_001",\n  "data": { "b": 2, "a": 1 }\n}'
    resp = _post_signed_webhook(
        client,
        {"event_id": "evt_raw_001", "event_type": "webhook.test"},
        raw_bytes=raw,
    )
    assert resp.status_code == 200
    assert resp.json()["received"] is True


def test_webhook_rejects_invalid_signature_and_allows_later_valid_replay(poc_env):
    client, _, _, _ = poc_env
    payload = {
        "event_id": "evt_bad_then_good_001",
        "event_type": "assessment.started",
        "occurred_at": "2026-12-12T12:05:00Z",
        "data": {
            "invitation_id": "inv_900",
            "candidate_email": "alice@example.com",
            "status": "started",
        },
    }

    bad_resp = _post_signed_webhook(client, payload, secret="whsec_wrong_secret")
    assert bad_resp.status_code == 401

    # Failed 401 must NOT create or mutate invitations
    assert client.get("/api/poc/invitations").json()["data"] == []

    # Replaying the exact same event_id with the valid secret must still process!
    good_resp = _post_signed_webhook(client, payload, secret=TEST_WEBHOOK_SECRET)
    assert good_resp.status_code == 200
    assert good_resp.json()["duplicate"] is False

    inv = client.get("/api/poc/invitations/inv_900").json()["invitation"]
    assert inv["status"] == "started"

    logs = client.get("/api/poc/webhooks").json()["data"]
    assert len(logs) == 2
    assert logs[0]["signature_valid"] is True
    assert logs[0]["http_status"] == 200
    assert logs[1]["signature_valid"] is False
    assert logs[1]["http_status"] == 401


def test_webhook_rejects_missing_header_tampered_body_and_replay_window(poc_env):
    client, _, _, _ = poc_env
    payload = {
        "event_id": "evt_sec_001",
        "event_type": "webhook.test",
        "data": {"ok": True},
    }

    # Missing signature header
    r_missing = _post_signed_webhook(client, payload, include_signature=False)
    assert r_missing.status_code == 401

    # Expired timestamp (> 300s old)
    r_expired = _post_signed_webhook(client, payload, timestamp=int(time.time()) - 301)
    assert r_expired.status_code == 401

    # Future timestamp (> 300s ahead)
    r_future = _post_signed_webhook(client, payload, timestamp=int(time.time()) + 301)
    assert r_future.status_code == 401

    # Tampered body after signing
    original_bytes = json.dumps(payload).encode("utf-8")
    valid_sig = build_smartmocksy_signature(original_bytes, TEST_WEBHOOK_SECRET)
    tampered_bytes = json.dumps({**payload, "data": {"ok": False}}).encode("utf-8")
    r_tampered = _post_signed_webhook(
        client,
        payload,
        raw_bytes=tampered_bytes,
        signature_override=valid_sig,
    )
    assert r_tampered.status_code == 401


def test_webhook_lifecycle_deduplication_and_out_of_order_guard(poc_env):
    client, _, _, _ = poc_env

    # Create invitation via POC API first
    created = client.post(
        "/api/poc/invitations",
        json={
            "assessment_id": "asm_12",
            "assessment_title": "Senior Frontend Engineer – Q4",
            "candidate_name": "Priya Sharma",
            "candidate_email": "priya@example.com",
            "external_ref_id": "CAND-1001",
            "metadata": {"job_req_id": "REQ-2026-FE"},
            "send_email": False,
        },
    ).json()
    inv_id = created["invitation_id"]

    # 1. assessment.started
    r_start = _post_signed_webhook(
        client,
        {
            "event_id": "evt_start_1",
            "event_type": "assessment.started",
            "data": {
                "invitation_id": inv_id,
                "status": "started",
                "started_at": "2026-12-12T12:05:00Z",
            },
        },
    )
    assert r_start.status_code == 200
    assert client.get(f"/api/poc/invitations/{inv_id}").json()["invitation"]["status"] == "started"

    # 2. assessment.completed with full two-section scores, proctoring, and report links
    completed_payload = {
        "event_id": "evt_complete_1",
        "event_type": "assessment.completed",
        "occurred_at": "2026-12-12T12:45:10Z",
        "data": {
            "invitation_id": inv_id,
            "assessment_id": "asm_12",
            "assessment_title": "Senior Frontend Engineer – Q4",
            "session_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
            "candidate_email": "priya@example.com",
            "candidate_name": "Priya Sharma",
            "external_ref_id": "CAND-1001",
            "metadata": {"job_req_id": "REQ-2026-FE"},
            "status": "completed",
            "started_at": "2026-12-12T12:05:00Z",
            "completed_at": "2026-12-12T12:42:30Z",
            "duration_minutes": 38,
            "scores": {
                "scoring_version": 2,
                "general": {
                    "score": 84.5,
                    "status": "completed",
                    "band": "Strong",
                    "evaluated_questions": 6,
                    "total_questions": 6,
                },
                "coding": {
                    "score": 78.0,
                    "status": "completed",
                    "band": "Good",
                    "evaluated_questions": 2,
                    "total_questions": 2,
                },
                "incomplete_judgments": False,
                "top_strengths": ["Strong React architecture"],
                "top_improvements": ["Explain trade-offs earlier"],
            },
            "proctoring": {
                "integrity_level": "high",
                "total_violations": 0,
                "identity_verified": True,
                "name_match": True,
            },
            "report": {
                "api_url": f"http://localhost:8000/api/v1/invitations/{inv_id}/report",
                "download_url": f"http://localhost:8000/api/v1/reports/download/{inv_id}?exp=123&sig=abc",
                "download_url_expires_at": "2026-12-13T12:45:10Z",
                "dashboard_url": "http://localhost:5173/recruiter/sessions/9b1deb4d",
            },
        },
    }
    r_comp = _post_signed_webhook(client, completed_payload)
    assert r_comp.status_code == 200
    assert r_comp.json()["duplicate"] is False

    inv = client.get(f"/api/poc/invitations/{inv_id}").json()["invitation"]
    assert inv["status"] == "completed"
    assert inv["evaluation_ready"] is True
    assert inv["duration_minutes"] == 38
    assert inv["scores"]["general"]["score"] == 84.5
    assert inv["scores"]["coding"]["band"] == "Good"
    assert inv["proctoring"]["integrity_level"] == "high"
    assert inv["proctoring"]["identity_verified"] is True
    assert "reports/download/" in inv["report"]["download_url"]

    # 3. Duplicate delivery of evt_complete_1 -> 200 OK & ignored
    r_dup = _post_signed_webhook(client, completed_payload)
    assert r_dup.status_code == 200
    assert r_dup.json()["duplicate"] is True

    # 4. Out-of-order late assessment.started must NOT downgrade completed status
    r_late = _post_signed_webhook(
        client,
        {
            "event_id": "evt_late_start_99",
            "event_type": "assessment.started",
            "data": {"invitation_id": inv_id, "status": "started"},
        },
    )
    assert r_late.status_code == 200
    assert client.get(f"/api/poc/invitations/{inv_id}").json()["invitation"]["status"] == "completed"

    # Verify duplicate logged cleanly in inspector
    logs = client.get("/api/poc/webhooks").json()["data"]
    dup_entries = [row for row in logs if row["event_id"] == "evt_complete_1"]
    assert len(dup_entries) == 2
    assert dup_entries[0]["is_duplicate"] is True
    assert dup_entries[1]["is_duplicate"] is False


def test_simulated_500_then_manual_replay_preserves_event_id(poc_env):
    client, _, _, _ = poc_env

    # Enable simulated 500 failure mode (Scenario #9)
    r_on = client.post("/api/poc/webhooks/simulate-failure", json={"enabled": True})
    assert r_on.status_code == 200
    assert r_on.json()["simulate_webhook_500"] is True

    payload = {
        "event_id": "evt_retry_replay_001",
        "event_type": "invitation.sent",
        "data": {
            "invitation_id": "inv_retry_1",
            "candidate_email": "retry@example.com",
            "status": "sent",
        },
    }
    r_fail = _post_signed_webhook(client, payload)
    assert r_fail.status_code == 500
    assert client.get("/api/poc/invitations/inv_retry_1").status_code == 404

    # Disable simulated failure mode and replay exact same event_id
    r_off = client.post("/api/poc/webhooks/simulate-failure", json={"enabled": False})
    assert r_off.status_code == 200

    r_replay = _post_signed_webhook(client, payload)
    assert r_replay.status_code == 200
    assert r_replay.json()["duplicate"] is False
    assert client.get("/api/poc/invitations/inv_retry_1").json()["invitation"]["status"] == "sent"


def test_webhook_expired_and_cancelled_events(poc_env):
    client, _, _, _ = poc_env

    # assessment.expired
    r_exp = _post_signed_webhook(
        client,
        {
            "event_id": "evt_expired_001",
            "event_type": "assessment.expired",
            "data": {
                "invitation_id": "inv_exp_1",
                "candidate_email": "expired@example.com",
                "status": "expired",
            },
        },
    )
    assert r_exp.status_code == 200
    assert client.get("/api/poc/invitations/inv_exp_1").json()["invitation"]["status"] == "expired"

    # invitation.cancelled
    r_can = _post_signed_webhook(
        client,
        {
            "event_id": "evt_cancelled_001",
            "event_type": "invitation.cancelled",
            "data": {
                "invitation_id": "inv_can_1",
                "candidate_email": "cancelled@example.com",
                "status": "cancelled",
                "credit_state": "refunded",
                "credit_released": True,
            },
        },
    )
    assert r_can.status_code == 200
    inv = client.get("/api/poc/invitations/inv_can_1").json()["invitation"]
    assert inv["status"] == "cancelled"
    assert inv["credit_released"] is True
    assert inv["credit_state"] == "refunded"

