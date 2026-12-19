# Hermes plugin interface

[← Documentation index](README.md)

This probe tested the Hermes hook API, not the installation requirements for the
native `revenium` plugin. That plugin requires Hermes 0.21.5 or later.

Hermes v0.20.1 (2026.8.13) rendered a prompt section once per session but emitted
`post_api_request` for each main-loop API call. That distinction determines where
we check halt state and which payload `api_event_spool.py` parses.

The 2026-08-13 probe used a local OpenAI-compatible mock without production data or
model spend. The gateway correction dates to 2026-08-15. Check your Hermes version
before using these findings. The v0.20.0 installation we checked lacked these APIs.

## Verdict summary

| ID | Finding | Status |
|---|---|---|
| E1 | Hermes rendered the prompt section once per session. | Check halt state in `pre_llm_call`. |
| E2 | `post_api_request` includes usage and an `api_request_id` for each main-loop call. | The v1.5 event reporter uses that ID to skip duplicates. |
| E3 | Cron and `ctx.state` preserved each other's writes under `fcntl`. | Computing the path depends on a private namespace algorithm. |
| E4 | The dispatcher blocked on `exit 2` and on a crash with `fail_closed: true`. | The default allowed the call after a crash. |

---

## E1 — Prompt sections cannot carry live halt state

`ctx.register_system_prompt_section(id, content, *, position="after_memory", max_chars=4000)`
accepts a callable receiving a session-info mapping (`cwd`, `model`, `platform`,
`profile_name`, `provider`, `session_id`).

In a single session and process, the section callable read
`guardrail-status.json` at render time. A `post_llm_call` hook flipped `halted` to
`true` mid-session. The mock returned a tool call on the first main-loop turn,
forcing a second main-loop LLM call within the same session.

| Event | Observed |
|---|---|
| `section_render` | fired exactly once (`call_no=1`) |
| halt flipped to `true` | after render, before turn 2 |
| Main-loop call 1 system prompt | `halted=False` |
| Main-loop call 2 system prompt (same session) | `halted=False` (stale) |

Hermes reused the section byte-for-byte after compression and on resume in a
fresh process. That works for a standing instruction. It also means the second
call saw `halted=False` after the file had changed.

Keep `pre_llm_call` for live halt checks. Moving the `SKILL.md` backstop into a
prompt section could keep the instruction in context but would miss a halt during
a long run. See `skills/revenium/references/halt-survivability.md` for the manual
context-dilution test.

Only the main loop received the section. The title generation call did not.

## E2 — `post_api_request` is a complete real-time metering event

The CLI and cron probes exercised the same hooks:

| Caller | Result |
|---|---|
| CLI query (`-z`) | `on_session_start`, `pre`/`post_llm_call`, `pre`/`post_tool_call`, `pre`/`post_api_request`, `on_session_end` all fire |
| Cron (`hermes cron run`) | Same hooks as the CLI, including `on_session_end`. Session IDs follow `cron_<job>_<ts>` |
| Gateway | verified separately in the v1.5 shadow run |

`pre`/`post_llm_call` fire once per turn; `pre`/`post_api_request` fire once
per API call (2 calls in the tool-call session). Metering depends on that distinction.

The probe captured this `post_api_request` payload. Placeholders preserve the
format of the original identifiers:

```json
{
  "usage": {"input_tokens":100,"output_tokens":5,"cache_read_tokens":0,
            "cache_write_tokens":0,"reasoning_tokens":0,"request_count":1,
            "prompt_tokens":100,"total_tokens":105},
  "model": "mock-model", "response_model": "mock-model",
  "provider": "custom", "base_url": "http://127.0.0.1:8099/v1",
  "session_id": "<session>",
  "task_id":    "<uuid>",
  "turn_id":    "<session>:<task>:<turn>",
  "api_request_id": "<session>:<task>:<turn>:api:<n>",
  "api_mode": "chat_completions", "api_call_count": 1,
  "telemetry_schema_version": "hermes.observer.v1",
  "platform": "cli"
}
```

Each event already contains the call's usage, including cache and reasoning tokens.
The reporter can deduplicate on `api_request_id` (`<session>:<task>:<turn>:api:<n>`)
without scaling session deltas or constructing a `HERMES:<sid>:<total_tokens>` key.

`response_model` identifies the model that served the call after any fallback.
Reading only `sessions.model` in `hermes-report.sh` can miss that change. The hook
also supplies `provider` and `base_url`. The event reporter still has to infer the
model provider when `provider` names a router. `platform` identifies the caller
(`cli`, `cron` or the channel name for `gateway` traffic) and
`telemetry_schema_version` identifies the payload version.

Hermes bundles `plugins/observability/langfuse`, which registers these hooks:

```
pre_api_request → post_api_request (usage) → api_request_error
pre_llm_call / post_llm_call / pre_tool_call / post_tool_call
on_session_finalize → handler
on_session_end     → SAME handler          # both events, one handler
subagent_start / subagent_stop
```

Keep both `on_session_end` and `on_session_finalize`. Langfuse routes both to one
handler. The Revenium classifier uses separate handlers for shutdown and session
end so either event can trigger classification. Don't "simplify" the pair by dropping either hook.

On gateway turns, `response` can be a sanitized dict without a `.usage` attribute.
Langfuse documents why checking only `getattr(response, "usage")` silently loses
usage and cost. Read the `usage` summary dict instead.

The original probe lacked messaging credentials. The v1.5 shadow run later
confirmed that `post_api_request` fired in a continuously open gateway conversation.
The profile's gateway configuration confirmed the source and per-call usage matched
`state.db` during the observation window. `platform` held the channel name, so a
match on `"gateway"` would have missed it. See [Event metering](../reference/event-metering.md).

## E3 — `ctx.state` and an out-of-process cron can safely share state

`ctx.state` resolves to a profile-scoped
`~/.hermes/plugin-data/agent-plugin-<slug>-<sha256(plugin_id)[:8]>/state.json`
with a 10 MiB quota.

Cross-process locking is explicit and documented in `hermes_cli/plugins.py`
(`_locked_plugin_state`): an `fcntl` lock on a sibling `.state.json.lock` file
(msvcrt on Windows), plus a thread lock, with atomic `os.replace`.

A standalone script derived the namespace and performed a read-modify-write under
the same `fcntl` lock. A session then called `ctx.state.set()` in process.

| Step | Result |
|---|---|
| Derived namespace independently | exact match |
| Out-of-process read-modify-write under `fcntl` | succeeded; in-process marker preserved |
| In-process `set()` afterwards | Preserved the standalone script's changes |

Cron could share `ctx.state` if it derived the same namespace, locked
`.state.json.lock` with `fcntl` and wrote atomically. But `_portable_skill_namespace`
is private. Hermes' plugin compatibility tests don't cover its digest algorithm.
Pin and test that dependency or keep using `~/.hermes/state/revenium/`.

## E4 — `exit 2` and `fail_closed` both work

One `hermes hooks test pre_tool_call` run exercised three hooks:

| Hook | Exit | Config | Dispatcher verdict |
|---|---|---|---|
| exit-2 | 2 | default | BLOCK: `{"action":"block","message":"…"}`, stderr used verbatim |
| crash | 7 + garbage stdout | `fail_closed: true` | BLOCK: "failed closed: unparseable stdout" |
| crash-open | 9 + garbage stdout | default | fails open: contributed nothing to the dispatcher |

`pre_tool_call.sh` could replace its block JSON with `exit 2` and a message on
stderr. First verify that stderr reproduces the halt response byte-for-byte. See
"Modifying the halt response string" in `CLAUDE.md`.

Changing to `fail_closed: true` requires a policy decision. The skill deliberately
fails open when `guardrail-status.json` is missing. Blocking work on hook errors
would strengthen enforcement at the cost of availability, including on hosts
where nobody installed cron.

## Dead ends — do not chase

- `PluginContext` has no `ctx.cron`. The upstream tracker mentioned it but the
  shipping PR says "Excludes cron". `ctx.spawn_task` runs only while Hermes runs.
  The native `revenium` plugin uses a daemon thread with the same lifetime
  constraint. The skill installer uses the system crontab so reporting can
  continue after Hermes exits.
- Hermes capability grants in this probe covered LLM and tool overrides (`tools.override`, `llm.provider_override`,
  `llm.model_override`, `llm.agent_id_override`, `llm.profile_override`,
  `llm.task_override`). None covered the filesystem, subprocess or `os.environ`
  access that triggered the DANGEROUS verdict. These grants are separate
  from Revenium's recording and reporting permissions. Enabling the probe non-interactively left
  the capability ungranted as documented.

## Corrections

The 2026-08-13 note incorrectly attributed the missing gateway `on_session_end`
event to a fresh v0.20.1 `session_reset` default of `none`. The root configuration
set it to `both`. The missing event was real. Registering `on_session_finalize`
alongside a guarded `post_llm_call` addressed it in a live run on 2026-07-29.

Don't force a reset to trigger classification. Users would lose conversation
context. `tests/test_phase29_no_session_reset_change.py` rejects even a read of
`session_reset` in shipped code.

Before 2026-08-19 (PR #62), the test also rejected the literal key in prose.
This guide called it "session-reset policy" and two docstrings in
`revenium-classifier/__init__.py` named a nonexistent key. Searching for the
actual setting missed the explanation. The test now skips comments, Python
docstrings and prose files (`.md`, `.txt`).

## Auxiliary calls are not covered

The probe served two chat-completions calls, one for the main loop and one for
title generation. Only the main loop emitted `post_api_request`.

The event spool still excludes auxiliary calls. At the time of the probe neither
reporter metered them. `hermes-report.sh` now reads `session_model_usage` in a
separate pass, even when the event reporter handles main-loop completions.

## Verified against

The probe ran on a dedicated Hermes v0.20.1 test VM on 2026-08-13. We corrected
the gateway finding on 2026-08-15.
`VALID_HOOKS` listed 37 hooks. `PluginContext` exposed `register_system_prompt_section`, `state`, `get_config`/`set_config`,
`spawn_task`, `subagent_lifecycle`, `platform_actions`, `emit`/`subscribe` and
`on_unload`.

The examples omit host addresses, probe paths, service unit names and session IDs
but preserve the identifier formats the reporter parses.
