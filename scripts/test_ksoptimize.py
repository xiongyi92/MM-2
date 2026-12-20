#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KubeSphere 深度优化专项验证：审计中心 / 多集群纳管 / DevOps CI。"""
import json
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://192.168.43.5:30888"
TOKEN = ""
PASS = 0
FAIL = 0


def call(method, path, body=None, auth=True):
    headers = {"Content-Type": "application/json"}
    if auth and TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def main():
    global TOKEN
    print("== 登录 ==")
    r = call("POST", "/api/login", {"username": "admin", "password": "Xiong123456"}, auth=False)
    check("管理员登录", r.get("code") == 0, str(r))
    TOKEN = r["data"]["token"]

    print("== 审计中心 ==")
    r = call("GET", "/api/audit/stats")
    d = r.get("data", {})
    check("审计统计 total>0", d.get("total", 0) > 0, str(d)[:120])
    check("审计 top_actions 非空", len(d.get("top_actions", [])) > 0)
    check("审计 by_day 非空", len(d.get("by_day", [])) > 0)
    r = call("GET", "/api/audit/facets")
    check("审计 facets 有用户", len(r.get("data", {}).get("users", [])) > 0)
    r = call("GET", "/api/audit?keyword=" + urllib.parse.quote("登录") + "&limit=5")
    rows = r.get("data", {}).get("rows", [])
    check("审计关键字过滤", len(rows) > 0 and all("登录" in (x.get("action") or "") for x in rows), str(rows)[:120])
    r = call("GET", "/api/audit?user=admin&limit=3")
    rows = r.get("data", {}).get("rows", [])
    check("审计用户过滤", len(rows) > 0 and all(x.get("user") == "admin" for x in rows))
    req = urllib.request.Request(BASE + "/api/audit/export?user=admin",
                                 headers={"Authorization": "Bearer " + TOKEN})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    check("审计 CSV 导出", raw.startswith(b"\xef\xbb\xbf") and b"\xe7\x94\xa8\xe6\x88\xb7" in raw, str(raw[:40]))

    print("== 多集群纳管 ==")
    r = call("GET", "/api/clusters")
    check("集群列表可读", "rows" in r.get("data", {}), str(r)[:120])
    c = {"name": "test-cluster", "display_name": "Test Cluster",
         "api_server": "https://127.0.0.1:6443", "token": "dummy-token-value", "description": "unit test"}
    r = call("POST", "/api/clusters", c)
    check("添加集群", r.get("code") == 0, str(r))
    rows = call("GET", "/api/clusters")["data"]["rows"]
    hit = next((x for x in rows if x["name"] == "test-cluster"), None)
    check("集群出现在列表", hit is not None)
    check("token 已脱敏", hit and "dummy" not in str(hit.get("token_masked", "")), str(hit))
    cid = hit["id"] if hit else 0
    if cid:
        r = call("POST", "/api/clusters/%d/test" % cid, {})
        check("连接测试返回结构", "ok" in r.get("data", {}), str(r)[:120])
        check("删除集群", call("DELETE", "/api/clusters/%d" % cid).get("code") == 0)

    print("== DevOps CI ==")
    r = call("GET", "/api/devops/stats")
    check("DevOps 统计可读", "total" in r.get("data", {}), str(r)[:120])
    repo = {"name": "test-repo", "url": "https://github.com/kubesphere/kubesphere.git",
            "branch": "master", "image": "test/app", "description": "unit test"}
    r = call("POST", "/api/devops/repos", repo)
    check("添加 SCM 仓库", r.get("code") == 0, str(r))
    repos = call("GET", "/api/devops/repos")["data"]
    rhit = next((x for x in repos if x["name"] == "test-repo"), None)
    check("仓库出现在列表", rhit is not None)
    check("凭据脱敏显示", rhit and not rhit.get("has_credentials"))
    rid = rhit["id"] if rhit else 0
    if rid:
        r = call("POST", "/api/devops/repos/%d/test" % rid, {})
        check("仓库可达性测试", "ok" in r.get("data", {}), str(r)[:120])
        r = call("POST", "/api/devops/builds", {"repo_id": rid, "branch": "master"})
        check("触发构建", r.get("code") == 0 and r.get("data", {}).get("id"), str(r))
        bid = r.get("data", {}).get("id")
        if bid:
            time.sleep(2)
            b = call("GET", "/api/devops/builds/%d" % bid)["data"]
            check("构建记录可读", b.get("id") == bid)
            check("构建日志非空", bool(b.get("log")), str(b.get("log"))[:80])
        check("删除仓库", call("DELETE", "/api/devops/repos/%d" % rid).get("code") == 0)

    print("\n结果: %d/%d 通过" % (PASS, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
