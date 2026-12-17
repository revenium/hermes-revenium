# Migrating to Root-Inherited Agent Attribution (v1.4)

In v1.4, `skills/revenium/scripts/hermes-report.sh` began resolving `--agent` through the root session for subagents without markers. Existing views still group the same spend by agent. Three CLI flags also let you group completions by squad.

## The AGENT dimension: nothing changes

Before v1.4, a subagent with no marker file took `--agent` directly from
`REVENIUM_AGENT_NAME`. It now inherits the dispatching session's root agent name.
The reporter resolves `root_agent_name` once per session for both `--agent` and the
squad flags.

Neither `_write_marker_pair` nor `_write_job_marker` writes an `agent` field.
Without that field the root lookup always falls back to `REVENIUM_AGENT_NAME`.

Keep your saved Revenium views and `AGENT:IS:` guardrail filters. They match the same sessions.

If either `_write_marker_pair` or `_write_job_marker` in `classifier.py` starts
writing an `"agent"` key, subagents may report different values. Revisit this guide
if the byte comparison in `tests/test_phase29_agent_inheritance.py` fails. It checks
captured argv against a golden fixture for a markerless completion whose `--agent`
matches `REVENIUM_AGENT_NAME`.

## Squad grouping: three new fields do appear

With a compatible `revenium` CLI, every metered completion carries these flags, even
without a marker:

| Flag | Value |
|------|-------|
| `--squad-id` | The root session's ID, shared by all its subagents. |
| `--squad-name` | The first nonempty value from `REVENIUM_SQUAD_NAME`, the root marker's agent name or `REVENIUM_AGENT_NAME`. The reporter never sends an empty name. |
| `--squad-role` | `root` for the root session and `subagent` for every session it dispatches. |

Revenium groups squads by name. If every profile has its own `Hermes-<profile>`
agent name, the default gives you one squad per agent. Set `REVENIUM_SQUAD_NAME`
across profiles to group those agents together. Leave it unset to keep the fallback order. See *Squad grouping across the fleet* in `skills/revenium/references/setup.md`.

`--squad-role` describes where a session sits in the dispatch tree. The reporter can
determine that without markers. It does not infer functions such as `planner`,
`executor` or `reviewer`.

The `revenium` CLI advertises support starting in v1.3.0. The reporter omits all
three flags on older versions.

## Hook registration: three triggers, one wider source set

In v1.4, `revenium-classifier` registered three classification hooks:

- `on_session_end` ran at session end in earlier releases.
- `on_session_finalize` added a check at the session boundary.
- `post_llm_call` added a check after a model call.

Earlier installs classified scheduled `cron_*` conversations but missed interactive gateway sessions. Review your data policy before granting `classifyTasks`. Both kinds of session can now send excerpts to your model provider through `_read_session_messages` and `_read_session_transcript`. The separate `post_api_request` hook records API usage when `collectUsage` is on.

`run_classification_async` checks `_session_already_classified` before requesting another task label. Job inference runs separately. Later turns can retry missing job inference or revisit a `CANCELLED` outcome even when the task already has a label.

## Where to look if you build on this

- `tests/test_phase29_agent_inheritance.py` checks the "no observable change" claim.
  If it fails, revisit the AGENT guidance above.
- `scripts/common.sh` defines `REVENIUM_AGENT_NAME`. Budget setup uses `--filter AGENT:IS:${REVENIUM_AGENT_NAME}` by default.
- Saved views and guardrail filters on `--squad-role` need only two values in this
  release: `root` and `subagent`.
