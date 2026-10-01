//! The fleet model derivations (§9.4.3) — S5.2, non-gated slice.
//!
//! Health, XO state and the ATTENTION list are **derived on the console**, not
//! reported by the ship. These are pure functions over the adapter's outputs
//! (identity, summary, roster, link state), so they are unit-tested against
//! synthetic data now and wired to the live [`crate::adapter::HarnessAdapter`]
//! event stream when w2's S4 bridge lands. `sub`/`unsub` (the other half of S5.2)
//! wait on flag-wire v1 (w2 S4.5) and are not here.
//!
//! The severity taxonomy below is authoritative and mirrors the browser sort in
//! `viewer/assets/ranking.mjs`: the Rust console computes each ship's alerts and
//! their severities; the browser only orders the cards it is handed.

use std::collections::HashSet;

use crate::adapter::SlotsView;
use crate::model::{ConsoleRecord, Health, LinkPath, PaneSummary, Summary, UnpairReason};

/// A turn frozen this long while `ready==false` is HUNG, not BUSY (§9.4.3, the
/// busy-stuck tell). Six minutes, as `/tick` Step 5's busy_stuck threshold for a frozen stream.
pub const HUNG_FROZEN_SECS: i64 = 360;

/// The XO's state, derived (§9.4.3). Never reported by the ship.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum XoState {
    /// No connected controller pane.
    Off,
    /// A turn is in flight (`ready==false`) and progressing.
    Busy,
    /// Idle at the prompt for `secs`.
    Idle { secs: i64 },
    /// Idle AND the summary are both older than 1.5× cadence (the `/loop` stall).
    Stalled,
    /// A turn is in flight but activity has been frozen ≥6 min (busy-stuck).
    Hung,
    /// Usage ≥100% — the account is capped, intentional idle.
    Parked,
    /// A human is at the box or on a console (or the pane is hard-paused).
    Operator,
    /// The plan is COMPLETE — DIRECTIVE #0 stop, intentional idle.
    PlanDone,
}

/// Find the controller (XO) pane in a roster. The wire role value is frozen
/// `controller` (§3 decision 3); the console maps it to the display word XO.
pub fn controller_pane(roster: &[PaneSummary]) -> Option<&PaneSummary> {
    roster.iter().find(|p| crate::role::is_controller(&p.role))
}

/// What a fleet TILE needs to render a ship's crew — the pane list plus which of
/// them is the XO (operator directive 2026-09-07: a tile is a full ship bridge,
/// itself able to tile that ship's terms, with a per-tile "XO only" vs "all crew
/// tiled" toggle). The `xo_pane_id` is what lets a tile honour that toggle without
/// re-deriving the role, and what tells it which pane to show when collapsed.
///
/// **Why this rides on the FLEET card and not only the drill-in.** `/api/ships/:id`
/// already carried the roster, but it also carries the `activity` and `bus` feeds:
/// measured live on reviewnode, that document is **120–354 KB** per ship (it varies with
/// how full the bounded rings are), of which the roster is **~2 KB, 1.6%**. A wall
/// that fetched it per ship to learn the pane list would move **0.7–2.1 MB per
/// refresh for six ships** to use 1.6% of it. Carrying the same roster on the fleet
/// card costs ~2 KB/ship — a six-ship wall goes from ~2 MB to ~13 KB.
///
/// The pane shape is deliberately the SAME [`PaneSummary`] the drill-in serves. A
/// slimmer tile-only projection would mean two different pane shapes in one API,
/// and a caller that learned the wrong one would be reading fields that are simply
/// absent rather than false — the harder bug to see.
#[derive(Debug, Clone, serde::Serialize)]
pub struct CrewTiles {
    /// The XO/controller pane id, or `None` when no controller pane is connected.
    pub xo_pane_id: Option<String>,
    /// Every crew pane, in roster order.
    pub panes: Vec<PaneSummary>,
}

/// Build the [`CrewTiles`] projection for a ship's roster.
pub fn crew_tiles(roster: &[PaneSummary]) -> CrewTiles {
    CrewTiles {
        xo_pane_id: controller_pane(roster).map(|p| p.id.clone()),
        panes: roster.to_vec(),
    }
}

/// Fold each worker's one-line topic out of the Mission summary and onto the pane it
/// belongs to, **joined by `pane_id`**.
///
/// # Why this exists
///
/// The crew chips rendered `DOCS-DEPLOY · Crew · ?` where the design shows
/// `CREW-1 · wiring the console UI · [Opus 4.8]`. The topic was never missing from the
/// console — it arrives every poll inside `summary.workers[]`, with real content
/// (`"batch-2 committed (1eecd81e9); hit 5h cap; re-kick next tick"`). It was simply
/// never folded onto the roster, so `PaneSummary::topic` stayed `None`.
///
/// **The join key is the whole point.** The summary's worker `label` is a COMPOSITE —
/// `"W1/sampleproject2"`, `"docs-deploy/sampleproject5"` — while the pane's label is the bare
/// `"sampleproject2"` / `"docs-deploy"`. Measured on the live docked ship, matching those
/// two by label intersects to the **empty set**: 0 of 5. Every worker also carries
/// `pane_id`, and that matches **5 of 5**. So a label join silently produces nothing on
/// every pane, which is exactly the failure shape that reaches the operator as a wall of
/// identical placeholders rather than as an error.
///
/// A pane's OWN topic wins when it has one (the broker's `set_pane_topic`); the summary
/// is the fallback. `current_step` backs up `topic` because a summary generator may fill
/// either.
pub fn with_summary_topics(roster: &[PaneSummary], summary: Option<&Summary>) -> Vec<PaneSummary> {
    let by_pane = summary_topics_by_pane(summary);
    roster
        .iter()
        .map(|p| {
            let mut p = p.clone();
            if p.topic.as_deref().unwrap_or("").trim().is_empty() {
                if let Some(t) = by_pane.get(&p.id) {
                    p.topic = Some(t.clone());
                }
            }
            p
        })
        .collect()
}

/// `pane_id -> topic` from the Mission summary's `workers[]`, skipping entries with no
/// usable text. Returns an empty map when the ship has reported no summary yet — the
/// chips then fall back to the role word, which is honest rather than blank.
fn summary_topics_by_pane(summary: Option<&Summary>) -> std::collections::HashMap<String, String> {
    let mut out = std::collections::HashMap::new();
    let Some(workers) = summary
        .and_then(|s| s.extra.get("workers"))
        .and_then(|w| w.as_array())
    else {
        return out;
    };
    for w in workers {
        let Some(pane_id) = w.get("pane_id").and_then(|v| v.as_str()) else {
            continue;
        };
        let text = ["topic", "current_step"]
            .iter()
            .filter_map(|k| w.get(*k).and_then(|v| v.as_str()))
            .map(str::trim)
            .find(|s| !s.is_empty());
        if let Some(t) = text {
            out.insert(pane_id.to_string(), t.to_string());
        }
    }
    out
}

/// Derive the XO state from the controller pane + summary + usage (§9.4.3).
///
/// Precedence (first match wins): Off → Operator → Parked → Hung/Busy (turn in
/// flight) → PlanDone → Stalled → Idle. The ordering explains *why* a pane is
/// idle before reporting that it is.
pub fn derive_xo_state(
    controller: Option<&PaneSummary>,
    plan_state: Option<&str>,
    usage_pct: Option<i64>,
    console_active: bool,
    summary_age_secs: Option<i64>,
    cadence_secs: i64,
) -> XoState {
    let Some(c) = controller else {
        return XoState::Off;
    };
    if c.user_active || c.paused || console_active {
        return XoState::Operator;
    }
    if usage_pct.is_some_and(|u| u >= 100) {
        return XoState::Parked;
    }
    if !c.ready {
        // Turn in flight: HUNG if activity has been frozen too long, else BUSY.
        return if c.idle_for_secs >= HUNG_FROZEN_SECS {
            XoState::Hung
        } else {
            XoState::Busy
        };
    }
    // ready == true → idle at the prompt.
    if plan_state == Some("COMPLETE") {
        return XoState::PlanDone;
    }
    let stall_threshold = cadence_secs + cadence_secs / 2; // 1.5× cadence
    if c.idle_for_secs > stall_threshold && summary_age_secs.is_some_and(|a| a > stall_threshold) {
        return XoState::Stalled;
    }
    XoState::Idle {
        secs: c.idle_for_secs,
    }
}

/// The console's view of the link to a ship, fed by the adapter event stream.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LinkStatus {
    Connected,
    Disconnected { since_ms: i64 },
    Refused { reason: UnpairReason },
}

/// Derive link health (§9.4.3). Degraded = bridge up but broker offline, OR the
/// summary is older than three ticks.
pub fn derive_health(
    link: LinkStatus,
    broker_online: bool,
    summary_age_secs: Option<i64>,
    cadence_secs: i64,
    rtt_ms: Option<u32>,
    path: LinkPath,
) -> Health {
    match link {
        LinkStatus::Refused { reason } => Health::Unpaired { reason },
        LinkStatus::Disconnected { since_ms } => Health::LinkLost { since_ms },
        LinkStatus::Connected => {
            if !broker_online {
                return Health::Degraded;
            }
            let stale = summary_age_secs.is_some_and(|a| a > 3 * cadence_secs);
            if stale {
                Health::Degraded
            } else {
                Health::Online {
                    rtt_ms: rtt_ms.unwrap_or(0),
                    path,
                }
            }
        }
    }
}

/// An ATTENTION alert kind, carrying its severity band (§9.4.3: 0 highest → 3 info).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum AlertKind {
    // severity 0
    ShipOffline,
    BrokerOffline,
    XoOff,
    XoHung,
    Unpaired,
    // severity 1
    OperatorItem,
    OpenQuestion,
    Escalation,
    WorkerError,
    // severity 2
    XoStalled,
    SummaryStale,
    UsageHigh,
    IntentViolated,
    WorkerStuck,
    // severity 3 (info)
    PlanDone,
    NewConsole,
    HumanTyping,
}

impl AlertKind {
    pub fn severity(&self) -> u8 {
        use AlertKind::*;
        match self {
            ShipOffline | BrokerOffline | XoOff | XoHung | Unpaired => 0,
            OperatorItem | OpenQuestion | Escalation | WorkerError => 1,
            XoStalled | SummaryStale | UsageHigh | IntentViolated | WorkerStuck => 2,
            PlanDone | NewConsole | HumanTyping => 3,
        }
    }

    /// A stable snake_case wire slug for the JSON card (`alerts[].kind`).
    pub fn slug(&self) -> &'static str {
        use AlertKind::*;
        match self {
            ShipOffline => "ship_offline",
            BrokerOffline => "broker_offline",
            XoOff => "xo_off",
            XoHung => "xo_hung",
            Unpaired => "unpaired",
            OperatorItem => "operator_item",
            OpenQuestion => "open_question",
            Escalation => "escalation",
            WorkerError => "worker_error",
            XoStalled => "xo_stalled",
            SummaryStale => "summary_stale",
            UsageHigh => "usage_high",
            IntentViolated => "intent_violated",
            WorkerStuck => "worker_stuck",
            PlanDone => "plan_done",
            NewConsole => "new_console",
            HumanTyping => "human_typing",
        }
    }

    /// The human ATTENTION reason the card renders, matching `viewer/assets/ranking.mjs`.
    pub fn reason(&self) -> &'static str {
        use AlertKind::*;
        match self {
            ShipOffline => "ship offline",
            BrokerOffline => "broker offline",
            XoOff => "XO off",
            XoHung => "XO hung",
            Unpaired => "unpaired",
            OperatorItem => "operator item",
            OpenQuestion => "open question",
            Escalation => "escalations",
            WorkerError => "worker in error",
            XoStalled => "XO stalled",
            SummaryStale => "summary stale",
            UsageHigh => "usage >=90%",
            IntentViolated => "intent violated",
            WorkerStuck => "worker stuck / at a permission prompt",
            PlanDone => "plan done, awaiting a new plan",
            NewConsole => "new console paired",
            HumanTyping => "human typing on a crew pane",
        }
    }
}

/// One ATTENTION alert. `pane` is the crew/XO pane it concerns, if any; alerts are
/// deduped on `(pane, kind)` (§9.4.3 "one alert per distinct (ship, pane, kind)").
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Alert {
    pub pane: Option<String>,
    pub kind: AlertKind,
    pub severity: u8,
}

impl Alert {
    fn new(pane: Option<String>, kind: AlertKind) -> Self {
        Alert {
            pane,
            kind,
            severity: kind.severity(),
        }
    }
}

/// The per-worker signal an ATTENTION scan needs.
#[derive(Clone, Debug)]
pub struct WorkerSignal {
    pub pane: String,
    /// `working | idle | error | stuck | permission | human_typing`.
    pub state: String,
}

/// Slot inventory for one ship, as the SHIP view renders it.
///
/// SUPERSET GAP (closed 2026-09-07). The original bridge serves `GET /api/slots`, and the
/// console has been FETCHING it from every ship all along — `BridgeAdapter::slots()` parses it
/// into `SlotsView` — and then dropped it: nothing carried it into the model, the payload or
/// the UI, so an operator could read a harness's slot inventory on the old bridge and not on
/// the flag bridge. "We retrieve it" is not "an operator can see it". This is the carry.
///
/// `free` is DERIVED here rather than trusted from the wire: a ship reporting filled > total
/// (a stale count racing a spawn) must not render a negative, so it saturates at zero.
pub fn slots_summary(v: Option<&SlotsView>) -> Option<serde_json::Value> {
    let v = v?;
    Some(serde_json::json!({
        "total": v.total,
        "filled": v.filled,
        "free": v.total.saturating_sub(v.filled),
        "hidden": v.hidden,
    }))
}

/// Everything `attention_of` reads for one ship (the derived model, not the wire).
#[derive(Clone, Debug)]
pub struct ShipSignals {
    pub health: Health,
    pub xo: XoState,
    pub operator_items: usize,
    pub open_questions: usize,
    pub escalations: usize,
    pub usage_pct: Option<i64>,
    /// Bridge up but broker offline (§9.4.3 sev 0). Disaggregated from
    /// `Health::Degraded`, which also covers the (sev 2) stale-summary case.
    pub broker_offline: bool,
    pub summary_stale: bool,
    pub intent_violated: bool,
    pub new_console_paired: bool,
    pub workers: Vec<WorkerSignal>,
}

/// Build a ship's ATTENTION alerts from the §9.4.3 taxonomy. Deduped on
/// `(pane, kind)`; sorted severity-first then pane so the output is stable.
pub fn attention_of(sig: &ShipSignals) -> Vec<Alert> {
    let mut alerts: Vec<Alert> = Vec::new();

    // severity 0 — from health + XO state
    match &sig.health {
        Health::LinkLost { .. } => alerts.push(Alert::new(None, AlertKind::ShipOffline)),
        Health::Unpaired { .. } => alerts.push(Alert::new(None, AlertKind::Unpaired)),
        Health::Degraded => {}
        Health::Online { .. } => {}
    }
    if sig.broker_offline {
        alerts.push(Alert::new(None, AlertKind::BrokerOffline));
    }
    match sig.xo {
        XoState::Off => alerts.push(Alert::new(None, AlertKind::XoOff)),
        XoState::Hung => alerts.push(Alert::new(None, AlertKind::XoHung)),
        XoState::Stalled => alerts.push(Alert::new(None, AlertKind::XoStalled)),
        XoState::PlanDone => alerts.push(Alert::new(None, AlertKind::PlanDone)),
        _ => {}
    }

    // severity 1
    if sig.operator_items > 0 {
        alerts.push(Alert::new(None, AlertKind::OperatorItem));
    }
    if sig.open_questions > 0 {
        alerts.push(Alert::new(None, AlertKind::OpenQuestion));
    }
    if sig.escalations > 0 {
        alerts.push(Alert::new(None, AlertKind::Escalation));
    }

    // severity 2 — summary staleness + usage + intent
    if sig.summary_stale {
        alerts.push(Alert::new(None, AlertKind::SummaryStale));
    }
    if sig.usage_pct.is_some_and(|u| u >= 90) {
        alerts.push(Alert::new(None, AlertKind::UsageHigh));
    }
    if sig.intent_violated {
        alerts.push(Alert::new(None, AlertKind::IntentViolated));
    }

    // severity 3 — info
    if sig.new_console_paired {
        alerts.push(Alert::new(None, AlertKind::NewConsole));
    }

    // per-worker (pane-scoped) alerts
    for w in &sig.workers {
        let kind = match w.state.as_str() {
            "error" => Some(AlertKind::WorkerError),
            "stuck" | "permission" => Some(AlertKind::WorkerStuck),
            "human_typing" => Some(AlertKind::HumanTyping),
            _ => None,
        };
        if let Some(kind) = kind {
            alerts.push(Alert::new(Some(w.pane.clone()), kind));
        }
    }

    // dedup on (pane, kind), then sort severity-first, then pane.
    let mut seen = HashSet::new();
    alerts.retain(|a| seen.insert((a.pane.clone(), a.kind)));
    alerts.sort_by(|a, b| {
        a.severity
            .cmp(&b.severity)
            .then_with(|| a.pane.cmp(&b.pane))
            .then_with(|| format!("{:?}", a.kind).cmp(&format!("{:?}", b.kind)))
    });
    alerts
}

/// §9.8 / runbook 09 — is a console we did NOT dock bound to this ship?
///
/// True when the ship's active-pairings list (`GET /api/pairing/clients/active`, fetched via
/// `adapter.list_consoles()`) carries any console whose `client_id` is not this console's own.
/// This is the source that feeds `ShipSignals::new_console_paired`, which `attention_of` maps to
/// `AlertKind::NewConsole` — the "new console paired" security signal that, until now, had no
/// set-true path anywhere on the serve path (runbooks/README §2).
///
/// PRESENCE-based, matching the runbook's detection trigger verbatim — "a `client_id` in the LIVE
/// list that you do not recognise". The console's OWN binding is the only one it recognises, so
/// every other bound `client_id` is, from this console's view, a console it did not dock: either a
/// second pairing on the operator's side or a leaked Docking Code someone else consumed. Both are
/// worth surfacing (severity 3, info); the operator tells them apart with runbook 09's evidence.
pub fn foreign_console_present(consoles: &[ConsoleRecord], own_client_id: &str) -> bool {
    consoles.iter().any(|c| c.client_id != own_client_id)
}

/// Tracks active alerts across recomputes so an alert re-arms only when its
/// source clears and returns (§9.4.3), never fires twice for a persistent state.
#[derive(Default)]
pub struct AttentionTracker {
    active: HashSet<(Option<String>, AlertKind)>,
}

/// What changed between two ATTENTION scans.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct AlertDiff {
    /// Alerts that were NOT active last scan and are now — these fire.
    pub newly_armed: Vec<Alert>,
    /// Keys that were active and are now clear.
    pub cleared: Vec<(Option<String>, AlertKind)>,
}

impl AttentionTracker {
    /// Reconcile the current alert set against the last, returning the diff.
    pub fn update(&mut self, alerts: &[Alert]) -> AlertDiff {
        let now: HashSet<(Option<String>, AlertKind)> =
            alerts.iter().map(|a| (a.pane.clone(), a.kind)).collect();
        let newly_armed: Vec<Alert> = alerts
            .iter()
            .filter(|a| !self.active.contains(&(a.pane.clone(), a.kind)))
            .cloned()
            .collect();
        let cleared: Vec<(Option<String>, AlertKind)> =
            self.active.difference(&now).cloned().collect();
        self.active = now;
        AlertDiff {
            newly_armed,
            cleared,
        }
    }

    pub fn active_count(&self) -> usize {
        self.active.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ctrl(ready: bool, idle: i64) -> PaneSummary {
        PaneSummary {
            id: "c".into(),
            label: "w-ctrl".into(),
            role: "controller".into(),
            ready,
            idle_for_secs: idle,
            ..Default::default()
        }
    }

    #[test]
    fn xo_state_covers_every_variant() {
        let cadence = 600;
        // Off — no controller pane.
        assert_eq!(
            derive_xo_state(None, None, None, false, None, cadence),
            XoState::Off
        );
        // Operator — a human is active on the pane.
        let mut c = ctrl(true, 5);
        c.user_active = true;
        assert_eq!(
            derive_xo_state(Some(&c), None, None, false, None, cadence),
            XoState::Operator
        );
        // Operator — console driving.
        assert_eq!(
            derive_xo_state(Some(&ctrl(true, 5)), None, None, true, None, cadence),
            XoState::Operator
        );
        // Parked — usage capped.
        assert_eq!(
            derive_xo_state(Some(&ctrl(true, 5)), None, Some(100), false, None, cadence),
            XoState::Parked
        );
        // Busy — turn in flight, fresh.
        assert_eq!(
            derive_xo_state(Some(&ctrl(false, 3)), None, None, false, None, cadence),
            XoState::Busy
        );
        // Hung — turn in flight, frozen >= 6 min.
        assert_eq!(
            derive_xo_state(Some(&ctrl(false, 400)), None, None, false, None, cadence),
            XoState::Hung
        );
        // PlanDone — idle + plan complete.
        assert_eq!(
            derive_xo_state(
                Some(&ctrl(true, 30)),
                Some("COMPLETE"),
                None,
                false,
                Some(30),
                cadence
            ),
            XoState::PlanDone
        );
        // Stalled — idle + summary both older than 1.5× cadence (900s).
        assert_eq!(
            derive_xo_state(
                Some(&ctrl(true, 1000)),
                Some("IN_FLIGHT"),
                None,
                false,
                Some(1000),
                cadence
            ),
            XoState::Stalled
        );
        // Idle — the ordinary case.
        assert_eq!(
            derive_xo_state(
                Some(&ctrl(true, 45)),
                Some("IN_FLIGHT"),
                None,
                false,
                Some(45),
                cadence
            ),
            XoState::Idle { secs: 45 }
        );
    }

    #[test]
    fn stalled_needs_both_idle_and_summary_old() {
        let cadence = 600; // 1.5x = 900
                           // idle old but summary fresh → not stalled, just Idle.
        assert_eq!(
            derive_xo_state(
                Some(&ctrl(true, 1000)),
                Some("IN_FLIGHT"),
                None,
                false,
                Some(60),
                cadence
            ),
            XoState::Idle { secs: 1000 }
        );
    }

    #[test]
    fn health_covers_every_variant() {
        let cadence = 600;
        assert_eq!(
            derive_health(
                LinkStatus::Refused {
                    reason: UnpairReason::Revoked
                },
                true,
                Some(0),
                cadence,
                Some(10),
                LinkPath::Direct
            ),
            Health::Unpaired {
                reason: UnpairReason::Revoked
            }
        );
        assert_eq!(
            derive_health(
                LinkStatus::Disconnected { since_ms: 42 },
                true,
                None,
                cadence,
                None,
                LinkPath::Direct
            ),
            Health::LinkLost { since_ms: 42 }
        );
        // Connected but broker offline → Degraded.
        assert_eq!(
            derive_health(
                LinkStatus::Connected,
                false,
                Some(0),
                cadence,
                Some(5),
                LinkPath::Direct
            ),
            Health::Degraded
        );
        // Connected, broker up, summary older than 3× cadence (1800s) → Degraded.
        assert_eq!(
            derive_health(
                LinkStatus::Connected,
                true,
                Some(2000),
                cadence,
                Some(5),
                LinkPath::Direct
            ),
            Health::Degraded
        );
        // Connected, fresh → Online.
        assert_eq!(
            derive_health(
                LinkStatus::Connected,
                true,
                Some(60),
                cadence,
                Some(12),
                LinkPath::Hub
            ),
            Health::Online {
                rtt_ms: 12,
                path: LinkPath::Hub
            }
        );
    }

    fn base_signals() -> ShipSignals {
        ShipSignals {
            health: Health::Online {
                rtt_ms: 5,
                path: LinkPath::Direct,
            },
            xo: XoState::Idle { secs: 10 },
            operator_items: 0,
            open_questions: 0,
            escalations: 0,
            usage_pct: None,
            broker_offline: false,
            summary_stale: false,
            intent_violated: false,
            new_console_paired: false,
            workers: vec![],
        }
    }

    fn console(id: &str) -> ConsoleRecord {
        ConsoleRecord {
            client_id: id.into(),
            label: String::new(),
            scope: "control".into(),
            control_open: false,
            expires_at: None,
        }
    }

    #[test]
    fn new_console_paired_fires_only_for_an_unrecognised_pairing() {
        let own = "flag-console-abc";

        // STEADY STATE — only THIS console is bound (or nothing is): no signal.
        assert!(
            !foreign_console_present(&[console(own)], own),
            "own binding is not foreign"
        );
        assert!(
            !foreign_console_present(&[], own),
            "no pairings -> no signal"
        );

        // NEW/UNEXPECTED console paired — a client_id the console did not dock: signal fires.
        assert!(
            foreign_console_present(&[console(own), console("stranger-xyz")], own),
            "a foreign binding fires"
        );
        assert!(
            foreign_console_present(&[console("stranger-xyz")], own),
            "a foreign-only list fires"
        );

        // END-TO-END through the taxonomy: the detected signal reaches attention_of as NewConsole,
        // and a steady state produces no NewConsole alert (the property the whole gap removed).
        let mut fired = base_signals();
        fired.new_console_paired =
            foreign_console_present(&[console(own), console("stranger-xyz")], own);
        assert!(
            attention_of(&fired)
                .iter()
                .any(|a| a.kind == AlertKind::NewConsole),
            "a foreign console produces AlertKind::NewConsole"
        );
        let mut steady = base_signals();
        steady.new_console_paired = foreign_console_present(&[console(own)], own);
        assert!(
            !attention_of(&steady)
                .iter()
                .any(|a| a.kind == AlertKind::NewConsole),
            "steady state produces no NewConsole alert"
        );
    }

    #[test]
    fn attention_maps_each_severity_band() {
        // sev 0: offline
        let mut s = base_signals();
        s.health = Health::LinkLost { since_ms: 0 };
        assert!(attention_of(&s)
            .iter()
            .any(|a| a.kind == AlertKind::ShipOffline && a.severity == 0));

        // sev 0: broker offline (disaggregated from Degraded)
        let mut s = base_signals();
        s.broker_offline = true;
        assert!(attention_of(&s)
            .iter()
            .any(|a| a.kind == AlertKind::BrokerOffline && a.severity == 0));

        // sev 1: an open question
        let mut s = base_signals();
        s.open_questions = 2;
        assert!(attention_of(&s)
            .iter()
            .any(|a| a.kind == AlertKind::OpenQuestion && a.severity == 1));

        // sev 2: usage high + a stuck worker
        let mut s = base_signals();
        s.usage_pct = Some(92);
        s.workers = vec![WorkerSignal {
            pane: "w2".into(),
            state: "permission".into(),
        }];
        let a = attention_of(&s);
        assert!(a
            .iter()
            .any(|x| x.kind == AlertKind::UsageHigh && x.severity == 2));
        assert!(a
            .iter()
            .any(|x| x.kind == AlertKind::WorkerStuck && x.pane.as_deref() == Some("w2")));

        // sev 3: plan done
        let mut s = base_signals();
        s.xo = XoState::PlanDone;
        assert!(attention_of(&s)
            .iter()
            .any(|a| a.kind == AlertKind::PlanDone && a.severity == 3));
    }

    #[test]
    fn attention_dedups_and_sorts_severity_first() {
        let mut s = base_signals();
        s.health = Health::LinkLost { since_ms: 0 }; // sev0 ShipOffline
        s.xo = XoState::Off; // sev0 XoOff
        s.open_questions = 1; // sev1
        s.usage_pct = Some(95); // sev2
        let a = attention_of(&s);
        // Sorted severity-first: the first alert is severity 0.
        assert_eq!(a.first().unwrap().severity, 0);
        assert_eq!(a.last().unwrap().severity, 2);
        // No duplicate (None, kind) keys.
        let mut keys = HashSet::new();
        assert!(
            a.iter().all(|x| keys.insert((x.pane.clone(), x.kind))),
            "no dupes"
        );
    }

    #[test]
    fn tracker_rearms_only_on_clear_and_return() {
        let mut t = AttentionTracker::default();
        let a1 = vec![Alert::new(None, AlertKind::XoHung)];
        // First sight: newly armed.
        let d = t.update(&a1);
        assert_eq!(d.newly_armed.len(), 1);
        assert!(d.cleared.is_empty());
        // Still active next scan: NOT re-armed (persistent, not re-fired).
        let d = t.update(&a1);
        assert!(
            d.newly_armed.is_empty(),
            "a persistent alert must not re-fire"
        );
        // Clears.
        let d = t.update(&[]);
        assert_eq!(d.cleared.len(), 1);
        assert!(d.newly_armed.is_empty());
        // Returns → re-armed.
        let d = t.update(&a1);
        assert_eq!(
            d.newly_armed.len(),
            1,
            "a cleared-then-returned alert re-arms"
        );
    }

    // ---- the crew pane LIST a fleet tile needs ----------------------------------
    //
    // Operator directive 2026-09-07: a Flag Bridge tile must be able to show the full
    // ship bridge — all of that ship's terms tiled — not just its XO. The fleet card
    // carried `crew: 6`, a COUNT, which tells a wall how many crew exist and nothing
    // about who they are; `bin/check-tile-full-ship-bridge.sh` reads exactly that as
    // "the ship card exposes no crew pane list".

    fn pane(id: &str, role: &str, headless: bool) -> PaneSummary {
        PaneSummary {
            id: id.into(),
            label: id.into(),
            role: role.into(),
            headless,
            ..Default::default()
        }
    }

    #[test]
    fn crew_tiles_carry_every_pane_and_name_the_xo() {
        let roster = vec![
            pane("w1", "worker", true),
            pane("ctrl", "controller", false),
            pane("w2", "worker", true),
        ];
        let t = crew_tiles(&roster);
        assert_eq!(
            t.panes.len(),
            3,
            "a tile renders the ship's TERMS, so every pane must survive — a count cannot"
        );
        assert_eq!(
            t.xo_pane_id.as_deref(),
            Some("ctrl"),
            "the XO must be nameable, or the per-tile 'XO only vs all crew' toggle \
             cannot know which pane to keep when collapsed"
        );
        // Roster ORDER is preserved: the wall lays tiles out in it, so a reorder here
        // would shuffle the operator's grid between refreshes for no reason.
        assert_eq!(
            t.panes.iter().map(|p| p.id.as_str()).collect::<Vec<_>>(),
            vec!["w1", "ctrl", "w2"]
        );
    }

    #[test]
    fn crew_tiles_preserve_the_headless_flag_that_decides_how_a_tile_renders() {
        // The trap this exists to keep open: 5 of the 6 crew panes on the live docked
        // ship are headless, and a headless pane's scrollback comes back EMPTY (its
        // output is NDJSON in the raw ring, which the text ring never sees). A tile
        // must therefore branch on `headless` — so the flag has to survive the
        // projection, not be dropped as tile-irrelevant.
        let roster = vec![
            pane("w1", "worker", true),
            pane("ctrl", "controller", false),
        ];
        let t = crew_tiles(&roster);
        assert!(t.panes[0].headless, "a headless pane must still say so");
        assert!(
            !t.panes[1].headless,
            "and a pty pane must still say it is not"
        );
    }

    #[test]
    fn crew_tiles_with_no_controller_report_no_xo_rather_than_guessing_one() {
        // `None` is the honest answer for a ship whose controller pane is not
        // connected. Defaulting to panes[0] would put an arbitrary worker under the
        // XO-only toggle and make the tile lie about which pane is in charge.
        let t = crew_tiles(&[pane("w1", "worker", true), pane("w2", "worker", true)]);
        assert_eq!(t.xo_pane_id, None);
        assert_eq!(t.panes.len(), 2, "but the crew are still all tileable");
    }

    #[test]
    fn crew_tiles_of_an_empty_roster_is_empty_not_a_phantom_tile() {
        let t = crew_tiles(&[]);
        assert!(t.panes.is_empty());
        assert_eq!(t.xo_pane_id, None);
    }

    // ---- the crew chip's "what it is doing" ---------------------------------------
    //
    // Production rendered `DOCS-DEPLOY · Crew · ?` where the design shows
    // `CREW-1 · wiring the console UI · [Opus 4.8]`. The topic was never missing — it
    // arrives every poll in `summary.workers[]`. It was joined on the wrong key.

    fn summary_with_workers(workers: serde_json::Value) -> Summary {
        let mut extra = serde_json::Map::new();
        extra.insert("workers".into(), workers);
        Summary {
            schema: String::new(),
            generated_at: String::new(),
            generator: String::new(),
            plan: crate::model::PlanSummary::default(),
            extra,
        }
    }

    #[test]
    fn the_topic_joins_on_pane_id_because_the_labels_do_not_match() {
        // The exact live shape: the summary's worker label is a COMPOSITE
        // ("W1/sampleproject2") and the pane's is the bare basename ("sampleproject2"). A
        // label join intersects to nothing — 0 of 5 on the real ship — while pane_id
        // matches all of them. This test fails if anyone "simplifies" the join to label.
        let roster = [pane("pid-a", "worker", true), pane("pid-b", "worker", true)];
        let mut a = roster[0].clone();
        a.label = "sampleproject2".into();
        let mut b = roster[1].clone();
        b.label = "sampleproject3".into();
        let roster = vec![a, b];

        let sm = summary_with_workers(serde_json::json!([
            { "pane_id": "pid-a", "label": "W1/sampleproject2",
              "topic": "batch-2 committed; hit 5h cap" },
            { "pane_id": "pid-b", "label": "W2/sampleproject3",
              "topic": "Architecture 5/11; re-kicked" }
        ]));

        // The premise, asserted explicitly so this cannot pass for the wrong reason.
        let pane_labels: Vec<&str> = roster.iter().map(|p| p.label.as_str()).collect();
        assert!(
            !pane_labels.contains(&"W1/sampleproject2"),
            "the labels genuinely differ — that is why the label join found nothing"
        );

        let out = with_summary_topics(&roster, Some(&sm));
        assert_eq!(
            out[0].topic.as_deref(),
            Some("batch-2 committed; hit 5h cap")
        );
        assert_eq!(
            out[1].topic.as_deref(),
            Some("Architecture 5/11; re-kicked")
        );
    }

    #[test]
    fn a_panes_own_topic_wins_over_the_summary() {
        // `set_pane_topic` on the broker is the more direct signal; the summary is the
        // fallback. Overwriting would let a stale summary clobber a live topic.
        let mut p0 = pane("pid-a", "worker", true);
        p0.topic = Some("live topic from set_pane_topic".into());
        let sm = summary_with_workers(serde_json::json!([
            { "pane_id": "pid-a", "topic": "stale summary topic" }
        ]));
        let out = with_summary_topics(&[p0], Some(&sm));
        assert_eq!(
            out[0].topic.as_deref(),
            Some("live topic from set_pane_topic")
        );
    }

    #[test]
    fn current_step_backs_up_an_absent_or_blank_topic() {
        // A summary generator may fill either field; an empty string must not count as
        // a topic, or the chip renders blank instead of falling through.
        let sm = summary_with_workers(serde_json::json!([
            { "pane_id": "pid-a", "topic": "", "current_step": "audit batch 1 resume" },
            { "pane_id": "pid-b", "current_step": "await v3 deploy dispatch" }
        ]));
        let out = with_summary_topics(
            &[pane("pid-a", "worker", true), pane("pid-b", "worker", true)],
            Some(&sm),
        );
        assert_eq!(out[0].topic.as_deref(), Some("audit batch 1 resume"));
        assert_eq!(out[1].topic.as_deref(), Some("await v3 deploy dispatch"));
    }

    #[test]
    fn no_summary_and_unmatched_panes_leave_the_topic_absent_rather_than_blank() {
        // A ship that has not reported yet, and a pane with no worker entry (the XO has
        // none). `None` lets the viewer fall back to the role word; `Some("")` would
        // render an empty chip, which reads as "doing nothing" rather than "not known".
        let roster = vec![pane("pid-xo", "controller", false)];
        assert_eq!(with_summary_topics(&roster, None)[0].topic, None);

        let sm = summary_with_workers(serde_json::json!([
            { "pane_id": "pid-other", "topic": "not this pane" }
        ]));
        assert_eq!(with_summary_topics(&roster, Some(&sm))[0].topic, None);

        // A worker entry with no usable text must not create an empty topic either.
        let blank = summary_with_workers(serde_json::json!([
            { "pane_id": "pid-xo", "topic": "   ", "current_step": "" }
        ]));
        assert_eq!(with_summary_topics(&roster, Some(&blank))[0].topic, None);
    }

    #[test]
    fn a_malformed_workers_block_is_survived_not_panicked_on() {
        // The summary is remote data from another login's harness. A `workers` that is
        // an object, or entries with no pane_id, must degrade to "no topics".
        let obj = summary_with_workers(serde_json::json!({ "not": "an array" }));
        assert_eq!(
            with_summary_topics(&[pane("p", "worker", true)], Some(&obj))[0].topic,
            None
        );
        let noid = summary_with_workers(serde_json::json!([{ "topic": "orphan" }]));
        assert_eq!(
            with_summary_topics(&[pane("p", "worker", true)], Some(&noid))[0].topic,
            None
        );
    }
}
