#!/usr/bin/env python3
"""Score ADH config-category coverage with the operator's 2026-08-01 exemption.

Reads the coverage script's output on stdin. Exit 0 = MET, 1 = VIOLATED, 2 = UNKNOWN.

EXEMPT BY NAME, NEVER BY COUNT. The operator ruled `features` and `remote_diagnostics`
out of scope on 2026-08-01. A count-based exemption ("24 of 26 is fine") would keep
passing even if the two unreachable categories became DIFFERENT categories — the gate
would go on reporting success while a genuinely new gap opened. Keying on the names is
what preserves the gate's ability to catch a regression while honouring the ruling.

Both exemptions are mechanism-limits, not backlog:
  features            licence-governed; the flags come from the signed licence JWT at
                      provision, so a config side-channel would be a licence bypass.
  remote_diagnostics  the consent category; a verb that writes it could widen the
                      consent it is itself operating under.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import re
import subprocess
import sys

# DERIVE THE EXEMPTION SET, NEVER HARDCODE IT (2026-08-01).
#
# This file used to carry `EXEMPT = {"features", "remote_diagnostics"}` as a literal, under a
# comment congratulating itself for keying "BY NAME, NEVER BY COUNT" — while being a hand-typed
# second copy of a list the repo maintains. It went stale the moment that list grew: #5172 created
# a `deployment` category and #5176 added it to the canonical forbidden set (at the orchestrator's
# own instruction), and this check duly reported a "NEW unreachable category" REGRESSION that was
# nothing of the kind. sampleproject5 refuted it from git in #5196 and wrote the fix into the source
# it was defending:
#
#   "An external ledger reading only ADH_SAFE_SETTINGS_CATEGORIES will score this UNREACHABLE and
#    be wrong about the property that matters; the exemption set it compares against must be
#    DERIVED from ADH_PERMANENTLY_FORBIDDEN_SETTINGS_CATEGORIES, not hardcoded — a second copy of
#    a list is how this drifts."
#
# So the set now comes from the Rust constant on origin/main. A category the repo has deliberately
# forbidden is exempt automatically; a category that is unreachable WITHOUT being in that list
# still fires, which is the regression this gate actually exists to catch.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLONE = os.environ.get("ADH_CLONE", os.path.join(os.path.dirname(ROOT), "sampleproject5"))
CONST_PATH = "backend/crates/haos-adh-control/src/app_config.rs"


def canonical_exempt():
    """Read ADH_PERMANENTLY_FORBIDDEN_SETTINGS_CATEGORIES from origin/main. Returns None if it
    cannot be read — the caller must then refuse rather than fall back to a guess, because a
    silently-empty exemption set would flag every forbidden category as a regression."""
    try:
        src = subprocess.run(
            ["git", "-C", CLONE, "show", f"origin/main:{CONST_PATH}"],
            capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return None
    m = re.search(r"ADH_PERMANENTLY_FORBIDDEN_SETTINGS_CATEGORIES[^=]*=\s*&?\[(.*?)\]",
                  src, re.S)
    if not m:
        return None
    names = set(re.findall(r'"([a-z_][a-z0-9_]*)"', m.group(1)))
    return names or None


def main():
    out = sys.stdin.read()
    sha = os.environ.get("SHA", "?")

    # The exemption set has TWO sources and they are not interchangeable, which is what the first
    # version of this fix got wrong by replacing the literal wholesale:
    #   - the REPO's canonical forbidden list, derived above (deployment, remote_diagnostics, ...)
    #   - the OPERATOR's explicit ruling, which no repo constant can encode
    # On 2026-07-31 the operator said of `features` and `remote_diagnostics`: "those two are out of
    # scope, mark them exempt". `features` appears in NO repo list, so deriving alone would flag it
    # as a new gap and re-litigate a decision the operator already made. Operator intent is exactly
    # what this ledger exists to carry, so that half stays declared here — and stays SEPARATE, so a
    # reader can see which exclusions are the codebase's and which are the operator's.
    OPERATOR_RULED = {"features"}
    derived = canonical_exempt()
    if derived is None:
        print("could not read ADH_PERMANENTLY_FORBIDDEN_SETTINGS_CATEGORIES from origin/main — "
              "refusing to judge against a guessed exemption set")
        return 2
    EXEMPT = derived | OPERATOR_RULED

    tot = re.search(r"categories:\s*(\d+)", out)
    rch = re.search(r"ADH-REACHABLE:\s*(\d+)", out)
    if not (tot and rch):
        print("could not parse counts from the coverage output")
        return 2
    tot, rch = int(tot.group(1)), int(rch.group(1))

    # Nothing unreachable at all is unambiguously compliant and must NOT fall into the
    # non-vacuity branch below — an empty gap is the goal state, not an unreadable one.
    if tot == rch:
        print(f"all {tot} categories reachable on origin/main {sha} — no gap, exempt or otherwise")
        return 0

    blk = re.search(
        r"PERMANENTLY UNREACHABLE[^\n]*\((\d+)\):\n((?:\s{4,}\S.*\n?)*)", out)
    if not blk:
        print("UNREACHABLE section absent — cannot verify BY NAME, refusing to guess")
        return 2
    declared = int(blk.group(1))
    names = {m.group(1) for m in
             re.finditer(r"^\s{4,}([a-z_][a-z0-9_]*)\s", blk.group(2), re.M)}

    # NON-VACUITY TEETH. A guard whose premise can go empty passes trivially: if the
    # section is ever reworded so the names stop parsing, `names` is empty, empty is a
    # subset of EXEMPT, and this would report MET forever while blind. So refuse to pass
    # unless the parsed names reconcile with BOTH the section's own declared count and
    # the independent total-minus-reachable arithmetic.
    if not names:
        print("parsed ZERO unreachable names — premise empty, refusing to pass")
        return 2
    if len(names) != declared or len(names) != (tot - rch):
        print(f"parse disagrees: {len(names)} names vs declared {declared} "
              f"vs count-gap {tot - rch} — unreliable, not passing")
        return 2

    extra = sorted(names - EXEMPT)
    if extra:
        print(f"NEW unreachable category outside the operator exemption: {extra} "
              f"(exempt: {sorted(EXEMPT)}) on origin/main {sha}")
        return 1

    print(f"{rch} of {tot} reachable on origin/main {sha}; {sorted(names)} exempt by "
          f"operator ruling 2026-08-01 — no unexempted gap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
