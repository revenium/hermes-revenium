# Subscriber Attribution

[← Documentation index](README.md)

To group spend by the person, bot or app that prompted Hermes, grant `reportToRevenium` and `attributeSubscribers`. Without attribution consent, the reporter omits subscriber flags. For email sessions, `--subscriber-id` includes the plaintext address by default.

## The dimension

`resolve_subscriber_id` in `common.sh` reads `sessions.user_id` from `state.db`. It
never uses `display_name`. On the reference host, 146 of 275 Slack rows hold the
*channel* ID in `display_name` and 98 more are empty. Falling back to that field
would attribute spend to channels.

`subscriber-names.sh` reads `json_extract(origin_json,'$.user_name')` separately to
put a name next to the ID. The name never determines the ID.

The `<source>:<id>` prefix distinguishes actors across platforms
(`slack:U02C12JG78F`, `email:jane@corp.example`, `webhook:spike-test`). A subagent
inherits its root session's actor through the same lookup that resolves
`--agentic-job-id` and the squad dimensions. The lookup treats bots and apps like
people. On the reference host, an app accounted for the most Slack spend.

If the reporter can't resolve an actor, it sends no subscriber flags. This covers
`cli`, `cron`, `tui` and sessions without a usable identity. On the reference host, 97% of sessions had no resolvable actor and accounted for 92% of cost. The golden fixtures check that the reporter's arguments remain byte-identical for unattributed sessions.

All four `meter completion` paths support subscriber attribution (SUB-05):

- Completions without markers in `hermes-report.sh`
- Completions split across markers in `hermes-report.sh`
- Auxiliary usage in `hermes-report.sh` (`report_auxiliary_usage`)
- Individual API events in `api-event-report.sh`

Each path checks the installed `revenium` CLI for `--subscriber-id` and
`--subscriber-email` (`SUBSCRIBER_CLI_CAPABLE`, `SUBSCRIBER_EMAIL_CLI_CAPABLE`).
Metering continues without unsupported flags.

## The email switch

For the `email` source, the reporter also sends `--subscriber-email` in plaintext by
default.

| Setting | Values | Default |
|---|---|---|
| `subscriberEmailMode` (`config.json`) | `plaintext` \| `obfuscated` | `plaintext` |
| `REVENIUM_SUBSCRIBER_EMAIL_MODE` (environment) | `plaintext` \| `obfuscated` | Unset |

The environment variable overrides `config.json`. As with `eventMeteringMode` and `auxMetering`, `resolve_switch_setting` falls back to the default for an unknown value. A typo here sends the plaintext address and produces one warning per run.

**The switch covers the `email` source only.** A Slack member ID
(`slack:U02C12JG78F`) or webhook token remains readable in `--subscriber-id` and in
the metering log in either mode. Neither source sends `--subscriber-email`.

## What "obfuscated" means, and what it does not achieve

In `obfuscated` mode, `--subscriber-id` contains `email:` followed by the full
lowercase hexadecimal SHA-256 digest of the address. The reporter omits
`--subscriber-email` because that field requires a reachable address. You can still
group completions by ID.

The hash is unsalted so the same address produces the same ID across hosts, profiles
and reinstalls. A per-install salt would have to survive reinstalls and match across
profiles. The skill stores no new state under `STATE_DIR` for hashing.

The digest hides the address from casual inspection of a dashboard or export. Anyone
who can guess an address can hash it and compare the result with the ID. A list of
likely addresses works the same way.

If you report an address in both modes, Revenium records two permanent IDs. You cannot amend or delete earlier rows. Revenium has no link between the plaintext and hashed IDs.

Both `hermes-report.sh` and `api-event-report.sh` call
`warn_subscriber_mode_flip_once`. The first reporter to detect a change from the
previously observed mode warns that the history has split and neither set of rows
can change. A shared sentinel directory prevents repeat warnings on later ticks.

## Mapping a shipped id back to a human

`meter completion` has no `--subscriber-name` flag. To look up a name for
`slack:U02C12JG78F`, run the read-only script locally:

```
skills/revenium/scripts/subscriber-names.sh [--quiet] [--profile PROFILE]
```

By default, `hermes_profile_homes` lists every profile home on the host, starting
with the default. Each gateway may have its own database, so checking only
`$HERMES_HOME` can miss actors. Use `--profile <name>` to restrict the lookup to one
home.

The script opens each `state.db` with `mode=ro` and pairs the ID from
`resolve_subscriber_wire_pair` with the name at `json_extract(origin_json, '$.user_name')`. Both `hermes-report.sh` and `api-event-report.sh` use the same ID
lookup. Each profile's `config.json` controls its email mode unless you export `REVENIUM_SUBSCRIBER_EMAIL_MODE`, which overrides every profile in the lookup. One table can otherwise show plaintext for one profile and `email:<64-hex>` for another. The script can still display recorded names when consent suppresses the ID.

The exit code describes the local lookup:

| Exit | Meaning |
|---|---|
| `0` | Every resolved subscriber ID has at least one recorded name. |
| `10` | At least one resolved subscriber ID has no name. |
| `1` | No inspected home had a readable `state.db` with a `sessions` table. |

The script prints these exact markers:

| Marker | Meaning |
|---|---|
| `UNRESOLVED:no-name-recorded` | The ID resolved but Hermes recorded no name. |
| `UNRESOLVED:no-origin_json-column` | The profile's `sessions` table lacks `origin_json`. |
| ` [AMBIGUOUS]` (suffix) | Hermes recorded multiple names for this ID. The script shows them together. |
| ` [ALTERED]` (suffix) | The query replaced a control character in the name with `?`. |
| `NO-ID:rejected` | `resolve_subscriber_id` rejected the `source`/`user_id` pair. |
| `NO-ID:unsafe` | The `source` or `user_id` contained unsafe characters. The script prints only the session count for that actor. |

**Do not paste `subscriber-names.sh` output into a support ticket.** It contains
unmasked identity data. The script writes only to stdout and leaves
`revenium-metering.log` byte-identical even on failure or an empty result. Use
`diagnose.sh` output for support tickets.

The script lists actors without recorded names and marks them unresolved. It never
substitutes `display_name`, which can contain a Slack channel ID.

## The CLI gap, and the corrected record

`meter completion --help` lists `--subscriber-id` and `--subscriber-email` but no
`--subscriber-name` or equivalent flag. Use the local mapping script for SUB-09.

The earlier roadmap attributed the decision against provisioning subscribers to a
permission error. The live probes on 2026-09-28 with `revenium 1.5.0 (0f5f3a7)`
against tenant `aL7ZRO2` showed different results for listing and lookup:

- `revenium subscribers list` → HTTP 403, `{"error":"Access denied..."}`.
- `revenium subscribers lookup --email <address>` → HTTP 404,
  `{"error":"Resource not found."}`.

The tenant denied listing. Lookup returned no match for the addresses tested. Neither result establishes permission to create a subscriber.

`revenium subscribers create` requires `--email`. The project's `state.db` had no
email addresses for Slack actors. `subscriber-names.sh` maps IDs locally without
inventing addresses or creating subscriber records in Revenium.

The only `subscribers create` probe used `--dry-run`, which doesn't call the API.
A dry run on this CLI also gave a misleading result for the ROI outcome-metrics
append. Whether creation would succeed with a real email address remains unverified.
