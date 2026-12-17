<div align="center">

<img src="assets/hermes-revenium-nous-research.png" alt="Hermes × Revenium: Revenium Labs" width="620">

# Revenium for Hermes Agent

</div>

If you ask [Hermes](https://hermes-agent.nousresearch.com) to fix a failing test, the cost of the fix includes the attempts that didn't work. [Revenium](https://www.revenium.ai) groups the model calls it can attribute to the job, including retries and work Hermes delegates to subagents. You can compare that cost across jobs and set a budget for unattended work.

This is a [Revenium Labs](https://github.com/revenium/.github/blob/main/LABS.md) beta. [Support is best effort](#support).

[![Tests](https://github.com/revenium/hermes-revenium/actions/workflows/tests.yml/badge.svg)](https://github.com/revenium/hermes-revenium/actions/workflows/tests.yml)
[![Secret Scan](https://github.com/revenium/hermes-revenium/actions/workflows/secret-scan.yml/badge.svg)](https://github.com/revenium/hermes-revenium/actions/workflows/secret-scan.yml)

## Quick start

You'll need [Hermes Agent](https://hermes-agent.nousresearch.com/docs/), Git, Bash, Python 3, `sqlite3` and the [Revenium CLI](https://github.com/revenium/revenium-cli) on macOS or Linux. On macOS, install the CLI with `brew install revenium/tap/revenium`. Have your [Revenium API key](https://app.revenium.ai/connections), Team ID, Tenant ID and User ID handy.

These commands target the default profile. Run both in the same shell with `HERMES_HOME` unset or set to `"$HOME/.hermes"`. Otherwise the default installer can replace a named profile's plugin. For [multiple profiles](docs/fleet.md), pass `--profile <name>` for each or `--all-profiles` to the second command.

The first command installs the skill. The second asks for consent and downloads the runtime from GitHub. Review [what leaves the host](#what-leaves-the-host) before you run it. The installer configures credentials and budget rules, installs the classifier and shell hooks, schedules a worker every minute and attempts to restart the gateway. If you specify an API URL, include `/profitstream`. Without a terminal, pass your answers with `--grant` and `--deny` ([installation](docs/installation.md#set-up-guardrails-cron-and-hooks)).

```bash
hermes skills install revenium/hermes-revenium/skills/revenium
bash ~/.hermes/skills/revenium/references/bootstrap.sh
```

Append `--shadow-mode` to the second command to create rules that report usage without blocking calls. If setup reports that it reused a rule, check that rule's settings separately.

### Verify the installation

1. Start a Hermes session and approve the hooks when prompted. They won't run until you do.
2. Have Hermes run a tool. For the default profile, run `bash ~/.hermes/skills/revenium/scripts/hooks-status.sh` in your terminal. Exit code `0` means the hooks are registered and the tool hook recorded activity in the last hour.
3. If you enabled recording and reporting, check Revenium for the tool name and time after the next worker cycle. A local event confirms capture only. If the transaction is missing, [check the worker](docs/operations.md).

### The Hermes plugin

If you want Hermes to run the worker, install the `revenium` plugin instead of running the two commands above. The [plugin README](skills/revenium/README.md) covers installation from `skills/revenium/` on Hermes 0.21.5 or later. The plugin calls the same scripts through native hooks. Its worker needs a turn in the profile before it can report and stops when Hermes exits. Use the skill installer if you need reporting to continue while Hermes is down.

Run `hermes revenium status` to check the plugin configuration. Run a turn with recording and reporting enabled and check for the matching transaction in Revenium while Hermes is still running. Use `hermes revenium budgets` to configure rules. Cancelling setup doesn't enable autonomous mode.

## What happens at the budget limit?

Run this from a checkout with Bash and Python 3. It exercises the actual `pre_tool_call` hook with two temporary snapshots and prints only the `action` field. It doesn't install anything or contact Revenium.

```bash
bash examples/guardrail.sh
```

```text
halted=false  {}
halted=true  {"action": "block"}
```

![The tool hook allows a request, then blocks it after a simulated budget halt](assets/guardrail.gif)

With budget enforcement enabled in autonomous mode, the worker sets `halted` when an enforcing rule blocks. The tool hook checks the last snapshot. The model hook adds a halt instruction to the model's context. Neither interrupts a request in flight. Spend can exceed the limit between checks. If the snapshot is missing or unreadable, the tool hook allows the call.

## Reading a job

The classifier infers where a job starts and ends. The reporter links model calls with `--agentic-job-id` and tool events with `--workflow-id` when it can. [Some calls remain unattributed](docs/job-completion-attribution.md). Tool events include the name, duration, success status and any reported error.

[Auxiliary calls](docs/migration-auxiliary-usage.md) such as context compression and title generation count by default. If you just upgraded, the same workload can show more spend.

A passing test tells you the fix worked for that case. It doesn't tell you how much engineering time you saved. [Job value estimation](docs/value-overview.md) is experimental and off by default. For eligible successful jobs, the reporter sends the low estimate as `--outcome-value` and includes the [full range](docs/value-and-roi.md) in metadata.

## What leaves the host

You opt in separately to recording, classification, reporting, subscriber identity, budgets and value estimation. A missing answer counts as no.

With classification on, session excerpts go to your configured model provider to name tasks and jobs. Your provider may charge for these calls. Value estimation also sends excerpts to a model. With reporting on, the worker uses the Revenium CLI to send token counts, session titles, task labels, job names, failure reasons and tool events. Titles, job names, failure reasons and tool errors can contain text from your work. [Privacy and consent](docs/privacy.md) describes the fields, where they're stored and which permissions control them.

## Architecture

<div align="center">

<img src="assets/hermes-revenium-architecture.png" alt="Skill installation: Hermes records usage locally and cron reports it to Revenium and refreshes the budget snapshot" width="1400">

[Open full-size diagram](assets/hermes-revenium-architecture.png) · [SVG source](assets/hermes-revenium-architecture.svg)

</div>

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    subgraph Hermes["Hermes Agent"]
        direction TB
        Runtime["Agent runtime"]
        Plugin["Classifier plugin<br/>tasks, jobs, API usage"]
        Hooks["Shell hooks<br/>budget enforcement, tool capture"]
        DB[("state.db<br/>sessions and token usage")]

        Runtime --> Plugin
        Runtime --> Hooks
        Runtime --> DB
    end

    State["Local file bus<br/>markers · event spools · config<br/>taxonomies · ledgers · budget snapshot"]
    Pipeline["Cron pipeline<br/>+ Revenium CLI"]
    Platform["Revenium platform<br/>metering · jobs and ROI<br/>budget guardrails"]

    Plugin -->|classify + spool| State
    Hooks -->|tool events| State
    DB -->|usage| Pipeline
    State -->|events + settings| Pipeline
    Pipeline -->|meter + report| Platform

    Platform -.->|budget state| Pipeline
    Pipeline -.->|snapshot| State
    State -.->|enforce| Hooks
```

</details>

## What's actually installed

The diagram shows the skill installation. The [classifier plugin](skills/revenium/plugins/revenium-classifier/README.md) alone can't report usage to Revenium or enforce budgets. The [full installation](docs/installation.md) adds the worker and hooks. The [`revenium` plugin](skills/revenium/README.md) runs both from inside Hermes instead. The skill tells Hermes how to check for a halt if the hooks aren't available.

## Documentation

See the [documentation index](docs/README.md) for [installed paths and retention](docs/README.md#installed-files), configuration and job reporting. For an existing install, start with [upgrading](docs/upgrading.md), [operations](docs/operations.md) or [troubleshooting](skills/revenium/references/troubleshooting.md).

## Contributing

[Contributing](CONTRIBUTING.md) covers the repository layout and tests. See the [changelog](CHANGELOG.md) for release history.

## License

[MIT](LICENSE)

## Support

Revenium Labs projects come as is, without an SLA, formal product support or release guarantees. Ask questions on [Discord](https://discord.gg/J2DbmjZ2nA) or [file an issue](https://github.com/revenium/hermes-revenium/issues). Remove credentials and sensitive session data from examples.
