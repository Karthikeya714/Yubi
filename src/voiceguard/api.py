"""FastAPI layer. Pure transport: all policy logic lives in rules/service."""
from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Body, FastAPI, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .schemas import (BatchRequest, BatchResult, Conversation, ErrorBody, ErrorDetail,
                      ErrorResponse, EvaluationResult)
from .service import ConflictError, EvaluationError, EvaluationService
from .storage import Storage, StorageError
from .validation import ValidationFailure

log = logging.getLogger("voiceguard.api")
MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB, enforced via Content-Length
DEFAULT_DB = "data/voiceguard.db"


class BodyLimitMiddleware:
    """Reject request bodies over `max_bytes`: by Content-Length up front, and by counting
    streamed bytes so chunked uploads without a Content-Length cannot bypass the limit."""

    def __init__(self, app, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def _reject(self, send):
        body = json.dumps({"error": {"code": "payload_too_large", "details": [],
                                     "message": f"Request body exceeds {self.max_bytes} bytes."}}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        cl = dict(scope["headers"]).get(b"content-length", b"")
        if cl.isdigit() and int(cl) > self.max_bytes:
            return await self._reject(send)
        total, exceeded = 0, False

        async def counting_receive():
            nonlocal total, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            msg = await receive()
            if msg["type"] == "http.request":
                total += len(msg.get("body", b""))
                if total > self.max_bytes:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return msg

        async def guarded_send(msg):
            if exceeded:                       # replace whatever the app answered with a 413
                if msg["type"] == "http.response.start":
                    await self._reject(send)
                return
            await send(msg)

        await self.app(scope, counting_receive, guarded_send)


class EvaluateResponse(BaseModel):
    status: str  # "evaluated" (new, HTTP 201) or "duplicate" (stored result, HTTP 200)
    result: EvaluationResult


def _err(status: int, code: str, message: str, details: list[ErrorDetail] | None = None):
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details or []))
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"))


ERR = {"model": ErrorResponse}


def create_app(service: Optional[EvaluationService] = None) -> FastAPI:
    lock = threading.Lock()
    holder: dict[str, Any] = {"svc": service}
    owned = service is None                          # only close a service this app created itself

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if owned and holder["svc"] is not None:
            holder["svc"].close()

    app = FastAPI(
        lifespan=lifespan, title="VoiceGuard", version=__version__,
        description="Audit voice-agent transcripts against configured policies. "
                    "Findings are detected issues for human review, not proven violations.")
    def svc() -> EvaluationService:
        """Create the default service lazily so importing the module has no side effects."""
        if holder["svc"] is None:
            with lock:
                if holder["svc"] is None:
                    holder["svc"] = EvaluationService(Storage(os.environ.get("VOICEGUARD_DB", DEFAULT_DB)))
        return holder["svc"]

    # ---------- middleware & error handlers ----------
    app.add_middleware(BodyLimitMiddleware, max_bytes=MAX_BODY_BYTES)

    @app.exception_handler(RequestValidationError)
    async def on_validation(request: Request, exc: RequestValidationError):
        # Never echo `input`/`ctx`: they can contain transcript text.
        details = [ErrorDetail(loc=".".join(str(p) for p in e["loc"])[:80], msg=str(e["msg"])[:200],
                               type=e["type"]) for e in exc.errors()[:20]]
        return _err(422, "validation_error", "Request failed validation.", details)

    @app.exception_handler(StarletteHTTPException)
    async def on_http(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _err(exc.status_code, code, "Resource not found." if exc.status_code == 404
                    else "Request could not be processed.")

    @app.exception_handler(Exception)
    async def on_unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")  # details go to the server log only
        return _err(500, "internal_error", "Internal server error.")

    async def guarded(fn, *args):
        """Run blocking service code in a thread; map known failures to (status, ErrorResponse)."""
        try:
            return await run_in_threadpool(fn, *args), None
        except ValidationFailure as exc:
            return None, _err(422, exc.error.code, exc.error.message, exc.error.details)
        except ConflictError:
            return None, _err(409, "conflict", "conversation_id already exists with different content.")
        except EvaluationError:
            log.exception("evaluation failed")
            return None, _err(500, "evaluation_error", "Evaluation failed; nothing was stored.")
        except StorageError:
            log.exception("storage failed")
            return None, _err(503, "storage_error", "Result storage is unavailable; nothing was stored.")

    # ---------- routes ----------
    @app.get("/health", responses={503: {"description": "Database unavailable"}})
    async def health():
        """Liveness plus a database check."""
        try:
            await run_in_threadpool(lambda: svc().storage.ping())
        except Exception:
            log.exception("health check failed")
            return JSONResponse(status_code=503, content={
                "status": "degraded", "version": __version__, "database": "unavailable"})
        return {"status": "ok", "version": __version__, "database": "ok"}

    @app.post("/evaluate", response_model=EvaluateResponse, status_code=201,
              responses={200: {"model": EvaluateResponse, "description": "Duplicate: stored result"},
                         409: ERR, 422: ERR, 500: ERR, 503: ERR})
    async def evaluate(conversation: Conversation, response: Response):
        """Evaluate one conversation. 201 = newly evaluated, 200 = identical duplicate."""
        out, err = await guarded(lambda: svc().evaluate(conversation))
        if err:
            return err
        response.status_code = 201 if out.status == "evaluated" else 200
        return EvaluateResponse(status=out.status, result=out.result)

    @app.post("/evaluate/batch", response_model=BatchResult,
              responses={422: ERR, 500: ERR, 503: ERR})
    async def evaluate_batch(batch: BatchRequest):
        """Evaluate up to 1000 conversations. Always 200 with one outcome per record
        (evaluated / duplicate / conflict / rejected / error)."""
        res, err = await guarded(lambda: svc().evaluate_batch(batch.conversations))
        return err or res

    @app.get("/results/{evaluation_id}", response_model=EvaluationResult,
             responses={404: ERR, 503: ERR})
    async def get_result(evaluation_id: str = Path(max_length=64)):
        """Retrieve a stored evaluation result."""
        res, err = await guarded(lambda: svc().get_result(evaluation_id))
        if err:
            return err
        return res if res is not None else _err(404, "not_found", "Evaluation not found.")

    @app.get("/metrics/summary", responses={503: ERR})
    async def metrics_summary():
        """Aggregate counts over all stored evaluations."""
        res, err = await guarded(lambda: svc().summary())
        return err or res

    return app
