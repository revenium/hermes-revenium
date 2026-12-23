"""State paths and the consent record, mirroring scripts/common.sh.

The duplication is deliberate, as in the classifier: the plugin must work
without sourcing the skill's shell environment.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .settings import CLI_ENV_KEYS


@dataclass(frozen=True)
class StatePaths:
    hermes_home: Path
    state_dir: Path

    @property
    def consent_file(self) -> Path:
        override = os.environ.get("REVENIUM_CONSENT_FILE")
        return Path(override) if override else self.state_dir / "consent.json"

    @property
    def cron_heartbeat_file(self) -> Path:
        override = os.environ.get("REVENIUM_CRON_HEARTBEAT_FILE")
        return Path(override) if override else self.state_dir / "cron-heartbeat"

    @property
    def plugin_runtime_file(self) -> Path:
        override = os.environ.get("REVENIUM_PLUGIN_RUNTIME_FILE")
        return Path(override) if override else self.state_dir / "plugin-runtime.json"

    @property
    def config_file(self) -> Path:
        return self.state_dir / "config.json"

    @property
    def hermes_config_file(self) -> Path:
        return self.hermes_home / "config.yaml"

    @property
    def shell_hooks_allowlist_file(self) -> Path:
        return self.hermes_home / "shell-hooks-allowlist.json"

    @property
    def agent_name(self) -> str:
        """The AGENT dimension, as default_agent_name_for_profile in common.sh
        derives it. Like REVENIUM_STATE_DIR, the process's own override
        applies only to the process's own home."""
        override = os.environ.get("REVENIUM_AGENT_NAME")
        if override and self.hermes_home == _process_home():
            return override
        if self.hermes_home.parent.name == "profiles" and self.hermes_home.name:
            return f"Hermes-{self.hermes_home.name}"
        return "Hermes"

    def script_env(self) -> dict:
        return {"HERMES_HOME": str(self.hermes_home), "REVENIUM_STATE_DIR": str(self.state_dir),
                "REVENIUM_AGENT_NAME": self.agent_name}


# The scripts start from an allowlist, not from a copy of the Hermes process
# environment: that environment holds model-provider keys and other secrets the
# scripts never need, and everything a script starts (the revenium CLI, python3,
# sqlite3, hermes send) would inherit them. The list is what those programs
# need to run, find files and reach the network: the search path, the account,
# temp dirs, locale and time zone, proxies and CA bundles, and the Hermes home.
# Because nothing outside it passes, BASH_ENV, ENV and exported BASH_FUNC_*
# functions (which would run code or shadow revenium/python3 before a script's
# first line) cannot reach a script either.
_BASE_ENV_NAMES = frozenset((
    "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP", "TZ", "LANG", "LANGUAGE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HERMES_HOME", "HERMES_DEFAULT_HOME",
))
_BASE_ENV_PREFIXES = ("LC_", "REVENIUM_")
# The revenium CLI's own variables stay out even though they match REVENIUM_:
# the plugin's credentials, identity and endpoint come from its settings alone,
# so a key or URL exported in the shell that started Hermes must not reach a
# script that skips them.
_DROPPED_VARS = frozenset(CLI_ENV_KEYS)


def script_base_env() -> dict:
    return {name: value for name, value in os.environ.items()
            if name not in _DROPPED_VARS
            and (name in _BASE_ENV_NAMES or name.startswith(_BASE_ENV_PREFIXES))}


def _process_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def resolve_paths(hermes_home: Path) -> StatePaths:
    """REVENIUM_STATE_DIR overrides only the process's own home, so a
    multiplexed gateway never points two profiles at one state dir."""
    home = Path(hermes_home)
    override = os.environ.get("REVENIUM_STATE_DIR")
    if override and home == _process_home():
        return StatePaths(hermes_home=home, state_dir=Path(override))
    return StatePaths(hermes_home=home, state_dir=home / "state" / "revenium")


def current_hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def write_json_atomic(path: Path, data: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sync_consent(paths: StatePaths, granted: dict, adopt_installer: bool = False) -> bool:
    """Make consent.json match the plugin settings. Writes only on change, so
    a hook firing on every tool call does not rewrite the file. Returns True
    when it wrote. An installer record is converted only by the explicit
    adoption path: callers decide ownership from a cache that can be stale."""
    current = read_json(paths.consent_file)
    if current.get("source") == "installer" and not adopt_installer:
        return False
    if current.get("source") == "plugin" and all(current.get(k) is v for k, v in granted.items()):
        return False
    record = dict(granted)
    record.update({"schemaVersion": 1, "source": "plugin", "updatedAt": int(time.time())})
    write_json_atomic(paths.consent_file, record)
    return True
