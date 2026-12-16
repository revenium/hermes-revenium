# Migrating to Root-Inherited Agent Attribution (v1.4)

In v1.4, `skills/revenium/scripts/hermes-report.sh` resolves `--agent` through the
root session for subagents without markers. The reported agent name stays the same
on current installs. Three new flags let you group completions by squad.

## The AGENT dimension: nothing changes

Before v1.4, a subagent with no marker file took `--agent` directly from
`REVENIUM_AGENT_NAME`. It now inherits the dispatching session's root agent name.
The reporter resolves `root_agent_name` once per session for both `--agent` and the
squad flags.

Neither `_write_marker_pair` nor `_write_job_marker` writes an `agent` field.
Without that field the root lookup always falls back to `REVENIUM_AGENT_NAME`.

You do not need to migrate saved Revenium views keyed on AGENT. Existing `AGENT:IS:`
guardrail filters (see `scripts/common.sh:26`) match the same sessions.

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
across profiles to group those agents together (quick-260814-okp). Leave it unset to
keep the existing fallback order. See `skills/revenium/references/setup.md` → Squad
grouping across the fleet.

`--squad-role` describes where a session sits in the dispatch tree. The reporter can
determine that without markers. It does not infer functions such as `planner`,
`executor` or `reviewer`.

The `revenium` CLI advertises support starting in v1.3.0. The reporter omits all
three flags on older versions.

## Hook registration: three triggers, one wider source set

As of v1.4, the `revenium-classifier` plugin registers three hooks
(`__init__.py:308-310`, mirrored in `plugin.yaml:4-7`):

- `on_session_end`: the pre-existing hook, unchanged.
- `on_session_finalize`: new in v1.4, the session-boundary trigger.
- `post_llm_call`: new in v1.4, the per-turn trigger.

If your data-handling policy limits which conversations can reach the auxiliary
classifier LLM, review interactive gateway sessions before upgrading. Previously
only `on_session_end` fired. In practice the classifier saw scheduled `cron_*`
conversations but no interactive gateway content.

The destination and type of content stay the same. Both kinds of session now use
`_read_session_messages` (`classifier.py:1079`) and `_read_session_transcript`
(`classifier.py:1106`).

The classifier runs at most once per session. All three triggers call
`run_classification_async` (`classifier.py:1063`), which checks
`_session_already_classified` (`classifier.py:648-677`). Once a session has a
classification, later turns do not trigger another classification inference.

## Where to look if you build on this

- `tests/test_phase29_agent_inheritance.py` checks the "no observable change" claim.
  If it fails, revisit the AGENT guidance above.
- `scripts/common.sh:26` documents `REVENIUM_AGENT_NAME` and the
  `--filter AGENT:IS:${REVENIUM_AGENT_NAME}` guardrail convention this release
  does not disturb.
- Saved views and guardrail filters on `--squad-role` need only two values in this
  release: `root` and `subagent`.
