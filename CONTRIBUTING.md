# Contributing

[Revenium Labs](https://github.com/revenium/.github/blob/main/LABS.md) projects come from
field work and receive best-effort support. Open an issue, send a pull request or
[join us on Discord](https://discord.gg/J2DbmjZ2nA).

## What this repo is

`skills/revenium/` packages both the Hermes Agent skill and the native `revenium`
plugin. The skill installer schedules `cron.sh` in the user's crontab. The native
plugin runs it inside Hermes. Changes to the scripts affect both installations.

Read [`CLAUDE.md`](CLAUDE.md) before changing anything under `skills/`. It explains the
architecture, coding conventions and why the tests enforce each invariant.

## Getting set up

You need `bash`, `python3`, `sqlite3` and the [`revenium`
CLI](https://github.com/revenium/revenium-cli). The repository has no `package.json`,
`requirements.txt` or lockfile. You can run the tests directly from a checkout.

```bash
git clone https://github.com/revenium/hermes-revenium.git
cd hermes-revenium
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

To run a single class or method:

```bash
python3 -m unittest tests.test_repository.RepositoryTests
python3 -m unittest tests.test_repository.RepositoryTests.test_runtime_paths_are_hermes_native
```

To test the skill installer on a disposable host, unset `HERMES_HOME` and run
this from your clone. It copies `skills/revenium/` and the installers in
`installer/` into `~/.hermes/skills/revenium/` and runs the bundled installer. Setup can change credentials, budget rules, hooks
and the crontab. It also attempts to restart the gateway.

```bash
bash install.sh
```

## The invariants

Define each new state path in `scripts/common.sh` above `mkdir -p`. Hardcoding
`~/.hermes/...` in a caller breaks `test_runtime_paths_are_hermes_native`.

Running cron twice must never report usage twice. Preserve the append-only ledgers and
deterministic `--transaction-id` when changing session identity, splitting or ledger
writes.

The golden fixtures in `tests/fixtures/compat/*.golden.json` pin the exact argv for
`meter completion`, `meter tool-event`, `jobs create` and `jobs outcome`. If you
intentionally change argv, update the corresponding fixture in the same commit.

Check new CLI flags with `supports_flag` from `common.sh`. If the check fails, omit the
flag so older versions of the `revenium` CLI keep metering as before.

Halt checks must fail open. A missing or corrupt status file, invalid JSON or
any other error means "not halted". An enforcement failure must never block the agent.

Only `clear-halt.sh` may set `halted` back to false.

Treat missing consent as a denial. The native plugin reads its consent settings
on every hook. Cache credentials only. Don't overwrite installer consent unless
the operator runs `hermes revenium consent adopt`.

Preserve each script's `set` flags. `common.sh` and `hermes-report.sh` use
`-uo pipefail` so a failure on one item doesn't stop reporting or logging for the
rest. Adding `-e` changes that behavior. Keep `-euo pipefail` where scripts already
use it.

## Adding a script

For each new script in `skills/revenium/scripts/`:

1. Source `common.sh` and call `ensure_path` immediately. Cron starts with an almost
   empty `PATH`.
2. Add the script to `expected` in `tests/test_repository.py::test_expected_files_exist`.
3. Set the executable bit.
4. Check the syntax with `bash -n`.

An installer, meaning anything that approves hooks, restarts the gateway or writes
CLI credentials, goes in `installer/` instead. The catalog installs
`skills/revenium/` as is and must not carry that code;
`tests/test_catalog_tree_excludes_installers.py` enforces it. Installers find
`common.sh` beside themselves in an installed bundle or in
`../skills/revenium/scripts/` from a checkout, and the root `install.sh` copies
them into the bundle's `scripts/`. List them as `INSTALLER / name` in `expected`.

## Hermes' plugin surface

Before changing the classifier or event spool, check the payload that
`api_event_spool.py` expects in [`docs/records/plugin-interface.md`](docs/records/plugin-interface.md).
The probe explains why a prompt section misses mid-session halts and why
`tests/test_phase29_no_session_reset_change.py` protects the user's reset policy.
Check changes to the native plugin against `tests/test_marketplace_plugin.py`
and `tests/test_consent_gates.py`.

## Style

Match the neighboring files. The repository has no linter or formatter.

- Indent Bash with two spaces and Python with four. Use LF and end files with a newline.
- Quote and brace every expansion: `"${STATE_DIR}"`, `"${cmd[@]}"`.
- Use `[[ ... ]]` for conditionals.
- Resolve `SCRIPT_DIR` from `BASH_SOURCE[0]`, never `$0`.
- Build long CLI invocations as arrays; append optional flags conditionally.
- Explain decisions in comments. Preserve measurements and the reasons for rejecting
  alternatives when you edit nearby code.

## Documentation

Keep common tasks in [`docs/`](docs/). Put detailed procedures in `docs/reference/`
and dated measurements in [engineering records](docs/records/README.md).
Keep references the skill reads at runtime in
`skills/revenium/references/` and link to them from `docs/`. Separate copies have
drifted out of sync before.

One test rejects legacy product names in shipped text. Another rejects `budget-check`
and `budget-status` under `skills/`. Use `guardrail-check.sh` and
`guardrail-status.json`.

## Pull requests

- Branch from `main`; don't commit to it directly.
- Keep commits atomic and explain *why* in the message body.
- Run the full suite before opening the PR and say in the description what you ran.
- If you changed the halt block in `SKILL.md`, also run the manual survivability runbook at
  `skills/revenium/references/halt-survivability.md`.

## License

This project is [MIT licensed](LICENSE). By contributing, you agree that your
contributions will be licensed the same way.
