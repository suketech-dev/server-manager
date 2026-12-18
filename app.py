import base64
import hmac
import http.server
import json
import os
import signal
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

import storage
import system_metrics as metrics

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))
AUTH_USER = os.environ.get("AUTH_USER", "admin")
AUTH_PASS = os.environ.get("AUTH_PASS", "change-me-now")

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

class Handler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, code, payload, extra_headers=None):
        data = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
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
            self.end_headers()
            self.wfile.write(data)
        except FileNotFoundError:
            self._send_json(404, {"error": "Static file not found"})

    def _auth_user(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return None
        try:
            decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
            user, passwd = decoded.split(":", 1)
            if hmac.compare_digest(user, AUTH_USER) and hmac.compare_digest(passwd, AUTH_PASS):
                return user
        except Exception:
            pass
        return None

    def _require_auth(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Alpine Server Studio"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Unauthorized")

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        actor = self._auth_user()
        if not actor:
            self._require_auth()
            return
        if parsed.path in STATIC_FILES:
            fname, ctype = STATIC_FILES[parsed.path]
            self._serve_static(fname, ctype)
        elif parsed.path == "/api/stats":
            self._send_json(200, metrics.get_system_stats())
        elif parsed.path == "/api/network":
            self._send_json(200, metrics.get_network_info())
        elif parsed.path == "/api/audit":
            self._send_json(200, {"items": storage.get_audit_logs(30)})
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
        parsed = urlparse(self.path)
        actor = self._auth_user()
        if not actor:
            self._require_auth()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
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
            pid, cmd = body.get("pid"), str(body.get("cmd", ""))
            if not isinstance(pid, int) or pid <= 1 or pid == metrics.SELF_PID:
                self._send_json(400, {"error": "Cannot terminate protected PID"})
                return
            if cmd in metrics.PROTECTED_CMDS:
                storage.record_audit(actor, "process:kill", f"{cmd}({pid})", "blocked", "protected process")
                self._send_json(403, {"error": f"Protected process: {cmd}"})
                return
            try:
                os.kill(pid, signal.SIGTERM)
                storage.record_audit(actor, "process:kill", f"{cmd}({pid})", "ok")
                self._send_json(200, {"ok": True, "pid": pid})
            except ProcessLookupError:
                self._send_json(404, {"error": "Process not found"})
            except Exception as e:
                storage.record_audit(actor, "process:kill", f"{cmd}({pid})", "error", str(e))
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

if __name__ == "__main__":
    storage.init_db()
    print(f"Server Studio (v1.6 SQLite + Audit) running on http://0.0.0.0:{PORT}", flush=True)
    http.server.ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
