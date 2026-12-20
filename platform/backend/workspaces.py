# -*- coding: utf-8 -*-
"""多租户项目空间：工作空间(Workspace) -> 项目(Project) -> 成员/角色 -> 资源配额。

- 工作空间是顶层隔离单元；项目映射到 K8s Namespace 并绑定服务订阅(project 字段)。
- 项目配额以 JSON 存储（cpu/mem/pods/services 上限），同时可下发为 K8s ResourceQuota。
- 成员角色：owner / admin / editor / viewer。
"""
import json
import re

import store
from util import now_str

MEMBER_ROLES = ["owner", "admin", "editor", "viewer"]
DEFAULT_QUOTA = {"cpu": "4", "memory": "8Gi", "pods": "20", "services": "10"}


def _json_load(s, default):
    try:
        v = json.loads(s or "")
        return v if isinstance(v, dict) else dict(default)
    except Exception:
        return dict(default)


def _json_dump(v):
    return json.dumps(v, ensure_ascii=False)


# ==================== 工作空间 ====================
def list_workspaces():
    out = []
    for w in store.query("SELECT * FROM workspaces ORDER BY id"):
        d = dict(w)
        d["project_count"] = store.query_one(
            "SELECT COUNT(*) AS n FROM projects WHERE workspace_id=?", (w["id"],))["n"]
        d["member_count"] = store.query_one("""SELECT COUNT(DISTINCT pm.user_id) AS n FROM project_members pm
            JOIN projects p ON p.id=pm.project_id WHERE p.workspace_id=?""", (w["id"],))["n"]
        out.append(d)
    return out


def get_workspace(wid):
    w = store.query_one("SELECT * FROM workspaces WHERE id=?", (wid,))
    return dict(w) if w else None


def create_workspace(data, user="admin"):
    name = str(data.get("name", "")).strip()
    if not name or not re.match(r"^[a-z0-9][a-z0-9-]{1,63}$", name):
        raise ValueError("工作空间标识需为小写字母/数字/短横线，2-64 位")
    if store.query_one("SELECT id FROM workspaces WHERE name=?", (name,)):
        raise ValueError("工作空间标识已存在")
    ts = now_str()
    wid = store.execute("""INSERT INTO workspaces(name,display_name,description,status,created_at,updated_at)
                           VALUES(?,?,?,?,?,?)""",
                        (name, data.get("display_name") or name, data.get("description", ""),
                         data.get("status", "active"), ts, ts))
    store.audit(user, "创建工作空间", name)
    return get_workspace(wid)


def update_workspace(wid, data, user="admin"):
    w = get_workspace(wid)
    if not w:
        raise ValueError("工作空间不存在")
    store.execute("UPDATE workspaces SET display_name=?,description=?,status=?,updated_at=? WHERE id=?",
                  (data.get("display_name", w["display_name"]), data.get("description", w["description"]),
                   data.get("status", w["status"]), now_str(), wid))
    store.audit(user, "更新工作空间", w["name"])
    return get_workspace(wid)


def delete_workspace(wid, user="admin"):
    w = get_workspace(wid)
    if not w:
        raise ValueError("工作空间不存在")
    projs = store.query("SELECT id,name FROM projects WHERE workspace_id=?", (wid,))
    for p in projs:
        store.execute("DELETE FROM project_members WHERE project_id=?", (p["id"],))
        store.execute("DELETE FROM service_bindings WHERE project=?", (p["name"],))
    store.execute("DELETE FROM projects WHERE workspace_id=?", (wid,))
    store.execute("DELETE FROM workspaces WHERE id=?", (wid,))
    store.audit(user, "删除工作空间", w["name"])
    return True


# ==================== 项目 ====================
def list_projects(workspace_id=None):
    sql = """SELECT p.*, w.name AS workspace_name FROM projects p
             LEFT JOIN workspaces w ON w.id=p.workspace_id"""
    args = ()
    if workspace_id:
        sql += " WHERE p.workspace_id=?"
        args = (workspace_id,)
    sql += " ORDER BY p.id"
    out = []
    for p in store.query(sql, args):
        d = dict(p)
        d["quota"] = _json_load(p["quota"], DEFAULT_QUOTA)
        d["member_count"] = store.query_one(
            "SELECT COUNT(*) AS n FROM project_members WHERE project_id=?", (p["id"],))["n"]
        d["service_count"] = store.query_one(
            "SELECT COUNT(*) AS n FROM service_bindings WHERE project=?", (p["name"],))["n"]
        out.append(d)
    return out


def get_project(pid):
    p = store.query_one("""SELECT p.*, w.name AS workspace_name FROM projects p
                           LEFT JOIN workspaces w ON w.id=p.workspace_id WHERE p.id=?""", (pid,))
    if not p:
        return None
    d = dict(p)
    d["quota"] = _json_load(p["quota"], DEFAULT_QUOTA)
    d["members"] = list_members(pid)
    d["services"] = [dict(r) for r in store.query(
        "SELECT s.id,s.name,s.type FROM service_bindings b JOIN service_instances s ON s.id=b.service_id WHERE b.project=?",
        (d["name"],))]
    return d


def create_project(data, user="admin"):
    name = str(data.get("name", "")).strip()
    if not name or not re.match(r"^[a-z0-9][a-z0-9-]{1,63}$", name):
        raise ValueError("项目标识需为小写字母/数字/短横线，2-64 位")
    wid = data.get("workspace_id")
    if not wid or not get_workspace(wid):
        raise ValueError("所属工作空间不存在")
    if store.query_one("SELECT id FROM projects WHERE workspace_id=? AND name=?", (wid, name)):
        raise ValueError("该工作空间下项目标识已存在")
    ns = data.get("namespace") or name
    quota = data.get("quota") or DEFAULT_QUOTA
    if not isinstance(quota, dict):
        raise ValueError("quota 必须为对象")
    ts = now_str()
    pid = store.execute("""INSERT INTO projects(workspace_id,name,display_name,namespace,description,status,quota,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (wid, name, data.get("display_name") or name, ns, data.get("description", ""),
                         data.get("status", "active"), _json_dump(quota), ts, ts))
    store.audit(user, "创建项目", name)
    return get_project(pid)


def update_project(pid, data, user="admin"):
    p = store.query_one("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise ValueError("项目不存在")
    quota = data.get("quota", _json_load(p["quota"], DEFAULT_QUOTA))
    if not isinstance(quota, dict):
        raise ValueError("quota 必须为对象")
    store.execute("""UPDATE projects SET display_name=?,namespace=?,description=?,status=?,quota=?,updated_at=? WHERE id=?""",
                  (data.get("display_name", p["display_name"]), data.get("namespace", p["namespace"]),
                   data.get("description", p["description"]), data.get("status", p["status"]),
                   _json_dump(quota), now_str(), pid))
    store.audit(user, "更新项目", p["name"])
    return get_project(pid)


def delete_project(pid, user="admin"):
    p = store.query_one("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise ValueError("项目不存在")
    store.execute("DELETE FROM project_members WHERE project_id=?", (pid,))
    store.execute("DELETE FROM service_bindings WHERE project=?", (p["name"],))
    store.execute("DELETE FROM projects WHERE id=?", (pid,))
    store.audit(user, "删除项目", p["name"])
    return True


# ==================== 成员 ====================
def list_members(pid):
    return [dict(r) for r in store.query("""SELECT pm.id,pm.project_id,pm.user_id,pm.role,pm.created_at,
        u.username,u.display_name,u.email FROM project_members pm
        LEFT JOIN users u ON u.id=pm.user_id WHERE pm.project_id=? ORDER BY pm.id""", (pid,))]


def add_member(pid, data, user="admin"):
    p = store.query_one("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise ValueError("项目不存在")
    uid = data.get("user_id")
    if not uid or not store.query_one("SELECT id FROM users WHERE id=?", (uid,)):
        raise ValueError("用户不存在")
    role = data.get("role", "viewer")
    if role not in MEMBER_ROLES:
        raise ValueError("成员角色不合法")
    if store.query_one("SELECT id FROM project_members WHERE project_id=? AND user_id=?", (pid, uid)):
        raise ValueError("用户已是该项目成员")
    mid = store.execute("INSERT INTO project_members(project_id,user_id,role,created_at) VALUES(?,?,?,?)",
                        (pid, uid, role, now_str()))
    store.audit(user, "添加项目成员", "%s/user=%s" % (p["name"], uid))
    return dict(store.query_one("""SELECT pm.*,u.username FROM project_members pm
        LEFT JOIN users u ON u.id=pm.user_id WHERE pm.id=?""", (mid,)))


def update_member(mid, data, user="admin"):
    role = data.get("role")
    if role not in MEMBER_ROLES:
        raise ValueError("成员角色不合法")
    store.execute("UPDATE project_members SET role=? WHERE id=?", (role, mid))
    return dict(store.query_one("""SELECT pm.*,u.username FROM project_members pm
        LEFT JOIN users u ON u.id=pm.user_id WHERE pm.id=?""", (mid,)))


def remove_member(mid, user="admin"):
    store.execute("DELETE FROM project_members WHERE id=?", (mid,))
    store.audit(user, "移除项目成员", "member=%s" % mid)
    return True


# ==================== 配额下发到 K8s ====================
def apply_quota(pid, user="admin"):
    """把项目配额下发为对应 Namespace 的 ResourceQuota（需集群可达）"""
    p = get_project(pid)
    if not p:
        raise ValueError("项目不存在")
    from k8s_ext import apply_object
    from k8s_client import get_k8s
    ns = p["namespace"]
    get_k8s().ensure_namespace(ns)
    q = p["quota"]
    hard = {}
    for k, src in (("requests.cpu", "cpu"), ("requests.memory", "memory"),
                   ("pods", "pods"), ("services", "services")):
        if q.get(src):
            hard[k] = str(q[src])
    obj = {"apiVersion": "v1", "kind": "ResourceQuota",
           "metadata": {"name": "cloudops-quota", "namespace": ns},
           "spec": {"hard": hard}}
    apply_object(obj, default_ns=ns)
    store.audit(user, "下发项目配额", "%s/%s" % (p["name"], ns))
    return {"namespace": ns, "hard": hard}


def stats():
    return {
        "workspaces": store.query_one("SELECT COUNT(*) AS n FROM workspaces")["n"],
        "projects": store.query_one("SELECT COUNT(*) AS n FROM projects")["n"],
        "members": store.query_one("SELECT COUNT(*) AS n FROM project_members")["n"],
        "active_projects": store.query_one("SELECT COUNT(*) AS n FROM projects WHERE status='active'")["n"],
    }
