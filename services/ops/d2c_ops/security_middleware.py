"""Bound request bodies and apply API response security headers."""

from starlette.responses import JSONResponse


class SecurityMiddleware:
    def __init__(self, app, https=False):
        self.app = app
        self.https = https

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def secured_send(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.extend([
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ])
                if self.https:
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
            await send(message)

        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}:
            limit = 2_000_000 if scope["path"] == "/shopify/fulfillment-webhook" else 64_000
            declared = dict(scope.get("headers", [])).get(b"content-length", b"0")
            if declared.isdigit() and int(declared) > limit:
                await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, secured_send)
                return
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > limit:
                    await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, secured_send)
                    return
                body.extend(chunk)
                if not message.get("more_body", False):
                    break
            delivered = False

            async def buffered_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await self.app(scope, buffered_receive, secured_send)
        else:
            await self.app(scope, receive, secured_send)
