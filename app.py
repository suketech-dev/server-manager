import base64
import csv
import io
import hmac
from http.cookies import SimpleCookie
import http.server
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import parse_qs, urlparse

import storage
import system_metrics as metrics

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
AUTH_USER = os.environ.get("AUTH_USER", "admin")
AUTH_PASS = os.environ.get("AUTH_PASS", "change-me-now")

MAX_BODY_BYTES = 16384  # 16 KB
TRUSTED_PROXIES = {x.strip() for x in os.environ.get("TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if x.strip()}
RATE_LOCK = threading.Lock()
FAILED_AUTH = {}
MAX_AUTH_FAILS = 5
AUTH_WINDOW_SEC = 300

SESSION_LOCK = threading.Lock()
SESSIONS = {}
SESSION_TTL_SEC = 43200
SESSION_COOKIE = "studio_session"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

def _is_rate_limited(ip):
    now = time.time()
    with RATE_LOCK:
        hits = [t for t in FAILED_AUTH.get(ip, []) if now - t < AUTH_WINDOW_SEC]
        if hits:
            FAILED_AUTH[ip] = hits
        else:
            FAILED_AUTH.pop(ip, None)
        return len(hits) >= MAX_AUTH_FAILS

def _record_auth_fail(ip, actor="unknown"):
    now = time.time()
    blocked_now = False
    with RATE_LOCK:
        hits = [t for t in FAILED_AUTH.get(ip, []) if now - t < AUTH_WINDOW_SEC]
        hits.append(now)
        FAILED_AUTH[ip] = hits
        if len(hits) >= MAX_AUTH_FAILS:
            blocked_now = True
        # ล้าง IP เก่าที่หมดหน้าต่างเวลาแล้วกัน memory leak
        stale_ips = [k for k, v in FAILED_AUTH.items() if not v or now - v[-1] >= AUTH_WINDOW_SEC]
        for k in stale_ips[:64]:
            FAILED_AUTH.pop(k, None)
    if blocked_now:
        storage.record_audit(actor=actor, action="auth:ratelimit", target=ip, status="blocked", detail="Too many failed attempts")


def _clear_auth_fail(ip):
    with RATE_LOCK:
        FAILED_AUTH.pop(ip, None)

def _create_session(user):
    token = secrets.token_urlsafe(32)
    with SESSION_LOCK:
        SESSIONS[token] = {"user": user, "exp": time.time() + SESSION_TTL_SEC}
    return token

def _get_session_user(token):
    if not token:
        return None
    now = time.time()
    with SESSION_LOCK:
        expired = [k for k, v in SESSIONS.items() if v["exp"] < now]
        for k in expired[:64]:
            SESSIONS.pop(k, None)
        data = SESSIONS.get(token)
        if not data or data["exp"] < now:
            SESSIONS.pop(token, None)
            return None
        return data["user"]

def _delete_session(token):
    if token:
        with SESSION_LOCK:
            SESSIONS.pop(token, None)

def _sanitize_csv_cell(val):
    s = "" if val is None else str(val)
    if s.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + s
    return s

def _sanitize_csv_rows(rows, fields):
    return [{k: _sanitize_csv_cell(r.get(k, "")) for k in fields} for r in rows]

class Handler(http.server.BaseHTTPRequestHandler):
    def _client_ip(self):
        peer = self.client_address[0] if self.client_address else "unknown"
        if peer in TRUSTED_PROXIES:
            xff = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            if xff:
                return xff[:64]
        return peer

    def _cookie_token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return None
        c = SimpleCookie()
        try:
            c.load(raw)
            return c[SESSION_COOKIE].value if SESSION_COOKIE in c else None
        except Exception:
            return None

    def _is_https(self):
        peer = self.client_address[0] if self.client_address else ""
        return peer in TRUSTED_PROXIES and self.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"

    def _send_security_headers(self, is_api=False):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        if self._is_https():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if is_api:
            self.send_header("Cache-Control", "no-store")

    def _send_json(self, code, payload, extra_headers=None):
        data = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self._send_security_headers(is_api=True)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, filename, content_type):
        path = os.path.join(STATIC_DIR, filename)
        try:
            with open(path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self._send_security_headers(is_api=False)
            self.end_headers()
            self.wfile.write(data)
        except FileNotFoundError:
            self._send_json(404, {"error": "Static file not found"})

    def _redirect(self, location):
        self.send_response(302)
        self._send_security_headers(is_api=False)
        self.send_header("Location", location)
        self.end_headers()

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        if not raw.strip():
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def _authenticate(self, is_api=True):
        user = _get_session_user(self._cookie_token())
        if user:
            return user

        ip = self._client_ip()
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            if _is_rate_limited(ip):
                self._send_json(429, {"error": "Too many failed login attempts."})
                return None
            try:
                decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
                u, p = decoded.split(":", 1)
                if hmac.compare_digest(str(u).encode("utf-8"), AUTH_USER.encode("utf-8")) and hmac.compare_digest(str(p).encode("utf-8"), AUTH_PASS.encode("utf-8")):
                    _clear_auth_fail(ip)
                    return u
            except Exception:
                pass
            _record_auth_fail(ip)

        if is_api:
            self._send_json(401, {"error": "Unauthorized"})
        else:
            self._redirect("/login")
        return None

    def do_GET(self):
        try:
            self._handle_get()
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_json(500, {"error": "Internal server error"})
            except Exception:
                pass

    def _handle_get(self):
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        if parsed.path == "/login":
            if _get_session_user(self._cookie_token()):
                self._redirect("/")
            else:
                self._serve_static("login.html", "text/html; charset=utf-8")
            return
        if parsed.path == "/static/style.css":
            self._serve_static("style.css", "text/css; charset=utf-8")
            return

        actor = self._authenticate(is_api=parsed.path.startswith("/api/"))
        if not actor:
            return

        if parsed.path in STATIC_FILES:
            fname, ctype = STATIC_FILES[parsed.path]
            self._serve_static(fname, ctype)
        elif parsed.path == "/api/stats":
            stats = metrics.get_system_stats()
            if stats.get("alerts"):
                try:
                    metrics.dispatch_alert_webhook(
                        stats["alerts"],
                        storage.get_settings(),
                        stats.get("hostname", os.uname().nodename),
                        storage.record_audit,
                    )
                except Exception:
                    pass
            self._send_json(200, stats)
        elif parsed.path == "/api/metrics/history":
            qs = parse_qs(parsed.query)
            rng = qs.get("range", ["1h"])[0].strip().lower()
            try:
                self._send_json(200, storage.get_metrics_timeseries(rng))
            except ValueError as e:
                self._send_json(400, {"error": str(e)})
        elif parsed.path == "/api/network":
            self._send_json(200, metrics.get_network_info())
        elif parsed.path == "/api/storage":
            self._send_json(200, metrics.get_storage_info())
        elif parsed.path == "/api/cron":
            self._send_json(200, metrics.get_cron_info())
        elif parsed.path == "/api/security":
            self._send_json(200, metrics.get_security_info())
        elif parsed.path == "/api/audit":
            qs = parse_qs(parsed.query)
            action = qs.get("action", [""])[0].strip()
            status = qs.get("status", [""])[0].strip()
            try:
                limit = int(qs.get("limit", ["30"])[0])
            except ValueError:
                limit = 30
            self._send_json(200, {"items": storage.get_audit_logs(limit=limit, action=action, status=status)})
        elif parsed.path == "/api/maintenance":
            self._send_json(200, metrics.get_maintenance_info())
        elif parsed.path == "/api/settings":
            self._send_json(200, storage.get_settings())
        elif parsed.path == "/api/config":
            qs = parse_qs(parsed.query)
            key = qs.get("file", ["hosts"])[0]
            content, err = metrics.read_config_file(key)
            if err:
                self._send_json(400, {"error": err})
            else:
                storage.record_audit(actor, "config:view", key, "ok")
                self._send_json(200, {"file": key, "content": content})
        elif parsed.path == "/api/export":
            qs = parse_qs(parsed.query)
            kind = qs.get("type", ["metrics"])[0]
            buf = io.StringIO()
            if kind == "metrics":
                rows = storage.get_metrics_raw(500)
                w = csv.DictWriter(buf, fieldnames=["time", "load1", "mem_pct"])
                w.writeheader()
                w.writerows(_sanitize_csv_rows(rows, ["time", "load1", "mem_pct"]))
                fname = "server-studio-metrics.csv"
            elif kind == "audit":
                rows = storage.get_audit_logs(200)
                w = csv.DictWriter(buf, fieldnames=["time", "actor", "action", "target", "status", "detail"])
                w.writeheader()
                w.writerows(_sanitize_csv_rows(rows, ["time", "actor", "action", "target", "status", "detail"]))
                fname = "server-studio-audit.csv"
            else:
                self._send_json(400, {"error": "Invalid export type"})
                return
            storage.record_audit(actor, "export:csv", kind, "ok")
            data = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self._send_security_headers(is_api=True)
            self.end_headers()
            self.wfile.write(data)
        elif parsed.path == "/api/backup":
            storage.record_audit(actor, "backup", "config", "ok")
            self._send_json(200, metrics.build_backup_payload(BASE_DIR), {"Content-Disposition": 'attachment; filename="server-studio-backup.json"'})
        elif parsed.path == "/api/logs":
            qs = parse_qs(parsed.query)
            key = qs.get("file", ["server-studio.err"])[0]
            content, err = metrics.tail_log(key, 150)
            self._send_json(400, {"error": err}) if err else self._send_json(200, {"file": key, "content": content})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        try:
            self._handle_post()
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_json(500, {"error": "Internal server error"})
            except Exception:
                pass

    def _handle_post(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/login":
            ip = self._client_ip()
            if _is_rate_limited(ip):
                self._send_json(429, {"error": "Too many failed attempts. Try again in 5 minutes."})
                return
            body = self._read_json_body()
            if body is None:
                return
            u, p = str(body.get("username", "")), str(body.get("password", ""))
            if hmac.compare_digest(str(u).encode("utf-8"), AUTH_USER.encode("utf-8")) and hmac.compare_digest(str(p).encode("utf-8"), AUTH_PASS.encode("utf-8")):
                _clear_auth_fail(ip)
                token = _create_session(u)
                storage.record_audit(u, "auth:login", ip, "ok")
                secure = "; Secure" if self._is_https() else ""
                cookie = f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL_SEC}{secure}"
                self._send_json(200, {"ok": True, "user": u}, {"Set-Cookie": cookie})
            else:
                _record_auth_fail(ip)
                storage.record_audit(u or "unknown", "auth:login", ip, "error", "invalid credentials")
                self._send_json(401, {"error": "Invalid username or password"})
            return

        if parsed.path == "/api/logout":
            token = self._cookie_token()
            user = _get_session_user(token) or "unknown"
            _delete_session(token)
            storage.record_audit(user, "auth:logout", self._client_ip(), "ok")
            secure_flag = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
            self._send_json(200, {"ok": True}, {"Set-Cookie": f"{SESSION_COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0{secure_flag}"})
            return

        actor = self._authenticate(is_api=True)
        if not actor:
            return

        body = self._read_json_body()
        if body is None:
            return

        if parsed.path == "/api/settings":
            ok, reason = metrics.validate_webhook_url(body.get("webhook_url", ""))
            if not ok:
                storage.record_audit(actor, "settings:update", "webhook", "blocked", reason)
                self._send_json(400, {"error": reason})
                return
            try:
                saved = storage.save_settings(body)
                storage.record_audit(actor, "settings:update", "alerts", "ok", f"RAM>={saved['mem_alert_pct']}% Disk>={saved['disk_alert_pct']}%")
                self._send_json(200, saved)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return
        if parsed.path == "/api/settings/test-webhook":
            cfg = storage.get_settings()
            url = str(cfg.get("webhook_url", "") or "").strip()
            if not url:
                self._send_json(400, {"error": "No webhook_url configured"})
                return
            payload = {
                "event": "test",
                "hostname": os.uname().nodename,
                "message": "Alpine Server Studio v3.0.1 test webhook",
            }
            ok, detail = metrics.send_webhook_payload(url, payload, timeout=5)
            status_lbl = "ok" if ok else ("blocked" if str(detail).startswith("blocked:") else "error")
            storage.record_audit(actor, "webhook:test", self._client_ip(), status_lbl, detail)
            if ok:
                self._send_json(200, {"ok": True, "detail": detail})
            else:
                self._send_json(502, {"ok": False, "error": detail})
            return

        if parsed.path == "/api/service":
            name, action = body.get("name"), body.get("action")
            if name not in metrics.ALLOWED_SERVICES or action not in ("start", "stop", "restart"):
                self._send_json(400, {"error": "Invalid service or action"})
                return
            if action == "stop" and name in metrics.PROTECTED_SERVICES:
                storage.record_audit(actor, f"service:{action}", name, "blocked", "protected service")
                self._send_json(403, {"error": f"Cannot stop protected service: {name}"})
                return
            try:
                res = subprocess.run(["rc-service", name, action], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    err = res.stderr.strip() or res.stdout.strip() or "Command failed"
                    storage.record_audit(actor, f"service:{action}", name, "error", err)
                    self._send_json(500, {"error": err})
                else:
                    storage.record_audit(actor, f"service:{action}", name, "ok")
                    self._send_json(200, {"ok": True, "service": name, "action": action})
            except Exception as e:
                storage.record_audit(actor, f"service:{action}", name, "error", str(e))
                self._send_json(500, {"error": str(e)})
        elif parsed.path == "/api/process/kill":
            pid = body.get("pid")
            if not isinstance(pid, int) or pid <= 1 or pid == metrics.SELF_PID:
                self._send_json(400, {"error": "Cannot terminate protected PID"})
                return
            real_cmd = metrics.get_process_comm(pid)
            if real_cmd is None:
                self._send_json(404, {"error": "Process not found"})
                return
            if real_cmd in metrics.PROTECTED_CMDS:
                storage.record_audit(actor, "process:kill", f"{real_cmd}({pid})", "blocked", "protected process")
                self._send_json(403, {"error": f"Protected process: {real_cmd}"})
                return
            try:
                os.kill(pid, signal.SIGTERM)
                storage.record_audit(actor, "process:kill", f"{real_cmd}({pid})", "ok")
                self._send_json(200, {"ok": True, "pid": pid, "cmd": real_cmd})
            except ProcessLookupError:
                self._send_json(404, {"error": "Process not found"})
            except Exception as e:
                storage.record_audit(actor, "process:kill", f"{real_cmd}({pid})", "error", str(e))
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

if __name__ == "__main__":
    storage.init_db()
    print(f"Server Studio (v3.0.1 Alerts + CSV) running on http://{HOST}:{PORT}", flush=True)
    if AUTH_PASS == "change-me-now":
        print("[SECURITY] WARNING: AUTH_PASS is still set to default! Change it immediately.", flush=True)
    http.server.ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
