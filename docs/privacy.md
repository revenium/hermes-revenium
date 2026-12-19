# Privacy and consent

[← Documentation index](README.md)

Reporting can include usage Hermes recorded before you granted consent. By default, all six switches are off. You can report token counts without identifying the Slack user who prompted Hermes or classify work through your model provider without sending the result to Revenium.

## The switches

| Consent | Plugin setting | What it allows |
|---|---|---|
| `collectUsage` | `collect_usage` | Records API usage and tool events locally. |
| `classifyTasks` | `classify_tasks` | Sends session excerpts to your model provider to identify tasks and jobs. |
| `reportToRevenium` | `report_to_revenium` | Sends usage and job records to Revenium. |
| `attributeSubscribers` | `attribute_subscribers` | Adds the caller's identity to supported reports. |
| `enforceBudgets` | `enforce_budgets` | Checks budget rules and blocks tool calls during a halt. |
| `estimateJobValue` | `estimate_job_value` | Allows a model to estimate the value of successful jobs (experimental). |

`collectUsage` controls the integration's local event files. Hermes maintains its own session totals in `state.db` even when this switch is off. The default reporter reads those totals.

The scripts check `state/revenium/consent.json` in the active profile. Only a JSON `true` grants permission. A missing file, unreadable JSON or the string `"true"` does not.

For a plugin install, change the switches with `hermes plugins config revenium`. For a skill install, check or change the record with `scripts/consent.sh`:

```bash
bash ~/.hermes/skills/revenium/scripts/consent.sh status
bash ~/.hermes/skills/revenium/scripts/consent.sh set --deny attributeSubscribers
```

When both are installed, an installer-owned record takes precedence. The plugin leaves it alone until you run `hermes revenium consent adopt`. That command copies the six answers into the plugin settings without changing them.

After adoption, `consent.sh set` refuses changes unless you pass `--force-installer` to return control to the installer. `install.sh` accepts the same flag. `hermes revenium status` shows the permissions that will apply and flags settings that differ from the file without writing to it.

## What each switch sends

For task classification, Hermes sends your model provider up to 800 characters each of the user message and assistant reply. Job inference uses about 6,000 characters at most, drawn from the start and end of the session, including up to 2,500 characters of the final answer. The classifier uses Hermes' model client. Your provider can bill for classification, retries and later checks of uncertain (`CANCELLED`) outcomes.

The model can quote your session in a job name or failure reason. The classifier stores both in local markers. Length limits do not redact sensitive text.

Reporting sends token and cache counts, model, provider, timing, session title and task label for a call or session delta. Job reports include the ID, name, type, outcome and any failure reason. Tool reports include the tool name, duration, result status and any error message. Reports also include the agent name (`Hermes` or `Hermes-<profile>`) and configured organization.

The reporter does not upload full transcripts or tool arguments as such. Session titles, job names, failure reasons and tool errors can still contain text from your work. See [Turning something off](#turning-something-off) for what happens to queued records.

With [Subscriber attribution](subscriber-attribution.md) on, the reporter adds `--subscriber-id` for the root session (`slack:<member id>`, `email:<address>` or `webhook:<name>`). By default it also sends `--subscriber-email` in plaintext for email sessions. Setting `subscriberEmailMode` to `obfuscated` hashes the address with unsalted SHA-256 and omits `--subscriber-email`. CLI, cron and TUI sessions send no subscriber flags.

With budget enforcement on, the worker checks rules in Revenium each minute by default. On a new autonomous halt, it can retrieve enforcement events and ask Hermes to notify the configured channel through your model provider.

Value estimation requires `classifyTasks`, `estimateJobValue` and `llmOutcomeEvaluation.enabled` in `config.json`. The evaluator sends an excerpt to your model provider for a successful job and can retry if confidence is missing. The full assessment stays local. With reporting enabled, Revenium can receive outcome and provenance even when the value stays local. Sending a `MODEL_ESTIMATED` value requires both `experimentalReportEstimates` and `reportModelEstimates` set to `true`. Reported estimates can include an inferred role. If you run `correct-assessment.sh`, it sends your correction reason to Revenium.

## Local records

The integration keeps these files under `state/revenium/` in each profile's Hermes home:

| Files | Written when | Pruned |
|---|---|---|
| `markers/` | `classifyTasks` | By `prune-markers.sh` after 30 days |
| `api-events/`, `tool-events/` | `collectUsage` | By `prune-markers.sh` after 30 days |
| `job-assessments/` | `estimateJobValue` | By `prune-markers.sh` after 90 days |
| `*.ledger` | Reporting | `prune-markers.sh` can remove eligible API event entries. Keep the other ledgers to prevent duplicate reports. |
| `consent.json` | You answer | Never |

Run `prune-markers.sh` manually. The table gives default retention periods. Preview eligible files with `--dry-run`. The reporter also reads Hermes' `state.db` and `config.yaml`.

## Turning something off

When the plugin manages consent, it reads the current settings before handling each hook. Revocation applies on the very next hook. Only credentials use the five-second cache. The scheduler also refreshes consent on every tick, even when cron handles reporting. A change does not cancel a request already in progress.

Turning reporting off leaves queued records in place. When you resume, the reporter can send them and the unreported portion of Hermes' cumulative token counts. That includes retained usage from before consent or while the plugin was disabled. To discard queued events, stop capture and reporting before deleting `state/revenium/tool-events/` and `state/revenium/api-events/`. Deleting those files does not reset session totals.

Nothing is deleted from Revenium when you turn reporting off.

Revoking budget enforcement stops the hooks from blocking. It does not erase a halt in `guardrail-status.json`. The skill's `SKILL.md` still tells the agent to respect that halt. Use `scripts/clear-halt.sh` to clear it.

## Credentials

The plugin keeps the API key in the profile's `.env` and the Team, Tenant and User IDs under `plugins.entries.revenium.settings` in `config.yaml`. For reporting and budget setup, it passes the credentials and the API URL to the Revenium CLI through environment variables, so the CLI's own `~/.config/revenium/config.yaml` and any Revenium variables exported in the shell that started Hermes have no effect on where the plugin sends data. A blank API URL setting means `https://api.revenium.ai/profitstream`.

A skill install stores credentials in the Revenium CLI's config file through `revenium config set`.

`hermes revenium status` shows whether each credential is set. Neither install writes credentials to the metering log or `plugin-runtime.json`.

## Removing it

`hermes plugins remove revenium` removes the plugin code but leaves `state/revenium/`. If you also installed the skill, remove its hooks with `uninstall-hooks.sh`, remove cron entries for all profiles with `uninstall-cron.sh` and run `hermes plugins disable revenium-classifier`. Restart the serving processes. Delete each profile's state directory only if you intend to discard its records. Without the ledgers, a reinstall can report old usage again.
