#!/usr/bin/env bash
# Explicit, read-only qualification; no production pin or workflow is changed.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
die() { printf 'jscpd qualification: %s\n' "$*" >&2; exit 1; }
[[ "${JSCPD_QUALIFY_DISPOSABLE:-}" == 1 ]] || die "set JSCPD_QUALIFY_DISPOSABLE=1 on an approved disposable runner"
patch_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=scripts/jscpd-repair/scanner_build.sh
. "$patch_dir/scanner_build.sh"
prepare_scanner_environment
if [[ $# != 3 ]]; then
    echo "usage: bash qualify.sh AGENT_OS_CHECKOUT EXACT_HEAD NEW_OUTPUT_DIR" >&2
    exit 2
fi
root=$(cd "$1" && pwd -P)
head=$2
[[ "$head" =~ ^[0-9a-f]{40}$ ]] || die "expected a full exact commit"
[[ "$(git -C "$root" rev-parse HEAD)" == "$head" ]] || die "checkout head differs from expected head"
[[ -z "$(git -C "$root" status --porcelain)" ]] || die "checkout is not clean"
output=$(python3 - "$root" "$3" <<'PATH_CHECK'
from pathlib import Path
import sys

root, requested = map(Path, sys.argv[1:])
if requested.is_symlink():
    sys.exit("output must not be a symlink")
output = requested.resolve()
if output.is_relative_to(root) or output.exists():
    sys.exit("output must be a new path outside the checkout")
print(output)
PATH_CHECK
)
mkdir -- "$output" || die "cannot create fresh output directory"
isolate_npm_config "$output"
patch_hash=$(hash_file "$patch")
{
    printf 'upstream=%s\nsource_head=%s\npatch_sha256=%s\n' "$upstream" "$head" "$patch_hash"
    git --version
    node --version
    python3 --version
    npx --version
    printf 'mode=strict\ncommand='
    printf '%q ' bash "$patch_dir/qualify.sh" "$root" "$head" "$output"
    printf '\n'
} > "$output/provenance.txt"
tmp=$(mktemp -d)
cleanup() {
    rc=$?
    trap - EXIT
    if [[ -n "$(git -C "$root" status --porcelain)" ]] || [[ "$(git -C "$root" rev-parse HEAD)" != "$head" ]]; then
        printf 'Post-run checkout is not the original clean head.\n' >> "$output/provenance.txt"
        rc=1
    else
        printf 'Post-run checkout remains clean at %s.\n' "$head" >> "$output/provenance.txt"
    fi
    rm -rf -- "$tmp"
    exit "$rc"
}
trap cleanup EXIT
build_scanner
python3 "$root/scripts/jscpd_advisory.py" --root "$root" --sha "$head" \
    --mode strict --executable "$scanner" --output "$output" 2>&1 | tee "$output/advisory.log"
python3 "$root/scripts/advisory_evidence_guard.py" --kind jscpd \
    --file "$output/jscpd-advisory.json" --sha "$head" 2>&1 | tee "$output/guard.log"
