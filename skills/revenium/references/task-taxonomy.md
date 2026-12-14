# Task Taxonomy

## What this is

The agent stores its task labels in `${TAXONOMY_FILE}` (declared in `common.sh`,
default `~/.hermes/state/revenium/task-taxonomy.json`). Both installers copy
`skills/revenium/task-taxonomy.json` to `${TAXONOMY_FILE}` only if the file is missing.
A repo clone uses the root `install.sh`. The tap uses `scripts/install.sh`
(`hermes skills install` → `references/bootstrap.sh`). Before quick task 260817-l6o,
only the root script seeded the file, so tap installs started with an empty vocabulary.
The agent adds labels to `${TAXONOMY_FILE}` using the atomic write below.

Before classifying a substantive turn, the classifier reads `${TAXONOMY_FILE}` as a
recency-ordered reference list. The classifier mints a specific descriptive label by default;
existing labels are reused only when they describe the SAME specific work (per the 2026-05-14
prompt rewrite, quick task 260514-nfb).

## Schema

The taxonomy file is a JSON object with a single top-level key, `labels`. Its value is an object
mapping label names to per-label descriptors. Each descriptor has exactly two keys:

- `description`: a short string (at most 25 words) describing when to use this label
- `examples`: an array of exactly two short example phrases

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

Labels are lowercase, snake_case strings. The following rules apply to every label key, whether
seeded or minted:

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

The following trivial labels are rejected by the cron pipeline. The agent must never use them
as a `task_type` value, even if the session turn resembles an acknowledgment or greeting:

- `ack`
- `acknowledgment`
- `greeting`
- `confirmation`
- `hello`
- `thanks`

The blocklist is a closed set for v1. Adding entries requires a release.

## Mint policy

Before each substantive turn, the classifier reads `${TAXONOMY_FILE}` and mints a label
that describes the work in 2-4 words joined by underscores. The prompt omits examples
because the classifier copied them onto unrelated work in 20% of classifications.
Removing them also produced more specific labels (quick task 260815-r39). Reuse a label
only for the same specific work. "Close enough" reuse fragmented the taxonomy
(quick task 260514-nfb).

When uncertain whether to mint or reuse, mint a new specific label rather than using
a catch-all. Catch-alls to avoid when a more specific label fits: `generation`, `analysis`,
`review`, `task`.

Do not add these four labels back to the seed. The 2026-05-12 seed assumed a closed
set ("pick the best-fitting label"). The 2026-05-14 prompt switched to minting first,
but the original seed still offered the catch-alls the prompt told the classifier to avoid.

Minting process: choose a snake_case name matching the regex above; the classifier plugin
persists the new entry to `${TAXONOMY_FILE}` automatically via the atomic write pattern below
before the marker is written.

## Atomic write pattern

For taxonomy updates, write a temporary file and use `os.rename` with `fcntl.flock`.
On POSIX, `os.rename` replaces the file atomically. Readers see either the old file
or the new one, never a partial write.

The temp file must be created in the same directory as the target taxonomy file. `os.rename` is
only atomic when source and destination are on the same filesystem. Never write the temp file
to `/tmp` or another directory that may be on a different filesystem.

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

The `fcntl.flock(LOCK_EX)` call is advisory. It prevents two concurrent agent processes from
both attempting to mint the same label at the same moment. A non-cooperating reader (such as
the cron pipeline) is not blocked by this lock; the reader sees a consistent file state
because `os.rename` provides the atomicity.

## Label catalog

### research

Use `research` when the turn's primary activity is information gathering: reading documentation,
exploring the codebase to understand how something works or searching the web to learn before
taking action. The turn primarily returns knowledge rather than an artifact.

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

Use `planning` when the turn produces a plan, roadmap, design document or task breakdown. The
output is a structured description of future work, not the work itself.

Examples: "break this into subtasks", "design the schema for X"

For runnable code or configuration, mint a label for what you built. For a correctness
review of an existing plan or design, name the artifact (e.g. `migration_plan_review`).

### debugging

Use `debugging` when the turn reproduces a defect or unexpected behavior, identifies
the cause and fixes it.

Examples: "this test fails intermittently", "fix this error"

If the turn identifies the cause without fixing it, mint a specific label for
the diagnosis (e.g. `race_condition_diagnosis`). If the turn produces a new feature rather than
correcting a defect, mint a specific label naming the feature.
