"""A hosted installation's first package needs no drafting agent, and its owner can release exactly the tools it needs."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import aos_jobs
import customer_onboarding as co
import marketing_department as marketing
from aos_agents import registry, release
from aos_agents.package import load_package
from tests.test_customer_onboarding import a, approved_install, run_job  # noqa: F401

REAL_AUTHORIZATION = release.authorization  # the fixtures replace it with an always-yes stub; the release tests need the real one
DRAFTING = ("marketing.linkedin_post", "marketing.post_check", "shared.cite_verify")


def unrelease(root, *names):
    state = registry.load(root)
    for name in names:
        state["agents"][name]["state"] = "candidate"
    registry._save(root, state)


def test_the_first_package_runs_with_every_drafting_agent_unreleased(a):
    unrelease(a.root, *DRAFTING)
    approved_install(a)
    queued = co.queue_first_deliverable(a.root, owner_scope="dashboard:owner:onboarding")
    job = aos_jobs.load(a.root, queued["job_id"])
    assert job["executor"]["plan"] == marketing.PACKAGE_PLAN
    done = run_job(a, queued["job_id"])
    assert done["status"] == "done", (done["failure_class"], done["detail"])
    assert done["result"]["usage"]["model_calls"] == 0 if "usage" in done["result"] else done.get("usage", {}).get("model_calls", 0) == 0
    assert [s["agent"] for s in done["result"]["steps"]] == ["brand_render"]  # code rendered it; no agent drafted anything
    assert co.status(a.root)["deliverable"]["state"] == "ready"


def test_the_package_plan_needs_only_the_retrieval_tool_and_cannot_draft(a):
    unrelease(a.root, *DRAFTING)
    from aos_david_forge import admission

    assert not admission(a.root, "plan", marketing.PACKAGE_PLAN)
    assert "candidate" in admission(a.root, "plan", marketing.PLAN)  # the drafting plan still needs its agents released
    unrelease(a.root, "shared.brain_retrieve")
    assert "shared.brain_retrieve" in admission(a.root, "plan", marketing.PACKAGE_PLAN)  # and this one needs that tool, nothing more


def test_a_package_without_owner_supplied_copy_is_refused_before_anything_runs(a):
    from unittest.mock import Mock

    model = Mock(side_effect=AssertionError("The package plan never drafts."))
    spec = {"kind": "agent", "plan": marketing.PACKAGE_PLAN, "david_capability": True, "capability_owner": "dashboard:owner:onboarding",
            "input": {"topic": "Introduce Example Harbour Studio", "evidence_refs": [marketing.POSITIONING],
                      "package": {"formats": ["cover"]}}}
    job, _ = aos_jobs.create(a.root, conversation_id="t", topic="capability-job", request="no copy", executor=spec, chat_id="",
                             dedupe_key="no-copy", requested_by="owner")
    done = aos_jobs.execute(a.root, job["id"], modelport=model)
    model.assert_not_called()
    assert done["status"] != "done" and done["failure_class"] == "input_schema_violation" and not done.get("artifacts")


# -- the hosted owner can release exactly the packages the installation needs, and only as an explicit command ---------------------

@pytest.fixture
def release_api(a, monkeypatch):
    from agent_release import router
    from dashboard_identity import CORE_OWNER_SCOPE_KEY

    monkeypatch.setenv("AOS_ROOT", str(a.root))
    monkeypatch.setattr(release, "authorization", REAL_AUTHORIZATION)
    unrelease(a.root, "shared.brain_retrieve")
    inner = FastAPI()
    inner.include_router(router)

    async def gateway(scope, receive, send):  # what the hosted gateway does after its own checks
        await inner({**scope, CORE_OWNER_SCOPE_KEY: True}, receive, send)

    return a, TestClient(gateway), TestClient(inner)


def command(root, agent="shared.brain_retrieve@0.1.0", digest=None):
    """The release API names the exact package reference, version included."""
    return {"agent": agent, "state": "canary", "package_sha256": digest or load_package(agent, root).content_sha256}


EXPLICIT = {"x-ttros-connections": "1", "sec-fetch-site": "same-origin"}


def test_the_hosted_owner_releases_a_package_by_its_exact_digest(release_api):
    a, owner, _ = release_api
    refused = owner.post("/api/agents/release", json=command(a.root, digest="0" * 64), headers=EXPLICIT).json()
    assert refused["promoted"] is False and "permission authority" in refused["reason"]
    assert registry.load(a.root)["agents"]["shared.brain_retrieve"]["state"] == "candidate"
    released = owner.post("/api/agents/release", json=command(a.root), headers=EXPLICIT).json()
    assert released["promoted"] is True and released["authorization"]["basis"] == "authenticated_explicit_release_command"
    entry = registry.load(a.root)["agents"]["shared.brain_retrieve"]
    assert entry["state"] == "canary" and entry["history"][-1]["approved_by"] == "installation-owner"


def test_a_release_without_the_explicit_headers_or_the_gateway_marker_is_refused(release_api):
    a, owner, unmarked = release_api
    assert owner.post("/api/agents/release", json=command(a.root)).status_code == 403
    assert owner.post("/api/agents/release", json=command(a.root), headers={**EXPLICIT, "sec-fetch-site": "cross-site"}).status_code == 403
    for forged in ({"x-ttros-core-owner": "1"}, {"cf-access-authenticated-user-email": "owner@example.com"}):
        assert unmarked.post("/api/agents/release", json=command(a.root), headers={**EXPLICIT, **forged}).status_code in (401, 403)
    assert registry.load(a.root)["agents"]["shared.brain_retrieve"]["state"] == "candidate"


def test_the_hosted_owner_cannot_release_a_package_that_can_call_a_model(release_api):
    a, owner, _ = release_api
    names = ("marketing.linkedin_post", "shared.planner", "website.manager", "crm.followup_draft")
    unrelease(a.root, *names)
    for name in names:
        agent = f"{name}@0.1.0"
        before = "candidate"
        refused = owner.post("/api/agents/release", json=command(a.root, agent), headers=EXPLICIT).json()
        assert refused["promoted"] is False and "deterministic tools" in refused["reason"], name
        assert registry.load(a.root)["agents"][name]["state"] == before == "candidate"
    unknown = owner.post("/api/agents/release", json={"agent": "no.such@0.1.0", "state": "canary", "package_sha256": "0" * 64},
                         headers=EXPLICIT).json()
    assert unknown["promoted"] is False
    assert owner.post("/api/agents/release", json=command(a.root), headers=EXPLICIT).json()["promoted"] is True   # the tool still works
