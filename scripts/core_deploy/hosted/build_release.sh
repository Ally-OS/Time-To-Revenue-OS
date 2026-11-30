#!/usr/bin/env bash
# Build the two hosted artefacts from one committed revision: release.tar (git archive, carries the commit id)
# and ui.tar.gz (production frontend bundle, built from that archive only). Run on a build machine, never on a customer host.
# Usage: build_release.sh [REV] OUTDIR      (REV defaults to HEAD)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
if [ "$#" -eq 2 ]; then REV="$1"; OUT="$2"; else REV=HEAD; OUT="${1:?usage: build_release.sh [REV] OUTDIR}"; fi
mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
git -C "$REPO" diff --quiet "$REV" -- 2>/dev/null || [ "$REV" != HEAD ] || { echo "working tree differs from HEAD; commit first" >&2; exit 1; }
git -C "$REPO" archive --format=tar "$REV" -o "$OUT/release.tar"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
tar -xf "$OUT/release.tar" -C "$work" dashboard/frontend
(cd "$work/dashboard/frontend" && npm ci --no-audit --no-fund && npm run build)
tar -czf "$OUT/ui.tar.gz" -C "$work/dashboard/frontend/dist" .
(cd "$OUT" && sha256sum release.tar ui.tar.gz > SHA256SUMS)
git get-tar-commit-id < "$OUT/release.tar" > "$OUT/REVISION"
echo "built $(cat "$OUT/REVISION") in $OUT"
