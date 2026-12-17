# Task Classification — Operational Detail

Follow `## FINAL ACTION — TASK CLASSIFICATION` in `SKILL.md` for manual markers. These turn rules differ from the plugin's automatic session classification. Check `classifyTasks` consent first. The snippet writes directly to disk and cannot check consent for you.

## Trigger (binary — no judgment calls)

You must classify the turn if any of these conditions apply:
- You called a tool other than `read_file`. This includes `terminal`, `execute_code`, `write_file`, `patch`, `browser_*`, `memory`, `delegate_task`, `search_files`, `process` and `vision_analyze`.
- You wrote more than 200 words of new content.
- The question required multiple reasoning steps.

Skip the marker only for a trivial reply of at most two sentences with no tool calls.

Classify borderline turns.

## Required action sequence

Before responding on a turn that requires classification, run the snippet in `execute_code`. Confirm that it prints `markers written: <path>`. Do not defer the write to the next turn.

Read `~/.hermes/state/revenium/task-taxonomy.json`. Reuse the closest `task_type` that describes the same work. If none fits, create a snake_case label matching `^[a-z][a-z0-9_]{1,47}$`. Use `code_review`, for example, rather than introducing `code-review`.

Never use these labels as `task_type`:

- `ack`
- `acknowledgment`
- `greeting`
- `confirmation`
- `hello`
- `thanks`

For the full schema, normalization rules and the atomic mint pattern, see `references/task-taxonomy.md`. The seed file is at `skills/revenium/task-taxonomy.json`; the live mutable copy is at `~/.hermes/state/revenium/task-taxonomy.json`.

Replace `"code_review"` with your label. Make both calls in the same `execute_code` invocation. Each substantive turn requires a record with `operation_type="GUARDRAIL"` for classification followed by one with `operation_type="CHAT"` for the work.

This example assumes a single active root session in the default home. Verify the session ID before writing. The newest transcript may belong to another session and a `pseudo-` ID cannot link spend to the real one. For a named profile, use its home for both paths. For a subagent, keep its own `sid` and marker file but include the root's `trace_id` and `agentic_job_id` on both records as `SKILL.md` requires. The plugin resolves those IDs automatically when the root job exists.

```python
import fcntl, json, os, secrets, time

# Resolve the active Hermes session id. Hermes writes each session transcript
# as ~/.hermes/sessions/session_<id>.json; the newest non-cron one is the
# active session. execute_code receives no HERMES_SESSION_ID env var and the
# legacy *.jsonl files are stale — both are deliberately ignored.
session_id = ""
sessions_dir = os.path.expanduser("~/.hermes/sessions")
try:
    candidates = [
        f for f in os.listdir(sessions_dir)
        if f.startswith("session_") and f.endswith(".json")
        and not f.startswith("session_cron_")
    ]
    if candidates:
        newest = max(
            candidates,
            key=lambda f: os.path.getmtime(os.path.join(sessions_dir, f)),
        )
        session_id = newest[len("session_"):-len(".json")]
except OSError:
    pass
if not session_id:
    session_id = f"pseudo-{int(time.time())}"

markers_dir = os.path.expanduser("~/.hermes/state/revenium/markers")
os.makedirs(markers_dir, mode=0o700, exist_ok=True)
marker_path = os.path.join(markers_dir, f"{session_id}.jsonl")

def muid():
    # 13-char millisecond hex timestamp prefix (sortable) + 20-char random hex suffix
    # = 33 chars total, collision-safe on a single machine, no pip dependency (MARK-03)
    return f"{int(time.time_ns() // 1_000_000):013x}" + secrets.token_hex(10)

def write_marker(task_type, operation_type):
    record = {"muid": muid(), "ts": time.time(), "sid": session_id,
              "task_type": task_type, "operation_type": operation_type}
    line = json.dumps(record, separators=(",", ":"), ensure_ascii=True) + "\n"
    with open(marker_path, "ab", buffering=0) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(line.encode("utf-8"))

# REPLACE "code_review" with your Step 1 label.
write_marker("code_review", "GUARDRAIL")  # classification span
write_marker("code_review", "CHAT")       # work span
print(f"markers written: {marker_path}")
```

## Self-check before yielding

Check the triggers again before you respond:

1. Did you call a tool other than `read_file`, write more than 200 new words or answer a multi-step question?
2. If so, did you run both `write_marker` calls in `execute_code`? Write any missing markers now.

## Examples

For a code review, you called `read_file` twice and `terminal` once for grep. You wrote 12 sentences of feedback. Using `terminal` triggers classification regardless of response length. Call `write_marker("code_review", "GUARDRAIL")` then `write_marker("code_review", "CHAT")`.

The user asked "what is 2+2?" You answered "4." without tools. Skip the markers.

You explained POSIX O_APPEND atomicity in five paragraphs covering the kernel guarantee, macOS vs Linux behavior and when to use flock. Even without tools, the response exceeded 200 words. Call `write_marker("posix_append_atomicity_explainer", "GUARDRAIL")` then `write_marker("posix_append_atomicity_explainer", "CHAT")`.

The user said "good morning, can you confirm you're ready?" You replied "Good morning, ready when you are." over two lines without tools. Skip the markers.

Markers for greetings add noise to the taxonomy. Missing markers can leave substantive work unattributed.
