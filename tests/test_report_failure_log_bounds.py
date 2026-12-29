"""Failed report lines are bounded and never carry the command line.

A `revenium` CLI that rejects a request may echo the request back: subscriber
email, session title, job name. The reporters used to log the CLI output
verbatim and, in hermes-report.sh, the whole expanded argv on a `Command:`
line, so a failure copied those values into the long-lived cron log. Each
failure line now carries the ids and the exit code plus `log_excerpt` of the
output: its first non-blank line, control characters as spaces, email-shaped
tokens masked, at most 300 characters.

The fake CLI below fails every `meter completion` call (but answers the
capability probes, config and jobs calls through the normal compat shim) and
prints a first line that names a canary email, then a multi-line echo of the
request with the canary and a 2,000-character title.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from tests._compat_helpers import (
    SCRIPTS_DIR,
    build_session_model_usage,
    build_shim,
    build_state_db,
    run_script,
)

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = ROOT / 'installer'
OUTPUT_CAP = 300
LOG_LINE_RE = re.compile(r'^\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\] \[')

WRAPPER = r'''#!/usr/bin/env bash
real="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/revenium-real"
if [[ "${1:-}" == "meter" && "${2:-}" == "completion" ]]; then
  for a in "$@"; do
    [[ "${a}" == "--help" ]] && exec "${real}" "$@"
  done
  if [[ "${FAIL_FIRST_LINE_LONG:-}" == "1" ]]; then
    printf 'Error: request rejected for %s %s\n' "${CANARY_EMAIL}" "${CANARY_TITLE}"
  else
    printf 'Error: request rejected for %s (HTTP 422)\n' "${CANARY_EMAIL}"
  fi
  printf 'Request echo:\n'
  printf '  --subscriber-email %s\n' "${CANARY_EMAIL}"
  printf '  --trace-name %s\n' "${CANARY_TITLE}"
  printf '\tdetail\rwith control chars\n'
  exit 1
fi
exec "${real}" "$@"
'''


def _session(sid):
    return {
        'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
        'input_tokens': 100, 'output_tokens': 50, 'cache_read': 0, 'cache_write': 0,
        'reasoning': 0, 'estimated_cost': '0', 'api_calls': 1,
        'started_at': 1715514000.0, 'ended_at': 1715514000.0,
        'billing_provider': 'anthropic',
    }


class _FailingCliHarness(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='gsd-report-failure-log-')
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.hermes_home = os.path.join(self.tmpdir, 'hh')
        self.state_dir = os.path.join(self.hermes_home, 'state', 'revenium')
        self.markers_dir = os.path.join(self.state_dir, 'markers')
        os.makedirs(self.markers_dir, mode=0o700)
        self.state_db = os.path.join(self.hermes_home, 'state.db')
        self.shim_home = os.path.join(self.tmpdir, 'home')
        self.bin_dir = os.path.join(self.shim_home, '.local', 'bin')
        os.makedirs(self.bin_dir)
        build_shim(os.path.join(self.bin_dir, 'revenium-real'))
        wrapper = os.path.join(self.bin_dir, 'revenium')
        with open(wrapper, 'w') as f:
            f.write(WRAPPER)
        os.chmod(wrapper, 0o755)
        self.canary = f'leak-canary-{uuid.uuid4().hex}@example.invalid'
        self.title = 'T' * 2000
        self.inv_log = os.path.join(self.tmpdir, 'inv.log')

    def run_report(self, first_line_long=False):
        env = {
            **os.environ,
            'HOME': self.shim_home,
            'HERMES_HOME': self.hermes_home,
            'REVENIUM_STATE_DIR': self.state_dir,
            'PATH': self.bin_dir + os.pathsep + os.environ.get('PATH', ''),
            'INVOCATIONS_LOG': self.inv_log,
            'TZ': 'UTC',
            'REVENIUM_ORGANIZATION_NAME': '',
            'CANARY_EMAIL': self.canary,
            'CANARY_TITLE': self.title,
            'FAIL_FIRST_LINE_LONG': '1' if first_line_long else '',
        }
        rc, _inv, output = run_script(SCRIPTS_DIR / 'hermes-report.sh', env, self.inv_log)
        self.assertEqual(rc, 0, f'hermes-report.sh failed (rc={rc}): {output}')
        log_path = os.path.join(self.state_dir, 'revenium-metering.log')
        with open(log_path, encoding='utf-8', errors='replace') as f:
            log = f.read()
        return log, output

    def ledger_text(self, name):
        path = os.path.join(self.state_dir, name)
        if not os.path.exists(path):
            return ''
        with open(path) as f:
            return f.read()

    def assert_bounded(self, log, output, failure_re, expected_count):
        combined = log + output
        self.assertNotIn(self.canary, combined, 'canary email leaked into the log or output')
        self.assertNotIn('T' * 301, combined, 'request echo leaked into the log or output')
        self.assertNotIn('Request echo', combined)
        self.assertNotIn('--transaction-id', combined, 'argv leaked into the log or output')
        self.assertNotIn('--subscriber-email', combined)
        for line in log.splitlines():
            self.assertFalse(re.search(r'\] Command: ', line), f'argv dump line present: {line[:200]}')
            # Every physical line starts with a log timestamp, so no failure
            # line carried an embedded newline into the file.
            if line:
                self.assertRegex(line, LOG_LINE_RE)
        failures = [l for l in log.splitlines() if failure_re.search(l)]
        self.assertEqual(
            len(failures), expected_count,
            f'expected {expected_count} failure line(s) matching {failure_re.pattern}:\n{log}')
        for line in failures:
            excerpt = line.split(' output=', 1)[1]
            self.assertLessEqual(len(excerpt), OUTPUT_CAP, excerpt[:400])
            self.assertIn('<redacted-email>', excerpt)
            self.assertTrue(excerpt.startswith('Error: request rejected for'), excerpt[:200])
        return failures


class PerMarkerFailureTests(_FailingCliHarness):
    def test_per_marker_failure_line_is_bounded(self):
        sid = 'fail-sid-marker'
        build_state_db(self.state_db, [_session(sid)])
        pair = [
            {'muid': 'fail-muid-g', 'ts': 1715515000.5, 'sid': sid, 'task_type': 'code_review',
             'operation_type': 'GUARDRAIL', 'trace_id': sid},
            {'muid': 'fail-muid-c', 'ts': 1715515000.5, 'sid': sid, 'task_type': 'code_review',
             'operation_type': 'CHAT', 'trace_id': sid},
        ]
        with open(os.path.join(self.markers_dir, f'{sid}.jsonl'), 'w') as f:
            for m in pair:
                f.write(json.dumps(m, separators=(',', ':')) + '\n')

        log, output = self.run_report()
        self.assert_bounded(
            log, output,
            re.compile(rf'\] Failed: session={sid} muid=fail-muid-c exit=1 output='), 1)
        self.assertNotIn(f'HERMES:{sid}:', self.ledger_text('revenium-hermes.ledger'))


class MarkerlessFailureTests(_FailingCliHarness):
    def test_markerless_failure_line_is_bounded(self):
        sid = 'fail-sid-markerless'
        build_state_db(self.state_db, [_session(sid)])

        # A first line longer than the cap exercises the 300-character cut.
        log, output = self.run_report(first_line_long=True)
        failures = self.assert_bounded(
            log, output, re.compile(rf'\] Failed: session={sid} exit=1 output='), 1)
        self.assertEqual(len(failures[0].split(' output=', 1)[1]), OUTPUT_CAP)
        self.assertNotIn(' muid=', failures[0])
        self.assertNotIn(f'HERMES:{sid}:', self.ledger_text('revenium-hermes.ledger'))


class AuxFailureTests(_FailingCliHarness):
    def test_aux_failure_line_is_bounded(self):
        sid = 'fail-sid-aux'
        build_state_db(self.state_db, [_session(sid)])
        build_session_model_usage(self.state_db, [{
            'session_id': sid, 'model': 'claude-3-5-haiku', 'billing_provider': 'anthropic',
            'billing_base_url': '', 'billing_mode': '', 'task': 'approval',
            'api_call_count': 3, 'input_tokens': 40, 'output_tokens': 10,
            'cache_read_tokens': 0, 'cache_write_tokens': 0, 'estimated_cost_usd': 0.002,
            'first_seen': 1715514500.0, 'last_seen': 1715514600.0,
        }])

        log, output = self.run_report()
        self.assert_bounded(
            log, output,
            re.compile(rf'\] Aux failed: session={sid} label=\S+ exit=1 output='), 1)
        self.assertNotIn(f'AUX:{sid}|', self.ledger_text('revenium-aux.ledger'))
        self.assertNotIn(f'HERMES:{sid}:', self.ledger_text('revenium-hermes.ledger'))


class StaticLoggingTests(unittest.TestCase):
    LOG_CALL = re.compile(r'^\s*(?:warn|info|error|log)\s')

    def _scripts(self):
        files = sorted(SCRIPTS_DIR.glob('*.sh'))
        if INSTALLER_DIR.is_dir():
            files += sorted(INSTALLER_DIR.glob('*.sh'))
        self.assertTrue(files)
        return files

    def test_no_reporter_logs_argv_or_raw_cli_output(self):
        offenders = []
        excerpt_calls = 0
        for path in self._scripts():
            for lineno, line in enumerate(path.read_text().splitlines(), 1):
                if line.lstrip().startswith('#'):
                    continue
                if re.search(r'output=\$\{?cmd_output\}?', line):
                    offenders.append(f'{path.name}:{lineno}: raw cmd_output after output=')
                if not self.LOG_CALL.match(line):
                    continue
                if re.search(r'\$\{cmd\[[*@]\]\}', line):
                    offenders.append(f'{path.name}:{lineno}: expanded cmd array in a log line')
                stripped = line.replace('$(log_excerpt "${cmd_output}")', '')
                if 'cmd_output' in stripped:
                    offenders.append(f'{path.name}:{lineno}: cmd_output in a log line without log_excerpt')
                excerpt_calls += line.count('$(log_excerpt "${cmd_output}")')
        self.assertEqual(offenders, [])
        # The five failure lines: aux, per-marker, markerless, tool event, api event.
        self.assertGreaterEqual(excerpt_calls, 5)


class LogExcerptHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='gsd-log-excerpt-')
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def excerpt(self, text):
        hh = os.path.join(self.tmpdir, 'hh')
        env = {
            **os.environ,
            'HOME': self.tmpdir,
            'HERMES_HOME': hh,
            'REVENIUM_STATE_DIR': os.path.join(hh, 'state', 'revenium'),
            'EXCERPT_INPUT': text,
        }
        script = (
            'source "$1"\n'
            'out=$(log_excerpt "${EXCERPT_INPUT}"); rc=$?\n'
            'printf "%s" "${out}"\n'
            'exit "${rc}"\n'
        )
        result = subprocess.run(
            ['bash', '-c', script, 'bash', str(SCRIPTS_DIR / 'common.sh')],
            env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode('utf-8', 'replace')

    def test_first_non_blank_line_only(self):
        self.assertEqual(self.excerpt('\n   \n\t\nfirst real line\nsecond line\n'), 'first real line')

    def test_control_characters_become_spaces(self):
        self.assertEqual(self.excerpt('a\tb\rc\x01d\x1be\x7ff'), 'a b c d e f')

    def test_email_tokens_are_masked(self):
        out = self.excerpt('rejected alice.o+x@example.com and bob@mail.sub.example.invalid now')
        self.assertEqual(out, 'rejected <redacted-email> and <redacted-email> now')

    def test_never_exceeds_cap(self):
        out = self.excerpt('E' * 5000 + '\nmore')
        self.assertEqual(len(out), OUTPUT_CAP)
        out = self.excerpt(('x@example.com ' * 400))
        self.assertLessEqual(len(out), OUTPUT_CAP)
        self.assertNotIn('x@example.com', out)

    def test_empty_input_prints_nothing(self):
        self.assertEqual(self.excerpt(''), '')
        self.assertEqual(self.excerpt('\n\n  \n'), '')


if __name__ == '__main__':
    unittest.main()
