#!/usr/bin/env bash
# Operator 2026-09-07, with a screenshot of the rail:
#   "you can remove these UX items from the left sidepanel, they dont really do anything, and replace
#    them with each ship that is docked (with the Home at the top showing all ships in the overview
#    panel). at least this gives a good quick way to see a ships bridge. You could also all a red
#    circle with the number of unread questions against the side bar items."
#
# They are right that the four pills do nothing meaningful: index.html:1442-1445 are four hardcoded
# <a href="#fleetview|#questionsview|#drillview|#dockview"> anchors that scroll a single page.
# The ask is to make the rail a SHIP SWITCHER driven by live data.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
V="$R/flagbridge/viewer/index.html"; J="$R/flagbridge/viewer/assets/app.js"
for f in "$V" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail=0

# 1. The four dead section anchors are gone.
dead=$(grep -cE '<a class="lc-pill[^>]*href="#(fleetview|questionsview|drillview|dockview)"' "$V" || true)
[ "$dead" = 0 ] || { echo "FAIL: $dead hardcoded section-anchor pill(s) remain in the rail (#fleetview/#questionsview/#drillview/#dockview)"; fail=1; }

# 2. The rail is BUILT FROM THE SHIP LIST, not re-hardcoded with ship names. A rail written by hand
#    would satisfy "entries exist" while never updating when a ship docks or leaves.
grep -qE '(lcars-rail|lc-rail|railships)[^\n]{0,200}(innerHTML|append|map\()|render(Rail|Ships)' "$J" \
  || { echo "FAIL: nothing in app.js builds the rail from data — a hand-written rail cannot follow ships docking or leaving"; fail=1; }

# 3. HOME is first and shows the overview.
grep -qiE 'lc-pill[^>]*>\s*HOME|id="railhome"' "$V" "$J" \
  || { echo "FAIL: no HOME entry in the rail"; fail=1; }

# 4. A ship entry SELECTS that ship's bridge — it must do more than scroll.
grep -qE 'railship|data-ship[^\n]{0,80}(click|selectShip)|selectShip\(' "$J" \
  || { echo "FAIL: rail ship entries do not select a ship's bridge — that is the whole point of the change"; fail=1; }

# 5. The red circular unread badge, on the rail. Reuse the idiom already shipped for #inboxcount
#    (border-radius:999px on --badge-red with white text) rather than inventing a second.
badge=$(grep -oE '[^{}]*rail[A-Za-z-]*(badge|unread|count)[^{}]*\{[^}]*\}' "$V" | tr -d '\n')
if [ -z "$badge" ]; then
  echo "FAIL: no rail unread-badge rule found"; fail=1
else
  printf '%s' "$badge" | grep -qE 'border-radius:\s*(50%|999|9999)' || { echo "FAIL: the rail unread badge is not circular"; fail=1; }
  printf '%s' "$badge" | grep -qiE 'background(-color)?:[^;]*(red|--badge-red)'  || { echo "FAIL: the rail unread badge is not red"; fail=1; }
fi
# and it must be written from a COUNT, never a literal
grep -qE '(rail[A-Za-z]*)[^\n]{0,90}(textContent|innerText)[^\n]{0,40}(open|unread|count)|(open|unread)[^\n]{0,60}rail' "$J" \
  || { echo "FAIL: the rail badge number is never written from data — a literal passes a presence test forever"; fail=1; }

# 6. NON-VACUITY: the rail must still exist with its SETTINGS/LOG OUT pills, so this cannot pass by
#    deleting the rail outright.
grep -qE 'id="lcars-rail"' "$V" || { echo "FAIL: VACUOUS — the rail itself is gone"; fail=1; }
grep -qE 'id="railsettings"' "$V" && grep -qE 'id="raillogout"' "$V" \
  || { echo "FAIL: VACUOUS — SETTINGS/LOG OUT were removed with the section pills; only the four dead anchors were in scope"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: the rail is a data-driven ship switcher with HOME first and red unread badges"
exit $fail
