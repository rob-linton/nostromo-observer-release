# Flag Bridge console — design source of truth (mockups ↔ spec ↔ live)

**Status 2026-09-06.** The two mockups here are kept **at parity with what shipped** and carry the
**P1–P4 targets** the live console does not render yet, so the crew builds to them and the
controller's Chrome-MCP gate (spec §8) has one place to compare against.

| file | what it is |
|---|---|
| `flag-bridge-console-lcars-mockup.html` | **Primary.** The LCARS skin (operator-approved look) with the three layout tiers, the `auto` sweep row, the six-pill rail, the interleaved single column, the designed empty states, and every P1–P4 target. Also carries the CRT skin for the token swap (`◱ THEME`). |
| `flag-bridge-console-mockup.html` | **Base (CRT).** The same information architecture and the theme-INDEPENDENT rules (interleave, phone rules, empties, P1–P4 card/drill/inbox/footer targets) **without** the LCARS elbow chrome. |
| `flag-bridge-console-ux-spec-2026-09-06.md` | The review + spec the phases below cite (§ numbers). |
| `lcars-design-spec.json` | The token contract + LCARS foundations (palette, type, components). |

**Open either mockup from disk.** `?state=empty` (or the `◱ STATE` pill) renders the designed empty
states; the populated fleet is the default. Both are design artifacts: they load their faces from
Google Fonts — the **served** console self-hosts the same faces from the binary (`/assets/fonts.css`,
#326); never copy a mockup `<link>` into `index.html`.

## Phases (spec §9.6) — who, and where it stands

| Phase | Crew | Status |
|---|---|---|
| **P0** responsive tiers · sweep row `auto` · interleave · rail band + SETTINGS/LOG OUT pills · 0-ships hero · empties · single chip | w4 | **shipped #325** (three V-refinements still open, see gap list: V3/V4/V6) |
| **P1** keyed poll reconcile · derived liveness badge · `api()` error contract · answer states + confirm · ranking-shape (V10) + attention groups · UNIDENTIFIED rendering · rail current-section observer | w4 | in flight (`w4/p0.1-amendments-p1`) |
| **P1-server** undock · normalised ship shape · 404 JSON · 401 → `?reason=expired&next=` | w2 | in flight (client half of the login redirect shipped #326) |
| **P4-assets** self-hosted Antonio/Inter · themed + responsive `login.html` | cso-w6 | **shipped #326** |
| **P2** populated states + reach: title/favicon badge · inbox cap 5 + "+N more" · dark/stale "last known · age" · NO_PLAN notice · terminal reconnect · undock UI | w4 or cso-w6 after P1 | backlog |
| **P3** a11y: landmarks · `inert` focus trap · focus ring on orange · contrast · 44px everywhere · status not colour-only · reduced motion | any free crew after P2 | backlog |
| **P4** fidelity: rail pills in 4 roles + selected · sweep THEME/INBOX pills · status pill + segmented DoD + `fresh` + 14px stripe · drill cascade + LIVE FEED tab · ANSWER ALL · footer STARDATE + ● ONLINE · mono data face | after P3 | backlog |

## The map — spec section ↔ mockup element ↔ live selector (`flagbridge/viewer/index.html` @ main source-revision-0391) ↔ phase

Live selectors are what the CSS/DOM on `main` uses today; "—" means the live console has no
element for it yet (that is the gap). LCARS-mockup / base-mockup selectors are given where they differ.

| Spec | Mockup element (LCARS · base) | Live selector | Phase |
|---|---|---|---|
| §3.1 R1 sweep row is `auto`, never a fixed track | `.app{grid-template-rows:auto 1fr auto}` + `.sweep{min-height:var(--sweep-h);flex-wrap:wrap}` · `.cmdbar` (flex, wraps) | `[data-theme=lcars] body{grid-template-rows:auto 1fr auto}` + `.cmdbar{min-height:var(--sweep-h);row-gap:6px}` (`:251-252`) | P0 ✅ |
| §3 desktop ≥1181 two columns | `.main{grid-template-columns:1.62fr 1fr}` · `main.workspace` | `main.workspace{grid-template-columns:1.62fr 1fr}` (`:90`) | P0 ✅ |
| §3 compact 901–1180 rail 96 / elbow 32 / brand hidden | `@media (min-width:901px) and (max-width:1180px)` on `:root[data-theme=lcars]`, `.pill`, `.rail .brand` | same query (`:288-292`) on `--rail-w:96px;--elbow:32px`, `.lc-pill`, `.lc-brand` | P0 ✅ |
| §3.2 R5 interleaved single column ≤1180 (theme-independent) | `@media (max-width:1180px){.main .col{display:contents}}` + `#fleetview{order:1} #questionsview{order:2} #drillview{order:3} #dockview{order:4} #rosterview{order:5}` (both mockups) | same rule on `main.workspace .col` (`:94-98`) | P0 ✅ |
| §3.3 R2 narrow ≤900: one column `sweep/rail/main/foot`, rail = sticky horizontal pill band, caps/grow/brand hidden, 44px pills, `.ix` hidden | `@media (max-width:900px)` on `.app`, `.rail`, `.pill`, `.sweep`, `.footer .sub` | same query (`:295-307`) on `body`, `#lcars-rail`, `.lc-pill`, `.cmdbar`, `#lcars-foot .sub` | P0 ✅ |
| §3.3 phone ≤700: chip labels hidden, tier hidden, one-column wall, tighter main | `.sweep .chip .lbl` / `.cmdbar .chip .lbl`, `.tag` / `.wordmark .tier`, `.wall` / `.fleet-wall`, `.main` / `main.workspace` | `.cmdbar .chip .lbl`, `.wordmark .tier`, `.fleet-wall`, `main.workspace` (`:308-315`) | P0 ✅ |
| §3 / §3.4 rail: `cap · FLEET 01 · INBOX 02 · SHIP 03 · DOCK 04 · grow · SETTINGS 88 · LOG OUT 99 · brand · cap` | `.rail#lcars-rail .cap .pill.p1/.p2/.p4 .ix .grow .brand #railsettings #raillogout` | `#lcars-rail .lc-cap .lc-pill.p1/.p2/.p4 .ix .lc-grow .lc-brand #railsettings #raillogout` (`:422-435`) | P0 ✅ |
| §3.4 I4 rail current-section state | `.pill.sel` + `IntersectionObserver` → `aria-current` (LCARS mockup script) | `.lc-pill.sel` CSS (`:283`); observer | P1 |
| §3.4 sweep = status only (SETTINGS/LOG OUT hidden in the LCARS sweep) | `.sweep` carries wordmark · chips · ⚑ · ● ONLINE (the `◱ THEME` / `◱ STATE` pills are mockup-only) | `[data-theme=lcars] .cmdbar #settingsbtn,#logout{display:none}` (`:286`) | P0 ✅ |
| §4.1 zero-ships hero inside `#wall` (eyebrow · lede · steps 01/02/03 · `bin/nostromo-dock.sh mint` + copy · ⚓ DOCK A SHIP) | `.wall-empty.panel.eo .eyebrow .lede .steps .n code .copy .hint .primary#emptydock` | `.wall-empty .lede .steps .n code .copy .primary` (`:321-328`) + `#emptydock` | P0 ✅ |
| §4.1 single `NO SHIPS DOCKED` chip at zero ships | `.chips.eo .chip` / `.fleet-chips.eo .chip` | `#fleetchips` (rendered by app.js) | P0 ✅ |
| §4.2 drill `SHIP · NONE SELECTED` (dot dark) + one `.feedempty` line, content-height | `#drillview .ph.eo` + `.pb.eo .feedempty` · `.panel-h.eo` + `.panel-b.eo` | `#drilldot`/`#drilltitle` + `.feedempty`; `.panel{min-height:0}` (`:320`) | P0 ✅ |
| §4.3 inbox empty line | `.qempty.eo .qflag` | `.qempty .qflag` (`:329-330`) | P0 ✅ |
| §4.4 roster empty + "no traffic yet" | `#rosterview ul.eo li.feedempty` + `.buslog.eo` | `li.feedempty` (`:331`) + `#buslog` | P0 ✅ |
| §9.1 V3 `.lc-grow` 40vh safety cap | `.rail .grow{max-height:40vh}` | `.lc-grow` (`:267`) — no cap yet | P0 (open) |
| §9.1 V4 dock inputs `width:100%;min-width:0` | `.dock input{width:100%}` | `form.dock input` (`:198`) — unconstrained | P0 (open) |
| §9.1 V6 `100dvh` + page scroll ≤900 (no nested pane) | `.app{min-height:100vh;min-height:100dvh}`; `.main` has no `overflow:auto` | `body{min-height:100vh}` (`:251`) + `main.workspace{overflow:auto}` (`:259`) | P0 (open) |
| §5 / C2 derived liveness badge `LIVE` · `STALE · n s` · `LINK LOST` | `.linkb.live / .stale / .lost` in `.ship .foot` (PARKER shows LINK LOST) | `.ship .foot` "● fresh" / "DARK" text (`:124`) | P1 |
| §9.1 V9 / P1 `UNIDENTIFIED · <id6>` card, "awaiting first XO report" | `.ship.unident .call .id6` + `.mission` + `.state-tag.none` | `.ship .call` shows `ip:port`; `.notrep` "XO not reported yet" (`:125`) | P1 |
| §9.1 V10 labelled attention groups (NEEDS YOU / RUNNING / DARK) | — (ordering only; wall sorts attention-first) | `renderFleet` → `rankFleet` (shape mismatch) | P1 |
| P2 dark/stale "last known · age" | `.ship.dark .foot` "last known · 2h 10m ago" | `.ship.dark .foot` "DARK · login@host" | P2 |
| P2 inbox cap 5 + "+N more" dense strip | `.qmore .qm-h .qm-row` after the full cards | `#qlist` renders every card | P2 |
| §6 / P3 44px targets at every width, focus ring, status not colour-only | `min-height:44px` ≤900; every badge carries a text label | `min-height:44px` ≤900 only (`:306`) | P3 |
| P4 14px status stripe | `.ship{grid-template-columns:14px 1fr} .stripe` · `.ship{border-left:14px solid}` | `.ship{border-left:3px solid}` (`:104`) | P4 |
| P4 status pill | `.state-tag.online/.active/.stale/.dark/.none` | — | P4 |
| P4 segmented DoD meter | `.meter .seg(.on) .lab` | `.dodbar i` continuous (`:120-121`) | P4 |
| P4 `fresh` in the metrics row | `.metrics` `fresh <b>6s</b>` | freshness lives in `.ship .foot` | P4 |
| P4 drill cascade `ROSTER · N NODES` / `BUS THROUGHPUT` / `TRAFFIC` + `LIVE FEED` tab | `.drill .well .wtab` + `.cascade .casc-h .crow .barmeter .tlog` · `.terminal-wrap .term .tbar .live` + `.cascade` | `#drillfeeds .feeds .feed` (ACTIVITY / TRAFFIC·BUS) + `.shipbar` (`:141-170`) | P4 |
| P4 inbox `ANSWER ALL` + filled header | `.inbox-head .answerall` | — | P4 |
| P4 footer `STARDATE` + `● ONLINE` | `.footer#lcars-foot .stardate .online` · `footer.credit .stardate .online` | `#lcars-foot` "NOSTROMO FLAG BRIDGE · FLEET CONSOLE · LCARS" (`:436`); `footer.credit` (`:410`) | P4 |
| P4 sweep `THEME` / `INBOX` pills | `.sw-pill` (`◱ THEME · LCARS` is a mockup control today) | `.pill-btn` ● online only | P4 |
| §9.4 item 7 self-hosted fonts | (mockups load Google Fonts by design) | `/assets/fonts.css` + `/assets/fonts/*.woff2` | P4-assets ✅ #326 |
| §9.4 item 10 themed + responsive login, session-expired, `next=` | — (login has no mockup; it mirrors `index.html`'s token block) | `login.html` | P4-assets ✅ #326 (server half: P1-server) |
| §5.1 keyed poll reconcile (I1) | — (behaviour) | `app.js` | P1 |
| SETTINGS as a modal | — | `#settingsview.modal` (`:215-225`) | P0 ✅ |

## Measured breakpoints (CSS px)

| Tier | Width | What changes |
|---|---|---|
| Desktop | ≥ 1181 | two columns `1.62fr 1fr`; rail 120 · elbow 44 · sweep ≥56 · foot 40; brand shown |
| Compact | 901 – 1180 | **one column, interleaved** Wall → Inbox → Ship → Dock → Fleet Link; rail 96 · elbow 32; pill 12px; brand hidden |
| Narrow | ≤ 900 | one column `sweep / rail / main / foot`; rail = **sticky horizontal pill band** (no caps/grow/brand, `.ix` hidden, 44px pills); sweep 48 · foot 34; foot `.sub` hidden |
| Phone | ≤ 700 | chip labels hidden (dot + number), tier badge hidden, wall one column, main padding 10px, 12px text floor |

The controller's gate (spec §8) shoots **1680 / 1180 / 900 / 625 / 390** × empty / populated × lcars / crt;
evidence lives in `reports/orchestrator/ux-review-2026-09-06/after-<width>-<state>-<theme>.png`.

**Zoom note.** The gate widths are **CSS px**. Chrome at 80 % zoom reports `1.25×` — a 1680 px window is
**2100 CSS px** and a 1180 px window is 1475 CSS px, so it sits in the *desktop* tier, not compact. The
evidence pair `after-1180-empty-lcars.png` (window px at 80 %) vs `after-1180css-empty-lcars.png` (true
1180 CSS px) shows the difference; measure with `window.innerWidth`, not the window chrome.

## Future (not built; deliberately absent from the rail)

`SLOTS` and `LAYOUT` rail pills appeared in the first LCARS mockup as placeholders for the term's
fleet-slots dialog and layout presets. Neither is a console feature (they are term-window features the
plan lists as not remotely reachable in v1), so the rail carries the six pills that shipped. If either
becomes a console surface, add it as a `.pill.p3` between DOCK and the grow, numbered 05/06.
