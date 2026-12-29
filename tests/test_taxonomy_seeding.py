"""quick-260817-l6o: both install paths must seed the runtime taxonomy.

The classifier reads ${TAXONOMY_FILE} in the STATE dir; the copy shipped in the
skill dir is never read at runtime. Historically only the repo-clone entry point
(root install.sh) seeded it, so tap installs — `hermes skills install` ->
references/bootstrap.sh -> skills/revenium/scripts/install.sh — left the runtime
file absent and the host classified against an empty vocabulary.

These tests run the seeding block EXTRACTED FROM THE SHIPPED SCRIPT, so they fail
if the real code changes, not merely if a copy in the test drifts.
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT / 'installer' / 'install.sh'
ROOT_INSTALLER = ROOT / 'install.sh'


def _extract_seed_block(path: Path) -> str:
    """Pull the seeding section out of the shipped installer."""
    text = path.read_text()
    # Anchored on the section TITLE, not its number. The number moved once
    # already (2b -> 2, when the credential step was hoisted ahead of the fleet
    # fan-out) and silently emptied every block below, turning three real
    # assertions into assertions about an empty string.
    m = re.search(r'#\s*[\w.]*\s*Seed the runtime taxonomies.*?\n(step "Seeding runtime taxonomies".*?done)\n',
                  text, re.DOTALL)
    if not m:
        raise AssertionError(
            f'could not locate the taxonomy-seeding block in {path} — the section '
            'header or the `step "Seeding runtime taxonomies"` line moved. Fix the '
            'pattern above rather than letting this return an empty block, which '
            'would make every caller assert against nothing.'
        )
    return m.group(1)


class TaxonomySeedingTests(unittest.TestCase):
    def test_both_installers_seed_the_runtime_taxonomy(self):
        """Trip-wire: the two install paths must not silently diverge again."""
        for installer in (ROOT_INSTALLER, BUNDLED):
            text = installer.read_text()
            self.assertRegex(
                text, r'task-taxonomy\.json',
                f'{installer.relative_to(ROOT)} must seed the runtime task taxonomy')
            self.assertRegex(
                text, r'job-taxonomy\.json',
                f'{installer.relative_to(ROOT)} must seed the runtime job taxonomy')
            self.assertRegex(
                text, r'role-taxonomy\.json',
                f'{installer.relative_to(ROOT)} must seed the learned role card')

    def test_both_installers_refuse_to_overwrite_a_grown_taxonomy(self):
        """An existing taxonomy is a vocabulary the host GREW. Overwriting it would
        discard every minted label and re-open the cold-start window."""
        for installer in (ROOT_INSTALLER, BUNDLED):
            text = installer.read_text()
            self.assertTrue(
                re.search(r'\[\[\s*-f\s*"\$\{(TAXONOMY_FILE|TAXONOMY_DEST|seed_dest)\}"\s*\]\]', text)
                or re.search(r'\[\[\s*!\s*-f\s*"\$\{TAXONOMY_DEST\}"\s*\]\]', text),
                f'{installer.relative_to(ROOT)} must guard the seed copy on file existence')

    def test_bundled_seed_block_seeds_a_fresh_install(self):
        """Run the SHIPPED block against an empty state dir: both files appear."""
        block = _extract_seed_block(BUNDLED)
        self.assertTrue(block, 'seeding block not found in the bundled installer')
        with tempfile.TemporaryDirectory() as tmp:
            skill, state = Path(tmp) / 'skill', Path(tmp) / 'state'
            skill.mkdir(); state.mkdir()
            (skill / 'task-taxonomy.json').write_text('{"labels": {"seeded_task": {}}}')
            (skill / 'job-taxonomy.json').write_text('{"labels": {"seeded_job": {}}}')
            (skill / 'role-taxonomy.json').write_text('{"roles": {"Seeded Role": {}}}')
            script = (f'set -uo pipefail\nstep() {{ :; }}\nwarn() {{ :; }}\n'
                      f'SKILL_DIR="{skill}"\nTAXONOMY_FILE="{state}/task-taxonomy.json"\n'
                      f'JOB_TAXONOMY_FILE="{state}/job-taxonomy.json"\n'
                      f'ROLE_TAXONOMY_FILE="{state}/role-taxonomy.json"\n{block}\n')
            r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('seeded_task', (state / 'task-taxonomy.json').read_text())
            self.assertIn('seeded_job', (state / 'job-taxonomy.json').read_text())
            self.assertIn('Seeded Role', (state / 'role-taxonomy.json').read_text())

    def test_bundled_seed_block_never_clobbers_an_existing_taxonomy(self):
        """Run the SHIPPED block against a grown vocabulary: it must survive intact."""
        block = _extract_seed_block(BUNDLED)
        with tempfile.TemporaryDirectory() as tmp:
            skill, state = Path(tmp) / 'skill', Path(tmp) / 'state'
            skill.mkdir(); state.mkdir()
            (skill / 'task-taxonomy.json').write_text('{"labels": {"seeded_task": {}}}')
            (skill / 'job-taxonomy.json').write_text('{"labels": {"seeded_job": {}}}')
            (skill / 'role-taxonomy.json').write_text('{"roles": {"Seeded Role": {}}}')
            grown = '{"labels": {"weekly_pr_review": {}, "prod_log_triage": {}}}'
            (state / 'task-taxonomy.json').write_text(grown)
            # The learned role card is grown state too (roles, counts, typical rates).
            grown_roles = '{"roles": {"Revenue Operations Lead": {"count": 7}}}'
            (state / 'role-taxonomy.json').write_text(grown_roles)
            script = (f'set -uo pipefail\nstep() {{ :; }}\nwarn() {{ :; }}\n'
                      f'SKILL_DIR="{skill}"\nTAXONOMY_FILE="{state}/task-taxonomy.json"\n'
                      f'JOB_TAXONOMY_FILE="{state}/job-taxonomy.json"\n'
                      f'ROLE_TAXONOMY_FILE="{state}/role-taxonomy.json"\n{block}\n')
            r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((state / 'task-taxonomy.json').read_text(), grown,
                             'a grown taxonomy must never be overwritten by the installer')
            # the absent one is still seeded in the same run
            self.assertIn('seeded_job', (state / 'job-taxonomy.json').read_text())
            self.assertEqual((state / 'role-taxonomy.json').read_text(), grown_roles,
                             'a grown role card must never be overwritten by the installer')

    def test_seeds_into_independently_overridden_directories(self):
        """Greptile P1 on #51: TAXONOMY_FILE and JOB_TAXONOMY_FILE are independently
        overridable (REVENIUM_TAXONOMY_FILE / REVENIUM_JOB_TAXONOMY_FILE) and may live
        in different directories. Preparing only the first one left the second cp to
        fail silently, so job classification started empty while the installer still
        reported success."""
        block = _extract_seed_block(BUNDLED)
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / 'skill'
            skill.mkdir()
            (skill / 'task-taxonomy.json').write_text('{"labels": {"seeded_task": {}}}')
            (skill / 'job-taxonomy.json').write_text('{"labels": {"seeded_job": {}}}')
            # Two destinations, in two directories, NEITHER of which exists yet.
            task_dest = Path(tmp) / 'state-a' / 'task-taxonomy.json'
            job_dest = Path(tmp) / 'state-b' / 'nested' / 'job-taxonomy.json'
            role_dest = Path(tmp) / 'state-c' / 'deeper' / 'nested' / 'role-taxonomy.json'
            (skill / 'role-taxonomy.json').write_text('{"roles": {"Seeded Role": {}}}')
            script = (f'set -uo pipefail\nstep() {{ :; }}\nwarn() {{ echo "WARN $*"; }}\n'
                      f'SKILL_DIR="{skill}"\nTAXONOMY_FILE="{task_dest}"\n'
                      f'JOB_TAXONOMY_FILE="{job_dest}"\n'
                      f'ROLE_TAXONOMY_FILE="{role_dest}"\n{block}\n')
            r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(task_dest.exists(), 'task taxonomy not seeded')
            self.assertTrue(
                job_dest.exists(),
                'job taxonomy not seeded into its own directory — the second destination '
                f'parent was never created. stdout={r.stdout!r} stderr={r.stderr!r}')
            self.assertIn('seeded_job', job_dest.read_text())
            self.assertTrue(
                role_dest.exists(),
                'role taxonomy not seeded into its own directory. '
                f'stdout={r.stdout!r} stderr={r.stderr!r}')
            self.assertIn('Seeded Role', role_dest.read_text())

    def test_both_installers_prepare_each_seed_destination(self):
        """Trip-wire for the same defect in the root installer, which had it too."""
        for installer in (ROOT_INSTALLER, BUNDLED):
            text = installer.read_text()
            mkdirs = re.findall(r'mkdir -p "\$\(dirname "\$\{(\w+)\}"\)"', text)
            self.assertTrue(
                mkdirs,
                f'{installer.relative_to(ROOT)} must prepare its seed destination parents')
            if installer is ROOT_INSTALLER:
                self.assertIn('JOB_TAXONOMY_DEST', mkdirs,
                              'root install.sh must mkdir the job taxonomy parent too')
                self.assertIn('ROLE_TAXONOMY_DEST', mkdirs,
                              'root install.sh must mkdir the role taxonomy parent too')
            else:
                self.assertIn('seed_dest', mkdirs,
                              'bundled install.sh must mkdir per destination inside the loop')

    def test_seeds_reach_a_skill_install_through_the_root_installer_copy(self):
        """bootstrap.sh no longer copies seeds from a clone, so the root installer's
        whole-bundle copy is the only way a skill install gets them: every seed must
        sit in the bundle it copies."""
        text = (ROOT / 'install.sh').read_text()
        # The bundle is assembled in a staging dir (skills/revenium plus
        # installer/), then the staged copy is what lands in TARGET_DIR.
        self.assertIn('cp -R "${REPO_ROOT}/skills/revenium" "${STAGE}/revenium"', text)
        self.assertIn('cp -R "${STAGE}/revenium" "${TARGET_DIR}"', text)
        for name in ('task-taxonomy.json', 'job-taxonomy.json', 'role-taxonomy.json'):
            self.assertTrue((ROOT / 'skills' / 'revenium' / name).is_file(), name)

    def test_bundled_seed_block_tolerates_a_missing_seed(self):
        """A skill dir without seeds must warn and continue, not abort the install."""
        block = _extract_seed_block(BUNDLED)
        with tempfile.TemporaryDirectory() as tmp:
            skill, state = Path(tmp) / 'skill', Path(tmp) / 'state'
            skill.mkdir(); state.mkdir()
            script = (f'set -uo pipefail\nstep() {{ :; }}\nwarn() {{ echo "WARN $*"; }}\n'
                      f'SKILL_DIR="{skill}"\nTAXONOMY_FILE="{state}/task-taxonomy.json"\n'
                      f'JOB_TAXONOMY_FILE="{state}/job-taxonomy.json"\n'
                      f'ROLE_TAXONOMY_FILE="{state}/role-taxonomy.json"\n{block}\n')
            r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((state / 'task-taxonomy.json').exists())


if __name__ == '__main__':
    unittest.main()
