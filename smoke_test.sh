#!/bin/sh
set -e
BASE="${HTTP_BASE:-http://127.0.0.1:8000}"
HTTPS_BASE="${HTTPS_BASE:-https://192.168.64.2}"
USER="${AUTH_USER:-admin}"
PASS="${AUTH_PASS:-}"
COOKIE_JAR="/tmp/studio_cookies.$$"
FAIL=0

trap 'rm -f "$COOKIE_JAR"' EXIT

pass() { echo "   OK $*"; }
fail() { echo "   FAIL $*"; FAIL=1; }

echo "0) Syntax check (py_compile)..."
python3 -m py_compile app.py system_metrics.py storage.py && pass "py_compile"

echo "0b) JS syntax check..."
if command -v node >/dev/null 2>&1; then
  node --check static/app.js && pass "node --check static/app.js" || fail "JS syntax error"
else
  echo "   SKIP (node not installed)"
fi

echo "0c) Frontend DOM & static/app.js contract check..."
python3 - <<'PY' || FAIL=1
import sys

html = open("static/index.html", encoding="utf-8").read()
js = open("static/app.js", encoding="utf-8").read()

errors = []
if "</main>" not in html:
    errors.append("missing </main> in static/index.html")
else:
    inside_main = html.split("</main>", 1)[0]
    for tid in ("log-content", "audit-panel", "maint-panel", "cfg-content"):
        if f'id="{tid}"' not in inside_main:
            errors.append(f"#{tid} is not inside <main>")

for req_id in ("cfg-form", "audit-clear", "audit-status", "audit-action",
               "cfg-mem", "cfg-disk", "cfg-webhook", "cfg-cd", "cfg-save"):
    if f'id="{req_id}"' not in html:
        errors.append(f"missing id='{req_id}' in static/index.html")

if 'onclick="' in js:
    errors.append("inline onclick= found in static/app.js")

fetch_pos = js.find("window.fetch =")
refresh_pos = js.find("\nrefresh();")
if fetch_pos == -1:
    errors.append("missing window.fetch wrapper in static/app.js")
elif refresh_pos != -1 and fetch_pos > refresh_pos:
    errors.append("window.fetch wrapper declared after initial refresh()")

if errors:
    for e in errors:
        print(f"   FAIL {e}")
    sys.exit(1)
print("   OK frontend DOM & JS contracts")
PY

echo "0d) Backend module contract check..."
python3 - <<'PY' || FAIL=1
import inspect
import sys
import storage
import system_metrics

errors = []
if not hasattr(system_metrics, "validate_webhook_url"):
    errors.append("system_metrics.validate_webhook_url missing")
if not hasattr(system_metrics, "get_process_comm"):
    errors.append("system_metrics.get_process_comm missing")

for key in ("webhook_url", "webhook_cooldown_sec"):
    if key not in getattr(storage, "DEFAULT_SETTINGS", {}):
        errors.append(f"storage.DEFAULT_SETTINGS missing '{key}'")

save_sig = inspect.signature(storage.save_settings)
if len(save_sig.parameters) < 1:
    errors.append("storage.save_settings takes no arguments")
elif len(save_sig.parameters) != 1 and not any(
    p.default is not inspect.Parameter.empty for p in list(save_sig.parameters.values())[1:]
):
    errors.append(f"storage.save_settings signature incompatible with save_settings(dict): {save_sig}")

audit_sig = inspect.signature(storage.get_audit_logs)
for p in ("limit", "action", "status"):
    if p not in audit_sig.parameters:
        errors.append(f"storage.get_audit_logs missing param '{p}'")

if errors:
    for e in errors:
        print(f"   FAIL {e}")
    sys.exit(1)
print("   OK backend module contracts")
PY

echo "1) Checking /healthz (HTTP local)..."
curl -sf "$BASE/healthz" | grep -q '"ok"' && pass "/healthz local" || fail "/healthz local"

echo "2) Checking /healthz (HTTPS via Caddy)..."
curl -ksf "$HTTPS_BASE/healthz" | grep -q '"ok"' && pass "/healthz HTTPS" || fail "/healthz HTTPS"

echo "3) Checking 401 without auth..."
CODE=$(curl -ks -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/stats")
[ "$CODE" = "401" ] && pass "(401)" || fail "expected 401 got $CODE"

if [ -n "$PASS" ]; then
  echo "4) Checking authenticated endpoints via HTTPS..."
  for ep in /api/stats /api/network /api/audit "/api/audit?status=ok&action=auth:login&limit=10" /api/maintenance /api/settings "/api/export?type=metrics" "/api/config?file=hosts"; do
    CODE=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "$HTTPS_BASE$ep")
    [ "$CODE" = "200" ] && pass "$ep (200)" || fail "$ep ($CODE)"
  done

  echo "5) Checking session cookie login & logout..."
  rm -f "$COOKIE_JAR"
  LOGIN_CODE=$(curl -ks -c "$COOKIE_JAR" -H "Content-Type: application/json" \
    -d "{\"username\":\"$USER\",\"password\":\"$PASS\"}" \
    -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/login")
  [ "$LOGIN_CODE" = "200" ] && pass "login (200)" || fail "login ($LOGIN_CODE)"

  S_CODE=$(curl -ks -b "$COOKIE_JAR" -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/stats")
  [ "$S_CODE" = "200" ] && pass "cookie session (200)" || fail "cookie session ($S_CODE)"

  LO_CODE=$(curl -ks -b "$COOKIE_JAR" -c "$COOKIE_JAR" -X POST -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/logout")
  [ "$LO_CODE" = "200" ] && pass "logout (200)" || fail "logout ($LO_CODE)"

  AFTER_LO=$(curl -ks -b "$COOKIE_JAR" -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/stats")
  [ "$AFTER_LO" = "401" ] && pass "post-logout rejected (401)" || fail "post-logout expected 401 got $AFTER_LO"
  rm -f "$COOKIE_JAR"

  echo "6) Checking invalid config allowlist (400)..."
  BAD_CODE=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/config?file=invalid")
  [ "$BAD_CODE" = "400" ] && pass "(400)" || fail "invalid config ($BAD_CODE)"

  echo "7) Checking CSV export & formula injection guard..."
  CSV_OUT=$(curl -ks -u "$USER:$PASS" "$HTTPS_BASE/api/export?type=audit")
  echo "$CSV_OUT" | grep -q "^time,actor,action,target,status,detail" && pass "CSV header" || fail "CSV header"
  if echo "$CSV_OUT" | grep -qE ',[[:space:]]*(=|\+|-|@)'; then
    fail "raw formula cell detected"
  else
    pass "no raw formula cells"
  fi

  echo "8) Checking non-dict JSON body guards (expect 400, not 500)..."
  for ep in /api/settings /api/service /api/process/kill; do
    CODE=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
      -d '[]' -o /dev/null -w "%{http_code}" "$HTTPS_BASE$ep")
    [ "$CODE" = "400" ] && pass "POST $ep [] -> 400" || fail "POST $ep [] expected 400 got $CODE"
  done

  echo "9) Checking invalid input type & bool PID guards..."
  SVC_ARR=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
    -d '{"name":["sshd"],"action":"start"}' -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/service")
  [ "$SVC_ARR" = "400" ] && pass "POST /api/service array name -> 400" || fail "POST /api/service array name got $SVC_ARR"

  KILL_BOOL=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
    -d '{"pid":true}' -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/process/kill")
  case "$KILL_BOOL" in
    400|403) pass "POST /api/process/kill bool pid -> $KILL_BOOL" ;;
    *) fail "POST /api/process/kill bool pid got $KILL_BOOL" ;;
  esac

  echo "10) Checking webhook URL validation (expect 400)..."
  BAD_WH=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
    -d '{"webhook_url":"javascript:alert(1)"}' -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/settings")
  [ "$BAD_WH" = "400" ] && pass "POST /api/settings bad webhook -> 400" || fail "POST /api/settings bad webhook got $BAD_WH"

  echo "11) Checking /api/backup integrity & secret redaction..."
  BK=$(curl -ks -u "$USER:$PASS" "$HTTPS_BASE/api/backup")
  if echo "$BK" | grep -q '"errors"'; then
    fail "/api/backup contains file read errors"
  else
    pass "/api/backup no read errors"
  fi
  if [ "${#PASS}" -ge 4 ] && echo "$BK" | grep -qF "$PASS"; then
    fail "/api/backup leaked AUTH_PASS!"
  else
    pass "/api/backup secret redacted"
  fi
else
  echo "4-11) Skipping auth checks (set AUTH_PASS to test)"
fi

if [ "$FAIL" -ne 0 ]; then
  echo "Smoke tests FAILED."
  exit 1
fi
echo "All smoke tests passed."

if [ -n "$PASS" ]; then
  echo "12) Checking wrong-password login returns 401 (not 500)..."
  BAD_LOGIN=$(curl -ks -H "Content-Type: application/json" \
    -d "{\"username\":\"$USER\",\"password\":\"__wrong_pw_test__\"}" \
    -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/login")
  case "$BAD_LOGIN" in
    401|429) echo "   OK wrong login -> $BAD_LOGIN" ;;
    *) echo "   FAIL wrong login expected 401/429 got $BAD_LOGIN"; exit 1 ;;
  esac

  echo "13) Checking logout Set-Cookie includes Secure flag..."
  LO_HDR=$(curl -ks -D - -o /dev/null -X POST "$HTTPS_BASE/api/logout")
  echo "$LO_HDR" | grep -iq '^set-cookie:.*studio_session=.*secure' \
    && echo "   OK logout cookie has Secure" \
    || { echo "   FAIL logout cookie missing Secure"; exit 1; }

  echo "14) Checking valid POST /api/settings round-trip (restores original)..."
  ORIG_CFG=$(curl -ks -u "$USER:$PASS" "$HTTPS_BASE/api/settings")
  SAVE_CODE=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
    -d '{"mem_alert_pct":85,"disk_alert_pct":85,"webhook_url":"https://example.com/hook","webhook_cooldown_sec":300}' \
    -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/settings")
  [ "$SAVE_CODE" = "200" ] || { echo "   FAIL valid POST /api/settings got $SAVE_CODE"; exit 1; }
  READ_BACK=$(curl -ks -u "$USER:$PASS" "$HTTPS_BASE/api/settings")
  echo "$READ_BACK" | grep -q '"webhook_url": "https://example.com/hook"' || echo "$READ_BACK" | grep -q '"webhook_url":"https://example.com/hook"' \
    && echo "   OK webhook_url persisted" \
    || { echo "   FAIL webhook_url not persisted: $READ_BACK"; exit 1; }
  echo "$READ_BACK" | grep -qE '"webhook_cooldown_sec":[[:space:]]*300' \
    && echo "   OK webhook_cooldown_sec=300 (not clamped to 99)" \
    || { echo "   FAIL webhook_cooldown_sec clamped: $READ_BACK"; exit 1; }
  # restore original settings
  curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" -d "$ORIG_CFG" -o /dev/null "$HTTPS_BASE/api/settings"
  echo "   OK restored original settings"
fi

if [ -n "$PASS" ]; then
  echo "15) Checking webhook SSRF guard (169.254.169.254 -> 400)..."
  SSRF_CODE=$(curl -ks -u "$USER:$PASS" -X POST -H "Content-Type: application/json" \
    -d '{"webhook_url":"http://169.254.169.254/latest/meta-data"}' \
    -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/settings")
  [ "$SSRF_CODE" = "400" ] && echo "   OK SSRF blocked (400)" || { echo "   FAIL SSRF expected 400 got $SSRF_CODE"; exit 1; }
fi

if [ -n "$PASS" ]; then
  echo "16) Checking /api/metrics/history (1h -> 200, invalid -> 400)..."
  H_OK=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/metrics/history?range=1h")
  [ "$H_OK" = "200" ] && echo "   OK /api/metrics/history?range=1h (200)" || { echo "   FAIL history 1h got $H_OK"; exit 1; }
  H_BAD=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "$HTTPS_BASE/api/metrics/history?range=999d")
  [ "$H_BAD" = "400" ] && echo "   OK invalid range blocked (400)" || { echo "   FAIL invalid range expected 400 got $H_BAD"; exit 1; }
fi

if [ -n "$PASS" ]; then
  echo "17) Checking /api/storage (200 + mounts list)..."
  S_BODY=$(curl -ks -u "$USER:$PASS" -w "\n%{http_code}" "$HTTPS_BASE/api/storage")
  S_CODE=$(echo "$S_BODY" | tail -n 1)
  [ "$S_CODE" = "200" ] && echo "$S_BODY" | grep -q '"mounts"'     && echo "   OK /api/storage (200)"     || { echo "   FAIL /api/storage got $S_CODE"; exit 1; }
fi

if [ -n "$PASS" ]; then
  echo "18) Checking /api/cron (200 + crontabs list)..."
  C_BODY=$(curl -ks -u "$USER:$PASS" -w "\n%{http_code}" "$HTTPS_BASE/api/cron")
  C_CODE=$(echo "$C_BODY" | tail -n 1)
  [ "$C_CODE" = "200" ] && echo "$C_BODY" | grep -q '"crontabs"'     && echo "   OK /api/cron (200)"     || { echo "   FAIL /api/cron got $C_CODE"; exit 1; }
fi

if [ -n "$PASS" ]; then
  echo "19) Checking /api/security (200 + tls/sessions keys)..."
  SEC_BODY=$(curl -ks -u "$USER:$PASS" -w "\n%{http_code}" "$HTTPS_BASE/api/security")
  SEC_CODE=$(echo "$SEC_BODY" | tail -n 1)
  [ "$SEC_CODE" = "200" ] && echo "$SEC_BODY" | grep -q '"sessions"' && echo "$SEC_BODY" | grep -q '"tls"'     && echo "   OK /api/security (200)"     || { echo "   FAIL /api/security got $SEC_CODE"; exit 1; }
fi
