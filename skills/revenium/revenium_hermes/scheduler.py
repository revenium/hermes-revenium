"""Run the skill's reporting pipeline (scripts/cron.sh) once a minute.

The legacy install schedules the same script with crontab. A catalog plugin
cannot touch the host's crontab, so this module runs it from a daemon thread
inside the Hermes process that loaded the plugin. Reporting therefore only
advances while a Hermes process is running; usage recorded while none is
running is reported on the next tick, because the reporter works from
cumulative totals and its ledgers.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional

from .ownership import crontab_owns_pipeline
from .state import StatePaths, read_json, script_base_env, write_json_atomic

logger = logging.getLogger("revenium_hermes")

TICK_SECONDS = 60
FIRST_TICK_DELAY_SECONDS = 5
# Long enough for a slow tick on a large host; cron.sh holds cron.lock, so a
# tick that outlives this does not overlap the next one.
TICK_TIMEOUT_SECONDS = 600
# Another Hermes process on the same profile already ran a tick this recently.
RECENT_TICK_SECONDS = 50


@dataclass
class TickPlan:
    run: bool
    reason: str
    env: Mapping[str, str] = field(default_factory=dict)


class PipelineScheduler:
    """One per Hermes home. `plan` decides each tick from fresh settings, so
    revoking consent or removing a credential takes effect on the next tick
    without a restart. `refresh` runs first on every tick, even one the
    crontab owns, because a crontab pipeline reads the consent.json it keeps
    current."""

    def __init__(self, paths: StatePaths, cron_script: Path, plan: Callable[[], TickPlan],
                 runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
                 clock: Callable[[], float] = time.time,
                 refresh: Callable[[], None] = lambda: None) -> None:
        self._paths = paths
        self._refresh = refresh
        self._cron_script = cron_script
        self._plan = plan
        self._runner = runner or subprocess.run
        self._clock = clock
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="revenium-pipeline", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        if self._stop.wait(FIRST_TICK_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.warning("revenium: pipeline tick failed: %s", type(exc).__name__)
            if self._stop.wait(TICK_SECONDS):
                return

    def tick(self) -> str:
        now = self._clock()
        try:
            self._refresh()
        except Exception as exc:
            logger.warning("revenium: consent refresh failed: %s", type(exc).__name__)
        if crontab_owns_pipeline(self._paths.cron_heartbeat_file, now):
            return self._record(now, "skipped", "crontab owns the pipeline")
        last = read_json(self._paths.plugin_runtime_file)
        started = last.get("lastTickStartedAt")
        if isinstance(started, (int, float)) and now - started < RECENT_TICK_SECONDS:
            return "skipped"
        plan = self._plan()
        if not plan.run:
            return self._record(now, "skipped", plan.reason)
        self._record(now, "running", "")
        env = {
            **script_base_env(),
            **plan.env,
            **self._paths.script_env(),
            "REVENIUM_CRON_RUNNER": "plugin",
        }
        try:
            completed = self._runner(
                ["bash", str(self._cron_script)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=TICK_TIMEOUT_SECONDS,
                check=False,
            )
            outcome = "ok" if completed.returncode == 0 else f"exit {completed.returncode}"
        except subprocess.TimeoutExpired:
            outcome = f"timed out after {TICK_TIMEOUT_SECONDS}s"
        return self._record(now, outcome, "")

    def _record(self, now: float, outcome: str, reason: str) -> str:
        try:
            write_json_atomic(self._paths.plugin_runtime_file, {
                "lastTickStartedAt": now,
                "lastTickOutcome": outcome,
                "lastSkipReason": reason,
            }, mode=0o644)
        except Exception:
            pass
        return outcome
