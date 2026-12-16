# Migrating to Guardrails-Native Budget Enforcement

After you upgrade to v1.3, the next cron tick migrates your `revenium alerts budget`
threshold to a `revenium guardrails` budget rule. By default the new rule enforces
the limit immediately. To observe traffic first, set shadow mode before that tick.

## What changed

In `config.json`, v1.3 reads the `ruleIds` array for enforcement. It keeps the v1.2
`alertId` string for reference.

| Field | Type | Status |
|-------|------|--------|
| `ruleIds` | array of strings | Active (v1.3): IDs of Revenium guardrail rules |
| `alertId` | string | Deprecated (v1.2): orphaned after auto-migration; preserved for reference |

The remaining fields (`autonomousMode`, `notifyChannel`, `notifyTarget` and
`organizationName`) survive unchanged through the migration. For the complete
field-by-field schema including types and constraints, see
`skills/revenium/references/config-schema.md`.

The migration leaves the original alert in Revenium. You can delete it in the UI
after verifying the new rule.

## What happens automatically

If `config.json` contains a legacy `alertId` and no `ruleIds`, `cron.sh` runs
`setup-guardrails.sh --from-alert <id> --auto` before metering. On the next
per-minute tick the script:

1. Looks up the legacy alert via `revenium alerts budget list --output json`,
   filtering on the stored `alertId`.
2. Derives `--hard-limit` from the alert's threshold and `--warn-threshold` as
   80% of that limit (matching the default convention for new setups).
3. Creates an equivalent team-wide `TOTAL_COST` budget rule via
   `revenium guardrails budget-rules create`.
4. Writes `ruleIds: [<new-rule-id>]` to a temporary copy of `config.json` and
   atomically renames it over the original. All other fields, including the legacy
   `alertId`, stay intact.
5. Emits a single `deprecation:` info line in
   `~/.hermes/state/revenium/revenium-metering.log`:

   ```
   deprecation: legacy alertId <id> orphaned, migrated to ruleId <new-id>
   ```

Once `config.json` contains `ruleIds`, the migration exits before making an API
call. Subsequent ticks do not create duplicate rules.

The original alert continues to accumulate budget data independently. Removing
`alertId` from `config.json` does not delete that alert.

## We preserve your enforcement posture

If the old alert halted your agent in autonomous mode, the same hard limit applies
after the upgrade. Creating a shadow rule by default would suspend enforcement
during an active breach.

An agent halted before the upgrade remains halted afterward.

To test the rule against real traffic without blocking, add this line to
`~/.hermes/state/revenium/env` before the first cron tick after upgrading:

```bash
REVENIUM_MIGRATE_SHADOW_MODE=true
```

Cron reads the file before it runs `setup-guardrails.sh`. The script then creates
the rule in shadow mode.

Once you have validated the v1.3 path against your real traffic, clear the
`REVENIUM_MIGRATE_SHADOW_MODE` line from `~/.hermes/state/revenium/env`, then
re-run setup in interactive mode to recreate the rule with enforcement enabled:

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
```

`revenium guardrails budget-rules update` cannot change an existing hard limit. To
change the threshold, choose recreate at the `[r]ecreate / [c]ancel` prompt. The
`--interactive` script deletes the rule and creates its replacement.

## Rules are scoped to `AGENT:IS:Hermes` by default

With the v1.3 hotfix, `setup-guardrails.sh` defaults to `--group-by AGENT --filter AGENT:IS:Hermes`. That matches the default `--agent "Hermes"` on each `revenium meter completion` call. The rule groups spend by agent without relying on
organization or subscription resolution.

The original v1.3 default, `--group-by ORGANIZATION` without a filter, missed spend
in child organizations when events went to the auto-discovery `UNCLASSIFIED`
subscription. `--group-by AGENT --filter AGENT:IS:Hermes` matches those events by
agent name.

The agent name defaults to `Hermes` and is centralized in
`scripts/common.sh::REVENIUM_AGENT_NAME`. Override it via environment when
running multiple distinct Hermes installs against one Revenium tenant:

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

`--filter` and `--filters-json` are mutually exclusive. Supported dimensions
are AGENT, MODEL, PROVIDER, ORGANIZATION, CREDENTIAL, PRODUCT, SUBSCRIBER,
TASK_TYPE; supported operators are IS and IS_NOT (per the upstream Revenium
CLI contract).

If the dashboard shows `$0.00 / Total evaluations 0` despite successful metering,
check whether an earlier v1.3 install created the rule without the AGENT filter. If
so, delete that rule and rerun `setup-guardrails.sh` with the new default scope. See
`references/troubleshooting.md`.

## Orphan Cleanup (Optional)

Once `ruleIds` is active, you can leave `alertId` in `config.json` or remove it:

1. Check that cron sees the new rule:
   ```bash
   tail -n 5 ~/.hermes/state/revenium/revenium-metering.log
   cat ~/.hermes/state/revenium/guardrail-status.json
   ```
   The status file's `rules[]` array should be non-empty and the newest cron-log line should show `HALT_TRANSITION=false` (or `=true` if a budget is already over).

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

On the first cron tick after upgrading, the metering log records the migration:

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

(`haltedRule` and `haltedAt` are absent when `halted: false`.)

When a rule exceeds its hard limit in autonomous mode, the Hermes notification
includes the enforcement event:

```
Guardrail halt active — rule 'Engineering Budget' (TOTAL_COST, MONTHLY) at 102.5 of 100.0 hard-limit. To resume: bash ~/.hermes/skills/revenium/scripts/clear-halt.sh | Event: [2026-05-22T14:03:38.478Z] Rule 'Engineering Budget' blocked 1 request: TOTAL_COST $102.50 exceeded hard limit $100.00
```

The text after the `|` separator is the most recent `revenium guardrails enforcement-events list` entry. If the events list API is unavailable or empty, the suffix becomes `Event: [(unavailable)] (unavailable)`. The halt still fires; only the audit detail is missing.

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

- `~/.hermes/state/revenium/migration-notify-state`: the notify-once gate file.
  Its presence means "the operator has been notified about the most recent failure
  class." Its content is a 16-character SHA-256 hash that uniquely identifies the
  failure class. Delete the file to force a fresh notification on the next failure.

- Your configured Hermes messaging channel (`notifyChannel` + `notifyTarget` in
  `config.json`): one notification per failure class is sent there. If those
  fields are not set, the notification falls back to a `warn` line in the log.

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

   The new rule should appear with the expected `hardLimit`, `windowType` and a
   status that is not shadow-mode (unless you chose shadow-mode during setup).
   Enforcement against the new rule begins on the next cron tick.

4. Optionally delete `~/.hermes/state/revenium/migration-notify-state` after recovery.
   Cron can then notify you even if the next failure has the same hash.

## Appendix: How it works internally

Only `skills/revenium/scripts/setup-guardrails.sh` calls `revenium guardrails budget-rules create`.

The script accepts CLI arguments by default, prompts for missing arguments with
`--interactive` and migrates a legacy alert with `--from-alert <id> --auto`. All
three modes call `create_rule` and `write_rule_ids_to_config`.

The migration checks `ruleIds` in `config.json` rather than a separate sentinel
file. Once migration succeeds, later attempts exit 0 before calling the API.

Before checking for an existing rule or creating one, the script takes an exclusive
`flock` on `~/.hermes/state/revenium/rules.lock` (`RULES_LOCK_FILE` in `common.sh`).
Concurrent retries cannot create duplicate rules.

`setup-guardrails.sh` writes the updated configuration to a temporary file and
atomically renames it over the original. It never changes or removes `alertId`.

`skills/revenium/scripts/common.sh` defines the v1.3 state paths
`GUARDRAIL_STATUS_FILE`, `RULES_LOCK_FILE` and `MIGRATION_NOTIFY_FILE`.
