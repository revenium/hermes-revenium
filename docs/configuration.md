# Configuration

[← Documentation index](README.md)

Keep skill settings in `~/.hermes/state/revenium/config.json`. Use `revenium config set`
to store credentials in `~/.config/revenium/config.yaml`. The Revenium CLI manages that
file. The skill never reads or writes it directly.

Consent comes first. Nothing in this page takes effect for a capability whose consent is off. See [Privacy and consent](privacy.md). The Hermes plugin keeps its own settings and credentials in Hermes (`hermes plugins config revenium`) and reads `config.json` for everything else on this page.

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
| `ruleIds` | yes | IDs of the rules this installation manages through `revenium guardrails budget-rules`. `setup-guardrails.sh` writes them on setup. Cron writes them on the first tick of a legacy upgrade. |
| `organizationName` | no | The reporter passes `--organization-name` to attribute transactions to an organization. |
| `autonomousMode` | no | When `true`, a blocked rule halts the agent and sends a notification. |
| `notifyChannel` | autonomous only | Hermes messaging channel for halt notifications: `slack`, `discord`. |
| `notifyTarget` | autonomous only | Channel-specific target: `channel:<id>`, `user:<id>`, `@username`. |
| `auxMetering` | no | Set this to the string `"disabled"` to stop auxiliary usage metering. The environment variable `REVENIUM_AUX_METERING` takes precedence. |

An upgraded host keeps its legacy `alertId` field, but nothing reads it. See
[Guardrails migration](migration-guardrails.md).

### LLM outcome evaluation (experimental)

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
| `enabled` | no | Only the literal JSON boolean `true` enables evaluation. The string `"true"`, the integer `1` and other truthy values leave it off. If `false` or absent (the default), metering continues unchanged. |
| `evaluator` | no | Which registered evaluator to use. Defaults to `"llm"`. |
| `currency`, `maxHoursSaved`, `maxLoadedRate` | no | Bounds on the estimate. See the full schema for defaults and behavior when exceeded. |
| `experimentalReportEstimates` | no | When evaluation is enabled, leave this unset (the default) or set it to `false` to keep the estimated value local (`reportability_status: "candidate"`). Revenium still receives the outcome and provenance. The literal JSON boolean `true` also sends the value for eligible evidence classes (`reportability_status: "reportable"`). A model estimate (`MODEL_ESTIMATED`) also requires `reportModelEstimates` to be `true`. |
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

To calculate an estimate without sending its value to Revenium, enable evaluation
and leave estimate reporting off. Revenium still receives the outcome and provenance.

| Surface | Governs |
|---|---|
| `enabled` | Whether evaluation happens at all. |
| `experimentalReportEstimates` | Whether Revenium may receive the calculated value. |
| `reportModelEstimates` | Whether to report model estimates. Requires `experimentalReportEstimates`. |
| `boundaries` | Which registered implementation serves each pluggable contract (classification, valuation, evidence). |
| `costs` | Which non-AI costs to subtract from the estimate. |
| `studyId` / `studyVersion` | Reference an impact study; referencing one never changes an assessment's own evidence class. |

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

The classifier plugin has six contracts, each with its own registry (EGV-01). Use
`boundaries` to select registered implementations by name. `classification` handles both
task labels for individual turns and job inference across turns. `valuation` and
`evidence` have separate registries. If you omit the object or a field, leave a name
empty or mistype it, the resolver uses the built-in implementation for that contract.
Classification continues.

Keep the output and outcome assessment selector at `llmOutcomeEvaluation.evaluator` for
compatibility with existing configurations.

The full schema, including the shipped non-LLM classifier fixture, is in
[`references/config-schema.md`](../skills/revenium/references/config-schema.md).

## Environment variables

`scripts/common.sh` defines the defaults below. At the start of each tick, cron sources
`~/.hermes/state/revenium/env` if it exists.

### Identity

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_AGENT_NAME` | `Hermes` | The AGENT dimension. Fleet installs set `Hermes-<profile>` per profile. |
| `REVENIUM_SQUAD_NAME` | *(empty)* | The SQUAD dimension, meant to span agents. The empty default preserves backward compatibility. |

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
| `REVENIUM_CRON_LOOP_COUNT` | `1` | Iterations per cron tick, for sub-minute cadence. `install-cron.sh --interval-seconds` sets this. |
| `REVENIUM_CRON_LOOP_SLEEP_SECONDS` | `0` | Pause between those iterations. |

### Event metering

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_EVENT_METERING_MODE` | `shadow` | `shadow` computes rows locally. `live` sends them to Revenium. |
| `REVENIUM_LEGACY_COMPLETIONS` | `enabled` | `enabled` keeps the delta reporter billing; `disabled` stops it. |
| `REVENIUM_DRAIN_STALE_SECONDS` | `604800` | When an open session counts as drained. Sets the minimum wait for cutover. See [How it works](how-it-works.md#event-driven-metering-the-v15-path). |

Setting `MODE=live` by itself does not cut over. [Event metering](event-metering.md)
explains why.

### Auxiliary usage metering

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_AUX_METERING` | `enabled` | `enabled` meters Hermes' auxiliary LLM calls as their own `--operation-type AUX` completions; `disabled` sends none and writes no auxiliary ledger. |

Auxiliary metering defaults to on. Even with unchanged traffic, reported spend rises
because it now includes auxiliary calls. The first tick also reports usage accumulated
before the upgrade. The counters are cumulative and the new ledger starts empty. See
[Auxiliary usage migration](migration-auxiliary-usage.md) for the measured increase and
its limitations.

### Subscriber attribution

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

After reporting a job outcome, cron can append the assessment's value, hours saved,
confidence and completed-job count to the job's Outcome timeline. It skips this step
unless the installed CLI advertises `jobs outcome-metrics`.

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Maximum jobs processed per tick. `0` disables the stage. |
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Local idempotency record for permanent remote appends. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Non-blocking lock around the ledger and append sequence. |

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

`REVENIUM_API_KEY`, `REVENIUM_TEAM_ID`, `REVENIUM_TENANT_ID` and `REVENIUM_OWNER_ID` are
read by `install.sh --non-interactive` and by the `revenium` CLI. They are not a substitute
for `revenium config set` on an interactive host. See
[Credentials](installation.md#credentials-all-four-required).
