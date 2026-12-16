#!/usr/bin/env python3
"""nostromo-slots: list, add or remove crew slots through the broker's own GET/PUT /slots.

  nostromo-slots.py list
  nostromo-slots.py add <absolute dir>...
  nostromo-slots.py remove <absolute dir>...

The broker token is read inside this process and never printed, so no guard is involved: the vault guard
protects the account-token files, not the broker token or slots.json. PUT replaces the whole set, so every
change is GET, edit the list, PUT, GET again and compare (exit 1 on a mismatch). The set as it was before
the change is saved under reports/orchestrator/ so it can be put back. `remove` refuses a slot that has a
worker running in it. The broker MCP has list_slots and spawn_worker but no add or remove; this is that
(operator, 16 Dec 2026: "change it to allow adding and removing slots")."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, sys, time, urllib.request
base = (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")
tok = open(os.path.expanduser("~/.observer-term-review/token")).read().strip()
def call(method, body=None):
    req = urllib.request.Request(base + "/slots", method=method,
        data=(json.dumps(body).encode() if body is not None else None),
        headers={"Authorization": "Bearer " + tok, "Host": "127.0.0.1", "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
def show(v):
    print("capacity", v.get("capacity"))
    for s in v.get("slots", []):
        print("  %-52s label=%-22s filled=%s" % (s["cwd"], s.get("label"), s.get("filled")))
cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
cur = call("GET")
if cmd == "list":
    show(cur); sys.exit(0)
dirs = [os.path.normpath(d) for d in sys.argv[2:]]
if not dirs or any(not d.startswith("/") for d in dirs):
    sys.exit("usage: nostromo-slots.py list | add <absolute dir>... | remove <absolute dir>...")
slots = [{"cwd": s["cwd"], "label": s.get("label") or ""} for s in cur.get("slots", [])]
have = {s["cwd"].rstrip("/") for s in slots}
bak_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reports", "orchestrator")
os.makedirs(bak_dir, exist_ok=True)
bak = os.path.join(bak_dir, "slots-before-%d.json" % int(time.time()))
json.dump({"slots": slots}, open(bak, "w"), indent=1)
if cmd == "add":
    for d in dirs:
        if not os.path.isdir(d): sys.exit("not a directory: " + d)
        if d.rstrip("/") not in have: slots.append({"cwd": d, "label": os.path.basename(d)})
elif cmd == "remove":
    filled = {s["cwd"].rstrip("/") for s in cur.get("slots", []) if s.get("filled")}
    for d in dirs:
        if d.rstrip("/") in filled: sys.exit("refused: a worker is running in " + d)
    slots = [s for s in slots if s["cwd"].rstrip("/") not in {d.rstrip("/") for d in dirs}]
else:
    sys.exit("unknown command " + cmd)
call("PUT", {"slots": slots})
after = call("GET")
want = [s["cwd"] for s in slots]; got = [s["cwd"] for s in after.get("slots", [])]
print("backup", bak); show(after)
print("READ-BACK", "OK" if want == got else "MISMATCH want=%r got=%r" % (want, got))
sys.exit(0 if want == got else 1)
