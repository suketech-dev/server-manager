# Alpine Server Studio (v2.5.0)

Lightweight, zero-dependency server management console for Alpine Linux (OpenRC) built with Python 3 Standard Library, SQLite, and Vanilla HTML/CSS/JS behind Caddy HTTPS Reverse Proxy.

## Features
- **Live System Telemetry:** Load Average, RAM, Disk, and persistent SQLite (`studio.db`) Sparklines.
- **Process & Service Control:** Manage OpenRC services (`start`/`stop`/`restart`) and terminate processes (`SIGTERM`) with protected system guards and event-delegated UI actions.
- **Network & Logs:** Interfaces, listening ports, and Live Log Viewer with real-time search filter.
- **Audit Trail & Filters (v2.5.0):** SQLite action audit log with status/action filters, debounced search, clear button, and inline detail view.
- **Maintenance & Alert Settings (v2.5.0):** APK update checker, disk breakdown, root cron viewer, configurable RAM/Disk thresholds, and webhook alerts with cooldown (`30–86400s`).
- **Read-Only Config Viewer & Shortcuts (v2.3.0):** Allowlisted config viewer (`/etc/hosts`, `/etc/resolv.conf`, `/etc/network/interfaces`, `/etc/caddy/Caddyfile`) and keyboard shortcuts (`1–4` tabs, `/` filter, `r` refresh, `d` theme, `?` help).
- **CSV Export & Backup Integrity (v2.2.0–v2.5.0):** Formula-injection-safe CSV exports (`metrics`, `audit`) and config backups with `sha256` checksum and automatic `AUTH_PASS` redaction.
- **Security Hardened:**
  - Custom `/login` page with `HttpOnly; SameSite=Lax; Secure` session cookies (12h TTL)
  - Brute-force rate limiter (5 failed attempts / 5 min)
  - Server-side `/proc/<pid>/comm` verification before `SIGTERM`
  - Strict JSON object/type validation, 16 KB request body limit, global error guard, and security headers

## Project Structure
- `app.py` — HTTP Server, Session/Basic Auth, Rate Limiter, API Router, Global Error Guard
- `system_metrics.py` — System telemetry, OpenRC, Network, Maintenance, Config Viewer, and Backup (`sha256` + secret redaction)
- `storage.py` — SQLite WAL persistence (`studio.db`) for metrics, settings, and audit logs
- `static/` — Frontend (`index.html`, `login.html`, `style.css`, `app.js`)
- `smoke_test.sh` — Automated syntax, DOM/backend contract, security, and API endpoint verification

## Quick Start (< 5 Minutes)

### 1. Configure OpenRC (`/etc/init.d/server-studio`)

    export HOST="127.0.0.1"
    export PORT="8000"
    export AUTH_USER="admin"
    export AUTH_PASS="your-strong-password"

### 2. Configure Caddy (`/etc/caddy/Caddyfile`)

    https://192.168.64.2 {
        tls internal
        reverse_proxy 127.0.0.1:8000
    }

### 3. Start & Verify

    rc-service server-studio restart
    rc-service caddy restart
    eval $(grep '^export AUTH_' /etc/init.d/server-studio)
    ./smoke_test.sh

Open `https://192.168.64.2` in your browser to sign in.

## API Reference
All `/api/*` endpoints (except `/api/login` and `/api/logout`) require a valid Session Cookie or HTTP Basic Auth.

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/healthz` | Health check (no auth) |
| `POST` | `/api/login` | Authenticate with `{"username","password"}` and set session cookie |
| `POST` | `/api/logout` | Clear session cookie |
| `GET` | `/api/stats` | CPU load, RAM, Disk, history, OpenRC services, top processes |
| `GET` | `/api/network` | Network interfaces and listening ports |
| `GET` | `/api/logs?file=...` | Tail last 150 lines (`server-studio.err`, `server-studio.log`, `messages`) |
| `GET` | `/api/audit` | Audit log entries (supports `limit`, `status`, `action`) |
| `GET` | `/api/maintenance` | APK updates, disk breakdown, root cron jobs |
| `GET` | `/api/settings` | Read alert thresholds, webhook URL, and cooldown |
| `POST` | `/api/settings` | Update alert thresholds, webhook URL, and cooldown |
| `POST` | `/api/settings/test-webhook` | Send a test webhook payload and log result in audit trail |
| `GET` | `/api/config?file=...` | Read allowlisted config file (read-only) |
| `GET` | `/api/export?type=...` | Export `metrics` or `audit` as CSV |
| `GET` | `/api/backup` | Download config backup (`AUTH_PASS` redacted, `sha256` included) |
| `POST` | `/api/service` | Run `start` / `stop` / `restart` on allowed OpenRC services |
| `POST` | `/api/process/kill` | Send `SIGTERM` to `{"pid": <int>}` (verified via `/proc/<pid>/comm`) |

## Operations & Troubleshooting
See [RUNBOOK.md](./RUNBOOK.md) for restart, password rotation, `502`/`429` troubleshooting, and rollback procedures.
