# Cross-session events and sidebar updates

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
## The bus
- Cross-worker signals (git-pull heads-ups, memory-promote nudges, other heads-ups) travel over the
  WebSocket the broker already holds to every term. The XO publishes with
  `publish_bus_event(to, kind, payload)`, where `to` is `broadcast`, a pane id or a label; only the
  controller can publish, so crew receive deliveries but cannot inject into each other.
- The broker stamps a monotonic `id` and `from`, records the event in `~/.observer-term/bus-YYYY-MM-DD.jsonl`
  and an in-memory ring (`read_bus(since_id)` to inspect), and pushes it to each target. On a pty pane the
  term injects it as a `[bus]`-prefixed line and replies `BusAck { id }`; the broker advances that pane's
  `last_bus_ack_id`. A BusAck means injected, not acted on. On the WebSocket the push is a `BusEvent`.
- **Headless crew never receive bus events.** With no pty, the term logs the event and drops it without an
  ack, and the broker has already counted it delivered, so it is not queued or retried (only the durable
  bus log keeps it). Crew run headless by default: reach a headless lane with `send_input`.
- Delivery submits itself: the broker sends `Control{enter}` about 300 ms after each delivery
  (rechecking the send guards at that moment, and skipping it within 5 minutes of a human keystroke on
  that pane), and the term writes the text and its CR as separate
  keystrokes 150 ms apart. A CR glued to the text is not reliably a submit, which once left two panes
  frozen for two hours.
- A target that is disconnected, paused, user-active or not ready gets the event **queued** (at most 200
  events or 24 h per pane, deduped by id) and a 3 s sweeper flushes the queue once the target clears or
  reconnects. Nothing is dropped for a pty pane (a headless one: above).
- Delivery follows the same guard precedence as `send_input` and is audited (`bus_publish` and
  `bus_deliver` rows). `list_panes` and `get_pane_status` show `bus_subscribed` and `last_bus_ack_id`,
  which `/super-tick` uses to check each pane is alive on the bus.
- Because the broker sends Enter after every delivery, never publish to a pane whose input box holds
  unsubmitted text: the delivery would submit it (`pane-ops` skill, Driving.md).

## The NOSTROMO-LINK sidebar
- Every term window has a green-phosphor bus-activity sidebar and, when docked, a CURRENT DIRECTIVE
  banner above the terminal. **Cmd+B** (Linux Ctrl+Shift+B) cycles docked → fullscreen → hidden;
  fullscreen overlays the content area and keeps the terminal alive at its docked size underneath, so
  the pty does not resize.
- The BUS bar shows throughput as events per hour over a rolling 60 minutes (full at 10): fleet-wide on the
  XO; a crew window's traffic log and rate show only that pane's own events (the roster stays fleet-wide). The
  banner shows the latest prompt submitted to the pane (an injected `InputCmd` or a line a person typed,
  never the OSC title, which ticks every second), falling back to the pane's topic, which `/tick` sets each
  cycle with `set_pane_topic`.
- The sidebar is fed by a `GlobalBusFeed` frame the broker broadcasts to every connected pane: with
  `Some(event)` on each publish, and roster-only on each ack, sweep or connect. The sidebar log keys rows on
  the event's target, since the sender is nearly always the XO. It is display-only: never injected into the
  pty, never acked, not audited.
~~~~
