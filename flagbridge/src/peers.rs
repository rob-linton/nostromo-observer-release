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
        read_json::<PeersFile>(&self.path, "peers.json")
            .map(|f| f.peers)
            .unwrap_or_default()
    }

    /// Atomically replace the file with `peers` (tmp + fsync + rename, mode 0600 — it
    /// holds the ship credential). A crash mid-write leaves either the old file or the
    /// new one, never a torn one. See [`crate::store`].
    pub fn save(&self, peers: &BTreeMap<String, PersistedPeer>) -> io::Result<()> {
        let file = PeersFile {
            schema: SCHEMA,
            peers: peers.values().cloned().collect(),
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
