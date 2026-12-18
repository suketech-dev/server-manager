const $ = (id) => document.getElementById(id);
const on = (id, evt, fn) => { const el = $(id); if (el) el.addEventListener(evt, fn); };
const setText = (id, text) => { const el = $(id); if (el) el.textContent = text; };

let isRedirectingToLogin = false;
const _origFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : (input && input.url) || '';
  const res = await _origFetch(input, init);
  if (res.status === 401 && !url.includes('/api/login') && !isRedirectingToLogin) {
    isRedirectingToLogin = true;
    window.location.href = '/login';
  }
  return res;
};

async function readJsonSafe(res) {
  const ct = res.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    const body = await res.text().catch(() => '');
    const snippet = body.replace(/\s+/g, ' ').trim().slice(0, 100);
    throw new Error(`HTTP ${res.status}${snippet ? ': ' + snippet : ''}`);
  }
  return res.json();
}

const root = document.documentElement;
let savedTheme = 'light';
try { savedTheme = localStorage.getItem('theme') || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'); } catch {}
root.setAttribute('data-theme', savedTheme);
on('theme-toggle', 'click', () => {
  const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  root.setAttribute('data-theme', next);
  try { localStorage.setItem('theme', next); } catch {}
});

let toastTimer;
let rawLogText = '';
let auditController = null;
let auditDebounceTimer = null;
let settingsDirty = false;
let refreshInFlight = false;
let networkInFlight = false;

function showToast(msg) {
  const el = $('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

let memAlertPct = 85;
let diskAlertPct = 85;

function setBar(id, pct, threshold) {
  const el = $(id);
  if (!el) return;
  const v = Math.min(Math.max(Number(pct) || 0, 0), 100);
  const parsedThr = (threshold === null || threshold === undefined || threshold === '') ? NaN : Number(threshold);
  const dangerAt = Number.isFinite(parsedThr) && parsedThr > 0 ? parsedThr : 85;
  const warnAt = Math.max(10, dangerAt - 15);
  el.style.width = v + '%';
  el.style.background = v >= dangerAt ? 'var(--color-danger, var(--danger, #c7162b))'
    : v >= warnAt ? 'var(--color-warn, var(--warn, #a65200))'
    : 'var(--color-accent, var(--bar-fill, #e95420))';
}

function drawSpark(id, data, maxOverride) {
  const svg = $(id);
  if (!svg || !data || data.length < 2) { if (svg) svg.innerHTML = ''; return; }
  const max = maxOverride || Math.max(...data, 0.5);
  const pts = data.map((v, i) => `${((i / (data.length - 1)) * 100).toFixed(1)},${(27 - (Math.min(v, max) / (max || 1)) * 23).toFixed(1)}`);
  const line = pts.join(' ');
  svg.innerHTML = `<polygon points="0,30 ${line} 100,30" fill="var(--spark-fill)" /><polyline points="${line}" fill="none" stroke="var(--spark-stroke)" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" />`;
}

async function controlService(name, action) {
  if ((action === 'stop' || action === 'restart') && !confirm(`ยืนยันคำสั่ง ${action.toUpperCase()} สำหรับ service "${name}" ?`)) return;
  try {
    const res = await fetch('/api/service', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, action })
    });
    const d = await readJsonSafe(res);
    showToast(res.ok ? `${name}: ${action} OK` : `Error: ${d.error || res.status}`);
    setTimeout(refresh, 400);
    setTimeout(loadAudit, 500);
  } catch (e) {
    showToast(`Service request failed: ${e.message}`);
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
    const d = await readJsonSafe(res);
    showToast(res.ok ? `Terminated PID ${pid}` : `Error: ${d.error || res.status}`);
    setTimeout(refresh, 500);
    setTimeout(loadAudit, 600);
  } catch (e) {
    showToast(`Kill request failed: ${e.message}`);
  }
}

on('services', 'click', (e) => {
  const btn = e.target.closest('button[data-svc][data-act]');
  if (btn && !btn.disabled) controlService(btn.dataset.svc, btn.dataset.act);
});
on('processes', 'click', (e) => {
  const btn = e.target.closest('button[data-kill-pid]');
  if (btn && !btn.disabled) killProcess(btn.dataset.killPid, btn.dataset.killCmd || '');
});

async function refresh() {
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    const res = await fetch('/api/stats');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    setText('host', d.hostname);
    setText('uptime', d.uptime);
    setText('load', d.load);
    setText('mem-pct', d.mem.pct + '%');
    setText('mem-sub', `${d.mem.used} / ${d.mem.total} MB`);
    setBar('mem-bar', d.mem.pct, memAlertPct);
    setText('disk-pct', d.disk.pct + '%');
    setText('disk-sub', `${d.disk.used} / ${d.disk.total} GB`);
    setBar('disk-bar', d.disk.pct, diskAlertPct);

    const alertBar = $('alert-bar');
    if (alertBar) {
      if (d.alerts && d.alerts.length) {
        alertBar.textContent = '⚠ ' + d.alerts.join(' · ');
        alertBar.style.display = 'block';
      } else {
        alertBar.style.display = 'none';
      }
    }

    if (d.history) {
      drawSpark('spark-load', d.history.load, Math.max(...d.history.load, 1.0));
      drawSpark('spark-mem', d.history.mem, 100);
    }

    const services = Array.isArray(d.services) ? d.services : [];
    const active = services.filter((s) => s.status === 'started').length;
    setText('svc-kpi', `${active} / ${services.length}`);
    setText('svc-kpi-sub', active === services.length ? 'All services healthy' : `${services.length - active} stopped`);
    setText('svc-summary', `${active} running`);

    const svcEl = $('services');
    if (svcEl) {
      svcEl.innerHTML = services.map((s) => {
        const n = escapeHtml(s.name);
        const st = escapeHtml(s.status);
        return `<div class="svc-row"><span class="svc-name">${n}</span><span class="badge ${st}">${st}</span><div class="svc-actions">` +
          `<button class="btn" type="button" data-svc="${n}" data-act="start" ${s.status !== 'started' ? '' : 'disabled'}>Start</button>` +
          `<button class="btn" type="button" data-svc="${n}" data-act="restart">Restart</button>` +
          `<button class="btn btn-stop" type="button" data-svc="${n}" data-act="stop" ${s.status === 'started' && !s.protected ? '' : 'disabled'}>Stop</button>` +
          `</div></div>`;
      }).join('');
    }

    const procEl = $('processes');
    if (procEl) {
      const procs = Array.isArray(d.processes) ? d.processes : [];
      procEl.innerHTML = procs.map((p) => {
        const pid = escapeHtml(p.pid);
        const cmd = escapeHtml(p.cmd);
        return `<tr><td class="mono" style="color:var(--subtle)">${pid}</td><td class="mono"><strong>${cmd}</strong></td>` +
          `<td><span class="pill-user">${escapeHtml(p.user)}</span></td>` +
          `<td class="num"><strong>${escapeHtml(p.mem_mb)}</strong></td>` +
          `<td class="num" style="color:var(--muted)">${escapeHtml(p.mem_pct)}</td>` +
          `<td class="num" style="color:var(--muted)">${escapeHtml(p.cpu_pct)}</td>` +
          `<td class="num"><button class="btn btn-kill" type="button" data-kill-pid="${pid}" data-kill-cmd="${cmd}" ${p.protected ? 'disabled title="Protected process"' : ''}>Kill</button></td></tr>`;
      }).join('') || '<tr><td colspan="7" style="color:var(--muted)">No processes</td></tr>';
    }

    setText('updated', new Date().toTimeString().slice(0, 8));
  } catch (e) {
    setText('updated', 'Error');
    const alertBar = $('alert-bar');
    if (alertBar) {
      alertBar.textContent = `⚠ Stats unavailable: ${e.message}`;
      alertBar.style.display = 'block';
    }
  } finally {
    refreshInFlight = false;
  }
}

async function loadNetwork() {
  if (networkInFlight) return;
  networkInFlight = true;
  try {
    const res = await fetch('/api/network');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const ifEl = $('net-ifaces');
    if (ifEl) {
      ifEl.innerHTML = (d.interfaces || []).map((i) =>
        `<tr><td class="mono"><strong>${escapeHtml(i.name)}</strong></td><td class="mono">${escapeHtml(i.addrs)}</td><td><span class="badge ${escapeHtml(i.state)}">${escapeHtml(i.state)}</span></td></tr>`
      ).join('') || '<tr><td colspan="3" style="color:var(--muted)">No interfaces</td></tr>';
    }

    const ports = d.ports || [];
    setText('port-count', `${ports.length} open · Auto 15s`);
    const portEl = $('net-ports');
    if (portEl) {
      portEl.innerHTML = ports.map((p) =>
        `<tr><td class="mono">${escapeHtml(p.proto)}</td><td class="mono"><strong>${escapeHtml(p.local)}</strong></td><td><span class="badge ${escapeHtml(p.state)}">${escapeHtml(p.state)}</span></td></tr>`
      ).join('') || '<tr><td colspan="3" style="color:var(--muted)">No listening ports</td></tr>';
    }
  } catch (e) {
    const msg = escapeHtml(`Failed to load network: ${e.message}`);
    const ifEl = $('net-ifaces');
    const portEl = $('net-ports');
    if (ifEl) ifEl.innerHTML = `<tr><td colspan="3" style="color:var(--danger)">${msg}</td></tr>`;
    if (portEl) portEl.innerHTML = `<tr><td colspan="3" style="color:var(--danger)">${msg}</td></tr>`;
  } finally {
    networkInFlight = false;
  }
}

function renderLog() {
  const q = (($('log-filter') || {}).value || '').trim().toLowerCase();
  const box = $('log-content');
  if (!box) return;
  if (!q) {
    box.textContent = rawLogText;
  } else {
    const filtered = rawLogText.split('\n').filter((line) => line.toLowerCase().includes(q));
    box.textContent = filtered.length ? filtered.join('\n') : `(No lines matching "${q}")`;
  }
  box.scrollTop = box.scrollHeight;
}

async function loadLog() {
  const key = ($('log-select') || {}).value || 'server-studio.err';
  try {
    const res = await fetch('/api/logs?file=' + encodeURIComponent(key));
    const d = await readJsonSafe(res);
    rawLogText = res.ok ? (d.content || '(empty)') : `Error: ${d.error || res.status}`;
  } catch (e) {
    rawLogText = `Failed to load log: ${e.message}`;
  }
  renderLog();
}

async function loadAudit() {
  const rowsEl = $('audit-rows');
  if (!rowsEl) return;

  if (auditController) auditController.abort();
  auditController = new AbortController();

  const st = ($('audit-status') || {}).value || '';
  const act = (($('audit-action') || {}).value || '').trim();
  const hasFilter = Boolean(st || act);
  const qs = new URLSearchParams({ limit: '50' });
  if (st) qs.set('status', st);
  if (act) qs.set('action', act);

  try {
    const res = await fetch('/api/audit?' + qs.toString(), { signal: auditController.signal });
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const items = Array.isArray(d.items) ? d.items : [];
    const emptyMsg = hasFilter ? 'No matching audit entries' : 'No actions recorded yet';
    rowsEl.innerHTML = items.map((a) => {
      const timeStr = String(a.time || '').slice(5) || '-';
      const detailText = a.detail ? String(a.detail) : '';
      const detailHtml = detailText ? `<div class="audit-detail">${escapeHtml(detailText)}</div>` : '';
      return `<tr>` +
        `<td class="mono" style="color:var(--subtle)">${escapeHtml(timeStr)}</td>` +
        `<td><span class="pill-user">${escapeHtml(a.actor || '-')}</span></td>` +
        `<td class="mono">${escapeHtml(a.action || '-')}</td>` +
        `<td class="mono"><strong>${escapeHtml(a.target || '-')}</strong></td>` +
        `<td><span class="badge ${escapeHtml(a.status || '')}" title="${escapeHtml(detailText)}">${escapeHtml(a.status || '-')}</span>${detailHtml}</td>` +
        `</tr>`;
    }).join('') || `<tr><td colspan="5" style="color:var(--muted)">${emptyMsg}</td></tr>`;
  } catch (e) {
    if (e.name === 'AbortError') return;
    rowsEl.innerHTML = `<tr><td colspan="5" style="color:var(--danger)">Failed to load audit: ${escapeHtml(e.message)}</td></tr>`;
  }
}

async function loadMaintenance() {
  try {
    const res = await fetch('/api/maintenance');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    setText('maint-apk-count', d.apk_count ?? 0);
    setText('maint-apk', (d.apk_updates && d.apk_updates.length) ? d.apk_updates.join('\n') : 'System is up to date');
    const diskEl = $('maint-disk');
    if (diskEl) {
      diskEl.innerHTML = (d.disk_dirs || []).map((x) =>
        `<tr><td class="mono">${escapeHtml(x.path)}</td><td class="num mono"><strong>${escapeHtml(x.size)}</strong></td></tr>`
      ).join('') || '<tr><td colspan="2" style="color:var(--muted)">No data</td></tr>';
    }
    setText('maint-cron', (d.crons && d.crons.length) ? d.crons.join('\n') : '(No active cron jobs)');
  } catch (e) {
    setText('maint-apk', `Failed to load maintenance: ${e.message}`);
    setText('maint-cron', `Failed to load cron jobs: ${e.message}`);
    const diskEl = $('maint-disk');
    if (diskEl) diskEl.innerHTML = `<tr><td colspan="2" style="color:var(--danger)">${escapeHtml(e.message)}</td></tr>`;
  }
}

async function loadSettings(force = false) {
  if (settingsDirty && !force) return;
  try {
    const res = await fetch('/api/settings');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const m = $('cfg-mem');
    const dk = $('cfg-disk');
    const wh = $('cfg-webhook');
    const cd = $('cfg-cd');
    memAlertPct = Number(d.mem_alert_pct ?? 85);
    diskAlertPct = Number(d.disk_alert_pct ?? 85);
    if (m) m.value = memAlertPct;
    if (dk) dk.value = d.disk_alert_pct ?? 85;
    if (wh) wh.value = d.webhook_url ?? '';
    if (cd) cd.value = d.webhook_cooldown_sec ?? 300;
    settingsDirty = false;
  } catch (e) {
    showToast(`Failed to load settings: ${e.message}`);
  }
}

['cfg-mem', 'cfg-disk', 'cfg-webhook', 'cfg-cd'].forEach((id) => {
  on(id, 'input', () => { settingsDirty = true; });
});

on('cfg-form', 'submit', async (e) => {
  e.preventDefault();
  const memRaw = ($('cfg-mem') || {}).value ?? '';
  const diskRaw = ($('cfg-disk') || {}).value ?? '';
  const webhook_url = (($('cfg-webhook') || {}).value || '').trim();
  const cdRaw = ($('cfg-cd') || {}).value ?? '';

  const mem = memRaw.trim() === '' ? NaN : Number(memRaw);
  const disk = diskRaw.trim() === '' ? NaN : Number(diskRaw);
  const webhook_cooldown_sec = cdRaw.trim() === '' ? NaN : Number(cdRaw);

  if (!Number.isFinite(mem) || mem < 10 || mem > 99) {
    showToast('RAM alert must be between 10 and 99');
    return;
  }
  if (!Number.isFinite(disk) || disk < 10 || disk > 99) {
    showToast('Disk alert must be between 10 and 99');
    return;
  }
  if (!Number.isFinite(webhook_cooldown_sec) || webhook_cooldown_sec < 30 || webhook_cooldown_sec > 86400) {
    showToast('Webhook cooldown must be between 30 and 86400 seconds');
    return;
  }
  if (webhook_url) {
    try {
      const parsed = new URL(webhook_url);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        showToast('Webhook URL must start with http:// or https://');
        return;
      }
    } catch {
      showToast('Invalid webhook URL format');
      return;
    }
  }

  const saveBtn = $('cfg-save');
  if (saveBtn) saveBtn.disabled = true;
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mem_alert_pct: mem, disk_alert_pct: disk, webhook_url, webhook_cooldown_sec })
    });
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    settingsDirty = false;
    memAlertPct = Number(d.mem_alert_pct ?? memAlertPct);
    diskAlertPct = Number(d.disk_alert_pct ?? diskAlertPct);
    const whStatus = d.webhook_url ? 'Webhook ON' : 'Webhook OFF';
    showToast(`Saved: RAM>=${d.mem_alert_pct}% Disk>=${d.disk_alert_pct}% CD=${d.webhook_cooldown_sec}s (${whStatus})`);
    setTimeout(refresh, 300);
  } catch (err) {
    showToast(`Failed to save settings: ${err.message}`);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
});

async function loadConfig() {
  const key = ($('cfg-select') || {}).value || 'hosts';
  const box = $('cfg-content');
  if (!box) return;
  try {
    const res = await fetch('/api/config?file=' + encodeURIComponent(key));
    const d = await readJsonSafe(res);
    box.textContent = res.ok ? (d.content || '(empty)') : `Error: ${d.error || res.status}`;
  } catch (e) {
    box.textContent = `Failed to load config: ${e.message}`;
  }
}

function switchTab(tab) {
  const isLogs = tab === 'logs';
  const isAudit = tab === 'audit';
  const isMaint = tab === 'maint';
  const isCfg = tab === 'config';

  const toggleClass = (id, cls, force) => { const el = $(id); if (el) el.classList.toggle(cls, force); };
  const setTab = (id, active) => {
    const el = $(id);
    if (!el) return;
    el.classList.toggle('active', active);
    el.setAttribute('aria-selected', active ? 'true' : 'false');
  };
  setTab('tab-logs', isLogs);
  setTab('tab-audit', isAudit);
  setTab('tab-maint', isMaint);
  setTab('tab-config', isCfg);

  toggleClass('log-toolbar', 'hidden', !isLogs);
  toggleClass('audit-toolbar', 'hidden', !isAudit);
  toggleClass('maint-toolbar', 'hidden', !isMaint);
  toggleClass('cfg-toolbar', 'hidden', !isCfg);

  toggleClass('log-content', 'hidden', !isLogs);
  toggleClass('audit-panel', 'hidden', !isAudit);
  toggleClass('maint-panel', 'hidden', !isMaint);
  toggleClass('cfg-content', 'hidden', !isCfg);

  if (isAudit) loadAudit();
  if (isMaint) { loadMaintenance(); loadSettings(false); }
  if (isCfg) loadConfig();
}

on('log-filter', 'input', renderLog);
on('net-refresh', 'click', loadNetwork);
on('log-select', 'change', loadLog);
on('log-refresh', 'click', loadLog);
on('audit-refresh', 'click', loadAudit);
on('audit-status', 'change', loadAudit);
on('audit-action', 'input', () => {
  clearTimeout(auditDebounceTimer);
  auditDebounceTimer = setTimeout(loadAudit, 280);
});
on('audit-action', 'keydown', (e) => {
  if (e.key === 'Enter') {
    clearTimeout(auditDebounceTimer);
    loadAudit();
  }
});
on('audit-clear', 'click', () => {
  const st = $('audit-status');
  const act = $('audit-action');
  if (st) st.value = '';
  if (act) act.value = '';
  clearTimeout(auditDebounceTimer);
  loadAudit();
});
on('maint-refresh', 'click', () => { loadMaintenance(); loadSettings(true); });
on('cfg-select', 'change', loadConfig);
on('cfg-refresh', 'click', loadConfig);

on('logout-btn', 'click', async () => {
  try {
    const res = await fetch('/api/logout', { method: 'POST' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    window.location.href = '/login';
  } catch (e) {
    showToast(`Logout failed: ${e.message}`);
  }
});

document.addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable)) return;

  if (e.key === '0' || e.key === 'o' || e.key === 'O') {
    setView('overview', true);
  } else if (e.key === '1') {
    setView('logs', true);
  } else if (e.key === '2') {
    setView('audit', true);
  } else if (e.key === '3') {
    setView('maint', true);
  } else if (e.key === '4') {
    setView('config', true);
  } else if (e.key === 'h' || e.key === 'H') {
    setView('history', true);
  } else if (e.key === 's' || e.key === 'S') {
    setView('storage', true);
  } else if (e.key === 'c' || e.key === 'C') {
    setView('cron', true);
  } else if (e.key === 'x' || e.key === 'X') {
    setView('security', true);
  } else if (e.key === '/') {
    e.preventDefault();
    setView('logs', true);
    setTimeout(() => { const lf = $('log-filter'); if (lf) lf.focus(); }, 50);
  } else if (e.key === 'r' || e.key === 'R') {
    const isVis = (id) => { const el = $(id); return el && !el.classList.contains('hidden'); };
    if (isVis('sec-history')) loadHistory();
    else if (isVis('sec-storage')) loadStorage();
    else if (isVis('sec-cron')) loadCron();
    else if (isVis('sec-security')) loadSecurity();
    else if (isVis('sec-fasttabs')) {
      if (isVis('log-content')) loadLog();
      if (isVis('audit-panel')) loadAudit();
      if (isVis('maint-panel')) loadMaintenance();
      if (isVis('cfg-content')) loadConfig();
    } else {
      refresh();
      loadNetwork();
    }
    showToast('Refreshed');
  } else if (e.key === 'd' || e.key === 'D') {
    const tb = $('theme-toggle');
    if (tb) tb.click();
  } else if (e.key === '?') {
    showToast('Keys: 0 home · 1-4 tabs · h/s/c/x views · / logs · r refresh · d theme');
  }
});

refresh();
loadNetwork();
loadLog();
loadAudit();
loadSettings(true);

setInterval(() => { if (!document.hidden) refresh(); }, 3000);
setInterval(() => { if (!document.hidden) loadNetwork(); }, 15000);

/* === Hash View Router === */
const _validViews = new Set(['overview', 'compute', 'network', 'history', 'storage', 'cron', 'security', 'logs', 'audit', 'maint', 'config']);
const _fastTabViews = new Set(['logs', 'audit', 'maint', 'config']);

function setView(view, updateHash = true) {
  const v = _validViews.has(view) ? view : 'overview';
  const secOverview = $('sec-overview');
  const secCompute = $('sec-compute');
  const secNetwork = $('sec-network');
  const secHistory = $('sec-history');
  const secStorage = $('sec-storage');
  const secCron = $('sec-cron');
  const secSecurity = $('sec-security');
  const secFastTabs = $('sec-fasttabs');

  const isOverview = v === 'overview';
  const isCompute = v === 'compute';
  const isNetwork = v === 'network';
  const isHistory = v === 'history';
  const isStorage = v === 'storage';
  const isCron = v === 'cron';
  const isSecurity = v === 'security';
  const isFastTab = _fastTabViews.has(v);

  if (secOverview) secOverview.classList.toggle('hidden', !isOverview);
  if (secCompute) secCompute.classList.toggle('hidden', !(isOverview || isCompute));
  if (secNetwork) secNetwork.classList.toggle('hidden', !(isOverview || isNetwork));
  if (secHistory) secHistory.classList.toggle('hidden', !isHistory);
  if (secStorage) secStorage.classList.toggle('hidden', !isStorage);
  if (secCron) secCron.classList.toggle('hidden', !isCron);
  if (secSecurity) secSecurity.classList.toggle('hidden', !isSecurity);
  if (secFastTabs) secFastTabs.classList.toggle('hidden', !isFastTab);

  // Sync sidebar active item
  document.querySelectorAll('.erp-nav .nav-item[data-view]').forEach((el) => {
    const active = el.getAttribute('data-view') === v;
    el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page');
    else el.removeAttribute('aria-current');
  });

  if (isFastTab) {
    switchTab(v);
  } else if (isNetwork) {
    loadNetwork();
  } else if (isHistory) {
    loadHistory();
  } else if (isStorage) {
    loadStorage();
  } else if (isCron) {
    loadCron();
  } else if (isSecurity) {
    loadSecurity();
  } else if (isOverview) {
    refresh();
  }

  if (updateHash && window.location.hash !== '#' + v) {
    window.history.pushState(null, '', '#' + v);
  }
}

// Intercept sidebar clicks for instant SPA switching
document.querySelectorAll('.erp-nav .nav-item[data-view]').forEach((el) => {
  el.addEventListener('click', (e) => {
    e.preventDefault();
    setView(el.getAttribute('data-view'), true);
    window.scrollTo({ top: 0, behavior: 'auto' });
  });
});

// Keep sidebar & hash in sync when clicking FastTab buttons inside #sec-fasttabs
[
  ['tab-logs', 'logs'],
  ['tab-audit', 'audit'],
  ['tab-maint', 'maint'],
  ['tab-config', 'config'],
].forEach(([btnId, viewName]) => {
  on(btnId, 'click', () => setView(viewName, true));
});

// Keyboard shortcuts: 0/o -> overview, 1-4 -> modules


window.addEventListener('hashchange', () => {
  const h = (window.location.hash || '#overview').replace(/^#/, '');
  setView(h, false);
});

// Apply initial view from URL hash (defaults to #overview)
setView((window.location.hash || '#overview').replace(/^#/, ''), false);


on('cfg-test-wh', 'click', async () => {
  const btn = $('cfg-test-wh');
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/settings/test-webhook', { method: 'POST' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) {
      showToast(`Test webhook OK (${d.detail || '200'})`);
    } else {
      showToast(`Test webhook failed: ${d.error || res.status}`);
    }
    setTimeout(loadAudit, 400);
  } catch (e) {
    showToast(`Test webhook error: ${e.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
});

/* === Metrics History & Trends (v2.6.0) === */
let currentHistoryRange = '1h';
let historyInFlight = false;
let lastHistoryData = null;
let historyResizeTimer = null;

function formatStatSummaryHtml(s, unit = '', decimals = 1) {
  if (!s || s.current === null || s.current === undefined) return 'No data yet';
  const f = (v) => (v === null || v === undefined ? '-' : Number(v).toFixed(decimals));
  return `<strong>Now ${escapeHtml(f(s.current))}${escapeHtml(unit)}</strong> · Avg ${escapeHtml(f(s.avg))}${escapeHtml(unit)} · Peak ${escapeHtml(f(s.max))}${escapeHtml(unit)} · Min ${escapeHtml(f(s.min))}${escapeHtml(unit)}`;
}

function drawTrendChart(svgId, points, key, opts = {}) {
  const svg = $(svgId);
  if (!svg) return;
  const W = Math.max(360, Math.round(svg.clientWidth || (svg.parentElement && svg.parentElement.clientWidth) || 640));
  const H = 155;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);

  const padL = 44, padR = 14, padT = 14, padB = 24;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const valid = (points || []).filter((pt) => pt[key] !== null && pt[key] !== undefined && Number.isFinite(Number(pt[key])));
  if (valid.length < 2) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" fill="var(--color-fg-muted)" font-size="12">Collecting samples (need at least 2 points)...</text>`;
    return;
  }

  const decimals = opts.decimals !== undefined ? opts.decimals : 1;
  const vals = valid.map((pt) => Number(pt[key]));
  const maxVal = opts.fixedMax || Math.max(1.0, Math.max(...vals) * 1.15);
  const unit = opts.unit || '';
  const yOf = (v) => padT + plotH - (Math.min(Math.max(v, 0), maxVal) / (maxVal || 1)) * plotH;
  const xOf = (i) => padL + (i / (valid.length - 1)) * plotW;

  const gridTicks = [0, maxVal / 2, maxVal];
  let gridSvg = '';
  gridTicks.forEach((gv) => {
    const y = yOf(gv).toFixed(1);
    const lbl = opts.fixedMax ? `${Math.round(gv)}${unit}` : gv.toFixed(2);
    gridSvg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--color-border)" stroke-width="1" stroke-dasharray="3,3" />`;
    gridSvg += `<text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" fill="var(--color-fg-muted)" font-size="11">${escapeHtml(lbl)}</text>`;
  });

  let threshSvg = '';
  if (opts.threshold && Number.isFinite(opts.threshold) && opts.threshold > 0 && opts.threshold <= maxVal) {
    const ty = yOf(opts.threshold).toFixed(1);
    threshSvg = `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--color-alert-line, #f87171)" stroke-width="1.3" stroke-dasharray="5,4" />`
      + `<text x="${W - padR - 4}" y="${Number(ty) - 5}" text-anchor="end" fill="var(--color-alert-line, #f87171)" font-size="11" font-weight="600">Alert ${opts.threshold}%</text>`;
  }

  const coords = valid.map((pt, i) => `${xOf(i).toFixed(1)},${yOf(Number(pt[key])).toFixed(1)}`);
  const polyLine = coords.join(' ');
  const areaPts = `${padL},${padT + plotH} ${polyLine} ${W - padR},${padT + plotH}`;

  const lastX = xOf(valid.length - 1).toFixed(1);
  const lastY = yOf(vals[vals.length - 1]).toFixed(1);
  const endDot = `<circle cx="${lastX}" cy="${lastY}" r="3.5" fill="var(--color-accent)" stroke="var(--color-surface)" stroke-width="1.5" />`;

  let hoverDots = '';
  valid.forEach((pt, i) => {
    const cx = xOf(i).toFixed(1);
    const cy = yOf(Number(pt[key])).toFixed(1);
    const tip = `${pt.label || ''} — ${Number(pt[key]).toFixed(decimals)}${unit}`;
    hoverDots += `<circle cx="${cx}" cy="${cy}" r="6" fill="transparent"><title>${escapeHtml(tip)}</title></circle>`;
  });

  const firstLbl = escapeHtml(valid[0].label || '');
  const midLbl = escapeHtml(valid[Math.floor(valid.length / 2)].label || '');
  const lastLbl = escapeHtml(valid[valid.length - 1].label || '');
  const xLabels = `
    <text x="${padL}" y="${H - 5}" text-anchor="start" fill="var(--color-fg-muted)" font-size="11">${firstLbl}</text>
    <text x="${(padL + W - padR) / 2}" y="${H - 5}" text-anchor="middle" fill="var(--color-fg-muted)" font-size="11">${midLbl}</text>
    <text x="${W - padR}" y="${H - 5}" text-anchor="end" fill="var(--color-fg-muted)" font-size="11">${lastLbl}</text>
  `;

  svg.innerHTML = `${gridSvg}${threshSvg}<polygon points="${areaPts}" fill="rgba(233, 84, 32, 0.18)" /><polyline points="${polyLine}" fill="none" stroke="var(--color-accent)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />${endDot}${hoverDots}${xLabels}`;
}

function renderHistoryCharts(d) {
  if (!d) return;
  const loadEl = $('hist-load-stats');
  const memEl = $('hist-mem-stats');
  const diskEl = $('hist-disk-stats');
  if (loadEl) loadEl.innerHTML = formatStatSummaryHtml(d.summary && d.summary.load1, '', 2);
  if (memEl) memEl.innerHTML = formatStatSummaryHtml(d.summary && d.summary.mem_pct, '%', 1);
  if (diskEl) diskEl.innerHTML = formatStatSummaryHtml(d.summary && d.summary.disk_pct, '%', 1);

  drawTrendChart('hist-load-svg', d.points, 'load1', { decimals: 2 });
  drawTrendChart('hist-mem-svg', d.points, 'mem_pct', { fixedMax: 100, unit: '%', decimals: 1, threshold: memAlertPct });
  drawTrendChart('hist-disk-svg', d.points, 'disk_pct', { fixedMax: 100, unit: '%', decimals: 1, threshold: diskAlertPct });
}

async function loadHistory(range) {
  if (range) currentHistoryRange = range;
  if (historyInFlight) return;
  historyInFlight = true;

  ['1h', '6h', '24h'].forEach((r) => {
    const btn = $(`hist-${r}`);
    if (btn) btn.classList.toggle('active', r === currentHistoryRange);
  });

  try {
    const res = await fetch(`/api/metrics/history?range=${encodeURIComponent(currentHistoryRange)}`);
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    lastHistoryData = d;
    setText('hist-meta', `${d.sample_count || 0} samples · ${d.points ? d.points.length : 0} buckets (${d.bucket_sec}s)`);
    renderHistoryCharts(d);
  } catch (e) {
    setText('hist-meta', `Error: ${e.message}`);
    showToast(`Failed to load history: ${e.message}`);
  } finally {
    historyInFlight = false;
  }
}

window.addEventListener('resize', () => {
  const sec = $('sec-history');
  if (!sec || sec.classList.contains('hidden') || !lastHistoryData) return;
  clearTimeout(historyResizeTimer);
  historyResizeTimer = setTimeout(() => renderHistoryCharts(lastHistoryData), 150);
});

on('hist-1h', 'click', () => loadHistory('1h'));
on('hist-6h', 'click', () => loadHistory('6h'));
on('hist-24h', 'click', () => loadHistory('24h'));
on('hist-refresh', 'click', () => loadHistory());

/* === Storage & Mounts (v2.7.0) === */
let storageInFlight = false;

function storBarHtml(pct, threshold) {
  const p = Math.min(100, Math.max(0, Number(pct) || 0));
  const th = Number.isFinite(Number(threshold)) ? Number(threshold) : 85;
  const cls = p >= th ? 'crit' : (p >= Math.max(10, th - 15) ? 'warn' : '');
  return `<div class="stor-bar-wrap"><div class="stor-bar"><div class="stor-bar-fill ${cls}" style="width:${p.toFixed(1)}%"></div></div><span class="stor-pct">${p.toFixed(1)}%</span></div>`;
}

async function loadStorage() {
  if (storageInFlight) return;
  storageInFlight = true;
  const tbody = $('stor-rows');
  try {
    const res = await fetch('/api/storage');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const s = d.summary || {};
    setText('stor-count', String(s.mount_count ?? 0));
    setText('stor-total', `${Number(s.used_gb || 0).toFixed(1)} / ${Number(s.total_gb || 0).toFixed(1)} GB`);
    setText('stor-max-disk', `${Number(s.max_used_pct || 0).toFixed(1)}%`);
    setText('stor-max-ino', `${Number(s.max_inode_pct || 0).toFixed(1)}%`);
    setText('stor-meta', `Threshold >= ${diskAlertPct}%`);

    const rows = d.mounts || [];
    if (!tbody) return;
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="muted">No mount points detected</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map((m) => `<tr>
      <td><code>${escapeHtml(m.mount)}</code></td>
      <td class="muted">${escapeHtml(m.device)}</td>
      <td>${escapeHtml(m.fstype)}</td>
      <td><span class="mode-pill ${m.mode === 'ro' ? 'ro' : ''}">${escapeHtml(m.mode)}</span></td>
      <td>${escapeHtml(Number(m.used_gb).toFixed(2))} / ${escapeHtml(Number(m.total_gb).toFixed(2))} GB</td>
      <td>${storBarHtml(m.used_pct, diskAlertPct)}</td>
      <td>${storBarHtml(m.inodes_pct, diskAlertPct)}</td>
    </tr>`).join('');
  } catch (e) {
    setText('stor-meta', `Error: ${e.message}`);
    if (tbody) tbody.innerHTML = `<tr><td colspan="7" class="muted">Failed to load storage: ${escapeHtml(e.message)}</td></tr>`;
    showToast(`Failed to load storage: ${e.message}`);
  } finally {
    storageInFlight = false;
  }
}

on('stor-refresh', 'click', loadStorage);

/* === Cron & Scheduled Tasks (v2.8.0) === */
let cronInFlight = false;

async function loadCron() {
  if (cronInFlight) return;
  cronInFlight = true;
  const tabBody = $('cron-tab-rows');
  const perBody = $('cron-per-rows');
  try {
    const res = await fetch('/api/cron');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const st = d.crond_status || 'unknown';
    const stEl = $('cron-status');
    if (stEl) {
      stEl.innerHTML = `<span class="mode-pill ${st === 'started' ? '' : 'ro'}">${escapeHtml(st)}</span>`;
    }
    setText('cron-tab-count', String((d.summary && d.summary.crontab_count) ?? 0));
    setText('cron-per-count', String((d.summary && d.summary.periodic_count) ?? 0));
    setText('cron-meta', '/etc/crontabs & /etc/periodic');

    const tabs = d.crontabs || [];
    if (tabBody) {
      tabBody.innerHTML = tabs.length
        ? tabs.map((c) => `<tr><td>${escapeHtml(c.user)}</td><td><code>${escapeHtml(c.schedule)}</code></td><td><code>${escapeHtml(c.command)}</code></td></tr>`).join('')
        : '<tr><td colspan="3" class="muted">No crontab entries</td></tr>';
    }

    const pers = d.periodic || [];
    if (perBody) {
      perBody.innerHTML = pers.length
        ? pers.map((x) => `<tr><td>${escapeHtml(x.period)}</td><td><code>${escapeHtml(x.name)}</code></td><td><span class="mode-pill ${x.executable ? '' : 'ro'}">${x.executable ? 'exec' : 'no-x'}</span></td></tr>`).join('')
        : '<tr><td colspan="3" class="muted">No periodic scripts</td></tr>';
    }
  } catch (e) {
    setText('cron-meta', `Error: ${e.message}`);
    if (tabBody) tabBody.innerHTML = `<tr><td colspan="3" class="muted">Failed to load cron: ${escapeHtml(e.message)}</td></tr>`;
    showToast(`Failed to load cron: ${e.message}`);
  } finally {
    cronInFlight = false;
  }
}

on('cron-refresh', 'click', loadCron);

/* === Security & Sessions (v2.9.0) === */
let securityInFlight = false;

async function loadSecurity() {
  if (securityInFlight) return;
  securityInFlight = true;
  const authBody = $('sec-auth-rows');
  const sessBody = $('sec-sess-rows');
  const postureEl = $('sec-posture');
  try {
    const res = await fetch('/api/security');
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || `HTTP ${res.status}`);

    const sessions = d.sessions || [];
    const fw = d.firewall || {};
    const tls = d.tls || {};
    const pos = d.posture || {};

    setText('sec-sess-count', String(sessions.length));
    setText('sec-fail-count', `${d.failed_logins || 0} / ${d.rate_limits || 0}`);
    setText('sec-fw-val', fw.engine && fw.engine !== 'none' ? `${fw.engine} (${fw.rule_count})` : 'none');
    setText('sec-tls-val', tls.days_left !== null && tls.days_left !== undefined ? `${tls.days_left}d (${tls.status})` : (tls.status || 'n/a'));
    setText('sec-meta', tls.not_after ? `TLS exp: ${tls.not_after}` : 'Security posture & sessions');

    if (postureEl) {
      const pills = [
        `<span class="mode-pill ${pos.bind_host === '127.0.0.1' ? '' : 'ro'}">Bind: ${escapeHtml(pos.bind_host || '?')}</span>`,
        `<span class="mode-pill ${pos.default_pass ? 'ro' : ''}">Password: ${pos.default_pass ? 'DEFAULT (change now!)' : 'Custom'}</span>`,
        `<span class="mode-pill ${pos.allow_private_webhook ? 'ro' : ''}">Webhook SSRF Guard: ${pos.allow_private_webhook ? 'Relaxed' : 'Strict'}</span>`,
      ];
      postureEl.innerHTML = pills.join('');
    }

    const evs = d.auth_events || [];
    if (authBody) {
      authBody.innerHTML = evs.length
        ? evs.map((e) => `<tr>
            <td class="muted">${escapeHtml(e.time || '')}</td>
            <td>${escapeHtml(e.actor || '')}</td>
            <td><code>${escapeHtml(e.action || '')}</code></td>
            <td><span class="mode-pill ${e.status === 'ok' ? '' : 'ro'}">${escapeHtml(e.status || '')}</span></td>
            <td class="muted">${escapeHtml(e.detail || e.target || '')}</td>
          </tr>`).join('')
        : '<tr><td colspan="5" class="muted">No recent auth/security events</td></tr>';
    }

    if (sessBody) {
      sessBody.innerHTML = sessions.length
        ? sessions.map((s) => `<tr><td>${escapeHtml(s.user)}</td><td><code>${escapeHtml(s.tty)}</code></td><td class="muted">${escapeHtml(s.detail)}</td></tr>`).join('')
        : '<tr><td colspan="3" class="muted">No active TTY/SSH sessions</td></tr>';
    }
  } catch (e) {
    setText('sec-meta', `Error: ${e.message}`);
    if (authBody) authBody.innerHTML = `<tr><td colspan="5" class="muted">Failed to load security info: ${escapeHtml(e.message)}</td></tr>`;
    showToast(`Failed to load security info: ${e.message}`);
  } finally {
    securityInFlight = false;
  }
}

on('sec-refresh', 'click', loadSecurity);

