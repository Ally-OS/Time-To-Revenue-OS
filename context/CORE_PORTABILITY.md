# Install and recover TTROS Core on Linux

This profile installs a single customer on a Linux-native filesystem. It starts
the existing dashboard and API on one origin, seeds an empty Git-backed Brain,
and requires a different local operator password for each installation. It
uses the application's SQLite index and on-disk application storage. No account,
provider, external database, model or application package is required.

Use a Core checkout containing the reviewed release. Choose a commit and keep
its tar archive and checksum. Run these commands from that checkout with
Python 3.12, Node 22 and Git. Set an absolute path for each installation.
The service expects a private parent directory and a local filesystem that
supports file locking and atomic rename.

```sh
umask 077
export CORE_HOME="$HOME/ttros-install"
mkdir -p "$CORE_HOME/build" "$CORE_HOME/data"
git archive --format=tar --output="$CORE_HOME/build/release.tar" HEAD
sha256sum "$CORE_HOME/build/release.tar"
python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$CORE_HOME/operator.password"
```

Generate the password once per installation. Store it separately from data
backups and manage copies in the operator's secret store. The local username is
`operator`. Avoid entering it in a command line or URL. The gateway accepts
loopback hostnames only and uses HTTP Basic on loopback. For remote access, use
a private SSH tunnel to the loopback port on the host.

## Docker Compose

Docker Engine and Compose v2 are required. Stage the build files alongside
the committed archive so the build context never contains the working tree,
credentials, customer data, or a backup.

```sh
tar -xf "$CORE_HOME/build/release.tar" -C "$CORE_HOME/build" --strip-components=2 \
  scripts/core_deploy/Dockerfile scripts/core_deploy/.dockerignore scripts/core_deploy/compose.yaml
cd "$CORE_HOME/build"
export CORE_UID="$(id -u)" CORE_GID="$(id -g)"
export CORE_DATA_DIR="$CORE_HOME/data"
export CORE_PASSWORD_FILE="$CORE_HOME/operator.password"
export CORE_PORT=8010
docker compose -p core-customer config --quiet
docker compose -p core-customer up -d --build
```

Open `http://127.0.0.1:8010` and authenticate. `/api/health` should report
`ok` and `/api/setup/status` should report an initialized Brain, an unconfigured
company and zero connected accounts. Use a distinct project, data path, port
and password for each installation. Keep the UID/GID stable. Base images use
digest pins, Python packages use exact version pins and the frontend uses
`npm ci`. System Git comes from the base distribution's package repository.

## Native installation

Use the same archive. Build the frontend from its extracted tree, using a
new build directory. Keep the archive, dependencies and UI outside the
installation data directory.

```sh
mkdir "$CORE_HOME/source"
tar -xf "$CORE_HOME/build/release.tar" -C "$CORE_HOME/source"
cd "$CORE_HOME/source"
python3 -m venv "$CORE_HOME/venv"
"$CORE_HOME/venv/bin/pip" install -r dashboard/backend/requirements-core.lock
"$CORE_HOME/venv/bin/pip" check
npm --prefix dashboard/frontend ci
npm --prefix dashboard/frontend run build
"$CORE_HOME/venv/bin/python" scripts/core_deploy/runtime.py \
  --root "$CORE_HOME/data/instance" install --release "$CORE_HOME/build/release.tar"
"$CORE_HOME/venv/bin/python" scripts/core_deploy/runtime.py \
  --root "$CORE_HOME/data/instance" serve --release "$CORE_HOME/build/release.tar" \
  --ui "$CORE_HOME/source/dashboard/frontend/dist" --password-file "$CORE_HOME/operator.password"
```

## Backup, restore and change release

Stop the server and any out-of-band writers first. The CLI refuses backup if
a server launched through this profile holds the installation lock.
Run the CLI from the extracted **Core** release on the Linux host, including
for installations that run through Compose. It uses the Python standard library
and Git for these operations.

```sh
# For Compose, stop the stack first from the staged build directory.
docker compose -p core-customer stop
# Run the following commands from an extracted Core release.
python3 scripts/core_deploy/runtime.py --root "$CORE_HOME/data/instance" \
  backup "$CORE_HOME/pre-upgrade.tar.gz"
python3 scripts/core_deploy/runtime.py --root "$CORE_HOME/data/instance" \
  checkpoint --snapshot "$CORE_HOME/pre-upgrade.tar.gz" "$CORE_HOME/allocations.json"
sha256sum "$CORE_HOME/pre-upgrade.tar.gz" > "$CORE_HOME/pre-upgrade.sha256"
sha256sum -c "$CORE_HOME/pre-upgrade.sha256"
mkdir -m 700 "$CORE_HOME/restore"
python3 scripts/core_deploy/runtime.py --root "$CORE_HOME/restore/instance" \
  install --release "$CORE_HOME/build/release.tar" --snapshot "$CORE_HOME/pre-upgrade.tar.gz" \
  --allocation-checkpoint "$CORE_HOME/allocations.json"
```

Backup covers Brain files and Git history, supported queue/CRM/Jobs state and
uploads, and the SQLite search index with any WAL sidecars. It omits loose `.env` files, Git configuration, Git hooks, operator credentials,
connector/account state, and
local overrides to shipped registries. Keep the archive private and use only
snapshots from a trusted installation. Keep credentials out of application data
and Brain history. Re-provision credentials separately.
This profile does not manage AF01's database or attachments. Restore AF01
through its own package and restore command.

To upgrade, stage and build the next reviewed Core commit separately. Restore the
pre-upgrade snapshot into a new empty data parent using the **next** release
archive. Start the new release against that parent and check health, onboarding
and representative customer records. Keep the prior data parent and release.
Rollback restores the pre-upgrade snapshot under the prior release into
another empty parent. Capture a fresh allocation checkpoint
against the same snapshot from the most recent stopped installation in that lineage
before rollback, including when later allocation occurred on the upgraded release.
Keep the snapshot and latest bound checkpoint together. In a disaster, account
for any reservations made after the most recent surviving checkpoint before
resuming Job submission. A checkpoint reserves identifiers and does not restore
post-snapshot Job bodies or prevent replay of effects after that snapshot.
Stop writes during cutover and decide
how to retain any changes made after cutover before reverting. Use the search
reindex operation if the Brain moves and the index contains old paths. The
profile exercises release replacement, with schema-specific migrations subject
to the release's own checks.

## OVHcloud and Coolify

The container uses a single unprivileged Linux process, a private bind-mounted
data parent, a separate secret file, and a temporary writable filesystem.
The same contract can run on a customer-owned Linux VM or as a Compose
application. For Coolify, use the staged build context and a dedicated
data/secret mount, keep ingress disabled, and test operator access over a
private tunnel. Public ingress, TLS termination and multi-user authorization
require independent integration and security acceptance. Keep the previous
release and take a recovery snapshot before any provider trial.
