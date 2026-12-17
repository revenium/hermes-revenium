# Catalog submission (draft, not submitted)

[← Documentation index](../README.md)

Copy [`revenium.yaml`](revenium.yaml) to `plugin-catalog/revenium.yaml` in `NousResearch/hermes-agent`. It pins `skills/revenium` at `2f090f9ae1c2729dedb269e459bfcd51dde5e443` (version 1.0.0). If you change any packaged files, including the README or manifest, repin the entry to the published commit and validate that exact tree before opening the PR.

[Catalog rules reviewed at `821eadfc`](https://github.com/NousResearch/hermes-agent/blob/821eadfc3eb4eb4c6810ccdd4f531cf679884482/plugin-catalog/README.md).

## PR title

Add revenium: Revenium cost reporting and budgets (opt-in)

## PR description

`revenium` attributes model usage to jobs and can block the next tool call after a budget halt. All six switches default to off on a fresh install. Only a Boolean `true` grants consent. An existing skill install keeps control of its consent record until the operator runs `hermes revenium consent adopt`.

The plugin registers `on_session_end`, `on_session_finalize`, `post_llm_call`, `post_api_request`, `pre_llm_call`, `pre_tool_call` and `post_tool_call`. It uses `ctx.llm.complete`, `ctx.get_config`, `ctx.has_plugin`, `ctx.on_unload` and `register_cli_command("revenium")`. Only `consent adopt` calls `ctx.set_config`.

**Disclosures (rule 13):**

- Classification sends session excerpts to the user's model provider through `ctx.llm`. Job classification uses up to about 6,000 characters per excerpt. Experimental value estimation can send another excerpt and retry. The provider bills these calls.
- Reporting sends model and agent names, token counts, task labels, session titles, job outcomes and tool events to Revenium. Cumulative totals can include usage from before consent and while reporting was off. Titles, job names, failure reasons and tool errors can quote session text. `attribute_subscribers` separately controls Slack member IDs, email addresses and webhook names.
- Native hooks run `pre_llm_call.sh`, `pre_tool_call.sh` and `post_tool_call.sh` with a five-second timeout. They fail open. The plugin reads `config.yaml` and hook approvals to identify existing skill hooks. In autonomous mode a recorded halt blocks subsequent tool calls, not work in progress. A configured halt notification runs `hermes chat --toolsets messaging` and can incur a model charge.
- A background thread starts after a profile's first hook. Each minute it checks whether reporting or budgets are enabled, credentials are complete and the skill's crontab is inactive. It runs `scripts/cron.sh` with `bash`, `python3`, `sqlite3` and the Revenium CLI. The worker uses `contextvars.copy_context` and `hermes_constants.get_hermes_home` to check the profile. It stops on unload.
- The reporter reads `state.db` for session totals and `session_model_usage`. The plugin shares `<HERMES_HOME>/state/revenium/` with the skill. Uninstalling the plugin leaves those records in place.
- `agent.secret_scope.get_secret` reads the API key from the profile's secret store (`.env`). The plugin passes it as `REVENIUM_API_KEY` to the CLI. Team, Tenant and User IDs are ordinary settings. The CLI can read unset values such as the API URL from `~/.config/revenium/config.yaml`.

**Install and verify (for reviewers):**

From the repository root, use a clean checkout of the pinned commit and a disposable Hermes profile. Set `CATALOG_ENTRY` to the absolute path of the proposed YAML file in the catalog PR:

```bash
hermes plugins validate skills/revenium --install-deps --catalog-entry "$CATALOG_ENTRY" --json
```

With the proposed entry available in the reviewer's catalog, run:

```bash
hermes plugins install revenium --no-enable
hermes plugins enable revenium
hermes revenium status
```

Check that all six switches are off on a fresh profile. To test classification without a Revenium account, enable only `classify_tasks` in `hermes plugins config revenium`. Use a synthetic task with no sensitive text. Your model provider bills this test. Look for a new `state/revenium/markers/<session>.jsonl` in that profile, with no new API or tool events. A marker confirms local classification only.

Run `python3 -m unittest discover -s tests -p 'test_*.py'` from the repository root. `tests/test_marketplace_plugin.py` exercises registered callbacks from an isolated plugin copy. `tests/test_consent_gates.py` runs the scripts with a fake CLI.

## Hermes behaviour that affects installs

The following observations apply to the Hermes v1.0.3 container test:

- Enabling the plugin rebuilt the Python environment from PyPI and required network access.
- Without a TTY, skill hooks needed `--accept-hooks` or an allowlist entry. Native plugin hooks didn't prompt separately.
- The gateway started by `hermes chat -Q -q` shut down after 600 idle seconds. Reporting stopped with it.
- Under `plugins.isolation: host`, the host skipped `register_cli_command`. If `hermes revenium` is unavailable, use `consent.sh status`, `plugin-runtime.json` and `setup-guardrails.sh` with the required `REVENIUM_*` credentials.

## Upstream requests

1. Can the gateway schedule `scripts/cron.sh` without a model call or a plugin thread? The current worker stops with the gateway.
2. Is there a public API for `session_model_usage` so the reporter can avoid querying the table directly?
3. Can the install prompt show telemetry disclosures alongside tools and hooks before a user enables the plugin?

## Admission risks

- The pinned package includes `references/bootstrap.sh` for skill installs. It clones this repository. The native plugin never calls it. Confirm that packaging the installer meets rule 3.
- The CLI can fall back to its own configuration for unset values. Review that fallback under rule 11.
- Approving the native plugin allows its hooks to run bundled scripts without separate shell hook prompts. Review that distinction under rule 12.
- `--install-deps` doesn't install `bash`, `python3`, `sqlite3` or the Revenium CLI. A stopped gateway cannot refresh the budget snapshot. Later runs can recover retained records and cumulative usage.
- `requires_hermes: ">=0.21.5"` reflects support for `secret` fields. Earlier validation covered v2026.9.24 (0.21.5), v1.0.3 and a development build with Python 3.14. The 0.21.2 validator crashed on `requires_hermes`.
