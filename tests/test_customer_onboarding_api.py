"""The owner-only onboarding API through the real Dashboard app, the real identity store and the real Jobs artifact route."""
import base64
import json
import time
from hashlib import sha256
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import aos_jobs
import customer_onboarding as co
import onboarding_sources as src
from tests.test_customer_onboarding import (A_PAGES, ANSWERS_A, OLD_BRIEF, SITE_B, Install, a, b, fixture_fetcher, make_install,  # noqa: F401
                                            read_from, run_job)


@pytest.fixture
def backend(a, monkeypatch):
    from dashboard.backend import main
    from dashboard_identity import Identity

    monkeypatch.setenv("AOS_ROOT", str(a.root))
    monkeypatch.setattr(main, "BASE_DIR", a.root)
    store = Identity(a.root, local=True)  # a real identity store inside this installation
    monkeypatch.setattr(main.DASHBOARD_IDENTITY, "path", store.path)
    monkeypatch.setattr(main.DASHBOARD_IDENTITY, "local", True)
    real = src.fetch_site
    monkeypatch.setattr(src, "fetch_site", lambda url, fetcher=None, **kw: real(url, fetcher=fixture_fetcher(A_PAGES)))
    indexed = []
    import aos_embeddings
    import aos_entity_index
    import aos_indexer

    monkeypatch.setattr(aos_indexer, "index_one", lambda path: indexed.append(path) or {"status": "success"})
    monkeypatch.setattr(aos_entity_index, "ensure_current", lambda *a, **k: None)
    monkeypatch.setattr(aos_embeddings, "safe_refresh", lambda *a, **k: None)
    monkeypatch.setattr(co, "process_intake", Mock(return_value={"ingested": [], "failed": [], "pending": 0}))
    main.indexed = indexed
    return main


def headers(main, user=None):
    return {"origin": main.DASHBOARD_IDENTITY.origin, "x-ttros-connections": "1", "sec-fetch-site": "same-origin"}


def post(client, main, path, body=None, **kw):
    return client.post("/api/onboarding" + path, json=body if body is not None else {}, headers=headers(main), **kw)


def test_the_whole_owner_path_over_http_ends_in_a_verified_downloadable_package(backend, a):
    main = backend
    client = TestClient(main.app)
    first = client.get("/api/onboarding/status")
    assert first.status_code == 200 and first.json()["next_step"] == "company" and first.headers["cache-control"] == "private, no-store"
    assert post(client, main, "/profile", {"company_name": "Example Harbour Studio", "website": "example.com", "country": "GB",
                                           "timezone": "Europe/London", "industry": "Workplace training"}).status_code == 200
    site = post(client, main, "/website", {})
    assert site.status_code == 200 and site.json()["pages"] == 2
    upload = post(client, main, "/upload", {"filename": "brief-2025.txt", "content_base64": base64.b64encode(OLD_BRIEF).decode()})
    assert upload.status_code == 200 and not upload.json()["duplicate"]
    status = client.get("/api/onboarding/status").json()
    assert status["conflicts"] == ["brand.accent"]
    teal = next(c["id"] for c in status["facts"]["brand.accent"]["candidates"] if c["value"] == "#2C786C")
    assert post(client, main, "/choose", {"key": "brand.accent", "candidate_id": teal}).status_code == 200
    for key, value in ANSWERS_A.items():
        assert post(client, main, "/answer", {"key": key, "value": value}).status_code == 200
    assert post(client, main, "/confirm", {}).json()["confirmed"]
    built = post(client, main, "/candidates").json()
    brand, voice = built["brand"]["revision"], built["voice"]["revision"]
    assert brand and voice
    preview = client.get("/api/onboarding/status").json()["brand"]["preview"]
    assert preview["status"] == "candidate" and preview["palette"]["olive"] == "#123047"
    stale = post(client, main, "/approve", {"brand_revision": "0" * 64, "hlp_revision": voice})
    assert stale.status_code == 409 and stale.json()["detail"]["failure_class"] == "revision_stale"
    approved = post(client, main, "/approve", {"brand_revision": brand, "hlp_revision": voice})
    assert approved.status_code == 200, approved.text
    assert main.indexed and all(str(a.vault) in path for path in main.indexed)  # Brain notes were indexed, in this vault only
    queued = post(client, main, "/deliverable")
    assert queued.status_code == 200, queued.text
    job_id = queued.json()["job_id"]
    assert post(client, main, "/deliverable").json()["job_id"] == job_id  # a second click is the same Job
    job = run_job(a, job_id)
    assert job["status"] == "done", (job["failure_class"], job["detail"])
    done = client.get("/api/onboarding/status").json()
    assert done["complete"] is True and done["deliverable"]["state"] == "ready" and done["deliverable"]["job_id"] == job_id
    cover = next(f for f in done["deliverable"]["files"] if f["name"] == "cover.png")
    served = client.get(cover["href"])
    assert served.status_code == 200 and sha256(served.content).hexdigest() == cover["sha256"]
    assert served.headers["x-content-type-options"] == "nosniff" and "sandbox" in served.headers["content-security-policy"]
    summary = client.get("/api/setup/status").json()["onboarding"]
    assert summary == {"started": True, "complete": True, "timezone": "Europe/London", "next_step": None}


def test_only_the_verified_owner_can_read_or_change_onboarding(backend, a, monkeypatch):
    from dashboard_identity import COOKIE, digest

    main = backend
    client = TestClient(main.app)
    # A customer's own Google workspace session is not this installation's owner.
    store = main.DASHBOARD_IDENTITY
    who = store.resolve({"sub": "g-123", "email": "someone@example.test"})
    token = "t" * 40
    with store.db() as db:
        db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), who["user"], who["workspace"], time.time() + 600))
    guest = TestClient(main.app, cookies={COOKIE: token})
    assert guest.get("/api/onboarding/status").status_code == 403
    assert guest.post("/api/onboarding/profile", json={}, headers=headers(main)).status_code == 403
    assert guest.post("/api/onboarding/approve", json={"brand_revision": "a" * 64, "hlp_revision": "b" * 64}, headers=headers(main)).status_code == 403
    # An expired or unknown session is refused, not downgraded to the local owner.
    assert TestClient(main.app, cookies={COOKIE: "x" * 40}).get("/api/onboarding/status").status_code in (401, 403)
    # Same-origin proof is required for every change.
    for bad in ({}, {"origin": "https://evil.example", "x-ttros-connections": "1"}, {"origin": main.DASHBOARD_IDENTITY.origin},
                {"origin": main.DASHBOARD_IDENTITY.origin, "x-ttros-connections": "1", "sec-fetch-site": "cross-site"}):
        assert client.post("/api/onboarding/answer", json={"key": "services", "value": "x"}, headers=bad).status_code == 403
    assert not (a.root / co.STATE).exists()
    # Forged identity headers do not make a caller the owner once local preview is off.
    monkeypatch.setattr(main.DASHBOARD_IDENTITY, "local", False)
    forged = {"Tailscale-User-Login": "owner-a@example.test", "Cf-Access-Authenticated-User-Email": "owner-a@example.test"}
    assert client.get("/api/onboarding/status", headers=forged).status_code in (401, 403)
    assert client.post("/api/onboarding/answer", json={"key": "services", "value": "x"}, headers={**headers(main), **forged}).status_code in (401, 403)
    monkeypatch.setattr(main.DASHBOARD_IDENTITY, "local", True)
    assert client.get("/api/onboarding/status", headers={"host": "customer.example.com", **forged}).status_code in (401, 403)
    assert not (a.root / co.STATE).exists()


def test_input_limits_and_unsafe_urls_are_refused_at_the_edge(backend):
    main = backend
    client = TestClient(main.app)
    assert post(client, main, "/answer", {"key": "services", "value": "x" * 2000}).status_code == 422
    assert post(client, main, "/answer", {"key": "not_a_question", "value": "x"}).status_code == 422
    assert post(client, main, "/upload", {"filename": "x.txt", "content_base64": "!!not base64!!"}).status_code == 422
    assert post(client, main, "/upload", {"filename": "x.bin", "content_base64": base64.b64encode(b"\x00\x01\x02\xff" * 10).decode()}).status_code == 422
    assert post(client, main, "/profile", {"company_name": "Example Harbour Studio", "website": "http://169.254.169.254", "country": "GB",
                                           "timezone": "Europe/London", "industry": "Training"}).status_code == 422
    assert post(client, main, "/asset", {"role": "logo", "candidate_url": "http://127.0.0.1/logo.png", "rights": "owned", "provenance": "x"}).status_code == 422
    assert post(client, main, "/approve", {"brand_revision": "x" * 100, "hlp_revision": "y"}).status_code == 422
    assert post(client, main, "/deliverable").status_code == 409  # nothing approved yet: refused, no Job
    assert not aos_jobs.list_jobs(main.BASE_DIR, limit=None)


def test_a_second_owner_cannot_download_the_first_owners_package(backend, a, monkeypatch):
    main = backend
    from tests.test_customer_onboarding import approved_install

    approved_install(a)
    queued = co.queue_first_deliverable(a.root, owner_scope=main._david_dashboard_artifact_scope(
        main._david_member({"workspace": "local-preview", "user": "local-operator"}), "onboarding"))
    job = run_job(a, queued["job_id"])
    assert job["status"] == "done"

    def principal(request):
        user = request.headers.get("x-fixture-user")
        if not user:
            raise main.HTTPException(401, "Fixture authentication required")
        return {"workspace": "ttros-operator", "user": user, "method": "fixture"}

    monkeypatch.setattr(main.DASHBOARD_IDENTITY, "principal", principal)
    client = TestClient(main.app)
    url = f"/api/david/jobs/{job['id']}/artifacts/cover.png"
    assert client.get(url, headers={"x-fixture-user": "local-operator"}).status_code == 404  # different workspace string: not the owner
    assert client.get(url, headers={"x-fixture-user": "another-owner"}).status_code == 404
    assert client.get("/api/onboarding/status", headers={"x-fixture-user": "another-owner"}).status_code == 200  # an operator of this installation
    # Behind a proxy the Host is the public name: the local-preview fallback must not apply.
    assert client.get("/api/onboarding/status", headers={"host": "customer.example.com"}).status_code == 401


def test_status_polling_resumes_intake_left_pending_by_a_restart(backend, a):
    main = backend
    client = TestClient(main.app)
    post(client, main, "/profile", {"company_name": "Example Harbour Studio", "website": "example.com", "country": "GB",
                                    "timezone": "Europe/London", "industry": "Training"})
    co.add_website(a.root, actor="owner", fetcher=fixture_fetcher(A_PAGES))
    co.process_intake.reset_mock()
    status = client.get("/api/onboarding/status").json()
    assert status["intake_resumed"] is True and status["sources"]["counts"]["pending"] == 2
    for _ in range(50):
        if co.process_intake.called:
            break
        time.sleep(0.05)
    co.process_intake.assert_called_once()
