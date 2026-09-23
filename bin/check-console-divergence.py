#!/usr/bin/env python3
"""Per-divergence assertions — so closing ONE is provable, not inferred from a count.

WHY. The parity check reports "7 open divergences". When w1 fixes one it becomes 6. A count
going down is not evidence that a SPECIFIC thing was fixed: two items could close while a
third regresses and the number would still fall. That is the wrong-property shape one level
up from the checks it measures. Each divergence therefore gets its own assertion, addressable
by its stable id, so the answer to "is dock-code-shown-in-full closed?" is a verdict rather
than an inference from arithmetic.

TWO TIERS OF EVIDENCE, AND THE DIFFERENCE IS STATED PER ROW.

  INDEPENDENT — this tool measures the SERVED console itself and decides. It does not ask
                w1's artifact whether the item is closed; it looks. Only these can catch a
                divergence that was marked closed but is not.
  REPORTED    — this tool relays the state recorded in the divergences artifact, because the
                item is a design-composition judgement (field ORDER, side-by-side layout,
                truncation) that no mechanical assertion here can honestly make. A relayed
                verdict is NOT a second observation, and each such row says so.

Anything reported-only is exactly as trustworthy as the artifact it came from, and the point
of labelling it is that nobody has to guess which kind they are reading.

FRESHNESS. The divergences artifact is a MEASUREMENT — it records what a render looked like at
a moment. A stale one describes a console nobody is running, so it is age-guarded. (A spec or
a git object would not be: those are facts, not measurements.)

NON-VACUITY. Zero items parsed is a LOUD failure, never "nothing open, all good".

Usage:
  python3 bin/check-console-divergence.py                 # all open divergences
  python3 bin/check-console-divergence.py --id dock-code-shown-in-full
  python3 bin/check-console-divergence.py --served-url http://127.0.0.1:8939
Exit: 0 = every checked divergence is closed · 1 = one or more open · 2 = could not measure.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys

ROUNDS_GLOB = os.environ.get(
    "DIVERGENCE_GLOB",
    "/home/reviewer/src/cso-w*/reports/orchestrator/console-vs-mockup-*/divergences.json")
MAX_AGE_MIN = float(os.environ.get("DIVERGENCE_MAX_AGE_MIN", "720"))


_JAR = None


def fetch(url, path, want_console=False):
    """GET a served asset, authenticating if a password is available.

    `want_console=True` means the caller needs the CONSOLE page, and getting the LOGIN page
    instead must read as UNMEASURABLE — not as a console with zero of whatever was counted.
    Measured 2026-09-07: an unauthenticated GET of /index.html returns the login screen, and
    the first version of assert_data_face counted 0 `var(--font-data)` references in it and
    reported the divergence OPEN. That was the right verdict reached by measuring the wrong
    document — the exact shape this whole family of checks exists to prevent, committed
    inside one of them.
    """
    global _JAR
    pw = os.environ.get("FLAGBRIDGE_PASS")
    if pw and _JAR is None:
        _JAR = subprocess.run(["mktemp"], capture_output=True, text=True).stdout.strip()
        subprocess.run(["curl", "-sk", "--max-time", "8", "-c", _JAR, "-o", "/dev/null",
                        "-X", "POST", f"{url}/login", "-H", "content-type: application/json",
                        "-d", json.dumps({"password": pw})], capture_output=True, timeout=20)
    try:
        cmd = ["curl", "-sk", "--max-time", "8"]
        if _JAR:
            cmd += ["-b", _JAR]
        # `-f` makes curl FAIL on an HTTP error status. Without it, curl exits 0 for a 404 and
        # hands back the error page — and a caller asking "did this asset serve?" reads that
        # non-empty body as YES. Measured 2026-09-07: deleting a shipped .woff2 did not flip
        # the data-face assertion, because the 404 page counted as the font being served. A
        # check that treats "the server answered" as "the thing exists" is asking the wrong
        # question, which is the defect this whole family is for.
        cmd += ["-f"]
        p = subprocess.run(cmd + [f"{url}{path}"], capture_output=True, text=True, timeout=20)
        if p.returncode != 0:
            return None
        body = p.stdout
        if want_console and _looks_like_login(body):
            return None
        return body
    except Exception:  # noqa: BLE001
        return None


def _looks_like_login(body):
    """A login page is not a console. Refusing here is what stops a wrong-document read.

    POSITIVE MARKERS ONLY. The first version also treated any body under 200 bytes as a login
    page, and that length proxy rejected a small but perfectly valid console fixture as
    UNMEASURABLE — a check refusing to measure something it could have measured. Shortness is
    not login-ness; a password field is. Emptiness is still refused, because an empty body is
    genuinely nothing to read.
    """
    if not body or not body.strip():
        return True
    low = body.lower()
    return 'type="password"' in low or 'id="p"' in low or '/login' in low[:400]


# ---- INDEPENDENT assertions: measure the served console, do not ask the artifact -----------
def assert_data_face(url):
    """The design's DATA FACE must be SHIPPED and SELECTABLE — not merely declared.

    THE PROPERTY THIS USED TO TEST WAS WRONG, and it was wrong in the exact way this whole
    family of checks exists to catch. It asserted `--font-data` is DEFINED. That would go
    green the moment somebody wrote `--font-data: ui-monospace` — a declared variable,
    changing nothing an operator can see. Measured 2026-09-07:

      * assets/fonts/ ships exactly antonio-latin.woff2 and inter-latin.woff2. NO Plex.
        The mockup loads four faces including IBM Plex Mono.
      * the served body rule reads
            font-family: ui-monospace,'IBM Plex Mono',Menlo,monospace
        with the GENERIC FIRST, so Plex could never be selected even if it were shipped.

    Undefined-ness was never the defect. The defect is that the design's face is absent and
    unselectable, which is what the operator meant by "the font in the mock is MUCH more
    readable". So this asserts both halves:

      SELECTED — the first token of a monospace stack must be a NAMED face, not a generic.
      SHIPPED  — that named face must have an @font-face whose src actually serves (HTTP 200).

    Either half alone is satisfiable without changing what renders; together they are not.
    """
    css = fetch(url, "/index.html", want_console=True) or fetch(url, "/", want_console=True)
    if css is None:
        return None, ("served console unreachable, or it returned the LOGIN page rather than "
                      "the console — set FLAGBRIDGE_PASS. Refusing to judge CSS in the wrong "
                      "document.")
    GENERIC = {"ui-monospace", "monospace", "ui-sans-serif", "sans-serif", "serif",
               "system-ui", "ui-serif", "cursive", "fantasy", "inherit", "initial"}
    stacks = []
    for m in re.finditer(r"--font-data\s*:\s*([^;}]+)", css):
        stacks.append(("--font-data", m.group(1)))
    for m in re.finditer(r"font-family\s*:\s*([^;}]*monospace[^;}]*)", css):
        stacks.append(("font-family", m.group(1)))
    if not stacks:
        return None, "no monospace stack found in the served CSS — cannot locate the subject"

    def first_token(v):
        t = v.split(",")[0].strip().strip("'\"").strip()
        # `var(--x, a, b)` -> the fallback chain's first real token
        mm = re.match(r"var\(\s*--[\w-]+\s*,\s*(.+)$", t)
        if mm:
            t = mm.group(1).split(",")[0].strip().strip("'\"").strip()
        return t

    generic_first = [(k, v.strip()) for k, v in stacks if first_token(v).lower() in GENERIC]
    named = {first_token(v) for k, v in stacks if first_token(v).lower() not in GENERIC}

    # SHIPPED: an @font-face for a named face whose src actually serves.
    shipped, unshipped = [], []
    for face in sorted(named):
        blocks = re.findall(r"@font-face\s*\{([^}]*)\}", css)
        srcs = [b for b in blocks if face.lower() in b.lower()]
        served = False
        for b in srcs:
            for u in re.findall(r"url\(\s*['\"]?([^'\")]+)", b):
                path = u if u.startswith("/") else "/" + (u[2:] if u.startswith("./") else u)
                if fetch(url, path) is not None:
                    served = True
        (shipped if served else unshipped).append(face)

    ok = not generic_first and bool(shipped)
    bits = []
    if generic_first:
        k, v = generic_first[0]
        bits.append(f"GENERIC FIRST in {k}: {v[:60]!r} — a shipped face could never be selected")
    if unshipped:
        bits.append(f"named but NOT served: {', '.join(unshipped[:3])}")
    if shipped:
        bits.append(f"shipped+served: {', '.join(shipped[:3])}")
    return ok, ("data face shipped and selected first — " + "; ".join(bits) if ok
                else "; ".join(bits) or "no named face selected first and none shipped")


def assert_glyph_cover(url):
    """No control may be labelled with a glyph the client cannot render.

    Verified 2026-09-07: U+26F6 and U+23F8 are covered by ZERO fonts on this Linux box
    (`fc-list :charset=...`). The console already DRAWS the zoom icon rather than typing it
    (index.html carries that note), so U+26F6 is handled — but `⏸ Pause` / `▶ Resume` are still
    TYPED in app.js, so U+23F8 still depends on client font coverage.

    CAVEAT STATED IN THE VERDICT: font coverage is a CLIENT property. This measures the box
    the check runs on; an operator on macOS very likely renders U+23F8 fine. So a failure here
    means "renders as tofu for a Linux client like this one", never "renders as tofu for
    everyone".
    """
    js = fetch(url, "/assets/app.js")
    html = fetch(url, "/index.html", want_console=True) or fetch(url, "/", want_console=True)
    if js is None and html is None:
        return None, "served console unreachable — cannot measure"
    body = (js or "") + (html or "")
    typed = {cp: len(re.findall(re.escape(chr(int(cp, 16))), body)) for cp in ("26F6", "23F8")}
    uncovered = []
    for cp, n in typed.items():
        if n == 0:
            continue
        try:
            r = subprocess.run(["fc-list", f":charset={cp}"], capture_output=True, text=True, timeout=20)
            fonts = len([l for l in (r.stdout or "").splitlines() if l.strip()])
        except Exception:  # noqa: BLE001
            fonts = -1
        if fonts == 0:
            uncovered.append(f"U+{cp} typed {n}x, 0 fonts on THIS box")
    ok = not uncovered
    return ok, ("no typed glyph lacks cover on this box" if ok else
                "; ".join(uncovered) + " — client-side property: a macOS operator may render it fine")


def assert_dock_meta(url):
    """The dock preview must read `scope … endpoint … pin <words>`.

    Served source puts them in the other order and never labels the phrase:
      dockMeta.textContent = `endpoint ${...} \u00b7 scope ${...} \u00b7 ${...phrase}`
    Both halves are literal and checkable, so this is an assertion rather than a relay.
    """
    js = fetch(url, "/assets/app.js")
    if js is None:
        return None, "served app.js unreachable — cannot measure"
    m = re.search(r"dockMeta\.textContent\s*=\s*[`'\"]([^`'\"]+)", js)
    if not m:
        return None, "no dockMeta assignment in served app.js — cannot locate the subject"
    tpl = m.group(1)
    si, ei = tpl.find("scope"), tpl.find("endpoint")
    order_ok = si != -1 and ei != -1 and si < ei
    pin_ok = "pin" in tpl.lower()
    return (order_ok and pin_ok), (
        f"dock meta template {tpl[:70]!r}: scope-before-endpoint={order_ok}, pin-label={pin_ok}")


def assert_dock_code_truncated(url):
    """The pasted docking code must be shown TRUNCATED, not as a whole live credential."""
    js = fetch(url, "/assets/app.js")
    if js is None:
        return None, "served app.js unreachable — cannot measure"
    win = "".join(l for l in js.splitlines() if re.search(r"code|nk1", l, re.I))
    truncated = bool(re.search(r"(slice|substring)\s*\(\s*0", win) and re.search(r"\u2026|\.\.\.", win))
    return truncated, ("the pasted code is truncated before display" if truncated else
                       "no truncation on the code path — the whole live credential is rendered")


def assert_inbox_cap(url):
    """The inbox must cap at 5 cards and add a '+N MORE' strip."""
    js = fetch(url, "/assets/app.js")
    if js is None:
        return None, "served app.js unreachable — cannot measure"
    more = bool(re.search(r"\+?\s*\$\{[^}]+\}\s*MORE|MORE</", js, re.I) or re.search(r"['\"]\s*MORE", js, re.I))
    cap = bool(re.search(r"slice\(\s*0\s*,\s*5\s*\)", js))
    return (more and cap), f"inbox cap-at-5={cap}, '+N MORE' strip={more}"


def assert_traffic_uniform(url):
    """TRAFFIC must render uniformly faint — no per-kind emphasis rule."""
    css = fetch(url, "/index.html", want_console=True) or fetch(url, "/", want_console=True)
    if css is None:
        return None, ("served console unreachable, or it returned the LOGIN page — set "
                      "FLAGBRIDGE_PASS. Refusing to judge CSS in the wrong document.")
    emph = re.findall(r"\.tlog\s+b\s*\{([^}]*)\}", css)
    loud = [r for r in emph if re.search(r"font-weight\s*:\s*[5-9]\d\d|bold|color\s*:", r)]
    return (not loud), ("TRAFFIC renders uniformly — no per-kind emphasis" if not loud else
                        f"`.tlog b` emphasises the kind: {loud[0].strip()[:60]}")


INDEPENDENT = {
    "data-face-not-shipped": assert_data_face,
    "glyph-only-controls-have-no-font-cover": assert_glyph_cover,
    "dock-meta-order-and-pin-label": assert_dock_meta,
    "dock-code-shown-in-full": assert_dock_code_truncated,
    "inbox-cap-plus-n-more": assert_inbox_cap,
    "traffic-log-kind-emphasis": assert_traffic_uniform,
}
# dock-identity-fields-side-by-side stays REPORTED on purpose: whether NICKNAME and ENDPOINT
# sit in one row is a RENDERED-LAYOUT property. `#dockpreview .verified` is display:flex, but
# the nickname is emitted outside that block, so deciding it needs a laid-out DOM, not a
# source read. An assertion that cannot fail for its own reason is not an assertion, and
# saying so is more useful than a mechanical-looking check that greps for a class name.


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id")
    ap.add_argument("--served-url", default=os.environ.get("DIVERGENCE_SERVED_URL", ""))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--review-is-current", action="store_true",
                    help="assert a CURRENT in-depth review of the console against the design "
                         "exists and covers the surfaces — distinct from 'every item closed'")
    args = ap.parse_args()

    cands = [p for p in glob.glob(ROUNDS_GLOB) if os.path.isfile(p)]
    if not cands:
        print(f"CANNOT MEASURE: no divergences.json matched {ROUNDS_GLOB}. Absence of the "
              f"artifact is not absence of divergences.", file=sys.stderr)
        return 2
    newest = max(cands, key=os.path.getmtime)
    age = (datetime.datetime.now().timestamp() - os.path.getmtime(newest)) / 60.0
    if age > MAX_AGE_MIN:
        print(f"CANNOT MEASURE: newest divergences artifact is {age:.0f} min old (limit "
              f"{MAX_AGE_MIN:.0f}) — it describes a console nobody is running. Re-render.",
              file=sys.stderr)
        return 2
    try:
        doc = json.load(open(newest))
        items = doc["items"]
    except Exception as exc:  # noqa: BLE001
        print(f"CANNOT MEASURE: {os.path.basename(newest)} unreadable: {exc}", file=sys.stderr)
        return 2
    if not items:
        print(f"CANNOT MEASURE: {os.path.basename(newest)} holds 0 items — a divergence file "
              f"that lists nothing proves nothing.", file=sys.stderr)
        return 2

    # THE DIRECTIVE'S OBSERVABLE, distinct from the punch-list's.
    # `console-in-depth-ux-review-design-crew` asks whether the console's CURRENT state has
    # been reviewed in depth against the design. That is not "every divergence is closed" —
    # conflating the two would make this directive a duplicate of the parity one and would
    # read VIOLATED for the ordinary condition of having open findings. It is: a review
    # exists, it is recent, it was taken against a real commit, and it actually covered the
    # surfaces rather than glancing at one. The freshness and non-vacuity guards above have
    # already run by this point, so reaching here means the artifact is current and non-empty.
    if args.review_is_current:
        surfaces = {i.get("surface") for i in items if i.get("surface")}
        commit = doc.get("commit")
        problems = []
        if len(items) < 10:
            problems.append(f"only {len(items)} item(s) — not an in-depth review")
        if len(surfaces) < 2:
            problems.append(f"only {len(surfaces)} surface(s) covered: {sorted(surfaces)}")
        if not commit:
            problems.append("no commit recorded — cannot say WHAT was reviewed")
        rnd = doc.get("round")
        if problems:
            print("VIOLATED: the console has no current in-depth review — " + "; ".join(problems),
                  file=sys.stderr)
            return 1
        print(f"MET: round {rnd} reviewed {len(items)} item(s) across {len(surfaces)} surface(s) "
              f"at commit {commit}, {age:.0f} min old (limit {MAX_AGE_MIN:.0f}). "
              f"{len([i for i in items if i.get('state') == 'open'])} still open — tracked "
              f"per-id, which is the punch-list's job, not this directive's.")
        return 0

    subjects = [i for i in items if (not args.id or i.get("id") == args.id)]
    if args.id and not subjects:
        print(f"CANNOT MEASURE: no divergence with id {args.id!r} in "
              f"{os.path.basename(newest)}", file=sys.stderr)
        return 2

    rows, open_ids = [], []
    for it in subjects:
        rid, state = it["id"], it.get("state")
        fn = INDEPENDENT.get(rid)
        if fn and args.served_url:
            ok, detail = fn(args.served_url)
            tier = "INDEPENDENT"
            if ok is None:
                verdict, tier = "UNMEASURABLE", "INDEPENDENT(failed)"
            else:
                verdict = "CLOSED" if ok else "OPEN"
        else:
            verdict = "CLOSED" if state != "open" else "OPEN"
            tier = "REPORTED"
            detail = (f"state={state} per {os.path.basename(os.path.dirname(newest))}"
                      + ("" if fn else " — a design-composition judgement no assertion here can make")
                      + ("; pass --served-url to measure this one independently" if fn else ""))
        if verdict != "CLOSED":
            open_ids.append(rid)
        rows.append({"id": rid, "surface": it.get("surface"), "kind": it.get("kind"),
                     "verdict": verdict, "evidence": tier, "detail": detail})

    if args.json:
        print(json.dumps({"artifact": newest, "age_min": round(age, 1),
                          "checked": len(rows), "open": open_ids, "rows": rows}, indent=2))
    else:
        print(f"CONSOLE DIVERGENCES — {os.path.basename(os.path.dirname(newest))} "
              f"({age:.0f} min old), {len(rows)} checked")
        for r in rows:
            print(f"  {r['verdict']:<12} [{r['evidence']:<18}] {r['id']:<40} {r['detail'][:96]}")
        print(f"\n  {len(open_ids)} open: {', '.join(open_ids) or 'none'}")
        if not args.served_url:
            print("  NOTE: no --served-url, so the two independently-assertable items were "
                  "RELAYED, not measured. A relayed verdict is not a second observation.")
    return 1 if open_ids else 0


if __name__ == "__main__":
    sys.exit(main())
