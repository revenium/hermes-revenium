# Agent attribution after v1.4

[Documentation](../README.md)

Keep your saved `AGENT:IS:` filters. Subagents inherit the root session's agent name. The current marker writers omit `agent`, so the reporter falls back to `REVENIUM_AGENT_NAME` as before.

The Revenium CLI supports squad grouping starting with v1.3.0. Older versions omit all three flags.

| Flag | Value |
|---|---|
| `--squad-id` | Root session ID shared across the delegation tree |
| `--squad-name` | First nonempty value from `REVENIUM_SQUAD_NAME`, the root marker's agent name or `REVENIUM_AGENT_NAME` |
| `--squad-role` | `root` or `subagent`, regardless of the task |

To group profiles together, set the same `REVENIUM_SQUAD_NAME` on each. Otherwise each `Hermes-<profile>` name gets its own group.

Review [classification consent](../privacy.md) when upgrading. Both interactive and scheduled sessions can now send excerpts to your model provider. The classifier can run after a turn as well as at session end.
