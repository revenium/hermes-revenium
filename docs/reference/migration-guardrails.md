# Replace a legacy budget alert

[Documentation](../README.md)

If `config.json` already has a populated `ruleIds` array, skip this migration. Otherwise, with `enforceBudgets` enabled and `alertId` set, the next cron run looks up the old alert and creates or reuses a rule. It preserves the other settings and leaves the original alert in Revenium.

## Before the first run

New rules enforce by default. To observe spend first, set this in `~/.hermes/state/revenium/env` before the first eligible cron run:

```bash
REVENIUM_MIGRATE_SHADOW_MODE=true
```

A new `TOTAL_COST` rule inherits the old limit and period and warns at 80%. The default filter matches the agent name (`Hermes` on the default profile). A reused rule keeps its own limit and mode. Check the actual rule before relying on it.

## Verify the rule

```bash
revenium guardrails budget-rules list --output json | python3 -m json.tool
```

Match the IDs in `config.json` to the rules in `guardrail-status.json`. Check `hardLimit`, `windowType`, `shadowMode` and the agent filter. To block tools, you also need autonomous mode and active hooks. Check `halted` for the current state. A missing transition doesn't mean a previous halt cleared.

Verify enforcement before retiring the old alert in Revenium. Removing `alertId` locally doesn't delete the remote alert.

## Change the limit or recover a missing alert

Check `~/.hermes/state/revenium/revenium-metering.log`. If the CLI lacks `guardrails`, upgrade it. For network or authentication failures, fix the cause and let cron retry. Cron suppresses repeated notifications for the same failure.

If the alert was deleted, confirm that its ID is absent from `revenium alerts budget list --output json`, then set up a replacement. To switch from shadow mode to enforcement, remove `REVENIUM_MIGRATE_SHADOW_MODE` before setup.

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
```

**Review every listed rule before choosing recreate.** The script attempts to delete all of them before asking for new settings. Other hosts may rely on those rules. Press Enter or choose `c` to cancel without changing the rules or `autonomousMode`. Cancellation and success both return exit code 0. Check the message and verify the rule again.
