//! OP-11 lead — characterising `fleet::derive_health` when a ship has NO summary.
//!
//! `fleet.rs` downgrades a ship to `Degraded` when its summary is older than three
//! `/tick` cadences. That arm is written as
//!
//!     let stale = summary_age_secs.is_some_and(|a| a > 3 * cadence_secs);
//!
//! and `is_some_and` is FALSE for `None` — so the downgrade can only ever fire for a
//! ship that HAS a summary. A ship that has never reported one is not stale, and
//! nothing else in the ladder ages it, so it reads `Online` for as long as its link
//! answers. That is the state the operator's ghost ship was in.
//!
//! These are CHARACTERISATION tests, not a fix: they pin the behaviour that was
//! previously only inferred, so whichever way the owner of `fleet.rs` decides, the
//! decision is recorded in something that fails when it changes. The verdict handed
//! to the orchestrator was that this is DEFENSIBLE as a LINK verdict (every claim
//! `Online` makes about the link is true, and the wall separately renders
//! "Unidentified" / "awaiting first XO report" / "XO not reported yet"), with one
//! real gap: there is NO elapsed-time signal for a never-identified ship, so
//! "docked 30 seconds ago" and "docked six hours ago and never spoke" are identical
//! on the wall. `no_summary_is_indistinguishable_from_a_fresh_summary` is that gap,
//! written down.
use flagbridge::{derive_health, Health, LinkPath, LinkStatus};

const CADENCE: i64 = 600; // server.rs CADENCE_SECS

fn health_for(summary_age_secs: Option<i64>) -> Health {
    derive_health(
        LinkStatus::Connected,
        true, // broker online
        summary_age_secs,
        CADENCE,
        Some(7),
        LinkPath::Direct,
    )
}

#[test]
fn a_recent_summary_is_online() {
    assert!(
        matches!(health_for(Some(60)), Health::Online { .. }),
        "a ship that reported a minute ago is healthy"
    );
}

#[test]
fn a_stale_summary_degrades() {
    // > 3 * 600s. This is the arm that FIXED the operator's 254-minute ship.
    assert_eq!(
        health_for(Some(3 * CADENCE + 1)),
        Health::Degraded,
        "a summary older than three cadences must degrade"
    );
}

#[test]
fn no_summary_at_all_reads_online_forever() {
    // The `is_some_and` path: there is no age, so the staleness arm cannot fire.
    assert!(
        matches!(health_for(None), Health::Online { .. }),
        "a ship that has NEVER reported a summary reads Online"
    );
    // …and no amount of elapsed time changes that, because elapsed time is only
    // ever expressed THROUGH the summary age. There is no other clock here.
    for pretend_hours in [1_i64, 6, 24, 24 * 7] {
        let _ = pretend_hours;
        assert!(
            matches!(health_for(None), Health::Online { .. }),
            "nothing ages a ship that never reported: it is Online at any elapsed time"
        );
    }
}

#[test]
fn no_summary_is_indistinguishable_from_a_fresh_summary() {
    // THE GAP, stated as a test. At the health layer these two ships are the same
    // verdict, though one is fully reporting and the other has never spoken:
    //   * a ship that reported one second ago
    //   * a ship that has never reported at all
    // They are distinguishable in the PAYLOAD (`summary_age_ms` is a number vs
    // null) and on the card (`identified`), but NOT in `health`. Any fix that gives
    // a never-identified ship its own verdict will break this assertion — which is
    // the point of writing it down.
    assert_eq!(
        std::mem::discriminant(&health_for(Some(1))),
        std::mem::discriminant(&health_for(None)),
        "never-reported and just-reported currently share one health verdict"
    );
}
