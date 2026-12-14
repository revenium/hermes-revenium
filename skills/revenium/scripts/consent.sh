#!/usr/bin/env bash
set -euo pipefail
# consent.sh — show or record what this install may collect, send and enforce.
#
#   consent.sh status
#   consent.sh set --grant <list> [--deny <list>] [--force-installer]
#   consent.sh ensure [--grant <list>] [--deny <list>] [--no-prompt] [--force-installer]
#
# <list> is comma-separated capability names or "all". The names are
# collectUsage, classifyTasks, reportToRevenium, attributeSubscribers,
# enforceBudgets and estimateJobValue. `ensure` exits 0 when every capability has an answer,
# asks on a terminal, and otherwise exits 3 without writing anything. The
# installers call it before they replace any script.
#
# While the revenium plugin manages consent (source "plugin"), set and ensure
# refuse with exit 4. --force-installer hands consent back to this script.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFER_STATE_DIRS=true
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common.sh"

ensure_path

usage() {
  sed -n '3,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

command_name="${1:-status}"
shift || true

grant_list=""
deny_list=""
no_prompt=false
force_installer=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --grant) grant_list="${2:-}"; shift 2 ;;
    --deny) deny_list="${2:-}"; shift 2 ;;
    --no-prompt) no_prompt=true; shift ;;
    --force-installer) force_installer=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "consent.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "${command_name}" in
  status|set|ensure) ;;
  -h|--help|help) usage; exit 0 ;;
  *) echo "consent.sh: unknown command: ${command_name}" >&2; usage >&2; exit 2 ;;
esac

interactive=false
if [[ "${command_name}" == "ensure" && "${no_prompt}" == "false" && -t 0 && -t 1 ]]; then
  interactive=true
fi

CONSENT_FILE="${CONSENT_FILE}" COMMAND="${command_name}" GRANT="${grant_list}" DENY="${deny_list}" \
  CAPABILITIES="${CONSENT_CAPABILITIES}" INTERACTIVE="${interactive}" \
  FORCE_INSTALLER="${force_installer}" python3 - <<'PY'
import json
import os
import sys
import tempfile
import time

CAPABILITIES = os.environ["CAPABILITIES"].split()
DESCRIPTIONS = {
    "collectUsage": "Record per-call token counts and tool names, durations and errors in local files.",
    "classifyTasks": "Send session excerpts (up to about 6,000 characters) to your configured model "
                     "provider to name the task and job. Your provider charges for these calls.",
    "reportToRevenium": "Send token counts, models, session titles, task labels, job names, failure "
                        "reasons, tool names and errors and the agent name to Revenium with the revenium CLI.",
    "attributeSubscribers": "Also send who prompted Hermes (a Slack member ID, an email address or a webhook "
                            "name) with each usage record. Email addresses are sent in plaintext unless "
                            "subscriberEmailMode is obfuscated.",
    "enforceBudgets": "Poll your Revenium budget rules each minute and block tool calls while a rule is halted.",
    "estimateJobValue": "Experimental. Ask a model to estimate the value of successful jobs. Also needs "
                        "llmOutcomeEvaluation.enabled in config.json.",
}
path = os.environ["CONSENT_FILE"]


def load():
    try:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        return record if isinstance(record, dict) else {}
    except Exception:
        return {}


def parse(raw, flag):
    names = [n.strip() for n in raw.split(",") if n.strip()]
    if names == ["all"]:
        return list(CAPABILITIES)
    unknown = [n for n in names if n not in CAPABILITIES]
    if unknown:
        sys.stderr.write(f"consent.sh: {flag} has unknown capability: {', '.join(unknown)}\n"
                         f"  expected: {', '.join(CAPABILITIES)} or all\n")
        sys.exit(2)
    return names


def write(record):
    record["schemaVersion"] = 1
    record["source"] = "installer"
    record["updatedAt"] = int(time.time())
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".consent.", dir=directory)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def show(record):
    print(f"Consent record: {path}")
    if not record:
        print("  No consent recorded. Nothing is collected, sent or enforced.")
    for name in CAPABILITIES:
        value = record.get(name)
        state = "granted" if value is True else ("denied" if value is False else "not answered (off)")
        print(f"  {name:<17} {state}")
    if record.get("source"):
        print(f"  source: {record['source']}")


def ask(name, terminal):
    print(f"\n{name}: {DESCRIPTIONS[name]}")
    while True:
        print("  Allow? [y/n] ", end="", flush=True)
        line = terminal.readline()
        if not line:
            return None
        answer = line.strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


command = os.environ["COMMAND"]
record = load()
denied = parse(os.environ["DENY"], "--deny")
granted = parse(os.environ["GRANT"], "--grant")
if os.environ["GRANT"].strip() == "all":
    granted = [n for n in granted if n not in denied]
overlap = set(granted) & set(denied)
if overlap:
    sys.stderr.write(f"consent.sh: both granted and denied: {', '.join(sorted(overlap))}\n")
    sys.exit(2)

if command == "status":
    show(record)
    sys.exit(0)

forced = os.environ["FORCE_INSTALLER"] == "true"
if record.get("source") == "plugin" and not forced:
    sys.stderr.write(
        "The revenium plugin manages consent for this profile, so nothing was changed.\n"
        "Change it with `hermes plugins config revenium`, or hand it back to the installer\n"
        "with --force-installer.\n")
    sys.exit(4)

updated = dict(record)
for name in granted:
    updated[name] = True
for name in denied:
    updated[name] = False

if command == "set":
    if not granted and not denied:
        sys.stderr.write("consent.sh set: pass --grant and/or --deny\n")
        sys.exit(2)
    write(updated)
    show(updated)
    sys.exit(0)

missing = [n for n in CAPABILITIES if not isinstance(updated.get(n), bool)]
if missing and os.environ["INTERACTIVE"] == "true":
    print("Revenium needs your answer before it collects, sends or enforces anything.")
    with open("/dev/tty", encoding="utf-8") as terminal:
        for name in missing:
            answer = ask(name, terminal)
            if answer is None:
                break
            updated[name] = answer
    missing = [n for n in CAPABILITIES if not isinstance(updated.get(n), bool)]
if missing:
    sys.stderr.write(
        "Revenium consent is not recorded for: " + ", ".join(missing) + ".\n"
        "Nothing was changed. Run the installer in a terminal to answer, or pass\n"
        "  --grant <list> and --deny <list>   (names or all)\n"
        "for example: --grant all --deny estimateJobValue\n")
    sys.exit(3)
if updated != record or forced:
    write(updated)
show(updated)
PY
