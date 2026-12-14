# Migrating to Auxiliary Usage Metering (v1.5)

With v1.5 (Phase 55), Revenium includes spend for compression, title generation,
approval, vision, web extraction and session search. Hermes already made these
auxiliary LLM calls. The reporter previously omitted them, so guardrail rules did
not count them.

Expect higher reported spend for the same traffic. If you run autonomous guardrails
close to their limit, check your thresholds before upgrading. The first cron tick
can also apply months of previously unreported usage to the current window.

## What changed

On every cron tick, `hermes-report.sh` runs `report_auxiliary_usage` after main-loop
completions and agentic job outcomes. It reads `session_model_usage` and maps six
kinds of auxiliary work to `aux_` task labels:

- `aux_approval`
- `aux_title_generation`
- `aux_compression`
- `aux_vision`
- `aux_web_extract`
- `aux_session_search`

For each `session_model_usage` row with a non-empty `task`, the reporter sends usage
through `revenium meter completion` with `--operation-type AUX` and `--task-type aux_<label>`. Empty tasks mirror main-loop totals. Including them would count that
spend twice.

If Hermes adds a `session_model_usage.task` value the reporter does not recognize,
the usage still ships as `--task-type aux_unclassified`. Each install logs one
warning per distinct unknown value.

## The step-up, with its caveat

Across the full retained history of ten production profiles, auxiliary calls
accounted for **0.4598% of metered spend** and **0.1042% of metered tokens**
(`docs/internal/auxiliary-usage-sizing.md`, 2026-08-15). The `approval` task alone
accounted for 95.83% of auxiliary cost across the fleet.

Two profiles had much higher auxiliary cost shares: `cfo` at 3.0634% and
`playtester` at 2.0723%. Both had near-zero denominators and are not representative.
Total spend was $3.66 for `cfo` and $0.026 for `playtester`. A handful of `approval`
calls accounted for most of the auxiliary cost on each profile.

Use these three read-only `sqlite3` `SELECT` statements to measure your own `state.db`:

```sql
-- Total spend and tokens, same population hermes-report.sh already meters.
SELECT COALESCE(SUM(estimated_cost_usd), 0) AS total_cost,
       COALESCE(SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens), 0) AS total_tokens
FROM sessions
WHERE input_tokens > 0 OR output_tokens > 0;

-- Auxiliary aggregate. The non-empty-task filter is load-bearing — see
-- "Which rules count it, and which do not" below for why an empty task is
-- excluded, and "auxiliary ledger growth" for the ledger this pass writes to.
SELECT COALESCE(SUM(estimated_cost_usd), 0) AS aux_cost,
       COALESCE(SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens), 0) AS aux_tokens
FROM session_model_usage
WHERE task != '';

-- Per-native-task breakdown, so you can see which auxiliary work dominates
-- on your own host rather than trusting a fleet average.
SELECT task, COUNT(*) AS rows,
       SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) AS tokens,
       SUM(estimated_cost_usd) AS cost
FROM session_model_usage
WHERE task != ''
GROUP BY task;
```

Compare auxiliary cost and tokens with the corresponding totals. Check the breakdown
by task before applying the fleet average to a low-traffic profile.

## The first tick is a catch-up, and here is why

`session_model_usage` keeps cumulative counters for each combination of session,
model, provider, URL, mode and task. At upgrade, `revenium-aux.ledger` is empty. As
with a new main-loop session, the reporter subtracts a previous total of zero. The
first tick therefore reports the entire retained auxiliary history in the current
guardrail window.

That catch-up can trip a hard limit even if traffic has not changed. The usage was
never reported before. Treating the existing counters as a starting balance would
discard it. Use later ticks to estimate ongoing spend.

On the first successful auxiliary emission, the reporter logs one `warn` line per
install. It distinguishes the permanent increase from the historical catch-up and
points to this guide and the off switch.

## Which rules count it, and which do not

Unless you specify a `--filter`, `setup-guardrails.sh` uses `--filter AGENT:IS:${REVENIUM_AGENT_NAME}`. The auxiliary row and the main-loop completion
share the same `--agent`, so both match the default rule.

- For `TASK_TYPE`, list the six `aux_*` labels and `aux_unclassified` if you want
  to include all auxiliary usage. A filter on main-loop task types excludes it.
- A `MODEL` rule matches the auxiliary call's model. A rule for your primary model
  can miss auxiliary calls that run on a smaller or cheaper model.
- For `PROVIDER`, the reporter now infers the provider from the model name when
  `billing_provider` is `auto`. Previously, rules filtering on a provider name missed
  those rows because the reporter sent `auto`. Both main-loop and auxiliary rows use
  the same inference function. Revenium does not backfill previously ingested rows.

`setup-guardrails.sh --help` lists only `IS` and `IS_NOT`. Neither matches a prefix
or substring on `TASK_TYPE`, so enumerate the `aux_*` labels.

## The limit on ROI-10, stated with the passes

Revenium applies each rule to ingested usage in the current billing window. Local
tests compare the auxiliary row with its main-loop completion before ingestion. They
match on `--agent`, `--organization-name`, `--environment`, `--trace-id`,
`--trace-type`, the three squad flags and `--agentic-job-id`. Each row uses its own
`MODEL` and `PROVIDER`. `TASK_TYPE` and `OPERATION_TYPE` differ by design.

This phase does not observe the Revenium-side counter. The Phase 56 live tenant
check compares the increase in that counter with the metered amount after Revenium
ingests a matching auxiliary row.

## Switching it off

Set `REVENIUM_AUX_METERING=disabled` in `~/.hermes/state/revenium/env` or set
the `auxMetering` key to `"disabled"` in `config.json`. The environment
variable takes precedence over the config key when both are set.

With auxiliary metering disabled:

- Zero `--operation-type AUX` completions are shipped, on any tick.
- No `revenium-aux.ledger` is written.
- Main-loop metering is byte-identical to what it was before this upgrade.

On older Hermes builds, a read-only `sqlite_master` query detects the missing
`session_model_usage` table. The auxiliary pass logs one `info` line explaining why
it sent nothing. Main-loop metering remains byte-identical without setting
`REVENIUM_AUX_METERING`.

Use `REVENIUM_AUX_METERING=disabled` temporarily if you need to retune thresholds
during a guardrail cutover. Leave metering on by default to include auxiliary spend.

## Auxiliary ledger growth (out of scope, recorded here so it is not a surprise)

`revenium-aux.ledger` grows without bound. The skill does not automatically prune it
or the existing ledgers (`revenium-hermes.ledger`, `revenium-jobs.ledger` and
`revenium-tool-events.ledger`). You run `prune-markers.sh` manually, outside cron.
It does not prune these ledgers.

## What would invalidate this

Recheck the figures and guarantees if `report_auxiliary_usage` in
`skills/revenium/scripts/hermes-report.sh` or its shared `_infer_provider` helper
changes the query, scope dimensions or ledger key. These tests cover the relevant
behavior:

- `tests/test_phase55_auxiliary_metering.py` follows a `session_model_usage` row
  through an `AUX` completion to an `AUX:` ledger line. It also checks the off
  switch and missing table.
- `tests/test_phase55_aux_edges.py` checks provider inference for `auto`, the
  `aux_unclassified` fallback, the warning per unknown value and the one-time notice.
- `tests/test_phase55_aux_proofs.py` checks that empty `task` rows never ship as
  auxiliary usage, retries across ticks are idempotent and ROI-10 dimensions match.
- `tests/test_compat_meter_completion_aux.py` checks auxiliary argv.
- `tests/test_compat_v1_4_meta.py` checks that the four existing v1.x golden fixtures
  for main-loop completions, jobs and tool events remain byte-identical. The new
  auxiliary fixture is separate.

If a test fails, verify the corresponding claim against the current code before
relying on it.
