# Operations

[← Documentation index](README.md)

## Start here

For the Marketplace plugin, run `hermes revenium status` after a task. Check permissions, credentials, hook ownership and the last worker run. The first hook starts the worker. Leave Hermes running through the next reporting cycle, then confirm the transaction in Revenium.

For the skill, run `diagnose.sh` for the affected [profile](fleet.md). It checks credentials, cron, ledgers, reporting delays, the classifier and hooks without changing state.

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
bash ~/.hermes/skills/revenium/scripts/diagnose.sh --profile ent
```

## Running a stage by hand

Run each script with Bash from `~/.hermes/skills/revenium/scripts/` after checking `HERMES_HOME`. `cron.sh` takes the scheduled worker's lock. **A manual run can send usage and change the halt state.**

| Command | What it does |
|---|---|
| `cron.sh` | Checks plugin health, runs the reporters and budget checks, then updates drain status. |
| `hermes-report.sh` | Reads `state.db`, splits usage across markers and reports completions, job outcomes and auxiliary usage. |
| `guardrail-check.sh` | Refreshes `guardrail-status.json`. |
| `tool-event-report.sh` | Reports tool events missing from the ledger. |
| `api-event-report.sh` | Processes API events locally in shadow mode or sends them in live mode. |
| `outcome-metrics-report.sh` | Appends eligible assessment metrics when the CLI supports `jobs outcome-metrics`. |
| `drain-status.sh` | Checks whether old sessions have drained before a metering cutover. |
| `plugin-status.sh` | Reports classifier registration problems without repairing them. |
| `hooks-status.sh` | Checks registration and evidence of hook activity. |

`hooks-status.sh` returns `0` for registered hooks with tool hook activity in the last hour, `1` for missing registration or `2` for registration without recent activity.

## Changing state

| Command | What it does |
|---|---|
| `clear-halt.sh` | Clear all halts or use `--rule-id <id>` for one rule. A saved `windowKey` prevents another halt for that rule in the same window. Without a key, the next check can halt the agent again. |
| `prune-markers.sh` | Preview with `--dry-run`. Run periodically by hand to remove eligible markers and event files (default 30 days), old API ledger entries and unlocked assessments (`REVENIUM_ASSESSMENT_RETENTION_DAYS`, default 90 days). Cron never runs it. |
| `install-cron.sh` / `uninstall-cron.sh` | Manage the per-minute crontab entry (clone install only) |
| `install-hooks.sh` / `uninstall-hooks.sh` | Manage the three shell hooks in `config.yaml` (clone install only) |
| `install-plugin.sh` | Copy the classifier into `~/.hermes/plugins/` and restart the gateway (clone install only) |
| `setup-guardrails.sh` | Creates or reuses a budget rule. Use `--interactive` to replace existing rules. Cancel at the existing-rule prompt to leave them unchanged. |
| `correct-assessment.sh` | Use `--job-id`, `--value`, `--currency` and `--reason` to append a local correction and a remote revision. Optional `--value-low` and `--value-high` default to the stated value. Preview with `--dry-run`. |

Only operators should run `correct-assessment.sh`. It sends the reason to Revenium, preserves the original assessment and exits nonzero if the CLI lacks `revenium jobs outcome-update`.

## Reading the state

```bash
tail -f ~/.hermes/state/revenium/revenium-metering.log      # the cron log
cat    ~/.hermes/state/revenium/guardrail-status.json       # last guardrail snapshot
crontab -l | grep hermes-revenium-metering                  # is the cron installed
```

The ledgers prevent duplicate reports. The last file records capture only. Replace `<sid>` with the session ID.

```bash
tail -n 20 ~/.hermes/state/revenium/revenium-hermes.ledger       # completions
tail -n 20 ~/.hermes/state/revenium/revenium-jobs.ledger         # agentic jobs
tail -n 20 ~/.hermes/state/revenium/revenium-tool-events.ledger  # tool events
tail -n 20 ~/.hermes/state/revenium/revenium-aux.ledger          # auxiliary usage
cat        ~/.hermes/state/revenium/tool-events/<sid>.jsonl      # captured tool calls
```

## Missing snapshots or tool events

Run `bash ~/.hermes/skills/revenium/scripts/consent.sh status` first.

- If `enforceBudgets` is on and `ruleIds` has entries but the snapshot is missing, run `cron.sh` once and check the log.
- If `collectUsage` is on but tool calls leave `tool-events/` empty, run `hooks-status.sh`. For exit code `2`, check hook approval in `hermes chat`.

See [troubleshooting](../skills/revenium/references/troubleshooting.md) for other failures.

## Testing

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Before releasing changes to the `SKILL.md` halt block, [check halt behavior in a long session](../skills/revenium/references/halt-survivability.md) manually. The suite doesn't cover it.

## Uninstalling

Back up the state and ledgers before deleting anything. Removing the ledgers can cause a reinstall to report old usage again. For a plugin install, `hermes plugins remove revenium` leaves the state directory in place. Restart the serving process to unload the plugin.

For a skill install, run `hermes plugins disable revenium-classifier` for each affected profile and restart its serving process. With `HERMES_HOME` set to the default home, the following commands remove cron entries for **all profiles**, unregister the default hooks and delete the shared skill and default state. They leave the classifier files in `~/.hermes/plugins/`. Remove named profiles' hooks separately before deleting the shared scripts.

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-cron.sh
bash ~/.hermes/skills/revenium/scripts/uninstall-hooks.sh
rm -rf ~/.hermes/skills/revenium ~/.hermes/state/revenium
```

Budget rules remain in Revenium. Before deleting a rule, check whether other hosts share it. Replace `<rule-id>` with the ID from the list:

```bash
revenium guardrails budget-rules list
revenium guardrails budget-rules delete <rule-id> --yes
```
