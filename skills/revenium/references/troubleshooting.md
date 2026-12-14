# Troubleshooting

## `revenium` CLI not found

Install it and ensure it is on PATH:

```bash
brew install revenium/tap/revenium
```

## `sqlite3` not found

Install SQLite or ensure it is on PATH.

## `guardrail-status.json` missing

Run the cron runner manually:

```bash
bash ~/.hermes/skills/revenium/scripts/cron.sh
```

## Halt will not clear

Inspect the state file:

```bash
cat ~/.hermes/state/revenium/guardrail-status.json
```

Then clear the halt:

```bash
bash ~/.hermes/skills/revenium/scripts/clear-halt.sh
```

## No data appearing in Revenium

Run the read-only diagnostic report. It checks each pipeline stage, starting with
the most common failures:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

By default the report changes nothing and sends nothing. Adding `--tick` runs
one real cron tick. The report omits the API key so you can paste it into an
issue. Use `--profile <name>` to check one profile.

Read `0. WHICH ENVIRONMENT` first. If `api-url` points to a different environment
from the dashboard you are watching, the other stages can look healthy while
the data arrives elsewhere.

For the raw log on its own:

```bash
tail -f ~/.hermes/state/revenium/revenium-metering.log
```

For a long first turn (a Hermes cron job or one-shot), the reporter waits for
the turn to end and the classifier to write markers so it can link all spend
to the job. Look for `holding <sid> — live session awaiting its
first classification` in the log. The hold lasts at most `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`
(default 7200) from session start. It ends sooner after `REVENIUM_CRON_SETTLE_SECONDS`
of inactivity. Set the hold cap to `0` to meter long turns as they run.

Subagent spend waits for the delegating session's job marker so the reporter
can link it to that job. Look for `holding <n> subagent
session(s) of <root>` in the log. The wait ends when the root's job record appears, when the root
reaches a session boundary or after `REVENIUM_CRON_SETTLE_SECONDS` of root inactivity.
The same cap applies from the root's start.

Then verify:

- `~/.hermes/state.db` exists
- `revenium config show` succeeds
- the session rows in `state.db` have non-zero token counts
- if the data is arriving but every completion's trace type reads `uncategorized`, see [trace-type-uncategorized.md](trace-type-uncategorized.md)

## Dashboard shows $0.00 / Total evaluations 0 even though cron is shipping meter completions

If your rule shows `currentValue: 0` and "Total evaluations 0," check whether `revenium-metering.log` contains successful `Reported: session=...` lines and the ledger (`revenium-hermes.ledger`) grows every minute. If both checks pass, cron is running but the rule sees no events.

Check whether the rule uses `--group-by ORGANIZATION` and no explicit `--filter`. The Revenium engine groups spend by ORGANIZATION but sees nothing in your team's child-org buckets because metered events fall through to the auto-discovery `UNCLASSIFIED` subscription. Quick-task 260524-lpu changed new rules to default to `--group-by AGENT --filter AGENT:IS:Hermes`, which does not depend on org/subscription resolution.

After upgrading to the hotfix, delete the affected rule and rerun `setup-guardrails.sh`. The new rule uses `--group-by AGENT --filter AGENT:IS:Hermes` and starts matching incoming traffic on the next cron tick.

```bash
# 1. List rules to find the id with currentValue: 0
revenium guardrails budget-rules list --output json | python3 -m json.tool

# 2. Delete the affected rule
revenium guardrails budget-rules delete <ruleId> --yes

# 3. Re-create with the hotfix defaults (uses --filter AGENT:IS:Hermes)
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh \
  --hard-limit <N> --period MONTHLY

# 4. Wait one cron tick (~60s), then re-check currentValue
revenium guardrails budget-rules list --output json | python3 -m json.tool
```

If you want a non-default filter scope (per-model, per-provider, etc.), pass `--filter dim:op:val` or `--filters-json '<json>'` to `setup-guardrails.sh`. See `docs/migration-guardrails.md` for the full set of supported dimensions and operators.

## Jobs on Revenium are nameless, stuck at PENDING or closed too early

In `revenium-metering.log`, rows 1–3 and 5 below appear once per job. Row 4 appears once per held root per tick until `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`. Row 6 appears only when the reporter withholds a link.

When the reporter reuses a classification, the `Reported:` line ends with ` carried_from=<muid> job=<id|none>`. With `job=none`, the completion has a task type but no job link.

| Log line | Meaning | What to do |
|---|---|---|
| `Subagent completions held: root job <id> has no confirmed create yet` | The reporter waits to avoid creating a nameless, untyped job in Revenium. It sends the completion on the next tick once the root's `jobs create` appears in `revenium-jobs.ledger`. | Nothing. |
| `Subagent completions shipping WITHOUT --agentic-job-id: root job <id> still has no confirmed create after <n>s` | The create did not land within `REVENIUM_JOBS_STALE_SECONDS`, so the spend was shipped unlinked instead of waiting forever. | Find out why the create fails: `grep 'jobs create failed' revenium-metering.log` and `revenium config show` (team id, auth). |
| `outcome held while session open: id=<id>` | A `CANCELLED` verdict was not reported because the session has no `ended_at` yet and is not idle. `CANCELLED` is the classifier's "uncertain" verdict. | No action needed. The classifier rechecks `CANCELLED` on every open turn. If the work is complete, it appends `SUCCESS` for the same job id and the reporter sends that instead. Otherwise the reporter sends `CANCELLED` at session end or after `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS` of inactivity (default one day; `0` disables the hold). An active session can keep the job pending until it ends. |
| `holding <n> subagent session(s) of <root> — its job marker has not landed yet` | The root is still running. The reporter holds <n> finished sessions because it cannot link spend after sending it. It sends them within a tick or two of the root job marker. The hold ends earlier if the root goes idle for `REVENIUM_CRON_SETTLE_SECONDS` or reaches a session boundary without a job. It also ends when the root exceeds `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`. | Nothing. Set `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS=0` to meter subagents as they finish, unlinked. |
| `Carried completion shipping WITHOUT --agentic-job-id: job <id> <reason> (session=<sid>); the task type still carries` | A later turn of a classified session shipped with its task type but no job link. `<reason>` is `was never created` (no `JOB:<id>:created:` line, so a link would make Revenium create the job nameless), `closed more than <n>s ago` (the job's outcome was reported longer ago than the carry window: `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS`, one day, while the session is open, or `REVENIUM_JOBS_STALE_SECONDS`, 600s, once it has ended; the row is most likely unrelated later work) or `has an unconfirmed root` (the session cannot be shown to be a root, see the `parent_session_id` warn). | Nothing for `closed more than`: the spend is counted and the label is right. For `was never created`: `grep 'jobs create failed' revenium-metering.log`. For `unconfirmed root`: check that `sessions.parent_session_id` exists in `state.db`. |
| `Aux job link withheld on <n> row(s)` | Auxiliary usage was reported without a job link because the job is closed or was never created. This is expected on the first tick after an upgrade. | Nothing. The spend is counted either way. |

Correct existing nameless jobs in Revenium. An older reporter created them and the ledger already records them, so the reporter will not recreate them or backfill their names and types.

## Notification did not send

The halt notifier uses Hermes itself to send a message through the configured channel. Verify:

- Hermes CLI is installed and on PATH
- the messaging target is valid
- the relevant messaging toolset is configured for Hermes
