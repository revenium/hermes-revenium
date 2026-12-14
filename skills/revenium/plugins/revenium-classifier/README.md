# Revenium classifier for Hermes Agent

If you're trying to find out what a job cost or set a budget for Hermes, use the [full installation](../../../../README.md#quick-start). This directory contains the Python plugin. Installing it alone won't send usage to Revenium or block tool calls.

## What the plugin does

Hermes can spend several turns fixing a test before the session ends. `post_llm_call` lets the classifier identify the work as turns finish. `on_session_finalize` and `on_session_end` also trigger classification. The classifier checks for work it has already recorded before writing local markers.

`post_api_request` records usage for individual model calls in a local queue. That hook doesn't send the prompt or response to Revenium. Classification is a separate model call. It can send session excerpts to your configured model provider and incur charges.

## What the installer adds

The installer supplies the initial task, job and role taxonomies. It also configures the Revenium CLI, registers shell hooks and schedules a worker. The worker reads local records, reports usage and refreshes the budget once a minute. Job names, failure reasons and tool errors can include sensitive text.

If you see local records but no transactions in Revenium, [check the worker](../../../../docs/operations.md) for the profile that ran the job. For budget enforcement, verify that you approved the shell hooks and enabled autonomous mode with an enforcing rule. The hook can block the next tool call once the worker records a halt. It can't cancel work already in progress.

See the [plugin interface](../../../../docs/plugin-interface.md) for the hook contracts and [configuration](../../../../docs/configuration.md) for reporting settings.
