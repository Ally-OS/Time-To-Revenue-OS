# Hosted Core: one customer, one host

Smallest secure installation: one Linux VM per customer, Core behind Caddy (automatic TLS), one HTTP password, one
Business Brain, the customer's own model subscription. No shared tenancy. `scripts/core_deploy/hosted/ttros_hosted.py`
is standard-library Python over the already-accepted `scripts/core_deploy/runtime.py`. It runs as the unprivileged `operator`
user; only `systemctl restart|stop|start` of the one unit is privileged (see the sudoers rule in section 3).

Frontend: never run the Vite dev server in public. `build_release.sh` builds `ui.tar.gz` (production bundle) from the
release archive; the gateway serves it as static files.

## 1. Build (trusted machine, once per release)
    scripts/core_deploy/hosted/build_release.sh <commit> out/        # release.tar, ui.tar.gz, SHA256SUMS, REVISION
Keep `SHA256SUMS` on the build machine. Copy `release.tar` and `ui.tar.gz` to the host; provisioning refuses an archive whose sha256 differs
from the two digests you type from that file (`--release-sha256`, `--ui-sha256`). The commit id inside a tar is not evidence of its content.
Dependencies are hashed: `requirements-core.lock` and `scripts/core_deploy/hosted/graphify-requirements.lock` carry every published sha256
(`lock_hashes.py` regenerates them) and are installed with `--require-hashes`, so an index that serves different bytes fails the build.

## 2. Host (Ubuntu 24.04 LTS, 2+ vCPU, 4+ GB RAM, 40+ GB disk; ports 80/443 only)
    apt-get update && apt-get install -y python3-venv git gnupg rclone caddy nodejs npm
    useradd --system --create-home --shell /usr/sbin/nologin operator
    install -d -o operator -g operator -m 700 /srv/ttros
    sudo -u operator npm install -g --prefix /home/operator/.local/npm @openai/codex@0.167.0
Node must be on the system PATH (`/usr/bin/node`); ModelPort refuses any `*_API_KEY` or base-URL variable.
DNS: an A/AAAA record for the customer hostname pointing at the host.

## 3. Provision
    sudo -u operator python3 ttros_hosted.py --root /srv/ttros provision --slug <slug> --host <host> \
        --release release.tar --ui ui.tar.gz \
        --release-sha256 <from SHA256SUMS> --ui-sha256 <from SHA256SUMS>     # records the candidate; activates nothing
    install -m 644 /srv/ttros/etc/ttros-core-<slug>.service /etc/systemd/system/ttros-core.service
    install -m 644 /srv/ttros/etc/Caddyfile /etc/caddy/Caddyfile
    echo 'operator ALL=(root) NOPASSWD: /usr/bin/systemctl restart ttros-core, /usr/bin/systemctl stop ttros-core, /usr/bin/systemctl start ttros-core' \
        > /etc/sudoers.d/ttros-core && chmod 440 /etc/sudoers.d/ttros-core && visudo -cf /etc/sudoers.d/ttros-core
    systemctl daemon-reload && systemctl enable ttros-core && systemctl reload caddy
    sudo -u operator python3 ttros_hosted.py --root /srv/ttros switch candidate   # starts it and waits for /api/health
Restricted initial access: add `--allow-ip <address-or-cidr>` (repeatable) to `provision`. The rendered Caddyfile then answers 403 to every
other client address and proxies only the listed ones, while Caddy's own certificate issuance and renewal (which run before any site
handler) keep working. Do not close ports 80/443 at the firewall for this: that stops issuance and renewal. While restricted, an external
monitor sees 403, not 401; add its addresses or accept the 403 until general availability, then re-run `provision` without the flag.
The unit starts `/srv/ttros/etc/run-core`, a launcher rendered at provision time that reads the active installation from
`current.env` (systemd does not allow a variable as the first word of `ExecStart`). The sudoers rule is the only privilege the
operator user holds; it cannot start or stop any other unit.
Provisioning builds two environments under `releases/<rev>/`: `venv/` from `requirements-core.lock` and `graphify/` from
`graphify-requirements.lock` (`graphifyy==0.9.11` and its 28 dependencies, hashed; MIT, optional external tool). Source intake rebuilds the Brain graph inside its write transaction, so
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

    SRC=$(dirname "$(sed -n 's/^RELEASE=//p' /srv/ttros/current.env)")/src
    DIGEST=$(PYTHONPATH=$SRC/tools python3 -c "from pathlib import Path; from aos_agents.package import load_package; \
      print(load_package('shared.brain_retrieve@0.1.0', Path('$SRC')).content_sha256)")
    curl -sS -u "operator:$(cat /srv/ttros/secrets/core_password)" -H 'Content-Type: application/json' \
      -H 'X-TTROS-Connections: 1' -H 'Origin: https://<host>' \
      -d "{\"agent\":\"shared.brain_retrieve@0.1.0\",\"state\":\"canary\",\"package_sha256\":\"$DIGEST\"}" \
      https://<host>/api/agents/release        # expects "promoted": true and basis authenticated_explicit_release_command

This route releases deterministic tools only (`kind = "tool"`, no model call). A package that can call a model (`marketing.linkedin_post`,
`shared.planner`, ...) is refused here with a stated reason: releasing one is a separate explicit decision after the customer's model sign-in,
and its route is an open item. The release state lives in `agents/registry.lock.json`, which is deliberately not in the snapshot: after a
restore or an upgrade, run the release command again.

## 4. Customer model authentication (their subscription, not ours)
    sudo -u operator env CODEX_HOME=/home/operator/.codex /home/operator/.local/npm/bin/codex login --device-auth
The customer completes the device sign-in with their own ChatGPT account. Check: `codex login status` and a David turn.
Without a login David refuses (`quota_unavailable`, zero model calls); there is no paid API fallback.

## 5. Encrypted off-host backup (nightly)
Create the key pair on the owner's machine, never on the host: `gpg --quick-gen-key backup-<slug>@<owner-domain>`,
export only the public key to the host (`gpg --import`), keep the private key and its passphrase offline. The private key
is never imported on the host (see section 6).
Retention belongs to the bucket, not to the host. Required before any real customer data: object lock (compliance mode) or versioning
plus a lifecycle rule, set by the owner in the provider console, and credentials for this customer's prefix that can list, read and write but
**cannot delete or change retention** (for S3: allow `s3:PutObject`, `s3:GetObject`, `s3:ListBucket`; deny `s3:DeleteObject*` and
`s3:PutObjectRetention`). A host that can delete its own history can be used to destroy it. The tool never deletes remote objects unless run
with `--prune-remote` (for a bucket that cannot enforce retention, which is then not acceptable for a real customer). Uploads use
`rclone --immutable`, so an existing object is never overwritten.
    rclone config                                  # S3-compatible bucket, credentials scoped to this customer's prefix
    echo '17 3 * * * operator TTROS_BACKUP_PING_URL=<dead-man URL> python3 /srv/ttros/ttros_hosted.py --root /srv/ttros backup --recipient <keyid> --remote <remote>:<bucket>/<slug>' > /etc/cron.d/ttros-backup
Each run stops the service for seconds (the runtime holds the installation lock), snapshots, restarts, encrypts the snapshot
and its allocation checkpoint to the public key, uploads and verifies, then pings the dead-man URL with the sha256 of each uploaded file
in the ping body. Use a monitor that keeps ping bodies (the host cannot rewrite its log afterwards): choose the restore stamp from that
record and compare the ciphertext digest to it before decrypting. A missed or failed run alerts.

## 6. Fresh-host restore
Decrypt on the owner's machine, where the private key lives: `rclone copy <remote>:<bucket>/<slug>/<lineage>/<stamp> ./b`, then
`gpg --decrypt` both files and copy the two plain files to the new host over ssh (steps 1-2 done there). Provision with
`--snapshot snapshot.tar.gz --checkpoint allocations.json --expect-lineage <lineage>`; the tool refuses a snapshot whose lineage
differs, so one customer's backup cannot be restored as another's, and removes its scratch copy. (A `.gpg` file is also accepted
if the key is deliberately imported on the host for the restore; remove it afterwards.) Then `switch candidate`.
Lineage, Brain Git history, uploads and the Job-ID allocator carry over; agent release state does not (run the release command again); a fresh password is issued, so the old credential no
longer works. Do not leave the old host running: two live copies of one lineage would diverge. Repoint DNS, then run the probe.
Rehearse once before the customer goes live.

## 7. Outage monitoring (independent of the host)
- External HTTPS monitor on a different provider, expect status 401 on `https://<host>/` (proves DNS, TLS, proxy and gateway).
  `python3 ttros_hosted.py probe <host>` does the same and also requires HSTS; run it from any other machine.
- The backup dead-man URL covers a silently stopped host or cron.

## 8. Credential rotation
HTTP Basic is stateless: there are no sessions to expire or log out, so rotation is the revocation. Rotate on a schedule you record (for
example every 90 days), at once when a device or password manager is lost, and after any staff change.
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
- Snapshots are encrypted to a public key but not signed: whoever holds that public key (the host) can write a forged snapshot beside the
  real ones. Object lock keeps real history intact; the ping record and the owner's choice of stamp decide which one is restored.
- A compromised host can still write new, wrong backups and read the stored credentials (rclone config, password file, model login). The
  bucket policy above limits it to adding objects; it does not make a compromised host harmless.
- One shared HTTP password per installation: no per-user audit, no expiry and no rate limit (64 random characters make guessing
  impractical). Treat it as a single-operator credential.
- No route yet releases a model-bearing package on a hosted installation.
- Not exercised on a real host: TLS issuance, the rendered unit under the real systemd, polkit/sudo, rclone against a real bucket,
  `pip install --require-hashes` over the host's own network, the customer's model sign-in.

## Limits
Single operator per installation. Connections ship empty: each customer links their own accounts (Composio CLI must be
installed and authenticated by that customer). Targets: no RTO/RPO is claimed beyond what a rehearsal measures.
