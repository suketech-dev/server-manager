import os
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "studio.db")
DB_LOCK = threading.Lock()
_LAST_METRIC_TS = 0.0

def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn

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
            conn.commit()
        finally:
            conn.close()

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

def get_audit_logs(limit=30):
    with DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT ts, actor, action, target, status, detail FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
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
