"""Wire the Revenium skill into Hermes as one native plugin."""
from __future__ import annotations

import contextvars
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional

from . import ownership
from .classifier_loader import load_classifier_package
from .hook_bridge import run_hook_script
from .scheduler import PipelineScheduler, TickPlan
from .settings import CONSENT_SETTINGS, Credentials, consent_from_settings, resolve_credentials
from .state import (StatePaths, current_hermes_home, read_json, resolve_paths, script_base_env,
                    sync_consent, write_json_atomic)

logger = logging.getLogger("revenium_hermes")

PLUGIN = "revenium"
WAITING_FOR_TURN = "waiting for a turn in this profile"
REQUIRED_TOOLS = ("bash", "python3", "sqlite3", "revenium")
CLASSIFIER_HOOKS = ("on_session_end", "on_session_finalize", "post_llm_call", "post_api_request")
SCRIPT_HOOKS = ("pre_llm_call", "pre_tool_call", "post_tool_call")
SETUP_OUTCOME_ENV = "REVENIUM_SETUP_OUTCOME_FILE"
SETUP_COMPLETED = "completed"
# Only credentials are cached, because get_secret may reach a slower secret
# store. Consent is read on every hook so a revoked switch applies to the very
# next callback, and Hermes caches config.yaml in process, so a get_config read
# costs about 130us.
SETTINGS_TTL_SECONDS = 5


@dataclass(frozen=True)
class CredentialSnapshot:
    taken_at: float
    credentials: Credentials


def missing_tools(which: Callable[[str], Optional[str]] = shutil.which) -> list:
    return [tool for tool in REQUIRED_TOOLS if not which(tool)]


class ReveniumPlugin:
    def __init__(self, ctx, skill_dir: Path, package: str,
                 get_secret: Optional[Callable[[str], Optional[str]]] = None,
                 home_resolver: Callable[[], Path] = current_hermes_home,
                 scheduler_factory: Callable[..., PipelineScheduler] = PipelineScheduler,
                 command_runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
        self.ctx = ctx
        self.skill_dir = Path(skill_dir)
        self.scripts_dir = self.skill_dir / "scripts"
        self._get_secret = get_secret or _public_get_secret
        self._home_resolver = home_resolver
        self._scheduler_factory = scheduler_factory
        self._command_runner = command_runner
        self._lock = threading.Lock()
        self._credential_snapshots: Dict[str, CredentialSnapshot] = {}
        self._schedulers: Dict[str, PipelineScheduler] = {}
        self._contexts: Dict[str, contextvars.Context] = {}
        self._unloaded = False
        self.classifier = load_classifier_package(self.skill_dir / "plugins" / "revenium-classifier", package)
        self.classifier.classifier.bind_seed_dir(self.skill_dir)

    # ── registration ────────────────────────────────────────────────────

    def register(self) -> None:
        self.classifier.classifier.bind_host_llm(getattr(self.ctx, "llm", None))
        for hook in CLASSIFIER_HOOKS:
            self.ctx.register_hook(hook, self._classifier_callback(hook))
        for hook in SCRIPT_HOOKS:
            self.ctx.register_hook(hook, self._script_callback(hook))
        self.ctx.register_cli_command(
            "revenium", "Show Revenium status, adopt the installer's consent or set up budgets",
            self._setup_cli, self._run_cli,
            description="`status` checks consent, credentials, required tools, hook ownership and the last "
                        "reporting run. `consent adopt` hands a skill installer's consent to the plugin settings. "
                        "`budgets` creates the budget rules.",
        )
        on_unload = getattr(self.ctx, "on_unload", None)
        if callable(on_unload):
            on_unload(self.stop)

    def stop(self) -> None:
        with self._lock:
            self._unloaded = True
            schedulers = list(self._schedulers.values())
            self._schedulers.clear()
        for scheduler in schedulers:
            scheduler.stop()

    # ── hooks ───────────────────────────────────────────────────────────

    def _classifier_callback(self, hook: str):
        target = {
            "on_session_end": self.classifier._on_session_end,
            "on_session_finalize": self.classifier._on_session_finalize,
            "post_llm_call": self.classifier._on_post_llm_call,
            "post_api_request": self.classifier._on_post_api_request,
        }[hook]

        def callback(**kwargs):
            try:
                self._prepare()
                if ownership.legacy_classifier_enabled(self.ctx):
                    return None
                return target(**kwargs)
            except Exception as exc:
                logger.warning("revenium: %s failed: %s", hook, type(exc).__name__)
                return None

        callback.__name__ = f"revenium_{hook}"
        return callback

    def _script_callback(self, hook: str):
        script = self.scripts_dir / f"{hook}.sh"

        def callback(**kwargs):
            try:
                paths = self._prepare()
                if ownership.legacy_shell_hook_registered(paths, hook):
                    return None
                return run_hook_script(script, hook, kwargs, paths.script_env(), self._profile_name())
            except Exception as exc:
                logger.warning("revenium: %s failed: %s", hook, type(exc).__name__)
                return None

        callback.__name__ = f"revenium_{hook}"
        return callback

    # ── settings, consent and the pipeline ──────────────────────────────

    def _prepare(self) -> StatePaths:
        """Refresh this home's credentials, sync consent.json from the settings
        as they stand now and make sure its pipeline thread runs. Called from
        hooks, where Hermes has the right profile's secrets in scope."""
        paths = resolve_paths(self._home_resolver())
        self._cached_credentials(paths)
        if self._plugin_governs_consent(paths):
            sync_consent(paths, consent_from_settings(self.ctx.get_config))
        with self._lock:
            self._contexts[str(paths.hermes_home)] = contextvars.copy_context()
        self._ensure_scheduler(paths)
        return paths

    def _cached_credentials(self, paths: StatePaths) -> Credentials:
        key = str(paths.hermes_home)
        now = time.time()
        with self._lock:
            cached = self._credential_snapshots.get(key)
        if cached and now - cached.taken_at < SETTINGS_TTL_SECONDS:
            return cached.credentials
        credentials = resolve_credentials(self.ctx.get_config, self._get_secret)
        with self._lock:
            self._credential_snapshots[key] = CredentialSnapshot(taken_at=now, credentials=credentials)
        return credentials

    def _plugin_governs_consent(self, paths: StatePaths) -> bool:
        """An installer-written record is never taken over automatically:
        doing so switched off budget enforcement and reporting the operator
        had granted the moment one unrelated setting was turned on. The
        handover is explicit (`hermes revenium consent adopt`)."""
        return read_json(paths.consent_file).get("source") != "installer"

    def _ensure_scheduler(self, paths: StatePaths) -> None:
        key = str(paths.hermes_home)
        with self._lock:
            if self._unloaded or key in self._schedulers:
                return
            scheduler = self._scheduler_factory(paths, self.scripts_dir / "cron.sh", lambda: self._plan(paths),
                                                 refresh=lambda: self._refresh_consent(paths))
            self._schedulers[key] = scheduler
        scheduler.start()

    def _plan(self, paths: StatePaths) -> TickPlan:
        """Runs on the scheduler thread, which Hermes binds to no profile, so
        a plain read would see the default profile's settings and secrets.
        The reads therefore run inside the context captured by this home's
        latest hook, and the tick is skipped when that cannot be shown to
        resolve to this home."""
        waiting = TickPlan(False, WAITING_FOR_TURN)
        settings = self._read_captured_settings(paths)
        if settings is None:
            return waiting
        consent, credentials = settings
        self._store_and_sync(paths, consent, credentials)
        recorded = read_json(paths.consent_file)
        if not (recorded.get("reportToRevenium") is True or recorded.get("enforceBudgets") is True):
            return TickPlan(False, "reporting and budget enforcement are off")
        if not credentials.usable:
            return TickPlan(False, credentials.problem())
        tools = missing_tools()
        if tools:
            return TickPlan(False, "not on PATH: " + ", ".join(tools))
        return TickPlan(True, "", credentials.env)

    def _refresh_consent(self, paths: StatePaths) -> None:
        """The scheduler's per-tick consent refresh, which runs even when the
        crontab owns the pipeline. Same fail-closed rules as the plan."""
        settings = self._read_captured_settings(paths)
        if settings is not None:
            self._store_and_sync(paths, *settings)

    def _read_captured_settings(self, paths: StatePaths):
        key = str(paths.hermes_home)
        with self._lock:
            stored = self._contexts.get(key)
        if stored is None:
            return None
        try:
            home, consent, credentials = stored.copy().run(self._read_profile_settings)
        except Exception:
            return None
        if Path(home) != paths.hermes_home:
            return None
        return consent, credentials

    def _store_and_sync(self, paths: StatePaths, consent: dict, credentials: Credentials) -> None:
        with self._lock:
            self._credential_snapshots[str(paths.hermes_home)] = CredentialSnapshot(
                taken_at=time.time(), credentials=credentials)
        if self._plugin_governs_consent(paths):
            sync_consent(paths, consent)

    def _read_profile_settings(self):
        return (self._home_resolver(), consent_from_settings(self.ctx.get_config),
                resolve_credentials(self.ctx.get_config, self._get_secret))

    def _profile_name(self) -> str:
        try:
            return str(self.ctx.profile_name or "")
        except Exception:
            return ""

    # ── CLI ─────────────────────────────────────────────────────────────

    def _setup_cli(self, parser) -> None:
        parser.add_argument("action", nargs="?", default="status", choices=["status", "consent", "budgets"])
        parser.add_argument("target", nargs="?", default=None,
                            help="With `consent`: adopt, to hand the installer's consent to the plugin settings")
        parser.add_argument("--json", action="store_true", help="Print the report as JSON")
        parser.add_argument("--hard-limit", dest="hard_limit", default=None,
                            help="With `budgets`: the budget hard limit, for example 50")
        parser.add_argument("--period", default=None,
                            help="With `budgets`: DAILY, WEEKLY, MONTHLY or QUARTERLY")
        parser.add_argument("--shadow-mode", dest="shadow_mode", action="store_true",
                            help="With `budgets`: create the rules in observe-only shadow mode")
        parser.add_argument("--autonomous", action="store_true",
                            help="With `budgets`: switch on blocking (autonomousMode) once the rules exist")
        parser.add_argument("--interactive", action="store_true",
                            help="With `budgets`: prompt for the limits and the halt notification target")

    def _run_cli(self, args) -> int:
        action = getattr(args, "action", None) or "status"
        if action == "consent":
            return self._adopt_consent(getattr(args, "target", None))
        if action == "budgets":
            return self._budgets(args)
        return self._status(bool(getattr(args, "json", False)))

    def _effective_consent(self, paths: StatePaths):
        """What will apply, what consent.json holds now, and who governs."""
        recorded = read_json(paths.consent_file)
        if self._plugin_governs_consent(paths):
            return consent_from_settings(self.ctx.get_config), recorded, True
        return recorded, recorded, False

    def _status(self, as_json: bool) -> int:
        from .diagnostics import build_report, render_report
        paths = resolve_paths(self._home_resolver())
        effective, recorded, governs = self._effective_consent(paths)
        report = build_report(
            paths=paths,
            consent=effective,
            recorded_consent=recorded,
            credentials=resolve_credentials(self.ctx.get_config, self._get_secret),
            plugin_governs_consent=governs,
            missing=missing_tools(),
            legacy_classifier=ownership.legacy_classifier_enabled(self.ctx),
            legacy_hooks=any(ownership.legacy_shell_hook_registered(paths, hook) for hook in SCRIPT_HOOKS),
            crontab_owner=ownership.crontab_owns_pipeline(paths.cron_heartbeat_file),
            runtime=read_json(paths.plugin_runtime_file),
        )
        print(render_report(report, as_json=as_json))
        return 0 if report["ready"] else 1

    def _budgets(self, args) -> int:
        interactive = bool(getattr(args, "interactive", False))
        hard_limit, period = getattr(args, "hard_limit", None), getattr(args, "period", None)
        if not interactive and not (hard_limit and period):
            print("usage: hermes revenium budgets --hard-limit <N> --period <DAILY|WEEKLY|MONTHLY|QUARTERLY> "
                  "[--shadow-mode] [--autonomous]\n"
                  "       hermes revenium budgets --interactive [--shadow-mode] [--autonomous]")
            return 2
        paths = resolve_paths(self._home_resolver())
        credentials = resolve_credentials(self.ctx.get_config, self._get_secret)
        if credentials.endpoint.error:
            print(f"The Revenium API URL setting is invalid: {credentials.endpoint.error}. Nothing was sent. "
                  f"Fix it, or clear it to use the default, with `hermes plugins config {PLUGIN}`.")
            return 1
        if not credentials.complete:
            print(f"Add {', '.join(credentials.missing)} with `hermes plugins config {PLUGIN}`.")
            return 1
        argv = ["bash", str(self.scripts_dir / "setup-guardrails.sh")]
        argv += ["--interactive"] if interactive else ["--hard-limit", str(hard_limit), "--period", str(period)]
        if getattr(args, "shadow_mode", False):
            argv.append("--shadow-mode")
        env = {**script_base_env(), **credentials.env, **paths.script_env()}
        code, outcome = self._run_setup_script(argv, env)
        if code != 0 or outcome != SETUP_COMPLETED:
            return code
        if getattr(args, "autonomous", False):
            config = read_json(paths.config_file)
            config["autonomousMode"] = True
            write_json_atomic(paths.config_file, config, mode=0o600)
        self._print_budget_next_steps(paths)
        return code

    def _run_setup_script(self, argv, env) -> tuple:
        """A cancel and a finished setup both exit 0, so the script reports
        which one happened through a file this method owns."""
        fd, path = tempfile.mkstemp(prefix="revenium-setup-outcome-")
        os.close(fd)
        try:
            code = self._command_runner(argv, env={**env, SETUP_OUTCOME_ENV: path}, check=False).returncode
            try:
                outcome = Path(path).read_text(encoding="utf-8").strip()
            except Exception:
                outcome = ""
            return code, outcome
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _print_budget_next_steps(self, paths: StatePaths) -> None:
        if read_json(paths.config_file).get("autonomousMode") is not True:
            print("The rules exist, but tool calls are not blocked until autonomousMode is on. "
                  "Run `hermes revenium budgets --autonomous` with the same limits to switch it on.")
        effective, _, _ = self._effective_consent(paths)
        if effective.get("enforceBudgets") is not True:
            print(f"Budget enforcement is off. Switch on Enforce budgets with `hermes plugins config {PLUGIN}`.")

    def _adopt_consent(self, target) -> int:
        if target != "adopt":
            print("usage: hermes revenium consent adopt")
            return 2
        paths = resolve_paths(self._home_resolver())
        record = read_json(paths.consent_file)
        if not record:
            print(f"No consent record at {paths.consent_file}, so there is nothing to adopt. "
                  f"Set consent with `hermes plugins config {PLUGIN}`.")
            return 1
        if record.get("source") != "installer":
            print("The plugin settings already govern consent. Nothing to adopt.")
            return 0
        granted = {capability: record.get(capability) is True for capability in CONSENT_SETTINGS.values()}
        # Settings first: consent.json written first would be undone by the
        # next hook if a setting then failed to save.
        try:
            for setting, capability in CONSENT_SETTINGS.items():
                self.ctx.set_config(setting, granted[capability])
            sync_consent(paths, granted, adopt_installer=True)
        except Exception as exc:
            print(f"Could not adopt the installer's consent: {exc}. The installer's record is still in force.")
            return 1
        on = [capability for capability, value in granted.items() if value] or ["nothing"]
        print(f"Adopted. On: {', '.join(on)}. Change consent with `hermes plugins config {PLUGIN}` from now on.")
        return 0


def _public_get_secret(name: str) -> Optional[str]:
    from agent.secret_scope import get_secret
    return get_secret(name)
