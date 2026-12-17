"""Decide whether a legacy skill install already owns an operation.

A host can carry both the catalog plugin and the skill installed by
bootstrap.sh. Each operation gets one owner: the legacy piece when it is
present, because it was configured first and the operator may rely on its
crontab running while no Hermes process is up.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from .state import StatePaths, read_json

LEGACY_CLASSIFIER_PLUGIN = "revenium-classifier"
# Two missed minutes before the plugin takes over from a crontab, so a single
# slow or skipped tick does not hand the pipeline back and forth.
CRONTAB_STALE_SECONDS = 150


def legacy_shell_hook_registered(paths: StatePaths, event: str, load_yaml=None, environ=None) -> bool:
    """True when Hermes would run this skill's shell hook for `event`: a parsed
    `hooks.<event>` entry whose command ends in the skill's script, with no
    matcher, that is approved in the allowlist or auto-accepted.

    Running both is harmless, since pre_* blocks are idempotent and a duplicate
    post_tool_call record dedupes on the (sid, tool_call_id) tool-events ledger
    key, while standing down wrongly drops enforcement. So anything unreadable
    or unproven answers False. A gateway's process-only `--accept-hooks` is
    invisible here, in which case both run."""
    try:
        config = (load_yaml or _default_yaml_loader())(paths.hermes_config_file.read_text(encoding="utf-8"))
        environ = os.environ if environ is None else environ
        if not isinstance(config, dict):
            return False
        return any(_approved(paths, config, event, command, environ)
                   for command in _candidate_commands(config, event))
    except Exception:
        return False


def _default_yaml_loader():
    from hermes_yaml import safe_load
    return safe_load


def _candidate_commands(config: dict, event: str) -> list:
    hooks = config.get("hooks")
    entries = hooks.get(event) if isinstance(hooks, dict) else None
    suffix = f"revenium/scripts/{event}.sh"
    return [entry["command"].strip() for entry in entries or []
            if isinstance(entry, dict) and entry.get("matcher") is None
            and isinstance(entry.get("command"), str)
            and any(token.endswith(suffix) for token in entry["command"].split())]


def _approved(paths: StatePaths, config: dict, event: str, command: str, environ) -> bool:
    if _truthy(config.get("hooks_auto_accept")) or _truthy(environ.get("HERMES_ACCEPT_HOOKS")):
        return True
    approvals = read_json(paths.shell_hooks_allowlist_file).get("approvals")
    return isinstance(approvals, list) and any(
        isinstance(item, dict) and item.get("event") == event and item.get("command") == command
        for item in approvals)


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


def crontab_owns_pipeline(heartbeat_file: Path, now: float | None = None) -> bool:
    try:
        last = float(heartbeat_file.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    return ((now if now is not None else time.time()) - last) < CRONTAB_STALE_SECONDS


def legacy_classifier_enabled(ctx) -> bool:
    try:
        return bool(ctx.has_plugin(LEGACY_CLASSIFIER_PLUGIN))
    except Exception:
        return False
