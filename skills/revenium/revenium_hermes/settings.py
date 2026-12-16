"""Plugin settings: consent switches and Revenium credentials.

Every switch defaults to off. A value counts as granted only when it is a
real boolean true, so a missing, misspelled or string-typed setting leaves
the capability off.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Optional

CONSENT_SETTINGS: Mapping[str, str] = {
    "collect_usage": "collectUsage",
    "classify_tasks": "classifyTasks",
    "report_to_revenium": "reportToRevenium",
    "attribute_subscribers": "attributeSubscribers",
    "enforce_budgets": "enforceBudgets",
    "estimate_job_value": "estimateJobValue",
}

API_KEY_ENV = "REVENIUM_API_KEY"
IDENTITY_SETTINGS: Mapping[str, str] = {
    "team_id": "REVENIUM_TEAM_ID",
    "tenant_id": "REVENIUM_TENANT_ID",
    "owner_id": "REVENIUM_OWNER_ID",
}
OPTIONAL_SETTINGS: Mapping[str, str] = {
    "api_url": "REVENIUM_API_URL",
}


def consent_from_settings(get_config: Callable[[str, object], object]) -> dict:
    record = {}
    for setting, capability in CONSENT_SETTINGS.items():
        try:
            record[capability] = get_config(setting, False) is True
        except Exception:
            record[capability] = False
    return record


@dataclass(frozen=True)
class Credentials:
    env: Mapping[str, str]
    missing: tuple

    @property
    def complete(self) -> bool:
        return not self.missing

    def redacted(self) -> dict:
        report = {name: ("set" if name in self.env else "missing")
                  for name in (API_KEY_ENV, *IDENTITY_SETTINGS.values())}
        report.update({name: ("set" if name in self.env else "default") for name in OPTIONAL_SETTINGS.values()})
        return report


def resolve_credentials(get_config: Callable[[str, object], object],
                        get_secret: Callable[[str], Optional[str]]) -> Credentials:
    """Collect what the revenium CLI needs as environment variables. The API
    key comes only from Hermes' secret store (catalog rule 11)."""
    env: dict = {}
    missing = []
    try:
        key = get_secret(API_KEY_ENV)
    except Exception:
        key = None
    if isinstance(key, str) and key.strip():
        env[API_KEY_ENV] = key.strip()
    else:
        missing.append(API_KEY_ENV)
    for setting, env_name in IDENTITY_SETTINGS.items():
        value = _text_setting(get_config, setting)
        if value:
            env[env_name] = value
        else:
            missing.append(env_name)
    for setting, env_name in OPTIONAL_SETTINGS.items():
        value = _text_setting(get_config, setting)
        if value:
            env[env_name] = value
    return Credentials(env=env, missing=tuple(missing))


def _text_setting(get_config, setting: str) -> str:
    try:
        value = get_config(setting, "")
    except Exception:
        return ""
    return value.strip() if isinstance(value, str) else ""
