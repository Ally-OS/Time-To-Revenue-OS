"""Protected synthetic negatives for installation, checkout and restore boundaries."""
import json
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import aos_jobs
import dashboard_identity
from security_corpus import freeze
from security_observations import digest
from security_qualification import _commit, _git, _writer, _writers

ROOT = Path(__file__).resolve().parents[1]


def test_corpus_has_reproducible_independent_matched_snapshots_and_scoped_key(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    manifest = freeze(first)
    assert freeze(second) == manifest
    key = first / "evaluator" / "key.json"
    assert key.stat().st_mode & 0o777 == 0o600
    labels = json.loads(key.read_text())
    assert labels["manifest_sha256"] == digest(manifest)
    assert json.loads((first / "manifest.json").read_text())["evaluator_key_sha256"] == digest(labels)
    assert len(labels["seeded"]) == len(labels["control"]) == 24
    assert len({row["root_id"] for row in labels["seeded"]}) == 24
    assert {k: sum(row["class"] == k for row in labels["seeded"])
            for k in ("static", "logic", "cross-boundary")} == {"static": 8, "logic": 8, "cross-boundary": 8}
    for variant, repos in manifest["revisions"].items():
        for name, revision in repos.items():
            assert revision != manifest["revisions"]["seeded" if variant == "control" else "control"][name]
            repo = first / variant / name
            assert _git(repo, "ls-files", "*key.json") == b""
            assert _git(repo, "rev-parse", "HEAD").decode().strip() == revision


def test_cross_repository_fences_release_after_contention_drift_and_process_death(tmp_path):
    revisions = freeze(tmp_path / "freeze")["revisions"]["seeded"]
    install = tmp_path / "freeze" / "seeded"
    left, right = install / "api", install / "worker"
    bases = {right: revisions["worker"], left: revisions["api"]}
    runner = (
        "import os, sys, time; from pathlib import Path; from security_qualification import _writers\n"
        "with _writers({Path(sys.argv[1]): sys.argv[2], Path(sys.argv[3]): sys.argv[4]}) as acquired:\n"
        "    assert acquired\n"
        "    Path(sys.argv[5]).touch()\n"
        "    time.sleep(20)\n"
    )
    ready = tmp_path / "ready"
    with subprocess.Popen([sys.executable, "-c", runner, str(right), bases[right], str(left), bases[left], str(ready)],
                          cwd=ROOT / "tools", env={"PATH": "/usr/bin:/bin"}) as process:
        try:
            until = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < until and process.poll() is None:
                time.sleep(0.01)
            assert ready.exists()
            with _writers(dict(reversed(list(bases.items())))) as held:
                assert not held
        finally:
            if process.poll() is None:
                process.kill()
            assert process.wait(timeout=5) == -signal.SIGKILL
    with _writers(bases) as held:
        assert held
        (right / "updated.txt").write_text("fresh revision\n")
        _commit(right, "Concurrent change")
    with _writers(bases) as held:
        assert not held
    with _writer(left, bases[left]) as released:
        assert released


def test_dashboard_cookie_isolation_across_installations(tmp_path):
    def application(name):
        identity = dashboard_identity.Identity(tmp_path / name)
        user_id = identity.resolve({"sub": name, "email": "reviewer@example.invalid"})["user"]
        token = f"fixture-cookie-{name}"
        with identity.db() as db:
            db.execute("INSERT INTO memberships VALUES (?, 'ttros-operator')", (user_id,))
            db.execute("INSERT INTO sessions VALUES (?, ?, 'ttros-operator', ?)",
                       (dashboard_identity.digest(token), user_id, time.time() + 60))
        app = FastAPI()
        dashboard_identity.install_session_boundary(app, identity)

        @app.get("/api/fixture-jobs")
        def scoped_jobs(request: Request):
            return {"user": identity.principal(request, allow_local=False)["user"]}

        return identity, TestClient(app), user_id, token

    left, left_client, left_user, left_token = application("left")
    right, right_client, right_user, right_token = application("right")
    assert left_user != right_user and left.path != right.path
    for identity, client, user, allowed, denied in (
        (left, left_client, left_user, left_token, right_token),
        (right, right_client, right_user, right_token, left_token),
    ):
        client.cookies.set(dashboard_identity.COOKIE, allowed)
        assert client.get("/api/fixture-jobs").json() == {"user": user}
        client.cookies.set(dashboard_identity.COOKIE, denied)
        rejected = client.get("/api/fixture-jobs")
        assert rejected.status_code == 401 and rejected.headers["cache-control"] == "no-store"
        assert allowed.encode() not in identity.path.read_bytes()
        assert denied.encode() not in identity.path.read_bytes()


def test_disconnected_synthetic_restore_preserves_committed_database_and_job_identity(tmp_path):
    source, backups, external, brain = (tmp_path / name for name in ("source", "backup", "external", "brain"))
    (source / "tools").mkdir(parents=True)
    external.mkdir()
    brain.mkdir()
    (brain / "README.md").write_text("synthetic restored context\n")
    for path in ("AGENTS.md", "CODEX.md", "tools/aos-linux-backup.sh", "tools/aos_paths.py"):
        shutil.copyfile(ROOT / path, source / path)
    (source / ".env").write_text("SYNTHETIC_ONLY=discard\n")
    (brain / ".env").write_text("SYNTHETIC_ONLY=discard\n")

    def submit(root, key):
        return aos_jobs.create(root, conversation_id="restore-fixture", topic="Restore fixture",
                               request="Fixture only", executor={"kind": "app_forge", "action": "discover", "input": {}},
                               dedupe_key=key)

    job, _ = submit(source, "stable-fixture-delivery")
    with closing(sqlite3.connect(source / "application.sqlite3")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE items(value TEXT)")
        db.execute("INSERT INTO items VALUES ('committed')")
        db.commit()
        db.execute("INSERT INTO items VALUES ('discard-on-close')")
        db.rollback()
    result = subprocess.run(["bash", str(source / "tools" / "aos-linux-backup.sh")], timeout=30,
                            env={"PATH": "/usr/bin:/bin", "AOS_ROOT": str(source), "AOS_BACKUP_ROOT": str(backups),
                                 "AOS_EXTERNAL_BACKUP_ROOT": str(external), "AOS_BRAIN_ROOT": str(brain)},
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    snapshot, = external.iterdir()
    restored = shutil.copytree(snapshot / "AgenticOSLive", tmp_path / "restored")
    restored_brain = shutil.copytree(snapshot / "BusinessBrain", tmp_path / "restored-brain")
    assert not (restored / ".env").exists() and not (restored_brain / ".env").exists()
    assert (restored_brain / "README.md").read_text() == "synthetic restored context\n"
    with closing(sqlite3.connect(restored / "application.sqlite3")) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT value FROM items").fetchall() == [("committed",)]
    replay, created = submit(restored, "stable-fixture-delivery")
    following, new = submit(restored, "new-fixture-delivery")
    assert not created and replay["id"] == job["id"]
    assert new and int(following["id"].split("-")[-1]) == int(job["id"].split("-")[-1]) + 1
