"""Hosted-ingress gateway: exact public host, HTTPS-only origin, no proxy-header trust. Synthetic only."""
import importlib
import secrets
import sys
import types
from pathlib import Path

import pytest
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = secrets.token_urlsafe(32)
CREDENTIAL = ("operator", PASSWORD)


def load(tmp_path, monkeypatch, public_host=None):
    password = tmp_path / "pw"
    password.write_text(PASSWORD)
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True, exist_ok=True)
    (ui / "index.html").write_text("<html>ui</html>")
    monkeypatch.setenv("TTROS_CORE_PASSWORD_FILE", str(password))
    monkeypatch.setenv("TTROS_CORE_UI", str(ui))
    if public_host is None:
        monkeypatch.delenv("TTROS_CORE_PUBLIC_HOST", raising=False)
    else:
        monkeypatch.setenv("TTROS_CORE_PUBLIC_HOST", public_host)

    async def api(scope, receive, send):
        await PlainTextResponse("api-ok")(scope, receive, send)

    monkeypatch.setitem(sys.modules, "main", types.SimpleNamespace(app=api))
    monkeypatch.syspath_prepend(str(ROOT / "scripts/core_deploy"))
    sys.modules.pop("gateway", None)
    return importlib.import_module("gateway")


def client(gateway, host):
    return TestClient(gateway.app, base_url=f"http://{host}", follow_redirects=False)


def call(gateway, host, method="GET", path="/api/x", auth=True, **headers):
    c = client(gateway, host)
    return c.request(method, path, auth=CREDENTIAL if auth else None, headers=headers)


def test_default_is_loopback_only_and_unchanged(tmp_path, monkeypatch):
    g = load(tmp_path, monkeypatch)
    assert call(g, "127.0.0.1:8010").status_code == 200
    assert call(g, "localhost").status_code == 200
    assert call(g, "core.example.com").status_code == 400
    assert call(g, "127.0.0.1:8010", "POST", Origin="http://127.0.0.1:8010").status_code == 200
    assert call(g, "127.0.0.1:8010", "POST", Origin="https://127.0.0.1:8010").status_code == 403


def test_public_host_accepted_with_auth_and_hsts(tmp_path, monkeypatch):
    g = load(tmp_path, monkeypatch, "core.example.com")
    ok = call(g, "core.example.com")
    assert ok.status_code == 200 and "max-age" in ok.headers["strict-transport-security"]
    assert call(g, "core.example.com", auth=False).status_code == 401      # still authenticated
    assert call(g, "core.example.com", path="/").status_code == 200
    assert "strict-transport-security" in call(g, "core.example.com", auth=False).headers


@pytest.mark.parametrize("host", [
    "evil.example.com", "core.example.com.evil.example", "xcore.example.com", "sub.core.example.com", "core.example.com:8443",
    "core.example.com:443", "CORE.EXAMPLE.COM.", "core.example.com.", "core.example.com@evil.example", "core.example.org", "",
])
def test_other_hosts_refused_before_authentication(tmp_path, monkeypatch, host):
    g = load(tmp_path, monkeypatch, "core.example.com")
    r = call(g, host, auth=True)
    assert r.status_code == 400 and "api-ok" not in r.text


def test_public_mutations_require_https_origin_of_the_same_host(tmp_path, monkeypatch):
    g = load(tmp_path, monkeypatch, "core.example.com")
    post = lambda **h: call(g, "core.example.com", "POST", **h).status_code
    assert post(Origin="https://core.example.com") == 200
    assert post() == 200                                           # no Origin: non-browser caller, still authenticated
    assert post(Origin="http://core.example.com") == 403           # plain-http origin refused in hosted mode
    assert post(Origin="https://evil.example.com") == 403
    assert post(Origin="https://core.example.com.evil.example") == 403
    assert post(Origin="null") == 403
    assert post(Origin="https://core.example.com", **{"Sec-Fetch-Site": "cross-site"}) == 403
    assert call(g, "core.example.com", "DELETE", Origin="http://core.example.com").status_code == 403
    assert call(g, "core.example.com", "POST", auth=False, Origin="https://core.example.com").status_code == 401


def test_proxy_headers_are_never_trusted(tmp_path, monkeypatch):
    g = load(tmp_path, monkeypatch, "core.example.com")
    # a spoofed forwarded host/proto cannot make a foreign Host acceptable or a http origin valid
    assert call(g, "evil.example.com", **{"X-Forwarded-Host": "core.example.com", "X-Forwarded-Proto": "https"}).status_code == 400
    assert call(g, "core.example.com", "POST", Origin="http://core.example.com",
                **{"X-Forwarded-Proto": "https"}).status_code == 403
    # loopback hosts keep their original http-origin rule even when a public host is configured
    assert call(g, "127.0.0.1:8010", "POST", Origin="http://127.0.0.1:8010").status_code == 200
    assert call(g, "127.0.0.1:8010", "POST", Origin="https://core.example.com").status_code == 403
    assert "strict-transport-security" not in call(g, "127.0.0.1:8010").headers


@pytest.mark.parametrize("bad", ["https://core.example.com", "core.example.com:8443", "core.example.com/path", "*.example.com",
                                 "localhost", "127.0.0.1", "-x.example.com", "core example.com", "a.b"])
def test_invalid_public_host_configuration_fails_closed(tmp_path, monkeypatch, bad):
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, bad)


def test_only_a_fully_authenticated_api_request_is_marked_as_the_installation_owner(tmp_path, monkeypatch):
    import json

    g = load(tmp_path, monkeypatch, "core.example.com")
    seen = []

    async def api(scope, receive, send):
        seen.append(scope.get("ttros_core_owner"))
        await PlainTextResponse(json.dumps(scope.get("ttros_core_owner")))(scope, receive, send)

    g.api = api
    forged = {"ttros_core_owner": "true", "x-ttros-core-owner": "true", "X-Ttros-Core-Owner": "1"}
    assert call(g, "core.example.com", path="/api/me").text == "true"          # credential, host and origin all checked
    assert call(g, "core.example.com", auth=False, **forged).status_code == 401  # no credential: never reaches the backend
    assert call(g, "evil.example.com", **forged).status_code == 400             # foreign host: never reaches the backend
    assert call(g, "core.example.com", "POST", Origin="https://evil.example.com").status_code == 403
    assert call(g, "core.example.com", "POST", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert seen == [True]                                                       # only the one fully authenticated request got through
    # Client-supplied headers carry no authority: the marker is a server-side scope key and nothing else.
    assert call(g, "core.example.com", path="/api/me", **forged).text == "true" and seen == [True, True]
    assert call(g, "core.example.com", path="/").status_code == 200 and seen == [True, True]  # UI pages never mark a request


def test_on_the_public_host_a_foreign_origin_cannot_read_either(tmp_path, monkeypatch):
    """The backend still allows http://localhost:3010 with credentials for development; the public gateway must never pass that on."""
    g = load(tmp_path, monkeypatch, "core.example.com")
    read = lambda method="GET", **h: call(g, "core.example.com", method, **h).status_code
    assert read() == 200 and read(Origin="https://core.example.com") == 200
    for method in ("GET", "HEAD", "OPTIONS"):
        assert read(method, Origin="http://localhost:3010") == 403
        assert read(method, Origin="https://evil.example.com") == 403
        assert read(method, Origin="null") == 403
    assert read(**{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"}) == 403
    assert read(**{"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"}) == 403
    assert read(**{"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}) == 200
    # a link followed from elsewhere is a top-level navigation: it cannot expose the response, so it is not broken
    assert read(**{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}) == 200
    # loopback behaviour is unchanged
    assert call(g, "127.0.0.1:8010", Origin="http://localhost:3010").status_code == 200


def test_client_sent_identity_assertions_never_reach_the_backend_in_hosted_mode(tmp_path, monkeypatch):
    import json

    g = load(tmp_path, monkeypatch, "core.example.com")
    seen = {}

    async def api(scope, receive, send):
        seen["names"] = {k.decode() for k, _ in scope["headers"]}
        await PlainTextResponse(json.dumps(True))(scope, receive, send)

    g.api = api
    claims = {"Tailscale-User-Login": "owner@example.com", "Tailscale-User-Name": "o", "Cf-Access-Jwt-Assertion": "a.b.c",
              "Cf-Access-Authenticated-User-Email": "owner@example.com", "X-Keep": "1"}
    call(g, "core.example.com", path="/api/me", **claims)
    assert seen["names"] >= {"x-keep", "authorization"} and not seen["names"] & {k.lower() for k in claims if k != "X-Keep"}
    call(g, "127.0.0.1:8010", path="/api/me", **claims)     # loopback mode has no hosted front door change
    assert "tailscale-user-login" in seen["names"]
