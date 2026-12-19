"""Run the skill's hook scripts from native plugin hooks.

The scripts stay the single implementation of enforcement and tool capture.
This module builds the same stdin payload Hermes sends a shell hook and
reads the script's stdout the same way, so a script behaves identically
whether config.yaml or this plugin runs it.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping, Optional

from .state import script_base_env

logger = logging.getLogger("revenium_hermes")

# The timeout install-hooks.sh registers for the same scripts.
HOOK_TIMEOUT_SECONDS = 5
STDERR_MAX_LINES = 5
STDERR_LINE_MAX_CHARS = 500
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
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


def forward_stderr(script: Path, stderr: str) -> None:
    """The budget hooks emit their warn-band line only on stderr; the gateway
    log is where a plugin user can see it. Sanitised and bounded so a hook
    cannot forge or flood log records."""
    lines = [_CONTROL_CHARS.sub("", line).strip() for line in (stderr or "").splitlines()]
    for line in [line for line in lines if line][:STDERR_MAX_LINES]:
        logger.warning("revenium: %s: %s", script.name, line[:STDERR_LINE_MAX_CHARS])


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
            env={**script_base_env(), **env},
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning("revenium: %s timed out after %ss; allowing the call", script.name, HOOK_TIMEOUT_SECONDS)
        return None
    except Exception as exc:
        logger.warning("revenium: %s could not run (%s); allowing the call", script.name, type(exc).__name__)
        return None
    forward_stderr(script, completed.stderr)
    return parse_response(event, completed.stdout)
