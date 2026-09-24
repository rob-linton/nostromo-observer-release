//! Shared on-demand worker spawn (B3/B4). Both the `spawn_worker` MCP tool
//! (mcp.rs) and the `POST /spawn` HTTP route (routes.rs — the controller
//! sidebar's manual "start worker" button) call `spawn_worker_impl`, so the
//! slot-membership + duplicate + launcher checks live in exactly one place.

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::registry::{Role, ServerToTerm};
use crate::state::AppState;

use serde_json::{json, Value};

/// Spawn a worker into an allocated slot: validate the slot, refuse a duplicate
/// or a missing launcher, then send `Spawn` down the resident controller term.
/// Returns `{ok, cwd, label}` on success, or an `Err(message)` the caller wraps.
pub async fn spawn_worker_impl(
    state: &AppState,
    cwd: &str,
    label: Option<&str>,
    hidden: bool,
) -> Result<Value, String> {
    if !cfg!(test) && !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_WORKERS").as_deref() == Ok("1")) { return Err("review worker launches are off".into()); }
    let cwd = crate::slots::normalize_cwd(cwd);

    // Slot membership (when any slots are configured) + default label.
    let (slot_ok, slot_label) = {
        let store = state.slots.lock().await;
        if store.capacity() == 0 {
            (true, crate::slots::basename(&cwd))
        } else {
            match store.slots.iter().find(|s| s.cwd == cwd) {
                Some(s) => (true, s.label.clone()),
                None => (false, String::new()),
            }
        }
    };
    if !slot_ok {
        return Err(format!(
            "cwd '{cwd}' is not an allocated slot; add it via the launch screen or PUT /slots first"
        ));
    }

    // Refuse if a CONNECTED worker already occupies this slot. A disconnected/
    // ghost worker (dead term still registered in the reconnect window) does NOT
    // block a restart — otherwise a slot whose worker died can never be spawned
    // into again until the 5-min purge.
    let already = state
        .registry
        .list_with_role(Some(Role::Worker))
        .into_iter()
        .filter(|p| p.is_connected())
        .any(|p| crate::slots::normalize_cwd(&p.cwd) == cwd);
    if already {
        return Err(format!("a worker is already running in slot '{cwd}'"));
    }

    let label = label
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or(slot_label);

    // Phase C: seed the new worker with the controller's CURRENT model so it
    // inherits it at spawn (empty = account default), and with its current
    // EFFORT so it launches at the XO's level (empty = unknown/ultracode → the
    // worker term's own default, `OBSERVER_TERM_EFFORT`, default xhigh).
    let model = crate::model_relay::controller_model_display(state)
        .await
        .unwrap_or_default();
    let effort = crate::effort_relay::controller_effort_for_spawn(state).await;

    // The resident controller term is the launcher.
    let ctrl = state
        .registry
        .active_controller()
        .ok_or_else(|| "no controller term is running to launch from".to_string())?;
    ctrl.try_send(ServerToTerm::Spawn {
        role: Role::Worker,
        cwd: cwd.clone(),
        label: label.clone(),
        hidden,
        model,
        effort,
    })
    .map_err(|e| format!("spawn: {e}"))?;

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SpawnWorker,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&cwd),
            role: Some("worker"),
            payload_len: Some(label.len()),
            payload_blake3: Some(blake3_hex(label.as_bytes())),
            guard_rejection: None, submitted: None,
        })
        .await;

    Ok(json!({ "ok": true, "cwd": cwd, "label": label }))
}
