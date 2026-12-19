# Revenium for Hermes

Use the [Marketplace plugin](../skills/revenium/README.md#install) to report usage while Hermes runs. If you need reporting while Hermes is closed, [install the skill from GitHub](installation.md#skill-installation) and use cron. Choose one.

## Getting started

1. Review [what gets recorded and sent](privacy.md). Reporting can include usage from before you opted in.
2. [Configure your profile](configuration.md). For multiple profiles, follow the [fleet guide](fleet.md).
3. Run a task. [Check the plugin](../skills/revenium/README.md#check-it) or [verify the skill](installation.md#verify-the-install), then look for the transaction in Revenium.

## Running it

| Question | Guide |
|---|---|
| Why is usage missing? | [Diagnostics and recovery](operations.md) |
| How do I set a spending limit? | [Budget rules](../skills/revenium/README.md#budgets) and [what happens at the limit](../README.md#what-happens-at-the-budget-limit) |
| Which calls belong to a job? | [How metering works](how-it-works.md) and [event metering](reference/event-metering.md) |
| Who requested the work? | [Subscriber attribution](subscriber-attribution.md) |
| What does a value estimate tell me? | [Worked example](value-overview.md), [settings and corrections](reference/value-and-roi.md) and [evidence](reference/claim-distinctions-and-evidence-boundaries.md) |
| What changes on upgrade? | [Upgrade and rollback](upgrading.md), [legacy budgets](reference/migration-guardrails.md), [agent names](reference/migration-agent-dimension.md) and [auxiliary usage](migration-auxiliary-usage.md) |

## Installed files

Under the default `~/.hermes/` home, the native plugin lives in `plugins/revenium/`. The skill uses `skills/revenium/` and `plugins/revenium-classifier/`. Both keep local records under `state/revenium/` in the profile that ran the task. See the [configuration schema](../skills/revenium/references/config-schema.md) and [retention policy](privacy.md#local-records).

[Contributing](../CONTRIBUTING.md) · [Engineering records](records/README.md) · [Catalog submission](catalog/submission.md) · [Release history](../CHANGELOG.md)
