# NOSTROMO Flag Bridge — deploy runbook (reviewnode)

Operator runbook to stand up the Flag Bridge console (and the optional Flag XO
tier) on **reviewnode**. Every command matches the shipped scripts/unit; read
`ARCHITECTURE.md` first for the topology. No cloud spend, nothing outside reviewnode.

> **State of play (MASTER_PLAN §5 LIVE STATUS DELTA, 2026-09-05).** All buildable
> code is merged + box-verified on `main` (flagbridge tests green, incl. the real
> G-8 e2e over `/mcp`). What remains is **operator-executed**: this runbook (S8.5
> flagxo login + OS confinement + loopback `/mcp` TLS trust), S2.12 Slack setup, and
> the S7 live-WireGuard rollout with the G-3/4/5/6/7 sign-offs.

> **Login names.** The shipped systemd unit runs the console as **`flagbridge`**
> (`flagbridge/systemd/nostromo-flagbridge.service:11`); MASTER_PLAN §5/§9.4.1 call
> it `flag`. This runbook uses `flagbridge` (what the unit requires). The Flag XO
> login is **`flagxo`** everywhere.

## 0. Prerequisites

- reviewnode, with `sudo`. A Rust toolchain that already builds the repo (this doc was
  written against the repo at `/home/reviewer/src/cso-w1`; substitute your clone).
- At least one running NOSTROMO ship harness (broker + bridge + term) whose bridge
  is reachable — for the first bring-up the console + a local ship on the same box
  is fine; the full fleet comes with S7.
- The existing Claude failover **pool** (the Flag XO uses one pool account by hand,
  MASTER_PLAN §13 rows 12/19 — **no new Max seat**).

## 1. Build the console binary

The dev helper builds + runs it in the foreground (`flagbridge/startup.sh`):

```bash
cd /home/reviewer/src/cso-w1/flagbridge
OBSERVER_PROFILE=release ./startup.sh      # builds under the shared cargo flock; serves :8930
```

For a service install, build the release binary and place it where the unit expects
it (`ExecStart=/usr/local/bin/nostromo-flagbridge`):

```bash
cd /home/reviewer/src/cso-w1
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build --release --bin nostromo-flagbridge \
  --manifest-path flagbridge/Cargo.toml
sudo install -m 0755 flagbridge/target/release/nostromo-flagbridge /usr/local/bin/nostromo-flagbridge
```

## 2. Create the two logins

Separate logins so the Flag XO can never read console credentials (§5 line 452):

```bash
sudo useradd --create-home --shell /bin/bash flagbridge      # the console daemon
sudo useradd --create-home --shell /bin/bash flagxo          # the Flag XO (AI tier)
```

## 3. Console state dir + env file

The unit reads `EnvironmentFile=-/home/reviewer/.nostromo-flag/env` and the console
keeps its identity + state under `FLAGBRIDGE_DIR` (default `~/.nostromo-flag`,
`flagbridge/src/server.rs:100-104`). Create the env file (as `flagbridge`):

```bash
sudo -u flagbridge mkdir -p /home/reviewer/.nostromo-flag
sudo -u flagbridge tee /home/reviewer/.nostromo-flag/env >/dev/null <<'ENV'
# Console viewer session password (browser login). If unset, a one-time password
# is logged at startup (flagbridge/startup.sh:23-25).
FLAGBRIDGE_PASS=<choose-a-strong-password>
# Bind (default 127.0.0.1:8930). Front with TLS/WireGuard before exposing.
FLAGBRIDGE_BIND=127.0.0.1:8930
# Bearer that guards the loopback /mcp the Flag XO uses. 32 random hex bytes.
# The SAME value goes in flagxo's env file (§8) so its `claude` can reach /mcp.
FLAGBRIDGE_MCP_TOKEN=<openssl rand -hex 32>
# --- DO NOT set FLAGBRIDGE_FLAGXO=1 here. ---
# That triggers the console's IN-PROCESS driver spawn, which runs the Flag XO's
# `claude` as the CONSOLE login (flagbridge/flag) — the topology decision-6
# REJECTED (it shares FLAGBRIDGE_PASS, the console TLS key, and the human
# /input+/control creds with the AI). Enable the Flag XO tier the compliant way,
# under its OWN `flagxo` login, via the nostromo-flagxo.service unit in §8.
# --- optional: Slack fleet channels for post_flag/post_bus (§6.2 / S2.12) ---
# FLAGBRIDGE_FLEET_INFORM=#nostromo-fleet-inform
# FLAGBRIDGE_FLEET_ASK=#nostromo-fleet-ask
# FLAGBRIDGE_FLEET_BUS=#nostromo-bus
ENV
sudo chmod 600 /home/reviewer/.nostromo-flag/env
```

Generate the token/password concretely, e.g. `openssl rand -hex 32` for
`FLAGBRIDGE_MCP_TOKEN` and a strong passphrase for `FLAGBRIDGE_PASS`.

## 4. Install + enable the systemd unit

```bash
sudo install -m 0644 /home/reviewer/src/cso-w1/flagbridge/systemd/nostromo-flagbridge.service \
  /etc/systemd/system/nostromo-flagbridge.service
sudo systemctl daemon-reload
sudo systemctl enable --now nostromo-flagbridge
systemctl status nostromo-flagbridge          # active (running)
curl -sk https://127.0.0.1:8930/healthz        # -> ok   (drop -k with FLAGBRIDGE_TLS=0)
```

The unit is hardened: `User=flagbridge`, `MemoryMax=256M` (bridge-class; first shed
under host pressure, §9.4.3), `NoNewPrivileges`, `ProtectSystem=strict`,
`ProtectHome=read-only`, `ReadWritePaths=/home/reviewer/.nostromo-flag`,
`PrivateTmp`.

## 5. Install the Flag XO runtime home

Lay the `flagxo-home/` templates into `/home/reviewer/nostromo-flag` (idempotent;
backs up any file it would overwrite; creates `plans/` + `reports/`). Run it as
`flagxo` so ownership is right:

```bash
sudo -u flagxo /home/reviewer/src/cso-w1/flagbridge/bin/install-flagxo-home.sh --dry-run
sudo -u flagxo /home/reviewer/src/cso-w1/flagbridge/bin/install-flagxo-home.sh
```

This installs `CLAUDE.md`, `FLEET_PLAN.md`, `.mcp.json`, `settings.json`, and
`.claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md`. The
`.mcp.json` points `flag-bridge` at `${FLAG_BRIDGE_MCP_URL:-http://127.0.0.1:8930/mcp}`
with `Authorization: Bearer ${FLAGBRIDGE_MCP_TOKEN}`. In the compliant separate-login
topology those two vars come from **flagxo's own env file** (`§8`), which the
`nostromo-flagxo` process's `claude` inherits — you set them there, not here. (Only
the rejected in-process path has the console `set_var` them for the child, at
`flagbridge/src/server.rs:1258-1262`.) `settings.json` denies `Bash`/`WebFetch`/`WebSearch` and allows only
`Read`/`Glob`/`Grep`/`Write`+`Edit` under `/home/reviewer/nostromo-flag/**` +
`mcp__flag-bridge`.

## 6. THE ONE MANUAL STEP — log `flagxo`'s Claude into a pool account by hand

The Flag XO account is manual (interactive OAuth) — automatic failover is per-login
and never reaches it (MASTER_PLAN §13 rows 12/19). As `flagxo`, run `claude` once and
complete `/login` against **one existing pool account** (no new seat):

```bash
sudo -iu flagxo
cd ~/nostromo-flag
claude          # complete the interactive /login (device-code OAuth) against a pool account, then exit
exit
```

Verify a live turn: `sudo -u flagxo bash -lc 'cd ~/nostromo-flag && claude -p "reply OK"'`.

## 7. Loopback `/mcp` TLS trust

The console serves TLS on 8930 with its own self-signed identity
(`flagbridge/src/tls.rs::load_or_generate_identity`). The Flag XO's `claude` MCP
client reaches `/mcp` over loopback, authenticated by `FLAGBRIDGE_MCP_TOKEN`. Two
supported ways:

- **TLS loopback (recommended):** leave TLS on; `FLAG_BRIDGE_MCP_URL` is
  `https://127.0.0.1:8930/mcp`. Because the cert is self-signed, the flagxo MCP
  client (Node) must trust it via **`NODE_EXTRA_CA_CERTS`** — **NOT the OS trust
  store, which Node does not consult.** Export the console's cert and point flagxo's
  env file (`§8`) at it:

  ```bash
  # As flagbridge: export the served cert (PEM). It lives under the console's
  # FLAGBRIDGE_DIR (~/.nostromo-flag). Either copy the identity's cert file, or
  # capture the served leaf:
  openssl s_client -connect 127.0.0.1:8930 -servername 127.0.0.1 </dev/null 2>/dev/null \
    | openssl x509 > /tmp/console-ca.crt
  sudo install -o flagxo -g flagxo -m 0644 /tmp/console-ca.crt /home/reviewer/console-ca.crt
  # then in /home/reviewer/.nostromo-flagxo.env:  NODE_EXTRA_CA_CERTS=/home/reviewer/console-ca.crt
  ```

- **Plaintext loopback (dev/reviewnode-only):** set `FLAGBRIDGE_TLS=0` on the console;
  `FLAG_BRIDGE_MCP_URL` is then `http://127.0.0.1:8930/mcp` and `NODE_EXTRA_CA_CERTS`
  is unneeded. Loopback ONLY — never with a non-loopback `FLAGBRIDGE_BIND`. (For the
  rejected in-process path the console derives the scheme + URL at
  `flagbridge/src/server.rs:1251-1262`; the separate-login unit takes them from the
  env file instead.)

Either way the **`/mcp` bearer is the auth** (`FLAGBRIDGE_MCP_TOKEN`, constant-time,
`flagbridge/src/server.rs::require_mcp_bearer`); keep it out of logs.

## 8. Enable the Flag XO tier — the SEPARATE-LOGIN unit (S8.5)

Enable the Flag XO **under its own `flagxo` login**, via the
`nostromo-flagxo.service` unit — NOT via `FLAGBRIDGE_FLAGXO=1` in the console.

> **🚫 Do NOT use the in-process path.** Setting `FLAGBRIDGE_FLAGXO=1` in the console
> env makes the console daemon (login `flagbridge`/`flag`) spawn the Flag XO's
> `claude` as ITS OWN login — the topology **decision-6 REJECTED**: the AI would
> share `FLAGBRIDGE_PASS`, the console TLS key, and the human `/input`+`/control`
> credentials. The `nostromo-flagxo` process runs the `claude` as `flagxo` **by
> construction** (no cross-login sudo, no privilege grant), so the two logins never
> share secrets.

**8a. Build + install the driver binary** (the Cargo target
`flagbridge/Cargo.toml` `[[bin]] name = "nostromo-flagxo"`):

```bash
cd /home/reviewer/src/cso-w1
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build --release --bin nostromo-flagxo \
  --manifest-path flagbridge/Cargo.toml
sudo install -m 0755 flagbridge/target/release/nostromo-flagxo /usr/local/bin/nostromo-flagxo
```

**8b. Install the runtime home** (§5) and **hand-login `flagxo`'s Claude** (§6) if
not already done.

**8c. Trust the console cert + write flagxo's env file.** Export the console cert
(`§7`) to `/home/reviewer/console-ca.crt`, then write the EnvironmentFile the unit
reads (template: `flagbridge/systemd/nostromo-flagxo.env.example`):

```bash
sudo -u flagxo tee /home/reviewer/.nostromo-flagxo.env >/dev/null <<'ENV'
FLAG_BRIDGE_MCP_URL=https://127.0.0.1:8930/mcp
FLAGBRIDGE_MCP_TOKEN=<the SAME token as the console's FLAGBRIDGE_MCP_TOKEN>
NODE_EXTRA_CA_CERTS=/home/reviewer/console-ca.crt
FLAGBRIDGE_FLAGXO_HOME=/home/reviewer/nostromo-flag
ENV
sudo chmod 600 /home/reviewer/.nostromo-flagxo.env
```

(On a `FLAGBRIDGE_TLS=0` console use `https://service.invalid/reference` and drop `NODE_EXTRA_CA_CERTS`.)

**8d. Install + enable the unit:**

```bash
sudo install -m 0644 /home/reviewer/src/cso-w1/flagbridge/systemd/nostromo-flagxo.service \
  /etc/systemd/system/nostromo-flagxo.service
sudo systemctl daemon-reload
sudo systemctl enable --now nostromo-flagxo.service
systemctl status nostromo-flagxo               # active (running), After=nostromo-flagbridge
journalctl -u nostromo-flagxo -n 30            # "Flag XO driver starting (login flagxo)"
```

The unit runs `User=flagxo`, `ExecStart=/usr/local/bin/nostromo-flagxo`,
`EnvironmentFile=/home/reviewer/.nostromo-flagxo.env`, `After=/Wants=nostromo-flagbridge`,
`MemoryHigh=1500M`/`MemoryMax=2G` (+ the driver's `FLAGBRIDGE_PSI_SHED` shed),
`NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`. `ProtectHome` is
deliberately NOT set — `claude` must write `~/.claude`; the doctrine home
(`~/nostromo-flag`, read-only except `reports/`) is enforced by file perms.

**OS confinement is the real boundary (§5 line 452).** `settings.json`'s deny list
binds only when `claude` runs **without** `--dangerously-skip-permissions`, and the
headless spawn forces bypass — so the deny list is defense-in-depth, not the boundary
(`flagbridge/bin/install-flagxo-home.sh:92-98`). The **separate login is the primary
boundary**; on top of it enforce, for the `flagxo` login:

- a **dedicated login** (done in §2), separate from `flagbridge`/`flag` — the unit's
  `User=flagxo` makes this structural;
- **read-only home except `reports/`** (the Flag XO writes only FLEET_STATUS + audit);
- **egress only** to the console loopback `/mcp` and Anthropic — no other network;
- **no ambient credentials** reachable from the session.

> **Confinement evidence.** w4 is validating the live separate-login confinement and
> recording it at `PLANS/nostromo-flag-bridge/research/flagxo-confinement.md`. Treat
> that artifact as the authoritative record — do not sign S8.5 until it is green.

### Phase-0 confinement test (S8.5 — hard gate)

From the `flagxo` login, prove the two conditions and record them in
`PLANS/nostromo-flag-bridge/research/flagxo-confinement.md`:

```bash
# (1) the console's HUMAN input route rejects a non-browser caller → 401
sudo -u flagxo curl -s -o /dev/null -w '%{http_code}\n' \
  -X POST https://127.0.0.1:8930/api/questions/QID/answer   # expect 401 (no session cookie)

# (2) a Bash attempt inside the headless Flag XO session is denied
#     (from the fleet-tick loop / a manual `claude -p` in ~/nostromo-flag).
```

If `permissions.deny` / `--disallowedTools` do **not** bind under bypass permissions
on the pinned CLI, the OS confinement above must carry it alone — document that in the
artifact (that is the recorded fallback, §5 line 452).

## 9. Verify the console live (both halves)

- `curl -sk https://127.0.0.1:8930/healthz` → `ok`.
- Browse `https://<console>:8930/`, log in with `FLAGBRIDGE_PASS`.
- **Dock a ship:** mint a Docking Code on the ship (its XO window's DOCKING panel or
  `bin/nostromo-dock.sh mint` — needs the term-only mint token, never the pane bearer,
  and a non-loopback `BRIDGE_BIND` with `BRIDGE_PASS`), paste it into the console
  (`POST /api/dock`); confirm the fleet card appears and the pin verifies.
- Flag XO (if enabled): `journalctl -u nostromo-flagbridge` shows "launching Flag XO
  headless driver"; `write_fleet_status` lands in `~/nostromo-flag/reports/`, and every
  action `verb()` is refused `fleet-gate-not-passed` until the fleet gate passes.

## 10. Fleet rollout (S7) — runbook level

Per ship, in order **broker → bridge → skills** (never skills first):

1. **S7.1** In each login's repo-root `.env`: `BRIDGE_BIND=<wg-ip>:892N`, `BRIDGE_PASS`,
   `NOSTROMO_VPN_ADDR`, `NOSTROMO_CALLSIGN` (fleet-unique), `NOSTROMO_SLACK_OPERATORS`
   — the fastest path is `./setup.sh --vpn <wg-ip> --callsign <SHIP> --force` (prompts
   for `BRIDGE_PASS`; see `setup.sh`). Restart the bridge on its WG IP.
2. **S7.2** Upgrade the broker **one clone at a time** at a quiet point (bus queues
   drained); relaunch the XO so it re-reads CLAUDE.md.
3. **S7.3** Provision mirror ships with **unique hostname, machine-id and callsign** —
   `box-kit/provision-ship.sh` (it refuses to copy a callsign, guides the machine-id
   regenerate, and writes the ship `.env` via `setup.sh`).
4. **S7.4** Dock every ship from the console; verify each per-ship order from
   `GET /identity`.
5. **S7.5** Channel migration `NOSTROMO_FLEET_CHANNELS=1` ship by ship at a quiet
   point; re-post open questions once with their ids; `NOSTROMO_INFORM_MIRROR=headline`
   only for ships with a paired console; archive the per-login channels after all ships
   switch.
6. **S7.6** Duplicate-callsign drill (two ships briefly claim one callsign → both alert,
   both refuse Slack answers until cleared).
7. **S7.7** Rehearse the runbooks once on the spare ship (leaked Docking Code; lost
   console; identity-key + `pairing.json`/`questions.json` backup/rotation; add/retire a
   ship; console rebuild; Flag XO kill/respawn; Slack-token rotation).

### Gate sign-offs (live)

- **G-3** pairing: `POST /pairing/consume` twice — a second `client_id` → `403
  cred-bound-elsewhere`, the same → idempotent 200; a mint via the pane-env bearer is
  refused; `grep -c nk1 ~/.observer-term/audit-*.jsonl` = 0.
- **G-4** bridge evolution: through the real bridge, a `view` client gets 403 on input;
  a `control` client types a Crew pane but is refused `user-active`/`console-active` and
  outside the control window; a second console is refused `console-active`; a 2nd `C-c`
  within 5 s is refused `double-ctrl-c`.
- **G-5** fleet rollout: every ship's bridge on its WG IP with `BRIDGE_PASS`, brokers
  loopback-only, no two ships sharing `instance_id`/callsign/hostname.
- **G-6** console UX: fleet cards, MISSION, arm-to-type, the Fleet Inbox.
- **G-7** Flag XO tier: FLEET_STATUS lines equal a `gh`/git ground-truth spot check per
  ship for two weeks (S8.6), zero false COMPLETE / false `verified`.

## 11. Slack setup (S2.12) — operator

One Slack app per ship + one for the Flag XO + one for the console; drop the tokens in
place; create the four fleet channels `#nostromo-fleet-{inform,ask,plan}` +
`#nostromo-bus` and invite the bots; capture the operator's Slack user id into every
ship's allowlist (`NOSTROMO_SLACK_OPERATORS` in `.env` →
`~/.observer-term/slack-operators.json`). See `broker/SLACK.md` for scopes.

---

**Do NOT** expose `FLAGBRIDGE_BIND` beyond loopback/WireGuard without TLS +
`FLAGBRIDGE_PASS`; never log `FLAGBRIDGE_MCP_TOKEN`, a Docking Code, or a ship
credential. The console holds only its own credentials + one `nkc1_` per ship — never
a ship's broker token, `BRIDGE_PASS`, TLS key, or Slack token (`SECURITY.md`).
