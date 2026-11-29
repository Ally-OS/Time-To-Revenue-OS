"""Explicit authenticated Factory release; uses existing authentication and authority only."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from aos_paths import aos_root, assert_authoritative_root
from aos_agents import registry
from aos_authority import authenticated_release_command, hosted_owner_release_command
from dashboard_identity import CORE_OWNER_SCOPE_KEY
from remote_pc import require_operator

router = APIRouter(prefix="/api/agents")

class ReleaseRequest(BaseModel):
    agent: str
    state: str
    package_sha256: str

@router.post("/release")
def release(body: ReleaseRequest, request: Request):
    root = assert_authoritative_root(aos_root())
    if request.scope.get(CORE_OWNER_SCOPE_KEY) is True:
        # Hosted installation: the gateway has verified the owner's credential, host and origin. Browsers cannot add the explicit
        # header cross-site, so the release stays an explicit same-origin command.
        if request.headers.get("x-ttros-connections") != "1" or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "Same-origin release command required")
        identity = "installation-owner"
        command = hosted_owner_release_command(root, body.agent, body.state, body.package_sha256)
    else:
        operator = require_operator(request, "Agent release")
        identity = operator["identity"]
        command = authenticated_release_command(root, request.headers, body.agent, body.state, body.package_sha256)
    return registry.promote(body.agent, body.state, root, approved_by=identity, release_command=command)
