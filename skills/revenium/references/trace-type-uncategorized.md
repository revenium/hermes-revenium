# Trace type shows `uncategorized`

If `traceType` shows `uncategorized` instead of `code_review`, `refactor` or `planning`, check the root session's job marker. Successful `Reported: session=...` entries and a growing `revenium-hermes.ledger` tell you the reporter sent usage. They do not establish that it found a job.

The reporter passes `--trace-type` only when the installed `revenium` CLI advertises it. If the field is missing, check CLI support. If the reporter explicitly sends `uncategorized`, start with the marker lookup.

The classifier writes a `kind:"job"` record under the owning profile. Every minute the reporter looks in its own markers directory for the root's job. Subagents inherit that job type. Check `classifyTasks` consent first. Without it the plugin writes neither markers nor a `.ready` file.

Replace `<root-session-id>` and `<profile>` in these commands before running them. Use the affected profile's paths and keep marker contents private.

```bash
# Where the reporter (cron-side) resolves the markers directory for the default profile
echo "${REVENIUM_MARKERS_DIR:-${HOME}/.hermes/state/revenium/markers}"

# The marker file a specific root session's job record would live in
python3 -m json.tool --json-lines ~/.hermes/state/revenium/markers/"<root-session-id>".jsonl
```

A missing file or a file without a usable `kind:"job"` record can leave the trace `uncategorized`.

## No marker file for the root session

Check the root session id in the resolved markers directory:

```bash
ls -la ~/.hermes/state/revenium/markers/<root-session-id>.jsonl
# ls: cannot access '...': No such file or directory
```

A missing marker can mean the plugin never loaded, classification failed or the session is still waiting for its first classification. Check the process that handled the session.

Hermes loads plugins at startup. On a desktop host, identify the server before restarting anything:

```bash
ps -axo pid,lstart,command | grep -E 'hermes.*(serve|gateway run)' | grep -v grep
```

The desktop app starts `--profile <name> serve`. Quit and reopen the app to reload that process. A gateway restart affects only sessions that gateway serves. Compare the process start time with the plugin's modification time to see whether it could have loaded the update.

Check plugin registration from the installed scripts directory:

```bash
bash ~/.hermes/skills/revenium/scripts/plugin-status.sh
```

During a nine-day outage the bundled source directory still looked "present". `plugin-status.sh` checks registration and recent session activity instead. It updates the local status file.

| Exit code | Meaning | Next step |
|-----------|---------|-----------|
| `1` | The plugin is missing, absent from `plugins.enabled` or lacks `classifyTasks` consent. | Check consent first. To repair a missing classifier in a clone install, run `bash ~/.hermes/skills/revenium/scripts/install-plugin.sh`. For the catalog plugin, check `hermes revenium status`. |
| `2` | The plugin is registered but recent sessions lack the expected sentinels (`stalled`). | Check consent and restart the serving process if necessary. End a new session and rerun `plugin-status.sh`. |
| `0` | The plugin is registered and either idle or firing. | Check the affected session. An idle process does not prove the hook ran. |

If `plugin-status.sh` exits `0` but a fresh session ends without a marker, investigate
the classifier. Running `bash ~/.hermes/skills/revenium/scripts/cron.sh` again cannot
create a marker.

## Marker file present, no job record

Check the root's JSONL for `"kind": "job"`. The pattern also matches records with spaces around the colon.

```bash
grep -E '"kind"[[:space:]]*:[[:space:]]*"job"' ~/.hermes/state/revenium/markers/"<root-session-id>".jsonl
# (no output)
```

The LLM may have returned zero jobs (a valid result), the call may have failed or
all proposed labels may have failed validation. The file looks the same in each case.
Check the classifier logs. Nothing needs clearing or resetting. If every session on
the profile has task markers but no job, investigate the plugin as for a missing file.

## Markers directory mismatch (multi-profile / multiplexed installs)

Compare the classifier's output directory with the one the reporter reads. Run the environment checks in the reporter's environment, not an unrelated login shell.

```bash
# What HERMES_HOME the cron actually uses for this profile (check the crontab entry)
crontab -l | grep -i hermes-revenium

# The profile-specific markers directory the classifier resolves to for a
# namespaced session id (agent:<profile>:...)
ls -la ~/.hermes/profiles/<profile>/state/revenium/markers/

# The directory the reporter's environment resolves to for the same run
echo "${REVENIUM_MARKERS_DIR:-${REVENIUM_STATE_DIR:-${HOME}/.hermes/state/revenium}/markers}"
```

Each profile has its own `~/.hermes/profiles/<name>/` home. Check the wrapper that calls
`cron.sh`. Compare its `HERMES_HOME` and `REVENIUM_STATE_DIR` with the classifier's settings.
Both must resolve to the same `markers/` directory for that session.

Check `HERMES_HOME`/`REVENIUM_STATE_DIR` inside the profile's gateway process.
If one gateway serves multiple profiles, check `gateway.multiplex_profiles`
across the fleet. A multiplexed gateway classifies and meters only its default
profile's sessions and skips the rest (`other-profile N` in the reporter's Done
line), so a named profile served that way has no markers at all. Run one
gateway per profile instead.

### A recorded deployment assumption, not a supported configuration

Some fleets call `cron.sh` from an external wrapper such as `cron-fleet.sh`. This repository neither supplies nor detects that wrapper.

This deployment assumes the wrapper sets `HERMES_HOME` to give each profile
its own Hermes home instead of multiplexing namespaced sessions. Cron and the
classifier then use the same per-profile `HERMES_HOME` and markers directory.

Do not run `install-cron.sh` per profile alongside a fleet wrapper. Schedulers with separate ledger views can double-report the same usage through `revenium meter completion`. Pick one scheduler per profile.

## Reporter runs before the classifier writes the marker

The marker eventually appears, but the completion had already been reported as
`uncategorized` on an earlier cron tick.

```bash
# Compare the ledger row's timestamp (field 4) against the marker's own job-record timestamp
grep "^HERMES:<root-session-id>:" ~/.hermes/state/revenium/revenium-hermes.ledger
# HERMES:<sid>:<total_tokens>:<now_ts>:<muid_or_synthetic>
```

For a simple session ID, `HERMES:<session_id>:<total_tokens>:<timestamp>:<muid>` has five colon-delimited fields. Field 4 is the timestamp (e.g. `1785250329.656`). If the ID itself contains colons, count from the right: the timestamp immediately precedes the marker ID.

A synthetic `unclassified-<timestamp>` means the row consumed no marker. It can represent a markerless session or later usage that inherited a classification. In the latter case the `Reported:` log ends with ` carried_from=<muid> job=<id|none>`.

The reporter normally waits for `markers/.ready/<sid>` or the settle window to expire. If it sends a completion before slow job inference finishes, it cannot revise that transaction when the marker arrives.

A long first turn can outlast the window. With a healthy classifier, the reporter waits for the first classification of a live session for up to `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS` (default 7200) from the start. Look for `holding <sid> — live session awaiting its first classification`. Subagents waiting for a root job use the same cap from the root's start. Look for `holding <n> subagent session(s) of <root>`.

Check the crontab, any wrapper and the profile's `env` file for overrides:

```bash
crontab -l | grep -o 'REVENIUM_CRON_SETTLE_SECONDS=[0-9]*'
# No output means no match here. The repository default is 600 seconds.
```

Raise `REVENIUM_CRON_SETTLE_SECONDS` only if the timestamps show job inference regularly takes longer than the window.

## Reason codes in the metering log

Search `revenium-metering.log` for `trace-type fallback: reason=`. The reporter counts fallbacks each run but normally warns only once per session and reason. A change of reason can produce a new line.

```bash
grep 'reason=' ~/.hermes/state/revenium/revenium-metering.log | tail -20
```

| Reason literal | On-disk symptom | Next step |
|-----------------|------------------|-----------|
| `reason=plugin_unregistered` | Registration failed or activity stalled. This check takes precedence over marker errors. | Follow the `plugin-status.sh` exit-code table above. |
| `reason=no_job_classified` | The reporter found no usable job. The marker may be missing or contain tasks only. | Check classifier logs and compare reporting time with job inference. |
| `reason=marker_lookup_failed` | The reporter hit a read error rather than a missing file. | Check the file type, owner and permissions with `ls -la`. |

The reporter checks registration because an unloaded plugin cannot log its own absence.

---

`no_job_classified` cannot distinguish a valid zero-job response from a failed model call or rejected labels. Check the classifier logs for that session.
