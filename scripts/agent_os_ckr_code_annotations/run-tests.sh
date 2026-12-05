#!/usr/bin/env bash
set -euo pipefail
: "${1:?supply the offline source projection}"
work="$(realpath "$1")"
here="$(cd "$(dirname "$0")" && pwd)"
checkout="$(realpath "$here/../..")"
p="$work/f7d0214c435f9ef8eb86bf00e4746b2dbc96cf4b"
stock="${CKR_STOCK_CHECKOUT:-$p}"
export CKR_REPLAY_ROOT="$work" PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$checkout:$stock:$stock/08_Tooling/agent-memory-context-manager/src${AST_GREP_DEPS:+:$AST_GREP_DEPS}"
cd "$checkout"
run_python() {
  env -u GITHUB_TOKEN -u GH_TOKEN -u NOTION_TOKEN "${PYTHON_BIN:-python3.12}" -P "$@"
}
run_python - <<'PYTHON'
from scripts.agent_os_ckr_code_annotations.observations import Refusal, require_pinned_analyzer, scanner

try:
    engine, _ = require_pinned_analyzer()
except Refusal:
    raise SystemExit(f"SETUP BLOCKED: need {scanner.ENGINE_PACKAGE}=={scanner.ENGINE_VERSION}; "
                     "use the approved CPython 3.12 dependency or set AST_GREP_DEPS.") from None
print(f"Native analyzer: {scanner.ENGINE_PACKAGE}=={engine}")
PYTHON
run_python -m unittest discover -s "$checkout/tests/agent_os_ckr_code_annotations" -t "$checkout" -v
