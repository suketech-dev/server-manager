import json
import re
import os
import shutil
import subprocess
import storage

ALLOWED_SERVICES = ["sshd", "networking", "crond", "syslog", "server-studio"]
PROTECTED_SERVICES = {"sshd", "server-studio"}
PROTECTED_CMDS = {"init", "sshd", "systemd", "openrc-init", "supervise-daemon", "crond", "syslogd", "chronyd"}
ALLOWED_LOGS = {
    "server-studio.err": "/var/log/server-studio.err",
    "server-studio.log": "/var/log/server-studio.log",
    "messages": "/var/log/messages",
}
SELF_PID = os.getpid()

def get_top_processes(limit=8):
    try:
        res = subprocess.run(["ps", "-eo", "pid,user,comm,rss,%mem,%cpu", "--sort=-rss"], capture_output=True, text=True, timeout=2)
        lines = res.stdout.strip().splitlines()
        if len(lines) > 1:
            procs = []
            for line in lines[1:limit + 1]:
                parts = line.split(None, 5)
                if len(parts) == 6:
                    pid, user, cmd, rss_kb, mem_pct, cpu_pct = parts
                    rss_mb = round(int(rss_kb) / 1024, 1) if rss_kb.isdigit() else 0.0
                    pid_int = int(pid) if pid.isdigit() else 0
                    protected = pid_int <= 1 or pid_int == SELF_PID or cmd in PROTECTED_CMDS
                    procs.append({"pid": pid, "user": user, "cmd": cmd, "mem_mb": f"{rss_mb} MB", "mem_pct": f"{mem_pct}%", "cpu_pct": f"{cpu_pct}%", "protected": protected})
            return procs
    except Exception:
        pass
    try:
        res = subprocess.run(["ps", "-o", "pid,user,comm,rss"], capture_output=True, text=True, timeout=2)
        items = []
        for line in res.stdout.strip().splitlines()[1:]:
            parts = line.split(None, 3)
            if len(parts) == 4:
                pid, user, cmd, rss = parts
                items.append((int(rss) if rss.isdigit() else 0, pid, user, cmd))
        items.sort(reverse=True)
        return [
            {"pid": pid, "user": user, "cmd": cmd, "mem_mb": f"{round(rss_val / 1024, 1)} MB", "mem_pct": "-", "cpu_pct": "-", "protected": (int(pid) <= 1 if pid.isdigit() else True) or (int(pid) == SELF_PID if pid.isdigit() else False) or cmd in PROTECTED_CMDS}
            for rss_val, pid, user, cmd in items[:limit]
        ]
    except Exception:
        return []

def get_network_info():
    interfaces = []
    try:
        res = subprocess.run(["ip", "-brief", "addr"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0 and res.stdout.strip():
            for line in res.stdout.strip().splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    addrs = [p for p in parts[2:] if "." in p or ":" in p]
                    interfaces.append({"name": parts[0], "state": parts[1], "addrs": ", ".join(addrs) or "-"})
    except Exception:
        pass
    if not interfaces:
        try:
            res = subprocess.run(["ip", "addr"], capture_output=True, text=True, timeout=2)
            cur = None
            for line in res.stdout.splitlines():
                if line and not line.startswith(" "):
                    parts = line.split(":")
                    if len(parts) >= 2:
                        cur = {"name": parts[1].strip().split("@")[0], "state": "UP" if "UP" in line else "DOWN", "addrs": []}
                        interfaces.append(cur)
                elif cur and "inet " in line:
                    cur["addrs"].append(line.strip().split()[1])
            for item in interfaces:
                item["addrs"] = ", ".join(item["addrs"]) or "-"
        except Exception:
            pass
    ports = []
    for cmd in (["netstat", "-tuln"], ["ss", "-tuln"]):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if not line or line.startswith(("Active", "Proto", "Netid")):
                        continue
                    parts = line.split()
                    if len(parts) >= 4 and parts[0].startswith(("tcp", "udp")):
                        local = parts[3] if cmd[0] == "netstat" else (parts[4] if len(parts) >= 5 else parts[3])
                        state = parts[5] if cmd[0] == "netstat" and len(parts) >= 6 else (parts[1] if cmd[0] == "ss" else "LISTEN")
                        ports.append({"proto": parts[0], "local": local, "state": state})
                if ports:
                    break
        except Exception:
            continue
    return {"interfaces": interfaces, "ports": ports[:15]}

def get_system_stats():
    uptime = "-"
    try:
        with open("/proc/uptime") as f:
            up_sec = int(float(f.readline().split()[0]))
        d, rem = divmod(up_sec, 86400)
        h, rem = divmod(rem, 3600)
        m = rem // 60
        uptime = f"{d}d {h}h {m}m" if d > 0 else f"{h}h {m}m"
    except Exception:
        pass
    try:
        load1, load5, load15 = os.getloadavg()
        load_str = f"{load1:.2f} / {load5:.2f} / {load15:.2f}"
    except Exception:
        load1, load_str = 0.0, "-"
    mem_total, mem_used, mem_pct = 0, 0, 0.0
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    mem[parts[0].strip()] = int(parts[1].strip().split()[0])
        mem_total = max(mem.get("MemTotal", 1) // 1024, 1)
        mem_avail = mem.get("MemAvailable", 0) // 1024
        mem_used = max(mem_total - mem_avail, 0)
        mem_pct = round((mem_used / mem_total) * 100, 1)
    except Exception:
        pass
    disk_total, disk_used, disk_pct = 0.0, 0.0, 0.0
    try:
        du = shutil.disk_usage("/")
        disk_total = round(du.total / (1024 ** 3), 2)
        disk_used = round(du.used / (1024 ** 3), 2)
        disk_pct = round((du.used / max(du.total, 1)) * 100, 1)
    except Exception:
        pass
    services = []
    for svc in ALLOWED_SERVICES:
        try:
            res = subprocess.run(["rc-service", svc, "status"], capture_output=True, text=True, timeout=2)
            status = "started" if res.returncode == 0 else "stopped"
        except Exception:
            status = "unknown"
        services.append({"name": svc, "status": status, "protected": svc in PROTECTED_SERVICES})
    storage.record_metric(load1, mem_pct, disk_pct)
    history = storage.get_metric_history(40)
    cfg = storage.get_settings()
    alerts = []
    if mem_pct >= cfg["mem_alert_pct"]:
        alerts.append(f"High RAM usage: {mem_pct}% >= {cfg['mem_alert_pct']}% ({mem_used} / {mem_total} MB)")
    if disk_pct >= cfg["disk_alert_pct"]:
        alerts.append(f"High Disk usage: {disk_pct}% >= {cfg['disk_alert_pct']}% ({disk_used} / {disk_total} GB)")
    return {
        "hostname": os.uname().nodename, "uptime": uptime, "load": load_str, "load1": round(load1, 2),
        "mem": {"used": mem_used, "total": mem_total, "pct": mem_pct},
        "disk": {"used": disk_used, "total": disk_total, "pct": disk_pct},
        "history": history, "alerts": alerts, "services": services, "processes": get_top_processes(8),
    }

def tail_log(log_key, lines=150):
    path = ALLOWED_LOGS.get(log_key)
    if not path:
        return None, "Invalid log file"
    if not os.path.exists(path):
        return f"(File not found or empty: {path})", None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = list(__import__('collections').deque(f, maxlen=lines))
        return "".join(content) if content else "(Log file is empty)", None
    except Exception as e:
        return None, str(e)


ALLOWED_CONFIGS = {
    "hosts": "/etc/hosts",
    "resolv.conf": "/etc/resolv.conf",
    "interfaces": "/etc/network/interfaces",
    "caddyfile": "/etc/caddy/Caddyfile",
}

def read_config_file(key, max_bytes=65536):
    path = ALLOWED_CONFIGS.get(key)
    if not path:
        return None, "Invalid config file"
    if not os.path.exists(path):
        return f"(File not found: {path})", None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read(max_bytes)
        if os.path.getsize(path) > max_bytes:
            content += "\n... (truncated)"
        return content, None
    except Exception as e:
        return None, str(e)

def build_backup_payload(base_dir):
    import hashlib
    files = {}
    errors = {}
    for label, path in [
        ("app.py", os.path.join(base_dir, "app.py")),
        ("system_metrics.py", os.path.join(base_dir, "system_metrics.py")),
        ("storage.py", os.path.join(base_dir, "storage.py")),
        ("server-studio.initd", "/etc/init.d/server-studio"),
    ]:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            if label == "server-studio.initd":
                content = re.sub(
                    r'(?im)^([ \t]*(?:export[ \t]+)?AUTH_PASS[ \t]*=[ \t]*).*$',
                    r'\1"***REDACTED***"',
                    content,
                )
            files[label] = content
        except Exception as e:
            errors[label] = str(e)
    canonical = json.dumps(files, sort_keys=True, ensure_ascii=False).encode("utf-8")
    payload = {
        "hostname": os.uname().nodename,
        "sha256": hashlib.sha256(canonical).hexdigest(),
        "files": files,
    }
    if errors:
        payload["errors"] = errors
    return payload

def get_maintenance_info():
    apk_updates = []
    try:
        res = subprocess.run(["apk", "version", "-l", "<"], capture_output=True, text=True, timeout=4)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                line = line.strip()
                if line and not line.startswith("Installed:"):
                    apk_updates.append(line)
    except Exception:
        pass

    disk_dirs = []
    for path in ["/var/log", "/tmp", "/root", "/etc", "/usr"]:
        if os.path.exists(path):
            try:
                res = subprocess.run(["du", "-sh", path], capture_output=True, text=True, timeout=3)
                if res.returncode == 0 and res.stdout.strip():
                    disk_dirs.append({"path": path, "size": res.stdout.strip().split()[0]})
            except Exception:
                disk_dirs.append({"path": path, "size": "-"})

    crons = []
    if os.path.exists("/etc/crontabs/root"):
        try:
            with open("/etc/crontabs/root", "r", encoding="utf-8", errors="replace") as f:
                crons = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]
        except Exception:
            pass

    return {"apk_updates": apk_updates[:20], "apk_count": len(apk_updates), "disk_dirs": disk_dirs, "crons": crons[:15]}

def validate_webhook_url(url):
    if url is None:
        return True, ""
    if not isinstance(url, str):
        return False, "webhook_url must be a string"
    u = url.strip()
    if not u:
        return True, ""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return False, "webhook_url must start with http:// or https://"
    allow_private = os.environ.get("ALLOW_PRIVATE_WEBHOOK", "0") == "1"
    if not allow_private:
        try:
            infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror:
            return False, f"Cannot resolve webhook host: {parsed.hostname}"
        for info in infos:
            ip_str = info[4][0]
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError:
                return False, "Invalid resolved webhook IP address"
            if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                ip_obj = ip_obj.ipv4_mapped
            if (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
                    or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified):
                return False, f"Blocked private/internal webhook IP ({ip_str})"
    return True, ""


_WEBHOOK_LOCK = None
_LAST_WEBHOOK_TS = {}


def send_webhook_payload(url, payload, timeout=5):
    import urllib.request
    import urllib.error
    ok, reason = validate_webhook_url(url)
    if not ok:
        return False, f"blocked: {reason}"
    if not str(url or "").strip():
        return False, "webhook_url is empty"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url.strip(),
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "AlpineServerStudio/3.0.1",
        },
    )
    try:
        class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(_NoRedirectHandler())
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            return 200 <= code < 300, f"HTTP {code}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, str(e)


def dispatch_alert_webhook(alerts, settings, hostname, audit_fn=None):
    """Send webhook alerts asynchronously with per-message cooldown."""
    global _WEBHOOK_LOCK
    import threading
    import time as _time
    if not alerts or not isinstance(settings, dict):
        return
    url = str(settings.get("webhook_url", "") or "").strip()
    if not url:
        return
    try:
        cooldown = max(30, min(86400, int(settings.get("webhook_cooldown_sec", 300))))
    except (TypeError, ValueError):
        cooldown = 300

    if _WEBHOOK_LOCK is None:
        _WEBHOOK_LOCK = threading.Lock()

    now = _time.time()
    key = "|".join(sorted(str(a) for a in alerts))
    with _WEBHOOK_LOCK:
        last = _LAST_WEBHOOK_TS.get(key, 0.0)
        if now - last < cooldown:
            return
        _LAST_WEBHOOK_TS[key] = now

    payload = {
        "event": "alert",
        "hostname": hostname,
        "alerts": list(alerts),
        "ts": int(now),
        "source": "alpine-server-studio/3.0.1",
    }

    def _worker():
        ok, detail = send_webhook_payload(url, payload, timeout=5)
        if audit_fn:
            try:
                status = "ok" if ok else ("blocked" if str(detail).startswith("blocked:") else "error")
                audit_fn("system", "webhook:alert", hostname, status, str(detail)[:180])
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True).start()

def get_process_comm(pid):
    try:
        with open(f"/proc/{int(pid)}/comm", "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None

_VIRTUAL_FS = {
    "proc", "sysfs", "devpts", "devtmpfs", "cgroup", "cgroup2",
    "mqueue", "hugetlbfs", "debugfs", "tracefs", "securityfs",
    "pstore", "autofs", "rpc_pipefs", "configfs", "fusectl",
    "binfmt_misc", "nsfs", "efivarfs", "ramfs", "bpf", "overlayfs",
}


def get_storage_info():
    mounts = []
    seen = set()
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        lines = []

    for raw in lines:
        parts = raw.split()
        if len(parts) < 4:
            continue
        dev, mp, fstype, opts = parts[0], parts[1].replace("\040", " "), parts[2], parts[3]
        if fstype in _VIRTUAL_FS:
            continue
        if fstype == "tmpfs" and mp not in ("/tmp", "/run", "/dev/shm"):
            continue
        key = (dev, mp)
        if key in seen:
            continue
        seen.add(key)
        try:
            st = os.statvfs(mp)
        except OSError:
            continue
        total_b = st.f_frsize * st.f_blocks
        if total_b <= 0:
            continue
        free_b = st.f_frsize * st.f_bavail
        used_b = max(0, total_b - (st.f_frsize * st.f_bfree))
        used_pct = round((used_b / total_b) * 100.0, 1) if total_b > 0 else 0.0

        ino_total = int(st.f_files)
        ino_free = int(st.f_ffree)
        ino_used = max(0, ino_total - ino_free)
        ino_pct = round((ino_used / ino_total) * 100.0, 1) if ino_total > 0 else 0.0

        opt_list = opts.split(",")
        mode = "ro" if "ro" in opt_list else "rw"
        mounts.append({
            "device": dev,
            "mount": mp,
            "fstype": fstype,
            "mode": mode,
            "total_gb": round(total_b / (1024 ** 3), 2),
            "used_gb": round(used_b / (1024 ** 3), 2),
            "avail_gb": round(free_b / (1024 ** 3), 2),
            "used_pct": used_pct,
            "inodes_total": ino_total,
            "inodes_used": ino_used,
            "inodes_pct": ino_pct,
        })

    mounts.sort(key=lambda x: (0 if x["mount"] == "/" else 1, -x["used_pct"], x["mount"]))
    phys = [m for m in mounts if m["fstype"] != "tmpfs"]
    src = phys or mounts
    return {
        "mounts": mounts,
        "summary": {
            "mount_count": len(mounts),
            "total_gb": round(sum(m["total_gb"] for m in src), 2),
            "used_gb": round(sum(m["used_gb"] for m in src), 2),
            "max_used_pct": max((m["used_pct"] for m in src), default=0.0),
            "max_inode_pct": max((m["inodes_pct"] for m in src), default=0.0),
        },
    }

def get_cron_info():
    crond_status = "unknown"
    try:
        r = subprocess.run(["rc-service", "crond", "status"], capture_output=True, text=True, timeout=2)
        out = (r.stdout + " " + r.stderr).lower()
        if "started" in out:
            crond_status = "started"
        elif "stopped" in out:
            crond_status = "stopped"
        elif r.returncode == 0:
            crond_status = "started"
    except Exception:
        crond_status = "unknown"

    crontabs = []
    cron_dir = "/etc/crontabs"
    if os.path.isdir(cron_dir):
        try:
            for name in sorted(os.listdir(cron_dir)):
                fpath = os.path.join(cron_dir, name)
                if os.path.islink(fpath) or not os.path.isfile(fpath):
                    continue
                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        raw = f.read(32768)
                except OSError:
                    continue
                for line in raw.splitlines():
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    parts = s.split(None, 5)
                    if len(parts) == 6:
                        sched = " ".join(parts[:5])
                        cmd = parts[5]
                    else:
                        sched = parts[0]
                        cmd = " ".join(parts[1:]) if len(parts) > 1 else ""
                    crontabs.append({"user": name, "schedule": sched, "command": cmd})
        except OSError:
            pass

    periodic = []
    for period in ("15min", "hourly", "daily", "weekly", "monthly"):
        pdir = os.path.join("/etc/periodic", period)
        if not os.path.isdir(pdir):
            continue
        try:
            for name in sorted(os.listdir(pdir)):
                if name.startswith("."):
                    continue
                fpath = os.path.join(pdir, name)
                if not os.path.isfile(fpath):
                    continue
                periodic.append({
                    "period": period,
                    "name": name,
                    "path": fpath,
                    "executable": os.access(fpath, os.X_OK),
                })
        except OSError:
            pass

    return {
        "crond_status": crond_status,
        "crontabs": crontabs,
        "periodic": periodic,
        "summary": {
            "crontab_count": len(crontabs),
            "periodic_count": len(periodic),
        },
    }

def get_security_info():
    import ssl
    from datetime import datetime, timezone

    # 1. Active SSH / TTY sessions
    sessions = []
    try:
        r = subprocess.run(["who"], capture_output=True, text=True, timeout=2)
        if r.returncode == 0:
            for line in r.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    user = parts[0]
                    tty = parts[1]
                    rest = " ".join(parts[2:])
                    sessions.append({"user": user, "tty": tty, "detail": rest})
    except Exception:
        pass

    # 2. Recent security/auth events from audit_logs
    failed_logins = 0
    rate_limits = 0
    auth_events = []
    try:
        logs = storage.get_audit_logs(limit=200)
        for row in logs:
            act = str(row.get("action", ""))
            st = str(row.get("status", ""))
            if act == "auth:ratelimit":
                rate_limits += 1
            if act.startswith("auth:") and st in ("fail", "blocked", "error"):
                failed_logins += 1
            if act.startswith("auth:") or act.startswith("webhook:") or act == "settings:update":
                if len(auth_events) < 15:
                    auth_events.append(row)
    except Exception:
        pass

    # 3. Firewall rules (read-only)
    fw = {"engine": "none", "rule_count": 0}
    for engine, cmd in (("nftables", ["nft", "list", "ruleset"]), ("iptables", ["iptables", "-S"])):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip():
                lines = [ln for ln in r.stdout.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                fw = {"engine": engine, "rule_count": len(lines)}
                break
        except Exception:
            continue

    # 4. Local Caddy HTTPS TLS certificate expiry
    tls = {"status": "unavailable", "days_left": None, "not_after": "", "subject": ""}
    try:
        pem = ssl.get_server_certificate(("127.0.0.1", 443), timeout=2)
        r = subprocess.run(
            ["openssl", "x509", "-noout", "-subject", "-enddate"],
            input=pem,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r.returncode == 0:
            for ln in r.stdout.splitlines():
                if ln.startswith("subject="):
                    tls["subject"] = ln.split("=", 1)[1].strip()[:80]
                elif ln.startswith("notAfter="):
                    na = ln.split("=", 1)[1].strip()
                    tls["not_after"] = na
                    try:
                        dt = datetime.strptime(na, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                        days = int((dt - datetime.now(timezone.utc)).total_seconds() // 86400)
                        tls["days_left"] = days
                        tls["status"] = "expired" if days < 0 else ("expiring" if days <= 14 else "valid")
                    except Exception:
                        tls["status"] = "valid"
    except Exception:
        pass

    posture = {
        "bind_host": os.environ.get("HOST", "127.0.0.1"),
        "default_pass": os.environ.get("AUTH_PASS", "change-me-now") == "change-me-now",
        "allow_private_webhook": os.environ.get("ALLOW_PRIVATE_WEBHOOK", "0") == "1",
    }

    return {
        "sessions": sessions,
        "failed_logins": failed_logins,
        "rate_limits": rate_limits,
        "auth_events": auth_events,
        "firewall": fw,
        "tls": tls,
        "posture": posture,
    }

