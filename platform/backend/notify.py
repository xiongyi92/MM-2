# -*- coding: utf-8 -*-
"""通知管理：通知渠道（Webhook / 邮件 SMTP）、通知规则、发送历史。

- 渠道配置以 JSON 存储（webhook url / smtp 服务器等），密码字段前端脱敏。
- 规则绑定事件（alert.firing / pipeline.failed / pipeline.success / system.error），
  按 severity 过滤，命中时向绑定渠道发送。
- 发送仅用标准库 urllib / smtplib，不引入额外依赖。
"""
import json
import smtplib
import urllib.request
from email.message import EmailMessage

import store
from util import log, now_str

CHANNEL_TYPES = [
    {"value": "webhook", "label": "Webhook", "icon": "⇪",
     "fields": ["url", "secret"], "desc": "企业微信/钉钉/飞书机器人或任意 HTTP Webhook"},
    {"value": "email", "label": "邮件 (SMTP)", "icon": "✉",
     "fields": ["smtp_host", "smtp_port", "username", "password", "from_addr", "to_addr", "use_tls"],
     "desc": "通过 SMTP 发送邮件通知"},
]

EVENTS = [
    {"value": "alert.firing", "label": "告警触发"},
    {"value": "alert.resolved", "label": "告警恢复"},
    {"value": "pipeline.failed", "label": "流水线失败"},
    {"value": "pipeline.success", "label": "流水线成功"},
    {"value": "system.error", "label": "系统错误"},
]

SEVERITIES = [
    {"value": "critical", "label": "严重"},
    {"value": "warning", "label": "警告"},
    {"value": "info", "label": "信息"},
]


def _json_load(s, default):
    try:
        v = json.loads(s or "")
        if isinstance(v, default):
            return v
    except Exception:
        pass
    return default() if callable(default) else default


def _mask_config(cfg):
    d = dict(cfg or {})
    for k in ("secret", "password"):
        if d.get(k):
            d[k] = "******"
    return d


def _clean_config(old, new):
    """编辑时密码保留原值（前端传来 ******）"""
    d = dict(old or {})
    for k, v in (new or {}).items():
        if v == "******" and k in d:
            continue
        d[k] = v
    return d


# ==================== 渠道 ====================
def list_channels():
    out = []
    for c in store.query("SELECT * FROM notification_channels ORDER BY id"):
        d = dict(c)
        cfg = _json_load(c["config"], dict)
        d["config"] = _mask_config(cfg)
        d["enabled"] = bool(d.get("enabled"))
        out.append(d)
    return out


def get_channel(cid):
    c = store.query_one("SELECT * FROM notification_channels WHERE id=?", (cid,))
    if not c:
        return None
    d = dict(c)
    d["config"] = _mask_config(_json_load(c["config"], dict))
    d["enabled"] = bool(d.get("enabled"))
    return d


def create_channel(data, user="admin"):
    name = str(data.get("name", "")).strip()
    typ = str(data.get("type", "")).strip()
    if not name:
        raise ValueError("渠道名称不能为空")
    if typ not in ("webhook", "email"):
        raise ValueError("渠道类型仅支持 webhook / email")
    cfg = data.get("config") or {}
    if not isinstance(cfg, dict):
        raise ValueError("config 必须为对象")
    ts = now_str()
    cid = store.execute("INSERT INTO notification_channels(name,type,config,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                        (name, typ, json.dumps(cfg, ensure_ascii=False), 1 if data.get("enabled", True) else 0, ts, ts))
    store.audit(user, "创建通知渠道", name)
    return get_channel(cid)


def update_channel(cid, data, user="admin"):
    c = store.query_one("SELECT * FROM notification_channels WHERE id=?", (cid,))
    if not c:
        raise ValueError("渠道不存在")
    name = str(data.get("name", c["name"])).strip()
    if not name:
        raise ValueError("渠道名称不能为空")
    old = _json_load(c["config"], dict)
    cfg = _clean_config(old, data.get("config") or {})
    store.execute("UPDATE notification_channels SET name=?,config=?,enabled=?,updated_at=? WHERE id=?",
                  (name, json.dumps(cfg, ensure_ascii=False),
                   1 if data.get("enabled", c["enabled"]) else 0, now_str(), cid))
    store.audit(user, "更新通知渠道", name)
    return get_channel(cid)


def delete_channel(cid, user="admin"):
    c = store.query_one("SELECT * FROM notification_channels WHERE id=?", (cid,))
    if not c:
        raise ValueError("渠道不存在")
    for r in store.query("SELECT id,channel_ids FROM notification_rules"):
        ids = _json_load(r["channel_ids"], list)
        kept = [x for x in ids if str(x) != str(cid)]
        if len(kept) != len(ids):
            store.execute("UPDATE notification_rules SET channel_ids=?,updated_at=? WHERE id=?",
                          (json.dumps(kept), now_str(), r["id"]))
    store.execute("DELETE FROM notification_channels WHERE id=?", (cid,))
    store.audit(user, "删除通知渠道", c["name"])
    return True


def test_channel(cid, user="admin"):
    c = store.query_one("SELECT * FROM notification_channels WHERE id=?", (cid,))
    if not c:
        raise ValueError("渠道不存在")
    cfg = _json_load(c["config"], dict)
    ok, detail = _send(c["type"], cfg, "CloudOps 测试通知",
                       "这是一条来自 CloudOps 云管平台的测试消息。\n时间：%s" % now_str(), "info")
    _record(cid, c["name"], "test", "CloudOps 测试通知", detail, "ok" if ok else "failed", "" if ok else detail)
    store.audit(user, "测试通知渠道", c["name"], "ok=%s" % ok)
    return {"ok": ok, "detail": detail}


# ==================== 规则 ====================
def list_rules():
    out = []
    for r in store.query("SELECT * FROM notification_rules ORDER BY id"):
        d = dict(r)
        d["channel_ids"] = _json_load(d.get("channel_ids"), list)
        d["enabled"] = bool(d.get("enabled"))
        d["channel_names"] = []
        for cid in d["channel_ids"]:
            c = store.query_one("SELECT name FROM notification_channels WHERE id=?", (cid,))
            if c:
                d["channel_names"].append(c["name"])
        out.append(d)
    return out


def create_rule(data, user="admin"):
    name = str(data.get("name", "")).strip()
    event = str(data.get("event", "")).strip()
    if not name:
        raise ValueError("规则名称不能为空")
    if event not in [e["value"] for e in EVENTS]:
        raise ValueError("事件类型不合法")
    cids = data.get("channel_ids") or []
    if not isinstance(cids, list) or not cids:
        raise ValueError("至少选择一个通知渠道")
    rid = store.execute("""INSERT INTO notification_rules(name,event,severity,channel_ids,enabled,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        (name, event, data.get("severity") or "", json.dumps([int(x) for x in cids]),
                         1 if data.get("enabled", True) else 0, now_str(), now_str()))
    store.audit(user, "创建通知规则", name)
    return _get_rule(rid)


def _get_rule(rid):
    r = store.query_one("SELECT * FROM notification_rules WHERE id=?", (rid,))
    if not r:
        return None
    d = dict(r)
    d["channel_ids"] = _json_load(d.get("channel_ids"), list)
    d["enabled"] = bool(d.get("enabled"))
    return d


def update_rule(rid, data, user="admin"):
    r = store.query_one("SELECT * FROM notification_rules WHERE id=?", (rid,))
    if not r:
        raise ValueError("规则不存在")
    name = str(data.get("name", r["name"])).strip()
    if not name:
        raise ValueError("规则名称不能为空")
    event = str(data.get("event", r["event"])).strip()
    if event not in [e["value"] for e in EVENTS]:
        raise ValueError("事件类型不合法")
    cids = data.get("channel_ids", _json_load(r["channel_ids"], list))
    if not isinstance(cids, list) or not cids:
        raise ValueError("至少选择一个通知渠道")
    store.execute("""UPDATE notification_rules SET name=?,event=?,severity=?,channel_ids=?,enabled=?,updated_at=? WHERE id=?""",
                  (name, event,
                   data.get("severity", r["severity"] or ""), json.dumps([int(x) for x in cids]),
                   1 if data.get("enabled", r["enabled"]) else 0, now_str(), rid))
    store.audit(user, "更新通知规则", name)
    return _get_rule(rid)


def delete_rule(rid, user="admin"):
    r = store.query_one("SELECT * FROM notification_rules WHERE id=?", (rid,))
    if not r:
        raise ValueError("规则不存在")
    store.execute("DELETE FROM notification_rules WHERE id=?", (rid,))
    store.audit(user, "删除通知规则", r["name"])
    return True


def history(limit=100):
    return [dict(r) for r in store.query("SELECT * FROM notification_history ORDER BY id DESC LIMIT ?", (int(limit),))]


def stats():
    return {
        "channels": store.query_one("SELECT COUNT(*) AS n FROM notification_channels")["n"],
        "enabled_channels": store.query_one("SELECT COUNT(*) AS n FROM notification_channels WHERE enabled=1")["n"],
        "rules": store.query_one("SELECT COUNT(*) AS n FROM notification_rules")["n"],
        "sent": store.query_one("SELECT COUNT(*) AS n FROM notification_history")["n"],
        "failed": store.query_one("SELECT COUNT(*) AS n FROM notification_history WHERE status='failed'")["n"],
    }


def catalog():
    return {"channel_types": CHANNEL_TYPES, "events": EVENTS, "severities": SEVERITIES}


# ==================== 发送 ====================
def _send(typ, cfg, subject, content, severity="info"):
    try:
        if typ == "webhook":
            return _send_webhook(cfg, subject, content, severity)
        if typ == "email":
            return _send_email(cfg, subject, content)
        return False, "不支持的渠道类型: %s" % typ
    except Exception as e:
        return False, str(e)[:300]


def _send_webhook(cfg, subject, content, severity):
    url = str(cfg.get("url", "")).strip()
    if not url:
        return False, "Webhook URL 不能为空"
    payload = {
        "msgtype": "text",
        "text": {"content": "[CloudOps/%s] %s\n%s" % (severity, subject, content)},
        "subject": subject, "severity": severity, "content": content,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if cfg.get("secret"):
        headers["X-CloudOps-Token"] = str(cfg["secret"])
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        resp = r.read().decode("utf-8", "replace")
    return True, "HTTP %s %s" % (r.status, resp[:160])


def _send_email(cfg, subject, content):
    host = str(cfg.get("smtp_host", "")).strip()
    port = int(cfg.get("smtp_port") or 465)
    if not host:
        return False, "SMTP 服务器不能为空"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.get("from_addr") or cfg.get("username") or "cloudops@localhost"
    msg["To"] = cfg.get("to_addr") or cfg.get("username") or ""
    msg.set_content(content)
    if str(cfg.get("use_tls", "true")).lower() in ("true", "1", "yes"):
        with smtplib.SMTP_SSL(host, port, timeout=15) as s:
            if cfg.get("username"):
                s.login(str(cfg["username"]), str(cfg.get("password") or ""))
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.starttls()
            if cfg.get("username"):
                s.login(str(cfg["username"]), str(cfg.get("password") or ""))
            s.send_message(msg)
    return True, "邮件已发送至 %s" % msg["To"]


def _record(cid, cname, event, subject, detail, status, error):
    try:
        store.execute("""INSERT INTO notification_history(channel_id,channel_name,event,subject,content,status,error,sent_at)
                         VALUES(?,?,?,?,?,?,?,?)""",
                      (cid, cname, event, subject, str(detail)[:1000], status, str(error)[:500], now_str()))
    except Exception:
        pass


def fire(event, subject, content, severity="info"):
    """事件触发：匹配启用的规则并发送通知。返回发送条数。"""
    sent = 0
    try:
        rules = store.query("SELECT * FROM notification_rules WHERE enabled=1 AND event=?", (event,))
    except Exception:
        return 0
    for r in rules:
        if r["severity"] and r["severity"] != severity:
            continue
        for cid in _json_load(r["channel_ids"], list):
            c = store.query_one("SELECT * FROM notification_channels WHERE id=? AND enabled=1", (cid,))
            if not c:
                continue
            ok, detail = _send(c["type"], _json_load(c["config"], dict), subject, content, severity)
            _record(cid, c["name"], event, subject, detail, "ok" if ok else "failed", "" if ok else detail)
            if ok:
                sent += 1
    return sent
