# Job value and ROI

[← Documentation index](../README.md) · [Short version →](../value-overview.md)

> **Experimental and off by default.** The default evaluator sends a transcript
> excerpt to your model provider even when the estimate stays local. You can pay
> for two calls if the model omits confidence.

## Contents

1. [What the feature does](#1-what-the-feature-does)
2. [What the number is, and is not](#2-what-the-number-is-and-is-not)
3. [Turning it on](#3-turning-it-on)
4. [The pipeline, end to end](#4-the-pipeline-end-to-end)
5. [The evaluator](#5-the-evaluator)
6. [Validation and abstention](#6-validation-and-abstention)
7. [From assumptions to a value](#7-from-assumptions-to-a-value)
8. [Costs and net value](#8-costs-and-net-value)
9. [The six economic mechanisms](#9-the-six-economic-mechanisms)
10. [The nine evidence classes](#10-the-nine-evidence-classes)
11. [Reportability: computed vs. reportable](#11-reportability-computed-vs-reportable)
12. [The records on disk](#12-the-records-on-disk)
13. [The wire](#13-the-wire)
14. [Corrections](#14-corrections)
15. [Inference locality provenance](#15-inference-locality-provenance)
16. [Operating it](#16-operating-it)
17. [Troubleshooting](#17-troubleshooting)
18. [Limits](#18-limits)
19. [Where each contract lives](#19-where-each-contract-lives)

---

## 1. What the feature does

For a successful job, the default evaluator estimates hours saved and a loaded
hourly rate. The classifier records the assumptions and calculated value in a
local file (the sidecar). For eligible jobs, `revenium jobs outcome` reports the
low estimate. Revenium calculates ROI against metered AI cost. Zero cost yields
null ROI.

## 2. What the number is, and is not

`MODEL_ESTIMATED` is an unverified model estimate. A passing test doesn't tell
you whether anyone deployed the fix or how long an engineer would have spent on it.
The prompt excludes revenue, deal size and downstream effects.

Neither JSON nor table output from `revenium jobs roi <id>` shows `evidence_class`,
`evaluator` or `confidence`. Check `--metadata` in `jobs outcome-history` before
interpreting ROI. See [Claim distinctions](claim-distinctions-and-evidence-boundaries.md#the-product-truth-boundary).

## 3. Turning it on

1. Check the active profile with `hermes revenium status`. Grant `classifyTasks`
   for job inference, `estimateJobValue` for evaluation and `reportToRevenium`
   for automatic delivery. For plugin-managed consent, use `hermes plugins config revenium`
   (`classify_tasks`, `estimate_job_value`, `report_to_revenium`). Hooks and scheduled
   ticks refresh consent even with crontab reporting.
2. For installer-managed consent, run `bash ~/.hermes/skills/revenium/scripts/consent.sh status`.
   `consent.json` controls access until `hermes revenium consent adopt` transfers it.
   An unreadable record grants nothing.
3. Check that exactly one scheduler runs each minute (catalog plugin or cron).
   For standalone installs, verify `revenium-classifier` with
   `bash ~/.hermes/skills/revenium/scripts/plugin-status.sh`. Older CLIs without
   `jobs outcome --outcome-value` and `--outcome-currency` still report status.

Set `llmOutcomeEvaluation.enabled` to literal `true` with both classification and
evaluation consent. Put `boundaries` beside `llmOutcomeEvaluation`:

> ```json
> {
>   "llmOutcomeEvaluation": { "enabled": true },
>   "boundaries": {
>     "classification": "llm",
>     "valuation": "hours_times_rate",
>     "evidence": "config_opt_in"
>   }
> }
> ```

Nested or unknown boundary names can silently select the built-ins shown here.
Verify which implementation runs.

### A worked configuration

Merge into the profile's `~/.hermes/state/revenium/config.json`. Keep your `ruleIds`.
This example withholds model estimates because it omits `reportModelEstimates`.

```json
{
  "ruleIds": ["..."],
  "llmOutcomeEvaluation": {
    "enabled": true,
    "experimentalReportEstimates": true,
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

Use literal JSON booleans for all three switches. `"true"`, `1` and `"yes"` leave them off.

| `llmOutcomeEvaluation` key | Default | Effect |
|---|---|---|
| `enabled` | `false` | Evaluate with consent |
| `experimentalReportEstimates` | `false` | Allow eligible estimates |
| `reportModelEstimates` | `false` | Also allow `MODEL_ESTIMATED` when both reporting switches are on |
| `evaluator` | `"llm"` | Unknown names skip evaluation |
| `currency` | `"USD"` | Must match the assessment: `USD`, `EUR`, `GBP`, `CAD`, `AUD`, `JPY`, `CHF` |
| `maxHoursSaved`, `maxLoadedRate` | `40`, `500` | Reject higher inputs |
| `studyId`, `studyVersion` | absent | Nonempty string and integer ≥ 1, together or neither |
| `costs` | `{}` | Non-AI amounts by job type |

Changes apply on the next classification without a restart. Missing, malformed or
unreadable config disables evaluation. Metering and guardrails operate independently.
A missing `guardrail-status.json` doesn't block work.

### Verifying it took

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Check section 9, `LLM OUTCOME EVALUATION`, for the profile's `enabled=`,
`evaluator=` and cron counters. It doesn't check consent.

## 4. The pipeline, end to end

With all three consents and evaluation enabled, the classifier writes the sidecar
first. A crash before the marker write leaves the assessment intact. The reporter
never recovers a missing, unreadable, oversized or pruned assessment from the marker.
It sends status without value flags.

```mermaid
flowchart TB
    subgraph S["In the Hermes process (classifier plugin)"]
        A["session ends / turn completes"] --> B["job inference<br/>root session only"]
        B --> C{"status == SUCCESS?"}
        C -->|no| N["non-SUCCESS sidecar record<br/>abstention_reason: not_evaluated_non_success<br/>costs + coverage kept, value family absent"]
        C -->|yes| D["LLM evaluation: 512 tokens, 15s per call<br/>6000-char excerpt, one retry for missing confidence"]
        D --> E["_validate_assessment<br/>ordered gates, abstain on any failure"]
        E -->|abstain| F["abstention sidecar record<br/>with its own abstention_reason"]
        E -->|accept| G["derive value, resolve bounds,<br/>net supplied costs"]
        G --> H["sidecar record written FIRST"]
        H --> I["job marker written second<br/>with the frozen assessment summary"]
    end

    subgraph ST["~/.hermes/state/revenium/"]
        SC["job-assessments/&lt;job&gt;.jsonl"]
        MK["markers/&lt;sid&gt;.jsonl"]
        JL["revenium-jobs.ledger"]
    end

    F --> SC
    N --> SC
    H --> SC
    I --> MK

    subgraph C2["cron, once a minute (hermes-report.sh)"]
        J["jobs create<br/>ledger: JOB:id:created"] --> K["outcome stage<br/>re-reads the SIDECAR, never the marker"]
        K --> L["reportability gate + evidence-class allow-list"]
        L --> M["revenium jobs outcome<br/>--outcome-value = value_low<br/>--metadata = the envelope"]
        M --> O["ledger: JOB:id:outcome"]
    end

    subgraph OM["cron, after hermes-report.sh (outcome-metrics-report.sh)"]
        OM1["read reportable job assessments"] --> OM2["validate or create the<br/>job-type economics contract"]
        OM2 --> OM3["revenium jobs outcome-metrics<br/>append four entries"]
        OM3 --> OM4["ledger each<br/>job + metric + recordedAt"]
    end

    SC -.->|last matching line wins| K
    JL -.->|create must be confirmed first| K
    O --> JL
    SC -.-> OM1

    subgraph OP["operator, never cron"]
        P["correct-assessment.sh"] --> SC
        P --> Q["revenium jobs outcome-update"]
    end
```

## 5. The evaluator

Only root sessions (`root_sid == session_id`) infer jobs. With evaluation enabled,
`SUCCESS` qualifies for a call. `FAILED` and `CANCELLED` retain costs and coverage
without a value. Rechecking a cancellation preserves operator corrections.

| Bound | Value | Source |
|---|---|---|
| Max response tokens | 512 | `_EVAL_MAX_TOKENS` |
| Timeout | 15.0 s | `_EVAL_TIMEOUT_SECONDS` |
| Transcript excerpt | Up to 6000 characters. For longer transcripts, the beginning gets about a third of the space and the end gets the rest. | `_EVAL_TRANSCRIPT_LIMIT` |
| Calls per eligible arc | One, plus at most one retry for missing or null `confidence` | `_confidence_omission_retryable` |

For long transcripts, about a third of the excerpt comes from the beginning and
the rest from the end. The classifier retries only for a priced mechanism with
valid hours and rate. It uses the same arguments and validates the new answer
independently. An initial timeout records `timed_out`.

The prompt treats the transcript as data and permits abstention:

> "If the transcript does not support a responsible estimate — the work is unclear, trivial, or you would be guessing — output exactly: null
> Abstaining is a correct and expected answer. Do not invent a number to fill the field."

| Chosen mechanism | Fields the prompt asks for |
|---|---|
| `labor_substitution` | `inferred_role`, `estimated_hours_saved`, `assumed_loaded_rate`, `currency`, `basis` |
| `augmentation_capacity_expansion` | same as above |
| `newly_enabled_work` | `basis` only. This mechanism has no counterfactual human role, so the prompt does not ask for a role, hours, a rate or a currency. |

Every non-null answer requires `confidence` in `[0, 1]`. Without a human alternative,
`newly_enabled_work` records the mechanism but no hours saved or value.

### The evaluator contract

Register a callable in `evaluators.py` with `version` and `evidence_class`.
Return `None` to abstain.

```python
evaluate(job: dict, transcript: str, config: dict) -> dict | None
```

| Name | Evidence class | Makes a model call? |
|---|---|---|
| `llm` (default) | `MODEL_ESTIMATED` | yes |
| `stub` | `MODEL_ESTIMATED` | no; fixed 2.5 h at 150/h |
| `system_of_record_assessment_fixture` | `OUTCOME_OBSERVED` | no; reads hours/rate from `config["systemOfRecord"]` |

The fixture reads configuration, not a live system of record.

## 6. Validation and abstention

For priced work, the first failed check records `rejected` without naming the check.

| # | Gate | Abstains when |
|---|---|---|
| 1 | Mechanism | `economic_mechanism` is unrecognised, absent or one of the three operator-only mechanisms |
| 2 | Numeric | `estimated_hours_saved` or `assumed_loaded_rate` is non-finite, boolean or non-numeric |
| 3 | Bounds | not `0 < hours ≤ maxHoursSaved` or not `0 < rate ≤ maxLoadedRate` |
| 4 | Confidence | absent, non-numeric or outside `[0, 1]` |
| 5 | Value bounds | a *partial* low/base/high set (one or two of the three), a negative bound or reversed ordering |
| 6 | Currency | not in the supported set or not equal to the configured currency |
| 7 | Valuation re-check | the resolved valuation implementation returned a non-numeric amount, a mismatched currency, a negative amount or one above the applicable ceiling |

The ceiling is `maxHoursSaved × maxLoadedRate` unless a positive `maxRevenueValue`
applies to an accepted declared mechanism. Only `hours_times_rate` or an implementation
that delegates to it can return `0.0` through rounding.

| `abstention_reason` | Meaning |
|---|---|
| `unknown_evaluator` | No registered `evaluator` matches the name. None ran. |
| `invalid` | The model's response could not be parsed into an object. |
| `timed_out` | The evaluation call exceeded its timeout or a registered evaluator raised one. |
| `abstained` | The evaluator returned `None`. This includes the model's `null` ("I cannot price this") and some provider errors. Check the log. |
| `rejected` | The response parsed but failed validation. |
| `mechanism_abstains_from_value` | `newly_enabled_work` was selected; the mechanism is recorded and the value family is not. |
| `failed` | The evaluator raised another exception. |
| `not_evaluated_non_success` | A `FAILED` / `CANCELLED` arc. No evaluator was ever called. |

A missing record can indicate a failed sidecar write. Abstentions omit value fields
rather than setting them to null.

## 7. From assumptions to a value

`hours_times_rate` ignores model totals. A registered valuation can substitute
a configured amount.

```
estimated_value  =  round(estimated_hours_saved × assumed_loaded_rate, 2)
```

The default prompt requests no bounds. `bounds_source: "derived"` applies ±15 %
(`DERIVED_BOUND_SPREAD = 0.15`) around `value_base`, floored at zero. This assumed
range can overstate benefit even at `value_low`. Evaluator bounds (`bounds_source: "evaluator"`) require all three nonnegative values in order: `low ≤ base ≤ high`.

| Field or calculation | Fixture value |
|---|---|
| `estimated_hours_saved` | `3.5` |
| `assumed_loaded_rate` | `150.0` |
| `value_base` = 3.5 × 150 | `525.00` |
| `value_low` = 525 × 0.85 | `446.25` (`--outcome-value`) |
| `value_high` = 525 × 1.15 | `603.75` |
| `supplied_costs.human_review` | `25.00` |
| `net_value` = 525 − 25 | `500.00` |

## 8. Costs and net value

The sidecar subtracts configured costs from `estimated_value`. The reporter starts
at `value.reported`, so the fixture's `value.net` is 446.25 − 25 = 421.25.
Both calculations preserve negative results and exclude separately metered AI cost.

| Category | What to include |
|---|---|
| `human_review` | Review of the agent's output by a person |
| `rework_or_error` | Cost of fixing what the agent got wrong |
| `handoff` | Cost incurred after acceptance to put the output into the operating workflow or system of record |
| `training_or_change` | Training staff to use the tool or follow a revised procedure |

Exclude connector development from `handoff`. Costs never come from the evaluator.
Omitting a job type leaves all categories unknown. Unrecognized keys have no effect.

| Input | Record fields | Subtract it? |
|---|---|---|
| A positive number | `supplied_costs` + `cost_coverage.included` | yes |
| Exactly `0` | `supplied_costs` + `included` + `cost_coverage.known_zero` | yes, as a known zero |
| Absent | `cost_coverage.unknown` only | no |
| Malformed: non-numeric, boolean, negative | `cost_coverage.unknown` only | no |

```json
"cost_coverage": {
  "included": ["human_review"],
  "unknown": ["rework_or_error", "handoff", "training_or_change"],
  "excluded": ["metered_ai_cost"]
}
```

Coverage follows declaration order. The reporter omits empty lists.

## 9. The six economic mechanisms

| Mechanism | Who may assert it |
|---|---|
| `labor_substitution` | evaluator or operator |
| `augmentation_capacity_expansion` | evaluator or operator |
| `newly_enabled_work` | evaluator or operator |
| `quality_decision_improvement` | operator only |
| `risk_avoidance` | operator only |
| `incremental_revenue` | operator only |

An absent, invalid or operator-only evaluator choice resolves to `unknown` and
causes abstention. A registered valuation can return its declared mechanism
(e.g. `revenue_card_valuation_fixture` declares `incremental_revenue`).

Operators can declare any mechanism without pricing it. This correction retains
previous amounts only in `prior_value_*` and `prior`:

```
correct-assessment.sh --job-id <id> --mechanism incremental_revenue \
  --reason "confirmed booking, folio 12345"
```

### Attribution

Pass the allocated amount, never the gross, to `correct-assessment.sh`. Supply
`--attribution-fraction` and `--attribution-basis` together with `--value`.
The fraction must be finite and in `[0, 1]`.

```
correct-assessment.sh --job-id <id> --value 102 --currency USD \
  --mechanism incremental_revenue \
  --attribution-fraction 0.15 \
  --attribution-basis "15% per policy REV-2024-03; agent-initiated chat, no prior web session" \
  --reason "confirmed booking, folio 12345"
```

A configured `revenueCard` instead multiplies `grossPerJob` by the optional
`attributionFraction` with `attributionBasis`. Only the product enters the assessment.
The gross stays out of `meter` arguments, metadata and logs. Neither method changes
`evidence_class` or proves causation. Check for overlapping credit before combining jobs.

## 10. The nine evidence classes

These labels have no ranking:

`ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`, `MODEL_ESTIMATED`,
`CUSTOMER_CONFIGURED`, `CUSTOMER_CONFIRMED`, `ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT`,
`EXPERIMENTAL_IMPACT`.

The classifier checks registered declarations in order:
`evidence > valuation > classification > evaluator`. It skips empty declarations
and `MODEL_ESTIMATED`. If none qualify or the first remaining label is invalid,
it records `MODEL_ESTIMATED` with authority `evaluator`. Non-LLM evaluators must
declare their class. Generated answers cannot set it.

## 11. Reportability: computed vs. reportable

With `config_opt_in` and `reportToRevenium` consent:

| `reportability_status` | When | What the reporter can send |
|---|---|---|
| `reportable` | `experimentalReportEstimates` is `true`, the assessment has a value and its class qualifies | Outcome, provenance, `--outcome-value`, `--outcome-currency` and value metadata |
| `candidate` | Any other case, including abstention | Outcome, provenance and supplied costs without the amount or its assumptions |

Eligible classes are `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`,
`CUSTOMER_CONFIGURED` and `CUSTOMER_CONFIRMED`. For `MODEL_ESTIMATED`, enable both
reporting switches at assessment time and keep them on through outcome and timeline delivery. Turning either
off withholds pending model estimates. Turning them on never promotes a `candidate`.
Abstention overrides any evidence policy.

Candidates omit `value`, `basis.role`, `basis.hours_saved` and `basis.hourly_rate`.
Revoking `estimateJobValue` stops new evaluations. Revoke `reportToRevenium` to
stop automatic delivery. Neither retracts past reports or prevents manual corrections.

## 12. The records on disk

### Job markers

`markers/<sid>.jsonl` includes `assessment` only for accepted `SUCCESS` results.
Read with `.get("assessment", {})`. Disabled evaluation leaves markers byte-identical.

```json
{"kind":"job","ts":1756000000.0,"sid":"...","agentic_job_id":"fix_auth_a1b2",
 "job_name":"Fix auth regression","job_type":"bug_fix","status":"SUCCESS",
 "assessment":{
   "estimated_value":375.00,
   "currency":"USD",
   "basis":"engineer time avoided on a repro and fix cycle",
   "assumptions":{
     "inferred_role":"backend engineer",
     "estimated_hours_saved":2.5,
     "assumed_loaded_rate":150.00
   },
   "confidence":0.6,
   "evaluator":"llm",
   "evaluator_version":"1",
   "evidence_class":"MODEL_ESTIMATED"
 }}
```

`basis` and `assumptions.inferred_role` allow 200 and 60 serialized bytes respectively.
String fields replace `|`, newline and carriage return with spaces for the `IFS='|'`
queue. Without a `rateCard`, earlier estimates can suggest roles and rates but
don't set prices.

### Assessment sidecar

In `job-assessments/<sanitized_job_id>.jsonl`, the last matching line wins.
Readers scan the entire file but skip lines over 8192 bytes. Writers refuse them.

| Group | Fields | Present on abstention? |
|---|---|---|
| Identity | `kind`, `ts`, `assessment_id`, `sequence`, `agentic_job_id`, `assessment_schema_version` | yes |
| Job | `job_type`, `taxonomy_version`, `job_started_at`, `job_ended_at` | yes |
| Status | `execution_status`, `output_status`, `acceptance_status`, `adoption_status` | yes; the default evaluator leaves the last three `unknown` |
| Narrative | `candidate_downstream_outcome`, `counterfactual_assumption`, `basis` | yes (clamped to 500 bytes each) |
| Mechanism | `economic_mechanism`, `double_counting_group` | yes |
| Costs | `supplied_costs`, `cost_coverage` | yes; operator input, kept on every path |
| Observation window | `observation_window_start`, `observation_window_end` | yes; defaults to the arc start and end, not a period of observed use |
| Evidence | `evidence_references` (declared empty), `evidence_class`, `evidence_class_authority`, `study_id`, `study_version` | yes |
| Provenance | `evaluator`, `evaluator_version`, `model`, `inference_provider`, `inference_address_class`, `prompt_version`, `policy_version` | yes |
| Trust | `confidence`, `abstention_reason`, `reportability_status` | yes; `confidence` defaults to `0.0` on abstention |
| Value family | `value_low`, `value_base`, `value_high`, `bounds_source`, `currency`, `estimated_value`, `assumptions`, `net_value` | no; absent, not null |

The classifier keeps up to 64 serialized bytes of the response model ID
(e.g. `claude-sonnet-4-5-20250929`) or records `unknown` if unavailable. The registered evaluator supplies its name and version.

### double_counting_group

Check same-session jobs for overlap before summing. First-pass inference folds
extra arcs into one job and keeps the first status. Other sources can produce
multiple jobs. The group neither spans sessions nor allocates shares.

### Jobs ledger

`revenium-jobs.ledger` requires a confirmed create before outcome delivery.
Corrections neither confirm creation nor trigger resends.

| Line | Written by | Meaning |
|---|---|---|
| `JOB:<id>:created:<ts>` | reporter, on 2xx or 409 | The job exists at Revenium |
| `JOB:<id>:outcome:<ts>:<status>` | reporter, on 2xx or 409 | The reporter treats the initial outcome as complete |
| `JOB:<id>:correction:<seq>:<ts>` | `correct-assessment.sh` | The script saved a local revision. This line doesn't confirm delivery. |

### Outcome metrics ledger

Keep `revenium-outcome-metrics.ledger`. It's the only durable deduplication record:

```
OM:<job-id>:<metric-key>:<recordedAt>
```

## 13. The wire

```
revenium jobs outcome <job-id>
  --result SUCCESS|FAILED|CANCELLED
  --quiet
  [--team-id <id>]
  [--outcome-type CONVERTED|UNSUCCESSFUL]
  [--outcome-value <value_low>]     # both value flags, or neither
  [--outcome-currency <cur>]
  [--metadata '<json>']
```

`SUCCESS` maps to `CONVERTED` (a passing test can suffice). `FAILED` and `CANCELLED`
map to `UNSUCCESSFUL`. Only `SUCCESS` qualifies for value flags. The reporter probes
both flags once per tick and sends both or neither.

For `CANCELLED` without a `guardrail-halt-` ID prefix or `interrupted` type, the
reporter adds `outcome_basis: undetermined` and a fixed `failure_reason` explaining
that it found neither a verdict nor a recorded halt. A halt marker requires an
attempted tool call during the halt. Without one, a cancellation can look undetermined.
The CLI lacks `outcomeReason`, so the reason goes in `outcomeMetadata`.
[The render probe](../records/undetermined-outcome-render-probe.md) confirmed the distinction
on one development tenant only. The reference host remains unverified.

### The `--metadata` envelope

`hermes-report.sh` maps sidecar v1 to compact single-line JSON. Only assessment
content adds `schema_version`. Older reports retain flat v1 keys. Key order:
`schema_version`, `source`, `status`, `session`, `failure_reason`, `outcome_basis`,
`corrected`, `correction_sequence`, `value`, `basis`, `costs`, `estimator`, `metadata_truncated`.

Above the reporter's 4096-byte precautionary limit, `metadata_truncated: true`
indicates removal in this order:

| Group | Keys | Removal order if oversized |
|---|---|---|
| Base metering | `schema_version`, `source`, `failure_reason`, `outcome_basis`, `corrected`, `metadata_truncated` | never |
| Value family | `value`, `value.attribution`, `basis.role`, `basis.hours_saved`, `basis.hourly_rate`, `costs` | first |
| Provenance family | `basis.evidence`, `basis.mechanism`, `basis.confidence`, `basis.study`, `estimator`, `session`, `status`, `correction_sequence` | second |

| v2 path | Carries | From the sidecar |
|---|---|---|
| `schema_version` | `2`, whenever assessment content is present | constant |
| `status` | `reportable` or `candidate` | `reportability_status` |
| `session` | the session ID shared by jobs from the same transcript | `double_counting_group` |
| `corrected`, `correction_sequence` | an operator correction and its sequence | `kind`, `sequence` |
| `value.reported` | the exact `--outcome-value` sent; absent when the flag was not sent | the flag |
| `value.low`, `.base`, `.high`, `.currency` | the range and its currency | `value_low`, `value_base`, `value_high`, `currency` |
| `value.net` | `value.reported` less every supplied cost; only when a value was reported and at least one non-zero cost was subtracted | the reporter subtracts costs from `value.reported` instead of copying `net_value` |
| `value.attribution` | `fraction` and `basis`, validated together | `attribution_fraction`, `attribution_basis` |
| `basis.evidence`, `.mechanism` | the evidence class, the economic mechanism | `evidence_class`, `economic_mechanism` |
| `basis.role`, `.hours_saved`, `.hourly_rate` | the model's assumptions | `assumptions` |
| `basis.confidence`, `basis.study` | confidence; study `id` and `version`, both or neither | `confidence`, `study_id`, `study_version` |
| `costs.subtracted`, `.not_counted`, `.known_zero`, `.ai_cost` | supplied costs; unknown or invalid categories; categories configured as zero; the literal `metered_separately` | `supplied_costs`, `cost_coverage` |
| `estimator.name`, `.model`, `.provider`, `.endpoint` | who produced the estimate and where it ran | `evaluator`, `model`, `inference_provider`, `inference_address_class` |
| `estimator.versions` | `prompt`, `taxonomy`, `policy`, `evaluator` | the four version fields |

Even with a rate card, the default evaluator's assumptions can include a model-generated
role and a rate different from the price used. The reporter omits empty groups,
`cost_coverage.included`, `bounds_source`, `evidence_class_authority`,
`candidate_downstream_outcome`, `counterfactual_assumption` and the evaluator's
`basis` sentence.

```json
{"schema_version":2,"source":"test","status":"reportable","session":"g38-sid-002",
 "value":{"reported":446.25,"low":446.25,"base":525.0,"high":603.75,"currency":"USD","net":421.25},
 "basis":{"evidence":"CUSTOMER_CONFIGURED","mechanism":"labor_substitution",
          "role":"senior software engineer","hours_saved":3.5,"hourly_rate":150.0,"confidence":0.8},
 "costs":{"subtracted":{"human_review":25.0},
          "not_counted":["rework_or_error","handoff","training_or_change"],
          "ai_cost":"metered_separately"},
 "estimator":{"name":"llm","model":"unknown","provider":"openrouter","endpoint":"public",
              "versions":{"prompt":1,"taxonomy":1,"policy":1,"evaluator":"v1"}}}
```

The reporter rechecks the sidecar before sending:

| Check | On failure |
|---|---|
| `assessment_schema_version` in the recognised set | Omit both value flags and all assessment metadata |
| `reportability_status` equals `reportable` (or the record is a correction) | Strip the value family |
| `reportability_status` is one of the two known literals | Omit the key |
| `value_low` parses as a float and currency is supported | Drop both flags together |
| `evidence_class` present and inside the nine (absence permitted only on a correction; the old `MODEL_ESTIMATED_DEMO` label is read as `MODEL_ESTIMATED`) | Drop the field and strip the value family |
| `supplied_costs` / `cost_coverage` rebuilt key-by-key against the known category names | Unknown keys and non-numeric values dropped, never forwarded |
| `economic_mechanism` and `inference_address_class` against their allow-lists | Out-of-set value dropped silently |

### Outcome timeline metrics

After `hermes-report.sh`, `outcome-metrics-report.sh` selects the latest reportable
`job_assessment` per job. It ignores candidates and corrections. Withholding or an
invalid or missing metric skips the job for this tick without falling back to an older estimate.

| Metric key | Declared type | Sidecar value |
|---|---|---|
| `estimated_value` | `MONEY` | `estimated_value` |
| `hours_saved` | `DURATION` | `assumptions.estimated_hours_saved` |
| `assessment_confidence` | `SCORE` | `confidence` |
| The job type's `unitMetricKey` | `COUNT` | `1` |

`recordedAt` uses `job_ended_at` or, failing that, `ts` in UTC. Metric provenance
`DERIVED` doesn't change `evidence_class`.

#### Job-type economics contract

The contract must declare the types above. The stage adopts its `unitMetricKey`.
On `404`, it creates the contract with `jobs_completed` as the count and no
monetization rule. Read failures, incompatible types or failed creation skip
that job type for the tick. Cron never replaces a contract or passes `--yes`.

A per-unit rate overrides `outcomeValue` with rate × units. If every job shows
$1.00, check for a legacy 1.0 USD rate. To remove it, preserve the **full**
contract including metrics, `unitMetricKey` and `unitLabel`, omit `monetization`
and run `revenium jobs types economics set <type> --file <doc-without-monetization> --yes`.
This replaces the entire document.

#### Append safety and controls

The platform can't read back, amend, delete or deduplicate appends. The stage locks
ledger reads through append and ledger verification. It records only successful
appends, stops on failed local read-back and skips recorded entries on retry.
A `429` defers until the next tick without a ledger write.

Check `revenium jobs --help` for literal `outcome-metrics`. Unknown subcommands
can exit `0`. If the verb is missing, cron skips only this stage.

| Environment variable | Default | Purpose |
|---|---|---|
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Overrides the append ledger. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Overrides the non-blocking stage lock. |
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Caps jobs per tick. `0` disables the stage. |

Preview without creating contracts, appending metrics or recording ledger entries:

```bash
bash ~/.hermes/skills/revenium/scripts/outcome-metrics-report.sh --dry-run
```

## 14. Corrections

Run manually. The script sends `--reason` and any attribution basis directly to
Revenium regardless of automatic reporting switches. Omit sensitive details.

```bash
bash ~/.hermes/skills/revenium/scripts/correct-assessment.sh \
  --job-id <id> --value <n> --currency USD --reason "<text>" \
  [--value-low <n>] [--value-high <n>] [--dry-run]
```

`--job-id` and `--reason` are required. Supply `--mechanism`, a `--value` with
`--currency` or both. Bounds default to `--value`. Nonfinite, negative or unordered
bounds (`low ≤ base ≤ high` required) exit `2` before file access. `--dry-run`
previews the next sequence without local or remote writes.

### The correction record

The script locks the sidecar and refuses missing or pruned records. It counts
nonempty lines for `sequence`, appends a revision without changing the original
and records `JOB:<id>:correction:<seq>:<ts>` before attempting delivery.

```json
{"kind":"correction","ts":1756000000.0,"agentic_job_id":"<id>",
 "assessment_id":"<component>:1","sequence":1,"assessment_schema_version":1,
 "prior_value_low":446.25,"prior_value_base":525.0,"prior_value_high":603.75,
 "prior_currency":"USD",
 "value_low":500.0,"value_base":500.0,"value_high":500.0,"currency":"USD",
 "reason":"<audit text>"}
```

### What ships

`revenium jobs outcome-update <id> --reason … --outcome-value … --outcome-currency …
--metadata … --quiet`.

When supported, `--expected-entity-version` uses `entityVersion` from `jobs get`.
If the read fails or returns no usable version, the script sends an unversioned update. The update sends
`--value`, even when the low bound differs. Mechanism-only updates omit both
value flags and the `value` group. Attribution travels as a pair with a 500-byte
serialized basis limit. `prior` includes only available previous fields.

```json
{"schema_version":2,"corrected":true,"correction_sequence":1,
 "value":{"reported":500.0,"currency":"USD",
          "attribution":{"fraction":0.15,"basis":"15% per policy REV-2024-03"}},
 "basis":{"mechanism":"incremental_revenue"},
 "prior":{"low":446.25,"base":525.0,"high":603.75,"currency":"USD"}}
```

### Delivery failures

| Situation | Result |
|---|---|
| CLI lacks `jobs outcome-update` | Local correction saved, ledger line written, then exit 1 with an upgrade message |
| `revenium config show` fails while resolving the team id | Local correction saved, ledger line written, exit 1 |
| `jobs outcome-update` returns non-zero | Local record and ledger line intact, exit 1; no automatic retry |
| HTTP 409 on update | Check the remote outcome for a conflicting change before retrying. The local revision remains. |
| Sidecar unlinked mid-write by a concurrent prune | Refused before anything is written or shipped |

Check the sidecar before retrying. Each retry appends another revision and ledger
entry, even on an unsupported CLI. `--dry-run` won't detect duplicates. Corrections
don't revise or replace timeline entries.

## 15. Inference locality provenance

The classifier reads the profile's `config.yaml` and records `inference_provider`
and `inference_address_class`. It discards the raw `base_url` without resolving DNS.

| Input | Class |
|---|---|
| Empty / unset | `unset` |
| `unix://` or `http+unix://` scheme | `loopback` |
| Host `localhost` or a loopback IP | `loopback` |
| An RFC1918, link-local or otherwise private IP | `private` |
| Any other IP | `public` |
| A symbolic hostname | `public` |
| Malformed address | `public` |

Configuration doesn't establish actual routing, failover, preprocessing, logging or retention.

## 16. Operating it

### Classifier and reporting logs

The first four messages come from `revenium_classifier` in Hermes. Only the last
two appear in `revenium-metering.log`.

| Label | Source | Log | Message or prefix |
|---|---|---|---|
| `evaluated` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluated job=%s value=%s %s` |
| `abstained` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation abstained for job=%s` |
| `invalid` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation invalid for job=%s` |
| `timed-out` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation timed-out for job=%s` |
| `deferred` | cron | `revenium-metering.log` | `outcome deferred: id=` (aged form: `wedged job (no create confirmed after`) |
| `reported` | cron | `revenium-metering.log` | `Outcome reported: agentic_job_id=` |

After `outcome evaluation omitted confidence`, check the retry result. For missing
values, use the sidecar's `abstention_reason`. `not_evaluated_non_success` has no
log line.

| Line | Matching `abstention_reason` |
|---|---|
| `revenium-classifier: outcome evaluation skipped, unknown evaluator: %r` | `unknown_evaluator` |
| `revenium-classifier: outcome evaluation rejected for job=%s` | `rejected` |
| `revenium-classifier: outcome evaluation failed for job=%s: %r` | `failed` |

### diagnose.sh

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Section 9 reads only local config and logs. It makes no CLI calls or writes.

```
<profile>        enabled=true   evaluator=llm    deferred=0        wedged=0        reported=12
```

`"enabled": "true"` displays as `false`. A missing or empty evaluator defaults to
`llm`. A truthy non-string displays as `INVALID(not-a-string)` and skips evaluation.

### The metered-cost reconciliation

Each tick logs token and `Decimal` cost totals in `revenium-metering.log` without
changing metering or delivery.

| Bucket | Meaning |
|---|---|
| `classified` | Cost assigned to task markers or to the session's last known classification |
| `unclassified` | Metered cost on a session with no marker at all |
| `unallocated` | Metered cost observed but not attributed this tick |

`unallocated` counts only failed `revenium meter completion` attempts. It excludes
ledger skips, growth guards, zero deltas and empty splits. Expect `0.000000` on a healthy tick.

### Retention and pruning

| Path | Env var | Default | Keyed on |
|---|---|---|---|
| `job-assessments/` | `REVENIUM_ASSESSMENT_RETENTION_DAYS` | 90 days | The file's own mtime |
| `markers/` | `REVENIUM_MARKER_RETENTION_DAYS` | 30 days | The owning session's ledger timestamp, falling back to mtime |
| `job-assessments/` dir | `REVENIUM_JOB_ASSESSMENTS_DIR` | `${STATE_DIR}/job-assessments` | N/A |

Run `prune-markers.sh` manually with `--dry-run` first. Each window validates
independently. Assessment pruning shares the correction lock. Retain sidecars
through reporting and review. Pruning prevents later corrections and can strip
pending outcomes of value.

## 17. Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| `diagnose.sh` shows `enabled=false` after you edited the config | You edited a different profile's `config.json` or wrote `"true"` / `1` instead of a literal `true` | `python3 -c 'import json;print(json.load(open("<profile>/state/revenium/config.json"))["llmOutcomeEvaluation"])'` |
| `enabled=true` but no assessments | The profile may lack `classifyTasks` or `estimateJobValue` | Check `hermes revenium status` or `consent.sh status` for that profile. |
| Local jobs never reach Revenium | Reporting consent, credentials or the scheduler may be missing | Check `reportToRevenium`, credentials and the last reporting run. |
| Jobs appear without values | A `CANCELLED` job can lack evidence of success. The classifier checks again on later turns and at session end (`on_session_end`, `on_session_finalize`). It can't revise an outcome already reported. | Look for `"status":"SUCCESS"` under the same job ID. `grep 'job re-judge' agent.log` shows each verdict. `verdicts: none` with a warning means no usable answer. `folded N inferred arcs (statuses ...)` lists the original statuses. |
| `evaluator=INVALID(not-a-string)` | `evaluator` is set to a non-string | Fix the config; the runtime skips rather than falling back |
| Outcome reports with no value flags | The record has `reportability_status: "candidate"` or the current switches withhold model estimates | Check `reportability_status`, `experimentalReportEstimates` and `reportModelEstimates` |
| Outcome reports with no value flags and the sidecar has none either | The evaluator abstained | Read the record's `abstention_reason` ([§6](#6-validation-and-abstention)) |
| A record has a mechanism but no value at all | `newly_enabled_work`, which is not priced by design | `abstention_reason: "mechanism_abstains_from_value"` |
| Nothing at all in the sidecar directory | No plugin, a stale plugin or a non-root session | `plugin-status.sh`; compare the installed plugin's sha256 with the skill tree's |
| `outcome deferred: id=` repeating | The matching `JOB:<id>:created` line has not been confirmed yet | `grep '^JOB:<id>:' revenium-jobs.ledger` |
| `wedged job (no create confirmed after …)` | Job creation failed, usually because the team ID or credentials were missing | `revenium config show`; check for `teamId not configured` in the log |
| `--metadata` has `metadata_truncated: true` | The payload exceeded 4096 bytes; a family was dropped | Look for an unusually long `failure_reason`, `source`, `session` or `estimator.provider` |
| Value flags dropped although the record looks valid | Currency not in the supported set, `value_low` non-numeric or `evidence_class` outside the nine; all drop both flags | Read the sidecar line directly |
| A correction saved locally but exit code 1 | The installed CLI has no `jobs outcome-update` | Check `revenium jobs outcome-update --help` and upgrade. Review the local revision before retrying (section 14). |
| `revenium jobs roi <id>` shows a value with no provenance | The ROI command omits provenance. See [§2](#2-what-the-number-is-and-is-not) | `revenium jobs outcome-history <id>` |
| ROI reads null on a real job | The job may have zero metered cost, as on a free tier | ROI is undefined when cost is zero |

## 18. Limits

The default classifier and evaluator use your configured provider. The skill
bundles no local model or downstream verification adapter. Study references
don't retrieve results, run experiments or attribute cohort effects to jobs.
Evaluators can't assign either impact class.

The [live check](../how-it-works.md#llm-outcome-value-evaluation-experimental) covered
one arc, workstation and evaluator model on an isolated development tenant over
two cron ticks. Free-tier cost was `$0.00` and ROI was null. It didn't test nonzero
cost ROI, other providers, multiple profiles or fleets. Concurrent ticks and retries beyond
two ticks remain untested.

## 19. Where each contract lives

- [README](../../README.md), [Configuration](../configuration.md) and [How it works](../how-it-works.md) cover installation, settings and reporting.
- [Config schema](../../skills/revenium/references/config-schema.md) defines defaults and sidecar fields. [Job declaration](../../skills/revenium/references/job-declaration.md) defines arcs, success, markers and evidence classes.
- [Claim distinctions](claim-distinctions-and-evidence-boundaries.md) covers evidence limits. `tests/test_repository.py::test_no_prohibited_claim_language_left` checks wording.
- `tests/fixtures/compat/*.golden.json` pins payloads. `skills/revenium/scripts/outcome-metrics-report.sh` and `tests/test_outcome_metrics_report.py` define timeline behavior.
