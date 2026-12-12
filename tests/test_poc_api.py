"""Tests for POC backend proxy routes, idempotency, sync, cancel, reports, key rotation, and secret safety."""

from __future__ import annotations

from tests.conftest import TEST_API_KEY, TEST_ROTATED_API_KEY, TEST_WEBHOOK_SECRET


def test_assessments_proxy_and_suspension_and_key_rotation(poc_env):
    client, mock_sm, _, env_file = poc_env

    # Normal load
    r_ok = client.get("/api/poc/assessments")
    assert r_ok.status_code == 200
    data = r_ok.json()["data"]
    assert len(data) == 1
    assert data[0]["id"] == "asm_12"
    assert data[0]["coding_enabled"] is True

    # Scenario #10: Company suspended -> immediate 403
    mock_sm.suspended = True
    r_susp = client.get("/api/poc/assessments")
    assert r_susp.status_code == 403
    assert "suspended" in r_susp.json()["error"].lower()

    # Reactivate company -> works again
    mock_sm.suspended = False
    assert client.get("/api/poc/assessments").status_code == 200

    # Scenario #10: Key rotation -> add Key #2, update .env, reload, revoke Key #1
    mock_sm.valid_keys.add(TEST_ROTATED_API_KEY)
    mock_sm.valid_keys.discard(TEST_API_KEY)

    # Before reload, old key returns 401
    assert client.get("/api/poc/assessments").status_code == 401

    # Write rotated key to .env and trigger backend reload
    env_file.write_text(
        "\n".join(
            [
                "PORT=4000",
                "POC_BASE_URL=http://localhost:4000",
                "SMARTMOCKSY_BASE_URL=http://localhost:8000",
                f"SMARTMOCKSY_API_KEY={TEST_ROTATED_API_KEY}",
                f"SMARTMOCKSY_WEBHOOK_SECRET={TEST_WEBHOOK_SECRET}",
            ]
        ),
        encoding="utf-8",
    )
    r_reload = client.post("/api/poc/config/reload")
    assert r_reload.status_code == 200
    assert r_reload.json()["api_key_configured"] is True

    # Rotated key succeeds immediately
    assert client.get("/api/poc/assessments").status_code == 200


def test_create_invitation_and_idempotent_retry(poc_env):
    client, _, _, _ = poc_env
    payload = {
        "assessment_id": "asm_12",
        "assessment_title": "Senior Frontend Engineer – Q4",
        "candidate_name": "Priya Sharma",
        "candidate_email": "priya@example.com",
        "external_ref_id": "CAND-1001",
        "metadata": {"job_req_id": "REQ-2026-FE"},
        "expiry_hours": 48,
        "send_email": False,
        "return_url": "http://localhost:4000/thanks?ref=CAND-1001",
    }

    r1 = client.post("/api/poc/invitations", json=payload)
    assert r1.status_code == 201
    b1 = r1.json()
    assert b1["invitation_id"] == "inv_412"
    assert b1["idempotency_key"]
    assert b1["idempotent_replayed"] is False

    # Re-send exact same Idempotency-Key
    r2 = client.post(
        "/api/poc/invitations",
        json={**payload, "idempotency_key": b1["idempotency_key"]},
    )
    assert r2.status_code == 201
    b2 = r2.json()
    assert b2["invitation_id"] == b1["invitation_id"]
    assert b2["idempotent_replayed"] is True
    assert b2["reused"] is True

    # Ensure no duplicate row created in SQLite
    all_invs = client.get("/api/poc/invitations").json()["data"]
    assert len(all_invs) == 1
    assert all_invs[0]["invitation_id"] == "inv_412"
    assert all_invs[0]["metadata"] == {"job_req_id": "REQ-2026-FE"}


def test_sync_cancel_and_dual_reports(poc_env):
    client, mock_sm, _, _ = poc_env

    # Create invitation
    inv_id = client.post(
        "/api/poc/invitations",
        json={
            "assessment_id": "asm_12",
            "candidate_name": "Rahul Verma",
            "candidate_email": "rahul@example.com",
            "external_ref_id": "CAND-1002",
            "send_email": False,
        },
    ).json()["invitation_id"]

    # Simulate SmartMocksy completing the interview without webhook delivery
    mock_sm.invitations[inv_id].update(
        {
            "status": "completed",
            "evaluation_ready": True,
            "scores": {
                "scoring_version": 2,
                "general": {"score": 91.0, "status": "completed", "band": "Strong"},
                "coding": None,
            },
            "proctoring": {
                "integrity_level": "high",
                "total_violations": 0,
                "identity_verified": True,
                "name_match": True,
            },
            "report": {
                "api_url": f"/api/v1/invitations/{inv_id}/report",
                "download_url": f"/api/v1/reports/download/{inv_id}?exp=999&sig=xyz",
            },
        }
    )

    # Sync Status pulls latest scores & resolves relative download URL
    r_sync = client.post(f"/api/poc/invitations/{inv_id}/sync")
    assert r_sync.status_code == 200
    synced = r_sync.json()["invitation"]
    assert synced["status"] == "completed"
    assert synced["evaluation_ready"] is True
    assert synced["scores"]["general"]["score"] == 91.0
    assert synced["report"]["download_url"].startswith("http://localhost:8000/api/v1/reports/download/")

    # PDF API Pull
    r_pdf = client.get(f"/api/poc/invitations/{inv_id}/report")
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"].startswith("application/pdf")
    assert r_pdf.content.startswith(b"%PDF-1.4")

    # JSON Scorecard
    r_json = client.get(f"/api/poc/invitations/{inv_id}/report?format=json")
    assert r_json.status_code == 200
    scorecard = r_json.json()
    assert scorecard["scores"]["general"]["score"] == 84.5
    assert scorecard["scores"]["top_strengths"]

    # Cancel a second unstarted invitation & verify credit_released
    inv2_id = client.post(
        "/api/poc/invitations",
        json={
            "assessment_id": "asm_12",
            "candidate_email": "cancelme@example.com",
            "external_ref_id": "CAND-1003",
            "send_email": False,
        },
    ).json()["invitation_id"]

    r_cancel = client.post(f"/api/poc/invitations/{inv2_id}/cancel")
    assert r_cancel.status_code == 200
    body = r_cancel.json()
    assert body["status"] == "cancelled"
    assert body["credit_released"] is True
    assert body["credit_state"] == "refunded"
    assert body["invitation"]["status"] == "cancelled"
    assert body["invitation"]["credit_released"] is True


def test_secrets_never_exposed_to_browser(poc_env):
    client, _, _, _ = poc_env
    endpoints = [
        "/api/poc/config",
        "/",
        "/thanks",
        "/static/app.js",
        "/static/index.html",
    ]
    for ep in endpoints:
        resp = client.get(ep)
        assert resp.status_code == 200
        assert TEST_API_KEY not in resp.text
        assert TEST_WEBHOOK_SECRET not in resp.text
