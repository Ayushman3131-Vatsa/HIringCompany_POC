"""Smoke tests for HTML views and health endpoint."""

from __future__ import annotations


def test_health_and_pages(poc_env):
    client, _, _, _ = poc_env

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json() == {"status": "ok"}

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Hiring Company Portal (Mini-ATS POC)" in r_home.text
    assert "Test Idempotent Retry" in r_home.text
    assert "Live Webhook Inspector" in r_home.text

    r_thanks = client.get("/thanks?ref=CAND-1001")
    assert r_thanks.status_code == 200
    assert "Welcome back! Your SmartMocksy assessment is submitted." in r_thanks.text
