import http.server
import json
import os
import shutil
import subprocess

PORT = 8000

def get_top_processes(limit=8):
    # ใช้ ps ของ BusyBox / Alpine Linux (หากไม่มี %cpu/%mem ในบางเวอร์ชันจะ fallback เป็น rss/args)
    try:
        res = subprocess.run(
            ["ps", "-eo", "pid,user,comm,rss,%mem,%cpu", "--sort=-rss"],
            capture_output=True, text=True, timeout=2
        )
        lines = res.stdout.strip().splitlines()
        if len(lines) > 1:
            procs = []
            for line in lines[1:limit+1]:
                parts = line.split(None, 5)
                if len(parts) == 6:
                    pid, user, cmd, rss_kb, mem_pct, cpu_pct = parts
                    rss_mb = round(int(rss_kb) / 1024, 1)
                    procs.append({
                        "pid": pid,
                        "user": user,
                        "cmd": cmd,
                        "mem_mb": f"{rss_mb} MB",
                        "mem_pct": f"{mem_pct}%",
                        "cpu_pct": f"{cpu_pct}%"
                    })
            return procs
    except Exception:
        pass

    # Fallback สำหรับ BusyBox ps แบบย่อ
    res = subprocess.run(["ps", "-o", "pid,user,comm,rss"], capture_output=True, text=True)
    lines = res.stdout.strip().splitlines()
    items = []
    for line in lines[1:]:
        parts = line.split(None, 3)
        if len(parts) == 4:
            pid, user, cmd, rss = parts
            rss_val = int(rss) if rss.isdigit() else 0
            items.append((rss_val, pid, user, cmd))
    items.sort(reverse=True)
    return [
        {
            "pid": pid,
            "user": user,
            "cmd": cmd,
            "mem_mb": f"{round(rss_val/1024, 1)} MB",
            "mem_pct": "-",
            "cpu_pct": "-"
        }
        for rss_val, pid, user, cmd in items[:limit]
    ]

def get_system_stats():
    # Uptime
    with open("/proc/uptime") as f:
        up_sec = int(float(f.readline().split()[0]))
    h, m = divmod(up_sec // 60, 60)
    uptime = f"{h}h {m}m"

    # Load Average
    load1, load5, load15 = os.getloadavg()

    # Memory (/proc/meminfo)
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            parts = line.split(":")
            if len(parts) == 2:
                mem[parts[0].strip()] = int(parts[1].strip().split()[0])
    mem_total = mem.get("MemTotal", 1) // 1024
    mem_avail = mem.get("MemAvailable", 0) // 1024
    mem_used = mem_total - mem_avail
    mem_pct = round((mem_used / mem_total) * 100, 1)

    # Disk (/)
    du = shutil.disk_usage("/")
    disk_total = round(du.total / (1024**3), 2)
    disk_used = round(du.used / (1024**3), 2)
    disk_pct = round((du.used / du.total) * 100, 1)

    # Services (OpenRC)
    services = []
    for svc in ["sshd", "networking", "crond", "syslog"]:
        res = subprocess.run(["rc-service", svc, "status"], capture_output=True, text=True)
        status = "started" if res.returncode == 0 else "stopped"
        services.append({"name": svc, "status": status})

    return {
        "hostname": os.uname().nodename,
        "uptime": uptime,
        "load": f"{load1:.2f} / {load5:.2f} / {load15:.2f}",
        "mem": {"used": mem_used, "total": mem_total, "pct": mem_pct},
        "disk": {"used": disk_used, "total": disk_total, "pct": disk_pct},
        "services": services,
        "processes": get_top_processes(8),
    }

HTML_PAGE = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Alpine Server Studio</title>
<style>
  :root { --bg: #f6f6f4; --card: #ffffff; --text: #1c1c1e; --muted: #6e6e73; --border: #e5e5ea; --ok: #2e7d32; --off: #9e9e9e; }
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); padding: 24px; }
  .wrap { max-width: 780px; margin: 0 auto; }
  header { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 20px; border-bottom: 1px solid var(--border); padding-bottom: 12px; }
  h1 { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -0.01em; }
  .meta { font-size: 13px; color: var(--muted); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin-bottom: 16px; }
  .grid .card { margin-bottom: 0; }
  .label { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; margin-bottom: 6px; }
  .val { font-size: 22px; font-weight: 600; }
  .sub { font-size: 12px; color: var(--muted); margin-top: 4px; }
  .bar { height: 6px; background: #ececee; border-radius: 3px; overflow: hidden; margin-top: 10px; }
  .fill { height: 100%; background: #1c1c1e; transition: width 0.3s; }
  .svc-row { display: flex; justify-content: space-between; align-items: center; padding: 10px 0; border-bottom: 1px solid var(--border); font-size: 14px; }
  .svc-row:last-child { border-bottom: none; }
  .badge { font-size: 12px; padding: 2px 8px; border-radius: 99px; border: 1px solid var(--border); }
  .started { color: var(--ok); border-color: #c8e6c9; background: #f1f8e9; }
  .stopped { color: var(--off); background: #f5f5f5; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; padding: 6px 8px; border-bottom: 1px solid var(--border); font-weight: 600; }
  td { padding: 8px; border-bottom: 1px solid var(--border); font-variant-numeric: tabular-nums; }
  tr:last-child td { border-bottom: none; }
  .num { text-align: right; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1 id="host">codeos</h1>
    <div class="meta">Uptime: <span id="uptime">-</span></div>
  </header>
  <div class="grid">
    <div class="card">
      <div class="label">Load Average</div>
      <div class="val" id="load">-</div>
      <div class="sub">1m / 5m / 15m</div>
    </div>
    <div class="card">
      <div class="label">Memory (RAM)</div>
      <div class="val" id="mem-pct">-</div>
      <div class="sub" id="mem-sub">-</div>
      <div class="bar"><div class="fill" id="mem-bar" style="width:0%"></div></div>
    </div>
    <div class="card">
      <div class="label">Disk (/)</div>
      <div class="val" id="disk-pct">-</div>
      <div class="sub" id="disk-sub">-</div>
      <div class="bar"><div class="fill" id="disk-bar" style="width:0%"></div></div>
    </div>
  </div>
  <div class="card">
    <div class="label" style="margin-bottom:8px">OpenRC Services</div>
    <div id="services">-</div>
  </div>
  <div class="card">
    <div class="label" style="margin-bottom:8px">Top Processes (by RAM)</div>
    <table>
      <thead>
        <tr>
          <th>PID</th>
          <th>Process</th>
          <th>User</th>
          <th class="num">RAM</th>
          <th class="num">%MEM</th>
          <th class="num">%CPU</th>
        </tr>
      </thead>
      <tbody id="processes">
        <tr><td colspan="6" style="color:var(--muted)">Loading...</td></tr>
      </tbody>
    </table>
  </div>
</div>
<script>
async function refresh() {
  const res = await fetch('/api/stats');
  const d = await res.json();
  document.getElementById('host').textContent = d.hostname;
  document.getElementById('uptime').textContent = d.uptime;
  document.getElementById('load').textContent = d.load;
  document.getElementById('mem-pct').textContent = d.mem.pct + '%';
  document.getElementById('mem-sub').textContent = d.mem.used + ' MB / ' + d.mem.total + ' MB';
  document.getElementById('mem-bar').style.width = d.mem.pct + '%';
  document.getElementById('disk-pct').textContent = d.disk.pct + '%';
  document.getElementById('disk-sub').textContent = d.disk.used + ' GB / ' + d.disk.total + ' GB';
  document.getElementById('disk-bar').style.width = d.disk.pct + '%';
  document.getElementById('services').innerHTML = d.services.map(s =>
    `<div class="svc-row"><span>${s.name}</span><span class="badge ${s.status}">${s.status}</span></div>`
  ).join('');
  document.getElementById('processes').innerHTML = d.processes.map(p =>
    `<tr>
      <td class="mono">${p.pid}</td>
      <td class="mono"><strong>${p.cmd}</strong></td>
      <td>${p.user}</td>
      <td class="num">${p.mem_mb}</td>
      <td class="num">${p.mem_pct}</td>
      <td class="num">${p.cpu_pct}</td>
    </tr>`
  ).join('');
}
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>"""

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/stats":
            data = json.dumps(get_system_stats()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_PAGE.encode())
    def log_message(self, fmt, *args):
        pass

if __name__ == "__main__":
    print(f"Server Studio running on http://0.0.0.0:{PORT}")
    http.server.HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
