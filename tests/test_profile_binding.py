"""One profile per process (third catalog review, decision B).

On a multiplexed gateway one Hermes process sees every profile's sessions.
Classifying or metering another profile's session would send its transcript
to a model, and its spend to Revenium, under this profile's consent and
credentials, and would write into a home this process does not own. These
tests pin the rule end to end: a session owned by another profile (directly,
or through the root of its parent chain) is skipped by the classifier hooks,
the api-event spool and every reporter, and the skip is counted rather than
silent. A default-profile session in the same fixture is still handled, so
the gate cannot pass by skipping everything.
"""
import importlib.util
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'revenium'
PLUGIN_DIR = SKILL / 'plugins' / 'revenium-classifier'
SCRIPTS_DIR = SKILL / 'scripts'

ALL_CONSENT = {name: True for name in (
    'collectUsage', 'classifyTasks', 'reportToRevenium', 'attributeSubscribers',
    'enforceBudgets', 'estimateJobValue')}


def _write_consent(state_dir):
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, 'consent.json'), 'w') as fh:
        json.dump(ALL_CONSENT, fh)


def _seed_sessions(db_path, rows):
    """rows: (id, parent_session_id, profile_name)."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS sessions ('
        'id TEXT PRIMARY KEY, parent_session_id TEXT, profile_name TEXT, '
        'started_at REAL)'
    )
    for sid, parent, profile in rows:
        conn.execute(
            'INSERT INTO sessions (id, parent_session_id, profile_name, started_at) '
            'VALUES (?, ?, ?, 1715515000.0)',
            (sid, parent, profile),
        )
    conn.commit()
    conn.close()


class _Recorder:
    """Stub for classifier.call_llm: counts calls and answers a label."""

    def __init__(self):
        self.calls = 0

    def __call__(self, **kwargs):
        self.calls += 1
        return {'choices': [{'message': {'content': 'code_review'}}]}


def _files_under(root):
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            out.append(os.path.join(dirpath, name))
    return sorted(out)


class ClassifierSkipsOtherProfilesTests(unittest.TestCase):
    """Default-profile process, alpha-owned sessions: no model call, no
    marker, sentinel, taxonomy or spool write in either home, one log line."""

    _counter = 0

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='gsd-profile-binding-plugin-')
        self.hh = os.path.join(self.tmp, '.hermes')
        self.own_state = os.path.join(self.hh, 'state', 'revenium')
        self.alpha_home = os.path.join(self.hh, 'profiles', 'alpha')
        self.alpha_state = os.path.join(self.alpha_home, 'state', 'revenium')
        os.makedirs(self.own_state, exist_ok=True)
        os.makedirs(self.alpha_state, exist_ok=True)
        own_consent = os.path.join(self.tmp, 'own-consent.json')
        with open(own_consent, 'w') as fh:
            json.dump(ALL_CONSENT, fh)
        _write_consent(self.alpha_state)

        self._env = {k: os.environ.get(k) for k in (
            'HERMES_HOME', 'REVENIUM_STATE_DIR', 'REVENIUM_MARKERS_DIR',
            'REVENIUM_MARKERS_READY_DIR', 'REVENIUM_TAXONOMY_FILE',
            'REVENIUM_JOB_TAXONOMY_FILE', 'REVENIUM_CONSENT_FILE',
            'REVENIUM_EVENT_SPOOL_DIR')}
        for k in self._env:
            os.environ.pop(k, None)
        os.environ['HERMES_HOME'] = self.hh
        os.environ['REVENIUM_CONSENT_FILE'] = own_consent

        _seed_sessions(os.path.join(self.hh, 'state.db'), [
            ('alpha-root-1', None, 'alpha'),
            ('alpha-child-1', 'alpha-root-1', None),
            ('default-1', None, None),
        ])

        ClassifierSkipsOtherProfilesTests._counter += 1
        self.mod_name = f'profile_binding_plugin_{ClassifierSkipsOtherProfilesTests._counter}'
        pkg_init = PLUGIN_DIR / '__init__.py'
        spec = importlib.util.spec_from_file_location(
            self.mod_name, str(pkg_init), submodule_search_locations=[str(PLUGIN_DIR)])
        self.pkg = importlib.util.module_from_spec(spec)
        sys.modules[self.mod_name] = self.pkg
        spec.loader.exec_module(self.pkg)
        self.clf = sys.modules[f'{self.mod_name}.classifier']
        self.llm = _Recorder()
        self.clf.call_llm = self.llm
        self.clf.bind_seed_dir(SKILL)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for name in list(sys.modules):
            if name == self.mod_name or name.startswith(self.mod_name + '.'):
                sys.modules.pop(name, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fire_all_hooks(self, sid):
        self.pkg._on_session_end(session_id=sid, completed=True, interrupted=False)
        self.pkg._on_session_finalize(session_id=sid, reason='shutdown')
        self.pkg._on_post_llm_call(
            session_id=sid, user_message='Please review this pull request diff',
            assistant_response='I reviewed the diff and found two issues.')
        self.pkg._on_post_api_request(
            session_id=sid, api_request_id=f'{sid}:task:turn:api:1',
            started_at=1715515000.0, ended_at=1715515001.0, platform='cli',
            model='claude-sonnet-4-6', response_model='claude-sonnet-4-6',
            provider='anthropic', base_url='https://api.anthropic.com',
            api_mode='anthropic_messages', api_duration=1.0, finish_reason='stop',
            usage={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15,
                   'cache_read_tokens': 0, 'cache_write_tokens': 0,
                   'reasoning_tokens': 0})

    def _assert_nothing_written(self, sid):
        for home_state in (self.own_state, self.alpha_state):
            written = [f for f in _files_under(home_state)
                       if not f.endswith('consent.json')]
            self.assertEqual(
                written, [],
                f'{sid}: another profile\'s session wrote into {home_state}: {written}')

    def _skip_lines(self, records, sid):
        return [r for r in records
                if 'skipping sid=' in r.getMessage() and sid in r.getMessage()]

    def test_alpha_session_gets_no_model_call_and_no_writes(self):
        sid = 'alpha-root-1'
        with self.assertLogs('revenium_classifier', level='INFO') as cm:
            self._fire_all_hooks(sid)
            self._fire_all_hooks(sid)
        self.assertEqual(self.llm.calls, 0, 'a model call was made for another profile\'s session')
        self._assert_nothing_written(sid)
        self.assertEqual(len(self._skip_lines(cm.records, sid)), 1,
                         [r.getMessage() for r in cm.records])
        self.assertIn("'alpha'", self._skip_lines(cm.records, sid)[0].getMessage())

    def test_child_of_alpha_root_is_skipped_too(self):
        sid = 'alpha-child-1'
        with self.assertLogs('revenium_classifier', level='INFO') as cm:
            self._fire_all_hooks(sid)
        self.assertEqual(self.llm.calls, 0)
        self._assert_nothing_written(sid)
        self.assertEqual(len(self._skip_lines(cm.records, sid)), 1)

    def test_default_session_is_still_classified(self):
        self._fire_all_hooks('alpha-root-1')
        self._fire_all_hooks('default-1')
        self.assertGreater(self.llm.calls, 0, 'positive control: own session not classified')
        own_marker = os.path.join(self.own_state, 'markers', 'default-1.jsonl')
        own_sentinel = os.path.join(self.own_state, 'markers', '.ready', 'default-1')
        own_spool = os.path.join(self.own_state, 'api-events', 'default-1.jsonl')
        self.assertTrue(os.path.isfile(own_marker))
        self.assertTrue(os.path.isfile(own_sentinel))
        self.assertTrue(os.path.isfile(own_spool))
        self.assertTrue(os.path.isfile(os.path.join(self.own_state, 'task-taxonomy.json')))
        alpha_written = [f for f in _files_under(self.alpha_state)
                         if not f.endswith('consent.json')]
        self.assertEqual(alpha_written, [])

    def test_consent_is_read_from_the_own_home_only(self):
        """Alpha's home grants everything; the own home grants nothing. A
        default session must not be classified on alpha's say-so, and an
        alpha session stays skipped even though its own consent says yes."""
        with open(os.environ['REVENIUM_CONSENT_FILE'], 'w') as fh:
            json.dump({k: False for k in ALL_CONSENT}, fh)
        self._fire_all_hooks('default-1')
        self._fire_all_hooks('alpha-root-1')
        self.assertEqual(self.llm.calls, 0)
        self._assert_nothing_written('default-1')

    def test_an_own_verdict_from_an_unreadable_db_is_not_kept(self):
        """The resolvers fail open to this profile when state.db cannot be
        read, so the "own" answer they give then must expire: once the
        database is readable again the alpha session is found foreign."""
        db = os.path.join(self.hh, 'state.db')
        away = db + '.away'
        os.rename(db, away)
        self.assertIsNone(self.clf._foreign_profile_for_session('alpha-root-1'))
        os.rename(away, db)
        later = time.monotonic() + self.clf._OWN_VERDICT_TTL_SECONDS + 1
        with mock.patch.object(self.clf.time, 'monotonic', return_value=later):
            self.assertEqual(self.clf._foreign_profile_for_session('alpha-root-1'), 'alpha')

    def test_single_profile_install_is_unaffected(self):
        """No profiles/ dir and no profile_name column: the gate never fires."""
        shutil.rmtree(os.path.join(self.hh, 'profiles'))
        self.assertIsNone(self.clf._foreign_profile_for_session('alpha-root-1'))
        self.assertIsNone(self.clf._foreign_profile_for_session('default-1'))



# ---------------------------------------------------------------------------
# Cron side: hermes-report.sh, api-event-report.sh, tool-event-report.sh
# ---------------------------------------------------------------------------

from tests._compat_helpers import (  # noqa: E402
    argv_to_flags, build_session_model_usage, build_shim, build_state_db,
    run_script, seed_parent_session_ids)


def _set_profiles(db_path, mapping):
    conn = sqlite3.connect(db_path)
    try:
        cols = [r[1] for r in conn.execute('PRAGMA table_info(sessions)').fetchall()]
        if 'profile_name' not in cols:
            conn.execute('ALTER TABLE sessions ADD COLUMN profile_name TEXT')
        for sid, profile in mapping.items():
            conn.execute('UPDATE sessions SET profile_name = ? WHERE id = ?', (profile, sid))
        conn.commit()
    finally:
        conn.close()


def _read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        return [l.rstrip('\n') for l in fh if l.strip()]


class HermesReportSkipsOtherProfilesTests(unittest.TestCase):
    """The default profile's completion reporter over a shared state.db that
    also holds an alpha session (markers, sentinel and an auxiliary row in
    alpha's home) and a subagent of it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='gsd-profile-binding-report-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.hh = os.path.join(self.tmp, 'hh')
        self.state = os.path.join(self.hh, 'state', 'revenium')
        self.alpha_state = os.path.join(self.hh, 'profiles', 'alpha', 'state', 'revenium')
        alpha_markers = os.path.join(self.alpha_state, 'markers')
        os.makedirs(os.path.join(self.state, 'markers', '.ready'))
        os.makedirs(os.path.join(alpha_markers, '.ready'))
        _write_consent(self.alpha_state)

        import time
        now = time.time()
        self.db = os.path.join(self.hh, 'state.db')
        rows = []
        for sid in ('def-1', 'alpha-1', 'alpha-child-1'):
            rows.append({
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'cli',
                'input_tokens': 100, 'output_tokens': 50, 'cache_read': 0,
                'cache_write': 0, 'reasoning': 0, 'estimated_cost': '0.01',
                'api_calls': 1, 'started_at': now - 900, 'ended_at': now - 800,
                'billing_provider': 'anthropic'})
        build_state_db(self.db, rows)
        seed_parent_session_ids(self.db, {'def-1': None, 'alpha-1': None,
                                          'alpha-child-1': 'alpha-1'})
        _set_profiles(self.db, {'alpha-1': 'alpha'})
        build_session_model_usage(self.db, [
            {'session_id': sid, 'model': 'claude-haiku-4-5', 'billing_provider': 'anthropic',
             'task': 'compression', 'api_call_count': 1, 'input_tokens': 40,
             'output_tokens': 10, 'estimated_cost_usd': 0.001,
             'first_seen': now - 850, 'last_seen': now - 820}
            for sid in ('def-1', 'alpha-1', 'alpha-child-1')])

        job = {'kind': 'job', 'ts': now - 850, 'sid': 'alpha-1',
               'agentic_job_id': 'alpha_job_1', 'job_name': 'Alpha work',
               'job_type': 'research', 'status': 'SUCCESS'}
        task = {'muid': 'a' * 32, 'ts': now - 860, 'sid': 'alpha-1',
                'task_type': 'research', 'operation_type': 'CHAT', 'trace_id': 'alpha-1'}
        with open(os.path.join(alpha_markers, 'alpha-1.jsonl'), 'w') as fh:
            fh.write(json.dumps(task) + '\n' + json.dumps(job) + '\n')
        open(os.path.join(alpha_markers, '.ready', 'alpha-1'), 'w').close()

        self.home = os.path.join(self.tmp, 'home')
        self.bin = os.path.join(self.home, '.local', 'bin')
        os.makedirs(self.bin)
        build_shim(os.path.join(self.bin, 'revenium'))
        self.meter_log = os.path.join(self.tmp, 'meter.log')
        self.jobs_log = os.path.join(self.tmp, 'jobs.log')
        self.inv_log = os.path.join(self.tmp, 'inv.log')

    def _tick(self, state_dir=None):
        env = {
            **os.environ,
            'HOME': self.home,
            'HERMES_HOME': self.hh,
            'REVENIUM_STATE_DIR': state_dir or self.state,
            'PATH': self.bin + os.pathsep + os.environ.get('PATH', ''),
            'METER_LOG': self.meter_log,
            'JOBS_LOG': self.jobs_log,
            'INVOCATIONS_LOG': self.inv_log,
            'REVENIUM_CRON_SETTLE_SECONDS': '60',
            'REVENIUM_ORGANIZATION_NAME': '',
            'TZ': 'UTC',
        }
        for k in ('REVENIUM_MARKERS_DIR', 'REVENIUM_MARKERS_READY_DIR',
                  'REVENIUM_AUX_METERING'):
            env.pop(k, None)
        rc, _invs, out = run_script(SCRIPTS_DIR / 'hermes-report.sh', env, self.inv_log)
        self.assertEqual(rc, 0, out)

    def _meter_lines(self):
        return _read_lines(self.meter_log)

    def _log(self):
        return '\n'.join(_read_lines(os.path.join(self.state, 'revenium-metering.log')))

    def _assert_nothing_for_alpha(self):
        for line in self._meter_lines() + _read_lines(self.jobs_log):
            self.assertNotIn('alpha', line, line)
        for name in ('revenium-hermes.ledger', 'revenium-aux.ledger', 'revenium-jobs.ledger'):
            for line in _read_lines(os.path.join(self.state, name)):
                self.assertNotIn('alpha', line, f'{name}: {line}')
        written = [f for f in _files_under(self.alpha_state)
                   if not f.endswith(('consent.json', '.jsonl')) and '.ready' not in f]
        self.assertEqual(written, [], 'this process wrote into alpha\'s home')

    def test_only_the_own_session_ships_and_the_skip_is_counted(self):
        self._tick()
        mains = [l for l in self._meter_lines() if 'claude-haiku-4-5' not in l]
        auxes = [l for l in self._meter_lines() if 'claude-haiku-4-5' in l]
        self.assertTrue(any('def-1' in l for l in mains), self._meter_lines())
        self.assertTrue(any('def-1' in l for l in auxes), 'positive control: own aux row')
        self._assert_nothing_for_alpha()
        self.assertIn('other-profile 2. ===', self._log())

        self._tick()
        self._assert_nothing_for_alpha()
        done = [l for l in self._log().splitlines() if '=== Done.' in l]
        self.assertEqual(len(done), 2, done)
        self.assertTrue(all('other-profile 2. ===' in l for l in done), done)

    def test_own_aux_ships_when_every_main_session_is_foreign(self):
        """def-1 made no main-loop call, only an auxiliary one, so every
        positive-token session belongs to alpha. Filtering those out must not
        end the tick before the auxiliary pass ships def-1's row."""
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE sessions SET input_tokens = 0, output_tokens = 0 WHERE id = 'def-1'")
        conn.commit()
        conn.close()
        self._tick()
        auxes = [l for l in self._meter_lines() if 'claude-haiku-4-5' in l]
        self.assertEqual(len([l for l in auxes if 'def-1' in l]), 1, self._meter_lines())
        self._assert_nothing_for_alpha()
        self.assertIn('other-profile 2 skipped', self._log())

    def test_single_profile_install_ships_everything(self):
        """No alpha home: the same rows are this process's, as before."""
        shutil.rmtree(os.path.join(self.hh, 'profiles'))
        self._tick()
        mains = [l for l in self._meter_lines() if 'claude-haiku-4-5' not in l]
        for sid in ('def-1', 'alpha-1', 'alpha-child-1'):
            self.assertTrue(any(sid in l for l in mains), (sid, mains))
        self.assertNotIn('other-profile', self._log())


    def test_trailing_slash_state_dir_is_still_own(self):
        """A REVENIUM_STATE_DIR spelled with a trailing slash makes MARKERS_DIR
        differ from the resolver's normalised answer as a string. That must
        never make the process's own sessions look foreign."""
        shutil.rmtree(os.path.join(self.hh, 'profiles'))
        self._tick(state_dir=self.state + '/')
        mains = [l for l in self._meter_lines() if 'claude-haiku-4-5' not in l]
        for sid in ('def-1', 'alpha-1', 'alpha-child-1'):
            self.assertTrue(any(sid in l for l in mains), (sid, mains))
        self.assertNotIn('other-profile', self._log())


class MarkersDirHelperTests(unittest.TestCase):
    """common.sh's markers_dir_is_other_profile, under every bash on hand
    (macOS ships 3.2 as /bin/bash)."""

    CASES = (
        ('/h/state/revenium/markers', '/h/state/revenium/markers', False),
        ('/h/state/revenium/markers', '/h/state/revenium//markers', False),
        ('/h/state/revenium/markers', '/h/state/revenium/markers/', False),
        ('/h/state/revenium/markers', '/h/./state/revenium/markers', False),
        ('', '/h/state/revenium/markers', False),
        ('/h/profiles/alpha/state/revenium/markers', '/h/state/revenium/markers', True),
    )

    def _check(self, shell):
        script = (
            'set -uo pipefail\n'
            'eval "$(sed -n \'/^markers_dir_is_other_profile()/,/^}/p\' "$COMMON")"\n'
            'MARKERS_DIR="$2"\n'
            'if markers_dir_is_other_profile "$1"; then echo foreign; else echo own; fi\n'
        )
        for candidate, own, foreign in self.CASES:
            r = subprocess.run([shell, '-c', script, 'x', candidate, own],
                               env={**os.environ, 'COMMON': str(SCRIPTS_DIR / 'common.sh')},
                               capture_output=True, text=True, timeout=10)
            self.assertEqual(r.stdout.strip(), 'foreign' if foreign else 'own',
                             (shell, candidate, own, r.stderr))

    def test_bash_on_path(self):
        self._check('bash')

    @unittest.skipUnless(os.path.exists('/bin/bash'), '/bin/bash not present')
    def test_system_bash(self):
        self._check('/bin/bash')


class ApiEventReportSkipsOtherProfilesTests(unittest.TestCase):

    def test_foreign_spool_is_not_shipped_claimed_or_ledgered(self):
        from tests.test_event_path_owning_job_id import (
            EventPathOwningJobIdBase, _event_record, _seed_sessions_db, _write_jsonl)
        base = EventPathOwningJobIdBase()
        tmpdir, hh, sd, spool_dir, _m, _r, shim_home = base._setup_tree()
        self.addCleanup(shutil.rmtree, tmpdir, True)
        os.makedirs(os.path.join(hh, 'profiles', 'alpha', 'state', 'revenium', 'markers'))
        db = os.path.join(hh, 'state.db')
        _seed_sessions_db(db, [('alpha-1', None), ('alpha-child-1', 'alpha-1'),
                               ('own-1', None)])
        _set_profiles(db, {'alpha-1': 'alpha'})
        for sid in ('alpha-1', 'alpha-child-1', 'own-1'):
            _write_jsonl(os.path.join(spool_dir, f'{sid}.jsonl'),
                         [_event_record(sid, f'{sid}:t1:api:1', 1000005.0, 1000005.5)])
        meter_log = os.path.join(tmpdir, 'meter.log')
        inv_log = os.path.join(tmpdir, 'inv.log')
        rc, _invs, out = base._run(hh, sd, shim_home, meter_log, inv_log)
        self.assertEqual(rc, 0, out)
        shipped = [argv_to_flags(a) for a in base._completions(meter_log)]
        self.assertEqual(len(shipped), 1, shipped)
        self.assertIn('own-1', ' '.join(str(v) for v in shipped[0].values()))
        ledger = _read_lines(os.path.join(sd, 'revenium-api-events.ledger'))
        self.assertTrue(ledger, 'positive control: own session ledgered')
        self.assertFalse([l for l in ledger if 'alpha' in l], ledger)
        owners = os.path.join(sd, 'owners')
        claimed = os.listdir(owners) if os.path.isdir(owners) else []
        self.assertFalse([n for n in claimed if 'alpha' in n], claimed)
        log = '\n'.join(_read_lines(os.path.join(sd, 'revenium-metering.log')))
        self.assertIn('other-profile-skipped-sessions=2. ===', log)


class ToolEventReportSkipsOtherProfilesTests(unittest.TestCase):

    def test_foreign_and_foreign_rooted_events_are_skipped_and_counted(self):
        from tests.test_tool_event_job_attribution import Harness
        h = Harness(self)
        os.makedirs(os.path.join(h.hh, 'profiles', 'alpha', 'state', 'revenium', 'markers'))
        ts = h.now - 500
        h.session('alpha-root-1', profile='alpha', started=h.now - 2000, ended=h.now - 100)
        h.session('alpha-child-1', parent='alpha-root-1', started=h.now - 1900,
                  ended=h.now - 150)
        h.session('own-root-1', started=h.now - 2000, ended=h.now - 100)
        h.write_spool('alpha-root-1', [h.event('alpha-root-1', 'tc1', ts)])
        h.write_spool('alpha-child-1', [h.event('alpha-child-1', 'tc2', ts)])
        h.write_spool('own-root-1', [h.event('own-root-1', 'tc3', ts)])
        h.run()
        self.assertEqual([f['--trace-id'] for f in h.flags()], ['own-root-1'])
        self.assertEqual([l.split(':')[1] for l in h.ledger()], ['own-root-1'])
        self.assertIn('Other-profile 2. ===', h.log())
        # Unledgered, so the next tick counts them again and still ships nothing.
        h.run()
        self.assertEqual([f['--trace-id'] for f in h.flags()], ['own-root-1'])
        self.assertEqual(h.log().count('Other-profile 2. ==='), 2)

    def test_cli_without_workflow_id_still_skips_them(self):
        """The capability override must not turn a skip back into a ship."""
        from tests.test_tool_event_job_attribution import Harness
        h = Harness(self, workflow_capable=False)
        os.makedirs(os.path.join(h.hh, 'profiles', 'alpha', 'state', 'revenium', 'markers'))
        ts = h.now - 500
        h.session('alpha-root-1', profile='alpha', started=h.now - 2000, ended=h.now - 100)
        h.session('own-root-1', started=h.now - 2000, ended=h.now - 300)
        h.write_markers('own-root-1', [h.job('own-root-1', 'OWN_JOB', ts + 10)])
        h.created('OWN_JOB')
        h.write_spool('alpha-root-1', [h.event('alpha-root-1', 'tc1', ts)])
        h.write_spool('own-root-1', [h.event('own-root-1', 'tc3', ts)])
        h.run()
        self.assertEqual([f['--trace-id'] for f in h.flags()], ['own-root-1'])
        self.assertIn('Other-profile 1. ===', h.log())


if __name__ == '__main__':
    unittest.main()
