# Job Declaration — Inference Criteria

Since Phase 13, the `revenium-classifier` plugin infers job arcs from session
data and writes job markers (`kind:"job"`) automatically at session end.
Use these criteria only when the SKILL.md `## FINAL ACTION — JOB DECLARATION`
section applies.

## Arc definition (goal-continuity rule)

**Same arc:** the same goal, including follow-up fixes, refinements and corrections. Example: "the tests fail" sent after "implement X" is still arc X. X is not done until it works. Do NOT declare the job at "implement X" if you know verification is still needed.

**New arc:** a goal that is NOT a continuation of the current one, such as a topic pivot or unrelated request.

**On a genuine pivot before the current arc was declared:** first write a `CANCELLED` job marker for the abandoned arc (prevents attribution leakage into the next job), then treat the new request as a fresh arc.

**One job per classification.** A session has one classification. On the first pass,
the classifier writes at most one job, using the first arc's id, type, status and
failure reason. It lists other goals in `job_name`, for example
`Fix auth bug (also: Refactor DB layer)`. The reporter links each task marker to
the next job marker. Since the session's only task pair precedes all jobs,
additional jobs reached Revenium with no traces or cost.

Only the first arc determines status. A failed or unverified side task cannot keep
a completed job at `CANCELLED`, which would prevent evaluation. A `CANCELLED` or
`FAILED` first arc stays that way even if another arc reports `SUCCESS`. Only a
failed main goal supplies `failure_reason`, and only a `FAILED` marker includes it.
The re-judge checks the main goal. Older sessions may still have several jobs on
disk. The classifier rechecks their `CANCELLED` jobs as before.

## Trigger (binary — no judgment calls)

Declare a job marker if ANY of these are true:
- You completed the goal and verified the result (see SUCCESS below).
- The arc has definitively failed (the fix failed, the build cannot pass, the goal is unachievable).
- The user has pivoted to a new goal before this arc was declared. Write `CANCELLED` for the abandoned arc first.

**Skip the job marker ONLY when ALL of these are true:**
- Your entire turn was a trivial response (≤ 2 sentences, zero tools called).
- No arc was in progress at the start of this turn.

## Status criteria

Exactly one of: `SUCCESS`, `FAILED`, `CANCELLED` (uppercase).

- `SUCCESS` requires positive, checkable evidence established in the session: tests run and passed, build green, diff demonstrably correct or question fully answered. "I made the change but did not or could not verify it" is `CANCELLED`, not `SUCCESS`. Self-verification is sufficient; user sign-off is not required.
- `FAILED` is narrow: the fix did not work, the build cannot pass or the goal is objectively unachievable. For a `FAILED` arc, also set `failure_reason` to a brief plain-text cause (e.g. "tests failed: 3 assertion errors in auth module"). The cron forwards it to Revenium as `--metadata` on the job outcome. Omit `failure_reason` for `SUCCESS` and `CANCELLED`.
- Use `CANCELLED` for abandoned, interrupted or superseded work and for uncertain outcomes. When in doubt, use `CANCELLED`.

## Examples

**Example 1: Arc complete, self-verified (SUCCESS):**
User asked you to add a pagination endpoint. You wrote the code, ran the test suite (all green) and the diff does what was asked.
- `agentic_job_id`: `add-pagination-endpoint-3b1e`
- `job_name`: "Add pagination to /api/users endpoint"
- `job_type`: `feature_development` (or mint `api_endpoint_development` if more specific)
- `status`: `SUCCESS` (tests ran and passed; self-verified)

**Example 2: Arc complete but NOT verified (CANCELLED, not SUCCESS):**
User asked you to fix a bug. You wrote the fix but did not run the tests (no terminal access or deferred to user).
- `status`: `CANCELLED` because you made the change but could not verify it. Do NOT set `SUCCESS` here. If the user later confirms it works, that confirmation is a separate arc.

**Example 3: Arc definitively failed (FAILED):**
User asked you to make the CI pipeline green. After 3 attempts, you confirm that a known upstream library bug still blocks the build and has no workaround.
- `agentic_job_id`: `fix-ci-upstream-blocker-9f2a`
- `job_type`: `debugging`
- `status`: `FAILED` (the goal is unachievable)
- `failure_reason`: "upstream library bug blocks CI; no workaround after 3 attempts"

**Example 4: User pivot before arc declared (CANCELLED for abandoned arc):**
User asked you to refactor the auth module (arc in progress, not yet declared). Mid-arc, the user says, "actually forget that; help me write a release announcement."
- First: write a `CANCELLED` job marker for the abandoned refactor arc (`job_type`: `refactoring`, `status`: `CANCELLED`).
- Then: begin the new arc (release announcement writing).
- Reason: prevents the refactor's task markers from leaking attribution into the announcement arc.

---

## Outcome-value assessment (v1.5, opt-in, experimental)

When LLM outcome evaluation is enabled and an evaluator returns an accepted
assessment, a `SUCCESS` job marker carries one extra key: `assessment`.

This contract is frozen. Marker readers written before v1.5 must keep
parsing, so every reader uses `.get("assessment", {})`; the key is
**absent** whenever evaluation is off, the arc is not `SUCCESS` or the evaluator
abstained. A disabled-path marker is therefore byte-identical to a pre-v1.5 one.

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
| `estimated_value` | number | **Derived** as `estimated_hours_saved x assumed_loaded_rate`, rounded to 2dp. A value supplied by an evaluator is discarded. |
| `currency` | string | ISO 4217, from an explicit supported set and must match the configured currency. |
| `basis` | string | Clamped to 200 chars. |
| `assumptions.inferred_role` | string | Clamped to 60 chars. With no `rateCard`, the built-in `llm` evaluator's answer is also normalized and matched case-insensitively to a stored spelling in the learned role card (`role-taxonomy.json`; see [`config-schema.md`](config-schema.md)). |
| `assumptions.estimated_hours_saved` | number | Finite, `0 < h <= maxHoursSaved` (default 40). |
| `assumptions.assumed_loaded_rate` | number | Finite, `0 < r <= maxLoadedRate` (default 500). |
| `confidence` | number | `[0, 1]`. |
| `evaluator`, `evaluator_version` | string | Recorded from the resolved evaluator, never read from its output. |
| `evidence_class` | string | Resolved from the boundary registry for whichever evaluator ran, never read from its output. On the LLM-only path that resolution always yields `MODEL_ESTIMATED`. |

Every string field has `|`, newline and carriage return replaced with a space
before persistence. The cron's job-outcome queue is `IFS='|'`-parsed and one
pipe reaching that tuple shifts every following field.

### What `MODEL_ESTIMATED` means

`MODEL_ESTIMATED` is an unverified model estimate. It is not measured, observed,
customer-confirmed or defensible ROI. Revenium computes a displayed ROI
from this reported value and the metered cost; the value's quality is the
model's and the feature is labelled experimental for that reason.

**A future non-LLM evaluator must report a different evidence class.** ONNX
classifiers, deterministic customer policies, vertical models and
system-of-record adapters each carry their own. Do not widen this one to cover
measured value. The field exists to keep the two
distinguishable after the fact.

### The nine evidence-class labels (EGV-10)

`evidence_class` is one of nine flat, unordered labels, never a confidence
ladder: `ACTIVITY_MEASURED`, `OUTPUT_OBSERVED`, `OUTCOME_OBSERVED`,
`MODEL_ESTIMATED`, `CUSTOMER_CONFIGURED`, `CUSTOMER_CONFIRMED`,
`ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT`, `EXPERIMENTAL_IMPACT`. The
LLM-only path documented above always emits `MODEL_ESTIMATED`; no label
is ranked above or below another.

### Failed and cancelled arcs

`FAILED` and `CANCELLED` arcs are never evaluated: no evaluator call, no
`assessment` key, no value. They keep their metered cost and so remain eligible
to show zero or negative ROI. Success is never inferred from a transcript that
merely sounds productive.

These arcs still get a sidecar record. See "Abstention and the non-SUCCESS record"
for the fields it contains. The marker has no `assessment` key.

---

## The economic mechanism, net value, and cost reconciliation (Phase 44)

The **`job_assessment` sidecar record** lives at
`${STATE_DIR}/job-assessments/<sanitized_job_id>.jsonl` (see "Job
Assessment Sidecar" in [`config-schema.md`](config-schema.md)). The frozen
`kind: "job"` marker still has the same 9-key `assessment`
summary as v1.5, byte for byte.

Only the sidecar holds `net_value`, `supplied_costs`, `cost_coverage`,
`economic_mechanism` and `double_counting_group`. `hermes-report.sh` reads it
to build `--metadata` under `costs.subtracted`, `costs`, `basis.mechanism`
and `session`. Instead of forwarding `net_value`, the reporter calculates
`value.net` as `value.reported` less `costs.subtracted`.

One field of that record's prose reaches the wire: `assumptions.inferred_role` ships as
`basis.role` on a **reportable** record. Candidate records omit `assumptions` and the role. The sidecar's own `basis` sentence and the two narrative fields
(`candidate_downstream_outcome`, `counterfactual_assumption`) stay local; the wire `basis`
group is a different, allow-listed object (`schema_version` 2).

### The six economic mechanisms (EGV-05)

Each sidecar names an `economic_mechanism` describing how the work produced
value. The six mechanisms have no ranking: `labor_substitution`,
`augmentation_capacity_expansion`, `newly_enabled_work`,
`quality_decision_improvement`, `risk_avoidance`, `incremental_revenue`.

Three are evaluator-selectable: `labor_substitution`,
`augmentation_capacity_expansion`, `newly_enabled_work`. Three are
operator-declared only: `quality_decision_improvement`, `risk_avoidance`,
`incremental_revenue`. The LLM can select only mechanisms the transcript supports. It cannot
establish revenue, risk avoidance or improvements in quality or decisions.

**Producible by an operator, never by the evaluator.** Phase 44 declared these
three with no producer at all. Two now exist and both are operator-driven by
construction: `correct-assessment.sh --mechanism` (Phase 51) and a valuation
registrant that declares one at registration (Phase 54). The shipped
`revenueCard` fixture declares `incremental_revenue`, reached by configuring
`boundaries.valuation` plus a `revenueCard` entry.

`_resolve_economic_mechanism` checks only `EVALUATOR_MECHANISMS`, so the
transcript alone cannot establish `quality_decision_improvement`, `risk_avoidance`
or `incremental_revenue`. Only an operator can make those claims.
`quality_decision_improvement` and `risk_avoidance` still have no producer.
The intended source is a study reference.

An unrecognised value or one of the three operator-only mechanisms
appearing in an evaluator response resolves to the `unknown` sentinel and
abstains. The field is absent from the record's asserted mechanism claim
rather than clamped to a working default.

### Net value and the coverage list (EGV-14, EGV-15)

A successful, evaluated record carries `net_value`, `supplied_costs` and
`cost_coverage` alongside the existing `estimated_value`. `estimated_value`
remains the gross figure, unchanged in meaning. `net_value` is a sibling
field that subtracts every operator-supplied cost category
(`skills/revenium/references/config-schema.md`'s `costs` block) from
`estimated_value`.

`cost_coverage` names, in a fixed order, which categories were included,
which of those were supplied as a known zero, which are unknown and which
are deliberately excluded. Metered AI cost is the one deliberately-excluded
category. Revenium already holds the metered cost for the job and completes
that half of the subtraction on its side; this skill never nets AI cost
itself. No ratio is emitted here: the skill ships the operands (value,
costs, coverage) and Revenium derives ratios from figures it already holds.

### Abstention and the non-SUCCESS record (EGV-05, EGV-17)

A `newly_enabled_work` arc records its mechanism and omits the entire value
family: no `value_low`/`value_base`/`value_high`/`bounds_source`/
`currency`/`estimated_value`/`assumptions`/`net_value`. That mechanism has no
counterfactual human role by definition and asking for one is exactly what
produces invented numbers. This abstention carries `abstention_reason:
"mechanism_abstains_from_value"`.

For a `FAILED` or `CANCELLED` job, the skill writes a sidecar without calling the
evaluator. It records `supplied_costs`, `cost_coverage` and `double_counting_group`
but omits the same value fields (`abstention_reason: "not_evaluated_non_success"`).
Actual costs can still show negative ROI downstream without an invented value.
As described in "Failed
and cancelled arcs", the marker has no `assessment` key.

### double_counting_group (EGV-16)

Several jobs of one session carry the same `double_counting_group` id, so a
consumer can see they must not be summed naively. First-pass inference now
writes one job per classification, so this covers sessions classified before
that rule and any session where a second job reached the file another way.
`double_counting_group` groups same-session, multi-job records only.
It does not resolve cross-session or root-plus-subagent attribution. Job
inference runs only when the session is its own root
(`root_sid == session_id`), so a subagent session never independently
produces a second assessment record to relate to its root's. The record contains no allocation fraction, share or weight.
The model cannot establish how much value each job caused.

### The classified/unclassified/unallocated cost reconciliation (EGV-17)

EGV-17's second half is the metered-cost reconciliation, produced by
`hermes-report.sh`, not by the classifier. Every tick, the reporter
partitions the metered cost it observed into three `ATTRIBUTION_BUCKETS`:

- `classified`: metered cost the reporter split across real markers
  carrying an attribution, or carried forward from a classified session's
  latest classification onto its later growth.
- `unclassified`: metered cost on a session with no marker at all.
- `unallocated`: metered cost the reporter observed but did not attribute
  this tick.

The reporter emits one reconciliation line per tick in
`revenium-metering.log`, naming all three totals. The three sum back to the
observed total exactly: byte-exact for token fields, `Decimal`-exact for
cost. Operators can see how much metered spend the skill attributed and how much
it could not attribute.

These totals do not affect metering, ledger entries, CLI arguments or reportability.
`unallocated` counts only failed `revenium meter completion` calls. It excludes
rows skipped before an attempt because the ledger already has them, the growth
guard applies, the delta is zero or the split produced no rows. Expect `0.000000`
unless a `revenium` call fails during the tick.
