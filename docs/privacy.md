# Privacy and consent

[← Documentation index](README.md)

Revenium for Hermes records what Hermes spends, names the work and can report it to Revenium. Each of those steps is a separate switch, all off until you turn them on. This page lists what each switch collects, where it goes and how to undo it.

## The switches

| Consent | Plugin setting | What it allows |
|---|---|---|
| `collectUsage` | `collect_usage` | Writing per-call token counts and tool events to local files |
| `classifyTasks` | `classify_tasks` | Sending session excerpts to your model provider to name the task and job |
| `reportToRevenium` | `report_to_revenium` | Sending usage records to Revenium |
| `attributeSubscribers` | `attribute_subscribers` | Adding who prompted Hermes to those records |
| `enforceBudgets` | `enforce_budgets` | Reading budget rules from Revenium and blocking tool calls while one is halted |
| `estimateJobValue` | `estimate_job_value` | Asking a model what a successful job was worth (experimental) |

They're independent because each one sends something different to someone different. You might classify work locally and never report it, or report token counts without naming the Slack user behind them. Value estimation also needs `llmOutcomeEvaluation.enabled` in `config.json`, as it did before consent existed.

Every piece of code that collects, sends or enforces reads `state/revenium/consent.json` first. A missing file, unreadable JSON or any value other than a JSON `true` counts as no. The string `"true"` is a no.

The catalog plugin writes that file from its settings, so `hermes plugins config revenium` is where you change your answers. A skill install writes it through `scripts/consent.sh`:

```bash
bash ~/.hermes/skills/revenium/scripts/consent.sh status
bash ~/.hermes/skills/revenium/scripts/consent.sh set --deny attributeSubscribers
```

When both are installed, the installer's record stays in force and the plugin's consent settings are ignored. Switching a setting on never takes the record over, because that could switch off enforcement you had granted. To hand consent to the plugin, run `hermes revenium consent adopt`. It copies the installer's answers into the plugin settings without changing any of them. From then on the plugin's settings win, the plugin rewrites the file within a minute of a change and `consent.sh set` refuses and points you to `hermes plugins config revenium`. To give consent back to the installer, pass `--force-installer` to `consent.sh` or `install.sh`. `hermes revenium status` shows the consent that will apply, flags a change that has not reached the file yet and never writes to it.

## What each switch sends

**Classification** sends the turn's user message and the assistant's reply (up to 800 characters each) to name the task. For the job, it sends a transcript excerpt of up to about 6,000 characters that keeps the start and the end of the session, including up to 2,500 characters of the final answer. The calls go through Hermes' own model client to the provider and model Hermes uses for the session. The plugin never handles that provider's key. Expect one call to name the task (two if the first fails), one per root session to find its jobs and one more on each later turn while a job is still marked `CANCELLED`. Your provider bills all of them.

The model writes the job name and any failure reason. Both are stored in local markers (500 bytes at most) and can quote your session.

**Reporting** sends token and cache counts, the model and provider, timing, the session title and the task label for each model call or session delta. For each job it sends the ID, name, type, outcome and failure reason. For each tool call it sends the tool name, duration, whether it succeeded and the error message it reported. The agent name (`Hermes`, or `Hermes-<profile>`) and organization name you set are attached too. Full prompts, responses and tool arguments are not sent. Session titles, job names, failure reasons and tool errors can still contain text from your work. The first time you switch reporting on, it also sends the token usage already in Hermes' `state.db` from before you consented and from any time the plugin was disabled, because the reporter works from cumulative totals. See [Turning something off](#turning-something-off) for how to keep queued records out.

**Subscriber attribution** adds `--subscriber-id`: `slack:<member id>`, `email:<address>` or `webhook:<name>` for the session's root. For email it also sends `--subscriber-email` in plaintext, unless `subscriberEmailMode` is `obfuscated`, which sends an unsalted SHA-256 instead. [Subscriber attribution](subscriber-attribution.md) has the details. CLI, cron and TUI sessions have no subscriber and send nothing either way.

**Budget enforcement** reads your rules and enforcement events from Revenium once a minute. On a new halt in autonomous mode with a notification channel set, it asks Hermes to send one message through that channel, which uses your model provider.

**Value estimation** sends the same transcript excerpt as job classification to your model provider, once per successful job (twice if the answer leaves out its confidence). The result is labelled `MODEL_ESTIMATED` and sent as the job's outcome value. It never replaces the measured cost.

## Local records

Everything lives under `state/revenium/` in the Hermes home of the profile that did the work:

| Files | Written when | Pruned |
|---|---|---|
| `markers/` | `classifyTasks` | By `prune-markers.sh` after 30 days |
| `api-events/`, `tool-events/` | `collectUsage` | By `prune-markers.sh` after 30 days |
| `job-assessments/` | `estimateJobValue` | By `prune-markers.sh` after 90 days |
| `*.ledger` | Reporting | Never. They prevent double reporting. |
| `consent.json` | You answer | Never |

`prune-markers.sh` doesn't run on its own. Run it with `--dry-run` first. The plugin also reads Hermes' session database (`state.db`) and `config.yaml` without changing them.

## Turning something off

Turn the switch off. Within a minute, nothing new is collected or sent for that capability, and the log records one line saying why.

Records already queued stay where they are. If you later turn reporting back on, the reporter sends them, along with the token usage Hermes accumulated in the meantime. The reporter works from Hermes' running totals, so there is no way to skip the gap. To discard queued tool and API events instead, delete `state/revenium/tool-events/` and `state/revenium/api-events/` before you turn reporting back on.

Nothing is deleted from Revenium when you turn reporting off.

Turning budgets off stops new halts and stops the hooks from blocking. It doesn't clear a halt already recorded in `guardrail-status.json`, which a skill install's `SKILL.md` still tells the agent to respect. Only `scripts/clear-halt.sh` clears a halt.

## Credentials

The catalog plugin keeps the API key in Hermes' secret store (the profile's `.env`) and the Team, Tenant and User IDs in `config.yaml` under `plugins.entries.revenium.settings`. It passes them to the revenium CLI as environment variables for each reporting run. The CLI ranks environment variables above its own config file, but it still reads `~/.config/revenium/config.yaml` for anything you leave unset, such as the API URL.

A skill install stores credentials in the revenium CLI's config file through `revenium config set`.

Neither writes a credential to the log or to `plugin-runtime.json`, and `hermes revenium status` shows only whether each one is set.

## Removing it

`hermes plugins remove revenium` deletes the code. It leaves `state/revenium/` so a reinstall doesn't report anything twice. To remove the records too, delete that directory in each profile. Remove the skill install with `uninstall-hooks.sh`, `uninstall-cron.sh` and `hermes plugins disable revenium-classifier`.
