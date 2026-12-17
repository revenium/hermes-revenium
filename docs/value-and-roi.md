# Job value and ROI

[← Documentation index](README.md) · [Short version →](value-overview.md)

> **Experimental and off by default.** The classifier needs `classifyTasks` consent to
> infer jobs. Evaluation also requires `estimateJobValue` consent and a literal
> `"enabled": true` under `llmOutcomeEvaluation` in the profile's `config.json`.

An agent can fix a bug and run the regression test. The transcript can show that the
test passed. It can't tell you how long an engineer would have spent on the fix.
The default evaluator estimates those hours and a loaded hourly rate. Revenium can
compare the resulting estimate with metered AI cost. The ROI still depends on both
assumptions.

For an annotated configuration, see [Job value: a practical overview](value-overview.md).
See also [README](../README.md), [How it works](how-it-works.md),
[Configuration](configuration.md),
[`references/config-schema.md`](../skills/revenium/references/config-schema.md)
and [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md).

[Claim distinctions and evidence boundaries](claim-distinctions-and-evidence-boundaries.md)
explains why an estimate is a hypothesis, distinguishes output from outcome and impact
and defines the terms to use.

---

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

For a root session's `SUCCESS` arc, the default evaluator sends a transcript excerpt
to your configured model provider. It can repeat the request once if the model omits
confidence. You can incur charges for both calls even if you withhold the estimate.

The classifier writes the estimate, assumptions, supplied costs and provenance to a
per-job sidecar. For a reportable estimate, `revenium jobs outcome` sends the low bound
as `--outcome-value` and the supporting details in `--metadata`. Automatic delivery
requires `reportToRevenium` consent. Revenium calculates the ratio.
If the job's metered AI cost is zero, Revenium returns a null ROI.

## 2. What the number is, and is not

The model-only path records `MODEL_ESTIMATED`. The model sees an excerpt of the
session transcript, not downstream adoption. The prompt forbids estimates of revenue, deal size or subsequent
business effects.

1. The skill derives `estimated_value` as `hours × rate`. It ignores model-supplied totals.
2. Each input has a ceiling. If either exceeds it, the assessment records an abstention
   rather than silently reducing the total.
3. The caller obtains `evaluator`, `evaluator_version`, `evidence_class` and `model` from
   trusted sources outside the model's generated answer.
4. Computing an estimate doesn't authorize reporting it. See [§11](#11-reportability-computed-vs-reportable).

Neither the JSON nor the table from `revenium jobs roi <id>` includes `evidence_class`,
`evaluator` or `confidence`. Use `jobs outcome-history` to inspect `--metadata` and check which inputs came from the model. See
[Claim distinctions](claim-distinctions-and-evidence-boundaries.md#the-product-truth-boundary).

## 3. Turning it on

### Prerequisites

- Run `hermes revenium status` for the catalog plugin. Check which settings control
  consent for this profile. If the plugin manages it, `hermes plugins config revenium`
  exposes `classify_tasks`, `estimate_job_value` and `report_to_revenium`. The plugin
  refreshes consent on hooks and scheduled ticks, even when crontab handles reporting.
- If the installer manages consent, check `bash ~/.hermes/skills/revenium/scripts/consent.sh status`.
  The profile's `consent.json` remains authoritative until you explicitly transfer control
  with `hermes revenium consent adopt`. Plugin settings alone won't override it.
- Check that one scheduler runs the reporting scripts each minute. The catalog plugin can
  run them itself. For a standalone installation, check the per-minute cron job and the
  `revenium-classifier` plugin with
  `bash ~/.hermes/skills/revenium/scripts/plugin-status.sh`.
- Use a `revenium` CLI that supports `jobs outcome --outcome-value` and `--outcome-currency`.
  On older versions the reporter omits both flags and still sends the outcome (see [§13](#13-the-wire)).

### The six opt-in surfaces

Five settings belong inside `llmOutcomeEvaluation` in `~/.hermes/state/revenium/config.json`.
The sixth, `boundaries`, belongs at the top level. These settings don't grant consent.

| Setting | Location | What it controls | Default |
|---|---|---|---|
| `enabled` | inside `llmOutcomeEvaluation` | Enables evaluation | `false` |
| `experimentalReportEstimates` | inside `llmOutcomeEvaluation` | Allows the reporter to send estimates | `false` |
| `reportModelEstimates` | inside `llmOutcomeEvaluation` | Also permits model estimates (`MODEL_ESTIMATED`) when the previous switch is on | `false` |
| `costs` | inside `llmOutcomeEvaluation` | Non-AI costs to subtract from the estimate | `{}` |
| `studyId` / `studyVersion` | inside `llmOutcomeEvaluation` | A reference to an impact study; never changes an assessment's own evidence class | absent |
| `boundaries` | top level, a sibling of `llmOutcomeEvaluation` | Which implementations classify work, price it and decide whether to report it | built-ins |

> The resolver reads `config["boundaries"]` directly. If you put `boundaries` inside
> `llmOutcomeEvaluation`, it silently keeps the built-ins. Put the two keys side by side:
>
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
>
> Check which implementation runs. An unknown boundary name can select the built-in instead.

Budget enforcement and metering operate independently of optional evaluation.

### A worked configuration

With classification and evaluation consent, this example computes model estimates
but withholds them because it omits `reportModelEstimates`. Keep your existing `ruleIds`.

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

| Key | Default | Notes |
|---|---|---|
| `enabled` | `false` | Must be a literal JSON boolean. `"true"`, `1` and `"yes"` all leave it off. |
| `experimentalReportEstimates` | `false` | Requires a literal boolean. Independent of `enabled`. |
| `reportModelEstimates` | `false` | Requires a literal boolean. To report model estimates, also enable `experimentalReportEstimates`; see [§11](#11-reportability-computed-vs-reportable). |
| `evaluator` | `"llm"` | An unknown name skips evaluation and records the skip. The classifier uses no fallback. |
| `currency` | `"USD"` | ISO 4217, from `USD`, `EUR`, `GBP`, `CAD`, `AUD`, `JPY`, `CHF`. An assessment naming a different currency is rejected. |
| `maxHoursSaved` | `40` | Ceiling on the hours assumption. |
| `maxLoadedRate` | `500` | Ceiling on the rate assumption. |
| `studyId` | absent | Non-empty string. Supply both this key and `studyVersion` or neither. |
| `studyVersion` | absent | Integer ≥ 1. |
| `costs` | `{}` | Keyed by job type. See [§8](#8-costs-and-net-value). |

Keep `boundaries` at the top level as shown above.

A missing, unreadable or malformed `config.json` disables evaluation. An unreadable
consent record grants nothing. A missing `guardrail-status.json` doesn't block work.

The classifier reads the config on each evaluation. Edits take effect on the next
classification. You don't need to restart the gateway for these settings.

### Verifying it took

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Section 9, `LLM OUTCOME EVALUATION`, prints one row per profile with `enabled=`, the
selected `evaluator=` and the cron counters. It doesn't check consent. `enabled=false` on a profile you
thought you configured can mean you edited another profile's `config.json`.

## 4. The pipeline, end to end

The diagram assumes the profile grants classification, evaluation and reporting
consent and has `llmOutcomeEvaluation.enabled` set to `true`. With evaluation off,
the classifier skips assessment entirely. Only reportable original assessments
qualify for timeline metrics.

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

The classifier writes the sidecar before the marker. A crash between writes leaves the
assessment intact, even if no marker points to it.

The reporter ignores the marker's `assessment` summary. If the sidecar record is missing,
unreadable, oversized or pruned, the reporter sends only the outcome status without value
flags.

## 5. The evaluator

### The gate

Job inference runs only when `root_sid == session_id`. Subagents don't produce separate
assessments. With `classifyTasks` and `estimateJobValue` consent, evaluation still
requires `llmOutcomeEvaluation.enabled` and `valid["status"] == "SUCCESS"`. When it revisits a `CANCELLED` job, it
leaves an existing operator correction intact.

With evaluation enabled, `FAILED` and `CANCELLED` arcs retain costs and coverage in the
sidecar without a value or an evaluation call (see [§12](#12-the-records-on-disk)).

### The call's own bounds

| Bound | Value | Source |
|---|---|---|
| Max response tokens | 512 | `_EVAL_MAX_TOKENS` |
| Timeout | 15.0 s | `_EVAL_TIMEOUT_SECONDS` |
| Transcript excerpt | Up to 6000 characters. For longer transcripts, the beginning gets about a third of the space and the end gets the rest. | `_EVAL_TRANSCRIPT_LIMIT` |
| Calls per eligible arc | One, plus at most one retry for missing or null `confidence` | `_confidence_omission_retryable` |

The classifier retries with the same arguments only if the mechanism calls for a value
and both hours and rate pass validation. It validates the new response from scratch.
If that fails, the record keeps `rejected`. A timeout on the initial call produces
`abstention_reason: "timed_out"`. The reporter can still send status and provenance.

### What the prompt asks for

The prompt asks the model to choose one mechanism and return only the fields that
apply to it. It treats the transcript as data and rules out pricing revenue, deal size
or downstream business effects. The skill ignores any total the model supplies.

The prompt explicitly allows the model to abstain:

> "If the transcript does not support a responsible estimate — the work is unclear, trivial, or you would be guessing — output exactly: null
> Abstaining is a correct and expected answer. Do not invent a number to fill the field."

### The per-mechanism response shape

| Chosen mechanism | Fields the prompt asks for |
|---|---|
| `labor_substitution` | `inferred_role`, `estimated_hours_saved`, `assumed_loaded_rate`, `currency`, `basis` |
| `augmentation_capacity_expansion` | same as above |
| `newly_enabled_work` | `basis` only. This mechanism has no counterfactual human role, so the prompt does not ask for a role, hours, a rate or a currency. |

Each mechanism requires `confidence` (0–1) unless the model abstains.

If nobody would have done the work by hand, hours saved don't apply. The record keeps
`newly_enabled_work` but omits the value family and records
`abstention_reason: "mechanism_abstains_from_value"`.

### The evaluator contract

Any callable with this signature can register as an evaluator:

```python
evaluate(job: dict, transcript: str, config: dict) -> dict | None
```

Return `None` to abstain. Register the evaluator in `evaluators.py` with its `version`
and `evidence_class`. The fixture below reads configuration, not a live system of record.

Three implementations ship today:

| Name | Evidence class | Makes a model call? |
|---|---|---|
| `llm` (default) | `MODEL_ESTIMATED` | yes |
| `stub` | `MODEL_ESTIMATED` | no; fixed 2.5 h at 150/h |
| `system_of_record_assessment_fixture` | `OUTCOME_OBSERVED` | no; reads hours/rate from `config["systemOfRecord"]` |

## 6. Validation and abstention

For mechanisms that supply a value, the validator stops at the first failed check.
The sidecar records `rejected`, not the individual check.

| # | Gate | Abstains when |
|---|---|---|
| 1 | Mechanism | `economic_mechanism` is unrecognised, absent or one of the three operator-only mechanisms |
| 2 | Numeric | `estimated_hours_saved` or `assumed_loaded_rate` is non-finite, boolean or non-numeric |
| 3 | Bounds | not `0 < hours ≤ maxHoursSaved` or not `0 < rate ≤ maxLoadedRate` |
| 4 | Confidence | absent, non-numeric or outside `[0, 1]` |
| 5 | Value bounds | a *partial* low/base/high set (one or two of the three), a negative bound or reversed ordering |
| 6 | Currency | not in the supported set or not equal to the configured currency |
| 7 | Valuation re-check | the resolved valuation implementation returned a non-numeric amount, a mismatched currency, a negative amount or one above the applicable ceiling |

The ceiling defaults to `maxHoursSaved × maxLoadedRate`. A positive `maxRevenueValue`
sets a separate ceiling when the valuation implementation returns an accepted declared
mechanism.

The built-in `hours_times_rate` can round valid inputs to `0.0`. The validator also
accepts that result when an implementation delegates to the built-in. It rejects zero
from an independent valuation implementation and rejects negative amounts in all cases.

### The abstention-reason vocabulary

A record without a value includes one of eight reasons:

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

On abstention, the record retains identity, provenance, the mechanism (if selected),
`double_counting_group`, supplied costs, coverage and `reportability_status`. It omits
the value fields rather than setting them to null. A missing record can indicate a failed
sidecar write.

## 7. From assumptions to a value

```
estimated_value  =  round(estimated_hours_saved × assumed_loaded_rate, 2)
```

This is the default `hours_times_rate` calculation. A valuation implementation can
substitute a configured amount. The skill ignores totals from the model.

### The bound triple

Every valued record carries three figures and a source:

| Field | Meaning |
|---|---|
| `value_low` | Lower estimate |
| `value_base` | The point estimate |
| `value_high` | Upper estimate |
| `bounds_source` | `derived` or `evaluator` |

The default prompt doesn't request bounds. The skill sets `value_base` to the point estimate
and applies ±15 % (`DERIVED_BOUND_SPREAD = 0.15`), with a floor of zero. This range is
an assumption, not a measured interval. The sidecar records `bounds_source: "derived"`.

If an evaluator supplies all three non-negative bounds in order (`low ≤ base ≤ high`),
`bounds_source` is `evaluator`. Equal bounds are valid. Partial bounds cause abstention.

### Which number crosses the wire

`--outcome-value` carries `value_low`. Choosing the low bound doesn't guarantee the
estimate is below the actual benefit. `--metadata` includes `value.low`, `value.base`
and `value.high` alongside `value.reported`, the amount sent.

The fixture uses 3.5 hours at 150 per hour:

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

The skill subtracts all supplied costs from the gross `estimated_value` to get
`net_value`. The reporter computes `value.net` from `value.reported`, the low bound,
so the reported net can't exceed the reported amount. With the same review cost,
the reported net is 446.25 − 25 = 421.25, not 500.00.

### The four categories

Costs come only from configuration. The function that resolves them does not accept the
evaluator response as a parameter, so a model cannot supply a cost figure.

| Category | What to include |
|---|---|
| `human_review` | Review of the agent's output by a person |
| `rework_or_error` | Cost of fixing what the agent got wrong |
| `handoff` | Cost incurred after acceptance to put the output into the operating workflow or system of record |
| `training_or_change` | Training staff to use the tool or follow a revised procedure |

Count `handoff` after someone accepts the output. For example, an analyst may still
need to enter the approved narrative in a case record, attach evidence and route the
case. Reviewing the narrative counts as `human_review`. Fixing it counts as
`rework_or_error`. Leave the one-time cost of building the connector out of `handoff`.

Costs have no default across job types. If you omit a job type or the entire `costs`
object, all four categories are unknown for that type.

### Supplied zero is not the same as unknown

| Input | Record fields | Subtract it? |
|---|---|---|
| A positive number | `supplied_costs` + `cost_coverage.included` | yes |
| Exactly `0` | `supplied_costs` + `included` + `cost_coverage.known_zero` | yes, as a known zero |
| Absent | `cost_coverage.unknown` only | no |
| Malformed: non-numeric, boolean, negative | `cost_coverage.unknown` only | no |

A supplied `0` means "we reviewed this and it cost nothing." Omit a category if you don't know
its cost. Invalid amounts also count as unknown.
The classifier ignores unrecognized keys entirely.

### The coverage list

```json
"cost_coverage": {
  "included": ["human_review"],
  "unknown": ["rework_or_error", "handoff", "training_or_change"],
  "excluded": ["metered_ai_cost"]
}
```

The three category lists are built by iterating the categories in their declared order, so
the ordering is stable across interpreters. An empty list is omitted on the wire.

`excluded` contains only `metered_ai_cost`. Revenium already meters that cost separately.
Subtracting it here would count it twice.

### net_value can go negative, and stays visible

When supplied costs exceed the estimate, the sidecar retains the negative `net_value`.
The reporter also preserves zero or negative results when it computes `value.net` from
the reported amount and nonzero supplied costs.

## 9. The six economic mechanisms

The `economic_mechanism` describes where you expect value to come from. An assessment
can record `unknown` if the evaluator didn't supply a valid mechanism.

| Mechanism | Who may assert it |
|---|---|
| `labor_substitution` | evaluator or operator |
| `augmentation_capacity_expansion` | evaluator or operator |
| `newly_enabled_work` | evaluator or operator |
| `quality_decision_improvement` | operator only |
| `risk_avoidance` | operator only |
| `incremental_revenue` | operator only |

### How an operator declares one

The three operator-only mechanisms are declared through `correct-assessment.sh`,
which appends a `kind:"correction"` line and never rewrites the original record:

```
correct-assessment.sh --job-id <id> --mechanism incremental_revenue \
  --reason "confirmed booking, folio 12345"
```

You can record "this job
avoided a risk" before anyone prices it. Supply `--mechanism` without `--value` for
that correction. The new record omits the amount. The sidecar's `prior_value_*` fields
and the payload's `prior` group retain the previous figures when available.
Declaring a mechanism doesn't change `evidence_class`.

### Attribution

The correction command takes an amount you've already allocated. A configured revenue
card can apply the fraction for you.

#### The CLI path (`correct-assessment.sh`)

When an operator supplies a value that represents only part of a larger
figure, two optional flags record how they got there:

```
correct-assessment.sh --job-id <id> --value 102 --currency USD \
  --mechanism incremental_revenue \
  --attribution-fraction 0.15 \
  --attribution-basis "15% per policy REV-2024-03; agent-initiated chat, no prior web session" \
  --reason "confirmed booking, folio 12345"
```

The command records `102`. It never receives the gross figure or calculates the share.
Sales channels, loyalty programs, pricing engines and marketing systems may already
claim the same revenue.

Supply `--attribution-fraction` and `--attribution-basis` together with `--value`.
The reporter sends the attribution fields together. If truncation removes the value,
it removes attribution too. You can file the mechanism alone and add attribution once
you have a value.

#### The configured path (`revenueCard`, D-09)

For a `revenueCard` entry (see
[`skills/revenium/references/config-schema.md`](../skills/revenium/references/config-schema.md)),
set `grossPerJob` and optionally supply `attributionFraction` and `attributionBasis`.
With a fraction, the skill multiplies the gross amount by that fraction and records only
the product as `estimated_value`. The gross amount stays out of assessment records,
`meter` arguments, `--metadata` and logs.

The "recorded, never computed" rule in `51-CONTEXT.md` D-05 still applies to the CLI.
The card recalculates the share on each call. Neither path changes `evidence_class` or
establishes how much revenue the agent generated. Don't average fractions across jobs
with different allocation policies. See [claim distinctions](claim-distinctions-and-evidence-boundaries.md).

`correct-assessment.sh --mechanism` accepts any of the six mechanisms. A valuation
implementation can also declare an operator-only mechanism at registration. For example,
`revenue_card_valuation_fixture` declares `incremental_revenue`. The mechanism it returns
must match that declaration.

`_resolve_economic_mechanism` checks evaluator responses against `EVALUATOR_MECHANISMS`,
not `ECONOMIC_MECHANISMS`. An operator-only choice resolves to `unknown` and the evaluator
abstains.

## 10. The nine evidence classes

`evidence_class` is one of nine flat, unordered labels:

`ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`, `MODEL_ESTIMATED`,
`CUSTOMER_CONFIGURED`, `CUSTOMER_CONFIRMED`, `ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT`,
`EXPERIMENTAL_IMPACT`.

A customer can confirm a booking without knowing what caused it. A rate card establishes
a price per hour without measuring hours worked. Neither label ranks above the other.

The classifier checks registered declarations in the order `evidence > valuation > classification > evaluator`.
It skips empty declarations and `MODEL_ESTIMATED`. If none qualifies or the first remaining
declaration fails the allow-list, it records `MODEL_ESTIMATED` with authority `evaluator`.
A model can't select its own class.

Before sending a value, the reporter checks the class again. An unknown class causes it
to drop both the field and the value family, even if someone edited the sidecar. Only a
`kind: "correction"` record may omit `evidence_class`. A missing class on a `job_assessment`
indicates corruption and blocks the value.

A non-LLM evaluator must declare its own class so readers can distinguish estimates from
observations.

## 11. Reportability: computed vs. reportable

The classifier records `reportability_status` when it writes the assessment. With the
default `config_opt_in` implementation and `reportToRevenium` consent, the reporter
handles the two states as follows:

| `reportability_status` | When | What the reporter can send |
|---|---|---|
| `reportable` | `experimentalReportEstimates` is `true`, the assessment has a value and its class qualifies | Outcome, provenance, `--outcome-value`, `--outcome-currency` and value metadata |
| `candidate` | Any other case, including abstention | Outcome, provenance and supplied costs without the amount or its assumptions |

For `MODEL_ESTIMATED`, the outcome and timeline reporters check both reporting
switches again at delivery. Turning either off withholds pending model estimates.
Turning them on later doesn't promote a `candidate`. Revoking `estimateJobValue`
stops new evaluations. To stop automatic delivery of existing records, revoke
`reportToRevenium`. None of these changes retracts a previous report.

The evidence-class gate (Phase 53, ROI-01) admits `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`,
`OUTCOME_OBSERVED`, `CUSTOMER_CONFIGURED` and `CUSTOMER_CONFIRMED`. With the default boundaries, `llm` and
`stub` produce `MODEL_ESTIMATED`. Reporting that class requires `reportModelEstimates`
and `experimentalReportEstimates` to be literally `true`. Look for `basis.evidence: MODEL_ESTIMATED`
in outcome history. `revenium jobs roi` doesn't identify the source of the value.

Abstention takes precedence over any registered evidence implementation. A confirmation
workflow can't make a missing value reportable.

Omitting the CLI flags alone would leave enough information in metadata to reconstruct
the estimate. Before forwarding a candidate, the reporter removes `value_low`, `value_base`,
`value_high`, `bounds_source`, `currency`, `estimated_value`, `net_value` and `assumptions`.
The payload has no `value` group, `basis.role`, `basis.hours_saved` or `basis.hourly_rate`.

The manual correction command sends an update directly. The automatic reporting
switches don't control that command.

## 12. The records on disk

### The job marker summary — `markers/<sid>.jsonl`

A `SUCCESS` marker includes `assessment` only for an accepted result. Readers use
`.get("assessment", {})` for compatibility with older markers. The key is absent when
evaluation is off, the arc isn't `SUCCESS` or the evaluator abstains. With evaluation off,
the marker is byte-identical to a pre-feature marker.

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

| Field | Constraint |
|---|---|
| `estimated_value` | Defaults to `hours × rate`, rounded to two decimals. A registered valuation can replace that amount. |
| `currency` | ISO 4217, from the supported set, must equal the configured currency. |
| `basis` | Up to 200 serialized bytes. |
| `assumptions.inferred_role` | Up to 60 serialized bytes. Without a `rateCard`, the classifier can reuse role names and suggest typical rates from earlier estimates. Those rates don't set the price. |
| `assumptions.estimated_hours_saved` | Finite, `0 < h ≤ maxHoursSaved`. |
| `assumptions.assumed_loaded_rate` | Finite, `0 < r ≤ maxLoadedRate`. |
| `confidence` | `[0, 1]`. |
| `evaluator`, `evaluator_version` | From the resolved evaluator, never from its output. |
| `evidence_class` | From registered declarations in precedence order, never from model output. |

Every string field has `|`, newline and carriage return replaced with a space before
persistence. The cron's job-outcome queue is `IFS='|'`-parsed and one stray pipe would
shift every following field.

This summary is for humans reading markers. The reporter never reads it.

### The assessment sidecar — `job-assessments/<sanitized_job_id>.jsonl`

The reporter uses the last matching line in the sidecar. The classifier writes a
`job_assessment` line. A `correction` appended by `correct-assessment.sh` supersedes it.
Readers scan the full file and skip lines longer than 8192 bytes. Writers refuse them.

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

`evaluator` and `evaluator_version` identify the implementation. The host can route
successive calls to different models. The classifier takes `model` from the response
when available and keeps up to 64 serialized bytes, enough for a dated identifier such as
`claude-sonnet-4-5-20250929`. Without a usable identifier it records `unknown`.

### double_counting_group

Jobs from the same session share a `double_counting_group`. Check for overlapping work
before adding their values. First-pass inference folds extra arcs into one job name and
keeps the first arc's status. An unconfirmed side task no longer leaves a finished job
at `CANCELLED`. Older sessions and other marker sources can still have multiple jobs.

The group doesn't allocate shares across jobs, sessions or subagents. Only root sessions
infer jobs. A model can't assign a fraction of the outcome to itself.

### The ledger lines — `revenium-jobs.ledger`

| Line | Written by | Meaning |
|---|---|---|
| `JOB:<id>:created:<ts>` | reporter, on 2xx or 409 | The job exists at Revenium |
| `JOB:<id>:outcome:<ts>:<status>` | reporter, on 2xx or 409 | The reporter treats the initial outcome as complete |
| `JOB:<id>:correction:<seq>:<ts>` | `correct-assessment.sh` | The script saved a local revision. This line doesn't confirm delivery. |

The reporter waits for `created` before sending the outcome. A correction line neither
satisfies that check nor triggers another outcome report.

### The outcome-metrics ledger: `revenium-outcome-metrics.ledger`

The outcome-metrics stage has a separate append-only ledger:

```
OM:<job-id>:<metric-key>:<recordedAt>
```

The three-part key matches the remote append. The platform does not deduplicate outcome
metrics and offers no read, update or delete operation for an appended entry. The local
ledger is therefore the only durable record that an append succeeded. The stage writes a
ledger line only after a successful append and then reads the exact lines back. If that
verification fails, it stops the run so the next job cannot be appended without a durable
deduplication record.

## 13. The wire

### The call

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

The reporter sets `--outcome-type` from `--result` rather than leaving it `PENDING`. It maps `SUCCESS` to `CONVERTED`
and `FAILED` or `CANCELLED` to `UNSUCCESSFUL`. For a bug fix, `CONVERTED` can mean the
regression test passed. It doesn't mean anyone deployed the fix. Only `SUCCESS` qualifies
for value flags.

The classifier uses `CANCELLED` when it can't determine how an arc ended. A guardrail
halt also cancels work. The reporter treats the cancellation as undetermined when the job
ID lacks the `guardrail-halt-` prefix and the job type isn't `interrupted`. It adds
`failure_reason` and `outcome_basis: undetermined` to `--metadata`. The reporter supplies
fixed text explaining that the job lacked checkable evidence of success or failure,
defaulted to `CANCELLED` and had no recorded halt.

A halt cancellation omits the undetermined reason and `outcome_basis`. The halt hook
writes a marker only on an attempted tool call during a halt. Without that attempt, the reporter can't see the
halt and reports the cancellation as undetermined.

The reporter puts the reason in `outcomeMetadata`. The API calls for `outcomeReason`
and advises against storing the reason in metadata, but no released CLI exposes that
field (V2-13). For now, `--metadata` is the only option. Once the CLI adds an `outcomeReason` flag,
the plan is to check for it with `supports_flag` before using it. Earlier reports keep
their metadata because metering is forward-only.

On one development tenant, a reviewer saw `outcome_basis` on the ROI page for an
undetermined job but not for a halt cancellation. See [the render probe](undetermined-outcome-render-probe.md). The reference-host check is still outstanding.

`--outcome-value` and `--outcome-currency` are probed together once per tick and fail open.
On a CLI that predates them, the rest of the `jobs outcome` call still goes out. The two
flags are always added together or not at all. A non-numeric
value or an unsupported currency drops both, never one alone.

### The `--metadata` envelope

The existing `jobs outcome --metadata` flag carries one JSON object in the
`schema_version` 2 shape: a few base keys and four nested groups. Version 1 was a flat list
of about thirty prefixed keys. The sidecar described in section 12 keeps its own v1 field
names; only the wire changed, and `hermes-report.sh` is the one place that renames them.

| Group | Keys | Removal order if oversized |
|---|---|---|
| Base metering | `schema_version`, `source`, `failure_reason`, `outcome_basis`, `corrected`, `metadata_truncated` | never |
| Value family | `value`, `value.attribution`, `basis.role`, `basis.hours_saved`, `basis.hourly_rate`, `costs` | first |
| Provenance family | `basis.evidence`, `basis.mechanism`, `basis.confidence`, `basis.study`, `estimator`, `session`, `status`, `correction_sequence` | second |

Key order is part of the contract: `schema_version`, `source`, `status`, `session`,
`failure_reason`, `outcome_basis`, `corrected`, `correction_sequence`, `value`, `basis`,
`costs`, `estimator`, `metadata_truncated`. The object is compact single-line JSON of at
most 4096 bytes.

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

`basis.evidence` identifies the class that won precedence. With the default evaluator,
`basis.hours_saved` and `basis.hourly_rate` describe the model's assumptions even when
a rate card supplies a different price.

The reporter sends `schema_version` instead of `assessment_schema_version`. It omits
empty groups, missing fields and `cost_coverage.included`, which duplicates the keys of
`costs.subtracted`. The sidecar retains `bounds_source`, `evidence_class_authority`,
`candidate_downstream_outcome`, `counterfactual_assumption` and the evaluator's `basis`
sentence. The payload's `basis` object can still include a model-generated role.

Metadata without assessment content has no `schema_version`. Older reports keep their
v1 keys. `MODEL_ESTIMATED_DEMO` was the earlier name for `MODEL_ESTIMATED`.

In this example the reported net is 446.25 less 25.00, or 421.25. The local net is 500.00.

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

### The byte ceiling and the two drop tiers

The reporter checks the serialized payload against a 4096-byte limit before sending it.
A test pins that limit to the source constant. The skill's full ASCII example takes
under 1000 bytes. The ceiling is a precaution. The team hasn't observed a Revenium
limit for `--metadata`.

If the payload is too large, the reporter removes the value family first, then provenance
if necessary. It removes empty groups rather than sending `{}` and always keeps base
metering. Truncation sets `metadata_truncated: true`. Distinguish "this job had no value"
(no `value` group or marker) from "the value did not
fit" (`metadata_truncated` present).

The byte limit only controls what fits. The classifier decides reportability earlier.

### The reporter's own read-side defences

The reporter validates the sidecar again before sending the outcome.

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

After `hermes-report.sh` attempts job creation and outcome reporting, cron runs
`outcome-metrics-report.sh`. This stage builds four metric entries from each current,
reportable `job_assessment` sidecar:

| Metric key | Declared type | Sidecar value |
|---|---|---|
| `estimated_value` | `MONEY` | `estimated_value` |
| `hours_saved` | `DURATION` | `assumptions.estimated_hours_saved` |
| `assessment_confidence` | `SCORE` | `confidence` |
| The job type's `unitMetricKey` | `COUNT` | `1` |

`recordedAt` is the assessment's `job_ended_at`, falling back to its `ts`, rendered in UTC.
Every entry uses the platform provenance value `DERIVED`. That value describes how the
metric entry was produced; it does not replace or promote the assessment's
`evidence_class`. A `MODEL_ESTIMATED` assessment remains a model estimate.

For each job, the stage selects the latest record with `kind: "job_assessment"`
and `reportability_status: "reportable"`. It ignores `candidate`
and `correction` records. If the current settings withhold that model estimate, the stage
skips the job rather than using an older estimate. Missing, non-numeric or
out-of-range values rule out the entire job for that tick. Already-ledgered entries are omitted from a retry; an
invalid entry is never silently dropped while its siblings are appended.

#### Job-type economics contract

Outcome metrics must match the job type's economics contract. The stage reads that contract
before building any work:

- If a contract exists, it must declare `estimated_value` as `MONEY`, `hours_saved` as
  `DURATION` and `assessment_confidence` as `SCORE`. Its `unitMetricKey` must name a declared
  `COUNT` metric. The stage adopts that key rather than assuming its own.
- If the contract returns `404`, the stage creates one with those three metrics plus
  `jobs_completed` as the `COUNT` unit. It declares no monetization rule. When a contract
  declares a per-unit rate, Revenium computes the job's Value as rate x units and ignores the
  job's reported `outcomeValue`; with no rate, Value falls back to `outcomeValue`.
- Contracts created by earlier versions declared a 1.0 USD per-unit rate, which showed every
  job's Value as $1.00 and skewed ROI. They keep it, because the stage only creates absent
  contracts and never replaces one. To remove it, re-set the contract without the
  `monetization` key with
  `revenium jobs types economics set <type> --file <doc-without-monetization> --yes`.
  `economics set` replaces the whole document, so the file must carry the full contract
  (metrics, `unitMetricKey`, `unitLabel`), and `--yes` is required because the replace removes
  a declared field.
- The stage never passes `--yes` to `jobs types economics set`. A prompt for `--yes` means the
  replacement would remove part of an operator-managed contract, so cron leaves it alone.
- If the stage can't read or create a compatible contract, it skips that job type for
  the tick. The stage does not append against a guessed contract.

#### Append safety and controls

An outcome-metric append is permanent. The platform cannot read it back, amend it, delete
it or deduplicate an identical retry. The stage therefore locks the complete
read-ledger/append/write-ledger sequence and records one local ledger line per metric only
after the append succeeds. A `429` defers without writing the ledger, so the next tick can
retry.

The capability probe reads `revenium jobs --help` and looks for the literal
`outcome-metrics` verb. It does not trust the child command's exit status because Cobra may
print parent help and exit `0` for an unknown subcommand. An older CLI makes this stage a
no-op while the rest of the outcome report continues.

| Environment variable | Default | Purpose |
|---|---|---|
| `REVENIUM_OUTCOME_METRICS_LEDGER_FILE` | `${STATE_DIR}/revenium-outcome-metrics.ledger` | Overrides the append ledger. |
| `REVENIUM_OUTCOME_METRICS_LOCK_FILE` | `${STATE_DIR}/outcome-metrics.lock` | Overrides the non-blocking stage lock. |
| `REVENIUM_OUTCOME_METRICS_MAX_JOBS` | `25` | Caps jobs per tick. `0` disables the stage. |

Preview the stage without creating economics contracts, appending metrics or recording
ledger entries:

```bash
bash ~/.hermes/skills/revenium/scripts/outcome-metrics-report.sh --dry-run
```

## 14. Corrections

Run `correct-assessment.sh` to append a revision. The script sends `--reason` and any
attribution basis to Revenium. Keep sensitive details out of both.
The example changes a value. For a mechanism alone, use `--mechanism` instead of
`--value` and `--currency` (see section 9).

```bash
bash ~/.hermes/skills/revenium/scripts/correct-assessment.sh \
  --job-id <id> --value <n> --currency USD --reason "<text>" \
  [--value-low <n>] [--value-high <n>] [--dry-run]
```

| Flag | Required | Meaning |
|---|---|---|
| `--job-id` | yes | The `agentic_job_id` whose assessment is being corrected |
| `--value` | unless `--mechanism` is present | The corrected point/base estimate |
| `--currency` | with `--value` | One of the seven supported codes |
| `--reason` | yes | Audit-trail text explaining the correction |
| `--value-low` | no | Corrected low bound; defaults to `--value` |
| `--value-high` | no | Corrected high bound; defaults to `--value` |
| `--dry-run` | no | Preview; writes nothing, locally or remotely |

Omitting both bound flags gives equal bounds, a valid point correction. All three must be
finite, non-negative and ordered `low ≤ base ≤ high`; anything else exits `2` before
touching a file.

Only an operator runs the script. Neither `cron.sh` nor `install-cron.sh` invokes it.

### What it does, in order

1. Takes an exclusive lock on the job's sidecar file and reads it to the end to find the
   current record and count nonempty lines.
2. Stops if the job has no sidecar record. The script can't recreate a pruned assessment.
3. Appends a `kind: "correction"` line. The original stays byte-unchanged.
4. Appends `JOB:<id>:correction:<seq>:<ts>` to the jobs ledger.
5. Attempts delivery through `revenium jobs outcome-update`. If the CLI supports
   `--expected-entity-version`, the script reads `entityVersion` with `jobs get`. It
   sends the update without a version if the read fails or returns no usable version.

### The correction record

```json
{"kind":"correction","ts":1756000000.0,"agentic_job_id":"<id>",
 "assessment_id":"<component>:1","sequence":1,"assessment_schema_version":1,
 "prior_value_low":446.25,"prior_value_base":525.0,"prior_value_high":603.75,
 "prior_currency":"USD",
 "value_low":500.0,"value_base":500.0,"value_high":500.0,"currency":"USD",
 "reason":"<audit text>"}
```

`sequence` counts nonempty lines already in the file. With one original assessment,
the first correction gets `1`. Multiple assessments can make that number higher.

### What ships

`revenium jobs outcome-update <id> --reason … --outcome-value … --outcome-currency …
--metadata … --quiet`.

The update sends the corrected `--value` as `--outcome-value` even if you supplied a
different low bound. This `schema_version` 2 example also includes attribution and a
mechanism:

```json
{"schema_version":2,"corrected":true,"correction_sequence":1,
 "value":{"reported":500.0,"currency":"USD",
          "attribution":{"fraction":0.15,"basis":"15% per policy REV-2024-03"}},
 "basis":{"mechanism":"incremental_revenue"},
 "prior":{"low":446.25,"base":525.0,"high":603.75,"currency":"USD"}}
```

- `corrected` marks a revision. `correction_sequence` holds the local `sequence`.
  A `jobs outcome` payload includes these keys only when forwarding a correction.
- `value.reported` is the exact `--outcome-value` this call sends, and `value.currency` is
  the `--outcome-currency` sent. A mechanism-only correction sends neither flag, so it has no
  `value` group at all.
- `value.attribution` is the pair `--attribution-fraction` and `--attribution-basis`. They
  travel together, and the basis is capped at 500 serialized bytes.
- `basis.mechanism` is the declared `--mechanism`.
- `prior` is what the correction superseded, from the effective record before it. Members the
  prior record never held are omitted, and a prior with none of them has no `prior` group.

The local sidecar correction record above keeps its v1 field names; only this wire payload
moved. Corrections filed before the change keep the v1 flat keys (`assessment_schema_version`,
`sequence`, `prior_value_low`, `prior_value_base`, `prior_value_high`, `prior_currency`,
`economic_mechanism`, `attribution_fraction`, `attribution_basis`) in Revenium, and
`schema_version` tells the two apart.

### Failure posture — deliberately loud

A local revision can survive a failed remote update.

| Situation | Result |
|---|---|
| CLI lacks `jobs outcome-update` | Local correction saved, ledger line written, then exit 1 with an upgrade message |
| `revenium config show` fails while resolving the team id | Local correction saved, ledger line written, exit 1 |
| `jobs outcome-update` returns non-zero | Local record and ledger line intact, exit 1; no automatic retry |
| HTTP 409 on update | Check the remote outcome for a conflicting change before retrying. The local revision remains. |
| Sidecar unlinked mid-write by a concurrent prune | Refused before anything is written or shipped |

> Check the end of the job's sidecar before retrying. After a delivery failure,
> the script has already saved the correction and ledger entry. It recalculates `sequence`
> from the current line count on each run. Retrying appends another revision and another
> `JOB:<id>:correction:` line before attempting delivery, even on an unsupported CLI.
>
> Two identical corrections leave the same effective value because the last matching line
> wins. Both revisions remain in the audit trail. `--dry-run` shows the next sequence
> number. It won't tell you whether you already filed the correction.

## 15. Inference locality provenance

Every job assessment records two observable facts about the configured LLM: the resolved
`inference_provider` name and a derived `inference_address_class` with one of four values:
`loopback`, `private`, `public` or `unset`. Both are read from a
profile-scoped `config.yaml`.

The address class is derived from the configured endpoint, which is then discarded rather
than stored or transmitted. A `base_url` can embed an internal hostname, a
port, a path or credentials, so the raw endpoint never crosses the wire. What crosses is
the derived class plus the resolved provider name.

| Input | Class |
|---|---|
| Empty / unset | `unset` |
| `unix://` or `http+unix://` scheme | `loopback` |
| Host `localhost` or a loopback IP | `loopback` |
| An RFC1918, link-local or otherwise private IP | `private` |
| Any other IP | `public` |
| A symbolic hostname | `public` |
| Malformed address | `public` |

The classifier doesn't resolve DNS. A lookup would block the asyncio event loop and
wouldn't prove which address handled the request. It classifies unverified hostnames
as `public`.

The address class describes configuration at read time. It can't show provider failover,
where the request went or how anyone handled preprocessing, logging or retention.
`model` comes from the response when available. `evaluator` and `evaluator_version`
identify the implementation.

## 16. Operating it

### The six-word log taxonomy spans two destinations

`diagnose.sh` identifies six log messages. No single file or command shows all six.
Other classifier messages can explain a rejection or retry.

| Label | Source | Log | Message or prefix |
|---|---|---|---|
| `evaluated` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluated job=%s value=%s %s` |
| `abstained` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation abstained for job=%s` |
| `invalid` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation invalid for job=%s` |
| `timed-out` | classifier, in-process | Hermes log | `revenium-classifier: outcome evaluation timed-out for job=%s` |
| `deferred` | cron | `revenium-metering.log` | `outcome deferred: id=` (aged form: `wedged job (no create confirmed after`) |
| `reported` | cron | `revenium-metering.log` | `Outcome reported: agentic_job_id=` |

The first four are on the Python logger `revenium_classifier` inside the Hermes process.
They do not appear in `revenium-metering.log`.

If the classifier logs `outcome evaluation omitted confidence`, check the next result
for that job. A retry can succeed. For other failures, match the message to the record:

| Line | Matching `abstention_reason` |
|---|---|
| `revenium-classifier: outcome evaluation skipped, unknown evaluator: %r` | `unknown_evaluator` |
| `revenium-classifier: outcome evaluation rejected for job=%s` | `rejected` |
| `revenium-classifier: outcome evaluation failed for job=%s: %r` | `failed` |

The in-process messages, six log labels and eight record-level abstention reasons
([§6](#6-validation-and-abstention)) overlap, but none contains all the others.
`not_evaluated_non_success` has no log line because no evaluation was attempted. For a
missing value, the record's `abstention_reason` is authoritative; the log is supplementary.

### diagnose.sh

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Section 9 reads only the profile's `config.json` and log file. It makes no `revenium` CLI call
and writes nothing. Per profile it prints:

```
<profile>        enabled=true   evaluator=llm    deferred=0        wedged=0        reported=12
```

`enabled=true` confirms only the literal boolean in `config.json`. It doesn't show
whether the profile grants `classifyTasks` or `estimateJobValue`. For example,
`"enabled": "true"` displays as `false`. A truthy non-string evaluator displays as
`INVALID(not-a-string)` and the classifier skips it. A missing or empty name defaults
to `llm`.

### The metered-cost reconciliation

Separately from any assessment, the reporter partitions the metered cost it observed each
tick into three buckets and emits one reconciliation line per tick into
`revenium-metering.log`:

| Bucket | Meaning |
|---|---|
| `classified` | Cost assigned to task markers or to the session's last known classification |
| `unclassified` | Metered cost on a session with no marker at all |
| `unallocated` | Metered cost observed but not attributed this tick |

The totals match the observed token fields byte for byte and the cost to `Decimal`
precision. Reconciliation is diagnostic only. It changes no metering decision, ledger
line, CLI argument or reportability decision.

`unallocated` covers only rows where a real `revenium meter completion` was attempted and
failed. It does not cover the pre-attempt skip sites (already-ledgered, the growth
guard, a zero delta, empty split rows), so expect `0.000000` on a healthy tick.

### Retention and pruning

| Path | Env var | Default | Keyed on |
|---|---|---|---|
| `job-assessments/` | `REVENIUM_ASSESSMENT_RETENTION_DAYS` | 90 days | The file's own mtime |
| `markers/` | `REVENIUM_MARKER_RETENTION_DAYS` | 30 days | The owning session's ledger timestamp, falling back to mtime |
| `job-assessments/` dir | `REVENIUM_JOB_ASSESSMENTS_DIR` | `${STATE_DIR}/job-assessments` | N/A |

Keep assessments long enough for operators to review and correct them. The correction
command needs the original sidecar even after you prune the session markers.

`prune-markers.sh` is manual and never wired into cron. Its two retention windows are
preflighted independently, so an invalid assessment window refuses only the assessment pass
and leaves marker pruning working. Run it with `--dry-run` first. The assessment pass takes
the same lock `correct-assessment.sh` does, so a cooperating prune can never unlink a file
mid-correction.

If you prune the sidecar before the reporter reads it, the outcome goes to Revenium
without the estimate. The reporter won't recover the value from the marker.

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

- The default classifier and evaluator use your configured LLM provider. The skill doesn't
  bundle a local classifier model or an adapter that verifies downstream outcomes against
  ticketing, incident or revenue systems.
- A study ID and version can identify a study. The skill doesn't retrieve its results,
  run experiments or attribute a cohort effect to a job. Evaluators can't assign either
  impact class.
- Registered implementations can determine the evidence class (section 10). The model
  can't select the three operator-only mechanisms, even when a correction or a registered
  valuation implementation can supply one (section 9).
- `double_counting_group` does not span sessions. It covers only same-session, multi-job records.
- Outcome timeline metrics are append-only on the platform. Remote read-back, correction,
  deletion and server-side deduplication are unavailable, so the local outcome-metrics
  ledger is the sole idempotency record.
- `outcome-metrics-report.sh` reads original `job_assessment` records only. An operator
  correction updates the job outcome through `jobs outcome-update`, but it does not revise or
  append replacement Outcome timeline metrics.
- The live check covered one arc on one workstation with one evaluator model, an isolated
  development tenant and two cron ticks. It didn't test other providers, multiple profiles,
  fleet behavior or idempotency across concurrent ticks or beyond two ticks. The free-tier
  model cost `$0.00`, so the expected null ROI came back. That left ROI with a nonzero
  cost untested. See [How it works](how-it-works.md#llm-outcome-value-evaluation-experimental).

## 19. Where each contract lives

If this guide conflicts with a source below, use that source.

| Contract | Owner |
|---|---|
| The nine evidence-class labels and the resolution rule | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
| The job marker's frozen `assessment` summary | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
| `config.json` keys, defaults and validation | [`references/config-schema.md`](../skills/revenium/references/config-schema.md) |
| The sidecar record and its env vars | [`references/config-schema.md`](../skills/revenium/references/config-schema.md) |
| Operator-facing configuration | [Configuration](configuration.md) |
| The `--metadata` envelope key inventory | [How it works](how-it-works.md) |
| Which claims the evidence supports | [Claim distinctions](claim-distinctions-and-evidence-boundaries.md) |
| What makes a job arc and the `SUCCESS` bar | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
| The exact wire shapes | `tests/fixtures/compat/*.golden.json` |
| The prohibited claim phrases | `tests/test_repository.py::test_no_prohibited_claim_language_left` |
| Outcome timeline metric keys, types, economics reconciliation and append idempotency | `skills/revenium/scripts/outcome-metrics-report.sh` and `tests/test_outcome_metrics_report.py` |
