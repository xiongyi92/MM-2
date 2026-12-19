#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KubeSphere 风格增强功能专项验证：项目空间 / 日志中心 / 通知 / RBAC / 应用视角。

对运行中的平台执行 REST API 测试（读写），验证 20 项能力。
用法: python scripts/test_platform_kubesphere.py [base_url]
"""
import json
import sys
import urllib.request
import urllib.error

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://192.168.43.5:30888").rstrip("/")
TOKEN = ""
PASS = 0
FAIL = 0


def req(path, method="GET", body=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            j = json.loads(resp.read().decode("utf-8"))
            return j
    except urllib.error.HTTPError as e:
        return {"code": e.code, "msg": str(e)}


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s %s" % (name, detail))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def main():
    global TOKEN
    print("=== 登录 ===")
    r = req("/api/login", "POST", {"username": "admin", "password": "Xiong123456"})
    check("admin 登录", r.get("code") == 0, r.get("msg", ""))
    if r.get("code") != 0:
        print("登录失败，终止"); return
    TOKEN = r["data"]["token"]
    r = req("/api/me")
    check("/api/me 返回角色", r.get("code") == 0 and "platform-admin" in r["data"].get("roles", []), str(r.get("data", {}).get("roles")))

    print("=== 用户与角色（RBAC）===")
    r = req("/api/roles"); check("角色列表含 4 内置角色", r.get("code") == 0 and len(r["data"]["roles"]) >= 4, "roles=%s" % len(r.get("data", {}).get("roles", [])))
    r = req("/api/users"); check("用户列表含 admin", r.get("code") == 0 and any(u["username"] == "admin" for u in r["data"]))
    r = req("/api/users", "POST", {"username": "ks_user", "password": "test123456", "display_name": "KS 测试用户", "role_ids": [4]})
    check("创建用户", r.get("code") == 0, r.get("msg", ""))
    uid = r.get("data", {}).get("id") if r.get("code") == 0 else None
    r = req("/api/login", "POST", {"username": "ks_user", "password": "test123456"})
    check("新用户登录", r.get("code") == 0, r.get("msg", ""))
    if uid:
        r = req("/api/users/%s" % uid, "DELETE")
        check("删除用户", r.get("code") == 0, r.get("msg", ""))

    print("=== 多租户项目空间 ===")
    r = req("/api/workspaces/stats"); check("工作空间统计", r.get("code") == 0)
    r = req("/api/workspaces", "POST", {"name": "ks-ws", "display_name": "KS 工作空间", "description": "验证"})
    check("创建工作空间", r.get("code") == 0, r.get("msg", ""))
    wid = r.get("data", {}).get("id") if r.get("code") == 0 else None
    r = req("/api/projects", "POST", {"workspace_id": wid, "name": "ks-proj", "namespace": "ks-proj", "quota": {"cpu": "2", "memory": "4Gi", "pods": "10", "services": "5"}})
    check("创建项目", r.get("code") == 0, r.get("msg", ""))
    pid = r.get("data", {}).get("id") if r.get("code") == 0 else None
    r = req("/api/projects"); check("项目列表", r.get("code") == 0 and any(p["name"] == "ks-proj" for p in r["data"]))
    if pid:
        r = req("/api/projects/%s" % pid); check("项目详情含成员/服务", r.get("code") == 0 and "members" in r["data"] and "services" in r["data"])
        r = req("/api/projects/%s/members" % pid, "POST", {"user_id": 1, "role": "admin"})
        check("添加项目成员", r.get("code") == 0, r.get("msg", ""))
        r = req("/api/projects/%s" % pid, "DELETE"); check("删除项目", r.get("code") == 0)
    if wid:
        r = req("/api/workspaces/%s" % wid, "DELETE"); check("删除工作空间", r.get("code") == 0)

    print("=== 统一日志中心 ===")
    r = req("/api/logs/sources"); check("日志来源列表(4类)", r.get("code") == 0 and len(r["data"]) == 4)
    r = req("/api/logs/targets"); check("容器日志目标列表", r.get("code") == 0 and "pods" in r["data"])
    r = req("/api/logs/query?source=audit&limit=10"); check("审计日志查询", r.get("code") == 0 and "rows" in r["data"], "rows=%s" % len(r.get("data", {}).get("rows", [])))
    r = req("/api/logs/query?source=alert&limit=10"); check("告警日志查询", r.get("code") == 0 and "rows" in r["data"])
    r = req("/api/logs/query?source=container&ns=cloudops&limit=5"); check("容器日志查询", r.get("code") == 0 and "rows" in r["data"])
    r = req("/api/logs/query?keyword=login&limit=10"); check("日志关键字过滤", r.get("code") == 0)

    print("=== 通知管理 ===")
    r = req("/api/notifications/catalog"); check("通知目录", r.get("code") == 0 and len(r["data"]["channel_types"]) == 2)
    r = req("/api/notifications/stats"); check("通知统计", r.get("code") == 0)
    r = req("/api/notifications/channels", "POST", {"name": "ks-hook", "type": "webhook", "config": {"url": "http://127.0.0.1:9/hook"}, "enabled": True})
    check("创建通知渠道", r.get("code") == 0, r.get("msg", ""))
    cid = r.get("data", {}).get("id") if r.get("code") == 0 else None
    r = req("/api/notifications/rules", "POST", {"name": "ks-rule", "event": "alert.firing", "severity": "critical", "channel_ids": [cid] if cid else [], "enabled": True})
    check("创建通知规则", r.get("code") == 0, r.get("msg", ""))
    rid = r.get("data", {}).get("id") if r.get("code") == 0 else None
    r = req("/api/notifications/rules"); check("规则列表含 channel_names", r.get("code") == 0 and all("channel_names" in x for x in r["data"]))
    r = req("/api/notifications/history"); check("通知历史", r.get("code") == 0 and isinstance(r["data"], list))
    if rid:
        r = req("/api/notifications/rules/%s" % rid, "DELETE"); check("删除通知规则", r.get("code") == 0)
    if cid:
        r = req("/api/notifications/channels/%s" % cid, "DELETE"); check("删除通知渠道", r.get("code") == 0)

    print("=== 应用视角 ===")
    r = req("/api/applications/stats"); check("应用统计", r.get("code") == 0 and "total" in r["data"])
    r = req("/api/applications"); check("应用列表", r.get("code") == 0 and isinstance(r["data"], list))

    print("\n=== 汇总 ===")
    print("PASS=%d FAIL=%d TOTAL=%d" % (PASS, FAIL, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
