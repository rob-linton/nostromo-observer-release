import json, datetime, sys
p = sys.argv[1] if len(sys.argv) > 1 else "reports/orchestrator/coordination-hints.json"
try:
    d = json.load(open(p))
except Exception as e:
    print(f"hints file does not parse: {e}"); sys.exit(1)
if not d:
    print("VACUOUS: hints file is empty — /tick will apply no biases"); sys.exit(1)
bad = []
for k, v in d.items():
    s = (v or {}).get('valid_until', '')
    try:
        datetime.datetime.fromisoformat(s)
    except Exception:
        bad.append(f"{k[:8]}={s!r}")
print(f"hints: {len(d)} entries, {len(bad)} unparseable" + (f" -> {', '.join(bad)}" if bad else ""))
sys.exit(1 if bad else 0)
