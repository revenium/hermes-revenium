#!/usr/bin/env bash
set -euo pipefail
# setup-guardrails.sh — single rule-creation entry point for the v1.3 guardrails-native
# budget enforcement. Three modes per D-02:
#   default  : --hard-limit N --period P [...] from CLI args; idempotent create.
#   --interactive : operator prompts; called by SKILL.md Setup Flow (plan 18-04).
#   --from-alert <id> --auto : cron migration; called by cron.sh first stage (plan 18-03).
# Idempotent via ruleIds-presence pre-check (D-07); flock-guarded via RULES_LOCK_FILE (D-07);
# --shadow-mode propagates to every create call (D-04).
# Bash 3.2 compatible (Mac Studio gate) — uses env-passing heredoc pattern (no bash 4.4+ operators).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common.sh"

ensure_path

# Phase 26 (D-01/D-03): resolve the --page capability once per script run and
# reuse the result at every gated list site below (the dedup lookup, the
# operator display, and the legacy-alert migration fetch). Probed against
# `budget-rules list` — the verb this script's own list sites use — rather
# than `enforcement-events list` (guardrail-check.sh's choice), so the probe
# matches the CLI surface this script actually calls. No disk cache, no new
# state path; costs one local process spawn, no HTTP.
PAGE_FLAG_SUPPORTED=false
if supports_flag "guardrails budget-rules list" "--page"; then
  PAGE_FLAG_SUPPORTED=true
fi
# `alerts budget list` is a different command surface from `guardrails
# budget-rules list`, so it gets its own probe. Deriving one verb's pagination
# support from another's makes correctness depend on unrelated parts of the CLI
# advertising and interpreting the flag identically in every version — the exact
# assumption this capability probe exists to avoid making.
ALERTS_PAGE_FLAG_SUPPORTED=false
if supports_flag "alerts budget list" "--page"; then
  ALERTS_PAGE_FLAG_SUPPORTED=true
fi

# Phase 26 (D-06/D-07): trapped per-process stderr capture, created once here
# at top level and reused by create_rule() below. create_rule() can run more
# than once per invocation (e.g. future multi-rule flows), and a `trap ... EXIT`
# registered inside a function replaces any prior EXIT registration — a
# per-call mktemp + per-call trap would leak every temp file but the last. One
# file, reused, is correct: each `2>` redirect truncates it, and mktemp's
# uniqueness means two concurrent setup runs cannot collide. common.sh's
# `mkdir -p "${STATE_DIR}"` has already run by this point, so the template's
# parent directory exists.
CLI_STDERR_TMP="$(mktemp "${CLI_STDERR_TMP_TEMPLATE}")"
trap 'rm -f "${CLI_STDERR_TMP}"' EXIT

# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------
usage() {
  cat <<'USAGE'
setup-guardrails.sh — create Revenium guardrails budget rules

MODES:
  Default mode (all args from CLI flags):
    setup-guardrails.sh --hard-limit 100 --period MONTHLY [--shadow-mode]

  Interactive mode (operator prompts; used by SKILL.md Setup Flow):
    setup-guardrails.sh --interactive [--shadow-mode]

  Migration mode (cron auto-migration from legacy alertId):
    setup-guardrails.sh --from-alert <alertId> --auto [--shadow-mode]

OPTIONS:
  --hard-limit <N>       Budget hard limit (numeric, e.g. 50.00). Required in default mode.
  --period <P>           Budget period: DAILY | WEEKLY | MONTHLY | QUARTERLY. Required in default mode.
  --shadow-mode          All created rules run in shadow mode (observe only, do not block).
  --organization-name <name>
                         Persist the ORGANIZATION dimension (a company/product,
                         e.g. tableforone) to config.json's organizationName. It
                         is threaded onto every completion, tool-event, and
                         jobs-create. This is NOT the agent — per-agent
                         attribution is REVENIUM_AGENT_NAME / --agent. Works in
                         both default and --interactive modes (flag skips the
                         interactive prompt).
  --filter <dim:op:val>  Scope the rule's evaluation to traffic matching this filter.
                         Repeatable. Dims: AGENT, MODEL, PROVIDER, ORGANIZATION,
                         CREDENTIAL, PRODUCT, SUBSCRIBER, TASK_TYPE. Ops: IS, IS_NOT.
                         Mutually exclusive with --filters-json.
  --filters-json <json>  Inline JSON filter expression (advanced; passed through verbatim).
                         Mutually exclusive with --filter.
  --interactive          Collect all args from operator prompts.
  --from-alert <id>      Source the limit and period from a legacy alertId.
  --auto                 Suppress interactive prompts (required with --from-alert).
  --help                 Show this usage block and exit.

DEFAULT FILTER SCOPING:
  When neither --filter nor --filters-json is supplied, freshly-created rules
  default-scope to `--filter AGENT:IS:${REVENIUM_AGENT_NAME:-Hermes}` so the
  rule evaluates against the meter completions this skill ships (which all
  carry --agent "${REVENIUM_AGENT_NAME:-Hermes}"). Override by passing one or
  more --filter args (e.g. --filter MODEL:IS:claude-3-opus) or by passing
  --filters-json with a full filter expression.

EXAMPLES:
  # Fresh install — default mode (rule scoped to AGENT:IS:Hermes):
  setup-guardrails.sh --hard-limit 100 --period MONTHLY

  # Fresh install — interactive mode:
  setup-guardrails.sh --interactive

  # Default mode with an explicit per-model filter (overrides AGENT default):
  setup-guardrails.sh --hard-limit 50 --period MONTHLY --filter MODEL:IS:claude-3-opus

  # Auto-migration from legacy alertId (called by cron.sh):
  setup-guardrails.sh --from-alert abc123 --auto
USAGE
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
MODE="default"
AUTO="false"
FROM_ALERT=""
HARD_LIMIT=""
PERIOD=""
SHADOW_MODE="false"
# BUG-2 follow-up: optional ORGANIZATION dimension (a company/product like
# "tableforone"), persisted to config.json as organizationName and threaded onto
# every completion / tool-event / jobs-create. This is the ORGANIZATION dimension,
# NOT the agent — per-agent attribution is REVENIUM_AGENT_NAME/--agent. Previously
# only the --interactive prompt could set it; this flag lets non-interactive / CI /
# fleet installs supply it too.
ORGANIZATION_NAME=""
# v1.3 hotfix (quick-task 260524-lpu): operator-overridable filter scoping for
# the created rule. FILTERS is a repeatable list of `dim:op:val` triples;
# FILTERS_JSON is a single inline JSON expression. They are mutually exclusive
# (enforced after the parse loop). When both are empty, create_rule defaults
# to `--filter AGENT:IS:${REVENIUM_AGENT_NAME}` (see create_rule helper).
FILTERS=()
FILTERS_JSON=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --interactive)
      MODE="interactive"
      shift
      ;;
    --from-alert)
      MODE="from-alert"
      FROM_ALERT="${2:-}"
      if [[ -z "${FROM_ALERT}" ]]; then
        error "--from-alert requires an alertId argument"; exit 2
      fi
      shift 2
      ;;
    --auto)
      AUTO="true"
      shift
      ;;
    --hard-limit)
      HARD_LIMIT="${2:-}"
      if [[ -z "${HARD_LIMIT}" ]]; then
        error "--hard-limit requires a value"; exit 2
      fi
      shift 2
      ;;
    --period)
      PERIOD="${2:-}"
      if [[ -z "${PERIOD}" ]]; then
        error "--period requires a value"; exit 2
      fi
      shift 2
      ;;
    --shadow-mode)
      SHADOW_MODE="true"
      shift
      ;;
    --organization-name)
      ORGANIZATION_NAME="${2:-}"
      if [[ -z "${ORGANIZATION_NAME}" ]]; then
        error "--organization-name requires a value"; exit 2
      fi
      shift 2
      ;;
    --organization-name=*)
      ORGANIZATION_NAME="${1#--organization-name=}"
      shift
      ;;
    --filter)
      if [[ -z "${2:-}" ]]; then
        error "--filter requires a dim:op:val argument"; exit 2
      fi
      FILTERS+=("$2")
      shift 2
      ;;
    --filters-json)
      if [[ -z "${2:-}" ]]; then
        error "--filters-json requires a JSON argument"; exit 2
      fi
      FILTERS_JSON="$2"
      shift 2
      ;;
    --help)
      usage
      exit 0
      ;;
    *)
      error "unknown flag: $1"
      exit 2
      ;;
  esac
done

# Mutex: --filter and --filters-json cannot both be set.
if [[ -n "${FILTERS_JSON}" && ${#FILTERS[@]} -gt 0 ]]; then
  error "--filter and --filters-json are mutually exclusive"
  exit 2
fi

# ---------------------------------------------------------------------------
# Mode resolution rules
# ---------------------------------------------------------------------------
if [[ "${MODE}" == "interactive" && "${AUTO}" == "true" ]]; then
  error "--interactive and --auto are mutually exclusive"
  exit 2
fi

if [[ "${MODE}" == "from-alert" && "${AUTO}" != "true" ]]; then
  error "--from-alert requires --auto"
  exit 2
fi

if [[ "${MODE}" == "default" ]]; then
  if [[ -z "${HARD_LIMIT}" || -z "${PERIOD}" ]]; then
    error "default mode requires --hard-limit and --period"
    exit 2
  fi
fi

# ---------------------------------------------------------------------------
# Capability precheck (fail-open — mirrors hermes-report.sh:13-32)
# ---------------------------------------------------------------------------
if ! has_guardrails_cli; then
  if [[ "${AUTO}" == "true" ]]; then
    warn "revenium guardrails subcommands not available — skipping setup-guardrails."
    exit 0
  else
    echo "The revenium CLI does not support guardrails budget-rules commands."
    echo "Upgrade with: brew upgrade revenium/tap/revenium"
    exit 0
  fi
fi

# ---------------------------------------------------------------------------
# teamId precheck (quick-260605)
# ---------------------------------------------------------------------------
# guardrails budget-rules create — like jobs create — requires a teamId. Without
# one the API returns HTTP 400 and rule creation fails opaquely. Fail loudly here
# so the operator fixes the config before we attempt (and partially apply) rules.
# Auto mode warns + exits 0 to preserve the fail-open automation contract above.
if [[ -z "$(resolve_team_id)" ]]; then
  if [[ "${AUTO}" == "true" ]]; then
    warn "teamId not configured — skipping setup-guardrails (run 'revenium config set team-id <id>')."
    exit 0
  else
    echo "No Revenium Team ID is configured. Budget-rule creation requires it."
    echo "Set it with: revenium config set team-id <TEAM_ID>   (then re-run /revenium)"
    exit 2
  fi
fi

# ---------------------------------------------------------------------------
# Helpers: read_config_field (shared helper, with list branch)
# ---------------------------------------------------------------------------
read_config_field() {
  CONFIG_FILE="${CONFIG_FILE}" KEY="$1" python3 - <<'PY'
import json, os
val = json.load(open(os.environ['CONFIG_FILE'])).get(os.environ['KEY'], '')
if isinstance(val, list):
    print('nonempty' if val else '')
elif isinstance(val, bool):
    print('true' if val else 'false')
else:
    print(val if val is not None else '')
PY
}

# ---------------------------------------------------------------------------
# Helpers: input validation
# ---------------------------------------------------------------------------
validate_hard_limit() {
  [[ "$1" =~ ^[0-9]+(\.[0-9]+)?$ ]]
}

validate_period() {
  case "$1" in DAILY|WEEKLY|MONTHLY|QUARTERLY) return 0 ;; *) return 1 ;; esac
}

# A cancel and a finished setup both exit 0 and existing callers depend on those
# exit codes, so a caller that must tell them apart passes a file to write into.
record_setup_outcome() {
  [[ -n "${REVENIUM_SETUP_OUTCOME_FILE:-}" ]] || return 0
  printf '%s' "$1" > "${REVENIUM_SETUP_OUTCOME_FILE}" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# Config.json existence check (mode-agnostic)
# ---------------------------------------------------------------------------
# --auto (cron) keeps its fail-open posture: a missing config.json on the
# cron path means "no install yet" — exit 0 so cron doesn't email errors.
# Interactive / default modes self-bootstrap: create STATE_DIR + seed an
# empty config.json so the operator can run setup-guardrails.sh on a
# fresh host without manually preparing state first (closes SC-1 fresh-
# host gap; supersedes Pitfall 6's exit-1 guard for power-user invocations).
if [[ ! -f "${CONFIG_FILE}" ]]; then
  if [[ "${AUTO}" == "true" ]]; then
    warn "no config.json — skipping migration; run /revenium setup"
    exit 0
  else
    info "no config.json at ${CONFIG_FILE} — bootstrapping fresh state"
    mkdir -p "${STATE_DIR}" || { error "could not create ${STATE_DIR}"; exit 1; }
    printf '{}\n' > "${CONFIG_FILE}" || { error "could not seed ${CONFIG_FILE}"; exit 1; }
  fi
fi

# ---------------------------------------------------------------------------
# Three-state pre-check (D-07 idempotency + Pitfall 6)
# ---------------------------------------------------------------------------
RULE_IDS=$(read_config_field ruleIds)
EXISTING_ALERT_ID=$(read_config_field alertId)

if [[ "${MODE}" == "from-alert" && "${AUTO}" == "true" ]]; then
  if [[ "${RULE_IDS}" == "nonempty" ]]; then
    # ruleIds already populated — this is the post-migration no-op path
    exit 0
  fi
  if [[ -z "${EXISTING_ALERT_ID}" ]]; then
    warn "no alertId and no ruleIds — run /revenium setup"
    exit 0
  fi
elif [[ "${MODE}" == "default" ]]; then
  if [[ "${RULE_IDS}" == "nonempty" ]]; then
    error "ruleIds already populated; refusing to create duplicate. Use --interactive to update/recreate."
    exit 1
  fi
fi
# For interactive mode, re-run gate is handled in run_interactive() after flock acquisition.

# ---------------------------------------------------------------------------
# Acquire RULES_LOCK_FILE flock (D-07 — guards pre-check-and-create window)
# Mirrors cron.sh:19-29 exactly.
# ---------------------------------------------------------------------------
exec 9>"${RULES_LOCK_FILE}"
if ! python3 - <<'PY'
import fcntl, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except (OSError, BlockingIOError):
    sys.exit(11)
PY
then
  warn "rules.lock held by concurrent setup-guardrails — skipping this run"
  exit 0
fi

# Re-check ruleIds after flock (TOCTOU defense).
# Interactive mode is exempt: run_interactive() has its own re-run gate
# (offers [r]ecreate / [c]ancel), so a populated config must fall through to it
# rather than exiting here. This re-check only guards the non-interactive paths
# that create rules unconditionally.
RULE_IDS=$(read_config_field ruleIds)
if [[ "${MODE}" != "interactive" && "${RULE_IDS}" == "nonempty" ]]; then
  info "ruleIds populated by concurrent process — exiting cleanly"
  exit 0
fi

# ---------------------------------------------------------------------------
# Helper: create_rule RULE_NAME HARD_LIMIT WARN_THRESHOLD PERIOD
# The single call site for rule creation in this codebase (D-01).
# Sets RULE_ID (stdout) and RULE_EXIT (global) on return.
# ---------------------------------------------------------------------------
RULE_EXIT=0
RULE_ID=""
RULE_REUSED=false

create_rule() {
  local rule_name="$1"
  local hard_limit="$2"
  local warn_threshold="$3"
  local period="$4"

  # ---------------------------------------------------------------------------
  # Dedup branch (ported from the sibling skill's idempotent-budget-rules change):
  # adopt an existing same-scope rule instead of creating a duplicate. This is
  # what makes re-running setup — or running setup on several hosts that share a
  # Revenium tenant, or the cron --from-alert migration — idempotent against the
  # platform rather than just against local config.json. find_existing_rules is
  # fail-open, so a CLI/JSON error yields no matches and we fall straight through
  # to a normal create (today's behavior preserved on any error).
  # ---------------------------------------------------------------------------
  local existing_ids_raw
  existing_ids_raw=$(find_existing_rules "${period}") || existing_ids_raw=""

  # Count non-empty lines in the id list (bash 3.2 safe; no arrays).
  local existing_count=0
  local _line
  while IFS= read -r _line; do
    [[ -n "${_line}" ]] && existing_count=$((existing_count + 1))
  done <<EOF
${existing_ids_raw}
EOF

  if [[ "${existing_count}" -eq 1 ]]; then
    # Single match — adopt, best-effort rename to the desired (label-bearing)
    # name, skip create.
    local existing_id
    existing_id=$(printf '%s' "${existing_ids_raw}" | tr -d '[:space:]')
    RULE_ID="${existing_id}"
    RULE_EXIT=0
    RULE_REUSED=true
    local _get_json log_existing_name
    _get_json=$(revenium guardrails budget-rules get "${RULE_ID}" --output json 2>/dev/null) || _get_json=""
    log_existing_name=$(GET_JSON="${_get_json}" python3 - <<'PY'
import json, os
try:
    d = json.loads(os.environ.get('GET_JSON', ''))
    print((d.get('name') or '')[:64])
except Exception:
    print('')
PY
    ) || log_existing_name=""
    info "Reusing existing budget rule ${RULE_ID} (${log_existing_name:0:64}) — skipping duplicate creation"
    if [[ -n "${log_existing_name}" && "${log_existing_name}" != "${rule_name}" ]]; then
      revenium guardrails budget-rules update "${RULE_ID}" --name "${rule_name}" >/dev/null 2>&1 \
        || warn "Could not rename rule ${RULE_ID} — non-critical"
    fi
    return
  elif [[ "${existing_count}" -gt 1 ]]; then
    # Multiple matches — warn, print manual delete commands (NO auto-delete: a
    # shared tenant may host other hosts' rules), adopt first, skip create.
    echo "WARNING: Found ${existing_count} existing same-scope budget rules — they all meter the same spend."
    echo "To clean up duplicates, run the following delete commands (no auto-delete; a shared tenant may host other hosts' rules):"
    local first_id=""
    while IFS= read -r _line; do
      _line=$(printf '%s' "${_line}" | tr -d '[:space:]')
      [[ -z "${_line}" ]] && continue
      echo "  revenium guardrails budget-rules delete ${_line} --yes"
      warn "  revenium guardrails budget-rules delete ${_line} --yes"
      if [[ -z "${first_id}" ]]; then
        first_id="${_line}"
      fi
    done <<EOF
${existing_ids_raw}
EOF
    RULE_ID="${first_id}"
    RULE_EXIT=0
    RULE_REUSED=true
    info "Adopting first existing rule ${RULE_ID} — skipping duplicate creation"
    return
  fi
  # Zero matches → fall through to create as normal.

  local cmd
  cmd=(revenium guardrails budget-rules create
    --output json
    --name "${rule_name}"
    --description ""
    --metric-type TOTAL_COST
    --window-type "${period}"
    --action BLOCK
    --warn-threshold "${warn_threshold}"
    --hard-limit "${hard_limit}"
  )

  # v1.3 hotfix (quick-task 260524-lpu): default-scope created rules to the
  # current install's agent name so the rule actually evaluates against the
  # meter completions we ship (which all carry --agent "${REVENIUM_AGENT_NAME}").
  # The filter alone narrows the rule to agent=Hermes events, so all matching
  # spend lands in one bucket keyed on the agent name (no dependency on
  # org/subscription resolution). No --group-by: the API refuses any grouping
  # on a BLOCK rule with HTTP 400, and CLI 1.10.0 made the flag optional for
  # that reason (revenium-cli#19). Rules created before that carry groupBy
  # AGENT, which with this filter covers the same spend.
  # ORGANIZATION grouping was the original default but produced currentValue: 0
  # on tenants whose orgs have no subscriptions (events fall through to the
  # auto-discovery UNCLASSIFIED subscription). Operator can override the
  # filter via --filter (one or more) or --filters-json.
  if [[ -n "${FILTERS_JSON}" ]]; then
    cmd+=(--filters-json "${FILTERS_JSON}")
  elif [[ ${#FILTERS[@]} -gt 0 ]]; then
    local f
    for f in "${FILTERS[@]}"; do
      cmd+=(--filter "${f}")
    done
  else
    cmd+=(--filter "AGENT:IS:${REVENIUM_AGENT_NAME}")
  fi

  if [[ "${SHADOW_MODE}" == "true" ]]; then
    cmd+=(--shadow-mode)
  fi

  # Phase 26 (D-07/STDERR-01): stdout and stderr are captured separately so
  # rule_json (JSON-parsed below on the success path) can never be poisoned by
  # a CLI note on stderr. On failure, the truncated diagnostic is rebuilt from
  # BOTH streams concatenated so no diagnostic text is lost to the split — this
  # is what preserves the existing truncated-error UX. CLI_STDERR_TMP is the
  # single per-process trapped temp file created once at top level.
  local rule_json rule_stderr
  rule_json=$("${cmd[@]}" 2>"${CLI_STDERR_TMP}") && RULE_EXIT=0 || RULE_EXIT=$?
  rule_stderr="$(cat "${CLI_STDERR_TMP}" 2>/dev/null || true)"

  if [[ "${RULE_EXIT}" -ne 0 ]]; then
    local truncated_err
    # T-18-LOG-INJECT convention: cap at 200 chars before embedding in error().
    truncated_err="$(printf '%s%s' "${rule_json}" "${rule_stderr}" | head -c 200)"
    # A CLI older than 1.10.0 refuses to run without --group-by, and the API
    # refuses the rule if we send it, so the only fix is a newer CLI. Say so
    # instead of leaving the operator to decode a cobra flag error.
    if printf '%s%s' "${rule_json}" "${rule_stderr}" | grep -q 'required flag.*group-by'; then
      error "rule creation needs revenium CLI 1.10.0 or newer (this CLI requires --group-by, which the API rejects on a blocking rule). Upgrade with: brew upgrade revenium"
      RULE_ID=""
      return
    fi
    error "rule creation failed (exit ${RULE_EXIT}): ${truncated_err}"
    RULE_ID=""
    return
  fi

  RULE_ID=$(RULE_JSON="${rule_json}" python3 - <<'PY'
import json, os, sys
try:
    d = json.loads(os.environ['RULE_JSON'])
    print(d['id'])
except Exception:
    pass
PY
  )

  info "Created rule ${RULE_ID} for ${rule_name} (warn=${warn_threshold} hard=${hard_limit} period=${period})"
}

# ---------------------------------------------------------------------------
# Helper: write_rule_ids_to_config RULE_IDS_JSON [ORG_NAME]
# Atomic write via temp-then-rename. Preserves alertId and all other fields.
# Optional 2nd arg persists organizationName (BUG-2 follow-up: non-interactive
# ORGANIZATION dimension). Empty/omitted leaves any existing organizationName
# untouched.
# ---------------------------------------------------------------------------
write_rule_ids_to_config() {
  local rule_ids_json="$1"
  local org_name="${2:-}"
  CONFIG_FILE="${CONFIG_FILE}" NEW_RULE_IDS_JSON="${rule_ids_json}" \
  ORG_NAME="${org_name}" python3 - <<'PY'
import json, os, tempfile
from pathlib import Path

config_path = Path(os.environ['CONFIG_FILE'])
new_rule_ids = json.loads(os.environ['NEW_RULE_IDS_JSON'])
org_name = os.environ.get('ORG_NAME', '')

try:
    config = json.loads(config_path.read_text())
except Exception:
    config = {}

config['ruleIds'] = new_rule_ids
if org_name:
    config['organizationName'] = org_name
# SETUP-03: never write or strip alertId here. D-09 says leave the legacy
# alertId orphan in place; operator removes it manually in Revenium UI.

tmp_dir = config_path.parent
with tempfile.NamedTemporaryFile('w', dir=tmp_dir, delete=False, suffix='.tmp') as tmp:
    json.dump(config, tmp, indent=2)
    tmp.write('\n')
    tmp.flush()
    os.fsync(tmp.fileno())
    tmp_name = tmp.name

os.rename(tmp_name, str(config_path))
PY
}

# ---------------------------------------------------------------------------
# Helper: write_rule_ids_and_config RULE_IDS_JSON ORG_NAME AUTONOMOUS NOTIFY_CH NOTIFY_TGT
# Extended write-back that also persists org/autonomous/notify fields (--interactive mode).
# ---------------------------------------------------------------------------
write_rule_ids_and_config() {
  local rule_ids_json="$1"
  local org_name="${2:-}"
  local autonomous="${3:-}"
  local notify_channel="${4:-}"
  local notify_target="${5:-}"
  CONFIG_FILE="${CONFIG_FILE}" \
  NEW_RULE_IDS_JSON="${rule_ids_json}" \
  ORG_NAME="${org_name}" \
  AUTONOMOUS="${autonomous}" \
  NOTIFY_CHANNEL="${notify_channel}" \
  NOTIFY_TARGET="${notify_target}" \
  python3 - <<'PY'
import json, os, tempfile
from pathlib import Path

config_path = Path(os.environ['CONFIG_FILE'])
new_rule_ids = json.loads(os.environ['NEW_RULE_IDS_JSON'])
org_name = os.environ.get('ORG_NAME', '')
autonomous = os.environ.get('AUTONOMOUS', '')
notify_channel = os.environ.get('NOTIFY_CHANNEL', '')
notify_target = os.environ.get('NOTIFY_TARGET', '')

try:
    config = json.loads(config_path.read_text())
except Exception:
    config = {}

config['ruleIds'] = new_rule_ids

if org_name:
    config['organizationName'] = org_name
if autonomous in ('true', 'false'):
    config['autonomousMode'] = (autonomous == 'true')
if notify_channel:
    config['notifyChannel'] = notify_channel
if notify_target:
    config['notifyTarget'] = notify_target
# Never write or strip alertId (SETUP-03 + D-09).

tmp_dir = config_path.parent
with tempfile.NamedTemporaryFile('w', dir=tmp_dir, delete=False, suffix='.tmp') as tmp:
    json.dump(config, tmp, indent=2)
    tmp.write('\n')
    tmp.flush()
    os.fsync(tmp.fileno())
    tmp_name = tmp.name

os.rename(tmp_name, str(config_path))
PY
}

# ---------------------------------------------------------------------------
# Helper: migration_notify_once ERROR_CLASS MSG
# D-10: send at most one notification per error class. Hash-gated via MIGRATION_NOTIFY_FILE.
# ---------------------------------------------------------------------------
migration_notify_once() {
  local error_class="$1"
  local msg="$2"
  local new_hash prev_hash=""
  new_hash=$(ERROR_CLASS="${error_class}" python3 - <<'PY'
import hashlib, os
print(hashlib.sha256(os.environ['ERROR_CLASS'].encode()).hexdigest()[:16])
PY
  )
  if [[ -f "${MIGRATION_NOTIFY_FILE}" ]]; then
    prev_hash=$(cat "${MIGRATION_NOTIFY_FILE}" 2>/dev/null || true)
  fi
  if [[ "${new_hash}" != "${prev_hash}" ]]; then
    local notify_channel notify_target
    notify_channel=$(read_config_field notifyChannel)
    notify_target=$(read_config_field notifyTarget)
    if [[ -n "${notify_channel}" && -n "${notify_target}" ]] && command -v hermes >/dev/null 2>&1; then
      if send_operator_notice "${notify_channel}" "${notify_target}" "${msg}"; then
        info "Migration failure notification sent (class=${error_class})"
      else
        warn "Failed to send migration notification (class=${error_class})"
      fi
    else
      warn "Migration failure notification not sent (channel/target missing or hermes CLI unavailable) — class=${error_class}"
    fi
    echo "${new_hash}" > "${MIGRATION_NOTIFY_FILE}"
  fi
}

# Reset gate after a successful migration so next failure can re-notify.
migration_notify_reset() {
  rm -f "${MIGRATION_NOTIFY_FILE}"
}

# ---------------------------------------------------------------------------
# Helper: compute warn threshold = 80% of hard limit (env-passing, bash 3.2)
# ---------------------------------------------------------------------------
compute_warn_threshold() {
  local hard_limit="$1"
  HARD_LIMIT_ENV="${hard_limit}" python3 - <<'PY'
import os
hard = float(os.environ['HARD_LIMIT_ENV'])
warn = hard * 0.8
# Print with up to 2 decimal places, strip trailing zeros
result = f"{warn:.2f}".rstrip('0').rstrip('.')
print(result if result else '0')
PY
}

# Helper: title-case a period string (MONTHLY -> Monthly, etc.)
period_titled() {
  local period="$1"
  case "${period}" in
    DAILY) echo "Daily" ;;
    WEEKLY) echo "Weekly" ;;
    MONTHLY) echo "Monthly" ;;
    QUARTERLY) echo "Quarterly" ;;
    *) echo "${period}" ;;
  esac
}

# ---------------------------------------------------------------------------
# Helper: short_host / budget_label (ported from the sibling skill's
# idempotent-rules change). budget_label returns the deployment label that disambiguates rule
# names when several hosts share one Revenium tenant: REVENIUM_BUDGET_LABEL if
# set, otherwise a short hostname (hostname -s -> uname -n -> $HOSTNAME ->
# "unknown"). Bash 3.2 safe; no herestrings. The `cmd && [[ -n ]] && { ...; }`
# chains are &&-lists, so a failing probe does not trip `set -e` — it falls
# through to the next candidate.
# ---------------------------------------------------------------------------
short_host() {
  local h
  h=$(hostname -s 2>/dev/null) && [[ -n "${h}" ]] && { printf '%s' "${h}"; return; }
  h=$(uname -n 2>/dev/null) && [[ -n "${h}" ]] && { printf '%s' "${h}"; return; }
  [[ -n "${HOSTNAME:-}" ]] && { printf '%s' "${HOSTNAME}"; return; }
  printf 'unknown'
}

# The rule NAME is the only stable join key guardrail-check.sh has between the
# enforcement-rules payload (integer ids) and budget-rules list (string hashes),
# so two rules sharing a name are not cosmetic — they collapse onto one id and a
# profile ends up reporting another profile's spend under its own ruleId.
# The host alone is not unique on a multi-profile machine: every profile minted
# "Hermes Daily Budget — <host>". Qualify with the agent whenever this install
# is scoped to one, which is exactly what makes the names distinct per profile
# (REVENIUM_AGENT_NAME is Hermes-<profile> for a profile install).
budget_label() {
  if [[ -n "${REVENIUM_BUDGET_LABEL:-}" ]]; then
    printf '%s' "${REVENIUM_BUDGET_LABEL}"
    return
  fi
  local host agent
  host="$(short_host)"
  agent="${REVENIUM_AGENT_NAME:-}"
  # Bare "Hermes" is the default-profile identity and adds nothing to the host
  # name; keep those names byte-identical to what pre-existing installs already
  # created, so a re-run adopts the existing rule instead of minting a twin.
  if [[ -n "${agent}" && "${agent}" != "Hermes" ]]; then
    printf '%s/%s' "${host}" "${agent}"
  else
    printf '%s' "${host}"
  fi
}

# ---------------------------------------------------------------------------
# Helper: find_existing_rules PERIOD
# Queries Revenium for budget rules whose scope (filter set + windowType/period
# + groupBy) matches the rule create_rule WOULD create on this run, and prints
# the matching rule ids (one per line). Group-by is always AGENT for this skill.
# The desired filter set mirrors create_rule's own branching EXACTLY:
#   --filters-json  -> opaque inline expression; skip dedup (fail-open to create)
#   --filter list   -> the operator-supplied dim:op:val triples
#   neither set     -> the default AGENT:IS:${REVENIUM_AGENT_NAME}
# Fail-open: a non-zero list call OR non-JSON stdout yields no output, so the
# caller proceeds to create as normal (preserves today's behavior on any error).
# Bash 3.2 safe; env-passing heredoc, no herestrings, no associative arrays.
# ---------------------------------------------------------------------------
find_existing_rules() {
  local desired_period="$1"
  local desired_group_by="AGENT"

  # --filters-json is an opaque inline expression we cannot reliably normalize
  # against the API's structured filter list — skip dedup (fail-open to create).
  if [[ -n "${FILTERS_JSON}" ]]; then
    return 0
  fi

  # Build the desired filter set (newline-separated dim:op:val), mirroring the
  # exact branching create_rule uses to construct its --filter args.
  local desired_filters_nl=""
  if [[ ${#FILTERS[@]} -gt 0 ]]; then
    local f
    for f in "${FILTERS[@]}"; do
      desired_filters_nl="${desired_filters_nl}${f}"$'\n'
    done
  else
    desired_filters_nl="AGENT:IS:${REVENIUM_AGENT_NAME}"$'\n'
  fi

  # wants-all-pages: a rule missing from this list is not seen as a duplicate,
  # so a re-run creates a second rule the operator already has. Batch size
  # comes from REVENIUM_PAGE_BATCH_SIZE (common.sh). Assumption, not fact
  # (RESEARCH.md A1, unverified until Phase 30): omitting --page is what
  # triggers v1.3.0's all-pages aggregation.
  local list_cmd
  list_cmd=(revenium guardrails budget-rules list --output json)
  if [[ "${PAGE_FLAG_SUPPORTED}" == "true" ]]; then
    list_cmd+=(--page-size "${REVENIUM_PAGE_BATCH_SIZE}")
  fi
  local list_json
  list_json=$("${list_cmd[@]}" 2>/dev/null) || list_json=""

  LIST_JSON="${list_json}" \
  DESIRED_PERIOD="${desired_period}" \
  DESIRED_GROUP_BY="${desired_group_by}" \
  DESIRED_FILTERS_NL="${desired_filters_nl}" \
  python3 - <<'PY'
import json, os, sys

def normalize_filter(s):
    """Normalize a DIM:OP:VALUE string: uppercase DIM and OP, preserve VALUE case."""
    parts = s.split(':', 2)
    if len(parts) == 3:
        return '{}:{}:{}'.format(parts[0].upper(), parts[1].upper(), parts[2])
    return s.upper()

def make_filter_set(filters):
    """Normalize a list of {dimension,operator,value} dicts to a frozenset of 'DIM:OP:VAL' strings."""
    result = set()
    for f in filters:
        d = str(f.get('dimension', '')).upper()
        o = str(f.get('operator', '')).upper()
        v = str(f.get('value', ''))   # preserve value case
        result.add('{}:{}:{}'.format(d, o, v))
    return frozenset(result)

list_json = os.environ.get('LIST_JSON', '')
desired_period = os.environ.get('DESIRED_PERIOD', '').upper()
desired_group_by = os.environ.get('DESIRED_GROUP_BY', 'AGENT').upper()

desired_filters = set()
for line in os.environ.get('DESIRED_FILTERS_NL', '').splitlines():
    line = line.strip()
    if line:
        desired_filters.add(normalize_filter(line))
desired_filter_set = frozenset(desired_filters)

try:
    rules = json.loads(list_json)
    if not isinstance(rules, list):
        raise ValueError("not a list")
except Exception:
    # Fail-open: non-JSON or error -> no output
    sys.exit(0)

for rule in rules:
    try:
        # Compare filters (order-insensitive normalized set)
        if make_filter_set(rule.get('filters', [])) != desired_filter_set:
            continue
        # Compare window type / period (field name varies: windowType or period)
        rule_period = (rule.get('windowType') or rule.get('period') or '').upper()
        if rule_period != desired_period:
            continue
        # Ungrouped (what create_rule makes now) and AGENT-grouped (what it
        # made before the API refused grouping on BLOCK rules) cover the same
        # filtered spend, so either one is the rule a re-run would duplicate.
        rule_group_by = str(rule.get('groupBy') or 'AGENT').upper()
        if rule_group_by != desired_group_by:
            continue
        print(rule['id'])
    except Exception:
        continue
PY
}

# ---------------------------------------------------------------------------
# Mode A: run_default — all args from CLI flags
# ---------------------------------------------------------------------------
run_default() {
  # Validate args (mode resolution already confirmed they're present)
  if ! validate_hard_limit "${HARD_LIMIT}"; then
    error "--hard-limit '${HARD_LIMIT}' must be a positive number"
    exit 2
  fi
  if ! validate_period "${PERIOD}"; then
    error "--period '${PERIOD}' must be DAILY, WEEKLY, MONTHLY, or QUARTERLY"
    exit 2
  fi

  local warn_threshold
  warn_threshold=$(compute_warn_threshold "${HARD_LIMIT}")

  local period_title
  period_title=$(period_titled "${PERIOD}")
  local _label
  _label=$(budget_label)
  local rule_name="Hermes ${period_title} Budget — ${_label}"

  create_rule "${rule_name}" "${HARD_LIMIT}" "${warn_threshold}" "${PERIOD}"

  if [[ "${RULE_EXIT}" -ne 0 || -z "${RULE_ID}" ]]; then
    migration_notify_once "default_create_failed" "Revenium rule creation failed for ${rule_name}. Check ${LOG_FILE} for details."
    exit 1
  fi

  # BUG-2 follow-up: warn if the org value looks like an agent name, then persist
  # organizationName alongside ruleIds when the flag was supplied.
  warn_if_org_looks_like_agent "${ORGANIZATION_NAME}"
  local new_rule_ids_json
  new_rule_ids_json="[\"${RULE_ID}\"]"
  write_rule_ids_to_config "${new_rule_ids_json}" "${ORGANIZATION_NAME}"

  info "config.json now contains ruleIds=[${RULE_ID}]"
  migration_notify_reset
  if [[ "${RULE_REUSED}" == "true" ]]; then
    echo "Reusing existing rule ${RULE_ID}. config.json updated."
  else
    echo "Created rule ${RULE_ID}. config.json updated."
  fi
  record_setup_outcome completed
}

# ---------------------------------------------------------------------------
# Mode B: run_interactive — operator prompts (used by SKILL.md Setup Flow)
# ---------------------------------------------------------------------------
run_interactive() {
  echo ""
  echo "Setting up Revenium guardrails budget rules..."
  echo ""

  # Re-run gate (SETUP-05 + D-15): if ruleIds already populated, offer [r]ecreate / [c]ancel
  if [[ "${RULE_IDS}" == "nonempty" ]]; then
    echo "Existing budget rules found:"

    # List current rules from Revenium and display them
    # wants-all-pages: a truncated list misleads the operator at the
    # recreate/cancel prompt, where the displayed set is the basis for the
    # decision. Batch size from REVENIUM_PAGE_BATCH_SIZE (common.sh).
    # Assumption, not fact (RESEARCH.md A1, unverified until Phase 30):
    # omitting --page is what triggers v1.3.0's all-pages aggregation.
    local list_cmd
    list_cmd=(revenium guardrails budget-rules list --output json)
    if [[ "${PAGE_FLAG_SUPPORTED}" == "true" ]]; then
      list_cmd+=(--page-size "${REVENIUM_PAGE_BATCH_SIZE}")
    fi
    local rules_json
    rules_json=$("${list_cmd[@]}" 2>/dev/null) || rules_json="[]"

    # Read current ruleIds from config.json and display matching rules
    CONFIG_FILE="${CONFIG_FILE}" RULES_JSON="${rules_json}" python3 - <<'PY'
import json, os
config = json.loads(open(os.environ['CONFIG_FILE']).read())
rule_ids = config.get('ruleIds', [])
try:
    rules = json.loads(os.environ['RULES_JSON'])
except Exception:
    rules = []
rules_by_id = {r['id']: r for r in rules}
for rid in rule_ids:
    r = rules_by_id.get(rid)
    if r:
        print(f"  {rid}  {r.get('name', '?')}  hard={r.get('hardLimit', '?')}  warn={r.get('warnThreshold', '?')}  window={r.get('windowType', '?')}")
    else:
        print(f"  {rid}  (not found in Revenium)")
PY

    echo ""
    echo "Note: hard-limit cannot be updated in place; choose [r] to delete and recreate."

    local rerun_action=""
    local attempt=0
    while [[ ${attempt} -lt 3 ]]; do
      read -r -p "Action? [r]ecreate / [c]ancel: " rerun_action
      case "${rerun_action}" in
        r|recreate)
          # Delete all existing rules then fall through to fresh-install path
          local cur_rule_ids_raw
          cur_rule_ids_raw=$(CONFIG_FILE="${CONFIG_FILE}" python3 - <<'PY'
import json, os
config = json.loads(open(os.environ['CONFIG_FILE']).read())
for rid in config.get('ruleIds', []):
    print(rid)
PY
          )
          while IFS= read -r rid; do
            if [[ -n "${rid}" ]]; then
              revenium guardrails budget-rules delete "${rid}" --yes >/dev/null 2>&1 || true
              info "Deleted existing rule ${rid}"
            fi
          done <<< "${cur_rule_ids_raw}"
          RULE_IDS=""
          break
          ;;
        c|cancel|"")
          echo "Cancelled."
          record_setup_outcome cancelled
          exit 0
          ;;
        *)
          echo "Invalid choice. Please enter r or c."
          attempt=$((attempt + 1))
          ;;
      esac
    done

    if [[ ${attempt} -ge 3 ]]; then
      error "Too many invalid responses."
      exit 1
    fi
  fi

  # Operator prompts — fresh-install path
  local hard_limit="" period="" org_name="" autonomous="" notify_channel="" notify_target=""

  # Prompt for hard limit
  local hl_attempt=0
  while [[ ${hl_attempt} -lt 3 ]]; do
    read -r -p "Budget hard limit (numeric, e.g. 50.00): " hard_limit
    if validate_hard_limit "${hard_limit}"; then
      break
    fi
    echo "Invalid input. Must be a positive number (e.g. 50 or 100.00)."
    hl_attempt=$((hl_attempt + 1))
  done
  if ! validate_hard_limit "${hard_limit}"; then
    error "Too many invalid inputs for hard-limit."
    exit 1
  fi

  # Prompt for period
  local period_attempt=0
  while [[ ${period_attempt} -lt 3 ]]; do
    read -r -p "Budget period (DAILY/WEEKLY/MONTHLY/QUARTERLY): " period
    if validate_period "${period}"; then
      break
    fi
    echo "Invalid period. Must be DAILY, WEEKLY, MONTHLY, or QUARTERLY."
    period_attempt=$((period_attempt + 1))
  done
  if ! validate_period "${period}"; then
    error "Too many invalid inputs for period."
    exit 1
  fi

  # Optional org name — honor a --organization-name flag if supplied, else prompt.
  if [[ -n "${ORGANIZATION_NAME}" ]]; then
    org_name="${ORGANIZATION_NAME}"
    echo "Organization name: ${org_name} (from --organization-name)"
  else
    read -r -p "Organization name (optional, press Enter to skip): " org_name || org_name=""
  fi
  warn_if_org_looks_like_agent "${org_name}"

  # Autonomous mode
  local auto_response=""
  read -r -p "Run autonomously (budget halt enforced + notifications fire)? (yes/no, default no): " auto_response || auto_response=""
  case "${auto_response}" in
    yes|y|YES|Y)
      autonomous="true"
      read -r -p "Notify channel (e.g. slack, discord): " notify_channel || notify_channel=""
      read -r -p "Notify target (e.g. channel:C123, @username): " notify_target || notify_target=""
      ;;
    *)
      autonomous="false"
      ;;
  esac

  local warn_threshold
  warn_threshold=$(compute_warn_threshold "${hard_limit}")

  local period_title
  period_title=$(period_titled "${period}")
  local _label
  _label=$(budget_label)
  local base_rule_name="Hermes ${period_title} Budget — ${_label}"

  # Create base rule
  create_rule "${base_rule_name}" "${hard_limit}" "${warn_threshold}" "${period}"

  if [[ "${RULE_EXIT}" -ne 0 || -z "${RULE_ID}" ]]; then
    error "Failed to create base budget rule."
    exit 1
  fi

  local base_rule_id="${RULE_ID}"
  local rule_ids_list="${base_rule_id}"

  # quick-260606: the interactive per-task-type budget-rule picker was removed.
  # The base rule above (group-by AGENT, no task-type filter) already enforces
  # ALL spend across every task type, so a single rule covers everything — no
  # per-task selection prompt, no per-task rules. Set per-task limits later via
  # `setup-guardrails.sh --hard-limit N --period P --filter TASK_TYPE:IS:<label>`
  # if finer-grained enforcement is ever wanted.

  # Build JSON array from newline-separated rule IDs
  local new_rule_ids_json
  new_rule_ids_json=$(RULE_IDS_NL="${rule_ids_list}" python3 - <<'PY'
import json, os
lines = [x.strip() for x in os.environ['RULE_IDS_NL'].strip().split('\n') if x.strip()]
print(json.dumps(lines))
PY
  )

  write_rule_ids_and_config "${new_rule_ids_json}" "${org_name}" "${autonomous}" "${notify_channel}" "${notify_target}"

  migration_notify_reset

  local rule_count
  rule_count=$(python3 -c "import json,sys; print(len(json.load(sys.stdin)))" <<< "${new_rule_ids_json}" 2>/dev/null || echo "?")
  echo "Created ${rule_count} rule(s). config.json updated. ruleIds=${new_rule_ids_json}"
  record_setup_outcome completed
}

# ---------------------------------------------------------------------------
# Mode C: run_migration — cron auto-migration from legacy alertId (--from-alert --auto)
# ---------------------------------------------------------------------------
run_migration() {
  # D-11: operator-controllable shadow-mode override via cron env
  if [[ "${REVENIUM_MIGRATE_SHADOW_MODE:-false}" == "true" ]]; then
    SHADOW_MODE="true"
  fi

  # Cross-check: --from-alert value must match stored alertId
  if [[ "${FROM_ALERT}" != "${EXISTING_ALERT_ID}" ]]; then
    error "alertId mismatch: --from-alert=${FROM_ALERT} vs config.json alertId=${EXISTING_ALERT_ID}"
    exit 1
  fi

  # Fetch alert list (Pitfall 1: must use list, not get — list has cumulativePeriod + name)
  # wants-all-pages: a legacy alert missing from this list aborts migration
  # with a "deleted upstream" error for an alert that still exists. Batch
  # size from REVENIUM_PAGE_BATCH_SIZE (common.sh). Assumption, not fact
  # (RESEARCH.md A1, unverified until Phase 30): omitting --page is what
  # triggers v1.3.0's all-pages aggregation.
  local list_cmd
  list_cmd=(revenium alerts budget list --output json)
  # Gated on the `alerts budget list` probe, not the `guardrails budget-rules
  # list` one — different command surface, so it gets its own capability answer.
  if [[ "${ALERTS_PAGE_FLAG_SUPPORTED}" == "true" ]]; then
    list_cmd+=(--page-size "${REVENIUM_PAGE_BATCH_SIZE}")
  fi
  local alert_list
  alert_list=$("${list_cmd[@]}" 2>/dev/null) || alert_list="[]"

  # Filter by alertId, emit KEY=value lines
  local alert_data
  alert_data=$(
    FROM_ALERT_ID="${FROM_ALERT}" ALERT_LIST="${alert_list}" python3 - <<'PY'
import json, os
alert_id = os.environ['FROM_ALERT_ID']
try:
    alerts = json.loads(os.environ['ALERT_LIST'])
except Exception:
    alerts = []
match = next((a for a in alerts if a.get('alertId') == alert_id), None)
if match:
    # T-18-LOG-INJECT mitigation: truncate name to 64 chars before logging
    name = (match.get('name') or '')[:64]
    print(f"THRESHOLD={match.get('threshold', '')}")
    print(f"PERIOD={match.get('cumulativePeriod', '')}")
    print(f"NAME={name}")
    print("FOUND=true")
else:
    print("FOUND=false")
PY
  )

  local found
  found=$(echo "${alert_data}" | sed -n 's/^FOUND=//p')

  # D-09: deleted-alert edge case
  if [[ "${found}" != "true" ]]; then
    error "Legacy alertId ${FROM_ALERT} not found in Revenium alerts budget list — it was deleted upstream."
    migration_notify_once "deleted_upstream_alert" "Legacy alertId ${FROM_ALERT} not found in Revenium — it was deleted upstream. Run /revenium setup to create fresh ruleIds."
    exit 0
  fi

  local threshold period mig_name
  threshold=$(echo "${alert_data}" | sed -n 's/^THRESHOLD=//p')
  period=$(echo "${alert_data}" | sed -n 's/^PERIOD=//p')
  mig_name=$(echo "${alert_data}" | sed -n 's/^NAME=//p')

  # Validate threshold
  if ! validate_hard_limit "${threshold}"; then
    error "alert threshold '${threshold}' is not a valid positive number"
    migration_notify_once "bad_threshold" "Legacy alertId ${FROM_ALERT} has non-numeric threshold '${threshold}'. Manual investigation required."
    exit 0
  fi

  # Validate period
  if ! validate_period "${period}"; then
    error "alert period '${period}' is not one of DAILY/WEEKLY/MONTHLY/QUARTERLY"
    migration_notify_once "bad_period" "Legacy alertId ${FROM_ALERT} has unrecognized period '${period}'. Manual investigation required."
    exit 0
  fi

  local warn_threshold
  warn_threshold=$(compute_warn_threshold "${threshold}")

  # Pick rule name: use alert name if available, else derive from period
  local rule_name
  if [[ -n "${mig_name}" ]]; then
    rule_name="${mig_name}"
  else
    local period_title
    period_title=$(period_titled "${period}")
    local _label
    _label=$(budget_label)
    rule_name="Hermes ${period_title} Budget — ${_label}"
  fi

  # TOCTOU re-check after flock (concurrent process may have completed migration)
  RULE_IDS=$(read_config_field ruleIds)
  if [[ "${RULE_IDS}" == "nonempty" ]]; then
    info "ruleIds populated by concurrent migration — exiting cleanly"
    exit 0
  fi

  create_rule "${rule_name}" "${threshold}" "${warn_threshold}" "${period}"

  if [[ "${RULE_EXIT}" -ne 0 || -z "${RULE_ID}" ]]; then
    local truncated_msg="${rule_name:0:64}"
    error "Migration from legacy alertId ${FROM_ALERT} to guardrails rule failed. Cron will retry next tick."
    migration_notify_once "create_failed" "Migration from legacy alertId ${FROM_ALERT} failed for rule '${truncated_msg}'. Cron will retry next tick. Check logs for details."
    exit 0
  fi

  local new_rule_ids_json="[\"${RULE_ID}\"]"
  write_rule_ids_to_config "${new_rule_ids_json}"

  # MIGR-03: one-time deprecation log line
  info "deprecation: legacy alertId ${FROM_ALERT} orphaned, migrated to ruleId ${RULE_ID}"

  migration_notify_reset
  exit 0
}

# ---------------------------------------------------------------------------
# Top-level mode dispatch
# ---------------------------------------------------------------------------
case "${MODE}" in
  interactive) run_interactive ;;
  from-alert)  run_migration ;;
  default)     run_default ;;
  *)           error "unknown mode ${MODE}"; exit 2 ;;
esac
