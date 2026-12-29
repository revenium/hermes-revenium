# config.json Schema

## Overview

`setup-guardrails.sh` writes `~/.hermes/state/revenium/config.json` (`CONFIG_FILE` in `common.sh`). The worker reads it each time it runs. The profile's `consent.json` controls which operations it may perform. A configured budget or evaluator alone does not grant permission.

## Fields

| Field | Type | Status | Description |
|-------|------|--------|-------------|
| `ruleIds` | array of strings | Active (v1.3) | `setup-guardrails.sh` saves the rule IDs that `guardrail-check.sh` uses to filter the team response. |
| `alertId` | string | Deprecated (v1.2) | Migration keeps this ID and the server-side alert. Remove the alert manually in Revenium if you no longer need it. |
| `autonomousMode` | boolean | Active | Allow an enforcing rule to halt subsequent tool calls. |
| `notifyChannel` | string | Active (required for delivery) | Messaging platform for notifications (e.g. `slack` or `discord`). |
| `notifyTarget` | string | Active (required for delivery) | Recipient on that platform (e.g. `channel:<id>`, `user:<id>` or `@username`). |
| `organizationName` | string | Active (optional) | Organization to pass as `--organization-name`. |
| `auxMetering` | string (`enabled` \| `disabled`) | Active (optional, defaults to `enabled`) | `hermes-report.sh` reads auxiliary model usage such as compression, titles, vision and approvals from `session_model_usage`. Set `disabled` to exclude it. `REVENIUM_AUX_METERING` takes precedence. Invalid values warn once and default to `enabled`. See [Auxiliary usage migration](https://github.com/revenium/hermes-revenium/blob/main/docs/migration-auxiliary-usage.md). |
| `subscriberEmailMode` | string (`plaintext` \| `obfuscated`) | Active (optional, defaults to `plaintext`) | With subscriber attribution enabled, `plaintext` sends email addresses in `--subscriber-id` and `--subscriber-email`. `obfuscated` sends an unsalted SHA-256 digest (`email:<64-hex>`) and omits `--subscriber-email`. Only the `email` source changes. Slack member IDs and webhook tokens remain unchanged. `REVENIUM_SUBSCRIBER_EMAIL_MODE` takes precedence. Invalid values warn once and fall back to `plaintext`. Changing modes after reporting permanently splits each email identity across two keys. The warning does not prevent the split. See [Subscriber attribution](https://github.com/revenium/hermes-revenium/blob/main/docs/subscriber-attribution.md). |

## ruleIds

`ruleIds` replaced `alertId` in v1.3. `guardrail-check.sh` uses the list to exclude rules it can identify as belonging to other profiles. It keeps rules whose IDs it cannot resolve. An empty or missing list does not filter the team response. Do not clear the array to disable enforcement. Revoke `enforceBudgets` instead.

## alertId (Deprecated v1.2)

`alertId` identifies a v1.2 or earlier budget alert. The v1.3 migration writes
`ruleIds` but leaves `alertId` and the server-side alert intact. Delete the alert
manually in the Revenium UI if you no longer need it.

## autonomousMode

With `enforceBudgets` consent and `autonomousMode: true`, the worker records `halted: true` for an enforcing rule in `block` unless you already cleared that rule for the current window. An active pre-tool hook blocks subsequent calls. If `autonomousMode` is missing or `false`, the worker records breaches without halting the agent.

## notifyChannel and notifyTarget

Set `notifyChannel` to the messaging platform (e.g. `slack` or `discord`) and `notifyTarget` to its recipient (e.g. `channel:C0123456789`, `user:<id>` or `@username`). The worker uses these settings for halt and shadow notifications. A missing target can prevent notification without preventing a halt.

## organizationName

Set `organizationName` to the organization you want Revenium to credit. If you omit it, the reporter leaves `--organization-name` off `revenium meter completion`.

---

# guardrail-status.json Schema

## Overview

With `enforceBudgets` permission, `guardrail-check.sh` writes `~/.hermes/state/revenium/guardrail-status.json` (`GUARDRAIL_STATUS_FILE` in `common.sh`). Check `lastChecked` before relying on it. The hooks (`pre_llm_call.sh` and `pre_tool_call.sh`) and the `SKILL.md` fallback read this snapshot.

## Top-Level Fields

| Field | Type | Present when | Description |
|-------|------|--------------|-------------|
| `halted` | boolean | Always | The worker found an enforcing, unacknowledged block with autonomous mode on. |
| `haltedAt` | string (ISO-8601) | `halted: true` only | When this halt began. Clearing it removes the timestamp. |
| `haltedRule` | object | `halted: true` only | The rule the hooks use in the halt message. |
| `autonomousMode` | boolean | Always | Value at the last check. |
| `lastChecked` | string (ISO-8601) | Always | Time of the last recorded check. |
| `rules` | array | Always | Rule states at that check. |
| `clearedWindows` | object | Always after a check | Maps cleared rule IDs to window keys. A different `windowKey` ends the acknowledgment. |

## `rules[]` Fields

| Field | Type | Description |
|-------|------|-------------|
| `ruleId` | string | Revenium rule hash when available. Otherwise the script uses the API rule ID as a string. |
| `name` | string | Rule name as declared in Revenium. |
| `metricType` | string | Metric being enforced (e.g., `TOTAL_COST`). |
| `windowType` | string | Billing window (e.g., `MONTHLY`). Mapped from API `periodType`. |
| `groupBy` | string | Grouping dimension (e.g., `ORGANIZATION`). |
| `currentValue` | number | Current value of the metric. |
| `warnThreshold` | number | Warning threshold. |
| `hardLimit` | number | API `threshold` for a hard limit. |
| `state` | string | `block` if the API sets `breached`, otherwise `warn` if it sets `warnBreached`, otherwise `ok`. |
| `shadowMode` | boolean | A shadow rule can show `block` without halting traffic. Defaults to `false`. |
| `lastChecked` | string (ISO-8601) | Time of the last update. |
| `windowKey` | string | Identifies the period that `clear-halt.sh` acknowledges. An empty key cannot preserve a clear across checks. |

### shadowMode

When `shadowMode` is `true`, the rule cannot set `halted` to `true`. If it
breaches `hardLimit`, dashboards and analytics still show `state: "block"`.
Test the rule against real traffic before turning off server-side `shadowMode`
(`revenium guardrails budget-rules update <id> --shadow-mode=false`).

When a rule first appears in shadow `block`, the worker attempts one `[shadow]` notification through Hermes if you configured a recipient. It stays silent while the rule remains in that state.

## `haltedRule` Extension (D-04)

`guardrail-check.sh` selects the first blocked rule in the resulting `rules[]` that is neither in shadow mode nor already cleared for this window. The hooks and `SKILL.md` use that `haltedRule` for the message. The worker omits it when `halted` is `false`.

`haltedRule` contains `ruleId`, `name`, `metricType`, `windowType`, `currentValue` and `hardLimit`. Read `rules[]` for `groupBy`, `warnThreshold`, `state` and `lastChecked`.

## `llmOutcomeEvaluation` (v1.5, opt-in, experimental)

To estimate job value, grant `classifyTasks` and `estimateJobValue` and set `llmOutcomeEvaluation.enabled` in `config.json`. Evaluation defaults to off. The built-in evaluator can send session excerpts to the configured model provider even if you withhold the estimate from Revenium.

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
    },
    "rateCard": {
      "backend_engineer": 150,
      "support_specialist": 45
    }
  }
}
```

| field | default | purpose |
|---|---|---|
| `enabled` | `false` | Only the JSON boolean `true` enables evaluation. `"true"`, `1` and `"yes"` leave it off. |
| `evaluator` | `"llm"` | Registered evaluator name. |
| `currency` | `"USD"` | Reject assessments that use a different ISO 4217 currency. |
| `maxHoursSaved` | `40` | Upper bound on the estimated hours saved. |
| `maxLoadedRate` | `500` | Upper bound on the assumed loaded hourly rate. |
| `rateCard` | absent | Maps role names to amounts. Select `rate_card_valuation_fixture` to use the matching amount instead of `hours x rate`. The names also guide the evaluator. |
| `revenueCard` | absent | Maps operator-selected identities to booking values. Use `revenue_card_valuation_fixture` with `revenueCardKey`. |
| `revenueCardKey` | `""` | Selects a card entry for this host. |
| `maxRevenueValue` | absent | Optional ceiling for approved operator-only mechanisms. |
| `experimentalReportEstimates` | `false` | Set to JSON `true` to allow reporting for eligible evidence classes. It does not control computation. |
| `reportModelEstimates` | `false` | Also set this to JSON `true` to report `MODEL_ESTIMATED` values. |
| `studyId` | `""` | References an `ImpactStudyResult` without changing the assessment's `evidence_class`. |
| `studyVersion` | `0` | Supply a positive integer with a nonblank `studyId`. If either is missing or invalid, both revert to their defaults. |
| `costs` | `{}` | For each job type, set any of `human_review`, `rework_or_error`, `handoff` or `training_or_change` (`COST_CATEGORIES`). No fleet default applies. A supplied `0` counts as known. Missing, nonnumeric, boolean or negative inputs count as unknown and do not enter the calculation. |

### Rate card and revenue card (ROI-05, ROI-06, ROI-07, ROI-08)

Put `rateCard`, `revenueCard`, `revenueCardKey` and `maxRevenueValue` inside `llmOutcomeEvaluation`, alongside `costs` and `maxHoursSaved`. Select the valuation in `boundaries` at the top level of `config.json`.

A misplaced card produces no warning. The resolver can fall back to `hours x rate` without using your prices. On one host, a top-level `rateCard` left 85 sessions without the intended pricing (Phase 53).

#### `rateCard`

Map each role to its approved hourly rate. With `boundaries.valuation` set to `"rate_card_valuation_fixture"`, a match on `assumptions.inferred_role` (e.g. `"backend_engineer"`) uses the amount itself as the value. The record keeps the hours assumption but does not multiply by it. The evidence class is `CUSTOMER_CONFIGURED`.

Approving a rate does not establish hours worked.

The evaluator asks the model to copy a role from the card exactly or omit it. It shows case variants ("Backend Engineer" vs "BACKEND ENGINEER") once if the amounts match and separately if they differ. Lookup still accepts each spelling.

List the most important roles first. The prompt drops whole entries that exceed its size limit and logs how many it omitted. It skips keys the validator would change because of length, a pipe or a newline. Without a configured card, the evaluator uses the learned roles below.

##### The learned role card (no `rateCard` configured)

Without `rateCard`, the built-in `llm` evaluator learns role names from prior answers.

The installer seeds `role-taxonomy.json` (`ROLE_TAXONOMY_FILE` in `common.sh`) in the state directory without replacing an existing file. Only the classifier plugin maintains it. Without a seed it starts empty.

The prompt lists the most frequently used names first, up to about 2 KB in whole entries. The model should copy a matching name or propose a short title. The plugin collapses whitespace, limits names to 60 characters and discards invalid or trivial names such as `n/a` and `AI agent`. A case-insensitive match changes `senior software engineer` to the stored `Senior Software Engineer` in the marker, sidecar and any reported role. After 200 roles the plugin can still use new names without saving them.

For each role and currency, the plugin keeps the last 20 accepted `assumed_loaded_rate` observations. After three observations in the configured currency, the prompt shows the median (e.g. `typical rate so far: N USD/hour`). This can reinforce early guesses. The usual rate and hours limits still apply.

The median only guides the prompt. It never enters `config.json` or changes validation, valuation, `evidence_class` or `reportability_status`. An LLM estimate remains `MODEL_ESTIMATED`. A configured `rateCard`, disabled evaluation or a different evaluator turns off both reads and writes to the learned card.

#### `revenueCard`

Choose the agent, profile or squad name yourself. The model cannot supply that key. Set `boundaries.valuation = "revenue_card_valuation_fixture"` and use `revenueCardKey` to select an entry:

| entry field | required | notes |
|---|---|---|
| `grossPerJob` | yes | Approved amount per completed booking. Use a finite positive number. |
| `attributionFraction` | no | Finite number from 0 through 1 inclusive. See `0.0` below. |
| `attributionBasis` | required whenever `attributionFraction` is present | Explain the fraction in at most 500 serialized bytes. |

Supply both `attributionFraction` and `attributionBasis` or omit both. The evaluator abstains if you supply just one. `correct-assessment.sh --attribution-fraction` also requires its companion flag.

With both fields set, `estimated_value` is `grossPerJob × attributionFraction`. The skill does not separately log the gross amount or copy it into an assessment, `meter` arguments or `--metadata`. The attribution fraction and basis can accompany a reported value, so a recipient may be able to infer the gross amount. See the Attribution section of `docs/reference/value-and-roi.md` (D-09).

`0.0` is a valid fraction but yields `0.00`, below the required positive minimum. The job reports only its outcome. If you mean "this work is attributed nothing", omit the entry.

The configured amount estimates the value of a completed booking. It does not establish actual revenue.

```json
{
  "llmOutcomeEvaluation": {
    "revenueCard": {
      "front-desk-agent": {
        "grossPerJob": 320,
        "attributionFraction": 0.15,
        "attributionBasis": "15% per policy REV-2024-03; agent-initiated chat, no prior web session"
      }
    },
    "revenueCardKey": "front-desk-agent"
  }
}
```

#### `revenueCardKey`

Set this non-empty string in configuration to select the entry for this host. The resolver never uses model output as the key. With multiple entries and no matching key, it falls back to `hours x rate`.

#### `maxRevenueValue`

This ceiling applies only when a valuation implementation returns the operator-only mechanism it registered. A missing or invalid `maxRevenueValue` leaves the limit at `round(maxHoursSaved x maxLoadedRate, 2)`.

`maxRevenueValue` separates the revenue ceiling from the labor ceiling. Without
it, pricing a booking above the labor ceiling would require increasing
`maxLoadedRate`, which would also raise the limit for non-revenue jobs on the
host.

#### The multi-profile fence

If the skill cannot determine which profile owns a session on a multi-profile
host, revenue valuation abstains instead of using the root `config.json` card.
Other configuration errors fail open to the built-in derivation, but profile
ambiguity fails closed because the root card may belong to a different operator.
Non-revenue sessions are unaffected.

### Economic mechanisms (EGV-05)

An assessment can name one of six `economic_mechanism` values:

- `labor_substitution`
- `augmentation_capacity_expansion`
- `newly_enabled_work`
- `quality_decision_improvement`
- `risk_avoidance`
- `incremental_revenue`

The evaluator can select only the first three. `_resolve_economic_mechanism` checks `EVALUATOR_MECHANISMS`, not the full `ECONOMIC_MECHANISMS` set. An unknown or operator-only answer resolves to `unknown` and the assessment makes no mechanism claim.

An operator can file any of the six with `correct-assessment.sh --mechanism`. A valuation implementation can also declare an operator-only mechanism in `register()` and return that same mechanism for a job. For example, `revenue_card_valuation_fixture` declares `incremental_revenue`. See `skills/revenium/plugins/revenium-classifier/valuation.py`.

### Net value and cost coverage (EGV-14, EGV-15)

`net_value` subtracts the supplied costs from `estimated_value`. The gross estimate and schema version stay unchanged.

The record lists included costs, known zeros, unknowns and deliberate exclusions in a fixed order. It must identify a partial net as partial (EGV-15).

The skill excludes `metered_ai_cost` because Revenium already has that cost. Subtracting it locally would count it twice if Revenium also deducted it.

The skill reports values and cost information rather than an ROI ratio. A `$0.00` cost therefore needs no local division. See [`job-declaration.md`](job-declaration.md) for cost reconciliation.

Evaluation fails closed if `config.json` is missing, unreadable or malformed. A missing `guardrail-status.json` fails open so it does not block work.

The evaluator checks hours and rate separately. If either falls outside the limits, it abstains and the job still reports its status.

The LLM-only result is an unverified model estimate. See [`job-declaration.md`](job-declaration.md) for the meaning of `MODEL_ESTIMATED`.

### Reporting the estimate's value (EGV-18)

Evaluation and reporting require separate decisions. With the default evidence policy, an estimate stays in the local job-assessments sidecar as a `candidate` unless `experimentalReportEstimates` is the JSON boolean `true` and the evidence qualifies. With `reportToRevenium` consent, the reporter can still send status and provenance (`basis.evidence`, `estimator.name`, `estimator.model` and `estimator.versions` in `schema_version` 2 `--metadata`). It omits `value`, `basis.role`, `basis.hours_saved` and `basis.hourly_rate` for candidates.

Only `reportable` estimates qualify for value reporting. Abstentions never qualify. Filing a correction with `correct-assessment.sh` explicitly sends the correction independently of the estimate settings.

#### The evidence-class gate on top of this flag (Phase 53, ROI-01)

With `experimentalReportEstimates: true`, the default policy accepts `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`, `CUSTOMER_CONFIGURED` or `CUSTOMER_CONFIRMED`. A value from the LLM alone (`"evaluator": "llm"`) carries `MODEL_ESTIMATED` and needs the extra permission below.

Changing the accepted set requires code review. `revenium jobs roi <id>` does not display `evidence_class`, `evaluator` or `confidence`. Readers can mistake a model estimate for a measurement. See [`docs/reference/claim-distinctions-and-evidence-boundaries.md`](https://github.com/revenium/hermes-revenium/blob/main/docs/reference/claim-distinctions-and-evidence-boundaries.md#the-product-truth-boundary) and the requested CLI changes in [`docs/records/roi-read-surface-ask.md`](https://github.com/revenium/hermes-revenium/blob/main/docs/records/roi-read-surface-ask.md).

#### Opting model estimates in (`reportModelEstimates`)

Set both `reportModelEstimates` and `experimentalReportEstimates` to JSON `true` inside `llmOutcomeEvaluation` to allow `MODEL_ESTIMATED` values. The classifier marks eligible estimates `reportable`. `hermes-report.sh` sends the outcome value and `outcome-metrics-report.sh` appends it to the Outcome timeline. Both scripts recheck the flags before sending a model estimate. Turning either off withholds pending model values, including queued timeline entries. The outcome check reads this profile's own `config.json`; a session another profile owns is never reported here.

This exception applies only to `MODEL_ESTIMATED`. Invalid classes, estimates of causal effects and abstentions remain ineligible. The metadata still identifies the source as `basis.evidence: MODEL_ESTIMATED`.

Both reporters read the older `MODEL_ESTIMATED_DEMO` label as `MODEL_ESTIMATED` without changing the sidecar. The same checks apply.

Enable this only if you accept that `revenium jobs roi` displays model estimates
and measurements without distinguishing them.

### Operator visibility (Phase 39, ROI-14)

`diagnose.sh` shows the profile's evaluation setting, selected evaluator and results from `revenium-metering.log`: `deferred`, `wedged` for an aging deferral and `reported`. Look in the Hermes logs under `revenium_classifier` for `evaluated`, `abstained`, `invalid` and `timed-out`. The diagnostic names that logger but does not display its entries.

## Opt-in surfaces and how they compose (D-09, EGV-23)

`llmOutcomeEvaluation` and `boundaries` are experimental. Configure each part separately:

| Surface | Governs |
|---|---|
| `enabled` | Run the evaluator with consent. |
| `experimentalReportEstimates` | Allow eligible values to accompany outcomes. |
| `reportModelEstimates` | Include `MODEL_ESTIMATED` only with `experimentalReportEstimates`. |
| `boundaries` | Select implementations for classification, valuation and evidence. |
| `costs` | Subtract configured costs from the estimate. |
| `studyId` / `studyVersion` | Reference an impact study without changing the evidence class. |

Turning off evaluation must not disable metering or budget enforcement (EGV-22). Keep the existing key names for compatibility.

## `boundaries` (v1.6, optional, experimental)

You can choose implementations for three of the six plugin contracts: `classification` (both `task_type` and job inference), `valuation` and `evidence`. The remaining contracts cover cohort impact and reporting. They have no selectable implementation.

Put `boundaries` at the top level of `config.json` beside `llmOutcomeEvaluation`. If you nest it inside `llmOutcomeEvaluation`, the resolver silently uses the built-in implementations.

```json
{
  "boundaries": {
    "classification": "llm",
    "valuation": "hours_times_rate",
    "evidence": "config_opt_in"
  }
}
```

| field | default | purpose |
|---|---|---|
| `classification` | `"llm"` | Selects both task labeling and job inference (`classification.py`). `keyword_classification_fixture` uses deterministic rules without a model call. |
| `valuation` | `"hours_times_rate"` | Defaults to `hours x rate`. `rate_card_valuation_fixture` uses a role amount and `revenue_card_valuation_fixture` uses a configured booking value. Neither replaces the evaluator. |
| `evidence` | `"config_opt_in"` | Determines whether an assessment qualifies for reporting. `confirmation_workflow_evidence_fixture` models explicit customer confirmation. |

A missing, blank or unregistered name selects the built-in default. A misspelled classifier name can therefore trigger an LLM call.

Keep the outcome evaluator setting at `llmOutcomeEvaluation.evaluator` (`evaluators.py`).

---

# Job Assessment Sidecar (Phase 42)

## Overview

The classifier writes each accepted `JobAssessment` to `${STATE_DIR}/job-assessments/<sanitized_job_id>.jsonl` (`JOB_ASSESSMENTS_DIR` in `common.sh`). The job marker in `markers/<sid>.jsonl` keeps its nine-key `assessment` summary. `hermes-report.sh` uses the sidecar, not the summary, to set `--outcome-value`, `--outcome-currency` and `--metadata` (see [`value-and-roi.md`](https://github.com/revenium/hermes-revenium/blob/main/docs/reference/value-and-roi.md) for the `schema_version` 2 mapping). Without a usable record, the reporter sends status without value flags.

Each line holds one JSON record. The classifier writes `job_assessment` immediately
after evaluation, before the job marker. A crash between writes leaves an orphan
sidecar but preserves the assessment. An operator can append a `correction` with
`correct-assessment.sh`. The reader scans the whole file and uses the last matching
job id, so the `correction` supersedes the original. The writer rejects lines over
8,192 bytes and the reader skips them.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `REVENIUM_JOB_ASSESSMENTS_DIR` | `${STATE_DIR}/job-assessments` | Directory for assessment files. |
| `REVENIUM_ASSESSMENT_RETENTION_DAYS` | `90` | Prune by file modification time. The longer window allows corrections after the default 30-day marker retention period (`MARKER_RETENTION_DAYS`). |
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Track permanent `jobs outcome-metrics` appends by job ID, metric key and `recordedAt`. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Nonblocking lock for reading, appending and updating the ledger. |
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Maximum jobs per run. Set `0` to disable outcome metrics. |

`common.sh` defines these defaults.

`outcome-metrics-report.sh` reads only current, reportable records whose `kind` is
`job_assessment`. It appends `estimated_value` (`MONEY`), `hours_saved` (`DURATION`),
`assessment_confidence` (`SCORE`) and the job type's declared `COUNT` unit metric. Operator
`correction` lines remain authoritative for `jobs outcome-update` but are not replayed into
the Outcome timeline.

## `correct-assessment.sh` operator flags

Run `correct-assessment.sh` manually. Cron never calls it. The script rejects invalid flags. Unless you use `--dry-run`, it saves a local correction before calling `jobs outcome-update`. If delivery fails, the local entry remains and you must retry manually. The reason and any attribution basis can reach Revenium. Length limits do not redact sensitive text.

| Flag | Required | Notes |
|------|----------|-------|
| `--job-id` | always | Identify the job to correct. |
| `--reason` | always | Explain the change. The script limits the reason to 500 serialized bytes. |
| `--value` | unless `--mechanism` is given | Base estimate. |
| `--currency` | whenever `--value` is given | One of USD, EUR, GBP, CAD, AUD, JPY, CHF. |
| `--value-low` / `--value-high` | no | Both default to `--value`. Neither works without it. |
| `--mechanism` | no | Use one of the six exact names. The script trims surrounding whitespace but rejects `--mechanism ""` and case changes. |
| `--attribution-fraction` | no | Use a finite number from 0 through 1 inclusive. Requires `--value` and `--attribution-basis`. |
| `--attribution-basis` | whenever `--attribution-fraction` is given | Supply text with the fraction. The same limit applies as for `--reason`. |
| `--dry-run` | no | Preview without filing a local or remote correction. |

A mechanism-only correction omits value fields. `prior_value_*` in the sidecar and `prior` in `schema_version` 2 `--metadata` identify the previous amounts.

The script records the attribution fraction and basis without applying the fraction to your amount. See `docs/reference/value-and-roi.md` in the repository.
