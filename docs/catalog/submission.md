# Catalog submission (draft, not submitted)

[← Documentation index](../README.md)

The entry to add is [`revenium.yaml`](revenium.yaml), as `plugin-catalog/revenium.yaml` in `NousResearch/hermes-agent`. The entry pins release candidate `2f090f9ae1c2729dedb269e459bfcd51dde5e443` on `main`, which carries `version` 1.0.0 to match `skills/revenium/plugin.yaml`. If the plugin changes before you open the PR, pin the new commit and check the versions again.

Analysis used hermes-agent `08b86d163caedc53e3ac051a9b493c5ea152260b` (2026-12-13) and hermes-official-plugins `a42a3b2208a9ea3ab20e9a48b9878ed18a51f9d2`.

## PR title

Add revenium: Revenium cost reporting and budgets (opt-in)

## PR description

Adds `revenium`, which reports Hermes token usage, tool events and job outcomes to Revenium and can block tool calls when a Revenium budget rule halts. It also names each session's task and job with one or two `ctx.llm` calls so usage can be grouped by the work that caused it.

Every capability is a `config_schema` bool that defaults to `false`. With nothing switched on, the hooks write nothing, make no model call and start no reporting run. Missing, malformed or non-boolean settings count as off.

**Hermes surfaces used:** `register_hook` for `on_session_end`, `on_session_finalize`, `post_llm_call`, `post_api_request`, `pre_llm_call`, `pre_tool_call` and `post_tool_call`; `ctx.llm.complete` with no task, provider or model; `ctx.get_config`; `ctx.set_config` (only for `hermes revenium consent adopt`); `ctx.has_plugin`; `ctx.on_unload`; `register_cli_command("revenium")`; `agent.secret_scope.get_secret`; `hermes_constants.get_hermes_home`; and stdlib `contextvars.copy_context`, so a profile's reporting tick reads that profile's settings. No private core imports (validator: no warnings).

**Disclosures (rule 13):**

- **Third-party network calls.** Reporting sends token counts, models, session titles, task and job names, failure reasons and tool names and errors to Revenium. Budgets read Revenium rules. Both go through the `revenium` CLI. Who prompted Hermes (Slack member ID, email address or webhook name) is sent only under its own switch, `attribute_subscribers`.
- **Model calls.** Classification sends up to about 6,000 characters of session text to the user's own provider through `ctx.llm`, billed to the user. Experimental value estimation does the same once per successful job.
- **Shell commands.** The native hooks pipe Hermes' shell-hook payload to the bundled `pre_llm_call.sh`, `pre_tool_call.sh` and `post_tool_call.sh` (5-second timeout, failing open). Reporting runs `scripts/cron.sh`, which calls `bash`, `python3`, `sqlite3` and `revenium`.
- **Background process.** A daemon thread runs `cron.sh` once a minute while Hermes runs, starting only after the first hook fires and only when reporting or budgets are on and credentials are complete. A profile's tick runs only after a turn in that profile and fails closed otherwise, so a multiplexed gateway never reads one profile's settings for another. It stops on unload. On a new halt in autonomous mode with a notification channel configured, `guardrail-check.sh` runs `hermes chat --toolsets messaging` once.
- **Reads outside the plugin's data.** `state.db` (read-only, through `sqlite3`) for session totals and `session_model_usage`, and `config.yaml` (read-only) to detect the skill's shell hooks. State is written to `<HERMES_HOME>/state/revenium/`, shared with the skill install of the same code, rather than `plugin-data/`.
- **Stored credentials.** The API key is a `secret` field (profile `.env`), read with `get_secret` and passed to the CLI as `REVENIUM_API_KEY` for each run. Team, Tenant and User IDs are plain settings. The CLI still reads `~/.config/revenium/config.yaml` for any value the plugin leaves unset, such as the API URL.

**Install and verify (for reviewers):**

```bash
hermes plugins validate <clone>/skills/revenium --install-deps --json   # 15/15, no warnings
hermes plugins install revenium --no-enable
hermes plugins enable revenium
hermes revenium status        # everything off, nothing ready, no credentials printed
hermes plugins config revenium   # switch on classify_tasks only
hermes chat -Q -q "summarise README.md"
ls ~/.hermes/state/revenium/markers/   # one <session>.jsonl, no api-events, no tool-events
```

No Revenium account is needed to load, inspect or classify. Reporting needs one.

**Tests:** `python3 -m unittest discover -s tests -p 'test_*.py'`. `tests/test_marketplace_plugin.py` drives the real `register()` from a copy installed at `<home>/plugins/revenium` with no skill present. `tests/test_consent_gates.py` runs the real scripts against a fake `revenium` CLI.

## Hermes behaviour that affects installs

Found by running the plugin in a Hermes v1.0.3 container. None of it needs a change in the plugin.

- `hermes plugins enable` rebuilds Hermes' environment from PyPI, so it needs network access.
- The skill install's shell hooks need `--accept-hooks` or the allowlist when there is no TTY to approve them. The plugin's native hooks don't.
- Plugins run inside the gateway daemon. A one-shot `hermes chat -Q -q` starts a gateway that idles out after 600 seconds, so reporting continues for about ten minutes after the last chat.
- `register_cli_command` is skipped under `plugins.isolation: host`. The `hermes revenium` actions (`status`, `consent adopt` and `budgets`) are unavailable there, and the plugin degrades to the scripts: `consent.sh status`, `plugin-runtime.json` and `setup-guardrails.sh` with the `REVENIUM_*` credentials exported.

## Upstream requests

These would remove the remaining workarounds. None blocks the plugin.

1. **Scheduled plugin work that doesn't need an agent.** `cron.plugin_api.ensure_named_job` creates prompt jobs, which spend tokens. A `no_agent` or script job would let reporting run while no Hermes process is up, as the skill's crontab does today.
2. **A public reader for auxiliary usage.** `session_model_usage` has no public accessor, so the reporter reads `state.db` with `sqlite3`. `persistence_assembly.open_persistence_reader` covers sessions but not that table.
3. **A capability or install prompt for telemetry.** Rule 13 makes reporting opt-in, but nothing in the manifest lets a plugin declare it, so the install prompt can't show it next to tools and hooks.

## Admission risks

- **Rule 3 (self-updating code).** `references/bootstrap.sh` and the installers ship in the pinned tree because the skill install needs them. `bootstrap.sh` clones this repository. The plugin never runs them. The scanner rates the tree `safe`, but a reviewer may still ask for them to move.
- **Rule 11 (credentials).** The plugin passes every credential it has to the CLI through the environment, which outranks the CLI's config file. For unset values the CLI falls back to its own file. A reviewer may read that as using another tool's login.
- **Rule 12 (approvals).** The skill's shell hooks need Hermes' shell-hook approval. The plugin runs the same scripts from native hooks, approved once when the plugin is enabled. That's how native hooks work, but the PR should say it.
- **External tools.** Reporting and budgets need `bash`, `sqlite3` and the `revenium` CLI, which `--install-deps` can't provide. `hermes revenium status` names whichever is missing.
- **Reporting only while Hermes runs.** Documented in the README and the entry. Usage is never lost, only delayed until the next run.
- **Floor.** `requires_hermes: ">=0.21.5"` comes from the `secret` config type, which first shipped in v2026.9.24 (0.21.5). Validated on v2026.9.24 and v1.0.3, and on upstream HEAD with Python 3.14. 0.21.2's validator crashes on any `requires_hermes` value, so it couldn't be tested there.
