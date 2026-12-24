# Findings: hermes-revenium-01-skill

Worker: hermes-revenium-01-skill. Lane: hermes-revenium, the Hermes metering and budget skill. Started: 2026-12-24 11:37 MST. Snapshot: hermes-revenium 91c3c02132cc1e125ba3a170807be7d8745ea538.

## RESUME
Last completed: all four shards, merge and self-check. Next: nothing, finished. Open threads: none.

## Coverage
- Scope: install.sh and skills/, 75 files, 40279 lines.
- Shards: S1 metering reporter (hermes-report.sh, split_strategies.py, get-root-session-id.py, resolve-markers-dir.py, tool-event-report.sh, cron.sh; 10244 lines). S2 classifier plugin (skills/revenium/plugins/; about 11300 lines). S3 other cron stages, hooks and operator scripts (common.sh, api-event-report.sh, outcome-metrics-report.sh, drain-status.sh, guardrail-check.sh, the three hook scripts, plugin-status.sh, costs-status.sh, clear-halt.sh, prune-markers.sh, correct-assessment.sh, declare-baseline.sh; about 10900 lines). S4 installers, revenium_hermes/, references/ and top-level skill files (about 7800 lines).
- Read in full: all shell and Python files in scope, SKILL.md, README.md and references/. That is over 99 percent of the scope by lines.
- Skimmed: three taxonomy JSON files and a few lines of skills/revenium/plugin.yaml.
- Not read: tests/ was sampled only (140 test files; tests/test_repository.py alone is 16591 lines). scripts/ci/ helpers are outside the lane. No test, build or installer was run.
- Convention documents read: CLAUDE.md, AGENTS.md, CONTRIBUTING.md, README.md (relevant parts), both workflow files.
- Smaller items seen and dropped: 30. Three of them were full improvement findings cut by the limit of 12: about a dozen Python starts per active session in the reporter; the opt-in live per-call mode re-processing every past session each minute; and hosts migrated from the old alert setup re-running a finished migration check every minute.
- security items seen and withheld: 4.
- Heat: computed from git log over 90 days. "Per-file commits summed" counts a commit once for each named file it touched.
- Decisions I made without asking: the reporter's ratio scaling is reported as a bug although CLAUDE.md documents it, because the resulting figure is wrong and the same file subtracts correctly for auxiliary usage. The classifier-to-shell duplication and the hooks failing open are documented choices and are not reported. The CI finding cites .github/workflows because the brief asks for missing checks. A new budget period also releases a halt, which the docs do not say; that is noted inside the outage finding. Whether the Revenium CLI has its own time limit, and how the server treats repeated ids, could not be checked because neither is in this repo.

## Findings

### A-hermes-revenium-01-skill-01: Calls to Revenium have no time limit, and the budget check waits behind them
- kind: Improvement
- type: Failure handling
- payoff: Safer operation
- bucket: Planned project
- benefit: High
- risk: Medium
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/cron.sh:105; hermes-revenium:skills/revenium/scripts/cron.sh:106; hermes-revenium:skills/revenium/scripts/cron.sh:28; hermes-revenium:skills/revenium/scripts/common.sh:353; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:118; hermes-revenium:skills/revenium/scripts/hermes-report.sh:2565; hermes-revenium:skills/revenium/scripts/hermes-report.sh:4714; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5730; hermes-revenium:skills/revenium/scripts/hermes-report.sh:6167; hermes-revenium:skills/revenium/scripts/hermes-report.sh:6484; hermes-revenium:skills/revenium/scripts/hermes-report.sh:7922; hermes-revenium:skills/revenium/scripts/api-event-report.sh:2388; hermes-revenium:skills/revenium/scripts/tool-event-report.sh:652
- occurrences: 8 metering-stage send sites, counted by `grep -n 'cmd_output=\$("' skills/revenium/scripts/*.sh` (9 hits, minus the operator-only correct-assessment.sh); `grep -nw timeout skills/revenium/scripts/*.sh` shows only sqlite waits, a lock wait and the hook registration, none around a `revenium` call
- heat: 49 (per-file commits summed: hermes-report.sh 16, common.sh 16, api-event-report.sh 8, tool-event-report.sh 4, cron.sh 3, guardrail-check.sh 2); authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
Cost today: When Revenium is slow or not answering, usage records are sent one at a time with no limit set by this product. The whole minute-by-minute job waits, and later runs skip themselves because the first still holds the lock. The budget check runs after usage sending in the same job, so spending limits are judged on old data for as long as the slowdown lasts. The repo's own notes record a run of about 15 minutes that skipped 14 of every 15 checks. Agents keep reading the last snapshot however old it is, and nothing says it is stale.
Proposed change: First run the budget check before the reporting stage, or on its own lock, so a slow report cannot hold it up. Then add one helper in common.sh that runs a `revenium` command with a time limit (a small python3 wrapper, because stock macOS has no `timeout` command), use it at every call site, and stop sending for the rest of the run after a few timeouts in a row; the ledgers already make a later retry safe. Last, log and notify once when the snapshot is older than a few minutes. Keep the documented fail-open behaviour.
Risk reason: Changes the order of a live pipeline and adds failures where calls used to wait. A call cut off after Revenium accepted it is sent again: safe for completions, which carry a fixed transaction id, but tool events carry none and need a generous limit. No test uses a hanging CLI. The CLI's own HTTP limit is unknown, because its source is not in this repo; the plugin scheduler caps a run at 600 seconds, crontab installs have no cap.
Size reason: One helper, about 10 call sites, the stage order, and tests with a hanging CLI stand-in.
Evidence:
> hermes-revenium:skills/revenium/scripts/cron.sh:105
>   bash "${SKILL_DIR}/scripts/hermes-report.sh" "$@" || true
>   bash "${SKILL_DIR}/scripts/guardrail-check.sh" "$@" || true
> hermes-revenium:skills/revenium/scripts/cron.sh:28
>   warn "prior tick still active, skipping this minute"
> hermes-revenium:skills/revenium/scripts/common.sh:353
> # pass of api-event-report.sh, so one cron tick ran ~15 min and the
> # per-minute schedule skipped 14 of every 15 minutes. A session recorded here
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:6167
>         cmd_output=$("${cmd[@]}" 2>&1) && cmd_exit=0 || cmd_exit=$?

### A-hermes-revenium-01-skill-02: CI is one slow Linux job: no macOS, no bash 3.2, no older Python and no linter
- kind: Improvement
- type: Missing guardrails
- payoff: Fewer defects
- bucket: Guardrail
- benefit: High
- risk: Low
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:.github/workflows/tests.yml:47; hermes-revenium:skills/revenium/scripts/install-hooks.sh:77; hermes-revenium:skills/revenium/scripts/install-cron.sh:271; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6681; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6830; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:364
- occurrences: 1 test job on 1 OS and 1 Python version, counted by reading both workflow files; 104 Python blocks embedded in shell scripts, counted by `grep -hE "<<'PY" skills/revenium/scripts/*.sh | wc -l`; 0 linters, counted by `grep -rlnE "shellcheck|mypy|ruff|pyflakes" .github tests`; 32 lines mention shellcheck although nothing runs it, counted by `grep -rn shellcheck skills install.sh | wc -l`
- heat: 17 (per-file commits summed: classifier.py 9, outcome-metrics-report.sh 7, tests.yml 1); authors: John D'Emic
- under way: none
- linear: none known
Cost today: The product promises to work on the shell that ships with every Mac, but nothing checks that before release. One command already crashes there (see finding 36), and on 16 December two tests that failed under the Mac system Python were fixed while CI had been green. Much of the billing and budget logic is Python written inside shell files, which the only static check treats as plain text, and many of those blocks discard their errors, so a typo looks like "nothing to do". Each pull request also waits 15 to 21 minutes for one serial job.
Proposed change: In order: (1) split the test files over a 4-way job matrix with a short script, dividing the 16,591-line `tests/test_repository.py` by class or name, and set `timeout-minutes`; (2) add a macOS job with `/bin` first on PATH so bash 3.2 runs, limited to installer, hook and shell-predicate tests if minutes matter; (3) add a stdlib test that extracts and compiles every quoted Python block in the shell scripts; (4) add a lint job: ruff with rules F and E9, shellcheck at error severity, mypy on the plugin folders. Fix the wrong return annotation on the classifier's entry point, which is declared to return nothing but returns the yes/no that decides whether a session is released. Update the "no linter" lines in CONTRIBUTING.md and CLAUDE.md in the same change. Nothing new reaches customers' machines.
Risk reason: CI only, no shipped behaviour change. The macOS job will probably fail at first, which is the point.
Size reason: One workflow file, two small scripts and about 90 lint fixes: a read-only ruff run with rules F and E9 gave 92 hits, 2 of them in shipped code. mypy on the plugin wrapper gave 1 error. shellcheck is not installed here, so its count is unknown. Run times come from the GitHub Actions history, not the snapshot.
Evidence:
> hermes-revenium:.github/workflows/tests.yml:47
>         run: python3 -m unittest discover -s tests -p 'test_*.py' -v
> hermes-revenium:skills/revenium/scripts/install-cron.sh:271
> # Guard the expansion — bash 3.2 (macOS) errors on "${empty[@]}" under set -u.
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6681
> ) -> None:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6830
>                 return failures >= LABEL_CALL_MAX_FAILURES
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:364
>     python3 - <<'PY' 2>/dev/null

### A-hermes-revenium-01-skill-03: The two usage senders name the provider and model differently for the same call
- kind: Improvement
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Planned project
- benefit: High
- risk: High
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:914; hermes-revenium:skills/revenium/scripts/hermes-report.sh:870; hermes-revenium:skills/revenium/scripts/hermes-report.sh:964; hermes-revenium:skills/revenium/scripts/hermes-report.sh:981; hermes-revenium:skills/revenium/scripts/api-event-report.sh:522; hermes-revenium:skills/revenium/scripts/api-event-report.sh:1590; hermes-revenium:skills/revenium/scripts/api-event-report.sh:1622; hermes-revenium:skills/revenium/scripts/api-event-report.sh:1658; hermes-revenium:skills/revenium/scripts/api-event-report.sh:2136; hermes-revenium:skills/revenium/scripts/common.sh:1760
- occurrences: 3 copies of the provider guess, counted by `grep -n '_infer_provider() {\|def _infer_provider' skills/revenium/scripts/*.sh`; the name-cleaning list appears a fourth time in common.sh
- heat: 40 (per-file commits summed: hermes-report.sh 16, common.sh 16, api-event-report.sh 8); authors: John D'Emic, Jason Cumberland
- under way: none
- linear: BACK-2298
Cost today: There are two ways to send usage, one per session and one per model call. They disagree on who made the model, so a customer who switches from the first to the second sees spend move between providers with no change in what they ran, and provider or model budgets can miss spend. Llama through OpenRouter is "openrouter" on the session path and "meta" on the per-call path; Llama on Bedrock is "aws" on one and "meta" on the other; a provider recorded as "auto" is guessed on the session path but sent as "auto" per call; "custom" is the reverse; and a model name with a vendor prefix loses the prefix on the session path but keeps it per call unless it is an alias.
Proposed change: First agree one answer for each disputed case. Then move model cleaning, alias handling and the provider guess into one importable Python module beside split_strategies.py and have both reporters use it, backed by a table fixture that also covers common.sh, as `tests/fixtures/cache-read-cases.tsv` does for cache reads. The classifier plugin is not involved, so the rule against sharing code with it is respected.
Risk reason: Changes the provider or model customers see on metered rows. The per-call path is in shadow mode by default, so fixing that side first exposes few customers.
Size reason: One module, three replaced copies, one fixture, and a decision on the disputed cases.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:964
>             print(billing)
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:981
>     elif 'llama' in model or 'mistral' in model:
> hermes-revenium:skills/revenium/scripts/api-event-report.sh:1622
> _ROUTING_LAYER_NAMES = {"openrouter", "bedrock", "custom", "none", "unknown", ""}
> hermes-revenium:skills/revenium/scripts/api-event-report.sh:1658
>     is_routing = p_lc in _ROUTING_LAYER_NAMES or "litellm" in p_lc
> hermes-revenium:skills/revenium/scripts/api-event-report.sh:2136
>                 _clean(sid, 256), _clean(arid, 256), _clean(response_model, 256),

### A-hermes-revenium-01-skill-04: Every agent tool call starts five separate Python processes, and the two enforcement hooks are drifting copies
- kind: Improvement
- type: Wasteful patterns
- payoff: Lower running cost
- bucket: Planned project
- benefit: High
- risk: Medium
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:19; hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:25; hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:50; hermes-revenium:skills/revenium/scripts/pre_llm_call.sh:27; hermes-revenium:skills/revenium/scripts/pre_llm_call.sh:34; hermes-revenium:skills/revenium/scripts/pre_llm_call.sh:60; hermes-revenium:skills/revenium/scripts/post_tool_call.sh:19; hermes-revenium:skills/revenium/scripts/post_tool_call.sh:30; hermes-revenium:skills/revenium/scripts/common.sh:923
- occurrences: with nothing halted, 3 Python starts per model call and 3 + 2 = 5 per tool call, counted by `grep -n "python3 -"` on the three hooks plus one `consent_granted` start each
- heat: 23 (per-file commits summed: common.sh 16, post_tool_call.sh 3, pre_llm_call.sh 2, pre_tool_call.sh 2); authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
Cost today: Customers' agents wait on these process starts before every model call and around every tool call. The repo measured a helper call at 0.189 seconds on a live host, about two thirds of it just starting Python, so one tool call can lose over half a second. The hooks have a 5 second limit and allow the call when they fail, so an overloaded machine can lose budget enforcement unnoticed. The two enforcement hooks repeat the same status read and warning, and have diverged: one tolerates a missing field, the other drops all warnings.
Proposed change: Add one Python helper beside the scripts that does the consent check, the status read, the warning and the halt answer in a single process. Make both enforcement hooks thin wrappers around it. Fold the consent check into the existing Python step of the tool recorder. Keep the hook file names, the stdin-first rule and the exact halt text.
Risk reason: Output should stay identical, but this is the enforcement path inside customers' agents. Existing tests cover halted, consent and payload behaviour. The registered hook file names are public surface and must not change.
Size reason: Three hooks, one new helper and the file-inventory test.
Evidence:
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:19
> if ! consent_granted enforceBudgets; then
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:25
> HALTED_AND_RULE=$(GUARDRAIL_STATUS_FILE="${GUARDRAIL_STATUS_FILE}" python3 -c "
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:50
>   WARN_INFO=$(GUARDRAIL_STATUS_FILE="${GUARDRAIL_STATUS_FILE}" python3 -c "
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:56
>             print('WARN_RULE=' + r['ruleId'] + ':' + r['name'] + ':' + r['metricType'] + ':' + r['windowType'] + ':' + str(r['currentValue']) + ':' + str(r['hardLimit']))
> hermes-revenium:skills/revenium/scripts/pre_llm_call.sh:66
>             print('WARN_RULE=' + str(r['ruleId']) + ':' + str(r.get('name', '?')) + ':' + str(r.get('metricType', '?')) + ':' + str(r.get('windowType', '?')) + ':' + str(r.get('currentValue', '?')) + ':' + str(r.get('hardLimit', '?')))
> hermes-revenium:skills/revenium/scripts/common.sh:967
>   # a live host: 0.189s per call x 2,995 sessions = ~9.4 min of a single tick,
>   # ~68% of it interpreter startup alone.

### A-hermes-revenium-01-skill-05: Four scripts edit or read the customer's Hermes config file with their own pattern matching, and fixes reach only one of them
- kind: Improvement
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Planned project
- benefit: High
- risk: High
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/install-plugin.sh:193; hermes-revenium:skills/revenium/scripts/install-hooks.sh:192; hermes-revenium:skills/revenium/scripts/install-hooks.sh:295; hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:56; hermes-revenium:skills/revenium/scripts/hooks-status.sh:71; hermes-revenium:skills/revenium/revenium_hermes/ownership.py:51
- occurrences: 3 writers (install-plugin.sh, install-hooks.sh with two separate blocks, uninstall-hooks.sh) and 2 pattern-matching readers (hooks-status.sh, plugin-status.sh), counted by reading every use of `HOOKS_CONFIG_FILE`; ownership.py is a sixth reader that uses a real YAML parser
- heat: 6 (per-file commits summed: install-plugin.sh 2, plugin-status.sh 2, ownership.py 2, the hook scripts 0); authors: John D'Emic
- under way: none
- linear: none known
Cost today: Hermes refuses to start, or drops every setting, when its config file stops being valid. Past incidents recorded in the repo came from this product's own edits, one of which stopped every worker on a profile in October. That fix went into the plugin installer only. The hook installer still makes the same mistake (finding 22) and the uninstaller has related ones (finding 23). The plugin installer also changes the file without a backup, while the hook scripts take one.
Proposed change: Put one stdlib-only helper next to the other Python sidecars with three operations: add a list item under a key path, remove a list item by exact command, and report whether an item is present. It owns indentation detection, the inline-list form, one backup, a temp-file-and-rename write and one rule for "this is our hook" (`revenium/scripts/<event>.sh`, as ownership.py already uses). Move install-plugin.sh first because it has the best tests, then install-hooks.sh, uninstall-hooks.sh and the two status scripts. Run the existing shape tests against all operations.
Risk reason: It edits a file the customer owns, so behaviour is customer-visible. The shape tests cover only install-plugin.sh today.
Size reason: One new file, five scripts changed, one table-driven test file extended.
Evidence:
> hermes-revenium:skills/revenium/scripts/install-plugin.sh:193
> item_match = re.match(r"\n(?:[ \t]*(?:#[^\n]*)?\n)*([ \t]*)- ", content[enabled_line_end_abs:])
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:192
>   cp "${HOOKS_CONFIG_FILE}" "${HOOKS_CONFIG_FILE}.bak.$(date +%s)"
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:295
>     item_indent = key_indent + "  "
> hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:56
>                 and re.search(r"scripts/(pre_llm_call|pre_tool_call|post_tool_call)\.sh\b", line)):
> hermes-revenium:skills/revenium/revenium_hermes/ownership.py:51
>     suffix = f"revenium/scripts/{event}.sh"

### A-hermes-revenium-01-skill-06: The customer's reply waits for up to four back-to-back model calls, with no overall time limit
- kind: Improvement
- type: Failure handling
- payoff: Safer operation
- bucket: Planned project
- benefit: High
- risk: High
- size: Medium
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:187; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:823; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1052; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1635; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6999
- occurrences: 4 per-call time limits, counted by `grep -nE "_TIMEOUT_SECONDS = |timeout=20.0," skills/revenium/plugins/revenium-classifier/classifier.py`
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
Cost today: When a user finishes the first exchange, labelling, job detection and value estimation run one after another before the reply completes. The limits are 20, 20 and 15 seconds, plus one possible 15 second repeat, so about 70 seconds at worst. While a job is still marked unfinished, each later turn can wait up to 20 more seconds. The maintainers knowingly accepted a first-turn delay, but nothing caps the sum. The code's own comments say the host stops waiting at 30 seconds while the work keeps running behind it, which also opens finding 28.
Proposed change: First add one overall deadline per trigger, passed down as each call's remaining time, and skip the value estimate when too little is left. Then move turn-end work to one background worker with one queue per session: the turn-end hook only enqueues, and the session-end hooks drain that queue before releasing the session to the reporter. Keep the "never raises" rule and the per-profile home binding.
Risk reason: Labels and job markers would land later, which affects when spend is reported and linked to jobs. Short one-shot runs must drain before exit. Many tests cover the hooks as synchronous calls and need adjusting. PLAUSIBLE because the 30 second host limit is known only from this repo's comments; the sequence and the limits were read directly.
Size reason: Two plugin files plus hook tests. The deadline alone is Small.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:184
> # (Hermes adds ~3 s of retry back-off), inside Hermes' 30 s cap on the bounded
> # post_llm_call / on_session_end hooks; a hook that does overrun is abandoned,
> # not killed, so the classification still finishes on its worker.
> _CLASSIFY_TIMEOUT_SECONDS = 20.0
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:823
> _REJUDGE_TIMEOUT_SECONDS = 20.0
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1052
> _EVAL_TIMEOUT_SECONDS = 15.0
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1635
>             timeout=20.0,

### A-hermes-revenium-01-skill-07: If the side-usage read fails, that spend vanishes with nothing in the log
- kind: Improvement
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: High
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:2081; hermes-revenium:skills/revenium/scripts/hermes-report.sh:2223; hermes-revenium:skills/revenium/scripts/hermes-report.sh:1976; hermes-revenium:skills/revenium/scripts/hermes-report.sh:2226
- occurrences: 4 silent exits on one path, counted by reading lines 1971 to 2226
- heat: 16; authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
Cost today: Hermes also makes background model calls, such as titles and summaries, and these are metered separately. If Hermes renames a column, its database is locked, or one record is malformed, the read quits and reports "nothing to send". The customer's totals run low and neither they nor support has any clue why. The code warns when the whole table is missing, but not in these cases.
Proposed change: Print an `AUX_QUERY_ERROR|<exception class>` line on failure and a count of skipped rows, using the same fixed-prefix trailer the function already uses for `AUX_CTX_WIDTH_MISMATCH`. Treat a non-zero interpreter exit as an error rather than an empty result. Warn once through the existing `_aux_warn_once` gate. What gets sent does not change.
Risk reason: Adds log lines only; nothing on the wire changes.
Size reason: One function and two or three tests.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2081
> except Exception:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2082
>     raise SystemExit(0)
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2223
>     except Exception:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2224
>         continue
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2226
>   ) || aux_query_output=""

### A-hermes-revenium-01-skill-08: The same usage record is built by hand in four places
- kind: Improvement
- type: Duplication that has drifted
- payoff: Faster change
- bucket: Planned project
- benefit: Medium
- risk: High
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:2378; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5971; hermes-revenium:skills/revenium/scripts/hermes-report.sh:6327; hermes-revenium:skills/revenium/scripts/api-event-report.sh:2260
- occurrences: 4, counted by `grep -nE 'revenium meter completion$' skills/revenium/scripts/hermes-report.sh skills/revenium/scripts/api-event-report.sh`
- heat: 24 (per-file commits summed: hermes-report.sh 16, api-event-report.sh 8); authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
Cost today: Each new detail attached to usage, such as team, skill, ticket or subscriber, has to be added in four places in the same order, with comments asking people to keep them identical. They have already slipped: two of the three session-path copies leave out a cost of "0.000000", and the third sends it. The session path also always says a call ended normally, while the per-call path reports truncated and tool-call endings.
Proposed change: In common.sh, add one function that appends the shared optional flags (organization, environment, trace type and name, squad, skill, ticket, subscriber) to a `cmd` array from named variables, in the pinned order. Leave the parts that differ on purpose at each site: transaction id, job link, task type and cost. The golden argv fixtures already pin the result, so they show whether output changed.
Risk reason: Every metered row goes through these blocks. The golden fixtures reduce the danger, but the output is what customers are billed on.
Size reason: One function replaces about four blocks of 100 to 200 lines, mostly comments.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5996
>         if [[ "${d_cost}" != "0" && "${d_cost}" != "0.000000" && "${d_cost}" != "0.0" ]]; then
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:6360
>       if [[ "${delta_cost}" != "0" && "${delta_cost}" != "0.0" ]]; then
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:6335
>         --stop-reason "END"
> hermes-revenium:skills/revenium/scripts/api-event-report.sh:2268
>         --stop-reason "${stop_reason_r}"

### A-hermes-revenium-01-skill-09: Creating a job in Revenium is written twice in the same loop
- kind: Improvement
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Planned project
- benefit: Medium
- risk: Medium
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:4714; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5730; hermes-revenium:skills/revenium/scripts/hermes-report.sh:4676; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5685; hermes-revenium:skills/revenium/scripts/hermes-report.sh:4590; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5576
- occurrences: 2 full implementations, counted by `grep -n 'jobs_cmd\[@\]' skills/revenium/scripts/hermes-report.sh`
- heat: 16; authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
Cost today: For each session the reporter reads the same file twice and runs two hand-copied routines that both create jobs and both queue the result. The file's own comments record two faults from this: one copy began sending a shortened environment name while the other did not, and the count of waiting jobs came out up to twice too high. Any new job field has to be added twice.
Proposed change: Keep the earlier, token-independent scan, which already covers every session with a marker file, and remove the later routine with its own `_clamp_bytes` copy and queue push. The later one only adds a second attempt in the same tick, or catches a record written between the two reads; both are handled on the next tick. If the same-tick catch is wanted, move the shared body into one function called from both places.
Risk reason: A job must exist before usage links to it, so the "record landed between the two reads" case needs a test.
Size reason: Removes about 200 lines, but tests name both producers (`tests/test_phase66_undetermined_outcome.py`) and must change.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:4714
>             precheck_cmd_output=$("${precheck_jobs_cmd[@]}" 2>&1) && precheck_cmd_exit=0 || precheck_cmd_exit=$?
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5730
>             jobs_cmd_output=$("${jobs_cmd[@]}" 2>&1) && jobs_cmd_exit=0 || jobs_cmd_exit=$?
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:4590
> def _clamp_bytes(value, limit):
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5576
> def _clamp_bytes(value, limit):

### A-hermes-revenium-01-skill-10: The list of existing labels shown to the model is cut mid-word at 1,024 characters, silently
- kind: Improvement
- type: Failure handling
- payoff: Fewer defects
- bucket: Planned project
- benefit: Medium
- risk: Medium
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:759; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5378
- occurrences: 2, counted by `grep -n "labels_block\[:1024\]" skills/revenium/plugins/revenium-classifier/classifier.py`
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
Cost today: The product's core promise is that the same kind of work gets the same label. The label list grows without a cap, but the model sees only the first 1,024 characters, roughly 45 labels of typical length. Labels past that point cannot be reused, so the model can invent near-duplicates and reports split one activity across several names. The last visible label may be half a word. Nothing is logged. The newer role lists stop at a whole entry, and the configured rate-card list also logs how many it left out.
Proposed change: Use one helper for all prompt vocabularies that adds whole entries until the budget is reached and logs offered and omitted counts, as the rate-card list already does. Then check how large the lists are on real hosts and set the budget from that.
Risk reason: Prompt text changes, so labels can shift for hosts with long lists; no change for short ones. The cut and the silence are confirmed. That real lists pass the limit, and that labels then fragment, is inferred.
Size reason: One file, one helper, a few tests.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:759
>     if len(labels_block) > 1024:
>         labels_block = labels_block[:1024] + " ... [truncated]"
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5376
>     # Cap the labels block at ~1 KB so the taxonomy growing to dozens of labels
>     # does not blow out the prompt size.
>     if len(labels_block) > 1024:
>         labels_block = labels_block[:1024] + " ... [truncated]"

### A-hermes-revenium-01-skill-11: The outcome-metrics stage asks Revenium for every job type's settings every minute, even with nothing to send
- kind: Improvement
- type: Wasteful patterns
- payoff: Lower running cost
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:298; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:341; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:134; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:183
- occurrences: 1 request per distinct reportable job type per minute per profile, counted by reading the loop at lines 335 to 351; the only cache is a temporary directory deleted at exit
- heat: 7; authors: John D'Emic
- under way: none
- linear: none known
Cost today: An install with 20 reportable job types makes 20 requests a minute, about 28,800 a day, to learn nothing new. The budget check, by contrast, is held to 2 requests per run by a test. This traffic can also use up the rate limit that real sends need. A job type with an incompatible contract writes the same warning every minute, forever.
Proposed change: Build the list of types only from jobs whose metrics are not yet fully recorded in the ledger, so a quiet install makes no requests. Do not decide by metric name, because the existing comment explains that the name must be resolved first. Gate the incompatible-contract warning with the repo's once-only flag pattern. Add a test that a second run with nothing new makes no requests.
Risk reason: What is sent does not change, provided a job with only some of its metrics recorded still counts as pending. A dedicated test file covers this stage.
Size reason: One script and its test file.
Evidence:
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:298
>   econ_cache_dir="$(mktemp -d 2>/dev/null || echo "/tmp/revenium-econ-cache.$$")"
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:341
>     resolved="$(ensure_economics_contract "${t}")"
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:134
>   out="$(revenium jobs types economics get "${job_type}" --output json 2>&1)"
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:183
>       warn "outcome-metrics: skipping job_type=${job_type} -- $(printf '%s' "${verdict}" | cut -f2-)"

### A-hermes-revenium-01-skill-12: Three modules, 1,008 lines, are installed on every customer host but nothing shipped ever loads them
- kind: Improvement
- type: Dead weight
- payoff: Smaller surface
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/impact_study.py:55; hermes-revenium:skills/revenium/plugins/revenium-classifier/reporting.py:30; hermes-revenium:skills/revenium/plugins/revenium-classifier/cohort_impact.py:1; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:4925
- occurrences: 3 modules, counted by `grep -rnE "^\s*(from|import) .*(impact_study|cohort_impact|reporting)|_load.*(impact_study|cohort_impact|reporting)" skills --include=*.py --include=*.sh` (no output) and `wc -l` (410 + 340 + 258)
- heat: 11 (per-file commits summed: classifier.py 9, reporting.py 1, cohort_impact.py 1, impact_study.py 0); authors: John D'Emic
- under way: none
- linear: none known
Cost today: Two files say themselves that nothing uses them, and the third is a registry with no caller. They are design contracts exercised only by tests, yet they ship as product code. They hold further copies of shared helpers, and every reader has to work out that they are inert.
Proposed change: Move the three files to a contracts folder under `tests/`, update the tests and records that name their path, and leave the "nothing imports this" guard in place. Also delete the retired recent-marker check in the classifier, whose own description says it has no production caller, with the test assertions that pin only it.
Risk reason: No runtime path changes. File-inventory tests cover the layout. No customer document found describes them as something to import; confirm that before moving.
Size reason: Three moves, one function removal and edits to about seven test files.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/impact_study.py:55
> NOTHING IN THE SHIPPED SKILL IMPORTS THIS MODULE, and that is deliberate --
> hermes-revenium:skills/revenium/plugins/revenium-classifier/reporting.py:30
> WHAT THIS IS NOT. There is NO live adapter, and nothing in the shipped
> skill calls through this module at runtime -- state that plainly, because
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:4925
>     no production caller as of Phase 29."""

### A-hermes-revenium-01-skill-13: When Revenium is down, an agent that was stopped for overspending is quietly allowed to spend again
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Planned project
- benefit: High
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/guardrail-check.sh:118; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:127; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:171; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:366; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:425
- occurrences: 1, counted by `grep -n "enforcement-rules get" skills/revenium/scripts/guardrail-check.sh | grep ENFORCEMENT_JSON=`
- heat: 2; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Serious
Cost today: The budget stop, the main promise of this product, switches itself off during any Revenium outage, expired key or rate limit. The status file still shows a fresh check time and nothing is logged. When service returns, the agent is stopped again and the operator gets a second "budget exceeded" message. The docs promise that a halt never clears by itself.
Proposed change: Keep the exit status of the fetch. If the call failed, or the answer is not JSON containing a list of rules, log once and leave the existing status file untouched. Narrow the "empty team" exception too: its pattern (`"error"` followed by `EOF`) can also match a dropped connection, so it must not clear an existing halt when rules are configured. Give the test stub a way to fail this call and add outage tests. Separately, decide and document whether a new budget period should release a halt, because the code does that today.
Risk reason: Changes behaviour only in failure cases, in the direction the code comment already asks for. An existing halt would persist through an outage until `clear-halt.sh` or a good answer. No test found makes this call fail with a non-EOF error.
Size reason: One script and a few tests.
Failure scenario: Autonomous mode is on, rule A is over its limit, and the status file says `halted: true`. The next minute's `enforcement-rules get` returns a 503, times out or gets a 401. The exit status is discarded, the parse error is swallowed and the rule list is empty, so nothing counts as blocked. The file is rewritten with `halted: false`, no rules and a new `lastChecked`. Both hooks then allow model and tool calls while the budget is still exceeded.
Evidence:
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:118
> ENFORCEMENT_JSON=$(revenium guardrails enforcement-rules get "${TEAM_ID}" --output json 2>"${CLI_STDERR_TMP}") || true
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:123
> # reads the log. Do not widen the pattern beyond '"error".*EOF': matching any
> # error would turn a real API outage into a confident "no rules are breached"
> # and enforcement would stop halting while the status file looked healthy.
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:169
> api_rules = []
> try:
>     api_rules = json.loads(enforcement_json).get('rules', [])
> except Exception:
>     pass
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:366
> new_halted = autonomous and any_blocked
> hermes-revenium:docs/how-it-works.md:255
> Notifications fire only on entering a halt. Halts never clear automatically.

### A-hermes-revenium-01-skill-14: Sessions reported in several steps under-report their cost and cached tokens
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Planned project
- benefit: High
- risk: High
- size: Medium
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:5107; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5113; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5114; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5179; hermes-revenium:skills/revenium/scripts/hermes-report.sh:2156
- occurrences: 5 scaled columns (input, output, cache read, cache write, cost), counted by `grep -n '\* \${ratio}\|cost \* (curr - prev)' skills/revenium/scripts/hermes-report.sh`
- heat: 16; authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: When a session grows, the reporter does not send "cost now minus cost last time". It sends the total cost multiplied by the share of new tokens. As a conversation gets longer, each step re-reads more cached text, so cost rises faster than new tokens and part of it is never reported. The longer the session and the more often it is reported, the bigger the gap. Budgets fed by these rows trip late. The background-usage step in the same file already does this correctly by subtraction.
Proposed change: Store the last-sent cumulative value of each column per session in a small side file and send exact differences, as the auxiliary pass does. Leave the ledger line as it is, because its shape is a contract. If a session has no stored values, as on the first tick after upgrade, use today's ratio once. CLAUDE.md describes the scaling as current behaviour, so update that paragraph in the same change.
Risk reason: Changes the money and token figures customers see, usually upward.
Size reason: One new state file declared in common.sh, the delta block, crash ordering against the ledger, and the tests that assume the ratio.
Failure scenario: Tick 1 sees input plus output of 10,000, cache read 0 and cost $0.10, and ships all of it. Tick 2 sees input plus output of 12,000, cache read 2,000,000 and cost $0.80. The ratio is 2,000/12,000 = 0.166667, so it ships cache read of about 333,333 and cost $0.133333. The session total in Revenium is $0.233 instead of $0.80, and 333,333 cached tokens instead of 2,000,000. Worked from the code, not checked against a live tenant.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5107
>     print(f'{(curr - prev) / curr:.6f}')
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5113
>       delta_cache_read=$(python3 -c "print(max(0, int(${cache_read} * ${ratio})))" 2>/dev/null)
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5179
>     print(f'{cost * (curr - prev) / curr:.6f}')
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:2156
>         delta_cr = max(0, cur_cr - prev_cr)

### A-hermes-revenium-01-skill-15: On hosts with roughly a thousand sessions or more, the safety holds silently switch off
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: High
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:3032; hermes-revenium:skills/revenium/scripts/hermes-report.sh:3552; hermes-revenium:skills/revenium/scripts/hermes-report.sh:1975; hermes-revenium:skills/revenium/scripts/hermes-report.sh:2226; hermes-revenium:skills/revenium/scripts/hermes-report.sh:1623; hermes-revenium:skills/revenium/scripts/hermes-report.sh:1722
- occurrences: 4 growing lists passed as one environment value, counted by `grep -nE '^    (SESSIONS|EXISTING_CTX|AUX_SESSION_CTX)="|^      OWNED_SIDS="' skills/revenium/scripts/hermes-report.sh`
- heat: 16; authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: The reporter hands its full list of past sessions to a helper in a way Linux limits to 128 KB. A long-used install passes that limit, the helper cannot start, and the error is hidden. The code then sends everything at once instead of waiting for the agent's work to be labelled. That spend is recorded with no activity and no job, for good, so job costs look too low and return on investment too high. The background-usage step uses the same method and sends nothing at all once its list is too long.
Proposed change: Pass each list through a temporary file or file descriptor, as `_memo_build_plan` already does for this same session list a few hundred lines later. Log a warning if the filter fails, rather than silently continuing unfiltered. Add a test with a few thousand sessions.
Risk reason: Only how data reaches the helper changes; the filter logic does not.
Size reason: Four call sites, one existing pattern to copy, one test.
Failure scenario: Linux host whose state.db holds 2,000 sessions with tokens; the session query has no time limit. A typical row is about 147 bytes, so `sessions` is about 290 KB, over the 131,072-byte cap on a single environment string (reached at about 900 rows). `python3` fails to start with "Argument list too long", which `2>/dev/null` hides, and `|| filtered_sessions="${sessions}"` returns the unfiltered list. A session two minutes into its first turn, with no marker and no `.ready` sentinel, ships as `unclassified` with no job link, and that cannot be repaired later. The limit was confirmed in this container: a 131,000-byte value starts and a 131,072-byte value fails. macOS has a higher limit (about 1 MB in total), reached at roughly 7,000 sessions.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:3032
>     SESSIONS="${sessions}" \
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:3042
>     python3 - <<'PY' 2>/dev/null
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:3552
>   ) || filtered_sessions="${sessions}"
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:1975
>     AUX_SESSION_CTX="${session_ctx}" \

### A-hermes-revenium-01-skill-16: The plugin tells customers to run a command to switch on blocking, and that command always fails
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: High
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/revenium_hermes/plugin.py:316; hermes-revenium:skills/revenium/revenium_hermes/plugin.py:346; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:339
- occurrences: 1, counted by `grep -n "with the same limits" skills/revenium/revenium_hermes/plugin.py`
- heat: 7 (per-file commits summed: plugin.py 4, setup-guardrails.sh 3); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: A customer who creates a budget first and wants blocking afterwards follows our printed instruction, gets an error, and the budget still blocks nothing. The remaining ways are recreating the rule or editing a file by hand.
Proposed change: When `--autonomous` is given and `ruleIds` is already set, write the switch without running setup, and say so. Better still, accept `hermes revenium budgets --autonomous` with no limits at all, since the limits are not used.
Risk reason: It only makes a documented command work. The existing test checks that the text is printed, not that following it works.
Size reason: One method and one test using the real setup script.
Failure scenario: Run `hermes revenium budgets --hard-limit 50 --period MONTHLY`. The rule is created and the plugin prints "Run `hermes revenium budgets --autonomous` with the same limits". Run `hermes revenium budgets --autonomous --hard-limit 50 --period MONTHLY`. The setup script sees existing rules, prints "refusing to create duplicate" and exits 1; the plugin returns before writing `autonomousMode`. Spend passes 50 and no tool call is blocked.
Evidence:
> hermes-revenium:skills/revenium/revenium_hermes/plugin.py:345
>             print("The rules exist, but tool calls are not blocked until autonomousMode is on. "
>                   "Run `hermes revenium budgets --autonomous` with the same limits to switch it on.")
> hermes-revenium:skills/revenium/revenium_hermes/plugin.py:316
>         if code != 0 or outcome != SETUP_COMPLETED:
>             return code
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:338
>   if [[ "${RULE_IDS}" == "nonempty" ]]; then
>     error "ruleIds already populated; refusing to create duplicate. Use --interactive to update/recreate."
>     exit 1

### A-hermes-revenium-01-skill-17: Budget setup can silently keep an old limit and still report that it created the rule
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: High
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:409; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:414; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:956; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1079
- occurrences: 2 adopt branches (one match, several matches) in one function used by all three modes
- heat: 3; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: A customer asks for a 50 limit and is told setup worked, while the active limit is still 500 or the rule only observes. Installation docs do say to check the limit and mode of reused rules, but the tool that knows both numbers never shows them.
Proposed change: Have the matcher also return the existing limit and shadow flag. If they equal the request, adopt silently. If they differ, stop in non-interactive mode with both values printed, and ask in interactive mode. Print "Reusing" instead of "Created" in interactive mode, as default mode already does. In the recreate flow, stop when a delete fails instead of ignoring it.
Risk reason: It touches budget limits, and scripted installs that relied on silent adoption would see a new error. The dedup tests cover adoption but not a differing limit.
Size reason: One script and three tests.
Failure scenario: The account already has a monthly rule for agent Hermes with hard limit 500, from an earlier install. On a rebuilt host the customer runs `install.sh --hard-limit 50 --period MONTHLY`. The script matches on filter, period and grouping only, adopts the 500 rule and exits 0. The same happens on reconfigure: choosing `r` when the delete call fails (error ignored), then entering 50, re-adopts the old rule, and the final line reads "Created 1 rule(s)".
Evidence:
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:409
>   if [[ "${existing_count}" -eq 1 ]]; then
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:414
>     RULE_ID="${existing_id}"
>     RULE_EXIT=0
>     RULE_REUSED=true
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:956
>               revenium guardrails budget-rules delete "${rid}" --yes >/dev/null 2>&1 || true
>               info "Deleted existing rule ${rid}"
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1079
>   echo "Created ${rule_count} rule(s). config.json updated. ruleIds=${new_rule_ids_json}"

### A-hermes-revenium-01-skill-18: Reconfiguring a budget deletes the old rule before asking for the new limit, so a typo leaves no budget at all
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: High
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:956; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:995; hermes-revenium:skills/revenium/scripts/install.sh:453
- occurrences: 1 live delete call (2 further hits only print advice), counted by `grep -n "budget-rules delete" skills/revenium/scripts/setup-guardrails.sh`
- heat: 6 (per-file commits summed: setup-guardrails.sh 3, install.sh 3); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: A customer changing a limit can end up with none. The local config still lists the deleted rule, so re-running the installer says budgets are "already configured".
Proposed change: Collect and validate all answers first. Then create the new rule, save its id and delete the old one last. Creating first needs the duplicate matcher to ignore the ids being replaced. At minimum, clear `ruleIds` in config.json after a successful delete so a re-run sees the gap.
Risk reason: It changes the order of live budget changes; for a moment both rules exist, which is the safe direction. No test was found that drives the recreate path.
Size reason: One script and two tests.
Failure scenario: `setup-guardrails.sh --interactive` with an existing rule. The operator picks `r`, then types `$50` three times (the check accepts digits only), presses Ctrl-C at the prompt, or the create call fails. The old rule is already gone in Revenium, the script exits non-zero, and config.json still holds the deleted id. No budget rule remains, and `install.sh` skips rule creation because `ruleIds` is not empty.
Evidence:
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:956
>               revenium guardrails budget-rules delete "${rid}" --yes >/dev/null 2>&1 || true
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:995
>     error "Too many invalid inputs for hard-limit."
>     exit 1
> hermes-revenium:skills/revenium/scripts/install.sh:453
> elif rules_already_configured; then
>   step "Guardrail budget rules already configured — skipping"
>   ok "config.json already has ruleIds (run setup-guardrails.sh --interactive to change)"

### A-hermes-revenium-01-skill-19: Each blocked tool call during a budget stop creates another fake cancelled job in Revenium
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:181; hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:198; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5685; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5694
- occurrences: 1 writer, counted by `grep -rn 'guardrail-halt-" +' skills`
- heat: 18 (per-file commits summed: hermes-report.sh 16, pre_tool_call.sh 2); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: Job counts and cancellation rates in Revenium are inflated by exactly the sessions that hit a budget. One interrupted piece of work appears as several cancelled jobs, each named "Arc interrupted by guardrail halt". Their ids carry only 65,536 possible values, so on a busy team two unrelated stops can also share one job.
Proposed change: While reading the session's marker file, note whether a halt marker already exists for this stop, and write only one per session per stop. Build the id from the session and the halt time so repeats give the same id, and keep the `guardrail-halt-` prefix, which other code matches on.
Risk reason: Internal marker only; the prefix and record shape stay the same. Existing tests cover a single blocked call, not repeats. Past extra jobs are not repaired.
Size reason: One hook and one test.
Failure scenario: A root session that already has a task marker is halted. The model issues three tool calls in one turn and each is blocked. The hook appends three job records with three random ids. The reporter creates a job for each id not yet in its ledger and closes it as CANCELLED, so Revenium shows three cancelled jobs for one interruption.
Evidence:
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:181
>                     if rec.get("kind") in ("task", "job", None):
>                         arc_in_progress = True
>                         break
> hermes-revenium:skills/revenium/scripts/pre_tool_call.sh:198
>     "agentic_job_id": "guardrail-halt-" + secrets.token_hex(2),
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5685
>             job_outcome_queue+=("${clean_job_id}|${job_status_raw}|${job_env_source}|${job_marker_ts}|${job_failure_reason}|${sid}|${job_type}")
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5694
>               revenium jobs create

### A-hermes-revenium-01-skill-20: A stray comma in the config file stops budget checks every minute
- kind: Bug
- type: Duplication that has drifted
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/guardrail-check.sh:79; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:97; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:274; hermes-revenium:skills/revenium/scripts/plugin-status.sh:97
- occurrences: 3 definitions of the same reader, counted by `grep -n 'read_config_field()' skills/revenium/scripts/*.sh`; 2 of them crash on bad JSON
- heat: 7 (per-file commits summed: setup-guardrails.sh 3, guardrail-check.sh 2, plugin-status.sh 2); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: Customers are told to edit this config file by hand, for example to add a notification channel. One stray comma makes the budget check die every minute before it updates the budget status, so limits stop being evaluated. The only sign is a Python traceback in a log. The health check, with its own copy of the same reader, tolerates the same file.
Proposed change: Move one `read_config_field` into common.sh with the list and boolean handling of the setup copy, and make malformed JSON an explicit outcome: return empty and log one rate-limited warning naming the file. Then decide on purpose what the budget check does (keep the last status and warn, or evaluate without the optional fields), and show the malformed file in diagnose.sh.
Risk reason: It changes what the budget check does with a broken config, so that choice needs a test. No data shape changes.
Size reason: Four files and one test.
Failure scenario: Autonomous mode is on and spend is under the limit. The operator adds `notifyChannel` and leaves a trailing comma in config.json. The next check reads `ruleIds` as an empty list through its guarded reader, then `read_config_field autonomousMode` raises, and `set -e` ends the script before the status file is written. The file keeps saying `halted: false`, spend passes the limit, and no hook blocks anything.
Evidence:
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:79
> val = json.load(open(os.environ['CONFIG_FILE'])).get(os.environ['KEY'], '')
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:97
> # (E) Read scalar config fields.
> hermes-revenium:skills/revenium/scripts/plugin-status.sh:96
> try:
>     val = json.load(open(os.environ['CONFIG_FILE'])).get(os.environ['KEY'], '')
> except Exception:
>     val = ''

### A-hermes-revenium-01-skill-21: The rate card asks for an hourly rate, then books that rate as the value of the whole job
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Planned project
- benefit: High
- risk: High
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/valuation.py:429; hermes-revenium:skills/revenium/plugins/revenium-classifier/valuation.py:358; hermes-revenium:skills/revenium/references/config-schema.md:145
- occurrences: 1 calculation, counted by `grep -n '"estimated_value": round(amount, 2),' skills/revenium/plugins/revenium-classifier/valuation.py`
- heat: 12 (per-file commits summed: config-schema.md 11, valuation.py 1); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Serious
Cost today: A customer who enters approved hourly rates, as the documentation asks, sees every job for that role valued at one hour's pay however long the work would have taken. The figure is labelled "customer configured", the more trusted label.
Proposed change: Decide which meaning is intended. If hourly, multiply by the assessed hours, bump the fixture version and tell existing users. If it is a flat amount per job, reword the documentation and code comment to say "amount per job", never "hourly rate", and consider an explicit unit field.
Risk reason: Money, and a setting customers configure. Existing tests pin the flat amount. The same documentation line also says the amount is not multiplied, so flat may be deliberate; the defect is then the instruction to enter an hourly rate. That uncertainty is why this is PLAUSIBLE.
Size reason: One line or one paragraph, plus tests and a note to users.
Failure scenario: The card is {"backend_engineer": 150}, entered as the approved hourly rate, and the rate card valuation is selected. A job is assessed as saving 10 hours in that role. The recorded value is 150, not 1,500.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/valuation.py:428
>         return {
>             "estimated_value": round(amount, 2),
>             "currency": a.get("currency"),
>         }
> hermes-revenium:skills/revenium/plugins/revenium-classifier/valuation.py:358
> # establishes an approved RATE, not actual hours worked -- the hours side
> # of the arithmetic still comes from the resolved evaluator's own
> # assumptions, unchanged by this fixture.
> hermes-revenium:skills/revenium/references/config-schema.md:145
> Map each role to its approved hourly rate. With `boundaries.valuation` set to `"rate_card_valuation_fixture"`, a match on `assumptions.inferred_role` (e.g. `"backend_engineer"`) uses the amount itself as the value. The record keeps the hours assumption but does not multiply by it. The evidence class is `CUSTOMER_CONFIGURED`.

### A-hermes-revenium-01-skill-22: Installing the hooks breaks the customer's Hermes config when they already have a hook of their own in the common unindented list style
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Quick win
- benefit: High
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/install-hooks.sh:295; hermes-revenium:skills/revenium/scripts/install-hooks.sh:300; hermes-revenium:skills/revenium/scripts/install-plugin.sh:188
- occurrences: 1 function, used for all three hook events
- heat: 2 (install-plugin.sh 2, which received the twin fix; install-hooks.sh 0); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: The customer's Hermes profile may not start after installing our hooks. The same class of damage stopped every worker on one host in October.
Proposed change: Copy the indentation rule from install-plugin.sh now: indent the new item like the first existing item under that key. Add the unindented and comment-first shapes to the hook tests. finding 05 is the lasting fix.
Risk reason: It changes what is written to a customer file, but only for shapes that break today.
Size reason: One function and two tests.
Failure scenario: config.yaml holds `hooks:`, then `  pre_tool_call:`, then `  - command: /opt/acme/guard.sh` with the dash level with the key, which is how yaml.safe_dump writes lists. `install-hooks.sh` inserts `    - command: .../pre_tool_call.sh` above it. The list now mixes two indentations and parsing fails with "expected <block end>, but found '-'" (reproduced in memory with the script's own function). Per the comment in install-plugin.sh, Hermes then refuses to start on the file.
Evidence:
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:295
>     item_indent = key_indent + "  "
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:300
>     insert_at = km.end() + 1  # just past the event-key line's newline
>     return hooks_text[:insert_at] + entry + hooks_text[insert_at:]
> hermes-revenium:skills/revenium/scripts/install-plugin.sh:188
> # PyYAML's default dump style and what a config rewritten by yaml.safe_dump

### A-hermes-revenium-01-skill-23: The hook uninstaller can leave our hooks in place, and can remove the customer's own hooks
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Quick win
- benefit: High
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:13; hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:56; hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:99
- occurrences: 3 separate failures in one script
- heat: 0 (no commits in 90 days); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: A customer who uninstalls can be told there is nothing to remove while budget blocking keeps running, or can silently lose a safety hook they wrote themselves.
Proposed change: Decide by the command path, not by the comment line. Match the full `revenium/scripts/<event>.sh` ending, as ownership.py does. Treat a list item at the key's own indentation as a child of that key. Add a test for each case.
Risk reason: It edits a customer file. Existing tests cover the simple install-then-uninstall round trip only.
Size reason: One script and three tests.
Failure scenario: (1) A tool rewrites config.yaml with yaml.safe_dump, which drops comments. `uninstall-hooks.sh` finds no tag comment, prints "No Revenium hooks found" and exits 0 with all three hooks still registered. (2) The customer has `- command: /opt/acme/scripts/pre_tool_call.sh`; uninstalling ours deletes theirs too. (3) Our hook and `/opt/acme/guard.sh` sit under one key in the unindented style; the script removes ours, wrongly decides the key is empty and deletes the key line, so the customer's guard is no longer attached to any event. Cases 2 and 3 were reproduced in memory with the script's own functions.
Evidence:
> hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:13
> if ! grep -q "${HOOK_TAG}" "${HOOKS_CONFIG_FILE}" 2>/dev/null; then
> hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:55
>         if (re.match(r"^\s+-\s+command:", line)
>                 and re.search(r"scripts/(pre_llm_call|pre_tool_call|post_tool_call)\.sh\b", line)):
> hermes-revenium:skills/revenium/scripts/uninstall-hooks.sh:99
>             if next_indent <= indent:

### A-hermes-revenium-01-skill-24: An agent name or home path with a space makes the minute job fail every time while the installer reports success
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/install-cron.sh:140; hermes-revenium:skills/revenium/scripts/install-cron.sh:141
- occurrences: 1 line template, with unquoted values that come from the environment or paths
- heat: 0 (no commits in 90 days); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: Nothing is metered and no budget is checked, but the installer prints a green tick.
Proposed change: Single-quote every value in the generated crontab line, and escape `%`, which cron treats as a newline. Keep simple values unquoted so existing lines stay identical. The orphan check in the same script splits on spaces and needs the same care.
Risk reason: The crontab line is visible to customers; values without special characters would not change.
Size reason: One function and two tests.
Failure scenario: `REVENIUM_AGENT_NAME="Support Bot" bash install.sh ...`. The crontab line contains `REVENIUM_AGENT_NAME=Support Bot REVENIUM_CRON_SETTLE_SECONDS=600 ... bash .../cron.sh`. Each minute the shell sets the name to `Support` and tries to run a program called `Bot`. cron.sh never starts, so no usage ships and guardrail-status.json is never written.
Evidence:
> hermes-revenium:skills/revenium/scripts/install-cron.sh:140
>   printf '%s HERMES_HOME=%s REVENIUM_STATE_DIR=%s REVENIUM_AGENT_NAME=%s REVENIUM_CRON_SETTLE_SECONDS=%s %sPATH=%s bash %s >> %s 2>&1 %s' \
>     "${CRON_SCHEDULE}" "${home}" "${state_dir}" "${agent}" \
>     "${REVENIUM_CRON_SETTLE_SECONDS}" "${LOOP_ENV}" "${CRON_PATH}" \
>     "${CRON_SCRIPT}" "${logfile}" "${marker}"

### A-hermes-revenium-01-skill-25: The classifier health check calls a working classifier broken when one gateway serves several profiles
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/plugin-status.sh:284; hermes-revenium:skills/revenium/scripts/plugin-status.sh:353; hermes-revenium:skills/revenium/scripts/plugin-status.sh:378; hermes-revenium:skills/revenium/scripts/plugin-status.sh:546; hermes-revenium:skills/revenium/scripts/hermes-report.sh:3153
- occurrences: 1 of 2 session checks ignores the owning profile, counted by `grep -n "ready_dir_for\|has_marker = " skills/revenium/scripts/plugin-status.sh`
- heat: 18 (per-file commits summed: hermes-report.sh 16, plugin-status.sh 2); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: Operators of multi-profile gateways get false "classifier not firing" alerts. The usage reporter trusts this verdict. While it says unhealthy, the reporter stops waiting for classification, so spend ships without its task type or job and cannot be linked later. Job costs come out too low and return on investment too high.
Proposed change: Resolve each session's markers directory with the resolver this script already loads, as the ended-session check above it does. Add a test with one state database and all recent turns in a named profile.
Risk reason: Affects a health verdict only; single-profile hosts resolve to the same directory as today.
Size reason: A few lines and one test.
Failure scenario: One gateway serves profiles `default` and `ent` from one state database. In the last 20 minutes only `ent` sessions had turns, at least one session's first reply in that window is over 10 minutes old, and all have markers under the `ent` profile's directory. The check looks only in the default directory and finds no markers, so it writes `liveness: stalled` and `healthy: false`. The reporter requires `healthy` to be true for its hold, so a long first turn now ships unclassified and unlinked.
Evidence:
> hermes-revenium:skills/revenium/scripts/plugin-status.sh:284
>     rd = ready_dir_for(sid)
> hermes-revenium:skills/revenium/scripts/plugin-status.sh:353
>         has_marker = bool(process_markers_dir) and (
>             Path(process_markers_dir) / (str(sid_row) + '.jsonl')).exists()
> hermes-revenium:skills/revenium/scripts/plugin-status.sh:378
> turns_without_markers = settled_turn_sessions > 0 and sessions_with_marker == 0
> hermes-revenium:skills/revenium/scripts/plugin-status.sh:546
>     healthy = registered and liveness != 'stalled'
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:3153
>                 and doc.get('healthy') is True

### A-hermes-revenium-01-skill-26: Job detection throws away a valid answer if the model adds a sentence before or after it
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1598; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1773
- occurrences: 2 parsers that differ, counted by `grep -nE "def _parse_(job_array|assessment_object)" skills/revenium/plugins/revenium-classifier/classifier.py`
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: The session gets no job, so its cost is not linked to any outcome and its value is missing. Nothing is logged. The value-estimate parser accepts such answers, so the two have drifted.
Proposed change: Share one extraction helper that strips code fences and then takes the outermost array or object. Use it for job detection, the unfinished-job re-check and the value estimate. Log one shortened warning when an answer still cannot be used, as the re-check already does.
Risk reason: Accepts more answers and rejects none accepted today. Each job is still validated afterwards.
Size reason: One helper, two call sites and parser tests.
Failure scenario: The model replies "Here is the JSON array:" followed by a correct one-job array. The whole text is parsed, parsing fails, an empty list comes back and no job is written or logged.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1598
>         parsed = json.loads(text)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1604
>     except Exception:
>         return []
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1773
>     start = text.find("{")
>     end = text.rfind("}")

### A-hermes-revenium-01-skill-27: One typo in a label file erases the customer's whole learned vocabulary
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5517; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:4789
- occurrences: 2, counted by `grep -n 'data = {"labels": {}}' skills/revenium/plugins/revenium-classifier/classifier.py`; the role file rebuilds the same way, by its documented design
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Serious
Cost today: The label files hold months of learned names plus descriptions a customer can curate. If a file cannot be read or parsed when the next session is classified, it is replaced with a file holding one label. Nothing is logged and no copy is kept, and later sessions invent new names for old work.
Proposed change: Put the read, change and replace steps for all three vocabulary files in one helper. Start fresh only when the file is missing. On a parse error, rename the bad file aside with a timestamp, log one warning and then continue. On a read error, skip the write.
Risk reason: Only the error path changes. Labels still work when the file is damaged.
Size reason: One helper replacing three near-copies, plus tests.
Failure scenario: An operator adds a description to the live task label file and leaves a trailing comma. The next session is labelled `api_refactor`. Parsing fails and the file is rewritten with `api_refactor` as its only label.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5514
>                 try:
>                     data = json.loads(taxonomy_file.read_text(encoding="utf-8"))
>                 except Exception:
>                     data = {"labels": {}}
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:4786
>                 try:
>                     data = json.loads(job_taxonomy_file.read_text(encoding="utf-8"))
>                 except Exception:
>                     data = {"labels": {}}

### A-hermes-revenium-01-skill-28: On a slow model provider, one piece of work can become two jobs, each with its own value
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Planned project
- benefit: High
- risk: Medium
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6863; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6910; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:2080
- occurrences: 1 check-then-write gap, found by reading the gate and the write that follows it
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Serious
Cost today: The same completed work can be reported twice with an estimated value on each, overstating the return shown to the customer.
Proposed change: Hold one in-process lock per session around the whole classification run, so a second trigger waits for the first or skips. As a backstop, re-check for an existing job marker under the marker file's lock just before appending. The queue in finding 06 would also solve this.
Risk reason: Affects how many jobs are created. Tests cover sequential triggers; none was found for overlapping ones. PLAUSIBLE because the host's 30 second "abandoned, not killed" behaviour is taken from this repo's comments.
Size reason: One file and a two-thread test.
Failure scenario: The first turn ends. The label call takes 15 s and job detection starts. The value estimate is still running at 30 s, so the host stops waiting while the work continues. The session ends, the session-end hook sees no job marker and starts job detection again. Both runs finish. Each appends a fresh random suffix, so the file holds two different job ids for one piece of work, and the reporter creates and closes both.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6863
>                 and not _job_marker_exists(session_id, paths=p)  # skip if job already written (T-13-07 / D-08)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6910
>                         jobs = await _infer_jobs_via_llm(transcript, job_labels)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:2080
>     aid = agentic_job_id.strip() + "_" + secrets.token_hex(2)

### A-hermes-revenium-01-skill-29: A failed job report can be recorded as sent because its text contains "conflict" or "409"
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/scripts/hermes-report.sh:4720; hermes-revenium:skills/revenium/scripts/hermes-report.sh:5737; hermes-revenium:skills/revenium/scripts/hermes-report.sh:7928
- occurrences: 3, counted by `grep -rn '409\\|already' skills --include=*.sh`
- heat: 16; authors: John D'Emic, Jason Cumberland
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Serious
Cost today: When Revenium says a job already exists, the reporter rightly treats that as done. But it decides by looking for the words "conflict" or "409" anywhere in the error text. A network failure on a job about resolving merge conflicts can look like "already exists". The job's result and value are then marked as sent, never retried, and missing from the customer's reports.
Proposed change: Put the check in one common.sh helper used by all three sites. Remove the job id and name from the text first, then match only a status shape such as `HTTP 409`, `status 409` or `already exists`. Capture the CLI's real duplicate message and pin it in a test, so the pattern follows what the CLI prints.
Risk reason: If the new pattern is too narrow, a real duplicate is retried each tick and logged, which is visible and loses nothing.
Size reason: One helper, three call sites, one test table.
Failure scenario: Job id `resolve_merge_conflict_ab12`, status SUCCESS, with a value. `revenium jobs outcome` fails on a network timeout and prints an error containing the job id, for example in the request address. The exit code is non-zero, `grep -qi` matches "conflict", and the outcome is ledgered as sent. Every later tick skips it, so Revenium never gets the outcome. Not proven: the CLI is not installed here, so whether its error text includes the job id is inferred.
Evidence:
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:4720
>             elif echo "${precheck_cmd_output}" | grep -qi "409\|already.exist\|conflict"; then
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:5737
>             elif echo "${jobs_cmd_output}" | grep -qi "409\|already.exist\|conflict"; then
> hermes-revenium:skills/revenium/scripts/hermes-report.sh:7928
>       elif echo "${outcome_cmd_output}" | grep -qi "409\|already.exist\|conflict"; then

### A-hermes-revenium-01-skill-30: A delegated session gets a new classification on every trigger, so one piece of work ships as several rows
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6724; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6735
- occurrences: 1, counted by `grep -n "asyncio.to_thread(_write_marker_pair, session_id, parent_task, p)" skills/revenium/plugins/revenium-classifier/classifier.py`
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Moderate
Cost today: Work handed to a sub-agent can appear as two or three rows, each with part of the cost and the same duration. Totals stay correct, but call counts and average cost per call are wrong. This is the same kind of duplicate row the reporter was changed to stop producing.
Proposed change: Apply the "already classified" check before copying the parent's label, so a delegated session is labelled once. Add a test that fires all three hooks on one child session.
Risk reason: Fewer duplicate rows and unchanged totals. The current inheritance test fires a single hook, so it would still pass. The repeated write was read; which hooks the host fires for a child session is inferred.
Size reason: One condition and one test.
Failure scenario: The parent session already has a label. A child session finishes one turn, then turn-end, session-end and finalize all run before the next minute's report. Each writes a new pair with new ids. The reporter folds only the two halves of a pair, not separate pairs, so it splits the child's 90,000 tokens into three rows of 30,000.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6721
>         if root_sid != session_id:
>             parent_task = _read_latest_task_type(root_sid, paths=p)
>             if parent_task:
>                 await asyncio.to_thread(_write_marker_pair, session_id, parent_task, p)
>                 _persist_label_to_taxonomy(parent_task, paths=p)
>                 return
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6735
>         already_classified = _session_already_classified(session_id, paths=p)

### A-hermes-revenium-01-skill-31: A session with no detected job pays for a job-detection model call on every turn
- kind: Bug
- type: Wasteful patterns
- payoff: Lower running cost
- bucket: Quick win
- benefit: Medium
- risk: Medium
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6863; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6910; hermes-revenium:skills/revenium/plugins/revenium-classifier/__init__.py:281
- occurrences: 1, counted by `grep -n "not _job_marker_exists(session_id" skills/revenium/plugins/revenium-classifier/classifier.py`
- heat: 13 (per-file commits summed: classifier.py 9, __init__.py 4); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Moderate
Cost today: The documented promise is that turns after the first cost only a file read. When detection finds nothing usable, every later turn adds another model call, with up to 6,000 characters of transcript, paid by the customer and waited for by the user.
Proposed change: Remember per session that detection returned nothing and at what transcript size. On turn-end triggers, retry only after the transcript has grown materially, or up to a small fixed count. Always allow one attempt at session end so late work is still caught.
Risk reason: Detection may come later in chatty sessions, but the session-end attempt covers them. The "spend does not scale with turns" test uses only a stub that always returns a job. How often models return no job is not measured.
Size reason: One small in-memory record and two tests.
Failure scenario: In a 30-turn question-and-answer chat the model answers `[]`, or anything finding 26 rejects. No job marker is written, so all 30 turns make the job-detection call, each holding the reply for up to 20 seconds.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6863
>                 and not _job_marker_exists(session_id, paths=p)  # skip if job already written (T-13-07 / D-08)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6910
>                         jobs = await _infer_jobs_via_llm(transcript, job_labels)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/__init__.py:280
>     has their response. D-05 accepts this by choosing turn 1. Every
>     subsequent turn in the same session short-circuits on Task 1's
>     permanent latch and costs only a marker-file read. An evaluator answer

### A-hermes-revenium-01-skill-32: An empty model answer marks the session "unclassified" for good, with no log line
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5441; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5468; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6805
- occurrences: 1, found by reading the label path from call to write
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: A failed label call is retried because losing a label for the whole session was judged unacceptable. An empty answer carries no more information, yet it is treated as a final verdict. All the session's spend then lands in the "unclassified" bucket and support has no trace of why.
Proposed change: Treat an empty or whitespace-only answer like a failed call: write nothing, log it, and let the existing bounded retry handle it. Keep today's single "unclassified" for a real answer that fails validation.
Risk reason: Reuses a tested retry path whose limit still releases the session for reporting. The code path is confirmed; that a real provider returns empty text at this budget is inferred.
Size reason: One condition and one test.
Failure scenario: The customer's main model spends the 64-token answer budget on reasoning and returns empty text. The empty string is not the failure marker, so validation turns it into "unclassified" and writes it. Every later trigger sees the session as already classified.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5441
>             max_tokens=64,
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:5468
>     if not label:
>         return "unclassified"
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:6805
>             if raw_label == CLASSIFY_CALL_FAILED:

### A-hermes-revenium-01-skill-33: The two diagnostic reports hide the reason hooks are not firing, and one says it does not affect budgets
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/hooks-status.sh:72; hermes-revenium:skills/revenium/scripts/hooks-status.sh:90; hermes-revenium:skills/revenium/scripts/diagnose.sh:245; hermes-revenium:skills/revenium/scripts/diagnose.sh:250
- occurrences: 3 related faults in the same report path, found by reading
- heat: 2 (diagnose.sh 2, hooks-status.sh 0); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Moderate
Cost today: This is the report support asks customers to run. In the most common failure (hooks registered but never approved) it stops just before the cause, or names the wrong one, and states that only tool events are lost. Budget blocking through those hooks is lost too.
Proposed change: Remove the 25-line cut, or print the verdict first. Treat a missing `approvals.mode` as `manual`, as the script's own comment says. Correct the note to say that budget blocking also depends on approved hooks.
Risk reason: Text only; exit codes stay. A test feeds an explicit `mode: manual`; the missing-key case is not covered.
Size reason: Two scripts and one test.
Failure scenario: (1) Hooks registered, `approvals.mode: manual`, not approved, tools used in the last hour. `diagnose.sh` pipes the report through `head -25`, so the section ends at "but not firing. Most likely cause:" and the cause is cut off. (2) config.yaml has no `approvals:` block, the normal default. hooks-status.sh sets the mode to the word "default", skips the approval warning and advises restarting a process instead of approving the hooks.
Evidence:
> hermes-revenium:skills/revenium/scripts/hooks-status.sh:72
> mode = "default"
> hermes-revenium:skills/revenium/scripts/hooks-status.sh:90
> if [[ "${approvals_mode}" == "manual" ]] && [[ "${auto_accept}" != "true" ]]; then
> hermes-revenium:skills/revenium/scripts/diagnose.sh:245
>   REVENIUM_LOG_FILE=/dev/null bash "${SKILL_DIR}/scripts/hooks-status.sh" 2>&1 | head -25
> hermes-revenium:skills/revenium/scripts/diagnose.sh:250
> echo "NOTE: unapproved hooks cost you tool-events only, never completions."

### A-hermes-revenium-01-skill-34: The installer finishes with a success message when no budget rule was created
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:246; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:359; hermes-revenium:skills/revenium/scripts/install.sh:466; hermes-revenium:skills/revenium/scripts/install.sh:534
- occurrences: 2 exit-0 paths with no rule created outside `--auto`: missing CLI commands and lock held, found by reading
- heat: 6 (per-file commits summed: setup-guardrails.sh 3, install.sh 3); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: An unattended install with an old command-line tool exits 0 although the requested budget does not exist.
Proposed change: install.sh should use the outcome file that setup-guardrails.sh already supports (`REVENIUM_SETUP_OUTCOME_FILE`), as the native plugin does. Without `completed`, say plainly that no budget rule exists, and exit non-zero with `--non-interactive`.
Risk reason: Scripted installs on old tool versions would start to fail, which is the honest result. Exit codes of the setup script stay as they are.
Size reason: One script and one test.
Failure scenario: The `revenium` tool on the host predates `guardrails budget-rules`. CI runs `install.sh --non-interactive --grant all --hard-limit 5 --period DAILY`. The setup script prints an upgrade hint and exits 0. install.sh carries on, prints "Revenium skill installed and wired up." and exits 0. No rule exists and spend is not limited.
Evidence:
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:239
> if ! has_guardrails_cli; then
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:246
>     exit 0
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:358
>   warn "rules.lock held by concurrent setup-guardrails — skipping this run"
>   exit 0
> hermes-revenium:skills/revenium/scripts/install.sh:466
>   "${gr_cmd[@]}" || die "Guardrail rule creation failed — see the error above."
> hermes-revenium:skills/revenium/scripts/install.sh:534
> echo "✅ Revenium skill installed and wired up."

### A-hermes-revenium-01-skill-35: A misspelled profile is skipped while the fleet installer reports success
- kind: Bug
- type: Duplication that has drifted
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/install.sh:320; hermes-revenium:skills/revenium/scripts/install.sh:348; hermes-revenium:skills/revenium/scripts/install.sh:370; hermes-revenium:skills/revenium/scripts/install.sh:136; hermes-revenium:skills/revenium/scripts/install-hooks.sh:80; hermes-revenium:skills/revenium/scripts/install-cron.sh:165
- occurrences: 4 copies of the profile selection loop, counted by `grep -n 'SELECTED_PROFILES\[@\]}"; do' skills/revenium/scripts/*.sh`
- heat: 3 (install.sh 3, install-hooks.sh 0, install-cron.sh 0); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: An operator who mistypes one of several profile names gets a green tick. The profile they meant then runs with no budget protection or metering, and nobody was told. The selection loop is written four times and the copies have drifted: only one protects its list from child commands that read input.
Proposed change: Add `select_profile_homes <name>...` to common.sh. It prints the matching homes and fails, naming every requested profile that does not exist. Use it in all four loops, always on a separate file descriptor. Print the final success line only when every child succeeded.
Risk reason: The only visible change is an error where a typo used to be ignored. Cron fan-out has tests; hook fan-out has none, so add one.
Size reason: One helper, three scripts, two tests.
Failure scenario: Profiles `gtm` and `qa` exist. The operator runs `install.sh --profile gtm --profile qaa`. The loop wires gtm, never matches `qaa`, and `fleet_count` is 1, so the "no matching profiles" check passes. The script prints "Fleet install complete." and exits 0 with nothing said about `qaa`.
Evidence:
> hermes-revenium:skills/revenium/scripts/install.sh:324
>       for w in "${SELECTED_PROFILES[@]}"; do [[ "${w}" == "${pname}" ]] && want=true; done
>       ${want} || continue
> hermes-revenium:skills/revenium/scripts/install.sh:348
> 
> hermes-revenium:skills/revenium/scripts/install.sh:370
>   echo "✅ Fleet install complete."
> hermes-revenium:skills/revenium/scripts/install.sh:136
>     while IFS=$'\t' read -r pname phome <&3; do

### A-hermes-revenium-01-skill-36: Installing hooks for a named profile crashes on the bash that ships with macOS
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/scripts/install-hooks.sh:60; hermes-revenium:skills/revenium/scripts/install-hooks.sh:77; hermes-revenium:skills/revenium/scripts/install-cron.sh:271
- occurrences: 1, counted by `grep -nF '"${child_flags[@]}"' skills/revenium/scripts/install-hooks.sh`
- heat: 0 (no commits in 90 days); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Moderate
Cost today: On a stock Mac, a listed command stops with "unbound variable" and registers no hook, so that profile has no budget blocking. The workaround is to add another flag.
Proposed change: Use `${child_flags[@]+"${child_flags[@]}"}`, the guard the other installers already use, and add a fan-out test. Only a bash 3.2 run (finding 02) can prove it.
Risk reason: No change on newer bash. PLAUSIBLE because no bash 3.2 was available to run it, but install-cron.sh guards this exact case and says why.
Size reason: One line and one test.
Failure scenario: macOS with /bin/bash 3.2. `bash install-hooks.sh --profile gtm` or `--all-profiles`, with neither `--auto-accept` nor `--metering-only`. The flag array is empty, and under `set -u` bash 3.2 treats expanding it as an unset variable and exits before the first profile is wired.
Evidence:
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:60
>   child_flags=()
> hermes-revenium:skills/revenium/scripts/install-hooks.sh:77
>       bash "${BASH_SOURCE[0]}" "${child_flags[@]}" || rc=1
> hermes-revenium:skills/revenium/scripts/install-cron.sh:271
> # Guard the expansion — bash 3.2 (macOS) errors on "${empty[@]}" under set -u.

### A-hermes-revenium-01-skill-37: Clearing one budget stop can leave the agent stopped because of a rule that is only being trialled
- kind: Bug
- type: Duplication that has drifted
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/clear-halt.sh:83; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:360
- occurrences: 2 versions of the "is anything blocking" rule, counted by `grep -n "any_blocked = any" skills/revenium/scripts/*.sh`
- heat: 2 (guardrail-check.sh 2, clear-halt.sh 0); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: An operator clears the blocking rule and the agent stays stopped, now naming a trial ("shadow") rule that is never supposed to stop anything. It resolves at the next check, up to a minute later. The same happens with a rule the operator had already cleared in this window.
Proposed change: Make the clear script use the same test as the checker: ignore trial rules and rules already cleared in the current window. Leave trial rules' state alone on a bare clear, because resetting it makes the next check send the trial notice again. Add a test that runs both scripts on one status file.
Risk reason: Brings the script in line with the checker's documented behaviour. The clear tests sampled do not cover trial rules.
Size reason: One script and one test.
Failure scenario: Autonomous mode is on. Enforcing rule A and trial rule B are both over their limits. The operator runs `clear-halt.sh --rule-id A`. B still has state `block`, so the script writes `halted: true` with B as the halted rule. The agent remains blocked until the next successful check.
Evidence:
> hermes-revenium:skills/revenium/scripts/clear-halt.sh:83
> any_blocked = any(r.get('state') == 'block' for r in rules)
> new_halted = autonomous and any_blocked
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:360
> any_blocked = any(
>     r['state'] == 'block'
>     and not r.get('shadowMode', False)
>     and (r.get('ruleId') or '') not in acknowledged

### A-hermes-revenium-01-skill-38: If one of the two budget lookups fails, a stop the operator already cleared comes back, and another profile's budget can stop this agent
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/guardrail-check.sh:148; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:231; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:271; hermes-revenium:skills/revenium/scripts/guardrail-check.sh:341
- occurrences: 1, counted by `grep -n "BUDGET_RULES_JSON=\$" skills/revenium/scripts/guardrail-check.sh`
- heat: 2; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Moderate
Cost today: One brief failure of a secondary lookup can stop a healthy agent and send a false budget alert. It ends at the next good check, but work in progress is interrupted for about a minute.
Proposed change: Treat a failed rule-list call as "no new information": log it once and keep the previous status, as proposed in finding 13. Alternatively, remember the last good rule-name-to-id map and reuse it. Do not substitute an empty list.
Risk reason: Affects failure cases only. The existing choice to keep an unidentified rule, so a real breach is not hidden, stays for a successful list that simply lacks one rule.
Size reason: One script and one or two tests, best done together with finding 13.
Failure scenario: The operator has run `clear-halt.sh` for rule RULE01, which is still over its limit in this window. The next `enforcement-rules get` succeeds, but `budget-rules list` returns a 500. The rule's id becomes the API integer, which does not match the saved clear for RULE01. The agent halts again and a new notice is sent. With the same failure, breached rules of other profiles are kept, because the filter drops only rules whose id was resolved.
Evidence:
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:148
> BUDGET_RULES_JSON=$("${BUDGET_RULES_CMD[@]}" 2>/dev/null || echo '[]')
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:231
>         resolved_rule_id = str(r.get('ruleId', '')) if r.get('ruleId') is not None else ''
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:271
>         if r.get('_idIsConfiguredSpace') and r.get('ruleId') not in configured:
> hermes-revenium:skills/revenium/scripts/guardrail-check.sh:341
>     if wk and cleared_windows.get(rid) == wk and r['state'] == 'block':

### A-hermes-revenium-01-skill-39: Twenty-five jobs that can never be accepted block outcome figures for all later jobs
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:485; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:592; hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:603
- occurrences: 1 capped work list, counted by `grep -n "emitted >= max_jobs" skills/revenium/scripts/outcome-metrics-report.sh`
- heat: 7; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: Value, hours saved and confidence stop reaching the Outcome timeline for newer jobs. The code comment admits this for "not found" jobs and leaves it to an operator to spot in a summary line. Jobs rejected for any other reason take slots the same way, and each logs a warning every minute.
Proposed change: Take jobs in order of last attempt, oldest first, or put repeatedly failing jobs on a growing wait kept in a small state file. Log each stuck job once.
Risk reason: Changes only the order and timing of sends. The ledger still prevents duplicates.
Size reason: One script and one test.
Failure scenario: 25 jobs whose creation never succeeded have reportable assessments and ids that sort early. Every run picks those 25, gets a 404 for each and writes no ledger line. Job 26 is never attempted, on any run, until someone removes the stuck files or raises the cap.
Evidence:
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:485
> for jid, r in sorted(records.items()):
>     if emitted >= max_jobs:
>         break
> hermes-revenium:skills/revenium/scripts/outcome-metrics-report.sh:591
>       # defers forever, and because the work list is sorted by job id and cut
>       # at REVENIUM_OUTCOME_METRICS_MAX_JOBS, a stuck LOW-sorting id holds its
>       # slot deterministically and starves newer jobs -- so "which one" is the

### A-hermes-revenium-01-skill-40: Manual cleanup can erase the record that a call was already sent, so it is sent again
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: PLAUSIBLE
- where: hermes-revenium:skills/revenium/scripts/prune-markers.sh:934; hermes-revenium:skills/revenium/scripts/prune-markers.sh:994; hermes-revenium:skills/revenium/scripts/prune-markers.sh:72
- occurrences: 1 in-place ledger rewrite, counted by `grep -n "open(ledger_path, 'w'" skills/revenium/scripts/prune-markers.sh`
- heat: 1; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Moderate
Cost today: In the opt-in live per-call mode, a call could be reported twice, or the whole sent-record could be lost if the cleanup is interrupted while writing. Repeat sends reuse the same transaction id; whether Revenium discards them was not verified, which is why this is PLAUSIBLE.
Proposed change: Take the pipeline's own lock before rewriting the ledger, then write a temporary file and rename it over the original. If the lock is busy, skip this step and say so.
Risk reason: Manual operator command only; what it removes does not change.
Size reason: One script and one test.
Failure scenario: Live mode, with some ledger lines older than 30 days whose event file is gone. The operator runs `prune-markers.sh` while the pipeline is sending. The cleanup reads the ledger, the pipeline sends a call and appends its line, then the cleanup rewrites the file from its older copy. The new line is lost and the next run sends that call again.
Evidence:
> hermes-revenium:skills/revenium/scripts/prune-markers.sh:934
>             raw_lines = [ln.rstrip('\n') for ln in f if ln.strip()]
> hermes-revenium:skills/revenium/scripts/prune-markers.sh:994
>         with open(ledger_path, 'w', encoding='utf-8') as f:
> hermes-revenium:skills/revenium/scripts/prune-markers.sh:72
> exec 9>"${PRUNE_LOCK_FILE}"

### A-hermes-revenium-01-skill-41: The subscriber name report prints names where the ids should be when subscriber consent differs between profiles
- kind: Bug
- type: Failure handling
- payoff: Fewer defects
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/subscriber-names.sh:342; hermes-revenium:skills/revenium/scripts/subscriber-names.sh:372; hermes-revenium:skills/revenium/scripts/subscriber-names.sh:387; hermes-revenium:skills/revenium/scripts/common.sh:920
- occurrences: 1, counted by `grep -n "resolve_subscriber_wire_pair" skills/revenium/scripts/subscriber-names.sh | grep wire=`
- heat: 17 (per-file commits summed: common.sh 16, subscriber-names.sh 1); authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Unusual input or setup
- impact: Moderate
Cost today: The only tool that maps the ids in Revenium back to people can return a table with no ids, or with a person's name in the id column and a session count in the name column, and still exit 0.
Proposed change: Swap `CONSENT_FILE` per profile exactly as the script already swaps `CONFIG_FILE`. When the resolver returns no id, list the row as `NO-ID:consent-off` and count it with the other rows that ship no id.
Risk reason: Read-only report. The suite grants all consents by default, which is why no test sees this.
Size reason: One script and two tests.
Failure scenario: On a fleet the default profile denies `attributeSubscribers` and profile `gtm` grants it. gtm's reporter ships ids. `subscriber-names.sh --quiet` checks the default profile's consent for every home, so each id comes back empty. The row is `gtm<TAB><TAB>Alice<TAB>3`. `read` with a tab separator merges the two tabs, so the output is `Alice<TAB>3` instead of `<id><TAB>Alice`.
Evidence:
> hermes-revenium:skills/revenium/scripts/subscriber-names.sh:342
>   CONFIG_FILE="${home_config_file}"
> hermes-revenium:skills/revenium/scripts/subscriber-names.sh:372
>     wire=$(resolve_subscriber_wire_pair "${key}" "${SUBSCRIBER_EMAIL_MODE}")
>     wire_id="${wire%%|*}"
> hermes-revenium:skills/revenium/scripts/subscriber-names.sh:387
>     while IFS=$'\t' read -r _profile _id _name _count; do
> hermes-revenium:skills/revenium/scripts/common.sh:920
>   [[ -f "${CONSENT_FILE}" ]] || return 1

### A-hermes-revenium-01-skill-42: A network error during the legacy migration tells the customer their alert was deleted
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Low
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1112; hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1143
- occurrences: 1, counted by `grep -n 'alert_list="\[\]"' skills/revenium/scripts/setup-guardrails.sh`
- heat: 3; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Rare timing or failure
- impact: Moderate
Cost today: A customer upgrading during a short outage gets a chat message saying their budget alert was deleted and that they should run setup again. The alert is fine and the next minute would have migrated it.
Proposed change: Keep the exit status of the list call. On failure or unreadable output, log and retry on the next run, with no notice. Send the "deleted upstream" notice only after a list call that succeeded.
Risk reason: Only the failure path changes, and it already retries.
Size reason: One script and one test.
Failure scenario: config.json has `alertId` and no `ruleIds`, and notifications are configured. `revenium alerts budget list` fails once with a timeout. The script replaces the result with an empty list, does not find the alert, and sends "Legacy alertId ... not found in Revenium" with the advice to run setup again.
Evidence:
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1112
>   alert_list=$("${list_cmd[@]}" 2>/dev/null) || alert_list="[]"
> hermes-revenium:skills/revenium/scripts/setup-guardrails.sh:1143
>     migration_notify_once "deleted_upstream_alert" "Legacy alertId ${FROM_ALERT} not found in Revenium — it was deleted upstream. Run /revenium setup to create fresh ruleIds."

### A-hermes-revenium-01-skill-43: The "answer was cut off" warning can no longer fire, because the host adapter drops the stop reason
- kind: Bug
- type: Failure handling
- payoff: Safer operation
- bucket: Quick win
- benefit: Medium
- risk: Low
- size: Small
- confidence: CONFIRMED
- where: hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:39; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:981; hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1702
- occurrences: 2 readers of a field that is never set, counted by `grep -nE "choices\[0\].finish_reason|_resolve_finish_reason\(response\)" skills/revenium/plugins/revenium-classifier/classifier.py` and reading each
- heat: 9; authors: John D'Emic
- under way: none
- linear: none known
- likelihood: Normal use
- impact: Minor
Cost today: The team added this diagnostic after 85 live sessions in which it could not tell a truncated answer from a malformed one. The later move to the host's public model interface wraps each answer in an object that carries only text and model name. The stop reason is therefore always "unknown" in production, and support is blind to truncation again. Tests still pass because they build mock answers that do carry the field.
Proposed change: Copy the stop reason from the host result onto the wrapper when the host provides one. If it does not, compare output tokens with the cap when usage is available, or remove the dead branch and say so. Add a test that goes through the real adapter instead of a mock response.
Risk reason: Logging only; the value never affects control flow. Whether the host result exposes a stop reason was not checked, because the host code is not in this repo.
Size reason: One small class and one test.
Failure scenario: The value estimate for a finished job hits its 512-token cap, so the answer is cut mid-object and rejected. The wrapper has no stop reason, the comparison with "length" is false, the truncation warning is not logged, and the job looks like any malformed answer.
Evidence:
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:39
> class _HostChoice:
>     def __init__(self, content: str) -> None:
>         self.message = _HostMessage(content)
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:981
>                 finish = response.choices[0].finish_reason
> hermes-revenium:skills/revenium/plugins/revenium-classifier/classifier.py:1702
>         if _resolve_finish_reason(response) == _FINISH_REASON_LENGTH:

## Clean
- Split arithmetic: exact by construction and tested; ledger lines are appended only after a successful send.
- Lock handling in the cron orchestrator and the tool-event reporter, tool-event job ownership, and the root-session and marker-directory resolvers.
- Job lifecycle guards in the reporter (links only to live jobs, subagent hold, open-session hold).
- Event delivery: tool and API events are marked sent only after the CLI reports success and are retried every minute; no silent drop found in the pipeline itself.
- Per-API-call event spool, consent checks (a missing or malformed record denies), read-only access to the Hermes session database, marker and assessment file locking.
- Operator scripts for corrections, baselines, cost status and drain status.
- Native plugin wrapper: settings and endpoint validation, environment allowlist, hook bridge and scheduler.
- bootstrap.sh, uninstall-cron.sh and the documented defaults in the config reference that were checked against the code.
- Dependencies: the skill is standard library only, so lens 10 has nothing to report.
