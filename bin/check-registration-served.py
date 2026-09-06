#!/usr/bin/env python3
"""`registration-screen-beautiful` — verified against the SERVED surface, not a file.

Ledger contract: exit 0 = MET, 1 = VIOLATED, anything else = CHECK_BROKEN.

WHY THE PREVIOUS CHECK COULD NOT EVALUATE ITS DIRECTIVE
    It read one frozen artifact, `chrome-verify-2026-09-06/registration-screens-
    signoff.json`, and refused because `ok: true` while `verdict` still began
    "REJECTED". That refusal was correct about the contradiction and wrong about
    what it meant. The artifact is a REJECTED-THEN-RESOLVED record: the controller
    rejected the screen at 22:17, six gaps L1..L6 were filed, PRs #369 and #373
    closed them, and a `resolution` block was appended at 00:08 closing each gap
    by id. Nobody rewrote the original `verdict` prose, so a check comparing the
    flag against that sentence was reading a superseded finding as if it were
    current. It could never have returned anything but CHECK_BROKEN.

    The deeper problem is that the artifact is the wrong SUBJECT. It is a static
    file that nobody will edit again, so a check reading only it can never observe
    a regression, and would report MET forever once the contradiction was tidied
    away. The directive is about a screen a human loads. So this check reads the
    signoff for the CONTRACT (which gaps had to close) and then asserts those
    closures on the LIVE served page.

WHAT IT ASSERTS
    Half 1 (contract, from the artifact): every id in `gaps` appears in
    `resolution` and reads CLOSED/PASS. A gap with no resolution while `ok` is
    true is a genuine flag-vs-finding contradiction -> CHECK_BROKEN.
    Half 2 (live, from the surface): GET the login page and require the markers
    the resolution ITSELF claims it shipped — the first-run copy, the dock path it
    names, and the single ordinal source that closed L5 at the root. These are
    taken from the resolution's own words rather than invented, so the check
    cannot be satisfied by anything weaker than what was signed off.

    Both halves must hold. Half 1 alone is a document review; half 2 alone would
    not know which properties were promised.

MEASURED 2026-09-07 (why this currently reports VIOLATED, and that is honest)
    The tree has every fix — `flagbridge/viewer/login.html` on origin/main carries
    all four markers. The SERVED page carries none of them. The console embeds its
    viewer with `rust_embed`, and the running binary is from 2026-09-06 21:21:19
    while login.html was last touched 2026-09-07 00:06:35. The work is merged and
    not deployed, so the screen a user loads is still the rejected one. Merged is
    not served; this check is the difference.

ENV KNOBS
    FLAGBRIDGE_LOGIN_URL   surface to GET   (default https://127.0.0.1:8930/login)
    REGISTRATION_SIGNOFF   signoff artifact path
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request

SIGNOFF = os.environ.get(
    "REGISTRATION_SIGNOFF",
    "/home/reviewer/src/nostromo-observer/reports/orchestrator/"
    "chrome-verify-2026-09-06/registration-screens-signoff.json",
)
URL = os.environ.get("FLAGBRIDGE_LOGIN_URL", "https://127.0.0.1:8930/login")

# Markers quoted from the artifact's own `resolution` block. Changing this list to
# something the page happens to contain would be inventing an observable that
# passes; each entry must stay traceable to a closure the signoff claimed.
# Matching is case-insensitive and runs over the page with HTML COMMENTS STRIPPED.
# Both matter. login.html carries an explanatory comment containing the literal
# phrase "WHAT HAPPENS NEXT", so a comment-inclusive match would stay satisfied
# after the real <h2> was deleted — a marker satisfiable by something that is not
# the subject. And the visible heading is "What happens next" (uppercased by CSS),
# so a case-sensitive match would have been permanently RED even on a correct
# deploy. Caught by proving the green path against the tree copy, not by reading.
REQUIRED = [
    ("what happens next", "L4 first-run: 'welcome + WHAT HAPPENS NEXT'"),
    ("nostromo-dock.sh", "L4 first-run: names bin/nostromo-dock.sh mint"),
    ('id="flow"', "L5 root fix: #flow is the only place the sequence is written"),
    ("stampsteps", "L5 root fix: stampSteps() derives every visible ordinal"),
]

CLOSED_WORDS = ("CLOSED", "PASS")


def broken(msg):
    """CHECK_BROKEN. Written as STATEMENTS: `sys.stderr.write(...) or sys.exit(2)`
    short-circuits on write()'s truthy byte count and the exit never fires."""
    sys.stderr.write("CHECK_BROKEN: %s\n" % msg)
    sys.exit(2)


def violated(msg):
    sys.stderr.write("VIOLATED: %s\n" % msg)
    sys.exit(1)


def main():
    if not os.path.exists(SIGNOFF):
        broken("signoff artifact missing at %s" % SIGNOFF)
    try:
        rec = json.load(open(SIGNOFF, encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        broken("signoff artifact unreadable: %s" % exc)

    # ---- half 1: the contract the signoff itself set --------------------------
    gaps = rec.get("gaps")
    if not isinstance(gaps, list) or not gaps:
        broken("signoff carries no `gaps` list — nothing to hold the page to")
    resolution = rec.get("resolution") or {}
    if not isinstance(resolution, dict):
        broken("signoff `resolution` is not an object")

    unresolved = []
    for gap in gaps:
        gid = str((gap or {}).get("id") or "").strip()
        if not gid:
            continue
        hit = ""
        for key, val in resolution.items():
            if key.upper().startswith(gid.upper()):
                hit = str(val)
                break
        if not hit or not any(w in hit.upper() for w in CLOSED_WORDS):
            unresolved.append(gid)

    if unresolved and rec.get("ok") is True:
        broken(
            "ok=True but gap(s) %s have no CLOSED resolution — the flag and the "
            "findings disagree, and no resolution explains it" % ",".join(unresolved)
        )
    if unresolved:
        violated("signoff gaps still open: %s" % ",".join(unresolved))

    # Teeth: if the gap list ever parses to nothing we must not silently proceed
    # to half 2 and report MET off an empty contract.
    checked_gaps = len([g for g in gaps if str((g or {}).get("id") or "").strip()])
    if checked_gaps == 0:
        broken("no gap ids parsed from the signoff — the contract is empty")

    # ---- half 2: the surface a human actually loads ---------------------------
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # self-signed console identity, by design
    try:
        with urllib.request.urlopen(URL, timeout=10, context=ctx) as resp:
            code = resp.getcode()
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        broken("%s returned HTTP %s — cannot read the served surface" % (URL, exc.code))
    except Exception as exc:  # noqa: BLE001
        broken("%s unreachable (%s) — the surface is unmeasurable, not compliant" % (URL, exc))

    if code != 200:
        broken("%s returned HTTP %s" % (URL, code))
    if len(body) < 500:
        broken("%s returned %d bytes — too small to be the login page" % (URL, len(body)))

    visible = re.sub(r"<!--.*?-->", "", body, flags=re.S).lower()
    if len(visible) < 400:
        broken("page is almost entirely HTML comments (%d visible chars) — refusing "
               "to judge it" % len(visible))
    missing = [(m, why) for m, why in REQUIRED if m not in visible]
    if missing:
        violated(
            "the SERVED login page is missing %d of %d signed-off properties: %s. "
            "Merged is not served: the console embeds its viewer (rust_embed), so a "
            "build predating the fix serves the rejected screen. Remedy is an "
            "operator redeploy/restart of nostromo-flagbridge, not a code change."
            % (
                len(missing),
                len(REQUIRED),
                "; ".join("%s [%s]" % (m, why) for m, why in missing),
            )
        )

    print(
        "MET: %d/%d signoff gaps carry a CLOSED resolution AND the served page at "
        "%s carries all %d signed-off properties"
        % (checked_gaps, checked_gaps, URL, len(REQUIRED))
    )
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # a crash must never read as VIOLATED (exit 1)
        sys.stderr.write("CHECK_BROKEN: unhandled %s: %s\n" % (type(exc).__name__, exc))
        sys.exit(2)
