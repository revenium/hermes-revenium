# Claim distinctions and evidence boundaries

[← Back to the docs index](README.md)

Passing a regression test tells you the fix worked in that test. It doesn't tell you
whether anyone deployed the fix, whether the bug recurred or what the fix was worth.
[Job value and ROI](value-and-roi.md) explains how the skill estimates and reports value.

This guide lives in the repository. The skill references define the evidence labels,
configuration keys and assessment schema.

## Output, outcome, valuation, impact, ROI

**Output** is what the agent produced. The session transcript can show a diff and a
passing test suite. The classifier uses that evidence to infer `SUCCESS`, `FAILED` or
`CANCELLED`.

**Outcome** is what happened after someone accepted and used the output. A bug that
stopped recurring after deployment is an outcome. The reporter maps `SUCCESS` to
`CONVERTED` even when it has no evidence of deployment. That mapping alone can't establish adoption.

**Valuation** assigns money to an observed or assumed outcome. By default,
`llmOutcomeEvaluation` multiplies estimated hours saved by a loaded hourly rate.
The transcript doesn't establish that anyone would have spent those hours.

**Impact** is the difference the agent made relative to what would have happened without
it. To estimate that difference, compare similar work with and without the agent. A control
group or a natural experiment can help separate the effect of the agent from other changes.
`references/job-declaration.md` defines `ImpactStudyResult`. The skill runs no study.

**ROI** compares a valuation with cost. Uncertainty in either input carries through to
the ratio. Even with an exact cost, a ratio based on a model estimate remains an estimate.

## The results chain

1. **Execution.** The session records that the agent ran.
2. **Output.** The transcript records the work and the self-verification required for `SUCCESS`.
3. **Acceptance.** A merge event or review approval would show that someone accepted the work.
4. **Adoption.** Usage telemetry would show whether anyone used it.
5. **Operational outcome.** Compare incident counts or cycle times before and after adoption
   using a system of record.
6. **Business outcome.** Attributing a change in revenue, retention or cost requires evidence
   that connects the operational change to the business metric.
7. **Monetized value.** Convert the business outcome to money using a documented method.

The default evaluator uses execution and output (1 and 2) to estimate value (7). It
doesn't observe steps 3 through 6. If several jobs contributed to one fix, crediting
each with the full amount would count the same benefit more than once.

## Evidence labels and the product-truth boundary

Each assessment carries an `evidence_class`. The nine labels describe different kinds of
evidence. They don't rank confidence. A customer can confirm a booking without knowing
whether the guest would have booked anyway. A rate card sets the price of an hour but
can't tell you how many hours someone worked. Model confidence doesn't establish cause.

See "The nine evidence-class labels" in
[`references/job-declaration.md`](../skills/revenium/references/job-declaration.md)
for the labels and resolution rule.

### The product-truth boundary

In a live check, neither the JSON nor the table from `revenium jobs roi <id>` showed
`evidence_class`, `evaluator` or `confidence`. You can't distinguish an estimate from a
measurement in that view. When sharing an ROI figure, state the assumptions alongside it.

Use `jobs outcome-history` to inspect `basis.evidence` in the `schema_version` 2
`--metadata` payload. To see which implementation determined the class, check
`evidence_class_authority` in the local sidecar. The reporter doesn't send that field.
See [Evidence-class precedence](evidence-class-precedence.md).

## Why a model-estimated value is a hypothesis

The default LLM evaluator sees the transcript, not the downstream result. The skill
calculates `estimated_value` as `estimated_hours_saved x assumed_loaded_rate`. It rejects
estimates that exceed either input limit, records both assumptions and discards any
total the model supplies. A separate resolver decides whether to report the estimate.

The model-only path yields `MODEL_ESTIMATED`. A non-LLM evaluator must declare its own
evidence class. See "What `MODEL_ESTIMATED` means" in
[`references/job-declaration.md`](../skills/revenium/references/job-declaration.md).

## The vocabulary this project uses

- **"model-estimated value"** describes a valuation based on model assumptions.
- **"configured value estimate"** applies when an operator configures the valuation,
  for example through a rate card.
- **"observed outcome"** requires direct evidence that the outcome occurred. The skill
  doesn't include a system-of-record adapter to collect it.
- **"associational result"** describes a correlation without claiming causation, as in
  an `ASSOCIATIONAL` result.
- **"estimated ROI under stated assumptions"** applies when you report a ratio based on
  a model estimate and include its assumptions.

The repository checks for specific phrases that overstate what the evidence shows.
Passing that check doesn't validate a claim. The exact patterns live in
[`tests/test_repository.py::test_no_prohibited_claim_language_left`](../tests/test_repository.py),
following the "Legacy naming guards" convention in `CLAUDE.md`.

## Configuration and privacy modes

Classification and evaluation can each send transcript excerpts to your model provider.
The profile must grant `classifyTasks` to infer jobs. Evaluation also requires
`estimateJobValue` and a literal `true` for `llmOutcomeEvaluation.enabled`. Missing or
malformed configuration leaves evaluation off. A missing or unreadable consent record
grants nothing.

`reportToRevenium` controls automatic reporting. For a model estimate, both
`experimentalReportEstimates` and `reportModelEstimates` must be `true` when the
classifier assesses the job and when the reporter sends it. Withholding the amount
still allows the reporter to send job details, provenance and configured `costs`. Turning
off evaluation doesn't withdraw a pending report.
See [`docs/configuration.md`](configuration.md) and
[`references/config-schema.md`](../skills/revenium/references/config-schema.md).

The assessment records the configured provider name and endpoint address class. Neither
verifies which endpoint processed the request or how anyone handled preprocessing,
logging or retention.

## Plugin contracts

The six registries cover classification (`task_type` and job inference), output and
outcome assessment (`assessment`), economic valuation, evidence resolution and
reportability, cohort impact and Revenium reporting. Cohort impact defines a contract
only. No estimator ships with it.

A registered rate card can set the hourly price while the model supplies the hours.
`CUSTOMER_CONFIGURED` describes the source of the valuation. It doesn't mean anyone
measured the time.

Choose the implementation for each `boundaries` field (`classification`, `valuation` and
`evidence`) and set `llmOutcomeEvaluation.evaluator` for output and outcome assessment.
[`references/config-schema.md`](../skills/revenium/references/config-schema.md) defines
these selectors. [`references/job-declaration.md`](../skills/revenium/references/job-declaration.md)
defines the nine evidence classes and how the classifier selects one.

## Correction and audit

For a value correction, run `correct-assessment.sh` with `--job-id`, `--value`,
`--currency` and `--reason`. For a mechanism-only correction, supply `--mechanism`
instead of the amount and currency. Neither `cron.sh` nor `install-cron.sh` invokes it.

The script appends a revision and sends the reason to Revenium. It sets `sequence`
to the number of nonempty lines already in the sidecar (`1` for a single assessment).
When available, `prior_value_low`,
`prior_value_base`, `prior_value_high` and `prior_currency` preserve the prior estimate.

A value correction sends the corrected base as `--outcome-value`. In
[`tests/test_phase47_end_to_end.py::test_operator_correction_appends_a_revision_and_ships_its_marker`](../tests/test_phase47_end_to_end.py), the low bound equals the base.
The `schema_version` 2 `--metadata` envelope marks the revision with `corrected: true`
and `correction_sequence`. The `prior` group carries `low`, `base`, `high` and `currency`
when available. Ordinary `jobs outcome` reports omit the correction markers. Older
corrections retain the flat v1 keys (`sequence`, `prior_value_*`, `prior_currency`).

## Abstention, zero, and negative value

Check the sidecar before interpreting a missing or nonpositive value. Separate tests cover
each case in `tests/test_phase47_end_to_end.py`:

- An abstention reports the outcome with `evaluator` and `evaluator_version` but no value
  flags (`test_abstention_path_ships_outcome_with_provenance_and_no_value`).
- A withheld estimate has a local `value_low` and `reportability_status` of `candidate`.
  With reporting consent, the reporter can send the class in `basis.evidence` and
  evaluator details such as `model` in `estimator` without the amount
  (`test_withheld_candidate_path_withholds_value_and_keeps_provenance`).
- If supplied costs meet or exceed the estimate, `net_value` is zero or negative. The
  skill doesn't clamp it. For a reportable value, the reporter calculates the net from
  the reported amount rather than the local base
  (`test_negative_net_value_stays_visible_with_the_value_family_intact`).

## Operator-declared mechanism and attribution

An operator can declare any of six mechanisms and assign a share of a larger amount to a
job. Neither assertion changes `evidence_class` or establishes acceptance, adoption or
an operational or business outcome. The fraction requires a stated basis on both paths:

- `correct-assessment.sh --attribution-fraction` records the amount you already allocated.
  The command never receives the gross figure.
- A `revenueCard` entry (Phase 54, D-09) multiplies `grossPerJob` by `attributionFraction`.
  Only the product appears as the amount. The gross input stays out of assessment records,
  `meter` arguments, `--metadata` and logs.

To test the attribution assumption, compare outcomes with a holdout group.

## What this milestone does not ship

The skill bundles neither a local classifier model nor an adapter that checks downstream
ticketing, incident or revenue systems. The default classifier and evaluator use your
configured provider.

A job can reference a study by ID and version. The skill doesn't retrieve the study result,
run an experiment or use a cohort estimate as evidence of an individual job's impact.
Neither impact class is available to an evaluator.

### Two requirements recorded as partial rather than closed

- **EGV-02.** Phase 48 (2026-08-29) distinguished trusted `register()` declarations in
  `boundary_registry.py` from untrusted model output. Phase 50 implemented the amended
  rule in `classifier.py`. The sidecar records the class and which implementation supplied it.
  See `docs/evidence-class-precedence.md`.
- **EGV-05.** The reporter accepts all six mechanisms. `correct-assessment.sh --mechanism`
  (Phase 51) and a registered valuation implementation (Phase 54) can supply operator-only
  mechanisms. The `revenueCard` fixture declares `incremental_revenue`.
  `_resolve_economic_mechanism` checks model responses against `EVALUATOR_MECHANISMS`,
  not `ECONOMIC_MECHANISMS`. That excludes `quality_decision_improvement`,
  `risk_avoidance` and `incremental_revenue`.
