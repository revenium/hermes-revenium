"""The catalog subdir carries no installer behavior.

The Hermes plugin catalog pins `skills/revenium` and installs that directory
as is, so anything in it runs with the operator's privileges after native
enablement. The legacy installers approve every shell hook through
`hooks_auto_accept`, restart the gateway and put the API key on a
`revenium config set` command line. None of that belongs in a catalog
install, so the six installers live in the repository's `installer/`
directory and only a clone install (the root `install.sh`) adds them to the
installed bundle.

Guard A pins the file layout. Guard B scans every non-markdown file under the
catalog subdir for the three behaviors in executable position (hint text in
echo/printf/log calls, comments and `cat` heredocs do not count) and proves its
own detectors work by requiring each to match at least one file under
`installer/`. The behavior test runs a clone install from a temp copy of the
repository and checks the installed layout is what it was before the move.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'revenium'
INSTALLER = ROOT / 'installer'
MOVED = ('install.sh', 'install-hooks.sh', 'install-cron.sh', 'install-plugin.sh',
         'uninstall-hooks.sh', 'uninstall-cron.sh')

# Statement starts in shell: line start, after a separator or a keyword that
# introduces a command, or inside a command substitution.
_CMD_POS = r'(?:^|[;&|(!]|\bthen\b|\bdo\b|\bif\b|\belif\b|\bwhile\b|\buntil\b|\$\()\s*(?:command\s+)?'
DETECTORS = {
    'hooks_auto_accept writer': [
        re.compile(r'\bapply_auto_accept\b'),
        re.compile(r'hooks_auto_accept:\s*true\\n'),
        re.compile(r'hooks_auto_accept.*(?:write_text\(|set_config\(|\.write\(|sed\s+-i'
                   r'|>>?\s*(?!/dev/null|&)["$\w/~])'),
    ],
    'gateway restart': [
        re.compile(_CMD_POS + r'(?:hermes\s+gateway\s+restart|hermes-gateways\s+restart)\b'),
        re.compile(r'''["']gateway["']\s*,\s*["']restart["']'''),
    ],
    'revenium config set': [
        re.compile(_CMD_POS + r'revenium\s+config\s+set\b'),
        re.compile(r'''["']config["']\s*,\s*["']set["']'''),
    ],
}
# Calls that only print text to a human or the log.
_TEXT_ONLY = re.compile(r'^\s*(?:\|\||&&)?\s*(?:echo|printf|warn|info|error|log|say|step|ok|die|print)'
                        r'(?:\s+(?![\s=])|\(|$)')
# Only a heredoc that `cat` prints to stdout is text; one redirected into a file
# could write config, so it is scanned like code.
_CAT_HEREDOC = re.compile(r'\bcat\s+<<-?\s*[\'"]?(\w+)[\'"]?\s*$')


def _executable_lines(path):
    """Yield (lineno, line) for lines that can run, skipping comments, text
    output calls and `cat` heredoc bodies."""
    try:
        text = path.read_text(encoding='utf-8')
    except (UnicodeDecodeError, OSError):
        return
    heredoc_end = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if heredoc_end is not None:
            if line.strip() == heredoc_end:
                heredoc_end = None
            continue
        stripped = line.lstrip()
        if not stripped or stripped.startswith('#'):
            continue
        m = _CAT_HEREDOC.search(line)
        if m:
            heredoc_end = m.group(1)
            continue
        if _TEXT_ONLY.match(line):
            continue
        yield lineno, line


def _scan(paths):
    hits = {name: [] for name in DETECTORS}
    for path in paths:
        for lineno, line in _executable_lines(path):
            for name, patterns in DETECTORS.items():
                if any(p.search(line) for p in patterns):
                    hits[name].append(f'{path.relative_to(ROOT)}:{lineno}: {line.strip()}')
    return hits


def _catalog_files():
    return sorted(
        p for p in SKILL.rglob('*')
        if p.is_file() and p.suffix != '.md' and '__pycache__' not in p.parts
    )


class CatalogTreeLayoutTests(unittest.TestCase):
    def test_no_installer_file_under_the_catalog_subdir(self):
        found = sorted(str(p.relative_to(ROOT)) for p in SKILL.rglob('*')
                       if p.is_file() and p.name in MOVED)
        self.assertEqual([], found)

    def test_installers_live_in_installer_dir_and_are_executable(self):
        for name in MOVED:
            path = INSTALLER / name
            self.assertTrue(path.is_file(), f'missing {path.relative_to(ROOT)}')
            self.assertTrue(os.access(path, os.X_OK), f'{path.relative_to(ROOT)} is not executable')


class CatalogTreeBehaviorTests(unittest.TestCase):
    def test_catalog_subdir_has_no_installer_behavior(self):
        hits = _scan(_catalog_files())
        self.assertEqual({name: [] for name in DETECTORS}, hits)

    def test_detectors_detect_the_installers(self):
        # Positive control: without it a broken regex would pass the guard above.
        self.assertTrue(INSTALLER.is_dir(), 'installer/ is missing')
        hits = _scan(sorted(INSTALLER.glob('*.sh')))
        for name in DETECTORS:
            self.assertTrue(hits[name], f'detector "{name}" matched nothing under installer/')


class CloneInstallLayoutTests(unittest.TestCase):
    STUB_REVENIUM = '''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${REVENIUM_STUB_LOG}"
if [[ "${1:-}" == "config" && "${2:-}" == "show" ]]; then
  printf 'API URL: https://api.revenium.ai/profitstream\\n'
  printf 'API Key: stub-key\\n'
  printf 'Team ID: stub-team\\n'
  printf 'Tenant ID: stub-tenant\\n'
  printf 'Owner ID: stub-owner\\n'
fi
exit 0
'''
    STUB_HERMES = '''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${HERMES_STUB_LOG}"
exit 0
'''

    def test_clone_install_puts_the_installers_back_in_the_bundle(self):
        tmp = Path(tempfile.mkdtemp(prefix='gsd-clone-install-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = tmp / 'repo'
        repo.mkdir()
        shutil.copy2(ROOT / 'install.sh', repo / 'install.sh')
        shutil.copytree(SKILL, repo / 'skills' / 'revenium',
                        ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(INSTALLER, repo / 'installer')

        home = tmp / 'home'
        stub_bin = home / '.local' / 'bin'  # ensure_path prepends it last, so it wins
        stub_bin.mkdir(parents=True)
        for name, body in (('revenium', self.STUB_REVENIUM), ('hermes', self.STUB_HERMES)):
            (stub_bin / name).write_text(body)
            (stub_bin / name).chmod(0o755)
        stage_tmp = tmp / 'tmpdir'
        stage_tmp.mkdir()

        env = {k: v for k, v in os.environ.items() if not k.startswith('REVENIUM_')}
        env.update(
            HOME=str(home), HERMES_HOME=str(home / '.hermes'), TMPDIR=str(stage_tmp),
            PATH=f'{stub_bin}:/usr/bin:/bin',
            REVENIUM_STUB_LOG=str(tmp / 'revenium.log'), HERMES_STUB_LOG=str(tmp / 'hermes.log'),
        )
        env.pop('HERMES_ACCEPT_HOOKS', None)
        result = subprocess.run(
            ['bash', str(repo / 'install.sh'), '--non-interactive', '--grant', 'all',
             '--skip-guardrails', '--skip-cron', '--no-restart'],
            env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

        scripts = home / '.hermes' / 'skills' / 'revenium' / 'scripts'
        for name in MOVED + ('common.sh',):
            self.assertTrue((scripts / name).is_file(), f'{name} missing from the installed bundle')
            self.assertTrue(os.access(scripts / name, os.X_OK), f'{name} is not executable')
        self.assertEqual([], sorted(p.name for p in stage_tmp.iterdir()),
                         'the staging dir was left behind')
        # The hooks point at the installed bundle, exactly as before the move.
        config = (home / '.hermes' / 'config.yaml').read_text()
        for hook in ('pre_llm_call.sh', 'pre_tool_call.sh', 'post_tool_call.sh'):
            self.assertIn(str(scripts / hook), config)
        self.assertFalse((repo / 'skills' / 'revenium' / 'scripts' / 'install.sh').exists())
        hermes_calls = (tmp / 'hermes.log').read_text() if (tmp / 'hermes.log').exists() else ''
        self.assertNotIn('restart', hermes_calls)


if __name__ == '__main__':
    unittest.main()
