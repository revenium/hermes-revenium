# How it works

[← Documentation index](README.md)

Hermes checks the last local budget snapshot before a tool call. Once a minute,
`cron.sh` runs the reporting and budget checks you've enabled. The worker and
hooks exchange files under `~/.hermes/state/revenium/`.

The skill installer schedules the worker in your crontab. Hermes loads
`revenium-classifier` from `~/.hermes/plugins/` and runs three shell hooks from
`config.yaml` after approval. `SKILL.md` gives the agent a fallback halt check.

The native `revenium` plugin calls the same scripts from inside Hermes. Its worker
needs a hook to establish the profile's settings and stops when Hermes exits.
If the profile already has a metering crontab entry, the plugin leaves reporting
to cron. It defers an individual hook to an existing Revenium shell hook only
when Hermes has approved the command and the entry has no matcher.

The plugin checks its consent settings on each hook, so revoking permission
takes effect on the next hook even if credentials are cached. If the installer
wrote `consent.json`, its decisions stand until you explicitly transfer control
with `hermes revenium consent adopt`.

See [What's actually installed](../README.md#whats-actually-installed) for the
components and the files they use (`config.json`, markers, ledgers and the task,
job and role taxonomies).

## Token metering with task-type classification

Cron runs seven stages under one lock: `plugin-status.sh`, `hermes-report.sh`,
`guardrail-check.sh`, `tool-event-report.sh`, `api-event-report.sh`,
`outcome-metrics-report.sh` and `drain-status.sh`.

`hermes-report.sh` reads token deltas from `~/.hermes/state.db`. For each
classification, the plugin writes a `GUARDRAIL` marker followed by a `CHAT` marker.
The reporter combines the pair into one `revenium meter completion` with
`--operation-type CHAT` and the full delta.

The task taxonomy supplies `--task-type` and `--operation-type`. Markers that own a
job also carry `--agentic-job-id`. On supported CLIs, `--trace-name` uses the root
session's Hermes title, then its job name, then its first task type in order of
preference. Auxiliary and subagent rows also get `--parent-transaction-id` to link
them to the parent transaction.

Each ledger entry has the form
`HERMES:<session_id>:<total_tokens>:<unix_ts>:<muid>`. On a retry the reporter skips
a `(sid, total_tokens)` pair already in the ledger.

The `revenium-classifier` plugin reads session data directly. Without markers the
reporter uses `--task-type unclassified`. Once it has reported every marker, it
attributes subsequent usage to the latest classification and its job.

| Hook | When it runs |
|---|---|
| `on_session_end` | Runs after a one-shot CLI conversation or on expiry. A gateway session can stay open indefinitely. |
| `on_session_finalize` | Handles shutdown, expiry and reset. |
| `post_llm_call` | Runs after each completed turn so classification can start on the first turn. |
| `post_api_request` | Spools usage for each main-loop API call without classifying the session. |

Once a task marker exists, `_session_already_classified` prevents another task
classification. An invalid label produces an `unclassified` marker. A failed label
call writes no marker and skips job inference so the next hook can retry. After
two failures in the same process, the session-end hooks stop withholding the ready
file. The settle window normally lets cron report a session without markers after
600 seconds. If the classifier is healthy and the session still shows recent
activity, `hermes-report.sh` can wait up to `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`
(default `7200`, `0` disables the extra wait) for the first classification.
That gives the classifier time to link the turn to its job. Budget checks can't count the
held usage until the reporter sends it.

## Event-driven metering (the v1.5 path)

`hermes-report.sh` divides a session's token delta across markers. `post_api_request`
records the tokens each main-loop call used. It appends a record to the session
spool without a network call, LLM call or database read. In live mode,
`api-event-report.sh` sends one row per call using Hermes' `api_request_id`.

| Variable | Default | Effect |
|---|---|---|
| `REVENIUM_EVENT_METERING_MODE` | `shadow` | `shadow` compares usage locally. `live` sends eligible rows to Revenium. |
| `REVENIUM_LEGACY_COMPLETIONS` | `enabled` | `enabled` keeps the delta reporter billing; `disabled` requests a stop once the profile drains. |

Setting `REVENIUM_EVENT_METERING_MODE=live` alone lets either reporter claim a new session. Set
`REVENIUM_LEGACY_COMPLETIONS=disabled` after enabling live mode. [Event
metering](event-metering.md) explains how ownership affects billing.

You can request the change across the fleet. `drain-status.sh` checks each profile
independently. Legacy billing continues until the profile drains and stays on for
sessions in `legacyRetainedSids`.

When staleness is enabled, an open session must be inactive for at least
`max(REVENIUM_DRAIN_STALE_SECONDS, REVENIUM_CRON_SETTLE_SECONDS + 86400)` seconds.
The default `REVENIUM_DRAIN_STALE_SECONDS=604800` means seven days. The fleet in
[Event metering](event-metering.md) used `86400` with a 600-second settle window,
so `settle + 86400` set the minimum at 87,000 seconds (about 24.17 hours).
Sessions that end normally need not wait that long.

Rollback is the reverse: set `REVENIUM_LEGACY_COMPLETIONS=enabled` again, then
`REVENIUM_EVENT_METERING_MODE=shadow`.

## Auxiliary usage metering

Hermes also calls models for compression, title generation, approval, vision, web
extraction and session search. Earlier versions of the reporter omitted this usage.

`hermes-report.sh` runs `report_auxiliary_usage` after job outcomes. This pass runs
inside the reporter and does not add an eighth cron stage.
`outcome-metrics-report.sh` runs separately.

The reporter opens `state.db` read-only and selects rows in `session_model_usage`
with a non-empty `task`. An empty task mirrors the `sessions` totals. Reporting it
would count main-loop usage twice.

Each qualifying row produces a `revenium meter completion` with `--operation-type AUX`. The reporter sets `--task-type` to one of six `aux_*` labels or
`aux_unclassified` for an unknown task.

The reporter subtracts the previous cumulative total for each column in
`revenium-aux.ledger`. Rerunning cron with unchanged counters produces no duplicate
usage.

`REVENIUM_AUX_METERING` takes precedence over `auxMetering` in `config.json`. With
`disabled` or a Hermes build without `session_model_usage`, main-loop metering stays
byte-identical.

Auxiliary rows carry the session's `--agent`, so default `AGENT:IS:` rules include them.
`MODEL` and `PROVIDER` rules evaluate the auxiliary call's own model and provider, which
may differ from the main loop. `TASK_TYPE` rules must explicitly include the `aux_*`
labels.

The rule filters match these fields. The local checks don't establish whether an auxiliary row advances
the server-side guardrail counter on a live tenant.

See [Auxiliary usage migration](migration-auxiliary-usage.md) for the measured increase,
SQL to estimate your own usage and instructions for disabling auxiliary reporting.

## Agentic job tracking

The reporter creates jobs with `revenium jobs create` and records each business
outcome once with `revenium jobs outcome`. The original outcome is immutable. An operator correction adds a revision. The reporter
checks `~/.hermes/state/revenium/revenium-jobs.ledger` to avoid resending them.
`--agentic-job-id` links AI transactions to the job.

The reporter assigns spend to the first job marker after a task marker. A second
job for the same classification would have no traces or cost. The classifier
therefore saves at most one job per classification, normally on the first completed
turn. The first valid goal supplies the job ID, type and status. Other goals appear
in the name as space permits (`Scan X (also: Update the radar skill)`).

Only the main goal determines status, even on later checks. An unconfirmed side
task used to leave completed work `CANCELLED` and unevaluated.

If a subagent is still running, the classifier may not know how the job ended. It records `CANCELLED` and checks the updated transcript on later root
session turns. One status-only model call checks up to eight eligible jobs per
hook, rotating through larger sets. The classifier never rechecks `SUCCESS`,
`FAILED` or a guardrail halt.

A changed verdict adds a marker with the same job ID. The reporter uses the newest
verdict and holds an unresolved `CANCELLED` while the session is open. It reports
halt cancellations immediately. A new `SUCCESS` qualifies for evaluation as usual.
Once the reporter sends an outcome, a later verdict cannot replace it.

A one-shot `hermes chat -Q` run fires `on_session_end` after the turn and
`on_session_finalize` after Hermes flushes the transcript. Both hooks can recheck
a job still marked `CANCELLED`. Each check logs a line such as `job re-judge for sid=... checked N job(s), verdicts: 1=CANCELLED`. If the classifier cannot parse a
verdict, it logs a warning with an escaped, shortened excerpt of the response.

The initial inference and subsequent checks keep the first third of the transcript
budget for the beginning and the rest for the end. The earlier 6000-character prefix
often missed the final answer and led to `CANCELLED` verdicts. Each message gets up
to 500 characters except the final answer, which gets up to 2500. Cutting that
answer mid-list could make a complete result look unfinished and lead to `FAILED`.

The reporter includes the session's deployment `source` in `--metadata` on every
outcome. An assessment adds `schema_version` 2 and the nested groups below.

- `SUCCESS` without an assessment carries only the source.
- `FAILED` adds the classifier's short `failure_reason`.
- A guardrail cancellation (`guardrail-halt-*` job ID or job type `interrupted`)
  carries only the source.
- For any other `CANCELLED` outcome, the reporter adds its own `failure_reason`
  and `outcome_basis: undetermined`. This includes a job still unresolved when
  the session ends.

### The bounded `--metadata` envelope (D-01/D-02/D-03, EGV-19)

`jobs outcome` accepts one JSON object in `--metadata`.

For assessments, `schema_version` 2 replaces about thirty flat keys with base fields
and four nested groups: `value`, `basis`, `costs` and `estimator`. A golden fixture
pins the key order: `schema_version`, `source`, `status`, `session`,
`failure_reason`, `outcome_basis`, `corrected`, `correction_sequence`, `value`,
`basis`, `costs`, `estimator`, `metadata_truncated`. The object is compact
single-line JSON of at most 4096 bytes.

- `value` holds `reported` (the exact `--outcome-value` this call sent, absent when the flag
  was not sent), `low`, `base`, `high`, `currency`, `net` and `attribution` (an object with
  `fraction` and `basis`). `net` is `reported` less every amount in `costs.subtracted`, so it
  is never above the value Revenium displays. It appears only when `reported` is present and a
  cost was subtracted, meaning at least one non-zero amount in `costs.subtracted`. A
  supplied zero is still listed in `costs.subtracted` and `costs.known_zero`. The sidecar's
  own `net_value` is not forwarded: the classifier computes it from the base estimate.
- `basis` holds `evidence`, `mechanism`, `role`, `hours_saved`, `hourly_rate`, `confidence`
  and `study` (an object with `id` and `version`, both or neither). `evidence` says who priced
  the value: `CUSTOMER_CONFIGURED` for an operator-configured valuation boundary,
  `MODEL_ESTIMATED` for the model's own estimate. `hours_saved` and `hourly_rate` are always
  the model's assumptions, even when a rate card replaced the hours times rate product.
- `costs` holds `subtracted`, `not_counted`, `known_zero` and `ai_cost` (always the literal
  `metered_separately`). The reporter omits the list of included costs because
  it duplicates the keys in `subtracted`.
- `estimator` holds `name`, `model`, `provider`, `endpoint` and `versions` (an object with
  `prompt`, `taxonomy`, `policy` and `evaluator`).

Without an assessment, the reporter omits `schema_version`. For example, a `FAILED`
job with only `source` and `failure_reason` stays byte-identical to the
`jobs-outcome` golden fixture.

`evidence_class_authority` and `bounds_source` stay in the sidecar. See
[Evidence-class precedence and declaration authority](evidence-class-precedence.md)
for how the classifier chooses the evidence class. The evaluator's top-level `basis`
sentence also stays local. The reporter builds the `basis` group from an explicit
list of scalar fields. It reads the older `MODEL_ESTIMATED_DEMO` label as
`MODEL_ESTIMATED` and sends only the new label.

When the object exceeds the size limit, the reporter drops fields by group.
In the lists below, `basis.role` means the `role` key inside `basis`.

- **Base keys**: `schema_version`, `source` (the deployment source), `failure_reason` (a
  `FAILED` arc's short cause or the fixed reporter-written reason on an undetermined
  `CANCELLED` arc), `outcome_basis` (`undetermined`, on that same `CANCELLED` arc), `corrected`
  (present only on an operator correction) and `metadata_truncated` (present only when the
  byte ceiling removed something). The reporter keeps these fields.
  For corrections, `correct-assessment.sh` sends `jobs outcome-update` with `schema_version`, `corrected`, `correction_sequence`, `value`
  (`reported`, `currency`, `attribution`), `basis.mechanism` and a `prior` group. It has no
  byte ceiling or `metadata_truncated`. See [Value and ROI](value-and-roi.md).
- **The value family**: `value`, `value.attribution`, `basis.role`, `basis.hours_saved`,
  `basis.hourly_rate` and `costs`. The reporter removes attribution with the estimate it describes.
  It also removes the inferred role, the only evaluator prose sent, along with the other
  assumptions.
- **The provenance family**: `basis.evidence`, `basis.mechanism`, `basis.confidence`,
  `basis.study`, `estimator`, `session`, `status` and `correction_sequence`. These identify the
  estimator, its configured destination and whether the estimate qualified for reporting.

**A byte ceiling is enforced once, in the reporter, at emit.** `skills/revenium/scripts/hermes-report.sh` sets `_METADATA_CEILING_BYTES` to 4096 bytes.

The full ASCII example from Phases 42-45
measured under 1,000 bytes. Neither figure establishes a Revenium server limit.

For oversized payloads the reporter removes the value family first, then the
provenance family if necessary. It keeps base metering and removes any nested group
left empty rather than sending `{}`. If the `value` group is missing, check
`metadata_truncated: true`. The marker distinguishes a value that did not fit from a
job with no value and no `metadata_truncated` marker.

The resolver decides whether to report the estimate (EGV-18). The reporter applies
the size limit after that decision.

### Outcome timeline metrics

`outcome-metrics-report.sh` runs after `hermes-report.sh` has attempted job creation and
outcome reporting. It reads reportable assessment sidecars and builds four entries for the
job's Outcome timeline: estimated value, hours saved, assessment confidence and one unit of
the job type's declared `COUNT` metric.

The stage checks the job type's economics contract first. It creates a default only on a
`404`; an existing contract must declare the three fixed metrics with the expected types and
a valid `COUNT` `unitMetricKey`. Cron never passes `--yes` to replace an operator-managed
contract.

The append API offers no read, update, delete or server-side deduplication operation.
`revenium-outcome-metrics.ledger` records each successful `(job, metric, recordedAt)` append
and a non-blocking stage lock prevents a manual run from racing cron. The stage validates all
four values before sending any new entries. On retry the reporter skips entries already in the ledger. If any value is
invalid, it sends none of the four.

An installed CLI without `jobs outcome-metrics` makes this stage a no-op. The full contract,
including the correction limit and environment controls, is in
[Job value and ROI](value-and-roi.md#outcome-timeline-metrics).

## Subscriber attribution

With subscriber attribution enabled, the reporter uses `sessions.user_id` for `--subscriber-id`. On the reference host,
`display_name` held the channel ID in 146 of 275 Slack rows and was empty in 98
more. Prefixing the ID with its source (`<source>:<id>`) keeps actors on different
platforms distinct: `slack:U02C12JG78F`, `email:jane@corp.example`, `webhook:spike-test`.

Subagents inherit the root session's actor through the same parent lookup used for
`--agentic-job-id` and squad dimensions. The same rules apply to people, bots and apps.

All four `meter completion` paths check the installed `revenium` CLI for subscriber
support: markerless, marker-split and auxiliary reporting in `hermes-report.sh` plus
event reporting in `api-event-report.sh`. Unsupported flags are omitted. Sessions
without a resolvable actor send no subscriber flags.

Once you opt in, the `email` source defaults to sending a plaintext address in both the ID and
`--subscriber-email`. In obfuscated mode (`subscriberEmailMode` /
`REVENIUM_SUBSCRIBER_EMAIL_MODE`), the reporter uses an unsalted SHA-256 digest in
the ID and omits `--subscriber-email`. Slack and webhook IDs do not change.
[Subscriber attribution](subscriber-attribution.md) covers dictionary attacks, split
histories after a mode change and local name lookup with `subscriber-names.sh`.

## LLM outcome-value evaluation (experimental)

> See [Job value and ROI](value-and-roi.md) for configuration, bounds, abstention, costs,
> `net_value`, reportability, sidecar and wire formats, corrections and troubleshooting.

Evaluation is off by default. When enabled, the classifier makes one separate,
bounded LLM call to your configured provider for a `SUCCESS` job. It skips `FAILED`
and `CANCELLED` jobs. The model supplies assumed hours saved and a loaded hourly
rate. The classifier caps each input independently with `maxHoursSaved` and
`maxLoadedRate` before deriving the value.

The result is an unverified model estimate. It is neither measured savings nor
customer confirmation. Revenium combines the reported value with metered cost to
calculate the displayed ROI. The estimate alone does not establish ROI. See
[`references/config-schema.md`](../skills/revenium/references/config-schema.md) for
bounds and validation rules.

`config.json` omits `llmOutcomeEvaluation` by default. A missing, unreadable or
malformed configuration disables evaluation. With evaluation off, the test output remains byte-identical to the
`jobs-outcome.golden.json` fixture.

The classifier writes `evaluated`, `abstained`, `invalid` and `timed-out` through
Python's `revenium_classifier` logger. These messages follow Hermes' logging
configuration and don't appear in `revenium-metering.log`:

- `revenium-classifier: outcome evaluated job=%s value=%s %s`
- `revenium-classifier: outcome evaluation abstained for job=%s`
- `revenium-classifier: outcome evaluation invalid for job=%s`
- `revenium-classifier: outcome evaluation timed-out for job=%s`

Cron writes `deferred` and `reported` to `revenium-metering.log` with these prefixes:

- `outcome deferred: id=` (its aged form logs as `wedged job (no create confirmed after`)
- `Outcome reported: agentic_job_id=`

The six outcomes span two log destinations. For each profile, the "LLM OUTCOME
EVALUATION" section of `diagnose.sh` shows the switch, selected evaluator and cron
counts (`deferred`/`wedged` and `reported`). It tells you where to find the other
four in the Hermes logs.

**Live verification against a real tenant (2026-08-24).** A Hermes session on an isolated development tenant produced an inferred job and reported its outcome exactly once
across two cron ticks. `revenium jobs roi <id>` returned the value but omitted
`evidence_class: MODEL_ESTIMATED`, evaluator, confidence and other provenance. That
metadata was visible through `jobs outcome-history` only. In that run the ROI view alone didn't distinguish the model estimate from a measured value.

The evaluator declined to produce a value for a trivial task. For a separate engineering
task, it produced a bounded `$250.00` estimate (`2.0` hours at `$125/hr`, confidence `0.9`).
The outcome is immutable and remains in the development tenant.

**What this run did NOT prove.** The run covered one workstation, one development tenant, one
evaluator model and two ticks. It did not test fleet behavior, concurrent ticks, another
provider or value divided by non-zero metered cost. The free-tier model produced `$0.00`
metered cost and a null ROI.

Evaluator metadata identifies the implementation. The separately recorded `model` field,
read from `response.model`, identifies the model returned by the provider response.

### Inference locality facts (D-06, AMEND-D-07, EGV-21)

Each assessment records the provider name and one address class derived from the
profile's `config.yaml`: `loopback`, `private`, `public` or `unset`.

A `base_url` can contain an internal hostname, port, path or credentials. The
assessment discards the raw endpoint after deriving its address class. Only the
class and resolved provider name (`inference_provider`) identify the configured
destination in the report. The classifier does no DNS lookup and treats an
unverifiable hostname as `public` rather than guessing `private` or `loopback`.

The class reflects the configured endpoint at read time. It cannot detect failover
during a request. `evaluator` and `evaluator_version` identify the implementation.
Only `model`, taken from the response, can reflect a change of model.

Configuration does not verify where the request went or how a provider processed,
logged or retained the data.

## Tool-event metering

With recording enabled, `post_tool_call` captures each Hermes tool call (name, duration in milliseconds,
success or failure, `tool_call_id`, session ID, error message) into
`~/.hermes/state/revenium/tool-events/<sid>.jsonl`.

The hook makes no network call and exits 0 on internal errors so a logging failure
won't block the agent. With reporting enabled, `tool-event-report.sh` sends each new record through
`revenium meter tool-event` and tracks `<sid>:<tool_call_id>` in
`revenium-tool-events.ledger`.

## Guardrail enforcement

With budget enforcement enabled, `pre_llm_call` and `pre_tool_call` read
`guardrail-status.json` when they run. A halt affects subsequent calls. It can't
interrupt work in progress. The check in `SKILL.md` is a fallback.

| State | What happens |
|---|---|
| All rules OK | Hermes continues without a warning. |
| A rule in the warn band | The hook warns once per (session, ruleId). Unresolved sessions share one warning per rule. |
| An enforcing rule blocks in autonomous mode | The worker sets `halted` and sends a notification with the latest available enforcement event. `pre_tool_call` returns `action: block` and `pre_llm_call` adds the halt directive to the model's context. |
| Status file missing or unreadable | The hooks allow the call. |

For the skill installation, `install-hooks.sh` registers the three shell hooks and
`uninstall-hooks.sh` removes them. Approve the hooks in `hermes chat` before
relying on them.

With budget enforcement enabled, `guardrail-check.sh` refreshes
`guardrail-status.json` each tick. It notifies you
only when the agent enters a halt. Halts do not clear automatically. Use
`clear-halt.sh` to resume. The cleared rule can still show `block` but won't
halt the agent again in the same budget window. Other rules can still halt it.

The full halt contract, including the exact string the agent must emit verbatim, is in
[`SKILL.md`](../skills/revenium/SKILL.md).

## The `/revenium` command

With the skill installed, run `/revenium` inside Hermes to see the configured rule IDs, each rule's last
known state, autonomous mode and halt status. Choose `reconfigure` to replace the
budget rules or `done` to leave them alone. Confirming recreation deletes the old rules
and creates new ones. You can cancel before deletion.

For the native plugin, run `hermes revenium status` or `hermes revenium budgets`
in a terminal. Budget setup can reuse a matching rule. A cancellation can also
return exit code `0`, so the plugin requires an explicit `completed` result
before it writes `autonomousMode` or prints next steps.
