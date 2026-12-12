# Hiring Company ATS POC (SmartMocksy B2B Integration)

A lightweight, standalone **Hiring Company Portal / Mini-ATS POC** running on `http://localhost:4000` that integrates end-to-end with SmartMocksy's B2B External API and HMAC-SHA256 signed Outbound Webhooks.

## Features

- **Screen 1 — Assign Assessment:** Pulls approved, unarchived SmartMocksy assessments into a dropdown, assigns candidates with UUID `Idempotency-Key`, returns copyable/openable `invite_url`, and includes a one-click **Test Idempotent Retry** verification button.
- **Screen 2 — Assigned Candidates & Live Results:** Tracks candidate lifecycle (`sent` → `started` → `completed` / `expired` / `cancelled`) in real time via Server-Sent Events (SSE), supports manual **Sync Status**, **Cancel Invite** (with `credit_released` feedback), two-section (`General Q&A` + `Coding`) scoring display, proctoring summary, **Download PDF (API Pull)**, **Download PDF (Signed URL)**, and **View JSON Scorecard**.
- **Screen 3 — Live Webhook Inspector & Candidate Return Page:** Real-time reverse-chronological log of every `POST /webhooks/smartmocksy` delivery showing HMAC signature verification (`✅` / `❌`), deduplication (`Processed` / `Ignored`), expandable raw JSON payloads, an optional **Simulate Webhook 500** toggle for testing backoff retry/replay, and the candidate confirmation landing page at `GET /thanks`.
- **Backend-Only Secrets:** `SMARTMOCKSY_API_KEY` and `SMARTMOCKSY_WEBHOOK_SECRET` are loaded strictly on the FastAPI backend and never sent to browser JavaScript.

---

## Quickstart

### 1. Install Dependencies
Using [uv](https://docs.astral.sh/uv/) (recommended):
```powershell
uv sync
```

Or using standard `venv` + `pip`:
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install fastapi "uvicorn[standard]" httpx python-dotenv pytest
```

### 2. Configure `.env`
Edit `.env` in the project root (copied from `.env.example`):
```env
PORT=4000
POC_BASE_URL=http://localhost:4000

SMARTMOCKSY_BASE_URL=http://localhost:8000
SMARTMOCKSY_API_KEY=sm_live_paste_your_key_here
SMARTMOCKSY_WEBHOOK_SECRET=whsec_paste_your_secret_here
```

> **SmartMocksy Local Testing Tip:** In your SmartMocksy backend `.env` (non-production only), set:
> ```env
> WEBHOOK_ALLOW_PRIVATE_NETWORKS=true
> ```
> so SmartMocksy's SSRF guard permits `http://localhost:4000/webhooks/smartmocksy`.

### 3. Run the Server
```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 4000 --reload
```
(Or `uv run python -m app.main`.)

Open `http://localhost:4000` in your browser.
After editing `.env` (for example after generating an API key or rotating keys), click **Reload `.env`** in the top bar—no server restart required.

### 4. Run Automated Tests
```powershell
uv run pytest -v
```

---

## POC Backend API Routes

| POC Endpoint | Calls SmartMocksy Endpoint | Purpose |
|---|---|---|
| `GET /api/poc/config` | Local backend | Safe non-secret connection status & test-mode flag |
| `POST /api/poc/config/reload` | Local backend | Reload `.env` from disk without restarting |
| `GET /api/poc/assessments` | `GET {SM}/api/v1/assessments?limit=100` | Load approved assessments dropdown |
| `POST /api/poc/invitations` | `POST {SM}/api/v1/invitations` | Assign candidate with `Idempotency-Key` & persist locally |
| `GET /api/poc/invitations` | Local SQLite DB | List all saved invitations with live status, scores & reports |
| `POST /api/poc/invitations/{id}/sync` | `GET {SM}/api/v1/invitations/{id}` | Pull latest state/scores/report from SmartMocksy |
| `POST /api/poc/invitations/{id}/cancel` | `POST {SM}/api/v1/invitations/{id}/cancel` | Cancel unstarted invite & display `credit_released` |
| `GET /api/poc/invitations/{id}/report` | `GET {SM}/api/v1/invitations/{id}/report` | Proxy PDF bytes or `?format=json` JSON scorecard |
| `POST /webhooks/smartmocksy` | *(Inbound from SmartMocksy)* | Verify raw-body HMAC-SHA256 + 5m replay window, deduplicate & update DB |
| `GET /api/poc/webhooks` | Local SQLite DB | Reverse-chronological webhook delivery inspector |
| `POST /api/poc/webhooks/simulate-failure` | Local backend | Toggle simulated `500` responses for retry/replay testing |
| `GET /api/poc/events` | Local backend | Server-Sent Events stream for instant UI refreshes |
| `GET /thanks` | Static page | Candidate post-interview confirmation page (`return_url` target) |
