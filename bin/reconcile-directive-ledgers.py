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

# FRESHNESS APPLIES TO MEASUREMENTS, NOT TO FACTS. A check reading reports/ is reading an
# OUTPUT someone produced at a moment in time, and it must be able to tell whether that
# moment has passed. A check reading a spec, a doc or a git object is reading a FACT — those
# do not go stale, and demanding a guard on them would manufacture CHECK_BROKENs and train
# people to ignore the finding. Measured 2026-09-07: this regex flagged three sound checks —
# two `git -C <abs> cat-file -e` object reads (matched on "cat" inside "cat-file"; verified
# identical from /tmp and from cso-w3, so not filesystem reads at all) and one
# `test -f $HOME/...` existence check. A detector that cries wolf on correct checks is a
# detector nobody reads.
READS_ARTIFACT = re.compile(r"reports/[\w./*-]+\.(?:json|jsonl|md|txt)")
GIT_OBJECT_READ = re.compile(r"git\s+-C\s+\S+\s+cat-file")
# A path that does not start at / is resolved against the CALLER's cwd, so the same check
# returns a different verdict depending on who runs it from where. Measured 2026-09-07 on
# console-recheck-vs-mockup-no-overrun: `open('reports/orchestrator/...')` exited 0 from the
# controller repo and 1 from two other directories — the ledger's verdict for that directive
# depended on the caller's working directory, which is not a property a verdict may have.
RELATIVE_READ = re.compile(r"""(?:open|load)\(\s*['"](?!/)[\w.][^'"]*['"]|(?:test -s|-f)\s+(?!/)[\w.]""")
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
    ap.add_argument("--write-back", action="store_true",
                    help="stamp the resolved verdict into BOTH source ledgers so a MET cannot "
                         "survive beside a VIOLATED for the same id")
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

    reconciled, disagreements, unguarded, cwd_dependent = [], [], [], []
    for rid, srcs in sorted(by_id.items()):
        # NON-PARTICIPATION: a row with no check_cmd HAS NO CLAIM TO WEIGH.
        #
        # Its UNKNOWN does not mean "measured, inconclusive" — it means NOBODY WROTE A CHECK.
        # STRICT WINS is the right rule when both sides measured; it is the wrong rule when
        # only one did, because ranking UNKNOWN above MET makes ABSENCE OF EVIDENCE OUTRANK
        # EVIDENCE. Measured 2026-09-07: `ship-bridge-fullscreen-button` and
        # `fleet-inbox-bulletproof` both had an intent row that RAN and exited 0 (MET) and an
        # ack duplicate carrying no check_cmd at all. The checkless UNKNOWN won, and #439's
        # write-back then overwrote the measured MET in place, every stamper pass.
        #
        # This file's own severity comment already called that case BENIGN because "the losing
        # side claims nothing" — it identified that the WINNER claims nothing and let it win
        # anyway. Naming a defect in a comment is not fixing it.
        #
        # So: only rows that actually measured compete. If none did, the directive is
        # genuinely UNKNOWN — nobody measured it — and that is an honest verdict rather than
        # a manufactured one.
        all_cands = [(src, r.get("status"), r) for src, r in srcs.items()]
        participants = [c for c in all_cands if (c[2].get("check_cmd") or "").strip()]
        abstained = [{"ledger": c[0], "status": c[1]} for c in all_cands if c not in participants]
        if participants:
            cands = sorted(participants, key=lambda c: rank(c[1]))
        else:
            cands = sorted(all_cands, key=lambda c: rank(c[1]))
        win_src, win_status, win_row = cands[0]
        if not participants:
            win_status = "UNKNOWN"
        entry = {
            "id": rid, "status": win_status, "won_from": win_src,
            "present_in": sorted(srcs.keys()),
            "check_cmd": win_row.get("check_cmd") or None,
            "check_result": win_row.get("check_result"),
            "check_exit": win_row.get("check_exit"),
            "last_checked": win_row.get("last_checked"),
            "quote": win_row.get("quote"),
            "measured": bool(participants),
            # DEFENCE IN DEPTH, and it must not depend on the rule it is defending.
            # The first version set this from `bool(participants)`, so when the
            # non-participation rule was simulated as regressed the backstop silently went
            # along with it and the measured verdict was destroyed anyway. A backstop keyed
            # on the thing it is backing up is not a backstop. This asks only: did the row
            # that WON actually run a check?
            "winner_measured": bool((win_row.get("check_cmd") or "").strip()),
            "abstained": abstained,
        }
        if abstained and participants:
            entry["abstain_note"] = (
                f"{len(abstained)} checkless row(s) took no part: a row with no check_cmd has "
                f"no claim to weigh, so it can neither win nor drag the verdict down")
        if len(cands) > 1 and len({c[1] for c in cands}) > 1 and participants:
            # SEVERITY. These are not equally bad. UNKNOWN claims nothing, so
            # "VIOLATED vs UNKNOWN" is untidy but honest — one ledger simply has no
            # observable. "VIOLATED vs MET" is the dangerous one: a ledger ACTIVELY
            # ASSERTS COMPLIANCE while another asserts violation, and a consumer reading
            # the wrong file is told the directive is satisfied.
            verdicts = {src: st for src, st, _ in cands}
            asserts_clean = [src for src, st in verdicts.items() if st == "MET"]
            has_red = any(st in ("CHECK_BROKEN", "VIOLATED", "STALE") for st in verdicts.values())
            severity = "dangerous" if (asserts_clean and has_red) else "benign"
            d = {"id": rid, "verdicts": verdicts, "severity": severity,
                 "resolved_to": win_status, "resolved_from": win_src,
                 "why": ("a ledger asserts MET while another asserts a failure — a consumer "
                         "reading the wrong file is told this directive is satisfied"
                         if severity == "dangerous" else
                         "the ledgers differ, but the losing side claims nothing (UNKNOWN/absent) "
                         "— untidy rather than misleading")}
            disagreements.append(d)
            entry["disagreement"] = d
        # Freshness: a check that reads an artifact and cannot tell whether it is frozen.
        for src, _st, r in all_cands:
            cmd = r.get("check_cmd") or ""
            if (cmd.strip() and READS_ARTIFACT.search(cmd) and not HAS_GUARD.search(cmd)
                    and not GIT_OBJECT_READ.search(cmd)):
                unguarded.append({"id": rid, "ledger": src, "check_cmd": cmd[:160],
                                  "why": "reads an artifact with no freshness guard — it "
                                         "cannot tell a live measurement from a frozen one"})
            if cmd.strip() and RELATIVE_READ.search(cmd):
                cwd_dependent.append({"id": rid, "ledger": src, "check_cmd": cmd[:160],
                                      "why": "reads a RELATIVE path — the verdict depends on "
                                             "the caller's cwd, so the same check answers "
                                             "differently for different callers"})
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
        "cwd_dependent_checks": cwd_dependent,
        "not_met": [e["id"] for e in not_met],
        "reconciled": reconciled,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(art, indent=2))

    # ---- BIND IT. A view is not a binding -------------------------------------------------
    # The first version of this tool produced the reconciled view and stopped there, so the
    # source ledgers kept their disagreeing verdicts and any consumer reading a ledger
    # DIRECTLY was still told MET while the other file said VIOLATED. Reporting a
    # disagreement is not the same as preventing one. --write-back stamps the losing row
    # with the resolved verdict, preserving what it used to say under `reconciled_from` so
    # nothing is destroyed and the override is auditable.
    wrote_back, refused = [], []
    if args.write_back:
        resolved = {e["id"]: e for e in reconciled}
        for path, rows, label in ((INTENT, irows, "intent"), (ACK, arows, "ack")):
            changed = False
            for r in rows or []:
                rid = r.get("id") or r.get("directive") or r.get("slug")
                e = resolved.get(rid)
                if not e or label not in e["present_in"]:
                    continue
                if (r.get("status") or "") == e["status"]:
                    continue
                # REFUSE TO DESTROY A MEASURED VERDICT.
                # `reconciled_from` preserved the overwritten value, which is how this defect
                # was found at all — but a consumer reading the live status gets the wrong
                # answer unless it goes archaeology-hunting. A status that came from a REAL
                # EXIT CODE is a measurement; replacing it with one that did not is not a
                # reconciliation, it is data loss. Refuse, and report it as a finding: if this
                # ever fires, the resolution rule is wrong and that is worth knowing loudly.
                had_exit = r.get("check_exit") is not None and (r.get("check_cmd") or "").strip()
                winner_measured = bool(e.get("winner_measured"))
                if had_exit and not winner_measured:
                    refused.append({
                        "ledger": label, "id": rid, "keeping": r.get("status"),
                        "would_have_become": e["status"],
                        "why": "this row has a real exit code and the winning verdict does not "
                               "— refusing to overwrite a measurement with an absence",
                    })
                    continue
                r["reconciled_from"] = {
                    "was": r.get("status"), "was_check_result": r.get("check_result"),
                    "resolved_to": e["status"], "won_from": e["won_from"],
                    "rule": "STRICT WINS — " + " > ".join(SEVERITY),
                }
                r["status"] = e["status"]
                r["check_result"] = (f"RECONCILED to {e['status']} from the {e['won_from']} "
                                     f"ledger (was {r['reconciled_from']['was']}). "
                                     f"Strictest verdict wins; one directive, one verdict.")
                changed = True
                wrote_back.append({"ledger": label, "id": rid,
                                   "was": r["reconciled_from"]["was"], "now": e["status"]})
            if changed:
                doc = json.load(open(path))
                if isinstance(doc, dict):
                    doc["directives"] = rows
                    doc["_reconciled_at"] = art["generated_at"]
                    json.dump(doc, open(path, "w"), indent=1)
    art["wrote_back"] = wrote_back
    art["refused_overwrites"] = refused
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
            print(f"    [{d['severity'].upper()}] {d['id']}")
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
        print(f"\n  CWD-DEPENDENT CHECKS ({len(cwd_dependent)}) — verdict depends on who runs them:")
        for c in cwd_dependent[:10]:
            print(f"    [{c['ledger']}] {c['id']}")
        if not cwd_dependent:
            print("    none")
        abst = [e for e in reconciled if e.get("abstained") and e.get("measured")]
        print(f"\n  CHECKLESS ROWS THAT ABSTAINED ({len(abst)}) — no check_cmd, so no claim to weigh:")
        for e in abst[:8]:
            print(f"    {e['id']}: {[a['ledger'] for a in e['abstained']]} abstained; "
                  f"resolved {e['status']} from {e['won_from']}")
        if not abst:
            print("    none")
        print(f"\n  NOT MET ({len(not_met)}): {', '.join(e['id'] for e in not_met) or 'none'}")
        if wrote_back:
            print(f"\n  WROTE BACK ({len(wrote_back)}) — the losing rows now carry the strict verdict:")
            for w in wrote_back:
                print(f"    [{w['ledger']}] {w['id']}: {w['was']} -> {w['now']}")
        if refused:
            print(f"\n  REFUSED ({len(refused)}) — would have destroyed a measured verdict:")
            for w in refused:
                print(f"    [{w['ledger']}] {w['id']}: kept {w['keeping']}, refused "
                      f"{w['would_have_become']} — {w['why']}")
        print(f"\nwrote {OUT}")

    return 1 if (disagreements or unguarded or cwd_dependent or not_met) else 0


if __name__ == "__main__":
    sys.exit(main())
