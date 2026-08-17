//! Window-layout presets. Lets the operator save the exact display + position +
//! size of every term window as a named preset ("home", "work", …) and later
//! snap them all back — including after killing and relaunching terms in the
//! same folders.
//!
//! The broker is the natural owner: it already holds a WS to every pane and
//! knows each pane's cwd/role/label, so a shortcut fired from a single window
//! can save/apply the WHOLE fleet. On save the broker asks every pane for its
//! current geometry (`ServerToTerm::QueryGeometry` → `TermToServer::Geometry`)
//! and writes `layouts.json`; on apply it pushes each saved geometry to the
//! matching live pane (`ServerToTerm::ApplyGeometry`).
//!
//! Matching key is `(cwd, role)` — cwd survives a kill/restart in the same
//! folder, so a relaunched term re-matches its slot. Robustness is structural:
//! a saved entry with no live pane is skipped, and a live pane with no saved
//! entry is left untouched — neither breaks an apply.

use crate::registry::{PaneState, Role};
use crate::state::observer_term_dir;

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;

/// A stable-ish identifier for a physical display, so absolute coordinates can
/// be re-resolved even if the OS hands out a different display id after a
/// replug. `id` is the strongest signal (macOS: CGDisplay UUID string; Linux:
/// `"manufacturer:model"`); `name` + dimensions are the fallback match.
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct DisplayFingerprint {
    /// macOS CGDisplay UUID string, or Linux `"manufacturer:model"`. May be
    /// empty if the platform couldn't produce one — then name+dims are used.
    #[serde(default)]
    pub id: String,
    /// Human-readable display name (localizedName / EDID model).
    #[serde(default)]
    pub name: String,
    /// The display's own pixel dimensions.
    pub width: i32,
    pub height: i32,
    /// Top-left global origin of this display (top-left coordinate space).
    pub origin_x: i32,
    pub origin_y: i32,
}

/// One saved window slot, keyed by `(cwd, role)`. Stores the display fingerprint
/// PLUS position relative to that display's origin PLUS the absolute frame, so
/// apply can degrade gracefully when the exact display is gone (see
/// `crate::ws` / the term's apply path).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct LayoutEntry {
    pub cwd: String,
    pub role: Role,
    /// Kept for display/debugging only — NOT part of the match key.
    #[serde(default)]
    pub label: String,
    pub display: DisplayFingerprint,
    /// Top-left of the window relative to `display.origin`.
    pub x_rel: i32,
    pub y_rel: i32,
    pub w: i32,
    pub h: i32,
    /// Absolute top-left global frame captured at save time — the fallback used
    /// when the display fingerprint no longer resolves.
    pub abs_x: i32,
    pub abs_y: i32,
}

/// The whole persisted store: named presets plus which one was applied last.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct LayoutStore {
    /// Name of the most-recently saved/applied preset (for UI highlighting).
    #[serde(default)]
    pub active: Option<String>,
    #[serde(default)]
    pub presets: BTreeMap<String, Vec<LayoutEntry>>,
}

impl LayoutStore {
    /// Path to `layouts.json` under the term runtime dir.
    pub fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("layouts.json"))
    }

    /// Load the store, or a default (empty) one if the file is missing or
    /// unreadable. A corrupt file is treated as empty rather than fatal — a
    /// layout store is convenience state, never worth crashing the broker over.
    pub fn load() -> Self {
        let Ok(path) = Self::path() else {
            return Self::default();
        };
        match std::fs::read_to_string(&path) {
            Ok(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("layouts.json unreadable ({e}); starting empty");
                Self::default()
            }),
            Err(_) => Self::default(),
        }
    }

    /// Atomically persist the store: write to `layouts.json.tmp`, fsync, rename
    /// over the target. Rename is atomic on the same filesystem, so a reader
    /// never sees a half-written file. Honors the broker's 0600 umask posture.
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

    /// Names of all presets, sorted (BTreeMap iterates in order).
    pub fn preset_names(&self) -> Vec<String> {
        self.presets.keys().cloned().collect()
    }
}

/// A pane's answer to a `QueryGeometry`, carried from the WS receive path to an
/// in-flight save request. Holds the pane so the save handler can read its
/// cwd/role/label without a second registry lookup.
#[derive(Clone)]
pub struct GeometryReply {
    pub pane: Arc<PaneState>,
    pub display: DisplayFingerprint,
    pub x_rel: i32,
    pub y_rel: i32,
    pub w: i32,
    pub h: i32,
    pub abs_x: i32,
    pub abs_y: i32,
}

impl GeometryReply {
    /// Build a `LayoutEntry` from this reply, stamping the pane's identity.
    pub fn into_entry(self) -> LayoutEntry {
        LayoutEntry {
            cwd: self.pane.cwd.clone(),
            role: self.pane.role,
            label: self.pane.label.clone(),
            display: self.display,
            x_rel: self.x_rel,
            y_rel: self.y_rel,
            w: self.w,
            h: self.h,
            abs_x: self.abs_x,
            abs_y: self.abs_y,
        }
    }
}

/// Pair each saved entry with the live pane it should be applied to, matching on
/// `(cwd, role)`. When several panes and/or entries share a key (two workers in
/// one folder — the "you never double up" case), they are zipped in
/// deterministic registration order (`started_at_ms`, then UUIDv7 `pane_id` —
/// the same tiebreak `Registry::active_controller` uses) so two panes never
/// stack on one slot. Unmatched entries (missing term) and unmatched panes
/// (extra term) are simply dropped — this is what makes apply robust.
pub fn plan_apply(
    entries: &[LayoutEntry],
    panes: &[Arc<PaneState>],
) -> Vec<(Arc<PaneState>, LayoutEntry)> {
    use std::collections::HashMap;

    // Group panes by (cwd, role), each group sorted deterministically.
    let mut pane_groups: HashMap<(String, Role), Vec<Arc<PaneState>>> = HashMap::new();
    for p in panes {
        pane_groups
            .entry((p.cwd.clone(), p.role))
            .or_default()
            .push(p.clone());
    }
    for group in pane_groups.values_mut() {
        group.sort_by(|a, b| {
            a.started_at_ms
                .cmp(&b.started_at_ms)
                .then_with(|| a.pane_id.cmp(&b.pane_id))
        });
    }

    // Walk entries in stored order, consuming one pane per matching key.
    let mut cursor: HashMap<(String, Role), usize> = HashMap::new();
    let mut out = Vec::new();
    for entry in entries {
        let key = (entry.cwd.clone(), entry.role);
        let Some(group) = pane_groups.get(&key) else {
            continue; // missing term — skip
        };
        let idx = cursor.entry(key).or_insert(0);
        if let Some(pane) = group.get(*idx) {
            out.push((pane.clone(), entry.clone()));
            *idx += 1;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::registry::PaneState;

    fn fp() -> DisplayFingerprint {
        DisplayFingerprint {
            id: "UUID-1".into(),
            name: "Studio Display".into(),
            width: 5120,
            height: 2880,
            origin_x: 0,
            origin_y: 0,
        }
    }

    fn entry(cwd: &str, role: Role) -> LayoutEntry {
        LayoutEntry {
            cwd: cwd.into(),
            role,
            label: "l".into(),
            display: fp(),
            x_rel: 10,
            y_rel: 20,
            w: 800,
            h: 600,
            abs_x: 10,
            abs_y: 20,
        }
    }

    fn pane(cwd: &str, role: Role, label: &str) -> Arc<PaneState> {
        PaneState::new(role, label.into(), cwd.into(), 80, 24, "tok".into())
    }

    #[test]
    fn store_roundtrips_via_serde() {
        let mut s = LayoutStore::default();
        s.active = Some("work".into());
        s.presets
            .insert("work".into(), vec![entry("/a", Role::Worker)]);
        let json = serde_json::to_string(&s).unwrap();
        let back: LayoutStore = serde_json::from_str(&json).unwrap();
        assert_eq!(back.active.as_deref(), Some("work"));
        assert_eq!(back.presets["work"].len(), 1);
        assert_eq!(back.presets["work"][0].cwd, "/a");
        assert_eq!(back.presets["work"][0].role, Role::Worker);
    }

    #[test]
    fn plan_apply_matches_by_cwd_and_role() {
        let entries = vec![entry("/a", Role::Worker), entry("/b", Role::Worker)];
        let panes = vec![
            pane("/b", Role::Worker, "wb"),
            pane("/a", Role::Worker, "wa"),
        ];
        let plan = plan_apply(&entries, &panes);
        assert_eq!(plan.len(), 2);
        // Entry /a pairs with pane cwd /a, entry /b with pane cwd /b.
        assert!(plan.iter().any(|(p, e)| p.cwd == "/a" && e.cwd == "/a"));
        assert!(plan.iter().any(|(p, e)| p.cwd == "/b" && e.cwd == "/b"));
    }

    #[test]
    fn plan_apply_skips_missing_and_leaves_extra() {
        // Entry for /a and /missing; live panes /a and /extra.
        let entries = vec![entry("/a", Role::Worker), entry("/missing", Role::Worker)];
        let panes = vec![
            pane("/a", Role::Worker, "wa"),
            pane("/extra", Role::Worker, "we"),
        ];
        let plan = plan_apply(&entries, &panes);
        // Only /a matches; /missing has no pane, /extra has no entry.
        assert_eq!(plan.len(), 1);
        assert_eq!(plan[0].0.cwd, "/a");
        assert_eq!(plan[0].1.cwd, "/a");
    }

    #[test]
    fn plan_apply_zips_same_key_in_registration_order() {
        // Two entries and two panes sharing (cwd, role): deterministic zip.
        let entries = vec![entry("/a", Role::Worker), entry("/a", Role::Worker)];
        let p1 = pane("/a", Role::Worker, "first");
        std::thread::sleep(std::time::Duration::from_millis(5));
        let p2 = pane("/a", Role::Worker, "second");
        // Pass panes out of order; plan must still pair 2 distinct panes.
        let plan = plan_apply(&entries, &vec![p2.clone(), p1.clone()]);
        assert_eq!(plan.len(), 2);
        let ids: std::collections::HashSet<_> = plan.iter().map(|(p, _)| p.pane_id).collect();
        assert_eq!(ids.len(), 2, "two distinct panes matched, none reused");
    }

    #[test]
    fn role_distinguishes_same_cwd() {
        let entries = vec![entry("/a", Role::Controller)];
        let panes = vec![
            pane("/a", Role::Worker, "w"),
            pane("/a", Role::Controller, "c"),
        ];
        let plan = plan_apply(&entries, &panes);
        assert_eq!(plan.len(), 1);
        assert_eq!(plan[0].0.role, Role::Controller);
    }
}
