# Job value: a practical overview

[← Documentation index](README.md) · [Full reference →](value-and-roi.md)

> **Experimental and off by default.** Enabling evaluation adds a call to your configured
> model provider. Reporting the estimate to Revenium requires separate opt-ins.

In this example, the evaluator estimates that a bug fix saved 1.5 hours. Review costs $45.
[Job value and ROI](value-and-roi.md) covers the fields, wire format and troubleshooting.

---

## The problem

You can meter every token an agent used to fix a bug and still have no idea how much
work it saved. The classifier can estimate that effort from the session transcript.
If you report the estimate, Revenium can show it alongside the job's metered cost.

## How it works

The classifier plugin and the existing cron job handle evaluation and reporting. The
reporting steps in the diagram assume a reportable estimate. A job can have an outcome
without a value or any timeline metrics.

```mermaid
flowchart LR
    A["Agent finishes<br/>a task arc"] --> B["Classifier labels it<br/>bug_fix / code_review / …"]
    B --> C{"Finished<br/>SUCCESS?"}
    C -->|no| F["Cost recorded,<br/>no value claimed"]
    C -->|yes| D["One bounded LLM call:<br/>how many hours did this save,<br/>at what loaded rate?"]
    D --> E["hours × rate,<br/>minus your costs"]
    E --> G["Ships with the job's<br/>outcome, once a minute"]
    F --> G
    G --> H["Append four entries to the<br/>job's Outcome timeline"]
```

1. A task arc covers one goal, such as fixing a bug or reviewing a PR. It can span several turns.
2. The classifier already supplies `--task-type` on metered rows. It also infers the job's status.
3. Only `SUCCESS` qualifies for evaluation. Failed or abandoned work still incurs cost.
4. The model estimates the hours a person would have spent and that person's loaded hourly
   rate. The skill multiplies the two and ignores any total the model returns. If the work
   is trivial or unclear, the model can abstain. The job still reports its outcome.
5. The skill subtracts your configured costs locally. On the next eligible cron tick, the
   reporter sends the low end of a reportable estimate and accounts for costs separately.
   Revenium calculates ROI using the job's metered AI cost.
6. A later cron stage appends estimated value, hours saved, assessment confidence and one
   completed-job count to the Outcome timeline for reportable original assessments only.
   Keep the local ledger. The platform can't read back, amend, delete or deduplicate an append.

## What the number means

The default model estimate rests on two capped assumptions. The record includes both
and labels the result `evidence_class: MODEL_ESTIMATED`. The transcript doesn't show
whether a customer accepted the fix or whether the bug recurred.

The reporter sends the low end of the range. Even that figure can overstate the benefit.
`revenium jobs roi` displays estimates and measurements alike. Check `basis.evidence`
in the outcome history before interpreting the number.

## When the estimate does not fit: a revenue-generating agent

Suppose a hospitality agent takes a guest enquiry and books a room. If you're trying to
price the clerk's time, `labor_substitution` and `hours × rate` may fit. If you're trying
to attribute part of the booking to the agent, hours saved won't tell you what the guest
would have spent otherwise.

The evaluator can't select `incremental_revenue`, `quality_decision_improvement` or
`risk_avoidance`. An operator can declare any of these mechanisms. To record a booking
after the fact, pass the amount you've already attributed to that job:

```bash
bash ~/.hermes/skills/revenium/scripts/correct-assessment.sh \
  --job-id <agentic_job_id> \
  --mechanism incremental_revenue \
  --value 102 --currency USD \
  --attribution-fraction 0.15 \
  --attribution-basis "<how you arrived at 15%>" \
  --reason "<audit-trail text>"
```

`--dry-run` previews it without writing anything, locally or remotely.

### Supply the attributed figure, never the gross one

In the example above the stay is worth `$680` and the operator has decided 15% of it is
attributable to the agent. `--value` takes 102, not 680.

Reporting the full stay could count revenue that the booking channel or loyalty program
already claims. The correction command never receives the gross amount. A configured
`revenueCard` works differently: it can multiply a gross amount by a stated fraction.

`--attribution-fraction` and `--attribution-basis` explain the allocation. The command
checks that the fraction is finite and in `[0, 1]`. It can't verify your share or compute
it from the booking. A fraction requires a basis. The reporter sends both or neither.

Declaring a fraction doesn't change `evidence_class`. It supplies no evidence of causation
or customer confirmation (`CUSTOMER_CONFIRMED`).

### What this does not give you

| | |
|---|---|
| Volume | Run the correction command once per job. Cron never invokes it. It doesn't import bookings in bulk or read your booking system. |
| A defensible share | A 15% allocation is a policy choice. To estimate how many guests would have booked anyway, compare similar enquiries with and without the agent in a holdout study. The skill defines a study contract but doesn't run the study. |
| Realized value | Credit at booking time is a forecast. A cancellation doesn't retract it. |

## The configuration

Add this block to `~/.hermes/state/revenium/config.json`. The amounts below are illustrative
operator assumptions for a software engineering team. They are not product defaults,
measurements or values produced by the evaluator. Each amount is a flat cost in the
configured currency, applied once to a completed job arc of that type.

```json
{
  "llmOutcomeEvaluation": {
    "enabled": true,
    "experimentalReportEstimates": true,
    "reportModelEstimates": true,
    "evaluator": "llm",
    "currency": "USD",
    "maxHoursSaved": 16,
    "maxLoadedRate": 220,
    "costs": {
      "bug_fix":             { "human_review": 45, "handoff": 0 },
      "code_review":         { "human_review": 20 },
      "feature_development": { "human_review": 90, "handoff": 120 },
      "refactoring":         { "human_review": 60, "rework_or_error": 40 },
      "debugging":           { "human_review": 45 },
      "testing":             { "human_review": 30, "handoff": 0 },
      "devops":              { "human_review": 75, "rework_or_error": 60 },
      "documentation":       { "human_review": 25 },
      "research":            { "human_review": 15 },
      "planning":            { "human_review": 40 }
    }
  }
}
```

### The switches

| Key | Value | Why |
|---|---|---|
| `enabled` | `true` | All three switches require literal booleans. The string `"true"` or the number `1` leaves evaluation off without warning. |
| `experimentalReportEstimates` | `true` | Allows reporting. Set it to `false` or omit it to keep the estimate on disk. The model provider still receives transcript data. See [Rolling it out](#rolling-it-out). |
| `reportModelEstimates` | `true` | This evaluator produces `MODEL_ESTIMATED` values. Reporting them requires this switch too (`true`). Leave it off to withhold model estimates. `revenium jobs roi` displays estimates and measurements alike. |
| `evaluator` | `"llm"` | Uses the default evaluator. |
| `currency` | `"USD"` | Must match what the evaluator returns or the assessment is rejected. Supported: `USD`, `EUR`, `GBP`, `CAD`, `AUD`, `JPY`, `CHF`. |

### The two ceilings

These bound the model's inputs, not the product. An assumption outside the range makes
the evaluator abstain and record the reason instead of quietly clamping the value.

| Key | Value | Why this number |
|---|---|---|
| `maxHoursSaved` | `16` | Two working days, compared with the default of `40` hours. Raise the limit if it rules out plausible estimates. |
| `maxLoadedRate` | `220` | A loaded senior-engineer hour: salary plus benefits, taxes and overhead. Use your finance team's loaded-cost figure if available. The shipped default is `500`. |

Together they cap the gross point estimate for a single arc at `16 × 220 = $3,520`.

### The costs

You supply `costs` by job type. The classifier doesn't infer costs from the transcript,
evaluator response, metered AI usage or a Revenium API. It subtracts the amounts you supply
from the gross `estimated_value` to calculate `net_value`. The four keys are fixed.

| Category | What it means for an engineering team |
|---|---|
| `human_review` | Someone reads the diff before it lands. |
| `rework_or_error` | What it costs when the agent gets it wrong and a person fixes it. |
| `handoff` | Work required after accepting the output to put it into the operating workflow or system of record. |
| `training_or_change` | Bringing the team up to speed on a new pattern or tool. |

Count `handoff` only after someone accepts the output. For example, entering an approved
narrative in a case system, attaching evidence, updating disposition fields and routing
the case all count. Checking the narrative is `human_review`. Fixing it is `rework_or_error`
and teaching the procedure is `training_or_change`. The model excludes one-time costs
such as connecting Revenium, building an API or setting up the agent.

Costs have no default across job types. If a job type is missing, the skill subtracts
nothing. For `bug_fix`, `handoff: 0` means you checked and found no handoff cost. For
`code_review`, the missing key means you don't know. Malformed amounts also count as
unknown. Only supplied amounts enter the calculation.

The examples assume a loaded rate of $220 per hour.

| Job type | Cost | Reasoning |
|---|---|---|
| `bug_fix` | review 45, handoff 0 | ~12 min of review. A one-line fix ships on the existing pipeline, so handoff is a true zero, not an unknown. |
| `code_review` | review 20 | The agent's review is a first pass; a person still skims it. Handoff cost is unknown. |
| `feature_development` | review 90, handoff 120 | ~25 min of review, plus coordination to land the change. |
| `refactoring` | review 60, rework 40 | Behaviour-preserving changes need careful review because subtle errors can look correct. |
| `debugging` | review 45 | Priced like `bug_fix` review; the diagnosis still needs confirming. |
| `testing` | review 30, handoff 0 | Adding the tests to the existing suite takes no extra handoff work. |
| `devops` | review 75, rework 60 | Highest rework figure on the list. Infrastructure mistakes are expensive to discover late. |
| `documentation` | review 25 | The estimate covers a short review. |
| `research` | review 15 | Reading the findings counts as review. |
| `planning` | review 40 | The team reviews the plan before starting work. |

These amounts are static allocations, not observed expenses. Every successful evaluated
arc of a configured job type receives the same costs. If actual review or handoff work
varies materially, use a defensible average and revisit it periodically. For occasional
rework, use an expected cost across comparable jobs rather than the worst possible failure.

#### Financial-services example

Consider an AI-assisted anti-money-laundering alert investigation. The agent gathers relevant
account and transaction history, summarizes the activity and drafts a case narrative. A human
analyst still reviews the evidence and decides whether to close or escalate the alert. Assume
an analyst loaded rate of `$120` per hour and the job type `aml_alert_investigation`:

```json
"costs": {
  "aml_alert_investigation": {
    "human_review": 60,
    "rework_or_error": 18,
    "handoff": 24,
    "training_or_change": 6
  }
}
```

`human_review: 60` allocates 30 minutes for the analyst's review and disposition.
`handoff: 24` allocates 12 minutes for the operational steps after approval: updating the
case record, attaching supporting evidence and routing the case. It is not the cost of
building or maintaining a case-management connector. If the agent writes the accepted result
to the case system and routes it without additional work, configure `handoff: 0`. If the
institution has not measured or estimated that work, omit the key so the cost remains unknown.
`rework_or_error: 18` is an expected correction cost across comparable investigations, not
an assertion that every case requires rework.
`training_or_change: 6` amortizes periodic procedure and model-use training across cases.

The costs apply only when the classifier records the exact job type
`aml_alert_investigation`. The figures are examples rather than financial-services defaults;
a financial institution should derive its own amounts from observed review time, correction
rates, case-management work and training expense.

A budget halt or a change of direction can end an arc as `interrupted`. It never qualifies
as `SUCCESS`, so there's no estimate to adjust.

## What it looks like end to end

An agent fixes a null-pointer regression in the payment flow and runs the tests. They
pass. The classifier records `bug_fix` and `SUCCESS`. The evaluator returns:

```json
{ "economic_mechanism": "labor_substitution",
  "inferred_role": "backend engineer",
  "estimated_hours_saved": 1.5,
  "assumed_loaded_rate": 220.0,
  "currency": "USD",
  "basis": "repro and fix cycle on a payment-flow regression",
  "confidence": 0.7 }
```

Both assumptions fall within the configured limits.

| | |
|---|---|
| Gross estimate: 1.5 × 220 | `$330.00` |
| Range: ±15 % | `$280.50` … `$379.50` |
| Your `bug_fix` costs: 45 + 0 | `−$45.00` |
| `net_value` | `$285.00` |
| Ships as `--outcome-value` | `$280.50`, the low bound rather than the midpoint |

The example below shows the earlier wire calculation. Its `net` of 285.0 is the local
`net_value`. The current reporter subtracts $45 from the reported $280.50, so the
`value.net` you should expect is **$235.50**.

```json
{"schema_version":2,"source":"hermes","status":"reportable","session":"sess-1",
 "value":{"reported":280.5,"low":280.5,"base":330.0,"high":379.5,"currency":"USD","net":285.0},
 "basis":{"evidence":"MODEL_ESTIMATED","mechanism":"labor_substitution",
          "role":"backend engineer","hours_saved":1.5,"hourly_rate":220.0,"confidence":0.7},
 "costs":{"subtracted":{"human_review":45.0,"handoff":0.0},
          "not_counted":["rework_or_error","training_or_change"],
          "known_zero":["handoff"],"ai_cost":"metered_separately"},
 "estimator":{"name":"llm","model":"unknown","provider":"openrouter","endpoint":"public",
              "versions":{"prompt":1,"taxonomy":1,"policy":1,"evaluator":"v1"}}}
```

`subtracted` includes review and handoff. `known_zero` identifies handoff as free.
`not_counted` lists the two unknown costs. Revenium meters AI cost separately (`ai_cost`).
`basis.evidence` identifies this as a model estimate. The assumptions appear in
`basis.hours_saved` and `basis.hourly_rate`.

Without a per-unit pricing rule, Revenium uses `$280.50` and the metered AI cost to
calculate estimated ROI under stated assumptions.

The next cron stage also appends four Outcome timeline entries for this job:
`estimated_value: 330`, `hours_saved: 1.5`, `assessment_confidence: 0.7` and the job
type's declared count metric with value `1`. Those entries describe the original reportable
assessment. Filing an operator correction later updates the job outcome but does not revise
the Outcome timeline entries.

## Rolling it out

1. Set `enabled: true` and leave `experimentalReportEstimates` off for a week. The model
still receives transcript data. The estimate stays on disk, though Revenium can still
receive costs and provenance. Inspect the records:

```bash
# how many jobs have an assessment
ls ~/.hermes/state/revenium/job-assessments/ | wc -l

# the current effective record for each — last line wins, one file at a time
for f in ~/.hermes/state/revenium/job-assessments/*.jsonl; do
  tail -1 "$f" | python3 -m json.tool
done
```

Process one file at a time because `tail -1` over a glob interleaves `==>` filename headers
and passes several documents to a parser that reads one.

Check the hours and rates against comparable work. If the evaluator prices even trivial
jobs, review those transcripts before reporting estimates.

2. Set `maxLoadedRate` using your loaded cost. Tighten `maxHoursSaved` if estimates run
long. Use the taxonomy to identify job types that need entries in `costs`:

```bash
cat ~/.hermes/state/revenium/job-taxonomy.json | python3 -c "import json,sys;print(*json.load(sys.stdin)['labels'],sep='\n')"
```

3. Set `experimentalReportEstimates: true` and `reportModelEstimates: true` to report
eligible model estimates. The first switch alone withholds `MODEL_ESTIMATED` values.

Check the active profile at each stage:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

Section 9 prints `enabled=` and `evaluator=` for each profile. Check the one you edited.

## Declaring a job type's baseline and overhead

Revenium's "Edit Job Type" dialog has fields the cron never writes: a pre-AI baseline
version (cost per unit, human minutes per unit, quality rate, hourly rate, effective
date, how it was obtained, an evidence URL) and a declared overhead per unit.
`declare-baseline.sh` writes both from a terminal. Cron never runs it.

```bash
# Read-only: current overhead, the baseline in force, and suggestions from this host's assessments
bash ~/.hermes/skills/revenium/scripts/declare-baseline.sh research

# Append a baseline version (permanent) and set the overhead, previewing first
bash ~/.hermes/skills/revenium/scripts/declare-baseline.sh research \
  --minutes-per-unit 90 --hourly-rate 75 --currency USD --provenance MEASURED \
  --evidence-url https://example.com/time-study --overhead-per-unit 4 --dry-run
```

The script calculates median hours saved and loaded rate for the job type using the
latest assessment for each job. It prints these estimates but never applies them. A person
must supply `--provenance` (`CUSTOMER_DECLARED`, `MEASURED` or `SIGNED_OFF`) for a permanent
baseline.

You can't amend or delete a baseline. The script checks its ledger
(`revenium-baselines.ledger`) and the active version for duplicate values. It refuses
a repeat unless you use `--force`. To set overhead, it reads the entire economics contract
and writes it back with only the two overhead keys changed. The contract must exist first.
Cron creates it when it first appends a reportable job of that type.

The script doesn't set value per unit. With a per-unit rate, Revenium uses rate x units
and ignores the reported job value. The script preserves existing rules and warns about
them in the read-only report. The CLI has no quality guardrail command yet.

## Two things people get wrong

Put `boundaries` at the top level of `config.json`, alongside `llmOutcomeEvaluation`.
If you nest it inside `llmOutcomeEvaluation`, the resolver silently uses the built-ins.

Run `plugin-status.sh` after an upgrade. Each profile has its own classifier plugin,
so one profile can still be running an older version.

## Where to go next

| | |
|---|---|
| Every field, failure mode and the wire format | [Job value and ROI](value-and-roi.md) |
| Why an estimate is a hypothesis and the vocabulary to use | [Claim distinctions and evidence boundaries](claim-distinctions-and-evidence-boundaries.md) |
| Which boundary decided a record's evidence label | [Evidence-class precedence and declaration authority](evidence-class-precedence.md) |
| The complete `config.json` schema | [`references/config-schema.md`](../skills/revenium/references/config-schema.md) |
| What counts as one task arc | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
