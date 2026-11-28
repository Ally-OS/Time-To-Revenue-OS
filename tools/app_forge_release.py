"""Isolated App Forge qualification for pinned Linux scanner releases."""
from __future__ import annotations

import hashlib
import io
import platform
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from app_forge import ForgeError, GITHUB, LICENSES, _get, _now, internal

VERIFIER = "security_qualification.acceptance"


def _isolated(root, spec):
    from aos_jobs import ISOLATED_MARKER

    if not (Path(root) / ISOLATED_MARKER).is_file() or spec["integration"]["verify"] != VERIFIER:
        raise ForgeError("input_invalid", "Scanner recipes require an isolated fixture Jobs store.")
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ForgeError("input_invalid", "These scanner artifacts require Linux x86_64.")


def assess(root, spec):
    _isolated(root, spec)
    source, package = spec["source"], spec["package"]
    base = f"{GITHUB}/repos/{source['repository']}"
    commit = _get(f"{base}/commits/{source['tag']}")["sha"]
    license_id = _get(f"{base}/license?ref={source['tag']}")["license"]["spdx_id"]
    release = _get(f"{base}/releases/tags/{source['tag']}")
    asset = next((a for a in release["assets"] if a["name"] == package["asset"]), {})
    advisories = _get(f"{base}/security-advisories?per_page=100")
    observed = {a["ghsa_id"]: [v["vulnerable_version_range"] for v in a["vulnerabilities"]]
                for a in advisories}
    reviewed = {key: [value] for key, value in spec["reviewed_repository_advisories"].items()}
    checks = [
        ("source tag", commit == source["commit"], commit),
        ("tagged licence", license_id == spec["license"]["spdx"] and license_id in LICENSES, license_id),
        ("published asset digest and URL", asset.get("digest") == package["integrity"]
         and asset.get("browser_download_url") == package["tarball"], asset.get("digest")),
        ("reviewed repository advisory ranges", observed == reviewed and len(advisories) < 100, observed),
    ]
    return {"recipe": spec["recipe"], "requirement": spec["requirement"], "assessed_at": _now(),
            "source": source, "package": package, "decision": "reuse" if all(row[1] for row in checks) else "defer",
            "rationale": "Reuse is limited to the pinned offline fixture qualification.",
            "checks": [{"check": title, "pass": ok, "observed": value} for title, ok, value in checks],
            "scanners": [{"scanner": "repository security advisories", "status": "read"}],
            "unknowns": ["Release metadata and content digests checked; no independent attestation or transitive licence audit."],
            "internal": internal(root, spec["requirement"], spec["owner"]), "license": spec["license"],
            "integration": spec["integration"], "limits": spec["limits"]}


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def binary(root, spec):
    _isolated(root, spec)
    name = spec["recipe"]
    path = Path(root) / "forge-cache" / name
    if not path.is_file() or _digest(path.read_bytes()) != spec["files"][name]:
        raise ForgeError("integrity_mismatch", f"No verified {name} binary is available in this fixture store.")
    return path


def install(root, spec):
    from aos_david_web import WebError, fetch

    _isolated(root, spec)
    package = spec["package"]

    def allow_url(url):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in {"github.com", "release-assets.githubusercontent.com"}:
            raise WebError("Release download redirected outside GitHub's asset hosts.")

    try:
        _, _, data = fetch(package["tarball"], "application/octet-stream",
                           max_bytes=package["max_bytes"], allow_url=allow_url)
    except WebError as exc:
        raise ForgeError("source_unavailable", str(exc)) from None
    if f"sha256:{_digest(data)}" != package["integrity"]:
        raise ForgeError("integrity_mismatch", "Release artifact differs from the pinned published digest.")
    name = spec["recipe"]
    release_format = package.get("format", "tar.gz")
    if release_format == "binary":
        body = data
    elif release_format == "tar.gz":
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                member = archive.getmember(package.get("member", name))
                if not member.isfile() or member.size > 32 * 1024**2:
                    raise ForgeError("integrity_mismatch", "Pinned scanner member is not a bounded regular file.")
                body = archive.extractfile(member).read()
        except (tarfile.TarError, KeyError, EOFError):
            raise ForgeError("integrity_mismatch", "Pinned scanner member is absent or malformed.") from None
    else:
        raise ForgeError("input_invalid", "Unsupported scanner release format.")
    if _digest(body) != spec["files"][name]:
        raise ForgeError("integrity_mismatch", "Extracted scanner differs from the pinned binary digest.")
    path = Path(root) / "forge-cache" / name
    path.parent.mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / name
        staged.write_bytes(body)
        staged.chmod(0o500)
        staged.replace(path)
    return {"recipe": name, "package": name, "version": package["version"], "integrity": package["integrity"],
            "binary_sha256": _digest(body), "installed_at": _now()}
