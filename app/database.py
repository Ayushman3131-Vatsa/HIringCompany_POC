"""SQLite persistence layer for the Hiring Company ATS POC."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_STATUS_RANK = {
    "sent": 1,
    "started": 2,
    "completed": 3,
    "expired": 3,
    "cancelled": 3,
}

_EVENT_TO_STATUS = {
    "invitation.sent": "sent",
    "assessment.started": "started",
    "assessment.completed": "completed",
    "assessment.expired": "expired",
    "invitation.cancelled": "cancelled",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _dump_json(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _load_json(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _resolve_url(url: str | None, base_url: str) -> str | None:
    if not url:
        return None
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if url.startswith("/"):
        return f"{base_url.rstrip('/')}{url}"
    return url


def _has_scores(scores: Any) -> bool:
    if not isinstance(scores, dict):
        return False
    return bool(scores.get("general") or scores.get("coding"))


class POCDatabase:
    """Thin SQLite repository managing invitations, verified webhook events, and delivery logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS poc_invitations (
                    invitation_id TEXT PRIMARY KEY,
                    assessment_id TEXT,
                    assessment_title TEXT,
                    candidate_name TEXT,
                    candidate_email TEXT,
                    external_ref_id TEXT,
                    metadata_json TEXT,
                    invite_url TEXT,
                    status TEXT NOT NULL DEFAULT 'sent',
                    scores_json TEXT,
                    proctoring_json TEXT,
                    report_json TEXT,
                    idempotency_key TEXT,
                    expires_at TEXT,
                    session_id TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    cancelled_at TEXT,
                    duration_minutes INTEGER,
                    evaluation_ready INTEGER NOT NULL DEFAULT 0,
                    credit_state TEXT,
                    credit_released INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS poc_webhook_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    invitation_id TEXT,
                    signature_valid INTEGER NOT NULL,
                    raw_payload TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS poc_webhook_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT,
                    event_type TEXT,
                    invitation_id TEXT,
                    signature_valid INTEGER NOT NULL,
                    is_duplicate INTEGER NOT NULL DEFAULT 0,
                    http_status INTEGER NOT NULL,
                    error_reason TEXT,
                    raw_payload TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_poc_invitations_created
                    ON poc_invitations (created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_poc_webhook_deliveries_received
                    ON poc_webhook_deliveries (id DESC);
                """
            )

    def serialize_invitation(
        self,
        row: sqlite3.Row,
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any]:
        report = _load_json(row["report_json"])
        if isinstance(report, dict) and smartmocksy_base_url:
            report = dict(report)
            if report.get("download_url"):
                report["download_url"] = _resolve_url(report["download_url"], smartmocksy_base_url)
            if report.get("api_url"):
                report["api_url"] = _resolve_url(report["api_url"], smartmocksy_base_url)

        scores = _load_json(row["scores_json"])
        proctoring = _load_json(row["proctoring_json"])
        metadata = _load_json(row["metadata_json"]) or {}
        credit_released = (
            None if row["credit_released"] is None else bool(row["credit_released"])
        )

        return {
            "invitation_id": row["invitation_id"],
            "assessment_id": row["assessment_id"],
            "assessment_title": row["assessment_title"],
            "candidate_name": row["candidate_name"],
            "candidate_email": row["candidate_email"],
            "external_ref_id": row["external_ref_id"],
            "metadata": metadata,
            "invite_url": row["invite_url"],
            "status": row["status"],
            "scores": scores,
            "proctoring": proctoring,
            "report": report,
            "idempotency_key": row["idempotency_key"],
            "expires_at": row["expires_at"],
            "session_id": row["session_id"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "cancelled_at": row["cancelled_at"],
            "duration_minutes": row["duration_minutes"],
            "evaluation_ready": bool(row["evaluation_ready"]),
            "credit_state": row["credit_state"],
            "credit_released": credit_released,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def upsert_invitation(
        self,
        *,
        invitation_id: str,
        assessment_id: str | None = None,
        assessment_title: str | None = None,
        candidate_name: str | None = None,
        candidate_email: str | None = None,
        external_ref_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        invite_url: str | None = None,
        status: str = "sent",
        idempotency_key: str | None = None,
        expires_at: str | None = None,
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO poc_invitations (
                        invitation_id, assessment_id, assessment_title,
                        candidate_name, candidate_email, external_ref_id,
                        metadata_json, invite_url, status,
                        idempotency_key, expires_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        invitation_id,
                        assessment_id,
                        assessment_title,
                        candidate_name,
                        candidate_email,
                        external_ref_id,
                        _dump_json(metadata),
                        invite_url,
                        status or "sent",
                        idempotency_key,
                        expires_at,
                        now,
                        now,
                    ),
                )
            else:
                # Preserve existing higher lifecycle status and webhook-populated scores/reports
                current_status = existing["status"] or "sent"
                next_status = current_status
                if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(current_status, 0):
                    next_status = status

                conn.execute(
                    """
                    UPDATE poc_invitations
                    SET assessment_id = COALESCE(?, assessment_id),
                        assessment_title = COALESCE(?, assessment_title),
                        candidate_name = COALESCE(?, candidate_name),
                        candidate_email = COALESCE(?, candidate_email),
                        external_ref_id = COALESCE(?, external_ref_id),
                        metadata_json = COALESCE(?, metadata_json),
                        invite_url = COALESCE(?, invite_url),
                        status = ?,
                        idempotency_key = COALESCE(?, idempotency_key),
                        expires_at = COALESCE(?, expires_at),
                        updated_at = ?
                    WHERE invitation_id = ?
                    """,
                    (
                        assessment_id,
                        assessment_title,
                        candidate_name,
                        candidate_email,
                        external_ref_id,
                        _dump_json(metadata) if metadata is not None else None,
                        invite_url,
                        next_status,
                        idempotency_key,
                        expires_at,
                        now,
                        invitation_id,
                    ),
                )

            row = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()
            assert row is not None
            return self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)

    def list_invitations(self, smartmocksy_base_url: str = "") -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM poc_invitations ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        return [
            self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)
            for row in rows
        ]

    def get_invitation(
        self,
        invitation_id: str,
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()
        if row is None:
            return None
        return self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)

    def apply_sync_payload(
        self,
        invitation_id: str,
        payload: dict[str, Any],
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any]:
        """Apply data returned by `GET /api/v1/invitations/{id}` into local SQLite."""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        now = utc_now_iso()

        status = data.get("status")
        scores = data.get("scores")
        proctoring = data.get("proctoring")
        report = data.get("report")
        metadata = data.get("metadata")
        credit_released = data.get("credit_released")
        evaluation_ready_raw = data.get("evaluation_ready")
        if evaluation_ready_raw is None:
            evaluation_ready = 1 if (_has_scores(scores) or status == "completed") else None
        else:
            evaluation_ready = 1 if bool(evaluation_ready_raw) else 0

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO poc_invitations (
                        invitation_id, assessment_id, assessment_title,
                        candidate_name, candidate_email, external_ref_id,
                        metadata_json, invite_url, status,
                        scores_json, proctoring_json, report_json,
                        expires_at, session_id, started_at, completed_at,
                        cancelled_at, duration_minutes, evaluation_ready,
                        credit_state, credit_released, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        invitation_id,
                        data.get("assessment_id"),
                        data.get("assessment_title"),
                        data.get("candidate_name"),
                        data.get("candidate_email"),
                        data.get("external_ref_id"),
                        _dump_json(metadata),
                        data.get("invite_url"),
                        status or "sent",
                        _dump_json(scores),
                        _dump_json(proctoring),
                        _dump_json(report),
                        data.get("expires_at"),
                        data.get("session_id"),
                        data.get("started_at"),
                        data.get("completed_at"),
                        data.get("cancelled_at"),
                        data.get("duration_minutes"),
                        evaluation_ready or 0,
                        data.get("credit_state"),
                        None if credit_released is None else (1 if credit_released else 0),
                        data.get("created_at") or now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE poc_invitations
                    SET assessment_id = COALESCE(?, assessment_id),
                        assessment_title = COALESCE(?, assessment_title),
                        candidate_name = COALESCE(?, candidate_name),
                        candidate_email = COALESCE(?, candidate_email),
                        external_ref_id = COALESCE(?, external_ref_id),
                        metadata_json = COALESCE(?, metadata_json),
                        invite_url = COALESCE(?, invite_url),
                        status = COALESCE(?, status),
                        scores_json = COALESCE(?, scores_json),
                        proctoring_json = COALESCE(?, proctoring_json),
                        report_json = COALESCE(?, report_json),
                        expires_at = COALESCE(?, expires_at),
                        session_id = COALESCE(?, session_id),
                        started_at = COALESCE(?, started_at),
                        completed_at = COALESCE(?, completed_at),
                        cancelled_at = COALESCE(?, cancelled_at),
                        duration_minutes = COALESCE(?, duration_minutes),
                        evaluation_ready = COALESCE(?, evaluation_ready),
                        credit_state = COALESCE(?, credit_state),
                        credit_released = COALESCE(?, credit_released),
                        updated_at = ?
                    WHERE invitation_id = ?
                    """,
                    (
                        data.get("assessment_id"),
                        data.get("assessment_title"),
                        data.get("candidate_name"),
                        data.get("candidate_email"),
                        data.get("external_ref_id"),
                        _dump_json(metadata) if metadata is not None else None,
                        data.get("invite_url"),
                        status,
                        _dump_json(scores) if scores is not None else None,
                        _dump_json(proctoring) if proctoring is not None else None,
                        _dump_json(report) if report is not None else None,
                        data.get("expires_at"),
                        data.get("session_id"),
                        data.get("started_at"),
                        data.get("completed_at"),
                        data.get("cancelled_at"),
                        data.get("duration_minutes"),
                        evaluation_ready,
                        data.get("credit_state"),
                        None if credit_released is None else (1 if credit_released else 0),
                        now,
                        invitation_id,
                    ),
                )

            row = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()
            assert row is not None
            return self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)

    def mark_cancelled(
        self,
        invitation_id: str,
        payload: dict[str, Any],
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        credit_released = payload.get("credit_released")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE poc_invitations
                SET status = 'cancelled',
                    cancelled_at = COALESCE(?, cancelled_at, ?),
                    credit_state = COALESCE(?, credit_state),
                    credit_released = COALESCE(?, credit_released),
                    updated_at = ?
                WHERE invitation_id = ?
                """,
                (
                    payload.get("cancelled_at"),
                    now,
                    payload.get("credit_state"),
                    None if credit_released is None else (1 if credit_released else 0),
                    now,
                    invitation_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()
        if row is None:
            return None
        return self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)

    def record_verified_webhook_event(
        self,
        *,
        event_id: str,
        event_type: str,
        invitation_id: str | None,
        raw_payload: str,
    ) -> tuple[bool, str]:
        """Atomically record a verified event in `poc_webhook_events`.

        Returns `(is_duplicate, received_at)`.
        """
        received_at = utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO poc_webhook_events (
                    event_id, event_type, invitation_id,
                    signature_valid, raw_payload, received_at
                ) VALUES (?, ?, ?, 1, ?, ?)
                """,
                (event_id, event_type, invitation_id, raw_payload, received_at),
            )
            is_duplicate = cursor.rowcount == 0
        return is_duplicate, received_at

    def apply_webhook_to_invitation(
        self,
        *,
        event_type: str,
        data: dict[str, Any],
        smartmocksy_base_url: str = "",
    ) -> dict[str, Any] | None:
        """Apply a verified, non-duplicate webhook event's payload to `poc_invitations`."""
        invitation_id = data.get("invitation_id")
        if not invitation_id or event_type == "webhook.test":
            return None

        inferred_status = data.get("status") or _EVENT_TO_STATUS.get(event_type)
        scores = data.get("scores")
        proctoring = data.get("proctoring")
        report = data.get("report")
        metadata = data.get("metadata")
        credit_released = data.get("credit_released")
        evaluation_ready: int | None = None
        if event_type == "assessment.completed" or _has_scores(scores):
            evaluation_ready = 1
        elif data.get("evaluation_ready") is not None:
            evaluation_ready = 1 if bool(data["evaluation_ready"]) else 0

        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO poc_invitations (
                        invitation_id, assessment_id, assessment_title,
                        candidate_name, candidate_email, external_ref_id,
                        metadata_json, invite_url, status,
                        scores_json, proctoring_json, report_json,
                        expires_at, session_id, started_at, completed_at,
                        cancelled_at, duration_minutes, evaluation_ready,
                        credit_state, credit_released, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        invitation_id,
                        data.get("assessment_id"),
                        data.get("assessment_title"),
                        data.get("candidate_name"),
                        data.get("candidate_email"),
                        data.get("external_ref_id"),
                        _dump_json(metadata),
                        data.get("invite_url"),
                        inferred_status or "sent",
                        _dump_json(scores),
                        _dump_json(proctoring),
                        _dump_json(report),
                        data.get("expires_at"),
                        data.get("session_id"),
                        data.get("started_at"),
                        data.get("completed_at"),
                        data.get("cancelled_at"),
                        data.get("duration_minutes"),
                        evaluation_ready or 0,
                        data.get("credit_state"),
                        None if credit_released is None else (1 if credit_released else 0),
                        now,
                        now,
                    ),
                )
            else:
                current_status = existing["status"] or "sent"
                next_status = current_status
                if inferred_status:
                    cur_rank = _STATUS_RANK.get(current_status, 0)
                    new_rank = _STATUS_RANK.get(inferred_status, 0)
                    if new_rank > cur_rank or (new_rank == cur_rank and inferred_status == current_status):
                        next_status = inferred_status
                    elif current_status not in _STATUS_RANK:
                        next_status = inferred_status

                conn.execute(
                    """
                    UPDATE poc_invitations
                    SET assessment_id = COALESCE(?, assessment_id),
                        assessment_title = COALESCE(?, assessment_title),
                        candidate_name = COALESCE(?, candidate_name),
                        candidate_email = COALESCE(?, candidate_email),
                        external_ref_id = COALESCE(?, external_ref_id),
                        metadata_json = COALESCE(?, metadata_json),
                        invite_url = COALESCE(?, invite_url),
                        status = ?,
                        scores_json = COALESCE(?, scores_json),
                        proctoring_json = COALESCE(?, proctoring_json),
                        report_json = COALESCE(?, report_json),
                        expires_at = COALESCE(?, expires_at),
                        session_id = COALESCE(?, session_id),
                        started_at = COALESCE(?, started_at),
                        completed_at = COALESCE(?, completed_at),
                        cancelled_at = COALESCE(?, cancelled_at),
                        duration_minutes = COALESCE(?, duration_minutes),
                        evaluation_ready = CASE
                            WHEN ? IS NOT NULL THEN ?
                            ELSE evaluation_ready
                        END,
                        credit_state = COALESCE(?, credit_state),
                        credit_released = COALESCE(?, credit_released),
                        updated_at = ?
                    WHERE invitation_id = ?
                    """,
                    (
                        data.get("assessment_id"),
                        data.get("assessment_title"),
                        data.get("candidate_name"),
                        data.get("candidate_email"),
                        data.get("external_ref_id"),
                        _dump_json(metadata) if metadata is not None else None,
                        data.get("invite_url"),
                        next_status,
                        _dump_json(scores) if scores is not None else None,
                        _dump_json(proctoring) if proctoring is not None else None,
                        _dump_json(report) if report is not None else None,
                        data.get("expires_at"),
                        data.get("session_id"),
                        data.get("started_at"),
                        data.get("completed_at"),
                        data.get("cancelled_at"),
                        data.get("duration_minutes"),
                        evaluation_ready,
                        evaluation_ready,
                        data.get("credit_state"),
                        None if credit_released is None else (1 if credit_released else 0),
                        now,
                        invitation_id,
                    ),
                )

            row = conn.execute(
                "SELECT * FROM poc_invitations WHERE invitation_id = ?",
                (invitation_id,),
            ).fetchone()
            assert row is not None
            return self.serialize_invitation(row, smartmocksy_base_url=smartmocksy_base_url)

    def log_webhook_delivery(
        self,
        *,
        event_id: str | None,
        event_type: str | None,
        invitation_id: str | None,
        signature_valid: bool,
        is_duplicate: bool,
        http_status: int,
        error_reason: str | None,
        raw_payload: str,
        received_at: str | None = None,
    ) -> dict[str, Any]:
        ts = received_at or utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO poc_webhook_deliveries (
                    event_id, event_type, invitation_id,
                    signature_valid, is_duplicate, http_status,
                    error_reason, raw_payload, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    event_type,
                    invitation_id,
                    1 if signature_valid else 0,
                    1 if is_duplicate else 0,
                    http_status,
                    error_reason,
                    raw_payload,
                    ts,
                ),
            )
            delivery_id = cursor.lastrowid
        return {
            "id": delivery_id,
            "event_id": event_id,
            "event_type": event_type,
            "invitation_id": invitation_id,
            "signature_valid": signature_valid,
            "is_duplicate": is_duplicate,
            "http_status": http_status,
            "error_reason": error_reason,
            "raw_payload": raw_payload,
            "received_at": ts,
        }

    def list_webhook_deliveries(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM poc_webhook_deliveries
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "event_id": row["event_id"],
                "event_type": row["event_type"],
                "invitation_id": row["invitation_id"],
                "signature_valid": bool(row["signature_valid"]),
                "is_duplicate": bool(row["is_duplicate"]),
                "http_status": row["http_status"],
                "error_reason": row["error_reason"],
                "raw_payload": row["raw_payload"],
                "received_at": row["received_at"],
            }
            for row in rows
        ]

    def list_verified_webhook_events(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM poc_webhook_events ORDER BY received_at DESC"
            ).fetchall()
        return [
            {
                "event_id": row["event_id"],
                "event_type": row["event_type"],
                "invitation_id": row["invitation_id"],
                "signature_valid": bool(row["signature_valid"]),
                "raw_payload": row["raw_payload"],
                "received_at": row["received_at"],
            }
            for row in rows
        ]
