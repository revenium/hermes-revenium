# Upgrading

[← Documentation index](README.md)

For a skill install, update your checkout and rerun `install.sh`. `hermes skills install` alone refreshes the skill and references but leaves the old runtime in place, and `bootstrap.sh` no longer downloads updates. The installers now live in the repository's `installer/` directory rather than `skills/revenium/scripts/`; `install.sh` copies them into `~/.hermes/skills/revenium/scripts/` as before, so commands such as `bash ~/.hermes/skills/revenium/scripts/install-hooks.sh` keep working after a clone install. Check that `HERMES_HOME` is unset or points to `~/.hermes` before updating the default profile.

**Check auxiliary usage before upgrading an autonomous agent near its limit.** With an empty ledger, the first report includes accumulated calls. Later reports include only new usage. To opt out, set `REVENIUM_AUX_METERING=disabled` before upgrading. See [Auxiliary usage migration](migration-auxiliary-usage.md).

> On a multi-profile host, repeat `--profile` / `--all-profiles` on every upgrade. Scripts are shared but each profile has its own classifier. An omitted profile silently runs new scripts with the old classifier. Restart the process serving each profile.

## Consent on the first upgrade

The installer keeps existing answers and asks about missing [permissions](privacy.md) for each profile. Missing answers count as denials. For unattended upgrades, supply missing answers with `--grant` and `--deny`. This example runs from an updated checkout and grants all but subscriber attribution and job value estimation. It replaces the skill directory. Back up host-only scripts outside `~/.hermes/skills/` first.

```bash
bash install.sh --non-interactive --grant all --deny attributeSubscribers,estimateJobValue
```

The current repository installer checks consent before replacing the skill. Older bootstraps and `rsync` copy files first. If setup stops for missing consent, reporting and enforcement can stop. Check the log for `consent:`. To record the same answers for the default profile:

```bash
bash ~/.hermes/skills/revenium/scripts/consent.sh ensure --grant all --deny attributeSubscribers,estimateJobValue
```

If you roll back to scripts that predate consent, they ignore `consent.json`.

## Moving to the Hermes plugin

On Hermes 0.21.5 or later, install and enable `revenium` for each affected profile before removing cron. The plugin only reports while Hermes runs.

```bash
hermes plugins install revenium
hermes plugins enable revenium
```

During the transition, the plugin defers to an enabled `revenium-classifier` for classification and API capture. It skips a matching shell hook only if the entry has no matcher and Hermes has approved it via `shell-hooks-allowlist.json`, `hooks_auto_accept` or `HERMES_ACCEPT_HOOKS`. With only `--accept-hooks`, both hooks may run.

**`uninstall-cron.sh` removes entries for all profiles.** Check every profile before running it once:

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-cron.sh
```

For each profile, export `HERMES_HOME` to that profile's home and run:

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-hooks.sh
hermes plugins disable revenium-classifier
hermes revenium consent adopt
hermes plugins config revenium
```

`consent adopt` copies all six answers. Until you run it, the installer controls consent regardless of plugin settings. After adoption the plugin checks permissions on each hook and worker cycle. Check credentials and permissions, restart the serving process and run a task in each profile.

The worker reuses existing ledgers and taxonomies. It defers to cron while the last heartbeat is less than 150 seconds old. Leave Hermes running and check `hermes revenium status` for ownership and the last run. Verify delivery in Revenium.

To switch back, rerun `install.sh` with `--force-installer`. To transfer only consent, use `consent.sh set --force-installer --grant <list>`. Without that flag, the script refuses to change plugin-managed consent.

## Update the skill

Update your checkout, then choose one command. `install.sh` replaces the skill directory, so back up host-only scripts outside `~/.hermes/skills/` first. Other flags pass through to the bundled installer.

```bash
git -C ~/hermes-revenium pull
bash ~/hermes-revenium/install.sh                  # default profile
bash ~/hermes-revenium/install.sh --profile ent    # one profile
bash ~/hermes-revenium/install.sh --all-profiles   # whole fleet
```

`bootstrap.sh --update` now exits with an error instead of downloading. A plugin install updates through the Hermes plugin catalog.

### From a checkout or over SSH

From an updated checkout, `bash install.sh` replaces the skill directory. Back up host-only scripts outside `~/.hermes/skills/` first. If the host can't fetch the repository, copy from your checkout instead.

> Do not add `--delete`. It can remove a host-only cron wrapper and silently stop metering for every profile.

```bash
# from the repo root on your machine
rsync -av -e ssh skills/revenium/ <user>@<host>:~/.hermes/skills/revenium/

# Confirm the CLI settings from `revenium config show` on the host.
# Add --profile <name> / --all-profiles on a fleet.
ssh <user>@<host> 'bash ~/.hermes/skills/revenium/scripts/install.sh'
```

If the remote login `PATH` lacks `revenium` or `hermes` (common with Linuxbrew), prefix
the remote command with the paths to those executables:

```bash
PATH="/home/linuxbrew/.linuxbrew/bin:$HOME/.local/bin:$PATH" \
  bash ~/.hermes/skills/revenium/scripts/install.sh
```

## What this release changes on an install that adopts none of it

- `REVENIUM_AUX_METERING` defaults to `enabled` and overrides `auxMetering` in `config.json`. Unknown values trigger a warning and restore the default.
- `correct-assessment.sh` adds `--expected-entity-version` only if `jobs outcome-update --help` advertises it. The CLI versions checked didn't. Tests cover both cases. See [the CLI request](records/cli-verb-ask.md).
- Leaving `valuationSource` unset keeps the local hours × rate calculation.
- A bug fix makes the classifier check the session's `profile_name` on shared gateways. You can't disable this lookup.

On a single-profile host without `profiles/`, `tests/test_phase60_feature_off_closeout.py` checks that metering arguments (argv) are byte-identical to `tests/fixtures/compat/meter-completion.golden.json` with optional features off and reporting allowed. This comparison doesn't cover consent changes, shared gateways or versioned corrections.

## After any upgrade

If you copied only the skill, refresh the installed classifier:

```bash
bash ~/.hermes/skills/revenium/scripts/install-plugin.sh
```

Move any `.bak` copies outside `~/.hermes/skills/`. Plugin discovery scans their bundled `plugins/` directories and can load a stale copy.

If `install.sh` couldn't restart the gateway or you used `--no-restart`, restart it now. A gateway restart won't reload a desktop-managed process. Check [which process serves each profile](fleet.md).

For a skill install, check credentials, cron, ledgers, the classifier and hooks:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh              # default home
bash ~/.hermes/skills/revenium/scripts/diagnose.sh --profile ent
```

For a narrower check, run `hooks-status.sh` and
`crontab -l | grep hermes-revenium-metering`. Expect a line for each named profile
(`# hermes-revenium-metering-<profile>`). The default home uses
`# hermes-revenium-metering`.
