"""Async HTTP client wrapping SmartMocksy's B2B External API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings


class SmartMocksyAPIError(Exception):
    """Represents an upstream HTTP or network failure from SmartMocksy."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        payload: Any = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.payload = payload


@dataclass(frozen=True)
class ReportResponse:
    content: bytes
    content_type: str
    content_disposition: str | None


def _extract_error(response: httpx.Response) -> tuple[str, Any]:
    try:
        body = response.json()
    except ValueError:
        text = response.text.strip()
        return text or f"SmartMocksy returned HTTP {response.status_code}", None

    if isinstance(body, dict):
        for key in ("detail", "message", "error"):
            if body.get(key):
                val = body[key]
                return (val if isinstance(val, str) else str(val)), body
    return f"SmartMocksy returned HTTP {response.status_code}", body


class SmartMocksyClient:
    """Backend-only client attaching Authorization: Bearer {SMARTMOCKSY_API_KEY}."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.timeout = timeout

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.settings.smartmocksy_api_key}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _url(self, path: str) -> str:
        return f"{self.settings.smartmocksy_base_url.rstrip('/')}{path}"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url = self._url(path)
        headers = self._headers(extra_headers)
        try:
            async with httpx.AsyncClient(
                transport=self.transport,
                timeout=self.timeout,
            ) as client:
                response = await client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
        except httpx.TimeoutException as exc:
            raise SmartMocksyAPIError(
                504,
                f"Timed out contacting SmartMocksy at {url}: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise SmartMocksyAPIError(
                502,
                f"Unable to reach SmartMocksy at {url}: {exc}",
            ) from exc

        if response.status_code >= 400:
            detail, payload = _extract_error(response)
            raise SmartMocksyAPIError(response.status_code, detail, payload=payload)

        return response

    async def list_assessments(self, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        response = await self._request(
            "GET",
            "/api/v1/assessments",
            params={"limit": limit, "offset": offset},
        )
        return response.json()

    async def create_invitation(
        self,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        response = await self._request(
            "POST",
            "/api/v1/invitations",
            json_body=payload,
            extra_headers={
                "Idempotency-Key": idempotency_key,
                "Content-Type": "application/json",
            },
        )
        replayed_header = response.headers.get("Idempotent-Replayed")
        return {
            "data": response.json(),
            "status_code": response.status_code,
            "idempotent_replayed": (replayed_header or "").strip().lower() == "true",
            "idempotent_replayed_header": replayed_header,
        }

    async def get_invitation(self, invitation_id: str) -> dict[str, Any]:
        response = await self._request("GET", f"/api/v1/invitations/{invitation_id}")
        return response.json()

    async def cancel_invitation(self, invitation_id: str) -> dict[str, Any]:
        response = await self._request("POST", f"/api/v1/invitations/{invitation_id}/cancel")
        return response.json()

    async def get_report(
        self,
        invitation_id: str,
        report_format: str | None = None,
    ) -> ReportResponse:
        params: dict[str, Any] = {}
        extra_headers: dict[str, str] = {}
        if report_format == "json":
            params["format"] = "json"
            extra_headers["Accept"] = "application/json"
        else:
            extra_headers["Accept"] = "application/pdf"

        response = await self._request(
            "GET",
            f"/api/v1/invitations/{invitation_id}/report",
            params=params or None,
            extra_headers=extra_headers,
        )
        content_type = response.headers.get(
            "Content-Type",
            "application/json" if report_format == "json" else "application/pdf",
        )
        return ReportResponse(
            content=response.content,
            content_type=content_type,
            content_disposition=response.headers.get("Content-Disposition"),
        )
