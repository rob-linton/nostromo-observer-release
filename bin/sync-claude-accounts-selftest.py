#!/usr/bin/env python3
"""Selftest for bin/sync-claude-accounts.py — never touches AWS, Anthropic or a real broker.

Fakes: the `aws` from ssm-secrets-selftest.py (a JSON-file-backed SSM that fails the run if a
secret ever appears on a command line), and one fake broker per host that behaves like the real
one where the tool relies on it (broker/src/usage.rs): `GET /usage`, and `POST /usage/swap`, which
takes Claude's mkdir lock, captures the OUTGOING login into the account list, then writes ONLY
`claudeAiOauth` for the target. It also serves Anthropic's usage endpoint by token.

Hosts:
  a  chose a1, a2, a3, b1, c1 (not its own a4) · owns a1 (active), a2, a3 (near expiry), a4
  b  chose a1, a3, b1, c1 (not a2)             · owns b1 (active); an extra key in its creds file
  c  chose nothing at first                    · owns c1
  d  chose ALL                                 · owns d1; RUNNING on a borrowed copy of a2

Asserts: refresh tokens never reach SSM, argv, output or another host; lending follows the choice
and token life; borrowed accounts reach the broker through the swap-back and the credentials file
comes back exactly (other keys too); nothing is added while the active account is busy or when the
offered account is capped; an active borrowed login is renewed in place; an expiring copy is
re-added; an expiring active borrowed login is moved off (AUTO only); a stuck failover is
reported; the credentials lock is honoured. Exit 0 = all pass.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import http.server
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
TOOL = HERE / "sync-claude-accounts.py"

spec = importlib.util.spec_from_file_location("ssm_selftest", HERE / "ssm-secrets-selftest.py")
ssm_selftest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssm_selftest)

NOW = int(time.time() * 1000)
H = 3600 * 1000
FAILS = []
IDENT = {}   # access token -> (account_key, email): what Anthropic's profile endpoint would say
UTIL = {}    # access token -> (5h %, 7d %)
RATE429 = set()   # access tokens whose direct usage read answers 429 (rate limited)
SECRETS = []
POLL_S = 1.0  # the fake broker's poll interval (the tool is told the same via NOSTROMO_SYNC_POLL_SECS)


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


def oauth(key, email, tag, exp=None, refresh=True):
    o = {"accessToken": "fixture-a1991%s-secretvalue" % tag,
         "expiresAt": exp if exp is not None else NOW + 8 * H,
         "scopes": ["user:inference", "user:profile"], "subscriptionType": "max",
         "rateLimitTier": "default_claude_max_20x"}
    if refresh:
        o["refreshToken"] = "fixture-5a62f%s-secretvalue" % tag
        o["refreshTokenExpiresAt"] = NOW + 27 * 24 * H
    IDENT[o["accessToken"]] = (key, email)
    UTIL.setdefault(o["accessToken"], (10.0, 10.0))
    SECRETS.extend(v for k, v in o.items() if k in ("accessToken", "refreshToken"))
    return o


def access_only(o):
    return {k: v for k, v in o.items() if not k.startswith("refresh")}


class FakeBroker:
    """Mirrors the real broker's /usage and /usage/swap (perform_swap) behaviour."""

    def __init__(self, name, td, cd):
        self.td, self.cd, self.autoswap, self.swaps = td, cd, True, []
        self.mu, self.polling, self.last_poll_ms = threading.RLock(), False, 0
        self.token = "fake-broker-bearer-%s" % name
        (td / "token").write_text(self.token)
        fb = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                auth = self.headers.get("Authorization", "")[len("Bearer "):]
                if self.path == "/api/oauth/usage":
                    if auth in RATE429:
                        return self.send(429, {"error": {"type": "rate_limit_error"}})
                    if auth not in UTIL:
                        return self.send(401, {"error": "invalid token"})
                    u5, u7 = UTIL[auth]
                    return self.send(200, {"five_hour": {"utilization": u5}, "seven_day": {"utilization": u7}})
                if auth != fb.token:
                    return self.send(401, {"error": "bad bearer"})
                if self.path == "/usage":
                    return self.send(200, fb.usage())
                self.send(404, {})

            def do_POST(self):
                if self.headers.get("Authorization", "") != "Bearer " + fb.token:
                    return self.send(401, {"error": "bad bearer"})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/usage/swap":
                    ok, err = fb.swap(body.get("target_key"))
                    return self.send(200 if ok else 500, {"ok": ok} if ok else {"error": err})
                self.send(404, {})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self.poller, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def vault(self):
        return json.loads((self.td / "usage-accounts.json").read_text())

    def save(self, v):
        (self.td / "usage-accounts.json").write_text(json.dumps(v))

    def live(self):
        return json.loads((self.cd / ".review-fixture.json").read_text())

    def usage(self):
        live_tok = self.live().get("claudeAiOauth", {}).get("accessToken")
        rows = []
        for k, e in self.vault()["accounts"].items():
            tok = e["raw_oauth"].get("accessToken")
            u5, u7 = UTIL.get(tok, (0.0, 0.0))
            rows.append({"account_key": k, "label": e.get("email") or k[:8], "email": e.get("email"),
                         "updated_at_ms": self.last_poll_ms,
                         "five_hour": {"utilization": u5}, "seven_day": {"utilization": u7},
                         "is_active": tok == live_tok, "auto_enabled": True,
                         "state": e.get("_state", "fresh")})
        return {"autoswap": self.autoswap, "accounts": rows}

    def poller(self):
        """The broker's poll loop (every POLL_S while a tool run is in flight)."""
        while True:
            time.sleep(POLL_S)
            if self.polling:
                self.poll()

    def poll(self):
        """capture_active: the live login into the account list. Like the real broker, this is the
        ONLY place an email is recorded, and only for the active login, and only when missing."""
        with self.mu:
            live = (self.live().get("claudeAiOauth") or {})
            ident = IDENT.get(live.get("accessToken"))
            if ident:
                key, email = ident
                v = self.vault()
                e = v["accounts"].setdefault(key, {"account_key": key, "email": None})
                e["raw_oauth"], e["expires_at_ms"] = live, live["expiresAt"]
                if not e.get("email"):
                    e["email"] = email
                self.save(v)
            self.last_poll_ms = int(time.time() * 1000)

    def swap(self, target):
        with self.mu:
            return self._swap(target)

    def _swap(self, target):
        v = self.vault()
        if target not in v["accounts"]:
            return False, "unknown target account"
        lock = os.path.realpath(str(self.cd)) + ".lock"
        for _ in range(50):
            try:
                os.mkdir(lock)
                break
            except FileExistsError:
                time.sleep(0.05)
        else:
            return False, "lock busy"
        try:
            out = self.live().get("claudeAiOauth") or {}
            ident = IDENT.get(out.get("accessToken"))
            if ident:  # perform_swap captures the outgoing login first, WITHOUT its email
                key, _email = ident
                e = v["accounts"].setdefault(key, {"account_key": key, "email": None})
                e["raw_oauth"], e["expires_at_ms"] = out, out.get("expiresAt")
                self.save(v)
            (self.cd / ".review-fixture.json").write_text(json.dumps(
                {"claudeAiOauth": v["accounts"][target]["raw_oauth"]}))  # ONLY claudeAiOauth
        finally:
            os.rmdir(lock)
        self.swaps.append(target)
        return True, None


def setup_host(root, name, entries, live, extra=None):
    td, cd = root / name / "term", root / name / "claude"
    td.mkdir(parents=True)
    cd.mkdir(parents=True)
    accounts = {k: {"account_key": k, "email": e, "raw_oauth": o, "expires_at_ms": o["expiresAt"]}
                for k, e, o in entries}
    (td / "usage-accounts.json").write_text(json.dumps({"accounts": accounts}))
    (cd / ".review-fixture.json").write_text(json.dumps(dict(extra or {}, claudeAiOauth=live)))
    return td, cd, FakeBroker(name, td, cd)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sca-selftest-"))
    fake = tmp / "fake-aws"
    fake.write_text(ssm_selftest.FAKE_AWS.replace("__PY__", sys.executable))
    fake.chmod(0o755)
    state, log, forbid = tmp / "aws-state.json", tmp / "aws-log.jsonl", tmp / "forbid.txt"

    a1, a2 = oauth("acct-a1", "a1@x", "a1"), oauth("acct-a2", "a2@x", "a2")
    a3 = oauth("acct-a3", "a3@x", "a3", exp=NOW + 5 * 60 * 1000)
    a4, b1 = oauth("acct-a4", "a4@x", "a4"), oauth("acct-b1", "b1@x", "b1")
    c1, d1 = oauth("acct-c1", "c1@x", "c1"), oauth("acct-d1", "d1@x", "d1")
    b_extra = {"mcpOAuth": {"srv": {"accessToken": "mcp-secret-b-value"}}}
    SECRETS.append("mcp-secret-b-value")

    hosts = {
        "a": setup_host(tmp, "a", [("acct-a1", "a1@x", a1), ("acct-a2", "a2@x", a2),
                                   ("acct-a3", "a3@x", a3), ("acct-a4", "a4@x", a4)], a1),
        "b": setup_host(tmp, "b", [("acct-b1", "b1@x", b1)], b1, b_extra),
        "c": setup_host(tmp, "c", [("acct-c1", "c1@x", c1)], c1),
        "d": setup_host(tmp, "d", [("acct-d1", "d1@x", d1), ("acct-a2", "a2@x", access_only(a2))],
                        access_only(a2), {"otherKey": 1}),
    }
    outputs = []

    def run(host, *args):
        td, cd, fb = hosts[host]
        forbid.write_text("\n".join(SECRETS) + "\n")
        env = dict(os.environ, SSM_SECRETS_AWS=str(fake), FAKE_AWS_STATE=str(state),
                   FAKE_AWS_LOG=str(log), FAKE_AWS_FORBID=str(forbid), NOSTROMO_SYNC_HOST=host,
                   NOSTROMO_REVIEW_OBSERVER_TERM_DIR=str(td), CLAUDE_CONFIG_DIR=str(cd),
                   OBSERVER_TERM_BROKER_URL=fb.url, NOSTROMO_SYNC_USAGE_URL=fb.url + "/api/oauth/usage",
                   NOSTROMO_SYNC_POLL_SECS=str(POLL_S))
        env.pop("CLAUDE_SECURESTORAGE_CONFIG_DIR", None)
        fb.polling = True
        try:
            r = subprocess.run([sys.executable, str(TOOL)] + list(args), env=env, capture_output=True,
                               text=True, timeout=120)
        finally:
            fb.polling = False
        time.sleep(0.05)
        outputs.append(r.stdout + r.stderr)
        return r

    def params():
        return json.loads(state.read_text())["params"] if state.exists() else {}

    def vault(h):
        return hosts[h][2].vault()["accounts"]

    def live(h):
        return hosts[h][2].live()

    def swaps(h):
        return list(hosts[h][2].swaps)

    def rotate(h, key, email, tag, extra_h=9):
        """The owner's claude/broker refreshed an account: new tokens in vault (and live if active)."""
        fb = hosts[h][2]
        v = fb.vault()
        was_live = live(h)["claudeAiOauth"]["accessToken"] == v["accounts"][key]["raw_oauth"]["accessToken"]
        o = oauth(key, email, tag, exp=NOW + extra_h * H)
        v["accounts"][key]["raw_oauth"], v["accounts"][key]["expires_at_ms"] = o, o["expiresAt"]
        fb.save(v)
        if was_live:
            d = live(h)
            d["claudeAiOauth"] = o
            (hosts[h][1] / ".review-fixture.json").write_text(json.dumps(d))
        return o

    b_live_before = json.dumps(live("b"), sort_keys=True)
    d_live_before = json.dumps(live("d"), sort_keys=True)

    print("choose on a, b, d (c chooses nothing yet)")
    check(run("a", "choose", "A1@x,a2@x", "a3@x", "b1@x", "c1@x").returncode == 0, "choose on a (mixed case, commas)")
    check(run("b", "choose", "a1@x", "a3@x", "b1@x", "c1@x").returncode == 0, "choose on b")
    check(run("d", "choose", "--all").returncode == 0, "choose --all on d")
    check(run("b", "choose", "--all", "x@y").returncode == 2, "choose refuses --all together with emails")
    check(run("b", "choose", "not-an-email").returncode == 2, "choose refuses a non-email")
    check(oct((hosts["a"][0] / "claude-account-sync.json").stat().st_mode & 0o777) == "0o600",
          "the choice file is 0600")

    print("round 1: sync a, b (its active account is at 85%), c, d")
    UTIL[b1["accessToken"]] = (85.0, 10.0)
    for h in ("a", "b", "c", "d"):
        r = run(h, "sync")
        check(r.returncode == 0, "sync %s exits 0 (%s)" % (h, (r.stderr or r.stdout).strip()[:160]))
        if h == "b":
            check("wait" in r.stdout and "85%" in r.stdout, "b: nothing added while its active account is at 85%")
    check(swaps("b") == [] and "acct-a1" not in vault("b"), "... and b's broker was not touched")
    check("no accounts chosen" in outputs[-2], "c (no choice) says so and does nothing")
    check(swaps("c") == [], "... c's broker untouched")

    P = params()
    dump = json.dumps(P)
    check(all(s not in dump for s in SECRETS if "REFRESH" in s) and "refreshToken" not in dump,
          "no refresh token anywhere in SSM")
    check(all(p["Type"] == "SecureString" for p in P.values()), "every parameter is a SecureString")
    check(all(p.get("Description") for p in P.values()), "every parameter carries a description")
    pre = "/nottracked/claude-accounts/"
    names = set(P)
    check({pre + "acct-a1", pre + "acct-a2"} <= names, "a lends its chosen, valid accounts")
    check(pre + "acct-a3" not in names, "a does not lend a token with under 20 min left")
    check(pre + "acct-a4" not in names, "a never lends an account it did not choose")
    check(pre + "acct-b1" in names and pre + "acct-d1" in names, "b and d lend their own accounts")
    check(pre + "acct-c1" not in names, "c (no choice) lends nothing")
    check(json.loads(P[pre + "acct-a2"]["Value"])["owner"] == "a", "d never re-lends its borrowed copy of a2")

    vd = vault("d")
    check(vd.get("acct-a1", {}).get("raw_oauth", {}).get("accessToken") == a1["accessToken"]
          and vd.get("acct-b1", {}).get("raw_oauth", {}).get("accessToken") == b1["accessToken"],
          "d: a1 and b1 reached the broker's account list")
    check(all("refreshToken" not in e["raw_oauth"] for k, e in vd.items() if k != "acct-d1"),
          "d: borrowed entries carry no refresh token")
    check(swaps("d") == ["acct-a2", "acct-a2"], "d: one swap back to its current login per account added")
    check(vd.get("acct-a1", {}).get("email") == "a1@x",
          "d: the first borrowed account (a1) was held across a broker poll and has its email")
    check(json.dumps(live("d"), sort_keys=True) == d_live_before,
          "d: the credentials file is back exactly as it was (other keys included)")

    print("round 2: b's active account drops to 10%; sync a, b, d")
    UTIL[b1["accessToken"]] = (10.0, 10.0)
    for h in ("a", "b", "d"):
        run(h, "sync")
    check(vault("b").get("acct-a1", {}).get("raw_oauth", {}).get("accessToken") == a1["accessToken"],
          "b: a1 added now")
    check(json.dumps(live("b"), sort_keys=True) == b_live_before,
          "b: credentials file restored exactly, its refresh token and MCP key intact")
    check("acct-a2" not in vault("b"), "b: a2 (not chosen) never added")
    check(vault("a").get("acct-b1", {}).get("raw_oauth", {}).get("accessToken") == b1["accessToken"],
          "a: b1 added")
    check("acct-d1" not in vault("a"), "a: d1 (not chosen) never added")
    check(len(swaps("d")) <= 3 and set(swaps("d")) == {"acct-a2"},
          "d: nothing new to add; at most one more swap back (recording b1's email)")
    for h in ("a", "b", "d"):
        blank = sorted(k for k, e in vault(h).items() if not e.get("email"))
        check(not blank, "%s: every account in its broker has an email (%s)" % (h, ", ".join(blank) or "none missing"))
    check(json.dumps(live("d"), sort_keys=True) == d_live_before,
          "d: credentials file still exactly as before after the email capture")
    check(json.loads(params()[pre + "acct-a1"]["Value"])["owner"] == "a",
          "b never re-lends its borrowed copy of a1")

    print("a capped account is not added until it has headroom")
    run("c", "choose", "c1@x")
    UTIL[c1["accessToken"]] = (95.0, 10.0)
    run("c", "sync")
    r = run("d", "sync")
    check("acct-c1" not in vault("d") and "95%" in r.stdout, "d: c1 at 95% is not added")
    UTIL[c1["accessToken"]] = (10.0, 10.0)
    run("d", "sync")
    check("acct-c1" in vault("d"), "d: c1 added once it has headroom")

    print("choose --include-full adds a capped account, and the setting survives a re-choose")
    UTIL[c1["accessToken"]] = (95.0, 10.0)
    choice_b = hosts["b"][0] / "claude-account-sync.json"
    check(run("b", "choose", "--include-full").returncode == 0, "b: choose --include-full on its own")
    r = run("b", "sync")
    check("acct-c1" in vault("b") and "not added" not in r.stdout, "b: c1 at 95% added with --include-full")
    check("email is recorded once it has headroom" in r.stdout and not vault("b")["acct-c1"].get("email"),
          "b: ... but not held as the login while full; its email waits for headroom")
    run("b", "choose", "a1@x", "a3@x", "b1@x", "c1@x")
    check(json.loads(choice_b.read_text()).get("include_full") is True, "b: re-choosing keeps include_full")
    check(run("b", "choose", "--no-include-full").returncode == 0, "b: choose --no-include-full")
    check(json.loads(choice_b.read_text()).get("include_full") is False, "b: --no-include-full clears it")
    UTIL[c1["accessToken"]] = (10.0, 10.0)

    print("renew: the owner refreshes a2, which d is running on")
    a2r = rotate("a", "acct-a2", "a2@x", "a2r")
    run("a", "sync")
    n = len(swaps("d"))
    r = run("d", "sync")
    dl = live("d")
    check(dl["claudeAiOauth"]["accessToken"] == a2r["accessToken"] and "refreshToken" not in dl["claudeAiOauth"],
          "d: its active borrowed login now holds the newer token (still no refresh token)")
    check(dl.get("otherKey") == 1, "d: other keys in the credentials file kept")
    check(len(swaps("d")) == n, "d: renewing needs no swap")
    hosts["d"][2].poll()

    print("re-add: b's copy of a1 is about to expire and a lends a newer one")
    fb = hosts["b"][2]
    v = fb.vault()
    v["accounts"]["acct-a1"]["expires_at_ms"] = NOW + 30 * 60 * 1000
    v["accounts"]["acct-a1"]["raw_oauth"]["expiresAt"] = NOW + 30 * 60 * 1000
    fb.save(v)
    a1r = rotate("a", "acct-a1", "a1@x", "a1r")
    run("a", "sync")
    run("b", "sync")
    check(vault("b")["acct-a1"]["raw_oauth"]["accessToken"] == a1r["accessToken"], "b: the newer a1 copy replaced the old")
    check(json.dumps(live("b"), sort_keys=True) == b_live_before, "b: credentials file restored again")

    print("repair: a host where an older version added borrowed accounts without their emails")
    e1 = oauth("acct-e1", "e1@x", "e1")
    e_extra = {"mcpOAuth": {"srv": {"accessToken": "mcp-secret-e-value"}}}
    SECRETS.append("mcp-secret-e-value")
    hosts["e"] = setup_host(tmp, "e", [("acct-e1", "e1@x", e1), ("acct-a1", None, access_only(a1r)),
                                       ("acct-b1", None, access_only(b1))], e1, e_extra)
    e_live_before = json.dumps(live("e"), sort_keys=True)
    run("e", "choose", "a1@x", "b1@x")
    r = run("e", "status")
    check("2 account(s) with no email" in r.stdout and "repair" in r.stdout,
          "e: status names the accounts with no email and says to run repair")
    r = run("e", "sync")
    got = sorted(k for k, e in vault("e").items() if e.get("email") and k != "acct-e1")
    check(len(got) == 1 and "1 email(s) recorded" in r.stdout,
          "e: sync records one missing email per run (%s)" % ", ".join(got))
    # The direct usage read is rate limited (429) for both borrowed accounts; the broker already
    # polls them, so repair must use the broker's figure and still record their emails.
    RATE429.update({a1r["accessToken"], b1["accessToken"]})
    r = run("e", "repair")
    check(r.returncode == 0 and vault("e")["acct-a1"].get("email") == "a1@x"
          and vault("e")["acct-b1"].get("email") == "b1@x" and "429" not in r.stdout
          and "could not read its usage" not in r.stdout,
          "e: repair records the rest, using the broker's usage while the direct read is rate limited")
    RATE429.clear()
    check(json.dumps(live("e"), sort_keys=True) == e_live_before,
          "e: credentials file restored exactly (its refresh token and MCP key intact)")
    check(set(swaps("e")) == {"acct-e1"} and all("refreshToken" not in vault("e")[k]["raw_oauth"]
                                                 for k in ("acct-a1", "acct-b1")),
          "e: every swap went back to its own login, and borrowed entries still hold no refresh token")
    r = run("e", "status")
    check("with no email" not in r.stdout, "e: status is clean after repair")

    print("move off: d is running on a2, a stops lending it, and it expires in 10 min")
    run("a", "choose", "a1@x", "a3@x", "b1@x", "c1@x")
    run("a", "sync")
    check(pre + "acct-a2" not in params(), "a withdraws a2 when un-chosen")
    fbd = hosts["d"][2]
    d = live("d")
    d["claudeAiOauth"]["expiresAt"] = NOW + 10 * 60 * 1000
    (hosts["d"][1] / ".review-fixture.json").write_text(json.dumps(d))
    fbd.poll()
    UTIL[d1["accessToken"]] = (5.0, 5.0)
    fbd.autoswap = False
    n = len(swaps("d"))
    r = run("d", "sync")
    check("MANUAL" in r.stdout and len(swaps("d")) == n, "d: MANUAL failover — reported, no swap")
    fbd.autoswap = True
    r = run("d", "sync")
    dl = live("d")
    check(swaps("d")[-1] == "acct-d1" and dl["claudeAiOauth"]["accessToken"] == d1["accessToken"],
          "d: AUTO — moved to the account with the most headroom (its own d1)")
    check(dl.get("otherKey") == 1, "d: other keys restored after the broker's swap dropped them")

    print("stuck failover is reported")
    UTIL[b1["accessToken"]] = (95.0, 20.0)
    UTIL[a1r["accessToken"]] = (92.0, 20.0)
    r = run("b", "sync")
    check("failover:" not in r.stdout, "b: c1 (10%) can still take over, so nothing is reported")
    UTIL[c1["accessToken"]] = (91.0, 20.0)
    r = run("b", "sync")
    check("failover:" in r.stdout and "2 also at/over" in r.stdout,
          "b: with every account full, it says why it can't fail over")

    print("list / status / withdraw")
    r = run("b", "list", "--json")
    rows = {x["email"]: x for x in (json.loads(r.stdout).get("accounts", []) if r.returncode == 0 else [])}
    check(rows.get("a1@x", {}).get("chosen") is True and rows.get("a1@x", {}).get("in_broker") is True,
          "list --json: a1 chosen and in the broker")
    check(rows.get("b1@x", {}).get("where") == "logged in here" and rows["b1@x"].get("active_here"),
          "list --json: b1 logged in and active here")
    r = run("b", "status")
    check(r.returncode == 0 and "in the broker" in r.stdout and "failover:" in r.stdout, "status runs")
    run("b", "choose", "--none")
    run("b", "sync")
    check(pre + "acct-b1" not in params(), "b withdraws b1 after --none")

    print("guards")
    spec2 = importlib.util.spec_from_file_location("sca", TOOL)
    sca = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(sca)

    class NoCtx:
        prefix = "/x"

        def meta_one(self, *_):
            raise AssertionError("AWS called")

        def put(self, *_a, **_k):
            raise AssertionError("AWS called")
    try:
        sca.put_param(NoCtx(), "k", {"claudeAiOauth": {"refreshToken": "zzz"}}, "desc desc desc desc desc")
        refused = False
    except sca.ssm.Refused:
        refused = True
    check(refused, "put_param refuses a refresh token")
    lockcfg = tmp / "lockcfg"
    lockcfg.mkdir()
    os.environ["CLAUDE_CONFIG_DIR"] = str(lockcfg)
    os.environ.pop("CLAUDE_SECURESTORAGE_CONFIG_DIR", None)
    held = os.path.realpath(str(lockcfg)) + ".lock"
    os.mkdir(held)
    t0 = time.time()
    try:
        with sca.ClaudeLock():
            busy = False
    except sca.LockBusy:
        busy = True
    check(busy and os.path.isdir(held), "a lock claude holds is waited on, then refused (%.1fs)" % (time.time() - t0))
    os.utime(held, (time.time() - 60, time.time() - 60))
    with sca.ClaudeLock():
        took = True
    check(took and not os.path.exists(held), "a stale lock (>10 s) is taken over and released")

    allout = "\n".join(outputs)
    check(all(s not in allout for s in SECRETS), "no token (access, refresh or MCP) ever printed")
    check(all(s not in log.read_text() for s in SECRETS), "no token ever on an aws command line")

    print("\n%s: %d failure(s)" % ("PASS" if not FAILS else "FAIL", len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
