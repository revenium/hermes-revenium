# Troubleshooting

## `revenium` CLI not found

On macOS, install the CLI and check that the worker can find it on `PATH`:

```bash
brew install revenium/tap/revenium
```

## `sqlite3` not found

Install SQLite or add `sqlite3` to the worker's `PATH`.

## `guardrail-status.json` missing

Check `enforceBudgets` consent and the profile's `config.json` first. For a skill install, run one cron cycle manually. This can send pending usage to Revenium:

```bash
bash ~/.hermes/skills/revenium/scripts/cron.sh
```

## Halt will not clear

Check `haltedRule`, `lastChecked` and the current `windowKey` in the affected profile:

```bash
cat ~/.hermes/state/revenium/guardrail-status.json
```

If you intend to acknowledge all blocked rules, run the command below. To clear only one, append `--rule-id <id>`. A matching entry in `clearedWindows` suppresses another halt for that rule until the window changes. Without a window key the rule can halt again on the next check.

```bash
bash ~/.hermes/skills/revenium/scripts/clear-halt.sh
```

## No data appearing in Revenium

For the `revenium` plugin, start with `hermes revenium status`. For a skill install, check `bash ~/.hermes/skills/revenium/scripts/consent.sh status`. Verify `reportToRevenium` permission before running the diagnostic:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Use `--profile <name>` for one profile. The default report is read-only. `--tick` runs a real reporting cycle. The report omits the API key, but review and redact identifiers, names and log excerpts before sharing it.

Read `0. WHICH ENVIRONMENT` first. If `api-url` points to a different environment
from the dashboard you are watching, the other stages can look healthy while
the data arrives elsewhere.

For the raw log on its own:

```bash
tail -f ~/.hermes/state/revenium/revenium-metering.log
```

With a healthy classifier and a long first turn (a Hermes cron job or one-shot), the reporter waits for
the turn to end and the classifier to write markers so it can link all spend
to the job. Look for `holding <sid> — live session awaiting its first classification` in the log. The hold lasts at most `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`
(default 7200) from session start. It ends sooner after `REVENIUM_CRON_SETTLE_SECONDS`
of inactivity. Set the hold cap to `0` to meter long turns as they run.

Subagent spend waits for the delegating session's job marker so the reporter
can link it to that job. Look for `holding <n> subagent session(s) of <root>` in the log. The wait ends when the root's job record appears, when the root
reaches a session boundary or after `REVENIUM_CRON_SETTLE_SECONDS` of root inactivity.
The same cap applies from the root's start.

Then verify:

- `~/.hermes/state.db` exists
- `revenium config show` lists an API key, Team ID, Tenant ID and Owner ID
- the session rows in `state.db` have non-zero token counts
- if the data is arriving but every completion's trace type reads `uncategorized`, see [trace-type-uncategorized.md](trace-type-uncategorized.md)

## Dashboard shows $0.00 / Total evaluations 0 even though cron is shipping meter completions

If the rule shows `currentValue: 0` and "Total evaluations 0," check `revenium-metering.log` for recent `Reported: session=...` lines and `revenium-hermes.ledger` for corresponding entries. A successful report does not prove the rule matched the transaction.

An older rule with `--group-by ORGANIZATION` and no explicit `--filter` may miss events under the `UNCLASSIFIED` subscription. The default `--filter AGENT:IS:Hermes` avoids that dependency.

If setup stops with "rule creation needs revenium CLI 1.10.0 or newer", run `brew upgrade revenium` and rerun setup. The API rejects any grouping on a blocking rule, and CLIs before 1.10.0 refuse to create a rule without one. For a named profile, compare its actual agent name with the rule filter.

Record the existing limits, period and filters before replacing rules. Use interactive setup for a configured profile. Recreate attempts to delete **all** its configured rule IDs. Cancel if you cannot replace them all. Noninteractive setup refuses duplicate `ruleIds`, so deleting only the server rule and rerunning noninteractive setup can leave you without coverage.

```bash
# 1. List rules to find the id with currentValue: 0
revenium guardrails budget-rules list --output json | python3 -m json.tool

# 2. Review every configured rule before choosing recreate.
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive

# 3. After the next matching completion, re-check currentValue
revenium guardrails budget-rules list --output json | python3 -m json.tool
```

For a custom scope, pass `--filter dim:op:val` or `--filters-json '<json>'` on a fresh noninteractive setup. See `docs/reference/migration-guardrails.md` for dimensions and operators.

## Jobs on Revenium are nameless, stuck at PENDING or closed too early

Search `revenium-metering.log` for the job ID or root session. A hold can recur on successive checks.

When the reporter reuses a classification, the `Reported:` line ends with ` carried_from=<muid> job=<id|none>`. With `job=none`, the completion has a task type but no job link.

| Log line | Meaning | What to do |
|---|---|---|
| `Subagent completions held: root job <id> has no confirmed create yet` | The reporter is waiting for `jobs create` confirmation in `revenium-jobs.ledger`. | Wait for the next run after confirmation. Sending early can create a nameless job. |
| `Subagent completions shipping WITHOUT --agentic-job-id: root job <id> still has no confirmed create after <n>s` | `REVENIUM_JOBS_STALE_SECONDS` elapsed before confirmation. The reporter sent the spend without a link. | Check `grep 'jobs create failed' revenium-metering.log` and verify Team ID and authentication with `revenium config show`. |
| `outcome held while session open: id=<id>` | The session is active without `ended_at`. The classifier can revise an uncertain `CANCELLED` to `SUCCESS` for the same ID. | Wait for a revised result, session end or `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS` of inactivity (default one day). Set `0` to disable the hold. |
| `holding <n> subagent session(s) of <root> — its job marker has not landed yet` | The reporter cannot link spend retroactively. It waits for the root job, a session boundary, `REVENIUM_CRON_SETTLE_SECONDS` of inactivity or the maximum hold. | Set `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS=0` only if earlier reporting matters more than the link. |
| `Carried completion shipping WITHOUT --agentic-job-id: job <id> <reason> (session=<sid>); the task type still carries` | Later usage retained the task type. `closed more than <n>s ago` means the outcome predates the carry window: `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS` while open (one day) or `REVENIUM_JOBS_STALE_SECONDS` after the session ends (600 seconds). | For `was never created`, check `grep 'jobs create failed' revenium-metering.log` and `JOB:<id>:created:`. For `has an unconfirmed root`, check `sessions.parent_session_id` in `state.db`. An expired window needs no action. |
| `Aux job link withheld on <n> row(s)` | The job closed or never had a confirmed create. This can happen after an upgrade. | Auxiliary spend still counts. |

Correct existing nameless jobs in Revenium. An older reporter created them and the ledger already records them, so the reporter will not recreate them or backfill their names and types.

## Notification did not send

Hermes sends halt notifications through the configured messaging channel. Confirm that `notifyChannel` and `notifyTarget` are set and check the following:

- Hermes CLI is installed and on PATH
- the messaging target is valid
- the relevant messaging toolset is configured for Hermes
