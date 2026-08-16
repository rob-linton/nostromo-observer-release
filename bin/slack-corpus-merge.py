#!/usr/bin/env python3
"""Merge operator #-ask messages into a durable local corpus for the intent-check.

FIX A (intent-drift 2026-08-16): the super-tick intent-check read ONLY the terminal
session JSONL, so operator directives typed into Slack #-ask were invisible and a >24h
"demo on Windows" drift went uncaught. This makes the Slack directive corpus durable and
LOCAL, so the intent extractor can read it like any other file.

Usage:
  <slack_read_channel `messages` text> | bin/slack-corpus-merge.py
It parses the Slack MCP `messages` block from stdin, keeps ONLY operator-authored
messages (drops NOSTROMO's own 🛰️-lead posts — the same self-post marker the poll uses),
and merges {ts,text} into reports/orchestrator/slack-ask-corpus.jsonl (dedup by ts).
Prints how many new operator messages were added.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import sys, os, re, json

CORPUS = os.path.join(os.path.dirname(__file__), "..", "reports", "orchestrator", "slack-ask-corpus.jsonl")
CORPUS = os.path.abspath(CORPUS)

raw = sys.stdin.read()

# Split on the message header. Header carries the author line; body follows "Message TS: <ts>".
blocks = re.split(r"=== Message from ", raw)
parsed = []
for b in blocks:
    m = re.search(r"Message TS:\s*([0-9.]+)\s*\n(.*)", b, re.S)
    if not m:
        continue
    ts = m.group(1).strip()
    text = m.group(2)
    # strip the app-sent trailer and the next-message spillover (defensive; split already handles it)
    text = re.split(r"\n\*Sent using\*", text)[0]
    text = text.strip()
    if not text:
        continue
    # DROP NOSTROMO's own posts — they lead with the 🛰️ marker (satellite emoji or its :satellite: name)
    if text.startswith("🛰️") or text.startswith(":satellite:"):
        continue
    parsed.append((ts, text))

# load existing corpus (dedup by ts)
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

# rewrite sorted by ts (numeric)
os.makedirs(os.path.dirname(CORPUS), exist_ok=True)
with open(CORPUS, "w") as f:
    for ts in sorted(seen, key=lambda x: float(x)):
        f.write(json.dumps({"ts": ts, "text": seen[ts]}) + "\n")

print(f"slack-corpus-merge: +{added} new operator msg(s); corpus now {len(seen)} total -> {CORPUS}")
