"""FastAPI application (Phase 1: health check only)."""
from fastapi import FastAPI

from . import __version__


def create_app() -> FastAPI:
    app = FastAPI(title="VoiceGuard", version=__version__)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
