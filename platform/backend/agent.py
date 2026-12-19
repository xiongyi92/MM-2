#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CloudOps 主机 Agent：采集/管理物理主机上的 MariaDB、RabbitMQ、Memcached、OVS 与系统服务
运行在 192.168.43.5，监听 0.0.0.0:9199，仅接受带 X-Agent-Token 的请求。
仅依赖 Python 标准库。
"""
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


# ---------------- Memcached ----------------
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
    "/ovs": lambda q: ovs_info(),
}

POST_ROUTES = {
    "/mariadb/backup": lambda b: mariadb_backup(b.get("db", "")),
    "/memcached/flush": lambda b: memcached_flush(),
    "/service/restart": lambda b: restart_service(b.get("name", "")),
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
        except Exception as e:
            return self._send(500, {"code": 1, "msg": str(e)[:400]})


if __name__ == "__main__":
    os.makedirs(BACKUP_DIR, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("CloudOps Agent listening on 0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()
