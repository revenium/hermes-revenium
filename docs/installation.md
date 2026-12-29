# Installation

[← Documentation index](README.md)

On Hermes 0.21.5 or later, follow the [Marketplace instructions](../skills/revenium/README.md#install) to install, enable and configure `revenium`. Restart the gateway or session, run a task in that profile and [check the worker](../skills/revenium/README.md#check-it). All six permissions default to off on a fresh install. The worker stops when Hermes exits.

If you need reporting while Hermes is closed or don't use the Marketplace, [install the skill](#skill-installation) instead. You only need one [installation](../README.md#whats-actually-installed).

## Skill installation

On macOS or Linux, put Git, Bash, Python 3, `sqlite3`, Hermes Agent and the Revenium CLI on your `PATH`. On macOS, run `brew install revenium/tap/revenium` for the CLI. Review [privacy and consent](privacy.md) and the [scripts](../skills/revenium/scripts) before setup. Classification sends excerpts to your model provider and can incur charges. Reporting can include earlier usage.

Run both commands in the same shell with `HERMES_HOME` unset or set to `"$HOME/.hermes"`. Otherwise the default installer can replace a named profile's plugin. For [multiple profiles](fleet.md), add `--profile <name>` for each or `--all-profiles` to the second command. Review all shell hooks first. Fleet setup enables automatic approval for the entire profile and skips rule creation unless you supply both budget flags.

```bash
git clone --depth 1 https://github.com/revenium/hermes-revenium.git ~/hermes-revenium
bash ~/hermes-revenium/install.sh
```

The installer copies the skill, together with the installers from the repository's `installer/` directory, into `~/.hermes/skills/revenium/` and runs `scripts/install.sh` from there. For the default profile, it prompts in your terminal for consent and credentials, configures budget rules, installs the classifier and shell hooks, schedules cron and tries to restart the gateway. Pass [installer flags](#set-up-guardrails-cron-and-hooks) to the second command. It replaces the skill directory, so back up host-only scripts outside `~/.hermes/skills/` first. For an existing install, see [Upgrading](upgrading.md).

`hermes skills install` ships only `SKILL.md` and its references, not the runtime. Its `references/bootstrap.sh` runs an installer that is already present and never downloads one.

The installers (`install.sh`, `install-hooks.sh`, `install-cron.sh`, `install-plugin.sh` and the two `uninstall-` scripts) are not part of `skills/revenium/`, so the plugin catalog, tap installs and `hermes skills install` copies never carry them. Only this clone install puts them in `~/.hermes/skills/revenium/scripts/`. From a checkout you can also run them in place, for example `bash installer/install-hooks.sh`.

### What the security scanner reports

On 2026-08-21, `skills-guard-v1` rated the skill `SAFE` without `--force`. The two `MEDIUM` findings covered cron (`persistence`) and `git clone` (`supply_chain`). Hermes can change its scanner. If you see `CAUTION` or `DANGEROUS`, [open an issue](https://github.com/revenium/hermes-revenium/issues).

## Set up guardrails, cron and hooks

The installer runs setup for you. If the restart fails, restart the process serving the profile. With existing `ruleIds`, the installer skips budget setup.

| Flag | Effect |
|---|---|
| `--hard-limit N --period P` | Supply both values to skip the budget prompts on a new install. |
| `--organization-name <name>` | Set the ORGANIZATION dimension. |
| `--non-interactive` | Use `REVENIUM_*` or saved CLI credentials. For a new install, supply consent and either both budget flags or `--skip-guardrails`. |
| `--profile <name>`, `--all-profiles` | Configure multiple profiles. |
| `--shadow-mode` | Create rules that observe usage without blocking it. Reporting still requires consent. |
| `--skip-guardrails`, `--skip-cron`, `--no-restart` | Skip rule setup, cron installation or the gateway restart, respectively. |
| `--grant <list>`, `--deny <list>` | Answer the consent questions without a prompt. |
| `--consent-only` | Record consent for every target profile and stop. |
| `--force-installer` | Return control of consent to the installer if the plugin manages it. |

Without a terminal, answer any outstanding consent questions for each profile. With existing `ruleIds`, this example enables recording, classification, reporting and budget enforcement:

```bash
bash ~/.hermes/skills/revenium/scripts/install.sh --non-interactive \
  --grant all --deny attributeSubscribers,estimateJobValue
```

Before running individual scripts, record consent with `bash ~/.hermes/skills/revenium/scripts/install.sh --consent-only`. Installing hooks or creating a rule doesn't authorize enforcement.

### Credentials (all four required)

Run `revenium config show` to check the API key, Team ID, Tenant ID and Owner ID (your User ID). Press Enter in the installer to keep a value or type its replacement. An API key alone can meter completions, but without a Team ID, `guardrails` and `jobs create` return HTTP 400. A URL for the wrong environment can cause HTTP 403. Include `/profitstream` in any override to avoid "Resource not found".

To set credentials directly, replace the placeholders before running these commands:

```bash
revenium config show                         # check what's configured
revenium config set key       <API_KEY>
revenium config set team-id   <TEAM_ID>
revenium config set tenant-id <TENANT_ID>
revenium config set owner-id  <OWNER_ID>
```

### Guardrail budget rules

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
```

Use `/revenium` to check or reconfigure rules. For a new rule, supply a hard limit and period (`DAILY`, `WEEKLY`, `MONTHLY` or `QUARTERLY`). The warning threshold defaults to 80%. You can specify an organization, autonomous mode and a notification channel for halts.

Setup saves IDs in `~/.hermes/state/revenium/config.json` under `ruleIds`. It can reuse a rule with the same period, grouping and filters. **Check the limit and mode of reused rules.** `--shadow-mode` prevents blocking only on newly created rules.

Press Enter or choose `c` to keep existing rules. Choosing `r` attempts to delete them before asking for new limits. Check for other hosts using those rules first. If replacement fails, the file may still list deleted IDs. See [setup](../skills/revenium/references/setup.md).

With `enforceBudgets` on, cron [migrates a legacy alert](reference/migration-guardrails.md) on its first eligible run.

### The per-minute metering cron

With `reportToRevenium` on, cron reports usage from `~/.hermes/state.db`. With `enforceBudgets` on, it refreshes the guardrail snapshot. To change the interval (1 to 60 seconds), use `--force` to replace the entry or `--dry-run` to preview it. A 15-second interval runs the worker four times per minute and quadruples CLI calls.

```bash
bash ~/.hermes/skills/revenium/scripts/install-cron.sh --interval-seconds 15 --force
```

## Verify the install

Approve the shell hooks when Hermes prompts you. Run a tool, then check `bash ~/.hermes/skills/revenium/scripts/hooks-status.sh`. Exit code `0` confirms registration and tool hook activity in the last hour. With recording and reporting on, look for the matching tool and time in Revenium after the next cycle. A local event confirms capture only.

For a default profile with budgets enabled, check cron, hook registration and saved rules:

```bash
crontab -l | grep hermes-revenium-metering         # one entry
grep hermes-revenium-hooks ~/.hermes/config.yaml   # 3 hook commands registered
grep post_tool_call ~/.hermes/config.yaml          # post_tool_call hook present
jq '.ruleIds' ~/.hermes/state/revenium/config.json # non-empty array
```

Wait one cron tick, then confirm the guardrail snapshot exists and contains rules:

```bash
cat ~/.hermes/state/revenium/guardrail-status.json  # expect rules[] populated
tail -f ~/.hermes/state/revenium/revenium-metering.log
```

For a read-only report that also checks the ledgers, settle gate and plugin state, run
`diagnose.sh`:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

When a non-shadow rule blocks usage in autonomous mode, the skill specifies this directive verbatim, with values from `guardrail-status.json::haltedRule`:

```
Guardrail halt active — rule '[name]' ([metricType], [windowType]) at [currentValue] of [hardLimit] hard-limit. To resume: `bash ~/.hermes/skills/revenium/scripts/clear-halt.sh`
```
