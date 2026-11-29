"""Single-origin dashboard and API for the private Core installation."""
import base64
import hmac
import os
import re
from pathlib import Path

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

from main import app as api

ui = Path(os.environ["TTROS_CORE_UI"])
assets = StaticFiles(directory=ui)
password = Path(os.environ["TTROS_CORE_PASSWORD_FILE"]).read_bytes().strip()
if not re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", password):
    raise ValueError("Core requires a URL-safe random password, 32 to 128 characters")
authorization = b"Basic " + base64.b64encode(b"operator:" + password)
LOOPBACK = re.compile(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?")
# Hosted mode: one exact public hostname served by a TLS-terminating proxy that forwards Host unchanged.
# Proxy headers (X-Forwarded-*) are never trusted; the scheme is fixed by configuration, not by the client.
PUBLIC_HOST = os.environ.get("TTROS_CORE_PUBLIC_HOST", "").strip().lower()
if PUBLIC_HOST and not re.fullmatch(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", PUBLIC_HOST):
    raise ValueError("TTROS_CORE_PUBLIC_HOST must be a bare lowercase DNS name without scheme, port or path")


# Identity assertions that only a trusted front door (Tailscale Serve, Cloudflare Access) may set. The hosted gateway has none, so a client-sent
# copy is removed before the backend sees it: the only owner identity in hosted mode is the server-side marker set below.
IDENTITY_CLAIMS = frozenset((b"tailscale-user-login", b"tailscale-user-name", b"tailscale-user-profile-pic",
                             b"cf-access-jwt-assertion", b"cf-access-authenticated-user-email"))
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def expected_origin(host):
    return f"https://{host}" if host == PUBLIC_HOST else f"http://{host}"


def foreign(headers, host, method):
    """A request the owner's own page did not make. Mutations are refused whenever an Origin or Fetch Metadata says so. On the public host
    reads are too (a cross-origin script on the owner's machine must not read authenticated responses, and the backend's development CORS
    allowance for localhost:3010 must never apply), except a top-level navigation, which cannot expose the response."""
    expected = expected_origin(host)
    if method not in SAFE_METHODS:
        return headers.get("sec-fetch-site") == "cross-site" or headers.get("origin", expected) != expected
    if host != PUBLIC_HOST:
        return False
    return headers.get("origin", expected) != expected or (
        headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none") and headers.get("sec-fetch-mode") != "navigate")


def allowed_host(host):
    return bool(PUBLIC_HOST and host == PUBLIC_HOST) or LOOPBACK.fullmatch(host) is not None


async def app(scope, receive, send):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    if scope["type"] != "http":
        await api(scope, receive, send)
        return
    headers = Headers(scope=scope)
    host = headers.get("host", "")
    if PUBLIC_HOST and host == PUBLIC_HOST:
        inner = send

        async def send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []),
                                                  (b"strict-transport-security", b"max-age=31536000")]}
            await inner(message)
    if not allowed_host(host):
        response = Response(status_code=400)
    elif not hmac.compare_digest(headers.get("authorization", "").encode("latin1"), authorization):
        response = Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="TTROS Core"'})
    elif foreign(headers, host, scope["method"]):
        response = Response(status_code=403)
    elif scope["path"].startswith("/api/"):
        # Only this branch marks the request as the installation owner, and only after every check above has passed.
        forwarded = scope["headers"] if host != PUBLIC_HOST else [(k, v) for k, v in scope["headers"] if k not in IDENTITY_CLAIMS]
        await api({**scope, "headers": forwarded, "ttros_core_owner": True}, receive, send)
        return
    elif scope["path"].startswith("/assets/"):
        try:
            await assets(scope, receive, send)
        except HTTPException as error:
            await Response(status_code=error.status_code)(scope, receive, send)
        return
    elif scope["method"] in ("GET", "HEAD"):
        response = FileResponse(ui / "index.html")
    else:
        response = Response(status_code=405)
    await response(scope, receive, send)
