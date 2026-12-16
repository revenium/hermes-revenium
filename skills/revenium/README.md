# Revenium for Hermes Agent

When Hermes spends six turns and two subagents fixing a test, your provider bill shows the tokens but not the job. This plugin names each session's task and job, reports the usage to [Revenium](https://www.revenium.ai) and can block tool calls when a Revenium budget rule halts.

It's a [Revenium Labs](https://github.com/revenium/.github/blob/main/LABS.md) beta with best-effort support.

## What you get

| Capability | Needs a Revenium account | Leaves this machine |
|---|---|---|
| Record usage locally | No | No |
| Classify tasks and jobs | No | Session excerpts go to your own model provider |
| Report to Revenium | Yes | Usage records go to Revenium |
| Enforce budgets | Yes | Budget rules are read from Revenium |
| Estimate job value (experimental) | Yes, to see the result | Transcript excerpts go to your model provider. Also needs `llmOutcomeEvaluation.enabled` in `config.json` |

Everything is off after install. Hermes loads the plugin, and nothing is recorded, sent or blocked until you switch a capability on.

Reporting and budgets run the same scripts as the [skill install](https://github.com/revenium/hermes-revenium/blob/main/README.md). They need `bash`, `python3`, `sqlite3` and the [revenium CLI](https://github.com/revenium/revenium-cli) on the `PATH` Hermes sees. On macOS: `brew install revenium/tap/revenium`.

## Install

The plugin isn't in the Hermes catalog yet. These are the commands once it is:

```bash
hermes plugins install revenium
hermes plugins enable revenium
hermes plugins config revenium
```

`hermes plugins config` lists each switch with what it sends. The Desktop shows the same settings under Plugins. Turn on what you want, then add your API key, Team ID, Tenant ID and User ID from [app.revenium.ai](https://app.revenium.ai/connections) if you're reporting or enforcing budgets. The API key goes to Hermes' secret store, not `config.yaml`. Leave the API URL empty unless you report to another environment. If you set it, include the `/profitstream` path, for example `https://api.revenium.ai/profitstream`. Without that path every call fails with "Resource not found", and `hermes revenium status` warns you.

Restart the gateway or your Hermes session so the plugin loads.

## Check it

Run a task, then:

```bash
hermes revenium status
```

It shows which switches will apply, which credentials and tools are missing, who owns each part when the skill is also installed and when the reporting script last ran. A change you made in settings that has not reached `consent.json` yet is flagged. It never prints credential values and never writes anything. `--json` gives the same report for scripts.

The plugin adds three actions to `hermes revenium`:

| Action | What it does |
|---|---|
| `status` | The report above. |
| `consent adopt` | Copies a skill installer's consent into the plugin settings. See [With the skill install](#with-the-skill-install). |
| `budgets` | Creates the budget rules with the plugin's credentials. See [Budgets](#budgets). |

`hermes plugins validate` reports `register_cli_command` as skipped under `plugins.isolation: host`, so these actions are missing there. The scripts do the same work. `bash ~/.hermes/plugins/revenium/scripts/consent.sh status` and `state/revenium/plugin-runtime.json` replace `status`. For budgets, export the four `REVENIUM_*` credentials and run `scripts/setup-guardrails.sh`. Consent then stays with whoever wrote `consent.json`.

A classified session writes `state/revenium/markers/<session>.jsonl` under your Hermes home. After the next reporting run, the session appears in Revenium with its task type and job.

## How reporting runs

The skill install schedules `scripts/cron.sh` with crontab. A plugin can't edit your crontab, so this plugin runs the same script once a minute from a background thread inside the Hermes gateway. A profile's thread starts a few seconds after that profile handles a turn. Each tick reads that profile's own settings and secrets, so credentials you add while the gateway is idle apply on the next tick, and passes them to the revenium CLI as environment variables. After a gateway restart, a profile's reporting starts once it handles a turn.

Plugins run inside the gateway daemon that `hermes chat` attaches to. A one-shot `hermes chat -Q -q` starts a gateway that idles out after 600 seconds, so reporting continues for about ten minutes after the last chat and a budget halt is detected on those runs too. Anything left over is reported the next time a gateway runs, because the reporter works from Hermes' cumulative totals and its own ledgers. If you need reporting while Hermes is closed, use the skill install's crontab instead. With both installed, the crontab keeps the pipeline and the plugin stands down.

## Budgets

With budgets on, the plugin reads your rules each minute. While a rule is halted, it blocks the next tool call and tells the model to stop. A call already running finishes. Spend can pass the limit between checks. If the budget snapshot is missing or unreadable, tool calls are allowed.

Rules must exist in Revenium before anything can block. Create them with the plugin's credentials:

```bash
hermes revenium budgets --hard-limit 50 --period MONTHLY --autonomous
```

`--period` is DAILY, WEEKLY, MONTHLY or QUARTERLY. Add `--shadow-mode` to watch the rules without blocking. `--interactive` asks for the limits instead, and also asks for the halt notification channel and target.

Blocking needs `autonomousMode: true` in `state/revenium/config.json`, which `--autonomous` sets once the rules exist. Halt notifications need `notifyChannel` and `notifyTarget` in the same file. The halt message names the clear-halt script at its real path, for example `bash ~/.hermes/plugins/revenium/scripts/clear-halt.sh`. Run that script to clear a halt.

## What leaves this machine

Classification sends excerpts of up to about 6,000 characters to the model provider Hermes already uses, through Hermes' own model client. The plugin never sees that provider's credentials. Your provider bills these calls.

Reporting sends token counts, models, session titles, task labels, job names, failure reasons, tool names and errors, the agent name and subscriber identifiers to Revenium. Session titles, job names, failure reasons and tool errors can quote your work. Full prompts and responses are not sent. The first time you switch reporting on, it also sends the token usage Hermes recorded before you consented and while the plugin was disabled, because the reporter works from cumulative totals. [Subscriber attribution](https://github.com/revenium/hermes-revenium/blob/main/docs/subscriber-attribution.md) explains how to turn identifiers off.

Local records stay under `state/revenium/` in each profile's Hermes home. Removing the plugin leaves them, so a reinstall doesn't report anything twice. [Privacy and consent](https://github.com/revenium/hermes-revenium/blob/main/docs/privacy.md) covers retention, revocation and deletion.

## Profiles

Each profile has its own settings, credentials, consent and state. A multiplexed gateway runs one reporting thread per profile that has handled a turn.

## With the skill install

If the skill installer already set this machine up, the parts it installed keep their jobs. Its `revenium-classifier` plugin keeps classifying, its shell hooks keep enforcing and its crontab keeps reporting. The consent you gave the installer stays in force, and the plugin's consent settings are ignored, until you run `hermes revenium consent adopt`. That copies the installer's answers into the plugin settings without changing any of them. From then on `consent.sh set` refuses and points you to `hermes plugins config revenium`. To hand consent back to the installer, pass `--force-installer` to `consent.sh` or to `install.sh`. [Upgrading](https://github.com/revenium/hermes-revenium/blob/main/docs/upgrading.md) explains how to move from one to the other.

## More

- [How it works](https://github.com/revenium/hermes-revenium/blob/main/docs/how-it-works.md)
- [Configuration](https://github.com/revenium/hermes-revenium/blob/main/docs/configuration.md)
- [Privacy and consent](https://github.com/revenium/hermes-revenium/blob/main/docs/privacy.md)
- [Troubleshooting](https://github.com/revenium/hermes-revenium/blob/main/skills/revenium/references/troubleshooting.md)
