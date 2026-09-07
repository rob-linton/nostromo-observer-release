# Self-hosted fonts — provenance

Fetched **2026-09-06** from Google Fonts (latin subset, variable-weight files) so the
Flag Bridge console ships its display/body faces **inside the binary** (rust-embed)
and makes **no third-party request** on a private-link ops console — UX spec
§9.4 item 7 and §9.5 *"self-contained and reachable from anywhere the fleet is"*.

**Source stylesheet** (fetched with a modern-browser `User-Agent` so Google returns
woff2 rather than ttf):

    https://fonts.googleapis.com/css2?family=Antonio:wght@400;500;600;700&family=Inter:wght@400;500;600&display=swap

Google serves these families as **variable fonts**: the latin-subset file for a
family is ONE woff2 that covers every requested weight — the css2 output cites the
*identical* URL for Antonio 400/500/600/700 and for Inter 400/500/600.
`../fonts.css` therefore declares one `@font-face` per requested weight, each
pointing at that family's single latin file, mirroring the css2 exactly.

| file | family / weights (latin) | source URL | bytes | sha256 |
|---|---|---|---|---|
| `antonio-latin.woff2` | Antonio 400, 500, 600, 700 | https://fonts.gstatic.com/s/antonio/v22/gNMEW3NwSYq_9WD3yHQiFQ.woff2 | 26592 | `82661feca9e5b933308629a630caa991566250273379a213b6af257fbdfaa71a` |
| `inter-latin.woff2` | Inter 400, 500, 600 | https://fonts.gstatic.com/s/inter/v20/UcC73FwrK3iLTeHuS_nVMrMxCp50SjIa1ZL7.woff2 | 48256 | `3100e775e8616cd2611beecfa23a4263d7037586789b43f035236a2e6fbd4c62` |

**Licences.** Both fonts are under the SIL Open Font License 1.1:

- `OFL-Antonio.txt` — Copyright 2013 The Antonio Project Authors, fetched verbatim from
  https://github.com/google/fonts/blob/main/ofl/antonio/OFL.txt
- `OFL-Inter.txt` — Copyright 2020 The Inter Project Authors, fetched verbatim from
  https://github.com/google/fonts/blob/main/ofl/inter/OFL.txt

**Verify a file:** `sha256sum antonio-latin.woff2` must match the table above; each
file starts with the woff2 magic bytes `wOF2` (`head -c4`). The served-surface test
`test/served_login.test.mjs` asserts both properties for every file `fonts.css`
references, so a truncated or substituted font fails the suite.

## Added 2026-09-07 — the DATA face, and the CRT display face

The operator reported the deployed console reading as **much less legible than the mockup**. Three
mechanical causes, all confirmed from the files:

1. **IBM Plex Mono was never shipped.** The mockup loads four Google faces; this directory held two.
2. **The stack order made it unwinnable anyway.** `body` was
   `font-family: ui-monospace,'IBM Plex Mono',Menlo,monospace` — `ui-monospace` is first and always
   resolves, so Plex could not be selected even once shipped. The named face now leads every stack.
3. **`--font-data` was undefined.** All seven uses were `var(--font-data, ui-monospace, monospace)` —
   valid CSS with a fallback, so nothing ever errored and the design's data face was simply never
   selected. It is now defined in the base `:root` and under LCARS.

Fetched the same way as the two above (css2 with a modern-browser `User-Agent`, latin subset).
**Unlike Antonio and Inter, IBM Plex Mono is NOT a variable font on Google Fonts** — each weight is
its own file, so the three below are three distinct woff2. Weight 500 is deliberately not shipped:
the console asks the data face for 400, 600 (`.tlog b`) and 700 (the bare `<b>` figures) only.

| file | family / weight (latin) | source URL | bytes | sha256 |
|---|---|---|---|---|
| `ibm-plex-mono-400-latin.woff2` | IBM Plex Mono 400 | https://fonts.gstatic.com/s/ibmplexmono/v20/-F63fjptAgt5VM-kVkqdyU8n1i8q1w.woff2 | 14708 | `08949f728dc52d528e69b1667d15c89a5686a4ee9a296ff90983985f99c380f7` |
| `ibm-plex-mono-600-latin.woff2` | IBM Plex Mono 600 | https://fonts.gstatic.com/s/ibmplexmono/v20/-F6qfjptAgt5VM-kVkqdyU8n3vAOwlBFgg.woff2 | 15620 | `0d1f0b8d0722224e32e9f28261bdc86c79115be73444ae5eceb73976a1bcdf83` |
| `ibm-plex-mono-700-latin.woff2` | IBM Plex Mono 700 | https://fonts.gstatic.com/s/ibmplexmono/v20/-F6qfjptAgt5VM-kVkqdyU8n3pQPwlBFgg.woff2 | 14908 | `4f84d86cfd060f4ded334358ff8a4c81d4db2ed5addd568359d693f44a87765a` |
| `silkscreen-400-latin.woff2` | Silkscreen 400 | https://fonts.gstatic.com/s/silkscreen/v6/m8JXjfVPf62XiF7kO-i9YLNlaw.woff2 | 8404 | `e6c72ea4702249202bcdd79d3343057e4e25ef1f04e3fcffd8602ab53b40b4cc` |
| `silkscreen-700-latin.woff2` | Silkscreen 700 | https://fonts.gstatic.com/s/silkscreen/v6/m8JUjfVPf62XiF7kO-i9aAhAfmyi2A.woff2 | 7524 | `5741b7f01a127f40ed70281fa2f686e8fc2cfe241930a120e4d1a1cebe78f995` |

**Silkscreen** is the **CRT** theme's display face in the mockup; LCARS uses Antonio and is
unaffected. Shipped rather than substituted, so the crt theme is not quietly rendering a different
design from the one drawn. It is scoped to `:root[data-theme="crt"]` — the light and dark themes are
left alone, because a pixel face is a strong choice the design does not ask for there.

**Licences.** Both are SIL Open Font License 1.1:

- `OFL-IBMPlexMono.txt` — Copyright 2017 IBM Corp. with Reserved Font Name "Plex", fetched verbatim
  from https://raw.githubusercontent.com/google/fonts/main/ofl/ibmplexmono/OFL.txt
- `OFL-Silkscreen.txt` — Copyright 2001 The Silkscreen Project Authors, fetched verbatim from
  https://raw.githubusercontent.com/google/fonts/main/ofl/silkscreen/OFL.txt

## `nostromo-flag-icons.woff2` — the UI's 32 symbol glyphs

**Why it exists.** The console renders 12 glyphs above U+2000 — `⎋ ▚ ▥ ▦ ▸ ◈ ◱ ⚑ ⚓ ⚙ ✓ ✕` — and
**not one of the four latin faces contains any of them**. Measured from the files, not assumed:
`antonio-latin.woff2`'s cmap holds 220 codepoints and stops at U+2215; inter, plex and silkscreen
cover 0 of the 12 likewise. A glyph a font does not have cannot be served by it, so the browser
substituted whatever the *client machine* offered, mid-string, inside otherwise-100%-Antonio text.
On this box that was DejaVu Sans — which does not itself contain `⎋ U+238B` (11/12), so that one
glyph fell through further still. Self-hosting them makes the result identical on every machine,
which is the same reason every other face here is self-hosted.

| file | glyphs | source | bytes | sha256 |
| --- | --- | --- | --- | --- |
| `nostromo-flag-icons.woff2` | the 12 UI symbols | `/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf` (Debian `fonts-dejavu-mono`), subsetted + renamed | 4436 | `0769fe0f8c4f0b058b52a1fff0c179980e14a2f97ed285d7aad6bf8de755bdf1` |

Regenerate and verify:

```
sha256sum flagbridge/viewer/assets/fonts/nostromo-flag-icons.woff2
```

Unlike the five Google faces above, the source is a LOCAL system font, so the `source` column names
the package path rather than a URL — there is no upstream fetch to re-run. The sha256 is of the
SUBSET this repo ships, not of DejaVuSansMono.ttf.

**Provenance.** Subsetted from **DejaVu Sans Mono** (`/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf`,
the only face on the build box covering all 12) to exactly those codepoints — 4436 bytes, cmap
contains the 12 and nothing else. Rebuild with `fontTools.subset` over that codepoint list.

**Extended 2026-09-07 to the FULL rendered symbol set (S-font, "fonts still janky").** The 12
was an undercount: an enumeration of every non-ASCII codepoint the served page renders found
**21 more** symbols above the latin range that no @font-face covered (`← → ↩ ↳ ⇊ ⇥ ≤ ≥ ⌁ ⏎ ␣
▤ ▶ ◀ ◂ ○ ● ◤ ✎ ⤓ 🔒`), so the browser substituted a system face mid-string. The icon font now
covers all **32 BMP symbols** the UI renders. DejaVuSansMono has 31; the 32nd, `U+2913 ⤓`, is
taken from DejaVuSerif and MERGED in. `U+1F512 🔒` is deliberately excluded — it is a colour
EMOJI with no local text font, rendered by the OS emoji font by design. Reproducible build:
`python3 bin/build-flag-icons.py <out.woff2>` (fonttools + brotli). The declared `unicode-range`
on every icon `@font-face` in `fonts.css` lists exactly these 32 codepoints.


**Renamed on purpose.** The internal family is `NOSTROMO Flag Icons`, not DejaVu: the Bitstream Vera
licence requires that a modified font not ship under the original names. Licence shipped verbatim as
`LICENSE-DejaVu.txt`. It is *not* OFL, unlike the other four here.

**The `font-weight` on each `@font-face` is load-bearing** — it must match the weight its host family
already declares. Chrome buckets a family's faces by weight *before* applying `unicode-range`, so an
icon face declared at `100 900` beside Antonio's latin face at `100 700` was never consulted at all
(while `document.fonts.check('12px Antonio','▥')` returned true throughout). Hence one rule per
declared weight: Plex Mono and Silkscreen ship static weights, so they get one each. If a family's
weights change in fonts.css, change them here too or the icons silently regress to a system face.
