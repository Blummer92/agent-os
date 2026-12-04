#!/usr/bin/env bash
set -euo pipefail
: "${1:?supply the offline source projection directory}"
work="$(realpath "$1")"
here="$(cd "$(dirname "$0")" && pwd)"
checkout="$(realpath "$here/../..")"
cd "$checkout"
python="${PYTHON_BIN:-python3.12}"
export PYTHONDONTWRITEBYTECODE=1
base=9acfdf51c194b32512173d4f9041217217d3ec84
head=af9bc0ad39df5a9e13d4cbb0393d4a20604182b0
hist=da1d9ad090381b26406826fb6dbd45caeed9779e
run() {
  env -u GITHUB_TOKEN -u GH_TOKEN -u NOTION_TOKEN PYTHONPATH="$work/$1:$checkout" \
    "$python" -P -m scripts.agent_os_ckr_code_annotations.source_replay "$2"
}
set +e
red="$(run "$base" base 2>&1)"
status=$?
set -e
printf '%s\n' "$red"
[[ "$status" = 1 && "$red" == *"AssertionError: RED: base accepted conflicting representations"* ]]
run "$head" head
run "$hist" history
