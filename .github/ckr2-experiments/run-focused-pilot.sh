#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export OLLAMA_HOST=127.0.0.1:11434
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_KEEP_ALIVE=1m
PILOT_DIR="$RUNNER_TEMP/CKR2_FOCUSED_RESEARCH_PILOT_20261227"
EVIDENCE="$RUNNER_TEMP/ckr2-evidence"
mkdir -p "$EVIDENCE"
finish() {
  local code=$?
  trap - EXIT
  mkdir -p "$EVIDENCE"
  for file in SOURCE_HASHES.txt README.md RESEARCH.md deliveries.json; do
    if [[ -f "$PILOT_DIR/$file" ]]; then cp "$PILOT_DIR/$file" "$EVIDENCE/"; fi
  done
  for dir in protocol_results coding_suite/pilot_results; do
    if [[ -d "$PILOT_DIR/$dir" ]]; then
      mkdir -p "$EVIDENCE/$(dirname "$dir")"
      cp -a "$PILOT_DIR/$dir" "$EVIDENCE/$dir"
    fi
  done
  if [[ -f "$RUNNER_TEMP/ollama-serve.log" ]]; then
    tail -250 "$RUNNER_TEMP/ollama-serve.log" >"$EVIDENCE/ollama-log-tail.txt"
  fi
  df -h >"$EVIDENCE/final-disk.txt" || true
  free -h >"$EVIDENCE/final-memory.txt" || true
  printf '%s\n' "exit_code=$code" >"$EVIDENCE/final-exit.txt"
  exit "$code"
}
trap finish EXIT
echo "=== CHECK PINNED MERGED SOURCE ==="
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
git cat-file -e '8f69ae4fad1bd3ba997de39d0000a9bb7af12960^{commit}'
echo "=== VERIFY AND UNPACK FROZEN SYNTHETIC PILOT ==="
echo 'bfbcd37d00c3823d8daed4558fc13f4b865dbdaca86a7ad0853450f0f5b5e4b1  .github/ckr2-experiments/CKR2_FOCUSED_RESEARCH_PILOT_20261227_v3.zip' | sha256sum -c -
unzip -q .github/ckr2-experiments/CKR2_FOCUSED_RESEARCH_PILOT_20261227_v3.zip -d "$RUNNER_TEMP"
cd "$PILOT_DIR"
sha256sum -c SOURCE_HASHES.txt
mkdir -p "$HOME/agent-os-runtime"
ln -s "$GITHUB_WORKSPACE" "$HOME/agent-os-runtime/checkout"
echo "=== INSTALL PINNED TOOLCHAIN ==="
python -m pip install --disable-pip-version-check 'mini-swe-agent==2.4.6' \
  -e "$GITHUB_WORKSPACE/08_Tooling/reusable-capability-registry" \
  -e "$GITHUB_WORKSPACE/08_Tooling/agent-memory-context-manager"
mini --help >"$RUNNER_TEMP/mini-help.txt"
echo "=== EARLY MINI CLI CONTRACT PROBE (BEFORE 3.3GB MODEL PULL) ==="
python - <<'PY'
from coding_suite.pilot_ab import command, mini_binary, mini_help_supports_flags
r = command([mini_binary(), "--help"], timeout=20)
assert r.returncode == 0, "mini --help failed"
if not mini_help_supports_flags(r):
    print((r.stdout+r.stderr)[-3500:])
    raise SystemExit("MINI HELP FLAG CONTRACT FAILED; NO MODEL PULL")
print("PASS: mini -c/-t/-o short options available; live tool call tested by agent-smoke")
PY
echo "=== OFFLINE TEST GATES ==="
python -m unittest test_offline.py -v
python protocol_pilot.py offline
python coding_suite/pilot_ab.py verify
python protocol_pilot.py preflight
echo "=== ISOLATED DOCKER ENVIRONMENT ==="
docker version --format '{{.Server.Version}}'
docker pull python:3.12-slim
echo "=== INSTALL LOCAL OLLAMA AND PULL QWEN ==="
curl -fsSL https://ollama.com/install.sh -o "$RUNNER_TEMP/ollama-install.sh"
sh "$RUNNER_TEMP/ollama-install.sh"
if ! curl --fail --silent http://127.0.0.1:11434/api/version >/dev/null; then
  nohup ollama serve >"$RUNNER_TEMP/ollama-serve.log" 2>&1 </dev/null &
fi
ready=0
for i in $(seq 1 40); do
  if curl --fail --silent http://127.0.0.1:11434/api/version >/dev/null; then ready=1; break; fi
  sleep 3
done
test "$ready" -eq 1
ollama pull qwen3.5:4b
ollama list
df -h .
free -h
echo "=== COMPLETE SOURCE / MODEL / DOCKER PREFLIGHT ==="
bash run_pilot.sh check
echo "=== GATE 1: QWEN EVIDENCE-POINTER NATIVE VERIFICATION ==="
bash run_pilot.sh protocol
echo "=== GATE 2: MINI-SWE TOOL COMMAND AND PUBLIC TEST SMOKE ==="
bash run_pilot.sh agent-smoke
echo "=== GATE 3: CODING REPAIRS WITH AND WITHOUT LESSONS ==="
bash run_pilot.sh paired
bash run_pilot.sh report
python - <<'PY'
from pathlib import Path
import json
root=Path('coding_suite/pilot_results')
valid={'submitted','step_limit','time_limit'}
count=0
for case in ('event_deduplication','filesystem_scope'):
    paths=[root/case/arm/'result.json' for arm in ('control','lesson')]
    if all(p.is_file() for p in paths):
        rows=[json.loads(p.read_text()) for p in paths]
        if all(r.get('status') in valid for r in rows):
            count+=1
if count!=2:
    raise SystemExit(f'BLOCKED: {count}/2 complete pairs. Do not report a coding gain.')
print('PASS: two non-infrastructure coding comparison pairs')
PY
