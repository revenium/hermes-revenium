# Revenium classifier for Hermes Agent

This directory contains the classifier that both installation methods use. Copying it alone won't report usage or enforce a budget. For the [full installation](https://github.com/revenium/hermes-revenium/blob/main/README.md#quick-start), start at the repository root.

## What the plugin does

Hermes can spend several turns fixing a test. The classifier can label the session on the first `post_llm_call` and check again for a job at `on_session_finalize` or `on_session_end`. Once a root session has a task label, the plugin skips the task lookup on subsequent calls. It can still revise a `CANCELLED` verdict as work continues.

With `collectUsage` enabled, `post_api_request` queues usage locally without copying the prompt or response into the event. With `classifyTasks` enabled, the default classifier can send session excerpts to your model provider. Those calls can incur charges. Estimating job value requires separate consent and configuration.

## What the installer adds

The skill installer seeds task, job and role taxonomies, configures the Revenium CLI, registers shell hooks and schedules a worker. With permission, the worker reports usage and checks budgets every minute. Review what you send. Trace titles, generated job names, failure reasons, tool errors, reported role labels and correction reasons can contain sensitive text.

If local records don't appear in Revenium, [check the worker](https://github.com/revenium/hermes-revenium/blob/main/docs/operations.md) for the profile that ran the job. Blocking requires `enforceBudgets`, autonomous mode, an enforcing rule and an active pre-tool hook. Once the worker records a halt, the hook can block the next tool call. It can't cancel work in progress.

The `revenium` plugin also runs the reporting and budget checks. It defers to an enabled `revenium-classifier` for classification. For each shell event it defers only to an approved Revenium command without a matcher. When plugin settings control consent, revoking a permission takes effect on the next hook. An installer-owned `consent.json` stays in effect until you run `hermes revenium consent adopt` to transfer control.

See the [plugin interface](https://github.com/revenium/hermes-revenium/blob/main/docs/records/plugin-interface.md) for the hook contracts and [configuration](https://github.com/revenium/hermes-revenium/blob/main/docs/configuration.md) for reporting settings.
