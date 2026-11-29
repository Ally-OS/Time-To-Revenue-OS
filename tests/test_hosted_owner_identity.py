"""The hosted owner principal: one installation, one owner, marked only by the gateway's server-side scope."""
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from dashboard_identity import CORE_OWNER_SCOPE_KEY, Identity


def request(headers=None, *, owner=False, host="core.example.com", client="203.0.113.9"):
    scope = {"type": "http", "method": "POST", "path": "/api/onboarding/profile", "query_string": b"", "scheme": "http",
             "server": ("127.0.0.1", 8010), "client": (client, 4000), "http_version": "1.1",
             "headers": [(b"host", host.encode()), *[(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]]}
    if owner:
        scope[CORE_OWNER_SCOPE_KEY] = True
    return Request(scope)


@pytest.fixture
def identity(tmp_path):
    return Identity(tmp_path, local=False)


def test_the_gateway_marked_request_is_the_installation_owner_and_nothing_else_is(identity):
    who = identity.principal(request(owner=True))
    assert (who["workspace"], who["method"], who["user"]) == ("ttros-operator", "core_gateway", "installation-owner")
    assert identity.principal(request(owner=True))["user"] == who["user"]  # idempotent: one stable owner row, not one per request
    with identity.db() as db:
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


@pytest.mark.parametrize("headers", [
    {"x-ttros-core-owner": "1"}, {"ttros_core_owner": "true"}, {"X-Forwarded-User": "installation-owner"},
    {"cf-access-authenticated-user-email": "owner@example.com"}, {"tailscale-user-login": "owner@example.com"},
])
def test_no_header_can_stand_in_for_the_server_side_marker(identity, headers):
    with pytest.raises(HTTPException) as refused:
        identity.principal(request(headers))
    assert refused.value.status_code in (401, 403)


def test_a_marked_request_still_needs_the_explicit_same_origin_header_and_refuses_cross_site(identity):
    identity.csrf(request({"x-ttros-connections": "1", "origin": "https://core.example.com"}, owner=True))  # the hosted origin is accepted
    for bad in ({"origin": "https://core.example.com"},
                {"x-ttros-connections": "1", "origin": "https://core.example.com", "sec-fetch-site": "cross-site"}):
        with pytest.raises(HTTPException):
            identity.csrf(request(bad, owner=True))
    with pytest.raises(HTTPException):  # without the marker the hosted origin is not the identity's own origin
        identity.csrf(request({"x-ttros-connections": "1", "origin": "https://core.example.com"}))
