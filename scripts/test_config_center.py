#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置中心专项验证（通用化/可移植）：品牌、配置来源、模板、导入导出、连接测试、K8s 外部接入配置。

用法: python scripts/test_config_center.py [base_url]
"""
import json
import sys
import urllib.request
import urllib.error

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://192.168.43.5:30888").rstrip("/")
TOKEN = ""
PASS = 0
FAIL = 0


def req(path, method="GET", body=None, token=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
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
        return
    TOKEN = r["data"]["token"]

    print("=== 品牌（无需登录）===")
    r = req("/api/config/branding")  # 不带 token
    check("品牌接口公开可读", r.get("code") == 0 and "name" in r.get("data", {}), str(r.get("data", {}).get("name")))
    orig = r["data"]

    print("=== 配置结构 ===")
    r = req("/api/config/schema", token=TOKEN)
    groups = r.get("data", {}).get("groups", [])
    check("配置分组(7组)", len(groups) >= 7, "groups=%d" % len(groups))
    all_items = [i for g in groups for i in g["items"]]
    check("配置项含类型/来源/密钥标记", all("type" in i and "source" in i and "secret" in i for i in all_items), "items=%d" % len(all_items))
    check("模板列表(4个)", len(r.get("data", {}).get("templates", [])) >= 4)

    print("=== 品牌修改与即时生效 ===")
    r = req("/api/config/values", "PUT", {"values": {"platform_name": "TestCloud", "platform_logo": "TC"}}, TOKEN)
    check("保存品牌配置", r.get("code") == 0 and "platform_name" in r.get("data", {}).get("updated", []))
    r = req("/api/config/branding")
    check("品牌即时生效", r["data"]["name"] == "TestCloud" and r["data"]["logo"] == "TC", str(r["data"]["name"]))
    r = req("/api/config/schema", token=TOKEN)
    brand_items = [i for g in groups for i in g["items"] if i["key"] == "platform_name"]
    pn = [i for g in r["data"]["groups"] for i in g["items"] if i["key"] == "platform_name"][0]
    check("来源标识为 database", pn["source"] == "database", pn["source"])

    print("=== 导入导出 ===")
    r = req("/api/config/export", token=TOKEN)
    doc = r.get("data", {})
    check("导出文档格式", doc.get("kind") == "CloudOpsConfig" and isinstance(doc.get("settings"), dict))
    check("导出品牌值正确", doc["settings"].get("platform_name") == "TestCloud")
    r2 = req("/api/config/export?secrets=1", token=TOKEN)
    check("完整导出含密钥开关", r2.get("data", {}).get("include_secrets") is True)
    # 脱敏导出：密钥不应为真实值（此处仅验证结构存在）
    check("密钥字段存在", "os_password" in doc["settings"] and "agent_token" in doc["settings"])
    # 导入修改品牌
    imp = {"kind": "CloudOpsConfig", "version": 1, "settings": {"platform_name": "ImportedCloud", "platform_subtitle": "迁移测试"}}
    r = req("/api/config/import", "POST", {"content": imp}, TOKEN)
    check("导入配置", r.get("code") == 0 and "platform_name" in r.get("data", {}).get("updated", []), r.get("msg", ""))
    r = req("/api/config/branding")
    check("导入后品牌生效", r["data"]["name"] == "ImportedCloud", r["data"]["name"])
    # YAML 导入
    yaml_text = "kind: CloudOpsConfig\nversion: 1\nsettings:\n  platform_logo: YAML\n"
    r = req("/api/config/import", "POST", {"content": yaml_text, "format": "yaml"}, TOKEN)
    check("YAML 导入", r.get("code") == 0, r.get("msg", ""))
    r = req("/api/config/branding")
    check("YAML 导入生效", r["data"]["logo"] == "YAML", r["data"]["logo"])

    print("=== 环境模板 ===")
    r = req("/api/config/templates/minimal/apply", "POST", {}, TOKEN)
    check("套用最小模式模板", r.get("code") == 0 and r.get("data", {}).get("template") == "minimal", r.get("msg", ""))

    print("=== 连接测试 ===")
    r = req("/api/config/test/branding", token=TOKEN)
    check("单组连接测试", r.get("code") == 0 and r.get("data", {}).get("ok") is True)
    r = req("/api/config/test", token=TOKEN)
    check("全部连接测试", r.get("code") == 0 and "results" in r.get("data", {}), "ok=%s" % r.get("data", {}).get("ok"))

    print("=== 恢复原品牌 ===")
    req("/api/config/values", "PUT", {"values": {"platform_name": orig.get("name", "CloudOps"), "platform_logo": orig.get("logo", "CO"), "platform_subtitle": orig.get("subtitle", "云管平台")}}, TOKEN)
    r = req("/api/config/branding")
    check("品牌已恢复", r["data"]["name"] == orig.get("name"), r["data"]["name"])

    print("\n=== 汇总 ===")
    print("PASS=%d FAIL=%d TOTAL=%d" % (PASS, FAIL, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
