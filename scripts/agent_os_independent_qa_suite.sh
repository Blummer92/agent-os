#!/usr/bin/env bash
# Run the canonical full suite of one checkout and record its raw result.
# usage: agent_os_independent_qa_suite.sh CHECKOUT EXPECTED_SHA OUTPUT_DIR
# A red suite is a result, not an error: the verdict is made in a later job.
set -euo pipefail
scripts="$(cd "$(dirname "$0")" && pwd)"
cd "$1"
test "$(git rev-parse HEAD)" = "$2"
out="$3"
mkdir -p "$out"

# Same dependencies as the aggregate job of agent-os-validation.yml.
python -m pip install "setuptools==80.9.0"
python -m pip install -r requirements-dev.txt -r 08_Tooling/workflow-scheduler/requirements.txt
python -m pip install -e "./08_Tooling/instructional-materials-coach[test]"
python -m pip install -e "./08_Tooling/notion-navigation-client[test]"
npm install --prefix "$RUNNER_TEMP/jscpd" --ignore-scripts --no-audit --no-fund --no-save jscpd@4.0.5
export PATH="$RUNNER_TEMP/jscpd/node_modules/.bin:$PATH"
python -m pip install --only-binary=:all: --require-hashes --no-deps \
  -r scripts/requirements-ast-grep-advisory-linux-cp312-x86_64.txt
store="$RUNNER_TEMP/ckr-replay-objects.git"
git init --quiet --bare "$store"
mapfile -t locked < <(python -c 'import json; print("\n".join(sorted({b["commit"] for b in json.load(open("scripts/agent_os_ckr_code_annotations/fixtures/replay-lock.json"))["blobs"]})))')
git -C "$store" fetch --quiet --no-tags "https://github.com/${GITHUB_REPOSITORY}.git" "${locked[@]}"
python -m scripts.agent_os_ckr_code_annotations.prepare_projection "$store" "$RUNNER_TEMP/ckr-replay"
export CKR_REPLAY_ROOT="$RUNNER_TEMP/ckr-replay"

export CI_JUNIT_DIR="$out" CI_COVERAGE_DIR="$RUNNER_TEMP/independent-qa-coverage" CI_JUNIT_HEAD_SHA="$2"
export CI_JUNIT_RUN_ID="$GITHUB_RUN_ID" CI_JUNIT_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT"
code=0
bash ./scripts/ci-local.sh --hosted || code=$?
printf '%s\n' "$code" > "$out/exit-code"

# Evidence for a later lesson review, never part of the result above: a failure
# here is ignored. This moves the checkout to the base commit.
python "$scripts/agent_os_independent_qa_regression.py" . "$out" \
  || echo 'No regression evidence was collected.' >&2
