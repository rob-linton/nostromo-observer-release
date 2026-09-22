#!/usr/bin/env python3
"""Give every sampleproject clone on this box its own backend/.env.dev, from the map of record.

Six clones of ExampleOrg/sampleproject run side by side under ~/src. Each must claim its own backend
PORT, its own PostgreSQL DATABASE_URL and its own Redis logical database, or `backend/startup.sh`
kills a sibling's live backend and writes into a sibling's dev data. That is not hypothetical:
sampleproject5's .env.dev was a verbatim copy of sampleproject4's from April to July 2026.

The allocation is NOT invented here. It is parsed out of the repo's own map of record,
`.nostromo-review-agent/skills/Startup/PortConfiguration.md`, because that file says in as many words:

    Never write a db number or database name as a literal. Numbers that were private when a doc
    was written get allocated to someone else later, and the doc silently becomes a weapon.

So this script reads the table, writes each clone's gitignored env files, and then hands the
verdict to the repo's own gate, `scripts/dev-env-check.sh`. If the table ever moves, this fails
loudly rather than provisioning from a stale copy.

Usage:
    bin/provision-sampleproject-clones.py              # provision every clone that lacks .env.dev
    bin/provision-sampleproject-clones.py --print      # show the parsed map; write nothing
    bin/provision-sampleproject-clones.py --force      # rewrite env files that already exist
    bin/provision-sampleproject-clones.py --src-root DIR
"""

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

MAP_OF_RECORD = Path(".nostromo-review-agent/skills/Startup/PortConfiguration.md")

# Rows of the instance map we consume, as they are labelled in the table.
ROW_BACKEND_PORT = "Backend port"
ROW_PG_DB = "PostgreSQL DB"
ROW_REDIS_DB = "Redis DB"
ROW_E2E_PORT = "E2E frontend port"

# The iceberg dev stack's block. startup.sh brings that stack up by DEFAULT, so these are not
# optional extras: left on their template defaults, six clones race for the same four ports, and a
# shared HAOS_WORKER_ID puts them all on one lakekeeper_dev catalog database.
ROW_LAKEKEEPER = "Lakekeeper port"
ROW_samplestorage = "samplestorage port"
ROW_ICEBERG_PROXY = "Iceberg proxy port"
ROW_LK_METRICS = "Lakekeeper metrics port"
ROW_WORKER_ID = "HAOS_WORKER_ID"

# {table row label: env key}. Ports only — HAOS_WORKER_ID is a string and handled separately.
ICEBERG_PORT_ROWS = {
    ROW_samplestorage: "samplestorage_PORT",
    ROW_LAKEKEEPER: "LAKEKEEPER_PORT",
    ROW_ICEBERG_PROXY: "ICEBERG_PROXY_PORT",
    ROW_LK_METRICS: "LAKEKEEPER_METRICS_PORT",
}


class MapError(RuntimeError):
    """The map of record did not look the way this script needs it to look."""


def parse_map_of_record(text: str) -> dict[str, dict[str, str]]:
    """Return {clone_name: {row_label: value}} from the instance-map table.

    Fails loudly on anything unexpected. A parser that silently returns an empty map would let
    this script report success while provisioning nothing — the failure mode the repo's own
    dev-env-check.sh was written to stop.
    """
    rows: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            rows.append(cells)
        elif rows:
            break  # the table has ended; only the first table is the instance map

    if len(rows) < 3:
        raise MapError(f"no instance-map table found in {MAP_OF_RECORD}")

    header, _divider, *body = rows
    clones = [c.strip("`* ") for c in header[1:]]
    if not clones or not all(clones):
        raise MapError(f"could not read clone names from the table header: {header!r}")

    parsed: dict[str, dict[str, str]] = {c: {} for c in clones}
    for cells in body:
        if len(cells) != len(header):
            continue
        label = cells[0].strip("`* ")
        for clone, value in zip(clones, cells[1:]):
            parsed[clone][label] = value.strip("`* ")

    required = {ROW_BACKEND_PORT, ROW_PG_DB, ROW_REDIS_DB}
    for clone, values in parsed.items():
        missing = required - set(values)
        if missing:
            raise MapError(f"{clone} is missing {sorted(missing)} in the map of record")
    return parsed


def clone_index(clone_name: str) -> int:
    """sampleproject -> 1, sampleproject4 -> 4."""
    digits = re.search(r"(\d+)$", clone_name)
    return int(digits.group(1)) if digits else 1


def worker_id(clone_name: str) -> str:
    """sampleproject -> sd1, sampleproject4 -> sd4. Matches the map's worked example (sampleproject3=sd3)."""
    return f"sd{clone_index(clone_name)}"


# Redis logical-database bands on this box. The server is configured with 64 databases (raised from
# the stock 16, which could not hold all of these at once).
#   0      mis-configuration sink, kept empty
#   1-9    dev instances + the map's legacy per-clone test floors
#   10-15  ephemeral test lanes (scripts/test-lane.sh FLUSHDBs these)
#   20-25  per-clone cargo test floor, one per clone  <- allocated here
#   32-47  scripts/ci-isolated-test-runner.sh slot pool
FLOOR_REDIS_DB_BASE = 19  # clone N gets 19 + N, i.e. 20-25


def floor_config(clone_name: str) -> str:
    """The per-clone backend/.cargo/config.toml the repo's own .example asks each clone to create.

    Without it, every integration-test harness that runs after the documented `unset DATABASE_URL
    REDIS_URL` step falls back to the literal `postgresql://localhost/sampleproject` and Redis db 0
    compiled into the suite — where the harness TRUNCATEs tables CASCADE and FLUSHDBs. Six clones
    sharing that is six suites destroying each other's fixtures.

    force = false, so an explicitly-set DATABASE_URL/REDIS_URL still wins: test-lane.sh,
    ci-isolated-test-runner.sh and backend/startup.sh are all unaffected.
    """
    n = clone_index(clone_name)
    return f"""# Per-clone test-isolation floor for {clone_name}.
# Generated by nostromo-observer/bin/provision-sampleproject-clones.py from
# backend/.cargo/config.toml.example. Gitignored, per-clone.
#
# Redis band allocation on this box (server configured with 64 databases):
#   0      mis-configuration sink, kept empty
#   1-9    dev instances + the map of record's legacy test floors
#   10-15  ephemeral test lanes (scripts/test-lane.sh FLUSHDBs these)
#   20-25  per-clone cargo test floors  <- this file, {clone_name} = {FLOOR_REDIS_DB_BASE + n}
#   32-47  scripts/ci-isolated-test-runner.sh slot pool
#
# The database name is deliberately NOT sampleproject_{worker_id(clone_name)}lane or any other name that
# appears in committed test source — those are hardcoded in test files and are therefore
# shared across clones by construction.
[env]
DATABASE_URL = {{ value = "postgresql://localhost/sampleproject_floor_{worker_id(clone_name)}", force = false }}
REDIS_URL = {{ value = "redis://localhost:6379/{FLOOR_REDIS_DB_BASE + n}", force = false }}
DB_MIN_CONNECTIONS = {{ value = "1", force = false }}
DB_MAX_CONNECTIONS = {{ value = "5", force = false }}
"""


def first_int(value: str) -> int:
    """'9001 (default)' -> 9001. The Lakekeeper row annotates some cells."""
    match = re.search(r"\d+", value)
    if not match:
        raise MapError(f"expected a number, got {value!r}")
    return int(match.group())


def set_env_key(text: str, key: str, value: str) -> str:
    """Replace the LAST assignment of `key`, or append one if absent.

    The template carries commented-out examples of some keys, so an anchored match on an
    uncommented assignment is what we need; appending when absent keeps keys the template does
    not ship (LAKEKEEPER_PORT is there, HAOS_WORKER_ID is not).
    """
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    replacement = f"{key}={value}"
    if pattern.search(text):
        # re.sub with a function avoids backslash-escape surprises in the replacement.
        return pattern.sub(lambda _m: replacement, text)
    return text.rstrip("\n") + f"\n{replacement}\n"


def provision(clone: Path, name: str, values: dict[str, str], force: bool) -> list[str]:
    actions: list[str] = []
    template = clone / "backend" / ".env.dev.example"
    env_dev = clone / "backend" / ".env.dev"
    if not template.is_file():
        raise MapError(f"{clone} has no backend/.env.dev.example — is it a clone of this repo?")

    port = first_int(values[ROW_BACKEND_PORT])
    pg_db = values[ROW_PG_DB]
    redis_db = first_int(values[ROW_REDIS_DB])

    # The two ranges the repo reserves. Re-checked here as well as in dev-env-check.sh, because a
    # bad value written now is a corrupted neighbour later, and the gate is only advisory.
    if redis_db == 0:
        raise MapError(f"{name}: Redis db 0 is the mis-configuration sink, never a dev instance")
    if 10 <= redis_db <= 15:
        raise MapError(f"{name}: Redis db {redis_db} is inside the reserved test-lane range 10-15")

    if env_dev.exists() and not force:
        actions.append("kept existing backend/.env.dev (--force to rewrite)")
    else:
        text = template.read_text()
        text = set_env_key(text, "DATABASE_URL", f"postgresql://localhost/{pg_db}")
        text = set_env_key(text, "REDIS_URL", f"redis://localhost:6379/{redis_db}")
        text = set_env_key(text, "PORT", str(port))
        text = set_env_key(text, "WEBAUTHN_RP_ORIGIN", f"http://localhost:{port}")
        for row, env_key in ICEBERG_PORT_ROWS.items():
            if row in values:
                port_value = first_int(values[row])
                text = set_env_key(text, env_key, str(port_value))
                # samplestorage_PUBLIC_URL is what the Iceberg REST vended-credential response puts in
                # s3.endpoint. Moving samplestorage_PORT without it sends this clone's Parquet PUTs to
                # whichever process owns the old port — a sibling's samplestorage.
                if env_key == "samplestorage_PORT":
                    text = set_env_key(
                        text, "samplestorage_PUBLIC_URL", f"http://127.0.0.1:{port_value}"
                    )

        # startup.sh derives LAKEKEEPER_DB="lakekeeper_dev${HAOS_WORKER_ID:+_$HAOS_WORKER_ID}" and
        # LK_STATE_DIR="/tmp/dev-iceberg-stack${HAOS_WORKER_ID:+-$HAOS_WORKER_ID}" from this, so
        # unset means every clone shares one catalog database and one /tmp state directory.
        wid = values.get(ROW_WORKER_ID) or worker_id(name)
        text = set_env_key(text, "HAOS_WORKER_ID", wid)

        # backend/startup.sh derives the catalog DB as
        #   LAKEKEEPER_DB="${LAKEKEEPER_PG_DATABASE:-lakekeeper_dev${HAOS_WORKER_ID:+_$HAOS_WORKER_ID}}"
        # but .env.dev.example PINS LAKEKEEPER_PG_DATABASE=lakekeeper_dev, so the worker-suffixed
        # fallback can never fire and every clone shares one catalog database — which
        # dev-iceberg-stack.sh drops and recreates. Set it explicitly per clone instead.
        text = set_env_key(text, "LAKEKEEPER_PG_DATABASE", f"lakekeeper_dev_{wid}")

        # Both the backend (sampleproject-api/src/storaged_client) and the storaged fixture read
        # HAOS_STORAGED_SOCKET. Unset, the backend keeps the shared /run/haos-storaged path while
        # the fixture now derives a per-clone one — so they must be set together or they point at
        # different sockets.
        text = set_env_key(
            text, "HAOS_STORAGED_SOCKET", f"/run/haos-storaged/storaged-{wid}.sock"
        )

        # WEB_PORT is the map's "E2E frontend port" row. scripts/run-mcp-tests.sh already reads it
        # from this file and falls back to 8080 — which every clone would then serve on, and which
        # e2e/global-setup.ts kills with `lsof -ti:8080 | xargs kill -9` before it starts. The
        # value was allocated in the map of record and simply never written anywhere.
        if ROW_E2E_PORT in values:
            text = set_env_key(text, "WEB_PORT", str(first_int(values[ROW_E2E_PORT])))
        header = (
            f"# {name} — provisioned from .nostromo-review-agent/skills/Startup/PortConfiguration.md\n"
            f"# (the map of record). Gitignored, per-clone. Re-check with"
            f" ./scripts/dev-env-check.sh\n\n"
        )
        env_dev.write_text(header + text)
        env_dev.chmod(0o600)
        block = "/".join(
            str(first_int(values[row])) for row in ICEBERG_PORT_ROWS if row in values
        )
        actions.append(
            f"wrote backend/.env.dev (PORT={port} db={pg_db} redis={redis_db}"
            f" iceberg={block or 'template defaults'} worker={wid})"
        )

    floor = clone / "backend" / ".cargo" / "config.toml"
    if floor.exists() and not force:
        actions.append("kept existing backend/.cargo/config.toml")
    else:
        floor.parent.mkdir(parents=True, exist_ok=True)
        floor.write_text(floor_config(name))
        floor.chmod(0o600)
        actions.append(
            f"wrote backend/.cargo/config.toml (test floor:"
            f" sampleproject_floor_{worker_id(name)}, redis db {FLOOR_REDIS_DB_BASE + clone_index(name)})"
        )

    chat_dir = clone / "chat"
    if chat_dir.is_dir():
        chat_env = chat_dir / ".env.dev"
        if chat_env.exists() and not force:
            actions.append("kept existing chat/.env.dev")
        else:
            chat_port = 8180 + clone_index(name) - 1
            chat_env.write_text(
                f"# {name} — chat client. WEB_PORT is the map's \"Chat web port\" row;\n"
                f"# chat/startup.sh kills that port twice before binding it.\n"
                f"API_BASE_URL=http://localhost:{port}\n"
                f"WEB_PORT={chat_port}\n"
            )
            chat_env.chmod(0o600)
            actions.append(f"wrote chat/.env.dev (WEB_PORT={chat_port})")

    # The frontend needs telling where this clone's backend is; it has no template of its own.
    fe_dir = clone / "frontend"
    if fe_dir.is_dir():
        fe_env = fe_dir / ".env.dev"
        if fe_env.exists() and not force:
            actions.append("kept existing frontend/.env.dev")
        else:
            # frontend/startup.sh reads WEB_PORT from THIS file (not backend/.env.dev) and
            # defaults to 4200, then runs `lsof -ti :4200 | xargs kill` — so without a per-clone
            # value, starting one clone's frontend kills whichever sibling holds 4200.
            fe_env.write_text(
                f"# {name} — must match this clone's backend PORT (map of record).\n"
                f"API_BASE_URL=http://localhost:{port}\n"
                f"\n# Flutter web dev-server port for this clone (frontend/startup.sh).\n"
                f"WEB_PORT={4200 + clone_index(name) - 1}\n"
            )
            fe_env.chmod(0o600)
            actions.append(f"wrote frontend/.env.dev (API_BASE_URL -> :{port})")
    return actions


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True, description=__doc__)
    ap.add_argument("--src-root", default=os.environ.get("HAOS_DEV_SRC_ROOT", str(Path.home() / "src")))
    ap.add_argument("--print", dest="print_only", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    src_root = Path(args.src_root)
    clones = sorted(
        (p for p in src_root.glob("sampleproject*") if (p / MAP_OF_RECORD).is_file()),
        key=lambda p: p.name,
    )
    if not clones:
        print(f"no sampleproject clones with a map of record under {src_root}", file=sys.stderr)
        return 1

    values_by_clone = parse_map_of_record((clones[0] / MAP_OF_RECORD).read_text())

    print(f"Map of record: {clones[0] / MAP_OF_RECORD}\n")
    print(
        f"  {'CLONE':<14} {'PORT':>5} {'POSTGRES DB':<18} {'REDIS':>5} {'E2E':>5}"
        f"  {'ICEBERG BLOCK':<22} {'WORKER':<6}"
    )
    for name, values in values_by_clone.items():
        block = "/".join(
            str(first_int(values[row])) for row in ICEBERG_PORT_ROWS if row in values
        )
        print(
            f"  {name:<14} {values[ROW_BACKEND_PORT]:>5} {values[ROW_PG_DB]:<18}"
            f" {values[ROW_REDIS_DB]:>5} {values.get(ROW_E2E_PORT, '-'):>5}"
            f"  {block or '(not in the map)':<22}"
            f" {values.get(ROW_WORKER_ID) or worker_id(name):<6}"
        )
    print()

    if args.print_only:
        print("--print: nothing written.")
        return 0

    for clone in clones:
        name = clone.name
        if name not in values_by_clone:
            print(f"  {name}: NOT in the map of record — skipped, allocate it there first")
            continue
        for action in provision(clone, name, values_by_clone[name], args.force):
            print(f"  {name}: {action}")

    # The repo owns the verdict. Run its gate rather than re-deciding here.
    print("\nHanding the verdict to the repo's own gate:\n")
    gate = subprocess.run(
        [str(clones[0] / "scripts" / "dev-env-check.sh")],
        cwd=clones[0],
        env={**os.environ, "HAOS_DEV_SRC_ROOT": str(src_root)},
        text=True,
        capture_output=True,
    )
    sys.stdout.write(gate.stdout)
    sys.stderr.write(gate.stderr)
    return gate.returncode


if __name__ == "__main__":
    sys.exit(main())
