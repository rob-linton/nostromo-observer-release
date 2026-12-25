# Remote hands: crew lanes that run on another machine

Live since 13 Dec 2026. The Captain chose this at 17:13 AEDT ([private quotation omitted]). The observer designed it, the XO built it, and this file records it in the repo so a restart or a new XO does not lose it.

## What it is

One fleet, one XO, one broker, one plan. A crew lane's `claude` process, and every tool it runs (git, cargo, flutter, tests), runs on a remote VM over SSH. The XO, the broker and the lane's term window stay on the fleet box. The XO drives a remote lane exactly as it drives a local one: `list_panes`, `read_screen`, `send_input`, interrupts, `/tick`'s hang handling and respawn all work unchanged.

Neither NOSTROMO nor Claude Code has SSH support of its own. The only new piece is a wrapper named `claude`.

## How it works

1. The term starts a headless lane as
   `claude -p --input-format stream-json --output-format stream-json ...`, finding `claude` on PATH
   (`term/lib/src/headless_worker.dart`, `term/lib/src/claude_args.dart`).
2. `~/.local/bin/claude`, the first `claude` on the terms' PATH, is re-pointed at the wrapper
   `~/.local/nostromo-remote/bin/claude`. The source is in this repo at `tools/nostromo-remote/`.
3. The wrapper looks up the lane's working folder in `~/.local/nostromo-remote/remote-map.conf`, one line per mapping:
   `<local-cwd-prefix> <user@host> [remote-cwd-prefix]`.
   - **Not mapped** (the XO, every local lane, every other `claude`): it `exec`s the real claude
     (`real-claude.conf`) with the same arguments, environment and stdin. Nothing else changes.
   - **Mapped:** it runs `ssh -T ... <user@host> "cd <cwd> && exec claude <same args>"`.
     - The VM reads its own Claude token from a 0600 file on the VM.
     - No secret goes on a command line, and variables named like secrets are never forwarded.
4. stream-json is plain lines on stdin and stdout, so instructions, replies and interrupts cross SSH unchanged.
   - When the term closes the lane, SSH closes and the remote `claude` sees EOF and exits.
   - SSH keepalives (ServerAliveInterval 15, CountMax 4) end a dead link in about a minute. The pane still reads idle and accepts `send_input` that never runs; the prelude's "remote lanes" line says DEAD: respawn it (pane-ops), touching `continue-next/<lane>` first.
5. Every start writes one line to `~/.local/nostromo-remote/wrapper.log`: local or remote, the host, the working folder and the pid.

Install: `tools/nostromo-remote/install.sh` (it copies to `~/.local/nostromo-remote/` and re-points the symlink with an atomic rename). Undo: `rollback.sh` (every lane goes back to local). The tool's own README has the details.

## The machines (13 Dec 2026; re-measure before relying on this)

- The Proxmox hosts nodeb (192.0.2.163) and nodec (192.0.2.195), each 12 CPUs and 61.7 GiB.
  - The Captain's GO for root on them came at 16:29 AEDT, 13 Dec.
  - Root logins are in SSM (`ssh-nodeb.txt`, `ssh-nodec.txt`).
- Lane VMs:
  - nodeb-operator2 192.0.2.115, 12c / about 53G;
  - nodec-operator1 192.0.2.86;
  - nodec-operator2 192.0.2.87.
  - SSH key on the fleet box: `~/.ssh/id_ed25519_fleet`.
- **nodeb-operator1 (VMID 102) is out of bounds.** It is stopped on the Captain's word and is never touched.
- The same VMs also take the lanes' pre-push builds and tests (L9's `vmrun.sh` offload).

## Claude tokens for remote lanes

- Each VM uses a long-lived token from `claude setup-token`, one per account.
- They are stored in SSM at `/nottracked/nostromo-observer/claude-oauth-<name>.txt`, and on the VM as a 0600 file.
- They are separate grants, so they can be shared across hosts and never log out the fleet box.
- **Never copy a `.credentials.json` to another host.** Its refresh token is single-use, so two copies log each other out.
- Usage limits are per account. Which account a remote server uses is set by the rule in the next section.
- A token's account cannot be read from the token (the profile endpoint returns 403 for setup-tokens), so the file labels are trusted.

## Accounts for remote lanes: follow the fleet box (Captain, 16 Dec 2026)

The rule: every remote server runs on the fleet box's ACTIVE Claude account. No account is reserved for a
remote server and none is taken out of the box's rotation.

Why it needs a rule at all:

- A remote lane reads its token once, when its `claude` starts: the wrapper exports it from the VM's token
  file. It never notices a later change to that file.
- The broker's usage poller and failover move only the fleet box's own login. Nothing in the broker
  watches or swaps a remote server's account.
- A restarted headless lane starts a fresh conversation, because the term passes no `--resume`. The
  wrapper's one-shot marker (step 4) makes that restart continue the lane's last conversation instead.

What the XO does, every tick:

1. Read the prelude's "remote lanes" lines: it compares the box's active account with each lane's start time
   and with `box_active` in `reports/orchestrator/remote-vm-accounts.json`.
2. If they differ (the box has swapped), run `python3 bin/nostromo-remote-follow.py` in the same tick,
   without asking the operator (operator, 25 Dec 2026: [private quotation omitted]).
   The helper asks the broker for the active account, reads that account's long-lived token from SSM in its
   own process, pipes it over SSH stdin into a temporary 0600 file beside each server's token file, renames
   it into place and reads it back by sha256. It prints names only; `--dry-run` writes nothing. Never fetch
   the token yourself: the vault guard refuses a session any command that names a long-lived token, and
   that refusal is about the one command, not a ban on the hand-over. On 25 Dec 2026 a refused look was
   read as a ban, the question went to the operator's queue, and twelve remote lanes stood for eleven hours.
   If the helper itself fails, tell the operator in those words at once: it is a broken standing order,
   not a routine question.
3. The helper writes `remote-vm-accounts.json`: `box_active` (the ACTIVE row's email, which the prelude
   reads) and, per server, the account, the time written and the sha256's first 16 hex. Add each lane's
   state there yourself.
4. Mark each lane on that server "restart at next idle". The next time the lane is idle between tasks,
   `touch ~/.local/nostromo-remote/continue-next/<the lane folder's name>` (for example `remote-l13`) and
   restart it. The wrapper adds `--continue` to that one start and removes the marker, so the lane comes
   back on the new account with its conversation (`wrapper.log` says `remote+continue`). Then send it the
   resume instruction (`POST /usage/checkpoint {"action":"resume","panes":["<label>"]}`, `pane-ops`
   Checkpoints.md): it reads its checkpoint and says where it resumes. Check it by asking
   the lane what it was doing; if it does not know, re-brief it from its branch, its notes and its plan
   row. Never restart a lane mid-turn or mid-build for this.
5. Report one line per remote server in the tick: server, account, 7-day percent.

Edges:

- Do not leave running lanes on the old account. The box swaps at about 95 %, so a lane left there will
  usually hit the limit (the Captain: [private quotation omitted]).
- A lane that does hit its limit before it idles is an ordinary capped lane: restart it the same way,
  with the marker (`pane-ops`, Caps).
- `--continue` picks up the most recent conversation in the lane's folder on the VM. With the marker set
  and no earlier conversation there, the lane simply starts fresh (measured 16 Dec 2026). Proven the same
  day on nodec-operator1: a headless start with the marker came back on the same session id and recalled
  a codeword from the start before it; a start without the marker did not. Self-test:
  `bash tools/nostromo-remote/test/continue-test.sh`.
- A token cannot name its own account (the profile endpoint answers 403 for setup-tokens). To learn which
  account a server's file holds, compare its sha256 with the SSM copies' and print names only. On 16 Dec
  the recorded label for one server was three days stale.
- A new remote lane needs a slot: `python3 bin/nostromo-slots.py add <dir>`.

Tried and rejected on 16 Dec 2026, so nobody proposes them again without a new reason:

- A broker and sidebar build that shows each remote lane's account and swaps it automatically (the
  Captain: "Too complex").
- One dedicated account per remote server, excluded from the box's rotation (the Captain: [private quotation omitted]).

## Parity: a remote VM must match the fleet box

Before a lane runs on a VM, check:
- the same `claude` version, with auto-update off;
- `~/.claude/settings.json` with the fleet box's PreToolUse hooks (the kill guard) and env (`CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`);
- the harness clone at the same commit and the same path;
- the same toolchains: git, gh logged in, cargo and rustup, flutter, python3, node, jq, psql, aws, promtool, `ssm-secrets`, and zsh or a recorded decision that the lanes run bash.

Run a parity script over SSH and keep its output with the lane's proof.

## Risks

- **A claude auto-update re-points `~/.local/bin/claude`** and silently bypasses the wrapper, so remote lanes would run locally. Keep auto-update off, and check `readlink ~/.local/bin/claude` if `wrapper.log` stops showing remote starts.
- **The VPN is a new failure point.** Pushed work is safe. Unpushed work stays on the VM's disk.
- **The XO's span of control.** Add remote lanes only while `/tick` stays under about 10 minutes.
- **Lifecycle hooks that post to observerd on 127.0.0.1** do not reach the fleet box from a VM unless observerd also listens on the VPN.

## When one XO is not enough

Separate fleets (several XOs) need more than GitHub to coordinate:
- a fleet hub on the fleet box, reachable over the VPN, with leases on plan steps and locks on hot files (migrations, the API catalogue, i18n keys, the route-parity allowlist);
- a heartbeat per ship;
- pushed events: PR opened or merged, int red with owner, restack needed, help needed.

Only one ship talks to the operator. Build the hub before starting a second XO. Full analysis: the observer's `reports/orchestrator/observer-multi-fleet-comms-2026-12-13.md`, kept locally and copied below.

---

## Appendix: the observer analysis of 13 Dec 2026

### Running lanes on several servers: what it changes and how they talk (observer, 13 Dec 2026, 17:0x AEDT)

For the Captain. My own analysis. Facts are marked as measured or as read from code.

## Measured today

- The three new VMs answer SSH from noded in about 0.9-1.2 s, and each can reach noded back over the VPN on port 22 (my check, 17:0x).
  - nodec-operator1: 6c / 15G.
  - nodec-operator2: 8c / 19G.
  - nodeb-operator2: 12c / 53G.
  - Each has `claude` in /usr/local/bin and has the observer and sampleproject clones.
- The broker accepts connections only from its own machine (`BROKER_BIND` default 127.0.0.1). A crew `claude` is started by the term on the broker's machine:
  - `term/lib/src/headless_worker.dart:292` starts `claude -p --input-format stream-json --output-format stream-json`;
  - it finds `claude` on PATH (`claude_args.dart:86`);
  - it bridges that process's stdin and stdout to the broker.
- What exists today between ships:
  - `#nostromo-bus`, a Slack channel: information only, polled, never blocking;
  - Flag Bridge (the fleet console);
  - GitHub.
  - Nothing pushes a message from one ship's XO into another's loop.

## The real choice: one fleet with remote hands, or several fleets

### Option A (recommended): ONE fleet; the lanes' work runs on the other servers

The XO, the broker, the build train and the plan stay on noded. Each new lane is an ordinary headless crew member of this broker, but its `claude` process runs on a remote VM over SSH:

- The term on noded starts what it believes is `claude`. A small wrapper first on the term's PATH passes everything through to the real `claude`, unless the lane's working folder is mapped to a VM. For a mapped lane it runs `ssh -T <vm> 'cd <same path>; exec claude <same args>'`.
- stream-json is plain lines on stdin and stdout, so it crosses SSH unchanged. Interrupts are a stdin line, so they cross too. When the term ends the SSH process, stdin closes and the remote `claude` exits.
- Every tool the lane runs (git, cargo, flutter, tests) runs on the VM's CPUs and disk. noded only holds a small term process per lane.

What this gives:
- **Communication is the broker we already have.** The XO sees and drives remote lanes exactly like local ones: `list_panes`, `read_screen`, `send_input`, interrupts, `/tick`'s hang and park handling, the status table.
- No second XO to coordinate, and no second plan.
- I see them in every watch, and the Captain hears one voice.
- No new protocol and no new service.

Costs and risks:
- It touches how this fleet starts crew: a PATH wrapper on noded. While the plan is in flight, the freeze guard treats harness changes as the Captain's to land.
  - The wrapper lives outside the repo, but it changes fleet behaviour, so it needs the Captain's yes.
  - Prove it with one lane first, and keep the pass-through tested so the XO and local lanes are untouched.
- The SSH link is a new failure point. A VPN drop kills the remote lane's session; it shows as a dead pane, and pane-ops respawns it.
  - Work survives, because commits are pushed. Unpushed work stays on the VM's disk.
- Lifecycle hooks (observerd, at 127.0.0.1:8787) won't reach noded from the VMs unless observerd also listens on the VPN. Without that, the dashboards miss remote events, but the broker still sees everything.
- **Span of control.** One XO goes from 9 lanes to 12 or more. Its 15-minute tick reads every lane.
  - Measure the tick's length and quality after adding 3. Add more only while ticks stay under about 10 minutes.
  - Beyond about 15 lanes, Option B's split becomes worth its cost.
- Accounts: each remote lane needs a Claude token on its VM (the setup-tokens). Without them nothing starts.

### Option B: several fleets, each with its own XO

This is only worth it when one XO can no longer carry the lanes. It brings coordination problems GitHub does not solve:

1. **Two ships take the same step.** That means duplicate PRs and fold work. It needs one owner of the step table, and leases: a ship claims a step for N hours and renews it.
2. **Shared hot files collide more often:**
   - migrations: numbers clash, and sqlx applies out-of-order ones;
   - the API catalogue, the i18n keys, the route-parity allowlist, ci.yml.

   With more lanes, restack churn grows faster than linearly. Each hot file needs one owning lane, or a lock that ships take.
3. **Int reds hit every ship at once.** Ships learn of a red only when their own push fails, unless it is pushed to them.
4. **The build train is shared.** More PRs mean more rows on workerb (12 running, none waiting at 16:41). The order to never start a third build machine stands, so the queue becomes the limit: watch the queue wait.
5. **Harness drift.** Ships on different harness commits behave differently. Pin every ship to one commit.
6. **The Captain hears four XOs.** Only one ship (this one) talks to him. The others report to it.
7. **I can't see the other ships.** My SendMessage works only on this machine.
8. **One account pool, spent by four ships.** The weekly runway must be planned across all of them.

The communication B needs, if we ever go there:
- **A fleet hub on noded,** reachable over the VPN: plain HTTP and JSON, with a push stream (server-sent events) that each ship's broker subscribes to. It holds:
  - leases on steps (one writer);
  - locks on hot files;
  - a heartbeat per ship (a silent ship is flagged within 5 minutes);
  - events: PR opened, PR merged, int red with its owner, restack needed for a file, help needed.
- Each broker turns hub events into its own notices, which `/tick` already reads.
- GitHub stays the record of code. Slack `#nostromo-bus` becomes a human-readable mirror only.
- This is a new harness component: a few days of work and a `/harness-review` landing. That is why A comes first.

## Recommendation

1. **Option A now,** with a staged rollout:
   - one remote lane on nodeb-operator2 (the 12-core VM) as soon as its token exists;
   - check it end to end: start, read_screen, inject, interrupt, kill, respawn, and a commit pushed from the VM;
   - then the other two VMs.
2. **Measure each hour:**
   - the XO's tick length;
   - remote lanes' first PRs;
   - this box's load, which should fall as builds move off it;
   - the train queue wait.
3. **Go to Option B only** if the XO cannot carry the lanes. Even then, build the hub first and start the second ship after.
4. Until A is in, the VMs stay as build helpers, which is what the XO has done.

## Needs from the Captain

- Yes or no to the PATH-wrapper change for remote crew (a fleet behaviour change during the freeze).
- The setup-tokens, at least one for the first remote lane.
