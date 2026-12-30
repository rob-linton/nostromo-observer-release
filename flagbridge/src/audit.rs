//! The console's own audit log (§9.8 "Audit on both ends" / §9.4.3). Every
//! outbound injection and pairing event is recorded as one JSONL row carrying a
//! **hash + length, never the bytes** — the console never persists pty bytes or
//! secrets (§9.8 T10, "The console never stores … pty bytes at rest").
//!
//! `payload_blake3` uses BLAKE3 pinned to the broker's version, so a keystroke the
//! console types appears in BOTH audit logs with the SAME hash (§9.8 / G-5's
//! echo-probe join). What bytes get hashed is the caller's choice (the canonical
//! payload the broker also hashes); reconcile the exact canonicalisation when the
//! send path is wired to the live bridge (S5.4).
//!
//! Rows land in `~/.nostromo-flag-review/audit-YYYY-MM-DD.jsonl` (0600, UTC-dated,
//! append-only), exportable as-is.

use std::fs::OpenOptions;
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use time::format_description::well_known::Rfc3339;
use time::OffsetDateTime;

/// BLAKE3 of a payload, hex — the join key with the ship's audit row.
pub fn payload_blake3(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}

/// What an audit row records. Parallels the ship-side `AuditKind` names so a join
/// across the two logs reads consistently.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuditKind {
    /// A text send into a pane.
    SendInput,
    /// A control key (`C-c|C-d|esc|enter`) into a pane.
    SendControl,
    /// A pairing attempt (`connect` → `/pair`).
    Pair,
    /// A local record forget / revoke request.
    Revoke,
    /// A control-window open/close request.
    ControlWindow,
    /// A ship was undocked (its registration dropped) from the console — P1-server
    /// §9.4 item 4. Records who, the ship id (`pane`) and its label (`ship_label`);
    /// no on-disk evidence for the ship is removed, only the live registration.
    Undock,
    /// The console ACTIVATED an account on a ship (§9.8 accounts panel PR2). Records who,
    /// the ship id (`pane`), the ship label (`ship_label`) and the target account label
    /// (`detail`). No credential — the account uuid never reaches the console.
    UsageSwap,
    /// The console toggled a ship's auto-swap AUTO/MANUAL (§9.8). `detail` is `on`/`off`.
    UsageAutoswap,
}

/// One console audit row. `payload_blake3` + `payload_len` stand in for the bytes,
/// which are never written.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuditRow {
    /// rfc3339 UTC.
    pub ts: String,
    pub kind: AuditKind,
    /// `<instance_id>/<pane_id>` the action targeted, when it targets a pane.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pane: Option<String>,
    /// The console client id / label the send was attributed to (§9.8 T9 origin).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin_client_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin_label: Option<String>,
    /// Hash of the payload — NEVER the payload itself.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload_blake3: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload_len: Option<usize>,
    /// Whether the broker confirmed it sent the separated Enter (§9.4.2 H7).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub submitted: Option<bool>,
    /// The ship's display label at the time of an `Undock` row (callsign → nickname →
    /// endpoint), so the audit reads without a lookup once the ship is gone.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ship_label: Option<String>,
    /// Free-text detail for control rows that need one: the target account label on a
    /// `UsageSwap`, `on`/`off` on a `UsageAutoswap`. Never a secret.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
}

impl AuditRow {
    fn now_ts() -> String {
        OffsetDateTime::now_utc()
            .format(&Rfc3339)
            .unwrap_or_default()
    }

    /// A text-send row: hashes `payload` (recording hash + length, never bytes).
    pub fn send_input(
        pane: impl Into<String>,
        origin_client_id: Option<String>,
        origin_label: Option<String>,
        payload: &[u8],
        submitted: bool,
    ) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind: AuditKind::SendInput,
            pane: Some(pane.into()),
            origin_client_id,
            origin_label,
            payload_blake3: Some(payload_blake3(payload)),
            payload_len: Some(payload.len()),
            submitted: Some(submitted),
            ship_label: None,
            detail: None,
        }
    }

    /// A control-key row (the key token is the payload that is hashed).
    pub fn send_control(
        pane: impl Into<String>,
        origin_client_id: Option<String>,
        origin_label: Option<String>,
        key: &str,
    ) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind: AuditKind::SendControl,
            pane: Some(pane.into()),
            origin_client_id,
            origin_label,
            payload_blake3: Some(payload_blake3(key.as_bytes())),
            payload_len: Some(key.len()),
            submitted: None,
            ship_label: None,
            detail: None,
        }
    }

    /// A pairing-event row (no payload; the credential is NEVER hashed or stored).
    pub fn pairing(kind: AuditKind, label: Option<String>) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind,
            pane: None,
            origin_client_id: None,
            origin_label: label,
            payload_blake3: None,
            payload_len: None,
            submitted: None,
            ship_label: None,
            detail: None,
        }
    }

    /// An undock row (P1-server): `who` did it (the console origin label), which ship
    /// (`pane` carries the instance id) and the ship's display label at that moment.
    /// No payload — nothing about the ship's credential is recorded.
    pub fn undock(who: Option<String>, ship_id: impl Into<String>, label: Option<String>) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind: AuditKind::Undock,
            pane: Some(ship_id.into()),
            origin_client_id: None,
            origin_label: who,
            payload_blake3: None,
            payload_len: None,
            submitted: None,
            ship_label: label,
            detail: None,
        }
    }

    /// A usage ACTIVATE row (§9.8 accounts panel PR2): `who` activated `target_label` on
    /// ship `ship_id` (`ship_label` its display name). No payload — the account uuid never
    /// reaches the console, and nothing about any credential is recorded.
    pub fn usage_swap(
        who: Option<String>,
        ship_id: impl Into<String>,
        ship_label: Option<String>,
        target_label: impl Into<String>,
    ) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind: AuditKind::UsageSwap,
            pane: Some(ship_id.into()),
            origin_client_id: None,
            origin_label: who,
            payload_blake3: None,
            payload_len: None,
            submitted: None,
            ship_label,
            detail: Some(target_label.into()),
        }
    }

    /// A usage AUTO/MANUAL toggle row (§9.8): `who` set auto-swap `on`/`off` on `ship_id`.
    pub fn usage_autoswap(
        who: Option<String>,
        ship_id: impl Into<String>,
        ship_label: Option<String>,
        enabled: bool,
    ) -> Self {
        AuditRow {
            ts: Self::now_ts(),
            kind: AuditKind::UsageAutoswap,
            pane: Some(ship_id.into()),
            origin_client_id: None,
            origin_label: who,
            payload_blake3: None,
            payload_len: None,
            submitted: None,
            ship_label,
            detail: Some(if enabled { "on" } else { "off" }.into()),
        }
    }
}

/// Append-only, UTC-daily-rolled console audit log under a 0600 directory.
pub struct AuditLog {
    dir: PathBuf,
}

impl AuditLog {
    pub fn new(dir: impl Into<PathBuf>) -> Self {
        AuditLog { dir: dir.into() }
    }

    /// Today's file path, `audit-YYYY-MM-DD.jsonl` (UTC).
    pub fn today_path(&self) -> PathBuf {
        self.dir.join(format!("audit-{}.jsonl", utc_date()))
    }

    /// Append one row as a JSON line. Creates the dir (0700) and file (0600) if
    /// needed. Returns the path written to.
    pub fn append(&self, row: &AuditRow) -> std::io::Result<PathBuf> {
        std::fs::create_dir_all(&self.dir)?;
        harden_dir(&self.dir);
        let path = self.today_path();
        let mut line = serde_json::to_string(row).map_err(std::io::Error::other)?;
        line.push('\n');
        let mut f = OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .open(&path)?;
        f.write_all(line.as_bytes())?;
        Ok(path)
    }
}

fn utc_date() -> String {
    let d = OffsetDateTime::now_utc();
    format!("{:04}-{:02}-{:02}", d.year(), d.month() as u8, d.day())
}

/// Best-effort tighten the audit dir to 0700 (owner only).
fn harden_dir(dir: &Path) {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(meta) = std::fs::metadata(dir) {
            let mut perms = meta.permissions();
            perms.set_mode(0o700);
            let _ = std::fs::set_permissions(dir, perms);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn blake3_matches_the_known_empty_vector() {
        // BLAKE3 of the empty input — a fixed spec value, proves the pinned impl.
        assert_eq!(
            payload_blake3(b""),
            "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262"
        );
        // And it is what the ship must also compute for the same bytes.
        assert_eq!(payload_blake3(b"NK-PROBE-42").len(), 64);
    }

    #[test]
    fn append_writes_hash_not_bytes_and_is_0600() {
        let dir = tempfile::tempdir().unwrap();
        let log = AuditLog::new(dir.path().join("nested")); // dir is created
        let secret_text = b"echo NK-PROBE-hunter2";
        let row = AuditRow::send_input(
            "iid-1/pane-a",
            Some("client-9".into()),
            Some("console:laptop".into()),
            secret_text,
            true,
        );
        let path = log.append(&row).unwrap();

        // File is 0600.
        let mode = std::fs::metadata(&path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600, "audit file must be owner-only");

        // The raw payload bytes are NOT in the file; the hash IS.
        let contents = std::fs::read_to_string(&path).unwrap();
        assert!(
            !contents.contains("hunter2"),
            "the audit log must never contain the payload bytes"
        );
        assert!(contents.contains(&payload_blake3(secret_text)));

        // Round-trips back to the same row.
        let parsed: AuditRow = serde_json::from_str(contents.trim()).unwrap();
        assert_eq!(parsed.kind, AuditKind::SendInput);
        assert_eq!(parsed.pane.as_deref(), Some("iid-1/pane-a"));
        assert_eq!(parsed.payload_len, Some(secret_text.len()));
        assert_eq!(parsed.submitted, Some(true));
    }

    #[test]
    fn pairing_row_carries_no_payload() {
        let row = AuditRow::pairing(AuditKind::Pair, Some("console:laptop".into()));
        assert!(
            row.payload_blake3.is_none(),
            "a pairing row must not hash the credential"
        );
        assert!(row.payload_len.is_none());
        let json = serde_json::to_string(&row).unwrap();
        assert!(!json.contains("payload_blake3"), "omitted when absent");
    }

    #[test]
    fn appends_accumulate_on_one_daily_file() {
        let dir = tempfile::tempdir().unwrap();
        let log = AuditLog::new(dir.path());
        let p1 = log
            .append(&AuditRow::send_control("iid/p", None, None, "C-c"))
            .unwrap();
        let p2 = log
            .append(&AuditRow::send_control("iid/p", None, None, "enter"))
            .unwrap();
        assert_eq!(p1, p2, "same UTC day → same file");
        let lines: Vec<_> = std::fs::read_to_string(&p1)
            .unwrap()
            .lines()
            .map(str::to_string)
            .collect();
        assert_eq!(lines.len(), 2, "both rows appended");
    }
}
