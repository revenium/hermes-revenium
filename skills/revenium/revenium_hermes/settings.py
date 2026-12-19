"""Plugin settings: consent switches and Revenium credentials.

Every switch defaults to off. A value counts as granted only when it is a
real boolean true, so a missing, misspelled or string-typed setting leaves
the capability off.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Callable, Mapping, Optional
from urllib.parse import urlsplit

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
API_URL_SETTING = "api_url"
API_URL_ENV = "REVENIUM_API_URL"
# The revenium CLI's own default (revenium-cli internal/config/config.go). The
# plugin states it instead of leaving the variable unset, because an unset or
# empty variable makes the CLI take api-url from ~/.config/revenium/config.yaml,
# which a crontab install or a manual `revenium config set` may point anywhere.
DEFAULT_API_URL = "https://api.revenium.ai/profitstream"
API_BASE_PATH = "/profitstream"
API_URL_DEFAULT_SOURCE = "plugin default"
API_URL_SETTING_SOURCE = "plugin setting"
# Every key the CLI binds to a REVENIUM_* variable. The plugin supplies the
# first five itself and never uses the analytics host, so none of them may
# reach its scripts from the Hermes process environment.
CLI_ENV_KEYS = ("REVENIUM_API_KEY", API_URL_ENV, "REVENIUM_TEAM_ID", "REVENIUM_TENANT_ID",
                "REVENIUM_OWNER_ID", "REVENIUM_ANALYTICS_API_URL")


def consent_from_settings(get_config: Callable[[str, object], object]) -> dict:
    record = {}
    for setting, capability in CONSENT_SETTINGS.items():
        try:
            record[capability] = get_config(setting, False) is True
        except Exception:
            record[capability] = False
    return record


@dataclass(frozen=True)
class ApiEndpoint:
    url: str
    source: str
    error: str = ""


def resolve_api_url(value: object) -> ApiEndpoint:
    """The one place the plugin picks where the CLI sends data. A missing or
    blank setting is the default. Anything else must be a usable base URL,
    and one that is not stops the plugin's CLI calls: falling back to the
    default would quietly send data somewhere the operator did not choose.
    An error never repeats the value, which may hold a password or token."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ApiEndpoint(DEFAULT_API_URL, API_URL_DEFAULT_SOURCE)
    error = _api_url_error(value)
    if error:
        return ApiEndpoint("", API_URL_SETTING_SOURCE, error)
    return ApiEndpoint(value.strip(), API_URL_SETTING_SOURCE)


def _api_url_error(value: object) -> str:
    if not isinstance(value, str):
        return "it is not text"
    text = value.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        return "it contains spaces or control characters"
    try:
        parts = urlsplit(text)
        host = parts.hostname
        _ = parts.port  # raises ValueError for a port that is not a number in range
    except ValueError:
        return "it is not a valid URL"
    if parts.scheme not in ("https", "http") or not host:
        return "it is not an absolute http(s) URL"
    if parts.username is not None or parts.password is not None:
        return "it contains a user name or password; the API key setting carries the credential"
    if parts.query or parts.fragment or text.endswith(("?", "#")):
        return "it has a query string or fragment"
    if parts.scheme == "http" and not _is_loopback(host):
        return "plain http is only accepted for a local host such as localhost or 127.0.0.1"
    # The CLI reaches the metering API by swapping this segment for /meter,
    # so a URL without it fails every call with "Resource not found".
    if not parts.path.rstrip("/").endswith(API_BASE_PATH):
        return f"its path does not end in {API_BASE_PATH}"
    return ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Credentials:
    env: Mapping[str, str]
    missing: tuple
    endpoint: ApiEndpoint = ApiEndpoint(DEFAULT_API_URL, API_URL_DEFAULT_SOURCE)

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def usable(self) -> bool:
        """Complete, and the endpoint setting is valid."""
        return self.complete and not self.endpoint.error

    def problem(self) -> str:
        if self.endpoint.error:
            return f"invalid api_url: {self.endpoint.error}"
        if self.missing:
            return "missing " + ", ".join(self.missing)
        return ""

    def redacted(self) -> dict:
        return {name: ("set" if name in self.env else "missing")
                for name in (API_KEY_ENV, *IDENTITY_SETTINGS.values())}

    def endpoint_report(self) -> dict:
        """Safe to print: a valid URL has no user, password, query or fragment."""
        if self.endpoint.error:
            return {"url": None, "source": self.endpoint.source, "error": self.endpoint.error}
        return {"url": self.endpoint.url, "source": self.endpoint.source}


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
    try:
        endpoint = resolve_api_url(get_config(API_URL_SETTING, ""))
    except Exception:
        # Unreadable is not blank: the operator may have set an override.
        endpoint = ApiEndpoint("", API_URL_SETTING_SOURCE, "the setting could not be read")
    if not endpoint.error:
        env[API_URL_ENV] = endpoint.url
    return Credentials(env=env, missing=tuple(missing), endpoint=endpoint)


def _text_setting(get_config, setting: str) -> str:
    try:
        value = get_config(setting, "")
    except Exception:
        return ""
    return value.strip() if isinstance(value, str) else ""
