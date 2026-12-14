"""Run the skill's hook scripts from native plugin hooks.

The scripts stay the single implementation of enforcement and tool capture.
This module builds the same stdin payload Hermes sends a shell hook and
reads the script's stdout the same way, so a script behaves identically
whether config.yaml or this plugin runs it.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Mapping, Optional

logger = logging.getLogger("revenium_hermes")

# The timeout install-hooks.sh registers for the same scripts.
HOOK_TIMEOUT_SECONDS = 5
_TOP_LEVEL_KEYS = frozenset({"tool_name", "args", "session_id", "parent_session_id"})


def build_payload(event: str, kwargs: Mapping[str, Any], profile: str = "") -> str:
    """The shell-hook wire payload: hook_event_name, tool_name, tool_input,
    session_id, cwd, profile and extra."""
    try:
        cwd = str(Path.cwd())
    except OSError:
        cwd = ""
    args = kwargs.get("args")
    return json.dumps({
        "hook_event_name": event,
        "tool_name": kwargs.get("tool_name"),
        "tool_input": args if isinstance(args, dict) else None,
        "session_id": kwargs.get("session_id") or kwargs.get("parent_session_id") or "",
        "cwd": cwd,
        "profile": profile,
        "extra": {k: v for k, v in kwargs.items() if k not in _TOP_LEVEL_KEYS},
    }, ensure_ascii=False, default=str)


def parse_response(event: str, stdout: str) -> Optional[dict]:
    """Translate the script's stdout into the hook's return value. Only the
    two shapes these scripts emit are honoured: a block on pre_tool_call and
    context on pre_llm_call."""
    try:
        data = json.loads((stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if event == "pre_tool_call" and data.get("action") == "block":
        message = data.get("message")
        return {"action": "block", "message": message if isinstance(message, str) and message else "Blocked by Revenium."}
    if event == "pre_llm_call":
        context = data.get("context")
        if isinstance(context, str) and context.strip():
            return {"context": context}
    return None


def run_hook_script(script: Path, event: str, kwargs: Mapping[str, Any], env: Mapping[str, str],
                    profile: str = "") -> Optional[dict]:
    """Fail open: a missing script, a timeout or any error allows the call,
    as the shell hooks themselves do."""
    try:
        completed = subprocess.run(
            ["bash", str(script)],
            input=build_payload(event, kwargs, profile),
            capture_output=True,
            text=True,
            timeout=HOOK_TIMEOUT_SECONDS,
            env={**os.environ, **env},
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning("revenium: %s timed out after %ss; allowing the call", script.name, HOOK_TIMEOUT_SECONDS)
        return None
    except Exception as exc:
        logger.warning("revenium: %s could not run (%s); allowing the call", script.name, type(exc).__name__)
        return None
    return parse_response(event, completed.stdout)
