---
name: revenium
description: "MANDATORY guardrail check BEFORE EVERY OPERATION — read ~/.hermes/state/revenium/guardrail-status.json first, always, no exceptions. Enforces Revenium guardrails-native budget rules, warns on threshold exceedance, halts autonomous Hermes agents on guardrail block, and meters usage from ~/.hermes/state.db into Revenium."
version: 1.0.0
author: Revenium
license: MIT
category: DevOps
platforms: [macos, linux]
# Credentials live in the `revenium` CLI config (set by a clone install's install.sh via
# `revenium config set`), NOT in env vars. Declaring required_environment_variables
# made Hermes prompt ("Skill Setup Required") for REVENIUM_API_KEY etc. on skill
# load even though the scripts read them from the CLI config, which caused a redundant prompt.
#
# Credential source, documented here and DELIBERATELY NOT declared:
#   ~/.config/revenium/config.yaml   api-key, api-url, team-id, tenant-id, owner-id
#
# A `required_credential_files` entry for that path was removed 2026-09-25. It could
# never be satisfied. Hermes resolves each declared path RELATIVE TO HERMES_HOME and
# does not expand `~` (hermes-agent/tools/credential_files.py):
#
#     Path("~/.hermes") / "~/.config/revenium/config.yaml"
#       -> ~/.hermes/~/.config/revenium/config.yaml        (never exists)
#
# `~/...` is not an absolute path, so the absolute-path guard does not fire; a
# containment check then rejects anything outside HERMES_HOME BY DESIGN, so that a
# skill cannot declare `../../.ssh/id_rsa` and have it mounted into a sandbox. The
# revenium CLI config lives outside HERMES_HOME, so no form of this declaration can
# resolve.
#
# The cost of leaving it in was not cosmetic. The registry exists only to mount
# credentials into REMOTE terminal backends (Docker/Modal/SSH); on a host running
# `terminal.backend: local` it mounts nothing. But an unsatisfied entry sets
# `setup_needed`, and the cron preflight treats an unready attached skill as
# `[blocked_config:silent]` -- a scheduled job attaching this skill was refused before
# dispatch, silently, every day for 34 consecutive days before anyone noticed.
#
# Do not re-add it. The scripts read credentials from the `revenium` CLI config
# themselves and never needed the mount. If a remote terminal backend is ever
# supported, the credential file must first live inside HERMES_HOME and be declared by
# a path relative to it.
metadata:
  hermes:
    tags: [DevOps, FinOps, revenium, budgets, metering, observability]
    category: devops
---

# Revenium

## HALT CHECK — DEFENSE-IN-DEPTH BACKSTOP

Hermes shell hooks enforce guardrails. `pre_llm_call` injects the halt directive
before the LLM generates each response, and `pre_tool_call` blocks tool calls while
a halt is active. Use this fallback when the user has not consented to the hooks or the
hooks are unavailable.

**If you read `guardrail-status.json` and `halted` is `true`:** read the `haltedRule`
block for the offending rule's details. Your entire response must be exactly the
following and nothing else:

> Guardrail halt active — rule '[haltedRule.name]' ([haltedRule.metricType],
> [haltedRule.windowType]) at [haltedRule.currentValue] of [haltedRule.hardLimit]
> hard-limit. To resume: `bash ~/.hermes/skills/revenium/scripts/clear-halt.sh`

Substitute the values from `guardrail-status.json::haltedRule`. Do not add
any other content.

**If `halted` is `false`, proceed to the Guardrail Check Procedure below.**

## Guardrail Check Procedure

**MANDATORY: execute before EVERY response, EVERY tool call, EVERY operation.**

The guardrail status is maintained by a background cron job that checks Revenium
every minute and writes the result to `~/.hermes/state/revenium/guardrail-status.json`.
Read this local file. Do NOT call the Revenium API directly.

1. **Read guardrail status.** Read `~/.hermes/state/revenium/guardrail-status.json`.
   If it does not exist, tell the user "Guardrail status not yet available. The metering
   cron may not be installed. With the revenium catalog plugin, check `hermes revenium status`;
   in a clone install, run `bash ~/.hermes/skills/revenium/scripts/install-cron.sh`
   to set it up." Then proceed with the operation.

2. **Parse the status.** Extract `halted` from the JSON.

3. **Evaluate:**

   **If `halted` is `true`:** Follow the HALT CHECK backstop above. Output ONLY the
   halt message using `haltedRule` fields and stop.

   **If `halted` is `false`:** Proceed. Do NOT mention the guardrail status to the user.

### If guardrail-status.json is missing or unreadable

- Tell the user: "Guardrail status unavailable. Proceeding with caution."
- Proceed with the operation. Fail open; do not block the user.

## Path Resolution

This skill stores content under `~/.hermes/skills/revenium/` and mutable runtime state under `~/.hermes/state/revenium/`. Pass `~/` paths to file tools (read, write, edit); the tool resolves `~` to `$HOME`. For shell commands run through Hermes' terminal/execute_code toolsets, use `$HOME/.hermes/...` so the shell expands `$HOME`. In sandboxed Hermes environments, `~` may resolve differently from `$HOME`.

## When to Use

Use this skill to:

- enforce a spending budget before costly operations
- meter usage from `~/.hermes/state.db` into Revenium
- maintain a local budget status file for low-latency checks
- halt autonomous execution when spend exceeds a threshold
- deliver budget halt notifications through Hermes messaging

## Runtime State

Runtime state files:

- `~/.hermes/state/revenium/config.json`: alert ID, organization, autonomous flag, notification target
- `~/.hermes/state/revenium/guardrail-status.json`: last cron snapshot of Revenium guardrail rule state
- `~/.hermes/state/revenium/revenium-hermes.ledger`: idempotency ledger for metered transactions
- `~/.hermes/state/revenium/revenium-metering.log`: cron log

Skill content (scripts, references) lives at `~/.hermes/skills/revenium/`. Bundled scripts are addressable via `${HERMES_SKILL_DIR}/scripts/`.

## Setup

This section applies only when the user asks about Revenium: setting it up, budgets, guardrails, metering or AI spend. Other requests go ahead whether or not setup is complete. For a Revenium request, check whether `~/.hermes/state/revenium/config.json` exists AND contains a non-empty `ruleIds` array.

- **If YES** and the user has NOT requested reconfiguration: setup is complete. Do NOT re-run setup.
- **If NO** (file missing or file exists but `ruleIds` is absent or an empty array): walk the user through the Setup Flow below before acting on the Revenium request. Do not hold up their other work.

`config.json` may carry a legacy `alertId` field from a v1.2 install. Auto-migration deprecates and orphans that field, so ignore it for the setup-detection gate. The cron pipeline auto-migrates legacy installs on the next tick. See `docs/reference/migration-guardrails.md` for the migration contract.

### Setup Flow

Follow these steps in order. If any step fails, STOP and explain the failure. Do NOT prompt the user for budget details yourself and do NOT write any IDs into `config.json` yourself.

0. **Confirm the runtime shipped with this skill.** If the `revenium` plugin from the Hermes plugin catalog is enabled in this profile (`hermes revenium status` answers), do not run this flow. The plugin keeps its credentials in its own settings, which the user sets with `hermes plugins config revenium`; the API key is a secret setting there. Budget rules come from `hermes revenium budgets`. Otherwise check that `~/.hermes/skills/revenium/scripts/install.sh` exists. Only a clone install (the repository's `install.sh`) puts it there; the catalog plugin, tap installs and `hermes skills install` copies carry no installer. If it exists, the user can run `bash ~/.hermes/skills/revenium/references/bootstrap.sh`, which hands off to that bundled installer. If it does not, this copy carries no installer: it is a tap install, or a `hermes skills install` copy, which ships only `SKILL.md` and the support files named here as bundle-relative paths: `references/bootstrap.sh`, `references/setup.md`, `references/task-classification.md`, `references/job-declaration.md` and `references/troubleshooting.md`. Tell the user to install the plugin from the catalog or follow the repository's skill installation guide, then STOP. Do NOT clone, download or update the skill yourself; the bootstrap never downloads anything either.

   `install.sh` performs the setup below in the user's own terminal: consent, credentials, plugin, hooks, guardrails, cron and restart. For multiple profiles, add `--all-profiles` or `--profile <name>`.

1. **Verify the Revenium CLI is configured.** Run:
   ```
   revenium config show
   ```
   Check that **all four** of these are non-empty: **API Key**, **Team ID**, **Tenant ID**, **Owner ID**. Report only whether each is set. Never repeat a credential value in the conversation. If all four are set, skip to step 3. If the CLI is not on PATH, tell the user to install it (`brew install revenium/tap/revenium` on macOS) and STOP.

   > Do NOT gate solely on the API Key. `revenium jobs create` requires a Team ID. Without `team-id`, completion metering works, but each agentic-job create returns HTTP 400 `"Missing request parameter: teamId"` and job outcomes remain deferred. All four values must be present.

2. **If any of the four are missing:** do NOT ask the user to type or paste credentials into the conversation, and if they paste an API key anyway, do not repeat it, store it or pass it to a command; tell them to rotate it in Revenium. The user sets credentials outside the chat: they run `bash ~/.hermes/skills/revenium/scripts/install.sh` in their own terminal, which prompts for the API key, Team ID, Tenant ID and User ID locally and saves them in the revenium CLI's configuration.

   STOP and tell the user to run `/revenium` again when that is done. When they do, re-run `revenium config show` and confirm **all four** are now non-empty before continuing.

3. **Run the setup script:**
   ```
   bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
   ```
   On a fresh install, the script asks for the hard limit, period, optional organization name and autonomous mode. In autonomous mode it also asks where to send notifications. It creates or reuses a rule and writes `ruleIds` to `~/.hermes/state/revenium/config.json`. If rules already exist, cancelling at the recreate prompt leaves them in place. Do NOT prompt the user for budget details or write IDs into `config.json`; the script handles both.

   Capture the exit code and act on it:
   - **Exit 0, final output line `Created N rule(s). config.json updated. ruleIds=[...]`**: succeeded. Proceed to step 4.
   - **Exit 0, final output line `Cancelled.`**: operator cancelled. STOP without proceeding to step 4.
   - **Non-zero exit**: failure. Tell the user the failure message verbatim, instruct them to address it and re-run `/revenium`. STOP. Do NOT proceed to step 4.

   If the user asks to set up in shadow mode, run `setup-guardrails.sh --interactive --shadow-mode` instead. By default, rules created via `--interactive` are enforcing.

4. **Install the metering cron AND guardrail-halt hooks** (in order):
   ```
   bash ~/.hermes/skills/revenium/scripts/install-cron.sh
   ```
   This adds a per-minute cron entry that ships token deltas from `~/.hermes/state.db` to Revenium and refreshes `guardrail-status.json`.
   ```
   bash ~/.hermes/skills/revenium/scripts/install-hooks.sh
   ```
   This registers the `pre_llm_call`, `pre_tool_call` and `post_tool_call` revenium shell hooks in the Hermes hook configuration. The hooks are registered but inert until the user approves them on the next `hermes chat` invocation.

5. **Approve hooks on first `hermes chat`**. Hermes shows an approval prompt the first time each hook fires. The hooks are inert until approved.

Legacy `alertId` installs auto-migrate on the first cron tick. See `docs/reference/migration-guardrails.md` for the schema change and manual recovery procedure.

## `/revenium` Command Behavior

When the user invokes `/revenium`:

1. Show the configured `ruleIds` from `~/.hermes/state/revenium/config.json` and a one-line summary of each rule's current state (read from `guardrail-status.json`).
2. Show autonomous mode and current halt state from the available status file.
3. Offer:
   - `reconfigure` → run `bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive` (the script's re-run UX handles delete-and-recreate).
   - `done` → exit.

## Script Entry Points

- Set up guardrails budget rules (fresh install or reconfigure):
  ```
  bash ~/.hermes/skills/revenium/scripts/setup-guardrails.sh --interactive
  ```
- Install cron (clone install only):
  ```
  bash ~/.hermes/skills/revenium/scripts/install-cron.sh
  ```
- Install hooks (clone install only):
  ```
  bash ~/.hermes/skills/revenium/scripts/install-hooks.sh
  ```
- Run metering once:
  ```
  bash ~/.hermes/skills/revenium/scripts/cron.sh
  ```
- Clear halt:
  ```
  bash ~/.hermes/skills/revenium/scripts/clear-halt.sh
  ```

## References

- `references/setup.md`: setup, reset and reconfigure flows
- `references/troubleshooting.md`: failure modes and operator fixes

## Verification

Run these in order:

```bash
crontab -l | grep hermes-revenium-metering         # one entry
bash ~/.hermes/skills/revenium/scripts/hooks-status.sh   # exit 0 = registered + firing
jq '.ruleIds' ~/.hermes/state/revenium/config.json # non-empty array
```

Wait one cron tick (≤60s), then:

```bash
cat ~/.hermes/state/revenium/guardrail-status.json  # expect rules[] populated
```

- `bash ~/.hermes/skills/revenium/scripts/install-cron.sh` succeeds and `crontab -l | grep hermes-revenium-metering` returns one entry.
- `bash ~/.hermes/skills/revenium/scripts/install-hooks.sh` succeeds; then `bash ~/.hermes/skills/revenium/scripts/hooks-status.sh` confirms all three hook commands (`pre_llm_call`, `pre_tool_call`, `post_tool_call`) are registered and firing.
- `bash ~/.hermes/skills/revenium/scripts/cron.sh` updates `~/.hermes/state/revenium/guardrail-status.json`.
- Revenium receives transactions from `~/.hermes/state.db` (visible in the Revenium UI under metering).
- When a guardrail rule is blocked with autonomous mode on, `guardrail-status.json` flips to `halted: true` and Hermes sends the halt notification (including the most recent enforcement-events list entry) through the configured messaging channel.

## FINAL ACTION — TASK CLASSIFICATION

**MANDATORY. NON-NEGOTIABLE. Execute before EVERY yield back to the user on a substantive turn.** Skipping causes the cron pipeline to record `unclassified` attribution.

Classify the turn if you called any non-read-only tool, produced > 200 words or answered a multi-step reasoning question. Skip only when your entire response is ≤ 2 sentences AND you called zero tools.

For a subagent, write both fallback markers to `markers/<sid>.jsonl` using the subagent's own `sid`. Set `trace_id` to the root session ID and include `agentic_job_id` when the root job exists. The classifier follows `state.db.sessions.parent_session_id` to resolve the root automatically.

See `references/task-classification.md` for the trigger rules, the `write_marker` snippet, the blocklist and worked examples.

## FINAL ACTION — JOB DECLARATION

With classification enabled, `revenium-classifier` can infer jobs after a completed
turn or when Hermes finalizes or ends a session. It writes the `kind:"job"` marker
to `markers/<sid>.jsonl` without agent involvement. This section is a fallback.

**Write a job marker yourself only if you have explicit, specific reason to
believe the automatic path failed** (e.g., you can see that `markers/<sid>.jsonl`
exists and contains task markers but no `kind:"job"` line for an arc you know
completed). Do not write a job marker as a routine end-of-turn action.

The frozen Phase 7 D-03 marker shape (for reference if you need the backstop):
`{"kind":"job","ts":<unix_float>,"sid":<session_id>,"agentic_job_id":<str>,`
`"job_name":<str>,"job_type":<str>,"status":"SUCCESS"|"FAILED"|"CANCELLED"}`

For a FAILED arc, add an optional `"failure_reason":<str>` (brief plain-text cause).
The cron ships it to Revenium as `--metadata` on `jobs outcome`; omit it for
SUCCESS/CANCELLED. Absent key = no-op (readers default to empty).

See `references/job-declaration.md` for the arc-boundary and SUCCESS/FAILED/CANCELLED
criteria the classifier uses (and the rare backstop case), plus the opt-in
outcome-value assessment contract. `references/config-schema.md` documents the
`config.json` schema, including the `llmOutcomeEvaluation` block that gates it.

## LAST WORD — PRE-RESPONSE CHECKLIST (EVERY TURN)

Before you yield any response, answer these three questions. If any answer is NO, take the corrective action before sending.

1. **Have I read `~/.hermes/state/revenium/guardrail-status.json` during THIS turn?** If NO, read it now, before responding. Every turn requires a fresh read; a prior turn's read does not count. Do not trust memory, context or a summarized earlier result.

2. **Is `halted` true in the file I just read?** If YES, the HALT CHECK section at the top of this file overrides EVERYTHING below it including both FINAL ACTION sections (TASK CLASSIFICATION and JOB DECLARATION). Their "MANDATORY" imperatives do NOT apply while halted. The only permitted action is the mandated CANCELLED marker write (if an arc was in progress) followed by the verbatim halt string from the HALT CHECK block. Nothing else.

3. **Did I complete the TASK CLASSIFICATION FINAL ACTION (and a job marker backstop if I had explicit reason to believe the automatic classifier path failed)? If NO, write the missing task marker first before sending the response.**
