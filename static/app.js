const root = document.documentElement;
const savedTheme = localStorage.getItem('theme') || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
root.setAttribute('data-theme', savedTheme);
document.getElementById('theme-toggle').addEventListener('click', () => {
  const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  root.setAttribute('data-theme', next);
  localStorage.setItem('theme', next);
});

let toastTimer, rawLogText = '';
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function setBar(id, pct) {
  const el = document.getElementById(id);
  const v = Math.min(Math.max(pct, 0), 100);
  el.style.width = v + '%';
  el.style.background = v >= 85 ? 'var(--danger)' : v >= 70 ? 'var(--warn)' : 'var(--bar-fill)';
}
function drawSpark(id, data, maxOverride) {
  const svg = document.getElementById(id);
  if (!svg || !data || data.length < 2) { if (svg) svg.innerHTML = ''; return; }
  const max = maxOverride || Math.max(...data, 0.5);
  const pts = data.map((v, i) => `${((i / (data.length - 1)) * 100).toFixed(1)},${(27 - (Math.min(v, max) / (max || 1)) * 23).toFixed(1)}`);
  const line = pts.join(' ');
  svg.innerHTML = `<polygon points="0,30 ${line} 100,30" fill="var(--spark-fill)" /><polyline points="${line}" fill="none" stroke="var(--spark-stroke)" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" />`;
}
async function controlService(name, action) {
  if ((action === 'stop' || action === 'restart') && !confirm(`ยืนยันคำสั่ง ${action.toUpperCase()} สำหรับ service "${name}" ?`)) return;
  try {
    const res = await fetch('/api/service', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({name, action}) });
    const d = await res.json();
    showToast(res.ok ? `${name}: ${action} OK` : ('Error: ' + (d.error || res.status)));
    setTimeout(refresh, 400); setTimeout(loadAudit, 500);
  } catch (e) { showToast('Request failed'); }
}
async function killProcess(pid, cmd) {
  if (!confirm(`ยืนยันส่ง SIGTERM เพื่อปิด process "${cmd}" (PID ${pid}) ?`)) return;
  try {
    const res = await fetch('/api/process/kill', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({pid: Number(pid), cmd}) });
    const d = await res.json();
    showToast(res.ok ? `Terminated PID ${pid}` : ('Error: ' + (d.error || res.status)));
    setTimeout(refresh, 500); setTimeout(loadAudit, 600);
  } catch (e) { showToast('Request failed'); }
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
    if (d.alerts && d.alerts.length) { alertBar.textContent = '⚠ ' + d.alerts.join(' · '); alertBar.style.display = 'block'; }
    else { alertBar.style.display = 'none'; }
    if (d.history) {
      drawSpark('spark-load', d.history.load, Math.max(...d.history.load, 1.0));
      drawSpark('spark-mem', d.history.mem, 100);
    }
    const active = d.services.filter(s => s.status === 'started').length;
    document.getElementById('svc-kpi').textContent = `${active} / ${d.services.length}`;
    document.getElementById('svc-kpi-sub').textContent = active === d.services.length ? 'All services healthy' : `${d.services.length - active} stopped`;
    document.getElementById('svc-summary').textContent = `${active} running`;
    document.getElementById('services').innerHTML = d.services.map(s => {
      const n = escapeHtml(s.name), st = escapeHtml(s.status);
      return `<div class="svc-row"><span class="svc-name">${n}</span><span class="badge ${st}">${st}</span><div class="svc-actions"><button class="btn" onclick="controlService('${n}','start')" ${s.status !== 'started' ? '' : 'disabled'}>Start</button><button class="btn" onclick="controlService('${n}','restart')">Restart</button><button class="btn btn-stop" onclick="controlService('${n}','stop')" ${s.status === 'started' && !s.protected ? '' : 'disabled'}>Stop</button></div></div>`;
    }).join('');
    document.getElementById('processes').innerHTML = d.processes.map(p => {
      const pid = escapeHtml(p.pid), cmd = escapeHtml(p.cmd);
      return `<tr><td class="mono" style="color:var(--subtle)">${pid}</td><td class="mono"><strong>${cmd}</strong></td><td><span class="pill-user">${escapeHtml(p.user)}</span></td><td class="num"><strong>${escapeHtml(p.mem_mb)}</strong></td><td class="num" style="color:var(--muted)">${escapeHtml(p.mem_pct)}</td><td class="num" style="color:var(--muted)">${escapeHtml(p.cpu_pct)}</td><td class="num"><button class="btn btn-kill" onclick="killProcess(${pid},'${cmd}')" ${p.protected ? 'disabled title="Protected process"' : ''}>Kill</button></td></tr>`;
    }).join('');
    document.getElementById('updated').textContent = new Date().toTimeString().slice(0, 8);
  } catch (e) {}
}
async function loadNetwork() {
  try {
    const res = await fetch('/api/network');
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('net-ifaces').innerHTML = (d.interfaces || []).map(i => `<tr><td class="mono"><strong>${escapeHtml(i.name)}</strong></td><td class="mono">${escapeHtml(i.addrs)}</td><td><span class="badge ${escapeHtml(i.state)}">${escapeHtml(i.state)}</span></td></tr>`).join('') || '<tr><td colspan="3" style="color:var(--muted)">No interfaces</td></tr>';
    const ports = d.ports || [];
    document.getElementById('port-count').textContent = `${ports.length} open · Auto 15s`;
    document.getElementById('net-ports').innerHTML = ports.map(p => `<tr><td class="mono">${escapeHtml(p.proto)}</td><td class="mono"><strong>${escapeHtml(p.local)}</strong></td><td><span class="badge ${escapeHtml(p.state)}">${escapeHtml(p.state)}</span></td></tr>`).join('') || '<tr><td colspan="3" style="color:var(--muted)">No listening ports</td></tr>';
  } catch (e) {}
}
function renderLog() {
  const q = document.getElementById('log-filter').value.trim().toLowerCase();
  const box = document.getElementById('log-content');
  if (!q) { box.textContent = rawLogText; }
  else {
    const filtered = rawLogText.split('\n').filter(line => line.toLowerCase().includes(q));
    box.textContent = filtered.length ? filtered.join('\n') : `(No lines matching "${q}")`;
  }
  box.scrollTop = box.scrollHeight;
}
async function loadLog() {
  const key = document.getElementById('log-select').value;
  try {
    const res = await fetch('/api/logs?file=' + encodeURIComponent(key));
    const d = await res.json();
    rawLogText = res.ok ? (d.content || '(empty)') : ('Error: ' + (d.error || res.status));
    renderLog();
  } catch (e) { rawLogText = 'Failed to load log'; renderLog(); }
}
async function loadAudit() {
  try {
    const res = await fetch('/api/audit');
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('audit-rows').innerHTML = (d.items || []).map(a => `<tr><td class="mono" style="color:var(--subtle)">${escapeHtml(a.time.slice(5))}</td><td><span class="pill-user">${escapeHtml(a.actor)}</span></td><td class="mono">${escapeHtml(a.action)}</td><td class="mono"><strong>${escapeHtml(a.target)}</strong></td><td><span class="badge ${escapeHtml(a.status)}" title="${escapeHtml(a.detail)}">${escapeHtml(a.status)}</span></td></tr>`).join('') || '<tr><td colspan="5" style="color:var(--muted)">No actions recorded yet</td></tr>';
  } catch (e) {}
}
function switchTab(tab) {
  const isLogs = tab === 'logs';
  document.getElementById('tab-logs').classList.toggle('active', isLogs);
  document.getElementById('tab-audit').classList.toggle('active', !isLogs);
  document.getElementById('log-toolbar').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-toolbar').classList.toggle('hidden', isLogs);
  document.getElementById('log-content').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-panel').classList.toggle('hidden', isLogs);
  if (!isLogs) loadAudit();
}
document.getElementById('tab-logs').addEventListener('click', () => switchTab('logs'));
document.getElementById('tab-audit').addEventListener('click', () => switchTab('audit'));
document.getElementById('log-filter').addEventListener('input', renderLog);
document.getElementById('net-refresh').addEventListener('click', loadNetwork);
document.getElementById('log-select').addEventListener('change', loadLog);
document.getElementById('log-refresh').addEventListener('click', loadLog);
document.getElementById('audit-refresh').addEventListener('click', loadAudit);
refresh(); loadNetwork(); loadLog(); loadAudit();
setInterval(refresh, 3000); setInterval(loadNetwork, 15000);

async function loadMaintenance() {
  try {
    const res = await fetch('/api/maintenance');
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('maint-apk-count').textContent = d.apk_count || 0;
    document.getElementById('maint-apk').textContent = (d.apk_updates && d.apk_updates.length) ? d.apk_updates.join('\n') : 'System is up to date';
    document.getElementById('maint-disk').innerHTML = (d.disk_dirs || []).map(x =>
      `<tr><td class="mono">${escapeHtml(x.path)}</td><td class="num mono"><strong>${escapeHtml(x.size)}</strong></td></tr>`
    ).join('') || '<tr><td colspan="2" style="color:var(--muted)">No data</td></tr>';
    document.getElementById('maint-cron').textContent = (d.crons && d.crons.length) ? d.crons.join('\n') : '(No active cron jobs)';
  } catch (e) {}
}

function switchTab(tab) {
  const isLogs = tab === 'logs', isAudit = tab === 'audit', isMaint = tab === 'maint';
  document.getElementById('tab-logs').classList.toggle('active', isLogs);
  document.getElementById('tab-audit').classList.toggle('active', isAudit);
  document.getElementById('tab-maint').classList.toggle('active', isMaint);
  document.getElementById('log-toolbar').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-toolbar').classList.toggle('hidden', !isAudit);
  document.getElementById('maint-toolbar').classList.toggle('hidden', !isMaint);
  document.getElementById('log-content').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-panel').classList.toggle('hidden', !isAudit);
  document.getElementById('maint-panel').classList.toggle('hidden', !isMaint);
  if (isAudit) loadAudit();
  if (isMaint) loadMaintenance();
}

document.getElementById('tab-maint').addEventListener('click', () => switchTab('maint'));
document.getElementById('maint-refresh').addEventListener('click', loadMaintenance);

document.getElementById('logout-btn').addEventListener('click', async () => {
  await fetch('/api/logout', { method: 'POST' });
  window.location.href = '/login';
});

// Auto-redirect to /login if session expires (401)
const _origFetch = window.fetch;
window.fetch = async (...args) => {
  const res = await _origFetch(...args);
  if (res.status === 401 && !String(args[0]).includes('/api/login')) {
    window.location.href = '/login';
  }
  return res;
};

async function loadSettings() {
  try {
    const res = await fetch('/api/settings');
    if (!res.ok) return;
    const d = await res.json();
    const m = document.getElementById('cfg-mem');
    const dk = document.getElementById('cfg-disk');
    if (m) m.value = d.mem_alert_pct;
    if (dk) dk.value = d.disk_alert_pct;
  } catch (e) {}
}

document.getElementById('cfg-save').addEventListener('click', async () => {
  const mem = Number(document.getElementById('cfg-mem').value);
  const disk = Number(document.getElementById('cfg-disk').value);
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mem_alert_pct: mem, disk_alert_pct: disk })
    });
    const d = await res.json();
    showToast(res.ok ? `Saved alerts: RAM >= ${d.mem_alert_pct}%, Disk >= ${d.disk_alert_pct}%` : ('Error: ' + (d.error || res.status)));
    setTimeout(refresh, 300);
  } catch (e) { showToast('Failed to save settings'); }
});

loadSettings();

async function loadConfig() {
  const key = (document.getElementById('cfg-select') || {}).value || 'hosts';
  const box = document.getElementById('cfg-content');
  if (!box) return;
  try {
    const res = await fetch('/api/config?file=' + encodeURIComponent(key));
    const d = await res.json();
    box.textContent = res.ok ? (d.content || '(empty)') : ('Error: ' + (d.error || res.status));
  } catch (e) {
    box.textContent = 'Failed to load config';
  }
}

function switchTab(tab) {
  const isLogs = tab === 'logs';
  const isAudit = tab === 'audit';
  const isMaint = tab === 'maint';
  const isCfg = tab === 'config';

  document.getElementById('tab-logs').classList.toggle('active', isLogs);
  document.getElementById('tab-audit').classList.toggle('active', isAudit);
  document.getElementById('tab-maint').classList.toggle('active', isMaint);
  document.getElementById('tab-config').classList.toggle('active', isCfg);

  document.getElementById('log-toolbar').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-toolbar').classList.toggle('hidden', !isAudit);
  document.getElementById('maint-toolbar').classList.toggle('hidden', !isMaint);
  document.getElementById('cfg-toolbar').classList.toggle('hidden', !isCfg);

  document.getElementById('log-content').classList.toggle('hidden', !isLogs);
  document.getElementById('audit-panel').classList.toggle('hidden', !isAudit);
  document.getElementById('maint-panel').classList.toggle('hidden', !isMaint);
  document.getElementById('cfg-content').classList.toggle('hidden', !isCfg);

  if (isAudit) loadAudit();
  if (isMaint) { loadMaintenance(); loadSettings(); }
  if (isCfg) loadConfig();
}

document.getElementById('tab-config').addEventListener('click', () => switchTab('config'));
document.getElementById('cfg-select').addEventListener('change', loadConfig);
document.getElementById('cfg-refresh').addEventListener('click', loadConfig);

document.addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const tag = (e.target && e.target.tagName) || '';
  const isTyping = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';

  if (e.key === '/' && !isTyping) {
    e.preventDefault();
    switchTab('logs');
    const inp = document.getElementById('log-filter');
    if (inp) inp.focus();
    return;
  }
  if (isTyping) return;

  if (e.key === '1') switchTab('logs');
  else if (e.key === '2') switchTab('audit');
  else if (e.key === '3') switchTab('maint');
  else if (e.key === '4') switchTab('config');
  else if (e.key === 'r' || e.key === 'R') {
    refresh();
    loadNetwork();
    if (!document.getElementById('log-content').classList.contains('hidden')) loadLog();
    if (!document.getElementById('audit-panel').classList.contains('hidden')) loadAudit();
    if (!document.getElementById('maint-panel').classList.contains('hidden')) loadMaintenance();
    if (!document.getElementById('cfg-content').classList.contains('hidden')) loadConfig();
    showToast('Refreshed');
  } else if (e.key === 'd' || e.key === 'D') {
    document.getElementById('theme-toggle').click();
  } else if (e.key === '?') {
    showToast('Keys: 1-4 tabs · / filter · r refresh · d theme');
  }
});
