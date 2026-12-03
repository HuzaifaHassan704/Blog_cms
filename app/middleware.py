"""Pure-ASGI middleware: request IDs and one structured log line per request."""

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger("blog.request")

# Incoming IDs are only trusted when they look harmless (a client must not be able to inject log text).
VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = Headers(scope=scope).get("x-request-id", "")
        request_id = supplied if VALID_REQUEST_ID.match(supplied) else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status_code = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            log.exception("request_failed", method=scope["method"], path=scope["path"])
            raise
        finally:
            client = scope.get("client")
            fields = {
                "method": scope["method"],
                "path": scope["path"],  # never the query string: it can carry tokens or search terms
                "status_code": status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "client_ip": client[0] if client else None,
            }
            if scope["path"].startswith("/health"):
                log.debug("request_completed", **fields)
            elif status_code >= 500:
                log.error("request_completed", **fields)
            elif status_code >= 400:
                log.warning("request_completed", **fields)
            else:
                log.info("request_completed", **fields)
            structlog.contextvars.clear_contextvars()
