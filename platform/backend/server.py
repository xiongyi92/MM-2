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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
import pipelines
import prom_client
import sampler
import store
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
    tok = base64.b64encode(("%s:%s" % (config.RMQ_USER, config.RMQ_PASS)).encode()).decode()
    # 注意：RabbitMQ 的 purge 接口对 Accept: application/json 会返回 406，这里统一用 */*
    return http_json(config.RMQ_URL.rstrip("/") + path, method=method,
                     headers={"Authorization": "Basic " + tok, "Accept": "*/*"}, body=body, timeout=timeout)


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
    if b.get("username") != config.PLATFORM_USER or b.get("password") != config.PLATFORM_PASS:
        raise ApiError("用户名或密码错误")
    token = secrets.token_hex(24)
    store.create_session(token, config.PLATFORM_USER)
    store.audit(config.PLATFORM_USER, "登录平台", "platform", "登录成功")
    return {"token": token, "user": config.PLATFORM_USER}


@route("POST", "/api/logout")
def api_logout(ctx):
    store.delete_session(ctx["token"])
    return True


@route("GET", "/api/me")
def api_me(ctx):
    return {"user": ctx["user"]}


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
    if not name or not image_id or not flavor_id or not network_id:
        raise ApiError("名称、镜像、规格、网络均为必填项")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$", name):
        raise ApiError("虚拟机名称不合法")
    resp = os_client.create_server(project, name, image_id, flavor_id, network_id, str(b.get("key_name", "")).strip())
    store.audit(ctx["user"], "创建虚拟机", "%s/%s" % (project, name), "image=%s flavor=%s net=%s" % (image_id, flavor_id, network_id))
    srv = (resp or {}).get("server", {})
    return {"id": srv.get("id", ""), "name": srv.get("name", name)}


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


@route("GET", "/api/k8s/events")
def k8s_events(ctx):
    ns = ctx["query"].get("namespace", [""])[0] or None
    limit = int(ctx["query"].get("limit", ["80"])[0])
    return get_k8s().events(ns, limit)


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
    _rmq("PUT", path, {"durable": bool(b.get("durable", True)), "auto_delete": False, "arguments": {}})
    store.audit(ctx["user"], "创建 RabbitMQ 队列", "%s/%s" % (vhost, name), "")
    return {"ok": True}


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


# ==================== 性能监控 ====================
PROM_QUERIES = {
    "cpu": '100 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100',
    "mem": '(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100',
    "disk": 'max(100 - node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay|squashfs"} * 100)',
    "load1": 'node_load1',
    "net_rx": 'sum(rate(node_network_receive_bytes_total{device!="lo"}[2m])) * 8 / 1e6',
    "net_tx": 'sum(rate(node_network_transmit_bytes_total{device!="lo"}[2m])) * 8 / 1e6',
    "swap": '(1 - node_memory_SwapFree_bytes / node_memory_SwapTotal_bytes) * 100',
}


@route("GET", "/api/monitor/trend")
def monitor_trend(ctx):
    rng = ctx["query"].get("range", ["1h"])[0]
    conf = {"1h": (3600, "60s"), "6h": (21600, "300s"), "24h": (86400, "900s")}.get(rng, (3600, "60s"))
    end = time.time()
    start = end - conf[0]
    out = {"range": rng, "step": conf[1], "series": {}, "errors": {}}
    for k, expr in PROM_QUERIES.items():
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
    p = pipelines.create_pipeline(ctx["body"])
    store.audit(ctx["user"], "创建流水线", p["name"], "type=%s app=%s image=%s" % (p["type"], p["app"], p["image"]))
    return p


@route("PUT", "/api/pipelines/(?P<pid>\\d+)")
def api_pipeline_update(ctx, pid):
    p = pipelines.update_pipeline(int(pid), ctx["body"])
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
    run_id = pipelines.run_pipeline(int(pid), "manual", ctx["user"])
    store.audit(ctx["user"], "执行流水线", p["name"], "run_id=%s" % run_id)
    return {"run_id": run_id}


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


@route("GET", "/api/audit")
def api_audit(ctx):
    limit = int(ctx["query"].get("limit", ["50"])[0])
    return store.query("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,))


# ==================== HTTP 分发 ====================
class Handler(BaseHTTPRequestHandler):
    server_version = "CloudOps/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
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
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 0:
                raw = self.rfile.read(min(length, 2 * 1024 * 1024))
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
            if path not in ("/api/login", "/api/health"):
                user = store.check_session(token)
                if not user:
                    return self._send_json(401, {"code": 401, "msg": "未登录或登录已过期"})
            ctx = {"user": user, "token": token, "body": body, "query": query}
            for m, rx, fn in ROUTES:
                if m != method:
                    continue
                mt = rx.match(path)
                if mt:
                    data = fn(ctx, **mt.groupdict())
                    return self._send_json(200, {"code": 0, "data": data})
            return self._send_json(404, {"code": 404, "msg": "接口不存在: %s %s" % (method, path)})
        except ApiError as e:
            return self._send_json(e.http, {"code": 1, "msg": e.msg})
        except HttpError as e:
            return self._send_json(200, {"code": 1, "msg": "上游服务错误: %s" % str(e.body)[:300]})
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
    sampler.start()
    srv = ThreadingHTTPServer(("0.0.0.0", config.LISTEN_PORT), Handler)
    log("CloudOps platform listening on 0.0.0.0:%d" % config.LISTEN_PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
