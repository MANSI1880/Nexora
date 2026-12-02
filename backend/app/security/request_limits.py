"""Rejects oversized request bodies (HTTP 413) before they are parsed."""
import json
import os

from fastapi import HTTPException, status

# The largest valid body is a 10,000-character ticket description. JSON clients that \u-escape
# non-ASCII text can spend up to 12 bytes per character (emoji), so valid requests stay under ~122 KB.
DEFAULT_MAX_REQUEST_BODY_BYTES = 128 * 1024
DEFAULT_MAX_KB_UPLOAD_BYTES = 5 * 1024 * 1024

def max_request_body_bytes(path: str = "") -> int:
    if path == "/api/kb/upload":
        return int(os.getenv("MAX_KB_UPLOAD_BYTES", DEFAULT_MAX_KB_UPLOAD_BYTES))
    return int(os.getenv("MAX_REQUEST_BODY_BYTES", DEFAULT_MAX_REQUEST_BODY_BYTES))

def _too_large_detail(max_bytes: int) -> dict:
    return {"code": "REQUEST_TOO_LARGE", "message": "The request body is too large.", "max_bytes": max_bytes}

class RequestBodyLimitMiddleware:
    """Pure ASGI middleware: checks Content-Length up front and counts streamed (chunked) bodies."""

    def __init__(self, app, max_bytes: int | None = None):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        max_bytes = self.max_bytes or max_request_body_bytes(path)

        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                too_large = int(declared) > max_bytes
            except ValueError:
                too_large = True  # unparseable length: refuse rather than guess
            if too_large:
                return await self._reject(send, max_bytes)

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_bytes:
                    # Surfaces through FastAPI's exception handling as a normal 413 response.
                    raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=_too_large_detail(max_bytes))
            return message

        await self.app(scope, limited_receive, send)

    @staticmethod
    async def _reject(send, max_bytes: int) -> None:
        body = json.dumps({"detail": _too_large_detail(max_bytes)}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
