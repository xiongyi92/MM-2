# -*- coding: utf-8 -*-
"""服务与中间件自动发现 / 批量导入。

数据来源：
- 主机 Agent `/services`（systemd 服务状态）、`/mariadb/status`、`/memcached`
- 主机 TCP 端口探测（依据产品目录默认端口，短超时并发）
- Kubernetes Service 名称 / 端口匹配（中间件部署在集群内时）
已有实例按「类型 + 主机:端口 / bootstrap」归一化去重，发现结果标记 imported。
"""
import csv
import io
import json
import re
import socket
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import agent_client
import services
import settings
import store
from k8s_client import get_k8s
from util import log, now_str

CATALOG_BY_TYPE = services.CATALOG_BY_TYPE

TYPE_ALIASES = {
    "mariadb": "mysql", "mysql/mariadb": "mysql", "postgres": "pgsql", "postgresql": "pgsql",
    "opengauss": "gaussdb", "memcache": "memcached", "zk": "zookeeper", "rabbit": "rabbitmq",
    "rabbit-mq": "rabbitmq", "spring": "springcloud", "spring-cloud": "springcloud",
}

SYSTEMD_MAP = {
    "mariadb": "mysql", "mysqld": "mysql",
    "rabbitmq-server": "rabbitmq", "rabbitmq": "rabbitmq",
    "memcached": "memcached",
    "redis": "redis", "redis-server": "redis",
    "nginx": "nginx", "openresty": "nginx",
    "kafka": "kafka", "zookeeper": "zookeeper",
    "nacos": "nacos", "seata-server": "seata", "seata": "seata",
}

SYSTEMD_PORTS = {
    "mysql": 3306, "rabbitmq": 5672, "memcached": 11211, "redis": 6379,
    "nginx": 80, "kafka": 9092, "zookeeper": 2181, "nacos": 8848, "seata": 8091,
}

# 端口探测顺序；5432 同时匹配 pgsql/gaussdb 时取 pgsql，8080 语义不明确不探测
PORT_PROBES = [
    (3306, "mysql"), (5432, "pgsql"), (6379, "redis"), (5672, "rabbitmq"),
    (11211, "memcached"), (9092, "kafka"), (8848, "nacos"), (2181, "zookeeper"),
    (8091, "seata"), (80, "nginx"),
]

K8S_PATTERNS = [
    ("zookeeper", ("zookeeper",)),
    ("seata", ("seata",)),
    ("nacos", ("nacos",)),
    ("rabbitmq", ("rabbitmq",)),
    ("kafka", ("kafka",)),
    ("memcached", ("memcached",)),
    ("redis", ("redis",)),
    ("mariadb", ("mariadb", "mysql")),
    ("gaussdb", ("gaussdb", "opengauss")),
    ("pgsql", ("postgres", "pgsql")),
    ("nginx", ("nginx", "openresty")),
]

CSV_HEADER_ALIASES = {
    "名称": "name", "服务名称": "name", "类型": "type", "服务类型": "type",
    "主机": "host", "主机地址": "host", "地址": "host", "端口": "port",
    "项目": "project", "归属项目": "project", "说明": "description", "描述": "description",
    "用户名": "username", "密码": "password", "数据库": "database", "数据库名": "database",
    "bootstrap": "bootstrap",
}

META_KEYS = {
    "name", "type", "service_type", "typ", "project", "projects", "status", "description",
    "params", "id", "key", "sources", "source", "evidence", "active", "imported",
    "instance_id", "instance_name", "category", "icon", "color", "type_name",
}


def _agent_host():
    try:
        u = settings.get("agent_url", fresh=True) or ""
        host = urllib.parse.urlparse(u if "://" in u else "http://" + u).hostname
        return host or "127.0.0.1"
    except Exception:
        return "127.0.0.1"


def _default_params(typ):
    cat = CATALOG_BY_TYPE.get(typ) or {}
    out = {}
    for p in cat.get("params", []):
        if p.get("default") is not None:
            out[p["key"]] = p["default"]
    return out


def _candidate_key(typ, params):
    p = params or {}
    if typ == "kafka":
        target = str(p.get("bootstrap") or "%s:%s" % (p.get("host", ""), p.get("port") or 9092)).strip().lower()
    else:
        host = str(p.get("host", "")).strip().lower()
        port = str(p.get("port") or (CATALOG_BY_TYPE.get(typ) or {}).get("default_port", "")).strip()
        target = "%s:%s" % (host, port)
    return "%s|%s" % (typ, target)


def _existing_map():
    out = {}
    try:
        for inst in services.list_instances():
            key = _candidate_key(inst.get("type"), inst.get("params"))
            out.setdefault(key, inst)
    except Exception as e:
        log("discovery existing map: %s" % e)
    return out


def _tcp_probe(host, port, timeout=0.55):
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def _match_k8s_type(text):
    low = (text or "").lower()
    for typ, keys in K8S_PATTERNS:
        if any(k in low for k in keys):
            return typ
    return None


# ==================== 自动发现 ====================
def discover():
    host = _agent_host()
    existing = _existing_map()
    seen = {}
    items = []
    errors = []
    sources = {}

    def add(typ, params, source, evidence, name="", active=None):
        if typ not in CATALOG_BY_TYPE:
            return None
        cat = CATALOG_BY_TYPE[typ]
        p = _default_params(typ)
        for k, v in (params or {}).items():
            if v is not None and str(v) != "":
                p[k] = v
        if typ != "kafka":
            p.setdefault("host", host)
            if not p.get("port"):
                p["port"] = cat.get("default_port", "")
        elif not p.get("bootstrap") and p.get("host"):
            p["bootstrap"] = "%s:%s" % (p["host"], p.get("port") or 9092)
        key = _candidate_key(typ, p)
        if key in seen:
            it = seen[key]
            if source not in it["sources"]:
                it["sources"].append(source)
            if evidence not in it["evidence"]:
                it["evidence"].append(evidence)
            if active:
                it["active"] = True
            return it
        ex = existing.get(key)
        clean_params = {}
        for k, v in p.items():
            if v is not None:
                clean_params[k] = v
        it = {
            "key": key,
            "name": name or ("%s-%s" % (typ, host)),
            "type": typ, "type_name": cat["name"], "category": cat["category"],
            "icon": cat.get("icon", "▦"), "color": cat.get("color", "#64748b"),
            "host": clean_params.get("host") or str(clean_params.get("bootstrap", "")).split(":")[0],
            "port": clean_params.get("port") or cat.get("default_port", ""),
            "params": clean_params,
            "source": source, "sources": [source], "evidence": [evidence],
            "active": True if active is None else bool(active),
            "imported": bool(ex),
            "instance_id": ex["id"] if ex else None,
            "instance_name": ex["name"] if ex else "",
            "description": "%s（自动发现）" % cat["name"],
        }
        seen[key] = it
        items.append(it)
        return it

    # 1) 主机 Agent: systemd 服务
    try:
        raw = agent_client.get("/services", timeout=18)["data"]
        raw = raw if isinstance(raw, list) else []
        sources["agent"] = {"ok": True, "count": len(raw)}
        for s in raw:
            typ = SYSTEMD_MAP.get(str(s.get("name", "")))
            if not typ:
                continue
            port = SYSTEMD_PORTS.get(typ, CATALOG_BY_TYPE[typ].get("default_port"))
            add(typ, {"host": host, "port": port}, "主机服务",
                "systemd %s (%s)" % (s.get("name", ""), s.get("active") or s.get("state") or "unknown"),
                name="%s-%s" % (s.get("name", typ), host), active=(s.get("state") == "active"))
    except Exception as e:
        sources["agent"] = {"ok": False, "error": str(e)[:160]}
        errors.append("主机 Agent 服务发现失败：%s" % str(e)[:160])

    # 2) 主机 Agent: MariaDB / Memcached 运行时状态
    try:
        md = agent_client.get("/mariadb/status", timeout=10)["data"]
        add("mysql", {"host": host, "port": md.get("port") or 3306}, "主机服务",
            "MariaDB %s (%s)" % (md.get("version", ""), md.get("active", "")),
            name="mariadb-%s" % host, active=(md.get("active") == "active"))
    except Exception as e:
        log("discovery mariadb: %s" % e)
    try:
        mc = agent_client.get("/memcached", timeout=8)["data"]
        add("memcached", {"host": host, "port": 11211}, "主机服务",
            "Memcached %s (%s)" % (mc.get("version", ""), mc.get("active", "")),
            name="memcached-%s" % host, active=(mc.get("active") == "active"))
    except Exception as e:
        log("discovery memcached: %s" % e)

    # 3) 主机端口探测（短超时并发）
    probed = []
    if host:
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(_tcp_probe, host, port): (port, typ) for port, typ in PORT_PROBES}
            for fut, (port, typ) in futs.items():
                try:
                    ok = fut.result()
                except Exception:
                    ok = False
                if ok:
                    probed.append((port, typ))
        sources["port_scan"] = {"ok": True, "host": host, "open": [p for p, _ in probed]}
        for port, typ in probed:
            params = {"host": host, "port": port}
            if typ == "rabbitmq":
                params["mgmt_port"] = 15672
            add(typ, params, "端口探测", "TCP %s:%s 开放" % (host, port))
    else:
        sources["port_scan"] = {"ok": False, "error": "未配置 Agent 主机地址"}

    # 4) Kubernetes Service 发现
    try:
        k8s = get_k8s()
        svcs = k8s.services()
        sources["k8s"] = {"ok": True, "count": len(svcs)}
        for s in svcs:
            name = str(s.get("name", ""))
            nspace = str(s.get("namespace", ""))
            blob = "%s %s" % (name, " ".join(str(p.get("name", "")) for p in s.get("ports", [])))
            typ = _match_k8s_type(blob)
            if not typ:
                continue
            cat = CATALOG_BY_TYPE[typ]
            ports = [p for p in (s.get("ports") or []) if str(p.get("protocol", "TCP")).upper() == "TCP" and p.get("port")]
            port = next((p["port"] for p in ports if p["port"] == cat.get("default_port")), None)
            if port is None and ports:
                port = ports[0]["port"]
            port = port or cat.get("default_port", "")
            host_ip = str(s.get("clusterIP") or "").strip()
            if not host_ip or host_ip == "None":
                host_ip = "%s.%s.svc.cluster.local" % (name, nspace)
            params = {"host": host_ip, "port": port}
            if typ == "rabbitmq":
                mgmt = next((p["port"] for p in ports if p["port"] in (15672, 15692)), None)
                params["mgmt_port"] = mgmt or 15672
            if typ == "kafka":
                params = {"bootstrap": "%s:%s" % (host_ip, port), "host": host_ip, "port": port}
            add(typ, params, "K8s 服务", "Service %s/%s" % (nspace, name),
                name="%s-%s" % (name, nspace))
    except Exception as e:
        sources["k8s"] = {"ok": False, "error": str(e)[:160]}
        errors.append("Kubernetes 服务发现失败：%s" % str(e)[:160])

    cat_order = {c["key"]: i for i, c in enumerate(services.CATEGORIES)}
    items.sort(key=lambda x: (cat_order.get(x["category"], 9), x["type"], x["name"]))
    return {
        "generated_at": now_str(), "host": host, "sources": sources,
        "errors": errors, "total": len(items),
        "imported": sum(1 for x in items if x["imported"]),
        "pending": sum(1 for x in items if not x["imported"]),
        "items": items,
    }


# ==================== 批量导入解析 ====================
def normalize_import_item(raw):
    if not isinstance(raw, dict):
        raise ValueError("每条导入项必须是对象")
    typ = str(raw.get("type") or raw.get("service_type") or raw.get("typ") or "").strip().lower()
    typ = TYPE_ALIASES.get(typ, typ)
    if not typ:
        raise ValueError("缺少服务类型 type")
    if typ not in CATALOG_BY_TYPE:
        raise ValueError("不支持的服务类型: %s" % typ)
    cat = CATALOG_BY_TYPE[typ]
    params = raw.get("params")
    if params is not None and not isinstance(params, dict):
        raise ValueError("params 必须是对象")
    params = dict(params or {})
    for k, v in raw.items():
        if k in META_KEYS or v is None or isinstance(v, (dict, list)):
            continue
        if k not in params:
            params[k] = v
    for p in cat.get("params", []):
        key = p["key"]
        if (key not in params or params.get(key) in (None, "")) and p.get("default") is not None:
            params[key] = p["default"]
    if typ == "kafka":
        if not str(params.get("bootstrap", "")).strip():
            if str(params.get("host", "")).strip():
                params["bootstrap"] = "%s:%s" % (params["host"], params.get("port") or 9092)
            else:
                raise ValueError("缺少必填参数：Bootstrap 地址")
        if not str(params.get("host", "")).strip():
            params["host"] = str(params["bootstrap"]).split(",")[0].strip().rsplit(":", 1)[0]
    else:
        if not str(params.get("host", "")).strip():
            raise ValueError("缺少必填参数：主机地址")
        if not str(params.get("port", "")).strip():
            params["port"] = cat.get("default_port", "")
    clean = {}
    for k, v in params.items():
        if v is not None:
            clean[str(k)] = v
    if typ == "kafka" and not str(clean.get("port", "")).strip():
        bc = str(clean.get("bootstrap", "")).split(",")[0].strip()
        clean["port"] = bc.rsplit(":", 1)[1] if ":" in bc else 9092
    name = str(raw.get("name", "")).strip()
    if not name:
        target = clean.get("host") or str(clean.get("bootstrap", "")).split(":")[0]
        name = "%s-%s" % (typ, target)
    project = str(raw.get("project", "")).strip()
    projects = raw.get("projects")
    if isinstance(projects, str):
        projects = [x.strip() for x in re.split(r"[,;|]", projects) if x.strip()]
    if not isinstance(projects, list):
        projects = []
    projects = [str(x).strip() for x in projects if str(x).strip()]
    if project and project not in projects:
        projects.append(project)
    status = str(raw.get("status", "active") or "active")
    if status not in ("active", "disabled"):
        status = "active"
    return {
        "name": name, "type": typ, "project": project, "projects": projects,
        "status": status, "description": str(raw.get("description", ""))[:500],
        "params": clean,
    }


def parse_import_text(text):
    """解析批量导入文本：JSON 数组 / {"items": []} / JSON Lines / CSV（含表头或无表头 name,type,host,port）"""
    text = str(text or "").strip()
    if not text:
        raise ValueError("导入内容不能为空")
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except Exception as e:
            # 可能是 JSON Lines
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            if lines and all(l.startswith("{") for l in lines):
                out = []
                for i, l in enumerate(lines, 1):
                    try:
                        out.append(json.loads(l))
                    except Exception as e2:
                        raise ValueError("第 %d 行 JSON 解析失败：%s" % (i, e2))
                return out
            raise ValueError("JSON 解析失败：%s" % e)
        if isinstance(data, dict):
            if isinstance(data.get("items"), list):
                arr = data["items"]
            elif "type" in data or "service_type" in data:
                arr = [data]
            else:
                arr = []
        elif isinstance(data, list):
            arr = data
        else:
            arr = []
        if not arr:
            raise ValueError("JSON 中未找到服务列表（请提供数组或 items 字段）")
        return arr

    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    if not lines:
        raise ValueError("导入内容不能为空")
    if all(l.startswith("{") for l in lines):
        out = []
        for i, l in enumerate(lines, 1):
            try:
                out.append(json.loads(l))
            except Exception as e:
                raise ValueError("第 %d 行 JSON 解析失败：%s" % (i, e))
        return out

    delim = "\t" if ("\t" in lines[0] and "," not in lines[0]) else ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("CSV 内容为空")
    header = [str(h).strip() for h in rows[0]]
    header_low = [CSV_HEADER_ALIASES.get(h.lower(), CSV_HEADER_ALIASES.get(h, h.lower())) for h in header]
    if "type" in header_low or "service_type" in header_low:
        cols = header_low
        start = 1
    else:
        cols = ["name", "type", "host", "port", "project", "description"]
        start = 0
    out = []
    for r in rows[start:]:
        raw = {}
        for j, col in enumerate(cols):
            if j < len(r) and col:
                raw[col] = str(r[j]).strip()
        if raw:
            out.append(raw)
    if not out:
        raise ValueError("没有可导入的记录")
    return out


def batch_import(items, user="admin", mode="skip"):
    if not isinstance(items, list) or not items:
        raise ValueError("请提供至少一条导入数据")
    if len(items) > 500:
        raise ValueError("单次最多导入 500 条记录")
    mode = "update" if str(mode or "").lower() in ("update", "upsert", "overwrite") else "skip"
    existing = _existing_map()
    seen = set()
    results = []
    created = updated = skipped = failed = 0
    for idx, raw in enumerate(items, 1):
        rname = str(raw.get("name", "")) if isinstance(raw, dict) else ""
        rtype = str(raw.get("type", "")) if isinstance(raw, dict) else ""
        try:
            item = normalize_import_item(raw)
            rname, rtype = item["name"], item["type"]
            key = _candidate_key(rtype, item["params"])
            if key in seen:
                skipped += 1
                results.append({"index": idx, "name": rname, "type": rtype, "result": "skipped",
                                "reason": "本次导入内重复，已跳过"})
                continue
            ex = existing.get(key)
            if ex:
                seen.add(key)
                if mode == "update":
                    upd = dict(item)
                    if not upd.get("project"):
                        upd["project"] = ex.get("project", "")
                    services.update_instance(ex["id"], upd, user)
                    existing[key] = services.get_instance(ex["id"])
                    updated += 1
                    results.append({"index": idx, "name": rname, "type": rtype, "result": "updated",
                                    "id": ex["id"], "reason": "已更新现有实例 %s" % ex["name"]})
                else:
                    skipped += 1
                    results.append({"index": idx, "name": rname, "type": rtype, "result": "skipped",
                                    "id": ex["id"], "reason": "已存在实例 %s" % ex["name"]})
                continue
            inst = services.create_instance(item, user)
            existing[key] = inst
            seen.add(key)
            created += 1
            results.append({"index": idx, "name": inst["name"], "type": rtype, "result": "created",
                            "id": inst["id"]})
        except Exception as e:
            failed += 1
            results.append({"index": idx, "name": rname or "-", "type": rtype or "-",
                            "result": "failed", "error": str(e)[:240]})
    try:
        store.audit(user, "批量导入服务", "服务订阅",
                    "共 %d 条：新建 %d / 更新 %d / 跳过 %d / 失败 %d" % (len(items), created, updated, skipped, failed))
    except Exception:
        pass
    return {
        "total": len(items), "created": created, "updated": updated,
        "skipped": skipped, "failed": failed, "mode": mode, "results": results,
    }
