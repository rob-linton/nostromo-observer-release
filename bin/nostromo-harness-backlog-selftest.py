#!/usr/bin/env python3
"""Self-test for bin/nostromo-harness-backlog.py (add / seen / close / list / import-panel).

Runs against a throwaway NOSTROMO_REPORTS_DIR. The import-panel arms prove the harness-v3 routing:
CONFIRMED DELIVERY findings of severity critical/major become (advisory) escalations, then UNVERIFIED
delivery critical/major ones marked UNVERIFIED, capped per run; other delivery findings (minor, overflow
past the cap) and unclassed critic items land in delivery-findings.jsonl; only harness findings land in the
backlog; `list --delivery` / `close --delivery` read and close them; re-importing the same run files
nothing twice; a JSON-string result is unwrapped; a file that is not a panel result is refused (exit 2);
failed lenses and a failed verifier are printed.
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
    "lenses_run": ["progress", "evidence", "xo"],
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
dl = {x["id"]: x for x in json.loads(run("list", "--delivery", "--json")[1])}
check("harness, unclassed, harness minor and unverified harness findings land in the backlog",
      {"panelwfabc123:C2", "panelwfabc123:C3", "panelwfabc123:M0", "panelwfabc123:U0"} <= set(bl))
check("the delivery overflow and the unclassed critic go to delivery-findings, not the backlog",
      {"panelwfabc123:C4", "panelwfabc123:K0"} <= set(dl) and not {"panelwfabc123:C4", "panelwfabc123:K0"} & set(bl))
check("the delivery overflow beyond the cap is marked as such", "overflow" in dl["panelwfabc123:C4"]["detail"])
rc, out = run("import-panel", str(pf), "--run", "wf_abc123def", "--max-escalations", "2")
check("re-importing the same run files nothing twice",
      rc == 0 and len(rows("escalations.jsonl")) == 2 and "filed 0 delivery escalation(s)" in out
      and "and 0 harness backlog item(s)" in out)

# Review round 2: nothing is lost because nobody checked it.
p2 = {"lenses_run": ["intent", "evidence", "omission"], "failed_lenses": ["omission"], "verifier_failed": True,
      "confirmed": [],
      "unverified": [{"lens": "intent", "claim": "operator ruled out AWS; w4 deployed there", "citation": "slack",
                      "consequence": "paid run the operator forbade", "severity": "critical", "class": "delivery",
                      "why_unverified": "the verifier failed"},
                     {"lens": "evidence", "claim": "gate reads a stale cache", "citation": "floor.py",
                      "consequence": "late alarm", "severity": "major", "class": "harness", "why_unverified": "the verifier failed"}],
      "minor": [{"lens": "intent", "claim": "a delivery nit", "citation": "x", "consequence": "y", "severity": "minor",
                 "class": "delivery"}]}
pf2 = D / "panel2.json"
pf2.write_text(json.dumps({"result": json.dumps(p2)}))      # the result arrives as a JSON STRING
rc, out = run("import-panel", str(pf2), "--run", "wf_def456", "--max-escalations", "5")
esc2 = [e for e in rows("escalations.jsonl") if e["id"].startswith("panelwfdef456")]
check("a JSON-string result is unwrapped; an UNVERIFIED delivery critical becomes an escalation marked so",
      rc == 0 and [e["id"] for e in esc2] == ["panelwfdef456:V0"] and esc2[0]["verified"] is False
      and esc2[0]["reason"] == "panel_finding_unverified" and esc2[0]["screen_excerpt"].startswith("UNVERIFIED"))
bl2 = {x["id"]: x for x in json.loads(run("list", "--json")[1])}
dl2 = {x["id"]: x for x in json.loads(run("list", "--delivery", "--json")[1])}
check("an unverified harness finding goes to the backlog and a DELIVERY minor to delivery-findings, marked",
      "UNVERIFIED" in bl2["panelwfdef456:V1"]["detail"] and "panelwfdef456:M0" not in bl2
      and "minor delivery" in dl2["panelwfdef456:M0"]["detail"])
check("the failed lens and the failed verifier are printed so they reach the digest",
      "FAILED lenses" in out and "omission" in out and "VERIFIER failed" in out)

# 2026-10-27: program/delivery findings never land in the HARNESS backlog (operator ruling 2026-10-09). They
# go to delivery-findings.jsonl, which the XO reads (`list --delivery`) and dispatches to the owning lane.
p3 = {"lenses_run": ["progress", "evidence", "xo"],
      "confirmed": [
          {"lens": "progress", "claim": "d3 critical delivery", "citation": "a", "consequence": "b",
           "severity": "critical", "class": "delivery", "verdict": {"holds": True}},
          {"lens": "progress", "claim": "d3 overflowed delivery", "citation": "a", "consequence": "b",
           "severity": "major", "class": "delivery", "verdict": {"holds": True}},
          {"lens": "evidence", "claim": "d3 confirmed minor delivery", "citation": "a", "consequence": "b",
           "severity": "minor", "class": "delivery", "verdict": {"holds": True}},
          {"lens": "xo", "claim": "d3 confirmed harness", "citation": "a", "consequence": "b",
           "severity": "major", "class": "harness", "verdict": {"holds": True}}],
      "unverified": [{"lens": "evidence", "claim": "d3 unverified minor delivery", "citation": "a",
                      "consequence": "b", "severity": "minor", "class": "delivery", "why_unverified": "no verdict"}],
      "critic": [{"claim": "d3 critic no class", "citation": "-", "consequence": "c", "severity": "major"},
                 {"claim": "d3 critic harness", "citation": "-", "consequence": "c", "severity": "major",
                  "class": "harness"}],
      "minor": [{"claim": "d3 minor delivery", "citation": "m", "consequence": "n", "severity": "minor",
                 "class": "delivery"},
                {"claim": "d3 minor harness", "citation": "m", "consequence": "n", "severity": "minor",
                 "class": "harness"}]}
pf3 = D / "panel3.json"
pf3.write_text(json.dumps(p3))
rc3, out3 = run("import-panel", str(pf3), "--run", "wf_ghi789", "--max-escalations", "1")
pre = "panelwfghi789:"
bl3 = {r["id"] for r in rows("harness-backlog.jsonl") if r.get("id", "").startswith(pre)}
dl3 = {r["id"] for r in rows("delivery-findings.jsonl") if r.get("id", "").startswith(pre)}
esc3 = [e["id"] for e in rows("escalations.jsonl") if e["id"].startswith(pre)]
check("delivery overflow, confirmed minor delivery, unverified minor delivery, an unclassed critic and a minor "
      "delivery land in delivery-findings.jsonl",
      rc3 == 0 and dl3 == {pre + "C1", pre + "C2", pre + "V0", pre + "K0", pre + "M0"})
check("none of them land in the harness backlog; only harness findings do (confirmed, critic, minor)",
      bl3 == {pre + "C3", pre + "K1", pre + "M1"})
check("the delivery critical within the cap is still an escalation", esc3 == [pre + "C0"])
check("the summary names the three destinations",
      "1 delivery escalation(s)" in out3 and "5 delivery finding(s)" in out3 and "3 harness backlog item(s)" in out3)
dlrow = {r["id"]: r for r in rows("delivery-findings.jsonl")}.get(pre + "C1") or {}
check("a delivery-findings row has the backlog row shape plus its note",
      dlrow.get("row_type") == "item" and dlrow.get("source") == "panel:wfghi789"
      and "overflow" in (dlrow.get("note") or "") and "overflow" in (dlrow.get("detail") or ""))
rc3b, out3b = run("import-panel", str(pf3), "--run", "wf_ghi789", "--max-escalations", "5")
check("re-importing files nothing twice in either file, and never promotes the overflowed item",
      rc3b == 0 and "filed 0 delivery escalation(s)" in out3b and "0 delivery finding(s)" in out3b
      and "0 harness backlog item(s)" in out3b
      and len([r for r in rows("delivery-findings.jsonl") if r.get("id", "").startswith(pre)]) == 5
      and [e["id"] for e in rows("escalations.jsonl") if e["id"].startswith(pre)] == [pre + "C0"])
rc, out = run("list", "--delivery", "--open", "--json")
dls = {x["id"] for x in json.loads(out)} if rc == 0 else set()
check("list --delivery --open shows the open delivery findings", pre + "M0" in dls and pre + "C3" not in dls)
rc, out = run("list", "--delivery", "--open", "--since", "2999-01-01T00:00:00+00:00", "--json")
rc2, out2 = run("list", "--delivery", "--open", "--since", "2000-01-01T00:00:00+00:00", "--json")
check("list --since drops findings first seen before the cut and keeps the later ones",
      rc == 0 and json.loads(out) == [] and rc2 == 0 and pre + "M0" in {x["id"] for x in json.loads(out2)})
rc, out = run("close", "--delivery", "--id", pre + "M0", "--state", "done", "--reason", "dispatched to lane w2, PR #9")
rc2, out2 = run("list", "--delivery", "--open", "--json")
check("close --delivery closes a delivery finding",
      rc == 0 and pre + "M0" not in {x["id"] for x in json.loads(out2)} and pre + "V0" in {x["id"] for x in json.loads(out2)})
rc, out = run("close", "--id", pre + "V0", "--state", "done", "--reason", "wrong file, should be refused")
check("a plain close does not reach into the delivery file", rc == 2)

bad = D / "notapanel.json"
bad.write_text(json.dumps({"result": {"summary": "the agent crashed"}}))
rc, out = run("import-panel", str(bad), "--run", "wf_zzz", "--dry-run")
check("a file that is not a panel result is refused (exit 2), never read as an empty result",
      rc == 2 and "not an adversary-panel result" in out)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: backlog add/seen/close/reopen/list and panel import routing")
