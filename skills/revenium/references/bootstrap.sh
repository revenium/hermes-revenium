#!/usr/bin/env bash
set -euo pipefail
# bootstrap.sh — hand off to the installer that shipped with this skill.
#
# `hermes skills install revenium/hermes-revenium/skills/revenium` ships only
# SKILL.md and the references SKILL.md names, never scripts/ or plugins/. This
# script used to fill that gap by cloning the repository's default branch. It no
# longer downloads anything: a skill that fetches code from a moving branch at
# setup time runs code nobody reviewed at the commit the user installed, which
# defeats the Hermes plugin catalog's commit pin.
#
# The legacy installer (scripts/install.sh) is not part of skills/revenium
# either: it lives in the repository's installer/ directory, because it approves
# hooks, restarts the gateway and writes CLI credentials, and the catalog
# installs skills/revenium as is. Only a clone install (the repository's root
# install.sh) puts it into the installed bundle. A catalog plugin install is
# configured natively instead (`hermes plugins enable revenium`, then
# `hermes plugins config revenium`).
#
# So this script runs the bundled installer when a clone install put one there,
# and otherwise stops and says how to set up instead. All flags pass through to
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
  echo "ERROR: ${DEST} has no installer (scripts/install.sh) or no plugins/, so there" >&2
  echo "  is nothing to hand off to. Plugin catalog installs and 'hermes skills install'" >&2
  echo "  copies do not include the installer. With the revenium plugin from the Hermes" >&2
  echo "  plugin catalog, run 'hermes plugins enable revenium' and set it up with" >&2
  echo "  'hermes plugins config revenium'. For a skill install, run the repository's" >&2
  echo "  install.sh from a checkout: ${INSTALL_DOCS}" >&2
  echo "  Nothing was downloaded or changed." >&2
  exit 1
fi

echo "▸ Handing off to ${DEST}/scripts/install.sh"
exec bash "${DEST}/scripts/install.sh" "$@"
