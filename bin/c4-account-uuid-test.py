#!/usr/bin/env python3
"""C4 / account_uuid live test — is a headless credentials hot-swap honored?

The gate for AUTO-failover (see the /account-usage skill): does the Anthropic
server accept a request that CONTINUES a headless stream-json conversation after
the credentials file is hot-swapped from account A to account B mid-conversation?
PASS = the server does not bind the session to the original account_uuid, so
failover works end-to-end with no bounce-on-swap fallback.

SAFE BY CONSTRUCTION: runs a throwaway `claude -p` in an isolated CLAUDE_CONFIG_DIR
(claude's creds path honors CLAUDE_CONFIG_DIR before $HOME/.nostromo-review-agent), so the live
`~/.nostromo-review-agent/.review-fixture.json` that backs the fleet and your own session is never
read for the swap or written. Account A's token is only COPIED into the isolated
dir (read-only use, never rotated). Account B is any INACTIVE vault account whose
access token is still fresh — so we never refresh (which would rotate B's vault
refresh-token). If no fresh inactive account exists, the test aborts rather than
refresh.

Run: python3 bin/c4-account-uuid-test.py     (needs >=2 max accounts in the vault)
Re-run this across a major `claude` upgrade to re-confirm (DIRECTIVE #2).
"""
raise SystemExit('Account transfer is disabled in this review.')

import json, os, subprocess, sys, tempfile, threading, time, shutil, queue

HOME = os.path.expanduser("~")
LIVE_CREDS = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", os.path.join(HOME, ".nostromo-review-agent")), ".review-fixture.json")
VAULT = os.path.join(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.join(HOME, ".observer-term-review")), "usage-accounts.json")


def load_live_oauth():
    return json.load(open(LIVE_CREDS))["claudeAiOauth"]


def pick_target(active_oauth):
    """Any inactive vault account with a fresh access token distinct from active."""
    if not os.path.exists(VAULT):
        raise SystemExit(f"no vault at {VAULT} — need >=2 accounts logged in")
    accts = json.load(open(VAULT)).get("accounts", {})
    now = int(time.time() * 1000)
    active_tok = active_oauth.get("accessToken")
    for key, e in accts.items():
        oauth = e.get("raw_oauth", {})
        tok = oauth.get("accessToken")
        exp = oauth.get("expiresAt") or e.get("expires_at_ms") or 0
        if tok and tok != active_tok and exp > now + 60_000:
            return key, oauth
    raise SystemExit(
        "no INACTIVE vault account with a fresh access token found — log in a "
        "second account (and/or let its token be fresh) before running. Refusing "
        "to refresh (would rotate a vault refresh-token)."
    )


def write_creds(path, oauth):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"claudeAiOauth": oauth}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Worker:
    def __init__(self, cfg_dir):
        env = dict(os.environ)
        env["CLAUDE_CONFIG_DIR"] = cfg_dir
        for bad in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
            env.pop(bad, None)
        self.p = subprocess.Popen(
            ["claude", "-p", "--input-format", "stream-json",
             "--output-format", "stream-json", "--verbose"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, text=True, bufsize=1)
        self.q = queue.Queue()
        self.errlines = []
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._err, daemon=True).start()

    def _reader(self):
        for line in self.p.stdout:
            line = line.strip()
            if line:
                self.q.put(line)
        self.q.put(None)

    def _err(self):
        for line in self.p.stderr:
            self.errlines.append(line.rstrip())

    def turn(self, text, timeout=90):
        msg = json.dumps({"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None})
        self.p.stdin.write(msg + "\n"); self.p.stdin.flush()
        events, deadline = [], time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.q.get(timeout=deadline - time.time())
            except queue.Empty:
                break
            if line is None:
                events.append({"type": "__eof__"}); break
            try:
                v = json.loads(line)
            except Exception:
                continue
            events.append(v)
            if v.get("type") == "result":
                return v, events
        return None, events

    def stop(self):
        try:
            self.p.terminate(); self.p.wait(timeout=5)
        except Exception:
            try: self.p.kill()
            except Exception: pass


def sid(events):
    return next((v.get("session_id") for v in events if v.get("type") == "system"), None)


def show(events):
    for v in events:
        t = v.get("type")
        if t == "system" and v.get("subtype") == "init":
            print(f"  [init] session={str(v.get('session_id'))[:12]} model={v.get('model')}")
        elif t == "assistant":
            c = v.get("message", {}).get("content", "")
            if isinstance(c, list):
                c = "".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
            print(f"  [assistant] {str(c).strip()[:80]}")
        elif t == "result":
            print(f"  [result] is_error={v.get('is_error')} result={str(v.get('result',''))[:60]}")
        elif t == "__eof__":
            print("  [EOF]")


def main():
    A = load_live_oauth()
    bkey, B = pick_target(A)
    print(f"A = live active account   B = inactive vault account {bkey[:12]}…")
    cfg = tempfile.mkdtemp(prefix="c4-uuid-")
    try:
        write_creds(os.path.join(cfg, ".review-fixture.json"), A)
        s = os.path.join(HOME, ".nostromo-review-agent", "settings.json")
        if os.path.exists(s):
            shutil.copy(s, os.path.join(cfg, "settings.json"))
        w = Worker(cfg)
        try:
            print("\n=== TURN 1 (account A) ===")
            r1, e1 = w.turn("Reply with exactly the word ALPHA and nothing else.")
            show(e1)
            if not (r1 and not r1.get("is_error", True)):
                print("\nturn 1 failed on A — cannot test. stderr:"); [print("  " + l) for l in w.errlines[-8:]]
                return 2
            print("\n=== SWAP isolated creds A -> B ===")
            write_creds(os.path.join(cfg, ".review-fixture.json"), B)
            print("\n=== TURN 2 (same session, account B) ===")
            r2, e2 = w.turn("Reply with exactly the word BRAVO and nothing else.")
            show(e2)
            ok2 = bool(r2) and not r2.get("is_error", True)
            same = sid(e1) == sid(e2)
            print("\n===== VERDICT =====")
            if ok2 and same:
                print("PASS: session continued across the A->B swap — account_uuid NOT bound; "
                      "headless failover honored end-to-end.")
                return 0
            if ok2 and not same:
                print("PARTIAL: turn 2 ok but on a NEW session id (restarted, not continued). "
                      "Fine for /tick's per-turn model.")
                return 0
            print("FAIL: turn 2 rejected after swap — server tied the session to A. Fallback: "
                  "swap-at-fresh-conversation. stderr:"); [print("  " + l) for l in w.errlines[-10:]]
            return 1
        finally:
            w.stop()
    finally:
        shutil.rmtree(cfg, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
