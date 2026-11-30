"""Provision and recover a single Linux Core installation."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

SOURCE = Path(__file__).resolve().parents[2]
RUNTIME_PATH = f"{Path(sys.executable).parent}:{os.defpath}"
# Runtime subdirectories only. Keep shipped schemas, connector configuration
# and account material outside the restore contract.
STATE = (PurePosixPath("brain"),) + tuple(
    PurePosixPath("workspace/queue", name)
    for name in (
        "crm", "uploads", "jobs", "inbox", "receipts", "threads",
        "work_items.jsonl", "orchestration_events.jsonl", "run_ledger.jsonl", "token_ledger.jsonl",
    )
) + tuple(
    PurePosixPath("workspace/search", name)
    for name in ("os_index.db", "os_index.db-wal", "os_index.db-shm")
) + (PurePosixPath("workspace/results/agents"),) + tuple(
    # Owner onboarding: the raw source bytes, the owner's answers, corrections and approvals, the approved brand revisions, the
    # installation's own writing profile and its marketing settings. Without these a restore would keep the Brain but lose
    # what the customer told the product and approved. Absent paths are skipped, so an installation without onboarding is unchanged.
    PurePosixPath("workspace", name)
    for name in ("company/onboarding", "company/brand", "company/hlp", "context/marketing_linkedin.json")
)
REVISION = re.compile(r"[0-9a-f]{40}")
MANIFEST = "snapshot.json"
LINEAGE = "lineage"


@contextmanager
def lock(root: Path):
    fd = os.open(root.parent / f".{root.name}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("installation is in use") from None
        yield handle


def env_file(path: PurePosixPath) -> bool:
    return any(part == ".env" or part.startswith(".env.") for part in path.parts)


def validate_member(member: tarfile.TarInfo, destination: str, *, snapshot: bool):
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe archive member: {path}")
    if not (member.isfile() or member.isdir()):
        raise ValueError(f"unsupported archive member: {path}")
    if snapshot:
        if env_file(path):
            raise ValueError(f"environment file in snapshot: {path}")
        if path in (PurePosixPath("brain/.git/config"), PurePosixPath("brain/.git/config.worktree")) or (
            path.is_relative_to("brain/.git/hooks")
        ):
            raise ValueError(f"unexpected Git configuration in snapshot: {path}")
        if path != PurePosixPath(MANIFEST) and not any(path.is_relative_to(allowed) for allowed in STATE):
            raise ValueError(f"unexpected snapshot member: {path}")
    return tarfile.data_filter(member, destination)


def unpack(archive: Path, destination: Path, *, snapshot: bool = False):
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        if len({PurePosixPath(member.name) for member in members}) != len(members):
            raise ValueError("duplicate archive member")
        def filtered(member, directory):
            return validate_member(member, directory, snapshot=snapshot)

        tar.extractall(destination, members=members, filter=filtered)


def release_revision(release: Path):
    with release.open("rb") as handle:
        value = subprocess.check_output(["git", "get-tar-commit-id"], stdin=handle, text=True).strip()
    if not REVISION.fullmatch(value):
        raise ValueError("invalid release revision")
    return value


def revision(root: Path):
    value = (root / "revision").read_text().strip()
    if not REVISION.fullmatch(value):
        raise ValueError("invalid installation revision")
    return value


def json_bytes(value: dict):
    return (json.dumps(value, sort_keys=True) + "\n").encode()


def lineage(root: Path):
    return uuid.UUID((root / LINEAGE).read_text().strip()).hex


def read_manifest(snapshot: Path):
    with tarfile.open(snapshot) as tar:
        member = tar.getmember(MANIFEST)
        if not member.isfile() or member.size > 65536:
            raise ValueError("invalid snapshot manifest")
        with tar.extractfile(member) as handle:
            manifest = json.load(handle)
    if manifest.get("format") != 1 or not REVISION.fullmatch(manifest["revision"]):
        raise ValueError("invalid snapshot format")
    return manifest


def snapshot_digest(snapshot: Path):
    with snapshot.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def checkpoint(root: Path, snapshot: Path, output: Path):
    from aos_jobs import allocation_checkpoint

    manifest = read_manifest(snapshot)
    if manifest["lineage"] != lineage(root):
        raise ValueError("snapshot belongs to another installation")
    if output.is_relative_to(root):
        raise ValueError("checkpoint output must be outside the installation")
    evidence = {
        "format": 1,
        "lineage": manifest["lineage"],
        "generation": manifest["generation"],
        "snapshot_sha256": snapshot_digest(snapshot),
        "captured_at": dt.datetime.now(dt.UTC).isoformat(),
        "job_years": allocation_checkpoint(root / "workspace"),
    }
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".core-checkpoint-") as tmp:
        staging = Path(tmp) / "checkpoint.json"
        staging.write_bytes(json_bytes(evidence))
        staging.chmod(0o600)
        os.link(staging, output)


def restore_allocation(staging: Path, snapshot: Path, manifest: dict, watermark: Path):
    from aos_jobs import allocation_checkpoint
    from aos_job_ids import highest

    evidence = json.loads(watermark.read_text())
    if (evidence.get("format"), evidence.get("lineage"), evidence.get("generation"),
            evidence.get("snapshot_sha256")) != (
            1, manifest["lineage"], manifest["generation"], snapshot_digest(snapshot)):
        raise ValueError("allocation checkpoint does not bind this snapshot")
    years = allocation_checkpoint(staging / "workspace")
    if years != manifest["job_years"]:
        raise ValueError("snapshot Job sequence differs from manifest")
    later = evidence["job_years"]
    if any(highest(number, later.get(year, "0")) != later.get(year, "0") for year, number in years.items()):
        raise ValueError("allocation checkpoint is older than the snapshot")
    allocation_checkpoint(staging / "workspace", minimum=later)


def install(root: Path, release: Path, snapshot: Path | None, watermark: Path | None):
    if bool(snapshot) != bool(watermark):
        raise ValueError("restore requires both a snapshot and its allocation checkpoint")
    if root.exists():
        raise ValueError("installation directory already exists")
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".core-install-") as tmp:
        staging = Path(tmp) / "instance"
        workspace = staging / "workspace"
        workspace.mkdir(parents=True)
        staging.chmod(0o700)
        # The native and container installations consume the same committed tree.
        unpack(release, workspace)
        if not (workspace / "core_skips_plugin.py").is_file() or any(
            (workspace / name).exists() for name in ("company", "workspaces")
        ):
            raise ValueError("expected a reviewed Core release archive")
        (staging / "revision").write_text(release_revision(release) + "\n")
        empty_home = Path(tmp) / "home"
        empty_home.mkdir()
        subprocess.run(
            [sys.executable, str(workspace / "tools/ttros_init.py"), "init", "--brain", str(staging / "brain")],
            cwd=workspace,
            env={"PATH": RUNTIME_PATH, "HOME": str(empty_home), "GIT_CONFIG_NOSYSTEM": "1"},
            check=True,
            stdout=subprocess.DEVNULL,
        )
        installation = uuid.uuid4().hex
        if snapshot:
            manifest = read_manifest(snapshot)
            installation = uuid.UUID(manifest["lineage"]).hex
            recovered = Path(tmp) / "recovered"
            recovered.mkdir()
            unpack(snapshot, recovered, snapshot=True)
            if not (recovered / "brain/HOME.md").is_file() or not (recovered / "brain/.git/HEAD").is_file():
                raise ValueError("snapshot is missing the Brain or its Git history")
            for name in STATE:
                source, target = recovered / name, staging / name
                if source.exists():
                    if name == PurePosixPath("brain"):
                        shutil.copyfile(target / ".git/config", source / ".git/config")
                    if target.is_dir():
                        shutil.rmtree(target)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source.rename(target)
            restore_allocation(staging, snapshot, manifest, watermark)
        (staging / LINEAGE).write_text(installation + "\n")
        staging.rename(root)


def backup(root: Path, output: Path):
    from aos_jobs import allocation_checkpoint

    if output.is_relative_to(root):
        raise ValueError("backup output must be outside the installation")
    manifest = {
        "format": 1, "revision": revision(root), "lineage": lineage(root),
        "generation": uuid.uuid4().hex, "created_at": dt.datetime.now(dt.UTC).isoformat(),
        "job_years": allocation_checkpoint(root / "workspace"),
    }
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".core-backup-") as tmp:
        staging = Path(tmp) / "backup.tar.gz"
        with tarfile.open(staging, "w:gz") as tar:
            def checked(member):
                if env_file(PurePosixPath(member.name)) or member.name in (
                    "brain/.git/config", "brain/.git/config.worktree", "brain/.git/hooks",
                ) or (member.name.startswith("brain/.git/") and member.name.endswith(".lock")):
                    # Lock files are runtime state, not data. The Brain writer keeps two names for one lock (a hard link), which a
                    # snapshot cannot hold, and recreates both on first use.
                    return None
                validate_member(member, str(root), snapshot=True)
                return member

            content = json_bytes(manifest)
            header = tarfile.TarInfo(MANIFEST)
            header.size = len(content)
            header.mode = 0o600
            tar.addfile(header, io.BytesIO(content))
            for name in STATE:
                source = root / name
                if any(parent.is_symlink() for parent in source.parents if parent.is_relative_to(root)):
                    raise ValueError(f"symlink ancestor in installation state: {name}")
                if source.is_symlink() or source.exists():
                    tar.add(source, arcname=name.as_posix(), filter=checked)
        staging.chmod(0o600)
        os.link(staging, output)


def backend_env(root: Path, release: Path, password: Path, ui: Path, home: str) -> dict:
    """The only environment the backend sees. HOME is a throwaway directory, so anything that must outlive a restart
    (the Graphify runtime, the graph store) is pointed at a durable path explicitly."""
    workspace = root / "workspace"
    env = {
        "PATH": RUNTIME_PATH, "HOME": home, "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_NOSYSTEM": "1", "AOS_ROOT": str(workspace),
        "TTROS_BRAIN_ROOT": str(root / "brain"), "TTROS_CORE_PASSWORD_FILE": str(password),
        "TTROS_CORE_UI": str(ui), "PYTHONPATH": str(workspace / "dashboard/backend"),
        "TTROS_GRAPHIFY_ROOT": str(workspace / "graphify-brain"),
    }
    graphify = release.parent / "graphify/bin/python"  # release is releases/<rev>/release.tar
    if graphify.is_file():  # source intake rebuilds the Brain graph in its write transaction and needs this runtime
        env["TTROS_GRAPHIFY_PYTHON"] = str(graphify)
    if os.environ.get("TTROS_CORE_PUBLIC_HOST"):
        env["TTROS_CORE_PUBLIC_HOST"] = os.environ["TTROS_CORE_PUBLIC_HOST"]
    return env


def serve(root: Path, release: Path, password: Path, ui: Path, port: int, container: bool, lock_fd: int):
    if revision(root) != release_revision(release):
        raise ValueError("release differs from installation; restore a snapshot into a new directory")
    workspace = root / "workspace"
    if password.is_relative_to(root) or password.stat().st_mode & 0o077:
        raise ValueError("password file must be outside the installation and owner-only")
    with tempfile.TemporaryDirectory(prefix="ttros-core-home-") as home:
        env = backend_env(root, release, password, ui, home)
        command = [
            sys.executable, "-m", "uvicorn", "gateway:app", "--app-dir", str(workspace / "scripts/core_deploy"),
            "--host", "0.0.0.0" if container else "127.0.0.1", "--port", str(port),
            "--no-proxy-headers",
        ]
        # Keep the lock in the child if the parent is terminated unexpectedly.
        process = subprocess.Popen(command, cwd=workspace, env=env, pass_fds=(lock_fd,))
        forwarded = None

        def terminate(signum, _frame):
            nonlocal forwarded
            forwarded = signum
            process.send_signal(signum)

        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, terminate)
        try:
            result = process.wait()
            return 0 if forwarded is not None and result == -forwarded else result
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install")
    setup.add_argument("--release", type=Path, required=True)
    setup.add_argument("--snapshot", type=Path)
    setup.add_argument("--allocation-checkpoint", type=Path)
    save = commands.add_parser("backup")
    save.add_argument("output", type=Path)
    mark = commands.add_parser("checkpoint")
    mark.add_argument("--snapshot", type=Path, required=True)
    mark.add_argument("output", type=Path)
    run = commands.add_parser("serve")
    run.add_argument("--release", type=Path, required=True)
    run.add_argument("--ui", type=Path, required=True)
    run.add_argument("--password-file", type=Path, required=True)
    run.add_argument("--port", type=int, default=8010)
    run.add_argument("--container", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = args.root.absolute()
    try:
        if root.is_symlink():
            raise ValueError("installation root cannot be a symlink")
        root = root.resolve()
        sys.path.insert(0, str(SOURCE / "tools"))
        from aos_paths import AuthorityError, assert_authoritative_root

        try:
            assert_authoritative_root(root.parent)
        except AuthorityError as error:
            raise ValueError(str(error)) from error
        with lock(root) as handle:
            if args.command == "install":
                install(root, args.release, args.snapshot, args.allocation_checkpoint)
            elif args.command == "backup":
                backup(root, args.output.resolve())
            elif args.command == "checkpoint":
                checkpoint(root, args.snapshot, args.output.resolve())
            else:
                return serve(root, args.release, args.password_file.resolve(), args.ui.resolve(), args.port,
                             args.container, handle.fileno())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Core: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
