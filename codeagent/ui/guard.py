import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .loopback import LOOPBACK_NAMES, host_name
from .stream import masked

INTENT_HEADER = "x-codeagent"
INTENT_VALUE = "1"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_GUARDED_PREFIX = "/api"

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]


class LocalOnly:
    """Refuses /api requests that a foreign web page could send: non-loopback Host names (DNS rebinding),
    state-changing requests without the `X-Codeagent: 1` header and requests from another origin (CSRF).
    """

    def __init__(self, app: App) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith(_GUARDED_PREFIX):
            refusal = _refusal(scope)
            if refusal is not None:
                await _refuse(send, refusal)
                return
        await self.app(scope, receive, send)


def _refusal(scope: Scope) -> str | None:
    headers = {key.decode("latin-1"): value.decode("latin-1") for key, value in scope["headers"]}
    host = headers.get("host", "")
    if host_name(host) not in LOOPBACK_NAMES:
        return "requests must address the UI by a loopback name such as 127.0.0.1 or localhost"
    if scope["method"] in _SAFE_METHODS:
        return None
    if headers.get(INTENT_HEADER) != INTENT_VALUE:
        return f"state-changing requests need the header X-Codeagent: {INTENT_VALUE}"
    origin = headers.get("origin")
    if origin is not None and not _same_origin(origin, host, scope.get("scheme", "http")):
        return "cross-origin requests are refused"
    return None


def _same_origin(origin: str, host: str, scheme: str) -> bool:
    parts = urlsplit(origin)
    return parts.scheme == scheme and parts.netloc.lower() == host.strip().lower()


async def _refuse(send: Send, reason: str) -> None:
    body = json.dumps({"error": reason}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


_FIELD_DEPTH = 2


def install_validation_handler(app: FastAPI) -> None:
    """422 responses list where and why the request was invalid, never the submitted values."""

    async def handler(_: Request, error: Exception) -> JSONResponse:
        problems = [
            {
                "loc": [str(part) for part in item.get("loc", ())[:_FIELD_DEPTH]],
                "msg": item.get("msg", ""),
                "type": item.get("type"),
            }
            for item in (error.errors() if isinstance(error, RequestValidationError) else [])
        ]
        summary = "; ".join(f"{'.'.join(problem['loc'])}: {problem['msg']}" for problem in problems)
        return JSONResponse(masked({"error": summary or "invalid request", "detail": problems}), status_code=422)

    app.add_exception_handler(RequestValidationError, handler)
