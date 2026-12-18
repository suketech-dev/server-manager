# Operational Runbook: Alpine Server Studio

## When to Use
Use this runbook for routine maintenance, password rotation, troubleshooting `502`/`429` errors, or rolling back a release.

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

### 2. Rotate Admin Password (`AUTH_PASS`)
1. Update `export AUTH_PASS="..."` in `/etc/init.d/server-studio`.
2. Restart the service to apply and invalidate all existing sessions:

    rc-service server-studio restart

3. Run `./smoke_test.sh` to verify.

### 3. Backup & Restore SQLite (`studio.db`)
Backup:

    sqlite3 ~/workspace/server-manager/studio.db ".backup '/root/studio-backup.db'"

Restore:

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
    curl -s http://127.0.0.1:8000/healthz

### Symptom B: `429 Too Many Requests`
Wait 5 minutes or clear the in-memory rate limiter immediately:

    rc-service server-studio restart

### Symptom C: HTTPS Unreachable
Validate and restart Caddy:

    caddy validate --config /etc/caddy/Caddyfile
    rc-service caddy restart

## Rollback Procedure

    cd ~/workspace/server-manager
    git checkout v2.1.1
    python3 -m py_compile app.py system_metrics.py storage.py
    rc-service server-studio restart && sleep 1
    eval $(grep '^export AUTH_' /etc/init.d/server-studio)
    ./smoke_test.sh
