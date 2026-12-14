"""Decide whether a legacy skill install already owns an operation.

A host can carry both the catalog plugin and the skill installed by
bootstrap.sh. Each operation gets one owner: the legacy piece when it is
present, because it was configured first and the operator may rely on its
crontab running while no Hermes process is up.
"""
from __future__ import annotations

import time
from pathlib import Path

LEGACY_CLASSIFIER_PLUGIN = "revenium-classifier"
# Two missed minutes before the plugin takes over from a crontab, so a single
# slow or skipped tick does not hand the pipeline back and forth.
CRONTAB_STALE_SECONDS = 150


def legacy_shell_hook_registered(config_file: Path, script: str) -> bool:
    """True when config.yaml registers this skill's `script` as a shell hook.
    A line scan, matching how install-hooks.sh writes them, because the
    stdlib has no YAML parser. Each hook is checked on its own, so a host
    with one legacy hook still gets the other two from the plugin."""
    try:
        lines = config_file.read_text(encoding="utf-8").splitlines()
    except Exception:
        return False
    needle = f"revenium/scripts/{script}"
    return any(needle in line and not line.lstrip().startswith("#") for line in lines)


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
