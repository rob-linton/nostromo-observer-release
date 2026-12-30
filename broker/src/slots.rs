//! The slot registry — the persisted set of allocated worker directories that
//! defines the fleet's *capacity*, independent of which workers are running
//! right now.
//!
//! A slot's identity is its absolute `cwd` — the same tasking match-key
//! `layout.rs` uses — so a slot survives broker bounces and pane reconnects
//! (a pane's UUIDv7 `pane_id` changes on reconnect; its cwd does not). The
//! *fill-state* of a slot (is a live worker bound to it this instant?) is
//! DERIVED from the registry at query time, never persisted — see
//! `fill_state`.
//!
//! Modeled on `layout.rs`: a small JSON store behind a `Mutex` in `AppState`,
//! atomic-rename writes, corrupt-file-treated-as-empty. Seeded by the launch
//! UI's slot picker (B2) and read by slot-aware planning (B6) so a spun-down
//! slot still counts toward the plan.

use crate::state::observer_term_dir;

use serde::{Deserialize, Serialize};
use std::io::Write;
use std::path::PathBuf;

/// One allocated worker slot. Identity = `cwd` (absolute path).
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Slot {
    /// Absolute worker directory — the slot's stable identity + tasking key.
    pub cwd: String,
    /// Display label (defaults to `basename(cwd)`); NOT part of identity.
    #[serde(default)]
    pub label: String,
}

/// The persisted slot table. `slots` order is the allocation order (kept stable
/// for the UI). Capacity = `slots.len()`.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct SlotStore {
    #[serde(default)]
    pub slots: Vec<Slot>,
}

impl SlotStore {
    /// Path to `slots.json` under the term runtime dir.
    pub fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("slots.json"))
    }

    /// Load the store, or a default (empty) one if the file is missing or
    /// unreadable. A corrupt file is treated as empty rather than fatal — slot
    /// state is convenience state, never worth crashing the broker over.
    pub fn load() -> Self {
        let Ok(path) = Self::path() else {
            return Self::default();
        };
        match std::fs::read_to_string(&path) {
            Ok(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("slots.json unreadable ({e}); starting empty");
                Self::default()
            }),
            Err(_) => Self::default(),
        }
    }

    /// Atomically persist: write to `slots.json.tmp`, fsync, rename over the
    /// target. Rename is atomic on the same filesystem, so a reader never sees a
    /// half-written file. Honors the broker's 0600 umask posture.
    pub fn save(&self) -> anyhow::Result<()> {
        let path = Self::path()?;
        let dir = path
            .parent()
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        std::fs::create_dir_all(&dir)?;
        let tmp = path.with_extension("json.tmp");
        let json = serde_json::to_string_pretty(self)?;
        {
            let mut opts = std::fs::OpenOptions::new();
            opts.write(true).create(true).truncate(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            let mut f = opts.open(&tmp)?;
            f.write_all(json.as_bytes())?;
            f.sync_all()?;
        }
        std::fs::rename(&tmp, &path)?;
        Ok(())
    }

    /// Number of allocated slots (the fleet's capacity).
    pub fn capacity(&self) -> usize {
        self.slots.len()
    }

    /// Whether a slot with this cwd is allocated (normalized comparison).
    #[cfg_attr(not(test), allow(dead_code))] // reserved: single-slot API (add/remove endpoints)
    pub fn contains(&self, cwd: &str) -> bool {
        let c = normalize_cwd(cwd);
        self.slots.iter().any(|s| s.cwd == c)
    }

    /// Replace the whole slot set with a normalized copy of `slots`: each cwd
    /// trimmed + trailing-slash-stripped, empties dropped, deduped by cwd
    /// (first wins), and a missing label filled from the basename. Allocation
    /// order is preserved.
    pub fn set(&mut self, slots: Vec<Slot>) {
        let mut out: Vec<Slot> = Vec::with_capacity(slots.len());
        for s in slots {
            let cwd = normalize_cwd(&s.cwd);
            if cwd.is_empty() || out.iter().any(|e| e.cwd == cwd) {
                continue;
            }
            let label = {
                let l = s.label.trim();
                if l.is_empty() {
                    basename(&cwd)
                } else {
                    l.to_string()
                }
            };
            out.push(Slot { cwd, label });
        }
        self.slots = out;
    }

    /// Add one slot if not already present. Returns true if it was added.
    #[cfg_attr(not(test), allow(dead_code))] // reserved: single-slot API (add/remove endpoints)
    pub fn add(&mut self, cwd: &str, label: Option<&str>) -> bool {
        let cwd = normalize_cwd(cwd);
        if cwd.is_empty() || self.slots.iter().any(|s| s.cwd == cwd) {
            return false;
        }
        let label = label
            .map(str::trim)
            .filter(|l| !l.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| basename(&cwd));
        self.slots.push(Slot { cwd, label });
        true
    }

    /// Remove a slot by cwd. Returns true if one was removed.
    #[cfg_attr(not(test), allow(dead_code))] // reserved: single-slot API (add/remove endpoints)
    pub fn remove(&mut self, cwd: &str) -> bool {
        let cwd = normalize_cwd(cwd);
        let before = self.slots.len();
        self.slots.retain(|s| s.cwd != cwd);
        self.slots.len() != before
    }
}

/// Normalize a cwd for identity comparison: trim whitespace, strip a trailing
/// slash (but keep the root `/`). Does NOT canonicalize symlinks — the slot key
/// is the path the operator chose, matching how panes register their cwd.
pub fn normalize_cwd(cwd: &str) -> String {
    let t = cwd.trim();
    let stripped = t.trim_end_matches('/');
    if stripped.is_empty() && t.starts_with('/') {
        "/".to_string()
    } else {
        stripped.to_string()
    }
}

/// The last path component of `cwd`, used as a default label.
pub fn basename(cwd: &str) -> String {
    let t = normalize_cwd(cwd);
    t.rsplit('/').next().filter(|s| !s.is_empty()).unwrap_or(&t).to_string()
}

/// Derive each slot's fill-state against the set of live worker cwds. Returns a
/// parallel `Vec<bool>` (index-aligned with `store.slots`): true when a live
/// worker's cwd matches the slot. Pure so it's trivially testable; the JSON
/// view is assembled in `routes.rs` (mirrors `layout::plan_apply`).
pub fn fill_state(store: &SlotStore, live_worker_cwds: &[String]) -> Vec<bool> {
    let live: std::collections::HashSet<String> =
        live_worker_cwds.iter().map(|c| normalize_cwd(c)).collect();
    store.slots.iter().map(|s| live.contains(&s.cwd)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn slot(cwd: &str, label: &str) -> Slot {
        Slot {
            cwd: cwd.into(),
            label: label.into(),
        }
    }

    #[test]
    fn store_roundtrips_via_serde() {
        let mut s = SlotStore::default();
        s.set(vec![slot("/a", "A"), slot("/b", "")]);
        let json = serde_json::to_string(&s).unwrap();
        let back: SlotStore = serde_json::from_str(&json).unwrap();
        assert_eq!(back.slots.len(), 2);
        assert_eq!(back.slots[0].cwd, "/a");
        assert_eq!(back.slots[1].cwd, "/b");
        assert_eq!(back.slots[1].label, "b", "empty label filled from basename");
    }

    #[test]
    fn set_normalizes_and_dedups() {
        let mut s = SlotStore::default();
        s.set(vec![
            slot("  /example/reviewer/proj/  ", ""), // trailing slash + whitespace
            slot("/example/reviewer/proj", "dup"),   // same after normalize → dropped
            slot("", "empty"),             // dropped
            slot("/example/reviewer/other", "Other"),
        ]);
        assert_eq!(s.capacity(), 2);
        assert_eq!(s.slots[0].cwd, "/example/reviewer/proj");
        assert_eq!(s.slots[0].label, "proj");
        assert_eq!(s.slots[1].cwd, "/example/reviewer/other");
        assert_eq!(s.slots[1].label, "Other");
    }

    #[test]
    fn add_remove_contains() {
        let mut s = SlotStore::default();
        assert!(s.add("/a", Some("A")));
        assert!(!s.add("/a/", None), "duplicate (normalized) not re-added");
        assert!(s.contains("/a"));
        assert!(s.contains("/a/"));
        assert!(s.remove("/a/"));
        assert!(!s.remove("/a"), "already gone");
        assert!(!s.contains("/a"));
    }

    #[test]
    fn basename_handles_edges() {
        assert_eq!(basename("/example/reviewer/proj"), "proj");
        assert_eq!(basename("/example/reviewer/proj/"), "proj");
        assert_eq!(basename("/"), "/");
        assert_eq!(basename("/single"), "single");
    }

    #[test]
    fn fill_state_matches_live_workers() {
        let mut s = SlotStore::default();
        s.set(vec![slot("/a", "A"), slot("/b", "B"), slot("/c", "C")]);
        // /a and /c have live workers; /b is spun down. Trailing slash on the
        // live cwd must still match.
        let live = vec!["/a/".to_string(), "/c".to_string(), "/unallocated".to_string()];
        let fill = fill_state(&s, &live);
        assert_eq!(fill, vec![true, false, true]);
    }
}
