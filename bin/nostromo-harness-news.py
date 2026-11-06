#!/usr/bin/env python3
"""nostromo-harness-news: operator policy orders that every NOSTROMO instance must apply once.

Each entry is a Markdown file in Documentation/harness/news/<id>.md, merged through /harness-review. Its id is the
file stem, its title the first `# ` heading. An instance records the entries it has applied in
<NOSTROMO_REVIEW_OBSERVER_TERM_DIR or ~/.observer-term>/harness-news-acked.json, so a fresh instance (or one that missed a policy) sees
every entry it has not applied yet. The XO applies them with /harness-news. On start, the term types /harness-news
into the XO when `pending --count` is above 0, and the tick prelude shows a one-line reminder.

  nostromo-harness-news.py pending [--json | --count]   entries not applied on this instance (oldest first)
  nostromo-harness-news.py list [--json]                every entry with its state on this instance
  nostromo-harness-news.py show <id>                    the entry's path and text
  nostromo-harness-news.py ack <id> --by <who> [--note <text>]   record it as applied on this instance
  nostromo-harness-news.py selftest

Exit: 0 ok (pending exits 0 whether or not anything is pending); 2 usage error or unknown id; 1 I/O error.
Env: NOSTROMO_HARNESS_NEWS_DIR (entries), NOSTROMO_HARNESS_NEWS_STATE (the acked file), both for the selftest.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import json
import os
import pathlib
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent


def news_dir():
    return pathlib.Path(os.environ.get("NOSTROMO_HARNESS_NEWS_DIR") or REPO / "Documentation" / "harness" / "news")


def state_path():
    if os.environ.get("NOSTROMO_HARNESS_NEWS_STATE"):
        return pathlib.Path(os.environ["NOSTROMO_HARNESS_NEWS_STATE"])
    base = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
    return pathlib.Path(base) / "harness-news-acked.json"


def entries():
    out = []
    d = news_dir()
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        if p.name.lower() == "readme.md":
            continue
        title = p.stem
        try:
            for line in p.read_text(errors="replace").splitlines():
                if line.startswith("# "):
                    title = line[2:].strip()
                    break
        except OSError:
            pass
        out.append({"id": p.stem, "title": title, "path": str(p)})
    return out


def acked():
    try:
        d = json.loads(state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main(argv):
    if not argv:
        print(__doc__.split("\n\n")[1] if "\n\n" in __doc__ else __doc__, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "selftest":
        return selftest()
    es, ak = entries(), acked()
    if cmd in ("pending", "list"):
        rows = [dict(e, acked=ak.get(e["id"])) for e in es]
        if cmd == "pending":
            rows = [r for r in rows if not r["acked"]]
        if "--count" in rest:
            print(len(rows))
        elif "--json" in rest:
            print(json.dumps(rows))
        elif not rows:
            print("harness news: nothing pending" if cmd == "pending" else "harness news: no entries")
        else:
            for r in rows:
                state = f"applied {r['acked'].get('ts', '?')} by {r['acked'].get('by', '?')}" if r["acked"] else "PENDING"
                print(f"{r['id']}  {state}  {r['title']}")
        return 0
    if cmd == "show" and rest:
        e = next((e for e in es if e["id"] == rest[0]), None)
        if not e:
            print(f"harness news: unknown id {rest[0]!r}", file=sys.stderr)
            return 2
        print(e["path"])
        print(pathlib.Path(e["path"]).read_text(errors="replace"))
        return 0
    if cmd == "ack" and rest:
        nid = rest[0]
        if not any(e["id"] == nid for e in es):
            print(f"harness news: unknown id {nid!r}", file=sys.stderr)
            return 2
        by = rest[rest.index("--by") + 1] if "--by" in rest and rest.index("--by") + 1 < len(rest) else None
        if not by:
            print("harness news: ack needs --by <who>", file=sys.stderr)
            return 2
        note = rest[rest.index("--note") + 1] if "--note" in rest and rest.index("--note") + 1 < len(rest) else ""
        ak[nid] = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "by": by, "note": note}
        sp = state_path()
        try:
            sp.parent.mkdir(parents=True, exist_ok=True)
            tmp = sp.with_name(sp.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(ak, indent=1) + "\n")
            tmp.replace(sp)
        except OSError as e:
            print(f"harness news: cannot write {sp}: {e}", file=sys.stderr)
            return 1
        print(f"harness news: {nid} recorded as applied on this instance ({sp})")
        return 0
    print(f"harness news: unknown or incomplete command {argv!r}", file=sys.stderr)
    return 2


def selftest():
    import subprocess
    fails = []
    t = pathlib.Path(tempfile.mkdtemp(prefix="news-selftest-"))
    nd, st = t / "news", t / "state" / "acked.json"
    nd.mkdir()
    (nd / "2026-01-01-a.md").write_text("intro\n# Policy A\nbody\n")
    (nd / "2026-02-01-b.md").write_text("# Policy B\n")
    (nd / "README.md").write_text("# not an entry\n")
    env = dict(os.environ, NOSTROMO_HARNESS_NEWS_DIR=str(nd), NOSTROMO_HARNESS_NEWS_STATE=str(st))

    def run(*a):
        return subprocess.run([sys.executable, __file__, *a], capture_output=True, text=True, env=env, timeout=30)

    def check(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)

    r = run("pending", "--json")
    rows = json.loads(r.stdout)
    check("a fresh instance sees every entry, oldest first, README excluded",
          r.returncode == 0 and [x["id"] for x in rows] == ["2026-01-01-a", "2026-02-01-b"])
    check("the title is the first # heading", rows[0]["title"] == "Policy A")
    check("--count prints the number pending", run("pending", "--count").stdout.strip() == "2")
    check("ack without --by is a usage error", run("ack", "2026-01-01-a").returncode == 2)
    check("ack of an unknown id is a usage error", run("ack", "nope", "--by", "xo").returncode == 2)
    r = run("ack", "2026-01-01-a", "--by", "xo", "--note", "done")
    check("ack records the entry", r.returncode == 0 and json.loads(st.read_text())["2026-01-01-a"]["by"] == "xo")
    check("an acked entry is no longer pending", run("pending", "--count").stdout.strip() == "1")
    check("list shows both states", "PENDING" in run("list").stdout and "applied" in run("list").stdout)
    run("ack", "2026-02-01-b", "--by", "observer")
    check("nothing pending prints one line and exits 0",
          run("pending").stdout.strip() == "harness news: nothing pending" and run("pending").returncode == 0)
    check("show prints the path and text", "Policy B" in run("show", "2026-02-01-b").stdout)
    check("show of an unknown id exits 2", run("show", "zzz").returncode == 2)
    st.write_text("not json")
    check("a corrupt state file reads as nothing applied (never a crash)", run("pending", "--count").stdout.strip() == "2")
    env["NOSTROMO_HARNESS_NEWS_DIR"] = str(t / "missing")
    check("a missing news directory means nothing pending", run("pending", "--count").stdout.strip() == "0")
    print(f"\n{len(fails)} FAIL(s)" if fails else "\nALL PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
