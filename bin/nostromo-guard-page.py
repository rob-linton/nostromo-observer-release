#!/usr/bin/env python3
"""nostromo-guard-page.py TEXT: post one line to the operator's Slack -ask channel through the broker.

For bin/nostromo-outside-guard.sh, which runs with no Claude session: until 20 Dec 2026 its "the XO is
silent" finding reached only a log file and an escalation row, and on 19 Dec the fleet sat unsupervised
for about 8 hours with the broker up and able to send Slack. Calls the broker's MCP tool slack_send, the
same client as bin/nostromo-tick-write.py mcp_call. The broker token is read here, never on argv.

Channel: $NOSTROMO_GUARD_PAGE_CHANNEL, else nostromo-fleet-ask when NOSTROMO_FLEET_CHANNELS=1, else
nostromo-<login>-ask. Prints "sent to #<channel>" (exit 0) or the reason it was not sent (exit 1).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import getpass
import json
import os
import re
import sys
import urllib.request


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        print("usage: nostromo-guard-page.py TEXT")
        return 1
    base = (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")
    if not re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?$", base):
        print("broker URL is not local")   # refused before the token is read: no connection is made
        return 1
    chan = os.environ.get("NOSTROMO_GUARD_PAGE_CHANNEL") or (
        "nostromo-fleet-ask" if os.environ.get("NOSTROMO_FLEET_CHANNELS") == "1"
        else f"nostromo-{getpass.getuser()}-ask")
    tok = ""
    try:
        d = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
        with open(os.path.join(d, "token")) as fh:
            tok = fh.read().strip()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(body, sid=None):
            h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"}
            if sid:
                h["Mcp-Session-Id"] = sid
            req = urllib.request.Request(base + "/mcp", data=json.dumps(body).encode(), headers=h)
            with opener.open(req, timeout=15) as r:
                raw, sid2 = r.read().decode(), r.headers.get("mcp-session-id") or ""
            ds = [ln[6:] for ln in raw.splitlines() if ln.startswith("data: ") and ln[6:].strip()]
            m = re.search(r"\{.*\}", ds[-1] if ds else raw, re.S)
            return (json.loads(m.group(0)) if m else {}), sid2

        _, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "nostromo-guard-page", "version": "1"}}})
        post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
        r, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "slack_send",
            "arguments": {"channel": chan, "text": "\U0001f6f0️ " + " ".join(sys.argv[1].split())[:900]}}}, sid)
        res = r.get("result") or {}
        txt = ((res.get("content") or [{}])[0] or {}).get("text") or ""
        try:
            body = json.loads(txt)
        except ValueError:
            body = {}
        if r.get("error") or res.get("isError") or not (isinstance(body, dict) and body.get("ok") is True):
            why = f"slack_send not ok: {txt or r.get('error') or 'empty reply'}"
            print(" ".join(why.replace(tok, "<token>").split())[:200])
            return 1
    except Exception as e:  # noqa: BLE001  a page that cannot be sent is reported, never fatal
        why = f"{type(e).__name__}: {e}"
        print(" ".join((why.replace(tok, "<token>") if tok else why).split())[:200])
        return 1
    print(f"sent to #{chan}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
