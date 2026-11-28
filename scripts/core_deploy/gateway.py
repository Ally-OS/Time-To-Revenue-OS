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


async def app(scope, receive, send):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    if scope["type"] != "http":
        await api(scope, receive, send)
        return
    headers = Headers(scope=scope)
    host = headers.get("host", "")
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host):
        response = Response(status_code=400)
    elif not hmac.compare_digest(headers.get("authorization", "").encode("latin1"), authorization):
        response = Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="TTROS Core"'})
    elif scope["method"] not in ("GET", "HEAD", "OPTIONS") and (
        headers.get("sec-fetch-site") == "cross-site"
        or headers.get("origin", f"http://{host}") != f"http://{host}"
    ):
        response = Response(status_code=403)
    elif scope["path"].startswith("/api/"):
        await api(scope, receive, send)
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
