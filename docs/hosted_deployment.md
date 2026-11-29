# Hosted Core: one customer, one host

Smallest secure installation: one Linux VM per customer, Core behind Caddy (automatic TLS), one HTTP password, one
Business Brain, the customer's own model subscription. No shared tenancy. `scripts/core_deploy/hosted/ttros_hosted.py`
is standard-library Python over the already-accepted `scripts/core_deploy/runtime.py`. It runs as the unprivileged `operator`
user; only `systemctl restart|stop|start` of the one unit is privileged (see the sudoers rule in section 3).

Frontend: never run the Vite dev server in public. `build_release.sh` builds `ui.tar.gz` (production bundle) from the
release archive; the gateway serves it as static files.

## 1. Build (trusted machine, once per release)
    scripts/core_deploy/hosted/build_release.sh <commit> out/        # release.tar, ui.tar.gz, SHA256SUMS, REVISION
Copy the three files to the host and verify `sha256sum -c SHA256SUMS`.

## 2. Host (Ubuntu 24.04 LTS, 2+ vCPU, 4+ GB RAM, 40+ GB disk; ports 80/443 only)
    apt-get update && apt-get install -y python3-venv git gnupg rclone caddy nodejs npm
    useradd --system --create-home --shell /usr/sbin/nologin operator
    install -d -o operator -g operator -m 700 /srv/ttros
    sudo -u operator npm install -g --prefix /home/operator/.local/npm @openai/codex@0.167.0
Node must be on the system PATH (`/usr/bin/node`); ModelPort refuses any `*_API_KEY` or base-URL variable.
DNS: an A/AAAA record for the customer hostname pointing at the host.

## 3. Provision
    sudo -u operator python3 ttros_hosted.py --root /srv/ttros provision --slug <slug> --host <host> \
        --release release.tar --ui ui.tar.gz                     # records the candidate; activates nothing
    install -m 644 /srv/ttros/etc/ttros-core-<slug>.service /etc/systemd/system/ttros-core.service
    install -m 644 /srv/ttros/etc/Caddyfile /etc/caddy/Caddyfile
    echo 'operator ALL=(root) NOPASSWD: /usr/bin/systemctl restart ttros-core, /usr/bin/systemctl stop ttros-core, /usr/bin/systemctl start ttros-core' \
        > /etc/sudoers.d/ttros-core && chmod 440 /etc/sudoers.d/ttros-core && visudo -cf /etc/sudoers.d/ttros-core
    systemctl daemon-reload && systemctl enable ttros-core && systemctl reload caddy
    sudo -u operator python3 ttros_hosted.py --root /srv/ttros switch candidate   # starts it and waits for /api/health
The unit starts `/srv/ttros/etc/run-core`, a launcher rendered at provision time that reads the active installation from
`current.env` (systemd does not allow a variable as the first word of `ExecStart`). The sudoers rule is the only privilege the
operator user holds; it cannot start or stop any other unit.
Provisioning builds two environments under `releases/<rev>/`: `venv/` from `requirements-core.lock` and `graphify/` with the pinned
`graphifyy==0.9.11` extractor (MIT, optional external tool). Source intake rebuilds the Brain graph inside its write transaction, so
without `graphify/` every uploaded or fetched source would be refused. The runtime points the backend at it through
`TTROS_GRAPHIFY_PYTHON` and keeps the graph store in `workspace/graphify-brain` (derived, rebuilt on the next intake; not in the
snapshot). Provisioning needs outbound access to the Python package index.
The password is in `/srv/ttros/secrets/core_password` (user `operator`). Share it with the customer through their own
password manager, never by chat or email.

## 3a. First owner onboarding (Customer01)
After the owner signs in, the Company Home banner opens the setup flow: business details, optional website and file sources, an
adaptive interview, brand and voice review, then one held, branded first package. Every raw upload is kept byte-for-byte under
`workspace/company/onboarding/sources/<sha256>`; owner answers, corrections and approvals, brand revisions, the installation's
writing profile and the marketing settings are all in the snapshot contract (`STATE` in `runtime.py`, tested against what the product
writes). The first package makes no model call. Nothing is sent or published.

### Release the first-package tool (explicit owner command)
A new installation ships every agent as `candidate`, and nothing runs until a package is released by an explicit command naming that
exact package. The first package is rendered in code from the owner's own approved answers (plan `marketing.package`) and needs one
deterministic tool, `shared.brain_retrieve`, released to `canary`; no drafting agent is involved. Run on the host, with the
installation's own password (the digest binds the command to the exact package bytes shipped in this release):

    REV=$(cut -d= -f2 <(grep '^RELEASE=' /srv/ttros/current.env) | xargs dirname | xargs basename)
    DIGEST=$(PYTHONPATH=/srv/ttros/releases/$REV/src/tools python3 -c "from pathlib import Path; from aos_agents.package import load_package; \
      print(load_package('shared.brain_retrieve@0.1.0', Path('/srv/ttros/releases/$REV/src')).content_sha256)")
    curl -sS -u "operator:$(cat /srv/ttros/secrets/core_password)" -H 'Content-Type: application/json' \
      -H 'X-TTROS-Connections: 1' -H 'Origin: https://<host>' \
      -d "{\"agent\":\"shared.brain_retrieve@0.1.0\",\"state\":\"canary\",\"package_sha256\":\"$DIGEST\"}" \
      https://<host>/api/agents/release        # expects "promoted": true and basis authenticated_explicit_release_command

Releasing the drafting agents (`marketing.linkedin_post`, `marketing.post_check`, `shared.cite_verify`) the same way is a separate
decision; they use the customer's model connection and are not needed for onboarding.

## 4. Customer model authentication (their subscription, not ours)
    sudo -u operator env CODEX_HOME=/home/operator/.codex /home/operator/.local/npm/bin/codex login --device-auth
The customer completes the device sign-in with their own ChatGPT account. Check: `codex login status` and a David turn.
Without a login David refuses (`quota_unavailable`, zero model calls); there is no paid API fallback.

## 5. Encrypted off-host backup (nightly)
Create the key pair on the owner's machine, never on the host: `gpg --quick-gen-key backup-<slug>@<owner-domain>`,
export only the public key to the host (`gpg --import`), keep the private key and its passphrase offline. The private key
is never imported on the host (see section 6).
Use a bucket with versioning or object lock, and credentials scoped to this customer's prefix. A host that can delete its own
history can be used to destroy it; `--keep-days` below 7 is refused by the tool, but only the provider can enforce write-once.
    rclone config                                  # S3-compatible bucket, credentials scoped to this customer's prefix
    echo '17 3 * * * operator TTROS_BACKUP_PING_URL=<dead-man URL> python3 /srv/ttros/ttros_hosted.py --root /srv/ttros backup --recipient <keyid> --remote <remote>:<bucket>/<slug>' > /etc/cron.d/ttros-backup
Each run stops the service for seconds (the runtime holds the installation lock), snapshots, restarts, encrypts the snapshot
and its allocation checkpoint to the public key, uploads and verifies, prunes remote objects older than 35 days, then pings
the dead-man URL. A missed or failed run alerts.

## 6. Fresh-host restore
Decrypt on the owner's machine, where the private key lives: `rclone copy <remote>:<bucket>/<slug>/<lineage>/<stamp> ./b`, then
`gpg --decrypt` both files and copy the two plain files to the new host over ssh (steps 1-2 done there). Provision with
`--snapshot snapshot.tar.gz --checkpoint allocations.json --expect-lineage <lineage>`; the tool refuses a snapshot whose lineage
differs, so one customer's backup cannot be restored as another's, and removes its scratch copy. (A `.gpg` file is also accepted
if the key is deliberately imported on the host for the restore; remove it afterwards.) Then `switch candidate`.
Lineage, Brain Git history, uploads and the Job-ID allocator carry over; a fresh password is issued, so the old credential no
longer works. Do not leave the old host running: two live copies of one lineage would diverge. Repoint DNS, then run the probe.
Rehearse once before the customer goes live.

## 7. Outage monitoring (independent of the host)
- External HTTPS monitor on a different provider, expect status 401 on `https://<host>/` (proves DNS, TLS, proxy and gateway).
  `python3 ttros_hosted.py probe <host>` does the same and also requires HSTS; run it from any other machine.
- The backup dead-man URL covers a silently stopped host or cron.

## 8. Credential rotation
    python3 ttros_hosted.py --root /srv/ttros rotate-password     # restarts, proves new accepted and old refused
Model login: `codex logout` then `codex login --device-auth`. Backup key: generate a new pair, import the new public key, switch
`--recipient`, keep the old private key until the oldest backup it encrypts has expired. Object-store credentials: rotate in the
provider console, then `rclone config update`.

## 9. Upgrade and rollback
    ttros_hosted.py backup ...                                    # fresh encrypted snapshot first
    ttros_hosted.py provision ... --release new.tar --ui new-ui.tar.gz --snapshot <plain> --checkpoint <plain> --expect-lineage <lineage>
    ttros_hosted.py switch candidate      # service points at the new installation; fails loudly if it does not become healthy
    ttros_hosted.py switch previous       # rollback: the old installation directory is untouched
Data written after the switch is not in the old installation; take a backup before rolling back if it matters. Core releases
are replacement-only (no schema migration).

## Open gates (not fixed by this tooling)
- Snapshots are encrypted to a public key but not signed: a host that holds the bucket credentials can write a forged snapshot
  alongside the real ones. Mitigation today: object lock/versioning, and choosing the restore stamp from the owner's own record.
- `graphifyy==0.9.11` is pinned by version only, like the application lock.
- `requirements-core.lock` has no hashes and `SHA256SUMS` is unsigned: build on a trusted machine and verify the sums out of band.
- One shared HTTP password per installation: no per-user audit and no rate limit. Treat it as a single-operator credential.
- Not exercised on a real host: TLS issuance, the rendered unit under the real systemd, polkit/sudo, rclone against a real bucket.

## Limits
Single operator per installation. Connections ship empty: each customer links their own accounts (Composio CLI must be
installed and authenticated by that customer). Targets: no RTO/RPO is claimed beyond what a rehearsal measures.
