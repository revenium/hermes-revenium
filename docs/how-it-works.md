# How it works

[← Documentation index](README.md)

Hermes checks the latest local budget snapshot before calls. Once a minute,
`cron.sh` runs enabled checks and reports usage. Hooks and the worker share
`~/.hermes/state/revenium/`.

The skill installer schedules cron. Hermes loads `revenium-classifier` from
`~/.hermes/plugins/` and runs approved shell hooks from `config.yaml`.
The native `revenium` plugin starts its worker after a hook establishes profile
settings and stops it when Hermes exits. It defers to existing profile metering
cron entries and to individual approved Revenium shell hooks without matchers.

The plugin checks consent on every hook, even with cached credentials. Installer
`consent.json` decisions stand until `hermes revenium consent adopt`.

Each process handles one profile. The classifier, the hooks' spool and every reporter
work only on sessions of the profile the process runs in, and consent comes only from that
profile's state. On a gateway that serves several profiles, sessions owned by another
profile (and their subagents) are skipped: no model call, no marker, nothing reported, no
ledger line. The reporters count them in their Done lines. Run one gateway per profile to
meter each one. See [Fleet](fleet.md#deployment-modes).
See [What's actually installed](../README.md#whats-actually-installed).

## Token metering with task-type classification

Cron runs seven stages under one lock: `plugin-status.sh`, `hermes-report.sh`,
`guardrail-check.sh`, `tool-event-report.sh`, `api-event-report.sh`,
`outcome-metrics-report.sh` and `drain-status.sh`.

`hermes-report.sh` splits token growth in `~/.hermes/state.db` across classifications.
Each `GUARDRAIL`/`CHAT` pair produces one `revenium meter completion` with
`--operation-type CHAT` and its full share. The taxonomy supplies `--task-type`
and `--operation-type`. Without markers the reporter uses `--task-type unclassified`.
Later growth follows the latest classification and job (`--agentic-job-id`).

Supported CLIs use the root session title, job name or first task type, in that
order, for `--trace-name`. Auxiliary and subagent rows use `--parent-transaction-id`.
The ledger stores `HERMES:<session_id>:<total_tokens>:<unix_ts>:<muid>` and retries
skip recorded `(sid, total_tokens)` pairs.

| Hook | When it runs |
|---|---|
| `post_llm_call` | After each completed turn, starting with the first. |
| `on_session_end` | After one-shot CLI conversations or expiry. Gateway sessions can stay open indefinitely. |
| `on_session_finalize` | On shutdown, expiry or reset. |
| `post_api_request` | After each main-loop API call. Records usage without classifying. |

Classification stops at the first task marker. Invalid labels yield `unclassified`.
A failed label call skips job inference and leaves no marker so another hook can
retry. After two failures in one process, end hooks release the ready file.

Markerless sessions normally settle after 600 seconds. With recent activity and a
healthy classifier, the reporter can wait up to `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`
(default `7200`, `0` disables the extra wait) for classification. Budget checks
can't count held usage until reporting.

## Event-driven metering (the v1.5 path)

`post_api_request` writes locally without network, model or database calls.
`api-event-report.sh` compares usage locally by default (`shadow`). In `live`
mode it sends one eligible row per API call using `api_request_id`.

Set `REVENIUM_EVENT_METERING_MODE=live` before `REVENIUM_LEGACY_COMPLETIONS=disabled`.
The default for `REVENIUM_LEGACY_COMPLETIONS` is `enabled`, so changing only
`REVENIUM_EVENT_METERING_MODE` lets either reporter claim sessions. `drain-status.sh` checks each
profile independently. Legacy billing stays enabled until drain and continues for
`legacyRetainedSids` afterward.

Open sessions need `max(REVENIUM_DRAIN_STALE_SECONDS, REVENIUM_CRON_SETTLE_SECONDS + 86400)`
seconds of inactivity when staleness is enabled (default `REVENIUM_DRAIN_STALE_SECONDS=604800`,
seven days). Ended sessions use the settle window. For rollback, restore
`REVENIUM_LEGACY_COMPLETIONS=enabled` before `REVENIUM_EVENT_METERING_MODE=shadow`.
See [Event metering](reference/event-metering.md) for ownership and rollback risks.

## Auxiliary usage metering

After job outcomes, `hermes-report.sh` reads `session_model_usage`
in `state.db` (read-only) for compression,
titles, approvals, vision, web extraction and session search. Empty `task` rows
duplicate main-loop totals and are skipped. `revenium-aux.ledger` tracks cumulative
counts per column so `revenium meter completion` reports only growth with
`--operation-type AUX` and one of six `aux_*` labels or `aux_unclassified`.

`REVENIUM_AUX_METERING` overrides `auxMetering` in `config.json`. With `disabled`
or no usage table, main-loop metering stays byte-identical.

Default `AGENT:IS:` rules match the session's `--agent`. `MODEL` and `PROVIDER`
match the auxiliary call itself. `TASK_TYPE` requires explicit `aux_*` labels.
Local matches don't prove live server counters advance. See
[Auxiliary usage migration](migration-auxiliary-usage.md) for estimates and controls.

## Agentic job tracking

`revenium jobs create` precedes `revenium jobs outcome`.
`~/.hermes/state/revenium/revenium-jobs.ledger` prevents resends. Corrections add
revisions without replacing the original outcome.

Spend follows the first job marker after a task. The classifier saves at most one
job per classification, usually on the first completed turn. The first valid goal
determines ID, type and status. Other goals can appear in the name
(`Scan X (also: Update the radar skill)`).

An unfinished subagent can leave a job `CANCELLED`. On later root turns, one
status call per hook rechecks up to eight unresolved jobs in rotation. `SUCCESS`,
`FAILED` and guardrail halts are final. A revised marker keeps the job ID.
The reporter holds unresolved cancellations while the session stays open, sends
halts immediately and evaluates new successes when eligible. Later verdicts can't
replace sent outcomes.

For `hermes chat -Q`, both `on_session_end` and `on_session_finalize` can recheck,
the latter after transcript flush. Look for `job re-judge for sid=... checked N job(s), verdicts: 1=CANCELLED`
or a warning with a shortened, escaped excerpt for invalid verdicts. Inference and
rechecks reserve one third of transcript space for the start and the rest for the
end (500 characters per message, 2500 for the final answer).

Every outcome includes deployment `source` in `--metadata`. Unassessed successes
and guardrail cancellations (`guardrail-halt-*` or type `interrupted`) send only
source. `FAILED` adds the classifier's `failure_reason`. Other cancellations add
the reporter's `failure_reason` and `outcome_basis: undetermined`.

### The bounded `--metadata` envelope (D-01/D-02/D-03, EGV-19)

`jobs outcome` takes one compact JSON object. Assessments use `schema_version` 2. Other outcomes omit `schema_version`. Key order: `schema_version`, `source`, `status`, `session`,
`failure_reason`, `outcome_basis`, `corrected`, `correction_sequence`, `value`,
`basis`, `costs`, `estimator`, `metadata_truncated`.

- `value` includes `low`, `base`, `high`, `currency` and `attribution` (`fraction`,
  `basis`). `reported` equals `--outcome-value` when sent. Only a reported value
  with nonzero deductions gets `net`: reported less `costs.subtracted`, never
  the sidecar's base-derived `net_value`.
- `basis` includes `evidence` (`CUSTOMER_CONFIGURED` or `MODEL_ESTIMATED`),
  `mechanism`, `role`, `confidence` and `study` (`id` and `version` together).
  `hours_saved` and `hourly_rate` remain model assumptions even with rate cards.
- `costs` lists `subtracted`, `not_counted`, `known_zero` and `ai_cost`
  (`metered_separately`). Supplied zeros appear in both `subtracted` and `known_zero`.
- `estimator` identifies `name`, `model`, `provider`, `endpoint` and `versions`
  (`prompt`, `taxonomy`, `policy`, `evaluator`).

The evaluator's narrative `basis`, `evidence_class_authority` and `bounds_source`
stay local. The reporter maps `MODEL_ESTIMATED_DEMO` to `MODEL_ESTIMATED`.
See [Evidence-class precedence and declaration authority](records/evidence-class-precedence.md).

- **Base keys**: `schema_version`, `source` (the deployment source), `failure_reason` (a
  `FAILED` arc's short cause or the fixed reporter-written reason on an undetermined
  `CANCELLED` arc), `outcome_basis` (`undetermined`, on that same `CANCELLED` arc), `corrected`
  (present only on an operator correction) and `metadata_truncated` (present only when the
  byte ceiling removed something). The reporter keeps these fields.
  For corrections, `correct-assessment.sh` sends `jobs outcome-update` with `schema_version`, `corrected`, `correction_sequence`, `value`
  (`reported`, `currency`, `attribution`), `basis.mechanism` and a `prior` group. It has no
  byte ceiling or `metadata_truncated`. See [Value and ROI](reference/value-and-roi.md).
- **The value family**: `value`, `value.attribution`, `basis.role`, `basis.hours_saved`,
  `basis.hourly_rate` and `costs`. The reporter removes attribution with the estimate it describes.
  It also removes the inferred role, the only evaluator prose sent, along with the other
  assumptions.
- **The provenance family**: `basis.evidence`, `basis.mechanism`, `basis.confidence`,
  `basis.study`, `estimator`, `session`, `status` and `correction_sequence`. These identify the
  estimator, its configured destination and whether the estimate qualified for reporting.

**A byte ceiling is enforced once, in the reporter, at emit.** `skills/revenium/scripts/hermes-report.sh` sets `_METADATA_CEILING_BYTES` to 4096 bytes.

This local limit applies after the reportability decision. It doesn't establish a
server limit. For oversized payloads the reporter drops the value family first,
then the provenance family if necessary. It omits empty groups and sets `metadata_truncated: true`. Base metering continues.

### Outcome timeline metrics

After job and outcome attempts, `outcome-metrics-report.sh` validates estimated
value, hours saved, confidence and one `COUNT` unit per reportable assessment
before appending any. The stage creates a default contract only on `404`. Existing contracts
must declare matching types and a valid `COUNT` `unitMetricKey`. Cron never uses
`--yes` to overwrite them.

The API can't read, revise, delete or deduplicate appends. A non-blocking lock
prevents overlapping runs. Retries skip successful `(job, metric, recordedAt)`
entries in `revenium-outcome-metrics.ledger`. Without `jobs outcome-metrics`,
the stage does nothing. See [Job value and ROI](reference/value-and-roi.md#outcome-timeline-metrics).

## Subscriber attribution

Opting in uses `sessions.user_id` as `--subscriber-id` with a source prefix
(`<source>:<id>`): `slack:U02C12JG78F`, `email:jane@corp.example`, `webhook:spike-test`.
Subagents inherit the root actor, including bots and apps. All four completion
paths omit unsupported flags and skip attribution for unknown actors.

Email defaults to plaintext in both ID and `--subscriber-email`. Obfuscation
(`subscriberEmailMode` / `REVENIUM_SUBSCRIBER_EMAIL_MODE`) substitutes an unsalted
SHA-256 digest in the ID and omits `--subscriber-email`. Slack and webhook IDs
stay unchanged. See [Subscriber attribution](subscriber-attribution.md) for dictionary
attacks, split histories and `subscriber-names.sh`.

## LLM outcome-value evaluation (experimental)

> See [Job value and ROI](reference/value-and-roi.md) for configuration, bounds, abstention, costs,
> `net_value`, reportability, sidecar and wire formats, corrections and troubleshooting.

`llmOutcomeEvaluation` defaults off. With evaluation off, outcome output stays
byte-identical to `jobs-outcome.golden.json`. Missing, unreadable or malformed `config.json`
disables it. When enabled, one bounded call to your configured provider estimates
hours saved and loaded rate for `SUCCESS` only. The classifier caps each separately
with `maxHoursSaved` and `maxLoadedRate`. Revenium uses the unverified model estimate
and metered cost for ROI. Neither tells you how much time or money you saved. See
[`references/config-schema.md`](../skills/revenium/references/config-schema.md).

Check two log destinations. `diagnose.sh` lists the switch, evaluator and cron
counts per profile under "LLM OUTCOME
EVALUATION". Look in the Hermes logs for `revenium_classifier` messages:

- `revenium-classifier: outcome evaluated job=%s value=%s %s`
- `revenium-classifier: outcome evaluation abstained for job=%s`
- `revenium-classifier: outcome evaluation invalid for job=%s`
- `revenium-classifier: outcome evaluation timed-out for job=%s`

Cron writes `deferred` and `reported` to `revenium-metering.log` with these prefixes:

- `outcome deferred: id=` (its aged form logs as `wedged job (no create confirmed after`)
- `Outcome reported: agentic_job_id=`

**Live verification against a real tenant (2026-08-24).** Across two ticks, one
isolated development tenant recorded the inferred outcome once. `revenium jobs roi <id>`
showed the value. Only `jobs outcome-history` showed `evidence_class: MODEL_ESTIMATED`,
evaluator and confidence. The model declined to produce a value for a trivial task
and estimated `$250.00` for engineering work (`2.0` hours at `$125/hr`, confidence
`0.9`). The immutable outcome remains on that tenant.

**What this run did NOT prove.** The run used one workstation and one
evaluator model. It didn't test other providers, fleet behavior, concurrent ticks
or ROI with nonzero cost. Free-tier usage
cost `$0.00` and ROI was null.

### Inference locality facts (D-06, AMEND-D-07, EGV-21)

Assessments retain `inference_provider` and the configured `config.yaml` endpoint
class (`loopback`, `private`, `public` or `unset`), never raw `base_url`.
Unverifiable hostnames count as `public` without DNS lookup. Configuration can't
verify failover, processing, logging or retention. `evaluator` and `evaluator_version`
identify the implementation. `model` reflects `response.model`.

## Tool-event metering

With recording enabled, `post_tool_call` writes tool name, duration in milliseconds,
result, `tool_call_id`, session ID and error message to
`~/.hermes/state/revenium/tool-events/<sid>.jsonl` without network access. The hook
exits 0 on internal errors so logging failures don't block the agent. With reporting enabled, `tool-event-report.sh` runs
`revenium meter tool-event` and tracks `<sid>:<tool_call_id>` in `revenium-tool-events.ledger`.

## Guardrail enforcement

In a clone install, `install-hooks.sh` registers three shell hooks. Approve them in `hermes chat`.
`uninstall-hooks.sh` removes them. With enforcement enabled, `guardrail-check.sh`
refreshes `guardrail-status.json` each tick. `pre_llm_call` and `pre_tool_call`
check it before calls and can't interrupt work in progress.

| State | What happens |
|---|---|
| All rules OK | Hermes continues without a warning. |
| A rule in the warn band | The hook warns once per (session, ruleId). Unresolved sessions share one warning per rule. |
| An enforcing rule blocks in autonomous mode | The worker sets `halted` and sends a notification with the latest available enforcement event. `pre_tool_call` returns `action: block` and `pre_llm_call` adds the halt directive to the model's context. |
| Status file missing or unreadable | The hooks allow the call. |

Notifications fire only on entering a halt. Halts never clear automatically.
Run `clear-halt.sh` to resume.
A cleared rule can still show `block` but can't halt again that budget window.
Other rules can still halt the agent. [`SKILL.md`](../skills/revenium/SKILL.md) provides the fallback
check and exact halt message.

## The `/revenium` command

The skill's `/revenium` shows rule IDs, last states, autonomous mode and halt status.
Choose `done` or `reconfigure`. Confirming replacement deletes existing rules and
creates new ones. Cancel before deletion to keep them.

For the native plugin, use `hermes revenium status` or `hermes revenium budgets`.
Setup can reuse matching rules. Cancellation can return `0`, so only `completed`
allows writing `autonomousMode` or printing next steps.
