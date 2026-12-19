# -*- coding: utf-8 -*-
"""Kubernetes API 扩展：StatefulSet、通用资源 apply/patch/delete、PVC、Deployment 历史版本"""
import json

import time

from k8s_client import HttpError, get_k8s

# 内置资源 kind -> (group version, plural, namespaced)
KIND_MAP = {
    "Deployment": ("apps/v1", "deployments", True),
    "StatefulSet": ("apps/v1", "statefulsets", True),
    "DaemonSet": ("apps/v1", "daemonsets", True),
    "ReplicaSet": ("apps/v1", "replicasets", True),
    "Service": ("v1", "services", True),
    "ConfigMap": ("v1", "configmaps", True),
    "Secret": ("v1", "secrets", True),
    "PersistentVolumeClaim": ("v1", "persistentvolumeclaims", True),
    "ServiceAccount": ("v1", "serviceaccounts", True),
    "Pod": ("v1", "pods", True),
    "Namespace": ("v1", "namespaces", False),
    "PersistentVolume": ("v1", "persistentvolumes", False),
    "Job": ("batch/v1", "jobs", True),
    "CronJob": ("batch/v1", "cronjobs", True),
    "Ingress": ("networking.k8s.io/v1", "ingresses", True),
    "HorizontalPodAutoscaler": ("autoscaling/v2", "horizontalpodautoscalers", True),
    "Role": ("rbac.authorization.k8s.io/v1", "roles", True),
    "RoleBinding": ("rbac.authorization.k8s.io/v1", "rolebindings", True),
    "ClusterRole": ("rbac.authorization.k8s.io/v1", "clusterroles", False),
    "ClusterRoleBinding": ("rbac.authorization.k8s.io/v1", "clusterrolebindings", False),
    "NetworkPolicy": ("networking.k8s.io/v1", "networkpolicies", True),
    "StorageClass": ("storage.k8s.io/v1", "storageclasses", False),
}


def resource_path(kind, ns=None, name=None):
    if kind not in KIND_MAP:
        raise ValueError("不支持的资源类型: %s" % kind)
    gv, plural, namespaced = KIND_MAP[kind]
    base = "/api/v1" if gv == "v1" else "/apis/" + gv
    if namespaced:
        if not ns:
            raise ValueError("资源 %s 需要命名空间" % kind)
        p = "%s/namespaces/%s/%s" % (base, ns, plural)
    else:
        p = "%s/%s" % (base, plural)
    if name:
        p += "/" + name
    return p


def apply_object(obj, default_ns="default"):
    """创建或更新任意 K8s 资源对象（server-side apply 语义：不存在则 POST，存在则 PUT/PATCH）"""
    if not isinstance(obj, dict) or not obj.get("kind"):
        raise ValueError("资源对象缺少 kind")
    kind = obj["kind"]
    meta = obj.get("metadata") or {}
    name = meta.get("name", "")
    if not name:
        raise ValueError("%s 缺少 metadata.name" % kind)
    ns = meta.get("namespace") or (default_ns if KIND_MAP.get(kind, ("", "", True))[2] else None)
    if KIND_MAP.get(kind, ("", "", True))[2]:
        meta["namespace"] = ns
    obj["metadata"] = meta
    k8s = get_k8s()
    path = resource_path(kind, ns, name)
    existing = k8s._req(path, allow_404=True)
    if existing is None:
        return k8s._req(resource_path(kind, ns), method="POST", body=obj)
    return k8s._req(path, method="PUT", body=obj)


def get_resource(kind, ns, name):
    k8s = get_k8s()
    return k8s._req(resource_path(kind, ns, name), allow_404=True)


def delete_resource(kind, ns, name):
    k8s = get_k8s()
    return k8s._req(resource_path(kind, ns, name), method="DELETE", allow_404=True)


# ---------------- StatefulSet ----------------
def _sts_item(it):
    meta = it.get("metadata", {})
    spec = it.get("spec", {})
    st = it.get("status", {})
    cs = spec.get("template", {}).get("spec", {}).get("containers", [])
    containers = [{"name": c.get("name"), "image": c.get("image", ""),
                   "ports": [p.get("containerPort") for p in c.get("ports", [])]} for c in cs]
    return {
        "name": meta.get("name", ""), "namespace": meta.get("namespace", ""), "kind": "StatefulSet",
        "replicas": spec.get("replicas", 1), "ready": st.get("readyReplicas", 0),
        "current": st.get("currentReplicas", 0), "updated": st.get("updatedReplicas", 0),
        "available": st.get("availableReplicas", st.get("readyReplicas", 0)),
        "service_name": spec.get("serviceName", ""),
        "containers": containers, "images": [c["image"] for c in containers],
        "selector": (spec.get("selector") or {}).get("matchLabels", {}),
        "volumes": [t.get("metadata", {}).get("name", "") for t in spec.get("volumeClaimTemplates", []) or []],
        "revision": (meta.get("annotations") or {}).get("deployment.kubernetes.io/revision", "1"),
        "created": meta.get("creationTimestamp", ""),
    }


def statefulsets(ns=None):
    k8s = get_k8s()
    path = "/apis/apps/v1/namespaces/%s/statefulsets" % ns if ns else "/apis/apps/v1/statefulsets"
    d = k8s._req(path) or {}
    out = [_sts_item(it) for it in d.get("items", [])]
    out.sort(key=lambda x: (x["namespace"], x["name"]))
    return out


def get_statefulset(ns, name):
    return get_k8s()._req("/apis/apps/v1/namespaces/%s/statefulsets/%s" % (ns, name), allow_404=True)


def scale_statefulset(ns, name, replicas):
    k8s = get_k8s()
    existing = get_statefulset(ns, name)
    if not existing:
        raise HttpError(404, "StatefulSet %s/%s 不存在" % (ns, name))
    return k8s._patch("/apis/apps/v1/namespaces/%s/statefulsets/%s" % (ns, name), {"spec": {"replicas": int(replicas)}})


def restart_statefulset(ns, name):
    k8s = get_k8s()
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return k8s._patch("/apis/apps/v1/namespaces/%s/statefulsets/%s" % (ns, name),
                      {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": ts}}}}})


def update_statefulset_image(ns, name, image, container=None):
    k8s = get_k8s()
    st = get_statefulset(ns, name)
    if not st:
        raise HttpError(404, "StatefulSet %s/%s 不存在" % (ns, name))
    cs = st["spec"]["template"]["spec"]["containers"]
    cname = container or cs[0]["name"]
    return k8s._patch("/apis/apps/v1/namespaces/%s/statefulsets/%s" % (ns, name),
                      {"spec": {"template": {"spec": {"containers": [{"name": cname, "image": image}]}}}})


def delete_statefulset(ns, name):
    return get_k8s()._req("/apis/apps/v1/namespaces/%s/statefulsets/%s" % (ns, name), method="DELETE", allow_404=True)


def _workload_status(kind, ns, name):
    if kind == "StatefulSet":
        w = get_statefulset(ns, name)
        path = "/apis/apps/v1/namespaces/%s/statefulsets/%s/status" % (ns, name)
    else:
        w = get_k8s().get_deployment(ns, name)
        path = "/apis/apps/v1/namespaces/%s/deployments/%s/status" % (ns, name)
    if not w:
        return None
    spec, st, meta = w.get("spec", {}), w.get("status", {}), w.get("metadata", {})
    want = spec.get("replicas", 1)
    gen, obs = meta.get("generation", 0), st.get("observedGeneration", 0)
    detail = st.get("updateRevision") == st.get("currentRevision") if kind == "StatefulSet" else True
    return {
        "replicas": want, "ready": st.get("readyReplicas", 0), "updated": st.get("updatedReplicas", 0),
        "available": st.get("availableReplicas", st.get("readyReplicas", 0)),
        "total": st.get("replicas", 0), "generation": gen, "observedGeneration": obs,
        "image": spec.get("template", {}).get("spec", {}).get("containers", [{}])[0].get("image", ""),
        "done": obs >= gen and want == st.get("updatedReplicas", 0) and want == st.get("readyReplicas", 0)
                and want == st.get("replicas", 0) and detail,
    }


def wait_rollout(kind, ns, name, timeout=240, interval=3):
    """等待 Deployment / StatefulSet 滚动就绪，返回 (ok, detail)"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        st = _workload_status(kind, ns, name)
        if st is None:
            return False, "%s 不存在" % kind
        last = st
        if st["done"]:
            return True, "就绪 %d/%d，镜像 %s" % (st["ready"], st["replicas"], st["image"])
        time.sleep(interval)
    if last:
        return False, "等待超时：期望 %d 副本，就绪 %d，更新 %d，可用 %d，当前镜像 %s" % (
            last["replicas"], last["ready"], last["updated"], last["available"], last["image"])
    return False, "等待超时"


# ---------------- Deployment 历史版本 ----------------
def deployment_revisions(ns, name):
    k8s = get_k8s()
    d = k8s._req("/apis/apps/v1/namespaces/%s/replicasets?labelSelector=app%%3D%s" % (ns, name), allow_404=True) or {}
    dep = k8s.get_deployment(ns, name)
    selector = {}
    if dep:
        selector = (dep.get("spec", {}).get("selector") or {}).get("matchLabels", {})
    out = []
    for rs in d.get("items", []):
        labels = rs.get("metadata", {}).get("labels", {})
        if selector and any(labels.get(k) != v for k, v in selector.items()):
            continue
        ann = rs.get("metadata", {}).get("annotations", {}) or {}
        cs = rs.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        out.append({
            "name": rs["metadata"]["name"],
            "revision": int(ann.get("deployment.kubernetes.io/revision", "0") or 0),
            "images": [c.get("image", "") for c in cs],
            "replicas": rs.get("spec", {}).get("replicas", 0),
            "ready": rs.get("status", {}).get("readyReplicas", 0),
            "created": rs.get("metadata", {}).get("creationTimestamp", ""),
            "change_cause": ann.get("kubernetes.io/change-cause", ""),
        })
    out.sort(key=lambda x: x["revision"], reverse=True)
    return out


def rollout_undo(ns, name, revision):
    """回滚 Deployment 到指定历史版本（修改 template 注解 pod-template-hash 不可行，改用镜像回退）"""
    k8s = get_k8s()
    for r in deployment_revisions(ns, name):
        if r["revision"] == int(revision) and r["images"]:
            return k8s.update_image(ns, name, r["images"][0])
    raise ValueError("未找到历史版本 %s" % revision)


# ---------------- 工作负载删除/列表 ----------------
def delete_workload(kind, ns, name, with_service=False):
    k8s = get_k8s()
    if kind == "StatefulSet":
        delete_statefulset(ns, name)
    elif kind == "DaemonSet":
        k8s._req(resource_path("DaemonSet", ns, name), method="DELETE", allow_404=True)
    else:
        k8s.delete_deployment(ns, name)
    if with_service:
        k8s.delete_service(ns, name)


def rollout_history_all(kind, ns, name):
    if kind == "StatefulSet":
        st = get_statefulset(ns, name)
        if not st:
            return []
        stt = st.get("status", {})
        return [{"revision": 1, "name": st.get("metadata", {}).get("name", name),
                 "images": [c.get("image", "") for c in st.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])],
                 "replicas": st.get("spec", {}).get("replicas", 0), "ready": stt.get("readyReplicas", 0),
                 "current_revision": stt.get("currentRevision", ""), "update_revision": stt.get("updateRevision", ""),
                 "created": st.get("metadata", {}).get("creationTimestamp", "")}]
    return deployment_revisions(ns, name)
