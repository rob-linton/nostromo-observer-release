// questions.mjs — the QUESTIONS screen (Fleet Inbox) render + interaction state,
// as a pure ES module the browser mounts and node --test exercises (§9.7 QUESTIONS,
// §9.6.1). No DOM: this produces the render model, the confirm gating, and the
// answer-request bodies. The RUST console owns the live question model (inbox.rs);
// this renders whatever card list it is handed.
//
// WRITE PATH IS LIVE (S5.5 SEND un-stubbed): w2's S4.2 answer proxy landed (#249),
// so `POST /api/questions/:id/answer` is real. buildAnswerRequest() produces the
// exact request the console backend issues (control scope; the bridge stamps `by`
// and runs the scope gate — a view console is refused). prepareSend() returns the
// built requests with `stubbed: false`; the DOM/backend issues them.

/** Human age from a millisecond delta: "5 m", "38 min", "3 h", "2 d". */
export function formatAge(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h`;
  return `${Math.floor(h / 24)} d`;
}

/** A robust human age from a question's `asked_at` timestamp. A real `asked_at` is
 *  ms-since-epoch (> ~1e12 for any date after 2001). Guards the failure modes a bad/old
 *  ship can produce so a card never shows a nonsense "20701 d": missing / 0 / non-finite →
 *  "—"; a seconds-not-ms value → converted; a still-implausible placeholder (e.g. 1000) →
 *  "—"; a future timestamp → "just now". */
export function ageLabel(askedAt, nowMs) {
  let t = Number(askedAt);
  if (!Number.isFinite(t) || t <= 0) return '—';
  if (t < 1e12) t *= 1000; // a ship that stamped seconds, not milliseconds
  if (t < 1e12) return '—'; // still not a real epoch-ms timestamp (a placeholder) → no age
  const delta = nowMs - t;
  return delta < 0 ? 'just now' : formatAge(delta);
}

const SEV_RANK = { high: 0, routine: 1, unknown: 1 };
function sevRank(sev) {
  return SEV_RANK[sev] ?? 1;
}

/** Render band: still-active (answerable) first, the recently-resolved trail after.
 *  Mirrors the console's `render_sorted` (inbox.rs). */
const RESOLVED_STATUS = new Set(['acked', 'withdrawn', 'expired']);
function resolvedRank(q) {
  return RESOLVED_STATUS.has(q.status) ? 1 : 0;
}

/** Sort active-before-resolved, then high-severity first, then oldest (smallest asked_at)
 *  first, then id. The resolved trail is the console's answer to "questions answered away
 *  from here should still be visible" — it sorts below anything still awaiting an answer. */
export function sortQuestions(questions) {
  return [...questions].sort(
    (a, b) =>
      resolvedRank(a) - resolvedRank(b) ||
      sevRank(a.severity) - sevRank(b.severity) ||
      (a.asked_at ?? 0) - (b.asked_at ?? 0) ||
      String(a.id).localeCompare(String(b.id)),
  );
}

/** The display state of a card, from status + answer provenance (§9.7).
 *  An `acked` question that carries an answer keeps its provenance ("answered at the
 *  terminal") — a resolved trail entry the operator now sees instead of it vanishing. Only a
 *  resolved question with NO answer (a bare ack, or expired) reads as plain "resolved". */
export function cardState(q) {
  switch (q.status) {
    case 'withdrawn':
      return 'withdrawn'; // "XO resolved it"
    case 'expired':
      return 'cleared';
    case 'acked':
    case 'answered': {
      const by = (q.answer && q.answer.by) || '';
      if (by.startsWith('slack:')) return 'answered-slack';
      if (by.startsWith('terminal')) return 'answered-terminal';
      if (by.startsWith('flag:')) return 'answered-flag';
      // A console answer is "delivering" only until it is acked; once acked it is done.
      if (by.startsWith('console:')) return q.status === 'acked' ? 'answered' : 'answered-delivering';
      return q.status === 'acked' ? 'cleared' : 'answered';
    }
    default:
      return 'open';
  }
}

/** A one-line status label for a card's current state. */
export function stateLabel(q) {
  const st = cardState(q);
  const at = q.answer && q.answer.at ? hhmm(q.answer.at) : '';
  switch (st) {
    case 'withdrawn':
      return 'XO resolved it';
    case 'answered-delivering':
      return `answered · delivering to ${q.callsign}`;
    case 'answered-slack':
      return `answered via Slack ${at}`;
    case 'answered-terminal':
      return `answered at the terminal ${at}`;
    case 'answered-flag':
      return `Flag XO candidate ${at}`;
    case 'answered':
      return `answered ${at}`;
    case 'cleared':
      return 'resolved';
    default:
      return 'open';
  }
}

function hhmm(ms) {
  const d = new Date(ms);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** Normalize a question's options preferred-first (S6 QUESTIONS UX): the `recommended`
 *  option is ordered #1 and flagged; otherwise the poser's order is kept. Each carries a
 *  `label` + a one-line `effect` (what it does / its tradeoff). Robust to missing fields. */
export function orderedOptions(q) {
  const opts = (Array.isArray(q.options) ? q.options : []).map((o, i) => ({
    key: o && o.key != null ? o.key : i + 1,
    label: o && o.label != null ? String(o.label) : '',
    effect: o ? String(o.effect ?? o.description ?? '') : '',
    recommended: !!(o && o.recommended),
    order: i,
  }));
  // Stable: recommended first, else original order.
  return opts.sort((a, b) => Number(b.recommended) - Number(a.recommended) || a.order - b.order);
}

/** The render model for one card. `shipColour` is looked up per callsign upstream. */
export function cardModel(q, nowMs, shipColour) {
  const options = orderedOptions(q);
  return {
    id: q.id,
    callsign: q.callsign,
    isFlag: String(q.callsign).toUpperCase() === 'FLAG',
    shipColour: shipColour || null,
    severity: q.severity,
    ageStr: ageLabel(q.asked_at, nowMs),
    question: q.question,
    // S6 QUESTIONS UX: the context paragraph + preferred-first multiple-choice options.
    context: q.context ? String(q.context) : '',
    options,
    hasOptions: options.length > 0,
    state: cardState(q),
    stateLabel: stateLabel(q),
  };
}

/** The whole screen model: sorted cards + the `? N` open badge + per-ship counts. */
export function renderList(questions, nowMs, coloursByCallsign = {}) {
  const sorted = sortQuestions(questions);
  const cards = sorted.map((q) => cardModel(q, nowMs, coloursByCallsign[q.callsign]));
  const openBadge = questions.filter((q) => q.status === 'open').length;
  const perShip = {};
  for (const q of questions) {
    if (q.status === 'open') perShip[q.callsign] = (perShip[q.callsign] || 0) + 1;
  }
  return { cards, openBadge, perShip };
}

/** A high-severity card, or any answer containing a standalone GO, needs a confirm
 *  that repeats the ship, the question and any stated cost (§9.7). */
export function needsConfirm(q, answerText) {
  if (q.severity === 'high') return true;
  return /\bGO\b/.test(String(answerText || ''));
}

export function confirmText(q, answerText) {
  return `Answer ${q.callsign} · "${q.question}" with "${answerText}"?`;
}

/** Build the exact `POST /api/questions/:id/answer` request (STUBBED write path).
 *  The bridge stamps `by` server-side from the peer record — the console never
 *  sends provenance (§9.6.1). */
export function buildAnswerRequest(q, draft) {
  const body = { text: draft.text || '' };
  if (draft.optionKey != null) body.option_key = draft.optionKey;
  return { method: 'POST', url: `/api/questions/${q.id}/answer`, body };
}

/** The QUESTIONS screen interaction state — focus, per-id drafts, multi-answer SEND. */
export class QuestionsScreen {
  constructor() {
    this.drafts = new Map(); // id -> {text?, optionKey?}
    this.focus = 0;
  }

  /** Record (or clear) a draft answer for a card. */
  setDraft(id, draft) {
    if (draft == null || (draft.text == null && draft.optionKey == null)) {
      this.drafts.delete(id);
    } else {
      this.drafts.set(id, draft);
    }
  }

  /** Ids with a non-empty draft, in insertion order. */
  filled() {
    return [...this.drafts.keys()].filter((id) => {
      const d = this.drafts.get(id);
      return (d.text && d.text.length) || d.optionKey != null;
    });
  }

  /**
   * Prepare a multi-answer SEND. Returns { requests, confirms }: `requests` are
   * the built POST bodies (STUBBED — the caller does not send them until S4.2),
   * `confirms` names the cards that must be confirmed first (high or GO). The
   * caller confirms those, then re-calls with confirmedIds to include them.
   */
  prepareSend(questionsById, confirmedIds = new Set()) {
    const requests = [];
    const confirms = [];
    for (const id of this.filled()) {
      const q = questionsById[id];
      if (!q) continue;
      const draft = this.drafts.get(id);
      const answerText = draft.text || labelFor(q, draft.optionKey);
      if (needsConfirm(q, answerText) && !confirmedIds.has(id)) {
        confirms.push({ id, text: confirmText(q, answerText) });
        continue;
      }
      requests.push(buildAnswerRequest(q, draft));
    }
    return { requests, confirms, stubbed: false };
  }
}

function labelFor(q, optionKey) {
  if (optionKey == null) return '';
  const opt = (q.options || []).find((o) => o.key === optionKey);
  return opt ? opt.label : String(optionKey);
}
