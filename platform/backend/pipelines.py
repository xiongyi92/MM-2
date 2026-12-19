# -*- coding: utf-8 -*-
"""部署流水线 / 升级流水线引擎（通用版）

流水线字段：
  name        名称
  type        deploy（部署）/ upgrade（升级）
  app_type    deploy（Deployment）/ sts（StatefulSet）/ custom（自定义 YAML 清单，不限定工作负载类型）
  app         应用名（部署/升级模式下为工作负载名；custom 模式可空）
  namespace   命名空间
  image/replicas/port/service_type/env  经典模式参数（deploy/sts）
  bundle      部署包名（YAML 清单 / zip / tgz chart），设置后以部署包渲染结果为准
  kind        app（应用模式）/ yaml（部署包模式，随 bundle 自动设置）
  steps       自定义步骤 JSON 数组（为空时按 app_type/type 生成默认步骤）
"""
import json
import re
import threading
import time
import traceback

import bundles
import k8s_ext
import store
from k8s_client import get_k8s
from util import log, now_str

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,50}[a-z0-9])?$")
APP_TYPES = ("deploy", "sts", "custom")
STEP_ACTIONS = ("apply_bundle", "apply_yaml", "deploy", "statefulset", "service", "scale", "image", "rollout",
                "health", "version", "wait", "rollback", "sleep")


def _clean_steps(steps):
    if steps in (None, ""):
        return []
    if isinstance(steps, str):
        txt = steps.strip()
        if not txt:
            return []
        try:
            steps = json.loads(txt)
        except Exception:
            raise ValueError("steps 需为 JSON 数组")
    if not isinstance(steps, list):
        raise ValueError("steps 需为 JSON 数组")
    out = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            raise ValueError("第 %d 个步骤格式错误" % (i + 1))
        act = str(s.get("action", "")).strip()
        if act not in STEP_ACTIONS:
            raise ValueError("第 %d 个步骤 action 不支持：%s（可选 %s）" % (i + 1, act, "/".join(STEP_ACTIONS)))
        step = {"name": str(s.get("name", "")).strip()[:80] or act, "action": act}
        for k, v in s.items():
            if k in ("name", "action") or v is None:
                continue
            step[k] = v
        out.append(step)
    return out


def _clean_pipeline(data, partial=False):
    out = {}
    if not partial or "name" in data:
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValueError("流水线名称不能为空")
        out["name"] = name
    if not partial or "type" in data:
        typ = str(data.get("type", "deploy")).strip()
        if typ not in ("deploy", "upgrade"):
            raise ValueError("类型只能是 deploy 或 upgrade")
        out["type"] = typ
    if not partial or "app_type" in data:
        at = str(data.get("app_type", "deploy")).strip().lower() or "deploy"
        if at not in APP_TYPES:
            raise ValueError("部署模式只能是 deploy / sts / custom")
        out["app_type"] = at
    if not partial or "bundle" in data:
        bundle = str(data.get("bundle", "") or "").strip()
        if bundle:
            bundle = bundles._safe_name(bundle)
        out["bundle"] = bundle
    if not partial or "steps" in data:
        out["steps"] = json.dumps(_clean_steps(data.get("steps")), ensure_ascii=False)
    if not partial or "app" in data:
        app = str(data.get("app", "")).strip().lower()
        out["app"] = app
    if not partial or "namespace" in data:
        ns = str(data.get("namespace", "default")).strip() or "default"
        if not NAME_RE.match(ns):
            raise ValueError("命名空间名不合法")
        out["namespace"] = ns
    if not partial or "image" in data:
        out["image"] = str(data.get("image", "") or "").strip()
    if not partial or "replicas" in data:
        try:
            replicas = int(data.get("replicas", 1))
        except Exception:
            raise ValueError("副本数必须为整数")
        if replicas < 0 or replicas > 20:
            raise ValueError("副本数范围 0~20")
        out["replicas"] = replicas
    if not partial or "port" in data:
        try:
            port = int(data.get("port", 80))
        except Exception:
            raise ValueError("端口必须为整数")
        if port < 1 or port > 65535:
            raise ValueError("端口范围 1~65535")
        out["port"] = port
    if not partial or "service_type" in data:
        st = str(data.get("service_type", "ClusterIP")).strip()
        if st not in ("ClusterIP", "NodePort", "LoadBalancer"):
            raise ValueError("Service 类型不支持")
        out["service_type"] = st
    if not partial or "env" in data:
        env = data.get("env", "")
        if isinstance(env, dict):
            env = "\n".join("%s=%s" % (k, v) for k, v in env.items())
        out["env"] = str(env or "")
    if not partial or "description" in data:
        out["description"] = str(data.get("description", ""))[:300]
    return out


def _validate_pipeline(c):
    """完整校验（创建/更新合并后调用）"""
    at = c.get("app_type") or "deploy"
    app = c.get("app") or ""
    bundle = c.get("bundle") or ""
    image = c.get("image") or ""
    steps = []
    try:
        steps = json.loads(c.get("steps") or "[]")
    except Exception:
        steps = []
    if at == "custom":
        if not bundle and not steps:
            raise ValueError("自定义模式（custom）需要上传部署包或配置步骤")
    else:
        if not app:
            raise ValueError("应用名需为小写字母/数字/中划线（如 my-web）")
        if not NAME_RE.match(app):
            raise ValueError("应用名需为小写字母/数字/中划线（如 my-web）")
        if not bundle and not steps and not image:
            raise ValueError("镜像地址不能为空且不能含空格")
        if image and " " in image:
            raise ValueError("镜像地址不能为空且不能含空格")
    c["kind"] = "yaml" if bundle else "app"
    return c


def parse_env(text):
    env = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


# ---------------- CRUD ----------------
_COLS = "name,type,app_type,app,namespace,image,replicas,port,service_type,env,bundle,steps,kind,description"


def list_pipelines():
    return store.query("SELECT * FROM pipelines ORDER BY id DESC")


def get_pipeline(pid):
    return store.query_one("SELECT * FROM pipelines WHERE id=?", (pid,))


def create_pipeline(data):
    c = _clean_pipeline(data)
    c = _validate_pipeline(c)
    now = now_str()
    pid = store.execute(
        "INSERT INTO pipelines(name,type,app_type,app,namespace,image,replicas,port,service_type,env,bundle,steps,kind,description,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (c["name"], c["type"], c["app_type"], c["app"], c["namespace"], c["image"], c["replicas"], c["port"],
         c["service_type"], c["env"], c["bundle"], c["steps"], c["kind"], c["description"], now, now))
    return get_pipeline(pid)


def update_pipeline(pid, data):
    p = get_pipeline(pid)
    if not p:
        raise ValueError("流水线不存在")
    c = _clean_pipeline(data, partial=True)
    merged = dict(p)
    merged.update(c)
    _validate_pipeline(merged)
    c["kind"] = merged["kind"]
    fields = ["%s=?" % k for k in c]
    args = list(c.values()) + [now_str(), pid]
    store.execute("UPDATE pipelines SET %s, updated_at=? WHERE id=?" % ", ".join(fields), args)
    return get_pipeline(pid)


def delete_pipeline(pid):
    """删除流水线，并级联清理其运行记录与步骤"""
    try:
        run_ids = [r["id"] for r in store.query("SELECT id FROM pipeline_runs WHERE pipeline_id=?", (pid,))]
        for rid in run_ids:
            store.execute("DELETE FROM pipeline_steps WHERE run_id=?", (rid,))
        store.execute("DELETE FROM pipeline_runs WHERE pipeline_id=?", (pid,))
    except Exception:
        pass
    store.execute("DELETE FROM pipelines WHERE id=?", (pid,))
    return True


# ---------------- 运行记录 ----------------
def list_runs(pipeline_id=None, limit=50):
    # MariaDB 预处理语句不接受字符串形式的 LIMIT 参数，这里内联整数
    limit = max(1, min(int(limit or 50), 500))
    if pipeline_id:
        return store.query("SELECT * FROM pipeline_runs WHERE pipeline_id=? ORDER BY id DESC LIMIT %d" % limit, (pipeline_id,))
    return store.query("SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT %d" % limit)


def get_run(run_id):
    run = store.query_one("SELECT * FROM pipeline_runs WHERE id=?", (run_id,))
    if not run:
        return None
    run["steps"] = store.query("SELECT * FROM pipeline_steps WHERE run_id=? ORDER BY seq", (run_id,))
    return run


def _add_step(run_id, seq, name, status="running", detail=""):
    return store.execute(
        "INSERT INTO pipeline_steps(run_id,seq,name,status,detail,started_at) VALUES(?,?,?,?,?,?)",
        (run_id, seq, name, status, detail, now_str()))


def _finish_step(sid, status, detail):
    store.execute("UPDATE pipeline_steps SET status=?, detail=?, finished_at=? WHERE id=?",
                  (status, str(detail)[:2000], now_str(), sid))


def _record_version(app, ns, image, prev, status, note):
    store.execute(
        "INSERT INTO app_versions(app,namespace,image,previous_image,status,note,created_at) VALUES(?,?,?,?,?,?,?)",
        (app, ns, image, prev or "", status, note, now_str()))


# ---------------- 默认步骤 ----------------
def _default_steps(p):
    at = p.get("app_type") or "deploy"
    typ = p.get("type") or "deploy"
    if p.get("bundle"):
        steps = [{"name": "校验集群与命名空间", "action": "noop-check"},
                 {"name": "渲染并应用部署包 %s" % p["bundle"], "action": "apply_bundle", "bundle": p["bundle"]},
                 {"name": "等待工作负载就绪", "action": "rollout", "kind": "auto", "timeout": 240},
                 {"name": "服务健康检查", "action": "health", "required": False},
                 {"name": "记录发布版本", "action": "version", "bundle": p["bundle"]}]
        return steps
    steps = [{"name": "校验集群与命名空间", "action": "noop-check"}]
    if at == "custom":
        return steps
    if typ == "upgrade":
        steps.append({"name": "校验目标应用与当前版本", "action": "noop-check"})
        steps.append({"name": "更新 %s 镜像" % ("StatefulSet" if at == "sts" else "Deployment"), "action": "image",
                      "kind": "StatefulSet" if at == "sts" else "Deployment", "image": p["image"]})
        steps.append({"name": "等待滚动更新完成", "action": "rollout",
                      "kind": "StatefulSet" if at == "sts" else "Deployment", "timeout": 240})
        steps.append({"name": "服务健康检查", "action": "health"})
        steps.append({"name": "记录升级版本", "action": "version", "image": p["image"], "upgrade": True})
    else:
        if at == "sts":
            steps.append({"name": "应用 StatefulSet（镜像/副本/端口）", "action": "statefulset"})
        else:
            steps.append({"name": "应用 Deployment（镜像/副本/端口）", "action": "deploy"})
        steps.append({"name": "应用 Service（%s）" % p["service_type"], "action": "service"})
        steps.append({"name": "等待滚动发布就绪", "action": "rollout", "kind": "auto", "timeout": 240})
        steps.append({"name": "服务健康检查", "action": "health"})
        steps.append({"name": "记录发布版本", "action": "version", "image": p["image"]})
    return steps


# ---------------- 执行 ----------------
def run_pipeline(pid, trigger="manual", user="admin", params=None):
    p = get_pipeline(pid)
    if not p:
        raise ValueError("流水线不存在")
    params = params or {}
    run_id = store.execute(
        "INSERT INTO pipeline_runs(pipeline_id,pipeline_name,type,app,namespace,status,`trigger`,params,started_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (p["id"], p["name"], p["type"], p["app"], p["namespace"], "running", trigger,
         json.dumps({"image": p["image"], "replicas": p["replicas"], "port": p["port"],
                     "service_type": p["service_type"], "app_type": p.get("app_type", "deploy"),
                     "bundle": p.get("bundle", ""), "overrides": params.get("values") or {},
                     "release_name": params.get("release_name") or p["app"] or p["name"]},
                    ensure_ascii=False), now_str()))
    t = threading.Thread(target=_exec, args=(run_id, p, params), daemon=True, name="pipeline-%s" % run_id)
    t.start()
    return run_id


def _exec(run_id, p, params=None):
    try:
        _exec_steps(run_id, p, params or {})
    except Exception:
        log("pipeline run %s crashed:\n%s" % (run_id, traceback.format_exc()[:1200]))
        store.execute("UPDATE pipeline_runs SET status='failed', finished_at=? WHERE id=? AND status='running'",
                      (now_str(), run_id))


def _finish_run(run_id, status):
    store.execute("UPDATE pipeline_runs SET status=?, finished_at=? WHERE id=?", (status, now_str(), run_id))
    # 通知：流水线成功/失败
    try:
        import notify
        r = store.query_one("SELECT pipeline_name,app,namespace FROM pipeline_runs WHERE id=?", (run_id,))
        if r and status in ("success", "failed"):
            ev = "pipeline.%s" % status
            notify.fire(ev, "流水线%s：%s" % ("成功" if status == "success" else "失败", r["pipeline_name"]),
                        "应用：%s/%s\n运行 ID：%s" % (r["namespace"], r["app"], run_id),
                        "info" if status == "success" else "critical")
    except Exception:
        pass


def _exec_steps(run_id, p, params):
    k8s = get_k8s()
    ns, app = p["namespace"], p["app"]
    env = parse_env(p.get("env"))
    at = p.get("app_type") or "deploy"
    typ = p.get("type") or "deploy"
    steps = []
    try:
        steps = json.loads(p.get("steps") or "[]") or []
    except Exception:
        steps = []
    if not steps:
        steps = _default_steps(p)
    ctx = {"old": None, "old_image": None, "ns": ns, "app": app, "at": at, "upgrade": typ == "upgrade",
           "applied": [], "release": params.get("release_name") or app or p["name"],
           "overrides": params.get("values") or {}}
    seq = [0]
    auto_rollback = False

    def run_step(name, fn, optional=False):
        seq[0] += 1
        sid = _add_step(run_id, seq[0], name, "running")
        try:
            detail = fn()
            _finish_step(sid, "success", detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))
            return True, detail
        except Exception as e:
            msg = str(e)[:600]
            if optional:
                _finish_step(sid, "skipped", msg)
                return True, msg
            _finish_step(sid, "failed", msg)
            return False, msg

    ok = True
    for s in steps:
        act = s.get("action", "")
        label = s.get("name") or act
        optional = bool(s.get("required") is False or s.get("optional"))
        try:
            fn = _build_action(k8s, p, s, env, ctx, run_id)
        except Exception as e:
            fn = None
            ok, _ = run_step(label, lambda e=e: (_ for _ in ()).throw(RuntimeError(str(e))))
        if fn is not None:
            ok, _ = run_step(label, fn, optional=optional)
        if not ok:
            if typ == "upgrade" and at in ("deploy", "sts") and not p.get("bundle") and ctx.get("old"):
                auto_rollback = True
            break

    if ok:
        _finish_run(run_id, "success")
        return
    if auto_rollback:
        seq[0] += 1
        sid = _add_step(run_id, seq[0], "失败自动回滚", "running")
        try:
            if at == "sts":
                k8s_ext.update_statefulset_image(ns, app, ctx["old"])
                r_ok, r_detail = k8s_ext.wait_rollout("StatefulSet", ns, app, timeout=180)
            else:
                _update_image(k8s, ns, app, ctx["old"])
                r_ok, r_detail = k8s.wait_rollout(ns, app, timeout=180)
            _record_version(app, ns, ctx["old"], p["image"], "active" if r_ok else "failed",
                            "升级失败自动回滚（升级流水线 #%s）" % run_id)
            _finish_step(sid, "success" if r_ok else "failed", "已回滚到 %s；%s" % (ctx["old"], r_detail))
        except Exception as e:
            _finish_step(sid, "failed", "回滚失败: %s" % e)
            _record_version(app, ns, p["image"], ctx["old"], "failed", "升级失败且回滚异常（#%s）" % run_id)
    _finish_run(run_id, "failed")


def _build_action(k8s, p, s, env, ctx, run_id=None):
    act = s.get("action")
    ns, app, at = ctx["ns"], ctx["app"], ctx["at"]
    step_ns = s.get("namespace") or ns

    if act == "noop-check":
        def f():
            detail = _check_cluster_and_ns(k8s, step_ns)
            if ctx["upgrade"] and ctx["at"] in ("deploy", "sts") and not p.get("bundle"):
                if at == "sts":
                    st = k8s_ext.get_statefulset(ns, app)
                    if not st:
                        raise RuntimeError("目标 StatefulSet %s/%s 不存在，无法升级" % (ns, app))
                    old = st["spec"]["template"]["spec"]["containers"][0]["image"]
                else:
                    dep = k8s.get_deployment(ns, app)
                    if not dep:
                        raise RuntimeError("目标 Deployment %s/%s 不存在，无法升级" % (ns, app))
                    old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
                ctx["old"] = old
                detail += "；当前镜像 %s，目标镜像 %s" % (old, p["image"])
            return detail
        return f

    if act == "apply_bundle":
        bname = s.get("bundle") or p.get("bundle")
        vals = s.get("values") or {}
        merged_vals = {}
        _deep_merge(merged_vals, ctx["overrides"])
        if isinstance(vals, dict):
            _deep_merge(merged_vals, vals)

        def f():
            return _apply_bundle_docs(k8s, bname, step_ns, ctx, merged_vals, ctx["release"])
        return f

    if act == "apply_yaml":
        content = s.get("yaml") or s.get("content") or ""
        if isinstance(content, str) and content.strip().startswith("@") and len(content.strip()) > 1:
            # @bundle:path 引用包内文件
            ref = content.strip()[1:]
            bname, _, sub = ref.partition(":")
            members = bundles._read_members(bname)
            content = "".join(bundles._read_text(v) for k, v in sorted(members.items()) if not sub or k.endswith(sub))
        docs = _parse_yaml_docs(content)

        def f():
            applied = []
            for d in _sorted_docs(docs):
                md = d.get("metadata") or {}
                if not md.get("name") or not d.get("kind"):
                    raise RuntimeError("YAML 清单缺少 kind/metadata.name")
                if d["kind"] not in ("Namespace", "ClusterRole", "ClusterRoleBinding", "StorageClass", "PersistentVolume"):
                    md.setdefault("namespace", step_ns)
                k8s_ext.apply_object(d)
                applied.append("%s/%s" % (d["kind"], md["name"]))
                if d["kind"] in ("Deployment", "StatefulSet"):
                    ctx["applied"].append((d["kind"], md.get("namespace", step_ns), md["name"]))
            return "已应用 YAML 资源: " + ", ".join(applied)
        return f

    if act == "deploy":
        name = s.get("name_app") or s.get("app") or app
        image = s.get("image") or p["image"]
        replicas = int(s.get("replicas", p["replicas"]))
        port = int(s.get("port", p["port"]))
        if not name or not image:
            raise RuntimeError("deploy 步骤需要 app 与 image")
        extra = parse_env(s.get("env", "")) if isinstance(s.get("env"), str) else (s.get("env") or {})
        merged_env = dict(env)
        merged_env.update(extra)

        def f():
            if at == "sts":
                raise RuntimeError("app_type=sts 时不支持 deploy 步骤，请使用 statefulset 步骤")
            k8s.apply_deployment(step_ns, name, image, replicas, port, env=merged_env)
            ctx["applied"].append(("Deployment", step_ns, name))
            ctx["app"] = name
            return "Deployment %s/%s 已应用（镜像 %s，副本 %s，端口 %s）" % (step_ns, name, image, replicas, port)
        return f

    if act == "statefulset":
        name = s.get("name_app") or s.get("app") or app
        image = s.get("image") or p["image"]
        replicas = int(s.get("replicas", p["replicas"]))
        port = int(s.get("port", p["port"]))
        svc_name = s.get("service_name") or name
        if not name or not image:
            raise RuntimeError("statefulset 步骤需要 app 与 image")
        extra = parse_env(s.get("env", "")) if isinstance(s.get("env"), str) else (s.get("env") or {})
        merged_env = dict(env)
        merged_env.update(extra)

        def f():
            obj = build_statefulset(name, step_ns, image, replicas, port, svc_name=svc_name, env=merged_env)
            k8s.ensure_namespace(step_ns)
            k8s_ext.apply_object(obj, default_ns=step_ns)
            ctx["applied"].append(("StatefulSet", step_ns, name))
            ctx["app"] = name
            return "StatefulSet %s/%s 已应用（镜像 %s，副本 %s，端口 %s，headless service %s）" % (
                step_ns, name, image, replicas, port, svc_name)
        return f

    if act == "service":
        name = s.get("name_app") or s.get("app") or app
        port = int(s.get("port", p["port"]))
        target = int(s.get("target_port", port))
        stype = s.get("service_type") or p["service_type"]
        node_port = s.get("node_port")
        if not name:
            raise RuntimeError("service 步骤需要 app")

        def f():
            k8s.apply_service(step_ns, name, port, target, stype, node_port=int(node_port) if node_port else None)
            return "Service %s/%s 已应用（类型 %s，端口 %s）" % (step_ns, name, stype, port)
        return f

    if act == "scale":
        name = s.get("name_app") or s.get("app") or app
        replicas = int(s.get("replicas", p["replicas"]))
        kind = s.get("kind") or ("StatefulSet" if at == "sts" else "Deployment")

        def f():
            if kind == "StatefulSet":
                k8s_ext.scale_statefulset(step_ns, name, replicas)
            else:
                k8s.scale(step_ns, name, replicas)
            return "%s %s/%s 副本数调整为 %d" % (kind, step_ns, name, replicas)
        return f

    if act == "image":
        name = s.get("name_app") or s.get("app") or app
        image = s.get("image") or p["image"]
        kind = s.get("kind") or ("StatefulSet" if at == "sts" else "Deployment")
        if kind == "auto":
            kind = "StatefulSet" if at == "sts" else "Deployment"

        def f():
            if kind == "StatefulSet":
                st = k8s_ext.get_statefulset(step_ns, name)
                if not st:
                    raise RuntimeError("StatefulSet %s/%s 不存在" % (step_ns, name))
                old = st["spec"]["template"]["spec"]["containers"][0]["image"]
                k8s_ext.update_statefulset_image(step_ns, name, image)
            else:
                old = _update_image(k8s, step_ns, name, image)
            ctx["old"] = ctx["old"] or old
            ctx["old_image"] = old
            return "%s 镜像已提交变更: %s → %s" % (kind, old, image)
        return f

    if act == "rollout":
        kind = s.get("kind") or "auto"
        timeout = int(s.get("timeout", 240))

        def f():
            if kind == "auto":
                targets = list(ctx["applied"]) or ([("StatefulSet" if at == "sts" else "Deployment", ns, app)] if app and ctx["at"] in ("deploy", "sts") else [])
            else:
                targets = [(kind, step_ns, s.get("name_app") or s.get("app") or app)]
            if not targets:
                return "无工作负载需要等待"
            details = []
            for k, tns, tname in targets:
                if k not in ("Deployment", "StatefulSet"):
                    continue
                ok, detail = k8s_ext.wait_rollout(k, tns, tname, timeout=timeout)
                if not ok:
                    raise RuntimeError("%s %s/%s 滚动未就绪: %s" % (k, tns, tname, detail))
                details.append("%s %s/%s: %s" % (k, tns, tname, detail))
            return "；".join(details) or "无工作负载需要等待"
        return f

    if act == "health":
        name = s.get("name_app") or s.get("app") or app
        if not name:
            return lambda: "未指定应用，跳过健康检查"

        def f():
            svc = k8s.service_health(step_ns, name)
            if not svc[0] and svc[1] == "Service 不存在":
                # 部署包场景：Service 名称可能由包内模板决定，按已应用的 Deployment/StatefulSet 标签查找同名 Service
                try:
                    svcs = k8s.services(step_ns)
                    cands = []
                    for kind, kns, kn in ctx.get("applied") or []:
                        labels = (ctx.get("labels") or {}).get("%s/%s/%s" % (kind, kns, kn)) or {}
                        for s in svcs:
                            sel = (s.get("selector") or {})
                            if sel and labels and all(labels.get(k) == v for k, v in sel.items()):
                                cands.append(s["name"])
                        if not cands and any(s["name"] == kn for s in svcs):
                            cands.append(kn)
                    if cands:
                        svc = k8s.service_health(step_ns, cands[0])
                except Exception:
                    pass
            if not svc[0]:
                raise RuntimeError("健康检查失败: %s" % svc[1])
            return svc[1]
        return f

    if act == "version":
        image = s.get("image") or p["image"] or ""
        note = s.get("note") or ("%s %s #%s（%s）" % ("升级流水线" if ctx["upgrade"] else "部署流水线", s.get("bundle") or p.get("bundle") or "", run_id, p["name"]))

        def f():
            target = s.get("name_app") or s.get("app") or ctx.get("app") or app
            prev = ctx.get("old_image") or ctx.get("old") or ""
            _record_version(target, step_ns, image or (s.get("bundle") or p.get("bundle") or ""), prev, "active", note)
            return "已记录版本 %s" % (image or s.get("bundle") or p.get("bundle") or "")
        return f

    if act == "wait":
        secs = min(60, max(1, int(s.get("seconds", 5))))
        return lambda: (time.sleep(secs), "已等待 %d 秒" % secs)[1]

    if act == "rollback":
        name = s.get("name_app") or s.get("app") or app
        revision = s.get("revision")
        image = s.get("image")

        def f():
            if revision is not None:
                k8s_ext.rollout_undo(step_ns, name, int(revision))
                return "已回滚 Deployment %s/%s 到历史版本 %s" % (step_ns, name, revision)
            res = rollback_app(step_ns, name, image=image, note="流水线回滚")
            return "已回滚到 %s（%s）" % (res["to_image"], res["detail"])
        return f

    raise RuntimeError("不支持的步骤 action: %s" % act)


def _deep_merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def _parse_yaml_docs(text):
    import yaml_lite
    if isinstance(text, (list, dict)):
        docs = text if isinstance(text, list) else [text]
    else:
        try:
            docs = yaml_lite.parse_all(text or "")
        except yaml_lite.YamlError as e:
            raise RuntimeError("YAML 解析失败: %s" % str(e)[:200])
    out = []
    for d in docs:
        if isinstance(d, dict):
            if d.get("kind"):
                out.append(d)
            elif isinstance(d.get("items"), list):
                out.extend(x for x in d["items"] if isinstance(x, dict) and x.get("kind"))
        elif isinstance(d, list):
            out.extend(x for x in d if isinstance(x, dict) and x.get("kind"))
    if not out:
        raise RuntimeError("未解析到有效的 K8s 资源（需要 kind 字段）")
    return out


def _sorted_docs(docs):
    order = bundles._KIND_ORDER
    return [d for _, d in sorted(enumerate(docs), key=lambda x: (order.get(x[1].get("kind", ""), 50), x[0]))]


def build_statefulset(name, ns, image, replicas, port, svc_name=None, env=None):
    """构造经典模式的 StatefulSet 对象（含 headless Service）"""
    svc_name = svc_name or name
    labels = {"app": name}
    env_list = [{"name": k, "value": str(v)} for k, v in (env or {}).items()]
    container = {"name": name, "image": image, "imagePullPolicy": "IfNotPresent",
                 "ports": [{"containerPort": int(port), "name": "http"}]}
    if env_list:
        container["env"] = env_list
    return {
        "apiVersion": "apps/v1", "kind": "StatefulSet",
        "metadata": {"name": name, "namespace": ns, "labels": labels},
        "spec": {
            "serviceName": svc_name, "replicas": int(replicas), "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [container]}},
        },
    }


def _apply_bundle_docs(k8s, bname, ns, ctx, values, release):
    if not bname:
        raise RuntimeError("未指定部署包")
    docs, meta = bundles.render_bundle(bname, values=values, release_name=release, namespace=ns)
    if not docs:
        raise RuntimeError("部署包 %s 未解析到任何 K8s 资源" % bname)
    k8s.ensure_namespace(ns)
    applied = []
    for d in docs:
        md = d.get("metadata") or {}
        if d["kind"] == "Deployment" and d.get("spec") is not None:
            # 经典模式参数覆盖：副本数由流水线 replicas 决定
            d.setdefault("spec", {})["replicas"] = int(d["spec"].get("replicas", ctx.get("replicas", 1)) or 1)
        k8s_ext.apply_object(d, default_ns=ns)
        applied.append("%s/%s" % (d["kind"], md.get("name")))
        if d["kind"] in ("Deployment", "StatefulSet"):
            ctx["applied"].append((d["kind"], md.get("namespace", ns), md.get("name")))
            labels = (((d.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("labels") or {}
            ctx.setdefault("labels", {})["%s/%s/%s" % (d["kind"], md.get("namespace", ns), md.get("name"))] = labels
            if not ctx.get("app"):
                ctx["app"] = md.get("name")
            ctx["replicas"] = (d.get("spec") or {}).get("replicas", 1)
    counts = {}
    for a in applied:
        k = a.split("/", 1)[0]
        counts[k] = counts.get(k, 0) + 1
    detail = "部署包 %s 已应用 %d 个资源（%s）" % (bname, len(applied), "、".join("%s×%d" % (k, v) for k, v in sorted(counts.items())))
    if meta.get("chart"):
        detail += "；Chart %s %s" % (meta["chart"].get("name", ""), meta["chart"].get("version", ""))
    return detail


def _exec_steps_with_version(run_id, p, params):
    pass


# ---------------- 操作辅助 ----------------
def _check_cluster_and_ns(k8s, ns):
    nodes = k8s.nodes()
    ready = [n["name"] for n in nodes if n["ready"]]
    if not ready:
        raise RuntimeError("集群没有 Ready 节点")
    k8s.ensure_namespace(ns)
    return "集群节点 Ready %d/%d；命名空间 %s 已就绪" % (len(ready), len(nodes), ns)


def _apply_deployment(k8s, p, env):
    k8s.apply_deployment(p["namespace"], p["app"], p["image"], p["replicas"], p["port"], env=env)
    return "Deployment %s/%s 已应用（镜像 %s，副本 %s，端口 %s）" % (
        p["namespace"], p["app"], p["image"], p["replicas"], p["port"])


def _apply_service(k8s, p):
    k8s.apply_service(p["namespace"], p["app"], p["port"], p["port"], p["service_type"])
    return "Service %s/%s 已应用（类型 %s，端口 %s）" % (p["namespace"], p["app"], p["service_type"], p["port"])


def _wait_rollout(k8s, ns, app, timeout):
    ok, detail = k8s.wait_rollout(ns, app, timeout=timeout)
    if not ok:
        raise RuntimeError("滚动发布未就绪: %s" % detail)
    return detail


def _health_check(k8s, ns, app):
    ok, detail = k8s.service_health(ns, app)
    if not ok:
        raise RuntimeError("健康检查失败: %s" % detail)
    return detail


def _update_image(k8s, ns, app, image):
    """更新 Deployment 镜像，返回旧镜像"""
    dep = k8s.get_deployment(ns, app)
    if not dep:
        raise RuntimeError("Deployment %s/%s 不存在" % (ns, app))
    old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
    k8s.update_image(ns, app, image)
    return old


def change_image(ns, app, new_image, note="手动升级", kind="Deployment"):
    """P 层直接升级镜像（同步等待滚动完成），返回结果 dict"""
    k8s = get_k8s()
    if kind == "StatefulSet":
        st = k8s_ext.get_statefulset(ns, app)
        if not st:
            raise ValueError("StatefulSet %s/%s 不存在" % (ns, app))
        old = st["spec"]["template"]["spec"]["containers"][0]["image"]
        k8s_ext.update_statefulset_image(ns, app, new_image)
        ok, detail = k8s_ext.wait_rollout("StatefulSet", ns, app, timeout=180)
    else:
        dep = k8s.get_deployment(ns, app)
        if not dep:
            raise ValueError("Deployment %s/%s 不存在" % (ns, app))
        old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        k8s.update_image(ns, app, new_image)
        ok, detail = k8s.wait_rollout(ns, app, timeout=180)
    _record_version(app, ns, new_image, old, "active" if ok else "failed", note)
    return {"ok": ok, "old_image": old, "new_image": new_image, "detail": detail, "kind": kind}


def rollback_app(ns, app, version_id=None, image=None, note="手动回滚"):
    """回滚到历史版本镜像（指定 version_id 或 image）"""
    k8s = get_k8s()
    dep = k8s.get_deployment(ns, app)
    if not dep:
        raise ValueError("Deployment %s/%s 不存在" % (ns, app))
    if version_id:
        v = store.query_one("SELECT * FROM app_versions WHERE id=? AND app=? AND namespace=?", (version_id, app, ns))
        if not v:
            raise ValueError("历史版本不存在")
        image = v["image"]
    if not image:
        raise ValueError("未指定回滚镜像")
    cur = dep["spec"]["template"]["spec"]["containers"][0]["image"]
    if cur == image:
        raise ValueError("当前镜像已是 %s，无需回滚" % image)
    k8s.update_image(ns, app, image)
    ok, detail = k8s.wait_rollout(ns, app, timeout=180)
    _record_version(app, ns, image, cur, "active" if ok else "failed", note)
    return {"ok": ok, "from_image": cur, "to_image": image, "detail": detail}


def list_versions(app=None, namespace=None, limit=100):
    sql = "SELECT * FROM app_versions WHERE 1=1"
    args = []
    if app:
        sql += " AND app=?"
        args.append(app)
    if namespace:
        sql += " AND namespace=?"
        args.append(namespace)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return store.query(sql, args)
