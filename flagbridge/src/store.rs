//! The console's durable-state primitive: ONE atomic 0600 JSON write, shared by every
//! store that must survive `systemctl restart nostromo-flagbridge`.
//!
//! Three stores use it — [`crate::peers`] (docked ships), the Fleet-Inbox question set
//! and the answer outbox (both in [`crate::inbox_store`]). They hold different data but
//! need identical durability, so the tmp + fsync + rename + dir-fsync sequence lives
//! here once rather than three times: a crash mid-write leaves either the whole old file
//! or the whole new one, never a torn one, and the bytes are owner-only because two of
//! the three hold a ship credential.
//!
//! Mirrors `broker/src/pairing.rs`, which does the same for the SHIP half of the pairing.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::Path;

/// Write `bytes` to `path` atomically, mode 0600.
///
/// `<path>.tmp` is created (or, if a stale one exists, force-chmodded — `OpenOptions::mode`
/// only applies at creation), filled, fsynced, then renamed over `path`; finally the parent
/// directory is fsynced so the rename itself is durable. A reader therefore only ever sees a
/// complete file.
pub fn write_atomic_0600(path: &Path, bytes: &[u8]) -> io::Result<()> {
    if let Some(dir) = path.parent() {
        if !dir.as_os_str().is_empty() {
            fs::create_dir_all(dir)?;
        }
    }
    let tmp = tmp_path(path);
    {
        let mut opts = OpenOptions::new();
        opts.write(true).create(true).truncate(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut f = opts.open(&tmp)?;
        // `mode()` only applies at creation — a pre-existing tmp keeps its bits, so pin them.
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        f.write_all(bytes)?;
        f.sync_all()?;
    }
    fs::rename(&tmp, path)?;
    if let Some(dir) = path.parent() {
        if let Ok(d) = File::open(dir) {
            let _ = d.sync_all();
        }
    }
    Ok(())
}

/// Serialise `value` as pretty JSON and write it atomically (0600).
pub fn write_json_atomic_0600<T: serde::Serialize>(path: &Path, value: &T) -> io::Result<()> {
    let bytes = serde_json::to_vec_pretty(value).map_err(io::Error::other)?;
    write_atomic_0600(path, &bytes)
}

/// Read and decode a JSON store. **A missing OR malformed file is `None`, never an error**:
/// boot must not fail on a bad store (the operator re-docks / the ships re-report), and a
/// panic here would take the whole console down. A malformed file is logged at WARN so the
/// loss is visible rather than silent.
pub fn read_json<T: serde::de::DeserializeOwned>(path: &Path, what: &str) -> Option<T> {
    match fs::read(path) {
        Ok(bytes) => match serde_json::from_slice::<T>(&bytes) {
            Ok(v) => Some(v),
            Err(e) => {
                tracing::warn!(path = %path.display(), error = %e, "{what} is malformed — ignoring it");
                None
            }
        },
        Err(e) if e.kind() == io::ErrorKind::NotFound => None,
        Err(e) => {
            tracing::warn!(path = %path.display(), error = %e, "{what} is unreadable — starting empty");
            None
        }
    }
}

/// `<path>.tmp` — kept next to the target so the rename is same-filesystem (a rename
/// across filesystems is not atomic and would fail with `EXDEV`).
fn tmp_path(path: &Path) -> std::path::PathBuf {
    let mut s = path.as_os_str().to_os_string();
    s.push(".tmp");
    std::path::PathBuf::from(s)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writes_are_0600_and_leave_no_tmp_behind() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("thing.json");
        write_atomic_0600(&p, b"{\"a\":1}").unwrap();
        assert_eq!(fs::read(&p).unwrap(), b"{\"a\":1}");
        assert!(!tmp_path(&p).exists(), "the tmp file is renamed away");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&p).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600, "these stores hold ship credentials");
        }
    }

    #[test]
    fn a_stale_world_readable_tmp_is_pinned_back_to_0600() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("thing.json");
        let tmp = tmp_path(&p);
        fs::write(&tmp, b"stale").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&tmp, fs::Permissions::from_mode(0o644)).unwrap();
        }
        write_atomic_0600(&p, b"{}").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&p).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
    }

    #[test]
    fn rewrites_replace_the_whole_file_rather_than_appending() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("thing.json");
        write_atomic_0600(&p, b"aaaaaaaaaaaaaaaaaaaa").unwrap();
        write_atomic_0600(&p, b"bb").unwrap();
        assert_eq!(fs::read(&p).unwrap(), b"bb", "truncated, not overlaid");
    }

    #[test]
    fn a_missing_or_malformed_store_reads_as_none_not_an_error() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("thing.json");
        assert!(read_json::<serde_json::Value>(&p, "test store").is_none());
        fs::write(&p, b"{not json").unwrap();
        assert!(
            read_json::<serde_json::Value>(&p, "test store").is_none(),
            "a corrupt store must not be fatal at boot"
        );
        // …and a later write recovers the file
        write_json_atomic_0600(&p, &serde_json::json!({"ok": true})).unwrap();
        let v: serde_json::Value = read_json(&p, "test store").unwrap();
        assert_eq!(v["ok"], true);
    }

    #[test]
    fn the_parent_directory_is_created_if_absent() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("nested").join("deeper").join("thing.json");
        write_atomic_0600(&p, b"{}").unwrap();
        assert!(p.exists());
    }
}
