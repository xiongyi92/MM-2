# -*- coding: utf-8 -*-
"""SQLite 存储：流水线、版本、审计、采样、告警历史、会话"""
import os
import sqlite3
import threading
import time

import config
from util import now_str, now_ts

_local = threading.local()
_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS pipelines(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'deploy',
  app TEXT, namespace TEXT DEFAULT 'default', image TEXT,
  replicas INTEGER DEFAULT 1, port INTEGER DEFAULT 80, service_type TEXT DEFAULT 'ClusterIP',
  env TEXT DEFAULT '', description TEXT DEFAULT '',
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pipeline_id INTEGER, pipeline_name TEXT, type TEXT, app TEXT, namespace TEXT,
  status TEXT DEFAULT 'pending', trigger TEXT DEFAULT 'manual', params TEXT DEFAULT '',
  started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_steps(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER, seq INTEGER, name TEXT, status TEXT DEFAULT 'pending',
  detail TEXT DEFAULT '', started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS app_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  app TEXT, namespace TEXT, image TEXT, previous_image TEXT,
  status TEXT DEFAULT 'active', note TEXT DEFAULT '', created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, user TEXT, action TEXT, target TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS metric_samples(
  ts INTEGER, metric TEXT, value REAL, PRIMARY KEY(ts, metric)
);
CREATE TABLE IF NOT EXISTS alert_history(
  fingerprint TEXT PRIMARY KEY, alertname TEXT, severity TEXT, summary TEXT,
  instance TEXT, starts_at TEXT, last_seen TEXT, ends_at TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY, user TEXT, expires INTEGER
);
"""


def _conn():
    if not _initialized:
        with _init_lock:
            if not _initialized:
                os.makedirs(config.DATA_DIR, exist_ok=True)
                c = sqlite3.connect(config.DB_PATH, timeout=15)
                c.executescript(SCHEMA)
                c.commit()
                c.close()
                globals()["_initialized"] = True
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(config.DB_PATH, timeout=15, check_same_thread=False)
        c.row_factory = sqlite3.Row
        _local.conn = c
    return c


def query(sql, args=()):
    c = _conn()
    cur = c.execute(sql, args)
    rows = [dict(r) for r in cur.fetchall()]
    c.commit()
    return rows


def query_one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql, args=()):
    c = _conn()
    cur = c.execute(sql, args)
    c.commit()
    return cur.lastrowid


# ---------------- 审计 ----------------
def audit(user, action, target="", detail=""):
    try:
        execute("INSERT INTO audit_logs(ts,user,action,target,detail) VALUES(?,?,?,?,?)",
                (now_str(), user or "system", action, str(target), str(detail)[:1000]))
    except Exception:
        pass


# ---------------- 会话 ----------------
def create_session(token, user):
    execute("INSERT OR REPLACE INTO sessions(token,user,expires) VALUES(?,?,?)",
            (token, user, now_ts() + config.SESSION_TTL))


def check_session(token):
    if not token:
        return None
    row = query_one("SELECT user,expires FROM sessions WHERE token=?", (token,))
    if not row:
        return None
    if row["expires"] < now_ts():
        execute("DELETE FROM sessions WHERE token=?", (token,))
        return None
    return row["user"]


def delete_session(token):
    execute("DELETE FROM sessions WHERE token=?", (token,))


# ---------------- 采样 ----------------
def add_sample(ts, metric, value):
    execute("INSERT OR REPLACE INTO metric_samples(ts,metric,value) VALUES(?,?,?)", (int(ts), metric, float(value)))


def get_samples(metrics, minutes=60, max_points=240):
    """返回 {metric: [{t, v}]}，按时间升序，必要时降采样"""
    since = now_ts() - minutes * 60
    out = {}
    for m in metrics:
        rows = query("SELECT ts, value FROM metric_samples WHERE metric=? AND ts>=? ORDER BY ts", (m, since))
        pts = [[r["ts"] * 1000, round(r["value"], 3)] for r in rows]
        if len(pts) > max_points:
            step = max(1, len(pts) // max_points)
            pts = pts[::step]
        out[m] = pts
    return out


def cleanup_samples(hours):
    cutoff = now_ts() - hours * 3600
    execute("DELETE FROM metric_samples WHERE ts < ?", (cutoff,))
    execute("DELETE FROM sessions WHERE expires < ?", (now_ts(),))


def upsert_alert_history(alerts):
    """alerts: [{fingerprint, alertname, severity, summary, instance, starts_at, status}]"""
    ts = now_str()
    seen = set()
    for a in alerts:
        fp = a.get("fingerprint") or a.get("alertname", "")
        seen.add(fp)
        row = query_one("SELECT fingerprint, status FROM alert_history WHERE fingerprint=?", (fp,))
        if row is None:
            execute("""INSERT INTO alert_history(fingerprint,alertname,severity,summary,instance,starts_at,last_seen,ends_at,status)
                       VALUES(?,?,?,?,?,?,?,NULL,?)""",
                    (fp, a.get("alertname", ""), a.get("severity", ""), a.get("summary", ""),
                     a.get("instance", ""), a.get("starts_at", ts), ts, "firing"))
        else:
            execute("UPDATE alert_history SET last_seen=?, status='firing', ends_at=NULL, summary=?, severity=? WHERE fingerprint=?",
                    (ts, a.get("summary", ""), a.get("severity", ""), fp))
    # 不再活跃的告警标记为 resolved
    active = query("SELECT fingerprint FROM alert_history WHERE status='firing'")
    for r in active:
        if r["fingerprint"] not in seen:
            execute("UPDATE alert_history SET status='resolved', ends_at=? WHERE fingerprint=?", (ts, r["fingerprint"]))
