#!/usr/bin/env python3
"""Merge operator ask-channel messages into a durable local corpus for the intent-check.

FIX A (intent-drift 2026-08-16): the super-tick intent-check read ONLY the terminal
session JSONL, so operator directives typed into Slack were invisible and a >24h drift
went uncaught. This makes the Slack directive corpus durable and LOCAL so the intent
extractor can read it like any other file.

S2.10 (Flag Bridge, §9.6.2): the input is now the BROKER's JSON (from `slack_poll` or the
`GET /slack/raw` endpoint), not the retired plugin MCP's text. It keeps ONLY genuine
operator messages using the broker's mechanical `is_operator` flag (a bot is NEVER the
operator — R-3.1; NOSTROMO's own 🛰️ posts are also dropped), and merges {ts,text} into
reports/orchestrator/slack-ask-corpus.jsonl (dedup by ts).

Usage:
  slack_poll(...) JSON            | bin/slack-corpus-merge.py           # read JSON on stdin
  bin/slack-corpus-merge.py --fetch --channel <name|id> [--since <ts>]  # read GET /slack/raw itself
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import sys, os, json, argparse, urllib.request, urllib.parse

CORPUS = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "reports", "orchestrator", "slack-ask-corpus.jsonl")
)


def broker_base() -> str:
    """Broker base URL from OBSERVER_TERM_BROKER_URL / BROKER_BIND, else the default."""
    url = os.environ.get("OBSERVER_TERM_BROKER_URL")
    if url:
        return url.rstrip("/")
    bind = os.environ.get("BROKER_BIND", "127.0.0.1:8910")
    host, _, port = bind.rpartition(":")
    return f"http://127.0.0.1:{port or '8910'}"


def fetch_slack_raw(channel: str, since: str | None) -> dict:
    """GET /slack/raw?channel=&since= via the broker's own token (§9.6.2)."""
    token_path = os.path.expanduser("~/.observer-term-review/token")
    token = ""
    try:
        token = open(token_path).read().strip()
    except OSError:
        pass
    q = f"channel={urllib.parse.quote(channel)}"
    if since:
        q += f"&since={urllib.parse.quote(since)}"
    req = urllib.request.Request(f"{broker_base()}/slack/raw?{q}")
    req.add_header("Host", "127.0.0.1")
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def is_operator_msg(m: dict) -> bool:
    """Keep genuine operator messages only. Prefer the broker's mechanical
    is_operator/author_kind; fall back to the 🛰️-skip heuristic for older data."""
    if "is_operator" in m:
        return bool(m.get("is_operator")) and m.get("author_kind", "user") != "bot"
    text = (m.get("text") or "").lstrip()
    return not (text.startswith("🛰️") or text.startswith(":satellite:")) and not m.get("bot_id")


def messages_from(payload: dict) -> list:
    return payload.get("messages") or []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true", help="fetch GET /slack/raw instead of reading stdin")
    ap.add_argument("--channel")
    ap.add_argument("--since")
    args = ap.parse_args()

    if args.fetch:
        if not args.channel:
            print("slack-corpus-merge: --fetch needs --channel", file=sys.stderr)
            return 2
        try:
            payload = fetch_slack_raw(args.channel, args.since)
        except Exception as e:  # never fail the tick over the corpus
            print(f"slack-corpus-merge: fetch failed ({e}); corpus unchanged")
            return 0
    else:
        raw = sys.stdin.read().strip()
        if not raw:
            print("slack-corpus-merge: empty stdin; corpus unchanged")
            return 0
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as e:
            print(f"slack-corpus-merge: stdin is not the broker JSON ({e}); corpus unchanged")
            return 0

    parsed = []
    for m in messages_from(payload):
        text = (m.get("text") or "").strip()
        ts = str(m.get("ts") or "").strip()
        if not text or not ts or not is_operator_msg(m):
            continue
        parsed.append((ts, text))

    seen = {}
    if os.path.exists(CORPUS):
        for line in open(CORPUS, errors="ignore"):
            try:
                r = json.loads(line)
                seen[r["ts"]] = r["text"]
            except Exception:
                continue

    added = 0
    for ts, text in parsed:
        if ts not in seen:
            seen[ts] = text
            added += 1

    os.makedirs(os.path.dirname(CORPUS), exist_ok=True)

    def ts_key(x: str) -> float:
        try:
            return float(x)
        except ValueError:
            return 0.0

    with open(CORPUS, "w") as f:
        for ts in sorted(seen, key=ts_key):
            f.write(json.dumps({"ts": ts, "text": seen[ts]}) + "\n")

    print(f"slack-corpus-merge: +{added} new operator msg(s); corpus now {len(seen)} total -> {CORPUS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
