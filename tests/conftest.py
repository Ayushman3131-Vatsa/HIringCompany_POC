"""Pytest fixtures and mocked SmartMocksy B2B API transport."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

TEST_API_KEY = "sm_live_test_secret_key_99887766"
TEST_ROTATED_API_KEY = "sm_live_rotated_key_55443322"
TEST_WEBHOOK_SECRET = "whsec_test_signing_secret_11223344"


class MockSmartMocksy:
    """Stateful mock simulating SmartMocksy's B2B External API."""

    def __init__(self) -> None:
        self.valid_keys: set[str] = {TEST_API_KEY}
        self.suspended: bool = False
        self.assessments: list[dict[str, Any]] = [
            {
                "id": "asm_12",
                "assessment_id": 12,
                "title": "Senior Frontend Engineer – Q4",
                "role_title": "Senior Frontend Engineer",
                "difficulty": "Medium",
                "question_count": 6,
                "coding_enabled": True,
                "voice_enabled": False,
                "default_expiry_hours": 48,
                "approved_at": "2026-12-12T10:15:00Z",
                "created_at": "2026-12-12T10:00:00Z",
            }
        ]
        self.idempotency_store: dict[str, dict[str, Any]] = {}
        self.invitations: dict[str, dict[str, Any]] = {}
        self.inv_counter: int = 411
        self.requests_seen: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests_seen.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
            }
        )

        auth = request.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
        if token not in self.valid_keys:
            return httpx.Response(
                401,
                json={"detail": "Invalid or revoked API key"},
            )
        if self.suspended:
            return httpx.Response(
                403,
                json={"detail": "Company account is suspended"},
            )

        path = request.url.path

        if request.method == "GET" and path == "/api/v1/assessments":
            return httpx.Response(
                200,
                json={
                    "data": self.assessments,
                    "pagination": {
                        "total": len(self.assessments),
                        "limit": int(request.url.params.get("limit", 50)),
                        "offset": int(request.url.params.get("offset", 0)),
                    },
                },
            )

        if request.method == "POST" and path == "/api/v1/invitations":
            idem_key = request.headers.get("Idempotency-Key")
            body = json.loads(request.content.decode("utf-8"))
            if idem_key and idem_key in self.idempotency_store:
                replayed = dict(self.idempotency_store[idem_key])
                replayed["reused"] = True
                return httpx.Response(
                    201,
                    json=replayed,
                    headers={"Idempotent-Replayed": "true"},
                )

            self.inv_counter += 1
            inv_id = f"inv_{self.inv_counter}"
            record = {
                "invitation_id": inv_id,
                "assessment_id": body["assessment_id"],
                "candidate_email": body["candidate_email"],
                "candidate_name": body.get("candidate_name"),
                "external_ref_id": body.get("external_ref_id"),
                "metadata": body.get("metadata") or {},
                "status": "sent",
                "email_sent": bool(body.get("send_email", False)),
                "invite_url": f"http://localhost:5173/interview/invite/tok_{inv_id}",
                "expires_at": "2026-12-14T12:00:00Z",
                "reused": False,
            }
            self.invitations[inv_id] = record
            if idem_key:
                self.idempotency_store[idem_key] = record
            return httpx.Response(201, json=record)

        if request.method == "GET" and path.startswith("/api/v1/invitations/") and path.endswith("/report"):
            inv_id = path.split("/")[4]
            if request.url.params.get("format") == "json":
                return httpx.Response(
                    200,
                    json={
                        "invitation_id": inv_id,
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
                            "top_strengths": ["Clear architectural reasoning"],
                            "top_improvements": ["Tighten edge-case complexity analysis"],
                        },
                    },
                )
            return httpx.Response(
                200,
                content=b"%PDF-1.4\n%Mock SmartMocksy Report\n%%EOF",
                headers={
                    "Content-Type": "application/pdf",
                    "Content-Disposition": f'attachment; filename="{inv_id}-scorecard.pdf"',
                },
            )

        if request.method == "POST" and path.startswith("/api/v1/invitations/") and path.endswith("/cancel"):
            inv_id = path.split("/")[4]
            if inv_id in self.invitations:
                self.invitations[inv_id]["status"] = "cancelled"
            return httpx.Response(
                200,
                json={
                    "invitation_id": inv_id,
                    "status": "cancelled",
                    "cancelled_at": "2026-12-12T12:15:00Z",
                    "credit_state": "refunded",
                    "credit_released": True,
                },
            )

        if request.method == "GET" and path.startswith("/api/v1/invitations/"):
            inv_id = path.split("/")[4]
            record = self.invitations.get(inv_id)
            if not record:
                return httpx.Response(404, json={"detail": "Invitation not found"})
            return httpx.Response(200, json=record)

        return httpx.Response(404, json={"detail": f"Unhandled route: {request.method} {path}"})


@pytest.fixture
def poc_env(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "PORT=4000",
                "POC_BASE_URL=http://localhost:4000",
                "SMARTMOCKSY_BASE_URL=http://localhost:8000",
                f"SMARTMOCKSY_API_KEY={TEST_API_KEY}",
                f"SMARTMOCKSY_WEBHOOK_SECRET={TEST_WEBHOOK_SECRET}",
            ]
        ),
        encoding="utf-8",
    )

    mock_sm = MockSmartMocksy()
    transport = httpx.MockTransport(mock_sm.handle_request)
    settings = Settings(
        port=4000,
        poc_base_url="http://localhost:4000",
        smartmocksy_base_url="http://localhost:8000",
        smartmocksy_api_key=TEST_API_KEY,
        smartmocksy_webhook_secret=TEST_WEBHOOK_SECRET,
        db_path=tmp_path / "poc_test.db",
        env_path=env_file,
    )
    app = create_app(settings=settings, transport=transport)
    with TestClient(app) as client:
        yield client, mock_sm, settings, env_file
