"""HTTP 请求边界。"""

import time

from fastapi import HTTPException, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.auth import RequireToken
from src.api.errors import error_response, evaluation_error, http_error
from src.api.logging import LogContext


class RequestMiddleware:
    """在 JSON 解析前限流，按请求记录一次脱敏访问日志。"""

    def __init__(self, app: ASGIApp, *, max_bytes: int, auth: RequireToken | None) -> None:
        self.app = app
        self.auth = auth
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        started = time.monotonic()
        received = 0
        status: int | None = None
        failure = None

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise HTTPException(413)
            return message

        async def send_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            if self.auth and request.url.path.startswith("/api/v1/"):
                try:
                    await self.auth(request)
                except HTTPException as exc:
                    response = await http_error(request, exc)
                    await response(scope, receive, send_response)
                    return
            length = request.headers.get("content-length", "0")
            if not length.isdecimal() or len(length) > 20 or int(length) > self.max_bytes:
                response = await http_error(request, HTTPException(413))
                await response(scope, receive, send_response)
                return
            await self.app(scope, limited_receive, send_response)
        except Exception as exc:
            # HTTP 最外层失败隔离；已开始发送的流不能再写入另一份响应。
            failure = exc
            if status is not None:
                raise
            error = evaluation_error(exc, getattr(request.state, "request_id", None))
            await error_response(request, 500, error)(scope, receive, send_response)
        finally:
            LogContext(
                request_id=getattr(
                    request.state, "request_id", request.path_params.get("request_id")
                ),
                subject_id=getattr(request.state, "subject_id", None),
                status=status or 499,
                code=getattr(request.state, "code", None),
                dim=getattr(request.state, "dim", None),
            ).write("http", started, exception=failure)
