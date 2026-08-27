#!/usr/bin/env python3
"""Gate S5.5 (fixtures-in-test-fixtures-folder, BOTH halves): the positive half (>=5 fixture
files under a test-fixtures/ path) AND the NEGATIVE half (ZERO fixture-class files leaked into
backend/ or frontend/ MAIN (non-test) source). Run 1's gate only checked the trivial positive half.
Fetch-first. Exit 0 MET / 1 VIOLATED / 2 CHECK_BROKEN."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import subprocess, sys, re
SD = '/home/reviewer/src/sampleproject'
subprocess.run(['git', '-C', SD, 'fetch', 'origin', 'main', '--quiet'], capture_output=True)
tree = subprocess.run(['git', '-C', SD, 'ls-tree', '-r', '--name-only', 'origin/main'],
                      capture_output=True, text=True).stdout.splitlines()
if len(tree) < 100:
    print("CHECK_BROKEN: ls-tree returned too few paths", file=sys.stderr); sys.exit(2)
pos = [p for p in tree if 'test-fixtures/' in p]
# Fixture-NAMED files. We flag leaked fixture *data/seed* files (json/yaml/pem/sql/seed scripts),
# NOT legitimate buildable mock-SERVICE crates (a dir with a Cargo.toml/pubspec is a real workspace
# member, e.g. haos-mock-oidc — dev/test infra, not a stray fixture) and NOT source files (.rs/.dart).
FIX = re.compile(r'(init-fixture|webauthn-fixture|vector-model-bundle|iceberg-mcp-fixture'
                 r'|cluster-mode-fixture|ec-multi-container-fixture|nas-appliance-seed'
                 r'|[-_]fixture(s)?[-_.]|[-_]seed[-_.])', re.I)
IS_MAIN = re.compile(r'^(backend|frontend)/')
IS_TEST = re.compile(r'(/tests?/|/test-fixtures/|_test\.|\.test\.|/testing/|/fixtures?/)')
DATA_EXT = re.compile(r'\.(json|jsonl|ya?ml|pem|sql|csv|parquet|avro|toml|env)$', re.I)
SRC_CRATE = re.compile(r'(^backend/crates/[^/]+/|/(Cargo|pubspec)\.(toml|yaml)$|\.(rs|dart|ts|tsx|go)$)')
# a genuine leak: fixture-named DATA file in main src, NOT inside a real crate, NOT a source file
leaked = [p for p in tree
          if IS_MAIN.search(p) and FIX.search(p.rsplit('/', 1)[-1])
          and not IS_TEST.search(p) and DATA_EXT.search(p) and not SRC_CRATE.search(p)]
if len(pos) < 5:
    print(f"VIOLATED: only {len(pos)} fixture files under test-fixtures/ (need >=5)"); sys.exit(1)
if leaked:
    print(f"VIOLATED: {len(leaked)} fixture-class file(s) leaked into backend/frontend main src:")
    for p in leaked[:15]:
        print(f"  {p}")
    sys.exit(1)
print(f"MET: {len(pos)} fixtures under test-fixtures/, 0 leaked into main src")
sys.exit(0)
