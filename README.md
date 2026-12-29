<div align="center">

<img src="assets/hermes-revenium-nous-research.png" alt="Hermes × Revenium: Revenium Labs" width="620">

# Revenium for Hermes Agent

</div>

Suppose you ask [Hermes](https://hermes-agent.nousresearch.com) to prepare a brief before each customer call. For an existing customer, it might only need to check what's changed since the last meeting. For a new prospect, it might spend most of its time digging through annual reports and earnings calls. How much did you spend on research this week? Which briefs cost the most?

With classification and reporting enabled, [Revenium](https://www.revenium.ai) groups spend by task type, such as `research`. Open the job for tomorrow's brief to see which model calls Revenium attributed to it, including retries and calls from subagents.

This is a [Revenium Labs](https://github.com/revenium/.github/blob/main/LABS.md) beta. [Support is best effort](#support).

[![Tests](https://github.com/revenium/hermes-revenium/actions/workflows/tests.yml/badge.svg)](https://github.com/revenium/hermes-revenium/actions/workflows/tests.yml)
[![Secret Scan](https://github.com/revenium/hermes-revenium/actions/workflows/secret-scan.yml/badge.svg)](https://github.com/revenium/hermes-revenium/actions/workflows/secret-scan.yml)

## Quick start

You can record usage locally without a Revenium account. To see what you're spending in Revenium, [sign up for free](https://app.revenium.ai/sign-up). The [free tier](https://www.revenium.ai/pricing) includes **100,000 metered transactions per month** and seven days of data retention.

Install the [native plugin from the Hermes Marketplace](#hermes-marketplace) to report usage while Hermes runs. If you don't use the Marketplace or need reporting while Hermes is closed, [install the skill from GitHub](#skill-installation). You only need one.

### Hermes Marketplace

On Hermes 0.21.5 or later, install and configure `revenium`:

```bash
hermes plugins install revenium
hermes plugins enable revenium
hermes plugins config revenium
```

On a fresh install, all six permissions default to off. Classification sends session excerpts to your model provider and can incur charges. Reporting can include usage from before you opted in. Review [what leaves the host](#what-leaves-the-host) before you enable either setting.

To track the cost of the briefs in the example, put Bash, Python 3, `sqlite3` and the [Revenium CLI](https://github.com/revenium/revenium-cli) on the gateway's `PATH`. Enter your Revenium API key, Team ID, Tenant ID and User ID in the plugin settings. Enable `collect_usage`, `classify_tasks` and `report_to_revenium`. Restart the gateway or session to load the plugin.

#### Verify the installation

Run a task in the configured profile. The first hook starts the worker. Leave Hermes running through the next reporting cycle and check the worker's status:

```bash
hermes revenium status
```

Look for the matching transaction in Revenium. A local record only confirms capture. The [plugin guide](skills/revenium/README.md) covers [budgets](skills/revenium/README.md#budgets) and [existing skill installs](skills/revenium/README.md#with-the-skill-install).

### Skill installation

To install without the Marketplace, use the GitHub skill installer. It runs the reporting worker through cron.

You'll need [Hermes Agent](https://hermes-agent.nousresearch.com/docs/), Git, Bash, Python 3, `sqlite3` and the [Revenium CLI](https://github.com/revenium/revenium-cli) on macOS or Linux. On macOS, install the CLI with `brew install revenium/tap/revenium`. Have your [Revenium API key](https://app.revenium.ai/connections), Team ID, Tenant ID and User ID handy.

These commands target the default profile. Run both in the same shell with `HERMES_HOME` unset or set to `"$HOME/.hermes"`. Otherwise the default installer can replace a named profile's plugin. For [multiple profiles](docs/fleet.md), pass `--profile <name>` for each or `--all-profiles` to the second command.

The first command downloads the repository. The second copies the skill, together with the installers from the repository's `installer/` directory, into `~/.hermes/skills/revenium/` and starts interactive setup, including consent. Review [what leaves the host](#what-leaves-the-host) before you run it. The installer configures credentials and budget rules, installs the classifier and shell hooks, schedules a worker every minute and attempts to restart the gateway. If you specify an API URL, include `/profitstream`. Without a terminal, pass your answers with `--grant` and `--deny` ([installation](docs/installation.md#set-up-guardrails-cron-and-hooks)).

```bash
git clone --depth 1 https://github.com/revenium/hermes-revenium.git ~/hermes-revenium
bash ~/hermes-revenium/install.sh
```

Append `--shadow-mode` to the second command to create rules that report usage without blocking calls. If setup reports that it reused a rule, check that rule's settings separately.

1. Start a Hermes session and approve the hooks when prompted. They won't run until you do.
2. Have Hermes run a tool. For the default profile, run `bash ~/.hermes/skills/revenium/scripts/hooks-status.sh` in your terminal. Exit code `0` means the hooks are registered and the tool hook recorded activity in the last hour.
3. If you enabled recording and reporting, check Revenium for the tool name and time after the next worker cycle. A local event confirms capture only. If the transaction is missing, [check the worker](docs/operations.md).

## What happens at the budget limit?

This Hermes agent spent $9.32 across its jobs for the day. The warning threshold is $16. In shadow mode, Revenium records when the agent crosses the $20 limit and lets it keep working.

![Hermes Daily Budget in shadow mode with $10.68 remaining](assets/hermes-budget.png)

Run this from a checkout with Bash and Python 3. It exercises the actual `pre_tool_call` hook with two temporary snapshots and prints only the `action` field. It doesn't install anything or contact Revenium.

```bash
bash examples/guardrail.sh
```

```text
halted=false  {}
halted=true  {"action": "block"}
```

With budget enforcement enabled in autonomous mode, the worker sets `halted` when an enforcing rule blocks. The tool hook checks the last snapshot. The model hook adds a halt instruction to the model's context. Neither interrupts a request in flight. Spend can exceed the limit between checks. If the snapshot is missing or unreadable, the tool hook allows the call.

## Reading a job

The Tasks view counts 158 runs for the day. Only 42 had a task type, so the 100% completion rate applies to those 42 runs.

![Revenium reports $24.19 in spend and 11 task types for Dec 20 to Dec 21](assets/task-overview.png)

To see what one brief cost, open its task type. In this case, Revenium attributed five transactions to a single trace for a competitive brief. They cost $1.46 in total.

![Competitive brief for Revenium showing one trace with 20.5K tokens](assets/competitive-brief.png)

The classifier infers where a job starts and ends. The reporter links model calls with `--agentic-job-id` and tool events with `--workflow-id` when it can. [Some calls remain unattributed](docs/records/job-completion-attribution.md). Tool events include the name, duration, success status and any reported error.

[Auxiliary calls](docs/migration-auxiliary-usage.md) such as context compression and title generation count by default. If you just upgraded, the same workload can show more spend.

You can measure what the brief cost. How much time it saved you depends on how much of the research you would have done yourself. [Job value estimation](docs/value-overview.md) is experimental and off by default. For eligible successful jobs, the reporter sends the low estimate as `--outcome-value` and includes the [full range](docs/reference/value-and-roi.md) in metadata.

## What leaves the host

You opt in separately to recording, classification, reporting, subscriber identity, budgets and value estimation. A missing answer counts as no.

With classification on, session excerpts go to your configured model provider to name tasks and jobs. Your provider may charge for these calls. Value estimation also sends excerpts to a model. With reporting on, the worker uses the Revenium CLI to send token counts, session titles, task labels, job names, failure reasons and tool events. Titles, job names, failure reasons and tool errors can contain text from your work. [Privacy and consent](docs/privacy.md) describes the fields, where they're stored and which permissions control them.

## What's actually installed

The [native plugin](skills/revenium/README.md) runs its hooks and worker inside Hermes. It doesn't add a crontab entry or register separate shell hooks. Its worker stops when Hermes exits. The plugin directory carries no installer, so enabling it never approves hooks, restarts the gateway or writes CLI credentials.

The [skill installer](docs/installation.md) installs the [classifier](skills/revenium/plugins/revenium-classifier/README.md), shell hooks and a cron job. The classifier alone can't report usage or enforce budgets.

## Documentation

See the [documentation index](docs/README.md) for [installed paths and retention](docs/README.md#installed-files), configuration and job reporting. For an existing install, start with [upgrading](docs/upgrading.md), [operations](docs/operations.md) or [troubleshooting](skills/revenium/references/troubleshooting.md).

## Contributing

[Contributing](CONTRIBUTING.md) covers the repository layout and tests. See the [changelog](CHANGELOG.md) for release history.

## License

[MIT](LICENSE)

## Support

Revenium Labs projects come as is, without an SLA, formal product support or release guarantees. Ask questions on [Discord](https://discord.gg/J2DbmjZ2nA) or [file an issue](https://github.com/revenium/hermes-revenium/issues). Remove credentials and sensitive session data from examples.
