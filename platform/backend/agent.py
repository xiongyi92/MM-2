#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CloudOps 主机 Agent：采集/管理物理主机上的 MariaDB、RabbitMQ、Memcached、OVS 与系统服务
运行在 192.168.43.5，监听 0.0.0.0:9199，仅接受带 X-Agent-Token 的请求。
仅依赖 Python 标准库。
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("AGENT_PORT", "9199"))
TOKEN = os.environ.get("AGENT_TOKEN", "cloudops-agent-2026")
BACKUP_DIR = os.environ.get("BACKUP_DIR", "/data/backup")

SERVICES = [
    ("httpd", "HTTP / Keystone / Placement / Horizon"),
    ("mariadb", "MariaDB 数据库"),
    ("rabbitmq-server", "RabbitMQ 消息队列"),
    ("memcached", "Memcached 缓存"),
    ("openvswitch", "Open vSwitch"),
    ("openstack-nova-api", "Nova API"),
    ("openstack-nova-compute", "Nova Compute"),
    ("openstack-nova-conductor", "Nova Conductor"),
    ("openstack-nova-scheduler", "Nova Scheduler"),
    ("neutron-server", "Neutron Server"),
    ("neutron-openvswitch-agent", "Neutron OVS Agent"),
    ("neutron-dhcp-agent", "Neutron DHCP Agent"),
    ("neutron-metadata-agent", "Neutron Metadata Agent"),
    ("neutron-l3-agent", "Neutron L3 Agent"),
    ("openstack-glance-api", "Glance API"),
    ("prometheus", "Prometheus"),
    ("alertmanager", "Alertmanager"),
    ("grafana-server", "Grafana"),
    ("node_exporter", "node_exporter"),
    ("blackbox_exporter", "blackbox_exporter"),
    ("openstack-exporter", "openstack-exporter"),
    ("ovs-provider", "OVS Provider 网络初始化"),
]

RESTART_WHITELIST = {
    "mariadb", "rabbitmq-server", "memcached", "openvswitch", "httpd", "prometheus",
    "alertmanager", "grafana-server", "openstack-nova-compute", "neutron-server",
    "openstack-nova-api", "openstack-nova-conductor", "openstack-nova-scheduler",
    "openstack-glance-api", "node_exporter", "blackbox_exporter", "openstack-exporter",
}

SYSTEM_DBS = {"information_schema", "performance_schema", "mysql", "sys"}

_qps_cache = {"ts": 0.0, "queries": 0.0, "qps": 0.0}
_qps_lock = threading.Lock()


def run(cmd, timeout=15, input_text=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True,
                           timeout=timeout, input=input_text)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时"
    except Exception as e:
        return 1, "", str(e)


def mysql_rows(sql, timeout=15):
    code, out, err = run(["mysql", "-N", "-B", "-e", sql], timeout=timeout)
    if code != 0:
        raise RuntimeError("mysql 执行失败: %s" % (err or out)[:300])
    rows = []
    for line in out.splitlines():
        rows.append(line.split("\t"))
    return rows


def mysql_kv(sql):
    rows = mysql_rows(sql)
    return {r[0]: (r[1] if len(r) > 1 else "") for r in rows}


# ---------------- 主机信息 ----------------
_prev_cpu = {"total": 0, "idle": 0, "ts": 0.0}


def cpu_percent():
    def read():
        with open("/proc/stat") as f:
            parts = f.readline().split()
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return sum(vals), idle

    t1, i1 = read()
    time.sleep(0.15)
    t2, i2 = read()
    dt = t2 - t1
    di = i2 - i1
    if dt <= 0:
        return 0.0
    return round(max(0.0, min(100.0, (1 - di / dt) * 100)), 1)


def host_overview():
    meminfo = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            meminfo[k] = int(v.strip().split()[0]) * 1024
    mem_total = meminfo.get("MemTotal", 0)
    mem_avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
    mem_used = mem_total - mem_avail
    swap_total = meminfo.get("SwapTotal", 0)
    swap_free = meminfo.get("SwapFree", 0)
    with open("/proc/loadavg") as f:
        la = f.read().split()
    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    disk = {}
    for mnt in ("/", "/data"):
        try:
            u = shutil.disk_usage(mnt)
            disk[mnt] = {"total": u.total, "used": u.used, "free": u.free,
                         "percent": round(u.used / u.total * 100, 1) if u.total else 0}
        except Exception:
            pass
    # 网络流量（所有非 lo 接口累计字节）
    rx = tx = 0
    try:
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                name, data = line.split(":", 1)
                if name.strip() == "lo":
                    continue
                cols = data.split()
                rx += int(cols[0])
                tx += int(cols[8])
    except Exception:
        pass
    os_name = ""
    for p in ("/etc/openEuler-release", "/etc/os-release"):
        if os.path.exists(p):
            with open(p) as f:
                first = f.readline().strip()
            if p.endswith("openEuler-release"):
                os_name = first
                break
            m = re.search(r'PRETTY_NAME="?([^"\n]+)', open(p).read())
            os_name = m.group(1) if m else first
    with open("/proc/cpuinfo") as f:
        model = ""
        for line in f:
            if line.startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
    return {
        "hostname": socket.gethostname(), "os": os_name, "kernel": os.uname().release,
        "cpu_model": model, "cpu_count": os.cpu_count(),
        "cpu_percent": cpu_percent(),
        "load": {"1": float(la[0]), "5": float(la[1]), "15": float(la[2])},
        "uptime_seconds": int(uptime),
        "mem": {"total": mem_total, "used": mem_used, "available": mem_avail,
                "percent": round(mem_used / mem_total * 100, 1) if mem_total else 0},
        "swap": {"total": swap_total, "used": swap_total - swap_free,
                 "percent": round((swap_total - swap_free) / swap_total * 100, 1) if swap_total else 0},
        "disk": disk,
        "net": {"rx_bytes": rx, "tx_bytes": tx},
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def service_state(name):
    code, out, _ = run(["systemctl", "is-active", name], timeout=5)
    code2, out2, _ = run(["systemctl", "show", "-p", "MainPID", "-p", "ActiveEnterTimestamp", name], timeout=5)
    props = {}
    for line in out2.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k] = v
    return {"name": name, "active": out.strip(), "state": "active" if out.strip() == "active" else "inactive",
            "pid": int(props.get("MainPID", "0") or 0),
            "since": props.get("ActiveEnterTimestamp", "")}


def services():
    with ThreadPoolExecutor(max_workers=8) as ex:
        states = list(ex.map(lambda x: service_state(x[0]), SERVICES))
    for s, (n, desc) in zip(states, SERVICES):
        s["desc"] = desc
    return states


# ---------------- MariaDB ----------------
def mariadb_status():
    st = mysql_kv("SHOW GLOBAL STATUS")
    var = mysql_kv("SHOW GLOBAL VARIABLES")
    svc = service_state("mariadb")
    datadir = var.get("datadir", "/var/lib/mysql")
    du = 0
    code, out, _ = run(["du", "-sb", datadir], timeout=10)
    if code == 0:
        try:
            du = int(out.split()[0])
        except Exception:
            du = 0
    queries = float(st.get("Queries", 0) or 0)
    now = time.time()
    qps = 0.0
    with _qps_lock:
        if _qps_cache["ts"] and now > _qps_cache["ts"] and queries >= _qps_cache["queries"]:
            qps = (queries - _qps_cache["queries"]) / (now - _qps_cache["ts"])
        _qps_cache.update({"ts": now, "queries": queries, "qps": qps})
    bp_total = float(st.get("Innodb_buffer_pool_pages_total", 1) or 1)
    bp_free = float(st.get("Innodb_buffer_pool_pages_free", 0) or 0)
    return {
        "active": svc["state"], "version": var.get("version", ""), "port": int(var.get("port", 3306) or 3306),
        "datadir": datadir, "datadir_size": du,
        "max_connections": int(var.get("max_connections", 0) or 0),
        "character_set": var.get("character_set_server", ""),
        "uptime": int(float(st.get("Uptime", 0) or 0)),
        "threads_connected": int(float(st.get("Threads_connected", 0) or 0)),
        "threads_running": int(float(st.get("Threads_running", 0) or 0)),
        "max_used_connections": int(float(st.get("Max_used_connections", 0) or 0)),
        "qps": round(qps, 2),
        "queries": int(queries),
        "slow_queries": int(float(st.get("Slow_queries", 0) or 0)),
        "aborted_connects": int(float(st.get("Aborted_connects", 0) or 0)),
        "com_select": int(float(st.get("Com_select", 0) or 0)),
        "com_insert": int(float(st.get("Com_insert", 0) or 0)),
        "com_update": int(float(st.get("Com_update", 0) or 0)),
        "com_delete": int(float(st.get("Com_delete", 0) or 0)),
        "open_tables": int(float(st.get("Open_tables", 0) or 0)),
        "bytes_received": int(float(st.get("Bytes_received", 0) or 0)),
        "bytes_sent": int(float(st.get("Bytes_sent", 0) or 0)),
        "buffer_pool_used_pct": round((bp_total - bp_free) / bp_total * 100, 1) if bp_total else 0,
        "table_locks_waited": int(float(st.get("Table_locks_waited", 0) or 0)),
    }


def mariadb_databases():
    rows = mysql_rows(
        "SELECT table_schema, COUNT(*), COALESCE(ROUND(SUM(data_length+index_length)/1024/1024,2),0) "
        "FROM information_schema.tables GROUP BY table_schema ORDER BY 3 DESC")
    out = []
    for r in rows:
        name = r[0]
        out.append({"name": name, "tables": int(r[1]), "size_mb": float(r[2]),
                    "system": name in SYSTEM_DBS})
    return out


def mariadb_tables(db):
    if not re.match(r"^[A-Za-z0-9_]+$", db or ""):
        raise ValueError("非法数据库名")
    rows = mysql_rows(
        "SELECT table_name, COALESCE(table_rows,0), ROUND((data_length+index_length)/1024/1024,2), "
        "COALESCE(engine,''), COALESCE(table_collation,'') FROM information_schema.tables "
        "WHERE table_schema='%s' ORDER BY 3 DESC, 1" % db)
    return [{"name": r[0], "rows": int(r[1] or 0), "size_mb": float(r[2] or 0),
             "engine": r[3], "collation": r[4]} for r in rows]


def mariadb_backup(db):
    if not re.match(r"^[A-Za-z0-9_]+$", db or ""):
        raise ValueError("非法数据库名")
    if db in SYSTEM_DBS:
        raise ValueError("不允许备份系统库: %s" % db)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    fname = "%s_%s.sql" % (db, ts)
    fpath = os.path.join(BACKUP_DIR, fname)
    t0 = time.time()
    with open(fpath, "wb") as f:
        p = subprocess.run(["mysqldump", "--single-transaction", "--routines", "--triggers", "--events", db],
                           stdout=f, stderr=subprocess.PIPE, timeout=300)
    if p.returncode != 0:
        try:
            os.remove(fpath)
        except Exception:
            pass
        raise RuntimeError("mysqldump 失败: %s" % p.stderr.decode("utf-8", "replace")[:300])
    return {"name": fname, "path": fpath, "size": os.path.getsize(fpath),
            "duration": round(time.time() - t0, 2), "db": db, "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def mariadb_backups():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    out = []
    for fn in os.listdir(BACKUP_DIR):
        if not fn.endswith(".sql"):
            continue
        p = os.path.join(BACKUP_DIR, fn)
        st = os.stat(p)
        out.append({"name": fn, "size": st.st_size,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))})
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out


# ---------------- MariaDB 查询（只读）/ 动态变量 / 日志 ----------------
QUERY_MAX_ROWS = 500
_SQL_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|TRUNCATE|RENAME|GRANT|REVOKE|SET|CALL|LOCK|UNLOCK|LOAD|HANDLER|DO|PREPARE|EXECUTE|DEALLOCATE|INTO\s+OUTFILE|INTO\s+DUMPFILE|PROCEDURE|BEGIN|COMMIT|ROLLBACK|SAVEPOINT)\b", re.I)


def _sql_validate(sql):
    """仅允许单条只读查询：SELECT / SHOW / DESCRIBE / DESC / EXPLAIN"""
    s = (sql or "").strip()
    if not s:
        raise ValueError("SQL 不能为空")
    if len(s) > 5000:
        raise ValueError("SQL 过长（最多 5000 字符）")
    # 去掉末尾分号（允许单个分号结尾）
    while s.endswith(";"):
        s = s[:-1].rstrip()
    # 去除字符串字面量与反引号后再做多语句/关键字检测
    stripped = re.sub(r"'(?:[^'\\]|\\.|'')*'", "''", s)
    stripped = re.sub(r'"(?:[^"\\]|\\.|"")*"', '""', stripped)
    stripped = re.sub(r"`[^`]*`", "``", stripped)
    stripped = re.sub(r"/\*.*?\*/", " ", stripped, flags=re.S)
    stripped = re.sub(r"--[^\n]*", " ", stripped)
    stripped = re.sub(r"#[^\n]*", " ", stripped)
    if ";" in stripped:
        raise ValueError("不允许多条语句，请只输入一条查询")
    first = stripped.strip().split(None, 1)[0].upper() if stripped.strip() else ""
    if first not in ("SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"):
        raise ValueError("仅支持只读查询（SELECT / SHOW / DESCRIBE / EXPLAIN）")
    m = _SQL_FORBIDDEN.search(stripped)
    if m:
        raise ValueError("查询包含不允许的关键字: %s" % m.group(1).upper())
    if re.search(r"\bFOR\s+UPDATE\b|\bLOCK\s+IN\s+SHARE\b", stripped, re.I):
        raise ValueError("不支持加锁查询")
    return s


def _sql_unescape(cell):
    if "\\" not in cell:
        return cell
    return (cell.replace("\\\\", "\x01").replace("\\n", "\n").replace("\\t", "\t")
            .replace("\\r", "\r").replace("\\0", "\x00").replace("\x01", "\\"))


def _sql_split_tsv(line):
    """mysql --batch --raw：字段以 \t 分隔，字段内的真实制表符/换行被转义为 \t / \n"""
    return [_sql_unescape(c) for c in line.split("\t")]


def mariadb_query(db, sql, limit=None):
    """执行只读 SQL，返回 columns / rows / rowcount / elapsed_ms / truncated / db"""
    if db and not re.match(r"^[A-Za-z0-9_]+$", db):
        raise ValueError("非法数据库名")
    s = _sql_validate(sql)
    first = s.lstrip().split(None, 1)[0].upper()
    try:
        lim = int(limit) if limit not in (None, "") else QUERY_MAX_ROWS
    except Exception:
        lim = QUERY_MAX_ROWS
    lim = max(1, min(lim, QUERY_MAX_ROWS))
    wrapped = False
    if first in ("SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "WITH"):
        # 外层包一层子查询强制限制返回行数；EXPLAIN / DESCRIBE 等不包
        if first in ("SELECT", "WITH"):
            s = "SELECT * FROM (%s) AS _cloudops_q LIMIT %d" % (s, lim + 1)
            wrapped = True
        # SHOW / DESCRIBE / DESC / EXPLAIN 不支持作为派生表子查询，直接执行并在结果侧截断
    t0 = time.time()
    # 用 --xml 可保留列名（为空时回退批处理模式）
    rows = []
    cols = []
    args = ["mysql"]
    if db:
        args.append(db)
    args += ["--batch", "--raw", "-e", s]
    try:
        p = subprocess.run(args, capture_output=True, timeout=30)
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired:
        raise ValueError("查询超时（30 秒）")
    if p.returncode != 0:
        raise ValueError("SQL 执行失败: %s" % (err or "unknown error")[:500])
    lines = out.splitlines()
    if lines:
        cols = _sql_split_tsv(lines[0])
        for line in lines[1:]:
            rows.append(_sql_split_tsv(line))
    truncated = False
    if (wrapped or first in ("SHOW", "DESCRIBE", "DESC", "EXPLAIN")) and len(rows) > lim:
        rows = rows[:lim]
        truncated = True
    elapsed = round((time.time() - t0) * 1000, 1)
    return {"db": db, "columns": cols, "rows": rows, "rowcount": len(rows),
            "truncated": truncated, "elapsed_ms": elapsed, "limit": lim, "sql": s if not wrapped else sql.strip()}


# 允许在线动态修改的 MariaDB 全局变量（白名单: 校验类型/范围）
MARIADB_VAR_WHITELIST = {
    "max_connections": ("int", 10, 100000),
    "slow_query_log": ("enum", ["ON", "OFF"], None),
    "long_query_time": ("float", 0, 3600),
    "max_allowed_packet": ("int", 1024, 1073741824),
    "wait_timeout": ("int", 10, 31536000),
    "interactive_timeout": ("int", 10, 31536000),
    "innodb_buffer_pool_size": ("int", 1048576, 68719476736),
    "innodb_lock_wait_timeout": ("int", 1, 3600),
    "innodb_io_capacity": ("int", 100, 100000),
    "max_heap_table_size": ("int", 16384, 4294967296),
    "tmp_table_size": ("int", 16384, 4294967296),
    "table_open_cache": ("int", 10, 1000000),
    "sort_buffer_size": ("int", 32768, 1073741824),
    "join_buffer_size": ("int", 128, 1073741824),
    "query_cache_type": ("enum", ["ON", "OFF", "DEMAND"], None),
    "log_slow_admin_statements": ("enum", ["ON", "OFF"], None),
    "log_queries_not_using_indexes": ("enum", ["ON", "OFF"], None),
    "general_log": ("enum", ["ON", "OFF"], None),
}

# 在「数据库日志」中展示的变量分组
MARIADB_VAR_GROUPS = {
    "connections": ["max_connections", "thread_cache_size", "wait_timeout", "interactive_timeout", "max_used_connections"],
    "performance": ["innodb_buffer_pool_size", "innodb_buffer_pool_instances", "innodb_log_file_size",
                    "innodb_flush_log_at_trx_commit", "innodb_io_capacity", "query_cache_type", "query_cache_size",
                    "tmp_table_size", "max_heap_table_size", "table_open_cache", "table_definition_cache"],
    "logging": ["log_error", "slow_query_log", "slow_query_log_file", "long_query_time", "log_output",
                "general_log", "general_log_file", "log_queries_not_using_indexes", "log_slow_admin_statements",
                "log_warnings"],
    "character": ["character_set_server", "collation_server", "character_set_database", "collation_database"],
    "network": ["port", "bind_address", "max_allowed_packet", "net_read_timeout", "net_write_timeout", "max_connections"],
}


def mariadb_variables():
    """当前全局变量（用于动态配置面板）"""
    var = mysql_kv("SHOW GLOBAL VARIABLES")
    st = mysql_kv("SHOW GLOBAL STATUS")
    out = []
    for name, (typ, a, b) in MARIADB_VAR_WHITELIST.items():
        out.append({"name": name, "value": var.get(name, ""), "type": typ,
                    "min": a if typ in ("int", "float") else None,
                    "max": b if typ in ("int", "float") else None,
                    "options": a if typ == "enum" else None})
    groups = {g: {k: var.get(k, "") for k in ks} for g, ks in MARIADB_VAR_GROUPS.items()}
    groups["connections"]["max_used_connections"] = st.get("Max_used_connections", "")
    groups["connections"]["threads_connected"] = st.get("Threads_connected", "")
    groups["connections"]["threads_running"] = st.get("Threads_running", "")
    return {"dynamic": out, "groups": groups,
            "slow_queries": st.get("Slow_queries", "0"), "queries": st.get("Queries", "0")}


def mariadb_set_variable(name, value):
    """在线修改全局变量（SET GLOBAL）。持久化到 /etc/my.cnf.d/cloudops-dynamic.cnf 以便重启后保持。"""
    name = (name or "").strip().lower()
    if name not in MARIADB_VAR_WHITELIST:
        raise ValueError("变量 %s 不在允许动态修改的白名单中" % name)
    typ, a, b = MARIADB_VAR_WHITELIST[name]
    v = str(value).strip() if value is not None else ""
    if typ == "int":
        try:
            iv = int(float(v))
        except Exception:
            raise ValueError("%s 需要整数" % name)
        if iv < a or iv > b:
            raise ValueError("%s 取值范围 %d ~ %d" % (name, a, b))
        sql_v = str(iv)
        norm = iv
    elif typ == "float":
        try:
            fv = float(v)
        except Exception:
            raise ValueError("%s 需要数字" % name)
        if fv < a or fv > b:
            raise ValueError("%s 取值范围 %s ~ %s" % (name, a, b))
        sql_v = str(fv)
        norm = fv
    else:
        up = v.upper()
        if up not in a:
            raise ValueError("%s 仅支持 %s" % (name, "/".join(a)))
        sql_v = up
        norm = up
    code, out, err = run(["mysql", "-e", "SET GLOBAL %s = %s" % (name, sql_v)], timeout=15)
    if code != 0:
        raise ValueError("设置失败: %s" % (err or out)[:300])
    # 持久化（尽力而为，失败不影响在线生效）
    persisted = False
    cnf = "/etc/my.cnf.d/cloudops-dynamic.cnf"
    try:
        lines = []
        if os.path.exists(cnf):
            with open(cnf) as f:
                lines = [l for l in f.read().splitlines() if not l.strip().lower().startswith(name.replace("_", "-") + " ") and l.strip().lower() != name]
        if not lines:
            lines = ["# CloudOps 平台动态修改的 MariaDB 全局变量（重启后保持）", "[mysqld]"]
        lines.append("%s = %s" % (name.replace("_", "-"), sql_v))
        os.makedirs(os.path.dirname(cnf), exist_ok=True)
        with open(cnf, "w") as f:
            f.write("\n".join(lines) + "\n")
        persisted = True
    except Exception:
        pass
    cur = mysql_kv("SHOW GLOBAL VARIABLES LIKE '%s'" % name).get(name, "")
    return {"name": name, "value": cur, "requested": sql_v, "persisted": persisted}


def _read_tail(path, lines=200, max_bytes=512 * 1024):
    if not path or not os.path.isfile(path):
        return None
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
        data = f.read()
    text = data.decode("utf-8", "replace")
    out = text.splitlines()
    return out[-lines:] if lines > 0 else out


def mariadb_logs(typ="error", lines=200):
    """数据库日志：error（错误日志）/ slow（慢查询日志）/ general（通用日志）"""
    typ = (typ or "error").lower()
    try:
        n = max(10, min(int(lines or 200), 2000))
    except Exception:
        n = 200
    var = mysql_kv("SHOW GLOBAL VARIABLES")
    datadir = var.get("datadir", "/var/lib/mysql/")
    if typ == "slow":
        path = var.get("slow_query_log_file", "slow.log")
        if not os.path.isabs(path):
            path = os.path.join(datadir, path)
        enabled = (var.get("slow_query_log", "OFF").upper() == "ON")
    elif typ == "general":
        path = var.get("general_log_file", "")
        if path and not os.path.isabs(path):
            path = os.path.join(datadir, path)
        enabled = (var.get("general_log", "OFF").upper() == "ON")
    else:
        path = var.get("log_error", "")
        if path and not os.path.isabs(path):
            path = os.path.join(datadir, path)
        enabled = True
    if typ == "error" and (not path or not os.path.isfile(path)):
        for cand in ("/var/log/mariadb/mariadb.log", "/var/log/mysql/mysql.log", os.path.join(datadir, "mariadb.log")):
            if os.path.isfile(cand):
                path = cand
                break
    exists = bool(path and os.path.isfile(path))
    content = _read_tail(path, n) if exists else None
    # 慢查询日志文件可能为空；统计级别
    slow_count = mysql_kv("SHOW GLOBAL STATUS").get("Slow_queries", "0")
    return {"type": typ, "path": path or "", "enabled": enabled, "exists": exists,
            "lines": content if content is not None else [], "requested": n,
            "size": os.path.getsize(path) if exists else 0,
            "slow_queries": int(float(slow_count or 0)), "datadir": datadir,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def mariadb_slowlog_control(action):
    """开启/关闭慢查询日志（动态）"""
    on = (action == "on")
    code, out, err = run(["mysql", "-e", "SET GLOBAL slow_query_log = '%s'" % ("ON" if on else "OFF")], timeout=15)
    if code != 0:
        raise ValueError("操作失败: %s" % (err or out)[:300])
    return mariadb_logs("slow", 10) | {"action": action}


def mariadb_flush_logs():
    """FLUSH LOGS：轮转错误/慢查询日志文件"""
    code, out, err = run(["mysql", "-e", "FLUSH LOGS"], timeout=15)
    if code != 0:
        raise ValueError("操作失败: %s" % (err or out)[:300])
    return {"ok": True, "time": time.strftime("%Y-%m-%d %H:%M:%S")}


def _hexify(password):
    """把密码转为 'caching_sha256' 认证所需的字节（libpq 的 SCRAM 校验使用）"""
    return password


def mariadb_ensure_platform_db(db, user, password):
    """为平台数据后端创建 MariaDB 库与账号（本机 socket 以 root 身份执行 mysql）"""
    if not re.match(r"^[A-Za-z0-9_]{1,64}$", db or "") or not re.match(r"^[A-Za-z0-9_]{1,32}$", user or ""):
        raise ValueError("非法库名或用户名")
    if not password or len(password) < 6:
        raise ValueError("密码过短")
    pw = password.replace("\\", "\\\\").replace("'", "''")
    exists = mysql_rows("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='%s'" % db)
    sqls = [
        "CREATE DATABASE IF NOT EXISTS `%s` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci" % db,
        "CREATE USER IF NOT EXISTS '%s'@'%%' IDENTIFIED BY '%s'" % (user, pw),
        "ALTER USER '%s'@'%%' IDENTIFIED BY '%s'" % (user, pw),
        "GRANT ALL PRIVILEGES ON `%s`.* TO '%s'@'%%'" % (db, user),
        "FLUSH PRIVILEGES",
    ]
    for sql in sqls:
        code, out, err = run(["mysql", "-e", sql], timeout=20)
        if code != 0:
            raise RuntimeError("执行失败 [%s]: %s" % (sql[:60], (err or out)[:300]))
    return {"db": db, "user": user, "ok": True, "created": not bool(exists), "engine": "mariadb"}


def memcached_stats():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect(("127.0.0.1", 11211))
        s.sendall(b"stats\r\n")
        buf = b""
        while b"END\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    stats = {}
    for line in buf.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "STAT":
            stats[parts[1]] = parts[2]
    get_hits = float(stats.get("get_hits", 0))
    get_misses = float(stats.get("get_misses", 0))
    total = get_hits + get_misses
    limit = float(stats.get("limit_maxbytes", 0) or 0)
    used = float(stats.get("bytes", 0) or 0)
    return {
        "active": service_state("memcached")["state"],
        "version": stats.get("version", ""), "uptime": int(float(stats.get("uptime", 0) or 0)),
        "curr_connections": int(float(stats.get("curr_connections", 0) or 0)),
        "total_connections": int(float(stats.get("total_connections", 0) or 0)),
        "curr_items": int(float(stats.get("curr_items", 0) or 0)),
        "total_items": int(float(stats.get("total_items", 0) or 0)),
        "cmd_get": int(float(stats.get("cmd_get", 0) or 0)),
        "cmd_set": int(float(stats.get("cmd_set", 0) or 0)),
        "get_hits": int(get_hits), "get_misses": int(get_misses),
        "hit_rate": round(get_hits / total * 100, 1) if total else 0,
        "evictions": int(float(stats.get("evictions", 0) or 0)),
        "bytes": int(used), "limit_maxbytes": int(limit),
        "usage_pct": round(used / limit * 100, 1) if limit else 0,
        "threads": int(float(stats.get("threads", 0) or 0)),
    }


def memcached_flush():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect(("127.0.0.1", 11211))
        s.sendall(b"flush_all\r\n")
        return {"result": s.recv(128).decode("utf-8", "replace").strip()}
    finally:
        s.close()


# ---------------- OVS ----------------
def ovs_info():
    code, out, err = run(["ovs-vsctl", "list-br"], timeout=8)
    if code != 0:
        return {"active": False, "bridges": [], "error": err[:200]}
    bridges = []
    for br in [b.strip() for b in out.splitlines() if b.strip()]:
        c2, ports, _ = run(["ovs-vsctl", "list-ports", br], timeout=8)
        c3, flows, _ = run(["ovs-ofctl", "dump-flows", br], timeout=10)
        flow_count = len([l for l in flows.splitlines() if l.strip()]) - 1 if c3 == 0 else 0
        bridges.append({"name": br, "ports": [p.strip() for p in ports.splitlines() if p.strip()],
                        "flows": max(0, flow_count)})
    _, ver_out, _ = run(["ovs-vsctl", "--version"], timeout=8)
    return {"active": True, "bridges": bridges, "version": ver_out.splitlines()[0] if ver_out else ""}


def _ovs_map(val):
    """ovs-vsctl --format=json 的 map 字段格式为 ["map", [[k, v], ...]]"""
    if isinstance(val, list) and len(val) >= 2 and val[0] == "map":
        out = {}
        for pair in val[1] or []:
            if isinstance(pair, list) and len(pair) >= 2:
                out[str(pair[0])] = pair[1]
        return out
    return val if isinstance(val, dict) else {}


def _int(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def network_ifstats():
    """OVS 接口实时字节/包统计（带 Neutron 端口/实例 external_ids 映射），并以 /proc/net/dev 补充非 OVS 网卡"""
    now = time.time()
    out = {"ts": now, "source": "ovs", "interfaces": [], "bridges": [], "error": ""}
    code, txt, err = run(["ovs-vsctl", "--format=json", "--columns=name,external_ids,statistics",
                          "list", "Interface"], timeout=8)
    if code == 0 and txt:
        try:
            rows = json.loads(txt).get("data", [])
            for row in rows:
                if not isinstance(row, list) or len(row) < 3:
                    continue
                name = str(row[0] or "")
                ext = _ovs_map(row[1])
                st = _ovs_map(row[2])
                out["interfaces"].append({
                    "name": name,
                    "iface_id": str(ext.get("iface-id") or ""),
                    "vm_id": str(ext.get("vm-uuid") or ""),
                    "mac": str(ext.get("attached-mac") or ""),
                    "iface_status": str(ext.get("iface-status") or ""),
                    "rx_bytes": _int(st.get("rx_bytes")),
                    "tx_bytes": _int(st.get("tx_bytes")),
                    "rx_packets": _int(st.get("rx_packets")),
                    "tx_packets": _int(st.get("tx_packets")),
                    "rx_errors": _int(st.get("rx_errors")),
                    "tx_errors": _int(st.get("tx_errors")),
                })
            c2, brs, _ = run(["ovs-vsctl", "list-br"], timeout=5)
            if c2 == 0:
                out["bridges"] = [b.strip() for b in brs.splitlines() if b.strip()]
        except Exception as e:
            out["error"] = ("解析 OVS 统计失败: %s" % e)[:200]
    else:
        out["error"] = (err or "ovs-vsctl 不可用")[:200]
    # 非 OVS 接口（物理网卡等）从 /proc/net/dev 补充
    try:
        existing = {x["name"] for x in out["interfaces"]}
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                name, data = line.split(":", 1)
                name = name.strip()
                if not name or name == "lo" or name in existing:
                    continue
                cols = data.split()
                if len(cols) < 16:
                    continue
                out["interfaces"].append({
                    "name": name, "iface_id": "", "vm_id": "", "mac": "", "iface_status": "",
                    "rx_bytes": _int(cols[0]), "tx_bytes": _int(cols[8]),
                    "rx_packets": _int(cols[1]), "tx_packets": _int(cols[9]),
                    "rx_errors": _int(cols[2]), "tx_errors": _int(cols[10]),
                })
    except Exception:
        pass
    return out


def _ovs_bridges():
    code, out, _ = run(["ovs-vsctl", "list-br"], timeout=8)
    return [b.strip() for b in out.splitlines() if b.strip()] if code == 0 else []


def _ovs_version():
    _, v, _ = run(["ovs-vsctl", "--version"], timeout=8)
    return v.splitlines()[0] if v else ""


def _ovs_check_bridge(bridge):
    if bridge not in _ovs_bridges():
        raise ValueError("网桥不存在: %s" % bridge)


def ovs_flows(bridge):
    """查看网桥流表"""
    bridge = (bridge or "").strip()
    _ovs_check_bridge(bridge)
    code, out, err = run(["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", bridge], timeout=10)
    if code != 0:
        raise RuntimeError("dump-flows 失败: %s" % (err or out)[:300])
    flows = []
    for i, line in enumerate(out.splitlines()):
        raw = line.strip()
        if not raw or ("actions=" not in raw and (raw.startswith("NXST_FLOW") or raw.startswith("OFPST_FLOW"))):
            continue
        head, _, actions = raw.partition(" actions=")
        info = {"id": i, "raw": raw, "actions": actions.strip()}
        m = re.search(r"table=(\d+)", head)
        info["table"] = int(m.group(1)) if m else 0
        m = re.search(r"priority=(\d+)", head)
        info["priority"] = int(m.group(1)) if m else 0
        m = re.search(r"n_packets=(\d+)", head)
        info["packets"] = int(m.group(1)) if m else 0
        m = re.search(r"n_bytes=(\d+)", head)
        info["bytes"] = int(m.group(1)) if m else 0
        m = re.search(r"duration=([\d.]+)s", head)
        info["duration"] = float(m.group(1)) if m else 0
        parts = []
        for tok in head.split(","):
            tok = tok.strip()
            if not tok:
                continue
            k = tok.split("=", 1)[0]
            if k in ("cookie", "duration", "table", "n_packets", "n_bytes", "idle_age", "hard_age", "packets", "bytes"):
                continue
            parts.append(tok)
        info["match"] = ",".join(parts)
        flows.append(info)
    return {"bridge": bridge, "flows": flows, "count": len(flows),
            "bridges": _ovs_bridges(), "version": _ovs_version()}


def ovs_add_flow(bridge, match, actions, priority=100, table=0):
    """添加流表项（使用 OpenFlow13）"""
    bridge = (bridge or "").strip()
    _ovs_check_bridge(bridge)
    match = (match or "").strip()
    actions = (actions or "").strip()
    if actions and not re.match(r"^[a-zA-Z0-9_:=()\[\],./+\-\s]{1,300}$", actions):
        raise ValueError("actions 格式不合法")
    if match and not re.match(r"^[a-zA-Z0-9_.:=()\[\],/!<>\-\s]{1,400}$", match):
        raise ValueError("match 格式不合法")
    try:
        pr = int(priority)
    except Exception:
        raise ValueError("priority 需为整数")
    if pr < 0 or pr > 65535:
        raise ValueError("priority 范围 0~65535")
    try:
        tb = int(table)
    except Exception:
        raise ValueError("table 需为整数")
    if tb < 0 or tb > 254:
        raise ValueError("table 范围 0~254")
    mt = re.sub(r"(^|,)\s*priority=\d+\s*(?=,|$)", r"\1", match).strip(",") if match else ""
    spec = "table=%d,priority=%d,%sactions=%s" % (tb, pr, (mt + ",") if mt else "", actions or "normal")
    code, out, err = run(["ovs-ofctl", "-O", "OpenFlow13", "add-flow", bridge, spec], timeout=10)
    if code != 0:
        raise ValueError("添加流表失败: %s" % (err or out)[:400])
    return {"ok": True, "bridge": bridge, "flow": spec}


def ovs_del_flows(bridge, match="", priority=None, table=None):
    """删除匹配的流表项；必须给出 match 或 priority/table，避免误删全部。
    ovs-ofctl 3.x 的 del-flows 不支持把 priority= 作为独立关键字：
      - 同时给出 match 与 priority：--strict 精确删除该条流
      - 仅给出 priority：dump 流表后按 priority 精确删除
      - 仅给出 match（或 table）：按 match 删除所有匹配流"""
    bridge = (bridge or "").strip()
    _ovs_check_bridge(bridge)
    match = (match or "").strip()
    if match and not re.match(r"^[a-zA-Z0-9_.:=()\[\],/!<>\-\s]{1,400}$", match):
        raise ValueError("match 格式不合法")
    mt = re.sub(r"(^|,)\s*priority=\d+\s*(?=,|$)", r"\1", match).strip(",") if match else ""
    has_pr = priority not in (None, "")
    has_tb = table not in (None, "")
    if not mt and not has_pr and not has_tb:
        raise ValueError("需指定 match 条件或 priority/table，避免误删全部流表")
    if mt and not has_pr:
        spec = ",".join(([mt] if mt else []) + (["table=%d" % int(table)] if has_tb else []))
        code, out, err = run(["ovs-ofctl", "-O", "OpenFlow13", "del-flows", bridge, spec], timeout=10)
        if code != 0:
            raise ValueError("删除流表失败: %s" % (err or out)[:400])
        return {"ok": True, "bridge": bridge, "spec": spec}
    if mt and has_pr:
        spec = "priority=%d,%s%s" % (int(priority), mt, (",table=%d" % int(table)) if has_tb else "")
        code, out, err = run(["ovs-ofctl", "-O", "OpenFlow13", "del-flows", "--strict", bridge, spec], timeout=10)
        if code != 0:
            raise ValueError("删除流表失败: %s" % (err or out)[:400])
        return {"ok": True, "bridge": bridge, "spec": spec}
    # 仅 priority（可带 table）：dump 后按 priority 精确删除
    pr = int(priority)
    code, out, err = run(["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", bridge], timeout=10)
    if code != 0:
        raise ValueError("读取流表失败: %s" % (err or out)[:400])
    specs = []
    for ln in out.splitlines():
        body = ln.split(" actions=")[0]
        m = re.search(r"priority=(\d+)", body)
        if not m or int(m.group(1)) != pr:
            continue
        tm = re.search(r"table=(\d+)", body)
        tb = int(tm.group(1)) if tm else 0
        if has_tb and tb != int(table):
            continue
        mm = re.sub(r"^.*?table=\d+,\s*", "", body)
        mm = re.sub(r"\s*cookie=0x[0-9a-fA-F]+,?", "", mm)
        mm = re.sub(r"\s*duration=[^,]+,\s*", "", mm)
        mm = re.sub(r"\s*n_packets=\d+,\s*", "", mm)
        mm = re.sub(r"\s*n_bytes=\d+,\s*", "", mm)
        mm = re.sub(r"\s*priority=\d+,?", "", mm).strip().strip(",")
        specs.append(("table=%d,priority=%d%s" % (tb, pr, ("," + mm) if mm else "")))
    if not specs:
        return {"ok": True, "bridge": bridge, "spec": "priority=%d" % pr, "deleted": 0}
    for sp in specs:
        code, out2, err2 = run(["ovs-ofctl", "-O", "OpenFlow13", "del-flows", "--strict", bridge, sp], timeout=10)
        if code != 0:
            raise ValueError("删除流表失败: %s" % (err2 or out2)[:400])
    return {"ok": True, "bridge": bridge, "spec": ";".join(specs), "deleted": len(specs)}


def _mc_connect(timeout=3):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(("127.0.0.1", 11211))
    return s


def _mc_read(s, stop):
    buf = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
        tail = buf[-12:]
        if any(t in tail for t in stop):
            break
    return buf.decode("utf-8", "replace")


def memcached_config():
    """Memcached 配置与内存分配（stats settings / stats slabs / stats items）"""
    s = _mc_connect()
    try:
        s.sendall(b"stats settings\r\n")
        settings_raw = _mc_read(s, (b"END\r\n",))
        s.sendall(b"stats slabs\r\n")
        slabs_raw = _mc_read(s, (b"END\r\n",))
        s.sendall(b"stats items\r\n")
        items_raw = _mc_read(s, (b"END\r\n",))
    finally:
        s.close()
    settings = {}
    for line in settings_raw.splitlines():
        p = line.split()
        if len(p) == 3 and p[0] == "STAT":
            settings[p[1]] = p[2]
    slabs = {}
    for line in slabs_raw.splitlines():
        p = line.split()
        if len(p) == 3 and p[0] == "STAT":
            m = re.match(r"^(\d+):(.+)$", p[1])
            if m:
                slabs.setdefault(int(m.group(1)), {})[m.group(2)] = p[2]
    slab_list = []
    for cid in sorted(slabs):
        d = slabs[cid]
        slab_list.append({"class": cid, "chunk_size": int(d.get("chunk_size", 0) or 0),
                          "chunks_per_page": int(d.get("chunks_per_page", 0) or 0),
                          "total_pages": int(d.get("total_pages", 0) or 0),
                          "total_chunks": int(d.get("total_chunks", 0) or 0),
                          "used_chunks": int(d.get("used_chunks", 0) or 0),
                          "free_chunks": int(d.get("free_chunks", 0) or 0),
                          "mem_requested": int(d.get("mem_requested", 0) or 0)})
    items = {}
    for line in items_raw.splitlines():
        p = line.split()
        if len(p) == 3 and p[0] == "STAT":
            m = re.match(r"^items:(\d+):(.+)$", p[1])
            if m:
                items.setdefault(int(m.group(1)), {})[m.group(2)] = p[2]
    class_items = [{"class": cid, "number": int(d.get("number", 0) or 0),
                    "age": int(d.get("age", 0) or 0),
                    "evicted": int(d.get("evicted", 0) or 0)} for cid, d in sorted(items.items())]
    keep = ["maxbytes", "maxconns", "tcpport", "udpport", "verbosity", "num_threads", "item_size_max",
            "evictions", "cas_enabled", "slab_reassign", "slab_automove", "maxconns_fast",
            "lru_crawler", "lru_maintainer_thread", "binding_protocol", "growth_factor",
            "chunk_size", "temp_lru", "idle_timeout"]
    return {"settings": {k: settings.get(k, "") for k in keep if k in settings},
            "slabs": slab_list, "items": class_items, "stats": memcached_stats()}


def memcached_get(key):
    key = (key or "").strip()
    if not key or " " in key or len(key.encode()) > 240:
        raise ValueError("key 不合法")
    s = _mc_connect()
    try:
        s.sendall(("get %s\r\n" % key).encode("utf-8"))
        # 先读一行 VALUE 头，再按字节数精确读取数据块（value 可含任意字节/CRLF）
        conn = s.makefile("rb")
        header = conn.readline()
        if not header.startswith(b"VALUE "):
            return {"key": key, "found": False, "size": 0, "exp": None, "cas": None,
                    "value": "", "encoding": "text", "format": "none"}
        parts = header.decode("utf-8", "replace").split()
        flags = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        size = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        cas = parts[4] if len(parts) > 4 else None
        data = conn.read(size)
        conn.read(2)  # 尾部 CRLF
        try:
            body = data.decode("utf-8")
        except UnicodeDecodeError:
            body = data[:4096].decode("utf-8", "replace") + ("…" if len(data) > 4096 else "")
    finally:
        s.close()
    fmt = "text"
    try:
        json.loads(body)
        fmt = "json"
    except Exception:
        pass
    return {"key": key, "found": True, "size": size, "flags": flags, "cas": cas,
            "value": body[:200000], "encoding": "text", "format": fmt}


def memcached_set(key, value, exptime=0):
    key = (key or "").strip()
    if not key or " " in key or len(key.encode()) > 240:
        raise ValueError("key 不合法")
    data = ("" if value is None else str(value)).encode("utf-8")
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("value 过大（最大 8MB）")
    try:
        ex = max(0, int(exptime or 0))
    except Exception:
        raise ValueError("exptime 需为整数")
    s = _mc_connect()
    try:
        s.sendall(("set %s 0 %d %d\r\n" % (key, ex, len(data))).encode("utf-8") + data + b"\r\n")
        resp = s.recv(128).decode("utf-8", "replace").strip()
    finally:
        s.close()
    if resp != "STORED":
        raise RuntimeError("写入失败: %s" % resp)
    return {"ok": True, "key": key, "size": len(data), "exptime": ex, "result": resp}


def memcached_delete(key):
    key = (key or "").strip()
    if not key or " " in key:
        raise ValueError("key 不合法")
    s = _mc_connect()
    try:
        s.sendall(("delete %s\r\n" % key).encode("utf-8"))
        resp = s.recv(128).decode("utf-8", "replace").strip()
    finally:
        s.close()
    if resp not in ("DELETED", "NOT_FOUND"):
        raise RuntimeError("删除失败: %s" % resp)
    return {"ok": resp == "DELETED", "key": key, "result": resp}


def memcached_keys(limit=200):
    """通过 lru_crawler metadump all 枚举缓存 key"""
    s = _mc_connect()
    try:
        s.sendall(b"lru_crawler metadump all\r\n")
        buf = b""
        while b"END\r\n" not in buf[-8:]:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    from urllib.parse import unquote
    keys = []
    for line in buf.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith("key="):
            item = {}
            for kv in line.split():
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    item[k] = v
            try:
                item["key"] = unquote(item.get("key", ""))
            except Exception:
                pass
            keys.append({"key": item.get("key", ""), "exp": int(item.get("exp", "-1") or -1),
                         "size": int(item.get("size", "0") or 0), "la": int(item.get("la", "0") or 0),
                         "cls": int(item.get("cls", "0") or 0)})
    keys.sort(key=lambda x: x["la"], reverse=True)
    try:
        n = max(1, min(int(limit), 1000))
    except Exception:
        n = 200
    return {"keys": keys[:n], "total": len(keys)}


# ---------------- RabbitMQ 队列内容查看（Agent 本机 15672 管理接口） ----------------
def _rmq_req(method, path, body=None, user="guest", password="guest", timeout=8):
    import base64
    import urllib.error
    import urllib.request
    url = "http://127.0.0.1:15672" + path
    tok = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Basic " + tok, "Accept": "*/*",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise ValueError("RabbitMQ API 返回 %s: %s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
    except Exception as e:
        raise RuntimeError("连接 RabbitMQ 管理接口失败: %s" % str(e)[:200])


def _rmq_qpath(vhost, name, suffix=""):
    from urllib.parse import quote
    return "/api/queues/%s/%s%s" % (quote(vhost or "/", safe=""), quote(name, safe=""), suffix)


def rabbitmq_peek(vhost, name, count=10, ackmode="ack_requeue_true", user="guest", password="guest"):
    """查看队列内消息：ack_requeue_true 只查看不消费（消息留在队列）；ack_requeue_false 取出并移除"""
    try:
        cnt = max(1, min(int(count or 1), 50))
    except Exception:
        cnt = 10
    if ackmode not in ("ack_requeue_true", "ack_requeue_false"):
        raise ValueError("ackmode 只能是 ack_requeue_true 或 ack_requeue_false")
    body = {"count": cnt, "ackmode": ackmode, "encoding": "auto", "truncate": 50000}
    text = _rmq_req("POST", _rmq_qpath(vhost, name, "/get"), body=body, user=user, password=password)
    msgs = json.loads(text) if text.strip() else []
    out = []
    for m in msgs:
        props = m.get("properties", {}) or {}
        payload = m.get("payload", "")
        fmt = "text"
        parsed = None
        try:
            parsed = json.loads(payload)
            fmt = "json"
        except Exception:
            pass
        out.append({"payload": payload, "payload_json": parsed, "format": fmt,
                    "payload_bytes": m.get("payload_bytes", 0), "payload_encoding": m.get("payload_encoding", ""),
                    "exchange": m.get("exchange", ""), "routing_key": m.get("routing_key", ""),
                    "redelivered": m.get("redelivered", False), "message_count": m.get("message_count", 0),
                    "properties": {"content_type": props.get("content_type", ""),
                                   "delivery_mode": props.get("delivery_mode"),
                                   "timestamp": props.get("timestamp"),
                                   "headers": props.get("headers", {}),
                                   "correlation_id": props.get("correlation_id", "")}})
    return {"vhost": vhost or "/", "name": name, "count": len(out), "messages": out, "ackmode": ackmode}


# ---------------- Prometheus 自定义告警规则同步 ----------------
PROM_RULES_DIR = "/etc/prometheus/rules"
PROM_RULES_TARGET = "/etc/prometheus/rules/cloudops-rules.yml"
PROM_RELOAD_URL = "http://127.0.0.1:9090/-/reload"


def _prom_reload():
    """热加载 Prometheus：优先 POST /-/reload（需 --web.enable-lifecycle），失败则发 SIGHUP 或 systemctl reload"""
    import urllib.request
    try:
        req = urllib.request.Request(PROM_RELOAD_URL, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=8) as r:
            if r.status == 200:
                return True, "http reload"
    except Exception as e:
        err = str(e)[:120]
    else:
        err = ""
    code, out, err2 = run(["systemctl", "reload", "prometheus"], timeout=15)
    if code == 0:
        return True, "systemctl reload"
    code, pid_s, _ = run(["bash", "-lc", "pgrep -x prometheus | head -1"], timeout=5)
    pid = pid_s.strip()
    if pid.isdigit():
        code, _, _ = run(["kill", "-HUP", pid], timeout=5)
        if code == 0:
            time.sleep(1.0)
            return True, "SIGHUP %s" % pid
    return False, (err2 or err or "reload failed")[:200]


def prom_rules_sync(rules=None, raw=None):
    """把平台的自定义告警规则写入主机 /etc/prometheus/rules/cloudops-rules.yml 并校验、热加载。
    body: {"raw": "<yaml 文本>"} 或 {"rules": [...]}"""
    if raw is None and rules is not None:
        lines = ["groups:", "- name: cloudops-custom", "  rules:"]
        if not rules:
            lines += ["  - alert: CloudOpsCustomRulePlaceholder", "    expr: vector(0) > 1", "    for: 5m",
                      "    labels:", "      severity: info", "      cloudops_placeholder: \"true\"",
                      "    annotations:", "      summary: \"CloudOps 自定义告警规则占位（无实际告警）\""]
        for r in rules:
            def q(s):
                return json.dumps(str(s).replace("\r", " ").replace("\n", " "), ensure_ascii=False)
            lines.append("  - alert: %s" % r["name"])
            lines.append("    expr: %s" % q(r["expr"]))
            lines.append("    for: %s" % r.get("duration", "5m"))
            lines.append("    labels:")
            lines.append("      severity: %s" % r.get("severity", "warning"))
            lines.append("      cloudops_custom: \"true\"")
            lines.append("    annotations:")
            lines.append("      summary: %s" % q(r.get("summary") or r["name"]))
            if r.get("description"):
                lines.append("      description: %s" % q(r["description"]))
        raw = "\n".join(lines) + "\n"
    raw = str(raw or "")
    if not raw.strip() or len(raw) > 256 * 1024:
        raise ValueError("规则内容为空或过大")
    os.makedirs(PROM_RULES_DIR, exist_ok=True)
    tmp = "/tmp/cloudops-rules.yml"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(raw)
    # promtool 校验（若存在）
    if os.path.exists("/usr/bin/promtool"):
        code, out, err = run(["/usr/bin/promtool", "check", "rules", tmp], timeout=20)
        if code != 0:
            raise ValueError("promtool 校验失败: %s" % (err or out)[:500])
    # 目标可能是软链或文件，直接覆盖写入
    with open(PROM_RULES_TARGET, "w", encoding="utf-8") as f:
        f.write(raw)
    try:
        os.chmod(PROM_RULES_TARGET, 0o644)
    except Exception:
        pass
    ok, detail = _prom_reload()
    if not ok:
        raise RuntimeError("规则已写入 %s，但 Prometheus 热加载失败: %s" % (PROM_RULES_TARGET, detail))
    return {"ok": True, "file": PROM_RULES_TARGET, "bytes": len(raw.encode("utf-8")), "reloaded": True, "reload": detail}


# ---------------- 服务重启 ----------------
def restart_service(name):
    if name not in RESTART_WHITELIST:
        raise ValueError("服务 %s 不在允许重启的白名单中" % name)
    t0 = time.time()
    code, out, err = run(["systemctl", "restart", name], timeout=60)
    time.sleep(1.5)
    st = service_state(name)
    return {"name": name, "restart_code": code, "active": st["state"], "since": st["since"],
            "duration": round(time.time() - t0, 2), "error": (err or "")[:300]}


# ---------------- HTTP 路由 ----------------
ROUTES = {
    "/health": lambda q: {"status": "ok", "time": time.strftime("%Y-%m-%d %H:%M:%S")},
    "/host/overview": lambda q: host_overview(),
    "/services": lambda q: services(),
    "/mariadb/status": lambda q: mariadb_status(),
    "/mariadb/databases": lambda q: mariadb_databases(),
    "/mariadb/tables": lambda q: mariadb_tables((q.get("db") or [""])[0]),
    "/mariadb/backups": lambda q: mariadb_backups(),
    "/memcached": lambda q: memcached_stats(),
    "/memcached/config": lambda q: memcached_config(),
    "/memcached/keys": lambda q: memcached_keys((q.get("limit") or ["200"])[0]),
    "/memcached/get": lambda q: memcached_get((q.get("key") or [""])[0]),
    "/ovs": lambda q: ovs_info(),
    "/ovs/flows": lambda q: ovs_flows((q.get("bridge") or [""])[0]),
    "/network/ifstats": lambda q: network_ifstats(),
    "/mariadb/query": lambda q: mariadb_query((q.get("db") or [""])[0], (q.get("sql") or [""])[0], (q.get("limit") or [None])[0]),
    "/mariadb/variables": lambda q: mariadb_variables(),
    "/mariadb/logs": lambda q: mariadb_logs((q.get("type") or ["error"])[0], (q.get("lines") or ["200"])[0]),
}

def _mariadb_export(body):
    """导出查询结果 CSV：{"db","sql","limit"} → {"csv","filename","rowcount","truncated"}"""
    import csv
    res = mariadb_query(body.get("db", ""), body.get("sql", ""), body.get("limit") or 5000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(res["columns"])
    for r in res["rows"]:
        w.writerow(r)
    return {"csv": buf.getvalue(), "filename": "query-%s.csv" % time.strftime("%Y%m%d-%H%M%S"),
            "rowcount": res["rowcount"], "truncated": res["truncated"]}


POST_ROUTES = {
    "/mariadb/query": lambda b: mariadb_query(b.get("db", ""), b.get("sql", ""), b.get("limit")),
    "/mariadb/backup": lambda b: mariadb_backup(b.get("db", "")),
    "/memcached/flush": lambda b: memcached_flush(),
    "/service/restart": lambda b: restart_service(b.get("name", "")),
    "/mariadb/set-variable": lambda b: mariadb_set_variable(b.get("name", ""), b.get("value", "")),
    "/mariadb/slowlog": lambda b: mariadb_slowlog_control(b.get("action", "")),
    "/mariadb/flush-logs": lambda b: mariadb_flush_logs(),
    "/mariadb/ensure-db": lambda b: mariadb_ensure_platform_db(b.get("db", ""), b.get("user", ""), b.get("password", "")),
    "/mariadb/export": lambda b: _mariadb_export(b),
    "/memcached/set": lambda b: memcached_set(b.get("key", ""), b.get("value", ""), b.get("exptime", 0)),
    "/memcached/delete": lambda b: memcached_delete(b.get("key", "")),
    "/ovs/add-flow": lambda b: ovs_add_flow(b.get("bridge", ""), b.get("match", ""), b.get("actions", ""),
                                            b.get("priority", 100), b.get("table", 0)),
    "/ovs/del-flows": lambda b: ovs_del_flows(b.get("bridge", ""), b.get("match", ""), b.get("priority"), b.get("table")),
    "/rabbitmq/peek": lambda b: rabbitmq_peek(b.get("vhost", "/"), b.get("name", ""), b.get("count", 10),
                                              b.get("ackmode", "ack_requeue_true"), b.get("user", "guest"), b.get("password", "guest")),
    "/prometheus/rules-sync": lambda b: prom_rules_sync(b.get("rules"), b.get("raw")),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "CloudOpsAgent/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth_ok(self):
        return self.headers.get("X-Agent-Token", "") == TOKEN

    def do_GET(self):
        if not self._auth_ok():
            return self._send(401, {"code": 1, "msg": "unauthorized"})
        u = urlparse(self.path)
        fn = ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"code": 1, "msg": "not found"})
        try:
            return self._send(200, {"code": 0, "data": fn(parse_qs(u.query))})
        except (ValueError, RuntimeError) as e:
            return self._send(400, {"code": 1, "msg": str(e)[:400]})
        except Exception as e:
            return self._send(500, {"code": 1, "msg": str(e)[:400]})

    def do_POST(self):
        if not self._auth_ok():
            return self._send(401, {"code": 1, "msg": "unauthorized"})
        u = urlparse(self.path)
        fn = POST_ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"code": 1, "msg": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            body = {}
        try:
            return self._send(200, {"code": 0, "data": fn(body)})
        except (ValueError, RuntimeError) as e:
            return self._send(400, {"code": 1, "msg": str(e)[:400]})
        except Exception as e:
            return self._send(500, {"code": 1, "msg": str(e)[:400]})


if __name__ == "__main__":
    os.makedirs(BACKUP_DIR, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("CloudOps Agent listening on 0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()
