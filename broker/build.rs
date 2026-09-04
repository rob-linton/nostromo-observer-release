//! Stamp the broker binary with the current git short SHA at compile time
//! (MASTER_PLAN H1 / S2.1 — the identity + `/healthz` `version` field). Falls back
//! to `unknown` when git is unavailable (e.g. a source tarball or a sandbox with
//! no `.git`), so the build never fails on this.

use std::process::Command;

fn main() {
    // Re-run when HEAD moves (handles worktrees via `--git-path`), and when this
    // script changes.
    println!("cargo:rerun-if-changed=build.rs");
    if let Ok(out) = Command::new("git").args(["rev-parse", "--git-path", "HEAD"]).output() {
        if out.status.success() {
            let head = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if !head.is_empty() {
                println!("cargo:rerun-if-changed={head}");
            }
        }
    }

    let sha = Command::new("git")
        .args(["rev-parse", "--short=12", "HEAD"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "unknown".to_string());
    println!("cargo:rustc-env=BROKER_GIT_SHA={sha}");
}
