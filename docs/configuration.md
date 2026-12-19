# Configuration

[← Documentation index](README.md)

Both installs read budgets and evaluation settings from the profile's `state/revenium/config.json` (default `~/.hermes/state/revenium/config.json`).

- For the Marketplace plugin, use `hermes plugins config revenium` for credentials and permissions. The plugin checks permissions on each hook and worker cycle. If the installer owns `consent.json`, use `consent.sh` or transfer the existing answers with `hermes revenium consent adopt`.
- For the skill, `revenium config set` saves credentials in `~/.config/revenium/config.yaml`. Review [privacy and consent](privacy.md) before enabling features.

## `config.json`

```json
{
  "ruleIds": ["d5jng5"],
  "organizationName": "my-org",
  "autonomousMode": false,
  "notifyChannel": "slack",
  "notifyTarget": "channel:C0123456789"
}
```

| Field | Required | Purpose |
|---|---|---|
| `ruleIds` | budgets only | `setup-guardrails.sh` saves the IDs of new or reused rules from `revenium guardrails budget-rules`. With `enforceBudgets` on, cron also migrates legacy alerts. |
| `organizationName` | no | The reporter passes `--organization-name` to attribute transactions to an organization. |
| `autonomousMode` | no | With `enforceBudgets` on, `true` lets a blocked non-shadow rule halt the agent. Configure a channel and target for notifications. |
| `notifyChannel` | autonomous only | Hermes messaging channel for halt notifications: `slack`, `discord`. |
| `notifyTarget` | autonomous only | Channel-specific target: `channel:<id>`, `user:<id>`, `@username`. |
| `auxMetering` | no | Set this to the string `"disabled"` to stop auxiliary usage metering. The environment variable `REVENIUM_AUX_METERING` takes precedence. |

After migration, `alertId` stays in the file. A nonempty `ruleIds` array prevents repeat migration. See
[Guardrails migration](reference/migration-guardrails.md).

### LLM outcome evaluation (experimental)

To evaluate successful jobs, grant `classifyTasks` and `estimateJobValue`, then set `llmOutcomeEvaluation.enabled` to `true`. The example leaves evaluation off.

```json
{
  "llmOutcomeEvaluation": {
    "enabled": false,
    "evaluator": "llm",
    "currency": "USD",
    "maxHoursSaved": 40,
    "maxLoadedRate": 500,
    "costs": {
      "bug_fix": {
        "human_review": 25,
        "handoff": 0
      }
    }
  }
}
```

Only the literal JSON boolean `true` enables evaluation. `"true"` and `1` leave it off. If evaluation fails, metering and budget enforcement can continue.

The result is an unverified model estimate. With `reportToRevenium` on, Revenium can receive outcomes and provenance even when the estimate stays local (`candidate`). `revenium jobs roi` gives reported model estimates the same weight as measurements.

| Optional setting | Effect |
|---|---|
| `evaluator` | Selects the evaluator (default `"llm"`). |
| `currency`, `maxHoursSaved`, `maxLoadedRate` | Set currency and caps on hours and rate. |
| `experimentalReportEstimates` | Set to `true` to allow eligible values (`reportable`). Defaults to off. |
| `reportModelEstimates` | Set this and `experimentalReportEstimates` to `true` for `MODEL_ESTIMATED` values. These are the only estimates available without a rate card, revenue card or confirmation. |
| `studyId`, `studyVersion` | Supply a nonempty string ID and integer version ≥ 1. The skill records both or neither. The reference doesn't change `evidence_class`. |
| `costs` | Set `human_review`, `rework_or_error`, `handoff` or `training_or_change` by job type. The skill subtracts these costs from `estimated_value` to calculate `net_value`. Zero differs from an omitted cost. Job types without costs get no net value. List them with `costs-status.sh`. |

See [how Revenium calculates ROI](how-it-works.md#llm-outcome-value-evaluation-experimental), [what the evaluator reports](reference/value-and-roi.md) or [a sample configuration](value-overview.md).

### Pluggable boundaries (experimental)

```json
{
  "boundaries": {
    "classification": "llm",
    "valuation": "hours_times_rate",
    "evidence": "config_opt_in"
  }
}
```

Put `boundaries` at the top level of `config.json`. Nesting it in `llmOutcomeEvaluation` silently selects the defaults, as do missing, empty or unknown names. `classification` controls task labels and job inference. Choose `valuation` and `evidence` independently. Keep `evaluator` under `llmOutcomeEvaluation`. See the [full schema](../skills/revenium/references/config-schema.md).

## Environment variables

`scripts/common.sh` defines the defaults below. On a crontab install, `cron.sh` sources
`~/.hermes/state/revenium/env` at the start of each tick if it exists. The native plugin
never reads that file: its ticks take credentials and paths from Hermes, and a shell file
there could run commands and override them. Plugin users set these values in the
environment of the Hermes process or, where one exists, through the `config.json` key.
The exception is the Revenium credentials and API URL: the plugin takes them from its own
settings only and ignores `REVENIUM_API_KEY`, `REVENIUM_API_URL` and the ID variables in the
Hermes environment. A blank API URL setting means `https://api.revenium.ai/profitstream`.

### Identity

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_AGENT_NAME` | `Hermes` | The AGENT dimension. Fleet installs set `Hermes-<profile>` per profile. |
| `REVENIUM_SQUAD_NAME` | *(empty)* | Set the same SQUAD name across profiles to group their agents. |

Use `organizationName` for a company or product. The installer warns if you use an agent
name instead.

### Model aliases

Revenium can't price a gateway alias like `model-default` with provider `custom`. Set `REVENIUM_MODEL_ALIASES` (empty by default) to comma-separated pairs such as `model-default=anthropic/claude-sonnet-5-5`. Update the mapping when the gateway changes models. Earlier reports keep their original names.

The reporter ignores malformed pairs and matches aliases case-insensitively. It sends the target as `--model`, takes `--provider` from the prefix or infers it from the name and keeps Hermes' original provider in `--model-source`.

### Paths

| Variable | Default |
|---|---|
| `HERMES_HOME` | `~/.hermes` |
| `REVENIUM_STATE_DIR` | `${HERMES_HOME}/state/revenium` |

### Timing

Classification runs at the end of the first turn. On long turns, waiting for a job link delays reporting. Budget rules can't halt work based on unreported spend. Metering-only installs skip the extra wait for markers.

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_CRON_SETTLE_SECONDS` | `600` | Seconds from session start to wait for classification. Allow for the longest expected job inference. Cron can't add a missing job link after reporting. |
| `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS` | `7200` | With a healthy registered classifier, wait for missing markers in running sessions or sessions that ended within one settle window. The cap starts at session start. For subagents awaiting the root job marker, it starts at root session start. At the cap, cron reports without the missing link. `0` disables both holds. |
| `REVENIUM_JOBS_STALE_SECONDS` | `600` | Seconds before an open job goes stale or subagent completions stop waiting for root job creation. After a job closes and the session ends, this window limits links from auxiliary calls and later turns. |
| `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS` | `86400` | For open sessions, hold uncertain `CANCELLED` outcomes until this many idle seconds after `last_activity_at` or session start if absent. `0` disables the hold. Later turns in open classified sessions can link to a reported job for this interval or `REVENIUM_JOBS_STALE_SECONDS`, whichever is longer. |
| `REVENIUM_MARKER_RETENTION_DAYS` | `30` | Age at which `prune-markers.sh` will remove a marker file. |
| `REVENIUM_CRON_LOOP_COUNT` | `1` | `install-cron.sh --interval-seconds` sets how many times the reporters run each minute. |
| `REVENIUM_CRON_LOOP_SLEEP_SECONDS` | `0` | Pause between those iterations. |

### Event metering

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_EVENT_METERING_MODE` | `shadow` | `shadow` computes rows locally. `live` sends them to Revenium. |
| `REVENIUM_LEGACY_COMPLETIONS` | `enabled` | `enabled` reports session deltas. `disabled` stops that reporter. |
| `REVENIUM_DRAIN_STALE_SECONDS` | `604800` | When an open session counts as drained. Sets the minimum wait for cutover. See [How it works](how-it-works.md#event-driven-metering-the-v15-path). |

Setting `REVENIUM_EVENT_METERING_MODE=live` alone does not complete the cutover. [Event metering](reference/event-metering.md)
explains why.

### Auxiliary usage metering

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_AUX_METERING` | `enabled` | `enabled` meters Hermes' auxiliary LLM calls as their own `--operation-type AUX` completions; `disabled` sends none and writes no auxiliary ledger. |

When you first enable reporting with auxiliary metering on, the new ledger starts empty. The reporter sends cumulative usage, including calls made before the upgrade. Later reports include new auxiliary usage. See
[Auxiliary usage migration](migration-auxiliary-usage.md) for the measured increase and
its limitations.

### Subscriber attribution

The reporter adds subscriber flags only when you grant both `reportToRevenium` and `attributeSubscribers`.

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_SUBSCRIBER_EMAIL_MODE` | `plaintext` | `plaintext` sends the address for the `email` source on `--subscriber-id`/`--subscriber-email`; `obfuscated` replaces it with an unsalted SHA-256 digest and omits `--subscriber-email` entirely. |

Both modes send Slack member IDs and webhook tokens verbatim. Switching modes after reporting creates two permanent subscriber keys per address. Earlier rows can't be changed. The skill warns once but allows the change. See [subscriber attribution](subscriber-attribution.md) for the limits of an unsalted hash.

### Outcome timeline metrics

With reporting on and a CLI that advertises `jobs outcome-metrics`, cron can append a reportable assessment's value, hours saved, confidence and completed-job count to the job's Outcome timeline.

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Maximum jobs processed per tick. `0` disables the stage. |
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Tracks metrics already sent to prevent duplicate appends. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Prevents concurrent runs from appending the same metrics. |

Cron checks the job type's economics contract and creates one only if missing. It never replaces an operator-managed contract. See [Outcome timeline metrics](reference/value-and-roi.md#outcome-timeline-metrics).

### Housekeeping

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_LOG_MAX_BYTES` | `52428800` | Size at which the metering log is truncated in place. |
| `REVENIUM_LOG_KEEP_BYTES` | `2097152` | Bytes to retain from the end of the log after truncation. |
| `REVENIUM_PAGE_BATCH_SIZE` | `500` | Records per page for Revenium CLI reads. |

### Credentials

`install.sh --non-interactive` and the `revenium` CLI read `REVENIUM_API_KEY`, `REVENIUM_TEAM_ID`, `REVENIUM_TENANT_ID` and `REVENIUM_OWNER_ID`. For an interactive skill install, use `revenium config set`. See
[Credentials](installation.md#credentials-all-four-required).
