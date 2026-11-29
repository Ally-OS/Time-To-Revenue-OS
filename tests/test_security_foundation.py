"""Fixture namespace, inventory boundaries and finding aggregation regressions."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

import aos_jobs
import aos_david_web
import app_forge
from security_observations import Asset, Finding, observation, project

ROOT = Path(__file__).resolve().parents[1]
ASSET = Asset("install", "tenant-a", "forge:repo-123")
FINDING = Finding("audit-rule", "ci/workflow.yml", "jobs/check/checkout", "ci.mutable-ref", 8)


def record(*, run="one", asset=ASSET, finding=FINDING, status="complete", engine="engine-a", rev="a"):
    return observation(asset=asset, job_id="job-fixture", run_id=run, revision=rev * 40, engine=engine, version="1",
                       engine_sha256="a" * 64, rules_sha256="b" * 64, config_sha256="c" * 64,
                       covered=["ci/workflow.yml"] if status == "complete" else [], excluded=[],
                       started_at="2026-11-28T00:00:00Z", finished_at="2026-11-28T00:00:01Z",
                       resources={"token_usage": "unavailable"}, status=status,
                       failure=None if status == "complete" else "missing input",
                       raw_report_sha256="d" * 64 if status == "complete" else None,
                       findings=[finding] if finding else [])


def test_fixture_ids_and_replay_stay_isolated(tmp_path):
    spec = {"kind": "app_forge", "action": "verify", "input": {"recipe": "gitleaks"}}

    def create(root, executor=spec):
        return aos_jobs.create(root, conversation_id="test", topic="fixture", request="fixture",
                               executor=executor, dedupe_key="same-request")

    business, _ = create(tmp_path)
    with aos_jobs.isolated_root() as first, aos_jobs.isolated_root() as second:
        left, created = create(first)
        right, _ = create(second)
        replay, duplicate = create(first)
        assert created and not duplicate and left["id"] == replay["id"]
        assert left["id"].startswith("AOSTEST-") and right["id"].startswith("AOSTEST-")
        assert len({business["id"], left["id"], right["id"]}) == 3
        assert business["id"].startswith("AOS-")
        assert not (first / "queue/jobs/.sequence.json").exists()
        with pytest.raises(aos_jobs.JobError, match="separate Jobs stores"):
            aos_jobs.load(tmp_path, left["id"])
        with pytest.raises(aos_jobs.JobError, match="separate Jobs stores"):
            aos_jobs.load(first, business["id"])
        with pytest.raises(aos_jobs.JobError, match="only immediate deterministic"):
            create(first, {"kind": "agent", "agent": "synthetic@1"})
    with pytest.raises(app_forge.ForgeError, match="isolated fixture Jobs store"):
        app_forge.install(ROOT, "gitleaks")


def test_release_digest_mismatch_does_not_publish_binary(monkeypatch):
    recipe = "gitleaks.recipe.json"
    monkeypatch.setattr(aos_david_web, "fetch", lambda *args, **kwargs: ("", {}, b"incorrect release bytes"))
    with aos_jobs.isolated_root() as root:
        folder = root / app_forge.RECIPES
        folder.mkdir(parents=True)
        (folder / recipe).write_bytes((ROOT / app_forge.RECIPES / recipe).read_bytes())
        with pytest.raises(app_forge.ForgeError, match="pinned published digest"):
            app_forge.install(root, "gitleaks")
        assert not (root / "forge-cache").exists()


def test_scoped_identity_and_evidence_replay():
    first = record()
    second = record(run="two", engine="engine-b", finding=replace(FINDING, line=24, rule="equivalent"), rev="b")
    separate = record(run="three", finding=replace(FINDING, anchor="jobs/check/deploy"))
    report = project(ASSET, [first, second, second, separate])
    key = FINDING.issue_id(ASSET)
    assert len(report["issues"]) == 2
    assert {(x["engine"], x["line"]) for x in report["issues"][key]} == {("engine-a", 8), ("engine-b", 24)}
    assert first["scan_key"] != second["scan_key"]
    other = replace(ASSET, tenant="tenant-b")
    assert key != FINDING.issue_id(other)
    with pytest.raises(ValueError, match="another asset"):
        project(ASSET, [record(asset=other)])
    with pytest.raises(ValueError, match="reused"):
        project(ASSET, [first, record(rev="b")])


def test_incomplete_or_absent_evidence_has_no_closure_semantics():
    first = record()
    partial = record(run="partial", status="partial")
    failed = record(run="failed", status="failed", finding=None)
    skipped = record(run="skipped", status="skipped", finding=None)
    clean = record(run="clean", finding=None, rev="c")
    report = project(ASSET, [first, partial, failed, skipped, clean])
    assert len(report["issues"][FINDING.issue_id(ASSET)]) == 2
    assert report["incomplete_runs"] == {"partial": "partial", "failed": "failed", "skipped": "skipped"}
    with pytest.raises(ValueError, match="cannot assert findings"):
        record(status="failed")
    with pytest.raises(ValueError, match="repository-relative"):
        replace(FINDING, path="../outside")


@pytest.mark.skipif(not (ROOT / "company/security").is_dir(),
                    reason="Company asset inventory is private to the originating installation.")
def test_inventory_links_existing_catalogs_and_disables_scans():
    inventory = json.loads((ROOT / "company/security/inventory.json").read_text())
    assert inventory["schema"] == "ttros.security.inventory.v1"
    assets = {row["asset_id"]: row for row in inventory["assets"]}
    scopes = {Asset(row["installation"], row["tenant"], row["repository_id"]) for row in assets.values()}
    assert len(scopes) == len(assets)
    assert all(row["scan_state"] == "disabled" for row in assets.values())
    assert all(edge["from"] in assets and edge["to"] in assets for edge in inventory["edges"])
    assert all((ROOT / row["source"]).is_file() for row in inventory["delegated_records"])
    assert not inventory["issue_authority"]["writes_enabled"]
