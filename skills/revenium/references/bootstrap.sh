#!/usr/bin/env bash
set -euo pipefail
# bootstrap.sh — hand off to the installer that shipped with this skill.
#
# `hermes skills install revenium/hermes-revenium/skills/revenium` ships only
# SKILL.md and the references SKILL.md names, never scripts/ or plugins/. This
# script used to fill that gap by cloning the repository's default branch. It no
# longer downloads anything: a skill that fetches code from a moving branch at
# setup time runs code nobody reviewed at the commit the user installed, which
# defeats the Hermes plugin catalog's commit pin. A catalog install already
# carries scripts/ and plugins/, so it never needed the fetch.
#
# So this script runs the bundled installer when the bundle is complete, and
# otherwise stops and says how to get a complete copy. All flags pass through to
# scripts/install.sh.
#
# This is intentionally NOT sourcing scripts/common.sh: scripts/ may be absent.

INSTALL_DOCS="https://github.com/revenium/hermes-revenium/blob/main/README.md#skill-installation"

# Resolve the installed skill dir: parent of this references/ dir, or the default.
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  DEST="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
else
  DEST="${HERMES_SKILL_DIR:-${HERMES_HOME:-${HOME}/.hermes}/skills/revenium}"
fi

for arg in "$@"; do
  case "${arg}" in
    --update|--refresh)
      echo "ERROR: bootstrap.sh no longer downloads updates." >&2
      echo "  Update the plugin through the Hermes plugin catalog, or update a skill" >&2
      echo "  install from a checkout of the repository: ${INSTALL_DOCS}" >&2
      exit 2 ;;
  esac
done

if [[ ! -f "${DEST}/scripts/install.sh" || ! -d "${DEST}/plugins/revenium-classifier" ]]; then
  echo "ERROR: ${DEST} has no scripts/ or plugins/, so there is nothing to install." >&2
  echo "  'hermes skills install' ships only SKILL.md and references/. Install the" >&2
  echo "  revenium plugin from the Hermes plugin catalog, or install the skill from" >&2
  echo "  a checkout of the repository: ${INSTALL_DOCS}" >&2
  echo "  Nothing was downloaded or changed." >&2
  exit 1
fi

echo "▸ Handing off to ${DEST}/scripts/install.sh"
exec bash "${DEST}/scripts/install.sh" "$@"
