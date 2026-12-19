# -*- coding: utf-8 -*-
"""部署流水线 / 升级流水线引擎"""
import json
import re
import threading
import time
import traceback

import store
from k8s_client import get_k8s
from util import log, now_str

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,50}[a-z0-9])?$")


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
    if not partial or "app" in data:
        app = str(data.get("app", "")).strip().lower()
        if not NAME_RE.match(app):
            raise ValueError("应用名需为小写字母/数字/中划线（如 my-web）")
        out["app"] = app
    if not partial or "namespace" in data:
        ns = str(data.get("namespace", "default")).strip() or "default"
        if not NAME_RE.match(ns):
            raise ValueError("命名空间名不合法")
        out["namespace"] = ns
    if not partial or "image" in data:
        image = str(data.get("image", "")).strip()
        if not image or " " in image:
            raise ValueError("镜像地址不能为空且不能含空格")
        out["image"] = image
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
def list_pipelines():
    return store.query("SELECT * FROM pipelines ORDER BY id DESC")


def get_pipeline(pid):
    return store.query_one("SELECT * FROM pipelines WHERE id=?", (pid,))


def create_pipeline(data):
    c = _clean_pipeline(data)
    now = now_str()
    pid = store.execute(
        "INSERT INTO pipelines(name,type,app,namespace,image,replicas,port,service_type,env,description,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (c["name"], c["type"], c["app"], c["namespace"], c["image"], c["replicas"], c["port"],
         c["service_type"], c["env"], c["description"], now, now))
    return get_pipeline(pid)


def update_pipeline(pid, data):
    p = get_pipeline(pid)
    if not p:
        raise ValueError("流水线不存在")
    c = _clean_pipeline(data, partial=True)
    fields = ["%s=?" % k for k in c]
    args = list(c.values()) + [now_str(), pid]
    store.execute("UPDATE pipelines SET %s, updated_at=? WHERE id=?" % ", ".join(fields), args)
    return get_pipeline(pid)


def delete_pipeline(pid):
    store.execute("DELETE FROM pipelines WHERE id=?", (pid,))
    return True


# ---------------- 运行记录 ----------------
def list_runs(pipeline_id=None, limit=50):
    if pipeline_id:
        return store.query("SELECT * FROM pipeline_runs WHERE pipeline_id=? ORDER BY id DESC LIMIT ?", (pipeline_id, limit))
    return store.query("SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ?", (limit,))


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


# ---------------- 执行 ----------------
def run_pipeline(pid, trigger="manual", user="admin"):
    p = get_pipeline(pid)
    if not p:
        raise ValueError("流水线不存在")
    run_id = store.execute(
        "INSERT INTO pipeline_runs(pipeline_id,pipeline_name,type,app,namespace,status,trigger,params,started_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (p["id"], p["name"], p["type"], p["app"], p["namespace"], "running", trigger,
         json.dumps({"image": p["image"], "replicas": p["replicas"], "port": p["port"],
                     "service_type": p["service_type"]}, ensure_ascii=False), now_str()))
    t = threading.Thread(target=_exec, args=(run_id, p), daemon=True, name="pipeline-%s" % run_id)
    t.start()
    return run_id


def _exec(run_id, p):
    try:
        if p["type"] == "upgrade":
            _exec_upgrade(run_id, p)
        else:
            _exec_deploy(run_id, p)
    except Exception:
        log("pipeline run %s crashed:\n%s" % (run_id, traceback.format_exc()[:1200]))
        store.execute("UPDATE pipeline_runs SET status='failed', finished_at=? WHERE id=? AND status='running'",
                      (now_str(), run_id))


def _finish_run(run_id, status):
    store.execute("UPDATE pipeline_runs SET status=?, finished_at=? WHERE id=?", (status, now_str(), run_id))


def _exec_deploy(run_id, p):
    k8s = get_k8s()
    ns, app = p["namespace"], p["app"]
    env = parse_env(p.get("env"))
    seq = [0]

    def step(name, fn):
        seq[0] += 1
        sid = _add_step(run_id, seq[0], name, "running")
        try:
            detail = fn()
            _finish_step(sid, "success", detail)
            return True, detail
        except Exception as e:
            _finish_step(sid, "failed", str(e)[:600])
            return False, str(e)

    ok, detail = step("校验集群与命名空间", lambda: _check_cluster_and_ns(k8s, ns))
    if ok:
        ok, detail = step("应用 Deployment（镜像/副本/端口）", lambda: _apply_deployment(k8s, p, env))
    if ok:
        ok, detail = step("应用 Service（%s）" % p["service_type"], lambda: _apply_service(k8s, p))
    if ok:
        ok, detail = step("等待滚动发布就绪", lambda: _wait_rollout(k8s, ns, app, 240))
    if ok:
        ok, detail = step("服务健康检查", lambda: _health_check(k8s, ns, app))
    if ok:
        ok, detail = step("记录发布版本", lambda: (_record_version(app, ns, p["image"], "", "active",
                                                                    "部署流水线 #%s（%s）" % (run_id, p["name"])),
                                                "已记录版本 %s" % p["image"])[1])
        _finish_run(run_id, "success")
    else:
        _finish_run(run_id, "failed")


def _exec_upgrade(run_id, p):
    k8s = get_k8s()
    ns, app, new_image = p["namespace"], p["app"], p["image"]
    ctx = {"old": None}
    seq = [0]

    def step(name, fn):
        seq[0] += 1
        sid = _add_step(run_id, seq[0], name, "running")
        try:
            detail = fn()
            _finish_step(sid, "success", detail)
            return True, detail
        except Exception as e:
            _finish_step(sid, "failed", str(e)[:600])
            return False, str(e)

    def check_target():
        dep = k8s.get_deployment(ns, app)
        if not dep:
            raise RuntimeError("目标 Deployment %s/%s 不存在，无法升级" % (ns, app))
        old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        ctx["old"] = old
        return "当前镜像: %s；目标镜像: %s" % (old, new_image)

    ok, detail = step("校验目标应用与当前版本", check_target)
    if ok:
        ok, detail = step("更新 Deployment 镜像", lambda: (_update_image(k8s, ns, app, new_image),
                                                          "已提交镜像变更: %s" % new_image)[1])
    if ok:
        ok, detail = step("等待滚动更新完成", lambda: _wait_rollout(k8s, ns, app, 240))
    if ok:
        ok, detail = step("服务健康检查", lambda: _health_check(k8s, ns, app))
    if ok:
        ok, detail = step("记录升级版本", lambda: (_record_version(app, ns, new_image, ctx["old"], "active",
                                                                    "升级流水线 #%s（%s）" % (run_id, p["name"])),
                                                "版本 %s → %s" % (ctx["old"], new_image))[1])
        _finish_run(run_id, "success")
        return

    # 失败：自动回滚到旧镜像
    if ctx["old"]:
        seq[0] += 1
        sid = _add_step(run_id, seq[0], "失败自动回滚", "running")
        try:
            _update_image(k8s, ns, app, ctx["old"])
            r_ok, r_detail = k8s.wait_rollout(ns, app, timeout=180)
            _record_version(app, ns, ctx["old"], new_image, "active" if r_ok else "failed",
                            "升级失败自动回滚（升级流水线 #%s）" % run_id)
            _finish_step(sid, "success" if r_ok else "failed",
                         "已回滚到 %s；%s" % (ctx["old"], r_detail))
        except Exception as e:
            _finish_step(sid, "failed", "回滚失败: %s" % e)
            _record_version(app, ns, new_image, ctx["old"], "failed", "升级失败且回滚异常（#%s）" % run_id)
    _finish_run(run_id, "failed")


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
    dep = k8s.get_deployment(ns, app)
    if not dep:
        raise RuntimeError("Deployment %s/%s 不存在" % (ns, app))
    k8s.update_image(ns, app, image)


def change_image(ns, app, new_image, note="手动升级"):
    """P 层直接升级镜像（同步等待滚动完成），返回结果 dict"""
    k8s = get_k8s()
    dep = k8s.get_deployment(ns, app)
    if not dep:
        raise ValueError("Deployment %s/%s 不存在" % (ns, app))
    old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
    k8s.update_image(ns, app, new_image)
    ok, detail = k8s.wait_rollout(ns, app, timeout=180)
    _record_version(app, ns, new_image, old, "active" if ok else "failed", note)
    return {"ok": ok, "old_image": old, "new_image": new_image, "detail": detail}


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
