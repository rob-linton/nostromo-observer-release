# S4.6 — MSRV check for the TLS/crypto dependencies (H9/H2)

**Question (§5 S4.6):** do the TLS/crypto deps the bridge + flagbridge pulled in
for H9 (bridge TLS) / H2 (console identity) have an MSRV higher than the
toolchain this repo builds on — i.e. does the workspace need `rust-version` set
and/or `resolver = "3"` (MSRV-aware) to keep `cargo build --locked` green?

**Answer: NO action needed.** Every TLS/crypto dep's MSRV is comfortably below
the pinned toolchain (max = `hyper-rustls` 1.85, then `axum-server` 1.82; the
toolchain is 1.96.0). `cargo build --locked` is green on that toolchain. No
`rust-version` and no `resolver = "3"` change is required.

## Toolchain the repo builds on
- No `rust-toolchain.toml` and no CI toolchain pin exist in the repo, so the
  build uses the **installed** toolchain. On this dev box / fleet AMI (Ubuntu
  24.04, per CLAUDE.md the byte-for-byte fleet target) that is:
  `rustc 1.96.0 (ac68faa20 2026-05-25)`.
- Evidence, grounded not remembered: `cargo build --locked` in `bridge/` on
  `rustc 1.96.0` → `Finished dev … in 5.34s`, exit 0 (2026-09-06).

## Findings — MSRV per crate (from ACTUAL crate metadata, `~/.cargo/registry/src/…/<crate>/Cargo.toml` `rust-version`)

Bridge (`bridge/Cargo.lock`) — H9 TLS + H2 identity tree:

| Crate | Locked version | MSRV (rust-version) | Pinned toolchain | Verdict |
|---|---|---|---|---|
| axum-server | 0.8.0 | 1.82 | 1.96.0 | OK |
| hyper-rustls | 0.27.9 | **1.85** (highest) | 1.96.0 | OK |
| tokio-rustls | 0.26.4 | 1.71 | 1.96.0 | OK |
| rustls | 0.23.41 | 1.71 | 1.96.0 | OK |
| rustls-webpki | 0.103.13 | 1.71 | 1.96.0 | OK |
| rustls-pki-types | 1.14.1 | 1.60 | 1.96.0 | OK |
| ring | 0.17.14 | 1.66.0 | 1.96.0 | OK |
| rcgen (dev-dep) | 0.13.2 | none declared | 1.96.0 | OK (no MSRV floor) |
| yasna (via rcgen) | 0.5.2 | none declared | 1.96.0 | OK (no MSRV floor) |

Flagbridge (`flagbridge/Cargo.lock`) — the console's own TLS tree (H9/H2) pulls
the same crates at the same major/minor (`axum-server 0.8.0`, `tokio-rustls 0.26`,
`rustls 0.23.43` — a patch newer than the bridge's `0.23.41` because the two are
separate workspaces/lockfiles; same MSRV floor 1.71, `rcgen 0.13.2`). Same
verdict: every MSRV ≤ 1.96.0.

## Conclusion
- The binding MSRV constraint across the TLS/crypto tree is **1.85** (`hyper-rustls`),
  set by `axum-server` (1.82) and `hyper-rustls` (1.85). Both are **≤ the pinned
  1.96.0** toolchain, with ~11 minor-version headroom.
- `cargo build --locked` therefore resolves and compiles the committed lockfile on
  the pinned toolchain with no MSRV error (confirmed by the build above, and by the
  already-landed S4.2-TLS #257 and the flagbridge S5.x PRs, all green on 1.96.0).
- **`resolver = "3"` is NOT needed:** the MSRV-aware resolver only matters when a
  dep's MSRV *exceeds* the toolchain and a compatible older version must be picked.
  No dep here exceeds 1.96.0, so the default resolver already picks a buildable set.
- **`rust-version` on the workspace is NOT required** to keep `--locked` green.

## Remediation applied
**None** — no `Cargo.toml`/`Cargo.lock` change. This is a doc-only S4.6 artifact.

## Aside (not an S4.6 action, a reproducibility note for the operator)
There is no `rust-toolchain.toml` pin, so `--locked` builds track whatever
toolchain is installed. That is fine today (1.96.0 ≫ every dep's MSRV), but the
day a new TLS dep bumps its MSRV above the installed toolchain, the failure would
surface only at build time. A one-line `rust-toolchain.toml` (`[toolchain]
channel = "1.96"`) would make the toolchain floor explicit and catch such a bump
deterministically. Optional; out of scope for this MSRV check.
