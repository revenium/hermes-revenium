# Subscriber Attribution

[← Documentation index](README.md)

`--subscriber-id` identifies the person, bot or app that prompted Hermes. Use it to
group spend by actor across sessions, jobs and squads. For email, the default ID
includes the address in plaintext.

## The dimension

`resolve_subscriber_id` in `common.sh` reads `sessions.user_id` from `state.db`. It
never uses `display_name`. On the reference host, 146 of 275 Slack rows hold the
*channel* id in `display_name` and 98 more are empty. Falling back to that field
would attribute spend to channels.

`subscriber-names.sh` reads `json_extract(origin_json,'$.user_name')` separately to
put a name next to the ID. The name never determines the ID.

The `<source>:<id>` prefix distinguishes actors across platforms
(`slack:U02C12JG78F`, `email:jane@corp.example`, `webhook:spike-test`). A subagent
inherits its root session's actor through the same lookup that resolves
`--agentic-job-id` and the squad dimensions. The lookup treats bots and apps like
people. On the reference host the largest Slack spender by cost is an app.

If the reporter can't resolve an actor, it sends no subscriber flags. This covers
`cli`, `cron`, `tui` and sources missing both `user_id` and `origin_json`. On the
reference host, 97% of sessions had no resolvable actor and accounted for 92% of cost.
The golden fixtures check that the full argv remains byte-identical.

All four `meter completion` paths support subscriber attribution (SUB-05):

- `hermes-report.sh`'s markerless completion site
- `hermes-report.sh`'s marker-split completion site
- `hermes-report.sh`'s auxiliary-usage pass (`report_auxiliary_usage`)
- `api-event-report.sh`'s per-record event site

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

The environment variable takes precedence over `config.json`. As with
`eventMeteringMode` and `auxMetering`, `resolve_switch_setting` falls back to the
default for an unrecognized value. Here that means `plaintext`, with one warning per
run.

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

**Changing modes splits the history of each affected email actor across two
permanent IDs.** Revenium metering is append-only. You cannot amend or delete
earlier rows and Revenium has no link between the plaintext and hashed IDs.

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
lookup. Each profile's `config.json` controls its email mode, subject to the process
environment for the default profile. One table can therefore show plaintext for one
profile and `email:<64-hex>` for another.

Exit codes:

| Exit | Meaning |
|---|---|
| `0` | every resolved subscriber id (an actor whose id ships) has at least one name |
| `10` | at least one resolved subscriber id has no name |
| `1` | could not determine: no inspected home had a readable `state.db` with a `sessions` table |

The script prints these exact markers:

| Marker | Meaning |
|---|---|
| `UNRESOLVED:no-name-recorded` | the actor resolved to an id, but no name was ever recorded for it |
| `UNRESOLVED:no-origin_json-column` | this home's `sessions` table has no `origin_json` column at all |
| ` [AMBIGUOUS]` (suffix) | this actor has recorded two or more distinct names; both are shown |
| ` [ALTERED]` (suffix) | the recorded name contained a transport control character, replaced with `?` before it ever left the query |
| `NO-ID:rejected` | the actor's `source`/`user_id` pair failed `resolve_subscriber_id`'s own safety check |
| `NO-ID:unsafe` | the raw `source` or `user_id` itself was transport-unsafe; no raw bytes are ever printed for this actor, only its session count |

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

The tenant denied listing but allowed lookup. None of the addresses tested matched
a subscriber. Neither result establishes permission to create one.

`revenium subscribers create` requires `--email`. The project's `state.db` had no
email addresses for Slack actors. `subscriber-names.sh` maps IDs locally without
inventing addresses or creating subscriber records in Revenium.

The only `subscribers create` probe used `--dry-run`, which doesn't call the API.
A dry run on this CLI also gave a misleading result for the ROI outcome-metrics
append. Whether creation would succeed with a real email address remains unverified.
