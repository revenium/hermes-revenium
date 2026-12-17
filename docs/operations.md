# Operations

[← Documentation index](README.md)

These scripts manage a skill install. Run them from `~/.hermes/skills/revenium/scripts/`. Specify `--profile <name>` where supported or check `HERMES_HOME` first. See [the fleet guide](fleet.md).

## Start here

For the `revenium` plugin, run `hermes revenium status` to check consent, credentials, hook ownership and the last reporting run. The first hook starts a scheduler for the profile. It checks for work after five seconds and waits a minute between runs. Unloading the plugin stops future runs.

For a skill install, `diagnose.sh` checks credentials, cron, ledgers and the settle gate without changing state. It also reports plugin and hook status. Section 10 covers auxiliary usage.

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
bash ~/.hermes/skills/revenium/scripts/diagnose.sh --profile ent
```

## Running a stage by hand

`cron.sh` runs the full pipeline once under the same lock as the scheduled job.
Running it by hand can send usage to Revenium and change the halt state. You can
also run individual stages.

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

Scripts can check the exit code from `hooks-status.sh`: `0` means the hooks are firing,
`1` means they aren't registered and `2` means they're registered but inactive.

## Changing state

| Command | What it does |
|---|---|
| `clear-halt.sh` | Clear all halts or use `--rule-id <id>` for one rule. A saved `windowKey` prevents another halt for that rule in the same window. Without a key, the next check can halt the agent again. |
| `prune-markers.sh` | Preview with `--dry-run`. Run periodically by hand to remove eligible markers and event files (default 30 days), old API ledger entries and unlocked assessments (`REVENIUM_ASSESSMENT_RETENTION_DAYS`, default 90 days). Cron never runs it. |
| `install-cron.sh` / `uninstall-cron.sh` | Manage the per-minute crontab entry |
| `install-hooks.sh` / `uninstall-hooks.sh` | Manage the three shell hooks in `config.yaml` |
| `install-plugin.sh` | Copy the classifier into `~/.hermes/plugins/` and restart the gateway |
| `setup-guardrails.sh` | Creates or reuses a budget rule. Use `--interactive` to replace existing rules. Cancel at the existing-rule prompt to leave them unchanged. |
| `correct-assessment.sh` | Use `--job-id`, `--value`, `--currency` and `--reason` to append a local correction and a remote revision. Optional `--value-low` and `--value-high` default to the stated value. Preview with `--dry-run`. |

Only an operator should run `correct-assessment.sh`. It sends the reason to Revenium and leaves the original assessment intact. It exits nonzero if the CLI does not support `revenium jobs outcome-update`.

Pruning also removes eligible `.warn`, `.fallback-warn`, `.outcome-warn` and `.probe-warn` files. It leaves `.aux-warn` alone. That directory holds `notice-step-up` and one file per unrecognized `task`.

## Reading the state

```bash
tail -f ~/.hermes/state/revenium/revenium-metering.log      # the cron log
cat    ~/.hermes/state/revenium/guardrail-status.json       # live guardrail snapshot
crontab -l | grep hermes-revenium-metering                  # is the cron installed
```

The four append-only ledgers below track reports to prevent duplicates. The last command
shows captured tool calls that may still be waiting for the reporter.

```bash
tail -n 20 ~/.hermes/state/revenium/revenium-hermes.ledger       # completions
tail -n 20 ~/.hermes/state/revenium/revenium-jobs.ledger         # agentic jobs
tail -n 20 ~/.hermes/state/revenium/revenium-tool-events.ledger  # tool events
tail -n 20 ~/.hermes/state/revenium/revenium-aux.ledger          # auxiliary usage
cat        ~/.hermes/state/revenium/tool-events/<sid>.jsonl      # captured tool calls
```

## Two failure modes worth knowing first

Check `bash ~/.hermes/skills/revenium/scripts/consent.sh status` first. If `enforceBudgets` is on and `ruleIds` is populated but `guardrail-status.json` is missing, run `cron.sh` once and check the log.

If `collectUsage` is on and `tool-events/` stays empty while Hermes runs tools, run `hooks-status.sh`. If it returns `2`, check whether you approved the hooks in `hermes chat`.

More failure modes are in
[`references/troubleshooting.md`](../skills/revenium/references/troubleshooting.md).

## Testing

Run the standard library `unittest` suite to check the file inventory, frontmatter,
runtime paths, shell syntax, marker and taxonomy schemas, split conservation and golden
argv fixtures:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Before releasing a change to the halt block in `SKILL.md`, run
[`references/halt-survivability.md`](../skills/revenium/references/halt-survivability.md)
manually. It checks whether the halt instruction still takes effect as context
accumulates in a long session. The automated suite doesn't cover this.

## Uninstalling

Back up the state and ledgers before deleting anything. Removing the ledgers can cause a reinstall to report old usage again. For a plugin install, `hermes plugins remove revenium` leaves the state directory in place. Restart the serving process to unload the plugin.

For a skill install, run `hermes plugins disable revenium-classifier` for each affected profile and restart its serving process. With `HERMES_HOME` set to the default home, the following commands remove cron entries for **all profiles**, unregister the default hooks and delete the shared skill and default state. They leave the classifier files in `~/.hermes/plugins/`. Remove named profiles' hooks separately before deleting the shared scripts.

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-cron.sh
bash ~/.hermes/skills/revenium/scripts/uninstall-hooks.sh
rm -rf ~/.hermes/skills/revenium ~/.hermes/state/revenium
```

The budget rules remain in Revenium. To remove them too:

```bash
revenium guardrails budget-rules list
revenium guardrails budget-rules delete <rule-id> --yes
```
