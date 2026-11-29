# Application Factory AF01

Engineering Workshop owns the `equipment-review.v1` synthetic profile. An authenticated operator can ask David to assemble it and name the application. David submits the original user text, validated profile and delivery identity to Jobs. Jobs emits a digest-bound application bundle with source files, the site definition and a Compose manifest. The profile applies when the request uses the AF01 equipment-review phrase. Supported optional requirements are defined in [assembly.py](assembly.py).

> Build the synthetic AF01 equipment-review application named "Training Equipment Review" with a public website, customer intake, edited image upload, structured case storage, deterministic processing, a protected administration dashboard, revision approval, PDF generation, test notification receipts, duplicate protection, interruption recovery, customer isolation, Docker Compose, restoration and public SEO acceptance.

The bundle is an explicit profile implementation. Agent Forge is available for later profiles requiring specialist judgment. AF01 uses a deterministic completeness and checksum report. The notification sink is a receipt table committed in the same transaction as approval. Images are decoded and re-encoded as metadata-free JPEGs. The record keeps both the upload and canonical JPEG hashes. The PDF embeds the canonical JPEG bytes. Revoked approvals and old revisions remain in the case history. An edit invalidates access to the previous approved PDF.

## Reproduce acceptance

Use Python 3.12 and the existing TTROS backend test environment with Chromium installed. The acceptance starts an isolated Jobs root and launches two separate application processes. It places the approved PDF, redacted SEO input, security JSON and original Job receipt in a fresh evidence directory.

```sh
PYTHONPATH=tools:. AF01_EVIDENCE=/tmp/af01-evidence \
  /opt/ttros-core/dashboard/backend/.venv/bin/python -m pytest -q tests/test_application_factory.py
```

Set `AF01_APP_PYTHON` to a clean Python environment with `requirements.lock` installed to verify standalone dependency resolution.

## Launch a bundled installation

Materialize the bundle in a fresh directory using the SHA-256 from the Job receipt.

```sh
python tools/application_factory/assembly.py /tmp/af01-evidence/application-bundle.json ./af01-app --sha256 "$AF01_BUNDLE_SHA"
cd ./af01-app
mkdir -m 0700 ./local-reviewer
python3 -c 'import secrets; print(secrets.token_hex(32))' > ./local-reviewer/key
chmod 0444 ./local-reviewer/key
export AF01_REVIEWER_KEY_FILE="$PWD/local-reviewer/key"
docker compose -p af01-training up --build --wait
```

Open `http://127.0.0.1:8061/` for intake and `/admin` for the dashboard. The private parent directory protects the key on the host. The read-only bind mount makes the file readable by the non-root container UID. Use an independent Compose project name, key file, and `AF01_PORT` for each customer installation. The production role model, TLS and public publishing are outside this synthetic profile. Default browser routes serve noindex headers. The loopback-only `--target-snapshot` mode supports inspection of target indexing metadata.

For a native installation, install the locked wheel with `python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock`. Start it with `python app.py --data /path/to/private-install serve --key-file /path/to/reviewer-key`. Use distinct private data directories and ports.

## Back up and restore

SQLite's online backup operation makes a consistent snapshot of images, cases, revisions, approvals, PDFs and receipts. Keep the snapshot private. Restore into a fresh directory and provision a fresh reviewer key. Compare the snapshot SHA-256 to the value reported by backup before recovery. The restore command verifies database integrity, relationships and stored object hashes.

```sh
python app.py --data /path/to/private-install backup /path/to/new-snapshot.sqlite3
python app.py --data /path/to/fresh-restore restore /path/to/new-snapshot.sqlite3
python app.py --data /path/to/fresh-restore verify
```

For Compose, use the app container to snapshot into its named volume and copy the snapshot to a private host directory.

```sh
docker compose -p af01-training exec -T app python app.py --data /state/installation backup /state/af01-snapshot.sqlite3
docker compose -p af01-training cp app:/state/af01-snapshot.sqlite3 ./local-reviewer/af01-snapshot.sqlite3
```

Before starting the restore project, set its fresh key and port, then mount the verified snapshot read-only for restoration. The snapshot remains in the original volume until that installation's operator removes it. For this copy, ensure the restored container UID can read the snapshot, using a read-only file inside a private parent directory as with the key.

```sh
docker compose -p af01-restored run --rm --build \
  --volume "$PWD/local-reviewer/af01-snapshot.sqlite3:/run/af01/snapshot:ro" \
  app restore /run/af01/snapshot
docker compose -p af01-restored up --wait
```

Website acceptance uses Website Studio's existing served-metadata parser and the existing pinned App Forge accessibility engine. The SEO evidence contains only the public landing, robots and sitemap snapshots. Lane C owns the shared SEO01 acceptance gate. Core packaging follows Lane D's separate installation and credential reprovisioning contract.
