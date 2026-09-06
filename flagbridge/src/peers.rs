//! Durable docked-ship records (decision-4 / DoD-3: the Docking Code IS the console's
//! durable credential, so a `systemctl restart` must never lose a dock).
//!
//! Until 2026-09-06 the paired-ship store was IN-MEMORY ONLY — every flagbridge restart
//! wiped the operator's dock ("you keep losing the docking credentials"). Now every
//! dock / re-dock / undock writes `<NOSTROMO_REVIEW_FLAGBRIDGE_DIR>/peers.json` ATOMICALLY (tmp + fsync +
//! rename, mode 0600 — it holds the ship credential), and `server::run` loads it on boot
//! and re-docks each record, retrying an unreachable ship in the background until it
//! answers. A ship that is down at boot therefore STAYS docked (its record survives) and
//! comes back on its own; only an explicit undock removes a record.
//!
//! The file is a private console artefact: the credential inside is the same secret the
//! browser posted at dock time, never logged, never served.

use std::collections::BTreeMap;
use std::io;
use std::path::{Path, PathBuf};

use crate::store::{read_json, write_json_atomic_0600};

/// A dock record is only a SHIP if its dock actually bound — i.e. it carries the
/// `instance_id` the ship reported. A record without one is the OP-11 ghost: an
/// incomplete dock that becomes a permanent phantom on the wall (`unpaired`, no
/// id) and masks the real docks as "docked but DARK". `server.rs` refuses to
/// register one; this is the store's own guard, applied both on load and on save
/// so neither a legacy file nor a bad in-memory entry can reintroduce it.
fn is_bound(p: &PersistedPeer) -> bool {
    !p.instance_id.trim().is_empty()
}

/// One docked ship, exactly what `/api/dock` needs to re-dock it (a replayable request).
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct PersistedPeer {
    /// The ship's `instance_id` (the fleet key); falls back to the endpoint when the ship
    /// never reported one.
    pub instance_id: String,
    /// `host:port` (or a full `http(s)://` base) — the nk1 code's endpoint.
    pub endpoint: String,
    /// The console's bearer credential from the nk1 code (hex). SECRET — the reason the
    /// file is 0600.
    pub cred_hex: String,
    /// SPKI pin bytes from the nk1 code (empty = plaintext legacy / tests).
    #[serde(default)]
    pub pin: Vec<u8>,
    #[serde(default)]
    pub nickname: Option<String>,
    #[serde(default)]
    pub client_label: Option<String>,
    /// RFC 3339 of the first successful dock of this record (informational).
    #[serde(default)]
    pub docked_at: Option<String>,
    /// The console `client_id` this dock's credential is BOUND TO on the ship.
    ///
    /// Load-bearing, not informational. The ship binds a Docking Code to the first
    /// client_id that presents it and refuses every other one thereafter
    /// (`broker/src/pairing.rs`: `Some(_) => Err(ConsumeError::BoundElsewhere)`). Replaying
    /// a dock under a different id therefore does not re-dock the ship — it is rejected
    /// outright. Recording the bound id makes the replay exact even if the console's own
    /// identity changes. Absent on a record written before this field existed, in which
    /// case the console's current id is used.
    #[serde(default)]
    pub client_id: Option<String>,
}

#[derive(Default, serde::Serialize, serde::Deserialize)]
struct PeersFile {
    schema: u32,
    peers: Vec<PersistedPeer>,
}

const SCHEMA: u32 = 1;

/// The on-disk store: `<dir>/peers.json`.
pub struct PeerStore {
    path: PathBuf,
}

impl PeerStore {
    pub fn new(dir: &Path) -> Self {
        PeerStore {
            path: dir.join("peers.json"),
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Load the records. A missing file is an empty fleet; a malformed file is logged
    /// and treated as empty (boot must never fail on a bad store — the operator re-docks).
    pub fn load(&self) -> Vec<PersistedPeer> {
        let all = read_json::<PeersFile>(&self.path, "peers.json")
            .map(|f| f.peers)
            .unwrap_or_default();
        let total = all.len();
        let kept: Vec<PersistedPeer> = all.into_iter().filter(is_bound).collect();
        if kept.len() != total {
            // OP-11: loud, because a pruned record means an older binary (or a
            // corrupted file) had persisted a dock that never bound.
            tracing::warn!(
                path = %self.path.display(),
                pruned = total - kept.len(),
                "pruned ghost dock record(s) with no instance_id — a dock that never bound is not a ship"
            );
        }
        kept
    }

    /// Atomically replace the file with `peers` (tmp + fsync + rename, mode 0600 — it
    /// holds the ship credential). A crash mid-write leaves either the old file or the
    /// new one, never a torn one. See [`crate::store`].
    pub fn save(&self, peers: &BTreeMap<String, PersistedPeer>) -> io::Result<()> {
        let file = PeersFile {
            schema: SCHEMA,
            // OP-11: a ghost never reaches the file, so one bad in-memory entry
            // cannot poison every later boot.
            peers: peers.values().filter(|p| is_bound(p)).cloned().collect(),
        };
        write_json_atomic_0600(&self.path, &file)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn peer(id: &str, ep: &str) -> PersistedPeer {
        PersistedPeer {
            instance_id: id.into(),
            endpoint: ep.into(),
            cred_hex: "deadbeef".into(),
            pin: vec![1, 2, 3],
            nickname: Some("RIPLEY".into()),
            client_label: None,
            docked_at: Some("2026-09-06T21:30:00+10:00".into()),
            client_id: Some("flag-console-abc123".into()),
        }
    }

    #[test]
    fn missing_file_is_an_empty_fleet() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        assert!(store.load().is_empty());
        assert!(!store.path().exists());
    }

    #[test]
    fn save_then_load_round_trips_every_field_and_is_0600() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        let mut peers = BTreeMap::new();
        peers.insert("iid-a".to_string(), peer("iid-a", "192.0.2.228:8921"));
        peers.insert("iid-b".to_string(), peer("iid-b", "192.0.2.204:8921"));
        store.save(&peers).unwrap();
        let loaded = store.load();
        assert_eq!(loaded.len(), 2);
        assert_eq!(loaded[0], peer("iid-a", "192.0.2.228:8921"));
        assert_eq!(loaded[1], peer("iid-b", "192.0.2.204:8921"));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(store.path()).unwrap().permissions().mode() & 0o777;
            assert_eq!(
                mode, 0o600,
                "the store holds the ship credential — owner-only"
            );
        }
        // atomic: no tmp file is left behind
        assert!(!store.path().with_extension("json.tmp").exists());
    }

    #[test]
    fn save_replaces_the_whole_set_so_an_undock_disappears() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        let mut peers = BTreeMap::new();
        peers.insert("iid-a".to_string(), peer("iid-a", "192.0.2.228:8921"));
        peers.insert("iid-b".to_string(), peer("iid-b", "192.0.2.204:8921"));
        store.save(&peers).unwrap();
        peers.remove("iid-a");
        store.save(&peers).unwrap();
        let loaded = store.load();
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].instance_id, "iid-b");
    }

    /// OP-11 — the GHOST RECORD. A dock that never bound must leave no trace.
    ///
    /// `server.rs` already refuses to REGISTER one (it requires a non-empty
    /// `instance_id` from a successful identity read), but the store itself
    /// validated nothing: a record written by an older binary — or a corrupted
    /// file — was loaded verbatim, keyed under `""`, handed to `restore_peers`,
    /// and re-dock-retried forever. On the wall it is a permanent phantom with no
    /// instance_id that reads `unpaired`, and it MASKED every real dock as
    /// "docked but DARK". The store is the last place that can still let one in,
    /// so it refuses them on the way in AND on the way out.
    #[test]
    fn an_unbound_record_is_never_loaded() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        // A legacy file: one genuine dock, one ghost whose dock never bound.
        let file = format!(
            r#"{{"schema":{SCHEMA},"peers":[
                {{"instance_id":"","endpoint":"192.0.2.101:8921","cred_hex":"aa","pin":[]}},
                {{"instance_id":"iid-real","endpoint":"10.0.0.12:8921","cred_hex":"bb","pin":[]}}
            ]}}"#
        );
        fs::write(store.path(), file).unwrap();

        let loaded = store.load();
        assert_eq!(
            loaded.len(),
            1,
            "the unbound record must be pruned on load, not re-dock-retried forever"
        );
        assert_eq!(loaded[0].instance_id, "iid-real");
        assert!(
            !loaded.iter().any(|p| p.instance_id.trim().is_empty()),
            "no record without an instance_id may reach the fleet"
        );
    }

    /// The same guard on the way OUT: nothing can persist a ghost either, so a
    /// single bad in-memory entry cannot poison the file for every later boot.
    #[test]
    fn an_unbound_record_is_never_saved() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        let mut peers = BTreeMap::new();
        peers.insert(String::new(), peer("", "192.0.2.101:8921"));
        peers.insert("iid-real".to_string(), peer("iid-real", "10.0.0.12:8921"));
        store.save(&peers).unwrap();
        let loaded = store.load();
        assert_eq!(loaded.len(), 1, "a ghost must not be written to the store");
        assert_eq!(loaded[0].instance_id, "iid-real");
    }

    #[test]
    fn malformed_file_is_ignored_not_fatal() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        fs::write(store.path(), b"{not json").unwrap();
        assert!(store.load().is_empty());
        // and a later save recovers the file
        let mut peers = BTreeMap::new();
        peers.insert("iid-a".to_string(), peer("iid-a", "192.0.2.228:8921"));
        store.save(&peers).unwrap();
        assert_eq!(store.load().len(), 1);
    }

    #[test]
    fn a_pre_existing_world_readable_tmp_is_pinned_back_to_0600() {
        let dir = tempfile::tempdir().unwrap();
        let store = PeerStore::new(dir.path());
        let tmp = store.path().with_extension("json.tmp");
        fs::write(&tmp, b"stale").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&tmp, fs::Permissions::from_mode(0o644)).unwrap();
        }
        let mut peers = BTreeMap::new();
        peers.insert("iid-a".to_string(), peer("iid-a", "192.0.2.228:8921"));
        store.save(&peers).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(store.path()).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
    }
}
