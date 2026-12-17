# Upgrading

[← Documentation index](README.md)

To upgrade a skill install, copy the new files to the host and rerun `install.sh`. Updating `~/.hermes/skills/` alone leaves the old classifier in `~/.hermes/plugins/`. The installer updates that copy and skips rule setup if `ruleIds` is nonempty.

If an autonomous agent is close to its budget limit, check the auxiliary metering
settings below before upgrading. The first tick can report accumulated usage.

> On a multi-profile host, repeat `--profile` / `--all-profiles` on every upgrade.
> All profiles share the scripts in `~/.hermes/skills/revenium/`, but each has its own
> classifier in `plugins/`. If you omit a profile, it runs new scripts with the old
> classifier without warning. Restart the process serving each profile after the copy.

## Consent on the first upgrade

On the first upgrade from a version without consent settings, the installer asks six questions per profile. It keeps existing answers. The scripts treat missing permissions in `state/revenium/consent.json` as denied. [Privacy and consent](privacy.md) explains each one.

For an unattended upgrade, supply any missing answers. This example grants every permission except subscriber attribution and job value estimation:

```bash
bash install.sh --non-interactive --grant all --deny attributeSubscribers,estimateJobValue
```

The current repository installer and Option D's current `bootstrap.sh` check consent before replacing the skill. Option B and older bootstrap scripts copy files first. If setup then stops for missing consent, the new scripts skip reporting and enforcement. Check the log for `consent:`. To record the same answers for the default profile, run:

```bash
bash ~/.hermes/skills/revenium/scripts/consent.sh ensure --grant all --deny attributeSubscribers,estimateJobValue
```

If you roll back to scripts that predate consent, they ignore `consent.json`.

## Moving to the Hermes plugin

While both installs are active, the `revenium` plugin defers to an enabled `revenium-classifier` for classification and API capture. It checks each shell hook separately. A matching `hooks` entry in `config.yaml` must have no matcher and must have approval through `shell-hooks-allowlist.json`, `hooks_auto_accept` or `HERMES_ACCEPT_HOOKS`. A commented or unapproved entry does not disable the plugin hook. The plugin cannot see a process-only `--accept-hooks` flag, so both hooks may run in that case.

Before switching, check every profile. `uninstall-cron.sh` removes entries for **all profiles**. Install and enable `revenium` first, then run the profile-specific steps for each home:

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-cron.sh
bash ~/.hermes/skills/revenium/scripts/uninstall-hooks.sh
hermes plugins disable revenium-classifier
hermes revenium consent adopt         # copy the installer's consent into the plugin settings
hermes plugins config revenium        # set your consent switches and credentials
```

`consent adopt` copies the installer's six answers into the plugin settings. Until then, the installer controls consent. Changing a plugin switch does not transfer control. After adoption, a revoked permission takes effect on the next hook. The scheduler also refreshes consent on each tick, even when cron handles reporting.

Restart the process serving each profile and run a turn. The first hook starts that profile's scheduler. It defers to cron while the last cron heartbeat is less than 150 seconds old. On a later tick it can resume reporting from the same `state/revenium/` ledgers and taxonomies. Check `hermes revenium status` for ownership and the last run.

To switch back, rerun `install.sh` with `--force-installer`. To change only consent ownership, use `consent.sh set --force-installer --grant <list>`. Without that flag `consent.sh` refuses to change a plugin-managed record.

## Option A — the host has the repo, or internet access

```bash
ssh <host>
cd /path/to/hermes-revenium && git pull   # or clone it
bash install.sh
```

`install.sh` copies the skill and plugin, reruns setup for hooks, cron and guardrails
and tries to restart the gateway.

## Option B — push from your machine with rsync

```bash
# from the repo root locally — note the absent --delete
rsync -av -e ssh skills/revenium/ <user>@<host>:~/.hermes/skills/revenium/

# Confirm the CLI settings from `revenium config show` on the host.
# Add --profile <name> / --all-profiles on a fleet.
ssh <user>@<host> 'bash ~/.hermes/skills/revenium/scripts/install.sh'
```

> Do not add `--delete`. It removes host-only scripts such as a fleet cron wrapper.
> If the crontab calls that wrapper, metering stops across every profile without warning.
> Omit the flag or use Option D to keep local files.

If the remote login `PATH` lacks `revenium` or `hermes` (common with Linuxbrew), prefix
the remote command with the paths to those executables:

```bash
PATH="/home/linuxbrew/.linuxbrew/bin:$HOME/.local/bin:$PATH" \
  bash ~/.hermes/skills/revenium/scripts/install.sh
```

## Option C — the native install path

This path refreshes `SKILL.md` and `references/` only. It runs the installer already on
the host. To update `scripts/` and `plugins/` as well, use Option D.

```bash
ssh <host>
hermes skills install revenium/hermes-revenium/skills/revenium   # re-fetch the skill
bash ~/.hermes/skills/revenium/scripts/install.sh                # complete setup
```

## Option D — `bootstrap.sh --update`, with no repo and no rsync

If `scripts/` already exists, the bootstrap script skips the download and runs the old
installer. Use `--update` to force a fresh copy:

```bash
bash ~/.hermes/skills/revenium/references/bootstrap.sh --update                  # default profile
bash ~/.hermes/skills/revenium/references/bootstrap.sh --update --profile ent    # one profile
bash ~/.hermes/skills/revenium/references/bootstrap.sh --update --all-profiles   # whole fleet
```

The bootstrap script handles `--update` and passes all other flags to `install.sh`. It
copies files over the existing installation so host-only scripts survive. By contrast,
`git clone && bash install.sh` removes the skill directory first.

A `bootstrap.sh` predating `--update` rejects the flag. Refresh that one file first:

```bash
curl -fsSL https://raw.githubusercontent.com/revenium/hermes-revenium/main/skills/revenium/references/bootstrap.sh \
  -o ~/.hermes/skills/revenium/references/bootstrap.sh
```

## What this release changes on an install that adopts none of it

The single-profile compatibility tests compare metering arguments (argv) with saved fixtures. With the features below off and reporting permitted, the tested arguments are byte-identical. This comparison does not cover changes to consent or profile resolution.

- `REVENIUM_AUX_METERING` defaults to `enabled`. Set it to `disabled` to stop auxiliary
  usage metering. The environment overrides `auxMetering` in `config.json`. An unknown
  value triggers a warning and restores the default. See
  [Auxiliary usage migration](migration-auxiliary-usage.md).
- `correct-assessment.sh` adds `--expected-entity-version` to a correction only if
  `jobs outcome-update --help` advertises it. The CLI versions checked for this release
  didn't advertise the flag. Tests cover both cases. See [the CLI request](cli-verb-ask.md).
- Leave `valuationSource` unset to keep the local hours × rate calculation.
- The classifier always checks `profile_name` when resolving a session on a shared gateway.

### The one change with no switch

When the session row has a usable `profile_name`, the classifier uses it to find the
owning profile. You can't disable this lookup.

The bug fix distinguishes session keys from session IDs. The old code looked for `agent:<profile>:...` in session IDs. None of the IDs on the measured hosts matched. The classifier still tries that pattern when the row lookup gives no answer.

On a single-profile host without a `profiles/` directory, the classifier uses
process-level paths. `tests/test_phase60_feature_off_closeout.py` compares the
reporter's argv byte for byte with `tests/fixtures/compat/meter-completion.golden.json`.
Multiplexed hosts resolve profiles differently by design. This test makes no claim about
their behavior.

### Why the golden fixtures are trustworthy evidence

`tests/fixtures/compat/jobs-outcome-update.golden.json` specifies the expected arguments
when the CLI lacks the version flag. `jobs-outcome-update-versioned.golden.json` covers
the positive probe separately. The byte comparison above excludes that case.

`SidecarFixtureFidelityTests` in `tests/test_phase38_reporter_path.py` compares the
metadata keys in the shipped script with the fixture's keys. That catches a fixture
that agrees with the test helper but no longer matches the reporter.

## After any upgrade

The gateway keeps the plugin it loaded at startup. `install.sh` tries to restart it
unless you pass `--no-restart`. If the restart failed or you skipped it, restart the
gateway now.

On a multi-profile host, check which process serves each profile. A gateway restart
won't reload a desktop-managed process. See [the fleet guide](fleet.md).

If you copied only the skill, update `~/.hermes/plugins/revenium-classifier/` by running
the plugin installer:

```bash
bash ~/.hermes/skills/revenium/scripts/install-plugin.sh
```

Move any `.bak` copies outside `~/.hermes/skills/`. Plugin discovery scans their bundled `plugins/` directories and can load a stale copy.

If this is your first upgrade with auxiliary metering, cron reports cumulative usage when the ledger is empty. Later reports include new auxiliary calls. To exclude them, set `REVENIUM_AUX_METERING=disabled`. See [Auxiliary usage migration](migration-auxiliary-usage.md) before upgrading.

Run `diagnose.sh` to check credentials, cron, ledgers and the settle gate. The
read-only report includes plugin and hook status and a summary for each profile:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh              # default home
bash ~/.hermes/skills/revenium/scripts/diagnose.sh --profile ent
```

For a narrower check, run `hooks-status.sh` and
`crontab -l | grep hermes-revenium-metering`. Expect a line for each named profile
(`# hermes-revenium-metering-<profile>`). The default home uses
`# hermes-revenium-metering`.

For CI or other non-interactive upgrades, `install.sh --non-interactive` takes credentials
from `REVENIUM_API_KEY`, `REVENIUM_TEAM_ID`, `REVENIUM_TENANT_ID` and
`REVENIUM_OWNER_ID`.
