> **Historical instructions.** This document describes the original environment. For the isolated example, use the [current README](README.md) and [security notes](SECURITY.md).

# Orchestrator v2 quickstart

Five-minute path from clean checkout to a working orchestrator session.

## Prereqs

- macOS (Apple Silicon or Intel)
- `flutter` (3.41+) on `PATH`, `cargo` (1.93+), `claude` (Claude Code CLI)
  on `PATH`
- For Notification Center notifications: grant *Terminal*/*term* permission
  on first escalation prompt (or skip — escalations also surface in
  `ORCHESTRATOR_STATUS.md`).

## 1. Start the broker

```
./broker/startup.sh
```

What it does: builds the Rust binary if stale, kills any prior broker,
generates `~/.observer-term/token` (chmod 600) if absent, binds
`127.0.0.1:8910`, waits for `/healthz`. Should print `broker is up` in <5 s
on a warm cache.

## 2. Start one or more Crew term windows

```
./term/startup.sh
```

Default is **additive**: each invocation builds (if stale) and opens *another*
term window without touching existing ones. Run it five times for five
Crew; the existing windows keep running.

```
./term/startup.sh --restart   # kill all term windows, launch one fresh
```

Use `--restart` after pulling new code when you want every window on the
latest binary. (The script preserves the current behavior for a single
"replace and re-launch" workflow.)

The launch screen has two controls. Click **Add crew slot**, pick the
Crew clone directory (the v3 slot model registers the directory as a slot;
Crew are spawned on-demand into slots). A spawned Crew pane registers with
the broker, spawns `claude --dangerously-skip-permissions` in the picked cwd,
and after ~2.5 s of Claude TUI activity flips `ready=true` so the orchestrator
will act on it.

## 3. Start the XO term window

Click **Start XO** in any term window (or relaunch the app). The
XO (controller) spawns `claude` in this repo with `OBSERVER_TERM_TOKEN` injected
into its env. Inside that Claude session, `.mcp.json` is auto-discovered and
the `term-broker` MCP shows up — verify with `/mcp` if you like.

## 4. Edit MASTER_PLAN.md

In a separate terminal:

```
$EDITOR MASTER_PLAN.md
```

Fill in the **Overall mission**, **Per-Crew assignments** table (the
`label` column matches the basename of each Crew clone dir by default),
and tighten the denylist if needed.

## 5. /orchestrate

In the XO term window, type:

```
/orchestrate
```

The XO verifies the broker is reachable, then enters `/loop 10m
/tick`. Walk away. Come back in 20 min and read `ORCHESTRATOR_STATUS.md`
or tail it from another terminal: `tail -f ORCHESTRATOR_STATUS.md`.

## Manual overrides

While `/orchestrate` is running, you can:

- **Drop into any Crew term and type** — broker marks that pane
  `user_active=true` for 60 s after each keystroke; /tick will skip it.
  Stop typing for 60 s and it goes back into the loop.
- **Press Cmd+P** in any term window — toggles hard pause (title bar shows
  ⏸). /tick skips paused panes indefinitely; Cmd+P again to resume.
- **From the XO**: `/pause <label>`, `/unpause <label>`, `/send
  <label> <text>`, `/control <label> C-c` for targeted actions.

## Stop

In the XO: `/orchestrate-stop` (or Ctrl+C). Crew and term
windows keep running; you can take over typing directly. To stop the broker
itself: `pkill -x nostromo-broker`.

## Fleet console (Flag Bridge) — optional

To watch (and, with a control-scope code, drive) several ships from one browser,
stand up the **Flag Bridge** console (`flagbridge/`, `:8930`, its own `flag` login)
per `DEPLOY.md`; then on each ship mint a **Docking Code** from the XO window's
DOCKING panel (or `bin/nostromo-dock.sh mint`, never inside Claude Code) and paste it
into the console's DOCK form: `code → VERIFY → DOCK`. Topology + the console's
browser UI are in `ARCHITECTURE.md`.

## Files

- `~/.observer-term/token` — bearer token (chmod 600)
- `~/.observer-term/mint.token` — term-only Docking-Code mint token (Flag Bridge)
- `~/.observer-term/audit-YYYY-MM-DD.jsonl` — server-side audit log
- `~/.observer-term/recent.json` — recent Crew cwds (UI quality-of-life)
- `~/.observer-term/broker.log` — broker stdout/stderr
- `reports/orchestrator/orchestrator-YYYY-MM-DD.jsonl` — per-tick decisions
- `reports/orchestrator/escalations.jsonl` — escalations (denylist, drift,
  loop-break, stuck-busy, persistent topic-overlap)
- `reports/orchestrator/agent-state.json` — rolling per-agent topic + git
  snapshot
- `reports/orchestrator/pane-state.json` — per-pane cross-tick state
- `reports/orchestrator/collisions.jsonl` — file-level / topic-level overlap events
- `ORCHESTRATOR_STATUS.md` — XO-rewritten every tick

## Troubleshooting

- **Token mismatch** ("XO can't see panes"): the broker token
  rotated or the XO term started before the broker. Restart both:
  `pkill -x nostromo-broker; ./broker/startup.sh` then `./term/startup.sh` and spawn
  a fresh XO window.
- **Port 8910 in use**: `lsof -ti:8910 | xargs kill -9` then re-run
  `./broker/startup.sh`.
- **Crew stuck at `ready=false`**: the warm-up detector waits to see
  Claude's prompt frame chars. If Claude crashed at startup, check the
  Crew term window itself for output. The term will report `[term]
  claude exited with code N` if the child died.
- **Notification permission denied**: not a blocker. STATUS.md leads with
  a `🚨 ESCALATIONS` section when there are unack'd entries, so you'll see
  them by tailing the file.
- **Cmd+P doesn't toggle**: the term window must have keyboard focus.
  Click into the body first.
