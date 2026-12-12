"""FastAPI application entrypoint for the Hiring Company ATS POC."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import PROJECT_ROOT, Settings
from app.database import POCDatabase
from app.realtime import EventBroadcaster
from app.routes import poc_api, webhooks
from app.smartmocksy_client import SmartMocksyClient

STATIC_DIR = PROJECT_ROOT / "static"


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    app_settings = settings or Settings.load()
    db = POCDatabase(app_settings.db_path)
    client = SmartMocksyClient(app_settings, transport=transport)
    broadcaster = EventBroadcaster()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.db.init_db()
        yield

    application = FastAPI(
        title="Hiring Company ATS POC",
        description="Standalone Mini-ATS POC integrating with SmartMocksy B2B API & Webhooks.",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.state.settings = app_settings
    application.state.db = db
    application.state.client = client
    application.state.broadcaster = broadcaster

    application.include_router(poc_api.router)
    application.include_router(webhooks.router)

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/", include_in_schema=False)
    async def serve_portal() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/thanks", include_in_schema=False)
    async def serve_thanks() -> FileResponse:
        return FileResponse(STATIC_DIR / "thanks.html")

    return application


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=app.state.settings.port,
        reload=False,
    )
