#!/usr/bin/env bash
# Canonical local validation runner for Agent OS.
# Run from the repository root: ./scripts/validate-all.sh [--focused PATH ...] [--focused-maxfail N]

set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 2

junit_dir="${CI_JUNIT_DIR:-}"
unset CI_JUNIT_DIR

# Keep public evidence paths stable across package subprocess cwd changes.
if [ -n "${junit_dir:-}" ]; then
  case "$junit_dir" in
    /*) ;;
    *) junit_dir="$ROOT_DIR/$junit_dir" ;;
  esac
  mkdir -p "$junit_dir" || { echo "Runner error: cannot prepare junit_dir" >&2; exit 2; }
  rm -f "$junit_dir/manifest.tsv" || { echo "Runner error: cannot replace stale validation manifest" >&2; exit 2; }
fi

# Keep nested test-runner fixtures out of the outer hosted artifact directory.
coverage_dir="${CI_COVERAGE_DIR:-}"
unset CI_COVERAGE_DIR COVERAGE_FILE COVERAGE_RCFILE COVERAGE_PROCESS_START

# Source provenance (scripts/agent_os_ci_source_guard.py). ci-local.sh certifies one
# commit and requests it; a plain developer run of this script is unchanged.
source_guard="${AGENT_OS_SOURCE_GUARD:-}"
unset AGENT_OS_SOURCE_GUARD AGENT_OS_SOURCE_GUARD_DIR
case "$coverage_dir" in
  ''|/*) ;;
  *) coverage_dir="$ROOT_DIR/$coverage_dir" ;;
esac

runner_error() {
  echo "Runner error: $1" >&2
  exit 2
}

VALIDATE_ALL_MAX_PARALLEL="${VALIDATE_ALL_MAX_PARALLEL:-3}"
case "$VALIDATE_ALL_MAX_PARALLEL" in
  *[!0-9]*|'') runner_error "VALIDATE_ALL_MAX_PARALLEL must be a positive integer." ;;
esac
# Avoid shell integer overflow and Bash-dependent large-decimal comparisons.
[ "${#VALIDATE_ALL_MAX_PARALLEL}" -le 1 ] || runner_error "VALIDATE_ALL_MAX_PARALLEL must be between 1 and 8."
if [ "$VALIDATE_ALL_MAX_PARALLEL" -lt 1 ] || [ "$VALIDATE_ALL_MAX_PARALLEL" -gt 8 ]; then
  runner_error "VALIDATE_ALL_MAX_PARALLEL must be between 1 and 8."
fi

# Suite lanes (scripts/agent_os_ci_root_lanes.py). The root and execution-service
# suites are each one single-threaded pytest process and dominate the critical
# path; "auto" runs each as up to four concurrent plain-pytest processes over
# disjoint whole test modules when the machine has the CPUs, memory and modules
# for it. 1 forces the single process. Lanes are merged back into the one suite
# JUnit file and one suite output, so every downstream check (completeness,
# outcome, subtest receipt, manifest) is unchanged. A suite with a coverage
# target (scripts/ci-coverage-suites.tsv) is never laned: per-lane coverage
# would need merging, so it keeps the single process.
VALIDATE_ALL_ROOT_LANES="${VALIDATE_ALL_ROOT_LANES:-auto}"
case "$VALIDATE_ALL_ROOT_LANES" in
  auto|[1-4]) ;;
  *) runner_error "VALIDATE_ALL_ROOT_LANES must be auto or an integer from 1 to 4." ;;
esac
VALIDATE_ALL_EXECUTION_SERVICE_LANES="${VALIDATE_ALL_EXECUTION_SERVICE_LANES:-auto}"
case "$VALIDATE_ALL_EXECUTION_SERVICE_LANES" in
  auto|[1-4]) ;;
  *) runner_error "VALIDATE_ALL_EXECUTION_SERVICE_LANES must be auto or an integer from 1 to 4." ;;
esac

# Bound a single suite including its lanes and packaging descendants.
VALIDATE_ALL_SUITE_TIMEOUT="${VALIDATE_ALL_SUITE_TIMEOUT:-1200}"
case "$VALIDATE_ALL_SUITE_TIMEOUT" in
  ''|*[!0-9]*|0*) runner_error "VALIDATE_ALL_SUITE_TIMEOUT must be between 1 and 3600 seconds." ;;
esac
if [ "${#VALIDATE_ALL_SUITE_TIMEOUT}" -gt 4 ] || [ "$VALIDATE_ALL_SUITE_TIMEOUT" -gt 3600 ]; then
  runner_error "VALIDATE_ALL_SUITE_TIMEOUT must be between 1 and 3600 seconds."
fi

focused_targets=()
focused_maxfail=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --focused)
      [ "$#" -ge 2 ] || runner_error "--focused requires a path."
      [ -n "$2" ] || runner_error "--focused path cannot be empty."
      focused_targets+=("$2")
      shift 2
      ;;
    --focused-maxfail)
      [ "$#" -ge 2 ] || runner_error "--focused-maxfail requires a positive integer."
      [ "${focused_maxfail_present:-0}" -eq 0 ] || runner_error "--focused-maxfail may be supplied only once."
      focused_maxfail_present=1
      focused_maxfail="$2"
      shift 2
      ;;
    --*)
      runner_error "unsupported option: $1"
      ;;
    *)
      runner_error "unexpected positional argument: $1"
      ;;
  esac
done

if [ "${focused_maxfail_present:-0}" -eq 1 ]; then
  case "$focused_maxfail" in
    *[!0-9]*|'') runner_error "--focused-maxfail must be a positive integer." ;;
  esac
  if [ "${#focused_maxfail}" -gt 3 ]; then
    runner_error "--focused-maxfail must be between 1 and 100."
  fi
  if [ "$focused_maxfail" -lt 1 ] || [ "$focused_maxfail" -gt 100 ]; then
    runner_error "--focused-maxfail must be between 1 and 100."
  fi
  [ "${#focused_targets[@]}" -gt 0 ] || runner_error "--focused-maxfail requires at least one --focused target."
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  if command -v python >/dev/null 2>&1; then
    PYTHON_BIN="python"
  else
    runner_error "python3 or python is required."
  fi
fi

# Test discovery and execution share these stable settings.
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 TZ=UTC LC_ALL=C.UTF-8 CI=true
unset PYTEST_PLUGINS PYTEST_DEBUG PYTEST_CURRENT_TEST

# PYTEST_ADDOPTS would silently narrow every pytest invocation below --
# the completeness collections, the real suite runs, and the focused
# runs -- because it applies identically to all of them. The
# completeness check cannot detect it (both collections would narrow
# together), so an authoritative run must not have it set at all.
# Unset it loudly rather than failing: a local operator may have it
# set for an unrelated reason, and the run stays valid without it.
if [ -n "${PYTEST_ADDOPTS:-}" ]; then
  echo "PYTEST_ADDOPTS is set in this environment; unsetting it so the authoritative run is not silently narrowed." >&2
  unset PYTEST_ADDOPTS
fi

if ! "$PYTHON_BIN" -m pytest --version >/dev/null 2>&1; then
  runner_error "pytest is required. Install development test dependencies before running validation."
fi

normalize_focused_target() {
  local candidate="$1"

  case "$candidate" in
    /*) return 10 ;;
    -*) return 11 ;;
    *[!A-Za-z0-9._/-]*) return 12 ;;
  esac

  case "/$candidate/" in
    */../*) return 13 ;;
  esac

  "$PYTHON_BIN" - "$ROOT_DIR" "$candidate" <<'PY'
from pathlib import Path
import os
import sys

root = Path(sys.argv[1]).resolve()
candidate = root / sys.argv[2]
try:
    resolved = candidate.resolve(strict=True)
except (FileNotFoundError, OSError):
    raise SystemExit(2)

try:
    relative = resolved.relative_to(root)
except ValueError:
    raise SystemExit(3)

if resolved.is_file():
    name = resolved.name
    if resolved.suffix != ".py" or not (name.startswith("test_") or name.endswith("_test.py")):
        raise SystemExit(4)
elif resolved.is_dir():
    if relative in (Path("."), Path("tests")):
        raise SystemExit(7)

    found_test = False
    for current, dirnames, filenames in os.walk(resolved, followlinks=False):
        current_path = Path(current)
        for name in (*dirnames, *filenames):
            entry = current_path / name
            if entry.is_symlink():
                raise SystemExit(8)
        for name in filenames:
            if not (name.startswith("test_") or name.endswith("_test.py")):
                continue
            path = current_path / name
            if path.suffix != ".py":
                continue
            try:
                path.resolve(strict=True).relative_to(root)
            except (FileNotFoundError, OSError, ValueError):
                raise SystemExit(8)
            found_test = True
    if not found_test:
        raise SystemExit(5)
else:
    raise SystemExit(6)

print(relative.as_posix())
PY
}

normalized_focused_targets=()
for target in "${focused_targets[@]}"; do
  normalized="$(normalize_focused_target "$target")"
  code=$?
  case "$code" in
    0) ;;
    2) runner_error "focused target does not exist: $target" ;;
    3) runner_error "focused target escapes the repository: $target" ;;
    4) runner_error "focused file is not a pytest test module: $target" ;;
    5) runner_error "focused directory contains no pytest test modules: $target" ;;
    7) runner_error "focused target cannot represent the complete root test suite: $target" ;;
    8) runner_error "focused directory contains a symlink or repository-escaping test path: $target" ;;
    10) runner_error "focused path must be repository-relative: $target" ;;
    11) runner_error "focused path cannot begin with '-': $target" ;;
    12) runner_error "focused path contains unsupported characters: $target" ;;
    13) runner_error "focused path cannot contain '..': $target" ;;
    *) runner_error "focused target is invalid: $target" ;;
  esac

  for existing in "${normalized_focused_targets[@]}"; do
    [ "$existing" != "$normalized" ] || runner_error "duplicate focused target: $normalized"
  done
  normalized_focused_targets+=("$normalized")
done

STRUCTURAL_SCRIPT="07_Agent_Tests/validate-repo-structure.sh"
if [ ! -f "$STRUCTURAL_SCRIPT" ]; then
  runner_error "missing structural validation script: $STRUCTURAL_SCRIPT"
fi

commands_executed=()
check_results=()
failed_packages=()
timing_results=()
overall_status="PASS"
exit_code=0

record_failure() {
  local name="$1"
  local command_text="$2"
  local code="$3"
  failed_packages+=("$name|$command_text|$code")
  overall_status="FAIL"
  exit_code=1
}

timer_now_us() {
  local now
  now="$("$PYTHON_BIN" - <<'PY' 2>/dev/null
import time
print(time.monotonic_ns() // 1000)
PY
)" || now=
  if [[ "$now" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "$now"
  else
    # Timing is informational; lack of a clock must not erase a suite exit.
    printf '%s\n' unavailable
  fi
}

record_timing() {
  local name="$1"
  local started_us="$2"
  local ended_us="$3"

  if [[ "$started_us" =~ ^[0-9]+$ ]] && [[ "$ended_us" =~ ^[0-9]+$ ]] && [ "$ended_us" -ge "$started_us" ]; then
    timing_results+=("$name|$((ended_us - started_us))")
  else
    timing_results+=("$name|unavailable")
  fi
}

format_duration_us() {
  local duration_us="$1"
  if [ "$duration_us" = "unavailable" ]; then
    printf 'unavailable'
    return
  fi

  printf '%d.%03d s' "$((duration_us / 1000000))" "$(((duration_us % 1000000) / 1000))"
}

python_path_separator() {
  case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*) printf ';' ;;
    *) printf ':' ;;
  esac
}

python_path_entry() {
  local path_entry="$1"
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -w "$path_entry"
  else
    printf '%s' "$path_entry"
  fi
}

python_path_with_src() {
  local src_dir="$1"
  local src_entry
  src_entry="$(python_path_entry "$src_dir")"
  if [ -n "${PYTHONPATH:-}" ]; then
    printf '%s%s%s' "$src_entry" "$(python_path_separator)" "$PYTHONPATH"
  else
    printf '%s' "$src_entry"
  fi
}

# junit_dir is opt-in: unset locally, set by CI to collect real JUnit.
# When set, every pytest invocation gets a unique --junitxml path and a
# manifest.tsv is written at the end. Default local behaviour is unchanged.
junit_key() {
  local key="$1"
  key="${key//\//__}"
  printf '%s' "$key" | tr -c 'A-Za-z0-9._-' '_'
}

junit_path_for() {
  if [ -n "${junit_dir:-}" ]; then
    mkdir -p "$junit_dir" || runner_error "cannot prepare junit_dir: $junit_dir"
    printf '%s/%s.xml' "$junit_dir" "$(junit_key "$1")"
  fi
}

# Independent JUnit evidence check for explicit focused tests and manifest rows.
# Full suites retain their stronger reference-collection completeness check.
verify_junit() {
  "$PYTHON_BIN" scripts/agent_os_ci_junit_validate.py "$@" >/dev/null 2>&1
}

# Refuse two distinct suite names resolving to the same lossy artifact key.
junit_seen_keys=()
require_unique_junit_key() {
  local name="$1" key i
  key="$(junit_key "$name")"
  for i in "${!junit_seen_keys[@]}"; do
    [ "${junit_seen_keys[$i]}" != "$key" ] || runner_error "colliding JUnit artifact keys: $key"
  done
  junit_seen_keys+=("$key")
}

run_check() {
  local name="$1"
  local workdir="$2"
  local command_text="$3"
  local started_us
  local ended_us
  shift 3

  commands_executed+=("$command_text")
  echo
  echo "==> $name"
  echo "    $command_text"

  started_us="$(timer_now_us)"
  (cd "$workdir" && "$@")
  local code=$?
  ended_us="$(timer_now_us)"
  record_timing "$name" "$started_us" "$ended_us"

  if [ "$code" -eq 0 ]; then
    check_results+=("PASS|$name|$command_text|$code")
  else
    check_results+=("FAIL|$name|$command_text|$code")
    record_failure "$name" "$command_text" "$code"
  fi
  return "$code"
}

run_focused_target() {
  local target="$1"
  local suite_dir="$ROOT_DIR"
  local relative_target="$target"
  local prefix=""

  case "$target" in
    tests|tests/*)
      ;;
    */tests)
      prefix="${target%/tests}"
      suite_dir="$ROOT_DIR/$prefix"
      relative_target="tests"
      ;;
    */tests/*)
      prefix="${target%%/tests/*}"
      suite_dir="$ROOT_DIR/$prefix"
      relative_target="${target#"$prefix/"}"
      ;;
  esac

  local command=("$PYTHON_BIN" -m pytest "$relative_target" -q)
  local display="cd ${suite_dir#"$ROOT_DIR"/} && $PYTHON_BIN -m pytest $relative_target -q"
  if [ "$suite_dir" = "$ROOT_DIR" ]; then
    display="$PYTHON_BIN -m pytest $relative_target -q"
  fi
  if [ -n "$focused_maxfail" ]; then
    command+=("--maxfail=$focused_maxfail")
    display+=" --maxfail=$focused_maxfail"
  fi
  if [ -n "${junit_dir:-}" ]; then
    local focused_junit_path
    focused_junit_path="$(junit_path_for "focused__$target")"
    command+=("--junitxml=$focused_junit_path")
    display+=" --junitxml=$focused_junit_path"
    rm -f "$focused_junit_path" || runner_error "cannot replace focused JUnit evidence"
  fi

  local focused_code check_display="$display"
  if [ -d "$suite_dir/src" ]; then
    local pythonpath_value
    pythonpath_value="$(python_path_with_src "$suite_dir/src")"
    local focused_display="$display"
    if [ "$suite_dir" = "$ROOT_DIR" ]; then
      focused_display="PYTHONPATH=src $display"
    else
      focused_display="cd ${suite_dir#"$ROOT_DIR"/} && PYTHONPATH=src $PYTHON_BIN -m pytest $relative_target -q"
      if [ -n "$focused_maxfail" ]; then
        focused_display+=" --maxfail=$focused_maxfail"
      fi
    fi
    check_display="$focused_display"
    run_check "focused: $target" "$suite_dir" "$focused_display" env PYTHONPATH="$pythonpath_value" "${command[@]}"
    focused_code=$?
  else
    run_check "focused: $target" "$suite_dir" "$display" "${command[@]}"
    focused_code=$?
  fi
  if [ "$focused_code" -eq 0 ] && [ -n "${junit_dir:-}" ]; then
    if ! verify_junit "$focused_junit_path" --require-executed; then
      echo "focused JUnit missing, malformed or failed: $target" >&2
      check_results[${#check_results[@]}-1]="FAIL|focused: $target|$check_display|2"
      record_failure "focused: $target (JUnit evidence)" "$check_display" 2
    fi
  fi
}

is_python_pytest_suite() {
  local tests_dir="$1" first
  first="$(find "$tests_dir" -type f \( -name 'test_*.py' -o -name '*_test.py' \) -print -quit)" || return 2
  [ -n "$first" ]
}

# Coverage scope is shared with the independent report checker.
coverage_field_for_suite() {
  local requested="$1" field="$2" name package display
  [ -f "$ROOT_DIR/scripts/ci-coverage-suites.tsv" ] || return 0
  while IFS=$'\t' read -r name package display; do
    if [ "$requested" = "08_Tooling/$name" ]; then
      if [ "$field" = "target" ]; then printf 'src/%s' "$package"; else printf '%s' "$display"; fi
      return
    fi
  done < "$ROOT_DIR/scripts/ci-coverage-suites.tsv"
}
coverage_target_for_suite() { coverage_field_for_suite "$1" target; }
coverage_report_for_suite() { coverage_field_for_suite "$1" report; }

# With these plugins disabled pytest itself rejects --setup-only/--setup-plan
# (exit 4, "unrecognized arguments") from any config source; both options write
# passing-looking JUnit without running test bodies.
PYTEST_EXECUTION_GUARD=(-p no:setuponly -p no:setupplan)




# Every suite writes JUnit so its executed tests can be reconciled against the
# reference collection: published under junit_dir when set (and shown in the
# command text), otherwise a private runner temp file (not shown, not published).
suite_junit_path_for() {
  if [ -n "${junit_dir:-}" ]; then
    junit_path_for "$1"
  else
    printf '%s/junit/%s.xml' "$parallel_tmp" "$(junit_key "$1")"
  fi
}

# Populate the caller's local command and display using the same options.
prepare_suite_pytest() {
  local suite_dir="$1" suite_name="$2" junit_path
  local coverage_options=()
  command=("$PYTHON_BIN" -m pytest tests)
  display="cd $suite_dir &&"
  coverage_target=
  if [ -d "$suite_dir/src" ]; then
    display+=" PYTHONPATH=src"
    coverage_target="$(coverage_target_for_suite "$suite_name")"
  fi
  display+=" $PYTHON_BIN -m pytest tests"
  if [ -n "$coverage_target" ]; then
    coverage_options=("--cov=$coverage_target" "--cov-report=$(coverage_report_for_suite "$suite_name")")
    if [ -n "$coverage_dir" ]; then
      coverage_options+=("--cov-config=$ROOT_DIR/scripts/ci-branch-coverage.ini" "--cov-branch"
        "--cov-report=json:$coverage_dir/${suite_name##*/}.json")
    fi
    command+=("${coverage_options[@]}")
    display+=" ${coverage_options[*]}"
  fi
  junit_path="$(suite_junit_path_for "$suite_name")"
  command+=("--junitxml=$junit_path" "${PYTEST_EXECUTION_GUARD[@]}")
  [ -z "$junit_dir" ] || display+=" --junitxml=$junit_path"
  display+=" ${PYTEST_EXECUTION_GUARD[*]}"
}

# Kill a process and everything below it (children first), so a cancelled lane
# cannot leave nested pytest, validate-all or git processes behind.
kill_process_tree() {
  local pid="$1" child
  for child in $(pgrep -P "$pid" 2>/dev/null); do
    kill_process_tree "$child"
  done
  kill "$pid" 2>/dev/null || true
}

# Run one suite as N concurrent pytest processes over the disjoint module
# lists written by "agent_os_ci_root_lanes.py plan", then publish ONE suite
# JUnit file and ONE combined session summary. Pass/fail is not decided here:
# the exit status is the worst lane status (or 2 when lane evidence cannot be
# merged), and the unchanged completeness check still compares the merged
# JUnit with the reference collection of the whole tests tree.
run_suite_lanes() {
  local label="$1" lanes_dir="$2" lane_count="$3" junit_path="$4"
  [ -z "$5" ] || export PYTHONPATH="$5"
  local lane_pids=() lane_args line k status worst=0 merge_summary label_upper
  label_upper="$(printf '%s' "$label" | tr '[:lower:]' '[:upper:]')"
  echo "$label_upper LANES: $lane_count concurrent pytest processes over disjoint whole test modules (scripts/agent_os_ci_root_lanes.py)"
  trap 'for pid in ${lane_pids[@]+"${lane_pids[@]}"}; do kill_process_tree "$pid"; done; wait; exit 143' TERM INT HUP
  for ((k = 0; k < lane_count; k++)); do
    lane_args=()
    while IFS= read -r line; do lane_args+=("$line"); done <"$lanes_dir/lane-$k.paths"
    rm -f "$lanes_dir/lane-$k.xml" "$lanes_dir/lane-$k.status"
    (
      "$PYTHON_BIN" -m pytest "${lane_args[@]}" --junitxml="$lanes_dir/lane-$k.xml" \
        "${PYTEST_EXECUTION_GUARD[@]}" -p no:cacheprovider >"$lanes_dir/lane-$k.out" 2>&1
      printf '%s\n' "$?" >"$lanes_dir/lane-$k.status"
    ) &
    lane_pids+=("$!")
  done
  for k in "${!lane_pids[@]}"; do
    wait "${lane_pids[$k]}" || true
  done
  trap - TERM INT HUP
  for ((k = 0; k < lane_count; k++)); do
    status=""
    [ ! -f "$lanes_dir/lane-$k.status" ] || status="$(cat "$lanes_dir/lane-$k.status")"
    if ! [[ "$status" =~ ^[0-9]{1,3}$ ]]; then
      echo "$label lane $k ended without a status receipt" >>"$lanes_dir/lane-$k.out"
      status=2
    fi
    echo "--- $label lane $k/$lane_count: $(grep -c . "$lanes_dir/lane-$k.paths") modules, pytest exit $status ---"
    cat "$lanes_dir/lane-$k.out"
    [ "$status" -le "$worst" ] || worst="$status"
  done
  if merge_summary="$("$PYTHON_BIN" "$ROOT_DIR/scripts/agent_os_ci_root_lanes.py" merge \
      --dir "$lanes_dir" --lanes "$lane_count" --junit-out "$junit_path")"; then
    echo "--- $label lanes merged: one JUnit file, combined session summary ---"
    echo "$merge_summary"
  else
    echo "$label lanes: lane evidence could not be merged; no $label JUnit is published" >&2
    rm -f "$junit_path"
    [ "$worst" -ne 0 ] || worst=2
  fi
  return "$worst"
}

run_pytest_suite() {
  local suite_dir="$1" suite_name="$2"
  local command=() display coverage_target
  local command_env=()
  prepare_suite_pytest "$suite_dir" "$suite_name"
  if [ -d "$suite_dir/src" ]; then
    local src_dir
    src_dir="$(cd "$suite_dir" && pwd)/src"
    command_env=(env "PYTHONPATH=$(python_path_with_src "$src_dir")")
    if [ -n "$coverage_target" ]; then
      local coverage_file="$parallel_tmp/coverage/$suite_name/.coverage"
      mkdir -p "$(dirname "$coverage_file")" || runner_error "cannot prepare isolated coverage path for $suite_name"
      command_env+=("COVERAGE_FILE=$coverage_file")
    fi
  fi
  # Only the two long-pole suites lane, and only without a coverage target.
  # The root suite balances with its historical weights file; execution-service
  # partitions by test count only (--no-weights), so root weights and the root
  # slow-file bias never leak into its plan.
  local lane_label="" lane_setting=1 lane_plan_args=()
  case "$suite_name" in
    root) lane_label="root"; lane_setting="$VALIDATE_ALL_ROOT_LANES" ;;
    08_Tooling/agent-os-execution-service)
      lane_label="execution-service"
      lane_setting="$VALIDATE_ALL_EXECUTION_SERVICE_LANES"
      lane_plan_args=(--no-weights)
      ;;
  esac
  if [ -n "$lane_label" ] && [ "$lane_setting" != 1 ] && [ -z "$coverage_target" ] \
      && [ -f "$ROOT_DIR/scripts/agent_os_ci_root_lanes.py" ]; then
    local lanes_dir="$parallel_tmp/$lane_label-lanes" lane_plan lane_count
    rm -rf -- "${lanes_dir:?}"
    if lane_plan="$("$PYTHON_BIN" "$ROOT_DIR/scripts/agent_os_ci_root_lanes.py" plan \
        --repo-root "$suite_dir" --lanes "$lane_setting" \
        ${lane_plan_args[@]+"${lane_plan_args[@]}"} --out "$lanes_dir")" \
        && [[ "$lane_plan" =~ ^lanes=([1-4])$ ]]; then
      lane_count="${BASH_REMATCH[1]}"
    else
      # Unusable plan: run the ordinary single process, never a partial suite.
      echo "$lane_label lanes: planner unavailable; running the $lane_label suite as one process" >&2
      lane_count=1
    fi
    if [ "$lane_count" -gt 1 ]; then
      # Lane processes get the repository root on PYTHONPATH explicitly. The
      # execution-service src imports repo-root "scripts.*" packages, which a
      # single process only resolves because alphabetically earlier test
      # modules insert the root into sys.path at import time; a lane without
      # such a module first would fail collection. This reproduces the
      # effective single-process environment deterministically per lane.
      local lane_pythonpath
      lane_pythonpath="$(python_path_entry "$ROOT_DIR")"
      [ -z "${PYTHONPATH:-}" ] || lane_pythonpath+="$(python_path_separator)$PYTHONPATH"
      if [ -d "$suite_dir/src" ]; then
        lane_pythonpath="$(python_path_entry "$(cd "$suite_dir" && pwd)/src")$(python_path_separator)$lane_pythonpath"
      fi
      run_check "$suite_name" "$suite_dir" "$display" run_suite_lanes "$lane_label" \
        "$lanes_dir" "$lane_count" "$(suite_junit_path_for "$suite_name")" "$lane_pythonpath"
      return
    fi
  fi
  run_check "$suite_name" "$suite_dir" "$display" ${command_env[@]+"${command_env[@]}"} "${command[@]}"
}

suite_command_text() {
  local command=() display coverage_target
  prepare_suite_pytest "$1" "$2"
  printf '%s' "$display"
}

artifact_sha256() {
  local path="$1" digest
  if [ ! -f "$path" ]; then printf '%s' missing; return 0; fi
  if command -v sha256sum >/dev/null 2>&1; then
    digest="$(sha256sum < "$path")" || return 1
  else
    digest="$(shasum -a 256 < "$path")" || return 1
  fi
  digest="${digest%% *}"
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
  printf '%s' "$digest"
}

suite_fingerprints() {
  local name="$1" junit coverage=not-applicable
  junit="$(artifact_sha256 "$(suite_junit_path_for "$name")")" || return 1
  if [ -n "$(coverage_target_for_suite "$name")" ]; then
    coverage="$(artifact_sha256 "$coverage_dir/${name##*/}.json")" || return 1
  fi
  printf '%s|%s' "$junit" "$coverage"
}

run_captured_suite() {
  local suite_dir="$1"
  local suite_name="$2"
  local output_file="$3"
  local status_file="$4"
  local started_us
  local ended_us
  local code

  started_us="$(timer_now_us)"
  run_pytest_suite "$suite_dir" "$suite_name" >"$output_file" 2>&1
  code=$?
  ended_us="$(timer_now_us)"
  if [ -n "$coverage_dir" ]; then
    suite_fingerprints "$suite_name" >"$parallel_tmp/hash-$(junit_key "$suite_name")" || {
      echo "could not capture fingerprints: $suite_name" >>"$output_file"
      if [ "$code" -eq 0 ]; then code=2; fi
    }
  fi
  printf '%s|%s|%s\n' "$code" "$started_us" "$ended_us" >"$status_file" || return 2
  return 0
}

# Reference collections do not depend on the suite's results, so they are recorded
# while the suite runs instead of in a serial tail after every suite has finished.
# Judging (check_test_completeness) is unchanged: it applies the same verdict code to
# the recorded results, and falls back to collecting afresh if a record is missing,
# unreadable, consumed or not for this invocation, suite, command and directory.
reference_pids=()
reference_records=()
start_reference_collection() {
  local index="$1" suite_name="$2" suite_dir="$ROOT_DIR" record
  [ "$suite_name" = "root" ] || suite_dir="$ROOT_DIR/$suite_name"
  mkdir -p "$parallel_tmp/reference" || return 0
  record="$parallel_tmp/reference/$(junit_key "$suite_name").json"
  rm -f "$record"
  local args=("$PYTHON_BIN" "$ROOT_DIR/scripts/agent_os_ci_test_completeness.py" --suite-dir "$suite_dir" --suite-name "$suite_name" --python-bin "$PYTHON_BIN" --record-reference "$record" --reference-run-id "$reference_run_id")
  if [ -d "$suite_dir/src" ]; then
    args=(env "PYTHONPATH=$(python_path_with_src "$suite_dir/src")" "${args[@]}")
  fi
  "${args[@]}" >"$record.log" 2>&1 &
  reference_pids[$index]="$!"
  reference_records[$index]="$record"
}

# Check the producer's structured receipt, not a verdict line in arbitrary text.
completeness_receipt_verdict() {
  "$PYTHON_BIN" - "$1" "$2" <<'PY_RECEIPT'
import json
import sys
from pathlib import Path

def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate receipt property")
        result[key] = value
    return result

def verdict(path, suite):
    try:
        with Path(path).open("rb") as source:
            raw = source.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return "INVALID"
        receipt = json.loads(raw, object_pairs_hook=unique_object)
        if (receipt["schema"] != "agent-os-ci-test-completeness/1"
                or receipt["suite_name"] != suite):
            return "INVALID"
        label = receipt["verdict"]
        counts = [receipt[key] for key in (
            "reference_returncode", "reference_noconftest_returncode",
            "expected_count", "executed_count", "missing_count",
        )]
        if any(type(value) is not int or value < 0 for value in counts):
            return "INVALID"
        ordinary, independent, expected, executed, missing = counts
        if ordinary or independent or missing > expected:
            return "INVALID"
        # Collect-only may prove all expected tests are missing, never that
        # a suite executed or completed. Keep the verdict fail-closed.
        if not executed and not (label == "INCOMPLETE" and expected == missing > 0):
            return "INVALID"
        mandatory, stale = receipt["skipped_mandatory"], receipt["skip_allowlist_stale"]
        if type(mandatory) is not list or type(stale) is not list or stale:
            return "INVALID"
        failures, errors = (receipt["outcome"][key] for key in ("failures", "errors"))
        if any(type(value) is not int or value < 0 for value in (failures, errors)):
            return "INVALID"
        error = receipt["error"]
        if label == "COMPLETE" and not (missing or mandatory or failures or errors) and error is None:
            return label
        if type(error) is str and error:
            if label == "OUTCOME_FAILED" and (failures or errors):
                return label
            if label == "INCOMPLETE" and not (failures or errors) and (missing or mandatory):
                return label
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return "INVALID"

print(verdict(*sys.argv[1:]))
PY_RECEIPT
}

# Test-selection completeness (false-green repair, PR #3816). A suite that
# passed must also have executed every test of the runner-owned reference
# collection; the executed set is the suite's own JUnit, not a prediction.
# Runs after each passing suite. The receipt is cleared first so a prior
# attempt's receipt is never evidence for this one.
check_test_completeness() {
  local suite_name="$1"
  local suite_dir="$ROOT_DIR"
  [ "$suite_name" = "root" ] || suite_dir="$ROOT_DIR/$suite_name"
  local junit_path
  junit_path="$(suite_junit_path_for "$suite_name")"
  local name="test selection completeness: $suite_name"
  local args=("$PYTHON_BIN" scripts/agent_os_ci_test_completeness.py --suite-dir "$suite_dir" --suite-name "$suite_name" --python-bin "$PYTHON_BIN" --junit "$junit_path")
  local display="$PYTHON_BIN scripts/agent_os_ci_test_completeness.py --suite-dir $suite_dir --suite-name $suite_name --python-bin $PYTHON_BIN --junit $junit_path"
  local receipt=""
  if [ -n "${junit_dir:-}" ]; then
    mkdir -p "$junit_dir" || runner_error "cannot prepare junit_dir: $junit_dir"
    receipt="$junit_dir/test-completeness-$(junit_key "$suite_name").json"
    rm -f "$receipt" || runner_error "cannot replace stale completeness receipt: $receipt"
    args+=(--receipt "$receipt")
    display+=" --receipt $receipt"
  fi
  local started_us ended_us code i
  started_us="$(timer_now_us)"
  for i in "${!suite_names[@]}"; do
    [ "${suite_names[$i]}" = "$suite_name" ] || continue
    if [ -n "${reference_pids[$i]:-}" ]; then
      wait "${reference_pids[$i]}" 2>/dev/null || true
      unset "reference_pids[$i]"
    fi
    if [ -n "${reference_records[$i]:-}" ] && [ -f "${reference_records[$i]}" ]; then
      args+=(--recorded-reference "${reference_records[$i]}" --reference-run-id "$reference_run_id")
      echo "completeness reference for $suite_name: collections recorded while the suite ran"
    fi
  done
  if [ -d "$suite_dir/src" ]; then
    env PYTHONPATH="$(python_path_with_src "$suite_dir/src")" "${args[@]}"
  else
    "${args[@]}"
  fi
  code=$?
  # A successful helper exit is not enough when its evidence is missing.
  if [ "$code" -eq 0 ] && [ -n "$receipt" ]; then
    if [ "$(completeness_receipt_verdict "$receipt" "$suite_name")" != COMPLETE ]; then
      echo "completeness helper succeeded without a valid COMPLETE receipt: $suite_name" >&2
      code=2
    fi
  fi
  ended_us="$(timer_now_us)"
  record_timing "$name" "$started_us" "$ended_us"
  commands_executed+=("$display")
  if [ "$code" -eq 0 ]; then
    check_results+=("PASS|$name|$display|$code")
  else
    check_results+=("FAIL|$name|$display|$code")
    record_failure "$name" "$display" "$code"
  fi
}

consume_captured_suite() {
  local suite_name="$1"
  local command_text="$2"
  local output_file="$3"
  local status_file="$4"
  local code started_us ended_us

  if [ -f "$output_file" ]; then
    cat "$output_file"
  fi
  # A foreground coach wrapper can exit before writing this receipt too.
  # Preserve its failure, then consume other suites and publish the manifest.
  local receipt=""
  [ ! -f "$status_file" ] || receipt="$(cat "$status_file")"
  if ! [[ "$receipt" =~ ^(0|[1-9][0-9]{0,2})\|([0-9]+|unavailable)\|([0-9]+|unavailable)$ ]]; then
    echo "suite subprocess ended without a valid status receipt: $suite_name" >&2
    code=2
    started_us=unavailable
    ended_us=unavailable
  else
    code="${BASH_REMATCH[1]}"
    started_us="${BASH_REMATCH[2]}"
    ended_us="${BASH_REMATCH[3]}"
  fi
  commands_executed+=("$command_text")
  record_timing "$suite_name" "$started_us" "$ended_us"
  if [ "$code" -eq 0 ]; then
    check_results+=("PASS|$suite_name|$command_text|$code")
    check_test_completeness "$suite_name"
  else
    check_results+=("FAIL|$suite_name|$command_text|$code")
    record_failure "$suite_name" "$command_text" "$code"
  fi
  write_subtest_receipt "$suite_name" "$output_file"
}

# pytest 9 subtest receipt (JUnit counter repair). After a suite's pytest
# run, extract the terminal summary's explicit subtests-passed segment
# and the JUnit file's own digest/totals into
# junit_dir/junit-subtest-receipt-<suite>.json. The collector accepts
# a declared-tests surplus only with such a source-bound receipt; without
# one the surplus stays rejected. A receipt is written only when the
# summary explicitly reports passing subtests -- absence is never read
# as zero. Run/attempt/head binding comes from the workflow environment
# (CI_JUNIT_RUN_ID / CI_JUNIT_RUN_ATTEMPT / CI_JUNIT_HEAD_SHA); absent
# locally, the receipt is unbound and the collector will not accept it.
# Extraction never fails a suite: a missing receipt only means a surplus
# stays rejected downstream, which is the safe direction.
write_subtest_receipt() {
  local suite_name="$1"
  local output_file="$2"
  [ -n "${junit_dir:-}" ] || return 0
  local junit_path receipt_path
  junit_path="$(suite_junit_path_for "$suite_name")"
  [ -n "$junit_path" ] && [ -f "$junit_path" ] || return 0
  receipt_path="$junit_dir/junit-subtest-receipt-$(junit_key "$suite_name").json"
  local receipt_args=()
  [ -n "${CI_JUNIT_RUN_ID:-}" ] && receipt_args+=(--run-id "$CI_JUNIT_RUN_ID")
  [ -n "${CI_JUNIT_RUN_ATTEMPT:-}" ] && receipt_args+=(--run-attempt "$CI_JUNIT_RUN_ATTEMPT")
  [ -n "${CI_JUNIT_HEAD_SHA:-}" ] && receipt_args+=(--head-sha "$CI_JUNIT_HEAD_SHA")
  "$PYTHON_BIN" scripts/agent_os_ci_junit_subtest_receipt.py \
    --junit "$junit_path" --pytest-output "$output_file" --suite-name "$suite_name" \
    --output "$receipt_path" "${receipt_args[@]}" || \
    echo "subtest receipt unavailable for $suite_name; any JUnit surplus stays rejected" >&2
  return 0
}

aggregate_started_us="$(timer_now_us)"


echo "AGGREGATE VALIDATION START"
echo "Repository: $ROOT_DIR"
echo "Python: $PYTHON_BIN"

parallel_tmp="$(mktemp -d "${TMPDIR:-/tmp}/agent-os-validate.XXXXXX")" || runner_error "unable to create validation capture directory."
pending_pids=()
cleanup_validation() {
  local status="$?" pid
  trap - EXIT
  trap '' INT TERM HUP
  for pid in ${pending_pids[@]+"${pending_pids[@]}"} ${reference_pids[@]+"${reference_pids[@]}"}; do
    stop_validation_group "$pid"
  done
  rm -rf "$parallel_tmp"
  exit "$status"
}
stop_validation_group() {
  local pid="$1"
  if kill -TERM -- "-$pid" 2>/dev/null; then
    sleep 1
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  wait "$pid" 2>/dev/null || true
}
trap cleanup_validation EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Bind every authoritative pytest process to HEAD before anything else runs: the
# guard records HEAD's tree and the files already untracked now, and each suite,
# lane and reference collection loads HEAD's copy of the plugin (-p).
source_guard_dir=""
case "$source_guard" in
  '') ;;
  1)
    source_guard_dir="$parallel_tmp/source-guard"
    guard_args=(--repo "$ROOT_DIR" --out "$source_guard_dir")
    [ -z "${CI_JUNIT_HEAD_SHA:-}" ] || guard_args+=(--head "$CI_JUNIT_HEAD_SHA")
    "$PYTHON_BIN" scripts/agent_os_ci_source_guard.py prepare "${guard_args[@]}" \
      || runner_error "cannot bind validation to the committed source tree."
    export AGENT_OS_SOURCE_GUARD_DIR="$source_guard_dir"
    guard_path="$(python_path_entry "$source_guard_dir/plugin")"
    # First on the path, so a nested run (a test running this script) loads its own copy.
    export PYTHONPATH="$guard_path${PYTHONPATH:+$(python_path_separator)$PYTHONPATH}"
    PYTEST_EXECUTION_GUARD+=(-p agent_os_ci_source_guard)
    ;;
  *) runner_error "AGENT_OS_SOURCE_GUARD must be unset or 1." ;;
esac

for target in "${normalized_focused_targets[@]}"; do
  require_unique_junit_key "focused__$target"
  run_focused_target "$target"
done

run_check "Ruff lint" "$ROOT_DIR" "$PYTHON_BIN -m ruff check ." "$PYTHON_BIN" -m ruff check .

run_check "structural validation" "$ROOT_DIR" "PYTHON_BIN=$PYTHON_BIN bash $STRUCTURAL_SCRIPT" env PYTHON_BIN="$PYTHON_BIN" bash "$STRUCTURAL_SCRIPT"

# Top-level background jobs get their own process groups; workers disable
# monitor mode so their lanes and child processes stay inside that group.
set -m
# The private mktemp name gives both phases a fresh identity without extra processes.
reference_run_id="${parallel_tmp##*/}"
mkdir -p "$parallel_tmp/junit" || runner_error "unable to create private JUnit directory."

# Bash 3.2-compatible discovery. Check find/sort separately: process
# substitution can hide producer failures and cause a zero-suite false green.
find . -type d -name tests \
  -not -path './.git/*' \
  -not -path './.venv/*' \
  -not -path './.venv-*/*' \
  -not -path './venv/*' \
  -not -path './node_modules/*' \
  -not -path './.tmp/*' \
  -not -path './03_Templates/*' \
  >"$parallel_tmp/discovered.paths" || runner_error "pytest test discovery failed."
sort "$parallel_tmp/discovered.paths" >"$parallel_tmp/sorted.paths" || runner_error "pytest test discovery failed."
test_dirs=()
while IFS= read -r test_dir; do
  if is_python_pytest_suite "$test_dir"; then
    test_dirs+=("$test_dir")
  else
    probe_status=$?
    [ "$probe_status" -eq 1 ] || runner_error "pytest test discovery failed."
  fi
done <"$parallel_tmp/sorted.paths"
[ "${#test_dirs[@]}" -gt 0 ] || runner_error "no pytest test directories discovered."

# Keep suite identity and report order equal to the canonical sorted discovery.
# Scheduling order is deliberately separate from evidence/manifest order.
suite_names=()
suite_dirs=()
for test_dir in "${test_dirs[@]}"; do
  suite_dir="$(dirname "$test_dir")"
  if [ "$suite_dir" = "." ]; then
    suite_names+=("root")
    suite_dirs+=("$ROOT_DIR")
  else
    suite_names+=("${suite_dir#./}")
    suite_dirs+=("$suite_dir")
  fi
done

for suite_name in "${suite_names[@]}"; do
  require_unique_junit_key "$suite_name"
done

# The coach suite is exclusively foregrounded before starting other pytest
# processes. Start the long root suite next, then execution-service (the other
# long pole), so neither sits behind the short package suites and the previous
# full-batch synchronization barriers.
schedule_indices=()
for i in "${!suite_names[@]}"; do
  [ "${suite_names[$i]}" = "08_Tooling/instructional-materials-coach" ] && schedule_indices+=("$i")
done
for i in "${!suite_names[@]}"; do
  [ "${suite_names[$i]}" = "root" ] && schedule_indices+=("$i")
done
for i in "${!suite_names[@]}"; do
  [ "${suite_names[$i]}" = "08_Tooling/agent-os-execution-service" ] && schedule_indices+=("$i")
done
for i in "${!suite_names[@]}"; do
  case "${suite_names[$i]}" in
    root|08_Tooling/instructional-materials-coach|08_Tooling/agent-os-execution-service) ;;
    *) schedule_indices+=("$i") ;;
  esac
done

captured_commands=()
captured_outputs=()
captured_statuses=()
pending_pids=()
pending_statuses=()
pending_outputs=()
pending_deadlines=()
pending_suites=()

launch_captured_suite() {
  (set +m; run_captured_suite "$1" "$2" "$3" "$4") &
  pending_pids+=("$!")
  pending_statuses+=("$4")
  pending_outputs+=("$3")
  pending_suites+=("$2")
  # SECONDS has whole-second resolution; allow one second for rounding.
  pending_deadlines+=("$((SECONDS + VALIDATE_ALL_SUITE_TIMEOUT + 1))")
}

# Bash 3.2 on local macOS does not have wait -n. Status files are written by
# run_captured_suite immediately before it exits, so they work as portable
# completion signals. Reap just one finished worker and refill its slot.
reap_one_completed_suite() {
  local i pid status_file output_file
  while :; do
    for i in "${!pending_pids[@]}"; do
      pid="${pending_pids[$i]}"
      status_file="${pending_statuses[$i]}"
      output_file="${pending_outputs[$i]}"
      if [ ! -f "$status_file" ] && kill -0 "$pid" 2>/dev/null           && [ "$SECONDS" -ge "${pending_deadlines[$i]}" ]; then
        stop_validation_group "$pid"
        echo "suite timed out after $VALIDATE_ALL_SUITE_TIMEOUT seconds: ${pending_suites[$i]}" >>"$output_file"
        rm -f "$(suite_junit_path_for "${pending_suites[$i]}")"
        printf '124|unavailable|unavailable\n' >"$status_file"
      fi
      if [ -f "$status_file" ] || ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" || true
        # A crashed wrapper must never become an apparent passing suite.
        if [ ! -f "$status_file" ]; then
          echo "suite subprocess ended without a valid status receipt: ${pending_suites[$i]}" >&2
          printf '2|unavailable|unavailable\n' >"$status_file"
        fi
        unset "pending_pids[$i]" "pending_statuses[$i]" "pending_outputs[$i]"           "pending_deadlines[$i]" "pending_suites[$i]"
        pending_pids=("${pending_pids[@]}")
        pending_statuses=("${pending_statuses[@]}")
        pending_outputs=("${pending_outputs[@]}")
        pending_deadlines=("${pending_deadlines[@]}")
        pending_suites=("${pending_suites[@]}")
        return 0
      fi
    done
    sleep 0.05
  done
}

# A full drain is necessary only at the coach isolation boundary and end.
flush_parallel_batch() {
  while [ "${#pending_pids[@]}" -gt 0 ]; do
    reap_one_completed_suite
  done
}

for index in "${schedule_indices[@]}"; do
  suite_dir="${suite_dirs[$index]}"
  suite_name="${suite_names[$index]}"
  output_file="$parallel_tmp/output-$index"
  status_file="$parallel_tmp/status-$index"
  rm -f "$(suite_junit_path_for "$suite_name")" || runner_error "cannot replace stale suite JUnit evidence"
  if [ -n "${junit_dir:-}" ]; then
    rm -f "$junit_dir/junit-subtest-receipt-$(junit_key "$suite_name").json" || runner_error "cannot replace stale subtest evidence"
  fi
  captured_commands[$index]="$(suite_command_text "$suite_dir" "$suite_name")"
  captured_outputs[$index]="$output_file"
  captured_statuses[$index]="$status_file"

  if [ "$suite_name" = "08_Tooling/instructional-materials-coach" ]; then
    flush_parallel_batch
    # Run the coach alone, but under the same deadline as every other suite.
    launch_captured_suite "$suite_dir" "$suite_name" "$output_file" "$status_file"
    flush_parallel_batch
    # Coach runs alone, so its reference collections start only after it finished.
    start_reference_collection "$index" "$suite_name"
    continue
  fi

  while [ "${#pending_pids[@]}" -ge "$VALIDATE_ALL_MAX_PARALLEL" ]; do
    reap_one_completed_suite
  done

  launch_captured_suite "$suite_dir" "$suite_name" "$output_file" "$status_file"
  start_reference_collection "$index" "$suite_name"
done
flush_parallel_batch

# No concurrent pytest process remains. Verify execution against independently
# collected test selection and publish JUnit/manifest results in discovery order,
# regardless of which suite completed first. Failures are never short-circuited.
for index in "${!suite_names[@]}"; do
  consume_captured_suite "${suite_names[$index]}" "${captured_commands[$index]}" "${captured_outputs[$index]}" "${captured_statuses[$index]}"
done
# Violations recorded by any guarded process, an untracked test module or conftest
# created after collection, or a moved HEAD fail the aggregate here. HEAD's own
# guard copy judges, not the checkout file.
if [ -n "$source_guard_dir" ]; then
  run_check "source provenance" "$ROOT_DIR" \
    "$PYTHON_BIN agent_os_ci_source_guard.py verify --dir <private source-guard dir>" \
    "$PYTHON_BIN" "$source_guard_dir/plugin/agent_os_ci_source_guard.py" verify --dir "$source_guard_dir"
fi
if [ -n "${junit_dir:-}" ]; then
  mkdir -p "$junit_dir" || runner_error "cannot prepare junit_dir: $junit_dir"
  manifest_file="$junit_dir/manifest.tsv"
  manifest_header=$'suite_name\tjunit_file\tjunit_exists\tstatus\texit_code\tclassification'
  [ -z "$coverage_dir" ] || manifest_header+=$'\tcommand\tjunit_sha256\tcoverage_sha256'
  printf '%s\n' "$manifest_header" > "$manifest_file" || runner_error "cannot write validation manifest"
  for result in "${check_results[@]}"; do
    IFS='|' read -r status name command_text code <<< "$result"
    case "$name" in
      "Ruff lint"|"structural validation"|"source provenance") continue ;;
    esac
    case "$name" in
      "focused: "*)
        target_name="${name#focused: }"
        junit_file="$(junit_key "focused__$target_name").xml"
        ;;
      *)
        junit_file="$(junit_key "$name").xml"
        ;;
    esac
    if [[ "$name" == "test selection completeness: "* ]]; then
      # The completeness check has no JUnit file of its own; its evidence
      # is the test-completeness-<suite>.json receipt in junit_dir, so
      # the row points at the receipt and records whether it exists.
      # Exit 1 proves an omission only with an INCOMPLETE receipt from
      # this attempt. Uncaught helper exceptions also exit 1 but have
      # no comparison evidence; they must be TEST_COLLECTION_ERROR.
      completeness_suite="${name#test selection completeness: }"
      junit_file="test-completeness-$(junit_key "$completeness_suite").json"
      if [ -f "$junit_dir/$junit_file" ]; then junit_exists="yes"; else junit_exists="no"; fi
      receipt_verdict="$(completeness_receipt_verdict "$junit_dir/$junit_file" "$completeness_suite")"
      if [ "$status" = "PASS" ] && [ "$code" = "0" ] && [ "$receipt_verdict" = "COMPLETE" ]; then
        classification="COMPLETE"
      elif [ "$code" = "1" ] && [ "$receipt_verdict" = "OUTCOME_FAILED" ]; then
        classification="TEST_OUTCOME_FAILED"
      elif [ "$code" = "1" ] && [ "$receipt_verdict" = "INCOMPLETE" ]; then
        classification="TEST_SELECTION_INCOMPLETE"
      else
        classification="TEST_COLLECTION_ERROR"
      fi
    elif [ "$code" = "5" ]; then
      # pytest exit 5 = no tests collected: never a pass, never a generic failure.
      if [ -f "$junit_dir/$junit_file" ]; then junit_exists="yes"; else junit_exists="no"; fi
      classification="ZERO_COLLECTED"
    elif [ -f "$junit_dir/$junit_file" ]; then
      junit_exists="yes"
      if [ "$status" = "PASS" ]; then classification="EXECUTED_PASS"; else classification="EXECUTED_FAIL"; fi
      if [ "$classification" = "EXECUTED_PASS" ]; then
        verify_junit "$junit_dir/$junit_file"
        junit_verdict=$?
        if [ "$junit_verdict" -ne 0 ]; then
          status="FAIL"
          if [ "$junit_verdict" -eq 1 ]; then
            classification="TEST_OUTCOME_FAILED"
          else
            classification="TEST_COLLECTION_ERROR"
          fi
          record_failure "$name (JUnit evidence)" "$command_text" 2
        fi
      fi
      # For full suites, require the independent completeness/outcome receipt.
      # Do not certify an EXECUTED_PASS when a helper failed or its receipt is absent.
      if [ "$classification" = "EXECUTED_PASS" ]; then
        case "$name" in
          "focused: "*) ;; # Explicit focused selections have no completeness receipt.
          *)
            outcome_receipt="$junit_dir/test-completeness-$(junit_key "$name").json"
            case "$(completeness_receipt_verdict "$outcome_receipt" "$name")" in
              COMPLETE|INCOMPLETE) ;;
              OUTCOME_FAILED) status="FAIL"; classification="TEST_OUTCOME_FAILED" ;;
              *) status="FAIL"; classification="TEST_COLLECTION_ERROR" ;;
            esac
            ;;
        esac
      fi
    else
      junit_exists="no"
      if [ "$status" = "FAIL" ]; then classification="NOT_EXECUTED_SETUP_FAILURE"; else
        classification="MISSING_UNEXPECTED"
        status="FAIL"
        record_failure "$name (missing JUnit)" "$command_text" 2
      fi
    fi
    junit_digest=not-applicable
    coverage_digest=not-applicable
    if [ -n "$coverage_dir" ]; then
      case "$name" in
        "focused: "*|"test selection completeness: "*)
          junit_digest="$(artifact_sha256 "$junit_dir/$junit_file")" || junit_digest=unavailable
          ;;
        *)
          fingerprint_file="$parallel_tmp/hash-$(junit_key "$name")"
          captured="$(cat "$fingerprint_file" 2>/dev/null)" || captured=""
          actual="$(suite_fingerprints "$name")" || actual=""
          if [ -n "$captured" ] && [ "$captured" = "$actual" ]; then
            IFS='|' read -r junit_digest coverage_digest <<< "$actual"
          else
            junit_digest=unverified
            coverage_digest=unverified
            if [ "$status" = "PASS" ]; then
              status="FAIL"
              code=2
              classification="TEST_COLLECTION_ERROR"
              record_failure "$name (artifact changed or fingerprint missing)" "$command_text" 2
            fi
          fi
          ;;
      esac
    fi
    manifest_row=("$name" "$junit_file" "$junit_exists" "$status" "$code" "$classification")
    if [ -n "$coverage_dir" ]; then
      manifest_row+=("$command_text" "$junit_digest" "$coverage_digest")
    fi
    (IFS=$'\t'; printf '%s\n' "${manifest_row[*]}") >> "$manifest_file" || runner_error "cannot append validation manifest"
  done
fi

aggregate_ended_us="$(timer_now_us)"
record_timing "aggregate total" "$aggregate_started_us" "$aggregate_ended_us"

echo
echo "COMMANDS EXECUTED"
for command_text in "${commands_executed[@]}"; do
  echo "- $command_text"
done

echo
echo "CHECK RESULTS"
for result in "${check_results[@]}"; do
  IFS='|' read -r status name command_text code <<< "$result"
  echo "- $status | $name | exit $code | $command_text"
done

echo
echo "TIMING RESULTS"
for timing in "${timing_results[@]}"; do
  IFS='|' read -r name duration_us <<< "$timing"
  echo "- $name | $(format_duration_us "$duration_us")"
done

echo
echo "FAILED PACKAGES"
if [ "${#failed_packages[@]}" -eq 0 ]; then
  echo "- none"
else
  for failure in "${failed_packages[@]}"; do
    IFS='|' read -r name command_text code <<< "$failure"
    echo "- $name | exit $code | $command_text"
  done
fi

echo
echo "OVERALL STATUS"
echo "$overall_status"

echo
echo "EXIT CODE"
echo "$exit_code"

exit "$exit_code"
