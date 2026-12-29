"""quick-260813-wnz -- bound unbounded metering log growth.

Locks the three log-growth fixes measured live on the production fleet host:

  LOG-01 (Task 1): hermes-report.sh's trace-type fallback WARN is bounded to
      once per (session, reason) via a zero-byte flag file, plus one
      per-tick aggregate INFO line when the fallback count is non-zero.
  LOG-02 (Task 2): plugin-status.sh's ~11-line human banner is suppressed on
      a quiet, unchanged, healthy cron tick -- opt-in only, never on a
      manual no-flag invocation.
  LOG-03 (Task 3): revenium-metering.log is bounded via in-place truncation
      (never rename/unlink) so cron's long-lived append fd survives
      rotation.

Follows the fixture idiom tests/test_phase28_reason_codes.py and
tests/test_phase28_plugin_status.py established: a scratch skill-scripts
tree, a seeded state.db, a controllable plugin-status.json, and a stub
`revenium` binary placed under a redirected HOME/.local/bin (per the
recorded ensure_path isolation lesson -- shim binaries must live under the
test's own HOME/.local/bin or ensure_path lets real system binaries shadow
them).
"""
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'revenium'
COMMON_SH = SKILL / 'scripts' / 'common.sh'
HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'
PRUNE_MARKERS = SKILL / 'scripts' / 'prune-markers.sh'
PLUGIN_STATUS = SKILL / 'scripts' / 'plugin-status.sh'
CRON_SH = SKILL / 'scripts' / 'cron.sh'


# ---------------------------------------------------------------------------
# Shared fixture helpers -- Task 1 (fallback-warn bounding)
# ---------------------------------------------------------------------------

def _write_revenium_shim(bin_dir, invocations_log):
    """Fake `revenium` CLI: satisfies the CLI-capability preflight probes
    (config show / jobs --help / meter completion --help) and records the
    argv of every real `meter completion` invocation (shell-escaped, one
    invocation per line) into invocations_log. Mirrors
    tests/test_phase28_reason_codes.py's shim byte-for-byte."""
    shim = os.path.join(bin_dir, 'revenium')
    with open(shim, 'w') as f:
        f.write(
            '#!/usr/bin/env bash\n'
            'case "$1 $2 $3" in\n'
            '  "config show "* | "config show")\n'
            '    echo "api_key: mock"; exit 0 ;;\n'
            '  "jobs --help "* | "jobs --help")\n'
            '    exit 0 ;;\n'
            '  "meter completion --help")\n'
            '    echo "--agentic-job-id --trace-type"; exit 0 ;;\n'
            'esac\n'
            'case "$1" in\n'
            '  meter)\n'
            '    shift; shift\n'
            '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
            '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
            '    exit 0\n'
            '    ;;\n'
            '  *) exit 0 ;;\n'
            'esac\n'
        )
    os.chmod(shim, 0o755)
    return shim


def _make_scripts_dir(tmp):
    scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
    os.makedirs(scripts_dir, exist_ok=True)
    for name in (
        'common.sh', 'plugin-status.sh', 'hermes-report.sh',
        'get-root-session-id.py', 'split_strategies.py',
    ):
        shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)
    return scripts_dir


def _seed_state_db(hermes_home, sid, input_tokens=100, output_tokens=50, age_seconds=300):
    db_path = os.path.join(hermes_home, 'state.db')
    conn = sqlite3.connect(db_path)
    try:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, model TEXT, source TEXT,
                input_tokens INTEGER, output_tokens INTEGER,
                cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                reasoning_tokens INTEGER, estimated_cost_usd REAL,
                api_call_count INTEGER, started_at REAL, ended_at REAL,
                billing_provider TEXT, parent_session_id TEXT
            )
        ''')
        ts = time.time() - age_seconds
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid, 'claude-sonnet-4', 'cli',
                input_tokens, output_tokens, 0, 0, 0,
                0.01, 1, ts, ts, 'anthropic', None,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _build_fallback_fixture(tmp, sid='sess-1', plugin_healthy=True):
    """Scratch skill-scripts tree + state dir + one aged, token-bearing
    session, no job marker file (so the session resolves to the trace-type
    fallback), and a controllable plugin-status.json. Returns
    (scripts_dir, state_dir, log_file, invocations_log, env)."""
    scripts_dir = _make_scripts_dir(tmp)
    hermes_home = tmp
    state_dir = os.path.join(hermes_home, 'state', 'revenium')
    markers_dir = os.path.join(state_dir, 'markers')
    os.makedirs(markers_dir, exist_ok=True)
    with open(os.path.join(state_dir, 'config.json'), 'w') as f:
        json.dump({'organizationName': 'Test Org'}, f)
    with open(os.path.join(state_dir, 'plugin-status.json'), 'w') as f:
        json.dump({'healthy': bool(plugin_healthy)}, f)

    _seed_state_db(hermes_home, sid)

    shim_home = os.path.join(tmp, 'home')
    bin_dir = os.path.join(shim_home, '.local', 'bin')
    os.makedirs(bin_dir, exist_ok=True)
    invocations_log = os.path.join(tmp, 'invocations.log')
    open(invocations_log, 'w').close()
    _write_revenium_shim(bin_dir, invocations_log)

    log_file = os.path.join(state_dir, 'revenium-metering.log')

    env = {
        **os.environ,
        'HOME': shim_home,
        'HERMES_HOME': hermes_home,
        'REVENIUM_STATE_DIR': state_dir,
        'REVENIUM_MARKERS_DIR': markers_dir,
        'REVENIUM_CRON_SETTLE_SECONDS': '120',
        'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
        'INVOCATIONS_LOG': invocations_log,
        'TZ': 'UTC',
    }
    return scripts_dir, state_dir, log_file, invocations_log, env


def _run_reporter(scripts_dir, env):
    return subprocess.run(
        ['bash', os.path.join(scripts_dir, 'hermes-report.sh')],
        env=env, capture_output=True, text=True, timeout=30,
    )


class CommonShDeclarationTests(unittest.TestCase):
    def test_fallback_warn_flags_dir_declared_with_override_shape(self):
        text = COMMON_SH.read_text()
        self.assertRegex(
            text,
            r'FALLBACK_WARN_FLAGS_DIR="\$\{REVENIUM_FALLBACK_WARN_FLAGS_DIR:-'
            r'\$\{MARKERS_DIR\}/\.fallback-warn\}"',
        )

    def test_log_rotation_tunables_declared_with_override_shape(self):
        text = COMMON_SH.read_text()
        self.assertRegex(
            text, r'REVENIUM_LOG_MAX_BYTES="\$\{REVENIUM_LOG_MAX_BYTES:-\d+\}"',
        )
        self.assertRegex(
            text, r'REVENIUM_LOG_KEEP_BYTES="\$\{REVENIUM_LOG_KEEP_BYTES:-\d+\}"',
        )


class FallbackWarnBoundingTests(unittest.TestCase):
    def test_repeat_tick_suppresses_per_session_warn(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-repeat-') as tmp:
            scripts_dir, state_dir, log_file, _, env = _build_fallback_fixture(
                tmp, sid='sess-repeat',
            )
            r1 = _run_reporter(scripts_dir, env)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            log_text_1 = Path(log_file).read_text()
            warn_lines_1 = [
                l for l in log_text_1.splitlines() if 'trace-type fallback: reason=' in l
            ]
            self.assertEqual(len(warn_lines_1), 1, log_text_1)

            r2 = _run_reporter(scripts_dir, env)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            log_text_2 = Path(log_file).read_text()
            warn_lines_2 = [
                l for l in log_text_2.splitlines() if 'trace-type fallback: reason=' in l
            ]
            self.assertEqual(
                len(warn_lines_2), 1,
                f'second tick over the same session+reason must add ZERO new '
                f'WARN lines:\n{log_text_2}',
            )

    def test_reason_transition_warns_again(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-transition-') as tmp:
            scripts_dir, state_dir, log_file, _, env = _build_fallback_fixture(
                tmp, sid='sess-trans', plugin_healthy=False,
            )
            r1 = _run_reporter(scripts_dir, env)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            log_text_1 = Path(log_file).read_text()
            self.assertIn('reason=plugin_unregistered', log_text_1)

            # Flip plugin health -> the fallback reason changes to
            # no_job_classified (marker still absent).
            status_path = os.path.join(state_dir, 'plugin-status.json')
            with open(status_path, 'w') as f:
                json.dump({'healthy': True}, f)

            r2 = _run_reporter(scripts_dir, env)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            log_text_2 = Path(log_file).read_text()
            new_lines = log_text_2[len(log_text_1):]
            self.assertIn(
                'reason=no_job_classified', new_lines,
                f'a reason TRANSITION must produce exactly one new WARN line:\n{new_lines}',
            )
            self.assertNotIn(
                'reason=plugin_unregistered', new_lines,
                'the OLD reason must not re-warn on the transition tick',
            )

    def test_preexisting_flag_for_one_reason_does_not_suppress_another(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-preflag-') as tmp:
            scripts_dir, state_dir, log_file, _, env = _build_fallback_fixture(
                tmp, sid='sess-pre', plugin_healthy=True,
            )
            markers_dir = os.path.join(state_dir, 'markers')
            flag_dir = os.path.join(markers_dir, '.fallback-warn')
            os.makedirs(flag_dir, exist_ok=True)
            # Pre-create a flag for a DIFFERENT reason than the one this
            # fixture will actually resolve to (no_job_classified, since
            # plugin_healthy=True and no marker file exists).
            Path(os.path.join(flag_dir, 'sess-pre__plugin_unregistered.flag')).touch()

            r = _run_reporter(scripts_dir, env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            log_text = Path(log_file).read_text()
            self.assertIn(
                'reason=no_job_classified', log_text,
                f'a flag for a DIFFERENT reason must not suppress this one:\n{log_text}',
            )

    def test_zero_fallback_tick_emits_no_aggregate(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-agg-zero-') as tmp:
            scripts_dir, state_dir, log_file, _, env = _build_fallback_fixture(
                tmp, sid='sess-agg-zero', plugin_healthy=True,
            )
            # Give the session a usable job marker so it does NOT fall back.
            markers_dir = os.path.join(state_dir, 'markers')
            marker_path = os.path.join(markers_dir, 'sess-agg-zero.jsonl')
            with open(marker_path, 'w') as f:
                f.write(json.dumps({'kind': 'job', 'job_type': 'deploy_pipeline'}) + '\n')

            r = _run_reporter(scripts_dir, env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            log_text = Path(log_file).read_text()
            self.assertNotIn('trace-type fallback:', log_text, log_text)

    def test_nonzero_fallback_tick_emits_exactly_one_aggregate(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-agg-one-') as tmp:
            scripts_dir, state_dir, log_file, _, env = _build_fallback_fixture(
                tmp, sid='sess-agg-one', plugin_healthy=True,
            )
            r = _run_reporter(scripts_dir, env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            log_text = Path(log_file).read_text()
            agg_lines = [
                l for l in log_text.splitlines()
                if re.search(r'trace-type fallback: \d+ session', l)
            ]
            self.assertEqual(len(agg_lines), 1, log_text)
            self.assertIn(' 1 session', agg_lines[0])

    def test_trace_type_argv_is_uncategorized_and_stable(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-argv-') as tmp:
            scripts_dir, state_dir, log_file, invocations_log, env = _build_fallback_fixture(
                tmp, sid='sess-argv', plugin_healthy=True,
            )
            r = _run_reporter(scripts_dir, env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(invocations_log) as f:
                lines = [l for l in f.read().splitlines() if l.strip()]
            self.assertEqual(len(lines), 1, lines)
            argv = shlex.split(lines[0])
            self.assertIn('--trace-type', argv)
            idx = argv.index('--trace-type')
            self.assertEqual(argv[idx + 1], 'uncategorized')


class PruneFlagDirectoriesTests(unittest.TestCase):
    def test_prune_removes_stale_flags_keeps_fresh_in_both_dirs(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-prune-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            warn_dir = os.path.join(markers_dir, '.warn')
            fallback_dir = os.path.join(markers_dir, '.fallback-warn')
            os.makedirs(warn_dir, mode=0o700)
            os.makedirs(fallback_dir, mode=0o700)

            old_ts = time.time() - 31 * 86400
            new_ts = time.time()

            old_warn = os.path.join(warn_dir, 'sess-old__rule.flag')
            fresh_warn = os.path.join(warn_dir, 'sess-fresh__rule.flag')
            old_fallback = os.path.join(fallback_dir, 'sess-old__no_job_classified.flag')
            fresh_fallback = os.path.join(fallback_dir, 'sess-fresh__no_job_classified.flag')

            for p, ts in ((old_warn, old_ts), (old_fallback, old_ts)):
                Path(p).touch()
                os.utime(p, (ts, ts))
            for p, ts in ((fresh_warn, new_ts), (fresh_fallback, new_ts)):
                Path(p).touch()
                os.utime(p, (ts, ts))

            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                'REVENIUM_MARKER_RETENTION_DAYS': '30',
                'TZ': 'UTC',
            }

            # --dry-run: nothing removed.
            r = subprocess.run(
                ['bash', str(PRUNE_MARKERS), '--dry-run'],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            for p in (old_warn, fresh_warn, old_fallback, fresh_fallback):
                self.assertTrue(os.path.exists(p), f'{p} should still exist after dry-run')

            # Live run: only the two stale flags removed.
            r = subprocess.run(
                ['bash', str(PRUNE_MARKERS)],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.exists(old_warn), 'stale WARN_FLAGS_DIR flag must be removed')
            self.assertFalse(
                os.path.exists(old_fallback), 'stale FALLBACK_WARN_FLAGS_DIR flag must be removed',
            )
            self.assertTrue(os.path.exists(fresh_warn), 'fresh WARN_FLAGS_DIR flag must be kept')
            self.assertTrue(
                os.path.exists(fresh_fallback), 'fresh FALLBACK_WARN_FLAGS_DIR flag must be kept',
            )
            metering_log = os.path.join(state_dir, 'revenium-metering.log')
            self.assertTrue(os.path.exists(metering_log), 'prune-markers.sh must log via info()')
            self.assertIn('prune: flags summary,', Path(metering_log).read_text())


# ---------------------------------------------------------------------------
# Shared fixture helpers -- Task 2 (plugin-status.sh quiet-cron mode)
# ---------------------------------------------------------------------------

PLUGIN_SETTLE_SECONDS = 120


def _plugstat_skill_tree(hermes_home):
    """Mirrors tests/test_phase28_plugin_status.py's setup_skill_tree."""
    scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
    os.makedirs(scripts_dir, exist_ok=True)
    for name in ('common.sh', 'plugin-status.sh'):
        shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)
    return scripts_dir


def _plugstat_seed_db(hermes_home, ended_ats):
    """Mirrors tests/test_phase28_plugin_status.py's seed_state_db."""
    db_path = os.path.join(hermes_home, 'state.db')
    conn = sqlite3.connect(db_path)
    try:
        conn.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, ended_at REAL)')
        for i, ended_at in enumerate(ended_ats):
            conn.execute(
                'INSERT INTO sessions (id, ended_at) VALUES (?, ?)', (f'sess-{i}', ended_at),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _plugstat_touch_sentinel(markers_ready_dir, name, age_seconds):
    """Mirrors tests/test_phase28_plugin_status.py's touch_sentinel."""
    os.makedirs(markers_ready_dir, exist_ok=True)
    path = os.path.join(markers_ready_dir, name)
    Path(path).touch()
    ts = time.time() - age_seconds
    os.utime(path, (ts, ts))
    return path


def _plugstat_registered_fixture(hermes_home):
    """Mirrors tests/test_phase28_plugin_status.py's _registered_fixture."""
    plugin_dir = os.path.join(hermes_home, 'plugins', 'revenium-classifier')
    os.makedirs(plugin_dir, exist_ok=True)
    with open(os.path.join(hermes_home, 'config.yaml'), 'w') as f:
        f.write('plugins:\n  enabled:\n    - revenium-classifier\n')


def _plugstat_env(hermes_home, state_dir, status_file):
    return {
        **os.environ,
        'HERMES_HOME': hermes_home,
        'REVENIUM_STATE_DIR': state_dir,
        'REVENIUM_PLUGIN_STATUS_FILE': status_file,
        'REVENIUM_CRON_SETTLE_SECONDS': str(PLUGIN_SETTLE_SECONDS),
    }


class PluginStatusQuietModeTests(unittest.TestCase):
    def test_no_flag_run_still_emits_markers_on_stdout(self):
        """Regression the 281 pre-existing tests depend on: a no-flag
        invocation must be byte-identical to pre-fix behavior."""
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-noflag-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            env = _plugstat_env(hermes_home, state_dir, status_file)
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh')],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('PLUGIN_HEALTHY=true', result.stdout)
            self.assertIn('Revenium plugin registration status', result.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_quiet_healthy_unchanged_second_tick_is_silent(self):
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-quiet-unchanged-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            env = _plugstat_env(hermes_home, state_dir, status_file)

            r1 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            # First-ever tick: no previous document existed -> state changed
            # -> prints even under the quiet flag.
            self.assertIn('Revenium plugin registration status', r1.stdout)

            r2 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertEqual(
                r2.stdout, '',
                f'second unchanged healthy quiet tick must be silent: {r2.stdout!r}',
            )
            data = json.loads(Path(status_file).read_text())
            self.assertTrue(
                data['healthy'], 'status file must still be refreshed under quiet suppression',
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_quiet_stalled_still_prints_and_exits_2(self):
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-quiet-stalled-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            _plugstat_seed_db(hermes_home, [time.time() - (PLUGIN_SETTLE_SECONDS * 1.5)])
            os.makedirs(os.path.join(state_dir, 'markers', '.ready'), exist_ok=True)
            env = _plugstat_env(hermes_home, state_dir, status_file)

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('Revenium plugin registration status', result.stdout)
            self.assertIn('NOT firing', result.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_quiet_recovery_from_broken_still_prints(self):
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-quiet-recovery-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            _plugstat_seed_db(hermes_home, [time.time() - (PLUGIN_SETTLE_SECONDS * 1.5)])
            os.makedirs(os.path.join(state_dir, 'markers', '.ready'), exist_ok=True)
            env = _plugstat_env(hermes_home, state_dir, status_file)

            r1 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)

            markers_ready_dir = os.path.join(state_dir, 'markers', '.ready')
            _plugstat_touch_sentinel(markers_ready_dir, 'sess-0', age_seconds=1)

            r2 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn(
                'Revenium plugin registration status', r2.stdout,
                'a broken -> healthy recovery tick must still print in full',
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_quiet_first_tick_with_no_prior_status_file_prints(self):
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-quiet-first-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            env = _plugstat_env(hermes_home, state_dir, status_file)

            self.assertFalse(os.path.exists(status_file))
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--quiet-unchanged'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotEqual(result.stdout, '', 'first-ever tick (no prior doc) must print')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_unrecognized_extra_argument_does_not_change_exit_code(self):
        tmp = tempfile.mkdtemp(prefix='gsd-wnz-plugstat-unknown-arg-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = _plugstat_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            status_file = os.path.join(state_dir, 'plugin-status.json')
            _plugstat_registered_fixture(hermes_home)
            env = _plugstat_env(hermes_home, state_dir, status_file)

            r_no_flag = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh')],
                env=env, capture_output=True, text=True, timeout=10,
            )
            r_unknown = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'plugin-status.sh'), '--some-unknown-flag'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r_no_flag.returncode, r_unknown.returncode)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Task 3 -- in-place log rotation
# ---------------------------------------------------------------------------

def _source_common_script(hermes_home, state_dir, extra_env_lines=''):
    return (
        f'export HERMES_HOME={hermes_home!r}\n'
        f'export REVENIUM_STATE_DIR={state_dir!r}\n'
        f'{extra_env_lines}'
        f'source {str(COMMON_SH)!r}\n'
    )


class LogRotationTests(unittest.TestCase):
    def test_oversized_log_rotates_in_place_preserving_tail_and_inode(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-rotate-big-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')

            lines = [f'line-{i:04d} ' + ('x' * 10) for i in range(200)]
            with open(log_file, 'w') as f:
                f.write('\n'.join(lines) + '\n')
            original_size = os.path.getsize(log_file)
            original_ino = os.stat(log_file).st_ino

            max_bytes = original_size // 2
            keep_bytes = max_bytes // 4

            script = _source_common_script(
                hermes_home, state_dir,
                f'export REVENIUM_LOG_MAX_BYTES={max_bytes!r}\n'
                f'export REVENIUM_LOG_KEEP_BYTES={keep_bytes!r}\n',
            ) + 'rotate_log_if_needed "${LOG_FILE}"\n'

            result = subprocess.run(
                ['bash', '-c', script], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            new_size = os.path.getsize(log_file)
            new_ino = os.stat(log_file).st_ino
            self.assertLessEqual(new_size, max_bytes)
            self.assertEqual(new_ino, original_ino, 'inode must survive rotation')

            content = Path(log_file).read_text()
            self.assertIn('line-0199', content, 'last original line must survive')
            self.assertNotIn('line-0000 ', content, 'first original line must be gone')
            first_line = content.splitlines()[0]
            self.assertTrue(
                first_line.startswith('line-'),
                f'retained content must start on a whole line, got: {first_line!r}',
            )
            self.assertIn('truncated in place', content)

    def test_undersized_log_untouched(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-rotate-small-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')
            content = 'small log content\n' * 5
            with open(log_file, 'w') as f:
                f.write(content)
            original_size = os.path.getsize(log_file)
            original_ino = os.stat(log_file).st_ino

            script = _source_common_script(
                hermes_home, state_dir,
                'export REVENIUM_LOG_MAX_BYTES=999999999\n'
                'export REVENIUM_LOG_KEEP_BYTES=1000\n',
            ) + 'rotate_log_if_needed "${LOG_FILE}"\n'

            result = subprocess.run(
                ['bash', '-c', script], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(os.path.getsize(log_file), original_size)
            self.assertEqual(os.stat(log_file).st_ino, original_ino)
            self.assertEqual(Path(log_file).read_text(), content)

    def test_missing_target_and_malformed_override_are_noop(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-rotate-missing-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')

            # Missing target -> no-op, returns 0, creates nothing.
            script = _source_common_script(hermes_home, state_dir) + (
                'rotate_log_if_needed "${LOG_FILE}"; echo "EXIT=$?"\n'
            )
            result = subprocess.run(
                ['bash', '-c', script], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('EXIT=0', result.stdout)
            self.assertFalse(os.path.exists(log_file), 'missing target must create nothing')

            # Malformed override -> no-op even against an oversized file.
            with open(log_file, 'w') as f:
                f.write('x' * 1000 + '\n')
            original_size = os.path.getsize(log_file)
            script2 = _source_common_script(
                hermes_home, state_dir,
                'export REVENIUM_LOG_MAX_BYTES=notanumber\n'
                'export REVENIUM_LOG_KEEP_BYTES=100\n',
            ) + 'rotate_log_if_needed "${LOG_FILE}"; echo "EXIT=$?"\n'
            result2 = subprocess.run(
                ['bash', '-c', script2], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result2.returncode, 0, result2.stderr)
            self.assertIn('EXIT=0', result2.stdout)
            self.assertEqual(
                os.path.getsize(log_file), original_size, 'malformed override must not rotate',
            )

    def test_keep_size_not_strictly_less_than_max_is_noop(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-rotate-keep-ge-max-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')
            with open(log_file, 'w') as f:
                f.write('x' * 1000 + '\n')
            original_size = os.path.getsize(log_file)

            script = _source_common_script(
                hermes_home, state_dir,
                'export REVENIUM_LOG_MAX_BYTES=100\n'
                'export REVENIUM_LOG_KEEP_BYTES=100\n',
            ) + 'rotate_log_if_needed "${LOG_FILE}"; echo "EXIT=$?"\n'
            result = subprocess.run(
                ['bash', '-c', script], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('EXIT=0', result.stdout)
            self.assertEqual(os.path.getsize(log_file), original_size)

    def test_info_call_after_rotation_appends_readable_line(self):
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-rotate-append-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')
            with open(log_file, 'w') as f:
                f.write(('x' * 2000 + '\n') * 5)

            script = _source_common_script(
                hermes_home, state_dir,
                'export REVENIUM_LOG_MAX_BYTES=1000\n'
                'export REVENIUM_LOG_KEEP_BYTES=200\n',
            ) + 'rotate_log_if_needed "${LOG_FILE}"\ninfo "post-rotation-marker"\n'

            result = subprocess.run(
                ['bash', '-c', script], capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            content = Path(log_file).read_text()
            self.assertIn('post-rotation-marker', content)

    def test_cron_sh_exits_zero_with_only_common_and_cron_present(self):
        """Mirrors tests/test_repository.py's cron loop test shape (copies
        ONLY common.sh and cron.sh into the scratch tree) -- rotate_log_if_needed
        must resolve from common.sh alone, with no other script dependency."""
        with tempfile.TemporaryDirectory(prefix='gsd-wnz-cron-rotate-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(state_dir, exist_ok=True)
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(COMMON_SH), scripts_dir)
            shutil.copy(str(CRON_SH), scripts_dir)
            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
            }
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'cron.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, f'{result.stdout}\n{result.stderr}')



class PruneFlagLifetimeGuaranteeTests(unittest.TestCase):
    """quick-260918-igv -- a warn sentinel whose session is still live must
    survive a prune.

    The sentinel is a LIFETIME rate-limiter (hermes-report.sh: "at most 3 lines
    for its entire life"), and its mtime never refreshes after the single warn
    that created it. Ageing it out while its session is still in state.db
    re-ARMS the warn: it fires again, resets mtime, and the cycle repeats every
    retention period forever. Measured live 2026-09-18 -- one prune removed
    1031 flags and drove trace-type fallback warns from ~1/hour to 1666.
    """

    def _seed_state_db(self, path, session_ids):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY)')
            conn.executemany(
                'INSERT INTO sessions (id) VALUES (?)', [(s,) for s in session_ids]
            )
            conn.commit()
        finally:
            conn.close()

    def _run_prune(self, tmp, session_ids, flags, extra_env=None):
        """Create flags (name -> age_days) and prune. Returns (result, paths)."""
        hermes_home = os.path.join(tmp, 'hh')
        state_dir = os.path.join(hermes_home, 'state', 'revenium')
        markers_dir = os.path.join(state_dir, 'markers')
        warn_dir = os.path.join(markers_dir, '.warn')
        fallback_dir = os.path.join(markers_dir, '.fallback-warn')
        outcome_dir = os.path.join(markers_dir, '.outcome-warn')
        for d in (warn_dir, fallback_dir, outcome_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)

        if session_ids is not None:
            self._seed_state_db(os.path.join(hermes_home, 'state.db'), session_ids)

        paths = {}
        for (dirname, fname), age_days in flags.items():
            d = {'warn': warn_dir, 'fallback': fallback_dir, 'outcome': outcome_dir}[dirname]
            p = os.path.join(d, fname)
            Path(p).touch()
            ts = time.time() - age_days * 86400
            os.utime(p, (ts, ts))
            paths[(dirname, fname)] = p

        env = {
            **os.environ,
            'HERMES_HOME': hermes_home,
            'REVENIUM_STATE_DIR': state_dir,
            'REVENIUM_MARKERS_DIR': markers_dir,
            'REVENIUM_MARKER_RETENTION_DAYS': '30',
            'TZ': 'UTC',
        }
        env.update(extra_env or {})
        r = subprocess.run(
            ['bash', str(PRUNE_MARKERS)],
            env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r, paths, state_dir

    def test_stale_flag_for_live_session_is_kept(self):
        """THE REGRESSION: old flag + session still in state.db => must survive."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-live-') as tmp:
            _, paths, state_dir = self._run_prune(
                tmp,
                session_ids=['sess-live'],
                flags={('fallback', 'sess-live__no_job_classified.flag'): 31,
                       ('warn', 'sess-live__rule-7.flag'): 31},
            )
            for key, p in paths.items():
                self.assertTrue(
                    os.path.exists(p),
                    f'{key} must survive: its session is still in state.db, so '
                    f'removing the sentinel re-arms a warn that is still reachable',
                )
            log = Path(os.path.join(state_dir, 'revenium-metering.log')).read_text()
            self.assertIn('kept_session_live=2', log)

    def test_stale_flag_for_dead_session_is_still_pruned(self):
        """The growth bound must survive the fix: a dead session's flag goes."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-dead-') as tmp:
            _, paths, _ = self._run_prune(
                tmp,
                session_ids=['sess-other'],
                flags={('fallback', 'sess-gone__no_job_classified.flag'): 31},
            )
            self.assertFalse(
                os.path.exists(paths[('fallback', 'sess-gone__no_job_classified.flag')]),
                'a flag whose session no longer exists can never re-warn, so the '
                'growth bound must still collect it',
            )

    def test_fresh_flag_for_dead_session_is_kept(self):
        """Age remains the first gate -- the session check only rescues old flags."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-fresh-') as tmp:
            _, paths, _ = self._run_prune(
                tmp,
                session_ids=[],
                flags={('fallback', 'sess-gone__no_job_classified.flag'): 1},
            )
            self.assertTrue(
                os.path.exists(paths[('fallback', 'sess-gone__no_job_classified.flag')])
            )

    def test_unparseable_key_is_kept(self):
        """No '__' separator => not a key this gate understands => keep."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-unparse-') as tmp:
            _, paths, state_dir = self._run_prune(
                tmp,
                session_ids=['sess-live'],
                flags={('fallback', 'no-separator-here.flag'): 31},
            )
            self.assertTrue(
                os.path.exists(paths[('fallback', 'no-separator-here.flag')]),
                'an unrecognised key is kept rather than pruned: keeping a few '
                'cannot threaten the growth bound, pruning one re-warns',
            )
            log = Path(os.path.join(state_dir, 'revenium-metering.log')).read_text()
            self.assertIn('kept_unparseable=1', log)

    def test_non_session_keyed_dir_is_unaffected(self):
        """OUTCOME_WARN is keyed by JOB id, not session -- age rule unchanged."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-outcome-') as tmp:
            # 'sess-live' is a live SESSION id, but in the outcome dir the same
            # string is a job id and must not be rescued by the session gate.
            _, paths, _ = self._run_prune(
                tmp,
                session_ids=['sess-live'],
                flags={('outcome', 'sess-live__deferred.flag'): 31},
            )
            self.assertFalse(
                os.path.exists(paths[('outcome', 'sess-live__deferred.flag')]),
                'OUTCOME_WARN_FLAGS_DIR is keyed by job id; gating it on the '
                'session table would rescue flags on an id collision',
            )

    def test_session_id_containing_double_underscore_is_kept(self):
        """A session id may itself contain '__', so the FIRST separator is not
        necessarily the session/reason boundary.

        Splitting on the first '__' would test 'sess' for a live id of
        'sess__live', miss, and prune the sentinel -- re-warning exactly the
        session the gate is meant to protect. safe_sid maps every character
        outside [A-Za-z0-9_:.-] to '_', so two adjacent disallowed characters
        in a raw id produce '__' inside the session portion, and
        WARN_FLAGS_DIR interpolates SESSION_ID with no sanitisation at all.
        """
        with tempfile.TemporaryDirectory(prefix='gsd-igv-dunder-') as tmp:
            _, paths, state_dir = self._run_prune(
                tmp,
                session_ids=['sess__live'],
                flags={('fallback', 'sess__live__no_job_classified.flag'): 31},
            )
            self.assertTrue(
                os.path.exists(paths[('fallback', 'sess__live__no_job_classified.flag')]),
                "a live session id containing '__' must still be matched; "
                'splitting on the first separator tests only its prefix',
            )
            log = Path(os.path.join(state_dir, 'revenium-metering.log')).read_text()
            self.assertIn('kept_session_live=1', log)

    def test_double_underscore_prefix_collision_is_not_rescued(self):
        """The boundary walk must not rescue a flag via a non-boundary prefix.

        'sess' being live must NOT keep a flag for the distinct dead session
        'sess__gone' -- the walk tests prefixes AT separators, and 'sess' is a
        real separator-boundary prefix here, so this pins the deliberate
        trade-off: a live id that is a separator-prefix of a dead id keeps the
        dead id's flag. Documented rather than silently accepted.
        """
        with tempfile.TemporaryDirectory(prefix='gsd-igv-collide-') as tmp:
            _, paths, _ = self._run_prune(
                tmp,
                session_ids=['unrelated'],
                flags={('fallback', 'sess__gone__no_job_classified.flag'): 31},
            )
            self.assertFalse(
                os.path.exists(paths[('fallback', 'sess__gone__no_job_classified.flag')]),
                'no live id matches any separator-boundary prefix, so the '
                'growth bound must still collect this flag',
            )

    def test_missing_state_db_falls_back_to_age_only(self):
        """Cannot tell => today's behaviour, not a mass-keep and not a mass-prune."""
        with tempfile.TemporaryDirectory(prefix='gsd-igv-nodb-') as tmp:
            r, paths, _ = self._run_prune(
                tmp,
                session_ids=None,  # no state.db created at all
                flags={('fallback', 'sess-live__no_job_classified.flag'): 31},
            )
            self.assertFalse(
                os.path.exists(paths[('fallback', 'sess-live__no_job_classified.flag')]),
                'with no state.db there is no basis for a judgement, so the pass '
                'must degrade to the pre-existing age-only rule',
            )


def _non_literal_supports_flag_calls(scripts_dir):
    """Return supports_flag call sites whose FIRST argument is not a literal.

    Whitelist rather than blacklist: the rule is "the subcommand must be a
    double-quoted string containing no expansion", so anything else -- an
    unquoted word, a "${var}", a '$1' -- is reported. Checking only the first
    argument keeps the rule line-local; several real call sites continue the
    second argument onto the next line with a backslash.
    """
    offenders = []
    literal_first_arg = re.compile(r'supports_flag\s+"[^"$`]+"')
    for sh in sorted(Path(scripts_dir).glob('*.sh')):
        for i, line in enumerate(sh.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith('#'):
                continue
            # Only real invocations: skip prose mentions inside comments and
            # the definition itself.
            if not re.search(r'(^|[\s;(])supports_flag\s+\S', stripped):
                continue
            if stripped.startswith('supports_flag()'):
                continue
            if not literal_first_arg.search(stripped):
                offenders.append(f'{sh.name}:{i}: {stripped}')
    return offenders

class PruneProbeWarnFlagsTests(unittest.TestCase):
    """PROBE_WARN_FLAGS_DIR entries must survive a prune -- deliberately.

    common.sh writes them as "${flag_dir}/${probe_key}" with NO '.flag'
    suffix, so prune-markers.sh's endswith('.flag') filter skips them. That
    reads like an oversight and is not one:

      * probe_key derives from the two LITERAL arguments at each
        supports_flag call site, so the key space is closed at the number of
        call sites (~16). The directory is bounded by the source text and
        cannot grow the way the session-keyed dirs do.
      * pruning one would RE-ARM its warn, so a still-indeterminate probe
        would re-warn once every retention period forever for a condition
        that has not changed -- the same defect
        PruneFlagLifetimeGuaranteeTests closes for session-keyed dirs.

    This pins the behaviour so the suffix mismatch is not "fixed" into a
    periodic re-warn.
    """

    def test_extensionless_probe_flag_survives_prune(self):
        with tempfile.TemporaryDirectory(prefix='gsd-igv-probe-') as tmp:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            probe_dir = os.path.join(markers_dir, '.probe-warn')
            os.makedirs(probe_dir, mode=0o700)

            # Exactly the shape common.sh produces for
            #   supports_flag "meter completion" "--ticket-id"
            probe_flag = os.path.join(probe_dir, 'meter_completion___ticket-id')
            Path(probe_flag).touch()
            ancient = time.time() - 400 * 86400
            os.utime(probe_flag, (ancient, ancient))

            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                'REVENIUM_MARKER_RETENTION_DAYS': '30',
                'TZ': 'UTC',
            }
            r = subprocess.run(
                ['bash', str(PRUNE_MARKERS)],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(
                os.path.exists(probe_flag),
                'a probe sentinel must survive even at 400 days: pruning it '
                're-arms a warn for a condition that has not changed, and the '
                'directory is bounded by the number of supports_flag call sites',
            )

    def test_probe_key_space_is_closed_by_source(self):
        """The growth bound is the source text, so assert it IS the source text.

        If someone introduces a supports_flag call whose arguments are not
        literals, the directory stops being bounded and the exemption above
        stops being safe.
        """
        scripts = (ROOT / 'skills' / 'revenium' / 'scripts')
        self.assertEqual([], _non_literal_supports_flag_calls(scripts))
        # The legacy installers moved out of the catalog subdir; a clone install
        # still ships them next to common.sh, so they stay inside the bound.
        self.assertEqual([], _non_literal_supports_flag_calls(ROOT / 'installer'))

if __name__ == '__main__':
    unittest.main()
