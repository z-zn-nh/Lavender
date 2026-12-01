"""Opt-in and bearer authentication for non-loopback Core listeners."""

import hmac
from ipaddress import ip_address
import re

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

HOST_ENV = "LAVENDER_HOST"
OPT_IN_ENV = "LAVENDER_ALLOW_REMOTE"
TOKEN_ENV = "LAVENDER_SERVER_TOKEN"


def listener_config(env) -> tuple[str, str | None]:
    host = env.get(HOST_ENV, "127.0.0.1")
    if not host or host != host.strip():
        raise ValueError(f"Invalid {HOST_ENV}")
    try:
        loopback = ip_address(host).is_loopback
    except ValueError:
        if host.casefold() == "localhost":
            return "127.0.0.1", None
        loopback = False
    if loopback:
        return host, None
    if env.get(OPT_IN_ENV) != "1":
        raise ValueError(f"Non-loopback listening requires {OPT_IN_ENV}=1 and {TOKEN_ENV}")
    token = env.get(TOKEN_ENV, "")
    if not re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token):
        raise ValueError(f"Non-loopback listening requires a valid {TOKEN_ENV} (32-256 URL-safe characters)")
    return host, token


class RequireBearer:
    def __init__(self, app: ASGIApp, *, token: str):
        self.app = app
        self.token = token.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        values = [value for name, value in scope["headers"] if name == b"authorization"]
        if len(values) == 1:
            scheme, _, credential = values[0].partition(b" ")
            if scheme.lower() == b"bearer" and hmac.compare_digest(credential, self.token):
                await self.app(scope, receive, send)
                return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            reply = JSONResponse({"detail": "Bearer authentication required"}, status_code=401,
                                 headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
            await reply(scope, receive, send)
