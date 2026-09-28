#!/usr/bin/env python3
"""Instrument wrapper for the deploy-current FLOOR gate.

The runner resolves ONLY bin/nostromo-instrument-<slug>.py and executes it with $PYTHON
(instrument_path(), nostromo-instruments.sh:148), so a .sh wrapper can never be found — it
reports vac:WIRING "script not found", which is the runner correctly refusing to pass over an
instrument it cannot run. The operator-facing check lives at bin/check-deploy-current.sh and is
referenced by both intent ledgers and by worker dispatches; this wrapper keeps ONE
implementation rather than a renamed copy that could drift from the ledger's check_cmd.

SUBJECT SELECTION (panel wf_38331e09-051 K12, 2026-09-24). check-deploy-current.sh measures the
Flag Bridge console install (/usr/local/bin/nostromo-flagbridge). On a ship whose plan deploys
something else, that is the WRONG SUBJECT: it failed every tick with "not installed", the XO
waved it off, and the plan's own served surface was measured by no gate. So the subject is now
chosen by the ship's floor-config.json `deploy_current` object:

  absent, or {"kind": "flagbridge"}          -> bin/check-deploy-current.sh (unchanged behaviour)
  {"kind": "served-version",
   "url": "https://host/health",             -> GET over TLS, require HTTP 200 + JSON, read
   "field": "version",  (default "version")     body[field], and require it == expect.
   "expect": "<the release that should be served>"}

The served-version subject can fail (a rollback, a redeploy of a different release, a node that
no longer answers /health with the field), and every verdict line names the URL and both values,
so a pass is never silent about what it compared.

Exit: 0 PASS · 1 FAIL (served surface is not the expected release) · 2 CHECK_BROKEN/could-not-look.
NOSTROMO_FLOOR_CONFIG overrides the config path (used by the selftest; hermetic).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, ssl, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHECK = os.path.join(HERE, "check-deploy-current.sh")
CFG = os.environ.get("NOSTROMO_FLOOR_CONFIG") or os.path.join(
    ROOT, "reports/orchestrator/floor-config.json")
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    ROOT, "reports/orchestrator/instruments", "deploy-current.json")


def write(status, detail, inputs, extra=None):
    rec = {"status": status, "checked": 1 if status != "vacuous" else 0,
           "detail": detail[:400], "inputs": inputs}
    if extra:
        rec.update(extra)
    try:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w") as fh:
            json.dump(rec, fh, indent=1)
    except OSError as exc:
        print(f"deploy-current: could not write {OUT}: {exc}", file=sys.stderr)


def load_subject():
    try:
        with open(CFG) as fh:
            cfg = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        return {"kind": "__broken__", "why": f"floor-config unreadable: {exc}"}
    dc = cfg.get("deploy_current") if isinstance(cfg, dict) else None
    return dc if isinstance(dc, dict) else {}


def served_version(dc):
    url = dc.get("url")
    field = dc.get("field") or "version"
    expect = dc.get("expect")
    inputs = [os.path.relpath(CFG, ROOT) if CFG.startswith(ROOT) else CFG]
    if not isinstance(url, str) or not url.startswith("https://") or not isinstance(expect, str) or not expect.strip():
        msg = ("CHECK_BROKEN: floor-config deploy_current kind=served-version needs an https:// `url` "
               f"and a non-empty `expect` (got url={url!r}, expect={expect!r})")
        write("vacuous", msg, inputs, {"vacuous_kind": "wiring"})
        print(msg)
        return 2
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "nostromo-deploy-current"})
        ctx = ssl.create_default_context()
        if dc.get("cafile"):
            ctx.load_verify_locations(dc["cafile"])
        with urllib.request.urlopen(req, timeout=float(dc.get("timeout_s", 10)), context=ctx) as resp:
            status = resp.status
            body = resp.read(65536)
    except Exception as exc:  # transport failure is could-not-look, never "stale deploy"
        msg = f"CHECK_BROKEN: GET {url} failed ({type(exc).__name__}: {exc}); cannot tell what is served"
        write("vacuous", msg, inputs, {"vacuous_kind": "cannot-see"})
        print(msg)
        return 2
    if status != 200:
        msg = f"CHECK_BROKEN: GET {url} returned HTTP {status}, not 200; cannot tell what is served"
        write("vacuous", msg, inputs, {"vacuous_kind": "cannot-see"})
        print(msg)
        return 2
    try:
        got = json.loads(body.decode("utf-8", "replace")).get(field)
    except (ValueError, AttributeError):
        got = None
    if not isinstance(got, str) or not got.strip():
        msg = f"CHECK_BROKEN: {url} answered 200 but carries no non-empty `{field}`; cannot tell what is served"
        write("vacuous", msg, inputs, {"vacuous_kind": "cannot-see"})
        print(msg)
        return 2
    if got == expect:
        # panele159:C6: this compares against a HAND-PINNED release, not origin/main. Say so in the
        # verdict, so a PASS is never read as "the served surface carries main's bytes".
        msg = (f"PASS: {url} serves {field}={got} (expected {expect}, floor-config deploy_current); "
               f"PINNED release: does NOT measure origin/main, and merged-but-undeployed work reads PASS")
        write("pass", msg, inputs, {"subject": url, "served": got, "expected": expect})
        print(msg)
        return 0
    msg = f"FAIL: {url} serves {field}={got}, expected {expect} (floor-config deploy_current)"
    write("fail", msg, inputs, {"subject": url, "served": got, "expected": expect})
    print(msg)
    return 1


def flagbridge():
    if not os.path.exists(CHECK):
        write("vacuous", f"VACUOUS - {CHECK} is missing; the wrapper measures nothing.", [],
              {"vacuous_kind": "wiring"})
        return 2
    p = subprocess.run(["bash", CHECK], capture_output=True, text=True, cwd=ROOT)
    out = (p.stdout + p.stderr).strip()
    first = out.splitlines()[0] if out else "(no output)"
    # exit 0=current, 1=STALE(fail), 2=CHECK_BROKEN/could-not-look(vacuous — NOT a stale-deploy
    # signal). (Fixed 2026-09-20, panel w8wvobuu9 f4: the old `else "fail"` collapsed exit 2 into
    # fail, mislabelling a TLS/curl-unreachable probe as a stale deploy.)
    status = "pass" if p.returncode == 0 else ("vacuous" if p.returncode == 2 else "fail")
    rec = {"status": status, "checked": 1, "detail": first[:400],
           "inputs": [os.path.relpath(CHECK, ROOT)]}
    try:
        with open(OUT, "w") as fh:
            json.dump(rec, fh, indent=1)
    except OSError:
        pass
    print(out)
    return p.returncode


def main():
    dc = load_subject()
    kind = dc.get("kind", "flagbridge")
    if kind == "__broken__":
        msg = f"CHECK_BROKEN: {dc.get('why')}"
        write("vacuous", msg, [CFG], {"vacuous_kind": "wiring"})
        print(msg)
        return 2
    if kind == "served-version":
        return served_version(dc)
    if kind == "none":
        # A ship with nothing deployed (no Flag Bridge console) turns this check off in its own
        # floor-config, with a stated reason (operator ruling OD-63, 2026-09-28, escalation
        # op-pending:K3-info-gates). Without a reason of >= 20 chars it is a wiring fault, not a pass.
        why = str(dc.get("why") or "").strip()
        if len(why) < 20:
            msg = "CHECK_BROKEN: floor-config deploy_current kind=none needs a `why` of >= 20 chars"
            write("vacuous", msg, [CFG], {"vacuous_kind": "wiring"})
            print(msg)
            return 2
        msg = f"N/A: deploy-current is off on this ship (floor-config deploy_current kind=none): {why}"
        write("pass", msg, [CFG], {"disabled": True})
        print(msg)
        return 0
    if kind == "flagbridge":
        return flagbridge()
    msg = f"CHECK_BROKEN: floor-config deploy_current kind={kind!r} is not one of flagbridge|served-version|none"
    write("vacuous", msg, [CFG], {"vacuous_kind": "wiring"})
    print(msg)
    return 2


if __name__ == "__main__":
    sys.exit(main())
