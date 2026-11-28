"""Evidence contract shared by security adapters and the existing issue authority.

This module projects evidence in memory. Issue lifecycle and issue URLs belong
to the tracker. An absent finding, including in a complete run, cannot close it.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath

SCHEMA = "ttros.security.observation.v1"
ISSUE_NAMESPACE = uuid.UUID("82d42743-66be-4c68-9e74-f78f4ae6d017")
STATUSES = frozenset({"complete", "partial", "failed", "skipped"})


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Asset:
    installation: str
    tenant: str
    repository_id: str

    def __post_init__(self):
        if not all(re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", value) for value in
                   (self.installation, self.tenant, self.repository_id)):
            raise ValueError("Asset needs scoped installation, tenant and immutable repository identifiers.")


@dataclass(frozen=True)
class Finding:
    """Adapters supply reviewed semantic anchors. Unknown equivalences stay tool-local."""
    rule: str
    path: str
    anchor: str
    invariant: str
    line: int

    def __post_init__(self):
        path = PurePosixPath(self.path)
        if (path.is_absolute() or ".." in path.parts or path.as_posix() != self.path
                or self.path == "." or "\\" in self.path or self.line < 1):
            raise ValueError("Finding needs a repository-relative source location.")
        if not all(re.fullmatch(r"[A-Za-z0-9_.:/-]{1,160}", value)
                   for value in (self.rule, self.anchor, self.invariant)):
            raise ValueError("Finding needs normalized rule, anchor and invariant identifiers.")

    def issue_id(self, asset):
        root = [asdict(asset), self.invariant, self.path, self.anchor]
        return str(uuid.uuid5(ISSUE_NAMESPACE, digest(root)))


def observation(*, asset, job_id, run_id, revision, engine, version, engine_sha256, rules_sha256,
                config_sha256, covered, excluded, status, started_at, finished_at, resources,
                raw_report_sha256, findings=(), failure=None, advisory_db_sha256=None):
    if status not in STATUSES or ((status == "complete") == bool(failure)):
        raise ValueError("Complete runs have no failure and incomplete runs must explain the coverage gap.")
    if status in {"failed", "skipped"} and findings:
        raise ValueError("Failed or skipped runs cannot assert findings.")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise ValueError("Observation target needs an immutable revision.")
    if status == "complete" and (not covered or raw_report_sha256 is None):
        raise ValueError("A complete run needs coverage and a report digest.")
    for value in (engine_sha256, rules_sha256, config_sha256, raw_report_sha256, advisory_db_sha256):
        if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Evidence digests must use SHA-256.")
    scope = asdict(asset)
    tool = {"name": engine, "version": version, "binary_sha256": engine_sha256,
            "rules_sha256": rules_sha256, "config_sha256": config_sha256, "advisory_db_sha256": advisory_db_sha256}
    coverage = {"covered": sorted(set(covered)), "excluded": sorted(set(excluded))}
    return {"schema": SCHEMA, "asset": scope, "job_id": job_id, "run_id": run_id,
            "revision": revision, "tool": tool, "coverage": coverage,
            "scan_key": digest([scope, revision, tool, coverage]), "status": status, "failure": failure,
            "started_at": started_at, "finished_at": finished_at, "resources": resources,
            "raw_report_sha256": raw_report_sha256,
            "findings": [{**asdict(f), "issue_id": f.issue_id(asset)} for f in findings]}


def project(asset, observations):
    """Group exact roots in one authorized asset. Keep evidence per independent run."""
    scope = asdict(asset)
    runs, issues = {}, {}
    for row in observations:
        if row["schema"] != SCHEMA or row["asset"] != scope:
            raise ValueError("Observation belongs to another asset or contract.")
        run_id = row["run_id"]
        if run_id in runs:
            if runs[run_id] != row:
                raise ValueError("Run ID was reused with different evidence.")
            continue
        runs[run_id] = row
        for data in row["findings"]:
            finding = Finding(**{k: v for k, v in data.items() if k != "issue_id"})
            key = finding.issue_id(asset)
            if data["issue_id"] != key:
                raise ValueError("Finding identity differs from its normalized root.")
            evidence = {"run_id": run_id, "job_id": row["job_id"], "engine": row["tool"]["name"],
                        "revision": row["revision"], "rule": finding.rule, "line": finding.line}
            issues.setdefault(key, {})[digest(evidence)] = evidence
    return {"issues": {key: list(evidence.values()) for key, evidence in issues.items()},
            "incomplete_runs": {key: row["status"] for key, row in runs.items() if row["status"] != "complete"}}
