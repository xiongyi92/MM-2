# -*- coding: utf-8 -*-
"""应用视角管理：聚合 K8s Deployment/StatefulSet、版本历史、流水线运行状态，
以「应用」为中心提供统一视图（对齐 KubeSphere 应用管理）。"""
import store
from k8s_client import get_k8s
from k8s_ext import statefulsets
from util import log


def list_applications(ns=None, project=None):
    """聚合所有 workloads -> 应用列表，附带版本数、最近流水线"""
    apps = {}
    try:
        for d in get_k8s().deployments(ns):
            key = "%s/%s" % (d.get("namespace"), d.get("name"))
            apps[key] = {"name": d.get("name"), "namespace": d.get("namespace"), "kind": "Deployment",
                         "replicas": d.get("replicas"), "ready": d.get("ready"),
                         "image": d.get("image"), "status": d.get("status", ""),
                         "created": d.get("created", "")}
    except Exception as e:
        log("apps deployments: %s" % str(e)[:150])
    try:
        for s in statefulsets(ns):
            key = "%s/%s" % (s.get("namespace"), s.get("name"))
            apps[key] = {"name": s.get("name"), "namespace": s.get("namespace"), "kind": "StatefulSet",
                         "replicas": s.get("replicas"), "ready": s.get("ready"),
                         "image": s.get("image"), "status": s.get("status", ""),
                         "created": s.get("created", "")}
    except Exception as e:
        log("apps statefulsets: %s" % str(e)[:150])

    # 版本数
    versions = {}
    for v in store.query("SELECT app,namespace,COUNT(*) AS n FROM app_versions GROUP BY app,namespace"):
        versions["%s/%s" % (v["namespace"], v["app"])] = v["n"]
    # 最近流水线
    last_run = {}
    for r in store.query("""SELECT app,namespace,status,started_at FROM pipeline_runs
                            WHERE (namespace,app,started_at) IN (
                              SELECT namespace,app,MAX(started_at) FROM pipeline_runs GROUP BY namespace,app)
                            ORDER BY started_at DESC"""):
        last_run["%s/%s" % (r["namespace"], r["app"])] = {"status": r["status"], "at": r["started_at"]}

    out = []
    for key, a in apps.items():
        a["versions"] = versions.get(key, 0)
        a["last_run"] = last_run.get(key)
        # 项目归属（通过 namespace 匹配 projects.namespace）
        proj = store.query_one("SELECT name,display_name FROM projects WHERE namespace=?", (a["namespace"],))
        a["project"] = proj["display_name"] or proj["name"] if proj else ""
        if project and a["project"].lower() != project.lower() and a["namespace"].lower() != project.lower():
            continue
        out.append(a)
    out.sort(key=lambda x: (x["namespace"], x["name"]))
    return out


def get_application(ns, name):
    app = None
    try:
        for d in get_k8s().deployments(ns):
            if d.get("name") == name:
                app = {"name": d["name"], "namespace": ns, "kind": "Deployment",
                       "replicas": d.get("replicas"), "ready": d.get("ready"),
                       "image": d.get("image"), "status": d.get("status", ""),
                       "detail": d}
                break
    except Exception:
        pass
    if not app:
        try:
            for s in statefulsets(ns):
                if s.get("name") == name:
                    app = {"name": s["name"], "namespace": ns, "kind": "StatefulSet",
                           "replicas": s.get("replicas"), "ready": s.get("ready"),
                           "image": s.get("image"), "status": s.get("status", ""), "detail": s}
                    break
        except Exception:
            pass
    if not app:
        return None
    app["versions"] = [dict(v) for v in store.query(
        "SELECT * FROM app_versions WHERE app=? AND namespace=? ORDER BY id DESC LIMIT 50", (name, ns))]
    app["runs"] = [dict(r) for r in store.query(
        "SELECT id,pipeline_name,status,started_at,finished_at FROM pipeline_runs WHERE app=? AND namespace=? ORDER BY id DESC LIMIT 20",
        (name, ns))]
    return app


def stats():
    apps = list_applications()
    return {
        "total": len(apps),
        "deployments": sum(1 for a in apps if a["kind"] == "Deployment"),
        "statefulsets": sum(1 for a in apps if a["kind"] == "StatefulSet"),
        "running": sum(1 for a in apps if a.get("ready") and a.get("replicas") and a["ready"] >= a["replicas"]),
        "with_versions": sum(1 for a in apps if a.get("versions")),
    }
