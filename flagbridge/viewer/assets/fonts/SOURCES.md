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
