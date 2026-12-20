#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CloudOps 应用商店（KubeSphere 风格）专项验证。"""
import json
import sys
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
    with urllib.request.urlopen(req, timeout=30) as r:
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

    print("== 空状态 ==")
    for path in ("stats", "repos", "templates", "instances"):
        r = call("GET", "/api/appstore/" + path)
        check("GET %s" % path, r.get("code") == 0 and "data" in r, str(r))

    print("== 仓库 CRUD ==")
    repo = {"name": "test-repo", "display_name": "Test Repo",
            "url": "https://charts.example.com", "description": "unit test"}
    r = call("POST", "/api/appstore/repos", repo)
    check("添加仓库", r.get("code") == 0, str(r))
    repos = call("GET", "/api/appstore/repos")["data"]
    hit = next((x for x in repos if x["name"] == "test-repo"), None)
    check("仓库出现在列表", hit is not None, str(repos))
    rid = hit["id"] if hit else 0
    if rid:
        stats = call("GET", "/api/appstore/stats")["data"]
        check("统计 stores>=1", stats.get("stores", 0) >= 1, str(stats))

    print("== 模板 CRUD ==")
    tpl = {"name": "test-tpl", "chart": "nginx", "version": "1.0.0",
           "description": "unit test", "values": "{}", "repo_id": rid or None}
    r = call("POST", "/api/appstore/templates", tpl)
    check("添加模板", r.get("code") == 0, str(r))
    tpls = call("GET", "/api/appstore/templates")["data"]
    thit = next((x for x in tpls if x["name"] == "test-tpl"), None)
    check("模板出现在列表", thit is not None, str(tpls))
    tid = thit["id"] if thit else 0

    print("== 清理 ==")
    if tid:
        check("删除模板", call("DELETE", "/api/appstore/templates/%d" % tid).get("code") == 0)
    if rid:
        check("删除仓库", call("DELETE", "/api/appstore/repos/%d" % rid).get("code") == 0)

    print("\n结果: %d/%d 通过" % (PASS, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
