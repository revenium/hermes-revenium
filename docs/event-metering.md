# Event-Driven Completion Metering

Start in shadow mode. Compare the event counts and token totals with `state.db`
for the same sessions and time period. Verify every profile's checksum before
switching even one profile to live mode. A rollback can't remove rows you've
already sent to Revenium.

## What changed

The legacy reporter reconstructs usage from per-session counters in `state.db` when
the session qualifies for reporting. A long first turn can delay the first row. With event metering, the `revenium-classifier` plugin
writes one record to disk each time `post_api_request` fires. Cron runs
`api-event-report.sh` to add attribution and send each record through `revenium meter completion`.

The switch affects main-loop completions only. Auxiliary usage still comes from
`session_model_usage` in `state.db`.

- Cron still reads job markers. `post_api_request` does not report job lifecycle events.
  `revenium-jobs.ledger` still requires job creation before outcome reporting.
- Tool events still go from `post_tool_call.sh` to `tool-event-report.sh`.
- `guardrail-check.sh` continues polling guardrails.

Keep the worker running. Both installations use `cron.sh` for all seven stages,
including `outcome-metrics-report.sh`. The skill installer uses the system crontab.
The native `revenium` plugin can run the worker inside Hermes after a turn in
the profile. Enable recording and reporting for the comparison. Event shadow
mode leaves legacy billing on. It is independent of budget shadow mode.

## The two paths, and how to tell them apart on a Revenium row

Check the `--transaction-id` on the Revenium row to identify the reporter:

| Path | Transaction ID | What a row counts |
|------|------------------------------|-------------|
| Legacy (cron-reconstructed) | `<session_id>-<cumulative_total_tokens>-<muid>` (or `<session_id>-<cumulative_total_tokens>` for markerless sessions or later growth under the latest classification) | A share of the increase in the session counters in `state.db` |
| Event-driven | `event:<api_request_id>` | Tokens from one main-loop API call |

## The switches

`REVENIUM_EVENT_METERING_MODE=live` alone lets either reporter bill new sessions. With both reporters
enabled (`mode=live, legacy=enabled`), `owners/<sid>` records which one bills the
session. If no record exists, `session_event_owned` in `hermes-report.sh` checks
both ledgers. Entries in just one select that reporter. Entries in both select
legacy and trigger a warning. With neither, the first reporter to claim the
session owns it until rollback or manual intervention.

`cron.sh` starts the legacy stage before the event stage, but legacy snapshots its session
list at startup. If a session starts while legacy processes a backlog, the event reporter can
claim it later in the same tick. Both outcomes were observed: a
low-backlog profile selected legacy, while a profile with an 886-session backlog selected
the event path. No safe backlog threshold has been established.

Set `REVENIUM_LEGACY_COMPLETIONS=disabled` for reliable event-path billing. Otherwise,
ownership depends on a timing race that the switches do not expose or control.

Both switches read the environment first and `config.json` only when the variable is
unset. An unrecognized value falls back to the default and logs one warning per run.

Do not disable legacy completions in `shadow` mode. Once the profile drains,
neither reporter bills new sessions. The drain check cannot detect this mismatch.

For cutover, set event metering to `live` before disabling legacy completions. For
rollback, re-enable legacy completions before returning event metering to `shadow`.

| Setting | Env var | `config.json` key | Default | Values |
|---|---|---|---|---|
| Event metering mode | `REVENIUM_EVENT_METERING_MODE` | `eventMeteringMode` | `shadow` | `shadow` compares usage locally without updating the ledger. `live` sends eligible rows to Revenium. |
| Legacy completions | `REVENIUM_LEGACY_COMPLETIONS` | `legacyCompletions` | `enabled` | `enabled` keeps legacy billing on. `disabled` requests a stop after the profile drains. |

A fresh install keeps legacy billing enabled. Updating the skill does not switch
billing to the event path.

With `REVENIUM_EVENT_METERING_MODE=shadow` (the default), `api-event-report.sh`
builds and discards each `revenium meter completion` argument list without calling
the CLI or writing to the ledger. It appends one row per session to
`event-shadow-report.jsonl`, including sessions it would hold or skip.

Once per run it logs each platform's session count, event-row count, database token
total and mean coverage ratio. Before switching a profile to live mode, check whether
`post_api_request` fired on gateway turns in your traffic.

## The drain gate

`drain-status.sh` reads the frozen legacy ledger and `state.db` locally. A legacy
session must meet both conditions to drain:

- Terminal: the session ended and passed the settle window, disappeared from `state.db`
  or remained open but inactive past the effective `REVENIUM_DRAIN_STALE_SECONDS`
  threshold (quick-260818-f1g). Staleness applies only to open sessions.
- Quiet: its legacy ledger timestamp has not changed across `REVENIUM_DRAIN_QUIET_TICKS`
  consecutive checks (default 15).

The script returns `0` when the profile has drained and `10` while sessions are
pending. If it can't read `state.db` or the ledger, it returns `1` and keeps
legacy billing on.

At startup `hermes-report.sh` checks `drained` in `drain-status.json`. If the
profile has not drained or the file is missing or malformed, the reporter ignores
`REVENIUM_LEGACY_COMPLETIONS=disabled`, logs one warning per run and keeps metering.
Otherwise, new usage on a legacy session could go unbilled because the event path
skips sessions already in the legacy ledger.

If legacy billing continues, run `drain-status.sh` (or use `--json`). The `pending`
list shows which sessions still block the change and why.

### Staleness (quick-260818-f1g)

Previously, a single open session (`ended_at IS NULL`) could keep legacy billing
enabled for the entire profile indefinitely. Long-lived gateway conversations often
stay open after activity stops.

An open session qualifies as stale when `now - last_seen >= threshold`.
`REVENIUM_DRAIN_STALE_SECONDS` defaults to `604800` (7 days). "Quiet" here means
no activity since `last_seen`, the later of the newest legacy ledger timestamp
and `last_activity_at` in `state.db` when available. `started_at` says nothing
about whether a long-running session is still active.

The effective threshold cannot fall below `REVENIUM_CRON_SETTLE_SECONDS + 86400`.
That protects sessions still inside the metering deferral window. It does not bound
ledger lag. The reporter updates the ledger only after a successful `revenium` CLI
call, so repeated failures can leave it unchanged indefinitely.

Set `REVENIUM_DRAIN_STALE_SECONDS` to `0` or less to disable staleness entirely.
Open sessions then block draining as before. You cannot override the floor with a
smaller positive value.

With `REVENIUM_CRON_SETTLE_SECONDS=600` and `REVENIUM_DRAIN_STALE_SECONDS=86400`,
the fleet's open sessions needed at least `87000` seconds (about 24.17 hours) of
inactivity. Sessions that ended normally used the 600-second settle window instead.
In Phase 33, `lorekeeper` drained "right on the Round-3-computed earliest bound,"
roughly 24 hours after its last pending session went quiet.

Every tick recalculates staleness. When activity resumes, a change to the ledger
timestamp or `last_activity_at` updates `last_seen` and returns `terminal` to
`false`. At its next startup, `hermes-report.sh` reads `drain-status.json` and
resumes legacy billing for that session.

`api-event-report.sh` sends rows only for an `event` owner. If the drain check mistakes a
failed legacy write for inactivity and suppresses billing, neither reporter bills
the session. Its ledger timestamp then stays frozen.

To avoid this, `drain-status.sh` lists sessions in `legacyRetainedSids` when
staleness alone makes them terminal and no `last_activity_at` confirms inactivity.
If any ledger line fails to parse, it retains every session that drained by
staleness. A malformed line can therefore keep more sessions on legacy billing even after the profile drains. At startup
`hermes-report.sh` applies this rule per session:

```
suppress(sid) = REVENIUM_LEGACY_COMPLETIONS=disabled
                AND the drain gate reports drained
                AND sid NOT IN legacyRetainedSids
```

With legacy disabled and the gate drained, a new session has no legacy ledger
history and is not retained. The event path can claim it. If an older or early
fail-closed status file lacks `legacyRetainedSids`, the same rule applies with an
empty list.

For a quiet retained session, the growth and zero-delta checks in `hermes-report.sh`
both `continue` before building a `revenium` command. Retention adds no HTTP
requests for idle sessions. It changes which sessions report, not the arguments
pinned by `tests/fixtures/compat/`.

After requesting cutover, check `legacyRetainedSids` even if you see `drained: true`. Legacy billing continues for the listed sessions. When any session drains by
staleness, `drain-status.sh` reports both the drain result and retention in its
banner.

Older readers can ignore the new `drain-status.json` fields:
`staleSecondsConfigured`, `staleSecondsEffective`, `staleEnabled`,
`activityColumnPresent`, `ledgerUnparsedLines`, `staleDrainedCount`,
`staleWithoutActivitySignal` and `legacyRetainedSids`. Each `pending` entry also has
a `stale` boolean.

## The known differences from the legacy path

- Legacy splits the token delta across unreported classifications. Each
  GUARDRAIL/CHAT marker pair produces one `CHAT` row. Event metering sends one
  `CHAT` row per main-loop API call with that call's token counts.
- The event reporter omits `--total-cost` because the spool has no cost field.
  Revenium prices the row using model, provider and tokens. Legacy can still
  send `--total-cost`.
- The event reporter uses `provider` unless it names a router (OpenRouter,
  Bedrock or a name containing LiteLLM), says `custom` or is empty, `none` or
  `unknown`. In those cases it infers the provider from `response_model`. The
  legacy `model` column describes the session and can miss a model change.
  If the gateway returns an alias, both reporters accept `REVENIUM_MODEL_ALIASES`
  as comma-separated `alias=provider/model` pairs. `--model-source` retains
  the provider Hermes recorded.
- Both reporters support the CLI 1.4.0 skill flags `--skill-name` and
  `--skill-invocation-trigger`. When the hub lockfile lists the skill, they also
  send `--skill-source` and `--skill-marketplace-name`. Neither sends
  `--skill-kind` or `--skill-plugin-name` because the expected values are unknown.
  `meter tool-event` has no skill flags.

  The reporters differ on what counts as "the skill in force". If you switch
  skills between calls in one delta window, the event reporter uses the skill
  open at each call. Legacy knows only the window's end and uses the last skill
  opened by then for the entire delta. Neither reporter looks past its cutoff.
  With no earlier or matching skill, it omits the flags.

  Both reporters read the session database under the worker's `HERMES_HOME`.
  On a multiplexed gateway, a session in another profile's database has no
  matching skill rows. The reporter omits the flags.

- Both reporters use the same CLI 1.5.0 `--ticket-id` for every completion in a
  session. A Hermes Kanban run maps to one session and one ticket (`t_xxxxxxxx`).
  `meter tool-event` has no `--ticket-id`.

  The lookup tries `task_runs.metadata ->>
    '$.worker_session_id'`, then `tasks.session_id`. On one fleet, matching by
  profile and time window (observed offsets of 9–18s) would have raised coverage
  from ~18% to ~100%. The error rate was unknown, so billing uses exact IDs only.

  Only 15 of 81 runs on that board had a link. Hermes records `worker_session_id`
  on `kanban_complete` and `kanban_request_review`. Dispatcher endings (`timed_out`,
  `stale`, `reclaimed`, `crashed`, `gave_up`) don't record it. Hermes could record
  the ID on the worker's first heartbeat when it already writes the run row.

  The skill reads `${HERMES_HOME}/kanban/current` and
  `${HERMES_HOME}/kanban/boards/<board>/kanban.db` without creating or changing
  either file. The Kanban plugin owns both. `${HERMES_HOME}/kanban/kanban.db`
  isn't the board store and held no tasks on the host checked.

  The reporter silently omits the flag if the pointer is missing, the board name
  isn't a bare directory name, the database is missing or corrupt, the run
  metadata won't parse or the board predates `task_runs`.

## Rollback

Re-enable legacy completions first. Then return `REVENIUM_EVENT_METERING_MODE` to
`shadow`. On its next run the event reporter builds the argument lists for
comparison without sending rows.

Session ownership persists in `owners/<sid>` (quick-260817-tfe / PR #54). Before
quick-260818-0in, legacy deferred indefinitely to an `event` record even after the
event reporter stopped sending rows. Neither path billed subsequent usage.

On the next tick after rollback, legacy takes over each event-owned session and
records its cumulative total as the billing floor. It bills only growth above that
floor. Usage between the last shipped event and takeover can go unbilled once.
Starting below that floor could bill the same tokens twice.

Takeover is one-way. Switching back to `live` does not change a `legacy` owner.
`api-event-report.sh` defers whenever the first line of an existing record is not
exactly `event`. Deleting `owners/<sid>` in `live` mode allows a new claim but can replay
usage already billed. Check both ledgers first.

With `REVENIUM_LEGACY_COMPLETIONS=disabled`, legacy cannot take over. If you already
switched to `shadow`, re-enable legacy immediately. Neither path bills those
sessions while both are off.

Before quick-260818-jbl (CLAIM-01..05), legacy could write `claim_side="legacy"`
for a new session even when it had stopped billing. The event reporter deferred
to that owner indefinitely.

Legacy now leaves the session unclaimed only when billing is suppressed for that
session, neither ledger has rows for it and no owner record exists. The active
reporter claims it atomically. With `REVENIUM_EVENT_METERING_MODE=live`, the event
stage follows legacy in `cron.sh` and can claim it in the same tick.

Claiming `event` on its behalf could strand a session in shadow mode. Letting the
event path reclaim any `legacy` owner with no rows would make ownership depend on a
ledger that can be pruned (PR #54).

Legacy logs one aggregate line per tick when it skips any claims. The severity
depends on the event mode at legacy startup:

- `info`: the live event reporter normally claims and bills these sessions later
  in the same tick.
- `warn`: neither reporter will claim or bill these sessions this tick.
  The warning lists both recovery routes: set `REVENIUM_EVENT_METERING_MODE=live`
  or `REVENIUM_LEGACY_COMPLETIONS=enabled`.

For these unclaimed sessions, you can recover usage while either source still
has the records (AX-Q16):

- Route A: switch event metering to `live` to recover from `EVENT_SPOOL_DIR/<sid>.jsonl`.
  `prune-markers.sh` can remove the spool after `REVENIUM_MARKER_RETENTION_DAYS`
  (default 30) from the last event. Only a manual run prunes it. Cron does not.
- Route B: set `REVENIUM_LEGACY_COMPLETIONS=enabled` while Hermes still retains the
  session in `state.db`. Legacy starts at zero and bills the full cumulative total
  once. The skill never writes or prunes that session row.

When Hermes removes the session from `state.db`, Route B closes. The owners pass in
`prune-markers.sh` also removes any remaining ownership record for that session.

For the older migration defect (AX-Q15), check for a `legacy` owner record with
no second line (no baseline) and zero rows in both billing ledgers. With legacy
billing suppressed, the owner record prevents the live event reporter from
claiming the session. Confirm that neither reporter has billed it before deleting
`owners/<sid>` in `live` mode. The event reporter can then claim it on the next run.

The guard reads the same `REVENIUM_EVENT_METERING_MODE` / `eventMeteringMode` switch
as the event reporter. It does not inspect ledger growth, spool freshness or cron
registration. If `api-event-report.sh` is missing from cron but the mode is `live`,
legacy sees `EVENT_PATH_LIVE=true` and defers even though nothing reports the usage.

Before removing the event stage or its spooling plugin, re-enable legacy, return
`REVENIUM_EVENT_METERING_MODE` to `shadow` and let the next legacy tick take over.
Clearing ownership records for sessions with billed events can bypass the
takeover floor and count the same usage twice.

**Do not run `api-event-report.sh` by hand during rollback.** Each reporter reads
the mode independently at startup. `cron.sh` runs legacy first and then the event
stage under one `cron.lock`. A manual `live` run can overlap takeover.

Legacy rereads the current `state.db` total immediately before it publishes the
floor. That excludes usage already recorded in `sessions` from subsequent billing.
Tokens not yet reflected in `sessions` or shipped just after publication can still
be billed twice.

Before switching even one profile from `shadow` to `live`, verify the update by
**checksum, not presence** on every profile (PR #54). An older classifier can still
occupy the expected path. An old legacy build running alongside a new event-aware
build can double-bill.

The legacy ledger stays intact. Its session totals do not map to per-call
`api_request_id` values, so migrating entries could double-count past usage. Legacy
resumes from the existing ledger for sessions the event path never owned. For former
event sessions it uses the takeover floor.

Rollback cannot undo rows already in Revenium. The frozen `HERMES:` ledger cannot
reproduce an `event:<api_request_id>` transaction identifier. Even a single live
canary therefore requires explicit approval.

## Shadow-stage findings (2026-08-17)

All ten metered profiles ran in shadow mode for roughly 20 hours. The event
reporter sent no rows and `revenium-api-events.ledger` stayed empty on each profile.

`post_api_request` fired in a continuously open gateway conversation. The profile's
service and channel configuration confirmed the source. `platform` held the channel
name rather than `gateway`. Per-call usage matched `state.db` exactly for the part
of the conversation inside the shadow window.

Across cron, CLI and gateway traffic, 12 of 14 sessions had an event-to-database
token ratio of 1.000. One multi-week session had a lifetime database count but
only a window's worth of events. In another session, calls were still running and
the event count briefly exceeded an earlier database snapshot. The counts matched
on the next tick. The spool had no duplicates.

The comparison also checked row counts, pricing inputs and provider selection:

- Legacy then split tokens with `equal_split` across two rows (`GUARDRAIL` and
  `CHAT`). The event reporter built 1–23 `CHAT` rows per session, one per API call.
  Token totals matched wherever the windows were comparable. Legacy now combines
  the pair into one `CHAT` row.
- No event argument list included `--total-cost`. Revenium prices live rows.
- Both reporters resolved the same provider on every row. All calls named the
  model provider directly, so the test didn't exercise the OpenRouter, LiteLLM or
  Bedrock fallback. Other installations have needed that fallback.

The original reporter read every profile's spool, so each comparison included
other profiles' sessions. The fix limits discovery to one profile. The event reporter
sent no billable rows during the test. In live mode the defect could have
produced up to nine extra copies of each row on that fleet.

The `profiles` tests checked isolation in shadow mode. The `ticks` tests checked
ledger deduplication across live runs. Both modes use the same discovery code,
but those tests didn't directly check live delivery across profiles.

## State files added

- `~/.hermes/state/revenium/api-events/<sid>.jsonl` holds one JSON record for
  each main-loop call captured by `post_api_request`.
- `~/.hermes/state/revenium/revenium-api-events.ledger` tracks `api_request_id`
  in `API:` lines separately from the legacy `revenium-hermes.ledger`.
- `~/.hermes/state/revenium/event-shadow-report.jsonl` contains the per-session
  comparisons and rotates at the same thresholds as the metering log.
- `~/.hermes/state/revenium/drain-status.json` records the drain decision, pending
  sessions and `legacyRetainedSids`. The worker replaces it atomically. See
  "Staleness" under "The drain gate" for the other fields.
- `~/.hermes/state/revenium/owners/<sid>` names the reporter (`legacy` or `event`)
  on the first line. An optional second line holds the catch-up baseline. The
  reporters claim the file atomically (quick-260817-tfe / PR #54). Rollback
  changes `event` to `legacy` (quick-260818-0in). `prune-markers.sh` removes
  the record only when the session disappears from `state.db`, regardless of
  the file's age or either ledger's retention period.

## Where to look if you build on this

- `skills/revenium/scripts/api-event-report.sh` checks the settle window and
  legacy ledger, matches markers by timestamp, resolves the provider and selects
  shadow or live mode.
- `skills/revenium/scripts/drain-status.sh` implements the drain check and exit codes.
- `skills/revenium/scripts/hermes-report.sh` checks drain status before reporting
  legacy completions.
- `tests/fixtures/compat/meter-completion-event.golden.json` pins the event argv.
  `tests/fixtures/compat/README.md` explains why legacy v1.x has a separate fixture.

## Idempotency, proven live

On 2026-08-18, a new session on a drained profile with live event metering and
legacy completions disabled produced one event row. Logs confirmed that all three
back-to-back reruns executed rather than skipping on the cron lock.

Each run logged `duplicate-skipped-events=1`. The spool still held the record,
so the reporter read it again and the ledger prevented a duplicate. The event,
legacy completions, jobs and tool-events ledgers all stayed byte-identical to
their original snapshots. Revenium still showed one row.

To rule out a reporter that had stopped sending altogether, the test added a
second session and reran the reporter once. Both the event ledger and Revenium
gained exactly one row.

An earlier attempt counted as not run. The ownership check skipped every candidate
before the ledger lookup. Check the duplicate counter as well as the ledger.
