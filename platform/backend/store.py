# -*- coding: utf-8 -*-
"""平台数据存储层：支持 SQLite（默认，/data/platform.db）与 MariaDB（平台数据所在实例的 cloudops 库）。
业务表（流水线、版本、审计、采样、告警历史、会话等）按后端切换；
配置表 settings 始终保存在本地 SQLite（/data/platform.db），保证切换后端时配置不丢失。

对外接口：
  query(sql, args) / query_one(sql, args) / execute(sql, args)  —— 使用 ? 占位符，返回 dict / lastrowid
  status() —— 当前后端、连接状态、各表行数、数据库大小
  switch_backend(name) —— 切换后端并迁移现有数据
"""
import hashlib
import os
import re
import sqlite3
import threading
import time
import traceback

import config
from util import log, now_str, now_ts

_local = threading.local()
_init_lock = threading.Lock()
_initialized = False
_ready = False
_backend = None  # "sqlite" | "mariadb"
_last_error = ""

# 业务表（SQLite 方言）；MariaDB 方言见 _to_mysql_ddl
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
CREATE TABLE IF NOT EXISTS service_instances(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, type TEXT NOT NULL, project TEXT DEFAULT '',
  status TEXT DEFAULT 'active', description TEXT DEFAULT '',
  params TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS service_bindings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  service_id INTEGER, project TEXT, alias TEXT DEFAULT '',
  created_at TEXT
);
-- ===== 增强能力：项目空间 / 用户角色 / 通知 =====
CREATE TABLE IF NOT EXISTS workspaces(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE, display_name TEXT DEFAULT '',
  description TEXT DEFAULT '', status TEXT DEFAULT 'active',
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workspace_id INTEGER, name TEXT NOT NULL, display_name TEXT DEFAULT '',
  namespace TEXT DEFAULT '', description TEXT DEFAULT '',
  status TEXT DEFAULT 'active', quota TEXT DEFAULT '{}',
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS project_members(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER, user_id INTEGER, role TEXT DEFAULT 'viewer',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE, display_name TEXT DEFAULT '',
  email TEXT DEFAULT '', password_hash TEXT NOT NULL,
  status TEXT DEFAULT 'active', is_admin INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS roles(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE, display_name TEXT DEFAULT '',
  description TEXT DEFAULT '', permissions TEXT DEFAULT '[]',
  builtin INTEGER DEFAULT 0, created_at TEXT
);
CREATE TABLE IF NOT EXISTS role_bindings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER, role_id INTEGER, scope TEXT DEFAULT 'platform',
  scope_id INTEGER DEFAULT 0, created_at TEXT
);
CREATE TABLE IF NOT EXISTS notification_channels(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, type TEXT NOT NULL, config TEXT DEFAULT '{}',
  enabled INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS notification_rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, event TEXT NOT NULL, severity TEXT DEFAULT '',
  channel_ids TEXT DEFAULT '[]', enabled INTEGER DEFAULT 1,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS notification_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id INTEGER, channel_name TEXT DEFAULT '', event TEXT DEFAULT '',
  subject TEXT DEFAULT '', content TEXT DEFAULT '', status TEXT DEFAULT 'ok',
  error TEXT DEFAULT '', sent_at TEXT
);
CREATE TABLE IF NOT EXISTS app_stores(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE, url TEXT NOT NULL, display_name TEXT DEFAULT '',
  description TEXT DEFAULT '', auth_user TEXT DEFAULT '', auth_pass TEXT DEFAULT '',
  chart_count INTEGER DEFAULT 0, charts_json TEXT DEFAULT '[]',
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS app_templates(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, repo_id INTEGER, chart TEXT NOT NULL, version TEXT DEFAULT '',
  description TEXT DEFAULT '', values_json TEXT DEFAULT '{}', created_at TEXT
);
CREATE TABLE IF NOT EXISTS app_instances(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, repo_id INTEGER, template_id INTEGER, chart TEXT NOT NULL,
  version TEXT DEFAULT '', namespace TEXT DEFAULT 'default', status TEXT DEFAULT 'deploying',
  values_json TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS k8s_clusters(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE, display_name TEXT DEFAULT '', api_server TEXT DEFAULT '',
  token TEXT DEFAULT '', kubeconfig TEXT DEFAULT '', description TEXT DEFAULT '',
  is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS scm_repos(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE, url TEXT NOT NULL, branch TEXT DEFAULT 'main',
  credentials TEXT DEFAULT '', dockerfile TEXT DEFAULT 'Dockerfile',
  image TEXT DEFAULT '', description TEXT DEFAULT '', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS hosts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  address TEXT DEFAULT '', agent_url TEXT DEFAULT '', agent_token TEXT DEFAULT '',
  role TEXT DEFAULT 'general', env TEXT DEFAULT 'production', description TEXT DEFAULT '',
  enabled INTEGER DEFAULT 1,
  last_status TEXT DEFAULT '', last_error TEXT DEFAULT '', last_seen TEXT DEFAULT '', last_hostname TEXT DEFAULT '',
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS builds(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repo_id INTEGER, repo_name TEXT, branch TEXT, commit_id TEXT DEFAULT '',
  image TEXT DEFAULT '', tag TEXT DEFAULT '', status TEXT DEFAULT 'running',
  trigger TEXT DEFAULT 'manual', user TEXT DEFAULT '', log TEXT DEFAULT '',
  pipeline_id INTEGER, started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS k8s_event_history(
  event_key TEXT PRIMARY KEY,
  type TEXT DEFAULT 'Normal', reason TEXT DEFAULT '', message TEXT DEFAULT '',
  namespace TEXT DEFAULT '', object TEXT DEFAULT '', event_count INTEGER DEFAULT 1,
  first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
"""

# 配置表（仅本地 SQLite）
LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, updated_by TEXT
);
"""

# 后续版本新增的列（旧库自动 ALTER TABLE 补齐）
MIGRATIONS = {
    "pipelines": [
        ("app_type", "TEXT DEFAULT 'deploy'"),
        ("bundle", "TEXT DEFAULT ''"),
        ("steps", "TEXT DEFAULT ''"),
        ("kind", "TEXT DEFAULT 'app'"),
    ],
}

# MariaDB 列类型（MIGRATIONS 里的 SQLite 类型在此映射；VARCHAR 默认长度避免 TEXT 不能带 DEFAULT）
MIGRATIONS_MYSQL = {
    "pipelines": [
        ("app_type", "VARCHAR(16) DEFAULT 'deploy'"),
        ("bundle", "VARCHAR(255) DEFAULT ''"),
        ("steps", "MEDIUMTEXT"),
        ("kind", "VARCHAR(16) DEFAULT 'app'"),
    ],
}

# 需要迁移的业务表（顺序即外键无关：均为独立表）
DATA_TABLES = ["pipelines", "pipeline_runs", "pipeline_steps", "app_versions", "audit_logs",
               "metric_samples", "alert_history", "sessions", "service_instances", "service_bindings",
               "workspaces", "projects", "project_members", "users", "roles", "role_bindings",
               "notification_channels", "notification_rules", "notification_history",
               "app_stores", "app_templates", "app_instances", "k8s_clusters",
               "hosts", "scm_repos", "builds", "k8s_event_history"]
# 采样表数据量大且可重新采集，迁移时只保留最近 N 行
SAMPLE_MIGRATE_ROWS = 20000

_MYSQL_TYPES = {
    "pipelines": """
CREATE TABLE IF NOT EXISTS pipelines(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, type VARCHAR(32) NOT NULL DEFAULT 'deploy',
  app VARCHAR(128), namespace VARCHAR(128) DEFAULT 'default', image VARCHAR(512),
  replicas INT DEFAULT 1, port INT DEFAULT 80, service_type VARCHAR(32) DEFAULT 'ClusterIP',
  env TEXT, description TEXT,
  created_at VARCHAR(32), updated_at VARCHAR(32),
  app_type VARCHAR(16) DEFAULT 'deploy', bundle VARCHAR(255) DEFAULT '', steps MEDIUMTEXT,
  kind VARCHAR(16) DEFAULT 'app'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "pipeline_runs": """
CREATE TABLE IF NOT EXISTS pipeline_runs(
  id INT AUTO_INCREMENT PRIMARY KEY,
  pipeline_id INT, pipeline_name VARCHAR(255), type VARCHAR(32), app VARCHAR(128), namespace VARCHAR(128),
  status VARCHAR(32) DEFAULT 'pending', `trigger` VARCHAR(64) DEFAULT 'manual', params MEDIUMTEXT,
  started_at VARCHAR(32), finished_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "pipeline_steps": """
CREATE TABLE IF NOT EXISTS pipeline_steps(
  id INT AUTO_INCREMENT PRIMARY KEY,
  run_id INT, seq INT, name VARCHAR(255), status VARCHAR(32) DEFAULT 'pending',
  detail MEDIUMTEXT, started_at VARCHAR(32), finished_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "app_versions": """
CREATE TABLE IF NOT EXISTS app_versions(
  id INT AUTO_INCREMENT PRIMARY KEY,
  app VARCHAR(128), namespace VARCHAR(128), image VARCHAR(512), previous_image VARCHAR(512),
  status VARCHAR(32) DEFAULT 'active', note VARCHAR(512), created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "audit_logs": """
CREATE TABLE IF NOT EXISTS audit_logs(
  id INT AUTO_INCREMENT PRIMARY KEY,
  ts VARCHAR(32), user VARCHAR(128), action VARCHAR(255), target VARCHAR(512), detail MEDIUMTEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "metric_samples": """
CREATE TABLE IF NOT EXISTS metric_samples(
  ts BIGINT, metric VARCHAR(128), value DOUBLE, PRIMARY KEY(ts, metric)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "alert_history": """
CREATE TABLE IF NOT EXISTS alert_history(
  fingerprint VARCHAR(255) PRIMARY KEY, alertname VARCHAR(255), severity VARCHAR(32), summary TEXT,
  instance VARCHAR(255), starts_at VARCHAR(32), last_seen VARCHAR(32), ends_at VARCHAR(32), status VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "sessions": """
CREATE TABLE IF NOT EXISTS sessions(
  token VARCHAR(255) PRIMARY KEY, user VARCHAR(128), expires BIGINT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "service_instances": """
CREATE TABLE IF NOT EXISTS service_instances(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, type VARCHAR(64) NOT NULL, project VARCHAR(128) DEFAULT '',
  status VARCHAR(32) DEFAULT 'active', description VARCHAR(512) DEFAULT '',
  params MEDIUMTEXT, created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "service_bindings": """
CREATE TABLE IF NOT EXISTS service_bindings(
  id INT AUTO_INCREMENT PRIMARY KEY,
  service_id INT, project VARCHAR(128), alias VARCHAR(128) DEFAULT '', created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "workspaces": """
CREATE TABLE IF NOT EXISTS workspaces(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL UNIQUE, display_name VARCHAR(255) DEFAULT '',
  description VARCHAR(512) DEFAULT '', status VARCHAR(32) DEFAULT 'active',
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "projects": """
CREATE TABLE IF NOT EXISTS projects(
  id INT AUTO_INCREMENT PRIMARY KEY,
  workspace_id INT, name VARCHAR(255) NOT NULL, display_name VARCHAR(255) DEFAULT '',
  namespace VARCHAR(128) DEFAULT '', description VARCHAR(512) DEFAULT '',
  status VARCHAR(32) DEFAULT 'active', quota MEDIUMTEXT,
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "project_members": """
CREATE TABLE IF NOT EXISTS project_members(
  id INT AUTO_INCREMENT PRIMARY KEY,
  project_id INT, user_id INT, role VARCHAR(32) DEFAULT 'viewer', created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "users": """
CREATE TABLE IF NOT EXISTS users(
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(128) NOT NULL UNIQUE, display_name VARCHAR(255) DEFAULT '',
  email VARCHAR(255) DEFAULT '', password_hash VARCHAR(128) NOT NULL,
  status VARCHAR(32) DEFAULT 'active', is_admin INT DEFAULT 0,
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "roles": """
CREATE TABLE IF NOT EXISTS roles(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(128) NOT NULL UNIQUE, display_name VARCHAR(255) DEFAULT '',
  description VARCHAR(512) DEFAULT '', permissions MEDIUMTEXT,
  builtin INT DEFAULT 0, created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "role_bindings": """
CREATE TABLE IF NOT EXISTS role_bindings(
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT, role_id INT, scope VARCHAR(32) DEFAULT 'platform',
  scope_id INT DEFAULT 0, created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "notification_channels": """
CREATE TABLE IF NOT EXISTS notification_channels(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, type VARCHAR(32) NOT NULL, config MEDIUMTEXT,
  enabled INT DEFAULT 1, created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "notification_rules": """
CREATE TABLE IF NOT EXISTS notification_rules(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, event VARCHAR(64) NOT NULL, severity VARCHAR(32) DEFAULT '',
  channel_ids MEDIUMTEXT, enabled INT DEFAULT 1,
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "notification_history": """
CREATE TABLE IF NOT EXISTS notification_history(
  id INT AUTO_INCREMENT PRIMARY KEY,
  channel_id INT, channel_name VARCHAR(255) DEFAULT '', event VARCHAR(64) DEFAULT '',
  subject VARCHAR(512) DEFAULT '', content MEDIUMTEXT, status VARCHAR(32) DEFAULT 'ok',
  error VARCHAR(512) DEFAULT '', sent_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "app_stores": """
CREATE TABLE IF NOT EXISTS app_stores(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(128) NOT NULL UNIQUE, url VARCHAR(512) NOT NULL, display_name VARCHAR(255) DEFAULT '',
  description VARCHAR(1024) DEFAULT '', auth_user VARCHAR(128) DEFAULT '', auth_pass VARCHAR(255) DEFAULT '',
  chart_count INT DEFAULT 0, charts_json MEDIUMTEXT,
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "app_templates": """
CREATE TABLE IF NOT EXISTS app_templates(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, repo_id INT, chart VARCHAR(255) NOT NULL, version VARCHAR(128) DEFAULT '',
  description VARCHAR(1024) DEFAULT '', values_json MEDIUMTEXT,
  created_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "app_instances": """
CREATE TABLE IF NOT EXISTS app_instances(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NOT NULL, repo_id INT, template_id INT, chart VARCHAR(255) NOT NULL,
  version VARCHAR(128) DEFAULT '', namespace VARCHAR(128) DEFAULT 'default', status VARCHAR(32) DEFAULT 'deploying',
  values_json MEDIUMTEXT, created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "k8s_clusters": """
CREATE TABLE IF NOT EXISTS k8s_clusters(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(128) NOT NULL UNIQUE, display_name VARCHAR(255) DEFAULT '', api_server VARCHAR(512) DEFAULT '',
  token VARCHAR(1024) DEFAULT '', kubeconfig VARCHAR(512) DEFAULT '', description VARCHAR(1024) DEFAULT '',
  is_active TINYINT DEFAULT 1, created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "hosts": """
CREATE TABLE IF NOT EXISTS hosts(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(128) NOT NULL UNIQUE,
  address VARCHAR(255) DEFAULT '', agent_url VARCHAR(512) DEFAULT '', agent_token VARCHAR(1024) DEFAULT '',
  role VARCHAR(64) DEFAULT 'general', env VARCHAR(64) DEFAULT 'production', description VARCHAR(1024) DEFAULT '',
  enabled TINYINT DEFAULT 1,
  last_status VARCHAR(32) DEFAULT '', last_error VARCHAR(512) DEFAULT '',
  last_seen VARCHAR(32) DEFAULT '', last_hostname VARCHAR(255) DEFAULT '',
  created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "scm_repos": """
CREATE TABLE IF NOT EXISTS scm_repos(
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(128) NOT NULL UNIQUE, url VARCHAR(512) NOT NULL, branch VARCHAR(128) DEFAULT 'main',
  credentials VARCHAR(512) DEFAULT '', dockerfile VARCHAR(128) DEFAULT 'Dockerfile',
  image VARCHAR(255) DEFAULT '', description VARCHAR(1024) DEFAULT '', created_at VARCHAR(32), updated_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "builds": """
CREATE TABLE IF NOT EXISTS builds(
  id INT AUTO_INCREMENT PRIMARY KEY,
  repo_id INT, repo_name VARCHAR(128), branch VARCHAR(128), commit_id VARCHAR(64) DEFAULT '',
  image VARCHAR(255) DEFAULT '', `tag` VARCHAR(128) DEFAULT '', `status` VARCHAR(32) DEFAULT 'running',
  `trigger` VARCHAR(32) DEFAULT 'manual', `user` VARCHAR(128) DEFAULT '', `log` MEDIUMTEXT,
  pipeline_id INT, started_at VARCHAR(32), finished_at VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
    "k8s_event_history": """
CREATE TABLE IF NOT EXISTS k8s_event_history(
  event_key VARCHAR(64) PRIMARY KEY,
  type VARCHAR(32) DEFAULT 'Normal', reason VARCHAR(255) DEFAULT '', message MEDIUMTEXT,
  namespace VARCHAR(128) DEFAULT '', object VARCHAR(512) DEFAULT '', event_count INT DEFAULT 1,
  first_seen VARCHAR(32) DEFAULT '', last_seen VARCHAR(32) DEFAULT '', updated_at VARCHAR(32) DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
""",
}

# ==================== 通用类型 ====================
class Row(dict):
    """同时支持 row['x'] 与 row.x 的字典行"""
    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(k)


def _row(d):
    return Row(d) if d is not None else None


# ==================== SQLite 连接 ====================
def _sqlite_conn():
    c = getattr(_local, "sqlite_conn", None)
    if c is None:
        os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
        c = sqlite3.connect(config.DB_PATH, timeout=15, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=15000")
        _local.sqlite_conn = c
    return c


def _sqlite_init():
    c = _sqlite_conn()
    c.executescript(SCHEMA)
    c.executescript(LOCAL_SCHEMA)
    _ensure_columns_sqlite(c)
    # 清理采样表脏数据
    c.execute("DELETE FROM metric_samples WHERE ts IS NULL OR metric IS NULL OR value IS NULL")
    c.commit()


def _sqlite_cols(c, table):
    return [r[1] for r in c.execute("PRAGMA table_info(%s)" % table).fetchall()]


def _ensure_columns_sqlite(c):
    for table, cols in MIGRATIONS.items():
        existing = _sqlite_cols(c, table)
        if not existing:
            continue
        for name, ddl in cols:
            if name not in existing:
                c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))


# ==================== MariaDB 连接 ====================
def _mysql_import():
    """MariaDB 后端驱动：pymysql（纯 Python，无二进制依赖，py3-none-any wheel 即可）"""
    try:
        import pymysql
        return pymysql
    except Exception as e:
        raise RuntimeError("未安装 pymysql（MariaDB 后端依赖）：%s" % e)


def _mysql_conn_params():
    return dict(host=config.PLATFORM_DB_HOST, port=config.PLATFORM_DB_PORT,
                user=config.PLATFORM_DB_USER, password=config.PLATFORM_DB_PASS,
                database=config.PLATFORM_DB_NAME, connect_timeout=6,
                charset="utf8mb4", autocommit=True)


def _mysql_conn(schema_db=None):
    pg = _mysql_import()
    params = _mysql_conn_params()
    if schema_db:
        params["database"] = schema_db
    conn = pg.connect(**params)
    try:
        conn.autocommit(True)
    except Exception:
        pass
    return conn


def _to_mysql_sql(sql):
    """把 ? 占位符转换为 %s，并转义字面量 %（保留旧接口名，内部走 _mysql_sql 之前的原始实现）"""
    return _mogrify_sql(sql)


def _mogrify_sql(sql):
    out = []
    in_str = None
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if in_str:
            out.append(ch)
            if ch == in_str:
                if i + 1 < n and sql[i + 1] == in_str:
                    out.append(in_str)
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            out.append(ch)
        elif ch == "%":
            out.append("%%")
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _mysql_get_conn():
    """获取当前线程的 MariaDB 连接（自动重连），连接失效时重建并确保库表存在"""
    conn = getattr(_local, "mysql_conn", None)
    if conn is not None and getattr(conn, "open", True):
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            conn = None
    try:
        conn = _mysql_conn()
    except Exception as e:
        _local.mysql_conn = None
        raise RuntimeError("连接 MariaDB 失败: %s" % str(e)[:200])
    _mysql_init(conn)
    _local.mysql_conn = conn
    return conn


def _mysql_init(conn):
    with conn.cursor() as cur:
        cur.execute("SET SESSION sql_mode='NO_ENGINE_SUBSTITUTION'")
        cur.execute("SHOW TABLES")
        existing = {r[0] for r in cur.fetchall()}
        for table, ddl in _MYSQL_TYPES.items():
            if table not in existing:
                cur.execute(ddl)
            else:
                cur.execute("SHOW COLUMNS FROM `%s`" % table)
                cols = {r[0] for r in cur.fetchall()}
                for name, d in MIGRATIONS_MYSQL.get(table, []):
                    if name not in cols:
                        cur.execute("ALTER TABLE `%s` ADD COLUMN `%s` %s" % (table, name, d))


def _dialect_sql(sql):
    """把 SQLite 方言里 MariaDB 不支持的写法就地改写（仅影响 MariaDB 后端）"""
    s = sql
    up = s.upper()
    if "INSERT OR REPLACE INTO" in up or "INSERT OR IGNORE INTO" in up:
        s = re.sub(r"(?i)\bINSERT\s+OR\s+(REPLACE|IGNORE)\s+INTO\b", "REPLACE INTO", s)
    elif re.search(r"(?i)\bINSERT\s+INTO\b", s) and "ON DUPLICATE KEY" not in up:
        # 统一成 INSERT IGNORE：主键冲突时忽略，避免批量采样重复键导致整批失败
        s = re.sub(r"(?i)\bINSERT\s+INTO\b", "INSERT IGNORE INTO", s, count=1)
    if re.search(r"(?i)\bORDER\s+BY\s+rowid\b", s):
        s = re.sub(r"(?i)\bORDER\s+BY\s+rowid\b", "ORDER BY id", s)
    # LIMIT ?, n → LIMIT n OFFSET ?
    m = re.search(r"(?i)\bLIMIT\s+\?\s*,\s*(\d+)\s*(.*)$", s, re.S)
    if m:
        s = s[:m.start()] + "LIMIT %s OFFSET ?" % m.group(1) + m.group(2)
    return s


def _mysql_sql(sql):
    """把 SQLite 方言 SQL（? 占位符、字面量 %）改写为 pymysql 的 %s 格式；
    LIMIT/OFFSET 之后的整数占位符直接内联为整数字面量（MySQL 预处理不接受字符串型 LIMIT 参数）。"""
    s = _dialect_sql(sql)
    out = []
    i = 0
    n = len(s)
    in_str = None
    kw = None
    while i < n:
        ch = s[i]
        if in_str:
            out.append("%%" if ch == "%" else ch)
            if ch == in_str:
                if i + 1 < n and s[i + 1] == in_str:
                    out.append(in_str)
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch.isalpha():
            j = i
            while j < n and (s[j].isalnum() or s[j] == "_"):
                j += 1
            word = s[i:j].upper()
            out.append(s[i:j])
            if word in ("LIMIT", "OFFSET"):
                kw = word
            else:
                kw = None
            i = j
            continue
        if ch == "?":
            if kw in ("LIMIT", "OFFSET"):
                # 占位符仍为 %s，稍后由 _inline_limit_ints 用实际整数内联
                out.append("%s")
            else:
                out.append("%s")
        elif ch == "%":
            out.append("%%")
        elif ch == "," and kw in ("LIMIT", "OFFSET"):
            out.append(",")
        elif ch in " \t\r\n" and kw in ("LIMIT", "OFFSET"):
            out.append(ch)
        else:
            if kw in ("LIMIT", "OFFSET") and not (ch.isdigit() or ch in "+-"):
                kw = None
            out.append(ch)
        i += 1
    return "".join(out)


def _inline_limit(sql, args):
    """把 LIMIT/OFFSET 关键字后的 %s 占位符内联为整数字面量；返回 (sql, 剩余参数)"""
    args = list(args or ())
    out = []
    rest = []
    i = 0
    n = len(sql)
    ai = 0
    kw = None
    in_str = None
    while i < n:
        ch = sql[i]
        if in_str:
            out.append(ch)
            if ch == in_str:
                if i + 1 < n and sql[i + 1] == in_str:
                    out.append(in_str)
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch.isalpha():
            j = i
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            word = sql[i:j].upper()
            out.append(sql[i:j])
            kw = word if word in ("LIMIT", "OFFSET") else None
            i = j
            continue
        if ch == "%" and i + 1 < n and sql[i + 1] == "s":
            val = args[ai] if ai < len(args) else None
            ai += 1
            is_int = isinstance(val, (int, float)) and not isinstance(val, bool)
            if isinstance(val, str) and val.lstrip("-").isdigit():
                val, is_int = int(val), True
            if kw in ("LIMIT", "OFFSET") and is_int:
                out.append(str(int(val)))
            else:
                if kw in ("LIMIT", "OFFSET"):
                    kw = None
                out.append("%s")
                rest.append(val)
            i += 2
            continue
        if ch == "%" and i + 1 < n and sql[i + 1] == "%":
            out.append("%%")
            i += 2
            continue
        if kw in ("LIMIT", "OFFSET") and not (ch.isspace() or ch == "," or ch.isdigit() or ch in "+-"):
            kw = None
        out.append(ch)
        i += 1
    return "".join(out), tuple(rest)


def _unescape_pct(sql, args):
    """pymysql 仅在 args 非空时做 % 格式化；args 为空时把转义产生的 %% 还原为单个 %。"""
    if args:
        return sql
    return sql.replace("%%", "%")


def _mysql_args(args):
    """pymysql 参数适配：bool→int，datetime/date→字符串，None 保留"""
    import datetime as _dt
    import decimal as _decimal
    out = []
    for a in args:
        if isinstance(a, bool):
            out.append(int(a))
        elif isinstance(a, (int, float, str, bytes)) or a is None:
            out.append(a)
        elif isinstance(a, (_dt.datetime, _dt.date)):
            out.append(str(a))
        else:
            out.append(str(a))
    return tuple(out)


def _mysql_rows_to_dicts(desc, rows):
    """pymysql 默认返回 tuple，这里按列名转 Row；值统一转为 SQLite 兼容类型"""
    import datetime as _dt
    import decimal as _decimal
    cols = [d[0] for d in desc]
    out = []
    for r in rows:
        d = {}
        for k, v in zip(cols, r):
            if isinstance(v, _dt.datetime):
                v = v.strftime("%Y-%m-%d %H:%M:%S")
            elif isinstance(v, _dt.date):
                v = v.strftime("%Y-%m-%d")
            elif isinstance(v, _dt.timedelta):
                v = int(v.total_seconds())
            elif isinstance(v, (bytes, bytearray)):
                try:
                    v = v.decode("utf-8")
                except Exception:
                    pass
            elif isinstance(v, _decimal.Decimal):
                v = float(v)
            d[k] = v
        out.append(Row(d))
    return out


# ==================== 初始化 ====================
def _local_backend():
    """settings 表中记录的 db_backend；为空则取环境变量 DATA_BACKEND"""
    try:
        c = _sqlite_conn()
        r = c.execute("SELECT value FROM settings WHERE key='db_backend'").fetchone()
        if r and r[0] in ("sqlite", "mariadb"):
            return r[0]
    except Exception:
        pass
    v = (config.DATA_BACKEND or "sqlite").strip().lower()
    return v if v in ("sqlite", "mariadb") else "sqlite"


def _ensure_init():
    global _initialized, _backend, _ready
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        _sqlite_init()
        _backend = _local_backend()
        try:
            import settings as _settings
            _settings._mark_ready()
        except Exception:
            pass
        _initialized = True
        _ready = True
        log("store: backend=%s db_path=%s" % (_backend, config.DB_PATH))


def backend():
    _ensure_init()
    return _backend


def _use_mysql():
    return backend() == "mariadb"


# ==================== 执行接口 ====================
def query(sql, args=()):
    _ensure_init()
    if _use_mysql():
        global _last_error
        try:
            conn = _mysql_get_conn()
            with conn.cursor() as cur:
                q, a = _inline_limit(_mysql_sql(sql), _mysql_args(args))
                q = _unescape_pct(q, a)
                cur.execute(q, a)
                if cur.description is None:
                    return []
                return _mysql_rows_to_dicts(cur.description, cur.fetchall())
        except Exception as e:
            _last_error = str(e)[:300]
            raise
    c = _sqlite_conn()
    cur = c.execute(sql, tuple(args))
    rows = [Row(dict(r)) for r in cur.fetchall()]
    c.commit()
    return rows


def query_one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql, args=()):
    _ensure_init()
    if _use_mysql():
        conn = _mysql_get_conn()
        with conn.cursor() as cur:
            q, a = _inline_limit(_mysql_sql(sql), _mysql_args(args))
            _unescape_pct(q, a)
            cur.execute(q, a)
            return cur.lastrowid
    c = _sqlite_conn()
    cur = c.execute(sql, tuple(args))
    c.commit()
    return cur.lastrowid


def executemany(sql, seq):
    _ensure_init()
    if _use_mysql():
        conn = _mysql_get_conn()
        with conn.cursor() as cur:
            cur.executemany(_to_mysql_sql(_mysql_sql(sql)), [_mysql_args(r) for r in seq])
        return
    c = _sqlite_conn()
    c.executemany(sql, list(seq))
    c.commit()


# ==================== 本地配置表（始终 SQLite） ====================
def local_query(sql, args=()):
    c = _sqlite_conn()
    cur = c.execute(sql, tuple(args))
    rows = [Row(dict(r)) for r in cur.fetchall()]
    c.commit()
    return rows


def local_execute(sql, args=()):
    c = _sqlite_conn()
    cur = c.execute(sql, tuple(args))
    c.commit()
    return cur.lastrowid


# ==================== 后端管理 ====================
def _ensure_mysql_database():
    """在目标实例中创建 cloudops 库与账号授权（需要主机 MariaDB root 权限 → 通过 Agent 完成）"""
    import agent_client
    from util import HttpError
    try:
        res = agent_client.post("/mariadb/ensure-db", {
            "db": config.PLATFORM_DB_NAME, "user": config.PLATFORM_DB_USER,
            "password": config.PLATFORM_DB_PASS})
        return True, res.get("data", {})
    except HttpError as e:
        return False, {"error": str(e.body)[:300]}


def switch_backend(name, user="admin", migrate=True):
    """切换后端。切换后立即在进程内生效并返回状态。"""
    global _backend, _last_error
    name = (name or "sqlite").strip().lower()
    if name not in ("sqlite", "mariadb"):
        raise ValueError("不支持的后端: %s" % name)
    cur = backend()
    if name == cur:
        return {"backend": cur, "changed": False}
    result = {"from": cur, "to": name, "migrated": {}}
    if name == "mariadb":
        ok, info = _ensure_mysql_database()
        if not ok:
            raise RuntimeError("准备 MariaDB 数据库/账号失败: %s" % info.get("error", info))
        # 测试连接
        try:
            conn = _mysql_conn()
            with conn.cursor() as c2:
                c2.execute("SELECT 1")
            _mysql_init(conn)
            conn.close()
        except Exception as e:
            raise RuntimeError("连接 MariaDB 失败：%s" % str(e)[:200])
        # 关闭旧连接
        _close_mysql_conn()
    old = cur
    _set_local_backend(name)
    _backend = name
    _last_error = ""
    _close_mysql_conn()
    if migrate:
        try:
            result["migrated"] = migrate_data(old, name)
        except Exception as e:
            log("migrate data failed: %s" % traceback.format_exc()[:600])
            result["migrate_error"] = str(e)[:300]
    return result


def _set_local_backend(name):
    c = _sqlite_conn()
    now = now_str()
    c.execute("INSERT INTO settings(key,value,updated_at,updated_by) VALUES('db_backend',?,?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
              (name, now, "system"))
    c.commit()


def _close_mysql_conn():
    conn = getattr(_local, "mysql_conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _local.mysql_conn = None


def migrate_data(src, dst, clear_dst=True):
    """把 src 后端的业务表数据复制到 dst（目标表先清空，除 sessions）"""
    global _backend
    prev = _backend
    stats = {}
    try:
        # 读取源数据（逐表）
        _backend = src
        _close_mysql_conn()
        data = {}
        for t in DATA_TABLES:
            try:
                if t == "metric_samples":
                    rows = query("SELECT * FROM metric_samples ORDER BY ts DESC LIMIT ?", (SAMPLE_MIGRATE_ROWS,))
                else:
                    rows = query("SELECT * FROM %s ORDER BY rowid" % t) if src == "sqlite" else query("SELECT * FROM %s ORDER BY id" % t)
                data[t] = [dict(r) for r in rows]
            except Exception as e:
                data[t] = []
                stats[t] = {"error": str(e)[:120]}
        # 写入目标
        _backend = dst
        _close_mysql_conn()
        for t, rows in data.items():
            if isinstance(stats.get(t), dict):
                continue
            try:
                if dst == "mariadb":
                    _mysql_get_conn()
                    if clear_dst:
                        execute("DELETE FROM `%s`" % t)
                elif clear_dst:
                    c = _sqlite_conn()
                    c.execute("DELETE FROM %s" % t)
                    c.commit()
                if not rows:
                    stats[t] = 0
                    continue
                cols = list(rows[0].keys())
                # 只在目标表中存在的列
                placeholders = ",".join(["?"] * len(cols))
                collist = ",".join(["`%s`" % x for x in cols])
                sql = "INSERT INTO `%s`(%s) VALUES(%s)" % (t, collist, placeholders)
                # 批量写入
                batch = []
                for r in rows:
                    batch.append(tuple(r.get(x) for x in cols))
                if dst == "mariadb" and t == "metric_samples":
                    # 分块写入，避免单条过大
                    for i in range(0, len(batch), 500):
                        executemany(sql, batch[i:i + 500])
                else:
                    executemany(sql, batch)
                stats[t] = len(rows)
            except Exception as e:
                stats[t] = {"error": str(e)[:160]}
        return stats
    finally:
        _backend = prev
        _close_mysql_conn()


def status():
    """存储状态：当前后端、连接状态、各表行数、SQLite 文件大小"""
    _ensure_init()
    out = {"backend": backend(), "env_default": config.DATA_BACKEND,
           "sqlite": {"path": config.DB_PATH, "size": 0},
           "mariadb": {"host": config.PLATFORM_DB_HOST, "port": config.PLATFORM_DB_PORT,
                       "database": config.PLATFORM_DB_NAME, "user": config.PLATFORM_DB_USER},
           "tables": {}, "ok": True, "error": ""}
    try:
        out["sqlite"]["size"] = os.path.getsize(config.DB_PATH) if os.path.exists(config.DB_PATH) else 0
    except Exception:
        pass
    try:
        for t in DATA_TABLES:
            out["tables"][t] = query_one("SELECT COUNT(*) AS c FROM `%s`" % t)["c"]
        out["samples_oldest"] = (query_one("SELECT MIN(ts) AS m FROM metric_samples") or {}).get("m")
    except Exception as e:
        out["ok"] = False
        out["error"] = str(e)[:300]
        out["tables"] = {t: {"error": str(e)[:100]} for t in DATA_TABLES}
    # MariaDB 连通性（仅信息）
    try:
        if _use_mysql():
            conn = _mysql_get_conn()
            with conn.cursor() as cur:
                cur.execute("SELECT @@version, @@port, DATABASE()")
                r = cur.fetchone()
            out["mariadb"]["server_version"] = str(r[0])
            out["mariadb"]["connected"] = True
        else:
            # 只做一次轻量探测（不建库）
            out["mariadb"]["connected"] = False
    except Exception as e:
        out["mariadb"]["connected"] = False
        out["mariadb"]["error"] = str(e)[:200]
    out["writable"] = True
    return out


def test_mariadb():
    """测试 MariaDB 连接（不切换后端）：返回 (ok, detail)"""
    _ensure_mysql_database()
    try:
        conn = _mysql_conn()
        with conn.cursor() as cur:
            cur.execute("SELECT @@version, @@port, DATABASE(), NOW()")
            r = cur.fetchone()
        conn.close()
        return True, "已连接 MariaDB %s，库 %s，服务端时间 %s" % (r[0], r[2], str(r[3])[:19])
    except Exception as e:
        return False, str(e)[:300]


# ---------------- 审计 ----------------
def audit(user, action, target="", detail=""):
    try:
        execute("INSERT INTO audit_logs(ts,user,action,target,detail) VALUES(?,?,?,?,?)",
                (now_str(), user or "system", action, str(target), str(detail)[:1000]))
    except Exception:
        pass


# ---------------- 会话 ----------------
def create_session(token, user):
    expires = now_ts() + config.SESSION_TTL
    try:
        execute("INSERT INTO sessions(token,user,expires) VALUES(?,?,?)", (token, user, expires))
    except Exception:
        # MariaDB 方言无 OR REPLACE：冲突时先删后插
        execute("DELETE FROM sessions WHERE token=?", (token,))
        execute("INSERT INTO sessions(token,user,expires) VALUES(?,?,?)", (token, user, expires))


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


def add_samples(pairs):
    """pairs: [(ts, metric, value), ...] 批量写入"""
    if not pairs:
        return
    executemany("INSERT OR REPLACE INTO metric_samples(ts,metric,value) VALUES(?,?,?)",
                [(int(t), m, float(v)) for t, m, v in pairs])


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


def _k8s_event_key(ev):
    raw = "%s|%s|%s|%s" % (ev.get("namespace", ""), ev.get("object", ""), ev.get("reason", ""), ev.get("message", ""))
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def record_k8s_events(events):
    """将 K8s 事件按 命名空间+对象+原因+消息 聚合写入持久化历史"""
    if not events:
        return 0
    now = now_str()
    saved = 0
    for ev in events:
        ns = str(ev.get("namespace") or "")[:128]
        obj = str(ev.get("object") or "")[:512]
        reason = str(ev.get("reason") or "")[:255]
        message = str(ev.get("message") or "")
        typ = str(ev.get("type") or "Normal")[:32]
        try:
            cnt = max(1, int(ev.get("count") or 1))
        except Exception:
            cnt = 1
        last_seen = str(ev.get("time") or now)[:32]
        key = _k8s_event_key({"namespace": ns, "object": obj, "reason": reason, "message": message})
        row = query_one("SELECT event_count, first_seen FROM k8s_event_history WHERE event_key=?", (key,))
        if row is None:
            try:
                execute("""INSERT INTO k8s_event_history(event_key,type,reason,message,namespace,object,event_count,first_seen,last_seen,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (key, typ, reason, message, ns, obj, cnt, last_seen, last_seen, now))
            except Exception:
                execute("""UPDATE k8s_event_history SET type=?, event_count=?, last_seen=?, updated_at=? WHERE event_key=?""",
                        (typ, max(1, cnt), last_seen, now, key))
        else:
            db_cnt = max(1, int(row.get("event_count") or 1))
            execute("""UPDATE k8s_event_history
                       SET type=?, event_count=?, last_seen=CASE WHEN last_seen>? THEN last_seen ELSE ? END, updated_at=?
                       WHERE event_key=?""",
                    (typ, max(db_cnt, cnt), last_seen, last_seen, now, key))
        saved += 1
    return saved


def list_k8s_event_history(ns=None, limit=120, days=7, only_warning=False):
    try:
        limit = int(limit)
    except Exception:
        limit = 120
    limit = max(1, min(limit, 500))
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts() - max(1, int(days)) * 86400))
    sql = """SELECT type,reason,message,namespace,object,event_count,first_seen,last_seen
             FROM k8s_event_history WHERE last_seen>=?"""
    args = [cutoff]
    if ns:
        sql += " AND namespace=?"
        args.append(ns)
    if only_warning:
        sql += " AND type<>'Normal'"
    sql += " ORDER BY last_seen DESC LIMIT ?"
    args.append(limit)
    rows = query(sql, args)
    out = []
    for r in rows:
        out.append({
            "type": r["type"] or "Normal",
            "reason": r["reason"] or "",
            "message": r["message"] or "",
            "namespace": r["namespace"] or "",
            "object": r["object"] or "",
            "count": int(r["event_count"] or 1),
            "time": r["last_seen"] or "",
            "first_seen": r["first_seen"] or "",
        })
    return out


def cleanup_k8s_events(days=7):
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts() - max(1, int(days)) * 86400))
    execute("DELETE FROM k8s_event_history WHERE last_seen < ?", (cutoff,))


def upsert_alert_history(alerts):
    """alerts: [{fingerprint, alertname, severity, summary, instance, starts_at, status}]"""
    ts = now_str()
    seen = set()
    for a in alerts:
        fp = a.get("fingerprint") or a.get("alertname", "")
        seen.add(fp)
        row = query_one("SELECT fingerprint, status FROM alert_history WHERE fingerprint=?", (fp,))
        if row is None:
            try:
                execute("""INSERT INTO alert_history(fingerprint,alertname,severity,summary,instance,starts_at,last_seen,ends_at,status)
                           VALUES(?,?,?,?,?,?,?,NULL,?)""",
                        (fp, a.get("alertname", ""), a.get("severity", ""), a.get("summary", ""),
                         a.get("instance", ""), a.get("starts_at", ts), ts, "firing"))
            except Exception:
                pass
        else:
            execute("UPDATE alert_history SET last_seen=?, status='firing', ends_at=NULL, summary=?, severity=? WHERE fingerprint=?",
                    (ts, a.get("summary", ""), a.get("severity", ""), fp))
    # 不再活跃的告警标记为 resolved
    active = query("SELECT fingerprint FROM alert_history WHERE status='firing'")
    for r in active:
        if r["fingerprint"] not in seen:
            execute("UPDATE alert_history SET status='resolved', ends_at=? WHERE fingerprint=?", (ts, r["fingerprint"]))
