//! Local-tz timestamp helpers.
//!
//! `set_local_offset` is called once at startup, before tokio worker threads
//! spawn — `time::UtcOffset::current_local_offset()` is unsound otherwise.

use std::sync::OnceLock;
use time::{format_description::well_known::Rfc3339, OffsetDateTime, UtcOffset};

static LOCAL_OFFSET: OnceLock<UtcOffset> = OnceLock::new();

pub fn set_local_offset(offset: UtcOffset) {
    let _ = LOCAL_OFFSET.set(offset);
}

pub fn local_offset() -> UtcOffset {
    *LOCAL_OFFSET.get().unwrap_or(&UtcOffset::UTC)
}

pub fn now_local() -> OffsetDateTime {
    OffsetDateTime::now_utc().to_offset(local_offset())
}

pub fn local_date_yyyy_mm_dd() -> String {
    let now = now_local();
    format!(
        "{:04}-{:02}-{:02}",
        now.year(),
        now.month() as u8,
        now.day()
    )
}

pub fn rfc3339_now() -> String {
    now_local().format(&Rfc3339).unwrap_or_else(|_| "?".into())
}

/// Unix millis (epoch). Used for serializable timestamps.
pub fn now_millis() -> i64 {
    let now = OffsetDateTime::now_utc();
    (now.unix_timestamp_nanos() / 1_000_000) as i64
}
