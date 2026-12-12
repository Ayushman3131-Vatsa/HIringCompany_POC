"""Backend configuration loader (secrets remain strictly server-side)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "poc.db"

_API_KEY_PLACEHOLDERS = {
    "",
    "sm_live_paste_your_key_here",
    "your_api_key_here",
}
_WEBHOOK_SECRET_PLACEHOLDERS = {
    "",
    "whsec_paste_your_secret_here",
    "your_webhook_secret_here",
}


def _mask_secret(value: str, placeholders: set[str]) -> tuple[bool, bool, str]:
    """Return (configured, is_placeholder, safe_preview) without exposing secrets."""
    cleaned = (value or "").strip()
    if not cleaned:
        return False, False, "Not set"
    if cleaned in placeholders:
        return False, True, "Placeholder (update .env)"
    if len(cleaned) <= 12:
        return True, False, "Configured"
    prefix_len = min(8, max(4, cleaned.find("_", 3) + 1)) if "_" in cleaned else 4
    return True, False, f"{cleaned[:prefix_len]}••••{cleaned[-4:]}"


@dataclass
class Settings:
    """Mutable runtime settings loaded from .env and process environment."""

    port: int = 4000
    poc_base_url: str = "http://localhost:4000"
    smartmocksy_base_url: str = "http://localhost:8000"
    smartmocksy_api_key: str = ""
    smartmocksy_webhook_secret: str = ""
    db_path: Path = field(default_factory=lambda: DEFAULT_DB_PATH)
    env_path: Path = field(default_factory=lambda: DEFAULT_ENV_PATH)
    simulate_webhook_500: bool = False

    @classmethod
    def load(
        cls,
        env_path: Path | None = None,
        prefer_env_file: bool = False,
    ) -> Settings:
        target_env = env_path or DEFAULT_ENV_PATH
        file_values = dotenv_values(target_env) if target_env.exists() else {}

        def get_val(key: str, default: str = "") -> str:
            if prefer_env_file and key in file_values and file_values[key] is not None:
                return str(file_values[key]).strip()
            env_val = os.environ.get(key)
            if env_val is not None:
                return env_val.strip()
            file_val = file_values.get(key)
            if file_val is not None:
                return str(file_val).strip()
            return default

        port_raw = get_val("PORT", "4000")
        try:
            port = int(port_raw)
        except ValueError:
            port = 4000

        db_raw = get_val("POC_DB_PATH", "")
        db_path = Path(db_raw) if db_raw else DEFAULT_DB_PATH
        if not db_path.is_absolute():
            db_path = (PROJECT_ROOT / db_path).resolve()

        return cls(
            port=port,
            poc_base_url=get_val("POC_BASE_URL", f"http://localhost:{port}").rstrip("/"),
            smartmocksy_base_url=get_val("SMARTMOCKSY_BASE_URL", "http://localhost:8000").rstrip("/"),
            smartmocksy_api_key=get_val("SMARTMOCKSY_API_KEY", ""),
            smartmocksy_webhook_secret=get_val("SMARTMOCKSY_WEBHOOK_SECRET", ""),
            db_path=db_path,
            env_path=target_env,
        )

    def reload_from_env_file(self) -> dict[str, Any]:
        """Re-read .env from disk so key/secret changes take effect without restart."""
        if not self.env_path.exists():
            return self.public_status()

        file_values = dotenv_values(self.env_path)

        def pick(key: str, current: str) -> str:
            val = file_values.get(key)
            return str(val).strip() if val is not None else current

        port_str = pick("PORT", str(self.port))
        try:
            self.port = int(port_str)
        except ValueError:
            pass
        self.poc_base_url = pick("POC_BASE_URL", self.poc_base_url).rstrip("/")
        self.smartmocksy_base_url = pick("SMARTMOCKSY_BASE_URL", self.smartmocksy_base_url).rstrip("/")
        self.smartmocksy_api_key = pick("SMARTMOCKSY_API_KEY", self.smartmocksy_api_key)
        self.smartmocksy_webhook_secret = pick(
            "SMARTMOCKSY_WEBHOOK_SECRET", self.smartmocksy_webhook_secret
        )
        return self.public_status()

    def public_status(self) -> dict[str, Any]:
        """Return safe configuration metadata for the browser UI (never secrets)."""
        key_ok, key_placeholder, key_preview = _mask_secret(
            self.smartmocksy_api_key, _API_KEY_PLACEHOLDERS
        )
        sec_ok, sec_placeholder, sec_preview = _mask_secret(
            self.smartmocksy_webhook_secret, _WEBHOOK_SECRET_PLACEHOLDERS
        )
        return {
            "port": self.port,
            "poc_base_url": self.poc_base_url,
            "smartmocksy_base_url": self.smartmocksy_base_url,
            "webhook_endpoint_url": f"{self.poc_base_url}/webhooks/smartmocksy",
            "api_key_configured": key_ok,
            "api_key_placeholder": key_placeholder,
            "api_key_preview": key_preview,
            "webhook_secret_configured": sec_ok,
            "webhook_secret_placeholder": sec_placeholder,
            "webhook_secret_preview": sec_preview,
            "simulate_webhook_500": self.simulate_webhook_500,
        }
