# -*- coding: utf-8 -*-
"""CloudOps 平台 API 冒烟测试（本地执行，访问 http://192.168.43.5:30888）"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://192.168.43.5:30888"
TOKEN = ""


def call(path, method="GET", body=None, timeout=60):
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
        return {"code": e.code, "msg": e.read().decode()[:300]}
    if j.get("code") != 0:
        return {"__err__": j.get("msg", "unknown")}
    return j.get("data")


def check(name, path, test=None):
    d = call(path)
    if isinstance(d, dict) and "__err__" in d:
        print("[FAIL] %-34s %s" % (name, d["__err__"][:200]))
        return None
    if test:
        try:
            ok = test(d)
            print("[%s] %-34s %s" % ("OK  " if ok else "WARN", name, ok if not isinstance(ok, bool) else ""))
        except Exception as e:
            print("[WARN] %-34s check error: %s" % (name, e))
    else:
        print("[OK  ] %-34s len=%s" % (name, len(d) if hasattr(d, "__len__") else "-"))
    return d


def main():
    global TOKEN
    r = call("/api/login", "POST", {"username": "admin", "password": "Xiong123456"})
    if not isinstance(r, dict) or "token" not in r:
        print("LOGIN FAIL:", r)
        sys.exit(1)
    TOKEN = r["token"]
    print("[OK  ] login -> user=%s token=%s..." % (r["user"], TOKEN[:8]))

    ov = check("overview", "/api/overview", lambda d: "iaas=%s k8s=%s saas=%s host=%s alerts=%s" % (
        d.get("iaas", {}).get("servers_total"), d.get("k8s", {}).get("nodes"),
        d.get("saas", {}).get("services_active"), "ok" if not d.get("host", {}).get("error") else d["host"]["error"],
        d.get("alerts", {}).get("active")))

    print("--- I 层")
    check("iaas servers", "/api/iaas/servers", lambda d: "%d servers: %s" % (len(d), [s["name"] for s in d]))
    check("iaas images", "/api/iaas/images", lambda d: "%d images" % len(d))
    check("iaas flavors", "/api/iaas/flavors", lambda d: "%d flavors" % len(d))
    check("iaas networks", "/api/iaas/networks", lambda d: "%d nets" % len(d))
    check("iaas floatingips", "/api/iaas/floatingips", lambda d: "%d fips" % len(d))
    check("iaas routers", "/api/iaas/routers", lambda d: "%d routers" % len(d))
    check("iaas projects", "/api/iaas/projects", lambda d: [p["name"] for p in d])
    check("iaas quotas", "/api/iaas/quotas?project=mm-2", lambda d: "nova keys=%d neutron keys=%d" % (len(d.get("nova", {})), len(d.get("neutron", {}))))

    print("--- P 层")
    check("k8s nodes", "/api/k8s/nodes", lambda d: ["%s ready=%s cpu=%s%% mem=%s%%" % (n["name"], n["ready"], n["cpu_pct"], n["mem_pct"]) for n in d])
    check("k8s namespaces", "/api/k8s/namespaces", lambda d: [n["name"] for n in d])
    check("k8s pods", "/api/k8s/pods", lambda d: "%d pods" % len(d))
    check("k8s deployments", "/api/k8s/deployments", lambda d: ["%s/%s %s/%s" % (x["namespace"], x["name"], x["ready"], x["replicas"]) for x in d])
    check("k8s services", "/api/k8s/services", lambda d: "%d services" % len(d))
    check("k8s events", "/api/k8s/events?limit=5", lambda d: "%d events" % len(d))
    check("k8s versions", "/api/k8s/versions", lambda d: "%d versions" % len(d))

    print("--- S 层")
    check("saas database", "/api/saas/database", lambda d: "mariadb=%s conn=%s qps=%s dbs=%d backups=%d" % (
        d["status"]["active"], d["status"]["threads_connected"], d["status"]["qps"], len(d["databases"]), len(d["backups"])))
    check("saas tables keystone", "/api/saas/database/tables?db=keystone", lambda d: "%d tables" % len(d))
    mw = check("saas middleware", "/api/saas/middleware", lambda d: "rmq=%s queues=%s mc=%s ovs=%s svcs=%d" % (
        "ok" if not d.get("rabbitmq", {}).get("error") else d["rabbitmq"]["error"],
        len(d.get("rabbitmq", {}).get("queues", [])),
        "ok" if not d.get("memcached", {}).get("error") else "err",
        "ok" if not d.get("ovs", {}).get("error") else "err",
        len(d.get("services", []))))
    check("saas trend", "/api/saas/trend?minutes=60", lambda d: "metrics=%d non-empty=%d" % (
        len(d["metrics"]), sum(1 for v in d["metrics"].values() if v)))

    print("--- 监控 / 告警")
    check("monitor trend 1h", "/api/monitor/trend?range=1h", lambda d: {k: len(v) for k, v in d["series"].items()})
    check("monitor targets", "/api/monitor/targets", lambda d: "%d targets, up=%d" % (len(d), sum(1 for t in d if t["health"] == "up")))
    check("monitor rules", "/api/monitor/rules", lambda d: "%d rules" % len(d))
    check("alerts", "/api/alerts", lambda d: "alerts=%d silences=%d rules=%d history=%d" % (
        len(d["alerts"]), len(d["silences"]), len(d["rules"]), len(d["history"])))

    print("--- 流水线")
    check("pipelines", "/api/pipelines", lambda d: "%d pipelines" % len(d))
    check("pipeline runs", "/api/pipelines/runs", lambda d: "%d runs" % len(d))
    check("audit", "/api/audit?limit=10", lambda d: "%d logs" % len(d))


if __name__ == "__main__":
    main()
