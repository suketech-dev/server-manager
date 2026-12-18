#!/bin/sh
set -e
BASE="http://127.0.0.1:8000"
USER="${AUTH_USER:-admin}"
PASS="${AUTH_PASS:-}"
COOKIE_JAR="/tmp/studio_cookies.txt"

echo "0) Syntax check (py_compile)..."
python3 -m py_compile app.py system_metrics.py storage.py && echo "   OK"

echo "1) Checking /healthz (HTTP local)..."
curl -sf "$BASE/healthz" | grep -q '"ok"' && echo "   OK"

echo "2) Checking /healthz (HTTPS via Caddy)..."
curl -ksf "https://192.168.64.2/healthz" | grep -q '"ok"' && echo "   OK"

echo "3) Checking 401 without auth..."
CODE=$(curl -ks -o /dev/null -w "%{http_code}" "https://192.168.64.2/api/stats")
[ "$CODE" = "401" ] && echo "   OK (401)" || { echo "   FAIL ($CODE)"; exit 1; }

if [ -n "$PASS" ]; then
  echo "4) Checking authenticated endpoints via HTTPS..."
  for ep in /api/stats /api/network /api/audit /api/maintenance /api/settings "/api/export?type=metrics" "/api/config?file=hosts"; do
    CODE=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "https://192.168.64.2$ep")
    [ "$CODE" = "200" ] && echo "   OK $ep (200)" || { echo "   FAIL $ep ($CODE)"; exit 1; }
  done

  echo "5) Checking session cookie login..."
  rm -f "$COOKIE_JAR"
  LOGIN_CODE=$(curl -ks -c "$COOKIE_JAR" -H "Content-Type: application/json" \
    -d "{\"username\":\"$USER\",\"password\":\"$PASS\"}" \
    -o /dev/null -w "%{http_code}" "https://192.168.64.2/api/login")
  [ "$LOGIN_CODE" = "200" ] || { echo "   FAIL login ($LOGIN_CODE)"; exit 1; }
  S_CODE=$(curl -ks -b "$COOKIE_JAR" -o /dev/null -w "%{http_code}" "https://192.168.64.2/api/stats")
  [ "$S_CODE" = "200" ] && echo "   OK cookie session (200)" || { echo "   FAIL cookie session ($S_CODE)"; exit 1; }
  rm -f "$COOKIE_JAR"

  echo "6) Checking invalid config allowlist (400)..."
  BAD_CODE=$(curl -ks -u "$USER:$PASS" -o /dev/null -w "%{http_code}" "https://192.168.64.2/api/config?file=invalid")
  [ "$BAD_CODE" = "400" ] && echo "   OK (400)" || { echo "   FAIL ($BAD_CODE)"; exit 1; }

  echo "7) Checking CSV export & formula injection guard..."
  CSV_OUT=$(curl -ks -u "$USER:$PASS" "https://192.168.64.2/api/export?type=audit")
  echo "$CSV_OUT" | grep -q "^time,actor,action,target,status,detail" && echo "   OK header"
  if echo "$CSV_OUT" | grep -qE ',(=|\+|-|@)'; then
    echo "   FAIL formula cell detected"; exit 1
  else
    echo "   OK no raw formula cells"
  fi
else
  echo "4-7) Skipping auth checks (set AUTH_PASS to test)"
fi
echo "All smoke tests passed."
