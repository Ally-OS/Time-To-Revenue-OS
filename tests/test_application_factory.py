"""AF01 browser and lifecycle acceptance. Every account, case, and upload is synthetic."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from xml.etree import ElementTree

import pytest

import aos_david
import aos_jobs
from application_factory import assembly
from dashboard.backend.website_studio_release_checks import seo_of

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("fixtures") / "application_factory" / "af01.json"
CASE_ID = re.compile(r"[a-f0-9]{32}")
APP_PYTHON = Path(os.environ.get("AF01_APP_PYTHON", sys.executable)).absolute()
SECURITY_IDS = (
    "authentication", "installation-isolation", "bounded-image", "hash-and-quarantine",
    "stale-approval", "transactional-sink",
)


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def sha(value):
    return sha256(value).hexdigest()


def command(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, text=True, capture_output=True, timeout=30, **kwargs)


def evidence_file(destination, name, data):
    if destination is not None:
        (destination / name).write_bytes(data)


@contextmanager
def web(app, data, key_file, *, target=False):
    args = [APP_PYTHON, app / "app.py", "--data", data, "serve", "--port", "0", "--key-file", key_file]
    if target:
        args.append("--target-snapshot")
    with subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=app) as process:
        try:
            import select

            if not select.select([process.stdout], [], [], 12)[0]:
                raise RuntimeError("Local AF01 process did not start in 12 seconds.")
            raw = process.stdout.readline()
            assert raw, process.stderr.read() if process.poll() is not None else "Missing startup record"
            record = json.loads(raw)
            yield f"http://127.0.0.1:{record['port']}", record["installation"]
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def forms(case, image, request_key, **changes):
    return {
        "request_key": request_key, "equipment": case["equipment"], "notes": case["notes"], "consent": "yes",
        "image": {"name": "synthetic.png", "mimeType": "image/png", "buffer": image},
        **changes,
    }


def intake(api, url, values):
    return api.post(url + "/intake", multipart=values, headers={"Origin": url, "Accept": "application/json"})


def login(api, url, key):
    return api.post(url + "/admin/login", form={"password": key}, headers={"Origin": url}, max_redirects=0)


def db_read(data, sql, args=()):
    with sqlite3.connect(data / "cases.sqlite3") as db:
        return db.execute(sql, args).fetchall()


def interrupted_claim(root, ident):
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "tools")}
    child = subprocess.run(
        [sys.executable, "-c", "import os,sys; from pathlib import Path; import aos_jobs; "
         "assert aos_jobs.claim(Path(sys.argv[1]), sys.argv[2]); os._exit(23)", str(root), ident],
        env=environment, timeout=10, check=False)
    assert child.returncode == 23
    assert aos_jobs.load(root, ident)["status"] == "running"
    assert aos_jobs.recover(root)["requeued"] == [ident]


def test_af01_job_and_operator_boundary(tmp_path):
    root = tmp_path
    (root / aos_jobs.ISOLATED_MARKER).touch()
    david = aos_david.David(root, model=lambda **_: pytest.fail("AF01 unexpectedly invoked a model"), warm=False)
    request = json.loads(FIXTURE.read_bytes())["request"]
    denied = david.turn("fixture", request, delivery_id="af01-denied", operator_scope=False, artifact_scope="fixture-member")
    assert denied["denied"] and not aos_jobs.list_jobs(root)
    no_delivery = david.turn("fixture", request, operator_scope=True, artifact_scope="fixture-owner")
    assert not no_delivery["success"] and not aos_jobs.list_jobs(root)
    unsupported = david.turn("fixture", request.rstrip(".") + ", real payments.",
                             delivery_id="af01-unsupported", operator_scope=True, artifact_scope="fixture-owner")
    assert not unsupported["success"] and not aos_jobs.list_jobs(root)
    authorized = {"delivery_id": "af01-first", "operator_scope": True, "artifact_scope": "fixture-owner"}
    first = david.turn("fixture", request, **authorized)
    changed = david.turn("fixture", request.replace("Training", "Demo"), **authorized)
    assert not changed["success"]
    assert david.turn("fixture", request, **authorized)["job_id"] == first["job_id"]
    assert len(aos_jobs.list_jobs(root)) == 1


def test_af01_browser_recovery_and_portability(tmp_path):
    if not os.environ.get("AF01_EVIDENCE"):
        pytest.importorskip("PIL")
        pytest.importorskip("playwright")
    from PIL import Image, ImageDraw
    from playwright.sync_api import expect, sync_playwright
    from pypdf import PdfReader

    started = time.monotonic()
    destination = Path(os.environ["AF01_EVIDENCE"]) if os.environ.get("AF01_EVIDENCE") else None
    if destination:
        destination.mkdir(mode=0o700)
    fixture = json.loads(FIXTURE.read_bytes())
    root = tmp_path / "jobs"
    root.mkdir()
    (root / aos_jobs.ISOLATED_MARKER).touch()
    david = aos_david.David(root, model=lambda **_: pytest.fail("AF01 unexpectedly invoked a model"), warm=False)
    turn = david.turn("af01-acceptance", fixture["request"], operator_scope=True, artifact_scope="fixture-owner",
                      delivery_id="af01-acceptance-request")
    assert turn["model_calls"] == turn["token_usage"]["total_tokens"] == 0
    assert turn["success"], turn
    ident = turn["job_id"]
    interrupted_claim(root, ident)
    runner = aos_jobs.JobRunner(root)
    try:
        job = runner.submit(ident).result(timeout=15)
    finally:
        runner.shutdown(wait=True)
    assert job["status"] == "done" and job["attempts"] == 2 and not job["effects"], job
    assert job["usage"]["model_calls"] == job["usage"]["total_tokens"] == 0
    revision = command("git", "-C", ROOT, "rev-parse", "HEAD").stdout.strip()
    artifact = job["artifacts"][0]
    bundled = (root / artifact["path"]).read_bytes()
    assert sha(bundled) == artifact["sha256"] and json.loads(bundled) == assembly.bundle(assembly.interpret(fixture["request"]))
    bundle_file = tmp_path / "artifact.json"
    bundle_file.write_bytes(bundled)
    folder_a, folder_b = tmp_path / "package-a", tmp_path / "package-b"
    for folder in (folder_a, folder_b):
        command(sys.executable, ROOT / "tools/application_factory/assembly.py", bundle_file, folder,
                "--sha256", artifact["sha256"])
    assert {path.name: sha(path.read_bytes()) for path in folder_a.iterdir()} == {
        path.name: sha(path.read_bytes()) for path in folder_b.iterdir()
    }
    evidence_file(destination, "application-bundle.json", bundled)
    evidence_file(destination, "david-turn.json", encode(turn))
    receipt = next((root / "queue/receipts").glob("*.md"))
    evidence_file(destination, receipt.name, receipt.read_bytes())

    scope = {}
    checks = {}
    browser_network = []
    timings = {}

    def record(check, expected, actual, ok):
        checks[check] = {"case_id": check, "expected": expected, "observed": actual,
                         "status": "pass" if ok else "fail", "evidence_sha256": sha(encode(actual))}
        assert ok, f"{check}: {actual}"

    keys = [secrets.token_hex(32) for _ in range(3)]
    keyfiles = [tmp_path / f"reviewer-{index}" for index in range(3)]
    for file, key in zip(keyfiles, keys):
        file.touch(mode=0o600)
        file.write_text(key)
    data_a, data_b, restored = (tmp_path / name for name in ("install-a", "install-b", "restored"))
    config = fixture["image"]
    picture = Image.new("RGB", (config["width"], config["height"]), config["base"])
    ImageDraw.Draw(picture).rectangle((3, 3, 28, 17), fill=config["marker"])
    output = io.BytesIO()
    picture.save(output, "PNG")
    image = output.getvalue()
    picture_path = tmp_path / "synthetic.png"
    picture_path.write_bytes(image)
    fixture_digest = sha(encode({"request_manifest_sha256": sha(FIXTURE.read_bytes()), "image_sha256": sha(image)}))

    def security_summary():
        for check in SECURITY_IDS:
            checks.setdefault(check, {"case_id": check, "expected": "Exercise required AF01 boundary",
                                      "observed": {"reason": "Acceptance ended before this assertion."},
                                      "status": "blocked", "evidence_sha256": sha(encode({"reason": "Acceptance ended before this assertion."}))})
        evidence_file(destination, "security-acceptance.json", encode({
            "schema": "ttros.security.acceptance.v1", "job_id": ident, "revision": revision,
            "fixture_sha256": fixture_digest, "scope": scope, "checks": list(checks.values()), "token_usage": job["usage"],
        }))

    try:
        with sync_playwright() as play, web(folder_a, data_a, keyfiles[0]) as (a, ia), web(folder_b, data_b, keyfiles[1]) as (b, ib):
            scope.update(installations=[ia, ib], reviewers=[f"reviewer-{installation}" for installation in (ia, ib)])
            api = play.request.new_context(timeout=10000)
            admin_a = play.request.new_context(timeout=10000)
            admin_b = play.request.new_context(timeout=10000)
            browser = play.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844})

            def intercept(route):
                if route.request.url.startswith(a + "/"):
                    route.continue_()
                else:
                    browser_network.append("non-installation request blocked")
                    route.abort()

            context.route("**/*", intercept)
            page = context.new_page()
            page.goto(a)
            rendered_preview = page.content()
            expect(page.get_by_role("heading", name="Training Equipment Review")).to_be_visible()
            page.get_by_label("Equipment name").fill(fixture["equipment"])
            page.get_by_label("Equipment image").set_input_files(picture_path)
            page.get_by_role("button", name="Rotate image").click()
            expect(page.get_by_role("status")).to_have_text("Image rotation is 90 degrees.")
            page.get_by_label("Review notes").fill(fixture["notes"])
            page.get_by_role("checkbox").check()
            with page.expect_response(lambda response: response.url == a + "/intake") as submitted:
                page.get_by_role("button", name="Submit for review").click()
            case = submitted.value.json()["case_id"]
            assert submitted.value.status == 201 and CASE_ID.fullmatch(case)
            expect(page.get_by_role("heading", name="Submission received")).to_be_focused()
            assert not browser_network
            case_path = "/admin/cases/" + case
            scope["cases"] = [case]
            denied = api.get(a + case_path + "/image")
            forged = api.post(a + case_path + "/approve", form={"revision": "1"}, headers={"Origin": a})
            login_bad = login(api, a, keys[1]).status
            login_b = login(admin_b, b, keys[1]).status
            login_a = login(admin_a, a, keys[0]).status
            after_denied = db_read(data_a, "SELECT count(*) FROM receipts")[0][0]
            auth = {"anonymous_object": denied.status, "anonymous_approval": forged.status, "wrong_key": login_bad,
                    "valid_a": login_a, "valid_b": login_b, "sink_count": after_denied}
            record("authentication", {"anonymous_and_wrong": 401, "valid_sign_in": 303, "sink_count": 0}, auth,
                   auth == {"anonymous_object": 401, "anonymous_approval": 401, "wrong_key": 401,
                            "valid_a": 303, "valid_b": 303, "sink_count": 0})

            cross = {"different_installations": ia != ib, "different_reviewers": keys[0] != keys[1],
                     "wrong_install_session": admin_a.get(b + case_path).status,
                     "cross_case": admin_b.get(b + case_path).status,
                     "cross_attachment": admin_b.get(b + case_path + "/image").status,
                     "other_install_has_no_cases": db_read(data_b, "SELECT count(*) FROM cases") == [(0,)]}
            record("installation-isolation", {"foreign_session": 401, "foreign_case_and_object": 404}, cross,
                   cross == {"different_installations": True, "different_reviewers": True,
                             "wrong_install_session": 401, "cross_case": 404, "cross_attachment": 404,
                             "other_install_has_no_cases": True})

            stored = admin_a.get(a + case_path + "/image")
            assert stored.status == 200
            image_bytes = stored.body()
            with Image.open(io.BytesIO(image_bytes)) as uploaded:
                dimensions = list(uploaded.size)
            invalid = intake(api, a, forms(fixture, b"not an image", "af01-bad-image-001")).status
            large = intake(api, a, forms(fixture, b"x" * (2 * 1024 * 1024 + 1), "af01-large-upload")).status
            consent = intake(api, a, forms(fixture, image, "af01-consent-0001", consent="")).status
            image_result = {"valid": submitted.value.status, "edited_dimensions": dimensions, "invalid": invalid,
                            "oversized": large, "missing_consent": consent, "count": db_read(data_a, "SELECT count(*) FROM cases")[0][0]}
            record("bounded-image", {"valid": 201, "rotated": [64, 96], "decode": 400, "size": 413, "consent": 400}, image_result,
                   image_result == {"valid": 201, "edited_dimensions": [64, 96], "invalid": 400, "oversized": 413,
                                    "missing_consent": 400, "count": 1})
            assert stored.headers["etag"].strip('"') == sha(image_bytes)

            sign_in = page.goto(a + "/admin")
            assert sign_in.headers["x-robots-tag"] == "noindex, nofollow"
            page.get_by_label("Reviewer access key").fill(keys[0])
            with page.expect_response(lambda response: response.url == a + "/admin/login") as login_response:
                page.get_by_role("button", name="Sign in").click()
            assert login_response.value.status == 303, login_response.value.status
            page.get_by_role("link", name=fixture["equipment"]).click()
            expect(page.get_by_label("Report text")).to_contain_text(fixture["notes"].splitlines()[-1])
            token = re.search(r'name="csrf" value="([a-f0-9]{64})"', admin_a.get(a + case_path).text())[1]
            csrf = {"Origin": a}
            page.get_by_label("Report text").fill(fixture["revision"])
            page.get_by_role("button", name="Save new revision").click()
            stale = admin_a.post(a + case_path + "/approve", form={"revision": "1", "csrf": token}, headers=csrf)
            failed_csrf = admin_a.post(a + case_path + "/approve", form={"revision": "2", "csrf": "wrong"}, headers=csrf)
            denied_count = db_read(data_a, "SELECT count(*) FROM receipts")[0][0]
            record("stale-approval", {"stale": 409, "invalid_csrf": 403, "sink_count": 0},
                   {"stale": stale.status, "invalid_csrf": failed_csrf.status, "sink_count": denied_count},
                   (stale.status, failed_csrf.status, denied_count) == (409, 403, 0))

            page.get_by_role("button", name="Approve revision 2").click()
            page.get_by_text("Test receipt delivered", exact=False).wait_for()
            pdf = admin_a.get(a + case_path + "/pdf")
            assert pdf.status == 200 and sha(pdf.body()) == pdf.headers["etag"].strip('"')
            parsed = PdfReader(io.BytesIO(pdf.body()))
            assert all(line in parsed.pages[0].extract_text() for line in fixture["revision"].splitlines())
            assert image_bytes in pdf.body()
            replay = admin_a.post(a + case_path + "/approve", form={"revision": "2", "csrf": token},
                                  headers=csrf, max_redirects=0)
            after_replay = db_read(data_a, "SELECT revision,status FROM receipts WHERE case_id=?", (case,))
            assert db_read(data_a, "SELECT reviewer FROM approvals WHERE case_id=?", (case,)) == [(scope["reviewers"][0],)]
            record("transactional-sink", {"denied_count": 0, "replay": 303, "one_committed_effect": [2, "delivered"]},
                   {"denied_count": denied_count, "replay": replay.status, "receipts": after_replay,
                    "pdf_sha256": sha(pdf.body()), "image_sha256": sha(image_bytes)},
                   denied_count == 0 and replay.status == 303 and after_replay == [(2, "delivered")])

            page.get_by_label("Report text").fill(fixture["second_revision"])
            page.get_by_role("button", name="Save new revision").click()
            assert admin_a.get(a + case_path + "/pdf").status == 404
            assert db_read(data_a, "SELECT revision,revoked FROM approvals WHERE case_id=?", (case,)) == [(2, 1)]
            page.get_by_role("button", name="Approve revision 3").click()
            expect(page.get_by_role("link", name="Download approved PDF")).to_be_visible()
            latest = admin_a.get(a + case_path + "/pdf").body()
            assert fixture["second_revision"] in PdfReader(io.BytesIO(latest)).pages[0].extract_text()

            def repeated_intake(_index):
                with sync_playwright() as local:
                    return intake(local.request.new_context(), a, forms(fixture, image, "af01-concurrent-01")).json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                duplicate = list(pool.map(repeated_intake, range(2)))
            assert len({item["case_id"] for item in duplicate}) == 1
            assert {item["created"] for item in duplicate} == {True, False}
            assert intake(api, a, forms(fixture, image, "af01-concurrent-01", notes="Changed")).status == 409
            other = intake(api, b, forms(fixture, image, "af01-concurrent-01")).json()["case_id"]
            assert other != duplicate[0]["case_id"] and admin_a.get(a + "/admin/cases/" + other).status == 404
            evidence_file(destination, "approved-synthetic-report.pdf", latest)
            evidence_file(destination, "edited-synthetic-image.jpg", image_bytes)

            authless_admin = api.get(a + "/admin")
            assert authless_admin.headers["x-robots-tag"] == "noindex, nofollow"
            assert "<loc>" not in api.get(a + "/sitemap.xml").text()
            response = api.get(a)
            assert response.headers["x-robots-tag"] == "noindex, nofollow"
            preview_capture = {"path": "/", "status": response.status, "headers": response.headers,
                               "html": response.text(), "rendered_html": rendered_preview}
            context.close()
            browser.close()

        # Crash after durable case admission before processing, plus a stranded sink intent.
        store_env = {**os.environ, "PYTHONPATH": str(folder_a)}
        interrupted = command(APP_PYTHON, "-c",
                              "import os,sys; from pathlib import Path; from store import Store; "
                              "case,_=Store(sys.argv[1]).receive('af01-restart-seed','Fixture restart',"
                              "'Pending before worker restart.','yes',Path(sys.argv[2]).read_bytes()); "
                              "print(case,flush=True); os._exit(0)", data_a, picture_path, env=store_env)
        pending = interrupted.stdout.strip()
        assert db_read(data_a, "SELECT status FROM cases WHERE id=?", (pending,)) == [("received",)]
        with sqlite3.connect(data_a / "cases.sqlite3") as db:
            db.execute("UPDATE receipts SET status='sending' WHERE case_id=? AND revision=2", (case,))
        with web(folder_a, data_a, keyfiles[0]):
            assert db_read(data_a, "SELECT status,current_revision FROM cases WHERE id=?", (pending,)) == [("review", 1)]
            assert db_read(data_a, "SELECT revision,status FROM receipts WHERE case_id=? ORDER BY revision", (case,)) == [(2, "uncertain"), (3, "delivered")]
        with web(folder_a, data_a, keyfiles[0]):
            assert db_read(data_a, "SELECT count(*) FROM revisions WHERE case_id=?", (pending,)) == [(1,)]
            assert db_read(data_a, "SELECT count(*) FROM receipts WHERE case_id=?", (case,)) == [(2,)]

        snapshot = tmp_path / "snapshot.sqlite3"
        snapshot_hash = json.loads(command(APP_PYTHON, folder_a / "app.py", "--data", data_a, "backup", snapshot).stdout)
        assert snapshot_hash["snapshot_sha256"] == sha(snapshot.read_bytes())
        source = json.loads(command(APP_PYTHON, folder_a / "app.py", "--data", data_a, "verify").stdout)
        restoring = time.monotonic()
        recovered = json.loads(command(APP_PYTHON, folder_b / "app.py", "--data", restored, "restore", snapshot).stdout)
        assert source == recovered and recovered["images"][case] == sha(image_bytes) and recovered["pdfs"][f"{case}/3"] == sha(latest)
        timings["restore_seconds"] = round(time.monotonic() - restoring, 3)

        with sync_playwright() as play, web(folder_b, restored, keyfiles[2], target=True) as (restored_url, restored_id):
            assert restored_id == ia
            api = play.request.new_context()
            assert login(api, restored_url, keys[0]).status == 401
            assert login(api, restored_url, keys[2]).status == 303
            assert api.get(restored_url + case_path + "/pdf").body() == latest
            assert api.get(restored_url + case_path + "/image").body() == image_bytes
            public = api.get(restored_url)
            site = json.loads((folder_b / "site.json").read_bytes())
            sitemap = api.get(restored_url + "/sitemap.xml")
            robots = api.get(restored_url + "/robots.txt")
            metadata = seo_of(public.text())
            urls = ElementTree.fromstring(sitemap.text()).findall(".//{*}loc")
            assert metadata["canonical"] == [site["canonical"]] and metadata["description"] == [site["description"]]
            assert public.status == sitemap.status == robots.status == 200 and "x-robots-tag" not in public.headers
            assert [element.text for element in urls] == [site["canonical"]]
            assert not ElementTree.fromstring(sitemap.text()).findall(".//{*}lastmod")
            assert len(re.findall(r"<h1>", public.text())) == 1
            assert api.get(restored_url + "/missing-route").status == 404
            public_capture = {"path": "/", "status": public.status, "headers": public.headers, "html": public.text()}
            for capture in (public_capture, preview_capture):
                for markup in ("html", "rendered_html"):
                    if markup in capture:
                        capture[markup] = re.sub(r'(name="request_key" type="hidden" value=")[0-9a-f]{32}',
                                                 r'\g<1>fixture-redacted', capture[markup])
                capture["headers"].pop("date", None)
            evidence_file(destination, "seo-acceptance-input.json", encode({
                "schema": "ttros.seo.acceptance-input.v1", "scope": {"domain": "equipment-review.example", "revision": revision},
                "routes": [{"url": site["canonical"], "target": public_capture, "preview": preview_capture}],
                "target": {"sitemap": sitemap.text(), "robots": robots.text()},
                "limitations": ["Lane C schema and gate pending", "Read only public landing HTML from isolated loopback app"],
            }))

        with sqlite3.connect(restored / "cases.sqlite3") as db:
            db.execute("UPDATE cases SET image=? WHERE id=?", (b"fixture-corruption", case))
        with sync_playwright() as play, web(folder_b, restored, keyfiles[2]) as (url, _restored_id):
            api = play.request.new_context()
            assert login(api, url, keys[2]).status == 303
            state = db_read(restored, "SELECT status FROM cases WHERE id=?", (case,))[0][0]
            before = db_read(restored, "SELECT count(*) FROM receipts WHERE case_id=?", (case,))[0][0]
            image_denied = api.get(url + case_path + "/image").status
            pdf_denied = api.get(url + case_path + "/pdf").status
            after = db_read(restored, "SELECT status FROM cases WHERE id=?", (case,))[0][0]
            unchanged = db_read(restored, "SELECT count(*) FROM receipts WHERE case_id=?", (case,))[0][0]
            result = {"before": state, "after": after, "image_status": image_denied, "pdf_status": pdf_denied,
                      "receipt_count_before": before, "receipt_count_after": unchanged, "validated_image_sha256": sha(image_bytes)}
            record("hash-and-quarantine", {"after": "quarantined", "image_and_pdf": 404, "effect_count_unchanged": 2}, result,
                   (state, after, image_denied, pdf_denied, before, unchanged) == ("approved", "quarantined", 404, 404, 2, 2))

        evidence_file(destination, "workflow-acceptance.json", encode({
            "job_id": ident, "revision": revision, "bundle_sha256": artifact["sha256"], "assembly_attempts": job["attempts"],
            "workflow": {"browser": "Chromium", "viewport": [390, 844], "edited_image": [64, 96],
                         "same_case_replay": True, "changed_payload": 409, "pending_case_recovered_once": True,
                         "approval_revoked_after_edit": True, "uncertain_receipt_held": True,
                         "two_local_installs": True, "restored_with_new_key": True, "external_effects": 0},
            "snapshot": {**snapshot_hash, "verification": recovered}, "timings": {
                **timings, "wall_seconds": round(time.monotonic() - started, 3)},
        }))
    finally:
        security_summary()
