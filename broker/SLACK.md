# Broker-owned Slack (one-time setup)

NOSTROMO's controller talks to Slack **through the broker** using the broker's own
Slack app token — **independent of the Claude account**. This is the permanent fix
for the old breakage where swapping the Anthropic account (auto-failover or manual)
clobbered the Slack MCP's OAuth token (it lived inside `~/.claude/.credentials.json`
under `mcpOAuth`) and forced a manual re-authentication after every swap and every
controller start.

With this, account failover can never touch Slack and there is **no per-start
re-auth** — the token lives at `~/.observer-term/slack.token`, which nothing swaps.

## MCP tools (controller-side)

- `slack_send(channel, text)` — post a message. `channel` is a name (with or without
  `#`) or a channel id. Returns `{ok, channel, ts}`.
- `slack_poll(channel, since_ts?, limit?)` — read recent messages (oldest-first).
  Pass `since_ts` (a prior poll's `latest_ts`) to get only newer messages. Returns
  `{ok, channel, messages:[{ts,user,bot_id,text}], latest_ts}`. Skip any message whose
  text starts with the `🛰️` marker when polling — those are NOSTROMO's own posts.

## One-time setup (operator)

1. **Create a Slack app** at <https://api.slack.com/apps> → *Create New App* →
   *From scratch*, in your workspace.
2. **Add Bot Token scopes** (OAuth & Permissions → *Scopes* → *Bot Token Scopes*):
   - `chat:write` — post messages
   - `channels:read`, `channels:history` — resolve + read **public** channels
   - `groups:read`, `groups:history` — resolve + read **private** channels
     (the `nostromo-<login>-*` channels are private)
3. **Install to workspace** (OAuth & Permissions → *Install to Workspace*) and copy
   the **Bot User OAuth Token** (starts with `xoxb-`).
4. **Store the token** (never in `~/.claude`):
   ```
   umask 077
   printf '%s\n' 'xoxb-…' > ~/.observer-term/slack.token
   chmod 600 ~/.observer-term/slack.token
   ```
   (Or set `OBSERVER_SLACK_TOKEN=xoxb-…` in the broker's environment — the env var
   takes precedence over the file when both are present.)
5. **Invite the bot** to every channel it must use — the three per-login channels
   `nostromo-<login>-inform` / `-ask` / `-plan` and the shared `#nostromo-bus`:
   in each channel, `/invite @<your-app-name>`.
6. **Restart the broker** (`./broker/startup.sh`). On start it logs
   `slack: configured (broker-owned token …)` when the token is present, or a
   `not configured` hint when it's absent.

## Verify

From the controller (or any MCP client), `slack_send` to one of your channels and
`slack_poll` it back. A `slack {method} error: not_in_channel` means the bot wasn't
invited to that channel (step 5); `channel_not_found` means the name/id is wrong or
the bot lacks the read scope for that channel type.

## Notes

- The bot posts **as the app**, not as your user — so unlike the old MCP path
  (which authenticated as the operator's own account), NOSTROMO's posts are clearly
  attributable to the app. Keep leading every NOSTROMO post with `🛰️` so polling can
  still skip its own messages.
- The token is a workspace credential on a single-user box; `0600` is the bar. It is
  never serialized outward and never enters `~/.claude/.credentials.json`, so the
  account-usage failover in `broker/src/usage.rs` cannot affect it.
