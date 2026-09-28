#!/usr/bin/env python3
"""nostromo-freeze-guard: a Claude Code PreToolUse hook that makes the harness-v3 HARD FREEZE real.

While a product plan is in flight (MASTER_PLAN `PLAN_STATE: IN_FLIGHT`, no operator grant — see
bin/nostromo-plan-state.py), it refuses (exit 2, reason on stderr, which Claude Code shows the
model) any tool call that would change the observer repo's tracked harness:

  * Edit / Write / MultiEdit / NotebookEdit of a file inside this repo (or one of its git
    worktrees), except the runtime surfaces the loops own: reports/, logs/, ORCHESTRATOR_STATUS.md,
    MASTER_PLAN.md and .nostromo-review-agent/settings.local.json;
  * Bash that commits, pushes or rewrites history in this repo (git commit / push / cherry-pick /
    revert / am / rebase / tag / reset --hard / a non-ff merge), or opens / merges / edits a PR on it
    (gh pr create|merge|edit, with -R naming this repo or run from it);
  * Bash that writes a harness file of this repo through a shell redirection, tee, sed -i, cp,
    mv, install, rm or truncate.

It deliberately ALLOWS keeping the clone current (git fetch / pull --ff-only / merge --ff-only, and
`git show origin/main:<f> > <f>` resyncs): those bring in changes the operator already merged.

Why a hook and not a rule: the harness spent most of its effort changing itself (analysis
2026-09-28: 56% of 321 harness commits in 14 days were panel/escalation-driven self-fixes). A rule in
a loop file is one more instruction to weigh against CLAUDE.md doctrine that says "fix it"; a hook is
not. Any internal error ALLOWS the call (a crashed guard must never block all tools) and is logged to
~/.observer-term-review/freeze-guard.log. NOSTROMO_FREEZE_GUARD=off disables it for a session.

Install: .nostromo-review-agent/settings.json in this repo wires it for sessions started in this repo (the XO).
Worker panes run in other repos and never see it.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
LOG = pathlib.Path(os.path.expanduser("~/.observer-term-review/freeze-guard.log"))
ALLOW_PREFIXES = ("reports/", "logs/")
ALLOW_FILES = {"ORCHESTRATOR_STATUS.md", "MASTER_PLAN.md", ".nostromo-review-agent/settings.local.json"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
GIT_MUTATE = {"commit", "push", "cherry-pick", "revert", "am", "rebase", "tag"}
WRITE_CMDS = {"tee", "cp", "mv", "install", "rm", "truncate", "ln"}
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")", "{", "}"}


def _log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
    except OSError:
        pass


def _plan_state_mod():
    p = pathlib.Path(__file__).resolve().with_name("nostromo-plan-state.py")
    spec = importlib.util.spec_from_file_location("nostromo_plan_state", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _common_dir(path: pathlib.Path):
    """The git common dir of the repo containing `path` (resolved), or None."""
    d = path if path.is_dir() else path.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    try:
        p = subprocess.run(["git", "-C", str(d), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return None
    return pathlib.Path(p.stdout.strip()).resolve()


def _toplevel(path: pathlib.Path):
    d = path if path.is_dir() else path.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    try:
        p = subprocess.run(["git", "-C", str(d), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001
        return None
    return pathlib.Path(p.stdout.strip()).resolve() if p.returncode == 0 and p.stdout.strip() else None


_REPO_COMMON = None


def repo_common():
    global _REPO_COMMON
    if _REPO_COMMON is None:
        _REPO_COMMON = _common_dir(REPO) or (REPO / ".git").resolve()
    return _REPO_COMMON


def in_this_repo(path: pathlib.Path) -> bool:
    try:
        rp = path.resolve()
    except OSError:
        return False
    if rp == REPO or REPO in rp.parents:
        return True
    cd = _common_dir(rp)
    return cd is not None and cd == repo_common()


def harness_rel(path: pathlib.Path):
    """The repo-relative path if `path` is a protected harness file of this repo (or a worktree of
    it), else None."""
    if not in_this_repo(path):
        return None
    rp = path.resolve()
    top = REPO if (rp == REPO or REPO in rp.parents) else (_toplevel(rp) or REPO)
    try:
        rel = rp.relative_to(top).as_posix()
    except ValueError:
        return None
    if rel in ("", "."):
        return None
    if rel in ALLOW_FILES or any(rel.startswith(p) for p in ALLOW_PREFIXES):
        return None
    return rel


def _abs(tok: str, cwd: pathlib.Path) -> pathlib.Path:
    p = pathlib.Path(os.path.expanduser(tok))
    return p if p.is_absolute() else (cwd / p)


# Shell variables. A path like "$SCRATCH/out.txt" or "$REPO/reports/x.json" must not be read as a
# literal directory named `$SCRATCH` inside the repo (that refused every scratchpad write). Variables
# are expanded from the hook's environment and from assignments earlier in the same command
# (`REPO="$(git rev-parse --show-toplevel)"` resolves to the repo top); a path that still holds an
# unknown variable is judged by what follows the variable.
VAR_RX = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
TOPLEVEL_RX = re.compile(r"\$\(\s*git\s+(?:-C\s+\S+\s+)?rev-parse\s+--show-toplevel\s*\)")
UNKNOWN = object()


def _expand(tok: str, vars_: dict, cur):
    """-> (expanded text, unresolved?)."""
    if cur is not None:
        top = REPO if in_this_repo(cur) else (_toplevel(cur) or None)
        if top is not None:
            tok = TOPLEVEL_RX.sub(str(top), tok)
    unresolved = "$(" in tok or "`" in tok

    def sub(m):
        nonlocal unresolved
        name = m.group(1) or m.group(2)
        v = vars_.get(name, os.environ.get(name)) if name in vars_ else os.environ.get(name)
        if v is None or v is UNKNOWN:
            unresolved = True
            return m.group(0)
        return v
    return VAR_RX.sub(sub, tok), unresolved


def _suffix_after_vars(tok: str) -> str:
    """The part of a path after its last unresolved `$VAR` / `$(...)`, without leading slashes."""
    last = 0
    for m in re.finditer(r"\$\{[^}]*\}|\$\([^)]*\)|\$[A-Za-z_][A-Za-z0-9_]*", tok):
        last = m.end()
    return tok[last:].lstrip("/")


def _harness_suffix(suffix: str):
    """For a path whose base is unknown: a harness file only when what follows the variable names
    an existing top-level entry of this repo (bin/…, .nostromo-review-agent/…, CLAUDE.md, broker/…) outside the
    allowlist. `$SCRATCH/out.txt` or `$TMPDIR/x` is not."""
    suffix = suffix.strip()
    if not suffix or suffix in (".", ".."):
        return None
    first = suffix.split("/", 1)[0]
    if first in ("", ".", ".."):
        return None
    if suffix in ALLOW_FILES or any(suffix.startswith(p) for p in ALLOW_PREFIXES):
        return None
    return suffix if (REPO / first).exists() else None


def _target_rel(tok: str, cur, vars_: dict):
    """The harness-relative path a write to `tok` would touch, or None."""
    text, unresolved = _expand(tok, vars_, cur)
    if not unresolved and (cur is not None or pathlib.Path(os.path.expanduser(text)).is_absolute()):
        return harness_rel(_abs(text, cur if cur is not None else pathlib.Path("/")))
    if not unresolved:   # a relative path from an unknown directory
        return _harness_suffix(text)
    return _harness_suffix(_suffix_after_vars(text))


def _dir_of(tok: str, cur, vars_: dict):
    """A directory argument (cd X, git -C X) resolved, or None when it cannot be known."""
    text, unresolved = _expand(tok, vars_, cur)
    if unresolved:
        return None
    p = pathlib.Path(os.path.expanduser(text))
    if p.is_absolute():
        return p
    return (cur / p) if cur is not None else None


HEREDOC_RX = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _strip_heredocs(cmd: str) -> str:
    """Drop heredoc BODIES (keep the `<<WORD` line). A body is data — a status file's `> quote`
    line or a JSON blob — and must never be read as a redirection target."""
    out, lines, i = [], cmd.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        delims = [m.group(2) for m in HEREDOC_RX.finditer(line)]
        i += 1
        for d in delims:
            while i < len(lines) and lines[i].strip() != d:
                i += 1
            i += 1   # the delimiter line itself
    return "\n".join(out)


def _segments(cmd: str):
    cmd = _strip_heredocs(cmd).replace("\n", " ; ")
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        toks = cmd.split()
    seg = []
    for t in toks:
        if t in SEPARATORS:
            if seg:
                yield seg
            seg = []
        else:
            seg.append(t)
    if seg:
        yield seg


ASSIGN_RX = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)


def check_bash(cmd: str, cwd: pathlib.Path):
    """-> a refusal reason, or None."""
    cur = cwd          # None once a `cd` goes somewhere that cannot be resolved
    vars_ = {}
    for seg in _segments(cmd):
        # `NAME=value …` / `export NAME=value`: record it (a later path may use it).
        body = seg[1:] if seg and seg[0] in ("export", "local", "declare", "readonly") else seg
        if body and all(ASSIGN_RX.match(t) for t in body):
            for t in body:
                name, val = ASSIGN_RX.match(t).groups()
                text, unresolved = _expand(val, vars_, cur)
                vars_[name] = UNKNOWN if unresolved else text
            continue
        # leading `cd X` changes the directory for the rest of the command
        while seg and seg[0] in ("sudo", "env", "nice", "timeout", "command", "exec", "nohup"):
            seg = seg[1:]
            while seg and (seg[0].startswith("-") or re.fullmatch(r"\w+=\S*|\d+[smh]?", seg[0])):
                seg = seg[1:]
        if not seg:
            continue
        head = os.path.basename(seg[0])
        if head == "cd" and len(seg) > 1:
            cur = _dir_of(seg[1], cur, vars_)
            continue
        if head == "git":
            args, gdir = seg[1:], cur
            while args and args[0].startswith("-"):
                if args[0] == "-C" and len(args) > 1:
                    gdir = _dir_of(args[1], gdir, vars_)
                    args = args[2:]
                elif args[0] in ("-c",) and len(args) > 1:
                    args = args[2:]
                else:
                    args = args[1:]
            sub = args[0] if args else ""
            hard_reset = sub == "reset" and "--hard" in args
            ff_merge = sub == "merge" and "--ff-only" in args
            if sub in GIT_MUTATE or hard_reset or (sub == "merge" and not ff_merge):
                # A directory that cannot be resolved may be a worktree of this repo: refuse.
                if gdir is None:
                    return f"`git {sub}` in a directory that cannot be resolved (use a literal path outside the observer repo)"
                if in_this_repo(gdir):
                    return f"`git {sub}` in the observer repo ({gdir})"
            # `git show origin/main:<f> > <f>` resyncs a file to what the operator already merged;
            # any other git output redirected onto a harness file (e.g. an older revision) is a write.
            if sub == "show" and any(a.startswith(("origin/main:", "refs/remotes/origin/main:")) for a in args[1:]):
                continue
        if head == "gh" and len(seg) > 2 and seg[1] == "pr" and seg[2] in ("create", "merge", "edit", "close", "reopen"):
            repo_arg = None
            for i, t in enumerate(seg):
                if t in ("-R", "--repo") and i + 1 < len(seg):
                    repo_arg = seg[i + 1]
                elif t.startswith("--repo="):
                    repo_arg = t.split("=", 1)[1]
            if repo_arg:
                if repo_arg.rstrip("/").lower().endswith("/" + REPO.name.lower()):
                    return f"`gh pr {seg[2]}` on {repo_arg}"
            elif cur is None or in_this_repo(cur):
                return f"`gh pr {seg[2]}` from the observer repo ({cur or 'an unresolved directory'})"
            continue
        targets = []
        if head in WRITE_CMDS:
            args = [t for t in seg[1:] if not t.startswith("-")]
            if head in ("cp", "mv", "install", "ln"):
                targets = args[-1:]
            else:
                targets = args
        elif head == "sed" and any(t == "-i" or t.startswith("-i") or t == "--in-place" for t in seg[1:]):
            targets = [t for t in seg[1:] if not t.startswith("-")][1:]
        for i, t in enumerate(seg):
            if t in (">", ">>") and i + 1 < len(seg):
                targets.append(seg[i + 1])
            elif re.fullmatch(r"\d?>>?\S+", t):
                targets.append(re.sub(r"^\d?>>?", "", t))
        for t in targets:
            if t in ("/dev/null", "-") or t.startswith("&"):
                continue
            rel = _target_rel(t, cur, vars_)
            if rel:
                return f"`{head}` writes the harness file {rel}"
    return None


def decide(payload: dict):
    """-> a refusal reason, or None (allow)."""
    if os.environ.get("NOSTROMO_FREEZE_GUARD", "").strip().lower() in ("off", "0", "false", "no"):
        return None
    st = _plan_state_mod().status()
    if not st.get("frozen"):
        return None
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") or {}
    cwd = pathlib.Path(payload.get("cwd") or os.getcwd())
    if tool in EDIT_TOOLS:
        fp = ti.get("file_path") or ti.get("notebook_path") or ""
        if not fp:
            return None
        rel = harness_rel(_abs(fp, cwd))
        return f"{tool} of the harness file {rel}" if rel else None
    if tool == "Bash":
        return check_bash(str(ti.get("command") or ""), cwd)
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    try:
        why = decide(payload)
    except Exception as exc:  # noqa: BLE001 — never block on a guard bug
        _log(f"guard error (allowed): {type(exc).__name__}: {exc}")
        return 0
    if not why:
        return 0
    sys.stderr.write(
        f"HARNESS FREEZE (plan IN_FLIGHT): refused — {why}.\n"
        "The operator ruled a hard freeze on harness changes while a product plan is in flight. Do not "
        "work around this. Record the defect instead:\n"
        "  python3 bin/nostromo-harness-backlog.py add --id <short-id> --severity <critical|high|med|minor> "
        "--source <tick|super-tick|panel|watchdog> --title '<one line>' --detail '<what, evidence, impact>'\n"
        "and name it to the operator in plain English if it hurts delivery. Only the operator lifts the freeze "
        "(/harness-review).\n")
    _log(f"refused: {why}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
