//! Make cargo aware that `viewer/` is an input to this crate.
//!
//! `server.rs` embeds the console viewer with `#[derive(rust_embed::RustEmbed)]
//! #[folder = "viewer/"]`, and in a release build (`cfg(not(debug_assertions))`) those
//! bytes are compiled INTO the binary. A proc macro cannot emit `cargo:` directives, so
//! without this script cargo's only knowledge of `viewer/` comes from the `include_bytes!`
//! calls rust-embed generates for each file it found AT THE LAST COMPILE.
//!
//! That covers less than it appears to. Measured on this tree, release profile:
//!
//!   * EDIT an existing viewer file  -> cargo DOES rebuild. The generated
//!     `include_bytes!("<abs path>")` is recorded in rustc's dep-info, so the changed
//!     content is seen. (This half was already fine; an earlier note of mine claimed
//!     otherwise and was wrong.)
//!   * ADD / DELETE / RENAME a viewer file -> cargo does NOT rebuild, and the new file is
//!     ABSENT from the binary. Nothing records the directory LISTING as an input, so no
//!     `include_bytes!` path has changed and the fingerprint still matches. An incremental
//!     release build finishes in ~0.15 s having done nothing, and the console then 404s the
//!     asset at runtime while the binary looks freshly built.
//!
//! The second case is the deploy hazard: ship a new viewer module, build release, install,
//! and the console silently lacks it.
//!
//! WHAT IS EMITTED, and why both kinds:
//!
//!   * one line per DIRECTORY, recursively — a directory's mtime changes when an entry is
//!     added, removed or renamed inside it, which is the only signal that catches the case
//!     above. This is the load-bearing half.
//!   * one line per FILE — content edits. Already covered by rust-embed's `include_bytes!`
//!     today, but stated explicitly so the guarantee does not silently depend on an
//!     implementation detail of a third-party macro that could stop generating them.
//!
//! Directories are walked RECURSIVELY rather than emitting a single line for `viewer/`.
//! A lone `rerun-if-changed=viewer` is not dependable for edits nested inside it, and this
//! tree nests three levels (`viewer/assets/fonts/`, `viewer/tools/`, `viewer/test/`) — the
//! same nested-directory shape that already produced a bug in the gate's own asset walker.

use std::path::Path;

fn main() {
    let viewer = Path::new(&std::env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR")).join("viewer");
    if !viewer.is_dir() {
        // Not fatal: the crate still compiles, and rust-embed will fail loudly itself.
        println!("cargo:warning=flagbridge/build.rs: {} is not a directory — viewer changes will NOT trigger a rebuild", viewer.display());
        return;
    }
    watch(&viewer);
}

/// Emit `rerun-if-changed` for `dir`, every subdirectory beneath it, and every file within.
fn watch(dir: &Path) {
    // The directory itself FIRST: this is what catches an added/removed/renamed entry.
    println!("cargo:rerun-if-changed={}", dir.display());
    let entries = match std::fs::read_dir(dir) {
        Ok(e) => e,
        Err(e) => {
            println!("cargo:warning=flagbridge/build.rs: cannot read {}: {e}", dir.display());
            return;
        }
    };
    for entry in entries.flatten() {
        let path = entry.path();
        // `file_type()` does not follow symlinks; a symlinked directory is intentionally
        // treated as a leaf so a link cycle cannot make this walk diverge.
        match entry.file_type() {
            Ok(t) if t.is_dir() => watch(&path),
            _ => println!("cargo:rerun-if-changed={}", path.display()),
        }
    }
}
