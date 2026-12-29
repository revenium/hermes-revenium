#!/usr/bin/env bash
# install.sh — repo-clone install entry point.
# Run after `git clone`: assembles the skill bundle from skills/revenium plus
# the legacy installers in installer/, copies it into ~/.hermes/skills/revenium/,
# then hands off to the bundled scripts/install.sh which wires up credentials,
# plugin, hooks, guardrail rules, cron and the gateway restart. All flags pass
# straight through. (If the skill is already on the host from a clone install,
# run scripts/install.sh directly.)
#
# The installers live outside skills/revenium because the plugin catalog
# installs that directory as is, and catalog installs must not carry code that
# approves hooks, restarts the gateway or writes CLI credentials.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.hermes/skills/revenium"

# ---------------------------------------------------------------------------
# Preflight: refuse to install a non-functional skill.
#
# The skill is useless without the `revenium` CLI (every cron tick shells out
# to `revenium meter completion`, `revenium guardrails enforcement-rules get`,
# etc.) and `sqlite3` (the cron reads token counts from ~/.hermes/state.db
# via sqlite3). `python3` is used for stdlib heredocs throughout the scripts.
#
# Without these, this script previously reported "Installed skill" and
# the operator only discovered the install was broken when nothing showed up
# in Revenium. Fail fast with actionable install instructions instead.
# ---------------------------------------------------------------------------
missing=()
command -v revenium >/dev/null 2>&1 || missing+=("revenium")
command -v sqlite3  >/dev/null 2>&1 || missing+=("sqlite3")
command -v python3  >/dev/null 2>&1 || missing+=("python3")

if (( ${#missing[@]} > 0 )); then
  echo "ERROR: Required dependencies missing: ${missing[*]}" >&2
  echo >&2
  echo "Install the missing tools, then re-run this script:" >&2
  echo >&2
  for tool in "${missing[@]}"; do
    case "${tool}" in
      revenium)
        echo "  revenium CLI:" >&2
        echo "    macOS:          brew install revenium/tap/revenium" >&2
        echo "    Linux:          see https://github.com/revenium/revenium-cli/releases for the binary," >&2
        echo "                    or 'brew install revenium/tap/revenium' under Linuxbrew." >&2
        echo "    After install:  run 'revenium config show' and confirm the API key is non-empty;" >&2
        echo "                    if blank, re-run this installer; it prompts for the credentials." >&2
        ;;
      sqlite3)
        echo "  sqlite3:" >&2
        echo "    macOS:          bundled (or 'brew install sqlite3')" >&2
        echo "    Debian/Ubuntu:  sudo apt install sqlite3" >&2
        echo "    RHEL/Fedora:    sudo dnf install sqlite" >&2
        ;;
      python3)
        echo "  python3:" >&2
        echo "    macOS:          bundled (or 'brew install python3')" >&2
        echo "    Debian/Ubuntu:  sudo apt install python3" >&2
        echo "    RHEL/Fedora:    sudo dnf install python3" >&2
        ;;
    esac
    echo >&2
  done
  echo "Setup aborted — no files were written." >&2
  exit 1
fi

if ! ls "${REPO_ROOT}/installer/"*.sh >/dev/null 2>&1; then
  echo "ERROR: ${REPO_ROOT}/installer/ is missing; this checkout is incomplete." >&2
  echo "Setup aborted. No files were written." >&2
  exit 1
fi

# Assemble the bundle in a staging dir first, so consent runs with the NEW
# bundle's scripts and the installed copy is replaced only after it succeeds.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/revenium-install.XXXXXX")"
trap 'rm -rf "${STAGE}"' EXIT
cp -R "${REPO_ROOT}/skills/revenium" "${STAGE}/revenium"
cp "${REPO_ROOT}/installer/"*.sh "${STAGE}/revenium/scripts/"
# Prune the stale hooks/ tree from the bulk skill copy — superseded by plugins/ (06-02 / G-01 closure).
rm -rf "${STAGE}/revenium/hooks"
# Drop any __pycache__ carried in by cp -R — stale .pyc can shadow updated source.
find "${STAGE}/revenium" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
chmod +x "${STAGE}/revenium/scripts/"*.sh

# Record consent with the NEW bundle's rules before replacing the old one. If
# the operator cannot answer here, the installed scripts stay as they were.
if ! bash "${STAGE}/revenium/scripts/install.sh" --consent-only "$@"; then
  echo "Setup aborted. The installed skill was not changed." >&2
  exit 1
fi

mkdir -p "${HOME}/.hermes/skills"

# Remove stray duplicate skill dirs (e.g. revenium.bak.*, revenium.predeploy.bak.*).
# Hermes plugin discovery scans every skill's bundled plugins/ subdir, so a leftover
# copy registers a duplicate revenium-classifier and can shadow the fresh install.
# The `revenium.*` glob (note the dot) matches backups but never `revenium` itself.
find "${HOME}/.hermes/skills" -maxdepth 1 -type d -name 'revenium.*' -print -exec rm -rf {} + 2>/dev/null || true

rm -rf "${TARGET_DIR}"
cp -R "${STAGE}/revenium" "${TARGET_DIR}"
chmod +x "${TARGET_DIR}/scripts/"*.sh

STATE_DIR_DEFAULT="${REVENIUM_STATE_DIR:-${HOME}/.hermes/state/revenium}"
TAXONOMY_DEST="${REVENIUM_TAXONOMY_FILE:-${STATE_DIR_DEFAULT}/task-taxonomy.json}"
mkdir -p "$(dirname "${TAXONOMY_DEST}")"
if [[ ! -f "${TAXONOMY_DEST}" ]]; then
  cp "${REPO_ROOT}/skills/revenium/task-taxonomy.json" "${TAXONOMY_DEST}"
  echo "Seeded ${TAXONOMY_DEST}"
else
  echo "Taxonomy already exists at ${TAXONOMY_DEST}, not overwriting"
fi

JOB_TAXONOMY_DEST="${REVENIUM_JOB_TAXONOMY_FILE:-${STATE_DIR_DEFAULT}/job-taxonomy.json}"
# Independently overridable via REVENIUM_JOB_TAXONOMY_FILE, so it may live in a
# different directory than TAXONOMY_DEST — prepare its own parent.
mkdir -p "$(dirname "${JOB_TAXONOMY_DEST}")"
if [[ ! -f "${JOB_TAXONOMY_DEST}" ]]; then
  cp "${REPO_ROOT}/skills/revenium/job-taxonomy.json" "${JOB_TAXONOMY_DEST}"
  echo "Seeded ${JOB_TAXONOMY_DEST}"
else
  echo "Job taxonomy already exists at ${JOB_TAXONOMY_DEST}, not overwriting"
fi

# quick-261017-kb1: the learned role card seed. Independently overridable, so it
# gets its own parent mkdir; never overwrites a file the classifier has grown.
ROLE_TAXONOMY_DEST="${REVENIUM_ROLE_TAXONOMY_FILE:-${STATE_DIR_DEFAULT}/role-taxonomy.json}"
mkdir -p "$(dirname "${ROLE_TAXONOMY_DEST}")"
if [[ ! -f "${ROLE_TAXONOMY_DEST}" ]]; then
  cp "${REPO_ROOT}/skills/revenium/role-taxonomy.json" "${ROLE_TAXONOMY_DEST}"
  echo "Seeded ${ROLE_TAXONOMY_DEST}"
else
  echo "Role taxonomy already exists at ${ROLE_TAXONOMY_DEST}, not overwriting"
fi

echo "Copied skill bundle to ${TARGET_DIR}"
echo ""

# quick-260606: hand off to the single installer. install.sh now does exactly
# one thing the installer cannot — assemble the bundle from this checkout and copy it onto the
# host — and then delegates ALL wiring (credentials, plugin, hooks, guardrail rules,
# cron, gateway restart) to install.sh so there is one source of truth and one
# command for the user. All flags (--hard-limit/--period, --non-interactive,
# --shadow-mode, --skip-guardrails, --skip-cron, --no-restart) pass straight through.
# exec replaces this shell, so the EXIT trap would never run: clean up first.
rm -rf "${STAGE}"
trap - EXIT
exec bash "${TARGET_DIR}/scripts/install.sh" "$@"
