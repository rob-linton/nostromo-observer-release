#!/usr/bin/env python3
"""The observer's XO model check (operator order, 27 Dec 2026). Run by `/observer modelcheck`; the rules are in
.nostromo-review-agent/commands/observer.md section 2c.

Every 15 minutes: is the XO's pane on claude-opus-5-6?
  step 1  tripped                      -> /model <full name>   (while a trip is not proven undone: the same step again, every 5 minutes)
  step 2  tripped again within 20 min  -> /compact, then /model <full name>
  step 3  tripped again within 20 min  -> /clear, then /model <full name>, then the restart text
After any step the XO is told to set every lane to the full model name at once.

USAGE: observer-xo-model-check.py            one check, acts when tripped
       observer-xo-model-check.py --dry      one check, says what it would do, types nothing
       observer-xo-model-check.py --prove    types /model <the model it already has> once, to prove the path
       observer-xo-model-check.py selftest   the step rule and the screen readers against planted cases; no broker
State and log: reports/orchestrator/observer-model-check/ (a line is logged at every run, "ok" included).
The broker token goes into a header inside this process: never printed, never on a command line.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HOME = os.path.expanduser('~')
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'reports', 'orchestrator', 'observer-model-check')
STATE = os.path.join(HERE, 'modelcheck-state.json')
LOG = os.path.join(HERE, 'modelcheck.log')
AGAIN_SECS = 1200          # "within the next 15 minute window", with room for the check's own timing
URL = (os.environ.get('OBSERVER_TERM_BROKER_URL') or 'http://127.0.0.1:8910').rstrip('/')
WANT = 'claude-opus-5-6'   # the order names it; /model also rewrites the default in settings.json, so that is not asked

CONTINUE = 'Synthetic observer check. Show the test session state. {model} {how}'
RESTART = 'Synthetic observer check. Show the test session state. {model}'


def norm(model):
    return re.sub(r'[^a-z0-9]+', ' ', (model or '').lower().replace('claude-', '')).strip()


def call(path, body=None):
    with open(HOME + '/.observer-term-review/token', encoding='utf-8') as fh:
        head = {'Authorization': 'Bearer ' + fh.read().strip(), 'Content-Type': 'application/json', 'Host': '127.0.0.1'}
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(), headers=head)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=15) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        return {'http_error': e.code, 'body': e.read().decode('utf-8', 'replace')[:300]}
    return json.loads(raw) if raw.strip() else {}


def xo():
    d = call('/panes')
    panes = d if isinstance(d, list) else d.get('panes', [])
    c = [p for p in panes if p.get('role') == 'controller' and p.get('connected')]
    return c[0] if len(c) == 1 else None


def screen(pid):
    return call(f'/panes/{pid}/screen').get('text') or ''


def input_line(scr):
    rows = [r.strip() for r in scr.split('\n')]
    rules = [i for i, r in enumerate(rows) if len(r) > 20 and set(r) <= set('─━')]
    if len(rules) < 2:
        return None
    body = ' '.join(rows[rules[-2] + 1:rules[-1]]).strip()
    return body.lstrip('❯>').strip() if body[:1] in ('❯', '>') else None


def busy(scr):
    return 'esc to interrupt' in '\n'.join([r for r in scr.split('\n') if r.strip()][-4:])


def log(text):
    os.makedirs(HERE, exist_ok=True)
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + text
    with open(LOG, 'a', encoding='utf-8') as fh:
        fh.write(line + '\n')
    print(line)


def send(pid, text):
    """Type and press Enter: only with nobody at the keyboard and an empty input line. None when sent, else why not."""
    p = xo()
    if not p or p['pane_id'] != pid:
        return 'the XO pane is not there'
    if p.get('user_active') or p.get('console_active'):
        return 'somebody is at the XO keyboard'
    if input_line(screen(pid)) != '':
        return 'the input line is not empty'
    r = call(f'/panes/{pid}/input', {'text': text, 'allow_controller': True, 'press_enter': False})
    if not r.get('ok'):
        return f'input refused: {json.dumps(r)[:200]}'
    time.sleep(1)
    r = call(f'/panes/{pid}/control', {'key': 'enter', 'allow_controller': True})
    if r.get('http_error'):
        return f'enter refused: {json.dumps(r)[:200]}'
    return None


def send_soon(pid, text, seconds=120):
    end, why = time.time() + seconds, None
    while True:
        why = send(pid, text)
        if why is None or time.time() >= end:
            return why
        time.sleep(4)


def wait(what, seconds):
    end = time.time() + seconds
    while True:
        if what():
            return True
        if time.time() >= end:
            return False
        time.sleep(3)


def quiet(pid, seconds):
    """Wait until the XO's turn has ended and its input line is empty."""
    return wait(lambda: (lambda s: not busy(s) and input_line(s) == '')(screen(pid)), seconds)


def shows(want):
    p = xo()
    return bool(p) and norm(p.get('model')) == norm(want)


def next_step(state, now):
    """1 = /model; 2 = /compact first; 3 = /clear first.

    A trip AGAIN is one within AGAIN_SECS of a reset that was proven. A reset that was not proven (somebody at the keyboard,
    a turn that would not end) is the same trip: the same step is tried again and never climbs by waiting."""
    if now - state.get('at', 0) > AGAIN_SECS:
        return 1
    return min(state.get('step', 0) + 1, 3) if state.get('ok') else max(state.get('step', 1), 1)


def selftest():
    rule = '─' * 40
    idle = f'answer\n{rule}\n❯ \n{rule}\n  ? for shortcuts'
    typed = f'answer\n{rule}\n❯ half a line\n{rule}\n  ? for shortcuts'
    working = f'answer\n{rule}\n❯ \n{rule}\n  esc to interrupt'
    cases = [
        ('first trip', next_step({}, 5000), 1),
        ('again after a proven reset', next_step({'step': 1, 'at': 5000, 'ok': True}, 5000 + 600), 2),
        ('a third time', next_step({'step': 2, 'at': 5000, 'ok': True}, 5000 + 600), 3),
        ('never past 3', next_step({'step': 3, 'at': 5000, 'ok': True}, 5000 + 600), 3),
        ('an unproven reset does not climb', next_step({'step': 1, 'at': 5000, 'ok': False}, 5000 + 300), 1),
        ('an unproven step 2 stays 2', next_step({'step': 2, 'at': 5000, 'ok': False}, 5000 + 300), 2),
        ('outside the window starts again', next_step({'step': 2, 'at': 5000, 'ok': True}, 5000 + AGAIN_SECS + 1), 1),
        ('model names compare by meaning', norm('claude-opus-5-6') == norm('Opus 5.6'), True),
        ('a lower model differs', norm('claude-opus-4-8') == norm(WANT), False),
        ('an empty input line reads empty', input_line(idle), ''),
        ('typed text is seen', input_line(typed), 'half a line'),
        ('no input box reads None', input_line('no box here'), None),
        ('a running turn reads busy', busy(working), True),
        ('an ended turn reads not busy', busy(idle), False),
    ]
    bad = [(name, got, want) for name, got, want in cases if got != want]
    for name, got, want in bad:
        print(f'FAIL {name}: got {got!r}, want {want!r}')
    print(f'selftest: {len(cases) - len(bad)} of {len(cases)} passed')
    return 1 if bad else 0


def main():
    mode = (sys.argv[1:] or [''])[0]
    if mode == 'selftest':
        return selftest()
    want = WANT
    p = xo()
    if not p:
        log('NO ACTION: not exactly one connected XO pane')
        return 2
    pid, has = p['pane_id'], p.get('model')
    try:
        state = json.load(open(STATE, encoding='utf-8'))
    except (OSError, ValueError):
        state = {}
    if mode == '--prove':
        if norm(has) != norm(want):
            log(f'PROVE refused: the XO shows {has}, not {want}; run the check itself')
            return 2
        scr = screen(pid)
        was_busy = busy(scr)
        why = send(pid, f'/model {want}')
        if why:
            log(f'PROVE: NOT SENT, {why}')
            return 1
        time.sleep(6)
        tail = [r.rstrip() for r in screen(pid).split('\n') if r.strip()][-12:]
        log(f'PROVE: sent "/model {want}" (XO busy before: {was_busy}); pane shows {(xo() or {}).get("model")}')
        for r in tail:
            print('   |', r[:170])
        return 0
    if norm(has) == norm(want):
        log(f'ok, the XO shows {has}')
        return 0
    if not norm(has):
        log('NO ACTION: the XO pane shows no model (it may be starting); next check')
        return 2
    now = time.time()
    step = next_step(state, now)
    what = f'TRIPPED: the XO shows {has}, wants {want}; step {step}'
    if mode == '--dry':
        log(what + ' (dry run, nothing typed)')
        return 0
    log(what)
    # Step 1 types /model at once: it takes effect in the middle of a running turn and ends nothing.
    # /compact and /clear need the turn to have ended: it gets up to 150 s, then Esc ends it.
    if step > 1 and not quiet(pid, 150):
        if busy(screen(pid)):
            call(f'/panes/{pid}/control', {'key': 'esc', 'allow_controller': True})
            log('ended the running turn with Esc after 150 s')
            quiet(pid, 25)
    state.update({'step': step, 'at': now, 'ok': False})
    json.dump(state, open(STATE, 'w', encoding='utf-8'))
    how = ''
    if step == 2:
        why = send_soon(pid, '/compact')
        log('sent /compact' if why is None else f'/compact NOT SENT: {why}')
        time.sleep(5)
        quiet(pid, 420)
        how = ' after a compact'
    if step == 3:
        why = send_soon(pid, '/clear')
        log('sent /clear' if why is None else f'/clear NOT SENT: {why}')
        time.sleep(8)
        quiet(pid, 40)
    why = send_soon(pid, f'/model {want}')
    ok = why is None and wait(lambda: shows(want), 45)
    log(f'/model {want}: ' + ('the pane shows it' if ok else f'NOT PROVEN ({why or "no change in 45 s"})'))
    state.update({'ok': bool(ok), 'at': time.time()})
    json.dump(state, open(STATE, 'w', encoding='utf-8'))
    if step > 1:
        quiet(pid, 30)
    why = send_soon(pid, (RESTART if step == 3 else CONTINUE).format(model=want, how=how))
    log('told the XO to go on and to set the lanes' if why is None else f'the go-on text was NOT SENT: {why}')
    log(f'RESULT step {step}: ' + ('DONE' if ok and why is None else 'NEEDS A LOOK'))
    return 0 if ok and why is None else 1


if __name__ == '__main__':
    sys.exit(main())
