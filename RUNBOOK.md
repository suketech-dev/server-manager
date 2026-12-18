# Operational Runbook: Alpine Server Studio

## When to Use
Use this runbook for routine maintenance, password rotation, webhook alert verification, backup checksum checks, troubleshooting `502`/`429` errors, or rolling back a release.

## Prerequisites
- SSH access to `codeos` (`root`)
- Project directory: `/root/workspace/server-manager`
- Logs: `/var/log/server-studio.err`, `/var/log/server-studio.log`
- Services: `server-studio` (Python Backend) and `caddy` (HTTPS Proxy)

## Standard Procedures

### 1. Health Check & Smoke Test

    rc-service server-studio status
    rc-service caddy status
    cd ~/workspace/server-manager
    eval $(grep '^export AUTH_' /etc/init.d/server-studio)
    ./smoke_test.sh

### 2. Configure & Verify Webhook Alerts
1. Save `webhook_url` (`https://` public/allowed host) and `webhook_cooldown_sec` (`30-86400`, default `300`) via `POST /api/settings`.
2. Confirm invalid/private/loopback URLs are rejected (`400`) and logged in `/api/audit?status=blocked`.
3. Inspect recent dispatch results in `/api/audit?action=webhook:alert`.

### 3. Rotate Admin Password (`AUTH_PASS`)
1. Update `export AUTH_PASS="..."` in `/etc/init.d/server-studio`.
2. Restart the service to apply and invalidate all existing sessions:

    rc-service server-studio restart

3. Run `./smoke_test.sh` to verify.

### 4. Backup Checksums & SQLite (`studio.db`) Restore
Verify backup JSON checksums and ensure `AUTH_PASS` is redacted:

    eval $(grep '^export AUTH_' /etc/init.d/server-studio)
    curl -ks -u "$AUTH_USER:$AUTH_PASS" "[https://192.168.64.2/api/backup](https://192.168.64.2/api/backup)" | python3 -m json.tool | head -n 40

SQLite backup:

    sqlite3 ~/workspace/server-manager/studio.db ".backup '/root/studio-backup.db'"

SQLite restore:

    rc-service server-studio stop
    cp /root/studio-backup.db ~/workspace/server-manager/studio.db
    rm -f ~/workspace/server-manager/studio.db-wal ~/workspace/server-manager/studio.db-shm
    rc-service server-studio start

## Troubleshooting

### Symptom A: `502 Bad Gateway`
1. Check syntax and backend logs:

    cd ~/workspace/server-manager
    python3 -m py_compile app.py system_metrics.py storage.py
    tail -n 30 /var/log/server-studio.err

2. Restart and test backend directly:

    rc-service server-studio restart && sleep 1
    curl -s [http://127.0.0.1:8000/healthz](http://127.0.0.1:8000/healthz)

### Symptom B: `429 Too Many Requests`
Wait 5 minutes or clear the in-memory rate limiter immediately:

    rc-service server-studio restart

### Symptom C: Webhook Alerts Not Firing
1. Verify `webhook_url` uses `https://` and resolves to a non-private IP.
2. Check whether the alert key is still inside `webhook_cooldown_sec`.
3. Check `GET /api/audit?action=webhook:alert&limit=20` for HTTP errors or timeouts.

### Symptom D: HTTPS Unreachable
Validate and restart Caddy:

    caddy validate --config /etc/caddy/Caddyfile
    rc-service caddy restart

## Rollback Procedure

    cd ~/workspace/server-manager
    git checkout v2.4.0
    python3 -m py_compile app.py system_metrics.py storage.py
    rc-service server-studio restart && sleep 1
    eval $(grep '^export AUTH_' /etc/init.d/server-studio)
    ./smoke_test.sh
