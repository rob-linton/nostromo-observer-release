# Transferring NOSTROMO to a new machine

This repo carries the NOSTROMO orchestrator stack **plus** the operator-private
`~/.claude` state it depends on (bundled under [`nostromo-transfer/`](nostromo-transfer/)).
Everything travels over git — clone on the new machine, run one installer, bring
the stack up. Single-user by design; all logs and personal doctrine are intended
to come along.

## What travels

| Bundled in `nostromo-transfer/` | Restores to |
|---|---|
| `memory/` — 99 doctrine files + `MEMORY.md` index | `~/.claude/projects/<repo-cwd-slug>/memory/` |
| `global-CLAUDE.md` — user-level `~/.claude/CLAUDE.md` | `~/.claude/CLAUDE.md` |
| `skills/haos-demo/SKILL.md` | `~/.claude/skills/haos-demo/` |
| `settings.reference.json` — observer hooks (reference only) | merged via `install-hooks` |

The slash commands (`/tick`, `/orchestrate`, `/super-tick`, `/nostromo-watchdog`, …)
are already tracked under `.claude/commands/` and need no transfer.

## Restore on the new (Linux) machine

```bash
# 1. Clone anywhere; the installer adapts to the path.
git clone member8dc7eb7@example.invalid:review-maintainer/nostromo-observer.git ~/src/nostromo-observer
cd ~/src/nostromo-observer

# 2. Lay the private ~/.claude state back down.
./nostromo-transfer/install.sh          # memory + CLAUDE.md + haos-demo skill

# 3. Bring the stack up.
cd backend && cargo run -- install-hooks   # merges observer hooks into ~/.claude/settings.json (path-correct)
cd .. && ./broker/startup.sh               # regenerates ~/.observer-term/token (chmod 600)
./term/startup.sh                          # launches the fleet — see QUICKSTART.md
```

In the controller window's Claude session: `/orchestrate` → `/loop 5m /tick`
(optionally `/super-orchestrate` → `/loop 1h /super-tick`).

## Why the memory path adapts automatically

Claude Code stores project memory under a directory named after the project's
absolute path with every `/` replaced by `-` (macOS: `-Users-rob-src-nostromo-observer`;
Linux: e.g. `-home-rob-src-nostromo-observer`). `install.sh` computes
the correct slug from wherever you cloned, so just run it from inside the clone.

## Deliberately NOT transferred (regenerate / machine-specific)

- **Live credentials** — `~/.observer-term/token`, daemon auth, OAuth/session
  tokens. The broker mints a fresh token on first start; `.mcp.json` references
  it via `${OBSERVER_TERM_TOKEN}` only. Keeping tokens out of git history is the
  right call even for a solo transfer.
- **Runtime state** — `reports/orchestrator/*.jsonl`, broker/audit/bus logs,
  `history.jsonl`, sessions/plans/paste-cache. Ephemeral.
- **The full `settings.json`** — carries macOS paths, plugin marketplaces, and
  model prefs that don't apply on Linux. Use `install-hooks` (above), or merge
  just the NOSTROMO hooks from `nostromo-transfer/settings.reference.json`.

## Refreshing the package before a future transfer

Run on the **source** machine to re-pull the current `~/.claude` state into the
package, then commit:

```bash
./nostromo-transfer/refresh.sh
git add nostromo-transfer/ && git commit -m "chore(nostromo): refresh transfer package"
```

## Caveat: macOS-isms in `global-CLAUDE.md`

The user-level `CLAUDE.md` still contains macOS-specific disk-hygiene steps
(Trash paths, `sampleproject` rust-target cleanup). Harmless on Linux, but worth
trimming once landed on the new box.
