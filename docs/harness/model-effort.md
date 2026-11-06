# Launch-time and per-turn model settings

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
## The launch flag
- Every pane, XO or crew, pty or headless, starts `claude` with `--effort <level>` (default `high` since 2026-11-06, was `xhigh`) and
  `--settings '{"ultracode":false}'` (`kNoUltracodeArgs` in `term/lib/src/claude_args.dart`). The second
  flag matters: any settings source holding `"ultracode": true` would otherwise switch ultracode on and
  beat `--effort`. Flag settings outrank user, project and local settings (only managed/policy settings
  outrank them) and merge with them.
- The level comes from `.env` `OBSERVER_TERM_EFFORT`, resolved by `resolveSpawnEffort(env)` in
  `term/lib/src/effort.dart`: `low` / `medium` / `high` / `xhigh` / `max` give that level; `0` / `false`
  / `off` / `no` / `none` / `default` / empty give no flag (the account default); anything else warns on
  stderr and falls back to the default. `ultracode` is refused on purpose (operator 2026-09-23: no
  ultracode). When `OBSERVER_TERM_EFFORT` is unset, the legacy `OBSERVER_TERM_ULTRACODE` still works: a
  falsy value drops the flag, anything else means the default.
- At launch the term never types `/effort <level>`: an interactive one would also save the level as the
  login's default in `~/.claude/settings.json`, and `/clear` keeps the launch level anyway. It sends the
  read-only `/effort current` to headless workers (below); the one typed `/effort <level>` is a relayed
  change to a pty worker (the last section), which may save that default too (not verified).
- A `CLAUDE_CODE_EFFORT_LEVEL` in the term's environment reaches every pane (`term/lib/src/env.dart`
  passes the `CLAUDE_` prefix) and overrides `--effort`. Leave it unset.
- **An XO still in ultracode after an update is running old code.** A running term keeps the code it
  launched with, including its Start-XO and recovery paths: pull, then `./term/startup.sh --restart` on
  the XO's host.

## Headless (stream-json) crew
- No pty, so nothing to type into. Effort is the same launch flag (`_startHeadless` hands the resolved
  level to `HeadlessWorker`); the transcript header shows the level (or `default`).
- The model is inherited from the XO at spawn and reconciled live by `broker/src/model_relay.rs`: a
  controller `/model` change reaches the worker term, which sends `/model <x>` as an ordinary stdin turn.
  Slash commands cost no model tokens. A headless pane on the wrong model is a relay fault there.
- A stream-json `claude` emits `system/init` only after its first stdin turn; with none, the broker
  reports `headless_state=starting`, which `/tick` leaves alone. So the term sends `/effort current`
  (`kHeadlessInitTurn`) as a new worker's opening turn and again on a genuine broker reconnect; it reads
  the effort and changes nothing.
- Never pair `send_input` with `send_control(enter)` on a headless pane: the stdin turn submits itself,
  and `enter` / `esc` / `C-d` do nothing there.
- The headless process needs a session-leader launcher (`sessionLeaderCommand` in
  `term/lib/src/claude_args.dart`): `setsid` on Linux, perl's `POSIX::setsid` plus `exec` on macOS,
  which has no `setsid` binary.

## Crew follow the XO's effort (operator 2026-09-24)
- Change the XO's effort with `/effort <level>` in the XO or the Flag Bridge console's EFFORT selector, and
  every worker follows within about 5 s (the relay polls every 5 s). A pty worker has `/effort <level>` plus
  Enter typed in; a headless worker gets a session-only stdin turn. The worker window's top status line
  shows the level the worker reports.
- `broker/src/effort_relay.rs` reads the XO's level off its screen: the mode-line badge, the session
  banner, the `Set effort level to …` reply under a typed `/effort`, or a custom status-line field. It
  adopts a level only when one of those changes, so a lingering old line cannot flip it back.
- It then sends `SetEffort` to each worker not already at that level; a headless worker gets it only
  after its opening `/effort current` has answered, so a worker already at the level gets no turn. The
  worker applies it as a free `/effort <level>` turn (headless: session-only, no settings write).
- A worker spawned later starts at the XO's level (`OBSERVER_TERM_SPAWN_EFFORT` → `--effort`).
- Ultracode is not relayed. Relayed sends go through the normal send guards: paused, user-active or
  not-ready workers are retried later.
~~~~
