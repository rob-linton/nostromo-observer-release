#!/usr/bin/env bash
printf "%s\n" 'Account transfer is disabled in this review.' >&2
return 78 2>/dev/null || exit 78

# NOSTROMO credential guard — save/restore the account OAuth token WITHOUT ever
# printing/echoing/committing its contents. LOCAL file ops only.
#   snapshot        : refresh the backup from the live operator2 creds IF live is
#                     valid (accessToken+refreshToken, or an unexpired long-lived token file) AND changed.
#   status          : backup age + whether live==backup (by hash) + refresh expiry. No values.
#   restore         : copy backup -> operator2 live creds (0600). Last resort (auth broken).
#                     Refused while the live file is an unexpired long-lived token file.
# Selftest: python3 bin/nostromo-credguard-selftest.py (throwaway HOME, fake tokens only).
#   restore-flagxo  : copy backup -> /home/reviewer live creds (sudo, chown flagxo, 0600).
set -euo pipefail
LIVE="$HOME/.nostromo-review-agent/.review-fixture.json"
BK="$HOME/.observer-term-review/nostromo-cred-backup.json"
FLAGXO="/home/reviewer/.nostromo-review-agent/.review-fixture.json"
# The path is passed as argv, NOT interpolated into the python source: a path
# containing a quote would otherwise break out of the string literal. Both call
# sites pass fixed constants today, so this is defence against a future caller,
# not a live bug.
# valid: a browser login (accessToken + refreshToken), OR a long-lived token file (operator, 23 Dec
# 2026): accessToken, no refreshToken, scopes holding user:inference and an expiresAt still ahead.
valid() { python3 -c "import json,sys,time;d=json.load(open(sys.argv[1]));o=d.get('claudeAiOauth',{});ll=bool(o.get('accessToken')) and not o.get('refreshToken') and 'user:inference' in (o.get('scopes') or []) and float(o.get('expiresAt') or 0)>time.time()*1000;sys.exit(0 if (o.get('accessToken') and o.get('refreshToken')) or ll else 1)" "$1" 2>/dev/null; }
# long_lived: the file is an unexpired long-lived token file (as above). A restore never writes a
# browser login over one: the long-lived token outlives every browser login.
long_lived() { python3 -c "import json,sys,time;d=json.load(open(sys.argv[1]));o=d.get('claudeAiOauth',{});sys.exit(0 if o.get('accessToken') and not o.get('refreshToken') and 'user:inference' in (o.get('scopes') or []) and float(o.get('expiresAt') or 0)>time.time()*1000 else 1)" "$1" 2>/dev/null; }
case "${1:-status}" in
  snapshot)
    [ -f "$LIVE" ] || { echo "credguard: no live creds — skip"; exit 0; }
    if ! valid "$LIVE"; then echo "credguard: live creds invalid — NOT snapshotting (kept last good backup)"; exit 0; fi
    if [ -f "$BK" ] && cmp -s "$LIVE" "$BK"; then echo "credguard: snapshot unchanged"; exit 0; fi
    install -m 600 "$LIVE" "$BK"; echo "credguard: snapshot UPDATED ($(date +%H:%M:%S))"
    ;;
  status)
    if [ -f "$BK" ]; then
      age=$(( ($(date +%s) - $(stat -c%Y "$BK")) / 60 ))
      same=no; { [ -f "$LIVE" ] && cmp -s "$LIVE" "$BK"; } && same=yes
      echo "credguard: backup present (age ${age}m), live==backup: $same"
    else echo "credguard: NO BACKUP"; fi
    [ -f "$LIVE" ] && valid "$LIVE" && echo "credguard: live creds valid" || echo "credguard: live creds INVALID/missing"
    ;;
  restore)
    [ -f "$BK" ] || { echo "credguard: no backup to restore"; exit 1; }
    valid "$BK" || { echo "credguard: backup invalid — refusing restore"; exit 1; }
    if [ -f "$LIVE" ] && long_lived "$LIVE"; then
      echo "credguard: live creds are an unexpired long-lived token — refusing to restore a backup over them"; exit 1
    fi
    install -m 600 "$BK" "$LIVE"; echo "credguard: RESTORED operator2 live creds from backup"
    ;;
  restore-flagxo)
    [ -f "$BK" ] || { echo "credguard: no backup to restore"; exit 1; }
    valid "$BK" || { echo "credguard: backup invalid — refusing restore"; exit 1; }
    sudo -n cp "$BK" "$FLAGXO" && sudo -n chown flagxo:flagxo "$FLAGXO" && sudo -n chmod 600 "$FLAGXO" \
      && echo "credguard: RESTORED flagxo live creds from backup" || { echo "credguard: flagxo restore failed (sudo?)"; exit 1; }
    ;;
  *) echo "usage: nostromo-credguard.sh {snapshot|status|restore|restore-flagxo}"; exit 2;;
esac
