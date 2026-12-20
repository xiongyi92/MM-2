# -*- coding: utf-8 -*-
"""CloudOps 云管平台后端：标准库 HTTP 服务 + REST API"""
import base64
import json
import mimetypes
import os
import re
import secrets
import sys
import time
import traceback
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 平台数据存储使用 MariaDB 时需要 pymysql（解压在 /app/pylibs，纯 Python 无版本限制）
for _p in ("/app/pylibs", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pylibs")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import applications
import appstore
import audit_center
import bundles
import clusters
import config
import devops
import config_center
import hosts
import iam
import k8s_ext
import logcenter
import network_topology
import notify
import pipelines
import prom_client
import sampler
import service_discovery
import services
import settings
import store
import workspaces
from agent_client import get as agent_get, post as agent_post
from k8s_client import get_k8s
from os_client import os_client
from util import HttpError, http_json, log, now_str, now_ts, utc_to_local

ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


class ApiError(Exception):
    def __init__(self, msg, http=200):
        self.msg = str(msg)
        self.http = http
        super().__init__(self.msg)


def _rmq(method, path, body=None, timeout=10):
    tok = base64.b64encode(("%s:%s" % (settings.get("rmq_user"), settings.get("rmq_pass"))).encode()).decode()
    # 注意：RabbitMQ 的 purge 接口对 Accept: application/json 会返回 406，这里统一用 */*
    return http_json(settings.get("rmq_url").rstrip("/") + path, method=method,
                     headers={"Authorization": "Basic " + tok, "Accept": "*/*"}, body=body, timeout=timeout)


def _agent_error(e, prefix=""):
    """把 Agent 的 400 业务错误转换为可读的 ApiError"""
    if isinstance(e, HttpError):
        msg = str(e.body or "")
        try:
            d = json.loads(msg)
            if isinstance(d, dict) and d.get("msg"):
                msg = str(d["msg"])
        except Exception:
            pass
        if e.status == 400:
            return ApiError((prefix + msg)[:400])
        return ApiError((prefix + "主机 Agent 调用失败(%s): %s" % (e.status, msg))[:400])
    return e


def _agent_get(path, timeout=20):
    try:
        return agent_get(path, timeout=timeout)
    except HttpError as e:
        raise _agent_error(e)


def _os_error(e, prefix=""):
    """把 OpenStack 错误响应（嵌套 JSON / unicode 转义）转换为可读的 ApiError。"""
    msg = str(e.body or "")
    try:
        d = json.loads(msg)

        def find(o):
            if isinstance(o, dict):
                if o.get("message"):
                    return str(o["message"])
                for v in o.values():
                    r = find(v)
                    if r:
                        return r
            elif isinstance(o, list):
                for v in o:
                    r = find(v)
                    if r:
                        return r
            return ""

        text = find(d)
        if text:
            msg = text
    except Exception:
        pass
    low = msg.lower()
    if e.status == 401 or "requires authentication" in low or "unauthorized" in low:
        msg = "Keystone 认证失败：当前账号无权访问该项目，请选择其他项目"
    elif "key_name" in low or "keypair" in low:
        msg = "SSH 密钥不存在，请重新选择或留空"
    elif "no valid host" in low or "not enough hosts" in low or "no hosts available" in low:
        msg = "计算节点资源不足（CPU / 内存 / 磁盘），请选择更小规格或释放资源后重试"
    elif "quota" in low or "exceeded" in low:
        msg = "项目配额不足：" + msg
    elif "network" in low and ("not found" in low or "could not be found" in low):
        msg = "所选网络不存在或不属于当前项目：" + msg
    return ApiError((prefix + msg)[:400])


def _agent_post(path, body=None, timeout=60):
    try:
        return agent_post(path, body, timeout=timeout)
    except HttpError as e:
        raise _agent_error(e)


def _ms_to_local(ms):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ms) / 1000.0))
    except Exception:
        return ""


# ==================== 认证 ====================
@route("GET", "/api/health")
def api_health(ctx):
    return {"status": "ok", "time": now_str()}


@route("POST", "/api/login")
def api_login(ctx):
    b = ctx["body"]
    username = str(b.get("username", ""))
    password = str(b.get("password", ""))
    u = iam.authenticate(username, password)
    if not u:
        raise ApiError("用户名或密码错误")
    token = secrets.token_hex(24)
    store.create_session(token, u["username"])
    store.audit(u["username"], "登录平台", "platform", "登录成功")
    return {"token": token, "user": u["username"], "profile": u}


@route("POST", "/api/logout")
def api_logout(ctx):
    store.delete_session(ctx["token"])
    return True


@route("GET", "/api/me")
def api_me(ctx):
    u = store.query_one("SELECT * FROM users WHERE username=?", (ctx["user"],))
    roles = []
    if u:
        roles = [r["name"] for r in store.query(
            "SELECT r.name FROM role_bindings b JOIN roles r ON r.id=b.role_id WHERE b.user_id=?", (u["id"],))]
    return {
        "user": ctx["user"],
        "display_name": u["display_name"] if u else ctx["user"],
        "is_admin": bool(u["is_admin"]) if u else False,
        "roles": roles,
    }


# ==================== 总览 ====================
@route("GET", "/api/overview")
def api_overview(ctx):
    out = {}
    # I 层
    try:
        servers = os_client.servers()
        hs = os_client.hypervisor_stats() or {}
        out["iaas"] = {
            "servers_total": len(servers),
            "servers_active": sum(1 for s in servers if s["status"] == "ACTIVE"),
            "servers_shutoff": sum(1 for s in servers if s["status"] == "SHUTOFF"),
            "servers_error": sum(1 for s in servers if s["status"] == "ERROR"),
            "vcpus_used": hs.get("vcpus_used", 0), "vcpus": hs.get("vcpus", 0),
            "mem_used_mb": hs.get("memory_mb_used", 0), "mem_mb": hs.get("memory_mb", 0),
            "disk_used_gb": hs.get("local_gb_used", 0), "disk_gb": hs.get("local_gb", 0),
            "running_vms": hs.get("running_vms", 0),
        }
    except Exception as e:
        out["iaas"] = {"error": str(e)[:200]}
    # P 层
    try:
        k8s = get_k8s()
        nodes = k8s.nodes()
        pods = k8s.pods()
        deps = k8s.deployments()
        out["k8s"] = {
            "nodes": len(nodes), "nodes_ready": sum(1 for n in nodes if n["ready"]),
            "pods": len(pods), "pods_running": sum(1 for p in pods if p["status"] == "Running"),
            "pods_abnormal": sum(1 for p in pods if p["status"] not in ("Running", "Succeeded")),
            "deployments": len(deps),
            "namespaces": len(k8s.namespaces()),
            "nodes_detail": [{"name": n["name"], "ready": n["ready"], "roles": n["roles"],
                              "cpu_pct": n["cpu_pct"], "mem_pct": n["mem_pct"]} for n in nodes],
        }
    except Exception as e:
        out["k8s"] = {"error": str(e)[:200]}
    # S 层
    try:
        svcs = agent_get("/services")["data"]
        saas = {"services_total": len(svcs),
                "services_active": sum(1 for s in svcs if s["state"] == "active"),
                "services_down": [s["name"] for s in svcs if s["state"] != "active"]}
    except Exception as e:
        saas = {"error": str(e)[:200]}
    try:
        md = agent_get("/mariadb/status")["data"]
        saas["mariadb"] = {k: md[k] for k in ("active", "version", "threads_connected", "qps",
                                               "slow_queries", "datadir_size", "buffer_pool_used_pct", "uptime")}
    except Exception as e:
        saas["mariadb"] = {"error": str(e)[:200]}
    try:
        mc = agent_get("/memcached")["data"]
        saas["memcached"] = {k: mc[k] for k in ("active", "curr_items", "curr_connections", "hit_rate", "usage_pct")}
    except Exception as e:
        saas["memcached"] = {"error": str(e)[:200]}
    try:
        d = _rmq("GET", "/api/overview") or {}
        ot = d.get("object_totals", {})
        qt = d.get("queue_totals", {})
        saas["rabbitmq"] = {"version": d.get("rabbitmq_version", ""), "queues": ot.get("queues", 0),
                            "connections": ot.get("connections", 0), "consumers": ot.get("consumers", 0),
                            "messages": qt.get("messages", 0)}
    except Exception as e:
        saas["rabbitmq"] = {"error": str(e)[:200]}
    out["saas"] = saas
    # 监控与告警
    try:
        targets = prom_client.targets()
        rules = prom_client.rules()
        alerts = prom_client.am_alerts()
        out["monitor"] = {"targets": len(targets), "targets_up": sum(1 for t in targets if t["health"] == "up"),
                          "rules": len(rules)}
        active = [a for a in alerts if a["state"] == "active" and not a["silenced"]]
        out["alerts"] = {"active": len(active), "silenced": sum(1 for a in alerts if a["silenced"]),
                         "list": active[:8]}
    except Exception as e:
        out["monitor"] = {"error": str(e)[:200]}
        out["alerts"] = {"active": 0, "list": []}
    # 主机
    try:
        out["host"] = agent_get("/host/overview")["data"]
    except Exception as e:
        out["host"] = {"error": str(e)[:200]}
    out["runs"] = pipelines.list_runs(limit=6)
    return out


# ==================== I 层：OpenStack ====================
@route("GET", "/api/iaas/servers")
def iaas_servers(ctx):
    return os_client.servers()


@route("POST", "/api/iaas/servers/(?P<sid>[^/]+)/action")
def iaas_server_action(ctx, sid):
    b = ctx["body"]
    action = b.get("action", "")
    project = b.get("project", config.OS_PROJECT_NAME)
    if action not in ("start", "stop", "reboot", "delete"):
        raise ApiError("不支持的操作")
    os_client.server_action(project, sid, action)
    store.audit(ctx["user"], "虚拟机操作:%s" % action, "%s/%s" % (project, sid), b.get("name", ""))
    return {"ok": True}


@route("POST", "/api/iaas/servers")
def iaas_create_server(ctx):
    b = ctx["body"]
    name = str(b.get("name", "")).strip()
    project = str(b.get("project", "admin")).strip() or "admin"
    image_id = str(b.get("image_id", "")).strip()
    flavor_id = str(b.get("flavor_id", "")).strip()
    network_id = str(b.get("network_id", "")).strip()
    key_name = str(b.get("key_name", "")).strip()
    if not name or not image_id or not flavor_id or not network_id:
        raise ApiError("名称、镜像、规格、网络均为必填项")
    if len(name) > 63 or not re.match(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]*$", name):
        raise ApiError("虚拟机名称需以字母、数字或中文开头，仅支持字母、数字、中文、点、下划线、中划线，最长 63 个字符")
    try:
        resp = os_client.create_server(project, name, image_id, flavor_id, network_id, key_name)
    except HttpError as e:
        low = str(e.body or "").lower()
        if key_name and ("key_name" in low or "keypair" in low):
            raise ApiError("SSH 密钥「%s」不存在，请重新选择或留空" % key_name)
        raise _os_error(e, "创建虚拟机失败：")
    store.audit(ctx["user"], "创建虚拟机", "%s/%s" % (project, name), "image=%s flavor=%s net=%s" % (image_id, flavor_id, network_id))
    srv = (resp or {}).get("server", {})
    return {"id": srv.get("id", ""), "name": srv.get("name", name)}


@route("GET", "/api/iaas/keypairs")
def iaas_keypairs(ctx):
    project = ctx["query"].get("project", [""])[0] or None
    try:
        return os_client.keypairs(project)
    except HttpError as e:
        raise _os_error(e, "获取 SSH 密钥失败：")


@route("GET", "/api/iaas/images")
def iaas_images(ctx):
    return os_client.images()


@route("GET", "/api/iaas/flavors")
def iaas_flavors(ctx):
    return os_client.flavors()


@route("GET", "/api/iaas/networks")
def iaas_networks(ctx):
    nets = os_client.networks()
    subs = os_client.subnets()
    smap = {}
    for s in subs:
        smap.setdefault(s["network_id"], []).append(s)
    for n in nets:
        n["subnet_detail"] = smap.get(n["id"], [])
    return nets


@route("GET", "/api/iaas/floatingips")
def iaas_fips(ctx):
    return os_client.floatingips_all()


@route("GET", "/api/iaas/routers")
def iaas_routers(ctx):
    return os_client.routers()


@route("GET", "/api/iaas/topology")
def iaas_topology(ctx):
    try:
        return network_topology.get_topology()
    except HttpError as e:
        raise _os_error(e, "获取网络拓扑失败：")


@route("GET", "/api/iaas/projects")
def iaas_projects(ctx):
    return os_client.projects()


@route("GET", "/api/iaas/quotas")
def iaas_quotas(ctx):
    project = ctx["query"].get("project", [config.OS_PROJECT_NAME])[0]
    return os_client.quotas(project)


@route("GET", "/api/iaas/stats")
def iaas_stats(ctx):
    hs = os_client.hypervisor_stats() or {}
    return {"hypervisor": hs}


@route("GET", "/api/iaas/servers/(?P<sid>[^/]+)/console")
def iaas_server_console(ctx, sid):
    """获取实例 noVNC 控制台地址（Nova os-getVNCConsole，授权有效 10 分钟左右，每次现取）"""
    project = ctx["query"].get("project", [""])[0] or settings.get("os_project_name") or "admin"
    name = ctx["query"].get("name", [""])[0]
    try:
        res = os_client.vnc_console(project, sid, "novnc")
    except HttpError as e:
        raise ApiError("获取 VNC 控制台失败: HTTP %s %s" % (e.status, str(e.body)[:200]))
    if not res.get("url"):
        raise ApiError("Nova 未返回控制台地址（请确认实例已启动，且 nova-novncproxy 服务正常）")
    store.audit(ctx["user"], "打开 VNC 控制台", "%s/%s" % (project, name or sid), res.get("type", "novnc"))
    return {"url": res["url"], "type": res.get("type", "novnc"), "protocol": res.get("protocol", "vnc"),
            "server_id": sid, "project": project}


# ==================== P 层：Kubernetes ====================
@route("GET", "/api/k8s/nodes")
def k8s_nodes(ctx):
    return get_k8s().nodes()


@route("GET", "/api/k8s/namespaces")
def k8s_namespaces(ctx):
    return get_k8s().namespaces()


@route("GET", "/api/k8s/pods")
def k8s_pods(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    return get_k8s().pods(ns)


@route("GET", "/api/k8s/deployments")
def k8s_deployments(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    return get_k8s().deployments(ns)


@route("GET", "/api/k8s/services")
def k8s_services(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    return get_k8s().services(ns)


def _k8s_events_merged(ns=None, limit=80, only_warning=False):
    """实时抓取 K8s 事件并归档到历史表，优先返回持久化历史（避免事件 TTL 过期后为空）"""
    fetch_limit = max(200, min(limit * 2, 500))
    live = None
    try:
        live = get_k8s().events(ns, fetch_limit)
        if live:
            try:
                store.record_k8s_events(live)
            except Exception as e:
                log("k8s events persist failed: %s" % str(e)[:200])
    except Exception:
        live = None
    try:
        rows = store.list_k8s_event_history(ns=ns, limit=limit, days=config.K8S_EVENT_RETENTION_DAYS,
                                            only_warning=only_warning)
    except Exception:
        rows = None
    if rows:
        return rows
    if live:
        if only_warning:
            live = [e for e in live if e.get("type") != "Normal"]
        return live[:limit]
    return []


@route("GET", "/api/k8s/events")
def k8s_events(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    try:
        limit = int(ctx["query"].get("limit", ["80"])[0])
    except Exception:
        limit = 80
    limit = max(1, min(limit, 500))
    return _k8s_events_merged(ns=ns, limit=limit)


@route("POST", "/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)/scale")
def k8s_scale(ctx, ns, name):
    try:
        replicas = int(ctx["body"].get("replicas"))
    except Exception:
        raise ApiError("副本数必须为整数")
    if replicas < 0 or replicas > 20:
        raise ApiError("副本数范围 0~20")
    get_k8s().scale(ns, name, replicas)
    store.audit(ctx["user"], "应用扩缩容", "%s/%s" % (ns, name), "replicas=%d" % replicas)
    return {"ok": True}


@route("POST", "/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)/restart")
def k8s_restart(ctx, ns, name):
    get_k8s().restart(ns, name)
    store.audit(ctx["user"], "应用重启", "%s/%s" % (ns, name), "")
    return {"ok": True}


@route("POST", "/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)/image")
def k8s_image(ctx, ns, name):
    image = str(ctx["body"].get("image", "")).strip()
    if not image or " " in image:
        raise ApiError("镜像地址不合法")
    res = pipelines.change_image(ns, name, image, "P 层手动升级")
    store.audit(ctx["user"], "应用升级镜像", "%s/%s" % (ns, name), "%s -> %s" % (res["old_image"], image))
    return res


@route("POST", "/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)/rollback")
def k8s_rollback(ctx, ns, name):
    b = ctx["body"]
    vid = b.get("version_id")
    image = b.get("image")
    res = pipelines.rollback_app(ns, name, version_id=int(vid) if vid else None, image=image, note="P 层手动回滚")
    store.audit(ctx["user"], "应用回滚", "%s/%s" % (ns, name), "%s -> %s" % (res["from_image"], res["to_image"]))
    return res


@route("DELETE", "/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)")
def k8s_delete_deployment(ctx, ns, name):
    get_k8s().delete_deployment(ns, name)
    if ctx["query"].get("with_service", ["0"])[0] == "1":
        get_k8s().delete_service(ns, name)
    store.audit(ctx["user"], "删除应用", "%s/%s" % (ns, name), "with_service=%s" % ctx["query"].get("with_service", ["0"])[0])
    return {"ok": True}


@route("GET", "/api/k8s/versions")
def k8s_versions(ctx):
    app = ctx["query"].get("app", [""])[0] or None
    ns = ctx["query"].get("namespace", [""])[0] or None
    return pipelines.list_versions(app, ns)


# ==================== S 层：数据库 / 中间件 ====================
@route("GET", "/api/saas/database")
def saas_database(ctx):
    status = agent_get("/mariadb/status")["data"]
    dbs = agent_get("/mariadb/databases")["data"]
    backups = agent_get("/mariadb/backups")["data"]
    return {"status": status, "databases": dbs, "backups": backups[:10]}


@route("GET", "/api/saas/database/tables")
def saas_tables(ctx):
    db = ctx["query"].get("db", [""])[0]
    if not db:
        raise ApiError("缺少 db 参数")
    return agent_get("/mariadb/tables?db=" + urllib.parse.quote(db))["data"]


@route("POST", "/api/saas/database/backup")
def saas_backup(ctx):
    db = str(ctx["body"].get("db", "")).strip()
    res = agent_post("/mariadb/backup", {"db": db}, timeout=300)["data"]
    store.audit(ctx["user"], "数据库备份", db, "文件 %s，大小 %.1f KB" % (res["name"], res["size"] / 1024.0))
    return res


@route("GET", "/api/saas/database/backups")
def saas_backups(ctx):
    return agent_get("/mariadb/backups")["data"]


@route("POST", "/api/saas/database/query")
def saas_query(ctx):
    b = ctx["body"]
    db = str(b.get("db", "")).strip()
    sql = str(b.get("sql", "")).strip()
    limit = b.get("limit")
    if not db:
        raise ApiError("请选择数据库")
    if not sql:
        raise ApiError("SQL 不能为空")
    body = {"db": db, "sql": sql}
    if limit not in (None, ""):
        body["limit"] = int(limit)
    res = _agent_post("/mariadb/query", body, timeout=60)["data"]
    low = sql.lstrip().lower()
    if not low.startswith(("select", "show", "describe", "desc", "explain", "with", "select")):
        store.audit(ctx["user"], "数据库查询", db, sql[:300])
    return res


@route("POST", "/api/saas/database/export")
def saas_export(ctx):
    b = ctx["body"]
    db = str(b.get("db", "")).strip()
    sql = str(b.get("sql", "")).strip()
    if not db or not sql:
        raise ApiError("请选择数据库并填写 SQL")
    res = _agent_post("/mariadb/export", {"db": db, "sql": sql, "limit": b.get("limit") or 5000}, timeout=120)["data"]
    store.audit(ctx["user"], "数据库导出 CSV", db, "行数 %s：%s" % (res.get("rowcount", 0), sql[:200]))
    return res


@route("GET", "/api/saas/database/variables")
def saas_variables(ctx):
    return _agent_get("/mariadb/variables")["data"]


@route("POST", "/api/saas/database/variables")
def saas_set_variable(ctx):
    b = ctx["body"]
    name = str(b.get("name", "")).strip()
    value = b.get("value", "")
    if not name:
        raise ApiError("缺少变量名")
    res = _agent_post("/mariadb/set-variable", {"name": name, "value": value})["data"]
    store.audit(ctx["user"], "修改 MariaDB 变量", name, "新值 %s（持久化=%s）" % (res.get("value", ""), res.get("persisted", False)))
    return res


@route("GET", "/api/saas/database/logs")
def saas_logs(ctx):
    typ = ctx["query"].get("type", ["error"])[0]
    lines = ctx["query"].get("lines", ["200"])[0]
    if typ not in ("error", "slow", "general"):
        raise ApiError("type 只能是 error / slow / general")
    return _agent_get("/mariadb/logs?type=%s&lines=%s" % (urllib.parse.quote(typ), urllib.parse.quote(str(lines))), timeout=30)["data"]


@route("POST", "/api/saas/database/logs/slow-log")
def saas_slowlog(ctx):
    action = str(ctx["body"].get("action", "")).strip().lower()
    if action not in ("enable", "disable"):
        raise ApiError("action 只能是 enable 或 disable")
    res = _agent_post("/mariadb/slowlog", {"action": action})["data"]
    store.audit(ctx["user"], "慢查询日志开关", "mariadb", "action=%s" % action)
    return res


@route("POST", "/api/saas/database/logs/flush")
def saas_flush_logs(ctx):
    res = _agent_post("/mariadb/flush-logs", {})["data"]
    store.audit(ctx["user"], "刷新数据库日志", "mariadb", str(res.get("ok", "")))
    return res


@route("GET", "/api/saas/middleware")
def saas_middleware(ctx):
    out = {}
    # RabbitMQ
    try:
        ov = _rmq("GET", "/api/overview") or {}
        ot = ov.get("object_totals", {})
        qt = ov.get("queue_totals", {})
        queues_raw = _rmq("GET", "/api/queues") or []
        conns_raw = _rmq("GET", "/api/connections") or []
        out["rabbitmq"] = {
            "version": ov.get("rabbitmq_version", ""), "erlang": ov.get("erlang_version", ""),
            "node": ov.get("node", ""), "uptime": ov.get("uptime", 0),
            "object_totals": ot, "queue_totals": qt,
            "queues": [{"name": q.get("name", ""), "vhost": q.get("vhost", "/"),
                        "messages": q.get("messages", 0), "messages_ready": q.get("messages_ready", 0),
                        "messages_unacked": q.get("messages_unacknowledged", 0),
                        "consumers": q.get("consumers", 0), "state": q.get("state", ""),
                        "durable": q.get("durable", False), "auto_delete": q.get("auto_delete", False),
                        "memory": q.get("memory", 0)} for q in queues_raw],
            "connections": [{"name": c.get("name", ""), "vhost": c.get("vhost", "/"),
                             "user": c.get("user", ""), "state": c.get("state", ""),
                             "channels": c.get("channels", 0), "protocol": c.get("protocol", ""),
                             "peer": "%s:%s" % (c.get("peer_host", ""), c.get("peer_port", "")),
                             "connected_at": _ms_to_local(c.get("connected_at", 0))} for c in conns_raw],
        }
    except Exception as e:
        out["rabbitmq"] = {"error": str(e)[:200]}
    # Memcached
    try:
        out["memcached"] = agent_get("/memcached")["data"]
    except Exception as e:
        out["memcached"] = {"error": str(e)[:200]}
    # OVS
    try:
        out["ovs"] = agent_get("/ovs")["data"]
    except Exception as e:
        out["ovs"] = {"error": str(e)[:200]}
    # 主机服务
    try:
        out["services"] = agent_get("/services")["data"]
    except Exception as e:
        out["services"] = []
        out["services_error"] = str(e)[:200]
    return out


@route("GET", "/api/saas/services")
def saas_services(ctx):
    return agent_get("/services")["data"]


@route("POST", "/api/saas/services/restart")
def saas_service_restart(ctx):
    name = str(ctx["body"].get("name", "")).strip()
    res = agent_post("/service/restart", {"name": name}, timeout=90)["data"]
    store.audit(ctx["user"], "重启服务", name, "结果: %s" % res.get("active", ""))
    return res


@route("POST", "/api/saas/memcached/flush")
def saas_memcached_flush(ctx):
    res = agent_post("/memcached/flush", {}, timeout=10)["data"]
    store.audit(ctx["user"], "清空 Memcached", "memcached", str(res))
    return res


@route("POST", "/api/saas/rabbitmq/queues")
def saas_rmq_create_queue(ctx):
    b = ctx["body"]
    name = str(b.get("name", "")).strip()
    vhost = str(b.get("vhost", "/")).strip() or "/"
    if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", name):
        raise ApiError("队列名只能包含字母、数字、下划线、点、中划线")
    path = "/api/queues/%s/%s" % (urllib.parse.quote(vhost, safe=""), urllib.parse.quote(name, safe=""))
    args = b.get("arguments") or {}
    if not isinstance(args, dict):
        raise ApiError("arguments 需为对象")
    body = {"durable": bool(b.get("durable", True)), "auto_delete": bool(b.get("auto_delete", False)), "arguments": args}
    if b.get("x_message_ttl") not in (None, ""):
        body["arguments"]["x-message-ttl"] = int(b["x_message_ttl"])
    if b.get("x_max_length") not in (None, ""):
        body["arguments"]["x-max-length"] = int(b["x_max_length"])
    _rmq("PUT", path, body)
    store.audit(ctx["user"], "创建 RabbitMQ 队列", "%s/%s" % (vhost, name), "durable=%s auto_delete=%s args=%s" % (body["durable"], body["auto_delete"], json.dumps(body["arguments"], ensure_ascii=False)))
    return {"ok": True}


@route("PUT", "/api/saas/rabbitmq/queues/(?P<vhost>[^/]+)/(?P<name>[^/]+)")
def saas_rmq_update_queue(ctx, vhost, name):
    """动态调整队列参数（durable / auto_delete / arguments）。RabbitMQ 不支持原地修改队列属性，
    需要先删除再以新参数重建队列（队列内未消费消息会丢失），调用方必须确认 delete=true。"""
    vhost = urllib.parse.unquote(vhost)
    name = urllib.parse.unquote(name)
    b = ctx["body"]
    if not b.get("confirm"):
        raise ApiError("修改队列参数需要删除并按新参数重建队列（队列中的消息会丢失），请先确认")
    path = "/api/queues/%s/%s" % (urllib.parse.quote(vhost, safe=""), urllib.parse.quote(name, safe=""))
    info = _rmq("GET", path) or {}
    old = {"durable": info.get("durable", False), "auto_delete": info.get("auto_delete", False),
           "arguments": info.get("arguments") or {}}
    new_args = b.get("arguments") if isinstance(b.get("arguments"), dict) else dict(old["arguments"])
    if b.get("x_message_ttl") not in (None, ""):
        new_args["x-message-ttl"] = int(b["x_message_ttl"])
    elif "x_message_ttl" not in b and "arguments" not in b:
        pass
    if b.get("x_max_length") not in (None, ""):
        new_args["x-max-length"] = int(b["x_max_length"])
    new = {"durable": bool(b.get("durable", old["durable"])), "auto_delete": bool(b.get("auto_delete", old["auto_delete"])), "arguments": new_args}
    if old == new:
        return {"ok": True, "changed": False, "message": "队列参数未变化"}
    _rmq("DELETE", path)
    _rmq("PUT", path, new)
    store.audit(ctx["user"], "修改 RabbitMQ 队列参数", "%s/%s" % (vhost, name),
                "旧=%s 新=%s（队列已重建）" % (json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)))
    return {"ok": True, "changed": True, "old": old, "new": new}


@route("POST", "/api/saas/rabbitmq/queues/(?P<vhost>[^/]+)/(?P<name>[^/]+)/messages")
def saas_rmq_peek(ctx, vhost, name):
    """查看队列中的消息（默认只查看不消费：ack_requeue_true）"""
    vhost = urllib.parse.unquote(vhost)
    name = urllib.parse.unquote(name)
    b = ctx["body"]
    body = {"vhost": vhost, "name": name, "count": int(b.get("count", 10) or 10),
            "ackmode": b.get("ackmode", "ack_requeue_true") or "ack_requeue_true"}
    res = _agent_post("/rabbitmq/peek", body, timeout=20)["data"]
    if body["ackmode"] == "ack_requeue_false":
        store.audit(ctx["user"], "消费 RabbitMQ 队列消息", "%s/%s" % (vhost, name), "取出并移除 %s 条" % res.get("count", 0))
    return res


@route("GET", "/api/saas/memcached/config")
def saas_mc_config(ctx):
    return _agent_get("/memcached/config")["data"]


@route("GET", "/api/saas/memcached/keys")
def saas_mc_keys(ctx):
    limit = ctx["query"].get("limit", ["200"])[0]
    return _agent_get("/memcached/keys?limit=%s" % urllib.parse.quote(str(limit)))["data"]


@route("GET", "/api/saas/memcached/get")
def saas_mc_get(ctx):
    key = ctx["query"].get("key", [""])[0]
    if not key:
        raise ApiError("缺少 key 参数")
    return _agent_get("/memcached/get?key=%s" % urllib.parse.quote(key))["data"]


@route("POST", "/api/saas/memcached/set")
def saas_mc_set(ctx):
    b = ctx["body"]
    key = str(b.get("key", "")).strip()
    if not key:
        raise ApiError("key 不能为空")
    value = b.get("value", "")
    res = _agent_post("/memcached/set", {"key": key, "value": value, "exptime": b.get("exptime", 0)})["data"]
    store.audit(ctx["user"], "写入 Memcached", key, "大小 %s 字节，过期 %s 秒" % (res.get("size", 0), res.get("exptime", 0)))
    return res


@route("POST", "/api/saas/memcached/delete")
def saas_mc_delete(ctx):
    key = str(ctx["body"].get("key", "")).strip()
    if not key:
        raise ApiError("key 不能为空")
    res = _agent_post("/memcached/delete", {"key": key})["data"]
    store.audit(ctx["user"], "删除 Memcached 键", key, str(res.get("result", "")))
    return res


@route("GET", "/api/saas/ovs/flows")
def saas_ovs_flows(ctx):
    bridge = ctx["query"].get("bridge", [""])[0]
    return _agent_get("/ovs/flows?bridge=%s" % urllib.parse.quote(bridge))["data"]


@route("POST", "/api/saas/ovs/flows")
def saas_ovs_add_flow(ctx):
    b = ctx["body"]
    bridge = str(b.get("bridge", "")).strip()
    match = str(b.get("match", "")).strip()
    actions = str(b.get("actions", "")).strip()
    if not bridge:
        raise ApiError("请选择网桥")
    if not actions:
        raise ApiError("actions 不能为空（如 normal / drop / output:1）")
    res = _agent_post("/ovs/add-flow", {"bridge": bridge, "match": match, "actions": actions,
                                        "priority": b.get("priority", 100), "table": b.get("table", 0)})["data"]
    store.audit(ctx["user"], "添加 OVS 流表", bridge, res.get("flow", ""))
    return res


@route("POST", "/api/saas/ovs/flows/delete")
def saas_ovs_del_flow(ctx):
    b = ctx["body"]
    bridge = str(b.get("bridge", "")).strip()
    if not bridge:
        raise ApiError("请选择网桥")
    res = _agent_post("/ovs/del-flows", {"bridge": bridge, "match": str(b.get("match", "") or ""),
                                         "priority": b.get("priority"), "table": b.get("table")})["data"]
    store.audit(ctx["user"], "删除 OVS 流表", bridge, res.get("spec", ""))
    return res


@route("DELETE", "/api/saas/rabbitmq/queues/(?P<vhost>[^/]+)/(?P<name>[^/]+)")
def saas_rmq_delete_queue(ctx, vhost, name):
    vhost = urllib.parse.unquote(vhost)
    name = urllib.parse.unquote(name)
    path = "/api/queues/%s/%s" % (urllib.parse.quote(vhost, safe=""), urllib.parse.quote(name, safe=""))
    _rmq("DELETE", path)
    store.audit(ctx["user"], "删除 RabbitMQ 队列", "%s/%s" % (vhost, name), "")
    return {"ok": True}


@route("POST", "/api/saas/rabbitmq/queues/(?P<vhost>[^/]+)/(?P<name>[^/]+)/purge")
def saas_rmq_purge_queue(ctx, vhost, name):
    vhost = urllib.parse.unquote(vhost)
    name = urllib.parse.unquote(name)
    path = "/api/queues/%s/%s/contents" % (urllib.parse.quote(vhost, safe=""), urllib.parse.quote(name, safe=""))
    _rmq("DELETE", path)
    store.audit(ctx["user"], "清空 RabbitMQ 队列", "%s/%s" % (vhost, name), "")
    return {"ok": True}


@route("GET", "/api/saas/trend")
def saas_trend(ctx):
    minutes = int(ctx["query"].get("minutes", ["60"])[0])
    minutes = max(5, min(minutes, 2880))
    return {"minutes": minutes, "metrics": store.get_samples(sampler.SAMPLE_METRICS, minutes)}


# ==================== 平台数据存储（SQLite / MariaDB 可选后端） ====================
@route("GET", "/api/system/db-status")
def system_db_status(ctx):
    return store.status()


@route("POST", "/api/system/db-test")
def system_db_test(ctx):
    ok, detail = store.test_mariadb()
    return {"ok": ok, "detail": detail}


@route("POST", "/api/system/db-switch")
def system_db_switch(ctx):
    name = str(ctx["body"].get("backend", "")).strip().lower()
    if name not in ("sqlite", "mariadb"):
        raise ApiError("backend 只能是 sqlite 或 mariadb")
    migrate = ctx["body"].get("migrate", True)
    try:
        res = store.switch_backend(name, ctx["user"], migrate=bool(migrate))
    except ValueError as e:
        raise ApiError(str(e))
    except Exception as e:
        raise ApiError("切换失败: %s" % str(e)[:300])
    iam.init()  # 新后端补种内置角色与管理员账号
    store.audit(ctx["user"], "切换平台数据后端", name, json.dumps(res, ensure_ascii=False)[:300])
    return res


# ==================== 部署包（YAML 清单 / zip / Helm chart tgz） ====================
@route("GET", "/api/bundles")
def api_bundles(ctx):
    return bundles.list_bundles()


@route("POST", "/api/bundles/upload")
def api_bundle_upload(ctx):
    """上传部署包：请求体为文件原始字节，文件名通过 ?name=xxx 传入（URL 编码）"""
    q = ctx["query"]
    name = (q.get("name", [""])[0] or "").strip()
    if not name:
        raise ApiError("缺少部署包文件名（?name=）")
    try:
        meta = bundles.save_bundle(name, ctx["raw"])
    except ValueError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "上传部署包", meta["name"], "大小 %.1f KB，%s" % (meta["size"] / 1024.0, meta.get("error") or json.dumps(meta.get("summary", {}).get("kind_counts", {}), ensure_ascii=False)))
    return meta


@route("GET", "/api/bundles/(?P<name>[^/]+)")
def api_bundle_detail(ctx, name):
    name = urllib.parse.unquote(name)
    meta = bundles.get_bundle_meta(name)
    meta["manifests"] = bundles.bundle_manifests(name, namespace=ctx["query"].get("namespace", ["default"])[0])
    return meta


@route("GET", "/api/bundles/(?P<name>[^/]+)/download")
def api_bundle_download(ctx, name):
    name = urllib.parse.unquote(name)
    return {"__file__": bundles.bundle_path(name)}


@route("DELETE", "/api/bundles/(?P<name>[^/]+)")
def api_bundle_delete(ctx, name):
    name = urllib.parse.unquote(name)
    res = bundles.delete_bundle(name)
    store.audit(ctx["user"], "删除部署包", name, "")
    return res


@route("POST", "/api/bundles/preview")
def api_bundle_preview(ctx):
    """渲染任意 YAML 文本（逗号渲染校验用）：{yaml, namespace, values} → {docs, count}"""
    b = ctx["body"]
    text = str(b.get("yaml", "") or "")
    ns = str(b.get("namespace", "default") or "default")
    docs = pipelines._parse_yaml_docs(text)
    out = []
    for d in docs:
        md = d.get("metadata") or {}
        if d["kind"] not in ("Namespace", "ClusterRole", "ClusterRoleBinding", "StorageClass", "PersistentVolume"):
            md.setdefault("namespace", ns)
        out.append("%s/%s" % (d["kind"], md.get("name", "")))
    return {"docs": out, "count": len(out), "kinds": sorted(set(d.get("kind", "") for d in docs))}


# ==================== 通用工作负载（StatefulSet 等） ====================
@route("GET", "/api/k8s/statefulsets")
def k8s_statefulsets(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    return k8s_ext.statefulsets(ns)


@route("GET", "/api/k8s/workloads/(?P<kind>[^/]+)/(?P<ns>[^/]+)/(?P<name>[^/]+)/history")
def k8s_workload_history(ctx, kind, ns, name):
    if kind not in ("Deployment", "StatefulSet"):
        raise ApiError("仅支持 Deployment / StatefulSet")
    return k8s_ext.rollout_history_all(kind, ns, name)


@route("POST", "/api/k8s/statefulsets/(?P<ns>[^/]+)/(?P<name>[^/]+)/scale")
def k8s_sts_scale(ctx, ns, name):
    try:
        replicas = int(ctx["body"].get("replicas"))
    except Exception:
        raise ApiError("副本数必须为整数")
    if replicas < 0 or replicas > 20:
        raise ApiError("副本数范围 0~20")
    k8s_ext.scale_statefulset(ns, name, replicas)
    store.audit(ctx["user"], "StatefulSet 扩缩容", "%s/%s" % (ns, name), "replicas=%d" % replicas)
    return {"ok": True}


@route("POST", "/api/k8s/statefulsets/(?P<ns>[^/]+)/(?P<name>[^/]+)/restart")
def k8s_sts_restart(ctx, ns, name):
    k8s_ext.restart_statefulset(ns, name)
    store.audit(ctx["user"], "StatefulSet 重启", "%s/%s" % (ns, name), "")
    return {"ok": True}


@route("POST", "/api/k8s/statefulsets/(?P<ns>[^/]+)/(?P<name>[^/]+)/image")
def k8s_sts_image(ctx, ns, name):
    image = str(ctx["body"].get("image", "")).strip()
    if not image or " " in image:
        raise ApiError("镜像地址不合法")
    res = pipelines.change_image(ns, name, image, "P 层手动升级（StatefulSet）", kind="StatefulSet")
    store.audit(ctx["user"], "StatefulSet 升级镜像", "%s/%s" % (ns, name), "%s -> %s" % (res["old_image"], image))
    return res


@route("DELETE", "/api/k8s/statefulsets/(?P<ns>[^/]+)/(?P<name>[^/]+)")
def k8s_sts_delete(ctx, ns, name):
    with_svc = ctx["query"].get("with_service", ["0"])[0] == "1"
    k8s_ext.delete_workload("StatefulSet", ns, name, with_service=with_svc)
    store.audit(ctx["user"], "删除 StatefulSet", "%s/%s" % (ns, name), "with_service=%s" % with_svc)
    return {"ok": True}


@route("POST", "/api/k8s/workloads/(?P<kind>[^/]+)/(?P<ns>[^/]+)/(?P<name>[^/]+)/rollout-undo")
def k8s_rollout_undo(ctx, kind, ns, name):
    try:
        revision = int(ctx["body"].get("revision"))
    except Exception:
        raise ApiError("revision 必须为整数")
    if kind == "Deployment":
        k8s_ext.rollout_undo(ns, name, revision)
    else:
        raise ApiError("仅 Deployment 支持回滚到历史修订版本；StatefulSet 请通过「升级镜像」回退")
    store.audit(ctx["user"], "回滚到历史修订版本", "%s/%s" % (ns, name), "revision=%d" % revision)
    return {"ok": True}


# ==================== 性能监控 ====================
@route("GET", "/api/monitor/trend")
def monitor_trend(ctx):
    rng = ctx["query"].get("range", ["1h"])[0]
    conf = {"1h": (3600, "60s"), "6h": (21600, "300s"), "24h": (86400, "900s")}.get(rng, (3600, "60s"))
    end = time.time()
    start = end - conf[0]
    out = {"range": rng, "step": conf[1], "series": {}, "errors": {}}
    metrics, custom = settings.monitor_metrics()
    out["custom"] = custom
    out["metrics"] = [{"key": m["key"], "title": m["title"], "unit": m["unit"], "color": m["color"], "pct": m.get("pct", False)} for m in metrics]
    for m in metrics:
        k, expr = m["key"], m["expr"]
        try:
            res = prom_client.query_range(expr, start, end, conf[1])
            if res:
                out["series"][k] = res[0]["values"]
            else:
                out["series"][k] = []
        except Exception as e:
            out["series"][k] = []
            out["errors"][k] = str(e)[:150]
    return out


@route("GET", "/api/monitor/targets")
def monitor_targets(ctx):
    return prom_client.targets()


@route("GET", "/api/monitor/rules")
def monitor_rules(ctx):
    return prom_client.rules()


@route("GET", "/api/monitor/layers")
def monitor_layers(ctx):
    """平台自身三层监控聚合：OpenStack / Kubernetes / 平台内置服务 + 平台主机与中间件采样趋势"""
    rng = ctx["query"].get("range", ["1h"])[0]
    minutes = {"1h": 60, "6h": 360, "24h": 1440}.get(rng, 60)
    out = {"range": rng, "generated_at": now_str(), "iaas": {}, "paas": {}, "saas": {}, "trend": {}}

    # ---------- I 层：OpenStack + 物理主机 ----------
    ia = {}
    try:
        servers = os_client.servers()
        hs = os_client.hypervisor_stats() or {}
        vcpus = hs.get("vcpus", 0) or 0
        vcpus_used = hs.get("vcpus_used", 0) or 0
        mem_mb = hs.get("memory_mb", 0) or 0
        mem_used_mb = hs.get("memory_mb_used", 0) or 0
        disk_gb = hs.get("local_gb", 0) or 0
        disk_used_gb = hs.get("local_gb_used", 0) or 0
        ia["summary"] = {
            "servers_total": len(servers),
            "servers_active": sum(1 for s in servers if s.get("status") == "ACTIVE"),
            "servers_shutoff": sum(1 for s in servers if s.get("status") == "SHUTOFF"),
            "servers_error": sum(1 for s in servers if s.get("status") == "ERROR"),
            "running_vms": hs.get("running_vms", 0),
            "vcpus_used": vcpus_used, "vcpus": vcpus,
            "mem_used_mb": mem_used_mb, "mem_mb": mem_mb,
            "disk_used_gb": disk_used_gb, "disk_gb": disk_gb,
            "cpu_pct": min(100, round(vcpus_used / vcpus * 100, 1)) if vcpus else 0,
            "mem_pct": min(100, round(mem_used_mb / mem_mb * 100, 1)) if mem_mb else 0,
            "disk_pct": min(100, round(disk_used_gb / disk_gb * 100, 1)) if disk_gb else 0,
        }
        ia["servers"] = servers
        try:
            ia["counts"] = {
                "networks": len(os_client.networks()),
                "routers": len(os_client.routers()),
                "images": len(os_client.images()),
            }
        except Exception as e:
            ia["counts_error"] = str(e)[:160]
    except Exception as e:
        ia["error"] = str(e)[:220]
    try:
        ia["host"] = agent_get("/host/overview", timeout=15)["data"]
    except Exception as e:
        ia["host"] = {"error": str(e)[:200]}
    out["iaas"] = ia

    # ---------- P 层：Kubernetes ----------
    pa = {}
    try:
        k8s = get_k8s()
        nodes = k8s.nodes()
        pods = k8s.pods()
        deps = k8s.deployments()
        namespaces = k8s.namespaces()
        abnormal = [p for p in pods if p.get("status") not in ("Running", "Succeeded")]
        unready_deps = [d for d in deps if (d.get("ready") or 0) < (d.get("replicas") or 0)]
        pa["summary"] = {
            "nodes": len(nodes),
            "nodes_ready": sum(1 for n in nodes if n.get("ready")),
            "pods": len(pods),
            "pods_running": sum(1 for p in pods if p.get("status") == "Running"),
            "pods_abnormal": len(abnormal),
            "deployments": len(deps),
            "deployments_unready": len(unready_deps),
            "namespaces": len(namespaces),
        }
        pa["nodes"] = [{
            "name": n["name"], "ready": n["ready"], "roles": n.get("roles", []),
            "version": n.get("version", ""), "ip": n.get("ip", ""),
            "cpu_pct": n.get("cpu_pct", 0), "mem_pct": n.get("mem_pct", 0),
            "cpu_alloc": n.get("cpu_alloc", 0), "mem_alloc": n.get("mem_alloc", 0),
            "cpu_capacity": n.get("cpu_capacity", ""), "mem_capacity": n.get("mem_capacity", ""),
            "pods_capacity": n.get("pods_capacity", ""),
        } for n in nodes]
        pa["abnormal_pods"] = [{
            "name": p["name"], "namespace": p["namespace"], "node": p.get("node", ""),
            "status": p.get("status", ""), "restarts": p.get("restarts", 0),
            "cpu": p.get("cpu", 0), "mem": p.get("mem", 0),
        } for p in abnormal[:40]]
        pa["unready_deployments"] = [{
            "name": d["name"], "namespace": d["namespace"],
            "replicas": d.get("replicas", 0), "ready": d.get("ready", 0),
        } for d in unready_deps[:40]]
        pa["top_pods"] = [{
            "name": p["name"], "namespace": p["namespace"], "node": p.get("node", ""),
            "status": p.get("status", ""), "cpu": p.get("cpu", 0), "mem": p.get("mem", 0),
        } for p in sorted(pods, key=lambda x: (x.get("cpu") or 0), reverse=True)[:10]]
    except Exception as e:
        pa["error"] = str(e)[:220]
    try:
        pa["warning_events"] = _k8s_events_merged(limit=25, only_warning=True)
    except Exception as e:
        pa["warning_events"] = []
        pa["events_error"] = str(e)[:160]
    out["paas"] = pa

    # ---------- S 层：系统服务 / 数据库 / 中间件 ----------
    sa = {}
    try:
        svcs = agent_get("/services", timeout=18)["data"] or []
        sa["services"] = svcs
        sa["systemd"] = {
            "total": len(svcs),
            "active": sum(1 for s in svcs if s.get("state") == "active"),
            "down": [s.get("name") for s in svcs if s.get("state") != "active"],
        }
    except Exception as e:
        sa["services"] = []
        sa["systemd_error"] = str(e)[:200]
    try:
        sa["mariadb"] = agent_get("/mariadb/status", timeout=12)["data"]
    except Exception as e:
        sa["mariadb"] = {"error": str(e)[:200]}
    try:
        sa["memcached"] = agent_get("/memcached", timeout=8)["data"]
    except Exception as e:
        sa["memcached"] = {"error": str(e)[:200]}
    try:
        ov = _rmq("GET", "/api/overview", timeout=8) or {}
        queues_raw = _rmq("GET", "/api/queues", timeout=8) or []
        ot = ov.get("object_totals", {})
        qt = ov.get("queue_totals", {})
        queues = sorted([{
            "name": q.get("name", ""), "vhost": q.get("vhost", "/"),
            "messages": q.get("messages", 0), "messages_ready": q.get("messages_ready", 0),
            "messages_unacked": q.get("messages_unacknowledged", 0),
            "consumers": q.get("consumers", 0), "state": q.get("state", ""),
        } for q in queues_raw], key=lambda x: x["messages"], reverse=True)
        sa["rabbitmq"] = {
            "version": ov.get("rabbitmq_version", ""),
            "queues_count": ot.get("queues", 0), "consumers": ot.get("consumers", 0),
            "connections": ot.get("connections", 0), "messages": qt.get("messages", 0),
            "messages_ready": qt.get("messages_ready", 0),
            "messages_unacked": qt.get("messages_unacknowledged", 0),
            "queues": queues[:15],
        }
    except Exception as e:
        sa["rabbitmq"] = {"error": str(e)[:200]}
    try:
        sa["ovs"] = agent_get("/ovs", timeout=10)["data"]
    except Exception as e:
        sa["ovs"] = {"error": str(e)[:160]}
    try:
        sa["subscriptions"] = services.stats()
    except Exception:
        sa["subscriptions"] = {"total": 0}
    out["saas"] = sa

    try:
        samples = store.get_samples([
            "host_cpu", "host_mem", "host_disk_root", "host_disk_data", "host_swap",
            "mariadb_conn", "mariadb_qps", "mariadb_slow", "mariadb_bp",
            "rmq_queues", "rmq_messages", "rmq_ready", "rmq_unacked",
            "mc_hit_rate", "mc_usage", "mc_items",
        ], minutes)
        out["trend"] = {k: v for k, v in samples.items() if not k.startswith("host_") or k in (
            "host_cpu", "host_mem", "host_disk_root", "host_disk_data", "host_swap")}
    except Exception as e:
        out["trend"] = {}
        out["trend_error"] = str(e)[:160]
    return out


@route("GET", "/api/monitor/external")
def monitor_external(ctx):
    """外部接入监控：外部物理主机（排除平台默认主机）与外部服务订阅连通性探测。"""
    rng = ctx["query"].get("range", ["1h"])[0]
    minutes = {"1h": 60, "6h": 360, "24h": 1440}.get(rng, 60)
    out = {
        "range": rng, "generated_at": now_str(),
        "hosts": [], "host_summary": {}, "host_trends": {},
        "services": [], "service_summary": {},
    }

    def _hosts_job():
        return hosts.overview_external_payload(timeout=4)

    def _services_job():
        return services.monitor_payload(timeout=3)

    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = ex.submit(_hosts_job)
        fs = ex.submit(_services_job)
        try:
            hp = fh.result() or {}
            out["hosts"] = hp.get("rows") or []
            out["host_summary"] = hp.get("summary") or {}
            out["platform_host_count"] = hp.get("platform_count", 0)
            ids = [h.get("id") for h in out["hosts"] if h.get("id")]
            metrics = []
            for hid in ids:
                for suffix in ("cpu", "mem", "disk"):
                    metrics.append("host_%s_%s" % (hid, suffix))
            if metrics:
                samples = store.get_samples(metrics, minutes)
                out["host_trends"] = {
                    str(hid): {
                        "cpu": samples.get("host_%s_cpu" % hid, []),
                        "mem": samples.get("host_%s_mem" % hid, []),
                        "disk": samples.get("host_%s_disk" % hid, []),
                    } for hid in ids
                }
        except Exception as e:
            out["hosts_error"] = str(e)[:200]
        try:
            sp = fs.result() or {}
            out["services"] = sp.get("rows") or []
            out["service_summary"] = sp.get("summary") or {}
        except Exception as e:
            out["services_error"] = str(e)[:200]
    return out


@route("GET", "/api/monitor/metrics")
def monitor_metrics_get(ctx):
    metrics, custom = settings.monitor_metrics()
    return {"metrics": metrics, "custom": custom, "defaults": settings.DEFAULT_METRICS}


@route("PUT", "/api/monitor/metrics")
def monitor_metrics_set(ctx):
    b = ctx["body"]
    items = b.get("metrics")
    if b.get("reset"):
        items = []
    if not isinstance(items, list):
        raise ApiError("metrics 需为数组")
    if len(items) > 24:
        raise ApiError("监控指标最多 24 个")
    try:
        clean = settings.set_monitor_metrics(items, ctx["user"])
    except ValueError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "保存监控指标配置", "monitor", "共 %d 项%s" % (len(clean), "（恢复默认）" if not clean else ""))
    metrics, custom = settings.monitor_metrics()
    return {"metrics": metrics, "custom": custom}


# ==================== 系统配置 ====================
def _mask_value(key, val):
    if key in settings.SECRET_KEYS and val:
        return "******"
    return val


@route("GET", "/api/settings")
def api_settings_get(ctx):
    groups = []
    seen = []
    for key, meta in settings.META.items():
        if meta["group"] not in seen:
            seen.append(meta["group"])
    defaults = settings._defaults()
    for g in seen:
        items = []
        for key, meta in settings.META.items():
            if meta["group"] != g:
                continue
            val = settings.get(key, fresh=True)
            is_secret = key in settings.SECRET_KEYS
            items.append({
                "key": key, "label": meta["label"], "secret": is_secret,
                "value": _mask_value(key, val),
                "is_set": settings.is_set(key),
                "default": "******" if is_secret and defaults.get(key) else ("" if is_secret else (defaults.get(key) or "")),
                "default_set": bool(defaults.get(key)),
            })
        groups.append({"group": g, "items": items})
    rules, custom = settings.alert_rules(), settings.is_set("alert_rules")
    metrics, metrics_custom = settings.monitor_metrics()
    return {"groups": groups, "platform": {"sound": settings.get("alert_sound", fresh=True) == "1",
                                           "theme": settings.get("theme", fresh=True) or "dark"},
            "alert_rules": rules, "alert_rules_count": len(rules), "alert_rules_custom": custom,
            "metrics_count": len(metrics), "metrics_custom": metrics_custom,
            "db_backend": store.backend(), "db_backend_default": settings.get_default("db_backend")}


@route("PUT", "/api/settings")
def api_settings_put(ctx):
    b = ctx["body"]
    values = b.get("settings") if isinstance(b.get("settings"), dict) else {}
    # 兼容简单扁平 dict（{"os_auth_url": "..."}）
    if not values and b:
        values = {k: v for k, v in b.items() if k in settings.META}
    changed = []
    to_set = {}
    for k, v in values.items():
        if k not in settings.META:
            continue
        if k == "db_backend":
            # 存储后端只能通过专用切换接口（需数据迁移与连接测试）
            continue
        if k in settings.SECRET_KEYS and (v == "******" or v is None or v == ""):
            continue  # 掩码/空值表示保持原值
        sv = str(v)
        if k == "alert_sound":
            sv = "1" if sv in ("1", "true", "True", "on") else "0"
        if k == "theme" and sv not in ("dark", "light"):
            raise ApiError("主题只能是 dark 或 light")
        if k == "agent_token" and not sv.strip():
            raise ApiError("Agent Token 不能为空")
        if not settings.is_set(k) and sv == settings.get_default(k):
            continue  # 与默认值相同则不必写入 settings 表
        to_set[k] = sv
        changed.append(k)
    if to_set:
        settings.set_many(to_set, ctx["user"])
        if "openstack" in [m.get("group", "") for k in to_set for m in [settings.META[k]]]:
            os_client.flush()
        store.audit(ctx["user"], "修改系统配置", "settings", ", ".join(sorted(to_set.keys())))
    return {"ok": True, "updated": sorted(to_set.keys())}


@route("POST", "/api/settings/reset")
def api_settings_reset(ctx):
    """恢复某项配置为环境变量默认值（删除 settings 表中的显式配置）"""
    keys = ctx["body"].get("keys") or []
    if not isinstance(keys, list):
        raise ApiError("keys 需为数组")
    done = []
    for k in keys:
        if k in settings.META and k != "db_backend":
            store.local_execute("DELETE FROM settings WHERE key=?", (k,))
            done.append(k)
    settings.invalidate()
    if any(k.startswith("os_") for k in done):
        os_client.flush()
    store.audit(ctx["user"], "重置系统配置", "settings", ", ".join(done))
    return {"ok": True, "reset": done}


@route("POST", "/api/settings/test")
def api_settings_test(ctx):
    """按组件测试连通性：openstack / monitor / rabbitmq / agent；不传 component 测试全部（使用已保存配置）"""
    comp = str(ctx["body"].get("component", "") or "").strip().lower()
    # 允许传入尚未保存的候选值（表单直接测试）
    cand = ctx["body"].get("values") if isinstance(ctx["body"].get("values"), dict) else {}
    for k, v in (cand or {}).items():
        if k in settings.META and not (k in settings.SECRET_KEYS and v in ("******", "", None)):
            settings.set_many({k: v}, ctx["user"]) if k != "db_backend" else None
    if cand and any(k.startswith("os_") for k in cand):
        os_client.flush()
    targets = [comp] if comp in ("openstack", "monitor", "rabbitmq", "agent") else ["openstack", "monitor", "rabbitmq", "agent"]
    results = {}
    for t in targets:
        t0 = time.time()
        try:
            if t == "openstack":
                c = os_client._auth(None)
                results[t] = {"ok": True, "detail": "Keystone 认证成功，项目 %s，服务目录 %d 项" % (c.get("project_id", "")[:8], len(c.get("catalog", [])))}
            elif t == "monitor":
                prom = settings.get("prom_url", fresh=True).rstrip("/")
                am = settings.get("am_url", fresh=True).rstrip("/")
                r = http_json(prom + "/-/healthy", raw=True, timeout=8) or ""
                r2 = http_json(am + "/-/healthy", raw=True, timeout=8) or ""
                results[t] = {"ok": True, "detail": "Prometheus: %s；Alertmanager: %s" % (str(r).strip()[:40], str(r2).strip()[:40])}
            elif t == "rabbitmq":
                d = _rmq("GET", "/api/overview") or {}
                results[t] = {"ok": True, "detail": "RabbitMQ %s，队列 %d 个" % (d.get("rabbitmq_version", ""), d.get("object_totals", {}).get("queues", 0))}
            elif t == "agent":
                d = agent_get("/health")["data"]
                results[t] = {"ok": True, "detail": "Agent 正常，时间 %s" % d.get("time", "")}
        except Exception as e:
            msg = str(e)[:220]
            if isinstance(e, HttpError):
                msg = "HTTP %s %s" % (e.status, str(e.body)[:160])
            results[t] = {"ok": False, "detail": msg}
        results[t]["ms"] = int((time.time() - t0) * 1000)
    return {"results": results}


# ==================== 通用配置中心（可移植）====================
@route("GET", "/api/config/branding")
def api_config_branding(ctx):
    return config_center.branding()


@route("GET", "/api/config/schema")
def api_config_schema(ctx):
    return config_center.get_all()


@route("PUT", "/api/config/values")
def api_config_values(ctx):
    try:
        return config_center.set_values(ctx["body"].get("values", ctx["body"]), ctx["user"])
    except ValueError as e:
        raise ApiError(str(e))


@route("GET", "/api/config/templates")
def api_config_templates(ctx):
    return [{"key": k, "name": v["name"], "desc": v["desc"]} for k, v in config_center.TEMPLATES.items()]


@route("POST", "/api/config/templates/(?P<tpl>[a-z-]+)/apply")
def api_config_template_apply(ctx, tpl):
    try:
        return config_center.apply_template(tpl, ctx["user"])
    except ValueError as e:
        raise ApiError(str(e))


@route("GET", "/api/config/export")
def api_config_export(ctx):
    inc = ctx["query"].get("secrets", ["0"])[0] in ("1", "true", "True")
    fmt = ctx["query"].get("format", ["json"])[0]
    if fmt == "yaml":
        data = config_center.export_yaml(include_secrets=inc)
        return {"__bytes__": ("text/yaml; charset=utf-8", data.encode("utf-8"), "cloudops-config.yaml")}
    return config_center.export_config(include_secrets=inc)


@route("POST", "/api/config/import")
def api_config_import(ctx):
    b = ctx["body"]
    text = b.get("content")
    fmt = b.get("format", "auto")
    try:
        doc = config_center.parse_config_text(text, fmt) if isinstance(text, str) else text
        return config_center.import_config(doc, ctx["user"])
    except ValueError as e:
        raise ApiError(str(e))
    except Exception as e:
        raise ApiError("配置解析失败：%s" % str(e)[:200])


@route("GET", "/api/config/test")
def api_config_test_all(ctx):
    return config_center.test_all()


@route("GET", "/api/config/test/(?P<group>[a-z]+)")
def api_config_test_group(ctx, group):
    return config_center.test_group(group)


# ==================== 监控：自定义告警规则 ====================
def _sync_prom_rules(rules):
    """写规则文件到 Prometheus 规则目录（通过 Agent 同步并热加载），返回同步结果 dict"""
    out = {"file": "", "promtool_error": "", "prometheus": None, "error": ""}
    try:
        path, err = settings.write_rules_file(rules)
        out["file"] = path
        out["promtool_error"] = err or ""
    except Exception as e:
        out["error"] = "写入规则文件失败: %s" % str(e)[:200]
        return out
    try:
        raw = None
        try:
            with open(out["file"], "r", encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            raw = None
        res = _agent_post("/prometheus/rules-sync", {"rules": rules, "raw": raw}, timeout=30)["data"]
        out["prometheus"] = res
    except Exception as e:
        out["error"] = "同步到 Prometheus 失败: %s" % str(e)[:240]
    return out


@route("GET", "/api/monitor/alert-rules")
def monitor_alert_rules_get(ctx):
    rules = settings.alert_rules()
    return {"rules": rules, "custom": settings.is_set("alert_rules"), "file": os.path.join(settings.rule_files_dir(), "cloudops-rules.yml")}


@route("PUT", "/api/monitor/alert-rules")
def monitor_alert_rules_put(ctx):
    b = ctx["body"]
    rules = b.get("rules")
    if b.get("reset"):
        rules = []
    if not isinstance(rules, list):
        raise ApiError("rules 需为数组")
    if len(rules) > 60:
        raise ApiError("自定义告警规则最多 60 条")
    try:
        clean = settings.set_alert_rules(rules, ctx["user"])
    except ValueError as e:
        raise ApiError(str(e))
    sync = _sync_prom_rules(clean)
    store.audit(ctx["user"], "保存告警规则", "monitor", "共 %d 条；%s" % (len(clean), "已热加载" if (sync.get("prometheus") or {}).get("reloaded") else (sync.get("error") or "仅保存到文件")))
    return {"rules": clean, "custom": settings.is_set("alert_rules"), "sync": sync}


# ==================== 告警管理 ====================
@route("GET", "/api/alerts")
def alerts_all(ctx):
    out = {}
    try:
        out["alerts"] = prom_client.am_alerts()
    except Exception as e:
        out["alerts"] = []
        out["alerts_error"] = str(e)[:200]
    try:
        out["silences"] = prom_client.am_silences()
    except Exception as e:
        out["silences"] = []
    try:
        out["rules"] = prom_client.rules()
    except Exception as e:
        out["rules"] = []
    out["history"] = store.query("SELECT * FROM alert_history ORDER BY last_seen DESC LIMIT 60")
    return out


@route("POST", "/api/alerts/silences")
def alert_create_silence(ctx):
    b = ctx["body"]
    alertname = str(b.get("alertname", "")).strip()
    if not alertname:
        raise ApiError("缺少告警名称")
    duration = int(b.get("duration", 3600))
    comment = str(b.get("comment", "CloudOps 平台静默"))
    matchers = [{"name": "alertname", "value": alertname, "isRegex": False}]
    instance = str(b.get("instance", "")).strip()
    if instance:
        matchers.append({"name": "instance", "value": instance, "isRegex": False})
    sid = prom_client.am_create_silence(matchers, duration, comment, ctx["user"])
    if isinstance(sid, dict):
        sid = sid.get("silenceID", "") or sid.get("id", "")
    store.audit(ctx["user"], "创建告警静默", alertname, "时长 %ss，备注 %s" % (duration, comment))
    return {"id": sid, "matchers": matchers}


@route("DELETE", "/api/alerts/silences/(?P<sid>[^/]+)")
def alert_delete_silence(ctx, sid):
    prom_client.am_delete_silence(sid)
    store.audit(ctx["user"], "删除告警静默", sid, "")
    return {"ok": True}


# ==================== 流水线 ====================
@route("GET", "/api/pipelines")
def api_pipelines(ctx):
    return pipelines.list_pipelines()


@route("POST", "/api/pipelines")
def api_pipeline_create(ctx):
    try:
        p = pipelines.create_pipeline(ctx["body"])
    except ValueError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "创建流水线", p["name"], "type=%s app_type=%s app=%s bundle=%s image=%s" % (
        p["type"], p.get("app_type", ""), p["app"], p.get("bundle", ""), p["image"]))
    return p


@route("PUT", "/api/pipelines/(?P<pid>\\d+)")
def api_pipeline_update(ctx, pid):
    try:
        p = pipelines.update_pipeline(int(pid), ctx["body"])
    except ValueError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "修改流水线", p["name"], "")
    return p


@route("DELETE", "/api/pipelines/(?P<pid>\\d+)")
def api_pipeline_delete(ctx, pid):
    p = pipelines.get_pipeline(int(pid))
    pipelines.delete_pipeline(int(pid))
    store.audit(ctx["user"], "删除流水线", p["name"] if p else pid, "")
    return {"ok": True}


@route("POST", "/api/pipelines/(?P<pid>\\d+)/run")
def api_pipeline_run(ctx, pid):
    p = pipelines.get_pipeline(int(pid))
    if not p:
        raise ApiError("流水线不存在")
    try:
        run_id = pipelines.run_pipeline(int(pid), "manual", ctx["user"], params=ctx["body"] or {})
    except ValueError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "执行流水线", p["name"], "run_id=%s" % run_id)
    return {"run_id": run_id}


@route("GET", "/api/pipelines/meta")
def api_pipeline_meta(ctx):
    """流水线表单可选项：模式、步骤动作类型说明"""
    return {
        "app_types": [
            {"value": "deploy", "label": "Deployment（无状态应用）"},
            {"value": "sts", "label": "StatefulSet（有状态应用）"},
            {"value": "custom", "label": "自定义 YAML 清单 / 部署包"},
        ],
        "step_actions": [
            {"value": "apply_bundle", "label": "应用部署包", "hint": "渲染并 apply 部署包内的全部 K8s 资源（bundle 字段）"},
            {"value": "apply_yaml", "label": "应用 YAML 清单", "hint": "直接 apply 内联 yaml 文本（或 @包名:子路径 引用包内文件）"},
            {"value": "deploy", "label": "应用 Deployment", "hint": "镜像/副本/端口/env"},
            {"value": "statefulset", "label": "应用 StatefulSet", "hint": "镜像/副本/端口/env，同时可搭配 service 步骤"},
            {"value": "service", "label": "应用 Service", "hint": "port / target_port / service_type / node_port"},
            {"value": "scale", "label": "调整副本数", "hint": "replicas；kind 默认按 app_type"},
            {"value": "image", "label": "更新镜像", "hint": "image；kind 默认按 app_type"},
            {"value": "rollout", "label": "等待就绪", "hint": "kind(auto/Deployment/StatefulSet)，timeout 秒"},
            {"value": "health", "label": "健康检查", "hint": "检查同名 Service 后端 Endpoints"},
            {"value": "version", "label": "记录版本", "hint": "写入发布版本历史"},
            {"value": "rollback", "label": "回滚", "hint": "revision（Deployment 历史修订号）或 image"},
            {"value": "wait", "label": "等待", "hint": "seconds 秒（最大 60）"},
        ],
    }


@route("GET", "/api/pipelines/runs")
def api_pipeline_runs(ctx):
    pid = ctx["query"].get("pipeline_id", [""])[0]
    limit = int(ctx["query"].get("limit", ["50"])[0])
    return pipelines.list_runs(int(pid) if pid else None, limit)


@route("GET", "/api/pipelines/runs/(?P<rid>\\d+)")
def api_pipeline_run_detail(ctx, rid):
    run = pipelines.get_run(int(rid))
    if not run:
        raise ApiError("运行记录不存在")
    return run


def _audit_filters(ctx):
    q = ctx["query"]
    g = lambda k, d="": q.get(k, [d])[0]
    return dict(user=g("user"), action=g("action"), target=g("target"), keyword=g("keyword"),
                since=g("since"), until=g("until"))


@route("GET", "/api/audit")
def api_audit(ctx):
    # 兼容旧调用：无过滤参数时直接返回行数组；带过滤参数时返回 {rows,...}
    q = ctx["query"]
    f = _audit_filters(ctx)
    has_filter = any(f.values())
    if not has_filter and "limit" in q and "offset" not in q:
        limit = int(q.get("limit", ["50"])[0])
        return store.query("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,))
    limit = int(q.get("limit", ["200"])[0])
    offset = int(q.get("offset", ["0"])[0])
    return audit_center.query(limit=limit, offset=offset, order=q.get("order", ["desc"])[0], **f)


@route("GET", "/api/audit/stats")
def api_audit_stats(ctx):
    return audit_center.stats(**_audit_filters(ctx))


@route("GET", "/api/audit/facets")
def api_audit_facets(ctx):
    return {"users": audit_center.users(), "actions": audit_center.actions()}


@route("GET", "/api/audit/export")
def api_audit_export(ctx):
    return audit_center.export_csv(**_audit_filters(ctx))


# ==================== 服务订阅 ====================
@route("GET", "/api/services/catalog")
def api_services_catalog(ctx):
    return services.catalog()


@route("GET", "/api/services/stats")
def api_services_stats(ctx):
    return services.stats()


@route("GET", "/api/services/instances")
def api_services_list(ctx):
    project = ctx["query"].get("project", [""])[0]
    typ = ctx["query"].get("type", [""])[0]
    return services.list_instances(project=project or None, type=typ or None)


@route("GET", "/api/services/instances/(?P<iid>\\d+)")
def api_services_get(ctx, iid):
    d = services.get_instance(int(iid))
    if not d:
        raise ApiError("服务实例不存在")
    return d


@route("POST", "/api/services/instances")
def api_services_create(ctx):
    return services.create_instance(ctx["body"], ctx["user"])


@route("PUT", "/api/services/instances/(?P<iid>\\d+)")
def api_services_update(ctx, iid):
    return services.update_instance(int(iid), ctx["body"], ctx["user"])


@route("DELETE", "/api/services/instances/(?P<iid>\\d+)")
def api_services_delete(ctx, iid):
    return services.delete_instance(int(iid), ctx["user"])


@route("POST", "/api/services/instances/(?P<iid>\\d+)/test")
def api_services_test(ctx, iid):
    return services.test_instance(int(iid), ctx["user"])


@route("POST", "/api/services/instances/(?P<iid>\\d+)/bind")
def api_services_bind(ctx, iid):
    return services.bind_project(int(iid), ctx["body"].get("project", ""), ctx["body"].get("alias", ""), ctx["user"])


@route("POST", "/api/services/instances/(?P<iid>\\d+)/unbind")
def api_services_unbind(ctx, iid):
    return services.unbind_project(int(iid), ctx["body"].get("project", ""), ctx["user"])


@route("POST", "/api/services/instances/(?P<iid>\\d+)/params/remove")
def api_services_unset_params(ctx, iid):
    keys = ctx["body"].get("keys") or []
    if not isinstance(keys, list):
        raise ApiError("keys 需为数组")
    return services.unset_params(int(iid), keys, ctx["user"])


@route("POST", "/api/services/instances/batch")
def api_services_batch(ctx):
    b = ctx["body"]
    return services.batch_action(b.get("ids") or [], b.get("action", ""), ctx["user"])


@route("GET", "/api/services/discover")
def api_services_discover(ctx):
    return service_discovery.discover()


@route("POST", "/api/services/discover/import")
def api_services_discover_import(ctx):
    b = ctx["body"]
    mode = b.get("mode", "skip")
    items = b.get("items")
    if not isinstance(items, list) or not items:
        keys = b.get("keys") or []
        if not isinstance(keys, list) or not keys:
            raise ApiError("请选择要导入的发现项")
        found = service_discovery.discover().get("items", [])
        want = set(str(k) for k in keys)
        items = [x for x in found if str(x.get("key")) in want]
        if not items:
            raise ApiError("所选发现项不存在或已失效，请重新扫描")
    return service_discovery.batch_import(items, ctx["user"], mode)


@route("POST", "/api/services/import")
def api_services_import(ctx):
    b = ctx["body"]
    mode = b.get("mode", "skip")
    if isinstance(b.get("items"), list):
        items = b["items"]
    elif str(b.get("text", "")).strip():
        items = service_discovery.parse_import_text(b.get("text"))
    else:
        raise ApiError("请提供待导入的 items 或 text 内容")
    return service_discovery.batch_import(items, ctx["user"], mode)


# ==================== 用户与角色（RBAC）====================
@route("GET", "/api/users")
def api_users_list(ctx):
    return iam.list_users()


@route("POST", "/api/users")
def api_users_create(ctx):
    return iam.create_user(ctx["body"], ctx["user"])


@route("PUT", "/api/users/(?P<uid>\\d+)")
def api_users_update(ctx, uid):
    return iam.update_user(int(uid), ctx["body"], ctx["user"])


@route("DELETE", "/api/users/(?P<uid>\\d+)")
def api_users_delete(ctx, uid):
    return iam.delete_user(int(uid), ctx["user"])


@route("GET", "/api/roles")
def api_roles_list(ctx):
    return {"roles": iam.list_roles(), "permissions": iam.permissions_catalog()}


@route("POST", "/api/roles")
def api_roles_create(ctx):
    return iam.create_role(ctx["body"], ctx["user"])


@route("PUT", "/api/roles/(?P<rid>\\d+)")
def api_roles_update(ctx, rid):
    return iam.update_role(int(rid), ctx["body"], ctx["user"])


@route("DELETE", "/api/roles/(?P<rid>\\d+)")
def api_roles_delete(ctx, rid):
    return iam.delete_role(int(rid), ctx["user"])


# ==================== 多租户项目空间 ====================
@route("GET", "/api/workspaces/stats")
def api_ws_stats(ctx):
    return workspaces.stats()


@route("GET", "/api/workspaces")
def api_ws_list(ctx):
    return workspaces.list_workspaces()


@route("POST", "/api/workspaces")
def api_ws_create(ctx):
    return workspaces.create_workspace(ctx["body"], ctx["user"])


@route("PUT", "/api/workspaces/(?P<wid>\\d+)")
def api_ws_update(ctx, wid):
    return workspaces.update_workspace(int(wid), ctx["body"], ctx["user"])


@route("DELETE", "/api/workspaces/(?P<wid>\\d+)")
def api_ws_delete(ctx, wid):
    return workspaces.delete_workspace(int(wid), ctx["user"])


@route("GET", "/api/projects")
def api_proj_list(ctx):
    wid = ctx["query"].get("workspace_id", [""])[0]
    return workspaces.list_projects(int(wid) if wid else None)


@route("GET", "/api/projects/(?P<pid>\\d+)")
def api_proj_get(ctx, pid):
    p = workspaces.get_project(int(pid))
    if not p:
        raise ApiError("项目不存在")
    return p


@route("POST", "/api/projects")
def api_proj_create(ctx):
    return workspaces.create_project(ctx["body"], ctx["user"])


@route("PUT", "/api/projects/(?P<pid>\\d+)")
def api_proj_update(ctx, pid):
    return workspaces.update_project(int(pid), ctx["body"], ctx["user"])


@route("DELETE", "/api/projects/(?P<pid>\\d+)")
def api_proj_delete(ctx, pid):
    return workspaces.delete_project(int(pid), ctx["user"])


@route("POST", "/api/projects/(?P<pid>\\d+)/members")
def api_proj_member_add(ctx, pid):
    return workspaces.add_member(int(pid), ctx["body"], ctx["user"])


@route("PUT", "/api/projects/members/(?P<mid>\\d+)")
def api_proj_member_update(ctx, mid):
    return workspaces.update_member(int(mid), ctx["body"], ctx["user"])


@route("DELETE", "/api/projects/members/(?P<mid>\\d+)")
def api_proj_member_remove(ctx, mid):
    return workspaces.remove_member(int(mid), ctx["user"])


@route("POST", "/api/projects/(?P<pid>\\d+)/quota/apply")
def api_proj_quota_apply(ctx, pid):
    try:
        return workspaces.apply_quota(int(pid), ctx["user"])
    except Exception as e:
        raise ApiError("下发配额失败：%s" % str(e)[:300])


# ==================== 统一日志中心 ====================
@route("GET", "/api/logs/sources")
def api_log_sources(ctx):
    return logcenter.SOURCES


@route("GET", "/api/logs/targets")
def api_log_targets(ctx):
    return logcenter.container_targets()


@route("GET", "/api/logs/query")
def api_log_query(ctx):
    q = ctx["query"]
    def gv(k, d=""):
        return q.get(k, [d])[0]
    return logcenter.query(
        source=gv("source", "all"), keyword=gv("keyword"), level=gv("level", "all"),
        since=gv("since"), limit=int(gv("limit", "200")), ns=gv("ns"), pod=gv("pod"),
        container=gv("container"), db_type=gv("db_type", "error"), tail=int(gv("tail", "200")))


# ==================== 通知管理 ====================
@route("GET", "/api/notifications/catalog")
def api_notify_catalog(ctx):
    return notify.catalog()


@route("GET", "/api/notifications/stats")
def api_notify_stats(ctx):
    return notify.stats()


@route("GET", "/api/notifications/channels")
def api_notify_channels(ctx):
    return notify.list_channels()


@route("POST", "/api/notifications/channels")
def api_notify_channel_create(ctx):
    return notify.create_channel(ctx["body"], ctx["user"])


@route("PUT", "/api/notifications/channels/(?P<cid>\\d+)")
def api_notify_channel_update(ctx, cid):
    return notify.update_channel(int(cid), ctx["body"], ctx["user"])


@route("DELETE", "/api/notifications/channels/(?P<cid>\\d+)")
def api_notify_channel_delete(ctx, cid):
    return notify.delete_channel(int(cid), ctx["user"])


@route("POST", "/api/notifications/channels/(?P<cid>\\d+)/test")
def api_notify_channel_test(ctx, cid):
    return notify.test_channel(int(cid), ctx["user"])


@route("GET", "/api/notifications/rules")
def api_notify_rules(ctx):
    return notify.list_rules()


@route("POST", "/api/notifications/rules")
def api_notify_rule_create(ctx):
    return notify.create_rule(ctx["body"], ctx["user"])


@route("PUT", "/api/notifications/rules/(?P<rid>\\d+)")
def api_notify_rule_update(ctx, rid):
    return notify.update_rule(int(rid), ctx["body"], ctx["user"])


@route("DELETE", "/api/notifications/rules/(?P<rid>\\d+)")
def api_notify_rule_delete(ctx, rid):
    return notify.delete_rule(int(rid), ctx["user"])


@route("GET", "/api/notifications/history")
def api_notify_history(ctx):
    return notify.history(int(ctx["query"].get("limit", ["100"])[0]))


# ==================== 应用视角管理 ====================
@route("GET", "/api/applications")
def api_apps_list(ctx):
    return applications.list_applications(
        ns=ctx["query"].get("ns", [""])[0] or None,
        project=ctx["query"].get("project", [""])[0] or None)


@route("GET", "/api/applications/stats")
def api_apps_stats(ctx):
    return applications.stats()


@route("GET", "/api/applications/(?P<ns>[^/]+)/(?P<name>[^/]+)")
def api_apps_get(ctx, ns, name):
    a = applications.get_application(ns, name)
    if not a:
        raise ApiError("应用不存在")
    return a


# ==================== 应用商店 ====================
@route("GET", "/api/appstore/stats")
def api_appstore_stats(ctx):
    return appstore.stats()


def _appstore_page(ctx):
    """解析应用商店列表的分页参数；无 paged 标记时返回 None（兼容旧调用）。"""
    q = ctx["query"]
    if "paged" not in q:
        return None

    def _int(name, default):
        try:
            return int(q.get(name, [str(default)])[0])
        except (TypeError, ValueError):
            return default

    kw = q.get("keyword", [""])[0] or q.get("q", [""])[0]
    return dict(
        keyword=str(kw).strip(),
        limit=_int("limit", 12),
        offset=_int("offset", 0),
        paged=True,
    )


@route("GET", "/api/appstore/repos")
def api_appstore_repos(ctx):
    p = _appstore_page(ctx)
    return appstore.list_repos(**p) if p else appstore.list_repos()


@route("POST", "/api/appstore/repos")
def api_appstore_repo_add(ctx):
    try:
        r = appstore.add_repo(ctx["body"])
    except HttpError as e:
        raise ApiError(str(e))
    except Exception as e:
        raise ApiError("添加应用仓库失败：%s" % str(e)[:200])
    store.audit(ctx["user"], "添加应用仓库", str(ctx["body"].get("name", "")), str(ctx["body"].get("url", "")))
    return r


@route("DELETE", "/api/appstore/repos/(?P<rid>\\d+)")
def api_appstore_repo_delete(ctx, rid):
    appstore.delete_repo(int(rid))
    store.audit(ctx["user"], "删除应用仓库", rid, "")
    return {"ok": True}


@route("POST", "/api/appstore/repos/(?P<rid>\\d+)/refresh")
def api_appstore_repo_refresh(ctx, rid):
    try:
        r = appstore.refresh_repo(int(rid))
    except HttpError as e:
        raise ApiError(str(e))
    except Exception as e:
        raise ApiError("刷新仓库失败：%s" % str(e)[:200])
    store.audit(ctx["user"], "刷新应用仓库", rid, "charts=%s" % r.get("chart_count", 0))
    return r


@route("GET", "/api/appstore/repos/(?P<rid>\\d+)/charts")
def api_appstore_repo_charts(ctx, rid):
    p = _appstore_page(ctx)
    return appstore.get_repo_charts(int(rid), **p) if p else appstore.get_repo_charts(int(rid))


@route("GET", "/api/appstore/templates")
def api_appstore_templates(ctx):
    p = _appstore_page(ctx)
    return appstore.list_templates(**p) if p else appstore.list_templates()


@route("POST", "/api/appstore/templates")
def api_appstore_template_add(ctx):
    try:
        r = appstore.add_template(ctx["body"])
    except HttpError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "添加应用模板", str(ctx["body"].get("name", "")), "")
    return r


@route("DELETE", "/api/appstore/templates/(?P<tid>\\d+)")
def api_appstore_template_delete(ctx, tid):
    appstore.delete_template(int(tid))
    store.audit(ctx["user"], "删除应用模板", tid, "")
    return {"ok": True}


@route("GET", "/api/appstore/instances")
def api_appstore_instances(ctx):
    p = _appstore_page(ctx)
    return appstore.list_instances(**p) if p else appstore.list_instances()


@route("POST", "/api/appstore/instances")
def api_appstore_instance_deploy(ctx):
    try:
        r = appstore.deploy_instance(ctx["body"])
    except HttpError as e:
        raise ApiError(str(e))
    store.audit(ctx["user"], "发布应用商店实例", "%s/%s" % (ctx["body"].get("namespace", "default"), ctx["body"].get("name", "")),
                "chart=%s status=%s" % (ctx["body"].get("chart", ""), r.get("status", "")))
    return r


@route("DELETE", "/api/appstore/instances/(?P<iid>\\d+)")
def api_appstore_instance_delete(ctx, iid):
    appstore.delete_instance(int(iid))
    store.audit(ctx["user"], "删除应用实例", iid, "")
    return {"ok": True}


# ==================== 物理主机纳管 ====================
@route("GET", "/api/hosts")
def api_hosts_list(ctx):
    return hosts.list_payload()


@route("GET", "/api/hosts/meta")
def api_hosts_meta(ctx):
    return hosts.meta()


@route("GET", "/api/hosts/overview")
def api_hosts_overview(ctx):
    timeout = 5
    try:
        timeout = max(1, min(15, int(ctx["query"].get("timeout", ["5"])[0])))
    except Exception:
        pass
    return hosts.overview_payload(timeout=timeout)


@route("POST", "/api/hosts")
def api_hosts_add(ctx):
    return hosts.add_host(ctx["body"], ctx["user"])


@route("POST", "/api/hosts/batch")
def api_hosts_batch(ctx):
    b = ctx["body"]
    return hosts.batch_action(b.get("ids") or [], b.get("action", ""), ctx["user"])


@route("POST", "/api/hosts/import")
def api_hosts_import(ctx):
    b = ctx["body"]
    mode = b.get("mode", "skip")
    try:
        if isinstance(b.get("items"), list):
            items = b["items"]
        elif str(b.get("text", "")).strip():
            items = hosts.parse_import_text(b.get("text"))
        else:
            raise ApiError("请提供待导入的 items 或 text 内容")
        return hosts.batch_import(items, ctx["user"], mode)
    except ValueError as e:
        raise ApiError(str(e))


@route("POST", "/api/hosts/(?P<hid>\\d+)/test")
def api_hosts_test(ctx, hid):
    return hosts.test_host(int(hid), user=ctx["user"])


@route("GET", "/api/hosts/(?P<hid>\\d+)")
def api_hosts_detail(ctx, hid):
    return hosts.host_detail(int(hid))


@route("PUT", "/api/hosts/(?P<hid>\\d+)")
def api_hosts_update(ctx, hid):
    return hosts.update_host(int(hid), ctx["body"], ctx["user"])


@route("DELETE", "/api/hosts/(?P<hid>\\d+)")
def api_hosts_delete(ctx, hid):
    return hosts.delete_host(int(hid), ctx["user"])


# ==================== 多集群纳管 ====================
@route("GET", "/api/clusters")
def api_clusters_list(ctx):
    return {"rows": clusters.list_clusters(), "stats": clusters.stats()}


@route("GET", "/api/clusters/stats")
def api_clusters_stats(ctx):
    return clusters.stats()


@route("POST", "/api/clusters")
def api_clusters_add(ctx):
    r = clusters.add_cluster(ctx["body"])
    store.audit(ctx["user"], "添加集群", r.get("name", str(ctx["body"].get("name", ""))), "")
    return r


@route("PUT", "/api/clusters/(?P<cid>\\d+)")
def api_clusters_update(ctx, cid):
    r = clusters.update_cluster(int(cid), ctx["body"])
    store.audit(ctx["user"], "修改集群", str(cid), "")
    return r


@route("DELETE", "/api/clusters/(?P<cid>\\d+)")
def api_clusters_delete(ctx, cid):
    r = clusters.delete_cluster(int(cid))
    store.audit(ctx["user"], "删除集群", str(cid), "")
    return r


@route("POST", "/api/clusters/(?P<cid>\\d+)/test")
def api_clusters_test(ctx, cid):
    return clusters.test_cluster(int(cid))


@route("GET", "/api/clusters/(?P<cid>\\d+)")
def api_clusters_detail(ctx, cid):
    return clusters.cluster_detail(int(cid))


# ==================== DevOps / CI ====================
@route("GET", "/api/devops/stats")
def api_devops_stats(ctx):
    return devops.stats()


@route("GET", "/api/devops/repos")
def api_devops_repos(ctx):
    return devops.list_repos()


@route("POST", "/api/devops/repos")
def api_devops_repo_add(ctx):
    r = devops.add_repo(ctx["body"])
    store.audit(ctx["user"], "添加 SCM 仓库", r.get("name", ""), "")
    return r


@route("PUT", "/api/devops/repos/(?P<rid>\\d+)")
def api_devops_repo_update(ctx, rid):
    r = devops.update_repo(int(rid), ctx["body"])
    store.audit(ctx["user"], "修改 SCM 仓库", str(rid), "")
    return r


@route("DELETE", "/api/devops/repos/(?P<rid>\\d+)")
def api_devops_repo_delete(ctx, rid):
    r = devops.delete_repo(int(rid))
    store.audit(ctx["user"], "删除 SCM 仓库", str(rid), "")
    return r


@route("POST", "/api/devops/repos/(?P<rid>\\d+)/test")
def api_devops_repo_test(ctx, rid):
    return devops.test_repo(int(rid))


@route("GET", "/api/devops/builds")
def api_devops_builds(ctx):
    status = ctx["query"].get("status", [""])[0]
    limit = int(ctx["query"].get("limit", ["100"])[0])
    return devops.list_builds(limit=limit, status=status)


@route("GET", "/api/devops/builds/(?P<bid>\\d+)")
def api_devops_build_get(ctx, bid):
    d = devops.get_build(int(bid))
    if not d:
        raise ApiError("构建记录不存在")
    return d


@route("POST", "/api/devops/builds")
def api_devops_build_trigger(ctx):
    r = devops.trigger_build(ctx["body"], ctx["user"])
    store.audit(ctx["user"], "触发构建", str(r.get("id", "")), str(r.get("image", "")))
    return r


# ==================== HTTP 分发 ====================
class Handler(BaseHTTPRequestHandler):
    server_version = "CloudOps/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, payload):
        # handler 可直接返回 {"__file__": path} 或 {"__bytes__": (ctype, data, filename)} 自定义响应
        if isinstance(payload, dict) and "__file__" in payload:
            return self._send_download(payload["__file__"], payload.get("filename"))
        if isinstance(payload, dict) and "__bytes__" in payload:
            ctype, raw, filename = payload["__bytes__"]
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_download(self, path, filename=None):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        filename = filename or os.path.basename(path)
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/javascript", "application/json")) else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path  # 保留 %2F 等编码，由各 handler 自行 unquote 参数
            query = urllib.parse.parse_qs(parsed.query)
            if not path.startswith("/api/"):
                return self._static(path)
            body = {}
            raw_body = b""
            is_upload = (method == "POST" and path == "/api/bundles/upload")
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 0:
                if is_upload:
                    if length > bundles.MAX_BUNDLE_BYTES:
                        return self._send_json(413, {"code": 413, "msg": "部署包过大（最大 %d MB）" % (bundles.MAX_BUNDLE_BYTES // (1024 * 1024))})
                    raw_body = self.rfile.read(length)
                else:
                    raw = self.rfile.read(min(length, 4 * 1024 * 1024))
                    try:
                        body = json.loads(raw.decode("utf-8"))
                        if not isinstance(body, dict):
                            body = {}
                    except Exception:
                        body = {}
            # 认证
            token = ""
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                token = auth[7:].strip()
            user = None
            if path not in ("/api/login", "/api/health", "/api/config/branding"):
                user = store.check_session(token)
                if not user:
                    return self._send_json(401, {"code": 401, "msg": "未登录或登录已过期"})
            ctx = {"user": user, "token": token, "body": body, "query": query, "raw": raw_body,
                   "headers": self.headers, "client": self.client_address[0] if self.client_address else ""}
            # RBAC 权限校验：仅对已定义权限点的接口拦截
            required = iam.required_permission(path, method)
            if required and not iam.has_permission(user, required):
                return self._send_json(200, {"code": 1, "msg": "权限不足：需要「%s」权限" % required})
            for m, rx, fn in ROUTES:
                if m != method:
                    continue
                mt = rx.match(path)
                if mt:
                    data = fn(ctx, **mt.groupdict())
                    # 文件/字节下载指令：由 handler 直接输出文件，不包装 JSON
                    if isinstance(data, dict) and "__file__" in data:
                        return self._send_download(data["__file__"], data.get("filename"))
                    if isinstance(data, dict) and "__bytes__" in data:
                        ctype, raw, filename = data["__bytes__"]
                        self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    return self._send_json(200, {"code": 0, "data": data})
            return self._send_json(404, {"code": 404, "msg": "接口不存在: %s %s" % (method, path)})
        except ApiError as e:
            return self._send_json(e.http, {"code": 1, "msg": e.msg})
        except HttpError as e:
            return self._send_json(200, {"code": 1, "msg": "上游服务错误: %s" % str(e.body)[:300]})
        except ValueError as e:
            return self._send_json(200, {"code": 1, "msg": str(e)[:400]})
        except Exception as e:
            log("API error %s %s:\n%s" % (method, self.path, traceback.format_exc()[:1500]))
            return self._send_json(200, {"code": 1, "msg": "服务器内部错误: %s" % str(e)[:300]})

    def _static(self, path):
        if path in ("/", "/index.html"):
            return self._send_file(os.path.join(config.FRONTEND_DIR, "index.html"))
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        rel = path.lstrip("/")
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        full = os.path.normpath(os.path.join(config.FRONTEND_DIR, rel))
        if not full.startswith(os.path.normpath(config.FRONTEND_DIR)):
            return self.send_error(403)
        return self._send_file(full)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")


def main():
    store.query("SELECT 1")
    iam.init()
    settings.invalidate()
    try:
        # 启动时：按 settings 中的告警规则写一次规则文件（保持与 Prometheus 同步）
        if settings.is_set("alert_rules"):
            settings.write_rules_file(settings.alert_rules())
    except Exception as e:
        log("write rules on startup: %s" % str(e)[:200])
    log("storage backend=%s prom_rules_dir=%s" % (store.backend(), settings.rule_files_dir()))
    sampler.start()
    srv = ThreadingHTTPServer(("0.0.0.0", config.LISTEN_PORT), Handler)
    log("CloudOps platform listening on 0.0.0.0:%d" % config.LISTEN_PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
