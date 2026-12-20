# -*- coding: utf-8 -*-
"""后台采样线程：S 层指标写入 SQLite、同步 Alertmanager 告警历史"""
import base64
import threading
import time
import traceback

import agent_client
import config
import k8s_client
import notify
import prom_client
import settings
import store
from util import http_json, log, now_ts

# 已通知过的告警指纹（避免每轮采样重复发送）
_notified_fps = set()
_Alert_INIT = False

SAMPLE_METRICS = [
    "host_cpu", "host_mem", "host_disk_root", "host_disk_data", "host_swap",
    "mariadb_conn", "mariadb_running", "mariadb_qps", "mariadb_slow", "mariadb_bp",
    "rmq_queues", "rmq_messages", "rmq_ready", "rmq_unacked", "rmq_connections",
    "mc_items", "mc_conns", "mc_hit_rate", "mc_usage",
]


def _rmq_headers():
    tok = base64.b64encode(("%s:%s" % (settings.get("rmq_user"), settings.get("rmq_pass"))).encode()).decode()
    return {"Authorization": "Basic " + tok}


def sample_once():
    ts = now_ts()
    errors = []

    # 主机
    try:
        ov = agent_client.get("/host/overview")["data"]
        store.add_sample(ts, "host_cpu", ov["cpu_percent"])
        store.add_sample(ts, "host_mem", ov["mem"]["percent"])
        d = ov.get("disk", {})
        if "/" in d:
            store.add_sample(ts, "host_disk_root", d["/"]["percent"])
        if "/data" in d:
            store.add_sample(ts, "host_disk_data", d["/data"]["percent"])
        store.add_sample(ts, "host_swap", ov.get("swap", {}).get("percent", 0))
    except Exception as e:
        errors.append("host: %s" % e)

    # 多物理主机采样（按主机 ID 写入 host_{id}_cpu / mem / disk）
    try:
        import hosts
        for h in hosts.overview_all(timeout=4):
            if not (h.get("enabled") and h.get("online")):
                continue
            hid = h.get("id")
            if not hid:
                continue
            store.add_sample(ts, "host_%s_cpu" % hid, h.get("cpu_percent") or 0)
            store.add_sample(ts, "host_%s_mem" % hid, h.get("mem_percent") or 0)
            root = h.get("disk_root") or {}
            if root:
                store.add_sample(ts, "host_%s_disk" % hid, root.get("percent") or 0)
    except Exception as e:
        errors.append("hosts: %s" % e)

    # MariaDB
    try:
        md = agent_client.get("/mariadb/status")["data"]
        store.add_sample(ts, "mariadb_conn", md["threads_connected"])
        store.add_sample(ts, "mariadb_running", md["threads_running"])
        store.add_sample(ts, "mariadb_qps", md["qps"])
        store.add_sample(ts, "mariadb_slow", md["slow_queries"])
        store.add_sample(ts, "mariadb_bp", md["buffer_pool_used_pct"])
    except Exception as e:
        errors.append("mariadb: %s" % e)

    # RabbitMQ
    try:
        d = http_json(settings.get("rmq_url").rstrip("/") + "/api/overview", headers=_rmq_headers(), timeout=8) or {}
        ot = d.get("object_totals", {})
        qt = d.get("queue_totals", {})
        store.add_sample(ts, "rmq_queues", ot.get("queues", 0))
        store.add_sample(ts, "rmq_messages", qt.get("messages", 0))
        store.add_sample(ts, "rmq_ready", qt.get("messages_ready", 0))
        store.add_sample(ts, "rmq_unacked", qt.get("messages_unacknowledged", 0))
        store.add_sample(ts, "rmq_connections", ot.get("connections", 0))
    except Exception as e:
        errors.append("rabbitmq: %s" % e)

    # Memcached
    try:
        mc = agent_client.get("/memcached")["data"]
        store.add_sample(ts, "mc_items", mc["curr_items"])
        store.add_sample(ts, "mc_conns", mc["curr_connections"])
        store.add_sample(ts, "mc_hit_rate", mc["hit_rate"])
        store.add_sample(ts, "mc_usage", mc["usage_pct"])
    except Exception as e:
        errors.append("memcached: %s" % e)

    # 告警历史 + 通知
    try:
        alerts = prom_client.am_alerts()
        store.upsert_alert_history(alerts)
        global _Alert_INIT, _notified_fps
        firing = [a for a in alerts if str(a.get("status", "firing")).lower() == "firing"]
        cur = {a.get("fingerprint") or a.get("alertname") for a in firing}
        if not _Alert_INIT:
            # 首次采样建立基线，不重复通知启动前已有的告警
            _notified_fps = set(cur)
            _Alert_INIT = True
        else:
            fresh = [a for a in firing if (a.get("fingerprint") or a.get("alertname")) not in _notified_fps]
            for a in fresh[:20]:
                sev = a.get("severity", "warning")
                sev = sev if sev in ("critical", "warning", "info") else "warning"
                notify.fire("alert.firing", "告警触发：%s" % a.get("alertname"),
                            "%s\n实例：%s\n级别：%s" % (a.get("summary", ""), a.get("instance", ""), sev), sev)
            # 恢复的告警从集合移除，便于再次触发时通知
            _notified_fps = set(cur)
    except Exception as e:
        errors.append("alerts: %s" % e)

    # K8s 事件持久化（K8s 默认仅保留约 1 小时，需定期归档避免过期丢失）
    try:
        evs = k8s_client.get_k8s().events(limit=300)
        if evs:
            store.record_k8s_events(evs)
    except Exception as e:
        errors.append("k8s_events: %s" % e)

    if errors:
        log("sample errors: " + "; ".join(errors))
    return errors


def start():
    def loop():
        last_clean = 0
        while True:
            try:
                sample_once()
                if time.time() - last_clean > 3600:
                    store.cleanup_samples(config.SAMPLE_RETENTION_HOURS)
                    store.cleanup_k8s_events(config.K8S_EVENT_RETENTION_DAYS)
                    last_clean = time.time()
            except Exception:
                log("sampler loop error:\n" + traceback.format_exc()[:800])
            time.sleep(config.SAMPLE_INTERVAL)

    t = threading.Thread(target=loop, daemon=True, name="sampler")
    t.start()
    return t
