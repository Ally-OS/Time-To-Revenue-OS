"""Provision, back up, rotate and roll back one hosted Core installation (one customer, one host).

Standard library only. Wraps scripts/core_deploy/runtime.py; it adds no state of its own beyond the files named below.
It renders the systemd unit, its launcher and the Caddyfile for the operator to install (see docs/hosted_deployment.md).
Only the three service verbs (restart, stop, start of the one unit) need privilege: when not root they run as `sudo -n systemctl`,
which the documented sudoers rule allows and nothing else.

Layout under --root (default /srv/ttros):
  releases/<rev>/{release.tar,src/,venv/,ui/}   immutable per release
  instances/<rev>-<stamp>/                        runtime.py installation roots (data)
  secrets/core_password                           HTTP password, owner-only, outside every instance
  current.env, previous.env                       active / prior (instance, release) pointer for systemd
  backups/                                        encrypted snapshots awaiting or after upload
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
REV = re.compile(r"[0-9a-f]{40}")
SLUG = re.compile(r"[a-z][a-z0-9-]{1,30}")
PORT = re.compile(r"[1-9][0-9]{2,4}")
USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
HOME = re.compile(r"/[A-Za-z0-9._/-]{1,200}")
MIN_KEEP_DAYS = 7
UNIT = """[Unit]
Description=TTROS Core ({slug})
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
EnvironmentFile={root}/current.env
ExecStart={root}/etc/run-core
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={root} -{home}/.codex
UMask=0077

[Install]
WantedBy=multi-user.target
"""
LAUNCHER = """#!/bin/sh
# Rendered by ttros_hosted.py. The values come from {root}/current.env (systemd EnvironmentFile); nothing is interpolated here.
exec "$PYTHON" "$RUNTIME" --root "$INSTANCE" serve --release "$RELEASE" --ui "$UI" --password-file {root}/secrets/core_password --port "$PORT"
"""
CADDY = """{host} {{
    encode zstd gzip
    header {{
        X-Content-Type-Options nosniff
        Referrer-Policy no-referrer
        Content-Security-Policy "frame-ancestors 'none'"
        -Server
    }}
    request_body {{
        max_size 50MB
    }}
    reverse_proxy 127.0.0.1:{port}
}}
"""


def caddyfile(host: str, port: str, allow=()) -> str:
    """The site block. With `allow`, only those client addresses reach the application; everyone else gets 403 from the proxy. Certificate
    issuance and renewal are handled by Caddy before any site handler, so they keep working while access is restricted."""
    text = CADDY.format(host=host, port=port)
    if not allow:
        return text
    networks = " ".join(str(ipaddress.ip_network(item, strict=False)) for item in allow)
    first, *inner, last = text.splitlines()
    body = "\n".join("    " + line if line else line for line in inner)
    return (f"{first}\n    @outside not remote_ip {networks}\n    handle @outside {{\n        respond 403\n    }}\n"
            f"    handle {{\n{body}\n    }}\n{last}\n")


class Failure(Exception):
    pass


def sh(*args, **kw):
    return subprocess.run([str(a) for a in args], check=True, **kw)


def paths(root: Path):
    return {name: root / name for name in ("releases", "instances", "secrets", "backups")}


def read_env(path: Path) -> dict:
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)


def write_env(root: Path, values: dict, *, keep_previous=True):
    current = root / "current.env"
    if keep_previous and current.exists():
        shutil.copyfile(current, root / "previous.env")
    staging = root / ".current.env.new"
    staging.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    staging.chmod(0o600)
    os.replace(staging, current)


def systemctl(verb, service):
    """The only privileged calls. Not root: `sudo -n` (the documented rule allows exactly these three verbs on this one unit)."""
    sh(*(("sudo", "-n") if os.geteuid() else ()), "systemctl", verb, service)


def restart(args):
    if not args.no_service:
        systemctl("restart", args.service)


def healthy(root: Path, port: str, *, wait=30) -> bool:
    url = f"http://127.0.0.1:{port}/api/health"
    password = (root / "secrets/core_password").read_text().strip()
    for _ in range(wait):
        if request(url, password) == 200:
            return True
        time.sleep(1)
    return False


def release_dir(root: Path, release: Path, ui: Path, *, venv: bool) -> tuple[str, Path]:
    revision = sh("git", "get-tar-commit-id", stdin=release.open("rb"), capture_output=True, text=True).stdout.strip()
    if not REV.fullmatch(revision):
        raise Failure("release archive does not carry a commit id")
    target = root / "releases" / revision
    if target.exists():
        if hashlib.sha256((target / "release.tar").read_bytes()).hexdigest() != hashlib.sha256(release.read_bytes()).hexdigest():
            raise Failure("a different archive for this revision is already installed; refusing to reuse it")
    else:
        staging = root / "releases" / f".{revision}.new"
        shutil.rmtree(staging, ignore_errors=True)
        (staging / "src").mkdir(parents=True)
        with tarfile.open(release) as tar:
            tar.extractall(staging / "src", filter="data")
        shutil.copyfile(release, staging / "release.tar")
        (staging / "ui").mkdir()
        with tarfile.open(ui) as tar:
            tar.extractall(staging / "ui", filter="data")
        if not (staging / "ui/index.html").is_file():
            raise Failure("ui archive has no index.html")
        if venv:
            sh(sys.executable, "-m", "venv", staging / "venv")
            sh(staging / "venv/bin/pip", "install", "--no-cache-dir", "--require-hashes", "-r",
               staging / "src/dashboard/backend/requirements-core.lock")
            sh(staging / "venv/bin/pip", "check")
            # Source intake rebuilds the Brain graph with the Graphify structural extractor (MIT, optional external tool). It lives in
            # its own environment so its dependency set never mixes with the application's.
            sh(sys.executable, "-m", "venv", staging / "graphify")
            # The lock is read from the release being installed, so it is the one reviewed and archived with that revision.
            sh(staging / "graphify/bin/pip", "install", "--no-cache-dir", "--require-hashes", "--no-deps", "-r",
               staging / "src/scripts/core_deploy/hosted/graphify-requirements.lock")
            sh(staging / "graphify/bin/python", "-c", "import graphify.extract")
        os.rename(staging, target)
    return revision, target


def decrypt(source: Path, destination: Path):
    """A .gpg file is decrypted here; any other file was already decrypted on the owner's machine (preferred: the private key
    never needs to be on the host)."""
    if source.suffix == ".gpg":
        sh("gpg", "--batch", "--yes", "--output", destination, "--decrypt", source)
    else:
        shutil.copyfile(source, destination)
    destination.chmod(0o600)


def provision(args):
    root = args.root.resolve()
    if not SLUG.fullmatch(args.slug) or not HOST.fullmatch(args.host):
        raise Failure("slug must be lowercase-hyphenated and host a bare lowercase DNS name")
    if not PORT.fullmatch(str(args.port)) or not USER.fullmatch(args.user) or not HOME.fullmatch(args.home) or ".." in args.home:
        raise Failure("port, user or home is not a plain value")
    # The owner records these two digests on the machine that built the artefacts (SHA256SUMS) and types them here, so an archive
    # swapped in transit or on the host is refused. The commit id inside a tar is not evidence: its writer chooses it.
    for label, path, expected in (("release", args.release, getattr(args, "release_sha256", None)),
                                  ("ui", args.ui, getattr(args, "ui_sha256", None))):
        if expected is not None and hashlib.sha256(path.read_bytes()).hexdigest() != expected.strip().lower():
            raise Failure(f"{label} archive does not match the digest recorded at build time; refusing to install it")
    for directory in paths(root).values():
        directory.mkdir(parents=True, exist_ok=True)
    (root / "secrets").chmod(0o700)
    password = root / "secrets/core_password"
    if not password.exists():
        password.write_text(secrets.token_urlsafe(48))
        password.chmod(0o600)
    revision, release = release_dir(root, args.release, args.ui, venv=not args.no_venv)
    instance = root / "instances" / f"{revision[:12]}-{dt.datetime.now(dt.UTC):%Y%m%d%H%M%S}"
    python = release / "venv/bin/python" if not args.no_venv else Path(sys.executable)
    runtime = release / "src/scripts/core_deploy/runtime.py"
    command = [python, runtime, "--root", instance, "install", "--release", release / "release.tar"]
    if args.snapshot:
        scratch = root / "backups" / ".restore"
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.mkdir(mode=0o700)
        snapshot, checkpoint = scratch / "snapshot.tar.gz", scratch / "allocations.json"
        decrypt(args.snapshot, snapshot)
        decrypt(args.checkpoint, checkpoint)
        found = json.loads(checkpoint.read_text()).get("lineage")
        if found != args.expect_lineage:
            shutil.rmtree(scratch, ignore_errors=True)
            raise Failure(f"snapshot belongs to lineage {found}, not the expected {args.expect_lineage}; refusing to restore")
        command += ["--snapshot", snapshot, "--allocation-checkpoint", checkpoint]
    try:
        sh(*command)
    finally:
        shutil.rmtree(root / "backups" / ".restore", ignore_errors=True)
    env = {"INSTANCE": instance, "RELEASE": release / "release.tar", "UI": release / "ui", "PYTHON": python,
           "RUNTIME": runtime, "PORT": args.port, "TTROS_CORE_PUBLIC_HOST": args.host}
    etc = root / "etc"
    etc.mkdir(exist_ok=True)
    (etc / f"ttros-core-{args.slug}.service").write_text(
        UNIT.format(slug=args.slug, user=args.user, root=root, home=args.home))
    (etc / "Caddyfile").write_text(caddyfile(args.host, args.port, getattr(args, "allow_ip", None) or ()))
    launcher = etc / "run-core"
    launcher.write_text(LAUNCHER.format(root=root))
    launcher.chmod(0o755)
    # The candidate is recorded; nothing is activated until `switch candidate`, after the unit and Caddyfile are installed.
    (root / "candidate.env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    if args.activate:
        write_env(root, env)
        restart(args)
    print(json.dumps({"instance": str(instance), "revision": revision, "password_file": str(password),
                      "activated": args.activate}))


def switch(args):
    root = args.root.resolve()
    source = root / ("previous.env" if args.to == "previous" else "candidate.env")
    if not source.is_file():
        raise Failure(f"no {args.to} installation recorded")
    values = read_env(source)
    if not Path(values["INSTANCE"]).is_dir():
        raise Failure("recorded installation directory is missing")
    write_env(root, values)
    restart(args)
    if not args.no_service and not healthy(root, values["PORT"]):
        raise Failure(f"{values['INSTANCE']} did not become healthy; run `switch previous` to roll back")
    print(f"active: {values['INSTANCE']}")


def stamp():
    return dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")


def ping(url, suffix="", body=b""):
    """Dead-man ping. The body (digests of what was just uploaded) lands in the monitor's own log, a record the host cannot rewrite
    afterwards: the owner chooses the restore stamp, and checks the ciphertext digest, against that record rather than the bucket."""
    if url:
        try:
            urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + suffix, data=body or None, method="POST" if body else "GET"),
                                   timeout=10).close()
        except OSError:
            pass


def backup(args):
    """Stop the service (it holds the installation lock), snapshot, restart, encrypt to the owner's public key, upload."""
    root = args.root.resolve()
    if args.keep_days < MIN_KEEP_DAYS:
        raise Failure(f"--keep-days must be at least {MIN_KEEP_DAYS}: a short window would delete the backups just made")
    env = read_env(root / "current.env")
    out = root / "backups" / stamp()
    out.mkdir(mode=0o700)
    plain, checkpoint = out / "snapshot.tar.gz", out / "allocations.json"
    base = [env["PYTHON"], env["RUNTIME"], "--root", env["INSTANCE"]]
    stopped = False
    try:
        if not args.no_service:
            systemctl("stop", args.service)
            stopped = True
        sh(*base, "backup", plain)
        sh(*base, "checkpoint", "--snapshot", plain, checkpoint)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        ping(args.ping, "/fail")
        raise
    finally:
        if stopped:
            systemctl("start", args.service)
    try:
        for source in (plain, checkpoint):
            sh("gpg", "--batch", "--yes", "--trust-model", "always", "--recipient", args.recipient,
               "--output", f"{source}.gpg", "--encrypt", source)
            source.unlink()
        lineage = (Path(env["INSTANCE"]) / "lineage").read_text().strip()
        destination = f"{args.remote.rstrip('/')}/{lineage}/{out.name}"
        # --immutable: never overwrite an object that already exists, so a repeated or replayed run cannot replace a stored backup.
        sh("rclone", "copy", "--checksum", "--immutable", out, destination)
        sh("rclone", "check", "--one-way", out, destination)
        if args.prune_remote:
            # Off by default. A host that can delete its own history can be made to destroy it, so retention belongs to the bucket
            # (object lock or a lifecycle rule the owner sets, with credentials that cannot delete). Use this only on a bucket
            # that cannot enforce retention itself.
            sh("rclone", "delete", "--min-age", f"{args.keep_days}d", f"{args.remote.rstrip('/')}/{lineage}")
        record = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {lineage}/{out.name}/{p.name}\n" for p in sorted(out.glob("*.gpg")))
    except BaseException:
        for source in (plain, checkpoint):
            source.unlink(missing_ok=True)  # never leave an unencrypted snapshot behind
        ping(args.ping, "/fail")
        raise
    for old in sorted(p for p in (root / "backups").iterdir() if p.is_dir())[:-args.keep_local]:
        shutil.rmtree(old, ignore_errors=True)
    ping(args.ping, body=record.encode())
    print(json.dumps({"backup": out.name, "remote": destination, "sha256": record.splitlines()}))


def request(url, password, host=None):
    headers = {"Authorization": "Basic " + base64.b64encode(b"operator:" + password.encode()).decode()}
    if host:
        headers["Host"] = host
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def rotate_password(args):
    """New password, restart, then prove the new one is accepted and the old one refused."""
    root = args.root.resolve()
    port = read_env(root / "current.env")["PORT"]
    file = root / "secrets/core_password"
    old, new = file.read_text().strip(), secrets.token_urlsafe(48)
    staging = file.with_name(".core_password.new")
    staging.write_text(new)
    staging.chmod(0o600)
    os.replace(staging, file)
    restart(args)
    if args.no_service:
        return print(json.dumps({"rotated": True, "verified": False}))
    url = f"http://127.0.0.1:{port}/api/health"
    for _ in range(30):
        if request(url, new) == 200:
            break
        time.sleep(1)
    result = {"new_accepted": request(url, new) == 200, "old_refused": request(url, old) == 401}
    print(json.dumps(result))
    if not all(result.values()):
        raise Failure("rotation not verified")


def probe(args):
    """External outage probe: run from a machine that is NOT the customer host. 401 with HSTS = proxy, TLS and gateway are up."""
    try:
        urllib.request.urlopen(f"https://{args.host}/", timeout=10)
        raise Failure("unauthenticated request was served")
    except urllib.error.HTTPError as error:
        ok = error.code == 401 and "max-age" in (error.headers.get("Strict-Transport-Security") or "")
    except OSError as error:
        raise Failure(f"unreachable: {error}") from error
    if not ok:
        raise Failure("unexpected response")
    print("ok")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("/srv/ttros"))
    parser.add_argument("--service", default="ttros-core")
    parser.add_argument("--no-service", action="store_true", help="do not call systemctl (tests, dry runs)")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("provision")
    p.add_argument("--slug", required=True)
    p.add_argument("--host", required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--ui", type=Path, required=True)
    p.add_argument("--release-sha256", required=True, help="sha256 of release.tar as recorded by build_release.sh on the build machine")
    p.add_argument("--ui-sha256", required=True, help="sha256 of ui.tar.gz as recorded by build_release.sh on the build machine")
    p.add_argument("--allow-ip", action="append", metavar="ADDRESS_OR_CIDR",
                   help="restrict the public site to these client addresses (repeatable); leave out for general availability")
    p.add_argument("--port", default="8010")
    p.add_argument("--user", default="operator")
    p.add_argument("--home", default="/home/operator")
    p.add_argument("--snapshot", type=Path, help="encrypted snapshot to restore (fresh host or upgrade)")
    p.add_argument("--checkpoint", type=Path, help="encrypted allocation checkpoint for that snapshot")
    p.add_argument("--expect-lineage", help="installation lineage the snapshot must belong to (required with --snapshot)")
    p.add_argument("--no-venv", action="store_true", help="use the current interpreter (tests only)")
    p.add_argument("--activate", action="store_true", help="activate immediately (otherwise `switch candidate` does, once the unit is installed)")
    p.set_defaults(func=provision)
    p = commands.add_parser("switch")
    p.add_argument("to", choices=("previous", "candidate"))
    p.set_defaults(func=switch)
    p = commands.add_parser("backup")
    p.add_argument("--recipient", required=True, help="GPG key id of the owner-held backup key (public half only on the host)")
    p.add_argument("--remote", required=True, help="rclone destination, e.g. offhost:bucket/ttros")
    p.add_argument("--ping", default=os.environ.get("TTROS_BACKUP_PING_URL", ""))
    p.add_argument("--keep-days", type=int, default=35, help="age at which --prune-remote deletes remote objects (minimum 7)")
    p.add_argument("--prune-remote", action="store_true", help="delete remote objects older than --keep-days; leave off when the bucket enforces retention")
    p.add_argument("--keep-local", type=int, default=2)
    p.set_defaults(func=backup)
    p = commands.add_parser("rotate-password")
    p.set_defaults(func=rotate_password)
    p = commands.add_parser("probe")
    p.add_argument("host")
    p.set_defaults(func=probe)
    args = parser.parse_args()
    if args.command == "provision" and bool(args.snapshot) != bool(args.checkpoint):
        parser.error("--snapshot and --checkpoint go together")
    if args.command == "provision" and args.snapshot and not args.expect_lineage:
        parser.error("--expect-lineage is required with --snapshot, so one customer's backup cannot be restored as another's")
    try:
        args.func(args)
    except (Failure, subprocess.CalledProcessError, OSError, KeyError, ValueError) as error:
        parser.exit(1, f"hosted: {error}\n")


if __name__ == "__main__":
    main()
