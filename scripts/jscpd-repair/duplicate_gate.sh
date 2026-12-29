#!/usr/bin/env bash
# Build the repaired scanner once, then compare exact head and base with it (#4484).
# Exit 0 only for a qualified comparison with no verified new production pair.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
die() { printf 'duplicate-code gate: %s\n' "$*" >&2; exit 2; }
[[ "${JSCPD_QUALIFY_DISPOSABLE:-}" == 1 ]] || die "set JSCPD_QUALIFY_DISPOSABLE=1 on an approved disposable runner"
if [[ $# != 4 ]]; then
    echo "usage: bash duplicate_gate.sh CHECKOUT EXACT_HEAD BASE_COMMIT NEW_OUTPUT_DIR" >&2
    exit 2
fi
patch_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=scripts/jscpd-repair/scanner_build.sh
. "$patch_dir/scanner_build.sh"
prepare_scanner_environment
root=$(cd "$1" && pwd -P)
head=$2 base=$3
evidence=$4
[[ "$evidence" == /* && "$evidence/" != "$root/"* ]] || die "output must be an absolute path outside the checkout"
mkdir -- "$evidence" || die "cannot create fresh output directory"
output="$evidence/scanner"
mkdir -- "$output"
isolate_npm_config "$output"
patch_hash=$(hash_file "$patch")
printf 'upstream=%s\npatch_sha256=%s\n' "$upstream" "$patch_hash" > "$output/provenance.txt"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
SECONDS=0
build_scanner
printf 'build_seconds=%s\n' "$SECONDS" >> "$output/provenance.txt"

compare() {
    python3 "$root/scripts/jscpd_duplicate_gate.py" --root "$root" --head "$head" --base "$base" \
        --executable "$scanner" --sensitivity "$1" --output "$evidence/$1"
}
verdict=0
compare balanced || verdict=$?
# The 3-line/25-token view is a review aid: recorded, never part of the verdict.
if [[ "${DUPLICATE_GATE_SENSITIVE:-}" == 1 ]]; then
    compare sensitive > "$output/sensitive.log" 2>&1 || true
fi
exit "$verdict"
