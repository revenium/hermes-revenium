#!/usr/bin/env bash
# api-event-report.sh — reads per-session api-event JSONL spool files (written
# by the revenium-classifier plugin's post_api_request hook), enriches each
# event with the task type that was actually in force when the call happened,
# and ships each unledgered record to Revenium via `revenium meter completion`.
#
# Phase 32 Plan 01 (D-01/D-03) proved the pipe end to end with a hardcoded
# "unclassified" task-type and no attribution. Plan 02 (this revision) makes
# what flows through it correct:
#
#   - D-09 partition (checked BEFORE the settle gate, session-level, not
#     per-record): a session already present in the frozen legacy HERMES:
#     ledger is skipped ENTIRELY by this path, so the two paths can never
#     double-report the same session.
#   - C-6 settle gate: a session's events are held until markers/.ready/<sid>
#     lands (resolved through the OWNING profile's directory — the same
#     per-session resolution hermes-report.sh already uses), or shipped as
#     unclassified once the session ages past REVENIUM_CRON_SETTLE_SECONDS
#     with no sentinel ever arriving (C-5b — preserves the standing
#     backward-compatibility guarantee for installs with no classifier).
#   - C-5/C-5a/D-14 temporal join: each event is attributed to the marker
#     whose window [marker_i.ts, marker_{i+1}.ts) contains the event's own
#     timestamp; events before the first window-owning marker extend that
#     marker's window backward — the deterministic shape of every session's
#     opening turn (classification fires strictly after turn 1's API calls
#     have already spooled), not a rare edge case. GUARDRAIL records are
#     excluded from the window-boundary list (they are classification
#     bookkeeping, always paired with a CHAT record carrying the identical
#     task_type, written microseconds apart) so a real API call — which is
#     always chat completion work on this event path — lands on the CHAT
#     window, matching contract C-5a's stated outcome: one row per API call,
#     `--operation-type CHAT`. No split_strategies import anywhere on this
#     path (D-05 retires the split here only — the legacy path is untouched).
#   - C-7 provider resolution: the event's native `provider` field, UNLESS it
#     names a routing layer (openrouter/litellm-substring/bedrock/custom/
#     empty/none/unknown), in which case derive the model provider from
#     response_model via the same mapping hermes-report.sh's retired heredoc
#     used — a strictly better input, since response_model is the model that
#     actually served rather than one column per session.
#   - C-8: no --total-cost. The event carries no cost field; Revenium prices
#     the row server-side from model/provider/tokens.
#   - Task 3: the new api_request_id ledger is a real idempotency domain —
#     presence-checked in memory (rebuilt from disk once per run, no grep
#     spawn per record), appended only after a successful call.
#
# Soft-fail: individual event/session failures are warned and skipped; the
# script never aborts (matches tool-event-report.sh's posture).

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Phase 32 Plan 03 (C-9): captured BEFORE common.sh's own
# "${REVENIUM_EVENT_METERING_MODE:-shadow}" declaration overwrites the
# variable, so resolve_switch_setting (below) can tell "operator left this
# unset" (empty) from "operator explicitly set it" — the distinction that
# makes config.json's eventMeteringMode actually reachable when the env var
# is absent.
_EVENT_METERING_MODE_ENV_RAW="${REVENIUM_EVENT_METERING_MODE:-}"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common.sh"

ensure_path

if ! command -v revenium >/dev/null 2>&1; then
  warn "revenium CLI not found on PATH — skipping api-event metering."
  exit 0
fi
if ! command -v python3 >/dev/null 2>&1; then
  warn "python3 not found — skipping api-event metering."
  exit 0
fi
exit_without_consent reportToRevenium "api-event metering"
if ! revenium config show >/dev/null 2>&1; then
  warn "revenium not configured — run /revenium to set up."
  exit 0
fi
if [[ ! -d "${EVENT_SPOOL_DIR}" ]]; then
  warn "api-events spool directory does not exist — skipping api-event metering."
  exit 0
fi

touch "${EVENT_LEDGER_FILE}"

# Phase 32 Plan 03 (C-9): resolve REVENIUM_EVENT_METERING_MODE once per run —
# env (the raw pre-source value captured above) over config.json's
# eventMeteringMode over the hard "shadow" default. Any value other than the
# two literals falls back to "shadow" (the safe, ships-nothing default) and
# warns exactly once (T-32-15) — a typo must never silently start (or stop)
# billing.
_event_metering_mode_resolution=$(resolve_switch_setting "${_EVENT_METERING_MODE_ENV_RAW}" "eventMeteringMode" "shadow" "shadow" "live")
EVENT_METERING_MODE=$(printf '%s' "${_event_metering_mode_resolution}" | sed -n '1p')
_event_metering_mode_invalid=$(printf '%s' "${_event_metering_mode_resolution}" | sed -n '2p')
if [[ "${_event_metering_mode_invalid}" == "true" ]]; then
  warn "REVENIUM_EVENT_METERING_MODE/eventMeteringMode had an unrecognised value — falling back to 'shadow' (ships nothing)."
fi
info "api-event-report.sh running in EVENT_METERING_MODE=${EVENT_METERING_MODE}"

# Phase 63 (SUB-06, DD-1): resolve the subscriber-email obfuscation switch
# once per run, via the dedicated common.sh helper
# (resolve_subscriber_email_mode) rather than an inline resolve_switch_setting
# call. Unlike EVENT_METERING_MODE above, this needs NO pre-`source`
# _SUBSCRIBER_EMAIL_MODE_ENV_RAW capture: common.sh deliberately declares no
# `:-` default for REVENIUM_SUBSCRIBER_EMAIL_MODE (see
# resolve_subscriber_email_mode's own comment in common.sh), so sourcing
# common.sh above never overwrote the "operator left it unset" signal the
# way its own "${REVENIUM_EVENT_METERING_MODE:-shadow}" declaration would
# have -- this script's env-capture-before-source dance one line above this
# block is a pattern this switch simply does not need. A typo must never
# silently change whether a plaintext address reaches Revenium, so an
# unrecognised value warns and falls back to "plaintext" (the address ships
# verbatim) rather than failing closed or open silently.
_subscriber_email_mode_resolution=$(resolve_subscriber_email_mode)
SUBSCRIBER_EMAIL_MODE=$(printf '%s' "${_subscriber_email_mode_resolution}" | sed -n '1p')
_subscriber_email_mode_invalid=$(printf '%s' "${_subscriber_email_mode_resolution}" | sed -n '2p')
if [[ "${_subscriber_email_mode_invalid}" == "true" ]]; then
  warn "REVENIUM_SUBSCRIBER_EMAIL_MODE/subscriberEmailMode had an unrecognised value — falling back to 'plaintext' (the address ships verbatim)."
fi
info "api-event-report.sh running in SUBSCRIBER_EMAIL_MODE=${SUBSCRIBER_EMAIL_MODE}"
# Phase 63 Plan 03 (D-07): disclose a mid-life flip of the mode just
# resolved above, before any session is processed. Shares
# SUBSCRIBER_MODE_FLAGS_DIR with hermes-report.sh's own call, so within
# one flipped tick whichever reporter runs first writes the sentinel and
# the other's call is a no-op -- one disclosure per flip per install, not
# per script. See warn_subscriber_mode_flip_once's own comment
# (common.sh) for the full ordering argument.
warn_subscriber_mode_flip_once "${SUBSCRIBER_EMAIL_MODE}"

if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
  # T-32-18: bound the shadow report the same way the metering log is
  # bounded, at the same thresholds — a fleet-wide shadow window must not
  # become a second unbounded-growth incident.
  rotate_log_if_needed "${EVENT_SHADOW_REPORT_FILE}"
  touch "${EVENT_SHADOW_REPORT_FILE}"
fi

# --- Capability probes (once per run; fail open — a negative probe simply
# omits the flag, metering exactly as an older CLI always has). ---

# Both flag probes go through supports_flag (common.sh), matching the squad and
# reasoning-token probes below. The raw `--help | grep -q` idiom they inherited
# from hermes-report.sh has two faults that fail open and therefore silently:
# grep -q's early exit can SIGPIPE the upstream revenium process (exit 141 under
# pipefail -> "unsupported" NONDETERMINISTICALLY), and an unanchored match lets a
# short flag match a longer sibling. On this path a false negative costs the
# event row its job/trace attribution. The `revenium jobs --help` half stays raw:
# it probes SUBCOMMAND existence, not flag support.
JOBS_CLI_CAPABLE=false
if revenium jobs --help >/dev/null 2>&1 && \
   supports_flag "meter completion" "--agentic-job-id"; then
  JOBS_CLI_CAPABLE=true
fi

TRACE_TYPE_CLI_CAPABLE=false
if supports_flag "meter completion" "--trace-type"; then
  TRACE_TYPE_CLI_CAPABLE=true
fi
# --trace-name: identical posture and the same independent probe as
# hermes-report.sh (see the note there). The Revenium trace list shows every
# trace as "Unnamed trace" without it. A negative probe is a live configuration
# and fails open silently, so an older CLI's argv is unchanged. Only
# --trace-name is mirrored on this path; --parent-transaction-id is not (see the
# per-record emit site for why).
TRACE_NAME_CLI_CAPABLE=false
if supports_flag "meter completion" "--trace-name"; then
  TRACE_NAME_CLI_CAPABLE=true
fi

SQUAD_CLI_CAPABLE=false
if supports_flag "meter completion" "--squad-id"; then
  SQUAD_CLI_CAPABLE=true
fi

# Task 1c: native per-record reasoning-token breakout, gated behind its own
# probe (resolved once into a shell variable via `if supports_flag; then`,
# never `VAR=$(supports_flag ...)` — the latter swallows the exit status).
REASONING_TOKENS_CLI_CAPABLE=false
if supports_flag "meter completion" "--reasoning-tokens"; then
  REASONING_TOKENS_CLI_CAPABLE=true
fi

# Skill attribution (revenium CLI 1.4.0) — the event-path sibling of the probe
# hermes-report.sh carries. Same supports_flag posture as the four above and
# for the same reason: a negative probe is a LIVE configuration, not an error.
# A CLI without these flags must still meter argv byte-identical to what the
# golden fixtures pin. Probed on --skill-name because it is the flag the
# feature is worthless without; the rest ship or omit with it as one family.
SKILL_CLI_CAPABLE=false
if supports_flag "meter completion" "--skill-name"; then
  SKILL_CLI_CAPABLE=true
fi

# Ticket attribution (revenium CLI 1.5.0) — the event-path sibling of
# hermes-report.sh's probe. Same posture, same reason.
TICKET_CLI_CAPABLE=false
if supports_flag "meter completion" "--ticket-id"; then
  TICKET_CLI_CAPABLE=true
fi

# Subscriber attribution (Phase 62, SUB-05/07/08) — the event-path sibling
# of hermes-report.sh's probe (Plan 62-01). Same posture, same reason: a
# negative probe is a LIVE configuration, not an error. Per-script
# duplication of the probe (not a shared sourced one) is the established
# pattern here — every other flag family repeats it in both scripts.
SUBSCRIBER_CLI_CAPABLE=false
if supports_flag "meter completion" "--subscriber-id"; then
  SUBSCRIBER_CLI_CAPABLE=true
fi

# Subscriber-email attribution (Phase 63, SUB-06, DD-3) — the event-path
# sibling of hermes-report.sh's own SUBSCRIBER_EMAIL_CLI_CAPABLE probe
# (Plan 63-01). Its OWN probe, never a ride on SUBSCRIBER_CLI_CAPABLE
# above, for the identical reason hermes-report.sh's own comment records:
# --subscriber-id and --subscriber-email were added to the CLI
# independently, and supports_flag's own header documents the consequence
# of wrongly assuming "supported" — the CLI rejects the unknown flag and
# the WHOLE meter call fails, not just this one dimension. Per-script
# duplication (not a shared sourced probe) matches every other flag family
# here.
SUBSCRIBER_EMAIL_CLI_CAPABLE=false
if supports_flag "meter completion" "--subscriber-email"; then
  SUBSCRIBER_EMAIL_CLI_CAPABLE=true
fi

ORG_NAME=""
if [[ -f "${CONFIG_FILE}" ]]; then
  ORG_NAME=$(python3 -c "import json; print(json.load(open('${CONFIG_FILE}')).get('organizationName', ''))" 2>/dev/null || true)
fi

# Phase 32 (EVT-03): sweep THIS profile's spool directory only.
#
# An earlier revision also swept every OTHER profile's api-events directory,
# intending to protect a multiplexed gateway from stranding records. Measured
# on the live fleet, that produced a cross-profile double-ship: every profile's
# run read every other profile's spool files, while each per-session lookup —
# the state.db env map, the legacy HERMES: ledger that D-09 partitions on, and
# the api_request_id event ledger that provides idempotency — resolved against
# the RUNNING profile rather than the OWNING one.
#
# Observed: one marketing-owned session appeared in all ten profiles' shadow
# reports. Its owner found 2 legacy ledger lines and correctly skipped it;
# every non-owner found 0, concluded the session was unowned, and in live mode
# would have shipped it — each appending to its OWN event ledger, so nothing
# deduplicated them. Up to 9x duplicate billing per session. The
# never-double-report invariant held across ticks and failed across profiles,
# an axis no test exercised.
#
# The sweep was also unnecessary. The plugin's own `_paths_for_session` already
# routes each spool WRITE into the owning profile's directory (confirmed live:
# the marketing session's spool file was in marketing's directory), and the
# fleet runner already invokes this script once per profile. So every spool
# file is read by exactly its owner, nothing is stranded, and D-09's ledger
# check is correct again because the ledger it consults always belongs to the
# session it is asked about.
_spool_dirs=("${EVENT_SPOOL_DIR}")

# quick-260817-tfe (OWN-01/OWN-04): the CLAIM PRIMITIVE — the same contract
# hermes-report.sh implements, in this file's own language. Deliberately
# duplicated rather than hoisted into common.sh: this is the established
# discipline for cross-process pairs in this repo (classifier.py vs
# resolve-markers-dir.py), and it keeps the atomicity claim assertable against
# THIS file's own source rather than a shared one.
#
# Establishes session ownership with a create-and-exclusive open — atomic
# across processes, no lock held and none needed. That matters here: flock is
# taken only by cron.sh (this script takes none, hermes-report.sh takes none),
# so an out-of-band invocation — the exact pattern behind the 2026-08-17
# double-bill — runs unlocked and can interleave with a cron tick.
#
# Usage: _claim_session_owner <sid> <legacy|event> <baseline-tokens>
# Prints OWNER= / CLAIMED= / BASELINE= on success (the EXISTING record's first
# line wins when the file was already there — the file is the arbiter), and
# NOTHING on any I/O failure. Empty output is the contract for "sentinel
# unavailable"; this script resolves it by DEFERRING the session (OWN-04
# fail-closed), while hermes-report.sh fails open and bills. The asymmetry is
# deliberate: symmetric fail-open would double-bill under a shared directory
# failure. The EXISTS branch carries its OWN handler because a record whose
# bytes are not valid UTF-8 raises there, not in the create.
_claim_session_owner() {
  OWNERS_DIR="${OWNERS_DIR}" \
  CLAIM_SID="${1:-}" \
  CLAIM_SIDE="${2:-}" \
  CLAIM_BASELINE="${3:-0}" \
  python3 - <<'PY' 2>/dev/null
import os
import tempfile

owners_dir = os.environ.get('OWNERS_DIR', '')
sid = os.environ.get('CLAIM_SID', '')
side = os.environ.get('CLAIM_SIDE', '')

if not owners_dir or not sid or side not in ('legacy', 'event'):
    raise SystemExit(0)

# T-OWN-01: the ONLY filename derivation, identical in hermes-report.sh and in
# prune-markers.sh's owners pass. No separator survives the substitution, so a
# traversal-shaped segment cannot escape OWNERS_DIR.
name = sid.replace('/', '_').replace('\x00', '_')[:200]
if not name:
    raise SystemExit(0)
path = os.path.join(owners_dir, name)

try:
    baseline = int(os.environ.get('CLAIM_BASELINE', '0') or '0')
except (TypeError, ValueError):
    baseline = 0
if baseline < 0:
    baseline = 0

try:
    os.makedirs(owners_dir, mode=0o700, exist_ok=True)
    # quick-260817-tfe / PR #54 review (P1): publish the record ATOMICALLY.
    # O_EXCL makes CREATION exclusive but leaves the file empty until the
    # write lands. A concurrent reader inside that window reads an empty
    # owner, resolves "not owned" (the total predicate's safe direction for
    # a CORRUPT record, but wrong for a half-published one), and bills —
    # while the creator finishes writing and bills too. That is the very
    # double-bill this record exists to prevent, reintroduced in the gap
    # between create and write.
    #
    # Build the record in a temp file and os.link() it into place instead:
    # link() is atomic AND raises FileExistsError if the target exists, so
    # it supplies exclusivity and content-at-publication in one step. The
    # record is therefore never observable without its content. The
    # FileExistsError propagates to the same handler the O_EXCL create used,
    # so the reader half below is unchanged.
    _payload = side + "\n"
    if baseline > 0:
        _payload += str(baseline) + "\n"
    _tfd, _tmp = tempfile.mkstemp(dir=owners_dir, prefix='.claim.')
    try:
        with os.fdopen(_tfd, 'w') as _tfh:
            _tfh.write(_payload)
        os.chmod(_tmp, 0o600)
        # A filesystem without hardlink support raises OSError (not
        # FileExistsError); that falls to the outer `except Exception`, which
        # prints nothing — the documented fail-open direction (legacy bills,
        # event defers), never a crash.
        os.link(_tmp, path)
    finally:
        try:
            os.unlink(_tmp)
        except Exception:
            pass
except FileExistsError:
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            existing_owner = fh.readline().strip()
            existing_baseline_raw = fh.readline().strip()
    except Exception:
        raise SystemExit(0)
    try:
        existing_baseline = int(existing_baseline_raw)
    except (TypeError, ValueError):
        existing_baseline = None
    if existing_baseline is not None and existing_baseline < 0:
        existing_baseline = None
    print(f"OWNER={existing_owner}")
    print("CLAIMED=false")
    print(f"BASELINE={existing_baseline if existing_baseline is not None else ''}")
    raise SystemExit(0)
except Exception:
    raise SystemExit(0)

# The record was written and published atomically above; nothing to do here.

print(f"OWNER={side}")
print("CLAIMED=true")
print(f"BASELINE={baseline if baseline > 0 else ''}")
PY
}

# C-6: the .ready directory that owns a resolved per-session markers
# directory — mirrors hermes-report.sh's own belt: when the resolved
# directory equals the process-level MARKERS_DIR, use the (possibly
# independently overridden) MARKERS_READY_DIR; otherwise the resolved
# directory's own .ready subdirectory. Pure string function — no python3
# spawn needed.
_ready_dir_for_markers_dir() {
  local mdir="$1"
  if [[ "${mdir}" == "${MARKERS_DIR}" ]]; then
    printf '%s\n' "${MARKERS_READY_DIR}"
  else
    printf '%s\n' "${mdir}/.ready"
  fi
}

# The jobs ledger that OWNS a given session, derived from its markers dir the
# same way `.ready` is above -- on a multiplexed host each profile keeps its
# own, and consulting the process-level one would ask the wrong profile whether
# a job exists. MARKERS_DIR is `<state>/markers`, so the ledger is its sibling.
_jobs_ledger_for_markers_dir() {
  local mdir="$1"
  if [[ "${mdir}" == "${MARKERS_DIR}" ]]; then
    printf '%s\n' "${JOBS_LEDGER_FILE}"
  else
    printf '%s\n' "$(dirname "${mdir}")/revenium-jobs.ledger"
  fi
}

# Phase 32 Plan 03 (C-10): append ONE shadow-comparison row for one session
# to EVENT_SHADOW_REPORT_FILE (and to the run-scoped accumulator file used to
# build the end-of-run per-platform aggregate). Called once per session, at
# EVERY exit from the per-session flow — a session that reaches no exit at
# all is a session missing from the platform aggregate, which would read as
# "the hook never fired on that platform" and is the one failure mode this
# report cannot afford (constraint 5 is answered from those buckets).
#
# Two INDEPENDENT facts are recorded, deliberately in separate fields,
# because an earlier revision conflated them in `gate` and lost one:
#
#   gate          — what stopped this session on THIS tick, or "shipped".
#                   Transient: "held" resolves itself once the marker lands.
#                   One of: shipped | held | legacy_skip | no_valid_events.
#   legacy_owned  — whether the legacy HERMES: ledger owns this session.
#                   Permanent, and true regardless of which gate won, so
#                   ownership survives a tick where some other gate fired.
#
# Event-side fields are zeroed only where enrichment genuinely could not run
# (held: no marker yet; no_valid_events: nothing survived validation). A
# legacy-owned session in shadow mode DOES enrich — see the D-09 gate's own
# comment for why that is both necessary and safe.
#
# Relies on ${_env_map_file} (the once-per-run state.db map: sid, source,
# model, billing_provider, input/output/cache_read/cache_write tokens, cost —
# built once in main(), below) and ${_shadow_run_file} (this run's
# accumulator, also a main()-local) via bash's normal dynamic scoping — both
# are `local` to main() but visible here because this function is only ever
# CALLED from within main()'s own execution.
#
# Args: sid, gate ("shipped"|"held"|"legacy_skip"), platform, rows_text
# Args: sid, gate, platform, rows_text (pipe-delimited enriched event rows
# exactly as built for CLI argv construction — empty only where enrichment
# could not run), legacy_owned ("true"|"false", defaults false).
_emit_shadow_row() {
  local s_sid="$1" s_gate="$2" s_platform="$3" s_rows="$4"
  local s_legacy_owned="${5:-false}"

  local db_row model_legacy billing_provider_legacy
  local db_input db_output db_cache_read db_cache_write cost_legacy
  db_row=""
  if [[ -n "${_env_map_file:-}" && -f "${_env_map_file}" ]]; then
    db_row=$(awk -F"${_MAP_SEP:-$'\x1f'}" -v s="${s_sid}" '$1==s{print; exit}' "${_env_map_file}" 2>/dev/null)
  fi
  # 0x1F (not tab) is the field separator here — see _MAP_SEP's comment at
  # its declaration in main(): unlike a tab, it is not an IFS-whitespace
  # character, so bash's `read` does not collapse an empty billing_provider
  # field into the delimiter run and shift every field after it.
  # ARITY IS LOAD-BEARING: this read must name EVERY column the per-session
  # map emits. bash folds all remaining fields into the LAST variable, so a
  # missing slot does not error -- it silently appends the surplus (delimiter
  # included) onto `cost_legacy`, `float()` then raises, the outer handler
  # swallows it, and `cost_present_legacy` reports false for every session
  # that resolved a subscriber even when cost is genuinely nonzero. That is
  # exactly what Phase 62 shipped by widening the map 9->10 and updating only
  # the awk consumers: awk is positional and did not care, this read is
  # fixed-arity and did. If the builder gains a column, add a slot HERE in the
  # same commit.
  IFS=$'\x1f' read -r _ _ model_legacy billing_provider_legacy \
    db_input db_output db_cache_read db_cache_write cost_legacy \
    _subscriber_key_legacy <<< "${db_row}"
  db_input="${db_input:-0}"
  db_output="${db_output:-0}"
  db_cache_read="${db_cache_read:-0}"
  db_cache_write="${db_cache_write:-0}"

  local legacy_ledger_lines legacy_last_total_tokens
  legacy_ledger_lines=$(grep -c "^HERMES:${s_sid}:" "${LEDGER_FILE}" 2>/dev/null || echo 0)
  legacy_last_total_tokens=$(grep "^HERMES:${s_sid}:" "${LEDGER_FILE}" 2>/dev/null | tail -1 | cut -d: -f3)

  SHADOW_SID="${s_sid}" SHADOW_GATE="${s_gate}" SHADOW_PLATFORM="${s_platform}" \
  SHADOW_LEGACY_OWNED="${s_legacy_owned}" \
  SHADOW_ROWS="${s_rows}" \
  SHADOW_DB_INPUT="${db_input}" SHADOW_DB_OUTPUT="${db_output}" \
  SHADOW_DB_CACHE_READ="${db_cache_read}" SHADOW_DB_CACHE_WRITE="${db_cache_write}" \
  SHADOW_MODEL_LEGACY="${model_legacy}" SHADOW_BILLING_PROVIDER_LEGACY="${billing_provider_legacy}" \
  SHADOW_COST_LEGACY="${cost_legacy}" \
  SHADOW_LEGACY_LEDGER_LINES="${legacy_ledger_lines}" \
  SHADOW_LEGACY_LAST_TOTAL="${legacy_last_total_tokens}" \
  SHADOW_REPORT_FILE="${EVENT_SHADOW_REPORT_FILE}" \
  SHADOW_RUN_FILE="${_shadow_run_file:-}" \
  SHADOW_MEMO_CAPTURE="${_shadow_memo_capture:-}" \
  python3 - <<'PY' 2>/dev/null || true
import json
import os
from datetime import datetime, timezone

sid = os.environ.get('SHADOW_SID', '')
gate = os.environ.get('SHADOW_GATE', 'held')
# Independent of `gate`: ownership is permanent, gate is per-tick.
legacy_owned = (os.environ.get('SHADOW_LEGACY_OWNED', 'false') == 'true')
platform = os.environ.get('SHADOW_PLATFORM', '') or ''
rows_text = os.environ.get('SHADOW_ROWS', '')
report_file = os.environ.get('SHADOW_REPORT_FILE', '')
run_file = os.environ.get('SHADOW_RUN_FILE', '')


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


db_input = _int(os.environ.get('SHADOW_DB_INPUT'))
db_output = _int(os.environ.get('SHADOW_DB_OUTPUT'))
db_cache_read = _int(os.environ.get('SHADOW_DB_CACHE_READ'))
db_cache_write = _int(os.environ.get('SHADOW_DB_CACHE_WRITE'))
db_total = db_input + db_output + db_cache_read + db_cache_write

model_legacy = os.environ.get('SHADOW_MODEL_LEGACY', '') or ''
billing_provider_legacy = os.environ.get('SHADOW_BILLING_PROVIDER_LEGACY', '') or ''
cost_legacy_raw = os.environ.get('SHADOW_COST_LEGACY', '') or ''

legacy_ledger_lines = _int(os.environ.get('SHADOW_LEGACY_LEDGER_LINES'))
legacy_last_total_raw = os.environ.get('SHADOW_LEGACY_LAST_TOTAL', '') or ''
try:
    legacy_last_total_tokens = int(float(legacy_last_total_raw)) if legacy_last_total_raw else None
except ValueError:
    legacy_last_total_tokens = None


def _infer_provider(model_lc):
    # Mirrors the enrichment heredoc's own _infer_provider (and the retired
    # hermes-report.sh heredoc it was ported from) verbatim — this IS the
    # comparison, so the two must use identical logic on the LEGACY side too.
    if 'claude' in model_lc or 'anthropic' in model_lc:
        return 'anthropic'
    family = _family_provider(model_lc)
    if family:
        return family
    if 'gemini' in model_lc:
        return 'google'
    if 'deepseek' in model_lc:
        return 'deepseek'
    if 'llama' in model_lc or 'mistral' in model_lc:
        return 'meta'
    return 'unknown'


def _family_provider(model_lc):
    # Same name cleaning and token list as common.sh input_includes_cache_read.
    name = model_lc.rsplit('/', 1)[-1]
    if name.startswith('ft:'):
        name = name[len('ft:'):]
    for prefix in ('global.', 'anthropic.', 'openai.', 'google.', 'x-ai.'):
        if name.startswith(prefix):
            name = name[len(prefix):]
    if name.startswith('grok-'):
        return 'xai'
    if name in ('o1', 'o3', 'o4') or name.startswith(('gpt-', 'chatgpt-', 'o1-', 'o3-', 'o4-')):
        return 'openai'
    return None


def _legacy_provider(model, billing):
    # C-10: what the LEGACY path's provider heredoc would have resolved for
    # this session's own state.db model/billing_provider columns.
    model_lc = (model or '').lower()
    billing_lc = (billing or '').lower()
    if billing_lc and billing_lc not in ('', 'none', 'unknown', 'auto'):
        if billing_lc == 'openrouter' or 'litellm' in billing_lc:
            inferred = _infer_provider(model_lc)
            return inferred if inferred != 'unknown' else billing_lc
        if billing_lc == 'bedrock':
            return 'anthropic' if 'claude' in model_lc else 'aws'
        return billing_lc
    return _infer_provider(model_lc)


provider_legacy_would_be = _legacy_provider(model_legacy, billing_provider_legacy)

cost_present_legacy = False
try:
    cost_present_legacy = float(cost_legacy_raw) != 0
except (TypeError, ValueError):
    cost_present_legacy = False

event_rows = 0
event_input = event_output = event_cache_read = event_cache_write = 0
event_reasoning = event_total = 0
task_types = {}
operation_types = {}
provider_event = ''
models_seen = set()
transaction_id_sample = ''

for line in rows_text.splitlines():
    line = line.rstrip('\n')
    if not line:
        continue
    fields = line.split('|')
    # Exact arity, deliberately: this width is the desync guard for the row
    # boundary, so it moves in lockstep with the enrichment heredoc that emits
    # it (19 -> 23 when the CLI 1.4.0 skill fields were appended). The emitted
    # row is 23 fields UNCONDITIONALLY — a negative skill probe leaves the four
    # tail fields empty rather than absent — so this stays a hard equality and
    # never becomes a `>=`. The four skill fields are read and discarded: this
    # readout's own columns are unchanged, and the aggregate below is the
    # operator's pre-cutover evidence, not a billing surface.
    if len(fields) != 24:
        continue
    (_sid_f, arid_f, response_model_f, _provider_raw_f, provider_resolved_f,
     input_f, output_f, cache_read_f, cache_write_f, reasoning_f, total_f,
     _request_time_f, _response_time_f, _duration_f, _stop_reason_f,
     task_type_f, operation_type_f, _trace_id_f, _agentic_job_id_f,
     _skill_name_f, _skill_trigger_f, _skill_source_f, _skill_marketplace_f,
     _ticket_id_f) = fields
    event_rows += 1
    event_input += _int(input_f)
    event_output += _int(output_f)
    event_cache_read += _int(cache_read_f)
    event_cache_write += _int(cache_write_f)
    event_reasoning += _int(reasoning_f)
    event_total += _int(total_f)
    task_types[task_type_f] = task_types.get(task_type_f, 0) + 1
    operation_types[operation_type_f] = operation_types.get(operation_type_f, 0) + 1
    models_seen.add(response_model_f)
    if not provider_event:
        provider_event = provider_resolved_f
    if not transaction_id_sample:
        transaction_id_sample = f'event:{arid_f}'

event_usage_total = event_input + event_output + event_cache_read + event_cache_write
coverage_ratio = None
if db_total > 0:
    coverage_ratio = round(event_usage_total / db_total, 6)

row = {
    'sid': sid,
    'platform': platform,
    'gate': gate,
    'legacy_owned': legacy_owned,
    'event_rows': event_rows,
    'event_input': event_input,
    'event_output': event_output,
    'event_cache_read': event_cache_read,
    'event_cache_write': event_cache_write,
    'event_reasoning': event_reasoning,
    'event_total': event_total,
    'db_input': db_input,
    'db_output': db_output,
    'db_cache_read': db_cache_read,
    'db_cache_write': db_cache_write,
    'db_total': db_total,
    'coverage_ratio': coverage_ratio,
    'legacy_ledger_lines': legacy_ledger_lines,
    'legacy_last_total_tokens': legacy_last_total_tokens,
    'task_types': task_types,
    'operation_types': operation_types,
    'provider_event': provider_event,
    'provider_legacy_would_be': provider_legacy_would_be,
    'model_event_distinct': len(models_seen),
    'model_legacy': model_legacy,
    'cost_present_event': False,
    'cost_present_legacy': cost_present_legacy,
    'transaction_id_sample': transaction_id_sample,
    'ts': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
}

line_out = json.dumps(row, separators=(',', ':'), sort_keys=True) + '\n'
if report_file:
    try:
        with open(report_file, 'a', encoding='utf-8') as f:
            f.write(line_out)
    except OSError:
        pass
if run_file:
    try:
        with open(run_file, 'a', encoding='utf-8') as f:
            f.write(line_out)
    except OSError:
        pass
# Shadow memo: hand the exact row back to the caller, which may record it.
capture = os.environ.get('SHADOW_MEMO_CAPTURE', '')
if capture:
    try:
        with open(capture, 'w', encoding='utf-8') as f:
            f.write(line_out)
    except OSError:
        pass
PY
}

# ---------------------------------------------------------------------------
# Shadow memo (EVENT_SHADOW_MEMO_FILE in common.sh says why it exists).
#
# In shadow mode every legacy-owned session is fully re-enriched on every tick
# only to append a comparison row that comes out the same each time: about 8
# python3 spawns per spool file, ~6 minutes per tick on a host with ~700 spool
# files. The memo records the row a legacy-owned session produced, keyed on
# everything that row is computed from: the spool file's bytes (size, mtime,
# inode), the session's marker file and settle sentinel, its state.db row in
# the env map, its HERMES: ledger line count and last total, the event ledger,
# both scripts and the mode switches. On a hit the loop logs the same line,
# bumps the same counters and appends the recorded row stamped with this
# tick's time, without the spawns. Sigs are taken in the startup pass, before
# the loop reads anything, so a file that changes mid-tick misses next tick.
#
# Shadow ships nothing, so a stale row could only mislead the comparison, never
# bill; even so, every input the row depends on is in the key. Live mode never
# consults the memo: there a legacy-owned session is skipped before any
# enrichment, which is already cheap.
# ---------------------------------------------------------------------------
_shadow_memo_build_plan() {
  local files_file="$1" plan_file="$2"
  MEMO_FILE="${EVENT_SHADOW_MEMO_FILE}" \
  FILES_FILE="${files_file}" \
  PLAN_FILE="${plan_file}" \
  ENV_MAP="${_env_map_file:-}" \
  MEMO_LEDGER="${LEDGER_FILE}" \
  MEMO_EVENT_LEDGER="${EVENT_LEDGER_FILE}" \
  MEMO_MARKERS_DIR="${MARKERS_DIR}" \
  MEMO_READY_DIR="${MARKERS_READY_DIR}" \
  MEMO_SCRIPTS="${SCRIPT_DIR}/api-event-report.sh:${SCRIPT_DIR}/common.sh" \
  MEMO_RESOLVER="${SCRIPT_DIR}/resolve-markers-dir.py" \
  MEMO_ALIASES="${REVENIUM_MODEL_ALIASES:-}" \
  MEMO_SWITCHES="v1|${EVENT_METERING_MODE:-}|${TRACE_TYPE_CLI_CAPABLE:-}|${TRACE_NAME_CLI_CAPABLE:-}|${SKILL_CLI_CAPABLE:-}|${TICKET_CLI_CAPABLE:-}|${SUBSCRIBER_CLI_CAPABLE:-}|${SUBSCRIBER_EMAIL_MODE:-}|${MARKERS_DIR}|${REVENIUM_CRON_SETTLE_SECONDS:-}|${REVENIUM_AGENT_NAME:-}" \
  python3 - <<'PY' 2>/dev/null
import hashlib, json, os, stat

env = os.environ
SEP = '\x1f'


def sig(path):
    # Full mode, not just the file type: a chmod that makes an unreadable
    # marker readable again must change the sig. A regular file that exists
    # but cannot be read is flagged '!': its reader failed open, so whatever
    # the pass concluded from it must never be cached.
    try:
        st = os.lstat(path)
    except OSError:
        return '-'
    flag = '!' if stat.S_ISREG(st.st_mode) and not os.access(path, os.R_OK) else ''
    return '%s%o:%d:%d:%d' % (flag, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)


# The same resolver the loop shells out to per session, loaded once. A hit
# skips that resolution, so it is only allowed while the session (and its
# root) still resolve to this process's own markers dir; a session that now
# belongs to another profile takes the full pass. A resolver that is absent or
# fails to load answers exactly as common.sh's resolve_markers_dir wrapper does
# when its python3 call fails: the process-level markers dir.
_resolver = None
try:
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        'revenium_resolve_markers_dir', env['MEMO_RESOLVER'])
    _resolver = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_resolver)
except Exception:
    _resolver = None


def owned_here(*sids):
    if _resolver is None:
        return True
    try:
        return all(_resolver.resolve_markers_dir(s) == env['MEMO_MARKERS_DIR'] for s in sids if s)
    except Exception:
        return True


h = hashlib.sha1(env['MEMO_SWITCHES'].encode('utf-8', 'surrogateescape'))
# The enrichment pass reads REVENIUM_MODEL_ALIASES to pick the reported model
# and provider, so a changed alias must re-derive every row.
h.update(b'\x00' + env.get('MEMO_ALIASES', '').encode('utf-8', 'surrogateescape'))
for p in env['MEMO_SCRIPTS'].split(':'):
    with open(p, 'rb') as f:
        h.update(b'\x00' + f.read())
# Size and inode only: this script touches the event ledger every run, so its
# mtime moves without its content changing; the ledger only ever grows.
try:
    _st = os.stat(env['MEMO_EVENT_LEDGER'])
    h.update(b'\x00%d:%d' % (_st.st_size, _st.st_ino))
except OSError:
    h.update(b'\x00-')
global_key = h.hexdigest()

env_rows = {}
try:
    with open(env['ENV_MAP'], encoding='utf-8', errors='surrogateescape') as f:
        for line in f:
            env_rows.setdefault(line.split(SEP, 1)[0], line.rstrip('\n'))
except OSError:
    pass

ledger = {}
try:
    with open(env['MEMO_LEDGER'], encoding='utf-8', errors='surrogateescape') as f:
        for line in f:
            if not line.startswith('HERMES:'):
                continue
            parts = line.rstrip('\n').split(':')
            if len(parts) < 3:
                continue
            n, _ = ledger.get(parts[1], (0, ''))
            ledger[parts[1]] = (n + 1, parts[2])
except OSError:
    pass

records = {}
try:
    with open(env['MEMO_FILE'], encoding='utf-8', errors='surrogateescape') as f:
        if json.loads(f.readline()).get('v') == 1:
            for line in f:
                try:
                    r = json.loads(line)
                    records[r['path']] = r
                except Exception:
                    continue
except Exception:
    records = {}

markers_dir = env['MEMO_MARKERS_DIR']
ready_dir = env['MEMO_READY_DIR']
with open(env['FILES_FILE'], encoding='utf-8', errors='surrogateescape') as f:
    paths = [l.rstrip('\n') for l in f if l.rstrip('\n')]
out = []
for path in paths:
    sid = os.path.basename(path)
    if sid.endswith('.jsonl'):
        sid = sid[:-len('.jsonl')]
    n, last = ledger.get(sid, (0, ''))
    file_sigs = [sig(path), sig(os.path.join(markers_dir, sid + '.jsonl'))]
    # N: full pass, never recorded -- an unreadable spool or marker file, or
    # a session this profile does not own.
    if any(s.startswith('!') for s in file_sigs) or not owned_here(sid):
        out.append(SEP.join(['N', path, sid]))
        continue
    material = SEP.join([
        global_key, path, file_sigs[0], file_sigs[1],
        '1' if os.path.exists(os.path.join(ready_dir, sid)) else '0',
        env_rows.get(sid, ''), str(n), last,
    ])
    key = hashlib.sha1(material.encode('utf-8', 'surrogateescape')).hexdigest()
    r = records.get(path)
    if n > 0 and r and r.get('key') == key and r.get('sid') == sid:
        out.append(SEP.join(['H', path, sid, r['platform'], str(r['dup']), r['row']]))
    else:
        out.append(SEP.join(['M', path, sid, key]))
with open(env['PLAN_FILE'], 'w', encoding='utf-8', errors='surrogateescape') as f:
    for line in out:
        f.write(line + '\n')
PY
}

# Writes the next memo: records that hit this tick, carried over, plus rows
# recorded this tick. A spool file gone from this tick drops out.
_shadow_memo_finalize() {
  local hits_file="$1" new_file="$2"
  MEMO_FILE="${EVENT_SHADOW_MEMO_FILE}" HITS_FILE="${hits_file}" NEW_FILE="${new_file}" \
  python3 - <<'PY' 2>/dev/null
import json, os, tempfile

env = os.environ
old = {}
try:
    with open(env['MEMO_FILE'], encoding='utf-8', errors='surrogateescape') as f:
        f.readline()
        for line in f:
            try:
                r = json.loads(line)
                old[r['path']] = r
            except Exception:
                continue
except OSError:
    pass
keep = {}
try:
    with open(env['HITS_FILE'], encoding='utf-8', errors='surrogateescape') as f:
        for line in f:
            path = line.rstrip('\n')
            if path in old:
                keep[path] = old[path]
except OSError:
    pass
fields = ('path', 'sid', 'key', 'platform', 'dup', 'row')
try:
    with open(env['NEW_FILE'], encoding='utf-8', errors='surrogateescape') as f:
        for line in f:
            parts = line.rstrip('\n').split('\x1f')
            if len(parts) != len(fields):
                continue
            r = dict(zip(fields, parts))
            r['dup'] = int(r['dup'])
            keep[r['path']] = r
except (OSError, ValueError):
    pass
memo = env['MEMO_FILE']
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(memo) or '.', prefix='.event-shadow-memo.')
with os.fdopen(fd, 'w', encoding='utf-8', errors='surrogateescape') as f:
    f.write(json.dumps({'v': 1}) + '\n')
    for r in keep.values():
        f.write(json.dumps(r, ensure_ascii=True) + '\n')
os.rename(tmp, memo)
print(len(keep))
PY
}

main() {
  info "=== API Event Reporter starting ==="

  local reported_count=0
  local held_sessions=0
  local legacy_skipped_sessions=0
  local other_profile_skipped_sessions=0
  local dup_skipped_events=0

  local now
  now=$(date +%s)

  # Task 3a: build the new ledger's api_request_id presence lookup ONCE, in
  # memory, rather than a grep spawn per record — this path sees strictly
  # more records than the reporter's per-session spawns, which were already
  # the measured dominant fleet cost (quick-task 260814-e7c). Rebuilt from
  # the file at the start of this run; appended to in memory as new lines
  # are written below, so two records with the same id inside one run also
  # deduplicate (not just across runs).
  local _seen_arids=$'\n'
  if [[ -s "${EVENT_LEDGER_FILE}" ]]; then
    while IFS= read -r _arid; do
      [[ -z "${_arid}" ]] && continue
      _seen_arids="${_seen_arids}${_arid}"$'\n'
    done < <(
      EVENT_LEDGER_FILE="${EVENT_LEDGER_FILE}" python3 - <<'PY' 2>/dev/null
import os
p = os.environ.get("EVENT_LEDGER_FILE", "")
try:
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.startswith("API:"):
                continue
            rest = line[4:]
            idx = rest.find("|")
            if idx == -1:
                continue
            print(rest[:idx])
except OSError:
    pass
PY
    )
  fi

  # Enumerate every candidate spool file across every swept directory.
  local -a event_files=()
  local spool_dir event_file
  for spool_dir in "${_spool_dirs[@]}"; do
    for event_file in "${spool_dir}"/*.jsonl; do
      [[ -f "${event_file}" ]] || continue
      event_files+=("${event_file}")
    done
  done

  if [[ "${#event_files[@]}" -eq 0 ]]; then
    info "=== Done. No spool files found. ==="
    return
  fi

  # C-6/attribution: read state.db's sessions columns ONCE for the whole run
  # (not per session, and not one extra query per shadow row — C-10's own
  # requirement) for the --environment flag AND (Plan 03) the shadow
  # readout's db_* fields and legacy-provider comparison. Uses Python's
  # stdlib sqlite3 module directly (no shelling to the sqlite3 CLI, so this
  # script gains no new external-tool precondition), opened read-only via a
  # URI so a missing state.db is never created as a side effect — this is
  # the cron-side shipper, not the in-session hook D-01 restricts.
  # Field separator for _env_map_file: 0x1F (unit separator), NOT a tab.
  # bash's `IFS=$'\t' read` collapses RUNS of IFS-whitespace characters
  # (tab included, regardless of what else is in IFS) into a single
  # delimiter, silently dropping empty fields (e.g. an empty
  # billing_provider between two tabs) and shifting every field after it —
  # measured directly while building the Task 1 shadow-row parser. 0x1F is
  # not a whitespace character, so bash treats every occurrence as a
  # distinct delimiter and empty fields round-trip correctly.
  local _MAP_SEP
  _MAP_SEP=$'\x1f'
  local _env_map_file
  _env_map_file=$(mktemp 2>/dev/null || echo "/tmp/revenium-api-event-env-map.$$")
  # Phase 62 (SUB-05/07/08): the identity-column schema probe is resolved
  # HERE, in bash, into a zero-or-one local passed through the environment
  # as a BOOLEAN — never the SQL text itself (T-62-07). Python below selects
  # between two hard-coded SQL strings on that boolean; a query assembled
  # from an environment variable would be an injection-shaped construct even
  # when the value is one of two literals chosen three lines earlier.
  local _has_user_id_col="0"
  if sessions_has_user_id; then
    _has_user_id_col="1"
  fi
  STATE_DB="${STATE_DB}" ENV_MAP_FILE="${_env_map_file}" HAS_USER_ID_COL="${_has_user_id_col}" python3 - <<'PY' 2>/dev/null || true
import os
import sqlite3

db = os.environ.get("STATE_DB", "")
out = os.environ.get("ENV_MAP_FILE", "")
SEP = "\x1f"
has_user_id_col = os.environ.get("HAS_USER_ID_COL", "0") == "1"

# === SUBSCRIBER_KEY_BUILDER_START (Phase 62, D-01/D-02) ===
# Mirrors resolve_subscriber_id in common.sh (bash) — same rejection rules,
# same "source column verbatim, no allowlist" namespacing (D-06), collapsed
# to two outcomes here (a resolved key, or an empty string covering both
# bash's "none" and "rejected"). This slice is deliberately self-contained
# (its own unsafe-character tuple, its own two sentinel literals, no
# reference to SEP/db/out above) so
# tests/test_phase62_subscriber_key_equivalence.py can exec it standalone
# and prove the SHIPPED Python agrees with the bash resolver, rather than
# testing a hand-copied stand-in — the fixture-fidelity defect class this
# repo has hit five times (CLAUDE.md). D-01 is the precedent this
# duplication follows: classifier.py "deliberately mirrors these paths in
# Python rather than sharing code" with common.sh.
def resolve_subscriber_key(source, user_id):
    # The five characters that can corrupt a transport this key crosses: a
    # pipe (the sessions-row contract elsewhere), tab/CR/LF (this map's own
    # sanitising loop below), and 0x1F — this map's OWN field delimiter
    # (_MAP_SEP above, D-12). One rejection set covers all three transports;
    # common.sh's resolve_subscriber_id rejects the identical five.
    unsafe_chars = ("\t", "\r", "\n", "\x1f", "|")
    # Explicit six-character ASCII whitespace trim, matching bash's
    # [:space:] class exactly (space, tab, LF, CR, VT, FF). Python's default
    # str.strip() ALSO strips 0x1F and U+00A0 (NBSP) — exactly two of the
    # characters this function must instead REJECT — so an implicit .strip()
    # would silently accept an input the bash side rejects.
    ws = (" ", "\t", "\n", "\r", "\x0b", "\x0c")

    def _trim(value):
        value = value if value is not None else ""
        start, end = 0, len(value)
        while start < end and value[start] in ws:
            start += 1
        while end > start and value[end - 1] in ws:
            end -= 1
        return value[start:end]

    source = _trim(source)
    user_id = _trim(user_id)

    if not user_id or user_id == "__revenium_unsafe_user_id__":
        return ""
    if any(ch in user_id for ch in unsafe_chars):
        return ""
    if not source or source == "__revenium_unsafe_source__":
        return ""
    if any(ch in source for ch in unsafe_chars):
        return ""
    return f"{source}:{user_id}"
# === SUBSCRIBER_KEY_BUILDER_END ===

if db and out and os.path.isfile(db):
    try:
        uri = f"file:{db}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            if has_user_id_col:
                # No CASE, no sentinel: the raw column value is selected
                # as-is, and the key builder above applies the rejection
                # rules directly to it — which is what makes this
                # comparable to the bash resolver over the same inputs.
                query = (
                    "SELECT id, COALESCE(source, ''), COALESCE(model, ''), "
                    "COALESCE(billing_provider, ''), COALESCE(input_tokens, 0), "
                    "COALESCE(output_tokens, 0), COALESCE(cache_read_tokens, 0), "
                    "COALESCE(cache_write_tokens, 0), COALESCE(estimated_cost_usd, ''), "
                    "user_id "
                    "FROM sessions"
                )
            else:
                # Constant TEN fields either way (T-62-08): this map also
                # feeds the environment dimension and two delta baselines,
                # and a query that raises is swallowed by the surrounding
                # except below, emptying the map and silently dropping all
                # three. An older Hermes with no user_id column selects the
                # literal empty string in the same tenth position instead
                # of referencing a column that doesn't exist.
                query = (
                    "SELECT id, COALESCE(source, ''), COALESCE(model, ''), "
                    "COALESCE(billing_provider, ''), COALESCE(input_tokens, 0), "
                    "COALESCE(output_tokens, 0), COALESCE(cache_read_tokens, 0), "
                    "COALESCE(cache_write_tokens, 0), COALESCE(estimated_cost_usd, ''), "
                    "'' "
                    "FROM sessions"
                )
            cur = conn.execute(query)
            with open(out, "w", encoding="utf-8") as f:
                for sid, source, model, billing_provider, inp, outp, cread, cwrite, cost, raw_user_id in cur:
                    sid = str(sid) if sid is not None else ""
                    source = str(source) if source is not None else ""
                    model = str(model) if model is not None else ""
                    billing_provider = str(billing_provider) if billing_provider is not None else ""
                    cost = str(cost) if cost is not None else ""
                    if not sid:
                        continue
                    # Resolved from the RAW source/user_id, captured BEFORE
                    # the sanitising loop below mutates `source` — a
                    # sanitised value could fabricate a plausible key from
                    # what should have been refused (T-62-06, the same
                    # collapse-to-one-identity defect Phase 61's review
                    # found). The builder above already refuses every
                    # unsafe character in both inputs, so a non-empty
                    # return is already safe for this transport; it is
                    # written verbatim below, never through the loop that
                    # follows.
                    # raw_user_id is the one column NOT coerced above, and
                    # the key builder assumes str. SQLite column affinity is
                    # advisory: a BLOB (or any non-str) makes the builder
                    # raise, and because the only handler is the try/except
                    # wrapping the WHOLE loop, one bad row aborted map
                    # writing for every REMAINING session that tick -- losing
                    # --environment, baselines and shadow cost for all of
                    # them, not merely subscriber attribution for the bad
                    # row. Coerce like its siblings, and scope the failure to
                    # ONE row so a surprising value degrades to "no
                    # subscriber" instead of truncating the map.
                    # STRICT decode, and reject on failure. An earlier form of
                    # this used errors="replace", which is the Phase 61
                    # __revenium_unsafe_source__ defect repeating: replacement
                    # maps every undecodable byte to U+FFFD, so two DIFFERENT
                    # actors whose ids differ only in invalid bytes collapse to
                    # ONE subscriber id and are metered as the same person --
                    # permanently, on rows that cannot be amended. A sanitising
                    # conversion must never manufacture an identity; an
                    # undecodable value has no knowable actor, so it resolves to
                    # none.
                    if isinstance(raw_user_id, (bytes, bytearray)):
                        try:
                            raw_user_id = raw_user_id.decode("utf-8")
                        except (UnicodeDecodeError, Exception):
                            raw_user_id = ""
                    elif raw_user_id is not None and not isinstance(raw_user_id, str):
                        raw_user_id = str(raw_user_id)
                    try:
                        subscriber_key = resolve_subscriber_key(source, raw_user_id)
                    except Exception:
                        subscriber_key = ""
                    for bad in ("\t", "\n", "\r", SEP):
                        sid = sid.replace(bad, "_")
                        source = source.replace(bad, "_")
                        model = model.replace(bad, "_")
                        billing_provider = billing_provider.replace(bad, "_")
                        cost = cost.replace(bad, "_")
                    f.write(
                        SEP.join([sid, source, model, billing_provider,
                                  str(inp), str(outp), str(cread), str(cwrite), cost,
                                  subscriber_key])
                        + "\n"
                    )
    except Exception:
        pass
PY

  # Phase 32 Plan 03 (C-10): this run's shadow-row accumulator, read back
  # once at the end of the loop below to build the per-platform aggregate.
  # Only created (and only ever written to) in shadow mode.
  local _shadow_run_file=""
  if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
    _shadow_run_file=$(mktemp 2>/dev/null || echo "/tmp/revenium-api-event-shadow-run.$$")
  fi

  # Shadow memo (see _shadow_memo_build_plan): one plan line per spool file,
  # in loop order, read by index at the top of every iteration before any
  # `continue`, so it cannot fall out of step with event_files.
  local shadow_memo_enabled="false" shadow_memo_idx=0 shadow_memo_hits=0 shadow_memo_tick_ts=""
  local shadow_memo_plan=() _shadow_memo_files="" _shadow_memo_planf="" _shadow_memo_hitsf="" _shadow_memo_newf=""
  _shadow_memo_capture=""
  if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
    case "${REVENIUM_REPORTER_MEMO:-enabled}" in
      disabled|off|false|0) ;;
      *)
        _shadow_memo_files="$(mktemp 2>/dev/null || true)"
        _shadow_memo_planf="$(mktemp 2>/dev/null || true)"
        _shadow_memo_hitsf="$(mktemp 2>/dev/null || true)"
        _shadow_memo_newf="$(mktemp 2>/dev/null || true)"
        _shadow_memo_capture="$(mktemp 2>/dev/null || true)"
        if [[ -n "${_shadow_memo_files}" && -n "${_shadow_memo_planf}" && -n "${_shadow_memo_hitsf}" \
              && -n "${_shadow_memo_newf}" && -n "${_shadow_memo_capture}" ]] \
          && printf '%s\n' "${event_files[@]}" > "${_shadow_memo_files}" \
          && _shadow_memo_build_plan "${_shadow_memo_files}" "${_shadow_memo_planf}"; then
          local _shadow_memo_line
          while IFS= read -r _shadow_memo_line; do
            shadow_memo_plan+=("${_shadow_memo_line}")
          done < "${_shadow_memo_planf}"
          shadow_memo_tick_ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
          shadow_memo_enabled="true"
        else
          _shadow_memo_capture=""
        fi
        ;;
    esac
  fi

  for event_file in "${event_files[@]}"; do
    # Shadow memo: consume this file's plan line first, unconditionally.
    local shadow_memo_line="" sm_kind="" sm_path="" sm_sid="" sm_a="" sm_b="" sm_row=""
    if [[ "${shadow_memo_enabled}" == "true" ]]; then
      shadow_memo_line="${shadow_memo_plan[${shadow_memo_idx}]:-}"
      ((shadow_memo_idx++)) || true
      if [[ -n "${shadow_memo_line}" ]]; then
        IFS=$'\x1f' read -r sm_kind sm_path sm_sid sm_a sm_b sm_row <<< "${shadow_memo_line}"
      fi
    fi
    # Hit: this spool file produced a legacy-owned comparison row last tick
    # and nothing that row is computed from has changed. Do what that pass
    # did -- the same log line, the same counters, the same row (this tick's
    # timestamp) -- without re-deriving it. For an H line sm_a is the
    # platform and sm_b the duplicate-event count; for an M line sm_a is the
    # key recorded if this pass turns out to be recordable.
    if [[ "${sm_kind}" == "H" && "${sm_path}" == "${event_file}" && "${sm_b}" =~ ^[0-9]+$ ]]; then
      ((legacy_skipped_sessions++)) || true
      ((dup_skipped_events += sm_b)) || true
      info "shadow: ${sm_sid} is legacy-owned (D-09) — computing would-be rows for comparison, shipping nothing"
      printf '%s,"ts":"%s"}\n' "${sm_row}" "${shadow_memo_tick_ts}" >> "${EVENT_SHADOW_REPORT_FILE}" 2>/dev/null
      [[ -n "${_shadow_run_file}" ]] && printf '%s,"ts":"%s"}\n' "${sm_row}" "${shadow_memo_tick_ts}" >> "${_shadow_run_file}"
      ((shadow_memo_hits++)) || true
      printf '%s\n' "${event_file}" >> "${_shadow_memo_hitsf}"
      continue
    fi
    local sm_dup_start="${dup_skipped_events}"

    # --- Peek: one pass to learn this file's owning sid, event count, and
    # oldest event timestamp — cheap enough to do once per session file and
    # needed before any directory resolution below (which is keyed on sid).
    local peek
    peek=$(EVENT_FILE="${event_file}" python3 - <<'PY' 2>/dev/null
import json
import os

event_file = os.environ.get("EVENT_FILE", "")
sid = ""
count = 0
min_ts = None
max_ts = None
platform = ""
try:
    with open(event_file, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or len(line) > 4096:
                continue
            try:
                r = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(r, dict):
                continue
            r_sid = r.get("sid") or ""
            arid = r.get("api_request_id") or ""
            if not r_sid or not arid:
                continue
            if not sid:
                sid = r_sid
            count += 1
            # Phase 32 Plan 03 (C-10): first record's platform value — needed
            # even for a session that turns out held/legacy-skipped, so the
            # shadow readout can still bucket it by platform.
            if not platform:
                p = r.get("platform") or ""
                for bad in ("\n", "\r"):
                    p = p.replace(bad, "_")
                platform = p
            try:
                ts = float(r.get("ts"))
            except (TypeError, ValueError):
                continue
            if min_ts is None or ts < min_ts:
                min_ts = ts
            # The file's NEWEST event ts, upper edge of the skill-timeline
            # window below. Without it a bounded query spends its whole row
            # budget on skill calls made AFTER every event in this file.
            if max_ts is None or ts > max_ts:
                max_ts = ts
except OSError:
    pass
print(f"SID={sid}")
print(f"COUNT={count}")
print(f"MIN_TS={min_ts if min_ts is not None else ''}")
print(f"MAX_TS={max_ts if max_ts is not None else ''}")
print(f"PLATFORM={platform}")
PY
    )

    local sid count min_ts max_ts platform
    sid=$(echo "${peek}" | sed -n 's/^SID=//p' | head -1)
    count=$(echo "${peek}" | sed -n 's/^COUNT=//p' | head -1)
    min_ts=$(echo "${peek}" | sed -n 's/^MIN_TS=//p' | head -1)
    max_ts=$(echo "${peek}" | sed -n 's/^MAX_TS=//p' | head -1)
    platform=$(echo "${peek}" | sed -n 's/^PLATFORM=//p' | head -1)

    [[ -z "${sid}" ]] && continue
    [[ -z "${count}" || "${count}" == "0" ]] && continue

    # Per-session shadow-row state, reset every iteration. `session_gate`
    # is what stops this session on THIS tick; `session_legacy_owned` is a
    # permanent property recorded independently so it cannot be lost when a
    # later gate overwrites the gate label.
    local session_gate="shipped"
    local session_legacy_owned=false

    # One profile per process, checked before anything else for the session:
    # a session (or a session whose root) another profile owns is that
    # profile's to report, under its own credentials and consent. No owner
    # record is claimed, no shadow row written, nothing shipped or ledgered;
    # it is counted in the Done line. The directories and root resolved here
    # are reused below rather than resolved again.
    local session_markers_dir
    session_markers_dir="$(resolve_markers_dir "${sid}")"
    [[ -z "${session_markers_dir}" ]] && session_markers_dir="${MARKERS_DIR}"
    local root_sid
    root_sid="$(get_root_session_id "${sid}")"
    [[ -z "${root_sid}" ]] && root_sid="${sid}"
    local root_markers_dir
    if [[ "${root_sid}" == "${sid}" ]]; then
      root_markers_dir="${session_markers_dir}"
    else
      root_markers_dir="$(resolve_markers_dir "${root_sid}")"
      [[ -z "${root_markers_dir}" ]] && root_markers_dir="${MARKERS_DIR}"
    fi
    if markers_dir_is_other_profile "${session_markers_dir}" \
       || markers_dir_is_other_profile "${root_markers_dir}"; then
      ((other_profile_skipped_sessions++)) || true
      continue
    fi

    # D-09 partition: session-level skip, checked BEFORE the settle gate —
    # this is the whole of the no-overlap guarantee between the two paths.
    #
    # D-09 is a SHIPPING guard, and shadow mode does not ship. In live mode
    # the skip is absolute: the legacy path owns this session, so returning
    # here is what makes the two paths partition disjointly. In shadow mode
    # returning here would destroy the stage's entire purpose. Legacy is
    # still actively billing during shadow, so EVERY session lands in the
    # HERMES: ledger within a tick; skipping them all leaves every event-side
    # field zero and coverage_ratio pinned at 0.0000 forever, and no
    # per-field equivalence can ever be measured (C-10's own requirement,
    # and plan 32-05's stated deliverable).
    #
    # So in shadow we record the gate and fall THROUGH to enrichment. This is
    # safe by construction rather than by care: the mode check immediately
    # before the CLI invocation below already suppresses both the call and
    # the ledger append, so a fallen-through session cannot ship or be
    # recorded no matter what it computes. Its row is tagged "legacy_skip",
    # which still tells the operator it would not have shipped in live mode.
    if grep -q "^HERMES:${sid}:" "${LEDGER_FILE}" 2>/dev/null; then
      ((legacy_skipped_sessions++)) || true
      if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
        # Ownership is permanent and is recorded in its own field, so it
        # survives a tick on which some other gate (held, no_valid_events)
        # is the thing that actually stopped this session.
        session_legacy_owned=true
        session_gate="legacy_skip"
        info "shadow: ${sid} is legacy-owned (D-09) — computing would-be rows for comparison, shipping nothing"
      else
        # quick-260817-tfe (OWN-01 migration): BACKFILL the durable ownership
        # record before the existing skip. This is the migration path for the
        # majority of pre-existing sessions, and it is already the correct
        # outcome for the dual-ledger row of the resolution table, since
        # legacy wins there too. Best-effort: a failure to write the record
        # changes nothing here — the skip below is unconditional.
        local _bf_dual="false"
        local _bf_baseline=0
        if [[ -s "${EVENT_LEDGER_FILE}" ]] && grep -qF "|${sid}|" "${EVENT_LEDGER_FILE}" 2>/dev/null; then
          # Rows in BOTH ledgers — the incident session's own on-disk shape,
          # and evidence of a past double-bill.
          _bf_dual="true"
          # The catch-up baseline, computed from the SAME quantity
          # hermes-report.sh derives its total_tokens from (input + output in
          # state.db), so the record this side writes is interchangeable with
          # the one the legacy side would have written. Without it, a
          # dual-ledger session claimed from THIS direction would leave the
          # legacy path measuring its first post-claim delta from a stale
          # HERMES: line and re-billing tokens the event path already metered
          # — the exact defect the baseline exists to close, reachable
          # whenever this script reaches the session first (an out-of-band
          # invocation, or a tick whose legacy stage failed).
          if [[ -f "${_env_map_file}" ]]; then
            _bf_baseline=$(awk -F"${_MAP_SEP}" -v s="${sid}" '$1==s{print $5+$6; exit}' "${_env_map_file}" 2>/dev/null)
          fi
          [[ "${_bf_baseline}" =~ ^[0-9]+$ ]] || _bf_baseline=0
        fi
        local _bf_output=""
        _bf_output=$(_claim_session_owner "${sid}" "legacy" "${_bf_baseline}") || _bf_output=""
        local _bf_created
        _bf_created=$(printf '%s\n' "${_bf_output}" | sed -n 's/^CLAIMED=//p' | head -1)
        # Gated on the primitive's created flag so it fires exactly ONCE per
        # record. A dual-ledger session is a PERMANENT on-disk state matching
        # every tick forever; an ungated warn here is the unbounded per-tick
        # warn this repo has already paid 9,039,937 lines for.
        if [[ "${_bf_dual}" == "true" && "${_bf_created}" == "true" ]]; then
          local _bf_safe_sid="${sid//[^A-Za-z0-9_:.-]/_}"
          warn "dual-ledger session claimed for the legacy path: session=${_bf_safe_sid} baseline=${_bf_baseline} — rows exist in BOTH the HERMES: and API: ledgers (evidence of a past double-bill); legacy retains ownership and its delta baseline is reset to the session's current total, so the overlap is never re-billed"
        fi
        info "skipping ${sid} — already owned by the legacy HERMES: ledger (D-09 partition)"
        continue
      fi
    fi

    local ready_dir
    ready_dir="$(_ready_dir_for_markers_dir "${session_markers_dir}")"

    local session_jobs_ledger
    session_jobs_ledger="$(_jobs_ledger_for_markers_dir "${session_markers_dir}")"

    local has_sentinel=false
    [[ -e "${ready_dir}/${sid}" ]] && has_sentinel=true

    local join_mode
    if [[ "${has_sentinel}" == "true" ]]; then
      join_mode="join"
    else
      local age=0
      if [[ -n "${min_ts}" ]]; then
        age=$(NOW="${now}" MIN_TS="${min_ts}" python3 -c "
import os
try:
    now = float(os.environ.get('NOW', '0'))
    min_ts = float(os.environ.get('MIN_TS', '0'))
    print(max(0, int(now - min_ts)))
except Exception:
    print(0)
" 2>/dev/null || echo 0)
      fi
      if [[ "${age}" -lt "${REVENIUM_CRON_SETTLE_SECONDS}" ]]; then
        # T-32-10: logged ONCE per session per tick, never per record — the
        # measured precedent (9M lines/27 days from an ungated per-tick warn)
        # is exactly why this line lives here, outside any per-record loop.
        info "holding ${sid} — awaiting plugin sentinel (age=${age}s < settle=${REVENIUM_CRON_SETTLE_SECONDS}s, events=${count})"
        ((held_sessions++)) || true
        if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
          # "held" is genuinely what stopped it this tick and enrichment
          # truly cannot run without a marker, so the event fields ARE
          # legitimately zero here — but ownership rides along separately.
          _emit_shadow_row "${sid}" "held" "${platform}" "" "${session_legacy_owned}"
        fi
        continue
      fi
      # C-5b / C-6 point 3: aged out with no sentinel — ship unclassified,
      # exactly the zero-marker fallback backward-compat guarantee. Do NOT
      # read the markers file in this mode even if one happens to exist.
      join_mode="unclassified"
    fi

    # Attribution flags resolved ONCE per session (not per event), mirroring
    # hermes-report.sh's own per-session-loop cost discipline. root_sid and
    # root_markers_dir were resolved by the ownership check above.
    local root_trace_type=""
    if [[ "${TRACE_TYPE_CLI_CAPABLE}" == "true" ]]; then
      root_trace_type=$(
        ROOT_SID="${root_sid}" MARKERS_DIR="${root_markers_dir}" python3 - <<'PY' 2>/dev/null
import json, os
from pathlib import Path
root_sid = os.environ.get('ROOT_SID', '')
markers_dir = os.environ.get('MARKERS_DIR', '')
latest_type = ""
if root_sid and markers_dir:
    marker_path = Path(markers_dir) / f"{root_sid}.jsonl"
    if marker_path.exists():
        try:
            with open(marker_path, 'r', encoding='utf-8') as fh:
                for line in fh:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    if rec.get('kind') == 'job':
                        jt = rec.get('job_type')
                        if isinstance(jt, str) and jt:
                            for bad in ('\n', '\r'):
                                jt = jt.replace(bad, '_')
                            latest_type = jt
        except OSError:
            pass
print(latest_type)
PY
      )
      root_trace_type="${root_trace_type//[^A-Za-z0-9_-]/_}"
      root_trace_type="${root_trace_type:0:128}"
      [[ -z "${root_trace_type}" ]] && root_trace_type="uncategorized"
    fi

    # --trace-name, resolved ONCE per session from the ROOT's marker file by the
    # same helper the legacy reporter uses, so a session's legacy and event rows
    # carry one name. Absent (not empty) when the trace has nothing to name it
    # by, and when the CLI lacks the flag.
    local root_trace_name=""
    if [[ "${TRACE_NAME_CLI_CAPABLE}" == "true" ]]; then
      root_trace_name="$(resolve_trace_name_at "${root_markers_dir}/${root_sid}.jsonl" "${root_sid}")"
    fi

    local source_env=""
    if [[ -f "${_env_map_file}" ]]; then
      source_env=$(awk -F"${_MAP_SEP}" -v s="${sid}" '$1==s{print $2; exit}' "${_env_map_file}" 2>/dev/null)
    fi

    # Subscriber attribution (Phase 62, SUB-05/07/08). Looked up ONCE PER
    # SESSION, beside the environment lookup above, on the map's 10th
    # column — the subscriber is a per-session property, like environment,
    # not a per-record one. Gated on the capability probe so an older CLI
    # does no work here at all.
    local subscriber_key=""
    if [[ "${SUBSCRIBER_CLI_CAPABLE}" == "true" && -f "${_env_map_file}" ]]; then
      subscriber_key=$(awk -F"${_MAP_SEP}" -v s="${sid}" '$1==s{print $10; exit}' "${_env_map_file}" 2>/dev/null)
    fi

    # Subscriber-email attribution (Phase 63, SUB-06/D-01/D-02/D-04/D-06):
    # the wire-pair transform, on the BASH side, immediately after the
    # lookup above and BEFORE any per-record use of subscriber_key below.
    # Calls the SAME common.sh chokepoint hermes-report.sh's own
    # per-session call site uses (resolve_subscriber_wire_pair) -- one
    # helper owns the permanent wire format for all four emission sites,
    # which is exactly the divergence class Phase 62 D-01/D-02 needed an
    # equivalence test for. subscriber_key is rewritten IN PLACE with the
    # wire id (verbatim for a non-email key or in plaintext mode; the
    # obfuscated hash for an email-source key under obfuscation), so every
    # line below this point that reads subscriber_key already sees the
    # wire value. Deliberately NOT touching the Python resolve_subscriber_key
    # mirror inside the heredoc further down this file, and NOT adding
    # hashing there: doing the transform here, once, on the bash side is
    # the whole reason tests/test_phase62_subscriber_key_equivalence.py's
    # proof that the bash and Python key builders agree over the full
    # input space stays valid untouched by this plan.
    local subscriber_email=""
    if [[ -n "${subscriber_key}" ]]; then
      local _subscriber_wire_pair
      _subscriber_wire_pair="$(resolve_subscriber_wire_pair "${subscriber_key}" "${SUBSCRIBER_EMAIL_MODE}")"
      subscriber_key="${_subscriber_wire_pair%%|*}"
      subscriber_email="${_subscriber_wire_pair#*|}"
    fi

    local markers_file="${session_markers_dir}/${sid}.jsonl"

    # --- Enrich: read the event file (and, in join mode, the markers file)
    # once each, join per event, and emit one pipe-delimited row per
    # shippable event. Contract C-4/T-32-08: pipe/newline/CR stripped and
    # length-capped on every field before it crosses the row boundary.
    # Ticket attribution (CLI 1.5.0). Resolved ONCE per session, not per event:
    # a kanban run maps to exactly one session, so unlike _skill_for(ts) — which
    # is genuinely per-call — there is nothing here that varies across a
    # session's events. One lookup, stamped on every row.
    local _ticket_id=""
    if [[ "${TICKET_CLI_CAPABLE}" == "true" ]]; then
      _ticket_id="$(resolve_session_ticket "${sid}")"
    fi

    local rows
    rows=$(
      EVENT_FILE="${event_file}" \
      MARKERS_FILE="${markers_file}" \
      JOIN_MODE="${join_mode}" \
      SID="${sid}" \
      IS_ROOT="$([[ "${root_sid}" == "${sid}" ]] && echo 1 || echo 0)" \
      JOBS_LEDGER="${session_jobs_ledger}" \
      SKILL_CAPABLE="${SKILL_CLI_CAPABLE}" \
      TICKET_ID="${_ticket_id}" \
      MIN_EVENT_TS="${min_ts}" \
      MAX_EVENT_TS="${max_ts}" \
      SKILL_LOCK_FILE="${HERMES_HOME}/skills/.hub/lock.json" \
      STATE_DB="${STATE_DB}" \
      python3 - <<'PY' 2>/dev/null
import bisect
import json
import os
import sqlite3
from datetime import datetime, timezone

event_file = os.environ.get("EVENT_FILE", "")
markers_file = os.environ.get("MARKERS_FILE", "")
join_mode = os.environ.get("JOIN_MODE", "unclassified")
# Root vs subagent as the caller loop computed it (root_sid == sid).
# Used only as a fast negative -- see _is_confirmed_root below for why
# it is NOT sufficient on its own.
IS_ROOT = os.environ.get("IS_ROOT", "0") == "1"
state_db = os.environ.get("STATE_DB", "")
session_id = os.environ.get("SID", "")
jobs_ledger = os.environ.get("JOBS_LEDGER", "")


def _iso(ts):
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return ""


def _clean(s, cap=128):
    s = s or ""
    for bad in ("|", "\n", "\r"):
        s = s.replace(bad, "_")
    return s[:cap]


def _infer_provider(model_lc):
    if "claude" in model_lc or "anthropic" in model_lc:
        return "anthropic"
    family = _family_provider(model_lc)
    if family:
        return family
    if "gemini" in model_lc:
        return "google"
    if "deepseek" in model_lc:
        return "deepseek"
    if "llama" in model_lc or "mistral" in model_lc:
        return "meta"
    return "unknown"


def _family_provider(model_lc):
    # Same name cleaning and token list as common.sh input_includes_cache_read
    # and hermes-report.sh's _infer_provider, so a guessed openai or xai row
    # gets the same input on both send paths.
    name = model_lc.rsplit("/", 1)[-1]
    if name.startswith("ft:"):
        name = name[len("ft:"):]
    for prefix in ("global.", "anthropic.", "openai.", "google.", "x-ai."):
        if name.startswith(prefix):
            name = name[len(prefix):]
    if name.startswith("grok-"):
        return "xai"
    if name in ("o1", "o3", "o4") or name.startswith(("gpt-", "chatgpt-", "o1-", "o3-", "o4-")):
        return "openai"
    return None


_ROUTING_LAYER_NAMES = {"openrouter", "bedrock", "custom", "none", "unknown", ""}


def _model_alias(model):
    # REVENIUM_MODEL_ALIASES: comma-separated alias=provider/model pairs, the
    # same contract hermes-report.sh's _clean_model_name honours. Returns
    # (provider, model) for a matched alias; None when the model is not an
    # alias. A target with an empty side of its `/` is malformed and skipped.
    # The model gets _clean_model_name's prefix strip, so one mapping ships one
    # --model from both reporters. A bare target's provider is inferred from
    # the target BEFORE that strip, as hermes-report.sh's _infer_provider does:
    # `anthropic.` in `anthropic.sonnet-5-5` is the provider cue.
    m_lc = (model or "").strip().lower()
    for pair in os.environ.get("REVENIUM_MODEL_ALIASES", "").split(","):
        alias, sep, target = pair.partition("=")
        target = target.strip()
        prov, slash, bare = target.partition("/")
        prov, bare = prov.strip(), bare.strip()
        if not (sep and alias.strip() and target) or (slash and not (prov and bare)):
            continue
        if alias.strip().lower() != m_lc:
            continue
        name = bare if slash else target
        for prefix in ("global.", "anthropic.", "openai.", "google.", "x-ai."):
            if name.startswith(prefix):
                name = name[len(prefix):]
        return (prov, name) if slash else (_infer_provider(target.lower()), name)
    return None


def _resolve_provider(provider_raw, response_model):
    # Contract C-7: verbatim, unless the field names a ROUTING layer rather
    # than a model provider — in which case derive the model provider from
    # response_model, the same mapping the retired hermes-report.sh heredoc
    # used, with a strictly better input (the model that actually served).
    p_lc = (provider_raw or "").strip().lower()
    is_routing = p_lc in _ROUTING_LAYER_NAMES or "litellm" in p_lc
    if not is_routing:
        return provider_raw or ""
    return _infer_provider((response_model or "").lower())


_STOP_REASON_MAP = {
    "stop": "END", "end_turn": "END",
    "tool_calls": "TOOL_CALL", "tool_use": "TOOL_CALL",
    "length": "TOKEN_LIMIT", "max_tokens": "TOKEN_LIMIT",
    "content_filter": "CONTENT_FILTER",
}


def _stop_reason(finish_reason):
    # Closed allowlist; anything unrecognised/empty/absent maps to END (the
    # constant the legacy path always shipped) so an unexpected provider
    # value can never strand a record via CLI rejection.
    return _STOP_REASON_MAP.get((finish_reason or "").strip().lower(), "END")


def _is_confirmed_root(sid):
    """POSITIVE evidence that `sid` is a root session, not merely the absence
    of evidence that it is not.

    `get_root_session_id` fails OPEN by contract: it returns the INPUT sid when
    state.db is missing, when sqlite errors, and — the case that matters here —
    when the sessions table simply has no row for this session. So the caller's
    `root_sid == sid` cannot distinguish "genuinely root" from "could not
    tell". That is harmless for --squad-role, which is a label, but not for
    --agentic-job-id: a subagent whose ancestry failed to resolve would be
    treated as root, and if its own marker file happens to carry a job marker
    (a pre_tool_call CANCELLED marker, say) the resolved owner would ship —
    referencing a job row JOB-02 never created.

    So require the row to EXIST and its parent_session_id to be NULL. Every
    other outcome — no row, no table, no column, unreadable db — returns False
    and the flag is simply omitted, which is byte-identical to the behaviour
    before the resolution pass existed. Omitting a dimension is recoverable;
    asserting a wrong one is not.
    """
    if not sid or not state_db or not os.path.isfile(state_db):
        return False
    try:
        uri = "file:%s?mode=ro" % state_db
        with sqlite3.connect(uri, uri=True) as conn:
            row = conn.execute(
                "SELECT parent_session_id FROM sessions WHERE id = ?", (sid,)
            ).fetchone()
    except Exception:
        return False
    return row is not None and row[0] is None


IS_ROOT_CONFIRMED = IS_ROOT and _is_confirmed_root(session_id)


def _created_job_ids(path):
    """Job ids this host has actually CREATED, from the same ledger
    hermes-report.sh writes (`JOB:<id>:created:<ts>`) and greps with
    `^JOB:<id>:created:`.

    Why this gate exists (regression found in production 2026-09-17, one day
    after the owning_job_id pass shipped). `hermes-report.sh` is the ONLY
    creator of job rows, and it is the only caller that passes --name/--type.
    Once this path also began sending --agentic-job-id, the two became a race:
    when a transaction carrying an id Revenium has not seen arrives FIRST, the
    platform auto-creates a bare job row, and hermes-report.sh's later
    `jobs create` gets a 409 -- which it treats as success by design (D-09) and
    ledgers. The name and type are then dropped silently and permanently
    (`revenium jobs update` can restore a name, but has no --type at all).

    Observed both ways within hours: create winning by 4m40s kept the metadata;
    an event winning by 9s lost it. 4 of the 5 jobs created that day lost it.

    So: only ever attribute to a job that already EXISTS locally. An event that
    arrives before its job is created simply ships without the id -- byte
    identical to this path's behaviour before the pass existed, so no revenue
    and no event is lost, only the optional dimension, and only until the job
    lands. Never defer the EVENT itself on this: a job that is never created
    (a markerless session) would strand its events forever.
    """
    ids = set()
    if not path or not os.path.isfile(path):
        return ids
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                # Split bounded: an id cannot contain ':' (the ledger's own
                # delimiter), which is what makes hermes-report.sh's
                # `^JOB:<id>:created:` grep well-defined in the first place.
                parts = line.strip().split(":", 3)
                if len(parts) >= 3 and parts[0] == "JOB" and parts[2] == "created":
                    ids.add(parts[1])
    except OSError:
        pass
    return ids


CREATED_JOB_IDS = _created_job_ids(jobs_ledger)


# --- Load markers for the temporal join (C-5).
# Task markers drive the join. Job markers are NOT part of it — they are read
# into a SEPARATE list purely to resolve ownership below, and must never enter
# `markers` (and so never `window_markers`), because that list is what bisects
# the join for task_type/operation_type: a non-task record in it would move
# attribution for every event on the session.
markers = []
job_positions = []
if join_mode == "join" and markers_file and os.path.isfile(markers_file):
    REQUIRED = ("muid", "ts", "sid", "task_type", "operation_type")
    try:
        with open(markers_file, "r", encoding="utf-8") as fh:
            for file_pos, line in enumerate(fh):
                line = line.rstrip("\n")
                if not line or len(line) > 4096:
                    continue
                try:
                    m = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(m, dict):
                    continue
                if m.get("kind") is not None:
                    # A job marker. The REQUIRED task-marker key check below
                    # must NOT be applied to it — a job marker carries no
                    # muid/task_type/operation_type and would fail it.
                    if m.get("kind") == "job":
                        job_id = _clean(m.get("agentic_job_id") or "", 128)
                        # Only the FIRST marker per id is an ownership boundary.
                        # A CANCELLED re-judge appends a second marker for the
                        # same id at the end of the file; counting it would move
                        # later task markers onto that job. Mirrors
                        # hermes-report.sh's pass -- the two must agree.
                        if job_id and all(jp[1] != job_id for jp in job_positions):
                            job_positions.append((
                                file_pos,
                                job_id,
                                _clean(m.get("job_name") or "", 256),
                                _clean(m.get("job_type") or "", 128),
                            ))
                    continue
                if not all(k in m for k in REQUIRED):
                    continue
                try:
                    m["ts"] = float(m["ts"])
                except (TypeError, ValueError):
                    continue
                m["_file_pos"] = file_pos
                markers.append(m)
    except OSError:
        pass

# --- Deferred owning_job_id resolution, ported VERBATIM in semantics from
# hermes-report.sh's own pass (the "Phase 9 (D-11, D-12)" block).
#
# Primary rule (D-08): a task marker is owned by the FIRST job marker whose
# FILE POSITION is greater than the task marker's — job markers are written at
# arc end and claim the task markers above them.
#
# Fallback (TRACE-FIX 2026-06-25): a task marker with NO later job marker binds
# to the NEAREST PRECEDING one instead. The classifier writes at most ONE job
# marker per session, early, so in long-lived sessions the remaining task
# markers accumulate BELOW it and the forward-only rule stranded them.
#
# FILE POSITION, not timestamp, and deliberately so: session ownership can flip
# between the legacy and event paths mid-session, and a timestamp rule here
# would disagree with the legacy pass on the same file — splitting one
# session's transactions across job ids depending on which path shipped which
# slice. The two paths must resolve ownership identically.
#
# This also answers the ordering hazard on its own: task markers are written
# ~14s BEFORE job inference completes, so a job marker is routinely written
# AFTER the task markers it owns. Resolving at report time, from file order,
# means the job id need not have existed when the task marker was written.
for m in markers:
    task_pos = m.get("_file_pos", 0)
    owner = ""
    for job_pos, job_id, _job_name, _job_type in job_positions:
        if job_pos > task_pos:
            owner = job_id
            break
    if not owner:
        for job_pos, job_id, _job_name, _job_type in reversed(job_positions):
            if job_pos < task_pos:
                owner = job_id
                break
    m["owning_job_id"] = owner
markers.sort(key=lambda m: m["ts"])

# Contract C-5a: GUARDRAIL records are classification bookkeeping, always
# paired microseconds apart with a CHAT record carrying the IDENTICAL
# task_type. Excluding them from the window-BOUNDARY list (they are still
# read and validated above) means a real API call — which is always chat
# completion work on this event path — lands on the CHAT window, including
# events preceding the pair entirely (D-14's backward extension then reaches
# the CHAT window rather than GUARDRAIL's degenerate one). Falls back to the
# unfiltered list only if that would leave nothing to attribute to.
window_markers = [m for m in markers if m.get("operation_type") != "GUARDRAIL"]
if not window_markers:
    window_markers = markers
marker_ts = [m["ts"] for m in window_markers]


def _attribution_for(ts):
    if not window_markers:
        return "unclassified", "CHAT", "", ""
    idx = bisect.bisect_right(marker_ts, ts) - 1
    if idx < 0:
        idx = 0
    m = window_markers[idx]
    task_type = _clean(m.get("task_type") or "unclassified", 128)
    operation_type = _clean(m.get("operation_type") or "CHAT", 32)
    trace_id = _clean(m.get("trace_id") or "", 256)
    # A marker's OWN agentic_job_id is only ever populated on a subagent
    # session, and it names the ROOT's job -- so it wins, unchanged, exactly as
    # it did before the resolution pass existed.
    #
    # Otherwise fall back to the resolved owner, but ONLY on a CONFIRMED
    # root session (see _is_confirmed_root -- the caller's root_sid == sid
    # test alone fails OPEN and would treat an unresolvable subagent as
    # root).
    # hermes-report.sh is explicit that a subagent's own owning id must NEVER
    # ship: JOB-02 suppresses the job create for subagents, so the id would
    # orphan-reference a Revenium job row that does not exist. Mirroring that
    # refusal here keeps the two paths' wire output identical for the same
    # session.
    agentic_job_id = _clean(m.get("agentic_job_id") or "", 128)
    if not agentic_job_id and IS_ROOT_CONFIRMED:
        _owner = _clean(m.get("owning_job_id") or "", 128)
        # Only attribute to a job hermes-report.sh has already created -- see
        # _created_job_ids for the production race this closes. Deliberately
        # NOT applied to the marker's own agentic_job_id above: that is this
        # path's pre-existing subagent behaviour, it predates the resolution
        # pass, and test_phase32_temporal_join pins it.
        if _owner in CREATED_JOB_IDS:
            agentic_job_id = _owner
    return task_type, operation_type, trace_id, agentic_job_id


# --- Skill timeline (CLI 1.4.0 attribution) -------------------------------
# Signal: Hermes records skill tool calls as ordinary `messages` rows —
# tool_name in (skill_view, skill_manage, skills_list) — whose payload is JSON
# carrying {"name": "<skill>"}.
#
# One query for the whole session, bisected per event below. NOT one resolver
# subprocess per record: this heredoc already runs once per session file, and
# a python3 spawn per API call would be a spawn-cost regression on what is
# about to be the primary billing path.
#
# Read-only URI, matching the env-map query this script already uses: a
# missing state.db must never be created as a side effect.
skill_ts = []
skill_info = []
if os.environ.get("SKILL_CAPABLE") == "true":
    _db = os.environ.get("STATE_DB", "")
    _sid = os.environ.get("SID", "")
    _raw = []
    # The row budget is spent RELATIVE TO THIS SPOOL FILE, not on the
    # session's newest rows. Two queries:
    #
    #   WINDOW  the rows inside [oldest event, newest event] of this file,
    #           newest first. Both edges matter. Bounding only below lets
    #           skill calls made after every event in the file evict the ones
    #           that can actually be selected; bounding only above lets a
    #           long-lived session do the same from the other direction.
    #   ANCHOR  the rows immediately before the window, for events that
    #           precede its first row. 25 deep, not 1: the nearest row may
    #           carry a payload that will not parse, and a depth-1 anchor
    #           would resolve the whole file to no skill instead of falling
    #           through. 25 is the depth hermes-report.sh's resolver uses.
    #
    # The window fetches one row more than it keeps. `len(rows) == cap` cannot
    # tell a full window from a cut one, and reading a complete window as
    # truncated withholds attribution that was available; the extra row is the
    # detector, and is discarded rather than used. When it does come back, the
    # rows dropped are the OLDEST in-window ones — exactly the predecessors of
    # this file's earlier events — so `_window_floor_ts` marks where the
    # timeline stops being trustworthy and `_skill_for` returns silence below
    # it. An absent dimension is recoverable from the transcript later; a
    # confidently wrong one is indistinguishable from a real observation.
    #
    # MIN_EVENT_TS / MAX_EVENT_TS come from the peek pass that already walked
    # this file. If they are absent or unparseable the query falls back to the
    # unbounded form: fail open to the previous behaviour, never to no
    # timeline at all.
    _window_floor_ts = None
    _min_event_ts = None
    try:
        _min_event_ts = float(os.environ.get("MIN_EVENT_TS") or "")
    except (TypeError, ValueError):
        _min_event_ts = None
    _max_event_ts = None
    try:
        _max_event_ts = float(os.environ.get("MAX_EVENT_TS") or "")
    except (TypeError, ValueError):
        _max_event_ts = None
    if _min_event_ts is not None and _max_event_ts is None:
        _max_event_ts = _min_event_ts
    if _db and _sid and os.path.isfile(_db):
        _sel = ("SELECT tool_name, COALESCE(content, tool_calls), timestamp "
                "FROM messages WHERE session_id = ? AND tool_name IN "
                "('skill_view','skill_manage','skills_list') ")
        try:
            with sqlite3.connect(f"file:{_db}?mode=ro", uri=True) as _conn:
                if _min_event_ts is None:
                    _raw = _conn.execute(
                        _sel + "ORDER BY timestamp DESC LIMIT 500", (_sid,)
                    ).fetchall()
                else:
                    # WINDOW: 501 fetched, 500 kept. See the block comment.
                    _raw = _conn.execute(
                        _sel + "AND timestamp >= ? AND timestamp <= ? "
                        "ORDER BY timestamp DESC LIMIT 501",
                        (_sid, _min_event_ts, _max_event_ts),
                    ).fetchall()
                    # The 501st row came back: rows were dropped below this
                    # point, so record where the timeline stops being complete.
                    if len(_raw) > 500:
                        _raw = _raw[:500]
                        try:
                            _window_floor_ts = float(_raw[-1][2])
                        except (TypeError, ValueError, IndexError):
                            _window_floor_ts = None
                    # ANCHOR, appended AFTER the window rows so `_raw` stays
                    # globally DESC — the `reversed()` below is what makes
                    # skill_ts ascending, which bisect requires.
                    _raw.extend(_conn.execute(
                        _sel + "AND timestamp < ? ORDER BY timestamp DESC LIMIT 25",
                        (_sid, _min_event_ts),
                    ).fetchall())
        except Exception:
            # Missing table, locked db, sqlite error — every one of these is a
            # normal install, not a fault. No timeline, no flags, row still ships.
            _raw = []
    for _tool_name, _payload, _ts in reversed(_raw):
        if not _payload:
            continue
        try:
            _ts = float(_ts)
        except (TypeError, ValueError):
            continue
        try:
            _name = json.loads(_payload).get("name")
        except Exception:
            continue      # unparseable payload: it never enters the timeline
        if not (isinstance(_name, str) and _name.strip()):
            continue
        skill_ts.append(_ts)
        skill_info.append((_clean(_name.strip(), 128), _clean(_tool_name or "", 64)))

_prov_cache = {}
_lock_data = None


def _provenance(name):
    # Resolved once per DISTINCT skill name, not once per event. Source and
    # marketplace come from the hub lockfile or are omitted — an invented
    # provenance is worse than an absent one. "official"/"builtin"/"local" are
    # sources but not marketplaces.
    global _lock_data
    if name in _prov_cache:
        return _prov_cache[name]
    if _lock_data is None:
        _lock_data = {}
        _lock = os.environ.get("SKILL_LOCK_FILE", "")
        if _lock and os.path.isfile(_lock):
            try:
                _installed = json.load(open(_lock, encoding="utf-8")).get("installed")
                if isinstance(_installed, dict):
                    _lock_data = _installed
            except Exception:
                _lock_data = {}
    _entry = _lock_data.get(name)
    if not isinstance(_entry, dict):
        _entry = {}
    _source = _clean(str(_entry.get("source") or ""), 64)
    _marketplace = _source if _source and _source not in ("official", "builtin", "local") else ""
    _prov_cache[name] = (_source, _marketplace)
    return _prov_cache[name]


# Session-scoped, resolved in bash before this block (see TICKET_ID above).
# _clean strips the pipe/newline separators this record format reads with, the
# same guard every other free-text field here already passes through.
_ticket_id = _clean(os.environ.get('TICKET_ID', ''), 256)


def _skill_for(ts):
    # PER-EVENT, not per-session: the skill in force AT THIS CALL. The legacy
    # path picks the most recent skill at-or-before a DELTA WINDOW end because
    # a delta spans an unknown range of turns; this path knows each call's own
    # timestamp, which is strictly more accurate. Do not "unify" these.
    #
    # NO backward extension, deliberately — unlike the marker join above. A
    # skill opened AFTER a call did not influence it, so an event preceding
    # every skill row resolves to no skill and the flags are omitted.
    if not skill_ts:
        return "", "", "", ""
    # Known-incomplete timeline below the floor: the row that would have been
    # this call's predecessor may have been dropped by the LIMIT, so the
    # nearest surviving row is not trustworthy. Withhold rather than guess.
    if _window_floor_ts is not None and ts < _window_floor_ts:
        return "", "", "", ""
    idx = bisect.bisect_right(skill_ts, ts) - 1
    if idx < 0:
        return "", "", "", ""
    name, trigger = skill_info[idx]
    source, marketplace = _provenance(name)
    return name, trigger, source, marketplace


try:
    with open(event_file, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or len(line) > 4096:
                continue
            try:
                r = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(r, dict):
                continue
            sid = r.get("sid") or ""
            arid = r.get("api_request_id") or ""
            if not sid or not arid:
                continue
            model = r.get("model") or ""
            response_model = r.get("response_model") or model
            provider_raw = r.get("provider") or ""
            _aliased = _model_alias(response_model)
            if _aliased:
                response_model = _aliased[1]
            ts = r.get("ts")
            ended_at = r.get("ended_at")
            try:
                duration_ms = int(r.get("duration_ms") or 0)
            except (TypeError, ValueError):
                duration_ms = 0
            try:
                input_tokens = int(r.get("input_tokens") or 0)
                output_tokens = int(r.get("output_tokens") or 0)
                cache_read_tokens = int(r.get("cache_read_tokens") or 0)
                cache_write_tokens = int(r.get("cache_write_tokens") or 0)
                reasoning_tokens = int(r.get("reasoning_tokens") or 0)
                total_tokens = int(r.get("total_tokens") or 0)
            except (TypeError, ValueError):
                continue

            try:
                event_ts = float(ts)
            except (TypeError, ValueError):
                continue

            request_time = _iso(ts)
            response_time = _iso(ended_at)
            if not request_time or not response_time:
                continue

            if join_mode == "join":
                task_type, operation_type, trace_id, agentic_job_id = _attribution_for(event_ts)
            else:
                task_type, operation_type, trace_id, agentic_job_id = "unclassified", "CHAT", "", ""

            skill_name, skill_trigger, skill_source, skill_marketplace = _skill_for(event_ts)

            if _aliased:
                # An alias's provider column names the gateway, not the model
                # provider: _model_alias already resolved the target's. The
                # provider_raw stays as recorded, for --model-source.
                provider_resolved = _aliased[0]
            else:
                provider_resolved = _resolve_provider(provider_raw, response_model)
            stop_reason = _stop_reason(r.get("finish_reason"))

            row = [
                _clean(sid, 256), _clean(arid, 256), _clean(response_model, 256),
                _clean(provider_raw, 128), _clean(provider_resolved, 128),
                str(input_tokens), str(output_tokens), str(cache_read_tokens),
                str(cache_write_tokens), str(reasoning_tokens), str(total_tokens),
                request_time, response_time, str(duration_ms), stop_reason,
                task_type, operation_type, trace_id, agentic_job_id,
                skill_name, skill_trigger, skill_source, skill_marketplace,
                _ticket_id,
            ]
            print("|".join(row))
except OSError:
    pass
PY
    )

    if [[ -z "${rows}" ]]; then
      # Every exit must emit. A session that vanishes here is missing from
      # the platform aggregate, and an empty gateway bucket would read as
      # "post_api_request never fires on gateway" — a false negative on the
      # exact question the shadow stage exists to answer (constraint 5).
      if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
        _emit_shadow_row "${sid}" "no_valid_events" "${platform}" "" "${session_legacy_owned}"
      fi
      continue
    fi

    # =====================================================================
    # quick-260817-tfe (OWN-01/OWN-04): SESSION OWNERSHIP CLAIM, live mode
    # only. Shadow mode ships nothing and MUST NOT claim — a shadow-mode claim
    # would starve the legacy path of a session this path will never bill.
    #
    # Placed AFTER the rows-empty exit and BEFORE the per-record ship loop, so
    # a session that produced no shippable rows never claims, and the settle
    # gate above has already run — this path never claims a session it is
    # merely holding.
    # =====================================================================
    if [[ "${EVENT_METERING_MODE}" == "live" ]]; then
      # The resolution table, implemented identically in hermes-report.sh.
      # Consulting the LEGACY ledger before claiming as `event` is the
      # mirror-image of that file's own-ledger check: a session reaching this
      # point with legacy rows present is the dual-ledger case arriving from
      # this direction, and it must resolve to `legacy` — never to a path with
      # no delta baseline that may not even be enabled. (In practice the D-09
      # precondition above already caught it; this is the same rule stated
      # totally rather than by implication, so the two sites cannot drift.)
      local claim_side="event"
      local claim_baseline_in=0
      local claim_dual="false"
      if grep -q "^HERMES:${sid}:" "${LEDGER_FILE}" 2>/dev/null; then
        claim_side="legacy"
        if [[ -s "${EVENT_LEDGER_FILE}" ]] && grep -qF "|${sid}|" "${EVENT_LEDGER_FILE}" 2>/dev/null; then
          claim_dual="true"
          if [[ -f "${_env_map_file}" ]]; then
            claim_baseline_in=$(awk -F"${_MAP_SEP}" -v s="${sid}" '$1==s{print $5+$6; exit}' "${_env_map_file}" 2>/dev/null)
          fi
          [[ "${claim_baseline_in}" =~ ^[0-9]+$ ]] || claim_baseline_in=0
        fi
      fi

      local claim_output=""
      claim_output=$(_claim_session_owner "${sid}" "${claim_side}" "${claim_baseline_in}") || claim_output=""

      local safe_claim_sid="${sid//[^A-Za-z0-9_:.-]/_}"
      if [[ -z "${claim_output}" ]]; then
        # OWN-04, fail CLOSED: defer the whole session. Its spool file is
        # retained and its records stay unledgered, so the next tick retries.
        # Deferring costs a delay; failing open here would risk a second
        # biller, and this path is the newcomer — legacy is the incumbent the
        # goldens pin.
        warn "session ownership record unavailable for ${safe_claim_sid} — deferring this session (fail-closed); retries next tick"
        continue
      fi

      local claim_owner claim_created
      claim_owner=$(printf '%s\n' "${claim_output}" | sed -n 's/^OWNER=//p' | head -1)
      claim_created=$(printf '%s\n' "${claim_output}" | sed -n 's/^CLAIMED=//p' | head -1)

      if [[ "${claim_dual}" == "true" && "${claim_created}" == "true" ]]; then
        warn "dual-ledger session claimed for the legacy path: session=${safe_claim_sid} baseline=${claim_baseline_in} — rows exist in BOTH the HERMES: and API: ledgers (evidence of a past double-bill); legacy retains ownership and its delta baseline is reset to the session's current total, so the overlap is never re-billed"
      fi

      # THE SINGLE OWNERSHIP PREDICATE, total over every possible string: this
      # path may ship if and only if the record's first line is exactly the
      # literal `event`. A corrupt, truncated or hostile record resolves to
      # "legacy bills, event defers" — exactly one biller, today's behaviour.
      # There is no third branch.
      if [[ "${claim_owner}" != "event" ]]; then
        # One info line per session per tick, mirroring the D-09 skip line's
        # shape and cadence above — this file's established convention.
        info "skipping ${safe_claim_sid} — the session ownership record names the legacy path (quick-260817-tfe OWN-01)"
        continue
      fi
    fi

    # The row is 23 fields UNCONDITIONALLY, including when the skill probe is
    # negative (the four tail fields are then empty). Constant width is what
    # keeps this read-back stable across both configurations — the emitted
    # field count, this `local` list and the `read -r` variable list widen in
    # lockstep or every field after agentic_job_id desyncs and the billing
    # argv silently corrupts.
    local sid_r arid_r model_r provider_raw_r provider_resolved_r
    local input_r output_r cache_read_r cache_write_r reasoning_r total_r
    local request_time_r response_time_r duration_r stop_reason_r
    local task_type_r operation_type_r trace_id_r agentic_job_id_r
    local skill_name_r skill_trigger_r skill_source_r skill_marketplace_r
    local ticket_id_r

    while IFS='|' read -r sid_r arid_r model_r provider_raw_r provider_resolved_r \
      input_r output_r cache_read_r cache_write_r reasoning_r total_r \
      request_time_r response_time_r duration_r stop_reason_r \
      task_type_r operation_type_r trace_id_r agentic_job_id_r \
      skill_name_r skill_trigger_r skill_source_r skill_marketplace_r \
      ticket_id_r; do
      [[ -z "${sid_r}" || -z "${arid_r}" ]] && continue

      # Task 3a: in-memory presence check — no subprocess per record.
      case "${_seen_arids}" in
        *$'\n'"${arid_r}"$'\n'*)
          ((dup_skipped_events++)) || true
          continue
          ;;
      esac

      local cmd=(
        revenium meter completion
        --model "${model_r}"
        --provider "${provider_resolved_r}"
        --input-tokens "$(reported_input_tokens "${model_r}" "${provider_resolved_r}" "${input_r}" "${cache_read_r}")"
        --output-tokens "${output_r}"
        --cache-read-tokens "${cache_read_r}"
        --cache-creation-tokens "${cache_write_r}"
        --total-tokens "${total_r}"
        --stop-reason "${stop_reason_r}"
        --request-time "${request_time_r}"
        --completion-start-time "${request_time_r}"
        --response-time "${response_time_r}"
        --request-duration "${duration_r}"
        --agent "${REVENIUM_AGENT_NAME}"
        --transaction-id "event:${arid_r}"
        --trace-id "${trace_id_r:-${root_sid}}"
        --is-streamed
        --quiet
        --task-type "${task_type_r}"
        --operation-type "${operation_type_r}"
      )

      # Task 1c: native per-record reasoning breakout, capability-gated.
      if [[ "${REASONING_TOKENS_CLI_CAPABLE}" == "true" && "${reasoning_r}" -gt 0 ]]; then
        cmd+=(--reasoning-tokens "${reasoning_r}")
      fi
      # C-7: --model-source mirrors the legacy path's use of billing_provider
      # as the routing-info slot — the event's RAW (unresolved) provider.
      if [[ -n "${provider_raw_r}" ]]; then
        cmd+=(--model-source "${provider_raw_r}")
      fi
      # C-8: --total-cost is deliberately never appended on this path — the
      # event carries no cost field; Revenium prices the row server-side.
      if [[ -n "${ORG_NAME}" ]]; then
        cmd+=(--organization-name "${ORG_NAME}")
      fi
      if [[ -n "${source_env}" ]]; then
        cmd+=(--environment "${source_env}")
      fi
      if [[ "${TRACE_TYPE_CLI_CAPABLE}" == "true" ]]; then
        cmd+=(--trace-type "${root_trace_type:-uncategorized}")
      fi
      # Directly after --trace-type, as in hermes-report.sh. Never enters
      # --transaction-id ("event:<api_request_id>") or the event ledger line.
      #
      # No --parent-transaction-id here, deliberately: the legacy reporter links
      # an auxiliary or subagent row to a main-loop transaction it can rebuild
      # from its own ledger, but this path's rows are per API call with no such
      # session-level anchor, and a guess would draw a wrong edge, which is
      # worse than none. A session owned by this path simply ships its
      # auxiliary rows unlinked.
      if [[ "${TRACE_NAME_CLI_CAPABLE}" == "true" && -n "${root_trace_name}" ]]; then
        cmd+=(--trace-name "${root_trace_name}")
      fi
      if [[ "${JOBS_CLI_CAPABLE}" == "true" && -n "${agentic_job_id_r}" ]]; then
        cmd+=(--agentic-job-id "${agentic_job_id_r}")
      fi
      if [[ "${SQUAD_CLI_CAPABLE}" == "true" ]]; then
        cmd+=(--squad-id "${root_sid}")
        cmd+=(--squad-name "${REVENIUM_SQUAD_NAME:-${REVENIUM_AGENT_NAME}}")
        if [[ "${root_sid}" == "${sid_r}" ]]; then
          cmd+=(--squad-role "root")
        else
          cmd+=(--squad-role "subagent")
        fi
      fi

      # Skill attribution (CLI 1.4.0). Flag ORDER is the argv contract shared
      # with hermes-report.sh — keep it identical. --skill-kind and
      # --skill-plugin-name are deliberately NEVER emitted, as on that path:
      # we do not know what Revenium expects in them, and a guessed value
      # poisons a dimension worse than an absent one leaves it.
      #
      # A record with no skill in force appends NOTHING. That is the common
      # case (3-36% of token-bearing sessions carry any skill signal), so its
      # argv staying byte-identical is the load-bearing property, not a
      # courtesy.
      if [[ "${SKILL_CLI_CAPABLE}" == "true" && -n "${skill_name_r}" ]]; then
        cmd+=(--skill-name "${skill_name_r}")
        [[ -n "${skill_trigger_r}" ]] && cmd+=(--skill-invocation-trigger "${skill_trigger_r}")
        [[ -n "${skill_source_r}" ]] && cmd+=(--skill-source "${skill_source_r}")
        [[ -n "${skill_marketplace_r}" ]] && cmd+=(--skill-marketplace-name "${skill_marketplace_r}")
      fi

      # Ticket attribution (CLI 1.5.0). AFTER the skill family — flag order is
      # the argv contract shared with hermes-report.sh. A record with no ticket
      # appends nothing.
      if [[ "${TICKET_CLI_CAPABLE}" == "true" && -n "${ticket_id_r}" ]]; then
        cmd+=(--ticket-id "${ticket_id_r}")
      fi

      # Subscriber attribution (Phase 62, SUB-05/07/08). AFTER the ticket
      # family — flag order is the argv contract shared with
      # hermes-report.sh. subscriber_key was resolved ONCE per session
      # (beside source_env, above the per-record loop), so every record of
      # this session's loop carries the SAME key — this appends nothing new
      # per record, it only reads an already-resolved value. A record with
      # no resolved actor appends NOTHING.
      if [[ "${SUBSCRIBER_CLI_CAPABLE}" == "true" && -n "${subscriber_key}" ]]; then
        cmd+=(--subscriber-id "${subscriber_key}")
      fi

      # Subscriber-email attribution (Phase 63, SUB-06/D-01/D-02/D-06).
      # Appended DIRECTLY after --subscriber-id — flag order is the argv
      # contract shared with hermes-report.sh. subscriber_key and
      # subscriber_email were both resolved ONCE per session (the
      # resolve_subscriber_wire_pair call above the per-record loop), so
      # every record of this session's loop carries the SAME value — this
      # appends nothing new per record, it only reads an already-resolved
      # value. In obfuscated mode subscriber_email is always empty (D-06),
      # so this line appends NOTHING for an obfuscated actor even when
      # SUBSCRIBER_EMAIL_CLI_CAPABLE is true — the omission IS the
      # mitigation, not a gap. Matches this site's existing combined
      # single-line `if` style (both conditions on one line, unlike
      # hermes-report.sh's own two-line split at its own sites).
      if [[ "${SUBSCRIBER_EMAIL_CLI_CAPABLE}" == "true" && -n "${subscriber_email}" ]]; then
        cmd+=(--subscriber-email "${subscriber_email}")
      fi

      if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
        # C-10: argv is fully constructed above (the `cmd` array), but shadow
        # mode never invokes it and never writes a ledger line — the
        # per-session aggregate row appended after this while loop (below)
        # is shadow mode's only output.
        continue
      fi

      local cmd_output cmd_exit
      cmd_output=$("${cmd[@]}" 2>&1) && cmd_exit=0 || cmd_exit=$?

      if [[ "${cmd_exit}" -eq 0 ]]; then
        # Task 3b: ledger line is the LAST statement of the success branch
        # only. A failed call must never produce a ledger entry — it would
        # permanently suppress retry.
        local now_ts
        now_ts=$(python3 -c "import time; print(f'{time.time():.3f}')" 2>/dev/null || date +%s)
        echo "API:${arid_r}|${sid_r}|${now_ts}" >> "${EVENT_LEDGER_FILE}"
        _seen_arids="${_seen_arids}${arid_r}"$'\n'
        ((reported_count++)) || true
        info "Reported: sid=${sid_r} api_request_id=${arid_r} model=${model_r} task_type=${task_type_r} operation_type=${operation_type_r}"
      else
        warn "Failed: sid=${sid_r} api_request_id=${arid_r} exit=${cmd_exit} output=$(log_excerpt "${cmd_output}")"
      fi
    done <<< "${rows}"

    if [[ "${EVENT_METERING_MODE}" == "shadow" ]]; then
      # ${session_gate} is "shipped" unless a gate above moved it. A
      # legacy-owned session reaches here in shadow mode carrying fully
      # enriched rows and the gate that would have stopped it live.
      [[ -n "${_shadow_memo_capture}" ]] && : > "${_shadow_memo_capture}"
      _emit_shadow_row "${sid}" "${session_gate}" "${platform}" "${rows}" "${session_legacy_owned}"
      # Record only the legacy-owned full pass, only for the process-level
      # markers dir the key was computed against, and only when the spool
      # file's sid is the one its name (and therefore the key) assumed.
      if [[ "${sm_kind}" == "M" && "${session_gate}" == "legacy_skip" && "${session_legacy_owned}" == "true" \
            && "${sm_sid}" == "${sid}" && "${session_markers_dir}" == "${MARKERS_DIR}" \
            && -n "${_shadow_memo_capture}" && -s "${_shadow_memo_capture}" ]]; then
        local _sm_captured="" _sm_prefix=""
        IFS= read -r _sm_captured < "${_shadow_memo_capture}" || true
        _sm_prefix="${_sm_captured%,\"ts\":\"*\"\}}"
        if [[ -n "${_sm_prefix}" && "${_sm_prefix}" != "${_sm_captured}" ]]; then
          case "${_sm_prefix}${platform}${event_file}" in
            *$'\x1f'*|*$'\r'*) ;;
            *)
              printf '%s\x1f%s\x1f%s\x1f%s\x1f%s\x1f%s\n' "${event_file}" "${sid}" "${sm_a}" \
                "${platform}" "$((dup_skipped_events - sm_dup_start))" "${_sm_prefix}" >> "${_shadow_memo_newf}"
              ;;
          esac
        fi
      fi
    fi
  done

  if [[ "${shadow_memo_enabled}" == "true" ]]; then
    local _shadow_memo_kept
    _shadow_memo_kept="$(_shadow_memo_finalize "${_shadow_memo_hitsf}" "${_shadow_memo_newf}")" || _shadow_memo_kept=""
    if [[ "${shadow_memo_hits}" -gt 0 ]]; then
      info "memo: reused ${shadow_memo_hits} unchanged shadow comparison row(s) (memo now holds ${_shadow_memo_kept:-?})"
    fi
  fi
  rm -f "${_shadow_memo_files:-}" "${_shadow_memo_planf:-}" "${_shadow_memo_hitsf:-}" \
    "${_shadow_memo_newf:-}" "${_shadow_memo_capture:-}" 2>/dev/null || true
  _shadow_memo_capture=""

  if [[ "${EVENT_METERING_MODE}" == "shadow" && -n "${_shadow_run_file}" && -s "${_shadow_run_file}" ]]; then
    # C-10: one info line per distinct platform value (plus one for sessions
    # whose platform was empty) — the operator reads this BEFORE authorising
    # a canary, so it must be legible without post-processing the JSONL file.
    local _platform_agg_output
    _platform_agg_output=$(SHADOW_RUN_FILE="${_shadow_run_file}" python3 - <<'PY' 2>/dev/null
import json
import os
from collections import defaultdict

run_file = os.environ.get('SHADOW_RUN_FILE', '')
buckets = defaultdict(lambda: {'sessions': 0, 'event_rows': 0, 'db_total': 0, 'ratio_sum': 0.0, 'ratio_count': 0})

try:
    with open(run_file, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            platform = row.get('platform') or ''
            b = buckets[platform]
            b['sessions'] += 1
            b['event_rows'] += int(row.get('event_rows') or 0)
            b['db_total'] += int(row.get('db_total') or 0)
            ratio = row.get('coverage_ratio')
            if isinstance(ratio, (int, float)):
                b['ratio_sum'] += ratio
                b['ratio_count'] += 1
except OSError:
    pass

for platform in sorted(buckets.keys()):
    b = buckets[platform]
    mean_ratio = (b['ratio_sum'] / b['ratio_count']) if b['ratio_count'] else None
    label = platform if platform else '(empty)'
    ratio_str = f"{mean_ratio:.4f}" if mean_ratio is not None else 'n/a'
    print(f"platform={label} sessions={b['sessions']} event_rows={b['event_rows']} db_total_tokens={b['db_total']} mean_coverage_ratio={ratio_str}")
PY
    )
    if [[ -n "${_platform_agg_output}" ]]; then
      while IFS= read -r _agg_line; do
        [[ -z "${_agg_line}" ]] && continue
        info "shadow platform aggregate: ${_agg_line}"
      done <<< "${_platform_agg_output}"
    fi
  fi
  rm -f "${_shadow_run_file}" 2>/dev/null || true

  rm -f "${_env_map_file}" 2>/dev/null || true

  if [[ "${other_profile_skipped_sessions}" -gt 0 ]]; then
    info "=== Done. Reported ${reported_count}, held-sessions=${held_sessions}, legacy-skipped-sessions=${legacy_skipped_sessions}, duplicate-skipped-events=${dup_skipped_events}, other-profile-skipped-sessions=${other_profile_skipped_sessions}. ==="
  else
    info "=== Done. Reported ${reported_count}, held-sessions=${held_sessions}, legacy-skipped-sessions=${legacy_skipped_sessions}, duplicate-skipped-events=${dup_skipped_events}. ==="
  fi
}

main "$@"
