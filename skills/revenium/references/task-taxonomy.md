# Task Taxonomy

## What this is

`common.sh` sets `${TAXONOMY_FILE}` to `~/.hermes/state/revenium/task-taxonomy.json` by default. Both the repository installer (`install.sh`) and the installer a clone install bundles (`scripts/install.sh`, which `references/bootstrap.sh` hands off to) copy `skills/revenium/task-taxonomy.json` only if the live file is missing.

The classifier reads recent labels first. Reuse a label only for the same specific work.

## Schema

The `labels` object maps each name to its description and examples. Use these fields for curated entries:

- `description`: describe when to use the label in at most 25 words.
- `examples`: supply two short phrases.

The live file can also contain `last_seen_at`. The plugin starts new labels with `description: null` and an empty `examples` array.

```json
{
  "labels": {
    "research": {
      "description": "Reading docs, exploring the codebase, or searching the web to learn before acting",
      "examples": [
        "find all usages of X",
        "what does this API return"
      ]
    }
  }
}
```

## Label normalization rules

Use lowercase snake_case for seed and runtime labels:

- All characters must be lowercase ASCII letters, digits or underscores.
- The label must start with a lowercase letter.
- Use 2 to 48 characters.
- The label must match the regular expression:

```text
^[a-z][a-z0-9_]{1,47}$
```

Hyphens, spaces, uppercase letters and non-ASCII characters are not permitted. When minting a
new label, normalize the candidate name by converting hyphens and spaces to underscores and
lowercasing all characters before applying the regex check.

## Blocklist

Never use these labels as `task_type`, even for an acknowledgment or greeting:

- `ack`
- `acknowledgment`
- `greeting`
- `confirmation`
- `hello`
- `thanks`

The blocklist is a closed set for v1. Adding entries requires a release.

## Mint policy

Describe the work in two to four words joined by underscores. The prompt omits examples because the classifier copied example labels onto unrelated work in 20% of classifications in the original review (quick task 260815-r39).

"Close enough" is not a match. If in doubt, create a specific label. Avoid `generation`, `analysis`, `review` and `task` when you can name the work.

Do not restore these four labels to the seed. They date to the closed set ("pick the best-fitting label") that the May 14, 2026 prompt replaced.

After writing the marker pair, the plugin tries to add the label or update `last_seen_at`. It never adds `unclassified`. Lock contention or an I/O error can leave a marker without a taxonomy update.

## Atomic write pattern

On POSIX, readers see the old or new file when you replace it atomically. Use `fcntl.flock` to coordinate writers.

Create the temporary file in the target directory. Never use `/tmp` or another filesystem. This `os.rename` example illustrates replacement for a single writer:

```python
import fcntl, json, os, tempfile

def mint_label(taxonomy_path, name, description, examples):
    """Add a new label to the taxonomy using the atomic write pattern."""
    import re
    name = re.sub(r'[^a-z0-9_]', '', re.sub(r'[-\s]+', '_', name.lower()))
    if not re.match(r'^[a-z][a-z0-9_]{1,47}$', name):
        return None  # reject malformed label
    with open(taxonomy_path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        data = json.load(f)
        if name in data.get("labels", {}):
            return name  # idempotent: already exists
        data.setdefault("labels", {})[name] = {
            "description": description,
            "examples": examples,
        }
        d = os.path.dirname(taxonomy_path)
        with tempfile.NamedTemporaryFile("w", dir=d, delete=False, suffix=".tmp") as tmp:
            json.dump(data, tmp, indent=2, ensure_ascii=True)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmpname = tmp.name
        os.rename(tmpname, taxonomy_path)  # atomic replace on POSIX same-filesystem
    return name
```

`fcntl.flock(LOCK_EX)` is advisory. A lock on the original file does not protect its replacement. For concurrent updates, follow the plugin: lock `${TAXONOMY_FILE}.lock` before reading, hold it through `os.replace` and skip the update if the nonblocking lock fails.

## Label catalog

### research

Use `research` to answer a question by reading documentation, tracing code or searching the web.

Examples: "find all usages of X", "what does this API return"

For diagnosis or profiling, mint a specific label (e.g.
`slow_query_profiling`) rather than reusing `research`.

### code_review

Use `code_review` when the turn evaluates a function, diff, module or architectural
decision for correctness, style or architectural fit.

Examples: "review this function", "check this diff for bugs"

For a design document, runbook or prose review, name the artifact in the label
(e.g. `runbook_review`, `adr_review`) instead of using `code_review`.

### refactor

Use `refactor` when the turn restructures existing code without changing its observable behavior.

Examples: "extract this into a helper", "rename these variables"

Bug fixes and new features change behavior. For a new artifact, mint a label that names
what you built (e.g. `webhook_handler_impl`).

### planning

Use `planning` for a plan, roadmap, design document or task breakdown.

Examples: "break this into subtasks", "design the schema for X"

For runnable code or configuration, mint a label for what you built. For a correctness
review of an existing plan or design, name the artifact (e.g. `migration_plan_review`).

### debugging

Use `debugging` when the turn reproduces a defect or unexpected behavior, identifies
the cause and fixes it.

Examples: "this test fails intermittently", "fix this error"

If you identify the cause without fixing it, name the diagnosis (e.g. `race_condition_diagnosis`). For a new feature, name the feature.
