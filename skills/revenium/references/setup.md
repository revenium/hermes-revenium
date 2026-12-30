# Revenium Skill Setup

For a clone install, run `setup-guardrails.sh --interactive` to create or replace a budget. The script collects your answers, calls `revenium guardrails budget-rules create` and writes `ruleIds` to `~/.hermes/state/revenium/config.json`. Rules default to enforcing. Pass `--shadow-mode` to record breaches without blocking traffic.

For the `revenium` plugin, use `hermes revenium status` and `hermes revenium budgets --interactive`. You do not need a second scheduler or classifier. The plugin takes its credentials and API URL from its own settings, so `revenium config show` does not show what the plugin uses; `hermes revenium status` does.

The installers below (`install.sh`, `install-cron.sh`, `install-hooks.sh`, `install-plugin.sh` and their `uninstall-` pairs) come only with a clone install: the repository's root `install.sh` copies them from its `installer/` directory into `~/.hermes/skills/revenium/scripts/`. The catalog plugin, tap installs and `hermes skills install` copies carry none of them. Enable the plugin with `hermes plugins enable revenium` and set it up with `hermes plugins config revenium` instead.

## Initial setup

1. **Verify prerequisites:**
   ```bash
   revenium config show
   sqlite3 --version
   python3 --version
   ```

2. Check API Key, Team ID, Tenant ID and Owner ID. A key alone can meter completions while `jobs create` fails for lack of a Team ID. If any is missing, run `bash ~/.hermes/skills/revenium/scripts/install.sh` in your own terminal; it prompts for them locally. Never paste credentials into a chat and keep them out of shared output.

   The installer runs `bash ~/.hermes/skills/revenium/scripts/consent.sh ensure` before setup. For a manual installation, run it now. Decide separately whether to collect usage, classify tasks, report to Revenium, identify subscribers, enforce budgets and estimate job value. The default classifier and evaluator can send session excerpts to your model provider even if you decline reporting.

3. **Run the setup script:**
   ```bash
   bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
   ```
   The script prompts for the hard limit, period, organization and autonomous mode. If you choose autonomous mode, supply a notification channel and target. The base rule covers all task types. Confirm that setup saved `ruleIds` before continuing.

4. **Install the metering cron and budget-halt hooks:**
   ```bash
   bash ~/.hermes/skills/revenium/scripts/install-cron.sh
   bash ~/.hermes/skills/revenium/scripts/install-hooks.sh
   ```
   Approve the shell hooks when Hermes prompts. To block tool calls, you also need `enforceBudgets` consent, autonomous mode and an enforcing rule.

## Default rule filter scope

By default `setup-guardrails.sh` creates an ungrouped rule with `--filter AGENT:IS:Hermes`. It needs revenium CLI 1.10.0 or newer: the API rejects any grouping on a blocking rule, and older CLIs require `--group-by`. A rule created before that change with `--group-by AGENT` covers the same spend, and setup reuses it. The reporter sends `--agent "Hermes"`, so the rule counts matching spend even if events fall under the `UNCLASSIFIED` subscription. An `ORGANIZATION` rule can show `currentValue: 0` when a team's organizations have no subscriptions. Set `REVENIUM_AGENT_NAME` consistently for setup and reporting to override the `Hermes` default in `scripts/common.sh`.

To scope a rule to a specific model or provider, override the default filter with `--filter dim:op:val` (repeatable) or `--filters-json '<json>'` (single expression, mutually exclusive with `--filter`):

```bash
bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh \
  --hard-limit 50 --period MONTHLY \
  --filter MODEL:IS:claude-3-opus
```

Supported dimensions: AGENT, MODEL, PROVIDER, ORGANIZATION, CREDENTIAL, PRODUCT, SUBSCRIBER, TASK_TYPE. Operators: IS, IS_NOT. See `docs/reference/migration-guardrails.md` for the full discussion and the upgrade-time recovery path for installs whose existing rule was created without the filter.

## Reconfigure flow

Run `setup-guardrails.sh --interactive` again to change the limit or period. With existing `ruleIds`, the script looks up the rules via `revenium guardrails budget-rules list` and prompts `[r]ecreate / [c]ancel`. Recreate attempts `revenium guardrails budget-rules delete <id> --yes` for **every configured ID** before asking for new limits. Check the server list afterward because a failed deletion does not stop setup.

Cancel or press Enter to keep the existing rules and autonomous setting. Both cancellation and completion exit 0. If the script prints `Cancelled.`, stop. When a caller supplies `REVENIUM_SETUP_OUTCOME_FILE`, the script records `cancelled` or `completed`. `hermes revenium budgets` applies `--autonomous` and prints next steps only on exit 0 with `completed`.

## Auto-migration (legacy alertId installs)

With `enforceBudgets` consent, cron attempts migration on the next run if a v1.2 configuration has `alertId` but no `ruleIds`. See `docs/reference/migration-guardrails.md` for enforcement settings, failure handling and manual recovery.

## Multi-profile / fleet installs

A Hermes **profile** is a separate Hermes home directory with its own `config.yaml`,
`.env`, `SOUL.md`, sessions, skills, cron jobs and `state.db` under
`~/.hermes/profiles/<name>/`. The default profile uses `~/.hermes/` directly
(see the Hermes user guide `user-guide/profiles.md`; enumerate with
`hermes profile list` or by scanning `~/.hermes/profiles/*/`).

Install for every profile or name the profiles to include:

```bash
# Wire the default home AND every ~/.hermes/profiles/<name>/ home:
bash ~/.hermes/skills/revenium/scripts/install.sh --all-profiles

# Or wire specific profiles (repeatable):
bash ~/.hermes/skills/revenium/scripts/install.sh --profile gtm --profile qa
```

`--all-profiles` installs the plugin, hooks and cron once per profile with
`HERMES_HOME` / `REVENIUM_STATE_DIR` / `REVENIUM_AGENT_NAME` set to that profile.
The individual installers accept the same flags:

```bash
bash ~/.hermes/skills/revenium/scripts/install-cron.sh  --all-profiles
bash ~/.hermes/skills/revenium/scripts/install-hooks.sh --all-profiles --auto-accept
```

### Per-agent attribution (AGENT vs ORGANIZATION dimension)

Revenium tracks spend by assigning each profile a distinct AGENT. `--all-profiles` defaults
`REVENIUM_AGENT_NAME` to **`Hermes-<profile>`** for named profiles (and `Hermes`
for the default profile). To override a name, set `REVENIUM_AGENT_NAME`
in the profile's crontab environment or its state directory's `env` file. The native plugin
ignores the `env` file and names each profile's agent itself.

The AGENT dimension (`--agent`) identifies the profile. For ORGANIZATION, set
`organizationName` in `config.json` to the company or product (e.g. `tableforone`).
Completions, tool events and `revenium jobs create` use the same organization so
jobs and transactions stay together. **Do not** use an agent or profile name for
`organizationName`. Cron logs a `WARN` if `organizationName` resembles an agent
name (`Hermes`, `Hermes-<x>` or the configured agent).

Set the organization in one of three ways:

- Answer the "Organization name" prompt in `setup-guardrails.sh --interactive`.
- Pass `--organization-name <name>` to `install.sh` or `setup-guardrails.sh` (e.g. `install.sh --all-profiles --organization-name tableforone`). `install.sh` saves the name in each profile's `config.json` even with `--skip-guardrails`.
- Add `"organizationName": "…"` to `config.json`.

Profiles for one company or product usually share the same ORGANIZATION. Use AGENT to distinguish them.

### Squad grouping across the fleet (`REVENIUM_SQUAD_NAME`)

Use SQUAD to group agents across a fleet or team. `--squad-id` is the root
session id. It groups the root and its subagents into one execution. Revenium
groups those executions by squad name.

Without `REVENIUM_SQUAD_NAME`, `--squad-name` defaults to the agent name,
using the root marker's agent name before `REVENIUM_AGENT_NAME`. Each profile
has a distinct `Hermes-<profile>` name, so SQUAD duplicates AGENT by default.

To group profiles, set `REVENIUM_SQUAD_NAME`. It takes precedence over the
root marker's agent name and `REVENIUM_AGENT_NAME`. Leave it unset to send
the same data as before.

For one installation, append the name to `~/.hermes/state/revenium/env`. `cron.sh` reads it with `allexport` each time it runs, as it does for `REVENIUM_AGENT_NAME` (see `docs/reference/migration-guardrails.md`).

```bash
echo 'REVENIUM_SQUAD_NAME=gtm-fleet' >> ~/.hermes/state/revenium/env
```

For a fleet, export one squad name before the loop. Keep each profile's agent
name, `HERMES_HOME` and `REVENIUM_STATE_DIR` separate. This example is not a
bundled script:

```bash
# Shared across every profile — hoisted OUTSIDE the loop:
export REVENIUM_SQUAD_NAME="gtm-fleet"

for profile in gtm-alice gtm-bob gtm-carol; do
  (
    # Per-profile — distinct inside the loop:
    export HERMES_HOME="${HOME}/.hermes/profiles/${profile}"
    export REVENIUM_STATE_DIR="${HERMES_HOME}/state/revenium"
    export REVENIUM_AGENT_NAME="Hermes-${profile}"
    bash "${HERMES_HOME}/skills/revenium/scripts/cron.sh"
  )
done
```

The three agents (`Hermes-gtm-alice`, `Hermes-gtm-bob`,
`Hermes-gtm-carol`) share one squad (`gtm-fleet`).

- `install-cron.sh` does not set `REVENIUM_SQUAD_NAME` in the crontab.
  Use the `env` file or export the variable in a wrapper. The native plugin
  does not read the `env` file; export the variable in the Hermes process instead.
- Running `hermes-report.sh` by hand does **not** source the `env` file;
  only `cron.sh` does. A manual run needs the variable exported in the
  calling shell.

With a `revenium` CLI older than v1.3.0 the reporter omits all three squad flags, including `--squad-name`. Setting `REVENIUM_SQUAD_NAME` has no effect.

### Cron fan-out (no clobbering)

`install-cron.sh` gives each profile a `# hermes-revenium-metering-<profile>` entry with its own `HERMES_HOME`, `REVENIUM_STATE_DIR`, `REVENIUM_AGENT_NAME` and `REVENIUM_CRON_SETTLE_SECONDS`. It removes stale entries whose `cron.sh` no longer exists. `uninstall-cron.sh` removes metering entries for **all profiles** and leaves unrelated entries alone.

### `REVENIUM_CRON_SETTLE_SECONDS` sizing vs job-inference latency

The reporter normally waits for `markers/.ready/<sid>` or the end of `REVENIUM_CRON_SETTLE_SECONDS`. The plugin can classify a session on its first turn, but only a session boundary can produce `.ready`. This file tells the reporter it can proceed. It does not prove the classifier found a job. An open gateway chat or an installation without a classifier can reach the time limit first.

The default is 600 seconds. Allow more time than your slowest job inference. Concurrent profiles have taken about 200 seconds for one model call. If the reporter records a completion in the ledger before the job exists, deduplication by `muid` prevents it from linking the completion later. `revenium jobs transactions <id>` can then show "No transactions found". You can lower the limit if you only meter usage and have no classifier.

### Long first turns: `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS`

The clock starts when the session begins. The classifier normally runs when the first turn ends. With a healthy classifier, the reporter gives a live session without markers up to `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS` (default 7200) from the start. This includes sessions still running or ended less than `REVENIUM_CRON_SETTLE_SECONDS` ago. A late classification gets a settle window for job inference before the reporter sends accumulated spend.

Budget checks cannot act on spend that Revenium has not received. On one fleet with a longest first turn of 35 minutes, waiting for a job delayed the affected spend by a median of 3 minutes (p90 12 minutes, maximum 25). Lower the cap for earlier reporting or set it to `0` to disable the extra wait. Without a healthy classifier this hold does not apply.

For **subagents**, count the same cap from the root session's start. A subagent
can finish before the root has a job. The reporter cannot link a completion
after sending it, so it holds subagent spend while the root is running, has
not reached a session boundary and has no job record. Once the root's job
marker appears, the reporter sends the spend linked to that job.

On one fleet, 82% of subagent tokens went unlinked without this hold. Waiting
for the marker delayed reporting by a median of 10 minutes after the subagent
finished (27 minutes at most). Both figures cover the period since the classifier
stabilized on that fleet. Look for `holding <n> subagent session(s) of <root>`
once per held root per tick. The same cap, `0` setting and metering-only
exception apply.

### Headless gateways: `hooks_auto_accept`

Headless gateways cannot prompt for shell-hook approval. For a clone install, set `hooks_auto_accept: true` in each gateway profile's `config.yaml` unless the commands already have approval. `install-hooks.sh --auto-accept` enables automatic approval for the profile, so review its hooks first. `install.sh --all-profiles` passes `--auto-accept` for each fleet child. For usage only, `install-hooks.sh --metering-only` registers just `post_tool_call` and omits both enforcement hooks.

If both installations exist, the `revenium` plugin checks each event separately. It defers only to a matching Revenium command without a matcher and with approval through the allowlist, `hooks_auto_accept` or `HERMES_ACCEPT_HOOKS`. Registration alone does not establish approval. Plugin-managed consent changes apply on the next hook. Only credentials retain a timed cache. The plugin leaves installer-owned `consent.json` alone unless you explicitly transfer control with `hermes revenium consent adopt`.

### Multiplex mode (one gateway serves all profiles)

Both deployment modes from `user-guide/multi-profile-gateways.md` are supported:

- By default each gateway runs with `HERMES_HOME` set to its profile. The classifier and cron use that home.
- With `gateway.multiplex_profiles: true`, a single gateway serves multiple profiles, but Revenium classifies and meters only the default profile's sessions. The classifier and cron use the session's `profile_name` (or its `agent:<profile>:…` namespace) only to tell that another profile owns it, and then skip it: no model call, no marker, nothing reported, no ledger line. Consent is read only from the process home. The reporters count skipped sessions in their Done lines (`other-profile N`). To meter every profile, run one gateway per profile.

## How attribution works

A classification consists of a `GUARDRAIL` marker followed by a `CHAT` marker. The reporter normally sends one `revenium meter completion` with `--operation-type CHAT` for the pair. It assigns the full token share to that call instead of showing two transactions with the same duration. `api-event-report.sh` also treats the pair as one classification. Budget filters use the dimensions above, not operation type.

To combine markers, both must be unreported and adjacent in that order. Their session, `task_type`, trace, inherited job and agent must match. An unmatched `GUARDRAIL` remains a `GUARDRAIL` row. If the old reporter already sent its `CHAT` partner, the remaining row goes out as `CHAT`. The ledger records both `muid` values for a combined call, `GUARDRAIL` first.

For multiple classifications in one window, S2 splits the token delta evenly. A short classification gets the same share as a long turn. Treat that share as an allocation, not a measurement. S3 weighting and the S4 guardrail estimator are not active.

Check `~/.hermes/state/revenium/revenium-metering.log` for the session's S2 entries:

- `INFO: S2: window=<n>, mean_per_marker=<delta_total // n>` counts the classifications that share the delta. A combined pair counts once. The mean uses floor division.
- `WARN: S2: classification-dominated window, attribution may be lossy` means `n == 2` and at least one marker still has `operation_type == GUARDRAIL`. An equal split can overstate the cost of that classification.

Cron reads `task_type` and `operation_type` from the markers (see `references/task-taxonomy.md`). It does not infer them from prompts. If all markers have already been reported, later usage can inherit the latest task type, trace and eligible job link. Without a usable classification, cron sends `--task-type unclassified` and `--operation-type CHAT`.

When markers carry different `agent` or `trace_id` values across a session, each Revenium meter call records the per-turn attribution; per-session aggregation happens dashboard-side.

### Trace names and the dependency graph

The reporter sends each flag only if the installed `revenium` CLI supports it. Older versions meter as before.

- `--trace-name` uses the root session title from `state.db`, then the latest `job_name` other than a synthetic guardrail halt, then the first marker's `task_type`. Revenium uses the first name it receives. Auxiliary and subagent rows use the same lookup. A trace without a name can appear as "Unnamed trace". Titles and generated names can contain sensitive text.
- `--parent-transaction-id` links auxiliary rows to the session's latest reported main completion and subagent completions to the root's latest reported completion. The reporter uses the ledger. Once a row is eligible to send, it does not wait for a parent transaction. Without one the graph lacks that edge, even if the job link exists. Root completions have no parent.

## Mechanical classification hook

With `classifyTasks` consent, `post_llm_call`, `on_session_finalize` and `on_session_end` can trigger classification. The plugin reads `~/.hermes/state/revenium/markers/<sid>.jsonl`. A root session's first task label, including `unclassified`, prevents another automatic task lookup for that session. A failed model call writes no pair so a later trigger can retry. Job inference runs separately and can recheck `CANCELLED` on later turns.

For subagents, the plugin follows `state.db.sessions.parent_session_id` and uses the root's latest `task_type` if available. Otherwise it can classify the subagent's task separately. Only the root gets automatic job inference. When budget enforcement is active and `guardrail-status.json` shows `halted`, the plugin skips model calls and uses `unclassified` for a new task that would need one.

The skill installer places `revenium-classifier` in `~/.hermes/plugins/revenium-classifier/` and adds it to `plugins.enabled`. `hermes skills install` alone does not include the runtime, and `references/bootstrap.sh` does not download it. Install the skill from a checkout of the repository instead. The `revenium` plugin loads the bundled classifier directly and defers to an enabled `revenium-classifier` if both exist.

Restart the process serving the profile after installation or an update. For a gateway, run `hermes gateway restart`. For a desktop-managed server, quit and reopen the app.

Check the Hermes startup log for the plugin load and verify that a new session produces markers when classification is enabled.

For the separate classifier installation, these checks confirm only that the files exist:

```
test -f ~/.hermes/plugins/revenium-classifier/plugin.yaml
test -f ~/.hermes/plugins/revenium-classifier/__init__.py
test -f ~/.hermes/plugins/revenium-classifier/classifier.py
```

**Do NOT** use `hermes hooks list` or `hermes hooks test` to verify classifier activity. They inspect shell hooks, not plugin callbacks.

If you previously installed the `agent:end` gateway hook in `~/.hermes/hooks/revenium-classifier/`, you can remove that obsolete directory after verifying the plugin.

## Marker file pruning

`prune-markers.sh` checks each session's JSONL file under `~/.hermes/state/revenium/markers/` against the latest `HERMES:<sid>:…:<unix_ts>:…` ledger timestamp. Without a ledger entry it uses the file's modification time.

Run pruning manually. Cron does not run it. `REVENIUM_MARKER_RETENTION_DAYS` overrides the 30-day default in `common.sh`. The script logs dry-run candidates and deletions to `${LOG_FILE}` via `info`.

The script removes `markers/.ready/<sid>` only after the marker is gone and the sentinel has aged past the retention window. A recent sentinel without a marker can help diagnose a classification failure.

### How to run

```bash
# Preview candidates without deleting (dry-run)
bash ~/.hermes/skills/revenium/scripts/prune-markers.sh --dry-run

# Delete stale marker files
bash ~/.hermes/skills/revenium/scripts/prune-markers.sh

# Override the retention window (e.g., 60 days)
REVENIUM_MARKER_RETENTION_DAYS=60 bash ~/.hermes/skills/revenium/scripts/prune-markers.sh
```

### Manual UAT triple-case

Run this fixture only in an isolated test installation. It writes to the default ledger and the live pruning step deletes every eligible file in that home.

```bash
STATE_DIR=~/.hermes/state/revenium
mkdir -p "${STATE_DIR}/markers"

# 1. Create a stale session marker (31 days old)
OLD_TS=$(python3 -c "import time; print(int(time.time()) - 31*86400)")
echo '{"muid":"aaa","ts":'"${OLD_TS}"',"sid":"old-test","task_type":"research","operation_type":"CHAT"}' \
  > "${STATE_DIR}/markers/old-test.jsonl"
echo "HERMES:old-test:1000:${OLD_TS}:aaa" >> "${STATE_DIR}/revenium-hermes.ledger"

# 2. Create a fresh session marker (today)
FRESH_TS=$(python3 -c "import time; print(int(time.time()))")
echo '{"muid":"bbb","ts":'"${FRESH_TS}"',"sid":"fresh-test","task_type":"generation","operation_type":"CHAT"}' \
  > "${STATE_DIR}/markers/fresh-test.jsonl"
echo "HERMES:fresh-test:500:${FRESH_TS}:bbb" >> "${STATE_DIR}/revenium-hermes.ledger"

# 3. Create an orphan marker (no ledger entry, mtime 31 days ago)
echo '{"muid":"ccc","ts":'"${OLD_TS}"',"sid":"orphan-test","task_type":"review","operation_type":"CHAT"}' \
  > "${STATE_DIR}/markers/orphan-test.jsonl"
touch -t "$(python3 -c "import datetime; dt=datetime.datetime.utcnow()-datetime.timedelta(days=31); print(dt.strftime('%Y%m%d%H%M.%S'))")" \
  "${STATE_DIR}/markers/orphan-test.jsonl"

# 4. Dry-run: expect old-test + orphan-test in output, fresh-test absent
bash ~/.hermes/skills/revenium/scripts/prune-markers.sh --dry-run

# 5. Live run: confirm old-test + orphan-test deleted, fresh-test kept
bash ~/.hermes/skills/revenium/scripts/prune-markers.sh
ls "${STATE_DIR}/markers/"

# 6. Idempotent re-run: expect "prune: summary, scanned=1 kept=1 removed=0"
bash ~/.hermes/skills/revenium/scripts/prune-markers.sh
```
