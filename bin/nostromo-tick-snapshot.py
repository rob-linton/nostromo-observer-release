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
  remote_run    a live `build_train.py remote-run` the lane owns: queued / running / ended from the last marker in
                its stderr log (fd 2, else fd 1), the VM, the VM lock's holder, its age and the log path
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
REMOTE_LOG_HEAD = 8_192
REMOTE_LOG_TAIL = 262_144
# build_train.py remote-run's log markers (stderr): requesting <vm> / QUEUE HOLDER = waiting for the VM lock, HELD /
# START = holds the VM and builds, END rc= / -EXIT= = done. The LAST one in the log is the run's state.
REMOTE_MARK_RX = re.compile(r"^(?:REMOTE-RUN requesting (?P<vm>\S+)|(?P<queue>QUEUE HOLDER )|(?P<held>HELD)\s*$"
                            r"|REMOTE-RUN START\b(?P<start>.*)|REMOTE-RUN END\b(?P<end>.*)|REMOTE-RUN-EXIT=(?P<exit>-?\d+))")
REMOTE_STATE = {"vm": "queued", "queue": "queued", "held": "running", "start": "running", "end": "ended", "exit": "ended"}
# samplecluster's tools/build-train/remote-cargo (remote_cargo.py, stderr; panelwf850c81:M0): `another job of lane L is running;
# waiting for it` (the lane's own earlier job), offcard_build's `[builder] <utc> <lane> WAIT|START|SHARED|CLAIMED ...`
# (the builder held, starting or claimed; the sync follows), `synced N files` (then the builder-side lane lock,
# eviction, a slot), `all slots busy; waiting` = queued; `lane L slot S of N` = building; `exit N = <meaning>` = done.
# Each branch is one outer group, so `lastgroup` names it.
RC_MARK_RX = re.compile(r"^(?:(?P<rcwait>remote-cargo: another job of lane \S+ is running; waiting for it)"
                        r"|(?P<rcbuilder>\[builder\] \S+ \S+ (?:WAIT|START|SHARED|CLAIMED) .*)"
                        r"|(?P<rcsynced>remote-cargo: synced .*)"
                        r"|(?P<rcslots>remote-cargo: all slots busy; waiting)"
                        r"|(?P<rcslot>remote-cargo: lane \S+ slot (?P<slot>\d+) of (?P<slots>\d+)\b.*)"
                        r"|(?P<rcexit>remote-cargo: exit (?P<code>-?\d+) = .*))")
RC_STATE = {"rcwait": "queued", "rcbuilder": "queued", "rcsynced": "queued", "rcslots": "queued", "rcslot": "running",
            "rcexit": "ended"}
RC_WAIT = {"rcwait": "the lane's earlier remote-cargo job", "rcbuilder": "the x86 builder (held, starting or syncing)",
           "rcsynced": "a builder slot (lane lock, eviction, slot)", "rcslots": "a builder slot (all busy)"}
REMOTE_LOG_FRESH_S = 1200
# A lane's /var/tmp tree named `<prefix>-<label>` (samplecluster: /var/tmp/samplecluster-<lane>/<worktree>) belongs to the pane with that
# label, even when no ancestor of the process sits in the pane's cwd (panelwf8032ab:M5: owner_cwd null for samplecluster's
# `cargo xtask ci` in /var/tmp/samplecluster-samplecluster/wt-s1).
LANE_TREE_RX = re.compile(r"^/var/tmp/[A-Za-z0-9]+-(?P<lane>[A-Za-z0-9._-]+)(?:/|$)")
TRAIN_STALL_MIN = 15   # registrations no train has picked up for this long, with no runner, are a stalled train


def now():
    return datetime.datetime.now().astimezone().replace(microsecond=0)


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def train_dir():
    """The build train's spool: $NOSTROMO_BUILD_TRAIN_DIR, else floor-config.json `build_train_dir`, else sampleproject's
    /var/tmp/build-train. The default alone read a train idle since 14 Oct while samplecluster's ran (panelwfc02e74:K2).
    The value `none` (either source, any case) is None: this ship has no local train to read, so the train block is
    off (tick-snapshot-train-legacy-queue: a retired spool read "STALLED 751m, 218 unbuilt claims" every tick)."""
    val = os.environ.get("NOSTROMO_BUILD_TRAIN_DIR")
    if not val:
        try:
            cfg = json.loads((reports_dir() / "floor-config.json").read_text())
            if isinstance(cfg, dict) and isinstance(cfg.get("build_train_dir"), str):
                val = cfg["build_train_dir"].strip()
        except (OSError, ValueError):
            pass
    if val and val.strip().lower() == "none":
        return None
    return pathlib.Path(val) if val else pathlib.Path("/var/tmp/build-train")


def merge_queue_dir():
    """The merge queue's live dir (state.json, events.jsonl), or None: $NOSTROMO_MERGE_QUEUE_DIR, else floor-config.json
    `merge_queue_dir`. When it is set and holds a state.json, the train facts come from the queue, not train_dir():
    samplecluster retired its two-slot train for a merge queue on 16-18 Nov and the snapshot read the dead train for days
    (every lane STALLED, no runner for 8000+ min) while arm64 reds on main went unseen (tick-snapshot-train-retired)."""
    env = os.environ.get("NOSTROMO_MERGE_QUEUE_DIR")
    if env:
        return pathlib.Path(env)
    try:
        cfg = json.loads((reports_dir() / "floor-config.json").read_text())
        if isinstance(cfg, dict) and isinstance(cfg.get("merge_queue_dir"), str) and cfg["merge_queue_dir"].strip():
            return pathlib.Path(cfg["merge_queue_dir"].strip())
    except (OSError, ValueError):
        pass
    return None


V3_RECENT_S = 6 * 3600     # v3 train: ended rows this recent still date a lane's newest start and newest result


def v3_rows(db):
    """The v3 train (~/train-v3) keeps its rows in sqlite (state.db, table `rows`), not in a spool: every queued or
    running row, and the rows that ended in the last V3_RECENT_S, as [tag, state, queued_at, started_at, ended_at]
    (epoch seconds). Opened read-only; an unreadable db raises and build() reports `train: error`."""
    import sqlite3
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        return [list(r) for r in con.execute(
            "SELECT tag, state, queued_at, started_at, ended_at FROM rows WHERE state IN ('queued', 'running') "
            "OR COALESCE(ended_at, started_at, queued_at) >= ?",
            (int(datetime.datetime.now().timestamp()) - V3_RECENT_S,))]
    finally:
        con.close()


def v3_facts(st, panes):
    """train_facts() for the v3 train (format "v3"). A row's tag starts with its lane (`l4mr17808-...` is lane 4,
    `l12t...` lane 12); the lane's pane is floor-config.json `train_lane_labels` {"4": "<pane label>"}, else the pane
    whose label ends `l<N>` (remote-l12), else the key stays `L<N>`. Per lane: pending (queued rows), running,
    oldest_min (its oldest live row), newest_start_min (since its newest row started) and last_end_min (since its
    newest row ended), so a "waiting on its rows" grade can be checked (tick-has-no-train-facts)."""
    try:
        names = json.loads((reports_dir() / "floor-config.json").read_text()).get("train_lane_labels")
    except (OSError, ValueError, AttributeError):
        names = None
    names = names if isinstance(names, dict) else {}
    labels = [str(p.get("label") or "") for p in panes]
    t, lanes = datetime.datetime.now().timestamp(), {}
    for tag, state, queued, started, ended in st["v3"]:
        m = re.match(r"l(\d+)", str(tag or ""))
        if not m:
            continue        # cover and gated rows carry no lane
        n = m.group(1)
        key = names.get(n) or next((lb for lb in labels if re.search(rf"(?:^|[-_])l{n}$", lb)), f"L{n}")
        r = lanes.setdefault(key, {"format": "v3", "pending": 0, "running": 0, "oldest_min": None,
                                   "newest_start_min": None, "last_end_min": None})
        if state in ("queued", "running"):
            r["pending" if state == "queued" else "running"] += 1
            age = round((t - (started or queued or t)) / 60)
            r["oldest_min"] = age if r["oldest_min"] is None else max(r["oldest_min"], age)
        for k, v in (("newest_start_min", started), ("last_end_min", ended)):
            if v:
                age = round((t - v) / 60)
                r[k] = age if r[k] is None else min(r[k], age)
    return {"dir": st["dir"], "format": "v3", "lanes": lanes}


MQ_EVENTS_TAIL = 4 << 20   # bytes of events.jsonl read (the live file is ~10 MB; a tick needs the last few hours)
MQ_EVENT_KINDS = ("landed", "pipe_evicted", "arm_leg_start", "arm_leg_end", "arm_red", "arm_green")
MQ_EVICT_WINDOW_MIN = 240  # evictions this recent are shown on their lane
MQ_ARM_RED_WINDOW_MIN = 1440  # an arm_red event this recent is kept in the facts (culprit, why) even after a later result
MQ_QUIET_MIN = 30          # no events.jsonl write for this long: the queue (which polls GitHub every few min) is stale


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

    def pids(self):
        try:
            return [int(n) for n in os.listdir("/proc") if n.isdigit()]
        except OSError:
            return []

    def cmdline(self, pid):
        try:
            return [a for a in pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0") if a]
        except OSError:
            return []

    def fd_file(self, pid, fd):
        """The regular file open on fd `fd` of `pid`, or None (a pipe, a tty, a deleted file, no access)."""
        try:
            t = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            return None
        return t if t.startswith("/") and os.path.isfile(t) else None

    def fd_holders(self, path):
        """Pids with a file descriptor open on `path`: who still holds a flock whose /proc/locks pid has exited (an
        orphan child, e.g. a `sleep`, inherits the open file description; cargo-lock-orphan-holder)."""
        out = []
        for pid in self.pids():
            try:
                fds = os.listdir(f"/proc/{pid}/fd")
            except OSError:
                continue
            for fd in fds:
                try:
                    if os.readlink(f"/proc/{pid}/fd/{fd}") == path:
                        out.append(pid)
                        break
                except OSError:
                    continue
        return out

    def read_log(self, path):
        """(head, tail, seconds since last write) of a log: the first REMOTE_LOG_HEAD bytes and the last
        REMOTE_LOG_TAIL bytes (whole lines only), or None."""
        try:
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())
                head = fh.read(REMOTE_LOG_HEAD).decode(errors="replace")
                fh.seek(max(0, st.st_size - REMOTE_LOG_TAIL))
                tail = fh.read().decode(errors="replace")
        except OSError:
            return None
        if st.st_size > REMOTE_LOG_TAIL:
            tail = tail.split("\n", 1)[1] if "\n" in tail else ""
        return head, tail, max(0, round(datetime.datetime.now().timestamp() - st.st_mtime))

    def train_state(self):
        """The build train's spool dir, or None: {dir, queue, consumed, claims, results, waiting}. sampleproject's train
        records claims.json (`claims`, a list); samplecluster's has none (`claims` None) and records each run in
        results/train-<utc>.json (`results`: train_id, verdict, members[{pr, sha, lane}], age_min) and the members
        held off GitHub checks in waiting.jsonl (`waiting`)."""
        d = train_dir()
        if d is None:
            return None
        if (d / "state.db").is_file():
            return {"dir": str(d), "v3": v3_rows(d / "state.db")}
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
        claims = None
        if (d / "claims.json").exists():
            try:
                claims = json.loads((d / "claims.json").read_text())
            except (OSError, ValueError):
                claims = []
            claims = claims if isinstance(claims, list) else []
        results, waiting, t = [], [], datetime.datetime.now().timestamp()
        if claims is None:
            for f in (d / "results").glob("train-*.json"):
                if f.name.endswith(".merge.json"):
                    continue
                try:
                    r = json.loads(f.read_text())
                    r["age_min"] = round((t - f.stat().st_mtime) / 60)
                except (OSError, ValueError):
                    continue
                if isinstance(r, dict):
                    results.append(r)
            try:
                waiting = [json.loads(ln) for ln in (d / "waiting.jsonl").read_text().splitlines() if ln.strip()]
            except (OSError, ValueError):
                waiting = []
        return {"dir": str(d), "queue": queue, "consumed": cur, "claims": claims, "results": results, "waiting": waiting}

    def train_members(self, d):
        """members.txt (`pr sha lane` lines): the union a live samplecluster `train.sh run` is building."""
        try:
            return (pathlib.Path(d) / "members.txt").read_text(errors="replace").splitlines()
        except OSError:
            return []

    def mq_state(self):
        """The merge queue, read-only, or None when merge_queue_dir() is unset or has no state.json: {dir, state (the
        parsed state.json), events (the MQ_EVENT_KINDS records in the last MQ_EVENTS_TAIL bytes of events.jsonl, oldest
        first), events_age_s (since events.jsonl was last written; None if absent)}. Fixtures use the same files."""
        d = merge_queue_dir()
        if d is None or not (d / "state.json").is_file():
            return None
        state = json.loads((d / "state.json").read_text(errors="replace"))
        events, age = [], None
        try:
            with open(d / "events.jsonl", "rb") as fh:
                st = os.fstat(fh.fileno())
                fh.seek(max(0, st.st_size - MQ_EVENTS_TAIL))
                lines = fh.read().decode(errors="replace").splitlines()[1 if st.st_size > MQ_EVENTS_TAIL else 0:]
            age = max(0, round(datetime.datetime.now().timestamp() - st.st_mtime))
        except OSError:
            lines = []
        for ln in lines:
            if not any(f'"{k}"' in ln for k in MQ_EVENT_KINDS):
                continue
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("event") in MQ_EVENT_KINDS:
                events.append(e)
        return {"dir": str(d), "state": state if isinstance(state, dict) else {}, "events": events, "events_age_s": age}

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

    def transcript_turn(self, cwd):
        """{ended, ts, age_s} from the newest transcript for `cwd`: `ended` True when its last user/assistant record is
        an assistant message with stop_reason end_turn (bookkeeping rows after it do not count), False mid-turn, None
        when unreadable. After a broker restart a headless pane reads `starting` until its next turn, idle or not
        (snapshot-starting-masks-idle-after-bounce)."""
        projects = os.environ.get("NOSTROMO_CLAUDE_PROJECTS") or os.path.expanduser("~/.nostromo-review-agent/projects")
        d = pathlib.Path(projects) / re.sub(r"[^A-Za-z0-9]", "-", cwd or "")
        try:
            newest = max(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
            age = max(0, round(datetime.datetime.now().timestamp() - newest.stat().st_mtime))
            with open(newest, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - REMOTE_LOG_TAIL))
                lines = fh.read().decode(errors="replace").splitlines()
        except (OSError, ValueError):
            return None
        for ln in reversed(lines):
            if '"assistant"' not in ln and '"user"' not in ln:
                continue
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("type") not in ("user", "assistant") or r.get("isSidechain"):
                continue
            stop = (r.get("message") or {}).get("stop_reason") if r.get("type") == "assistant" else None
            return {"ended": stop == "end_turn", "ts": r.get("timestamp"), "age_s": age}
        return {"ended": None, "ts": None, "age_s": age}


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
        if t and "v3" in t:
            return {"dir": t.get("dir", "/fixture/train"), "v3": t["v3"]}
        return {"dir": t.get("dir", "/fixture/train"), "queue": t.get("queue", []), "consumed": t.get("consumed", 0),
                "claims": t.get("claims"), "results": t.get("results", []), "waiting": t.get("waiting", [])} if t else None

    def train_members(self, d):
        return list((self.d.get("train") or {}).get("members") or [])

    def fd_holders(self, path):
        return list((self.d.get("fd_holders") or {}).get(path) or [])

    def proc(self, pid):
        return (self.d.get("procs") or {}).get(str(pid))

    def pids(self):
        return [int(k) for k in (self.d.get("procs") or {}) if str(k).isdigit()]

    def cmdline(self, pid):
        return list((self.proc(pid) or {}).get("cmdline") or [])

    def fd_file(self, pid, fd):
        t = ((self.proc(pid) or {}).get("fds") or {}).get(str(fd))
        return t if t in (self.d.get("files") or {}) else None

    def read_log(self, path):
        text = (self.d.get("files") or {}).get(path)
        return None if text is None else (text, text, (self.d.get("file_age_s") or {}).get(path, 0))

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


def pane_cwds(panes):
    return sorted({p.get("cwd") for p in panes if p.get("cwd")}, key=len, reverse=True)


def under(path, cwd):
    return path == cwd or path.startswith(cwd.rstrip("/") + "/")


def pane_lanes(panes):
    """label -> pane cwd, for LANE_TREE_RX."""
    return {str(p["label"]): p["cwd"] for p in panes if p.get("label") and p.get("cwd")}


def owner_of(src, pid, cwds, lanes=None):
    """The pane cwd (or "xo") a process belongs to: the first process at or above `pid` whose cwd is in one, or in a
    /var/tmp/<prefix>-<label>/ lane tree (LANE_TREE_RX) of a pane in `lanes`."""
    seen = 0
    while pid and seen < 40:
        pr = src.proc(pid)
        if not pr:
            return None
        c = pr.get("cwd") or ""
        if under(c, str(REPO)):
            return "xo"
        for pc in cwds:
            if under(c, pc):
                return pc
        m = LANE_TREE_RX.match(c)
        if m and lanes and m.group("lane") in lanes:
            return lanes[m.group("lane")]
        pid, seen = pr.get("ppid"), seen + 1
    return None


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
    cwds, lanes = pane_cwds(panes), pane_lanes(panes)

    def owner(pid):
        return owner_of(src, pid, cwds, lanes)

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
            tgt, lpath = out, path
        elif lino in slot_inos:
            tgt = slots[slot_inos[lino]]
            lpath = f"{path}.{tgt['slot']}"
        else:
            continue
        pid = int(m.group(3))
        pr = src.proc(pid)
        rec = {"pid": pid, "owner_cwd": owner(pid), "age_min": age_min(pr or {}),
               "cmd": " ".join((pr or {}).get("cmdline") or [])[:80] or None}
        if pr is None and not m.group(1):
            # The pid that took the lock has exited; whoever inherited its open file still holds it. Named, with its
            # lane, but never graded as that lane building (cargo-lock-orphan-holder: "holder ?" for 3 min).
            rec["orphan_fd_holders"] = [{"pid": h, "cmd": " ".join(src.cmdline(h))[:80] or None, "owner_cwd": owner(h)}
                                        for h in src.fd_holders(lpath)[:4]]
        if m.group(1):
            tgt["waiters"].append(rec)
        elif tgt["holder"] is None:
            tgt["holder"] = rec
    out["slots"] = [slots[k] for k in sorted(slots)]
    return out


def train_facts(src, panes):
    """Per lane: its build-train queue entries still pending (not yet claimed by a train) and running (claimed by a
    live train that has not finished). A lane whose turn only polls the train looks busy (panelwf665b57:C3). A
    configured merge queue (merge_queue_dir()) wins over the train dir: mq_facts()."""
    mq = src.mq_state()
    if mq is not None:
        return mq_facts(mq)
    st = src.train_state()
    if st is None:
        return None
    if "v3" in st:
        return v3_facts(st, panes)
    queue, cur, claims = st["queue"], st["consumed"], st["claims"]
    t = now()

    def age_of(e):
        try:
            return round((t - datetime.datetime.fromisoformat(e["ts"])).total_seconds() / 60)
        except (KeyError, TypeError, ValueError):
            return None

    lanes, unrun = {}, []

    def count(lane, kind, age):
        r = lanes.setdefault(lane, {"pending": 0, "running": 0, "oldest_min": None})
        r[kind] = r.get(kind, 0) + 1
        if age is not None and kind != "waiting":
            r["oldest_min"] = age if r["oldest_min"] is None else max(r["oldest_min"], age)

    if claims is not None:      # sampleproject: claims.json says which queue lines a train took
        live = [c for c in claims if isinstance(c, dict) and (c.get("done") or src.proc(c.get("pid")))]
        taken = {i for c in live for i in c.get("idx", [])}
        running = {i for c in live if not c.get("done") for i in c.get("idx", [])}
        runner = next(({"pid": c.get("pid"), "train_id": c.get("train_id"),
                        "age_min": round(((src.proc(c.get("pid")) or {}).get("age_s") or 0) / 60)}
                       for c in live if not c.get("done")), None)
        # The `build_train.py run --watch` slots: between trains claims.json is [] while they wait for the queue to
        # grow, which read "no runner" with both slots alive for 9 days (train-liveness-false-no-runner).
        watchers = [{"pid": p, "age_min": round(((src.proc(p) or {}).get("age_s") or 0) / 60),
                     "watch": "--watch" in src.cmdline(p)}
                    for p in sorted(src.pids()) if is_sampleproject_train(src.cmdline(p))]
        last = None
        for i in range(cur, len(queue)):
            e = queue[i] if isinstance(queue[i], dict) else {}
            lane = e.get("lane")
            if not lane or (i in taken and i not in running):
                continue
            count(lane, "running" if i in running else "pending", age_of(e))
            if i not in running:
                unrun.append(age_of(e))
    else:
        # samplecluster (tools/build-train/train.sh): a run builds the newest registration of each PR after the cursor (the
        # XO's TRAIN_ONLY runs leave the cursor alone), records each run in results/<id>.json and holds members failing
        # GitHub checks in waiting.jsonl. A registration is pending until a run has built that PR head; while a
        # `train.sh run` lives, members.txt is the union it is building.
        newest = {}
        for e in queue[cur:]:
            if isinstance(e, dict) and e.get("pr") is not None:
                newest[e["pr"]] = e
        built = {(m.get("pr"), m.get("sha")) for r in st["results"] for m in r.get("members") or [] if isinstance(m, dict)}
        waiting = {(w.get("pr"), w.get("sha")) for w in st["waiting"] if isinstance(w, dict)}
        rp = next((p for p in src.pids() if is_train_run(src.cmdline(p))), None)
        runner, members = None, set()
        if rp is not None:
            pr_ = src.proc(rp) or {}
            log = src.fd_file(rp, 1) or src.fd_file(rp, 2)
            runner = {"pid": rp, "age_min": round((pr_.get("age_s") or 0) / 60, 1),
                      "train_id": pathlib.Path(log).stem if log else None}
            members = {int(w[0]) for w in (ln.split() for ln in src.train_members(st["dir"])) if w and w[0].isdigit()}
        done = sorted(st["results"], key=lambda r: r.get("age_min") if r.get("age_min") is not None else 1e9)
        last = ({"train_id": done[0].get("train_id"), "verdict": done[0].get("verdict"), "ended_min": done[0].get("age_min")}
                if done else None)
        for pr, e in newest.items():
            lane, key = e.get("lane"), (pr, e.get("sha"))
            if not lane:
                continue
            if runner and pr in members:
                count(lane, "running", age_of(e))
            elif key in waiting:
                count(lane, "waiting", None)
            elif key not in built:
                count(lane, "pending", age_of(e))
                unrun.append(age_of(e))
    out = {"dir": st["dir"], "format": "claims" if claims is not None else "results", "consumed": cur,
           "queued": len(queue), "lanes": lanes, "runner": runner}
    if claims is None:
        out["last_train"] = last
    else:
        out["watchers"] = watchers
    # Liveness (tick-prelude-train-liveness: 6 lines sat 3 h with no runner while every lane looked busy): lines no run
    # has built and no runner is building, and for how long. For samplecluster only lines registered after the last run STARTED
    # count (an older unbuilt line was that run's to skip: merged, stale, or left out by TRAIN_ONLY), dated from the
    # later of the oldest such line and the last run's end.
    ages = [a for a in unrun if a is not None]
    if claims is None and last:
        try:
            began = (t - datetime.datetime.strptime(str(last["train_id"])[len("train-"):], "%Y%m%dT%H%M%SZ")
                     .replace(tzinfo=datetime.timezone.utc)).total_seconds() / 60
            ages = [a for a in ages if a < began]
        except (TypeError, ValueError):
            pass
    idle = None
    if ages and runner is None:
        idle = max(ages)
        if claims is None and last and last.get("ended_min") is not None:
            idle = min(idle, last["ended_min"])
    out["liveness"] = {"unbuilt": len(unrun), "unbuilt_oldest_min": max((a for a in unrun if a is not None), default=None),
                       "new_unbuilt": len(ages), "no_runner_min": idle,
                       "stalled": idle is not None and idle >= TRAIN_STALL_MIN}
    return out


def mq_facts(mq):
    """The merge queue's facts in train_facts()'s shape (format "mq"): per lane (state.json meta[key].lane, the pane
    label) its pipeline entries `running` (in a pipeline unit: gating, or green and waiting to land) or `pending`, with
    `oldest_min` from registered_at, so train_suggest() reads them as it read train lines; plus `evicted` (pipe_evicted
    in the last MQ_EVICT_WINDOW_MIN min). Queue-wide: mode, saved_at age, main, the last landing, the arm64 sentinel
    (arm_leg_end red on main is the only place an arm red shows: check-arm-legs-each-tick) and liveness (`quiet_min`
    since events.jsonl was written; `stalled` at MQ_QUIET_MIN)."""
    st, t = mq["state"], now()

    def age(stamp):
        try:
            return round((t - datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).total_seconds() / 60)
        except (TypeError, ValueError):
            return None

    pipe = st.get("pipeline") if isinstance(st.get("pipeline"), dict) else {}
    meta = st.get("meta") if isinstance(st.get("meta"), dict) else {}
    entries = pipe.get("entries") if isinstance(pipe.get("entries"), dict) else {}
    backlog = [b if isinstance(b, str) else (b or {}).get("key") for b in pipe.get("backlog") or []]
    in_unit = {m: u.get("state") for u in pipe.get("units") or [] if isinstance(u, dict) for m in u.get("members") or []}

    def lane_of(key):
        m = meta.get(key) if isinstance(meta.get(key), dict) else {}
        return m.get("lane") or (entries.get(key) or {}).get("lane")

    lanes = {}

    def row(lane):
        return lanes.setdefault(lane, {"pending": 0, "running": 0, "oldest_min": None})

    pending_ages = []
    for key in list(entries) + [b for b in backlog if b and b not in entries]:
        lane, a = lane_of(key), age((meta.get(key) or {}).get("registered_at"))
        kind = "running" if key in in_unit else "pending"
        if kind == "pending":
            pending_ages.append(a)
        if not lane:
            continue
        r = row(lane)
        r[kind] += 1
        if a is not None:
            r["oldest_min"] = a if r["oldest_min"] is None else max(r["oldest_min"], a)
    ev = mq["events"]
    landed = [e for e in ev if e.get("event") == "landed"]
    last_landed = ({"pr": landed[-1].get("pr"), "commit": str(landed[-1].get("commit") or "")[:12],
                    "age_min": age(landed[-1].get("at"))} if landed else None)
    evicted = []
    for e in ev:
        if e.get("event") != "pipe_evicted" or (age(e.get("at")) or 0) > MQ_EVICT_WINDOW_MIN:
            continue
        key = str(e.get("key") or "")
        pr = int(key.split("@")[0]) if key.split("@")[0].isdigit() else None
        rec = {"pr": pr, "key": key, "lane": lane_of(key), "reason": str(e.get("detail") or "")[:160],
               "age_min": age(e.get("at"))}
        evicted.append(rec)
        if rec["lane"]:
            row(rec["lane"]).setdefault("evicted", []).append({k: rec[k] for k in ("pr", "reason", "age_min")})
    # The arm64 sentinel, newest event wins: a top leg's end (green/red/nodata), arm_red, or arm_green (main-arm-green
    # moved). A leg started after the last end is still running.
    arm_st = st.get("arm") if isinstance(st.get("arm"), dict) else {}
    main = str(st.get("main") or "")
    status, last_start, last_red = None, None, None
    for e in ev:
        k = e.get("event")
        if k == "arm_leg_end" and str(e.get("tag") or "top").startswith("top"):
            status = {"verdict": e.get("verdict"), "revision": str(e.get("revision") or "")[:12], "tag": e.get("tag"),
                      "age_min": age(e.get("at")), "log": e.get("log")}
        elif k == "arm_red":
            status = last_red = {"verdict": "red", "revision": str(e.get("commit") or "")[:12], "tag": "arm_red",
                                 "age_min": age(e.get("at")), "why": str(e.get("why") or "")[:160],
                                 "possible_flake": e.get("possible_flake")}
        elif k == "arm_green":
            status = {"verdict": "green", "revision": str(e.get("commit") or "")[:12], "tag": "arm_green",
                      "age_min": age(e.get("at"))}
        elif k == "arm_leg_start" and str(e.get("tag") or "top").startswith("top"):
            last_start = e
    ends = [e for e in ev if e.get("event") == "arm_leg_end"]
    running = ({"revision": str(last_start.get("revision") or "")[:12], "age_min": age(last_start.get("at"))}
               if last_start and (not ends or str(last_start.get("at")) > str(ends[-1].get("at"))) else None)
    done = arm_st.get("done") if isinstance(arm_st.get("done"), dict) else {}
    if last_red and (last_red["age_min"] is None or last_red["age_min"] > MQ_ARM_RED_WINDOW_MIN):
        last_red = None
    arm = {"main_verdict": done.get(main), "last": status, "leg_running": running, "last_red_event": last_red,
           "blocked_on": str(arm_st.get("blocked_on") or "")[:12] or None, "green": str(arm_st.get("green") or "")[:12] or None,
           "red": done.get(main) == "red" or bool(status and status.get("verdict") == "red")}
    quiet = None if mq.get("events_age_s") is None else round(mq["events_age_s"] / 60)
    pa = [a for a in pending_ages if a is not None]
    return {"dir": mq["dir"], "format": "mq", "mode": st.get("mode"), "saved_min": age(st.get("saved_at")),
            "main": main[:12] or None, "queued": len(entries) + len([b for b in backlog if b and b not in entries]),
            "lanes": lanes, "runner": None, "last_landed": last_landed, "evicted": evicted, "arm": arm,
            "land_wait": bool(st.get("land_wait_since")), "blocked": len(st.get("blocked") or {}),
            "liveness": {"unbuilt": len(pending_ages), "unbuilt_oldest_min": max(pa, default=None), "quiet_min": quiet,
                         "no_runner_min": None,
                         "stalled": quiet is None or quiet >= MQ_QUIET_MIN}}


def is_sampleproject_train(argv):
    """argv runs sampleproject's `build_train.py run` (a train slot, `--watch` or one-shot), directly or under a
    python/timeout/env wrapper. A shell whose -c text merely names the script is one argument, so it does not count."""
    for i, a in enumerate(argv):
        if os.path.basename(a) == "build_train.py":
            return argv[i + 1:i + 2] == ["run"]
    return False


def is_train_run(argv):
    """argv runs samplecluster's `train.sh run` (bash train.sh run); a shell whose -c text names it is one argument."""
    for i, a in enumerate(argv):
        if os.path.basename(a) == "train.sh":
            return argv[i + 1:i + 2] == ["run"]
    return False


def is_remote_run(argv):
    """argv runs `build_train.py remote-run` or a remote-cargo job (`remote-cargo|remote_cargo.py [opts] -- cargo ...`;
    its `status` and `reap` are not jobs), directly or under timeout/env/nice. A shell whose -c text merely names the
    script is one argument, so it does not count."""
    for i, a in enumerate(argv):
        b = os.path.basename(a)
        if b == "build_train.py":
            return "remote-run" in argv[i + 1:]
        if b in ("remote-cargo", "remote_cargo.py"):
            return "--" in argv[i + 1:]
    return False


def parse_remote_log(head, tail):
    """State and details of a remote run from its log: the LAST marker decides the state."""
    out = {"state": "unknown", "marker": None, "vm": None, "host": None, "start_utc": None, "end_utc": None,
           "rc": None, "holder": None, "wait": None}
    for text in (head, tail):
        for ln in (text or "").splitlines():
            ln = ln.rstrip("\r")
            rc = RC_MARK_RX.match(ln)
            if rc:
                kind = rc.lastgroup
                out["state"], out["marker"] = RC_STATE[kind], ln[:120]
                if kind != "rcexit":
                    out.update(vm="remote-cargo", rc=None, end_utc=None, start_utc=None, holder=None,
                               host=f"builder slot {rc.group('slot')}/{rc.group('slots')}" if kind == "rcslot" else None)
                out["wait"] = RC_WAIT.get(kind)
                if kind == "rcexit":
                    out["rc"] = int(rc.group("code"))
                continue
            m = REMOTE_MARK_RX.match(ln)
            if not m:
                continue
            kind = m.lastgroup
            out["wait"] = None
            out["state"], out["marker"] = REMOTE_STATE[kind], ln[:120]
            if kind == "vm":
                out.update(vm=m.group("vm"), host=None, start_utc=None, end_utc=None, rc=None, holder=None)
            elif kind == "queue":
                try:
                    h = json.loads(ln[len("QUEUE HOLDER "):].split("\t", 1)[0])
                    out["holder"] = f"{h.get('lane')}@{h.get('holder_host')}: {h.get('purpose')}"[:120]
                except (ValueError, AttributeError):
                    pass
            elif kind == "start":
                hm, um = re.search(r"\bhost=(\S+)", m.group("start")), re.search(r"\butc=(\S+)", m.group("start"))
                out["host"], out["start_utc"] = hm and hm.group(1), um and um.group(1)
            elif kind == "end":
                rm, um = re.search(r"\brc=(-?\d+)", m.group("end")), re.search(r"\butc=(\S+)", m.group("end"))
                out["rc"], out["end_utc"] = rm and int(rm.group(1)), um and um.group(1)
            elif kind == "exit":
                out["rc"] = int(m.group("exit"))
    return out


def minutes_since_utc(stamp, t):
    try:
        return round((t - datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds() / 60, 1)
    except (AttributeError, TypeError, ValueError):
        return None


def remote_run_facts(src, panes):
    """Live `build_train.py remote-run` processes, each with its owning pane cwd and the state its log shows (queued
    on the VM lock, running, ended). The lock and train facts never saw these, so a lane building on a build VM read
    queued_on_lock and one only queued read busy_progressing (panel findings 2026-10-10..14). The log is the regular
    file on the run's stderr (stdout as fallback); a timeout/env wrapper and its python child are one run."""
    cwds, lanes = pane_cwds(panes), pane_lanes(panes)
    if not cwds:
        return []
    t = now()
    found = {}
    for pid in src.pids():
        if is_remote_run(src.cmdline(pid)):
            found[pid] = src.proc(pid) or {}
    runs = []
    for pid, pr in found.items():
        if pr.get("ppid") in found:     # the inner process of a wrapper chain: its top carries the run
            continue
        chain, log = [pid], None
        while True:
            log = log or src.fd_file(chain[-1], 2) or src.fd_file(chain[-1], 1)
            kids = [k for k, kp in found.items() if kp.get("ppid") == chain[-1]]
            if not kids or len(chain) > 8:
                break
            chain.append(kids[0])
        owner = owner_of(src, pid, cwds, lanes)
        if owner is None and log:
            lm = LANE_TREE_RX.match(log)
            owner = next((pc for pc in cwds if under(log, pc)), None) or (lm and lanes.get(lm.group("lane")))
        if owner is None or owner == "xo":
            continue
        rec = {"pid": pid, "owner_cwd": owner, "log": log, "log_age_s": None}
        got = src.read_log(log) if log else None
        info = parse_remote_log(got[0] if got else "", got[1] if got else "")
        if got:
            rec["log_age_s"] = got[2]
        age = pr.get("age_s")
        if info["state"] == "running" and info["start_utc"]:
            since, age_min = info["start_utc"], minutes_since_utc(info["start_utc"], t)
        elif info["state"] == "ended" and info["end_utc"]:
            since, age_min = info["end_utc"], minutes_since_utc(info["end_utc"], t)
        else:   # queued (or no log): the process's own age is the wait
            since = (t - datetime.timedelta(seconds=age)).isoformat() if age is not None else None
            age_min = round(age / 60, 1) if age is not None else None
        rec.update({"state": info["state"], "vm": info["vm"], "host": info["host"], "since": since, "age_min": age_min,
                    "rc": info["rc"], "holder": info["holder"] if info["state"] == "queued" else None,
                    "wait": info["wait"] if info["state"] == "queued" else None, "marker": info["marker"]})
        runs.append(rec)
    return sorted(runs, key=lambda r: (r["owner_cwd"], r["pid"]))


REMOTE_RANK = {"running": 0, "queued": 1, "ended": 2, "unknown": 3}


def pane_remote_run(runs, cwd):
    """The pane's most active remote run (running > queued > ended > unknown) with how many it has, or None."""
    mine = [r for r in runs if r["owner_cwd"] == cwd]
    if not mine:
        return None
    top = min(mine, key=lambda r: (REMOTE_RANK.get(r["state"], 9), -(r.get("age_min") or 0)))
    return dict({k: v for k, v in top.items() if k != "owner_cwd"}, count=len(mine))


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
    td = train_dir()
    train = str(td).rstrip("/") if td is not None else None
    root = clone.rstrip("/")
    trees = [ln[len("worktree "):].strip() for ln in (src.git(clone, "worktree", "list", "--porcelain") or "").splitlines()
             if ln.startswith("worktree ")]
    trees = [t for t in trees if train is None or (t != train and not t.startswith(train + "/"))]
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
    """pane_id -> {nudges_30m, last_categories, last_action, last_action_ts, topic, topic_ts}: `topic` is the newest
    non-empty `topic` the tick wrote in a decision row, the lane's current task."""
    out = {p: {"nudges_30m": 0, "last_categories": [], "last_action": None, "last_action_ts": None,
               "topic": None, "topic_ts": None} for p in pane_ids}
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
            if isinstance(r.get("topic"), str) and r["topic"].strip():
                h["topic"], h["topic_ts"] = r["topic"].strip(), r.get("ts")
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
    """_suggest(), then the build train (train_suggest), then the lane's remote run (remote_suggest)."""
    cat, conf, why = train_suggest(p, scr, lock_role, same, tokens_same)
    return remote_suggest(p, cat, conf, why, lock_role, same)


def remote_suggest(p, cat, conf, why, lock_role, same):
    """A lane whose remote run is RUNNING is building, so busy, never queued_on_lock (and not busy_stuck while the
    run's log is still being written). One whose open turn has only a QUEUED remote run waits on a shared build
    resource: queued_on_lock. An ended run only adds a note. Other categories keep their label and gain the fact."""
    rr = p.get("remote_run")
    if not rr or cat is None:
        return cat, conf, why
    where, la = rr.get("host") or rr.get("vm") or "a build VM", rr.get("log_age_s")
    if rr["state"] == "running":
        txt = f"remote run building on {where} {rr.get('age_min')} min, log written {la} s ago"
        if cat == "queued_on_lock" or (cat == "busy_stuck" and la is not None and la <= REMOTE_LOG_FRESH_S):
            return "busy_progressing", "medium", f"{txt} — not queued (was {cat}: {why})"
        return cat, conf, f"{why}; {txt}"
    if rr["state"] == "queued":
        txt = (f"remote run waiting for {rr['wait']} {rr.get('age_min')} min" if rr.get("wait") else
               f"remote run queued on the {where} VM lock {rr.get('age_min')} min") + \
              (f" behind {rr['holder']}" if rr.get("holder") else "")
        if cat in ("busy_progressing", "busy_stuck") and not (lock_role and lock_role["role"] == "holder"):
            if same >= 2 or cat == "busy_stuck":
                return "queued_on_lock", "medium", f"{txt}; turn unchanged {same} samples"
            return "queued_on_lock", "low", f"{txt}; turn moving — confirm it is only waiting on the run"
        return cat, conf, f"{why}; {txt}"
    if rr["state"] == "ended":
        return cat, conf, f"{why}; remote run ended rc={rr.get('rc')} on {where} — read its result in {rr.get('log')}"
    return cat, conf, f"{why}; remote run pid {rr.get('pid')} has no readable log markers ({rr.get('log') or 'no log file'})"


def train_suggest(p, scr, lock_role, same, tokens_same=0):
    """_suggest(), then the build train: a lane with train work pending or running whose turn shows no change is
    waiting on the build queue (`queued_on_lock`), and a moving one is only `medium` (it may just be polling)."""
    cat, conf, why = _suggest(p, scr, lock_role, same, tokens_same)
    tr = p.get("train") or {}
    if tr.get("format") == "v3":
        # Own rows on the v3 train run without the lane: a fact for the grade, never a wait (no-waiting-lanes order).
        if cat is None:
            return cat, conf, why
        rows = (f"own train rows: {tr['running']} running, {tr['pending']} queued"
                + (f", newest started {tr['newest_start_min']} min ago" if tr.get("newest_start_min") is not None else "")
                + (f", newest ended {tr['last_end_min']} min ago" if tr.get("last_end_min") is not None else ""))
        if cat == "idle_prompt":
            return cat, conf, (f"{why}; {rows} — " + ("rows run without it" if tr["running"] or tr["pending"]
                                                        else "no row left to wait for") + ": give it its next plan step now")
        return cat, conf, f"{why}; {rows}"
    if cat != "busy_progressing" or not (tr.get("pending") or tr.get("running")) or \
            (lock_role and lock_role["role"] == "holder"):
        return cat, conf, why
    q = f"build train: {tr.get('pending', 0)} pending, {tr.get('running', 0)} running, oldest {tr.get('oldest_min')}m"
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
        tt = p.get("transcript_turn") or {}
        if hs == "starting" and tt.get("ended"):
            # The broker reads `starting` until a pane's first turn after the broker started, so a bounce masks
            # every idle lane (snapshot-starting-masks-idle-after-bounce).
            return "idle_prompt", "medium", (f"headless_state=starting, but its transcript's last turn ended "
                                             f"(at {tt.get('ts')}, written {(tt.get('age_s') or 0) // 60} min ago): "
                                             "idle since before the broker started — give it work")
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
        if doc["train"] is None and isinstance(src, Live) and train_dir() is None:
            doc["train"] = {"off": True}
    except Exception as exc:  # noqa: BLE001
        doc["train"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        doc["remote_runs"] = remote_run_facts(src, panes)
    except Exception as exc:  # noqa: BLE001
        doc["remote_runs"], doc["remote_runs_error"] = [], f"{type(exc).__name__}: {exc}"[:200]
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
        tt = src.transcript_turn(p.get("cwd")) if p.get("headless") and p.get("headless_state") == "starting" else None
        return p, skip, text, err, lane_git_facts(src, p.get("cwd")), tt

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(panes)))) as pool:
        gathered = list(pool.map(per_pane, panes)) if panes else []
    hashes = {p["pane_id"]: hashlib.sha256(stable_text(text).encode()).hexdigest()[:16]
              for p, _, text, _, _, _ in gathered if text}
    tokens = {p["pane_id"]: token_count(text) for p, _, text, _, _, _ in gathered if text}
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
    for p, skip, text, err, git, tt in gathered:
        scr = screen_tells(text)
        tr = tracked.get(p["pane_id"], {})
        lock_role = lock_by_cwd.get(p.get("cwd"))
        files = git.pop("files", [])
        if git.get("available"):
            for f in set(files):
                touched.setdefault((git["remote"], f), []).append(p.get("label"))
        rec = {k: p.get(k) for k in ("pane_id", "label", "cwd", "headless", "headless_state", "model", "topic",
                                     "idle_for_secs", "ready", "paused", "user_active", "console_active", "connected")}
        # The broker's topic is the lane's spawn brief and is never updated; the tick's newest decision-row topic is
        # its current task (panelwfc02e74:M4, panelwfc6a618:M3: 31 Oct briefs shown on 3 Nov).
        h = hist.get(p.get("pane_id")) or {}
        rec["topic_brief"] = p.get("topic")
        if h.get("topic"):
            rec["topic"], rec["topic_source"] = h["topic"], f"decision row {h.get('topic_ts')}"
        else:
            rec["topic_source"] = "broker (spawn brief)"
        if tt is not None:
            rec["transcript_turn"] = tt
        rec.update({"skip_reason": skip, "screen": {"read": bool(text), "hash": hashes.get(p["pane_id"]),
                                                    "consecutive_same": tr.get("consecutive_same", 1),
                                                    "tokens": tokens.get(p["pane_id"]),
                                                    "tokens_same": tr.get("tokens_same", 0),
                                                    "sampled": tr.get("sampled"), "error": err, **scr},
                    "git": git, "lock": lock_role, "train": train_lanes.get(p.get("label")),
                    "remote_run": pane_remote_run(doc["remote_runs"], p.get("cwd")),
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


def lock_who(doc, r):
    """A lock holder or waiter by lane; with no lane, its pid and command, and for a holder whose pid has exited, the
    orphan that still holds its file (cargo-lock-orphan-holder), never a bare `?`."""
    if r.get("owner_cwd"):
        return lane_name(doc, r["owner_cwd"])
    if "orphan_fd_holders" in r:
        hs = r["orphan_fd_holders"]
        return (f"pid {r['pid']} (exited; held by orphan " + ", ".join(
            f"`{h.get('cmd') or '?'}` pid {h['pid']}" + (f" of {lane_name(doc, h['owner_cwd'])}" if h.get("owner_cwd") else "")
            for h in hs) + ")") if hs else f"pid {r['pid']} (exited; no process holds the file now)"
    return f"pid {r['pid']} `{r.get('cmd') or '?'}`"


def render_mq(tr):
    """The merge queue's lines (mq_facts): liveness, the arm64 sentinel, recent evictions."""
    lv, ll, arm = tr.get("liveness") or {}, tr.get("last_landed"), tr.get("arm") or {}
    q = lv.get("quiet_min")
    out = [f"merge queue ({tr.get('dir')}): mode {tr.get('mode')} · state saved {tr.get('saved_min')}m ago"
           f" · main {tr.get('main')} · {tr.get('queued')} in pipeline ({lv.get('unbuilt')} not in a unit"
           + (f", oldest {lv['unbuilt_oldest_min']}m" if lv.get("unbuilt_oldest_min") is not None else "") + ")"
           + (f" · last landed #{ll['pr']} {ll['commit']} {ll['age_min']}m ago" if ll else " · no landing in the events read")
           + (" · land_wait set" if tr.get("land_wait") else "")
           + (f" · {tr['blocked']} blocked" if tr.get("blocked") else "")
           + (" · STALLED: events.jsonl unreadable" if q is None
              else f" · STALLED: no queue activity for {q}m" if lv.get("stalled") else f" · active {q}m ago")]
    la, rn = arm.get("last"), arm.get("leg_running")
    out.append("merge queue arm64: "
               + (f"main {tr.get('main')} RED" if arm.get("main_verdict") == "red"
                  else f"main {tr.get('main')} {arm['main_verdict']}" if arm.get("main_verdict") else f"main {tr.get('main')} no arm verdict yet")
               + (f" · last {'RED' if la['verdict'] == 'red' else la['verdict']} on {la['revision']} ({la['tag']}) {la['age_min']}m ago"
                  + (f": {la['why']}" if la.get("why") else "") if la else " · no arm result in the events read")
               + (f" · top leg started on {rn['revision']} {rn['age_min']}m ago, no end yet" if rn else "")
               + (f" · main-arm-green {arm['green']}" if arm.get("green") else "")
               + (f" · blocked_on {arm['blocked_on']}" if arm.get("blocked_on") else "")
               + (" · ARM RED: arm64 red on main shows only here; read the leg log" if arm.get("red") else ""))
    if tr.get("evicted"):
        out.append(f"merge queue evicted (last {MQ_EVICT_WINDOW_MIN // 60} h): " + "; ".join(
            f"#{e['pr']} {e.get('lane') or '?'} {e['age_min']}m ago ({e['reason'][:80]})" for e in tr["evicted"][-8:]))
    return out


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
        lines.append("lock: " + (f"holder {lock_who(doc, h)} {h['age_min']}m" if h else "free")
                     + (" · waiters " + ", ".join(f"{lock_who(doc, w)} {w['age_min']}m" for w in lk["waiters"])
                        if lk["waiters"] else ""))
    for sl in lk.get("slots") or []:
        h = sl["holder"]
        if h or sl["waiters"]:
            lines.append(f"lock {sl['slot']}: " + (f"holder {lock_who(doc, h)} {h['age_min']}m" if h else "free")
                         + (" · waiters " + ", ".join(f"{lock_who(doc, w)} {w['age_min']}m"
                                                       for w in sl["waiters"]) if sl["waiters"] else ""))
    tr = doc.get("train") or {}
    if tr.get("off"):
        lines.append('train: not read (build_train_dir is "none": this ship has no local build train)')
    if tr.get("lanes"):
        lines.append("train: " + ", ".join(f"{k} {v['pending']} pending/{v['running']} running"
                                           + (f"/{v['waiting']} waiting on GitHub checks" if v.get("waiting") else "")
                                           + (f"/{len(v['evicted'])} evicted" if v.get("evicted") else "")
                                           + (f" (oldest {v['oldest_min']}m)" if v.get("oldest_min") is not None else "")
                                           + (f" [newest start {v['newest_start_min']}m ago]"
                                              if v.get("newest_start_min") is not None else "")
                                           for k, v in sorted(tr["lanes"].items())))
    if tr.get("error"):
        lines.append(f"train: error {tr['error']}")
    if tr.get("format") == "mq":
        lines += render_mq(tr)
    elif tr.get("liveness"):
        lv, rn, lt, ws = tr["liveness"], tr.get("runner"), tr.get("last_train"), tr.get("watchers") or []
        # sampleproject's slots (`build_train.py run --watch`) live between trains with claims.json empty: name them, so
        # an idle train is not read as a dead one (train-liveness-false-no-runner).
        idle_ws = [w for w in ws if not rn or w["pid"] != rn["pid"]]
        lines.append(f"train liveness ({tr.get('dir')}): "
                     + (f"runner pid {rn['pid']} {rn.get('train_id') or ''} {rn.get('age_min', '?')}m" if rn
                        else f"no train running, {len(ws)} slot(s) alive" if ws else "no runner")
                     + (" · " + ("idle slot(s) " if rn else "") + ", ".join(
                         f"pid {w['pid']}{' --watch' if w.get('watch') else ''} up {w['age_min']}m" for w in idle_ws)
                        if idle_ws else "")
                     + (f" · last {lt['train_id']} {lt['verdict']} ended {lt['ended_min']}m ago" if lt else "")
                     + f" · {lv['unbuilt']} unbuilt registration(s)"
                     + (f" (oldest {lv['unbuilt_oldest_min']}m)" if lv.get("unbuilt_oldest_min") is not None else "")
                     + (f", {lv['new_unbuilt']} since the last run started" if tr.get("format") == "results" else "")
                     + ((f" · STALLED: queued lines no live slot has claimed for {lv['no_runner_min']}m" if ws
                         else f" · STALLED: queued lines with no runner for {lv['no_runner_min']}m") if lv.get("stalled")
                        else (f" · unclaimed for {lv['no_runner_min']}m" if ws
                              else f" · no runner for {lv['no_runner_min']}m") if lv.get("no_runner_min") is not None
                        else ""))
    rrs = [(p["label"], p["remote_run"]) for p in doc["panes"] if p.get("remote_run")]
    if rrs:
        lines.append("remote-run: " + ", ".join(
            f"{lb} {r['state']}" + (f" rc={r['rc']}" if r.get("rc") is not None else "")
            + (f" waiting for {r['wait']}" if r.get("wait") else f" {r.get('host') or r.get('vm') or '?'}")
            + f" {r.get('age_min')}m"
            + (f" (+{r['count'] - 1} more)" if r.get("count", 1) > 1 else "")
            for lb, r in rrs))
    if doc.get("remote_runs_error"):
        lines.append(f"remote-run: error {doc['remote_runs_error']}")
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
    ap.add_argument("--write-json", help="also write the JSON here, --no-state-write or not (the prelude's QUIET line)")
    a = ap.parse_args()
    src = Fixture(a.from_json) if a.from_json else Live()
    doc = build(src, write=not a.no_state_write, min_sample_s=a.min_sample_s)
    if a.write_json:
        try:
            pathlib.Path(a.write_json).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(a.write_json).write_text(json.dumps(doc, ensure_ascii=False))
        except OSError:
            pass
    print(json.dumps(doc, ensure_ascii=False) if a.json else render(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
