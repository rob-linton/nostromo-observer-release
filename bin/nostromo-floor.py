#!/usr/bin/env python3
"""nostromo-floor.py — run the /tick deterministic FLOOR and compute CLOSE-OR-BLOCK from EXIT CODES.

Why this exists (adversary panel wf_2095d21d-bd5, finding C2, 2026-09-23 — operator chose
"fix the critical one now" in /blockers): CLOSE-OR-BLOCK — the forcing function harness v2 is
built around — was enforced only by PROSE. Nothing read the gates' exit codes; the tick model
ran each gate, read its text, and narrated a verdict. On the tick that prompted the finding,
escalation-aging and close-without-fix both exited 2 with "treat as a FAILURE" in their own
verdicts, and the operator surface said "CLOSE-OR-BLOCK: not blocked" / "everything passes".
A forcing function whose verdict is typed by the party it constrains is not a forcing function.

This is NOT a per-directive instrument and NOT the retired nostromo-instruments.sh ledger run:
it runs the SAME seven floor gates tick.md Step 0 already lists, and turns their exit codes into
the ONE verdict tick.md defines — mechanically, so the model reports it instead of composing it.

Rule (tick.md Step 0, CLOSE-OR-BLOCK):
  * escalation-aging, close-without-fix, claim-vs-rerun  — BLOCKING gates:
      rc 1            -> BLOCKED (a real finding)
      rc 2 DRIED-UP   -> VACUOUS (input present but empty) — NOT a block, but reported as VACUOUS,
                         never as "clean" (the panel's C2 was exactly that conflation)
      rc 2 WIRING / CANNOT-SEE -> GATE-ERROR -> BLOCKED (the gate could not read its input: blind)
      any other rc, a timeout, or a missing gate script -> GATE-ERROR -> BLOCKED (fail closed:
                         a crashed forcing function must never read as a quiet pass)
  * controller-clone-fresh, unmerged-work, deploy-current, category-vocabulary — INFO gates:
      reported with their code; never block (they are acted on by the tick, not forced).

Exit: 1 when BLOCKED, else 0. `--json` prints one JSON object (for harness-summary attention.floor).
`--gates-dir` points at a directory of gate scripts (tests); default: this script's directory.

Each gate's published `line` is its VERDICT line (`[I<n> <slug>] …`, what the shared instrument
lib prints), falling back to the first output line only when there is none. Publishing the first
line showed claim-vs-rerun's `suppressed […]` diagnostic in place of "13 green claims … 13 lack
an independent re-run" (adversary panel wf_c9afd330-240 C2).

HISTORY (panel wf_c9afd330-240 K4): every run APPENDS one row — ts, close_or_block, blocking,
per-gate rc + verdict, and the observer repo's HEAD short SHA — to
<instruments>/floor-history.jsonl (lib.instruments_dir(), so NOSTROMO_INSTRUMENTS_DIR /
NOSTROMO_REPORTS_DIR redirect it). Without it the only record of what the forcing function said
at time T was the XO's prose. A history write failure is reported but never changes the verdict.
Otherwise read-only: runs gates, mutates nothing else.

NEW ESCALATIONS (operator ruling OD-35, 2026-09-28 /blockers): every run also lists the escalation
rows filed since the PREVIOUS floor run (the last floor-history row's ts), and names each new
CRITICAL on its own line so the XO raises it with the operator directly. This is a listing, not a
gate: it never changes CLOSE-OR-BLOCK or the exit code.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import datetime
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

BLOCKING = ("escalation-aging", "close-without-fix", "claim-vs-rerun")
INFO = ("controller-clone-fresh", "unmerged-work", "deploy-current", "category-vocabulary")
ORDER = ("controller-clone-fresh", "unmerged-work", "claim-vs-rerun", "deploy-current",
         "category-vocabulary", "escalation-aging", "close-without-fix")
TIMEOUT_S = 120
# claim-vs-rerun pages the GitHub REST API (up to 30 pages) and checks CI per expired claim, so
# with ~157 claims in its 7-day look-back it takes ~126-133 s and the flat 120 s limit turned
# every floor run from 2026-09-28 01:50 into a GATE-ERROR that hid its real verdict (panele53e:C0).
# close-without-fix resolves every fix-claiming close against gh PR/commit data and now runs past
# 120 s (measured 2026-09-28: a standalone run took over 120 s), so the floor at 15:00 and 15:32 read
# it as GATE-ERROR instead of its real verdict (tick1530:i8-floor-timeout).
GATE_TIMEOUT_S = {"claim-vs-rerun": 420, "close-without-fix": 300}
VERDICT_LINE = re.compile(r"^\[I\d+ ")   # lib.emit's verdict prefix: "[I7 claim-vs-rerun] …"
REPO = pathlib.Path(__file__).resolve().parent.parent


def verdict_line(out: str) -> str:
    """The gate's verdict line, else its first line. Diagnostics printed BEFORE lib.emit's
    verdict (claim-vs-rerun's suppressed/orphan lines) must never stand in for the verdict."""
    lines = out.splitlines()
    for ln in lines:
        if VERDICT_LINE.match(ln):
            return ln
    return lines[0] if lines else "(no output)"


def append_history(record: dict) -> str:
    """Append one row to <instruments>/floor-history.jsonl. -> '' on success, else the error."""
    try:
        p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
        spec = importlib.util.spec_from_file_location("nostromo_instrument_lib", p)
        lib = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lib)
        path = lib.instruments_dir() / "floor-history.jsonl"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        return ""
    except Exception as exc:  # noqa: BLE001 — history is a record, never a verdict input
        return f"{type(exc).__name__}: {exc}"


def _lib():
    p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    spec = importlib.util.spec_from_file_location("nostromo_instrument_lib", p)
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    return lib


def _parse_ts(s):
    try:
        t = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.astimezone()
    except Exception:  # noqa: BLE001
        return None


def new_escalations() -> dict:
    """Escalation rows (an `id` or a `severity`, not a close row) filed after the previous floor run.

    -> {"since": ts|None, "rows": [{id, severity, ts, reason}], "error": str}. OD-35: a listing only.
    """
    out = {"since": None, "rows": [], "error": ""}
    try:
        lib = _lib()
        hist = lib.instruments_dir() / "floor-history.jsonl"
        prev = None
        if hist.exists():
            for line in reversed(hist.read_text(encoding="utf-8", errors="replace").splitlines()):
                try:
                    prev = _parse_ts(json.loads(line).get("ts"))
                except Exception:  # noqa: BLE001
                    continue
                if prev:
                    break
        out["since"] = prev.isoformat() if prev else None
        esc = lib.reports_dir() / "escalations.jsonl"
        if not esc.exists():
            return out
        for line in esc.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(r, dict) or r.get("closes") or r.get("state"):
                continue
            if not (r.get("id") or r.get("severity")):
                continue
            t = _parse_ts(r.get("ts"))
            if t is None or (prev is not None and t <= prev):
                continue
            text = r.get("screen_excerpt") or r.get("reason") or ""
            out["rows"].append({"id": r.get("id") or "(no id)", "severity": r.get("severity") or "?",
                                "ts": r.get("ts"), "reason": str(text)[:160]})
    except Exception as exc:  # noqa: BLE001 — a listing, never a verdict input
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def served_version() -> dict:
    """The version deploy-current measured this run (its JSON) and the one the previous floor run
    recorded. panele51c:K0/C0: production moved to a new release and nothing surfaced it, because
    the gate only compares against a pinned expectation; a CHANGE of the served version is printed
    on its own line so the XO sees it the run it happens. Never changes the verdict."""
    out = {"served": None, "previous": None, "changed": False}
    try:
        lib = _lib()
        j = lib.instruments_dir() / "deploy-current.json"
        if j.exists():
            out["served"] = (json.loads(j.read_text(encoding="utf-8")) or {}).get("served")
        hist = lib.instruments_dir() / "floor-history.jsonl"
        if hist.exists():
            for line in reversed(hist.read_text(encoding="utf-8", errors="replace").splitlines()):
                try:
                    v = json.loads(line).get("served_version")
                except Exception:  # noqa: BLE001
                    continue
                if v:
                    out["previous"] = v
                    break
        out["changed"] = bool(out["served"] and out["previous"] and out["served"] != out["previous"])
    except Exception:  # noqa: BLE001 — a record, never a verdict input
        pass
    return out


def observer_head() -> str:
    try:
        p = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=10)
        return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


RULED_LINE = re.compile(r"(?m)^\s*RULED(?:-REFUTED)?\s")
RULED_REFUTED_LINE = re.compile(r"(?m)^\s*RULED-REFUTED\s")


def run_gate(gates_dir: pathlib.Path, slug: str) -> dict:
    script = gates_dir / f"nostromo-instrument-{slug}.py"
    if not script.is_file():
        return {"rc": None, "line": f"gate script missing: {script}"}
    limit = GATE_TIMEOUT_S.get(slug, TIMEOUT_S)
    try:
        p = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                           timeout=limit)
    except subprocess.TimeoutExpired:
        return {"rc": None, "line": f"gate timed out after {limit}s"}
    except Exception as exc:  # noqa: BLE001 — any launch failure is a gate error, never a pass
        return {"rc": None, "line": f"gate failed to launch: {type(exc).__name__}: {exc}"}
    out = (p.stdout or "").strip() or (p.stderr or "").strip()
    full = verdict_line(out)
    # "full" is kept for counting only: the 300-char "line" used to cut claim-vs-rerun's
    # "N REFUTED" off, so the operator line showed waivers and hid measured-false claims
    # (panele159:C5).
    # OD-70/OD-71 (review of observer PR #969): claims cleared by an OPERATOR RULING are counted from the gate's own
    # `RULED` / `RULED-REFUTED` lines on stdout, never from its verdict detail, which the gate clips at 200 characters
    # and so could drop the count. A `RULING-REJECTED` line does not start with RULED and is not counted.
    return {"rc": p.returncode, "line": full[:300], "full": full,
            "ruled": len(RULED_LINE.findall(p.stdout or "")),
            "ruled_refuted": len(RULED_REFUTED_LINE.findall(p.stdout or ""))}


def verdict_for(slug: str, rc, line: str = "") -> str:
    if rc == 0:
        return "PASS"
    if rc == 1:
        return "FAIL"
    if rc == 2:
        # The shared instrument lib splits vacuity in two (nostromo-instrument-lib.py):
        # DRIED-UP = the input is present and simply empty (a quiet ledger — legitimately not a
        # block); WIRING / CANNOT-SEE = the gate could not READ its input at all. A BLOCKING gate
        # that cannot see its subject is a blind forcing function, so that half fails closed.
        #
        # A BLOCKING gate is VACUOUS only when its verdict line says so POSITIVELY, with the
        # DRIED-UP marker. Any other exit-2 line fails closed: the gates' last-resort crash
        # handlers print a bare "VACUOUS checked=0 … instrument failed to report" and exit 2,
        # so reading an unmarked VACUOUS as a quiet pass let a crashed forcing function (a full
        # disk, a quota, an unwritable verdict dir) read CLEAR (adversary panel wf_8b4b380d-fc0 C0).
        if slug in BLOCKING and "VACUOUS(DRIED-UP)" not in line:
            return "GATE-ERROR"
        return "VACUOUS"
    return "GATE-ERROR"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    ap.add_argument("--gates-dir", default=str(pathlib.Path(__file__).resolve().parent))
    args = ap.parse_args()
    gates_dir = pathlib.Path(args.gates_dir)

    gates, blocking = {}, []
    ruled = ruled_refuted = 0
    for slug in ORDER:
        r = run_gate(gates_dir, slug)
        v = verdict_for(slug, r["rc"], r["line"])
        gates[slug] = {"rc": r["rc"], "verdict": v, "blocking_gate": slug in BLOCKING,
                       "line": r["line"], "_full": r.get("full") or r["line"]}
        if slug == "claim-vs-rerun":
            ruled, ruled_refuted = r.get("ruled", 0), r.get("ruled_refuted", 0)
        if slug in BLOCKING and v in ("FAIL", "GATE-ERROR"):
            blocking.append(f"{slug}:{v}")

    state = "BLOCKED" if blocking else "CLEAR"
    # panelfbc0:U0: a claim-vs-rerun PASS can rest on XO waivers (never a re-run). Say how many,
    # in the verdict itself, so a PASS is never read as "every claim was re-run".
    _i7 = gates.get("claim-vs-rerun", {}).get("_full") or ""
    _wm = re.search(r"(\d+) WAIVED", _i7)
    waived = int(_wm.group(1)) if _wm else 0
    # panele159:C5: merged green claims measured FALSE are reported beside the waivers, never
    # dropped. They do not change the verdict (claim-vs-rerun's exit code does), only what the
    # operator line says.
    _rm = re.search(r"(\d+) REFUTED", _i7)
    refuted = int(_rm.group(1)) if _rm else 0
    for g in gates.values():
        g.pop("_full", None)
    fresh = new_escalations()   # read BEFORE this run's history row moves the "previous run" mark
    sv = served_version()
    crit = [r for r in fresh["rows"] if str(r["severity"]).lower() == "critical"]
    now = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
    hist_err = append_history({
        "ts": now, "close_or_block": state, "blocking": blocking,
        "gates": {s: {"rc": g["rc"], "verdict": g["verdict"]} for s, g in gates.items()},
        "observer_head": observer_head(), "claims_waived": waived, "claims_refuted": refuted,
        "claims_ruled": ruled, "claims_ruled_refuted": ruled_refuted,
        "new_escalations": len(fresh["rows"]), "new_critical": [r["id"] for r in crit],
        "served_version": sv["served"],
    })
    if hist_err:
        sys.stderr.write(f"WARN: floor-history.jsonl NOT appended ({hist_err})\n")
    if args.json:
        doc = {"ts": now, "close_or_block": state, "blocking": blocking, "gates": gates,
               "claims_waived": waived, "claims_refuted": refuted, "claims_ruled": ruled,
               "claims_ruled_refuted": ruled_refuted, "new_escalations": fresh,
               "served_version": sv}
        if hist_err:
            doc["history_error"] = hist_err[:200]
        print(json.dumps(doc, separators=(",", ":")))
    else:
        for slug in ORDER:
            g = gates[slug]
            tag = "BLOCKING" if g["blocking_gate"] else "info"
            print(f"{slug:24s} rc={g['rc']!s:4s} {g['verdict']:10s} [{tag}] {g['line'][:150]}")
        print(f"CLOSE-OR-BLOCK: {state}" + (f" ({', '.join(blocking)})" if blocking else "")
              + (f"; claim-vs-rerun: {waived} claim(s) WAIVED by the XO, not re-run" if waived else "")
              + (f"; {refuted} merged green claim(s) measured FALSE (REFUTED)" if refuted else "")
              + (f"; claim-vs-rerun: {ruled} claim(s) cleared by an operator RULING, not re-run"
                 + (f" ({ruled_refuted} over a claim a measured re-run REFUTED)" if ruled_refuted else "")
                 if ruled else ""))
        since = fresh["since"] or "the first run"
        if fresh["error"]:
            print(f"NEW ESCALATIONS: UNREAD ({fresh['error'][:150]})")
        else:
            print(f"NEW ESCALATIONS since {since}: {len(fresh['rows'])} (critical {len(crit)})"
                  + (": " + ", ".join(r["id"] for r in fresh["rows"][:30]) if fresh["rows"] else ""))
        for r in crit:
            print(f"NEW CRITICAL, raise with the operator: {r['id']}: {r['reason']}")
        if sv["served"]:
            print(f"SERVED VERSION: {sv['served']}"
                  + (f" (CHANGED from {sv['previous']}: production moved, raise with the operator)" if sv["changed"] else ""))
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
