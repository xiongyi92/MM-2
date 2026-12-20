# -*- coding: utf-8 -*-
"""服务订阅：服务目录（数据库 / 消息队列 / 缓存 / Web / 微服务中间件）+ 实例订阅 + 项目绑定 + 连接测试。

服务类型目录内置在代码中（无需建表），实例与绑定存 store 表（随后端 sqlite/mariadb）。
连接测试仅用标准库（socket / http），不引入额外驱动。
"""
import json
import socket
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError

import store
from util import log, now_str

# ==================== 服务类型目录 ====================
# 每个参数：key, label, type(text|number|password|select), default, required, placeholder, options
CATALOG = [
    {
        "type": "mysql", "name": "MySQL / MariaDB", "category": "database", "icon": "⛁",
        "color": "#0e7490", "desc": "MySQL 5.7/8.0 与 MariaDB 10.x，关系型数据库",
        "default_port": 3306,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 3306, "required": True},
            {"key": "database", "label": "数据库名", "type": "text", "placeholder": "cloudops"},
            {"key": "username", "label": "用户名", "type": "text", "placeholder": "root"},
            {"key": "password", "label": "密码", "type": "password", "placeholder": "留空表示不修改"},
            {"key": "charset", "label": "字符集", "type": "select", "default": "utf8mb4", "options": ["utf8mb4", "utf8", "gbk"]},
        ],
    },
    {
        "type": "pgsql", "name": "PostgreSQL", "category": "database", "icon": "⛁",
        "color": "#1d4ed8", "desc": "PostgreSQL 12+，关系型数据库",
        "default_port": 5432,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 5432, "required": True},
            {"key": "database", "label": "数据库名", "type": "text", "placeholder": "postgres"},
            {"key": "username", "label": "用户名", "type": "text", "placeholder": "postgres"},
            {"key": "password", "label": "密码", "type": "password"},
            {"key": "sslmode", "label": "SSL 模式", "type": "select", "default": "disable", "options": ["disable", "require", "verify-ca"]},
        ],
    },
    {
        "type": "gaussdb", "name": "高斯数据库 (openGauss/GaussDB)", "category": "database", "icon": "⛁",
        "color": "#6d28d9", "desc": "华为 openGauss / GaussDB，兼容 PostgreSQL 内核",
        "default_port": 5432,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 5432, "required": True},
            {"key": "database", "label": "数据库名", "type": "text", "placeholder": "postgres"},
            {"key": "username", "label": "用户名", "type": "text", "placeholder": "gaussdb"},
            {"key": "password", "label": "密码", "type": "password"},
            {"key": "compat_mode", "label": "兼容模式", "type": "select", "default": "PG", "options": ["PG", "Oracle", "MySQL"]},
        ],
    },
    {
        "type": "redis", "name": "Redis", "category": "cache", "icon": "◆",
        "color": "#dc2626", "desc": "Redis 内存数据库，缓存 / 消息队列 / 键值存储",
        "default_port": 6379,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 6379, "required": True},
            {"key": "password", "label": "密码", "type": "password", "placeholder": "无密码可留空"},
            {"key": "db", "label": "数据库编号", "type": "number", "default": 0},
            {"key": "maxmemory", "label": "最大内存", "type": "text", "placeholder": "例如 512mb"},
        ],
    },
    {
        "type": "memcached", "name": "Memcached", "category": "cache", "icon": "▤",
        "color": "#0f766e", "desc": "Memcached 分布式内存缓存",
        "default_port": 11211,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 11211, "required": True},
            {"key": "max_memory_mb", "label": "最大内存 (MB)", "type": "number", "placeholder": "512"},
            {"key": "threads", "label": "线程数", "type": "number", "placeholder": "4"},
            {"key": "username", "label": "用户名（SASL）", "type": "text", "placeholder": "可选"},
            {"key": "password", "label": "密码（SASL）", "type": "password"},
        ],
    },
    {
        "type": "rabbitmq", "name": "RabbitMQ", "category": "mq", "icon": "⇄",
        "color": "#f59e0b", "desc": "AMQP 消息队列",
        "default_port": 5672,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "AMQP 端口", "type": "number", "default": 5672, "required": True},
            {"key": "vhost", "label": "Virtual Host", "type": "text", "default": "/"},
            {"key": "username", "label": "用户名", "type": "text", "default": "guest"},
            {"key": "password", "label": "密码", "type": "password", "default": "guest"},
            {"key": "mgmt_port", "label": "管理端口", "type": "number", "default": 15672},
        ],
    },
    {
        "type": "kafka", "name": "Kafka", "category": "mq", "icon": "⇄",
        "color": "#0f172a", "desc": "Apache Kafka 分布式消息流平台",
        "default_port": 9092,
        "params": [
            {"key": "bootstrap", "label": "Bootstrap 地址", "type": "text", "required": True, "placeholder": "192.168.43.5:9092"},
            {"key": "topic", "label": "默认 Topic", "type": "text", "placeholder": "cloudops"},
            {"key": "group_id", "label": "消费者组", "type": "text", "placeholder": "cloudops-group"},
            {"key": "security", "label": "安全协议", "type": "select", "default": "PLAINTEXT", "options": ["PLAINTEXT", "SASL_PLAINTEXT", "SSL"]},
        ],
    },
    {
        "type": "nginx", "name": "Nginx", "category": "web", "icon": "◈",
        "color": "#15803d", "desc": "Nginx 反向代理 / Web 服务器",
        "default_port": 80,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 80, "required": True},
            {"key": "health_path", "label": "健康检查路径", "type": "text", "default": "/"},
            {"key": "server_name", "label": "Server Name", "type": "text", "placeholder": "example.com"},
            {"key": "upstreams", "label": "上游地址（逗号分隔）", "type": "text", "placeholder": "10.0.0.1:8080,10.0.0.2:8080"},
        ],
    },
    {
        "type": "wapp", "name": "WAP/WAPP 网关", "category": "web", "icon": "◈",
        "color": "#0891b2", "desc": "WAP/WAPP 网关服务，通过 TCP 端口探测可用性",
        "default_port": 8080,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "网关端口", "type": "number", "default": 8080, "required": True},
            {"key": "gateway_id", "label": "网关标识", "type": "text", "placeholder": "wapp-gw-01"},
            {"key": "protocol", "label": "协议", "type": "select", "default": "TCP", "options": ["TCP", "WAP", "HTTP"]},
            {"key": "description", "label": "备注", "type": "text", "placeholder": "用途说明"},
        ],
    },
    {
        "type": "nacos", "name": "Nacos", "category": "microservice", "icon": "◎",
        "color": "#2563eb", "desc": "Nacos 注册中心 / 配置中心，支持服务发现与动态配置",
        "default_port": 8848,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 8848, "required": True},
            {"key": "context_path", "label": "上下文路径", "type": "text", "default": "/nacos"},
            {"key": "namespace", "label": "命名空间", "type": "text", "placeholder": "public"},
            {"key": "group", "label": "分组", "type": "text", "default": "DEFAULT_GROUP"},
            {"key": "username", "label": "用户名", "type": "text", "placeholder": "nacos"},
            {"key": "password", "label": "密码", "type": "password"},
        ],
    },
    {
        "type": "zookeeper", "name": "ZooKeeper (ZK)", "category": "microservice", "icon": "◇",
        "color": "#d97706", "desc": "ZooKeeper 分布式协调服务，服务注册 / 分布式锁 / 配置管理",
        "default_port": 2181,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 2181, "required": True},
            {"key": "chroot", "label": "根路径（Chroot）", "type": "text", "placeholder": "/cloudops"},
            {"key": "session_timeout", "label": "会话超时（毫秒）", "type": "number", "default": 30000},
            {"key": "auth_scheme", "label": "权限模式", "type": "select", "default": "digest", "options": ["digest", "world"]},
            {"key": "username", "label": "用户名", "type": "text"},
            {"key": "password", "label": "密码", "type": "password"},
        ],
    },
    {
        "type": "seata", "name": "Seata", "category": "microservice", "icon": "⇄",
        "color": "#dc2626", "desc": "Seata 分布式事务协调器（TC），提供 AT / TCC / Saga / XA 事务模式",
        "default_port": 8091,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "TC 端口", "type": "number", "default": 8091, "required": True},
            {"key": "console_port", "label": "控制台端口", "type": "number", "default": 7091},
            {"key": "tx_group", "label": "事务分组", "type": "text", "default": "default_tx_group"},
            {"key": "store_mode", "label": "事务存储模式", "type": "select", "default": "db", "options": ["db", "file", "redis"]},
            {"key": "namespace", "label": "命名空间", "type": "text", "default": "public"},
            {"key": "username", "label": "用户名", "type": "text", "placeholder": "seata"},
            {"key": "password", "label": "密码", "type": "password"},
        ],
    },
    {
        "type": "springcloud", "name": "Spring Cloud 微服务", "category": "microservice", "icon": "☁",
        "color": "#16a34a", "desc": "Spring Cloud 微服务应用与网关，集成 Nacos / Seata / ZooKeeper 全家桶",
        "default_port": 8080,
        "params": [
            {"key": "host", "label": "主机地址", "type": "text", "required": True, "placeholder": "192.168.43.5"},
            {"key": "port", "label": "端口", "type": "number", "default": 8080, "required": True},
            {"key": "context_path", "label": "上下文路径", "type": "text", "placeholder": "/api"},
            {"key": "health_path", "label": "健康检查路径", "type": "text", "default": "/actuator/health"},
            {"key": "service_name", "label": "服务名称", "type": "text", "placeholder": "cloudops-gateway"},
            {"key": "profile", "label": "环境", "type": "select", "default": "prod", "options": ["dev", "test", "prod"]},
            {"key": "registry", "label": "注册中心", "type": "select", "default": "nacos", "options": ["nacos", "zookeeper", "eureka", "consul"]},
            {"key": "config_center", "label": "配置中心", "type": "select", "default": "nacos", "options": ["nacos", "zookeeper", "apollo", "none"]},
        ],
    },
]

CATALOG_BY_TYPE = {c["type"]: c for c in CATALOG}
CATEGORIES = [
    {"key": "database", "name": "数据库"},
    {"key": "mq", "name": "消息队列"},
    {"key": "cache", "name": "缓存"},
    {"key": "microservice", "name": "微服务全家桶"},
    {"key": "web", "name": "Web / 代理"},
]


def catalog():
    """返回服务类型目录（含参数 schema），密码不返回默认值"""
    return {"types": CATALOG, "categories": CATEGORIES}


def _parse_params(row):
    d = dict(row)
    try:
        d["params"] = json.loads(d.get("params") or "{}")
    except Exception:
        d["params"] = {}
    d["type_name"] = (CATALOG_BY_TYPE.get(d.get("type")) or {}).get("name", d.get("type"))
    d["bindings"] = []
    return d


# ==================== 实例 CRUD ====================
def list_instances(project=None, type=None):
    sql = "SELECT * FROM service_instances WHERE 1=1"
    args = []
    if project:
        sql += " AND project=?"; args.append(project)
    if type:
        sql += " AND type=?"; args.append(type)
    sql += " ORDER BY id DESC"
    rows = [ _parse_params(r) for r in store.query(sql, tuple(args)) ]
    # 绑定关系
    binds = store.query("SELECT * FROM service_bindings ORDER BY id")
    by_sid = {}
    for b in binds:
        by_sid.setdefault(b["service_id"], []).append(dict(b))
    for r in rows:
        r["bindings"] = by_sid.get(r["id"], [])
    return rows


def get_instance(iid):
    row = store.query_one("SELECT * FROM service_instances WHERE id=?", (iid,))
    if not row:
        return None
    d = _parse_params(row)
    d["bindings"] = [dict(b) for b in store.query("SELECT * FROM service_bindings WHERE service_id=? ORDER BY id", (iid,))]
    return d


def create_instance(data, user="admin"):
    name = str(data.get("name", "")).strip()
    typ = str(data.get("type", "")).strip()
    if not name:
        raise ValueError("服务名称不能为空")
    if typ not in CATALOG_BY_TYPE:
        raise ValueError("不支持的服务类型: %s" % typ)
    params = data.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params 必须是对象")
    # 必填参数校验
    for p in CATALOG_BY_TYPE[typ]["params"]:
        if p.get("required") and not str(params.get(p["key"], "")).strip():
            raise ValueError("缺少必填参数：%s" % p["label"])
    project = str(data.get("project", "")).strip()
    status = str(data.get("status", "active") or "active")
    if status not in ("active", "disabled"):
        status = "active"
    desc = str(data.get("description", ""))[:500]
    now = now_str()
    iid = store.execute(
        "INSERT INTO service_instances(name,type,project,status,description,params,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (name, typ, project, status, desc, json.dumps(params, ensure_ascii=False), now, now))
    # 初始绑定（若有项目，去重）
    projects = data.get("projects") or ([project] if project else [])
    seen = set()
    for pr in projects:
        pr = str(pr).strip()
        if pr and pr not in seen:
            seen.add(pr)
            store.execute("INSERT INTO service_bindings(service_id,project,alias,created_at) VALUES(?,?,?,?)",
                          (iid, pr, "", now))
    store.audit(user, "订阅服务", name, "type=%s project=%s" % (typ, project))
    return get_instance(iid)


def update_instance(iid, data, user="admin"):
    old = get_instance(iid)
    if not old:
        raise ValueError("服务实例不存在")
    name = str(data.get("name", old["name"])).strip()
    if not name:
        raise ValueError("服务名称不能为空")
    project = str(data.get("project", old.get("project", ""))).strip()
    status = str(data.get("status", old.get("status", "active")) or "active")
    status = status if status in ("active", "disabled") else "active"
    desc = str(data.get("description", old.get("description", "")))[:500]
    params = data.get("params")
    if params is None:
        params = old.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("params 必须是对象")
    # 密码留空 = 保留原值；必填参数校验
    for p in CATALOG_BY_TYPE.get(old["type"], {}).get("params", []):
        if p.get("type") == "password" and not str(params.get(p["key"], "")).strip():
            params[p["key"]] = old["params"].get(p["key"], "")
        if p.get("required") and not str(params.get(p["key"], "")).strip():
            raise ValueError("缺少必填参数：%s" % p["label"])
    store.execute("UPDATE service_instances SET name=?,project=?,status=?,description=?,params=?,updated_at=? WHERE id=?",
                  (name, project, status, desc, json.dumps(params, ensure_ascii=False), now_str(), iid))
    store.audit(user, "修改服务订阅", name, "type=%s" % old["type"])
    return get_instance(iid)


def delete_instance(iid, user="admin"):
    old = get_instance(iid)
    if not old:
        raise ValueError("服务实例不存在")
    store.execute("DELETE FROM service_bindings WHERE service_id=?", (iid,))
    store.execute("DELETE FROM service_instances WHERE id=?", (iid,))
    store.audit(user, "删除服务订阅", old["name"], "type=%s" % old["type"])
    return True


def bind_project(iid, project, alias="", user="admin"):
    inst = get_instance(iid)
    if not inst:
        raise ValueError("服务实例不存在")
    project = str(project).strip()
    if not project:
        raise ValueError("项目名不能为空")
    exists = store.query_one("SELECT id FROM service_bindings WHERE service_id=? AND project=?", (iid, project))
    if exists:
        raise ValueError("该项目已绑定此服务")
    store.execute("INSERT INTO service_bindings(service_id,project,alias,created_at) VALUES(?,?,?,?)",
                  (iid, project, str(alias)[:128], now_str()))
    store.audit(user, "服务绑定项目", inst["name"], "project=%s" % project)
    return get_instance(iid)


def unbind_project(iid, project, user="admin"):
    inst = get_instance(iid)
    if not inst:
        raise ValueError("服务实例不存在")
    store.execute("DELETE FROM service_bindings WHERE service_id=? AND project=?", (iid, project))
    store.audit(user, "服务解绑项目", inst["name"], "project=%s" % project)
    return get_instance(iid)


def projects_for(iid):
    return [dict(b) for b in store.query("SELECT * FROM service_bindings WHERE service_id=? ORDER BY id", (iid,))]


# ==================== 连接测试 ====================
def _tcp(host, port, timeout=3):
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
        s.close()
        return True, "TCP %s:%s 可达" % (host, port)
    except Exception as e:
        return False, "TCP 连接失败：%s" % str(e)[:120]


def _http(url, timeout=5):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CloudOps/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, "HTTP %s - %s" % (r.status, str(r.read(120).decode("utf-8", "replace"))[:80])
    except HTTPError as e:
        if e.code in (401, 403):
            return True, "HTTP %s，端口可达（需要认证）" % e.code
        return False, "HTTP %s" % e.code
    except URLError as e:
        return False, "HTTP 请求失败：%s" % str(e.reason)[:120]
    except Exception as e:
        return False, "HTTP 请求失败：%s" % str(e)[:120]


def _http_or_tcp(host, port, urls, timeout=5):
    last = ""
    for url in urls:
        req = urllib.request.Request(url, headers={"User-Agent": "CloudOps/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = str(r.read(160).decode("utf-8", "replace")).strip()
                return True, "HTTP %s - %s" % (r.status, body[:80] or "OK")
        except HTTPError as e:
            if e.code in (401, 403):
                return True, "HTTP %s，端口可达（需要认证）" % e.code
            last = "HTTP %s" % e.code
        except URLError as e:
            last = "HTTP 请求失败：%s" % str(e.reason)[:120]
        except Exception as e:
            last = "HTTP 请求失败：%s" % str(e)[:120]
    ok, detail = _tcp(host, port, timeout=timeout)
    if ok:
        return True, detail + ("（健康检查未返回 200：%s）" % last if last else "")
    return False, "%s；%s" % (last, detail) if last else detail


def _zk_probe(host, port, timeout=3):
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
        resp = b""
        try:
            s.settimeout(timeout)
            s.sendall(b"ruok")
            resp = s.recv(16).strip()
        except Exception:
            pass
        finally:
            s.close()
        if resp == b"imok":
            return True, "ZooKeeper %s:%s 响应 imok" % (host, port)
        return True, "TCP %s:%s 可达（ruok 未启用）" % (host, port)
    except Exception as e:
        return False, "ZooKeeper 连接失败：%s" % str(e)[:120]


def _probe_instance(inst, timeout=3):
    p = inst.get("params", {})
    typ = inst["type"]
    try:
        if typ in ("mysql", "pgsql", "gaussdb", "redis", "memcached", "rabbitmq", "wapp", "seata"):
            return _tcp(str(p.get("host", "")), p.get("port") or CATALOG_BY_TYPE[typ]["default_port"], timeout=timeout)
        if typ == "kafka":
            bc = str(p.get("bootstrap", "")).split(",")[0].strip()
            if ":" in bc:
                h, po = bc.rsplit(":", 1)
            else:
                h, po = bc, 9092
            return _tcp(h, po, timeout=timeout)
        if typ == "zookeeper":
            return _zk_probe(str(p.get("host", "")), p.get("port") or 2181, timeout=timeout)
        if typ == "nacos":
            host = str(p.get("host", "")); port = p.get("port", 8848) or 8848
            ctx = str(p.get("context_path") or "/nacos").strip()
            if not ctx.startswith("/"):
                ctx = "/" + ctx
            ctx = ctx.rstrip("/")
            urls = ["http://%s:%s%s/actuator/health" % (host, port, ctx),
                    "http://%s:%s%s/" % (host, port, ctx)]
            return _http_or_tcp(host, port, urls, timeout=timeout)
        if typ == "springcloud":
            host = str(p.get("host", "")); port = p.get("port", 8080) or 8080
            ctx = str(p.get("context_path") or "").strip().strip("/")
            hp = str(p.get("health_path") or "/actuator/health").strip()
            if not hp.startswith("/"):
                hp = "/" + hp
            path = ("/" + ctx if ctx else "") + hp
            return _http_or_tcp(host, port, ["http://%s:%s%s" % (host, port, path)], timeout=timeout)
        if typ == "nginx":
            host = str(p.get("host", "")); port = p.get("port", 80) or 80
            path = str(p.get("health_path", "/") or "/")
            if not path.startswith("/"):
                path = "/" + path
            return _http("http://%s:%s%s" % (host, port, path), timeout=timeout)
    except Exception as e:
        return False, str(e)[:200]
    return False, "未实现该类型的连接测试"


def test_instance(iid, user="admin"):
    inst = get_instance(iid)
    if not inst:
        raise ValueError("服务实例不存在")
    ok, detail = _probe_instance(inst, timeout=5)
    store.audit(user, "测试服务连接", inst["name"], "result=%s detail=%s" % (ok, detail[:120]))
    return {"ok": ok, "detail": detail, "type": inst["type"], "name": inst["name"]}


def _svc_endpoint(inst):
    p = inst.get("params") or {}
    t = inst.get("type")
    if t == "kafka":
        return str(p.get("bootstrap") or "")
    host = str(p.get("host") or "")
    if not host:
        return ""
    port = p.get("port") or (CATALOG_BY_TYPE.get(t) or {}).get("default_port") or ""
    return "%s:%s" % (host, port) if port else host


def monitor_all(timeout=3, include_disabled=True):
    """并发探测服务订阅实例的连通性，用于外部接入服务监控。"""
    raw_rows = [_parse_params(r) for r in store.query("SELECT * FROM service_instances ORDER BY id")]
    bind_map = {}
    for b in store.query("SELECT service_id, COUNT(*) AS c FROM service_bindings GROUP BY service_id"):
        bind_map[b["service_id"]] = b["c"]
    cat_names = {c["key"]: c["name"] for c in CATEGORIES}

    def build(inst, online, latency_ms, detail, error="", state=""):
        meta = CATALOG_BY_TYPE.get(inst["type"]) or {}
        p = inst.get("params") or {}
        return {
            "id": inst["id"], "name": inst["name"], "type": inst["type"],
            "type_name": meta.get("name", inst["type"]),
            "category": meta.get("category", ""),
            "category_name": cat_names.get(meta.get("category", ""), meta.get("category", "")),
            "icon": meta.get("icon", "◆"), "color": meta.get("color", "#60a5fa"),
            "project": inst.get("project") or "", "description": inst.get("description") or "",
            "endpoint": _svc_endpoint(inst),
            "host": str(p.get("bootstrap") or p.get("host") or ""),
            "port": p.get("port") or meta.get("default_port") or "",
            "enabled": inst.get("status") == "active",
            "state": state or ("online" if online else "offline"),
            "online": bool(online), "latency_ms": int(latency_ms),
            "detail": (detail or "")[:240], "error": (error or "")[:240],
            "bindings": bind_map.get(inst["id"], 0),
            "checked_at": now_str(),
        }

    def probe(inst):
        if inst.get("status") != "active":
            return build(inst, False, 0, "已停用", "", state="disabled")
        t0 = time.time()
        ok, detail = _probe_instance(inst, timeout=timeout)
        latency = int((time.time() - t0) * 1000)
        return build(inst, ok, latency, detail, "" if ok else detail, state="online" if ok else "offline")

    active_rows = [r for r in raw_rows if r.get("status") == "active"]
    inactive_rows = [r for r in raw_rows if r.get("status") != "active"]
    result_map = {}
    if active_rows:
        with ThreadPoolExecutor(max_workers=min(8, len(active_rows))) as ex:
            for item in ex.map(probe, active_rows):
                result_map[item["id"]] = item
    for inst in inactive_rows:
        item = probe(inst)
        result_map[item["id"]] = item
    rows = [result_map[r["id"]] for r in raw_rows]
    if not include_disabled:
        rows = [r for r in rows if r["enabled"]]
    return rows


def summarize_monitor(rows):
    rows = rows or []
    enabled = [r for r in rows if r.get("enabled")]
    online = [r for r in rows if r.get("enabled") and r.get("online")]
    lat = [r.get("latency_ms") or 0 for r in online]
    by_cat = {}
    for r in rows:
        k = r.get("category") or "other"
        d = by_cat.setdefault(k, {"name": r.get("category_name") or k, "total": 0, "online": 0})
        d["total"] += 1
        if r.get("enabled") and r.get("online"):
            d["online"] += 1
    return {
        "total": len(rows),
        "enabled": len(enabled),
        "disabled": len(rows) - len(enabled),
        "online": len(online),
        "offline": len(enabled) - len(online),
        "latency_avg": int(sum(lat) / len(lat)) if lat else 0,
        "by_category": by_cat,
    }


def monitor_payload(timeout=3):
    rows = monitor_all(timeout=timeout)
    return {"rows": rows, "summary": summarize_monitor(rows), "generated_at": now_str()}


def unset_params(iid, keys, user="admin"):
    """动态移除实例参数中的指定键（密码等动态配置项）"""
    old = get_instance(iid)
    if not old:
        raise ValueError("服务实例不存在")
    params = dict(old.get("params") or {})
    removed = []
    for k in keys or []:
        k = str(k)
        if k in params and k not in ("host", "port"):
            params.pop(k)
            removed.append(k)
    store.execute("UPDATE service_instances SET params=?,updated_at=? WHERE id=?",
                  (json.dumps(params, ensure_ascii=False), now_str(), iid))
    store.audit(user, "动态调整服务参数", old["name"], "移除 %s" % ",".join(removed))
    return get_instance(iid)


def batch_action(ids, action, user="admin"):
    """批量启用 / 停用 / 删除服务实例"""
    if action not in ("enable", "disable", "delete"):
        raise ValueError("批量操作仅支持 enable / disable / delete")
    clean = []
    for i in ids or []:
        try:
            n = int(i)
        except Exception:
            continue
        if n not in clean:
            clean.append(n)
    if not clean:
        raise ValueError("请选择至少一个服务实例")
    done, skipped = [], []
    for iid in clean:
        inst = get_instance(iid)
        if not inst:
            skipped.append({"id": iid, "reason": "实例不存在"})
            continue
        if action == "delete":
            delete_instance(iid, user)
        else:
            update_instance(iid, {"status": "active" if action == "enable" else "disabled"}, user)
        done.append(iid)
    if done:
        store.audit(user, "批量%s服务实例" % {"enable": "启用", "disable": "停用", "delete": "删除"}[action],
                    "service", "ids=%s" % ",".join(str(x) for x in done))
    return {"action": action, "done": done, "skipped": skipped, "count": len(done)}


def stats():
    rows = store.query("SELECT type, status, COUNT(*) AS c FROM service_instances GROUP BY type, status")
    out = {"total": 0, "by_type": {}, "active": 0}
    for r in rows:
        out["total"] += r["c"]
        out["by_type"].setdefault(r["type"], 0)
        out["by_type"][r["type"]] += r["c"]
        if r["status"] == "active":
            out["active"] += r["c"]
    out["bindings"] = len(store.query("SELECT id FROM service_bindings"))
    return out
