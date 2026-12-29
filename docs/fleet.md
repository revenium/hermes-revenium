# Multi-profile / fleet installs

[← Documentation index](README.md)

A skill install under `~/.hermes/` meters only the default profile. Each named profile needs a classifier, hooks and a cron entry targeting `~/.hermes/profiles/<name>/`. From a clone install, install for every profile or name the ones to meter (the installers come only with the repository's `install.sh`):

```bash
bash ~/.hermes/skills/revenium/scripts/install.sh --all-profiles
# or specific profiles:
bash ~/.hermes/skills/revenium/scripts/install.sh --profile gtm --profile qa
```

The installer checks consent separately for each profile. For unattended installs, supply `--grant` and `--deny` for unanswered permissions. The same flags apply to every selected profile. Run the installer separately if the answers differ.

Revenium separates spend by AGENT. `REVENIUM_AGENT_NAME` defaults to `Hermes-<profile>`
for named profiles and `Hermes` for the default profile.

Use `organizationName` for a company or product (for example, `tableforone`), never an
agent. Completions, tool events and `jobs create` use the same ORGANIZATION so each job
and its transactions share that attribution. Pass `--organization-name <name>` to
`install.sh` or `setup-guardrails.sh` to set it non-interactively. Each profile's
`config.json` retains the value even with `--skip-guardrails`.

The crontab marker `# hermes-revenium-metering-<profile>` keeps a new installation from
overwriting another profile's entry. The installer reconciles entries left by a
`~/.hermes` reset. `uninstall-cron.sh` removes every profile's entry.

Headless gateways never display the hook approval prompt. Fleet installs run `install-hooks.sh --auto-accept`. This sets `hooks_auto_accept: true` for the entire profile, so review its other shell hooks first. For tool capture alone, `install-hooks.sh --metering-only` registers only `post_tool_call`. Hook approval does not replace consent.

Set `REVENIUM_SQUAD_NAME` to group completions across profiles under one SQUAD without
changing each profile's AGENT. See *Squad grouping across the fleet* in
[`references/setup.md`](../skills/revenium/references/setup.md) for the resolution
order.

## Per-profile facts that bite

### The process serving the profile must restart before its plugin loads — and it is often not the gateway

Hermes discovers plugins separately for each profile. The installer copies the
classifier to `~/.hermes/profiles/<name>/plugins/`, but the running process keeps its
original code. Completion metering can continue without errors while you see
`traceType: uncategorized` and no markers, jobs or tool events.

Identify the process serving the profile before you restart it:

```bash
ps -axo pid,lstart,command | grep -E 'hermes.*(serve|gateway run)' | grep -v grep
```

- `gateway run` → `hermes gateway restart` (or `hermes-gateways restart`). Check its
  `HERMES_HOME` first: on a desktop host it commonly serves only the default home and
  leaves named profiles untouched.
- `--profile <name> serve` → spawned by the Hermes desktop app. Quit and reopen the app;
  restarting the gateway won't reload the classifier in these processes.

`install.sh` tries to restart the gateway, but it does not restart desktop-managed `serve`
processes.

### "Registered" is not "loaded"

`plugin-status.sh` checks registration in `config.yaml`. With `classifyTasks` on, look for new markers after a turn to confirm that the running process loaded the classifier.

### Upgrades must name the profiles again

All profiles share the skill tree. Each profile you omit keeps its old classifier. See [Upgrading](upgrading.md).

### Fleet mode never prompts, so it skips guardrail creation

The parent installer can prompt for consent and credentials. The per-profile installer skips guardrail creation unless you pass both `--hard-limit` and `--period`. It leaves existing `ruleIds` alone. Enable `enforceBudgets` separately for each profile that should check its rules.

### Dashboards must filter on the per-profile agent

Spend for profile `ent` arrives as agent `Hermes-ent`. A view scoped to `Hermes` will not
show it and a budget rule filtered `AGENT:IS:Hermes` will never match it.

### State is per-profile too

Ledgers, markers, `config.json` and `guardrail-status.json` all live under
`~/.hermes/profiles/<name>/state/revenium/`. Point diagnostics at the profile you mean:

```bash
bash ~/.hermes/skills/revenium/scripts/diagnose.sh --profile ent
```

Without a flag, `diagnose.sh` checks the default profile. If a profile looks inactive,
check the last section for its ledger size and last cron run.

## Deployment modes

Run one gateway process per profile if you want every profile metered. Revenium classifies and reports only the sessions of the profile its process runs in, and reads consent only from that profile's state.

If you share a gateway (`gateway.multiplex_profiles: true`), only the default profile's sessions are classified and metered. The classifier and the cron use the session's `profile_name` (or the `agent:<profile>:…` namespace when the row has none) to tell which profile owns a session. A session another profile owns, or a subagent of one, gets no model call and no marker and is never reported. Nothing is written for it in either profile's state. Each reporter counts these sessions in its Done line in `revenium-metering.log`: `other-profile N` (`hermes-report.sh`), `other-profile-skipped-sessions=N` (`api-event-report.sh`) and `Other-profile N.` (`tool-event-report.sh`). A non-zero count means those sessions need their own gateway.

If you use the `revenium` plugin instead of cron, the first hook for each profile starts its own scheduler in that process. It skips a run if it cannot verify the profile context. Check `hermes revenium status` in the affected profile.

Set `REVENIUM_CRON_SETTLE_SECONDS` (default 600s) above the longest time job inference
can take. Once you report a completion without a job marker, you can't link it later.

For the full procedure, see
[`references/setup.md`](../skills/revenium/references/setup.md) → *Multi-profile / fleet
installs*.
