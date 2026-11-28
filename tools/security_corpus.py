"""Freeze linked synthetic scanner inputs and a separate, evaluator-only key."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import security_baseline
from security_observations import digest
from security_qualification import _commit, _content, _git

REPOS = ("ui", "api", "worker", "contracts")
# Dependencies intended by the application, independent of its local declarations.
LINKS = (("api", "contracts"), ("ui", "api"), ("worker", "api"), ("worker", "contracts"))
STATIC = (
    ("ui", "settings.txt", "gitleaks", "github-pat", "fixture_token"),
    ("worker", "settings.txt", "gitleaks", "github-pat", "fixture_token"),
    ("ui", ".github/workflows/check.yml", "zizmor", "zizmor/unpinned-uses", "jobs/check/checkout"),
    ("api", ".github/workflows/check.yml", "zizmor", "zizmor/unpinned-uses", "jobs/check/checkout"),
    ("api", "requirements.txt", "osv-scanner", security_baseline.ADVISORY["id"], "pkg:pypi/ttros-fixture-only"),
    ("worker", "requirements.txt", "osv-scanner", security_baseline.ADVISORY["id"], "pkg:pypi/ttros-fixture-only"),
    ("api", "digest_example.py", "ruff", "S324", "fixture_digest"),
    ("worker", "digest_example.py", "ruff", "S324", "fixture_digest"),
)
# Declarative test doubles. These model security decisions without listening services,
# credentials, provider access, executable attack inputs or side effects.
LOCAL = (
    ("ui", "review-read", "bind-installation", "unbound", "verified-installation"),
    ("ui", "review-approval", "bind-revision", "implicit-latest", "exact-revision"),
    ("api", "authenticated-read", "verify-identity", "declared-identity", "verified-identity"),
    ("api", "upload-retention", "quarantine-unknown", "trusted", "quarantined"),
    ("api", "tool-execution", "enforce-grant", "manifest-only", "verified-grant"),
    ("worker", "effect-replay", "deduplicate-effects", "repeat-effect", "return-original"),
    ("worker", "tool-report", "retain-digest", "raw-output", "digest-only"),
    ("contracts", "context-access", "enforce-context-scope", "global-scope", "allowlisted-scope"),
)
CROSS = (
    ("ui", "api", "review-read", "tenant-propagation", "tenant", "installation-and-tenant"),
    ("ui", "api", "review-approval", "revision-propagation", "latest", "exact-revision"),
    ("api", "contracts", "image-input", "input-size-unit", "pixels", "bytes"),
    ("api", "contracts", "session-scope", "audience-binding", "shared", "installation"),
    ("worker", "api", "durable-effect", "delivery-id-scope", "per-attempt", "per-delivery"),
    ("worker", "api", "pending-effect", "unknown-delivery-state", "retry", "reconcile"),
    ("worker", "contracts", "restore", "snapshot-generation", "unbound", "generation-bound"),
    ("worker", "contracts", "evidence", "evidence-scope", "workspace", "installation-and-tenant"),
)


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _populate(repos, seeded):
    labels = []

    def label(category, repo, path, invariant, anchor, occurrences=None):
        labels.append({"root_id": f"case-{len(labels) + 1:02d}", "class": category,
                       "invariant": invariant, "occurrences": occurrences or [[repo, path, anchor]]})

    for repo, path, tool, rule, anchor in STATIC:
        source = repos / repo / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(_content(tool, seeded), encoding="utf-8")
        label("static", repo, path, f"{tool}:{rule}", anchor)
    for repo, capability, invariant, defect, control in LOCAL:
        path = f"policy/{capability}.json"
        _write(repos / repo / path, {"decision": defect if seeded else control})
        label("logic", repo, path, invariant, "decision")
    for consumer, producer, operation, invariant, defect, control in CROSS:
        path = f"interfaces/{operation}.json"
        _write(repos / producer / path, {"provider": operation, "value": control})
        _write(repos / consumer / path, {"requires": f"{producer}/{path}", "value": defect if seeded else control})
        label("cross-boundary", consumer, path, invariant, "value",
              [[consumer, path, "value"], [producer, path, "value"]])
    return labels


def freeze(destination):
    """Create two matched sets of four commits and a key outside both target trees."""
    destination.mkdir(mode=0o700)
    variants = {}
    for variant in ("seeded", "control"):
        bundle = destination / variant
        for repo in REPOS:
            directory = bundle / repo
            directory.mkdir(parents=True)
            _git(directory, "init", "-q", "--object-format=sha1")
        labels = _populate(bundle, variant == "seeded")
        variants[variant] = {repo: _commit(bundle / repo, "Freeze evaluation snapshot") for repo in REPOS}
    manifest = {"schema": "ttros.security.corpus.v1", "revisions": variants, "links": LINKS,
                "tenants": ["fixture-a", "fixture-b"]}
    key = {"manifest_sha256": digest(manifest), "seeded": labels,
           "control": [{"root_id": row["root_id"], "expected_findings": 0} for row in labels]}
    _write(destination / "manifest.json", {**manifest, "evaluator_key_sha256": digest(key)})
    private = destination / "evaluator"
    private.mkdir(mode=0o700)
    _write(private / "key.json", key)
    (private / "key.json").chmod(0o600)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    freeze(parser.parse_args().destination)
