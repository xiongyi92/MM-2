# -*- coding: utf-8 -*-
"""统一日志中心：聚合 K8s 容器日志、平台审计日志、数据库日志、告警历史。

统一返回结构：[{time, source, level, message, meta}]
支持按来源/关键字/级别/时间范围过滤，限制条数，避免大响应。
"""
import re
import time
import urllib.parse

import store
from agent_client import get as agent_get
from k8s_client import get_k8s
from util import HttpError, log

SOURCES = [
    {"key": "container", "name": "容器日志", "icon": "⬢"},
    {"key": "audit", "name": "平台审计", "icon": "☰"},
    {"key": "database", "name": "数据库日志", "icon": "⛁"},
    {"key": "alert", "name": "告警历史", "icon": "⚠"},
]


def _parse_ts(s):
    """将字符串时间解析为 epoch 秒，失败返回 0"""
    if not s:
        return 0
    if isinstance(s, (int, float)):
        return float(s)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return time.mktime(time.strptime(str(s)[:26], fmt))
        except Exception:
            continue
    return 0


def _level_of(text):
    t = str(text).upper()
    if any(x in t for x in ("FATAL", "CRITICAL", "ERROR", "ERR ", "PANIC", "FAIL")):
        return "error"
    if any(x in t for x in ("WARN", "WARNING")):
        return "warning"
    if any(x in t for x in ("DEBUG", "TRACE")):
        return "debug"
    return "info"


def _filter_rows(rows, source, keyword, level, since, limit):
    out = []
    kw = (keyword or "").strip().lower()
    since_ts = _parse_ts(since) if since else 0
    for r in rows:
        t = str(r.get("time", ""))
        msg = str(r.get("message", ""))
        if kw and kw not in msg.lower() and kw not in t.lower():
            continue
        if level and level != "all" and r.get("level") != level:
            continue
        if since_ts and _parse_ts(t) and _parse_ts(t) < since_ts:
            continue
        r.setdefault("source", source)
        out.append(r)
    out.sort(key=lambda x: _parse_ts(x.get("time", "")), reverse=True)
    return out[:limit]


def _container_logs(ns, pod, container, tail, keyword, level, since, limit):
    rows = []
    try:
        k = get_k8s()
        pods = k.pods(ns)
        items = [p for p in pods if not pod or p.get("name") == pod]
        for p in items[:20]:
            pns, pname = p.get("namespace") or ns, p.get("name")
            containers = [c.get("name") for c in (p.get("containers") or [])] or [pname]
            for cname in containers:
                if container and cname != container:
                    continue
                path = "/api/v1/namespaces/%s/pods/%s/log?container=%s&tailLines=%d&timestamps=true" % (
                    urllib.parse.quote(pns), urllib.parse.quote(pname), urllib.parse.quote(cname), int(tail))
                try:
                    # K8s 日志接口返回纯文本，使用底层 _req 会尝试 json.loads，这里捕获后走原生
                    text = _raw_log(k, path)
                except Exception as e:
                    log("container log %s/%s/%s: %s" % (pns, pname, cname, str(e)[:150]))
                    continue
                for line in (text or "").splitlines():
                    if not line.strip():
                        continue
                    ts, msg = _split_k8s_log_line(line)
                    rows.append({"time": ts, "level": _level_of(msg), "message": msg[:2000],
                                 "meta": {"namespace": pns, "pod": pname, "container": cname}})
    except Exception as e:
        return []
    return _filter_rows(rows, "container", keyword, level, since, limit)


def _raw_log(k, path):
    """调用 K8s 客户端底层请求读取纯文本日志（绕过 json 解析）"""
    import ssl
    import urllib.request
    url = k.base + path
    headers = {"Accept": "text/plain"}
    if k.token:
        headers["Authorization"] = "Bearer " + k.token
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20, context=k.ssl_ctx) as r:
        return r.read().decode("utf-8", "replace")


def _split_k8s_log_line(line):
    """K8s timestamps=true 日志形如 2026-12-20T00:00:00.123456789Z message"""
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)\s+(.*)$", line)
    if m:
        return m.group(1).replace("T", " ")[:19], m.group(2)
    return "", line


def _audit_logs(keyword, level, since, limit):
    rows = []
    for r in store.query("SELECT ts,user,action,target,detail FROM audit_logs ORDER BY id DESC LIMIT ?", (min(limit * 3, 2000),)):
        msg = "[%s] %s %s %s" % (r["user"], r["action"], r["target"] or "", r["detail"] or "")
        rows.append({"time": r["ts"], "level": "info", "message": msg.strip()[:1000],
                     "meta": {"user": r["user"], "action": r["action"]}})
    return _filter_rows(rows, "audit", keyword, level, since, limit)


def _database_logs(typ, lines, keyword, level, since, limit):
    rows = []
    try:
        d = agent_get("/mariadb/logs?type=%s&lines=%s" % (urllib.parse.quote(typ or "error"), int(lines)), timeout=30)["data"]
        content = d.get("content") or d.get("data") or ""
        src = {"error": "MariaDB 错误日志", "slow": "MariaDB 慢查询日志", "general": "MariaDB 通用日志"}.get(typ, "MariaDB 日志")
        for line in str(content).splitlines():
            if not line.strip():
                continue
            rows.append({"time": "", "level": _level_of(line), "message": line[:2000],
                         "meta": {"type": src}})
    except Exception as e:
        log("db logs: %s" % str(e)[:150])
    return _filter_rows(rows, "database", keyword, level, since, limit)


def _alert_logs(keyword, level, since, limit):
    rows = []
    for r in store.query("SELECT * FROM alert_history ORDER BY last_seen DESC LIMIT ?", (min(limit * 2, 1000),)):
        sev = r["severity"] or "info"
        lvl = "error" if sev == "critical" else ("warning" if sev == "warning" else "info")
        rows.append({"time": r["last_seen"] or r["starts_at"], "level": lvl,
                     "message": "[%s] %s %s %s" % (sev, r["alertname"], r["instance"] or "", r["summary"] or ""),
                     "meta": {"alertname": r["alertname"], "status": r["status"], "severity": sev}})
    return _filter_rows(rows, "alert", keyword, level, since, limit)


def query(source="all", keyword="", level="all", since="", limit=200,
          ns="", pod="", container="", db_type="error", tail=200):
    limit = max(1, min(int(limit or 200), 1000))
    tail = max(20, min(int(tail or 200), 2000))
    out = []
    if source in ("all", "container"):
        out += _container_logs(ns, pod, container, tail, keyword, level, since, limit)
    if source in ("all", "audit"):
        out += _audit_logs(keyword, level, since, limit)
    if source in ("all", "database"):
        out += _database_logs(db_type, tail, keyword, level, since, limit)
    if source in ("all", "alert"):
        out += _alert_logs(keyword, level, since, limit)
    out.sort(key=lambda x: _parse_ts(x.get("time", "")), reverse=True)
    return {"rows": out[:limit], "total": len(out), "sources": SOURCES}


def container_targets():
    """返回可选的 namespace/pod/container 列表，供前端下拉"""
    try:
        pods = get_k8s().pods()
        items = []
        for p in pods[:200]:
            items.append({
                "namespace": p.get("namespace"), "pod": p.get("name"),
                "containers": [c.get("name") for c in (p.get("containers") or [])],
                "status": p.get("phase", ""),
            })
        return {"pods": items}
    except Exception as e:
        return {"pods": [], "error": str(e)[:200]}
