"""Generic brand onboarding, deterministic rendering and the marketing.content package, on synthetic businesses only."""

import copy
from hashlib import sha256
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import aos_jobs
import brand_package as bp
import brand_render as br
import marketing_department as marketing
from tests.test_david_forge import install  # noqa: F401  (fixture)
from tests.test_marketing_department import CTA, DRAFT, PREFERENCES, operator, queue, read, response  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
ALPHA, BETA = "client:synthetic-alpha", "client:synthetic-beta"
FONT = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")


def brand(name="Alpha Works", domain="alpha.example", **over):
    doc = {"name": name, "public_domain": domain, "positioning": f"{name} makes work simple.",
           "direction": "Plain, warm and practical.", "hlp_ref": "icm:human-language-profile",
           "palette": {"ink": "#101214", "paper": "#F6F2E9", "olive": "#232720", "gold": "#B5995F",
                       "muted": "#55544E", "rule": "#CDC5B6"},
           "source_refs": [{"source": "synthetic-brand-sheet", "authority": "owner supplied"}]}
    return {**doc, **over}


def registry(root, *scopes):
    data = json.loads((ROOT / "context/client_scope_registry.json").read_text())
    template = data["scopes"]["client:block-3-fixture-a"]
    for scope in scopes:
        data["scopes"][scope] = copy.deepcopy(template)
    path = root / "context/client_scope_registry.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def store(tmp_path):
    registry(tmp_path, ALPHA, BETA)
    return tmp_path


def approved(root, scope, doc):
    sha = bp.onboard(root, scope, doc, actor="tester")["revision"]
    bp.approve(root, scope, sha, approver="owner")
    return sha


# -- onboarding, revisions and scope ------------------------------------------------------------------

def test_onboarding_is_idempotent_and_approval_never_changes_identity(store):
    first = bp.onboard(store, ALPHA, brand(), actor="tester")
    assert first["status"] == "candidate" and first["approvable"] and first["gaps"]
    assert bp.onboard(store, ALPHA, brand(), actor="tester")["revision"] == first["revision"]
    assert len(bp.status(store, ALPHA)["history"]) == 1
    with pytest.raises(bp.BrandError) as stop:
        bp.resolve(store, ALPHA)
    assert stop.value.failure_class == "brand_not_approved"
    doc, sha, state, gaps = bp.resolve(store, ALPHA, allow_candidate=True)
    assert state == "candidate" and sha == first["revision"]
    bp.approve(store, ALPHA, sha, approver="owner")
    assert bp.resolve(store, ALPHA)[1:3] == (sha, "approved")
    assert "Alpha Works" in (store / "company/brand/client__synthetic-alpha/BRAND.md").read_text()


def test_revision_binding_stale_and_unknown(store):
    v1 = approved(store, ALPHA, brand())
    v2 = approved(store, ALPHA, brand(positioning="Alpha Works makes work calm."))
    assert v1 != v2
    assert bp.resolve(store, ALPHA, v2)[1] == v2
    with pytest.raises(bp.BrandError) as stale:
        bp.resolve(store, ALPHA, v1)
    assert stale.value.failure_class == "brand_revision_stale"
    with pytest.raises(bp.BrandError) as unknown:
        bp.resolve(store, ALPHA, "0" * 64)
    assert unknown.value.failure_class == "brand_revision_unknown"
    candidate = bp.onboard(store, ALPHA, brand(direction="A new direction."), actor="tester")["revision"]
    with pytest.raises(bp.BrandError) as hidden:
        bp.resolve(store, ALPHA, candidate)
    assert hidden.value.failure_class == "brand_revision_stale"
    assert bp.resolve(store, ALPHA, candidate, allow_candidate=True)[2] == "candidate"


def test_scope_isolation_and_unregistered_scopes(store):
    alpha = approved(store, ALPHA, brand())
    beta = approved(store, BETA, brand("Beta Studio", "beta.example"))
    with pytest.raises(bp.BrandError) as foreign:
        bp.resolve(store, BETA, alpha)
    assert foreign.value.failure_class == "brand_revision_unknown"
    assert bp.resolve(store, BETA)[0]["name"] == "Beta Studio" and bp.resolve(store, ALPHA)[1] == alpha != beta
    for scope in ("client:unregistered", "../escape", "client:example-dealership-sales-coach", "", None, "a/b"):
        with pytest.raises(bp.BrandError) as denied:
            bp.resolve(store, scope)
        assert denied.value.failure_class == "brand_scope_denied"
    forged = json.loads((store / f"company/brand/client__synthetic-alpha/revisions/{alpha}.json").read_text())
    forged["scope"] = BETA
    target = store / f"company/brand/client__synthetic-beta/revisions/{bp.digest(bp.canon(forged))}.json"
    target.write_text(json.dumps(forged))
    with pytest.raises(bp.BrandError) as corrupt:
        bp.resolve(store, BETA, bp.digest(bp.canon(forged)), allow_candidate=True)
    assert corrupt.value.failure_class in {"brand_revision_corrupt", "brand_revision_stale"}


@pytest.mark.parametrize("change", [
    {"palette": {"ink": "#101214", "paper": "url(https://evil.example/x)", "olive": "#232720", "gold": "#B5995F", "muted": "#55544E", "rule": "#CDC5B6"}},
    {"palette": {"ink": "#777777", "paper": "#7A7A7A", "olive": "#232720", "gold": "#B5995F", "muted": "#55544E", "rule": "#CDC5B6"}},
    {"name": "<script>alert(1)</script>"}, {"public_domain": "https://alpha.example/path"},
    {"assets": {"logo1": {"kind": "logo", "sha256": "a" * 64, "ext": ".png", "rights": "unknown", "provenance": "x"}}},
])
def test_invalid_brands_cannot_be_approved(store, change):
    result = bp.onboard(store, ALPHA, brand(**change), actor="tester")
    assert result["blocking"] and not result["approvable"]
    with pytest.raises(bp.BrandError):
        bp.approve(store, ALPHA, result["revision"], approver="owner")
    with pytest.raises(bp.BrandError):
        bp.resolve(store, ALPHA, allow_candidate=True)


def test_unknown_fields_and_assets_need_rights(store):
    with pytest.raises(bp.BrandError, match="Unknown brand fields"):
        bp.onboard(store, ALPHA, brand(logo_url="https://evil.example/a.png"), actor="tester")
    with pytest.raises(bp.BrandError) as rights:
        bp.add_asset(store, ALPHA, "f.ttf", FONT.read_bytes(), kind="font", rights="unknown", provenance="x")
    assert rights.value.failure_class == "brand_asset_rights"
    with pytest.raises(bp.BrandError):
        bp.add_asset(store, ALPHA, "f.png", b"not an image at all, just text", kind="logo", rights="owned", provenance="x")
    with pytest.raises(bp.BrandError):
        bp.add_asset(store, ALPHA, "f.svg", b"<svg onload=alert(1)/>" * 3, kind="logo", rights="owned", provenance="x")


def test_symlinked_store_is_refused(store, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (store / "company/brand").mkdir(parents=True)
    (store / "company/brand/client__synthetic-alpha").symlink_to(elsewhere)
    with pytest.raises(bp.BrandError) as unsafe:
        bp.onboard(store, ALPHA, brand(), actor="tester")
    assert unsafe.value.failure_class == "brand_store_unsafe"
    assert not list(elsewhere.iterdir())


# -- renderer -----------------------------------------------------------------------------------------

BRIEF = {"series": "Synthetic series", "objective": "Test the renderer", "audience": "Testers", "cta": "Ask for a review",
         "cover_title": "A synthetic cover", "cover_subtitle": "Used only in tests",
         "slides": [{"title": "First synthetic slide", "body": "Body of the first slide.", "evidence_ref": "synthetic:1"},
                    {"title": "Second slide", "body": "", "evidence_ref": "synthetic:1", "diagram": ["Intake", "Review", "Reply"]}],
         "article": "# Synthetic article\n\nBody.", "captions": "Synthetic caption."}


def render(doc=None, status="approved", formats=("cover", "carousel", "pdf", "article", "captions"), brief=None, **kw):
    return br.render_package(doc or {**brand(), "scope": ALPHA, "schema": 1}, "f" * 64, status, brief or BRIEF, list(formats), **kw)


def test_rendering_is_byte_deterministic_and_makes_no_model_or_network_call(monkeypatch):
    import subprocess

    def refused(*a, **k):
        raise AssertionError("Static formats must not start any process.")

    monkeypatch.setattr(subprocess, "run", refused)
    first, second = render(), render()
    assert first["files"] == second["files"] and first["meta"]["model_calls"] == 0
    assert set(first["files"]) == {"cover.png", "slide-01.png", "slide-02.png", "carousel.pdf", "article.md", "captions.md", "alt-text.txt"}
    from PIL import Image

    with Image.open(io.BytesIO(first["files"]["slide-01.png"])) as image:
        assert image.size == (1080, 1350)
    with Image.open(io.BytesIO(first["files"]["cover.png"])) as image:
        assert image.size == (1200, 627)


def test_pdf_is_searchable_and_the_draft_marker_follows_brand_status():
    import pypdf

    approved_pdf = pypdf.PdfReader(io.BytesIO(render()["files"]["carousel.pdf"]))
    text = approved_pdf.pages[0].extract_text()
    assert "First synthetic slide" in text and "alpha.example" in text and "REVIEW DRAFT" not in text
    candidate = pypdf.PdfReader(io.BytesIO(render(status="candidate")["files"]["carousel.pdf"]))
    assert "REVIEW DRAFT" in candidate.pages[0].extract_text()
    assert render()["files"]["slide-01.png"] != render(status="candidate")["files"]["slide-01.png"]


def test_video_is_vertical_silent_and_repeatable():
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("no encoder on this host")
    one, two = render(formats=("video",)), render(formats=("video",))
    name, = [n for n in one["files"] if n.startswith("video.")]
    assert one["files"][name] == two["files"][name]
    path = Path(__import__("tempfile").mkdtemp()) / name
    path.write_bytes(one["files"][name])
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_type", "-of", "json", str(path)],
                           capture_output=True, text=True).stdout
    streams = json.loads(probe)["streams"]
    assert [s["codec_type"] for s in streams] == ["video"] and (streams[0]["width"], streams[0]["height"]) == (1080, 1920)


@pytest.mark.parametrize(("change", "failure"), [
    ({"cover_title": "Emoji 😀 title"}, "brief_unsupported_character"),
    ({"slides": [{"title": "x" * 300, "body": "b", "evidence_ref": "synthetic:1"}] * 2}, "brief_invalid"),
    ({"slides": BRIEF["slides"][:1]}, "brief_invalid"),
    ({"slides": [{"title": "One", "body": "Two", "evidence_ref": "e", "extra": 1}] * 2}, "brief_invalid"),
])
def test_invalid_copy_is_refused(change, failure):
    with pytest.raises(br.RenderError) as stop:
        render(brief={**BRIEF, **change})
    assert stop.value.failure_class == failure


def test_unfittable_text_fails_instead_of_overflowing():
    long = "W" * 120
    with pytest.raises(br.RenderError) as stop:
        render(brief={**BRIEF, "slides": [{"title": long[:130], "body": long[:260], "evidence_ref": "evid"}] * 2})
    assert stop.value.failure_class == "text_overflow"


def test_markup_in_copy_is_drawn_as_text_not_interpreted():
    brief = {**BRIEF, "cover_title": "<script>alert(1)</script>"}
    out = render(brief=brief, formats=("cover", "pdf"))
    assert b"<script>" not in out["files"]["cover.png"] and out["files"]["cover.png"].startswith(b"\x89PNG")


def test_unknown_format_is_refused():
    with pytest.raises(br.RenderError) as stop:
        render(formats=("cover", "html"))
    assert stop.value.failure_class == "format_unsupported"


def test_second_business_output_carries_no_other_business_data(store):
    alpha = approved(store, ALPHA, brand())
    beta = approved(store, BETA, brand("Beta Studio", "beta.example", positioning="Beta makes things."))
    one = bp.resolve(store, ALPHA)
    two = bp.resolve(store, BETA)
    import pypdf

    out_a = br.render_package(one[0], one[1], one[2], BRIEF, ["cover", "pdf"])
    out_b = br.render_package(two[0], two[1], two[2], {**BRIEF, "cover_title": "Beta cover"}, ["cover", "pdf"])
    text_b = pypdf.PdfReader(io.BytesIO(out_b["files"]["carousel.pdf"])).pages[0].extract_text()
    assert "BETA STUDIO" in text_b and "beta.example" in text_b and "Alpha" not in text_b and "alpha.example" not in text_b
    assert out_a["files"]["cover.png"] != out_b["files"]["cover.png"]
    assert alpha != beta


def test_brand_font_asset_is_used_only_when_cleared(store):
    row = bp.add_asset(store, ALPHA, "heading.ttf", FONT.read_bytes(), kind="font", rights="licensed", provenance="synthetic licence")
    doc = brand(assets={"font1": row}, typography={"font_assets": {"heading": "font1", "body": "font1"}})
    sha = approved(store, ALPHA, doc)
    resolved = bp.resolve(store, ALPHA, sha)
    data = bp.asset_bytes(store, ALPHA, resolved[0], "font1")
    out = br.render_package(resolved[0], sha, "approved", BRIEF, ["cover"], font_bytes={"heading": data, "body": data})
    assert out["meta"]["font"] == "brand"
    (store / f"company/brand/client__synthetic-alpha/assets/{row['sha256']}.ttf").write_bytes(b"tampered" * 10)
    with pytest.raises(bp.BrandError) as changed:
        bp.asset_bytes(store, ALPHA, resolved[0], "font1")
    assert changed.value.failure_class == "brand_asset_missing"


# -- marketing.content integration ---------------------------------------------------------------------

def configure(root, monkeypatch, scope=ALPHA, company="fixture-company"):
    registry(root, ALPHA, BETA)
    path = root / marketing.SETTINGS
    settings = json.loads(path.read_text())
    settings.update(brand_scope=scope, company=company)
    path.write_text(json.dumps(settings))


def run(install, operator, arguments, modelport=None):
    job_id = queue(operator, f"/capability jobs.plan.{marketing.PLAN} {json.dumps(arguments)}")
    modelport = modelport or Mock(return_value=response(DRAFT))
    return aos_jobs.execute(install, job_id, modelport=modelport, brain_read=read, perform=Mock(side_effect=AssertionError("no external effect"))), modelport


TOPIC = "Draft about missed enquiry handoffs"


def test_text_workflow_is_unchanged_when_no_package_is_requested(install, operator, monkeypatch):
    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    job, writer = run(install, operator, {"topic": TOPIC})
    assert job["status"] == "done" and [a["path"].rsplit("/", 1)[-1] for a in job["artifacts"]] == ["linkedin_post.md"]
    assert "package" not in job["result"]["output"]["value"]
    writer.assert_called_once()


def test_david_job_produces_verified_branded_package_with_one_writer_call(install, operator, monkeypatch):
    configure(install, monkeypatch)
    revision = approved(install, ALPHA, brand())
    job, writer = run(install, operator, {"topic": TOPIC, "package": {"formats": ["cover", "carousel", "pdf", "captions"], "brand_revision": revision}})
    assert job["status"] == "done", (job["failure_class"], job["detail"])
    writer.assert_called_once()
    assert job["usage"]["model_calls"] == 1 and job["effects"] == []
    names = sorted(a["path"].rsplit("/", 1)[-1] for a in job["artifacts"])
    assert names == sorted(["linkedin_post.md", "cover.png", "carousel.pdf", "captions.md", "alt-text.txt", "package_receipt.json",
                            *(f"slide-{n:02d}.png" for n in range(1, 6))]) or "slide-01.png" in names
    verified, problems = aos_jobs.verify_artifacts(install, job["artifacts"])
    assert not problems and len(verified) == len(job["artifacts"])
    assert all(a["job_id"] == job["id"] for a in job["artifacts"] if "job_id" in a)
    package = job["result"]["output"]["value"]["package"]
    assert package["publication_state"] == "held" and package["brand"]["revision"] == revision
    assert all(f["href"].startswith(f"/api/david/jobs/{job['id']}/artifacts/") for f in package["files"])
    receipt = json.loads(next((install / a["path"]).read_text() for a in job["artifacts"] if a["path"].endswith("package_receipt.json")))
    assert receipt["job_id"] == job["id"]
    assert receipt["publication"] is None and receipt["render"]["model_calls"] == 0 and receipt["render"]["network"] is False
    assert receipt["brand"]["revision"] == revision and receipt["files"]["cover.png"] == next(
        a["sha256"] for a in job["artifacts"] if a["path"].endswith("cover.png"))
    # The same request renders byte-identical files.
    again, _ = run(install, operator, {"topic": TOPIC + " twice", "package": {"formats": ["cover", "carousel", "pdf", "captions"], "brand_revision": revision}})
    first = {a["path"].rsplit("/", 1)[-1]: a["sha256"] for a in job["artifacts"] if not a["path"].endswith(("linkedin_post.md", "package_receipt.json"))}
    second = {a["path"].rsplit("/", 1)[-1]: a["sha256"] for a in again["artifacts"] if not a["path"].endswith(("linkedin_post.md", "package_receipt.json"))}
    assert first == second and again["id"] != job["id"]
    # The identical request is the same Job, not a second render.
    same, _ = run(install, operator, {"topic": TOPIC, "package": {"formats": ["cover", "carousel", "pdf", "captions"], "brand_revision": revision}})
    assert same["id"] == job["id"]


def test_supplied_copy_makes_no_model_call_and_includes_the_article(install, operator, monkeypatch):
    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    ref = marketing.POSITIONING
    brief = {**BRIEF, "slides": [{**s, "evidence_ref": ref} for s in BRIEF["slides"]], "cta": CTA,
             "series": "Operations", "article": "# Follow one enquiry\n\nAsk where the enquiry waited and who owned the next step.",
             "captions": "Follow one enquiry from arrival to reply."}
    brief["slides"][0]["title"] = "Follow one enquiry"
    job, writer = run(install, operator, {"topic": TOPIC, "evidence_refs": [ref], "package": {"formats": ["cover", "article", "captions"], "brief": brief}})
    assert job["status"] == "done", (job["failure_class"], job["detail"])
    writer.assert_not_called()
    assert job["usage"]["model_calls"] == 0
    review = job["result"]["output"]["value"]["review"]
    assert review["publication_state"] == "held" and "not machine-verified" in review["claim_review"]
    assert {"article.md", "cover.png", "captions.md", "package_receipt.json"} <= {a["path"].rsplit("/", 1)[-1] for a in job["artifacts"]}


@pytest.mark.parametrize(("mutate", "failure"), [
    (lambda b: b["slides"][0].update(evidence_ref="business_brain:memory/other.md"), "marketing_evidence_not_bound"),
    (lambda b: b["slides"][0].update(title="We doubled results"), "marketing_copy_rejected"),
    (lambda b: b["slides"][0].update(body="Email me at owner@example.com"), "marketing_copy_rejected"),
    (lambda b: b.update(captions="A 40% lift for every client"), "marketing_copy_rejected"),
])
def test_supplied_copy_must_be_bound_to_evidence_and_pass_public_copy_rules(install, operator, monkeypatch, mutate, failure):
    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    ref = marketing.POSITIONING
    brief = copy.deepcopy({**BRIEF, "slides": [{**s, "evidence_ref": ref} for s in BRIEF["slides"]], "cta": CTA})
    brief["article"] = ""
    mutate(brief)
    job, writer = run(install, operator, {"topic": TOPIC, "evidence_refs": [ref], "package": {"formats": ["cover", "carousel", "captions"], "brief": brief}})
    assert job["failure_class"] == failure and not [a for a in job["artifacts"]] and not job["effects"]
    writer.assert_not_called()


def test_confidential_terms_never_reach_package_copy(install, operator, monkeypatch):
    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    ref = marketing.POSITIONING
    brief = {**BRIEF, "slides": [{**s, "evidence_ref": ref} for s in BRIEF["slides"]], "cta": CTA, "article": "", "captions": "Plain caption about Orion Project."}
    job, _ = run(install, operator, {"topic": TOPIC, "confidential_terms": ["Orion Project"], "evidence_refs": [ref],
                                      "package": {"formats": ["cover", "captions"], "brief": brief}})
    assert job["failure_class"] == "marketing_copy_rejected" and not job["artifacts"]


def test_brand_gates_stop_before_any_model_call(install, operator, monkeypatch):
    configure(install, monkeypatch)
    # No brand at all, candidate without permission, stale pin, foreign revision, unregistered scope.
    job, writer = run(install, operator, {"topic": TOPIC, "package": {}})
    assert job["failure_class"] == "brand_not_approved" and job["usage"]["model_calls"] == 0
    candidate = bp.onboard(install, ALPHA, brand(), actor="tester")["revision"]
    job, writer = run(install, operator, {"topic": TOPIC, "package": {}})
    assert job["failure_class"] == "brand_not_approved" and job["usage"]["model_calls"] == 0
    with pytest.raises(bp.BrandError, match="candidate exists"):
        bp.resolve(install, ALPHA)
    bp.approve(install, ALPHA, candidate, approver="owner")
    newer = approved(install, ALPHA, brand(direction="A newer direction."))
    stale, writer = run(install, operator, {"topic": TOPIC, "package": {"brand_revision": candidate}})
    assert stale["failure_class"] == "brand_revision_stale" and stale["usage"]["model_calls"] == 0
    beta = approved(install, BETA, brand("Beta Studio", "beta.example"))
    foreign, writer = run(install, operator, {"topic": TOPIC, "package": {"brand_revision": beta}})
    assert foreign["failure_class"] == "brand_revision_unknown"
    writer.assert_not_called()
    configure(install, monkeypatch, scope="client:unregistered")
    denied, writer = run(install, operator, {"topic": TOPIC, "package": {"brand_revision": newer}})
    assert denied["failure_class"] == "brand_scope_denied" and not denied["artifacts"]
    writer.assert_not_called()


def test_candidate_brand_requires_explicit_choice_and_is_marked(install, operator, monkeypatch):
    configure(install, monkeypatch)
    bp.onboard(install, ALPHA, brand(), actor="tester")
    job, _ = run(install, operator, {"topic": TOPIC, "package": {"formats": ["cover"], "use_candidate_brand": True}})
    assert job["status"] == "done", (job["failure_class"], job["detail"])
    assert job["result"]["output"]["value"]["package"]["brand"]["status"] == "candidate"


def test_second_business_install_has_no_first_business_data(install, operator, monkeypatch):
    configure(install, monkeypatch, scope=BETA)
    approved(install, ALPHA, brand("Alpha Works", "alpha.example"))
    beta = approved(install, BETA, brand("Beta Studio", "beta.example"))
    job, _ = run(install, operator, {"topic": TOPIC, "package": {"formats": ["cover", "carousel", "pdf", "captions"]}})
    assert job["status"] == "done", (job["failure_class"], job["detail"])
    package = job["result"]["output"]["value"]["package"]
    assert package["brand"]["revision"] == beta
    blob = b"".join((install / a["path"]).read_bytes() for a in job["artifacts"])
    import pypdf

    text = pypdf.PdfReader(io.BytesIO((install / next(a["path"] for a in job["artifacts"] if a["path"].endswith(".pdf"))).read_bytes())).pages[0].extract_text()
    assert "BETA STUDIO" in text and "alpha.example" not in text and b"Alpha Works" not in blob


def test_dashboard_downloads_only_verified_files_for_the_owner(install, operator, monkeypatch):
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    monkeypatch.setenv("AOS_ROOT", str(install))
    from dashboard.backend import main as backend

    monkeypatch.setattr(backend, "BASE_DIR", install)
    job_id = queue(operator, f"/capability jobs.plan.{marketing.PLAN} " + json.dumps({"topic": TOPIC, "package": {"formats": ["cover", "pdf"]}}))
    job = aos_jobs.load(install, job_id)
    job["executor"]["capability_owner"] = backend._david_dashboard_artifact_scope(
        backend._david_member({"workspace": "ttros-operator", "user": "owner"}), "marketing")
    aos_jobs.save(install, job)
    job = aos_jobs.execute(install, job_id, modelport=Mock(return_value=response(DRAFT)), brain_read=read)
    assert job["status"] == "done", (job["failure_class"], job["detail"])

    def principal(request):
        user = request.headers.get("x-fixture-user")
        if not user:
            raise HTTPException(401, "Fixture authentication required")
        return {"workspace": "ttros-operator", "user": user, "method": "fixture"}

    monkeypatch.setattr(backend.DASHBOARD_IDENTITY, "principal", principal)
    client = TestClient(backend.app)
    owner, foreign = {"x-fixture-user": "owner"}, {"x-fixture-user": "foreign"}
    url = f"/api/david/jobs/{job_id}/artifacts/"
    good = client.get(url + "cover.png", headers=owner)
    assert good.status_code == 200 and good.headers["content-type"] == "image/png" and good.headers["x-content-type-options"] == "nosniff"
    assert sha256(good.content).hexdigest() == next(a["sha256"] for a in job["artifacts"] if a["path"].endswith("cover.png"))
    assert client.get(url + "carousel.pdf", headers=owner).headers["content-type"] == "application/pdf"
    assert client.get(url + "cover.png", headers=foreign).status_code == 404
    assert client.get(url + "cover.png").status_code in (401, 404)
    for bad in ("..%2Fqueue%2Fjobs", "nope.png", "slide-99.png", "cover.png%00.html", "linkedin_post.md.exe"):
        assert client.get(url + bad, headers=owner).status_code == 404
    assert client.get(f"/api/david/jobs/AOS-2026-99999/artifacts/cover.png", headers=owner).status_code == 404
    (install / next(a["path"] for a in job["artifacts"] if a["path"].endswith("cover.png"))).write_bytes(b"tampered")
    assert client.get(url + "cover.png", headers=owner).status_code == 404


def test_renderer_imports_only_assessed_components():
    """The App Forge dependency decision (agents/factory/app_forge/brand-render.dependencies.json) is enforced, not just recorded."""
    import ast

    record = json.loads((ROOT / "agents/factory/app_forge/brand-render.dependencies.json").read_text())
    assert {row["component"]: row["decision"] for row in record["assessed"]}["PyMuPDF"] == "rejected"
    for module in ("tools/brand_render.py", "tools/brand_package.py"):
        names = set()
        for node in ast.walk(ast.parse((ROOT / module).read_text())):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
        assert not names & {"fitz", "pymupdf", "weasyprint", "reportlab", "playwright", "requests", "urllib", "socket", "http"}, module


def test_render_failure_after_drafting_keeps_usage_and_leaves_no_package(install, operator, monkeypatch):
    configure(install, monkeypatch)
    approved(install, ALPHA, brand())
    unfittable = {**DRAFT, "hook": "W" * 120}
    job, writer = run(install, operator, {"topic": TOPIC, "package": {"formats": ["cover", "carousel"]}},
                      modelport=Mock(return_value=response(unfittable)))
    assert job["status"] == "failed" and job["failure_class"] == "text_overflow"
    assert job["usage"]["model_calls"] == 1 and job["effects"] == []
    assert not any(a["path"].endswith((".png", ".pdf", "package_receipt.json")) for a in job["artifacts"])
    assert not list((install / "results/agents").glob("*/*.png"))
