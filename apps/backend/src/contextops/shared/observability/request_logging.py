import logging
import re
from time import perf_counter
from uuid import uuid4

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.contextvars import bind_contextvars, clear_contextvars, merge_contextvars
from structlog.processors import JSONRenderer, TimeStamper, add_log_level

from contextops.shared.config import LogLevel

REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp, log_level: LogLevel) -> None:
        self.app = app
        self.logger = structlog.wrap_logger(
            structlog.PrintLogger(),
            processors=[
                merge_contextvars,
                add_log_level,
                TimeStamper(fmt="iso", utc=True),
                JSONRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(
                logging.getLevelName(log_level)
            ),
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied_ids = Headers(scope=scope).getlist("x-request-id")
        request_id = uuid4().hex
        if len(supplied_ids) == 1 and REQUEST_ID.fullmatch(supplied_ids[0]):
            request_id = supplied_ids[0]

        clear_contextvars()
        bind_contextvars(request_id=request_id)
        started_at = perf_counter()
        status: int | None = None
        failed = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            failed = True
            if status is not None:
                # The server must end an interrupted response without seeing the original error.
                raise RuntimeError("HTTP response interrupted") from None
            response = JSONResponse(
                {"detail": "Internal Server Error"}, status_code=500
            )
            await response(scope, receive, send_with_request_id)
        finally:
            try:
                # Route templates avoid logging arbitrary path parameters or unmatched URLs.
                route = getattr(scope.get("route"), "path", "<unmatched>")
                log = self.logger.error if failed else self.logger.info
                log(
                    "request_failed" if failed else "request_completed",
                    method=scope["method"],
                    route=route,
                    status=status,
                    duration_ms=round((perf_counter() - started_at) * 1000, 2),
                )
            finally:
                clear_contextvars()
