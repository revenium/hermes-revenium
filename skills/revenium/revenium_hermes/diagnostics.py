"""`hermes revenium status`: what is set up, what is missing and what to do."""
from __future__ import annotations

import json
import time
from typing import Iterable
from urllib.parse import urlparse

from .settings import CONSENT_SETTINGS, Credentials
from .state import StatePaths

PLUGIN = "revenium"
API_BASE_PATH = "/profitstream"


def build_report(*, paths: StatePaths, consent: dict, recorded_consent: dict, credentials: Credentials,
                 plugin_governs_consent: bool, missing: Iterable[str], legacy_classifier: bool,
                 legacy_hooks: bool, crontab_owner: bool, runtime: dict) -> dict:
    """`consent` is what will apply: the settings while the plugin governs,
    the installer's record otherwise. `recorded_consent` is consent.json as
    it stands, which lags the settings until the next turn or tick."""
    granted = {capability: consent.get(capability) is True for capability in CONSENT_SETTINGS.values()}
    recorded = {capability: recorded_consent.get(capability) is True for capability in CONSENT_SETTINGS.values()}
    wants_revenium = granted["reportToRevenium"] or granted["enforceBudgets"]
    needs_credentials = wants_revenium and not crontab_owner
    missing = list(missing)
    steps = []
    if not any(granted.values()):
        steps.append(f"Nothing is on. Review the settings with `hermes plugins config {PLUGIN}` "
                     "and switch on what you want.")
    if not plugin_governs_consent:
        steps.append(f"Consent comes from the skill installer ({paths.consent_file}), so the plugin's consent "
                     "settings are ignored. Run `hermes revenium consent adopt` to copy the installer's "
                     f"answers into the plugin settings, then change them with `hermes plugins config {PLUGIN}`.")
    elif granted != recorded:
        steps.append("Your consent settings changed. The change applies at the next turn or within a minute.")
    if needs_credentials and not credentials.complete:
        steps.append(f"Add {', '.join(credentials.missing)} with `hermes plugins config {PLUGIN}`.")
    url_problem = _api_url_problem(credentials.env.get("REVENIUM_API_URL", ""))
    if url_problem and not crontab_owner:
        steps.append(f"{url_problem} Use the full base URL, for example https://api.revenium.ai{API_BASE_PATH}, "
                     f"with `hermes plugins config {PLUGIN}`.")
    if wants_revenium and missing:
        steps.append(f"Install {', '.join(missing)} and make sure Hermes can find it on PATH.")
    if legacy_hooks:
        steps.append("The skill's shell hooks in config.yaml handle budgets and tool capture. "
                     "Check them with scripts/hooks-status.sh.")
    if legacy_classifier:
        steps.append("The revenium-classifier plugin is also enabled and does the classification. "
                     "Disable one of the two to avoid confusion.")
    blocked = wants_revenium and (bool(missing) or (needs_credentials and not credentials.complete))
    return {
        "ready": any(granted.values()) and not blocked,
        "hermesHome": str(paths.hermes_home),
        "stateDir": str(paths.state_dir),
        "consent": granted,
        "consentSource": "plugin settings" if plugin_governs_consent else "skill installer",
        "credentials": credentials.redacted(),
        "credentialsUsed": not crontab_owner,
        "missingTools": missing,
        "owners": {
            "classification": "revenium-classifier plugin" if legacy_classifier else PLUGIN,
            "hooks": "config.yaml shell hooks" if legacy_hooks else PLUGIN,
            "pipeline": "crontab" if crontab_owner else PLUGIN,
        },
        "lastRun": _describe_run(runtime),
        "nextSteps": steps,
    }


def _api_url_problem(api_url: str) -> str:
    if not api_url:
        return ""
    try:
        path = urlparse(api_url).path
    except ValueError:
        return "The Revenium API URL is not a valid URL, so every call will fail."
    if path.rstrip("/").endswith(API_BASE_PATH):
        return ""
    return f"The Revenium API URL has no {API_BASE_PATH} path, so every call will fail with \"Resource not found\"."


def _describe_run(runtime: dict) -> str:
    started = runtime.get("lastTickStartedAt")
    if not isinstance(started, (int, float)):
        return "no run yet. The first one starts a few seconds after Hermes handles a turn."
    age = int(time.time() - started)
    outcome = runtime.get("lastTickOutcome") or "unknown"
    reason = runtime.get("lastSkipReason") or ""
    return f"{age}s ago: {outcome}" + (f" ({reason})" if reason else "")


def render_report(report: dict, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(report, indent=2, sort_keys=True)
    lines = [f"Revenium for Hermes ({'ready' if report['ready'] else 'needs attention'})",
             f"  State: {report['stateDir']}",
             f"  Consent (from {report['consentSource']}):"]
    lines += [f"    {name:<17} {'on' if on else 'off'}" for name, on in report["consent"].items()]
    lines.append("  Credentials:" if report["credentialsUsed"]
                 else "  Credentials (not used, the crontab runs reporting):")
    lines += [f"    {name:<19} {state}" for name, state in report["credentials"].items()]
    lines.append(f"  Missing tools: {', '.join(report['missingTools']) or 'none'}")
    lines.append("  Owners: " + ", ".join(f"{k} by {v}" for k, v in report["owners"].items()))
    lines.append(f"  Last reporting run: {report['lastRun']}")
    if report["nextSteps"]:
        lines.append("  Next:")
        lines += [f"    - {step}" for step in report["nextSteps"]]
    return "\n".join(lines)
