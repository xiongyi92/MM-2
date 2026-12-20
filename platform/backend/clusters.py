#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多集群纳管：登记多个 K8s 集群，切换上下文，查看节点/命名空间。

集群凭据来源（优先级）：
  1) 显式 api_server + token（登记时填写）
  2) kubeconfig 路径（登记时填写，服务端读取 server/token）
  3) 当前上下文（incluster / 配置中心默认），以 "local" 集群表示

集群信息保存在 store 的 k8s_clusters 表，token 字段脱敏展示。
"""
from __future__ import annotations

import json
import os
import re
import ssl
import urllib.request
import urllib.error

import store
from util import HttpError, now_str


def _mask(s):
    s = str(s or "")
    if not s:
        return ""
    if len(s) <= 8:
        return s[:2] + "***"
    return s[:4] + "***" + s[-4:]


class ClusterClient:
    """针对单个集群的轻量 K8s API 客户端。"""
    def __init__(self, api_server="", token="", kubeconfig=""):
        self.base = None
        self.token = None
        self.ssl_ctx = ssl._create_unverified_context()
        if api_server:
            self.base = api_server.rstrip("/")
            self.token = token or None
        elif kubeconfig:
            try:
                text = open(kubeconfig, "r", encoding="utf-8").read()
            except Exception:
                raise HttpError(0, "未找到 kubeconfig: %s" % kubeconfig)
            m = re.search(r"server:\s*(\S+)", text)
            if not m:
                raise HttpError(0, "kubeconfig 未找到 server")
            self.base = m.group(1).rstrip("/")
            mt = re.search(r"token:\s*(\S+)", text)
            if mt:
                self.token = mt.group(1)
        else:
            # 本地上下文：复用 k8s_client 已解析的连接
            from k8s_client import get_k8s
            k = get_k8s()
            self.base, self.token, self.ssl_ctx = k.base, k.token, k.ssl_ctx

    def req(self, path, timeout=15):
        if not self.base:
            raise HttpError(0, "集群未配置 API Server")
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx) as r:
                text = r.read().decode("utf-8", "replace")
                return json.loads(text) if text.strip() else {}
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(err).get("message", err)
            except Exception:
                msg = err
            raise HttpError(e.code, "K8s API: %s" % str(msg)[:300])
        except urllib.error.URLError as e:
            raise HttpError(0, "连接失败: %s" % getattr(e, "reason", e))

    def version(self):
        return self.req("/version")

    def nodes(self):
        d = self.req("/api/v1/nodes") or {}
        out = []
        for n in d.get("items", []):
            meta = n["metadata"]
            st = n.get("status", {})
            conds = {c["type"]: c["status"] for c in st.get("conditions", [])}
            labels = meta.get("labels", {})
            roles = [k.split("/", 1)[1] for k in labels if k.startswith("node-role.kubernetes.io/")]
            out.append({
                "name": meta["name"],
                "ready": conds.get("Ready") == "True",
                "roles": roles or ["worker"],
                "version": st.get("nodeInfo", {}).get("kubeletVersion", ""),
                "os": st.get("nodeInfo", {}).get("osImage", ""),
                "cpu": st.get("capacity", {}).get("cpu", ""),
                "memory": st.get("capacity", {}).get("memory", ""),
            })
        return out

    def namespaces(self):
        d = self.req("/api/v1/namespaces") or {}
        return [{"name": n["metadata"]["name"],
                 "status": n.get("status", {}).get("phase", "")}
                for n in d.get("items", [])]


def _client(row):
    return ClusterClient(row.get("api_server") or "", row.get("token") or "", row.get("kubeconfig") or "")


def list_clusters():
    rows = store.query("SELECT * FROM k8s_clusters ORDER BY id")
    out = []
    for r in rows:
        d = dict(r)
        d["token_masked"] = _mask(d.get("token"))
        d.pop("token", None)  # 不返回明文 token
        out.append(d)
    return out


def get_cluster(cid):
    rows = store.query("SELECT * FROM k8s_clusters WHERE id=?", (cid,))
    return dict(rows[0]) if rows else None


def add_cluster(data):
    name = str(data.get("name", "")).strip()
    if not name:
        raise HttpError(400, "集群名称不能为空")
    if store.query("SELECT id FROM k8s_clusters WHERE name=?", (name,)):
        raise HttpError(400, "集群名称已存在")
    now = now_str()
    cid = store.execute(
        "INSERT INTO k8s_clusters(name,display_name,api_server,token,kubeconfig,description,is_active,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (name, str(data.get("display_name") or name), str(data.get("api_server") or "").strip(),
         str(data.get("token") or "").strip(), str(data.get("kubeconfig") or "").strip(),
         str(data.get("description") or ""), 0 if data.get("is_active") is False else 1, now, now))
    return {"id": cid}


def update_cluster(cid, data):
    row = get_cluster(cid)
    if not row:
        raise HttpError(404, "集群不存在")
    fields = []
    args = []
    for k in ("display_name", "api_server", "token", "kubeconfig", "description", "is_active"):
        if k in data:
            fields.append("%s=?" % k)
            v = data[k]
            if k == "is_active":
                v = 1 if v else 0
            args.append(v)
    if not fields:
        return {"ok": True}
    fields.append("updated_at=?")
    args.append(now_str())
    args.append(cid)
    store.execute("UPDATE k8s_clusters SET %s WHERE id=?" % ",".join(fields), tuple(args))
    return {"ok": True}


def delete_cluster(cid):
    store.execute("DELETE FROM k8s_clusters WHERE id=?", (cid,))
    return {"ok": True}


def test_cluster(cid):
    row = get_cluster(cid)
    if not row:
        raise HttpError(404, "集群不存在")
    try:
        v = _client(row).version()
        return {"ok": True, "version": v.get("gitVersion", v.get("platform", "unknown")), "detail": "连接成功"}
    except Exception as e:
        return {"ok": False, "version": "", "detail": str(e)[:300]}


def cluster_detail(cid):
    row = get_cluster(cid)
    if not row:
        raise HttpError(404, "集群不存在")
    c = _client(row)
    try:
        v = c.version()
        nodes = c.nodes()
        namespaces = c.namespaces()
        return {
            "id": row["id"], "name": row["name"], "display_name": row["display_name"],
            "version": v.get("gitVersion", ""),
            "nodes": nodes, "namespaces": namespaces,
            "node_count": len(nodes), "ns_count": len(namespaces),
            "ready_count": sum(1 for n in nodes if n["ready"]),
        }
    except HttpError:
        raise
    except Exception as e:
        raise HttpError(0, "读取集群信息失败: %s" % str(e)[:300])


def stats():
    rows = store.query("SELECT * FROM k8s_clusters")
    return {"total": len(rows), "active": sum(1 for r in rows if r["is_active"])}
