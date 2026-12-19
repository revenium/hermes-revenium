# Configuration

[← Documentation index](README.md)

A skill install keeps its settings in `~/.hermes/state/revenium/config.json`. Use `revenium config set` for credentials. The CLI manages `~/.config/revenium/config.yaml`. The `revenium` plugin uses `hermes plugins config revenium` for its credentials and consent switches. Both installs read the profile's `config.json` for budgets and evaluation.

Check [Privacy and consent](privacy.md) before enabling a feature. The plugin reads its consent settings on every hook and scheduler tick unless the installer owns `consent.json`. In that case, use `consent.sh` or run `hermes revenium consent adopt` to transfer the existing answers to the plugin.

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
[Guardrails migration](migration-guardrails.md).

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

| Field | Required | Purpose |
|---|---|---|
| `enabled` | no | Only the literal JSON boolean `true` enables evaluation. The string `"true"` and the integer `1` leave it off. The default is `false`. |
| `evaluator` | no | Which registered evaluator to use. Defaults to `"llm"`. |
| `currency`, `maxHoursSaved`, `maxLoadedRate` | no | Set the currency and upper bounds for hours and rate. See the full schema for defaults. |
| `experimentalReportEstimates` | no | Leave unset or `false` to keep the estimate local (`reportability_status: "candidate"`). With reporting on, Revenium still receives the outcome and provenance. Set to `true` to allow eligible values (`reportability_status: "reportable"`). Model estimates (`MODEL_ESTIMATED`) also require `reportModelEstimates`. |
| `reportModelEstimates` | no | Set this to the literal JSON boolean `true` together with `experimentalReportEstimates: true` to report model estimates. Without a rate card, revenue card or confirmation, these are the only estimates available. `revenium jobs roi` gives them the same weight as measurements. |
| `studyId`, `studyVersion` | no | To reference an impact study (EGV-12/EGV-13) on every assessment, supply a nonempty string ID and an integer version >= 1. If either is missing, the skill records neither. A study reference never changes the assessment's `evidence_class`. |
| `costs` | no | For each job type, supply an object of non-AI costs (`human_review`, `rework_or_error`, `handoff`, `training_or_change`). The skill subtracts them from `estimated_value` to calculate `net_value`. It records an explicit `0` differently from a missing category. No fleet-wide default applies. Job types without configured costs get no net value. Run `costs-status.sh` to list those classified job types. See the full schema for details. |

The LLM produces an unverified model estimate. [How it works](how-it-works.md#llm-outcome-value-evaluation-experimental)
explains how Revenium combines that estimate with metered cost to display ROI.
[Job value and ROI](value-and-roi.md) explains when the evaluator abstains, how it
calculates value and what it records and sends. It also covers troubleshooting.
[Job value: a practical overview](value-overview.md) walks through a software engineering
team's configuration.

[`references/config-schema.md`](../skills/revenium/references/config-schema.md)
documents `net_value`, cost coverage, the six `economic_mechanism` values and why the
skill never reports an ROI ratio.

### Opt-in surfaces and how they compose (D-09, EGV-23)

With `reportToRevenium` on, you can report outcomes and provenance without sending the estimated value. Enable evaluation and leave estimate reporting off.

| Setting | Effect |
|---|---|
| `enabled` | Whether evaluation happens at all. |
| `experimentalReportEstimates` | Whether Revenium may receive the calculated value. |
| `reportModelEstimates` | Whether to report model estimates. Requires `experimentalReportEstimates`. |
| `boundaries` | Selects the implementation for classification, valuation or evidence. |
| `costs` | Which non-AI costs to subtract from the estimate. |
| `studyId` / `studyVersion` | Links an impact study without changing the assessment's evidence class. |

Metering and deterministic budget enforcement can continue if evaluation fails (EGV-22).
For compatibility, existing installations keep the same field names: `enabled`
and `experimentalReportEstimates`.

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

Put `boundaries` at the top level of `config.json`, alongside `llmOutcomeEvaluation`. If
you nest it inside `llmOutcomeEvaluation`, the resolver silently uses the defaults.

The classifier plugin has six contracts with separate registries (EGV-01). `classification` selects one implementation for task labels and job inference. Choose `valuation` and `evidence` independently. If you omit a setting or supply an empty or unknown name, the resolver uses the built-in implementation for that contract.

Keep the output and outcome assessment selector at `llmOutcomeEvaluation.evaluator` for
compatibility with existing configurations.

The full schema, including the shipped non-LLM classifier fixture, is in
[`references/config-schema.md`](../skills/revenium/references/config-schema.md).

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

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_MODEL_ALIASES` | *(empty)* | Supply comma-separated `alias=provider/model` pairs such as `model-default=anthropic/claude-sonnet-5-5`. The reporter matches aliases case-insensitively and sends the target model as `--model`. It uses the `provider/` prefix for `--provider` or infers the provider from the target name if you omit the prefix. `--model-source` retains the provider Hermes recorded. The reporter ignores malformed pairs, including targets with an empty value on either side of `/`. |

If a gateway such as LiteLLM serves `model-default`, Hermes records the alias as the
model and `custom` as the provider. Revenium can't price that combination. Update the
alias mapping whenever the gateway changes the underlying model. Previously reported
completions keep their original names.

### Paths

| Variable | Default |
|---|---|
| `HERMES_HOME` | `~/.hermes` |
| `REVENIUM_STATE_DIR` | `${HERMES_HOME}/state/revenium` |

### Timing

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_CRON_SETTLE_SECONDS` | `600` | Seconds from session start to wait for classification. Set this above the longest expected job inference time. Once cron reports a completion without a job link, it can never add one. For running sessions without a marker, see `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`. |
| `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS` | `7200` | With a healthy registered classifier, cron waits longer for a marker if the session is running or ended less than one settle window ago. The cap starts at session start. The classifier runs at the end of the first turn, so a long turn can exceed `REVENIUM_CRON_SETTLE_SECONDS`. Until the turn ends or the cap expires, budget rules cannot halt the turn based on that unreported spend. Cron also holds a subagent's spend until the root job marker arrives or the same cap expires, measured from the root session's start. That delay lets cron include delegated work in the job cost even if the subagent finishes first. At the cap, cron reports usage without the missing link. `0` disables both holds. Metering-only installations keep their usual timing. |
| `REVENIUM_JOBS_STALE_SECONDS` | `600` | Seconds before an open job becomes stale. This also limits how long subagent completions wait for root job creation before reporting without a link. After a job closes, the same window limits links from auxiliary rows and later turns of a classified session (carried rows) once the session ends. |
| `REVENIUM_OPEN_SESSION_MAX_IDLE_SECONDS` | `86400` | While `ended_at` is unset, cron holds a `CANCELLED` outcome because the classifier uses it for uncertain results. After this many idle seconds, cron treats the session as abandoned and reports the outcome. Idle time starts at `last_activity_at` if present, otherwise at session start. `0` disables the hold. For an open classified session, this setting also limits how long after a job outcome a later turn (carried row) can link to the job. That window never falls below `REVENIUM_JOBS_STALE_SECONDS`, even at `0`. |
| `REVENIUM_MARKER_RETENTION_DAYS` | `30` | Age at which `prune-markers.sh` will remove a marker file. |
| `REVENIUM_CRON_LOOP_COUNT` | `1` | `install-cron.sh --interval-seconds` sets how many times the reporters run each minute. |
| `REVENIUM_CRON_LOOP_SLEEP_SECONDS` | `0` | Pause between those iterations. |

### Event metering

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_EVENT_METERING_MODE` | `shadow` | `shadow` computes rows locally. `live` sends them to Revenium. |
| `REVENIUM_LEGACY_COMPLETIONS` | `enabled` | `enabled` reports session deltas. `disabled` stops that reporter. |
| `REVENIUM_DRAIN_STALE_SECONDS` | `604800` | When an open session counts as drained. Sets the minimum wait for cutover. See [How it works](how-it-works.md#event-driven-metering-the-v15-path). |

Setting `REVENIUM_EVENT_METERING_MODE=live` alone does not complete the cutover. [Event metering](event-metering.md)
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

Both modes send Slack member IDs and webhook tokens verbatim so you can map them back to
people. Only the `email` source changes. If you switch from plaintext to obfuscated
after reporting usage, each email address gets two permanent subscriber keys. Earlier
rows keep the address and later rows use the hash. You can't amend the earlier rows. The
skill warns once per installation but doesn't block the change. See [Subscriber
attribution](subscriber-attribution.md) for the limits of an unsalted hash.

### Outcome timeline metrics

With reporting on and a CLI that advertises `jobs outcome-metrics`, cron can append a reportable assessment's value, hours saved, confidence and completed-job count to the job's Outcome timeline.

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Maximum jobs processed per tick. `0` disables the stage. |
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Tracks metrics already sent to prevent duplicate appends. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Prevents concurrent runs from appending the same metrics. |

The stage validates the job type's economics contract before appending anything. It creates
a default contract only when none exists and never replaces an operator-managed contract.
See [Outcome timeline metrics](value-and-roi.md#outcome-timeline-metrics) for the metric keys,
failure behavior and append limitations.

### Housekeeping

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_LOG_MAX_BYTES` | `52428800` | Size at which the metering log is truncated in place. |
| `REVENIUM_LOG_KEEP_BYTES` | `2097152` | Bytes to retain from the end of the log after truncation. |
| `REVENIUM_PAGE_BATCH_SIZE` | `500` | Records per page for Revenium CLI reads. |

### Credentials

`install.sh --non-interactive` and the `revenium` CLI read `REVENIUM_API_KEY`, `REVENIUM_TEAM_ID`, `REVENIUM_TENANT_ID` and `REVENIUM_OWNER_ID`. For an interactive skill install, use `revenium config set`. See
[Credentials](installation.md#credentials-all-four-required).
