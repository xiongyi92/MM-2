# -*- coding: utf-8 -*-
"""CloudOps 平台 R1–R7 增强功能专项验证（本地执行，访问 http://192.168.43.5:30888）
覆盖：系统配置/组件监控配置/通用流水线(deploy|sts|bundle)/部署包上传/数据库查询与日志/
     中间件动态配置/Memcached 键值/OVS 流表/VNC 控制台/数据后端 MariaDB/主题与提示音。
用法：python scripts/test_platform_r1_r7.py [section ...]
  sections: settings monitor pipeline db logs r1r2 middleware vnc storage theme
"""
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

BASE = "http://192.168.43.5:30888"
TOKEN = ""
RESULTS = []


def call(path, method="GET", body=None, timeout=120, raw=False, raw_body=None, ctype=None):
    headers = {"Accept": "application/json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    data = None
    if raw_body is not None:
        data = raw_body
        if ctype:
            headers["Content-Type"] = ctype
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            content = r.read()
            if raw:
                return content
            j = json.loads(content.decode())
    except urllib.error.HTTPError as e:
        return {"__err__": "HTTP %s %s" % (e.code, e.read().decode("utf-8", "replace")[:300])}
    except Exception as e:
        return {"__err__": str(e)[:200]}
    if j.get("code") != 0:
        return {"__err__": j.get("msg", "unknown")}
    return j.get("data")


def is_err(d):
    return isinstance(d, dict) and "__err__" in d


def rep(group, name, ok, detail=""):
    RESULTS.append((group, name, ok, str(detail)[:260]))
    print("  [%s] %-40s %s" % ("PASS" if ok else "FAIL", name, str(detail)[:260]))


def sect(t):
    print("\n===== %s =====" % t)


def wait_run(run_id, max_wait=300):
    t0 = time.time()
    r = None
    while time.time() - t0 < max_wait:
        r = call("/api/pipelines/runs/%d" % run_id)
        if is_err(r):
            return r
        if r["status"] not in ("running", "pending"):
            return r
        time.sleep(3)
    return r


def show_run(run):
    for s in run.get("steps", []):
        print("      - %-22s %-8s %s" % (s["name"], s["status"], (s["detail"] or "")[:110]))


# ---------------- settings ----------------
def t_settings():
    sect("R1 系统配置 / 组件配置")
    d = call("/api/settings")
    if is_err(d):
        rep("settings", "GET /api/settings", False, d); return
    groups = [g["group"] for g in d["groups"]]
    keys = [i["key"] for g in d["groups"] for i in g["items"]]
    rep("settings", "GET /api/settings 分组", len(groups) >= 4, "groups=%s keys=%d" % (groups, len(keys)))
    rep("settings", "密钥掩码", all(i["value"] == "******" for g in d["groups"] for i in g["items"] if i["secret"] and i["is_set"]), "secret items masked")
    # 修改主题 + 保存 + 读回用户偏好接口（platform 字段）
    r = call("/api/settings", "PUT", {"settings": {"theme": "light", "alert_sound": "1"}})
    rep("settings", "PUT theme=light alert_sound=1", not is_err(r) and "theme" in r.get("updated", []), r)
    d2 = call("/api/settings")
    rep("settings", "读回 platform 偏好", d2["platform"]["theme"] == "light" and d2["platform"]["sound"] is True, d2["platform"])
    # 非法主题
    r = call("/api/settings", "PUT", {"settings": {"theme": "blue"}})
    rep("settings", "拒绝非法主题", is_err(r), r)
    # 连通测试
    t = call("/api/settings/test", "POST", {"component": "", "values": {}})
    if not is_err(t):
        res = t["results"]
        rep("settings", "组件连通测试(全部)", all(v["ok"] for v in res.values()), {k: (v["ok"], v["detail"][:60]) for k, v in res.items()})
    else:
        rep("settings", "组件连通测试(全部)", False, t)
    # 恢复 dark / 保留 sound
    call("/api/settings", "PUT", {"settings": {"theme": "dark"}})


# ---------------- monitor ----------------
def t_monitor():
    sect("R1 监控配置：指标自定义 + 告警规则热加载")
    m = call("/api/monitor/metrics")
    rep("monitor", "GET /api/monitor/metrics", not is_err(m) and len(m.get("metrics", [])) > 0, "count=%s custom=%s" % (len(m.get("metrics", [])), m.get("custom") if not is_err(m) else m))
    if is_err(m):
        return
    base = m["metrics"]
    # 新增一个自定义指标（主机运行进程数 node_procs_running 或 go_goroutines）
    extra = {"key": "cloudops_demo_mem", "title": "主机可用内存(自定义)", "expr": "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100",
             "unit": "%", "color": "#22d3ee", "pct": True}
    items = [{"key": x["key"], "title": x["title"], "expr": x["expr"], "unit": x.get("unit", ""), "color": x.get("color", ""), "pct": x.get("pct", False)} for x in base] + [extra]
    r = call("/api/monitor/metrics", "PUT", {"metrics": items})
    ok = (not is_err(r)) and any(x["key"] == "cloudops_demo_mem" for x in r["metrics"]) and r["custom"]
    rep("monitor", "PUT 自定义指标(新增1项)", ok, r if is_err(r) else "count=%d custom=%s" % (len(r["metrics"]), r["custom"]))
    tr = call("/api/monitor/trend?range=1h")
    if not is_err(tr):
        has = "cloudops_demo_mem" in tr["series"] and len(tr["series"]["cloudops_demo_mem"]) > 0
        rep("monitor", "趋势接口返回自定义指标", has, "series keys=%s metrics=%d errors=%s" % (sorted(tr["series"].keys()), len(tr.get("metrics", [])), tr.get("errors")))
    else:
        rep("monitor", "趋势接口返回自定义指标", False, tr)
    # 恢复默认
    r = call("/api/monitor/metrics", "PUT", {"reset": True})
    rep("monitor", "恢复默认指标", not is_err(r) and r["custom"] is False and len(r["metrics"]) == len(base), r if is_err(r) else "count=%d" % len(r["metrics"]))

    # 告警规则
    ar = call("/api/monitor/alert-rules")
    rep("monitor", "GET /api/monitor/alert-rules", not is_err(ar), ar if is_err(ar) else "rules=%d custom=%s file=%s" % (len(ar["rules"]), ar["custom"], ar["file"]))
    if is_err(ar):
        return
    rule = {"name": "CloudOpsDemoHighLoad", "expr": "node_load1 > 999", "duration": "5m", "severity": "info",
            "summary": "演示规则：负载超过 999", "description": "由平台验证脚本添加，不会被触发"}
    r = call("/api/monitor/alert-rules", "PUT", {"rules": [rule]})
    if is_err(r):
        rep("monitor", "PUT 自定义告警规则", False, r)
    else:
        sync = r.get("sync", {})
        prom = sync.get("prometheus") or {}
        rep("monitor", "PUT 自定义告警规则", len(r["rules"]) == 1, "custom=%s promtool_err=%r sync.error=%r prometheus=%s" % (r["custom"], sync.get("promtool_error"), sync.get("error"), json.dumps(prom, ensure_ascii=False)[:160]))
    base_rules = call("/api/monitor/rules")
    base_cnt = len(base_rules) if not is_err(base_rules) else -1
    rules = call("/api/monitor/rules")
    found = (not is_err(rules)) and any("CloudOpsDemoHighLoad" in json.dumps(x) for x in rules)
    rep("monitor", "Prometheus 已加载新规则", found, "rules %s -> %d" % (base_cnt, len(rules) if not is_err(rules) else -1))
    r = call("/api/monitor/alert-rules", "PUT", {"reset": True})
    sync = r.get("sync", {}) if not is_err(r) else {}
    rep("monitor", "恢复默认告警规则(占位规则已热加载)", not is_err(r) and r["rules"] == [] and not any(x.get("name") == "CloudOpsDemoHighLoad" for x in r["rules"]) and (sync.get("prometheus") or {}).get("reloaded") is True, "sync=%s" % json.dumps(sync, ensure_ascii=False)[:200])
    rules = call("/api/monitor/rules")
    gone = (not is_err(rules)) and not any("CloudOpsDemoHighLoad" in json.dumps(x) for x in rules) and len(rules) == base_cnt
    rep("monitor", "Prometheus 已移除验证规则", gone, "rules=%d (基线 %d)" % (len(rules) if not is_err(rules) else -1, base_cnt))


# ---------------- pipeline ----------------
BUNDLE_YAML = """apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ .Release.Name }}-cfg
data:
  APP_ENV: "{{ .Values.env }}"
  GREETING: "hello from bundle"
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}
  labels: {app: {{ .Release.Name }}}
spec:
  replicas: {{ .Values.replicaCount }}
  selector:
    matchLabels: {app: {{ .Release.Name }}}
  template:
    metadata:
      labels: {app: {{ .Release.Name }}}
    spec:
      containers:
      - name: web
        image: {{ .Values.image.repository }}:{{ .Values.image.tag }}
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: {{ .Release.Name }}
spec:
  selector: {app: {{ .Release.Name }}}
  ports:
  - port: 80
    targetPort: 80
"""
BUNDLE_VALUES = """replicaCount: 1
env: prod
image:
  repository: nginx
  tag: alpine
"""


def make_bundle_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("templates/app.yaml", BUNDLE_YAML)
        z.writestr("values.yaml", BUNDLE_VALUES)
    return buf.getvalue()


def t_pipeline(keep=False):
    sect("R1 通用流水线：StatefulSet / 部署包 bundle / 自定义步骤")
    meta = call("/api/pipelines/meta")
    rep("pipeline", "GET /api/pipelines/meta", not is_err(meta) and len(meta["step_actions"]) >= 10, "app_types=%d step_actions=%d" % (len(meta.get("app_types", [])), len(meta.get("step_actions", []))))

    # --- 上传部署包（zip：Helm 风格模板 + values）
    data = make_bundle_zip()
    r = call("/api/bundles/upload?name=" + urllib.parse.quote("cloudops-demo-bundle.zip"), "POST", raw_body=data, ctype="application/octet-stream")
    nres = len(r.get("summary", {}).get("resources", [])) if isinstance(r, dict) and not is_err(r) else 0
    rep("pipeline", "上传部署包 zip(bundle)", not is_err(r) and not r.get("error") and nres >= 3, r if is_err(r) else "type=%s resources=%s kinds=%s app=%s values=%s" % (r["type"], nres, r["summary"]["kind_counts"], r["summary"].get("app_name"), r.get("values")))
    lst = call("/api/bundles")
    rep("pipeline", "GET /api/bundles 列表", not is_err(lst) and any(b["name"] == "cloudops-demo-bundle.zip" for b in lst), [b["name"] for b in lst] if not is_err(lst) else lst)
    # 上传 YAML 单文件部署包
    yml = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: cloudops-yaml-cm\ndata:\n  k: v\n"
    r2 = call("/api/bundles/upload?name=cloudops-demo-cm.yaml", "POST", raw_body=yml.encode(), ctype="application/yaml")
    rep("pipeline", "上传部署包 yaml 单文件", not is_err(r2) and r2["type"] == "yaml" and not r2.get("error"), r2 if is_err(r2) else "type=%s summary=%s" % (r2["type"], r2["summary"]))
    # 预览渲染
    pv = call("/api/bundles/preview", "POST", {"yaml": BUNDLE_YAML.replace("{{ .Release.Name }}", "demo").replace("{{ .Values.replicaCount }}", "2").replace("{{ .Values.image.repository }}", "nginx").replace("{{ .Values.image.tag }}", "alpine").replace("{{ .Values.env }}", "prod"), "namespace": "default"})
    rep("pipeline", "POST /api/bundles/preview", not is_err(pv) and pv["count"] == 3, pv)
    # --- 创建 bundle 部署流水线（默认步骤自动生成）
    body = {"name": "验证-bundle部署", "type": "deploy", "app_type": "bundle", "app": "cloudops-bundle-demo", "namespace": "default",
            "bundle": "cloudops-demo-bundle.zip", "image": "", "replicas": 1, "port": 80, "service_type": "ClusterIP",
            "description": "验证脚本：部署包流水线"}
    if body["app_type"] not in ("deploy", "sts", "custom"):
        body["app_type"] = "custom"
    pls = call("/api/pipelines")
    old = next((p for p in pls if p["name"] == body["name"]), None)
    pl = call("/api/pipelines/%d" % old["id"], "PUT", body) if old else call("/api/pipelines", "POST", body)
    pln = body["app"]
    det = call("/api/bundles/cloudops-demo-bundle.zip?namespace=default")
    rep("pipeline", "GET /api/bundles/{name} 渲染清单", (not is_err(det)) and det["manifests"]["docs"] and len(det["manifests"]["docs"]) == 3 and any(isinstance(x.get("spec", {}).get("selector"), dict) for x in det["manifests"]["docs"] if x.get("kind") == "Service"), [("%s/%s" % (x["kind"], x["metadata"]["name"])) for x in det["manifests"]["docs"]] if not is_err(det) else det)
    rep("pipeline", "创建/更新 bundle 流水线", not is_err(pl) and pl.get("bundle") == "cloudops-demo-bundle.zip", pl if is_err(pl) else "id=%s app_type=%s bundle=%s steps=%s" % (pl["id"], pl.get("app_type"), pl.get("bundle"), str(pl.get("steps"))[:40]))
    if is_err(pl):
        return
    # 运行：带 values 覆盖 + release_name
    rr = call("/api/pipelines/%d/run" % pl["id"], "POST", {"release_name": "bundle-rel", "values": {"replicaCount": 1, "image": {"tag": "1.27-alpine"}}})
    if is_err(rr):
        rep("pipeline", "bundle 流水线运行(values+release_name)", False, rr)
    else:
        run = wait_run(rr["run_id"])
        show_run(run)
        rep("pipeline", "bundle 流水线运行(values+release_name)", run.get("status") == "success", "status=%s run_id=%s" % (run.get("status"), rr["run_id"]))
        print("      run.params:", (run.get("params") or "")[:200])
        # 校验实际部署的镜像 tag 为覆盖值 1.27-alpine
        deps = call("/api/k8s/deployments")
        d = next((x for x in deps if x["name"] == "bundle-rel"), None) if not is_err(deps) else None
        rep("pipeline", "覆盖参数生效(replicas=1, tag=1.27-alpine)", bool(d) and d["ready"] == 1 and any("1.27-alpine" in i for i in d.get("images", [])), d if d else "deployment bundle-rel not found")
    pods = call("/api/k8s/pods")
    cm_ok = (not is_err(pods)) and any(p["name"].startswith("bundle-rel-") for p in pods)
    rep("pipeline", "bundle 创建的 Pod 运行中", cm_ok, [p["name"] for p in pods if p["name"].startswith("bundle-rel-")] if not is_err(pods) else pods)

    # --- 创建 StatefulSet 部署流水线（显式 steps）
    steps = [
        {"name": "部署 StatefulSet", "action": "statefulset", "replicas": 1, "port": 80, "env": "MODE=sts"},
        {"name": "创建 Service", "action": "service", "port": 80, "target_port": 80, "service_type": "ClusterIP"},
        {"name": "等待就绪", "action": "rollout", "kind": "StatefulSet", "timeout": 240},
        {"name": "健康检查", "action": "health"},
        {"name": "记录版本", "action": "version"},
    ]
    body2 = {"name": "验证-sts部署", "type": "deploy", "app_type": "sts", "app": "cloudops-sts-demo", "namespace": "default",
             "image": "nginx:alpine", "replicas": 1, "port": 80, "service_type": "ClusterIP", "steps": steps,
             "description": "验证脚本：StatefulSet 流水线"}
    old = next((p for p in pls if p["name"] == body2["name"]), None)
    pl2 = call("/api/pipelines/%d" % old["id"], "PUT", body2) if old else call("/api/pipelines", "POST", body2)
    st_steps = pl2.get("steps") if not is_err(pl2) else None
    if isinstance(st_steps, str):
        try:
            st_steps = json.loads(st_steps)
        except Exception:
            st_steps = []
    rep("pipeline", "创建/更新 sts 流水线(自定义步骤)", not is_err(pl2) and pl2.get("app_type") == "sts" and isinstance(st_steps, list) and len(st_steps) == 5, pl2 if is_err(pl2) else "id=%s app_type=%s steps=%d %s" % (pl2["id"], pl2.get("app_type"), len(st_steps or []), [x.get("action") for x in (st_steps or [])]))
    if not is_err(pl2):
        rr = call("/api/pipelines/%d/run" % pl2["id"], "POST", {})
        if is_err(rr):
            rep("pipeline", "sts 流水线运行", False, rr)
        else:
            run = wait_run(rr["run_id"])
            show_run(run)
            rep("pipeline", "sts 流水线运行", run.get("status") == "success", "status=%s" % run.get("status"))
        sts = call("/api/k8s/statefulsets?namespace=default")
        s = next((x for x in sts if x["name"] == "cloudops-sts-demo"), None) if not is_err(sts) else None
        rep("pipeline", "StatefulSet 已创建且就绪", bool(s) and s["ready"] == 1, s if s else (sts if is_err(sts) else "not found"))
        if s:
            # 历史 + 升级镜像 + 扩缩容
            ver = call("/api/k8s/workloads/StatefulSet/default/cloudops-sts-demo/history")
            rep("pipeline", "StatefulSet 修订历史", not is_err(ver) and len(ver) >= 1, ver if is_err(ver) else "revisions=%d current=%s" % (len(ver), ver[0].get("revision")))
            up = call("/api/k8s/statefulsets/default/cloudops-sts-demo/image", "POST", {"image": "nginx:1.27-alpine"})
            rep("pipeline", "StatefulSet 升级镜像", not is_err(up), up if is_err(up) else "old=%s new=%s" % (up.get("old_image"), up.get("new_image", "nginx:1.27-alpine")))
            time.sleep(8)
            sc = call("/api/k8s/statefulsets/default/cloudops-sts-demo/scale", "POST", {"replicas": 2})
            rep("pipeline", "StatefulSet 扩缩容 -> 2", not is_err(sc), sc)
            sts2 = call("/api/k8s/statefulsets?namespace=default")
            s2 = next((x for x in sts2 if x["name"] == "cloudops-sts-demo"), None) if not is_err(sts2) else None
            rep("pipeline", "StatefulSet 当前副本/镜像", bool(s2) and s2["replicas"] == 2 and any("1.27-alpine" in i for i in s2.get("images", [])), s2 if s2 else "?")
    # 列表校验
    pls2 = call("/api/pipelines")
    rep("pipeline", "流水线列表含 app_type/bundle", not is_err(pls2) and any(p["name"] == body["name"] for p in pls2), [(p["name"], p.get("app_type"), p.get("bundle")) for p in pls2 if p["name"].startswith("验证-")] if not is_err(pls2) else pls2)
    # 运行记录详情含 params/步骤
    runs = call("/api/pipelines/runs?limit=5")
    rep("pipeline", "运行记录列表", not is_err(runs) and len(runs) > 0, [(x["id"], x["pipeline_name"], x["status"]) for x in runs[:4]] if not is_err(runs) else runs)


def cleanup_pipeline():
    sect("清理验证用资源")
    pls = call("/api/pipelines") or []
    for p in pls:
        if p["name"].startswith("验证-"):
            print("  delete pipeline", p["name"], call("/api/pipelines/%d" % p["id"], "DELETE"))
    for name in ("bundle-rel", "cloudops-sts-demo"):
        print("  delete deploy", name, call("/api/k8s/deployments/default/%s?with_service=1" % name, "DELETE"))
        print("  delete sts", name, call("/api/k8s/statefulsets/default/%s?with_service=1" % name, "DELETE"))
    for b in ("cloudops-demo-bundle.zip", "cloudops-demo-cm.yaml"):
        print("  delete bundle", b, call("/api/bundles/" + urllib.parse.quote(b), "DELETE"))
    # 说明：bundle 部署包额外创建的 ConfigMap <release>-cfg 需在 master 上手工清理（平台无 ConfigMap 删除接口）
    print("  NOTE: 若 ConfigMap bundle-rel-cfg 残留，请在 master 执行: kubectl -n default delete cm bundle-rel-cfg")


# ---------------- db ----------------
def t_db():
    sect("R2 数据库查询 / 导出 / 变量 / 日志")
    q = call("/api/saas/database/query", "POST", {"db": "keystone", "sql": "SELECT name, enabled FROM project ORDER BY name", "limit": 5})
    rep("db", "查询 project 表", not is_err(q) and q.get("rowcount", len(q.get("rows", []))) >= 1, q if is_err(q) else "cols=%s rows=%s rowcount=%s truncated=%s" % (q.get("columns"), q.get("rows", [])[:3], q.get("rowcount"), q.get("truncated")))
    bad = call("/api/saas/database/query", "POST", {"db": "keystone", "sql": "DELETE FROM project WHERE id='x'"})
    rep("db", "拒绝写/危险 SQL", is_err(bad), bad)
    bad2 = call("/api/saas/database/query", "POST", {"db": "keystone", "sql": "SELECT 1; DROP TABLE project"})
    rep("db", "拒绝多语句", is_err(bad2), bad2)
    ex = call("/api/saas/database/export", "POST", {"db": "keystone", "sql": "SELECT id, name FROM project", "limit": 50})
    rep("db", "导出 CSV", not is_err(ex) and ex.get("rowcount", 0) >= 1 and "," in (ex.get("csv") or ""), ex if is_err(ex) else "file=%s rows=%s head=%r" % (ex.get("filename"), ex.get("rowcount"), (ex.get("csv") or "")[:80]))
    v = call("/api/saas/database/variables")
    rep("db", "GET 数据库变量(白名单)", (not is_err(v)) and len(v.get("dynamic", [])) >= 10 and "groups" in v, v if is_err(v) else "dynamic=%d groups=%s sample=%s" % (len(v.get("dynamic", [])), list(v.get("groups", {}).keys()), [x["name"] for x in v.get("dynamic", [])][:8]))
    # 动态调整：slow_query_log 开启 -> 关闭
    r1 = call("/api/saas/database/variables", "POST", {"name": "slow_query_log", "value": "ON"})
    rep("db", "动态修改变量 slow_query_log=ON", not is_err(r1), r1)
    r2 = call("/api/saas/database/variables", "POST", {"name": "long_query_time", "value": "1"})
    rep("db", "动态修改变量 long_query_time=1", not is_err(r2), r2)
    badv = call("/api/saas/database/variables", "POST", {"name": "datadir", "value": "/tmp"})
    rep("db", "拒绝非白名单变量", is_err(badv), badv)
    # 慢查询日志
    lg = call("/api/saas/database/logs?type=slow&lines=10")
    rep("db", "查看慢查询日志", not is_err(lg) and "lines" in lg, lg if is_err(lg) else "lines=%d file=%s" % (len(lg.get("lines", [])), lg.get("file") or lg.get("path")))
    rs = call("/api/saas/database/logs/slow-log", "POST", {"action": "disable"})
    rep("db", "关闭慢查询日志", not is_err(rs), rs)
    fl = call("/api/saas/database/logs/flush", "POST", {})
    rep("db", "刷新日志(FLUSH)", not is_err(fl), fl)
    er = call("/api/saas/database/logs?type=error&lines=20")
    rep("db", "查看 error 日志", not is_err(er) and "lines" in er, er if is_err(er) else "lines=%d file=%s" % (len(er.get("lines", [])), er.get("file") or er.get("path")))
    gn = call("/api/saas/database/logs?type=general&lines=10")
    rep("db", "查看 general 日志", not is_err(gn) and "lines" in gn, gn if is_err(gn) else "lines=%d file=%s enabled=%s" % (len(gn.get("lines", [])), gn.get("file") or gn.get("path"), gn.get("enabled")))
    bad3 = call("/api/saas/database/logs?type=/etc/passwd")
    rep("db", "拒绝非法日志类型", is_err(bad3), bad3)


# ---------------- middleware ----------------
def t_middleware():
    sect("R2 中间件动态配置：RabbitMQ 消息 / 参数，Memcached 键值，OVS 流表")
    # RabbitMQ：建队列 -> 发消息(host内部?) 通过管理API发布 -> peek -> 修改参数 -> 删除
    qname = "cloudops.verify.q"
    call("/api/saas/rabbitmq/queues/%%2F/%s" % qname, "DELETE")
    c = call("/api/saas/rabbitmq/queues", "POST", {"name": qname, "durable": True, "x_message_ttl": 600000, "x_max_length": 100})
    rep("middleware", "创建 RabbitMQ 队列(带参数)", not is_err(c), c)
    # 发消息需通过主机 agent 或 rabbitmqadmin；直接调用管理接口 publish
    import base64 as _b64
    pub = {"properties": {"content_type": "application/json"}, "routing_key": qname,
           "payload": json.dumps({"hello": "cloudops", "n": 1}), "payload_encoding": "string"}
    auth = _b64.b64encode(b"guest:guest").decode()
    req = urllib.request.Request("http://192.168.43.5:15672/api/exchanges/%2F/amq.default/publish", data=json.dumps({"properties": {"content_type": "application/json"}, "routing_key": qname, "payload": json.dumps({"hello": "cloudops", "n": 1}), "payload_encoding": "string"}).encode(), headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            pubres = json.loads(resp.read().decode())
    except Exception as e:
        pubres = {"error": str(e)}
    print("      publish:", pubres)
    pk = call("/api/saas/rabbitmq/queues/%%2F/%s/messages" % qname, "POST", {"count": 5, "ackmode": "ack_requeue_true"})
    rep("middleware", "查看队列消息(不消费)", not is_err(pk) and pk.get("count", 0) >= 1 and pk["messages"][0].get("payload_json", {}).get("hello") == "cloudops", pk if is_err(pk) else "count=%s first=%s" % (pk.get("count"), json.dumps(pk["messages"][0], ensure_ascii=False)[:180]))
    # 修改队列参数（删除重建）
    upd = call("/api/saas/rabbitmq/queues/%%2F/%s" % qname, "PUT", {"confirm": True, "durable": True, "x_message_ttl": 300000, "x_max_length": 200})
    rep("middleware", "修改队列参数(重建)", not is_err(upd) and upd.get("changed") is True, upd)
    mw = call("/api/saas/middleware")
    q = next((x for x in mw["rabbitmq"]["queues"] if x["name"] == qname), None) if not is_err(mw) else None
    rep("middleware", "新参数生效(查 middleware)", bool(q), q)
    # 不带 confirm 应拒绝
    noconf = call("/api/saas/rabbitmq/queues/%%2F/%s" % qname, "PUT", {"durable": False})
    rep("middleware", "修改参数需确认(拒绝)", is_err(noconf), noconf)
    call("/api/saas/rabbitmq/queues/%%2F/%s" % qname, "DELETE")

    # Memcached
    cfg = call("/api/saas/memcached/config")
    rep("middleware", "Memcached 运行配置", not is_err(cfg) and bool(cfg), cfg if is_err(cfg) else json.dumps(cfg, ensure_ascii=False)[:200])
    st = call("/api/saas/memcached/set", "POST", {"key": "cloudops:verify:k1", "value": "{\"v\": 42}", "exptime": 300})
    rep("middleware", "Memcached 写入 key", not is_err(st), st)
    gt = call("/api/saas/memcached/get?key=cloudops%3Averify%3Ak1")
    rep("middleware", "Memcached 读取 key", not is_err(gt) and "42" in json.dumps(gt), gt)
    ks = call("/api/saas/memcached/keys?limit=50")
    rep("middleware", "Memcached 键列表", not is_err(ks), ks if is_err(ks) else "keys=%s" % (ks.get("keys", ks) if isinstance(ks, dict) else ks)[:8])
    dl = call("/api/saas/memcached/delete", "POST", {"key": "cloudops:verify:k1"})
    rep("middleware", "Memcached 删除 key", not is_err(dl), dl)
    gt2 = call("/api/saas/memcached/get?key=cloudops%3Averify%3Ak1")
    rep("middleware", "删除后读取为空", (not is_err(gt2)) and not gt2.get("found", gt2.get("value")), gt2)

    # OVS 流表
    mw = call("/api/saas/middleware")
    bridges = []
    if not is_err(mw):
        ov = mw.get("ovs", {})
        bridges = [b["name"] if isinstance(b, dict) else b for b in (ov.get("bridges") or [])]
    br = "br-int" if "br-int" in bridges else (bridges[0] if bridges else "br-int")
    fl = call("/api/saas/ovs/flows?bridge=" + urllib.parse.quote(br))
    rep("middleware", "查看 OVS 流表(%s)" % br, not is_err(fl), fl if is_err(fl) else "flows=%s" % (len(fl.get("flows", [])) if isinstance(fl, dict) else len(fl)))
    add = call("/api/saas/ovs/flows", "POST", {"bridge": br, "match": "dl_type=0x88b5", "actions": "drop", "priority": 50})
    rep("middleware", "添加 OVS 流表(自定义 ethertype)", not is_err(add), add)
    fl2 = call("/api/saas/ovs/flows?bridge=" + urllib.parse.quote(br))
    rep("middleware", "流表包含新增规则", (not is_err(fl2)) and "0x88b5" in json.dumps(fl2), "ok" if not is_err(fl2) else fl2)
    # 通过 ovs-ofctl del-flows 校验流表是否多了一条；然后用 delete 接口删除
    dl2 = call("/api/saas/ovs/flows/delete", "POST", {"bridge": br, "match": "dl_type=0x88b5", "priority": 50})
    rep("middleware", "删除 OVS 流表", not is_err(dl2), dl2)
    fl3 = call("/api/saas/ovs/flows?bridge=" + urllib.parse.quote(br))
    rep("middleware", "流表已移除新增规则", (not is_err(fl3)) and "0x88b5" not in json.dumps(fl3), "ok" if not is_err(fl3) else fl3)


# ---------------- vnc ----------------
def t_vnc():
    sect("R3 虚拟机 VNC 控制台")
    sv = call("/api/iaas/servers")
    if is_err(sv):
        rep("vnc", "GET servers", False, sv); return
    rep("vnc", "获取虚拟机列表", len(sv) >= 1, [(s["name"], s["status"], s.get("project") or s.get("tenant", "")) for s in sv])
    target = next((s for s in sv if s["status"] == "ACTIVE"), sv[0] if sv else None)
    if not target:
        rep("vnc", "获取 ACTIVE 虚拟机", False, "无虚拟机"); return
    sid = target["id"]
    proj = target.get("project") or target.get("tenant") or target.get("project_id") or ""
    url = "/api/iaas/servers/%s/console?project=%s&name=%s" % (urllib.parse.quote(sid), urllib.parse.quote(project_name(proj)), urllib.parse.quote(target["name"]))
    c = call(url, timeout=60)
    ok = (not is_err(c)) and c.get("url", "").startswith("http") and c.get("type") == "novnc"
    rep("vnc", "获取 %s 的 noVNC 控制台地址" % target["name"], ok, c)
    if ok:
        try:
            with urllib.request.urlopen(c["url"], timeout=15) as r:
                body = r.read(2000)
            rep("vnc", "noVNC 页面可访问", (b"novnc" in body.lower()) or (b"vnc" in body.lower() and b"<html" in body.lower()), "%s -> %d bytes" % (c["url"][:90], len(body)))
        except Exception as e:
            rep("vnc", "noVNC 页面可访问", False, str(e)[:150])


def project_name(p):
    return p or "admin"


# ---------------- storage ----------------
def t_storage():
    sect("R4 平台数据后端 SQLite -> MariaDB 切换与迁移")
    st = call("/api/system/db-status")
    if is_err(st):
        rep("storage", "GET /api/system/db-status", False, st); return
    rep("storage", "GET db-status", True, "backend=%s env_default=%s mariadb=%s tables=%s samples_oldest=%s ok=%s writable=%s err=%s" % (
        st["backend"], st.get("env_default"), st.get("mariadb"), st.get("tables"), st.get("samples_oldest"), st.get("ok"), st.get("writable"), st.get("error")))
    t = call("/api/system/db-test", "POST", {})
    rep("storage", "POST db-test (MariaDB 连接)", not is_err(t) and t.get("ok") is True, t)
    if is_err(t) or not t.get("ok"):
        return
    cur = st["backend"]
    if cur != "mariadb":
        sw = call("/api/system/db-switch", "POST", {"backend": "mariadb", "migrate": True}, timeout=180)
        rep("storage", "切换 backend -> mariadb (迁移数据)", not is_err(sw) and sw.get("to") == "mariadb", sw)
    st2 = call("/api/system/db-status")
    rep("storage", "切换后 db-status", not is_err(st2) and st2["backend"] == "mariadb" and st2["mariadb"].get("connected"), "backend=%s connected=%s version=%s tables=%s samples_oldest=%s" % (st2["backend"], st2["mariadb"].get("connected"), st2["mariadb"].get("server_version"), st2.get("tables"), st2.get("samples_oldest")))
    # 写入验证：设置保存到 MariaDB（settings 表在 SQLite；audit/samples/pipelines 在 MariaDB）
    r = call("/api/settings", "PUT", {"settings": {"theme": "light"}})
    st3 = call("/api/system/db-status")
    rep("storage", "MariaDB 写入数据(tables 行数)", not is_err(st3) and isinstance(st3.get("tables"), dict) and sum(st3["tables"].values()) > 0, st3.get("tables") if not is_err(st3) else st3)
    # 重启 Pod 后仍为 mariadb（验证持久化了 backend 选择）由外部步骤/kubectl 验证；这里先读 DB_BACKEND 设置
    s = call("/api/settings")
    rep("storage", "settings.db_backend=mariadb", (not is_err(s)) and s.get("db_backend") == "mariadb", s.get("db_backend") if not is_err(s) else s)
    call("/api/settings", "PUT", {"settings": {"theme": "dark"}})
    # 查 MariaDB 里 cloudops 库表
    q = call("/api/saas/database/query", "POST", {"db": "cloudops", "sql": "SHOW TABLES"})
    rep("storage", "平台库 cloudops 表列表", not is_err(q) and len(q.get("rows", [])) >= 5, q.get("rows") if not is_err(q) else q)


# ---------------- theme / sound ----------------
def t_theme():
    sect("R5/R6 主题切换 + 告警提示音")
    s = call("/api/settings")
    rep("theme", "settings.platform 字段", (not is_err(s)) and "theme" in s["platform"] and "sound" in s["platform"], s.get("platform") if not is_err(s) else s)
    r = call("/api/settings", "PUT", {"settings": {"theme": "light", "alert_sound": "1"}})
    s2 = call("/api/settings")
    rep("theme", "切换 light + 开启提示音", (not is_err(r)) and s2["platform"] == {"sound": True, "theme": "light"}, s2.get("platform") if not is_err(s2) else s2)
    r = call("/api/settings", "PUT", {"settings": {"theme": "dark", "alert_sound": "1"}})
    s3 = call("/api/settings")
    rep("theme", "切回 dark + 提示音保持开启", (not is_err(r)) and s3["platform"] == {"sound": True, "theme": "dark"}, s3.get("platform") if not is_err(s3) else s3)
    al = call("/api/alerts")
    rep("theme", "告警接口(前端据此播放提示音)", not is_err(al) and "alerts" in al, "alerts=%d active=%s" % (len(al.get("alerts", [])), [a.get("alertname") for a in al.get("alerts", [])][:3]) if not is_err(al) else al)
    # 前端产物包含主题/提示音代码
    html = call("/", raw=True)
    idx = html.decode("utf-8", "replace") if isinstance(html, bytes) else str(html)
    import re
    m = re.search(r"assets/(index-[A-Za-z0-9_-]+\.js)", idx)
    if m:
        js = call("/assets/" + m.group(1), raw=True)
        jst = js.decode("utf-8", "replace") if isinstance(js, bytes) else str(js)
        need = ("data-theme", "AudioContext", "/console", "/api/system/db-switch", "/api/saas/database/logs", "statefulsets", "/api/bundles/upload", "theme-swatch", "alert_sound")
        miss = [k for k in need if k not in jst]
        rep("theme", "线上前端包含主题/提示音/新页面代码", not miss, "asset=%s size=%d missing=%s" % (m.group(1), len(jst), miss))
    else:
        rep("theme", "首页引用前端脚本", False, idx[:200])


SECTIONS = {
    "settings": t_settings, "monitor": t_monitor, "pipeline": t_pipeline, "db": t_db,
    "middleware": t_middleware, "vnc": t_vnc, "storage": t_storage, "theme": t_theme,
    "cleanup": cleanup_pipeline,
}


def main():
    global TOKEN
    r = call("/api/login", "POST", {"username": "admin", "password": "Xiong123456"})
    if is_err(r):
        print("LOGIN FAIL", r); sys.exit(1)
    TOKEN = r["token"]
    print("[OK] login token=%s..." % TOKEN[:8])
    want = sys.argv[1:] or ["settings", "monitor", "pipeline", "db", "middleware", "vnc", "theme"]
    for w in want:
        if w in SECTIONS:
            try:
                SECTIONS[w]()
            except Exception as e:
                import traceback; traceback.print_exc()
                rep(w, "section exception", False, e)
    passed = sum(1 for x in RESULTS if x[2]); total = len(RESULTS)
    print("\n===== 汇总: %d/%d 通过 =====" % (passed, total))
    for g, n, ok, d in RESULTS:
        if not ok:
            print("  FAIL %-12s %-38s %s" % (g, n, d))


if __name__ == "__main__":
    main()
