#!/usr/bin/env bash
# guardrail-check.sh — v1.3 cron stage for guardrail enforcement.
# Polls revenium guardrails enforcement-rules get on every cron tick, builds
# per-rule state (block/warn/ok), writes guardrail-status.json atomically,
# detects new halt transitions, and fires Hermes messaging notification on
# a new halt (AUDIT-01/02 enforcement-event embedding with graceful degradation).
#
# Phase 26 (D-10/D-12, PAGE-03): per-tick HTTP request bound is 2 on a
# steady-state tick — `enforcement-rules get` plus `budget-rules list` — plus
# 1 more on a halt transition for `enforcement-events list`. The capability
# probe (`supports_flag`) is a local `--help` spawn and issues no HTTP request.
# This bound assumes the team's budget-rule count fits REVENIUM_PAGE_BATCH_SIZE
# in one request. Enforced by test_cron_tick_request_bound
# (tests/test_repository.py) — update that test if this bound ever changes.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common.sh"

# Save the head of PATH before ensure_path so that test-injected stub directories
# (prepended by the test harness) are not pushed back by ensure_path's Homebrew
# additions. Re-prepending the original head after ensure_path keeps stubs first
# while still benefiting from the Homebrew/system paths ensure_path provides.
_PATH_HEAD="${PATH%%:*}"
ensure_path
[[ -n "${_PATH_HEAD}" ]] && export PATH="${_PATH_HEAD}:${PATH}"

# (B) Preflight checks — fail-open with warn + exit 0 per cron path.
if ! command -v revenium >/dev/null 2>&1; then
  warn "revenium CLI not found on PATH — skipping guardrail check."
  exit 0
fi
if ! command -v python3 >/dev/null 2>&1; then
  warn "python3 not found — skipping guardrail check."
  exit 0
fi
exit_without_consent enforceBudgets "budget enforcement"
if [[ ! -f "${CONFIG_FILE}" ]]; then
  warn "No config.json found at ${CONFIG_FILE} — skipping guardrail check."
  exit 0
fi
if ! has_guardrails_cli; then
  warn "revenium guardrails CLI not available — skipping guardrail check."
  exit 0
fi
if ! revenium config show >/dev/null 2>&1; then
  warn "revenium not configured — skipping guardrail check."
  exit 0
fi

# Phase 26 (D-01/D-03): resolve the --page capability once per script run and
# reuse the result at every gated call site in this tick. No disk cache, no new
# state path — the result lives solely in these shell variables (PAGE-01
# concurrency edge: a second concurrent run cannot observe a stale probe result
# because there is nothing on disk to observe).
#
# Probe EACH gated verb rather than deriving one from the other. `--page` is
# per-command surface, not a global CLI property: reusing an
# `enforcement-events list` result to gate `budget-rules list` makes correctness
# depend on two unrelated command surfaces advertising and interpreting the flag
# identically, in every CLI version, forever. They agree in v1.3.0 — but the
# whole reason this probe exists is that the skill cannot assume what a given
# CLI version exposes. Two local `--help` spawns per run, no HTTP.
PAGE_FLAG_SUPPORTED=false
if supports_flag "guardrails enforcement-events list" "--page"; then
  PAGE_FLAG_SUPPORTED=true
fi
BUDGET_RULES_PAGE_FLAG_SUPPORTED=false
if supports_flag "guardrails budget-rules list" "--page"; then
  BUDGET_RULES_PAGE_FLAG_SUPPORTED=true
fi

# (C) read_config_field helper — reads a scalar key from CONFIG_FILE via Python.
read_config_field() {
  CONFIG_FILE="${CONFIG_FILE}" KEY="$1" python3 - <<'PY'
import json, os
val = json.load(open(os.environ['CONFIG_FILE'])).get(os.environ['KEY'], '')
if isinstance(val, bool):
    print('true' if val else 'false')
else:
    print(val if val is not None else '')
PY
}

# (D) Extract ruleIds array from config.json.
RULE_IDS_JSON=$(CONFIG_FILE="${CONFIG_FILE}" python3 -c "
import json, os
try:
    ids = json.load(open(os.environ['CONFIG_FILE'])).get('ruleIds', [])
    print(json.dumps(ids))
except Exception:
    print('[]')
" 2>/dev/null || echo '[]')

# (E) Read scalar config fields.
AUTONOMOUS=$(read_config_field autonomousMode)
NOTIFY_CHANNEL=$(read_config_field notifyChannel)
NOTIFY_TARGET=$(read_config_field notifyTarget)

# (F) Resolve teamId via the shared resolver (REVENIUM_TEAM_ID env override, then
# `revenium config show`; ANSI-safe). quick-260605: single source of truth in
# common.sh so report.sh and guardrail-check agree.
TEAM_ID="$(resolve_team_id)"
if [[ -z "${TEAM_ID}" ]]; then
  warn "Could not resolve teamId (set REVENIUM_TEAM_ID or 'revenium config set team-id <id>') — skipping guardrail check."
  exit 0
fi

# (G) Fetch enforcement rules — treat EOF/exit-1 (empty team) as soft-fail.
# Phase 26 (D-05/D-06/STDERR-01): stdout and stderr are captured separately so
# ENFORCEMENT_JSON (JSON-parsed one step later) can never be poisoned by a CLI
# note on stderr. CLI_STDERR_TMP is per-process-unique (mktemp) and trapped so
# two overlapping guardrail-check.sh runs never share or leak one.
CLI_STDERR_TMP="$(mktemp "${CLI_STDERR_TMP_TEMPLATE}")"
trap 'rm -f "${CLI_STDERR_TMP}"' EXIT
ENFORCEMENT_JSON=$(revenium guardrails enforcement-rules get "${TEAM_ID}" --output json 2>"${CLI_STDERR_TMP}") || true
ENFORCEMENT_STDERR="$(cat "${CLI_STDERR_TMP}" 2>/dev/null || true)"
# The EOF soft-fail must keep reading BOTH streams, concatenated, exactly as the
# pre-split code saw them combined via 2>&1 — narrowing this to stdout-only would
# make a fresh/empty team hard-fail every cron tick, silently, until an operator
# reads the log. Do not widen the pattern beyond '"error".*EOF': matching any
# error would turn a real API outage into a confident "no rules are breached"
# and enforcement would stop halting while the status file looked healthy.
if printf '%s\n%s\n' "${ENFORCEMENT_JSON}" "${ENFORCEMENT_STDERR}" | grep -q '"error".*EOF'; then
  ENFORCEMENT_JSON='{"rules": []}'
fi

# Pre-step: build name -> string-id map once per tick (RESEARCH § ruleId mismatch finding).
# enforcement-rules API returns integer ruleId values; budget-rules list returns string-hash IDs
# that match config.json::ruleIds and are accepted by enforcement-events list --rule-id.
# wants-all-pages: the map must be complete because a rule missing from it falls
# back to the API integer ruleId, which the heredoc's own comments (below) note
# will 422 on enforcement-events list --rule-id. Batch size comes from
# REVENIUM_PAGE_BATCH_SIZE (common.sh). Assumption, not fact (RESEARCH.md A1,
# unverified until Phase 30): omitting --page is what triggers v1.3.0's
# all-pages aggregation. The flag is gated, not sent unconditionally, because
# on a CLI that doesn't advertise --page, sending nothing reproduces today's
# exact call and therefore cannot regress. PAGE-02/D-01 warned that sending
# --page-size to a CLI whose acceptance of it ON THIS VERB is unverified could
# regress — so this now gates on budget-rules' OWN probe, not the
# enforcement-events probe, closing that gap rather than restating it.
BUDGET_RULES_CMD=(revenium guardrails budget-rules list --output json)
if [[ "${BUDGET_RULES_PAGE_FLAG_SUPPORTED}" == "true" ]]; then
  BUDGET_RULES_CMD+=(--page-size "${REVENIUM_PAGE_BATCH_SIZE}")
fi
BUDGET_RULES_JSON=$("${BUDGET_RULES_CMD[@]}" 2>/dev/null || echo '[]')

# (H) Build guardrail-status.json via a single Python heredoc with atomic write.
HALT_OUTPUT=$(
  GUARDRAIL_STATUS_FILE="${GUARDRAIL_STATUS_FILE}" \
  ENFORCEMENT_JSON="${ENFORCEMENT_JSON}" \
  BUDGET_RULES_JSON="${BUDGET_RULES_JSON}" \
  RULE_IDS_JSON="${RULE_IDS_JSON}" \
  AUTONOMOUS="${AUTONOMOUS}" \
  python3 - <<'PY'
import json, os, tempfile
from datetime import datetime, timezone
from pathlib import Path

status_file = Path(os.environ['GUARDRAIL_STATUS_FILE'])
enforcement_json = os.environ['ENFORCEMENT_JSON']
budget_rules_json = os.environ.get('BUDGET_RULES_JSON', '[]')
rule_ids_order = json.loads(os.environ['RULE_IDS_JSON'])   # string IDs, declaration order
autonomous = os.environ['AUTONOMOUS'] == 'true'

# Parse enforcement-rules response (integer ruleId space)
api_rules = []
try:
    api_rules = json.loads(enforcement_json).get('rules', [])
except Exception:
    pass

# Parse budget-rules list (string-hash ruleId space) and build name -> string-id map.
# RESEARCH.md § "ruleId mismatch finding": the enforcement-rules API returns integer IDs
# that do NOT match config.json::ruleIds (string hashes). The only stable join key
# between the two is the rule `name` field.
name_to_string_id = {}
ambiguous_names = set()
try:
    br_data = json.loads(budget_rules_json)
    # budget-rules list returns a JSON array; each entry has {id: "<string-hash>", name: "..."}
    if isinstance(br_data, list):
        for br in br_data:
            n = br.get('name')
            sid = br.get('id')   # string-hash ID, e.g. "d5jng5"
            if not (n and sid):
                continue
            # Two DIFFERENT rules can share a name — setup-guardrails names rules
            # after the host, so every profile on one machine mints the same
            # "Hermes <Period> Budget — <host>". Last-write-wins here silently
            # mapped both rules onto ONE id, so a profile's status file reported
            # another profile's currentValue under its own ruleId. Observed live:
            # two entries, same ruleId, currentValue 7.63 and 296.94 — the second
            # profile's number wearing the first profile's identity.
            if n in name_to_string_id and name_to_string_id[n] != sid:
                ambiguous_names.add(n)
            else:
                name_to_string_id[n] = sid
except Exception:
    pass
# An ambiguous name resolves to nothing: guessing between two real rules is
# worse than falling back to the API's own id.
for n in ambiguous_names:
    name_to_string_id.pop(n, None)

# Build per-rule state list (ENF-04 schema)
# state derivation: breached -> 'block', warnBreached -> 'warn', else 'ok'
now = datetime.now(timezone.utc).isoformat()
new_rules = []
for r in api_rules:
    if r.get('breached'):
        state = 'block'
    elif r.get('warnBreached'):
        state = 'warn'
    else:
        state = 'ok'
    rule_name = r.get('name', '')
    # ruleId resolution: prefer the string-hash from budget-rules list (matches
    # config.json::ruleIds format; accepted by enforcement-events list --rule-id).
    # Fallback: coerce the API integer ruleId to a string (best-effort; the AUDIT-01
    # enforcement-events fetch will likely 422 on this path, and the script gracefully
    # degrades to rule-level data only per AUDIT-02).
    resolved_rule_id = name_to_string_id.get(rule_name)
    # Whether the id is in the same namespace as config.json::ruleIds. A
    # fallback id is an API integer, which can never match a configured string
    # hash — so its absence from `configured` proves nothing about ownership.
    id_is_configured_space = bool(resolved_rule_id)
    if not resolved_rule_id:
        resolved_rule_id = str(r.get('ruleId', '')) if r.get('ruleId') is not None else ''
    # Map API field names to ENF-04 schema field names (RESEARCH.md Section 1)
    # shadowMode (quick-260528-gve): when true, this rule still records state:block on
    # breach but is excluded from any_blocked and haltedRule below, so the agent does
    # not halt. The signal stays visible in the per-rule entry for dashboards.
    new_rules.append({
        '_idIsConfiguredSpace': id_is_configured_space,   # stripped before write
        'ruleId': resolved_rule_id,              # REVISED: string-hash ID via name join
        'name': rule_name,
        'metricType': r.get('metricType', ''),
        'windowType': r.get('periodType', ''),    # API: periodType -> schema: windowType
        'groupBy': r.get('groupBy', ''),
        'currentValue': r.get('currentValue', 0),
        'warnThreshold': r.get('warnThreshold', 0),
        'hardLimit': r.get('threshold', 0),       # API: threshold -> schema: hardLimit
        'state': state,
        'shadowMode': bool(r.get('shadowMode', False)),
        # windowKey (e.g. 'DAILY:2026-08-19') is what makes a manual clear
        # expire on its own: an acknowledgement is scoped to the window it was
        # made in, and stops applying the moment the window rolls.
        'windowKey': r.get('windowKey', ''),
        'lastChecked': now,
    })

# Scope the status file to the rules THIS install is configured to enforce.
# enforcement-rules returns every rule on the team, and nothing filtered them,
# so each profile's guardrail-status.json accumulated every other profile's
# rules too — which meant another profile's breach could halt this agent.
if rule_ids_order:
    configured = set(rule_ids_order)
    # Fail-open PER RULE, not all-or-nothing. Dropping a rule requires positive
    # evidence it belongs to someone else: its id resolved into the configured
    # namespace and is not in this install's list. A rule whose id fell back to
    # the API integer is simply unidentified — excluding it on that basis would
    # hide a real breach (it would drop out of any_blocked and the agent would
    # keep running through it). An all-or-nothing filter got this wrong whenever
    # one rule resolved and another did not.
    dropped = 0
    kept = []
    for r in new_rules:
        if r.get('_idIsConfiguredSpace') and r.get('ruleId') not in configured:
            dropped += 1
            continue
        kept.append(r)
    new_rules = kept
    if dropped:
        print('SCOPE_DROPPED=%d' % dropped)

# Last-resort de-dup: one entry per ruleId. Anything still colliding here is a
# join the code above could not disambiguate; keep the most severe state so the
# fallback errs toward enforcing rather than toward ignoring a breach.
_severity = {'block': 2, 'warn': 1, 'ok': 0}
_by_id = {}
for r in new_rules:
    prev_r = _by_id.get(r['ruleId'])
    if prev_r is None or _severity.get(r['state'], 0) > _severity.get(prev_r['state'], 0):
        _by_id[r['ruleId']] = r
if len(_by_id) != len(new_rules):
    print('WARN_DUPLICATE_RULE_IDS=1')
    new_rules = [r for r in new_rules if r is _by_id.get(r['ruleId'])]

# Private scoping marker never reaches guardrail-status.json — the file is a
# published contract and test_guardrail_check_writes_status_file pins its keys.
for r in new_rules:
    r.pop('_idIsConfiguredSpace', None)

# Load previous state (fail-open)
prev = {}
try:
    prev = json.loads(status_file.read_text(encoding='utf-8'))
except Exception:
    pass
prev_halted = bool(prev.get('halted', False))
prev_halted_at = prev.get('haltedAt')

# --- Manual-clear acknowledgement (SC-8 defect 2) -------------------------
# The halt string tells the operator "To resume: clear-halt.sh". Before this,
# that bought exactly one tick: the rule was still over its limit, so the very
# next run re-derived block and re-halted. Measured 2026-08-19 during the
# Phase 19 SC-8 real-breach run.
#
# clear-halt.sh now records the windowKey it cleared each rule in. A rule whose
# CURRENT windowKey still matches its acknowledgement is suppressed here: it
# keeps state 'block' so dashboards and the warn band still see the truth, but
# it is excluded from the halt decision below.
#
# This does NOT set halted back to false — clear-halt.sh remains the only thing
# that does. It prevents this run from setting it back to TRUE for a breach the
# operator has already acknowledged in this window.
#
# The acknowledgement expires by itself: when the window rolls, windowKey
# changes, the entry stops matching, and the rule halts again. Entries that no
# longer match any current rule window are dropped rather than accumulating.
cleared_windows = {}
try:
    raw_cleared = prev.get('clearedWindows') or {}
    if isinstance(raw_cleared, dict):
        cleared_windows = {str(k): str(v) for k, v in raw_cleared.items() if k and v}
except Exception:
    cleared_windows = {}

acknowledged = set()
seen_windows = {}
for r in new_rules:
    rid = r.get('ruleId') or ''
    wk = r.get('windowKey') or ''
    if not rid:
        continue
    if wk:
        seen_windows[rid] = wk
    if wk and cleared_windows.get(rid) == wk and r['state'] == 'block':
        acknowledged.add(rid)

# Prune ONLY on positive evidence that the window rolled — i.e. the rule is
# present in THIS response and reports a different windowKey. An entry whose
# rule is missing from the response is carried forward untouched.
#
# The earlier version kept only entries confirmed by the current response, which
# meant a transient API failure or a partial page silently erased the operator's
# acknowledgement; the rule would come back breached inside the same window and
# re-halt, which is the exact defect this whole mechanism exists to fix. Absence
# of evidence is not evidence the window rolled. Caught in review of PR #65.
cleared_windows = {
    rid: wk for rid, wk in cleared_windows.items()
    if rid not in seen_windows or seen_windows[rid] == wk
}

# Top-level halted derivation — shadow-mode rules are excluded from the halt
# decision (quick-260528-gve) so they record signal without blocking traffic.
any_blocked = any(
    r['state'] == 'block'
    and not r.get('shadowMode', False)
    and (r.get('ruleId') or '') not in acknowledged
    for r in new_rules
)
new_halted = autonomous and any_blocked

# HALT_TRANSITION detection: new halt iff new_halted and not prev_halted
halt_transition = False
if new_halted and not prev_halted:
    halt_transition = True
    halted_at = now
elif new_halted and prev_halted:
    halted_at = prev_halted_at or now
else:
    halted_at = None

# haltedRule tiebreaker (D-02): first non-shadow blocked rule in ruleIds[]
# declaration order (quick-260528-gve excludes shadow-mode rules from the picker).
halted_rule = None
if new_halted:
    blocked = [
        r for r in new_rules
        if r['state'] == 'block'
        and not r.get('shadowMode', False)
        and (r.get('ruleId') or '') not in acknowledged
    ]
    if blocked:
        first = blocked[0]
        halted_rule = {
            'ruleId': first['ruleId'],
            'name': first['name'],
            'metricType': first['metricType'],
            'windowType': first['windowType'],
            'currentValue': first['currentValue'],
            'hardLimit': first['hardLimit'],
        }

# Shadow-mode transition detection (quick-260528-gve): emit a one-shot
# notification when a shadow rule JUST entered the would-have-halted state
# this cycle. Gate against prev guardrail-status.json so re-runs are silent.
prev_rules_by_id = {
    pr.get('ruleId'): pr
    for pr in prev.get('rules', [])
    if pr.get('ruleId')
}
shadow_transitions = []
for nr in new_rules:
    if nr.get('shadowMode') and nr.get('state') == 'block':
        pr = prev_rules_by_id.get(nr.get('ruleId'))
        # transition if: no prev rule OR prev wasn't blocking OR prev wasn't
        # shadow-mode (e.g. shadowMode just turned on while breaching).
        if (pr is None) or (pr.get('state') != 'block') or (not pr.get('shadowMode')):
            shadow_transitions.append({
                'ruleId': nr['ruleId'],
                'name': nr['name'],
                'metricType': nr.get('metricType', ''),
                'windowType': nr.get('windowType', ''),
                'currentValue': nr['currentValue'],
                'hardLimit': nr['hardLimit'],
            })

# Build output document (ENF-04 + D-04)
data = {
    'halted': new_halted,
    'autonomousMode': autonomous,
    # Carried forward, pruned to windows that are still current. Written even
    # when empty so the key's absence never has to be distinguished from {}.
    'clearedWindows': cleared_windows,
    'lastChecked': now,
    'rules': new_rules,
}
if new_halted and halted_at:
    data['haltedAt'] = halted_at
if halted_rule:
    data['haltedRule'] = halted_rule

# Atomic write: write-tmp-rename (RESEARCH.md Section 3)
tmp_fd, tmp_path = tempfile.mkstemp(
    dir=str(status_file.parent),
    prefix='.guardrail-status-',
    suffix='.tmp'
)
try:
    with os.fdopen(tmp_fd, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, indent=2) + '\n')
    os.replace(tmp_path, str(status_file))
finally:
    try:
        os.unlink(tmp_path)
    except FileNotFoundError:
        pass

# Emit KEY=value lines for bash caller to parse HALT_TRANSITION and halted rule fields
print(f"HALT_TRANSITION={'true' if halt_transition else 'false'}")
if halt_transition and halted_rule:
    print(f"HALTED_RULE_NAME={halted_rule['name']}")
    print(f"HALTED_RULE_ID={halted_rule['ruleId']}")
    print(f"HALTED_METRIC_TYPE={halted_rule['metricType']}")
    print(f"HALTED_WINDOW_TYPE={halted_rule['windowType']}")
    print(f"HALTED_CURRENT_VALUE={halted_rule['currentValue']}")
    print(f"HALTED_HARD_LIMIT={halted_rule['hardLimit']}")
# Emit shadow-mode transitions as a single JSON-encoded line for bash to parse
# (quick-260528-gve). Always emitted (defaults to '[]') so bash sed extraction
# is deterministic.
print(f"SHADOW_TRANSITIONS={json.dumps(shadow_transitions)}")
PY
)

# Emit KEY=value lines from the heredoc to stdout so the cron caller (and test
# harness) can observe HALT_TRANSITION, HALTED_RULE_*, etc. The lines are also
# retained in HALT_OUTPUT for sed-based extraction below.
echo "${HALT_OUTPUT}"

# Extract shadow-transition payload (quick-260528-gve). Always present in
# HALT_OUTPUT; defaults to '[]' when no rule transitioned into shadow-block.
SHADOW_TRANSITIONS_JSON=$(echo "${HALT_OUTPUT}" | sed -n 's/^SHADOW_TRANSITIONS=//p')

# (I-pre) Phase 19 clean-break: remove stale legacy status file on first successful write.
# Runs AFTER guardrail-status.json is durably on disk, BEFORE halt notification.
# Idempotent: guard prevents log spam on ticks where the file is already gone.
if [[ -f "${STATE_DIR}/budget-status.json" ]]; then
  rm -f "${STATE_DIR}/budget-status.json"
  info "Cleaned up legacy budget-status.json (Phase 19 clean break)"
fi

# (I) Parse halt output from Python heredoc.
if echo "${HALT_OUTPUT}" | grep -q '^HALT_TRANSITION=true$'; then
  HALTED_RULE_NAME=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_RULE_NAME=//p')
  HALTED_RULE_ID=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_RULE_ID=//p')
  HALTED_METRIC_TYPE=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_METRIC_TYPE=//p')
  HALTED_WINDOW_TYPE=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_WINDOW_TYPE=//p')
  HALTED_CURRENT_VALUE=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_CURRENT_VALUE=//p')
  HALTED_HARD_LIMIT=$(echo "${HALT_OUTPUT}" | sed -n 's/^HALTED_HARD_LIMIT=//p')

  # (J) AUDIT-01: fetch enforcement event for the halted rule (fail-open per AUDIT-02).
  # Use a sentinel "__FAIL__" to distinguish API failure (exit non-zero) from an empty
  # result (API succeeded, no events). Both produce '(unavailable)' in the notification
  # per AUDIT-02, but the test asserts on '(unavailable)' for API failures specifically.
  # wants-bounded: exactly one record in one HTTP request (PAGE-01).
  EVENT_CMD=(revenium guardrails enforcement-events list --rule-id "${HALTED_RULE_ID}")
  if [[ "${PAGE_FLAG_SUPPORTED}" == "true" ]]; then
    EVENT_CMD+=(--page 0)
  fi
  EVENT_CMD+=(--page-size 1 --output json)
  EVENT_JSON=$("${EVENT_CMD[@]}" 2>/dev/null || echo '__FAIL__')
  if [[ "${EVENT_JSON}" == "__FAIL__" ]]; then
    warn "enforcement-events list failed for rule ${HALTED_RULE_ID} — falling back to rule-level data (AUDIT-02)"
    EVENT_TS='(unavailable)'
    EVENT_SUMMARY='(unavailable)'
  else
    EVENT_TS=$(EVENT_JSON="${EVENT_JSON}" python3 -c "
import json, os
try:
    events = json.loads(os.environ['EVENT_JSON'])
    print(events[0].get('created', '(unavailable)') if events else '(no events)')
except Exception:
    print('(unavailable)')
" 2>/dev/null || echo '(unavailable)')
    EVENT_SUMMARY=$(EVENT_JSON="${EVENT_JSON}" python3 -c "
import json, os
try:
    events = json.loads(os.environ['EVENT_JSON'])
    print(events[0].get('rawDetails', '(unavailable)') if events else '(no events)')
except Exception:
    print('(unavailable)')
" 2>/dev/null || echo '(unavailable)')
  fi

  # Emit audit event fields as KEY=value on stdout (AUDIT-01 happy-path observable signal;
  # AUDIT-02: still emits with literal '(unavailable)' on fallback — test asserts on this).
  echo "EVENT_TS=${EVENT_TS}"
  echo "EVENT_SUMMARY=${EVENT_SUMMARY}"

  # (K) Operator halt notification via Hermes messaging toolset (D-01 halt string template).
  MSG="Guardrail halt active — rule '${HALTED_RULE_NAME}' (${HALTED_METRIC_TYPE}, ${HALTED_WINDOW_TYPE}) at ${HALTED_CURRENT_VALUE} of ${HALTED_HARD_LIMIT} hard-limit. To resume: bash ${CLEAR_HALT_HINT} | Event: [${EVENT_TS}] ${EVENT_SUMMARY}"
  if [[ -n "${NOTIFY_CHANNEL}" && -n "${NOTIFY_TARGET}" ]]; then
    if command -v hermes >/dev/null 2>&1; then
      if hermes chat --toolsets messaging -q "Use the send_message tool to send this exact message to ${NOTIFY_CHANNEL}:${NOTIFY_TARGET}: ${MSG}" >/dev/null 2>&1; then
        info "Halt notification sent via Hermes ${NOTIFY_CHANNEL}"
      else
        warn "Failed to send halt notification via Hermes ${NOTIFY_CHANNEL}"
      fi
    else
      warn "hermes CLI not available — halt notification not sent"
    fi
  else
    info "Guardrail halted but no notification channel configured"
  fi
fi

# (L) Shadow-mode one-shot notification (quick-260528-gve). For every rule that
# JUST transitioned into shadow-block this cycle, emit a [shadow]-prefixed
# message via the same Hermes messaging toolset path (or warn-log if no channel
# is configured). Gated on prev guardrail-status.json so re-runs are silent.
# Bash 3.2 compatible: uses mktemp + tempfile + `while read` (no `<<<` here-strings
# inside subshells).
if [[ -n "${SHADOW_TRANSITIONS_JSON}" && "${SHADOW_TRANSITIONS_JSON}" != "[]" ]]; then
  SHADOW_TMP=$(mktemp)
  SHADOW_TRANSITIONS_JSON="${SHADOW_TRANSITIONS_JSON}" python3 - <<'PY' > "${SHADOW_TMP}"
import json, os
for r in json.loads(os.environ['SHADOW_TRANSITIONS_JSON']):
    # pipe-delimited; pipes don't appear in numeric values or in the short
    # metric/window enum strings (TOTAL_COST, MONTHLY, etc.).
    print(f"{r['name']}|{r.get('metricType','')}|{r.get('windowType','')}|{r['currentValue']}|{r['hardLimit']}")
PY
  while IFS='|' read -r SR_NAME SR_METRIC SR_WINDOW SR_CV SR_HL; do
    [[ -z "${SR_NAME}" ]] && continue
    SHADOW_MSG="[shadow] Rule '${SR_NAME}' (${SR_METRIC}, ${SR_WINDOW}) would have halted at ${SR_CV} of ${SR_HL}; shadow mode prevented block."
    if [[ -n "${NOTIFY_CHANNEL}" && -n "${NOTIFY_TARGET}" ]] && command -v hermes >/dev/null 2>&1; then
      if hermes chat --toolsets messaging -q "Use the send_message tool to send this exact message to ${NOTIFY_CHANNEL}:${NOTIFY_TARGET}: ${SHADOW_MSG}" >/dev/null 2>&1; then
        info "Shadow notification sent via Hermes ${NOTIFY_CHANNEL}: ${SHADOW_MSG}"
      else
        warn "Failed to send shadow notification via Hermes ${NOTIFY_CHANNEL}: ${SHADOW_MSG}"
      fi
    else
      warn "${SHADOW_MSG}"
    fi
  done < "${SHADOW_TMP}"
  rm -f "${SHADOW_TMP}"
fi
