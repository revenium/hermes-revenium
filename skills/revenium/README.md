# Revenium for Hermes Agent

Suppose you ask [Hermes](https://hermes-agent.nousresearch.com) to prepare a brief before each customer call. For an existing customer, it might only need to check what's changed since the last meeting. For a new prospect, it might spend most of its time digging through annual reports and earnings calls. How much did you spend on research this week? Which briefs cost the most?

With classification and reporting enabled, [Revenium](https://www.revenium.ai) groups spend by task type, such as `research`. Open the job for tomorrow's brief to see which model calls Revenium attributed to it, including retries and calls from subagents.

This [Revenium Labs](https://github.com/revenium/.github/blob/main/LABS.md) beta has best-effort support.

## What you get

All six switches default to off on a fresh install. If you already use the skill, [check which settings apply](#with-the-skill-install).

| Capability | Needs a Revenium account | Leaves this machine |
|---|---|---|
| Record usage locally | No | Nothing from this switch alone |
| Classify tasks and jobs | No | Session excerpts go to your model provider |
| Report to Revenium | Yes | Usage, including earlier token counts, job outcomes and tool events |
| Identify subscribers | Yes | Slack member IDs, email addresses or webhook names when reporting is on |
| Enforce budgets | Yes | The CLI queries Revenium for budget rules and enforcement events |
| Estimate job value (experimental) | Only to report the result | Your model provider receives excerpts. Also requires `llmOutcomeEvaluation.enabled` in `config.json` |

## Install

You can record usage locally without a Revenium account. To see what you're spending in Revenium, [sign up for free](https://app.revenium.ai/sign-up). The [free tier](https://www.revenium.ai/pricing) includes **100,000 metered transactions per month** and seven days of data retention.

Install `revenium` from the Hermes Marketplace on Hermes 0.21.5 or later. The plugin runs inside Hermes. To install without the Marketplace or report usage while Hermes is closed, use the [GitHub skill installer](https://github.com/revenium/hermes-revenium/blob/main/README.md#skill-installation) instead.

```bash
hermes plugins install revenium
hermes plugins enable revenium
hermes plugins config revenium
```

For reporting or budgets, put `bash`, `python3`, `sqlite3` and the [Revenium CLI](https://github.com/revenium/revenium-cli) on the gateway's `PATH`. On macOS, install the CLI with `brew install revenium/tap/revenium`.

Enter your [API key](https://app.revenium.ai/connections), Team ID, Tenant ID and User ID in the plugin settings. Hermes stores the key in the profile's `.env`.

Leave the API URL blank to send data to `https://api.revenium.ai/profitstream`. An override must be a full `https` base URL ending in `/profitstream`. The plugin passes this URL to every Revenium CLI call it makes and never reads it from `~/.config/revenium/config.yaml`, a skill install or the shell environment. If the override is invalid, the plugin sends nothing and `hermes revenium status` says why. The status report shows the endpoint in use and whether it is the default or your override.

To track research costs, review [what leaves this machine](#what-leaves-this-machine) before enabling `collect_usage`, `classify_tasks` and `report_to_revenium`. Restart the gateway or session to load the plugin.

## Check it

Run a task in the profile you configured, then run:

```bash
hermes revenium status
```

| Action | What it does |
|---|---|
| `status` | Shows consent, hook ownership and the last worker run. Flags missing credentials or tools. Use `--json` for scripts. |
| `consent adopt` | Copies the [installer's consent](#with-the-skill-install) into plugin settings. |
| `budgets` | [Sets up rules](#budgets) using this profile's credentials. |

A marker in `state/revenium/markers/<session>.jsonl` confirms local classification. To verify delivery, look for the matching transaction in Revenium after the next reporting cycle.

If `plugins.isolation: host` leaves these commands unavailable, check `state/revenium/plugin-runtime.json` and run `bash ~/.hermes/plugins/revenium/scripts/consent.sh status` for the default profile. For budget setup, export `REVENIUM_API_KEY`, `REVENIUM_TEAM_ID`, `REVENIUM_TENANT_ID` and `REVENIUM_OWNER_ID` and run the plugin's `scripts/setup-guardrails.sh`.

## How reporting runs

After the first hook in a profile, a background thread checks once a minute whether to run `scripts/cron.sh`. The worker needs reporting or budgets enabled and complete credentials. It reads `state.db` for usage and passes credentials to the CLI through the environment. The CLI can read defaults from `~/.config/revenium/config.yaml`.

When the gateway stops, so does the worker. The next run can pick up retained records and changes in Hermes' cumulative totals. If you need reporting while Hermes is closed, use the skill's crontab.

## Budgets

Turn on `enforce_budgets` before relying on a rule. This command requests a monthly limit of 50 and enables autonomous mode after setup succeeds:

```bash
hermes revenium budgets --hard-limit 50 --period MONTHLY --autonomous
```

`--period` accepts `DAILY`, `WEEKLY`, `MONTHLY` or `QUARTERLY`. Setup can reuse an existing rule. `--shadow-mode` applies to rules you create, so check the mode of any reused rule. Cancelling `--interactive` at the existing-rule prompt leaves `autonomousMode` unchanged.

In autonomous mode, the next tool call after a recorded halt is blocked. The hook tells the model to stop. Work in progress can finish and spend can exceed the limit between checks. If the snapshot is missing or unreadable, tool calls proceed.

Set `notifyChannel` and `notifyTarget` in `state/revenium/config.json` to send a message through Hermes on a new halt. This can incur a model charge. To clear a halt, use the script path in the halt message, for example `bash ~/.hermes/plugins/revenium/scripts/clear-halt.sh`.

## What leaves this machine

Your model provider bills classification and value estimation separately from the work itself. Job classification can send about 6,000 characters of session text per excerpt. An estimate of a successful job's value doesn't establish savings.

Reporting can include token usage from **before you opted in and while reporting was off**. Revenium receives model and agent names, token counts, task labels, job outcomes and tool events. The reporter doesn't upload full transcripts, but session titles, job names, failure reasons and tool errors can quote your work.

[Subscriber attribution](https://github.com/revenium/hermes-revenium/blob/main/docs/subscriber-attribution.md) requires separate consent. Email addresses go to Revenium in plaintext unless you set `subscriberEmailMode` to `obfuscated`.

Removing the plugin leaves local records under `state/revenium/`. See [privacy and consent](https://github.com/revenium/hermes-revenium/blob/main/docs/privacy.md) for retention and deletion.

## Profiles

Each profile has its own settings, credentials and state. On a shared gateway, each profile starts its own worker after its first hook. The plugin reads consent on each callback. Once Hermes exposes a change, the next callback uses it.

## With the skill install

This directory carries no installer. A clone install from the repository runs its root `install.sh`, which adds the legacy installers from the repository's `installer/` directory to `~/.hermes/skills/revenium/scripts/`. Enabling the plugin never approves hooks, restarts the gateway or writes CLI credentials.

The plugin checks `config.yaml` and shell hook approvals before deferring to a matching skill hook. A comment mentioning a script doesn't count. An enabled `revenium-classifier` handles classification. A recent crontab heartbeat keeps the plugin from running the same reporting job.

The installer's consent remains in force until you run `hermes revenium consent adopt`. This copies the six settings without changing your answers. To return control to the installer, use `--force-installer` with `consent.sh` or `install.sh`. See [upgrading](https://github.com/revenium/hermes-revenium/blob/main/docs/upgrading.md).

## More

- [How it works](https://github.com/revenium/hermes-revenium/blob/main/docs/how-it-works.md)
- [Configuration](https://github.com/revenium/hermes-revenium/blob/main/docs/configuration.md)
- [Privacy and consent](https://github.com/revenium/hermes-revenium/blob/main/docs/privacy.md)
- [Troubleshooting](https://github.com/revenium/hermes-revenium/blob/main/skills/revenium/references/troubleshooting.md)