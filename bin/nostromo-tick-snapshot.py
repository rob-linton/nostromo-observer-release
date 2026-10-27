#!/usr/bin/env python3
"""nostromo-tick-snapshot.py — every per-pane FACT /tick needs, gathered deterministically, with a
SUGGESTED category the model confirms or overrides.

Harness v3. Before this, each tick re-derived the fleet by hand: a Bash block of git commands per
pane, a b3sum of each screen, a stat of each worklog, a grep of /proc/locks, a count of recent nudges
from the decision log — dozens of tool calls whose outputs all landed in the controller's context,
and whose categorisation drifted (89 of 90 rows read `busy_progressing` while 5 of 6 lanes were
queued on the cargo lock, panel wf_8924bda8-dcf). This script does the gathering in one run and
prints a compact per-pane table plus the JSON the tick reasons over. The model still JUDGES: the
suggested category is a starting point with its evidence, never a verdict to copy.

Facts per worker pane (broker HTTP, the same data list_panes returns):
  guards        ready / paused / user_active / console_active / connected -> skip_reason
  state         headless, headless_state, idle_for_secs, model, topic
  screen        16-hex sha256 of the screen with its self-ticking parts masked (spinner time and token
                counter, status-bar percentages), consecutive_same (samples >= --min-sample-s apart), the
                spinner's token count and how many samples it has been frozen,
                the last lines, and pty tells (spinner, empty prompt, permission prompt, context-full)
  git           branch, short HEAD, dirty tracked files (filtered as tick.md filters them), untracked
                count, ahead/behind of its upstream (no fetch), from the worktree of the clone the lane's tool
                calls named last (`tree`, `tree_source`, `tree_why`; the clone root when none)
  lock          holder / waiter on the shared cargo lock, with wait or hold minutes (from the build-lock.sh wrapper
                above the flock pid when there is one)
  history       nudges in the last 30 min and the last 3 categories, from the decision log
Fleet facts: plan state + freeze, MASTER_PLAN sha (b3sum when installed, else sha256, tool named; also at the top
level, and each new digest appended to master-plan-digests.jsonl for I14), slots, and the lock queue.

Usage:  nostromo-tick-snapshot.py [--json] [--no-state-write] [--min-sample-s 600]
        nostromo-tick-snapshot.py --from-json FIXTURE   (tests: panes/slots/screens/locks/procs/git)
Writes: reports/orchestrator/tick-snapshot.json (latest) and snapshot-state.json (screen-hash
        tracking; pane-state.json stays the MODEL's file — this script only reads it).
Exit 0 always; a broker or git failure is reported in the output, never raised.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
LOCK_RX = re.compile(r"^\d+:\s+(->\s+)?(\w+)\s+\S+\s+\S+\s+(\d+)\s+([0-9a-f]+):([0-9a-f]+):(\d+)\s", re.I)
SPINNER_RX = re.compile(r"esc to interrupt|\(\d+m? ?\d*s\s*·|✻|✽|✶|✢|✳", re.I)
PERMISSION_RX = re.compile(r"Do you want to (proceed|make this edit|create)|❯\s*1\.\s*Yes", re.I)
CONTEXT_FULL_RX = re.compile(r"Context left until auto-compact:\s*0%|context (window )?(is )?full|Prompt is too long", re.I)
PROMPT_LINE_RX = re.compile(r"^\s*[│|]?\s*❯\s?(.*?)\s*[│|]?\s*$")
IGNORED_DIRTY = ("node_modules/", "target/", "build/", ".DS_Store")
TRANSCRIPT_TAIL_BYTES = 3_000_000


def now():
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


# ------------------------------------------------------------------ sources (live or fixture)
class Live:
    def __init__(self):
        self.url = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910").rstrip("/")
        tok_path = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.expanduser("~/.observer-term-review"))) / "token"
        try:
            self.token = tok_path.read_text().strip()
        except OSError:
            self.token = ""

    def get(self, path):
        req = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def panes(self):
        return self.get("/panes?role=worker")

    def slots(self):
        d = self.get("/slots")
        return d.get("slots", d) if isinstance(d, dict) else d

    def screen(self, pane_id):
        return (self.get(f"/panes/{pane_id}/screen") or {}).get("text") or ""

    def locks_text(self):
        try:
            return pathlib.Path("/proc/locks").read_text()
        except OSError:
            return ""

    def lock_inode(self, path):
        try:
            return os.stat(path).st_ino
        except OSError:
            return None

    def proc(self, pid):
        """{cwd, ppid, age_s, cmdline} for a pid, or None."""
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            argv = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            argv = []
        try:
            stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
            fields = stat.rsplit(")", 1)[1].split()
            ppid, start_ticks = int(fields[1]), int(fields[19])
            uptime = float(pathlib.Path("/proc/uptime").read_text().split()[0])
            age = uptime - start_ticks / os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, IndexError):
            return {"cwd": cwd, "ppid": None, "age_s": None, "cmdline": argv} if cwd else None
        return {"cwd": cwd, "ppid": ppid, "age_s": round(age), "cmdline": argv}

    def train_state(self):
        """(queue entries, consumed cursor, claims) from the build train's spool dir, or None."""
        d = pathlib.Path(os.environ.get("NOSTROMO_BUILD_TRAIN_DIR", "/var/tmp/build-train"))
        try:
            lines = (d / "queue.jsonl").read_text(errors="replace").splitlines()
        except OSError:
            return None
        queue = []
        for ln in lines:
            try:
                queue.append(json.loads(ln))
            except ValueError:
                queue.append({})
        try:
            cur = int((d / "consumed").read_text().strip() or "0")
        except (OSError, ValueError):
            cur = 0
        try:
            claims = json.loads((d / "claims.json").read_text())
        except (OSError, ValueError):
            claims = []
        return queue, cur, claims if isinstance(claims, list) else []

    def git(self, cwd, *args):
        try:
            p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        return p.stdout if p.returncode == 0 else None

    def tool_calls(self, cwd):
        """The inputs of the tool calls in the tail of the newest Claude Code transcript for `cwd`, oldest first
        (fixtures use the same files, under NOSTROMO_CLAUDE_PROJECTS). Tool RESULTS are left out: a `git worktree
        list` result names every tree."""
        projects = os.environ.get("NOSTROMO_CLAUDE_PROJECTS") or os.path.expanduser("~/.nostromo-review-agent/projects")
        d = pathlib.Path(projects) / re.sub(r"[^A-Za-z0-9]", "-", cwd)
        try:
            newest = max(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
            with open(newest, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - TRANSCRIPT_TAIL_BYTES))
                lines = fh.read().decode(errors="replace").splitlines()[1 if size > TRANSCRIPT_TAIL_BYTES else 0:]
        except (OSError, ValueError):
            return []
        calls = []
        for ln in lines:
            if '"tool_use"' not in ln:
                continue
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            content = (r.get("message") or {}).get("content") if r.get("type") == "assistant" else None
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    calls.append(json.dumps(b.get("input"), ensure_ascii=False))
        return calls


class Fixture(Live):
    def __init__(self, path):
        self.d = json.loads(pathlib.Path(path).read_text())
        self.url, self.token = "fixture", ""

    def panes(self):
        return self.d.get("panes", [])

    def slots(self):
        return self.d.get("slots", [])

    def screen(self, pane_id):
        return (self.d.get("screens") or {}).get(pane_id, "")

    def locks_text(self):
        return self.d.get("locks_text", "")

    def lock_inode(self, path):
        if "lock_inodes" in self.d:
            return self.d["lock_inodes"].get(path)
        return None if path.endswith((".slot1", ".slot2")) else self.d.get("lock_inode")

    def train_state(self):
        t = self.d.get("train")
        return (t.get("queue", []), t.get("consumed", 0), t.get("claims", [])) if t else None

    def proc(self, pid):
        return (self.d.get("procs") or {}).get(str(pid))

    def git(self, cwd, *args):
        g = (self.d.get("git") or {}).get(cwd)
        if g is None:
            return None
        key = " ".join(args)
        for k, v in g.items():
            if key.startswith(k):
                return v
        return ""


# ------------------------------------------------------------------ helpers
def plan_facts(write=True):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ps", pathlib.Path(__file__).with_name("nostromo-plan-state.py"))
    ps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ps)
    st = ps.status()
    sha, tool, b3 = None, None, None
    try:
        data = ps.plan_path().read_bytes()
    except OSError:
        data = None
    if data is not None:
        full = hashlib.sha256(data).hexdigest()
        # Any b3sum failure (a timeout, undecodable output) falls back to sha256: only OSError was caught, so one
        # would raise out of here and crash the whole snapshot (tick-snapshot-master-plan-sha-null).
        try:
            if shutil.which("b3sum"):
                p = subprocess.run(["b3sum", "--no-names"], input=data, capture_output=True, timeout=10)
                out = p.stdout.decode().split()[0] if p.returncode == 0 and p.stdout.strip() else ""
                if re.fullmatch(r"[0-9a-f]{64}", out):
                    b3 = out
        except Exception:  # noqa: BLE001
            b3 = None
        sha, tool = (b3[:12], "b3sum") if b3 else (full[:12], "sha256")
        if write:
            record_plan_digest(full, b3)
    return {"state": st.get("plan_state"), "frozen": st.get("frozen"), "freeze_why": st.get("why"),
            "master_plan_sha": sha, "master_plan_sha_tool": tool}


def record_plan_digest(sha256_hex, b3_hex):
    """Append a plan digest the snapshot has not stamped before to master-plan-digests.jsonl (append-only). The plan
    is gitignored and live-status edits keep no copy, so without this I14 reads every row stamped before an edit as
    unknown_plan_sha (~300 rows, i14-plan-sha-unknown-after-plan-edit)."""
    path = reports_dir() / "master-plan-digests.jsonl"
    try:
        known = path.read_text(errors="replace") if path.is_file() else ""
        if sha256_hex in known:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps({"ts": now().isoformat(), "sha256": sha256_hex, "blake3": b3_hex,
                                 "source": "tick-snapshot"}) + "\n")
    except OSError:
        pass


def lock_facts(src, panes):
    """Holder and waiters of the cargo lock AND of build-lock.sh's slot files. Under the two-slot build-lock.sh
    the lock itself is held SHARED by flock(1) children that have exited, and jobs queue on `<lock>.slot1/2`
    (panelwf964117:M2, panelwf6ea0da:C4), so the slots are where a lane's wait shows."""
    path = os.environ.get("NOSTROMO_CARGO_LOCK", "/tmp/nostromo-cargo.lock")
    ino = src.lock_inode(path)
    out = {"path": path, "inode": ino, "holder": None, "waiters": [], "slots": []}
    slot_inos = {src.lock_inode(f"{path}.slot{n}"): f"slot{n}" for n in (1, 2)}
    slot_inos.pop(None, None)
    if ino is None and not slot_inos:
        return out
    cwds = sorted({p.get("cwd") for p in panes if p.get("cwd")}, key=len, reverse=True)

    def owner(pid):
        seen = 0
        while pid and seen < 40:
            pr = src.proc(pid)
            if not pr:
                return None
            c = pr.get("cwd") or ""
            if c == str(REPO) or c.startswith(str(REPO) + "/"):
                return "xo"
            for pc in cwds:
                if c == pc or c.startswith(pc.rstrip("/") + "/"):
                    return pc
            pid, seen = pr.get("ppid"), seen + 1
        return None

    def age_min(pr):
        """Minutes since the nearest build-lock.sh wrapper at or above process `pr` started, else its own age. The
        wrapper re-queues every POLL=5 s with a fresh `flock -w 5` child, so that child's age read 0.0 for a lane that
        had waited 20+ min (panelwf08dafe:C0, panelwf77643d:C0). Only argv[0..1] count: a shell whose -c text merely
        names the script is not the wrapper."""
        cur, seen = pr, 0
        while cur and seen < 40:
            if any(os.path.basename(a) == "build-lock.sh" for a in (cur.get("cmdline") or [])[:2]):
                return round((cur.get("age_s") or 0) / 60, 1)
            p, seen = cur.get("ppid"), seen + 1
            cur = src.proc(p) if p else None
        return round((pr.get("age_s") or 0) / 60, 1)

    slots ={name: {"slot": name, "inode": i, "holder": None, "waiters": []} for i, name in slot_inos.items()}
    for line in src.locks_text().splitlines():
        m = LOCK_RX.match(line)
        if not m:
            continue
        lino = int(m.group(6))
        if ino is not None and lino == int(ino):
            tgt = out
        elif lino in slot_inos:
            tgt = slots[slot_inos[lino]]
        else:
            continue
        pid = int(m.group(3))
        pr = src.proc(pid) or {}
        rec = {"pid": pid, "owner_cwd": owner(pid), "age_min": age_min(pr)}
        if m.group(1):
            tgt["waiters"].append(rec)
        elif tgt["holder"] is None:
            tgt["holder"] = rec
    out["slots"] = [slots[k] for k in sorted(slots)]
    return out


def train_facts(src, panes):
    """Per lane: its build-train queue entries still pending (not yet claimed by a train) and running (claimed by a
    live train that has not finished). A lane whose turn only polls the train looks busy (panelwf665b57:C3)."""
    st = src.train_state()
    if st is None:
        return None
    queue, cur, claims = st
    live = [c for c in claims if isinstance(c, dict) and (c.get("done") or src.proc(c.get("pid")))]
    taken = {i for c in live for i in c.get("idx", [])}
    running = {i for c in live if not c.get("done") for i in c.get("idx", [])}
    t = now()
    lanes = {}
    for i in range(cur, len(queue)):
        e = queue[i] if isinstance(queue[i], dict) else {}
        lane = e.get("lane")
        if not lane or (i in taken and i not in running):
            continue
        r = lanes.setdefault(lane, {"pending": 0, "running": 0, "oldest_min": None})
        r["running" if i in running else "pending"] += 1
        try:
            age = round((t - datetime.datetime.fromisoformat(e["ts"])).total_seconds() / 60)
            r["oldest_min"] = age if r["oldest_min"] is None else max(r["oldest_min"], age)
        except (KeyError, TypeError, ValueError):
            pass
    return {"consumed": cur, "queued": len(queue), "lanes": lanes}


def git_facts(src, cwd):
    if not cwd:
        return {"available": False}
    remote = src.git(cwd, "config", "--get", "remote.origin.url")
    if remote is None:
        return {"available": False}
    branch = (src.git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    head = (src.git(cwd, "rev-parse", "--short", "HEAD") or "").strip()
    por = src.git(cwd, "status", "--porcelain") or ""
    dirty, untracked = [], 0
    for ln in por.splitlines():
        if ln.startswith("??"):
            untracked += 1
            continue
        path = ln[3:]
        if path.endswith(".log") or any(x in path for x in IGNORED_DIRTY):
            continue
        dirty.append(path)
    ab = (src.git(cwd, "rev-list", "--left-right", "--count", "@{u}...HEAD") or "").split()
    # Committed work collides too: lanes commit as they go, so a clean tree says nothing (panelwf964117:K1).
    branch_files = [f for f in (src.git(cwd, "diff", "--name-only", "origin/main...HEAD") or "").splitlines() if f]
    return {"available": True, "remote": remote.strip(), "branch": branch, "head": head,
            "dirty_count": len(dirty), "dirty": dirty[:10], "untracked_count": untracked,
            "branch_files_count": len(branch_files), "branch_files": branch_files[:200], "files": dirty + branch_files,
            "behind": int(ab[0]) if len(ab) == 2 else None, "ahead": int(ab[1]) if len(ab) == 2 else None}


def lane_tree(src, clone):
    """(tree, source, why): the tree a lane works in. Lanes work in /var/tmp worktrees of their clone while the pane's
    cwd, its process cwd and its transcript cwd all stay on the clone root, a stale main, so git facts from the root
    left `overlaps` always empty (panelwf7438f9:C4). The lane's tree is the one of the clone's worktrees (root
    included) its own tool calls named last; in a call naming both, the linked worktree wins (a `git -C <root>
    worktree add` names both). The build train's shared trees are not a lane's."""
    if not clone:
        return clone, "clone_root", "pane has no cwd"
    train = os.environ.get("NOSTROMO_BUILD_TRAIN_DIR", "/var/tmp/build-train").rstrip("/")
    root = clone.rstrip("/")
    trees = [ln[len("worktree "):].strip() for ln in (src.git(clone, "worktree", "list", "--porcelain") or "").splitlines()
             if ln.startswith("worktree ")]
    trees = [t for t in trees if t != train and not t.startswith(train + "/")]
    if not any(t != root for t in trees):
        return clone, "clone_root", "the clone has no linked worktrees"
    calls = src.tool_calls(clone)
    if not calls:
        return clone, "clone_root", "no tool calls in the lane's transcript to place it in a worktree"
    pats = {t: re.compile(re.escape(t) + r"(?![A-Za-z0-9._-])") for t in trees}
    for call in reversed(calls):
        named = [t for t in trees if t in call and pats[t].search(call)]
        linked = [t for t in named if t != root]
        if linked:
            # several linked trees in one call: the one named last in it
            return max(linked, key=lambda t: max(m.start() for m in pats[t].finditer(call))), "worktree", \
                "the worktree the lane's tool calls named last"
        if named:
            return clone, "clone_root", "the lane's tool calls named the clone root last"
    return clone, "clone_root", "the lane's recent tool calls name none of the clone's worktrees"


def lane_git_facts(src, clone):
    tree, source, why = lane_tree(src, clone)
    g = git_facts(src, tree) if tree != clone else {"available": False}
    if tree != clone and not g.get("available"):
        tree, source, why = clone, "clone_root", f"worktree {tree} unreadable; fell back to the clone root"
    if tree == clone:
        g = git_facts(src, clone)
    g.update({"tree": tree, "tree_source": source, "tree_why": why})
    return g


def decision_history(pane_ids):
    """pane_id -> {nudges_30m, last_categories, last_action, last_action_ts}."""
    out = {p: {"nudges_30m": 0, "last_categories": [], "last_action": None, "last_action_ts": None} for p in pane_ids}
    rd = reports_dir()
    t = now()
    files = [rd / f"orchestrator-{(t - datetime.timedelta(days=d)).strftime('%Y-%m-%d')}.jsonl" for d in (1, 0)]
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            pid = r.get("pane_id")
            if pid not in out:
                continue
            h = out[pid]
            if r.get("category"):
                h["last_categories"] = (h["last_categories"] + [r["category"]])[-3:]
            act = r.get("action")
            if act and act not in ("none", "escalate"):
                h["last_action"], h["last_action_ts"] = act, r.get("ts")
                try:
                    ts = datetime.datetime.fromisoformat(str(r.get("ts")))
                    if ts.tzinfo is None:
                        ts = ts.astimezone()
                    if act in ("send_input", "send_control", "send_message") and (t - ts).total_seconds() <= 1800:
                        h["nudges_30m"] += 1
                except ValueError:
                    pass
    return out


STATUS_RX = re.compile(r"\d+%\s*(?:used|left|context)|\bctx\b|\b5h\b|\bweekly\b", re.I)
TOKENS_RX = re.compile(r"[↓↑]\s*([\d.]+)\s*([km]?)\s*tokens", re.I)


def stable_text(text):
    """The screen with its self-ticking parts masked, so an unchanged screen hashes the same.
    A spinner line's elapsed time and token counter, and the status bar's percentages, change every
    second on a turn that is doing nothing; hashing them made a stuck lane look like progress."""
    out = []
    for ln in (text or "").splitlines():
        if SPINNER_RX.search(ln) or STATUS_RX.search(ln):
            ln = re.sub(r"\d+", "#", ln)   # a run of digits, so 2s -> 41s does not change the width
        out.append(ln.rstrip())
    return "\n".join(out)


def token_count(text):
    """The turn's token counter from the spinner line (e.g. `↓ 1.2k tokens`), or None."""
    last = None
    for ln in (text or "").splitlines()[-15:]:
        if SPINNER_RX.search(ln):
            m = TOKENS_RX.search(ln)
            if m:
                n = float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2).lower()]
                last = int(n)
    return last


def screen_tells(text):
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    tail = [ln for ln in lines if ln.strip()][-8:]
    prompt = None
    for ln in reversed(lines[-15:]):
        m = PROMPT_LINE_RX.match(ln)
        if m:
            prompt = m.group(1)
            break
    tail_text = "\n".join(lines[-15:])
    return {"spinner": bool(SPINNER_RX.search(tail_text)), "permission_prompt": bool(PERMISSION_RX.search(tail_text)),
            "context_full": bool(CONTEXT_FULL_RX.search(tail_text)),
            "prompt_empty": prompt is not None and prompt.strip() == "",
            "prompt_buffered": prompt.strip()[:120] if prompt and prompt.strip() else None,
            "tail": [ln[:160] for ln in tail]}


def suggest(p, scr, lock_role, same, tokens_same=0):
    """_suggest(), then the build train: a lane with train work pending or running whose turn shows no change is
    waiting on the build queue (`queued_on_lock`), and a moving one is only `medium` (it may just be polling)."""
    cat, conf, why = _suggest(p, scr, lock_role, same, tokens_same)
    tr = p.get("train") or {}
    if cat != "busy_progressing" or not (tr.get("pending") or tr.get("running")) or \
            (lock_role and lock_role["role"] == "holder"):
        return cat, conf, why
    q = f"nodee train: {tr.get('pending', 0)} pending, {tr.get('running', 0)} running, oldest {tr.get('oldest_min')}m"
    if same >= 2:
        return "queued_on_lock", "medium", f"{q}; turn unchanged {same} samples — waiting on the build queue"
    return cat, "medium" if conf == "high" else conf, f"{why}; {q} — read whether it is only polling the train"


def _suggest(p, scr, lock_role, same, tokens_same=0):
    """(category, confidence, why) — a starting point for the model, from the facts above.
    Confidence is `high` only when the facts leave little doubt; anything unchanged for two samples
    or more is at most `medium`, so the tick reads that lane's screen before trusting the label."""
    if p.get("skip_reason"):
        return None, None, f"skipped: {p['skip_reason']}"
    idle = p.get("idle_for_secs") or 0
    holder = bool(lock_role and lock_role["role"] == "holder")
    if p.get("headless"):
        hs = p.get("headless_state")
        if lock_role and lock_role["role"] == "waiter":
            if hs == "working":
                return "queued_on_lock", "high", f"turn open, waiting on the cargo lock {lock_role['age_min']} min"
            return "idle_prompt", "medium", "turn ended; only a detached flock waiter remains — give it off-lock work"
        if hs == "idle":
            return "idle_prompt", "medium", "last turn completed (confirm it is not `done`)"
        if hs == "error":
            return "error", "high", "last turn ended is_error (check the 5 h cap first)"
        if hs == "working":
            if holder:
                return "busy_progressing", "high", f"turn in flight, holds the cargo lock {lock_role['age_min']} min"
            if idle >= 360:
                return "busy_stuck", "medium", f"turn open but no activity for {idle // 60} min"
            if same >= 4:
                return "busy_stuck", "medium", f"turn open, transcript unchanged for {same} samples (a stalled Workflow looks like this)"
            if same >= 2:
                return "busy_progressing", "low", f"turn open, transcript unchanged for {same} samples — read it"
            return "busy_progressing", "high", "turn in flight, transcript moving"
        return "busy_progressing", "low", f"headless_state={hs} (warming up)"
    if scr["permission_prompt"]:
        return "permission_prompt", "high", "permission prompt on screen"
    if scr["context_full"]:
        return "error", "medium", "context-full warning on screen (submit /compact)"
    if scr["spinner"]:
        if holder:
            return "busy_progressing", "medium", f"spinner, holds the cargo lock {lock_role['age_min']} min (building)"
        # A pty turn blocked in build-lock.sh shows a spinner too; it read busy_progressing, then busy_stuck
        # (panelwf4941ca:C7, panelwf776bdc:C0).
        if lock_role and lock_role["role"] == "waiter":
            return "queued_on_lock", "medium", f"spinner, waiting on the cargo lock {lock_role['age_min']} min"
        if same >= 2:
            frozen = f", token count frozen {tokens_same} samples" if tokens_same >= 2 else ""
            return "busy_stuck", "medium", f"spinner on unchanged content for {same} samples{frozen}"
        if tokens_same >= 2:
            return "busy_progressing", "low", f"content changed but the token count is frozen for {tokens_same} samples — read it"
        return "busy_progressing", "high", "spinner, content changed"
    if scr["prompt_buffered"]:
        return "unclear", "low", f"text buffered in the input box: {scr['prompt_buffered'][:60]!r} (never bare-Enter)"
    if scr["prompt_empty"]:
        if idle > 900 and same >= 3:
            return "drifting", "low", f"idle {idle // 60} min on an unchanged screen"
        return "idle_prompt", "medium", "empty prompt, no spinner"
    return "unclear", "low", "no recognised tell in the last 15 lines"


def update_screen_state(results, write, min_sample_s, tokens=None):
    """results: pane_id -> stable-screen hash. Counts identical samples (and, separately, samples with an
    unchanged spinner token count) at most once per `min_sample_s`."""
    tokens = tokens or {}
    path = reports_dir() / "snapshot-state.json"
    try:
        st = json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        st = {}
    t = now()
    for pid, h in list(results.items()):
        prev = st.get(pid) or {}
        tok = tokens.get(pid)
        last = prev.get("last_sample_at")
        try:
            age = (t - datetime.datetime.fromisoformat(last)).total_seconds() if last else None
        except ValueError:
            age = None
        if age is not None and age < min_sample_s:
            same = prev.get("consecutive_same", 1) if prev.get("hash") == h else 1
            tsame = prev.get("tokens_same", 0) if (tok is not None and prev.get("tokens") == tok) else 0
            results[pid] = {"hash": h, "consecutive_same": same, "tokens_same": tsame, "sampled": False}
            continue
        same = (prev.get("consecutive_same", 1) + 1) if prev.get("hash") == h else 1
        tsame = (prev.get("tokens_same", 1) + 1) if (tok is not None and prev.get("tokens") == tok) else (1 if tok is not None else 0)
        st[pid] = {"hash": h, "consecutive_same": same, "tokens": tok, "tokens_same": tsame, "last_sample_at": t.isoformat()}
        results[pid] = {"hash": h, "consecutive_same": same, "tokens_same": tsame, "sampled": True}
    if write:
        st = {k: v for k, v in st.items() if k in results}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st))
            tmp.replace(path)
        except OSError:
            pass
    return results


def build(src, write=True, min_sample_s=600):
    t = now()
    doc = {"ts": t.isoformat(), "broker": {"url": src.url, "ok": True, "error": None}, "panes": [], "slots": []}
    try:
        panes = src.panes()
    except Exception as exc:  # noqa: BLE001
        panes, doc["broker"] = [], {"url": src.url, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        doc["slots"] = src.slots()
    except Exception as exc:  # noqa: BLE001
        doc["slots_error"] = f"{type(exc).__name__}: {exc}"[:200]
    panes = [p for p in panes if p.get("role", "worker") == "worker"]
    doc["plan"] = plan_facts(write)
    # Mirrored at the top level: the row writer read `snap.get("master_plan_sha")` there and stamped null on every
    # row for a day (7 Oct) while the nested value was set (tick-snapshot-master-plan-sha-null).
    doc["master_plan_sha"], doc["master_plan_sha_tool"] = doc["plan"]["master_plan_sha"], doc["plan"]["master_plan_sha_tool"]
    doc["lock"] = lock_facts(src, panes)
    try:
        doc["train"] = train_facts(src, panes)
    except Exception as exc:  # noqa: BLE001
        doc["train"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    hist = decision_history([p.get("pane_id") for p in panes])

    def per_pane(p):
        skip = next((g for g, bad in (("not ready", not p.get("ready", True)), ("paused", p.get("paused")),
                                      ("user_active", p.get("user_active")), ("console_active", p.get("console_active")),
                                      ("disconnected", p.get("connected") is False)) if bad), None)
        try:
            text = src.screen(p["pane_id"]) if p.get("connected", True) else ""
            err = None
        except Exception as exc:  # noqa: BLE001
            text, err = "", f"{type(exc).__name__}: {exc}"[:120]
        return p, skip, text, err, lane_git_facts(src, p.get("cwd"))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(panes)))) as pool:
        gathered = list(pool.map(per_pane, panes)) if panes else []
    hashes = {p["pane_id"]: hashlib.sha256(stable_text(text).encode()).hexdigest()[:16]
              for p, _, text, _, _ in gathered if text}
    tokens = {p["pane_id"]: token_count(text) for p, _, text, _, _ in gathered if text}
    tracked = update_screen_state(dict(hashes), write, min_sample_s, tokens)
    lock_by_cwd = {}
    if doc["lock"]["holder"] and doc["lock"]["holder"]["owner_cwd"]:
        lock_by_cwd[doc["lock"]["holder"]["owner_cwd"]] = {"role": "holder", "age_min": doc["lock"]["holder"]["age_min"]}
    for sl in doc["lock"]["slots"]:
        h = sl["holder"]
        if h and h["owner_cwd"] and h["owner_cwd"] not in lock_by_cwd:
            lock_by_cwd[h["owner_cwd"]] = {"role": "holder", "age_min": h["age_min"], "slot": sl["slot"]}
    for w in doc["lock"]["waiters"] + [w for sl in doc["lock"]["slots"] for w in sl["waiters"]]:
        if w["owner_cwd"] and w["owner_cwd"] not in lock_by_cwd:
            lock_by_cwd[w["owner_cwd"]] = {"role": "waiter", "age_min": w["age_min"]}
    train_lanes = (doc.get("train") or {}).get("lanes") or {}
    touched = {}
    for p, skip, text, err, git in gathered:
        scr = screen_tells(text)
        tr = tracked.get(p["pane_id"], {})
        lock_role = lock_by_cwd.get(p.get("cwd"))
        files = git.pop("files", [])
        if git.get("available"):
            for f in set(files):
                touched.setdefault((git["remote"], f), []).append(p.get("label"))
        rec = {k: p.get(k) for k in ("pane_id", "label", "cwd", "headless", "headless_state", "model", "topic",
                                     "idle_for_secs", "ready", "paused", "user_active", "console_active", "connected")}
        rec.update({"skip_reason": skip, "screen": {"read": bool(text), "hash": hashes.get(p["pane_id"]),
                                                    "consecutive_same": tr.get("consecutive_same", 1),
                                                    "tokens": tokens.get(p["pane_id"]),
                                                    "tokens_same": tr.get("tokens_same", 0),
                                                    "sampled": tr.get("sampled"), "error": err, **scr},
                    "git": git, "lock": lock_role, "train": train_lanes.get(p.get("label")),
                    "history": hist.get(p.get("pane_id"), {})})
        cat, conf, why = suggest(rec, scr, lock_role, tr.get("consecutive_same", 1), tr.get("tokens_same", 0))
        rec["suggested"] = {"category": cat, "confidence": conf, "why": why}
        doc["panes"].append(rec)
    doc["panes"].sort(key=lambda r: str(r.get("label")))
    # Files two or more lanes on one remote have changed, dirty OR committed on their branch (tick Step 6).
    doc["overlaps"] = sorted(({"file": f, "lanes": sorted(map(str, ls))} for (_, f), ls in touched.items() if len(ls) > 1),
                             key=lambda o: o["file"])
    if write:
        try:
            out = reports_dir() / "tick-snapshot.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False))
            tmp.replace(out)
        except OSError:
            pass
    return doc


def lane_name(doc, cwd):
    if cwd == "xo":
        return "XO"
    for p in doc["panes"]:
        if p.get("cwd") == cwd:
            return p.get("label") or cwd
    return cwd or "?"


def render(doc) -> str:
    pl, lk = doc["plan"], doc["lock"]
    lines = [f"SNAPSHOT {doc['ts']} broker={'ok' if doc['broker']['ok'] else 'DOWN (' + str(doc['broker']['error']) + ')'} "
             f"panes={len(doc['panes'])} slots={len(doc['slots']) if isinstance(doc['slots'], list) else '?'} "
             f"plan={pl['state'] or 'NONE'} freeze={'ON' if pl['frozen'] else 'OFF'} "
             f"master_plan_sha={pl['master_plan_sha']} ({pl['master_plan_sha_tool']})"]
    if lk["inode"] is None:
        lines.append("lock: no cargo lock file")
    else:
        h = lk["holder"]
        lines.append("lock: " + (f"holder {lane_name(doc, h['owner_cwd'])} {h['age_min']}m" if h else "free")
                     + (" · waiters " + ", ".join(f"{lane_name(doc, w['owner_cwd'])} {w['age_min']}m" for w in lk["waiters"])
                        if lk["waiters"] else ""))
    for sl in lk.get("slots") or []:
        h = sl["holder"]
        if h or sl["waiters"]:
            lines.append(f"lock {sl['slot']}: " + (f"holder {lane_name(doc, h['owner_cwd'])} {h['age_min']}m" if h else "free")
                         + (" · waiters " + ", ".join(f"{lane_name(doc, w['owner_cwd'])} {w['age_min']}m"
                                                       for w in sl["waiters"]) if sl["waiters"] else ""))
    tr = doc.get("train") or {}
    if tr.get("lanes"):
        lines.append("train: " + ", ".join(f"{k} {v['pending']} pending/{v['running']} running (oldest {v['oldest_min']}m)"
                                           for k, v in sorted(tr["lanes"].items())))
    if doc.get("overlaps"):
        lines.append(f"overlaps ({len(doc['overlaps'])} files changed by 2+ lanes): "
                     + "; ".join(f"{o['file']} [{', '.join(o['lanes'])}]" for o in doc["overlaps"][:12]))
    for p in doc["panes"]:
        g, s, sg = p["git"], p["screen"], p["suggested"]
        state = (p.get("headless_state") or "?") if p.get("headless") else ("spinner" if s["spinner"] else "pty")
        gtxt = (f"{g['branch']}@{g['head']} dirty={g['dirty_count']} branch_files={g['branch_files_count']} "
                f"untracked={g['untracked_count']}"
                + (f" ahead={g['ahead']}" if g.get("ahead") else "")
                + (f" wt={g['tree']}" if g.get("tree_source") == "worktree" else "")) if g.get("available") else "git n/a"
        lines.append(f"  {str(p['label'])[:14]:14s} {state:9s} idle {int(p.get('idle_for_secs') or 0) // 60:>3}m "
                     f"same={s['consecutive_same']} {gtxt} nudges30={p['history'].get('nudges_30m', 0)} "
                     f"→ {sg['category'] or 'SKIP'}{'/' + sg['confidence'] if sg['confidence'] else ''}: {sg['why']}"
                     f"  [id {p.get('pane_id')}]")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-state-write", action="store_true")
    ap.add_argument("--min-sample-s", type=int, default=600)
    ap.add_argument("--from-json", help="fixture file (tests)")
    a = ap.parse_args()
    src = Fixture(a.from_json) if a.from_json else Live()
    doc = build(src, write=not a.no_state_write, min_sample_s=a.min_sample_s)
    print(json.dumps(doc, ensure_ascii=False) if a.json else render(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
