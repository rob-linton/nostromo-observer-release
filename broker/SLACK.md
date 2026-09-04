# Broker-owned Slack (one-time setup)

NOSTROMO's controller talks to Slack **through the broker** using the broker's own
Slack app token — **independent of the Claude account**. This is the permanent fix
for the old breakage where swapping the Anthropic account (auto-failover or manual)
clobbered the Slack MCP's OAuth token (it lived inside `~/.claude/.credentials.json`
under `mcpOAuth`) and forced a manual re-authentication after every swap and every
controller start.

With this, account failover can never touch Slack and there is **no per-start
re-auth** — the token lives at `~/.observer-term/slack.token`, which nothing swaps.

## One bot for everything (operator directive 2026-09-04)

**A single Slack app / bot token serves ALL of NOSTROMO's Slack** — the per-login
`-inform`/`-ask`/`-plan` channels, the shared `#nostromo-bus`, **and** the Fleet
Inbox** (the fleet channels + the pinned digest). There are **no** per-ship,
per-Flag-XO or per-console Slack apps: the console's digest, every ship's inbox
timer, and the bus all authenticate as this one bot with this one token. (This
supersedes the earlier "one app today → a per-ship app per ship in S2" plan — the
operator directed "just use the existing bot for everything.") The bot posts *as
the app*, so its own posts are attributable; the `🛰️` marker + per-channel cursor
still let polling skip them, and the operator allowlist
(`~/.observer-term/slack-operators.json`) is what distinguishes a genuine operator
reply from anyone else.

## MCP tools (controller-side)

- `slack_send(channel, text)` — post a message. `channel` is a name (with or without
  `#`) or a channel id. Returns `{ok, channel, ts}`.
- `slack_poll(channel, since_ts?, limit?)` — read recent messages (oldest-first).
  Pass `since_ts` (a prior poll's `latest_ts`) to get only newer messages. Returns
  `{ok, channel, messages:[{ts,user,bot_id,text,author_kind,is_operator}], latest_ts}`.
  `author_kind` is `"bot"` or `"user"`; `is_operator` is true only for a `user`
  message whose author is in the operator allowlist (a bot is **never** the
  operator — R-3.1). Skip any message whose text starts with the `🛰️` marker when
  polling — those are NOSTROMO's own posts.

The broker also drives the **Fleet Inbox** (H16) with this same token: the 20 s
timer posts `ask_operator` questions and acks to the ask channel, reads operator
replies (`conversations.history`), and the console edits a pinned digest
(`chat.update` + `pins.*`) and reads thread replies (`conversations.replies`) — all
as this one bot. See §9.6 of the plan.

## One-time setup (operator)

1. **Create a Slack app** at <https://api.slack.com/apps> → *Create New App* →
   *From scratch*, in your workspace.
2. **Add Bot Token scopes** (OAuth & Permissions → *Scopes* → *Bot Token Scopes*).
   One bot needs the union of the mirror/ask/plan/bus scopes **and** the Fleet-Inbox
   digest scopes:
   - `chat:write` — post messages **and edit them** (the pinned digest uses
     `chat.update`, same scope)
   - `channels:read`, `channels:history` — resolve + read **public** channels
     (also serves `conversations.replies` for digest thread replies)
   - `groups:read`, `groups:history` — resolve + read **private** channels
     (the `nostromo-<login>-*` channels are private)
   - `pins:read`, `pins:write` — find, pin and re-find the Fleet-Inbox digest
   - `users:read`, `users:read.email` — `users.lookupByEmail` to capture the
     operator's Slack user id into the allowlist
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
   `nostromo-<login>-inform` / `-ask` / `-plan`, the shared `#nostromo-bus`, and
   (once the fleet migration in S7 lands) the four fleet channels
   `#nostromo-fleet-{inform,ask,plan}` + `#nostromo-bus`: in each channel,
   `/invite @<your-app-name>`. The **same** bot is invited to all of them.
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
