"""Protection for a loopback-only API against hostile web pages in the user's own browser.

- Host check (DNS rebinding): requests must address a local host name.
- Cross-site writes (CSRF): CORS does not stop a page from *sending* a POST without a body; a
  browser marks such requests with Origin / Sec-Fetch-Site, so unsafe methods are refused unless
  they come from a local origin. Non-browser clients (no Origin header) are unaffected.
"""

import json
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

SAFE = {"GET", "HEAD", "OPTIONS"}


def _host(value: str) -> str:
    v = value.strip().lower()
    if v.startswith("["):  # [::1]:8000
        return v[1 : v.index("]")] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


class LocalOnlyMiddleware:
    def __init__(self, app: ASGIApp, allowed_hosts: list[str]):
        self.app = app
        self.allowed = {h.lower() for h in allowed_hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        reason = None
        if _host(headers.get("host", "")) not in self.allowed:
            reason = "Invalid host header"
        elif scope["method"] not in SAFE:
            origin = headers.get("origin")
            if headers.get("sec-fetch-site") == "cross-site":
                reason = "Cross-site request refused"
            elif origin and origin != "null" and _host(urlsplit(origin).netloc) not in self.allowed:
                reason = "Cross-origin request refused"
            elif origin == "null":
                reason = "Opaque-origin request refused"
        if reason is None:
            return await self.app(scope, receive, send)
        body = json.dumps({"detail": reason}).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})  # fmt: skip
        await send({"type": "http.response.body", "body": body})
