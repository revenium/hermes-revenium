"""Consent gates in the skill's scripts, and the installer's consent migration.

Each test runs the real scripts against a temporary Hermes home with a fake
`revenium` CLI first on PATH. The fake records its argv, so "no call" means
the script never reached the network layer.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests._compat_helpers import build_state_db, seed_user_ids

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "revenium"
SCRIPTS = SKILL / "scripts"
# The legacy installers live outside the catalog subdir; a clone install puts
# them back next to common.sh in the installed bundle.
INSTALLER = ROOT / "installer"
MOVED_INSTALLERS = {"install.sh", "install-hooks.sh", "install-cron.sh", "install-plugin.sh",
                    "uninstall-hooks.sh", "uninstall-cron.sh"}
ALL = {"collectUsage": True, "classifyTasks": True, "reportToRevenium": True, "attributeSubscribers": True,
       "enforceBudgets": True, "estimateJobValue": False}
NONE = {name: False for name in ALL}


class ScriptHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="revenium-gates-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / ".hermes"
        self.state = self.home / "state" / "revenium"
        self.state.mkdir(parents=True)
        # $HOME/.local/bin is the one place ensure_path cannot shadow: it is
        # prepended last, so it ends up first. Anywhere else, a real revenium
        # CLI on the host would run with the host's real credentials.
        self.bin = self.tmp / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.cli_log = self.tmp / "revenium-calls.log"
        fake = self.bin / "revenium"
        fake.write_text(f'#!/bin/bash\necho "$*" >> "{self.cli_log}"\nexit 0\n')
        fake.chmod(0o755)
        resolved = subprocess.run(
            ["bash", "-c", 'source "$1/common.sh"; ensure_path; command -v revenium', "_", str(SCRIPTS)],
            capture_output=True, text=True, env=self.env()).stdout.strip()
        if resolved != str(fake):
            raise RuntimeError(f"scripts would run {resolved!r}, not the fake CLI; refusing to continue")

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("REVENIUM_", "HERMES_"))}
        env.update(HOME=str(self.tmp), HERMES_HOME=str(self.home), REVENIUM_STATE_DIR=str(self.state),
                   PATH=f"{self.bin}:/usr/bin:/bin")
        env.update(extra)
        return env

    def consent(self, record):
        (self.state / "consent.json").write_text(json.dumps(record))

    def run_script(self, name, stdin="", args=(), **env):
        script = (INSTALLER if name in MOVED_INSTALLERS else SCRIPTS) / name
        return subprocess.run(["bash", str(script), *args], input=stdin, capture_output=True,
                              text=True, env=self.env(**env), timeout=120)

    def cli_calls(self):
        return self.cli_log.read_text().splitlines() if self.cli_log.exists() else []


class ReportingGateTests(ScriptHarness):
    def ended_session(self):
        build_state_db(self.home / "state.db", [{
            "id": "s1", "model": "claude-sonnet-4-6", "source": "cli", "input_tokens": 100,
            "output_tokens": 50, "cache_read": 0, "cache_write": 0, "reasoning": 0,
            "estimated_cost": "0", "api_calls": 1, "started_at": 1715514000.0,
            "ended_at": 1715514000.0, "billing_provider": "anthropic"}])

    def queue_records(self):
        (self.state / "tool-events").mkdir(exist_ok=True)
        tool = self.state / "tool-events" / "s1.jsonl"
        tool.write_text('{"sid":"s1","ts":1700000000,"tool":"terminal","tool_call_id":"t1",'
                        '"duration_ms":5,"success":true,"error":null,"sid_source":"payload"}\n')
        (self.state / "api-events").mkdir(exist_ok=True)
        api = self.state / "api-events" / "s1.jsonl"
        api.write_text('{"session_id":"s1","api_request_id":"r1"}\n')
        return tool.read_text(), api.read_text()

    GATED_STAGES = (
        ("hermes-report.sh", "reportToRevenium"),
        ("tool-event-report.sh", "reportToRevenium"),
        ("api-event-report.sh", "reportToRevenium"),
        ("outcome-metrics-report.sh", "reportToRevenium"),
        ("guardrail-check.sh", "enforceBudgets"),
    )

    def test_each_stage_stands_down_when_only_its_own_capability_is_off(self):
        self.queue_records()
        self.ended_session()
        (self.state / "config.json").write_text('{"ruleIds": ["r1"]}')
        for script, capability in self.GATED_STAGES:
            with self.subTest(script=script):
                self.cli_log.unlink(missing_ok=True)
                self.consent(ALL)
                self.run_script(script)
                self.assertNotEqual([], self.cli_calls(), f"{script} never reaches the CLI with this fixture")

                self.cli_log.unlink(missing_ok=True)
                self.consent({**ALL, capability: False})
                result = self.run_script(script)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([], self.cli_calls())
                self.assertIn(f"consent: {capability} is not granted",
                              (self.state / "revenium-metering.log").read_text())

    def test_a_paused_tool_event_queue_is_kept_for_later(self):
        tool_before, _ = self.queue_records()
        self.consent({**ALL, "reportToRevenium": False})
        self.run_script("tool-event-report.sh")
        self.assertEqual(tool_before, (self.state / "tool-events" / "s1.jsonl").read_text())
        self.assertFalse((self.state / "revenium-tool-events.ledger").exists())

    def test_the_same_reporters_reach_the_cli_once_reporting_is_granted(self):
        self.queue_records()
        self.ended_session()
        self.consent(ALL)
        self.run_script("tool-event-report.sh")
        self.run_script("hermes-report.sh")
        calls = self.cli_calls()
        self.assertTrue(any(call.startswith("meter tool-event --tool-id terminal") for call in calls), calls)
        self.assertTrue(any(call.startswith("meter completion") for call in calls), calls)

    def test_who_prompted_hermes_ships_only_with_subscriber_consent(self):
        build_state_db(self.home / "state.db", [{
            "id": "s1", "model": "claude-sonnet-4-6", "source": "slack", "input_tokens": 100,
            "output_tokens": 50, "cache_read": 0, "cache_write": 0, "reasoning": 0,
            "estimated_cost": "0", "api_calls": 1, "started_at": 1715514000.0,
            "ended_at": 1715514000.0, "billing_provider": "anthropic"}])
        seed_user_ids(self.home / "state.db", {"s1": "U02C12JG78F"})
        (self.bin / "revenium").write_text(
            f'#!/bin/bash\nif [[ "$*" == *--help* ]]; then echo "  --subscriber-id string"; fi\n'
            f'echo "$*" >> "{self.cli_log}"\nexit 0\n')

        self.consent({**ALL, "attributeSubscribers": False})
        self.run_script("hermes-report.sh")
        completions = [c for c in self.cli_calls() if c.startswith("meter completion --model")]
        self.assertEqual(1, len(completions), self.cli_calls())
        self.assertNotIn("--subscriber-id", completions[0])

        (self.state / "revenium-hermes.ledger").unlink()
        self.cli_log.unlink()
        self.consent(ALL)
        self.run_script("hermes-report.sh")
        completions = [c for c in self.cli_calls() if c.startswith("meter completion --model")]
        self.assertIn("--subscriber-id slack:U02C12JG78F", completions[0])

    def test_a_paused_reporter_logs_its_reason_once_not_every_tick(self):
        self.consent(NONE)
        for _ in range(3):
            self.run_script("tool-event-report.sh")
        log = (self.state / "revenium-metering.log").read_text()
        self.assertEqual(1, log.count("consent: reportToRevenium is not granted"))
        self.consent(ALL)
        self.run_script("tool-event-report.sh")
        self.consent(NONE)
        self.run_script("tool-event-report.sh")
        log = (self.state / "revenium-metering.log").read_text()
        self.assertEqual(2, log.count("consent: reportToRevenium is not granted"))

    def test_missing_or_malformed_consent_grants_nothing(self):
        check = 'source "$1/common.sh"; for c in reportToRevenium enforceBudgets; do consent_granted "$c" && echo "$c"; done; true'
        cases = {"missing": None, "garbage": "not json", "string": '{"reportToRevenium": "true"}',
                 "number": '{"reportToRevenium": 1, "enforceBudgets": 1}', "list": "[true]",
                 "granted": '{"reportToRevenium": true, "enforceBudgets": false}'}
        seen = {}
        for name, body in cases.items():
            path = self.state / "consent.json"
            if body is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(body)
            out = subprocess.run(["bash", "-c", check, "_", str(SCRIPTS)], capture_output=True,
                                 text=True, env=self.env())
            seen[name] = out.stdout.split()
        self.assertEqual({"missing": [], "garbage": [], "string": [], "number": [], "list": [],
                          "granted": ["reportToRevenium"]}, seen)


class HookGateTests(ScriptHarness):
    def halt(self):
        (self.state / "guardrail-status.json").write_text(json.dumps({
            "halted": True, "rules": [],
            "haltedRule": {"name": "daily", "metricType": "TOTAL_COST", "windowType": "DAILY",
                           "currentValue": 12, "hardLimit": 10}}))

    def test_pre_tool_call_blocks_on_a_halt_only_with_enforcement_consent(self):
        self.halt()
        payload = json.dumps({"session_id": "s1", "tool_name": "terminal"})
        self.consent({**ALL, "enforceBudgets": False})
        self.assertEqual({}, json.loads(self.run_script("pre_tool_call.sh", payload).stdout))
        self.consent(ALL)
        self.assertEqual("block", json.loads(self.run_script("pre_tool_call.sh", payload).stdout)["action"])

    def test_pre_llm_call_injects_the_halt_only_with_enforcement_consent(self):
        self.halt()
        self.consent({**ALL, "enforceBudgets": False})
        self.assertEqual({}, json.loads(self.run_script("pre_llm_call.sh", "{}").stdout))
        self.consent(ALL)
        self.assertIn("context", json.loads(self.run_script("pre_llm_call.sh", "{}").stdout))

    def test_post_tool_call_records_a_tool_event_only_with_collection_consent(self):
        payload = json.dumps({"session_id": "s1", "tool_name": "terminal", "extra": {"tool_call_id": "t1"}})
        self.consent({**ALL, "collectUsage": False})
        self.run_script("post_tool_call.sh", payload)
        self.assertFalse((self.state / "tool-events" / "s1.jsonl").exists())
        self.consent(ALL)
        self.run_script("post_tool_call.sh", payload)
        self.assertEqual("terminal", json.loads((self.state / "tool-events" / "s1.jsonl").read_text())["tool"])

    def warn_band(self):
        (self.state / "guardrail-status.json").write_text(json.dumps({"halted": False, "rules": [{
            "ruleId": "r1", "name": "daily", "state": "warn", "metricType": "TOTAL_COST",
            "windowType": "DAILY", "currentValue": 9, "hardLimit": 10}]}))
        self.consent(ALL)

    def warn_flags(self):
        return sorted(p.name for p in (self.state / "markers" / ".warn").glob("*.flag"))

    def test_the_warn_band_rate_limits_on_the_payload_session_id(self):
        self.warn_band()
        result = self.run_script("pre_tool_call.sh", '{"tool_name": "terminal", "session_id": "sess-42"}')
        self.assertEqual({}, json.loads(result.stdout))
        self.assertIn("Guardrail warn: rule 'daily' (TOTAL_COST, DAILY): 9 of 10 hard-limit.", result.stderr)
        self.assertEqual(["sess-42__r1.flag"], self.warn_flags())

    def test_a_triple_quote_in_the_payload_cannot_run_code_in_the_warn_band(self):
        self.warn_band()
        planted = self.tmp / "planted"
        payload = ('{"tool_name": "terminal", "session_id": "x\'\'\'+'
                   f'__import__(\'pathlib\').Path(\'{planted}\').touch()+\'\'\'"}}')
        result = self.run_script("pre_tool_call.sh", payload)
        self.assertEqual({}, json.loads(result.stdout))
        self.assertFalse(planted.exists())
        self.assertEqual(["unresolved-session__r1.flag"], self.warn_flags())


class PluginStatusTests(ScriptHarness):
    def install_catalog_plugin(self):
        plugin = self.home / "plugins" / "revenium"
        plugin.mkdir(parents=True)
        (plugin / "plugin.yaml").write_text("name: revenium\n")
        (self.home / "config.yaml").write_text("plugins:\n  enabled:\n    - revenium\n")

    def registered(self):
        self.run_script("plugin-status.sh")
        return json.loads((self.state / "plugin-status.json").read_text())["registered"]

    def test_the_catalog_plugin_counts_as_the_classifier_when_classification_is_granted(self):
        self.install_catalog_plugin()
        self.consent(ALL)
        self.assertTrue(self.registered())

    def test_classification_off_means_no_classifier_so_the_reporter_does_not_wait(self):
        self.install_catalog_plugin()
        self.consent({**ALL, "classifyTasks": False})
        self.assertFalse(self.registered())


class CronHeartbeatTests(ScriptHarness):
    def test_only_a_crontab_run_writes_the_heartbeat(self):
        self.consent(NONE)
        self.run_script("cron.sh", REVENIUM_CRON_RUNNER="plugin")
        self.assertFalse((self.state / "cron-heartbeat").exists())
        self.run_script("cron.sh")
        self.assertRegex((self.state / "cron-heartbeat").read_text().strip(), r"^\d{10}$")


class LegacyEnvFileTests(ScriptHarness):
    """The crontab install's env file is a shell file. A plugin tick carries
    credentials from Hermes, so it must never evaluate that file."""

    def plant_env_file(self):
        self.ran = self.tmp / "env-file-ran"
        (self.state / "env").write_text(f'touch "{self.ran}"\nREVENIUM_API_KEY=from-env-file\n')
        key_log = self.tmp / "keys.log"
        fake = self.bin / "revenium"
        fake.write_text(f'#!/bin/bash\necho "$REVENIUM_API_KEY" >> "{key_log}"\nexit 0\n')
        fake.chmod(0o755)
        self.consent(ALL)
        return key_log

    def test_a_plugin_tick_never_evaluates_the_env_file_or_takes_its_credentials(self):
        key_log = self.plant_env_file()
        self.run_script("cron.sh", REVENIUM_CRON_RUNNER="plugin", REVENIUM_API_KEY="from-hermes")
        self.assertFalse(self.ran.exists())
        keys = key_log.read_text().splitlines()
        self.assertNotEqual([], keys)
        self.assertEqual({"from-hermes"}, set(keys))

    def test_a_crontab_tick_still_applies_the_env_file(self):
        key_log = self.plant_env_file()
        self.run_script("cron.sh", REVENIUM_API_KEY="from-crontab-line")
        self.assertTrue(self.ran.exists())
        keys = key_log.read_text().splitlines()
        self.assertNotEqual([], keys)
        self.assertEqual({"from-env-file"}, set(keys))


class AlertMigrationGateTests(ScriptHarness):
    def migration_calls(self):
        return [call for call in self.cli_calls() if call.startswith("alerts budget list")]

    def test_the_legacy_alert_migration_runs_only_with_enforcement_consent(self):
        (self.state / "config.json").write_text('{"alertId": "a1"}')
        self.consent({**ALL, "enforceBudgets": False})
        self.run_script("cron.sh")
        self.assertEqual([], self.migration_calls())
        self.consent(ALL)
        self.run_script("cron.sh")
        self.assertNotEqual([], self.migration_calls(), self.cli_calls())


class InstallerConsentTests(ScriptHarness):
    def test_ensure_without_a_terminal_or_flags_exits_3_and_writes_nothing(self):
        result = self.run_script("consent.sh", args=("ensure",))
        self.assertEqual(3, result.returncode)
        self.assertIn("Nothing was changed", result.stderr)
        self.assertFalse((self.state / "consent.json").exists())

    def test_ensure_records_every_capability_from_flags_privately(self):
        result = self.run_script("consent.sh", args=("ensure", "--grant", "all", "--deny", "estimateJobValue"))
        self.assertEqual(0, result.returncode, result.stderr)
        record = json.loads((self.state / "consent.json").read_text())
        self.assertEqual(ALL, {k: record[k] for k in ALL})
        self.assertEqual("installer", record["source"])
        self.assertEqual(0o600, (self.state / "consent.json").stat().st_mode & 0o777)

    def test_ensure_rejects_an_unknown_capability_without_writing(self):
        result = self.run_script("consent.sh", args=("ensure", "--grant", "reportToRevenium,telemetry"))
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.state / "consent.json").exists())

    def make_profiles(self):
        for name in ("work", "home"):
            (self.home / "profiles" / name).mkdir(parents=True)
        return {"default": self.home, "work": self.home / "profiles" / "work",
                "home": self.home / "profiles" / "home"}

    def recorded(self, home):
        path = home / "state" / "revenium" / "consent.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_consent_only_records_every_profile_with_all_profiles_and_changes_nothing_else(self):
        homes = self.make_profiles()
        result = self.run_script("install.sh", args=("--all-profiles", "--consent-only", "--non-interactive",
                                                     "--grant", "all", "--deny", "estimateJobValue"))
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        for name, home in homes.items():
            record = self.recorded(home)
            self.assertEqual((True, False), (record["reportToRevenium"], record["estimateJobValue"]), name)
            self.assertFalse((home / "config.yaml").exists(), name)
            self.assertFalse((home / "plugins").exists(), name)
        self.assertEqual([], self.cli_calls())

    def test_the_fleet_consent_loop_leaves_stdin_to_consent_sh_so_it_can_prompt(self):
        self.make_profiles()
        scripts = self.tmp / "bundle-copy" / "scripts"
        shutil.copytree(SCRIPTS, scripts)
        for installer in INSTALLER.glob("*.sh"):
            shutil.copy2(installer, scripts / installer.name)
        seen = self.tmp / "stdin-seen"
        (scripts / "consent.sh").write_text(
            f'#!/bin/bash\nprintf "%s|%s\\n" "${{HERMES_HOME##*/}}" "$(cat)" >> "{seen}"\n')
        result = subprocess.run(["bash", str(scripts / "install.sh"), "--all-profiles", "--consent-only",
                                 "--non-interactive"], capture_output=True, text=True, env=self.env(),
                                stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        lines = seen.read_text().splitlines()
        self.assertEqual([".hermes|", "home|", "work|"], sorted(lines))

    def test_consent_only_with_profile_records_only_that_profile(self):
        homes = self.make_profiles()
        result = self.run_script("install.sh", args=("--profile", "work", "--consent-only", "--non-interactive",
                                                     "--grant", "all"))
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIs(True, self.recorded(homes["work"])["enforceBudgets"])
        self.assertIsNone(self.recorded(homes["home"]))
        self.assertIsNone(self.recorded(homes["default"]))

    def test_root_installer_refuses_without_consent_and_leaves_the_installed_skill(self):
        installed = self.home / "skills" / "revenium"
        (installed / "scripts").mkdir(parents=True)
        (installed / "scripts" / "cron.sh").write_text("# the previously installed version\n")
        result = subprocess.run(["bash", str(ROOT / "install.sh"), "--non-interactive"], capture_output=True,
                                text=True, env=self.env(), stdin=subprocess.DEVNULL, timeout=120)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("The installed skill was not changed", result.stderr)
        self.assertEqual("# the previously installed version\n", (installed / "scripts" / "cron.sh").read_text())
        self.assertEqual([], self.cli_calls())

    def test_bootstrap_without_a_runtime_records_nothing_and_leaves_the_installed_skill(self):
        repo = self.tmp / "repo"
        shutil.copytree(SKILL, repo / "skills" / "revenium", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(INSTALLER, repo / "installer")
        git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "init.defaultBranch=main"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "rc"]):
            subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)
        installed = self.home / "skills" / "revenium"
        (installed / "references").mkdir(parents=True)
        shutil.copy(SKILL / "references" / "bootstrap.sh", installed / "references" / "bootstrap.sh")
        (installed / "scripts").mkdir()
        (installed / "scripts" / "cron.sh").write_text("# old\n")
        result = subprocess.run(["bash", str(installed / "references" / "bootstrap.sh"), "--non-interactive"],
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120,
                                env=self.env(REVENIUM_SKILL_REPO=str(repo)))
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("Nothing was downloaded or changed", result.stderr)
        self.assertEqual("# old\n", (installed / "scripts" / "cron.sh").read_text())
        self.assertEqual(["cron.sh"], sorted(p.name for p in (installed / "scripts").iterdir()))
        self.assertFalse((installed / "plugins").exists())
        self.assertFalse((self.state / "consent.json").exists())
        self.assertEqual([], self.cli_calls())


class PluginGovernedConsentTests(ScriptHarness):
    def plugin_record(self):
        self.consent({**ALL, "source": "plugin"})
        return (self.state / "consent.json").read_bytes()

    def test_set_and_ensure_refuse_on_a_plugin_record_and_change_nothing(self):
        before = self.plugin_record()
        for args in (("set", "--grant", "all"), ("ensure", "--grant", "all")):
            with self.subTest(args=args):
                result = self.run_script("consent.sh", args=args)
                self.assertEqual(4, result.returncode, result.stderr)
                self.assertIn("hermes plugins config revenium", result.stderr)
                self.assertIn("--force-installer", result.stderr)
                self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_status_still_reads_a_plugin_record(self):
        self.plugin_record()
        self.assertEqual(0, self.run_script("consent.sh", args=("status",)).returncode)

    def test_force_installer_hands_the_record_back(self):
        self.plugin_record()
        result = self.run_script("consent.sh", args=("set", "--force-installer", "--grant", "all"))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("installer", json.loads((self.state / "consent.json").read_text())["source"])

    def test_force_installer_rewrites_a_complete_record_even_when_no_answer_changes(self):
        self.plugin_record()
        result = self.run_script("consent.sh", args=("ensure", "--force-installer"))
        self.assertEqual(0, result.returncode, result.stderr)
        record = json.loads((self.state / "consent.json").read_text())
        self.assertEqual(("installer", ALL), (record["source"], {k: record[k] for k in ALL}))

    def test_the_installer_passes_force_installer_through_to_consent(self):
        before = self.plugin_record()
        args = ("--consent-only", "--non-interactive", "--grant", "all")
        refused = self.run_script("install.sh", args=args)
        self.assertNotEqual(0, refused.returncode)
        self.assertEqual(before, (self.state / "consent.json").read_bytes())
        handed_back = self.run_script("install.sh", args=(*args, "--force-installer"))
        self.assertEqual(0, handed_back.returncode, handed_back.stdout + handed_back.stderr)
        self.assertEqual("installer", json.loads((self.state / "consent.json").read_text())["source"])


class ClearHaltPathTests(ScriptHarness):
    HALTED = {"halted": True, "rules": [],
              "haltedRule": {"name": "daily", "metricType": "TOTAL_COST", "windowType": "DAILY",
                             "currentValue": 12, "hardLimit": 10}}

    def copy_skill_to(self, destination):
        shutil.copytree(SKILL, destination, ignore=shutil.ignore_patterns("__pycache__", "test-payloads"))
        return destination

    def pre_llm_context(self, location):
        (self.state / "guardrail-status.json").write_text(json.dumps(self.HALTED))
        self.consent(ALL)
        out = subprocess.run(["bash", str(location / "scripts" / "pre_llm_call.sh")], input="{}",
                             capture_output=True, text=True, env=self.env(), timeout=120).stdout
        return json.loads(out)["context"]

    def test_a_plugin_install_names_the_clear_halt_script_where_it_really_is(self):
        copy = self.copy_skill_to(self.home / "plugins" / "revenium")
        context = self.pre_llm_context(copy)
        self.assertIn(f"`bash {copy}/scripts/clear-halt.sh`", context)
        self.assertNotIn("~/.hermes/skills/revenium", context)

    def test_a_skill_install_keeps_the_halt_string_byte_identical(self):
        copy = self.copy_skill_to(self.home / "skills" / "revenium")
        self.assertIn("To resume: `bash ~/.hermes/skills/revenium/scripts/clear-halt.sh`",
                      self.pre_llm_context(copy))

    def test_the_halt_notification_names_the_real_script_on_a_plugin_install(self):
        copy = self.copy_skill_to(self.home / "plugins" / "revenium")
        hermes_log = self.tmp / "hermes-calls.log"
        # hermes send reads the message from stdin, so the fake records it too.
        (self.bin / "hermes").write_text(
            f'#!/bin/bash\nprintf \'%s\\n\' "$*" >> "{hermes_log}"\ncat >> "{hermes_log}"\nexit 0\n')
        (self.bin / "hermes").chmod(0o755)
        enforcement = json.dumps({"rules": [{
            "ruleId": 42, "name": "Engineering Budget", "metricType": "TOTAL_COST", "periodType": "MONTHLY",
            "groupBy": "ORGANIZATION", "currentValue": 102.5, "warnThreshold": 80.0, "threshold": 100.0,
            "breached": True, "warnBreached": True, "shadowMode": False}]})
        fake = self.bin / "revenium"
        fake.write_text(
            "#!/bin/bash\n"
            'for a in "$@"; do [[ "$a" == "--help" ]] && { echo "  --page int"; echo "  --page-size int"; exit 0; }; done\n'
            'case "$1 $2 $3" in\n'
            "  'config show'*) echo 'Team ID: 12802' ;;\n"
            f"  'guardrails enforcement-rules get') echo '{enforcement}' ;;\n"
            "  'guardrails budget-rules list') echo '[{\"id\": \"d5jng5\", \"name\": \"Engineering Budget\"}]' ;;\n"
            "  'guardrails enforcement-events list') echo '[{\"created\": \"2026-05-22T14:03:38Z\", "
            "\"rawDetails\": \"exceeded\"}]' ;;\n"
            "  *) exit 0 ;;\n"
            "esac\n")
        (self.state / "config.json").write_text(json.dumps({
            "ruleIds": ["d5jng5"], "autonomousMode": True, "notifyChannel": "slack", "notifyTarget": "ops"}))
        self.consent(ALL)
        result = subprocess.run(["bash", str(copy / "scripts" / "guardrail-check.sh")], capture_output=True,
                                text=True, env=self.env(), timeout=120)
        self.assertEqual(0, result.returncode, result.stderr)
        sent = hermes_log.read_text()
        # Delivered as written, without a model turn, with the text on stdin.
        self.assertEqual("send --to slack:ops --file - --quiet", sent.splitlines()[0])
        self.assertIn(f"To resume: bash {copy}/scripts/clear-halt.sh", sent)
        self.assertNotIn("~/.hermes/skills/revenium", sent)


class RefusedConsentLeavesNoStateTests(ScriptHarness):
    def fresh_home(self):
        home = self.tmp / "fresh" / ".hermes"
        return home, {"HERMES_HOME": str(home), "REVENIUM_STATE_DIR": str(home / "state" / "revenium")}

    def test_a_refused_ensure_creates_no_state_directory(self):
        home, env = self.fresh_home()
        result = self.run_script("consent.sh", args=("ensure",), **env)
        self.assertEqual(3, result.returncode)
        self.assertFalse((home / "state").exists())

    def test_a_refused_consent_only_install_creates_no_state_directory(self):
        home, env = self.fresh_home()
        result = self.run_script("install.sh", args=("--consent-only", "--non-interactive"), **env)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((home / "state").exists())

    def test_a_recorded_consent_still_creates_its_file(self):
        home, env = self.fresh_home()
        result = self.run_script("consent.sh", args=("ensure", "--grant", "all", "--deny", "estimateJobValue"),
                                 **env)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue((home / "state" / "revenium" / "consent.json").is_file())




class BudgetSetupMessageTests(ScriptHarness):
    """The setup message must say whether a rule was created or an existing one reused."""

    def fake_cli(self, existing_rules):
        rules = json.dumps(existing_rules)
        fake = self.bin / "revenium"
        fake.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            echo "$*" >> "{self.cli_log}"
            for a in "$@"; do [[ "$a" == "--help" ]] && exit 0; done
            case "$*" in
              "config show"*) echo "Team ID:    TEAM01" ;;
              *"budget-rules list"*) echo '{rules}' ;;
              *"budget-rules create"*) echo '{{"id": "NEW01"}}' ;;
              *) echo '{{}}' ;;
            esac
            """))
        fake.chmod(0o755)

    def setup_budget(self):
        return self.run_script("setup-guardrails.sh", args=("--hard-limit", "5", "--period", "DAILY"),
                               REVENIUM_TEAM_ID="TEAM01", REVENIUM_AGENT_NAME="Hermes")

    def test_an_adopted_rule_is_reported_as_reused_not_created(self):
        self.fake_cli([{"id": "OLD01", "name": "Existing", "windowType": "DAILY", "groupBy": None,
                        "filters": [{"dimension": "AGENT", "operator": "IS", "value": "Hermes"}]}])
        result = self.setup_budget()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Reusing existing rule OLD01. config.json updated.", result.stdout)
        self.assertNotIn("Created rule", result.stdout)
        self.assertFalse(any("budget-rules create" in call for call in self.cli_calls()))

    def test_a_new_rule_is_still_reported_as_created(self):
        self.fake_cli([])
        result = self.setup_budget()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Created rule NEW01. config.json updated.", result.stdout)
        self.assertNotIn("Reusing", result.stdout)


    def run_with_outcome_file(self, args, stdin="", **env):
        outcome = self.tmp / "outcome"
        env.setdefault("REVENIUM_TEAM_ID", "TEAM01")
        env.setdefault("REVENIUM_AGENT_NAME", "Hermes")
        result = self.run_script("setup-guardrails.sh", stdin=stdin, args=args,
                                 REVENIUM_SETUP_OUTCOME_FILE=str(outcome), **env)
        return result, outcome.read_text() if outcome.exists() else None

    def test_a_created_and_a_reused_rule_both_record_completed(self):
        for name, rules, said in (
                ("created", [], "Created rule NEW01."),
                ("reused", [{"id": "OLD01", "name": "Existing", "windowType": "DAILY", "groupBy": None,
                             "filters": [{"dimension": "AGENT", "operator": "IS", "value": "Hermes"}]}],
                 "Reusing existing rule OLD01.")):
            with self.subTest(name):
                self.fake_cli(rules)
                (self.state / "config.json").unlink(missing_ok=True)
                result, outcome = self.run_with_outcome_file(("--hard-limit", "5", "--period", "DAILY"))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn(said, result.stdout)
                self.assertEqual("completed", outcome)

    def test_cancelling_at_the_existing_rule_prompt_records_cancelled(self):
        self.fake_cli([])
        (self.state / "config.json").write_text(json.dumps({"ruleIds": ["OLD01"]}))
        result, outcome = self.run_with_outcome_file(("--interactive",), stdin="c\n")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Cancelled.", result.stdout)
        self.assertEqual("cancelled", outcome)

    def test_without_an_outcome_file_the_setup_behaves_as_before(self):
        self.fake_cli([])
        result = self.setup_budget()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Created rule NEW01. config.json updated.", result.stdout)
        self.assertNotIn("unbound variable", result.stderr)

    def test_an_exit_zero_that_set_up_nothing_leaves_the_outcome_file_empty(self):
        (self.state / "config.json").write_text("{}")
        outcome = self.tmp / "outcome"
        outcome.write_text("")
        help_result = self.run_script("setup-guardrails.sh", args=("--help",),
                                      REVENIUM_SETUP_OUTCOME_FILE=str(outcome))
        self.assertEqual(0, help_result.returncode, help_result.stderr)
        self.assertEqual("", outcome.read_text())
        fake = self.bin / "revenium"
        fake.write_text("#!/bin/bash\nexit 1\n")
        fake.chmod(0o755)
        result = self.run_script("setup-guardrails.sh", args=("--hard-limit", "5", "--period", "DAILY"),
                                 REVENIUM_TEAM_ID="TEAM01", REVENIUM_AGENT_NAME="Hermes",
                                 REVENIUM_SETUP_OUTCOME_FILE=str(outcome))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", outcome.read_text())


if __name__ == "__main__":
    unittest.main()
