# Alpine Server Studio (`v3.0.0`)

Lightweight, zero-dependency server management console for **Alpine Linux** (Python 3 stdlib · SQLite WAL · Vanilla HTML/CSS/JS · OpenRC · Caddy HTTPS).

## Modules (11 Views via `#hash` SPA Routing)
- **Overview (`#overview`, `0`):** Live Load, RAM, Disk, OpenRC service health, Top Processes, and Network summary.
- **Compute (`#compute`):** Top Processes (with protected-PID guard & `SIGTERM`) and OpenRC service controls (`start` / `stop` / `restart`).
- **Network (`#network`):** Network interfaces (`ip addr`) and listening TCP/UDP ports (`ss`/`netstat`).
- **History (`#history`, `h`):** Pure SVG Metrics History & Trends (`1h` / `6h` / `24h`) with SQLite time-bucket downsampling, Min/Avg/Peak/Now stats, hover tooltips, and live alert threshold lines.
- **Storage (`#storage`, `s`):** Zero-subprocess mount points, disk usage, inode usage, filesystem type, and `rw`/`ro` badges via `/proc/mounts` + `os.statvfs()`.
- **Cron (`#cron`, `c`):** Read-only `/etc/crontabs/*` schedules, `/etc/periodic/*` scripts, and `crond` OpenRC status.
- **Security (`#security`, `x`):** Active TTY/SSH sessions (`who`), auth & rate-limit audit summary, firewall status (`nft`/`iptables` read-only), local Caddy TLS certificate expiry, and security posture checks.
- **Live Logs (`#logs`, `1` / `/`):** Allowlisted log tailing (`deque`) with live text filter.
- **Audit Trail (`#audit`, `2`):** Filterable security & action audit log with CSV export.
- **Maintenance (`#maint`, `3`):** Upgradable `apk` packages and directory disk usage breakdown.
- **Config & Alerts (`#config`, `4`):** Allowlisted config viewer, RAM/Disk alert thresholds, alert webhook with cooldown & **Test Webhook** button.

## Security Hardening
- Default loopback bind (`HOST=127.0.0.1:8000`) behind Caddy HTTPS reverse proxy.
- `HttpOnly; SameSite=Lax` session cookies with `TRUSTED_PROXIES`-aware `Secure` flag, UTF-8 constant-time `hmac.compare_digest()`, and per-IP auth rate limiting (`5` attempts / `300s`).
- Startup security warning if default `AUTH_PASS` is still active.
- Webhook SSRF guard blocking private/loopback/link-local/IPv4-mapped IPv6 addresses and HTTP redirects.
- Security headers (`Content-Security-Policy`, `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store`).
- `studio.db` (`WAL`/`SHM`) enforced at `0600` permissions, parameterized SQL queries, CSV formula-injection guard, and redacted `/api/backup`.

## Keyboard Shortcuts
`0` Home · `1–4` Console (`Logs`/`Audit`/`Maint`/`Config`) · `h` History · `s` Storage · `c` Cron · `x` Security · `/` Filter Logs · `r` Refresh Active View · `d` Light/Dark Theme · `?` Help

## Verification

    python3 -m py_compile app.py system_metrics.py storage.py
    ./smoke_test.sh

Covers syntax, DOM/JS & backend contracts, auth/session/logout, input validation, CSV guard, backup secret redaction, SSRF guard, and all API modules (`0)`–`19)`).
