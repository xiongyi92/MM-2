# -*- coding: utf-8 -*-
"""通用配置中心（KubeSphere 风格：平台设置 / 配置字典 / 密钥 / 外观）。

目标：把 CloudOps 从"绑定某一实验环境"变成"配置驱动、可移植"的通用平台。

设计要点：
- 配置项有完整元数据：分组 / 类型 / 是否密钥 / 校验 / 说明 / 默认值。
- 取值优先级：数据库(settings 表) > 环境变量 > 通用默认（不再写死具体 IP/口令）。
- 环境模板：minimal（仅 K8s）、openstack-aio（OpenStack+Agent）、paas-only（K8s+监控）等，
  一键套用后只需改少量地址即可移植到新环境。
- 配置导出/导入：YAML/JSON，密钥默认脱敏（可选择包含），用于环境间迁移。
- 连接测试：按分组探测各组件连通性，移植后快速验证。
- 品牌/外观：平台名称、副标题、Logo、主题色、页脚，前端动态读取。

存储复用 settings 表（始终在SQLite，跨后端切换不丢失），无需新增表。
"""
import json
import os
import re
import urllib.parse
import urllib.request
import urllib.error

import config
import settings
import store
from util import log, now_str

# ==================== 配置项定义（通用默认，不含任何环境特定 IP/口令） ====================
# 每项: key, label, group, type(text|password|url|number|select|bool|textarea), default, required, desc, options, secret
SCHEMA = [
    {"key": "platform_name", "label": "平台名称", "group": "branding", "type": "text", "default": "CloudOps", "required": True, "desc": "浏览器标题与侧边栏品牌名", "secret": False},
    {"key": "platform_subtitle", "label": "平台副标题", "group": "branding", "type": "text", "default": "云管平台", "required": False, "desc": "品牌名下方的说明文字", "secret": False},
    {"key": "platform_logo", "label": "Logo 字符", "group": "branding", "type": "text", "default": "CO", "required": False, "desc": "侧边栏 Logo 显示的文字（1-4 字符）", "secret": False},
    {"key": "platform_footer", "label": "页脚信息", "group": "branding", "type": "text", "default": "IaaS · PaaS · SaaS 统一管理", "required": False, "desc": "侧边栏底部说明", "secret": False},
    {"key": "theme", "label": "默认主题", "group": "branding", "type": "select", "default": "dark", "required": False, "desc": "用户登录后默认界面主题", "options": ["dark", "light"], "secret": False},
    {"key": "alert_sound", "label": "默认开启提示音", "group": "branding", "type": "bool", "default": "1", "required": False, "desc": "新告警提示音默认开关", "secret": False},

    {"key": "os_auth_url", "label": "Keystone 认证地址", "group": "openstack", "type": "url", "default": "", "required": False, "desc": " OpenStack Identity v3 地址，如 http://<host>:5000/v3", "secret": False},
    {"key": "os_username", "label": "用户名", "group": "openstack", "type": "text", "default": "admin", "required": False, "desc": "", "secret": False},
    {"key": "os_password", "label": "密码", "group": "openstack", "type": "password", "default": "", "required": False, "desc": "留空表示不修改", "secret": True},
    {"key": "os_user_domain", "label": "用户域", "group": "openstack", "type": "text", "default": "Default", "required": False, "desc": "", "secret": False},
    {"key": "os_project_domain", "label": "项目域", "group": "openstack", "type": "text", "default": "Default", "required": False, "desc": "", "secret": False},
    {"key": "os_project_name", "label": "默认项目", "group": "openstack", "type": "text", "default": "admin", "required": False, "desc": "", "secret": False},

    {"key": "k8s_mode", "label": "集群接入方式", "group": "kubernetes", "type": "select", "default": "incluster", "required": False, "desc": "Pod 内自动用 ServiceAccount；外部用 kubeconfig", "options": ["incluster", "kubeconfig"], "secret": False},
    {"key": "k8s_api_server", "label": "API Server 地址", "group": "kubernetes", "type": "url", "default": "", "required": False, "desc": "kubeconfig 模式可选，显式指定 API Server", "secret": False},
    {"key": "k8s_token", "label": "ServiceAccount Token", "group": "kubernetes", "type": "password", "default": "", "required": False, "desc": "配合 API Server 地址使用；留空则读 kubeconfig", "secret": True},
    {"key": "k8s_kubeconfig", "label": "kubeconfig 路径", "group": "kubernetes", "type": "text", "default": "", "required": False, "desc": "平台宿主内 kubeconfig 路径，如 /root/kubeconfig", "secret": False},

    {"key": "prom_url", "label": "Prometheus 地址", "group": "monitor", "type": "url", "default": "", "required": False, "desc": "如 http://<host>:9090", "secret": False},
    {"key": "am_url", "label": "Alertmanager 地址", "group": "monitor", "type": "url", "default": "", "required": False, "desc": "如 http://<host>:9093", "secret": False},

    {"key": "rmq_url", "label": "RabbitMQ 管理接口", "group": "middleware", "type": "url", "default": "", "required": False, "desc": "如 http://<host>:15672", "secret": False},
    {"key": "rmq_user", "label": "用户名", "group": "middleware", "type": "text", "default": "guest", "required": False, "desc": "", "secret": False},
    {"key": "rmq_pass", "label": "密码", "group": "middleware", "type": "password", "default": "", "required": False, "desc": "留空表示不修改", "secret": True},

    {"key": "agent_url", "label": "主机 Agent 地址", "group": "agent", "type": "url", "default": "", "required": False, "desc": "S 层主机 Agent，如 http://<host>:9199", "secret": False},
    {"key": "agent_token", "label": "Agent Token", "group": "agent", "type": "password", "default": "", "required": False, "desc": "与 Agent 端 AGENT_TOKEN 一致", "secret": True},

    {"key": "db_backend", "label": "平台数据存储后端", "group": "storage", "type": "select", "default": "sqlite", "required": False, "desc": "切换需走专用接口（含数据迁移）", "options": ["sqlite", "mariadb"], "secret": False},
]

SCHEMA_BY_KEY = {x["key"]: x for x in SCHEMA}

GROUPS = [
    {"key": "branding", "name": "平台与外观", "icon": "◈", "desc": "平台名称、Logo、主题等品牌设置"},
    {"key": "openstack", "name": "OpenStack（I 层）", "icon": "▣", "desc": "Keystone 认证与默认项目"},
    {"key": "kubernetes", "name": "Kubernetes（P 层）", "icon": "⬢", "desc": "集群接入方式（incluster / kubeconfig）"},
    {"key": "monitor", "name": "监控（Prometheus）", "icon": "∿", "desc": "Prometheus 与 Alertmanager"},
    {"key": "middleware", "name": "中间件（S 层）", "icon": "⚙", "desc": "RabbitMQ 管理接口"},
    {"key": "agent", "name": "主机 Agent", "icon": "⌁", "desc": "S 层主机操作代理"},
    {"key": "storage", "name": "数据存储", "icon": "⛁", "desc": "平台数据持久化后端"},
]

SECRET_KEYS = [x["key"] for x in SCHEMA if x["secret"]]
MASK = "******"

# ==================== 环境模板 ====================
# 模板只设定"启用哪些组件 + 通用默认"，具体地址/口令留空由用户填，保证可移植。
TEMPLATES = {
    "minimal": {
        "name": "最小模式", "desc": "仅平台自身 + SQLite，不接入任何外部组件，适合快速试用",
        "values": {"db_backend": "sqlite", "os_auth_url": "", "prom_url": "", "am_url": "",
                   "rmq_url": "", "agent_url": "", "k8s_mode": "incluster"},
    },
    "paas-only": {
        "name": "PaaS 模式", "desc": "Kubernetes + Prometheus 监控，不含 OpenStack 与主机 Agent",
        "values": {"db_backend": "sqlite", "k8s_mode": "incluster", "os_auth_url": "",
                   "rmq_url": "", "agent_url": "", "prom_url": "", "am_url": ""},
    },
    "openstack-aio": {
        "name": "OpenStack 一体机", "desc": "I 层 OpenStack + S 层主机 Agent + 监控（经典实验环境）",
        "values": {"db_backend": "mariadb", "k8s_mode": "incluster", "os_auth_url": "",
                   "agent_url": "", "prom_url": "", "am_url": "", "rmq_url": ""},
    },
    "external-k8s": {
        "name": "外部 K8s 集群", "desc": "平台部署在集群外，通过 kubeconfig/API Server 接入任意 K8s",
        "values": {"db_backend": "sqlite", "k8s_mode": "kubeconfig", "k8s_api_server": "",
                   "k8s_kubeconfig": "", "os_auth_url": "", "agent_url": ""},
    },
}


def _raw(key):
    """读取配置生效值：数据库 > 环境变量 > schema 通用默认"""
    meta = SCHEMA_BY_KEY.get(key)
    if not meta:
        return ""
    try:
        row = store.local_query("SELECT value FROM settings WHERE key=?", (key,))
        if row and row[0]["value"] not in (None, ""):
            return row[0]["value"]
    except Exception:
        pass
    # 环境变量映射（与 config.py 兼容）
    env_map = {
        "os_auth_url": "OS_AUTH_URL", "os_username": "OS_USERNAME", "os_password": "OS_PASSWORD",
        "os_user_domain": "OS_USER_DOMAIN_NAME", "os_project_domain": "OS_PROJECT_DOMAIN_NAME",
        "os_project_name": "OS_PROJECT_NAME", "prom_url": "PROM_URL", "am_url": "AM_URL",
        "rmq_url": "RMQ_URL", "rmq_user": "RMQ_USER", "rmq_pass": "RMQ_PASS",
        "agent_url": "AGENT_URL", "agent_token": "AGENT_TOKEN", "db_backend": "DATA_BACKEND",
        "theme": "CLOUDOPS_THEME", "platform_name": "PLATFORM_NAME",
    }
    env_key = env_map.get(key)
    if env_key and os.environ.get(env_key):
        return os.environ[env_key]
    return str(meta.get("default") or "")


def export_config(include_secrets=False, keys=None):
    """导出配置为 {version, exported_at, template, settings:{...}}；密钥默认脱敏"""
    vals = {}
    for item in SCHEMA:
        k = item["key"]
        if keys and k not in keys:
            continue
        v = _raw(k)
        if item["secret"] and not include_secrets and v:
            v = MASK
        vals[k] = v
    return {
        "kind": "CloudOpsConfig", "version": 1,
        "exported_at": now_str(), "include_secrets": bool(include_secrets),
        "settings": vals,
    }


def validate_import(doc):
    """校验导入文档，返回清洗后的 {key:value}；密钥掩码值会被忽略"""
    if not isinstance(doc, dict) or doc.get("kind") != "CloudOpsConfig":
        raise ValueError("不是有效的 CloudOps 配置文档（需含 kind=CloudOpsConfig）")
    src = doc.get("settings")
    if not isinstance(src, dict):
        raise ValueError("配置文档缺少 settings 对象")
    out = {}
    for k, v in src.items():
        meta = SCHEMA_BY_KEY.get(k)
        if not meta:
            continue
        s = "" if v is None else str(v)
        if meta["secret"] and s == MASK:
            continue  # 掩码表示保持原值
        if meta["type"] == "select" and meta.get("options") and s not in meta["options"]:
            raise ValueError("配置项 %s 值不合法：%s" % (k, s))
        if meta["type"] == "bool":
            s = "1" if s.lower() in ("1", "true", "on", "yes") else "0"
        if meta["type"] == "url" and s and not re.match(r"^https?://", s, re.I):
            raise ValueError("配置项 %s 需为 http(s) 地址" % k)
        out[k] = s
    return out


def import_config(doc, user="admin"):
    """导入配置（校验后写入 settings），返回更新后的键列表"""
    values = validate_import(doc)
    # db_backend 需要迁移，导入时跳过并由用户手动切换
    values.pop("db_backend", None)
    if values:
        _write_values(values, user)
        try:
            import os_client
            os_client.flush()
        except Exception:
            pass
        store.audit(user, "导入通用配置", "config-center", ", ".join(sorted(values.keys()))[:300])
    return {"updated": sorted(values.keys()), "skipped": ["db_backend"] if doc.get("settings", {}).get("db_backend") else []}


def apply_template(tpl_key, user="admin"):
    """套用环境模板（只写入该模板定义的键；密钥与地址留空项会清除显式配置）"""
    tpl = TEMPLATES.get(tpl_key)
    if not tpl:
        raise ValueError("未知环境模板：%s" % tpl_key)
    values = {}
    for k, v in tpl["values"].items():
        if k in SCHEMA_BY_KEY and k != "db_backend":
            values[k] = str(v)
    if values:
        _write_values(values, user)
        store.audit(user, "套用环境模板", tpl_key)
    return {"template": tpl_key, "name": tpl["name"], "applied": sorted(values.keys())}


def _to_yaml(doc):
    """极简 JSON->YAML（配置导出用，仅含字符串/布尔/数字）"""
    def scalar(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        s = str(v)
        if s == "" or any(c in s for c in ":#{}[],&*!|>'\"%@`") or s.lower() in ("true", "false", "null"):
            return json.dumps(s, ensure_ascii=False)
        return s
    lines = []
    for k, v in doc.items():
        if isinstance(v, dict):
            lines.append("%s:" % k)
            for kk, vv in v.items():
                lines.append("  %s: %s" % (kk, scalar(vv)))
        else:
            lines.append("%s: %s" % (k, scalar(v)))
    return "\n".join(lines) + "\n"


def export_yaml(include_secrets=False):
    return _to_yaml(export_config(include_secrets=include_secrets))


def _parse_yaml(text):
    """极简 YAML 解析（仅用于配置导入：两层键值 + 标量）"""
    doc = {}
    section = None
    for line in (text or "").splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if re.match(r"^\S", line):
            k, _, v = line.partition(":")
            k = k.strip(); v = v.strip()
            if v == "":
                section = k
                doc[section] = {}
            else:
                doc[k] = _yaml_scalar(v)
                section = None
        else:
            if section:
                k, _, v = line.strip().partition(":")
                doc[section][k.strip()] = _yaml_scalar(v.strip())
    return doc


def _yaml_scalar(v):
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    if v in ("null", "~"):
        return None
    if v.startswith(('"', "'")) and v.endswith(('"', "'")):
        try:
            return json.loads(v) if v.startswith('"') else v[1:-1]
        except Exception:
            return v[1:-1]
    return v


def _write_values(values, user="admin"):
    """直接写入 settings 表（不经 settings.set_many 的白名单限制）"""
    written = []
    for k, v in (values or {}).items():
        if k not in SCHEMA_BY_KEY:
            continue
        s = "" if v is None else str(v)
        try:
            store.local_execute(
                "INSERT INTO settings(key,value,updated_at,updated_by) VALUES(?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (k, s, now_str(), user))
            written.append(k)
        except Exception as e:
            log("config_center write %s: %s" % (k, str(e)[:120]))
    settings.invalidate()
    return written


def parse_config_text(text, fmt="auto"):
    """解析配置文本（JSON / YAML 自动识别）"""
    t = (text or "").strip()
    if not t:
        raise ValueError("配置内容为空")
    if fmt == "auto":
        fmt = "json" if t.startswith("{") else "yaml"
    if fmt == "json":
        return json.loads(t)
    return _parse_yaml(t)


def test_group(group):
    """测试某分组的连通性，返回 {ok, detail, checks:[...]}"""
    checks = []
    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})

    if group == "openstack":
        url = _raw("os_auth_url")
        if not url:
            add("Keystone", False, "未配置认证地址")
        else:
            try:
                req = urllib.request.Request(url.rstrip("/") + "/auth/tokens", data=b"{}",
                                             headers={"Content-Type": "application/json"}, method="POST")
                try:
                    urllib.request.urlopen(req, timeout=8)
                    add("Keystone", True, "可达")
                except urllib.error.HTTPError:
                    add("Keystone", True, "可达（认证请求被拒绝属正常）")
            except Exception as e:
                add("Keystone", False, str(e)[:150])
    elif group == "monitor":
        for key, name, probe in (("prom_url", "Prometheus", "/-/ready"), ("am_url", "Alertmanager", "/-/ready")):
            url = _raw(key)
            if not url:
                add(name, False, "未配置地址")
                continue
            try:
                with urllib.request.urlopen(url.rstrip("/") + probe, timeout=8) as r:
                    add(name, r.status < 500, "HTTP %s" % r.status)
            except Exception as e:
                add(name, False, str(e)[:150])
    elif group == "middleware":
        url = _raw("rmq_url")
        if not url:
            add("RabbitMQ", False, "未配置地址")
        else:
            try:
                with urllib.request.urlopen(url.rstrip("/") + "/api/overview", timeout=8) as r:
                    add("RabbitMQ", r.status < 500, "HTTP %s" % r.status)
            except Exception as e:
                add("RabbitMQ", False, str(e)[:150])
    elif group == "agent":
        url = _raw("agent_url")
        if not url:
            add("Agent", False, "未配置地址")
        else:
            try:
                req = urllib.request.Request(url.rstrip("/") + "/health",
                                             headers={"X-Agent-Token": _raw("agent_token")})
                with urllib.request.urlopen(req, timeout=8) as r:
                    add("Agent", r.status < 500, "HTTP %s" % r.status)
            except Exception as e:
                add("Agent", False, str(e)[:150])
    elif group == "kubernetes":
        try:
            from k8s_client import get_k8s
            k = get_k8s()
            nodes = k.nodes()
            add("Kubernetes", True, "已连接，%d 个节点" % len(nodes))
        except Exception as e:
            add("Kubernetes", False, str(e)[:150])
    elif group == "storage":
        try:
            st = store.status()
            add("存储", bool(st.get("connected", st.get("backend"))), "backend=%s" % st.get("backend"))
        except Exception as e:
            add("存储", False, str(e)[:150])
    elif group == "branding":
        add("外观配置", True, "本地设置，无需连接测试")
    else:
        add(group, False, "未知分组")

    ok = all(c["ok"] for c in checks)
    return {"group": group, "ok": ok, "checks": checks}


def test_all():
    out = []
    for g in GROUPS:
        try:
            out.append(test_group(g["key"]))
        except Exception as e:
            out.append({"group": g["key"], "ok": False, "checks": [{"name": g["name"], "ok": False, "detail": str(e)[:150]}]})
    return {"results": out, "ok": sum(1 for r in out if r["ok"]), "total": len(out)}


def get_all(fresh=True):
    """前端配置中心：按分组返回配置项（含生效值、来源、是否显式设置）"""
    groups = []
    for g in GROUPS:
        items = []
        for m in SCHEMA:
            if m["group"] != g["key"]:
                continue
            k = m["key"]
            val = _raw(k)
            is_set = False
            try:
                row = store.local_query("SELECT value FROM settings WHERE key=?", (k,))
                is_set = bool(row and row[0]["value"] not in (None, ""))
            except Exception:
                pass
            from_env = False
            if not is_set:
                env_map = {"os_auth_url": "OS_AUTH_URL", "os_username": "OS_USERNAME", "os_password": "OS_PASSWORD",
                           "os_user_domain": "OS_USER_DOMAIN_NAME", "os_project_domain": "OS_PROJECT_DOMAIN_NAME",
                           "os_project_name": "OS_PROJECT_NAME", "prom_url": "PROM_URL", "am_url": "AM_URL",
                           "rmq_url": "RMQ_URL", "rmq_user": "RMQ_USER", "rmq_pass": "RMQ_PASS",
                           "agent_url": "AGENT_URL", "agent_token": "AGENT_TOKEN", "db_backend": "DATA_BACKEND"}
                ek = env_map.get(k)
                from_env = bool(ek and os.environ.get(ek))
            item = {
                "key": k, "label": m["label"], "type": m["type"], "desc": m.get("desc", ""),
                "required": bool(m.get("required")), "secret": bool(m["secret"]), "options": m.get("options", []),
                "value": MASK if (m["secret"] and val) else val,
                "source": "database" if is_set else ("env" if from_env else "default"),
                "is_set": is_set,
            }
            items.append(item)
        groups.append({"key": g["key"], "name": g["name"], "icon": g["icon"], "desc": g["desc"], "items": items})
    return {"groups": groups, "templates": [{"key": k, "name": v["name"], "desc": v["desc"]} for k, v in TEMPLATES.items()],
            "schema_version": 1}


def branding():
    return {
        "name": _raw("platform_name") or "CloudOps",
        "subtitle": _raw("platform_subtitle") or "云管平台",
        "logo": (_raw("platform_logo") or "CO")[:4],
        "footer": _raw("platform_footer") or "",
        "theme": _raw("theme") or "dark",
        "sound": _raw("alert_sound") != "0",
    }


def set_values(values, user="admin"):
    """写入配置（供配置中心 API 调用；密钥掩码值忽略）"""
    to_set = {}
    for k, v in (values or {}).items():
        meta = SCHEMA_BY_KEY.get(k)
        if not meta or k == "db_backend":
            continue
        s = "" if v is None else str(v)
        if meta["secret"] and s == MASK:
            continue
        if meta["type"] == "bool":
            s = "1" if s.lower() in ("1", "true", "on", "yes") else "0"
        if meta["type"] == "select" and meta.get("options") and s not in meta["options"]:
            raise ValueError("配置项 %s 值不合法：%s" % (k, s))
        to_set[k] = s
    if to_set:
        _write_values(to_set, user)
        try:
            import os_client
            os_client.flush()
        except Exception:
            pass
        store.audit(user, "修改通用配置", "config-center", ", ".join(sorted(to_set.keys()))[:300])
    return {"updated": sorted(to_set.keys())}
