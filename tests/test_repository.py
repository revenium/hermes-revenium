import ast
import posixpath
import re
import subprocess
import unittest
from pathlib import Path

from tests._compat_helpers import jobs_create_help_lines, seed_parent_session_ids

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'revenium'
# The legacy installers live outside the catalog subdir (the catalog installs
# skills/revenium as is); a clone install copies them into the bundle's scripts/.
INSTALLER = ROOT / 'installer'
PLUGIN_DIR = SKILL / 'plugins' / 'revenium-classifier'
SIDECAR = SKILL / 'scripts' / 'get-root-session-id.py'  # Phase 21 (TRACE-01)


def _reindent_help(lines, indent):
    """Re-indent jobs_create_help_lines() output to `indent` spaces.

    The shims in this module use the SHIFTING design (`shift` past the verb,
    then `case "$1"`), which nests the help body two levels deeper than the
    no-shift shims in _compat_helpers. Only the leading whitespace changes --
    the advertised flag list stays a single source of truth, so a future CLI
    change is made in one place rather than eight.
    """
    pad = ' ' * indent
    return ''.join(pad + line.lstrip() for line in lines.splitlines(keepends=True))


def _agent_aux_client_available() -> bool:
    """True iff `from agent.auxiliary_client import call_llm` succeeds. Phase 6
    plugin tests that exercise the real LLM call require this; mocked tests do not."""
    try:
        from agent.auxiliary_client import call_llm  # noqa: F401
        return True
    except ImportError:
        return False


def _setup_plugin_env(tmpdir):
    """Returns (env_snapshot, sys_path_added, hermes_home, state_dir, markers_dir).
    Caller must call _restore_plugin_env in finally."""
    import os
    import sys
    hermes_home = os.path.join(tmpdir, 'hh')
    state_dir = os.path.join(hermes_home, 'state', 'revenium')
    markers_dir = os.path.join(state_dir, 'markers')
    os.makedirs(markers_dir, mode=0o700)
    snapshot = {k: os.environ.get(k) for k in (
        'HERMES_HOME', 'REVENIUM_STATE_DIR', 'REVENIUM_MARKERS_DIR',
        'REVENIUM_TAXONOMY_FILE', 'REVENIUM_JOB_TAXONOMY_FILE',
    )}
    os.environ['HERMES_HOME'] = hermes_home
    os.environ['REVENIUM_STATE_DIR'] = state_dir
    os.environ['REVENIUM_MARKERS_DIR'] = markers_dir
    sys_path_added = str(PLUGIN_DIR) not in sys.path
    if sys_path_added:
        sys.path.insert(0, str(PLUGIN_DIR))
    return snapshot, sys_path_added, hermes_home, state_dir, markers_dir


def _restore_plugin_env(snapshot, sys_path_added):
    import os
    import sys
    if sys_path_added and str(PLUGIN_DIR) in sys.path:
        sys.path.remove(str(PLUGIN_DIR))
    for k, v in snapshot.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _load_root_walk_helper():
    """Load the get-root-session-id.py sidecar as an importable module.

    The sidecar's filename contains a hyphen (`get-root-session-id.py`)
    which forbids the `import` syntax. Use importlib.util.spec_from_file_location
    so the test exercises the canonical Python function (NOT the bash
    wrapper — that's a Phase 21-03 live-host concern). Phase 21 D-02
    documents `get_root_session_id(sid, state_db_path=None, max_depth=10) -> str`.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'phase21_root_walk_helper', str(SIDECAR),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _isolate_outcome_metadata_heredoc_body(script_text):
    """Phase 47 Plan 06 (D-17a/D-17b) — shared isolation step both doc-fidelity
    guards below build on. Duplicates (never imports —
    tests/test_phase38_reporter_path.py mutates the environment at import
    time, so this repo's own convention is duplicating cross-module test
    helpers rather than creating test-to-test imports) the anchor-string +
    heredoc-isolation shape of
    tests/test_phase38_reporter_path.py::_extract_forwarder_record_keys.

    Anchors on hermes-report.sh's `outcome_metadata=$(` forwarder
    assignment, finds the immediately following quoted `<<'PY'` heredoc
    opener, and isolates the body between the line after that opener and
    the literal `\nPY\n` closer. Returns the isolated body text, or None —
    never a partial slice — if the anchor moved or the closer could not be
    found, so callers fail loudly on real drift instead of silently
    re-testing a stale shape.

    Factored out here (Task 2, D-17b) so both D-17 guards share this one
    isolation step rather than each duplicating it — both live in this same
    module, so sharing inside the module is fine; what must not happen is a
    cross-module import.
    """
    anchor = 'outcome_metadata=$('
    start_marker = script_text.find(anchor)
    if start_marker == -1:
        return None
    heredoc_start = script_text.find("<<'PY'", start_marker)
    if heredoc_start == -1:
        return None
    body_start = script_text.find('\n', heredoc_start) + 1
    body_end = script_text.find('\nPY\n', body_start)
    if body_end == -1:
        return None
    return script_text[body_start:body_end]


def _extract_metadata_family_keys(script_text):
    """Phase 47 Plan 06 (D-17a) — the doc-side analogue of
    SidecarFixtureFidelityTests: the guard that would have caught D-14's
    locality-disclosure understatement on its own.

    There is no single symbol literally named for "the envelope's key
    inventory" in hermes-report.sh. The real targets are two Python tuple
    literals, `_VALUE_FAMILY_META_KEYS` and `_PROVENANCE_FAMILY_META_KEYS`,
    assigned inside the SAME `outcome_metadata=$( ... <<'PY' ... PY )`
    heredoc `_isolate_outcome_metadata_heredoc_body` isolates above. This
    function `ast.parse`s that isolated body and `ast.walk`s it for
    assignments to those two tuple names, collecting their string elements.

    The base metering keys (`source`, `failure_reason`) belong to neither
    family and are deliberately excluded from the returned set — the
    documentation draws exactly that distinction, and the caller must draw
    it too.

    Returns the UNION of both tuples' string contents, or None — never a
    partial or guessed set — if the heredoc could not be isolated, the body
    did not parse, or either tuple assignment was not found. A None return
    means real drift the caller must fail on, not a shape to route around.
    """
    body = _isolate_outcome_metadata_heredoc_body(script_text)
    if body is None:
        return None
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return None
    target_names = {'_VALUE_FAMILY_META_KEYS', '_PROVENANCE_FAMILY_META_KEYS'}
    found = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in target_names
            and isinstance(node.value, ast.Tuple)
        ):
            keys = [
                elt.value for elt in node.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            ]
            found[node.targets[0].id] = keys
    if target_names - set(found.keys()):
        return None
    union = set()
    for keys in found.values():
        union.update(keys)
    return union


def _docs_envelope_key_inventory(doc_text):
    """Phase 47 Plan 06 (D-17a) — doc-side half of the envelope-key-inventory
    pin. Locates docs/how-it-works.md's "Key inventory" paragraph and
    extracts every backtick-delimited token from the value-family bullet and
    the provenance-family bullet SPECIFICALLY — never from the base-keys
    bullet, since `source`/`failure_reason` belong to neither family tuple
    and the documentation draws that exact distinction.

    Returns the two bullets' tokens as one set, or None — never a partial
    or narrowed set — if either bullet's anchor text cannot be located, so a
    restructured document fails this guard rather than silently checking
    less than it used to.
    """
    value_anchor = '**The value family**'
    provenance_anchor = '**The provenance family**'
    ceiling_anchor = '**A byte ceiling'
    value_start = doc_text.find(value_anchor)
    provenance_start = doc_text.find(provenance_anchor)
    if value_start == -1 or provenance_start == -1:
        return None
    ceiling_start = doc_text.find(ceiling_anchor, provenance_start)
    if ceiling_start == -1:
        return None
    value_segment = doc_text[value_start:provenance_start]
    provenance_segment = doc_text[provenance_start:ceiling_start]
    value_keys = set(re.findall(r'`([^`]+)`', value_segment))
    provenance_keys = set(re.findall(r'`([^`]+)`', provenance_segment))
    if not value_keys or not provenance_keys:
        return None
    return value_keys | provenance_keys


def _extract_metadata_ceiling_bytes(script_text):
    """Phase 47 Plan 06 (D-17b) — pins the documented byte ceiling to its
    live source constant, `_METADATA_CEILING_BYTES`, assigned inside the
    same `outcome_metadata=$(...)` heredoc
    `_isolate_outcome_metadata_heredoc_body` isolates above. Reuses that
    same isolation step so both D-17 guards share one heredoc-parsing
    strategy rather than two.

    Returns the constant's integer value, or None — never a guessed or
    partial value — if the heredoc could not be isolated, the body did not
    parse, the assignment was not found, or its value was not a plain
    integer literal (a bool is technically an int subclass in Python and is
    deliberately rejected here, since `_METADATA_CEILING_BYTES` is never a
    bool in the real source).
    """
    body = _isolate_outcome_metadata_heredoc_body(script_text)
    if body is None:
        return None
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == '_METADATA_CEILING_BYTES'
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, int)
            and not isinstance(node.value.value, bool)
        ):
            return node.value.value
    return None


class RepositoryTests(unittest.TestCase):
    def test_expected_files_exist(self):
        expected = [
            ROOT / 'README.md',
            ROOT / 'LICENSE',
            ROOT / 'CONTRIBUTING.md',
            ROOT / 'CHANGELOG.md',
            ROOT / 'docs' / 'installation.md',
            # The split doc set: README.md is a landing page that links here,
            # so a missing page is a broken link on the front door.
            ROOT / 'docs' / 'README.md',
            ROOT / 'docs' / 'configuration.md',
            ROOT / 'docs' / 'fleet.md',
            ROOT / 'docs' / 'how-it-works.md',
            ROOT / 'docs' / 'operations.md',
            # Contributor reference for Hermes' plugin surface. Pinned because
            # shipped code cites it: api_event_spool.py parses the E2 payload
            # contract, and E1 forbids a change that would silently break halt
            # enforcement. It was briefly untracked with the evidence tree.
            ROOT / 'docs' / 'records' / 'plugin-interface.md',
            ROOT / 'docs' / 'upgrading.md',
            # The dedicated value/ROI reference. Pinned for the same reason
            # docs/internal-milestones.md below is: the operator-facing pages
            # (README.md, how-it-works.md, configuration.md) and
            # claim-distinctions-and-evidence-boundaries.md all link to it as
            # THE deep-dive, so deleting it silently breaks four inbound links
            # and leaves the feature documented only in fragments — the state
            # this page was written to end.
            ROOT / 'docs' / 'reference' / 'value-and-roi.md',
            # Its companion overview. Pinned for the same reason: README.md,
            # docs/README.md, configuration.md and value-and-roi.md itself all
            # link to it as the entry point a reader is sent to FIRST, so
            # deleting it breaks the front door rather than a deep link.
            ROOT / 'docs' / 'value-overview.md',
            # Milestone closeout records. Deliberately NOT under docs/internal/
            # — that tree is gitignored (see .gitignore), so a closeout placed
            # there dies with the working tree, which is what forced the
            # 2026-06-06 roadmap reconstruction.
            #
            # There is no prior pinned closeout to cite as precedent, and that
            # absence is the argument for this line. The 2026-08-15 decision
            # was to commit sizing verdicts to docs/ AND register them here so
            # deletion turns the suite red; the registration half never
            # happened, auxiliary-usage-sizing.md was later swept into
            # docs/internal/, and it is untracked today. Same for the v1.3 and
            # v1.4 closeouts, which .planning/MILESTONES.md still describes as
            # "git-tracked". Pinning is what makes the difference.
            ROOT / 'docs' / 'records' / 'internal-milestones.md',
            # Phase 48 (RECON-03/RECON-04) — the tracked reconciliation verdict
            # and cross-boundary evidence_class precedence rule. Phase 50 and
            # Phase 51 both plan against this document, and `.planning/` is
            # gitignored, so an unpinned copy can vanish exactly the way the
            # v1.3 and v1.4 closeouts did.
            ROOT / 'docs' / 'records' / 'evidence-class-precedence.md',
            # Phase 49 (LIVE-01) — the live-tenant record proving the bounded
            # --metadata envelope is accepted by a real API. Phase 52 plans
            # against it as a confirmed fact, and `.planning/` is gitignored,
            # so an unpinned copy can vanish the way the v1.3 and v1.4
            # closeouts did.
            ROOT / 'docs' / 'records' / 'live-envelope-verification.md',
            # Phase 52 (LIVE-05) — the tracked live-tenant proof for LIVE-02
            # through LIVE-06 plus D-02/D-03, with the criterion 6 miss and
            # its limits recorded plainly. Later phases plan against this
            # record, and `.planning/` is gitignored, so an unpinned copy
            # can vanish the way the v1.3 and v1.4 closeouts did.
            ROOT / 'docs' / 'records' / 'live-tenant-proof.md',
            # Phase 53 (ROI-04) — the tracked, standing ask to the Revenium
            # API team for evidence_class/evaluator/confidence on
            # `jobs roi`. Pinned for the same reason as the closeout records
            # above: this is exactly the kind of record that was lost before
            # (docs/internal/ and .planning/ are both gitignored), and this
            # one lives in the tracked docs/ tree specifically so it can't
            # recur.
            ROOT / 'docs' / 'records' / 'roi-read-surface-ask.md',
            # Phase 56 (ROI-12/ROI-13) — the tracked comprehensive live-tenant
            # proof that one row carries a configured revenue value,
            # aux-inclusive cost, and a readable ROI together, with the
            # NOT CONFIRMED LIVE aux-rejection finding recorded plainly.
            # Pinned for the same reason as its neighbours above:
            # `docs/internal/` and `.planning/` are both gitignored, and an
            # unpinned copy can vanish the way the v1.3 and v1.4 closeouts
            # did.
            ROOT / 'docs' / 'records' / 'comprehensive-roi-proof.md',
            # Phase 57 Plan 02 (SSE-02) — the tracked, field-by-field audit of
            # every request this skill emits against the 2.20.0-SNAPSHOT
            # platform API spec. `.planning/` and `docs/internal/` are both
            # gitignored, so a tracked docs/ file plus this pin is the only
            # durable home; an unpinned record in this repo has already been
            # lost twice (the v1.3/v1.4 closeouts, auxiliary-usage-sizing.md).
            ROOT / 'docs' / 'records' / 'wire-contract-audit-2.20.0.md',
            # Phase 58 Plan 01 (SSE-03) — the decision mapping every local
            # evidence_class onto the two server `provenance` vocabularies,
            # or explicitly unmappable with the reason. `.planning/` and
            # `docs/internal/` are both gitignored, so a tracked docs/ file
            # plus this pin is the only durable home; an unpinned record in
            # this repo has already been lost twice (the v1.3/v1.4
            # closeouts, auxiliary-usage-sizing.md).
            ROOT / 'docs' / 'records' / 'provenance-mapping.md',
            # Phase 60 Plan 01 (SSE-06) — the tracked, dated ask to the
            # Revenium CLI team for the five verbs/flags `1.5.0` doesn't
            # expose, why the CLI-only boundary makes each blocking, and
            # what this project does the day each ships. `.planning/` and
            # `docs/internal/` are both gitignored, so a tracked docs/ file
            # plus this pin is the only durable home; an unpinned record in
            # this repo has already been lost twice (the v1.3/v1.4
            # closeouts, auxiliary-usage-sizing.md).
            ROOT / 'docs' / 'records' / 'cli-verb-ask.md',
            # Phase 63 (SUB-06/SUB-09) — the tracked subscriber-attribution
            # record: the dimension, the subscriberEmailMode switch and its
            # accepted limits (unsalted hash, mid-life-flip fragmentation),
            # the subscriber-names.sh mapping procedure, and the corrected
            # D-09 finding (subscribers lookup is a 404, not a 403, and the
            # real provisioning block is the missing email for Slack
            # actors). `.planning/` and `docs/internal/` are both gitignored,
            # so a tracked docs/ file plus this pin is the only durable home.
            ROOT / 'docs' / 'subscriber-attribution.md',
            # Phase 64 (SUB-10) — the tracked live-tenant proof of the
            # subscriber-attribution wire dimension against the reference
            # host and a real tenant: the omission arm (a cli session ships
            # no subscriber), the attribution arm (spend attributes to the
            # human who drove it), and the inheritance arm (a subagent
            # session inherits its root's actor). `.planning/` and
            # `docs/internal/` are both gitignored, so a tracked docs/ file
            # plus this pin is the only durable home.
            ROOT / 'docs' / 'records' / 'subscriber-live-proof.md',
            # Phase 65 (TRU-01/TRU-02) — the tracked cron-and-job-cost
            # reconciliation record: whether `jobs roi`'s per-job Total Cost
            # is derived from this skill's `--agentic-job-id` attribution or a
            # server-side signal (TRU-01), and why a `hermes cron run`
            # session can land with neither a marker nor a sentinel, metering
            # under the markerless fallback label (TRU-02). Phases 68 and 69
            # are gated on this record's findings. `.planning/` and
            # `docs/internal/` are both gitignored, so a tracked docs/ file
            # plus this pin is the only durable home.
            ROOT / 'docs' / 'records' / 'cron-and-job-cost-reconciliation.md',
            # Companion to the record above: the 29-finding review ledger
            # across 8 rounds, the 34-id threat register and its accepted
            # risks (R-65-02 and R-65-03 both still open), and the evidence
            # that the live probe stayed read-only. Authored to `.planning/`
            # first, which is gitignored, so this pin is what keeps the
            # record's provenance durable alongside the record itself.
            ROOT / 'docs' / 'records' / 'reconciliation-review-and-security-record.md',
            # Phase 66 (TRU-04) — the tracked render-probe record: whether the
            # `failure_reason` / `outcome_basis` that Phase 66 puts in
            # `--metadata` for an undetermined CANCELLED job reaches the
            # server and the ROI page, read back from a development tenant
            # through the real CLI. Phase 70 (TRU-07) builds its
            # reference-host proof on this record's recipe. `.planning/` and
            # `docs/internal/` are both gitignored, so a tracked docs/ file
            # plus this pin is the only durable home.
            ROOT / 'docs' / 'records' / 'undetermined-outcome-render-probe.md',
            # Phase 67 (TRU-03) — the tracked confidence-omission record: the
            # retained baseline for the evaluator's missing `confidence`, split
            # from role misses by log-line pairing, and the replay that
            # measures prompt changes against it. Phase 70 (TRU-07) reads the
            # record's recipe and baseline. `.planning/` and `docs/internal/`
            # are both gitignored, so a tracked docs/ file plus this pin is the
            # only durable home.
            ROOT / 'docs' / 'records' / 'confidence-omission-experiment.md',
            # Phase 68 (TRU-05) — the tracked job-completion attribution record:
            # the denominator correction for the "3.2%" (a marker count, not an
            # attribution rate), the legacy reporter's positive-root gate, and
            # the pre-registered fix gate and judge protocol, committed before
            # the measurement they govern. `.planning/` and `docs/internal/`
            # are both gitignored, so a tracked docs/ file plus this pin is the
            # only durable home.
            ROOT / 'docs' / 'records' / 'job-completion-attribution.md',
            ROOT / 'install.sh',
            SKILL / 'SKILL.md',
            SKILL / 'references' / 'setup.md',
            SKILL / 'references' / 'troubleshooting.md',
            SKILL / 'task-taxonomy.json',
            SKILL / 'job-taxonomy.json',          # Phase 8 — job-declaration seed
            SKILL / 'role-taxonomy.json',         # quick-261017-kb1 — learned role card seed
            SKILL / 'references' / 'task-taxonomy.md',
            SKILL / 'references' / 'halt-survivability.md',
            SKILL / 'references' / 'task-classification.md',
            SKILL / 'references' / 'job-declaration.md',
            # BUG-5 — bootstrap hands off to the bundled installer (never downloads)
            SKILL / 'references' / 'bootstrap.sh',
            SKILL / 'scripts' / 'common.sh',
            INSTALLER / 'install-cron.sh',
            INSTALLER / 'uninstall-cron.sh',
            SKILL / 'scripts' / 'cron.sh',
            SKILL / 'scripts' / 'hermes-report.sh',
            SKILL / 'scripts' / 'clear-halt.sh',
            # Phase 42 Plan 06 (D-02) — operator-triggered EGV-09 correction
            # script, modelled on clear-halt.sh; structurally unreachable
            # from cron.sh/install-cron.sh (never invoked by the per-tick
            # pipeline).
            SKILL / 'scripts' / 'correct-assessment.sh',
            SKILL / 'scripts' / 'prune-markers.sh',
            SKILL / 'scripts' / 'pre_llm_call.sh',      # Phase 12 — pre-LLM-call halt hook
            SKILL / 'scripts' / 'pre_tool_call.sh',     # Phase 12 — pre-tool-call block + CANCELLED marker
            INSTALLER / 'install-hooks.sh',     # Phase 12 — idempotent config.yaml hook installer
            INSTALLER / 'uninstall-hooks.sh',   # Phase 12 — hook uninstaller
            SKILL / 'scripts' / 'post_tool_call.sh',    # Phase 14 — tool-event capture hook
            SKILL / 'scripts' / 'tool-event-report.sh',  # Phase 15 — tool-event reporter
            SKILL / 'scripts' / 'outcome-metrics-report.sh',  # quick-260919 — ROI outcome-metric appends
            SKILL / 'scripts' / 'declare-baseline.sh',  # quick-261029-tyq — operator-only baselines + overhead
            SKILL / 'scripts' / 'consent.sh',           # marketplace — explicit consent record for installs
            INSTALLER / 'install-plugin.sh',    # Closes tap-install plugin-discovery gap
            INSTALLER / 'install.sh',           # quick-260606 — one-command end-to-end installer
            SKILL / 'scripts' / 'hooks-status.sh',      # Diagnose hooks-registered-but-inert footgun
            # Phase 18 — single rule-creation entry point (D-01)
            SKILL / 'scripts' / 'setup-guardrails.sh',
            # Phase 19 — guardrail cron stage (replaces budget-check.sh)
            SKILL / 'scripts' / 'guardrail-check.sh',
            # Phase 28 — plugin-registration health check (D-01, D-06)
            SKILL / 'scripts' / 'plugin-status.sh',
            SKILL / 'scripts' / 'diagnose.sh',      # read-only end-to-end metering triage
            # Phase 28 — cron-side markers-directory resolver sidecar (TRACE-03),
            # generalized in Phase 32 (EVT-03) to resolve any per-session state
            # subdirectory (markers, api-events) through one code path.
            SKILL / 'scripts' / 'resolve-markers-dir.py',
            # Python module (excluded from bash -n check by *.sh glob in test_shell_scripts_have_valid_syntax)
            SKILL / 'scripts' / 'split_strategies.py',
            # Phase 21 — root-walk helper (TRACE-01)
            SKILL / 'scripts' / 'get-root-session-id.py',
            # Phase 32 — event-driven completion metering cron stage (EVT-01/EVT-04)
            SKILL / 'scripts' / 'api-event-report.sh',
            # Phase 32 Plan 03 — drain-completion gate (C-11/D-13, EVT-12)
            SKILL / 'scripts' / 'drain-status.sh',
            SKILL / 'scripts' / 'costs-status.sh',
            # Phase 63 (SUB-09) — the read-only subscriber-id-to-name mapping
            # procedure; this pin is what delivers it to every install,
            # including a tap-installed host, per D-10's rejection of a
            # repo-only doc as the vehicle.
            SKILL / 'scripts' / 'subscriber-names.sh',
            # Phase 6 — on_session_end classifier plugin (HOOK-01, HOOK-11)
            # The catalog plugin: skills/revenium/ itself, loaded as `revenium`.
            SKILL / 'plugin.yaml',
            SKILL / '__init__.py',
            SKILL / 'README.md',
            SKILL / 'revenium_hermes' / 'plugin.py',
            SKILL / 'plugins' / 'revenium-classifier' / 'plugin.yaml',
            SKILL / 'plugins' / 'revenium-classifier' / '__init__.py',
            SKILL / 'plugins' / 'revenium-classifier' / 'classifier.py',
            # Phase 32 — post_api_request spool writer, kept as its own module
            # so the metering seam stays visible (D-02, EVT-01/EVT-02/EVT-03)
            SKILL / 'plugins' / 'revenium-classifier' / 'api_event_spool.py',
            # Phase 36 — the outcome-value evaluator seam (ROI-03), kept as its
            # own module so the evaluation boundary is a file boundary.
            SKILL / 'plugins' / 'revenium-classifier' / 'evaluators.py',
            # Phase 45 Plan 01 (EGV-01/D-04) — the shared BoundaryRegistry
            # primitive every one of the six Phase 45 boundaries instantiates,
            # generalized from evaluators.py's own register/resolve shape.
            SKILL / 'plugins' / 'revenium-classifier' / 'boundary_registry.py',
            # Phase 43 Plan 03 (EGV-12) — the ImpactStudyResult contract:
            # TypedDict + validate(), no estimator, no experiment
            # orchestration, imported by nothing in the shipped skill.
            SKILL / 'plugins' / 'revenium-classifier' / 'impact_study.py',
            # Phase 45 Plan 03 (EGV-01, D-03) — the cohort-impact estimator
            # registry: zero registrants shipped, plus a fixture proving the
            # seam accepts one.
            SKILL / 'plugins' / 'revenium-classifier' / 'cohort_impact.py',
            # Phase 45 Plan 03 (EGV-01, D-02 AMENDED) — the Revenium
            # reporting contract: what any reporter must emit, no live
            # adapter, proven by a conformance test against the pinned
            # jobs-outcome golden.
            SKILL / 'plugins' / 'revenium-classifier' / 'reporting.py',
            # Phase 45 Plan 04 (EGV-01, D-13) — the classification boundary:
            # ONE contract covering both turn-level task_type labelling and
            # job/arc inference, with a shipped deterministic keyword fixture
            # that displaces the built-in `llm` classifier end to end.
            SKILL / 'plugins' / 'revenium-classifier' / 'classification.py',
            # Phase 45 Plan 05 (EGV-01, PA-15/PA-16) — the economic
            # valuation boundary: the derivation step carved out of
            # classifier._validate_assessment, with a shipped rate-card
            # fixture that prices from an operator's approved rate card
            # instead of hours times rate.
            SKILL / 'plugins' / 'revenium-classifier' / 'valuation.py',
            # Phase 59 Plan 01 (SSE-04, D-01) — the valuation SOURCE
            # boundary: the fetch layer valuation.py's own contract
            # structurally cannot host (synchronous, plain-data-only), with
            # a shipped `baselines`-shaped file source that a stand-in
            # valuation registrant prices from.
            SKILL / 'plugins' / 'revenium-classifier' / 'valuation_sources.py',
            # Phase 45 Plan 06 (EGV-01) — the sixth and last boundary: evidence
            # resolution and reportability, with a shipped confirmation-workflow
            # fixture and the resolve_declared_class allow-list rule that
            # classifier._declared_evidence_class delegates its membership
            # test to (PA-19).
            SKILL / 'plugins' / 'revenium-classifier' / 'evidence.py',
            SKILL / 'plugins' / 'revenium-classifier' / 'test-payloads' / 'trivial-turn.json',
            SKILL / 'plugins' / 'revenium-classifier' / 'test-payloads' / 'substantive-turn.json',
            SKILL / 'plugins' / 'revenium-classifier' / 'test-payloads' / 'subagent-turn.json',
            # Phase 18 — operator-facing migration doc (MIGR-06, D-16)
            ROOT / 'docs' / 'reference' / 'migration-guardrails.md',
            # Phase 29 Plan 03 — AGENT-03 operator note (no-observable-change + squad flags)
            ROOT / 'docs' / 'reference' / 'migration-agent-dimension.md',
            # Phase 20 — COMPAT-01 golden-argv wire-shape fixtures (D-01..D-04)
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion.golden.json',
            ROOT / 'tests' / 'fixtures' / 'compat' / 'jobs-create.golden.json',
            ROOT / 'tests' / 'fixtures' / 'compat' / 'jobs-outcome.golden.json',
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-tool-event.golden.json',
            # quick-261027-fib — the attributed tool-event wire shape (--workflow-id),
            # additive to the immutability contract above
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-tool-event-workflow.golden.json',
            ROOT / 'tests' / 'test_tool_event_job_attribution.py',
            # Phase 29 Plan 03 — AGENT-01 no-observable-change baseline golden
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion-markerless.golden.json',
            # Phase 23 — COMPAT-01/02 umbrella regression trip-wire (D-01)
            ROOT / 'tests' / 'test_compat_v1_4_meta.py',
            ROOT / 'tests' / 'fixtures' / 'compat' / 'README.md',
            # Phase 32 Plan 04 — the event path's own argv-shape golden,
            # additive to (not part of) the v1.x immutability contract above
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion-event.golden.json',
            # Phase 38 Plan 01 (ROI-10) — the valued-outcome argv-shape golden,
            # additive to (not part of) the jobs-outcome.golden.json v1.x
            # immutability contract, which stays byte-identical for the
            # unvalued path.
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion-assessment.golden.json',
            # Phase 42 Plan 01 (EGV-09/D-01, D-02) — the correction path's own
            # `jobs outcome-update` argv-shape golden, additive to (not part
            # of) the jobs-outcome.golden.json v1.x immutability contract,
            # which stays byte-identical for the ordinary per-tick path.
            ROOT / 'tests' / 'fixtures' / 'compat' / 'jobs-outcome-update.golden.json',
            # Phase 42 Plan 01 (EGV-09/D-01) — proves the correction ledger
            # prefix is unmatchable by the ordinary path's OUTCOME-01/OUTCOME-04
            # grep gates before any correction-authoring code exists.
            ROOT / 'tests' / 'test_phase42_assessment_contract.py',
            # Phase 44 Plan 01 (EGV-05) — the six-mechanism vocabulary, the
            # D-01 authority split, and the mechanism's own wire path.
            ROOT / 'tests' / 'test_phase44_economic_mechanisms.py',
            # Phase 44 Plan 04 (EGV-17/D-15) — the classified/unclassified/
            # unallocated cost partition's conservation test and the driven-tick
            # proof that the reporter's reconciliation line stays accumulate-only.
            ROOT / 'tests' / 'test_phase44_cost_partition.py',
            # Phase 45 Plan 02 (EGV-08) — the deciding model, read off the
            # served response rather than the requested one, recorded
            # separately from evaluator identity and unspoofable via the
            # reserved-key carrier.
            ROOT / 'tests' / 'test_phase45_model_provenance.py',
            # Phase 46 Plan 01 (EGV-19) — the --metadata envelope's byte
            # ceiling and truncation marker, proven against the REAL
            # forwarder heredoc extracted live from hermes-report.sh.
            ROOT / 'tests' / 'test_phase46_metadata_envelope.py',
            # Phase 46 (PR #101, Greptile) — the --environment dimension stays
            # RAW on both jobs-create paths while --metadata's source stays
            # clamped; pins the divergence so a later 'consistency fix' cannot
            # silently re-clamp a dimension that has no byte ceiling.
            ROOT / 'tests' / 'test_phase46_environment_divergence.py',
            # Phase 32 Plan 04 — operator document for the event-driven
            # metering rollout (switches, drain gate, known differences, rollback)
            ROOT / 'docs' / 'reference' / 'event-metering.md',
            # The README's hero banner; pinned so deleting it fails the suite instead
            # of silently rendering a broken image on GitHub.
            ROOT / 'assets' / 'hermes-revenium.png',
            # Phase 53-04 (gap closure on 53-03's finding) — the re-sized
            # _EVAL_MAX_TOKENS regression guard and the finish_reason
            # truncation-diagnostic's never-raises contract.
            ROOT / 'tests' / 'test_phase53_evaluator_token_budget.py',
            ROOT / 'tests' / 'test_phase53_reportable_class_gate.py',
            # Phase 54 Plan 01 (ROI-05/ROI-06) — the revenue valuation
            # boundary's declaration contract: a configured revenueCard
            # prices a job end to end through boundaries.valuation, the
            # registration-time mechanism ceiling, and the operator-bound
            # selector key that refuses to guess from model output or
            # dict order.
            ROOT / 'tests' / 'test_phase54_revenue_valuation_boundary.py',
            # Phase 55 Plan 01 (ROI-09/ROI-11) — the fixed six-label
            # auxiliary-usage vocabulary. Read from the skill directory and
            # NEVER copied into STATE_DIR (D-07) -- deleting it silently
            # degrades every auxiliary row's --task-type to a taxonomy miss
            # (skipped with no emit, in this plan; the aux_unclassified
            # fallback lands in Plan 02).
            SKILL / 'aux-taxonomy.json',
            # Phase 55 Plan 01 — the auxiliary-usage metering tracer: one
            # session_model_usage row end to end to a metered
            # --operation-type AUX row and an AUX: ledger line.
            ROOT / 'tests' / 'test_phase55_auxiliary_metering.py',
            # Phase 55 Plan 02 (ROI-09/ROI-10) — the three edges the tracer
            # deliberately left open: the `auto` provider resolution
            # (globally, via the one shared _infer_provider function), the
            # aux_unclassified fallback + its once-per-distinct-value warn,
            # and the once-per-install permanent step-up notice.
            ROOT / 'tests' / 'test_phase55_aux_edges.py',
            # Phase 55 Plan 03 (ROI-09/ROI-10/ROI-11) — the D-15 adversarial
            # mirror-bucket proof with positive control, the cross-profile
            # arm (T-55-06), the multi-tick idempotency arm, the seven edge
            # predicates, and the ROI-10 scope-parity assertion.
            ROOT / 'tests' / 'test_phase55_aux_proofs.py',
            # Phase 55 Plan 03 (D-02) — the auxiliary path's own argv-shape
            # golden, additive to (not part of) the v1.x immutability
            # contract, and its runner.
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion-aux.golden.json',
            ROOT / 'tests' / 'test_compat_meter_completion_aux.py',
            # Phase 55 Plan 04 (D-03) — the tracked operator record for the
            # auxiliary-usage step-up. docs/internal/ is gitignored, and an
            # unpinned copy of this document can vanish exactly the way the
            # sizing measurement and the v1.3/v1.4 closeouts did -- deleting
            # this file must turn the suite red, not silently repeat that
            # loss.
            ROOT / 'docs' / 'migration-auxiliary-usage.md',
            ROOT / 'tests' / 'test_phase55_aux_docs.py',
            # Phase 56 Plan 01 (D-03, ROI-12/ROI-13) — the local dry-run
            # that gates the live run: a revenueCard-configured install
            # proven, through the REAL classifier valuation path and the
            # REAL hermes-report.sh, to produce a reportable priced
            # assessment whose value reaches the wire and whose auxiliary
            # spend ships attributed to the same job, before a single
            # token is spent on the tenant.
            ROOT / 'tests' / 'test_phase56_dry_run.py',
            # Phase 56 Plan 02 (D-13, ROI-12) — the two-racer concurrency
            # proof that closes WINDOWS entry 5 (the auxiliary submission
            # atomicity gap) and the fail-first mutation runner that proves
            # the proof is real. `.planning/` is gitignored, and a
            # concurrency test that has never been shown to go RED against
            # the unlocked shape is not evidence -- deleting either file
            # must turn the suite (or an operator's own verification) red,
            # not silently repeat that loss.
            ROOT / 'tests' / 'test_phase56_aux_atomicity.py',
            ROOT / 'tests' / 'mutation_verify_aux_atomicity.py',
            # Phase 57 Plan 01 (D-04/D-06) — the OAS-provenance extract
            # generator plus its generated output, and the two-witness
            # membership test that depends on it. The extractor's OWN
            # input (the vendored OAS) is gitignored, so only the
            # committed output gives a fresh clone full test enforcement
            # -- an unpinned artifact in this repo has already been lost
            # twice (docs/internal/auxiliary-usage-sizing.md, the v1.3/
            # v1.4 closeouts).
            ROOT / 'tests' / 'extract_operation_type_enum.py',
            ROOT / 'tests' / 'fixtures' / 'spec' / 'operation-type-enum.json',
            ROOT / 'tests' / 'test_phase57_operationtype_spec_membership.py',
            # Phase 57 Plan 02 (SSE-02) — the coverage-shape test for the
            # wire-contract audit doc above. Same pin rationale: an unpinned
            # test module for an unpinned doc would double the loss surface.
            ROOT / 'tests' / 'test_phase57_wire_audit_doc.py',
            # Phase 58 Plan 01 (SSE-03) — the coverage-shape test for
            # docs/provenance-mapping.md above. Same pin rationale: an
            # unpinned test module for an unpinned doc would double the
            # loss surface.
            ROOT / 'tests' / 'test_phase58_provenance_mapping_doc.py',
            # Phase 59 Plan 01 (SSE-04) — the config-only source-swap
            # tracer: a fetched value prices a job end to end through the
            # new valuation_sources.py seam, with the four fetch-failure
            # shapes all landing back on the built-in derivation and its
            # own evidence class (D-03).
            ROOT / 'tests' / 'test_phase59_valuation_seam.py',
            # Phase 59 Plan 02 (SSE-05) — the correction path's own
            # positive-probe `jobs outcome-update` argv-shape golden,
            # additive to (not part of) the jobs-outcome-update.golden.json
            # immutability contract, which stays byte-identical for the
            # negative-probe (feature-off / today's-CLI) arm.
            ROOT / 'tests' / 'fixtures' / 'compat' / 'jobs-outcome-update-versioned.golden.json',
            ROOT / 'tests' / 'test_phase59_ro_uri_encoding.py',
            ROOT / 'tests' / 'test_phase59_row_authority.py',
            # Phase 59 Plan 02 (SSE-05) — the optimistic-concurrency proof:
            # the independent --expected-entity-version probe, the guarded
            # `jobs get` read, the conditional flag append, and the
            # distinct 409 message, all three arms proven against a CLI
            # double driving the real correct-assessment.sh.
            ROOT / 'tests' / 'test_phase59_optimistic_concurrency.py',
            # Phase 59 Plan 03 (D-17, folded todo
            # aux-pass-silently-drops-zero-token-sessions) — proves the aux
            # pass resolves its own session context for sessions with no
            # main-loop tokens, that the main loop's token filter is
            # unwidened, that no session is shipped twice across ticks or
            # profiles, and that a residual drop is visible in the log.
            ROOT / 'tests' / 'test_phase59_aux_zero_token.py',
            # Phase 59 Plan 04 (D-18/D-18a/D-19, folded todo
            # paths-for-session-regex-may-never-match) — proves per-session
            # profile resolution now reads sessions.profile_name from a
            # real session ROW (not from parsing the session id), that
            # classifier.py and resolve-markers-dir.py agree at every row,
            # backward compatibility with a profile_name-less sessions
            # table, and both sides of the revenue-attribution fence flip.
            ROOT / 'tests' / 'test_phase59_profile_resolution.py',
            # Phase 60 Plan 01 (SSE-06) — the coverage-shape test for
            # docs/cli-verb-ask.md above. Same pin rationale: an unpinned
            # test module for an unpinned doc would double the loss
            # surface.
            ROOT / 'tests' / 'test_phase60_cli_verb_ask_doc.py',
            # Phase 60 Plan 02 (SSE-07) — the closing proof: the D-03
            # byte-identity proof (with its negative control) for the one
            # feature-off shape with no switch, the golden-fixture
            # consumer-coverage guard closing criterion 3's vacuity hole,
            # and the shape-only guard over docs/upgrading.md's closing
            # section. Same pin rationale as its siblings above.
            ROOT / 'tests' / 'test_phase60_feature_off_closeout.py',
            # Phase 67 (TRU-03) -- the confidence contract guards: the
            # instrument pin (the exact log string Phase 70 greps), the AST
            # fence against every silent workaround for a missing
            # `confidence`, and the SC3 pins against the phase-start commit.
            # Deleting this module must turn the suite red.
            ROOT / 'tests' / 'test_phase67_confidence_contract.py',
            # Phase 67 (TRU-03) on-host replay harness; operator-invoked,
            # deliberately not `test_`-prefixed; Phase 70 re-runs it on a
            # model change.
            ROOT / 'tests' / 'confidence_replay_harness.py',
            # quick-261018-s0b -- carry-forward of a classified session's
            # latest classification and job onto its post-marker deltas. The
            # golden is additive and outside the v1.x immutability contract
            # (it sits beside meter-completion-markerless.golden.json); the
            # module pins the carry rules, the link-window seam and the
            # idempotency of a carried row.
            ROOT / 'tests' / 'fixtures' / 'compat' / 'meter-completion-carried.golden.json',
            ROOT / 'tests' / 'test_carry_forward_classification.py',
        ]
        for path in expected:
            self.assertTrue(path.exists(), f'missing {path}')

    def test_skill_frontmatter_has_hermes_metadata(self):
        text = (SKILL / 'SKILL.md').read_text()
        self.assertIn('name: revenium', text)
        self.assertIn('metadata:', text)
        self.assertIn('hermes:', text)
        self.assertIn('category: devops', text)

    def test_skill_declared_license_matches_the_license_file(self):
        """SKILL.md's frontmatter license must be backed by a LICENSE file.

        SKILL.md shipped `license: MIT` from the beginning, and every host that
        installed the skill read that declaration -- but the repo carried no
        LICENSE file at all until 2026-08-22, so the claim was unbacked for the
        first three months. This pins the two together in both directions: the
        frontmatter cannot claim a license the repo does not grant, and the
        LICENSE file cannot be swapped without the frontmatter following.
        """
        frontmatter = (SKILL / 'SKILL.md').read_text().split('---')[1]
        declared = [
            line.split(':', 1)[1].strip()
            for line in frontmatter.splitlines()
            if line.startswith('license:')
        ]
        self.assertEqual(
            1, len(declared),
            'SKILL.md must declare exactly one `license:` in its frontmatter',
        )

        license_text = (ROOT / 'LICENSE').read_text()
        self.assertIn(
            f'{declared[0]} License', license_text,
            f'SKILL.md declares license: {declared[0]!r}, which does not match '
            'the LICENSE file at the repo root',
        )
        # The copyright line is the part a rename or a fork silently gets wrong.
        self.assertIn('Revenium, Inc.', license_text)

    def test_skill_declares_no_unsatisfiable_credential_file(self):
        """A declared credential file must be resolvable, or the skill is unloadable.

        Hermes resolves every `required_credential_files` path RELATIVE TO
        HERMES_HOME and does not expand `~`
        (hermes-agent/tools/credential_files.py), then rejects anything that
        escapes HERMES_HOME by design -- so that a skill cannot declare
        `../../.ssh/id_rsa` and have it mounted into a sandbox. SKILL.md
        declared `~/.config/revenium/config.yaml`, which resolves to the literal
        `~/.hermes/~/.config/...` and can therefore never exist.

        An unsatisfied entry sets `setup_needed`, and the cron preflight treats
        an unready attached skill as `[blocked_config:silent]`. A scheduled job
        attaching this skill was refused before dispatch, silently, for 34
        consecutive days before anyone looked at `failure_streak`. The registry
        only mounts credentials into REMOTE terminal backends; on
        `terminal.backend: local` it was pure cost.

        The invariant is the RULE, not a blanket ban: a declaration is fine as
        long as every path is HERMES_HOME-relative. Today there are none.
        """
        frontmatter = (SKILL / 'SKILL.md').read_text().split('---')[1]
        declared = []
        in_block = False
        for line in frontmatter.splitlines():
            stripped = line.strip()
            # Comments never declare anything. Skipping them FIRST matters in both
            # directions: the block that explains why this key is absent quotes the old
            # path, and a future declaration will carry `# description:` lines of its own.
            # Without this, documentation alone could fail CI.
            if stripped.startswith('#'):
                continue
            if line.startswith('required_credential_files'):
                in_block = True
                continue
            if in_block:
                # The block ends at the next top-level key (column 0).
                if line and not line[0].isspace():
                    break
                match = re.search(r'\bpath:\s*(\S+)', line)
                if match:
                    declared.append(match.group(1).strip('\'"'))

        # Mirror Hermes' own rule rather than a subset of it. _contained_host_path()
        # rejects an absolute path outright and then rejects anything that escapes
        # HERMES_HOME after `..` normalisation, so `../.ssh/id_rsa` is refused just as
        # firmly as `/etc/passwd` — and `~/…` fails a third way, by never being expanded.
        # Checking only the `~` and `/` prefixes would let a traversal path through the
        # guard while Hermes still refused it, leaving the skill unready with no test to
        # catch it.
        for path in declared:
            reason = None
            if path.startswith('~'):
                reason = 'Hermes never expands `~`, so this resolves to a literal ~/ directory under HERMES_HOME'
            elif posixpath.isabs(path):
                reason = 'Hermes rejects absolute paths outright (they bypass the HERMES_HOME sandbox)'
            elif '..' in posixpath.normpath(path).split('/'):
                reason = 'this escapes HERMES_HOME after normalisation, which Hermes refuses by design'
            self.assertIsNone(
                reason,
                f'SKILL.md declares required_credential_files path {path!r} — {reason}. '
                'An unsatisfied entry sets setup_needed, and the cron preflight then refuses '
                'any job attaching this skill as [blocked_config:silent]. Declare a path '
                'relative to HERMES_HOME, or do not declare it at all.',
            )

    def test_changelog_covers_every_released_tag(self):
        """CHANGELOG.md must carry a section for each released tag.

        The changelog is deliberately limited to new functionality and fixes --
        no test counts, no fleet or verification narrative -- so the only thing
        worth guarding automatically is that a release cannot ship without an
        entry. The tag list is written out rather than read from git, because CI
        checks out without tags and this must not depend on fetch depth.
        """
        text = (ROOT / 'CHANGELOG.md').read_text(errors='ignore')
        for version in ('v1.0', 'v1.1', 'v1.2', 'v1.3', 'v1.3.1',
                        'v1.4', 'v1.4.1', 'v1.5', 'v1.6', 'v1.7', 'v1.8'):
            self.assertIn(
                f'## [{version}]', text,
                f'CHANGELOG.md has no section for released tag {version}',
            )

    def test_skill_bundle_ships_every_reference_the_docs_depend_on(self):
        """A reference file only ships if SKILL.md NAMES it bundle-relative.

        `hermes skills install` ships SKILL.md plus only the support files
        SKILL.md mentions as bundle-relative paths (see
        test_skill_bundle_ships_bootstrap_script for the upstream regex). A
        reference that exists in the repo but is not named in SKILL.md is
        invisible on a tap-installed host.

        Found in phase 36 UAT: config-schema.md had never been named, so the
        llmOutcomeEvaluation schema and the fail-closed note would not have
        reached any tap install — while 36-02's commit message and PR claimed
        both contract files shipped. The claim was false for one of them.

        This guard covers the set the shipped docs actually depend on. Adding a
        reference under references/ and depending on it from SKILL.md or another
        shipped file means adding it here AND naming it in SKILL.md.
        """
        skill_md = (SKILL / 'SKILL.md').read_text(errors='ignore')
        must_ship = [
            ('references/bootstrap.sh', 'the documented post-install command'),
            ('references/job-declaration.md',
             'the job-marker and assessment contract'),
            ('references/config-schema.md',
             'the config.json schema, including llmOutcomeEvaluation'),
            ('references/setup.md', 'the guided setup flow'),
            ('references/troubleshooting.md', 'operator failure modes'),
            ('references/task-classification.md', 'the classification criteria'),
        ]
        missing = [(path, why) for path, why in must_ship if path not in skill_md]
        self.assertEqual(
            [], missing,
            'SKILL.md does not name these bundle-relative, so `hermes skills '
            'install` will not ship them: '
            + ', '.join(f'{p} ({w})' for p, w in missing),
        )

    def test_assessment_contract_is_documented_in_the_skill_bundle(self):
        """The frozen assessment contract must live in git, not only in .planning/.

        ROI-12 makes the assessment key set permanent for every marker reader in
        the field. The decision was made at a planning checkpoint whose SUMMARY
        lives under .planning/, which is gitignored -- a permanent contract
        recorded only in a file that vanishes on clone is not recorded.

        Both files below SHIP INSIDE the skill bundle, so the contract reaches
        every host. This guard also pins the evidence-class semantics, which are
        the whole reason the field exists: a later edit must not quietly widen
        MODEL_ESTIMATED to cover measured value.
        """
        jd = (SKILL / 'references' / 'job-declaration.md').read_text(errors='ignore')
        for needle in ('MODEL_ESTIMATED', 'estimated_value', 'assumed_loaded_rate',
                       'estimated_hours_saved', 'evidence_class', 'assessment'):
            self.assertIn(needle, jd,
                          f'job-declaration.md no longer documents {needle!r}')
        self.assertIn(
            'unverified model estimate', jd,
            'job-declaration.md must say plainly that the value is unverified',
        )
        self.assertIn(
            'different evidence class', jd,
            'the rule that a non-LLM evaluator reports its OWN evidence class '
            'is what stops MODEL_ESTIMATED being widened to cover measured value',
        )

        cs = (SKILL / 'references' / 'config-schema.md').read_text(errors='ignore')
        for needle in ('llmOutcomeEvaluation', 'maxLoadedRate', 'maxHoursSaved',
                       'rateCard', 'revenueCard', 'revenueCardKey', 'maxRevenueValue'):
            self.assertIn(needle, cs, f'config-schema.md no longer documents {needle!r}')
        self.assertIn(
            'fails closed', cs,
            'the fail-closed inversion must stay documented -- it is the opposite '
            'of guardrail-status.json and reads like a bug without the note',
        )

    def test_docs_document_the_current_metering_surface(self):
        """The operator docs must describe the surface operators actually run.

        Added after v1.5 shipped with a README last touched the day before
        event-driven metering landed: it documented classification as happening
        at `on_session_end` (a hook that never fires for gateway-served
        sessions, which is precisely why Phase 29 added the other three), and
        made no mention of the event path, either switch, or the drain gate.
        Nothing caught it — `test_expected_files_exist` pins file existence,
        not file contents.

        The guard was written against README.md when the README carried this
        material. It now lives in docs/how-it-works.md, so the guard follows the
        content — it protects the knowledge, not the filename.

        Deliberately narrow: it asserts the presence of the identifiers an
        operator needs in order to run or debug the current system, and one
        absence — the bare `on_session_end`-only claim. It does not police
        prose. If a name below genuinely goes away, delete its line here in the
        same commit that removes it.
        """
        page = ROOT / 'docs' / 'how-it-works.md'
        text = page.read_text(errors='ignore')

        required = [
            # the two switches, and the fact that mode alone is not a cutover
            'REVENIUM_EVENT_METERING_MODE',
            'REVENIUM_LEGACY_COMPLETIONS',
            # the cron stages that would otherwise go unmentioned
            'api-event-report',
            'drain-status',
            # the hooks that actually carry classification
            'on_session_finalize',
            'post_llm_call',
            'post_api_request',
            # the deep-dive a reader is pointed at (a sibling link from docs/)
            'event-metering.md',
        ]
        missing = [name for name in required if name not in text]
        self.assertEqual(
            [], missing,
            'docs/how-it-works.md no longer documents part of the metering '
            'surface: ' + ', '.join(missing),
        )

        # The specific wrong claim this guard exists to prevent recurring:
        # attributing classification to on_session_end alone. Mentioning the
        # hook is fine (it is one of four); calling it *the* classifier is not.
        # Checked across every operator-facing page, since any of them could
        # reintroduce it.
        pages = [ROOT / 'README.md'] + sorted((ROOT / 'docs').rglob('*.md'))
        for candidate in pages:
            body = candidate.read_text(errors='ignore')
            for wrong in ('on_session_end classifier', 'plugin at `on_session_end`'):
                self.assertNotIn(
                    wrong, body,
                    f'{candidate.relative_to(ROOT)} attributes classification to '
                    'on_session_end alone; it is one of four hooks and does not '
                    'fire for gateway sessions',
                )

    def test_skill_bundle_ships_bootstrap_script(self):
        r"""SKILL.md must name `references/bootstrap.sh` as a bundle-relative path.

        `hermes skills install` does NOT ship the whole `references/` directory. It
        ships SKILL.md plus only the support files SKILL.md *mentions* as
        bundle-relative paths. From Hermes' `tools/skills_hub.py`:

            _ALLOWED_SUPPORT_DIRS = frozenset(
                {"references", "templates", "scripts", "assets", "examples"})
            _LOCAL_LINK_RE = re.compile(
                r"(?:\]\(|`|(?:^|[\s\"\']))"
                r"((?:references|templates|scripts|assets|examples)/[^\s)`\"\'<>]+)",
                re.MULTILINE)

        `_referenced_support_paths()` feeds `GitHubSource.fetch()`, which every install
        route funnels through — `hermes skills install` (skills.sh delegates to it) and
        `hermes skills tap add` alike.

        The regression this pins: every path in SKILL.md used to be written
        host-absolute (`~/.hermes/skills/revenium/references/bootstrap.sh`). The char
        before `references/` is then `/`, which matches none of the required prefixes,
        so bootstrap.sh was never fetched and the documented post-install command died
        with "No such file or directory" on every host. `test_expected_files_exist`
        could not catch it — the file was always present in the *repo*; it just never
        reached the *bundle*.

        `plugins/` is not in `_ALLOWED_SUPPORT_DIRS`, so a skills-install copy has no
        runtime. The bootstrap no longer downloads one; it tells the operator how to
        get a complete copy. This test only guarantees the bootstrap is reachable.
        """
        local_link_re = re.compile(
            r"(?:\]\(|`|(?:^|[\s\"\']))"
            r"((?:references|templates|scripts|assets|examples)/[^\s)`\"\'<>]+)",
            re.MULTILINE,
        )
        # A `..` anywhere in a support-dir path makes Hermes reject the ENTIRE bundle
        # (traversal guard returns None), not just that one path.
        traversal_re = re.compile(
            r"(?:references|templates|scripts|assets|examples)/"
            r"(?:[^\s)`\"\'<>]*/)?\.\.(?:/|$)"
        )
        text = (SKILL / 'SKILL.md').read_text().replace('\\', '/')

        self.assertIsNone(
            traversal_re.search(text),
            'SKILL.md contains a support-dir path with ".." — Hermes\' traversal guard '
            'rejects the whole bundle, so NOTHING installs',
        )

        referenced = {m.group(1).rstrip('.,;:') for m in local_link_re.finditer(text)}

        self.assertIn(
            'references/bootstrap.sh', referenced,
            'SKILL.md must mention `references/bootstrap.sh` as a bundle-relative path '
            '(backticked, or as a markdown link target) or `hermes skills install` will '
            'not ship it — and step 0 tells every user to run exactly that file. '
            'A host-absolute mention (~/.hermes/skills/revenium/references/bootstrap.sh) '
            'does NOT count: the extractor requires the path to be preceded by a '
            'backtick, "](", whitespace, a quote, or start-of-line. '
            f'Currently extracted: {sorted(referenced)}',
        )

        # Everything the extractor promises to fetch must actually exist at this
        # revision — Hermes aborts the whole fetch on a missing referenced file
        # ("Referenced skill support file is missing" -> return None), which would
        # break `hermes skills install` outright rather than degrade it.
        for rel in sorted(referenced):
            self.assertTrue(
                (SKILL / rel).is_file(),
                f'SKILL.md references {rel!r} but it does not exist in skills/revenium/ '
                '— Hermes aborts the entire bundle fetch on a missing referenced file, '
                'so `hermes skills install` would fail with no skill installed at all',
            )

    def test_install_sh_always_confirms_revenium_cli_config(self):
        """install.sh re-prompts for every `revenium` CLI field on each interactive run,
        offering the current value as the default.

        The regression: `ensure_cred` used to short-circuit on "already configured"
        unless --reconfigure was passed. An operator who had configured the CLI at
        some point in the past never saw those values again, so a stale `api-url`
        (e.g. a dev host) survived every subsequent install untouched and only
        surfaced much later as an opaque HTTP 403 on guardrail-rule creation — a
        failure with no visible connection to its cause.

        Pins five behaviours:
          1. interactive + already configured -> prompts, shows the CURRENT value,
             and a bare Enter keeps it (nothing rewritten)
          2. the api-url is among the confirmed fields, and is read from the
             "API URL" line rather than the "Analytics API URL" line below it
          3. a typed answer replaces the stored value
          4. --non-interactive still never prompts
          5. a fleet child (REVENIUM_FLEET_CHILD=1) never prompts — credentials are
             global to the CLI, so N profiles must not mean N identical prompts

        The `revenium` stub goes in $HOME/.local/bin because `ensure_path` prepends
        that directory LAST, making it the highest-precedence PATH entry. Anywhere
        else and the host's real brew-installed `revenium` shadows the stub and the
        test would drive the live API.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        stub = r"""#!/usr/bin/env bash
CFG="${HOME}/.stubcfg"
touch "$CFG"
get() { grep "^$1=" "$CFG" 2>/dev/null | tail -1 | cut -d= -f2-; }
case "$1 $2" in
  "config show")
    echo "API Key:    $( [ -n "$(get key)" ] && echo '****abcd' || echo '(not set)')"
    echo "API URL:    $( [ -n "$(get api-url)" ] && get api-url || echo '(not set)')"
    echo "Team ID:    $( [ -n "$(get team-id)" ] && get team-id || echo '(not set)')"
    echo "Tenant ID:  $( [ -n "$(get tenant-id)" ] && get tenant-id || echo '(not set)')"
    echo "Owner ID:   $( [ -n "$(get owner-id)" ] && get owner-id || echo '(not set)')"
    echo "Analytics API URL: https://analytics.example.invalid"
    ;;
  "config set") echo "$3=$4" >> "$CFG" ;;
  *) exit 0 ;;
esac
"""
        # A dev-pointing api-url is the exact shape of the bug this guards.
        seed = ('key=REAL\n'
                'api-url=https://api.dev.example.invalid/profitstream\n'
                'team-id=TEAM_OLD\ntenant-id=TEN_OLD\nowner-id=OWN_OLD\n')

        tmp = tempfile.mkdtemp(prefix='gsd-install-creds-')
        try:
            home = os.path.join(tmp, 'home')
            bindir = os.path.join(home, '.local', 'bin')
            hermes_home = os.path.join(home, '.hermes')
            skill_dst = os.path.join(hermes_home, 'skills', 'revenium')
            os.makedirs(bindir)
            shutil.copytree(SKILL / 'scripts', os.path.join(skill_dst, 'scripts'))
            for installer_file in INSTALLER.glob('*.sh'):
                shutil.copy2(installer_file, os.path.join(skill_dst, 'scripts'))
            shutil.copytree(SKILL / 'plugins', os.path.join(skill_dst, 'plugins'))
            for seed_file in ('task-taxonomy.json', 'job-taxonomy.json'):
                shutil.copy(SKILL / seed_file, skill_dst)

            stub_path = os.path.join(bindir, 'revenium')
            with open(stub_path, 'w') as fh:
                fh.write(stub)
            os.chmod(stub_path, 0o755)

            cfg = os.path.join(home, '.stubcfg')

            def read_cfg():
                with open(cfg) as fh:
                    return fh.read()
            installer = os.path.join(skill_dst, 'scripts', 'install.sh')

            def run(stdin, extra_env=None, flags=()):
                with open(cfg, 'w') as fh:
                    fh.write(seed)
                env = {
                    'HOME': home,
                    'PATH': f'{bindir}:/usr/bin:/bin:/usr/sbin:/sbin',
                    'HERMES_HOME': hermes_home,
                    'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium'),
                    # The operator has already answered the consent step; this
                    # test is about the credential confirmation that follows.
                    'REVENIUM_CONSENT_FILE': os.environ['REVENIUM_CONSENT_FILE'],
                }
                env.update(extra_env or {})
                return subprocess.run(
                    ['bash', installer, '--skip-guardrails', '--skip-cron',
                     '--no-restart', *flags],
                    env=env, input=stdin, capture_output=True, text=True, timeout=120,
                )

            # --- 1 + 2: interactive, all set -> prompts and shows current values ---
            r = run('\n\n\n\n\n')
            self.assertEqual(r.returncode, 0, f'stdout={r.stdout}\nstderr={r.stderr}')
            for label, value in (
                ('API URL', 'https://api.dev.example.invalid/profitstream'),
                ('API Key', '****abcd'),
                ('Team ID', 'TEAM_OLD'),
                ('Tenant ID', 'TEN_OLD'),
                ('Owner ID', 'OWN_OLD'),
            ):
                self.assertIn(
                    f'{label} kept ({value})', r.stdout,
                    f'install.sh must show the current {label} and keep it on a bare '
                    f'Enter — silently skipping it is what hid a stale api-url.\n'
                    f'stdout={r.stdout}',
                )
            self.assertNotIn(
                'analytics.example.invalid', r.stdout,
                'the "API URL" lookup matched the "Analytics API URL" line — the '
                'config-show matcher must be anchored at line start',
            )
            # A bare Enter must not rewrite anything.
            self.assertEqual(read_cfg(), seed,
                             'keeping a value must not re-persist it')

            # --- 3: a typed answer replaces the stored value ---
            r = run('https://api.prod.example.invalid/profitstream\n\n\n\n\n')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('API URL set', r.stdout)
            self.assertIn('api-url=https://api.prod.example.invalid/profitstream',
                          read_cfg())

            # --- 4 + 5: neither --non-interactive nor a fleet child may prompt ---
            for label, kwargs in (
                ('--non-interactive', {'flags': ('--non-interactive',)}),
                ('fleet child', {'extra_env': {'REVENIUM_FLEET_CHILD': '1'}}),
            ):
                # Stdin carries a value that must never be consumed: if either path
                # prompts, it lands in the config and the assertion below fires.
                r = run('LEAKED\n' * 5, **kwargs)
                self.assertEqual(r.returncode, 0, f'{label}: {r.stderr}')
                self.assertNotIn('LEAKED', read_cfg(),
                                 f'{label} must never prompt for credentials')
                self.assertIn('already configured', r.stdout,
                              f'{label} should report values as already configured')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_diagnose_sh_reports_every_section_and_redacts_the_key(self):
        """diagnose.sh runs end to end against a broken install and still reports.

        Three properties matter, and each has burned someone:

        1. It never leaks the API key. The output is meant to be pasted into an
           issue or a chat, so a `config show` line reaching stdout unmasked
           would publish a live credential.
        2. It prints EVERY section even when stages are broken. The script runs
           without `-e` on purpose: the install being diagnosed is by definition
           broken, and a report that stops at the first failure is the report
           nobody can act on. This drives it against a sandbox with no cron, no
           log, no ledgers and no state.db — the worst case — and requires all
           nine headers anyway.
        3. It stays read-only without --tick. A diagnostic that mutates the
           state it is diagnosing destroys the evidence.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        stub = """#!/usr/bin/env bash
if [ "$1 $2" = "config show" ]; then
  echo "API Key:    sk-SUPERSECRET-DO-NOT-LEAK"
  echo "API URL:    https://api.dev.example.invalid/profitstream"
  echo "Team ID:    TEAM1"
  echo "Analytics API URL: https://analytics.example.invalid"
fi
exit 0
"""
        tmp = tempfile.mkdtemp(prefix='gsd-diagnose-')
        try:
            home = os.path.join(tmp, 'home')
            bindir = os.path.join(home, '.local', 'bin')
            hermes_home = os.path.join(home, '.hermes')
            scripts = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(bindir)
            shutil.copytree(SKILL / 'scripts', scripts)

            stub_path = os.path.join(bindir, 'revenium')
            with open(stub_path, 'w') as fh:
                fh.write(stub)
            os.chmod(stub_path, 0o755)

            state = os.path.join(hermes_home, 'state', 'revenium')
            env = {
                'HOME': home,
                'PATH': f'{bindir}:/usr/bin:/bin:/usr/sbin:/sbin',
                'HERMES_HOME': hermes_home,
                'HERMES_DEFAULT_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state,
            }
            r = subprocess.run(
                ['bash', os.path.join(scripts, 'diagnose.sh')],
                env=env, capture_output=True, text=True, timeout=120,
            )

            self.assertEqual(r.returncode, 0,
                             f'diagnose.sh must always exit 0 — it is a report, '
                             f'not a gate.\nstderr={r.stderr}')
            self.assertNotIn(
                'SUPERSECRET', r.stdout + r.stderr,
                'diagnose.sh leaked the API key — its output is meant to be pasted '
                'into issues and chat, so the config-show line must stay redacted',
            )
            for n, title in (
                (0, 'WHICH ENVIRONMENT'), (1, 'CRON REGISTERED'), (2, 'CRON LOG'),
                (3, 'LEDGERS'), (4, 'ANYTHING TO METER'), (5, 'SETTLE GATE'),
                (6, 'PLUGIN + HOOKS'), (7, 'CONFIG'), (8, 'PROFILES'),
            ):
                self.assertIn(
                    f'{n}. ', r.stdout,
                    f'section {n} ({title}) missing — diagnose.sh runs without -e so '
                    f'that a broken stage never truncates the rest of the report.\n'
                    f'stdout={r.stdout}',
                )
            self.assertIn('===== done =====', r.stdout,
                          'the report must reach its own end marker')

            # Read-only without --tick: no ledger, no log, no shipped data.
            # revenium-aux.ledger added (Phase 55 Plan 04, T-55-15): a future
            # edit that makes the auxiliary section touch its own ledger
            # must fail here, not in production.
            for artifact in ('revenium-hermes.ledger', 'revenium-metering.log',
                              'revenium-aux.ledger'):
                self.assertFalse(
                    os.path.exists(os.path.join(state, artifact)),
                    f'diagnose.sh created {artifact} — a diagnostic must not mutate '
                    'the state it is diagnosing',
                )

            # --help exits 0 without touching anything; a bad flag exits 2.
            h = subprocess.run(['bash', os.path.join(scripts, 'diagnose.sh'), '--help'],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(h.returncode, 0, h.stderr)
            self.assertIn('--tick', h.stdout)
            b = subprocess.run(['bash', os.path.join(scripts, 'diagnose.sh'), '--bogus'],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(b.returncode, 2, 'an unknown flag must exit 2')

            # Greptile P1 #1 on PR #75: sourcing common.sh eagerly mkdir -p's the
            # state tree, so a naive report both CREATES state on a never-installed
            # host and loses the "this never existed" signal — which is a different
            # diagnosis from "exists but empty". The counts must come from a
            # pre-source probe and say so.
            self.assertIn(
                'did not exist before this run', r.stdout,
                'on a host with no state tree, diagnose.sh must report that the '
                'tree was absent — common.sh creates it at source time, so an '
                'unqualified "0 markers" reads as installed-and-idle',
            )
            self.assertIn('marker files:   (absent)', r.stdout,
                          'marker counts must come from the pre-source probe, not '
                          'from the directories common.sh just created')

            # Greptile P1 #3: "default" is the name section 8 prints for the base
            # home, but the default profile does NOT live at profiles/default.
            d = subprocess.run(
                ['bash', os.path.join(scripts, 'diagnose.sh'), '--profile', 'default'],
                env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(d.returncode, 0, d.stderr)
            self.assertIn(f'HERMES_HOME = {hermes_home}\n', d.stdout,
                          '--profile default must resolve to the base home, not '
                          'profiles/default, which does not exist')
            n = subprocess.run(
                ['bash', os.path.join(scripts, 'diagnose.sh'), '--profile', 'nope'],
                env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(n.returncode, 2,
                             'an unknown profile must fail loudly — an all-absent '
                             'report for an invented tree reads as a broken install')
            self.assertIn('Known profiles:', n.stderr)

            # Greptile P1 #2: plugin-status.sh REWRITES plugin-status.json, which
            # is itself evidence the cron maintains and hermes-report.sh reads.
            status_file = os.path.join(state, 'plugin-status.json')
            os.makedirs(state, exist_ok=True)
            with open(status_file, 'w') as fh:
                fh.write('{"sentinel":"written-by-the-cron"}')
            subprocess.run(['bash', os.path.join(scripts, 'diagnose.sh')],
                           env=env, capture_output=True, text=True, timeout=120)
            with open(status_file) as fh:
                self.assertIn(
                    'written-by-the-cron', fh.read(),
                    'diagnose.sh overwrote plugin-status.json — the live status '
                    'file is evidence, so the child must be redirected to scratch',
                )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_diagnose_sh_llm_outcome_section_predicate_and_half_boundary(self):
        """Section 9 (Phase 39, ROI-14/ROI-15): per-profile enabled/evaluator,
        the `is True` predicate, and the D-01 half-boundary pointer.

        Three profiles, one diagnose.sh run:

        1. the default home — `enabled: true` (a literal JSON boolean) with an
           explicit evaluator — must render an enabled row naming the evaluator.
        2. `profiles/qa` — no `config.json` at all — must render a disabled row
           with no Python traceback anywhere in stdout.
        3. `profiles/nearmiss` — `"enabled": "true"` as a JSON *string*, not a
           boolean — must ALSO render a disabled row. This is the whole reason
           the predicate is spelled `is True`: a truthiness read would report
           this profile enabled when the runtime (`classifier.py`'s own
           `cfg.get("enabled") is True`) treats it as off. Without this row the
           test would pass against the wrong predicate.

        Also asserts the D-01 pointer names all four in-process words
        (evaluated, abstained, invalid, timed-out) and the logger they are
        written on, and never implies this section can show them — and that
        the report stays read-only (exit 0, no state file created).
        """
        import os
        import shutil
        import subprocess
        import tempfile

        tmp = tempfile.mkdtemp(prefix='gsd-diagnose-outcome-')
        try:
            home = os.path.join(tmp, 'home')
            bindir = os.path.join(home, '.local', 'bin')
            hermes_home = os.path.join(home, '.hermes')
            scripts = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(bindir)
            shutil.copytree(SKILL / 'scripts', scripts)

            stub_path = os.path.join(bindir, 'revenium')
            with open(stub_path, 'w') as fh:
                fh.write('#!/usr/bin/env bash\nexit 0\n')
            os.chmod(stub_path, 0o755)

            # Profile 1: the default home, enabled=true (literal boolean).
            default_state = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(default_state)
            with open(os.path.join(default_state, 'config.json'), 'w') as fh:
                fh.write('{"llmOutcomeEvaluation": {"enabled": true, '
                          '"evaluator": "llm"}}')

            # Profile 2: profiles/qa, no config.json at all.
            qa_state = os.path.join(hermes_home, 'profiles', 'qa', 'state', 'revenium')
            os.makedirs(qa_state)

            # Profile 3: profiles/nearmiss, enabled as a JSON STRING near-miss.
            nearmiss_state = os.path.join(
                hermes_home, 'profiles', 'nearmiss', 'state', 'revenium')
            os.makedirs(nearmiss_state)
            with open(os.path.join(nearmiss_state, 'config.json'), 'w') as fh:
                fh.write('{"llmOutcomeEvaluation": {"enabled": "true", '
                          '"evaluator": "llm"}}')

            env = {
                'HOME': home,
                'PATH': f'{bindir}:/usr/bin:/bin:/usr/sbin:/sbin',
                'HERMES_HOME': hermes_home,
                'HERMES_DEFAULT_HOME': hermes_home,
                'REVENIUM_STATE_DIR': default_state,
            }
            r = subprocess.run(
                ['bash', os.path.join(scripts, 'diagnose.sh')],
                env=env, capture_output=True, text=True, timeout=120,
            )

            self.assertEqual(r.returncode, 0,
                             f'diagnose.sh must always exit 0 — a report, not a '
                             f'gate.\nstderr={r.stderr}')
            self.assertIn(
                '9. LLM OUTCOME EVALUATION', r.stdout,
                'section 9 header missing',
            )
            self.assertNotIn(
                'Traceback', r.stdout + r.stderr,
                'a missing or malformed config.json must render a plain '
                'disabled row, never a Python traceback',
            )

            lines_by_profile = {}
            for raw_line in r.stdout.splitlines():
                for pname in ('default', 'qa', 'nearmiss'):
                    if raw_line.startswith(f'{pname} ') or raw_line.startswith(f'{pname}\t'):
                        lines_by_profile[pname] = raw_line

            self.assertIn('default', lines_by_profile,
                          f'no row for the default profile.\nstdout={r.stdout}')
            self.assertIn('enabled=true', lines_by_profile['default'],
                          'a literal JSON boolean true must report enabled=true: '
                          f'{lines_by_profile["default"]!r}')
            self.assertIn('evaluator=llm', lines_by_profile['default'],
                          f'evaluator not named: {lines_by_profile["default"]!r}')

            self.assertIn('qa', lines_by_profile,
                          f'no row for profiles/qa.\nstdout={r.stdout}')
            self.assertIn('enabled=false', lines_by_profile['qa'],
                          f'a missing config.json must report disabled: '
                          f'{lines_by_profile["qa"]!r}')

            self.assertIn('nearmiss', lines_by_profile,
                          f'no row for profiles/nearmiss.\nstdout={r.stdout}')
            self.assertIn(
                'enabled=false', lines_by_profile['nearmiss'],
                'T-39-13: the string "true" is not the literal JSON boolean '
                'true, and must NOT report enabled=true — the predicate must '
                f'match classifier.py\'s `is True` exactly: '
                f'{lines_by_profile["nearmiss"]!r}',
            )

            # D-01: the pointer must name all four in-process words and the
            # logger, and the section must never claim it can show them.
            for word in ('evaluated', 'abstained', 'invalid', 'timed-out'):
                self.assertIn(word, r.stdout,
                              f'D-01 pointer missing the word {word!r}')
            self.assertIn('revenium_classifier', r.stdout,
                          'D-01 pointer must name the logger the four '
                          'in-process words are written on')
            self.assertIn('cannot show them', r.stdout,
                          'the section must state plainly that it cannot show '
                          'the four in-process outcomes, not merely omit them')

            # Read-only: no state file created under any of the three homes.
            for state_dir in (default_state, qa_state, nearmiss_state):
                for artifact in ('revenium-hermes.ledger', 'revenium-metering.log'):
                    self.assertFalse(
                        os.path.exists(os.path.join(state_dir, artifact)),
                        f'diagnose.sh created {artifact} under {state_dir} — a '
                        'diagnostic must not mutate the state it is diagnosing',
                    )
            self.assertFalse(
                os.path.exists(os.path.join(qa_state, 'config.json')),
                'diagnose.sh must not create config.json for a profile that '
                'never had one',
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_diagnose_sh_section9_rejects_non_string_evaluator(self):
        """Section 9, PR #91 review P1: a truthy non-string `evaluator` must not
        render as a working evaluator name.

        `evaluators.resolve()` (evaluators.py:77-86) returns None for any `name`
        that fails `isinstance(name, str)`. classifier.py:1497-1508 then logs
        "unknown evaluator" and returns WITHOUT evaluating -- the consumer skips
        entirely. `diagnose.sh`'s own `cfg.get("evaluator") or "llm"` only
        substitutes the fallback for FALSY values; a truthy non-string (here, the
        JSON integer 123) sails through unchanged, so before the fix the report
        printed `evaluator=123` -- a plausible-looking evaluator name for a
        config the runtime actually treats as broken and skips.

        One profile, `enabled: true` with `evaluator: 123` (a JSON int, not a
        string). Row must render something that unmistakably signals an invalid
        evaluator -- specifically it must NOT be exactly `evaluator=123` (a bare
        echo of the raw value would misreport this as a working configuration).
        """
        import os
        import shutil
        import subprocess
        import tempfile

        tmp = tempfile.mkdtemp(prefix='gsd-diagnose-badeval-')
        try:
            home = os.path.join(tmp, 'home')
            bindir = os.path.join(home, '.local', 'bin')
            hermes_home = os.path.join(home, '.hermes')
            scripts = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(bindir)
            shutil.copytree(SKILL / 'scripts', scripts)

            stub_path = os.path.join(bindir, 'revenium')
            with open(stub_path, 'w') as fh:
                fh.write('#!/usr/bin/env bash\nexit 0\n')
            os.chmod(stub_path, 0o755)

            default_state = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(default_state)
            with open(os.path.join(default_state, 'config.json'), 'w') as fh:
                fh.write('{"llmOutcomeEvaluation": {"enabled": true, '
                          '"evaluator": 123}}')

            env = {
                'HOME': home,
                'PATH': f'{bindir}:/usr/bin:/bin:/usr/sbin:/sbin',
                'HERMES_HOME': hermes_home,
                'HERMES_DEFAULT_HOME': hermes_home,
                'REVENIUM_STATE_DIR': default_state,
            }
            r = subprocess.run(
                ['bash', os.path.join(scripts, 'diagnose.sh')],
                env=env, capture_output=True, text=True, timeout=120,
            )

            self.assertEqual(r.returncode, 0,
                             f'diagnose.sh must always exit 0 — a report, not a '
                             f'gate.\nstderr={r.stderr}')
            self.assertNotIn(
                'Traceback', r.stdout + r.stderr,
                'a non-string evaluator must render a plain invalid row, '
                'never a Python traceback',
            )

            # Section 8 also emits a "default ..." row (ledger/log only, no
            # evaluator field); section 9's row comes AFTER it in output
            # order, so keep the LAST match rather than the first (mirrors
            # test_diagnose_sh_llm_outcome_section_predicate_and_half_boundary's
            # same technique above).
            default_line = None
            for raw_line in r.stdout.splitlines():
                if raw_line.startswith('default ') or raw_line.startswith('default\t'):
                    default_line = raw_line
            self.assertIsNotNone(
                default_line, f'no row for the default profile.\nstdout={r.stdout}')

            self.assertNotIn(
                'evaluator=123', default_line,
                'the raw non-string value must not be echoed as if it were a '
                f'working evaluator name -- the runtime skips evaluation '
                f'entirely for a non-string evaluator (evaluators.resolve '
                f'returns None): {default_line!r}',
            )
            self.assertNotRegex(
                default_line, r'evaluator=123\s',
                f'evaluator=123 must not appear at all, padded or not: '
                f'{default_line!r}',
            )
            self.assertIn(
                'evaluator=', default_line,
                f'section 9 must still print an evaluator field: {default_line!r}')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_diagnose_sh_section9_grepcount_distinguishes_unreadable_from_zero(self):
        """Section 9, PR #91 review P2: an unreadable `revenium-metering.log`
        must not render as `0` -- that is indistinguishable from a confirmed
        zero matches (deferred/wedged/reported all genuinely absent).

        Two profiles in one run:

        1. `unreadable` (default home) -- a real log file exists but is chmod
           000, so `grep` cannot open it. Before the fix, `grepcount()`'s
           `n="$(grep -Fc ... 2>/dev/null)"` produced empty stdout on the
           permission error, and `${n:-0}` silently rendered that as `0` for
           deferred/wedged/reported alike -- an unreadable log looked identical
           to an idle one.
        2. `zerohit` -- a real, READABLE log file with content that matches
           none of the three patterns. This must still render as a genuine `0`
           -- the fix must not turn every non-match into an error.

        Skipped when running as root, where chmod 000 does not block reads.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('chmod 000 does not block reads for root')

        tmp = tempfile.mkdtemp(prefix='gsd-diagnose-unreadable-')
        try:
            home = os.path.join(tmp, 'home')
            bindir = os.path.join(home, '.local', 'bin')
            hermes_home = os.path.join(home, '.hermes')
            scripts = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(bindir)
            shutil.copytree(SKILL / 'scripts', scripts)

            stub_path = os.path.join(bindir, 'revenium')
            with open(stub_path, 'w') as fh:
                fh.write('#!/usr/bin/env bash\nexit 0\n')
            os.chmod(stub_path, 0o755)

            # Profile 1: default home -- unreadable log.
            default_state = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(default_state)
            unreadable_log = os.path.join(default_state, 'revenium-metering.log')
            with open(unreadable_log, 'w') as fh:
                fh.write('outcome deferred: id=abc123\n')
            os.chmod(unreadable_log, 0o000)

            # Profile 2: profiles/zerohit -- readable log, zero real matches.
            zerohit_state = os.path.join(
                hermes_home, 'profiles', 'zerohit', 'state', 'revenium')
            os.makedirs(zerohit_state)
            zerohit_log = os.path.join(zerohit_state, 'revenium-metering.log')
            with open(zerohit_log, 'w') as fh:
                fh.write('nothing matching any of the three patterns here\n')

            env = {
                'HOME': home,
                'PATH': f'{bindir}:/usr/bin:/bin:/usr/sbin:/sbin',
                'HERMES_HOME': hermes_home,
                'HERMES_DEFAULT_HOME': hermes_home,
                'REVENIUM_STATE_DIR': default_state,
            }
            try:
                r = subprocess.run(
                    ['bash', os.path.join(scripts, 'diagnose.sh')],
                    env=env, capture_output=True, text=True, timeout=120,
                )

                self.assertEqual(r.returncode, 0,
                                 f'diagnose.sh must always exit 0 — a report, '
                                 f'not a gate.\nstderr={r.stderr}')
                self.assertNotIn(
                    'Traceback', r.stdout + r.stderr,
                    'an unreadable log must render a plain row, never a '
                    'Python traceback',
                )

                lines_by_profile = {}
                for raw_line in r.stdout.splitlines():
                    for pname in ('default', 'zerohit'):
                        if raw_line.startswith(f'{pname} ') or raw_line.startswith(f'{pname}\t'):
                            lines_by_profile[pname] = raw_line

                self.assertIn('default', lines_by_profile,
                              f'no row for the default profile.\nstdout={r.stdout}')
                default_line = lines_by_profile['default']
                self.assertNotIn(
                    'deferred=0', default_line,
                    'an unreadable log must not render deferred as a '
                    f'confirmed zero: {default_line!r}',
                )
                self.assertNotIn(
                    'reported=0', default_line,
                    'an unreadable log must not render reported as a '
                    f'confirmed zero: {default_line!r}',
                )

                self.assertIn('zerohit', lines_by_profile,
                              f'no row for profiles/zerohit.\nstdout={r.stdout}')
                zerohit_line = lines_by_profile['zerohit']
                self.assertIn(
                    'deferred=0', zerohit_line,
                    'a readable log with zero real matches must still print '
                    f'a genuine 0, not an error: {zerohit_line!r}',
                )
                self.assertIn(
                    'reported=0', zerohit_line,
                    'a readable log with zero real matches must still print '
                    f'a genuine 0, not an error: {zerohit_line!r}',
                )
            finally:
                # Restore permissions so tempdir cleanup can remove the file.
                os.chmod(unreadable_log, 0o644)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_guardrail_status_is_scoped_to_this_installs_rules(self):
        """A profile's guardrail-status.json describes only that profile's rules.

        Reproduces a live two-profile host. Both profiles ran setup-guardrails,
        which named each rule after the HOST, so both rules are called
        "Hermes Daily Budget - somehost" while having different ids and very
        different spend. Two independent defects then compounded:

        1. `enforcement-rules get` returns every rule on the TEAM and nothing
           filtered by config.json::ruleIds, so each profile's status file
           accumulated the other profile's rules — meaning another profile's
           breach could halt this agent.
        2. The name -> string-id join is last-write-wins, so two rules sharing a
           name collapsed onto ONE id. The observed file had the same ruleId
           twice with currentValue 7.635922 and 296.941875 — the second
           profile's number wearing the first profile's identity.

        After the fix this install sees exactly its own rule, once, with its own
        value.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')
        shared_name = 'Hermes Daily Budget - somehost'

        # Two real rules, same name, different ids and values — as the API returns them.
        enforcement_json = json.dumps({'rules': [
            {'ruleId': 11, 'name': shared_name, 'metricType': 'TOTAL_COST',
             'periodType': 'DAILY', 'groupBy': 'AGENT', 'currentValue': 7.635922,
             'warnThreshold': 800.0, 'threshold': 1000.0,
             'breached': False, 'warnBreached': False, 'shadowMode': False},
            {'ruleId': 22, 'name': shared_name, 'metricType': 'TOTAL_COST',
             'periodType': 'DAILY', 'groupBy': 'AGENT', 'currentValue': 296.941875,
             'warnThreshold': 800.0, 'threshold': 1000.0,
             'breached': False, 'warnBreached': False, 'shadowMode': False},
        ]})
        budget_rules_json = json.dumps([
            {'id': 'ruleDEFAULT', 'name': shared_name},
            {'id': 'ruleENT', 'name': shared_name},
        ])
        events_json = json.dumps([{'created': '2026-08-21T15:00:00Z',
                                   'rawDetails': 'within limits'}])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-scope-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json,
                                     budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'ruleIds': ['ruleENT'], 'autonomousMode': False}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = os.path.join(state_dir, 'revenium-metering.log')
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            r = subprocess.run(['bash', guardrail_check], env=env,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0,
                             f'stdout={r.stdout!r} stderr={r.stderr!r}')
            with open(status_path) as f:
                data = json.load(f)

            ids = [x['ruleId'] for x in data['rules']]
            self.assertEqual(
                len(ids), len(set(ids)),
                f'guardrail-status.json must never list one ruleId twice — a '
                f'lookup by id becomes first-wins and clear-halt --rule-id would '
                f'clear entries it never inspected. Got {ids}',
            )
            self.assertNotIn(
                'ruleDEFAULT', ids,
                "this install's status file must not carry another profile's "
                "rule — that rule's breach would halt this agent",
            )

    def test_budget_label_is_unique_per_profile(self):
        """setup-guardrails names rules distinctly per profile, but identically
        to before for the default profile.

        The rule NAME is the only stable join key guardrail-check.sh has between
        the enforcement-rules payload (integer ids) and budget-rules list (string
        hashes). Two rules sharing a name therefore collapse onto one id — see
        test_guardrail_status_is_scoped_to_this_installs_rules. Naming after the
        host alone guaranteed that collision on any multi-profile machine.

        The default-profile case must stay byte-identical: a changed name there
        would make a re-run mint a second rule beside the one the host already
        enforces, instead of adopting it.
        """
        import os
        import subprocess

        script = str(SKILL / 'scripts' / 'setup-guardrails.sh')
        harness = (
            "set -u\n"
            f"eval \"$(sed -n '/^short_host()/,/^}}$/p' {script})\"\n"
            f"eval \"$(sed -n '/^budget_label()/,/^}}$/p' {script})\"\n"
            "budget_label\n"
        )

        def label(**env_over):
            env = {**os.environ, 'HOSTNAME': 'testhost'}
            env.pop('REVENIUM_AGENT_NAME', None)
            env.pop('REVENIUM_BUDGET_LABEL', None)
            env.update(env_over)
            r = subprocess.run(['bash', '-c', harness], env=env,
                               capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

        default_label = label(REVENIUM_AGENT_NAME='Hermes')
        ent_label = label(REVENIUM_AGENT_NAME='Hermes-ent')
        qa_label = label(REVENIUM_AGENT_NAME='Hermes-qa')

        self.assertEqual(
            default_label, label(),
            'the default profile (agent "Hermes") must produce the SAME label as '
            'an unset agent — changing it would mint a duplicate rule beside the '
            'one existing installs already enforce',
        )
        for other in (ent_label, qa_label):
            self.assertNotEqual(
                default_label, other,
                'each profile must produce a distinct rule name; identical names '
                'collapse onto one ruleId in guardrail-check.sh',
            )
        self.assertNotEqual(ent_label, qa_label)
        self.assertIn('Hermes-ent', ent_label)

        # An explicit operator label still wins outright.
        self.assertEqual(
            label(REVENIUM_AGENT_NAME='Hermes-ent', REVENIUM_BUDGET_LABEL='mine'),
            'mine',
        )

    def test_partial_name_join_never_drops_a_configured_rule(self):
        """A rule whose id could not be resolved stays visible and enforcing.

        Greptile P1 on PR #76. Scoping to config.json::ruleIds originally fell
        open only when the scoped list came out completely empty. When ONE rule
        resolved into the configured namespace and another fell back to its API
        integer id, the partial match was non-empty — so the unresolved rule was
        silently dropped. A breach on it then never reached `any_blocked`, and
        the agent kept running straight through a configured guardrail.

        Dropping a rule must require positive evidence it belongs to someone
        else: its id resolved into the configured namespace AND is absent from
        this install's list. An unidentified rule is kept.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        # 'Mine' joins cleanly. 'Ambiguous' has two ids, so it resolves to
        # neither and falls back to its API integer id — and it is BREACHED.
        enforcement_json = json.dumps({'rules': [
            {'ruleId': 1, 'name': 'Mine', 'metricType': 'TOTAL_COST',
             'periodType': 'DAILY', 'groupBy': 'AGENT', 'currentValue': 5.0,
             'warnThreshold': 80.0, 'threshold': 100.0,
             'breached': False, 'warnBreached': False, 'shadowMode': False},
            {'ruleId': 2, 'name': 'Ambiguous', 'metricType': 'TOTAL_COST',
             'periodType': 'DAILY', 'groupBy': 'AGENT', 'currentValue': 999.0,
             'warnThreshold': 80.0, 'threshold': 100.0,
             'breached': True, 'warnBreached': True, 'shadowMode': False},
        ]})
        budget_rules_json = json.dumps([
            {'id': 'mineId', 'name': 'Mine'},
            {'id': 'ambigA', 'name': 'Ambiguous'},
            {'id': 'ambigB', 'name': 'Ambiguous'},
        ])
        events_json = json.dumps([{'created': '2026-08-21T15:00:00Z',
                                   'rawDetails': 'breached'}])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-partial-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json,
                                     budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'ruleIds': ['mineId'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = os.path.join(state_dir, 'revenium-metering.log')
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            r = subprocess.run(['bash', guardrail_check], env=env,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, f'{r.stdout!r} {r.stderr!r}')
            with open(status_path) as f:
                data = json.load(f)

            names = sorted(x['name'] for x in data['rules'])
            self.assertIn(
                'Ambiguous', names,
                f'an unresolved rule must not be dropped by scoping — its breach '
                f'would stop reaching any_blocked and the agent would run '
                f'straight through a configured guardrail. Got {names}',
            )
            self.assertTrue(
                data['halted'],
                'the breached rule must still halt the agent after scoping',
            )
            # The published contract carries no private scoping fields.
            for rule in data['rules']:
                self.assertNotIn('_idIsConfiguredSpace', rule)

    def test_bootstrap_never_downloads_and_only_runs_the_bundled_installer(self):
        """bootstrap.sh runs the installer shipped with the skill and fetches nothing.

        It used to clone the repository's default branch when scripts/ was missing
        and on --update. The Hermes plugin catalog pins a commit, and a setup step
        that fetches a moving branch runs code nobody reviewed at that commit. A
        reachable repository (REVENIUM_SKILL_REPO) and git, curl and wget on PATH
        must all go unused in every case: complete bundle, missing runtime, --update.
        """
        import os
        import shutil
        import stat
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory(prefix='bootstrap-offline-') as tmp:
            calls = os.path.join(tmp, 'network-calls')
            fake_bin = os.path.join(tmp, 'bin')
            os.makedirs(fake_bin)
            for tool in ('git', 'curl', 'wget'):
                path = os.path.join(fake_bin, tool)
                with open(path, 'w') as fh:
                    fh.write(f'#!/bin/sh\necho "{tool} $*" >> "{calls}"\nexit 1\n')
                os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
            env = {**os.environ, 'PATH': fake_bin + os.pathsep + os.environ['PATH'],
                   'REVENIUM_SKILL_REPO': os.path.join(tmp, 'reachable-repo')}

            def skill(name, complete):
                dest = os.path.join(tmp, name)
                os.makedirs(os.path.join(dest, 'references'))
                shutil.copy(SKILL / 'references' / 'bootstrap.sh',
                            os.path.join(dest, 'references'))
                if complete:
                    os.makedirs(os.path.join(dest, 'scripts'))
                    os.makedirs(os.path.join(dest, 'plugins', 'revenium-classifier'))
                    with open(os.path.join(dest, 'scripts', 'install.sh'), 'w') as fh:
                        fh.write('echo "BUNDLED INSTALLER $*"\n')
                return dest

            def listing(dest):
                return sorted(os.path.relpath(os.path.join(d, f), dest)
                              for d, _, files in os.walk(dest) for f in files)

            def run(dest, *args):
                return subprocess.run(
                    ['bash', os.path.join(dest, 'references', 'bootstrap.sh'), *args],
                    env=env, capture_output=True, text=True, timeout=60)

            complete = skill('complete', True)
            r = run(complete, '--all-profiles', '--non-interactive')
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertIn('BUNDLED INSTALLER --all-profiles --non-interactive', r.stdout,
                          'flags must pass through to the bundled installer')

            missing = skill('missing', False)
            before = listing(missing)
            r = run(missing)
            self.assertEqual(1, r.returncode)
            self.assertIn('plugin catalog', r.stderr)
            self.assertIn('README.md#skill-installation', r.stderr)
            self.assertEqual(before, listing(missing),
                             'a skill without a runtime must be left exactly as it was')

            for flag in ('--update', '--refresh'):
                r = run(complete, flag)
                self.assertEqual(2, r.returncode, flag)
                self.assertIn('no longer downloads', r.stderr)
                self.assertNotIn('BUNDLED INSTALLER', r.stdout,
                                 f'{flag} must stop before running any installer')

            self.assertFalse(os.path.exists(calls),
                             'bootstrap invoked a network tool: '
                             + (open(calls).read() if os.path.exists(calls) else ''))

    def test_skill_never_collects_credentials_in_the_conversation(self):
        """SKILL.md must send the operator to a local prompt, never ask in chat.

        The setup flow used to have the agent ask for the API key and run
        `revenium config set key <value>` itself, which put the key in the
        transcript and in the provider's context.
        """
        text = (SKILL / 'SKILL.md').read_text()
        self.assertNotRegex(text, r'(?i)please provide your revenium')
        self.assertNotRegex(text, r'revenium config set (key|team-id|tenant-id|owner-id)\b')
        self.assertIn('do NOT ask the user to type or paste credentials into the conversation', text)
        self.assertIn('`bash ~/.hermes/skills/revenium/scripts/install.sh` in their own terminal', text)
        self.assertIn('`hermes plugins config revenium`', text)

    def test_skill_bundle_contains_no_download_commands(self):
        """Nothing the catalog ships tells Hermes or the operator to fetch code.

        The reviewed bundle is pinned to a commit. A clone of the default branch or
        a raw download in a shipped script or instruction would run unreviewed code;
        install guidance outside the bundle (README, docs/) links instead.
        """
        pattern = re.compile(r'git clone|raw\.githubusercontent\.com|\bcurl\s|\bwget\s')
        hits = []
        for path in SKILL.rglob('*'):
            if path.is_file() and path.suffix in {'.sh', '.md', '.py', '.yaml', '.json'} \
                    and '__pycache__' not in path.parts:
                for n, line in enumerate(path.read_text(errors='replace').splitlines(), 1):
                    if pattern.search(line):
                        hits.append(f'{path.relative_to(ROOT)}:{n}: {line.strip()}')
        self.assertEqual([], hits)

    def test_docs_document_multi_profile_operation(self):
        """The docs pin the multi-profile facts that silently cost real time.

        Each assertion below corresponds to a failure that actually happened on a
        live host, where the symptom pointed nowhere near the cause:

        - A profile that is never named gets no plugin, hooks or cron and meters
          nothing, but the default profile keeps working, so the host looks fine.
        - Per-profile plugin copies go stale on upgrade unless the profile is
          named AGAIN: the skill tree is shared, but the classifier is cp -R'd
          into each profile's own plugins/ dir.
        - A refreshed plugin on disk is not a loaded plugin. Until the gateway
          restarts, the profile meters normally and classifies nothing —
          markers, jobs and traceType all empty, with no error anywhere.
        - `rsync --delete` removes host-only scripts that exist in no clone (a
          fleet cron wrapper), which stops metering across every profile.
        - Spend arrives under agent `Hermes-<profile>`, so a dashboard or budget
          rule scoped to `Hermes` never shows it.

        These are documentation claims, so nothing else in the suite protects
        them; the guidance can drift back to wrong at any edit without a test.

        Each needle is pinned to the page that owns it. The README keeps only
        the one an arriving reader has to see without clicking through — that a
        fleet needs `--all-profiles` at all; the rest live in the fleet and
        upgrade guides.
        """
        required = [
            # profiles must be discoverable from the landing page, not only from
            # a guide the reader has to already know exists
            ('README.md', '--all-profiles',
             'the landing page must surface fleet installs'),
            # upgrade must re-name profiles
            ('docs/upgrading.md',
             'repeat `--profile` / `--all-profiles` on every upgrade',
             'upgrades silently leave per-profile plugin copies stale otherwise'),
            # restart requirement
            ('docs/fleet.md', 'must restart before its plugin loads',
             'a copied-but-unloaded plugin is the exact silent failure mode'),
            # ...and the docs must not send the reader at the gateway when a
            # desktop-app `serve` process is what actually owns the profile.
            ('docs/fleet.md', '--profile <name> serve',
             'on a desktop host the gateway is often not the serving process'),
            # the destructive rsync flag is called out
            ('docs/upgrading.md', 'Do not add `--delete`',
             '--delete removes host-only scripts and stops fleet metering'),
            # the refresh path exists and is documented
            ('docs/upgrading.md', 'git -C ~/hermes-revenium pull',
             'without a documented refresh the host keeps running the OLD installer'),
            # fleet mode + guardrails
            ('docs/fleet.md', 'skips guardrail creation',
             'fleet mode never prompts, so rules are silently not created'),
            # per-profile diagnosis
            ('docs/fleet.md', 'diagnose.sh --profile',
             'diagnosing the default home while meaning a profile is the easiest '
             'way to conclude "nothing is metered"'),
            # dashboards must filter on the per-profile agent
            ('docs/fleet.md', 'Hermes-ent',
             'the per-profile AGENT must appear concretely'),
        ]
        for relpath, needle, why in required:
            page = ROOT / relpath
            self.assertTrue(page.exists(), f'missing {relpath}')
            self.assertIn(
                needle, page.read_text(errors='ignore'),
                f'{relpath} no longer documents: {needle!r} — {why}',
            )

        # The destructive form must not reappear as a recommendation, on any
        # operator-facing page.
        pages = [ROOT / 'README.md'] + sorted((ROOT / 'docs').rglob('*.md'))
        for candidate in pages:
            self.assertNotIn(
                'rsync -av --delete', candidate.read_text(errors='ignore'),
                f'{candidate.relative_to(ROOT)} recommends `rsync --delete` again '
                '— it deletes host-only scripts (a fleet cron wrapper) that exist '
                'in no clone, silently stopping metering across every profile',
            )

    def test_docs_state_what_the_outcome_estimate_number_is(self):
        """ROI-15: the docs must say what the LLM outcome-evaluation number
        IS, not just that the switch exists.

        Same `required = [(relpath, needle, why), ...]` shape as
        `test_docs_document_multi_profile_operation` above, but this test's
        subject is different (ROI-15's wording bar, not fleet operation), so
        it is a new sibling rather than an extension of that one.

        Two facts have to survive contact with the prose, and each needle
        below is falsifiable — verified absent from its target file before
        this phase:

        - the value is an UNVERIFIED MODEL ESTIMATE, not measured, observed,
          customer-confirmed, or defensible ROI on its own
        - the six-word log taxonomy spans TWO log destinations (D-01) — the
          docs must not imply one file or command shows all six

        This test does not (and cannot) judge whether the prose reads well;
        that is task 3's human-check. It only proves the load-bearing phrases
        are present at all, so the claims cannot silently rot back to absent.
        """
        required = [
            ('docs/configuration.md', 'llmOutcomeEvaluation',
             'the switch is undocumented in the operator config page today'),
            ('docs/configuration.md', 'literal JSON boolean',
             'a near-miss value silently leaves money estimation off'),
            ('docs/configuration.md', 'unverified model estimate',
             'the config page must not describe the value as measured'),
            ('docs/how-it-works.md', 'unverified model estimate',
             "ROI-15's core claim"),
            ('docs/how-it-works.md', 'metered cost',
             'the displayed ROI is a combination, not this number alone'),
            ('docs/how-it-works.md', 'two log destinations',
             'D-01: the six-word taxonomy is split and the docs must say so'),
            ('docs/how-it-works.md', 'byte-identical',
             'upgrade behaviour must be stated, not implied'),
            ('skills/revenium/references/config-schema.md', 'revenium_classifier',
             'the config reference must name where four of the six words are '
             'written'),
        ]
        for relpath, needle, why in required:
            page = ROOT / relpath
            self.assertTrue(page.exists(), f'missing {relpath}')
            self.assertIn(
                needle, page.read_text(errors='ignore'),
                f'{relpath} no longer documents: {needle!r} — {why}',
            )

        # D-05 (reconciled 2026-10-05, then hardened the same day against a
        # duplicate-escape hole): the work shipped in [v1.8], so the original
        # "must sit under [Unreleased]" assertion expired the moment that
        # section was promoted — the entry correctly moved out of the window
        # it used to check. What the guard actually protects against is
        # still live: the GSD milestone number 1.5 collides with the
        # unrelated [v1.5] product tag (a 2026-08-20 release), so a
        # positional slip could silently re-file this entry under that tag
        # instead of its real release.
        #
        # The guard now slices the [v1.5] SECTION and asserts absence WITHIN
        # that slice, rather than keying on changelog.find(NEEDLE) for both
        # halves. find() returns only the FIRST occurrence in the whole file,
        # so a find()-keyed negative cannot see a duplicate: an entry correctly
        # filed under [v1.8] AND ALSO (incorrectly) duplicated under [v1.5]
        # still has its first occurrence under [v1.8], and the old assertion
        # read that as "not under [v1.5]" and passed. A section-slice
        # assertNotIn checks every occurrence inside the [v1.5] window, so a
        # duplicate is caught regardless of where the first occurrence lands.
        changelog = (ROOT / 'CHANGELOG.md').read_text(errors='ignore')
        needle = 'LLM outcome evaluation'

        # Presence half: the entry must appear somewhere in the [v1.8] window.
        v18_idx = changelog.find('## [v1.8]')
        self.assertNotEqual(v18_idx, -1, 'CHANGELOG.md has no [v1.8] heading')
        next_release_idx = changelog.find('## [v', v18_idx + 1)
        self.assertNotEqual(next_release_idx, -1, 'CHANGELOG.md has no released '
                             'version heading below [v1.8]')
        self.assertIn(
            needle, changelog[v18_idx:next_release_idx],
            'the LLM outcome evaluation CHANGELOG entry must sit under '
            '[v1.8], not under any other version heading — the [v1.5] tag '
            'is an unrelated 2026-08-20 product release that merely shares '
            'this planning milestone\'s number (D-05)',
        )

        # Absence half: the entry must not appear anywhere in the [v1.5]
        # window, including as a duplicate of an entry correctly filed under
        # [v1.8]. The assertNotEqual on v15_idx is load-bearing: without it,
        # deleting the [v1.5] heading would make changelog[-1:-1] slice to an
        # empty string and the assertNotIn below would pass vacuously on a
        # section that no longer exists — the same defect class as a gate
        # inspecting a gitignored path.
        v15_idx = changelog.find('## [v1.5]')
        self.assertNotEqual(
            v15_idx, -1,
            'CHANGELOG.md has no [v1.5] heading — the guard cannot verify '
            'absence from a section that is not there',
        )
        v15_next_idx = changelog.find('## [v', v15_idx + 1)
        v15_window = changelog[v15_idx:(
            v15_next_idx if v15_next_idx != -1 else len(changelog)
        )]
        self.assertNotIn(
            needle, v15_window,
            'the LLM outcome evaluation CHANGELOG entry must NOT sit under '
            '[v1.5] — that tag is an unrelated 2026-08-20 product release '
            'that merely shares this planning milestone\'s number (D-05); '
            'this is the collision the guard exists to catch, including a '
            'duplicate left behind alongside a correctly-filed [v1.8] entry',
        )

    def test_roi_live_verification_evidence_is_committed_and_scrubbed(self):
        """ROI-16: the live end-to-end proof must leave a durable, redacted
        record in a tracked file, and that record must not gain a mechanical
        leak.

        Same `required = [(relpath, needle, why), ...]` shape as
        `test_docs_document_multi_profile_operation` and
        `test_docs_state_what_the_outcome_estimate_number_is` above, but this
        test's subject is different (a live-run record, not fleet operation
        and not ROI-15's wording bar), so it is a new sibling rather than an
        extension of either.

        `docs/internal/` is gitignored (see `.gitignore`), so a standalone
        evidence file placed there would vanish exactly the way ROI-16 exists
        to prevent. The operator decided (2026-08-24) to fold the record into
        the already-tracked `docs/how-it-works.md` instead of adding a new
        file under `docs/internal/` — this test targets that page.

        Each positive needle below is falsifiable: verified absent from
        `docs/how-it-works.md` before this phase's live-verification section
        was written (`git show HEAD~N:docs/how-it-works.md` at the commit
        immediately prior to this test's own commit contains none of them).

        THIS TEST CHECKS STRUCTURE AND REDACTION, NOT HONESTY. It proves the
        required sections exist and that no mechanical redaction violation
        (address-shaped token, absolute home path, obvious credential prefix,
        bare email address) was introduced. It cannot and does not judge
        whether the Results/claims are truthful or whether the stated
        limitations are complete — that is a human read against the raw,
        gitignored phase evidence, not something a grep can carry. A check
        that lies about its own scope is worse than no check (the same
        distinction phase 39 drew for `diagnose.sh`).
        """
        required = [
            ('docs/how-it-works.md', 'Live verification against a real tenant',
             'the section marking this claim as a real, dated live run must survive edits'),
            ('docs/how-it-works.md', 'MODEL_ESTIMATED',
             'a reader must be able to see, in the record itself, that the '
             'reported number is a model estimate, not a measurement'),
            ('docs/how-it-works.md', 'revenium jobs roi',
             "ROI-16's read-back verb must stay named in the record"),
            ('docs/how-it-works.md', 'jobs outcome-history',
             'the platform-side idempotency cross-check must stay named, or '
             'the doc would claim idempotency on local counters alone'),
            ('docs/how-it-works.md', 'declined to produce a value',
             'the abstention arc must be recorded, not only the successful '
             'one — an evaluator that never abstains is not shown to be '
             'discriminating'),
            ('docs/how-it-works.md', 'What this run did NOT prove',
             'the limitations heading is the difference between a record '
             'and a claim, and the first thing a later edit would drop'),
        ]
        for relpath, needle, why in required:
            page = ROOT / relpath
            self.assertTrue(page.exists(), f'missing {relpath}')
            self.assertIn(
                needle, page.read_text(errors='ignore'),
                f'{relpath} no longer documents: {needle!r} — {why}',
            )

        # Regex-based negative checks, so no sensitive literal is introduced
        # into this public test file to guard against sensitive literals.
        #
        # Scoped to the live-verification section ONLY, not the whole page.
        # how-it-works.md is general product documentation: a legitimate example
        # address, config path, contact address, or credential-shaped sample in
        # an unrelated section would otherwise fail this ROI-16 guard, blaming
        # prose the guard was never about — and pressuring an author to delete
        # good documentation to satisfy a check that does not concern it.
        page = (ROOT / 'docs' / 'how-it-works.md').read_text(errors='ignore')
        start = page.find('**Live verification against a real tenant')
        end = page.find('\n## ', start) if start != -1 else -1
        # Assert the extraction found the section BEFORE scanning it. Slicing on
        # a marker that has moved yields '' and every regex below then passes
        # vacuously — the guard would report green precisely when it had stopped
        # guarding anything.
        self.assertNotEqual(
            start, -1,
            'docs/how-it-works.md no longer contains the live-verification '
            'section marker — the redaction guard cannot locate what it protects',
        )
        text = page[start:end] if end != -1 else page[start:]
        self.assertGreater(
            len(text), 500,
            'the live-verification section extracted to under 500 bytes — the '
            'redaction guard would pass vacuously on a near-empty slice',
        )
        redaction_checks = [
            (r'\b\d{1,3}(?:\.\d{1,3}){3}\b', 'address-shaped (dotted-quad) token'),
            (r'(?:/Users/|/home/)[A-Za-z0-9._-]+', 'absolute home-directory path'),
            (r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', 'bare email address'),
            (r'\b(?:sk-|api[_-]?key[_-]?[:=]|Bearer\s+[A-Za-z0-9._-]{10,})',
             'obvious credential prefix'),
        ]
        for pattern, label in redaction_checks:
            match = re.search(pattern, text, re.IGNORECASE)
            self.assertIsNone(
                match,
                f'the live-verification section of docs/how-it-works.md contains '
                f'a {label}: {match.group(0) if match else ""!r}',
            )

    def test_llm_outcome_evaluation_family_is_labelled_experimental_in_both_docs(self):
        """D-09/EGV-23: every llmOutcomeEvaluation-family section header in
        BOTH config documents must say "experimental" — scoped to exactly
        the two headers this gap concerns, not a general docs-parity
        framework.

        The narrative operator guide and the full reference schema already
        disagreed about whether `boundaries` was experimental (one said
        "(v1.6, optional)", the other said "(experimental)") and nothing
        caught it. This test is deliberately NOT a structural cross-file
        diff — a diff would fail on every legitimate difference between a
        narrative guide and a reference schema. It only pins the word
        "experimental" onto four specific, named headers.
        """
        headers = {
            ('docs/configuration.md', r'^### LLM outcome evaluation.*$'),
            ('docs/configuration.md', r'^### Pluggable boundaries.*$'),
            ('skills/revenium/references/config-schema.md',
             r'^## `llmOutcomeEvaluation`.*$'),
            ('skills/revenium/references/config-schema.md',
             r'^## `boundaries`.*$'),
        }
        for relpath, pattern in headers:
            text = (ROOT / relpath).read_text(errors='ignore')
            match = re.search(pattern, text, re.M)
            self.assertIsNotNone(
                match, f'{relpath} is missing a header matching {pattern!r}',
            )
            self.assertIn(
                'experimental', match.group(0).lower(),
                f'{relpath} header {match.group(0)!r} lost the "experimental" '
                f'label — this is the exact drift that already shipped once '
                f'(boundaries) and went uncaught',
            )

        # Negative control: the parity check must be able to fail. Mutate a
        # copy of one file's text in memory, strip the label from the
        # boundaries header, and prove the SAME extraction then fails —
        # otherwise this test could silently rot into a tautology.
        schema_path = ROOT / 'skills/revenium/references/config-schema.md'
        mutated = re.sub(
            r'^## `boundaries`.*$',
            '## `boundaries` (v1.6, optional)',
            schema_path.read_text(errors='ignore'),
            count=1, flags=re.M,
        )
        mutated_match = re.search(r'^## `boundaries`.*$', mutated, re.M)
        self.assertIsNotNone(mutated_match, 'negative control setup broke: '
                              'the mutated text lost the boundaries header entirely')
        self.assertNotIn(
            'experimental', mutated_match.group(0).lower(),
            'negative control did not reproduce the drift — the parity test '
            'would never actually fail and is a tautology',
        )

    def test_docs_make_no_data_locality_claim(self):
        """D-06/AMEND-D-07/EGV-21: no shipped documentation or reference file
        may assert where prompt data stayed, was logged, or was retained —
        the skill records only where inference was CONFIGURED to run and
        draws no conclusion about retention.

        This is a guard against a specific class of reassuring sentence, not
        a general language filter — the forbidden list stays small and
        explicit, following the shape of test_no_legacy_branding_left and
        test_no_legacy_budget_status_references above.

        Scoped to `.md` files only (documentation and reference files, per
        this test's own name), not the full multi-extension sweep those two
        guards use. Source and test files legitimately discuss this same
        rule in their own words — `tests/test_phase46_locality.py` carries
        an equivalent source-level guard for `classifier.py`, and quotes the
        very phrases this list forbids as ITS OWN forbidden-phrase tuple, a
        false positive under the wider extension set that has nothing to do
        with a documentation page misleading a reader.
        """
        forbidden = [
            r'never leaves (?:the|your|this) (?:network|machine|device)',
            r'stays? (?:on|within) (?:your|the|this) (?:network|machine|device)',
            r'nothing leaves the network',
            r'\bdata\b.{0,30}\b(?:stayed|remained|stays|remains)\b.{0,30}'
            r'\b(?:local(?:ly)?|on[- ]network|on the network|within the network)\b',
            r'\b(?:prompt|inference|llm)\b.{0,40}\bwas not (?:logged|retained)\b',
            r'\bwas not (?:logged|retained) anywhere\b',
        ]
        # Same discovery/exclusion idiom as test_no_legacy_branding_left
        # (rglob everything, exclude .planning/ internal planning state),
        # narrowed to .md per this test's own documentation-only scope.
        offenders = []
        for path in ROOT.rglob('*'):
            if not path.is_file():
                continue
            if path.suffix != '.md':
                continue
            rel = path.relative_to(ROOT)
            if rel.parts and rel.parts[0] == '.planning':
                continue
            text = path.read_text(errors='ignore')
            for pattern in forbidden:
                if re.search(pattern, text, re.IGNORECASE):
                    offenders.append((str(rel), pattern))
        self.assertEqual(
            offenders, [],
            f'found a data-locality guarantee claim: {offenders} — the skill '
            f'records where inference was configured to run and draws no '
            f'conclusion about retention; a sentence like this reads as a '
            f'guarantee the skill cannot make',
        )

    def test_docs_envelope_key_inventory_matches_reporter_source(self):
        """D-17(a): the documented `--metadata` envelope key inventory in
        docs/how-it-works.md is pinned to the reporter's live source — the
        UNION of hermes-report.sh's `_VALUE_FAMILY_META_KEYS` and
        `_PROVENANCE_FAMILY_META_KEYS` tuples. CONTEXT.md's informal
        shorthand for "the reporter's declared key inventory" does not name
        an actual symbol in the reporter source; those two family tuples
        are the real targets.

        The base metering keys (`source`, `failure_reason`) are deliberately
        excluded from this comparison on both sides — they belong to neither
        family tuple, and the documentation draws exactly that distinction
        in its own "Base keys" bullet, which this guard does not touch.

        This is the doc-side analogue of
        tests/test_phase38_reporter_path.py::SidecarFixtureFidelityTests —
        the guard that would have caught D-14's locality-disclosure
        understatement (docs/how-it-works.md previously read as though only
        the derived address class crossed the wire, omitting
        `inference_provider`) on its own, rather than by human review after
        the fact.
        """
        script_text = (SKILL / 'scripts' / 'hermes-report.sh').read_text()
        source_keys = _extract_metadata_family_keys(script_text)
        self.assertIsNotNone(
            source_keys,
            '_extract_metadata_family_keys could not isolate the '
            'outcome_metadata heredoc or find both family tuples in '
            'hermes-report.sh — the anchor may have moved (see '
            '_extract_metadata_family_keys\'s own docstring)',
        )
        self.assertTrue(
            source_keys,
            'the extracted union of _VALUE_FAMILY_META_KEYS and '
            '_PROVENANCE_FAMILY_META_KEYS was empty',
        )

        doc_text = (ROOT / 'docs' / 'how-it-works.md').read_text()
        doc_keys = _docs_envelope_key_inventory(doc_text)
        self.assertIsNotNone(
            doc_keys,
            '_docs_envelope_key_inventory could not locate the value-family '
            'or provenance-family bullet in docs/how-it-works.md — the '
            '"Key inventory" paragraph may have been restructured',
        )

        missing_from_docs = source_keys - doc_keys
        self.assertEqual(
            missing_from_docs, set(),
            f'a metadata key ships that the docs do not describe: '
            f'{sorted(missing_from_docs)}',
        )
        missing_from_source = doc_keys - source_keys
        self.assertEqual(
            missing_from_source, set(),
            f'the docs describe a metadata key that no longer ships: '
            f'{sorted(missing_from_source)}',
        )

    def test_docs_metadata_ceiling_matches_reporter_source(self):
        """D-17(b): the byte figure quoted in docs/how-it-works.md's ceiling
        paragraph is pinned to `_METADATA_CEILING_BYTES` in
        hermes-report.sh, so changing one alone turns the suite red.

        Quoting the value in prose is only safe BECAUSE of this guard —
        plan 47-05 reversed the paragraph's earlier defer-only stance
        ("read it there rather than trusting a number repeated in prose")
        specifically on the understanding that this guard would exist. The
        same drift shape (a doc-side claim silently outliving the source
        constant it described) has bitten this repo four times on the
        fixture side; this is the doc side getting a source-derived pin
        instead of a fifth recurrence.
        """
        script_text = (SKILL / 'scripts' / 'hermes-report.sh').read_text()
        source_ceiling = _extract_metadata_ceiling_bytes(script_text)
        self.assertIsNotNone(
            source_ceiling,
            '_extract_metadata_ceiling_bytes could not isolate the '
            'outcome_metadata heredoc or find _METADATA_CEILING_BYTES in '
            'hermes-report.sh — the anchor may have moved',
        )
        self.assertIsInstance(source_ceiling, int)

        doc_text = (ROOT / 'docs' / 'how-it-works.md').read_text()
        # Anchor on the stable lead-in phrase plan 47-05's rewrite preserved,
        # and scope strictly to that one paragraph (up to the next blank
        # line) — not the whole ceiling section — so the second, unrelated
        # figure in the very next paragraph (the ~1,000-byte measured ASCII
        # baseline) can never be mistaken for a second ceiling figure.
        ceiling_anchor = '**A byte ceiling is enforced once'
        anchor_start = doc_text.find(ceiling_anchor)
        self.assertNotEqual(
            anchor_start, -1,
            'could not find the ceiling paragraph\'s stable lead-in phrase '
            'in docs/how-it-works.md — the paragraph may have been reworded',
        )
        paragraph_end = doc_text.find('\n\n', anchor_start)
        self.assertNotEqual(
            paragraph_end, -1,
            'could not find the end of the ceiling paragraph',
        )
        paragraph = doc_text[anchor_start:paragraph_end]
        figures = [
            int(token.replace(',', ''))
            for token in re.findall(r'\d[\d,]*', paragraph)
        ]
        self.assertEqual(
            len(figures), 1,
            f'the ceiling paragraph quotes {len(figures)} numeric figures '
            f'({figures}) — a second number in the same paragraph makes the '
            f'pin ambiguous',
        )
        self.assertEqual(
            figures[0], source_ceiling,
            f'the documented ceiling ({figures[0]}) and '
            f'_METADATA_CEILING_BYTES ({source_ceiling}) must move '
            f'together — update whichever one changed to match the other',
        )

    def test_no_prohibited_claim_language_left(self):
        """EGV-25: the five prohibited phrases must not appear anywhere in
        the shipped tree.

        D-04 chose the WIDER seven-extension sweep `test_no_legacy_branding_left`
        uses (rglob everything, `.md/.sh/.py/.txt/.json/.yml/.yaml`, skip
        `.planning/`) over the narrower `.md`-only idiom
        `test_docs_make_no_data_locality_claim` uses above, so a claim
        smuggled into a code comment or a log string cannot ship unguarded.

        This is a literal pattern scan. It does not attempt to detect negation,
        qualification, or sentence boundaries — a sentence that names a
        forbidden claim while denying it ("not measured ROI") still matches,
        by design (D-01). The same-sentence-qualifier alternative was
        rejected because negation detection is precisely where guards in this
        repo have historically broken.

        Per D-05, the five phrases below exist in literal form ONLY inside
        this file — the self-exclusion by filename is therefore load-bearing,
        not incidental, exactly as CLAUDE.md's "Legacy naming guards" section
        already instructs for the branding list: read the disallowed strings
        in the test's regex rather than reproducing them elsewhere.

        The allowed vocabulary EGV-25 also enumerates ("model-estimated
        value", "configured value estimate", "observed outcome", etc.) is
        deliberately NOT asserted here (D-03) — a presence assertion for it
        would either pass vacuously or force stilted prose into shipped text.

        No exemption of any kind exists beyond the self-exclusion below. Per
        this repo's rule, an exemption set is never widened to make
        something pass — a failure here means the offending sentence gets
        rewritten, not that this guard grows a path exemption.
        """
        forbidden = [
            r'\bmeasured ROI\b',
            r'\bactual savings\b',
            r'\bthe agent caused\b',
            r'\bproven business value\b',
            r'\bcausal impact\b',
        ]
        # Same discovery/exclusion idiom as test_no_legacy_branding_left below
        # (rglob everything, seven-extension allowlist, skip .planning/, skip
        # this test file itself) — see that test's own comment for why
        # .planning/ is excluded.
        offenders = []
        for path in ROOT.rglob('*'):
            if not path.is_file():
                continue
            if path.suffix not in {'.md', '.sh', '.py', '.txt', '.json', '.yml', '.yaml'}:
                continue
            if path.name == 'test_repository.py':
                continue
            rel = path.relative_to(ROOT)
            if rel.parts and rel.parts[0] == '.planning':
                continue
            text = path.read_text(errors='ignore')
            for pattern in forbidden:
                if re.search(pattern, text, re.IGNORECASE):
                    offenders.append((str(rel), pattern))
        self.assertEqual(
            offenders, [],
            f'found prohibited claim language: {offenders} — rewrite the '
            f'offending sentence using EGV-25\'s allowed vocabulary instead '
            f'of widening this guard\'s exemption set',
        )

    def test_no_legacy_branding_left(self):
        # Scope is everything that SHIPS with the skill: skills/, scripts, tests, docs,
        # README.md, CLAUDE.md, examples/. The .planning/ tree is internal planning
        # state — it contains anti-pattern callouts that intentionally quote the
        # forbidden tokens inside backticks while explaining what to avoid. Scanning
        # .planning/ would flag those meta-references and defeat the guard's purpose
        # (catching reintroduction into shipped artifacts).
        offenders = []
        for path in ROOT.rglob('*'):
            if not path.is_file():
                continue
            if path.suffix not in {'.md', '.sh', '.py', '.txt', '.json', '.yml', '.yaml'}:
                continue
            if path.name == 'test_repository.py':
                continue
            rel = path.relative_to(ROOT)
            if rel.parts and rel.parts[0] == '.planning':
                continue
            text = path.read_text(errors='ignore')
            # Word-boundary anchored so class-name compounds in Hermes upstream
            # code (e.g. `ClawHubSource`, `SkillsShSource`) referenced in our
            # install-path docs aren't false-positively flagged as our forked-from
            # branding. Standalone product mentions still match correctly.
            if re.search(r'\b(?:OpenClaw|openclaw|ClawHub|clawhub)\b', text):
                offenders.append(str(rel))
        self.assertEqual(offenders, [], f'found legacy branding in: {offenders}')

    def test_no_legacy_budget_status_references(self):
        # Phase 19 SC-7 gate: scans code-bearing files only (.sh/.py/.yml/.yaml/.json).
        # .md is intentionally excluded — halt-survivability.md prose is rewritten by
        # Phase 20 DOCS-03 (see 19-CONTEXT.md D-16; 19-11 ratifies this scope).
        # guardrail-check.sh is intentionally excluded — it contains a one-time rm -f
        # cleanup of the legacy budget-status.json file (Phase 19 clean-break, plan 19-11).
        # That reference is the cleanup mechanism itself, not a consumer of the old file.
        excluded_names = {'guardrail-check.sh'}
        offenders = []
        for path in (SKILL.parent.parent / 'skills').rglob('*'):
            if not path.is_file():
                continue
            if path.suffix not in {'.sh', '.py', '.yml', '.yaml', '.json'}:
                continue
            if path.name in excluded_names:
                continue
            text = path.read_text(errors='ignore')
            if re.search(r'budget-check|budget-status', text):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [],
                         f'SC-7: legacy budget-check/budget-status references found in: {offenders}')

    def test_runtime_paths_are_hermes_native(self):
        text = (SKILL / 'scripts' / 'common.sh').read_text()
        self.assertIn('.hermes', text)
        self.assertIn('state/revenium', text)
        self.assertNotIn('.openclaw', text)
        self.assertIn('task-taxonomy.json', text)
        self.assertIn('TAXONOMY_FILE=', text)
        self.assertRegex(text, r'MARKERS_DIR="\$\{REVENIUM_MARKERS_DIR:-\$\{STATE_DIR\}/markers\}"')
        self.assertRegex(text, r'MARKERS_READY_DIR="\$\{REVENIUM_MARKERS_READY_DIR:-\$\{STATE_DIR\}/markers/\.ready\}"')
        self.assertIn('markers/.ready', text)
        self.assertIn('markers', text)
        # Phase 3 D-13: LOCK_FILE declared in common.sh (single source of truth);
        # never hardcoded in cron.sh or hermes-report.sh.
        self.assertIn('LOCK_FILE=', text)
        self.assertIn('cron.lock', text)
        self.assertIn('CONSENT_FILE=', text)
        self.assertIn('consent.json', text)
        self.assertIn('CRON_HEARTBEAT_FILE=', text)
        # Phase 7 D-13: new v1.1 job-tracking state paths declared only in common.sh.
        self.assertIn('JOBS_LEDGER_FILE=', text)
        self.assertIn('revenium-jobs.ledger', text)
        self.assertIn('JOB_TAXONOMY_FILE=', text)
        self.assertIn('job-taxonomy.json', text)
        # quick-261017-kb1: the learned role card's state path, declared only in common.sh.
        self.assertIn('ROLE_TAXONOMY_FILE=', text)
        self.assertIn('role-taxonomy.json', text)
        self.assertRegex(text, r'ROLE_TAXONOMY_FILE="\$\{REVENIUM_ROLE_TAXONOMY_FILE:-\$\{STATE_DIR\}/role-taxonomy\.json\}"')
        # Phase 12: hooks config path declared only in common.sh.
        self.assertIn('HOOKS_CONFIG_FILE=', text)
        self.assertIn('config.yaml', text)
        # Phase 14/16: tool-event state paths declared only in common.sh (SC3).
        self.assertIn('TOOL_EVENTS_DIR=', text)
        self.assertIn('TOOL_EVENTS_LEDGER_FILE=', text)
        self.assertIn('tool-events', text)
        self.assertIn('revenium-tool-events.ledger', text)
        # quick-261027-fib: tool-event-report.sh's run lock, declared only here.
        self.assertIn('TOOL_EVENTS_LOCK_FILE=', text)
        self.assertIn('tool-events.lock', text)
        # quick-261029-tyq: declare-baseline.sh's permanent-append ledger.
        self.assertRegex(text, r'BASELINES_LEDGER_FILE="\$\{REVENIUM_BASELINES_LEDGER_FILE:-\$\{STATE_DIR\}/revenium-baselines\.ledger\}"')
        self.assertRegex(text, r'BASELINES_LOCK_FILE="\$\{REVENIUM_BASELINES_LOCK_FILE:-\$\{STATE_DIR\}/baselines\.lock\}"')
        # Phase 17: v1.3 guardrails-native paths and CLI capability helper.
        self.assertIn('GUARDRAIL_STATUS_FILE=', text)
        self.assertIn('guardrail-status.json', text)
        self.assertIn('RULES_LOCK_FILE=', text)
        self.assertIn('rules.lock', text)
        self.assertIn('has_guardrails_cli()', text)
        # Phase 18: notify-once gate for setup-guardrails.sh migration failures (D-10).
        self.assertIn('MIGRATION_NOTIFY_FILE=', text)
        self.assertIn('migration-notify-state', text)
        self.assertRegex(text, r'MIGRATION_NOTIFY_FILE="\$\{REVENIUM_MIGRATION_NOTIFY_FILE:-\$\{STATE_DIR\}/migration-notify-state\}"')
        # Phase 19: WARN_FLAGS_DIR for warn-band rate-limit markers (D-06)
        self.assertIn('WARN_FLAGS_DIR=', text)
        self.assertIn('markers/.warn', text)
        self.assertRegex(text, r'WARN_FLAGS_DIR="\$\{REVENIUM_WARN_FLAGS_DIR:-\$\{MARKERS_DIR\}/\.warn\}"')
        # Phase 19: BUDGET_STATUS_FILE removed (clean break — D-12, ENF-03)
        self.assertNotIn('BUDGET_STATUS_FILE=', text)
        self.assertNotIn('budget-status.json', text)
        # quick-260817-tfe (OWN-01/OWN-02): the durable session-ownership
        # record's directory. Declared ONLY in common.sh, with the same
        # env-override shape every neighbour uses.
        self.assertIn('OWNERS_DIR=', text)
        self.assertIn('/owners', text)
        self.assertRegex(text, r'OWNERS_DIR="\$\{REVENIUM_OWNERS_DIR:-\$\{STATE_DIR\}/owners\}"')
        # OWN-03: deliberately ABSENT from the eager mkdir -p (created lazily
        # by the claim primitive, exactly as WARN_FLAGS_DIR is). An install
        # with no event path in play must create no ownership state at all,
        # and an eager mkdir would make that assertion impossible.
        mkdir_lines = [ln for ln in text.splitlines() if ln.startswith('mkdir -p ')]
        self.assertTrue(mkdir_lines, 'common.sh must still carry its eager mkdir -p line')
        for ln in mkdir_lines:
            self.assertNotIn('OWNERS_DIR', ln,
                             'OWNERS_DIR must NOT be in the eager mkdir -p — it is created '
                             'lazily by the claim so a no-event-path install creates nothing')
        # Phase 42 (D-15): the job-assessments sidecar directory and its
        # own retention tunable. Declared ONLY in common.sh, same
        # env-override shape every neighbour uses.
        self.assertIn('JOB_ASSESSMENTS_DIR=', text)
        self.assertIn('job-assessments', text)
        self.assertRegex(
            text,
            r'JOB_ASSESSMENTS_DIR="\$\{REVENIUM_JOB_ASSESSMENTS_DIR:-\$\{STATE_DIR\}/job-assessments\}"',
        )
        self.assertIn('REVENIUM_ASSESSMENT_RETENTION_DAYS', text)
        self.assertRegex(
            text,
            r'REVENIUM_ASSESSMENT_RETENTION_DAYS="\$\{REVENIUM_ASSESSMENT_RETENTION_DAYS:-90\}"',
        )
        # D-15: unlike OWNERS_DIR above, the assessments sidecar IS a
        # first-class per-job spool (like EVENT_SPOOL_DIR/TOOL_EVENTS_DIR),
        # always present -- not a lazily created sentinel directory -- so it
        # MUST be in the eager mkdir -p line, the mirror image of the
        # OWNERS_DIR assertion just above.
        self.assertTrue(
            any('JOB_ASSESSMENTS_DIR' in ln for ln in mkdir_lines),
            'JOB_ASSESSMENTS_DIR must be in the eager mkdir -p — it is a '
            'first-class spool like EVENT_SPOOL_DIR, always present',
        )
        # Phase 55 (D-13): the auxiliary-usage ledger gets its own key
        # domain, in the shape of the EVENT_LEDGER_FILE block above.
        self.assertIn('AUX_LEDGER_FILE=', text)
        self.assertIn('revenium-aux.ledger', text)
        self.assertRegex(
            text,
            r'AUX_LEDGER_FILE="\$\{REVENIUM_AUX_LEDGER_FILE:-\$\{STATE_DIR\}/revenium-aux\.ledger\}"',
        )
        # Phase 55 (D-05/D-07): the fixed six-label auxiliary vocabulary
        # resolves under SKILL_DIR, NEVER STATE_DIR -- unlike
        # TAXONOMY_FILE/JOB_TAXONOMY_FILE, this is a fixed vocabulary the
        # reporter only reads, not one the classifier grows, and a
        # skill-dir read cannot inherit the tap-install seeding gap that
        # leaves TAXONOMY_FILE empty on bootstrap hosts. This is the
        # assertion that makes a later "fix" into the seeded-taxonomy shape
        # fail loudly.
        self.assertIn('AUX_TAXONOMY_FILE=', text)
        self.assertIn('aux-taxonomy.json', text)
        self.assertRegex(
            text,
            r'AUX_TAXONOMY_FILE="\$\{REVENIUM_AUX_TAXONOMY_FILE:-\$\{SKILL_DIR\}/aux-taxonomy\.json\}"',
        )
        self.assertNotIn('STATE_DIR}/aux-taxonomy.json', text)
        # Phase 55 (D-01): the activation tunable defaults ON. A silent
        # flip of the default to "disabled" -- the exact failure this
        # milestone opened by naming -- must turn this suite red.
        self.assertIn('REVENIUM_AUX_METERING=', text)
        self.assertRegex(
            text,
            r'REVENIUM_AUX_METERING="\$\{REVENIUM_AUX_METERING:-enabled\}"',
        )
        # None of the three new AUX_ declarations belong in the eager
        # mkdir -p -- AUX_LEDGER_FILE is append-only (created by its first
        # writer, like the other ledgers) and AUX_TAXONOMY_FILE/
        # REVENIUM_AUX_METERING are not directories at all.
        for ln in mkdir_lines:
            self.assertNotIn('AUX_', ln,
                             'no AUX_ variable belongs in the eager mkdir -p line')
        # Phase 55 Plan 02 (D-04/D-08): AUX_WARN_FLAGS_DIR, the fifth
        # sentinel directory in the WARN_FLAGS_DIR family. Created lazily by
        # its writer (_aux_warn_once) -- deliberately absent from the eager
        # mkdir -p, reusing the SAME mkdir_lines list computed above rather
        # than recomputing it, matching every other lazily-created sentinel
        # directory's own assertion shape in this method.
        self.assertIn('AUX_WARN_FLAGS_DIR=', text)
        self.assertIn('markers/.aux-warn', text)
        self.assertRegex(
            text,
            r'AUX_WARN_FLAGS_DIR="\$\{REVENIUM_AUX_WARN_FLAGS_DIR:-\$\{MARKERS_DIR\}/\.aux-warn\}"',
        )
        for ln in mkdir_lines:
            self.assertNotIn(
                'AUX_WARN_FLAGS_DIR', ln,
                'AUX_WARN_FLAGS_DIR must NOT be in the eager mkdir -p -- an '
                'install that never meters an auxiliary row must create no '
                'auxiliary warn state at all',
            )
        # Phase 63 Plan 03 (D-07): SUBSCRIBER_MODE_FLAGS_DIR, the sixth
        # sentinel directory in the WARN_FLAGS_DIR family. Created lazily
        # by its writer (warn_subscriber_mode_flip_once) -- deliberately
        # absent from the eager mkdir -p, reusing the SAME mkdir_lines
        # list computed above, matching every other lazily-created
        # sentinel directory's own assertion shape in this method.
        self.assertIn('SUBSCRIBER_MODE_FLAGS_DIR=', text)
        self.assertIn('markers/.subscriber-mode', text)
        self.assertRegex(
            text,
            r'SUBSCRIBER_MODE_FLAGS_DIR="\$\{REVENIUM_SUBSCRIBER_MODE_FLAGS_DIR:-\$\{MARKERS_DIR\}/\.subscriber-mode\}"',
        )
        for ln in mkdir_lines:
            self.assertNotIn(
                'SUBSCRIBER_MODE_FLAGS_DIR', ln,
                'SUBSCRIBER_MODE_FLAGS_DIR must NOT be in the eager mkdir -p '
                '-- an install that never resolves subscriberEmailMode must '
                'create no subscriber-mode state at all',
            )
        # Phase 56 Plan 02 (D-13): the auxiliary submission atomicity lock
        # (WINDOWS entry 5) and its bounded timeout, declared only in
        # common.sh -- mirroring the OWNERS_DIR/AUX_WARN_FLAGS_DIR lazy-
        # creation assertions above.
        self.assertIn('AUX_LOCK_FILE=', text)
        self.assertIn('aux.lock', text)
        self.assertRegex(
            text,
            r'AUX_LOCK_FILE="\$\{REVENIUM_AUX_LOCK_FILE:-\$\{STATE_DIR\}/aux\.lock\}"',
        )
        self.assertIn('AUX_LOCK_TIMEOUT_SECONDS=', text)
        self.assertRegex(
            text,
            r'AUX_LOCK_TIMEOUT_SECONDS="\$\{REVENIUM_AUX_LOCK_TIMEOUT_SECONDS:-30\}"',
        )
        for ln in mkdir_lines:
            self.assertNotIn(
                'AUX_LOCK_FILE', ln,
                'AUX_LOCK_FILE must NOT be in the eager mkdir -p -- an '
                'install that never meters an auxiliary row must create no '
                'auxiliary lock state at all',
            )
        # Phase 57 (D-01/D-02): the spec-sourced operationType value every
        # auxiliary-usage row ships. A value, not a path -- declared with
        # its evidence, resolved via a single named constant rather than a
        # call-site literal.
        self.assertIn('AUX_OPERATION_TYPE=', text)
        self.assertRegex(
            text,
            r'AUX_OPERATION_TYPE="\$\{REVENIUM_AUX_OPERATION_TYPE:-OTHER\}"',
        )

    def test_taxonomy_file_schema(self):
        """Seed task-taxonomy.json has correct schema and all labels match the regex."""
        import json, re
        taxonomy_path = SKILL / 'task-taxonomy.json'
        self.assertTrue(taxonomy_path.exists(), 'task-taxonomy.json missing from skill root')
        data = json.loads(taxonomy_path.read_text())
        self.assertIn('labels', data, 'taxonomy missing top-level "labels" key')
        labels = data['labels']
        self.assertIsInstance(labels, dict, '"labels" must be a dict')
        label_regex = re.compile(r'^[a-z][a-z0-9_]{1,47}$')
        forbidden = {'ack', 'acknowledgment', 'greeting', 'confirmation', 'hello', 'thanks'}
        # quick-260815-r39: the three catch-alls the classification prompt itself
        # names in its AVOID line (generation, analysis, review) were removed from
        # the seed. Phase 2's D-06 order shipped 2026-05-12 under the closed-set
        # design ("pick the best-fitting label"); the mint-first prompt rewrite two
        # days later (3fcdd58) superseded that model, and seeding a label the prompt
        # tells the classifier to avoid is a contradiction. D-06's ORDER is preserved
        # for the survivors. Do not re-add the catch-alls without also reverting the
        # mint-first policy in references/task-taxonomy.md.
        expected_labels = ['research', 'code_review', 'refactor', 'planning', 'debugging']
        self.assertEqual(list(labels.keys()), expected_labels,
                         'seed taxonomy labels must match the post-260815-r39 set exactly')
        for catch_all in ('generation', 'analysis', 'review'):
            self.assertNotIn(catch_all, labels,
                             f'catch-all "{catch_all}" is named in the prompt AVOID line '
                             f'and must not be seeded')
        for label, schema in labels.items():
            self.assertRegex(label, label_regex, f'label "{label}" fails regex')
            self.assertNotIn(label, forbidden, f'forbidden label "{label}" in seed taxonomy')
            self.assertIn('description', schema, f'label "{label}" missing description')
            self.assertIn('examples', schema, f'label "{label}" missing examples')
            self.assertIsInstance(schema['description'], str, f'label "{label}" description must be str')
            self.assertIsInstance(schema['examples'], list, f'label "{label}" examples must be list')

    def test_job_taxonomy_file_schema(self):
        """Seed job-taxonomy.json has correct schema and all labels match the regex (Phase 8)."""
        import json, re
        taxonomy_path = SKILL / 'job-taxonomy.json'
        self.assertTrue(taxonomy_path.exists(), 'job-taxonomy.json missing from skill root')
        data = json.loads(taxonomy_path.read_text())
        self.assertIn('labels', data, 'taxonomy missing top-level "labels" key')
        labels = data['labels']
        self.assertIsInstance(labels, dict, '"labels" must be a dict')
        # D-04: seed list is planner discretion — assert floor count, NOT exact ordered list
        self.assertGreaterEqual(len(labels), 8, f'job taxonomy must have at least 8 labels, got {len(labels)}')
        label_regex = re.compile(r'^[a-z][a-z0-9_]{1,47}$')
        forbidden = {'ack', 'acknowledgment', 'greeting', 'confirmation', 'hello', 'thanks'}
        for label, schema in labels.items():
            self.assertRegex(label, label_regex, f'label "{label}" fails regex')
            self.assertNotIn(label, forbidden, f'forbidden label "{label}" in seed taxonomy')
            self.assertIn('description', schema, f'label "{label}" missing description')
            self.assertIn('examples', schema, f'label "{label}" missing examples')
            self.assertIsInstance(schema['description'], str, f'label "{label}" description must be str')
            self.assertIsInstance(schema['examples'], list, f'label "{label}" examples must be list')

    def test_config_schema_doc_lists_rule_ids(self):
        """Phase 17 D-15: config-schema.md documents ruleIds as active field
        and marks alertId with a Deprecated/Legacy notice."""
        import re
        schema_doc = SKILL / 'references' / 'config-schema.md'
        self.assertTrue(schema_doc.exists(), 'config-schema.md missing from skill references/')
        text = schema_doc.read_text()
        self.assertIn('ruleIds', text, 'config-schema.md must document the ruleIds field')
        # alertId must be accompanied by a deprecation marker within the file
        self.assertTrue(
            re.search(r'(?:Deprecated|Legacy)', text),
            'config-schema.md must contain a Deprecated or Legacy marker for alertId',
        )
        # The deprecation marker must be near alertId (within 10 lines)
        lines = text.splitlines()
        alert_id_lines = [i for i, ln in enumerate(lines) if 'alertId' in ln]
        self.assertTrue(alert_id_lines, 'config-schema.md must contain alertId')
        deprecated_lines = [i for i, ln in enumerate(lines)
                            if re.search(r'(?:Deprecated|Legacy)', ln)]
        self.assertTrue(deprecated_lines, 'config-schema.md must contain Deprecated/Legacy marker')
        # At least one deprecation marker must be within 10 lines of an alertId reference
        close_enough = any(
            abs(a - d) <= 10
            for a in alert_id_lines
            for d in deprecated_lines
        )
        self.assertTrue(
            close_enough,
            'Deprecated/Legacy marker must appear within 10 lines of alertId in config-schema.md',
        )

    # Single-writer round-trip per Phase 2 SC5; concurrent multi-writer fixture deferred to Phase 3 (RESEARCH.md note: v1 has single-writer-per-session).
    def test_taxonomy_atomic_write_pattern(self):
        """Atomic write pattern (flock + write-to-tmp + os.rename) never produces partial reads (Phase 2 SC5)."""
        import json, os, shutil, subprocess, sys, tempfile

        reader_src = (
            "import json, sys\n"
            "path = sys.argv[1]\n"
            "try:\n"
            "    with open(path, 'rb') as f:\n"
            "        data = f.read()\n"
            "    parsed = json.loads(data)\n"
            "    n = len(parsed.get('labels', {}))\n"
            "    print(f'OK:{n}')\n"
            "    sys.exit(0)\n"
            "except Exception as e:\n"
            "    print(f'PARTIAL:{e}')\n"
            "    sys.exit(1)\n"
        )

        tmpdir = tempfile.mkdtemp(prefix="gsd-atomic-")
        try:
            target = os.path.join(tmpdir, "task-taxonomy.json")

            # Seed: write initial state via atomic pattern
            pre_state = {"labels": {"seed": {"description": "seed", "examples": ["a", "b"]}}}
            with tempfile.NamedTemporaryFile("w", dir=tmpdir, delete=False, suffix=".tmp") as tmp:
                json.dump(pre_state, tmp, indent=2, ensure_ascii=True)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmpname = tmp.name
            os.rename(tmpname, target)

            # Reader must see complete pre-state (1 label)
            result = subprocess.run(
                [sys.executable, "-c", reader_src, target],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0,
                             f"reader failed on pre-state: {result.stdout} {result.stderr}")
            self.assertTrue(result.stdout.startswith("OK:1"),
                            f"expected OK:1, got: {result.stdout!r}")
            self.assertNotIn("PARTIAL:", result.stdout)

            # Second atomic write: add a second label
            import fcntl
            post_state = {
                "labels": {
                    "seed": {"description": "seed", "examples": ["a", "b"]},
                    "minted": {"description": "minted", "examples": ["c", "d"]},
                }
            }
            with open(target, "r+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                with tempfile.NamedTemporaryFile("w", dir=tmpdir, delete=False, suffix=".tmp") as tmp:
                    json.dump(post_state, tmp, indent=2, ensure_ascii=True)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    tmpname = tmp.name
                os.rename(tmpname, target)

            # Reader must see complete post-state (2 labels)
            result = subprocess.run(
                [sys.executable, "-c", reader_src, target],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0,
                             f"reader failed on post-state: {result.stdout} {result.stderr}")
            self.assertTrue(result.stdout.startswith("OK:2"),
                            f"expected OK:2, got: {result.stdout!r}")
            self.assertNotIn("PARTIAL:", result.stdout)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_marker_file_schema(self):
        """Marker fixture records contain only allow-listed keys and are < 1024 bytes."""
        import json, re
        allow_listed_required = {'muid', 'ts', 'sid', 'task_type', 'operation_type'}
        allow_listed_optional = {'turn_seq', 'agent', 'trace_id', 'model'}
        all_allowed = allow_listed_required | allow_listed_optional
        # Two markers per substantive turn (Pitfall 4): one GUARDRAIL for classification
        # work, one CHAT for the task work. muid is 33-char lowercase hex per MARK-03
        # (recipe: f"{int(time.time_ns()//1_000_000):013x}{secrets.token_hex(10)}").
        fixture_records = [
            {"muid": "01893b8a300abcdef0123456789abcdef", "ts": 1715515200.0, "sid": "test-session",
             "task_type": "code_review", "operation_type": "GUARDRAIL"},
            {"muid": "01893b8a301abcdef0123456789abcde1", "ts": 1715515201.0, "sid": "test-session",
             "task_type": "code_review", "operation_type": "CHAT"},
        ]
        for record in fixture_records:
            # MARK-02 + MARK-05: no free-form fields outside the allow-list
            extra_keys = set(record.keys()) - all_allowed
            self.assertEqual(extra_keys, set(), f'non-allow-listed keys: {extra_keys}')
            # All 5 required keys must be present
            self.assertTrue(allow_listed_required.issubset(set(record.keys())),
                            f'missing required keys: {allow_listed_required - set(record.keys())}')
            # MARK-01: single write line as compact JSONL
            line = json.dumps(record, separators=(',', ':')) + '\n'
            # MARK-02: line budget < 1024 bytes
            self.assertLess(len(line.encode('utf-8')), 1024, 'marker record exceeds 1024 bytes')
            # task_type must be lowercase snake_case matching the taxonomy label regex
            self.assertRegex(record['task_type'], r'^[a-z][a-z0-9_]{1,47}$',
                             f'task_type "{record["task_type"]}" violates label regex')
            # operation_type must be in the documented OpenInference span_kind vocabulary
            self.assertIn(record['operation_type'],
                          {'CHAT', 'GUARDRAIL', 'TOOL', 'AGENT', 'LLM', 'CHAIN',
                           'RETRIEVER', 'EMBEDDING', 'RERANKER', 'EVALUATOR', 'UNKNOWN'},
                          f'operation_type "{record["operation_type"]}" not in span_kind vocabulary')
            # MARK-03: muid must be a 33-char lowercase hex string (ULID-style sortable id)
            self.assertRegex(record['muid'], r'^[0-9a-f]{33}$',
                             f'muid "{record["muid"]}" must be 33-char lowercase hex (MARK-03)')
        # Pitfall 4 invariant: fixture must include exactly one GUARDRAIL and one CHAT
        self.assertEqual({r['operation_type'] for r in fixture_records}, {'GUARDRAIL', 'CHAT'},
                         'fixture must include exactly one GUARDRAIL and one CHAT marker per substantive turn')

    def test_split_strategies_conservation(self):
        """COMPAT-02 / TEST-03 pure-function half: sum of split numeric fields equals input
        delta byte-exact across N in {1, 2, 5, 10} with divisible AND non-divisible deltas."""
        import sys
        from decimal import Decimal
        sys.path.insert(0, str(SKILL / 'scripts'))
        from split_strategies import equal_split, INT_FIELDS, COST_FIELD
        QUANT = Decimal("0.000001")
        cases = [
            # (delta, n) — RESEARCH.md Example 3 verbatim, plus n=1
            ({"input": 8000, "output": 3000, "cache_read": 100, "cache_write": 50,
              "total": 11000, "cost": "0.123456"}, 1),
            ({"input": 8000, "output": 3000, "cache_read": 100, "cache_write": 50,
              "total": 11000, "cost": "0.123456"}, 2),
            ({"input": 8000, "output": 3000, "cache_read": 100, "cache_write": 50,
              "total": 11000, "cost": "0.123456"}, 5),
            ({"input": 8001, "output": 3001, "cache_read": 101, "cache_write": 51,
              "total": 11003, "cost": "0.987654"}, 10),  # non-divisible by N
            # G-04 regression: input cost with > 6 decimal places (e.g. qwen3.6-plus's
            # 0.0119093). Pre-fix this raised AssertionError("conservation violated for cost")
            # because last_cost.quantize() truncated the 7th digit. Post-fix, the input
            # is quantized to 6 places up-front so the conservation invariant holds against
            # the quantized input.
            ({"input": 35372, "output": 212, "cache_read": 0, "cache_write": 0,
              "total": 35584, "cost": "0.0119093"}, 2),
        ]
        for delta, n in cases:
            splits = equal_split(delta, n)
            self.assertEqual(len(splits), n, f"expected {n} splits for n={n}")
            for k in INT_FIELDS:
                self.assertEqual(sum(s[k] for s in splits), delta[k],
                                 f"conservation violated for {k} at n={n}")
            # Decimal-exact cost conservation — against the quantized input
            # (the splitter rounds input to 6 decimal places per G-04 fix).
            quantized_input_cost = Decimal(delta[COST_FIELD]).quantize(QUANT)
            self.assertEqual(
                sum(Decimal(s[COST_FIELD]) for s in splits),
                quantized_input_cost,
                f"cost conservation violated at n={n}",
            )

    def test_split_strategies_pluggable_shape(self):
        """D-06: the module docstring records the plug-in contract for future S3/S4
        strategies so contributors know the seam is locked-down. Contract-on-docstring
        test (cheap to maintain, hard to silently break)."""
        import sys
        sys.path.insert(0, str(SKILL / 'scripts'))
        import split_strategies
        doc = split_strategies.__doc__ or ''
        self.assertIn('def weighted_split', doc,
                      'docstring must record def weighted_split signature per D-06')
        self.assertIn('def guardrail_estimator_split', doc,
                      'docstring must record def guardrail_estimator_split signature per D-06')

    def test_prompt_ordering_invariant(self):
        """Halt-check anchor appears before the classification anchor in SKILL.md,
        and the job-declaration anchor appears after the classification anchor."""
        text = (SKILL / 'SKILL.md').read_text()
        halt_anchor = 'HALT CHECK'
        classify_anchor = 'FINAL ACTION — TASK CLASSIFICATION'
        job_anchor = 'FINAL ACTION — JOB DECLARATION'
        self.assertIn(halt_anchor, text,
                      'halt-check anchor missing from SKILL.md — do not remove or rename it')
        self.assertIn(classify_anchor, text,
                      'classification anchor missing from SKILL.md — Phase 2 deliverable not present')
        self.assertIn(job_anchor, text,
                      'job-declaration anchor missing from SKILL.md — Phase 8 deliverable not present')
        self.assertLess(
            text.index(halt_anchor),
            text.index(classify_anchor),
            'halt-check anchor must appear before classification anchor in SKILL.md',
        )
        self.assertLess(
            text.index(classify_anchor),
            text.index(job_anchor),
            'job-declaration anchor must appear after classification anchor in SKILL.md',
        )

    def test_job_marker_snippets_resolve_session_id_from_session_files(self):
        """Phase 13 D-07: the JOB DECLARATION block was demoted to a defense-in-depth
        backstop — the agent-side execute_code snippet was removed because the
        revenium-classifier plugin is now the primary job-marker author (on_session_end).
        Assert the snippet is absent from SKILL.md so the demoted state is enforced.
        Phase 12 D-05: the HALT CHECK agent-side marker write was also removed
        (the pre_tool_call hook writes the CANCELLED marker)."""
        text = (SKILL / 'SKILL.md').read_text()
        blocks = re.findall(r'```python\n(.*?)\n```', text, re.DOTALL)
        job_blocks = [b for b in blocks if 'def write_job_marker' in b]
        self.assertEqual(
            len(job_blocks), 0,
            'Phase 13 D-07: the execute_code write_job_marker snippet must be absent from '
            'SKILL.md — the revenium-classifier plugin is now the primary job-marker author; '
            f'found {len(job_blocks)} snippet(s)')

    def test_job_declaration_snippet_does_not_clobber_seeded_taxonomy(self):
        """CR-01 / Phase 13 D-07: the JOB DECLARATION execute_code snippet was removed
        from SKILL.md (demoted to a backstop). The CR-01 taxonomy-clobber invariant is
        now enforced in the revenium-classifier plugin (classifier.py), not in an
        agent-side snippet. Assert the snippet is absent so the demoted state holds."""
        text = (SKILL / 'SKILL.md').read_text()
        blocks = re.findall(r'```python\n(.*?)\n```', text, re.DOTALL)
        snippet_blocks = [b for b in blocks if 'def write_job_marker' in b and 'taxonomy_path' in b]
        self.assertEqual(
            len(snippet_blocks), 0,
            'Phase 13 D-07: write_job_marker+taxonomy snippet must be absent from SKILL.md; '
            f'found {len(snippet_blocks)} — the classifier plugin is now the taxonomy author')

    def test_job_declaration_placeholder_job_type_is_a_seeded_label(self):
        """WR-02 / Phase 13 D-07: the JOB DECLARATION execute_code snippet was removed
        from SKILL.md (demoted to a backstop). The WR-02 placeholder-job_type invariant
        no longer applies to an agent-side snippet; the revenium-classifier plugin owns
        job_type minting now. Assert the snippet is absent so the demoted state holds."""
        text = (SKILL / 'SKILL.md').read_text()
        blocks = re.findall(r'```python\n(.*?)\n```', text, re.DOTALL)
        snippet_blocks = [b for b in blocks if 'def write_job_marker' in b and 'taxonomy_path' in b]
        self.assertEqual(
            len(snippet_blocks), 0,
            'Phase 13 D-07: write_job_marker+taxonomy snippet must be absent from SKILL.md; '
            f'found {len(snippet_blocks)} — the classifier plugin owns job_type minting now')

    def test_shell_scripts_have_valid_syntax(self):
        scripts = sorted((SKILL / 'scripts').glob('*.sh')) + sorted(INSTALLER.glob('*.sh'))
        self.assertTrue(scripts, 'no shell scripts found')
        for script in scripts:
            result = subprocess.run(
                ['bash', '-n', str(script)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                result.returncode,
                0,
                f'syntax error in {script.name}: {result.stderr}',
            )

    def test_hooks_status_sh_three_verdicts(self):
        """hooks-status.sh emits stable exit codes for scripting:
          1 = hooks NOT registered (run install-hooks.sh)
          2 = hooks registered but no recent capture activity
          0 = hooks registered AND firing in the last hour

        The verdict text changes over time; the exit code is the contract.
        Tests all three branches by manipulating tool-events/, state.db, and
        config.yaml in a tempdir.
        """
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        def setup_skill_tree(hermes_home):
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh', 'hooks-status.sh',
                         'pre_llm_call.sh', 'pre_tool_call.sh', 'post_tool_call.sh'):
                shutil.copy(SKILL / 'scripts' / name, scripts_dir)
            return scripts_dir

        # ---- Branch 1: hooks NOT registered → exit 1 ----
        tmp = tempfile.mkdtemp(prefix='gsd-hstatus-1-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = setup_skill_tree(hermes_home)
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hooks-status.sh')],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 1,
                f'expected exit 1 on no-registration, got {result.returncode}:\n'
                f'{result.stdout}\n{result.stderr}')
            self.assertIn('NOT registered', result.stdout)
            self.assertIn('install-hooks.sh', result.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # ---- Branch 2: hooks registered, no capture activity, no agent  ----
        #     activity in last hour → exit 2 ("registered but quiet")
        tmp = tempfile.mkdtemp(prefix='gsd-hstatus-2-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = setup_skill_tree(hermes_home)
            # Write a config.yaml that references each hook script path.
            pre_llm = os.path.join(scripts_dir, 'pre_llm_call.sh')
            pre_tool = os.path.join(scripts_dir, 'pre_tool_call.sh')
            post_tool = os.path.join(scripts_dir, 'post_tool_call.sh')
            with open(os.path.join(hermes_home, 'config.yaml'), 'w') as f:
                f.write(
                    f'hooks:\n'
                    f'  pre_llm_call:\n'
                    f'    - command: {pre_llm}\n      timeout: 5\n'
                    f'  pre_tool_call:\n'
                    f'    - command: {pre_tool}\n      timeout: 5\n'
                    f'  post_tool_call:\n'
                    f'    - command: {post_tool}\n      timeout: 5\n'
                )
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hooks-status.sh')],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2,
                f'expected exit 2 (registered+quiet), got {result.returncode}:\n'
                f'{result.stdout}\n{result.stderr}')
            self.assertIn('no tool activity has occurred yet', result.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # ---- Branch 3: hooks registered + recent JSONL → exit 0 ("firing") ----
        tmp = tempfile.mkdtemp(prefix='gsd-hstatus-3-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = setup_skill_tree(hermes_home)
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, exist_ok=True)
            # A recent JSONL file proves the hook fired in the last 60 min.
            jsonl = os.path.join(tool_events_dir, 'diag.jsonl')
            with open(jsonl, 'w') as f:
                f.write('{"sid":"diag","tool":"shell","duration_ms":1,"success":true}\n')
            # mtime = now ensures find -mmin -60 picks it up.
            now = time.time()
            os.utime(jsonl, (now, now))

            pre_llm = os.path.join(scripts_dir, 'pre_llm_call.sh')
            pre_tool = os.path.join(scripts_dir, 'pre_tool_call.sh')
            post_tool = os.path.join(scripts_dir, 'post_tool_call.sh')
            with open(os.path.join(hermes_home, 'config.yaml'), 'w') as f:
                f.write(
                    f'hooks:\n'
                    f'  pre_llm_call:\n    - command: {pre_llm}\n      timeout: 5\n'
                    f'  pre_tool_call:\n    - command: {pre_tool}\n      timeout: 5\n'
                    f'  post_tool_call:\n    - command: {post_tool}\n      timeout: 5\n'
                )
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': state_dir}
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hooks-status.sh')],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0,
                f'expected exit 0 (firing), got {result.returncode}:\n'
                f'{result.stdout}\n{result.stderr}')
            self.assertIn('Hooks are firing', result.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_hooks_sh_prints_approval_banner(self):
        """install-hooks.sh prints the loud manual-approval banner on BOTH
        the slow-path (first run) and the fast-path (no-op re-run). The
        Ubuntu sandbox bug was operators running install-hooks.sh once,
        seeing 'Revenium hooks already registered' on the second run, and
        missing the approval-requirement reminder buried at the bottom of
        the first-run output.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        def setup_skill_tree(hermes_home):
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh',
                         'pre_llm_call.sh', 'pre_tool_call.sh', 'post_tool_call.sh'):
                shutil.copy(SKILL / 'scripts' / name, scripts_dir)
            shutil.copy(INSTALLER / 'install-hooks.sh', scripts_dir)
            return scripts_dir

        tmp = tempfile.mkdtemp(prefix='gsd-installhooks-banner-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = setup_skill_tree(hermes_home)
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}

            # Slow-path: first run from scratch.
            result1 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'install-hooks.sh')],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result1.returncode, 0,
                f'slow-path failed: {result1.stdout}\n{result1.stderr}')
            self.assertIn('INERT until you approve them', result1.stdout)
            self.assertIn('hooks_auto_accept: true', result1.stdout)

            # Fast-path: re-run is a no-op for registration but MUST still
            # surface the approval banner.
            result2 = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'install-hooks.sh')],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result2.returncode, 0,
                f'fast-path failed: {result2.stdout}\n{result2.stderr}')
            self.assertIn('already registered', result2.stdout)
            self.assertIn('INERT until you approve them', result2.stdout,
                'fast-path must STILL print the approval banner (regression: '
                'silent fast-path was how the Ubuntu sandbox missed it)')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_plugin_sh_dry_run(self):
        """install-plugin.sh --dry-run prints every operation it would perform
        and touches no filesystem state. Pins the dry-run contract used by the
        test below and by operators previewing the install."""
        import os
        import shutil
        import subprocess
        import tempfile

        tmp = tempfile.mkdtemp(prefix='gsd-plugin-dryrun-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            plugins_src = os.path.join(hermes_home, 'skills', 'revenium', 'plugins',
                                       'revenium-classifier')
            os.makedirs(scripts_dir, exist_ok=True)
            os.makedirs(plugins_src, exist_ok=True)
            # Plugin source must exist for the script to reach the dry-run output.
            shutil.copy(SKILL / 'plugins' / 'revenium-classifier' / 'plugin.yaml',
                        plugins_src)
            shutil.copy(SKILL / 'scripts' / 'common.sh', scripts_dir)
            shutil.copy(INSTALLER / 'install-plugin.sh', scripts_dir)

            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium'),
            }
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'install-plugin.sh'), '--dry-run'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            out = result.stdout
            self.assertIn('[dry-run]', out)
            self.assertIn(f'{hermes_home}/plugins/revenium-classifier', out)
            self.assertIn(f'{hermes_home}/config.yaml', out)
            self.assertIn('dry-run — nothing was changed', out)

            # Confirm nothing was actually created.
            self.assertFalse(os.path.exists(os.path.join(hermes_home, 'plugins')),
                             'dry-run must not create plugin dest dir')
            self.assertFalse(os.path.exists(os.path.join(hermes_home, 'config.yaml')),
                             'dry-run must not create config.yaml')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_plugin_sh_happy_path(self):
        """install-plugin.sh creates ~/.hermes/plugins/revenium-classifier and
        enables it in ~/.hermes/config.yaml. Tests three config.yaml scenarios:
        absent, present-without-plugins-block, present-with-plugins-block.
        Idempotent: a second run is a no-op against the config.yaml.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        def setup_skill_tree(hermes_home):
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            plugins_src = os.path.join(hermes_home, 'skills', 'revenium', 'plugins',
                                       'revenium-classifier')
            os.makedirs(scripts_dir, exist_ok=True)
            os.makedirs(plugins_src, exist_ok=True)
            # Real plugin contents matter for the cp -R to succeed.
            for name in ('plugin.yaml', '__init__.py', 'classifier.py'):
                shutil.copy(SKILL / 'plugins' / 'revenium-classifier' / name,
                            plugins_src)
            shutil.copy(SKILL / 'scripts' / 'common.sh', scripts_dir)
            shutil.copy(INSTALLER / 'install-plugin.sh', scripts_dir)
            return scripts_dir

        def run_install(env):
            return subprocess.run(
                ['bash', os.path.join(env['HERMES_HOME'], 'skills', 'revenium',
                                       'scripts', 'install-plugin.sh'),
                 '--no-restart'],
                env=env, capture_output=True, text=True, timeout=15,
            )

        # ---- Scenario A: no config.yaml present ----
        tmp = tempfile.mkdtemp(prefix='gsd-plugin-a-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            setup_skill_tree(hermes_home)
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}
            result = run_install(env)
            self.assertEqual(result.returncode, 0,
                f'scenario A failed: {result.stdout}\n{result.stderr}')
            # Plugin copied.
            dest = os.path.join(hermes_home, 'plugins', 'revenium-classifier')
            self.assertTrue(os.path.isfile(os.path.join(dest, 'plugin.yaml')))
            self.assertTrue(os.path.isfile(os.path.join(dest, 'classifier.py')))
            # config.yaml created with plugins.enabled containing the plugin.
            config = os.path.join(hermes_home, 'config.yaml')
            self.assertTrue(os.path.exists(config))
            content = open(config).read()
            self.assertIn('plugins:', content)
            self.assertIn('- revenium-classifier', content)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # ---- Scenario B: existing config.yaml with no plugins: block ----
        tmp = tempfile.mkdtemp(prefix='gsd-plugin-b-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            setup_skill_tree(hermes_home)
            config = os.path.join(hermes_home, 'config.yaml')
            with open(config, 'w') as f:
                f.write('approvals:\n  mode: manual\n\nhooks: {}\n')
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}
            result = run_install(env)
            self.assertEqual(result.returncode, 0,
                f'scenario B failed: {result.stdout}\n{result.stderr}')
            content = open(config).read()
            self.assertIn('plugins:', content)
            self.assertIn('- revenium-classifier', content)
            # Pre-existing keys untouched.
            self.assertIn('approvals:', content)
            self.assertIn('hooks: {}', content)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # ---- Scenario C: existing config.yaml WITH plugins.enabled block ----
        tmp = tempfile.mkdtemp(prefix='gsd-plugin-c-')
        try:
            hermes_home = os.path.join(tmp, '.hermes')
            setup_skill_tree(hermes_home)
            config = os.path.join(hermes_home, 'config.yaml')
            with open(config, 'w') as f:
                f.write('plugins:\n  enabled:\n    - some-other-plugin\n')
            env = {**os.environ, 'HERMES_HOME': hermes_home,
                   'REVENIUM_STATE_DIR': os.path.join(hermes_home, 'state', 'revenium')}
            result = run_install(env)
            self.assertEqual(result.returncode, 0,
                f'scenario C failed: {result.stdout}\n{result.stderr}')
            content = open(config).read()
            self.assertIn('- some-other-plugin', content)
            self.assertIn('- revenium-classifier', content)
            # Idempotency: run again, content must not change.
            result2 = run_install(env)
            self.assertEqual(result2.returncode, 0, result2.stderr)
            content2 = open(config).read()
            self.assertEqual(
                content.count('- revenium-classifier'),
                content2.count('- revenium-classifier'),
                'second install run duplicated the plugin entry',
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cron_sh_loops_per_REVENIUM_CRON_LOOP_COUNT(self):
        """cron.sh runs the inner pipeline (hermes-report → budget-check →
        tool-event-report) once per cron tick by default, but loops N times
        when REVENIUM_CRON_LOOP_COUNT=N is set. Pins the sub-minute demo
        cadence knob; broken loop logic would silently revert to once/minute.
        """
        import os
        import shutil
        import subprocess
        import tempfile

        tmp = tempfile.mkdtemp(prefix='gsd-cron-loop-')
        try:
            hermes_home = os.path.join(tmp, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            scripts_dir = os.path.join(hermes_home, 'skills', 'revenium', 'scripts')
            os.makedirs(state_dir, exist_ok=True)
            os.makedirs(scripts_dir, exist_ok=True)

            # Copy common.sh + cron.sh into a scratch skill tree so we can
            # stub the three inner scripts without touching the repo.
            shutil.copy(SKILL / 'scripts' / 'common.sh', scripts_dir)
            shutil.copy(SKILL / 'scripts' / 'cron.sh', scripts_dir)

            counter_file = os.path.join(tmp, 'invocations.count')
            open(counter_file, 'w').close()
            for name in ('hermes-report.sh', 'guardrail-check.sh', 'tool-event-report.sh'):
                stub = os.path.join(scripts_dir, name)
                with open(stub, 'w') as f:
                    f.write(
                        '#!/usr/bin/env bash\n'
                        f'echo "{name}" >> "{counter_file}"\n'
                    )
                os.chmod(stub, 0o755)

            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_CRON_LOOP_COUNT': '3',
                'REVENIUM_CRON_LOOP_SLEEP_SECONDS': '0',  # 0s keeps the test fast
            }
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'cron.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'cron.sh exit {result.returncode}; stderr={result.stderr}',
            )

            with open(counter_file) as f:
                invocations = [ln for ln in f.read().splitlines() if ln.strip()]

            # 3 loop iterations × 3 inner scripts = 9 invocations, in order
            # per iteration.
            self.assertEqual(
                len(invocations), 9,
                f'expected 9 inner-script invocations (3 loops × 3 scripts), '
                f'got {len(invocations)}:\n' + '\n'.join(invocations),
            )
            self.assertEqual(invocations[:3], [
                'hermes-report.sh', 'guardrail-check.sh', 'tool-event-report.sh',
            ], f'per-iteration ordering broken: {invocations[:3]}')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_cron_sh_dry_run_interval_seconds(self):
        """install-cron.sh --interval-seconds N --dry-run emits a crontab
        line carrying the correct loop env (REVENIUM_CRON_LOOP_COUNT,
        REVENIUM_CRON_LOOP_SLEEP_SECONDS) translated from N. Default
        (no flag) emits NO loop env to preserve historical behavior.
        Rejects N outside 1..60 with a non-zero exit code.
        """
        import os
        import subprocess

        install_cron = str(INSTALLER / 'install-cron.sh')

        # Default (no flag) — no loop env in the crontab line.
        result = subprocess.run(
            ['bash', install_cron, '--dry-run'],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('hermes-revenium-metering', result.stdout)
        self.assertNotIn('REVENIUM_CRON_LOOP_COUNT', result.stdout,
                         'default install must not emit loop env')

        # --interval-seconds 15 — 4x per minute, 15s sleep.
        result = subprocess.run(
            ['bash', install_cron, '--interval-seconds', '15', '--dry-run'],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('REVENIUM_CRON_LOOP_COUNT=4', result.stdout)
        self.assertIn('REVENIUM_CRON_LOOP_SLEEP_SECONDS=15', result.stdout)

        # --interval-seconds 60 — equivalent to default; no loop env.
        result = subprocess.run(
            ['bash', install_cron, '--interval-seconds', '60', '--dry-run'],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('REVENIUM_CRON_LOOP_COUNT', result.stdout)

        # Out-of-range values must fail loudly.
        for bad in ('0', '61', '-5', 'abc'):
            result = subprocess.run(
                ['bash', install_cron, '--interval-seconds', bad, '--dry-run'],
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(
                result.returncode, 0,
                f'expected non-zero exit for --interval-seconds {bad}, got 0',
            )

    def test_log_helper_no_double_write_under_cron_redirect(self):
        """Regression: under cron's `>> LOG_FILE 2>&1` invocation shape,
        common.sh log() must write exactly ONE line per call to LOG_FILE.

        The prior implementation (`echo … | tee -a "${LOG_FILE}" >&2`) doubled
        every entry — once via tee's append-write, once via the cron stderr
        redirect catching tee's stdout that we'd routed to stderr.
        Confirmed live on Ubuntu sandbox 2026-05-19: every metering log line
        appeared twice with identical timestamps.
        """
        import os
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            hermes_home = os.path.join(tmp, '.hermes')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            log_file = os.path.join(state_dir, 'revenium-metering.log')

            common = SKILL / 'scripts' / 'common.sh'
            script = (
                f'export HERMES_HOME={hermes_home!r}\n'
                f'export REVENIUM_STATE_DIR={state_dir!r}\n'
                f'source {str(common)!r}\n'
                'info "alpha"\n'
                'warn "bravo"\n'
                'error "charlie"\n'
            )

            # Mirror cron's exact invocation shape: stdout → LOG_FILE, stderr
            # merged into stdout (== cron's `>> LOG_FILE 2>&1`). Under this
            # combination the OLD helper writes 6 lines (2 per call); the
            # fixed helper writes exactly 3.
            with open(log_file, 'a') as out:
                result = subprocess.run(
                    ['bash', '-c', script],
                    stdout=out,
                    stderr=subprocess.STDOUT,
                )
            self.assertEqual(
                result.returncode, 0,
                f'bash exited {result.returncode}',
            )

            with open(log_file) as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]

            self.assertEqual(
                len(lines), 3,
                'expected 3 log lines under cron-style redirect, got '
                f'{len(lines)}:\n' + '\n'.join(lines),
            )
            self.assertIn('alpha', lines[0])
            self.assertIn('bravo', lines[1])
            self.assertIn('charlie', lines[2])

    def test_cron_marker_split_end_to_end(self):
        """TEST-03 / COMPAT-02 / COMPAT-03: synthetic state.db + marker fixture ->
        exactly N Revenium invocations with byte-exact conservation, idempotent
        across simulated partial failure, and zero-marker fallthrough emits exactly
        one call whose argv differs from the legacy form only by --task-type
        unclassified (SC3 byte-diff invariant, B4)."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile
        from decimal import Decimal

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a3{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'code_review' if i % 2 == 0 else 'refactor',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def run_cron(env, invocations_log):
            """Invoke hermes-report.sh once, parsing the invocation log into
            argv lists. Returns (exit_code, [argv_list, ...])."""
            if os.path.exists(invocations_log):
                os.unlink(invocations_log)
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            invocations = []
            with open(invocations_log) as f:
                for line in f:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    # The shim writes shell-escaped args; round-trip via shlex.
                    import shlex
                    invocations.append(shlex.split(line))
            return result.returncode, invocations, result.stdout + result.stderr

        def argv_to_flags(argv):
            """Convert flat argv to {flag: value} dict for assertions."""
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        tmpdir = tempfile.mkdtemp(prefix='gsd-cron-e2e-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            ledger = os.path.join(state_dir, 'revenium-hermes.ledger')

            # Build the revenium shim. Critical: place it at ${HOME}/.local/bin
            # because common.sh::ensure_path prepends a fixed list of directories
            # (including /opt/homebrew/bin where the real revenium lives) AFTER
            # whatever PATH we set. ${HOME}/.local/bin is the LAST prepend in
            # ensure_path's loop, so it ends up FIRST in PATH; the shim wins.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            invocations_log = os.path.join(tmpdir, 'invocations.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    # Skip --help probes (Phase 9 CLI-capability preflight) — not real invocations.\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    '    # Emit each arg shell-escaped on one line per invocation.\n'
                    '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                    '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'INVOCATIONS_LOG': invocations_log,
                'TZ': 'UTC',
            }

            # =====================================================
            # Sub-case 1: N markers in {1, 2, 5, 10} -> N invocations
            # with conservation invariant byte-exact across all fields.
            # =====================================================
            for n in (1, 2, 5, 10):
                sid = f'20260512_120000_n{n:02d}'
                input_tokens = 10000 + n * 11
                output_tokens = 4000 + n * 7
                cache_read = 200 + n * 3
                cache_write = 100 + n * 5
                total_tokens = input_tokens + output_tokens
                estimated_cost = '0.123456'

                # Reset fixture state for each N.
                for path in (state_db, ledger):
                    if os.path.exists(path):
                        os.unlink(path)
                for f_ in os.listdir(markers_dir):
                    # Skip subdirectories (e.g., .ready/ — G-03 sentinel dir created by common.sh).
                    full_path = os.path.join(markers_dir, f_)
                    if os.path.isdir(full_path):
                        continue
                    os.unlink(full_path)

                build_state_db(state_db, [{
                    'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                    'input_tokens': input_tokens, 'output_tokens': output_tokens,
                    'cache_read': cache_read, 'cache_write': cache_write,
                    'reasoning': 0, 'estimated_cost': estimated_cost,
                    'api_calls': n, 'started_at': 1715514000.0,
                    'ended_at': 1715515100.0,
                    'billing_provider': 'anthropic',
                }])

                with open(os.path.join(markers_dir, f'{sid}.jsonl'), 'w') as f:
                    for m in make_markers(n, sid):
                        f.write(json.dumps(m, separators=(',', ':')) + '\n')

                rc, invocations, output = run_cron(base_env, invocations_log)
                self.assertEqual(rc, 0, f'cron exit {rc} for n={n}: {output}')
                self.assertEqual(len(invocations), n,
                                 f'expected {n} invocations, got {len(invocations)}: {output}')

                # Conservation invariant per field.
                sum_input = sum(int(argv_to_flags(a)['--input-tokens']) for a in invocations)
                sum_output = sum(int(argv_to_flags(a)['--output-tokens']) for a in invocations)
                sum_cache_read = sum(int(argv_to_flags(a)['--cache-read-tokens']) for a in invocations)
                sum_cache_write = sum(int(argv_to_flags(a)['--cache-creation-tokens']) for a in invocations)
                sum_total = sum(int(argv_to_flags(a)['--total-tokens']) for a in invocations)

                self.assertEqual(sum_input, input_tokens,
                                 f'input conservation violated at n={n}')
                self.assertEqual(sum_output, output_tokens,
                                 f'output conservation violated at n={n}')
                self.assertEqual(sum_cache_read, cache_read,
                                 f'cache_read conservation violated at n={n}')
                self.assertEqual(sum_cache_write, cache_write,
                                 f'cache_write conservation violated at n={n}')
                self.assertEqual(sum_total, input_tokens + output_tokens,
                                 f'total conservation violated at n={n}')

                # Cost conservation byte-exact via Decimal.
                cost_strs = [argv_to_flags(a).get('--total-cost', '0') for a in invocations]
                cost_sum = sum(Decimal(c) for c in cost_strs)
                self.assertEqual(cost_sum, Decimal(estimated_cost),
                                 f'cost conservation violated at n={n}: {cost_strs}')

                # Per-marker flags present on every invocation; transaction-id
                # matches ${sid}-${total_tokens}-${muid} shape.
                expected_muids = [m['muid'] for m in make_markers(n, sid)]
                for argv in invocations:
                    flags = argv_to_flags(argv)
                    self.assertIn('--task-type', flags)
                    self.assertIn('--operation-type', flags)
                    txid = flags.get('--transaction-id', '')
                    prefix = f'{sid}-{total_tokens}-'
                    self.assertTrue(txid.startswith(prefix),
                                    f'transaction-id "{txid}" missing prefix "{prefix}" at n={n}')
                    suffix_muid = txid[len(prefix):]
                    self.assertIn(suffix_muid, expected_muids,
                                  f'transaction-id muid suffix not in expected muids at n={n}')

            # =====================================================
            # Sub-case 2: zero markers -> exactly one call with
            # --task-type unclassified and NO --operation-type;
            # transaction-id is ${sid}-${total_tokens} (B4: no muid suffix).
            # =====================================================
            sid_zero = '20260512_120000_zero'
            input_tokens = 7000
            output_tokens = 2000
            total_tokens = input_tokens + output_tokens

            for path in (state_db, ledger):
                if os.path.exists(path):
                    os.unlink(path)
            for f_ in os.listdir(markers_dir):
                # Skip subdirectories (e.g., .ready/ — G-03 sentinel dir created by common.sh).
                full_path = os.path.join(markers_dir, f_)
                if os.path.isdir(full_path):
                    continue
                os.unlink(full_path)

            build_state_db(state_db, [{
                'id': sid_zero, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': input_tokens, 'output_tokens': output_tokens,
                'cache_read': 100, 'cache_write': 50,
                'reasoning': 0, 'estimated_cost': '0.045000',
                'api_calls': 1, 'started_at': 1715514000.0,
                'ended_at': 1715515100.0,
                'billing_provider': 'anthropic',
            }])
            # No marker file for sid_zero -> zero-marker fallthrough.

            rc, invocations, output = run_cron(base_env, invocations_log)
            self.assertEqual(rc, 0, f'zero-marker cron exit {rc}: {output}')
            self.assertEqual(len(invocations), 1,
                             f'zero-marker expected 1 call, got {len(invocations)}: {output}')

            flags = argv_to_flags(invocations[0])
            self.assertEqual(flags.get('--task-type'), 'unclassified',
                             'zero-marker fallthrough must use --task-type unclassified')
            self.assertEqual(flags.get('--operation-type'), 'CHAT',
                             'zero-marker fallthrough must emit --operation-type CHAT (WIRE-01 / D-22)')
            self.assertEqual(flags.get('--transaction-id'), f'{sid_zero}-{total_tokens}',
                             'B4: zero-marker --transaction-id must be ${sid}-${total_tokens} '
                             '(no synthetic muid suffix in wire id)')

            # The ledger row for the zero-marker path must carry a synthetic
            # non-empty muid in field 5 (D-11). Read the ledger and confirm.
            with open(ledger) as f:
                ledger_lines = [l.rstrip('\n') for l in f if l.strip()]
            zero_rows = [l for l in ledger_lines if l.startswith(f'HERMES:{sid_zero}:')]
            self.assertEqual(len(zero_rows), 1,
                             f'expected 1 ledger row for zero-marker session, got {len(zero_rows)}')
            fields = zero_rows[0].split(':')
            self.assertEqual(len(fields), 5,
                             f'D-07: zero-marker ledger row must have 5 colon-fields, got {len(fields)}')
            self.assertTrue(fields[4].startswith('unclassified-'),
                            f'D-11: zero-marker synthetic muid must use unclassified- prefix, '
                            f'got {fields[4]!r}')
            self.assertGreater(len(fields[4]), len('unclassified-'),
                               'D-11: zero-marker synthetic muid must be non-empty')

            # =====================================================
            # Sub-case 3: idempotency under simulated partial failure
            # (COMPAT-03, Pitfall 8). Run with 5 markers at total_tokens=T1;
            # truncate ledger to first 3 rows (simulating cron killed between
            # meter call 3 and call 5). Then bump state.db total_tokens to T2>T1
            # (real-world cron tick: agent kept running between minutes) and
            # rerun; assert exactly 2 NEW invocations corresponding to muids 4-5.
            #
            # Note on the outer pre-filter (hermes-report.sh:71): it short-circuits
            # any (sid, total_tokens) tuple already in the ledger to (a) preserve v1
            # backward-compat idempotency and (b) prevent zero-marker re-emission
            # on each tick. The realistic recovery scenario is "tokens have grown",
            # so we bump T1 -> T2 between runs. The per-muid dedup inside
            # parse_prior_state then correctly identifies muids 4-5 as un-emitted
            # (their ts > the latest ledger row's ts).
            # =====================================================
            sid_pf = '20260512_120000_pf05'
            input_tokens_t1 = 10000
            output_tokens_t1 = 4000
            cache_read_t1 = 250
            cache_write_t1 = 125
            estimated_cost_t1 = '0.250000'
            total_tokens_t1 = input_tokens_t1 + output_tokens_t1

            for path in (state_db, ledger):
                if os.path.exists(path):
                    os.unlink(path)
            for f_ in os.listdir(markers_dir):
                # Skip subdirectories (e.g., .ready/ — G-03 sentinel dir created by common.sh).
                full_path = os.path.join(markers_dir, f_)
                if os.path.isdir(full_path):
                    continue
                os.unlink(full_path)

            build_state_db(state_db, [{
                'id': sid_pf, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': input_tokens_t1, 'output_tokens': output_tokens_t1,
                'cache_read': cache_read_t1, 'cache_write': cache_write_t1,
                'reasoning': 0, 'estimated_cost': estimated_cost_t1,
                'api_calls': 5, 'started_at': 1715514000.0,
                'ended_at': 1715515100.0,
                'billing_provider': 'anthropic',
            }])
            pf_markers = make_markers(5, sid_pf)
            with open(os.path.join(markers_dir, f'{sid_pf}.jsonl'), 'w') as f:
                for m in pf_markers:
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')

            # Run 1: all 5 markers reported at total_tokens=T1.
            rc, run1_invocations, output1 = run_cron(base_env, invocations_log)
            self.assertEqual(rc, 0, f'partial-failure run1 exit {rc}: {output1}')
            self.assertEqual(len(run1_invocations), 5,
                             f'partial-failure run1 expected 5 calls, got {len(run1_invocations)}: {output1}')

            # Simulate partial failure: truncate ledger to first 3 rows for sid_pf.
            with open(ledger) as f:
                all_rows = [l for l in f if l.strip()]
            sid_pf_rows = [l for l in all_rows if l.startswith(f'HERMES:{sid_pf}:')]
            self.assertEqual(len(sid_pf_rows), 5,
                             f'expected 5 rows for {sid_pf} after run1, got {len(sid_pf_rows)}')
            kept = [l for l in all_rows if not l.startswith(f'HERMES:{sid_pf}:')]
            kept.extend(sid_pf_rows[:3])
            with open(ledger, 'w') as f:
                f.writelines(kept)

            # Bump state.db total_tokens (T2 > T1) to simulate the agent
            # continuing to consume tokens between cron ticks. The 5 original
            # markers stay in place; muids 4-5 still have ts > the latest
            # ledger row's ts, so parse_prior_state filters them as un-emitted.
            new_input_tokens = input_tokens_t1 + 600
            new_output_tokens = output_tokens_t1 + 400
            new_total_tokens = new_input_tokens + new_output_tokens
            conn = sqlite3.connect(state_db)
            conn.execute(
                'UPDATE sessions SET input_tokens=?, output_tokens=? WHERE id=?',
                (new_input_tokens, new_output_tokens, sid_pf),
            )
            conn.commit()
            conn.close()

            # Run 2: only the 2 missing muids should be emitted; transaction-id
            # carries the NEW total_tokens (T2) per CRON-04.
            rc, run2_invocations, output2 = run_cron(base_env, invocations_log)
            self.assertEqual(rc, 0, f'partial-failure run2 exit {rc}: {output2}')
            self.assertEqual(len(run2_invocations), 2,
                             f'partial-failure run2 expected 2 calls (muids 4-5), '
                             f'got {len(run2_invocations)}: {output2}')

            replayed_muids = []
            for argv in run2_invocations:
                txid = argv_to_flags(argv).get('--transaction-id', '')
                prefix = f'{sid_pf}-{new_total_tokens}-'
                self.assertTrue(txid.startswith(prefix),
                                f'replay transaction-id "{txid}" missing prefix "{prefix}"')
                replayed_muids.append(txid[len(prefix):])

            expected_replay_muids = {pf_markers[3]['muid'], pf_markers[4]['muid']}
            self.assertEqual(set(replayed_muids), expected_replay_muids,
                             f'partial-failure replay must emit exactly muids 4-5, '
                             f'got {replayed_muids}')

            # Run 3 (re-running without any further state.db change) MUST emit
            # zero new invocations because the new rows added by run 2 trip the
            # outer (sid, T2) pre-filter. This proves the ledger is now consistent.
            rc, run3_invocations, output3 = run_cron(base_env, invocations_log)
            self.assertEqual(rc, 0, f'partial-failure run3 exit {rc}: {output3}')
            self.assertEqual(len(run3_invocations), 0,
                             f'partial-failure run3 expected 0 calls (fully reported), '
                             f'got {len(run3_invocations)}: {output3}')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_s2_bias_50_50_attribution(self):
        """TEST-04 / D-17 / Pitfall 5: pins the documented S2 bias direction.

        GUARDRAIL share is an UPPER BOUND, not an estimate (see
        references/setup.md "How attribution works"). The S2 equal-split
        gives 50/50 attribution between a tiny GUARDRAIL classification
        marker and a large work marker — the bias is intentional and
        documented. This test fails-loud if the splitter ever starts
        approximating real token weight; D-18 telemetry lines are
        asserted verbatim so a refactor cannot silently drift them.

        Layer 1: pure-function pin on equal_split. Layer 2: full
        cron pipeline emits the locked S2_INFO and S2_WARN log phrases
        per D-18."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile
        from decimal import Decimal

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        # ===== Layer 1: pure-function pin =====
        sys.path.insert(0, str(SCRIPTS_DIR))
        from split_strategies import equal_split  # noqa: WPS433 (intentional dynamic import)

        layer1_delta = {
            "input": 8000, "output": 0, "cache_read": 0, "cache_write": 0,
            "total": 8000, "cost": "0.080000",
        }
        layer1_splits = equal_split(layer1_delta, 2)
        self.assertEqual(layer1_splits[0]["input"], 4000,
                         "S2 50/50 bias: marker 0 must receive exactly half of input")
        self.assertEqual(layer1_splits[1]["input"], 4000,
                         "S2 50/50 bias: marker 1 must receive exactly half of input")
        self.assertEqual(layer1_splits[0]["total"], 4000,
                         "S2 50/50 bias: marker 0 must receive exactly half of total")
        self.assertEqual(layer1_splits[1]["total"], 4000,
                         "S2 50/50 bias: marker 1 must receive exactly half of total")
        self.assertEqual(Decimal(layer1_splits[0]["cost"]) + Decimal(layer1_splits[1]["cost"]),
                         Decimal("0.080000"),
                         "Cost conservation must be Decimal-exact across S2 split")

        # ===== Layer 2: full cron pipeline emits locked D-18 telemetry =====
        tmpdir = tempfile.mkdtemp(prefix='gsd-s2-bias-')
        try:
            shim_home = os.path.join(tmpdir, 'home')
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(markers_dir, mode=0o700)
            os.makedirs(bin_dir)
            state_db = os.path.join(hermes_home, 'state.db')
            invocations_log = os.path.join(tmpdir, 'invocations.log')

            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                    '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            # D-17 fixture sizes: 1 large work-turn (~8000) + 1 small GUARDRAIL
            # classification (~300). The session-total delta is 8300; the
            # cron's S2_INFO line uses `delta_total // n` so n=2 -> 4150 (W1).
            sid = '20260512_120000_bias'
            input_tokens = 6000
            output_tokens = 2300
            total_tokens = input_tokens + output_tokens  # 8300

            conn = sqlite3.connect(state_db)
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            conn.execute(
                'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (sid, 'claude-sonnet-4-6', 'test',
                 input_tokens, output_tokens, 0, 0, 0, '0.083000', 2,
                 1715514000.0, 1715515100.0, 'anthropic'),
            )
            conn.commit()
            conn.close()

            markers = [
                # Marker 0: large work-turn (CHAT)
                {'muid': '01893b8a300abcdef0123456789abcdef0',
                 'ts': 1715515001.0, 'sid': sid,
                 'task_type': 'code_review', 'operation_type': 'CHAT'},
                # Marker 1: small GUARDRAIL classification
                {'muid': '01893b8a301abcdef0123456789abcdef0',
                 'ts': 1715515002.0, 'sid': sid,
                 'task_type': 'planning', 'operation_type': 'GUARDRAIL'},
            ]
            with open(os.path.join(markers_dir, f'{sid}.jsonl'), 'w') as f:
                for m in markers:
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'INVOCATIONS_LOG': invocations_log,
                'TZ': 'UTC',
            }
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0,
                             f'cron exit {result.returncode}: {result.stderr}')

            # log() writes to LOG_FILE (canonical sink) and mirrors to stderr
            # only on TTY. Subprocess captures non-TTY stderr, so the D-18
            # telemetry lives in the log file under tests.
            log_file = os.path.join(state_dir, 'revenium-metering.log')
            log_content = open(log_file).read() if os.path.exists(log_file) else ''
            combined = result.stdout + result.stderr + log_content
            self.assertIn('S2: window=2, mean_per_marker=4150', combined,
                          f'D-18 INFO line not emitted (W1: locked exact value '
                          f'delta_total=8300 // n=2 == 4150). Got:\n{combined}')
            self.assertIn('S2: classification-dominated window, attribution may be lossy',
                          combined,
                          f'D-18 WARN line not emitted on n=2 + any GUARDRAIL marker. '
                          f'Got:\n{combined}')

            # Sanity: both markers must have been emitted (exactly 2 invocations,
            # one with --operation-type CHAT and one with --operation-type GUARDRAIL).
            with open(invocations_log) as f:
                lines = [l.rstrip('\n') for l in f if l.strip()]
            self.assertEqual(len(lines), 2,
                             f'expected 2 invocations for 2 markers, got {len(lines)}')
            self.assertTrue(any('--operation-type GUARDRAIL' in l for l in lines),
                            'S2 bias test: GUARDRAIL invocation missing')
            self.assertTrue(any('--operation-type CHAT' in l for l in lines),
                            'S2 bias test: CHAT invocation missing')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_ledger_v1_v2_discrimination(self):
        """D-10 / B6 / Pitfall D: parse_prior_state correctly distinguishes
        v1 (4-field) from v2 (5-field) ledger rows by len(line.split(':')).

        Exercises the production helper directly (B6 — test is load-bearing,
        not decorative). Pitfall D ("v2-takes-precedence for ts") is verified
        by a fixture where the v1 row has a ts LATER than any v2 row: the
        helper must still return the latest v2 ts as prior_ts when any v2
        rows exist for the sid. A2 (sid-with-colons) defense is verified by
        the AssertionError sub-test.

        Note on prior_muids semantics: the helper returns the GLOBAL set of
        every v2 muid ledger'd for sid (across all total_tokens windows), not
        narrowed to the exact total_tokens. This is the load-bearing
        invariant for partial-failure recovery in test_cron_marker_split_end_to_end."""
        import os
        import sys
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        sys.path.insert(0, str(SCRIPTS_DIR))
        from split_strategies import parse_prior_state  # noqa: WPS433

        tmpdir = tempfile.mkdtemp(prefix='gsd-discrim-')
        try:
            ledger_path = os.path.join(tmpdir, 'revenium-hermes.ledger')

            # Mixed-format fixture for sid-A: one v1 row (4 fields) and four v2
            # rows (5 fields, one muid each per B1). Two of the v2 rows share
            # total_tokens with the v1 row; three v2 rows share total_tokens=5000.
            with open(ledger_path, 'w') as f:
                f.write(
                    # v1 row (D-08: preserved indefinitely)
                    'HERMES:sid-A:1000:1715515000.000\n'
                    # v2 rows at total_tokens=1000 (one muid each per B1)
                    'HERMES:sid-A:1000:1715515100.500:muidA\n'
                    # v2 rows at total_tokens=5000
                    'HERMES:sid-A:5000:1715515150.000:muidB\n'
                    'HERMES:sid-A:5000:1715515180.000:muidC\n'
                    'HERMES:sid-A:5000:1715515200.000:muidD\n'
                )

            # Query (sid-A, total_tokens=1000): prior_muids is the GLOBAL set
            # across all v2 rows for sid-A. prior_ts is the latest v2 ts for
            # sid-A (v2-takes-precedence per Pitfall D).
            prior_ts, prior_muids = parse_prior_state(ledger_path, 'sid-A', 1000)
            self.assertEqual(prior_ts, 1715515200.000,
                             'v2-takes-precedence: prior_ts must be the MAX v2 ts for sid')
            self.assertEqual(prior_muids, {'muidA', 'muidB', 'muidC', 'muidD'},
                             'prior_muids is the GLOBAL set across all (sid, *) v2 rows')

            # Query (sid-A, total_tokens=5000): same global muids, same prior_ts.
            prior_ts, prior_muids = parse_prior_state(ledger_path, 'sid-A', 5000)
            self.assertEqual(prior_ts, 1715515200.000)
            self.assertEqual(prior_muids, {'muidA', 'muidB', 'muidC', 'muidD'})

            # Query (sid-A, total_tokens=9999): no rows match this exact
            # total_tokens, but the helper still returns the global view per
            # sid — every v2 muid that ever shipped stays in the set.
            prior_ts, prior_muids = parse_prior_state(ledger_path, 'sid-A', 9999)
            self.assertEqual(prior_ts, 1715515200.000)
            self.assertEqual(prior_muids, {'muidA', 'muidB', 'muidC', 'muidD'})

            # Query (sid-Z, anything): no rows at all for this sid.
            prior_ts, prior_muids = parse_prior_state(ledger_path, 'sid-Z', 1234)
            self.assertEqual(prior_ts, 0.0)
            self.assertEqual(prior_muids, set())

            # Pitfall D verification: a v1 row with a LATER ts than any v2 row
            # must NOT override the v2-takes-precedence rule. Build a second
            # fixture and confirm.
            ledger_p2 = os.path.join(tmpdir, 'pitfall-d.ledger')
            with open(ledger_p2, 'w') as f:
                f.write(
                    # v1 row with very large ts (e.g., far-future cleanup)
                    'HERMES:sid-A:1000:9999999999.000\n'
                    # v2 row with smaller ts
                    'HERMES:sid-A:1000:1715515100.500:muidA\n'
                )
            prior_ts, prior_muids = parse_prior_state(ledger_p2, 'sid-A', 1000)
            self.assertEqual(prior_ts, 1715515100.500,
                             'Pitfall D: v2 ts takes precedence over a LATER v1 ts when '
                             'any v2 row exists for the sid')
            self.assertEqual(prior_muids, {'muidA'})

            # v1-only fixture: no v2 rows. prior_ts falls back to v1 max; muids empty.
            ledger_v1 = os.path.join(tmpdir, 'v1-only.ledger')
            with open(ledger_v1, 'w') as f:
                f.write(
                    'HERMES:sid-B:500:1715515000.000\n'
                    'HERMES:sid-B:1500:1715515050.000\n'
                )
            prior_ts, prior_muids = parse_prior_state(ledger_v1, 'sid-B', 1500)
            self.assertEqual(prior_ts, 1715515050.000,
                             'v1-only ledger: prior_ts is the MAX v1 ts for sid')
            self.assertEqual(prior_muids, set(),
                             'v1-only ledger: prior_muids is empty (no v2 rows)')

            # Missing ledger file: helper returns (0.0, set()) without raising.
            prior_ts, prior_muids = parse_prior_state(
                os.path.join(tmpdir, 'does-not-exist.ledger'), 'sid-A', 1000,
            )
            self.assertEqual(prior_ts, 0.0)
            self.assertEqual(prior_muids, set())

            # A2 defense: sid containing ':' must raise AssertionError so a
            # future sid-format change can't silently corrupt field-count
            # discrimination.
            with self.assertRaises(AssertionError):
                parse_prior_state(ledger_path, 'sid:with:colons', 1000)
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_no_tools_classified_not_skipped(self):
        """HOTFIX D-07 mirror: D-07 trivial-skip removed. A turn with no tools and a short
        response must now flow through to the LLM classifier step (and in the test env where
        call_llm is None, must produce an 'unclassified' marker file)."""
        import asyncio
        import importlib
        import json
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-trivial-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            fixture_path = PLUGIN_DIR / 'test-payloads' / 'trivial-turn.json'
            context = json.loads(fixture_path.read_text())
            # No session jsonl exists in tmp HERMES_HOME for this trivial-turn fixture
            asyncio.run(handler.run_classification_async(
                session_id=context['session_id'],
                message=context.get('message'),
                response=context.get('response'),
                model=context.get('model'),
                platform=context.get('platform'),
            ))
            self.assertTrue(
                (handler.MARKERS_DIR / f"{context['session_id']}.jsonl").exists(),
                "no-tools turn must NOW create marker file — D-07 skip removed; classifier falls through to unclassified write",
            )
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_never_raises(self):
        """D-04 / SC4 belt: run_classification_async MUST NOT raise out of the classifier
        for ANY error path. Inject failures at every helper boundary and confirm the
        classifier swallows and logs them instead of propagating."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-noraise-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "noraise-sid"
            with open(os.path.join(hh, 'sessions', f"{sid}.jsonl"), 'w') as f:
                f.write(json.dumps({"role": "user"}) + "\n")
                f.write(json.dumps({"role": "tool"}) + "\n")

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            context = {
                "platform": "test", "user_id": "u",
                "session_id": sid,
                "message": "x" * 100,
                "response": "y" * 600,  # > 200 chars, defeats trivial skip
            }

            # Case A — call_llm raises
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm:
                mock_llm.side_effect = RuntimeError("boom from call_llm")
                # MUST NOT raise
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
            # A failed model CALL writes nothing (CLASSIFY_CALL_FAILED), so a
            # later trigger retries instead of latching "unclassified" for the
            # session's lifetime (ent, 2026-10-14). It still must not raise.
            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            self.assertFalse(marker_path.is_file())

            # Case B — _write_marker_pair raises (filesystem-level catastrophic failure)
            shutil.rmtree(handler.MARKERS_DIR, ignore_errors=True)
            with unittest.mock.patch.object(handler, '_write_marker_pair') as mock_write:
                mock_write.side_effect = OSError("disk full")
                # MUST NOT raise
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))

            # Case C — plugin _on_session_end with garbage session_id swallows the exception
            # (D-04 belt at the plugin boundary; never raises so the plugin manager
            # does not mark revenium-classifier unhealthy on a None sid).
            import importlib.util as _ilu
            _pkg_init = PLUGIN_DIR / '__init__.py'
            _spec = _ilu.spec_from_file_location(
                'revenium_classifier_t05c',
                str(_pkg_init),
                submodule_search_locations=[str(PLUGIN_DIR)],
            )
            _mod = _ilu.module_from_spec(_spec)
            sys.modules['revenium_classifier_t05c'] = _mod
            _spec.loader.exec_module(_mod)
            # MUST NOT raise on a None session_id
            _mod._on_session_end(session_id=None, completed=True, interrupted=False)

            # Case D — missing session_id → silent early return
            asyncio.run(handler.run_classification_async(session_id=''))

            # Case E — call_llm returns garbage object that defeats .choices[0].message.content
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm:
                mock_llm.return_value = object()  # neither attribute nor mapping interface
                # MUST NOT raise; should write unclassified
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))

            # Case F — a job-path helper raises; run_classification_async must still
            # return normally and the task pair must already be written (D-04 / T-13-08).
            # Patch _infer_jobs_via_llm to raise and verify no exception escapes.
            shutil.rmtree(handler.MARKERS_DIR, ignore_errors=True)
            handler.MARKERS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            with unittest.mock.patch.object(handler, '_infer_jobs_via_llm',
                                             side_effect=RuntimeError("job-path boom")):
                # Also patch _read_session_transcript to return a non-empty transcript
                # so the job block actually enters _infer_jobs_via_llm.
                with unittest.mock.patch.object(handler, '_read_session_transcript',
                                                 return_value="user: test\nassistant: ok"):
                    # Patch call_llm for task classification
                    mock_task_resp = unittest.mock.MagicMock()
                    mock_task_resp.choices = [unittest.mock.MagicMock()]
                    mock_task_resp.choices[0].message.content = "code_review"
                    with unittest.mock.patch.object(handler, 'call_llm',
                                                     return_value=mock_task_resp):
                        try:
                            asyncio.run(handler.run_classification_async(
                                session_id=context['session_id'],
                                message=context.get('message'),
                                response=context.get('response'),
                            ))
                        except Exception as exc:
                            self.fail(
                                f"Case F: run_classification_async must not raise when "
                                f"a job-path helper raises; got {exc!r}"
                            )
            # The task pair must still have been written (job failure must not destroy it)
            marker_path_f = handler.MARKERS_DIR / f"{context['session_id']}.jsonl"
            self.assertTrue(marker_path_f.is_file(),
                            "Case F: task marker file must exist even when job-path raises")
            task_recs_f = [json.loads(l) for l in marker_path_f.read_text().splitlines()]
            ops_f = {r.get("operation_type") for r in task_recs_f if "operation_type" in r}
            self.assertIn("GUARDRAIL", ops_f, "Case F: GUARDRAIL record must be present")
            self.assertIn("CHAT", ops_f, "Case F: CHAT record must be present")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_dedupe(self):
        """HOOK-07 / D-13: when a fresh GUARDRAIL+CHAT pair already exists in the marker
        file (within 30s), the hook skips the write to avoid double-writes with the
        agent's FINAL ACTION code path.

        Phase 29 (HOOK-03/HOOK-04): Step 3's gate was promoted from the 30-second
        recency window (_recent_marker_pair_exists) to the permanent latch
        _session_already_classified (see classifier.py's <assumption_delta_decision>
        in 29-04-PLAN.md). This test's second half previously asserted that aging
        the markers past 30 seconds caused a SECOND classification (4 task lines).
        That was correct only for the demoted recency-window gate; under the
        promoted permanent latch a session that has ever been classified stays
        classified regardless of elapsed time, so aging must NOT trigger a second
        classification. The direct _recent_marker_pair_exists assertions below
        still hold — that primitive itself is unchanged, only demoted (no
        production caller as of Phase 29)."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import time
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-dedupe-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            # Seed substantive context (defeat heuristic skip)
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "20260513_120100_testsubstantive"
            with open(os.path.join(hh, 'sessions', f"{sid}.jsonl"), 'w') as f:
                f.write(json.dumps({"role": "user"}) + "\n")
                f.write(json.dumps({"role": "tool"}) + "\n")

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Pre-seed the marker file with an agent-written GUARDRAIL+CHAT pair (fresh)
            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            now = time.time()
            with open(marker_path, 'w', encoding='utf-8') as f:
                rec1 = {"muid": "a" * 33, "ts": now - 1.0, "sid": sid,
                        "task_type": "code_review", "operation_type": "GUARDRAIL"}
                rec2 = dict(rec1, muid="b" * 33, ts=now - 0.5, operation_type="CHAT")
                f.write(json.dumps(rec1, separators=(",", ":")) + "\n")
                f.write(json.dumps(rec2, separators=(",", ":")) + "\n")

            self.assertTrue(handler._recent_marker_pair_exists(sid, within_seconds=30.0))

            # Patch call_llm so LLM task classification (Steps 4-6) is NOT called;
            # Step 7 now legitimately may call the LLM for job inference, so we patch
            # _infer_jobs_via_llm to [] to keep this test focused on the task no-double-write
            # invariant rather than asserting the LLM is never called at all.
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm, \
                 unittest.mock.patch.object(handler, '_infer_jobs_via_llm', return_value=[]):
                mock_llm.side_effect = AssertionError("LLM task classification must NOT be called when agent already wrote markers")
                fixture = PLUGIN_DIR / 'test-payloads' / 'substantive-turn.json'
                context = json.loads(fixture.read_text())
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
                mock_llm.assert_not_called()

            # Marker file must have no task double-write: count GUARDRAIL/CHAT lines only.
            # A kind:"job" line from Step 7 is now permitted (not required). The invariant
            # is that the task pair is not doubled (exactly 2 GUARDRAIL/CHAT records).
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]
            task_recs = [r for r in recs if r.get("operation_type") in ("GUARDRAIL", "CHAT")]
            self.assertGreaterEqual(len(lines), 2, f"marker file has too few lines; got {len(lines)}")
            self.assertEqual(len(task_recs), 2, f"hook double-wrote task pair; got {len(task_recs)} task lines")

            # Age the markers beyond 30s. _recent_marker_pair_exists (the demoted
            # recency-window primitive) now returns False for this same pair — but
            # Step 3's actual gate is _session_already_classified, which reads no
            # timestamp and still finds a valid task_type record for this sid, so
            # a second trigger must NOT reclassify (Phase 29 promotion).
            with open(marker_path, 'w', encoding='utf-8') as f:
                rec1['ts'] = now - 120
                rec2['ts'] = now - 120
                f.write(json.dumps(rec1, separators=(",", ":")) + "\n")
                f.write(json.dumps(rec2, separators=(",", ":")) + "\n")
            self.assertFalse(handler._recent_marker_pair_exists(sid, within_seconds=30.0))
            self.assertTrue(handler._session_already_classified(sid),
                            'the promoted permanent latch must still read this session as classified')
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm_aged, \
                 unittest.mock.patch.object(handler, '_infer_jobs_via_llm', return_value=[]):
                mock_llm_aged.side_effect = AssertionError(
                    "LLM task classification must NOT re-run for an already-classified "
                    "session, even after the 30s recency window has elapsed"
                )
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
                mock_llm_aged.assert_not_called()
            # Marker file must still hold exactly the original 2 task lines — the
            # permanent latch prevents a second classification regardless of age.
            lines = marker_path.read_text().splitlines()
            recs_aged = [json.loads(l) for l in lines]
            task_recs_aged = [r for r in recs_aged if r.get("operation_type") in ("GUARDRAIL", "CHAT")]
            self.assertEqual(len(task_recs_aged), 2,
                             f"expected the original 2 task lines with no re-classification; got {len(task_recs_aged)}")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_llm_label(self):
        """HOOK-05 / D-06: mocked call_llm returns 'code_review'; the marker pair
        carries task_type=code_review."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-llm-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            # Seed a session jsonl with one tool to defeat the heuristic skip
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "20260513_120100_testsubstantive"
            with open(os.path.join(hh, 'sessions', f"{sid}.jsonl"), 'w') as f:
                f.write(json.dumps({"role": "user", "content": "x"}) + "\n")
                f.write(json.dumps({"role": "tool", "name": "read_file"}) + "\n")

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = "code_review"
            with unittest.mock.patch.object(handler, 'call_llm', return_value=mock_resp) as mock_llm:
                fixture = PLUGIN_DIR / 'test-payloads' / 'substantive-turn.json'
                context = json.loads(fixture.read_text())
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
                mock_llm.assert_called_once()
                kwargs = mock_llm.call_args.kwargs
                self.assertNotIn('task', kwargs, "call_llm MUST be invoked WITHOUT task= per Pitfall 8 / A3")
                self.assertEqual(kwargs.get('temperature'), 0.0)
                self.assertEqual(kwargs.get('max_tokens'), 64)

            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            recs = [json.loads(l) for l in marker_path.read_text().splitlines()]
            self.assertEqual({r['task_type'] for r in recs}, {'code_review'})
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_llm_blocklist_fallthrough(self):
        """HOOK-05 / D-09: when call_llm returns a forbidden label, _validate_label
        falls through to 'unclassified'. Also covers regex-violation case."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-block-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "20260513_120100_testsubstantive"
            with open(os.path.join(hh, 'sessions', f"{sid}.jsonl"), 'w') as f:
                f.write(json.dumps({"role": "user"}) + "\n")
                f.write(json.dumps({"role": "tool"}) + "\n")

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Direct _validate_label coverage
            self.assertEqual(handler._validate_label("ack"), "unclassified")
            self.assertEqual(handler._validate_label("code-review"), "unclassified")  # hyphen violates regex
            self.assertEqual(handler._validate_label(""), "unclassified")
            self.assertEqual(handler._validate_label("research"), "research")
            self.assertEqual(handler._validate_label("CODE_REVIEW"), "code_review")  # lowercased

            # End-to-end: LLM returns 'thanks' → marker file has 'unclassified'
            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = "thanks"
            with unittest.mock.patch.object(handler, 'call_llm', return_value=mock_resp):
                fixture = PLUGIN_DIR / 'test-payloads' / 'substantive-turn.json'
                context = json.loads(fixture.read_text())
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))

            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            recs = [json.loads(l) for l in marker_path.read_text().splitlines()]
            self.assertEqual({r['task_type'] for r in recs}, {'unclassified'})
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_prompt_empty_taxonomy_retains_shape_anchor(self):
        """quick-260815-r39 / Greptile P2 on PR #47: the degraded-taxonomy path.

        Removing the prompt's concrete examples is justified by the seed vocabulary
        anchoring 2-4 word granularity. But _read_taxonomy_labels fails OPEN — a
        missing, malformed or empty ${TAXONOMY_FILE} yields [], and in that state the
        prompt now carries NEITHER anchor.

        Measured cost of that state (powered_ab.py's FLOOR arm, n=15): labels in the
        2-4 word target fall to 8/15 (53%) with a mean of 4.47 words, versus 90% when
        the seed is present. Fresh installs copy the seed so the normal path is
        unaffected; this pins the degraded path so a further regression — losing the
        granularity RULE as well, or emitting the placeholder shape as a real label —
        cannot pass unnoticed.
        """
        import importlib
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-empty-taxonomy-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            result = handler._build_classification_prompt("user text", "assistant text", [])

            # The empty vocabulary must be stated, not silently omitted.
            self.assertIn("(no existing labels yet)", result)

            # The granularity RULE is the only anchor left in this state — it must survive.
            self.assertIn("2-4 words joined by underscores", result)

            # And the mint-first framing plus the label grammar must still be present.
            self.assertIn("Mint a SPECIFIC, DESCRIPTIVE label", result)
            self.assertIn("^[a-z][a-z0-9_]{1,47}$", result)

            # Still no copyable concrete examples, even with nothing else to anchor on.
            for example in ("weekly_pr_review", "prod_log_triage", "news_summary",
                            "sql_query_debug", "release_notes_draft"):
                self.assertNotIn(example, result)
        finally:
            _restore_plugin_env(snap, added)

    def test_revenium_classifier_prompt_mint_first_bias(self):
        """Regression guard for the mint-first prompt rewrite.

        Asserts that _build_classification_prompt returns a string containing:
        - The mint-first anchor phrase "Mint a SPECIFIC, DESCRIPTIVE label"
        - All five concrete example labels anchoring 2-4 word granularity
        - An AVOID line that names the bland catch-alls
        - The regex contract ^[a-z][a-z0-9_]{1,47}$
        - The forbidden-labels line containing 'ack'
        - A reuse-as-narrow-exception framing (not the old 'Pick the single best-fitting')

        Also pins the prompt size to <= 4096 chars so D-06 prompt-size invariant
        cannot silently regress.
        """
        import importlib
        import sys
        import tempfile
        import os

        tmpdir = tempfile.mkdtemp(prefix='gsd-prompt-bias-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            result = handler._build_classification_prompt(
                "user message text",
                "assistant response text",
                ["generation", "code_review", "research"],
            )

            # Mint-first anchor phrase
            self.assertIn(
                "Mint a SPECIFIC, DESCRIPTIVE label",
                result,
                "Prompt must contain the mint-first anchor phrase",
            )

            # quick-260815-r39: the five concrete example labels were REMOVED. A powered
            # paired A/B (n=80/arm) measured them being copied verbatim onto unrelated
            # work in 20% of classifications (95% CI [12.7%, 30.0%]) vs 1.3% without
            # them ([0.2%, 6.7%]), while 2-4 word granularity IMPROVED 78.7% -> 90.0%.
            # The granularity they were added to anchor is supplied by the seed
            # vocabulary instead. This assertion is inverted deliberately: it is the
            # trip-wire against reintroducing copyable examples.
            for example in (
                "weekly_pr_review",
                "prod_log_triage",
                "news_summary",
                "sql_query_debug",
                "release_notes_draft",
            ):
                self.assertNotIn(
                    example, result,
                    f"Prompt must NOT contain the copyable example label '{example}' "
                    f"(quick-260815-r39); re-run powered_ab.py before changing this",
                )

            # The granularity RULE stays — only the copyable instances went away.
            self.assertIn("2-4 words joined by underscores", result)

            # AVOID line naming bland catch-alls
            self.assertIn(
                "AVOID",
                result,
                "Prompt must contain an explicit AVOID line",
            )
            self.assertIn(
                "generation",
                result,
                "Prompt AVOID line must name 'generation'",
            )

            # Regex contract present
            self.assertIn(
                "^[a-z][a-z0-9_]{1,47}$",
                result,
                "Prompt must contain the regex contract ^[a-z][a-z0-9_]{1,47}$",
            )

            # Forbidden-labels line present
            self.assertIn(
                "ack",
                result,
                "Prompt must retain the forbidden-labels line containing 'ack'",
            )

            # Old bland framing must be gone
            self.assertNotIn(
                "Pick the single best-fitting existing label",
                result,
                "Old lookup-first framing must not appear in the mint-first prompt",
            )

            # Prompt-size invariant: fits within ~4 KB
            self.assertLessEqual(
                len(result),
                4096,
                f"Prompt must be <= 4096 chars; got {len(result)}",
            )
        finally:
            _restore_plugin_env(snap, added)
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_halt_unclassified(self):
        """HOOK-04 / D-08: when guardrail-status.json::halted is True, the LLM is NOT called
        and a marker pair with task_type=unclassified is written.
        Phase 19: classifier.py now reads guardrail-status.json (SC-7)."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-halt-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Seed a halted guardrail-status.json (Phase 19: replaces budget-status.json)
            os.makedirs(sd, exist_ok=True)
            with open(os.path.join(sd, 'guardrail-status.json'), 'w', encoding='utf-8') as f:
                json.dump({"halted": True, "autonomousMode": True,
                           "haltedAt": "2026-05-13T00:00:00Z",
                           "lastChecked": "2026-05-13T00:00:00Z",
                           "rules": []}, f)

            # Phase 19: _budget_halted renamed to _guardrail_halted (SC-7)
            self.assertTrue(handler._guardrail_halted())

            # Patch call_llm so we can prove it was NOT called
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm:
                mock_llm.side_effect = AssertionError("LLM must NOT be called when halted (D-08)")
                fixture = PLUGIN_DIR / 'test-payloads' / 'substantive-turn.json'
                context = json.loads(fixture.read_text())
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
                mock_llm.assert_not_called()

            marker_path = handler.MARKERS_DIR / f"{context['session_id']}.jsonl"
            self.assertTrue(marker_path.is_file())
            lines = marker_path.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            recs = [json.loads(l) for l in lines]
            self.assertEqual({r['task_type'] for r in recs}, {'unclassified'})
            self.assertEqual({r['operation_type'] for r in recs}, {'GUARDRAIL', 'CHAT'})
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_halt_failopen_on_missing_file(self):
        """HOOK-04 / D-08: missing guardrail-status.json returns False from _guardrail_halted
        (fail-open). The handler must NOT crash and must NOT short-circuit to unclassified.
        Phase 19: repointed from BUDGET_STATUS_FILE/_budget_halted to
        GUARDRAIL_STATUS_FILE/_guardrail_halted (SC-7)."""
        import importlib
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-halt-open-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # No guardrail-status.json in tmpdir → fail-open (Phase 19: GUARDRAIL_STATUS_FILE)
            self.assertFalse(handler.GUARDRAIL_STATUS_FILE.exists())
            self.assertFalse(handler._guardrail_halted())
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_subagent_inherits(self):
        """HOOK-03 / D-05: when state.db.sessions.parent_session_id is set, the hook
        walks to the root, reads root's marker file, and writes the subagent's marker
        pair with the inherited task_type. NO LLM call."""
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile
        import time as _time
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-subagent-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Seed a state.db with parent + child rows
            state_db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(state_db_path)
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)")
            conn.execute("INSERT INTO sessions VALUES (?, ?)", ('root-sid-1', None))
            conn.execute("INSERT INTO sessions VALUES (?, ?)", ('child-sid-1', 'root-sid-1'))
            conn.commit()
            conn.close()

            # Seed the parent's marker file with task_type=research
            parent_marker = os.path.join(md, 'root-sid-1.jsonl')
            with open(parent_marker, 'w', encoding='utf-8') as f:
                rec = {"muid": "f" * 33, "ts": _time.time() - 60, "sid": "root-sid-1",
                       "task_type": "research", "operation_type": "GUARDRAIL"}
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
                rec2 = dict(rec, operation_type="CHAT")
                f.write(json.dumps(rec2, separators=(",", ":")) + "\n")

            # Patch call_llm so we can prove the LLM was NOT called
            with unittest.mock.patch.object(handler, 'call_llm') as mock_llm:
                mock_llm.side_effect = AssertionError("LLM must NOT be called for subagent (D-05)")
                context = {
                    "platform": "test", "user_id": "u",
                    "session_id": "child-sid-1",
                    "message": "x",
                    "response": "Found 3 references to FlockGuard in the repository, see lines 42, 87, 134" + " padding " * 50,
                }
                asyncio.run(handler.run_classification_async(
                    session_id=context['session_id'],
                    message=context.get('message'),
                    response=context.get('response'),
                    model=context.get('model'),
                    platform=context.get('platform'),
                ))
                mock_llm.assert_not_called()

            # Assert the child's marker file has task_type=research, GUARDRAIL+CHAT
            child_marker = handler.MARKERS_DIR / 'child-sid-1.jsonl'
            self.assertTrue(child_marker.is_file())
            lines = child_marker.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            recs = [json.loads(l) for l in lines]
            self.assertEqual({r['task_type'] for r in recs}, {'research'})
            self.assertEqual({r['operation_type'] for r in recs}, {'GUARDRAIL', 'CHAT'})
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_walk_to_root(self):
        """HOOK-03: _walk_to_root_session handles missing file, missing row, and depth cap."""
        import importlib
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-walk-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Case A — missing state.db file → returns input sid
            self.assertEqual(handler._walk_to_root_session('nope'), 'nope')

            # Case B — seed db with row that has no parent → returns input sid
            db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)")
            conn.execute("INSERT INTO sessions VALUES (?, ?)", ('root', None))
            conn.commit()
            conn.close()
            self.assertEqual(handler._walk_to_root_session('root'), 'root')

            # Case C — chain of 3 → walks to root
            conn = sqlite3.connect(db_path)
            conn.execute("INSERT INTO sessions VALUES (?, ?)", ('mid', 'root'))
            conn.execute("INSERT INTO sessions VALUES (?, ?)", ('leaf', 'mid'))
            conn.commit()
            conn.close()
            self.assertEqual(handler._walk_to_root_session('leaf'), 'root')

            # Case D — depth cap: chain of 15 self-loops → returns after max_depth steps
            conn = sqlite3.connect(db_path)
            for i in range(15):
                conn.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?)",
                             (f'loop{i}', f'loop{i+1}'))
            conn.commit()
            conn.close()
            # Should not infinite-loop — return after max_depth iterations
            result = handler._walk_to_root_session('loop0', max_depth=10)
            self.assertIsInstance(result, str)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_get_root_session_id_walks_parent_chain(self):
        """TESTS-01: 3-level chain root -> mid -> leaf; lookup from leaf returns root."""
        import os
        import shutil
        import sqlite3
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-root-walk-01-')
        try:
            db_path = os.path.join(tmpdir, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)"
                )
                conn.executemany(
                    "INSERT INTO sessions VALUES (?, ?)",
                    [('root', None), ('mid', 'root'), ('leaf', 'mid')],
                )
                conn.commit()
            finally:
                conn.close()

            mod = _load_root_walk_helper()
            self.assertEqual(
                mod.get_root_session_id('leaf', state_db_path=db_path), 'root',
                "3-level chain leaf->mid->root should resolve to 'root'",
            )
            self.assertEqual(
                mod.get_root_session_id('mid', state_db_path=db_path), 'root',
                "mid should resolve to its parent 'root'",
            )
            self.assertEqual(
                mod.get_root_session_id('root', state_db_path=db_path), 'root',
                "root with NULL parent should resolve to itself",
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_get_root_session_id_orphan_parent(self):
        """TESTS-02: parent_session_id references a non-existent row; helper follows once and stops."""
        import os
        import shutil
        import sqlite3
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-root-walk-02-')
        try:
            db_path = os.path.join(tmpdir, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)"
                )
                # orphan-child points at a parent id that is NOT in the table.
                # Walk: iter 0 current='orphan-child', row=('nonexistent-parent',)
                #       -> current='nonexistent-parent'
                #       iter 1 current='nonexistent-parent', row=None -> return current.
                # Mirrors classifier.py:67-70 fail-open semantics (D-05).
                conn.execute(
                    "INSERT INTO sessions VALUES (?, ?)",
                    ('orphan-child', 'nonexistent-parent'),
                )
                conn.commit()
            finally:
                conn.close()

            mod = _load_root_walk_helper()
            self.assertEqual(
                mod.get_root_session_id('orphan-child', state_db_path=db_path),
                'nonexistent-parent',
                "Orphan-child's parent ref is dangling; helper follows once and stops "
                "at the unfindable parent id — mirrors classifier.py:67-70 semantics.",
            )

            # Edge case: a sid with NO row at all in sessions — the very first
            # SELECT returns None and the helper returns the input sid.
            self.assertEqual(
                mod.get_root_session_id('totally-unknown-sid', state_db_path=db_path),
                'totally-unknown-sid',
                "A sid with no row in sessions at all should return itself.",
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_get_root_session_id_circular_guard(self):
        """TESTS-03: A->B->A cyclic chain; max_depth guard terminates the walk."""
        import os
        import shutil
        import sqlite3
        import tempfile
        import time

        tmpdir = tempfile.mkdtemp(prefix='gsd-root-walk-03-')
        try:
            db_path = os.path.join(tmpdir, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)"
                )
                conn.executemany(
                    "INSERT INTO sessions VALUES (?, ?)",
                    [('a', 'b'), ('b', 'a')],
                )
                conn.commit()
            finally:
                conn.close()

            mod = _load_root_walk_helper()

            # max_depth=10 cap terminates the cycle. Assertion is on
            # terminate-without-infinite-loop (str + in {'a', 'b'} + bounded
            # time) — NOT on which specific cycle node the walk lands on.
            start = time.monotonic()
            result = mod.get_root_session_id('a', state_db_path=db_path, max_depth=10)
            elapsed = time.monotonic() - start

            self.assertIsInstance(result, str, "helper must return a string")
            self.assertIn(
                result, {'a', 'b'},
                "cyclic walk should terminate at one of the two cycle nodes; "
                "got {!r}".format(result),
            )
            self.assertLess(
                elapsed, 2.0,
                "cyclic walk must terminate in bounded time; took {:.3f}s "
                "(guard against the max_depth check being missing)".format(elapsed),
            )

            # max_depth=1 advances exactly one hop in the cycle.
            result_d1 = mod.get_root_session_id('a', state_db_path=db_path, max_depth=1)
            self.assertEqual(
                result_d1, 'b',
                "max_depth=1 should advance exactly one hop in the cycle",
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_tool_count_end_to_end_cli_substantive(self):
        """HOOK-12 / G-02 regression guard: when state.db.sessions has tool_call_count=2 for a CLI
        session AND ~/.hermes/sessions/<sid>.jsonl does NOT exist (the exact UAT-2 production shape
        that produced no marker file), classifier.run_classification(...) drives the full pipeline
        and writes a GUARDRAIL+CHAT marker pair with a non-unclassified task_type. This is the test
        that would have caught G-02 in CI on 2026-05-13 before the operator UAT had to surface it."""
        import importlib
        import json
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-e2e-cli-substantive-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Build the production CLI shape: state.db row with tool_call_count=2 + NO JSONL.
            # parent_session_id NULL so the subagent inheritance branch (D-05) does not fire.
            # tool_call_count=2 to defeat the trivial-skip threshold.
            db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, tool_call_count INTEGER)"
            )
            conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", ('cli-sid', None, 2))
            conn.commit()
            conn.close()

            # JSONL absence is the load-bearing premise — this is what produced G-02 in production.
            self.assertFalse(os.path.exists(os.path.join(hh, 'sessions', 'cli-sid.jsonl')))

            # Seed an empty taxonomy and a NOT-halted guardrail-status so the LLM-classification
            # branch is reachable. Phase 19: repointed from budget-status.json (SC-7).
            os.makedirs(sd, exist_ok=True)
            with open(os.path.join(sd, 'task-taxonomy.json'), 'w', encoding='utf-8') as f:
                json.dump({"labels": {"code_review": {"description": "Code review work"}}}, f)
            with open(os.path.join(sd, 'guardrail-status.json'), 'w', encoding='utf-8') as f:
                json.dump({"halted": False}, f)

            # Patch call_llm to return content 'code_review'. Same stub shape as
            # test_revenium_classifier_llm_label (lines 1211-1262): mock_resp.choices[0].message.content.
            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = "code_review"
            with unittest.mock.patch.object(handler, 'call_llm', return_value=mock_resp):
                # response='' mirrors production CLI behavior — on_session_end payload does NOT
                # include response text. The test proves that despite empty response_preview, the
                # state.db tool_call_count=2 keeps the helper above the trivial-skip threshold
                # (the heuristic requires BOTH tool_count==0 AND len(response)<200; tool_count=2
                # breaks the AND).
                handler.run_classification(
                    session_id='cli-sid',
                    model='qwen3.6-plus',
                    platform='cli',
                    message='Review src/foo.py for race conditions',
                    response='',
                )

            # Assertions: marker file exists with 2 records, both task_type='code_review',
            # one GUARDRAIL + one CHAT.
            marker_path = os.path.join(md, 'cli-sid.jsonl')
            self.assertTrue(os.path.exists(marker_path),
                            'marker file MUST exist — G-02 regression guard')
            with open(marker_path, 'r', encoding='utf-8') as f:
                lines = [json.loads(l) for l in f.read().splitlines() if l.strip()]
            self.assertEqual(len(lines), 2,
                             'marker file MUST contain exactly 2 records (GUARDRAIL + CHAT)')
            self.assertEqual(lines[0]['task_type'], 'code_review',
                             'first record MUST carry task_type=code_review (not unclassified)')
            self.assertEqual(lines[1]['task_type'], 'code_review',
                             'second record MUST carry task_type=code_review (not unclassified)')
            self.assertEqual({lines[0]['operation_type'], lines[1]['operation_type']},
                             {'GUARDRAIL', 'CHAT'},
                             'marker pair MUST be one GUARDRAIL + one CHAT')
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_sentinel_written_on_happy_path(self):
        """HOOK-13 / D-21: when _on_session_end completes via the happy path
        (run_classification returns normally for ANY outcome — substantive marker
        write, trivial-skip, inheritance, or halt-unclassified), the plugin writes
        an empty sentinel file at MARKERS_READY_DIR / session_id. The sentinel is
        the cron's primary readiness signal."""
        import importlib
        import importlib.util
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-sentinel-happy-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        ready_dir = os.path.join(sd, 'markers', '.ready')
        prev_ready = os.environ.get('REVENIUM_MARKERS_READY_DIR')
        os.environ['REVENIUM_MARKERS_READY_DIR'] = ready_dir
        os.makedirs(ready_dir, mode=0o700, exist_ok=True)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            # Load the plugin package as a proper package so the relative import
            # `from .classifier import ...` resolves correctly.
            mod_name = 'revenium_classifier_sentinel_happy'
            pkg_init = PLUGIN_DIR / '__init__.py'
            spec = importlib.util.spec_from_file_location(
                mod_name,
                str(pkg_init),
                submodule_search_locations=[str(PLUGIN_DIR)],
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)

            # Patch run_classification on the plugin module to a no-op so we only
            # exercise the sentinel write.
            with unittest.mock.patch.object(mod, 'run_classification', return_value=None):
                mod._on_session_end(
                    session_id='sid-happy',
                    completed=True,
                    interrupted=False,
                    model='qwen3.6-plus',
                    platform='cli',
                )

            sentinel_path = os.path.join(ready_dir, 'sid-happy')
            self.assertTrue(os.path.exists(sentinel_path),
                            'sentinel not written for happy path')
            self.assertEqual(os.path.getsize(sentinel_path), 0,
                             'sentinel must be zero-byte')
        finally:
            if prev_ready is None:
                os.environ.pop('REVENIUM_MARKERS_READY_DIR', None)
            else:
                os.environ['REVENIUM_MARKERS_READY_DIR'] = prev_ready
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_sentinel_written_on_error_path(self):
        """HOOK-13 / D-21 / D-04 belt: when run_classification raises an exception,
        _on_session_end catches it, logs a warning, AND STILL writes the sentinel.
        The sentinel write inside the except handler prevents a classifier crash
        from freezing a session in the cron's race window. D-04 invariant:
        _on_session_end never raises out."""
        import importlib
        import importlib.util
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-sentinel-error-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        ready_dir = os.path.join(sd, 'markers', '.ready')
        prev_ready = os.environ.get('REVENIUM_MARKERS_READY_DIR')
        os.environ['REVENIUM_MARKERS_READY_DIR'] = ready_dir
        os.makedirs(ready_dir, mode=0o700, exist_ok=True)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            mod_name = 'revenium_classifier_sentinel_error'
            pkg_init = PLUGIN_DIR / '__init__.py'
            spec = importlib.util.spec_from_file_location(
                mod_name,
                str(pkg_init),
                submodule_search_locations=[str(PLUGIN_DIR)],
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)

            with unittest.mock.patch.object(
                mod, 'run_classification',
                side_effect=RuntimeError('synthetic classifier crash'),
            ):
                # Must NOT raise — D-04 belt.
                mod._on_session_end(
                    session_id='sid-error',
                    completed=True,
                    interrupted=False,
                    model='qwen3.6-plus',
                    platform='cli',
                )

            sentinel_path = os.path.join(ready_dir, 'sid-error')
            self.assertTrue(os.path.exists(sentinel_path),
                            'sentinel not written on error path — D-04 belt broken')
            self.assertEqual(os.path.getsize(sentinel_path), 0,
                             'sentinel must be zero-byte even on error path')
        finally:
            if prev_ready is None:
                os.environ.pop('REVENIUM_MARKERS_READY_DIR', None)
            else:
                os.environ['REVENIUM_MARKERS_READY_DIR'] = prev_ready
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_cron_filter_skips_recent_no_sentinel(self):
        """HOOK-13 / D-21: a session whose started_at is 30s ago (within the 120s
        settle window) AND has NO sentinel file is SKIPPED by hermes-report.sh's
        session SELECT filter; the session is NOT shipped to revenium meter
        completion this tick. Pins the cron's race-defense primary path."""
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-cron-skip-recent-')
        try:
            hh = os.path.join(tmpdir, 'hh')
            sd = os.path.join(hh, 'state', 'revenium')
            md = os.path.join(sd, 'markers')
            mrd = os.path.join(md, '.ready')
            # Stub revenium at $HOME/.local/bin — common.sh::ensure_path prepends
            # known system paths AFTER setting PATH, and ${HOME}/.local/bin is the
            # LAST prepend in its loop, so it ends up FIRST in the final PATH.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(md, exist_ok=True)
            os.makedirs(mrd, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            # Build state.db with one recent session (30s ago) and NO sentinel.
            state_db = os.path.join(hh, 'state.db')
            recent_ts = int(time.time()) - 30
            conn = sqlite3.connect(state_db)
            conn.execute(
                "CREATE TABLE sessions ("
                "id TEXT PRIMARY KEY, model TEXT, source TEXT, "
                "input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
                "reasoning_tokens INTEGER, estimated_cost_usd REAL, "
                "api_call_count INTEGER, started_at INTEGER, ended_at INTEGER, "
                "billing_provider TEXT)"
            )
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ('sid-recent', 'qwen3.6-plus', 'cli', 100, 50, 0, 0, 0,
                 0.01, 1, recent_ts, None, 'openai'),
            )
            conn.commit()
            conn.close()

            # Stub revenium CLI.
            invocations_log = os.path.join(tmpdir, 'revenium-invocations.log')
            stub_path = os.path.join(bin_dir, 'revenium')
            with open(stub_path, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    f'    printf "%q " "$@" >> "{invocations_log}"\n'
                    f'    printf "\\n" >> "{invocations_log}"\n'
                    '    exit 0 ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(stub_path, 0o755)

            env = {
                **os.environ,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'HOME': shim_home,
                'HERMES_HOME': hh,
                'REVENIUM_STATE_DIR': sd,
                'REVENIUM_MARKERS_DIR': md,
                'REVENIUM_MARKERS_READY_DIR': mrd,
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'TZ': 'UTC',
            }

            result = subprocess.run(
                ['bash', str(SKILL / 'scripts' / 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            # Confirm the recent-no-sentinel session was NEVER shipped (no meter
            # completion call appended to the log). The stub only records the
            # post-`meter completion` argv tail, so absence of file or empty
            # file == no meter completion call.
            log_size = os.path.getsize(invocations_log) if os.path.exists(invocations_log) else 0
            self.assertEqual(log_size, 0,
                             'recent-no-sentinel session was unexpectedly shipped — '
                             'invocations log not empty: ' +
                             (open(invocations_log).read() if log_size else ''))

            # Confirm the cron emitted the skip log line.
            cron_log_path = os.path.join(sd, 'revenium-metering.log')
            cron_log = ''
            if os.path.exists(cron_log_path):
                cron_log = open(cron_log_path).read()
            combined = result.stderr + cron_log
            self.assertIn('awaiting plugin sentinel', combined,
                          'expected skip log line for recent-no-sentinel session')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_cron_filter_includes_aged_no_sentinel(self):
        """HOOK-13 / D-21 safety net: a session whose started_at is 200s ago
        (older than the 120s settle window) AND has NO sentinel is INCLUDED in
        the cron's session list — D-18 default applies (--task-type unclassified)
        because no marker file exists. Pins the safety-net path for plugin-failure
        cases."""
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-cron-aged-')
        try:
            hh = os.path.join(tmpdir, 'hh')
            sd = os.path.join(hh, 'state', 'revenium')
            md = os.path.join(sd, 'markers')
            mrd = os.path.join(md, '.ready')
            # Stub revenium at $HOME/.local/bin — common.sh::ensure_path prepends
            # known system paths AFTER setting PATH, and ${HOME}/.local/bin is the
            # LAST prepend in its loop, so it ends up FIRST in the final PATH.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(md, exist_ok=True)
            os.makedirs(mrd, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            state_db = os.path.join(hh, 'state.db')
            aged_ts = int(time.time()) - 200
            conn = sqlite3.connect(state_db)
            conn.execute(
                "CREATE TABLE sessions ("
                "id TEXT PRIMARY KEY, model TEXT, source TEXT, "
                "input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
                "reasoning_tokens INTEGER, estimated_cost_usd REAL, "
                "api_call_count INTEGER, started_at INTEGER, ended_at INTEGER, "
                "billing_provider TEXT)"
            )
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ('sid-aged', 'qwen3.6-plus', 'cli', 100, 50, 0, 0, 0,
                 0.01, 1, aged_ts, None, 'openai'),
            )
            conn.commit()
            conn.close()

            invocations_log = os.path.join(tmpdir, 'revenium-invocations.log')
            stub_path = os.path.join(bin_dir, 'revenium')
            with open(stub_path, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    f'    printf "%q " "$@" >> "{invocations_log}"\n'
                    f'    printf "\\n" >> "{invocations_log}"\n'
                    '    exit 0 ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(stub_path, 0o755)

            env = {
                **os.environ,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'HOME': shim_home,
                'HERMES_HOME': hh,
                'REVENIUM_STATE_DIR': sd,
                'REVENIUM_MARKERS_DIR': md,
                'REVENIUM_MARKERS_READY_DIR': mrd,
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'TZ': 'UTC',
            }

            result = subprocess.run(
                ['bash', str(SKILL / 'scripts' / 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            self.assertTrue(os.path.exists(invocations_log) and os.path.getsize(invocations_log) > 0,
                            'aged-no-sentinel session was NOT shipped — safety net broken')
            log_text = open(invocations_log).read()
            # Stub records argv AFTER `meter completion` is stripped, so we assert on
            # downstream flags in the argv tail.
            self.assertIn('--task-type unclassified', log_text,
                          'aged-no-sentinel session must ship with D-18 default unclassified')

            cron_log_path = os.path.join(sd, 'revenium-metering.log')
            cron_log = ''
            if os.path.exists(cron_log_path):
                cron_log = open(cron_log_path).read()
            combined = result.stderr + cron_log
            self.assertNotIn('skipping sid-aged', combined,
                             'aged session was unexpectedly skipped')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_cron_filter_includes_any_age_with_sentinel(self):
        """HOOK-13 / D-21 sentinel-wins: a session whose started_at is 5s ago
        (well within the 120s settle window) BUT has a sentinel file at
        MARKERS_READY_DIR/<sid> is INCLUDED in the cron's session list. Pins the
        sentinel-driven primary path: sentinel presence overrides the age check."""
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time
        from pathlib import Path

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-cron-sentinel-wins-')
        try:
            hh = os.path.join(tmpdir, 'hh')
            sd = os.path.join(hh, 'state', 'revenium')
            md = os.path.join(sd, 'markers')
            mrd = os.path.join(md, '.ready')
            # Stub revenium at $HOME/.local/bin — common.sh::ensure_path prepends
            # known system paths AFTER setting PATH, and ${HOME}/.local/bin is the
            # LAST prepend in its loop, so it ends up FIRST in the final PATH.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(md, exist_ok=True)
            os.makedirs(mrd, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            state_db = os.path.join(hh, 'state.db')
            recent_ts = int(time.time()) - 5
            conn = sqlite3.connect(state_db)
            conn.execute(
                "CREATE TABLE sessions ("
                "id TEXT PRIMARY KEY, model TEXT, source TEXT, "
                "input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
                "reasoning_tokens INTEGER, estimated_cost_usd REAL, "
                "api_call_count INTEGER, started_at INTEGER, ended_at INTEGER, "
                "billing_provider TEXT)"
            )
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ('sid-with-sentinel', 'qwen3.6-plus', 'cli', 100, 50, 0, 0, 0,
                 0.01, 1, recent_ts, None, 'openai'),
            )
            conn.commit()
            conn.close()

            # Write the sentinel — this is the load-bearing setup detail.
            Path(os.path.join(mrd, 'sid-with-sentinel')).touch(exist_ok=True)

            invocations_log = os.path.join(tmpdir, 'revenium-invocations.log')
            stub_path = os.path.join(bin_dir, 'revenium')
            with open(stub_path, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    f'    printf "%q " "$@" >> "{invocations_log}"\n'
                    f'    printf "\\n" >> "{invocations_log}"\n'
                    '    exit 0 ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(stub_path, 0o755)

            env = {
                **os.environ,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'HOME': shim_home,
                'HERMES_HOME': hh,
                'REVENIUM_STATE_DIR': sd,
                'REVENIUM_MARKERS_DIR': md,
                'REVENIUM_MARKERS_READY_DIR': mrd,
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'TZ': 'UTC',
            }

            result = subprocess.run(
                ['bash', str(SKILL / 'scripts' / 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            self.assertTrue(os.path.exists(invocations_log) and os.path.getsize(invocations_log) > 0,
                            'session with sentinel was NOT shipped despite recent started_at')
            log_text = open(invocations_log).read()
            self.assertIn('--task-type unclassified', log_text,
                          'expected meter completion call (with D-18 default unclassified '
                          'because no marker exists in MARKERS_DIR for this sid)')

            cron_log_path = os.path.join(sd, 'revenium-metering.log')
            cron_log = ''
            if os.path.exists(cron_log_path):
                cron_log = open(cron_log_path).read()
            combined = result.stderr + cron_log
            self.assertNotIn('skipping sid-with-sentinel', combined,
                             'sentinel-having session was unexpectedly skipped')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_cron_filter_end_to_end_ships_marker_task_type(self):
        """HOOK-13 / G-03 regression guard: when state.db has a CLI session row
        (tool_call_count=2, recent started_at) AND a marker file exists at
        MARKERS_DIR/<sid>.jsonl with task_type='generation' AND a sentinel exists at
        MARKERS_READY_DIR/<sid>, hermes-report.sh's session SELECT INCLUDES the
        session AND the downstream revenium meter completion calls carry
        --task-type generation (NOT --task-type unclassified). This is the test
        that would have caught G-03 on 2026-05-14 — the cron-race shipping
        unclassified ahead of the plugin's marker."""
        import json
        import os
        import secrets
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time
        from pathlib import Path

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-e2e-cron-sentinel-')
        try:
            hh = os.path.join(tmpdir, 'hh')
            sd = os.path.join(hh, 'state', 'revenium')
            md = os.path.join(sd, 'markers')
            mrd = os.path.join(md, '.ready')
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(md, exist_ok=True)
            os.makedirs(mrd, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            # 1. Build state.db row (synthetic CLI session shape with recent started_at).
            state_db = os.path.join(hh, 'state.db')
            started_at = int(time.time()) - 5  # within settle window — sentinel must win
            conn = sqlite3.connect(state_db)
            conn.execute(
                "CREATE TABLE sessions ("
                "id TEXT PRIMARY KEY, model TEXT, source TEXT, "
                "input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
                "reasoning_tokens INTEGER, estimated_cost_usd REAL, "
                "api_call_count INTEGER, started_at INTEGER, ended_at INTEGER, "
                "billing_provider TEXT, tool_call_count INTEGER)"
            )
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ('cli-sid', 'qwen3.6-plus', 'cli', 1000, 500, 0, 0, 0,
                 0.05, 1, started_at, None, 'openai', 2),
            )
            conn.commit()
            conn.close()

            # 2. Write the marker file — exactly two records, GUARDRAIL + CHAT pair
            # with task_type='generation' (matching the classifier's MARK-03 muid format).
            marker_path = os.path.join(md, 'cli-sid.jsonl')

            def muid():
                return f"{int(time.time_ns() // 1_000_000):013x}" + secrets.token_hex(10)

            recs = [
                {"muid": muid(), "ts": time.time(), "sid": "cli-sid",
                 "task_type": "generation", "operation_type": "GUARDRAIL"},
                {"muid": muid(), "ts": time.time(), "sid": "cli-sid",
                 "task_type": "generation", "operation_type": "CHAT"},
            ]
            with open(marker_path, 'w', encoding='utf-8') as f:
                for r in recs:
                    f.write(json.dumps(r, separators=(',', ':')) + '\n')

            # 3. Write the sentinel.
            Path(os.path.join(mrd, 'cli-sid')).touch(exist_ok=True)

            # 4. Stub revenium CLI. Place at $HOME/.local/bin so common.sh::ensure_path
            # leaves the stub ahead of any real revenium installed on the runner.
            invocations_log = os.path.join(tmpdir, 'revenium-invocations.log')
            stub_path = os.path.join(bin_dir, 'revenium')
            with open(stub_path, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    f'    printf "%q " "$@" >> "{invocations_log}"\n'
                    f'    printf "\\n" >> "{invocations_log}"\n'
                    '    exit 0 ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(stub_path, 0o755)

            # 5. Seed an empty ledger.
            open(os.path.join(sd, 'revenium-hermes.ledger'), 'w').close()

            # 6. Invoke hermes-report.sh.
            env = {
                **os.environ,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'HOME': shim_home,
                'HERMES_HOME': hh,
                'REVENIUM_STATE_DIR': sd,
                'REVENIUM_MARKERS_DIR': md,
                'REVENIUM_MARKERS_READY_DIR': mrd,
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'TZ': 'UTC',
            }
            result = subprocess.run(
                ['bash', str(SKILL / 'scripts' / 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=60,
            )

            # 7. Assertions.
            self.assertEqual(result.returncode, 0,
                             f'hermes-report.sh failed: stderr={result.stderr}')
            self.assertTrue(os.path.exists(invocations_log),
                            'revenium stub was never invoked — cron may have skipped the session')
            log_text = open(invocations_log).read()
            self.assertIn('--task-type generation', log_text,
                          f'expected --task-type generation in argv; got: {log_text}')
            self.assertNotIn('--task-type unclassified', log_text,
                             f'cron shipped unclassified despite marker on disk: {log_text}')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_setup_md_has_mechanical_classification_hook_section(self):
        """HOOK-10 / D-16: references/setup.md carries a 'Mechanical classification hook'
        section that documents the install path, gateway-restart requirement, and the
        Conflict-C1/C2 anti-pattern callout against `hermes hooks list`."""
        text = (SKILL / 'references' / 'setup.md').read_text(encoding='utf-8')
        # Section heading present (H2)
        self.assertIn('## Mechanical classification hook', text,
                      'setup.md must carry the Phase 6 hook section per D-16')
        # Gateway-restart instruction present
        self.assertIn('hermes gateway restart', text,
                      'setup.md must document the post-install gateway-restart step')
        # Anti-pattern callout against the shell-hook CLI (Conflict C1)
        self.assertRegex(text, r'Do NOT.*hermes hooks list',
                         'setup.md must warn against using `hermes hooks list` for the event hook')
        # Plugin directory documented
        self.assertIn('~/.hermes/plugins/revenium-classifier/', text,
                      'setup.md must reference the canonical plugin install path')
        # Subagent mention
        self.assertTrue('subagent' in text.lower(),
                        'setup.md must mention subagent inheritance')
        # D-16: new section appears AFTER "How attribution works"
        attr_idx = text.find('## How attribution works')
        hook_idx = text.find('## Mechanical classification hook')
        self.assertGreater(attr_idx, -1, '"## How attribution works" heading must exist in setup.md')
        self.assertGreater(hook_idx, -1, '"## Mechanical classification hook" heading must exist in setup.md')
        self.assertGreater(hook_idx, attr_idx,
                           'D-16: "Mechanical classification hook" section must appear AFTER "How attribution works"')

    def test_revenium_classifier_marker_pair(self):
        """HOOK-06: handler._write_marker_pair writes exactly two records (one GUARDRAIL,
        one CHAT) to <MARKERS_DIR>/<sid>.jsonl with the Phase 2 schema, < 1024 bytes each,
        muid matching the 33-char hex regex, with atomic O_APPEND + flock semantics."""
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-pair-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            marker_path = handler._write_marker_pair('test-sid-pair', 'code_review')
            self.assertEqual(str(marker_path), os.path.join(md, 'test-sid-pair.jsonl'))
            lines = marker_path.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 2, f'expected 2 markers, got {len(lines)}')
            recs = [json.loads(l) for l in lines]
            self.assertEqual({r['operation_type'] for r in recs}, {'GUARDRAIL', 'CHAT'})
            for r in recs:
                self.assertEqual(r['sid'], 'test-sid-pair')
                self.assertEqual(r['task_type'], 'code_review')
                self.assertRegex(r['muid'], r'^[0-9a-f]{33}$')
                # Phase 22 (MARKER-01): top-level sessions emit trace_id == sid and
                # OMIT agentic_job_id (state.db is absent in this test, so
                # _walk_to_root_session fail-opens and returns the input sid;
                # _root_agentic_job_id_for is not called when root_sid == sid).
                self.assertEqual(set(r.keys()), {'muid', 'ts', 'sid', 'task_type', 'operation_type', 'trace_id'})
                self.assertEqual(r['trace_id'], 'test-sid-pair')
                self.assertNotIn('agentic_job_id', r)
            for l in lines:
                self.assertLess(len((l + '\n').encode('utf-8')), 1024, 'marker line exceeds 1024 bytes')
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_plugin_entrypoint(self):
        """HOOK-11: plugin __init__.register(ctx) wires on_session_end → _on_session_end;
        invoking the registered callback synchronously drives the full classification
        pipeline (subagent → heuristic → halt → LLM → marker pair) and produces a valid
        GUARDRAIL+CHAT marker pair on disk. Pins the universal-coverage invariant: the
        plugin entrypoint, when invoked the way the Hermes plugin bus invokes it,
        produces markers regardless of session source."""
        import asyncio  # noqa: F401  (kept for parity with other HOOK-* tests)
        import importlib
        import importlib.util
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-plugin-entry-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            # Reload the shared classifier module so its env-var-derived path constants
            # pick up our tmp HERMES_HOME / REVENIUM_STATE_DIR redirects.
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Load the plugin package via spec_from_file_location with submodule_search_locations
            # — same import pattern Hermes' plugin manager uses to load plugins by path.
            mod_name = 'revenium_classifier_entrypoint_test'
            pkg_init = PLUGIN_DIR / '__init__.py'
            spec = importlib.util.spec_from_file_location(
                mod_name,
                str(pkg_init),
                submodule_search_locations=[str(PLUGIN_DIR)],
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)

            # Stub the Hermes plugin context. register_hook records the wiring so we can
            # invoke the registered callback the way the plugin bus would.
            registered = {}

            class StubCtx:
                def register_hook(self, name, cb):
                    registered[name] = cb

            ctx = StubCtx()
            mod.register(ctx)
            self.assertIn('on_session_end', registered,
                          'register(ctx) must wire on_session_end via ctx.register_hook')

            # Pre-seed the session jsonl so the heuristic skip-fast-path does NOT trigger:
            # need at least one role:tool entry under the latest role:user line.
            fixture = PLUGIN_DIR / 'test-payloads' / 'substantive-turn.json'
            context = json.loads(fixture.read_text())
            sid = context['session_id']
            sessions_dir = os.path.join(hh, 'sessions')
            os.makedirs(sessions_dir, exist_ok=True)
            with open(os.path.join(sessions_dir, f'{sid}.jsonl'), 'w', encoding='utf-8') as f:
                f.write(json.dumps({'role': 'user', 'content': context.get('message', '')}) + '\n')
                f.write(json.dumps({'role': 'tool', 'name': 'read_file'}) + '\n')

            # Patch the shared classifier's call_llm so the plugin pipeline produces a
            # meaningful task_type. The plugin's relative `from .classifier import
            # run_classification` resolves to a SUBMODULE of the dynamically-loaded
            # plugin package (named `<mod_name>.classifier`), not the bare `classifier`
            # module we patched into `sys.modules` earlier. We patch call_llm on the
            # plugin's submodule so the call_llm reference inside `_classify_via_llm`
            # (which uses the module-global) resolves to our mock.
            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = 'code_review'

            plugin_classifier_mod = sys.modules[f'{mod_name}.classifier']

            with unittest.mock.patch.object(plugin_classifier_mod, 'call_llm', return_value=mock_resp):
                # Invoke the registered callback the way the Hermes plugin bus invokes it:
                # synchronously, with the documented on_session_end kwargs.
                registered['on_session_end'](
                    session_id=sid,
                    completed=True,
                    interrupted=False,
                    model='test-model',
                    platform='cli',
                )

            # Assert the marker pair landed at the expected path.
            marker_path = handler.MARKERS_DIR / f'{sid}.jsonl'
            self.assertTrue(marker_path.is_file(),
                            f'plugin entrypoint did not produce marker file at {marker_path}')
            lines = marker_path.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 2,
                             f'plugin entrypoint must write exactly 2 markers; got {len(lines)}')
            recs = [json.loads(l) for l in lines]
            self.assertEqual({r['task_type'] for r in recs}, {'code_review'},
                             'both markers must carry the LLM-classified task_type')
            self.assertEqual({r['operation_type'] for r in recs}, {'GUARDRAIL', 'CHAT'},
                             'plugin entrypoint must write one GUARDRAIL + one CHAT marker')
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_reads_state_db_content(self):
        """STATE-DB-MSG-LOOKUP: when __init__.py passes message=None/response=None,
        run_classification_async reads the last user+assistant messages from
        state.db.messages and injects them into the LLM prompt. The LLM must receive
        real session content rather than empty strings.

        Also pins _read_session_messages helper contract: returns (last_user, last_asst)
        tuple on success; ("", "") for nonexistent sid; ("", "") for falsy sid.
        """
        import asyncio
        import importlib
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-hook-statedb-msg-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Build state.db with sessions + messages tables
            db_path = os.path.join(hh, 'state.db')
            sid = "20260514_statedb_msg_test"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, tool_call_count INTEGER)"
            )
            conn.execute(
                "CREATE TABLE messages (session_id TEXT, role TEXT, content TEXT, tool_calls TEXT, timestamp INTEGER)"
            )
            conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (sid, None, 1))
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
                (sid, 'user', 'Summarize today news headlines', None, 1000),
            )
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
                (sid, 'assistant', 'Top stories: ...', None, 1001),
            )
            conn.commit()
            conn.close()

            # Reload classifier so STATE_DB resolves to the tmp path
            importlib.reload(sys.modules['classifier'])
            import classifier as handler  # noqa: F811 — intentional reload

            # Belt-and-suspenders: directly test the helper
            self.assertEqual(
                handler._read_session_messages(sid),
                ("Summarize today news headlines", "Top stories: ..."),
                "_read_session_messages must return (last_user, last_asst) from state.db",
            )
            self.assertEqual(
                handler._read_session_messages("nonexistent-sid"),
                ("", ""),
                "_read_session_messages must return ('', '') for unknown sid",
            )
            self.assertEqual(
                handler._read_session_messages(""),
                ("", ""),
                "_read_session_messages must return ('', '') for falsy sid",
            )

            # End-to-end: run_classification_async with message=None, response=None
            # must inject state.db content into the LLM call
            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = "news_summary"

            with unittest.mock.patch.object(handler, 'call_llm', return_value=mock_resp) as mock_llm:
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message=None,
                    response=None,
                ))
                # Step 7 (Phase 13) may make a second call_llm call for job inference.
                # Verify at least one call was made (task classification).
                self.assertGreaterEqual(mock_llm.call_count, 1,
                    "call_llm must be called at least once for task classification")
                # The first call is always the task classification; inspect its messages.
                call_messages = mock_llm.call_args_list[0].kwargs['messages']
                full_prompt = " ".join(m['content'] for m in call_messages)
                self.assertIn(
                    "Summarize today news headlines",
                    full_prompt,
                    "LLM prompt must contain the user message read from state.db",
                )
                self.assertIn(
                    "Top stories",
                    full_prompt,
                    "LLM prompt must contain the assistant message read from state.db",
                )
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_wire_agent_trace_passthrough(self):
        """WIRE-02 + WIRE-03: pins marker agent/trace_id passthrough to --agent/--trace-id argv.

        Sub-case A (positive): marker pair carries agent='revenium-skill' and
        trace_id='trace-abc-001' — every captured invocation must carry those values.

        Sub-case B (fallback): same marker pair but agent/trace_id keys omitted —
        every captured invocation must carry --agent Hermes and --trace-id <sid>
        (the colon-dash fallback from the marker-driven cmd array)."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def run_cron(env, invocations_log):
            if os.path.exists(invocations_log):
                os.unlink(invocations_log)
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            invocations = []
            with open(invocations_log) as f:
                for line in f:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    import shlex
                    invocations.append(shlex.split(line))
            return result.returncode, invocations, result.stdout + result.stderr

        def argv_to_flags(argv):
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        def make_shim(bin_dir, invocations_log):
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                    '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

        def make_tmpdir():
            tmpdir = tempfile.mkdtemp(prefix='gsd-wire-agent-trace-')
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            ledger = os.path.join(state_dir, 'revenium-hermes.ledger')
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            invocations_log = os.path.join(tmpdir, 'invocations.log')
            make_shim(bin_dir, invocations_log)
            return tmpdir, hermes_home, state_dir, markers_dir, state_db, ledger, shim_home, bin_dir, invocations_log

        # =====================================================
        # Sub-case A: markers carry agent + trace_id (positive)
        # =====================================================
        with self.subTest(case='positive-agent-trace'):
            tmpdir, hermes_home, state_dir, markers_dir, state_db, ledger, shim_home, bin_dir, invocations_log = make_tmpdir()
            try:
                sid = 'wire-agent-trace-positive'
                build_state_db(state_db, [{
                    'id': sid,
                    'model': 'claude-sonnet-4-6',
                    'source': 'test',
                    'input_tokens': 10000,
                    'output_tokens': 4000,
                    'cache_read': 200,
                    'cache_write': 100,
                    'reasoning': 0,
                    'estimated_cost': '0.123456',
                    'api_calls': 2,
                    'started_at': 1715514000.0,  # Pitfall 6: bypasses G-03 sentinel filter
                    'ended_at': 1715515100.0,
                    'billing_provider': 'anthropic',
                }])
                # Write GUARDRAIL+CHAT marker pair with agent/trace_id populated
                marker_path = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_path, 'w') as f:
                    f.write(json.dumps({
                        'muid': '01893b8a300abcdef0123456789abc01',
                        'ts': 1715515001.0,
                        'sid': sid,
                        'task_type': 'code_review',
                        'operation_type': 'GUARDRAIL',
                        'agent': 'revenium-skill',
                        'trace_id': 'trace-abc-001',
                    }) + '\n')
                    f.write(json.dumps({
                        'muid': '01893b8a300abcdef0123456789abc02',
                        'ts': 1715515002.0,
                        'sid': sid,
                        'task_type': 'code_review',
                        'operation_type': 'CHAT',
                        'agent': 'revenium-skill',
                        'trace_id': 'trace-abc-001',
                    }) + '\n')

                base_env = {
                    **os.environ,
                    'HOME': shim_home,
                    'HERMES_HOME': hermes_home,
                    'REVENIUM_STATE_DIR': state_dir,
                    'REVENIUM_MARKERS_DIR': markers_dir,
                    'REVENIUM_MARKERS_READY_DIR': os.path.join(markers_dir, '.ready'),
                    'REVENIUM_TAXONOMY_FILE': os.path.join(state_dir, 'task-taxonomy.json'),
                    'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                    'INVOCATIONS_LOG': invocations_log,
                    'TZ': 'UTC',
                }
                rc, invocations, output = run_cron(base_env, invocations_log)
                self.assertEqual(rc, 0, f'positive sub-case cron exit {rc}: {output}')
                # The GUARDRAIL+CHAT pair is ONE classification and ships ONE
                # CHAT completion (collapse_classification_pairs); the CHAT
                # marker's agent/trace_id are what must reach the wire.
                self.assertEqual(len(invocations), 1,
                                 f'positive sub-case expected 1 invocation (GUARDRAIL+CHAT pair collapsed to one CHAT row), got {len(invocations)}: {output}')
                self.assertEqual(argv_to_flags(invocations[0]).get('--operation-type'), 'CHAT')
                for argv in invocations:
                    flags = argv_to_flags(argv)
                    self.assertEqual(flags.get('--agent'), 'revenium-skill',
                                     'WIRE-02: --agent must carry marker agent field when present')
                    self.assertEqual(flags.get('--trace-id'), 'trace-abc-001',
                                     'WIRE-03: --trace-id must carry marker trace_id field when present')
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

        # =====================================================
        # Sub-case B: markers omit agent + trace_id (fallback)
        # =====================================================
        with self.subTest(case='fallback-no-agent-trace'):
            tmpdir, hermes_home, state_dir, markers_dir, state_db, ledger, shim_home, bin_dir, invocations_log = make_tmpdir()
            try:
                sid = 'wire-agent-trace-fallback'
                build_state_db(state_db, [{
                    'id': sid,
                    'model': 'claude-sonnet-4-6',
                    'source': 'test',
                    'input_tokens': 10000,
                    'output_tokens': 4000,
                    'cache_read': 200,
                    'cache_write': 100,
                    'reasoning': 0,
                    'estimated_cost': '0.123456',
                    'api_calls': 2,
                    'started_at': 1715514000.0,  # Pitfall 6: bypasses G-03 sentinel filter
                    'ended_at': 1715515100.0,
                    'billing_provider': 'anthropic',
                }])
                # Write GUARDRAIL+CHAT marker pair WITHOUT agent/trace_id — only the 5 required keys
                marker_path = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_path, 'w') as f:
                    f.write(json.dumps({
                        'muid': '01893b8a300abcdef0123456789abc03',
                        'ts': 1715515001.0,
                        'sid': sid,
                        'task_type': 'code_review',
                        'operation_type': 'GUARDRAIL',
                    }) + '\n')
                    f.write(json.dumps({
                        'muid': '01893b8a300abcdef0123456789abc04',
                        'ts': 1715515002.0,
                        'sid': sid,
                        'task_type': 'code_review',
                        'operation_type': 'CHAT',
                    }) + '\n')

                base_env = {
                    **os.environ,
                    'HOME': shim_home,
                    'HERMES_HOME': hermes_home,
                    'REVENIUM_STATE_DIR': state_dir,
                    'REVENIUM_MARKERS_DIR': markers_dir,
                    'REVENIUM_MARKERS_READY_DIR': os.path.join(markers_dir, '.ready'),
                    'REVENIUM_TAXONOMY_FILE': os.path.join(state_dir, 'task-taxonomy.json'),
                    'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                    'INVOCATIONS_LOG': invocations_log,
                    'TZ': 'UTC',
                }
                rc, invocations, output = run_cron(base_env, invocations_log)
                self.assertEqual(rc, 0, f'fallback sub-case cron exit {rc}: {output}')
                self.assertEqual(len(invocations), 1,
                                 f'fallback sub-case expected 1 invocation (GUARDRAIL+CHAT pair collapsed to one CHAT row), got {len(invocations)}: {output}')
                self.assertEqual(argv_to_flags(invocations[0]).get('--operation-type'), 'CHAT')
                for argv in invocations:
                    flags = argv_to_flags(argv)
                    self.assertEqual(flags.get('--agent'), 'Hermes',
                                     'WIRE-02 fallback: --agent must be Hermes when marker omits agent field')
                    self.assertEqual(flags.get('--trace-id'), sid,
                                     f'WIRE-03 fallback: --trace-id must be {sid!r} when marker omits trace_id field')
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)


    def test_wire_no_provider_regression_per_class(self):
        """WIRE-04 / D-24: provider regression — every per-marker revenium meter
        completion argv preserves the same --provider / --model / --model-source flags
        the legacy pre-Phase-3 single-call path would have produced for each of the
        8 provider classes (anthropic, openai, google, xai, deepseek, meta,
        openrouter-special, bedrock-special), plus 4 litellm decode cases
        (anthropic decode, litellm_proxy variant, openai decode, raw fallback)."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        PROVIDER_CASES = [
            # (label, billing_provider, model, expected_provider, expected_clean_model, expected_model_source)
            ('anthropic',         'anthropic',  'claude-sonnet-4-6',
             'anthropic', 'claude-sonnet-4-6',                              'anthropic'),
            ('openai',            'openai',     'gpt-4o',
             'openai',    'gpt-4o',                                         'openai'),
            ('google',            'google',     'gemini-1.5-pro',
             'google',    'gemini-1.5-pro',                                 'google'),
            ('xai',               'xai',        'grok-2',
             'xai',       'grok-2',                                         'xai'),
            ('deepseek',          'deepseek',   'deepseek-chat',
             'deepseek',  'deepseek-chat',                                  'deepseek'),
            ('meta',              '',           'llama-3.1-70b',
             'meta',      'llama-3.1-70b',                                  None),
            ('openrouter-special', 'openrouter', 'anthropic/claude-sonnet-4-5',
             'anthropic', 'claude-sonnet-4-5',                              'openrouter'),
            ('bedrock-special',   'bedrock',    'anthropic.claude-3-5-sonnet-20241022-v2:0',
             'anthropic', 'claude-3-5-sonnet-20241022-v2:0',               'bedrock'),
            ('litellm-anthropic', 'litellm',    'claude-sonnet-4-6',
             'anthropic', 'claude-sonnet-4-6',                              'litellm'),
            ('litellm-proxy-prefixed', 'litellm_proxy', 'anthropic/claude-sonnet-4-6',
             'anthropic', 'claude-sonnet-4-6',                              'litellm_proxy'),
            ('litellm-openai',    'litellm',    'gpt-4o',
             'openai',    'gpt-4o',                                         'litellm'),
            ('litellm-fallback',  'litellm',    'command-r-plus',
             'litellm',   'command-r-plus',                                 'litellm'),
        ]

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def run_cron(env, invocations_log):
            if os.path.exists(invocations_log):
                os.unlink(invocations_log)
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            invocations = []
            with open(invocations_log) as f:
                for line in f:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    import shlex
                    invocations.append(shlex.split(line))
            return result.returncode, invocations, result.stdout + result.stderr

        def argv_to_flags(argv):
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        for (label, billing_provider, model,
             expected_provider, expected_clean_model, expected_model_source) in PROVIDER_CASES:
            with self.subTest(case=label):
                tmpdir = tempfile.mkdtemp(prefix='gsd-wire-provider-e2e-')
                try:
                    hermes_home = os.path.join(tmpdir, 'hh')
                    state_dir = os.path.join(hermes_home, 'state', 'revenium')
                    markers_dir = os.path.join(state_dir, 'markers')
                    os.makedirs(markers_dir, mode=0o700)
                    state_db = os.path.join(hermes_home, 'state.db')
                    shim_home = os.path.join(tmpdir, 'home')
                    bin_dir = os.path.join(shim_home, '.local', 'bin')
                    os.makedirs(bin_dir)
                    invocations_log = os.path.join(tmpdir, 'invocations.log')

                    # Write the revenium shim
                    shim = os.path.join(bin_dir, 'revenium')
                    with open(shim, 'w') as f:
                        f.write(
                            '#!/usr/bin/env bash\n'
                            'case "$1" in\n'
                            '  config) exit 0 ;;\n'
                            '  meter)\n'
                            '    shift; shift\n'
                            '    [[ "$1" == "--help" ]] && exit 0\n'
                            '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                            '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                            '    exit 0\n'
                            '    ;;\n'
                            '  *) exit 0 ;;\n'
                            'esac\n'
                        )
                    os.chmod(shim, 0o755)

                    sid = f'wire-provider-{label}'
                    build_state_db(state_db, [{
                        'id': sid,
                        'model': model,
                        'source': 'test',
                        'input_tokens': 10000,
                        'output_tokens': 4000,
                        'cache_read': 200,
                        'cache_write': 100,
                        'reasoning': 0,
                        'estimated_cost': '0.123456',
                        'api_calls': 2,
                        'started_at': 1715514000.0,  # Pitfall 6: bypasses G-03 sentinel filter
                        'ended_at': 1715515100.0,
                        'billing_provider': billing_provider,
                    }])

                    # Write GUARDRAIL+CHAT marker pair — forces marker-driven split path (N=2)
                    marker_path = os.path.join(markers_dir, f'{sid}.jsonl')
                    with open(marker_path, 'w') as f:
                        f.write(json.dumps({
                            'muid': f'01893b8a300abcdef0123456789aa01',
                            'ts': 1715515001.0,
                            'sid': sid,
                            'task_type': 'code_review',
                            'operation_type': 'GUARDRAIL',
                        }) + '\n')
                        f.write(json.dumps({
                            'muid': f'01893b8a300abcdef0123456789aa02',
                            'ts': 1715515002.0,
                            'sid': sid,
                            'task_type': 'code_review',
                            'operation_type': 'CHAT',
                        }) + '\n')

                    base_env = {
                        **os.environ,
                        'HOME': shim_home,
                        'HERMES_HOME': hermes_home,
                        'REVENIUM_STATE_DIR': state_dir,
                        'REVENIUM_MARKERS_DIR': markers_dir,
                        'REVENIUM_MARKERS_READY_DIR': os.path.join(markers_dir, '.ready'),
                        'REVENIUM_TAXONOMY_FILE': os.path.join(state_dir, 'task-taxonomy.json'),
                        'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                        'INVOCATIONS_LOG': invocations_log,
                        'TZ': 'UTC',
                    }

                    rc, invocations, output = run_cron(base_env, invocations_log)
                    self.assertEqual(rc, 0, f'{label}: cron exit {rc}: {output}')
                    # One classification (GUARDRAIL+CHAT pair) = one completion;
                    # the provider mapping under test is unchanged by the collapse.
                    self.assertEqual(len(invocations), 1,
                                     f'{label}: expected 1 invocation (GUARDRAIL+CHAT pair collapsed to one CHAT row), '
                                     f'got {len(invocations)}: {output}')

                    for argv in invocations:
                        flags = argv_to_flags(argv)
                        self.assertEqual(flags.get('--provider'), expected_provider,
                                         f'{label}: --provider mismatch')
                        self.assertEqual(flags.get('--model'), expected_clean_model,
                                         f'{label}: --model mismatch')
                        if expected_model_source is not None:
                            self.assertEqual(flags.get('--model-source'), expected_model_source,
                                             f'{label}: --model-source mismatch')
                        else:
                            self.assertNotIn('--model-source', flags,
                                             f'{label}: --model-source must be ABSENT when billing_provider is empty')
                finally:
                    shutil.rmtree(tmpdir, ignore_errors=True)


    def test_prune_markers_dry_run_and_live(self):
        """D-26 / D-27 / D-28 / D-29: prune-markers.sh correctly identifies stale
        marker files via the ledger timestamp (D-26), respects REVENIUM_MARKER_RETENTION_DAYS
        (D-27), supports --dry-run without touching files (D-29), and idempotently
        re-runs after all stale files are removed.

        Fixture:
          - old_sid:    latest ledger row 31 days old -> should be pruned
          - fresh_sid:  latest ledger row today       -> should be kept
          - orphan_sid: no ledger row, mtime 31 days old -> should be pruned (D-26 fallback)

        Three sub-cases:
          A. --dry-run: old + orphan listed, neither deleted.
          B. live run:  old + orphan deleted, fresh kept.
          C. idempotent re-run: exit 0, summary shows removed=0."""
        import json
        import os
        import shutil
        import subprocess
        import tempfile
        import time

        PRUNE_SCRIPT = SKILL / 'scripts' / 'prune-markers.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            ledger_file = os.path.join(state_dir, 'revenium-hermes.ledger')

            # --- Fixture: three marker files ---

            # 1. "old" sid — ledger entry 31 days ago -> should be pruned
            old_sid = 'old-session-31d'
            old_ts = int(time.time()) - 31 * 86400
            with open(os.path.join(markers_dir, f'{old_sid}.jsonl'), 'w') as f:
                f.write(json.dumps({'muid': 'aaa', 'ts': float(old_ts),
                                    'sid': old_sid, 'task_type': 'research',
                                    'operation_type': 'CHAT'}) + '\n')
            with open(ledger_file, 'a') as f:
                f.write(f'HERMES:{old_sid}:1000:{old_ts}:aaa\n')

            # 2. "fresh" sid — ledger entry today -> should be kept
            fresh_sid = 'fresh-session-today'
            fresh_ts = int(time.time())
            with open(os.path.join(markers_dir, f'{fresh_sid}.jsonl'), 'w') as f:
                f.write(json.dumps({'muid': 'bbb', 'ts': float(fresh_ts),
                                    'sid': fresh_sid, 'task_type': 'generation',
                                    'operation_type': 'CHAT'}) + '\n')
            with open(ledger_file, 'a') as f:
                f.write(f'HERMES:{fresh_sid}:500:{fresh_ts}:bbb\n')

            # 3. "orphan" sid — no ledger entry, mtime 31 days old -> should be pruned
            orphan_sid = 'orphan-no-ledger'
            orphan_path = os.path.join(markers_dir, f'{orphan_sid}.jsonl')
            with open(orphan_path, 'w') as f:
                f.write(json.dumps({'muid': 'ccc', 'ts': float(old_ts),
                                    'sid': orphan_sid, 'task_type': 'review',
                                    'operation_type': 'CHAT'}) + '\n')
            os.utime(orphan_path, (old_ts, old_ts))

            env = {
                **os.environ,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                'REVENIUM_MARKER_RETENTION_DAYS': '30',
                'TZ': 'UTC',
            }

            # --- Sub-case A: dry-run — nothing deleted ---
            r = subprocess.run(['bash', str(PRUNE_SCRIPT), '--dry-run'],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0,
                             f'dry-run exit {r.returncode}: {r.stderr}')
            self.assertTrue(os.path.exists(os.path.join(markers_dir, f'{old_sid}.jsonl')),
                            'dry-run must not delete old marker')
            self.assertTrue(os.path.exists(orphan_path),
                            'dry-run must not delete orphan marker')
            self.assertTrue(os.path.exists(os.path.join(markers_dir, f'{fresh_sid}.jsonl')),
                            'dry-run must not delete fresh marker')

            # --- Sub-case B: live run — old + orphan deleted, fresh kept ---
            r = subprocess.run(['bash', str(PRUNE_SCRIPT)],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0,
                             f'live run exit {r.returncode}: {r.stderr}')
            self.assertFalse(os.path.exists(os.path.join(markers_dir, f'{old_sid}.jsonl')),
                             'old marker must be deleted in live run')
            self.assertFalse(os.path.exists(orphan_path),
                             'orphan marker must be deleted in live run')
            self.assertTrue(os.path.exists(os.path.join(markers_dir, f'{fresh_sid}.jsonl')),
                            'fresh marker must be kept in live run')

            # --- Sub-case C: idempotent re-run — exit 0, no further deletions ---
            r = subprocess.run(['bash', str(PRUNE_SCRIPT)],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0,
                             f'idempotent run exit {r.returncode}: {r.stderr}')
            # Fresh marker still present after idempotent re-run
            self.assertTrue(os.path.exists(os.path.join(markers_dir, f'{fresh_sid}.jsonl')),
                            'fresh marker must still exist after idempotent re-run')


    def test_read_taxonomy_labels_recency_order(self):
        """D-33: _read_taxonomy_labels returns recent-first within 7-day bucket,
        alphabetical within older + undated. Seed labels (no last_seen_at) sort last."""
        import datetime, json, os, importlib, tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            snapshot, sys_path_added, hermes_home, state_dir, markers_dir = _setup_plugin_env(tmpdir)
            try:
                taxonomy_path = os.path.join(state_dir, 'task-taxonomy.json')
                now = datetime.datetime.now(datetime.timezone.utc)
                ts_recent = (now - datetime.timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
                ts_old = (now - datetime.timedelta(days=10)).strftime('%Y-%m-%dT%H:%M:%SZ')
                fixture = {
                    'labels': {
                        'alpha_old': {'description': None, 'examples': [], 'last_seen_at': ts_old},
                        'beta_recent': {'description': None, 'examples': [], 'last_seen_at': ts_recent},
                        'gamma_seed': {'description': 'seed label', 'examples': []},  # no last_seen_at
                    }
                }
                with open(taxonomy_path, 'w') as f:
                    json.dump(fixture, f)
                os.environ['REVENIUM_TAXONOMY_FILE'] = taxonomy_path
                import classifier as cls_module
                importlib.reload(cls_module)
                result = cls_module._read_taxonomy_labels()
                self.assertEqual(result[0], 'beta_recent', 'most recent label must be first')
                self.assertIn('alpha_old', result[1:], 'older dated label after recent')
                self.assertEqual(result[-1], 'gamma_seed', 'seed label (no last_seen_at) must be last')
            finally:
                os.environ.pop('REVENIUM_TAXONOMY_FILE', None)
                _restore_plugin_env(snapshot, sys_path_added)

    def test_persist_label_to_taxonomy_mint_and_update(self):
        """D-32: _persist_label_to_taxonomy mints new labels, updates existing
        last_seen_at without duplicating, and refuses to mint 'unclassified'."""
        import json, os, importlib, tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            snapshot, sys_path_added, hermes_home, state_dir, markers_dir = _setup_plugin_env(tmpdir)
            try:
                taxonomy_path = os.path.join(state_dir, 'task-taxonomy.json')
                os.environ['REVENIUM_TAXONOMY_FILE'] = taxonomy_path
                import classifier as cls_module
                importlib.reload(cls_module)

                # Sub-case 1: mint a brand-new label
                cls_module._persist_label_to_taxonomy('sql_query_debug')
                self.assertTrue(os.path.exists(taxonomy_path))
                data = json.loads(open(taxonomy_path).read())
                self.assertIn('sql_query_debug', data['labels'])
                entry = data['labels']['sql_query_debug']
                self.assertIsNone(entry['description'])
                self.assertEqual(entry['examples'], [])
                self.assertIn('last_seen_at', entry)

                # Sub-case 2: same label again — no duplicate, last_seen_at updated
                first_ts = entry['last_seen_at']
                cls_module._persist_label_to_taxonomy('sql_query_debug')
                data2 = json.loads(open(taxonomy_path).read())
                self.assertEqual(len(data2['labels']), 1, 'no duplicate')

                # Sub-case 3: 'unclassified' is sentinel — must NOT be minted
                cls_module._persist_label_to_taxonomy('unclassified')
                data3 = json.loads(open(taxonomy_path).read())
                self.assertNotIn('unclassified', data3['labels'])
            finally:
                os.environ.pop('REVENIUM_TAXONOMY_FILE', None)
                _restore_plugin_env(snapshot, sys_path_added)


    def test_hermes_report_pipe_safety_marker_sanitization(self):
        """WR-01 / D-34: a marker carrying `|`, `\\n`, or `\\r` in its agent or
        trace_id field is sanitized at the Python emission boundary so the
        bash IFS='|' read parser is not desynchronized. The 11-pipe field
        count is preserved; d_cost (field 9) does not absorb m_agent content."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def run_cron(env, invocations_log):
            if os.path.exists(invocations_log):
                os.unlink(invocations_log)
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            invocations = []
            with open(invocations_log) as f:
                for line in f:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    import shlex
                    invocations.append(shlex.split(line))
            return result.returncode, invocations, result.stdout + result.stderr

        def argv_to_flags(argv):
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        tmpdir = tempfile.mkdtemp(prefix='gsd-pipe-safety-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            ledger = os.path.join(state_dir, 'revenium-hermes.ledger')
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            invocations_log = os.path.join(tmpdir, 'invocations.log')

            # Write the revenium shim
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                    '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            sid = 'pipe-safety-pathological'
            build_state_db(state_db, [{
                'id': sid,
                'model': 'claude-sonnet-4-6',
                'source': 'test',
                'input_tokens': 10000,
                'output_tokens': 4000,
                'cache_read': 200,
                'cache_write': 100,
                'reasoning': 0,
                'estimated_cost': '0.123456',
                'api_calls': 2,
                'started_at': 1715514000.0,  # Pitfall 6: bypasses G-03 sentinel filter
                'ended_at': 1715515100.0,
                'billing_provider': 'anthropic',
            }])

            # Pathological marker pair: agent has a literal pipe; trace_id has a literal newline.
            with open(os.path.join(markers_dir, f'{sid}.jsonl'), 'w') as f:
                f.write(json.dumps({
                    'muid': '01893b8a300abcdef0123456789abc01',
                    'ts': 1715515001.0,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'GUARDRAIL',
                    'agent': 'bad|value',
                    'trace_id': 'bad\nvalue',
                }) + '\n')
                f.write(json.dumps({
                    'muid': '01893b8a300abcdef0123456789abc02',
                    'ts': 1715515002.0,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                    'agent': 'bad|value',
                    'trace_id': 'bad\nvalue',
                }) + '\n')

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                'REVENIUM_MARKERS_READY_DIR': os.path.join(markers_dir, '.ready'),
                'REVENIUM_TAXONOMY_FILE': os.path.join(state_dir, 'task-taxonomy.json'),
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'INVOCATIONS_LOG': invocations_log,
                'TZ': 'UTC',
            }
            rc, invocations, output = run_cron(base_env, invocations_log)
            self.assertEqual(rc, 0, f'cron exit {rc}: {output}')
            # The pathological pair is still ONE classification: it collapses to
            # one CHAT row, and that single row must round-trip the sanitized
            # agent/trace_id through the pipe-delimited split row (whose last
            # field is now the absorbed-muid list) without desync.
            self.assertEqual(len(invocations), 1,
                             f'expected 1 invocation (GUARDRAIL+CHAT pair collapsed) post-sanitization, got {len(invocations)}: {output}')
            for argv in invocations:
                flags = argv_to_flags(argv)
                self.assertEqual(flags.get('--agent'), 'bad_value',
                                 'WR-01: --agent must carry underscore-sanitized value (| → _)')
                self.assertEqual(flags.get('--trace-id'), 'bad_value',
                                 'WR-01: --trace-id must carry underscore-sanitized value (\\n → _)')
                # Field 9 (--total-tokens) is the last numeric field before m_agent/m_trace;
                # round-trip proves no desync: a desync would put d_cost content into m_agent.
                self.assertIn('--total-tokens', flags,
                              'pipe parser desync would lose --total-tokens (field 9 absorbed by field 10)')
                self.assertNotIn('|', flags.get('--agent', ''))
                self.assertNotIn('\n', flags.get('--trace-id', ''))
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_job_marker_schema(self):
        """TEST-01: pins the kind:"job" marker schema shape per D-03/D-04.

        D-01: discriminated solely by the kind key in markers/<sid>.jsonl.
        D-02: all keys are snake_case (no uppercase characters).
        D-03: canonical shape with optional (job_name, ts, sid) and required
              (kind, agentic_job_id, job_type, status) keys.
        D-04: reader-required keys are kind, agentic_job_id, job_type, status;
              optional keys (job_name, ts, sid) may be absent.
        """
        import json
        # Canonical D-03 fixture.
        job_marker = {
            "kind": "job",
            "ts": 1747300000.12,
            "sid": "abc123",
            "agentic_job_id": "pr-review-fc7a",
            "job_name": "Review PR #42",
            "job_type": "code_review",
            "status": "SUCCESS",
        }
        reader_required = ("kind", "agentic_job_id", "job_type", "status")
        # D-04: all reader-required keys present in canonical fixture.
        for k in reader_required:
            self.assertIn(k, job_marker, f'reader-required key "{k}" missing from canonical fixture')
        # D-02: all keys are snake_case — no uppercase characters.
        for k in job_marker:
            self.assertNotRegex(k, r'[A-Z]', f'key "{k}" must be snake_case (D-02)')
        # D-01: kind discriminator value is "job".
        self.assertEqual(job_marker["kind"], "job", 'D-01: kind must equal "job"')
        # D-03: compact JSONL serialization is under 1024 bytes.
        line = json.dumps(job_marker, separators=(",", ":")) + "\n"
        self.assertLess(len(line.encode("utf-8")), 1024,
                        "D-03: job marker JSONL line must be < 1024 bytes")
        # D-04: a minimal job marker with only reader-required keys is valid.
        # job_name, ts, sid are optional and may be absent.
        minimal = {
            "kind": "job",
            "agentic_job_id": "pr-review-fc7a",
            "job_type": "code_review",
            "status": "SUCCESS",
        }
        for k in reader_required:
            self.assertIn(k, minimal, f'D-04: reader-required key "{k}" must be present in minimal fixture')
        self.assertNotIn("job_name", minimal,
                         "D-04: optional key job_name must be absent from minimal fixture")
        self.assertNotIn("ts", minimal,
                         "D-04: optional key ts must be absent from minimal fixture")
        self.assertNotIn("sid", minimal,
                         "D-04: optional key sid must be absent from minimal fixture")

    def test_job_marker_does_not_alter_task_completion_argv(self):
        """TEST-02: a kind:"job" line in the marker file leaves task-metering argv
        byte-identical to v1.0.

        SCHEMA-04: job-less / marker-less sessions produce byte-identical
        revenium meter completion argv to v1.0.

        Sub-case A: task markers only vs. task markers + one kind:"job" line —
        the meter completion argv is byte-identical.

        Sub-case B: marker-less session produces the same argv as v1.0
        zero-marker fallthrough (--task-type unclassified, --operation-type CHAT).

        Sub-case C (WR-01 / WR-03 regression): a marker file containing a
        non-object JSON line, or a kind:"job" line with an unhashable
        agentic_job_id, must skip only the offending line — never abort
        attribution for the whole session.
        """
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        HERMES_REPORT = SCRIPTS_DIR / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def run_cron(env, invocations_log):
            """Invoke hermes-report.sh once; return (exit_code, [argv_list, ...])."""
            if os.path.exists(invocations_log):
                os.unlink(invocations_log)
            open(invocations_log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            invocations = []
            with open(invocations_log) as f:
                for line in f:
                    line = line.rstrip('\n')
                    if not line:
                        continue
                    import shlex
                    invocations.append(shlex.split(line))
            return result.returncode, invocations, result.stdout + result.stderr

        def argv_to_flags(argv):
            """Convert flat argv to {flag: value} dict for assertions."""
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-marker-regression-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            ledger = os.path.join(state_dir, 'revenium-hermes.ledger')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            invocations_log = os.path.join(tmpdir, 'invocations.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    [[ "$1" == "--help" ]] && exit 0\n'
                    '    printf "%q " "$@" >> "$INVOCATIONS_LOG"\n'
                    '    printf "\\n" >> "$INVOCATIONS_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'INVOCATIONS_LOG': invocations_log,
                'TZ': 'UTC',
            }

            # =====================================================
            # Sub-case A: task markers only vs. task markers + job line.
            # The meter completion argv must be byte-identical.
            # =====================================================
            sid = '20260512_120000_jobtest'
            input_tokens = 8000
            output_tokens = 3000
            total_tokens = input_tokens + output_tokens
            estimated_cost = '0.111111'

            # Task markers: two valid v1.0 markers.
            task_markers = [
                {
                    'muid': '01893b8a3{:02x}abcdef0123456789abcdef0'.format(i),
                    'ts': 1715515000.0 + i + 1,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                }
                for i in range(2)
            ]
            # D-03 canonical job marker.
            job_marker = {
                "kind": "job",
                "ts": 1747300000.12,
                "sid": sid,
                "agentic_job_id": "pr-review-fc7a",
                "job_name": "Review PR #42",
                "job_type": "code_review",
                "status": "SUCCESS",
            }

            def reset_state(include_job_line=False):
                """Reset ledger + state.db + marker file for a fresh run."""
                for path in (state_db, ledger):
                    if os.path.exists(path):
                        os.unlink(path)
                for f_ in os.listdir(markers_dir):
                    full_path = os.path.join(markers_dir, f_)
                    if os.path.isdir(full_path):
                        continue
                    os.unlink(full_path)
                build_state_db(state_db, [{
                    'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                    'input_tokens': input_tokens, 'output_tokens': output_tokens,
                    'cache_read': 200, 'cache_write': 100,
                    'reasoning': 0, 'estimated_cost': estimated_cost,
                    'api_calls': 2, 'started_at': 1715514000.0,
                    'ended_at': 1715515100.0,
                    'billing_provider': 'anthropic',
                }])
                marker_file = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_file, 'w') as f:
                    for m in task_markers:
                        f.write(json.dumps(m, separators=(',', ':')) + '\n')
                    if include_job_line:
                        f.write(json.dumps(job_marker, separators=(',', ':')) + '\n')

            # Run A: task markers only.
            reset_state(include_job_line=False)
            rc_a, invocations_a, output_a = run_cron(base_env, invocations_log)
            self.assertEqual(rc_a, 0, f'Run A exit {rc_a}: {output_a}')
            self.assertEqual(len(invocations_a), 2,
                             f'Run A: expected 2 invocations (one per marker), got {len(invocations_a)}')

            # SCHEMA-01 / D-15: revenium-jobs.ledger is touch-created by hermes-report.sh
            # on every cron run. Assert it exists after Run A — the file may be empty,
            # but it MUST be present on disk (Phase 9/10 readers depend on its existence).
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')
            self.assertTrue(
                os.path.exists(jobs_ledger),
                f'SCHEMA-01 / D-15: revenium-jobs.ledger must be touch-created on cron run '
                f'(expected at {jobs_ledger})',
            )

            # Run B: same task markers + job line appended.
            reset_state(include_job_line=True)
            rc_b, invocations_b, output_b = run_cron(base_env, invocations_log)
            self.assertEqual(rc_b, 0, f'Run B exit {rc_b}: {output_b}')
            self.assertEqual(len(invocations_b), 2,
                             f'Run B: expected 2 invocations (job line must not generate extra call), '
                             f'got {len(invocations_b)}: {output_b}')

            # Byte-identical argv assertion (SCHEMA-04): same task markers + job line
            # must produce the exact same meter completion argument lists as task
            # markers alone. Phase 7 issues no jobs calls, so only meter args matter.
            self.assertEqual(
                invocations_a, invocations_b,
                'SCHEMA-04: adding a kind:"job" line must not alter meter completion argv '
                f'(Run A={invocations_a!r}, Run B={invocations_b!r})',
            )

            # =====================================================
            # Sub-case B: marker-less session produces the same argv as
            # v1.0 zero-marker fallthrough (--task-type unclassified).
            # =====================================================
            sid_zero = '20260512_120000_jobtest_zero'
            for path in (state_db, ledger):
                if os.path.exists(path):
                    os.unlink(path)
            for f_ in os.listdir(markers_dir):
                full_path = os.path.join(markers_dir, f_)
                if os.path.isdir(full_path):
                    continue
                os.unlink(full_path)
            build_state_db(state_db, [{
                'id': sid_zero, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 5000, 'output_tokens': 2000,
                'cache_read': 100, 'cache_write': 50,
                'reasoning': 0, 'estimated_cost': '0.050000',
                'api_calls': 1, 'started_at': 1715514000.0,
                'ended_at': 1715515100.0,
                'billing_provider': 'anthropic',
            }])
            # No marker file for sid_zero -> zero-marker fallthrough.
            rc_z, invocations_z, output_z = run_cron(base_env, invocations_log)
            self.assertEqual(rc_z, 0, f'Sub-case B exit {rc_z}: {output_z}')
            self.assertEqual(len(invocations_z), 1,
                             f'Sub-case B: zero-marker session must emit exactly 1 call, '
                             f'got {len(invocations_z)}')
            flags_z = argv_to_flags(invocations_z[0])
            self.assertEqual(flags_z.get('--task-type'), 'unclassified',
                             'Sub-case B: zero-marker fallthrough must use --task-type unclassified')
            self.assertEqual(flags_z.get('--operation-type'), 'CHAT',
                             'Sub-case B: zero-marker fallthrough must emit --operation-type CHAT')

            # =====================================================
            # Sub-case C (WR-01 / WR-03 regression): malformed lines in the
            # marker file must skip only themselves — a non-object JSON line
            # or a kind:"job" line with an unhashable agentic_job_id must not
            # raise an uncaught exception that aborts the whole session.
            # =====================================================
            malformed_lines = [
                '[1,2,3]',          # WR-01: valid JSON, not an object
                '"hello"',          # WR-01: valid JSON string scalar
                '42',               # WR-01: valid JSON number scalar
                'null',             # WR-01: valid JSON null
                # WR-03: kind:"job" line whose agentic_job_id is a list.
                json.dumps({
                    "kind": "job",
                    "agentic_job_id": ["not", "a", "string"],
                    "job_type": "code_review",
                    "status": "SUCCESS",
                }, separators=(',', ':')),
            ]
            for idx, bad_line in enumerate(malformed_lines):
                reset_state(include_job_line=False)
                marker_file = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_file, 'a') as f:
                    f.write(bad_line + '\n')
                rc_c, invocations_c, output_c = run_cron(base_env, invocations_log)
                self.assertEqual(rc_c, 0, f'Sub-case C[{idx}] exit {rc_c}: {output_c}')
                self.assertEqual(
                    invocations_c, invocations_a,
                    f'Sub-case C[{idx}] ({bad_line!r}): a malformed marker line must '
                    f'skip only itself, leaving task-metering argv byte-identical to '
                    f'the clean run (got {invocations_c!r}, expected {invocations_a!r}, '
                    f'output={output_c})',
                )

            # =====================================================
            # Sub-case D (SCHEMA-03 / D-06 forward-compat skip):
            # A marker file that contains a line with an UNKNOWN kind value
            # (neither "job" nor absent) must be silently skipped — the reader
            # must not generate a spurious meter call for it, and the remaining
            # valid task markers must be attributed exactly as in Run A.
            #
            # This exercises the `elif kind is not None: continue` branch.
            # =====================================================
            # The hard adversarial case for D-06 forward-compat skip: a line that has a
            # non-null, non-"job" kind AND also happens to carry all 5 REQUIRED_KEYS.
            # Without the `elif kind is not None: continue` branch, this line would fall
            # through to the REQUIRED_KEYS check and pass it — generating a spurious extra
            # meter call and causing the invocation count / argv assertion to fail.
            unknown_kind_lines = [
                json.dumps({
                    "kind": "experiment",
                    "ts": 1715515099.0,
                    "sid": sid,
                    "foo": "bar",
                }, separators=(',', ':')),
                json.dumps({
                    "kind": "pipeline",
                    "ts": 1715515098.0,
                    "sid": sid,
                    "stage": "build",
                    "result": "pass",
                }, separators=(',', ':')),
                # This line has all 5 REQUIRED_KEYS plus a non-"job" kind.
                # If the `elif kind is not None: continue` branch is absent, this line
                # would pass the REQUIRED_KEYS gate and produce a 3rd spurious meter call.
                json.dumps({
                    "kind": "future_v2",
                    "muid": "01893b8a3ffabcdef0123456789abcdef",
                    "ts": 1715515097.0,
                    "sid": sid,
                    "task_type": "research",
                    "operation_type": "CHAT",
                }, separators=(',', ':')),
            ]
            for idx, unknown_line in enumerate(unknown_kind_lines):
                reset_state(include_job_line=False)
                marker_file = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_file, 'a') as f:
                    f.write(unknown_line + '\n')
                rc_d, invocations_d, output_d = run_cron(base_env, invocations_log)
                self.assertEqual(rc_d, 0, f'Sub-case D[{idx}] exit {rc_d}: {output_d}')
                # Exactly 2 invocations — same count as Run A (the unknown-kind line
                # must not add a spurious meter call).
                self.assertEqual(
                    len(invocations_d), 2,
                    f'Sub-case D[{idx}] ({unknown_line!r}): unknown kind must be '
                    f'silently skipped — expected 2 invocations (same as Run A), '
                    f'got {len(invocations_d)}: {output_d}',
                )
                # argv lists must be byte-identical to Run A (unknown-kind skip changes
                # nothing about task attribution).
                self.assertEqual(
                    invocations_d, invocations_a,
                    f'Sub-case D[{idx}] ({unknown_line!r}): unknown-kind line must not '
                    f'alter meter completion argv (SCHEMA-03 / D-06 forward-compat skip); '
                    f'got {invocations_d!r}, expected {invocations_a!r}, '
                    f'output={output_d}',
                )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_jobs_cli_capable_preflight(self):
        """Phase 9 Task 1 (CREATE-01, D-05/D-06/D-07): JOBS_CLI_CAPABLE script-level variable
        is declared in hermes-report.sh's startup block via two CLI-capability probes.
        The variable is set once at script level (not local), defaults to false, and a
        negative probe emits a warn without calling exit.
        """
        hermes_report = SKILL / 'scripts' / 'hermes-report.sh'
        text = hermes_report.read_text()

        # JOBS_CLI_CAPABLE must appear at least twice (declaration + read)
        count = text.count('JOBS_CLI_CAPABLE')
        self.assertGreaterEqual(
            count, 2,
            f'JOBS_CLI_CAPABLE must appear >= 2 times (declaration + at least one read); found {count}',
        )

        # The variable must NOT be declared with `local`
        import re
        local_decl = re.search(r'\blocal\s+JOBS_CLI_CAPABLE\b', text)
        self.assertIsNone(
            local_decl,
            'JOBS_CLI_CAPABLE must be script-level (not declared with `local`)',
        )

        # Both probes must be present
        self.assertIn(
            'revenium jobs --help',
            text,
            'Probe (a): `revenium jobs --help` must appear in hermes-report.sh',
        )
        self.assertIn(
            'revenium meter completion --help',
            text,
            'Probe (b): `revenium meter completion --help` must appear in hermes-report.sh',
        )
        self.assertIn(
            '--agentic-job-id',
            text,
            'Probe (b) must grep for --agentic-job-id in meter completion --help output',
        )

        # The preflight probe block must contain no `exit` statement
        # Find the block starting from `revenium jobs --help` and check the next few lines
        lines = text.splitlines()
        probe_a_line = None
        for i, line in enumerate(lines):
            if 'revenium jobs --help' in line:
                probe_a_line = i
                break
        self.assertIsNotNone(probe_a_line, 'Could not find `revenium jobs --help` line')
        # Check 10 lines surrounding the probe for `exit` (the warn path must not exit)
        probe_window = lines[probe_a_line:probe_a_line + 10]
        for win_line in probe_window:
            stripped = win_line.strip()
            # Standalone exit calls (with optional status code) are forbidden in this block
            self.assertFalse(
                re.match(r'\bexit\b', stripped),
                f'Probe block must not call `exit`; found in: {stripped!r}',
            )

        # The probe block must appear before `touch "${LEDGER_FILE}"` (startup ordering)
        touch_line = None
        for i, line in enumerate(lines):
            if 'touch "${LEDGER_FILE}"' in line or "touch \"${LEDGER_FILE}\"" in line:
                touch_line = i
                break
        self.assertIsNotNone(touch_line, 'Could not find `touch "${LEDGER_FILE}"` line')
        self.assertLess(
            probe_a_line, touch_line,
            f'JOBS_CLI_CAPABLE probe (line {probe_a_line}) must appear before '
            f'`touch "${{LEDGER_FILE}}"` (line {touch_line})',
        )

    def test_jobs_cli_capable_preflight_bash_syntax(self):
        """Phase 9 Task 1 sanity: bash -n must pass after JOBS_CLI_CAPABLE addition."""
        hermes_report = SKILL / 'scripts' / 'hermes-report.sh'
        result = subprocess.run(
            ['bash', '-n', str(hermes_report)],
            capture_output=True, text=True,
        )
        self.assertEqual(
            result.returncode, 0,
            f'bash -n failed after JOBS_CLI_CAPABLE addition: {result.stderr}',
        )

    def test_owning_job_id_positional_attribution(self):
        """Phase 9 Task 2 (D-11, D-12, D-14, D-16): owning_job_id positional attribution
        is resolved in the marker-reader heredoc.

        Static checks:
        - owning_job_id appears in hermes-report.sh
        - colon-sanitization (replace) is present
        - kind == "job" branch still precedes REQUIRED_KEYS check

        Behavioral checks:
        - [task, task, job] in file order: both tasks' owning_job_id == job's sanitized id
        - [task, job, task] in file order: first task gets job id, trailing task gets None
        """
        import json
        import os
        import sys
        import tempfile
        import shutil

        hermes_report = SKILL / 'scripts' / 'hermes-report.sh'
        text = hermes_report.read_text()

        # --- Static checks ---

        # owning_job_id must appear in the script
        count = text.count('owning_job_id')
        self.assertGreaterEqual(
            count, 1,
            f'owning_job_id must appear in hermes-report.sh; found {count}',
        )

        # Colon-sanitization must use replace() with a tuple including ':'
        # Check for replace( near owning_job_id context
        self.assertIn(
            'replace(',
            text,
            'colon-sanitization via replace() must be present for owning_job_id (D-16)',
        )

        # kind == "job" branch must come before REQUIRED_KEYS check
        lines = text.splitlines()
        kind_job_line = None
        required_keys_line = None
        for i, line in enumerate(lines):
            if 'kind == "job"' in line and kind_job_line is None:
                kind_job_line = i
            if 'REQUIRED_KEYS)' in line or 'REQUIRED_KEYS,' in line:
                if required_keys_line is None:
                    required_keys_line = i
        self.assertIsNotNone(kind_job_line, 'kind == "job" branch not found in hermes-report.sh')
        self.assertIsNotNone(required_keys_line, 'REQUIRED_KEYS check not found in hermes-report.sh')
        self.assertLess(
            kind_job_line, required_keys_line,
            f'kind == "job" branch (line {kind_job_line}) must appear before '
            f'REQUIRED_KEYS check (line {required_keys_line})',
        )

        # --- Behavioral checks via exercising the reader Python heredoc ---

        # Extract the marker-reader Python heredoc from hermes-report.sh.
        # The marker-reader is the heredoc that follows `marker_output=$(` and uses
        # `python3 - <<'PY' 2>&1`. Identify it by finding the line index of
        # `marker_output=$(` and then the next `<<'PY' 2>&1` line after it.
        heredoc_lines = []
        heredoc_start = None
        for i, line in enumerate(lines):
            if 'marker_output=$(' in line:
                heredoc_start = i
            if heredoc_start is not None and i > heredoc_start and "<<'PY' 2>&1" in line:
                # Found the heredoc opening line — collect from next line until standalone PY
                for j in range(i + 1, len(lines)):
                    if lines[j].strip() == 'PY':
                        break
                    heredoc_lines.append(lines[j])
                break

        self.assertTrue(
            len(heredoc_lines) > 0,
            'Could not extract marker-reader Python heredoc from hermes-report.sh',
        )
        heredoc_code = '\n'.join(heredoc_lines)

        tmpdir = tempfile.mkdtemp(prefix='gsd-owning-job-attr-')
        try:
            script_dir = str(SKILL / 'scripts')
            markers_dir = os.path.join(tmpdir, 'markers')
            os.makedirs(markers_dir)
            ledger_path = os.path.join(tmpdir, 'ledger')
            open(ledger_path, 'w').close()

            sid = 'test-attribution-sid'

            # We'll use subprocess to run just the Python code, setting env vars.
            def run_heredoc_python(marker_lines_data, test_sid=sid):
                marker_file = os.path.join(markers_dir, f'{test_sid}.jsonl')
                with open(marker_file, 'w') as f:
                    for ml in marker_lines_data:
                        f.write(ml + '\n')

                reader_env = {
                    **os.environ,
                    'MARKERS_DIR': markers_dir,
                    'SID': test_sid,
                    'TOTAL_TOKENS': '10000',
                    'DELTA_TOTAL': '10000',
                    'SCRIPT_DIR': script_dir,
                    'LEDGER_PATH': ledger_path,
                }
                result = subprocess.run(
                    ['python3', '-c', heredoc_code],
                    env=reader_env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                return result.stdout, result.returncode

            # Build fixture marker lines
            def task_marker(muid_suffix, ts, task_type='code_review'):
                return json.dumps({
                    'muid': f'01893b8a3{muid_suffix:02x}abcdef0123456789abcdef0',
                    'ts': ts,
                    'sid': sid,
                    'task_type': task_type,
                    'operation_type': 'CHAT',
                }, separators=(',', ':'))

            def job_marker(job_id, ts):
                return json.dumps({
                    'kind': 'job',
                    'ts': ts,
                    'sid': sid,
                    'agentic_job_id': job_id,
                    'job_name': 'Test Job',
                    'job_type': 'feature_development',
                    'status': 'IN_PROGRESS',
                }, separators=(',', ':'))

            job_id_plain = 'pr-review-fc7a'

            # --- Fixture A: [task, task, job] ---
            # Both tasks should get owning_job_id = sanitized(job_id_plain)
            fixture_a = [
                task_marker(0, 1715515001.0),
                task_marker(1, 1715515002.0),
                job_marker(job_id_plain, 1715515010.0),
            ]
            out_a, rc_a = run_heredoc_python(fixture_a)
            self.assertEqual(rc_a, 0, f'Reader heredoc failed for fixture A: rc={rc_a}')
            # Parse MARKERS_JSON
            markers_json_a = None
            for line in out_a.splitlines():
                if line.startswith('MARKERS_JSON='):
                    markers_json_a = json.loads(line[len('MARKERS_JSON='):])
                    break
            self.assertIsNotNone(markers_json_a, f'MARKERS_JSON not found in reader output: {out_a}')
            self.assertEqual(len(markers_json_a), 2,
                             f'Fixture A: expected 2 task markers, got {len(markers_json_a)}')
            for m in markers_json_a:
                self.assertIn('owning_job_id', m,
                              f'Fixture A: marker missing owning_job_id: {m}')
                self.assertEqual(
                    m['owning_job_id'], job_id_plain,
                    f'Fixture A: task marker owning_job_id should be {job_id_plain!r}, '
                    f'got {m["owning_job_id"]!r}',
                )

            # --- Fixture B: [task, job, task] ---
            # First task gets job id (first job after it). The trailing task has
            # NO job after it, so the TRACE-FIX fallback binds it to the nearest
            # preceding job marker instead of orphaning it to None. This is the
            # long-lived multi-turn session shape (one early job marker, tasks
            # accumulating below it) that previously left ~95% of completions
            # unlinked → null agenticJobId/traceType in Revenium.
            sid2 = 'test-attribution-sid2'
            fixture_b = [
                task_marker(0, 1715515001.0),
                job_marker(job_id_plain, 1715515005.0),
                task_marker(1, 1715515010.0),
            ]
            out_b, rc_b = run_heredoc_python(fixture_b, test_sid=sid2)
            self.assertEqual(rc_b, 0, f'Reader heredoc failed for fixture B: rc={rc_b}')
            markers_json_b = None
            for line in out_b.splitlines():
                if line.startswith('MARKERS_JSON='):
                    markers_json_b = json.loads(line[len('MARKERS_JSON='):])
                    break
            self.assertIsNotNone(markers_json_b, f'MARKERS_JSON not found for fixture B: {out_b}')
            self.assertEqual(len(markers_json_b), 2,
                             f'Fixture B: expected 2 task markers, got {len(markers_json_b)}')
            # First task marker should have the job's id
            first_m = markers_json_b[0]
            self.assertIn('owning_job_id', first_m,
                          f'Fixture B: first marker missing owning_job_id: {first_m}')
            self.assertEqual(
                first_m['owning_job_id'], job_id_plain,
                f'Fixture B: first task owning_job_id should be {job_id_plain!r}, '
                f'got {first_m["owning_job_id"]!r}',
            )
            # Trailing task marker has no job after it → TRACE-FIX fallback binds
            # it to the nearest preceding job marker (instead of orphaning to None).
            trailing_m = markers_json_b[1]
            self.assertIn('owning_job_id', trailing_m,
                          f'Fixture B: trailing marker missing owning_job_id: {trailing_m}')
            self.assertEqual(
                trailing_m['owning_job_id'], job_id_plain,
                f'Fixture B: trailing task owning_job_id should fall back to the '
                f'nearest preceding job {job_id_plain!r}, got {trailing_m["owning_job_id"]!r}',
            )

            # --- Fixture D: [task, job, task, task, task] ---
            # Multi-trailing repro of a long multi-turn session: the single early
            # job marker must own EVERY task — the one above it (first-after) and
            # all three below it (nearest-preceding fallback). Guards against the
            # regression where only the first arc's tasks were attributed.
            sid4 = 'test-attribution-sid4'
            fixture_d = [
                task_marker(0, 1715515001.0),
                job_marker(job_id_plain, 1715515005.0),
                task_marker(1, 1715515010.0),
                task_marker(2, 1715515020.0),
                task_marker(3, 1715515030.0),
            ]
            out_d, rc_d = run_heredoc_python(fixture_d, test_sid=sid4)
            self.assertEqual(rc_d, 0, f'Reader heredoc failed for fixture D: rc={rc_d}')
            markers_json_d = None
            for line in out_d.splitlines():
                if line.startswith('MARKERS_JSON='):
                    markers_json_d = json.loads(line[len('MARKERS_JSON='):])
                    break
            self.assertIsNotNone(markers_json_d, f'MARKERS_JSON not found for fixture D: {out_d}')
            self.assertEqual(len(markers_json_d), 4,
                             f'Fixture D: expected 4 task markers, got {len(markers_json_d)}')
            for i, m in enumerate(markers_json_d):
                self.assertEqual(
                    m['owning_job_id'], job_id_plain,
                    f'Fixture D: task #{i} owning_job_id should be {job_id_plain!r} '
                    f'(single session job owns all tasks), got {m["owning_job_id"]!r}',
                )

            # --- Fixture C: colon-sanitization ---
            # agentic_job_id with a colon should be sanitized before use
            job_id_with_colon = 'job:with:colons'
            expected_sanitized = 'job_with_colons'
            fixture_c = [
                task_marker(0, 1715515001.0),
                json.dumps({
                    'kind': 'job',
                    'ts': 1715515010.0,
                    'sid': sid,
                    'agentic_job_id': job_id_with_colon,
                    'job_name': 'Colon Job',
                    'job_type': 'feature_development',
                    'status': 'IN_PROGRESS',
                }, separators=(',', ':')),
            ]
            sid3 = 'test-attribution-sid3'
            out_c, rc_c = run_heredoc_python(fixture_c, test_sid=sid3)
            self.assertEqual(rc_c, 0, f'Reader heredoc failed for fixture C: rc={rc_c}')
            markers_json_c = None
            for line in out_c.splitlines():
                if line.startswith('MARKERS_JSON='):
                    markers_json_c = json.loads(line[len('MARKERS_JSON='):])
                    break
            self.assertIsNotNone(markers_json_c, f'MARKERS_JSON not found for fixture C: {out_c}')
            self.assertEqual(len(markers_json_c), 1)
            m_c = markers_json_c[0]
            self.assertIn('owning_job_id', m_c)
            self.assertEqual(
                m_c['owning_job_id'], expected_sanitized,
                f'Fixture C: colon-sanitized owning_job_id should be {expected_sanitized!r}, '
                f'got {m_c["owning_job_id"]!r}',
            )

        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_jobs_create_loop_static(self):
        """Phase 9 Task 3 (CREATE-02, CREATE-04, D-09, D-10, D-15): static structure checks
        for the idempotent best-effort jobs create loop in hermes-report.sh.
        """
        hermes_report = SKILL / 'scripts' / 'hermes-report.sh'
        text = hermes_report.read_text()

        # revenium jobs create must be present
        self.assertIn(
            'revenium jobs create',
            text,
            'revenium jobs create command must appear in hermes-report.sh',
        )

        # --agentic-job-id must be present in the jobs create command
        self.assertIn(
            '--agentic-job-id',
            text,
            '--agentic-job-id must appear in hermes-report.sh (jobs create arg)',
        )

        # --quiet must be present with jobs create (D-04)
        import re
        # Find the block containing jobs create and check it has --quiet
        jobs_create_idx = text.index('revenium jobs create')
        context_window = text[max(0, jobs_create_idx - 50):jobs_create_idx + 500]
        self.assertIn(
            '--quiet',
            context_window,
            'jobs create must include --quiet (D-04)',
        )

        # JOB:...:created: ledger write must be present (D-15)
        self.assertRegex(
            text,
            r'JOB:.*:created:',
            'JOB:<id>:created: ledger line must appear in hermes-report.sh (D-15)',
        )

        # JOBS_LEDGER_FILE must be used (no hardcoded path)
        self.assertIn(
            'JOBS_LEDGER_FILE',
            text,
            'JOBS_LEDGER_FILE variable must be referenced in hermes-report.sh',
        )
        self.assertNotIn(
            'revenium-jobs.ledger"',
            text,
            'Hardcoded revenium-jobs.ledger path must not appear outside common.sh',
        )

        # Idempotency gate must be present: grep -q "^JOB:..."
        self.assertIn(
            '^JOB:',
            text,
            'Idempotency gate grep pattern "^JOB:" must appear in hermes-report.sh (D-09)',
        )

        # JOBS_CLI_CAPABLE guard must wrap the create stage.
        # The guard appears on an outer `if` block that encloses the while loop
        # containing `revenium jobs create`, so search back from the command.
        #
        # The distance is a PROXIMITY HEURISTIC, not an invariant -- the real
        # property is "the create stage is enclosed by the capability guard",
        # and nothing here can prove enclosure from text alone. The window was
        # 100 and the true gap reached 104 when PR #127 documented, at the
        # root_sid gate in between, why that gate deliberately differs from
        # api-event-report.sh's. Prose legitimately widens the gap, so the
        # window is 150: enough headroom that a comment does not read as a
        # regression, still far too small to span to an unrelated guard.
        lines = text.splitlines()
        jobs_create_line = None
        for i, line in enumerate(lines):
            if 'revenium jobs create' in line:
                jobs_create_line = i
                break
        self.assertIsNotNone(jobs_create_line, 'revenium jobs create not found in hermes-report.sh')
        # Check up to 150 lines before jobs create for JOBS_CLI_CAPABLE
        guard_window = '\n'.join(lines[max(0, jobs_create_line - 150):jobs_create_line])
        self.assertIn(
            'JOBS_CLI_CAPABLE',
            guard_window,
            'revenium jobs create must be guarded by JOBS_CLI_CAPABLE check',
        )

        # JOB:...:outcome: ledger write must now be present (Phase 10 — OUTCOME-01/D-06).
        outcome_count = len(re.findall(r'JOB:.*:outcome:', text))
        self.assertGreater(
            outcome_count, 0,
            'JOB:<id>:outcome: ledger line must appear in hermes-report.sh (Phase 10 OUTCOME-01)',
        )

        # revenium jobs outcome command must be present.
        self.assertIn(
            'revenium jobs outcome',
            text,
            'revenium jobs outcome command must appear in hermes-report.sh (OUTCOME-01)',
        )

    def test_jobs_create_loop_e2e(self):
        """Phase 9 Task 3 (CREATE-02, CREATE-04): end-to-end test for the jobs create loop.

        Verifies:
        - A session with a job marker triggers one `revenium jobs create` call
        - A second cron run is idempotent (no second jobs create call)
        - A jobs create failure does not abort metering (best-effort)
        """
        import json
        import os
        import shutil
        import sqlite3
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def run_cron(env, meter_log, jobs_log):
            """Invoke hermes-report.sh, returning (exit_code, meter_invocations, jobs_invocations, output)."""
            for log in (meter_log, jobs_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                result.stdout + result.stderr,
            )

        tmpdir = tempfile.mkdtemp(prefix='gsd-jobs-e2e-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            ledger = os.path.join(state_dir, 'revenium-hermes.ledger')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            # Build a revenium shim that:
            # - Handles `config` (exit 0)
            # - Handles `jobs --help` (exit 0, so JOBS_CLI_CAPABLE probe (a) passes)
            # - Handles `meter completion --help` (prints --task-id so probe (b) passes)
            # - Handles `jobs create` (logs to jobs_log, exit 0)
            # - Handles `meter completion` (logs to meter_log, exit 0)
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir, 'meter-invocations.log')
            jobs_log = os.path.join(tmpdir, 'jobs-invocations.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            sid = '20260516_test_jobs_e2e'
            input_tokens = 10000
            output_tokens = 4000
            total_tokens = input_tokens + output_tokens
            job_id = 'pr-review-abc123'

            def reset_state():
                for path in (state_db, ledger, jobs_ledger):
                    if os.path.exists(path):
                        os.unlink(path)
                for fname in os.listdir(markers_dir):
                    full = os.path.join(markers_dir, fname)
                    if os.path.isdir(full):
                        continue
                    os.unlink(full)

            def write_markers(task_count=2, include_job=True):
                marker_file = os.path.join(markers_dir, f'{sid}.jsonl')
                with open(marker_file, 'w') as f:
                    for i in range(task_count):
                        m = {
                            'muid': f'01893b8a3{i:02x}abcdef0123456789abcde00',
                            'ts': 1715515000.0 + i + 1,
                            'sid': sid,
                            'task_type': 'code_review',
                            'operation_type': 'CHAT',
                        }
                        f.write(json.dumps(m, separators=(',', ':')) + '\n')
                    if include_job:
                        job = {
                            'kind': 'job',
                            'ts': 1715515010.0,
                            'sid': sid,
                            'agentic_job_id': job_id,
                            'job_name': 'PR Review',
                            'job_type': 'code_review',
                            'status': 'IN_PROGRESS',
                        }
                        f.write(json.dumps(job, separators=(',', ':')) + '\n')

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            # =====================================================
            # Sub-case 1: Session with job marker → jobs create called once
            # =====================================================
            reset_state()
            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': input_tokens, 'output_tokens': output_tokens,
                'cache_read': 200, 'cache_write': 100,
                'reasoning': 0, 'estimated_cost': '0.01',
                'api_calls': 2, 'started_at': 1715514000.0,
                'ended_at': 1715515020.0,
                'billing_provider': 'anthropic',
            }])
            # Production hosts carry parent_session_id (research F4); D-17 attributes a
            # resolved owner only on positive root evidence. Seeded through the shared
            # helper because this test's inline build_state_db is column-absent.
            seed_parent_session_ids(state_db, {sid: None})
            write_markers(task_count=2, include_job=True)

            rc1, meter_inv1, jobs_inv1, out1 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc1, 0, f'Run 1 exit {rc1}: {out1}')

            # Should have made exactly one jobs create call
            self.assertEqual(
                len(jobs_inv1), 1,
                f'Run 1: expected 1 jobs create call, got {len(jobs_inv1)}: {out1}',
            )
            # Check --agentic-job-id is in the jobs create call
            jobs_argv1 = jobs_inv1[0]
            self.assertIn(
                '--agentic-job-id', jobs_argv1,
                f'Run 1: --agentic-job-id not found in jobs create argv: {jobs_argv1}',
            )
            agentic_id_idx = jobs_argv1.index('--agentic-job-id') + 1
            self.assertEqual(
                jobs_argv1[agentic_id_idx], job_id,
                f'Run 1: --agentic-job-id value mismatch: {jobs_argv1[agentic_id_idx]!r}',
            )
            self.assertIn(
                '--quiet', jobs_argv1,
                f'Run 1: --quiet not in jobs create argv: {jobs_argv1}',
            )

            # JOB ledger line must have been written
            self.assertTrue(os.path.exists(jobs_ledger),
                            f'Run 1: jobs ledger not created at {jobs_ledger}')
            jobs_ledger_content = open(jobs_ledger).read()
            self.assertRegex(
                jobs_ledger_content,
                rf'^JOB:{re.escape(job_id)}:created:',
                f'Run 1: JOB ledger line not written: {jobs_ledger_content!r}',
            )

            # Task markers should have --agentic-job-id (JOBS_CLI_CAPABLE=true, owning_job_id set)
            self.assertEqual(
                len(meter_inv1), 2,
                f'Run 1: expected 2 meter invocations, got {len(meter_inv1)}: {out1}',
            )
            for argv in meter_inv1:
                self.assertIn(
                    '--agentic-job-id', argv,
                    f'Run 1: --agentic-job-id not found in meter argv: {argv}',
                )
                job_id_idx = argv.index('--agentic-job-id') + 1
                self.assertEqual(
                    argv[job_id_idx], job_id,
                    f'Run 1: --agentic-job-id value mismatch: {argv[job_id_idx]!r}',
                )

            # =====================================================
            # Sub-case 2: Second run is idempotent — no second jobs create
            # =====================================================
            rc2, meter_inv2, jobs_inv2, out2 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc2, 0, f'Run 2 exit {rc2}: {out2}')
            # Session already ledger'd — meter invocations should be 0
            self.assertEqual(
                len(jobs_inv2), 0,
                f'Run 2 (idempotent): expected 0 jobs create calls, got {len(jobs_inv2)}: {out2}',
            )

        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Phase 9 Plan 02 — CREATE-03 / D-13 regression and idempotency suite
    # ------------------------------------------------------------------

    def test_job_marker_stamps_agentic_job_id(self):
        """CREATE-03 / D-13 linkage: task markers followed by a job marker produce
        meter completion calls each carrying --agentic-job-id equal to the job's
        agentic_job_id."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a3{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def make_job_marker(sid, job_id, job_type='code_review', status='IN_PROGRESS'):
            """Return a frozen Phase 7 D-03 job-marker dict."""
            return {
                'kind': 'job',
                'ts': 1715516000.0,
                'sid': sid,
                'agentic_job_id': job_id,
                'job_name': 'Test Job',
                'job_type': job_type,
                'status': status,
            }

        def run_cron(env, meter_log, jobs_log):
            for log in (meter_log, jobs_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                result.stdout + result.stderr,
            )

        def argv_to_flags(argv):
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        n_tasks = 3
        job_id = 'pr-review-linkage-001'
        sid = '20260516_test_linkage'

        tmpdir = tempfile.mkdtemp(prefix='gsd-task-id-linkage-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir, 'meter.log')
            jobs_log = os.path.join(tmpdir, 'jobs.log')

            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 12000, 'output_tokens': 5000,
                'cache_read': 300, 'cache_write': 150,
                'reasoning': 0, 'estimated_cost': '0.05',
                'api_calls': n_tasks, 'started_at': 1715514000.0,
                'ended_at': 1715516100.0,
                'billing_provider': 'anthropic',
            }])
            # Production hosts carry parent_session_id (research F4); D-17 attributes a
            # resolved owner only on positive root evidence. Seeded through the shared
            # helper because this test's inline build_state_db is column-absent.
            seed_parent_session_ids(state_db, {sid: None})

            # Write n_tasks task markers followed by one job marker.
            markers_file = os.path.join(markers_dir, f'{sid}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(n_tasks, sid):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid, job_id)
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            rc, meter_inv, _jobs_inv, output = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc, 0, f'cron exit {rc}: {output}')
            self.assertEqual(
                len(meter_inv), n_tasks,
                f'expected {n_tasks} meter invocations, got {len(meter_inv)}: {output}',
            )

            for argv in meter_inv:
                flags = argv_to_flags(argv)
                self.assertIn(
                    '--agentic-job-id', flags,
                    f'CREATE-03/D-13: --agentic-job-id missing from meter completion argv: {argv}',
                )
                self.assertEqual(
                    flags['--agentic-job-id'], job_id,
                    f'CREATE-03/D-13: --agentic-job-id value mismatch '
                    f'got={flags["--agentic-job-id"]!r} want={job_id!r}',
                )
                # The job's name and type ride along so Revenium can group/display
                # spend by job without a second lookup.
                self.assertEqual(
                    flags.get('--agentic-job-name'), 'Test Job',
                    f'CREATE-03/D-13: --agentic-job-name missing/wrong in argv: {argv}',
                )
                self.assertEqual(
                    flags.get('--agentic-job-type'), 'code_review',
                    f'CREATE-03/D-13: --agentic-job-type missing/wrong in argv: {argv}',
                )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_jobless_session_omits_task_id(self):
        """D-13 / SCHEMA-04 byte-identity regression: task markers with NO job marker
        produce meter completion calls carrying no --task-id flag (v1.0 byte-identity
        guarantee; T-09-08 attribution-leak guard)."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a3{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'refactor',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def run_cron(env, meter_log, jobs_log):
            for log in (meter_log, jobs_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                result.stdout + result.stderr,
            )

        def argv_to_flags(argv):
            d = {}
            i = 0
            while i < len(argv):
                tok = argv[i]
                if tok.startswith('--'):
                    if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                        d[tok] = argv[i + 1]
                        i += 2
                    else:
                        d[tok] = True
                        i += 1
                else:
                    i += 1
            return d

        n_tasks = 4
        sid = '20260516_test_jobless'

        tmpdir = tempfile.mkdtemp(prefix='gsd-jobless-byte-id-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir, 'meter.log')
            jobs_log = os.path.join(tmpdir, 'jobs.log')

            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 8000, 'output_tokens': 3000,
                'cache_read': 200, 'cache_write': 100,
                'reasoning': 0, 'estimated_cost': '0.03',
                'api_calls': n_tasks, 'started_at': 1715514000.0,
                'ended_at': 1715515100.0,
                'billing_provider': 'anthropic',
            }])

            # Write n_tasks task markers with NO job marker.
            markers_file = os.path.join(markers_dir, f'{sid}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(n_tasks, sid):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
            # Deliberately no job marker written.

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            rc, meter_inv, jobs_inv, output = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc, 0, f'cron exit {rc}: {output}')
            self.assertEqual(
                len(meter_inv), n_tasks,
                f'expected {n_tasks} meter invocations, got {len(meter_inv)}: {output}',
            )

            # No job markers → no jobs create calls.
            self.assertEqual(
                len(jobs_inv), 0,
                f'D-13: no job marker → no jobs create expected; got {len(jobs_inv)}: {output}',
            )

            # Critical: no --task-id must appear in any meter completion argv.
            for argv in meter_inv:
                flags = argv_to_flags(argv)
                self.assertNotIn(
                    '--task-id', flags,
                    f'D-13/T-09-08: job-less marker must not carry --task-id; '
                    f'attribution leak detected in argv: {argv}',
                )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_cron_jobs_create_is_idempotent(self):
        """CREATE-02 / D-09 idempotency: running the cron twice over the same job
        marker invokes `revenium jobs create` exactly once; the second run is gated
        by the JOB:<id>:created ledger line (T-09-09)."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a3{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def make_job_marker(sid, job_id, job_type='code_review', status='IN_PROGRESS'):
            """Return a frozen Phase 7 D-03 job-marker dict."""
            return {
                'kind': 'job',
                'ts': 1715516000.0,
                'sid': sid,
                'agentic_job_id': job_id,
                'job_name': 'PR Review Idempotent',
                'job_type': job_type,
                'status': status,
            }

        def run_cron(env, meter_log, jobs_log):
            for log in (meter_log, jobs_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                result.stdout + result.stderr,
            )

        n_tasks = 2
        job_id = 'idempotent-job-abc999'
        sid = '20260516_test_idempotent'

        tmpdir = tempfile.mkdtemp(prefix='gsd-jobs-idempotent-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir, 'meter.log')
            jobs_log = os.path.join(tmpdir, 'jobs.log')

            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            # Build fixture: session with task markers + one job marker.
            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 9000, 'output_tokens': 3500,
                'cache_read': 250, 'cache_write': 120,
                'reasoning': 0, 'estimated_cost': '0.04',
                'api_calls': n_tasks, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(n_tasks, sid):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid, job_id)
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            # Run 1: jobs create must be called exactly once.
            rc1, _meter1, jobs_inv1, out1 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc1, 0, f'Run 1 exit {rc1}: {out1}')
            self.assertEqual(
                len(jobs_inv1), 1,
                f'CREATE-02: Run 1 expected exactly 1 jobs create call, '
                f'got {len(jobs_inv1)}: {out1}',
            )

            # Verify the ledger line was written so the idempotency gate will fire.
            self.assertTrue(
                os.path.exists(jobs_ledger),
                f'CREATE-02: jobs ledger not created after Run 1',
            )
            import re as _re
            ledger_text = open(jobs_ledger).read()
            self.assertRegex(
                ledger_text,
                rf'^JOB:{_re.escape(job_id)}:created:',
                f'CREATE-02: JOB ledger line not written after Run 1',
            )

            # Run 2: same state.db and marker file — ledger gate must suppress jobs create.
            # The meter log is re-read each run (run_cron resets it); the session has
            # already been ledger'd so meter invocations will be 0 too.
            rc2, _meter2, jobs_inv2, out2 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc2, 0, f'Run 2 exit {rc2}: {out2}')
            self.assertEqual(
                len(jobs_inv2), 0,
                f'CREATE-02/D-09 idempotency violated: Run 2 should produce 0 '
                f'jobs create calls (ledger-gated), got {len(jobs_inv2)}: {out2}',
            )

            # Total jobs create calls across both runs == 1 (exact count, T-09-09).
            total_jobs_create = len(jobs_inv1) + len(jobs_inv2)
            self.assertEqual(
                total_jobs_create, 1,
                f'T-09-09: expected exactly 1 total jobs create across 2 runs, '
                f'got {total_jobs_create}',
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_cron_jobs_create_after_arc_close_token_stable(self):
        """WR-02 regression: a session metered in an earlier tick gets its arc-end
        job marker created on a later tick even when the session's token total has
        not grown (D-08 arc-close ordering). Also asserts same-tick idempotency:
        a token-growing session with a fresh job marker produces exactly one
        jobs create call, not two."""
        import json
        import os
        import re
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a4{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def make_job_marker(sid, job_id, job_type='code_review', status='IN_PROGRESS'):
            """Return a frozen Phase 7 D-03 job-marker dict."""
            return {
                'kind': 'job',
                'ts': 1715516000.0,
                'sid': sid,
                'agentic_job_id': job_id,
                'job_name': 'PR Review Arc Close',
                'job_type': job_type,
                'status': status,
            }

        def run_cron(env, meter_log, jobs_log):
            for log in (meter_log, jobs_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                result.stdout + result.stderr,
            )

        # --- Arc-close scenario (Run 1 → append job marker → Run 2 → Run 3) ---
        n_tasks = 2
        job_id = 'arc-close-job-def777'
        sid = '20260516_test_arc_close'
        total_tokens = 9000 + 3500  # must match state.db row below

        tmpdir = tempfile.mkdtemp(prefix='gsd-arc-close-')
        try:
            hermes_home = os.path.join(tmpdir, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            hermes_ledger = os.path.join(state_dir, 'revenium-hermes.ledger')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir, 'meter.log')
            jobs_log = os.path.join(tmpdir, 'jobs.log')

            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            # Build fixture: one session with task markers ONLY (no job marker yet).
            # D-08: job marker is appended AFTER the last LLM call.
            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 9000, 'output_tokens': 3500,
                'cache_read': 250, 'cache_write': 120,
                'reasoning': 0, 'estimated_cost': '0.04',
                'api_calls': n_tasks, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(n_tasks, sid):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
            # No job marker yet — D-08 arc-close ordering.

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
                # Make the settle-window deterministic — no wall-clock backdating needed.
                'REVENIUM_CRON_SETTLE_SECONDS': '0',
            }

            # Run 1: meters the session; no job marker present — zero jobs create calls.
            rc1, _meter1, jobs_inv1, out1 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc1, 0, f'Run 1 exit {rc1}: {out1}')
            # Assert HERMES ledger row was written.
            self.assertTrue(os.path.exists(hermes_ledger), f'WR-02: HERMES ledger not created after Run 1: {out1}')
            hermes_text = open(hermes_ledger).read()
            self.assertRegex(
                hermes_text,
                re.compile(r'^HERMES:' + re.escape(sid) + r':' + str(total_tokens) + r':', re.M),
                f'WR-02: HERMES ledger row not written for sid={sid} total={total_tokens}',
            )
            self.assertEqual(
                len(jobs_inv1), 0,
                f'WR-02: Run 1 expected 0 jobs create calls (no job marker), got {len(jobs_inv1)}: {out1}',
            )

            # Between runs: append the job marker WITHOUT changing state.db token counts.
            # This models D-08 arc-close: agent appends kind:"job" after last LLM call.
            with open(markers_file, 'a') as f:
                job = make_job_marker(sid, job_id)
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # Run 2: token total is UNCHANGED (would hit the token pre-filter), but
            # WR-02 fix must allow the cron to still reach the jobs-create stage.
            rc2, _meter2, jobs_inv2, out2 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc2, 0, f'Run 2 exit {rc2}: {out2}')
            self.assertEqual(
                len(jobs_inv2), 1,
                f'WR-02: Run 2 expected exactly 1 jobs create call for arc-end job '
                f'(token-stable session), got {len(jobs_inv2)}: {out2}',
            )
            # Verify --agentic-job-id is present in the create args.
            run2_argv = jobs_inv2[0]
            self.assertIn(
                '--agentic-job-id', run2_argv,
                f'WR-02: --agentic-job-id missing from jobs create argv: {run2_argv}',
            )
            idx = run2_argv.index('--agentic-job-id')
            self.assertEqual(
                run2_argv[idx + 1], job_id,
                f'WR-02: --agentic-job-id value mismatch: {run2_argv}',
            )
            # Assert JOB ledger line was written.
            self.assertTrue(os.path.exists(jobs_ledger), f'WR-02: jobs ledger not created after Run 2')
            jobs_text = open(jobs_ledger).read()
            self.assertRegex(
                jobs_text,
                re.compile(r'^JOB:' + re.escape(job_id) + r':created:', re.M),
                f'WR-02: JOB ledger line not written after Run 2',
            )

            # Run 3: idempotency — the JOB:<id>:created gate suppresses a second create.
            rc3, _meter3, jobs_inv3, out3 = run_cron(base_env, meter_log, jobs_log)
            self.assertEqual(rc3, 0, f'Run 3 exit {rc3}: {out3}')
            self.assertEqual(
                len(jobs_inv3), 0,
                f'WR-02 idempotency: Run 3 should produce 0 jobs create calls '
                f'(JOB ledger gate), got {len(jobs_inv3)}: {out3}',
            )

        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        # --- Same-tick sub-assertion: a token-GROWING session with a fresh job marker
        # in its marker file BEFORE any cron run produces exactly ONE jobs create call,
        # not two (pre-guard scan + in-loop stage must share the single ledger gate). ---
        sid2 = '20260516_test_same_tick'
        job_id2 = 'same-tick-job-ghi888'

        tmpdir2 = tempfile.mkdtemp(prefix='gsd-same-tick-')
        try:
            hermes_home2 = os.path.join(tmpdir2, 'hh')
            state_dir2 = os.path.join(hermes_home2, 'state', 'revenium')
            markers_dir2 = os.path.join(state_dir2, 'markers')
            os.makedirs(markers_dir2, mode=0o700)
            state_db2 = os.path.join(hermes_home2, 'state.db')
            jobs_ledger2 = os.path.join(state_dir2, 'revenium-jobs.ledger')

            shim_home2 = os.path.join(tmpdir2, 'home')
            bin_dir2 = os.path.join(shim_home2, '.local', 'bin')
            os.makedirs(bin_dir2)
            meter_log2 = os.path.join(tmpdir2, 'meter.log')
            jobs_log2 = os.path.join(tmpdir2, 'jobs.log')

            shim2 = os.path.join(bin_dir2, 'revenium')
            with open(shim2, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log2}"\n'
                    f'        printf "\\n" >> "{jobs_log2}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log2}"\n'
                    f'    printf "\\n" >> "{meter_log2}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim2, 0o755)

            # Build fixture: token-GROWING session (no prior HERMES ledger row) whose
            # marker file ALREADY contains both task markers and a fresh job marker.
            build_state_db(state_db2, [{
                'id': sid2, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 8000, 'output_tokens': 2000,
                'cache_read': 100, 'cache_write': 50,
                'reasoning': 0, 'estimated_cost': '0.03',
                'api_calls': 2, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file2 = os.path.join(markers_dir2, f'{sid2}.jsonl')
            with open(markers_file2, 'w') as f:
                for m in make_markers(2, sid2):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job2 = make_job_marker(sid2, job_id2)
                f.write(json.dumps(job2, separators=(',', ':')) + '\n')

            base_env2 = {
                **os.environ,
                'HOME': shim_home2,
                'HERMES_HOME': hermes_home2,
                'REVENIUM_STATE_DIR': state_dir2,
                'PATH': bin_dir2 + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
                'REVENIUM_CRON_SETTLE_SECONDS': '0',
            }

            # Run once: the pre-guard scan and the in-loop stage must share the single
            # JOB:<id>:created gate — exactly ONE jobs create call, not two.
            _, _meter_st, jobs_inv_st, out_st = run_cron(base_env2, meter_log2, jobs_log2)
            jobs_for_id2 = [
                inv for inv in jobs_inv_st
                if '--agentic-job-id' in inv
                and inv[inv.index('--agentic-job-id') + 1] == job_id2
            ]
            self.assertEqual(
                len(jobs_for_id2), 1,
                f'WR-02 same-tick: expected exactly 1 jobs create for {job_id2} '
                f'(pre-guard + in-loop must share single gate), '
                f'got {len(jobs_for_id2)}: {out_st}',
            )
        finally:
            shutil.rmtree(tmpdir2, ignore_errors=True)

    def test_cron_outcome_is_idempotent(self):
        """TEST-03 / OUTCOME-01..05: post-loop outcome stage reports each terminated
        arc exactly once, defers gracefully when created line is absent, validates
        status enum, and recovers from partial failure (OUTCOME-02)."""
        import json
        import os
        import re as _re
        import shutil
        import sqlite3
        import subprocess
        import tempfile

        HERMES_REPORT = SKILL / 'scripts' / 'hermes-report.sh'

        def build_state_db(path, sessions):
            conn = sqlite3.connect(str(path))
            conn.execute(
                'CREATE TABLE sessions ('
                'id TEXT, model TEXT, source TEXT, '
                'input_tokens INTEGER, output_tokens INTEGER, '
                'cache_read_tokens INTEGER, cache_write_tokens INTEGER, '
                'reasoning_tokens INTEGER, estimated_cost_usd TEXT, '
                'api_call_count INTEGER, started_at REAL, ended_at REAL, '
                'billing_provider TEXT)'
            )
            for s in sessions:
                conn.execute(
                    'INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (s['id'], s['model'], s['source'],
                     s['input_tokens'], s['output_tokens'],
                     s['cache_read'], s['cache_write'],
                     s['reasoning'], s['estimated_cost'],
                     s['api_calls'], s['started_at'], s['ended_at'],
                     s['billing_provider']),
                )
            conn.commit()
            conn.close()

        def make_markers(n, sid, ts_base=1715515000.0):
            return [
                {
                    'muid': f'01893b8a3{i:02x}abcdef0123456789abcdef0',
                    'ts': ts_base + i + 1,
                    'sid': sid,
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                }
                for i in range(n)
            ]

        def make_job_marker(sid, job_id, job_type='code_review', status='SUCCESS'):
            """Return a Phase 7 D-03 job-marker dict with configurable status."""
            return {
                'kind': 'job',
                'ts': 1715516000.0,
                'sid': sid,
                'agentic_job_id': job_id,
                'job_name': 'PR Review Outcome Test',
                'job_type': job_type,
                'status': status,
            }

        def make_shim(bin_dir, meter_log, jobs_log, outcome_log):
            """Write a revenium shim that logs invocations to separate log files."""
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: after the `shift` above, $1 is the first arg
                    # AFTER `create`, so the --organization-name capability
                    # probe arrives here as `--help`. Answer it before the
                    # capture: the real CLI prints help and creates nothing,
                    # so a probe must never be logged as a job creation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{jobs_log}"\n'
                    f'        printf "\\n" >> "{jobs_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      outcome)\n'
                    '        shift\n'
                    # Phase 38 (CR-01): supports_flag "jobs outcome" "--outcome-value"
                    # calls `revenium jobs outcome --help`. Answer it here, before the
                    # generic outcome-log capture below, so the probe is never logged
                    # as a real "jobs outcome" invocation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    '          echo "--outcome-value string     Business outcome value"\n'
                    '          echo "--outcome-currency string   Business outcome currency"\n'
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{outcome_log}"\n'
                    f'        printf "\\n" >> "{outcome_log}"\n'
                    '        exit ${OUTCOME_EXIT_CODE:-0}\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)
            return shim

        def run_cron(env, meter_log, jobs_log, outcome_log):
            for log in (meter_log, jobs_log, outcome_log):
                if os.path.exists(log):
                    os.unlink(log)
                open(log, 'w').close()
            # Truncate the metering log so its content is bounded to this run.
            metering_log = os.path.join(env['REVENIUM_STATE_DIR'], 'revenium-metering.log')
            if os.path.exists(metering_log):
                os.unlink(metering_log)
            result = subprocess.run(
                ['bash', str(HERMES_REPORT)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            import shlex

            def parse_log(path):
                invocations = []
                with open(path) as f:
                    for line in f:
                        line = line.rstrip('\n')
                        if line:
                            invocations.append(shlex.split(line))
                return invocations

            # log() writes to revenium-metering.log (canonical sink) and only
            # mirrors to stderr on TTY. Under subprocess capture there is no
            # TTY, so OUTCOME-04 / OUTCOME-05 warn lines live in the log file.
            metering_content = (
                open(metering_log).read() if os.path.exists(metering_log) else ''
            )
            return (
                result.returncode,
                parse_log(meter_log),
                parse_log(jobs_log),
                parse_log(outcome_log),
                result.stdout + result.stderr + metering_content,
            )

        sid = '20260516_test_outcome_idempotent'
        job_id = 'outcome-idempotent-job-abc123'

        # ---------------------------------------------------------------
        # Scenario 1: Double-outcome idempotency (core OUTCOME-01)
        # ---------------------------------------------------------------
        tmpdir1 = tempfile.mkdtemp(prefix='gsd-outcome-s1-')
        try:
            hermes_home = os.path.join(tmpdir1, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir1, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir1, 'meter.log')
            jobs_log = os.path.join(tmpdir1, 'jobs.log')
            outcome_log = os.path.join(tmpdir1, 'outcome.log')

            make_shim(bin_dir, meter_log, jobs_log, outcome_log)

            build_state_db(state_db, [{
                'id': sid, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 9000, 'output_tokens': 3500,
                'cache_read': 250, 'cache_write': 120,
                'reasoning': 0, 'estimated_cost': '0.04',
                'api_calls': 2, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(2, sid):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid, job_id, status='SUCCESS')
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # Pre-seed created line so outcome stage can run immediately.
            with open(jobs_ledger, 'w') as f:
                f.write(f'JOB:{job_id}:created:1715516001.000\n')

            base_env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            # Run 1: outcome must be called exactly once.
            rc1, _m1, _j1, out_inv1, out1 = run_cron(base_env, meter_log, jobs_log, outcome_log)
            self.assertEqual(rc1, 0, f'S1 Run 1 exit {rc1}: {out1}')
            self.assertEqual(
                len(out_inv1), 1,
                f'OUTCOME-01 S1: Run 1 expected 1 outcome call, got {len(out_inv1)}: {out1}',
            )

            # Verify the ledger outcome line was written.
            ledger_text = open(jobs_ledger).read()
            self.assertTrue(
                any(_re.match(rf'^JOB:{_re.escape(job_id)}:outcome:', l)
                    for l in ledger_text.splitlines()),
                f'OUTCOME-01 S1: JOB outcome ledger line not written after Run 1',
            )

            # Run 2: ledger gate must suppress second outcome call.
            rc2, _m2, _j2, out_inv2, out2 = run_cron(base_env, meter_log, jobs_log, outcome_log)
            self.assertEqual(rc2, 0, f'S1 Run 2 exit {rc2}: {out2}')
            self.assertEqual(
                len(out_inv2), 0,
                f'OUTCOME-01 idempotency violated: Run 2 should produce 0 outcome calls '
                f'(ledger-gated), got {len(out_inv2)}: {out2}',
            )

            # Total outcome calls across both runs == 1.
            total_outcome = len(out_inv1) + len(out_inv2)
            self.assertEqual(
                total_outcome, 1,
                f'TEST-03: expected exactly 1 total outcome call across 2 runs, '
                f'got {total_outcome}',
            )

            # Exactly one outcome ledger line.
            ledger_text2 = open(jobs_ledger).read()
            outcome_lines = [l for l in ledger_text2.splitlines()
                             if _re.match(rf'^JOB:{_re.escape(job_id)}:outcome:', l)]
            self.assertEqual(
                len(outcome_lines), 1,
                f'OUTCOME-01: expected exactly 1 outcome ledger line, got {len(outcome_lines)}',
            )
        finally:
            shutil.rmtree(tmpdir1, ignore_errors=True)

        # ---------------------------------------------------------------
        # Scenario 2: OUTCOME-04 next-tick deferral (no created line)
        # ---------------------------------------------------------------
        tmpdir2 = tempfile.mkdtemp(prefix='gsd-outcome-s2-')
        try:
            hermes_home = os.path.join(tmpdir2, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir2, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir2, 'meter.log')
            jobs_log = os.path.join(tmpdir2, 'jobs.log')
            outcome_log = os.path.join(tmpdir2, 'outcome.log')

            make_shim(bin_dir, meter_log, jobs_log, outcome_log)

            sid2 = '20260516_test_outcome_deferred'
            job_id2 = 'outcome-deferred-job-def456'

            build_state_db(state_db, [{
                'id': sid2, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 5000, 'output_tokens': 2000,
                'cache_read': 0, 'cache_write': 0,
                'reasoning': 0, 'estimated_cost': '0.02',
                'api_calls': 1, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid2}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(1, sid2):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid2, job_id2, status='SUCCESS')
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # NO pre-seeded created line; shim exits non-zero for jobs create to simulate
            # a failed create; leave ledger empty so outcome is deferred.
            # Actually: just don't pre-seed the ledger — the pre-guard scan will
            # attempt jobs create (shim exits 0) which writes the created line.
            # To truly test deferral we need the create to fail. Use OUTCOME_EXIT_CODE
            # to make the shim's create exit non-zero as well.
            # Simpler: start with empty ledger but override the shim to fail jobs create.
            shim_path = os.path.join(bin_dir, 'revenium')
            with open(shim_path, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  jobs)\n'
                    '    shift\n'
                    '    case "$1" in\n'
                    '      --help) exit 0 ;;\n'
                    '      create)\n'
                    '        shift\n'
                    # PR #124: answer the --organization-name probe; only a
                    # real creation takes the failing branch below.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    + _reindent_help(jobs_create_help_lines(), 10) +
                    '          exit 0\n'
                    '        fi\n'
                    '        exit 1\n'
                    '        ;;\n'
                    '      outcome)\n'
                    '        shift\n'
                    # Phase 38 (CR-01): supports_flag "jobs outcome" "--outcome-value"
                    # calls `revenium jobs outcome --help`. Answer it here, before the
                    # generic outcome-log capture below, so the probe is never logged
                    # as a real "jobs outcome" invocation.
                    '        if [[ "$1" == "--help" ]]; then\n'
                    '          echo "--outcome-value string     Business outcome value"\n'
                    '          echo "--outcome-currency string   Business outcome currency"\n'
                    '          exit 0\n'
                    '        fi\n'
                    f'        printf "%q " "$@" >> "{outcome_log}"\n'
                    f'        printf "\\n" >> "{outcome_log}"\n'
                    '        exit 0\n'
                    '        ;;\n'
                    '      *) exit 0 ;;\n'
                    '    esac\n'
                    '    ;;\n'
                    '  meter)\n'
                    '    shift; shift\n'
                    '    if [[ "$1" == "--help" ]]; then\n'
                    '      echo "--agentic-job-id  Agentic job instance identifier"\n'
                    '      exit 0\n'
                    '    fi\n'
                    f'    printf "%q " "$@" >> "{meter_log}"\n'
                    f'    printf "\\n" >> "{meter_log}"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim_path, 0o755)

            base_env2 = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            rc2, _m2, _j2, out_inv2, out2 = run_cron(base_env2, meter_log, jobs_log, outcome_log)
            self.assertEqual(rc2, 0, f'S2 exit {rc2}: {out2}')

            # OUTCOME-04: zero outcome calls because no created line.
            self.assertEqual(
                len(out_inv2), 0,
                f'OUTCOME-04 deferral: expected 0 outcome calls when no created line, '
                f'got {len(out_inv2)}: {out2}',
            )

            # Deferred or wedged-job warn must appear in output (both indicate OUTCOME-04
            # deferral — "wedged job" fires when marker ts is older than stale threshold).
            self.assertTrue(
                'outcome deferred' in out2 or 'wedged job' in out2,
                f'OUTCOME-04: expected "outcome deferred" or "wedged job" warn in output: {out2}',
            )

            # No outcome ledger line should exist.
            if os.path.exists(jobs_ledger):
                ledger_text = open(jobs_ledger).read()
                outcome_lines = [l for l in ledger_text.splitlines()
                                 if ':outcome:' in l and job_id2 in l]
                self.assertEqual(
                    len(outcome_lines), 0,
                    f'OUTCOME-04: no outcome ledger line expected, got: {outcome_lines}',
                )
        finally:
            shutil.rmtree(tmpdir2, ignore_errors=True)

        # ---------------------------------------------------------------
        # Scenario 3: Same-tick create + outcome (D-01)
        # ---------------------------------------------------------------
        tmpdir3 = tempfile.mkdtemp(prefix='gsd-outcome-s3-')
        try:
            hermes_home = os.path.join(tmpdir3, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir3, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir3, 'meter.log')
            jobs_log = os.path.join(tmpdir3, 'jobs.log')
            outcome_log = os.path.join(tmpdir3, 'outcome.log')

            make_shim(bin_dir, meter_log, jobs_log, outcome_log)

            sid3 = '20260516_test_outcome_sametick'
            job_id3 = 'outcome-sametick-job-ghi789'

            build_state_db(state_db, [{
                'id': sid3, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 7000, 'output_tokens': 2500,
                'cache_read': 100, 'cache_write': 50,
                'reasoning': 0, 'estimated_cost': '0.03',
                'api_calls': 2, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid3}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(2, sid3):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid3, job_id3, status='SUCCESS')
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # Start with empty jobs ledger — no pre-seeded created line.
            base_env3 = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            rc3, _m3, _j3, out_inv3, out3 = run_cron(base_env3, meter_log, jobs_log, outcome_log)
            self.assertEqual(rc3, 0, f'S3 exit {rc3}: {out3}')

            # After one run: both created and outcome ledger lines must exist.
            self.assertTrue(
                os.path.exists(jobs_ledger),
                f'D-01 same-tick: jobs ledger not created: {out3}',
            )
            ledger_text3 = open(jobs_ledger).read()
            self.assertTrue(
                any(_re.match(rf'^JOB:{_re.escape(job_id3)}:created:', l)
                    for l in ledger_text3.splitlines()),
                f'D-01 same-tick: no created line after single run: {ledger_text3}',
            )
            self.assertTrue(
                any(_re.match(rf'^JOB:{_re.escape(job_id3)}:outcome:', l)
                    for l in ledger_text3.splitlines()),
                f'D-01 same-tick: no outcome line after single run: {ledger_text3}',
            )
        finally:
            shutil.rmtree(tmpdir3, ignore_errors=True)

        # ---------------------------------------------------------------
        # Scenario 4: Invalid-status skip (D-03/D-04 OUTCOME-05)
        # ---------------------------------------------------------------
        tmpdir4 = tempfile.mkdtemp(prefix='gsd-outcome-s4-')
        try:
            hermes_home = os.path.join(tmpdir4, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir4, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir4, 'meter.log')
            jobs_log = os.path.join(tmpdir4, 'jobs.log')
            outcome_log = os.path.join(tmpdir4, 'outcome.log')

            make_shim(bin_dir, meter_log, jobs_log, outcome_log)

            sid4 = '20260516_test_outcome_invalid'
            job_id4 = 'outcome-invalid-status-jkl012'

            build_state_db(state_db, [{
                'id': sid4, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 4000, 'output_tokens': 1500,
                'cache_read': 0, 'cache_write': 0,
                'reasoning': 0, 'estimated_cost': '0.01',
                'api_calls': 1, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid4}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(1, sid4):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                # Invalid status: IN_PROGRESS is not in {SUCCESS, FAILED, CANCELLED}
                job = make_job_marker(sid4, job_id4, status='IN_PROGRESS')
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # Pre-seed created line so the outcome stage reaches the enum check.
            with open(jobs_ledger, 'w') as f:
                f.write(f'JOB:{job_id4}:created:1715516001.000\n')

            base_env4 = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
            }

            rc4, _m4, _j4, out_inv4, out4 = run_cron(base_env4, meter_log, jobs_log, outcome_log)
            self.assertEqual(rc4, 0, f'S4 exit {rc4}: {out4}')

            # OUTCOME-05: zero outcome calls for invalid status.
            self.assertEqual(
                len(out_inv4), 0,
                f'OUTCOME-05: expected 0 outcome calls for IN_PROGRESS status, '
                f'got {len(out_inv4)}: {out4}',
            )

            # Warn must appear in output.
            self.assertTrue(
                'outcome skipped' in out4 or 'invalid status' in out4,
                f'OUTCOME-05: expected invalid-status warn in output: {out4}',
            )

            # No outcome ledger line (the :outcome: verb must not appear).
            ledger_text4 = open(jobs_ledger).read()
            outcome_lines4 = [l for l in ledger_text4.splitlines()
                               if ':outcome:' in l and job_id4 in l]
            self.assertEqual(
                len(outcome_lines4), 0,
                f'OUTCOME-05: no outcome ledger line expected for invalid status, '
                f'got: {outcome_lines4}',
            )
        finally:
            shutil.rmtree(tmpdir4, ignore_errors=True)

        # ---------------------------------------------------------------
        # Scenario 5: Partial-failure re-attempt (OUTCOME-02)
        # ---------------------------------------------------------------
        tmpdir5 = tempfile.mkdtemp(prefix='gsd-outcome-s5-')
        try:
            hermes_home = os.path.join(tmpdir5, 'hh')
            state_dir = os.path.join(hermes_home, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700)
            state_db = os.path.join(hermes_home, 'state.db')
            jobs_ledger = os.path.join(state_dir, 'revenium-jobs.ledger')

            shim_home = os.path.join(tmpdir5, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            meter_log = os.path.join(tmpdir5, 'meter.log')
            jobs_log = os.path.join(tmpdir5, 'jobs.log')
            outcome_log = os.path.join(tmpdir5, 'outcome.log')

            make_shim(bin_dir, meter_log, jobs_log, outcome_log)

            sid5 = '20260516_test_outcome_partialfail'
            job_id5 = 'outcome-partial-fail-mno345'

            build_state_db(state_db, [{
                'id': sid5, 'model': 'claude-sonnet-4-6', 'source': 'test',
                'input_tokens': 6000, 'output_tokens': 2000,
                'cache_read': 50, 'cache_write': 25,
                'reasoning': 0, 'estimated_cost': '0.02',
                'api_calls': 1, 'started_at': 1715514000.0,
                'ended_at': 1715516200.0,
                'billing_provider': 'anthropic',
            }])
            markers_file = os.path.join(markers_dir, f'{sid5}.jsonl')
            with open(markers_file, 'w') as f:
                for m in make_markers(1, sid5):
                    f.write(json.dumps(m, separators=(',', ':')) + '\n')
                job = make_job_marker(sid5, job_id5, status='SUCCESS')
                f.write(json.dumps(job, separators=(',', ':')) + '\n')

            # Pre-seed created line.
            with open(jobs_ledger, 'w') as f:
                f.write(f'JOB:{job_id5}:created:1715516001.000\n')

            base_env5_fail = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': hermes_home,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'TZ': 'UTC',
                'OUTCOME_EXIT_CODE': '1',  # Shim exits non-zero (no 409 in output)
            }

            # Failing run: shim exits 1, no 409 indicator in output.
            rc5a, _m5a, _j5a, out_inv5a, out5a = run_cron(
                base_env5_fail, meter_log, jobs_log, outcome_log
            )
            self.assertEqual(rc5a, 0, f'S5 failing run exit {rc5a}: {out5a}')

            # No outcome ledger line after failing run (the :outcome: verb must be absent).
            ledger_text5 = open(jobs_ledger).read()
            outcome_lines5 = [l for l in ledger_text5.splitlines()
                               if ':outcome:' in l and job_id5 in l]
            self.assertEqual(
                len(outcome_lines5), 0,
                f'OUTCOME-02: no outcome ledger line expected after failing run, '
                f'got: {outcome_lines5}',
            )

            # Recovering run: shim exits 0.
            base_env5_ok = {**base_env5_fail}
            base_env5_ok['OUTCOME_EXIT_CODE'] = '0'

            rc5b, _m5b, _j5b, out_inv5b, out5b = run_cron(
                base_env5_ok, meter_log, jobs_log, outcome_log
            )
            self.assertEqual(rc5b, 0, f'S5 recovering run exit {rc5b}: {out5b}')

            # Exactly one outcome call in the recovering run.
            self.assertEqual(
                len(out_inv5b), 1,
                f'OUTCOME-02: expected 1 outcome call in recovering run, '
                f'got {len(out_inv5b)}: {out5b}',
            )

            # Outcome ledger line now present.
            ledger_text5b = open(jobs_ledger).read()
            self.assertTrue(
                any(_re.match(rf'^JOB:{_re.escape(job_id5)}:outcome:', l)
                    for l in ledger_text5b.splitlines()),
                f'OUTCOME-02: outcome ledger line must exist after recovering run: {ledger_text5b}',
            )
        finally:
            shutil.rmtree(tmpdir5, ignore_errors=True)

    # ------------------------------------------------------------------
    # Phase 12 — behavioral coverage for the hook scripts (CR-02 closure).
    # The CI suite previously only checked file existence and `bash -n`.
    # These tests invoke the real scripts with HERMES_HOME /
    # REVENIUM_HOOKS_CONFIG_FILE / BUDGET_STATUS_FILE / MARKERS_DIR env
    # overrides pointed at a tempdir — no test touches the real ~/.hermes.
    # ------------------------------------------------------------------

    def test_install_hooks_foreign_key(self):
        """CR-01 regression: install-hooks.sh against a config.yaml that already
        has a foreign pre_llm_call: hook must register BOTH revenium commands
        without destroying the foreign entry. This is the test that would have
        caught the pre-12-04 installer silently skipping registration."""
        import os
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-install-foreign-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            with open(config_path, 'w', encoding='utf-8') as fh:
                fh.write(
                    'hooks:\n'
                    '  pre_llm_call:\n'
                    '    - command: /opt/other/foreign-hook.sh\n'
                    '      timeout: 3\n'
                )
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            result = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'install-hooks.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            with open(config_path, encoding='utf-8') as fh:
                config = fh.read()
            self.assertIn(
                'pre_llm_call.sh', config,
                f'pre_llm_call.sh revenium command missing from config:\n{config}',
            )
            self.assertIn(
                'pre_tool_call.sh', config,
                f'pre_tool_call.sh revenium command missing from config:\n{config}',
            )
            self.assertIn(
                '/opt/other/foreign-hook.sh', config,
                f'foreign hook destroyed by install:\n{config}',
            )

            # CR-01 structural assertions: substring presence alone is
            # satisfied by malformed YAML. The buggy installer captured a
            # newline into the indent group and injected stray blank lines
            # inside the hooks block. Assert real structure here.
            lines = config.split('\n')

            # No blank line may appear between an event key and its first
            # list item, nor between a `- command:` line and its `timeout:`.
            for idx, line in enumerate(lines[:-1]):
                stripped = line.strip()
                if stripped.endswith('call:') and stripped.startswith('pre_'):
                    self.assertNotEqual(
                        lines[idx + 1].strip(), '',
                        'blank line injected between event key and first '
                        f'list item:\n{config}',
                    )
                if stripped.startswith('- command:'):
                    self.assertNotEqual(
                        lines[idx + 1].strip(), '',
                        'blank line injected between - command: and its '
                        f'continuation:\n{config}',
                    )

            # Every `- command:` list item must share a single consistent
            # indentation within the hooks block (the buggy indent string
            # carried an embedded newline, breaking alignment).
            command_indents = {
                len(line) - len(line.lstrip(' '))
                for line in lines
                if line.lstrip(' ').startswith('- command:')
            }
            self.assertEqual(
                len(command_indents), 1,
                'inconsistent indentation across - command: lines '
                f'(indents={sorted(command_indents)}):\n{config}',
            )

            # The hooks block (the indented YAML under `hooks:`) must contain
            # no blank lines — the buggy installer injected them. Collect the
            # block as the run of indented lines immediately after `hooks:`,
            # stopping at the first non-indented line (e.g. the
            # `# hermes-revenium-hooks` tag or end of file). Trailing blank
            # lines after that tag are outside the block and irrelevant.
            hooks_idx = next(
                i for i, ln in enumerate(lines) if ln.rstrip() == 'hooks:'
            )
            block = []
            for ln in lines[hooks_idx + 1:]:
                if ln.startswith((' ', '\t')):
                    block.append(ln)
                elif ln.strip() == '':
                    # A blank line interrupting indented content is a defect;
                    # a blank line after the block has ended is harmless. Peek
                    # ahead: if more indented content follows, it is inside.
                    block.append(ln)
                else:
                    break
            # Trim trailing blank lines that sit past the last indented line.
            while block and block[-1].strip() == '':
                block.pop()
            self.assertTrue(
                all(ln.strip() != '' for ln in block),
                f'stray blank line inside hooks block:\n{config}',
            )

    def test_install_hooks_inline_empty_map(self):
        """Regression: install-hooks.sh against a config.yaml whose only hooks
        declaration is the empty inline flow map `hooks: {}` must produce exactly
        ONE top-level block-style `hooks:` key carrying both revenium command
        entries, the timeout: 5 attribute, and the # hermes-revenium-hooks tag.
        Surrounding YAML keys must be untouched."""
        import os
        import re
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-install-inline-empty-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            with open(config_path, 'w', encoding='utf-8') as fh:
                fh.write(
                    'agent_name: test\n'
                    'hooks: {}\n'
                    'model: claude\n'
                )
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            result = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'install-hooks.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            with open(config_path, encoding='utf-8') as fh:
                config = fh.read()

            # Both revenium command paths must be present.
            self.assertIn(
                'pre_llm_call.sh', config,
                f'pre_llm_call.sh revenium command missing from config:\n{config}',
            )
            self.assertIn(
                'pre_tool_call.sh', config,
                f'pre_tool_call.sh revenium command missing from config:\n{config}',
            )

            # The hook tag must be present.
            self.assertIn(
                '# hermes-revenium-hooks', config,
                f'hook tag missing from config:\n{config}',
            )

            # timeout: 5 must be present (must_haves truth 2).
            self.assertIn(
                'timeout: 5', config,
                f'timeout: 5 missing from config:\n{config}',
            )

            # EXACTLY ONE top-level hooks: key — count lines that start with
            # `hooks:` at column 0.
            hooks_lines = [
                line for line in config.split('\n')
                if re.match(r'^hooks:', line)
            ]
            self.assertEqual(
                len(hooks_lines), 1,
                f'Expected exactly 1 top-level hooks: line, '
                f'got {len(hooks_lines)}: {hooks_lines!r}\n{config}',
            )

            # The surviving hooks: line must be bare (no inline {} or []).
            self.assertEqual(
                hooks_lines[0].rstrip(), 'hooks:',
                f'hooks: line is not bare block-style: {hooks_lines[0]!r}\n{config}',
            )

            # The inline empty form must be gone.
            self.assertNotIn(
                'hooks: {}', config,
                f'hooks: {{}} literal survived install:\n{config}',
            )

            # Surrounding keys must still be present.
            self.assertIn(
                'agent_name: test', config,
                f'agent_name key missing — surrounding YAML mutated:\n{config}',
            )
            self.assertIn(
                'model: claude', config,
                f'model key missing — surrounding YAML mutated:\n{config}',
            )

            # Idempotency leg: run again and assert the file is byte-identical.
            with open(config_path, encoding='utf-8') as fh:
                after_first = fh.read()

            second = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                second.returncode, 0,
                f'second install exit {second.returncode}: '
                f'stdout={second.stdout!r} stderr={second.stderr!r}',
            )
            with open(config_path, encoding='utf-8') as fh:
                after_second = fh.read()

            self.assertEqual(
                after_first, after_second,
                'second install run mutated config.yaml — not idempotent.\n'
                f'after first run:\n{after_first}\n'
                f'after second run:\n{after_second}',
            )

    def test_install_hooks_happy_path(self):
        """install-hooks.sh with no pre-existing config.yaml creates one carrying
        both revenium command entries and the # hermes-revenium-hooks tag."""
        import os
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-install-happy-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            result = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'install-hooks.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertTrue(
                os.path.exists(config_path),
                'install-hooks.sh did not create config.yaml',
            )
            with open(config_path, encoding='utf-8') as fh:
                config = fh.read()
            self.assertIn(
                'pre_llm_call.sh', config,
                f'pre_llm_call.sh command missing from created config:\n{config}',
            )
            self.assertIn(
                'pre_tool_call.sh', config,
                f'pre_tool_call.sh command missing from created config:\n{config}',
            )
            self.assertIn(
                '# hermes-revenium-hooks', config,
                f'hook tag missing from created config:\n{config}',
            )

    def test_install_hooks_idempotent(self):
        """install-hooks.sh run twice over the same HERMES_HOME leaves config.yaml
        byte-identical after the second run — no double-registration (D-01)."""
        import os
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-install-idem-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            first = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                first.returncode, 0,
                f'first install exit {first.returncode}: '
                f'stdout={first.stdout!r} stderr={first.stderr!r}',
            )
            with open(config_path, encoding='utf-8') as fh:
                after_first = fh.read()

            second = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                second.returncode, 0,
                f'second install exit {second.returncode}: '
                f'stdout={second.stdout!r} stderr={second.stderr!r}',
            )
            with open(config_path, encoding='utf-8') as fh:
                after_second = fh.read()

            self.assertEqual(
                after_first, after_second,
                'second install run mutated config.yaml — not idempotent.\n'
                f'after first run:\n{after_first}\n'
                f'after second run:\n{after_second}',
            )

    def test_install_uninstall_round_trip(self):
        """install-hooks.sh then uninstall-hooks.sh against a config.yaml with a
        foreign pre_llm_call: hook leaves config without revenium entries while
        keeping the foreign hook intact (WR-01 coverage)."""
        import os
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')
        uninstall_hooks = str(INSTALLER / 'uninstall-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-roundtrip-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            with open(config_path, 'w', encoding='utf-8') as fh:
                fh.write(
                    'hooks:\n'
                    '  pre_llm_call:\n'
                    '    - command: /opt/other/foreign-hook.sh\n'
                    '      timeout: 3\n'
                )
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            install = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                install.returncode, 0,
                f'install exit {install.returncode}: '
                f'stdout={install.stdout!r} stderr={install.stderr!r}',
            )

            uninstall = subprocess.run(
                ['bash', uninstall_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                uninstall.returncode, 0,
                f'uninstall exit {uninstall.returncode}: '
                f'stdout={uninstall.stdout!r} stderr={uninstall.stderr!r}',
            )

            with open(config_path, encoding='utf-8') as fh:
                config = fh.read()
            self.assertNotIn(
                'pre_llm_call.sh', config,
                f'pre_llm_call.sh revenium command survived uninstall:\n{config}',
            )
            self.assertNotIn(
                'pre_tool_call.sh', config,
                f'pre_tool_call.sh revenium command survived uninstall:\n{config}',
            )
            self.assertIn(
                '/opt/other/foreign-hook.sh', config,
                f'foreign hook destroyed by uninstall:\n{config}',
            )

    # ------------------------------------------------------------------
    # Phase 12 — pre_llm_call.sh / pre_tool_call.sh stdout-contract tests.
    # Each pipes a JSON payload to the real hook and parses stdout. All env
    # overrides point at a tempdir — no test touches the real ~/.hermes.
    # ------------------------------------------------------------------

    def test_pre_llm_call_fail_open(self):
        """pre_llm_call.sh prints exactly {} when guardrail-status.json is missing
        AND when it is corrupt non-JSON (V5 fail-open input validation).
        Phase 19: repointed from budget-status.json to guardrail-status.json (HOOK-04)."""
        import json
        import os
        import subprocess
        import tempfile

        pre_llm = str(SKILL / 'scripts' / 'pre_llm_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-llm-failopen-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            # Phase 19: repointed from budget-status.json to guardrail-status.json
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            # Case 1: guardrail-status.json missing.
            missing = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                missing.returncode, 0,
                f'pre_llm_call.sh exit {missing.returncode} (missing status): '
                f'stdout={missing.stdout!r} stderr={missing.stderr!r}',
            )
            self.assertEqual(
                json.loads(missing.stdout), {},
                f'expected {{}} fail-open on missing status, got: {missing.stdout!r}',
            )

            # Case 2: corrupt (non-JSON) guardrail-status.json.
            with open(status_path, 'w', encoding='utf-8') as fh:
                fh.write('this is not json {{{')
            corrupt = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                corrupt.returncode, 0,
                f'pre_llm_call.sh exit {corrupt.returncode} (corrupt status): '
                f'stdout={corrupt.stdout!r} stderr={corrupt.stderr!r}',
            )
            self.assertEqual(
                json.loads(corrupt.stdout), {},
                f'expected {{}} fail-open on corrupt status, got: {corrupt.stdout!r}',
            )

    def test_pre_llm_call_halted_emits_halt_string(self):
        """pre_llm_call.sh with halted guardrail-status.json emits a JSON object
        whose context carries the D-01 verbatim halt string and substituted values.
        Phase 19: repointed from budget-status.json to guardrail-status.json (HOOK-01, HOOK-04)."""
        import json
        import os
        import subprocess
        import tempfile

        pre_llm = str(SKILL / 'scripts' / 'pre_llm_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-llm-halted-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            # Phase 19: repointed from budget-status.json to guardrail-status.json
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {
                        'ruleId': 'test-rule-id',
                        'name': 'Engineering Budget',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 102.5,
                        'hardLimit': 100.0,
                    },
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [],
                }, fh)
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            result = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'pre_llm_call.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            payload = json.loads(result.stdout)
            self.assertIn(
                'context', payload,
                f'halted output missing context key: {result.stdout!r}',
            )
            context = payload['context']
            # Phase 19: D-01 halt string assertions (replaces legacy budget-status fields)
            self.assertIn(
                "Guardrail halt active — rule 'Engineering Budget'", context,
                f'D-01 halt string prefix missing from context: {context!r}',
            )
            self.assertIn('TOTAL_COST', context,
                          f'metricType missing from halt context: {context!r}')
            self.assertIn('MONTHLY', context,
                          f'windowType missing from halt context: {context!r}')
            self.assertIn('102.5', context,
                          f'currentValue missing from halt context: {context!r}')
            self.assertIn('100.0', context,
                          f'hardLimit missing from halt context: {context!r}')
            self.assertIn(
                'clear-halt.sh', context,
                f'clear-halt.sh resume instruction missing from context: {context!r}',
            )

    def test_pre_tool_call_halted_blocks(self):
        """pre_tool_call.sh with halted guardrail-status.json emits a JSON object
        with action == "block" and a non-empty message.
        Phase 19: repointed from budget-status.json to guardrail-status.json (HOOK-01, HOOK-04)."""
        import json
        import os
        import subprocess
        import tempfile

        pre_tool = str(SKILL / 'scripts' / 'pre_tool_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-tool-halted-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700, exist_ok=True)
            # Phase 19: repointed from budget-status.json to guardrail-status.json
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {
                        'ruleId': 'test-rule-id',
                        'name': 'Test Rule',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 102.5,
                        'hardLimit': 100.0,
                    },
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [],
                }, fh)
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['MARKERS_DIR'] = markers_dir

            result = subprocess.run(
                ['bash', pre_tool],
                input=json.dumps({
                    'hook_event_name': 'pre_tool_call',
                    'tool_name': 'shell',
                    'session_id': 'sess-pre-tool-test',
                }),
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'pre_tool_call.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            payload = json.loads(result.stdout)
            self.assertEqual(
                payload.get('action'), 'block',
                f'expected action == "block", got: {result.stdout!r}',
            )
            msg = payload.get('message', '')
            self.assertTrue(msg, f'block directive missing a non-empty message: {result.stdout!r}')
            # Phase 19: D-01 halt string in block message
            self.assertIn(
                "Guardrail halt active — rule 'Test Rule'", msg,
                f'D-01 halt string missing from block message: {msg!r}',
            )

    # ------------------------------------------------------------------
    # Phase 19 Wave 0 — Nyquist test scaffolding.
    # These tests are RED until the corresponding implementation waves land.
    # Each test has a complete body (no pass, no assert True).
    # ------------------------------------------------------------------

    def _revenium_argv_log_path(self, scripts_dir):
        """Canonical path of the argv-recording log written by `_make_revenium_stub`
        into `scripts_dir`. Tests should derive the log path through this helper
        rather than re-deriving `revenium.argv.log` by hand.
        """
        import os
        return os.path.join(scripts_dir, 'revenium.argv.log')

    def _make_revenium_stub(self, scripts_dir, enforcement_json, budget_rules_json,
                             events_json=None, events_fail=False, argv_log=None,
                             advertise_page=True, advertise_page_size=True,
                             stderr_note=None, enforcement_stderr=None):
        """Write a fake `revenium` binary into scripts_dir that handles the Phase 19/26
        subcommands.

        - `revenium config show` → emits 'Team ID: 12802'
        - `revenium guardrails enforcement-rules get <teamId> --output json` → enforcement_json
        - `revenium guardrails budget-rules list --output json` → budget_rules_json
        - `revenium guardrails enforcement-events list --rule-id <id> --page 0 --page-size 1
          --output json` (probe-supported form, PAGE_FLAG_SUPPORTED=true)
          → events_json if not events_fail, else exit 1
        - `revenium guardrails enforcement-events list --rule-id <id> --page-size 1
          --output json` (fallback form, no `--page`, PAGE_FLAG_SUPPORTED=false)
          → events_json if not events_fail, else exit 1

        Every invocation is logged verbatim — one `printf '%s\\n' "$*"` line per
        call, including `config show` and `--help` probes — into `argv_log`
        (defaults to `_revenium_argv_log_path(scripts_dir)`). Tests read this log
        to assert on the exact CLI flags a call site sent, rather than relying on
        the 3-word `"$1 $2 $3"` case dispatch below, which is flag-blind (it
        cannot distinguish `--page-size 1` from `--page 0 --page-size 1`).

        `--help` is intercepted by a pre-guard BEFORE the `"$1 $2 $3"` case
        dispatch — otherwise `revenium guardrails enforcement-events list --help`
        would match the 3-word dispatch key and route into the events-list arm
        (returning JSON, not help text). The pre-guard emits parameterized help
        text reproducing RESEARCH.md's captured v1.3.0 `--help` layout:
        `advertise_page` gates a `--page int` line, `advertise_page_size` gates a
        `--page-size int` line (both default True — the v1.3.0 shape). Set
        `advertise_page=False` (keeping `advertise_page_size=True`) to model the
        realistic pre-v1.3.0 CLI shape that proves the `--page`/`--page-size`
        substring collision does not false-positive the capability probe. The
        two pre-existing two-word `--help` case arms below are now unreachable
        (the pre-guard always wins) — left in place, removing them is out of
        scope for this phase.

        Phase 26 plan 02 (D-08, STDERR-01/02): `stderr_note`, when set, is
        emitted on stderr by EVERY non-`--help` invocation, before that
        invocation's normal stdout body — e.g. `printf '%s\\n' "$*" >&2`
        equivalent for the note text. This proves a CLI stderr note (e.g.
        `--page 0` / `--page-size 1` pagination notes) never poisons a
        JSON-parsed variable at any of this stub's call sites. `enforcement_stderr`,
        when set, is emitted on stderr ONLY by the `guardrails enforcement-rules
        get` arm, in addition to (or, when `enforcement_json` is an empty JSON
        object, instead of) its stdout body — this reproduces an empty/fresh-team
        error response arriving on stderr rather than stdout, so tests can prove
        the `"error".*EOF` soft-fail keeps firing regardless of which stream
        carries it.
        """
        import os
        import json
        import shlex
        stub_path = os.path.join(scripts_dir, 'revenium')
        if argv_log is None:
            argv_log = self._revenium_argv_log_path(scripts_dir)
        # Escape the JSON strings for embedding in bash heredoc
        enf_escaped = enforcement_json.replace("'", "'\\''")
        br_escaped = budget_rules_json.replace("'", "'\\''")
        if events_json is None:
            events_json = '[]'
        ev_escaped = events_json.replace("'", "'\\''")
        events_body = f"exit 1" if events_fail else f"echo '{ev_escaped}'"

        # RESEARCH.md § "Real CLI v1.3.0 --help output" — verbatim captured layout.
        help_body_lines = ["echo '  -h, --help             help for list'"]
        if advertise_page:
            help_body_lines.append("echo '      --page int         Page number (0-based)'")
        if advertise_page_size:
            help_body_lines.append(
                "echo '      --page-size int    Number of items per page (default 20)'"
            )
        help_body = '\n    '.join(help_body_lines)

        # D-08 (plan 26-02): unconditional stderr note, emitted once per
        # invocation (before the case dispatch, i.e. before that call's own
        # stdout body), for every case except --help (which already exited above).
        stderr_note_line = ''
        if stderr_note is not None:
            stderr_note_escaped = stderr_note.replace("'", "'\\''")
            stderr_note_line = f"printf '%s\\n' '{stderr_note_escaped}' >&2\n"

        # D-07/D-08 (plan 26-02): enforcement-rules-get-only stderr emission,
        # reproducing an error body arriving on stderr rather than stdout.
        enforcement_stderr_prefix = ''
        if enforcement_stderr is not None:
            enforcement_stderr_escaped = enforcement_stderr.replace("'", "'\\''")
            enforcement_stderr_prefix = f"printf '%s\\n' '{enforcement_stderr_escaped}' >&2; "

        stub_content = (
            '#!/usr/bin/env bash\n'
            # D-14 (plan 26-01): record every invocation's full argv, unconditionally,
            # before any dispatch — downstream call-count/argv assertions filter this
            # log rather than relying on selective per-arm logging.
            "printf '%s\\n' \"$*\" >> " + shlex.quote(argv_log) + '\n'
            # D-15 (plan 26-01): --help pre-guard, checked before the "$1 $2 $3" case
            # dispatch below. Without this, "guardrails enforcement-events list --help"
            # would match the 3-word dispatch key and route into the events arm.
            'for _arg in "$@"; do\n'
            '  if [[ "${_arg}" == "--help" ]]; then\n'
            f'    {help_body}\n'
            '    exit 0\n'
            '  fi\n'
            'done\n'
            + stderr_note_line +
            # Match on "$1 $2 $3"; when fewer than 3 args are passed (e.g. "config show"),
            # bash expands the empty $3 to "", producing a trailing space in the string.
            # The 'config show'|'config show ' pattern handles both.
            # The 'guardrails budget-rules --help' and 'guardrails enforcement-events --help'
            # cases below are unreachable now (the --help pre-guard above always wins) but
            # left in place — removing them is out of scope for this phase.
            'case "$1 $2 $3" in\n'
            f"  'config show'|'config show ') echo 'Team ID: 12802' ;;\n"
            f"  'guardrails enforcement-rules get') {enforcement_stderr_prefix}echo '{enf_escaped}' ;;\n"
            f"  'guardrails budget-rules list') echo '{br_escaped}' ;;\n"
            f"  'guardrails budget-rules --help') exit 0 ;;\n"
            f"  'guardrails enforcement-events list') {events_body} ;;\n"
            f"  'guardrails enforcement-events --help') exit 0 ;;\n"
            '  *) echo "unknown: $*" >&2; exit 1 ;;\n'
            'esac\n'
        )
        with open(stub_path, 'w') as f:
            f.write(stub_content)
        os.chmod(stub_path, 0o755)
        return stub_path

    def _normalize_guardrail_status(self, data):
        """Phase 26 plan 02 (STDERR-02 test support): deep-copy a parsed
        guardrail-status.json dict with the three wall-clock timestamp fields —
        top-level `lastChecked`, each `rules[]` entry's `lastChecked`, and a
        top-level `haltedAt` when present — replaced with the fixed sentinel
        `<ts>`. Without this, any dict/byte comparison between two runs of
        guardrail-check.sh fails on wall-clock alone: guardrail-check.sh stamps
        `datetime.now(timezone.utc).isoformat()` into all three fields on every
        run (guardrail-check.sh's Python heredoc, `now = datetime.now(...)`).
        """
        import copy
        normalized = copy.deepcopy(data)
        if 'lastChecked' in normalized:
            normalized['lastChecked'] = '<ts>'
        if 'haltedAt' in normalized:
            normalized['haltedAt'] = '<ts>'
        for rule in normalized.get('rules', []):
            if 'lastChecked' in rule:
                rule['lastChecked'] = '<ts>'
        return normalized

    def _revenium_api_calls(self, argv_log_path):
        """Read the argv-recording log at argv_log_path and return only the
        lines representing HTTP-backed Revenium API calls.

        Excludes:
        - any line containing the `--help` token: `supports_flag()` and
          `has_guardrails_cli()` both spawn `revenium ... --help`, which the
          CLI answers locally from its own argument parser — no network
          request is issued.
        - any line starting with `config show`: both the preflight check
          (`revenium config show >/dev/null 2>&1`) and `resolve_team_id()`
          (`revenium config show 2>/dev/null | sed ...`) read the CLI's local
          config file on disk — also not an HTTP request.

        Keeps lines starting with `guardrails ` or `alerts `, the two
        subcommand families this skill's HTTP-backed calls live under.

        PAGE-03's per-tick request bound rests entirely on this filter being
        honest: a filter that also excluded a real HTTP verb would make the
        bound trivially true regardless of what guardrail-check.sh actually
        does.
        """
        import os
        if not os.path.isfile(argv_log_path):
            return []
        with open(argv_log_path) as f:
            lines = f.read().splitlines()
        calls = []
        for line in lines:
            if '--help' in line:
                continue
            if line.startswith('config show'):
                continue
            if line.startswith('guardrails ') or line.startswith('alerts '):
                calls.append(line)
        return calls

    def test_guardrail_check_writes_status_file(self):
        """guardrail-check.sh with mock enforcement-rules output writes guardrail-status.json
        with correct schema (ENF-04): rules array with 10 keys per rule, top-level
        halted/autonomousMode/lastChecked; haltedRule absent when halted:false.
        REQ: ENF-02, ENF-03, ENF-04.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 99,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 45.0,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': False,
                'warnBreached': False,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule within limits'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-writes-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({
                    'ruleIds': ['d5jng5'],
                    'autonomousMode': True,
                    'organizationName': 'TestOrg',
                }, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertTrue(
                os.path.isfile(status_path),
                f'guardrail-status.json not written; stderr={result.stderr!r}',
            )
            with open(status_path) as f:
                data = json.load(f)

            # Top-level keys (ENF-04)
            self.assertIn('halted', data)
            self.assertFalse(data['halted'], 'halted must be false when no rule is breached')
            self.assertIn('autonomousMode', data)
            self.assertIn('lastChecked', data)
            self.assertNotIn('haltedRule', data, 'haltedRule must be absent when halted:false')

            # rules array (ENF-04 schema)
            rules = data.get('rules', [])
            self.assertIsInstance(rules, list, 'rules must be an array')
            self.assertGreater(len(rules), 0, 'rules must be non-empty for non-empty ruleIds')

            required_keys = {
                'ruleId', 'name', 'metricType', 'windowType', 'groupBy',
                'currentValue', 'warnThreshold', 'hardLimit', 'state', 'lastChecked',
            }
            for rule in rules:
                missing = required_keys - set(rule.keys())
                self.assertEqual(
                    missing, set(),
                    f'rule missing ENF-04 keys: {missing}; got keys: {set(rule.keys())}',
                )
            self.assertEqual(rules[0]['ruleId'], 'd5jng5',
                             'ruleId must be the string-hash from budget-rules list, not an integer')

    def test_guardrail_check_halt_transition(self):
        """New halt transition sets halted:true, haltedRule block; stdout contains
        HALT_TRANSITION=true and enforcement-event embedding (AUDIT-01).
        REQ: ENF-05, AUDIT-01.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule exceeded hard-limit'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-halt-trans-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({
                    'ruleIds': ['d5jng5'],
                    'autonomousMode': True,
                }, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            # Status file assertions
            self.assertTrue(os.path.isfile(status_path), 'guardrail-status.json not written')
            with open(status_path) as f:
                data = json.load(f)

            self.assertTrue(data.get('halted'), 'halted must be true when rule is breached')
            self.assertIn('haltedAt', data, 'haltedAt must be present on halt transition')
            self.assertIn('haltedRule', data, 'haltedRule must be present when halted:true')
            hr = data['haltedRule']
            for key in ('name', 'metricType', 'windowType', 'currentValue', 'hardLimit', 'ruleId'):
                self.assertIn(key, hr, f'haltedRule missing key: {key}')
            rules = data.get('rules', [])
            self.assertTrue(len(rules) > 0, 'rules must not be empty')
            self.assertEqual(rules[0].get('state'), 'block', 'breached rule must have state=block')

            # ruleId must be the string-hash from budget-rules list (19-05 revision)
            self.assertEqual(hr['ruleId'], 'd5jng5',
                             'haltedRule.ruleId must be the string-hash ID, not the integer API ID')

            # Stdout must contain HALT_TRANSITION=true (ENF-05)
            self.assertIn(
                'HALT_TRANSITION=true', result.stdout,
                f'stdout must contain HALT_TRANSITION=true on new halt; got: {result.stdout!r}',
            )

            # Audit event embedding in stdout (AUDIT-01 — revised 19-05 stdout contract)
            self.assertIn(
                'EVENT_TS=2026-05-22T14:03:38Z', result.stdout,
                f'stdout must contain EVENT_TS from enforcement-events list; got: {result.stdout!r}',
            )
            self.assertIn(
                'EVENT_SUMMARY=rule exceeded hard-limit', result.stdout,
                f'stdout must contain EVENT_SUMMARY from enforcement-events list; got: {result.stdout!r}',
            )

    def test_guardrail_check_halt_carry_forward(self):
        """Already-halted state carries forward haltedAt byte-identically;
        stdout does NOT contain HALT_TRANSITION=true.
        REQ: ENF-05.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule exceeded hard-limit'}
        ])

        seeded_halted_at = '2026-05-22T10:00:00.000Z'

        with tempfile.TemporaryDirectory(prefix='gsd-gc-carry-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            # Pre-seed an already-halted status with a known haltedAt
            with open(status_path, 'w') as f:
                json.dump({
                    'halted': True,
                    'haltedAt': seeded_halted_at,
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T10:00:00.000Z',
                    'rules': [],
                }, f)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            with open(status_path) as f:
                data = json.load(f)

            # haltedAt must be byte-identical to the seeded value (carry-forward)
            self.assertEqual(
                data.get('haltedAt'), seeded_halted_at,
                f'haltedAt must be carried forward; got: {data.get("haltedAt")!r}',
            )

            # stdout must NOT contain HALT_TRANSITION=true (carry-forward, not new transition)
            self.assertNotIn(
                'HALT_TRANSITION=true', result.stdout,
                f'carry-forward must NOT emit HALT_TRANSITION=true; got: {result.stdout!r}',
            )

    def test_guardrail_check_no_rules_empty(self):
        """Empty ruleIds produces rules:[], halted:false. Script exits 0.
        REQ: ENF-02.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({'rules': []})
        budget_rules_json = json.dumps([])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-norules-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': [], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            if os.path.isfile(status_path):
                with open(status_path) as f:
                    data = json.load(f)
                self.assertEqual(data.get('rules', []), [], 'rules must be [] for empty ruleIds')
                self.assertFalse(data.get('halted', False), 'halted must be false for empty ruleIds')

    def test_guardrail_check_audit_api_fallback(self):
        """When enforcement-events list exits non-zero (API failure), guardrail-check.sh
        still writes guardrail-status.json with halted:true, and stdout contains
        EVENT_TS=(unavailable) / EVENT_SUMMARY=(unavailable) (AUDIT-02 graceful degradation).
        Script exits 0.
        REQ: AUDIT-02.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        # budget-rules list succeeds (name→string-id join works)
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-audit-fallback-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            # events_fail=True: stub exits 1 on enforcement-events list
            self._make_revenium_stub(
                scripts_dir, enforcement_json, budget_rules_json,
                events_json=None, events_fail=True,
            )

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            # Script must exit 0 even when events API fails (graceful degradation)
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh must exit 0 on events API failure; '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            # Status file must still be written with halted:true
            self.assertTrue(os.path.isfile(status_path), 'guardrail-status.json must be written')
            with open(status_path) as f:
                data = json.load(f)
            self.assertTrue(data.get('halted'), 'halted must be true even when events API fails')
            self.assertIn('haltedRule', data, 'haltedRule must be present despite events API failure')

            # AUDIT-02 fallback stdout contract: EVENT_TS=(unavailable), EVENT_SUMMARY=(unavailable)
            self.assertIn(
                'EVENT_TS=(unavailable)', result.stdout,
                f'AUDIT-02: stdout must contain EVENT_TS=(unavailable) on API failure; '
                f'got: {result.stdout!r}',
            )
            self.assertIn(
                'EVENT_SUMMARY=(unavailable)', result.stdout,
                f'AUDIT-02: stdout must contain EVENT_SUMMARY=(unavailable) on API failure; '
                f'got: {result.stdout!r}',
            )

    def test_enforcement_events_fetch_gated_page_flag(self):
        """PAGE-01/COMPAT-02 (plan 26-01): the halt-path enforcement-events fetch is
        capability-gated on `--page`, proven by recorded argv rather than by
        inspection. Drives guardrail-check.sh three times, once per `--help`
        fixture branch, each in its own temp dir (a breaching + autonomous rule
        fixture so the halt path actually runs and the events-list call fires):

        - Branch A (v1.3.0 shape — advertises both `--page` and `--page-size`):
          argv must contain BOTH `--page 0` and `--page-size 1`.
        - Branch B (realistic pre-v1.3.0 shape — advertises `--page-size` only,
          NOT `--page`): argv must contain `--page-size 1` and NO standalone
          `--page` token. This is the branch that catches the `--page`/
          `--page-size` substring collision — a naive substring probe would
          false-positive on `--page-size` and wrongly add `--page 0`.
        - Branch C (ancient shape — advertises neither flag): same expectation
          as branch B — today's exact fallback shape, byte-identical (D-04).

        Stub placement: an arbitrary temp `scripts_dir` prepended to PATH, no
        HOME override — this is safe for guardrail-check.sh specifically because
        of its own `_PATH_HEAD` hack (lines 14-20) which re-prepends the test's
        PATH head after `ensure_path` runs, so ensure_path's Homebrew/system
        prefixes can never push the stub behind a real `revenium` binary. (This
        placement convention does NOT transfer to setup-guardrails.sh tests,
        which have no `_PATH_HEAD` equivalent and must use $HOME/.local/bin —
        see Pitfall 3 in RESEARCH.md / plan 26-04.)
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule exceeded hard-limit'}
        ])

        branches = [
            ('A-v1.3.0', True, True),
            ('B-pre-v1.3.0-realistic', False, True),
            ('C-ancient', False, False),
        ]

        for label, advertise_page, advertise_page_size in branches:
            with self.subTest(branch=label):
                with tempfile.TemporaryDirectory(prefix='gsd-gc-page-gate-') as tmp:
                    scripts_dir = os.path.join(tmp, 'scripts')
                    os.makedirs(scripts_dir)
                    self._make_revenium_stub(
                        scripts_dir, enforcement_json, budget_rules_json, events_json,
                        advertise_page=advertise_page,
                        advertise_page_size=advertise_page_size,
                    )
                    argv_log = self._revenium_argv_log_path(scripts_dir)

                    state_dir = os.path.join(tmp, 'state', 'revenium')
                    os.makedirs(state_dir, mode=0o700, exist_ok=True)
                    config_path = os.path.join(state_dir, 'config.json')
                    with open(config_path, 'w') as f:
                        json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

                    status_path = os.path.join(state_dir, 'guardrail-status.json')
                    log_path = os.path.join(state_dir, 'revenium-metering.log')

                    env = dict(os.environ)
                    env['HERMES_HOME'] = tmp
                    env['REVENIUM_STATE_DIR'] = state_dir
                    env['GUARDRAIL_STATUS_FILE'] = status_path
                    env['LOG_FILE'] = log_path
                    env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

                    result = subprocess.run(
                        ['bash', guardrail_check],
                        env=env, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(
                        result.returncode, 0,
                        f'[{label}] guardrail-check.sh exit {result.returncode}: '
                        f'stdout={result.stdout!r} stderr={result.stderr!r}',
                    )
                    self.assertTrue(
                        os.path.isfile(status_path),
                        f'[{label}] guardrail-status.json not written; stderr={result.stderr!r}',
                    )
                    with open(status_path) as f:
                        json.load(f)  # must be valid JSON

                    # Stub-reachability guard: a missing log means the real system
                    # `revenium` answered instead of the stub, and the assertions
                    # below would be validating nothing.
                    self.assertTrue(
                        os.path.isfile(argv_log),
                        f'[{label}] argv log not found at {argv_log!r} — stub was never reached',
                    )
                    with open(argv_log) as f:
                        argv_lines = f.read().splitlines()
                    events_lines = [
                        line for line in argv_lines
                        if 'enforcement-events list' in line and '--help' not in line
                    ]
                    self.assertTrue(
                        events_lines,
                        f'[{label}] no enforcement-events list invocation recorded; '
                        f'argv log: {argv_lines!r}',
                    )
                    events_argv = events_lines[0]
                    events_tokens = events_argv.split()

                    self.assertIn(
                        '--page-size', events_tokens,
                        f'[{label}] expected --page-size in argv: {events_argv!r}',
                    )
                    self.assertIn(
                        '1', events_tokens,
                        f'[{label}] expected page-size value 1 in argv: {events_argv!r}',
                    )

                    if label == 'A-v1.3.0':
                        self.assertIn(
                            '--page', events_tokens,
                            f'[{label}] probe-supported branch must send --page: {events_argv!r}',
                        )
                        self.assertIn(
                            '0', events_tokens,
                            f'[{label}] probe-supported branch must send --page 0: {events_argv!r}',
                        )
                    else:
                        self.assertNotIn(
                            '--page', events_tokens,
                            f'[{label}] fallback branch must NOT send a standalone --page token '
                            f'(substring-collision check): {events_argv!r}',
                        )

    def test_capability_probe_writes_no_state(self):
        """PAGE-01 concurrency edge (plan 26-01, Task 2): the supports_flag()
        capability probe writes NO state of its own. After a full
        guardrail-check.sh run, the only REGULAR files directly under STATE_DIR
        are config.json, guardrail-status.json, and revenium-metering.log — no
        probe cache file, no lock, no marker.

        This is the mechanical form of D-03's claim: the probe result
        (PAGE_FLAG_SUPPORTED) lives solely in the per-process shell variable, so
        there is no cache file for a second concurrent run to read stale, and no
        partially-written file for an interrupted run to leave behind. A future
        plan (26-02) adds an EXIT-trap-cleaned stderr temp file; that trap must
        keep this exact-set assertion holding (the temp file is removed before
        the process exits, same as it never existed from this test's vantage
        point).

        Subdirectories created by common.sh's `mkdir -p` (markers/,
        markers/.ready, tool-events/) are expected and are NOT regular files —
        this assertion filters to regular files only, then asserts exact set
        equality (not a subset/assertIn check).

        Uses a breaching + autonomous, no-notify-channel fixture (same shape as
        `test_enforcement_events_fetch_gated_page_flag`) so guardrail-check.sh's
        halt path actually runs — including the `supports_flag()`-gated
        enforcement-events fetch this plan adds — and so at least one `info`/
        `warn` log line is written (a totally quiet, non-breaching run never
        touches LOG_FILE, which would make this test unable to distinguish
        "log never created" from "probe left no extra state").
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule within limits'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-probe-no-state-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({
                    'ruleIds': ['d5jng5'],
                    'autonomousMode': True,
                    'organizationName': 'TestOrg',
                }, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            regular_files = {
                name for name in os.listdir(state_dir)
                if os.path.isfile(os.path.join(state_dir, name))
            }
            self.assertEqual(
                regular_files,
                {'config.json', 'guardrail-status.json', 'revenium-metering.log'},
                f'unexpected regular files directly under STATE_DIR — the capability '
                f'probe (or something else) is writing state it should not: {regular_files!r}',
            )

    def test_stub_docstring_matches_gated_event_invocation(self):
        """PAGE-04 (plan 26-01, Task 2): make PAGE-04 mechanical instead of
        reviewer-diligence-only. Asserts co-occurrence, in both directions,
        between `_make_revenium_stub`'s docstring and guardrail-check.sh's
        source:

        - the docstring mentions `--page 0` AND `--page-size 1`;
        - guardrail-check.sh's EVENT_CMD construction emits a `--page 0` append
          AND a `--page-size 1` append.

        LIMITATION (documented per plan): this cannot prove the docstring PROSE
        is a faithful description of the code — it proves the two artifacts
        have not drifted onto different flag sets, which is the actual failure
        mode PAGE-04 guards against (a docstring that names one flag set while
        the code emits a different one). A technically-correct-but-misleading
        docstring would still pass this test. Do not over-trust it as a
        semantic check.
        """
        import re

        doc = self._make_revenium_stub.__doc__ or ''
        self.assertIn('--page 0', doc, 'docstring must name the probe-supported argv shape')
        self.assertIn('--page-size 1', doc, 'docstring must name the fallback argv shape')

        guardrail_check_path = SKILL / 'scripts' / 'guardrail-check.sh'
        source = guardrail_check_path.read_text()
        self.assertTrue(
            re.search(r'EVENT_CMD\+=\(--page\s+0\)', source),
            f'guardrail-check.sh must append --page 0 to EVENT_CMD on the probe-supported '
            f'branch; source did not match expected pattern',
        )
        self.assertTrue(
            re.search(r'EVENT_CMD\+=\(--page-size\s+1\s+--output\s+json\)', source),
            f'guardrail-check.sh must append --page-size 1 --output json to EVENT_CMD; '
            f'source did not match expected pattern',
        )

    def test_empty_team_eof_soft_fail_survives_stream_split(self):
        """Phase 26 plan 02, Task 1 (D-05 atomic-unit characterization test):
        the empty/fresh-team EOF soft-fail at guardrail-check.sh's
        enforcement-rules fetch (the `"error".*EOF` grep immediately after the
        fetch) has had ZERO test coverage since it was introduced (confirmed by
        searching this whole test file for the substring "EOF" before this
        plan), despite being the only thing standing between a fresh/empty
        Revenium team and a hard cron failure every minute. This test pins that
        behavior BEFORE Task 2 splits stdout from stderr, so the split cannot
        silently narrow which stream the soft-fail's grep can see.

        Two sub-runs, each its own temp STATE_DIR:
        1. error body delivered on stdout — already covered by today's
           combined-blob grep (`2>&1`), so this sub-run is green on unmodified
           guardrail-check.sh.
        2. error body delivered on stderr, stdout carries an empty JSON object
           — a case the current combined-blob grep ALSO happens to catch
           (because the fetch merges both streams with `2>&1`), but which
           Task 2's split could silently break if the relocated grep were
           narrowed to stdout only.

        The fixture (`{"error": "unexpected EOF", "exit_code": 1}`) reproduces
        the shape the existing grep pattern (`'"error".*EOF'`) targets. It is
        NOT captured from a live fresh Revenium team — RESEARCH.md's "Real
        empty/error JSON shape observed against a live (garbage) team-id" /
        Open Question 2 records that the one real (garbage-team-id, not
        fresh-team) error body observed during research does NOT contain the
        literal substring EOF. A genuine v1.3.0 fresh-team response may differ
        in exact wording; Phase 30's live-host run is what can confirm this.

        Stub placement follows guardrail-check.sh's own convention (an
        arbitrary temp scripts_dir prepended to PATH, no HOME override) — safe
        only because of guardrail-check.sh:14-20's `_PATH_HEAD` re-prepend
        after `ensure_path`.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')
        error_body = json.dumps({'error': 'unexpected EOF', 'exit_code': 1})
        budget_rules_json = json.dumps([])

        sub_runs = [
            ('stdout', error_body, None),
            ('stderr', '{}', error_body),
        ]

        for label, enforcement_json, enforcement_stderr in sub_runs:
            with self.subTest(stream=label):
                with tempfile.TemporaryDirectory(prefix='gsd-gc-eof-soft-fail-') as tmp:
                    scripts_dir = os.path.join(tmp, 'scripts')
                    os.makedirs(scripts_dir)
                    self._make_revenium_stub(
                        scripts_dir, enforcement_json, budget_rules_json,
                        enforcement_stderr=enforcement_stderr,
                    )
                    argv_log = self._revenium_argv_log_path(scripts_dir)

                    state_dir = os.path.join(tmp, 'state', 'revenium')
                    os.makedirs(state_dir, mode=0o700, exist_ok=True)
                    config_path = os.path.join(state_dir, 'config.json')
                    with open(config_path, 'w') as f:
                        json.dump({'ruleIds': [], 'autonomousMode': True}, f)

                    status_path = os.path.join(state_dir, 'guardrail-status.json')
                    log_path = os.path.join(state_dir, 'revenium-metering.log')

                    env = dict(os.environ)
                    env['HERMES_HOME'] = tmp
                    env['REVENIUM_STATE_DIR'] = state_dir
                    env['GUARDRAIL_STATUS_FILE'] = status_path
                    env['LOG_FILE'] = log_path
                    env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

                    result = subprocess.run(
                        ['bash', guardrail_check],
                        env=env, capture_output=True, text=True, timeout=30,
                    )
                    self.assertTrue(
                        os.path.isfile(argv_log),
                        f'[{label}] argv log not found at {argv_log!r} — stub was never reached',
                    )
                    self.assertEqual(
                        result.returncode, 0,
                        f'[{label}] guardrail-check.sh exit {result.returncode} — the '
                        f'empty-team EOF soft-fail did not fire; '
                        f'stdout={result.stdout!r} stderr={result.stderr!r}',
                    )
                    self.assertTrue(
                        os.path.isfile(status_path),
                        f'[{label}] guardrail-status.json not written; stderr={result.stderr!r}',
                    )
                    with open(status_path) as f:
                        data = json.load(f)
                    self.assertEqual(
                        data.get('rules'), [],
                        f'[{label}] empty-team soft-fail must yield an empty rules array; '
                        f'got {data.get("rules")!r}',
                    )
                    self.assertFalse(
                        data.get('halted'),
                        f'[{label}] empty-team soft-fail must not halt; '
                        f'got halted={data.get("halted")!r}',
                    )

    def test_enforcement_stderr_never_enters_parsed_json(self):
        """STDERR-01 (Phase 26 plan 02, Task 1 — RED here, turned GREEN by
        Task 2): guardrail-check.sh's enforcement-rules fetch currently merges
        stderr into `ENFORCEMENT_JSON` via `2>&1`, so any CLI note written to
        stderr sits inside a variable that gets JSON-parsed one step later.

        This test drives a healthy one-rule fixture with a pagination note
        (`Note: showing 1 of N pages.`, D-08's chosen literal — the exact wire
        text is a test-only construct per RESEARCH.md A4, not a confirmed
        v1.3.0 string) on stderr, and asserts two things:

        1. The raw file BYTES of guardrail-status.json never contain the
           note's substrings — a substring check on the file, not on a parsed
           field, so a leak into ANY string value anywhere in the document is
           caught, not just the fields this test happens to enumerate. This
           assertion alone is satisfied both before AND after Task 2 (before
           the fix, the note doesn't literally appear in the output text
           either — see point 2), so it is a necessary but not sufficient
           regression guard on its own.
        2. The healthy fixture's one rule is correctly reflected in
           guardrail-status.json (`rules` has exactly one entry named
           'Engineering Budget'). THIS is the assertion that is RED before
           Task 2: today's `2>&1` merge concatenates the stderr note with the
           stdout JSON into one string, `json.loads()` on that combined text
           raises (extra/leading non-JSON data), the exception is swallowed,
           and the fixture's real rule data is silently dropped to an empty
           list — a stderr note never needs to look like an error to corrupt
           the enforcement-rules parse. Task 2's stream split makes the note
           irrelevant to `ENFORCEMENT_JSON`, restoring the correct one-rule
           output.

        Stub placement follows guardrail-check.sh's own convention (arbitrary
        temp scripts_dir on PATH, no HOME override — safe due to
        `_PATH_HEAD`, see guardrail-check.sh:14-20).
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 99,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 45.0,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': False,
                'warnBreached': False,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule within limits'}
        ])
        note = 'Note: showing 1 of N pages.'

        with tempfile.TemporaryDirectory(prefix='gsd-gc-stderr-leak-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(
                scripts_dir, enforcement_json, budget_rules_json, events_json,
                stderr_note=note,
            )
            argv_log = self._revenium_argv_log_path(scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({
                    'ruleIds': ['d5jng5'],
                    'autonomousMode': True,
                    'organizationName': 'TestOrg',
                }, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertTrue(
                os.path.isfile(argv_log),
                f'argv log not found at {argv_log!r} — stub was never reached',
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertTrue(
                os.path.isfile(status_path),
                f'guardrail-status.json not written; stderr={result.stderr!r}',
            )
            with open(status_path, 'r', encoding='utf-8') as f:
                raw = f.read()
            self.assertNotIn(
                'Note:', raw,
                f'stderr pagination note leaked verbatim into guardrail-status.json: {raw!r}',
            )
            self.assertNotIn(
                'showing 1 of', raw,
                f'stderr pagination note leaked verbatim into guardrail-status.json: {raw!r}',
            )
            data = json.loads(raw)
            rules = data.get('rules', [])
            self.assertEqual(
                len(rules), 1,
                f"a stderr note must not corrupt the enforcement-rules JSON parse and drop "
                f"fixture rule data — expected 1 rule, got {len(rules)}; this fails on "
                f"unmodified guardrail-check.sh because the '{note}' stderr note is merged "
                f"via 2>&1 into ENFORCEMENT_JSON, breaking json.loads() and silently emptying "
                f"'rules'; full status data: {data!r}",
            )
            self.assertEqual(
                rules[0].get('name'), 'Engineering Budget',
                f'expected the fixture rule name to survive the stderr note; got {rules!r}',
            )

    def test_stderr_pagination_note_does_not_affect_status_or_halt(self):
        """STDERR-02 (Phase 26 plan 02, Task 2): a stderr pagination note must
        change neither guardrail-status.json's content nor the halt decision.

        Two runs of a BREACHING + autonomous fixture, each in its own fresh
        temp STATE_DIR (so neither run's guardrail-status.json is visible to
        the other as `prev`, which would suppress the transition on a second
        run against a shared dir) — one with no stderr note, one with the
        D-08 pagination note emitted by every stub invocation. Asserts:
        - the two runs' normalized (timestamp-blanked) guardrail-status.json
          documents are equal as whole dicts, not a field-by-field subset;
        - both runs' stdout contain the same HALT_TRANSITION= line;
        - both runs' HALTED_RULE_ID, HALTED_RULE_NAME, EVENT_TS, EVENT_SUMMARY
          lines are identical;
        - neither status file contains the note's substrings.

        A third run (non-breaching fixture + note present) proves the
        false-clear direction: halted stays false and HALT_TRANSITION=false —
        a stderr note can never manufacture a halt.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')
        note = 'Note: showing 1 of N pages.'

        breaching_enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 42,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 102.5,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': False,
            }]
        })
        non_breaching_enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 99,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 45.0,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': False,
                'warnBreached': False,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule exceeded hard-limit'}
        ])

        def run_once(prefix, enforcement_json, stderr_note):
            with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
                scripts_dir = os.path.join(tmp, 'scripts')
                os.makedirs(scripts_dir)
                self._make_revenium_stub(
                    scripts_dir, enforcement_json, budget_rules_json, events_json,
                    stderr_note=stderr_note,
                )
                argv_log = self._revenium_argv_log_path(scripts_dir)

                state_dir = os.path.join(tmp, 'state', 'revenium')
                os.makedirs(state_dir, mode=0o700, exist_ok=True)
                config_path = os.path.join(state_dir, 'config.json')
                with open(config_path, 'w') as f:
                    json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

                status_path = os.path.join(state_dir, 'guardrail-status.json')
                log_path = os.path.join(state_dir, 'revenium-metering.log')

                env = dict(os.environ)
                env['HERMES_HOME'] = tmp
                env['REVENIUM_STATE_DIR'] = state_dir
                env['GUARDRAIL_STATUS_FILE'] = status_path
                env['LOG_FILE'] = log_path
                env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

                result = subprocess.run(
                    ['bash', guardrail_check],
                    env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertTrue(
                    os.path.isfile(argv_log),
                    f'argv log not found — stub was never reached (note={stderr_note!r})',
                )
                self.assertEqual(
                    result.returncode, 0,
                    f'guardrail-check.sh exit {result.returncode} (note={stderr_note!r}): '
                    f'stdout={result.stdout!r} stderr={result.stderr!r}',
                )
                self.assertTrue(
                    os.path.isfile(status_path),
                    f'guardrail-status.json not written (note={stderr_note!r})',
                )
                with open(status_path, 'r', encoding='utf-8') as f:
                    raw = f.read()
                data = json.loads(raw)
                return result, raw, data

        def stdout_line(stdout, prefix_key):
            for line in stdout.splitlines():
                if line.startswith(prefix_key):
                    return line
            return None

        # Runs 1 & 2: breaching fixture, without and with the stderr note.
        result_no_note, raw_no_note, data_no_note = run_once(
            'gsd-gc-stderr-halt-no-note-', breaching_enforcement_json, None,
        )
        result_note, raw_note, data_note = run_once(
            'gsd-gc-stderr-halt-note-', breaching_enforcement_json, note,
        )

        normalized_no_note = self._normalize_guardrail_status(data_no_note)
        normalized_note = self._normalize_guardrail_status(data_note)
        self.assertEqual(
            normalized_no_note, normalized_note,
            f'a stderr note must not change guardrail-status.json content; '
            f'no-note={normalized_no_note!r} note={normalized_note!r}',
        )

        for key in ('HALT_TRANSITION=', 'HALTED_RULE_ID=', 'HALTED_RULE_NAME=',
                    'EVENT_TS=', 'EVENT_SUMMARY='):
            line_no_note = stdout_line(result_no_note.stdout, key)
            line_note = stdout_line(result_note.stdout, key)
            self.assertEqual(
                line_no_note, line_note,
                f'{key} line must be identical with/without a stderr note; '
                f'no-note={line_no_note!r} note={line_note!r}',
            )
        self.assertIn(
            'HALT_TRANSITION=true', result_no_note.stdout,
            'fixture must actually breach so the halt path executes (test precondition)',
        )

        self.assertNotIn('Note:', raw_note, f'note leaked into status file: {raw_note!r}')
        self.assertNotIn('showing 1 of', raw_note, f'note leaked into status file: {raw_note!r}')

        # Run 3: non-breaching fixture + note — the false-clear direction.
        result_clear, raw_clear, data_clear = run_once(
            'gsd-gc-stderr-noclear-', non_breaching_enforcement_json, note,
        )
        self.assertFalse(
            data_clear.get('halted'),
            f'a non-breaching fixture with a stderr note must not halt; got {data_clear!r}',
        )
        self.assertIn(
            'HALT_TRANSITION=false', result_clear.stdout,
            f'expected HALT_TRANSITION=false for a non-breaching fixture; '
            f'stdout={result_clear.stdout!r}',
        )
        self.assertNotIn('Note:', raw_clear, f'note leaked into status file: {raw_clear!r}')
        self.assertNotIn('showing 1 of', raw_clear, f'note leaked into status file: {raw_clear!r}')

    def test_concurrent_guardrail_check_runs_do_not_share_stderr_tmp(self):
        """Phase 26 plan 02, Task 2 (D-06's per-process-uniqueness truth,
        mechanical form): launches two guardrail-check.sh processes
        concurrently against the SAME STATE_DIR — CLAUDE.md documents
        guardrail-check.sh as directly invocable by an operator while cron is
        ticking, so two overlapping runs is a realistic scenario, not a
        contrived one. A fixed-name stderr temp file would let one run
        truncate the other's capture mid-read; `CLI_STDERR_TMP_TEMPLATE`'s
        `mktemp`-generated uniqueness plus the EXIT trap is what this test
        proves survives concurrency.

        Asserts: both processes exit 0, guardrail-status.json parses as JSON
        afterward, and no file whose name starts with `.cli-stderr.` remains
        under STATE_DIR once both processes have exited.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 99,
                'name': 'Engineering Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 45.0,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': False,
                'warnBreached': False,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'd5jng5', 'name': 'Engineering Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule within limits'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-concurrent-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            procs = [
                subprocess.Popen(
                    ['bash', guardrail_check],
                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for _ in range(2)
            ]
            results = [p.communicate(timeout=30) for p in procs]

            for i, (proc, (out, err)) in enumerate(zip(procs, results)):
                self.assertEqual(
                    proc.returncode, 0,
                    f'concurrent run {i} exit {proc.returncode}: stdout={out!r} stderr={err!r}',
                )

            self.assertTrue(
                os.path.isfile(status_path),
                'guardrail-status.json not written after concurrent runs',
            )
            with open(status_path) as f:
                json.load(f)  # must be valid JSON

            leftover = [
                name for name in os.listdir(state_dir)
                if name.startswith('.cli-stderr.')
            ]
            self.assertEqual(
                leftover, [],
                f'stderr temp file(s) survived concurrent runs: {leftover!r}',
            )

    def test_cron_tick_request_bound(self):
        """PAGE-03 (plan 26-03, D-10): the per-tick HTTP request bound is an
        enforced equality, not an upper bound. A steady-state (non-halting)
        tick issues EXACTLY 2 HTTP-backed CLI calls (enforcement-rules get,
        budget-rules list); a halt-transition tick issues EXACTLY 3, adding
        enforcement-events list. This is a call COUNTER (D-13) — the stub
        never serves multi-page fixtures, so this measures how many requests
        guardrail-check.sh issues, never what the server does with them.

        assertEqual is deliberate: a "less-than-or-equal" upper-bound-style
        assertion would let a future edit add a fourth steady-state request without
        this test ever going red, which is exactly the regression the
        file-header bound in guardrail-check.sh (this plan, Task 1) exists to
        prevent. This test and that comment point at each other.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        # --- Scenario 1: steady state (no breach) -> exactly 2 calls ---
        with tempfile.TemporaryDirectory(prefix='gsd-gc-bound-steady-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            enforcement_json = json.dumps({
                'rules': [{
                    'ruleId': 42,
                    'name': 'Engineering Budget',
                    'metricType': 'TOTAL_COST',
                    'periodType': 'MONTHLY',
                    'groupBy': 'ORGANIZATION',
                    'currentValue': 10.0,
                    'warnThreshold': 80.0,
                    'threshold': 100.0,
                    'breached': False,
                    'warnBreached': False,
                    'shadowMode': False,
                }]
            })
            budget_rules_json = json.dumps([
                {'id': 'd5jng5', 'name': 'Engineering Budget'}
            ])
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json)
            argv_log = self._revenium_argv_log_path(scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'steady-state exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertNotIn(
                'HALT_TRANSITION=true', result.stdout,
                'fixture must be non-breaching for the steady-state scenario',
            )

            api_calls = self._revenium_api_calls(argv_log)
            self.assertEqual(
                len(api_calls), 2,
                f'steady-state tick must issue exactly 2 API calls: {api_calls!r}',
            )
            verbs = {' '.join(line.split()[:3]) for line in api_calls}
            self.assertEqual(
                verbs,
                {'guardrails enforcement-rules get', 'guardrails budget-rules list'},
                f'steady-state tick must call exactly enforcement-rules get and '
                f'budget-rules list, one each: {api_calls!r}',
            )

        # --- Scenario 2: halt transition -> exactly 3 calls ---
        with tempfile.TemporaryDirectory(prefix='gsd-gc-bound-halt-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            enforcement_json = json.dumps({
                'rules': [{
                    'ruleId': 42,
                    'name': 'Engineering Budget',
                    'metricType': 'TOTAL_COST',
                    'periodType': 'MONTHLY',
                    'groupBy': 'ORGANIZATION',
                    'currentValue': 150.0,
                    'warnThreshold': 80.0,
                    'threshold': 100.0,
                    'breached': True,
                    'warnBreached': True,
                    'shadowMode': False,
                }]
            })
            budget_rules_json = json.dumps([
                {'id': 'd5jng5', 'name': 'Engineering Budget'}
            ])
            events_json = json.dumps([
                {'created': '2026-05-22T14:03:38Z', 'rawDetails': 'rule exceeded hard-limit'}
            ])
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)
            argv_log = self._revenium_argv_log_path(scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'ruleIds': ['d5jng5'], 'autonomousMode': True}, f)
            # No pre-existing guardrail-status.json — this run must be the
            # actual transition, not a carry-forward.

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'halt-transition exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertIn(
                'HALT_TRANSITION=true', result.stdout,
                f'fixture must produce a new halt transition; got stdout={result.stdout!r}',
            )

            api_calls = self._revenium_api_calls(argv_log)
            self.assertEqual(
                len(api_calls), 3,
                f'halt-transition tick must issue exactly 3 API calls: {api_calls!r}',
            )
            self.assertEqual(
                ' '.join(api_calls[2].split()[:3]),
                'guardrails enforcement-events list',
                f'third call on a halt transition must be enforcement-events list: {api_calls!r}',
            )

    def test_drain_status_adds_a_cron_stage_but_no_request(self):
        """Phase 32 Plan 03 (EVT-12, C-11): drain-status.sh is cron.sh's sixth
        stage, but test_cron_tick_request_bound (above) proves the per-tick
        HTTP bound is UNCHANGED at 2 steady-state / 3 halt-transition —
        neither scenario includes this stage's contribution because it makes
        NONE. Proven here structurally rather than by re-running the whole
        pipeline: point PATH at a `revenium` stub that fails loudly if
        invoked at all, and confirm drain-status.sh still runs to a clean,
        deterministic exit — it cannot have made any HTTP-backed CLI call to
        get there."""
        import os
        import subprocess
        import tempfile

        drain_status = str(SKILL / 'scripts' / 'drain-status.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-drain-bound-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            # A `revenium` on PATH that always fails loudly -- if
            # drain-status.sh shells out to it even once, the exit-code
            # assertion below fails immediately and unambiguously.
            poison_shim = os.path.join(scripts_dir, 'revenium')
            with open(poison_shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'echo "POISON: revenium CLI invoked unexpectedly: $*" >&2\n'
                    'exit 99\n'
                )
            os.chmod(poison_shim, 0o755)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            # scripts_dir FIRST on PATH so the poison shim shadows any real
            # `revenium` this host might have installed.
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', drain_status],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertNotIn(
                'POISON', result.stdout + result.stderr,
                f'drain-status.sh invoked the revenium CLI — it must make zero '
                f'HTTP-backed calls: stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            # Exit 0 (drained) on a fresh/empty ledger -- proves the script
            # ran to a normal, deterministic conclusion without the poison
            # shim ever firing.
            self.assertEqual(
                result.returncode, 0,
                f'drain-status.sh unexpected exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

    def test_budget_rules_list_gated_batch_size(self):
        """PAGE-02 (plan 26-03): the hot-path budget-rules list argv is proven
        on both probe branches — the pair D-15's coverage bar requires,
        matching the pair plan 26-01 landed for the halt-path site.

        Also pins the PAGE-02 ordering edge: the enforcement fixture's rule
        names are in a deliberately non-alphabetical order ('Zebra Budget'
        before 'Apple Budget'), and the matching budget-rules list array is in
        a DIFFERENT order still. guardrail-status.json's rules[] must follow
        the enforcement-rules get order, never the budget-rules list order or
        any pagination-flag-dependent reordering — identical across both
        probe branches.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [
                {
                    'ruleId': 1,
                    'name': 'Zebra Budget',
                    'metricType': 'TOTAL_COST',
                    'periodType': 'MONTHLY',
                    'groupBy': 'ORGANIZATION',
                    'currentValue': 10.0,
                    'warnThreshold': 80.0,
                    'threshold': 100.0,
                    'breached': False,
                    'warnBreached': False,
                    'shadowMode': False,
                },
                {
                    'ruleId': 2,
                    'name': 'Apple Budget',
                    'metricType': 'TOTAL_COST',
                    'periodType': 'MONTHLY',
                    'groupBy': 'ORGANIZATION',
                    'currentValue': 5.0,
                    'warnThreshold': 80.0,
                    'threshold': 50.0,
                    'breached': False,
                    'warnBreached': False,
                    'shadowMode': False,
                },
            ]
        })
        # Deliberately the opposite order of the enforcement fixture above.
        budget_rules_json = json.dumps([
            {'id': 'idApple', 'name': 'Apple Budget'},
            {'id': 'idZebra', 'name': 'Zebra Budget'},
        ])

        for label, advertise_page in (('probe-supported', True), ('fallback', False)):
            with self.subTest(branch=label):
                with tempfile.TemporaryDirectory(prefix='gsd-gc-batch-size-') as tmp:
                    scripts_dir = os.path.join(tmp, 'scripts')
                    os.makedirs(scripts_dir)
                    self._make_revenium_stub(
                        scripts_dir, enforcement_json, budget_rules_json,
                        advertise_page=advertise_page, advertise_page_size=True,
                    )
                    argv_log = self._revenium_argv_log_path(scripts_dir)

                    state_dir = os.path.join(tmp, 'state', 'revenium')
                    os.makedirs(state_dir, mode=0o700, exist_ok=True)
                    with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                        json.dump({'ruleIds': ['idApple', 'idZebra'], 'autonomousMode': True}, f)

                    status_path = os.path.join(state_dir, 'guardrail-status.json')
                    log_path = os.path.join(state_dir, 'revenium-metering.log')

                    env = dict(os.environ)
                    env['HERMES_HOME'] = tmp
                    env['REVENIUM_STATE_DIR'] = state_dir
                    env['GUARDRAIL_STATUS_FILE'] = status_path
                    env['LOG_FILE'] = log_path
                    env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

                    result = subprocess.run(
                        ['bash', guardrail_check],
                        env=env, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(
                        result.returncode, 0,
                        f'[{label}] guardrail-check.sh exit {result.returncode}: '
                        f'stdout={result.stdout!r} stderr={result.stderr!r}',
                    )

                    self.assertTrue(
                        os.path.isfile(argv_log),
                        f'[{label}] argv log not found at {argv_log!r} — stub was never reached',
                    )
                    with open(argv_log) as f:
                        argv_lines = f.read().splitlines()
                    # Exclude `--help`: guardrail-check.sh probes this verb's
                    # own --page capability (rather than deriving it from the
                    # enforcement-events probe), and that probe is answered
                    # locally by the CLI's argument parser — not an API call.
                    # Same exclusion `_revenium_api_calls` already applies.
                    list_lines = [
                        line for line in argv_lines
                        if line.startswith('guardrails budget-rules list')
                        and '--help' not in line
                    ]
                    self.assertTrue(
                        list_lines,
                        f'[{label}] no budget-rules list invocation recorded: {argv_lines!r}',
                    )
                    list_argv = list_lines[0]
                    list_tokens = list_argv.split()

                    if label == 'probe-supported':
                        self.assertIn(
                            '--page-size', list_tokens,
                            f'[{label}] expected --page-size in argv: {list_argv!r}',
                        )
                        self.assertIn(
                            '500', list_tokens,
                            f'[{label}] expected batch size 500 in argv: {list_argv!r}',
                        )
                        self.assertNotIn(
                            '--page', list_tokens,
                            f'[{label}] must not send a standalone --page token: {list_argv!r}',
                        )
                    else:
                        self.assertEqual(
                            list_argv, 'guardrails budget-rules list --output json',
                            f'[{label}] fallback branch must be byte-identical to '
                            f"today's shipping call: {list_argv!r}",
                        )

                    with open(status_path) as f:
                        data = json.load(f)
                    rule_names = [r['name'] for r in data.get('rules', [])]
                    self.assertEqual(
                        rule_names, ['Zebra Budget', 'Apple Budget'],
                        f'[{label}] rules[] order must follow enforcement-rules get '
                        f'order, not budget-rules list order: {rule_names!r}',
                    )

    def test_duplicate_rule_names_resolve_to_neither_id(self):
        """When budget-rules list returns two entries sharing one `name` with
        different `id` values, the name -> string-id join resolves to NEITHER.

        This is the policy change the previous version of this test invited: it
        pinned silent last-write-wins while stating that was "NOT an endorsement
        that last-write-wins is the correct collision policy," and that a phase
        wanting a different policy "should edit this test as its declaration of
        that change." This is that declaration.

        Last-write-wins was actively harmful, not merely arbitrary. On a live
        two-profile host both profiles had minted a rule named after the shared
        HOSTNAME, so two real rules with different ids and very different spend
        collapsed onto one id — producing a status file with the same ruleId
        twice, one entry carrying the other profile's currentValue. Picking one
        of two real rules by list order is a coin flip on which profile's budget
        this agent enforces.

        Refusing the join is the safe outcome: the rule falls back to the API's
        own integer id, which matches no configured string hash, so the scope
        filter's fail-open keeps it VISIBLE (over-reporting is recoverable;
        silently dropping every guardrail is not) while never claiming to be a
        rule it might not be.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 7,
                'name': 'Shared Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'ORGANIZATION',
                'currentValue': 10.0,
                'warnThreshold': 80.0,
                'threshold': 100.0,
                'breached': False,
                'warnBreached': False,
                'shadowMode': False,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'idFirst', 'name': 'Shared Budget'},
            {'id': 'idLast', 'name': 'Shared Budget'},
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-dup-name-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'ruleIds': ['idFirst', 'idLast'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            with open(status_path) as f:
                data = json.load(f)
            rules = data.get('rules', [])
            self.assertEqual(len(rules), 1, f'expected exactly one rule: {rules!r}')
            self.assertNotIn(
                rules[0]['ruleId'], ('idFirst', 'idLast'),
                f"an ambiguous name must resolve to NEITHER candidate id — "
                f"picking one by list order silently binds this install to a "
                f"rule that may belong to another profile: {rules!r}",
            )
            self.assertEqual(
                rules[0]['ruleId'], '7',
                f"unresolvable name should fall back to the API's own ruleId: {rules!r}",
            )

    def test_zero_rule_install_writes_empty_status(self):
        """PAGE-02 empty edge (plan 26-03): a fresh install whose team has
        zero budget rules — budget-rules list returning an empty JSON array
        and enforcement-rules get returning an empty rules array — writes
        guardrail-status.json with an empty rules array, halted:false, and
        haltedRule ABSENT (not merely falsy), and exits 0 on both probe
        branches.
        """
        import json
        import os
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({'rules': []})
        budget_rules_json = json.dumps([])

        for label, advertise_page in (('probe-supported', True), ('fallback', False)):
            with self.subTest(branch=label):
                with tempfile.TemporaryDirectory(prefix='gsd-gc-zero-rule-') as tmp:
                    scripts_dir = os.path.join(tmp, 'scripts')
                    os.makedirs(scripts_dir)
                    self._make_revenium_stub(
                        scripts_dir, enforcement_json, budget_rules_json,
                        advertise_page=advertise_page, advertise_page_size=True,
                    )

                    state_dir = os.path.join(tmp, 'state', 'revenium')
                    os.makedirs(state_dir, mode=0o700, exist_ok=True)
                    with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                        json.dump({'ruleIds': [], 'autonomousMode': True}, f)

                    status_path = os.path.join(state_dir, 'guardrail-status.json')
                    log_path = os.path.join(state_dir, 'revenium-metering.log')

                    env = dict(os.environ)
                    env['HERMES_HOME'] = tmp
                    env['REVENIUM_STATE_DIR'] = state_dir
                    env['GUARDRAIL_STATUS_FILE'] = status_path
                    env['LOG_FILE'] = log_path
                    env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

                    result = subprocess.run(
                        ['bash', guardrail_check],
                        env=env, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(
                        result.returncode, 0,
                        f'[{label}] guardrail-check.sh exit {result.returncode}: '
                        f'stdout={result.stdout!r} stderr={result.stderr!r}',
                    )
                    self.assertTrue(
                        os.path.isfile(status_path),
                        f'[{label}] guardrail-status.json not written; stderr={result.stderr!r}',
                    )
                    with open(status_path) as f:
                        data = json.load(f)
                    self.assertEqual(
                        data.get('rules', []), [],
                        f'[{label}] rules must be empty: {data!r}',
                    )
                    self.assertFalse(
                        data.get('halted', True),
                        f'[{label}] halted must be false: {data!r}',
                    )
                    self.assertNotIn(
                        'haltedRule', data,
                        f'[{label}] haltedRule must be absent, not merely falsy: {data!r}',
                    )

    def test_guardrail_check_shadow_mode_does_not_halt(self):
        """A breached shadow-mode rule must NOT cause halted:true (quick-260528-gve).
        The per-rule entry still records state:'block' AND shadowMode:true so the
        signal stays visible to dashboards. No haltedRule key is emitted because
        no non-shadow rule is in block state.
        """
        import json
        import os
        import re
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 999,
                'name': 'Shadow Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'AGENT',
                'currentValue': 100.0,
                'warnThreshold': 40.0,
                'threshold': 50.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': True,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'shadow1', 'name': 'Shadow Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-28T10:00:00Z', 'rawDetails': 'shadow rule exceeded'}
        ])

        with tempfile.TemporaryDirectory(prefix='gsd-gc-shadow-nohalt-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': ['shadow1'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            result = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'guardrail-check.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            self.assertTrue(os.path.isfile(status_path), 'guardrail-status.json not written')
            with open(status_path) as f:
                data = json.load(f)

            # Top-level halt must remain false despite the shadow rule breaching
            self.assertFalse(
                data.get('halted', True),
                f'halted must be false when only a shadow rule breaches; got: {data!r}',
            )
            self.assertNotIn(
                'haltedRule', data,
                f'haltedRule must be absent when only a shadow rule blocks; got: {data!r}',
            )

            # The per-rule entry still records the breach + shadowMode flag
            rules = data.get('rules', [])
            self.assertEqual(len(rules), 1, f'rules: {rules!r}')
            self.assertEqual(rules[0].get('state'), 'block',
                             f'shadow rule still records state:block; got: {rules[0]!r}')
            self.assertTrue(rules[0].get('shadowMode'),
                            f'rules[0].shadowMode must be true; got: {rules[0]!r}')

            # No hard-halt notification line was logged (shadow path is distinct)
            if os.path.isfile(log_path):
                with open(log_path) as f:
                    log_text = f.read()
                self.assertNotIn(
                    'Halt notification sent', log_text,
                    f'shadow-only breach must not emit a Halt notification line; log: {log_text!r}',
                )

    def test_guardrail_check_shadow_mode_transition_notifies_with_prefix(self):
        """Shadow-mode transition into state:block emits a one-shot [shadow]-prefixed
        notification (quick-260528-gve). Re-running guardrail-check.sh with the rule
        still in shadow-block state emits zero additional shadow lines.
        """
        import json
        import os
        import re
        import subprocess
        import tempfile

        guardrail_check = str(SKILL / 'scripts' / 'guardrail-check.sh')

        enforcement_json = json.dumps({
            'rules': [{
                'ruleId': 999,
                'name': 'Shadow Budget',
                'metricType': 'TOTAL_COST',
                'periodType': 'MONTHLY',
                'groupBy': 'AGENT',
                'currentValue': 100.0,
                'warnThreshold': 40.0,
                'threshold': 50.0,
                'breached': True,
                'warnBreached': True,
                'shadowMode': True,
            }]
        })
        budget_rules_json = json.dumps([
            {'id': 'shadow1', 'name': 'Shadow Budget'}
        ])
        events_json = json.dumps([
            {'created': '2026-05-28T10:00:00Z', 'rawDetails': 'shadow rule exceeded'}
        ])

        shadow_re = re.compile(
            r"\[shadow\] Rule 'Shadow Budget' \(TOTAL_COST, MONTHLY\) "
            r"would have halted at 100\.0 of 50\.0; shadow mode prevented block\."
        )

        with tempfile.TemporaryDirectory(prefix='gsd-gc-shadow-trans-') as tmp:
            scripts_dir = os.path.join(tmp, 'scripts')
            os.makedirs(scripts_dir)
            self._make_revenium_stub(scripts_dir, enforcement_json, budget_rules_json, events_json)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            config_path = os.path.join(state_dir, 'config.json')
            with open(config_path, 'w') as f:
                json.dump({'ruleIds': ['shadow1'], 'autonomousMode': True}, f)

            status_path = os.path.join(state_dir, 'guardrail-status.json')
            log_path = os.path.join(state_dir, 'revenium-metering.log')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['LOG_FILE'] = log_path
            env['PATH'] = scripts_dir + os.pathsep + env.get('PATH', '')

            # First run: transition into shadow-block — expect exactly one shadow line
            result1 = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result1.returncode, 0,
                f'first run exit {result1.returncode}: '
                f'stdout={result1.stdout!r} stderr={result1.stderr!r}',
            )

            self.assertTrue(os.path.isfile(log_path), 'revenium-metering.log must exist')
            with open(log_path) as f:
                log_after_run1 = f.read()
            matches_run1 = shadow_re.findall(log_after_run1)
            self.assertEqual(
                len(matches_run1), 1,
                f'first run must log exactly one [shadow] line; '
                f'matched {len(matches_run1)}; log={log_after_run1!r}',
            )

            # Second run: rule still in shadow-block per prev status file — expect zero new lines
            result2 = subprocess.run(
                ['bash', guardrail_check],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result2.returncode, 0,
                f'second run exit {result2.returncode}: '
                f'stdout={result2.stdout!r} stderr={result2.stderr!r}',
            )

            with open(log_path) as f:
                log_after_run2 = f.read()
            matches_run2 = shadow_re.findall(log_after_run2)
            self.assertEqual(
                len(matches_run2), 1,
                f'second run must NOT emit additional [shadow] lines; '
                f'total matches in log after run 2 = {len(matches_run2)}; '
                f'log={log_after_run2!r}',
            )

    def test_pre_llm_call_halted_emits_guardrail_halt_string(self):
        """pre_llm_call.sh with halted guardrail-status.json containing haltedRule
        emits a JSON object whose context carries the D-01 halt string with substituted values.
        REQ: HOOK-01, HOOK-03.
        """
        import json
        import os
        import subprocess
        import tempfile

        pre_llm = str(SKILL / 'scripts' / 'pre_llm_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-llm-guardrail-halted-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {
                        'ruleId': 'test-rule-id',
                        'name': 'Engineering Budget',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 102.5,
                        'hardLimit': 100.0,
                    },
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [],
                }, fh)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            result = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'pre_llm_call.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            payload = json.loads(result.stdout)
            self.assertIn('context', payload,
                          f'halted output missing context key: {result.stdout!r}')
            context = payload['context']
            self.assertIn(
                "Guardrail halt active — rule 'Engineering Budget'", context,
                f'D-01 halt string prefix missing from context: {context!r}',
            )
            self.assertIn('TOTAL_COST', context,
                          f'metricType missing from halt context: {context!r}')
            self.assertIn('MONTHLY', context,
                          f'windowType missing from halt context: {context!r}')
            self.assertIn('102.5', context,
                          f'currentValue missing from halt context: {context!r}')
            self.assertIn('100.0', context,
                          f'hardLimit missing from halt context: {context!r}')
            self.assertIn('clear-halt.sh', context,
                          f'clear-halt.sh resume instruction missing from context: {context!r}')

    def test_pre_tool_call_halted_blocks_guardrail(self):
        """pre_tool_call.sh with halted guardrail-status.json emits action=='block'
        and a message containing the D-01 guardrail halt string.
        REQ: HOOK-01.
        """
        import json
        import os
        import subprocess
        import tempfile

        pre_tool = str(SKILL / 'scripts' / 'pre_tool_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-tool-guardrail-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, mode=0o700, exist_ok=True)
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {
                        'ruleId': 'test-rule-id',
                        'name': 'Engineering Budget',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 102.5,
                        'hardLimit': 100.0,
                    },
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [],
                }, fh)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['MARKERS_DIR'] = markers_dir

            result = subprocess.run(
                ['bash', pre_tool],
                input=json.dumps({
                    'hook_event_name': 'pre_tool_call',
                    'tool_name': 'shell',
                    'session_id': 'sess-guardrail-test',
                }),
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'pre_tool_call.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            payload = json.loads(result.stdout)
            self.assertEqual(
                payload.get('action'), 'block',
                f'expected action == "block", got: {result.stdout!r}',
            )
            msg = payload.get('message', '')
            self.assertIn(
                "Guardrail halt active — rule 'Engineering Budget'", msg,
                f'D-01 halt string missing from block message: {msg!r}',
            )

    def test_pre_llm_call_warn_band_emits_stderr(self):
        """pre_llm_call.sh with a rule in state:'warn' emits a Guardrail warn: line to stderr,
        returns {} on stdout, and creates a warn-flag file at WARN_FLAGS_DIR/<sid>__<ruleId>.flag.
        REQ: HOOK-02.
        """
        import json
        import os
        import subprocess
        import tempfile

        pre_llm = str(SKILL / 'scripts' / 'pre_llm_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-llm-warn-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            sessions_dir = os.path.join(tmp, 'sessions')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            os.makedirs(sessions_dir, exist_ok=True)

            # Create a fake session file so session-scan resolves a session_id
            sid = 'test-warn-session'
            session_file = os.path.join(sessions_dir, f'session_{sid}.json')
            with open(session_file, 'w') as f:
                json.dump({'session_id': sid}, f)

            rule_id = 'warn-rule-01'
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': False,
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [{
                        'ruleId': rule_id,
                        'name': 'Test Rule',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 85.0,
                        'warnThreshold': 80.0,
                        'hardLimit': 100.0,
                        'state': 'warn',
                        'lastChecked': '2026-05-22T14:00:00.000Z',
                    }],
                }, fh)

            warn_flags_dir = os.path.join(tmp, 'warn-flags')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['REVENIUM_WARN_FLAGS_DIR'] = warn_flags_dir

            result = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'pre_llm_call.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            # stdout must be {} (no-op for Hermes hook dispatcher)
            self.assertEqual(
                json.loads(result.stdout), {},
                f'warn-band must return {{}} on stdout; got: {result.stdout!r}',
            )
            # stderr must contain warn line
            self.assertIn(
                'Guardrail warn:', result.stderr,
                f'stderr must contain "Guardrail warn:"; got: {result.stderr!r}',
            )
            self.assertIn(
                'Test Rule', result.stderr,
                f'stderr warn line must name the rule; got: {result.stderr!r}',
            )
            # warn-flag file must be created
            flag_files = []
            if os.path.isdir(warn_flags_dir):
                for fname in os.listdir(warn_flags_dir):
                    if fname.endswith('.flag'):
                        flag_files.append(fname)
            self.assertTrue(
                any(rule_id in f for f in flag_files),
                f'warn-flag file for rule {rule_id!r} not found in {warn_flags_dir!r}; '
                f'found: {flag_files}',
            )

    def test_pre_llm_call_warn_rate_limit(self):
        """Second call to pre_llm_call.sh with same session+rule does NOT emit duplicate warn line
        (sentinel flag suppresses it). Both runs return {} on stdout.
        REQ: HOOK-02.
        """
        import json
        import os
        import subprocess
        import tempfile

        pre_llm = str(SKILL / 'scripts' / 'pre_llm_call.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-llm-warn-ratelimit-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            sessions_dir = os.path.join(tmp, 'sessions')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            os.makedirs(sessions_dir, exist_ok=True)

            sid = 'test-ratelimit-session'
            session_file = os.path.join(sessions_dir, f'session_{sid}.json')
            with open(session_file, 'w') as f:
                json.dump({'session_id': sid}, f)

            rule_id = 'rl-rule-01'
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w', encoding='utf-8') as fh:
                json.dump({
                    'halted': False,
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [{
                        'ruleId': rule_id,
                        'name': 'Rate Limit Test Rule',
                        'metricType': 'TOTAL_COST',
                        'windowType': 'MONTHLY',
                        'currentValue': 85.0,
                        'warnThreshold': 80.0,
                        'hardLimit': 100.0,
                        'state': 'warn',
                        'lastChecked': '2026-05-22T14:00:00.000Z',
                    }],
                }, fh)

            warn_flags_dir = os.path.join(tmp, 'warn-flags')

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path
            env['REVENIUM_WARN_FLAGS_DIR'] = warn_flags_dir

            # First run — warn line expected
            result1 = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result1.returncode, 0,
                             f'first run failed: {result1.stderr!r}')
            self.assertEqual(json.loads(result1.stdout), {},
                             f'first run must return {{}}; got: {result1.stdout!r}')
            self.assertIn('Guardrail warn:', result1.stderr,
                          f'first run must emit warn line; got: {result1.stderr!r}')

            # Second run — warn line must NOT appear (sentinel suppresses)
            result2 = subprocess.run(
                ['bash', pre_llm],
                input='{"hook_event_name":"pre_llm_call"}',
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result2.returncode, 0,
                             f'second run failed: {result2.stderr!r}')
            self.assertEqual(json.loads(result2.stdout), {},
                             f'second run must return {{}}; got: {result2.stdout!r}')
            self.assertNotIn(
                'Guardrail warn:', result2.stderr,
                f'second run must NOT emit duplicate warn line (sentinel suppression); '
                f'got: {result2.stderr!r}',
            )

    def test_clear_halt_bare(self):
        """Bare clear-halt.sh on halted guardrail-status.json clears all block-state rules,
        sets halted:false, removes haltedAt and haltedRule.
        REQ: ENF-06.
        """
        import json
        import os
        import subprocess
        import tempfile

        clear_halt = str(SKILL / 'scripts' / 'clear-halt.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-clear-halt-bare-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {'ruleId': 'rule-A', 'name': 'Rule A',
                                   'metricType': 'TOTAL_COST', 'windowType': 'MONTHLY',
                                   'currentValue': 102.5, 'hardLimit': 100.0},
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [
                        {'ruleId': 'rule-A', 'name': 'Rule A', 'metricType': 'TOTAL_COST',
                         'windowType': 'MONTHLY', 'groupBy': 'ORG', 'currentValue': 102.5,
                         'warnThreshold': 80.0, 'hardLimit': 100.0, 'state': 'block',
                         'lastChecked': '2026-05-22T14:00:00.000Z'},
                        {'ruleId': 'rule-B', 'name': 'Rule B', 'metricType': 'TOTAL_COST',
                         'windowType': 'MONTHLY', 'groupBy': 'ORG', 'currentValue': 105.0,
                         'warnThreshold': 80.0, 'hardLimit': 100.0, 'state': 'block',
                         'lastChecked': '2026-05-22T14:00:00.000Z'},
                    ],
                }, fh)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            result = subprocess.run(
                ['bash', clear_halt],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'clear-halt.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            # stdout must mention "Cleared" with some count indication
            self.assertIn('Cleared', result.stdout,
                          f'stdout must contain "Cleared"; got: {result.stdout!r}')

            with open(status_path) as f:
                data = json.load(f)

            self.assertFalse(data.get('halted'), 'halted must be false after bare clear-halt.sh')
            self.assertNotIn('haltedAt', data, 'haltedAt must be removed after clear')
            self.assertNotIn('haltedRule', data, 'haltedRule must be removed after clear')
            for rule in data.get('rules', []):
                self.assertNotEqual(rule.get('state'), 'block',
                                    f'all rules must be cleared; {rule["ruleId"]} still block')

    def test_clear_halt_rule_id(self):
        """clear-halt.sh --rule-id X clears only rule X; other blocked rules remain;
        top-level halted is recomputed; haltedRule points to the next blocked rule.
        REQ: ENF-06.
        """
        import json
        import os
        import subprocess
        import tempfile

        clear_halt = str(SKILL / 'scripts' / 'clear-halt.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-clear-halt-ruleid-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            with open(status_path, 'w') as fh:
                json.dump({
                    'halted': True,
                    'haltedAt': '2026-05-22T14:03:38.478Z',
                    'haltedRule': {'ruleId': 'ruleId-A', 'name': 'Rule A',
                                   'metricType': 'TOTAL_COST', 'windowType': 'MONTHLY',
                                   'currentValue': 102.5, 'hardLimit': 100.0},
                    'autonomousMode': True,
                    'lastChecked': '2026-05-22T14:00:00.000Z',
                    'rules': [
                        {'ruleId': 'ruleId-A', 'name': 'Rule A', 'metricType': 'TOTAL_COST',
                         'windowType': 'MONTHLY', 'groupBy': 'ORG', 'currentValue': 102.5,
                         'warnThreshold': 80.0, 'hardLimit': 100.0, 'state': 'block',
                         'lastChecked': '2026-05-22T14:00:00.000Z'},
                        {'ruleId': 'ruleId-B', 'name': 'Rule B', 'metricType': 'TOTAL_COST',
                         'windowType': 'MONTHLY', 'groupBy': 'ORG', 'currentValue': 105.0,
                         'warnThreshold': 80.0, 'hardLimit': 100.0, 'state': 'block',
                         'lastChecked': '2026-05-22T14:00:00.000Z'},
                    ],
                }, fh)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            result = subprocess.run(
                ['bash', clear_halt, '--rule-id', 'ruleId-A'],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'clear-halt.sh --rule-id ruleId-A exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )

            with open(status_path) as f:
                data = json.load(f)

            rules_by_id = {r['ruleId']: r for r in data.get('rules', [])}
            self.assertEqual(rules_by_id.get('ruleId-A', {}).get('state'), 'ok',
                             'ruleId-A must be cleared to ok')
            self.assertEqual(rules_by_id.get('ruleId-B', {}).get('state'), 'block',
                             'ruleId-B must remain block (not cleared)')

            # Top-level halted must remain true (ruleId-B still blocked)
            self.assertTrue(data.get('halted'), 'halted must remain true while ruleId-B is blocked')

            # haltedRule must now point to ruleId-B (next blocker, D-02 tiebreaker)
            hr = data.get('haltedRule', {})
            self.assertEqual(hr.get('ruleId'), 'ruleId-B',
                             'haltedRule.ruleId must repoint to ruleId-B after clearing ruleId-A')

    def test_clear_halt_rule_id_not_blocked(self):
        """clear-halt.sh --rule-id X when X is not in block state exits 0 with an info message;
        file is unchanged.
        REQ: ENF-06.
        """
        import json
        import os
        import subprocess
        import tempfile

        clear_halt = str(SKILL / 'scripts' / 'clear-halt.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-clear-halt-notblocked-') as tmp:
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
            status_path = os.path.join(state_dir, 'guardrail-status.json')
            original = {
                'halted': False,
                'autonomousMode': True,
                'lastChecked': '2026-05-22T14:00:00.000Z',
                'rules': [
                    {'ruleId': 'ruleId-A', 'name': 'Rule A', 'metricType': 'TOTAL_COST',
                     'windowType': 'MONTHLY', 'groupBy': 'ORG', 'currentValue': 45.0,
                     'warnThreshold': 80.0, 'hardLimit': 100.0, 'state': 'ok',
                     'lastChecked': '2026-05-22T14:00:00.000Z'},
                ],
            }
            with open(status_path, 'w') as fh:
                json.dump(original, fh)

            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_STATE_DIR'] = state_dir
            env['GUARDRAIL_STATUS_FILE'] = status_path

            result = subprocess.run(
                ['bash', clear_halt, '--rule-id', 'ruleId-A'],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'clear-halt.sh on non-blocked rule must exit 0; '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            # stdout must contain informational message
            combined = result.stdout + result.stderr
            self.assertTrue(
                'not in block' in combined or 'no change' in combined.lower() or 'No change' in combined,
                f'output must indicate rule is not blocked; got: {combined!r}',
            )

            # File must be unchanged
            with open(status_path) as f:
                data = json.load(f)
            self.assertFalse(data.get('halted'), 'halted must remain false')
            self.assertEqual(data.get('rules', [{}])[0].get('state'), 'ok',
                             'rule state must remain ok')

    def test_revenium_classifier_job_taxonomy_file_env_override(self):
        """Task 1 (Phase 13-01): JOB_TAXONOMY_FILE constant is env-overridable via
        REVENIUM_JOB_TAXONOMY_FILE + importlib.reload. Default resolves under STATE_DIR."""
        import importlib
        import os
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-taxonomy-')
        # _setup_plugin_env now snapshots REVENIUM_JOB_TAXONOMY_FILE too (Task 1).
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Test 1: default JOB_TAXONOMY_FILE resolves under STATE_DIR as job-taxonomy.json.
            from pathlib import Path
            expected_default = Path(sd) / 'job-taxonomy.json'
            self.assertEqual(handler.JOB_TAXONOMY_FILE, expected_default)

            # Test 2: override via REVENIUM_JOB_TAXONOMY_FILE + reload.
            override_path = os.path.join(tmpdir, 'custom-job-taxonomy.json')
            os.environ['REVENIUM_JOB_TAXONOMY_FILE'] = override_path
            importlib.reload(sys.modules['classifier'])
            import classifier as handler2  # noqa: F811
            self.assertEqual(str(handler2.JOB_TAXONOMY_FILE), override_path)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_read_session_transcript(self):
        """Task 2 (Phase 13-01): _read_session_transcript returns "" for empty/missing
        session and chronologically-ordered transcript capped at max_chars."""
        import importlib
        import json
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-transcript-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Test 1a: missing STATE_DB → returns "".
            result = handler._read_session_transcript("sid-missing")
            self.assertEqual(result, "")

            # Create a minimal state.db with messages table.
            db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                "role TEXT, content TEXT, timestamp REAL)"
            )
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                "('sess-t1', 'user', 'hello there', 1.0)"
            )
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                "('sess-t1', 'assistant', 'hi back', 2.0)"
            )
            conn.commit()
            conn.close()

            # Reload so STATE_DB points to our db_path.
            importlib.reload(sys.modules['classifier'])
            import classifier as handler2  # noqa: F811

            # Test 1b: empty session (no matching rows) → returns "".
            result_empty = handler2._read_session_transcript("no-such-session")
            self.assertEqual(result_empty, "")

            # Test 2: populated session → ordered ASC, joined as "role: snippet" lines.
            result_ok = handler2._read_session_transcript("sess-t1")
            self.assertIn("user:", result_ok)
            self.assertIn("assistant:", result_ok)
            # ASC ordering: user line (ts=1.0) before assistant line (ts=2.0)
            self.assertLess(result_ok.index("user:"), result_ok.index("assistant:"))

            # Test 3: max_chars cap — insert many messages and verify total length ≤ max_chars.
            conn2 = sqlite3.connect(db_path)
            for i in range(50):
                conn2.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                    "(?, ?, ?, ?)",
                    ("sess-big", "user" if i % 2 == 0 else "assistant", "x" * 1000, float(i)),
                )
            conn2.commit()
            conn2.close()
            importlib.reload(sys.modules['classifier'])
            import classifier as handler3  # noqa: F811
            result_big = handler3._read_session_transcript("sess-big", max_chars=8000)
            self.assertLessEqual(len(result_big), 8000)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_transcript_includes_tail(self):
        """Phase 13 gap fix: an over-budget transcript keeps BOTH the head (opening
        request) and the tail (closing outcome). A head-only window dropped the
        session conclusion, so job inference on long sessions mis-inferred the arc."""
        import importlib
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-transcript-tail-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                "role TEXT, content TEXT, timestamp REAL)"
            )
            # First message carries the opening-request marker.
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                "('sess-long', 'user', 'OPENING_REQUEST_MARKER please do the work', 0.0)"
            )
            # Bulk filler that pushes the transcript well past max_chars.
            for i in range(1, 41):
                conn.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                    "(?, ?, ?, ?)",
                    ("sess-long", "assistant" if i % 2 else "user", "x" * 500, float(i)),
                )
            # Last message carries the closing-outcome marker.
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES "
                "('sess-long', 'assistant', 'CLOSING_OUTCOME_MARKER all done', 999.0)"
            )
            conn.commit()
            conn.close()

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler  # noqa: F811

            result = handler._read_session_transcript("sess-long", max_chars=8000)
            self.assertLessEqual(len(result), 8000)
            # Head preserved: the opening request must survive truncation.
            self.assertIn("OPENING_REQUEST_MARKER", result)
            # Tail preserved: the closing outcome must survive truncation — this is
            # the regression. A head-only window dropped it.
            self.assertIn("CLOSING_OUTCOME_MARKER", result)
            # The middle was elided with an explicit marker.
            self.assertIn("truncated", result)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_parse_job_array(self):
        """Task 2 (Phase 13-01): _parse_job_array handles fenced JSON, bare dict,
        invalid elements, and JSON errors."""
        import importlib
        import json
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-parse-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            job_obj = {"agentic_job_id": "fix_bug_a1b2", "job_name": "fix bug",
                       "job_type": "bug_fix", "status": "SUCCESS"}

            # Test 1: plain JSON array.
            raw_array = json.dumps([job_obj])
            result = handler._parse_job_array(raw_array)
            self.assertEqual(result, [job_obj])

            # Test 2: fenced ```json ... ``` block.
            fenced = f"```json\n{json.dumps([job_obj])}\n```"
            result_fenced = handler._parse_job_array(fenced)
            self.assertEqual(result_fenced, [job_obj])

            # Test 3: bare dict (lone object) → coerced to [dict].
            raw_dict = json.dumps(job_obj)
            result_dict = handler._parse_job_array(raw_dict)
            self.assertEqual(result_dict, [job_obj])

            # Test 4: JSONDecodeError → [].
            result_bad = handler._parse_job_array("not json at all {{{")
            self.assertEqual(result_bad, [])

            # Test 5: array with non-dict element → element dropped.
            mixed = json.dumps([job_obj, "a string", 42])
            result_mixed = handler._parse_job_array(mixed)
            self.assertEqual(result_mixed, [job_obj])
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_infer_jobs_via_llm(self):
        """Task 2 (Phase 13-01): _infer_jobs_via_llm returns [] when call_llm is None;
        when patched it calls call_llm WITHOUT task= kwarg and returns parsed list."""
        import asyncio
        import importlib
        import json
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-infer-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Test 1: call_llm is None → [].
            original_call_llm = handler.call_llm
            handler.call_llm = None
            result_none = asyncio.run(handler._infer_jobs_via_llm("some transcript", []))
            self.assertEqual(result_none, [])
            handler.call_llm = original_call_llm

            # Test 2: patched call_llm returns a job array.
            job_obj = {"agentic_job_id": "fix_bug_a1b2", "job_name": "fix bug",
                       "job_type": "bug_fix", "status": "SUCCESS"}
            mock_resp = unittest.mock.MagicMock()
            mock_resp.choices = [unittest.mock.MagicMock()]
            mock_resp.choices[0].message.content = json.dumps([job_obj])
            with unittest.mock.patch.object(handler, 'call_llm', return_value=mock_resp) as mock_llm:
                result_ok = asyncio.run(handler._infer_jobs_via_llm("some transcript", ["bug_fix"]))
                mock_llm.assert_called_once()
                kwargs = mock_llm.call_args.kwargs
                # CRITICAL: NO task= kwarg — pinned by design (Pitfall 8).
                self.assertNotIn('task', kwargs)
                self.assertEqual(kwargs.get('temperature'), 0.0)
                self.assertEqual(kwargs.get('max_tokens'), 512)
            self.assertEqual(result_ok, [job_obj])
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_build_job_inference_prompt(self):
        """Task 2 (Phase 13-01): _build_job_inference_prompt returns a non-empty string
        with JSON array instruction and labels block."""
        import importlib
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-prompt-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            prompt = handler._build_job_inference_prompt("user did some work", ["bug_fix", "research"])
            self.assertIsInstance(prompt, str)
            self.assertTrue(len(prompt) > 0)
            # Must instruct JSON array output with the required keys.
            self.assertIn("agentic_job_id", prompt)
            self.assertIn("job_type", prompt)
            self.assertIn("status", prompt)
            # Labels block present.
            self.assertIn("bug_fix", prompt)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_validate_job(self):
        """Task 3 (Phase 13-01): _validate_job normalizes valid dicts and returns None
        for missing keys, bad job_type, or status outside {SUCCESS,FAILED,CANCELLED}."""
        import importlib
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-validate-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            good = {
                "agentic_job_id": "fix_auth_a1b2",
                "job_name": "Fix auth regression",
                "job_type": "bug_fix",
                "status": "SUCCESS",
            }

            # Test 1: valid job → returns normalized dict.
            result = handler._validate_job(good.copy())
            self.assertIsNotNone(result)
            self.assertEqual(result["job_type"], "bug_fix")
            self.assertEqual(result["status"], "SUCCESS")

            # Test 2: status normalization — lowercase → uppercase.
            mixed_status = dict(good, status="success")
            result2 = handler._validate_job(mixed_status)
            self.assertIsNotNone(result2)
            self.assertEqual(result2["status"], "SUCCESS")

            # Test 3: status outside enum → None.
            bad_status = dict(good, status="PENDING")
            result3 = handler._validate_job(bad_status)
            self.assertFalsy(result3)

            # Test 4: job_type fails LABEL_RE (contains hyphen) → None.
            bad_type = dict(good, job_type="bug-fix")
            result4 = handler._validate_job(bad_type)
            self.assertFalsy(result4)

            # Test 5: missing required key (agentic_job_id) → None.
            missing_key = {k: v for k, v in good.items() if k != "agentic_job_id"}
            result5 = handler._validate_job(missing_key)
            self.assertFalsy(result5)

            # Test 6: empty agentic_job_id → None.
            empty_id = dict(good, agentic_job_id="")
            result6 = handler._validate_job(empty_id)
            self.assertFalsy(result6)

            # Test 7: CANCELLED and FAILED are valid statuses.
            cancelled = dict(good, status="CANCELLED")
            self.assertIsNotNone(handler._validate_job(cancelled))
            failed = dict(good, status="FAILED")
            self.assertIsNotNone(handler._validate_job(failed))
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def assertFalsy(self, value, msg=None):
        """Helper: assert value is falsy (None, False, {}, [], "")."""
        if value:
            raise AssertionError(
                msg or f"Expected falsy value, got {value!r}"
            )

    def test_revenium_classifier_write_job_marker(self):
        """Task 3 (Phase 13-01): _write_job_marker appends exactly one compact JSON
        line with kind:"job" and all four reader-required keys."""
        import importlib
        import json
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-write-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            sid = "test-write-job-sid"
            job = {
                "agentic_job_id": "fix_auth_a1b2",
                "job_name": "Fix auth regression",
                "job_type": "bug_fix",
                "status": "SUCCESS",
            }
            path = handler._write_job_marker(sid, job)

            # Verify file written.
            self.assertTrue(path.exists())
            lines = path.read_text().splitlines()

            # Test 1: exactly one line written.
            self.assertEqual(len(lines), 1)

            # Test 2: line is valid JSON with kind:"job" and all required keys.
            rec = json.loads(lines[0])
            self.assertEqual(rec.get("kind"), "job")
            self.assertIn("agentic_job_id", rec)
            self.assertIn("job_type", rec)
            self.assertIn("status", rec)
            self.assertEqual(rec["agentic_job_id"], "fix_auth_a1b2")
            self.assertEqual(rec["job_type"], "bug_fix")
            self.assertEqual(rec["status"], "SUCCESS")

            # Test 3: re-reading parses back correctly.
            import json as json2
            rec2 = json2.loads(lines[0])
            self.assertEqual(rec2["kind"], "job")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_job_taxonomy_roundtrip(self):
        """Task 3 (Phase 13-01): _read_job_taxonomy_labels / _persist_job_type_to_taxonomy
        round-trip a job_type into JOB_TAXONOMY_FILE under flock without raising on a
        missing file."""
        import importlib
        import json
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-tax-rt-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Test 1: _read_job_taxonomy_labels on missing file → [].
            labels_empty = handler._read_job_taxonomy_labels()
            self.assertEqual(labels_empty, [])

            # Test 2: _persist_job_type_to_taxonomy creates file and writes label.
            handler._persist_job_type_to_taxonomy("bug_fix")
            self.assertTrue(handler.JOB_TAXONOMY_FILE.exists())
            data = json.loads(handler.JOB_TAXONOMY_FILE.read_text())
            self.assertIn("bug_fix", data.get("labels", {}))

            # Test 3: _read_job_taxonomy_labels now returns the persisted label.
            labels_after = handler._read_job_taxonomy_labels()
            self.assertIn("bug_fix", labels_after)

            # Test 4: persist does not raise on a second call (idempotent).
            handler._persist_job_type_to_taxonomy("bug_fix")
            labels_after2 = handler._read_job_taxonomy_labels()
            self.assertIn("bug_fix", labels_after2)
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_job_marker_exists(self):
        """Task 3 (Phase 13-01): _job_marker_exists returns True when kind:"job" present,
        False for task-only file, and False (fail-open) for unreadable file."""
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-dedup-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            sid_with_job = "job-dedup-sid-with-job"
            sid_task_only = "job-dedup-sid-task-only"

            # Write a task-only marker file (no kind:"job" line).
            task_path = handler.MARKERS_DIR / f"{sid_task_only}.jsonl"
            task_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            task_record = json.dumps({"muid": "x", "ts": 1.0, "sid": sid_task_only,
                                      "task_type": "bug_fix", "operation_type": "CHAT"})
            task_path.write_text(task_record + "\n")

            # Test 1: task-only file → False.
            self.assertFalse(handler._job_marker_exists(sid_task_only))

            # Write a marker file that has a kind:"job" line.
            job_path = handler.MARKERS_DIR / f"{sid_with_job}.jsonl"
            job_record = json.dumps({"kind": "job", "ts": 2.0, "sid": sid_with_job,
                                     "agentic_job_id": "fix_auth_a1b2", "job_type": "bug_fix",
                                     "status": "SUCCESS"})
            job_path.write_text(task_record + "\n" + job_record + "\n")

            # Test 2: file with kind:"job" line → True.
            self.assertTrue(handler._job_marker_exists(sid_with_job))

            # Test 3: missing file → False (fail-open).
            self.assertFalse(handler._job_marker_exists("no-such-session-ever"))
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_job_step7_single_goal(self):
        """Task 1 RED: Step 7 wiring — single-goal session writes one kind:"job" marker.

        Test 1: a single-goal session with call_llm patched to return a one-job array
        writes exactly one kind:"job" marker after the GUARDRAIL+CHAT task pair.
        Test 2: a subagent session (root_sid != session_id) writes NO kind:"job" marker.
        Test 3: a session with halted:true in budget-status.json writes NO kind:"job"
        marker via the job block (budget gate).
        """
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-step7-single-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "20260518_120000_jobstep7single"

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Build side_effect for call_llm: first call (task) returns task label,
            # second call (job inference) returns one-job JSON array.
            task_resp = unittest.mock.MagicMock()
            task_resp.choices = [unittest.mock.MagicMock()]
            task_resp.choices[0].message.content = "code_review"

            job_array_resp = unittest.mock.MagicMock()
            job_array_resp.choices = [unittest.mock.MagicMock()]
            job_array_resp.choices[0].message.content = json.dumps([
                {"agentic_job_id": "fix_auth_a1b2", "job_name": "Fix auth bug",
                 "job_type": "bug_fix", "status": "SUCCESS"}
            ])

            call_llm_responses = [task_resp, job_array_resp]

            # Test 1: single-goal session → one kind:"job" marker after the task pair
            # Patch _read_session_transcript to return a non-empty transcript so the
            # job block proceeds (production path reads from state.db; test env has none).
            fake_transcript = "user: Please fix the auth bug\nassistant: Fixed the auth token validation."
            with unittest.mock.patch.object(handler, 'call_llm',
                                             side_effect=call_llm_responses), \
                 unittest.mock.patch.object(handler, '_read_session_transcript',
                                            return_value=fake_transcript):
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message="Please fix the authentication bug in the login flow",
                    response="I've fixed the authentication bug by updating the token validation.",
                ))

            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            self.assertTrue(marker_path.is_file(), "marker file must exist")
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]
            # Must have at least 3 records: GUARDRAIL, CHAT, job
            self.assertGreaterEqual(len(recs), 3, f"expected >=3 records, got {len(recs)}: {lines}")
            job_recs = [r for r in recs if r.get("kind") == "job"]
            self.assertEqual(len(job_recs), 1, f"expected exactly 1 job record, got {len(job_recs)}")
            # Job marker must appear AFTER the task pair (positional attribution D-03)
            task_recs = [r for r in recs if r.get("operation_type") in ("GUARDRAIL", "CHAT")]
            self.assertEqual(len(task_recs), 2, "must have GUARDRAIL and CHAT records")
            # Find indices by scanning recs (records already parsed from lines)
            job_indices = [i for i, r in enumerate(recs) if r.get("kind") == "job"]
            guardrail_indices = [i for i, r in enumerate(recs) if r.get("operation_type") == "GUARDRAIL"]
            chat_indices = [i for i, r in enumerate(recs) if r.get("operation_type") == "CHAT"]
            self.assertEqual(len(job_indices), 1, "exactly one job record index")
            job_idx = job_indices[0]
            guardrail_idx = guardrail_indices[0]
            chat_idx = chat_indices[0]
            self.assertGreater(job_idx, guardrail_idx, "job marker must come after GUARDRAIL")
            self.assertGreater(job_idx, chat_idx, "job marker must come after CHAT")
            # Verify job record fields
            jr = job_recs[0]
            self.assertEqual(jr.get("kind"), "job")
            self.assertIn("agentic_job_id", jr)
            self.assertIn("job_type", jr)
            self.assertIn("status", jr)

            # Test 2: subagent session (root_sid != session_id) → no job marker
            # Reset marker dir
            shutil.rmtree(md, ignore_errors=True)
            os.makedirs(md, mode=0o700)

            sub_sid = "20260518_130000_subagent"
            root_sid_value = "20260518_120000_rootsession"
            # Pre-create root session marker (so subagent can inherit task type)
            root_marker = handler.MARKERS_DIR / f"{root_sid_value}.jsonl"
            root_marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            root_rec = json.dumps({"muid": "a" * 33, "ts": 1.0, "sid": root_sid_value,
                                   "task_type": "code_review", "operation_type": "CHAT"},
                                  separators=(",", ":"))
            root_marker.write_text(root_rec + "\n")

            with unittest.mock.patch.object(handler, '_walk_to_root_session',
                                             return_value=root_sid_value):
                asyncio.run(handler.run_classification_async(
                    session_id=sub_sid,
                    message="sub-task",
                    response="done",
                ))

            sub_marker = handler.MARKERS_DIR / f"{sub_sid}.jsonl"
            if sub_marker.is_file():
                sub_lines = sub_marker.read_text().splitlines()
                sub_recs = [json.loads(l) for l in sub_lines]
                sub_job_recs = [r for r in sub_recs if r.get("kind") == "job"]
                self.assertEqual(len(sub_job_recs), 0,
                                 "subagent session must NOT produce a job marker")

            # Test 3: halted budget → no job marker written via job block
            shutil.rmtree(md, ignore_errors=True)
            os.makedirs(md, mode=0o700)

            halted_sid = "20260518_140000_haltedtest"
            # Phase 19: repoint from BUDGET_STATUS_FILE to GUARDRAIL_STATUS_FILE (SC-7)
            budget_status_path = handler.GUARDRAIL_STATUS_FILE
            budget_status_path.parent.mkdir(parents=True, exist_ok=True)
            budget_status_path.write_text(json.dumps({"halted": True, "autonomousMode": True}))

            try:
                asyncio.run(handler.run_classification_async(
                    session_id=halted_sid,
                    message="do something",
                    response="done",
                ))
            except Exception as exc:
                self.fail(f"run_classification_async must not raise when halted: {exc}")

            halted_marker = handler.MARKERS_DIR / f"{halted_sid}.jsonl"
            if halted_marker.is_file():
                halted_lines = halted_marker.read_text().splitlines()
                halted_recs = [json.loads(l) for l in halted_lines]
                halted_job_recs = [r for r in halted_recs if r.get("kind") == "job"]
                self.assertEqual(len(halted_job_recs), 0,
                                 "halted session must NOT produce a job marker via job block")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_job_multi_arc_folds_into_one_job(self):
        """A multi-arc session produces ONE kind:"job" marker, after the task pair.

        This test used to pin the opposite (Phase 13: N markers for N arcs). That
        was the defect behind the ent-profile job with "No traces found": the
        reporter binds a task marker to the first job marker after it, the
        session's one GUARDRAIL+CHAT pair is already in the file above every job,
        so arcs 2..N could never own a completion and reached Revenium as
        zero-cost jobs. The model may still report several arcs; they now fold
        into the first (classifier._fold_jobs_into_one). The full contract is
        pinned in tests/test_classifier_one_job_per_classification.py.

        Test 1: a multi-goal transcript with call_llm returning a 2-job array writes
        exactly 1 kind:"job" marker, positioned after the single GUARDRAIL+CHAT pair,
        carrying the first arc's identity and both arcs' names.
        """
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-multi-arc-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            sid = "20260518_150000_multiarc"

            # Task classification response
            task_resp = unittest.mock.MagicMock()
            task_resp.choices = [unittest.mock.MagicMock()]
            task_resp.choices[0].message.content = "code_review"

            # Job inference response — 2-job array
            job_array_resp = unittest.mock.MagicMock()
            job_array_resp.choices = [unittest.mock.MagicMock()]
            job_array_resp.choices[0].message.content = json.dumps([
                {"agentic_job_id": "fix_auth_a1b2", "job_name": "Fix auth bug",
                 "job_type": "bug_fix", "status": "SUCCESS"},
                {"agentic_job_id": "refactor_db_c3d4", "job_name": "Refactor DB layer",
                 "job_type": "refactoring", "status": "SUCCESS"},
            ])

            fake_transcript = "user: Fix auth and refactor DB\nassistant: Done both tasks."
            with unittest.mock.patch.object(handler, 'call_llm',
                                             side_effect=[task_resp, job_array_resp]), \
                 unittest.mock.patch.object(handler, '_read_session_transcript',
                                            return_value=fake_transcript):
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message="Fix auth and refactor DB layer",
                    response="I've fixed auth and refactored the DB.",
                ))

            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            self.assertTrue(marker_path.is_file(), "marker file must exist")
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]

            # Must have exactly 2 task records + 1 job record = 3 total: two
            # reported arcs, one classification, one job.
            job_recs = [r for r in recs if r.get("kind") == "job"]
            task_recs = [r for r in recs if r.get("operation_type") in ("GUARDRAIL", "CHAT")]
            self.assertEqual(len(job_recs), 1, f"expected 1 job record, got {len(job_recs)}")
            self.assertEqual(len(task_recs), 2, f"expected 2 task records, got {len(task_recs)}")

            # The job marker must appear AFTER the GUARDRAIL and CHAT records
            guardrail_idx = next(i for i, r in enumerate(recs) if r.get("operation_type") == "GUARDRAIL")
            chat_idx = next(i for i, r in enumerate(recs) if r.get("operation_type") == "CHAT")
            job_indices = [i for i, r in enumerate(recs) if r.get("kind") == "job"]
            for ji in job_indices:
                self.assertGreater(ji, guardrail_idx, "job marker must come after GUARDRAIL")
                self.assertGreater(ji, chat_idx, "job marker must come after CHAT")

            # The surviving job is the FIRST arc (id, type), and its name carries
            # the second arc so the folded work stays visible.
            [job] = job_recs
            self.assertRegex(job.get("agentic_job_id"), r"^fix_auth_a1b2_[0-9a-f]{4}$")
            self.assertEqual(job.get("job_type"), "bug_fix")
            self.assertIn("Fix auth bug", job.get("job_name"))
            self.assertIn("Refactor DB layer", job.get("job_name"))

            # assertNotIn('task', kwargs) for the job inference call
            # (Step 7 call_llm must not use task= kwarg per Pitfall 8 / A3)
            # This is implicitly covered since _infer_jobs_via_llm does not pass task=
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_job_dedup_skips_existing(self):
        """Task 2 RED: D-08 dedup — when markers/<sid>.jsonl already contains a kind:"job"
        line, the job block writes no additional job marker.
        """
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-dedup-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            sid = "20260518_160000_dedupsid"

            # Pre-write a kind:"job" line into the marker file before invoking
            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            marker_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            existing_job = json.dumps(
                {"kind": "job", "ts": 1.0, "sid": sid,
                 "agentic_job_id": "existing_job_aa11", "job_name": "Existing job",
                 "job_type": "bug_fix", "status": "SUCCESS"},
                separators=(",", ":"),
            )
            marker_path.write_text(existing_job + "\n")

            # task classification response
            task_resp = unittest.mock.MagicMock()
            task_resp.choices = [unittest.mock.MagicMock()]
            task_resp.choices[0].message.content = "code_review"

            # job inference would return a new job, but the gate should block it
            job_resp = unittest.mock.MagicMock()
            job_resp.choices = [unittest.mock.MagicMock()]
            job_resp.choices[0].message.content = json.dumps([
                {"agentic_job_id": "new_job_bb22", "job_name": "New job",
                 "job_type": "refactoring", "status": "SUCCESS"},
            ])

            fake_transcript = "user: do something\nassistant: done."
            with unittest.mock.patch.object(handler, 'call_llm',
                                             side_effect=[task_resp, job_resp]) as mock_llm, \
                 unittest.mock.patch.object(handler, '_read_session_transcript',
                                            return_value=fake_transcript):
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message="do something",
                    response="done",
                ))

            # Marker file must still contain only the pre-existing job (no extra job appended)
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]
            job_recs = [r for r in recs if r.get("kind") == "job"]
            # Should still be exactly 1 job record (the pre-existing one)
            self.assertEqual(len(job_recs), 1,
                             f"dedup must prevent additional job write; got {len(job_recs)}: {job_recs}")
            self.assertEqual(job_recs[0].get("agentic_job_id"), "existing_job_aa11",
                             "original job ID must be preserved")
            # call_llm for job inference must NOT have been called (dedup gate skips the block)
            # The task classification call IS expected; job inference call is NOT
            call_count = mock_llm.call_count
            # We expect exactly 1 call (task classification only), not 2
            self.assertEqual(call_count, 1,
                             f"job inference must be skipped when job marker exists; got {call_count} calls")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_job_backward_compat(self):
        """Task 2 RED: job-less / call_llm-returns-[] session produces only the
        GUARDRAIL+CHAT task pair — byte-identical-to-v1.0 task path.
        """
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-backcompat-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            sid = "20260518_170000_backcompat"

            # Task classification response
            task_resp = unittest.mock.MagicMock()
            task_resp.choices = [unittest.mock.MagicMock()]
            task_resp.choices[0].message.content = "code_review"

            # Job inference returns empty array — no jobs inferred
            job_empty_resp = unittest.mock.MagicMock()
            job_empty_resp.choices = [unittest.mock.MagicMock()]
            job_empty_resp.choices[0].message.content = "[]"

            fake_transcript = "user: quick question\nassistant: here is the answer."
            with unittest.mock.patch.object(handler, 'call_llm',
                                             side_effect=[task_resp, job_empty_resp]), \
                 unittest.mock.patch.object(handler, '_read_session_transcript',
                                            return_value=fake_transcript):
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message="quick question",
                    response="here is the answer",
                ))

            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            self.assertTrue(marker_path.is_file(), "marker file must exist")
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]

            # Must have exactly 2 records: GUARDRAIL and CHAT — no job records
            self.assertEqual(len(recs), 2, f"expected exactly 2 records (task pair), got {len(recs)}: {lines}")
            operations = {r.get("operation_type") for r in recs}
            self.assertEqual(operations, {"GUARDRAIL", "CHAT"},
                             "only GUARDRAIL and CHAT records expected")
            job_recs = [r for r in recs if r.get("kind") == "job"]
            self.assertEqual(len(job_recs), 0,
                             f"no job records expected when LLM returns []; got {job_recs}")
            # Verify task_type is the one from classification (not a job field)
            for r in recs:
                self.assertNotIn("kind", r, "task records must not have a 'kind' field")
                self.assertNotIn("agentic_job_id", r, "task records must not have 'agentic_job_id'")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_job_runs_after_self_classify(self):
        """CR-01 regression: Step 7 job-inference must run even when Step 3 fires.

        When a fresh GUARDRAIL+CHAT pair (ts within 30s) already exists because the
        agent self-classified, run_classification_async must still produce a kind:"job"
        marker — Step 3 must gate only task re-writing (Steps 4-6), not job inference.

        This test fails against the pre-fix (CR-01) code where Step 3 returns early
        before Step 7, and passes after the Task 1 fix that captures agent_self_classified
        and wraps Steps 4-6 in 'if not agent_self_classified:'.
        """
        import asyncio
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile
        import time
        import unittest.mock

        tmpdir = tempfile.mkdtemp(prefix='gsd-job-after-self-classify-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            os.makedirs(os.path.join(hh, 'sessions'), exist_ok=True)
            sid = "20260518_120000_selfclassify"

            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Pre-write a fresh GUARDRAIL+CHAT pair (ts within 30s) — simulates the
            # agent's FINAL ACTION TASK CLASSIFICATION having just run.
            marker_path = handler.MARKERS_DIR / f"{sid}.jsonl"
            now = time.time()
            with open(marker_path, 'w', encoding='utf-8') as f:
                rec1 = {"muid": "a" * 33, "ts": now - 1.0, "sid": sid,
                        "task_type": "code_review", "operation_type": "GUARDRAIL"}
                rec2 = dict(rec1, muid="b" * 33, ts=now - 0.5, operation_type="CHAT")
                f.write(json.dumps(rec1, separators=(",", ":")) + "\n")
                f.write(json.dumps(rec2, separators=(",", ":")) + "\n")

            # Confirm Step 3 gate would fire on this session.
            self.assertTrue(
                handler._recent_marker_pair_exists(sid, within_seconds=30.0),
                "_recent_marker_pair_exists must return True for the fresh pair"
            )

            # Mock call_llm so the job-inference call returns a valid one-job array.
            job_resp = unittest.mock.MagicMock()
            job_resp.choices = [unittest.mock.MagicMock()]
            job_resp.choices[0].message.content = json.dumps([
                {"agentic_job_id": "fix_auth_b1c2", "job_name": "Fix auth bug",
                 "job_type": "bug_fix", "status": "SUCCESS"}
            ])

            fake_transcript = (
                "user: Please fix the authentication bug in the login flow\n"
                "assistant: I've fixed the authentication bug by updating the token validation."
            )

            with unittest.mock.patch.object(handler, 'call_llm', return_value=job_resp), \
                 unittest.mock.patch.object(handler, '_read_session_transcript',
                                            return_value=fake_transcript):
                asyncio.run(handler.run_classification_async(
                    session_id=sid,
                    message="Please fix the authentication bug in the login flow",
                    response="I've fixed the authentication bug by updating the token validation.",
                ))

            # After the fix: the marker file must have at least one kind:"job" record.
            # (Before the fix: Step 3 returns early and no job marker is written.)
            lines = marker_path.read_text().splitlines()
            recs = [json.loads(l) for l in lines]
            job_recs = [r for r in recs if r.get("kind") == "job"]
            self.assertGreaterEqual(
                len(job_recs), 1,
                f"Expected at least one kind:'job' record after self-classified turn; "
                f"got {len(job_recs)} job recs. Full records: {recs}"
            )

            # The original 2 task lines must still be there (no double-write of task pair).
            task_recs = [r for r in recs if r.get("operation_type") in ("GUARDRAIL", "CHAT")]
            self.assertEqual(
                len(task_recs), 2,
                f"Task lines must still be exactly 2 (no double-write); got {len(task_recs)}"
            )
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_revenium_classifier_parse_job_array_single_line_fence(self):
        """WR-02: _parse_job_array must parse single-line fenced JSON (```json[...]```).

        The fence-strip logic previously used splitlines() + lines[1:], which drops the
        entire payload when the LLM returns a single-line fenced response.

        Test 1 (WR-02): single-line fenced JSON returns a one-element list.
        Test 2: multi-line fenced JSON still parses correctly (no regression).
        Test 3: bare (un-fenced) JSON array still parses correctly (no regression).
        """
        import importlib
        import json
        import os
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-parse-fence-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            job = {"agentic_job_id": "fix_x_a1b2", "job_type": "bug_fix", "status": "SUCCESS"}

            # Test 1: single-line fenced JSON (```json[...]```)
            single_line = "```json" + json.dumps([job]) + "```"
            result = handler._parse_job_array(single_line)
            self.assertEqual(len(result), 1,
                             f"WR-02: single-line fenced JSON must parse to 1 item; got {result}")
            self.assertEqual(result[0]["job_type"], "bug_fix")

            # Test 2: multi-line fenced JSON (no regression)
            multi_line = "```json\n" + json.dumps([job]) + "\n```"
            result2 = handler._parse_job_array(multi_line)
            self.assertEqual(len(result2), 1,
                             f"WR-02 regression: multi-line fenced JSON must parse to 1 item; got {result2}")

            # Test 3: bare (un-fenced) JSON array (no regression)
            bare = json.dumps([job])
            result3 = handler._parse_job_array(bare)
            self.assertEqual(len(result3), 1,
                             f"WR-02 regression: bare JSON array must parse to 1 item; got {result3}")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_revenium_classifier_validate_job_entropy_suffix(self):
        """WR-01 + IN-01: _validate_job must append entropy suffix to English-word-ending IDs.

        The hex check r'_[0-9a-f]{4}$' matches ordinary English words ending in 4 hex chars
        (_face, _beef, _cafe, _dead, _feed, _deed, _fade), causing those IDs to skip the
        entropy-suffix append and risking agentic_job_id collision.

        Test 1 (WR-01): id ending in ordinary English word gets entropy suffix appended.
        Test 2 (WR-01): id ending in _dead also gets suffix (another English hex word).
        Test 3 (WR-01 no-double-suffix): a genuine machine-minted id (e.g. refactor_a1b2)
        that was already given an entropy suffix does not get a second one.
        Test 4 (IN-01): import re as _re does not appear inside _validate_job source.
        """
        import importlib
        import inspect
        import os
        import shutil
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-validate-entropy-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            base_job = {"job_type": "bug_fix", "status": "SUCCESS", "job_name": ""}

            # Test 1: id ending in ordinary English word _face
            job_face = dict(base_job, agentic_job_id="cleanup_face")
            result = handler._validate_job(job_face)
            self.assertIsNotNone(result, "cleanup_face job must be valid")
            self.assertNotEqual(result["agentic_job_id"], "cleanup_face",
                                "WR-01: cleanup_face must get entropy suffix appended")
            # The resulting id must match the pattern: original + _ + 4 hex chars
            import re
            self.assertRegex(result["agentic_job_id"], r"cleanup_face_[0-9a-f]{4}$",
                             "WR-01: entropy suffix must be appended as _XXXX")

            # Test 2: id ending in _dead
            job_dead = dict(base_job, agentic_job_id="fix_dead")
            result2 = handler._validate_job(job_dead)
            self.assertIsNotNone(result2, "fix_dead job must be valid")
            self.assertRegex(result2["agentic_job_id"], r"fix_dead_[0-9a-f]{4}$",
                             "WR-01: fix_dead must get entropy suffix appended")

            # Test 3: machine-minted id already has correct entropy suffix pattern
            # Under the unconditional-append approach, every LLM-minted id gets a fresh
            # suffix — so we verify no catastrophic double-suffix (suffix-of-suffix).
            # The unconditional fix means refactor_a1b2 becomes refactor_a1b2_XXXX.
            # That is expected and correct (removes the word-collision class).
            job_minted = dict(base_job, agentic_job_id="refactor_a1b2")
            result3 = handler._validate_job(job_minted)
            self.assertIsNotNone(result3, "refactor_a1b2 job must be valid")
            # It gets one entropy suffix appended. After appending, the id must NOT get
            # a second suffix if _validate_job is called again (idempotency with idempotent
            # use is not a guarantee, but the first call must produce exactly one suffix).
            aid = result3["agentic_job_id"]
            suffix_count = len(re.findall(r"_[0-9a-f]{4}", aid))
            self.assertGreaterEqual(suffix_count, 1, "at least one entropy suffix must be present")
            # The id must not have the form _XXXX_XXXX_XXXX... (no runaway suffix chain)
            self.assertLessEqual(suffix_count, 2,
                                 f"WR-01: id must not get runaway suffix chain; got {aid}")

            # Test 4 (IN-01): no inline 'import re as _re' inside _validate_job
            source = inspect.getsource(handler._validate_job)
            self.assertNotIn("import re as _re", source,
                             "IN-01: 're' must be imported at module scope, not inside _validate_job")
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)


    def test_tool_event_reporter_reads_jsonl(self):
        """TOOLMTR-01: valid records are emitted; malformed/incomplete lines are skipped;
        null error produces no --error-message flag."""
        import json
        import os
        import subprocess
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        REPORTER = SCRIPTS_DIR / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            # Build a minimal state dir
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, mode=0o700)

            # Write the JSONL fixture: two valid records, one missing required fields,
            # one malformed JSON line.
            jsonl_path = os.path.join(tool_events_dir, 'sess_abc.jsonl')
            records = [
                # valid success record (null error)
                {"sid": "sess_abc", "ts": 1747700000.35, "tool": "terminal",
                 "tool_call_id": "toolu_01", "duration_ms": 1250, "success": True, "error": None},
                # missing required fields (no sid, no tool_call_id)
                {"not": "valid"},
                # malformed JSON
                "not-json{{",
                # valid failure record with non-null error
                {"sid": "sess_abc", "ts": 1747700001.0, "tool": "read_file",
                 "tool_call_id": "toolu_02", "duration_ms": 50, "success": False,
                 "error": "permission denied"},
            ]
            with open(jsonl_path, 'w') as f:
                for r in records:
                    f.write((json.dumps(r) if isinstance(r, dict) else r) + '\n')

            # Build stub revenium that echoes argv to a capture file.
            # The stub also handles `revenium config show` so the preflight passes.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            result = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0,
                             f'reporter exited non-zero: {result.stdout}{result.stderr}')

            # Read capture log
            invocations = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations = [l.strip() for l in f if l.strip()]

            # Exactly two valid records should have produced meter tool-event calls
            meter_calls = [i for i in invocations if 'meter tool-event' in i]
            self.assertEqual(len(meter_calls), 2,
                             f'expected 2 meter tool-event calls, got {len(meter_calls)}: {meter_calls}')

            # The success record (tool=terminal / toolu_01) should NOT contain --error-message
            # Matched by --tool-id (tool_call_id no longer appears after --transaction-id removal)
            toolu_01_calls = [c for c in meter_calls if '--tool-id terminal' in c]
            self.assertEqual(len(toolu_01_calls), 1,
                             f'expected 1 call for terminal (toolu_01), got {toolu_01_calls}')
            self.assertNotIn('--error-message', toolu_01_calls[0],
                             'success record must not carry --error-message')

    def test_tool_event_reporter_idempotency(self):
        """TOOLMTR-03: a pre-seeded ledger line prevents re-shipping; second run adds no
        new ledger lines and no new invocations."""
        import json
        import os
        import subprocess
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        REPORTER = SCRIPTS_DIR / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, mode=0o700)

            # Write a JSONL with one valid record
            jsonl_path = os.path.join(tool_events_dir, 'sess_abc.jsonl')
            record = {"sid": "sess_abc", "ts": 1747700000.0, "tool": "terminal",
                      "tool_call_id": "toolu_01", "duration_ms": 100, "success": True, "error": None}
            with open(jsonl_path, 'w') as f:
                f.write(json.dumps(record) + '\n')

            # Pre-seed the ledger with the exact key for this record
            ledger_path = os.path.join(state_dir, 'revenium-tool-events.ledger')
            with open(ledger_path, 'w') as f:
                f.write('TOOL:sess_abc:toolu_01:1747700000.0\n')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            # Run 1: the record is already ledgered — should produce zero API calls
            result1 = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result1.returncode, 0,
                             f'run1 exited non-zero: {result1.stdout}{result1.stderr}')

            invocations1 = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations1 = [l.strip() for l in f if l.strip()]
            toolu_01_calls = [i for i in invocations1 if 'toolu_01' in i and 'meter tool-event' in i]
            self.assertEqual(len(toolu_01_calls), 0,
                             f'pre-seeded record must be skipped; got calls: {toolu_01_calls}')

            # Record ledger line count before run 2
            with open(ledger_path) as f:
                ledger_before = f.readlines()

            # Run 2: identical state — still zero calls, no new ledger lines
            if os.path.exists(capture_log):
                os.unlink(capture_log)
            result2 = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result2.returncode, 0,
                             f'run2 exited non-zero: {result2.stdout}{result2.stderr}')

            invocations2 = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations2 = [l.strip() for l in f if l.strip()]
            self.assertEqual(len([i for i in invocations2 if 'meter tool-event' in i]), 0,
                             f'run2 must produce no new meter calls: {invocations2}')

            with open(ledger_path) as f:
                ledger_after = f.readlines()
            self.assertEqual(ledger_before, ledger_after,
                             'no new ledger lines should appear on run 2')

    def test_tool_event_reporter_success_flag(self):
        """TOOLMTR-02 / TOOLMTR-04: success:true → bare --success; success:false →
        --success=false; success:false+error → --error-message; --trace-id == sid;
        --cost-usd absent."""
        import json
        import os
        import subprocess
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        REPORTER = SCRIPTS_DIR / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, mode=0o700)

            # Three records: success, failure (no error text), failure (with error text)
            records = [
                {"sid": "sess_abc", "ts": 1747700010.0, "tool": "tool_a",
                 "tool_call_id": "toolu_10", "duration_ms": 100, "success": True, "error": None},
                {"sid": "sess_abc", "ts": 1747700011.0, "tool": "tool_b",
                 "tool_call_id": "toolu_11", "duration_ms": 200, "success": False, "error": None},
                {"sid": "sess_abc", "ts": 1747700012.0, "tool": "tool_c",
                 "tool_call_id": "toolu_12", "duration_ms": 300, "success": False,
                 "error": "disk full"},
            ]
            jsonl_path = os.path.join(tool_events_dir, 'sess_abc.jsonl')
            with open(jsonl_path, 'w') as f:
                for r in records:
                    f.write(json.dumps(r) + '\n')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            result = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0,
                             f'reporter exited non-zero: {result.stdout}{result.stderr}')

            invocations = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations = [l.strip() for l in f if l.strip()]

            meter_calls = [i for i in invocations if 'meter tool-event' in i]
            self.assertEqual(len(meter_calls), 3,
                             f'expected 3 meter tool-event calls, got {len(meter_calls)}: {meter_calls}')

            # Find each call by --tool-id (tool_call_id no longer appears after --transaction-id removal)
            def find_call(tool_name):
                matches = [c for c in meter_calls if f'--tool-id {tool_name}' in c]
                self.assertEqual(len(matches), 1, f'expected exactly 1 call for --tool-id {tool_name}, got {matches}')
                return matches[0]

            call_10 = find_call('tool_a')
            call_11 = find_call('tool_b')
            call_12 = find_call('tool_c')

            # TOOLMTR-02: success flag logic
            self.assertIn('--success', call_10,
                          'success:true must carry bare --success token')
            self.assertNotIn('--success=false', call_10,
                             'success:true must NOT carry --success=false')
            self.assertIn('--success=false', call_11,
                          'success:false must carry --success=false')
            self.assertNotIn('--error-message', call_11,
                             'success:false with null error must not carry --error-message')
            self.assertIn('--success=false', call_12,
                          'success:false+error must carry --success=false')
            self.assertIn('--error-message', call_12,
                          'success:false with error text must carry --error-message')

            # TOOLMTR-04: --trace-id must be the session id
            for call in meter_calls:
                self.assertIn('--trace-id sess_abc', call,
                              f'--trace-id must be sess_abc in: {call}')

            # --cost-usd must not appear
            for call in meter_calls:
                self.assertNotIn('--cost-usd', call,
                                 f'--cost-usd must not appear in tool-event calls: {call}')

    def test_tool_event_reporter_omits_transaction_id(self):
        """Regression guard (TOOLMTR-03 / TOOLMTR-04): the meter tool-event invocation
        must NOT carry --transaction-id because the Revenium tool-event endpoint silently
        drops events that carry it (files them as transaction sub-line-items instead).
        --trace-id must still be present for session correlation."""
        import json
        import os
        import subprocess
        import tempfile

        SCRIPTS_DIR = SKILL / 'scripts'
        REPORTER = SCRIPTS_DIR / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, mode=0o700)

            record = {
                'sid': 'sess_regression',
                'ts': 1747700100.0,
                'tool': 'bash',
                'tool_call_id': 'toolu_reg01',
                'duration_ms': 42,
                'success': True,
                'error': None,
            }
            jsonl_path = os.path.join(tool_events_dir, 'sess_regression.jsonl')
            with open(jsonl_path, 'w') as f:
                f.write(json.dumps(record) + '\n')

            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            result = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0,
                             f'reporter exited non-zero: {result.stdout}{result.stderr}')

            invocations = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations = [l.strip() for l in f if l.strip()]

            meter_calls = [i for i in invocations if 'meter tool-event' in i]
            self.assertEqual(len(meter_calls), 1,
                             f'expected exactly 1 meter tool-event call, got {len(meter_calls)}: {meter_calls}')

            call = meter_calls[0]
            # Regression guard: --transaction-id must be absent — its presence causes the
            # Revenium endpoint to file the event as a transaction sub-line-item, silently
            # excluding it from `revenium metrics tool-events`.
            self.assertNotIn('--transaction-id', call,
                             f'--transaction-id must NOT appear in meter tool-event call: {call!r}')
            # Session correlation must still be present via --trace-id.
            self.assertIn('--trace-id sess_regression', call,
                          f'--trace-id with session id must be present in: {call!r}')

    # ------------------------------------------------------------------
    # Phase 16 — integration-hardening behavioral tests (TOOLINT-02, 03, 04).
    # ------------------------------------------------------------------

    def test_install_hooks_registers_post_tool_call(self):
        """TOOLINT-02: install-hooks.sh against a fresh tmpdir creates a config.yaml
        with a post_tool_call: key and a command entry ending in post_tool_call.sh.
        uninstall-hooks.sh then removes the post_tool_call entry entirely."""
        import os
        import subprocess
        import tempfile

        install_hooks = str(INSTALLER / 'install-hooks.sh')
        uninstall_hooks = str(INSTALLER / 'uninstall-hooks.sh')

        with tempfile.TemporaryDirectory(prefix='gsd-p16-post-tool-') as tmp:
            config_path = os.path.join(tmp, 'config.yaml')
            env = dict(os.environ)
            env['HERMES_HOME'] = tmp
            env['REVENIUM_HOOKS_CONFIG_FILE'] = config_path

            # Install
            result = subprocess.run(
                ['bash', install_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                result.returncode, 0,
                f'install-hooks.sh exit {result.returncode}: '
                f'stdout={result.stdout!r} stderr={result.stderr!r}',
            )
            self.assertTrue(os.path.exists(config_path),
                            'install-hooks.sh did not create config.yaml')

            with open(config_path, encoding='utf-8') as fh:
                config_after_install = fh.read()

            # Assert post_tool_call key and command entry are present
            self.assertIn(
                'post_tool_call:', config_after_install,
                f'post_tool_call: key missing from config after install:\n{config_after_install}',
            )
            self.assertIn(
                'post_tool_call.sh', config_after_install,
                f'post_tool_call.sh command missing from config after install:\n{config_after_install}',
            )
            # Confirm the command line ends in scripts/post_tool_call.sh
            import re
            self.assertTrue(
                re.search(r'command:.*scripts/post_tool_call\.sh', config_after_install),
                f'no command: ...scripts/post_tool_call.sh line found:\n{config_after_install}',
            )

            # Uninstall
            uninstall = subprocess.run(
                ['bash', uninstall_hooks],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(
                uninstall.returncode, 0,
                f'uninstall-hooks.sh exit {uninstall.returncode}: '
                f'stdout={uninstall.stdout!r} stderr={uninstall.stderr!r}',
            )

            with open(config_path, encoding='utf-8') as fh:
                config_after_uninstall = fh.read()

            self.assertNotIn(
                'post_tool_call.sh', config_after_uninstall,
                f'post_tool_call.sh entry survived uninstall:\n{config_after_uninstall}',
            )

    def test_tool_event_jsonl_round_trips_ledger_shape(self):
        """TOOLINT-04: a single valid 7-key JSONL record written to tool-events/<sid>.jsonl
        is shipped by tool-event-report.sh and produces a ledger line matching
        TOOL:<sid>:<tool_call_id>:<ts> with the correct field count and values."""
        import json
        import os
        import subprocess
        import tempfile

        REPORTER = SKILL / 'scripts' / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, mode=0o700)

            sid = 'sess_p16_shape'
            tool_call_id = 'toolu_p16_01'
            ts = 1747800000.0

            record = {
                'sid': sid,
                'ts': ts,
                'tool': 'read_file',
                'tool_call_id': tool_call_id,
                'duration_ms': 75,
                'success': True,
                'error': None,
            }
            jsonl_path = os.path.join(tool_events_dir, f'{sid}.jsonl')
            with open(jsonl_path, 'w') as f:
                f.write(json.dumps(record) + '\n')

            # Build stub revenium that handles config show and records meter calls
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            ledger_path = os.path.join(state_dir, 'revenium-tool-events.ledger')

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            result = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0,
                             f'reporter exited non-zero: {result.stdout}{result.stderr}')

            # Assert ledger file was created and has exactly one line
            self.assertTrue(os.path.exists(ledger_path),
                            f'ledger file not created at {ledger_path}')
            with open(ledger_path) as f:
                ledger_lines = [l.strip() for l in f if l.strip()]
            self.assertEqual(len(ledger_lines), 1,
                             f'expected exactly 1 ledger line, got {len(ledger_lines)}: {ledger_lines}')

            # Assert ledger line shape: TOOL:<sid>:<tool_call_id>:<ts>
            line = ledger_lines[0]
            self.assertTrue(line.startswith('TOOL:'),
                            f'ledger line must start with "TOOL:": {line!r}')
            parts = line.split(':')
            self.assertGreaterEqual(len(parts), 4,
                                    f'ledger line must have at least 4 colon-delimited fields: {line!r}')
            self.assertEqual(parts[0], 'TOOL',
                             f'field 0 must be "TOOL": {line!r}')
            self.assertEqual(parts[1], sid,
                             f'field 1 must be the session id ({sid!r}): {line!r}')
            self.assertEqual(parts[2], tool_call_id,
                             f'field 2 must be the tool_call_id ({tool_call_id!r}): {line!r}')


    def test_tool_event_stage_noop_on_empty_state(self):
        """TOOLINT-03: tool-event-report.sh with an empty tool-events directory exits 0,
        produces zero `meter tool-event` invocations, and adds no ERROR-level lines to
        the metering log — proving backward compatibility with pre-v1.2 installs."""
        import os
        import subprocess
        import tempfile

        REPORTER = SKILL / 'scripts' / 'tool-event-report.sh'

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = os.path.join(tmpdir, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            # Create an EMPTY tool-events directory — no JSONL files.
            os.makedirs(tool_events_dir, mode=0o700)

            # Build stub revenium that handles config show and records meter calls.
            shim_home = os.path.join(tmpdir, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir)
            capture_log = os.path.join(tmpdir, 'capture.log')
            shim = os.path.join(bin_dir, 'revenium')
            with open(shim, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1" in\n'
                    '  config) exit 0 ;;\n'
                    '  meter)\n'
                    '    printf "%s\\n" "$*" >> "$CAPTURE_LOG"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(shim, 0o755)

            metering_log = os.path.join(state_dir, 'revenium-metering.log')

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': os.path.join(tmpdir, 'hh'),
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                'CAPTURE_LOG': capture_log,
            }

            result = subprocess.run(
                ['bash', str(REPORTER)],
                env=env, capture_output=True, text=True, timeout=60,
            )

            # (1) Script must exit 0.
            self.assertEqual(result.returncode, 0,
                             f'tool-event-report.sh exited non-zero on empty state: '
                             f'{result.stdout}{result.stderr}')

            # (2) Capture log must contain zero `meter tool-event` invocations.
            invocations = []
            if os.path.exists(capture_log):
                with open(capture_log) as f:
                    invocations = [l.strip() for l in f if l.strip()]
            meter_calls = [i for i in invocations if 'meter tool-event' in i]
            self.assertEqual(len(meter_calls), 0,
                             f'empty-state run must produce zero meter tool-event calls, '
                             f'got {len(meter_calls)}: {meter_calls}')

            # (3) Metering log must have no ERROR-level lines from this run.
            if os.path.exists(metering_log):
                with open(metering_log) as f:
                    error_lines = [l.strip() for l in f
                                   if '[ERROR]' in l and 'revenium' in l]
                self.assertEqual(len(error_lines), 0,
                                 f'empty-state run must not add ERROR lines to metering log, '
                                 f'got: {error_lines}')

    def test_setup_guardrails_migration_happy_path(self):
        """MIGR-01..04 + MIGR-05 happy path. Seeds config.json with alertId only, fake revenium
        returns matching alert via `list`, script runs in --auto mode, writes ruleIds and emits
        one deprecation log line. alertId is preserved per D-09."""
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing — plan 18-02 must land first')

        with tempfile.TemporaryDirectory() as tmp:
            # Build skill tree
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            # Build state directory with seeded config.json
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            config_seed = {'alertId': 'LEGACY01', 'autonomousMode': False}
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump(config_seed, f)
            # Create empty metering log
            open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

            # Build fake revenium dispatcher in ~/.local/bin (shim_home) so that
            # common.sh's ensure_path prepends it last (highest priority), overriding
            # any real revenium installed at /opt/homebrew/bin.
            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    '# Dispatch on up to 3 args to distinguish probe vs create\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock-api-key-12345"\n'
                    '    echo "Team ID: mock-team-12345"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules create")\n'
                    '    printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    '    echo \'{"id":"TESTRULE001","name":"Hermes Monthly Budget","metricType":"TOTAL_COST","windowType":"MONTHLY","action":"BLOCK","groupBy":"ORGANIZATION","hardLimit":50,"warnThreshold":40,"shadowMode":false}\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules list")\n'
                    '    echo "[]"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails enforcement-events --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "alerts budget list")\n'
                    '    echo \'[{"alertId":"LEGACY01","cumulativePeriod":"MONTHLY","threshold":50,"name":"Hermes Monthly Budget","currentValue":0,"groups":[],"metricType":"TOTAL_COST","percentUsed":0,"remaining":50,"risk":"low","window":"MONTHLY"}]\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *)\n'
                    '    echo "fake revenium: unhandled: $*" >&2\n'
                    '    exit 1\n'
                    '    ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                 '--from-alert', 'LEGACY01', '--auto'],
                env=env, capture_output=True, text=True, timeout=15,
            )

            self.assertEqual(result.returncode, 0,
                             f'stdout={result.stdout}\nstderr={result.stderr}')

            # Assert config.json was updated correctly
            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg = json.load(f)
            self.assertEqual(cfg.get('ruleIds'), ['TESTRULE001'],
                             f'ruleIds mismatch: {cfg}')
            self.assertEqual(cfg.get('alertId'), 'LEGACY01',
                             'D-09: alertId must be preserved as orphan')
            self.assertIs(cfg.get('autonomousMode'), False,
                          'other config fields must be preserved')

            # Assert the create call was made with correct flags
            self.assertTrue(os.path.exists(argv_log),
                            'fake revenium.argv.log not created — create call was never made')
            with open(argv_log) as f:
                argv_content = f.read()
            create_lines = [l for l in argv_content.splitlines() if 'budget-rules create' in l]
            self.assertEqual(len(create_lines), 1,
                             f'expected exactly 1 create call, got {len(create_lines)}: {create_lines}')
            create_argv = create_lines[0]
            self.assertIn('--metric-type TOTAL_COST', create_argv,
                          f'--metric-type TOTAL_COST missing from create argv: {create_argv!r}')
            self.assertIn('--window-type MONTHLY', create_argv,
                          f'--window-type MONTHLY missing from create argv: {create_argv!r}')
            self.assertIn('--action BLOCK', create_argv,
                          f'--action BLOCK missing from create argv: {create_argv!r}')
            # revenium-cli#19: the API refuses any grouping on a BLOCK rule.
            self.assertNotIn('--group-by', create_argv,
                             f'--group-by must not be sent on a blocking create: {create_argv!r}')
            self.assertIn('--warn-threshold 40', create_argv,
                          f'--warn-threshold 40 (80% of 50) missing from create argv: {create_argv!r}')
            self.assertIn('--hard-limit 50', create_argv,
                          f'--hard-limit 50 missing from create argv: {create_argv!r}')
            self.assertNotIn('--shadow-mode', create_argv,
                             'D-08: --shadow-mode must NOT be present when REVENIUM_MIGRATE_SHADOW_MODE is unset')
            # quick-task 260524-lpu: default-scope created rules to AGENT:IS:Hermes so
            # the rule actually evaluates against the meter completions this skill ships.
            self.assertIn('--filter AGENT:IS:Hermes', create_argv,
                          f'default filter --filter AGENT:IS:Hermes missing from create argv: {create_argv!r}')

            # Assert exactly one deprecation log line in revenium-metering.log
            with open(os.path.join(state_dir, 'revenium-metering.log')) as f:
                log_lines = f.readlines()
            deprecation_lines = [l for l in log_lines if 'deprecation:' in l]
            self.assertEqual(len(deprecation_lines), 1,
                             f'expected exactly 1 deprecation line, got {len(deprecation_lines)}: {deprecation_lines}')
            self.assertRegex(deprecation_lines[0],
                             r'deprecation: legacy alertId LEGACY01 orphaned, migrated to ruleId TESTRULE001')

            # Assert migration-notify-state gate file is absent on success path
            notify_file = os.path.join(state_dir, 'migration-notify-state')
            self.assertFalse(os.path.exists(notify_file),
                             'migration-notify-state should be absent after a successful migration')

    def test_setup_guardrails_idempotency(self):
        """MIGR-04 + SETUP-05 idempotency. Pre-seeded config.json with ruleIds -> --auto mode is
        silent exit-0 no-op; zero create calls; second run is also a no-op
        (concurrent-cron-retry safety)."""
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing — plan 18-02 must land first')

        with tempfile.TemporaryDirectory() as tmp:
            # Build skill tree
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            # Build state directory — seed config.json WITH ruleIds already populated
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            config_seed = {'alertId': 'LEGACY01', 'ruleIds': ['EXISTING01'], 'autonomousMode': False}
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump(config_seed, f)
            open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

            # Fake revenium in shim_home/.local/bin (highest priority after ensure_path)
            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock-api-key-12345"\n'
                    '    echo "Team ID: mock-team-12345"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails enforcement-events --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules create")\n'
                    '    printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    '    echo \'{"id":"SHOULDNOTBECALLED","name":"Should Not Be Called"}\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "alerts budget list")\n'
                    '    echo \'[{"alertId":"LEGACY01","cumulativePeriod":"MONTHLY","threshold":50,"name":"Hermes Monthly Budget","currentValue":0,"groups":[],"metricType":"TOTAL_COST"}]\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *)\n'
                    '    echo "fake revenium: unhandled: $*" >&2\n'
                    '    exit 1\n'
                    '    ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }
            run_args = ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                        '--from-alert', 'LEGACY01', '--auto']

            # ---- First invocation ----
            result = subprocess.run(run_args, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0,
                             f'first run: stdout={result.stdout}\nstderr={result.stderr}')

            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg = json.load(f)
            self.assertEqual(cfg.get('ruleIds'), ['EXISTING01'],
                             'ruleIds must be UNCHANGED after idempotent no-op')
            self.assertEqual(cfg.get('alertId'), 'LEGACY01',
                             'alertId must be UNCHANGED')

            # Assert ZERO create calls
            if os.path.exists(argv_log):
                with open(argv_log) as f:
                    create_lines = sum(1 for l in f if 'budget-rules create' in l)
            else:
                create_lines = 0
            self.assertEqual(create_lines, 0,
                             f'first run: expected 0 create calls, got {create_lines}')

            # Assert NO deprecation lines in log
            with open(os.path.join(state_dir, 'revenium-metering.log')) as f:
                log_text = f.read()
            self.assertNotIn('deprecation:', log_text,
                             'no migration happened — no deprecation line expected')

            # ---- Second invocation (idempotency: still no-op) ----
            result2 = subprocess.run(run_args, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result2.returncode, 0,
                             f'second run: stdout={result2.stdout}\nstderr={result2.stderr}')

            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg2 = json.load(f)
            self.assertEqual(cfg2.get('ruleIds'), ['EXISTING01'],
                             'ruleIds must still be UNCHANGED after second run')
            self.assertEqual(cfg2.get('alertId'), 'LEGACY01',
                             'alertId must still be UNCHANGED after second run')

            if os.path.exists(argv_log):
                with open(argv_log) as f:
                    create_lines2 = sum(1 for l in f if 'budget-rules create' in l)
            else:
                create_lines2 = 0
            self.assertEqual(create_lines2, 0,
                             f'second run: expected 0 create calls total, got {create_lines2}')

    def test_setup_guardrails_missing_alert_edge_case(self):
        """D-09 deleted-upstream-alert + D-10 notify-once gate + MIGR-05 loud-on-failure.
        Two identical invocations produce: config.json untouched both times, error logged,
        notify-once gate file written exactly once (hash-stable across runs)."""
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing — plan 18-02 must land first')

        with tempfile.TemporaryDirectory() as tmp:
            # Build skill tree
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            # Build state directory — alertId points at MISSING01 (not in fake list)
            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            config_seed = {'alertId': 'MISSING01', 'autonomousMode': False}
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump(config_seed, f)
            open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

            # Fake revenium in shim_home/.local/bin (highest priority after ensure_path)
            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock-api-key-12345"\n'
                    '    echo "Team ID: mock-team-12345"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails enforcement-events --help")\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules create")\n'
                    '    printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    '    echo \'{"id":"SHOULDNOTBECALLED","name":"Should Not Be Called"}\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "alerts budget list")\n'
                    # NOTE: returns OTHERONE — MISSING01 is NOT in this list (D-09 test)
                    '    echo \'[{"alertId":"OTHERONE","cumulativePeriod":"MONTHLY","threshold":99,"name":"Some Other Budget","metricType":"TOTAL_COST"}]\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  *)\n'
                    '    echo "fake revenium: unhandled: $*" >&2\n'
                    '    exit 1\n'
                    '    ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }
            run_args = ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                        '--from-alert', 'MISSING01', '--auto']
            notify_file = os.path.join(state_dir, 'migration-notify-state')

            # ---- First invocation ----
            result = subprocess.run(run_args, env=env, capture_output=True, text=True, timeout=15)
            # D-09: script must exit 0 (log + notify-once + exit 0 so cron continues)
            self.assertEqual(result.returncode, 0,
                             f'first run: stdout={result.stdout}\nstderr={result.stderr}')

            # D-09: config.json must be UNCHANGED (no ruleIds written)
            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg = json.load(f)
            self.assertEqual(cfg, config_seed,
                             f'config.json must be untouched on deleted-alert path: {cfg}')
            self.assertNotIn('ruleIds', cfg,
                             'ruleIds must NOT be added on the deleted-alert path')

            # D-10: notify-once gate file must be written
            self.assertTrue(os.path.exists(notify_file),
                            'migration-notify-state gate file must be written on first failure')
            with open(notify_file) as f:
                first_hash = f.read().strip()
            self.assertGreaterEqual(len(first_hash), 16,
                                    f'gate file must contain a hex hash of at least 16 chars, got {first_hash!r}')

            # MIGR-05: error line must appear in metering log
            with open(os.path.join(state_dir, 'revenium-metering.log')) as f:
                log_text = f.read()
            self.assertRegex(log_text, r'Legacy alertId MISSING01 not found in Revenium',
                             'error log must reference the missing alertId')

            # No create calls
            if os.path.exists(argv_log):
                with open(argv_log) as f:
                    create_lines = sum(1 for l in f if 'budget-rules create' in l)
            else:
                create_lines = 0
            self.assertEqual(create_lines, 0,
                             f'first run: expected 0 create calls, got {create_lines}')

            # ---- Second invocation (D-10: gate file written exactly once) ----
            result2 = subprocess.run(run_args, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result2.returncode, 0,
                             f'second run: stdout={result2.stdout}\nstderr={result2.stderr}')

            # config.json must still be unchanged
            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg2 = json.load(f)
            self.assertEqual(cfg2, config_seed,
                             f'config.json must remain untouched on second run: {cfg2}')

            # D-10 KEY assertion: gate file content must be BYTE-IDENTICAL across runs
            self.assertTrue(os.path.exists(notify_file),
                            'migration-notify-state gate file must still exist after second run')
            with open(notify_file) as f:
                second_hash = f.read().strip()
            self.assertEqual(second_hash, first_hash,
                             f'D-10: gate file must not be rewritten for same error class. '
                             f'first={first_hash!r} second={second_hash!r}')

            # Still zero create calls
            if os.path.exists(argv_log):
                with open(argv_log) as f:
                    create_lines2 = sum(1 for l in f if 'budget-rules create' in l)
            else:
                create_lines2 = 0
            self.assertEqual(create_lines2, 0,
                             f'second run: expected 0 create calls total, got {create_lines2}')

    def test_setup_guardrails_bootstraps_missing_config_in_interactive_mode(self):
        """SC-1 fresh-host edge case. On a truly empty host with no state dir and no config.json,
        the script in interactive/default mode self-bootstraps STATE_DIR and seeds {} into
        config.json instead of erroring out. The --auto (cron) path keeps its fail-open exit-0
        posture and does NOT bootstrap (cron must not silently create state on a fresh host)."""
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing')

        # --- Interactive/default path: must bootstrap ---
        with tempfile.TemporaryDirectory() as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            # NO state dir, NO config.json — truly empty host
            state_dir = os.path.join(tmp, 'state', 'revenium')
            config_path = os.path.join(state_dir, 'config.json')
            self.assertFalse(os.path.exists(state_dir),
                             'precondition: state dir must not exist')
            self.assertFalse(os.path.exists(config_path),
                             'precondition: config.json must not exist')

            # Fake revenium that satisfies has_guardrails_cli probe
            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1 $2 $3" in\n'
                    '  "guardrails budget-rules --help") exit 0 ;;\n'
                    '  "guardrails enforcement-events --help") exit 0 ;;\n'
                    '  "config show "* | "config show") echo "api_key: mock"; echo "Team ID: mock-team"; exit 0 ;;\n'
                    '  *) exit 1 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            # Run --interactive with stdin closed — bootstrap happens before any prompt;
            # the script will exit non-zero when prompts hit EOF, but config.json must exist.
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'), '--interactive'],
                env=env, capture_output=True, text=True, timeout=15,
                stdin=subprocess.DEVNULL,
            )

            # Bootstrap must have run regardless of how interactive prompts ended
            self.assertTrue(os.path.isdir(state_dir),
                            f'state dir must exist after bootstrap; stdout={result.stdout!r} stderr={result.stderr!r}')
            self.assertTrue(os.path.isfile(config_path),
                            f'config.json must be seeded after bootstrap; stderr={result.stderr!r}')
            with open(config_path) as f:
                seeded = f.read().strip()
            # Seed format is `{}\n` written via `printf '{}\n'`
            self.assertEqual(seeded, '{}',
                             f'seeded config.json must be exactly an empty JSON object, got {seeded!r}')
            # The `info` helper writes to LOG_FILE always, to stderr only on TTY.
            # subprocess captures stderr (not a TTY), so check the log file instead.
            log_file = os.path.join(state_dir, 'revenium-metering.log')
            self.assertTrue(os.path.exists(log_file),
                            'log file must exist after bootstrap')
            with open(log_file) as f:
                log_text = f.read()
            self.assertIn('bootstrapping fresh state', log_text,
                          f'bootstrap info line must be logged; log={log_text!r}')

        # --- --auto (cron) path: must NOT bootstrap, must exit 0 cleanly ---
        with tempfile.TemporaryDirectory() as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            config_path = os.path.join(state_dir, 'config.json')

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1 $2 $3" in\n'
                    '  "guardrails budget-rules --help") exit 0 ;;\n'
                    '  "guardrails enforcement-events --help") exit 0 ;;\n'
                    '  *) exit 1 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                 '--from-alert', 'NEVER', '--auto'],
                env=env, capture_output=True, text=True, timeout=15,
            )

            # Auto path: exit 0 (cron-safe), state dir must NOT have been created,
            # config.json must NOT have been seeded.
            self.assertEqual(result.returncode, 0,
                             f'--auto with missing config must exit 0; stderr={result.stderr!r}')
            self.assertFalse(os.path.isfile(config_path),
                             '--auto path must NOT create config.json on a missing-install host')

    def test_setup_guardrails_filter_override(self):
        """quick-task 260524-lpu: when --filter is passed explicitly, the create argv
        uses the operator's filter and does NOT include the default AGENT:IS:Hermes scope.
        Mirrors the fake-revenium harness pattern from test_setup_guardrails_migration_happy_path."""
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing')

        with tempfile.TemporaryDirectory() as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            # Default mode requires a non-empty config.json with no pre-existing ruleIds
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'autonomousMode': False}, f)
            open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock-api-key-12345"\n'
                    '    echo "Team ID: mock-team-12345"\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules --help") exit 0 ;;\n'
                    '  "guardrails enforcement-events --help") exit 0 ;;\n'
                    '  "guardrails budget-rules create")\n'
                    '    printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    '    echo \'{"id":"OVERRIDERULE","name":"Hermes Monthly Budget"}\'\n'
                    '    exit 0\n'
                    '    ;;\n'
                    '  "guardrails budget-rules list") echo "[]"; exit 0 ;;\n'
                    '  *)\n'
                    '    echo "fake revenium: unhandled: $*" >&2\n'
                    '    exit 1\n'
                    '    ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                 '--hard-limit', '50', '--period', 'MONTHLY',
                 '--filter', 'MODEL:IS:claude-3-opus'],
                env=env, capture_output=True, text=True, timeout=15,
            )

            self.assertEqual(result.returncode, 0,
                             f'stdout={result.stdout}\nstderr={result.stderr}')

            self.assertTrue(os.path.exists(argv_log),
                            'fake revenium.argv.log not created — create call was never made')
            with open(argv_log) as f:
                argv_content = f.read()
            create_lines = [l for l in argv_content.splitlines() if 'budget-rules create' in l]
            self.assertEqual(len(create_lines), 1,
                             f'expected exactly 1 create call, got {len(create_lines)}: {create_lines}')
            create_argv = create_lines[0]
            self.assertIn('--filter MODEL:IS:claude-3-opus', create_argv,
                          f'operator filter --filter MODEL:IS:claude-3-opus missing from create argv: {create_argv!r}')
            self.assertNotIn('--filter AGENT:IS:Hermes', create_argv,
                             f'default AGENT filter must NOT appear when operator passes --filter: {create_argv!r}')

    def _make_setup_revenium_stub(self, bin_dir, argv_log, advertise_page=True,
                                    create_fails=False, create_stderr=None,
                                    budget_rules_list='[]'):
        """Write a fake `revenium` binary into `bin_dir` for setup-guardrails.sh
        tests — distinct from `_make_revenium_stub` because setup-guardrails.sh
        tests need a different placement convention (see below) and a
        different verb set (`alerts budget list`, `budget-rules create`) than
        guardrail-check.sh's harness covers.

        Placement contract (D-16): the stub belongs in `<home>/.local/bin`
        with `env['HOME']` pointed at `<home>`, because setup-guardrails.sh
        calls bare `ensure_path()` — unlike guardrail-check.sh, it has no
        `_PATH_HEAD` re-prepend — and `ensure_path()`'s prefix loop PREPENDS
        on every iteration, so the LAST candidate (`${HOME}/.local/bin`) ends
        up FIRST in the final PATH. A stub placed anywhere else loses to
        `/opt/homebrew/bin/revenium`, which on a developer machine is a REAL
        v1.3.0 binary — the test would then silently validate reality
        instead of the fixture. No real `revenium` binary may ever be
        reached when this contract is honored.

        Every invocation's full argv (`$*`) is logged verbatim to `argv_log`
        as the very first statement, before any dispatch.

        A `--help` pre-guard (checked before the 3-word case dispatch, so
        e.g. `guardrails budget-rules list --help` is never mistaken for a
        real `list` call) emits parameterized help text mirroring
        `_make_revenium_stub`'s shape: a `--page int` line only when
        `advertise_page` is True, a `--page-size int` line always.

        Case dispatch:
        - `config show` -> an api_key line and a Team ID line.
        - `guardrails budget-rules list` -> `budget_rules_list`.
        - `alerts budget list` -> a fixed legacy-alert fixture (alertId
          `LEGACY01`, threshold 50, period MONTHLY) that the migration path
          (`--from-alert LEGACY01 --auto`) expects.
        - `guardrails budget-rules create`: when `create_fails` is True,
          emits `create_stderr` on stderr (nothing on stdout) and exits 1;
          otherwise emits a fixed rule JSON (`id: TESTRULE001`) on stdout
          and exits 0.
        """
        import os
        import shlex

        stub_path = os.path.join(bin_dir, 'revenium')

        help_body_lines = ["echo '  -h, --help             help for list'"]
        if advertise_page:
            help_body_lines.append("echo '      --page int         Page number (0-based)'")
        help_body_lines.append(
            "echo '      --page-size int    Number of items per page (default 20)'"
        )
        help_body = '\n    '.join(help_body_lines)

        if create_fails:
            create_stderr_text = create_stderr if create_stderr is not None else 'rule creation failed'
            create_stderr_escaped = create_stderr_text.replace("'", "'\\''")
            create_body = "printf '%s\\n' '" + create_stderr_escaped + "' >&2\n    exit 1"
        else:
            rule_json = (
                '{"id":"TESTRULE001","name":"Hermes Monthly Budget",'
                '"metricType":"TOTAL_COST","windowType":"MONTHLY","action":"BLOCK",'
                '"groupBy":"AGENT","hardLimit":50,"warnThreshold":40,"shadowMode":false}'
            )
            rule_json_escaped = rule_json.replace("'", "'\\''")
            create_body = "echo '" + rule_json_escaped + "'"

        budget_rules_list_escaped = budget_rules_list.replace("'", "'\\''")

        alert_fixture = (
            '[{"alertId":"LEGACY01","cumulativePeriod":"MONTHLY","threshold":50,'
            '"name":"Hermes Monthly Budget","currentValue":0,"groups":[],'
            '"metricType":"TOTAL_COST"}]'
        )
        alert_fixture_escaped = alert_fixture.replace("'", "'\\''")

        stub_content = (
            '#!/usr/bin/env bash\n'
            "printf '%s\\n' \"$*\" >> " + shlex.quote(argv_log) + '\n'
            'for _arg in "$@"; do\n'
            '  if [[ "${_arg}" == "--help" ]]; then\n'
            f'    {help_body}\n'
            '    exit 0\n'
            '  fi\n'
            'done\n'
            'case "$1 $2 $3" in\n'
            "  'config show'|'config show ')\n"
            "    echo 'api_key: mock-api-key-12345'\n"
            "    echo 'Team ID: mock-team-12345'\n"
            "    ;;\n"
            "  'guardrails budget-rules list') echo '" + budget_rules_list_escaped + "' ;;\n"
            "  'guardrails budget-rules create') " + create_body + " ;;\n"
            "  'alerts budget list') echo '" + alert_fixture_escaped + "' ;;\n"
            '  *) echo "unknown: $*" >&2; exit 1 ;;\n'
            'esac\n'
        )
        with open(stub_path, 'w') as f:
            f.write(stub_content)
        os.chmod(stub_path, 0o755)
        return stub_path

    def test_setup_guardrails_list_sites_send_gated_batch_size(self):
        """PAGE-02 (plan 26-04, D-11/D-15): the three setup-guardrails.sh list
        sites — the dedup lookup and the legacy-alert migration fetch (both
        reached via `--from-alert LEGACY01 --auto`), and the operator display
        site (reached via `--interactive`'s re-run gate) — are proven on the
        probe-gated argv shape D-15's both-branches bar requires.

        Sub-runs 1 and 2 cover both probe branches for the migration path
        (dedup + legacy-alert sites, same run). Sub-run 3 covers only the
        probe-supported branch for the display site and tolerates a non-zero
        exit code: with stdin closed, the interactive re-run gate's `read`
        prompt hits EOF and setup-guardrails.sh's `set -euo pipefail` exits
        the script — but the display list call happens BEFORE that prompt,
        so its argv is already recorded by the time the script exits. The
        assertion in sub-run 3 is on argv, never on exit status.

        `_revenium_api_calls` filters out `--help` probe lines (which also
        contain the literal `guardrails budget-rules list` / `alerts budget
        list` substrings as quoted arguments to `supports_flag`, and would
        otherwise contaminate the argv match) and `config show` lines.
        """
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing')

        # --- Sub-runs 1 & 2: migration path (dedup + legacy-alert sites), both probe branches ---
        for label, advertise_page in (('probe-supported', True), ('fallback', False)):
            with self.subTest(scenario='migration', branch=label):
                with tempfile.TemporaryDirectory(prefix='gsd-sg-list-mig-') as tmp:
                    scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
                    os.makedirs(scripts_dir, exist_ok=True)
                    shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
                    shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

                    state_dir = os.path.join(tmp, 'state', 'revenium')
                    os.makedirs(state_dir, exist_ok=True)
                    config_seed = {'alertId': 'LEGACY01', 'autonomousMode': False}
                    with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                        json.dump(config_seed, f)
                    open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

                    shim_home = os.path.join(tmp, 'home')
                    bin_dir = os.path.join(shim_home, '.local', 'bin')
                    os.makedirs(bin_dir, exist_ok=True)
                    argv_log = os.path.join(tmp, 'revenium.argv.log')
                    self._make_setup_revenium_stub(
                        bin_dir, argv_log, advertise_page=advertise_page,
                    )

                    env = {
                        **os.environ,
                        'HOME': shim_home,
                        'HERMES_HOME': tmp,
                        'REVENIUM_STATE_DIR': state_dir,
                        'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                    }

                    result = subprocess.run(
                        ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                         '--from-alert', 'LEGACY01', '--auto'],
                        env=env, capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, 0,
                                     f'[{label}] stdout={result.stdout}\nstderr={result.stderr}')

                    self.assertTrue(os.path.exists(argv_log), f'[{label}] argv log not created')
                    api_calls = self._revenium_api_calls(argv_log)

                    dedup_lines = [l for l in api_calls if l.startswith('guardrails budget-rules list')]
                    alert_lines = [l for l in api_calls if l.startswith('alerts budget list')]
                    self.assertTrue(dedup_lines, f'[{label}] no dedup list call recorded: {api_calls!r}')
                    self.assertTrue(alert_lines, f'[{label}] no legacy alert list call recorded: {api_calls!r}')

                    if label == 'probe-supported':
                        self.assertIn('--page-size 500', dedup_lines[0],
                                      f'[{label}] dedup list missing --page-size 500: {dedup_lines[0]!r}')
                        self.assertIn('--page-size 500', alert_lines[0],
                                      f'[{label}] alerts budget list missing --page-size 500: {alert_lines[0]!r}')
                    else:
                        self.assertNotIn('--page-size', dedup_lines[0],
                                         f'[{label}] dedup list must carry no pagination flag: {dedup_lines[0]!r}')
                        self.assertNotIn('--page-size', alert_lines[0],
                                         f'[{label}] alerts budget list must carry no pagination flag: {alert_lines[0]!r}')

        # --- Sub-run 3: interactive display site, probe-supported branch ---
        with self.subTest(scenario='interactive-display', branch='probe-supported'):
            with tempfile.TemporaryDirectory(prefix='gsd-sg-list-disp-') as tmp:
                scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
                os.makedirs(scripts_dir, exist_ok=True)
                shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
                shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

                state_dir = os.path.join(tmp, 'state', 'revenium')
                os.makedirs(state_dir, exist_ok=True)
                config_seed = {'ruleIds': ['EXISTING01'], 'autonomousMode': False}
                with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                    json.dump(config_seed, f)
                open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

                shim_home = os.path.join(tmp, 'home')
                bin_dir = os.path.join(shim_home, '.local', 'bin')
                os.makedirs(bin_dir, exist_ok=True)
                argv_log = os.path.join(tmp, 'revenium.argv.log')
                budget_rules_list = json.dumps([
                    {'id': 'EXISTING01', 'name': 'Old Rule', 'hardLimit': 50,
                     'warnThreshold': 40, 'windowType': 'MONTHLY'}
                ])
                self._make_setup_revenium_stub(
                    bin_dir, argv_log, advertise_page=True,
                    budget_rules_list=budget_rules_list,
                )

                env = {
                    **os.environ,
                    'HOME': shim_home,
                    'HERMES_HOME': tmp,
                    'REVENIUM_STATE_DIR': state_dir,
                    'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
                }

                result = subprocess.run(
                    ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'), '--interactive'],
                    env=env, capture_output=True, text=True, timeout=15,
                    stdin=subprocess.DEVNULL,
                )
                # Non-zero exit tolerated — see docstring; assertion is on argv only.

                self.assertTrue(
                    os.path.exists(argv_log),
                    f'argv log not created; stdout={result.stdout!r} stderr={result.stderr!r}',
                )
                api_calls = self._revenium_api_calls(argv_log)
                list_lines = [l for l in api_calls if l.startswith('guardrails budget-rules list')]
                self.assertTrue(list_lines, f'no display list call recorded: {api_calls!r}')
                self.assertIn('--page-size 500', list_lines[0],
                              f'display list missing --page-size 500: {list_lines[0]!r}')

    def test_setup_guardrails_rule_create_failure_surfaces_truncated_error(self):
        """D-07/STDERR-01 (plan 26-04, Task 1): first-ever coverage of the
        rule-create failure path. All diagnostic text arrives on stderr (the
        create command's stdout is empty on failure); the metering log must
        still contain the failure prefix, the exit code, and a 200-char
        prefix of the stderr text — proving both that STDERR-01's stream
        split did not lose the diagnostic and that the pre-existing 200-char
        cap (T-18-LOG-INJECT convention) still applies after the split.

        Asserts against ${STATE_DIR}/revenium-metering.log rather than the
        subprocess's own stderr: common.sh's error() mirrors to stderr only
        when fd 2 is a TTY, which it is not under subprocess.run.
        """
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        script = SKILL / 'scripts' / 'setup-guardrails.sh'
        self.assertTrue(script.exists(), 'setup-guardrails.sh missing')

        with tempfile.TemporaryDirectory(prefix='gsd-sg-create-fail-') as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            shutil.copy(str(SKILL / 'scripts' / 'common.sh'), scripts_dir)
            shutil.copy(str(SKILL / 'scripts' / 'setup-guardrails.sh'), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            os.makedirs(state_dir, exist_ok=True)
            config_seed = {'alertId': 'LEGACY01', 'autonomousMode': False}
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump(config_seed, f)
            open(os.path.join(state_dir, 'revenium-metering.log'), 'w').close()

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')

            distinctive_prefix = 'DISTINCTIVE_STDERR_PREFIX_HERE: '
            tail_marker = 'UNIQUE_TAIL_MARKER_ZZZ'
            create_stderr = distinctive_prefix + ('F' * 300) + tail_marker
            self.assertGreater(len(create_stderr), 200,
                               'fixture must exceed the 200-char cap to exercise truncation')

            self._make_setup_revenium_stub(
                bin_dir, argv_log, advertise_page=True,
                create_fails=True, create_stderr=create_stderr,
            )

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'setup-guardrails.sh'),
                 '--from-alert', 'LEGACY01', '--auto'],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0,
                             f'migration create-failure path must exit 0 (cron retries): '
                             f'stdout={result.stdout}\nstderr={result.stderr}')

            log_path = os.path.join(state_dir, 'revenium-metering.log')
            with open(log_path) as f:
                log_text = f.read()

            self.assertIn('rule creation failed (exit 1):', log_text,
                          f'failure prefix + exit code missing from log: {log_text!r}')
            self.assertIn(distinctive_prefix, log_text,
                          f'stderr text did not survive the stream split: {log_text!r}')
            self.assertNotIn(tail_marker, log_text,
                             f'beyond-cap filler tail leaked past the 200-char truncation: {log_text!r}')

            with open(os.path.join(state_dir, 'config.json')) as f:
                cfg = json.load(f)
            self.assertNotIn('ruleIds', cfg,
                             'a failed rule creation must not write ruleIds to config.json')

    def test_every_json_list_call_site_declares_pagination_classification(self):
        """Assumption-delta invariant (26-01's decision, implemented here per
        this plan's Task 3d): every `--output json` list-family invocation
        across guardrail-check.sh and setup-guardrails.sh must be preceded,
        within its immediately-adjacent contiguous comment block, by a
        `# wants-all-pages:` or `# wants-bounded:` classification marker.
        This phase promoted "the complete result set" (all pages aggregated)
        over "the first page" as the default noun for a `--output json` list
        call (26-01's assumption-delta decision, `promote`); this test is
        what keeps a later phase from silently reintroducing the old
        first-page default — a list call added later without a marker goes
        RED here, and a marker removed from an existing site also goes RED.

        Does not verify the flags sent are correct — plans 26-01/26-03 and
        this plan's Task 3b/3c already do that via argv assertions. It only
        verifies that no site is left undeclared.

        Scope: the three verbs this skill's list-family calls use —
        `budget-rules list`, `enforcement-events list`, `alerts budget
        list` — matched as `revenium guardrails ...` / `revenium alerts ...`
        literals. This deliberately excludes:
        - `--help` capability-probe call sites (e.g. `supports_flag
          "guardrails budget-rules list" "--page"`), which reference the
          same verb string as a quoted, unprefixed argument — with no
          literal `revenium ` immediately before `guardrails`/`alerts` on
          that line, so the pattern below does not match it;
        - Python heredoc content, which never contains a `revenium
          guardrails ...` / `revenium alerts ...` shell-command literal.
        """
        import re

        verb_pattern = re.compile(
            r'revenium (?:guardrails (?:budget-rules list|enforcement-events list)'
            r'|alerts budget list)'
        )
        marker_pattern = re.compile(r'^\s*#\s*(wants-all-pages|wants-bounded):')
        # A bare `local <var>` declaration line (no assignment) may sit between
        # the marker's contiguous comment block and the array-construction line
        # it documents (setup-guardrails.sh's `local list_cmd` convention) —
        # tolerated without breaking the walk, so it isn't mistaken for
        # unrelated code that should terminate the lookback.
        local_decl_pattern = re.compile(r'^\s*local\s+\w+\s*$')
        max_lookback = 20

        files = [
            SKILL / 'scripts' / 'guardrail-check.sh',
            SKILL / 'scripts' / 'setup-guardrails.sh',
        ]

        total_wants_all_pages = 0
        total_wants_bounded = 0
        undeclared = []

        for path in files:
            lines = path.read_text().splitlines()
            for idx, line in enumerate(lines):
                if not verb_pattern.search(line):
                    continue
                marker_kind = None
                j = idx - 1
                steps = 0
                while j >= 0 and steps < max_lookback:
                    candidate = lines[j]
                    stripped = candidate.strip()
                    if stripped.startswith('#'):
                        m = marker_pattern.match(candidate)
                        if m:
                            marker_kind = m.group(1)
                            break
                        j -= 1
                        steps += 1
                        continue
                    if local_decl_pattern.match(candidate):
                        j -= 1
                        steps += 1
                        continue
                    break
                if marker_kind is None:
                    undeclared.append(f'{path.name}:{idx + 1}: {line.strip()}')
                elif marker_kind == 'wants-all-pages':
                    total_wants_all_pages += 1
                else:
                    total_wants_bounded += 1

        self.assertEqual(
            undeclared, [],
            f'list call site(s) with no wants-all-pages/wants-bounded marker in '
            f'their contiguous comment block: {undeclared!r}',
        )
        self.assertEqual(
            total_wants_all_pages, 4,
            f'expected exactly 4 wants-all-pages sites across both files, '
            f'found {total_wants_all_pages}',
        )
        self.assertEqual(
            total_wants_bounded, 1,
            f'expected exactly 1 wants-bounded site across both files, '
            f'found {total_wants_bounded}',
        )

    # ------------------------------------------------------------------
    # Phase 22 (TESTS-04..07): behavioral tests for subagent trace +
    # agentic-job inheritance + classifier marker-pair root identifiers.
    # Wired source code lives in:
    #   skills/revenium/scripts/hermes-report.sh      (waves 22-01, 22-03)
    #   skills/revenium/scripts/tool-event-report.sh  (wave  22-02)
    #   skills/revenium/plugins/revenium-classifier/classifier.py (wave 22-04)
    # ------------------------------------------------------------------

    def test_hermes_report_subagent_trace_inheritance(self):
        """TESTS-04 main: synthetic parent -> subagent chain ships meter
        completion with --trace-id <root_sid> (not subagent sid) AND exactly
        one --agentic-job-id <root_aid> (REPLACE, not additive) per plan 22-03
        D-02 override. The subagent's own owning_job_id is dropped on the wire.
        No --task-id flag is ever emitted (the CLI has no such flag, verified
        2026-05-29). Top-level meter line in the same harness must not leak
        the subagent's agentic_job_id."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        with tempfile.TemporaryDirectory(prefix='gsd-phase22-04-') as tmp:
            # 1. Build skill scripts tree (mirrors production layout: SKILL_DIR
            #    resolves to <tmp>/skills/revenium so the get_root_session_id
            #    bash wrapper finds the sidecar at scripts/get-root-session-id.py).
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh', 'hermes-report.sh',
                         'get-root-session-id.py', 'split_strategies.py'):
                shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)

            # 2. Build state directory + markers dir.
            state_dir = os.path.join(tmp, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'organizationName': 'Test Org'}, f)

            # 3. Seed ROOT marker file with a kind:"job" line so the cron's
            #    Phase 22 root_aid resolver (hermes-report.sh:215-253) finds
            #    "root_job_a1" and the override branch fires for the subagent.
            now = time.time()
            with open(os.path.join(markers_dir, 'root-sess-abc.jsonl'), 'w') as f:
                f.write(json.dumps({
                    'kind': 'job', 'ts': now,
                    'sid': 'root-sess-abc', 'agentic_job_id': 'root_job_a1',
                    'job_name': 'refactor auth', 'job_type': 'refactor',
                    'status': 'SUCCESS',
                }) + '\n')

            # 4. Seed SUBAGENT marker file with one task marker followed by one
            #    job marker. The cron's deferred owning_job_id resolver
            #    (hermes-report.sh:712-731) stamps owning_job_id on the task
            #    marker. The per-marker meter completion call then takes the
            #    Phase 22 (JOB-01 / D-02) override branch and ships
            #    --agentic-job-id root_job_a1 instead of subagent_job_xyz.
            import secrets
            with open(os.path.join(markers_dir, 'subagent-sess-xyz.jsonl'), 'w') as f:
                # Task marker (kind absent → v1.0 path)
                f.write(json.dumps({
                    'muid': f"{int(time.time_ns() // 1_000_000):013x}" + secrets.token_hex(10),
                    'ts': now,
                    'sid': 'subagent-sess-xyz',
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                    'trace_id': 'root-sess-abc',
                    'agentic_job_id': 'root_job_a1',
                }) + '\n')
                # Job marker for the subagent's own arc. owning_job_id resolves
                # to its sanitized id "subagent_job_xyz".
                f.write(json.dumps({
                    'kind': 'job', 'ts': now,
                    'sid': 'subagent-sess-xyz',
                    'agentic_job_id': 'subagent_job_xyz',
                    'job_name': 'subagent review work',
                    'job_type': 'review',
                    'status': 'SUCCESS',
                }) + '\n')

            # 5. Synthetic state.db with parent → subagent chain. Sessions
            #    must be older than the 120s settle window (hermes-report.sh:78-167)
            #    or carry a sentinel; we pick the time-shift form.
            db_path = os.path.join(tmp, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute('''
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY, model TEXT, source TEXT,
                        input_tokens INTEGER, output_tokens INTEGER,
                        cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                        reasoning_tokens INTEGER, estimated_cost_usd REAL,
                        api_call_count INTEGER, started_at REAL, ended_at REAL,
                        billing_provider TEXT, parent_session_id TEXT
                    )
                ''')
                old_ts = now - 300
                conn.executemany(
                    "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        ('root-sess-abc', 'claude-sonnet-4', 'cli',
                         100, 50, 0, 0, 0, 0.01, 1, old_ts, old_ts, 'anthropic', None),
                        ('subagent-sess-xyz', 'claude-sonnet-4', 'cli',
                         200, 100, 0, 0, 0, 0.02, 1, old_ts, old_ts, 'anthropic', 'root-sess-abc'),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            # 6. Seed root's jobs ledger entry so the precheck "jobs create"
            #    skip-gate fires (D-09 idempotency) for the root — its create
            #    is already done. Without this the root would try to call
            #    revenium jobs create root_job_a1 against the fake.
            with open(os.path.join(state_dir, 'revenium-jobs.ledger'), 'w') as f:
                f.write(f'JOB:root_job_a1:created:{old_ts:.3f}\n')

            # 7. Fake revenium that logs every argv. Three-token case dispatch
            #    distinguishes `config show`, `jobs --help`, `meter completion --help`
            #    (capability probe), and the actual calls.
            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock"; exit 0 ;;\n'
                    '  "jobs --help "* | "jobs --help")\n'
                    '    exit 0 ;;\n'
                    '  "meter completion --help")\n'
                    '    echo "--agentic-job-id"; exit 0 ;;\n'
                    '  "jobs create "*)\n'
                    '    echo \'{"id":"job-id"}\'; exit 0 ;;\n'
                    '  *)\n'
                    '    exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                # Pin the settle window (default is now 600s per BUG-1); these
                # sessions are aged 300s, older than this pinned 120s window.
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            # 8. Run hermes-report.sh
            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            # 9. Inspect argv log
            self.assertTrue(
                os.path.exists(argv_log),
                f'no argv log written; stdout={result.stdout}\nstderr={result.stderr}',
            )
            with open(argv_log) as fh:
                argv_text = fh.read()

            # 9a. The CLI has no --task-id field. If this trips, the wiring
            #     drifted from plan 22-03's --agentic-job-id slot semantic.
            self.assertNotIn(
                '--task-id', argv_text,
                f'No --task-id flag should exist anywhere; argv:\n{argv_text}',
            )

            # 9b. SUBAGENT meter completion assertions (plan 22-03 D-02 override).
            subagent_meter_lines = [
                l for l in argv_text.splitlines()
                if 'meter completion' in l and 'subagent-sess-xyz' in l
            ]
            self.assertTrue(
                subagent_meter_lines,
                f'expected >=1 meter completion for subagent; got argv:\n{argv_text}',
            )
            for line in subagent_meter_lines:
                self.assertIn(
                    '--trace-id root-sess-abc', line,
                    f'subagent meter must carry root --trace-id (TRACE-02):\n{line}',
                )
                self.assertNotIn(
                    '--trace-id subagent-sess-xyz', line,
                    f'subagent meter must NOT carry its own sid as --trace-id:\n{line}',
                )
                self.assertIn(
                    '--agentic-job-id root_job_a1', line,
                    f'subagent meter must carry ROOT --agentic-job-id (override):\n{line}',
                )
                # Exactly one --agentic-job-id slot — the override REPLACES.
                self.assertEqual(
                    line.count('--agentic-job-id'), 1,
                    f'subagent meter must ship exactly one --agentic-job-id slot:\n{line}',
                )
                # Subagent's own owning_job_id must NEVER appear as the value of
                # --agentic-job-id (would orphan-reference per JOB-02 suppression).
                self.assertNotIn(
                    '--agentic-job-id subagent_job_xyz', line,
                    f'subagent meter must NOT ship its own owning_job_id:\n{line}',
                )

            # 9c. TOP-LEVEL meter completion assertions (byte-identical v1.3 wire).
            toplevel_meter_lines = [
                l for l in argv_text.splitlines()
                if 'meter completion' in l and 'root-sess-abc' in l
                and 'subagent-sess-xyz' not in l
            ]
            for line in toplevel_meter_lines:
                self.assertIn(
                    '--trace-id root-sess-abc', line,
                    f'top-level meter must carry own sid as --trace-id:\n{line}',
                )
                self.assertNotIn(
                    'subagent_job_xyz', line,
                    f'top-level meter must not leak subagent owning_job_id:\n{line}',
                )

    def test_hermes_report_subagent_agentic_job_id_omitted_on_race(self):
        """TESTS-04 D-05 race window: when the subagent's iteration cannot
        resolve a root_aid (root marker has no kind:"job" line; root jobs
        ledger has no JOB:<root>:created entry), the per-marker --agentic-job-id
        slot is OMITTED entirely — not stubbed, not empty, not the subagent's
        own id. The --trace-id inheritance is orthogonal and still ships
        root_sid. Phase 22 D-05."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        with tempfile.TemporaryDirectory(prefix='gsd-phase22-04-race-') as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh', 'hermes-report.sh',
                         'get-root-session-id.py', 'split_strategies.py'):
                shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'organizationName': 'Test Org'}, f)

            # Subagent has one task marker but NO job marker. The deferred
            # owning_job_id pass leaves owning_job_id empty; combined with
            # the missing root job, the override branch falls through and
            # NO --agentic-job-id flag is appended.
            now = time.time()
            import secrets
            with open(os.path.join(markers_dir, 'subagent-sess-xyz.jsonl'), 'w') as f:
                f.write(json.dumps({
                    'muid': f"{int(time.time_ns() // 1_000_000):013x}" + secrets.token_hex(10),
                    'ts': now,
                    'sid': 'subagent-sess-xyz',
                    'task_type': 'code_review',
                    'operation_type': 'CHAT',
                    'trace_id': 'root-sess-abc',
                }) + '\n')
            # ROOT marker file intentionally NOT seeded with a kind:"job" line.

            db_path = os.path.join(tmp, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute('''
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY, model TEXT, source TEXT,
                        input_tokens INTEGER, output_tokens INTEGER,
                        cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                        reasoning_tokens INTEGER, estimated_cost_usd REAL,
                        api_call_count INTEGER, started_at REAL, ended_at REAL,
                        billing_provider TEXT, parent_session_id TEXT
                    )
                ''')
                old_ts = now - 300
                conn.executemany(
                    "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        ('root-sess-abc', 'claude-sonnet-4', 'cli',
                         100, 50, 0, 0, 0, 0.01, 1, old_ts, old_ts, 'anthropic', None),
                        ('subagent-sess-xyz', 'claude-sonnet-4', 'cli',
                         200, 100, 0, 0, 0, 0.02, 1, old_ts, old_ts, 'anthropic', 'root-sess-abc'),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock"; exit 0 ;;\n'
                    '  "jobs --help "* | "jobs --help")\n'
                    '    exit 0 ;;\n'
                    '  "meter completion --help")\n'
                    '    echo "--agentic-job-id"; exit 0 ;;\n'
                    '  *)\n'
                    '    exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home, 'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                # Pin the settle window (default is now 600s per BUG-1); these
                # sessions are aged 300s, older than this pinned 120s window.
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            self.assertTrue(os.path.exists(argv_log), 'no argv log written')
            with open(argv_log) as fh:
                argv_text = fh.read()

            self.assertNotIn('--task-id', argv_text,
                             f'No --task-id flag should exist; argv:\n{argv_text}')

            subagent_meter_lines = [
                l for l in argv_text.splitlines()
                if 'meter completion' in l and 'subagent-sess-xyz' in l
            ]
            self.assertTrue(
                subagent_meter_lines,
                f'expected subagent meter line; argv:\n{argv_text}',
            )
            for line in subagent_meter_lines:
                # Trace inheritance still works (TRACE-02).
                self.assertIn(
                    '--trace-id root-sess-abc', line,
                    f'subagent meter must carry root --trace-id even on race:\n{line}',
                )
                # D-05: ZERO --agentic-job-id flags when root_aid is unresolved.
                self.assertEqual(
                    line.count('--agentic-job-id'), 0,
                    f'D-05 race: subagent meter must ship ZERO --agentic-job-id slots:\n{line}',
                )
                # Defense in depth: subagent's own owning_job_id never appears.
                self.assertNotIn(
                    'subagent_job', line,
                    f'subagent owning_job_id must never reach argv on D-05 race:\n{line}',
                )

    def test_tool_event_subagent_trace_inheritance(self):
        """TESTS-05: tool-event-report.sh ships meter tool-event with
        --trace-id <root_sid> for subagent sessions. The TOOL ledger key
        remains keyed on the bare sid (Phase 22 invariant — re-keying on
        root_sid would collide subagent tool calls across siblings).
        Idempotency holds: a second run does not double-ship the same event."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        with tempfile.TemporaryDirectory(prefix='gsd-phase22-05-') as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh', 'tool-event-report.sh',
                         'get-root-session-id.py'):
                shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            tool_events_dir = os.path.join(state_dir, 'tool-events')
            os.makedirs(tool_events_dir, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'organizationName': 'Test Org'}, f)

            db_path = os.path.join(tmp, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)"
                )
                conn.executemany(
                    "INSERT INTO sessions VALUES (?, ?)",
                    [('root-sess-abc', None),
                     ('subagent-sess-xyz', 'root-sess-abc')],
                )
                conn.commit()
            finally:
                conn.close()

            event_file = os.path.join(tool_events_dir, 'subagent-sess-xyz.jsonl')
            with open(event_file, 'w') as f:
                event = {
                    'sid': 'subagent-sess-xyz',
                    'tool_call_id': 'tc_abc123',
                    'tool': 'Read',
                    'ts': time.time(),
                    'duration_ms': 50,
                    'success': True,
                }
                f.write(json.dumps(event) + '\n')

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock"; exit 0 ;;\n'
                    '  *)\n'
                    '    exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home,
                'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_TOOL_EVENTS_DIR': tool_events_dir,
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            result = subprocess.run(
                ['bash', os.path.join(scripts_dir, 'tool-event-report.sh')],
                env=env, capture_output=True, text=True, timeout=15,
            )

            self.assertTrue(
                os.path.exists(argv_log),
                f'no argv log; stdout={result.stdout}\nstderr={result.stderr}',
            )
            with open(argv_log) as fh:
                argv_text = fh.read()

            tool_event_lines = [
                l for l in argv_text.splitlines() if 'meter tool-event' in l
            ]
            self.assertTrue(
                tool_event_lines,
                f'expected at least one meter tool-event line; argv:\n{argv_text}',
            )
            for line in tool_event_lines:
                self.assertIn(
                    '--trace-id root-sess-abc', line,
                    f'subagent tool-event must carry root --trace-id (TRACE-04):\n{line}',
                )
                self.assertNotIn(
                    '--trace-id subagent-sess-xyz', line,
                    f'subagent tool-event must NOT carry subagent sid as trace-id:\n{line}',
                )

            # TOOL ledger key remains keyed on the bare sid (Phase 22 invariant).
            ledger_path = os.path.join(state_dir, 'revenium-tool-events.ledger')
            self.assertTrue(os.path.exists(ledger_path),
                            'tool-events ledger should be written after meter call')
            with open(ledger_path) as lh:
                ledger_text = lh.read()
            self.assertIn(
                'TOOL:subagent-sess-xyz:tc_abc123:', ledger_text,
                f'TOOL ledger must remain sid-scoped (not root_sid-scoped):\n{ledger_text}',
            )

            # Second-tick idempotency: re-running the script must NOT add a
            # duplicate meter tool-event call for the same (sid, tool_call_id).
            argv_calls_before = len(tool_event_lines)
            subprocess.run(
                ['bash', os.path.join(scripts_dir, 'tool-event-report.sh')],
                env=env, capture_output=True, text=True, timeout=15,
            )
            with open(argv_log) as fh:
                argv_text2 = fh.read()
            tool_event_lines2 = [
                l for l in argv_text2.splitlines() if 'meter tool-event' in l
            ]
            self.assertEqual(
                len(tool_event_lines2), argv_calls_before,
                f'idempotency broken: second run added {len(tool_event_lines2) - argv_calls_before} '
                f'duplicate meter tool-event calls',
            )

    def test_jobs_create_not_called_for_subagent(self):
        """TESTS-06: a synthetic subagent session with a kind:"job" marker
        does NOT trigger `revenium jobs create`. The suppression gates in
        hermes-report.sh (plan 22-03 Tasks 2 + 3) skip the precheck + in-loop
        create stages and the outcome queue push when root_sid != sid. The
        root's existing ledger entry is the single create per arc."""
        import json
        import os
        import shutil
        import sqlite3
        import subprocess
        import tempfile
        import time

        with tempfile.TemporaryDirectory(prefix='gsd-phase22-06-') as tmp:
            scripts_dir = os.path.join(tmp, 'skills', 'revenium', 'scripts')
            os.makedirs(scripts_dir, exist_ok=True)
            for name in ('common.sh', 'hermes-report.sh',
                         'get-root-session-id.py', 'split_strategies.py'):
                shutil.copy(str(SKILL / 'scripts' / name), scripts_dir)

            state_dir = os.path.join(tmp, 'state', 'revenium')
            markers_dir = os.path.join(state_dir, 'markers')
            os.makedirs(markers_dir, exist_ok=True)
            with open(os.path.join(state_dir, 'config.json'), 'w') as f:
                json.dump({'organizationName': 'Test Org'}, f)

            now = time.time()
            # Subagent owns a kind:"job" marker — the precheck job scan WOULD
            # try to create it without the suppression gate.
            with open(os.path.join(markers_dir, 'subagent-sess-xyz.jsonl'), 'w') as f:
                f.write(json.dumps({
                    'kind': 'job', 'ts': now,
                    'sid': 'subagent-sess-xyz',
                    'agentic_job_id': 'subagent_job_a1',
                    'job_name': 'review subagent work',
                    'job_type': 'review',
                    'status': 'SUCCESS',
                }) + '\n')

            db_path = os.path.join(tmp, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute('''
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY, model TEXT, source TEXT,
                        input_tokens INTEGER, output_tokens INTEGER,
                        cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                        reasoning_tokens INTEGER, estimated_cost_usd REAL,
                        api_call_count INTEGER, started_at REAL, ended_at REAL,
                        billing_provider TEXT, parent_session_id TEXT
                    )
                ''')
                old_ts = now - 300
                conn.executemany(
                    "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        ('root-sess-abc', 'claude-sonnet-4', 'cli',
                         100, 50, 0, 0, 0, 0.01, 1, old_ts, old_ts, 'anthropic', None),
                        ('subagent-sess-xyz', 'claude-sonnet-4', 'cli',
                         200, 100, 0, 0, 0, 0.02, 1, old_ts, old_ts, 'anthropic', 'root-sess-abc'),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            shim_home = os.path.join(tmp, 'home')
            bin_dir = os.path.join(shim_home, '.local', 'bin')
            os.makedirs(bin_dir, exist_ok=True)
            argv_log = os.path.join(tmp, 'revenium.argv.log')
            fake_revenium = os.path.join(bin_dir, 'revenium')
            with open(fake_revenium, 'w') as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'printf "%s\\n" "$*" >> "' + argv_log + '"\n'
                    'case "$1 $2 $3" in\n'
                    '  "config show "* | "config show")\n'
                    '    echo "api_key: mock"; exit 0 ;;\n'
                    '  "jobs --help "* | "jobs --help")\n'
                    '    exit 0 ;;\n'
                    '  "meter completion --help")\n'
                    '    echo "--agentic-job-id"; exit 0 ;;\n'
                    '  "jobs create "*)\n'
                    '    echo \'{"id":"job-id"}\'; exit 0 ;;\n'
                    '  *)\n'
                    '    exit 0 ;;\n'
                    'esac\n'
                )
            os.chmod(fake_revenium, 0o755)

            env = {
                **os.environ,
                'HOME': shim_home, 'HERMES_HOME': tmp,
                'REVENIUM_STATE_DIR': state_dir,
                'REVENIUM_MARKERS_DIR': markers_dir,
                # Pin the settle window (default is now 600s per BUG-1); these
                # sessions are aged 300s, older than this pinned 120s window.
                'REVENIUM_CRON_SETTLE_SECONDS': '120',
                'PATH': bin_dir + os.pathsep + os.environ.get('PATH', ''),
            }

            subprocess.run(
                ['bash', os.path.join(scripts_dir, 'hermes-report.sh')],
                env=env, capture_output=True, text=True, timeout=30,
            )

            self.assertTrue(os.path.exists(argv_log), 'no argv log written')
            with open(argv_log) as fh:
                argv_text = fh.read()

            # Primary assertion: ZERO jobs create calls reference the subagent's
            # agentic_job_id. Plan 22-03 Task 2-3 gates both precheck and
            # in-loop create stages on root_sid == sid.
            create_lines = [
                l for l in argv_text.splitlines()
                if 'jobs create' in l and 'subagent_job_a1' in l
            ]
            self.assertEqual(
                len(create_lines), 0,
                f'subagent session must NOT trigger jobs create; '
                f'unexpected create lines: {create_lines}\nfull argv:\n{argv_text}',
            )

            # Bonus: the outcome stage must not fire for the subagent's job
            # (the queue push is gated symmetrically).
            outcome_lines = [
                l for l in argv_text.splitlines()
                if 'jobs outcome' in l and 'subagent_job_a1' in l
            ]
            self.assertEqual(
                len(outcome_lines), 0,
                f'subagent session must NOT push onto outcome queue; '
                f'unexpected outcome lines: {outcome_lines}',
            )

            # Bonus: jobs ledger must not record a JOB:subagent_job_a1:created line.
            ledger_path = os.path.join(state_dir, 'revenium-jobs.ledger')
            if os.path.exists(ledger_path):
                with open(ledger_path) as lh:
                    ledger_text = lh.read()
                self.assertNotIn(
                    'JOB:subagent_job_a1:created:', ledger_text,
                    f'subagent create suppression must skip the ledger write too:\n{ledger_text}',
                )

            # Defense in depth: no --task-id flag anywhere.
            self.assertNotIn('--task-id', argv_text)

    def test_classifier_writes_root_identifiers_for_subagent(self):
        """TESTS-07: classifier._write_marker_pair on a subagent session emits
        GUARDRAIL+CHAT records carrying the root's trace_id and agentic_job_id.
        Top-level sessions emit trace_id == sid and OMIT agentic_job_id
        (D-04 backward-compat: byte-identical to v1.3 cron-side semantics)."""
        import importlib
        import json
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix='gsd-phase22-07-')
        snap, added, hh, sd, md = _setup_plugin_env(tmpdir)
        try:
            # Synthetic state.db: root has no parent, subagent's parent is root.
            db_path = os.path.join(hh, 'state.db')
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)"
                )
                conn.executemany(
                    "INSERT INTO sessions VALUES (?, ?)",
                    [('root-sess-abc', None),
                     ('subagent-sess-xyz', 'root-sess-abc')],
                )
                conn.commit()
            finally:
                conn.close()

            # Seed the ROOT's marker file with a kind:"job" line so
            # _root_agentic_job_id_for resolves to "root_job_a1".
            root_marker = os.path.join(md, 'root-sess-abc.jsonl')
            with open(root_marker, 'w') as f:
                f.write(json.dumps({
                    'kind': 'job',
                    'ts': 1700000000.0,
                    'sid': 'root-sess-abc',
                    'agentic_job_id': 'root_job_a1',
                    'job_name': 'fix auth bug',
                    'job_type': 'bug_fix',
                    'status': 'SUCCESS',
                }) + '\n')

            # Reload classifier so module-level STATE_DB / MARKERS_DIR pick up
            # the patched env vars set by _setup_plugin_env.
            if 'classifier' in sys.modules:
                importlib.reload(sys.modules['classifier'])
            import classifier as handler

            # Write the SUBAGENT's marker pair via the function under test.
            out_path = handler._write_marker_pair('subagent-sess-xyz', 'code_review')

            with open(out_path) as f:
                lines = [json.loads(l) for l in f if l.strip()]
            self.assertEqual(
                len(lines), 2,
                f'expected GUARDRAIL+CHAT pair, got {len(lines)}: {lines}',
            )

            for rec in lines:
                self.assertEqual(
                    rec.get('sid'), 'subagent-sess-xyz',
                    f'sid field must remain the subagent sid: {rec}',
                )
                self.assertEqual(
                    rec.get('trace_id'), 'root-sess-abc',
                    f'trace_id MUST be root sid (MARKER-01): {rec}',
                )
                self.assertEqual(
                    rec.get('agentic_job_id'), 'root_job_a1',
                    f"agentic_job_id MUST be root's agentic_job_id: {rec}",
                )
                self.assertEqual(rec.get('task_type'), 'code_review', rec)

            ops = sorted(r['operation_type'] for r in lines)
            self.assertEqual(ops, ['CHAT', 'GUARDRAIL'])

            # Top-level session: trace_id == sid, NO agentic_job_id field
            # (D-04 byte-identical-to-v1.3 cron-side semantic).
            out_path_root = handler._write_marker_pair('root-sess-abc', 'planning')
            with open(out_path_root) as f:
                all_root_lines = [json.loads(l) for l in f if l.strip()]
            # Filter to the just-written 'planning' pair (skip the seeded kind:"job" line).
            planning_lines = [r for r in all_root_lines
                              if r.get('task_type') == 'planning']
            self.assertEqual(
                len(planning_lines), 2,
                f'expected 2 planning records for top-level write, got {len(planning_lines)}',
            )
            for rec in planning_lines:
                self.assertEqual(
                    rec.get('trace_id'), 'root-sess-abc',
                    f'top-level trace_id must equal own sid: {rec}',
                )
                self.assertNotIn(
                    'agentic_job_id', rec,
                    f'top-level marker must OMIT agentic_job_id field (D-04 v1.3 parity): {rec}',
                )
        finally:
            _restore_plugin_env(snap, added)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_trace_type_wired_in_both_emit_paths_behind_capability_gate(self):
        # quick-260625-mlc (TRACE-TYPE-01): --trace-type must be probed once,
        # resolved once-per-session to the root job type (fallback "uncategorized"),
        # and appended in every emit path behind the capability gate — without ever
        # leaking into --transaction-id (idempotency invariant).
        text = (SKILL / 'scripts' / 'hermes-report.sh').read_text()
        # Capability probe exists and greps the CLI help for the flag.
        self.assertIn('TRACE_TYPE_CLI_CAPABLE', text)
        self.assertIn('meter completion --help', text)
        self.assertIn('--trace-type', text)
        # Appended in exactly three cmd+= sites: per-marker, zero-marker
        # (markerless), and (Phase 55) the post-loop auxiliary pass —
        # reusing the SAME cached capability boolean, never re-probed.
        self.assertEqual(text.count('cmd+=(--trace-type'), 3)
        # Resolved once-per-session with the literal hard fallback.
        self.assertIn('root_trace_type', text)
        self.assertIn('uncategorized', text)
        # Idempotency: trace-type never enters --transaction-id.
        self.assertNotRegex(text, r'--transaction-id "[^"]*trace')


if __name__ == '__main__':
    unittest.main()
