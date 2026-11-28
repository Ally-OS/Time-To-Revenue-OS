"""Pinned static-analysis inputs and adapters for synthetic App Forge qualification."""
from __future__ import annotations

import json
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from security_observations import Finding

PATHS = {"osv-scanner": "requirements.txt", "ruff": "digest_example.py"}
ADVISORY = {
    "schema_version": "1.6.0",
    "id": "TTROS-FIXTURE-0001",
    "modified": "2026-01-01T00:00:00Z",
    "aliases": ["TTROS-FIXTURE-ALIAS-0001"],
    "affected": [{
        "package": {"ecosystem": "PyPI", "name": "ttros-fixture-only"},
        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "1.1.0"}]}],
    }],
}


def content(name, seeded):
    if name == "osv-scanner":
        return "ttros-fixture-only==" + ("1.0.0" if seeded else "1.1.0") + "\n"
    algorithm = "md5" if seeded else "sha256"
    return f"import hashlib\n\ndef fixture_digest(data):\n    return hashlib.{algorithm}(data).hexdigest()\n"


def prepare(root, name, path, *, omit_database=False):
    """Return scanner arguments, read-only mounts and advisory dataset bytes."""
    if name == "ruff":
        return (["/scanner", "check", "--isolated", "--no-cache", "--select", "S",
                 "--output-format", "json", f"/src/{path}"], [], None)
    cache = root / "advisory-db"
    cache.mkdir()
    data = None
    if not omit_database:
        db = cache / "osv-scalibr" / "PyPI" / "all.zip"
        db.parent.mkdir(parents=True)
        with ZipFile(db, "w") as archive:
            archive.writestr(ZipInfo(f"{ADVISORY['id']}.json"), json.dumps(ADVISORY), compress_type=ZIP_STORED)
        data = db.read_bytes()
    return (["/scanner", "scan", "source", "--offline", "--no-resolve", "--format", "json",
             "--all-packages", "--lockfile", f"/src/{path}"],
            ["--ro-bind", str(cache), "/advisory-db", "--setenv",
             "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY", "/advisory-db"], data)


def findings(name, report, path, snapshot):
    if name == "ruff":
        result = []
        for row in report:
            if row["code"] != "S324" or row["filename"] != f"/src/{path}" or result:
                raise ValueError("Unexpected static-analysis rule or location.")
            result.append(Finding("S324", path, "fixture_digest", "python.weak-digest", row["location"]["row"]))
        return result

    sources = report["results"]
    if len(sources) != 1 or sources[0]["source"]["path"] != f"/src/{path}":
        raise ValueError("The dependency report did not cover the expected lockfile.")
    packages = sources[0]["packages"]
    if len(packages) != 1:
        raise ValueError("The dependency report did not cover the expected package.")
    row, = packages
    package = row["package"]
    entry = f"{package['name']}=={package['version']}"
    lines = (snapshot / path).read_text().splitlines()
    if (package["ecosystem"] != "PyPI" or package["name"] != "ttros-fixture-only"
            or lines.count(entry) != 1):
        raise ValueError("The dependency report does not match the fixture lockfile.")
    ids = {advisory["id"] for advisory in row.get("vulnerabilities", [])}
    if not ids:
        return []
    if ids != {ADVISORY["id"]} or set(row["vulnerabilities"][0]["aliases"]) != set(ADVISORY["aliases"]):
        raise ValueError("Unknown dependency advisory or alias.")
    return [Finding(ADVISORY["id"], path, "pkg:pypi/ttros-fixture-only",
                    "dependency.fixture-advisory-0001", lines.index(entry) + 1)]
