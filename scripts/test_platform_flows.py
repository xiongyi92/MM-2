# -*- coding: utf-8 -*-
"""CloudOps 平台端到端写操作测试：流水线 / 升级 / 回滚 / 扩缩容 / 备份 / 中间件 / 告警静默"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://192.168.43.5:30888"
TOKEN = ""


def call(path, method="GET", body=None, timeout=120):
    headers = {"Accept": "application/json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"__err__": "HTTP %s %s" % (e.code, e.read().decode()[:200])}
    if j.get("code") != 0:
        return {"__err__": j.get("msg", "unknown")}
    return j.get("data")


def wait_run(run_id, max_wait=420):
    t0 = time.time()
    r = None
    while time.time() - t0 < max_wait:
        r = call("/api/pipelines/runs/%d" % run_id)
        if isinstance(r, dict) and "__err__" in r:
            return r
        if r["status"] not in ("running", "pending"):
            return r
        time.sleep(4)
    return r


def show_run(run):
    print("  run #%s [%s] %s (%ss)" % (run["id"], run["status"], run["pipeline_name"],
                                        int((time.mktime(time.strptime(run["finished_at"], "%Y-%m-%d %H:%M:%S")) -
                                             time.mktime(time.strptime(run["started_at"], "%Y-%m-%d %H:%M:%S")))) if run.get("finished_at") else -1))
    for s in run["steps"]:
        print("    - %-26s %-8s %s" % (s["name"], s["status"], (s["detail"] or "")[:100]))


def main():
    global TOKEN
    r = call("/api/login", "POST", {"username": "admin", "password": "Xiong123456"})
    if "__err__" in r:
        print("LOGIN FAIL", r); sys.exit(1)
    TOKEN = r["token"]
    print("[OK] login")

    # ---------- 1. 部署流水线 ----------
    print("\n=== 1. 部署流水线：部署 cloudops-demo (nginx:alpine) ===")
    pls = call("/api/pipelines")
    pl = next((p for p in pls if p["name"] == "部署-cloudops-demo"), None)
    body = {"name": "部署-cloudops-demo", "type": "deploy", "app": "cloudops-demo", "namespace": "default",
            "image": "nginx:alpine", "replicas": 1, "port": 80, "service_type": "ClusterIP",
            "description": "平台演示应用：nginx（由部署流水线创建）"}
    if pl:
        pl = call("/api/pipelines/%d" % pl["id"], "PUT", body)
    else:
        pl = call("/api/pipelines", "POST", body)
    if "__err__" in pl:
        print("  FAIL create pipeline:", pl); sys.exit(1)
    print("  pipeline id=%s name=%s" % (pl["id"], pl["name"]))
    rr = call("/api/pipelines/%d/run" % pl["id"], "POST", {})
    if "__err__" in rr:
        print("  FAIL run:", rr); sys.exit(1)
    run = wait_run(rr["run_id"])
    show_run(run)
    deploy_ok = run["status"] == "success"

    # ---------- 2. 升级流水线 ----------
    print("\n=== 2. 升级流水线：cloudops-demo 升级到 nginx:1.27-alpine ===")
    pls = call("/api/pipelines")
    upl = next((p for p in pls if p["name"] == "升级-cloudops-demo"), None)
    body2 = {"name": "升级-cloudops-demo", "type": "upgrade", "app": "cloudops-demo", "namespace": "default",
             "image": "nginx:1.27-alpine", "replicas": 1, "port": 80, "service_type": "ClusterIP",
             "description": "升级 nginx 到 1.27-alpine"}
    if upl:
        upl = call("/api/pipelines/%d" % upl["id"], "PUT", body2)
    else:
        upl = call("/api/pipelines", "POST", body2)
    if "__err__" in upl:
        print("  FAIL create upgrade pipeline:", upl)
    else:
        print("  pipeline id=%s name=%s" % (upl["id"], upl["name"]))
        rr2 = call("/api/pipelines/%d/run" % upl["id"], "POST", {})
        if "__err__" in rr2:
            print("  FAIL run:", rr2)
        else:
            run2 = wait_run(rr2["run_id"])
            show_run(run2)
            print("  升级结果:", run2["status"])

    # ---------- 3. 版本历史 + 回滚 ----------
    print("\n=== 3. 版本历史与回滚（回到 nginx:alpine） ===")
    vers = call("/api/k8s/versions?app=cloudops-demo&namespace=default")
    print("  历史版本数:", len(vers))
    for v in vers[:5]:
        print("   #%s %s -> %s [%s] %s" % (v["id"], v["previous_image"] or "-", v["image"], v["status"], v["note"]))
    rb = call("/api/k8s/deployments/default/cloudops-demo/rollback", "POST", {"image": "nginx:alpine"}, timeout=240)
    print("  回滚:", "OK " + rb["detail"] if isinstance(rb, dict) and not rb.get("__err__") else rb)

    # ---------- 4. 扩缩容 / 重启 ----------
    print("\n=== 4. 扩缩容与滚动重启 ===")
    sc = call("/api/k8s/deployments/default/cloudops-demo/scale", "POST", {"replicas": 2})
    print("  scale->2:", sc)
    time.sleep(25)
    deps = call("/api/k8s/deployments")
    d = next((x for x in deps if x["name"] == "cloudops-demo"), None)
    print("  当前状态: %s/%s ready=%s image=%s" % (d["name"], d["replicas"], d["ready"], d["images"][0]) if d else "  未找到")
    print("  scale->1:", call("/api/k8s/deployments/default/cloudops-demo/scale", "POST", {"replicas": 1}))
    print("  restart:", call("/api/k8s/deployments/default/cloudops-demo/restart", "POST", {}))

    # ---------- 5. 数据库备份 ----------
    print("\n=== 5. 数据库备份（keystone） ===")
    bk = call("/api/saas/database/backup", "POST", {"db": "keystone"}, timeout=180)
    if isinstance(bk, dict) and "__err__" in bk:
        print("  FAIL backup:", bk)
    else:
        print("  备份完成: %s (%.1f KB, %ss)" % (bk["name"], bk["size"] / 1024.0, bk["duration"]))
    bks = call("/api/saas/database/backups")
    print("  备份列表:", [(b["name"], "%.1fKB" % (b["size"] / 1024.0)) for b in bks[:3]])

    # ---------- 6. RabbitMQ 队列管理 ----------
    print("\n=== 6. RabbitMQ 队列管理 ===")
    print("  create:", call("/api/saas/rabbitmq/queues", "POST", {"name": "cloudops.smoke", "vhost": "/", "durable": True}))
    mw = call("/api/saas/middleware")
    found = any(q["name"] == "cloudops.smoke" for q in mw["rabbitmq"]["queues"])
    print("  队列创建后存在:", found)
    print("  purge:", call("/api/saas/rabbitmq/queues/%2F/cloudops.smoke/purge", "POST", {}))
    print("  delete:", call("/api/saas/rabbitmq/queues/%2F/cloudops.smoke", "DELETE"))
    mw = call("/api/saas/middleware")
    print("  删除后仍存在:", any(q["name"] == "cloudops.smoke" for q in mw["rabbitmq"]["queues"]))

    # ---------- 7. 告警静默 ----------
    print("\n=== 7. 告警静默创建与删除 ===")
    al = call("/api/alerts")
    target = next((a for a in al["alerts"] if a["state"] == "active"), None)
    if target:
        sil = call("/api/alerts/silences", "POST", {"alertname": target["alertname"], "instance": target["instance"], "duration": 600, "comment": "冒烟测试静默"})
        print("  创建静默:", sil)
        al2 = call("/api/alerts")
        print("  静默规则数:", len(al2["silences"]), "活跃告警 silenced:", [a["alertname"] for a in al2["alerts"] if a["silenced"]])
        if isinstance(sil, dict) and sil.get("id"):
            print("  删除静默:", call("/api/alerts/silences/" + sil["id"], "DELETE"))
    else:
        print("  当前无活跃告警，跳过静默测试")

    # ---------- 8. 服务重启（低风险） ----------
    print("\n=== 8. 系统服务重启（grafana-server） ===")
    rs = call("/api/saas/services/restart", "POST", {"name": "grafana-server"}, timeout=120)
    print("  restart:", {k: rs.get(k) for k in ("name", "active", "duration", "error")} if isinstance(rs, dict) and "__err__" not in rs else rs)

    # ---------- 9. 审计 ----------
    print("\n=== 9. 审计日志 ===")
    logs = call("/api/audit?limit=15")
    for l in logs[:12]:
        print("  %s %-10s %-14s %s" % (l["ts"][11:], l["user"], l["action"], l["target"]))

    print("\n=== 完成 ===")


if __name__ == "__main__":
    main()
