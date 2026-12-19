# Event-Driven Completion Metering

Start in shadow mode with recording and reporting enabled. Compare event counts
and token totals with `state.db` for the same sessions and time period. Verify
both reporters and the classifier by **checksum, not presence** on every profile.
Mixed versions can double-bill. Even one live canary needs explicit approval:
rollback can't undo rows sent to Revenium.

## What changed

Legacy reconstructs usage from session counters, so a long first turn can delay
reporting. `revenium-classifier` writes a record whenever `post_api_request`
fires. `api-event-report.sh` adds attribution and runs `revenium meter completion`
for eligible live events.

Only main-loop completions change. Keep `cron.sh` running (system crontab for the
skill or inside Hermes after a profile turn for the native plugin). Both use all
seven stages, including `outcome-metrics-report.sh`. Auxiliary usage still comes
from `session_model_usage`. Cron reads job markers and checks `revenium-jobs.ledger`
for creation before reporting outcomes. `post_tool_call.sh` feeds `tool-event-report.sh`
and `guardrail-check.sh` polls budgets independently of event shadow mode.

## The two paths, and how to tell them apart on a Revenium row

Check `--transaction-id` rather than comparing row counts. A single classification
can span several calls, so the reporters can agree on tokens without agreeing on
the number of rows:

| Path | Transaction ID | What a row counts |
|------|------------------------------|-------------|
| Legacy (cron-reconstructed) | `<session_id>-<cumulative_total_tokens>-<muid>` (or `<session_id>-<cumulative_total_tokens>` for markerless sessions or later growth under the latest classification) | A share of the increase in the session counters in `state.db` |
| Event-driven | `event:<api_request_id>` | Tokens from one main-loop API call |

## The switches

| Setting | Env var | `config.json` key | Default | Values |
|---|---|---|---|---|
| Event metering mode | `REVENIUM_EVENT_METERING_MODE` | `eventMeteringMode` | `shadow` | `shadow` compares usage locally without updating the ledger. `live` sends eligible rows to Revenium. |
| Legacy completions | `REVENIUM_LEGACY_COMPLETIONS` | `legacyCompletions` | `enabled` | `enabled` keeps legacy billing on. `disabled` requests a stop after the profile drains. |

Installs and updates don't switch billing to events. Environment variables take
precedence over `config.json`, even when invalid. Unrecognized values use the
default and log one warning per run.

Event shadow mode is independent of budget shadow mode. Legacy still bills.
In shadow mode the event reporter builds and discards CLI arguments without calling
Revenium. `event-shadow-report.jsonl` includes held and skipped sessions. Check
per-platform logs for session and event counts, database tokens and mean coverage.
Verify `post_api_request` fires on your gateway traffic. Compare the same time window: a session that started before
recording can have a higher lifetime total in `state.db`. For active sessions,
check the next tick before treating a difference as lost usage.

**Set `REVENIUM_EVENT_METERING_MODE=live` first, then `REVENIUM_LEGACY_COMPLETIONS=disabled`.**
Disabling legacy in `shadow` leaves new sessions unbilled after drain. The drain
check can't detect this configuration.

With both reporters active (`mode=live, legacy=enabled`), `owners/<sid>` decides
who bills. Without an owner, a single ledger match selects that reporter. Matches
in both select legacy with a warning. With neither, the first atomic claim wins.
Ownership persists until rollback or manual intervention.
Legacy runs first but snapshots sessions at startup, so events can claim sessions
that start during the run. No backlog threshold guarantees either outcome.

## The drain gate

`drain-status.sh` checks the local legacy ledger and `state.db`. Every legacy
session must meet both conditions:

- The session ended and passed the settle window, disappeared from `state.db`
  or qualifies as stale while open.
- Its ledger timestamp stayed unchanged for `REVENIUM_DRAIN_QUIET_TICKS`
  consecutive checks (default 15).

Exit `0` means drained, `10` means pending and `1` means the database or ledger
couldn't be read. Run `drain-status.sh` with `--json` for `pending` reasons.
If `drain-status.json` is missing, malformed or doesn't confirm drain,
`hermes-report.sh` warns once per run and keeps legacy billing on despite `disabled`.

### Staleness (quick-260818-f1g)

Only open sessions (`ended_at IS NULL`) qualify when `now - last_seen >= threshold`.
"Quiet" for staleness starts at the later of the newest legacy ledger timestamp
and `last_activity_at` when available. Session age (`started_at`) doesn't count.

`REVENIUM_DRAIN_STALE_SECONDS` defaults to `604800` (7 days). Zero or less disables
staleness, so open sessions block drain. Positive values have a floor of
`REVENIUM_CRON_SETTLE_SECONDS + 86400`. With `REVENIUM_CRON_SETTLE_SECONDS=600`
and `REVENIUM_DRAIN_STALE_SECONDS=86400`, open sessions need `87000` seconds of
inactivity. Ended sessions use 600 seconds. In one rollout `lorekeeper` drained
"right on the Round-3-computed earliest bound," roughly 24 hours after activity stopped.

Each tick recalculates `last_seen`. A new ledger timestamp or `last_activity_at`
sets `terminal` to `false`. Legacy billing resumes at the next startup. Failed CLI calls can leave the ledger unchanged
indefinitely. Since events skip legacy owners, suppressing legacy on that evidence
alone could leave usage unbilled.

Check `legacyRetainedSids` even with `drained: true`. It lists sessions drained
by staleness without `last_activity_at` confirmation. Any unparseable ledger line
retains all sessions drained by staleness. At startup, legacy applies:

```
suppress(sid) = REVENIUM_LEGACY_COMPLETIONS=disabled
                AND the drain gate reports drained
                AND sid NOT IN legacyRetainedSids
```

A missing list counts as empty. Idle retained sessions generate no HTTP requests.
With legacy disabled after drain, new sessions have no legacy history. The live event
reporter can claim them on the same tick that legacy skips them.
The drain banner reports retention when sessions drain by staleness. Check
`pending[].stale`, `staleSecondsConfigured`, `staleSecondsEffective`, `staleEnabled`,
`activityColumnPresent`, `ledgerUnparsedLines`, `staleDrainedCount` and
`staleWithoutActivitySignal` in the status file.

## The known differences from the legacy path

Legacy splits token growth across unreported classifications, one `CHAT` row per
GUARDRAIL/CHAT pair. Events produce one `CHAT` per call without `--total-cost`.
Revenium prices the model, provider and tokens. Legacy can supply `--total-cost`.

Legacy's session `model` can miss mid-session changes. Events infer the provider
from `response_model` if `provider` is empty, `none`, `unknown`, `custom`,
OpenRouter, Bedrock or a name containing LiteLLM. Both accept comma-separated
`alias=provider/model` pairs in `REVENIUM_MODEL_ALIASES`. `--model-source`
preserves the provider Hermes recorded.

To identify "the skill in force", events use the last skill opened by call time and
legacy uses the last opened by the end of the delta window. Without a match in
the worker's `HERMES_HOME` database (including cross-profile sessions), both omit
skill flags. CLI 1.4.0 supports `--skill-name` and `--skill-invocation-trigger`,
plus `--skill-source` and `--skill-marketplace-name` for hub lockfile entries.
Neither reporter sends `--skill-kind` or `--skill-plugin-name`.

CLI 1.5.0 supports one Kanban `--ticket-id` (`t_xxxxxxxx`) per session on both
paths. `meter tool-event` takes neither ticket nor skill flags. Matching requires
exact IDs: `task_runs.metadata ->> '$.worker_session_id'`, then `tasks.session_id`.
`kanban_complete` and `kanban_request_review` record the worker ID. Dispatcher
endings (`timed_out`, `stale`, `reclaimed`, `crashed`, `gave_up`) don't.

The reporter reads `${HERMES_HOME}/kanban/current` and
`${HERMES_HOME}/kanban/boards/<board>/kanban.db` without modifying them. It ignores
`${HERMES_HOME}/kanban/kanban.db` and silently omits the flag for a missing pointer,
a board name other than a bare directory name, a missing or corrupt database,
unparseable metadata or a board without `task_runs`.

## Rollback

1. Set `REVENIUM_LEGACY_COMPLETIONS=enabled` before `REVENIUM_EVENT_METERING_MODE=shadow`.
   If you reversed the order, re-enable legacy immediately. Neither reporter bills
   event owners while both are off.
2. Wait for the next legacy tick before removing the event stage or plugin.
   Legacy checks the mode at startup, not spool freshness, ledger growth or cron
   registration. With `EVENT_PATH_LIVE=true` it defers even if nothing sends events.
3. Check `owners/<sid>`. Legacy takes over event sessions at their current cumulative
   totals and bills only growth. Usage since the last sent event can go unbilled
   once. Other legacy sessions resume from the intact `HERMES:` ledger, whose totals
   can't reproduce `event:<api_request_id>` identifiers.

**Do not run `api-event-report.sh` by hand during rollback.** Cron runs legacy
then events under one `cron.lock`. Each reads the mode independently. Legacy
rereads `sessions` immediately before publishing the floor, but tokens missing
from that snapshot or sent just afterward by an overlapping live run can be billed twice.

Takeover is one-way. Returning to `live` doesn't change a `legacy` owner. Events
defer unless an existing record's first line is exactly `event`. Deleting records
can bypass the floor and replay billed usage.

Legacy skips a new claim only when billing is suppressed for that session, neither
ledger has rows and no owner exists. One log line per tick summarizes skipped
claims: `info` means live events normally claim them that tick, `warn` means
neither reporter will claim or bill them. Recover unclaimed usage while available:

- Set `REVENIUM_EVENT_METERING_MODE=live` while `EVENT_SPOOL_DIR/<sid>.jsonl`
  exists. Only manual `prune-markers.sh` runs remove spools after
  `REVENIUM_MARKER_RETENTION_DAYS` (default 30) from the last event.
- Set `REVENIUM_LEGACY_COMPLETIONS=enabled` while Hermes retains the session in
  `state.db`. Legacy bills the full cumulative total once from zero. The skill
  never changes or prunes that row.

Older installs could set `claim_side="legacy"` without billing. For a stranded
`legacy` owner with no second line and zero rows in both ledgers, confirm neither
reporter billed the session before deleting `owners/<sid>` in `live` mode.
Events can then claim it next run.

## Shadow-stage findings (2026-08-17)

Across ten profiles in roughly 20 hours, events sent no rows. In 12 of 14 sessions,
token totals matched exactly. One session predated the comparison window. The other
matched on the next tick after calls finished. Gateway `platform` identified the
channel rather than `gateway`. The spool had no duplicates. The comparison didn't exercise
router fallback.

An early reporter included other profiles' spools. Tests covered the fix in shadow
mode and live deduplication separately, not live delivery across profiles.

## State files added

- `~/.hermes/state/revenium/api-events/<sid>.jsonl` stores calls.
- `~/.hermes/state/revenium/revenium-api-events.ledger` tracks `api_request_id`
  in `API:` lines separately from `revenium-hermes.ledger`.
- `~/.hermes/state/revenium/event-shadow-report.jsonl` rotates with the same
  thresholds as the metering log.
- `~/.hermes/state/revenium/drain-status.json` stores the atomic drain snapshot.
  See "Staleness" under "The drain gate".
- `~/.hermes/state/revenium/owners/<sid>` holds the owner and optional second-line
  baseline. `prune-markers.sh` removes it only after the session leaves `state.db`,
  regardless of age or ledger retention.

## Where to look if you build on this

In `skills/revenium/scripts/api-event-report.sh`, check the settle window, legacy
ledger and marker timestamps. `skills/revenium/scripts/drain-status.sh` supplies
the decision to `skills/revenium/scripts/hermes-report.sh`. Compare CLI arguments
with `tests/fixtures/compat/meter-completion-event.golden.json` and
`tests/fixtures/compat/README.md`.

## Idempotency, proven live

On 2026-08-18, three reruns on a drained live profile with legacy disabled each
logged `duplicate-skipped-events=1`. All four ledgers stayed byte-identical and
Revenium showed one row. A second session added one row locally and remotely.
Check the duplicate counter: ownership or lock skips don't exercise deduplication.
