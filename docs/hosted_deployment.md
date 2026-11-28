# Hosted Core: one customer, one host

Smallest secure installation: one Linux VM per customer, Core behind Caddy (automatic TLS), one HTTP password, one
Business Brain, the customer's own model subscription. No shared tenancy. `scripts/core_deploy/hosted/ttros_hosted.py`
is standard-library Python over the already-accepted `scripts/core_deploy/runtime.py`; it needs no root itself.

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
        --release release.tar --ui ui.tar.gz
    install -m 644 /srv/ttros/etc/ttros-core-<slug>.service /etc/systemd/system/ttros-core.service
    install -m 644 /srv/ttros/etc/Caddyfile /etc/caddy/Caddyfile
    systemctl daemon-reload && systemctl enable --now ttros-core && systemctl reload caddy
The password is in `/srv/ttros/secrets/core_password` (user `operator`). Share it with the customer through their own
password manager, never by chat or email.

## 4. Customer model authentication (their subscription, not ours)
    sudo -u operator env CODEX_HOME=/home/operator/.codex /home/operator/.local/npm/bin/codex login --device-auth
The customer completes the device sign-in with their own ChatGPT account. Check: `codex login status` and a David turn.
Without a login David refuses (`quota_unavailable`, zero model calls); there is no paid API fallback.

## 5. Encrypted off-host backup (nightly)
Create the key pair on the owner's machine, never on the host: `gpg --quick-gen-key backup-<slug>@<owner-domain>`,
export only the public key to the host (`gpg --import`), keep the private key and its passphrase offline.
    rclone config                                  # S3-compatible bucket, credentials scoped to this customer's prefix
    echo '17 3 * * * operator TTROS_BACKUP_PING_URL=<dead-man URL> python3 /srv/ttros/ttros_hosted.py --root /srv/ttros backup --recipient <keyid> --remote <remote>:<bucket>/<slug>' > /etc/cron.d/ttros-backup
Each run stops the service for seconds (the runtime holds the installation lock), snapshots, restarts, encrypts the snapshot
and its allocation checkpoint to the public key, uploads and verifies, prunes remote objects older than 35 days, then pings
the dead-man URL. A missed or failed run alerts.

## 6. Fresh-host restore
On the new host (steps 1-2 done) fetch a backup folder with `rclone copy <remote>:<bucket>/<slug>/<lineage>/<stamp> ./b`, import the
private key, then provision with `--snapshot b/snapshot.tar.gz.gpg --checkpoint b/allocations.json.gpg`. Lineage, Brain Git history,
uploads and the Job-ID allocator carry over; a fresh password is issued, so the old credential no longer works.
Repoint DNS, then run the probe. Rehearse once before the customer goes live.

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
    ttros_hosted.py provision ... --release new.tar --ui new-ui.tar.gz --no-activate --snapshot <decrypted-or-gpg> --checkpoint <...>
    ttros_hosted.py switch candidate      # service points at the new installation
    ttros_hosted.py switch previous       # rollback: the old installation directory is untouched
Data written after the switch is not in the old installation; take a backup before rolling back if it matters. Core releases
are replacement-only (no schema migration).

## Limits
Single operator per installation. Connections ship empty: each customer links their own accounts (Composio CLI must be
installed and authenticated by that customer). Targets: no RTO/RPO is claimed beyond what a rehearsal measures.
