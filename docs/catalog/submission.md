# Hermes catalog submission

## PR title

Add Revenium for Hermes: opt-in task costs and budget controls

## PR description

This entry pins the [Revenium plugin](https://github.com/revenium/hermes-revenium/tree/91c3c02132cc1e125ba3a170807be7d8745ea538/skills/revenium) at `91c3c02132cc1e125ba3a170807be7d8745ea538` (1.0.0, Linux and macOS, Hermes 0.21.5 or later). It groups model usage by task and job, including retries and subagents. Local usage capture requires no account. Reporting and budgets require a Revenium account.

All six switches default to off on a fresh install. Only a Boolean `true` grants consent. An existing skill install keeps control of its consent record until the operator runs `hermes revenium consent adopt`.

The plugin registers `on_session_end`, `on_session_finalize`, `post_llm_call`, `post_api_request`, `pre_llm_call`, `pre_tool_call` and `post_tool_call`. It uses `ctx.llm.complete`, `ctx.get_config`, `ctx.has_plugin`, `ctx.on_unload` and `register_cli_command("revenium")`. Only `consent adopt` calls `ctx.set_config`.

**Disclosures (rule 13):**

- Classification sends session excerpts to the user's model provider through `ctx.llm`. Job classification uses up to about 6,000 characters per excerpt. Experimental value estimation can send another excerpt and retry. The provider bills these calls.
- Reporting sends model and agent names, token counts, task labels, session titles, job outcomes and tool events to Revenium. Cumulative totals can include usage from before consent and while reporting was off. Titles, job names, failure reasons and tool errors can quote session text. `attribute_subscribers` separately controls Slack member IDs, email addresses and webhook names.
- Native hooks run `pre_llm_call.sh`, `pre_tool_call.sh` and `post_tool_call.sh` with a five-second timeout. They fail open. The plugin reads `config.yaml` and hook approvals to identify existing skill hooks. In autonomous mode a recorded halt blocks subsequent tool calls, not work in progress. A configured halt notification pipes fixed text to `hermes send`, so it makes no model call.
- A background thread starts after a profile's first hook. Each minute it checks whether reporting or budgets are enabled, credentials are complete and the skill's crontab is inactive. It runs `scripts/cron.sh` with `bash`, `python3`, `sqlite3` and the Revenium CLI. The worker uses `contextvars.copy_context` and `hermes_constants.get_hermes_home` to check the profile. It stops on unload.
- The reporter reads `state.db` for session totals and `session_model_usage`. The plugin shares `<HERMES_HOME>/state/revenium/` with the skill. Uninstalling the plugin leaves those records in place.
- Classification, reporting and consent are bound to the profile the process runs in. On a gateway serving several profiles, sessions another profile owns (or whose root it owns) are skipped: no model call, no marker, nothing reported, nothing written into either profile's state. Consent is read only from the process's own state directory. The reporters count the skipped sessions in their log.
- A failed report logs its session and record ids, the exit code and the first line of the CLI output, cut to 300 characters with email addresses masked. It never prints the command.
- `agent.secret_scope.get_secret` reads the API key from the profile's secret store (`.env`). The plugin passes it as `REVENIUM_API_KEY` to the CLI. Team, Tenant and User IDs are ordinary settings. A blank `api_url` selects `https://api.revenium.ai/profitstream`. An invalid override prevents sending. Neither shell variables nor a prior CLI or skill installation select the native endpoint.

The plugin directory carries no legacy installer. The installer that configures the Revenium CLI, approves shell hooks and restarts the gateway lives in the repository's `installer/` directory, outside the pinned subdir, and only a clone install from the repository runs it. `references/bootstrap.sh` only hands off to an installer that is already present; in a plugin install there is none, so it explains how to enable the plugin and exits without downloading or changing anything. The native plugin does not invoke it, install a crontab or update itself. Native enablement never changes hook approvals, never restarts the gateway and never puts the API key on a command line: the plugin reads the key with `get_secret` and passes it in the CLI's environment. The bundled skill never asks for credentials in chat; it directs users to `hermes plugins config revenium` or a local installer prompt.

### Verification

From a checkout of the pinned Revenium commit, set `CATALOG_ENTRY` to the absolute path of the proposed `plugin-catalog/revenium.yaml`. Use a disposable home and a fresh Hermes profile with Bash, Python 3, `sqlite3` and the Revenium CLI on `PATH`.

```bash
: "${HERMES_HOME:?Set HERMES_HOME to a fresh disposable profile}"
mkdir -p "$HERMES_HOME/plugins/revenium"
git archive HEAD:skills/revenium | tar -x -C "$HERMES_HOME/plugins/revenium"
hermes plugins validate "$HERMES_HOME/plugins/revenium" --json
hermes plugins validate "$HERMES_HOME/plugins/revenium" --install-deps --catalog-entry "$CATALOG_ENTRY" --json
hermes plugins enable revenium
hermes revenium status --json
```

On Hermes 1.0.7, both validations passed 15 checks with no warnings. Status returned `ready: false` (expected exit code 1), all six permissions off, no missing tools and the plugin default endpoint. The Marketplace and consent suites passed 151 tests on Python 3.12. This verifies loading from the pinned directory, not public catalog discovery or live reporting.

---

## Maintainer checklist (exclude from the upstream PR)

- [Catalog rules reviewed](https://github.com/NousResearch/hermes-agent/blob/6030806d3896835294d4af8f54e28b274cc29bf6/plugin-catalog/README.md). Copy only `revenium.yaml` to `plugin-catalog/revenium.yaml` in `NousResearch/hermes-agent`. Use the title and description above.
- Recheck rule 3: the pinned subdir must hold no installer (`tests/test_catalog_tree_excludes_installers.py`) and `references/bootstrap.sh` must only hand off to one that is present. Recheck rule 12 for bundled scripts invoked by approved native hooks.
- If packaged files change, repin both files to the published commit and repeat validation. Once the entry is available, test `hermes plugins install revenium --no-enable` in a new profile before claiming public installation works.
