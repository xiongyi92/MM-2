# -*- coding: utf-8 -*-
"""系统配置：组件地址/凭据、监控配置（指标与告警规则）、平台行为开关。
配置保存在 settings 表（存储在平台数据后端中），未配置项回退到 config.py 的环境变量默认值。
读取通过 get()/section()（30 秒 TTL 进程内缓存，写入时立即失效）。
"""
import json
import os
import re
import secrets
import subprocess
import threading
import time

import config
import store
from util import log, now_str

_LOCK = threading.RLock()
_cache = {}  # key -> (expire_ts, value)
_TTL = 30.0
_ensure_done = False


def _defaults():
    """环境变量默认值 -> 配置项"""
    return {
        "os_auth_url": config.OS_AUTH_URL,
        "os_username": config.OS_USERNAME,
        "os_password": config.OS_PASSWORD,
        "os_user_domain": config.OS_USER_DOMAIN,
        "os_project_domain": config.OS_PROJECT_DOMAIN,
        "os_project_name": config.OS_PROJECT_NAME,
        "prom_url": config.PROM_URL,
        "am_url": config.AM_URL,
        "rmq_url": config.RMQ_URL,
        "rmq_user": config.RMQ_USER,
        "rmq_pass": config.RMQ_PASS,
        "agent_url": config.AGENT_URL,
        "agent_token": config.AGENT_TOKEN,
        # 监控：指标列表 [{key,title,expr,unit,color,hint,pct}]，为空表示使用内置默认
        "monitor_metrics": "",
        # 监控：告警规则 [{name,expr,duration,severity,summary,description}]，写入 Prometheus 规则文件
        "alert_rules": "[]",
        # 数据存储后端：为空表示使用环境变量 DATA_BACKEND 默认值（sqlite）
        "db_backend": "",
        # 平台行为开关
        "alert_sound": "1",
        "theme": "dark",
    }


META = {
    "os_auth_url": {"label": "Keystone 认证地址", "group": "OpenStack（I 层）", "secret": False},
    "os_username": {"label": "用户名", "group": "OpenStack（I 层）", "secret": False},
    "os_password": {"label": "密码", "group": "OpenStack（I 层）", "secret": True},
    "os_user_domain": {"label": "用户域", "group": "OpenStack（I 层）", "secret": False},
    "os_project_domain": {"label": "项目域", "group": "OpenStack（I 层）", "secret": False},
    "os_project_name": {"label": "默认项目", "group": "OpenStack（I 层）", "secret": False},
    "prom_url": {"label": "Prometheus 地址", "group": "监控（Prometheus / Alertmanager）", "secret": False},
    "am_url": {"label": "Alertmanager 地址", "group": "监控（Prometheus / Alertmanager）", "secret": False},
    "rmq_url": {"label": "RabbitMQ 管理接口地址", "group": "中间件", "secret": False},
    "rmq_user": {"label": "RabbitMQ 用户", "group": "中间件", "secret": False},
    "rmq_pass": {"label": "RabbitMQ 密码", "group": "中间件", "secret": True},
    "agent_url": {"label": "主机 Agent 地址", "group": "主机 Agent", "secret": False},
    "agent_token": {"label": "Agent Token", "group": "主机 Agent", "secret": True},
    "db_backend": {"label": "平台数据存储后端", "group": "平台", "secret": False},
    "alert_sound": {"label": "默认开启告警提示音", "group": "平台", "secret": False},
    "theme": {"label": "默认主题", "group": "平台", "secret": False},
}

_SECTIONS = {
    "openstack": ["os_auth_url", "os_username", "os_password", "os_user_domain", "os_project_domain", "os_project_name"],
    "monitor": ["prom_url", "am_url"],
    "rabbitmq": ["rmq_url", "rmq_user", "rmq_pass"],
    "agent": ["agent_url", "agent_token"],
}

SECRET_KEYS = [k for k, m in META.items() if m["secret"]]

DB_BACKENDS = ("sqlite", "mariadb")


def _ensure():
    """确保 settings 表已创建（store 首次建表时会调用 _mark_ready，不会递归）"""
    global _ensure_done
    if _ensure_done:
        return
    with _LOCK:
        if _ensure_done:
            return
        try:
            store.local_query("SELECT key FROM settings LIMIT 1")
            _ensure_done = True
        except Exception as e:
            log("settings: init deferred: %s" % str(e)[:150])


def _mark_ready():
    global _ensure_done
    _ensure_done = True


def invalidate():
    with _LOCK:
        _cache.clear()


def get_default(key):
    if key == "db_backend":
        v = os.environ.get("DATA_BACKEND", "sqlite").strip().lower()
        return v if v in DB_BACKENDS else "sqlite"
    d = _defaults().get(key)
    return d if d is not None else ""


def get(key, default=None, fresh=False):
    if key not in _defaults():
        return default
    if not fresh:
        with _LOCK:
            c = _cache.get(key)
            if c and c[0] > time.time():
                return c[1]
    _ensure()
    val = None
    if _ensure_done:
        try:
            row = store.local_query("SELECT value FROM settings WHERE key=?", (key,))
            if row:
                val = row[0]["value"]
        except Exception:
            val = None
    if val is None or (val == "" and key not in ("monitor_metrics", "db_backend")):
        val = get_default(key)
        if val is None:
            val = default if default is not None else ""
    with _LOCK:
        _cache[key] = (time.time() + _TTL, val)
    return val


def section(name):
    return {k: get(k) for k in _SECTIONS[name]}


def set_many(values, user="system"):
    _ensure()
    keys = [k for k in values if k in _defaults()]
    for k in keys:
        v = values[k]
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        v = "" if v is None else str(v)
        store.local_execute("INSERT INTO settings(key,value,updated_at,updated_by) VALUES(?,?,?,?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                            (k, v, now_str(), user))
    invalidate()
    return keys


def is_set(key):
    """用户在平台里是否显式配置过（区别于环境变量默认值）"""
    _ensure()
    if not _ensure_done:
        return False
    try:
        row = store.local_query("SELECT value FROM settings WHERE key=?", (key,))
        return bool(row and row[0]["value"] not in (None, ""))
    except Exception:
        return False


# ---------------- 监控配置 ----------------
DEFAULT_METRICS = [
    {"key": "cpu", "title": "CPU 使用率", "expr": '100 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100', "unit": "%", "color": "#22d3ee", "hint": "node_exporter", "pct": True},
    {"key": "mem", "title": "内存使用率", "expr": "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100", "unit": "%", "color": "#3b82f6", "hint": "MemAvailable / MemTotal", "pct": True},
    {"key": "disk", "title": "根分区 / 磁盘使用率", "expr": 'max(100 - node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay|squashfs"} * 100)', "unit": "%", "color": "#a78bfa", "hint": "filesystem avail / size", "pct": True},
    {"key": "load1", "title": "系统负载 load1", "expr": "node_load1", "unit": "", "color": "#fbbf24", "hint": "1 分钟平均负载", "pct": False},
    {"key": "net_rx", "title": "网络接收吞吐", "expr": 'sum(rate(node_network_receive_bytes_total{device!="lo"}[2m])) * 8 / 1e6', "unit": " Mbps", "color": "#34d399", "hint": "rx", "pct": False},
    {"key": "net_tx", "title": "网络发送吞吐", "expr": 'sum(rate(node_network_transmit_bytes_total{device!="lo"}[2m])) * 8 / 1e6', "unit": " Mbps", "color": "#f472b6", "hint": "tx", "pct": False},
    {"key": "swap", "title": "Swap 使用率", "expr": "(1 - node_memory_SwapFree_bytes / node_memory_SwapTotal_bytes) * 100", "unit": "%", "color": "#f87171", "hint": "SwapFree / SwapTotal", "pct": True},
]

_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,31}$")
_COLORS = ["#22d3ee", "#3b82f6", "#a78bfa", "#fbbf24", "#34d399", "#f472b6", "#f87171", "#60a5fa", "#a3e635", "#fb923c"]


def _clean_metrics(items):
    out = []
    seen = set()
    for i, m in enumerate(items or []):
        if not isinstance(m, dict):
            raise ValueError("指标定义格式错误")
        key = str(m.get("key", "")).strip()
        title = str(m.get("title", "")).strip()
        expr = str(m.get("expr", "")).strip()
        if not _KEY_RE.match(key):
            raise ValueError("指标 key 需以字母开头，仅含字母数字下划线（最长 32）：%s" % key[:40])
        if key in seen:
            raise ValueError("指标 key 重复：%s" % key)
        if not title:
            raise ValueError("指标「%s」缺少名称" % key)
        if not expr or "\n" in expr or len(expr) > 1000:
            raise ValueError("指标「%s」的 PromQL 不能为空且不能多行" % key)
        seen.add(key)
        out.append({
            "key": key, "title": title[:60], "expr": expr,
            "unit": str(m.get("unit", ""))[:16],
            "color": str(m.get("color", "") or _COLORS[i % len(_COLORS)])[:16],
            "hint": str(m.get("hint", ""))[:80],
            "pct": bool(m.get("pct", False)),
        })
    return out


def monitor_metrics():
    """返回 (指标定义列表, 是否自定义)"""
    if is_set("monitor_metrics"):
        try:
            return _clean_metrics(json.loads(get("monitor_metrics"))), True
        except Exception:
            pass
    return [dict(m) for m in DEFAULT_METRICS], False


def set_monitor_metrics(items, user):
    if not items:
        set_many({"monitor_metrics": ""}, user)
        return []
    clean = _clean_metrics(items)
    set_many({"monitor_metrics": json.dumps(clean, ensure_ascii=False)}, user)
    return clean


def alert_rules():
    try:
        rows = json.loads(get("alert_rules") or "[]")
    except Exception:
        rows = []
    return rows if isinstance(rows, list) else []


def set_alert_rules(rules, user):
    clean = []
    seen = set()
    for r in rules or []:
        if not isinstance(r, dict):
            raise ValueError("规则格式错误")
        name = str(r.get("name", "")).strip()
        expr = str(r.get("expr", "")).strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{1,62}$", name):
            raise ValueError("告警名称需为字母数字下划线（2~63 位）：%s" % name[:40])
        if name in seen:
            raise ValueError("告警名称重复：%s" % name)
        if not expr or "\n" in expr or len(expr) > 1000:
            raise ValueError("告警规则「%s」的 PromQL 不能为空且不能多行" % name)
        seen.add(name)
        duration = str(r.get("duration", "5m")).strip() or "5m"
        if not re.match(r"^\d+(s|m|h)$", duration):
            raise ValueError("duration 需形如 30s / 5m / 1h：%s" % duration)
        sev = str(r.get("severity", "warning")).strip()
        if sev not in ("critical", "warning", "info"):
            raise ValueError("severity 只能是 critical / warning / info")
        clean.append({"name": name, "expr": expr, "duration": duration, "severity": sev,
                      "summary": str(r.get("summary", "")).strip()[:200],
                      "description": str(r.get("description", "")).strip()[:400]})
    set_many({"alert_rules": json.dumps(clean, ensure_ascii=False)}, user)
    return clean


# ---------------- Prometheus 规则文件 ----------------
def rule_files_dir():
    return config.PROM_RULE_DIR or os.path.join(config.DATA_DIR, "prom-rules")


def _yaml_str(s):
    return json.dumps(str(s).replace("\r", " ").replace("\n", " "), ensure_ascii=False)


def render_prom_rules(rules):
    """生成 Prometheus rule_files 兼容的 YAML"""
    lines = ["groups:", "- name: cloudops-custom", "  rules:"]
    if not rules:
        lines += [
            "  - alert: CloudOpsCustomRulePlaceholder",
            "    expr: vector(0) > 1",
            "    for: 5m",
            "    labels:",
            "      severity: info",
            "      cloudops_placeholder: \"true\"",
            "    annotations:",
            "      summary: \"CloudOps 自定义告警规则占位（无实际告警）\"",
        ]
        return "\n".join(lines) + "\n"
    for r in rules:
        lines.append("  - alert: %s" % r["name"])
        lines.append("    expr: %s" % _yaml_str(r["expr"]))
        lines.append("    for: %s" % r.get("duration", "5m"))
        lines.append("    labels:")
        lines.append("      severity: %s" % r.get("severity", "warning"))
        lines.append("      cloudops_custom: \"true\"")
        lines.append("    annotations:")
        lines.append("      summary: %s" % _yaml_str(r.get("summary") or r["name"]))
        if r.get("description"):
            lines.append("      description: %s" % _yaml_str(r["description"]))
    return "\n".join(lines) + "\n"


def write_rules_file(rules):
    """写规则文件并尝试用 promtool 校验（若可用）。返回 (path, error|None)"""
    d = rule_files_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "cloudops-rules.yml")
    content = render_prom_rules(rules)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    err = None
    pt = config.PROMTOOL_BIN
    if pt and os.path.exists(pt):
        try:
            p = subprocess.run([pt, "check", "rules", path], capture_output=True, text=True, timeout=20)
            if p.returncode != 0:
                err = (p.stderr or p.stdout or "promtool check failed").strip()[:800]
        except Exception as e:
            err = str(e)[:200]
    return path, err


def gen_token(n=24):
    return secrets.token_hex(n)
