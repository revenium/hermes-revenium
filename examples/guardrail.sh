#!/usr/bin/env bash
# Run the real pre-tool hook against two local snapshots. No Hermes setup required.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export HOME="$work" HERMES_HOME="$work/.hermes"
export REVENIUM_STATE_DIR="$HERMES_HOME/state/revenium"
mkdir -p "$REVENIUM_STATE_DIR"
unset REVENIUM_GUARDRAIL_STATUS_FILE REVENIUM_MARKERS_DIR REVENIUM_CONSENT_FILE
printf '%s\n' '{"enforceBudgets": true, "schemaVersion": 1, "source": "installer"}' > "$REVENIUM_STATE_DIR/consent.json"
for halted in false true; do
  if [[ "$halted" == false ]]; then
    printf '%s\n' '{"halted":false}' > "$REVENIUM_STATE_DIR/guardrail-status.json"
  else
    printf '{"halted":true,"haltedRule":{"name":"Monthly budget","metricType":"TOTAL_COST","windowType":"MONTHLY","currentValue":51,"hardLimit":50}}\n' > "$REVENIUM_STATE_DIR/guardrail-status.json"
  fi
  printf 'halted=%s  ' "$halted"
  printf '%s\n' '{"tool_name":"terminal"}' | bash "$root/skills/revenium/scripts/pre_tool_call.sh" | python3 -c '
import json, sys
response = json.load(sys.stdin)
expected = sys.argv[1] == "true"
if expected:
    if response.get("action") != "block" or "Monthly budget" not in response.get("message", ""):
        sys.exit("Expected a budget block")
elif response != {}:
    sys.exit("Expected an empty response")
print(json.dumps({key: response[key] for key in ("action",) if key in response}))
' "$halted"
done
