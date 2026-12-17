# Documentation

[Project README](../README.md) · [What's actually installed](../README.md#whats-actually-installed) · [Release history](../CHANGELOG.md)

## Getting started

1. [Install the skill and runtime](installation.md) for reporting through cron or choose the native `revenium` plugin below. If you use [multiple profiles](fleet.md), check each profile separately.
2. [Configure reporting and guardrails](configuration.md). Review [privacy and consent](privacy.md) and [subscriber attribution](subscriber-attribution.md) before associating activity with individual users.
3. [Verify the installation](operations.md). If you're updating an existing host, follow the [upgrade instructions](upgrading.md).

## Installed files

The skill installer adds the classifier, shell hooks and worker. The native plugin runs the same code inside Hermes. Both use the profile's `state/revenium/` directory.

| Component | Location under the default `~/.hermes/` home | Purpose |
|---|---|---|
| Classifier | `plugins/revenium-classifier/` | Classifies work and records API events locally for each configured profile. |
| Shell hooks | `skills/revenium/scripts/` | `pre_llm_call` supplies the halt instruction, `pre_tool_call` blocks tools and `post_tool_call` records tool events. |
| Worker | `skills/revenium/scripts/cron.sh` | Reports usage and refreshes budget status. |
| Skill | `skills/revenium/SKILL.md` | Tells the agent how to check for a halt if hooks aren't available. |
| Local state | `state/revenium/` | Stores consent, budget snapshots, event queues, classifications and reporting ledgers separately from the installed code. |
| Hermes plugin | `plugins/revenium/` | Runs the worker after the first turn in a profile and only while Hermes is running. See the [plugin README](../skills/revenium/README.md). |

The worker retains assessments in `job-assessments/` for 90 days by default (`REVENIUM_ASSESSMENT_RETENTION_DAYS`) and uses a 30-day default for marker retention. The worker doesn't automatically prune `revenium-aux.ledger`. Run `scripts/prune-markers.sh` to prune old markers.

To preview a correction, use `scripts/correct-assessment.sh --dry-run` from the skill directory. Applying a correction appends a local record and a remote revision through `revenium jobs outcome-update`. It leaves the original intact.

## Running it

[How it works](how-it-works.md) follows a session through classification, metering and budget checks. [Event metering](event-metering.md) covers the switch to individual API events and how to switch back.

For older installations, check which migrations apply:

- [Guardrails](migration-guardrails.md) replaces `alertId` with `ruleIds`.
- [Agent attribution](migration-agent-dimension.md) identifies the profile that generated the usage.
- [Auxiliary usage](migration-auxiliary-usage.md) explains why the same workload can show higher spend after an upgrade and how to disable that reporting.

## Job value and ROI

[Job value: a practical overview](value-overview.md) walks through a software engineering example. The [full reference](value-and-roi.md) covers configuration, evaluation costs and corrections.

## Reporting savings

A model can estimate how much a job was worth without knowing whether anyone used its output. Read [Claim distinctions and evidence boundaries](claim-distinctions-and-evidence-boundaries.md) before reporting savings. [Evidence-class precedence](evidence-class-precedence.md) explains which source determines `evidence_class` when records disagree.

## For contributors

Start with [Contributing](../CONTRIBUTING.md) and the [Hermes plugin interface](plugin-interface.md). The draft [catalog submission](catalog/submission.md) lists what a Hermes reviewer needs to know. The results below apply to the hosts and tenants tested.

| Question | Evidence |
|---|---|
| How much spend could we attribute to jobs? | [Job-completion attribution](job-completion-attribution.md), [cron and job cost reconciliation](cron-and-job-cost-reconciliation.md) and the [review and security record](reconciliation-review-and-security-record.md) |
| Which fields did the API accept? | [Live envelope verification](live-envelope-verification.md), [live-tenant proof](live-tenant-proof.md) and [subscriber live proof](subscriber-live-proof.md) |
| How did we distinguish an unknown outcome from a halt? | [Undetermined-outcome render probe](undetermined-outcome-render-probe.md) |
| When did the evaluator omit confidence? | [Confidence-omission experiment](confidence-omission-experiment.md) |
| Which API and CLI changes did we request? | [ROI read-surface ask](roi-read-surface-ask.md), [CLI-verb ask](cli-verb-ask.md) and [provenance mapping](provenance-mapping.md) |

## Inside the skill bundle

- [Task classification](../skills/revenium/references/task-classification.md) and [uncategorized traces](../skills/revenium/references/trace-type-uncategorized.md)
- [Setup](../skills/revenium/references/setup.md) and [troubleshooting](../skills/revenium/references/troubleshooting.md)
- [Configuration schema](../skills/revenium/references/config-schema.md)
- [Task taxonomy](../skills/revenium/references/task-taxonomy.md) and [job declarations](../skills/revenium/references/job-declaration.md)
- [Manual halt checks](../skills/revenium/references/halt-survivability.md)
