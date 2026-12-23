"""The three hook scripts hand the Hermes payload to python without putting it
on a command line or in the environment.

A tool call's payload carries its arguments and its full result. As a
command-line argument it was readable by every user on the machine through
ps, and a result larger than the argument limit made the exec fail, so the
event was lost. Each test runs a real hook script with a python3 wrapper that
records the arguments and environment of every python3 it starts, then checks
that the payload did its job (the record, marker or warn flag exists) while
its text appeared in neither.
"""
from __future__ import annotations

import json
import os
import sys
import unittest

from tests.test_consent_gates import ALL, ScriptHarness

SECRET = "tool-result-only-the-hook-should-see-7f3a"


class HookPayloadTransportTests(ScriptHarness):
    def setUp(self):
        super().setUp()
        self.python_log = self.tmp / "python3-calls.log"
        # $HOME/.local/bin wins PATH resolution after ensure_path, so every
        # python3 the hook starts goes through this wrapper.
        wrapper = self.bin / "python3"
        wrapper.write_text(
            "#!/bin/bash\n"
            f'{{ printf "ARGS:"; printf " %s" "$@"; printf "\\n"; env | sed "s/^/ENV:/"; }} >> "{self.python_log}"\n'
            f'exec "{sys.executable}" "$@"\n')
        wrapper.chmod(0o755)
        self.consent(ALL)

    def python_calls(self):
        return self.python_log.read_text() if self.python_log.exists() else ""

    def assert_payload_stayed_off_the_command_line(self):
        calls = self.python_calls()
        self.assertIn("ARGS:", calls, "the wrapper never ran, so this test checked nothing")
        self.assertNotIn(SECRET, calls)

    def payload(self, sid="s1", result=SECRET):
        return json.dumps({"session_id": sid, "tool_name": "terminal",
                           "extra": {"tool_call_id": "call-1", "duration_ms": 12,
                                     "result": json.dumps({"output": result})},
                           "tool_input": {"command": f"echo {SECRET}"}})

    def test_post_tool_call_records_the_event_without_the_result_on_a_command_line(self):
        result = self.run_script("post_tool_call.sh", stdin=self.payload())
        self.assertEqual(0, result.returncode, result.stderr)
        records = [json.loads(line) for line in
                   (self.state / "tool-events" / "s1.jsonl").read_text().splitlines()]
        self.assertEqual([("s1", "terminal", "call-1", 12, "payload")],
                         [(r["sid"], r["tool"], r["tool_call_id"], r["duration_ms"], r["sid_source"])
                          for r in records])
        self.assert_payload_stayed_off_the_command_line()

    def test_post_tool_call_records_a_result_larger_than_the_argument_limit(self):
        huge = SECRET + "x" * (os.sysconf("SC_ARG_MAX") + 1)
        result = self.run_script("post_tool_call.sh", stdin=self.payload(result=huge))
        self.assertEqual(0, result.returncode, result.stderr)
        records = (self.state / "tool-events" / "s1.jsonl").read_text().splitlines()
        self.assertEqual(1, len(records))
        self.assertEqual("call-1", json.loads(records[0])["tool_call_id"])

    def test_post_tool_call_still_reads_a_failure_from_the_result(self):
        payload = json.dumps({"session_id": "s1", "tool_name": "terminal",
                              "extra": {"tool_call_id": "call-2",
                                        "result": json.dumps({"exit_code": 3})}})
        self.run_script("post_tool_call.sh", stdin=payload)
        record = json.loads((self.state / "tool-events" / "s1.jsonl").read_text())
        self.assertEqual((False, "exit_code=3"), (record["success"], record["error"]))

    def test_a_halted_pre_tool_call_cancels_the_arc_named_in_the_payload(self):
        (self.state / "guardrail-status.json").write_text(json.dumps({
            "halted": True, "rules": [],
            "haltedRule": {"name": "daily", "metricType": "TOTAL_COST", "windowType": "DAILY",
                           "currentValue": 12, "hardLimit": 10}}))
        markers = self.state / "markers"
        markers.mkdir(exist_ok=True)
        (markers / "s-arc.jsonl").write_text(json.dumps({"kind": "task", "ts": 1.0, "sid": "s-arc"}) + "\n")
        result = self.run_script("pre_tool_call.sh", stdin=self.payload(sid="s-arc"))
        self.assertEqual("block", json.loads(result.stdout)["action"], result.stderr)
        records = [json.loads(line) for line in (markers / "s-arc.jsonl").read_text().splitlines()]
        self.assertEqual(["task", "job"], [r["kind"] for r in records])
        self.assertEqual(("s-arc", "CANCELLED"), (records[1]["sid"], records[1]["status"]))
        self.assert_payload_stayed_off_the_command_line()

    def warn_status(self):
        (self.state / "guardrail-status.json").write_text(json.dumps({
            "halted": False, "rules": [{"ruleId": "r1", "name": "daily", "metricType": "TOTAL_COST",
                                        "windowType": "DAILY", "currentValue": 9, "hardLimit": 10,
                                        "state": "warn"}]}))

    def test_the_warn_band_keys_its_once_per_session_flag_on_the_payload_session(self):
        self.warn_status()
        for script in ("pre_tool_call.sh", "pre_llm_call.sh"):
            with self.subTest(script=script):
                flags = self.state / "markers" / ".warn"
                sid = "s-" + script.split("_")[1]
                result = self.run_script(script, stdin=self.payload(sid=sid))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertTrue((flags / f"{sid}__r1.flag").is_file(),
                                f"{script} did not key the flag on the payload's session: "
                                f"{sorted(p.name for p in flags.iterdir()) if flags.exists() else []}")
                self.assertIn("Guardrail warn: rule 'daily'", result.stderr)
                self.assert_payload_stayed_off_the_command_line()


if __name__ == "__main__":
    unittest.main()
