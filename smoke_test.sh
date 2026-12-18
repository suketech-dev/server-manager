#!/bin/sh
set -e
BASE="http://127.0.0.1:8000"
USER="${AUTH_USER:-admin}"
PASS="${AUTH_PASS:-}"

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
else
  echo "4) Skipping auth endpoint check (set AUTH_PASS to test)"
fi
echo "All smoke tests passed."
