#!/usr/bin/env python3
"""Self-test for bin/nostromo-credguard.sh against a throwaway HOME with FAKE tokens only.

Long-lived tokens (operator, 23 Dec 2026): `valid` accepts a token-only live file (no refresh
token, scopes user:inference, expiresAt ahead), and `restore` never writes a browser-login backup
over one. Both halves: a browser login still validates and still restores over a broken file.
Run: python3 bin/nostromo-credguard-selftest.py   (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

GUARD = pathlib.Path(__file__).resolve().parent / "nostromo-credguard.sh"
FAILS = []


def expect(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def run(home, *args):
    env = dict(os.environ, HOME=home)
    p = subprocess.run(["bash", str(GUARD), *args], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def put(path, oauth):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"claudeAiOauth": oauth}))


def main():
    now = int(time.time() * 1000)
    browser = {"accessToken": "fake-browser-at", "refreshToken": "fake-browser-rt", "expiresAt": now + 3600_000}
    longlived = {"accessToken": "fake-long-lived-at", "refreshToken": "", "expiresAt": now + 300 * 86400_000,
                 "scopes": ["user:inference"]}
    expired_ll = dict(longlived, expiresAt=now - 1)
    lent = {"accessToken": "fake-lent-at", "refreshToken": "", "expiresAt": now + 3600_000}
    broken = {"accessToken": "", "refreshToken": "", "expiresAt": 0}
    with tempfile.TemporaryDirectory() as h:
        live = pathlib.Path(h, ".nostromo-review-agent", ".review-fixture.json")
        bk = pathlib.Path(h, ".observer-term-review", "nostromo-cred-backup.json")
        put(live, longlived)
        rc, out = run(h, "status")
        expect("a long-lived live file is valid", "live creds valid" in out)
        put(bk, browser)
        rc, out = run(h, "restore")
        expect("restore refuses to write a browser login over a long-lived file", rc == 1 and "long-lived" in out)
        expect("the long-lived live file is unchanged", json.loads(live.read_text())["claudeAiOauth"] == longlived)
        rc, out = run(h, "snapshot")
        expect("snapshot backs up a long-lived live file", rc == 0 and "UPDATED" in out
               and json.loads(bk.read_text())["claudeAiOauth"] == longlived)
        # The other halves.
        put(live, expired_ll)
        rc, out = run(h, "status")
        expect("an EXPIRED long-lived file is invalid", "INVALID" in out)
        put(live, lent)
        rc, out = run(h, "status")
        expect("a lent token (no refresh, no inference scope) is still invalid", "INVALID" in out)
        put(live, browser)
        rc, out = run(h, "status")
        expect("a browser login is still valid", "live creds valid" in out)
        put(bk, browser)
        put(live, broken)
        rc, out = run(h, "restore")
        expect("restore still repairs a broken file from a browser backup",
               rc == 0 and json.loads(live.read_text())["claudeAiOauth"] == browser)
        put(live, expired_ll)
        rc, out = run(h, "restore")
        expect("restore is allowed over an expired long-lived file", rc == 0)
        expect("no token value is printed", "fake-browser-at" not in out and "fake-long-lived-at" not in out)
    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAIL'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
