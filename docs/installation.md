# Installation

[← Documentation index](README.md)

For per-minute reporting even when Hermes isn't running, use Option 1. `hermes skills install` downloads the skill. The bootstrap installs the classifier plugin, registers shell hooks and schedules metering. See [What's actually installed](../README.md#whats-actually-installed).

If you copy the skill yourself, follow [Set up guardrails, cron and
hooks](#set-up-guardrails-cron-and-hooks). Publishing the skill makes it discoverable
but doesn't install it on a host.

## Install paths

### The Hermes plugin

`skills/revenium/` also packages the `revenium` plugin. It isn't listed in the Hermes catalog yet. Once listed, `hermes plugins install revenium` will install it without the bootstrap, a crontab entry or shell hooks in `config.yaml`. The first hook for a profile starts its reporting thread. When Hermes exits, the thread stops. See the [plugin README](../skills/revenium/README.md) for setup.

### Option 1: `hermes skills install` (recommended)

Run both commands from the default profile. Check `HERMES_HOME` first. If it points to a named profile, the second command can replace that profile's plugin with the default profile's copy. Use the [fleet instructions](fleet.md) for named profiles.

```bash
hermes skills install revenium/hermes-revenium/skills/revenium
bash ~/.hermes/skills/revenium/references/bootstrap.sh
```

Hermes installs `SKILL.md` and the support files it lists by relative path, including
`references/bootstrap.sh`. Hermes doesn't allow a `plugins/` directory in a skill
bundle.

The bootstrap script downloads `scripts/` and `plugins/` into
`~/.hermes/skills/revenium/` and passes your flags to `install.sh`. The installer
configures credentials, the plugin, hooks, a guardrail rule and cron, then tries to restart the
gateway. See [Set up guardrails, cron and hooks](#set-up-guardrails-cron-and-hooks) for
the available flags.

If `references/bootstrap.sh` is missing, clone the repository and run the installer:

```bash
git clone --depth 1 https://github.com/revenium/hermes-revenium.git /tmp/hermes-revenium
bash /tmp/hermes-revenium/install.sh
```

Use `bootstrap.sh --update` to refresh an existing installation. Otherwise the bootstrap
script skips the download when it finds `scripts/`. See [Upgrading](upgrading.md).

#### What the security scanner reports

In the scan below, Hermes rated the skill `SAFE` and installed it without `--force`.
Hermes asks you to confirm the third-party disclaimer for every external skill.

The scanner reported two `MEDIUM` findings:

- `persistence` refers to the `crontab` calls in the scripts and setup docs. Removing
  the cron entry stops per-minute metering.
- `supply_chain` refers to the `git clone` command above.

The `HIGH exfiltration` finding cleared in v1.1. The scanner had mistaken the use of
`os.environ` in Python heredocs for a credential dump. Those heredocs pass file paths
and computed deltas.

> Observed 2026-08-21 against scanner `skills-guard-v1` (rules `git_clone`,
> `persistence_cron`). Hermes can change its scanner independently of this repository.
> If you see `CAUTION` or `DANGEROUS`,
> [open an issue](https://github.com/revenium/hermes-revenium/issues).

Review [`skills/revenium/scripts/`](../skills/revenium/scripts/) before installing.

### Option 2: External directory (for contributors)

Point Hermes at this repo's `skills/` directory:

```yaml
# ~/.hermes/config.yaml
skills:
  external_dirs:
    - /absolute/path/to/hermes-revenium/skills
```

Restart Hermes or start a new session. Hermes treats external skill directories as
read-only. If a skill with the same name exists in `~/.hermes/skills/`, Hermes uses the
local copy.

### Option 3: Local copy

```bash
mkdir -p ~/.hermes/skills
cp -R skills/revenium ~/.hermes/skills/
```

To copy the skill and set up the plugin in one step, run the repository installer:

```bash
bash install.sh
```

### Option 4: Publish

To make the skill discoverable through Hermes' skill index:

```bash
hermes skills publish skills/revenium --to github --repo revenium/hermes-revenium
```

## Set up guardrails, cron, and hooks

Skip this step if you ran the bootstrap or the repository installer. For a local copy,
run the command below. If you use an external directory, run the same script from that
checkout.

```bash
bash ~/.hermes/skills/revenium/scripts/install.sh
```

The installer skips budget setup when `ruleIds` is nonempty. If the gateway restart fails, restart the process serving the profile to load the plugin.

| Flag | Effect |
|---|---|
| `--hard-limit N --period P` | Supply both values to skip the budget prompts on a new install. |
| `--organization-name <name>` | Set the ORGANIZATION dimension |
| `--non-interactive` | Use `REVENIUM_*` or saved CLI credentials. For a new install, supply consent and either both budget flags or `--skip-guardrails`. |
| `--profile <name>`, `--all-profiles` | Configure multiple profiles. See [Multi-profile installs](fleet.md) |
| `--shadow-mode` | Create rules that observe usage without blocking it. Metering still reports usage. |
| `--skip-guardrails`, `--skip-cron`, `--no-restart` | Skip rule setup, cron installation or the gateway restart, respectively. |
| `--grant <list>`, `--deny <list>` | Answer the consent questions without a prompt. See below |
| `--consent-only` | Record consent for every target profile and stop |
| `--force-installer` | Return control of consent to the installer if the plugin manages it. |

The installer asks about unanswered permissions for each profile. [Privacy and consent](privacy.md) explains what each one allows. Without a terminal, supply the missing answers as flags. This example assumes existing `ruleIds`. It enables recording, classification, reporting and budget enforcement but excludes subscriber IDs and value estimates:

```bash
bash ~/.hermes/skills/revenium/scripts/install.sh --non-interactive \
  --grant all --deny attributeSubscribers,estimateJobValue
```

If you run individual scripts instead of `install.sh`, first run `bash ~/.hermes/skills/revenium/scripts/install.sh --consent-only`. Installing hooks or creating a rule does not grant permission to enforce it.

### Credentials (all four required)

An API key alone lets you meter completions. Without a Team ID, `guardrails` and
`jobs create` fail with `HTTP 400: teamId is required`. Check all four values:

```bash
revenium config show                         # check what's configured
revenium config set key       <API_KEY>
revenium config set team-id   <TEAM_ID>
revenium config set tenant-id <TENANT_ID>
revenium config set owner-id  <OWNER_ID>
```

On each interactive run, `install.sh` shows the current `revenium` CLI settings in
brackets: API URL, API key, Team ID, Tenant ID and Owner ID. Press Enter to keep a value
or type a replacement. Check the API URL even if all four credentials are set. A URL for
the wrong environment can cause `HTTP 403` when you create a guardrail rule. The URL includes
the `/profitstream` path. Without it every call fails with "Resource not found".

### Guardrail budget rules

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
```

Interactive setup uses the credentials above to configure one budget across task types. If Revenium already has a rule with the same period, grouping and filters, setup can reuse it. Check its hard limit and shadow mode. Neither setting determines whether a rule matches.

If `config.json` already lists rules, press Enter or choose `c` to keep them. Choosing `r` attempts to delete the listed rules before asking for new limits. Check whether other hosts share them first.

With `hermes revenium budgets --interactive --autonomous`, cancelling at the existing-rule prompt prints `Cancelled.` and exits 0. It leaves `autonomousMode` unchanged and prints no setup advice. Only completed setup applies `--autonomous`.

With `enforceBudgets` on, cron migrates a legacy `alertId` on its first eligible run. See
[Guardrails migration](migration-guardrails.md).

### The per-minute metering cron

```bash
bash ~/.hermes/skills/revenium/scripts/install-cron.sh
```

With `reportToRevenium` on, cron reports usage from `~/.hermes/state.db`. With `enforceBudgets` on, it refreshes `~/.hermes/state/revenium/guardrail-status.json`. If no snapshot exists, the skill may report "Guardrail status not yet available".

For updates more often than every 60 seconds, set a shorter interval. Cron still runs
once a minute but repeats the metering loop within that minute.

```bash
bash ~/.hermes/skills/revenium/scripts/install-cron.sh --interval-seconds 15
# 4× per minute, and 4× the revenium-CLI calls.

bash ~/.hermes/skills/revenium/scripts/install-cron.sh --interval-seconds 15 --force
# --force replaces an existing entry, which is how you change the interval.
```

Valid intervals are `1..60`. `--dry-run` prints the crontab line without installing it.

### The Hermes shell hooks

```bash
bash ~/.hermes/skills/revenium/scripts/install-hooks.sh
```

The script registers `pre_llm_call`, `pre_tool_call` and `post_tool_call` in
`~/.hermes/config.yaml`. Approve each hook when Hermes prompts you. Approval lets Hermes run the script. The script still checks consent for enforcement or tool capture.

### The classifier plugin

```bash
bash ~/.hermes/skills/revenium/scripts/install-plugin.sh
```

Hermes loads plugins from `~/.hermes/plugins/`. Neither `hermes skills install` nor
`external_dirs` moves a bundled `plugins/` directory out of `~/.hermes/skills/`. The
script copies `revenium-classifier` into `~/.hermes/plugins/`, adds it to
`plugins.enabled` in `~/.hermes/config.yaml` and restarts the gateway.

Without the classifier, completion metering still works but the missing `kind:"job"`
markers keep agentic jobs out of Revenium. Rerun the script after every skill upgrade.
You can safely repeat it. Use `--dry-run` to preview changes or `--no-restart` to leave
the gateway running.

## First-time setup

Run `setup-guardrails.sh --interactive` directly, through `install.sh` or by typing
`/revenium` in Hermes. The skill starts setup automatically if `config.json` is missing
or `ruleIds` is missing or empty. After setup, `/revenium` shows status and lets you
reconfigure the rules.

1. Set all four credentials with `install.sh` or `revenium config set`.
   `setup-guardrails.sh` doesn't prompt for credentials. It checks only that a Team ID
   resolves and exits if it can't find one.
2. Enter a hard limit and period (`DAILY`, `WEEKLY`, `MONTHLY` or `QUARTERLY`). Setup calculates the warning threshold at 80% of the limit for a new rule.
3. Optionally enter an organization name for Revenium attribution.
4. Specify whether the agent runs autonomously and which Hermes messaging channel
   should receive halt notifications.

Setup uses `revenium guardrails budget-rules create` for a new rule and saves the new or reused ID in `~/.hermes/state/revenium/config.json` under `ruleIds`. A failed replacement can leave the old IDs in the file even if deletion succeeded. See
[`references/setup.md`](../skills/revenium/references/setup.md) for the full procedure.

## Verify the install

For a default skill install with budgets enabled, check registration and saved rule IDs. These checks do not establish that Hermes has run the hooks.

```bash
crontab -l | grep hermes-revenium-metering         # one entry
grep hermes-revenium-hooks ~/.hermes/config.yaml   # 3 hook commands registered
grep post_tool_call ~/.hermes/config.yaml          # post_tool_call hook present
jq '.ruleIds' ~/.hermes/state/revenium/config.json # non-empty array
```

Wait one cron tick, then confirm the guardrail snapshot exists and contains rules:

```bash
cat ~/.hermes/state/revenium/guardrail-status.json  # expect rules[] populated
tail -f ~/.hermes/state/revenium/revenium-metering.log
```

For a read-only report that also checks the ledgers, settle gate and plugin state, run
`diagnose.sh`:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh
```

When a non-shadow rule blocks usage in autonomous mode, the skill specifies this directive verbatim, with values from `guardrail-status.json::haltedRule`:

```
Guardrail halt active — rule '[name]' ([metricType], [windowType]) at [currentValue] of [hardLimit] hard-limit. To resume: `bash ~/.hermes/skills/revenium/scripts/clear-halt.sh`
```
