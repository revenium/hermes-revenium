# Upgrading

[← Documentation index](README.md)

Copy the new files to the host and rerun `install.sh`. Refreshing `~/.hermes/skills/`
alone leaves the old classifier in `~/.hermes/plugins/`. The installer updates that copy
without duplicating budget rules or cron entries.

If an autonomous agent is close to its budget limit, check the auxiliary metering
settings below before upgrading. The first tick can report accumulated usage.

> On a multi-profile host, repeat `--profile` / `--all-profiles` on every upgrade.
> All profiles share the scripts in `~/.hermes/skills/revenium/`, but each has its own
> classifier in `plugins/`. If you omit a profile, it runs new scripts with the old
> classifier without warning. Restart the process serving each profile after the copy.

## Consent on the first upgrade

Earlier releases reported usage as soon as they were installed. This release reports, classifies, records and enforces only what `state/revenium/consent.json` allows, and treats a missing file as no to everything. The installer won't infer your answers from the fact that the skill is already installed, so the first upgrade asks six questions per profile before it changes anything. [Privacy and consent](privacy.md) explains each one.

An unattended upgrade needs the answers as flags. To keep today's behaviour and stop sending who prompted Hermes:

```bash
bash install.sh --non-interactive --grant all --deny attributeSubscribers,estimateJobValue
```

Without answers the upgrade stops before copying anything, and the installed version keeps running. Option D's `bootstrap.sh` checks consent before it copies, but an older `bootstrap.sh` copies first. If it then stops at the consent step, the new scripts are in place with no consent recorded. Reporting and enforcement pause, each logging one `consent:` line, until you run:

```bash
bash ~/.hermes/skills/revenium/scripts/consent.sh ensure --grant all --deny attributeSubscribers,estimateJobValue
```

Rolling back to an earlier release brings back the old behaviour. Earlier scripts don't read `consent.json`.

## Moving to the Hermes plugin

A host can run the skill install and the `revenium` plugin together. The skill keeps each job it already has: its `revenium-classifier` plugin classifies, its shell hooks enforce and its crontab reports. The plugin stands down for each one. To hand everything to the plugin:

```bash
bash ~/.hermes/skills/revenium/scripts/uninstall-cron.sh
bash ~/.hermes/skills/revenium/scripts/uninstall-hooks.sh
hermes plugins disable revenium-classifier
hermes revenium consent adopt         # copy the installer's consent into the plugin settings
hermes plugins config revenium        # set your consent switches and credentials
```

The plugin never takes over the installer's consent record by itself, so `consent adopt` is the step that hands it over. It copies the six answers into the plugin settings without changing any of them. Skip it and the plugin's consent settings are ignored.

The plugin picks up within about 150 seconds of the last crontab run. It uses the same `state/revenium/` directory, ledgers and taxonomies, so nothing is reported twice and no learned label is lost. Run `hermes revenium status` to see which side owns each part. To go back, rerun `install.sh` with `--force-installer`, or run `consent.sh set --force-installer --grant <list>`. Without that flag `consent.sh` refuses to change a record the plugin governs.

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

# then re-run the installer on the host; it skips credentials already in
# `revenium config show`. Add --profile <name> / --all-profiles on a fleet.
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

On a single-profile host with the settings below, the tested metering requests use
byte-identical argv compared with the previous release. This comparison covers the
arguments sent to Revenium. Profile resolution changed even without new settings.

- `REVENIUM_AUX_METERING` defaults to `enabled`. Set it to `disabled` to stop auxiliary
  usage metering. The environment overrides `auxMetering` in `config.json`. An unknown
  value triggers a warning and restores the default. See
  [Auxiliary usage migration](migration-auxiliary-usage.md).
- `correct-assessment.sh` adds `--expected-entity-version` to a correction only if
  `jobs outcome-update --help` advertises it. The CLI versions checked for this release
  didn't advertise the flag. Tests cover both cases. See [the CLI request](cli-verb-ask.md).
- Leave `valuationSource` unset to keep the local hours × rate calculation.
- Session profile resolution has no off switch. It changes how a shared gateway
  identifies the profile that owns a session.

### The one change with no switch

When the session row has a usable `profile_name`, the classifier uses it to find the
owning profile. You can't disable this lookup.

The bug fix addresses a mismatch between session keys and session IDs. The old code
looked for a session key pattern (`agent:<profile>:...`) in session IDs. None of the IDs
on the measured hosts matched. The pattern still serves as a fallback when the row
lookup gives no answer.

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

Delete any `.bak` copies of the skill under `~/.hermes/skills/`. Plugin discovery
scans their bundled `plugins/` directories and a stale duplicate can shadow the real one.

Auxiliary usage metering defaults to on. Reported spend stays higher for the same
traffic because reports now include auxiliary calls. On the first tick, the new ledger
is empty, so cron also reports each identity's cumulative pre-upgrade usage. To turn off
auxiliary metering, set `REVENIUM_AUX_METERING=disabled`. See
[Auxiliary usage migration](migration-auxiliary-usage.md) before upgrading.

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
