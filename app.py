import base64
from collections import deque
import hmac
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("PORT", "8000"))
AUTH_USER = os.environ.get("AUTH_USER", "admin")
AUTH_PASS = os.environ.get("AUTH_PASS", "change-me-now")

ALLOWED_SERVICES = ["sshd", "networking", "crond", "syslog", "server-studio"]
PROTECTED_SERVICES = {"sshd", "server-studio"}
PROTECTED_CMDS = {"init", "sshd", "systemd", "openrc-init", "supervise-daemon", "crond", "syslogd", "chronyd"}
ALLOWED_LOGS = {
    "server-studio.err": "/var/log/server-studio.err",
    "server-studio.log": "/var/log/server-studio.log",
    "messages": "/var/log/messages",
}

HISTORY_LOCK = threading.Lock()
LOAD_HISTORY = deque(maxlen=30)
MEM_HISTORY = deque(maxlen=30)
SELF_PID = os.getpid()

def get_top_processes(limit=8):
    try:
        res = subprocess.run(
            ["ps", "-eo", "pid,user,comm,rss,%mem,%cpu", "--sort=-rss"],
            capture_output=True, text=True, timeout=2
        )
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
                    procs.append({
                        "pid": pid,
                        "user": user,
                        "cmd": cmd,
                        "mem_mb": f"{rss_mb} MB",
                        "mem_pct": f"{mem_pct}%",
                        "cpu_pct": f"{cpu_pct}%",
                        "protected": protected
                    })
            return procs
    except Exception:
        pass

    try:
        res = subprocess.run(["ps", "-o", "pid,user,comm,rss"], capture_output=True, text=True, timeout=2)
        lines = res.stdout.strip().splitlines()
        items = []
        for line in lines[1:]:
            parts = line.split(None, 3)
            if len(parts) == 4:
                pid, user, cmd, rss = parts
                rss_val = int(rss) if rss.isdigit() else 0
                items.append((rss_val, pid, user, cmd))
        items.sort(reverse=True)
        procs = []
        for rss_val, pid, user, cmd in items[:limit]:
            pid_int = int(pid) if pid.isdigit() else 0
            protected = pid_int <= 1 or pid_int == SELF_PID or cmd in PROTECTED_CMDS
            procs.append({
                "pid": pid,
                "user": user,
                "cmd": cmd,
                "mem_mb": f"{round(rss_val / 1024, 1)} MB",
                "mem_pct": "-",
                "cpu_pct": "-",
                "protected": protected
            })
        return procs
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
                    iface = parts[0]
                    state = parts[1]
                    addrs = [p for p in parts[2:] if "." in p or ":" in p]
                    interfaces.append({"name": iface, "state": state, "addrs": ", ".join(addrs) or "-"})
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
                        name = parts[1].strip().split("@")[0]
                        state = "UP" if "UP" in line else "DOWN"
                        cur = {"name": name, "state": state, "addrs": []}
                        interfaces.append(cur)
                elif cur and "inet " in line:
                    ip = line.strip().split()[1]
                    cur["addrs"].append(ip)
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
                    if len(parts) >= 4:
                        proto = parts[0]
                        local = parts[3] if cmd[0] == "netstat" else parts[4] if len(parts) >= 5 else parts[3]
                        state = parts[5] if cmd[0] == "netstat" and len(parts) >= 6 else (parts[1] if cmd[0] == "ss" else "LISTEN")
                        if proto.startswith(("tcp", "udp")):
                            ports.append({"proto": proto, "local": local, "state": state})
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

    with HISTORY_LOCK:
        LOAD_HISTORY.append(round(load1, 2))
        MEM_HISTORY.append(mem_pct)
        load_hist = list(LOAD_HISTORY)
        mem_hist = list(MEM_HISTORY)

    alerts = []
    if mem_pct >= 85:
        alerts.append(f"High RAM usage: {mem_pct}% ({mem_used} / {mem_total} MB)")
    if disk_pct >= 85:
        alerts.append(f"High Disk usage: {disk_pct}% ({disk_used} / {disk_total} GB)")

    return {
        "hostname": os.uname().nodename,
        "uptime": uptime,
        "load": load_str,
        "load1": round(load1, 2),
        "mem": {"used": mem_used, "total": mem_total, "pct": mem_pct},
        "disk": {"used": disk_used, "total": disk_total, "pct": disk_pct},
        "history": {"load": load_hist, "mem": mem_hist},
        "alerts": alerts,
        "services": services,
        "processes": get_top_processes(8),
    }

def tail_log(log_key, lines=100):
    path = ALLOWED_LOGS.get(log_key)
    if not path:
        return None, "Invalid log file"
    if not os.path.exists(path):
        return f"(File not found or empty: {path})", None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.readlines()[-lines:]
        return "".join(content) if content else "(Log file is empty)", None
    except Exception as e:
        return None, str(e)

def build_backup_payload():
    files = {}
    for label, path in [
        ("app.py", os.path.abspath(__file__)),
        ("server-studio.initd", "/etc/init.d/server-studio"),
    ]:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                files[label] = f.read()
        except Exception as e:
            files[label] = f"(error reading {path}: {e})"
    return {"hostname": os.uname().nodename, "files": files}

HTML_PAGE = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Alpine Server Studio</title>
<style>
  :root {
    --bg: #f5f5f7;
    --header-bg: rgba(245,245,247,0.82);
    --surface: #ffffff;
    --surface-hover: #fafafa;
    --text: #111113;
    --muted: #55555a;
    --subtle: #636366;
    --border: rgba(0,0,0,0.08);
    --bar-bg: #ececef;
    --bar-fill: #18181b;
    --spark-stroke: #18181b;
    --spark-fill: rgba(24,24,27,0.08);
    --warn: #d97706;
    --danger: #dc2626;
    --danger-bg: rgba(220,38,38,0.08);
    --ok: #15803d;
    --ok-bg: rgba(22,163,74,0.10);
    --off: #636366;
    --off-bg: rgba(113,113,122,0.12);
    --log-bg: #111113;
    --log-fg: #e4e4e7;
    --shadow: 0 1px 2px rgba(0,0,0,0.04), 0 4px 16px rgba(0,0,0,0.02);
  }
  [data-theme="dark"] {
    --bg: #0c0c0e;
    --header-bg: rgba(12,12,14,0.82);
    --surface: #141417;
    --surface-hover: #1b1b20;
    --text: #f4f4f5;
    --muted: #a1a1aa;
    --subtle: #8e8e93;
    --border: rgba(255,255,255,0.09);
    --bar-bg: #27272a;
    --bar-fill: #f4f4f5;
    --spark-stroke: #e4e4e7;
    --spark-fill: rgba(228,228,231,0.10);
    --danger-bg: rgba(220,38,38,0.16);
    --ok: #22c55e;
    --ok-bg: rgba(34,197,94,0.14);
    --off: #a1a1aa;
    --off-bg: rgba(161,161,170,0.14);
    --log-bg: #09090b;
    --log-fg: #d4d4d8;
    --shadow: 0 1px 3px rgba(0,0,0,0.35);
  }
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); transition: background .2s, color .2s; -webkit-font-smoothing: antialiased; }
  :focus-visible { outline: 2px solid var(--text); outline-offset: 2px; }

  header {
    position: sticky; top: 0; z-index: 20;
    background: var(--header-bg); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
  }
  .header-inner {
    max-width: 1360px; margin: 0 auto; padding: 12px 24px;
    display: flex; justify-content: space-between; align-items: center; gap: 16px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo { width: 32px; height: 32px; border-radius: 9px; background: var(--text); color: var(--bg); display: grid; place-items: center; font-weight: 700; font-size: 13px; }
  h1 { margin: 0; font-size: 17px; font-weight: 600; letter-spacing: -0.02em; line-height: 1.2; }
  .subtitle { font-size: 12px; color: var(--muted); display: flex; align-items: center; gap: 7px; margin-top: 1px; }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ok); display: inline-block; animation: pulse 2s infinite; }
  @keyframes pulse { 0% { box-shadow: 0 0 0 0 rgba(22,163,74,0.45); } 70% { box-shadow: 0 0 0 6px rgba(22,163,74,0); } 100% { box-shadow: 0 0 0 0 rgba(22,163,74,0); } }

  .header-right { display: flex; align-items: center; gap: 8px; }
  .chip { font-size: 12px; color: var(--muted); background: var(--surface); border: 1px solid var(--border); padding: 5px 11px; border-radius: 999px; box-shadow: var(--shadow); font-variant-numeric: tabular-nums; }
  .btn-icon { width: 30px; height: 30px; border-radius: 999px; border: 1px solid var(--border); background: var(--surface); color: var(--text); cursor: pointer; display: grid; place-items: center; font-size: 14px; box-shadow: var(--shadow); }
  .btn-icon:hover { background: var(--surface-hover); }

  main { max-width: 1360px; margin: 0 auto; padding: 18px 24px 40px; }
  #alert-bar { display: none; margin-bottom: 14px; padding: 10px 14px; border-radius: 10px; background: var(--danger-bg); border: 1px solid rgba(220,38,38,0.28); color: var(--danger); font-size: 13px; font-weight: 500; }

  .kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 14px; }
  .row-mid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; margin-bottom: 14px; align-items: stretch; }
  .row-bot { display: grid; grid-template-columns: 1fr 1.35fr; gap: 14px; align-items: stretch; }

  .card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 13px;
    padding: 16px 18px; box-shadow: var(--shadow);
    display: flex; flex-direction: column;
  }
  .kpi-card { justify-content: space-between; min-height: 132px; }
  .card-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
  .label { font-size: 11px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }
  .hint { font-size: 11px; color: var(--subtle); font-variant-numeric: tabular-nums; }
  .val { font-size: 26px; font-weight: 650; letter-spacing: -0.03em; font-variant-numeric: tabular-nums; line-height: 1.15; }
  .val.med { font-size: 20px; }
  .sub { font-size: 12px; color: var(--subtle); margin-top: 4px; font-variant-numeric: tabular-nums; }

  .bar { height: 6px; background: var(--bar-bg); border-radius: 999px; overflow: hidden; margin-top: 10px; }
  .fill { height: 100%; background: var(--bar-fill); border-radius: 999px; transition: width .4s ease, background .3s ease; }
  .spark { width: 100%; height: 28px; margin-top: 8px; display: block; }

  .svc-list { display: flex; flex-direction: column; gap: 6px; }
  .svc-row {
    display: grid; grid-template-columns: minmax(110px, 1fr) auto auto;
    align-items: center; gap: 12px;
    padding: 9px 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--bg);
  }
  .svc-name { font-weight: 600; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
  .badge { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
  .badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
  .started, .UP, .LISTEN { color: var(--ok); background: var(--ok-bg); }
  .stopped, .unknown, .DOWN { color: var(--off); background: var(--off-bg); }

  .svc-actions { display: flex; gap: 5px; }
  .btn {
    font-size: 11.5px; font-weight: 500; padding: 4px 9px; border-radius: 6px;
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
    cursor: pointer; transition: all .15s ease; text-decoration: none;
  }
  .btn:hover:not(:disabled) { background: var(--surface-hover); border-color: var(--subtle); }
  .btn:disabled { opacity: 0.35; cursor: not-allowed; }
  .btn-kill { color: var(--subtle); border-color: transparent; background: transparent; }
  .btn-kill:hover:not(:disabled) { color: var(--danger); border-color: rgba(220,38,38,0.28); background: var(--danger-bg); }
  .btn-stop:hover:not(:disabled) { color: var(--danger); border-color: rgba(220,38,38,0.28); background: var(--danger-bg); }

  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th { text-align: left; font-size: 10.5px; color: var(--subtle); text-transform: uppercase; letter-spacing: 0.05em; padding: 6px 8px; border-bottom: 1px solid var(--border); font-weight: 600; }
  td { padding: 7px 8px; border-bottom: 1px solid var(--border); font-variant-numeric: tabular-nums; }
  tbody tr:hover { background: var(--surface-hover); }
  tr:last-child td { border-bottom: none; }
  .num { text-align: right; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
  .pill-user { font-size: 11px; color: var(--muted); background: var(--bg); padding: 2px 6px; border-radius: 5px; border: 1px solid var(--border); }

  .net-stack { display: flex; flex-direction: column; gap: 14px; flex: 1; }
  .log-controls { display: flex; align-items: center; gap: 8px; }
  select { font-size: 12px; padding: 4px 8px; border-radius: 6px; border: 1px solid var(--border); background: var(--surface); color: var(--text); }
  pre.log-box {
    margin: 0; padding: 12px 14px; border-radius: 10px;
    background: var(--log-bg); color: var(--log-fg);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 11.5px; line-height: 1.5;
    flex: 1; min-height: 220px; max-height: 310px;
    overflow: auto; white-space: pre-wrap; word-break: break-word; border: 1px solid var(--border);
  }

  #toast { position: fixed; right: 24px; bottom: 24px; background: var(--text); color: var(--bg); padding: 9px 14px; border-radius: 9px; font-size: 12.5px; box-shadow: 0 8px 24px rgba(0,0,0,0.2); opacity: 0; transform: translateY(8px); pointer-events: none; transition: all .2s ease; z-index: 99; }
  #toast.show { opacity: 1; transform: translateY(0); }
</style>
</head>
<body>
<header>
  <div class="header-inner">
    <div class="brand">
      <div class="logo">AS</div>
      <div>
        <h1 id="host">codeos</h1>
        <div class="subtitle"><span class="dot"></span><span>Live Console · v1.5 · Updated <span id="updated">--:--:--</span></span></div>
      </div>
    </div>
    <div class="header-right">
      <a class="btn" href="/api/backup" download="server-studio-backup.json">Backup</a>
      <div class="chip">Uptime <strong id="uptime">-</strong></div>
      <button class="btn-icon" id="theme-toggle" title="สลับโหมดสว่าง/มืด">◐</button>
    </div>
  </div>
</header>

<main>
  <div id="alert-bar"></div>

  <div class="kpi-grid">
    <div class="card kpi-card">
      <div>
        <div class="card-head" style="margin-bottom:6px"><span class="label">Load Average</span><span class="hint">1m / 5m / 15m</span></div>
        <div class="val med" id="load">-</div>
      </div>
      <svg class="spark" id="spark-load" viewBox="0 0 100 30" preserveAspectRatio="none"></svg>
    </div>

    <div class="card kpi-card">
      <div>
        <div class="card-head" style="margin-bottom:6px"><span class="label">Memory (RAM)</span><span class="hint" id="mem-sub">-</span></div>
        <div class="val" id="mem-pct">-</div>
        <div class="bar"><div class="fill" id="mem-bar" style="width:0%"></div></div>
      </div>
      <svg class="spark" id="spark-mem" viewBox="0 0 100 30" preserveAspectRatio="none"></svg>
    </div>

    <div class="card kpi-card">
      <div>
        <div class="card-head" style="margin-bottom:6px"><span class="label">Disk (/)</span><span class="hint" id="disk-sub">-</span></div>
        <div class="val" id="disk-pct">-</div>
        <div class="bar"><div class="fill" id="disk-bar" style="width:0%"></div></div>
      </div>
      <div class="sub">Root filesystem usage</div>
    </div>

    <div class="card kpi-card">
      <div>
        <div class="card-head" style="margin-bottom:6px"><span class="label">Services</span><span class="hint">OpenRC</span></div>
        <div class="val" id="svc-kpi">-</div>
      </div>
      <div class="sub" id="svc-kpi-sub">Checking services...</div>
    </div>
  </div>

  <div class="row-mid">
    <div class="card">
      <div class="card-head">
        <span class="label">Top Processes</span>
        <span class="hint">Sorted by RAM · Auto 3s</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>PID</th><th>Process</th><th>User</th><th class="num">RAM</th><th class="num">%MEM</th><th class="num">%CPU</th><th class="num">Action</th></tr>
          </thead>
          <tbody id="processes">
            <tr><td colspan="7" style="color:var(--muted)">Loading...</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="label">OpenRC Services</span>
        <span class="hint" id="svc-summary">-</span>
      </div>
      <div class="svc-list" id="services"></div>
    </div>
  </div>

  <div class="row-bot">
    <div class="card">
      <div class="card-head">
        <span class="label">Network &amp; Listening Ports</span>
        <div class="log-controls">
          <span class="hint" id="port-count">Auto 15s</span>
          <button class="btn" id="net-refresh">Refresh</button>
        </div>
      </div>
      <div class="net-stack">
        <div class="table-wrap">
          <table>
            <thead><tr><th>Interface</th><th>IP Address</th><th>State</th></tr></thead>
            <tbody id="net-ifaces"><tr><td colspan="3" style="color:var(--muted)">Loading...</td></tr></tbody>
          </table>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Proto</th><th>Local Address</th><th>State</th></tr></thead>
            <tbody id="net-ports"><tr><td colspan="3" style="color:var(--muted)">Loading...</td></tr></tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="label">Live Log Viewer</span>
        <div class="log-controls">
          <select id="log-select">
            <option value="server-studio.err">server-studio.err</option>
            <option value="server-studio.log">server-studio.log</option>
            <option value="messages">messages</option>
          </select>
          <button class="btn" id="log-refresh">Refresh</button>
        </div>
      </div>
      <pre class="log-box" id="log-content">Loading log...</pre>
    </div>
  </div>
</main>

<div id="toast"></div>

<script>
const root = document.documentElement;
const savedTheme = localStorage.getItem('theme') || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
root.setAttribute('data-theme', savedTheme);
document.getElementById('theme-toggle').addEventListener('click', () => {
  const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  root.setAttribute('data-theme', next);
  localStorage.setItem('theme', next);
});

let toastTimer;
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function setBar(id, pct) {
  const el = document.getElementById(id);
  const v = Math.min(Math.max(pct, 0), 100);
  el.style.width = v + '%';
  el.style.background = v >= 85 ? 'var(--danger)' : v >= 70 ? 'var(--warn)' : 'var(--bar-fill)';
}

function drawSpark(id, data, maxOverride) {
  const svg = document.getElementById(id);
  if (!svg || !data || data.length < 2) {
    if (svg) svg.innerHTML = '';
    return;
  }
  const max = maxOverride || Math.max(...data, 0.5);
  const pts = data.map((v, i) => {
    const x = (i / (data.length - 1)) * 100;
    const y = 27 - (Math.min(v, max) / (max || 1)) * 23;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const line = pts.join(' ');
  svg.innerHTML = `<polygon points="0,30 ${line} 100,30" fill="var(--spark-fill)" />` +
    `<polyline points="${line}" fill="none" stroke="var(--spark-stroke)" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" />`;
}

async function controlService(name, action) {
  if ((action === 'stop' || action === 'restart') && !confirm(`ยืนยันคำสั่ง ${action.toUpperCase()} สำหรับ service "${name}" ?`)) return;
  try {
    const res = await fetch('/api/service', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, action })
    });
    const d = await res.json();
    showToast(res.ok ? `${name}: ${action} OK` : ('Error: ' + (d.error || res.status)));
    setTimeout(refresh, 400);
  } catch (e) {
    showToast('Request failed');
  }
}

async function killProcess(pid, cmd) {
  if (!confirm(`ยืนยันส่ง SIGTERM เพื่อปิด process "${cmd}" (PID ${pid}) ?`)) return;
  try {
    const res = await fetch('/api/process/kill', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pid: Number(pid), cmd })
    });
    const d = await res.json();
    showToast(res.ok ? `Terminated PID ${pid}` : ('Error: ' + (d.error || res.status)));
    setTimeout(refresh, 500);
  } catch (e) {
    showToast('Request failed');
  }
}

async function refresh() {
  try {
    const res = await fetch('/api/stats');
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('host').textContent = d.hostname;
    document.getElementById('uptime').textContent = d.uptime;
    document.getElementById('load').textContent = d.load;
    document.getElementById('mem-pct').textContent = d.mem.pct + '%';
    document.getElementById('mem-sub').textContent = d.mem.used + ' / ' + d.mem.total + ' MB';
    setBar('mem-bar', d.mem.pct);
    document.getElementById('disk-pct').textContent = d.disk.pct + '%';
    document.getElementById('disk-sub').textContent = d.disk.used + ' / ' + d.disk.total + ' GB';
    setBar('disk-bar', d.disk.pct);

    const alertBar = document.getElementById('alert-bar');
    if (d.alerts && d.alerts.length) {
      alertBar.textContent = '⚠ ' + d.alerts.join(' · ');
      alertBar.style.display = 'block';
    } else {
      alertBar.style.display = 'none';
    }

    if (d.history) {
      drawSpark('spark-load', d.history.load, Math.max(...d.history.load, 1.0));
      drawSpark('spark-mem', d.history.mem, 100);
    }

    const active = d.services.filter(s => s.status === 'started').length;
    document.getElementById('svc-kpi').textContent = `${active} / ${d.services.length}`;
    document.getElementById('svc-kpi-sub').textContent = active === d.services.length ? 'All services healthy' : `${d.services.length - active} stopped`;
    document.getElementById('svc-summary').textContent = `${active} running`;
    document.getElementById('services').innerHTML = d.services.map(s => {
      const n = escapeHtml(s.name);
      const st = escapeHtml(s.status);
      const canStart = s.status !== 'started';
      const canStop = s.status === 'started' && !s.protected;
      return `<div class="svc-row">
        <span class="svc-name">${n}</span>
        <span class="badge ${st}">${st}</span>
        <div class="svc-actions">
          <button class="btn" onclick="controlService('${n}','start')" ${canStart ? '' : 'disabled'}>Start</button>
          <button class="btn" onclick="controlService('${n}','restart')">Restart</button>
          <button class="btn btn-stop" onclick="controlService('${n}','stop')" ${canStop ? '' : 'disabled'}>Stop</button>
        </div>
      </div>`;
    }).join('');

    document.getElementById('processes').innerHTML = d.processes.map(p => {
      const pid = escapeHtml(p.pid);
      const cmd = escapeHtml(p.cmd);
      return `<tr>
        <td class="mono" style="color:var(--subtle)">${pid}</td>
        <td class="mono"><strong>${cmd}</strong></td>
        <td><span class="pill-user">${escapeHtml(p.user)}</span></td>
        <td class="num"><strong>${escapeHtml(p.mem_mb)}</strong></td>
        <td class="num" style="color:var(--muted)">${escapeHtml(p.mem_pct)}</td>
        <td class="num" style="color:var(--muted)">${escapeHtml(p.cpu_pct)}</td>
        <td class="num"><button class="btn btn-kill" onclick="killProcess(${pid},'${cmd}')" ${p.protected ? 'disabled title="Protected process"' : ''}>Kill</button></td>
      </tr>`;
    }).join('');

    document.getElementById('updated').textContent = new Date().toTimeString().slice(0, 8);
  } catch (e) {}
}

async function loadNetwork() {
  try {
    const res = await fetch('/api/network');
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('net-ifaces').innerHTML = (d.interfaces || []).map(i =>
      `<tr><td class="mono"><strong>${escapeHtml(i.name)}</strong></td><td class="mono">${escapeHtml(i.addrs)}</td><td><span class="badge ${escapeHtml(i.state)}">${escapeHtml(i.state)}</span></td></tr>`
    ).join('') || '<tr><td colspan="3" style="color:var(--muted)">No interfaces</td></tr>';

    const ports = d.ports || [];
    document.getElementById('port-count').textContent = `${ports.length} open · Auto 15s`;
    document.getElementById('net-ports').innerHTML = ports.map(p =>
      `<tr><td class="mono">${escapeHtml(p.proto)}</td><td class="mono"><strong>${escapeHtml(p.local)}</strong></td><td><span class="badge ${escapeHtml(p.state)}">${escapeHtml(p.state)}</span></td></tr>`
    ).join('') || '<tr><td colspan="3" style="color:var(--muted)">No listening ports</td></tr>';
  } catch (e) {}
}

async function loadLog() {
  const key = document.getElementById('log-select').value;
  try {
    const res = await fetch('/api/logs?file=' + encodeURIComponent(key));
    const d = await res.json();
    const box = document.getElementById('log-content');
    box.textContent = res.ok ? (d.content || '(empty)') : ('Error: ' + (d.error || res.status));
    box.scrollTop = box.scrollHeight;
  } catch (e) {
    document.getElementById('log-content').textContent = 'Failed to load log';
  }
}

document.getElementById('net-refresh').addEventListener('click', loadNetwork);
document.getElementById('log-select').addEventListener('change', loadLog);
document.getElementById('log-refresh').addEventListener('click', loadLog);

refresh();
loadNetwork();
loadLog();
setInterval(refresh, 3000);
setInterval(loadNetwork, 15000);
</script>
</body>
</html>"""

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

    def _check_auth(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
            user, passwd = decoded.split(":", 1)
            return hmac.compare_digest(user, AUTH_USER) and hmac.compare_digest(passwd, AUTH_PASS)
        except Exception:
            return False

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

        if not self._check_auth():
            self._require_auth()
            return

        if parsed.path == "/api/stats":
            self._send_json(200, get_system_stats())
        elif parsed.path == "/api/network":
            self._send_json(200, get_network_info())
        elif parsed.path == "/api/backup":
            self._send_json(
                200,
                build_backup_payload(),
                {"Content-Disposition": 'attachment; filename="server-studio-backup.json"'}
            )
        elif parsed.path == "/api/logs":
            qs = parse_qs(parsed.query)
            key = qs.get("file", ["server-studio.err"])[0]
            content, err = tail_log(key, 100)
            if err:
                self._send_json(400, {"error": err})
            else:
                self._send_json(200, {"file": key, "content": content})
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_PAGE.encode())

    def do_POST(self):
        parsed = urlparse(self.path)
        if not self._check_auth():
            self._require_auth()
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        if parsed.path == "/api/service":
            name = body.get("name")
            action = body.get("action")
            if name not in ALLOWED_SERVICES or action not in ("start", "stop", "restart"):
                self._send_json(400, {"error": "Invalid service or action"})
                return
            if action == "stop" and name in PROTECTED_SERVICES:
                self._send_json(403, {"error": f"Cannot stop protected service: {name}"})
                return
            try:
                res = subprocess.run(["rc-service", name, action], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    self._send_json(500, {"error": res.stderr.strip() or res.stdout.strip() or "Command failed"})
                else:
                    self._send_json(200, {"ok": True, "service": name, "action": action})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
        elif parsed.path == "/api/process/kill":
            pid = body.get("pid")
            cmd = str(body.get("cmd", ""))
            if not isinstance(pid, int) or pid <= 1 or pid == SELF_PID:
                self._send_json(400, {"error": "Cannot terminate protected PID"})
                return
            if cmd in PROTECTED_CMDS:
                self._send_json(403, {"error": f"Protected process: {cmd}"})
                return
            try:
                os.kill(pid, signal.SIGTERM)
                self._send_json(200, {"ok": True, "pid": pid})
            except ProcessLookupError:
                self._send_json(404, {"error": "Process not found"})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

if __name__ == "__main__":
    print(f"Server Studio (v1.5 Laptop Console) running on http://0.0.0.0:{PORT}", flush=True)
    http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
