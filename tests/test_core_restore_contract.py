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
