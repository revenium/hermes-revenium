# Job Declaration — Inference Criteria

With `classifyTasks` consent, `revenium-classifier` can infer a job before the session ends and write a `kind:"job"` marker. Use `## FINAL ACTION — JOB DECLARATION` in `SKILL.md` only when you have specific evidence that the automatic path failed. Do not write a job marker at the end of every turn.

## Arc definition (goal-continuity rule)

Keep follow-up fixes, refinements and corrections in the same arc. If the user says "the tests fail" after "implement X", the goal is still X. Do not declare the job at "implement X" if you still need to verify it.

Start a new arc when the user changes goals.

If the user abandons an undeclared arc, write its `CANCELLED` marker first. Otherwise the next job can inherit the abandoned work's cost.

Automatic classification works at the session level. On the first pass the classifier writes at most one job. It uses the first arc's ID, type, status and failure reason and lists other goals in `job_name`, for example `Fix auth bug (also: Refactor DB layer)`. The reporter links each task marker to the next job marker. With one task pair, extra jobs would have no traces or cost.

A failed side task does not change a successful main goal. A successful side task cannot turn a `FAILED` or `CANCELLED` main goal into `SUCCESS`. The classifier rechecks `CANCELLED` against the main goal, including for older sessions with multiple jobs.

## Trigger (binary — no judgment calls)

For a manual fallback, declare a job when:
- You completed and verified the goal.
- You confirmed the goal failed.
- The user changed goals before you declared the old arc. Write `CANCELLED` for that arc first.

Skip a trivial reply only if it took at most two sentences, used no tools and started with no arc in progress. Leave ongoing work open until a trigger applies.

## Status criteria

Use exactly one uppercase status:

- `SUCCESS` requires evidence in the session: passing tests, a successful build, a verified diff or a complete answer. You can verify the result yourself. You do not need user sign-off. "I made the change but did not or could not verify it" warrants `CANCELLED`.
- Use `FAILED` when the fix did not work, the build cannot pass or the goal is unachievable. Include a short `failure_reason` (e.g. "tests failed: 3 assertion errors in auth module"). The reporter can send that text to Revenium in outcome `--metadata`. Keep sensitive details out of job names and failure reasons. Omit `failure_reason` for other statuses.
- Use `CANCELLED` for abandoned, interrupted, superseded or uncertain work. If in doubt, choose `CANCELLED`.

## Examples

The user asked you to add a pagination endpoint. You wrote the code, ran the test suite (all green) and the diff does what was asked.
- `agentic_job_id`: `add-pagination-endpoint-3b1e`
- `job_name`: "Add pagination to /api/users endpoint"
- `job_type`: `feature_development` (or mint `api_endpoint_development` if more specific)
- `status`: `SUCCESS` (tests ran and passed; self-verified)

The user asked you to fix a bug. You wrote the fix but did not run the tests (no terminal access or deferred to user).
- `status`: `CANCELLED` because you made the change but could not verify it. If the user later confirms it works, that confirmation is a separate arc.

The user asked you to make the CI pipeline green. After 3 attempts, you confirmed that a known upstream library bug still blocks the build and has no workaround.
- `agentic_job_id`: `fix-ci-upstream-blocker-9f2a`
- `job_type`: `debugging`
- `status`: `FAILED` (the goal is unachievable)
- `failure_reason`: "upstream library bug blocks CI; no workaround after 3 attempts"

The user asked you to refactor the auth module, then said "actually forget that; help me write a release announcement." Write the abandoned refactor's marker (`job_type`: `refactoring`, `status`: `CANCELLED`) before starting the announcement.

---

## Outcome-value assessment (v1.5, opt-in, experimental)

With `estimateJobValue` consent and `llmOutcomeEvaluation.enabled: true`, a `SUCCESS` marker can include an accepted `assessment`. The default evaluator can send session excerpts to the model provider. Reporting the amount to Revenium requires separate settings.

Keep readers compatible with pre-v1.5 markers. Use `.get("assessment", {})` because the classifier omits the key when evaluation is off, the status is not `SUCCESS` or the evaluator abstains. The example abbreviates the timestamp and IDs.

```json
{"kind":"job","ts":1756...,"sid":"...","agentic_job_id":"fix_auth_a1b2",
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

| key | type | constraint |
|---|---|---|
| `estimated_value` | number | By default, `estimated_hours_saved x assumed_loaded_rate` rounded to two decimals. The validator ignores a total proposed by the evaluator. A configured valuation can replace the calculation. |
| `currency` | string | A supported ISO 4217 code matching the configured currency. |
| `basis` | string | At most 200 characters. |
| `assumptions.inferred_role` | string | At most 60 characters. Without `rateCard`, the built-in `llm` evaluator uses the stored spelling for case-insensitive matches in `role-taxonomy.json` (see [`config-schema.md`](config-schema.md)). |
| `assumptions.estimated_hours_saved` | number | Finite, `0 < h <= maxHoursSaved` (default 40). |
| `assumptions.assumed_loaded_rate` | number | Finite, `0 < r <= maxLoadedRate` (default 500). |
| `confidence` | number | `[0, 1]`. |
| `evaluator`, `evaluator_version` | string | The registry supplies these fields, not the model. |
| `evidence_class` | string | The implementation determines the class. The LLM-only path yields `MODEL_ESTIMATED`. |

Replace `|`, newlines and carriage returns in assessment text with spaces before saving it. A pipe would shift the remaining fields when the reporter parses the outcome queue with `IFS='|'`. This does not redact sensitive data.

### What `MODEL_ESTIMATED` means

`MODEL_ESTIMATED` means an unverified model estimate. If you report it, Revenium can display ROI based on that estimate and metered cost. The calculation does not establish observed savings or customer confirmation.

A non-LLM evaluator must report a different evidence class. Keep measured values distinguishable from model estimates.

### The nine evidence-class labels (EGV-10)

`evidence_class` is one of nine flat, unordered labels, never a confidence
ladder: `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`,
`MODEL_ESTIMATED`, `CUSTOMER_CONFIGURED`, `CUSTOMER_CONFIRMED`,
`ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT`, `EXPERIMENTAL_IMPACT`. The
LLM-only path documented above always emits `MODEL_ESTIMATED`; no label
is ranked above or below another.

### Failed and cancelled arcs

The classifier never calls the evaluator for `FAILED` or `CANCELLED` jobs. Their markers omit `assessment`. Metered costs remain, but a missing value does not prove a return of zero.

With evaluation enabled, the classifier records why it skipped these jobs in the sidecar. See "Abstention and the non-SUCCESS record".

---

## The economic mechanism, net value, and cost reconciliation (Phase 44)

The classifier writes `job_assessment` to `${STATE_DIR}/job-assessments/<sanitized_job_id>.jsonl` (see "Job Assessment Sidecar" in [`config-schema.md`](config-schema.md)). The `kind: "job"` marker retains the v1.5 nine-key summary.

Only the sidecar holds `net_value`, `supplied_costs`, `cost_coverage`,
`economic_mechanism` and `double_counting_group`. `hermes-report.sh` reads it
to build `--metadata` under `costs.subtracted`, `costs`, `basis.mechanism`
and `session`. Instead of forwarding `net_value`, the reporter calculates
`value.net` as `value.reported` less `costs.subtracted`.

On a reportable record, `assumptions.inferred_role` can reach Revenium as `basis.role`. Candidate metadata omits the role and other assumptions. The sidecar's `basis` sentence, `candidate_downstream_outcome` and `counterfactual_assumption` stay local to the reporter. Its `schema_version` 2 `basis` object contains selected fields instead. Review attribution text and correction reasons separately. Both can reach Revenium.

### The six economic mechanisms (EGV-05)

A sidecar can identify how the work may have produced value. The six `economic_mechanism` values have no ranking.

The evaluator can select `labor_substitution`, `augmentation_capacity_expansion` or `newly_enabled_work`. The transcript alone cannot establish `quality_decision_improvement`, `risk_avoidance` or `incremental_revenue`.

An operator can specify any of the six with `correct-assessment.sh --mechanism`. A valuation implementation can return an operator-only mechanism if it declared that mechanism at registration. For example, the `revenueCard` fixture declares `incremental_revenue`. Select it with `boundaries.valuation` and configure a `revenueCard` entry.

`_resolve_economic_mechanism` checks evaluator responses against `EVALUATOR_MECHANISMS`.

An unknown or operator-only response resolves to `unknown`. The record omits the claim rather than substituting another mechanism.

### Net value and the coverage list (EGV-14, EGV-15)

For a valued job, `net_value` subtracts `supplied_costs` from the gross `estimated_value`. Configure those categories in `costs` (see `skills/revenium/references/config-schema.md`).

`cost_coverage` lists included costs, known zeros, unknowns and exclusions in a fixed order. The skill excludes metered AI cost because Revenium already records it. The skill does not calculate an ROI ratio.

### Abstention and the non-SUCCESS record (EGV-05, EGV-17)

`newly_enabled_work` has no human baseline for estimating hours saved. The record keeps the mechanism and `abstention_reason: "mechanism_abstains_from_value"`. It omits `value_low`, `value_base`, `value_high`, `bounds_source`, `currency`, `estimated_value`, `assumptions` and `net_value`.

With evaluation enabled, `FAILED` and `CANCELLED` records keep `supplied_costs`, `cost_coverage` and `double_counting_group` but omit the same value fields. The reason is `abstention_reason: "not_evaluated_non_success"`.

### double_counting_group (EGV-16)

Jobs in the same session share a `double_counting_group` ID. Do not add their estimates without checking for overlap. Older sessions can have several jobs even though first-pass inference now writes at most one. The ID does not allocate shares or connect separate sessions. Only root sessions (`root_sid == session_id`) run job inference. Subagents do not generate independent assessments.

### The classified/unclassified/unallocated cost reconciliation (EGV-17)

Each time `hermes-report.sh` runs, it splits the observed metered cost into three `ATTRIBUTION_BUCKETS`:

- `classified`: cost assigned to task markers or to later usage that inherited a prior classification.
- `unclassified`: metered cost on a session with no marker at all.
- `unallocated`: metered cost the reporter observed but did not attribute
  this tick.

The reconciliation line in `revenium-metering.log` lists all three totals. They sum to the observed total exactly for token counts and with `Decimal` precision for cost.

These totals do not affect metering, ledger entries, CLI arguments or reportability.
`unallocated` counts only failed `revenium meter completion` calls. It excludes
rows skipped before an attempt because the ledger already has them, the growth
guard applies, the delta is zero or the split produced no rows. Expect `0.000000`
unless a `revenium` call fails during the tick.
