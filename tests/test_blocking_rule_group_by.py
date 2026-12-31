"""Blocking budget rules are created without a grouping (revenium-cli#19).

The API refuses any groupBy on a BLOCK rule with HTTP 400, and CLI 1.10.0 made
--group-by optional for that reason. An older CLI still demands the flag, so the
only working path is an upgrade, and setup must say that rather than relay a
bare flag error.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'revenium'

# Error text captured from revenium 1.9.0 when --group-by is omitted.
OLD_CLI_ERROR = '{"error":"required flag(s) \\"group-by\\" not set","exit_code":1,"status":0}'


class BlockingRuleGroupByTests(unittest.TestCase):

    def _run_setup(self, create_body, create_exit):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
        os.makedirs(scripts_dir)
        shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
        shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)
        state_dir = os.path.join(tmp, 'state', 'revenium')
        os.makedirs(state_dir)
        with open(os.path.join(state_dir, 'config.json'), 'w') as f:
            json.dump({}, f)
        shim_home = os.path.join(tmp, 'home')
        bin_dir = os.path.join(shim_home, '.local', 'bin')
        os.makedirs(bin_dir)
        argv_log = os.path.join(tmp, 'argv.log')
        fake = os.path.join(bin_dir, 'revenium')
        with open(fake, 'w') as f:
            f.write(
                '#!/usr/bin/env bash\n'
                'case "$1 $2 $3" in\n'
                '  "config show"*) echo "Team ID: team-1"; exit 0 ;;\n'
                '  "guardrails budget-rules --help") exit 0 ;;\n'
                '  "guardrails budget-rules list") echo "[]"; exit 0 ;;\n'
                '  "guardrails budget-rules create")\n'
                '    printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                "    printf '%s\\n' '" + create_body + "'\n"
                '    exit ' + str(create_exit) + ' ;;\n'
                '  *) exit 0 ;;\n'
                'esac\n'
            )
        os.chmod(fake, 0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith('REVENIUM_')}
        env.update({
            'HOME': shim_home,
            'HERMES_HOME': tmp,
            'REVENIUM_STATE_DIR': state_dir,
            'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
        })
        result = subprocess.run(
            ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
             '--hard-limit', '50', '--period', 'DAILY'],
            env=env, capture_output=True, text=True, timeout=30,
        )
        log_path = os.path.join(state_dir, 'revenium-metering.log')
        log = Path(log_path).read_text() if os.path.exists(log_path) else ''
        argv = Path(argv_log).read_text() if os.path.exists(argv_log) else ''
        with open(os.path.join(state_dir, 'config.json')) as f:
            cfg = json.load(f)
        return result, log, argv, cfg

    def test_blocking_create_sends_no_grouping(self):
        body = '{"id":"RULE1","name":"x","windowType":"DAILY","action":"BLOCK"}'
        result, _log, argv, cfg = self._run_setup(body, 0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(argv.splitlines()), 1, argv)
        self.assertIn('--action BLOCK', argv)
        self.assertIn('--filter AGENT:IS:', argv)
        self.assertNotIn('--group-by', argv)
        self.assertEqual(cfg.get('ruleIds'), ['RULE1'])

    def test_a_cli_that_demands_group_by_is_told_to_upgrade(self):
        result, log, _argv, cfg = self._run_setup(OLD_CLI_ERROR, 1)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        out = log + result.stdout + result.stderr
        self.assertIn('revenium CLI 1.10.0 or newer', out)
        self.assertIn('brew upgrade revenium', out)
        self.assertNotIn('rule creation failed (exit', out)
        self.assertNotIn('ruleIds', cfg)

    def test_any_other_create_failure_keeps_the_raw_error(self):
        result, log, _argv, cfg = self._run_setup('{"error":"HTTP 400: bad window"}', 1)
        self.assertNotEqual(result.returncode, 0)
        out = log + result.stdout + result.stderr
        self.assertIn('rule creation failed (exit 1)', out)
        self.assertIn('bad window', out)
        self.assertNotIn('1.10.0', out)
        self.assertNotIn('ruleIds', cfg)


if __name__ == '__main__':
    unittest.main()
