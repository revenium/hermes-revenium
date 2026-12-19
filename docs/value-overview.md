# Job value: a practical overview

[← Documentation index](README.md) · [Full reference →](reference/value-and-roi.md)

> **Experimental and off by default.** Even for local estimates, the default evaluator
> sends a transcript excerpt to your model provider. A retry for missing confidence
> can incur a second charge.

## How it works

Passing a regression test can establish that the agent fixed a bug. The time an
engineer would have spent fixing it is still an estimate. The classifier labels
metered work with `--task-type` and groups work toward one goal into a job.
With evaluation and reporting enabled:

```mermaid
flowchart LR
    A["Agent finishes<br/>a task arc"] --> B["Classifier labels it<br/>bug_fix / code_review / …"]
    B --> C{"Finished<br/>SUCCESS?"}
    C -->|no| F["Cost recorded,<br/>no value claimed"]
    C -->|yes| D["Estimate hours and loaded rate<br/>Retry once for missing confidence"]
    D -->|abstain| I["Report status without a value"]
    D -->|estimate| E["hours × rate for gross value<br/>Subtract supplied costs for local net"]
    E -->|withheld| I
    E -->|reportable| G["Report the low bound<br/>with the job outcome"]
    F --> I
    G --> H["Append four entries to the<br/>job's Outcome timeline"]
```

Only `SUCCESS` qualifies. The evaluator can abstain. Failed or cancelled jobs,
including `interrupted` jobs after a budget halt, can incur costs but get no value
or timeline entries.

## What the number means

`revenium jobs roi` doesn't distinguish estimates from measurements. Check
`basis.evidence` in outcome history. `MODEL_ESTIMATED` means the default evaluator inferred
hours and a loaded rate. The classifier multiplies them and ignores model totals. Even the low estimate can exceed the actual benefit.
The transcript alone can't establish adoption or whether the bug recurred.

## When the estimate does not fit: a revenue-generating agent

`labor_substitution` prices a booking clerk's time. To credit the agent with 15%
of a `$680` stay, pass the allocated amount (`102`) to `--value`. Preview with
`--dry-run` before writing locally and sending the correction to Revenium.

```bash
bash ~/.hermes/skills/revenium/scripts/correct-assessment.sh \
  --job-id <agentic_job_id> \
  --mechanism incremental_revenue \
  --value 102 --currency USD \
  --attribution-fraction 0.15 \
  --attribution-basis "<how you arrived at 15%>" \
  --reason "<audit-trail text>"
```

Supply the finite fraction in `[0, 1]` and its basis together. A configured
`revenueCard` can apply the fraction to a gross amount. The operator declares
`incremental_revenue`, `quality_decision_improvement` or `risk_avoidance`.
The evaluator can't select them.

The allocation doesn't establish causation or `CUSTOMER_CONFIRMED` evidence.
Check for overlapping channel credit. The script handles one job at a time,
never runs under cron and doesn't import bookings or reverse cancellations.
You'd need a separate study to estimate who would have booked anyway.

## The configuration

Check `hermes revenium status` and use `hermes plugins config revenium` for plugin
consent. For installer-managed profiles, run `bash ~/.hermes/skills/revenium/scripts/consent.sh status`.
Evaluation requires `classifyTasks` and `estimateJobValue`. Automatic reporting
also requires `reportToRevenium`.

Merge this example into the active profile's `config.json` (default
`~/.hermes/state/revenium/config.json`). **Both reporting switches are on here.**
For a [local trial](#rolling-it-out), omit `experimentalReportEstimates` and
`reportModelEstimates`. Use literal JSON booleans for both and for `enabled`.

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

Use `USD`, `EUR`, `GBP`, `CAD`, `AUD`, `JPY` or `CHF`.
The classifier rejects currency mismatches and estimates above either ceiling.
The example caps gross value at `16 × 220 = $3,520` (defaults: `40` hours and
`500` per hour). Match `maxLoadedRate` to your loaded cost.

### The costs

These flat amounts apply to every assessment of the exact job type, even on
abstention. `handoff: 0` means you checked. Missing or invalid costs are unknown.
Only supplied costs reduce the estimate.

For example, at `$120` per hour an analyst spends 30 minutes reviewing an alert
and 12 minutes attaching evidence and routing the approved case:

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

`handoff` excludes building the connector. The other allowances cover expected
corrections across comparable cases and training spread across investigations.

## What it looks like end to end

For a successful `bug_fix`, assume the evaluator returns:

```json
{ "economic_mechanism": "labor_substitution",
  "inferred_role": "backend engineer",
  "estimated_hours_saved": 1.5,
  "assumed_loaded_rate": 220.0,
  "currency": "USD",
  "basis": "repro and fix cycle on a payment-flow regression",
  "confidence": 0.7 }
```

| Calculation | Amount |
|---|---|
| Gross estimate: 1.5 × 220 | `$330.00` |
| Range: ±15 % | `$280.50` … `$379.50` |
| Your `bug_fix` costs: 45 + 0 | `−$45.00` |
| `net_value` | `$285.00` |
| `--outcome-value` | `$280.50`, the low bound rather than the midpoint |

The local calculation starts at `$330`. The reporter subtracts the same `$45`
from `$280.50`, so `value.net` is `$235.50`. Neither net includes metered AI cost.

```json
{"schema_version":2,"source":"hermes","status":"reportable","session":"sess-1",
 "value":{"reported":280.5,"low":280.5,"base":330.0,"high":379.5,"currency":"USD","net":235.5},
 "basis":{"evidence":"MODEL_ESTIMATED","mechanism":"labor_substitution",
          "role":"backend engineer","hours_saved":1.5,"hourly_rate":220.0,"confidence":0.7},
 "costs":{"subtracted":{"human_review":45.0,"handoff":0.0},
          "not_counted":["rework_or_error","training_or_change"],
          "known_zero":["handoff"],"ai_cost":"metered_separately"},
 "estimator":{"name":"llm","model":"unknown","provider":"openrouter","endpoint":"public",
              "versions":{"prompt":1,"taxonomy":1,"policy":1,"evaluator":"v1"}}}
```

Without per-unit pricing, Revenium compares `$280.50` with metered AI cost.
The Outcome timeline instead records the original `estimated_value: 330`,
`hours_saved: 1.5`, `assessment_confidence: 0.7` and one completed unit.
Keep the local ledger. The platform can't read back, revise, delete or deduplicate
appends. Corrections change only the job outcome.

## Rolling it out

Start with `enabled: true` and reporting switches off. Costs and provenance can
still reach Revenium. Compare hours and rates with similar work, reading one
file at a time:

```bash
# how many jobs have an assessment
ls ~/.hermes/state/revenium/job-assessments/ | wc -l

# the current effective record for each — last line wins, one file at a time
for f in ~/.hermes/state/revenium/job-assessments/*.jsonl; do
  tail -1 "$f" | python3 -m json.tool
done
```

Use the exact taxonomy labels for `costs`:

```bash
cat ~/.hermes/state/revenium/job-taxonomy.json | python3 -c "import json,sys;print(*json.load(sys.stdin)['labels'],sep='\n')"
```

To report future model estimates, confirm `reportToRevenium` and set
`experimentalReportEstimates: true` and `reportModelEstimates: true`.
Earlier `candidate` records remain ineligible. Check section 9 for
`enabled=` and `evaluator=` per profile. Check consent separately.

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

## Declaring a job type's baseline and overhead

Use Revenium's "Edit Job Type" dialog or run `declare-baseline.sh` manually.
The read-only report suggests median hours and rates from each job's latest
local assessment. It never applies them.

```bash
# Read-only: current overhead, the baseline in force, and suggestions from this host's assessments
bash ~/.hermes/skills/revenium/scripts/declare-baseline.sh research

# Append a baseline version (permanent) and set the overhead, previewing first
bash ~/.hermes/skills/revenium/scripts/declare-baseline.sh research \
  --minutes-per-unit 90 --hourly-rate 75 --currency USD --provenance MEASURED \
  --evidence-url https://example.com/time-study --overhead-per-unit 4 --dry-run
```

A baseline can record cost and minutes per unit, quality rate, hourly rate,
effective date, provenance and an evidence URL. Versions are permanent. Supply `--provenance` (`CUSTOMER_DECLARED`,
`MEASURED` or `SIGNED_OFF`). The script checks `revenium-baselines.ledger` and
the active version for duplicates. `--force` overrides that check.

Setting overhead requires an existing economics contract. Cron normally creates
one on the first reportable append. The script rewrites the full contract,
changing only the two overhead keys. It warns about existing per-unit pricing
because rate × units overrides the reported job value. The CLI can't set quality
guardrails.

## Two things people get wrong

Nesting `boundaries` silently selects built-ins. Put it alongside `llmOutcomeEvaluation`.
After upgrades, check each profile with `plugin-status.sh` (installer) or
`hermes revenium status` (catalog).

## Where to go next

| Question | Reference |
|---|---|
| Which fields does the reporter send? | [Job value and ROI](reference/value-and-roi.md) |
| What can you claim from an estimate? | [Claim distinctions and evidence boundaries](reference/claim-distinctions-and-evidence-boundaries.md) |
| Which implementation supplied the evidence label? | [Evidence-class precedence and declaration authority](records/evidence-class-precedence.md) |
| Which settings belong in `config.json`? | [`references/config-schema.md`](../skills/revenium/references/config-schema.md) |
| What counts as one task arc? | [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md) |
