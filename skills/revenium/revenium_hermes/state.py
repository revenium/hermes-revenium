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

    def script_env(self) -> dict:
        return {"HERMES_HOME": str(self.hermes_home), "REVENIUM_STATE_DIR": str(self.state_dir)}


def resolve_paths(hermes_home: Path) -> StatePaths:
    """REVENIUM_STATE_DIR overrides only the process's own home, so a
    multiplexed gateway never points two profiles at one state dir."""
    home = Path(hermes_home)
    override = os.environ.get("REVENIUM_STATE_DIR")
    process_home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    if override and home == process_home:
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


def sync_consent(paths: StatePaths, granted: dict) -> bool:
    """Make consent.json match the plugin settings. Writes only on change, so
    a hook firing on every tool call does not rewrite the file. Returns True
    when it wrote."""
    current = read_json(paths.consent_file)
    if current.get("source") == "plugin" and all(current.get(k) is v for k, v in granted.items()):
        return False
    record = dict(granted)
    record.update({"schemaVersion": 1, "source": "plugin", "updatedAt": int(time.time())})
    write_json_atomic(paths.consent_file, record)
    return True
