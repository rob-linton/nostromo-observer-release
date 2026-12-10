#!/usr/bin/env python3
"""nostromo-usage-nopoll — the broker's per-account usage no-poll list (operator, 10 Dec 2026).

Back ONE account off the broker's usage poller (for example one that keeps getting HTTP 429)
without stopping the poller for every account, as NOSTROMO_USAGE_ENABLED=0 did. The broker keeps
the list in ~/.observer-term-review/usage-nopoll.json and re-reads it every poll cycle, so an add or a
remove takes effect on the next cycle with no restart. A listed account gets no usage request, no
token refresh and no credentials read (the active account too); its row keeps its last numbers
and GET /usage marks it `nopoll`. bin/nostromo-usage.py shows it as PAUSED, never FROZEN.

USAGE
    bin/nostromo-usage-nopoll.py add <email|account_key> [--minutes N] [--reason TEXT]
    bin/nostromo-usage-nopoll.py remove <email|account_key>
    bin/nostromo-usage-nopoll.py list
    (add --json / list --json print the broker's JSON instead of lines)

    No --minutes = paused until removed. The account must be one the broker knows (an email or
    account_key in its usage vault); an unknown one is refused (404).

INPUTS (the same discovery as bin/nostromo-usage.py)
    broker   $OBSERVER_TERM_BROKER_URL, else http://127.0.0.1:8910
    token    $NOSTROMO_REVIEW_OBSERVER_TERM_DIR/token, else ~/.observer-term-review/token  (bearer; never printed)

EXIT  0 done; 1 the broker refused or could not be reached (one clear line); 2 usage error.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import getpass
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime


def _token() -> str:
    base = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
    return pathlib.Path(base, "token").read_text().strip()


def _base() -> str:
    return (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")


def _call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(_base() + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + _token(),
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 — loopback broker
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            doc = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            doc = {}
        return e.code, doc if isinstance(doc, dict) else {}


def _hhmm(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0).astimezone().strftime("%a %H:%M")
    except Exception:  # noqa: BLE001
        return "?"


def render(doc: dict) -> str:
    rows = doc.get("accounts") or []
    lines = []
    if doc.get("error"):
        lines.append(f"WARNING the no-poll file is unreadable, so the broker polls EVERY account: {doc['error']}")
    if not rows:
        lines.append("no-poll list: empty (every account is polled)")
    for r in rows:
        until = "until removed" if r.get("until_ms") is None else f"until {_hhmm(r['until_ms'])}"
        state = "EXPIRED (ignored)" if r.get("expired") else "PAUSED"
        extra = [] if r.get("known", True) else ["not a known account"]
        if r.get("reason"):
            extra.append(r["reason"])
        if r.get("added_by"):
            extra.append(f"by {r['added_by']} at {_hhmm(r.get('added_at_ms'))}")
        lines.append(f"{state} {r.get('account')} {until}" + (f" ({'; '.join(extra)})" if extra else ""))
    if doc.get("removed"):
        lines.insert(0, f"removed: {', '.join(doc['removed'])} (polled again next cycle)")
    return "\n".join(lines)


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="nostromo-usage-nopoll.py",
                                 description="Pause or resume usage polling for one account.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="stop polling an account (until removed, or for --minutes)")
    a.add_argument("account")
    a.add_argument("--minutes", type=float, default=None)
    a.add_argument("--reason", default="")
    a.add_argument("--json", action="store_true")
    r = sub.add_parser("remove", help="poll the account again from the next cycle")
    r.add_argument("account")
    r.add_argument("--json", action="store_true")
    ls = sub.add_parser("list", help="show the list")
    ls.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "add":
        if args.minutes is not None and not args.minutes > 0:
            print("nostromo-usage-nopoll: --minutes must be a positive number (omit it for until removed)")
            return 2
        body = {"account": args.account, "reason": args.reason,
                "by": os.environ.get("OBSERVER_TERM_PANE_ID") and f"pane {os.environ['OBSERVER_TERM_PANE_ID']}"
                or getpass.getuser()}
        if args.minutes is not None:
            body["minutes"] = args.minutes
        code, doc = _call("POST", "/usage/nopoll", body)
    elif args.cmd == "remove":
        code, doc = _call("DELETE", "/usage/nopoll/" + urllib.parse.quote(args.account, safe=""))
    else:
        code, doc = _call("GET", "/usage/nopoll")
    if code != 200:
        print(f"nostromo-usage-nopoll: broker refused ({code}): {doc.get('error') or 'no detail'}")
        return 1
    print(json.dumps(doc) if args.json else render(doc))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 — one clear line, never a traceback
        print(f"nostromo-usage-nopoll: ERROR {type(e).__name__}: {e}")
        sys.exit(1)
