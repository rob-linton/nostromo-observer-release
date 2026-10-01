# Terminal rendering and prompt handling

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
## The renderer is `default`, never `fullscreen`
- Claude Code's `fullscreen` renderer emits output that xterm.dart (the term's embedded terminal) cannot
  mouse-select, and it breaks mouse-wheel scrolling: no selection, no copy. `default` has neither
  problem.
- Two layers keep it `default`:
  - `"tui": "default"` in `~/.claude/settings.json` (host setup: `setting-up-linux/README.md` §6c, §6e),
    which `term/startup.sh` guarantees on every launch
    (`ensure_tui_default`: an idempotent JSON load and dump with a backup first, preserving every other
    key, and self-healing if something flips it back).
  - The XO re-asserts `/tui default` live at startup (`_maybeInjectTuiDefault` in `term/lib/main.dart`,
    XO only; `OBSERVER_TERM_TUI_DEFAULT=0` disables it; `_onReady` is just `markReady` plus this inject).
    Crew get no inject and inherit the settings key.
- When the settings file already says `default`, `/tui default` is a no-op confirm; a real switch
  restarts and resumes the session. A pane already running under `fullscreen` needs a one-time
  `/tui default` or a relaunch.
- Check the live value from the file, not the docs:
  `python3 -c "import json,os;print(json.load(open(os.path.expanduser('~/.claude/settings.json')))['tui'])"`

## Prompt suggestions are off
- Claude Code can write a suggested follow-up prompt into the input box after a turn. A plain-text screen
  read cannot tell a suggestion from typed text, and suggestions once put an exact paid-run GO into the
  box of a pane waiting for that GO. They stay off (`pane-ops` skill, Driving.md, covers buffered text).
- **Persistent:** `"promptSuggestionEnabled": false` in `~/.claude/settings.json` (the `userSettings`
  scope; re-enabling removes the key). Edit it with a JSON load and dump so the `hooks` and `statusLine`
  blocks survive, and back the file up first.
- **Live, per pane:** `send_input("/config promptSuggestionEnabled=false")` and then a separate
  `send_control(enter)`. The pane answers `Set Prompt suggestions to false`; no restart is needed. This
  uses Claude Code's `/config key=value` shorthand, which matters because the broker can send only
  `C-c` / `C-d` / `esc` / `enter` and cannot drive the interactive `/config` menu.
- On a brand-new pane (an empty start screen: the banner and an empty `❯`), send that line before any
  brief or nudge, so its first turn cannot leave a suggestion in the box.
- From the binary: the shorthand is `parseConfigShorthand` / `applyConfigShorthand`, and `listConfigKeys`
  prints `promptSuggestionEnabled=true|false`. The `/config` menu row appears only for accounts in the
  `tengu_chomp_inflection` experiment; the settings key and the shorthand work regardless. An environment
  variable, `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION`, also exists if a launch-time lever is ever wanted in
  `term/lib/src/env.dart`.
~~~~
