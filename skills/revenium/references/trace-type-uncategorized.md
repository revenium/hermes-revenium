# Trace type shows `uncategorized`

If completions show `traceType: uncategorized` instead of a job type such as
`code_review`, `refactor` or `planning`, check the root session's marker. This can
affect one session or a fleet even when `revenium-metering.log` shows successful
`Reported: session=...` entries and the ledger (`revenium-hermes.ledger`) keeps growing.

`--trace-type` is sent only when the installed `revenium` CLI advertises the flag. A CLI that
lacks it gets no `--trace-type` argument at all, not a literal
`uncategorized` one. Seeing the string `uncategorized` in Revenium rather than
a missing field proves the CLI supports the flag and the reporter reached the
job-classification lookup but found nothing usable. Start at the marker lookup instead of
checking `revenium --version` or CLI flags.

The `revenium-classifier` plugin writes a `kind:"job"` record under the profile
that owns the session. Every minute, cron looks for the *root* session's record
in the directory its own environment specifies. Subagents inherit the root's job
type, so a wrong or missing `traceType` affects every completion in the trace.

```bash
# Where the reporter (cron-side) resolves the markers directory for the default profile
echo "${REVENIUM_MARKERS_DIR:-${HOME}/.hermes/state/revenium/markers}"

# The marker file a specific root session's job record would live in
cat ~/.hermes/state/revenium/markers/<root-session-id>.jsonl 2>/dev/null | python3 -m json.tool 2>/dev/null || echo "no marker file for this session"
```

If that marker file does not exist or exists with no `kind:"job"` line inside it, the reporter
falls back to `uncategorized` for every completion in that trace.

## No marker file for the root session

Check the root session id in the resolved markers directory:

```bash
ls -la ~/.hermes/state/revenium/markers/<root-session-id>.jsonl
# ls: cannot access '...': No such file or directory
```

The classifier's `on_session_end` hook either never ran for this session or failed before
writing the marker. A registration outage, where Hermes never loaded the plugin,
caused a nine-day fleet-wide incident. The check below detects this outage.

First confirm which process serves this profile. The plugin is loaded once
at process start and on a desktop-app host the gateway is usually not the owner:

```bash
ps -axo pid,lstart,command | grep -E 'hermes.*(serve|gateway run)' | grep -v grep
```

A `--profile <name> serve` process is spawned by the Hermes desktop app: quit and reopen the
app to reload it. `hermes gateway restart` will not affect it and a gateway whose
`HERMES_HOME` is the default home never touches a profile at all. Compare each process's start
time against the plugin's mtime. A server older than the plugin cannot have loaded it.

Check plugin registration from the installed scripts directory:

```bash
bash ~/.hermes/skills/revenium/scripts/plugin-status.sh
```

Listing the bundled source directory reported "present" throughout the nine-day
outage. Hermes does not discover plugins there. `plugin-status.sh` checks both
registration and runtime activity:

| Exit code | Meaning | Next step |
|-----------|---------|-----------|
| `1` | Not registered: the plugin directory is absent from a Hermes plugin-discovery root or it is not listed in `plugins.enabled` | Run `bash ~/.hermes/skills/revenium/scripts/install-plugin.sh` |
| `2` | Registered but not firing (liveness `stalled`): the plugin is placed and enabled, but the running gateway is not producing sentinels for recently-ended sessions | Restart the Hermes gateway so it reloads the plugin, then re-run `plugin-status.sh` to confirm |
| `0` | Healthy: the registration path is fine | The cause is elsewhere in this document; continue to the sections below |

If `plugin-status.sh` exits `0` but a fresh session ends without a marker, investigate
the classifier. Running `bash ~/.hermes/skills/revenium/scripts/cron.sh` again cannot
create a marker.

## Marker file present, no job record

The marker file exists but contains no line with `"kind": "job"`.

```bash
cat ~/.hermes/state/revenium/markers/<root-session-id>.jsonl | grep '"kind":"job"'
# (no output)
```

The LLM may have returned zero jobs (a valid result), the call may have failed or
all proposed labels may have failed validation. The file looks the same in each case.
Check the classifier logs. Nothing needs clearing or resetting. If every session on
the profile has task markers but no job, investigate the plugin as for a missing file.

## Markers directory mismatch (multi-profile / multiplexed installs)

The classifier writes the marker to one directory; the reporter reads from a
different one. The marker file exists on disk, but not where the reporter is looking.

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
If one gateway serves multiple profiles through namespaced session ids, check
`gateway.multiplex_profiles` across the fleet. Multiplexing changes how Hermes
resolves paths and makes mismatches more likely.

### A recorded deployment assumption, not a supported configuration

Some fleets use an external wrapper such as `cron-fleet.sh`. This skill neither
ships nor reads it and has no detection or compatibility logic for it.

This deployment assumes the wrapper sets `HERMES_HOME` to give each profile
its own Hermes home instead of multiplexing namespaced sessions. Cron and the
classifier then use the same per-profile `HERMES_HOME` and markers directory.

Do not run this repository's per-profile cron (`install-cron.sh` invoked
once per profile home) alongside such a wrapper. Two schedulers metering the same sessions
double-report: each scheduler maintains its own ledger view of what it has already reported, so
running both against the same profile's sessions produces duplicate `revenium meter completion`
calls for the same usage. Pick exactly one fleet-scheduling mode per profile and never mix them.

## Reporter runs before the classifier writes the marker

The marker eventually appears, but the completion had already been reported as
`uncategorized` on an earlier cron tick.

```bash
# Compare the ledger row's timestamp (field 4) against the marker's own job-record timestamp
grep "^HERMES:<root-session-id>:" ~/.hermes/state/revenium/revenium-hermes.ledger
# HERMES:<sid>:<total_tokens>:<now_ts>:<muid_or_synthetic>
```

The ledger line is **5 colon-delimited fields**, not 4: `HERMES:<session_id>:<total_tokens>:
<timestamp>:<muid>`. The timestamp is **field 4** (a millisecond-precision float, e.g.
`1785250329.656`), not the last field. The 5th field is a per-completion marker id (or, on the
zero-marker fallback path, a synthetic `unclassified-<timestamp>` value with no dots). That
synthetic muid means **no marker muid was consumed** by the row: it is written for a markerless
session, and also for a classified session's later growth, which now ships its latest
classification (`--task-type`, trace and job link) instead of `unclassified`. Look at the
`Reported:` log line to tell them apart: a carried row ends in ` carried_from=<muid> job=<id|none>`.
If you are comparing this timestamp against something else to check a timing race, use field 4.

The reporter defers a session until either the classifier's `.ready` sentinel
lands under the markers directory's `.ready/` subdirectory or the session ages past a settle
window, whichever comes first. If job inference is slow enough (heavy concurrent load, a slow
LLM call) that neither the sentinel nor the marker lands before the settle window elapses, the
reporter reports the session as `uncategorized` and never revisits it, even after the marker
eventually shows up.

A session whose **first turn** outlasts the settle window is a different case: the classifier
only fires when that turn ends, so the window would elapse while the session was still running.
While a healthy classifier is registered, the reporter keeps holding such a live session until its
markers land, for at most `REVENIUM_UNCLASSIFIED_MAX_HOLD_SECONDS` (default 7200) from its start;
the log shows `holding <sid> — live session awaiting its first classification`. A session past that
cap, or one whose classifier never answered, still falls back as described here. A subagent's
completions are held on the same terms until its root session's job marker lands (`holding <n>
subagent session(s) of <root>`), so they ship carrying the root's job.

Check the settle window in force on your host; do not assume the default:

```bash
crontab -l | grep -o 'REVENIUM_CRON_SETTLE_SECONDS=[0-9]*'
# no output means no override — the in-repo default of 600 seconds applies
```

Compare timestamps before changing the window. All four failures look alike in
Revenium. If inference regularly takes longer than the window, raise
`REVENIUM_CRON_SETTLE_SECONDS`. This is a capacity or timing problem.

## Reason codes in the metering log

Every time the reporter falls back to `uncategorized`, it also writes exactly one `reason=` line
to `revenium-metering.log` with one of three fixed reason codes. Grep the
log directly rather than guessing from the wire value alone:

```bash
grep 'reason=' ~/.hermes/state/revenium/revenium-metering.log | tail -20
```

| Reason literal | On-disk symptom | Next step |
|-----------------|------------------|-----------|
| `reason=plugin_unregistered` | `plugin-status.sh` reports the classifier is not registered (exit `1`) or registered but not firing (exit `2`): checked and reported FIRST, ahead of any marker-state reasoning | See "No marker file for the root session" above; run `plugin-status.sh` and follow its exit-code table |
| `reason=no_job_classified` | The plugin is registered and healthy, but the marker lookup found nothing usable: either no marker file yet or a marker file with no `kind:"job"` line | See "Marker file present, no job record" and "Reporter runs before the classifier writes the marker" above |
| `reason=marker_lookup_failed` | The plugin is registered and healthy, but reading the marker file itself raised an error (for example, something other than a plain file occupying that path or a permissions problem) | Inspect the marker path directly with `ls -la` and check ownership/permissions; this is not the same symptom as an absent file |

No in-plugin diagnostic could report `reason=plugin_unregistered` because the failure mode
means the plugin never loaded. The cron therefore performs this check.

---

Check `reason=` for registration problems (`plugin_unregistered`). Other causes
of `uncategorized` include read errors (`marker_lookup_failed`) and missing or
jobless markers (`no_job_classified`).
For "marker present, no job record", check the classifier logs. A zero-job result,
a failed LLM call and rejection of every proposed label all produce the same
`no_job_classified` code and marker file.
