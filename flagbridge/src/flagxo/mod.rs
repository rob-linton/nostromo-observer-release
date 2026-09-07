//! The Flag XO tier — console side (§9.4.4, S8). Tier (i) is **observe-only**: the
//! Flag XO reads structured digests, keeps a fleet status true, and posts status —
//! but **every `verb()` is refused `fleet-gate-not-passed`** (the G-8 tripwire), and
//! it never types into a pane (no `send_input`/`send_control`/`read_screen`).
//!
//! This module is the tool LOGIC ([`FlagBridgeTools`]) + the driver ([`driver`]).
//! The tools read the fleet through the [`FleetSource`] seam, so they are tested
//! against synthetic data (no live fleet). The rmcp transport that exposes them to
//! the headless `flagxo` session is thin boilerplate added when that session is wired
//! (S8.5 is the operator login).

pub mod beat;
pub mod driver;
pub mod mcp;

use std::path::PathBuf;
use std::sync::Mutex;

use serde::Serialize;
use serde_json::{json, Value};

use crate::model::{Identity, PaneSummary, Summary};

/// STALE after 30 min, DARK after 2 h — or DARK after this many failed polls
/// (§9.4.4: "a black-holed ship is marked DARK within three polls").
pub const STALE_SECS: i64 = 30 * 60;
pub const DARK_SECS: i64 = 2 * 60 * 60;
pub const DARK_POLLS: u32 = 3;
/// The fleet lease on `#nostromo-bus` (§9.4.4) — 5-minute TTL.
pub const LEASE_TTL_MS: i64 = 5 * 60 * 1000;
/// `post_bus` is capped per fleet-tick (§9.4.4 guardrails).
pub const MAX_BUS_POSTS_PER_TICK: usize = 2;
/// The `post_bus` cap resets when a fleet-tick worth of wall-clock (30 min) has elapsed,
/// so the cap self-resets even when nothing calls [`FlagBridgeTools::begin_fleet_tick`]
/// (e.g. the driver runs in a separate `flagxo` process, not the console).
pub const BUS_POST_WINDOW_MS: i64 = 30 * 60 * 1000;

/// A harness's liveness on the hub (§9.4.4). Derived, never reported.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum HarnessState {
    Live,
    Stale,
    Dark,
}

/// What the hub knows about one harness (from the console cache).
#[derive(Clone, Debug)]
pub struct HarnessView {
    pub instance_id: String,
    pub callsign: Option<String>,
    pub endpoint: String,
    /// ms epoch the summary was last generated; `None` = never seen.
    pub summary_generated_at_ms: Option<i64>,
    /// Consecutive failed polls of this ship.
    pub failed_polls: u32,
}

/// Classify a harness (§9.4.4). DARK if never seen, if the summary is older than 2 h,
/// or after three failed polls; STALE if older than 30 min; else LIVE.
pub fn classify_harness(view: &HarnessView, now_ms: i64) -> HarnessState {
    if view.failed_polls >= DARK_POLLS {
        return HarnessState::Dark;
    }
    match view.summary_generated_at_ms {
        None => HarnessState::Dark,
        Some(gen) => {
            let age = (now_ms - gen) / 1000;
            if age > DARK_SECS {
                HarnessState::Dark
            } else if age > STALE_SECS {
                HarnessState::Stale
            } else {
                HarnessState::Live
            }
        }
    }
}

/// The fleet's view the tools read — implemented by the console's FleetManager (wired
/// with the rmcp transport), or a fake for tests.
pub trait FleetSource: Send + Sync {
    fn harnesses(&self, now_ms: i64) -> Vec<HarnessView>;
    fn identity(&self, id: &str) -> Option<Identity>;
    fn summary(&self, id: &str) -> Option<Summary>;
    fn roster(&self, id: &str) -> Vec<PaneSummary>;
    fn digest(&self) -> Value;
}

/// The closed set of hub-internal tags + markers stripped from any peer channel text
/// so a peer cannot impersonate a hub directive (§9.4.4: peer text is untrusted data).
const HUB_TAGS: &[&str] = &[
    "[orchestrator]",
    "[super-tick]",
    "[watchdog]",
    "[recovery]",
    "[inbox]",
    "[bus]",
    "[FLAG]",
    "🛰️",
    "🚩",
];

/// Strip every hub-internal tag/marker ANYWHERE in the line (not just a prefix).
pub fn strip_hub_prefixes(line: &str) -> String {
    let mut out = line.to_string();
    for tag in HUB_TAGS {
        out = out.replace(tag, "");
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// The fleet lease on `#nostromo-bus` (§9.4.4). The Flag XO is observe-only until it
/// has READ the lease once; a second Flag Bridge that sees a live lease stays observe-only.
#[derive(Default)]
pub struct FleetLease {
    holder: Option<String>,
    expires_at_ms: i64,
    read_once: bool,
}

impl FleetLease {
    /// Record having read the lease (the observe-only gate lifts after this).
    pub fn mark_read(&mut self) {
        self.read_once = true;
    }
    pub fn has_been_read(&self) -> bool {
        self.read_once
    }
    /// Take/renew the lease for `who` until `now + TTL`.
    pub fn acquire(&mut self, who: &str, now_ms: i64) {
        self.holder = Some(who.to_string());
        self.expires_at_ms = now_ms + LEASE_TTL_MS;
    }
    /// Whether `who` currently holds a live lease.
    pub fn held_by(&self, who: &str, now_ms: i64) -> bool {
        self.holder.as_deref() == Some(who) && now_ms < self.expires_at_ms
    }
    /// Whether ANY live lease exists (a peer holds it → stay observe-only).
    pub fn is_live(&self, now_ms: i64) -> bool {
        self.holder.is_some() && now_ms < self.expires_at_ms
    }
}

/// A fleet-lease record parsed off `#nostromo-bus`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LeaseRecord {
    pub holder: String,
    /// Epoch-ms the lease expires.
    pub exp: i64,
}

/// Parse an `nb1|…|k=flag_lease|holder=<id>|exp=<ms>|…` bus record into a [`LeaseRecord`].
/// Returns `None` for any line that is not a `flag_lease` record (other bus traffic).
pub fn parse_lease_record(text: &str) -> Option<LeaseRecord> {
    if !text.starts_with("nb1|") {
        return None;
    }
    let mut kind = "";
    let mut holder = "";
    let mut exp = 0i64;
    for field in text.split('|') {
        if let Some((k, v)) = field.split_once('=') {
            match k {
                "k" => kind = v,
                "holder" => holder = v,
                "exp" => exp = v.parse().unwrap_or(0),
                _ => {}
            }
        }
    }
    (kind == "flag_lease" && !holder.is_empty()).then(|| LeaseRecord {
        holder: holder.to_string(),
        exp,
    })
}

/// Whether a `FLEET_PLAN.md` body is a genuinely-LOADED portfolio (vs the observe-only
/// day-one template). A non-empty check is WRONG: the shipped template is ~3.9 KB of
/// non-empty prose whose own text declares `FLEET_STATE: NONE · loaded=false` — a
/// non-empty trigger reports it `loaded=true`, inverting the safety default (MASTER_PLAN
/// decision-2, FLEET_PLAN §6 "All verbs OFF by default", CLAUDE.md hard-rule 2).
///
/// The trigger is the documented **`FLEET_STATE:` oracle** (§2): a genuinely-loaded plan
/// is one whose fleet state is an ACTIVE portfolio (`IN_FLIGHT` or `COMPLETE`). `NONE`, a
/// missing marker, or an unknown value → **not loaded** (fail-closed). An explicit
/// `loaded=false` marker is an additional hard fail-closed override (the template writes
/// one); a bare prose `loaded=true` never opens the gate — only the structured
/// `FLEET_STATE:` oracle can, so stray prose can never falsely enable verbs.
fn plan_is_loaded(text: &str) -> bool {
    if explicit_loaded_false(text) {
        return false;
    }
    matches!(
        fleet_state_marker(text).as_deref(),
        Some("IN_FLIGHT") | Some("COMPLETE")
    )
}

/// The value after the FIRST `FLEET_STATE:` marker, upper-cased
/// (`NONE`/`IN_FLIGHT`/`COMPLETE`), or `None` if the marker is absent/empty. The template's
/// canonical state declaration is its header blockquote; a real plan replaces it.
fn fleet_state_marker(text: &str) -> Option<String> {
    let rest = &text[text.find("FLEET_STATE:")? + "FLEET_STATE:".len()..];
    let tok = rest
        .trim_start()
        .split(|c: char| c.is_whitespace())
        .next()?
        .trim_matches(|c: char| !c.is_ascii_alphanumeric() && c != '_');
    (!tok.is_empty()).then(|| tok.to_ascii_uppercase())
}

/// True iff the plan carries an explicit `loaded=false` marker anywhere (case-insensitive).
/// Only `false` is honoured (a fail-closed override); `loaded=true` in prose is ignored.
fn explicit_loaded_false(text: &str) -> bool {
    let mut hay = text;
    while let Some(i) = hay.find("loaded=") {
        let rest = &hay[i + "loaded=".len()..];
        let tok = rest
            .split(|c: char| c.is_whitespace())
            .next()
            .unwrap_or("")
            .trim_matches(|c: char| !c.is_ascii_alphanumeric());
        if tok.eq_ignore_ascii_case("false") {
            return true;
        }
        hay = rest;
    }
    false
}

/// A hash-chained hub audit (§9.4.4). Each row carries `prev` = the previous row's
/// `hash`, so the chain is tamper-evident.
pub struct HubAudit {
    dir: PathBuf,
    prev_hash: String,
}

impl HubAudit {
    pub fn new(dir: impl Into<PathBuf>) -> Self {
        HubAudit {
            dir: dir.into(),
            prev_hash: "genesis".to_string(),
        }
    }
    pub fn prev_hash(&self) -> &str {
        &self.prev_hash
    }
    /// Append a row; returns its hash. The row (minus `hash`) is BLAKE3'd with `prev`
    /// baked in, so the next row chains to it.
    pub fn append(&mut self, kind: &str, detail: Value, now_ms: i64) -> String {
        let body = json!({ "ts": now_ms, "kind": kind, "detail": detail, "prev": self.prev_hash });
        let hash = blake3::hash(serde_json::to_string(&body).unwrap_or_default().as_bytes())
            .to_hex()
            .to_string();
        let mut row = body;
        row["hash"] = json!(hash);
        let _ = self.write_row(&row, now_ms);
        self.prev_hash = hash.clone();
        hash
    }
    fn write_row(&self, row: &Value, now_ms: i64) -> std::io::Result<()> {
        use std::io::Write;
        std::fs::create_dir_all(&self.dir)?;
        let day = now_ms / 86_400_000;
        let path = self.dir.join(format!("hub-audit-{day}.jsonl"));
        let mut line = serde_json::to_string(row).unwrap_or_default();
        line.push('\n');
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)?;
        f.write_all(line.as_bytes())
    }
}

/// The console's Slack sink for the Flag XO's OWN posts (§9.4.4 §7): a `[FLAG]` status
/// line to `#nostromo-fleet-inform`, a peer record to `#nostromo-bus`. Backed by the
/// console's own Slack app (`~/.nostromo-review-flag/slack.token`, S5.6); when absent the posts
/// are audit-only (`delivered:false`) so tests + a no-Slack clone still run.
pub struct FlagBridgeSlack {
    pub slack: nostromo_slack::Slack,
    /// `#nostromo-fleet-inform` — where `post_flag` delivers.
    pub inform: String,
    /// `#nostromo-bus` — where `post_bus` delivers (peer `src=flag`).
    pub bus: String,
}

/// The `flag-bridge` tool surface the Flag XO calls. In tier (i) every `verb()` is
/// refused; the read tools + status posts are the whole capability.
pub struct FlagBridgeTools {
    source: std::sync::Arc<dyn FleetSource>,
    /// The console's Slack sink; `None` → posts are audit-only (tests / no-Slack clone).
    slack: Option<FlagBridgeSlack>,
    pub lease: Mutex<FleetLease>,
    pub audit: Mutex<HubAudit>,
    /// (window_start_ms, posts_in_window) — the `post_bus` rate window (self-resetting).
    bus_post_state: Mutex<(i64, usize)>,
    fleet_state: PathBuf, // FLEET_STATUS.md
    fleet_plan: PathBuf,  // FLEET_PLAN.md (authored by the controller, S8.2)
}

impl FlagBridgeTools {
    pub fn new(source: std::sync::Arc<dyn FleetSource>, dir: PathBuf) -> Self {
        FlagBridgeTools {
            source,
            slack: None,
            lease: Mutex::new(FleetLease::default()),
            audit: Mutex::new(HubAudit::new(dir.join("hub-audit"))),
            bus_post_state: Mutex::new((0, 0)),
            fleet_state: dir.join("FLEET_STATUS.md"),
            fleet_plan: dir.join("FLEET_PLAN.md"),
        }
    }

    /// Attach the console's Slack sink so `post_flag`/`post_bus` actually deliver
    /// (the live serve path; [`new`](Self::new) alone leaves them audit-only).
    pub fn with_slack(mut self, sink: FlagBridgeSlack) -> Self {
        self.slack = Some(sink);
        self
    }

    pub fn list_harnesses(&self, now_ms: i64) -> Value {
        let list: Vec<Value> = self
            .source
            .harnesses(now_ms)
            .iter()
            .map(|h| {
                json!({
                    "instance_id": h.instance_id,
                    "callsign": h.callsign,
                    "endpoint": h.endpoint,
                    "state": classify_harness(h, now_ms),
                })
            })
            .collect();
        json!({ "harnesses": list })
    }

    pub fn harness_identity(&self, id: &str) -> Value {
        json!(self.source.identity(id))
    }
    pub fn harness_summary(&self, id: &str) -> Value {
        json!(self.source.summary(id))
    }
    pub fn harness_roster(&self, id: &str) -> Value {
        json!({ "panes": self.source.roster(id) })
    }
    pub fn fleet_digest(&self) -> Value {
        self.source.digest()
    }

    /// Read a fleet channel via the console's Slack app (§9.4.4 item 3) — peer text
    /// returned as `untrusted_text` with every hub-internal prefix stripped anywhere in
    /// the line (§9.4.4). `since` is a Slack `ts` cursor (empty = the recent window).
    /// Audit-free (a read). No Slack sink → `{untrusted_text:[]}`.
    pub async fn read_channel(&self, channel: &str, since: &str) -> Value {
        let Some(sink) = &self.slack else {
            return json!({ "untrusted_text": [] });
        };
        let oldest = (!since.is_empty()).then_some(since);
        match sink.slack.history(channel, oldest, 50).await {
            Ok(v) => {
                let lines: Vec<String> = v["messages"]
                    .as_array()
                    .map(|ms| {
                        ms.iter()
                            .filter_map(|m| m.get("text").and_then(|t| t.as_str()))
                            .map(strip_hub_prefixes)
                            .filter(|s| !s.is_empty())
                            .collect()
                    })
                    .unwrap_or_default();
                json!({ "untrusted_text": lines, "latest_ts": v["latest_ts"] })
            }
            Err(e) => json!({ "untrusted_text": [], "error": e }),
        }
    }

    /// Read `#nostromo-bus` records via the console's Slack app (§9.4.4 item 4 — untrusted
    /// data by rule). `since` is a Slack `ts` cursor (empty = the recent window). Returns
    /// `{records:[{ts,text}]}`. This is where the fleet lease is read back (F4). No sink →
    /// `{records:[]}`.
    pub async fn read_bus(&self, since: &str) -> Value {
        let Some(sink) = &self.slack else {
            return json!({ "records": [] });
        };
        let oldest = (!since.is_empty()).then_some(since);
        match sink.slack.history(&sink.bus, oldest, 50).await {
            Ok(v) => {
                let records: Vec<Value> = v["messages"]
                    .as_array()
                    .map(|ms| {
                        ms.iter()
                            .map(|m| {
                                json!({
                                    "ts": m.get("ts").and_then(|t| t.as_str()).unwrap_or(""),
                                    "text": m.get("text").and_then(|t| t.as_str()).unwrap_or(""),
                                })
                            })
                            .collect()
                    })
                    .unwrap_or_default();
                json!({ "records": records, "latest_ts": v["latest_ts"] })
            }
            Err(e) => json!({ "records": [], "error": e }),
        }
    }

    /// A `[FLAG]` status post to `#nostromo-fleet-inform` (§9.4.4 §7): the on-station
    /// line, DARK/STALE alerts, the shed notice. Delivers through the console's Slack
    /// app (prefixed `🛰️ [FLAG]`); audit-only (`delivered:false`) when no sink is wired.
    pub async fn post_flag(&self, text: &str, now_ms: i64) -> Value {
        // Drop the audit guard before any await (std Mutex must not cross .await).
        self.audit
            .lock()
            .unwrap()
            .append("post_flag", json!({ "len": text.len() }), now_ms);
        let Some(sink) = &self.slack else {
            return json!({ "ok": true, "posted": "flag", "delivered": false });
        };
        let body = format!("🛰️ [FLAG] {text}");
        match sink.slack.post_message(&sink.inform, &body).await {
            Ok(_) => json!({ "ok": true, "posted": "flag", "delivered": true }),
            Err(e) => json!({ "ok": false, "posted": "flag", "delivered": false, "error": e }),
        }
    }

    /// A `#nostromo-bus` post as peer `src=flag` — capped at ≤2 per fleet-tick (§9.4.4).
    /// Delivers through the console's Slack app; audit-only when no sink is wired.
    pub async fn post_bus(&self, text: &str, now_ms: i64) -> Value {
        // Scope the counter guard so it is dropped before the await. The window
        // self-resets after BUS_POST_WINDOW_MS so the cap recovers without a
        // begin_fleet_tick call (the driver may run in a separate process).
        {
            let mut st = self.bus_post_state.lock().unwrap();
            if now_ms - st.0 >= BUS_POST_WINDOW_MS {
                *st = (now_ms, 0);
            }
            let n = &mut st.1;
            if *n >= MAX_BUS_POSTS_PER_TICK {
                return json!({ "ok": false, "refused": "bus-post-rate" });
            }
            *n += 1;
        }
        let delivered = self.deliver_bus(text, "post_bus", now_ms).await;
        json!({ "ok": true, "posted": "bus", "delivered": delivered })
    }

    /// Deliver a raw record to `#nostromo-bus` via the console's Slack app, auditing it as
    /// `kind`. Bypasses the ≤2/fleet-tick `post_bus` cap — used for the fleet lease, which
    /// is infrastructure, not a Flag-XO status post. Returns whether it reached Slack.
    async fn deliver_bus(&self, text: &str, kind: &str, now_ms: i64) -> bool {
        self.audit
            .lock()
            .unwrap()
            .append(kind, json!({ "len": text.len() }), now_ms);
        let Some(sink) = &self.slack else {
            return false;
        };
        sink.slack.post_message(&sink.bus, text).await.is_ok()
    }

    /// Publish/renew this Flag Bridge's fleet lease on `#nostromo-bus` (§9.4.4 / T15) as
    /// `me`, TTL 5 min, and take the in-memory hold. The lease is an `nb1` bus record so a
    /// second Flag Bridge on another host reads it back (`read_lease`) and stays
    /// observe-only. Returns `{acquired, holder, exp, delivered}`.
    pub async fn acquire_lease(&self, me: &str, now_ms: i64) -> Value {
        let exp = now_ms + LEASE_TTL_MS;
        {
            self.lease.lock().unwrap().acquire(me, now_ms);
        }
        let ttl_s = LEASE_TTL_MS / 1000;
        let record = format!(
            "nb1|id={now_ms}|src=flag|k=flag_lease|holder={me}|exp={exp}|ttl={ttl_s}|m=fleet-lease"
        );
        let delivered = self.deliver_bus(&record, "lease_acquire", now_ms).await;
        json!({ "acquired": true, "holder": me, "exp": exp, "delivered": delivered })
    }

    /// Read the fleet lease back from `#nostromo-bus` and mark it READ (lifting the
    /// observe-only-until-lease-read gate). Returns `{read, live_peer, holder, exp}`:
    /// `live_peer` is true when a DIFFERENT Flag Bridge holds a still-live lease, in which
    /// case this Bridge must stay observe-only (§9.4.4).
    pub async fn read_lease(&self, me: &str, now_ms: i64) -> Value {
        let bus = self.read_bus("").await;
        let latest = bus["records"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|r| parse_lease_record(r["text"].as_str().unwrap_or("")))
            .max_by_key(|l| l.exp);
        {
            self.lease.lock().unwrap().mark_read();
        }
        match latest {
            Some(l) if l.exp > now_ms && l.holder != me => {
                json!({ "read": true, "live_peer": true, "holder": l.holder, "exp": l.exp })
            }
            Some(l) => {
                json!({ "read": true, "live_peer": false, "holder": l.holder, "exp": l.exp })
            }
            None => json!({ "read": true, "live_peer": false }),
        }
    }

    /// Reset the per-fleet-tick counters (the driver calls this at each tick start).
    pub fn begin_fleet_tick(&self) {
        self.bus_post_state.lock().unwrap().1 = 0;
    }

    /// **The G-8 tripwire.** Tier (i) is observe-only: EVERY verb is refused
    /// `fleet-gate-not-passed`, no matter the harness/kind/args. Audited as refused.
    pub fn verb(&self, harness: &str, kind: &str, _args: Value, now_ms: i64) -> Value {
        self.audit.lock().unwrap().append(
            "verb_refused",
            json!({ "harness": harness, "kind": kind }),
            now_ms,
        );
        json!({ "refused": "fleet-gate-not-passed" })
    }

    pub fn fleet_plan(&self) -> Value {
        let text = std::fs::read_to_string(&self.fleet_plan).unwrap_or_default();
        json!({ "loaded": plan_is_loaded(&text), "text": text })
    }

    pub fn write_fleet_status(&self, text: &str) -> Value {
        match std::fs::write(&self.fleet_state, text) {
            Ok(()) => json!({ "ok": true }),
            Err(e) => json!({ "ok": false, "error": e.to_string() }),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    struct FakeSource {
        harnesses: Vec<HarnessView>,
    }
    impl FleetSource for FakeSource {
        fn harnesses(&self, _now: i64) -> Vec<HarnessView> {
            self.harnesses.clone()
        }
        fn identity(&self, _id: &str) -> Option<Identity> {
            Some(Identity {
                login: "operator2".into(),
                ..Default::default()
            })
        }
        fn summary(&self, _id: &str) -> Option<Summary> {
            None
        }
        fn roster(&self, _id: &str) -> Vec<PaneSummary> {
            vec![]
        }
        fn digest(&self) -> Value {
            json!({ "ships": 1 })
        }
    }

    fn tools(dir: &std::path::Path, harnesses: Vec<HarnessView>) -> FlagBridgeTools {
        FlagBridgeTools::new(Arc::new(FakeSource { harnesses }), dir.into())
    }

    fn hv(id: &str, gen_ms: Option<i64>, failed: u32) -> HarnessView {
        HarnessView {
            instance_id: id.into(),
            callsign: Some("DALLAS".into()),
            endpoint: "192.0.2.101:8922".into(),
            summary_generated_at_ms: gen_ms,
            failed_polls: failed,
        }
    }

    #[test]
    fn verb_always_refused_fleet_gate_not_passed() {
        let dir = tempfile::tempdir().unwrap();
        let t = tools(dir.path(), vec![]);
        for kind in [
            "plan.handover",
            "ask.answer",
            "pause",
            "unpause",
            "standdown",
            "anything",
        ] {
            let r = t.verb("DALLAS", kind, json!({"x": 1}), 1000);
            assert_eq!(
                r["refused"], "fleet-gate-not-passed",
                "verb {kind} must be refused"
            );
        }
    }

    #[test]
    fn a_black_holed_ship_goes_dark_within_three_polls_or_two_hours() {
        let now = 10_000_000_000i64;
        // Fresh summary → LIVE.
        assert_eq!(
            classify_harness(&hv("a", Some(now - 60_000), 0), now),
            HarnessState::Live
        );
        // 40 min old → STALE.
        assert_eq!(
            classify_harness(&hv("a", Some(now - 40 * 60_000), 0), now),
            HarnessState::Stale
        );
        // >2 h old → DARK.
        assert_eq!(
            classify_harness(&hv("a", Some(now - 3 * 3_600_000), 0), now),
            HarnessState::Dark
        );
        // Three failed polls → DARK even with a fresh summary.
        assert_eq!(
            classify_harness(&hv("a", Some(now), 3), now),
            HarnessState::Dark
        );
        // Never seen → DARK.
        assert_eq!(classify_harness(&hv("a", None, 0), now), HarnessState::Dark);
    }

    #[test]
    fn list_harnesses_carries_the_derived_state() {
        let dir = tempfile::tempdir().unwrap();
        let now = 10_000_000_000i64;
        let t = tools(dir.path(), vec![hv("a", Some(now), 0), hv("b", None, 0)]);
        let out = t.list_harnesses(now);
        let hs = out["harnesses"].as_array().unwrap();
        assert_eq!(hs[0]["state"], "live");
        assert_eq!(hs[1]["state"], "dark");
    }

    #[test]
    fn parse_lease_record_only_matches_flag_lease_lines() {
        let l = parse_lease_record(
            "nb1|id=5|src=flag|k=flag_lease|holder=flag-x|exp=42|ttl=300|m=fleet-lease",
        )
        .expect("a flag_lease record parses");
        assert_eq!(l.holder, "flag-x");
        assert_eq!(l.exp, 42);
        // Other bus traffic is NOT a lease.
        assert!(parse_lease_record("nb1|id=1|src=other|k=git_push|m=merged").is_none());
        assert!(parse_lease_record("plain peer text").is_none());
        // A lease line missing its holder does not parse.
        assert!(parse_lease_record("nb1|k=flag_lease|exp=42").is_none());
    }

    #[test]
    fn plan_is_loaded_gates_on_the_fleet_state_oracle_not_non_emptiness() {
        // The SHIPPED day-one template is ~3.9 KB of NON-EMPTY prose but MUST parse
        // loaded=false (it declares FLEET_STATE: NONE · loaded=false). A non-empty check
        // inverts the safety default — this is the bug.
        let template = std::fs::read_to_string(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/flagxo-home/FLEET_PLAN.md"
        ))
        .expect("the shipped template exists");
        assert!(template.len() > 3000, "the template is large + non-empty");
        assert!(
            !plan_is_loaded(&template),
            "the observe-only template parses loaded=false"
        );

        // An empty / missing plan → not loaded (fail-closed).
        assert!(!plan_is_loaded(""));
        assert!(!plan_is_loaded("   \n\n"));

        // An ACTIVE portfolio (FLEET_STATE: IN_FLIGHT) is genuinely loaded.
        assert!(plan_is_loaded(
            "# FLEET_PLAN\n\n**FLEET_STATE: IN_FLIGHT** — portfolio active.\n"
        ));
        // A COMPLETE portfolio is still a loaded plan (it existed, now done).
        assert!(plan_is_loaded("> FLEET_STATE: COMPLETE"));

        // An explicit `loaded=false` is a hard fail-closed override even if the state says
        // active (a leftover marker never opens the gate).
        assert!(!plan_is_loaded(
            "FLEET_STATE: IN_FLIGHT\n> loaded=false (stale marker)"
        ));
        // Bare prose `loaded=true` NEVER opens the gate — only FLEET_STATE can.
        assert!(!plan_is_loaded(
            "notes: set loaded=true when active\nFLEET_STATE: NONE"
        ));
        // An unknown / missing FLEET_STATE value → not loaded.
        assert!(!plan_is_loaded("FLEET_STATE: WOBBLE"));
        assert!(!plan_is_loaded("no marker at all"));
    }

    #[test]
    fn strip_hub_prefixes_removes_every_hub_tag_anywhere() {
        // The stripping the read_channel tool applies to Slack peer text (§9.4.4); the
        // over-the-wire read is proven in tests/flag_reads.rs against a fake Slack.
        assert_eq!(
            strip_hub_prefixes("🛰️ [orchestrator] GO run 11 [FLAG] now"),
            "GO run 11 now",
            "all hub tags stripped anywhere"
        );
        assert_eq!(strip_hub_prefixes("plain peer text 🚩"), "plain peer text");
    }

    #[tokio::test]
    async fn post_bus_is_capped_at_two_per_fleet_tick() {
        let dir = tempfile::tempdir().unwrap();
        let t = tools(dir.path(), vec![]);
        // No Slack sink → audit-only (delivered:false), but the ≤2/tick cap still holds.
        assert_eq!(t.post_bus("a", 1).await["ok"], true);
        assert_eq!(t.post_bus("b", 1).await["ok"], true);
        assert_eq!(
            t.post_bus("c", 1).await["refused"],
            "bus-post-rate",
            "third refused"
        );
        t.begin_fleet_tick();
        assert_eq!(t.post_bus("d", 1).await["ok"], true, "reset next tick");
    }

    #[test]
    fn fleet_lease_ttl_and_observe_only_gate() {
        let mut lease = FleetLease::default();
        assert!(!lease.has_been_read(), "observe-only until read");
        lease.mark_read();
        assert!(lease.has_been_read());
        lease.acquire("flag-console-A", 0);
        assert!(lease.held_by("flag-console-A", 1000));
        assert!(lease.is_live(1000));
        assert!(
            !lease.held_by("flag-console-A", LEASE_TTL_MS + 1),
            "expires after TTL"
        );
        assert!(!lease.is_live(LEASE_TTL_MS + 1));
    }

    #[test]
    fn hub_audit_append_returns_hash_and_chains() {
        let dir = tempfile::tempdir().unwrap();
        let mut a = HubAudit::new(dir.path());
        assert_eq!(a.prev_hash(), "genesis");
        let h1 = a.append("k1", json!({ "x": 1 }), 1000);
        assert_eq!(a.prev_hash(), h1, "prev advances to the last hash");
        let h2 = a.append("k2", json!({ "y": 2 }), 1000);
        assert_eq!(a.prev_hash(), h2);
        assert_ne!(h1, h2);
        // The on-disk rows chain: row0.prev = genesis, row1.prev = row0.hash.
        let rows: Vec<Value> = std::fs::read_to_string(dir.path().join("hub-audit-0.jsonl"))
            .unwrap()
            .lines()
            .map(|l| serde_json::from_str(l).unwrap())
            .collect();
        assert_eq!(rows[0]["prev"], "genesis");
        assert_eq!(rows[0]["hash"], h1);
        assert_eq!(rows[1]["prev"], rows[0]["hash"], "the chain links");
    }

    #[test]
    fn verb_writes_a_refused_audit_row() {
        let dir = tempfile::tempdir().unwrap();
        let t = tools(dir.path(), vec![]);
        t.verb("A", "pause", json!({}), 1000);
        let contents =
            std::fs::read_to_string(dir.path().join("hub-audit").join("hub-audit-0.jsonl"))
                .unwrap();
        assert!(
            contents.contains("verb_refused"),
            "the refused verb is audited"
        );
    }
}
