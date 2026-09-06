#!/usr/bin/env python3
"""ONE authoritative directive verdict set, reconciled from the two ledgers that exist.

THE JUDGEMENT THIS ENCODES: there should be ONE ledger, not two.

A directive's compliance is a single fact about the world. Two files computing it with
DIFFERENT `check_cmd`s means the verdict depends on which file the reader happens to open,
and that is not two perspectives — it is an inconsistency resolved by a coin flip. The system
already agrees: `check-intent-ledger.sh` stamps both in one pass and reports coverage as
"23/31 non-superseded directives (BOTH ledgers)". The split survives only in storage and in
consumers, and it is historical — the ack ledger began as a record that a directive had been
ACKNOWLEDGED (its own note records it once had zero check_cmd fields) and later grew
compliance checking bolted on beside the intent ledger's.

Measured on 2026-09-07, the split had produced exactly the failure it enables — 7 directives
in both files, 4 disagreeing, and in EVERY disagreement the weaker or absent check was the
one saying MET:

  console-recheck-vs-mockup-no-overrun  ack MET (frozen 19:39 artifact, no freshness guard)
                                        vs intent VIOLATED (live parity, 4 divergences)
  registration-screen-beautiful         ack MET (`assert r['ok'] is True`)
                                        vs intent CHECK_BROKEN ("ok=True but the verdict text
                                        still reads REJECTED") — and the intent check is the
                                        one written specifically to kill that defect, which
                                        survived intact in the other ledger
  fleet-inbox-bulletproof               ack has NO check_cmd vs intent CHECK_BROKEN (stale)
  instrument-everything                 ack has NO check_cmd vs intent VIOLATED (8 failing)

So rather than delete a live artifact other consumers read, this MERGES THEM IN BEHAVIOUR:
both files become INPUTS to one reconciled verdict set, and consumers read only the output.

THE RULES:
  * STRICT WINS. Severity order CHECK_BROKEN > VIOLATED > STALE > UNKNOWN > open > MET.
    A directive present in both takes the strictest verdict of the two, never the average and
    never the first one found. The correct direction is always toward the check that can fail.
  * A DISAGREEMENT IS ITSELF A FINDING. It is not resolved away silently: two checks for one
    directive returning different answers means at least one is wrong, and that is worth
    knowing independently of which won.
  * AN ARTIFACT-READING CHECK WITH NO FRESHNESS GUARD IS A FINDING. A check that reads a file
    and cannot tell whether it stopped moving reports its own memory. Use
    bin/ledger-artifact-fresh.py.
  * NON-VACUITY. If either input has no live rows, or the union is empty, this FAILS LOUDLY
    rather than reporting a clean reconciliation of nothing.

Exit: 0 reconciled with no findings · 1 findings (disagreement / unguarded / strict verdict
is not MET) · 2 VACUOUS (an input could not be read, or held nothing).
Read-only: it reads two JSON files and writes one. It runs no check_cmd and changes no state.
"""
import argparse
import collections
import json
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(os.environ.get("NOSTROMO_CONTROLLER_REPO")
                    or (pathlib.Path.home() / "src" / "nostromo-observer"))
ORCH = pathlib.Path(os.environ.get("NOSTROMO_ORCH_REPORTS") or (ROOT / "reports" / "orchestrator"))
INTENT = pathlib.Path(os.environ.get("LEDGER") or (ORCH / "operator-intent-ledger.json"))
ACK = pathlib.Path(os.environ.get("ACK") or (ORCH / "directive-ack-ledger.json"))
OUT = ORCH / "directive-ledger-reconciled.json"

# Strictest first. A verdict absent from this list sorts as UNKNOWN — an unrecognised status
# must never outrank a known-bad one.
SEVERITY = ["CHECK_BROKEN", "VIOLATED", "STALE", "UNKNOWN", "open", "MET"]
# Minimum live rows per input. Set below the measured counts (intent 7, ack 26) so ordinary
# churn does not trip it, but a reader that silently returns nothing does.
FLOOR_INTENT, FLOOR_ACK = 3, 10

READS_ARTIFACT = re.compile(r"json\.load|open\(|glob\.glob|\bcat\b|test -s|-f ")
HAS_GUARD = re.compile(r"ledger-artifact-fresh|getmtime|st_mtime|-newer|STALE|max-age")


def rank(status):
    s = (status or "UNKNOWN").strip()
    return SEVERITY.index(s) if s in SEVERITY else SEVERITY.index("UNKNOWN")


def live(rows):
    return [r for r in rows
            if (r.get("status") or "").lower() != "superseded" and not r.get("superseded_at")]


def load(path, label):
    try:
        d = json.load(open(path))
    except Exception as exc:  # noqa: BLE001
        return None, f"{label} unreadable at {path}: {type(exc).__name__}: {exc}"
    rows = d.get("directives") if isinstance(d, dict) else d
    if not isinstance(rows, list):
        return None, f"{label} at {path} has no directives[] list"
    return rows, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    vac = []
    irows, ierr = load(INTENT, "intent ledger")
    arows, aerr = load(ACK, "ack ledger")
    if ierr:
        vac.append(ierr)
    if aerr:
        vac.append(aerr)
    ilive = live(irows or [])
    alive = live(arows or [])
    if not ierr and len(ilive) < FLOOR_INTENT:
        vac.append(f"intent ledger has {len(ilive)} live rows, floor {FLOOR_INTENT} — the "
                   f"reader is broken, not the ledger")
    if not aerr and len(alive) < FLOOR_ACK:
        vac.append(f"ack ledger has {len(alive)} live rows, floor {FLOOR_ACK} — the reader is "
                   f"broken, not the ledger")
    if vac:
        print("VACUOUS — reconciled nothing, so this proves nothing:", file=sys.stderr)
        for v in vac:
            print(f"  {v}", file=sys.stderr)
        return 2

    by_id = collections.defaultdict(dict)
    for src, rows in (("intent", ilive), ("ack", alive)):
        for r in rows:
            rid = r.get("id") or r.get("directive") or r.get("slug")
            if rid:
                by_id[rid][src] = r

    reconciled, disagreements, unguarded = [], [], []
    for rid, srcs in sorted(by_id.items()):
        cands = [(src, r.get("status"), r) for src, r in srcs.items()]
        cands.sort(key=lambda c: rank(c[1]))
        win_src, win_status, win_row = cands[0]
        entry = {
            "id": rid, "status": win_status, "won_from": win_src,
            "present_in": sorted(srcs.keys()),
            "check_cmd": win_row.get("check_cmd") or None,
            "check_result": win_row.get("check_result"),
            "check_exit": win_row.get("check_exit"),
            "last_checked": win_row.get("last_checked"),
            "quote": win_row.get("quote"),
        }
        if len(cands) > 1 and len({c[1] for c in cands}) > 1:
            d = {"id": rid,
                 "verdicts": {src: st for src, st, _ in cands},
                 "resolved_to": win_status, "resolved_from": win_src,
                 "why": "two checks for one directive returned different answers — at least "
                        "one of them is wrong, independently of which is stricter"}
            disagreements.append(d)
            entry["disagreement"] = d
        # Freshness: a check that reads an artifact and cannot tell whether it is frozen.
        for src, _st, r in cands:
            cmd = r.get("check_cmd") or ""
            if cmd.strip() and READS_ARTIFACT.search(cmd) and not HAS_GUARD.search(cmd):
                unguarded.append({"id": rid, "ledger": src, "check_cmd": cmd[:160],
                                  "why": "reads an artifact with no freshness guard — it "
                                         "cannot tell a live measurement from a frozen one"})
        reconciled.append(entry)

    not_met = [e for e in reconciled if (e["status"] or "UNKNOWN") != "MET"]
    counts = collections.Counter(e["status"] or "UNKNOWN" for e in reconciled)
    art = {
        "schema": "directive-ledger-reconciled/1",
        "generated_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "inputs": {"intent": str(INTENT), "ack": str(ACK),
                   "intent_live_rows": len(ilive), "ack_live_rows": len(alive)},
        "rule": "STRICT WINS — " + " > ".join(SEVERITY),
        "directives": len(reconciled), "status_counts": dict(counts),
        "disagreements": disagreements, "unguarded_artifact_checks": unguarded,
        "not_met": [e["id"] for e in not_met],
        "reconciled": reconciled,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(art, indent=2))

    if args.json:
        print(json.dumps(art, indent=2))
    else:
        print(f"RECONCILED {len(reconciled)} directive(s) from 2 ledgers "
              f"(intent {len(ilive)} live, ack {len(alive)} live)")
        print(f"  rule: STRICT WINS — {' > '.join(SEVERITY)}")
        print(f"  statuses: {dict(counts)}")
        print(f"\n  DISAGREEMENTS ({len(disagreements)}) — one directive, two answers:")
        for d in disagreements or []:
            print(f"    {d['id']}")
            for src, st in d["verdicts"].items():
                print(f"        {src:<7} {st}")
            print(f"        -> resolved to {d['resolved_to']} (from {d['resolved_from']})")
        if not disagreements:
            print("    none")
        print(f"\n  UNGUARDED ARTIFACT CHECKS ({len(unguarded)}) — cannot tell frozen from live:")
        for u in unguarded[:10]:
            print(f"    [{u['ledger']}] {u['id']}")
        if not unguarded:
            print("    none")
        print(f"\n  NOT MET ({len(not_met)}): {', '.join(e['id'] for e in not_met) or 'none'}")
        print(f"\nwrote {OUT}")

    return 1 if (disagreements or unguarded or not_met) else 0


if __name__ == "__main__":
    sys.exit(main())
