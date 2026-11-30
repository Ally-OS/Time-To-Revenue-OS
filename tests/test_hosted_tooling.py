"""Hosted provisioning helper: input validation, rendered unit/proxy config, pointer switching."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "ttros_hosted", Path(__file__).resolve().parents[1] / "scripts/core_deploy/hosted/ttros_hosted.py")
hosted = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hosted)


@pytest.mark.parametrize("host", ["localhost", "https://a.example.com", "A.example.com", "a.example.com:443", "a..com", ""])
def test_host_must_be_a_bare_lowercase_dns_name(host):
    assert not hosted.HOST.fullmatch(host)


def test_unit_never_carries_credentials_and_is_sandboxed():
    unit = hosted.UNIT.format(slug="acme", user="operator", root="/srv/ttros", home="/home/operator")
    assert "API_KEY" not in unit and "OPENAI" not in unit
    assert "NoNewPrivileges=yes" in unit and "ProtectSystem=strict" in unit
    assert "ExecStart=/srv/ttros/etc/run-core" in unit  # systemd refuses a variable as the first word of ExecStart
    assert "ExecStart=$" not in unit and "-/home/operator/.codex" in unit  # a missing ~/.codex must not stop the unit
    launcher = hosted.LAUNCHER.format(root="/srv/ttros")
    assert "--password-file /srv/ttros/secrets/core_password" in launcher and launcher.startswith("#!/bin/sh")


def test_caddy_forwards_to_loopback_only():
    assert "reverse_proxy 127.0.0.1:8010" in hosted.CADDY.format(host="a.example.com", port="8010")


def test_switch_keeps_previous_and_refuses_missing_installation(tmp_path):
    (tmp_path / "a").mkdir()
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "a", "PORT": 1})
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "b", "PORT": 1})
    assert hosted.read_env(tmp_path / "previous.env")["INSTANCE"] == str(tmp_path / "a")
    assert (tmp_path / "current.env").stat().st_mode & 0o077 == 0
    args = type("A", (), {"root": tmp_path, "to": "previous", "no_service": True, "service": "x"})
    hosted.switch(args)
    assert hosted.read_env(tmp_path / "current.env")["INSTANCE"] == str(tmp_path / "a")
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "gone", "PORT": 1})
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "a", "PORT": 1})
    with pytest.raises(hosted.Failure):
        hosted.switch(args)


def test_caddy_sets_hardening_headers():
    text = hosted.CADDY.format(host="a.example.com", port="8010")
    assert "X-Content-Type-Options nosniff" in text and "frame-ancestors 'none'" in text and "-Server" in text


def test_only_the_three_service_verbs_are_privileged_and_use_sudo_when_not_root(monkeypatch):
    calls = []
    monkeypatch.setattr(hosted, "sh", lambda *a, **k: calls.append([str(x) for x in a]))
    monkeypatch.setattr(hosted.os, "geteuid", lambda: 1000)
    hosted.systemctl("restart", "ttros-core")
    monkeypatch.setattr(hosted.os, "geteuid", lambda: 0)
    hosted.systemctl("stop", "ttros-core")
    assert calls == [["sudo", "-n", "systemctl", "restart", "ttros-core"], ["systemctl", "stop", "ttros-core"]]


def provision_args(tmp_path, **over):
    base = dict(root=tmp_path, slug="acme", host="a.example.com", release=tmp_path / "r.tar", ui=tmp_path / "u.tgz", port="8010",
                user="operator", home="/home/operator", snapshot=None, checkpoint=None, expect_lineage=None, no_venv=True,
                activate=False, no_service=True, service="x")
    base.update(over)
    return type("A", (), base)


def test_provision_validates_plain_values(tmp_path):
    for bad in ({"port": "8010; reboot"}, {"user": "root --x"}, {"home": "/home/../etc"}, {"home": "relative"}):
        with pytest.raises(hosted.Failure):
            hosted.provision(provision_args(tmp_path, **bad))


def test_restore_refuses_another_customers_snapshot_and_never_runs_install(tmp_path, monkeypatch):
    import json

    release = tmp_path / "releases" / ("a" * 40)
    (release / "src/scripts/core_deploy").mkdir(parents=True)
    (release / "release.tar").write_bytes(b"x")
    (release / "ui").mkdir()
    ran = []
    monkeypatch.setattr(hosted, "release_dir", lambda *a, **k: ("a" * 40, release))
    monkeypatch.setattr(hosted, "sh", lambda *a, **k: ran.append([str(x) for x in a]))
    snapshot, checkpoint = tmp_path / "s.tar.gz", tmp_path / "c.json"
    snapshot.write_bytes(b"snap")
    checkpoint.write_text(json.dumps({"lineage": "lineage-of-customer-a"}))
    with pytest.raises(hosted.Failure, match="lineage"):
        hosted.provision(provision_args(tmp_path, snapshot=snapshot, checkpoint=checkpoint, expect_lineage="lineage-of-customer-b"))
    assert not ran and not (tmp_path / "backups/.restore").exists()  # nothing installed, plaintext scratch removed
    hosted.provision(provision_args(tmp_path, snapshot=snapshot, checkpoint=checkpoint, expect_lineage="lineage-of-customer-a"))
    assert ran and "--snapshot" in ran[0]
    assert not (tmp_path / "backups/.restore").exists()
    assert (tmp_path / "candidate.env").is_file() and not (tmp_path / "current.env").exists()  # not activated
    assert (tmp_path / "etc/run-core").stat().st_mode & 0o111


def test_backup_floor_and_no_plaintext_left_after_a_failed_upload(tmp_path, monkeypatch):
    instance = tmp_path / "inst"
    instance.mkdir()
    (instance / "lineage").write_text("L1\n")
    (tmp_path / "backups").mkdir()
    hosted.write_env(tmp_path, {"INSTANCE": instance, "PYTHON": "py", "RUNTIME": "rt", "PORT": "8010"})
    args = type("A", (), dict(root=tmp_path, keep_days=3, keep_local=2, no_service=True, service="x", ping="", recipient="k", remote="r:b"))
    with pytest.raises(hosted.Failure, match="at least"):
        hosted.backup(args)

    def fake(*a, **k):
        words = [str(x) for x in a]
        if "backup" in words:
            Path(words[-1]).write_bytes(b"plain snapshot")
        elif "checkpoint" in words:
            Path(words[-1]).write_text("{}")
        elif words[0] == "gpg":
            raise hosted.subprocess.CalledProcessError(2, words)

    monkeypatch.setattr(hosted, "sh", fake)
    args.keep_days = 35
    with pytest.raises(hosted.subprocess.CalledProcessError):
        hosted.backup(args)
    leftovers = [p for p in (tmp_path / "backups").rglob("*") if p.is_file()]
    assert leftovers == [], leftovers


def test_a_different_archive_for_an_installed_revision_is_refused(tmp_path, monkeypatch):
    revision = "b" * 40
    target = tmp_path / "releases" / revision
    target.mkdir(parents=True)
    (target / "release.tar").write_bytes(b"original")
    archive = tmp_path / "other.tar"
    archive.write_bytes(b"different")
    monkeypatch.setattr(hosted, "sh", lambda *a, **k: type("R", (), {"stdout": revision + "\n"})())
    with pytest.raises(hosted.Failure, match="different archive"):
        hosted.release_dir(tmp_path, archive, tmp_path / "ui.tgz", venv=False)


def test_rendered_unit_passes_systemd_analyze_when_available(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze not installed")
    (tmp_path / "etc").mkdir()
    launcher = tmp_path / "etc/run-core"
    launcher.write_text(hosted.LAUNCHER.format(root=str(tmp_path)))
    launcher.chmod(0o755)
    unit = tmp_path / "ttros-core-t.service"
    unit.write_text(hosted.UNIT.format(slug="t", user="root", root=str(tmp_path), home="/root"))
    result = subprocess.run(["systemd-analyze", "verify", str(unit)], capture_output=True, text=True)
    assert "is not executable" not in result.stderr and "variable" not in result.stderr, result.stderr


def test_a_release_build_installs_the_pinned_graphify_runtime_and_proves_it_imports(tmp_path, monkeypatch):
    import io
    import tarfile

    revision = "c" * 40
    release, ui = tmp_path / "release.tar", tmp_path / "ui.tgz"
    for path, mode, name in ((release, "w", "README.md"), (ui, "w:gz", "index.html")):
        with tarfile.open(path, mode) as tar:
            info = tarfile.TarInfo(name)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"ok"))
    commands = []

    def fake(*argv, **kwargs):
        commands.append(" ".join(str(a) for a in argv))
        return type("R", (), {"stdout": revision + "\n"})()

    monkeypatch.setattr(hosted, "sh", fake)
    hosted.release_dir(tmp_path, release, ui, venv=True)
    assert any("graphify/bin/pip install --no-cache-dir --require-hashes --no-deps -r" in c and "graphify-requirements.lock" in c
               for c in commands), commands
    assert any("graphify/bin/python -c import graphify.extract" in c for c in commands), commands
    assert any("venv/bin/pip install" in c and "--require-hashes" in c and "requirements-core.lock" in c for c in commands)


def test_both_dependency_locks_pin_exact_versions_and_hash_every_requirement():
    import re

    root = Path(__file__).resolve().parents[1]
    for lock in ("dashboard/backend/requirements-core.lock", "scripts/core_deploy/hosted/graphify-requirements.lock"):
        text = (root / lock).read_text().replace("\\\n", " ")
        requirements = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
        assert len(requirements) > 25, lock
        for line in requirements:
            assert re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9._!+-]+( ;[^\\]*)? +--hash=sha256:[0-9a-f]{64}( +--hash=sha256:[0-9a-f]{64})*$", line.strip()), (lock, line[:80])
    assert "graphifyy==0.9.11" in (root / "scripts/core_deploy/hosted/graphify-requirements.lock").read_text()


def test_backup_never_overwrites_prunes_only_on_request_and_reports_digests(tmp_path, monkeypatch):
    instance = tmp_path / "inst"
    instance.mkdir()
    (instance / "lineage").write_text("L1\n")
    (tmp_path / "backups").mkdir()
    hosted.write_env(tmp_path, {"INSTANCE": instance, "PYTHON": "py", "RUNTIME": "rt", "PORT": "8010"})
    calls, pings = [], []

    def fake(*a, **k):
        words = [str(x) for x in a]
        calls.append(words)
        if "backup" in words:
            Path(words[-1]).write_bytes(b"plain snapshot")
        elif "checkpoint" in words:
            Path(words[-1]).write_text("{}")
        elif words[0] == "gpg":
            Path(words[words.index("--output") + 1]).write_bytes(b"ciphertext:" + words[-1].encode())

    monkeypatch.setattr(hosted, "sh", fake)
    monkeypatch.setattr(hosted, "ping", lambda url, suffix="", body=b"": pings.append((url, suffix, body)))
    stamps = iter(f"2026112{n}T000000Z" for n in range(10))
    monkeypatch.setattr(hosted, "stamp", lambda: next(stamps))

    def run(prune):
        calls.clear()
        args = type("A", (), dict(root=tmp_path, keep_days=35, keep_local=2, no_service=True, service="x", ping="u",
                                  recipient="k", remote="r:b", prune_remote=prune))
        hosted.backup(args)
        return [c for c in calls if c[0] == "rclone"]

    plain = run(False)
    assert any("--immutable" in c for c in plain if c[1] == "copy")
    assert not any(c[1] == "delete" for c in plain), "a host must not delete remote history unless asked"
    body = pings[-1][2].decode()
    import hashlib

    stored = sorted((tmp_path / "backups").glob("*/*.gpg"))
    assert len(stored) == 2 and pings[-1][1] == "" and body
    for line in body.splitlines():
        digest, name = line.split("  ")
        assert any(hashlib.sha256(f.read_bytes()).hexdigest() == digest and name.endswith(f"L1/{f.parent.name}/{f.name}") for f in stored), line
    assert len(body.splitlines()) == 2
    assert any(c[1] == "delete" for c in run(True))


def test_provision_refuses_an_archive_that_is_not_the_one_recorded_at_build_time(tmp_path):
    import hashlib

    release, ui = tmp_path / "release.tar", tmp_path / "ui.tar.gz"
    release.write_bytes(b"release bytes")
    ui.write_bytes(b"ui bytes")
    good = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    base = dict(root=tmp_path / "srv", slug="acme", host="core.example.com", release=release, ui=ui, port="8010", user="operator",
                home="/home/operator", snapshot=None, checkpoint=None, expect_lineage=None, no_venv=True, activate=False, no_service=True,
                service="x")
    for field, tampered in (("release_sha256", "0" * 64), ("ui_sha256", "f" * 64)):
        args = type("A", (), {**base, "release_sha256": good(release), "ui_sha256": good(ui), field: tampered})
        with pytest.raises(hosted.Failure, match="does not match the digest"):
            hosted.provision(args)
        assert not (tmp_path / "srv").exists(), "nothing is created before the digests are checked"


def test_initial_access_can_be_restricted_to_named_addresses_without_touching_issuance():
    open_text = hosted.caddyfile("a.example.com", "8010")
    assert open_text == hosted.CADDY.format(host="a.example.com", port="8010") and "remote_ip" not in open_text
    text = hosted.caddyfile("a.example.com", "8010", ["203.0.113.7", "198.51.100.0/24", "2001:db8::1"])
    assert "@outside not remote_ip 203.0.113.7/32 198.51.100.0/24 2001:db8::1/128" in text
    assert text.index("respond 403") < text.index("reverse_proxy 127.0.0.1:8010")
    assert text.count("{") == text.count("}") and text.startswith("a.example.com {") and "X-Content-Type-Options nosniff" in text
    for bad in ("not-an-address", "203.0.113.7; respond 200", "*", "", "1.2.3.4/33"):
        with pytest.raises(ValueError):
            hosted.caddyfile("a.example.com", "8010", [bad])
