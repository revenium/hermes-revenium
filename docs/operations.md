# Operations

[← Documentation index](README.md)

Run these scripts from `~/.hermes/skills/revenium/scripts/`. On a multi-profile host,
specify `--profile <name>` where supported. Otherwise you may be checking the default
home instead of the affected profile. See [the fleet guide](fleet.md).

## Start here

`diagnose.sh` checks credentials, cron, ledgers and the settle gate without changing
state. It also reports plugin and hook status and summarizes each profile. See section
10 for auxiliary usage.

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
| `cron.sh` | One full tick: plugin health, completion metering, guardrails, tool events, API events, drain status |
| `hermes-report.sh` | Completion metering only: reads `state.db`, splits deltas across markers |
| `guardrail-check.sh` | Guardrail evaluation only: refreshes `guardrail-status.json` |
| `tool-event-report.sh` | Ship unledgered tool events |
| `api-event-report.sh` | Ship unledgered API events (the event-metering path) |
| `drain-status.sh` | Maintain the cutover drain gate |
| `plugin-status.sh` | Report classifier registration health; alert-only, never repairs |
| `hooks-status.sh` | Report whether the hooks are registered *and* firing |

Scripts can check the exit code from `hooks-status.sh`: `0` means the hooks are firing,
`1` means they aren't registered and `2` means they're registered but inactive.

## Changing state

| Command | What it does |
|---|---|
| `clear-halt.sh` | Clear a halt for all rules or use `--rule-id <id>` for one rule. Halts never clear automatically. If the rule still blocks usage at the next cron tick, the agent halts again. |
| `prune-markers.sh` | Remove marker files older than 30 days, eligible job-assessment sidecars older than `REVENIUM_ASSESSMENT_RETENTION_DAYS` (default 90 days) and the `.warn`, `.fallback-warn`, `.outcome-warn` and `.probe-warn` sentinels. Locked assessment corrections are skipped. `.aux-warn` is not pruned because it contains only the `notice-step-up` file and one file per unrecognized `task`, so it is bounded by the auxiliary vocabulary rather than traffic. `--dry-run` previews the result. Run this command periodically; cron does not run it. |
| `install-cron.sh` / `uninstall-cron.sh` | Manage the per-minute crontab entry |
| `install-hooks.sh` / `uninstall-hooks.sh` | Manage the three shell hooks in `config.yaml` |
| `install-plugin.sh` | Copy the classifier into `~/.hermes/plugins/` and restart the gateway |
| `setup-guardrails.sh` | Create the budget rules |
| `correct-assessment.sh` | Append a correction to a job's value assessment. Requires `--job-id`, `--value`, `--currency` and `--reason`; `--value-low` and `--value-high` are optional and default to equal bounds. The command adds a line to the local sidecar and a remote revision through `revenium jobs outcome-update`; the original stays readable and byte-identical. `--dry-run` previews without writing. Only an operator runs this command. It exits non-zero if the `revenium` CLI lacks `jobs outcome-update`. |

## Reading the state

```bash
tail -f ~/.hermes/state/revenium/revenium-metering.log      # the cron log
cat    ~/.hermes/state/revenium/guardrail-status.json       # live guardrail snapshot
crontab -l | grep hermes-revenium-metering                  # is the cron installed
```

The four append-only ledgers below track reports to prevent duplicates. The last command
shows captured tool calls, which may not have shipped yet.

```bash
tail -n 20 ~/.hermes/state/revenium/revenium-hermes.ledger       # completions
tail -n 20 ~/.hermes/state/revenium/revenium-jobs.ledger         # agentic jobs
tail -n 20 ~/.hermes/state/revenium/revenium-tool-events.ledger  # tool events
tail -n 20 ~/.hermes/state/revenium/revenium-aux.ledger          # auxiliary usage
cat        ~/.hermes/state/revenium/tool-events/<sid>.jsonl      # captured tool calls
```

## Two failure modes worth knowing first

If `guardrail-status.json` is missing, cron may never have run. Run `cron.sh` once by
hand to create the snapshot.

If `tool-events/` stays empty while Hermes runs tools, run `hooks-status.sh`. If it
returns `2`, check whether you approved the hooks in `hermes chat`.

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

Back up any state you need, including the ledgers. These commands remove Revenium cron entries
for **all profiles**, uninstall hooks and delete the default home's skill and state
directory. They leave the classifier in `~/.hermes/plugins/`.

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
