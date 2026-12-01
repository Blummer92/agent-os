#!/usr/bin/env bash
# Read-only qualification; --range-only stops after the pinned build and regression tests.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
die() { printf 'jscpd qualification: %s\n' "$*" >&2; exit 1; }
[[ "${JSCPD_QUALIFY_DISPOSABLE:-}" == 1 ]] || die "set JSCPD_QUALIFY_DISPOSABLE=1 on an approved disposable runner"
for cmd in git node python3 npx; do
    command -v "$cmd" >/dev/null || die "missing prerequisite: $cmd"
done
# No inherited runtime hooks, Python import overrides, Git redirects, or
# registry/auth overrides from the caller's package-manager environment.
unset GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_TEMPLATE_DIR GIT_CONFIG_COUNT
unset NODE_OPTIONS NODE_PATH PYTHONPATH TURBO_TOKEN TURBO_TEAM TURBO_API
while IFS= read -r key; do
    case "$key" in NPM_CONFIG_*|npm_config_*|GIT_CONFIG_*) unset "$key";; esac
done < <(compgen -e)
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
node -e 'if(+process.versions.node.split(".")[0]<22) process.exit(1)' || die "Node 22 or newer is required"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 3.11 or newer is required"
scope=full
if [[ "${1:-}" == --range-only ]]; then
    scope=range-only
    shift
fi
if [[ $# != 3 ]]; then
    echo "usage: bash qualify.sh [--range-only] AGENT_OS_CHECKOUT EXACT_HEAD NEW_OUTPUT_DIR" >&2
    exit 2
fi
root=$(cd "$1" && pwd -P)
head=$2
[[ "$head" =~ ^[0-9a-f]{40}$ ]] || die "expected a full exact commit"
[[ "$(git -C "$root" rev-parse HEAD)" == "$head" ]] || die "checkout head differs from expected head"
[[ -z "$(git -C "$root" status --porcelain)" ]] || die "checkout is not clean"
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
mkdir -- "$output" || die "cannot create fresh output directory"
# npm rejects loading the exact same path for user and global config.
export NPM_CONFIG_USERCONFIG="$output/.npmrc-user"
export NPM_CONFIG_GLOBALCONFIG="$output/.npmrc-global"
: > "$NPM_CONFIG_USERCONFIG"
: > "$NPM_CONFIG_GLOBALCONFIG"
patch="$patch_dir/v4-coordinate-repair.patch"
hash_file() {
    python3 -c 'from pathlib import Path; import hashlib,sys; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
}
patch_hash=$(hash_file "$patch")
{
    printf 'upstream=%s\nsource_head=%s\npatch_sha256=%s\n' "$upstream" "$head" "$patch_hash"
    git --version
    node --version
    python3 --version
    npx --version
    printf 'scope=%s\n' "$scope"
    if [[ "$scope" == full ]]; then printf 'mode=strict\n'; fi
    printf 'command='
    printf '%q ' bash "$patch_dir/qualify.sh"
    if [[ "$scope" == range-only ]]; then printf '%s ' --range-only; fi
    printf '%q ' "$root" "$head" "$output"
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
(
    git -C "$tmp" init -q --template=
    git -C "$tmp" fetch --no-tags --depth=1 https://github.com/kucherenko/jscpd.git "$upstream"
    [[ "$(git -C "$tmp" rev-parse FETCH_HEAD)" == "$upstream" ]] || die "upstream commit drift"
    git -C "$tmp" -c core.hooksPath=/dev/null switch --detach FETCH_HEAD
    [[ "$(hash_file "$patch")" == "$patch_hash" ]] || die "patch hash changed before apply"
    git -C "$tmp" apply --check "$patch"
    git -C "$tmp" apply "$patch"
    cd "$tmp"
    # The pinned tree and frozen lock bind the dependency graph and integrity.
    # Force a new local build instead of restoring cached dist files.
    [[ "$(npx --yes pnpm@9.15.9 --version)" == 9.15.9 ]] || die "pnpm version mismatch"
    npx --yes pnpm@9.15.9 install --frozen-lockfile --ignore-scripts
    npx --yes pnpm@9.15.9 exec turbo run build --filter=jscpd... --force --no-cache
) 2>&1 | tee "$output/build.log"
scanner="$tmp/apps/jscpd/bin/jscpd"
[[ "$("$scanner" --version)" == "4.0.5" ]] || die "scanner version mismatch"
printf 'scanner_path=%s\nscanner_sha256=%s\n' "$scanner" "$(hash_file "$scanner")" >> "$output/provenance.txt"
grep -R -lF 'jscpd store read failed' "$tmp/packages/core/dist" > "$output/core-build-witness.txt" ||
    die "built core lacks the patched store-read witness"
grep -R -lF 'frameIndex' "$tmp/packages/tokenizer/dist" > "$output/tokenizer-build-witness.txt" ||
    die "built tokenizer lacks the frame-index witness"
# The wrapper hash alone does not bind the engine. Retain hashes for the built components.
python3 - "$tmp" <<'BUILD_HASHES' > "$output/build-sha256.txt"
from pathlib import Path
import hashlib, sys
root = Path(sys.argv[1])
for scope in ('packages/core/dist', 'packages/tokenizer/dist', 'apps/jscpd/dist'):
    for f in sorted((root / scope).rglob('*')):
        if f.is_file():
            print(hashlib.sha256(f.read_bytes()).hexdigest(), f.relative_to(root))
BUILD_HASHES
cp "$patch_dir/range_controls.test.mjs" "$tmp/packages/core/range_controls.test.mjs"
(
    cd "$tmp/packages/core"
    npx --yes pnpm@9.15.9 exec vitest run range_controls.test.mjs
) 2>&1 | tee "$output/range-controls.log"
if [[ "$scope" == range-only ]]; then exit 0; fi
python3 "$patch_dir/qualification_controls.py" "$root" "$scanner" 2>&1 | tee "$output/scanner-controls.log"
python3 "$root/scripts/jscpd_advisory.py" --root "$root" --sha "$head" \
    --mode strict --executable "$scanner" --output "$output" 2>&1 | tee "$output/advisory.log"
python3 "$root/scripts/advisory_evidence_guard.py" --kind jscpd \
    --file "$output/jscpd-advisory.json" --sha "$head" 2>&1 | tee "$output/guard.log"
