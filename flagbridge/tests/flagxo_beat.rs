//! The Flag XO beat, end to end: the driver's only channel to the console, and the
//! console's only way to tell a DEAD AI tier from a QUIET one.
//!
//! # The incident these tests encode (reviewnode, 2026-09-07)
//!
//! The Flag XO produced nothing for 21 hours. `systemctl is-active` said `active` the
//! whole time; the driver process and its `claude` child were both 21 h old and had never
//! respawned; `journalctl -u nostromo-flagxo` held exactly ONE line for the period. The
//! credential had been established by copying the operator's own
//! `~/.nostromo-review-agent/.credentials.json` into `/home/reviewer`, so two logins shared one OAuth
//! grant — and Claude's refresh token rotates and is single-use, so the loser of the race
//! wrote back `accessToken: ""` / `refreshToken: ""` / `expiresAt: 0`. Every turn then
//! ended `Failed to authenticate`, and because `is_turn_end()` is
//! `matches!(self, Result{..})`, every failure was counted as a completed turn.
//!
//! Nothing in the console could see any of it, because nothing in the console could see
//! the Flag XO at all. These tests assert the two properties that fixes that:
//!
//! 1. the beat actually crosses the login boundary, bearer-authenticated; and
//! 2. **absence is legible** — the console derives staleness from its own receipt clock,
//!    so a driver that stops sending goes DARK rather than freezing on its last verdict.

use std::net::SocketAddr;
use std::sync::Arc;

use flagbridge::server::{app, flagxo_beat_router, Auth, FleetManager};
use serde_json::json;

const TOKEN: &str = "flag-beat-test-token-0123456789";

async fn serve() -> (SocketAddr, Arc<FleetManager>, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    let manager = Arc::new(FleetManager::new(
        dir.path().into(),
        "flag-beat-test".into(),
    ));
    let auth = Arc::new(Auth::new("sekret".into()));
    let router =
        app(manager.clone(), auth).merge(flagxo_beat_router(manager.clone(), TOKEN.to_string()));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let bound = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    (bound, manager, dir)
}

fn beat_body() -> serde_json::Value {
    json!({
        "flag_id": "flagxo-reviewnode",
        "sent_at_ms": 1,
        "child_pid": 2452321,
        "child_alive": true,
        "turns_ok": 12,
        "turns_failed": 0,
        "consecutive_failures": 0,
        "last_turn_ok": true,
        "cost_usd_total": 1.23,
        "auth": {"logged_in": true, "auth_method": "oauth_token"},
    })
}

/// **The guard against a silent authentication bypass.**
///
/// `route_layer` applies only to routes registered BEFORE it; a route added afterwards is
/// unauthenticated, and axum neither panics nor warns (its emptiness panic does not fire
/// on a non-empty router). Nothing else in the suite would notice such a reorder, so this
/// test is the only thing standing between a refactor and an unauthenticated ingest that
/// lets anyone on the box forge the Flag XO's health.
#[tokio::test]
async fn beat_ingest_is_401_without_the_bearer() {
    let (bound, manager, _d) = serve().await;
    let http = reqwest::Client::new();

    let no_auth = http
        .post(format!("http://{bound}/flagxo/beat"))
        .json(&beat_body())
        .send()
        .await
        .unwrap();
    assert_eq!(
        no_auth.status(),
        401,
        "an unauthenticated beat must be refused"
    );

    let wrong = http
        .post(format!("http://{bound}/flagxo/beat"))
        .bearer_auth("not-the-token")
        .json(&beat_body())
        .send()
        .await
        .unwrap();
    assert_eq!(wrong.status(), 401, "a wrong bearer must be refused");

    // Non-vacuity: the refusals above must be the GUARD talking, not a broken route that
    // refuses everything. Without this the test would pass just as well if the endpoint
    // did not exist at all.
    let ok = http
        .post(format!("http://{bound}/flagxo/beat"))
        .bearer_auth(TOKEN)
        .json(&beat_body())
        .send()
        .await
        .unwrap();
    assert_eq!(ok.status(), 200, "the correct bearer must be ACCEPTED");
    assert_eq!(
        manager.flagxo_snapshot()["state"],
        "live",
        "and the accepted beat must actually land"
    );
}

/// The read side is cookie-gated like every other `/api/*`, and — critically — a Flag XO
/// that has never been heard from is `dark` + `ever_seen:false`, not a silent success.
#[tokio::test]
async fn api_flagxo_is_session_gated_and_never_seen_reads_dark_not_healthy() {
    let (bound, manager, _d) = serve().await;
    let http = reqwest::Client::new();

    let r = http
        .get(format!("http://{bound}/api/flagxo"))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401, "the browser read is session-gated");

    // The snapshot itself, before any beat has arrived.
    let s = manager.flagxo_snapshot();
    assert_eq!(
        s["ok"], true,
        "the READ succeeded — `ok` is never a health verdict"
    );
    assert_eq!(s["state"], "dark", "never seen is DARK, never LIVE");
    assert_eq!(
        s["ever_seen"], false,
        "…and distinguishable from a driver that died"
    );
    assert!(
        s["beat_age_ms"].is_null(),
        "a fabricated 0 age would read as 'just heard from it'"
    );
    assert!(s["console_started_ms"].as_i64().unwrap() > 0);
    // The response shape is the SAME in every branch. An absent `work` here would force
    // every consumer to special-case never-seen — reintroducing, in this endpoint's own
    // contract, the present-vs-absent ambiguity it exists to remove.
    assert_eq!(
        s["work"], "unproven",
        "`work` is present in every branch, never omitted"
    );
}

/// **The load-bearing property: absence must be legible.**
///
/// Staleness is derived at READ time from the console's own clock. A stored verdict could
/// only ever be written by a *living* driver, so the instant the driver died its last
/// `"live"` would freeze on the wall and stay green forever — which is precisely the
/// 21-hour failure, reproduced in a new place.
#[tokio::test]
async fn staleness_is_derived_from_arrival_so_a_driver_that_stops_goes_dark() {
    let (_b, manager, _d) = serve().await;
    manager.record_flagxo_beat(beat_body());
    let fresh = manager.flagxo_snapshot();
    assert_eq!(fresh["state"], "live");
    assert_eq!(fresh["work"], "yes");

    // Age the beat by rewriting only its receipt time — exactly what the passage of time
    // does to a driver that has stopped POSTing.
    manager.set_flagxo_beat_received_for_test(
        flagbridge::server::now_ms_for_test()
            - (flagbridge::flagxo::beat::BEAT_DARK_SECS + 5) * 1000,
    );
    let dead = manager.flagxo_snapshot();
    assert_eq!(
        dead["state"], "dark",
        "a driver that stopped sending must go DARK on its own — no writer required"
    );
    assert_eq!(dead["ever_seen"], true, "but we still know it once existed");
    assert!(dead["beat_age_ms"].as_i64().unwrap() > 0);

    // The middle band exists too, or `live` and `dark` would be the only states and a
    // single missed beat would look like death.
    manager.set_flagxo_beat_received_for_test(
        flagbridge::server::now_ms_for_test()
            - (flagbridge::flagxo::beat::BEAT_STALE_SECS + 5) * 1000,
    );
    assert_eq!(manager.flagxo_snapshot()["state"], "stale");
}

/// **The subtlest property, and the one the outage turned on.** A beat ARRIVING proves
/// the driver process is alive. It does NOT prove the AI tier works. For 21 hours the
/// driver was alive and dispatching on cadence while every single turn failed — so a
/// console that renders "beating ⇒ healthy" would have shown green throughout.
#[tokio::test]
async fn a_beating_driver_whose_turns_all_fail_is_not_reported_as_working() {
    let (_b, manager, _d) = serve().await;
    manager.record_flagxo_beat(json!({
        "flag_id": "flagxo-reviewnode",
        "child_alive": true,
        // The real shape of the outage: alive, dispatching, and producing nothing.
        "turns_ok": 0,
        "turns_failed": 42,
        "consecutive_failures": 42,
        "last_turn_ok": false,
        "cost_usd_total": 0.0,
        "last_failure": "Failed to authenticate: OAuth session expired and could not be refreshed",
    }));
    let s = manager.flagxo_snapshot();
    assert_eq!(
        s["state"], "live",
        "the transport IS live — that much is true"
    );
    assert_eq!(
        s["work"], "no",
        "but the tier is NOT working, and the two must not share one green light"
    );
    assert_eq!(s["last_turn_ok"], false);
    let reason = s["reason"].as_str().unwrap();
    assert!(
        reason.contains("42") && reason.contains("FAILED"),
        "the reason must name the failure, not merely imply it: {reason}"
    );

    // The control: an otherwise identical beat that IS working must read as working, or
    // `working:false` would be a constant and would diagnose nothing.
    manager.record_flagxo_beat(beat_body());
    assert_eq!(manager.flagxo_snapshot()["work"], "yes");
}

/// The console must never re-publish driver-supplied fields as if it had derived them —
/// otherwise a driver could assert its own freshness.
#[tokio::test]
async fn console_derived_fields_cannot_be_spoofed_by_the_driver_payload() {
    let (_b, manager, _d) = serve().await;
    manager.record_flagxo_beat(json!({
        // A driver claiming to be healthy and recent, with a wildly future clock.
        "state": "live",
        "beat_age_ms": 0,
        "work": "yes",
        "sent_at_ms": 99_999_999_999_999i64,
        "turns_ok": 0,
        "turns_failed": 99,
        "consecutive_failures": 99,
    }));
    manager.set_flagxo_beat_received_for_test(
        flagbridge::server::now_ms_for_test()
            - (flagbridge::flagxo::beat::BEAT_DARK_SECS + 5) * 1000,
    );
    let s = manager.flagxo_snapshot();
    assert_eq!(
        s["state"], "dark",
        "the console's own receipt clock wins over anything the driver claims"
    );
    assert_eq!(s["work"], "unproven");
    // The driver's claims survive only inside `beat`, quarantined from the verdict.
    assert_eq!(s["beat"]["state"], "live");
}

/// **Regression for a false green found by running the real thing, not by a test.**
///
/// The first live beat after deploying this feature reported the tier as WORKING while
/// its `claude` had no credential whatsoever (`auth.logged_in: false`, `authMethod:
/// "none"`). The verdict was a boolean, so a driver that had not yet FAILED a turn —
/// because it had not yet attempted one — was indistinguishable from one that had
/// SUCCEEDED. Every restart opens exactly that window, and it is 30 minutes wide.
#[tokio::test]
async fn a_tier_with_no_credential_is_never_reported_as_working() {
    let (_b, manager, _d) = serve().await;
    manager.record_flagxo_beat(json!({
        "flag_id": "flagxo-reviewnode",
        "child_alive": true,
        // Freshly restarted: nothing has happened yet in either direction.
        "turns_ok": 0,
        "turns_failed": 0,
        "consecutive_failures": 0,
        "auth": {"logged_in": false, "auth_method": "none"},
    }));
    let s = manager.flagxo_snapshot();
    assert_eq!(s["state"], "live", "the driver IS beating");
    assert_eq!(
        s["work"], "no",
        "but a tier with no credential cannot work, and must not wait 30 minutes to say so"
    );
    assert!(
        s["reason"].as_str().unwrap().contains("NOT LOGGED IN"),
        "and the reason must name the credential: {}",
        s["reason"]
    );
}

/// The three-valued answer is genuinely three-valued: `unproven` must be reachable and
/// distinct from both. A tri-state that only ever returns two values is a bool with extra
/// steps, and would re-open the gap above.
#[tokio::test]
async fn work_is_three_valued_and_unproven_is_reachable() {
    let (_b, manager, _d) = serve().await;
    // Logged in, restarted, no turn yet: not proven working, but nothing is wrong either.
    manager.record_flagxo_beat(json!({
        "turns_ok": 0,
        "turns_failed": 0,
        "consecutive_failures": 0,
        "auth": {"logged_in": true, "auth_method": "oauth_token"},
    }));
    assert_eq!(
        manager.flagxo_snapshot()["work"],
        "unproven",
        "no turn has completed — that is neither yes nor no"
    );
    manager.record_flagxo_beat(json!({
        "turns_ok": 3,
        "consecutive_failures": 0,
        "auth": {"logged_in": true},
    }));
    assert_eq!(manager.flagxo_snapshot()["work"], "yes");
    manager.record_flagxo_beat(json!({
        "turns_ok": 0,
        "consecutive_failures": 5,
        "auth": {"logged_in": true},
    }));
    assert_eq!(manager.flagxo_snapshot()["work"], "no");
}
