#!/usr/bin/env bash
# Common helpers for the Hermes Revenium skill.

set -uo pipefail

HERMES_HOME="${HERMES_HOME:-${HOME}/.hermes}"
REVENIUM_STATE_DIR="${REVENIUM_STATE_DIR:-${HERMES_HOME}/state/revenium}"
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# SKILL.md's halt block and the verbatim halt contract quote the skill-install
# path, so that string stays byte-identical there. Anywhere else (the catalog
# plugin) that path does not exist, so the halt text names the real script.
if [[ "${SKILL_DIR}" == "${HOME}/.hermes/skills/revenium" ]]; then
  CLEAR_HALT_HINT='~/.hermes/skills/revenium/scripts/clear-halt.sh'
else
  CLEAR_HALT_HINT="${SKILL_DIR}/scripts/clear-halt.sh"
fi

STATE_DIR="${REVENIUM_STATE_DIR}"
CONFIG_FILE="${STATE_DIR}/config.json"
LEDGER_FILE="${STATE_DIR}/revenium-hermes.ledger"
# Overridable like every other state path here. diagnose.sh points it at
# /dev/null when it shells out to the status scripts, so running a
# diagnostic does not interleave its own lines into the metering log the
# operator is trying to read.
LOG_FILE="${REVENIUM_LOG_FILE:-${STATE_DIR}/revenium-metering.log}"
ENV_FILE="${STATE_DIR}/env"
STATE_DB="${HERMES_HOME}/state.db"
TAXONOMY_FILE="${REVENIUM_TAXONOMY_FILE:-${STATE_DIR}/task-taxonomy.json}"
MARKERS_DIR="${REVENIUM_MARKERS_DIR:-${STATE_DIR}/markers}"
MARKERS_READY_DIR="${REVENIUM_MARKERS_READY_DIR:-${STATE_DIR}/markers/.ready}"
# Phase 19 (D-06): warn-band rate-limit sentinel directory (markers/.warn); zero-byte flag files per (session, ruleId).
WARN_FLAGS_DIR="${REVENIUM_WARN_FLAGS_DIR:-${MARKERS_DIR}/.warn}"
# quick-260813-wnz (LOG-01/D-01): once-per-(session, reason) sentinel directory
# for hermes-report.sh's trace-type fallback WARN (markers/.fallback-warn).
# Mirrors WARN_FLAGS_DIR above byte-for-byte: one zero-byte flag file per
# (session, reason), created lazily by its writer (deliberately absent from
# the eager `mkdir -p` below, same as WARN_FLAGS_DIR). Measured motivation:
# without this gate, an ended session that can never acquire a job
# classification re-warned once per minute forever -- 9,039,937 lines
# fleet-wide, 98.2% of one 646 MB log, in 27 days.
FALLBACK_WARN_FLAGS_DIR="${REVENIUM_FALLBACK_WARN_FLAGS_DIR:-${MARKERS_DIR}/.fallback-warn}"

# Third sentinel directory in the same family as WARN_FLAGS_DIR and
# FALLBACK_WARN_FLAGS_DIR: one zero-byte flag per (subcommand, flag) whose
# capability probe came back INDETERMINATE — the probe command failed, or
# succeeded while printing nothing. supports_flag still resolves those to
# "unsupported" (fail open), but warns once so the condition is visible
# instead of silently stripping a dimension off every row in the tick.
# Created lazily by its writer, deliberately absent from the eager mkdir -p.
#
# Second key family (Phase 68 D-17): schema capabilities of state.db, one flag
# per absent column, named `sessions-<column>-absent`. Today there is exactly
# one, `sessions-parent_session_id-absent`, written when the positive-root gate
# withholds a job id on a host whose `sessions` table has no such column. The
# probe family above is keyed `<subcommand>-<flag>`; the two cannot collide.
PROBE_WARN_FLAGS_DIR="${REVENIUM_PROBE_WARN_FLAGS_DIR:-${MARKERS_DIR}/.probe-warn}"

# Fourth sentinel directory in the same family as WARN_FLAGS_DIR,
# FALLBACK_WARN_FLAGS_DIR, and PROBE_WARN_FLAGS_DIR (Phase 39 D-02): one
# zero-byte flag per (outcome_id, reason) whose deferred/wedged job-outcome
# WARN (hermes-report.sh's OUTCOME-04 branch) has already fired once. The
# key is outcome_id -- stable per job across every tick, already sanitized
# at both queue producers -- plus the reason word ("deferred" or "wedged"),
# NEVER a per-tick value (age, timestamp, tick counter): a key that changes
# every tick reproduces the unknown-<epoch> defeat pre_llm_call.sh:73-115
# already paid for once, where the sentinel never matches and the warn fires
# every time. A reason TRANSITION (deferred -> wedged) is a NEW filename and
# therefore warns once more -- that transition is the informative event and
# must not be swallowed. A job whose create later succeeds is retried
# regardless of this gate; only the LINE is bounded, never the retry.
# Created lazily by its writer, deliberately absent from the eager mkdir -p.
OUTCOME_WARN_FLAGS_DIR="${REVENIUM_OUTCOME_WARN_FLAGS_DIR:-${MARKERS_DIR}/.outcome-warn}"
LOCK_FILE="${STATE_DIR}/cron.lock"
MARKER_RETENTION_DAYS="${REVENIUM_MARKER_RETENTION_DAYS:-30}"
# Phase 42 (D-13): retention clock for the job-assessments sidecar (see
# JOB_ASSESSMENTS_DIR below). 90 days, well above MARKER_RETENTION_DAYS'
# 30 -- assessments are the audit record a correction is filed against, and
# corrections arrive on a human timescale, not a session one. The naming
# asymmetry with MARKER_RETENTION_DAYS is deliberate (D-13's literal text):
# the REVENIUM_ prefix goes on both the variable and its override here,
# unlike the older sibling, which carries it only on the override.
REVENIUM_ASSESSMENT_RETENTION_DAYS="${REVENIUM_ASSESSMENT_RETENTION_DAYS:-90}"
PRUNE_LOCK_FILE="${STATE_DIR}/prune.lock"
# v1.3 hotfix (quick-task 260524-lpu): single source of truth for the agent name
# that ships on every meter completion (--agent argv) AND scopes default
# guardrails rule filters (--filter AGENT:IS:${REVENIUM_AGENT_NAME}). Override
# via env when running multiple distinct Hermes installs against one Revenium
# tenant that share an API key but need separate rule scoping.
REVENIUM_AGENT_NAME="${REVENIUM_AGENT_NAME:-Hermes}"
# quick-260814-okp: the SQUAD dimension (--squad-name), deliberately distinct
# from the AGENT dimension above -- a squad is meant to SPAN agents, e.g. one
# fleet/team grouping many `Hermes-<profile>` agents. Measured motivation: the
# platform forms squad groups by NAME, and --squad-name resolved from the
# agent name (see hermes-report.sh's root_agent_name fallback), so every
# multi-profile fleet install collapsed one squad per agent -- observed
# 2026-08-14 on the dev tenant, `revenium squads list` returned four squads,
# three with agentCount: 1, each named after one agent. The empty default is
# LOAD-BEARING for backward compatibility: unset falls through to the
# pre-existing root_agent_name/REVENIUM_AGENT_NAME resolution unchanged. When
# set, this is the HIGHEST-precedence input to --squad-name -- it is an
# explicit operator declaration of squad identity and outranks any
# marker-derived value.
REVENIUM_SQUAD_NAME="${REVENIUM_SQUAD_NAME:-}"
# Model aliases: comma-separated `alias=provider/model` pairs (the `provider/`
# prefix is optional). Hermes behind a gateway such as LiteLLM records the
# gateway's alias (e.g. `model-default`) as the model and the gateway as the
# provider (`custom`), so neither --model nor --provider names anything
# Revenium can price. hermes-report.sh's _clean_model_name/_infer_provider and
# api-event-report.sh's _model_alias read this from the environment. Exported
# because those readers are Python heredocs; the empty default leaves every
# model name exactly as Hermes recorded it.
export REVENIUM_MODEL_ALIASES="${REVENIUM_MODEL_ALIASES:-}"
# v1.1 job-tracking scaffolding (D-13): separate ledger for agentic jobs and forward-compat taxonomy path.
JOBS_LEDGER_FILE="${REVENIUM_JOBS_LEDGER_FILE:-${STATE_DIR}/revenium-jobs.ledger}"
JOB_TAXONOMY_FILE="${REVENIUM_JOB_TAXONOMY_FILE:-${STATE_DIR}/job-taxonomy.json}"
# quick-261017-kb1: the learned role card -- read and grown only by the classifier
# plugin, seeded by the installers. Not in the eager mkdir -p below.
ROLE_TAXONOMY_FILE="${REVENIUM_ROLE_TAXONOMY_FILE:-${STATE_DIR}/role-taxonomy.json}"
# Phase 10 (D-07): staleness threshold for wedged-job warn. Env-overridable.
REVENIUM_JOBS_STALE_SECONDS="${REVENIUM_JOBS_STALE_SECONDS:-600}"
# Job-lifecycle guard (2026-10-09 phantom-jobs fix): a CANCELLED job verdict is
# the classifier's "I am not sure" catch-all, and the plugin writes it from a
# mid-session hook a couple of minutes after the session starts. The reporter
# therefore does not act on it while the session is still open
# (state.db sessions.ended_at IS NULL). A session that never gets an
# ended_at (Hermes died, the user walked away) must not leave its job PENDING
# forever, so the deferral lapses once the session has been idle this long
# (measured from sessions.last_activity_at when Hermes records it, else
# started_at). Default one day. Env-overridable.
REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS="${REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS:-86400}"
# BUG-1 (agentic-job ↔ transaction association race): the reporter defers a
# session's completions until either the classifier plugin's .ready sentinel
# lands (authoritative gate) OR the session ages past this settle window
# (fallback for when NO plugin is installed and no sentinel ever arrives).
# The old 45s default was SHORTER than real job-inference latency (observed
# ~200s under concurrent multi-profile load), so the age-fallback routinely
# metered + ledgered completions BEFORE the job marker existed, permanently
# orphaning them from the job created a tick later. This MUST exceed worst-case
# job-inference time. Metering-only installs (no classifier plugin, no job
# markers) can safely lower it — there is nothing to wait for.
REVENIUM_CRON_SETTLE_SECONDS="${REVENIUM_CRON_SETTLE_SECONDS:-600}"
# Pre-marker leak (2026-10-18): the settle window above bounds job-inference
# latency AFTER the classifier fires, but the plugin fires at the END of a
# session's first turn and the window is measured from the session START. A
# first turn longer than the window was therefore already "aged out" while it
# was still running, and every tick shipped its growing delta markerless
# (task_type unclassified, no --agentic-job-id): 20.5% of all tokens on the
# measured fleet, 53% for cron sessions, inflating job ROI by orders of
# magnitude. So a session that is still LIVE (open, or ended less than the
# settle window ago) and has no classifier marker yet is held past the window,
# for at most this long from its start. Beyond it the session ships markerless
# exactly as before, so a classifier that never fires can strand nothing for
# longer than this. The price is budget visibility: spend of a first turn longer
# than the settle window reaches Revenium only when the turn ends (or at this
# cap), not after 10 minutes. The hold applies only while a healthy classifier
# is registered (plugin-status.json), so a metering-only install keeps today's
# timing. 0 switches the hold off (today's behaviour). Env-overridable.
REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS="${REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS:-7200}"
# Phase 12: target file for install-hooks.sh (registers pre_llm_call/pre_tool_call hooks).
HOOKS_CONFIG_FILE="${REVENIUM_HOOKS_CONFIG_FILE:-${HERMES_HOME}/config.yaml}"
# Phase 14: tool-event capture state paths.
TOOL_EVENTS_DIR="${REVENIUM_TOOL_EVENTS_DIR:-${STATE_DIR}/tool-events}"
TOOL_EVENTS_LEDGER_FILE="${REVENIUM_TOOL_EVENTS_LEDGER_FILE:-${STATE_DIR}/revenium-tool-events.ledger}"
# Phase 17: v1.3 guardrails-native paths.
GUARDRAIL_STATUS_FILE="${REVENIUM_GUARDRAIL_STATUS_FILE:-${STATE_DIR}/guardrail-status.json}"
RULES_LOCK_FILE="${REVENIUM_RULES_LOCK_FILE:-${STATE_DIR}/rules.lock}"
# Phase 18: notify-once gate for setup-guardrails.sh migration failures (D-10).
MIGRATION_NOTIFY_FILE="${REVENIUM_MIGRATION_NOTIFY_FILE:-${STATE_DIR}/migration-notify-state}"
# Phase 26 (D-06): mktemp template for capturing CLI stderr on calls whose stdout is JSON-parsed.
CLI_STDERR_TMP_TEMPLATE="${REVENIUM_CLI_STDERR_TMP_TEMPLATE:-${STATE_DIR}/.cli-stderr.XXXXXX}"
# Phase 26 (D-09/D-11): per-request batch size for `--output json` list calls
# classified wants-all-pages. 500 is chosen so a realistic install resolves in
# a single request while remaining correct for larger ones (RESEARCH.md A3).
# Env-overridable for installs with unusually many rules. This is a policy
# tunable, not a state path — kept adjacent to the Phase 26 block for
# readability even though it belongs next to REVENIUM_CRON_SETTLE_SECONDS in kind.
REVENIUM_PAGE_BATCH_SIZE="${REVENIUM_PAGE_BATCH_SIZE:-500}"
# Phase 28 (D-06): writer=plugin-status.sh, reader=hermes-report.sh — the
# cross-process plugin-health contract that lets the reporter's trace-type
# fallback distinguish a registration outage from an unclassified session.
PLUGIN_STATUS_FILE="${REVENIUM_PLUGIN_STATUS_FILE:-${STATE_DIR}/plugin-status.json}"
# quick-260813-wnz (LOG-03/D-04): bound the per-profile metering log
# (LOG_FILE). There was no rotation anywhere and one profile's log reached
# 646 MB. 50 MiB (52428800 bytes) is the size at which rotate_log_if_needed
# (below) truncates IN PLACE, keeping the last 2 MiB (2097152 bytes) --
# never renaming or unlinking, since cron's `>> "${LOG_FILE}" 2>&1` append fd
# (install-cron.sh) is opened for the whole tick and would strand on a
# renamed/unlinked inode.
#
# KEEP_BYTES is 2 MiB rather than 10 MiB deliberately: it is the size of the
# in-place rewrite, and the rewrite's duration IS the window of the known
# race documented on rotate_log_if_needed below. Measured on a 59 MB log:
# 10 MiB keep => 68-223 ms rewrite; 2 MiB keep cuts that several-fold. 2 MiB
# still retains ~20k log lines, far more than any diagnostic needs.
REVENIUM_LOG_MAX_BYTES="${REVENIUM_LOG_MAX_BYTES:-52428800}"
REVENIUM_LOG_KEEP_BYTES="${REVENIUM_LOG_KEEP_BYTES:-2097152}"
# Phase 32 (D-01/D-03): per-API-call metering event spool + its idempotency
# ledger. The spool gets its OWN directory rather than sharing TOOL_EVENTS_DIR
# because the record shape (contract C-2) and downstream shipper
# (api-event-report.sh) are unrelated to tool-call capture; the ledger gets
# its OWN key domain rather than sharing LEDGER_FILE/HERMES: because
# api_request_id is a per-CALL identifier, not the per-SESSION-total key the
# old ledger indexes on (D-08) — the two idempotency domains must never
# collide.
EVENT_SPOOL_DIR="${REVENIUM_EVENT_SPOOL_DIR:-${STATE_DIR}/api-events}"
EVENT_LEDGER_FILE="${REVENIUM_EVENT_LEDGER_FILE:-${STATE_DIR}/revenium-api-events.ledger}"
# Phase 42 (D-15): job-id-keyed sidecar for the JobAssessment record --
# ${STATE_DIR}/job-assessments/<sanitized_job_id>.jsonl. Gets its OWN
# directory rather than sharing MARKERS_DIR because its retention clock
# differs: REVENIUM_ASSESSMENT_RETENTION_DAYS above keys on the RECORD's own
# last write (mtime), not the owning session's ledger timestamp the way
# markers/ is pruned (C-01) -- a per-job file gives that clock for free as
# file mtime, which a per-session shape would not. This is a first-class
# spool like EVENT_SPOOL_DIR/TOOL_EVENTS_DIR, always present -- not a lazily
# created sentinel directory -- so it is added to the eager mkdir -p below.
JOB_ASSESSMENTS_DIR="${REVENIUM_JOB_ASSESSMENTS_DIR:-${STATE_DIR}/job-assessments}"
# quick-260817-tfe (OWN-01/OWN-02): the durable session OWNERSHIP record —
# one small file per owned session, whose first line is the literal `legacy`
# or `event` and whose optional second line is the legacy delta path's
# catch-up baseline. Written by an O_EXCL create from hermes-report.sh and
# api-event-report.sh; read by both; pruned by prune-markers.sh.
#
# WHY A THIRD FILE, separate from both ledgers it partitions between. Before
# this, ownership was DERIVED — each shipper grepped the other's BILLING
# ledger at an arbitrary instant — which conflated two different facts and
# produced two P1 defects: the partition was order-dependent (a real
# production double-bill on 2026-08-17, see
# .planning/phases/32-event-driven-metering-on-post-api-request/32-CANARY-EVIDENCE.md),
# and it inherited the billing ledgers' RETENTION, so pruning an event-owned
# session's API: rows at MARKER_RETENTION_DAYS erased its only ownership
# record and let the legacy path re-bill the session's entire cumulative
# total from a zero baseline. Ownership is a fact established ONCE; a billing
# ledger is a mutable record of shipments. They need separate objects.
#
# WHY ITS LIFETIME IS state.db-KEYED, not retention-keyed. The record must
# outlive every billing row it partitions, for as long as the session it
# names can still accrue tokens — i.e. for as long as that session appears in
# state.db. prune-markers.sh's owners pass keys on exactly that and never on
# MARKER_RETENTION_DAYS; separating those two lifetimes is the whole point of
# this path existing.
#
# DELIBERATELY ABSENT from the eager `mkdir -p` below — created lazily by the
# claim primitive (mode 0700), exactly as WARN_FLAGS_DIR is created lazily by
# its writer. That laziness is load-bearing for OWN-03: an install with no
# event path in play never creates a single byte of ownership state.
OWNERS_DIR="${REVENIUM_OWNERS_DIR:-${STATE_DIR}/owners}"
# Phase 32 Plan 03 (C-9): the shadow-comparison readout, the drain-gate status
# document, and the rollout switches that separate the event path's DEPLOY
# (landing a hook + a shipper that are inert) from its BILLING FLIP (letting
# the new path ship for real, or letting the old path stop shipping).
# Defaults are the safe no-op for both switches: REVENIUM_EVENT_METERING_MODE
# defaults to "shadow" (ships nothing, writes no ledger line) and
# REVENIUM_LEGACY_COMPLETIONS defaults to "enabled" (the old path keeps
# billing). A fleet can therefore land this phase's code with zero observable
# change, then flip each switch independently and reversibly. Both switches
# are ALSO readable from config.json (eventMeteringMode / legacyCompletions)
# with the environment taking precedence over config — see
# resolve_switch_setting() below, and api-event-report.sh/hermes-report.sh's
# own pre-source capture of the raw environment value, which is what makes
# that precedence actually reachable.
EVENT_SHADOW_REPORT_FILE="${REVENIUM_EVENT_SHADOW_REPORT_FILE:-${STATE_DIR}/event-shadow-report.jsonl}"
DRAIN_STATUS_FILE="${REVENIUM_DRAIN_STATUS_FILE:-${STATE_DIR}/drain-status.json}"
REVENIUM_EVENT_METERING_MODE="${REVENIUM_EVENT_METERING_MODE:-shadow}"
REVENIUM_LEGACY_COMPLETIONS="${REVENIUM_LEGACY_COMPLETIONS:-enabled}"
# C-11: consecutive quiet drain-checks (no new HERMES: line for a tracked
# session) required before that session is considered drained. Env-overridable
# for an operator who wants a faster/slower cutover than the default.
REVENIUM_DRAIN_QUIET_TICKS="${REVENIUM_DRAIN_QUIET_TICKS:-15}"
# quick-260818-f1g (STALE-01..07): staleness threshold for drain-status.sh's
# ONLY new terminal route, applied ONLY on the `ended_at IS NULL` branch (an
# open session that legacy has stopped hearing from). Measured motivation:
# 216 open sessions fleet-wide, across all ten profiles, have `ended_at IS
# NULL` and will never close on their own -- the unconditionally-non-terminal
# open branch means the drain gate can never report drained, so legacy
# billing can never be disabled and the event path can never take over.
#
# The EFFECTIVE threshold is floored at REVENIUM_CRON_SETTLE_SECONDS + 86400
# (drain-status.sh resolves this, not this file) -- REVENIUM_CRON_SETTLE_SECONDS
# is the DELIBERATE metering-deferral term, so the floor keeps a session
# inside that window from ever being judged stale. That floor is NOT a
# general bound on ledger lag: a ledger line is appended only after a
# SUCCESSFUL `revenium` CLI call, so a persistently-failing per-session
# metering path withholds ledger progress indefinitely, with no upper bound
# at all. No threshold value makes that safe by itself -- safety rests on
# `legacyRetainedSids` (the per-session carve-out hermes-report.sh reads),
# never on this number being "big enough".
#
# A value <= 0 disables the staleness route entirely and restores pre-change
# behaviour exactly (the escape hatch is deliberately in the conservative
# direction; there is no matching "go faster than the floor" escape hatch).
#
# `started_at` was considered as a `COALESCE` fallback and rejected: it would
# judge a live, long-running session by when it BEGAN rather than by whether
# it is still spending, reproducing the exact silent permanent under-bill
# this tunable exists to avoid.
#
# This is a policy tunable, not a state path -- do not add it to the
# `mkdir -p` list below, and do not reference it from any script other than
# drain-status.sh.
REVENIUM_DRAIN_STALE_SECONDS="${REVENIUM_DRAIN_STALE_SECONDS:-604800}"

# Phase 55 (D-13): the auxiliary-usage ledger gets its OWN key domain, in the
# same shape as EVENT_LEDGER_FILE above — a six-column cumulative identity
# (session_id, model, billing_provider, billing_base_url, billing_mode,
# task), not the per-session-total key LEDGER_FILE indexes on. Colliding the
# two domains would make an aux row's idempotency check race the main-loop
# HERMES: check, so this is a fully separate file rather than a shared
# prefix inside an existing ledger.
AUX_LEDGER_FILE="${REVENIUM_AUX_LEDGER_FILE:-${STATE_DIR}/revenium-aux.ledger}"

# quick-260919: per-job outcome-metric appends (jobs outcome-metrics). Its OWN
# key domain, deliberately not shared with any ledger above: the key is
# (job id, metric key, recordedAt) rather than a session or a cumulative
# counter, because an append is per-METRIC and the API neither deduplicates
# them nor offers any read-back -- OutcomeMetricEntry_Read is declared in the
# spec but no endpoint among its 302 operations produces it. So this ledger is
# the ONLY record that an append happened; a line lost here is a permanent
# double-append with no way to detect or undo it.
OUTCOME_METRICS_LEDGER_FILE="${REVENIUM_OUTCOME_METRICS_LEDGER_FILE:-${STATE_DIR}/revenium-outcome-metrics.ledger}"

# Serialises the outcome-metrics stage. cron.lock only serialises runs made
# THROUGH cron.sh; an operator invoking the script directly can overlap a
# cron tick, and both processes would read the same absent ledger keys and
# issue the same permanent append before either records it. Appends cannot be
# deduplicated, amended, deleted or read back, so the window is unrecoverable
# rather than merely wasteful.
OUTCOME_METRICS_LOCK_FILE="${REVENIUM_OUTCOME_METRICS_LOCK_FILE:-${STATE_DIR}/outcome-metrics.lock}"

# quick-261029-tyq: operator baseline appends (declare-baseline.sh, never cron).
# A baseline version is permanent: the API appends, never amends or deletes. The
# server can list versions, so the version in force is also checked, but only
# this ledger catches a re-run whose effective date differs. Key domain:
# BASELINE:<job type>:<digest of the declared values>:<unix ts>.
BASELINES_LEDGER_FILE="${REVENIUM_BASELINES_LEDGER_FILE:-${STATE_DIR}/revenium-baselines.ledger}"
# Serialises declare-baseline.sh's check -> append -> ledger sequence: two
# overlapping runs could both pass the duplicate checks before either ledgers,
# and the second permanent version could never be removed.
BASELINES_LOCK_FILE="${REVENIUM_BASELINES_LOCK_FILE:-${STATE_DIR}/baselines.lock}"

# quick-261027-fib: serialises tool-event-report.sh. cron.lock only covers runs
# made THROUGH cron.sh; an operator invoking the script directly can overlap a
# tick, and both would read the same unledgered rows and ship them before either
# ledgers them (the per-row grep guard narrows that window, it cannot close it:
# the ledger line is written AFTER the CLI call). Non-blocking -- a second run
# defers to the next tick.
TOOL_EVENTS_LOCK_FILE="${REVENIUM_TOOL_EVENTS_LOCK_FILE:-${STATE_DIR}/tool-events.lock}"

# Cross-tick no-op memo for the two per-session cron loops (hermes-report.sh
# and api-event-report.sh). Each loop visits EVERY session with tokens on
# EVERY tick, and a long-finished session costs 5-8 python3 spawns per visit
# to arrive at "nothing to do" -- measured on a desktop host with ~1,900
# historical sessions: ~6 min for hermes-report.sh and ~6 min for the shadow
# pass of api-event-report.sh, so one cron tick ran ~15 min and the
# per-minute schedule skipped 14 of every 15 minutes. A session recorded here
# was a pure no-op last time, and is skipped only while every input that
# no-op depended on is byte-identical (its state.db row, its marker and owner
# files, the scripts themselves, the ledgers not truncated). It is a cache,
# never a source of truth: deleting it, or setting REVENIUM_REPORTER_MEMO=
# disabled, makes the next tick do the full pass exactly as before.
REPORTER_MEMO_FILE="${REVENIUM_REPORTER_MEMO_FILE:-${STATE_DIR}/reporter-memo.jsonl}"
EVENT_SHADOW_MEMO_FILE="${REVENIUM_EVENT_SHADOW_MEMO_FILE:-${STATE_DIR}/event-shadow-memo.jsonl}"

# Bound per tick so a first run against a long backbook cannot blow the
# minute. 0 disables the stage outright.
REVENIUM_OUTCOME_METRICS_MAX_JOBS="${REVENIUM_OUTCOME_METRICS_MAX_JOBS:-25}"
# Phase 55 (D-05/D-07): the fixed six-label auxiliary vocabulary. Resolves
# under SKILL_DIR, NEVER STATE_DIR — unlike TAXONOMY_FILE/JOB_TAXONOMY_FILE
# above, this is a fixed vocabulary the reporter only READS, not one the
# classifier grows over time, and a skill-dir read cannot inherit the known
# tap-install seeding gap that leaves TAXONOMY_FILE empty on bootstrap hosts
# (see project_tap_install_taxonomy_seed_gap). Do NOT "fix" this into the
# seeded-taxonomy shape — that reintroduces the exact gap D-07 exists to
# avoid.
AUX_TAXONOMY_FILE="${REVENIUM_AUX_TAXONOMY_FILE:-${SKILL_DIR}/aux-taxonomy.json}"
# Phase 55 (D-01): activation tunable for the auxiliary-usage metering pass.
# Defaults ON — auxiliary spend has always been real spend, and the
# alternative (defaulting off) would mean shipping a phase that measures the
# understated cost side without fixing it. "disabled" is the explicit,
# documented off switch (docs/migration-auxiliary-usage.md, Plan 04);
# resolved the same env > config.json ("auxMetering") > default precedence
# every other closed-two-literal switch in this file uses, via
# resolve_switch_setting.
REVENIUM_AUX_METERING="${REVENIUM_AUX_METERING:-enabled}"
# Phase 55 Plan 02 (D-04/D-08): fifth sentinel directory (markers/.aux-warn)
# in the same family as WARN_FLAGS_DIR, FALLBACK_WARN_FLAGS_DIR,
# PROBE_WARN_FLAGS_DIR, and OUTCOME_WARN_FLAGS_DIR above -- one zero-byte
# flag file per gated key,
# never a per-tick value (matches every neighbour's own rule: the
# unknown-<epoch> defeat in pre_llm_call.sh:73-115 is what a per-tick key
# reproduces). Two non-overlapping key namespaces share this ONE directory
# rather than getting a sixth/seventh sentinel directory each, because both
# reasons share a lifetime (once per install, forever) and a shape
# (zero-byte flag file) -- the same (scope, reason)-inside-one-directory
# idiom WARN_FLAGS_DIR already uses:
#   - "notice-step-up" (constant key): the once-per-install permanent
#     step-up notice, gated so an operator is told the aux metering upgrade
#     permanently raised reported spend exactly once, never per tick.
#   - "unknown-<sanitised task value>": once per distinct unrecognised
#     session_model_usage.task value per install, so an upstream label
#     rename surfaces as one actionable warn rather than silent spend with
#     no label, or worse, an unbounded per-tick warn stream.
# Created lazily by its writer, deliberately absent from the eager
# mkdir -p below -- an install that never meters an auxiliary row creates
# no auxiliary warn state at all.
AUX_WARN_FLAGS_DIR="${REVENIUM_AUX_WARN_FLAGS_DIR:-${MARKERS_DIR}/.aux-warn}"

# Phase 63 Plan 03 (D-07): sixth sentinel directory, markers/.subscriber-mode,
# in the same family as WARN_FLAGS_DIR, FALLBACK_WARN_FLAGS_DIR,
# PROBE_WARN_FLAGS_DIR, OUTCOME_WARN_FLAGS_DIR, and AUX_WARN_FLAGS_DIR
# above -- one zero-byte flag file per resolved subscriberEmailMode value
# ("plaintext" or "obfuscated"), written by warn_subscriber_mode_flip_once
# (below) so a mid-life flip of that switch is disclosed exactly ONCE per
# install, never once per tick. At most two files ever accumulate under
# this directory, because there are only two possible mode values.
# Created lazily by its writer, deliberately absent from the eager
# mkdir -p below -- an install that never resolves subscriberEmailMode
# (i.e. never runs a reporter that calls resolve_subscriber_email_mode)
# creates no subscriber-mode state at all.
SUBSCRIBER_MODE_FLAGS_DIR="${REVENIUM_SUBSCRIBER_MODE_FLAGS_DIR:-${MARKERS_DIR}/.subscriber-mode}"

# Phase 56 (D-13): mutual exclusion for the auxiliary pass's ENTIRE
# read-ledger-baseline -> emit -> append sequence in
# report_auxiliary_usage() (WINDOWS entry 5, Greptile P1 on PR #119). Before
# this lock, hermes-report.sh took none on that sequence -- only cron.sh
# flocks LOCK_FILE (cron.lock), and this script runs AS cron.sh's child --
# so an out-of-band invocation overlapping a cron tick could interleave with
# it: both racers read the same AUX_LEDGER_FILE baseline, both compute the
# same positive delta, and both emit, with the deterministic
# --transaction-id delegating the race to Revenium's server-side dedup
# rather than closing it locally. The main completion path was given the
# _claim_session_owner O_EXCL primitive after the 2026-08-17 double-bill
# (hermes-report.sh's _claim_session_owner header comment); the auxiliary
# path had no equivalent until this lock. This was fixed twice on this same
# billing path by narrowing the window instead of excluding it, and review
# rejected both attempts -- see _takeover_session_owner's own comment for
# the identical lesson; only exclusion closes it.
#
# Deliberately ABSENT from the eager `mkdir -p` below, same as
# WARN_FLAGS_DIR/AUX_WARN_FLAGS_DIR above -- created lazily by `exec 8>` on
# first acquisition, so an install that never meters auxiliary usage
# (AUX_METERING_ENABLED=false) creates no auxiliary lock state at all.
AUX_LOCK_FILE="${REVENIUM_AUX_LOCK_FILE:-${STATE_DIR}/aux.lock}"
# Bounded-blocking timeout for the lock above. The auxiliary critical
# section contains a network CLI call per row, so an unbounded LOCK_EX (the
# _takeover_session_owner shape, correct for a two-file-operation critical
# section) would let a wedged holder stall every later tick behind
# cron.lock indefinitely. On timeout the acquirer fails CLOSED -- warns,
# emits nothing, appends nothing, returns 0 -- so the cost is a one-tick
# delay against an unchanged ledger, never a lost or duplicated bill.
AUX_LOCK_TIMEOUT_SECONDS="${REVENIUM_AUX_LOCK_TIMEOUT_SECONDS:-30}"

# Phase 57 (D-01/D-02): the operationType value 2.20.0 accepts for every
# auxiliary-usage row this reporter ships. `AUX` (the value used since
# Phase 55) is absent from the server's operationType enum in all 12
# metric-resource schemas of the vendored 2.20.0-SNAPSHOT OAS
# (.planning/research/revenium-oas-v2.20.0-SNAPSHOT.json) and was rejected
# HTTP 400 on every live call (docs/comprehensive-roi-proof.md:191).
# `OTHER` is present in that same enum and is the value the live rejection
# message names as accepted. Deliberately uniform across all six
# aux-taxonomy labels (not a per-label map) -- see D-01's own rationale in
# 57-CONTEXT.md for why, and its costly-reversibility note before changing
# this value again: a later switch would move already-ingested rows'
# operationType in the tenant, splitting historical aux data across two
# values with no way to restate the earlier rows. A value, not a path --
# deliberately not added to the eager mkdir -p below.
AUX_OPERATION_TYPE="${REVENIUM_AUX_OPERATION_TYPE:-OTHER}"

# Hermes Kanban plugin state, for ticket attribution (`--ticket-id`, CLI 1.5.0).
# READ-ONLY and owned by the kanban plugin, not by this skill -- the same
# posture we hold toward STATE_DB. Declared here rather than inline in the
# caller because test_runtime_paths_are_hermes_native requires every state path
# to live in this file.
#
# `<HERMES_HOME>/kanban/kanban.db` exists too but is NOT the board store: on the
# measured fleet host it holds zero tasks while the real boards live one level
# down, under boards/<name>/. Pointing at the root file would silently resolve
# no ticket for every session and look like "the feature found nothing".
#
# Deliberately NOT added to the eager mkdir -p below: creating these would
# fabricate an empty board tree on hosts that run no kanban, and this skill must
# never author another plugin's state. A missing path resolves to "no ticket".
KANBAN_BOARDS_DIR="${REVENIUM_KANBAN_BOARDS_DIR:-${HERMES_HOME}/kanban/boards}"
KANBAN_CURRENT_FILE="${REVENIUM_KANBAN_CURRENT_FILE:-${HERMES_HOME}/kanban/current}"

# The consent record is the one runtime authority for what may be collected,
# sent or enforced. The catalog plugin syncs it from its settings; a legacy
# install writes it through consent.sh. A missing or malformed record grants
# nothing (catalog rule 13: telemetry and usage reporting are opt-in).
CONSENT_FILE="${REVENIUM_CONSENT_FILE:-${STATE_DIR}/consent.json}"
# Written by every cron.sh run the catalog plugin did not start, so the plugin
# can leave the pipeline to an existing crontab instead of running it twice.
CRON_HEARTBEAT_FILE="${REVENIUM_CRON_HEARTBEAT_FILE:-${STATE_DIR}/cron-heartbeat}"

# A consent step that records nothing must leave no state tree behind, so
# consent.sh and install.sh set DEFER_STATE_DIRS before sourcing this file.
[[ "${DEFER_STATE_DIRS:-false}" == "true" ]] ||
mkdir -p "${STATE_DIR}" "${MARKERS_DIR}" "${MARKERS_READY_DIR}" "${TOOL_EVENTS_DIR}" "${EVENT_SPOOL_DIR}" "${JOB_ASSESSMENTS_DIR}"

# Resolve the Hermes Kanban ticket a session ran under (`--ticket-id`, CLI
# 1.5.0). Emits the ticket id on stdout, or NOTHING when the session cannot be
# tied to a ticket by an exact key — which is the common case today.
#
# ONLY exact keys are consulted, in this order:
#   1. task_runs.metadata ->> '$.worker_session_id'  (stamped by the worker's own
#      kanban_complete / kanban_request_review, so it is authoritative)
#   2. tasks.session_id
#
# A (profile, time-window) correlation between a run and a session is ALSO
# available and is deliberately NOT used. Measured on the fleet host the offsets
# are tight (9-18s), which is exactly what makes it tempting: it would raise
# coverage from ~18% to ~100% and be wrong an unknown fraction of the time. A
# guessed ticket on a billing row is worse than an absent one -- the same
# judgement resolve_skill_provenance already makes about an invented provenance.
#
# Coverage is capped upstream, not here: Hermes stamps worker_session_id on only
# two graceful tool paths, so every dispatcher-side ending (timed_out, crashed,
# stale, reclaimed, gave_up) records none. Measured 15 of 81 runs on the fleet.
# Raising it is a Hermes change (stamp on first heartbeat), not ours.
#
# Never raises, never blocks: any failure -- no board pointer, no DB, unreadable
# JSON, a sqlite error -- prints nothing and the caller omits the flag.
resolve_session_ticket() {
  local sid="$1"
  SID="${sid}" BOARDS_DIR="${KANBAN_BOARDS_DIR}" CURRENT_FILE="${KANBAN_CURRENT_FILE}" \
    python3 - <<'TICKETPY' 2>/dev/null || true
import os
import re
import sqlite3

boards = os.environ.get('BOARDS_DIR', '')
current = os.environ.get('CURRENT_FILE', '')
sid = os.environ.get('SID', '')
if not (boards and current and sid and os.path.isfile(current)):
    raise SystemExit(0)

try:
    board = open(current, encoding='utf-8').read().strip()
except Exception:
    raise SystemExit(0)

# `current` is host-writable and we interpolate it into a path, so constrain it
# to a bare directory name. Rejects traversal ("../../etc"), absolute paths, and
# separators outright rather than sanitising them away.
if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', board or '') or board in ('.', '..'):
    raise SystemExit(0)

db = os.path.join(boards, board, 'kanban.db')
if not os.path.isfile(db):
    raise SystemExit(0)

# mode=ro so a malformed path can never create a database, and so this stays a
# pure reader of another plugin's state. quote() percent-encodes the path, which
# a board name with a space or '#' would otherwise break.
try:
    from urllib.parse import quote
    conn = sqlite3.connect('file:' + quote(db) + '?mode=ro', uri=True)
except Exception:
    raise SystemExit(0)

ticket = ''
try:
    for sql in (
        # json_valid() is load-bearing, not belt-and-braces: sqlite's
        # json_extract RAISES "malformed JSON" on the first unparseable row it
        # scans, aborting the WHOLE query. Without this guard a single junk
        # metadata row anywhere in task_runs -- written by any other tool, for
        # any unrelated task -- silently costs every session its run-based
        # ticket, because the except below then falls through to the weaker
        # tasks.session_id key. Guarding per row skips only the junk.
        "SELECT task_id FROM task_runs "
        "WHERE metadata IS NOT NULL AND json_valid(metadata) "
        "AND json_extract(metadata, '$.worker_session_id') = ? "
        "ORDER BY id DESC LIMIT 1",
        "SELECT id FROM tasks WHERE session_id = ? LIMIT 1",
    ):
        try:
            row = conn.execute(sql, (sid,)).fetchone()
        except Exception:
            continue          # older board schema: try the next exact key
        if row and isinstance(row[0], str) and row[0].strip():
            ticket = row[0].strip()
            break
finally:
    conn.close()

if ticket:
    # Pipe and newline are the field/record separators the event path reads
    # with; a ticket id carrying either would desync that read. 256 is the
    # CLI's documented ceiling for --ticket-id.
    print(ticket.replace('|', '_').replace('\n', ' ').replace('\r', ' ')[:256])
TICKETPY
}

ensure_path() {
  local brew_prefix=""
  if command -v brew >/dev/null 2>&1; then
    brew_prefix="$(brew --prefix 2>/dev/null || true)"
  fi
  for p in     "${brew_prefix:+${brew_prefix}/bin}"     "${brew_prefix:+${brew_prefix}/sbin}"     /home/linuxbrew/.linuxbrew/bin     /home/linuxbrew/.linuxbrew/sbin     /opt/homebrew/bin     /opt/homebrew/sbin     /usr/local/bin     /usr/bin     "${HOME}/go/bin"     "${HOME}/.local/bin"; do
    [[ -n "${p}" && -d "${p}" ]] && export PATH="${p}:${PATH}"
  done
  # quick-260606: always succeed. The loop's exit status is that of the LAST
  # `[[ -d ... ]] && export` — which is 1 when the final candidate (~/.local/bin)
  # doesn't exist on a host. Callers run `set -euo pipefail` and call ensure_path
  # right after sourcing, so a non-zero return aborted them silently before any
  # output (observed: install-plugin.sh dying with no message on a host lacking
  # ~/.local/bin). ensure_path is best-effort PATH augmentation — never fatal.
  return 0
}

log() {
  # Single-source log writer. Always appends ONE line to LOG_FILE; mirrors to
  # stderr only when the caller is interactive (TTY).
  #
  # Why not `tee -a "${LOG_FILE}" >&2`? Cron invokes the pipeline with
  # `>> ${LOG_FILE} 2>&1`, which captures stderr back into LOG_FILE. The prior
  # tee+stderr combo therefore wrote every line to LOG_FILE *twice* under cron
  # (once via tee's append, once via the cron redirect catching tee's stdout
  # that we'd routed to stderr). The TTY guard preserves the interactive UX —
  # an operator running `bash hermes-report.sh` still sees log lines on stderr —
  # while keeping cron's log clean.
  local level="$1"; shift
  local line="[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [${level}] [revenium] $*"
  mkdir -p "${STATE_DIR}"
  printf '%s\n' "${line}" >> "${LOG_FILE}"
  if [[ -t 2 ]]; then
    printf '%s\n' "${line}" >&2
  fi
}

info()  { log "INFO " "$@"; }
warn()  { log "WARN " "$@"; }
error() { log "ERROR" "$@"; }

# installer_hint <installer-name>
# Prints the command an operator should run for a legacy installer step. Only a
# clone install carries the installers in scripts/ (the catalog subdir must not
# ship them), so anywhere else the hint names the plugin-path equivalent and says
# the installer comes with a clone install, never a path that does not exist.
# The texts live here so the status scripts stay free of Hermes CLI words their
# no-repair source invariants scan for.
installer_hint() {
  if [[ -f "${SKILL_DIR}/scripts/${1}" ]]; then
    printf 'bash %s\n' "${SKILL_DIR}/scripts/${1}"
    return 0
  fi
  case "${1}" in
    install-cron.sh)
      printf '%s\n' "hermes plugins enable revenium (its scheduler runs the pipeline; install-cron.sh comes only with a clone install)" ;;
    install-hooks.sh)
      printf '%s\n' "hermes plugins enable revenium (it registers its hooks natively; install-hooks.sh comes only with a clone install)" ;;
    *)
      printf 'hermes plugins enable revenium (%s comes only with a clone install)\n' "${1}" ;;
  esac
  return 0
}

# log_excerpt <text>
# Prints a log-safe excerpt of CLI output for a failure line. A CLI that echoes
# the request back (subscriber email, session title, job name) must not copy it
# into the long-lived cron log, so only the first non-blank line is kept (that
# is where CLIs put the error summary), control characters become spaces,
# email-shaped tokens are masked and the result is cut to 300 characters. The
# C locale makes the cut count bytes, so it can never exceed 300 characters.
# Every line is read rather than exiting early so the writer never takes a
# SIGPIPE. Best-effort: always returns 0, prints nothing for empty input.
log_excerpt() {
  printf '%s\n' "${1:-}" | LC_ALL=C awk '
    done { next }
    {
      line = $0
      gsub(/[[:cntrl:]]/, " ", line)
      if (line ~ /^[[:space:]]*$/) next
      gsub(/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/, "<redacted-email>", line)
      print substr(line, 1, 300)
      done = 1
    }' 2>/dev/null || true
  return 0
}

# send_operator_notice <channel> <target> <message>
# Operator notices go through `hermes send`, which delivers the text as written
# with the messaging credentials Hermes already holds. It replaced a
# `hermes chat --toolsets messaging` turn that asked a model to relay the text:
# that turn needed a model-provider key, cost a model call and could reword a
# halt notice. The message travels on stdin, so it stays out of the process
# list. Returns hermes send's exit status; callers log the outcome.
send_operator_notice() {
  local channel="$1" target="$2" message="$3"
  printf '%s\n' "${message}" \
    | hermes send --to "${channel}:${target}" --file - --quiet >/dev/null 2>&1
}

# quick-260813-wnz (LOG-03/D-04): bound a metering log file to
# REVENIUM_LOG_MAX_BYTES, truncating IN PLACE (never renaming, never
# unlinking, never creating a `.1` sibling) so cron's `>> "${LOG_FILE}" 2>&1`
# append fd -- opened for the whole tick (install-cron.sh) -- keeps writing
# to the LIVE file rather than an unlinked inode. Takes one optional
# argument, the target path, defaulting to ${LOG_FILE}; the argument exists
# so the out-of-tree fleet wrapper can point it at its own log without a
# second implementation. Never fatal: every failure path (missing target,
# malformed override, a keep size not strictly less than the max, an
# unwritable target) degrades to a silent no-op returning 0 -- matching
# ensure_path's never-fatal contract.
#
# KNOWN RACE, accepted deliberately -- read this before "fixing" it.
# The rewrite below reads the retained tail, writes it at offset 0, then
# truncates. A process appending in that window writes at the OLD end of file
# (O_APPEND targets current EOF), and the truncate then discards those bytes.
# Such an append is silently lost.
#
# Measured exposure at these defaults on a 59 MB log: a 68-223 ms window with
# 10 MiB keep (hence the 2 MiB keep above, which cuts it several-fold), during
# which ~0.4-1.8% of a concurrent append storm was dropped. Bounded further by:
#   * it only fires when the log crosses REVENIUM_LOG_MAX_BYTES -- roughly once
#     every two months per profile at the post-quick-260813-wnz growth rate;
#   * cron.sh calls this while holding LOCK_FILE, and the reporter/guardrail/
#     tool-event children of that same tick log AFTER it returns, so they are
#     never exposed. Only a SEPARATELY invoked script (a human running
#     `bash hermes-report.sh` by hand) can hit it;
#   * only log lines are at risk. The ledger, the metering argv, and
#     idempotency are all untouched by rotation.
#
# Two fixes were evaluated and rejected:
#   1. Absorb the race by re-reading anything appended past original_size until
#      the file stops growing. IMPLEMENTED AND MEASURED: no effect (old 2686/
#      2655/2367 vs new 2640/2764/2542 lines surviving -- indistinguishable).
#      The dominant window is the WRITE, which happens after any such settle
#      check, so the loop covers the wrong phase. Do not re-attempt this.
#   2. Exclude appenders with a lock. `log()` appends with a bare `>>` from
#      every script, so this needs flock(1) per log line -- a subprocess per
#      line, which directly undoes quick-260814-e7c's spawn reduction.
# A real fix means making the standalone entry points take LOCK_FILE, which
# changes their semantics (a manual run would skip/block during a live tick).
# That is a deliberate design change, not a patch to this function.
rotate_log_if_needed() {
  local target="${1:-${LOG_FILE}}"
  local rotate_output
  rotate_output=$(
    ROTATE_TARGET="${target}" \
    ROTATE_MAX_BYTES="${REVENIUM_LOG_MAX_BYTES}" \
    ROTATE_KEEP_BYTES="${REVENIUM_LOG_KEEP_BYTES}" \
    python3 - <<'PY' 2>/dev/null
import os

target = os.environ.get('ROTATE_TARGET', '')

try:
    max_bytes = int(os.environ.get('ROTATE_MAX_BYTES', ''))
    keep_bytes = int(os.environ.get('ROTATE_KEEP_BYTES', ''))
except (TypeError, ValueError):
    raise SystemExit(0)

if keep_bytes >= max_bytes:
    raise SystemExit(0)

if not target:
    raise SystemExit(0)

try:
    original_size = os.path.getsize(target)
except OSError:
    raise SystemExit(0)

if original_size <= max_bytes:
    raise SystemExit(0)

try:
    with open(target, 'r+b') as f:
        f.seek(original_size - keep_bytes)
        # Discard one partial line so the retained content starts on a
        # whole line -- never mid-line.
        f.readline()
        remainder = f.read()
        f.seek(0)
        f.write(remainder)
        f.truncate()
    print(f"ROTATED_FROM={original_size}")
    print(f"ROTATED_RETAINED={len(remainder)}")
except OSError:
    raise SystemExit(0)
PY
  ) || true

  if [[ -n "${rotate_output}" ]]; then
    local rotated_from rotated_retained
    rotated_from=$(echo "${rotate_output}" | sed -n 's/^ROTATED_FROM=//p' | head -1)
    rotated_retained=$(echo "${rotate_output}" | sed -n 's/^ROTATED_RETAINED=//p' | head -1)
    if [[ "${rotated_from}" =~ ^[0-9]+$ ]]; then
      # Lands as the first entry appended AFTER truncation -- ahead of
      # whatever else this tick's scripts log next -- making the
      # truncation self-documenting.
      info "rotate_log_if_needed: ${target} exceeded ${REVENIUM_LOG_MAX_BYTES} bytes (was ${rotated_from}) — truncated in place, retained last ${rotated_retained} bytes"
    fi
  fi
  return 0
}

# Phase 17 (D-10..D-13): two-subcommand probe for v1.3 guardrails CLI capability.
# Returns 0 if both subcommand families exist, non-zero otherwise (fail-open).
# Callers must warn + exit 0 on failure; this helper never logs or exits itself.
has_guardrails_cli() {
  revenium guardrails budget-rules --help >/dev/null 2>&1 && \
  revenium guardrails enforcement-events --help >/dev/null 2>&1
}

# Phase 26 (D-01/D-02): generic capability probe for a single CLI flag on a given
# `revenium` subcommand. Fail-open — returns non-zero (unsupported) on any error,
# including a missing CLI, a subcommand that rejects --help, or no match. Never
# logs, never exits itself; callers resolve the result into a shell variable via
# `if supports_flag ...; then VAR=true; fi` (never `VAR=$(supports_flag ...)` —
# `local x=$(...)` swallows the command substitution's exit status, see
# RESEARCH.md Pitfall 2).
#
# Usage: supports_flag "<subcommand words>" "<--flag>"
#   arg1 is deliberately word-split (unquoted) so multi-word subcommands like
#   "guardrails enforcement-events list" expand into separate positional args.
#   shellcheck disable=SC2086
supports_flag() {
  local help_text
  # Two-step capture instead of `revenium ... --help 2>&1 | grep -q` — `grep -q`
  # exits on its first match and can SIGPIPE the upstream `revenium` process;
  # under `pipefail` that surfaces as exit 141 and the probe would report
  # "unsupported" nondeterministically. The trailing `|| true` makes explicit
  # that this assignment's own exit status is deliberately not consulted.
  local probe_rc=0
  # shellcheck disable=SC2086
  help_text="$(revenium ${1} --help 2>&1)" || probe_rc=$?

  # INDETERMINATE vs NEGATIVE. A probe has three possible outcomes, and this
  # function used to collapse them into two:
  #
  #   non-empty help, flag not present  -> the flag is genuinely absent
  #   non-empty help, flag present      -> supported
  #   command failed, or said nothing   -> WE DO NOT KNOW
  #
  # The third was silently reported as "absent". Because every caller fails
  # open, that costs the metered row its optional dimensions
  # (--agentic-job-id / --trace-type / --squad-*) with no signal at all: the
  # output is byte-indistinguishable from a legitimate older-CLI install.
  # Measured 2026-08-19 across 8 instrumented full-suite runs: of 513 negative
  # probes per run, 123 returned rc=0 with ZERO bytes and 9 returned a
  # non-zero rc. Those 132 were not answers.
  #
  # The RESOLUTION stays fail-open on purpose — assuming "supported" here
  # would hand an old CLI a flag it rejects, which fails the whole meter call
  # rather than one dimension. What changes is that an indeterminate probe is
  # no longer SILENT. Rate-limited per (subcommand, flag) through the same
  # sentinel-directory pattern the warn band uses, because this runs in a
  # per-minute cron and an ungated warn here is how the log grew to millions
  # of lines before.
  #
  # SUPPORTS_FLAG_QUIET is an INTERNAL call-site switch (default false), not an
  # operator tunable and deliberately not in config-schema.md. It suppresses the
  # sentinel write and the warn above — and NOTHING else: the three-outcome
  # resolution, and the fail-open `return 1`, are identical either way, so a
  # quiet caller reaches exactly the same verdict as a loud one.
  #
  # It exists for read-only reporting scripts that promise not to touch
  # ${STATE_DIR}. subscriber-names.sh is the one such caller today: its D-11
  # guarantee is that revenium-metering.log is byte-identical before and after
  # every run, and it must write no file anywhere, because it prints unmasked
  # identity data about named individuals to an operator's own terminal and
  # nowhere else. Routing an indeterminate probe through warn() violated both
  # (a WARN line plus a .probe-warn sentinel) — which is what broke
  # test_phase63_subscriber_names.LogUntouchedTests on any host with no
  # `revenium` on PATH, CI included.
  #
  # No signal is lost when a caller goes quiet: suppressing the log line is only
  # legitimate BECAUSE that caller surfaces the same indeterminate result on its
  # own stderr, in the one place its contract designates. A quiet caller that
  # reported nothing at all would be hiding a real finding — do not add one.
  if [[ ${probe_rc} -ne 0 || -z "${help_text}" ]]; then
    if [[ "${SUPPORTS_FLAG_QUIET:-false}" != "true" ]]; then
      local probe_key flag_dir
      probe_key="$(printf '%s %s' "${1}" "${2}" | tr -c 'A-Za-z0-9._-' '_')"
      flag_dir="${PROBE_WARN_FLAGS_DIR}"
      if mkdir -p "${flag_dir}" 2>/dev/null \
         && [[ ! -e "${flag_dir}/${probe_key}" ]]; then
        : > "${flag_dir}/${probe_key}" 2>/dev/null || true
        warn "capability probe for '${2}' on 'revenium ${1}' was INDETERMINATE (exit ${probe_rc}, ${#help_text} bytes of help) — treating the flag as unsupported, so rows from this run omit it. This is not a confirmed absence."
      fi
    fi
    return 1
  fi
  # The capture above only moved the SIGPIPE off `revenium`; it did NOT remove
  # it. `printf ... | grep -q` reproduced the identical defect one level down —
  # grep exits on the first match and SIGPIPEs `printf`, and under `pipefail`
  # this function then returned 141 and reported a supported flag as absent.
  # Measured 2026-08-19: with help text past the pipe buffer and a match on
  # line 1, the pipeline form failed 200/200; the here-string form 0/200.
  #
  # This defect was LATENT, not active: a real `--help` fits the 64KB pipe
  # buffer today, so the writer finishes before grep exits. It becomes reachable
  # as the CLI's help grows. It therefore does NOT explain the ~1-in-4
  # full-suite flake in the page-size probe tests — that shim emits ~150 bytes,
  # far below the buffer — and PATH leakage to the real CLI is ruled out too
  # (v1.3.0 advertises --page on both probed subcommands). THAT FLAKE IS STILL
  # OPEN AND UNDIAGNOSED; do not read this fix as having closed it.
  #
  # A here-string is a temp FILE, not a pipe, so there is no reader to
  # disappear and no SIGPIPE to race. This CLOSES the window rather than
  # narrowing it; do not "simplify" it back into a pipeline.
  # The `([^A-Za-z0-9-]|$)` trailing boundary stops a probe for "--page" from
  # matching "--page-size". Without it, any CLI that advertises --page-size
  # (which includes every pre-v1.3.0 CLI this skill already calls today) would
  # false-positive as supporting --page.
  grep -qE -- "${2}([^A-Za-z0-9-]|\$)" <<< "${help_text}"
}

# Phase 32 Plan 03 (C-9/T-32-15): resolve a closed two-literal switch with
# env > config.json > hard-default precedence. Shared by api-event-report.sh
# (REVENIUM_EVENT_METERING_MODE / config key eventMeteringMode) and
# hermes-report.sh (REVENIUM_LEGACY_COMPLETIONS / config key
# legacyCompletions) so the two scripts can never disagree on how this
# resolution works.
#
# Callers MUST pass the RAW environment value captured BEFORE this file's own
# "${VAR:-default}" declarations above overwrote it (each caller captures its
# own raw value into a differently-named variable immediately after computing
# SCRIPT_DIR and before `source common.sh`) — passing the already-defaulted
# variable would make config.json unreachable whenever the operator simply
# left the env var unset, since it would never appear empty by the time this
# function saw it.
#
# Prints two lines on stdout: the resolved value, then "true"/"false" for
# whether the input was present but neither empty nor one of the two allowed
# literals (a typo). Callers warn on "true" using their own warn() — never
# silently, per T-32-15: a typo must never silently change billing behavior.
#
# Usage: resolve_switch_setting "${_RAW_ENV_VALUE}" configKeyName default_val allowed1 allowed2
resolve_switch_setting() {
  local raw_env="$1" config_key="$2" default_val="$3" allowed1="$4" allowed2="$5"
  local raw="${raw_env}"
  if [[ -z "${raw}" && -f "${CONFIG_FILE}" ]]; then
    raw=$(CONFIG_FILE="${CONFIG_FILE}" KEY="${config_key}" python3 - <<'PY' 2>/dev/null
import json, os
try:
    v = json.load(open(os.environ['CONFIG_FILE'])).get(os.environ['KEY'], '')
    print(v if isinstance(v, str) else '')
except Exception:
    print('')
PY
)
  fi
  case "${raw}" in
    "${allowed1}"|"${allowed2}")
      printf '%s\nfalse\n' "${raw}"
      ;;
    "")
      printf '%s\nfalse\n' "${default_val}"
      ;;
    *)
      printf '%s\ntrue\n' "${default_val}"
      ;;
  esac
}

CONSENT_CAPABILITIES="collectUsage classifyTasks reportToRevenium attributeSubscribers enforceBudgets estimateJobValue"

# consent_granted <capability>: exit 0 only when consent.json holds a literal
# JSON true for it. Fails closed, unlike the hooks' halt read, because here
# failing open would collect or transmit without consent.
consent_granted() {
  local capability="$1"
  [[ -f "${CONSENT_FILE}" ]] || return 1
  # -c rather than a heredoc: the reporters' spawn guards count heredoc
  # passes as data passes, and this is a gate, not a pass over data.
  CONSENT_FILE="${CONSENT_FILE}" CAPABILITY="${capability}" python3 -c '
import json, os, sys
try:
    with open(os.environ["CONSENT_FILE"], encoding="utf-8") as fh:
        record = json.load(fh)
    sys.exit(0 if isinstance(record, dict) and record.get(os.environ["CAPABILITY"]) is True else 1)
except Exception:
    sys.exit(1)
' 2>/dev/null
}

# exit_without_consent <capability> <what-is-skipped>: the one-line, once-per-
# capability log a stage writes when it stands down, so a paused reporter is
# visible in the log without a line every minute.
exit_without_consent() {
  local capability="$1" skipped="$2"
  local flag_dir="${MARKERS_DIR}/.consent-warn"
  local flag="${flag_dir}/${capability}.flag"
  if consent_granted "${capability}"; then
    rm -f "${flag}" 2>/dev/null || true
    return 0
  fi
  if [[ ! -f "${flag}" ]]; then
    mkdir -p "${flag_dir}" 2>/dev/null || true
    info "consent: ${capability} is not granted in ${CONSENT_FILE}; ${skipped} is off. Run: bash ${SKILL_DIR}/scripts/consent.sh status"
    : > "${flag}" 2>/dev/null || true
  fi
  exit 0
}

# Phase 21 (TRACE-01, v1.4 path foundation): walk state.db.sessions.parent_session_id
# to the root delegator and print it on stdout. Shells into the Python sidecar at
# scripts/get-root-session-id.py (canonical implementation per D-01).
# Production usage: root_sid="$(get_root_session_id "${sid}")"
# Fail-open per D-05: empty sid → empty stdout; missing python3 or sidecar failure
# → echoes the input sid unchanged (matches classifier.py fail-open semantics).
get_root_session_id() {
  local sid="${1:-}"
  if [[ -z "${sid}" ]]; then
    return 0
  fi
  # Batch fast path: when a caller has pre-resolved a whole tick's sids into a
  # TSV map (see get-root-session-id.py --batch), read the answer from there
  # instead of paying a python3 cold start per session. Measured 2026-09-18 on
  # a live host: 0.189s per call x 2,995 sessions = ~9.4 min of a single tick,
  # ~68% of it interpreter startup alone.
  #
  # A MISS FALLS THROUGH to the identical python3 call below rather than
  # returning the sid. That distinction is the whole safety argument: a miss
  # means the map did not cover this sid (built before the sid appeared, or
  # not built at all), which is NOT evidence that the sid is its own root.
  # Returning ${sid} on a miss would silently promote every subagent the map
  # missed into a root, and `root_sid == sid` is the gate that decides
  # whether a job is CREATED for a session -- so the cheap wrong answer here
  # is a billing-attribution change, not a performance detail.
  if [[ -n "${ROOT_SID_MAP_FILE:-}" && -f "${ROOT_SID_MAP_FILE}" ]]; then
    local mapped
    # -F$'\t' with an anchored, whole-field match: a plain grep would match a
    # sid that merely CONTAINS this one as a substring.
    mapped="$(awk -F'\t' -v want="${sid}" '$1 == want { print $2; exit }' \
      "${ROOT_SID_MAP_FILE}" 2>/dev/null || true)"
    if [[ -n "${mapped}" ]]; then
      printf '%s\n' "${mapped}"
      return 0
    fi
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' "${sid}"
    return 0
  fi
  python3 "${SKILL_DIR}/scripts/get-root-session-id.py" "${sid}" 2>/dev/null || printf '%s\n' "${sid}"
}

# Build the batch map consumed by get_root_session_id's fast path above.
# Takes newline-separated sids on stdin, writes the TSV to $1, and prints
# nothing. Never fatal: on any failure the map is left absent/empty and every
# caller falls back to the per-session path, which is exactly today's
# behaviour -- slower, never wrong.
build_root_sid_map() {
  local out_file="${1:-}"
  [[ -z "${out_file}" ]] && return 0
  if ! command -v python3 >/dev/null 2>&1; then
    return 0
  fi
  python3 "${SKILL_DIR}/scripts/get-root-session-id.py" --batch \
    >"${out_file}" 2>/dev/null || : >"${out_file}" 2>/dev/null || true
  return 0
}

# Phase 68 (D-17): POSITIVE evidence that a session is a root -- its `sessions`
# row exists AND its `parent_session_id` IS NULL. The bash twin of
# api-event-report.sh's `_is_confirmed_root`, and used only at SHIP sites
# (hermes-report.sh's per-marker --agentic-job-id and the auxiliary cache),
# never at a jobs-create site: `get_root_session_id` fails open, so
# `root_sid == sid` cannot tell "root" from "could not tell", and a fail-closed
# gate at a create site would mean no job at all.
#
# Three outcomes, because a ship site must not treat "could not ask" as "not a
# root": the completion's ledger line is written after the CLI call, so a job
# id withheld on a transient error is lost for good.
#   0  confirmed root: the row exists and parent_session_id IS NULL.
#   1  confirmed NOT a root: a non-NULL parent, no row, a sessions table with
#      no parent_session_id column (a schema fact, not a fault), an empty id,
#      or an id carrying a single quote. The id is interpolated into the SQL
#      string, and sessions.id is a Hermes-generated token that never
#      legitimately holds one (T-68-03).
#   2  could not tell: no sqlite3, state.db missing or unreadable, or sqlite3
#      exited non-zero for any reason other than the missing column (busy,
#      locked, killed). Callers defer and retry next tick; they never memoise
#      it.
# The 3s busy timeout rides a -cmd so a writer's brief lock is waited out
# rather than surfacing as rc 2. stderr is folded into the capture to tell
# "no such column" from a real fault. Nothing runs at source time; this file
# is sourced by the in-session hooks on every call.
session_is_confirmed_root() {
  local sid="${1:-}" answer rc
  [[ -z "${sid}" ]] && return 1
  [[ "${sid}" == *"'"* ]] && return 1
  [[ -f "${STATE_DB}" && -r "${STATE_DB}" ]] || return 2
  command -v sqlite3 >/dev/null 2>&1 || return 2
  answer="$(sqlite3 -readonly -cmd '.timeout 3000' "${STATE_DB}" "SELECT parent_session_id IS NULL FROM sessions WHERE id='${sid}';" 2>&1)"
  rc=$?
  if (( rc != 0 )); then
    [[ "${answer}" == *"no such column"* ]] && return 1
    return 2
  fi
  [[ "${answer}" == "1" ]] && return 0
  return 1
}

# Phase 61 (SUB-01..04/D-02): memoised schema-capability probe for the
# identity column. common.sh is sourced by the three in-session hooks on
# every LLM/tool call, so nothing runs at source time — only
# hermes-report.sh's per-minute cron path can afford a `sqlite3` cost, and
# even there a tick should pay the probe once, hence the memo.
#
# Fails OPEN to "absent" on any unreadable/empty capture, the same
# resolution `supports_flag` uses for its own indeterminate case (see the
# comment above that function): an install whose `sessions` table lacks the
# column, and every test fixture built by tests/_compat_helpers.py's
# `build_state_db` (which has no such column, across 139 call sites in 39
# files), must keep metering exactly as today.
_SESSIONS_HAS_USER_ID_MEMO=""
sessions_has_user_id() {
  if [[ -z "${_SESSIONS_HAS_USER_ID_MEMO}" ]]; then
    local cols
    # The capture happens INSIDE the command substitution so an unreadable
    # state.db resolves to an empty string, not a hung pipeline. Anchored
    # here-string `grep -qx`, not `| grep -q` — see the SIGPIPE note above
    # supports_flag: a pipeline reader that exits on its first match can
    # SIGPIPE the upstream writer, and under `pipefail` that surfaces as a
    # nondeterministic false negative.
    cols="$(sqlite3 "${STATE_DB}" "PRAGMA table_info(sessions);" 2>/dev/null | cut -d'|' -f2)"
    if grep -qx 'user_id' <<< "${cols}"; then
      _SESSIONS_HAS_USER_ID_MEMO="yes"
    else
      _SESSIONS_HAS_USER_ID_MEMO="no"
    fi
  fi
  [[ "${_SESSIONS_HAS_USER_ID_MEMO}" == "yes" ]]
}

# Phase 68 (D-17): memoised schema-capability probe for
# `sessions.parent_session_id`, built exactly like sessions_has_user_id above
# (anchored here-string `grep -qx`, never `| grep -q`). Three outcomes:
#   0  the column is present.
#   1  a successful PRAGMA returned columns and this is not one of them.
#   2  could not tell: the PRAGMA failed, state.db is missing, or the capture
#      was empty (a locked database, or no sessions table).
# Only 0 and 1 are memoised. Its only caller picks the wording of a
# once-per-host warn (hermes-report.sh `_parent_column_absent_warn_once`), and
# that warn writes a permanent sentinel, so caching a transient failure as
# "absent" would assert a false schema claim on a host that has the column and
# then suppress the real warning forever. The database is opened -readonly so
# the probe can never create it. Nothing runs at source time.
_SESSIONS_HAS_PARENT_SESSION_ID_MEMO=""
sessions_has_parent_session_id() {
  if [[ -z "${_SESSIONS_HAS_PARENT_SESSION_ID_MEMO}" ]]; then
    local pragma rc cols
    [[ -f "${STATE_DB}" && -r "${STATE_DB}" ]] || return 2
    pragma="$(sqlite3 -readonly -cmd '.timeout 3000' "${STATE_DB}" "PRAGMA table_info(sessions);" 2>/dev/null)"
    rc=$?
    (( rc == 0 )) && [[ -n "${pragma}" ]] || return 2
    cols="$(cut -d'|' -f2 <<< "${pragma}")"
    if grep -qx 'parent_session_id' <<< "${cols}"; then
      _SESSIONS_HAS_PARENT_SESSION_ID_MEMO="yes"
    else
      _SESSIONS_HAS_PARENT_SESSION_ID_MEMO="no"
    fi
  fi
  [[ "${_SESSIONS_HAS_PARENT_SESSION_ID_MEMO}" == "yes" ]] && return 0
  return 1
}

# Phase 61 (SUB-01/SUB-02/SUB-04/D-03/D-05/D-06/D-07): resolve a session's
# actor into a namespaced subscriber key. Pure bash, no I/O, always exits 0.
# Prints exactly one line on stdout: "<status>|<key>" — status one of
# ok/none/rejected, key populated only when status is ok.
#
# One line rather than resolve_switch_setting's two-line "<value>\n<warned>"
# shape (see that function above): this is called once per identity-bearing
# session inside a per-minute cron loop, and "<status>|<key>" parses with
# pure parameter expansion (`${out%%|*}` / `${out#*|}`) at zero extra forks,
# where the two-line form costs two `sed` subshells per call.
# resolve_switch_setting's shape stays correct for its own once-per-process
# callers.
resolve_subscriber_id() {
  local source="$1" user_id="$2"
  # WR-01: pin the collation locale for THIS FUNCTION ONLY. `[:space:]` below is
  # locale-dependent -- measured: under a UTF-8 locale bash matches NBSP
  # (U+00A0) as space, under C/POSIX it does not. The event path's Python
  # builder never treats NBSP as whitespace, so an unpinned locale lets two
  # implementations of one PERMANENTLY-metered key format disagree on exactly
  # that character. Nothing in cron.sh, install-cron.sh or the crontab line
  # pins a locale, so production inherits whatever cron happens to give it --
  # which means the equivalence test's own `LC_ALL=C` pin was proving agreement
  # under conditions production does not guarantee.
  #
  # Scoped with `local` rather than exported: a global LC_ALL would change
  # sorting and date formatting for every other caller in this file. C is the
  # right side to pin to because it is the stricter one -- it trims less, so a
  # value containing NBSP is REJECTED as unsafe rather than silently trimmed
  # into a different key by one implementation and not the other.
  local LC_ALL=C LC_CTYPE=C
  # Trim leading/trailing whitespace — bash 3.2, no extglob, no associative
  # arrays. Mirrors correct-assessment.sh's MECHANISM trim (scripts/correct-
  # assessment.sh:158-159).
  # shellcheck disable=SC2295
  source="${source#"${source%%[![:space:]]*}"}"
  source="${source%"${source##*[![:space:]]}"}"
  # shellcheck disable=SC2295
  user_id="${user_id#"${user_id%%[![:space:]]*}"}"
  user_id="${user_id%"${user_id##*[![:space:]]}"}"

  if [[ -z "${user_id}" ]]; then
    # D-07's whole gate, and 97% of sessions on every tick — this branch
    # must NEVER log. CLAUDE.md's ungated-per-tick-warn anti-pattern is what
    # produced 9,039,937 log lines in 27 days on this repo's own fleet host.
    printf 'none|\n'
    return 0
  fi

  # Fail CLOSED, never a guess (D-03): a wrong value here lands on
  # permanently metered rows that cannot be amended, and an
  # un-namespaceable id voids D-05's collision guarantee. Reject the fixed
  # transport-unsafe sentinel (the SQL delimiter-safety CASE in
  # hermes-report.sh's main SELECT writes this literal when a raw value
  # would otherwise corrupt the pipe-delimited row) and any value in either
  # argument that could itself corrupt that row contract or the TSV
  # subscriber map: a pipe, a tab, a CR, an LF, or the unit separator
  # (0x1F). The unit separator is added here (Phase 62, D-12): this key now
  # also crosses a THIRD transport, api-event-report.sh's per-session map,
  # whose own field delimiter IS 0x1F -- so one rejection set has to cover
  # the pipe-delimited session row, the tab-separated subscriber map, AND
  # that map, or this helper and its Python mirror there cannot be
  # equivalent over the full input space: the Python side must reject 0x1F
  # to keep its own map parseable, and a bash side that accepted it would be
  # a documented divergence instead of a proof
  # (tests/test_phase62_subscriber_key_equivalence.py).
  case "${user_id}" in
    "__revenium_unsafe_user_id__"|*'|'*|*$'\t'*|*$'\r'*|*$'\n'*|*$'\x1f'*)
      printf 'rejected|\n'
      return 0
      ;;
  esac
  case "${source}" in
    # The SOURCE sentinel must be rejected here for the same reason the
    # user_id sentinel is, and it was not: the SQL upstream converts a
    # transport-unsafe source into '__revenium_unsafe_source__' BEFORE this
    # helper sees it, so a raw-delimiter test alone never fires and the
    # sentinel was accepted as a legitimate namespace -- yielding the
    # fabricated key '__revenium_unsafe_source__:<id>'. That is worse than the
    # field-shift it replaced: every distinct unsafe source collapses to ONE
    # key, so two different actors share an identity, which is precisely the
    # collision D-05's namespacing exists to make impossible.
    "__revenium_unsafe_source__"|*'|'*|*$'\t'*|*$'\r'*|*$'\n'*|*$'\x1f'*)
      printf 'rejected|\n'
      return 0
      ;;
  esac
  if [[ -z "${source}" ]]; then
    printf 'rejected|\n'
    return 0
  fi

  # The source column VERBATIM as the namespace, no allowlist (D-06), and no
  # branch anywhere on whether the actor looks like a bot, an app or a
  # person (D-12/SUB-04).
  printf 'ok|%s:%s\n' "${source}" "${user_id}"
}

# Phase 61 (T-61-01), renamed and recommented Phase 63 (WR-02/D-13): masks
# ONLY an email-shaped subscriber value -- the part after the first ":"
# containing an "@" -- to "<ns>:<first-char>***@<domain>". Every other
# shape, including a raw Slack member id (e.g. slack:U02C12JG78F) or a
# webhook token, passes through UNCHANGED, by design: neither is
# human-readable without separate access to the Slack workspace or the
# webhook's own system, and masking it would make revenium-metering.log --
# the artifact operators paste into support tickets and that diagnose.sh
# prints -- uncorrelatable with state.db for the 99% case operators
# actually triage. WR-02 found an earlier version of this comment claiming
# broader protection than the code delivers; D-13 is the correction, made
# on the merits, not a behavior change.
#
# Despite that narrow scope, this is still the SINGLE CHOKEPOINT every
# subscriber value must cross before it can reach the log (D-14) -- that
# invariant is exactly what made CR-01 findable, when one of three call
# sites had forgotten it. A hashed key under subscriberEmailMode=obfuscated
# (Phase 63) has no "@", so it falls to the pass-through branch below and
# logs verbatim -- which is correct, since a 64-hex digest is already
# opaque, and is why no caller branches on the mode.
#
# The RESOLVED value handed to any emission site is never masked -- only
# this log-facing copy is.
mask_subscriber_email_for_log() {
  local key="$1"
  local ns="${key%%:*}"
  local rest="${key#*:}"
  case "${rest}" in
    *"@"*)
      local local_part="${rest%%@*}"
      local domain_part="${rest#*@}"
      printf '%s:%s***@%s\n' "${ns}" "${local_part:0:1}" "${domain_part}"
      ;;
    *)
      printf '%s\n' "${key}"
      ;;
  esac
}

# Phase 63 (SUB-06/D-01/D-02/D-04/D-05/D-06): resolve the subscriber-email
# obfuscation switch. Same two-value, env > config.json > default shape as
# every other closed-two-literal switch in this file (resolve_switch_setting,
# above): "plaintext" | "obfuscated", default "plaintext" (SUB-06 requires
# it, and plaintext is what an install metered before this switch existed).
#
# Deliberately NOT declared with a `:-` default anywhere in this file
# (search this file for REVENIUM_SUBSCRIBER_EMAIL_MODE -- there is exactly
# one occurrence, the argument below): that declaration is the SOLE reason
# the event/aux switches (REVENIUM_EVENT_METERING_MODE, REVENIUM_AUX_METERING)
# need a pre-`source common.sh` raw-env capture in their calling script --
# without it, common.sh's own default would destroy the
# unset-versus-explicit distinction resolve_switch_setting needs to reach
# config.json. Omitting the declaration here means no caller of THIS
# function needs that dance: "${REVENIUM_SUBSCRIBER_EMAIL_MODE:-}" below
# reads the real, still-unset-if-unset process environment.
#
# Does NOT call warn() itself -- warning on an unrecognised value is the
# caller's job, exactly as api-event-report.sh warns for eventMeteringMode.
# common.sh is also sourced by the three in-session hooks (pre_llm_call.sh,
# pre_tool_call.sh, post_tool_call.sh), and a source-time warn here would
# write to the cron log on every single LLM call.
resolve_subscriber_email_mode() {
  resolve_switch_setting "${REVENIUM_SUBSCRIBER_EMAIL_MODE:-}" "subscriberEmailMode" "plaintext" "plaintext" "obfuscated"
}

# Phase 63 (SUB-06/D-01/D-02/D-04/D-05/D-06): the ONE chokepoint that turns a
# resolved subscriber key into the two wire values a `meter completion` call
# emits. Takes the already-resolved key (resolve_subscriber_id's own
# "<source>:<user_id>" format, D-05 of Phase 61) and the resolved mode
# (resolve_subscriber_email_mode's line one), and prints exactly ONE line,
# "<wire_id>|<wire_email>" -- mirroring resolve_subscriber_id's own
# single-line pipe-delimited shape, for the identical reason recorded above
# that function: a per-session cron loop cannot afford two `sed` subshells
# per call. `|` is a safe delimiter here because resolve_subscriber_id
# already rejects a pipe, tab, CR, LF and 0x1F in both of its own arguments,
# so neither half of this function's input can itself contain one.
#
# Applying this ONCE, here, rather than at each of the four `meter
# completion` call sites, is deliberate (DD-2 in 63-01-PLAN.md): four sites
# independently producing one permanent wire format is the exact divergence
# class Phase 62 D-01/D-02 needed an equivalence test for.
#
# D-02: only the "email" namespace is touched by the mode. Every OTHER
# source (slack, etc.) ships its key verbatim in BOTH modes and never gets a
# populated wire_email -- this switch is scoped to the email source, not to
# "every subscriber id".
#
# D-06: under obfuscation, wire_email is ALWAYS empty -- never populated
# with the digest. A hash is not a reachable email address; putting one in
# the email field would be the same class of fabrication this repo already
# refuses for --skill-kind/--skill-plugin-name (Phase 62 D-06): a guessed
# value poisons the dimension.
#
# Idempotent in "obfuscated" mode -- load-bearing, not defensive: when the
# part after "email:" already matches ^[0-9a-f]{64}$ it is passed through
# UNCHANGED and no second digest is computed. The auxiliary path
# (63-02-PLAN.md) reads an already-wire-transformed key back out of the
# seven-field aux_session_ctx cache and calls this helper on it a second
# time; without idempotency that call would hash the hash and publish a
# second, different permanent key for the same actor (Phase 62 D-09 records
# aux_session_ctx's parse as a strict seven-field check with three
# producers and one consumer -- widening it to an eighth field is
# explicitly NOT the fix here). The hex test is safe because a real email
# address always contains an "@", and ^[0-9a-f]{64}$ contains no "@", so no
# legitimate address can ever collide with an already-hashed value.
resolve_subscriber_wire_pair() {
  local key="$1" mode="$2"
  if [[ -z "${key}" ]]; then
    printf '|\n'
    return 0
  fi
  # Who prompted Hermes is a third party's identity, so it needs its own
  # consent on top of reportToRevenium. Without it the row ships with no
  # subscriber flags, the same shape as a session with no resolvable actor.
  if ! consent_granted attributeSubscribers; then
    printf '|\n'
    return 0
  fi
  local ns="${key%%:*}" rest="${key#*:}"
  if [[ "${ns}" != "email" ]]; then
    # D-02: every non-email source ships verbatim, in both modes, with no
    # wire_email -- the switch's scope stops at this branch.
    printf '%s|\n' "${key}"
    return 0
  fi
  if [[ "${mode}" != "obfuscated" ]]; then
    # Plaintext, or any caller that never resolved the mode: meters exactly
    # as it did before this switch existed.
    printf '%s|%s\n' "${key}" "${rest}"
    return 0
  fi
  if [[ "${rest}" =~ ^[0-9a-f]{64}$ ]]; then
    # Idempotency guard (see function comment above): already a 64-hex
    # digest -- pass through unchanged rather than hashing a hash.
    printf 'email:%s|\n' "${rest}"
    return 0
  fi
  # D-04/D-05: SHA-256, the full untruncated 64 hex chars, UNSALTED, no
  # case-fold, no Unicode normalisation. Three properties of the expression
  # below are part of the PERMANENT wire format D-04 locks in:
  #   - not sliced: both existing hashlib.sha256 heredocs in this repo
  #     (hermes-report.sh ~1522, setup-guardrails.sh ~627) take a prefix; a
  #     sliced digest here would be a DIFFERENT, permanently-embedded
  #     format.
  #   - utf-8 over the address exactly as stored, with no casefold() and no
  #     unicodedata.normalize(): folding or normalising would let two
  #     byte-distinct addresses collapse into one subscriber row -- the
  #     collision D-04 rejected masking for.
  #   - no salt (D-05): deterministic across hosts, fleet profiles and
  #     reinstalls, at the documented, accepted cost of
  #     dictionary-reversibility for a guessable address.
  # Forked only when mode=obfuscated AND namespace=email (both already true
  # by this point), so the 97% no-actor path and the 99% slack-source path
  # pay nothing (T-63-06).
  local digest
  digest=$(SUBSCRIBER_EMAIL="${rest}" python3 - <<'PY'
import hashlib, os
print(hashlib.sha256(os.environ['SUBSCRIBER_EMAIL'].encode('utf-8')).hexdigest())
PY
)
  printf 'email:%s|\n' "${digest}"
}

# Phase 63 Plan 03 (D-07): discloses a MID-LIFE flip of subscriberEmailMode
# exactly once per install, rate-limited through SUBSCRIBER_MODE_FLAGS_DIR
# (common.sh, above) rather than firing every tick -- CLAUDE.md's own
# measured cost of an ungated per-tick warn (9,039,937 log lines in 27 days
# on this repo's own fleet host) is why this cannot be a bare `warn` inside
# resolve_subscriber_email_mode itself.
#
# Takes the ALREADY-RESOLVED mode as its only argument (never re-resolves
# it) and returns 0 unconditionally, like every other best-effort helper
# in this file -- a failed mkdir/touch (e.g. a read-only state dir)
# degrades to metering proceeding with no disclosure this run, never to a
# failed reporter.
#
# The should-warn decision is made BEFORE the current mode's own sentinel
# is written, and the sentinel is written BEFORE the warn is attempted --
# in that order, deliberately -- so a `warn` that fails, or a run that
# dies mid-tick right after the sentinel lands, can never produce a
# SECOND disclosure on the next run. The cost of that ordering is a
# theoretical missed disclosure on a crash in the narrow window between
# the sentinel write and the warn call; the alternative (warn-then-write)
# risks the unbounded-repeat failure mode this whole mechanism exists to
# prevent, which is strictly worse for a log that is truncated in place.
#
# Warns in exactly two cases:
#   1. A sentinel for the OTHER mode already exists and this mode's own
#      sentinel does not -- a genuine mid-life flip, in either direction.
#   2. This mode is "obfuscated", NEITHER mode's sentinel exists yet, and
#      LEDGER_FILE is non-empty -- this install metered under the
#      plaintext spelling before SUBSCRIBER_MODE_FLAGS_DIR existed, so the
#      upgrade itself IS the flip (there is no earlier sentinel to prove
#      it against).
# A fresh install with an empty or absent ledger, or ten further ticks in
# an already-disclosed mode, hits neither case: the outer
# `[[ ! -e "${current_sentinel}" ]]` guard alone makes every one of those
# runs, after the first, a no-op -- including a SECOND script (e.g.
# api-event-report.sh right after hermes-report.sh in the same flipped
# tick) that resolves the identical mode, PROVIDED the two run
# sequentially, as they do inside one cron.sh invocation's six stages: the
# first caller's sentinel write is what the second caller's own check
# sees, so at most one of the two disclosures per tick per install, never
# two.
#
# THAT GUARANTEE IS SEQUENTIAL-ONLY (review WR-03), not a lock -- narrowing
# a TOCTOU window is not the same as closing it (this project's own
# recorded lesson). Neither hermes-report.sh nor api-event-report.sh takes
# cron.lock on its own; only cron.sh does, and both scripts are documented
# as independently invocable (CLAUDE.md). If an operator runs one reporter
# by hand while the other is mid-run with the same newly-flipped mode --
# or two cron ticks overlap because the first ran long -- both processes
# can read `[[ ! -e "${current_sentinel}" ]]` as true before either has
# written its own sentinel, and both will warn. The cost of that race is
# bounded to a duplicate `warn()` log line, never a double-billed
# completion or a lost disclosure, and it is NOT closed here -- only the
# ordinary sequential-cron case is.
warn_subscriber_mode_flip_once() {
  local mode="$1"
  local other_mode="obfuscated"
  [[ "${mode}" == "obfuscated" ]] && other_mode="plaintext"

  mkdir -p "${SUBSCRIBER_MODE_FLAGS_DIR}" 2>/dev/null

  local current_sentinel="${SUBSCRIBER_MODE_FLAGS_DIR}/${mode}"
  local other_sentinel="${SUBSCRIBER_MODE_FLAGS_DIR}/${other_mode}"
  local should_warn=false

  if [[ ! -e "${current_sentinel}" ]]; then
    if [[ -e "${other_sentinel}" ]]; then
      should_warn=true
    elif [[ "${mode}" == "obfuscated" && -s "${LEDGER_FILE}" ]]; then
      should_warn=true
    fi
  fi

  : > "${current_sentinel}" 2>/dev/null || true

  if [[ "${should_warn}" == "true" ]]; then
    warn "subscriberEmailMode/REVENIUM_SUBSCRIBER_EMAIL_MODE resolved to '${mode}', different from this install's previously observed setting: every email-source actor now has TWO permanent subscriber keys, one on rows already metered and a differently-spelled one on rows metered from now on -- neither set can be amended or deleted, and both keys are the SAME person."
  fi
  return 0
}

# Phase 61 (SUB-03/D-08/D-09): build the batch map consumed by
# hermes-report.sh's per-tick inheritance lookup, mirroring
# build_root_sid_map's contract exactly: never fatal, returns 0
# unconditionally, and on any failure leaves the file present and empty so
# every lookup misses and nothing is inherited.
#
# One TAB-separated "<sid>\t<source>\t<user_id>" line per identity-bearing
# row, restricted to rows whose user_id is neither NULL nor blank after
# TRIM. The key itself is NOT formatted here: resolve_subscriber_id owns the
# "<source>:<user_id>" format, and a second copy of it in SQL is exactly the
# two-code-paths-one-wire-field divergence D-01 rejected. user_id uses the
# SAME delimiter-safety CASE expression as the main SELECT in
# hermes-report.sh, so a transport-unsafe value is COUNTABLE by the caller
# instead of silently corrupting this file's row shape.
#
# ALL THREE fields are sanitised, not just user_id. This row is TAB
# separated, so a TAB anywhere in it shifts every later field and a
# newline splits one row into two -- guarding only user_id left the other
# two columns able to do exactly the corruption the guard exists to stop.
# A TAB in `source`, for instance, made the lookup read a truncated source
# and a fragment of the source as the user id, fabricating a plausible
# key instead of rejecting an unsafe one. Sanitising one of three fields
# is the 'guard that exists but is too weak' pattern.
build_subscriber_map() {
  local out_file="${1:-}"
  [[ -z "${out_file}" ]] && return 0
  : > "${out_file}" 2>/dev/null || true
  if ! sessions_has_user_id; then
    return 0
  fi
  if ! command -v sqlite3 >/dev/null 2>&1; then
    return 0
  fi
  sqlite3 "${STATE_DB}" "
    SELECT CASE WHEN id GLOB '*[|' || char(9) || char(10) || char(13) || ']*'
                THEN '__revenium_unsafe_session_id__'
                ELSE COALESCE(id, '') END
           || char(9) ||
           CASE WHEN source GLOB '*[|' || char(9) || char(10) || char(13) || ']*'
                THEN '__revenium_unsafe_source__'
                ELSE COALESCE(source,'') END
           || char(9) ||
           CASE WHEN user_id GLOB '*[|' || char(9) || char(10) || char(13) || ']*'
                THEN '__revenium_unsafe_user_id__'
                ELSE COALESCE(user_id, '') END
    FROM sessions
    WHERE user_id IS NOT NULL AND TRIM(user_id) != '';
  " >"${out_file}" 2>/dev/null || : >"${out_file}" 2>/dev/null || true
  return 0
}

# Phase 28 (TRACE-03): resolve the markers directory that OWNS a given session
# identifier, mirroring classifier._paths_for_session's per-session resolution
# for the multiplexed-profile case. Shells into the Python sidecar at
# scripts/resolve-markers-dir.py (canonical implementation, deliberately not
# shared code with classifier.py — see that file's docstring).
# Production usage: markers_dir="$(resolve_markers_dir "${sid}")"
# Fail-open per the sidecar's own contract: empty sid → empty stdout; missing
# python3 or sidecar failure → prints the process-level MARKERS_DIR unchanged.
resolve_markers_dir() {
  local sid="${1:-}"
  if [[ -z "${sid}" ]]; then
    return 0
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' "${MARKERS_DIR}"
    return 0
  fi
  python3 "${SKILL_DIR}/scripts/resolve-markers-dir.py" "${sid}" 2>/dev/null || printf '%s\n' "${MARKERS_DIR}"
}

# One profile per process (third catalog review): true (0) when a
# resolve_markers_dir answer names another profile's markers directory, i.e.
# the session is not this process's to report. On a multiplexed gateway one
# state.db holds every profile's sessions, and shipping them from here would
# send them under this profile's credentials and consent. Both sides are
# normalised the way the sidecar's pathlib already normalises its answer
# (repeated slashes, "/./", a trailing slash), so a REVENIUM_STATE_DIR spelled
# with a trailing slash can never make the process's own directory look
# foreign and silently stop all metering. An empty answer is "own", the
# resolver's fail-open. No subshell: this runs once per session per tick.
markers_dir_is_other_profile() {
  local candidate="${1:-}" own="${MARKERS_DIR:-}"
  local dbl='//' dot='/./' one='/'
  [[ -z "${candidate}" || -z "${own}" ]] && return 1
  [[ "${candidate}" == "${own}" ]] && return 1
  while [[ "${candidate}" == *"${dbl}"* ]]; do candidate="${candidate//"${dbl}"/${one}}"; done
  while [[ "${candidate}" == *"${dot}"* ]]; do candidate="${candidate//"${dot}"/${one}}"; done
  [[ "${candidate}" != "${one}" ]] && candidate="${candidate%/}"
  while [[ "${own}" == *"${dbl}"* ]]; do own="${own//"${dbl}"/${one}}"; done
  while [[ "${own}" == *"${dot}"* ]]; do own="${own//"${dot}"/${one}}"; done
  [[ "${own}" != "${one}" ]] && own="${own%/}"
  [[ "${candidate}" != "${own}" ]]
}

# Phase 32 (EVT-03): resolve the api-events spool directory that OWNS a given
# session identifier — the same per-session, per-profile resolution as
# resolve_markers_dir above, generalized onto a second subdirectory (see
# scripts/resolve-markers-dir.py's resolve_state_subdir). Shells into the
# SAME sidecar with a second "api-events" argument rather than a new file.
# Production usage: spool_dir="$(resolve_spool_dir "${sid}")"
# Fail-open, identical contract to resolve_markers_dir: empty sid → empty
# stdout; missing python3 or sidecar failure → prints the process-level
# EVENT_SPOOL_DIR unchanged.
resolve_spool_dir() {
  local sid="${1:-}"
  if [[ -z "${sid}" ]]; then
    return 0
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' "${EVENT_SPOOL_DIR}"
    return 0
  fi
  python3 "${SKILL_DIR}/scripts/resolve-markers-dir.py" "${sid}" "api-events" 2>/dev/null || printf '%s\n' "${EVENT_SPOOL_DIR}"
}

# --trace-name for the trace whose ROOT session's marker file is `$1` (a path):
# prints one cleaned line, or nothing. The rule (latest job marker's job_name,
# else the first marker's task_type) lives in split_strategies.resolve_trace_name
# so the legacy reporter's main loop, its auxiliary pass and the event reporter
# cannot disagree about a trace's name. Production usage:
#   trace_name="$(resolve_trace_name_at "${root_markers_dir}/${root_sid}.jsonl")"
# Fail-open and silent: a missing file, a missing python3 or any error prints
# nothing, and every caller then omits --trace-name.
resolve_trace_name_at() {
  local markers_path="${1:-}" root_sid="${2:-}"
  # The root session's Hermes title wins when it exists (see
  # resolve_session_title for why); the markers are the fallback.
  if [[ -n "${root_sid}" ]]; then
    local title
    title="$(resolve_session_title "${root_sid}")"
    if [[ -n "${title}" ]]; then
      printf '%s\n' "${title}"
      return 0
    fi
  fi
  [[ -n "${markers_path}" && -f "${markers_path}" ]] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  SCRIPTS_PATH="${SKILL_DIR}/scripts" MARKERS_PATH="${markers_path}" python3 - <<'PY' 2>/dev/null || true
import os
import sys

try:
    sys.path.insert(0, os.environ['SCRIPTS_PATH'])
    from split_strategies import resolve_trace_name
    name = resolve_trace_name(os.environ['MARKERS_PATH'])
    if name and '\n' not in name and '\r' not in name:
        print(name)
except Exception:
    pass
PY
}

# The title Hermes gave a session (sessions.title in STATE_DB), as a trace
# name: one line, at most 128 characters, or nothing.
#
# Why the title and not the classifier's job name: Revenium names a trace from
# the first transaction that carries a name. Hermes titles a session within
# about a second of its start; the classifier writes its markers only after
# the first turn completes. On ent (2026-10-13) a root session's first six
# rows shipped at 14:00-14:05, the classifier markers landed at 14:08, and the
# trace stayed "Unnamed" although every later row carried the job name. The
# title is there before the first row can ship, so every row names the trace
# the same way.
#
# sqlite3 CLI, not python3: this runs once per metered root session and must
# not add an interpreter spawn (tests/test_reporter_spawn_guards.py). The id
# is checked against the session-id charset before it is interpolated, so it
# can never close the SQL string literal. Fail-open and silent: no sqlite3, a
# Hermes without the column, a locked db or no title all print nothing.
resolve_session_title() {
  local sid="${1:-}"
  [[ -n "${sid}" && "${sid}" != *[!A-Za-z0-9_:.-]* ]] || return 0
  [[ -n "${STATE_DB:-}" && -f "${STATE_DB}" ]] || return 0
  command -v sqlite3 >/dev/null 2>&1 || return 0
  local title
  title="$(sqlite3 -readonly -cmd ".timeout 1500" "${STATE_DB}" \
    "SELECT substr(trim(replace(replace(replace(title, char(10), ' '), char(13), ' '), char(9), ' ')), 1, 128)
       FROM sessions WHERE id = '${sid}' LIMIT 1;" 2>/dev/null | tr -d '\000-\037\177' | head -1)" || true
  [[ -n "${title}" ]] && printf '%s\n' "${title}"
  return 0
}

# Phase 42 (D-15): resolve the job-assessments sidecar directory that OWNS a
# given session identifier -- same per-session, per-profile resolution as
# resolve_spool_dir above, generalized onto a third subdirectory.
# Production usage: assessments_dir="$(resolve_assessments_dir "${sid}")"
# Fail-open, identical contract to resolve_markers_dir/resolve_spool_dir:
# empty sid → empty stdout; missing python3 or sidecar failure → prints the
# process-level JOB_ASSESSMENTS_DIR unchanged.
resolve_assessments_dir() {
  local sid="${1:-}"
  if [[ -z "${sid}" ]]; then
    return 0
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' "${JOB_ASSESSMENTS_DIR}"
    return 0
  fi
  python3 "${SKILL_DIR}/scripts/resolve-markers-dir.py" "${sid}" "job-assessments" 2>/dev/null || printf '%s\n' "${JOB_ASSESSMENTS_DIR}"
}

# quick-260605: resolve the Revenium teamId for CLI calls that require it
# (jobs create/outcome). Prefers the REVENIUM_TEAM_ID env override, then falls
# back to parsing `revenium config show`. Prints the team-id on stdout, or an
# empty string when unresolved. Mirrors guardrail-check.sh's resolution so every
# caller agrees on one source of truth.
#
# Why this exists: `revenium jobs create` requires teamId. When it is absent the
# CLI returns HTTP 400 / exit 4 ("Missing request parameter: teamId"), which the
# cron's 409-only success detection treats as a generic failure — so the
# JOB:created ledger line is never written and the outcome stays deferred forever
# (OUTCOME-04). Resolving + passing teamId explicitly, plus a loud warn when it is
# missing, turns that silent permanent failure into a diagnosable one.
#
# ANSI-safe via a literal ESC byte (portable across BSD/GNU sed); whitespace
# stripped. Empty output is the contract for "unresolved" — callers must guard.
resolve_team_id() {
  if [[ -n "${REVENIUM_TEAM_ID:-}" ]]; then
    printf '%s\n' "${REVENIUM_TEAM_ID}"
    return 0
  fi
  local esc
  esc=$(printf '\033')
  revenium config show 2>/dev/null \
    | sed "s/${esc}\[[0-9;]*m//g" \
    | sed -n 's/.*Team ID:[[:space:]]*//p' \
    | head -1 \
    | tr -d '[:space:]'
}

# BUG-3 (multi-profile fan-out): enumerate the Hermes profile homes on this host
# for fleet install/uninstall operations. Prints one TAB-separated
# "<name>\t<home>" line per profile: the default profile first ("default" →
# ${HERMES_DEFAULT_HOME:-${HOME}/.hermes}), then one line per
# ${HERMES_DEFAULT_HOME}/profiles/*/ directory (Hermes' per-profile home layout,
# see user-guide/profiles.md — "~/.hermes/profiles/<name>/"). The base is the
# real DEFAULT home, NOT the possibly-overridden HERMES_HOME, so a fleet install
# enumerates every profile regardless of which home this process was pointed at.
# `hermes profile list` is the canonical enumerator (reference/profile-commands.md)
# but scanning the profiles/ dir needs no CLI and works headless — both modes of
# multi-profile-gateways.md (one-process-per-profile and the multiplexed single
# gateway) keep each profile's home under this path.
hermes_profile_homes() {
  local base="${HERMES_DEFAULT_HOME:-${HOME}/.hermes}"
  printf 'default\t%s\n' "${base}"
  local d name
  if [[ -d "${base}/profiles" ]]; then
    for d in "${base}/profiles"/*/; do
      [[ -d "${d}" ]] || continue
      name="$(basename "${d}")"
      # Skip a literal "default" profile dir — the default home is already emitted.
      [[ "${name}" == "default" ]] && continue
      printf '%s\t%s\n' "${name}" "${d%/}"
    done
  fi
}

# BUG-3: derive the default per-profile AGENT dimension name. The default
# profile keeps the historical "Hermes"; named profiles attribute to
# "Hermes-<profile>" so each profile's completions land under a distinct AGENT
# (--agent argv). Operators override per profile via REVENIUM_AGENT_NAME.
default_agent_name_for_profile() {
  local profile="${1:-default}"
  if [[ -z "${profile}" || "${profile}" == "default" ]]; then
    printf 'Hermes\n'
  else
    printf 'Hermes-%s\n' "${profile}"
  fi
}

# BUG-2 (organization-vs-agent hygiene): warn when organizationName looks like it
# was mistakenly set to the agent/profile identity instead of the ORGANIZATION
# dimension (a company/product, e.g. "tableforone"). Per-agent attribution is the
# AGENT dimension (REVENIUM_AGENT_NAME / --agent), NOT organizationName. Best-effort
# heuristic — only warns, never mutates or fails.
warn_if_org_looks_like_agent() {
  local org="${1:-}"
  [[ -z "${org}" ]] && return 0
  local agent="${REVENIUM_AGENT_NAME:-Hermes}"
  # Case-insensitive exact match, or the "Hermes"/"Hermes-<profile>" family.
  local org_lc agent_lc
  org_lc="$(printf '%s' "${org}" | tr '[:upper:]' '[:lower:]')"
  agent_lc="$(printf '%s' "${agent}" | tr '[:upper:]' '[:lower:]')"
  if [[ "${org_lc}" == "${agent_lc}" || "${org_lc}" == hermes || "${org_lc}" == hermes-* ]]; then
    warn "organizationName='${org}' looks like an AGENT name, not an ORGANIZATION. The ORGANIZATION dimension should be a company/product (e.g. 'tableforone'); per-agent attribution is the AGENT dimension via REVENIUM_AGENT_NAME/--agent. See references/setup.md."
  fi
  return 0
}

# Hermes stores input with the cache read taken out for every provider except
# Anthropic (hermes-agent normalize_usage). Revenium takes the read out of the
# input itself on OpenAI-family models (OpenAI, Azure OpenAI, xAI, Groq), so
# those rows ship the provider's own prompt count, which includes the read.
# Claude rows on any route ship the stored input. Gemini rows also ship the
# stored input on purpose: a bare Gemini name can resolve to a price row that
# already bills the read beside the input, and that pricing question is open.
# An OpenAI fine-tune (`ft:...`) keeps its openai label but ships the stored
# input under every provider: Revenium finds no price row for a full fine-tune
# id, so it keeps the read beside the input. The provider alone is enough
# because an Azure deployment name hides the model. A model name matches only on a family token at the start of its
# family name. The provider guesses in hermes-report.sh and api-event-report.sh
# use the same name cleaning and token list, so a guessed `openai` or `xai`
# always agrees with the name test and both send paths ship the same input.
# tests/fixtures/cache-read-cases.tsv is shared with the sibling Revenium
# sender repository.
input_includes_cache_read() {
  local model provider
  model="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  provider="$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')"
  case "${model}" in
    *claude*|*anthropic*|*gemini*|ft:*|*/ft:*) return 1 ;;
  esac
  case "${provider}" in
    openai|azure*|xai|groq) return 0 ;;
  esac
  case "$(model_family_name "${model}")" in
    gpt-*|chatgpt-*|o1|o1-*|o3|o3-*|o4|o4-*|grok-*) return 0 ;;
  esac
  return 1
}

# The model name lower-cased, without a `vendor/` route, an OpenAI `ft:`
# fine-tune prefix or the `vendor.` prefixes hermes-report.sh's
# _clean_model_name strips, so a family token can only match at the start of
# the real model name.
model_family_name() {
  local name prefix
  name="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  name="${name##*/}"
  name="${name#ft:}"
  for prefix in global. anthropic. openai. google. x-ai.; do
    name="${name#"${prefix}"}"
  done
  printf '%s\n' "${name}"
}

# Usage: reported_input_tokens <model> <provider> <input> <cache_read>
reported_input_tokens() {
  local input="$3" cache_read="${4:-0}"
  if [[ "${input}" =~ ^[0-9]+$ && "${cache_read}" =~ ^[0-9]+$ ]] \
    && input_includes_cache_read "$1" "$2"; then
    printf '%s\n' "$(( 10#${input} + 10#${cache_read} ))"
  else
    printf '%s\n' "${input}"
  fi
}
