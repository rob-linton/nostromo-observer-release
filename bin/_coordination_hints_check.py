import json, datetime, sys
p = sys.argv[1] if len(sys.argv) > 1 else "reports/orchestrator/coordination-hints.json"
try:
    d = json.load(open(p))
except Exception as e:
    print(f"hints file does not parse: {e}"); sys.exit(1)
if not d:
    print("VACUOUS: hints file is empty — /tick will apply no biases"); sys.exit(1)
# EXPIRY IS PART OF THE CHECK. Until 2026-08-02 this file only asserted that
# `valid_until` PARSES, never that it is still in the future -- so a fixture whose
# entries all expired in 2019 printed "2 entries, 0 unparseable" and exited 0 =
# MET. /tick is required by .nostromo-review-agent/commands/tick.md to drop expired entries, so a
# wholly-expired file means /tick applies NO biases while this gate reports the
# channel healthy. That is the same inert-channel defect this check was written to
# catch, one field along: the file existed, parsed, was timestamped, and carried
# nothing.
now = datetime.datetime.now().astimezone()
bad, expired = [], []
for k, v in d.items():
    s = (v or {}).get('valid_until', '')
    try:
        vu = datetime.datetime.fromisoformat(s)
    except Exception:
        bad.append(f"{k[:8]}={s!r}")
        continue
    if vu.tzinfo is None:
        vu = vu.replace(tzinfo=now.tzinfo)
    if vu <= now:
        expired.append(f"{k[:8]} expired {str(vu)[:19]}")

live = len(d) - len(bad) - len(expired)
print(f"hints: {len(d)} entries, {live} LIVE, {len(expired)} expired, {len(bad)} unparseable"
      + (f" -> {', '.join(bad)}" if bad else "")
      + (f" | {', '.join(expired)}" if expired else ""))
if bad:
    sys.exit(1)
if live == 0:
    print("VACUOUS: every entry has expired — /tick will drop them all and apply no biases.")
    sys.exit(1)
sys.exit(0)
