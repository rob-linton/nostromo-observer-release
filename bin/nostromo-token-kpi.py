#!/usr/bin/env python3
"""nostromo-token-kpi.py — token cost of the fleet, per project, from Claude Code transcripts. Generic: a project
is whatever git repository a session's cwd belongs to, so every program the fleet runs is measured the same way.

  nostromo-token-kpi.py tripwire        /tick: advisory lines for the last hour (never breaks QUIET)
  nostromo-token-kpi.py kpi [--hours N] /super-tick: cost per merged PR, per project
  nostromo-token-kpi.py advise [--write] [--hours N]
                                        daily (watchdog): ranked, project-specific recommendations

Every API call is counted once (Claude Code writes one line per content block, all carrying the same usage).
"Weighted" uses API price ratios: input 1, cache write 1.25 (5 min) or 2 (1 h), cache read 0.1, output 5. How a
Max plan weighs cache reads is not documented, so raw context tokens are reported beside it.

Why each measure exists, and the numbers behind the thresholds: Documentation/harness/loop-rationale.md, "Token
cost". Env: NOSTROMO_TRANSCRIPTS_DIR (default ~/.nostromo-review-agent/projects), NOSTROMO_REPORTS_DIR, NOSTROMO_KPI_NO_GH=1 (no
gh calls: merged-PR counts read as unknown), NOSTROMO_KPI_NOW (epoch seconds, for the selftest)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import collections
import datetime as dt
import glob
import json
import os
import pathlib
import re
import subprocess
import sys
import time

NOW = float(os.environ.get("NOSTROMO_KPI_NOW") or time.time())
ROOT = pathlib.Path(os.environ.get("NOSTROMO_TRANSCRIPTS_DIR") or os.path.expanduser("~/.nostromo-review-agent/projects"))
REPORTS = pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR")
                       or pathlib.Path(__file__).resolve().parent.parent / "reports" / "orchestrator")

# Thresholds (rationale: loop-rationale.md "Token cost").
def _window():
    """The compaction window the term set (it exports CLAUDE_CODE_AUTO_COMPACT_WINDOW to every session, the XO
    running this one included), else the term's 300K default."""
    try:
        w = int(os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW") or 300_000)
    except ValueError:
        w = 300_000
    return min(max(w, 100_000), 1_000_000)


LANE_CTX_ALERT = _window() * 5 // 6   # 250K at 300K: a lane averaging more is not compacting at its ceiling
SUBAGENT_W_ALERT = 8_000_000   # weighted units for one subagent (2026-11-04: top runs were 27 M and 26 M)
REBUILD_GAP = (300, 3600)      # a 5-minute-TTL cache lapses in this gap; the next call re-writes the context
NOISY_RESULT_TOKENS = 3_000    # average tool-result size worth filtering before it enters context
GATE_RUNS_PER_PR_ALERT = 4.0
SKILL_BODY_TOKENS = 4_000      # a skill body this large, loaded often, belongs split into router + context files
SKILL_RX = re.compile(r"^Base directory for this skill: \S*?skills/([^\s/]+)")
GATE_RX = re.compile(r"check-(your-plan|your-work|gaps|security)|dev-check-|\bgate\b", re.I)
CHORE_RX = re.compile(r"\brebase|pr body|evidence|collect|search|find |rename|bump|changelog|release notes", re.I)


def ts(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def weighted(u):
    cc = u.get("cache_creation") or {}
    cw = u.get("cache_creation_input_tokens") or 0
    c1 = cc.get("ephemeral_1h_input_tokens") or 0
    return ((u.get("input_tokens") or 0) + 1.25 * (cw - c1) + 2.0 * c1
            + 0.1 * (u.get("cache_read_input_tokens") or 0) + 5.0 * (u.get("output_tokens") or 0))


def cmd_key(name, inp):
    if name != "Bash":
        return name or "?"
    c = re.sub(r"^((cd [^&;]+|[A-Z_]+=\S+)\s*(&&|;)?\s*)+", "", (inp.get("command") or "").strip())
    w = c.split()
    if not w:
        return "Bash ?"
    h = w[0].split("/")[-1]
    if h in ("git", "gh", "cargo", "npm", "pnpm", "flutter", "go", "python3", "python") and len(w) > 1:
        h += " " + w[1]
    return "Bash " + h[:40]


class Transcript:
    """The calls in one transcript file, within the window."""

    def __init__(self, path, since, tail_bytes=None):
        self.path = path
        self.sub = "/subagents/" in str(path)
        self.cwd = None
        self.calls = []        # dicts: t, ctx, cw, w, tools[(key, text)]
        self.results = []      # (call_index_after, tokens, key)
        self.skills = []       # (call_index_after, tokens, skill name): bodies stay in context like tool results
        self.desc = ""
        if self.sub:
            try:
                self.desc = json.loads(pathlib.Path(str(path)[:-6] + ".meta.json").read_text()).get("description", "")
            except (OSError, ValueError):
                pass
        names, seen = {}, {}
        try:
            f = open(path, "rb")
        except OSError:
            return
        with f:
            if tail_bytes:
                try:
                    size = os.path.getsize(path)
                    if size > tail_bytes:
                        f.seek(size - tail_bytes)
                        f.readline()
                except OSError:
                    pass
            for line in f:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if self.cwd is None and o.get("cwd"):
                    self.cwd = o["cwd"]
                t = ts(o.get("timestamp", ""))
                if t is None or t < since or t > NOW:
                    continue
                m = o.get("message") or {}
                if o.get("type") == "assistant":
                    tools = []
                    for c in m.get("content") or []:
                        if isinstance(c, dict) and c.get("type") == "tool_use":
                            inp = c.get("input") or {}
                            k = cmd_key(c.get("name"), inp)
                            names[c.get("id")] = k
                            tools.append((k, (inp.get("command") or inp.get("file_path") or "")[:200]))
                    u = m.get("usage")
                    mid = m.get("id") or o.get("requestId") or o.get("uuid")
                    if not u or not m.get("model") or m.get("model") == "<synthetic>":
                        continue
                    if mid in seen:
                        seen[mid]["tools"] += tools
                        continue
                    ctx = ((u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                           + (u.get("cache_read_input_tokens") or 0))
                    rec = {"t": t, "ctx": ctx, "cw": u.get("cache_creation_input_tokens") or 0, "w": weighted(u),
                           "tools": tools, "model": m.get("model")}
                    seen[mid] = rec
                    self.calls.append(rec)
                elif o.get("type") == "user" and isinstance(m.get("content"), (list, str)):
                    items = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
                    for c in items:
                        sm = SKILL_RX.match(c.get("text") or "") if isinstance(c, dict) and c.get("type") == "text" else None
                        if sm:
                            self.skills.append((len(self.calls), len(c["text"]) / 3.5, sm.group(1)))
                        if isinstance(c, dict) and c.get("type") == "tool_result":
                            n = len(json.dumps(c.get("content"))) / 3.5
                            self.results.append((len(self.calls), n, names.get(c.get("tool_use_id"), "?")))

    @property
    def w(self):
        return sum(c["w"] for c in self.calls)


def project_of(cwd, _cache={}):
    """(repo slug or dir name, lane label) for a session cwd. A worktree resolves to its main repo."""
    if not cwd:
        return ("?", "?")
    if cwd in _cache:
        return _cache[cwd]
    slug = None
    try:
        r = subprocess.run(["git", "-C", cwd, "config", "--get", "remote.origin.url"], capture_output=True,
                           text=True, timeout=10)
        m = re.search(r"[:/]([\w.-]+/[\w.-]+?)(?:\.git)?$", r.stdout.strip())
        slug = m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        pass
    _cache[cwd] = (slug or pathlib.Path(cwd).name, pathlib.Path(cwd).name)
    return _cache[cwd]


def load(hours, tail_bytes=None):
    since = NOW - hours * 3600
    mains, subs = {}, []
    for p in glob.glob(f"{ROOT}/**/*.jsonl", recursive=True):
        try:
            if os.path.getmtime(p) < since:
                continue
        except OSError:
            continue
        tr = Transcript(p, since, tail_bytes)
        if not tr.calls:
            continue
        if tr.sub:
            subs.append(tr)
        else:
            mains[p] = tr
    # A subagent belongs to its parent session's project (its own cwd may be a scratch worktree).
    by_session = {pathlib.Path(p).stem: tr for p, tr in mains.items()}
    for s in subs:
        parent = by_session.get(pathlib.Path(s.path).parent.parent.name)
        s.cwd = (parent.cwd if parent else None) or s.cwd
    return list(mains.values()), subs


def merged_prs(slug, hours):
    if os.environ.get("NOSTROMO_KPI_NO_GH") or "/" not in slug:
        return None
    since = dt.datetime.fromtimestamp(NOW - hours * 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        r = subprocess.run(["gh", "pr", "list", "-R", slug, "--state", "merged", "--search", f"merged:>={since}",
                            "--limit", "500", "--json", "number"], capture_output=True, text=True, timeout=60)
        return len(json.loads(r.stdout)) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def rebuilds(tr):
    """Calls that re-wrote more than half of a >100K context after a 5-60 min gap, with the command before it."""
    out = []
    for i in range(1, len(tr.calls)):
        a, b = tr.calls[i - 1], tr.calls[i]
        gap = b["t"] - a["t"]
        if b["ctx"] > 100_000 and b["cw"] > 0.5 * b["ctx"] and REBUILD_GAP[0] <= gap < REBUILD_GAP[1]:
            out.append((b, a["tools"][0][0] if a["tools"] else "(no tool)"))
    return out


def rent(tr):
    """Carried cost of each tool result: it is re-read by every later call (capped at 300) plus its write."""
    n = len(tr.calls)
    per = collections.Counter()
    size = collections.Counter()
    cnt = collections.Counter()
    for idx, tok, key in tr.results + [(i, t, "skill " + k) for i, t, k in tr.skills]:
        later = min(max(n - idx, 0), 300)
        per[key] += tok * (0.1 * later + (1.25 if tr.sub else 2.0))
        size[key] += tok
        cnt[key] += 1
    return per, size, cnt


def per_project(mains, subs, hours):
    P = collections.defaultdict(lambda: {"w": 0.0, "raw": 0, "calls": 0, "main_ctx": [], "sub_w": 0.0,
                                         "gates": 0, "rebuild_w": 0.0, "rebuild_cmds": collections.Counter(),
                                         "rent": collections.Counter(), "size": collections.Counter(),
                                         "cnt": collections.Counter(), "chore_on_main_model": [], "big_subs": [],
                                         "lanes": set()})
    for tr in mains + subs:
        slug, lane = project_of(tr.cwd)
        d = P[slug]
        d["lanes"].add(lane)
        d["w"] += tr.w
        d["raw"] += sum(c["ctx"] for c in tr.calls)
        d["calls"] += len(tr.calls)
        if tr.sub:
            d["sub_w"] += tr.w
            if GATE_RX.search(tr.desc):
                d["gates"] += 1
            if tr.w >= SUBAGENT_W_ALERT:
                d["big_subs"].append((tr.w, max(c["ctx"] for c in tr.calls), lane, tr.desc))
            if CHORE_RX.search(tr.desc) and not GATE_RX.search(tr.desc) and "opus" in (tr.calls[0]["model"] or ""):
                d["chore_on_main_model"].append((tr.w, lane, tr.desc))
        else:
            d["main_ctx"] += [c["ctx"] for c in tr.calls]
        for b, prev in rebuilds(tr):
            d["rebuild_w"] += b["w"]
            d["rebuild_cmds"][prev] += 1
        r, s, c = rent(tr)
        d["rent"].update(r)
        d["size"].update(s)
        d["cnt"].update(c)
    for slug, d in P.items():
        d["merged"] = merged_prs(slug, hours)
    return P


def fm(x):
    return f"{x / 1e6:.0f}M" if x >= 1e7 else f"{x / 1e6:.1f}M"


def cmd_tripwire(_a):
    """Advisory, last hour, at most two lines (each tick's output stays in the XO's context): lane sessions averaging
    over LANE_CTX_ALERT, and subagents past SUBAGENT_W_ALERT over their whole run."""
    mains, subs = load(1.0, tail_bytes=8_000_000)
    hot = []
    for tr in mains:
        if len(tr.calls) >= 3:
            avg = sum(c["ctx"] for c in tr.calls) / len(tr.calls)
            if avg > LANE_CTX_ALERT:
                hot.append((avg, project_of(tr.cwd)[1]))
    big = []
    for tr in subs:
        full = Transcript(tr.path, NOW - 24 * 3600)   # its whole run, not just the last hour
        if full.w >= SUBAGENT_W_ALERT:
            big.append((full.w, project_of(tr.cwd)[1], tr.desc))
    lines = []
    if hot:
        hot.sort(reverse=True)
        lines.append(f"cost: {len(hot)} session(s) averaged > {LANE_CTX_ALERT // 1000}K context in the last hour ("
                     + ", ".join(f"{l} {a / 1e3:.0f}K" for a, l in hot[:5]) + "): compaction ceiling not in effect "
                     "until the session restarts")
    if big:
        big.sort(reverse=True)
        lines.append(f"cost: {len(big)} running subagent(s) past {SUBAGENT_W_ALERT // 10**6}M weighted ("
                     + "; ".join(f"{l} '{d[:40]}' {fm(w)}" for w, l, d in big[:3]) + "): mention it in that lane's "
                     "next nudge, never a nudge of its own")
    print("\n".join(lines) if lines else f"cost: ok ({len(mains) + len(subs)} session(s) active in the last hour)")
    return 0


def cmd_kpi(a):
    mains, subs = load(a.hours)
    P = per_project(mains, subs, a.hours)
    tot_w = sum(d["w"] for d in P.values())
    tot_raw = sum(d["raw"] for d in P.values())
    print(f"COST {a.hours:g}h: {fm(tot_w)} weighted, {tot_raw / 1e9:.2f}B context tokens, "
          f"{sum(d['calls'] for d in P.values())} calls")
    for slug, d in sorted(P.items(), key=lambda kv: -kv[1]["w"]):
        mc = d["main_ctx"]
        per_pr = (f"{d['merged']} merged → {fm(d['w'] / d['merged'])}/PR" if d["merged"]
                  else "merged PRs: 0" if d["merged"] == 0 else "merged PRs: unknown")
        gates = f" · gates {d['gates']}" + (f" ({d['gates'] / d['merged']:.1f}/PR)" if d["merged"] else "")
        print(f"  {slug}: {fm(d['w'])} ({100 * d['w'] / max(tot_w, 1):.0f}%) · {per_pr} · lane avg context "
              f"{(sum(mc) / len(mc) / 1e3 if mc else 0):.0f}K · subagents {100 * d['sub_w'] / max(d['w'], 1):.0f}%"
              f"{gates} · cache rebuilds {100 * d['rebuild_w'] / max(d['w'], 1):.0f}%")
    return 0


def advice(P, hours):
    """-> {slug: [(weighted saving estimate, text)]}, most valuable first."""
    out = {}
    for slug, d in P.items():
        items = []
        mc = d["main_ctx"]
        if mc and sum(mc) / len(mc) > LANE_CTX_ALERT:
            avg = sum(mc) / len(mc)
            items.append((0.1 * sum(mc) * (1 - 0.8 * LANE_CTX_ALERT / avg),
                          f"Lane sessions average {avg / 1e3:.0f}K context. The harness launches crew with "
                          "CLAUDE_CODE_AUTO_COMPACT_WINDOW; check the lane was restarted since, or that the project's "
                          "own settings do not raise it."))
        if d["rebuild_w"] > 0.02 * d["w"]:
            top = ", ".join(f"{k} ×{n}" for k, n in d["rebuild_cmds"].most_common(4))
            items.append((0.75 * d["rebuild_w"],
                          f"{fm(d['rebuild_w'])} went on cache rebuilds after 5-60 min waits (the commands before "
                          f"them: {top}). Run long commands through `nostromo-slice run -- <cmd>` so no wait passes "
                          "5 min; put that in the project's build/test skill."))
        skill_rent = sum(r for k, r in d["rent"].items() if k.startswith("skill "))
        big = [(r, k[6:], d["size"][k] / d["cnt"][k], d["cnt"][k]) for k, r in d["rent"].items()
               if k.startswith("skill ") and d["size"][k] / d["cnt"][k] >= SKILL_BODY_TOKENS and r > 0.005 * d["w"]]
        if big:
            big.sort(reverse=True)
            items.append((0.6 * sum(b[0] for b in big),
                          f"Skill bodies cost {fm(skill_rent)} ({100 * skill_rent / max(d['w'], 1):.0f}% of the project): a "
                          "loaded skill stays in context for every later call. Split the largest into a short router "
                          "SKILL.md plus context files read on demand (the harness skill-authoring pattern), and name in "
                          "a subagent's brief only the skills it needs: "
                          + "; ".join(f"{n} {s / 1e3:.1f}K tokens ×{c} loads ({fm(r)})" for r, n, s, c in big[:5]) + "."))
        for key, r in d["rent"].most_common(8):
            avg = d["size"][key] / max(d["cnt"][key], 1)
            if key.startswith("skill "):
                continue
            if avg >= NOISY_RESULT_TOKENS and r > 0.01 * d["w"]:
                items.append((0.5 * r, f"`{key}` returns {avg / 1e3:.1f}K tokens on average ({d['cnt'][key]} times), "
                                       f"carried cost {fm(r)}: filter it (`| tail -n 40`, `grep -m`, Read offset/limit) "
                                       "or name the exact range in the project's skill."))
        if d["merged"] and d["gates"] / d["merged"] > GATE_RUNS_PER_PR_ALERT:
            items.append((0.0, f"{d['gates']} gate runs for {d['merged']} merged PRs ({d['gates'] / d['merged']:.1f}/PR): "
                               "build one review pack per head (nostromo-review-pack.py) and re-run a FAILed gate on "
                               "its findings and the fix diff."))
        ch = sorted(d["chore_on_main_model"], reverse=True)
        if ch:
            items.append((0.6 * sum(x[0] for x in ch),
                          f"{len(ch)} chore-shaped subagent(s) ran on the main model ({fm(sum(x[0] for x in ch))}), e.g. "
                          + "; ".join(f"'{x[2][:40]}'" for x in ch[:3]) + ": use subagent_type chore."))
        for w, ctx, lane, desc in sorted(d["big_subs"], reverse=True)[:3]:
            items.append((0.0, f"{lane} subagent '{desc[:50]}' cost {fm(w)} (context up to {ctx / 1e3:.0f}K): split "
                               "the work or hand it file:line anchors so it explores less."))
        out[slug] = sorted(items, key=lambda x: -x[0])
    return out


def cmd_advise(a):
    mains, subs = load(a.hours)
    P = per_project(mains, subs, a.hours)
    adv = advice(P, a.hours)
    day = dt.datetime.fromtimestamp(NOW).strftime("%Y-%m-%d")
    L = [f"# Token advice {day} (last {a.hours:g} h, from transcripts; generated by bin/nostromo-token-kpi.py)", ""]
    for slug, items in sorted(adv.items(), key=lambda kv: -P[kv[0]]["w"]):
        d = P[slug]
        L.append(f"## {slug} — {fm(d['w'])} weighted; lanes {', '.join(sorted(d['lanes']))}")
        L += [f"- {t}" + (f" (≈ {fm(s)} saved per {a.hours:g} h)" if s else "") for s, t in items] or ["- nothing above threshold"]
        L.append("")
    text = "\n".join(L)
    if a.write:
        REPORTS.mkdir(parents=True, exist_ok=True)
        p = REPORTS / f"token-advice-{day}.md"
        p.write_text(text)
        n = sum(len(v) for v in adv.values())
        print(f"token advice: {n} item(s) across {len(adv)} project(s) written to {p}")
    else:
        print(text)
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("tripwire")
    k = sp.add_parser("kpi")
    k.add_argument("--hours", type=float, default=24)
    v = sp.add_parser("advise")
    v.add_argument("--hours", type=float, default=24)
    v.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    return {"tripwire": cmd_tripwire, "kpi": cmd_kpi, "advise": cmd_advise}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
