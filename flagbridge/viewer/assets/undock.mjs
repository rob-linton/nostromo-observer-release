// undock.mjs — the UNDOCK control's PURE decision logic (P1-client, ux-spec §9.4 item 4).
//
// The SERVER half already exists: DELETE /api/ships/:id -> api_undock (server.rs), which is
// CONTROL-SCOPE ONLY (a view-scope pairing is refused with UndockError::ViewScope -> HTTP 403),
// writes an `undock` audit row, drops the ship's open inbox questions, and persists the removal
// to peers.json so it survives a console restart. The only gap was a UI control to invoke it.
//
// This module holds the two decisions the control makes, kept DOM-free so they are unit-tested
// directly (node --test) rather than only through the served page:
//   - undockOffer():   should the console OFFER an undock control for this ship at all?
//   - undockReady():   may the undock ACTION fire right now (offer + armed)?
//   - undockConfirmMessage(): the high-consequence confirm copy.
//
// It mirrors the send/control arm interlock (picker.mjs ArmState) and the server's scope gate:
// a view-scope credential can neither send nor undock, so the control is not even offered — the
// button that would 403 is never shown. Unlike SEND, undock needs NO target pane: a ship with no
// crew panes reported can still be undocked (undock is per-ship, not per-pane).

/** Should the console OFFER an undock control for a ship in the given console state?
 *  NO when control is off fleet-wide (Settings → Global read-only) or the pairing is view-scope
 *  (the server would refuse). Panes are irrelevant. Returns { offer, reason }. */
export function undockOffer({ scope, globalReadOnly } = {}) {
  if (globalReadOnly) return { offer: false, reason: 'global-read-only' };
  // Fail CLOSED, exactly like the server: only an explicit control/xo scope is allowed; view
  // AND any unknown/garbage scope are refused. (server.rs: Some(Scope::Control) | Some(Scope::Xo)
  // pass, everything else -> UndockError::ViewScope.)
  if (scope === 'control' || scope === 'xo') return { offer: true, reason: 'control' };
  return { offer: false, reason: 'view-scope' };
}

/** May the undock ACTION fire right now? Requires an offer AND a live CONTROL/XO arm — the same
 *  interlock SEND uses, so an accidental click cannot forget a dock. Returns { ready, reason }. */
export function undockReady({ scope, globalReadOnly, armed } = {}) {
  const o = undockOffer({ scope, globalReadOnly });
  if (!o.offer) return { ready: false, reason: o.reason };
  if (!armed) return { ready: false, reason: 'not-armed' };
  return { ready: true, reason: 'ok' };
}

/** The HIGH-CONSEQUENCE confirm text. It names the ship and states the two irreversible effects
 *  the server performs so the operator is deciding with the full picture, not a bare "are you
 *  sure": it FORGETS the dock (peers.json) and DROPS the ship's open inbox questions. */
export function undockConfirmMessage(shipName) {
  const name = String(shipName || 'this ship');
  return (
    `UNDOCK ${name}?\n\n` +
    `This FORGETS the dock and DROPS this ship's open inbox questions. ` +
    `It cannot be undone from the console — you would need the ship's docking code to re-dock.`
  );
}
