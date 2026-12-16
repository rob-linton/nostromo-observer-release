# nostromo-remote: "remote hands" for NOSTROMO crew

A wrapper named `claude` that lets one fleet's headless crew lanes run their `claude` process, and
with it every tool they run (git, cargo, flutter, tests), on a remote VM over SSH. The XO, broker
and term stay on noded and drive the lane exactly like a local one. This is Option A of
`reports/orchestrator/observer-multi-fleet-comms-2026-12-13.md` (Captain GO 13 Dec 2026 17:15).

**Status: built, tested and prepared, NOT installed.** Nothing on noded uses it until `install.sh --apply`.

## How it works

The term starts a headless crew member as `setsid claude -p --input-format stream-json
--output-format stream-json --verbose [--effort L] --settings <json> [--model M] ...
--dangerously-skip-permissions [--agents <json>] [--append-system-prompt <text>]`
(`term/lib/src/headless_worker.dart:292`, `term/lib/src/claude_args.dart:79`). The running terms'
PATH starts with `/home/reviewer/.local/bin` and they cannot be restarted, so the install point is
the claude installer's symlink `~/.local/bin/claude`, re-pointed at `bin/claude` here.

- **Working folder not mapped** (every lane today, the XO and every other claude on noded): the
  wrapper `exec`s the real claude with the same argv, environment and stdin. Same pid, no output of
  its own; the only difference a child can see is `_`, which bash sets. The real claude is
  `REAL_CLAUDE=` in `real-claude.conf` (written by install.sh, an absolute
  `~/.local/share/claude/versions/<v>` path). If that is missing, not executable, or turns out to be
  the wrapper, the newest executable in `~/.local/share/claude/versions/` is used. It never resolves
  to `~/.local/bin/claude`, the wrapper or a copy of it (files under 1 MB carrying
  `NOSTROMO_REMOTE_WRAPPER_MARKER`); with nothing real it exits 127 with one line.
- **Working folder mapped**: the wrapper `exec`s
  `ssh -T -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4
  -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519_fleet <user@host> "exec bash -c '<supervisor>'"`.
  The wrapper's pid becomes the ssh process (it keeps `NOSTROMO_WORKER_MARKER`), so the term's group
  kill and the reaper still find it on noded.
- **The supervisor on the VM** `cd`s, exports the allowlisted env (values `printf %q`), reads the
  OAuth token from the VM's own file with the `read` builtin, then:
  - starts claude with `setsid` (pid = pgid = sid) and a per-session nonce `NOSTROMO_REMOTE_SESSION`
    in its environment, which all its descendants inherit;
  - feeds claude's stdin through a `cat` relay over a private fifo, so the supervisor can see stdin
    EOF without touching the bytes. claude's stdout is ssh's stdout, untouched;
  - runs a watchdog that checks every second. If sshd (its parent) is gone, it reaps at once. If stdin
    hits EOF while sshd lives, it gives claude 2 s to exit by itself, then reaps. A reap sends TERM,
    waits 5 s, then sends KILL, to claude's process group **and** every process carrying the nonce.
    The nonce matters because Claude Code runs each Bash-tool command in its own session (measured
    13 Dec on a live crew claude: its `bash -c` child had its own pgid and sid), so a group kill alone
    misses the long builds;
  - when claude exits by itself, it reaps any leftovers (they would hold ssh's stdout open and keep
    the session alive), then exits with claude's exit code;
  - logs start/reap/exit lines to `~/.cache/nostromo-remote/watchdog.log` on the VM.
- **No secret on any command line.** Local `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN` and `OBSERVER_TERM_TOKEN` are never forwarded (tests check the ssh argv).
- One line per start goes to `wrapper.log` (time, local/remote, host, cwd, pid, argc), never argv.

### Environment forwarded to the VM (explicit list in `bin/claude`)

| Variable | Why |
|---|---|
| `NOSTROMO_WORKER_MARKER` | the term's per-worker ownership marker (`headless_worker.dart:296`) |
| `NOSTROMO_LANE_STATE_DIR` | where the lane-state SessionStart hook keeps notes, if set |
| `OBSERVER_TERM_PANE_ID` | pane identity from the term's env allowlist (`env.dart`) |
| `OBSERVER_TERM_SPAWN_{LABEL,ROLE,EFFORT,MODEL}` | spawn metadata the term carries for the worker |
| `OBSERVER_REPO_ROOT` | the harness root that the crew `--settings` hook and cost rules name |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | the cost lever the term sets (`cost_levers.dart` `compactEnv`) |
| `CLAUDE_CODE_EFFORT_LEVEL`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS`, `CLAUDE_CODE_SUBAGENT_MODEL`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, `MAX_THINKING_TOKENS`, `DISABLE_AUTOUPDATER` | model and effort knobs, if set |
| `ANTHROPIC_MODEL`, `ANTHROPIC_SMALL_FAST_MODEL`, `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` | model selection, if set |
| `GIT_{AUTHOR,COMMITTER}_{NAME,EMAIL}` | commit identity, if set |
| `LANG`, `LC_ALL`, `LC_CTYPE` | locale |

Not forwarded: `HOME`, `PATH` (the VM's own; `~/.local/bin` and `/usr/local/bin` prepended), `USER`,
`SSH_*`, desktop vars, `OBSERVER_TERM_BROKER_URL` / `NOSTROMO_BROKER_MCP_URL` (noded loopback),
`NOSTROMO_OOM_SCOPE` (an noded cgroup) and every token or key. A listed name ending in `TOKEN` or
holding `SECRET`, `PASSWORD` or `API_KEY` is skipped even if added.

## Install (needs the Captain's yes: it changes how every claude on noded starts)

```
bash /home/reviewer/.local/nostromo-remote/install.sh            # dry run: self-tests, preflight, plan
bash /home/reviewer/.local/nostromo-remote/install.sh --apply    # act
bash /home/reviewer/.local/nostromo-remote/install.sh --status   # is the wrapper active?
```
`--apply` refuses unless `~/.local/bin/claude` is a symlink to a real claude. It then:
1. records the exact current target in `install-record.conf`;
2. writes `real-claude.conf`;
3. swaps the link atomically (`ln -s` to a temp name, then `mv -T` over the link);
4. checks `~/.local/bin/claude --version` from `/` against the real claude, and restores the old link
   at once if they differ.

With an empty map, every claude passes straight through. New crew spawns pick it up at once
(setsid looks up `claude` on PATH at each spawn); running processes are untouched.

**Known failure mode: claude auto-update.** The native updater re-points `~/.local/bin/claude` at the
new version. The wrapper is then bypassed: a mapped lane silently runs the plain local claude in its
(empty) local folder, and `wrapper.log` gets no line (test i8). Detect it with `install.sh --status`,
or by a missing `remote` line in `wrapper.log` at a lane's spawn. Re-run `install.sh --apply`, which
records the new old target. To stop it, set `DISABLE_AUTOUPDATER=1` in the environment that runs
claude (for the running terms that means `~/.claude/settings.json` `env`, a config change for the
operator).

## Map a lane to a VM

1. The VM needs the lane's clone at the remote path (e.g. `/home/reviewer/src/remote-l10` on
   192.0.2.115) and the observer clone at `OBSERVER_REPO_ROOT`
   (`/home/reviewer/src/nostromo-observer`) at noded's commit, because the crew hook and
   cost rules name `bin/nostromo-lane-state.py`, `bin/nostromo-slice` and `bin/nostromo-review-pack.py`.
2. noded needs an (empty) folder at the local path: the term's cwd must exist.
3. The VM needs a token file (next section) and GitHub credentials if the lane will fetch or push.
4. Uncomment or add the line in `remote-map.conf`: `<local-cwd-prefix> <user@host> [remote-cwd-prefix]`
   (longest prefix wins; read at every start).
5. Spawn or respawn the lane on that folder and check `wrapper.log` for a `remote` line and the VM's
   `~/.cache/nostromo-remote/watchdog.log` for `start`.

Optional per-host settings, `hosts.conf`: `<user@host> [token-file-on-VM|-] [remote-claude]`.

## Put a token file on a VM

On the VM itself (never through an noded command line or a chat):
```
install -d -m 700 ~/.config/nostromo-remote
( umask 077; cat > ~/.config/nostromo-remote/oauth-token )   # paste the setup-token, Enter, Ctrl-D
```
A symlink to a 0600 file works (`stat -L`). Missing file: the remote claude falls back to the VM's
own `~/.claude/.credentials.json`, with one warning on stderr. Mode not 0600/0400: used, with a warning.

## Rollback

- One lane: comment out its line in `remote-map.conf`, respawn the lane.
- Everything: `bash /home/reviewer/.local/nostromo-remote/rollback.sh` (dry run), then `--apply`.
  It puts `~/.local/bin/claude` back to the exact target text recorded at install, again atomically
  (`ln -s` temp, `mv -T`). If an auto-update already replaced the link, it reports and does nothing
  (`--force` restores the recorded target anyway). If the recorded version was pruned, it refuses
  without `--force` and names the newest version. No repo file is involved.

## Risks and limits

- **Network partition without a clean close (not handled).** If the VPN drops silently, the VM's sshd
  may not notice for a long time (server keepalives are sshd config, which needs root), so the
  watchdog does not fire and the old claude keeps working on the VM. The local ssh notices within
  about 60 s (ServerAlive 15 s x 4), and the pane dies and respawns. Before respawning a remote lane
  after a network fault, check the VM's `watchdog.log` and `ps`.
- **The claude auto-update** silently bypasses the wrapper (above).
- **Processes that clear their environment** (`env -i`) and leave claude's group escape the nonce sweep.
- **Lifecycle hooks** on the VM post to the VM's own 127.0.0.1, so observer dashboards miss remote
  lanes. The broker still sees everything.
- **The SSH link** is a new failure point: a dropped link ends the lane (exit 255), which shows as a dead
  pane; unpushed work stays on the VM's disk.
- argv[0] of a local claude becomes the real binary's path rather than `claude`.
- The VM's claude version can differ (192.0.2.115: 2.1.312; noded: 2.1.346).

## Files

- `bin/claude`: the wrapper (config at the top).
- `install.sh`, `rollback.sh`: dry run by default, `--apply` to act. `install.sh --status`.
- `real-claude.conf`, `install-record.conf`: written by install.sh.
- `remote-map.conf`: the lane map. Today it holds one commented-out line for remote-l10.
- `hosts.conf`: per-host token path and remote claude, comments only.
- `wrapper.log`: one line per start.
- `test/run-tests.sh`: self-tests for pass-through, install and resolution, ssh argv and round trip,
  no secrets, signals, the supervisor's reaping and the relay.

## Restarting a lane without losing its conversation

`touch <this folder>/continue-next/<the lane folder's name>` before restarting a remote lane. The wrapper
adds `--continue` to that one headless start and removes the marker; `wrapper.log` records the start as
`remote+continue`. Used when a remote server is moved to another Claude account (observer repo,
`Documentation/harness/remote-hands.md`, "Accounts for remote lanes"). Self-test: `test/continue-test.sh`.
