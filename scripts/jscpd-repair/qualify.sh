#!/usr/bin/env bash
# Explicit, read-only qualification; no production pin or workflow is changed.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
if [[ $# != 3 ]]; then
    echo "usage: bash qualify.sh AGENT_OS_CHECKOUT EXACT_HEAD NEW_OUTPUT_DIR" >&2
    exit 2
fi
root=$(cd "$1" && pwd -P)
head=$2
[[ "$head" =~ ^[0-9a-f]{40}$ && "$(git -C "$root" rev-parse HEAD)" == "$head" ]]
[[ -z "$(git -C "$root" status --porcelain)" ]]
patch_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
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
upstream=e8381ad59d3b0b8d8699b3c3e63df8f5ba56161e
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
git -C "$tmp" init -q
git -C "$tmp" fetch --no-tags --depth=1 https://github.com/kucherenko/jscpd.git "$upstream"
[[ "$(git -C "$tmp" rev-parse FETCH_HEAD)" == "$upstream" ]]
git -C "$tmp" -c core.hooksPath=/dev/null switch --detach FETCH_HEAD
git -C "$tmp" apply --check "$patch_dir/v4-coordinate-repair.patch"
git -C "$tmp" apply "$patch_dir/v4-coordinate-repair.patch"
(
    cd "$tmp"
    # Build only from the verified source commit and its frozen dependency graph.
    npx --yes pnpm@9.15.9 install --frozen-lockfile --ignore-scripts
    npx --yes pnpm@9.15.9 exec turbo run build --filter=jscpd...
)
scanner="$tmp/apps/jscpd/bin/jscpd"
[[ "$("$scanner" --version)" == "4.0.5" ]]
python3 "$patch_dir/qualification_controls.py" "$root" "$scanner"
python3 "$root/scripts/jscpd_advisory.py" --root "$root" --sha "$head" \
    --mode strict --executable "$scanner" --output "$output"
python3 "$root/scripts/advisory_evidence_guard.py" --kind jscpd \
    --file "$output/jscpd-advisory.json" --sha "$head"
