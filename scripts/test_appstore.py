#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CloudOps 应用商店（Helm 仓库 / 应用模板 / 应用实例）专项验证。"""
import json
import sys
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

    print("== 分页与搜索 ==")
    r = call("GET", "/api/appstore/repos?paged=1&limit=10&offset=0")
    d = r.get("data") or {}
    check("仓库分页结构", r.get("code") == 0 and isinstance(d.get("rows"), list)
          and "total" in d and d.get("limit") == 10, str(r))
    r = call("GET", "/api/appstore/repos?paged=1&keyword=zzz-no-such-repo")
    check("仓库搜索无匹配", r.get("code") == 0 and (r.get("data") or {}).get("total") == 0, str(r))

    all_repos = call("GET", "/api/appstore/repos")["data"] or []
    chart_repo = next((x for x in all_repos if x.get("chart_count", 0) > 0), None)
    if chart_repo:
        base_q = "/api/appstore/repos/%d/charts?paged=1" % chart_repo["id"]
        r = call("GET", base_q + "&limit=2&offset=0")
        d = r.get("data") or {}
        total_charts = d.get("total", 0)
        check("图表分页 limit=2", r.get("code") == 0 and len(d.get("rows", [])) == 2
              and d.get("limit") == 2 and total_charts >= 2, str(r)[:200])
        r = call("GET", base_q + "&limit=2&offset=2")
        d2 = r.get("data") or {}
        rows1 = (call("GET", base_q + "&limit=2&offset=0").get("data") or {}).get("rows", [])
        rows2 = d2.get("rows", [])
        check("图表翻页内容不同", r.get("code") == 0 and len(rows2) >= 1
              and rows2[0].get("name") != rows1[0].get("name"), str(r)[:200])
        r = call("GET", base_q + "&limit=2&keyword=zzz-no-such-chart")
        check("图表搜索无匹配", r.get("code") == 0 and (r.get("data") or {}).get("total") == 0, str(r))
        first_name = (rows1[0].get("name") or "") if rows1 else ""
        if first_name:
            r = call("GET", base_q + "&limit=5&keyword=" + urllib.parse.quote(first_name))
            d3 = r.get("data") or {}
            check("图表搜索命中", r.get("code") == 0 and d3.get("total", 0) >= 1
                  and any(first_name.lower() in (x.get("name") or "").lower() for x in d3.get("rows", [])), str(r)[:200])

    pg_tpl_ids = []
    for i in range(1, 4):
        r = call("POST", "/api/appstore/templates", {
            "name": "test-tpl-pg-%d" % i, "chart": "nginx", "version": "1.0.%d" % i,
            "description": "pager test", "values": "{}",
        })
        if r.get("code") == 0 and (r.get("data") or {}).get("id"):
            pg_tpl_ids.append(r["data"]["id"])
    check("创建分页测试模板", len(pg_tpl_ids) == 3)
    r = call("GET", "/api/appstore/templates?paged=1&limit=2&offset=0&keyword=test-tpl-pg")
    d = r.get("data") or {}
    check("模板分页第1页", r.get("code") == 0 and d.get("total") == 3 and len(d.get("rows", [])) == 2, str(r)[:200])
    r = call("GET", "/api/appstore/templates?paged=1&limit=2&offset=2&keyword=test-tpl-pg")
    d = r.get("data") or {}
    check("模板分页第2页", r.get("code") == 0 and d.get("total") == 3 and len(d.get("rows", [])) == 1, str(r)[:200])
    r = call("GET", "/api/appstore/templates?paged=1&keyword=test-tpl-pg-3")
    d = r.get("data") or {}
    check("模板搜索", r.get("code") == 0 and d.get("total") == 1
          and (d.get("rows") or [{}])[0].get("name") == "test-tpl-pg-3", str(r)[:200])
    r = call("GET", "/api/appstore/templates?paged=1&limit=abc&offset=-5")
    d = r.get("data") or {}
    check("分页参数容错", r.get("code") == 0 and d.get("limit", 0) > 0 and d.get("offset") == 0, str(r)[:200])
    for xid in pg_tpl_ids:
        call("DELETE", "/api/appstore/templates/%d" % xid)

    pg_inst_ids = []
    for i in range(1, 4):
        r = call("POST", "/api/appstore/instances", {
            "name": "test-inst-pg-%d" % i, "chart": "nginx", "version": "1.0",
            "namespace": "default", "values": "{}",
        })
        if r.get("code") == 0 and (r.get("data") or {}).get("id"):
            pg_inst_ids.append(r["data"]["id"])
        else:
            break
    if len(pg_inst_ids) == 3:
        r = call("GET", "/api/appstore/instances?paged=1&limit=2&offset=0&keyword=test-inst-pg")
        d = r.get("data") or {}
        check("实例分页第1页", r.get("code") == 0 and d.get("total") == 3 and len(d.get("rows", [])) == 2, str(r)[:200])
        r = call("GET", "/api/appstore/instances?paged=1&limit=2&offset=2&keyword=test-inst-pg")
        d = r.get("data") or {}
        check("实例分页第2页", r.get("code") == 0 and d.get("total") == 3 and len(d.get("rows", [])) == 1, str(r)[:200])
        r = call("GET", "/api/appstore/instances?paged=1&keyword=test-inst-pg-2")
        d = r.get("data") or {}
        check("实例搜索", r.get("code") == 0 and d.get("total") == 1
              and (d.get("rows") or [{}])[0].get("name") == "test-inst-pg-2", str(r)[:200])
    else:
        check("创建分页测试实例", False, "%d/3" % len(pg_inst_ids))
    for xid in pg_inst_ids:
        call("DELETE", "/api/appstore/instances/%d" % xid)

    print("\n结果: %d/%d 通过" % (PASS, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
