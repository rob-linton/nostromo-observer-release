#!/usr/bin/env python3
"""nostromo-harness-backlog.py — the queue of HARNESS defects, worked only when the operator chooses.

Harness v3 (operator rulings 2026-09-28): harness-quality findings (a gate bug, a rule gap, loop-file
wording, a cost-meter label, a watchdog quirk) no longer become blocking escalations and no longer
turn into same-day harness PRs. They are recorded HERE, deduplicated, and the operator works through
them with /harness-review when they decide to. Delivery findings (an outage, a stalled or idle lane
with open work, a false "done"/"green" on product work, a merge-sequencing breach, a paid /
irreversible / security issue) still go to escalations.jsonl, where the floor lists them with their
ages — advisory, never blocking.

File: <reports>/harness-backlog.jsonl (append-only; gitignored runtime). It holds HARNESS defects only:
program/delivery findings below an escalation go to <reports>/delivery-findings.jsonl (same rows, plus
`note` and `class`), which the XO reads with `list --delivery` and dispatches to the owning lane or closes
(operator ruling 2026-10-09: program findings do not belong in the harness backlog). Row types:
  {"row_type":"item", ts, id, severity, source, title, detail, evidence}   — a defect (first sighting)
  {"row_type":"seen", ts, id, source}                                       — a later re-sighting
  {"row_type":"close", ts, id, state, reason, by}                           — done | dropped | merged

Usage:
  add --id ID --severity critical|high|med|minor --source SRC --title T [--detail D] [--evidence E]
  close [--delivery] --id ID --state done|dropped|merged --reason R [--by operator|xo]
  list [--delivery] [--open] [--since ISO] [--json]     (--delivery: the delivery-findings file)
  import-panel FILE --run RUNID [--max-escalations 5] [--dry-run]
      File a returned adversary-panel result (the Workflow's output JSON) mechanically:
        confirmed + class delivery + severity critical/major    -> escalations.jsonl (advisory)
        UNVERIFIED (no verdict, or past the verify cap) + class
          delivery + severity critical/major                    -> escalations.jsonl, marked UNVERIFIED
        delivery minor (confirmed or unverified), delivery overflow
          past the cap, critic items without class harness      -> delivery-findings.jsonl (marked)
        harness (or no class): confirmed, unverified, minor,
          and critic items with class harness                   -> this backlog (marked)
      Delivery escalations share one cap (--max-escalations, confirmed first); the rest go to
      delivery-findings, marked "overflow". Each filed row's id is panel<run>:<k><n>; re-importing the same
      run files nothing twice (checked against both files), and an overflowed item is never promoted. A file that is not a panel result (no `lenses_run`) is refused (exit 2), never read as empty;
      failed lenses, a failed verifier or critic are printed so they reach the digest.
"""
import argparse
import datetime
import json
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
SEVERITIES = ("critical", "high", "med", "minor")
SEV_MAP = {"critical": "critical", "major": "high", "high": "high", "med": "med", "medium": "med",
           "minor": "minor", "low": "minor"}


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def backlog_path() -> pathlib.Path:
    return reports_dir() / "harness-backlog.jsonl"


def delivery_path() -> pathlib.Path:
    return reports_dir() / "delivery-findings.jsonl"


def now() -> str:
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def read_rows(path: pathlib.Path) -> list:
    rows = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                rows.append(r)
    except FileNotFoundError:
        pass
    return rows


def append(path: pathlib.Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")


def state(path: pathlib.Path = None) -> dict:
    """id -> aggregated item {id, severity, source, title, detail, first_ts, last_seen, sightings, state, closed_*}."""
    items = {}
    for r in read_rows(path or backlog_path()):
        i = str(r.get("id") or "").strip()
        if not i:
            continue
        t = r.get("row_type")
        if t == "item":
            it = items.setdefault(i, {"id": i, "sightings": 0, "state": "open"})
            if "first_ts" not in it:
                it.update({k: r.get(k) for k in ("severity", "source", "title", "detail", "evidence")})
                it.update({k: r[k] for k in ("note", "class") if k in r})
                it["first_ts"] = r.get("ts")
            it["sightings"] += 1
            it["last_seen"] = r.get("ts")
            if it["state"] != "open" and r.get("reopen"):
                it["state"] = "open"
        elif t == "seen" and i in items:
            items[i]["sightings"] += 1
            items[i]["last_seen"] = r.get("ts")
        elif t == "close" and i in items:
            items[i].update({"state": r.get("state") or "done", "closed_ts": r.get("ts"),
                             "closed_reason": r.get("reason"), "closed_by": r.get("by")})
    return items


def cmd_add(a) -> int:
    sev = SEV_MAP.get(a.severity.lower())
    if sev not in SEVERITIES:
        print(f"REFUSED: --severity must be one of {', '.join(SEVERITIES)}", file=sys.stderr)
        return 2
    if not a.id.strip() or not a.title.strip():
        print("REFUSED: --id and --title are required", file=sys.stderr)
        return 2
    items = state()
    if a.id in items and items[a.id]["state"] == "open":
        append(backlog_path(), {"row_type": "seen", "ts": now(), "id": a.id, "source": a.source})
        print(f"seen again: {a.id} (open, {items[a.id]['sightings'] + 1} sightings)")
        return 0
    append(backlog_path(), {"row_type": "item", "ts": now(), "id": a.id, "severity": sev, "source": a.source,
                            "title": a.title.strip()[:300], "detail": (a.detail or "").strip()[:2000],
                            "evidence": (a.evidence or "").strip()[:500],
                            **({"reopen": True} if a.id in items else {})})
    print(f"added: {a.id} [{sev}] {a.title.strip()[:120]}")
    return 0


def cmd_close(a) -> int:
    path = delivery_path() if a.delivery else backlog_path()
    if a.id not in state(path):
        print(f"REFUSED: no {'delivery finding' if a.delivery else 'backlog item'} {a.id!r}", file=sys.stderr)
        return 2
    if len(a.reason.strip()) < 10:
        print("REFUSED: --reason must say why (>= 10 chars)", file=sys.stderr)
        return 2
    append(path, {"row_type": "close", "ts": now(), "id": a.id, "state": a.state,
                            "reason": a.reason.strip()[:500], "by": a.by})
    print(f"closed: {a.id} -> {a.state}")
    return 0


def _ts(v):
    try:
        t = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def cmd_list(a) -> int:
    path = delivery_path() if a.delivery else backlog_path()
    allitems = state(path)
    items = sorted(allitems.values(), key=lambda x: (SEVERITIES.index(x.get("severity") or "minor")
                                                   if (x.get("severity") or "minor") in SEVERITIES else 9,
                                                   x.get("first_ts") or ""))
    if a.open:
        items = [x for x in items if x["state"] == "open"]
    if a.since:
        cut = _ts(a.since)
        if cut is None:
            print(f"REFUSED: --since {a.since!r} is not an ISO timestamp", file=sys.stderr)
            return 2
        items = [x for x in items if (_ts(x.get("first_ts")) or cut) >= cut]
    if a.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    n_open = sum(1 for x in allitems.values() if x["state"] == "open")
    print(f"{'delivery findings' if a.delivery else 'harness backlog'}: {n_open} open ({len(allitems)} total)"
          f"{f', {len(items)} shown' if a.since else ''} — {path}")
    for x in items:
        print(f"  [{x['state']:7s}] {x.get('severity') or '?':8s} {x['id']}: {(x.get('title') or '')[:110]}"
              f" (x{x['sightings']}, first {str(x.get('first_ts'))[:16]}, src {x.get('source')})")
    return 0


def _slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:n] or "finding"


def _unwrap_panel(doc):
    """The panel result may arrive bare, as a Workflow task-output wrapper {"result": {...}}, or with the
    result (or the whole file) as a JSON string. Unwrap up to a few levels; return None if no dict remains."""
    for _ in range(4):
        if isinstance(doc, str):
            try:
                doc = json.loads(doc)
            except ValueError:
                return None
            continue
        if isinstance(doc, dict) and "lenses_run" not in doc and "result" in doc:
            doc = doc["result"]
            continue
        break
    return doc if isinstance(doc, dict) else None


def cmd_import_panel(a) -> int:
    try:
        raw = json.loads(pathlib.Path(a.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"REFUSED: cannot read panel result {a.file}: {exc}", file=sys.stderr)
        return 2
    doc = _unwrap_panel(raw)
    if doc is None or not isinstance(doc.get("lenses_run"), list):
        print(f"REFUSED: {a.file} is not an adversary-panel result (no `lenses_run`); nothing filed. "
              "A result that could not be read is never an empty one: find the Workflow's real output.",
              file=sys.stderr)
        return 2
    run = re.sub(r"[^A-Za-z0-9]", "", a.run)[:8] or "run"
    esc_path = reports_dir() / "escalations.jsonl"
    existing_esc = {str(r.get("id")) for r in read_rows(esc_path) if r.get("id")}
    existing_bl = set(state()) | set(state(delivery_path()))   # either file: never file an id twice
    filed_esc, filed_bl, filed_dl, skipped = [], [], [], 0

    def to_backlog(i, f, note, sev=None, delivery=False):
        """delivery=True -> delivery-findings.jsonl (the XO dispatches it); else the harness backlog."""
        nonlocal skipped
        if i in existing_bl:
            skipped += 1
            return
        row = {"row_type": "item", "ts": now(), "id": i,
               "severity": SEV_MAP.get(str(sev or f.get("severity") or "minor").lower(), "minor"),
               "source": f"panel:{run}", "title": str(f.get("claim") or f.get("title") or "")[:300],
               "detail": (f"[{note}] lens={f.get('lens')} consequence: {f.get('consequence') or ''}")[:2000],
               "evidence": str(f.get("citation") or "")[:500]}
        if delivery:
            row.update({"note": note, "class": str(f.get("class") or "delivery").lower()})
        (filed_dl if delivery else filed_bl).append(row)

    n = 0

    def file_finding(i, f, verified: bool, why_unverified: str = ""):
        """Delivery critical/major -> an escalation (shared cap); other delivery -> delivery-findings;
        harness -> the backlog."""
        nonlocal n, skipped
        cls = str(f.get("class") or (f.get("verdict") or {}).get("class") or "harness").lower()
        sev = str(f.get("severity") or "major").lower()
        tag = "" if verified else "UNVERIFIED "
        if cls == "delivery" and sev in ("critical", "major"):
            if i in existing_esc:
                n += 1          # an escalation this run already filed still counts toward the cap
                skipped += 1
                return
            if i in existing_bl:
                skipped += 1    # it overflowed on an earlier import: never promote it later
                return
            if n >= a.max_escalations:
                to_backlog(i, f, f"{tag}delivery overflow beyond the per-run escalation cap", delivery=True)
                return
            n += 1
            corr = (f.get("verdict") or {}).get("corrected_claim") if verified else None
            filed_esc.append({"ts": now(), "id": i, "label": "panel", "class": "delivery",
                              "severity": SEV_MAP.get(sev, "high"),
                              "reason": "panel_finding" if verified else "panel_finding_unverified",
                              "verified": verified,
                              "screen_excerpt": ((f"UNVERIFIED ({why_unverified or 'not checked'}): " if not verified else "")
                                                 + str(corr or f.get("claim") or "")
                                                 + f" — cite: {f.get('citation') or ''}"
                                                 + f" — consequence: {f.get('consequence') or ''}")[:500]})
        elif verified:
            to_backlog(i, f, "confirmed harness finding" if cls != "delivery" else "confirmed delivery finding (minor)",
                       delivery=cls == "delivery")
        else:
            to_backlog(i, f, f"UNVERIFIED {cls} finding ({why_unverified or 'not checked'})", delivery=cls == "delivery")

    # Confirmed first so they take the escalation cap before unverified ones.
    for k, f in enumerate(doc.get("confirmed") or []):
        file_finding(f"panel{run}:C{k}", f, True)
    for k, f in enumerate(doc.get("unverified") or []):
        file_finding(f"panel{run}:V{k}", f, False, str(f.get("why_unverified") or "no verdict"))
    for k, f in enumerate(doc.get("unverified_overflow") or []):
        file_finding(f"panel{run}:U{k}", f, False, "past the verify cap")
    for k, f in enumerate(doc.get("critic") or []):
        to_backlog(f"panel{run}:K{k}", f, "completeness critic (advisory, unverified)",
                   delivery=str(f.get("class") or "").lower() != "harness")
    for k, f in enumerate(doc.get("minor") or []):
        mcls = str(f.get("class") or "harness").lower()
        to_backlog(f"panel{run}:M{k}", f, f"minor {mcls} (unverified)", delivery=mcls == "delivery")

    if not a.dry_run:
        for r in filed_esc:
            append(esc_path, r)
        for r in filed_dl:
            append(delivery_path(), r)
        for r in filed_bl:
            append(backlog_path(), r)
    verb = "would file" if a.dry_run else "filed"
    n_unv = sum(1 for r in filed_esc if r.get("verified") is False)
    print(f"panel {run}: {verb} {len(filed_esc)} delivery escalation(s) (advisory; {n_unv} UNVERIFIED), "
          f"{len(filed_dl)} delivery finding(s) (for the XO to dispatch) and "
          f"{len(filed_bl)} harness backlog item(s); {skipped} already filed")
    failed = [str(x) for x in (doc.get("failed_lenses") or [])]
    if failed:
        print(f"  FAILED lenses (scanned nothing; this run is NOT clean): {', '.join(failed)}")
    if doc.get("verifier_failed"):
        print("  the VERIFIER failed: every major finding is UNVERIFIED")
    if doc.get("critic_failed"):
        print("  the completeness critic failed")
    if doc.get("clean") is True:
        print("  clean result: " + "; ".join(f"{c.get('lens')}: {c.get('clean_because') or '(no reason given)'}"
                                              for c in (doc.get("coverage") or []) if isinstance(c, dict)))
    for r in filed_esc:
        print(f"  ESCALATION {r['id']} [{r['severity']}] {r['screen_excerpt'][:140]}")
    for r in filed_dl:
        print(f"  delivery   {r['id']} [{r['severity']}] {r['title'][:140]}")
    for r in filed_bl:
        print(f"  backlog    {r['id']} [{r['severity']}] {r['title'][:140]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("--id", required=True)
    p.add_argument("--severity", required=True)
    p.add_argument("--source", default="xo")
    p.add_argument("--title", required=True)
    p.add_argument("--detail", default="")
    p.add_argument("--evidence", default="")
    p = sub.add_parser("close")
    p.add_argument("--delivery", action="store_true")
    p.add_argument("--id", required=True)
    p.add_argument("--state", choices=("done", "dropped", "merged"), required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--by", default="operator")
    p = sub.add_parser("list")
    p.add_argument("--delivery", action="store_true")
    p.add_argument("--open", action="store_true")
    p.add_argument("--since", default="")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("import-panel")
    p.add_argument("file")
    p.add_argument("--run", required=True)
    p.add_argument("--max-escalations", type=int, default=5)
    p.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    return {"add": cmd_add, "close": cmd_close, "list": cmd_list, "import-panel": cmd_import_panel}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
