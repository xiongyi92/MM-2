# -*- coding: utf-8 -*-
"""Kubernetes API 客户端（Pod 内 ServiceAccount 或本地 kubeconfig）"""
import base64
import json
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.request

from util import HttpError, qs, to_float, utc_to_local

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def _cfg(key, default=""):
    """从配置中心 settings 表直接读取（含 config_center 新增键，不受 settings 白名单限制）"""
    try:
        import store
        row = store.local_query("SELECT value FROM settings WHERE key=?", (key,))
        if row and row[0]["value"]:
            return row[0]["value"]
    except Exception:
        pass
    return default


def parse_cpu(v):
    """'123m' -> 0.123, '2' -> 2.0"""
    if v is None:
        return 0.0
    s = str(v)
    if s.endswith("m"):
        return to_float(s[:-1]) / 1000.0
    if s.endswith("n"):
        return to_float(s[:-1]) / 1e9
    return to_float(s)


def parse_mem(v):
    """'1234Ki' -> bytes"""
    if v is None:
        return 0
    s = str(v).strip()
    units = {"Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4,
             "K": 1000, "M": 1000 ** 2, "G": 1000 ** 3, "T": 1000 ** 4}
    for u, mul in units.items():
        if s.endswith(u):
            return int(to_float(s[:-len(u)]) * mul)
    return int(to_float(s))


class K8sClient:
    def __init__(self):
        self.base = None
        self.token = None
        self.ssl_ctx = None
        self._tmpfiles = []
        self._load()

    def _load(self):
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        # 配置中心显式指定 API Server + Token（外部集群接入，优先级最高）
        api_server = _cfg("k8s_api_server").strip()
        api_token = _cfg("k8s_token").strip()
        if api_server:
            self.base = api_server.rstrip("/")
            self.token = api_token or None
            self.ssl_ctx = ssl._create_unverified_context()
            return
        if host:
            self.base = "https://%s:%s" % (host, port)
            with open(os.path.join(SA_DIR, "token"), "r") as f:
                self.token = f.read().strip()
            ca = os.path.join(SA_DIR, "ca.crt")
            self.ssl_ctx = ssl.create_default_context(cafile=ca) if os.path.exists(ca) else ssl._create_unverified_context()
            return
        # 本地 kubeconfig（路径可由配置中心指定）
        path = _cfg("k8s_kubeconfig").strip() or os.environ.get("KUBECONFIG", "")
        if not path:
            raise HttpError(0, "未配置集群接入：请在配置中心设置 API Server+Token，或提供 kubeconfig 路径")
        try:
            text = open(path, "r", encoding="utf-8").read()
        except Exception:
            raise HttpError(0, "未找到集群凭据（非 Pod 环境且无 kubeconfig: %s）" % path)
        m = re.search(r"server:\s*(\S+)", text)
        if not m:
            raise HttpError(0, "kubeconfig 中未找到 server")
        self.base = m.group(1).rstrip("/")
        m = re.search(r"token:\s*(\S+)", text)
        if m:
            self.token = m.group(1)
            self.ssl_ctx = ssl._create_unverified_context()
            return
        mc = re.search(r"client-certificate-data:\s*(\S+)", text)
        mk = re.search(r"client-key-data:\s*(\S+)", text)
        if mc and mk:
            cf = tempfile.NamedTemporaryFile(delete=False)
            kf = tempfile.NamedTemporaryFile(delete=False)
            cf.write(base64.b64decode(mc.group(1)))
            kf.write(base64.b64decode(mk.group(1)))
            cf.close()
            kf.close()
            self._tmpfiles += [cf.name, kf.name]
            self.ssl_ctx = ssl.create_default_context()
            self.ssl_ctx.check_hostname = False
            self.ssl_ctx.verify_mode = ssl.CERT_NONE
            self.ssl_ctx.load_cert_chain(certfile=cf.name, keyfile=kf.name)
            return
        self.ssl_ctx = ssl._create_unverified_context()

    def _req(self, path, method="GET", body=None, content_type="application/json", timeout=20, allow_404=False):
        url = self.base + path
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx) as r:
                text = r.read().decode("utf-8", "replace")
                return json.loads(text) if text.strip() else None
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", "replace")
            if allow_404 and e.code == 404:
                return None
            try:
                msg = json.loads(err).get("message", err)
            except Exception:
                msg = err
            raise HttpError(e.code, "K8s API %s %s: %s" % (method, path, str(msg)[:400]))
        except urllib.error.URLError as e:
            raise HttpError(0, "K8s API 连接失败: %s" % getattr(e, "reason", e))

    # ---------------- 读 ----------------
    def nodes(self):
        d = self._req("/api/v1/nodes") or {}
        metrics = {}
        try:
            md = self._req("/apis/metrics.k8s.io/v1beta1/nodes") or {}
            for it in md.get("items", []):
                metrics[it["metadata"]["name"]] = it.get("usage", {})
        except HttpError:
            pass
        out = []
        for n in d.get("items", []):
            meta = n["metadata"]
            name = meta["name"]
            st = n.get("status", {})
            labels = meta.get("labels", {})
            roles = [k.split("/", 1)[1] for k in labels if k.startswith("node-role.kubernetes.io/")]
            conds = {c["type"]: c["status"] for c in st.get("conditions", [])}
            addr = ""
            for a in st.get("addresses", []):
                if a["type"] == "InternalIP":
                    addr = a["address"]
            cap = st.get("capacity", {})
            alloc = st.get("allocatable", {})
            cpu_alloc = parse_cpu(alloc.get("cpu"))
            mem_alloc = parse_mem(alloc.get("memory"))
            u = metrics.get(name, {})
            cpu_used = parse_cpu(u.get("cpu"))
            mem_used = parse_mem(u.get("memory"))
            out.append({
                "name": name, "ready": conds.get("Ready") == "True",
                "roles": roles or ["worker"], "version": st.get("nodeInfo", {}).get("kubeletVersion", ""),
                "ip": addr, "os": st.get("nodeInfo", {}).get("osImage", ""),
                "arch": st.get("nodeInfo", {}).get("architecture", ""),
                "cpu_capacity": cap.get("cpu", ""), "mem_capacity": cap.get("memory", ""),
                "pods_capacity": cap.get("pods", ""),
                "cpu_alloc": cpu_alloc, "mem_alloc": mem_alloc,
                "cpu_used": round(cpu_used, 3), "mem_used": mem_used,
                "cpu_pct": round(cpu_used / cpu_alloc * 100, 1) if cpu_alloc else 0,
                "mem_pct": round(mem_used / mem_alloc * 100, 1) if mem_alloc else 0,
                "created": utc_to_local(meta.get("creationTimestamp", "")),
                "taints": [t.get("key") for t in n.get("spec", {}).get("taints", [])],
            })
        out.sort(key=lambda x: (0 if "control-plane" in x["roles"] or "master" in x["roles"] else 1, x["name"]))
        return out

    def namespaces(self):
        d = self._req("/api/v1/namespaces") or {}
        return [{"name": i["metadata"]["name"], "status": i.get("status", {}).get("phase", ""),
                 "created": utc_to_local(i["metadata"].get("creationTimestamp", ""))}
                for i in d.get("items", [])]

    def pods(self, ns=None):
        path = "/api/v1/namespaces/%s/pods" % ns if ns else "/api/v1/pods"
        d = self._req(path) or {}
        pmetrics = {}
        try:
            mpath = "/apis/metrics.k8s.io/v1beta1/namespaces/%s/pods" % ns if ns else "/apis/metrics.k8s.io/v1beta1/pods"
            md = self._req(mpath) or {}
            for it in md.get("items", []):
                pmetrics[(it["metadata"]["namespace"], it["metadata"]["name"])] = it.get("containers", [])
        except HttpError:
            pass
        out = []
        for p in d.get("items", []):
            meta = p["metadata"]
            st = p.get("status", {})
            name, nspace = meta["name"], meta["namespace"]
            cstats = st.get("containerStatuses") or []
            total = len(p.get("spec", {}).get("containers", []))
            ready = sum(1 for c in cstats if c.get("ready"))
            restarts = sum(c.get("restartCount", 0) for c in cstats)
            phase = st.get("phase", "Unknown")
            display = phase
            if phase == "Running" and total and ready < total:
                display = "NotReady"
            for c in cstats:
                w = (c.get("state") or {}).get("waiting")
                if w and w.get("reason"):
                    display = w["reason"]
                    break
            images = [c.get("image", "") for c in p.get("spec", {}).get("containers", [])]
            cpu_m = 0.0
            mem_b = 0
            for cm in pmetrics.get((nspace, name), []):
                cpu_m += parse_cpu(cm.get("usage", {}).get("cpu"))
                mem_b += parse_mem(cm.get("usage", {}).get("memory"))
            out.append({
                "name": name, "namespace": nspace, "node": p.get("spec", {}).get("nodeName", ""),
                "phase": phase, "status": display, "ready": "%d/%d" % (ready, total),
                "restarts": restarts, "ip": st.get("podIP", ""), "images": images,
                "startTime": utc_to_local(st.get("startTime", "")),
                "cpu": round(cpu_m, 3), "mem": mem_b,
            })
        out.sort(key=lambda x: (x["namespace"], x["name"]))
        return out

    def deployments(self, ns=None):
        path = "/apis/apps/v1/namespaces/%s/deployments" % ns if ns else "/apis/apps/v1/deployments"
        d = self._req(path) or {}
        out = []
        for it in d.get("items", []):
            meta = it["metadata"]
            spec = it.get("spec", {})
            st = it.get("status", {})
            containers = []
            for c in spec.get("template", {}).get("spec", {}).get("containers", []):
                containers.append({"name": c.get("name"), "image": c.get("image", ""),
                                   "ports": [p.get("containerPort") for p in c.get("ports", [])]})
            out.append({
                "name": meta["name"], "namespace": meta["namespace"],
                "replicas": spec.get("replicas", 1),
                "ready": st.get("readyReplicas", 0), "updated": st.get("updatedReplicas", 0),
                "available": st.get("availableReplicas", 0),
                "containers": containers, "images": [c["image"] for c in containers],
                "selector": (spec.get("selector") or {}).get("matchLabels", {}),
                "revision": (meta.get("annotations") or {}).get("deployment.kubernetes.io/revision", "1"),
                "created": utc_to_local(meta.get("creationTimestamp", "")),
            })
        out.sort(key=lambda x: (x["namespace"], x["name"]))
        return out

    def services(self, ns=None):
        path = "/api/v1/namespaces/%s/services" % ns if ns else "/api/v1/services"
        d = self._req(path) or {}
        out = []
        for it in d.get("items", []):
            meta, spec, st = it["metadata"], it.get("spec", {}), it.get("status", {})
            out.append({
                "name": meta["name"], "namespace": meta["namespace"], "type": spec.get("type", "ClusterIP"),
                "clusterIP": spec.get("clusterIP", ""),
                "externalIP": (st.get("loadBalancer", {}).get("ingress") or [{}])[0].get("ip", ""),
                "ports": [{"name": p.get("name", ""), "port": p.get("port"), "targetPort": p.get("targetPort"),
                           "nodePort": p.get("nodePort"), "protocol": p.get("protocol", "TCP")} for p in spec.get("ports", [])],
                "selector": spec.get("selector", {}),
                "created": utc_to_local(meta.get("creationTimestamp", "")),
            })
        out.sort(key=lambda x: (x["namespace"], x["name"]))
        return out

    def events(self, ns=None, limit=80):
        path = "/api/v1/namespaces/%s/events" % ns if ns else "/api/v1/events"
        d = self._req(path) or {}
        out = []
        for e in d.get("items", []):
            io = e.get("involvedObject", {})
            ts = e.get("lastTimestamp") or e.get("eventTime") or e.get("metadata", {}).get("creationTimestamp", "")
            out.append({"type": e.get("type", "Normal"), "reason": e.get("reason", ""),
                        "message": e.get("message", ""), "namespace": e.get("metadata", {}).get("namespace", ""),
                        "object": "%s/%s" % (io.get("kind", ""), io.get("name", "")),
                        "count": e.get("count", 1), "time": utc_to_local(ts), "_raw": ts})
        out.sort(key=lambda x: x["_raw"], reverse=True)
        for x in out:
            x.pop("_raw", None)
        return out[:limit]

    def get_deployment(self, ns, name):
        return self._req("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name), allow_404=True)

    # ---------------- 写 ----------------
    def _patch(self, path, body):
        return self._req(path, method="PATCH", body=body, content_type="application/strategic-merge-patch+json")

    def scale(self, ns, name, replicas):
        return self._patch("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name),
                           {"spec": {"replicas": int(replicas)}})

    def update_image(self, ns, name, image, container=None):
        dep = self.get_deployment(ns, name)
        if not dep:
            raise HttpError(404, "Deployment %s/%s 不存在" % (ns, name))
        cs = dep["spec"]["template"]["spec"]["containers"]
        cname = container or cs[0]["name"]
        return self._patch("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name),
                           {"spec": {"template": {"spec": {"containers": [{"name": cname, "image": image}]}}}})

    def restart(self, ns, name):
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return self._patch("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name),
                           {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": ts}}}}})

    def delete_deployment(self, ns, name):
        return self._req("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name), method="DELETE", allow_404=True)

    def delete_service(self, ns, name):
        return self._req("/api/v1/namespaces/%s/services/%s" % (ns, name), method="DELETE", allow_404=True)

    def apply_deployment(self, ns, name, image, replicas, port, labels=None, env=None, container_name=None):
        labels = labels or {"app": name}
        container_name = container_name or name
        env_list = [{"name": k, "value": str(v)} for k, v in (env or {}).items()]
        container = {
            "name": container_name, "image": image,
            "ports": [{"containerPort": int(port), "protocol": "TCP"}],
            "resources": {"requests": {"cpu": "20m", "memory": "32Mi"},
                          "limits": {"cpu": "500m", "memory": "256Mi"}},
        }
        if env_list:
            container["env"] = env_list
        body = {
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": ns, "labels": labels},
            "spec": {
                "replicas": int(replicas),
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": {"containers": [container]}},
            },
        }
        path = "/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, name)
        existing = self.get_deployment(ns, name)
        if existing:
            # 仅更新镜像/副本数/端口，避免 selector 不可变问题
            patch = {"spec": {"replicas": int(replicas), "template": {"spec": {"containers": [container]}}}}
            return self._patch(path, patch)
        return self._req("/apis/apps/v1/namespaces/%s/deployments" % ns, method="POST", body=body)

    def apply_service(self, ns, name, port, target_port=None, service_type="ClusterIP", node_port=None, labels=None):
        labels = labels or {"app": name}
        target_port = int(target_port or port)
        body = {
            "apiVersion": "v1", "kind": "Service",
            "metadata": {"name": name, "namespace": ns, "labels": labels},
            "spec": {
                "type": service_type, "selector": labels,
                "ports": [{"name": "http", "port": int(port), "targetPort": target_port, "protocol": "TCP"}],
            },
        }
        if service_type == "NodePort" and node_port:
            body["spec"]["ports"][0]["nodePort"] = int(node_port)
        path = "/api/v1/namespaces/%s/services/%s" % (ns, name)
        existing = self._req(path, allow_404=True)
        if existing:
            patch = {"spec": {"type": service_type, "selector": labels,
                              "ports": [{"name": "http", "port": int(port), "targetPort": target_port, "protocol": "TCP"}]}}
            if service_type == "NodePort" and node_port:
                patch["spec"]["ports"][0]["nodePort"] = int(node_port)
            return self._req(path, method="PATCH", body=patch, content_type="application/strategic-merge-patch+json")
        return self._req("/api/v1/namespaces/%s/services" % ns, method="POST", body=body)

    def ensure_namespace(self, ns):
        existing = self._req("/api/v1/namespaces/%s" % ns, allow_404=True)
        if existing:
            return existing
        return self._req("/api/v1/namespaces", method="POST",
                         body={"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})

    def deployment_status(self, ns, name):
        dep = self.get_deployment(ns, name)
        if not dep:
            return None
        spec = dep.get("spec", {})
        st = dep.get("status", {})
        meta = dep.get("metadata", {})
        want = spec.get("replicas", 1)
        gen = meta.get("generation", 0)
        obs = st.get("observedGeneration", 0)
        return {
            "replicas": want, "ready": st.get("readyReplicas", 0),
            "updated": st.get("updatedReplicas", 0), "available": st.get("availableReplicas", 0),
            "total": st.get("replicas", 0), "generation": gen, "observedGeneration": obs,
            "image": spec.get("template", {}).get("spec", {}).get("containers", [{}])[0].get("image", ""),
            "done": (obs >= gen and want == st.get("updatedReplicas", 0)
                     and want == st.get("availableReplicas", 0) and want == st.get("replicas", 0)),
        }

    def wait_rollout(self, ns, name, timeout=240, interval=3):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            st = self.deployment_status(ns, name)
            if st is None:
                return False, "Deployment 不存在"
            last = st
            if st["done"]:
                return True, "就绪 %d/%d，镜像 %s" % (st["available"], st["replicas"], st["image"])
            time.sleep(interval)
        if last:
            return False, "等待超时：期望 %d 副本，就绪 %d，更新 %d，可用 %d，当前镜像 %s" % (
                last["replicas"], last["ready"], last["updated"], last["available"], last["image"])
        return False, "等待超时"

    def service_health(self, ns, name, timeout=5):
        """通过 ClusterIP 做 HTTP 探测，返回 (ok, detail)"""
        svc = self._req("/api/v1/namespaces/%s/services/%s" % (ns, name), allow_404=True)
        if not svc:
            return False, "Service 不存在"
        ip = svc.get("spec", {}).get("clusterIP", "")
        port = (svc.get("spec", {}).get("ports") or [{}])[0].get("port", 80)
        if not ip or ip == "None":
            return False, "Service 无 ClusterIP"
        url = "http://%s:%s/" % (ip, port)
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return True, "%s -> HTTP %s" % (url, r.status)
        except urllib.error.HTTPError as e:
            ok = e.code < 500
            return ok, "%s -> HTTP %s" % (url, e.code)
        except Exception as e:
            return False, "%s 探测失败: %s" % (url, e)


k8s_client = None


def get_k8s():
    global k8s_client
    if k8s_client is None:
        k8s_client = K8sClient()
    return k8s_client
