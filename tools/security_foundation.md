# Engineering Workshop security foundation

Revisit when adding an engine, asset or issue writer. Last touched 2026-11-28.

The private [security inventory](../company/security/inventory.json) owns Workshop
asset identity and security metadata for the operator's engineering repositories.
Website, Connections and client boundaries stay with the source registries named
in the inventory. Update the evidence timestamp and upstream SHA when refreshing
an asset. The Core export edge is known. Revision mapping, deployment digests
and recovery objectives remain unverified. Both inventory assets have scanning disabled.

Private GitHub Issues in the inventory is the issue lifecycle authority for this
scope. The stable reference for a future writer is the exact issue-body marker
`ttros-security-id: <UUID>`. A writer would match that marker in the scoped
repository before considering creation, recover ambiguous submissions by their
original identity, and refuse duplicate marker matches. This slice exercises the
evidence contract and reads existing issue metadata. Issue writes are disabled.

## Evidence contract

[security_observations.py](security_observations.py) builds
`ttros.security.observation.v1` from normalized adapter data. An observation
identifies the installation, tenant and immutable repository ID, exact revision,
Job and run, engine/version/binary/rules/config and optional advisory digest,
coverage and exclusions, run status, timestamps, report digest and resources.
The scan key covers scope, revision, tool and coverage. Raw artifacts stay
disposable. The receipt retains redacted normalized fields and a report hash.

Issue identity is UUIDv5 over the scoped asset, violated invariant,
repository-relative path and a reviewed semantic anchor. Version, revision, tool
rule and line are evidence. Adapters must use a tool-specific invariant for
unverified equivalence and must never submit secret text as an anchor. This
fixture's secret anchor is a synthetic source symbol. A production secret
adapter would need a separately scoped keyed fingerprint and tests for distinct
secrets at the same location.

The projection groups evidence by identity, recognizes an identical replay and
rejects a conflicting replay or a different asset. Partial observations can
contribute a detected finding while recording the coverage gap. Failed and
skipped observations provide status only. A missing finding leaves prior
evidence intact even after a complete run. A repair requires verification from
a fresh snapshot of the repaired revision. Issue state changes belong to GitHub
Issues.

## Reproduce the fixture acceptance

Run on Linux x86_64 with Python 3.12, Git, bubblewrap with user namespaces, and a
systemd user manager with a cgroup v2 memory controller. Public HTTPS is used by
App Forge assessment and download. The scanner processes run with only loopback,
a clean environment, read-only Git snapshots, ephemeral scratch and no host
home. Each run gets two or fewer CPUs, a 2 GiB memory cgroup with swap disabled,
two 16 MiB scratch mounts and at most 60 seconds. The fixture workflows are
analyzed as files.

```bash
dashboard/backend/.venv/bin/python tools/security_qualification.py /tmp/ttros-security-new-receipt
```

Use a new destination directory for each run. The runner submits assess,
install and verify Jobs through App Forge, checks replay of the verify Job, and
exports native Job receipts and evidence. Pinned release metadata and downloaded
archive and binary digests must agree. This qualifies Gitleaks for the synthetic
committed snapshot and zizmor for the synthetic CI workflow. The reports record
upstream licence and repository advisory metadata. Independent artifact
attestations and transitive dependency licence verification remain open.

The fixture verify Job also owns the repair. It holds an exclusive checkout
lock, rejects a concurrent contender and rejects a stale base. It commits the
predefined fixture correction and scans a new read-only snapshot. A fixture
reference checker independently confirms the same CI root as zizmor. The
projection has one issue with evidence from both. The malformed workflow
produces an actual failed scanner run. The focused tests exercise partial and
skipped observations, conflicting evidence, tenant isolation and separate roots.

The output includes wall time, scanner CPU and peak RSS, allocated capture
scratch and output bytes. Job-level CPU covers the harness and children. The
overall footprint includes the two disposable installed binaries. The
deterministic Jobs invoke zero models. Codex workbench token usage is unavailable.

## Application and recovery acceptance interface

Attach a JSON artifact to the owning Job or store it beside that Job's private
receipt. Use schema `ttros.security.acceptance.v1` with these fields.

| Field | Evidence |
| --- | --- |
| `job_id` | Existing owning Job ID |
| `revision` and `fixture_sha256` | Exact application commit and digest of the input fixture manifest |
| `scope` | Opaque installation IDs and tenant or reviewer IDs used in the test |
| `checks[]` | `case_id`, `expected`, `observed`, `status` (`pass`, `fail`, or `blocked`), and `evidence_sha256` over the redacted assertion evidence |
| `token_usage` | Measured job usage or `unavailable` |

Keep raw artifacts in the owning lane's private fixture directory. Hash redacted
evidence after removing credentials, cookies, private paths and private file
content. Record which check failed when an assertion exits early.

AF01 should include `authentication`, `installation-isolation`, `bounded-image`,
`hash-and-quarantine`, `stale-approval`, and `transactional-sink`. Confirm that
both installations start with distinct reviewers and databases, denied actions
leave the sink unchanged, and approval of the exact revision appears once after
replay. Include both the valid image and the size or decode rejection.

For a Core recovery drill include `fresh-install`, `backup-consistency`,
`restore-integrity`, `secrets-reprovisioned`, `installation-isolation`,
`job-sequence-and-replay`, `upgrade-rollback`, and `outage-signal`.
Bind the evidence to the snapshot generation and record the requested recovery
objectives and measured restore duration and data age. Exercise a committed
SQLite write, an uncommitted control, a durable Job and its dedupe identity.
If IDs were issued after a snapshot, recovery must preserve or reconcile the
later allocation high-water mark before processing new Jobs.

## Extended scanner baseline

The existing qualification command accepts repeated `--recipe` selectors. The
default covers Gitleaks, zizmor, OSV-Scanner and Ruff. When public assessment
metadata is unavailable, `--verify-pinned` runs only the existing install and
verify Jobs. Its summary labels the result `pinned_replay_only`. Use an ordinary
assessment run to establish current provenance and repository advisory checks.

OSV-Scanner reads a fixed synthetic advisory dataset for one PyPI dependency
and checks its alias, lockfile coverage and incomplete status when the database
is missing. Ruff runs its Python security rules and verifies a weak hash
finding and its corrected control. The OSV case does not measure advisory feed
freshness or exercise other ecosystems. Ruff qualifies only its synthetic
Python checks.

Run `python3 tools/security_corpus.py NEW_DIRECTORY` to reproduce the matched
snapshots and evaluator key. The manifest binds four Git revisions for each of
two variants and four declared repository edges. Expose only the authorized
snapshot to each scanner. The evaluator key stays in a separate directory with
owner-only permissions. The static baseline scores eight seeded cases and eight
controls across the four Forge recipes. The other sixteen matched pairs are
declarative logic and interface fixtures for a later comparative evaluation.
