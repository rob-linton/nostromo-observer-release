//! The frozen wire role values, centralized so the DoD-1 wire freeze covers the flagbridge
//! console crate the way `broker/src/registry.rs::Role::wire` covers the broker and the
//! serde/register-body tests cover Dart.
//!
//! The console is a **consumer** of the frozen wire value: it receives `role` as a `String`
//! from the ship's JSON, so it cannot route through `Role::wire` (there is no `Role` enum to
//! map from). The freeze net here is therefore the consumer analogue of the broker's seam:
//!   * ONE place holds the wire literals (`CONTROLLER` / `WORKER`), and every decode site
//!     delegates to [`is_controller`] instead of hand-rolling `== "controller"`;
//!   * the seam test [`tests`] PINS the wire values to `"controller"` / `"worker"` (so a
//!     rename to a display name fails the build), forbids a hand-rolled wire literal anywhere
//!     else in `src`, and pins the viewer's ONE display mapper (`roleDisplay`) + its decode
//!     sites so the wire value never drifts on the JS side either.
//!
//! NEVER rename a wire value to a display name (CLAUDE.md glossary): `controller` / `worker`
//! are the serialized wire values; `XO` / `Crew` are display-only (the viewer's `roleDisplay`).

/// The frozen wire value for the controller pane (display name: "XO"). **FROZEN** — the
/// serde pin in the broker + the Dart register-body test are the fleet-wide tripwire; this
/// const is its flagbridge anchor.
pub const CONTROLLER: &str = "controller";
/// The frozen wire value for a worker/crew pane (display name: "Crew"). **FROZEN.**
pub const WORKER: &str = "worker";

/// True if a wire role string is the controller. The ONE decode helper — every console call
/// site delegates here rather than hand-rolling `role == "controller"`, so the wire freeze
/// keeps covering them.
pub fn is_controller(role: &str) -> bool {
    role == CONTROLLER
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    /// (a) The wire values are FROZEN. Renaming either to a display name (e.g. `"XO"`) — the
    /// exact CLAUDE.md-glossary violation — fails here, the flagbridge analogue of the
    /// broker serde pin.
    #[test]
    fn wire_values_are_frozen() {
        assert_eq!(
            CONTROLLER, "controller",
            "wire value FROZEN — never rename it to the display name (XO)"
        );
        assert_eq!(
            WORKER, "worker",
            "wire value FROZEN — never rename it to the display name (Crew)"
        );
        // The display names must NEVER be the wire values.
        assert_ne!(CONTROLLER, "XO");
        assert_ne!(WORKER, "Crew");
    }

    /// (b) No hand-rolled wire-role literal anywhere in `flagbridge/src` outside this module:
    /// every production decode site must delegate to [`is_controller`]. Mirrors the broker's
    /// `no_hand_rolled_role_strings` intent for a consumer (a raw literal, not an enum arm).
    /// Test code (`#[cfg(test)]`, conventionally at end-of-file) and this module are exempt.
    #[test]
    fn no_hand_rolled_wire_role_literal_in_src() {
        let dir = Path::new("src"); // cargo runs tests with CWD = crate root
        let mut scanned = 0usize;
        let mut here_consts = 0usize;
        let mut offenders: Vec<String> = Vec::new();
        for entry in std::fs::read_dir(dir).expect("flagbridge/src must be readable") {
            let path = entry.expect("dir entry").path();
            if path.extension().and_then(|e| e.to_str()) != Some("rs") {
                continue;
            }
            let name = path.file_name().unwrap().to_string_lossy().to_string();
            let text = std::fs::read_to_string(&path).expect("source file");
            scanned += 1;
            // Production is everything before the first `#[cfg(test)]` (tests live at EOF in
            // this crate); the fixtures below it construct panes with role strings by design.
            let cutoff = text
                .lines()
                .position(|l| l.trim_start().starts_with("#[cfg(test)]"))
                .unwrap_or(usize::MAX);
            for (i, line) in text.lines().enumerate() {
                if i >= cutoff {
                    break;
                }
                let t = line.trim_start();
                if t.starts_with("//") {
                    continue; // prose, not code
                }
                let has_literal = t.contains("\"controller\"") || t.contains("\"worker\"");
                if !has_literal {
                    continue;
                }
                if name == "role.rs" {
                    here_consts += 1; // the canonical consts live here
                } else {
                    offenders.push(format!("{name}:{}: {}", i + 1, t));
                }
            }
        }
        assert!(
            scanned >= 10,
            "non-vacuity: the scan must see the crate ({scanned} files)"
        );
        assert!(
            here_consts >= 2,
            "non-vacuity: role.rs must hold the two canonical wire consts ({here_consts} found)"
        );
        assert!(
            offenders.is_empty(),
            "a wire-role literal was hand-rolled outside `role::{{CONTROLLER,WORKER}}`; route \
             it through `role::is_controller()` so the DoD-1 wire freeze keeps covering it:\n{}",
            offenders.join("\n")
        );
    }

    /// The viewer source (CWD = crate root during `cargo test`).
    fn viewer_app_js() -> String {
        std::fs::read_to_string("viewer/assets/app.js").expect("viewer/assets/app.js readable")
    }

    /// (c) The ONE display mapper, pinned: `roleDisplay` maps the FROZEN wire values to the
    /// display names (`controller -> XO`, `worker -> Crew`). Renaming a wire value inside the
    /// mapper, or replacing the mapper, fails here. Whitespace-agnostic.
    #[test]
    fn viewer_role_display_is_the_frozen_mapper() {
        let js = viewer_app_js();
        assert!(
            js.contains("const roleDisplay"),
            "the ONE display mapper `roleDisplay` must exist in app.js"
        );
        let squished: String = js.chars().filter(|c| !c.is_whitespace()).collect();
        assert!(
            squished.contains(&format!("'{CONTROLLER}'?'XO'")),
            "roleDisplay must map the FROZEN wire value '{CONTROLLER}' -> 'XO' (wire freeze)"
        );
        assert!(
            squished.contains(&format!("'{WORKER}'?'Crew'")),
            "roleDisplay must map the FROZEN wire value '{WORKER}' -> 'Crew' (wire freeze)"
        );
    }

    /// (d) Every role DECODE site in the viewer compares against a FROZEN wire value, never a
    /// display name — the JS analogue of (b). Catches a `p.role === 'xo'` drift that would
    /// silently break a decode while `roleDisplay` still said `'controller'`.
    #[test]
    fn viewer_role_decodes_use_only_frozen_wire_values() {
        let js = viewer_app_js();
        let prefixes = [
            ".role === '",
            ".role !== '",
            "paneRole(paneId) === '",
            "paneRole(paneId) !== '",
        ];
        let mut found = 0usize;
        let mut offenders: Vec<String> = Vec::new();
        for pfx in prefixes {
            let mut from = 0usize;
            while let Some(rel) = js[from..].find(pfx) {
                let start = from + rel + pfx.len();
                let end = js[start..].find('\'').map(|e| start + e).unwrap_or(start);
                let token = &js[start..end];
                found += 1;
                if token != CONTROLLER && token != WORKER {
                    offenders.push(format!("{pfx}{token}'"));
                }
                from = end + 1;
            }
        }
        assert!(
            found >= 6,
            "non-vacuity: expected several viewer role decodes, found {found}"
        );
        assert!(
            offenders.is_empty(),
            "a viewer role decode compares against a non-frozen value (a display name used as \
             a wire value?); wire values are FROZEN to '{CONTROLLER}'/'{WORKER}':\n{}",
            offenders.join("\n")
        );
    }
}
