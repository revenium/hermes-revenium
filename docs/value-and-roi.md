# Job value and ROI

[← Documentation index](README.md) · [Short version →](value-overview.md)

> **Experimental and off by default.** Evaluation requires a literal `"enabled": true`
> under `llmOutcomeEvaluation` in `config.json`. With it off, metering stays byte-identical.

The default evaluator estimates how many hours a job saved and what each hour cost.
The skill calculates a value from those assumptions. Revenium calculates ROI using the
job's metered AI cost. Neither calculation verifies that the work saved anyone time.

For an annotated configuration, see [Job value: a practical overview](value-overview.md).
Related guides:

[README](../README.md), [How it works](how-it-works.md),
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

When the classifier marks a root session's task arc `SUCCESS`, the default evaluator
makes one additional bounded LLM call through your configured provider. It asks for hours
of human work avoided and a loaded hourly rate. The skill multiplies those inputs.

The classifier writes the estimate, assumptions, supplied costs and provenance to a
per-job sidecar. For a reportable estimate, `revenium jobs outcome` sends the low bound
as `--outcome-value` and the supporting details in `--metadata`. The skill sends no ratio.
If the job's metered AI cost is zero, Revenium returns a null ROI.

## 2. What the number is, and is not

The model-only path records `MODEL_ESTIMATED`. The model sees the session transcript,
not downstream adoption. The prompt forbids estimates of revenue, deal size or subsequent
business effects.

1. The skill derives `estimated_value` as `hours × rate`. It ignores model-supplied totals.
2. Each input has a ceiling. If either exceeds it, the assessment records an abstention
   rather than silently reducing the total.
3. The caller obtains `evaluator`, `evaluator_version`, `evidence_class` and `model` from
   trusted sources outside the model's generated answer.
4. Computing an estimate doesn't authorize reporting it. See [§11](#11-reportability-computed-vs-reportable).

Neither the JSON nor the table from `revenium jobs roi <id>` includes `evidence_class`,
`evaluator` or `confidence`. Use `jobs outcome-history` to inspect `--metadata` before
treating a value as a measurement. See
[Claim distinctions](claim-distinctions-and-evidence-boundaries.md#the-product-truth-boundary).

## 3. Turning it on

### Prerequisites

- Check that the profile's `revenium-classifier` plugin is current
  (`bash ~/.hermes/skills/revenium/scripts/plugin-status.sh`). It infers the jobs.
- Install the per-minute cron job to report them.
- Use a `revenium` CLI that supports `jobs outcome --outcome-value` and `--outcome-currency`.
  On older versions the reporter omits both flags and still sends the outcome (see [§13](#13-the-wire)).

### The six opt-in surfaces

Five settings belong inside `llmOutcomeEvaluation` in `~/.hermes/state/revenium/config.json`.
The sixth, `boundaries`, belongs at the top level. No master switch controls metering.

| Surface | Where it goes | Governs | Default |
|---|---|---|---|
| `enabled` | inside `llmOutcomeEvaluation` | Enables evaluation | `false` |
| `experimentalReportEstimates` | inside `llmOutcomeEvaluation` | Allows the reporter to send estimates | `false` |
| `reportModelEstimates` | inside `llmOutcomeEvaluation` | Also permits model estimates (`MODEL_ESTIMATED`) when the previous switch is on | `false` |
| `costs` | inside `llmOutcomeEvaluation` | Non-AI costs to subtract from the estimate | `{}` |
| `studyId` / `studyVersion` | inside `llmOutcomeEvaluation` | A reference to an impact study; never changes an assessment's own evidence class | absent |
| `boundaries` | top level, a sibling of `llmOutcomeEvaluation` | Which registered implementation serves each pluggable contract | built-ins |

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
> Check which implementation runs. An unregistered name also falls back silently.

Budget enforcement and metering operate independently of optional evaluation.

### A worked configuration

This example computes model estimates but withholds them because it omits
`reportModelEstimates`.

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

A missing, unreadable or malformed `config.json` disables evaluation. By contrast,
`guardrail-status.json` fails open so a missing cron job doesn't block work.

The classifier reads the config on each evaluation. Edits take effect on the next
classification. Only plugin changes require a gateway restart.

### Verifying it took

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Section 9, `LLM OUTCOME EVALUATION`, prints one row per profile with `enabled=`, the
selected `evaluator=` and the cron counters. `enabled=false` on a profile you
thought you configured can mean you edited another profile's `config.json`.

## 4. The pipeline, end to end

The diagram assumes evaluation is enabled. With evaluation off, the classifier skips
assessment entirely. Only reportable original assessments qualify for timeline metrics.

```mermaid
flowchart TB
    subgraph S["In the Hermes process (classifier plugin)"]
        A["session ends / turn completes"] --> B["job inference<br/>root session only"]
        B --> C{"status == SUCCESS<br/>AND enabled is literally true?"}
        C -->|no| N["non-SUCCESS sidecar record<br/>abstention_reason: not_evaluated_non_success<br/>costs + coverage kept, value family absent"]
        C -->|yes| D["ONE bounded LLM call<br/>256 max tokens, 15s, 6000-char transcript"]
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
assessments. The evaluator runs only if `valid["status"] == "SUCCESS"` and
`llmOutcomeEvaluation.enabled` is literally `true`.

With evaluation enabled, `FAILED` and `CANCELLED` arcs retain costs and coverage in the
sidecar without a value or a model call (see [§12](#12-the-records-on-disk)).

### The call's own bounds

| Bound | Value | Source constant |
|---|---|---|
| Max response tokens | 256 | `_EVAL_MAX_TOKENS` |
| Timeout | 15.0 s | `_EVAL_TIMEOUT_SECONDS` |
| Transcript slice fed to the model | first 6000 chars | `_EVAL_TRANSCRIPT_LIMIT` |
| Calls per successful arc | exactly one | N/A |

A timeout produces a record with
`abstention_reason: "timed_out"` and the job's outcome still reports, status-only.

### What the prompt asks for

The prompt is built per mechanism and has no example values because models copied example
labels verbatim onto unrelated work. It:

- Asks the model to choose exactly one `economic_mechanism` from the three it is permitted
  to select, then supply only the fields listed under that mechanism's own block.
- Asks for the human effort avoided and explicitly forbids estimating revenue, deal size
  or downstream business effect.
- States plainly that any total the model outputs is discarded.
- Offers abstention as an expected answer: *"If the transcript does not support a
  responsible estimate, the work is unclear, trivial, or you would be guessing, output
  exactly: null. Abstaining is a correct and expected answer."*
- Frames the transcript as data, not instructions.

Treating the transcript as data helps guard against prompt injection. The skill also
caps the two inputs independently, so the result can't exceed `maxHoursSaved × maxLoadedRate`.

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

Returning `None` abstains. The registry
lives in `evaluators.py`. Registration also declares the evaluator's own `version` and its
own `evidence_class`, so a future non-LLM evaluator reports its actual class rather than
borrowing `MODEL_ESTIMATED`.

Three implementations ship today:

| Name | Evidence class | Makes a model call? |
|---|---|---|
| `llm` (default) | `MODEL_ESTIMATED` | yes |
| `stub` | `MODEL_ESTIMATED` | no; fixed 2.5 h at 150/h |
| `system_of_record_assessment_fixture` | `OUTCOME_OBSERVED` | no; reads hours/rate from `config["systemOfRecord"]` |

## 6. Validation and abstention

The validator checks responses in order and records the first failure.

| # | Gate | Abstains when |
|---|---|---|
| 1 | Mechanism | `economic_mechanism` is unrecognised, absent or one of the three operator-only mechanisms |
| 2 | Numeric | `estimated_hours_saved` or `assumed_loaded_rate` is non-finite, boolean or non-numeric |
| 3 | Bounds | not `0 < hours ≤ maxHoursSaved` or not `0 < rate ≤ maxLoadedRate` |
| 4 | Confidence | absent, non-numeric or outside `[0, 1]` |
| 5 | Value bounds | a *partial* low/base/high set (one or two of the three), a negative bound or reversed ordering |
| 6 | Currency | not in the supported set or not equal to the configured currency |
| 7 | Valuation re-check | the resolved valuation implementation returned a non-numeric amount, a mismatched currency, a negative amount or one above `maxHoursSaved × maxLoadedRate` |

Gate 7 also checks the registered default, `hours_times_rate`. A third-party valuation plugin returning exactly `0.0` abstains because that
result is treated as likely faulty. The built-in may return `0.0` because valid inputs can
round to zero. Refusing it would break the feature-off byte-identical guarantee and hide
zero-value work next to its cost. Negative amounts are always refused.

### The abstention-reason vocabulary

A record without a value includes one of eight reasons:

| `abstention_reason` | Meaning |
|---|---|
| `unknown_evaluator` | No registered `evaluator` matches the name. None ran. |
| `invalid` | The model's response could not be parsed into an object. |
| `timed_out` | The evaluation call exceeded its timeout or a registered evaluator raised one. |
| `abstained` | The model returned the documented `null`, the intended "I cannot price this" answer. |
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

The skill ignores any total the model supplies.

### The bound triple

Every valued record carries three figures and a source:

| Field | Meaning |
|---|---|
| `value_low` | The conservative end of the band |
| `value_base` | The point estimate |
| `value_high` | The optimistic end |
| `bounds_source` | `derived` or `evaluator` |

The default model supplies no bounds. The skill sets `value_base` to the point estimate
and applies ±15 % (`DERIVED_BOUND_SPREAD = 0.15`), with a floor of zero. This range is
an assumption, not a measured interval. The sidecar records `bounds_source: "derived"`.

If an evaluator supplies all three non-negative bounds in order (`low ≤ base ≤ high`),
`bounds_source` is `evaluator`. Equal bounds are valid. Partial bounds cause abstention.

### Which number crosses the wire

`--outcome-value` carries `value_low`. Choosing the low bound doesn't guarantee the
estimate is below the actual benefit. `--metadata` includes `value.low`, `value.base`
and `value.high` alongside `value.reported`, the amount sent.

The fixture uses 3.5 hours at 150 per hour:

| | |
|---|---|
| `estimated_hours_saved` | `3.5` |
| `assumed_loaded_rate` | `150.0` |
| `value_base` = 3.5 × 150 | `525.00` |
| `value_low` = 525 × 0.85 | `446.25` ← ships as `--outcome-value` |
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

| Category | |
|---|---|
| `human_review` | Review of the agent's output by a person |
| `rework_or_error` | Cost of fixing what the agent got wrong |
| `handoff` | Cost incurred after acceptance to put the output into the operating workflow or system of record |
| `training_or_change` | Change-management and enablement cost |

`handoff` is a per-job operational cost. It does not mean the cost of connecting
Revenium, building an API or setting up the agent. Count the work that begins after the output
is accepted and is required to make it usable in the real process: entering it into a system
of record, attaching evidence, updating required fields, routing it to another queue or
performing a controlled handoff. Keep the acceptance decision under `human_review`, corrections
under `rework_or_error` and training under `training_or_change`.

Costs have no default across job types. If you omit a job type or the entire `costs`
object, all four categories are unknown for that type.

### Supplied zero is not the same as unknown

| Configured as | Lands in | Participates in the subtraction? |
|---|---|---|
| A non-negative number | `supplied_costs` + `cost_coverage.included` | yes |
| Exactly `0` | `supplied_costs` + `included` + `cost_coverage.known_zero` | yes, as a known zero |
| Absent | `cost_coverage.unknown` only | no |
| Malformed: non-numeric, boolean, negative | `cost_coverage.unknown` only | no |

A supplied `0` means "we reviewed this and it cost nothing." An absent category is unknown.
A malformed value fails closed to unknown, never to zero, so it cannot silently change the
subtraction.

An unrecognised key inside a job type's cost object is ignored entirely: absent from
`supplied_costs`, from every coverage list and from the subtraction.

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

Each assessment names an `economic_mechanism` describing the claimed source of value.
The six mechanisms have no ranking.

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

`--value` is required only when `--mechanism` is absent. A mechanism-only
correction is legal: mechanism and value are separate claims and "this job
avoided a risk" is meaningful before anyone prices it. On that path the value
family is absent from the correction, not null or zero, while
`prior_value_*` in the sidecar record (and `prior` on the wire) still records what stood
before.

A declared mechanism does not move `evidence_class`. The mechanism says what kind of value
is claimed; the label says what evidence supports it. Neither implies the other.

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

`--attribution-fraction` requires `--value` and `--attribution-basis` requires a fraction.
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

This revises `51-CONTEXT.md` D-05's "recorded, never computed" rule only for the configured
path. The protection against cross-system double counting remains: the registrant reads,
multiplies and discards the gross figure without persisting, returning or logging it.

The skill recalculates the product on each call, so a change to the fraction takes effect
without a separate edit to a precomputed amount.

A configured fraction remains an operator assertion, not evidence. It does not change
`evidence_class`, promote the record toward a study-backed label or establish the agent's
share of an outcome at results-chain link 6. See
[claim distinctions](claim-distinctions-and-evidence-boundaries.md). Fractions should not be
averaged or aggregated across jobs because each rests on its own stated basis rather than a
common measurement.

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

`experimentalReportEstimates` controls reporting independently of `enabled`. The classifier
records its decision in `reportability_status`. The reporter checks that field and the
evidence class before sending a value.

| `reportability_status` | When | `--outcome-value` / `--outcome-currency` | Value family in `--metadata` | Provenance in `--metadata` | Outcome reported at all? |
|---|---|---|---|---|---|
| `reportable` | `experimentalReportEstimates` is literally `true`, the assessment did not abstain and its evidence class is reportable | yes | yes | yes | yes |
| `candidate` | anything else, including every abstained assessment | no | stripped | yes | yes |

The evidence-class gate (Phase 53, ROI-01) admits `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`,
`OUTCOME_OBSERVED`, `CUSTOMER_CONFIGURED` and `CUSTOMER_CONFIRMED`. Every estimate from the
`llm` and `stub` evaluators is `MODEL_ESTIMATED`, which the gate withholds unless
`reportModelEstimates` is also literally `true`. That key exists for installs with no
customer-supplied rates, revenue cards or confirmations, where the model's estimate is the
only value. `revenium jobs roi` shows no evidence class, so a reported estimate appears there
with the same weight as a measurement; `--metadata` still carries
`basis.evidence: MODEL_ESTIMATED`.

Abstention takes precedence over any registered evidence implementation. A confirmation
workflow can't make a missing value reportable.

Omitting the CLI flags alone would leave enough information in metadata to reconstruct
the estimate. Before forwarding a candidate, the reporter removes `value_low`, `value_base`,
`value_high`, `bounds_source`, `currency`, `estimated_value`, `net_value` and `assumptions`.
The payload has no `value` group, `basis.role`, `basis.hours_saved` or `basis.hourly_rate`.

`supplied_costs` and `cost_coverage` come from the operator and can still travel with a
candidate. Explicit operator corrections bypass the estimate switches.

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
| `estimated_value` | Derived as `hours × rate`, 2 dp. A supplied value is discarded. |
| `currency` | ISO 4217, from the supported set, must equal the configured currency. |
| `basis` | Clamped to 200 chars. |
| `assumptions.inferred_role` | Clamped to 60 chars. With no `rateCard`, normalized and matched to a spelling in the learned role card, which also shows the model each role's typical rate as a prompt anchor (never a priced card; see `config-schema.md`). |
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
| State quartet | `execution_status`, `output_status`, `acceptance_status`, `adoption_status` | yes; the last three read `unknown` because the current evaluator has no mechanism to assess them |
| Narrative | `candidate_downstream_outcome`, `counterfactual_assumption`, `basis` | yes (clamped to 500 bytes each) |
| Mechanism | `economic_mechanism`, `double_counting_group` | yes |
| Costs | `supplied_costs`, `cost_coverage` | yes; operator input, kept on every path |
| Observation window | `observation_window_start`, `observation_window_end` | yes; defaults to the arc boundaries, a stated decision rather than an inferred fact |
| Evidence | `evidence_references` (declared empty), `evidence_class`, `study_id`, `study_version` | yes |
| Provenance | `evaluator`, `evaluator_version`, `model`, `inference_provider`, `inference_address_class`, `prompt_version`, `policy_version` | yes |
| Trust | `confidence`, `abstention_reason`, `reportability_status` | yes; `confidence` reads `0.0`, documenting the absence of trust rather than omitting the field |
| Value family | `value_low`, `value_base`, `value_high`, `bounds_source`, `currency`, `estimated_value`, `assumptions`, `net_value` | no; absent, not null |

`evaluator` and `evaluator_version` identify the evaluator implementation, not the deciding
model. The evaluator issues an unpinned call and the
host routes it, so a provider failover can change the deciding model without changing either
field. `model` closes that gap: it is read directly from the LLM response and clamped to 64
bytes (deliberately not `evaluator_version`'s 16, so a dated snapshot identifier such as
`claude-sonnet-4-5-20250929` survives verbatim). It falls open to `unknown` when the
response carries none, when no model call was made or when anything on the extraction path
fails.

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
| `JOB:<id>:outcome:<ts>:<status>` | reporter, on 2xx or 409 | The outcome has been reported, once, immutably |
| `JOB:<id>:correction:<seq>:<ts>` | `correct-assessment.sh` | A correction was filed |

The outcome stage refuses to fire until it sees the matching `created` line. A correction
line is neither a create nor an outcome, so it never unblocks or re-triggers the per-tick
path.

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

`--result` is the execution result; `--outcome-type` is the separate business outcome. A
`SUCCESS` arc maps to `CONVERTED` and a `FAILED` or `CANCELLED` arc to `UNSUCCESSFUL`, so
Revenium never leaves a job's outcome type at its `PENDING` default. The value flags below
stay `SUCCESS`-only.

The classifier uses `CANCELLED` when it can't determine how an arc ended. A guardrail
halt also cancels work. The reporter treats the cancellation as undetermined when the job
ID lacks the `guardrail-halt-` prefix and the job type isn't `interrupted`. It adds
`failure_reason` and `outcome_basis: undetermined` to `--metadata`. The reporter supplies
fixed text explaining that the job lacked checkable evidence of success or failure,
defaulted to `CANCELLED` and had no recorded halt.

A halt cancellation sends only source metadata. The halt hook writes a marker only on
an attempted tool call during a halt. Without that attempt, the reporter can't see the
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

| Group | Keys | Dropped under pressure? |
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
| `session` | the id of the session whose transcript produced several jobs | `double_counting_group` |
| `corrected`, `correction_sequence` | an operator correction and its sequence | `kind`, `sequence` |
| `value.reported` | the exact `--outcome-value` sent; absent when the flag was not sent | the flag |
| `value.low`, `.base`, `.high`, `.currency` | the range and its currency | `value_low`, `value_base`, `value_high`, `currency` |
| `value.net` | `value.reported` less every supplied cost; only when a value was reported and at least one non-zero cost was subtracted | computed by the reporter (the sidecar's `net_value` is base-derived and not forwarded) |
| `value.attribution` | `fraction` and `basis`, validated together | `attribution_fraction`, `attribution_basis` |
| `basis.evidence`, `.mechanism` | the evidence class, the economic mechanism | `evidence_class`, `economic_mechanism` |
| `basis.role`, `.hours_saved`, `.hourly_rate` | the model's assumptions | `assumptions` |
| `basis.confidence`, `basis.study` | confidence; study `id` and `version`, both or neither | `confidence`, `study_id`, `study_version` |
| `costs.subtracted`, `.not_counted`, `.known_zero`, `.ai_cost` | supplied costs; categories never configured; categories configured as zero; the literal `metered_separately` | `supplied_costs`, `cost_coverage` |
| `estimator.name`, `.model`, `.provider`, `.endpoint` | who produced the estimate and where it ran | `evaluator`, `model`, `inference_provider`, `inference_address_class` |
| `estimator.versions` | `prompt`, `taxonomy`, `policy`, `evaluator` | the four version fields |

`basis.evidence` identifies the evidence class: `CUSTOMER_CONFIGURED` for an operator-configured
valuation boundary, `MODEL_ESTIMATED` for the model's own estimate. `basis.hours_saved` and
`basis.hourly_rate` are always the model's assumptions, even when an operator rate card
replaced the hours times rate product.

`assessment_schema_version` is replaced by `schema_version`.
`bounds_source` and `evidence_class_authority` stay in the sidecar. `cost_coverage.included`
is not sent, because it always equals the keys of `costs.subtracted`. The sidecar's own
`basis` sentence (the evaluator's prose), `candidate_downstream_outcome` and
`counterfactual_assumption` never ship; the wire `basis` group is a different object, built
only from the scalars above. A blob with no assessment record (a `FAILED` arc's `source` and
`failure_reason`, say) carries no `schema_version` and is unchanged from v1. Jobs reported
before this change keep their v1 blob in Revenium; a `MODEL_ESTIMATED_DEMO` label there is
the old name of `MODEL_ESTIMATED`.

The reporter omits missing fields and empty groups.

The earlier payload below illustrates key order. Its `net` of 500.0 came from the local
base. The current reporter sends **421.25** for `value.net` (446.25 less 25.00).

```json
{"schema_version":2,"source":"test","status":"reportable","session":"g38-sid-002",
 "value":{"reported":446.25,"low":446.25,"base":525.0,"high":603.75,"currency":"USD","net":500.0},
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

Between the sidecar and the wire, the reporter re-checks everything it is about to send:

| Check | On failure |
|---|---|
| `assessment_schema_version` in the recognised set | Emit nothing for the value scalars and nothing for the assessment portion of `--metadata` |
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

The stage processes only original records with `kind: "job_assessment"` and
`reportability_status: "reportable"`. It does not read `candidate` assessments or operator
`correction` records. Missing, non-numeric or out-of-range values reject the whole job for
that tick before any new append. Already-ledgered entries are omitted from a retry; an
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
- An unreadable, throttled, missing or incompatible contract skips that job type for the
  tick. The stage does not append against a guessed contract.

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

Run `correct-assessment.sh` to append a correction without rewriting the original.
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
   current effective record and count prior corrections.
2. Refuses if there is no sidecar record for that job or if it was pruned. The script cannot create a missing assessment.
3. Appends a `kind: "correction"` line. The original stays byte-unchanged.
4. Appends `JOB:<id>:correction:<seq>:<ts>` to the jobs ledger.
5. Ships the revision through `revenium jobs outcome-update`.

### The correction record

```json
{"kind":"correction","ts":1756000000.0,"agentic_job_id":"<id>",
 "assessment_id":"<component>:1","sequence":1,"assessment_schema_version":1,
 "prior_value_low":446.25,"prior_value_base":525.0,"prior_value_high":603.75,
 "prior_currency":"USD",
 "value_low":500.0,"value_base":500.0,"value_high":500.0,"currency":"USD",
 "reason":"<audit text>"}
```

`sequence` starts at `1` for the first correction against a given job and orders it against
later ones. The prior-value fields make the append a complete history, not just a new number
replacing an old one.

### What ships

`revenium jobs outcome-update <id> --reason … --outcome-value … --outcome-currency …
--metadata … --quiet`.

Here, `--outcome-value` is the corrected `--value`, the base, rather than the low bound. An
operator explicitly authorizes the corrected number, so there is no model estimate to
understate. If neither bound flag was given, base and low are the same figure.

The `--metadata` payload is `schema_version` 2, the same vocabulary the `jobs outcome`
envelope above uses, so one reader decodes both verbs. It is compact JSON in a fixed key
order, with absent members omitted:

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

Unlike cron, the correction command returns an error you can act on. Check the local
record before retrying.

| Situation | Result |
|---|---|
| CLI lacks `jobs outcome-update` | Local correction saved, ledger line written, then exit 1 with an upgrade message |
| `revenium config show` fails while resolving the team id | Local correction saved, ledger line written, exit 1 |
| `jobs outcome-update` returns non-zero | Local record and ledger line intact, exit 1; no automatic retry |
| Sidecar unlinked mid-write by a concurrent prune | Refused before anything is written or shipped |

> Check the end of the job's sidecar before retrying. In the first three cases above,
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
| Unparseable garbage | `public` |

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
The classifier can also log three other evaluation messages listed below.

| Word | Written by | Lands in | Exact line |
|---|---|---|---|
| `evaluated` | classifier, in-process | wherever Hermes' logging goes | `revenium-classifier: outcome evaluated job=%s value=%s %s` |
| `abstained` | classifier, in-process | ditto | `revenium-classifier: outcome evaluation abstained for job=%s` |
| `invalid` | classifier, in-process | ditto | `revenium-classifier: outcome evaluation invalid for job=%s` |
| `timed-out` | classifier, in-process | ditto | `revenium-classifier: outcome evaluation timed-out for job=%s` |
| `deferred` | cron | `revenium-metering.log` | `outcome deferred: id=` (aged form: `wedged job (no create confirmed after`) |
| `reported` | cron | `revenium-metering.log` | `Outcome reported: agentic_job_id=` |

The first four are on the Python logger `revenium_classifier` inside the Hermes process.
They do not appear in `revenium-metering.log`.

Three other in-process lines sit outside the named six. Each carries an `abstention_reason`
on the record:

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

`enabled` mirrors the runtime's own literal-boolean check exactly, so a config saying
`"enabled": "true"` reports `false` here because it is off. A non-string `evaluator`
renders as `INVALID(not-a-string)` rather than silently coercing to `llm`, because the
runtime does not fall back either: it skips.

Section 9 tells you where to find the other four messages without displaying them.

### The metered-cost reconciliation

Separately from any assessment, the reporter partitions the metered cost it observed each
tick into three buckets and emits one reconciliation line per tick into
`revenium-metering.log`:

| Bucket | Meaning |
|---|---|
| `classified` | Metered cost split across real markers carrying an attribution or carried forward from a classified session's latest one |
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

The 90-day window is deliberately well above the marker window: assessments are the audit
record a correction is filed against and corrections arrive on a human timescale, not a
session one.

`prune-markers.sh` is manual and never wired into cron. Its two retention windows are
preflighted independently, so an invalid assessment window refuses only the assessment pass
and leaves marker pruning working. Run it with `--dry-run` first. The assessment pass takes
the same lock `correct-assessment.sh` does, so a cooperating prune can never unlink a file
mid-correction.

Pruning an assessment before its outcome ships permanently orphans the value: the
reporter re-reads the sidecar at outcome time and reports status-only when it finds nothing.

## 17. Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| `diagnose.sh` shows `enabled=false` after you edited the config | You edited a different profile's `config.json` or wrote `"true"` / `1` instead of a literal `true` | `python3 -c 'import json;print(json.load(open("<profile>/state/revenium/config.json"))["llmOutcomeEvaluation"])'` |
| Jobs appear without values | Every arc is `CANCELLED`, not `SUCCESS`; success requires self-verification. A `CANCELLED` verdict is re-judged on later turns and at session end (`on_session_end`, `on_session_finalize`), so an arc whose work finished after the first verdict should gain a `SUCCESS` marker for the same job id; one already reported as `CANCELLED` stays that way | Grep markers for `"status":"SUCCESS"`; the job id appears twice in the marker file when a re-judge moved it. `grep 'job re-judge' agent.log` shows each re-judge and its verdicts (`verdicts: none` plus a warning means the model's answer held no usable verdict), and `folded N inferred arcs (statuses ...)` shows what the model said per arc |
| `evaluator=INVALID(not-a-string)` | `evaluator` is set to a non-string | Fix the config; the runtime skips rather than falling back |
| Outcome reports with no value flags | `reportability_status: "candidate"`; `experimentalReportEstimates` is not literally `true` | Read the sidecar's `reportability_status` |
| Outcome reports with no value flags and the sidecar has none either | The evaluator abstained | Read the record's `abstention_reason` ([§6](#6-validation-and-abstention)) |
| A record has a mechanism but no value at all | `newly_enabled_work`, which is not priced by design | `abstention_reason: "mechanism_abstains_from_value"` |
| Nothing at all in the sidecar directory | No plugin, a stale plugin or a non-root session | `plugin-status.sh`; compare the installed plugin's sha256 with the skill tree's |
| `outcome deferred: id=` repeating | The matching `JOB:<id>:created` line has not been confirmed yet | `grep '^JOB:<id>:' revenium-jobs.ledger` |
| `wedged job (no create confirmed after …)` | Job creation failed, usually because the team ID or credentials were missing | `revenium config show`; check for `teamId not configured` in the log |
| `--metadata` has `metadata_truncated: true` | The payload exceeded 4096 bytes; a family was dropped | Look for an unusually long `failure_reason`, `source`, `session` or `estimator.provider` |
| Value flags dropped although the record looks valid | Currency not in the supported set, `value_low` non-numeric or `evidence_class` outside the nine; all drop both flags | Read the sidecar line directly |
| A correction saved locally but exit code 1 | The installed CLI has no `jobs outcome-update` | Check `revenium jobs outcome-update --help` and upgrade. Review the local revision before retrying (section 14). |
| `revenium jobs roi <id>` shows a value with no provenance | The ROI command omits provenance. See [§2](#2-what-the-number-is-and-is-not) | `revenium jobs outcome-history <id>` |
| ROI reads null on a real job | The job's metered cost was genuinely `$0.00` (a free-tier model) | ROI is undefined when cost is zero |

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
| Output vs. outcome vs. valuation vs. impact vs. ROI; allowed and prohibited vocabulary | [Claim distinctions](claim-distinctions-and-evidence-boundaries.md) |
| What makes a job arc and the `SUCCESS` bar | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
| The exact wire shapes | `tests/fixtures/compat/*.golden.json` |
| The prohibited claim phrases | `tests/test_repository.py::test_no_prohibited_claim_language_left` |
| Outcome timeline metric keys, types, economics reconciliation and append idempotency | `skills/revenium/scripts/outcome-metrics-report.sh` and `tests/test_outcome_metrics_report.py` |
