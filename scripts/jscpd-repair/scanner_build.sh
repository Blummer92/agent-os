# Shared by qualify.sh and duplicate_gate.sh; sourced, never executed.
# The caller sets patch_dir and defines die(). Nothing here changes a checkout.

prepare_scanner_environment() {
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
}

hash_file() {
    python3 -c 'from pathlib import Path; import hashlib,sys; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
}

upstream=e8381ad59d3b0b8d8699b3c3e63df8f5ba56161e
patch="$patch_dir/v4-coordinate-repair.patch"

# Usage: isolate_npm_config OUTPUT
isolate_npm_config() {
    local output=$1
    # npm rejects loading the exact same path for user and global config.
    export NPM_CONFIG_USERCONFIG="$output/.npmrc-user"
    export NPM_CONFIG_GLOBALCONFIG="$output/.npmrc-global"
    : > "$NPM_CONFIG_USERCONFIG"
    : > "$NPM_CONFIG_GLOBALCONFIG"
}

# Build and control-test the pinned, repaired scanner in the empty directory $tmp.
# Writes its evidence to $output and sets $scanner. Uses $root, $tmp, $output
# and $patch_hash from the caller; a heredoc body must keep column zero.
build_scanner() {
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
python3 "$patch_dir/qualification_controls.py" "$root" "$scanner" 2>&1 | tee "$output/scanner-controls.log"
}
