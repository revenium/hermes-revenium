# Evidence-class precedence and declaration authority

[← Back to the docs index](README.md)

A rate card can supply an hourly rate while the model estimates the hours. To see why
the record says `CUSTOMER_CONFIGURED`, check `evidence_class_authority` in the local
sidecar. A value of `valuation` identifies the source of the label. It doesn't establish
that anyone measured the hours.

The classifier takes `evidence_class` from declarations in installed code, in this order:
`evidence > valuation > classification > evaluator`. It skips empty declarations and
`MODEL_ESTIMATED`. If the first remaining declaration fails validation, the classifier
falls back to `MODEL_ESTIMATED` with authority `evaluator` instead of trying another class.

For a valued assessment, the valuation declaration follows the implementation that
priced the job. If `revenue_card_valuation_fixture` finds no matching entry and delegates
to `hours_times_rate`, the card alone doesn't justify `CUSTOMER_CONFIGURED`.

For label definitions and the assessment schema, see
[`references/job-declaration.md`](../../skills/revenium/references/job-declaration.md) and
[Claim distinctions and evidence boundaries](../reference/claim-distinctions-and-evidence-boundaries.md).

## Scope

Phase 48 recorded the trust decision (RECON-03) and proposed a three-boundary rule
(RECON-04). Phase 50 amended and implemented it on 2026-08-30. The source locations,
registration counts and test results below refer to those revisions. Today, the classifier also needs `classifyTasks` consent to infer jobs.
Assessment requires `estimateJobValue` consent and `llmOutcomeEvaluation.enabled` set
to `true`. None of those settings determines the evidence class.

## The reconciliation verdict

Phase 48 upheld `classifier.py:1160` and corrected the EGV-02 deferral in
`docs/records/internal-milestones.md:110`. Trusted code can declare an `evidence_class` other
than `MODEL_ESTIMATED` at import time. The evaluator response arrives later and cannot
supply that declaration. The two paths aren't "the same mechanism".

### The call chain, re-derived from the code

Before Phase 50, `_declared_evidence_class(evaluator: str) -> str` (`classifier.py:1160`)
resolved only the evaluator's declaration:

1. `_declared_evidence_class` (`classifier.py:1160`) took the evaluator name from the caller.
2. `evaluators.resolve_evidence_class(name)` (`evaluators.py:130-134`) queried the
   `output_assessment` registry.
3. `BoundaryRegistry.resolve_evidence_class(name)` (`boundary_registry.py:169-176`)
   looked up `name` in `self._entries`. It returned the `evidence_class` that `register()`
   stored at import time or `""` for a missing entry.
4. `evidence.resolve_declared_class(declared, allowed, default)` (`evidence.py:226-262`,
   called from `classifier.py:1218`) returned `declared` only for a nonempty string in
   `allowed`. Otherwise it returned `default`.

A non-string or missing name returns `""`. The allow-list check returns its default on
exceptions (`evidence.py:250-263`). The outer handler returns `_forced_evidence_class()`
for import or lookup failures (`classifier.py:1197-1220`).

### The structural guarantee, stated precisely

`_forced_evidence_class()` (`classifier.py:1141-1157`) takes no arguments. The original
`_declared_evidence_class(evaluator: str)` (`classifier.py:1160`) took only the configured
name. Neither received the evaluator response. That protection depends on callers too:
passing `raw` directly or deriving the name from `raw` would break it.

### The trust boundary, named exactly

Installed code declares a class in a top-level `register(...)` call at import time.
`_boundary_impl_name(key, default)` (`classifier.py:2860`) reads `boundaries` from
`config.json`. An operator can select an existing implementation but can't create a
new declaration by editing the file.

### The corrected register() inventory: nine, not six

Phase 48 found nine `register(...)` calls that declared an `evidence_class`:

| # | Source | Registered name | Boundary | Declared `evidence_class` |
|---|-----------|------------------|----------------------|----------------------------|
| 1 | `evaluators.py:179` | `stub` | `output_assessment` (evaluators) | `_br.MASQUERADE_CLASS` (`MODEL_ESTIMATED`) |
| 2 | `evaluators.py:222-226` | `system_of_record_assessment_fixture` | `output_assessment` | `OUTCOME_OBSERVED` |
| 3 | `classification.py:367-371` | `keyword_classification_fixture` | `classification` | `ACTIVITY_MEASURED` |
| 4 | `valuation.py:315-319` | `rate_card_valuation_fixture` | `valuation` | `CUSTOMER_CONFIGURED` |
| 5 | `evidence.py:320-324` | `confirmation_workflow_evidence_fixture` | `evidence` | `CUSTOMER_CONFIRMED` |
| 6 | `classifier.py:750-751` | `llm` | `output_assessment` (evaluators) | `_LLM_EVIDENCE_CLASS_LITERAL` (`MODEL_ESTIMATED`) |
| 7 | `classifier.py:815-816` | `llm` | `classification` | `_LLM_EVIDENCE_CLASS_LITERAL` |
| 8 | `classifier.py:879-880` | `hours_times_rate` | `valuation` | `_LLM_EVIDENCE_CLASS_LITERAL` |
| 9 | `classifier.py:943-944` | `config_opt_in` | `evidence` | `_LLM_EVIDENCE_CLASS_LITERAL` |

Rows 6-9 all declare `MODEL_ESTIMATED`. A conflict therefore requires a non-default
implementation. `reporting.py:78-81` and `cohort_impact.py:104-106` had no registrants.
A missing registry entry differs from an entry that declares `""`, though both resolve
to the same empty string.

### D-02's causal-label refusal does not exist in the tree today

At the time of Phase 48, `classifier.py:1218` passed all nine `EVIDENCE_CLASSES`
(`classifier.py:1100-1108`) to `evidence.resolve_declared_class`. That check would have
accepted `EXPERIMENTAL_IMPACT` from a trusted evaluator. Phase 50 narrowed the set to six.

### What Phase 43's promotion architecture proves, and what it does not

`_hostile_evaluator_response()` attempts eight ways to change the recorded class
(`tests/test_phase43_evidence_grading.py:416-479`). The static check looks for reads of
`_PROMOTION_FORBIDDEN_KEYS` (`:484-493`) on `raw`. Neither test decides which classes a
trusted registrant may declare. Phase 45 (D-06 AMENDED) still resolved only the evaluator
registry. The Phase 48 decision didn't change that code or Phase 43's EGV-13 constraint.

## The precedence rule

Phase 48 proposed checking `evidence` > `valuation` > `evaluator` and accepting the
first nonempty `evidence_class`. If all three were empty, `_forced_evidence_class()`
would supply the default.

### Amendment (2026-08-30, Phase 50 Task 1 checkpoint "option-b"): the walk widens to four legs, and a vote must be non-forced, not merely non-empty

The default `config_opt_in` declares `MODEL_ESTIMATED` (`classifier.py:943-944`).
Stopping at the first non-empty declaration would always select that default when active,
hiding `CUSTOMER_CONFIGURED` on `valuation` and `OUTCOME_OBSERVED` on the evaluator.
The proposal also omitted `classification`, where `keyword_classification_fixture`
declares `ACTIVITY_MEASURED` (`classification.py:367-371`).

The amended rule checks `evidence > valuation > classification > evaluator`. It skips
non-strings, empty strings and `EVIDENCE_CLASS_MODEL_ESTIMATED`. The first remaining
declaration must pass the allow-list. If none qualifies or the winner fails validation,
return `_forced_evidence_class()` with authority `evaluator`.

`tests/test_phase45_boundary_fixtures.py::FixtureMatrixTests` (plan 50-03) verified that
all four fixture classes, including `CUSTOMER_CONFIRMED`, reach the record. This met
DECL-04 and Phase 50 criterion 1 without narrowing either.

### Why the other two candidates were rejected

Treating `MODEL_ESTIMATED` as a minimum still leaves a choice between `CUSTOMER_CONFIGURED` on a rate card
(`valuation.py:315-319`) and `CUSTOMER_CONFIRMED` on a confirmation workflow
(`evidence.py:320-324`). The labels describe different sources of evidence.

Assigning each field to one registry works for `estimated_value` (`classifier.py:1467`)
and `reportability_status` (`classifier.py:2017`). Giving `evidence_class` exclusively to
`evaluators` would ignore other declarations rather than resolve the conflict in D-03.

### One rule site, not one record site

DECL-02 requires one implementation of the rule. Both `_validate_assessment`
(`classifier.py:1553`) and `_build_job_assessment` (`classifier.py:2389`) needed the
result. They previously shared `_declared_evidence_class(evaluator)`.

### The causal-label refusal (D-02), carried into this rule

The allow-list rejects `ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT` and
`EXPERIMENTAL_IMPACT` even if trusted code declares them. It accepts `ACTIVITY_MEASURED`,
`OUTCOME_OBSERVED`, `CUSTOMER_CONFIGURED`, `CUSTOMER_CONFIRMED`, `OUTPUT_OBSERVED` and
`MODEL_ESTIMATED`.

Phase 50 narrowed the `allowed` argument at `classifier.py:1218` from the full
`EVIDENCE_CLASSES` set. The existing `evidence.resolve_declared_class(declared,
allowed, default)` check (`evidence.py:226`) enforces EGV-13. Installing a plugin can't
turn a cohort estimate into evidence that one job caused an outcome.

### Conflicting declarations, recorded (D-03)

D-03 originally proposed recording both a conflict and its winner. The amendment of
2026-08-30 records only `evidence_class_authority`. That field identifies the source of
`evidence_class` even on fallback. It doesn't tell you whether another implementation
declared a different class. To check for disagreement, compare the active registrations
and configuration at assessment time.

`_EVIDENCE_CLASS_AUTHORITIES = ("evidence", "valuation", "classification", "evaluator")`
(`classifier.py:1174`) limits the field to four names. The longest, `classification`,
takes 14 bytes. Recheck the width before adding a name. The local sidecar retains the
authority. The `schema_version` 2 `jobs outcome --metadata` payload includes only the
class in `basis.evidence`.

### The plumbing consequence

Originally, `_validate_assessment` resolved the valuation implementation at
`classifier.py:1467`. `_resolve_reportability_status` resolved evidence at
`classifier.py:2017`. `_build_job_assessment` received only `evaluator`. The callers
needed `_boundary_impl_name(key, default)` (`classifier.py:2860`) and each registry's
`resolve_evidence_class(name)` (`boundary_registry.py:169-176`) to supply declarations.

The 2026-08-30 amendment introduced `_evidence_class_precedence(
evaluator, valuation_declared, evidence_declared, classification_declared) -> tuple[str, str]`
(`classifier.py:1275`). It returns the class and authority. `_declared_evidence_class`
(`classifier.py:1210`) defaults the three new arguments to `""` and returns only the class
for compatibility. Both record builders can use the pair directly. When a validated
assessment already contains the pair, the sidecar builder preserves it.

### Fail-open, preserved

The classifier skips missing registrations and empty declarations. An
exception during resolution returns `_forced_evidence_class()` with authority `evaluator`.

### Promotion safety

DECL-03 forbids deriving any precedence argument from `raw`. The caller chooses the name
with `_boundary_impl_name` from `config.json` and reads the declaration through
`BoundaryRegistry.resolve_evidence_class` from the entry created at `register()` time.

The Phase 43 static check looks for `evidence_class` and other `_PROMOTION_FORBIDDEN_KEYS`
(`tests/test_phase43_evidence_grading.py:484-493`). Its scope matters
(`tests/test_phase43_evidence_grading.py:550-575`):

"Deliberately scoped to the `raw` NAME within these three functions, and to a NAMED forbidden-key
set." Three edits would therefore pass it:

1. `_find_forbidden_raw_reads` visits only functions in `_scoped_function_defs`. It misses
   a read of `raw['evidence_class']` in a helper those functions call.
2. Mapping a field outside `_PROMOTION_FORBIDDEN_KEYS` to a class escapes the check.
3. The check matches `raw` by name (`_UNTRUSTED_PARAM_NAME`). It misses reads through an alias.

`PromotionTests` (`:626`) exercises `_hostile_evaluator_response()` through record
construction. Keep that behavioral test alongside the static check. When moving a read
into a helper, extend `_scoped_function_defs` to cover it.

### Boundary cases

When two boundaries declare the same allowed class, the first supplies the authority.
The classifier never ranks the nine labels (`classifier.py:1078-1097`). The sidecar
records no separate conflict flag.

A missing entry (`self._entries.get(name)`) and a registered `""` both resolve to `""`
(`boundary_registry.py:169-176`). The classifier skips both. If no boundary supplies a
non-default class, it uses `_forced_evidence_class()`.

## Falsification conditions

Phase 48 recorded four tests of the proposal before implementation (RECON-04, ROADMAP
criterion 3, D-11 and D-12). Each had a required response. The dated outcome below
records what the team found.

### Falsifier 1 — an adversarial fixture obtains a boundary-declared class

If untrusted output determined the persisted `evidence_class` through
`_validate_assessment` or `_build_job_assessment`, Phase 50 would stop and record EGV-02
as a won't-fix. Matching a class by coincidence isn't enough. The test must trace the
value back to the response rather than a `register()` declaration.

Phase 43's `PromotionTests` (`tests/test_phase43_evidence_grading.py:626`) tried eight
attacks. `test_a1_direct_label_promotion_is_ignored` (`:668`) rejected `EXPERIMENTAL_IMPACT`.
The static check (`:560-621`) covered `_PROMOTION_FORBIDDEN_KEYS`. Phase 50 also had to
test the new arguments. Falsifier 3 covers trusted registrations separately.

### Falsifier 2 — the rule cannot be sited once

If `_validate_assessment` and `_build_job_assessment` each implemented precedence,
changing one could leave the records inconsistent. An earlier version of `evaluators.py`
made a similar mistake: `LLM_EVALUATOR_VERSION if name == "llm" else ""` lost every other
registrant's version. `boundary_registry.py` now stores `version` at registration.

DECL-02 required extracting a shared function in `classifier.py` if the callers couldn't
reuse `_declared_evidence_class`. The priority order would stay the same.

### Falsifier 3 — a causal label becomes reachable from config

If any trusted registration could put `ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT` or
`EXPERIMENTAL_IMPACT` on an individual assessment, Phase 50 had to narrow `allowed`
(`classifier.py:1218`) and retest each boundary before release. The original
`EVIDENCE_CLASSES` check admitted all nine. This would require a D-02 fix, not rejection
of D-01.

### Falsifier 4 — feature-off behaviour shifts

Any change to `hermes-report.sh` metadata, assessment files or ledger lines with
`llmOutcomeEvaluation.enabled=false` would block release under EGV-22. The remedy was
to gate resolution on `_llm_evaluation_enabled` and rerun `tests/test_phase46_feature_off.py`
(`:219`, D-08) across two ticks.

Checking for `boundaries` instead would change behavior. `_boundary_impl_name(key, default, …)`
(`classifier.py:2860`) selects the built-in even when the object is missing. Omitting
`boundaries` doesn't disable evaluation.

## The won't-fix trigger

Only Falsifier 1 would invalidate D-01. The Phase 50 ROADMAP specified the alternative:
"or, if Phase 48 concluded EGV-02 cannot close without reopening a path Phase 43 shut, the
phase's honest output is a documented won't-fix with reasoning recorded, matching how Phase
31 closed unbuilt on its own pre-committed gate." Falsifier 2 required a shared function.
Falsifiers 3 and 4 required fixes before release.

Phase 31 documented withdrawals in `docs/auxiliary-usage-sizing.md` as "Withdrawn (date) — reason. Not
failed." Phase 50 would have recorded separate reasons for withdrawing DECL-01 and DECL-04.
The dependent LIVE-03 (ROADMAP Phase 52 criterion 2) would have closed under the same
condition in REQUIREMENTS.md: "Conditional on DECL-01 building — if EGV-02 closes as a recorded won't-fix, this
requirement closes with it, explicitly, not silently".

Phase 51 uses the same rule for `--mechanism`. A mechanism cannot change `evidence_class`
(MECH-03) and a study reference cannot set a mechanism (MECH-05). Those constraints would
still apply if Phase 50 withdrew multi-registry resolution. Keeping one rule avoids the
conflicting interpretations in `classifier.py:1160` and `docs/records/internal-milestones.md:110`.

## Phase 50 outcome (2026-08-30)

Phase 50 shipped the amended rule. None of the four tests blocked release.

### Falsifier 1 — an adversarial fixture obtains a boundary-declared class

Plan 50-02, Task 3 returned `ship`. All six behavioral checks
(`PromotionUnderPrecedenceTests`) and four static checks (`SignatureGuardTests`) returned
`PASS`. Test 2 added five keys to the hostile response: `valuation_declared`,
`evidence_declared`, `evidence_class_authority`, `boundaries`, `boundary_impl`. The record
was identical. Neither caller reads those keys from `raw`. Both look up the configured
implementations independently.

Static property 3 checked the syntax tree. Every argument traced to a name or a boundary
lookup rather than `raw`. See `.planning/phases/50-declaration-authority/50-02-SUMMARY.md`
for all ten checks.

### Falsifier 2 — the rule cannot be sited once

`_evidence_class_precedence` (`classifier.py:1275`) implements the rule
once. `_validate_assessment` (`classifier.py:1548`) and `_build_job_assessment`
(`classifier.py:2431`) resolve declarations locally, call `_evidence_class_precedence`
(`:1756`, `:2575`) and unpack the class and authority. DECL-02's "exactly one call site"
refers to the rule, not the number of record builders.

### Falsifier 3 — a causal label becomes reachable from config

`_DECLARABLE_EVIDENCE_CLASSES`
(`classifier.py:1184-1207`) limits `allowed` to six labels by subtracting three from
`EVIDENCE_CLASSES`: `ASSOCIATIONAL`, `QUASI_EXPERIMENTAL_IMPACT` and `EXPERIMENTAL_IMPACT`.
An assertion checks the set at import time.

Plan 50-02, Task 1, Test 3 registered a fixture declaring `EXPERIMENTAL_IMPACT` through
`boundaries.valuation`. The classifier rejected it and used the fallback with authority
`evaluator` rather than `valuation`. Plan 50-03 tested the same check for evidence,
classification and evaluator registrations.

### Falsifier 4 — feature-off behaviour shifts

Both calls to `_evidence_class_precedence` depend on
`_llm_evaluation_enabled` (`classifier.py:3753` and `:3772`). With evaluation off,
neither resolves precedence. EGV-22 depends on that check, not the presence of
`boundaries`. Task 1 reran `tests/test_phase46_feature_off.py` and confirmed byte-identical
results across two cron ticks with `llmOutcomeEvaluation.enabled=false`:

```
$ python3 -m unittest tests.test_phase46_feature_off -v
Ran 11 tests in 71.103s
OK
```

### Reachability and conflict determinism (DECL-04)

`FixtureMatrixTests` (plan 50-03) passed each fixture through `_validate_assessment`
and `_build_job_assessment`. The sidecar recorded all four classes under the respective
configurations. These tests verify label selection. The fixtures don't check a live
customer system.

| Recorded class | Boundary | Fixture result |
|---|---|---|
| `CUSTOMER_CONFIRMED` | `evidence` | Passed |
| `CUSTOMER_CONFIGURED` | `valuation` | Passed |
| `ACTIVITY_MEASURED` | `classification` | Passed (added in option-b) |
| `OUTCOME_OBSERVED` | evaluator name | Passed |

`ConflictDeterminismTests` (plan 50-03) covered all six pairs, two three-way conflicts and
one four-way conflict. The results held across three reruns and another with the keys in
`config.json`'s `boundaries` object reversed. A syntax-tree check ruled out sorting, taking
minima or maxima and comparing labels by rank.

Phase 50 met ROADMAP criterion 1 and closed DECL-04 without using or recording the
"or superseded" alternative.

### The full-suite verification this outcome rests on

```
$ python3 -m unittest discover -s tests -p 'test_*.py' -v
Ran 1248 tests in 1108.332s
OK (expected failures=1)
```

The run had no `FAIL:` or `ERROR:` lines. `expected failures=1` refers to the documented
`expectedFailure`. The intermittent `test_a27` floor regression would have produced
`FAILED (failures=1, expected failures=1)` and a `FAIL:` line. Neither `test_a27` nor the
`supports_flag` squad capability probe failed on this run.

The suite grew from 1203 tests on `origin/main` before Phase 50 to 1248 at the Phase 50
checkpoint. The four plans added 45 tests (14 in 50-01, 10 in 50-02 and 21 in 50-03).
None were removed or weakened. See `.planning/phases/50-declaration-authority/50-VERIFICATION.md`.

## Appendix: restatement-site sweep

Phase 48 checked six references to RECON-03 (D-10). The verdicts below describe the
code and documentation at that checkpoint, before Phase 50 changed resolution.

| Site | Source at review | Original claim | Finding | Edited? |
|---|---|---|---|---|
| A | `docs/reference/claim-distinctions-and-evidence-boundaries.md:319-333` (post-48-03; the pre-edit sweep found this paragraph at lines 319-331) | Pre-edit: "Not true today: a configured boundary's own declared class does not reach the persisted record ... This was left open rather than patched because closing it needs a cross-boundary precedence rule that no decision covers ... and because letting a boundary declaration raise a recorded class is the same mechanism as the promotion path this product structurally closed elsewhere; patching around that mechanism here would reopen it by a side door." | Phase 48 changed no runtime behavior. Lines 319-326 ("Not true today ... under-claims rather than over-claims") remained accurate. D-01 corrected the reasoning in lines 328-331 ("the same mechanism as the promotion path ... reopen it by a side door", now lines 328-333). Trusted registration and model output have different sources. | Yes. Plan 48-03 revised only the reasoning and linked here. This plan changed only `docs/records/evidence-class-precedence.md`. |
| B | `boundary_registry.py:25-32` (module docstring, the `register()` contract paragraph) | "This is a DIFFERENT threat model from the one classifier._forced_evidence_class() defends ... A registration-time declaration never touches evaluator output either ... Neither pattern subsumes the other." | The registry and model response have separate trust rules (D-01). | No. |
| C | `cohort_impact.py:46-60` (module docstring paragraph) | "A registered estimator's result can never be represented as individually-observed causality. The mechanism is STRUCTURAL, not a check: this registry is a separate BoundaryRegistry instance that classifier._declared_evidence_class NEVER consults ..." | At this checkpoint `_declared_evidence_class` consulted only `output_assessment`. | No. |
| D | `evaluators.py:38-50` (module docstring paragraph) | "The validator derives evidence_class from the resolved evaluator's OWN registration-time declaration (Phase 45, D-06 AMENDED ...)" | The evaluator registry alone supplied the class at that checkpoint. | No. |
| E | `evidence.py:50-66` (module docstring paragraph) | "...this module does NOT decide an implementation's evidence class. The class is DECLARED at register() time by trusted code (D-06 AMENDED, the same mechanism every other boundary in this phase uses) ..." | Here "same mechanism" refers to the `register()`/`resolve()` calls shared by Phase 45 registries. Site A equated a declaration with promotion through model output. | No. D-10 required this review to be "visible even where no edit follows". |
| F | `docs/records/internal-milestones.md:187-188` (numbered list, "### Decisions worth carrying forward" closing section) | "5. Record the direction of an error. EGV-02 was deferrable precisely because it under-claims; that fact turned a would-be blocker into a documented gap." | RECON-03 left the lesson intact. D-08 recorded the correction at line 110. | No. |

`48-CONTEXT.md` named A through D. Searching `docs/` and the plugin tree for "same
mechanism", "different threat model", "structurally", "promotion path" and "reopen"
also turned up E and F. The search could miss other wording. To extend it, try
"masquerad", "trusted registrant" or "cross-boundary precedence".
