"""The catalog plugin (skills/revenium as `revenium`) through its registered hooks.

Every test copies the plugin to <home>/plugins/revenium, the place a catalog
install puts it, with no skill installed and no installer run, and drives the
callbacks register() hands to Hermes. The model is a stand-in for ctx.llm; the
hook scripts run for real; no network is reachable from any path exercised.
"""
from __future__ import annotations

import contextvars
import importlib.util
import itertools
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests._log_helpers import captured_logs

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "revenium"
_PACKAGE_COUNTER = itertools.count()


# Secrets a Hermes process typically holds, and what the scripts need. The
# scripts get an allowlist of the host environment, so none of the first group
# may reach them or the programs they start.
HOST_SECRETS = {"OPENAI_API_KEY": "sk-host", "ANTHROPIC_API_KEY": "sk-ant-host",
                "GITHUB_TOKEN": "ghp-host", "AWS_SECRET_ACCESS_KEY": "aws-host"}
HOST_NEEDED = {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC", "HTTPS_PROXY": "http://proxy.invalid:3128",
               "no_proxy": "localhost", "SSL_CERT_FILE": "/etc/ssl/cert.pem",
               "REVENIUM_CRON_SETTLE_SECONDS": "42"}


def assert_allowlisted_env(test, env):
    test.assertEqual([], sorted(name for name in HOST_SECRETS if name in env))
    test.assertEqual(HOST_NEEDED, {name: env.get(name) for name in HOST_NEEDED})


class FakeLlm:
    def __init__(self, text: str = "code_review") -> None:
        self.text = text
        self.calls: list = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text=self.text, model="served-model")


class FakeCtx:
    def __init__(self, settings=None, plugins=(), llm=None) -> None:
        self.settings = dict(settings or {})
        self.hooks: dict = {}
        self.cli: dict = {}
        self.unload: list = []
        self.plugins = set(plugins)
        self.llm = llm
        self.profile_name = "default"
        self.set_calls: list = []

    def register_hook(self, name, callback):
        self.hooks.setdefault(name, []).append(callback)

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.cli[name] = (setup_fn, handler_fn)

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def set_config(self, key, value):
        self.set_calls.append((key, value))
        self.settings[key] = value

    def has_plugin(self, plugin_id):
        return plugin_id in self.plugins

    def on_unload(self, callback):
        self.unload.append(callback)

    def fire(self, hook, **kwargs):
        results = [callback(**kwargs) for callback in self.hooks[hook]]
        return results[0] if len(results) == 1 else results


class RecordingScheduler:
    created: list = []

    def __init__(self, paths, cron_script, plan, refresh=None):
        self.paths, self.cron_script, self.plan, self.refresh = paths, cron_script, plan, refresh
        self.started = self.stopped = False
        RecordingScheduler.created.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


ACTIVE_HOME = contextvars.ContextVar("revenium_test_active_home", default=None)


class ProfileCtx(FakeCtx):
    """Settings live per home and are read through the context-local home
    override, the way Hermes' get_config reads the profile bound to the
    current context. A thread with no binding sees the default home."""

    def __init__(self, settings=None, plugins=(), llm=None) -> None:
        super().__init__(settings, plugins, llm)
        self.default_home = None

    def get_config(self, key, default=None):
        home = ACTIVE_HOME.get() or self.default_home
        return self.settings.get(str(home), {}).get(key, default)


GRANT_ALL = {
    "collect_usage": True, "classify_tasks": True, "report_to_revenium": True,
    "enforce_budgets": True, "estimate_job_value": False,
}
CREDENTIALS = {"team_id": "team-1", "tenant_id": "tenant-1", "owner_id": "owner-1"}
SECRET = "rev-test-key-7f3a"
API_REQUEST = {"session_id": "s1", "api_request_id": "r1", "model": "m", "provider": "p",
               "started_at": 1_700_000_000.0, "ended_at": 1_700_000_001.5, "api_duration": 1.5,
               "usage": {"input_tokens": 10, "output_tokens": 5}}
CAPABILITIES = ("collectUsage", "classifyTasks", "reportToRevenium", "attributeSubscribers", "enforceBudgets",
                "estimateJobValue")


def manifest_list(key: str) -> list:
    """The items of a top-level YAML list in plugin.yaml (no PyYAML in stdlib)."""
    items, inside = [], False
    for line in (SKILL / "plugin.yaml").read_text().splitlines():
        if line.startswith(f"{key}:"):
            inside = True
            continue
        if inside:
            if line.startswith("  - "):
                items.append(line[4:].strip())
            elif line and not line.startswith(" "):
                break
    return items


class PluginHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="revenium-plugin-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "hermes"
        self.plugin_dir = self.home / "plugins" / "revenium"
        shutil.copytree(SKILL, self.plugin_dir, ignore=shutil.ignore_patterns("__pycache__", "test-payloads"))
        self.state = self.home / "state" / "revenium"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("REVENIUM_") and k != "HERMES_ACCEPT_HOOKS"}
        env["HERMES_HOME"] = str(self.home)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        RecordingScheduler.created = []

    def load(self, settings=None, plugins=(), llm=None, secret=SECRET, home=None, home_resolver=None,
             ctx_factory=FakeCtx, command_runner=None):
        name = f"revenium_catalog_under_test_{next(_PACKAGE_COUNTER)}"
        spec = importlib.util.spec_from_file_location(
            name, self.plugin_dir / "__init__.py", submodule_search_locations=[str(self.plugin_dir)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules) if k.startswith(name)])
        spec.loader.exec_module(module)
        ctx = ctx_factory(settings, plugins, llm)
        plugin_cls = sys.modules[f"{name}.revenium_hermes.plugin"].ReveniumPlugin
        extra = {"command_runner": command_runner} if command_runner else {}
        plugin = plugin_cls(ctx, self.plugin_dir, name,
                            get_secret=lambda key: secret if key == "REVENIUM_API_KEY" else None,
                            home_resolver=home_resolver or (lambda: home or self.home),
                            scheduler_factory=RecordingScheduler, **extra)
        plugin.register()
        return ctx, plugin, sys.modules[f"{name}.revenium_hermes.plugin"]

    def files_under(self, relative: str) -> list:
        base = self.state / relative
        return sorted(p.name for p in base.iterdir() if p.is_file()) if base.is_dir() else []

    def consent(self) -> dict:
        return json.loads((self.state / "consent.json").read_text())

    def write_halt(self, state=None):
        state = state or self.state
        state.mkdir(parents=True, exist_ok=True)
        (state / "guardrail-status.json").write_text(json.dumps({
            "halted": True,
            "haltedRule": {"name": "daily", "metricType": "TOTAL_COST", "windowType": "DAILY",
                           "currentValue": 12, "hardLimit": 10},
            "rules": [],
        }))


class RegistrationTests(PluginHarness):
    def test_manifest_declares_exactly_the_hooks_register_installs(self):
        ctx, _, _ = self.load()
        self.assertEqual(sorted(manifest_list("provides_hooks")), sorted(ctx.hooks))
        self.assertEqual(7, len(ctx.hooks))
        self.assertIn("revenium", ctx.cli)

    def test_register_starts_no_pipeline_and_writes_nothing(self):
        self.load(GRANT_ALL)
        self.assertEqual([], RecordingScheduler.created)
        self.assertFalse(self.state.exists())


class ConsentTests(PluginHarness):
    def fire_everything(self, ctx):
        ctx.fire("post_api_request", **API_REQUEST)
        ctx.fire("post_llm_call", session_id="s1", user_message="fix the failing test",
                 assistant_response="fixed the assertion")
        ctx.fire("post_tool_call", session_id="s1", tool_name="terminal", args={"command": "ls"},
                 result="ok", tool_call_id="t1")
        ctx.fire("on_session_end", session_id="s1", completed=True, interrupted=False)

    def test_fresh_install_records_nothing_and_calls_no_model(self):
        llm = FakeLlm()
        ctx, plugin, _ = self.load(llm=llm)
        self.fire_everything(ctx)
        self.assertEqual([], llm.calls)
        self.assertEqual([], self.files_under("api-events"))
        self.assertEqual([], self.files_under("tool-events"))
        self.assertEqual([], self.files_under("markers"))
        self.assertEqual([], self.files_under("markers/.ready"))
        self.assertEqual([False] * 6, [self.consent()[c] for c in CAPABILITIES])
        plan = RecordingScheduler.created[0].plan()
        self.assertFalse(plan.run)
        self.assertEqual("reporting and budget enforcement are off", plan.reason)

    def test_granted_consent_records_usage_tool_events_and_classification(self):
        llm = FakeLlm("code_review")
        ctx, _, _ = self.load({**GRANT_ALL, **CREDENTIALS}, llm=llm)
        self.fire_everything(ctx)
        self.assertEqual(["s1.jsonl"], self.files_under("api-events"))
        tool_record = json.loads((self.state / "tool-events" / "s1.jsonl").read_text().splitlines()[0])
        self.assertEqual(("terminal", "payload"), (tool_record["tool"], tool_record["sid_source"]))
        markers = [json.loads(l) for l in (self.state / "markers" / "s1.jsonl").read_text().splitlines()]
        pair = [(m["operation_type"], m["task_type"]) for m in markers if "task_type" in m][:2]
        self.assertEqual([("GUARDRAIL", "code_review"), ("CHAT", "code_review")], pair)
        self.assertEqual(["s1"], self.files_under("markers/.ready"))

    def test_classification_uses_the_public_llm_on_the_main_model_route(self):
        llm = FakeLlm("code_review")
        ctx, _, _ = self.load({"classify_tasks": True}, llm=llm)
        ctx.fire("post_llm_call", session_id="s1", user_message="review this diff",
                 assistant_response="two issues found")
        first = llm.calls[0]
        self.assertNotIn("task", first)
        self.assertNotIn("provider", first)
        self.assertNotIn("model", first)
        self.assertEqual("revenium-classification", first["purpose"])
        self.assertIn("review this diff", json.dumps(first["messages"]))

    def test_a_string_true_setting_grants_nothing(self):
        llm = FakeLlm()
        ctx, _, _ = self.load({"classify_tasks": "true", "collect_usage": 1}, llm=llm)
        self.fire_everything(ctx)
        self.assertEqual([], llm.calls)
        self.assertEqual([], self.files_under("markers"))
        self.assertEqual([], self.files_under("api-events"))
        self.assertIs(False, self.consent()["classifyTasks"])

    def test_a_hand_edited_string_true_in_the_consent_file_grants_nothing(self):
        self.state.mkdir(parents=True)
        (self.state / "consent.json").write_text(json.dumps(
            {"source": "installer", "classifyTasks": "true", "collectUsage": "yes"}))
        llm = FakeLlm()
        ctx, _, _ = self.load({}, llm=llm)
        self.fire_everything(ctx)
        self.assertEqual([], llm.calls)
        self.assertEqual([], self.files_under("markers"))
        self.assertEqual([], self.files_under("api-events"))
        self.assertEqual([], self.files_under("tool-events"))

    def test_revoking_classification_stops_new_markers_after_the_settings_snapshot_expires(self):
        llm = FakeLlm("code_review")
        ctx, _, module = self.load({"classify_tasks": True}, llm=llm)
        clock = [1_000_000.0]
        with mock.patch.object(module, "time", SimpleNamespace(time=lambda: clock[0])):
            ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
            ctx.settings["classify_tasks"] = False
            clock[0] += 6
            calls_before = len(llm.calls)
            ctx.fire("post_llm_call", session_id="s2", user_message="a", assistant_response="b")
        self.assertEqual(["s1.jsonl"], self.files_under("markers"))
        self.assertEqual(calls_before, len(llm.calls))
        self.assertIs(False, self.consent()["classifyTasks"])

    def test_installer_consent_survives_a_form_that_saves_every_switch_off(self):
        self.state.mkdir(parents=True)
        installer = {**{c: True for c in CAPABILITIES}, "estimateJobValue": False, "source": "installer"}
        (self.state / "consent.json").write_text(json.dumps(installer))
        ctx, _, _ = self.load({setting: False for setting in GRANT_ALL})
        ctx.fire("pre_llm_call", session_id="s1")
        self.assertEqual(installer, self.consent())

    def test_switching_a_plugin_consent_on_never_takes_over_an_installer_record(self):
        self.state.mkdir(parents=True)
        installer = {**{c: True for c in CAPABILITIES}, "source": "installer"}
        (self.state / "consent.json").write_text(json.dumps(installer))
        before = (self.state / "consent.json").read_bytes()
        ctx, _, _ = self.load({"classify_tasks": True})
        ctx.fire("pre_llm_call", session_id="s1")
        self.assertEqual(before, (self.state / "consent.json").read_bytes())


class ConsentOwnershipRaceTests(PluginHarness):
    def test_a_handback_inside_the_settings_cache_window_is_not_overwritten_by_the_next_hook(self):
        ctx, _, _ = self.load({"report_to_revenium": True})
        ctx.fire("pre_llm_call", session_id="s1")
        self.assertEqual("plugin", self.consent()["source"])
        installer = {**{c: False for c in CAPABILITIES}, "enforceBudgets": True,
                     "schemaVersion": 1, "source": "installer"}
        (self.state / "consent.json").write_text(json.dumps(installer))
        before = (self.state / "consent.json").read_bytes()
        ctx.fire("pre_llm_call", session_id="s1")
        self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_sync_consent_refuses_an_installer_record_unless_adoption_is_explicit(self):
        _, _, module = self.load({})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        paths = state.resolve_paths(self.home)
        self.state.mkdir(parents=True)
        (self.state / "consent.json").write_text(json.dumps({"enforceBudgets": True, "source": "installer"}))
        before = (self.state / "consent.json").read_bytes()
        self.assertFalse(state.sync_consent(paths, {"enforceBudgets": False}))
        self.assertEqual(before, (self.state / "consent.json").read_bytes())
        self.assertTrue(state.sync_consent(paths, {"enforceBudgets": False}, adopt_installer=True))
        self.assertEqual("plugin", self.consent()["source"])


class ConsentRefreshTests(PluginHarness):
    def test_the_schedulers_refresh_applies_a_switch_off_settings_change_to_consent_json(self):
        ctx, _, _ = self.load({**GRANT_ALL, **CREDENTIALS})
        ctx.fire("pre_llm_call", session_id="s1")
        self.assertIs(True, self.consent()["reportToRevenium"])
        ctx.settings["report_to_revenium"] = False
        RecordingScheduler.created[0].refresh()
        self.assertIs(False, self.consent()["reportToRevenium"])

    def test_the_refresh_leaves_an_installer_record_alone(self):
        self.state.mkdir(parents=True)
        installer = {**{c: True for c in CAPABILITIES}, "source": "installer"}
        (self.state / "consent.json").write_text(json.dumps(installer))
        ctx, _, _ = self.load({"report_to_revenium": False})
        ctx.fire("pre_llm_call", session_id="s1")
        RecordingScheduler.created[0].refresh()
        self.assertEqual(installer, self.consent())

    def test_the_refresh_writes_nothing_without_a_captured_context_for_the_home(self):
        _, plugin, module = self.load({"report_to_revenium": True})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        other = state.resolve_paths(self.tmp / "other")
        plugin._refresh_consent(other)
        self.assertFalse((self.tmp / "other").exists())


class ProfileIsolationTests(PluginHarness):
    def multiplexed(self, per_home):
        default, work = self.home, self.tmp / "work"
        ctx, plugin, module = self.load(
            {str(default): per_home["default"], str(work): per_home["work"]}, ctx_factory=ProfileCtx,
            home_resolver=lambda: ACTIVE_HOME.get() or default)
        ctx.default_home = default
        return ctx, plugin, module, default, work

    def turn_in(self, ctx, home):
        def run():
            ACTIVE_HOME.set(home)
            ctx.fire("pre_llm_call", session_id="s1")
        contextvars.copy_context().run(run)

    def plan_from_a_fresh_thread(self, scheduler):
        out = []
        thread = threading.Thread(target=lambda: out.append(scheduler.plan()))
        thread.start()
        thread.join()
        return out[0]

    def test_a_profiles_tick_reads_that_profiles_settings_never_the_defaults(self):
        ctx, _, module, default, work = self.multiplexed(
            {"default": {**GRANT_ALL, **CREDENTIALS}, "work": {}})
        self.turn_in(ctx, work)
        scheduler = RecordingScheduler.created[0]
        self.assertEqual(work, scheduler.paths.hermes_home)
        with mock.patch.object(module, "missing_tools", return_value=[]):
            plan = self.plan_from_a_fresh_thread(scheduler)
        self.assertFalse(plan.run)
        work_consent = json.loads((work / "state" / "revenium" / "consent.json").read_text())
        self.assertEqual([False] * 6, [work_consent[c] for c in CAPABILITIES])
        self.assertFalse((default / "state" / "revenium" / "consent.json").exists())

    def test_a_tick_with_no_turn_in_its_profile_waits_and_writes_nothing(self):
        _, plugin, module = self.load({})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        other = state.resolve_paths(self.tmp / "other")
        plan = plugin._plan(other)
        self.assertEqual((False, "waiting for a turn in this profile"), (plan.run, plan.reason))
        self.assertFalse((self.tmp / "other").exists())

    def test_a_captured_context_that_resolves_to_another_home_fails_closed(self):
        ctx, plugin, _, default, work = self.multiplexed(
            {"default": {**GRANT_ALL, **CREDENTIALS}, "work": {}})
        self.turn_in(ctx, work)
        consent_file = work / "state" / "revenium" / "consent.json"
        before = consent_file.read_bytes()

        def capture_default():
            ACTIVE_HOME.set(default)
            return contextvars.copy_context()
        plugin._contexts[str(work)] = contextvars.copy_context().run(capture_default)
        plan = RecordingScheduler.created[0].plan()
        self.assertEqual((False, "waiting for a turn in this profile"), (plan.run, plan.reason))
        self.assertEqual(before, consent_file.read_bytes())

    def test_credentials_added_while_the_gateway_is_idle_reach_the_next_tick(self):
        ctx, _, module = self.load({"report_to_revenium": True})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=[]):
            self.assertFalse(RecordingScheduler.created[0].plan().run)
            ctx.settings.update(CREDENTIALS)
            plan = RecordingScheduler.created[0].plan()
        self.assertTrue(plan.run)
        self.assertEqual("team-1", plan.env["REVENIUM_TEAM_ID"])
        self.assertEqual(SECRET, plan.env["REVENIUM_API_KEY"])


class ConsentAdoptionTests(PluginHarness):
    MIXED = {"collectUsage": True, "classifyTasks": False, "reportToRevenium": "true",
             "enforceBudgets": True, "estimateJobValue": False, "source": "installer"}

    def write_record(self, record):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "consent.json").write_text(json.dumps(record))
        return (self.state / "consent.json").read_bytes()

    def adopt(self, ctx):
        with mock.patch("builtins.print") as printed:
            code = ctx.cli["revenium"][1](SimpleNamespace(action="consent", target="adopt"))
        return code, "\n".join(str(c.args[0]) for c in printed.call_args_list)

    def test_adopt_copies_the_installers_answers_into_settings_and_hands_over_the_record(self):
        self.write_record(self.MIXED)
        ctx, _, _ = self.load({})
        code, _ = self.adopt(ctx)
        self.assertEqual(0, code)
        expected = {"collect_usage": True, "classify_tasks": False, "report_to_revenium": False,
                    "attribute_subscribers": False, "enforce_budgets": True, "estimate_job_value": False}
        self.assertEqual(expected, {k: ctx.settings[k] for k in expected})
        self.assertTrue(all(isinstance(ctx.settings[k], bool) for k in expected))
        record = self.consent()
        self.assertEqual("plugin", record["source"])
        self.assertEqual([True, False, False, False, True, False], [record[c] for c in CAPABILITIES])
        ctx.fire("pre_llm_call", session_id="s1")
        after = self.consent()
        self.assertEqual([record[c] for c in CAPABILITIES], [after[c] for c in CAPABILITIES])
        self.assertEqual("plugin", after["source"])

    def test_adopting_a_record_the_plugin_already_governs_changes_nothing(self):
        ctx, _, _ = self.load({"collect_usage": True})
        ctx.fire("pre_llm_call", session_id="s1")
        before = (self.state / "consent.json").read_bytes()
        code, _ = self.adopt(ctx)
        self.assertEqual(0, code)
        self.assertEqual([], ctx.set_calls)
        self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_adopting_with_nothing_to_adopt_fails_and_writes_nothing(self):
        ctx, _, _ = self.load({})
        code, out = self.adopt(ctx)
        self.assertNotEqual(0, code)
        self.assertIn("hermes plugins config revenium", out)
        self.assertFalse(self.state.exists())
        self.write_record({})
        (self.state / "consent.json").write_text("{not json")
        code, _ = self.adopt(ctx)
        self.assertNotEqual(0, code)
        self.assertEqual("{not json", (self.state / "consent.json").read_text())
        self.assertEqual([], ctx.set_calls)

    def test_a_settings_write_that_fails_leaves_the_installer_record_in_force(self):
        before = self.write_record(self.MIXED)
        ctx, _, _ = self.load({})

        def refuse(key, value):
            raise RuntimeError("config is read-only")
        ctx.set_config = refuse
        code, out = self.adopt(ctx)
        self.assertNotEqual(0, code)
        self.assertIn("config is read-only", out)
        self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_a_ctx_without_set_config_cannot_adopt_and_leaves_the_record(self):
        before = self.write_record(self.MIXED)
        ctx, _, _ = self.load({})
        ctx.set_config = None
        code, _ = self.adopt(ctx)
        self.assertNotEqual(0, code)
        self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_any_other_consent_target_prints_usage_and_exits_2(self):
        ctx, _, _ = self.load({})
        with mock.patch("builtins.print") as printed:
            code = ctx.cli["revenium"][1](SimpleNamespace(action="consent", target="revoke"))
        self.assertEqual(2, code)
        self.assertIn("consent adopt", str(printed.call_args_list[0].args[0]))


class ImmediateRevocationTests(PluginHarness):
    """The clock stays frozen in every test: a revocation must not wait for a cache to expire."""

    def frozen(self, module):
        return mock.patch.object(module, "time", SimpleNamespace(time=lambda: 1_000_000.0))

    def api_lines(self):
        path = self.state / "api-events" / "s1.jsonl"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def fire_api(self, ctx, request_id):
        ctx.fire("post_api_request", **{**API_REQUEST, "api_request_id": request_id})

    def test_switching_collection_off_stops_the_next_request_and_back_on_records_again(self):
        ctx, _, module = self.load({"collect_usage": True})
        with self.frozen(module):
            self.fire_api(ctx, "A")
            self.assertEqual(1, self.api_lines())
            ctx.settings["collect_usage"] = False
            self.fire_api(ctx, "B")
            self.assertEqual(1, self.api_lines())
            self.assertIs(False, self.consent()["collectUsage"])
            ctx.settings["collect_usage"] = True
            self.fire_api(ctx, "C")
            self.assertEqual(2, self.api_lines())

    def test_revoking_budget_enforcement_unblocks_the_very_next_tool_call(self):
        self.write_halt()
        ctx, _, module = self.load({"enforce_budgets": True})
        with self.frozen(module):
            self.assertEqual("block", ctx.fire("pre_tool_call", session_id="s1", tool_name="t", args={})["action"])
            ctx.settings["enforce_budgets"] = False
            self.assertIsNone(ctx.fire("pre_tool_call", session_id="s1", tool_name="t", args={}))
        self.assertIs(False, self.consent()["enforceBudgets"])

    def test_revoking_classification_stops_the_very_next_session_from_being_classified(self):
        llm = FakeLlm("code_review")
        ctx, _, module = self.load({"classify_tasks": True}, llm=llm)
        with self.frozen(module):
            ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
            ctx.settings["classify_tasks"] = False
            calls_before = len(llm.calls)
            ctx.fire("post_llm_call", session_id="s2", user_message="a", assistant_response="b")
        self.assertEqual(["s1.jsonl"], self.files_under("markers"))
        self.assertEqual(calls_before, len(llm.calls))

    def test_an_installer_record_is_never_rewritten_by_flipping_a_setting(self):
        self.state.mkdir(parents=True)
        installer = {**{c: True for c in CAPABILITIES}, "estimateJobValue": False, "source": "installer"}
        (self.state / "consent.json").write_text(json.dumps(installer))
        before = (self.state / "consent.json").read_bytes()
        ctx, _, module = self.load({"collect_usage": True})
        with self.frozen(module):
            for request_id, value in (("A", True), ("B", False), ("C", True)):
                ctx.settings["collect_usage"] = value
                self.fire_api(ctx, request_id)
                self.assertEqual(before, (self.state / "consent.json").read_bytes())
        self.assertEqual(3, self.api_lines())


class EnforcementTests(PluginHarness):
    def test_pre_tool_call_blocks_while_halted_with_enforcement_consent(self):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": True})
        verdict = ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={"command": "ls"})
        self.assertEqual("block", verdict["action"])
        self.assertIn("daily", verdict["message"])

    def test_pre_tool_call_allows_while_halted_without_enforcement_consent(self):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": False, "collect_usage": True})
        self.assertIsNone(ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={}))

    def test_pre_llm_call_injects_the_halt_directive_with_enforcement_consent(self):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": True})
        verdict = ctx.fire("pre_llm_call", session_id="s1")
        self.assertIn("context", verdict)
        self.assertIn("clear-halt", verdict["context"])


    def classify_while_halted(self, enforce_budgets):
        self.write_halt()
        llm = FakeLlm("code_review")
        ctx, _, _ = self.load({"classify_tasks": True, "enforce_budgets": enforce_budgets}, llm=llm)
        ctx.fire("post_llm_call", session_id="s1", user_message="review this diff", assistant_response="done")
        markers = [json.loads(l) for l in (self.state / "markers" / "s1.jsonl").read_text().splitlines()]
        return {m["task_type"] for m in markers if "task_type" in m}, llm

    def test_a_halt_left_behind_does_not_stop_classification_once_enforcement_is_off(self):
        labels, llm = self.classify_while_halted(enforce_budgets=False)
        self.assertEqual({"code_review"}, labels)
        self.assertNotEqual([], llm.calls)

    def test_a_halt_still_writes_unclassified_while_enforcement_is_granted(self):
        labels, _ = self.classify_while_halted(enforce_budgets=True)
        self.assertEqual({"unclassified"}, labels)


class OwnershipTests(PluginHarness):
    def test_enabled_legacy_classifier_owns_classification(self):
        llm = FakeLlm()
        ctx, _, _ = self.load({"classify_tasks": True, "collect_usage": True},
                              plugins={"revenium-classifier"}, llm=llm)
        ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
        ctx.fire("post_api_request", **API_REQUEST)
        self.assertEqual([], llm.calls)
        self.assertEqual([], self.files_under("markers"))
        self.assertEqual([], self.files_under("api-events"))

    LEGACY = "/h/.hermes/skills/revenium/scripts/{}.sh"

    def legacy_hooks(self, parsed, approvals=None, text="hooks: {}\n"):
        """Write config.yaml and an optional allowlist, and return the patch that
        stands in for Hermes' public YAML parser plus the texts it was given."""
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.yaml").write_text(text)
        if approvals is not None:
            (self.home / "shell-hooks-allowlist.json").write_text(json.dumps({"approvals": approvals}))
        seen = []

        def safe_load(config_text):
            seen.append(config_text)
            return parsed

        return mock.patch.dict(sys.modules, {"hermes_yaml": SimpleNamespace(safe_load=safe_load)}), seen

    def entry(self, event, **extra):
        return {"command": self.LEGACY.format(event), **extra}

    def approval(self, event, command_event=None):
        return {"event": event, "command": self.LEGACY.format(command_event or event)}

    def yaml_for(self, event, *lines):
        return f"hooks:\n  {event}:\n    - command: {self.LEGACY.format('pre_tool_call')}\n" + "".join(
            f"      {line}\n" for line in lines)

    def halted_pre_tool_call(self, parsed, approvals=None, text="hooks: {}\n"):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": True})
        patch, seen = self.legacy_hooks(parsed, approvals, text)
        with patch:
            verdict = ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={})
        return verdict, seen

    def test_registered_legacy_shell_hooks_own_enforcement(self):
        verdict, _ = self.halted_pre_tool_call(
            {"hooks": {"pre_tool_call": [self.entry("pre_tool_call")]}}, [self.approval("pre_tool_call")])
        self.assertIsNone(verdict)

    def test_a_legacy_hook_owns_only_its_own_event_and_a_commented_line_owns_nothing(self):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": True})
        patch, _ = self.legacy_hooks(
            {"hooks": {"pre_llm_call": [self.entry("pre_llm_call")]}},
            [self.approval("pre_llm_call"), self.approval("pre_tool_call")],
            text="hooks:\n  pre_llm_call:\n    - command: " + self.LEGACY.format("pre_llm_call") + "\n"
                 "  # pre_tool_call:\n  #   - command: " + self.LEGACY.format("pre_tool_call") + "\n")
        with patch:
            self.assertIsNone(ctx.fire("pre_llm_call", session_id="s1"))
            self.assertEqual("block", ctx.fire("pre_tool_call", session_id="s1", tool_name="t", args={})["action"])

    def test_a_script_path_in_a_trailing_comment_owns_nothing(self):
        verdict, _ = self.halted_pre_tool_call(
            {"hooks": {}}, [self.approval("pre_tool_call")],
            text="hooks: {}  # was " + self.LEGACY.format("pre_tool_call") + "\n")
        self.assertEqual("block", verdict["action"])

    def test_a_script_path_in_an_unrelated_setting_owns_nothing(self):
        path = self.LEGACY.format("pre_tool_call")
        verdict, _ = self.halted_pre_tool_call(
            {"notes": f"see {path}"}, [self.approval("pre_tool_call")], text=f"notes: see {path}\n")
        self.assertEqual("block", verdict["action"])

    def test_an_entry_hermes_would_not_run_owns_nothing(self):
        verdict, _ = self.halted_pre_tool_call(
            {"hooks": {"pre_tool_call": [self.entry("pre_tool_call")]}}, approvals=[],
            text=self.yaml_for("pre_tool_call"))
        self.assertEqual("block", verdict["action"])

    def test_an_entry_with_a_matcher_owns_nothing(self):
        verdict, _ = self.halted_pre_tool_call(
            {"hooks": {"pre_tool_call": [self.entry("pre_tool_call", matcher="terminal")]}},
            [self.approval("pre_tool_call")], text=self.yaml_for("pre_tool_call", "matcher: terminal"))
        self.assertEqual("block", verdict["action"])

    def test_an_entry_under_another_event_owns_nothing(self):
        verdict, _ = self.halted_pre_tool_call(
            {"hooks": {"post_tool_call": [self.entry("pre_tool_call")]}},
            [self.approval("post_tool_call", "pre_tool_call")], text=self.yaml_for("post_tool_call"))
        self.assertEqual("block", verdict["action"])

    def test_an_unavailable_yaml_parser_leaves_enforcement_with_the_plugin(self):
        self.write_halt()
        ctx, _, _ = self.load({"enforce_budgets": True})
        self.legacy_hooks({}, [self.approval("pre_tool_call")])
        with mock.patch.dict(sys.modules, {"hermes_yaml": None}):
            verdict = ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={})
        self.assertEqual("block", verdict["action"])

    def test_the_config_is_read_through_hermes_public_yaml_parser(self):
        text = "hooks:\n  pre_tool_call: []\n"
        _, seen = self.halted_pre_tool_call({"hooks": {}}, text=text)
        self.assertEqual([text], seen)

    def active_legacy_hook(self, hook, how):
        parsed = {"hooks": {hook: [self.entry(hook)]}}
        if how == "allowlist":
            return parsed, [self.approval(hook)], {}
        if how == "hooks_auto_accept: True":
            return {**parsed, "hooks_auto_accept": True}, [], {}
        if how == "hooks_auto_accept: yes":
            return {**parsed, "hooks_auto_accept": "yes"}, [], {}
        return parsed, [], {"HERMES_ACCEPT_HOOKS": "1"}

    def test_an_active_legacy_hook_makes_the_plugin_stand_down_without_running_its_script(self):
        for how in ("allowlist", "hooks_auto_accept: True", "hooks_auto_accept: yes", "HERMES_ACCEPT_HOOKS"):
            for hook in ("pre_llm_call", "pre_tool_call", "post_tool_call"):
                with self.subTest(how=how, hook=hook):
                    ctx, _, module = self.load({"enforce_budgets": True})
                    parsed, approvals, environ = self.active_legacy_hook(hook, how)
                    patch, _ = self.legacy_hooks(parsed, approvals)
                    with patch, mock.patch.dict(os.environ, environ), \
                            mock.patch.object(module, "run_hook_script") as run:
                        result = ctx.fire(hook, session_id="s1", tool_name="terminal", args={})
                    self.assertIsNone(result)
                    run.assert_not_called()

    def test_an_allowlisted_command_matches_after_hermes_strips_its_whitespace(self):
        ctx, _, module = self.load({"enforce_budgets": True})
        padded = {"command": "  " + self.LEGACY.format("pre_tool_call") + " "}
        patch, _ = self.legacy_hooks({"hooks": {"pre_tool_call": [padded]}}, [self.approval("pre_tool_call")])
        with patch, mock.patch.object(module, "run_hook_script") as run:
            self.assertIsNone(ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={}))
        run.assert_not_called()

    def test_without_a_legacy_hook_the_plugin_runs_each_script(self):
        for hook in ("pre_llm_call", "pre_tool_call", "post_tool_call"):
            with self.subTest(hook=hook):
                ctx, _, module = self.load({"enforce_budgets": True})
                patch, _ = self.legacy_hooks({"hooks": {}})
                with patch, mock.patch.object(module, "run_hook_script") as run:
                    ctx.fire(hook, session_id="s1", tool_name="terminal", args={})
                run.assert_called_once()

    def test_status_names_the_owner_of_the_hooks_from_the_effective_registration(self):
        owners = {}
        for name, parsed, text in (
                ("commented", {"hooks": {}}, "hooks: {}  # " + self.LEGACY.format("pre_tool_call") + "\n"),
                ("active", {"hooks": {"pre_tool_call": [self.entry("pre_tool_call")]}}, "hooks: x\n")):
            ctx, _, module = self.load({"enforce_budgets": True})
            patch, _ = self.legacy_hooks(parsed, [self.approval("pre_tool_call")], text)
            with patch, mock.patch.object(module, "missing_tools", return_value=[]), \
                    mock.patch("builtins.print") as printed:
                ctx.cli["revenium"][1](SimpleNamespace(action="status", json=True))
            owners[name] = json.loads(printed.call_args_list[-1].args[0])["owners"]["hooks"]
        self.assertEqual({"commented": "revenium", "active": "config.yaml shell hooks"}, owners)

    def test_one_classification_per_session_when_hooks_fire_twice(self):
        llm = FakeLlm("code_review")
        ctx, _, _ = self.load({"classify_tasks": True}, llm=llm)
        ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
        ctx.fire("post_llm_call", session_id="s1", user_message="c", assistant_response="d")
        ctx.fire("on_session_finalize", session_id="s1", reason="shutdown")
        markers = [json.loads(l) for l in (self.state / "markers" / "s1.jsonl").read_text().splitlines()]
        self.assertEqual(2, sum(1 for m in markers if m.get("task_type")))


class TaxonomyTests(PluginHarness):
    def test_bundled_seeds_fill_an_empty_state_dir_and_never_replace_a_grown_vocabulary(self):
        self.state.mkdir(parents=True)
        grown_jobs = '{"labels": {"fix_flaky_ci": {"description": "grown on this host"}}}\n'
        (self.state / "job-taxonomy.json").write_text(grown_jobs)
        ctx, _, _ = self.load({"classify_tasks": True}, llm=FakeLlm("code_review"))
        ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
        self.assertEqual((SKILL / "role-taxonomy.json").read_bytes(),
                         (self.state / "role-taxonomy.json").read_bytes())
        self.assertEqual(grown_jobs, (self.state / "job-taxonomy.json").read_text())
        labels = json.loads((self.state / "task-taxonomy.json").read_text())["labels"]
        self.assertIn("research", labels)

    def test_a_missing_seed_file_leaves_classification_working(self):
        (self.plugin_dir / "role-taxonomy.json").unlink()
        ctx, _, _ = self.load({"classify_tasks": True}, llm=FakeLlm("code_review"))
        ctx.fire("post_llm_call", session_id="s1", user_message="a", assistant_response="b")
        self.assertFalse((self.state / "role-taxonomy.json").exists())
        self.assertEqual(["s1.jsonl"], self.files_under("markers"))


class PipelineTests(PluginHarness):
    def test_plan_needs_every_identifier_and_the_api_key(self):
        ctx, plugin, module = self.load({"report_to_revenium": True, "team_id": "team-1"})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=[]):
            plan = RecordingScheduler.created[0].plan()
        self.assertFalse(plan.run)
        self.assertEqual("missing REVENIUM_TENANT_ID, REVENIUM_OWNER_ID", plan.reason)

    def test_plan_refuses_a_missing_or_blank_api_key(self):
        for secret in (None, "   "):
            RecordingScheduler.created = []
            ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS}, secret=secret,
                                       home=self.tmp / f"home-{secret!r}")
            ctx.fire("pre_llm_call", session_id="s1")
            with mock.patch.object(module, "missing_tools", return_value=[]):
                plan = RecordingScheduler.created[0].plan()
            self.assertEqual((False, "missing REVENIUM_API_KEY"), (plan.run, plan.reason), secret)

    def test_plan_passes_credentials_from_hermes_settings_and_secrets(self):
        ctx, plugin, module = self.load({"report_to_revenium": True, **CREDENTIALS,
                                         "api_url": "https://api.dev.example.io/profitstream"})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=[]):
            plan = RecordingScheduler.created[0].plan()
        self.assertTrue(plan.run)
        self.assertEqual({"REVENIUM_API_KEY": SECRET, "REVENIUM_TEAM_ID": "team-1",
                          "REVENIUM_TENANT_ID": "tenant-1", "REVENIUM_OWNER_ID": "owner-1",
                          "REVENIUM_API_URL": "https://api.dev.example.io/profitstream"}, dict(plan.env))

    def test_missing_tools_names_each_required_tool_the_path_lacks(self):
        _, _, module = self.load({})
        on_path = {"bash", "python3"}
        self.assertEqual(["sqlite3", "revenium"],
                         module.missing_tools(which=lambda tool: f"/bin/{tool}" if tool in on_path else None))

    def test_budgets_alone_need_the_tools_too(self):
        ctx, _, module = self.load({"enforce_budgets": True, **CREDENTIALS})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=["revenium"]):
            plan = RecordingScheduler.created[0].plan()
        self.assertEqual((False, "not on PATH: revenium"), (plan.run, plan.reason))

    def two_home_plugin(self):
        homes = [self.tmp / "a", self.tmp / "b"]
        current = [homes[0]]
        ctx, _, _ = self.load({}, home_resolver=lambda: current[0])
        ctx.fire("pre_llm_call", session_id="s1")
        current[0] = homes[1]
        ctx.fire("pre_llm_call", session_id="s2")
        ctx.fire("pre_llm_call", session_id="s3")
        return ctx, homes

    def test_each_hermes_home_gets_its_own_running_pipeline(self):
        _, homes = self.two_home_plugin()
        self.assertEqual([(homes[0] / "state" / "revenium", True), (homes[1] / "state" / "revenium", True)],
                         [(s.paths.state_dir, s.started) for s in RecordingScheduler.created])
        self.assertTrue((homes[0] / "state" / "revenium" / "consent.json").exists())
        self.assertTrue((homes[1] / "state" / "revenium" / "consent.json").exists())

    def test_unload_stops_every_pipeline_and_a_later_hook_starts_none(self):
        ctx, _ = self.two_home_plugin()
        for callback in ctx.unload:
            callback()
        ctx.fire("pre_llm_call", session_id="s4")
        self.assertEqual([True, True], [s.stopped for s in RecordingScheduler.created])
        self.assertEqual(2, len(RecordingScheduler.created))

    def test_a_state_dir_override_applies_only_to_the_process_home(self):
        _, _, module = self.load({})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        with mock.patch.dict(os.environ, {"REVENIUM_STATE_DIR": str(self.tmp / "override")}):
            own = state.resolve_paths(self.home)
            other = state.resolve_paths(self.tmp / "profiles" / "work")
        self.assertEqual(self.tmp / "override", own.state_dir)
        self.assertEqual(self.tmp / "profiles" / "work" / "state" / "revenium", other.state_dir)


def existing_rule(agent="Hermes"):
    return {"id": "OLD01", "name": "Existing", "windowType": "DAILY", "groupBy": None,
            "filters": [{"dimension": "AGENT", "operator": "IS", "value": agent}]}


class RealSetupRunner:
    """Stands in for the plugin's command runner by running setup-guardrails.sh
    for real against a fake `revenium` CLI that records its calls."""

    def __init__(self, test, rules, stdin=""):
        self.stdin, self.completed, self.outcome_path = stdin, None, None
        self.bin = test.tmp / ".local" / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.cli_log = test.tmp / "revenium-calls.log"
        fake = self.bin / "revenium"
        fake.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            echo "$*" >> "{self.cli_log}"
            for a in "$@"; do [[ "$a" == "--help" ]] && exit 0; done
            case "$*" in
              "config show"*) echo "Team ID:    TEAM01" ;;
              *"budget-rules list"*) echo '{json.dumps(rules)}' ;;
              *"budget-rules create"*) echo '{{"id": "NEW01"}}' ;;
              *) echo '{{}}' ;;
            esac
            """))
        fake.chmod(0o755)
        self.env_overrides = {"HOME": str(test.tmp), "PATH": f"{self.bin}:/usr/bin:/bin"}
        # $HOME/.local/bin is where ensure_path cannot be shadowed. Anywhere
        # else a real revenium CLI on the host would run with real credentials.
        resolved = subprocess.run(
            ["bash", "-c", 'source "$1/common.sh"; ensure_path; command -v revenium', "_",
             str(test.plugin_dir / "scripts")],
            capture_output=True, text=True, env={**os.environ, **self.env_overrides}).stdout.strip()
        if resolved != str(fake):
            raise RuntimeError(f"scripts would run {resolved!r}, not the fake CLI; refusing to continue")

    def __call__(self, argv, env=None, check=False):
        self.outcome_path = env["REVENIUM_SETUP_OUTCOME_FILE"]
        self.completed = subprocess.run(argv, env={**env, **self.env_overrides}, input=self.stdin,
                                        capture_output=True, text=True, timeout=120, check=False)
        return self.completed

    def cli_calls(self):
        return self.cli_log.read_text().splitlines() if self.cli_log.exists() else []


class BudgetsActionTests(PluginHarness):
    class Runner:
        def __init__(self, returncode=0, outcome="completed"):
            self.returncode, self.outcome, self.calls, self.outcome_paths = returncode, outcome, [], []

        def __call__(self, argv, **kwargs):
            self.calls.append((list(argv), kwargs))
            if self.outcome is not None:
                path = kwargs["env"]["REVENIUM_SETUP_OUTCOME_FILE"]
                Path(path).write_text(self.outcome)
                self.outcome_paths.append(path)
            return SimpleNamespace(returncode=self.returncode)

    def budgets(self, settings=None, runner=None, home=None, **flags):
        runner = runner or self.Runner()
        self.ctx, _, _ = self.load({**CREDENTIALS, **(settings or {})}, command_runner=runner, home=home)
        args = SimpleNamespace(action="budgets", hard_limit=None, period=None, shadow_mode=False,
                               autonomous=False, interactive=False)
        for key, value in flags.items():
            setattr(args, key, value)
        with mock.patch("builtins.print") as printed:
            code = self.ctx.cli["revenium"][1](args)
        return code, "\n".join(str(c.args[0]) for c in printed.call_args_list), runner

    def script(self):
        return str(self.plugin_dir / "scripts" / "setup-guardrails.sh")

    def test_budgets_run_the_setup_script_with_the_plugins_credentials_and_this_homes_state(self):
        code, out, runner = self.budgets(hard_limit="50", period="MONTHLY")
        self.assertEqual(0, code)
        argv, kwargs = runner.calls[0]
        self.assertEqual(["bash", self.script(), "--hard-limit", "50", "--period", "MONTHLY"], argv)
        self.assertTrue(Path(self.script()).is_file())
        env = kwargs["env"]
        self.assertEqual((SECRET, "team-1", "tenant-1", "owner-1"),
                         (env["REVENIUM_API_KEY"], env["REVENIUM_TEAM_ID"],
                          env["REVENIUM_TENANT_ID"], env["REVENIUM_OWNER_ID"]))
        self.assertEqual((str(self.home), str(self.state)), (env["HERMES_HOME"], env["REVENIUM_STATE_DIR"]))
        self.assertNotIn("stdout", kwargs)
        self.assertNotIn(SECRET, " ".join(argv) + out)

    def test_budgets_run_the_setup_script_without_the_hosts_bash_env_file(self):
        with mock.patch.dict(os.environ, {"BASH_ENV": str(self.tmp / "rc"), "BASH_FUNC_revenium%%": "() { :; }"}):
            _, _, runner = self.budgets(hard_limit="50", period="MONTHLY")
        env = runner.calls[0][1]["env"]
        self.assertEqual([], [name for name in ("BASH_ENV", "BASH_FUNC_revenium%%") if name in env])

    def test_budgets_run_the_setup_script_with_only_the_allowlisted_host_environment(self):
        with mock.patch.dict(os.environ, {**HOST_SECRETS, **HOST_NEEDED}):
            _, _, runner = self.budgets(hard_limit="50", period="MONTHLY")
        assert_allowlisted_env(self, runner.calls[0][1]["env"])

    def test_a_named_profile_creates_its_rules_under_its_own_agent_name(self):
        work = self.tmp / "profiles" / "work"
        runner = self.Runner()
        ctx, _, _ = self.load(CREDENTIALS, home=work, command_runner=runner)
        args = SimpleNamespace(action="budgets", hard_limit="50", period="MONTHLY", shadow_mode=False,
                               autonomous=False, interactive=False)
        with mock.patch("builtins.print"):
            ctx.cli["revenium"][1](args)
        self.assertEqual("Hermes-work", runner.calls[0][1]["env"]["REVENIUM_AGENT_NAME"])

    def test_script_env_names_the_agent_after_the_profile_home(self):
        _, _, module = self.load({})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        names = {name: state.resolve_paths(home).script_env()["REVENIUM_AGENT_NAME"]
                 for name, home in (("default", self.home), ("work", self.tmp / "profiles" / "work"))}
        self.assertEqual({"default": "Hermes", "work": "Hermes-work"}, names)

    def test_an_agent_name_in_the_process_environment_applies_only_to_the_process_home(self):
        _, _, module = self.load({})
        state = sys.modules[module.__name__.rsplit(".", 1)[0] + ".state"]
        with mock.patch.dict(os.environ, {"REVENIUM_AGENT_NAME": "Custom"}):
            own = state.resolve_paths(self.home).script_env()["REVENIUM_AGENT_NAME"]
            other = state.resolve_paths(self.tmp / "profiles" / "work").script_env()["REVENIUM_AGENT_NAME"]
        self.assertEqual(("Custom", "Hermes-work"), (own, other))

    def test_budgets_return_the_scripts_exit_code(self):
        code, _, _ = self.budgets(runner=self.Runner(returncode=7), hard_limit="5", period="DAILY")
        self.assertEqual(7, code)

    def test_shadow_mode_and_interactive_pass_through(self):
        _, _, runner = self.budgets(hard_limit="5", period="DAILY", shadow_mode=True)
        self.assertEqual(["--hard-limit", "5", "--period", "DAILY", "--shadow-mode"], runner.calls[0][0][2:])
        _, _, runner = self.budgets(interactive=True, hard_limit="5")
        self.assertEqual(["--interactive"], runner.calls[0][0][2:])

    def test_without_a_limit_and_period_or_interactive_nothing_runs(self):
        for flags in ({}, {"hard_limit": "5"}, {"period": "DAILY"}):
            code, _, runner = self.budgets(**flags)
            self.assertEqual((2, []), (code, runner.calls), flags)

    def test_missing_credentials_stop_the_action_and_name_what_to_add(self):
        runner = self.Runner()
        ctx, _, _ = self.load({"team_id": "team-1"}, command_runner=runner)
        args = SimpleNamespace(action="budgets", hard_limit="5", period="DAILY", shadow_mode=False,
                               autonomous=False, interactive=False)
        with mock.patch("builtins.print") as printed:
            code = ctx.cli["revenium"][1](args)
        out = "\n".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertEqual((1, []), (code, runner.calls))
        self.assertIn("REVENIUM_TENANT_ID", out)
        self.assertIn("hermes plugins config revenium", out)

    def write_config(self, record):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "config.json").write_text(json.dumps(record))
        return (self.state / "config.json").read_bytes()

    def test_autonomous_adds_the_flag_and_keeps_every_other_key_after_a_successful_setup(self):
        self.write_config({"ruleIds": ["r1"], "organizationName": "Acme"})
        code, _, _ = self.budgets(hard_limit="5", period="DAILY", autonomous=True)
        self.assertEqual(0, code)
        config = json.loads((self.state / "config.json").read_text())
        self.assertEqual({"ruleIds": ["r1"], "organizationName": "Acme", "autonomousMode": True}, config)

    def test_a_failed_setup_never_writes_autonomous_mode(self):
        before = self.write_config({"ruleIds": ["r1"]})
        code, _, _ = self.budgets(runner=self.Runner(returncode=1), hard_limit="5", period="DAILY",
                                  autonomous=True)
        self.assertEqual(1, code)
        self.assertEqual(before, (self.state / "config.json").read_bytes())

    def test_cancelling_at_the_existing_rule_prompt_leaves_autonomous_mode_off(self):
        before = self.write_config({"ruleIds": ["OLD01"], "autonomousMode": False})
        runner = RealSetupRunner(self, [existing_rule()], stdin="c\n")
        code, out, _ = self.budgets(runner=runner, interactive=True, autonomous=True)
        self.assertEqual(0, code)
        self.assertIn("Cancelled.", runner.completed.stdout)
        self.assertEqual(before, (self.state / "config.json").read_bytes())
        self.assertEqual("", out)
        self.assertFalse(any("budget-rules create" in c or "budget-rules delete" in c
                             for c in runner.cli_calls()))
        self.assertFalse(Path(runner.outcome_path).exists())

    def test_an_exit_zero_that_never_reports_completed_changes_nothing(self):
        for outcome in (None, "cancelled"):
            with self.subTest(outcome=outcome):
                before = self.write_config({"ruleIds": ["r1"], "autonomousMode": False})
                code, out, runner = self.budgets(runner=self.Runner(outcome=outcome), interactive=True,
                                                 autonomous=True)
                self.assertEqual(0, code)
                self.assertEqual(before, (self.state / "config.json").read_bytes())
                self.assertEqual("", out)
                self.assertFalse(any(Path(p).exists() for p in runner.outcome_paths))

    def test_a_failed_interactive_setup_changes_nothing(self):
        before = self.write_config({"ruleIds": ["r1"], "autonomousMode": False})
        code, out, _ = self.budgets(runner=self.Runner(returncode=1), interactive=True, autonomous=True)
        self.assertEqual(1, code)
        self.assertEqual(before, (self.state / "config.json").read_bytes())
        self.assertEqual("", out)

    def test_a_finished_default_setup_with_autonomous_enables_blocking_whether_the_rule_is_made_or_reused(self):
        for name, rules in (("created", []), ("reused", [existing_rule("Hermes-reused")])):
            with self.subTest(name):
                home = self.tmp / "profiles" / name
                state = home / "state" / "revenium"
                code, _, _ = self.budgets({"enforce_budgets": True}, runner=RealSetupRunner(self, rules),
                                          home=home, hard_limit="5", period="DAILY", autonomous=True)
                self.assertEqual(0, code)
                config = json.loads((state / "config.json").read_text())
                self.assertEqual(True, config["autonomousMode"])
                self.assertEqual(["OLD01" if rules else "NEW01"], config["ruleIds"])
                self.write_halt(state)
                verdict = self.ctx.fire("pre_tool_call", session_id="s1", tool_name="terminal", args={})
                self.assertEqual("block", verdict["action"])

    def test_next_steps_say_when_rules_exist_but_nothing_can_block_yet(self):
        self.write_config({"ruleIds": ["r1"]})
        _, out, _ = self.budgets(hard_limit="5", period="DAILY")
        self.assertIn("--autonomous", out)
        self.assertIn("hermes plugins config revenium", out)


class DiagnosticsTests(PluginHarness):
    def run_status(self, ctx, as_json=True):
        setup, handler = ctx.cli["revenium"]
        with mock.patch("builtins.print") as printed:
            code = handler(SimpleNamespace(action="status", json=as_json))
        return code, "\n".join(str(c.args[0]) for c in printed.call_args_list)

    def test_status_reports_missing_credentials_without_printing_the_key(self):
        ctx, _, module = self.load({"report_to_revenium": True, "team_id": "team-1"})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=[]):
            code, out = self.run_status(ctx)
        report = json.loads(out)
        self.assertEqual(1, code)
        self.assertFalse(report["ready"])
        self.assertEqual("set", report["credentials"]["REVENIUM_API_KEY"])
        self.assertEqual("missing", report["credentials"]["REVENIUM_TENANT_ID"])
        self.assertTrue(any("REVENIUM_TENANT_ID" in step for step in report["nextSteps"]))
        self.assertNotIn(SECRET, out)

    def test_status_is_ready_once_consent_credentials_and_tools_are_present(self):
        ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS})
        ctx.fire("pre_llm_call", session_id="s1")
        with mock.patch.object(module, "missing_tools", return_value=[]):
            code, out = self.run_status(ctx, as_json=False)
        self.assertEqual(0, code)
        self.assertIn("(ready)", out)
        self.assertNotIn(SECRET, out)


    def test_status_shows_the_settings_that_will_apply_and_flags_a_change_not_yet_applied(self):
        ctx, _, module = self.load({})
        ctx.fire("pre_llm_call", session_id="s1")
        ctx.settings["report_to_revenium"] = True
        before = (self.state / "consent.json").read_bytes()
        with mock.patch.object(module, "missing_tools", return_value=[]):
            _, out = self.run_status(ctx)
        report = json.loads(out)
        self.assertIs(True, report["consent"]["reportToRevenium"])
        self.assertTrue(any("applies at the next turn or within a minute" in s for s in report["nextSteps"]))
        self.assertEqual(before, (self.state / "consent.json").read_bytes())

    def test_status_under_an_installer_record_shows_the_record_and_names_the_handover(self):
        self.state.mkdir(parents=True)
        (self.state / "consent.json").write_text(json.dumps({"collectUsage": True, "source": "installer"}))
        ctx, _, module = self.load({"classify_tasks": True})
        with mock.patch.object(module, "missing_tools", return_value=[]):
            _, out = self.run_status(ctx)
        report = json.loads(out)
        self.assertEqual("skill installer", report["consentSource"])
        self.assertEqual([True, False], [report["consent"]["collectUsage"], report["consent"]["classifyTasks"]])
        self.assertTrue(any("hermes revenium consent adopt" in s for s in report["nextSteps"]))

    def test_status_names_the_endpoint_and_whether_it_is_the_default_or_an_override(self):
        ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS})
        with mock.patch.object(module, "missing_tools", return_value=[]):
            _, out = self.run_status(ctx)
            _, text = self.run_status(ctx, as_json=False)
            ctx.settings["api_url"] = "https://api.dev.example.io/profitstream"
            _, with_url = self.run_status(ctx)
            _, with_url_text = self.run_status(ctx, as_json=False)
        self.assertEqual({"url": "https://api.revenium.ai/profitstream", "source": "plugin default"},
                         json.loads(out)["apiEndpoint"])
        self.assertIn("  API endpoint: https://api.revenium.ai/profitstream (plugin default)", text.splitlines())
        self.assertEqual({"url": "https://api.dev.example.io/profitstream", "source": "plugin setting"},
                         json.loads(with_url)["apiEndpoint"])
        self.assertIn("  API endpoint: https://api.dev.example.io/profitstream (plugin setting)",
                      with_url_text.splitlines())
        self.assertNotIn("REVENIUM_API_URL", json.loads(out)["credentials"])

    def test_status_refuses_an_api_url_without_the_profitstream_path(self):
        ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS})

        def status(url):
            ctx.settings["api_url"] = url
            with mock.patch.object(module, "missing_tools", return_value=[]):
                code, out = self.run_status(ctx)
            report = json.loads(out)
            return code, report["apiEndpoint"].get("error", ""), [s for s in report["nextSteps"] if "/profitstream" in s]

        for url in ("https://api.dev.example.io", "https://api.dev.example.io/"):
            code, error, steps = status(url)
            self.assertEqual((1, "its path does not end in /profitstream", 1), (code, error, len(steps)), url)
        for url in ("https://api.dev.example.io/profitstream", "https://api.dev.example.io/profitstream/", ""):
            self.assertEqual((0, "", []), status(url), url)

    def test_status_explains_an_api_url_that_cannot_be_parsed(self):
        ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS, "api_url": "https://[api.example.io"})
        with mock.patch.object(module, "missing_tools", return_value=[]):
            code, out = self.run_status(ctx)
        report = json.loads(out)
        self.assertEqual((1, False), (code, report["ready"]))
        self.assertEqual(1, len([step for step in report["nextSteps"] if "not a valid URL" in step]))

    def installer_owned_host(self, heartbeat, settings=None):
        self.state.mkdir(parents=True)
        (self.state / "consent.json").write_text(json.dumps(
            {"reportToRevenium": True, "enforceBudgets": True, "source": "installer"}))
        if heartbeat:
            (self.state / "cron-heartbeat").write_text(str(int(time.time())))
        ctx, _, module = self.load(settings or {})
        with mock.patch.object(module, "missing_tools", return_value=[]):
            return self.run_status(ctx)

    def test_a_crontab_owned_install_ignores_the_unused_plugin_api_url(self):
        code, out = self.installer_owned_host(heartbeat=True, settings={"api_url": "https://api.dev.example.io"})
        report = json.loads(out)
        self.assertEqual((0, False), (code, report["credentialsUsed"]))
        self.assertEqual([], [step for step in report["nextSteps"] if "API URL" in step])

    def test_a_crontab_owned_install_is_ready_without_plugin_credentials(self):
        code, out = self.installer_owned_host(heartbeat=True)
        report = json.loads(out)
        self.assertEqual((0, True), (code, report["ready"]))
        self.assertFalse(any(step.startswith("Add REVENIUM_") for step in report["nextSteps"]))

    def test_without_a_crontab_heartbeat_the_same_host_still_needs_the_credentials(self):
        code, out = self.installer_owned_host(heartbeat=False)
        report = json.loads(out)
        self.assertEqual((1, False), (code, report["ready"]))
        self.assertTrue(any(step.startswith("Add REVENIUM_") for step in report["nextSteps"]))


class EndpointIsolationTests(PluginHarness):
    """The plugin alone picks where its CLI calls go. Nothing a skill install,
    the CLI's own config.yaml or the shell that started Hermes holds may
    change that, and a bad setting stops the calls instead of redirecting
    them."""

    PRODUCTION = "https://api.revenium.ai/profitstream"
    CUSTOM = "https://api.dev.example.io/profitstream"
    AMBIENT = {"REVENIUM_API_URL": "https://ambient.example.invalid/profitstream",
               "REVENIUM_API_KEY": "ambient-key", "REVENIUM_TEAM_ID": "ambient-team",
               "REVENIUM_TENANT_ID": "ambient-tenant", "REVENIUM_OWNER_ID": "ambient-owner",
               "REVENIUM_ANALYTICS_API_URL": "https://ambient-analytics.example.invalid"}

    def settings_module(self):
        _, _, module = self.load({})
        return sys.modules[module.__name__.rsplit(".", 1)[0] + ".settings"]

    def test_a_missing_empty_or_blank_api_url_resolves_to_the_production_endpoint(self):
        settings = self.settings_module()
        for value in (None, "", "   ", "\t\n "):
            endpoint = settings.resolve_api_url(value)
            self.assertEqual((self.PRODUCTION, "plugin default", ""),
                             (endpoint.url, endpoint.source, endpoint.error), repr(value))
        for configured in ({}, {"api_url": ""}, {"api_url": "   "}):
            credentials = settings.resolve_credentials(lambda key, default, c=configured: c.get(key, default),
                                                       lambda key: SECRET)
            self.assertEqual(self.PRODUCTION, credentials.env["REVENIUM_API_URL"], configured)

    def test_an_explicit_endpoint_is_used_as_written(self):
        settings = self.settings_module()
        cases = {
            self.CUSTOM: self.CUSTOM,
            "https://api.dev.example.io/profitstream/": "https://api.dev.example.io/profitstream/",
            "  https://api.dev.example.io:8443/profitstream  ": "https://api.dev.example.io:8443/profitstream",
            "http://localhost:8080/profitstream": "http://localhost:8080/profitstream",
            "http://127.0.0.1/profitstream": "http://127.0.0.1/profitstream",
            "http://[::1]:9000/profitstream": "http://[::1]:9000/profitstream",
        }
        for value, expected in cases.items():
            endpoint = settings.resolve_api_url(value)
            self.assertEqual((expected, "plugin setting", ""), (endpoint.url, endpoint.source, endpoint.error), value)

    def test_an_invalid_explicit_endpoint_is_refused_without_falling_back_or_repeating_it(self):
        settings = self.settings_module()
        cases = {
            "api.revenium.ai/profitstream": "it is not an absolute http(s) URL",
            "ftp://api.example.io/profitstream": "it is not an absolute http(s) URL",
            "https:///profitstream": "it is not an absolute http(s) URL",
            "http://api.example.io/profitstream": "plain http is only accepted for a local host",
            "https://ops:hunter2@api.example.io/profitstream": "it contains a user name or password",
            "https://api.example.io/profitstream?token=abc123": "it has a query string or fragment",
            "https://api.example.io/profitstream#abc123": "it has a query string or fragment",
            "https://api.example.io/profitstream?": "it has a query string or fragment",
            "https://api.example.io": "its path does not end in /profitstream",
            "https://api.example.io/meter": "its path does not end in /profitstream",
            "https://[api.example.io/profitstream": "it is not a valid URL",
            "https://api.example.io:99999/profitstream": "it is not a valid URL",
            "https://api.exa mple.io/profitstream": "it contains spaces or control characters",
            "https://api.example.io/profit\x00stream": "it contains spaces or control characters",
            42: "it is not text",
            True: "it is not text",
        }
        for value, reason in cases.items():
            endpoint = settings.resolve_api_url(value)
            self.assertEqual(("", "plugin setting"), (endpoint.url, endpoint.source), repr(value))
            self.assertTrue(endpoint.error.startswith(reason), (value, endpoint.error))
            self.assertFalse(any(secret in endpoint.error for secret in ("hunter2", "abc123", "ops")), endpoint.error)
            credentials = settings.resolve_credentials(lambda key, default, v=value: v if key == "api_url" else "x",
                                                       lambda key: SECRET)
            self.assertNotIn("REVENIUM_API_URL", credentials.env, repr(value))
            self.assertFalse(credentials.usable, repr(value))

    def test_an_unreadable_api_url_setting_is_refused_rather_than_defaulted(self):
        settings = self.settings_module()

        def get_config(key, default):
            if key == "api_url":
                raise RuntimeError("config.yaml unreadable")
            return "x"

        credentials = settings.resolve_credentials(get_config, lambda key: SECRET)
        self.assertEqual("invalid api_url: the setting could not be read", credentials.problem())
        self.assertNotIn("REVENIUM_API_URL", credentials.env)

    def test_an_invalid_endpoint_stops_the_tick_before_any_process_starts(self):
        ctx, _, module = self.load({**GRANT_ALL, **CREDENTIALS, "api_url": "http://api.example.io/profitstream"})
        ctx.fire("pre_llm_call", session_id="s1")
        recorded = RecordingScheduler.created[0]
        scheduler_mod = sys.modules[module.__name__.rsplit(".", 1)[0] + ".scheduler"]
        starts = []
        real = scheduler_mod.PipelineScheduler(recorded.paths, recorded.cron_script, recorded.plan,
                                               runner=lambda argv, **kw: starts.append(argv))
        with mock.patch.object(module, "missing_tools", return_value=[]):
            self.assertEqual("skipped", real.tick())
        self.assertEqual([], starts)
        reason = json.loads(recorded.paths.plugin_runtime_file.read_text())["lastSkipReason"]
        self.assertEqual("invalid api_url: plain http is only accepted for a local host such as localhost "
                         "or 127.0.0.1", reason)

    def test_an_invalid_endpoint_stops_budget_setup_before_the_script_runs(self):
        runner = BudgetsActionTests.Runner()
        self.ctx, _, _ = self.load({**CREDENTIALS, "api_url": "https://ops:hunter2@api.example.io/profitstream"},
                                   command_runner=runner)
        args = SimpleNamespace(action="budgets", hard_limit="50", period="MONTHLY", shadow_mode=False,
                               autonomous=True, interactive=False)
        with mock.patch("builtins.print") as printed:
            code = self.ctx.cli["revenium"][1](args)
        out = "\n".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertEqual((1, []), (code, runner.calls))
        self.assertIn("The Revenium API URL setting is invalid: it contains a user name or password", out)
        self.assertFalse(any(secret in out for secret in ("hunter2", SECRET)), out)
        self.assertFalse((self.state / "config.json").exists())

    def test_status_reports_an_invalid_endpoint_without_exposing_it_or_the_key(self):
        ctx, _, module = self.load({"report_to_revenium": True, **CREDENTIALS,
                                    "api_url": "https://ops:hunter2@api.example.io/profitstream?token=abc123"})
        with mock.patch.object(module, "missing_tools", return_value=[]):
            code, out = DiagnosticsTests.run_status(self, ctx)
            _, text = DiagnosticsTests.run_status(self, ctx, as_json=False)
        report = json.loads(out)
        self.assertEqual((1, False), (code, report["ready"]))
        self.assertEqual({"url": None, "source": "plugin setting",
                          "error": "it contains a user name or password; the API key setting carries the "
                                   "credential"}, report["apiEndpoint"])
        self.assertIn("  API endpoint: none, the plugin setting is invalid (it contains a user name or password; "
                      "the API key setting carries the credential)", text.splitlines())
        for leaked in ("hunter2", "abc123", "ops:", SECRET):
            self.assertNotIn(leaked, out + text)

    # ── the real scripts, with every competing source planted ──────────

    def plant_competing_sources(self):
        """A crontab install's env file and the CLI's own config.yaml, both
        pointing elsewhere. AMBIENT plays the shell that started Hermes."""
        config_dir = self.tmp / ".config" / "revenium"
        config_dir.mkdir(parents=True)
        (config_dir / "config.yaml").write_text(
            "key: cli-config-key\napi-url: https://cli-config.example.invalid/profitstream\nteam-id: cli-team\n")
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "env").write_text("REVENIUM_API_URL=https://env-file.example.invalid/profitstream\n"
                                        "REVENIUM_API_KEY=env-file-key\nREVENIUM_TEAM_ID=env-file-team\n")
        self.bin = self.tmp / ".local" / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.cli_log = self.tmp / "revenium-calls.log"
        fake = self.bin / "revenium"
        fake.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            printf '%s|%s|%s|%s|%s\\n' "$1 $2" "${{REVENIUM_API_URL-<unset>}}" "${{REVENIUM_API_KEY-<unset>}}" \\
              "${{REVENIUM_TEAM_ID-<unset>}}" "${{REVENIUM_ANALYTICS_API_URL-<unset>}}" >> "{self.cli_log}"
            for a in "$@"; do [[ "$a" == "--help" ]] && exit 0; done
            case "$*" in
              "config show"*) echo "Team ID:    TEAM01" ;;
              *"budget-rules list"*) echo '[]' ;;
              *"budget-rules create"*) echo '{{"id": "NEW01"}}' ;;
              *) echo '{{}}' ;;
            esac
            """))
        fake.chmod(0o755)
        self.process_env = {**self.AMBIENT, "HOME": str(self.tmp), "PATH": f"{self.bin}:/usr/bin:/bin"}
        # $HOME/.local/bin is the one place ensure_path cannot shadow, so no
        # real revenium CLI on this host can run with real credentials.
        resolved = subprocess.run(
            ["bash", "-c", 'source "$1/common.sh"; ensure_path; command -v revenium', "_",
             str(self.plugin_dir / "scripts")],
            capture_output=True, text=True, env={**os.environ, **self.process_env}).stdout.strip()
        if resolved != str(fake):
            raise RuntimeError(f"scripts would run {resolved!r}, not the fake CLI; refusing to continue")

    def cli_calls(self):
        lines = self.cli_log.read_text().splitlines() if self.cli_log.exists() else []
        return [tuple(line.split("|")) for line in lines]

    def tick_with_real_cron(self, settings):
        self.plant_competing_sources()
        # A rule and a queued tool event, so the guardrail and tool-event
        # stages make CLI calls of their own.
        (self.state / "config.json").write_text('{"ruleIds": ["r1"]}')
        (self.state / "tool-events").mkdir(exist_ok=True)
        (self.state / "tool-events" / "s1.jsonl").write_text(
            '{"sid":"s1","ts":1700000000,"tool":"terminal","tool_call_id":"t1",'
            '"duration_ms":5,"success":true,"error":null,"sid_source":"payload"}\n')
        ctx, _, module = self.load({**GRANT_ALL, **CREDENTIALS, **settings})
        ctx.fire("pre_llm_call", session_id="s1")
        recorded = RecordingScheduler.created[0]
        scheduler_mod = sys.modules[module.__name__.rsplit(".", 1)[0] + ".scheduler"]
        with mock.patch.object(module, "missing_tools", return_value=[]), \
                mock.patch.dict(os.environ, self.process_env):
            outcome = scheduler_mod.PipelineScheduler(recorded.paths, recorded.cron_script, recorded.plan).tick()
        return outcome, self.cli_calls()

    def assert_every_call_used(self, calls, url):
        self.assertNotEqual([], calls)
        self.assertEqual({(url, SECRET, "team-1", "<unset>")}, {call[1:] for call in calls}, calls)

    def test_a_scheduled_tick_sends_every_cli_call_to_the_default_endpoint_whatever_else_is_configured(self):
        outcome, calls = self.tick_with_real_cron({})
        self.assertEqual("ok", outcome)
        self.assertLessEqual({"config show", "guardrails enforcement-rules", "meter tool-event"},
                             {call[0] for call in calls})
        self.assert_every_call_used(calls, self.PRODUCTION)

    def test_a_scheduled_tick_sends_every_cli_call_to_an_explicit_endpoint_whatever_else_is_configured(self):
        outcome, calls = self.tick_with_real_cron({"api_url": self.CUSTOM})
        self.assertEqual("ok", outcome)
        self.assert_every_call_used(calls, self.CUSTOM)

    def test_budget_setup_sends_every_cli_call_to_the_same_endpoint_as_the_scheduled_tick(self):
        runner = RealSetupRunner(self, rules=[])
        runner.env_overrides = {}  # HOME and PATH come from process_env, as they would from Hermes
        self.plant_competing_sources()
        self.ctx, _, _ = self.load({**CREDENTIALS, "api_url": self.CUSTOM}, command_runner=runner)
        args = SimpleNamespace(action="budgets", hard_limit="50", period="MONTHLY", shadow_mode=False,
                               autonomous=False, interactive=False)
        with mock.patch("builtins.print"), mock.patch.dict(os.environ, self.process_env):
            code = self.ctx.cli["revenium"][1](args)
        calls = self.cli_calls()
        self.assertEqual(0, code, runner.completed.stderr)
        self.assertIn("guardrails budget-rules", {call[0] for call in calls})
        self.assert_every_call_used(calls, self.CUSTOM)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="revenium-sched-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("REVENIUM_")}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.path.insert(0, str(SKILL))
        self.addCleanup(sys.path.remove, str(SKILL))
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules)
                                 if k == "revenium_hermes" or k.startswith("revenium_hermes.")])
        from revenium_hermes import scheduler, state
        self.scheduler_mod, self.state_mod = scheduler, state
        self.paths = state.StatePaths(hermes_home=self.tmp, state_dir=self.tmp / "state")
        self.paths.state_dir.mkdir()
        self.runs: list = []

    def runner(self, argv, **kwargs):
        self.runs.append((argv, kwargs["env"]))
        return SimpleNamespace(returncode=0)

    def make(self, plan):
        return self.scheduler_mod.PipelineScheduler(
            self.paths, self.tmp / "cron.sh", lambda: plan, runner=self.runner, clock=lambda: 10_000.0)

    def test_a_crontab_heartbeat_younger_than_150_seconds_owns_the_tick(self):
        plan = self.scheduler_mod.TickPlan(True, "", {})
        (self.paths.state_dir / "cron-heartbeat").write_text("9851")
        self.assertEqual("skipped", self.make(plan).tick())
        self.assertEqual([], self.runs)
        (self.paths.state_dir / "cron-heartbeat").write_text("9850")
        (self.paths.state_dir / "plugin-runtime.json").unlink()
        self.assertEqual("ok", self.make(plan).tick())
        self.assertEqual(1, len(self.runs))

    def test_the_consent_refresh_runs_even_when_the_crontab_owns_the_tick(self):
        refreshed = []
        scheduler = self.scheduler_mod.PipelineScheduler(
            self.paths, self.tmp / "cron.sh", lambda: self.scheduler_mod.TickPlan(True, "", {}),
            runner=self.runner, clock=lambda: 10_000.0, refresh=lambda: refreshed.append(True))
        (self.paths.state_dir / "cron-heartbeat").write_text("9900")
        self.assertEqual("skipped", scheduler.tick())
        self.assertEqual([True], refreshed)
        self.assertEqual([], self.runs)
        self.assertEqual("crontab owns the pipeline",
                         json.loads(self.paths.plugin_runtime_file.read_text())["lastSkipReason"])

    def test_a_failing_refresh_never_stops_the_tick(self):
        def boom():
            raise RuntimeError("settings unreadable")
        scheduler = self.scheduler_mod.PipelineScheduler(
            self.paths, self.tmp / "cron.sh", lambda: self.scheduler_mod.TickPlan(True, "", {}),
            runner=self.runner, clock=lambda: 10_000.0, refresh=boom)
        with self.assertLogs("revenium_hermes", level="WARNING"):
            self.assertEqual("ok", scheduler.tick())

    def test_a_tick_marks_itself_as_the_plugin_runner_and_keeps_the_key_out_of_its_record(self):
        plan = self.scheduler_mod.TickPlan(True, "", {"REVENIUM_API_KEY": SECRET})
        self.make(plan).tick()
        argv, env = self.runs[0]
        self.assertEqual(["bash", str(self.tmp / "cron.sh")], argv)
        self.assertEqual("plugin", env["REVENIUM_CRON_RUNNER"])
        self.assertEqual(SECRET, env["REVENIUM_API_KEY"])
        self.assertEqual(str(self.paths.state_dir), env["REVENIUM_STATE_DIR"])
        self.assertNotIn(SECRET, (self.paths.state_dir / "plugin-runtime.json").read_text())

    def test_a_tick_drops_shell_startup_files_and_exported_functions_from_its_environment(self):
        plan = self.scheduler_mod.TickPlan(True, "", {"REVENIUM_API_KEY": SECRET})
        inherited = {"BASH_ENV": str(self.tmp / "rc"), "ENV": str(self.tmp / "rc"),
                     "BASH_FUNC_revenium%%": "() { echo hijacked; }", "LANG": "C.UTF-8"}
        with mock.patch.dict(os.environ, inherited):
            self.make(plan).tick()
        _, env = self.runs[0]
        self.assertEqual([], [name for name in ("BASH_ENV", "ENV", "BASH_FUNC_revenium%%") if name in env])
        self.assertEqual(("C.UTF-8", SECRET), (env["LANG"], env["REVENIUM_API_KEY"]))

    def test_a_tick_passes_only_the_allowlisted_host_environment(self):
        plan = self.scheduler_mod.TickPlan(True, "", {"REVENIUM_API_KEY": SECRET})
        with mock.patch.dict(os.environ, {**HOST_SECRETS, **HOST_NEEDED}):
            self.make(plan).tick()
        _, env = self.runs[0]
        assert_allowlisted_env(self, env)
        self.assertEqual(SECRET, env["REVENIUM_API_KEY"])

    def test_a_tick_takes_credentials_and_endpoint_from_its_plan_not_the_process_environment(self):
        plan = self.scheduler_mod.TickPlan(True, "", {"REVENIUM_API_KEY": SECRET,
                                                      "REVENIUM_API_URL": "https://api.revenium.ai/profitstream"})
        inherited = {"REVENIUM_API_URL": "https://ambient.example.invalid/profitstream",
                     "REVENIUM_API_KEY": "ambient-key", "REVENIUM_TEAM_ID": "ambient-team",
                     "REVENIUM_ANALYTICS_API_URL": "https://ambient-analytics.example.invalid",
                     "REVENIUM_CRON_SETTLE_SECONDS": "30"}
        with mock.patch.dict(os.environ, inherited):
            self.make(plan).tick()
        _, env = self.runs[0]
        self.assertEqual(("https://api.revenium.ai/profitstream", SECRET),
                         (env["REVENIUM_API_URL"], env["REVENIUM_API_KEY"]))
        self.assertEqual([], [name for name in ("REVENIUM_TEAM_ID", "REVENIUM_ANALYTICS_API_URL") if name in env])
        self.assertEqual("30", env["REVENIUM_CRON_SETTLE_SECONDS"])

    def test_a_second_process_skips_a_tick_another_ran_under_50_seconds_ago(self):
        plan = self.scheduler_mod.TickPlan(True, "", {})
        self.state_mod.write_json_atomic(self.paths.plugin_runtime_file, {"lastTickStartedAt": 9_951.0})
        self.assertEqual("skipped", self.make(plan).tick())
        self.state_mod.write_json_atomic(self.paths.plugin_runtime_file, {"lastTickStartedAt": 9_950.0})
        self.assertEqual("ok", self.make(plan).tick())
        self.assertEqual(1, len(self.runs))

    def test_a_declined_plan_records_why_and_runs_nothing(self):
        plan = self.scheduler_mod.TickPlan(False, "missing REVENIUM_API_KEY")
        self.assertEqual("skipped", self.make(plan).tick())
        record = json.loads(self.paths.plugin_runtime_file.read_text())
        self.assertEqual("missing REVENIUM_API_KEY", record["lastSkipReason"])
        self.assertEqual([], self.runs)


class HookStderrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="revenium-hookerr-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        sys.path.insert(0, str(SKILL))
        self.addCleanup(sys.path.remove, str(SKILL))
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules)
                                 if k == "revenium_hermes" or k.startswith("revenium_hermes.")])
        from revenium_hermes import hook_bridge
        self.bridge = hook_bridge

    def run_script(self, body):
        script = self.tmp / "pre_llm_call.sh"
        script.write_text("cat >/dev/null\n" + body)
        return self.bridge.run_hook_script(script, "pre_llm_call", {"session_id": "s1"}, {})

    def test_a_warn_band_line_on_stderr_reaches_the_plugin_log(self):
        with self.assertLogs("revenium_hermes", level="WARNING") as logs:
            self.run_script("echo 'revenium: budget Monthly is at 91% of its limit' >&2\necho '{}'\n")
        self.assertEqual(1, len(logs.records))
        self.assertIn("budget Monthly is at 91%", logs.output[0])

    def test_stderr_is_stripped_of_control_characters_and_bounded(self):
        body = ("printf 'ok\\033[31m red\\a end\\n' >&2\n"
                "printf 'x%.0s' $(seq 1 900) >&2; echo >&2\n"
                "for i in 1 2 3 4 5 6 7 8; do echo \"line $i\" >&2; done\n")
        with self.assertLogs("revenium_hermes", level="WARNING") as logs:
            self.run_script(body)
        messages = [r.getMessage() for r in logs.records]
        self.assertEqual(self.bridge.STDERR_MAX_LINES, len(messages))
        self.assertTrue(all(not any(ord(c) < 32 or ord(c) == 127 for c in m) for m in messages), messages)
        self.assertIn("ok[31m red end", messages[0])
        self.assertTrue(all(len(m) <= 500 + len("revenium: pre_llm_call.sh: ") for m in messages))
        self.assertTrue(any(m.endswith("x" * 500) for m in messages))

    def test_a_hook_script_runs_without_the_hosts_bash_env_file_or_exported_functions(self):
        ran = self.tmp / "bash-env-ran"
        rc = self.tmp / "rc"
        rc.write_text(f'touch "{ran}"\n')
        body = (f'state=clean\n[ -e "{ran}" ] && state=bash-env-ran\n'
                'declare -F revenium >/dev/null && state="$state+function-imported"\n'
                'printf \'{"context": "%s"}\\n\' "$state"\n')
        with mock.patch.dict(os.environ, {"BASH_ENV": str(rc), "BASH_FUNC_revenium%%": "() { echo hijacked; }"}):
            self.assertEqual({"context": "clean"}, self.run_script(body))

    def test_a_hook_script_gets_no_revenium_credentials_or_endpoint_from_the_host(self):
        body = 'printf \'{"context": "%s|%s"}\\n\' "${REVENIUM_API_URL-unset}" "${REVENIUM_API_KEY-unset}"\n'
        with mock.patch.dict(os.environ, {"REVENIUM_API_URL": "https://ambient.example.invalid/profitstream",
                                          "REVENIUM_API_KEY": "ambient-key"}):
            self.assertEqual({"context": "unset|unset"}, self.run_script(body))

    def test_a_hook_script_gets_only_the_allowlisted_host_environment(self):
        dump = self.tmp / "hook-env.json"
        body = (f'python3 -c \'import json, os; json.dump(dict(os.environ), open("{dump}", "w"))\'\n'
                "echo '{}'\n")
        with mock.patch.dict(os.environ, {**HOST_SECRETS, **HOST_NEEDED}):
            self.run_script(body)
        assert_allowlisted_env(self, json.loads(dump.read_text()))

    def test_a_silent_hook_logs_nothing(self):
        with captured_logs("revenium_hermes", logging.WARNING) as records:
            self.run_script("echo '{}'\n")
        self.assertEqual([], [r.getMessage() for r in records])


class ClassifierProfileConsentTests(unittest.TestCase):
    def test_another_profiles_consent_comes_from_its_own_state_dir_not_the_process_override(self):
        tmp = Path(tempfile.mkdtemp(prefix="revenium-profile-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        granting = tmp / "process-consent.json"
        granting.write_text(json.dumps({"classifyTasks": True}))
        env = {"HERMES_HOME": str(tmp), "REVENIUM_CONSENT_FILE": str(granting)}
        with mock.patch.dict(os.environ, env):
            spec = importlib.util.spec_from_file_location(
                "_profile_consent_classifier", SKILL / "plugins" / "revenium-classifier" / "classifier.py")
            classifier = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(classifier)
        process = classifier._module_paths()
        profile = process._replace(state_dir=tmp / "profiles" / "work" / "state" / "revenium")
        self.assertTrue(classifier.consent_granted("classifyTasks", process))
        self.assertFalse(classifier.consent_granted("classifyTasks", profile))
        profile.state_dir.mkdir(parents=True)
        (profile.state_dir / "consent.json").write_text(json.dumps({"classifyTasks": True}))
        self.assertTrue(classifier.consent_granted("classifyTasks", profile))

    def load_with_bound_home(self, grants_by_home):
        """Load the classifier as a gateway serving several profiles would:
        HERMES_HOME is the root at import, and Hermes binds each profile's
        home per call. Each home in grants_by_home gets its own consent.json."""
        tmp = Path(tempfile.mkdtemp(prefix="revenium-bound-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        homes = {name: tmp if name == "root" else tmp / "profiles" / name for name in grants_by_home}
        for name, granted in grants_by_home.items():
            state = homes[name] / "state" / "revenium"
            state.mkdir(parents=True)
            (state / "consent.json").write_text(json.dumps({"classifyTasks": granted}))
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("REVENIUM_", "HERMES_"))}
        with mock.patch.dict(os.environ, {**clean, "HERMES_HOME": str(tmp)}, clear=True):
            spec = importlib.util.spec_from_file_location(
                "_bound_home_classifier", SKILL / "plugins" / "revenium-classifier" / "classifier.py")
            classifier = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(classifier)
        bound = [homes["root"]]
        constants = SimpleNamespace(get_hermes_home=lambda: bound[0])
        patcher = mock.patch.dict(sys.modules, {"hermes_constants": constants})
        patcher.start()
        self.addCleanup(patcher.stop)
        return classifier, homes, bound

    def test_a_session_with_no_profile_row_takes_consent_from_the_profile_hermes_bound(self):
        classifier, homes, bound = self.load_with_bound_home({"root": True, "work": False})
        bound[0] = homes["work"]
        paths = classifier._paths_for_session("20261222_101500_abc123")
        self.assertEqual(homes["work"] / "state" / "revenium" / "markers", paths.markers_dir)
        self.assertFalse(classifier.consent_granted("classifyTasks", paths))
        bound[0] = homes["root"]
        self.assertTrue(classifier.consent_granted(
            "classifyTasks", classifier._paths_for_session("20261222_101500_abc123")))

    def test_a_profile_that_granted_is_not_held_back_by_the_root_that_refused(self):
        classifier, homes, bound = self.load_with_bound_home({"root": False, "work": True})
        bound[0] = homes["work"]
        self.assertTrue(classifier.consent_granted("classifyTasks", classifier._module_paths()))
        bound[0] = homes["root"]
        self.assertFalse(classifier.consent_granted("classifyTasks", classifier._module_paths()))


if __name__ == "__main__":
    unittest.main()
