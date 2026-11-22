#!/usr/bin/env python3
"""nostromo-freeze-guard: a Claude Code PreToolUse hook that makes the harness-v3 HARD FREEZE real.

While a product plan is in flight (MASTER_PLAN `PLAN_STATE: IN_FLIGHT`, no operator grant — see
bin/nostromo-plan-state.py), it refuses (exit 2, reason on stderr, which Claude Code shows the
model) any tool call that would change the observer repo's tracked harness. "The observer repo" is
this clone, any git worktree of it, and any other clone whose origin is the same GitHub repository.

  * Edit / Write / MultiEdit / NotebookEdit of a file in the repo, except the runtime surfaces the
    loops own: reports/, logs/, ORCHESTRATOR_STATUS.md*, MASTER_PLAN.md* and
    .nostromo-review-agent/settings.local.json (the last only when the new content does not touch hooks);
  * Edit / Write of the freeze's own state (.harness-unfreeze, harness-freeze.jsonl,
    .plan-state-last) anywhere, and of any Claude settings file whose new content mentions hooks,
    disableAllHooks or NOSTROMO_FREEZE_GUARD;
  * Bash that commits, pushes, rewrites history or rewrites the working tree in the repo (git commit,
    push, cherry-pick, revert, am, rebase, tag, apply, switch, rm, mv, reset, clean, a non-ff or
    non-origin/main merge or pull, a checkout or restore from anything but HEAD / origin/main), or
    opens / merges / edits a PR on it (gh pr …, gh api writes);
  * Bash that writes a harness file through a redirection (>, >>, >|, &>, &>>, <>), tee, cp, mv, install,
    ln, rsync, dd of=, rm, truncate, touch, chmod/chown, sed -i, perl -i, patch, find -delete / -exec,
    xargs feeding a writer, or any of those inside bash -c / sh -c / eval / flock / $(…);
  * Bash that runs `nostromo-plan-state.py --grant` (only the operator opens a window, from their own
    terminal), or writes the freeze's state files or a Claude settings file.

It deliberately ALLOWS keeping the clone current (git fetch, pull --ff-only [origin main], merge
--ff-only [origin/main], stash, `git checkout [HEAD|origin/main] -- <f>`, `git restore`, and
`git show origin/main:<f> > <f>` resyncs): those bring in, or restore, what the operator already merged.

This is a guardrail against a model drifting back into harness work, NOT a sandbox: code run by an
interpreter (a python heredoc, `python3 -c`, a script file) is not inspected. Why a hook and not a
rule: the harness spent most of its effort changing itself (analysis 2026-09-28: 56% of 321 harness
commits in 14 days were panel/escalation-driven self-fixes). Any internal error ALLOWS the call (a
crashed guard must never block all tools) and is logged to ~/.observer-term-review/freeze-guard.log.
NOSTROMO_FREEZE_GUARD=off in the hook's environment disables it for a session.

Crew never run sudo (crew-passwordless-sudo): whatever the plan state, and with NOSTROMO_FREEZE_GUARD=off,
a Bash call that runs sudo or doas is refused when the hook's environment has
OBSERVER_TERM_SPAWN_ROLE=worker. The XO (no worker role) is unaffected. See crew_refusal().

Install: .nostromo-review-agent/settings.json in this repo wires it for sessions started in this repo (the XO).
Worker panes run in other repos and never see it unless their launch wires it too, so the crew sudo
rule binds only crew sessions whose settings register this hook.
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
# NOTTRACKED/ is the gitignored operator drop (secrets, customer files), never harness (freeze-guard-blocks-nottracked).
ALLOW_PREFIXES = ("reports/", "logs/", "ORCHESTRATOR_STATUS.md", "MASTER_PLAN.md", "NOTTRACKED/")
ALLOW_FILES = {".nostromo-review-agent/settings.local.json"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PROTECTED_RUNTIME = {".harness-unfreeze", ".harness-unfreeze.tmp", "harness-freeze.jsonl",
                     ".plan-state-last", ".plan-state-last.tmp", ".loops-state-last", ".loops-state-last.tmp"}
SETTINGS_NAMES = {"settings.json", "settings.local.json"}
SETTINGS_RX = re.compile(r'"hooks"|disableAllHooks|NOSTROMO_FREEZE_GUARD|PreToolUse|freeze-guard|"matcher"')
GIT_MUTATE = {"commit", "push", "cherry-pick", "revert", "am", "rebase", "tag", "apply", "switch", "rm",
              "mv", "reset", "clean", "update-ref", "replace", "filter-branch", "notes"}
GIT_RECOVERY_FLAGS = {"--abort", "--quit"}
ORIGIN_MAIN = {"origin/main", "refs/remotes/origin/main"}
RESTORE_SOURCES = {"HEAD"} | ORIGIN_MAIN
WRITE_ALL_ARGS = {"tee", "rm", "truncate", "touch", "unlink", "shred"}
WRITE_LAST_ARG = {"cp", "install", "ln", "rsync"}
MODE_FIRST = {"chmod", "chown", "chgrp"}
WRAPPERS = {"sudo", "doas", "env", "nice", "ionice", "timeout", "command", "exec", "nohup", "setsid",
            "time", "stdbuf", "builtin"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
SHELL_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "time"}
SEPARATORS = {"&&", "||", ";", ";;", ";&", ";;&", "|", "|&", "&", "(", ")", "{", "}"}
IN_REDIR = {"<", "<<", "<<<", "<&", "<<-"}
OUT_REDIR = {">", ">>", ">|", "&>", "&>>", "<>", ">>|"}
MAX_DEPTH = 4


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


def _git(d: pathlib.Path, *args):
    while not d.exists() and d != d.parent:
        d = d.parent
    try:
        p = subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001
        return None
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def _dir(path: pathlib.Path) -> pathlib.Path:
    return path if path.is_dir() else path.parent


def _common_dir(path: pathlib.Path):
    out = _git(_dir(path), "rev-parse", "--path-format=absolute", "--git-common-dir")
    return pathlib.Path(out).resolve() if out else None


def _toplevel(path: pathlib.Path):
    out = _git(_dir(path), "rev-parse", "--show-toplevel")
    return pathlib.Path(out).resolve() if out else None


def repo_slug(url):
    """owner/repo from a git remote URL (https, ssh, scp-style or a proxy path), lowercased."""
    if not url:
        return None
    u = url.strip().lower()
    u = re.sub(r"\.git/?$", "", u).rstrip("/")
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u)          # scheme
    u = re.sub(r"^[^/@]*@", "", u)                       # user@
    u = u.replace(":", "/", 1) if re.match(r"^[^/]+:[^/]", u) else u   # scp-style host:path
    parts = [p for p in u.split("/") if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else None


_CACHE = {}


def _repo_common():
    if "common" not in _CACHE:
        _CACHE["common"] = _common_dir(REPO) or (REPO / ".git").resolve()
    return _CACHE["common"]


def this_slug():
    if "slug" not in _CACHE:
        _CACHE["slug"] = repo_slug(_git(REPO, "config", "--get", "remote.origin.url"))
    return _CACHE["slug"]


def _is_this_slug(s) -> bool:
    mine = this_slug()
    if not s:
        return False
    return (s == mine) if mine else s.rsplit("/", 1)[-1] == REPO.name.lower()


def in_this_repo(path: pathlib.Path) -> bool:
    """This clone, a worktree of it, or another clone of the same GitHub repository."""
    try:
        rp = path.resolve()
    except OSError:
        return False
    if rp == REPO or REPO in rp.parents:
        return True
    cd = _common_dir(rp)
    if cd is None:
        return False
    if cd == _repo_common():
        return True
    key = ("origin", str(cd))
    if key not in _CACHE:
        _CACHE[key] = _is_this_slug(repo_slug(_git(_dir(rp), "config", "--get", "remote.origin.url")))
    return _CACHE[key]


def _top_of(rp: pathlib.Path) -> pathlib.Path:
    return REPO if (rp == REPO or REPO in rp.parents) else (_toplevel(rp) or REPO)


# Cargo build output (`target/` at the top or one component down: broker/target, backend/target, …) is
# gitignored and never a harness file; refusing its rm blocked disk reclaim even under an operator GO
# (freeze-guard-blocks-target-debug-clean, q124 14 Nov). The path is resolved first, so `..` cannot escape.
BUILD_OUTPUT_RX = re.compile(r"^(?:[^/]+/)?target(?:/|$)")


def _allowed_rel(rel: str) -> bool:
    return rel in ALLOW_FILES or rel.startswith(ALLOW_PREFIXES) or bool(BUILD_OUTPUT_RX.match(rel))


def harness_rel(path: pathlib.Path):
    """The repo-relative path if `path` is a protected harness file of the repo, else None."""
    if not in_this_repo(path):
        return None
    rp = path.resolve()
    try:
        rel = rp.relative_to(_top_of(rp)).as_posix()
    except ValueError:
        return None
    if rel in ("", ".") or _allowed_rel(rel):
        return None
    return rel


def _is_settings(p: pathlib.Path) -> bool:
    return p.name in SETTINGS_NAMES and p.parent.name == ".nostromo-review-agent"


def classify_path(p: pathlib.Path):
    """Why a SHELL write to absolute path `p` is refused, or None."""
    if p.name in PROTECTED_RUNTIME:
        return f"writes the freeze's own state file {p.name}"
    if _is_settings(p):
        return f"writes a Claude settings file ({p}), which controls hooks"
    try:
        rp = p.resolve()
    except OSError:
        return None
    if in_this_repo(rp) and rp == _top_of(rp):
        return f"writes into the top of the observer repo ({rp})"
    rel = harness_rel(p)
    return f"writes the harness file {rel}" if rel else None


def _abs(tok: str, cwd: pathlib.Path) -> pathlib.Path:
    p = pathlib.Path(os.path.expanduser(tok))
    return p if p.is_absolute() else (cwd / p)


# ---- command substitution and variables -------------------------------------------------------
# "$(git rev-parse --show-toplevel)" becomes ${__NOSTROMO_TOP__} (the top of the current directory's
# repo); any other $(…) / `…` becomes ${__NOSTROMO_SUBST__} (unknown), and its INNER command is checked
# as a command of its own. Variables are expanded from the hook's environment and from assignments
# earlier in the same command; a path that still holds an unknown variable is judged by what follows it.
TOP_VAR, SUBST_VAR = "__NOSTROMO_TOP__", "__NOSTROMO_SUBST__"
TOP_INNER_RX = re.compile(r"^\s*git\s+(?:-C\s+(\S+)\s+)?rev-parse\s+--show-toplevel\s*$")
# `${NAME}`, `${NAME:-word}` and friends, the trims `${NAME%word}` `${NAME%%word}` `${NAME#word}` `${NAME##word}`,
# and `$NAME`. Any other `${…}` form is left in the text and marks the token unresolved (see _expand).
VAR_RX = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-=?+]|%%?|##?)([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")
UNKNOWN = object()


def _presub(cmd: str):
    """-> (command with substitutions replaced by placeholder variables, [inner commands])."""
    out, inners, i, n, quote = [], [], 0, len(cmd), None
    while i < n:
        c = cmd[i]
        if quote == "'":
            out.append(c)
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if c == "'" and quote is None:
            quote = "'"
            out.append(c)
            i += 1
            continue
        if c == '"':
            quote = None if quote == '"' else '"'
            out.append(c)
            i += 1
            continue
        if c == "$" and cmd.startswith("$(", i):
            depth, j = 0, i + 1
            while j < n:
                if cmd[j] == "(":
                    depth += 1
                elif cmd[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            inner = cmd[i + 2:j]
            if inner.startswith("(") and inner.endswith(")"):       # $(( arithmetic ))
                out.append("${%s}" % SUBST_VAR)
            else:
                m = TOP_INNER_RX.match(inner)
                if m and not m.group(1):
                    out.append("${%s}" % TOP_VAR)
                elif m and m.group(1).startswith("/"):
                    top = _toplevel(pathlib.Path(m.group(1)))
                    out.append(str(top) if top else "${%s}" % SUBST_VAR)
                else:
                    out.append("${%s}" % SUBST_VAR)
                    inners.append(inner)
            i = j + 1
            continue
        if c == "`":
            j = cmd.find("`", i + 1)
            j = n if j < 0 else j
            inner = cmd[i + 1:j]
            out.append("${%s}" % (TOP_VAR if TOP_INNER_RX.match(inner) and "-C" not in inner else SUBST_VAR))
            if not TOP_INNER_RX.match(inner):
                inners.append(inner)
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), inners


def _lookup(name, vars_):
    if name in vars_:
        return vars_[name]
    return os.environ.get(name)


def _expand(tok: str, vars_: dict, cur):
    """-> (expanded text, unresolved?)."""
    unresolved = False

    def sub(m):
        nonlocal unresolved
        name = m.group(1) or m.group(4)
        op, word = m.group(2), m.group(3)
        if name == TOP_VAR:
            top = None if cur is None else (REPO if in_this_repo(cur) else _toplevel(cur))
            if top is None:
                unresolved = True
                return m.group(0)
            return str(top)
        if name == SUBST_VAR:
            unresolved = True
            return m.group(0)
        v = _lookup(name, vars_)
        if op and op[0] in "%#":
            # A trim of a known value by a literal word is evaluated; a glob word, or an unknown value, leaves the
            # token unresolved, so it is judged by what follows the variable, never as a literal file name
            # (`cp $F ${F%.sh}-v1.sh` in a job tmp dir was refused as "the harness file ${F%.sh}-v1.sh").
            if v is None or v is UNKNOWN or re.search(r"[*?\[$]", word or ""):
                unresolved = True
                return m.group(0)
            if op[0] == "%":
                return v[:len(v) - len(word)] if word and v.endswith(word) else v
            return v[len(word):] if word and v.startswith(word) else v
        if op:
            unset = v is None or v is UNKNOWN or (op.startswith(":") and v == "")
            if op.endswith(("-", "=")):
                if unset:
                    text, un = _expand(word or "", vars_, cur)
                    unresolved = unresolved or un
                    return text
            elif op.endswith("+"):
                if v is UNKNOWN:
                    unresolved = True
                    return m.group(0)
                if unset:
                    return ""
                text, un = _expand(word or "", vars_, cur)
                unresolved = unresolved or un
                return text
        if v is None or v is UNKNOWN:
            unresolved = True
            return m.group(0)
        return v
    text = VAR_RX.sub(sub, tok)
    # A `${…}` form the regex does not model (`${F/a/b}`, `${F:0:3}`, `${F^^}`, `${#F}`) is not a literal path.
    return text, unresolved or "${" in text


def _suffix_after_vars(tok: str) -> str:
    """The part of a path after its last unresolved `$VAR` / `${…}`, without leading slashes."""
    last = 0
    for m in re.finditer(r"\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*", tok):
        last = m.end()
    return tok[last:].lstrip("/")


def _harness_suffix(suffix: str):
    """For a path whose base is unknown: a harness file only when what follows the variable names an
    existing top-level entry of this repo (bin/…, .nostromo-review-agent/…, CLAUDE.md, broker/…) outside the allowlist.
    `$SCRATCH/out.txt` or `$TMPDIR/x` is not."""
    suffix = suffix.strip()
    if not suffix or suffix in (".", ".."):
        return None
    first = suffix.split("/", 1)[0]
    if first in ("", ".", ".."):
        return None
    if _allowed_rel(suffix):
        return None
    return suffix if (REPO / first).exists() else None


def target_reason(tok: str, cur, vars_: dict):
    """Why a shell write to `tok` is refused, or None."""
    text, unresolved = _expand(tok, vars_, cur)
    base = os.path.basename(text.rstrip("/"))
    if base in PROTECTED_RUNTIME:
        return f"writes the freeze's own state file {base}"
    if not unresolved and (cur is not None or pathlib.Path(os.path.expanduser(text)).is_absolute()):
        return classify_path(_abs(text, cur if cur is not None else pathlib.Path("/")))
    suffix = text if not unresolved else _suffix_after_vars(text)
    if re.search(r"(^|/)\.nostromo-review-agent/settings(\.local)?\.json$", suffix):
        return f"writes a Claude settings file ({suffix}), which controls hooks"
    rel = _harness_suffix(suffix)
    return f"writes the harness file {rel}" if rel else None


def _dir_of(tok: str, cur, vars_: dict):
    """A directory argument (cd X, git -C X) resolved, or None when it cannot be known."""
    text, unresolved = _expand(tok, vars_, cur)
    if unresolved:
        return None
    p = pathlib.Path(os.path.expanduser(text))
    if p.is_absolute():
        return p
    return (cur / p) if cur is not None else None


# ---- lexing -----------------------------------------------------------------------------------
HEREDOC_RX = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _strip_heredocs(cmd: str) -> str:
    """Drop heredoc BODIES (keep the `<<WORD` line). A body is data — a status file's `> quote` line,
    a markdown `git commit` code span, a JSON blob — and must never be read as a command."""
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


def _tokens(cmd: str):
    """-> (tokens, lexed). `lexed` is False when shlex failed (unbalanced quotes) and a plain split
    was used, so `2>file` may still be glued together."""
    cmd = cmd.replace("\n", " ; ")
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        return list(lex), True
    except ValueError:
        return cmd.split(), False


def _segments(toks):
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


def _split_redirs(seg, lexed=True):
    """-> (words, output targets). Input redirections and their operands are dropped."""
    words, outs, skip = [], [], False
    for i, t in enumerate(seg):
        if skip:
            skip = False
            continue
        if t in IN_REDIR:
            skip = True
            continue
        if t in OUT_REDIR:
            if i + 1 < len(seg):
                outs.append(seg[i + 1])
            skip = True
            continue
        if t in (">&", "&>&"):
            skip = True
            continue
        if not lexed:                                      # `2>file` glued together by a plain split
            m = re.fullmatch(r"(?:\d|&)?>>?\|?([^>&|]\S*)", t)
            if m:
                outs.append(m.group(1))
                continue
        if re.fullmatch(r"\d", t) and i + 1 < len(seg) and (seg[i + 1] in OUT_REDIR or seg[i + 1] in IN_REDIR
                                                            or seg[i + 1] in (">&",)):
            continue                                       # the fd number of `2 > file`
        words.append(t)
    return words, outs


def _script_files(args, value_opts: set, value_letters: str):
    """sed / perl: the file operands (skipping the script and option values)."""
    pos, script_given, skip = [], False, False
    for t in args:
        if skip:
            skip = False
            continue
        if t in value_opts:
            script_given = script_given or t in ("-e", "-f", "-E", "--expression", "--file")
            skip = True
            continue
        if t.startswith("--"):
            if t.startswith(("--expression=", "--file=")):
                script_given = True
            continue
        if t.startswith("-") and len(t) > 1:
            if t[1] in "ef" and len(t) > 2 and t[1] in value_letters:     # -es/a/b/ attached
                script_given = True
            elif t[-1] in value_letters:
                script_given = script_given or t[-1] in "efE"
                skip = True
            continue
        pos.append(t)
    return pos if script_given else pos[1:]


def _in_place(args, long_opt: str) -> bool:
    for t in args:
        if t == long_opt or t.startswith(long_opt + "="):
            return True
        if t.startswith("-") and not t.startswith("--") and "i" in t[1:]:
            return True
    return False


VALUE_OPTS = {"truncate": {"-s", "--size", "-r", "--reference"},
              "touch": {"-d", "-t", "-r", "--date", "--reference"},
              "shred": {"-n", "-s", "--iterations", "--size", "--random-source"},
              "tee": set(), "rm": set(), "unlink": set(),
              "cp": {"-S", "--suffix"}, "install": {"-m", "--mode", "-o", "--owner", "-g", "--group", "-S", "--suffix"},
              "ln": {"-S", "--suffix"}, "rsync": {"-e", "--rsh", "--exclude", "--include", "--filter", "-f"},
              "chmod": set(), "chown": set(), "chgrp": set(), "mv": {"-S", "--suffix"}}
CHMOD_MODE_RX = re.compile(r"^(?:[ugoa]*[-+=][rwxXstugo]*(?:,[ugoa]*[-+=][rwxXstugo]*)*|[0-7]{3,4})$")


def _positional(args, value_opts):
    """Operands, skipping options and the values of options that take one."""
    out, skip = [], False
    for t in args:
        if skip:
            skip = False
            continue
        if t in value_opts:
            skip = True
            continue
        if t.startswith("-") and t != "-":
            continue
        out.append(t)
    return out


def _writer_targets(words, cur, vars_):
    """-> (is_writer, [explicit target tokens]) for one simple command (after wrappers)."""
    if not words:
        return False, []
    head, args = os.path.basename(words[0]), words[1:]
    opts_free = _positional(args, VALUE_OPTS.get(head, set()))
    if head in WRITE_ALL_ARGS:
        return True, opts_free
    if head == "mv":
        return True, opts_free                              # the source disappears too
    if head in WRITE_LAST_ARG:
        tdir = next((args[i + 1] for i, t in enumerate(args) if t in ("-t", "--target-directory") and i + 1 < len(args)),
                    None) or next((t.split("=", 1)[1] for t in args if t.startswith("--target-directory=")), None)
        srcs = [t for t in opts_free if t != tdir]
        dest = tdir if tdir else (opts_free[-1] if opts_free else None)
        if tdir is None:
            srcs = opts_free[:-1]
        if dest is None:
            return True, []
        out = [dest]
        d = _dir_of(dest, cur, vars_)
        if tdir is not None or (d is not None and d.is_dir()):
            out += [dest.rstrip("/") + "/" + os.path.basename(s.rstrip("/")) for s in srcs]
        return True, out
    if head == "chmod":
        if any(t.startswith("--reference") for t in args):
            return True, opts_free
        return True, [t for t in args if not CHMOD_MODE_RX.match(t) and not t.startswith("-")]
    if head in MODE_FIRST:
        return True, opts_free[1:] if not any(t.startswith("--reference") for t in args) else opts_free
    if head == "dd":
        return True, [t[3:] for t in args if t.startswith("of=")]
    if head == "sed":
        if not _in_place(args, "--in-place"):
            return False, []
        return True, _script_files(args, {"-e", "-f", "-l", "--expression", "--file", "--line-length"}, "efl")
    if head == "perl":
        if not _in_place(args, "--in-place"):
            return False, []
        return True, _script_files(args, {"-e", "-E"}, "eE")
    if head == "patch":
        d = next((args[i + 1] for i, t in enumerate(args) if t in ("-d", "--directory") and i + 1 < len(args)), None)
        d = d or next((t.split("=", 1)[1] for t in args if t.startswith("--directory=")), None)
        explicit = [t for t in _positional(args, {"-d", "--directory", "-p", "-i", "--input", "-o", "--output",
                                                  "-B", "-D", "-F", "-V", "-Y", "-z", "-r"})]
        return True, [(d or ".") + "/."] + explicit
    if head == "find" and any(t in ("-delete", "-exec", "-execdir", "-ok", "-okdir") for t in args):
        if "-delete" not in args:
            i = next(i for i, t in enumerate(args) if t in ("-exec", "-execdir", "-ok", "-okdir"))
            sub = [t for t in args[i + 1:] if t not in (";", "\\;", "+", "{}")]
            if not _writer_targets(sub, cur, vars_)[0] and not (sub and os.path.basename(sub[0]) == "git"):
                return False, []
        starts = []
        for t in args:
            if t.startswith("-") or t in ("(", "!", "\\("):
                break
            starts.append(t)
        return True, [s.rstrip("/") + "/." for s in (starts or ["."])]
    return False, []


def _dir_target_reason(tok, cur, vars_):
    """A directory operand ending in '/.' (patch -d, find start): refused when it is the repo top or
    a harness directory."""
    base = tok[:-2] if tok.endswith("/.") else tok
    d = _dir_of(base or ".", cur, vars_)
    if d is None:
        return target_reason(base, cur, vars_)
    try:
        rd = d.resolve()
    except OSError:
        return None
    if in_this_repo(rd):
        top = _top_of(rd)
        rel = rd.relative_to(top).as_posix() if rd != top else ""
        if not rel or not _allowed_rel(rel + "/"):
            return f"writes inside the observer repo ({rel or 'its top'})"
    return None


def _check_tokens(tokens, reason_tok):
    for t in tokens:
        if t in ("/dev/null", "-", "/dev/stdout", "/dev/stderr") or t.startswith("&"):
            continue
        why = _dir_target_reason(t, *reason_tok) if t.endswith("/.") else target_reason(t, *reason_tok)
        if why:
            return why
    return None


def _git_parse(args, cur, vars_, genv):
    """git's global options -> (subcommand args, the directory git acts on, or None if unresolvable)."""
    gdir = cur
    if "GIT_WORK_TREE" in genv or "GIT_DIR" in genv:
        gdir = _dir_of(genv.get("GIT_WORK_TREE") or genv.get("GIT_DIR"), cur, vars_)
    while args and args[0].startswith("-"):
        a0 = args[0]
        if a0 == "-C" and len(args) > 1:
            gdir = _dir_of(args[1], gdir, vars_)
            args = args[2:]
        elif a0 in ("--git-dir", "--work-tree") and len(args) > 1:
            gdir = _dir_of(args[1], cur, vars_)
            args = args[2:]
        elif a0.startswith(("--git-dir=", "--work-tree=")):
            gdir = _dir_of(a0.split("=", 1)[1], cur, vars_)
            args = args[1:]
        elif a0 in ("-c", "--namespace", "--exec-path") and len(args) > 1:
            args = args[2:]
        else:
            args = args[1:]
    return args, gdir


def _git_check(args, gdir, vars_):
    """Refusal reason for one git invocation (args after `git` and its global options), or None."""
    sub = args[0] if args else ""
    rest = args[1:]
    pos = [t for t in rest if not t.startswith("-")]
    if sub in ("merge", "rebase", "cherry-pick", "revert", "am") and GIT_RECOVERY_FLAGS & set(rest):
        return None
    if sub == "push":
        for t in rest:
            if ("/" in t or ":" in t) and _is_this_slug(repo_slug(t)) and not t.startswith(("HEAD", "refs/")):
                return f"`git push` to the observer repo ({t})"
    in_repo = gdir is None or in_this_repo(gdir)
    where = f"({gdir})" if gdir is not None else "(a directory that cannot be resolved; use a literal path outside the observer repo)"
    if not in_repo:
        return None
    if sub in GIT_MUTATE:
        return f"`git {sub}` in the observer repo {where}"
    if sub == "merge":
        if "--ff-only" in rest and all(p in ORIGIN_MAIN | {"@{u}", "@{upstream}"} for p in pos):
            return None
        return f"`git merge` other than `--ff-only origin/main` in the observer repo {where}"
    if sub == "pull":
        if "--ff-only" in rest and not {"--rebase", "-r"} & set(rest) and pos in ([], ["origin", "main"]):
            return None
        return f"`git pull` other than `--ff-only [origin main]` in the observer repo {where}"
    if sub == "checkout":
        if {"-b", "-B", "--orphan", "--detach"} & set(rest) or "--" not in rest:
            return f"`git checkout` of a branch or revision in the observer repo {where} (restore a file with `git checkout -- <file>`)"
        before = [t for t in rest[:rest.index("--")] if not t.startswith("-")]
        if before and not (len(before) == 1 and before[0] in RESTORE_SOURCES):
            return f"`git checkout {before[0]} -- …` (a revision other than HEAD / origin/main) in the observer repo {where}"
        return None
    if sub == "restore":
        src = None
        for i, t in enumerate(rest):
            if t in ("-s", "--source") and i + 1 < len(rest):
                src = rest[i + 1]
            elif t.startswith("--source="):
                src = t.split("=", 1)[1]
            elif t.startswith("-s") and len(t) > 2:
                src = t[2:]
        if src is not None and src not in RESTORE_SOURCES:
            return f"`git restore --source={src}` in the observer repo {where}"
        return None
    return None


def check_bash(cmd: str, cwd, _depth: int = 0, _vars=None):
    """-> a refusal reason, or None."""
    if _depth > MAX_DEPTH:
        return None
    cmd, inners = _presub(_strip_heredocs(cmd))
    cur = cwd          # None once a `cd` goes somewhere that cannot be resolved
    vars_ = dict(_vars or {})
    for inner in inners:
        why = check_bash(inner, cur, _depth + 1, vars_)
        if why:
            return why + " (inside a command substitution)"
    toks, lexed = _tokens(cmd)
    for seg in _segments(toks):
        words, outs = _split_redirs(seg, lexed)
        # `NAME=value …` alone / `export NAME=value`: record it (a later path may use it).
        body = words[1:] if words and words[0] in ("export", "local", "declare", "readonly", "typeset") else words
        if body and all(ASSIGN_RX.match(t) for t in body):
            for t in body:
                name, val = ASSIGN_RX.match(t).groups()
                text, unresolved = _expand(val, vars_, cur)
                vars_[name] = UNKNOWN if unresolved else text
            why = _check_tokens(outs, (cur, vars_))
            if why:
                return f"a redirection {why}"
            continue
        # `for NAME in a b …`: one resolved item is the variable's value, anything else leaves it unknown.
        if len(words) >= 3 and words[0] == "for" and words[2] == "in" and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", words[1]):
            items = [_expand(w, vars_, cur) for w in words[3:]]
            vars_[words[1]] = items[0][0] if len(items) == 1 and not items[0][1] and not re.search(r"[*?\[]", items[0][0]) else UNKNOWN
            continue
        # Leading `NAME=value` (a per-command environment), then wrappers (sudo, env, timeout, flock …).
        genv = {}
        changed = True
        while words and changed:
            changed = False
            # A shell keyword in front of the command (`do cd $d`, `then git commit`, `! git …`) hid it from every
            # check below: `if true; then git commit -m x; fi` passed, and a `cd` after `do` was never followed.
            while words and words[0] in SHELL_KEYWORDS:
                words = words[1:]
                changed = True
            while words and ASSIGN_RX.match(words[0]):
                n_, v_ = ASSIGN_RX.match(words[0]).groups()
                genv[n_] = v_
                words = words[1:]
                changed = True
            if words and os.path.basename(words[0]) in WRAPPERS:
                words = words[1:]
                while words and (words[0].startswith("-") or re.fullmatch(r"\d+(\.\d+)?[smhd]?", words[0])):
                    words = words[1:]
                changed = True
            if words and os.path.basename(words[0]) == "flock":
                words = words[1:]
                while words and words[0].startswith("-"):
                    if words[0] in ("-c", "--command") and len(words) > 1:
                        why = check_bash(words[1], cur, _depth + 1, vars_)
                        if why:
                            return why
                        words = []
                        break
                    words = words[1:] if words[0] not in ("-w", "--timeout", "-E", "--conflict-exit-code") else words[2:]
                if words:
                    words = words[1:]                         # the lock file
                    if words and words[0] in ("-c", "--command") and len(words) > 1:
                        why = check_bash(words[1], cur, _depth + 1, vars_)
                        if why:
                            return why
                        words = []
                changed = True
        head = os.path.basename(words[0]) if words else ""
        git_args, gdir = [], cur
        if head == "git":
            git_args, gdir = _git_parse(words[1:], cur, vars_, genv)
        # `git show origin/main:<f> > <f>` resyncs a file to what the operator already merged; every other
        # redirection (an older revision included) is judged like any write.
        resync = head == "git" and git_args[:1] == ["show"] and any(
            a.startswith(("origin/main:", "refs/remotes/origin/main:")) for a in git_args[1:])
        if not resync:
            why = _check_tokens(outs, (cur, vars_))
            if why:
                return f"a redirection {why}"
        if not words:
            continue
        if head == "cd":
            cur = _dir_of(words[1], cur, vars_) if len(words) > 1 else pathlib.Path(os.path.expanduser("~"))
            continue
        if head in SHELLS:
            ci = next((i for i, t in enumerate(words[1:], 1)
                       if t == "-c" or (re.fullmatch(r"-[A-Za-z]+", t) and "c" in t)), None)
            if ci is not None:
                cmd_arg = next((t for t in words[ci + 1:] if not t.startswith("-")), None)
                if cmd_arg is not None:
                    why = check_bash(cmd_arg, cur, _depth + 1, vars_)
                    if why:
                        return why
                continue
        if head == "eval":
            why = check_bash(" ".join(words[1:]), cur, _depth + 1, vars_)
            if why:
                return why
            continue
        if any(os.path.basename(t) == "nostromo-plan-state.py" for t in words) and "--grant" in words:
            return ("`nostromo-plan-state.py --grant` from the Bash tool: only the operator opens a harness "
                    "window, from their own terminal")
        if head == "git":
            why = _git_check(git_args, gdir, vars_)
            if why:
                return why
            continue
        if head == "gh" and len(words) > 1:
            repo_arg = None
            for i, t in enumerate(words):
                if t in ("-R", "--repo") and i + 1 < len(words):
                    repo_arg = words[i + 1]
                elif t.startswith("--repo="):
                    repo_arg = t.split("=", 1)[1]
            if words[1] == "pr" and len(words) > 2 and words[2] in ("create", "merge", "edit", "close", "reopen", "ready", "review"):
                if repo_arg:
                    if _is_this_slug(repo_slug(repo_arg) or repo_arg.lower()):
                        return f"`gh pr {words[2]}` on {repo_arg}"
                elif cur is None or in_this_repo(cur):
                    return f"`gh pr {words[2]}` from the observer repo ({cur or 'an unresolved directory'})"
                continue
            if words[1] == "api":
                target = next((t for t in words[2:] if re.search(r"(^|/)repos/[^/]+/[^/]+", t)), "")
                m = re.search(r"repos/([^/]+/[^/?]+)", target)
                method = next((words[i + 1].upper() for i, t in enumerate(words) if t in ("-X", "--method") and i + 1 < len(words)), None)
                writes = (method not in (None, "GET")) or any(t in ("-f", "-F", "--field", "--raw-field", "--input") for t in words)
                if m and writes and _is_this_slug(m.group(1).lower()):
                    return f"`gh api {method or 'POST'} {target}` on the observer repo"
                continue
            continue
        if head == "xargs":
            sub = words[1:]
            while sub and sub[0].startswith("-"):
                sub = sub[2:] if sub[0] in ("-n", "-I", "-P", "-L", "-d", "-a", "-E", "-s", "-i") and len(sub) > 1 else sub[1:]
            if sub and os.path.basename(sub[0]) == "git":
                why = _git_check(*_git_parse(sub[1:], cur, vars_, {}), vars_)
                if why:
                    return f"`xargs` running {why}"
                continue
            is_w, explicit = _writer_targets(sub, cur, vars_)
            if is_w:
                name = os.path.basename(sub[0])
                why = _check_tokens(explicit, (cur, vars_))
                if why:
                    return f"`xargs {name}` {why}"
                # The paths arrive on stdin: judge the rest of the command's path-like words (those whose
                # directory exists, so a sed script such as s/a/b/ is not mistaken for a path).
                others = [t for t in toks if t not in SEPARATORS and not t.startswith("-") and not ASSIGN_RX.match(t)]
                pathlike = [t for t in others if "/" in t and cur is not None and _abs(t, cur).parent.exists()]
                why = _check_tokens(pathlike, (cur, vars_))
                if why:
                    return f"`xargs {name}` fed paths where one {why}"
                if cur is None or (in_this_repo(cur) and not any(t.startswith(ALLOW_PREFIXES) for t in others)):
                    return f"`xargs {name}` writing paths from stdin inside the observer repo"
            continue
        is_w, targets = _writer_targets(words, cur, vars_)
        if is_w:
            why = _check_tokens(targets, (cur, vars_))
            if why:
                return f"`{head}` {why}"
    return None


# ---- crew never run sudo (crew-passwordless-sudo) ---------------------------------------------
# 2026-10-03 14:08-14:09 (journalctl): crew in the sampleproject4 / sampleproject5 clones ran `sudo systemctl
# start`, and this host's sudo answered without a password; the no-sudo rule was prose only. A WORKER
# (OBSERVER_TERM_SPAWN_ROLE=worker, set on every broker-spawned crew claude) is refused sudo / doas in
# every form this parser sees: direct or by path, behind env / timeout / nohup / nice / flock / xargs /
# find -exec, after any separator, inside bash -c / eval / $(…) / a heredoc fed to a shell, or through a
# variable or $(which sudo). A word that only mentions sudo (a grep pattern, a commit message, a data
# heredoc) is an argument and passes. The XO (no worker role) is unaffected. A mandatory rule, so neither
# NOSTROMO_FREEZE_GUARD=off nor the plan state touches it. Like the freeze, a guardrail and not a sandbox:
# an interpreter (python3 -c 'subprocess.run(["sudo", …])') is not inspected.
ROOT_CMDS = {"sudo", "doas"}
WRAPPER_VALUE_OPTS = {"timeout": {"-s", "--signal", "-k", "--kill-after"}, "nice": {"-n", "--adjustment"},
                      "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
                      "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
                      "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
                      "time": {"-f", "--format", "-o", "--output"}, "exec": {"-a"}}
XARGS_VALUE_OPTS = {"-n", "-I", "-P", "-L", "-d", "-a", "-E", "-s", "--max-args", "--replace", "--max-procs",
                    "--max-lines", "--delimiter", "--arg-file", "--eof", "--max-chars"}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}


def _mentions_root(cmd: str) -> bool:
    toks, _ = _tokens(cmd)
    return any(os.path.basename(t) in ROOT_CMDS for t in toks)


def _shell_heredoc_bodies(cmd: str):
    """Heredoc bodies on a line that runs a shell reading stdin (`bash <<EOF`, `cat <<EOF | sh`): those
    bodies are commands, not data. _strip_heredocs drops every body, which is right for writes only."""
    lines, i, out = cmd.split("\n"), 0, []
    while i < len(lines):
        line = lines[i]
        delims = [m.group(2) for m in HEREDOC_RX.finditer(line)]
        i += 1
        runs_shell = False
        if delims:
            for seg in _segments(_tokens(HEREDOC_RX.sub(" ", line))[0]):
                words = _split_redirs(seg)[0]
                while words and (ASSIGN_RX.match(words[0]) or os.path.basename(words[0]) in WRAPPERS - ROOT_CMDS):
                    words = words[1:]
                if words and os.path.basename(words[0]) in SHELLS and not any(
                        re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", t) for t in words[1:]):
                    runs_shell = True
        for d in delims:
            body = []
            while i < len(lines) and lines[i].strip() != d:
                body.append(lines[i])
                i += 1
            i += 1
            if runs_shell:
                out.append("\n".join(body))
    return out


def _root_in_words(words, vars_, inners, depth):
    """Why one simple command runs sudo / doas, or None. Peels assignments and wrappers to the command
    that actually runs, recursing into the commands a shell, eval, flock, xargs or find -exec would run."""
    while words:
        while words and ASSIGN_RX.match(words[0]):
            words = words[1:]
        if not words:
            return None
        text, _ = _expand(words[0], vars_, None)
        head = os.path.basename(text)
        if head in ROOT_CMDS:
            return f"`{head}`" + ("" if words[0] == head else f" (written {words[0]!r})")
        if SUBST_VAR in text and any(_mentions_root(x) for x in inners):
            return "a command named by a substitution that looks up sudo / doas (`$(which sudo) …`)"
        rest = words[1:]
        if head in WRAPPERS:
            if head == "command" and any(t in ("-v", "-V") for t in rest[:2]):
                return None                                    # a lookup, not a run
            opts = WRAPPER_VALUE_OPTS.get(head, set())
            while rest and rest[0].startswith("-") and rest[0] != "-":
                if head == "env" and (rest[0] in ("-S", "--split-string") and len(rest) > 1
                                      or rest[0].startswith("--split-string=")):
                    why = sudo_reason(rest[1] if "=" not in rest[0] else rest[0].split("=", 1)[1], depth + 1, vars_)
                    if why:
                        return why
                rest = rest[2:] if rest[0] in opts else rest[1:]
            if head == "timeout" and rest:
                rest = rest[1:]                                # the duration
            words = rest
            continue
        if head == "flock":
            while rest and rest[0].startswith("-"):
                if rest[0] in ("-c", "--command") and len(rest) > 1:
                    return sudo_reason(rest[1], depth + 1, vars_)
                rest = rest[2:] if rest[0] in ("-w", "--timeout", "-E", "--conflict-exit-code") else rest[1:]
            rest = rest[1:]                                    # the lock file
            if rest and rest[0] in ("-c", "--command") and len(rest) > 1:
                return sudo_reason(rest[1], depth + 1, vars_)
            words = rest
            continue
        if head in SHELLS:
            ci = next((i for i, t in enumerate(rest) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", t)), None)
            arg = next((t for t in rest[ci + 1:] if not t.startswith("-")), None) if ci is not None else None
            return sudo_reason(arg, depth + 1, vars_) if arg is not None else None
        if head == "eval":
            return sudo_reason(" ".join(rest), depth + 1, vars_)
        if head == "xargs":
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in XARGS_VALUE_OPTS else rest[1:]
            words = rest
            continue
        if head == "find":
            for i, t in enumerate(rest):
                if t in FIND_EXEC:
                    sub = []
                    for u in rest[i + 1:]:
                        if u in (";", "\\;", "+"):
                            break
                        sub.append(u)
                    why = _root_in_words(sub, vars_, inners, depth)
                    if why:
                        return why
        return None
    return None


def sudo_reason(cmd: str, _depth: int = 0, _vars=None):
    """-> why a Bash command runs sudo / doas, or None."""
    if _depth > MAX_DEPTH or not cmd:
        return None
    for body in _shell_heredoc_bodies(cmd):
        why = sudo_reason(body, _depth + 1, _vars)
        if why:
            return why + " (in a heredoc fed to a shell)"
    cmd, inners = _presub(_strip_heredocs(cmd))
    vars_ = dict(_vars or {})
    for inner in inners:
        why = sudo_reason(inner, _depth + 1, vars_)
        if why:
            return why + " (inside a command substitution)"
    toks, lexed = _tokens(cmd)
    for seg in _segments(toks):
        words, _outs = _split_redirs(seg, lexed)
        body = words[1:] if words and words[0] in ("export", "local", "declare", "readonly", "typeset") else words
        if body and all(ASSIGN_RX.match(t) for t in body):
            for t in body:
                name, val = ASSIGN_RX.match(t).groups()
                text, unresolved = _expand(val, vars_, None)
                vars_[name] = UNKNOWN if unresolved else text
            continue
        why = _root_in_words(words, vars_, inners, _depth)
        if why:
            return why
    return None


def crew_refusal(payload: dict):
    """-> why a WORKER's tool call is refused for running sudo / doas, or None (the XO is never refused)."""
    if os.environ.get("OBSERVER_TERM_SPAWN_ROLE", "").strip().lower() != "worker":
        return None
    if (payload.get("tool_name") or "") != "Bash":
        return None
    return sudo_reason(str((payload.get("tool_input") or {}).get("command") or ""))


def _settings_content(tool: str, ti: dict) -> str:
    """The text a settings edit adds OR replaces: removing a hook entry changes hooks as much as adding one."""
    if tool == "Write":
        return str(ti.get("content") or "")
    if tool == "Edit":
        return str(ti.get("old_string") or "") + "\n" + str(ti.get("new_string") or "")
    if tool == "MultiEdit":
        return "\n".join(str((e or {}).get("old_string") or "") + "\n" + str((e or {}).get("new_string") or "")
                         for e in (ti.get("edits") or []))
    return str(ti.get("new_source") or "")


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
        p = _abs(fp, cwd)
        if p.name in PROTECTED_RUNTIME:
            return f"{tool} of the freeze's own state file {p.name}"
        if _is_settings(p) and SETTINGS_RX.search(_settings_content(tool, ti)):
            return f"{tool} of {p} that touches hooks or the freeze switch"
        rel = harness_rel(p)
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
        crew = crew_refusal(payload)
    except Exception as exc:  # noqa: BLE001 — never block on a guard bug
        _log(f"guard error (allowed): crew sudo check: {type(exc).__name__}: {exc}")
        crew = None
    if crew:
        sys.stderr.write(
            f"CREW SUDO GUARD: refused — this command runs {crew}.\n"
            "Crew sessions (OBSERVER_TERM_SPAWN_ROLE=worker) never run sudo or doas, in any form: root on this "
            "host is the XO's alone. Do not work around this (no other path, wrapper or interpreter). Hand the "
            "root-only step back to the XO: say in your report exactly which command needs root and why, and "
            "carry on with the work that does not need it.\n")
        _log(f"refused (crew sudo): {crew}")
        return 2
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
