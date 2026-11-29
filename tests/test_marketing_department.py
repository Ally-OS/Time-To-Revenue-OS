"""LinkedIn Job integration and held-draft review, without a provider or connector."""

from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

import aos_david
import aos_icm
import aos_jobs
import marketing_department as marketing
from aos_agents import registry
from tests.test_david_forge import install
from tests.test_david_m1 import Threads


POSITION = (
    "Client-facing position: Example Company helps growing service businesses find and remove operational friction.\n"
    "Diagnose before prescribing. Map the operation, quantify the friction with the client's own numbers, then scope the system.\n"
    "Private draft story with Demo Customer."
)
CTA = "Where does the next enquiry wait in your business?"
PREFERENCES = "Write calmly, concretely and without em dashes."
DRAFT = {
    "sufficient": True, "missing": [],
    "hook": "A new enquiry can stall between the inbox and the person who owns the reply.",
    "body": "Follow a recent enquiry from arrival to reply.\nWrite down where it waited and who owned the next step.\n"
            "Start with the handoff where the work stopped moving.",
    "cta": CTA, "hashtags": ["#ServiceBusiness", "#Operations"],
    "claims": [{"text": "Map where the work stopped moving before changing the handoff.",
                "source_id": "E1", "quote": "Map the operation, quantify the friction"}],
}


def read(scope, ref):
    assert scope == "global"
    sources = {
        marketing.POSITIONING: POSITION,
        marketing.VOICE: "Voice: calm, practical, specific and low-hype.",
        marketing.ICP: "Outbound experiment. An internal market hypothesis.",
        marketing.OFFERS: "An old price requiring confirmation.",
    }
    if ref not in sources:
        raise FileNotFoundError(ref)
    return {"content": sources[ref], "provenance": {"path": ref, "client_scope": scope, "note_id": "fixture"}}


@pytest.fixture
def operator(install, monkeypatch):
    settings = install / marketing.SETTINGS
    settings.parent.mkdir()
    settings.write_text(json.dumps({
        "company": "fixture-company", "audience": "Service operators", "objective": "Trace a handoff",
        "pillar": "Operations", "cta": CTA,
    }))
    monkeypatch.setattr(aos_icm, "read", lambda ref: {"content": PREFERENCES, "reference": ref, "revision": 2})
    for name in ("marketing.linkedin_post", "marketing.post_check", "shared.cite_verify"):
        refused = registry.promote(name, "canary", install, approved_by="fixture")
        assert not refused["promoted"] and "permission authority" in refused["reason"]
    from aos_agents import release

    monkeypatch.setattr(release, "authorization", lambda *a, **k: {"authorized": True})
    for name in ("marketing.linkedin_post", "marketing.post_check", "shared.cite_verify"):
        assert registry.promote(name, "canary", install, approved_by="fixture")["promoted"]
    model = Mock(side_effect=AssertionError("David should dispatch without inference."))
    return aos_david.David(install, model=model, threads=Threads(), warm=False)


def queue(operator, text):
    turn = operator.turn("marketing", text, artifact_scope="verified-owner", delivery_id=text)
    assert turn["success"], turn
    assert turn["model_calls"] == 0
    return turn["capability_receipts"][-1]["result"]["job_id"]


def response(draft):
    return {"status": "ok", "json": draft,
            "usage": {"available": True, "input_tokens": 1800, "cached_input_tokens": 250, "output_tokens": 140}}


def test_held_draft_keeps_verified_original_and_owner_edits(install, operator):
    published = install / marketing.WORKFLOW
    published.mkdir(parents=True)
    (published / "2026-11-25-public-post.md").write_text(DRAFT["hook"] + "\n" + DRAFT["body"])

    def write(prompt, **binding):
        assert binding["model"] == "gpt-6-luna" and binding["effort"] == "low"
        assert PREFERENCES in prompt and "calm, practical, specific" in prompt
        assert "Demo Customer" not in prompt and "old price" not in prompt and "market hypothesis" not in prompt
        return response(DRAFT)

    job_id = queue(operator, "Draft a LinkedIn post about missed enquiry handoffs in my voice.")
    writer = Mock(side_effect=write)
    external = Mock(side_effect=AssertionError("A held LinkedIn draft cannot perform an external action."))
    job = aos_jobs.execute(install, job_id, modelport=writer, brain_read=read, perform=external)
    assert job["status"] == "done", job["detail"]
    assert [step["id"] for step in job["result"]["steps"]] == ["retrieve", "post", "verify", "check"]
    assert job["usage"]["exact"] and job["usage"]["total_tokens"] == 1940
    assert job["usage"]["cached_input_tokens"] == 250
    result = job["result"]["output"]["value"]
    review = result["review"]
    assert review["publication_state"] == "held"
    assert result["verification"] == {"verified": True, "claims_checked": 1, "sources_allowed": 1}
    assert review["operator_voice"]["provenance"]["revision"] == 2
    assert review["repetition"] == {"status": "checked", "checked": 1, "matches": ["2026-11-25-public-post.md"]}
    assert review["missing"] == ["Approved client outcomes, metrics and first-person experiences were not supplied."]
    assert review["proof"][0]["sha256"] == sha256("\n".join(POSITION.splitlines()[:2]).encode()).hexdigest()
    assert job["effects"] == []
    artifact, = job["artifacts"]
    original = (install / artifact["path"]).read_bytes()
    assert sha256(original).hexdigest() == artifact["sha256"]
    assert b"Not published" in original
    writer.assert_called_once()
    external.assert_not_called()

    with pytest.raises(aos_jobs.JobError, match="Unknown held draft"):
        marketing.save_edit(install, job_id, "another-owner", 0, "Another draft")
    edit = marketing.save_edit(install, job_id, "verified-owner", 0, "Keep the first sentence.")
    assert edit == {"text": "Keep the first sentence.", "revision": 1, "publication_state": "held"}
    assert marketing.save_edit(install, job_id, "verified-owner", 0, edit["text"]) == edit
    with pytest.raises(aos_jobs.JobError, match="draft changed"):
        marketing.save_edit(install, job_id, "verified-owner", 0, "A stale alternative.")
    assert (install / artifact["path"]).read_bytes() == original
    assert aos_jobs.load(install, job_id)["marketing_edit"] == edit


@pytest.mark.parametrize(("arguments", "failure"), [
    ('{"topic":"Draft about missed handoffs","company":"another-company"}', "company_scope_denied"),
    ('{"topic":"Draft about a claimed result","evidence_refs":["business_brain:memory/client-example.md"]}',
     "marketing_evidence_not_approved"),
])
def test_wrong_company_and_unapproved_evidence_stop_before_retrieval(install, operator, arguments, failure):
    job_id = queue(operator, f"/capability jobs.plan.{marketing.PLAN} {arguments}")
    no_call = Mock(side_effect=AssertionError("The company boundary must stop before a source or model is called."))
    job = aos_jobs.execute(install, job_id, modelport=no_call, brain_read=no_call, perform=no_call)
    assert job["failure_class"] == failure and job["usage"]["model_calls"] == 0
    assert not job["effects"] and not job["artifacts"]
    no_call.assert_not_called()


def test_missing_positioning_stops_without_tokens(install, operator):
    job_id = queue(operator, "Draft a LinkedIn post about missing evidence.")
    no_call = Mock(side_effect=AssertionError("Missing evidence must stop before drafting."))
    missing = Mock(side_effect=FileNotFoundError)
    job = aos_jobs.execute(install, job_id, modelport=no_call, brain_read=missing, perform=no_call)
    assert job["status"] == "waiting_input" and job["failure_class"] == "marketing_context_missing"
    assert job["usage"]["model_calls"] == 0 and not job["artifacts"]
    no_call.assert_not_called()


@pytest.mark.parametrize(("draft", "failure"), [
    ({**DRAFT, "claims": [{**DRAFT["claims"][0], "quote": "These words are not in the source."}]}, "validation_failed"),
    ({**DRAFT, "hook": "I saved a client from a broken handoff."}, "editorial_review_required"),
    ({**DRAFT, "hook": "Visit https://example.test/private for the handoff."}, "editorial_review_required"),
])
def test_unresolved_claim_or_unsafe_copy_stops_before_artifact(install, operator, draft, failure):
    job_id = queue(operator, "Draft a LinkedIn post about enquiry handoffs.")
    job = aos_jobs.execute(install, job_id, modelport=Mock(return_value=response(draft)), brain_read=read)
    assert job["failure_class"] == failure
    assert job["usage"]["model_calls"] == 1
    assert not job["artifacts"] and not job["effects"]
    assert marketing.repetition(DRAFT["body"], install) == {"status": "unavailable", "checked": 0, "matches": []}

def test_marketing_dashboard_reads_and_edits_only_the_owning_job(install, operator, monkeypatch):
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    monkeypatch.setenv("AOS_ROOT", str(install))
    from dashboard.backend import main as backend

    monkeypatch.setattr(backend, "BASE_DIR", install)
    job_id = queue(operator, "Draft a LinkedIn post about enquiry handoffs.")
    job = aos_jobs.load(install, job_id)
    job["executor"]["capability_owner"] = backend._david_dashboard_artifact_scope(
        backend._david_member({"workspace": "ttros-operator", "user": "owner"}), "marketing")
    aos_jobs.save(install, job)
    job = aos_jobs.execute(install, job_id, modelport=Mock(return_value=response(DRAFT)), brain_read=read)
    assert job["status"] == "done", job["detail"]

    def principal(request):
        user = request.headers.get("x-fixture-user")
        if not user:
            raise HTTPException(401, "Fixture authentication required")
        return {"workspace": "ttros-operator", "user": user, "method": "fixture"}

    monkeypatch.setattr(backend.DASHBOARD_IDENTITY, "principal", principal)
    client = TestClient(backend.app)
    access = {"x-fixture-user": "owner"}
    assert client.get("/api/david/jobs?department=marketing").json() == {"jobs": []}
    denied = client.get(f"/api/david/jobs/{job_id}", headers={"x-fixture-user": "foreign"})
    assert denied.status_code == 404
    rows = client.get("/api/david/jobs?department=marketing", headers=access).json()["jobs"]
    assert [row["id"] for row in rows] == [job_id]
    rendered = client.get(f"/api/david/jobs/{job_id}", headers=access).json()
    assert rendered["result"]["output"]["value"]["review"]["publication_state"] == "held"

    url = f"/api/david/jobs/{job_id}/marketing-draft"
    data = {"revision": 0, "text": "An operator revision."}
    assert client.patch(url, json=data, headers=access).status_code == 403
    headers = {"x-ttros-connections": "1", **access}
    assert client.patch(url, json=data, headers={**headers, "x-fixture-user": "foreign"}).status_code == 404
    saved = client.patch(url, json=data, headers=headers)
    assert saved.json() == {"revision": 1, "text": data["text"], "publication_state": "held"}
