"""The snapshot contract carries what the owner told the product and approved, not only the Brain."""
import hashlib
import importlib.util
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("core_runtime_contract", ROOT / "scripts/core_deploy/runtime.py")
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)

RAW = b"%PDF-1.4 raw owner upload \x00\xff exact bytes"
SHA = hashlib.sha256(RAW).hexdigest()
CARRIED = {
    f"workspace/company/onboarding/sources/{SHA}": RAW,
    "workspace/company/onboarding/state.json": b'{"answers": {"tone": {"value": "warm", "status": "confirmed"}}}\n',
    "workspace/company/brand/global/revisions/r1.json": b'{"palette": {"primary": "#123047"}}\n',
    "workspace/company/hlp/state.json": b'{"approved": "rev1"}\n',
    "workspace/context/marketing_linkedin.json": b'{"company": "example-harbour"}\n',
    "workspace/queue/jobs/AOS-2026-0001.json": b'{"id": "AOS-2026-0001"}\n',
}
NOT_CARRIED = {"workspace/company/private-ledger/secret.txt": b"outside the contract", "workspace/.env": b"KEY=1"}


def installation(tmp_path):
    root = tmp_path / "installation"
    (root / "brain/.git").mkdir(parents=True)
    (root / "brain/.git/HEAD").write_text("ref: refs/heads/main\n")
    (root / "brain/HOME.md").write_text("# Home\n")
    (root / "revision").write_text("a" * 40 + "\n")
    (root / "lineage").write_text(uuid.uuid4().hex + "\n")
    for name, data in {**CARRIED, **NOT_CARRIED}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return root


def test_onboarding_state_survives_a_snapshot_byte_for_byte_and_nothing_else_does(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    root = installation(tmp_path)
    snapshot = tmp_path / "snapshot.tar.gz"
    runtime.backup(root, snapshot)
    recovered = tmp_path / "recovered"
    recovered.mkdir()
    runtime.unpack(snapshot, recovered, snapshot=True)
    for name, data in CARRIED.items():
        assert (recovered / name).read_bytes() == data, name
    assert hashlib.sha256((recovered / f"workspace/company/onboarding/sources/{SHA}").read_bytes()).hexdigest() == SHA
    for name in NOT_CARRIED:
        assert not (recovered / name).exists(), f"{name} must stay outside the restore contract"
    assert (recovered / "brain/HOME.md").is_file()


def test_backend_environment_points_at_the_release_graphify_runtime_and_a_durable_graph_store(tmp_path):
    root, directory = tmp_path / "root", tmp_path / "releases" / ("a" * 40)
    (directory / "graphify/bin").mkdir(parents=True)
    (directory / "graphify/bin/python").write_text("#!/bin/sh\n")
    release = directory / "release.tar"  # the runtime is handed the archive path; the runtimes sit beside it
    password, ui = tmp_path / "pw", tmp_path / "ui"
    env = runtime.backend_env(root, release, password, ui, "/tmp/throwaway-home")
    assert env["TTROS_GRAPHIFY_PYTHON"] == str(directory / "graphify/bin/python")
    assert env["TTROS_GRAPHIFY_ROOT"] == str(root / "workspace/graphify-brain")  # not under the throwaway HOME
    assert env["HOME"] == "/tmp/throwaway-home" and "TTROS_GRAPHIFY_PYTHON" in env
    bare = runtime.backend_env(root, tmp_path / "no-graphify" / "release.tar", password, ui, "/tmp/h")
    assert "TTROS_GRAPHIFY_PYTHON" not in bare  # an unprovisioned release says nothing rather than pointing at a missing file


def test_graph_module_honours_the_environment_overrides(tmp_path):
    import subprocess

    code = "import business_brain_graph as g; print(g.DEFAULT_GRAPHIFY_PYTHON); print(g.DEFAULT_GRAPHIFY_ROOT)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT, env={
        "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": f"{ROOT / 'dashboard/backend'}:{ROOT / 'tools'}",
        "TTROS_GRAPHIFY_PYTHON": "/srv/x/graphify/bin/python", "TTROS_GRAPHIFY_ROOT": "/srv/x/graph"}).stdout.split()
    assert out == ["/srv/x/graphify/bin/python", "/srv/x/graph"]


def test_a_brain_the_validated_writer_has_touched_can_still_be_backed_up_and_restored(tmp_path, monkeypatch):
    """The writer keeps one lock under two names (a hard link). That used to make every snapshot of a used Brain fail."""
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import brain_memory
    import tarfile

    root = installation(tmp_path)
    brain_memory.brain_lock_path(root / "brain")
    assert (root / "brain/.git/hermes-memory.lock").stat().st_nlink == 2
    snapshot = tmp_path / "snapshot.tar.gz"
    runtime.backup(root, snapshot)
    with tarfile.open(snapshot) as tar:
        assert not [n for n in tar.getnames() if n.startswith("brain/.git/") and n.endswith(".lock")]
    recovered = tmp_path / "recovered"
    recovered.mkdir()
    runtime.unpack(snapshot, recovered, snapshot=True)
    assert (recovered / "brain/HOME.md").is_file()
    brain_memory.brain_lock_path(recovered / "brain")  # the next write recreates both names
    assert (recovered / "brain/.git/brain-memory.lock").samefile(recovered / "brain/.git/hermes-memory.lock")
