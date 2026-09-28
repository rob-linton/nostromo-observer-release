#!/usr/bin/env python3
"""Self-test for bin/nostromo-harness-backlog.py (add / seen / close / list / import-panel).

Runs against a throwaway NOSTROMO_REPORTS_DIR. The import-panel arms prove the harness-v3 routing:
only CONFIRMED DELIVERY findings of severity critical/major become (advisory) escalations, capped per
run; everything else — harness findings, the critic, minors, the unverified overflow — lands in the
backlog; and re-importing the same run files nothing twice.
Run: python3 bin/nostromo-harness-backlog-selftest.py   (exit 0 = all pass)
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

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-harness-backlog.py")
FAILS = []
D = pathlib.Path(tempfile.mkdtemp(prefix="backlog-selftest-"))
ENV = dict(os.environ, NOSTROMO_REPORTS_DIR=str(D))


def run(*args):
    r = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=ENV)
    return r.returncode, r.stdout + r.stderr


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def rows(name):
    p = D / name
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


rc, out = run("add", "--id", "floor-slow", "--severity", "high", "--source", "tick", "--title", "floor takes 7 min")
check("add files a new item", rc == 0 and "added: floor-slow" in out)
rc, out = run("add", "--id", "floor-slow", "--severity", "high", "--source", "super-tick", "--title", "again")
check("a second add of an OPEN id is a sighting, not a duplicate item",
      rc == 0 and "seen again" in out and [r["row_type"] for r in rows("harness-backlog.jsonl")] == ["item", "seen"])
rc, out = run("add", "--id", "x", "--severity", "urgent", "--title", "t")
check("an unknown severity is refused", rc == 2)
rc, out = run("list", "--json")
it = json.loads(out)[0] if rc == 0 else {}
check("list aggregates sightings and keeps the first title", it.get("sightings") == 2 and it.get("title") == "floor takes 7 min")
rc, out = run("close", "--id", "floor-slow", "--state", "done", "--reason", "short")
check("a close with a too-short reason is refused", rc == 2)
rc, out = run("close", "--id", "floor-slow", "--state", "done", "--reason", "parallel gates landed in the harness batch")
rc2, out2 = run("list", "--open", "--json")
check("close marks it done; list --open omits it", rc == 0 and json.loads(out2) == [])
rc, out = run("add", "--id", "floor-slow", "--severity", "high", "--title", "slow again after a regression")
rc2, out2 = run("list", "--open", "--json")
check("re-adding a CLOSED id reopens it", rc == 0 and [x["id"] for x in json.loads(out2)] == ["floor-slow"])

panel = {
    "confirmed": [
        {"lens": "progress", "claim": "lane L3 idle 4 h with open work", "citation": "orch.jsonl:88",
         "consequence": "4 h lost", "severity": "critical", "class": "delivery", "verdict": {"holds": True}},
        {"lens": "evidence", "claim": "status says #8701 merged; it is open", "citation": "gh",
         "consequence": "operator misled", "severity": "major", "class": "delivery", "verdict": {"holds": True,
                                                                                                    "corrected_claim": "#8701 is still open"}},
        {"lens": "xo", "claim": "cost meter mislabels a row", "citation": "cost.jsonl", "consequence": "wrong figure",
         "severity": "major", "class": "harness", "verdict": {"holds": True}},
        {"lens": "omission", "claim": "a peer PR touched our seam", "citation": "gh", "consequence": "merge conflict",
         "severity": "major", "verdict": {"holds": True}},
        {"lens": "progress", "claim": "third delivery finding", "citation": "c", "consequence": "c",
         "severity": "major", "class": "delivery", "verdict": {"holds": True}},
    ],
    "critic": [{"claim": "no lens measured tick duration", "citation": "-", "consequence": "blind", "severity": "major"}],
    "minor": [{"claim": "typo in digest", "citation": "d", "consequence": "none", "severity": "minor", "class": "harness"}],
    "unverified_overflow": [{"claim": "maybe X", "citation": "y", "consequence": "z", "severity": "major"}],
}
pf = D / "panel.json"
pf.write_text(json.dumps({"result": panel}))
rc, out = run("import-panel", str(pf), "--run", "wf_abc123def", "--max-escalations", "2", "--dry-run")
check("--dry-run files nothing", rc == 0 and "would file 2" in out and not (D / "escalations.jsonl").exists())
rc, out = run("import-panel", str(pf), "--run", "wf_abc123def", "--max-escalations", "2")
esc = rows("escalations.jsonl")
check("only confirmed DELIVERY critical/major findings become escalations, capped at 2",
      rc == 0 and [e["id"] for e in esc] == ["panelwfabc123:C0", "panelwfabc123:C1"]
      and [e["severity"] for e in esc] == ["critical", "high"] and all(e["class"] == "delivery" for e in esc))
check("the verifier's corrected claim is what the escalation states", "#8701 is still open" in esc[1]["screen_excerpt"])
bl = {x["id"]: x for x in json.loads(run("list", "--json")[1])}
check("harness, unclassed, overflow, critic, minor and unverified findings land in the backlog",
      {"panelwfabc123:C2", "panelwfabc123:C3", "panelwfabc123:C4", "panelwfabc123:K0",
       "panelwfabc123:M0", "panelwfabc123:U0"} <= set(bl))
check("the delivery overflow beyond the cap is marked as such", "overflow" in bl["panelwfabc123:C4"]["detail"])
rc, out = run("import-panel", str(pf), "--run", "wf_abc123def", "--max-escalations", "2")
check("re-importing the same run files nothing twice",
      rc == 0 and len(rows("escalations.jsonl")) == 2 and "filed 0 delivery escalation(s)" in out
      and "and 0 harness backlog item(s)" in out)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: backlog add/seen/close/reopen/list and panel import routing")
