# -*- coding: utf-8 -*-
"""物理主机纳管：多主机配置 / 批量导入 / 在线探测 / 主机详情监控。

主机信息保存在 hosts 表（SQLite / MariaDB 双后端），每台主机可独立配置
Agent 地址与 Token；agent_url / agent_token 留空时回退到系统配置的全局默认值。
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import agent_client
import settings
import store
from util import HttpError, log, now_str

DEFAULT_AGENT_PORT = 9199

ROLES = [
    {"key": "general", "label": "通用主机", "icon": "▥", "color": "#94a3b8"},
    {"key": "openstack-control", "label": "OpenStack 控制节点", "icon": "◈", "color": "#60a5fa"},
    {"key": "openstack-compute", "label": "OpenStack 计算节点", "icon": "▣", "color": "#22d3ee"},
    {"key": "k8s-node", "label": "Kubernetes 节点", "icon": "⬢", "color": "#a78bfa"},
    {"key": "database", "label": "数据库节点", "icon": "⛁", "color": "#34d399"},
    {"key": "middleware", "label": "中间件节点", "icon": "⚙", "color": "#f59e0b"},
    {"key": "storage", "label": "存储节点", "icon": "▤", "color": "#f472b6"},
    {"key": "network", "label": "网络节点", "icon": "⬡", "color": "#38bdf8"},
]

ENVS = [
    {"key": "production", "label": "生产", "color": "#f87171"},
    {"key": "staging", "label": "预发", "color": "#fbbf24"},
    {"key": "test", "label": "测试", "color": "#60a5fa"},
    {"key": "dev", "label": "开发", "color": "#34d399"},
    {"key": "lab", "label": "实验", "color": "#a78bfa"},
]

ROLE_ALIASES = {
    "通用": "general", "general": "general", "host": "general", "通用节点": "general",
    "控制节点": "openstack-control", "control": "openstack-control",
    "openstack控制节点": "openstack-control", "openstack_control": "openstack-control",
    "计算节点": "openstack-compute", "compute": "openstack-compute",
    "openstack计算节点": "openstack-compute", "openstack_compute": "openstack-compute",
    "k8s": "k8s-node", "k8s节点": "k8s-node", "k8s_node": "k8s-node", "node": "k8s-node",
    "数据库": "database", "数据库节点": "database", "db": "database", "mysql": "database", "mariadb": "database",
    "中间件": "middleware", "中间件节点": "middleware", "mq": "middleware", "middleware_node": "middleware",
    "存储": "storage", "存储节点": "storage", "storage_node": "storage", "分布式存储": "storage",
    "网络": "network", "网络节点": "network", "network_node": "network",
}

ENV_ALIASES = {
    "生产": "production", "prod": "production", "生产环境": "production",
    "预发": "staging", "stage": "staging", "预发布": "staging",
    "测试": "test", "测试环境": "test", "qa": "test",
    "开发": "dev", "开发环境": "dev", "development": "dev",
    "实验": "lab", "实验室": "lab", "实验环境": "lab", "sandbox": "lab",
}

FIELD_ALIASES = {
    "name": ("name", "名称", "主机名", "主机名称", "hostname", "alias"),
    "address": ("address", "ip", "host", "addr", "地址", "主机地址", "ip地址", "ip_address"),
    "agent_url": ("agent_url", "url", "agent", "agenturl", "agent地址", "接口地址"),
    "agent_token": ("agent_token", "token", "密钥", "令牌", "agenttoken"),
    "role": ("role", "角色", "类型", "用途", "type"),
    "env": ("env", "environment", "环境"),
    "description": ("description", "desc", "remark", "说明", "描述", "备注"),
    "enabled": ("enabled", "enable", "status", "状态", "启用", "active"),
    "port": ("port", "端口"),
}

_TRUE_VALUES = ("1", "true", "yes", "on", "active", "enabled", "启用", "在线", "是", "y")
_FALSE_VALUES = ("0", "false", "no", "off", "inactive", "disabled", "停用", "禁用", "否", "n", "maintenance")


def _mask(s):
    s = str(s or "")
    if not s:
        return ""
    if len(s) <= 8:
        return s[:2] + "***"
    return s[:4] + "***" + s[-4:]


def _num(v, default=0):
    try:
        return float(v) if v is not None else default
    except Exception:
        return default


def _round1(v):
    try:
        return round(float(v), 1)
    except Exception:
        return 0


def _err_text(e):
    if not isinstance(e, HttpError):
        return str(e)[:240]
    body = str(e.body or "")
    try:
        d = json.loads(body)
        if isinstance(d, dict) and d.get("msg"):
            return _err_text_unauth(str(d["msg"]))[:240]
    except Exception:
        pass
    return _err_text_unauth(body or str(e))[:240]


def _err_text_unauth(text):
    return "Agent Token 无效或未授权" if str(text or "").strip().lower() == "unauthorized" else str(text or "")


def _parse_bool(v, default=True):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if not s:
        return default
    if s in _FALSE_VALUES:
        return False
    if s in _TRUE_VALUES:
        return True
    return default


def _norm_role(v):
    s = str(v or "").strip()
    if not s:
        return "general"
    low = s.lower().replace(" ", "")
    return ROLE_ALIASES.get(low) or ROLE_ALIASES.get(s) or s[:64]


def _norm_env(v):
    s = str(v or "").strip()
    if not s:
        return "production"
    low = s.lower()
    return ENV_ALIASES.get(low) or ENV_ALIASES.get(s) or s[:64]


def _norm_url(url):
    url = str(url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    p = urllib.parse.urlparse(url)
    if not p.netloc:
        raise HttpError(400, "Agent 地址格式无效：%s" % url[:120])
    return url.rstrip("/")


def _host_from_url(url):
    try:
        return urllib.parse.urlparse(url).hostname or ""
    except Exception:
        return ""


def _clean_address(addr):
    s = str(addr or "").strip()
    if "://" in s:
        return _host_from_url(s)
    s = s.strip().split("/")[0].strip()
    if s.count(":") == 1 and not s.startswith("["):
        # 地址中携带端口时仅保留主机部分，端口由 Agent 地址表达
        host, port = s.rsplit(":", 1)
        if port.isdigit():
            return host
    return s


def meta():
    return {
        "roles": ROLES, "envs": ENVS,
        "default_agent_port": DEFAULT_AGENT_PORT,
        "agent_url_hint": "http://192.168.43.5:%d" % DEFAULT_AGENT_PORT,
    }


# ==================== 默认主机初始化 ====================
def _seeded():
    try:
        rows = store.local_query("SELECT value FROM settings WHERE key=?", ("_hosts_seeded",))
        return bool(rows and rows[0]["value"])
    except Exception:
        return False


def _mark_seeded():
    try:
        store.local_execute(
            "INSERT INTO settings(key,value,updated_at,updated_by) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            ("_hosts_seeded", "1", now_str(), "system"))
    except Exception as e:
        log("hosts: mark seeded failed: %s" % e)


def ensure_default_host():
    """首次使用时将系统默认 Agent 配置导入为一条可管理的主机记录。"""
    try:
        if _seeded():
            return
        if store.query_one("SELECT COUNT(*) AS c FROM hosts")["c"] > 0:
            _mark_seeded()
            return
        url = _norm_url(settings.get("agent_url"))
        if not url:
            return
        addr = _host_from_url(url) or url
        name = "默认主机"
        now = now_str()
        store.execute(
            "INSERT INTO hosts(name,address,agent_url,agent_token,role,env,description,enabled,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (name, addr, url, "", "general", "production",
             "由系统配置中的默认主机 Agent 自动生成；更多主机可在此新增或批量导入", 1, now, now))
        _mark_seeded()
    except Exception as e:
        log("hosts: seed default host failed: %s" % e)


# ==================== 行输出 / 校验 ====================
def _is_platform_host(row):
    try:
        target, _ = agent_client.resolve_target(row)
        global_url = _norm_url(settings.get("agent_url") or "")
        return bool(target and global_url and target.rstrip("/").lower() == global_url.rstrip("/").lower())
    except Exception:
        return False


def _row_out(row):
    url, token = agent_client.resolve_target(row)
    stored_url = str(row.get("agent_url") or "").strip()
    stored_token = str(row.get("agent_token") or "").strip()
    if stored_token:
        token_source = "custom"
    elif token:
        token_source = "global"
    else:
        token_source = "none"
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "address": row.get("address") or "",
        "agent_url": url,
        "agent_url_custom": bool(stored_url),
        "agent_token_masked": _mask(token),
        "token_source": token_source,
        "is_platform": _is_platform_host(row),
        "role": row.get("role") or "general",
        "env": row.get("env") or "production",
        "description": row.get("description") or "",
        "enabled": bool(row.get("enabled")),
        "last_status": row.get("last_status") or "",
        "last_error": row.get("last_error") or "",
        "last_seen": row.get("last_seen") or "",
        "last_hostname": row.get("last_hostname") or "",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
    }


def _normalize_fields(data, base=None):
    """合并 base 与 data，返回规范化后的字段字典（含 agent_token 原始值）。"""
    src = dict(base or {})
    for k in ("name", "address", "agent_url", "agent_token", "role", "env", "description", "enabled"):
        if k in data:
            src[k] = data[k]
    name = str(src.get("name") or "").strip()
    if len(name) > 128:
        raise HttpError(400, "主机名称过长（最多 128 字符）")
    address_raw = str(src.get("address") or "").strip()
    agent_url_raw = str(src.get("agent_url") or "").strip()
    # 兼容在地址栏直接粘贴 http://ip:port 或 ip:port
    if "://" in address_raw:
        if not agent_url_raw:
            agent_url_raw = address_raw
        address_raw = _clean_address(address_raw)
    elif address_raw and not agent_url_raw:
        if re.match(r"^[^:/]+:\d+$", address_raw):
            agent_url_raw = "http://" + address_raw
        else:
            port = data.get("port")
            agent_url_raw = "http://%s:%s" % (address_raw, port or DEFAULT_AGENT_PORT)
    address = _clean_address(address_raw)
    agent_url = _norm_url(agent_url_raw)
    if not address and agent_url:
        address = _host_from_url(agent_url)
    if not address and not agent_url:
        raise HttpError(400, "主机地址与 Agent 地址至少填写一项")
    if not name:
        name = address or _host_from_url(agent_url)
    if not name:
        raise HttpError(400, "主机名称不能为空")
    token = str(src.get("agent_token") or "").strip()
    if len(token) > 512:
        raise HttpError(400, "Agent Token 过长")
    role = _norm_role(src.get("role"))
    env = _norm_env(src.get("env"))
    description = str(src.get("description") or "").strip()[:500]
    enabled = _parse_bool(src.get("enabled"), True)
    return {
        "name": name, "address": address[:255], "agent_url": agent_url[:512],
        "agent_token": token, "role": role, "env": env,
        "description": description, "enabled": 1 if enabled else 0,
    }


def _ensure_unique(name, agent_url, exclude_id=None):
    rows = store.query("SELECT id,name,address,agent_url FROM hosts")
    low_name = name.strip().lower()
    for r in rows:
        if exclude_id is not None and int(r["id"]) == int(exclude_id):
            continue
        if str(r.get("name") or "").strip().lower() == low_name:
            raise HttpError(400, "主机名称已存在：%s" % name)
    if agent_url:
        low_url = agent_url.rstrip("/").lower()
        for r in rows:
            if exclude_id is not None and int(r["id"]) == int(exclude_id):
                continue
            if r.get("agent_url") and str(r["agent_url"]).rstrip("/").lower() == low_url:
                raise HttpError(400, "Agent 地址已存在：%s（主机 %s）" % (agent_url, r["name"]))


# ==================== CRUD ====================
def list_hosts():
    ensure_default_host()
    rows = store.query("SELECT * FROM hosts ORDER BY id")
    return [_row_out(r) for r in rows]


def get_host_raw(hid):
    ensure_default_host()
    rows = store.query("SELECT * FROM hosts WHERE id=?", (hid,))
    return dict(rows[0]) if rows else None


def get_host(hid):
    row = get_host_raw(hid)
    if not row:
        raise HttpError(404, "物理主机不存在")
    return _row_out(row)


def stats():
    rows = store.query("SELECT enabled FROM hosts")
    total = len(rows)
    enabled = sum(1 for r in rows if r.get("enabled"))
    return {"total": total, "enabled": enabled, "disabled": total - enabled}


def list_payload():
    rows = list_hosts()
    return {
        "rows": rows,
        "stats": {
            "total": len(rows),
            "enabled": sum(1 for r in rows if r["enabled"]),
            "disabled": sum(1 for r in rows if not r["enabled"]),
        },
        "meta": meta(),
        "generated_at": now_str(),
    }


def add_host(data, user="system"):
    if not isinstance(data, dict):
        raise HttpError(400, "请求数据格式错误")
    fields = _normalize_fields(data)
    _ensure_unique(fields["name"], fields["agent_url"])
    now = now_str()
    hid = store.execute(
        "INSERT INTO hosts(name,address,agent_url,agent_token,role,env,description,enabled,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (fields["name"], fields["address"], fields["agent_url"], fields["agent_token"],
         fields["role"], fields["env"], fields["description"], fields["enabled"], now, now))
    try:
        store.audit(user, "添加物理主机", fields["name"],
                    "%s · %s/%s · Agent %s" % (fields["address"], fields["role"], fields["env"], fields["agent_url"]))
    except Exception:
        pass
    return get_host(hid)


def update_host(hid, data, user="system"):
    raw = get_host_raw(hid)
    if not raw:
        raise HttpError(404, "物理主机不存在")
    if not isinstance(data, dict):
        raise HttpError(400, "请求数据格式错误")
    merged = {}
    for k in ("name", "address", "agent_url", "role", "env", "description", "enabled"):
        if k in data:
            merged[k] = data[k]
    if "agent_token" in data:
        tok = str(data.get("agent_token") or "").strip()
        if tok and tok != "******":
            merged["agent_token"] = tok
        elif data.get("clear_token"):
            merged["agent_token"] = ""
            merged["clear_token"] = True
    base = {k: raw.get(k) for k in ("name", "address", "agent_url", "agent_token", "role", "env", "description", "enabled")}
    if merged.pop("clear_token", False):
        base["agent_token"] = ""
    fields = _normalize_fields(merged, base)
    _ensure_unique(fields["name"], fields["agent_url"], exclude_id=hid)
    now = now_str()
    store.execute(
        "UPDATE hosts SET name=?,address=?,agent_url=?,agent_token=?,role=?,env=?,description=?,enabled=?,updated_at=? WHERE id=?",
        (fields["name"], fields["address"], fields["agent_url"], fields["agent_token"],
         fields["role"], fields["env"], fields["description"], fields["enabled"], now, hid))
    try:
        store.audit(user, "修改物理主机", fields["name"], "%s · %s/%s" % (fields["address"], fields["role"], fields["env"]))
    except Exception:
        pass
    return get_host(hid)


def delete_host(hid, user="system"):
    raw = get_host_raw(hid)
    if not raw:
        raise HttpError(404, "物理主机不存在")
    store.execute("DELETE FROM hosts WHERE id=?", (hid,))
    try:
        store.audit(user, "删除物理主机", raw.get("name") or str(hid), raw.get("address") or "")
    except Exception:
        pass
    return {"ok": True, "id": hid}


def batch_action(ids, action, user="system"):
    if not isinstance(ids, list) or not ids:
        raise HttpError(400, "请选择至少一台主机")
    if len(ids) > 200:
        raise HttpError(400, "单次最多操作 200 台主机")
    act = str(action or "").strip().lower()
    if act not in ("enable", "disable", "delete"):
        raise HttpError(400, "不支持的操作：%s" % action)
    results = []
    ok_count = 0
    for raw_id in ids:
        try:
            hid = int(raw_id)
        except Exception:
            results.append({"id": raw_id, "ok": False, "error": "无效的主机 ID"})
            continue
        try:
            row = get_host_raw(hid)
            if not row:
                raise HttpError(404, "主机不存在")
            if act == "delete":
                store.execute("DELETE FROM hosts WHERE id=?", (hid,))
            else:
                store.execute("UPDATE hosts SET enabled=?,updated_at=? WHERE id=?",
                              (1 if act == "enable" else 0, now_str(), hid))
            ok_count += 1
            results.append({"id": hid, "name": row.get("name") or "", "ok": True})
        except Exception as e:
            results.append({"id": raw_id, "ok": False, "error": str(e)[:160]})
    try:
        store.audit(user, "批量%s物理主机" % {"enable": "启用", "disable": "停用", "delete": "删除"}[act],
                    "物理主机", "成功 %d / 共 %d 台" % (ok_count, len(ids)))
    except Exception:
        pass
    return {"ok": ok_count, "failed": len(ids) - ok_count, "total": len(ids), "action": act, "results": results}


# ==================== Agent 探测 / 监控 ====================
def _persist_probe(row, online, err="", hostname=""):
    try:
        if online:
            now = now_str()
            store.execute("UPDATE hosts SET last_status=?,last_error=?,last_seen=?,last_hostname=? WHERE id=?",
                          ("online", "", now, hostname or "", row["id"]))
        else:
            store.execute("UPDATE hosts SET last_status=?,last_error=? WHERE id=?",
                          ("offline", (err or "")[:480], row["id"]))
    except Exception as e:
        log("hosts: persist probe failed: %s" % e)


def _build_online(row, d, latency_ms):
    d = d if isinstance(d, dict) else {}
    mem = d.get("mem") if isinstance(d.get("mem"), dict) else {}
    swap = d.get("swap") if isinstance(d.get("swap"), dict) else {}
    disk = d.get("disk") if isinstance(d.get("disk"), dict) else {}
    root = disk.get("/") if isinstance(disk.get("/"), dict) else {}
    load = d.get("load") if isinstance(d.get("load"), dict) else {}
    net = d.get("net") if isinstance(d.get("net"), dict) else {}
    now = now_str()
    target, token = agent_client.resolve_target(row)
    base = _row_out(row)
    base.update({
        "agent_url": target,
        "agent_token_masked": _mask(token),
        "enabled": bool(row.get("enabled")),
        "description": row.get("description") or "",
        "online": True,
        "disabled": not bool(row.get("enabled")),
        "error": "",
        "latency_ms": int(latency_ms),
        "hostname": d.get("hostname") or row.get("name") or "",
        "os": d.get("os") or "",
        "kernel": d.get("kernel") or "",
        "cpu_model": d.get("cpu_model") or "",
        "cpu_count": d.get("cpu_count") or 0,
        "cpu_percent": _round1(d.get("cpu_percent")),
        "load": load,
        "load1": _num(load.get("1", load.get("1m", 0))),
        "uptime_seconds": int(_num(d.get("uptime_seconds"))),
        "mem": {"total": _num(mem.get("total")), "used": _num(mem.get("used")),
                "available": _num(mem.get("available")), "percent": _round1(mem.get("percent"))},
        "mem_percent": _round1(mem.get("percent")),
        "swap": {"total": _num(swap.get("total")), "used": _num(swap.get("used")),
                 "percent": _round1(swap.get("percent"))},
        "swap_percent": _round1(swap.get("percent")),
        "disk": disk,
        "disk_root": {"total": _num(root.get("total")), "used": _num(root.get("used")),
                      "free": _num(root.get("free")), "percent": _round1(root.get("percent"))},
        "disk_root_percent": _round1(root.get("percent")),
        "net": {"rx_bytes": _num(net.get("rx_bytes")), "tx_bytes": _num(net.get("tx_bytes"))},
        "agent_time": d.get("time") or "",
        "checked_at": now,
        "last_status": "online",
        "last_error": "",
        "last_seen": now,
        "last_hostname": d.get("hostname") or "",
    })
    return base


def _build_offline(row, err, latency_ms=0, disabled=False):
    base = _row_out(row)
    base.update({
        "enabled": bool(row.get("enabled")),
        "online": False,
        "disabled": disabled or not bool(row.get("enabled")),
        "error": ("主机已停用" if (disabled or not bool(row.get("enabled"))) else (err or "连接失败"))[:240],
        "latency_ms": int(latency_ms),
        "hostname": row.get("last_hostname") or row.get("name") or "",
        "os": "", "kernel": "", "cpu_model": "", "cpu_count": 0,
        "cpu_percent": 0, "load": {}, "load1": 0, "uptime_seconds": 0,
        "mem": {}, "mem_percent": 0, "swap": {}, "swap_percent": 0,
        "disk": {}, "disk_root": {}, "disk_root_percent": 0,
        "net": {}, "agent_time": "",
        "checked_at": now_str(),
        "last_status": "disabled" if (disabled or not bool(row.get("enabled"))) else "offline",
        "last_error": "" if (disabled or not bool(row.get("enabled"))) else (err or "")[:480],
    })
    return base


def _probe_one(row, timeout=5):
    if not row.get("enabled"):
        return _build_offline(row, "主机已停用", 0, disabled=True)
    t0 = time.time()
    try:
        d = agent_client.get_for(row, "/host/overview", timeout=timeout).get("data") or {}
        latency = int((time.time() - t0) * 1000)
        out = _build_online(row, d, latency)
        _persist_probe(row, True, "", out.get("hostname") or "")
        return out
    except Exception as e:
        err = _err_text(e)
        latency = int((time.time() - t0) * 1000)
        _persist_probe(row, False, err)
        return _build_offline(row, err, latency)


def summarize(rows):
    rows = rows or []
    total = len(rows)
    enabled_rows = [r for r in rows if r.get("enabled")]
    online = [r for r in rows if r.get("online")]
    mems = [r.get("mem_percent") or 0 for r in online]
    disks = [r.get("disk_root_percent") or 0 for r in online]
    cpus = [r.get("cpu_percent") or 0 for r in online]
    lat = [r.get("latency_ms") or 0 for r in online]
    return {
        "total": total,
        "enabled": len(enabled_rows),
        "disabled": total - len(enabled_rows),
        "online": len(online),
        "offline": len(enabled_rows) - len(online),
        "cpu_avg": _round1(sum(cpus) / len(cpus)) if cpus else 0,
        "mem_avg": _round1(sum(mems) / len(mems)) if mems else 0,
        "disk_avg": _round1(sum(disks) / len(disks)) if disks else 0,
        "latency_avg": int(sum(lat) / len(lat)) if lat else 0,
    }


def overview_all(timeout=5):
    ensure_default_host()
    rows = [dict(r) for r in store.query("SELECT * FROM hosts ORDER BY id")]
    if not rows:
        return []
    workers = min(8, max(1, len(rows)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(lambda r: _probe_one(r, timeout), rows))
    return results


def overview_payload(timeout=5):
    rows = overview_all(timeout=timeout)
    return {
        "rows": rows,
        "summary": summarize(rows),
        "meta": meta(),
        "generated_at": now_str(),
    }


def overview_external_payload(timeout=5):
    """仅返回外部接入主机（排除与全局 Agent 对应的平台默认主机）。"""
    rows = overview_all(timeout=timeout)
    platform_rows = [r for r in rows if r.get("is_platform")]
    external_rows = [r for r in rows if not r.get("is_platform")]
    return {
        "rows": external_rows,
        "summary": summarize(external_rows),
        "platform_count": len(platform_rows),
        "generated_at": now_str(),
    }


def test_host(hid, timeout=6, user="system"):
    row = get_host_raw(hid)
    if not row:
        raise HttpError(404, "物理主机不存在")
    t0 = time.time()
    try:
        d = agent_client.get_for(row, "/host/overview", timeout=timeout).get("data") or {}
        latency = int((time.time() - t0) * 1000)
        hostname = d.get("hostname") or row.get("name") or ""
        _persist_probe(row, True, "", hostname)
        mem = d.get("mem") if isinstance(d.get("mem"), dict) else {}
        out = {
            "ok": True,
            "detail": "连接成功",
            "latency_ms": latency,
            "hostname": hostname,
            "os": d.get("os") or "",
            "kernel": d.get("kernel") or "",
            "cpu_count": d.get("cpu_count") or 0,
            "cpu_percent": _round1(d.get("cpu_percent")),
            "mem_percent": _round1(mem.get("percent")),
            "time": d.get("time") or "",
        }
    except Exception as e:
        err = _err_text(e)
        latency = int((time.time() - t0) * 1000)
        _persist_probe(row, False, err)
        out = {"ok": False, "detail": err, "latency_ms": latency}
    try:
        store.audit(user, "测试物理主机", row.get("name") or str(hid),
                    "成功" if out.get("ok") else ("失败：" + out.get("detail", "")))
    except Exception:
        pass
    return out


def host_detail(hid):
    row = get_host_raw(hid)
    if not row:
        raise HttpError(404, "物理主机不存在")
    if not row.get("enabled"):
        empty = {"ok": False, "error": "主机已停用"}
        ov = _build_offline(row, "主机已停用", 0, disabled=True)
        return {
            "host": _row_out(row), "online": False, "disabled": True,
            "overview": {}, "probe": ov,
            "error": "主机已停用",
            "services": [], "systemd": {"total": 0, "active": 0, "down": []},
            "mariadb": empty, "memcached": empty, "ovs": empty,
            "errors": {"overview": "主机已停用"}, "checked_at": now_str(),
        }
    endpoints = {
        "overview": ("/host/overview", 8),
        "services": ("/services", 10),
        "mariadb": ("/mariadb/status", 10),
        "memcached": ("/memcached", 6),
        "ovs": ("/ovs", 8),
    }

    def fetch(item):
        key, (path, timeout) = item
        t0 = time.time()
        try:
            data = agent_client.get_for(row, path, timeout=timeout).get("data")
            return key, {"ok": True, "data": data, "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            return key, {"ok": False, "error": _err_text(e), "ms": int((time.time() - t0) * 1000)}

    with ThreadPoolExecutor(max_workers=len(endpoints)) as ex:
        res = dict(ex.map(fetch, endpoints.items()))

    errors = {}
    ov_res = res.get("overview") or {}
    online = bool(ov_res.get("ok"))
    ov_data = ov_res.get("data") if online and isinstance(ov_res.get("data"), dict) else {}
    if online:
        probe = _build_online(row, ov_data, ov_res.get("ms") or 0)
        _persist_probe(row, True, "", probe.get("hostname") or "")
        probe["last_seen"] = now_str()
        row["last_seen"] = probe["last_seen"]
        row["last_hostname"] = probe.get("hostname") or ""
    else:
        err = ov_res.get("error") or "连接失败"
        probe = _build_offline(row, err, ov_res.get("ms") or 0)
        _persist_probe(row, False, err)
        errors["overview"] = err

    svcs_res = res.get("services") or {}
    svcs = svcs_res.get("data") if svcs_res.get("ok") and isinstance(svcs_res.get("data"), list) else []
    if not svcs_res.get("ok"):
        errors["services"] = svcs_res.get("error") or "获取失败"
    systemd = {
        "total": len(svcs),
        "active": sum(1 for s in svcs if s.get("state") == "active"),
        "down": [s.get("name") for s in svcs if s.get("state") != "active"],
    }

    def block(key):
        r = res.get(key) or {}
        if r.get("ok"):
            d = r.get("data")
            return d if isinstance(d, dict) else {}
        errors[key] = r.get("error") or "获取失败"
        return {"error": r.get("error") or "获取失败"}

    return {
        "host": _row_out(row),
        "online": online,
        "disabled": False,
        "overview": ov_data,
        "probe": probe,
        "error": errors.get("overview", ""),
        "services": svcs,
        "systemd": systemd,
        "mariadb": block("mariadb"),
        "memcached": block("memcached"),
        "ovs": block("ovs"),
        "errors": errors,
        "checked_at": now_str(),
    }


# ==================== 批量导入 ====================
def _norm_key(k):
    return str(k or "").strip().lstrip("\ufeff").lower().replace(" ", "")


_ALIAS_INDEX = {}
for _field, _names in FIELD_ALIASES.items():
    for _n in _names:
        _ALIAS_INDEX[_norm_key(_n)] = _field


def _map_row(raw):
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        field = _ALIAS_INDEX.get(_norm_key(k))
        if field and v is not None and str(v).strip() != "":
            out[field] = v
    return out


def parse_import_text(text):
    """解析批量导入内容：JSON 数组 / {"items":[]} / {"hosts":[]} / 单对象 / JSON Lines / CSV。"""
    text = str(text or "").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("导入内容不能为空")
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except Exception as e:
            lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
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
            elif isinstance(data.get("hosts"), list):
                arr = data["hosts"]
            elif _map_row(data).get("name") or _map_row(data).get("address") or _map_row(data).get("agent_url"):
                arr = [data]
            else:
                arr = []
        elif isinstance(data, list):
            arr = data
        else:
            arr = []
        if not arr:
            raise ValueError("JSON 中未找到主机列表（请提供数组、items 或 hosts 字段）")
        return [x for x in arr if isinstance(x, dict)]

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
    if lines[0].startswith("["):
        try:
            arr = json.loads("\n".join(lines))
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
        except Exception:
            pass

    first = lines[0]
    delim = "\t" if ("\t" in first and "," not in first) else ("," if "," in first else (";" if ";" in first else ","))
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    rows = [r for r in reader if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("CSV 内容为空")
    header = [_norm_key(h) for h in rows[0]]
    mapped_header = [_ALIAS_INDEX.get(h, "") for h in header]
    core = {"name", "address", "agent_url"}
    if any(f in core for f in mapped_header):
        cols = mapped_header
        start = 1
    else:
        cols = ["name", "address", "role", "env", "description"]
        start = 0
    out = []
    for r in rows[start:]:
        raw = {}
        for j, col in enumerate(cols):
            if col and j < len(r):
                val = str(r[j]).strip()
                if val:
                    raw[col] = val
        if raw:
            out.append(raw)
    if not out:
        raise ValueError("没有可导入的主机记录")
    return out


def normalize_import_item(raw):
    if not isinstance(raw, dict):
        raise ValueError("记录格式错误，需为对象")
    mapped = _map_row(raw)
    if not mapped:
        raise ValueError("缺少有效字段（支持 name/address/agent_url/role/env/description 等）")
    try:
        fields = _normalize_fields(mapped)
    except HttpError as e:
        raise ValueError(e.body or str(e))
    return fields


def _dup_maps(rows):
    by_name = {}
    by_url = {}
    for r in rows:
        nm = str(r.get("name") or "").strip().lower()
        if nm:
            by_name[nm] = r
        url, _ = agent_client.resolve_target(r)
        if url:
            by_url[url.rstrip("/").lower()] = r
    return by_name, by_url


def batch_import(items, user="admin", mode="skip"):
    ensure_default_host()
    if not isinstance(items, list) or not items:
        raise ValueError("请提供至少一条导入数据")
    if len(items) > 500:
        raise ValueError("单次最多导入 500 条记录")
    mode = "update" if str(mode or "").lower() in ("update", "upsert", "overwrite") else "skip"
    existing = [dict(r) for r in store.query("SELECT * FROM hosts ORDER BY id")]
    by_name, by_url = _dup_maps(existing)
    seen = set()
    results = []
    created = updated = skipped = failed = 0
    for idx, raw in enumerate(items, 1):
        rname = ""
        try:
            if not isinstance(raw, dict):
                raise ValueError("记录格式错误")
            mapped = _map_row(raw)
            rname = str(mapped.get("name") or mapped.get("address") or mapped.get("agent_url") or "").strip()
            item = normalize_import_item(raw)
            rname = item["name"]
            key = "name:" + item["name"].strip().lower()
            url_key = "url:" + item["agent_url"].rstrip("/").lower() if item.get("agent_url") else ""
            if key in seen or (url_key and url_key in seen):
                skipped += 1
                results.append({"index": idx, "name": rname, "result": "skipped", "reason": "本次导入内重复，已跳过"})
                continue
            ex = by_name.get(item["name"].strip().lower())
            if not ex and item.get("agent_url"):
                ex = by_url.get(item["agent_url"].rstrip("/").lower())
            if ex:
                seen.add(key)
                if url_key:
                    seen.add(url_key)
                if mode == "update":
                    out = update_host(ex["id"], item, user)
                    by_name[item["name"].strip().lower()] = {**ex, **out, "name": item["name"]}
                    by_url[item["agent_url"].rstrip("/").lower()] = by_name[item["name"].strip().lower()]
                    updated += 1
                    results.append({"index": idx, "name": item["name"], "result": "updated",
                                    "id": ex["id"], "reason": "已更新现有主机 %s" % (ex.get("name") or item["name"])})
                else:
                    skipped += 1
                    results.append({"index": idx, "name": item["name"], "result": "skipped",
                                    "id": ex["id"], "reason": "已存在主机 %s" % (ex.get("name") or item["name"])})
                continue
            out = add_host(item, user)
            seen.add(key)
            if url_key:
                seen.add(url_key)
            row_ref = {**item, "id": out["id"], "enabled": 1 if item.get("enabled") else 0}
            by_name[out["name"].strip().lower()] = row_ref
            if out.get("agent_url"):
                by_url[out["agent_url"].rstrip("/").lower()] = row_ref
            created += 1
            results.append({"index": idx, "name": out["name"], "result": "created", "id": out["id"]})
        except Exception as e:
            failed += 1
            results.append({"index": idx, "name": rname or "-", "result": "failed", "error": str(e)[:240]})
    try:
        store.audit(user, "批量导入物理主机", "物理主机",
                    "共 %d 条：新建 %d / 更新 %d / 跳过 %d / 失败 %d" % (len(items), created, updated, skipped, failed))
    except Exception:
        pass
    return {
        "total": len(items), "created": created, "updated": updated,
        "skipped": skipped, "failed": failed, "mode": mode, "results": results,
    }
