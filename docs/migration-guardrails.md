# Migrating to Guardrails-Native Budget Enforcement

With `enforceBudgets` on, cron migrates a legacy `revenium alerts budget` threshold to a `revenium guardrails` budget rule. New rules enforce by default. To observe traffic first, set shadow mode before the first eligible tick. Verify the actual limits and mode if setup reuses a rule.

## What changed

In `config.json`, v1.3 reads the `ruleIds` array for enforcement. It keeps the v1.2
`alertId` string for reference.

| Field | Type | Status |
|-------|------|--------|
| `ruleIds` | array of strings | Identifies the guardrail rules to check (v1.3). |
| `alertId` | string | Identifies the old alert (v1.2). Migration retains it for reference. |

The remaining fields (`autonomousMode`, `notifyChannel`, `notifyTarget` and
`organizationName`) survive unchanged through the migration. For the complete
field-by-field schema including types and constraints, see
`skills/revenium/references/config-schema.md`.

The migration leaves the original alert in Revenium. You can delete it in the UI
after verifying the new rule.

## What happens automatically

If `config.json` contains a legacy `alertId` but no populated `ruleIds` array, `cron.sh` runs `setup-guardrails.sh --from-alert <id> --auto` before metering when budget enforcement is permitted. The script:

1. Looks up the legacy alert via `revenium alerts budget list --output json`,
   filtering on the stored `alertId`.
2. Uses the alert threshold for `--hard-limit` and calculates `--warn-threshold` at 80% of that limit.
3. Looks for a rule with the same filters, period and grouping. It can reuse that rule or create a `TOTAL_COST` rule with `revenium guardrails budget-rules create`.
4. Writes `ruleIds: [<new-rule-id>]` to a temporary copy of `config.json` and
   atomically renames it over the original. All other fields, including the legacy
   `alertId`, stay intact.
5. Emits a single `deprecation:` info line in
   `~/.hermes/state/revenium/revenium-metering.log`:

   ```
   deprecation: legacy alertId <id> orphaned, migrated to ruleId <new-id>
   ```

Once `ruleIds` is nonempty, later migration attempts exit before calling the API.

The original alert continues to accumulate budget data independently. Removing
`alertId` from `config.json` does not delete that alert.

## We preserve your enforcement posture

A new rule uses the old alert's hard limit and period. A reused rule keeps its own limit and shadow setting. Check both before relying on it. To halt Hermes, you also need `enforceBudgets`, `autonomousMode` and active enforcement hooks. Migration does not clear an existing halt.

To test the rule against real traffic without blocking, add this line to
`~/.hermes/state/revenium/env` before the first cron tick after upgrading:

```bash
REVENIUM_MIGRATE_SHADOW_MODE=true
```

Cron reads the file before it runs `setup-guardrails.sh`. The script then creates
the rule in shadow mode.

To enforce the limit after testing, remove `REVENIUM_MIGRATE_SHADOW_MODE` from `~/.hermes/state/revenium/env` and rerun interactive setup:

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
```

`revenium guardrails budget-rules update` cannot change a hard limit. At `[r]ecreate / [c]ancel`, `r` attempts to delete every listed rule before asking for new settings. Check whether another host relies on those rules first.

Press Enter or choose `c` to keep the existing rules and `autonomousMode` unchanged. The script prints `Cancelled.` and exits 0. Successful setup also exits 0. `hermes revenium budgets --interactive --autonomous` applies `--autonomous` and prints any next steps only after setup reports `completed`.

## Rules are scoped to `AGENT:IS:Hermes` by default

The v1.3 hotfix changed the default in `setup-guardrails.sh` to `--group-by AGENT --filter AGENT:IS:Hermes`. It matches `--agent "Hermes"` on `revenium meter completion` without relying on organization or subscription resolution.

The original v1.3 default, `--group-by ORGANIZATION` without a filter, missed spend
in child organizations when events went to the auto-discovery `UNCLASSIFIED`
subscription. `--group-by AGENT --filter AGENT:IS:Hermes` matches those events by
agent name.

`scripts/common.sh::REVENIUM_AGENT_NAME` defaults to `Hermes`. To distinguish installs that share a tenant, set a name for each:

```bash
echo 'REVENIUM_AGENT_NAME=HermesProd' >> ~/.hermes/state/revenium/env
```

`hermes-report.sh` reads the same variable for `--agent`. Use the same setting when
you create the rule and when you meter completions.

To filter by model or combine conditions, pass `--filter` or `--filters-json` to
`setup-guardrails.sh`:

```bash
# Per-model scope (overrides the AGENT default):
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh \
  --hard-limit 50 --period MONTHLY \
  --filter MODEL:IS:claude-3-opus

# Multiple --filter values are ANDed:
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh \
  --hard-limit 50 --period MONTHLY \
  --filter AGENT:IS:Hermes --filter PROVIDER:IS:anthropic

# Or pass a full JSON expression (advanced):
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh \
  --hard-limit 50 --period MONTHLY \
  --filters-json '{"...": "..."}'
```

Use either `--filter` or `--filters-json`. Setup skips the existing-rule lookup for `--filters-json`. The CLI supports `IS` and `IS_NOT` for AGENT, MODEL, PROVIDER, ORGANIZATION, CREDENTIAL, PRODUCT, SUBSCRIBER and TASK_TYPE.

If the dashboard shows `$0.00 / Total evaluations 0` despite successful metering,
check whether an earlier v1.3 install created the rule without the AGENT filter. If so, use `setup-guardrails.sh --interactive` to recreate it with the default scope. See `references/troubleshooting.md`.

## Orphan Cleanup (Optional)

Once `ruleIds` is active, you can leave `alertId` in `config.json` or remove it:

1. Check that cron sees the new rule:
   ```bash
   tail -n 5 ~/.hermes/state/revenium/revenium-metering.log
   cat ~/.hermes/state/revenium/guardrail-status.json
   ```
   Match `rules[]` to the IDs in `config.json`. `HALT_TRANSITION=true` indicates a new halt. `HALT_TRANSITION=false` alone does not tell you whether an earlier halt is still active.

2. Before deleting the legacy alert, confirm enforcement. Wait for a budget event
   or trigger a known warning or block. This check is optional but recommended.

3. In the Revenium UI, open Alerts → Budget. Delete the alert whose ID matches
   `config.json::alertId`.

4. To remove the unused `alertId` key as well, run this command. It rewrites `config.json`:
   ```bash
   python3 -c "import json, pathlib; p = pathlib.Path('~/.hermes/state/revenium/config.json').expanduser(); d = json.loads(p.read_text()); d.pop('alertId', None); p.write_text(json.dumps(d, indent=2) + '\n')"
   ```
   `setup-guardrails.sh` leaves cleanup to you (Phase 18 D-09: "alertId is orphaned, never auto-deleted").

## What you'll see after a successful migration

The original v1.3 log included the following messages. Current cron runs migration before metering, so the order can differ:

```
[2026-05-22T14:00:01Z] [INFO ] [revenium] === Hermes Metering Reporter starting ===
[2026-05-22T14:00:03Z] [INFO ] [revenium] Reported: session=20260522_140000_abc muid=01893b8a3... task_type=research op_type=CHAT in=120 out=80
[2026-05-22T14:00:03Z] [INFO ] [revenium] === Done. Reported 1, skipped 0. ===
HALT_TRANSITION=false
[2026-05-22T14:00:04Z] [INFO ] [revenium] Cleaned up legacy status file (Phase 19 clean break)
deprecation: legacy alertId 5jpaPv orphaned, migrated to ruleId d5jng5
```

This example of `~/.hermes/state/revenium/guardrail-status.json` shows the original
v1.3 organization grouping. The hotfix defaults to grouping by agent.

```json
{
  "halted": false,
  "autonomousMode": true,
  "lastChecked": "2026-05-22T14:00:03.512847+00:00",
  "rules": [
    {
      "ruleId": "d5jng5",
      "name": "Engineering Budget",
      "metricType": "TOTAL_COST",
      "windowType": "MONTHLY",
      "groupBy": "ORGANIZATION",
      "currentValue": 47.32,
      "warnThreshold": 80.0,
      "hardLimit": 100.0,
      "state": "ok",
      "lastChecked": "2026-05-22T14:00:03.512847+00:00"
    }
  ]
}
```

With `halted: false`, the snapshot omits `haltedRule` and `haltedAt`.

When a rule exceeds its hard limit in autonomous mode, the Hermes notification
includes the enforcement event:

```
Guardrail halt active — rule 'Engineering Budget' (TOTAL_COST, MONTHLY) at 102.5 of 100.0 hard-limit. To resume: bash ~/.hermes/skills/revenium/scripts/clear-halt.sh | Event: [2026-05-22T14:03:38.478Z] Rule 'Engineering Budget' blocked 1 request: TOTAL_COST $102.50 exceeded hard limit $100.00
```

After `|`, the notification shows the latest `revenium guardrails enforcement-events list` entry. If the API is unavailable or returns no events, the notification uses `Event: [(unavailable)] (unavailable)`. The halt still applies.

## Loud-on-failure behavior

Cron logs migration failures and continues metering and checking budgets.
Notification depends on the failure:

- If the CLI lacks `revenium guardrails`, cron logs a `warn` line and skips migration
  for that tick. Upgrade with `brew upgrade revenium/tap/revenium`. Cron retries on
  the next tick.

- If `revenium alerts budget list` fails because of a network or authentication error,
  cron writes an `error` line to `revenium-metering.log` and leaves `config.json`
  unchanged. Cron notifies `notifyChannel`/`notifyTarget` once and retries on the
  next tick. It suppresses repeat notifications unless the failure class changes.

- If `revenium guardrails budget-rules create` fails, cron logs and notifies as above.
  The legacy alert remains in Revenium and the script writes no partial configuration.

- If someone deleted the alert identified by `alertId`, follow the manual recovery
  steps below.

Check `~/.hermes/state/revenium/revenium-metering.log` first. Each migration tick
logs at least one line: `info` on success, `warn` for an outdated CLI or `error`
for a failed migration.

`~/.hermes/state/revenium/migration-notify-state` stores a 16-character SHA-256 hash of the failure class. The script treats the file as an indication that "the operator has been notified about the most recent failure class." It suppresses repeat messages to `notifyChannel` and `notifyTarget` in `config.json`. Without a configured destination, check the log for a `warn` line. Delete the file to request a fresh notification on the next failure.

## Manual recovery: the deleted-upstream-alert case

If the stored alert no longer exists, cron logs:

```
error: Legacy alertId <id> not found in Revenium alerts budget list — it was deleted upstream.
```

Cron sends the same message once to your configured channel. The script leaves
`config.json` unchanged, including the orphaned `alertId`.

1. Check whether the alert still exists in Revenium:

   ```bash
   revenium alerts budget list --output json | python3 -m json.tool
   ```

   Look for the stored `alertId` in the output. If it is missing, continue below.

2. Re-run `/revenium setup` inside a Hermes session or invoke the script directly:

   ```bash
   bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
   ```

   Enter the hard limit, period, autonomous mode, notification channel and target.
   The script creates a rule and writes `ruleIds` into `config.json`. Leave `alertId`
   in place or remove it manually after verifying the new rule.

3. Verify the new rule exists and has the expected limits:

   ```bash
   revenium guardrails budget-rules list --output json | python3 -m json.tool
   ```

   Check `hardLimit`, `windowType` and `shadowMode`. With `enforceBudgets` on, cron checks the new rule on its next run.

4. Optionally delete `~/.hermes/state/revenium/migration-notify-state` after recovery.
   Cron can then notify you even if the next failure has the same hash.

## Appendix: How it works internally

Only `skills/revenium/scripts/setup-guardrails.sh` calls `revenium guardrails budget-rules create`.

The script accepts CLI arguments, prompts with `--interactive` or migrates a legacy alert with `--from-alert <id> --auto`. All three modes call `create_rule`. Interactive setup uses `write_rule_ids_and_config` to save notification and autonomous settings too. The other modes use `write_rule_ids_to_config`.

The migration checks `ruleIds` in `config.json` rather than a separate sentinel
file. Once migration succeeds, later attempts exit 0 before calling the API.

Before checking for an existing rule or creating one, the script takes an exclusive
`flock` on `~/.hermes/state/revenium/rules.lock` (`RULES_LOCK_FILE` in `common.sh`).
This serializes local attempts. It cannot prevent another host from creating a matching rule or detect a duplicate when the CLI lookup fails.

`setup-guardrails.sh` writes the updated configuration to a temporary file and
atomically renames it over the original. It never changes or removes `alertId`.

`skills/revenium/scripts/common.sh` defines the v1.3 state paths
`GUARDRAIL_STATUS_FILE`, `RULES_LOCK_FILE` and `MIGRATION_NOTIFY_FILE`.
