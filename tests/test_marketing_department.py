"""LinkedIn Job integration and held-draft review, without a provider or connector.

Deferred, not deleted: four conversation-level tests (held draft with owner edits, missing positioning, unresolved claim or unsafe copy,
and dashboard edit scope) drive David's pre-model marketing dispatch, which belongs to the department-scoped David backlog that this export
does not carry. They also fail on the private main tree. They return with that dispatch.
"""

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
