import os
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "studio.db")
DB_LOCK = threading.Lock()
_LAST_METRIC_TS = 0.0

DEFAULT_SETTINGS = {
    "mem_alert_pct": 85,
    "disk_alert_pct": 85,
}

def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn

_SETTINGS_CACHE = None

def _parse_pct(val, fallback):
    if isinstance(val, bool):
        raise ValueError("Boolean is not allowed for percentage")
    if isinstance(val, (int, float)):
        num = int(val)
    else:
        num = int(str(val).strip())
    return max(10, min(99, num))

def init_db():
    with DB_LOCK:
        conn = _connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS metrics (
                    ts INTEGER NOT NULL,
                    load1 REAL NOT NULL,
                    mem_pct REAL NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_metrics_ts ON metrics(ts);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            conn.commit()
        finally:
            conn.close()
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = get_settings(force_db=True)

def get_settings(force_db=False):
    global _SETTINGS_CACHE
    if not force_db and _SETTINGS_CACHE is not None:
        return dict(_SETTINGS_CACHE)
    result = dict(DEFAULT_SETTINGS)
    with DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            for r in rows:
                if r["key"] in result:
                    try:
                        result[r["key"]] = _parse_pct(r["value"], result[r["key"]])
                    except ValueError:
                        pass
        finally:
            conn.close()
    _SETTINGS_CACHE = dict(result)
    return dict(result)

def save_settings(mem_alert_pct, disk_alert_pct):
    mem_val = _parse_pct(mem_alert_pct, DEFAULT_SETTINGS["mem_alert_pct"])
    disk_val = _parse_pct(disk_alert_pct, DEFAULT_SETTINGS["disk_alert_pct"])
    with DB_LOCK:
        conn = _connect()
        try:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('mem_alert_pct', ?)", (str(mem_val),))
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('disk_alert_pct', ?)", (str(disk_val),))
            conn.commit()
        finally:
            conn.close()
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = {"mem_alert_pct": mem_val, "disk_alert_pct": disk_val}
    return dict(_SETTINGS_CACHE)

def record_metric(load1, mem_pct):
    global _LAST_METRIC_TS
    now = time.time()
    if now - _LAST_METRIC_TS < 10:
        return
    _LAST_METRIC_TS = now
    cutoff = int(now) - 86400
    with DB_LOCK:
        conn = _connect()
        try:
            conn.execute("INSERT INTO metrics (ts, load1, mem_pct) VALUES (?, ?, ?)", (int(now), float(load1), float(mem_pct)))
            conn.execute("DELETE FROM metrics WHERE ts < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()

def get_metric_history(limit=40):
    with DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT load1, mem_pct FROM metrics ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
    rows.reverse()
    return {
        "load": [round(r["load1"], 2) for r in rows],
        "mem": [round(r["mem_pct"], 1) for r in rows],
    }

def get_metrics_raw(limit=500):
    with DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT ts, load1, mem_pct FROM metrics ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
    return [
        {
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])),
            "load1": round(r["load1"], 2),
            "mem_pct": round(r["mem_pct"], 1),
        }
        for r in rows
    ]

def record_audit(actor, action, target, status, detail=""):
    with DB_LOCK:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO audit_logs (ts, actor, action, target, status, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (int(time.time()), str(actor), str(action), str(target), str(status), str(detail)[:200])
            )
            conn.execute("DELETE FROM audit_logs WHERE id NOT IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT 200)")
            conn.commit()
        finally:
            conn.close()

def get_audit_logs(limit=30, action="", status=""):
    lim = max(1, min(200, int(limit)))
    clauses = []
    params = []
    if action:
        clauses.append("action = ?")
        params.append(str(action))
    if status:
        clauses.append("status = ?")
        params.append(str(status))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(lim)
    with DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                f"SELECT ts, actor, action, target, status, detail FROM audit_logs {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        finally:
            conn.close()
    return [
        {
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])),
            "actor": r["actor"], "action": r["action"], "target": r["target"],
            "status": r["status"], "detail": r["detail"],
        }
        for r in rows
    ]
