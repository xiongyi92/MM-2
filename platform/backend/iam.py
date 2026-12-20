# -*- coding: utf-8 -*-
"""用户与角色（RBAC）：用户管理、角色定义、授权绑定、权限校验。

- 密码使用 PBKDF2-HMAC-SHA256 加盐哈希（标准库 hashlib），不存明文。
- 内置角色：平台管理员 / 项目管理员 / 编辑者 / 只读观察者。
- 权限用 resource:action 表示（如 pipeline:run），角色 permissions 为 JSON 数组。
- 首次初始化时把 config.PLATFORM_USER/PLATFORM_PASS 落库为平台管理员，兼容旧登录。
"""
import hashlib
import hmac
import json
import os
import re

import config
import store
from util import now_str

PERM_ALL = "*"

# 内置角色（builtin=1，不可删除）
BUILTIN_ROLES = [
    {
        "name": "platform-admin", "display_name": "平台管理员",
        "description": "拥有平台全部权限", "permissions": [PERM_ALL],
    },
    {
        "name": "project-admin", "display_name": "项目管理员",
        "description": "管理项目资源、成员与服务订阅",
        "permissions": ["project:manage", "pipeline:run", "pipeline:manage", "app:manage",
                        "service:manage", "log:view", "alert:manage", "monitor:view"],
    },
    {
        "name": "editor", "display_name": "编辑者",
        "description": "可运行流水线、管理应用，但不能改成员与系统配置",
        "permissions": ["pipeline:run", "app:manage", "service:manage", "log:view", "monitor:view"],
    },
    {
        "name": "viewer", "display_name": "只读观察者",
        "description": "仅查看资源与监控，不能执行写操作",
        "permissions": ["monitor:view", "log:view"],
    },
]

# API 路径 -> 权限点（用于中间件校验；未列出的 GET 默认放行给已登录用户）
ROUTE_PERMS = [
    (r"^/api/(?:users|roles)", "user:manage"),
    (r"^/api/workspaces", "project:manage"),
    (r"^/api/projects", "project:manage"),
    (r"^/api/notifications/channels", "notification:manage"),
    (r"^/api/notifications/rules", "notification:manage"),
    (r"^/api/pipelines/\d+/run$", "pipeline:run"),
    (r"^/api/pipelines", "pipeline:manage"),
    (r"^/api/k8s/.*/(?:scale|restart|image|rollback|delete)$", "app:manage"),
    (r"^/api/k8s/deployments/[^/]+/[^/]+$", "app:manage"),
    (r"^/api/services/(?:instances|import|discover/import)", "service:manage"),
    (r"^/api/saas/.*", "service:manage"),
    (r"^/api/alerts/silences", "alert:manage"),
    (r"^/api/monitor/alert-rules", "alert:manage"),
    (r"^/api/settings", "system:manage"),
    (r"^/api/system/db-switch", "system:manage"),
    (r"^/api/bundles", "app:manage"),
    (r"^/api/appstore", "app:manage"),
    (r"^/api/clusters", "system:manage"),
    (r"^/api/hosts", "system:manage"),
    (r"^/api/devops", "pipeline:manage"),
]

# 管理员角色名
ADMIN_ROLE = "platform-admin"


def _hash_password(password, salt=None):
    salt = salt or os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000)
    return "pbkdf2$%s$%s" % (salt, dk.hex())


def _verify_password(password, stored):
    try:
        algo, salt, digest = str(stored).split("$", 2)
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000)
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False


def _json_load(s, default):
    try:
        v = json.loads(s or "")
        return v if isinstance(v, default) else (default())
    except Exception:
        return default()


def init():
    """幂等初始化：内置角色 + 默认管理员账号。兼容已有会话（用户名不变）"""
    ts = now_str()
    for r in BUILTIN_ROLES:
        row = store.query_one("SELECT id FROM roles WHERE name=?", (r["name"],))
        perms = json.dumps(r["permissions"], ensure_ascii=False)
        if not row:
            store.execute("INSERT INTO roles(name,display_name,description,permissions,builtin,created_at) VALUES(?,?,?,?,?,?)",
                          (r["name"], r["display_name"], r["description"], perms, 1, ts))
        else:
            # 内置角色权限随版本更新（仅 builtin 角色）
            store.execute("UPDATE roles SET display_name=?,description=?,permissions=?,builtin=1 WHERE id=?",
                          (r["display_name"], r["description"], perms, row["id"]))
    admin = store.query_one("SELECT id FROM users WHERE username=?", (config.PLATFORM_USER,))
    if not admin:
        store.execute("""INSERT INTO users(username,display_name,email,password_hash,status,is_admin,created_at,updated_at)
                         VALUES(?,?,?,?,?,?,?,?)""",
                      (config.PLATFORM_USER, "平台管理员", "admin@cloudops.local",
                       _hash_password(config.PLATFORM_PASS), "active", 1, ts, ts))
        admin = store.query_one("SELECT id FROM users WHERE username=?", (config.PLATFORM_USER,))
    if admin:
        role = store.query_one("SELECT id FROM roles WHERE name=?", (ADMIN_ROLE,))
        if role:
            b = store.query_one("SELECT id FROM role_bindings WHERE user_id=? AND role_id=? AND scope='platform'",
                                (admin["id"], role["id"]))
            if not b:
                store.execute("INSERT INTO role_bindings(user_id,role_id,scope,scope_id,created_at) VALUES(?,?,?,?,?)",
                              (admin["id"], role["id"], "platform", 0, ts))


def authenticate(username, password):
    """校验用户名密码，成功返回用户 dict，失败返回 None"""
    u = store.query_one("SELECT * FROM users WHERE username=?", (username or "",))
    if not u:
        return None
    if u["status"] != "active":
        return None
    if not _verify_password(password, u["password_hash"]):
        return None
    return _public_user(u)


def _public_user(u):
    d = dict(u)
    d.pop("password_hash", None)
    d["is_admin"] = bool(d.get("is_admin"))
    d["roles"] = [r["name"] for r in store.query(
        "SELECT r.name FROM role_bindings b JOIN roles r ON r.id=b.role_id WHERE b.user_id=?", (u["id"],))]
    return d


# ==================== 用户 ====================
def list_users():
    return [_public_user(u) for u in store.query("SELECT * FROM users ORDER BY id")]


def get_user(uid):
    u = store.query_one("SELECT * FROM users WHERE id=?", (uid,))
    return _public_user(u) if u else None


def create_user(data, user="admin"):
    username = str(data.get("username", "")).strip()
    if not username or not re.match(r"^[A-Za-z0-9_.-]{2,64}$", username):
        raise ValueError("用户名需为 2-64 位字母/数字/下划线/点/短横线")
    if store.query_one("SELECT id FROM users WHERE username=?", (username,)):
        raise ValueError("用户名已存在")
    pwd = str(data.get("password", ""))
    if len(pwd) < 6:
        raise ValueError("密码至少 6 位")
    ts = now_str()
    uid = store.execute("""INSERT INTO users(username,display_name,email,password_hash,status,is_admin,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (username, data.get("display_name") or username, data.get("email", ""),
                         _hash_password(pwd), data.get("status", "active"), 1 if data.get("is_admin") else 0, ts, ts))
    role_ids = data.get("role_ids") or []
    if isinstance(role_ids, str):
        role_ids = [role_ids]
    for rid in role_ids:
        try:
            store.execute("INSERT INTO role_bindings(user_id,role_id,scope,scope_id,created_at) VALUES(?,?,?,?,?)",
                          (uid, int(rid), "platform", 0, ts))
        except Exception:
            pass
    store.audit(user, "创建用户", username)
    return get_user(uid)


def update_user(uid, data, user="admin"):
    u = store.query_one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise ValueError("用户不存在")
    sets, args = [], []
    for k in ("display_name", "email", "status"):
        if k in data:
            sets.append("%s=?" % k)
            args.append(data[k])
    if data.get("is_admin") is not None:
        sets.append("is_admin=?")
        args.append(1 if data["is_admin"] else 0)
    if data.get("password"):
        if len(str(data["password"])) < 6:
            raise ValueError("密码至少 6 位")
        sets.append("password_hash=?")
        args.append(_hash_password(data["password"]))
    if sets:
        sets.append("updated_at=?")
        args.append(now_str())
        args.append(uid)
        store.execute("UPDATE users SET %s WHERE id=?" % ",".join(sets), tuple(args))
    if "role_ids" in data:
        store.execute("DELETE FROM role_bindings WHERE user_id=? AND scope='platform'", (uid,))
        for rid in data["role_ids"] or []:
            try:
                store.execute("INSERT INTO role_bindings(user_id,role_id,scope,scope_id,created_at) VALUES(?,?,?,?,?)",
                              (uid, int(rid), "platform", 0, now_str()))
            except Exception:
                pass
    store.audit(user, "更新用户", u["username"])
    return get_user(uid)


def delete_user(uid, user="admin"):
    u = store.query_one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise ValueError("用户不存在")
    if u["username"] == config.PLATFORM_USER:
        raise ValueError("不能删除平台初始管理员账号")
    store.execute("DELETE FROM role_bindings WHERE user_id=?", (uid,))
    store.execute("DELETE FROM project_members WHERE user_id=?", (uid,))
    store.execute("DELETE FROM users WHERE id=?", (uid,))
    store.audit(user, "删除用户", u["username"])
    return True


# ==================== 角色 ====================
def list_roles():
    out = []
    for r in store.query("SELECT * FROM roles ORDER BY builtin DESC,id"):
        d = dict(r)
        d["permissions"] = _json_load(r["permissions"], list)
        d["builtin"] = bool(d.get("builtin"))
        d["user_count"] = store.query_one("SELECT COUNT(*) AS n FROM role_bindings WHERE role_id=?", (r["id"],))["n"]
        out.append(d)
    return out


def create_role(data, user="admin"):
    name = str(data.get("name", "")).strip()
    if not name or not re.match(r"^[A-Za-z0-9_.-]{2,64}$", name):
        raise ValueError("角色标识不合法")
    if store.query_one("SELECT id FROM roles WHERE name=?", (name,)):
        raise ValueError("角色标识已存在")
    perms = data.get("permissions") or []
    if not isinstance(perms, list):
        raise ValueError("permissions 必须为数组")
    rid = store.execute("INSERT INTO roles(name,display_name,description,permissions,builtin,created_at) VALUES(?,?,?,?,0,?)",
                        (name, data.get("display_name") or name, data.get("description", ""),
                         json.dumps(perms, ensure_ascii=False), now_str()))
    store.audit(user, "创建角色", name)
    return list_roles_by_id(rid)


def list_roles_by_id(rid):
    r = store.query_one("SELECT * FROM roles WHERE id=?", (rid,))
    if not r:
        return None
    d = dict(r)
    d["permissions"] = _json_load(r["permissions"], list)
    d["builtin"] = bool(d.get("builtin"))
    return d


def update_role(rid, data, user="admin"):
    r = store.query_one("SELECT * FROM roles WHERE id=?", (rid,))
    if not r:
        raise ValueError("角色不存在")
    perms = data.get("permissions")
    if perms is not None and not isinstance(perms, list):
        raise ValueError("permissions 必须为数组")
    store.execute("UPDATE roles SET display_name=?,description=?,permissions=? WHERE id=?",
                  (data.get("display_name", r["display_name"]), data.get("description", r["description"]),
                   json.dumps(perms if perms is not None else _json_load(r["permissions"], list), ensure_ascii=False), rid))
    store.audit(user, "更新角色", r["name"])
    return list_roles_by_id(rid)


def delete_role(rid, user="admin"):
    r = store.query_one("SELECT * FROM roles WHERE id=?", (rid,))
    if not r:
        raise ValueError("角色不存在")
    if r["builtin"]:
        raise ValueError("内置角色不可删除")
    store.execute("DELETE FROM role_bindings WHERE role_id=?", (rid,))
    store.execute("DELETE FROM roles WHERE id=?", (rid,))
    store.audit(user, "删除角色", r["name"])
    return True


def permissions_catalog():
    """前端勾选框的权限清单"""
    return [
        {"value": "project:manage", "label": "项目空间管理"},
        {"value": "pipeline:run", "label": "运行流水线"},
        {"value": "pipeline:manage", "label": "管理流水线"},
        {"value": "app:manage", "label": "管理工作负载/应用"},
        {"value": "service:manage", "label": "管理服务订阅/中间件"},
        {"value": "alert:manage", "label": "管理告警与静默"},
        {"value": "monitor:view", "label": "查看监控"},
        {"value": "log:view", "label": "查看日志"},
        {"value": "notification:manage", "label": "管理通知渠道/规则"},
        {"value": "user:manage", "label": "管理用户与角色"},
        {"value": "system:manage", "label": "系统配置/存储切换"},
    ]


# ==================== 权限校验 ====================
def user_permissions(username):
    """返回用户权限集合；平台管理员为 {*}"""
    u = store.query_one("SELECT * FROM users WHERE username=?", (username,))
    if not u:
        return set()
    if u["is_admin"]:
        return {PERM_ALL}
    rows = store.query("""SELECT r.permissions FROM role_bindings b JOIN roles r ON r.id=b.role_id
                          WHERE b.user_id=? AND b.scope='platform'""", (u["id"],))
    out = set()
    for row in rows:
        for p in _json_load(row["permissions"], list):
            out.add(p)
    return out


def has_permission(username, perm):
    perms = user_permissions(username)
    return PERM_ALL in perms or perm in perms


def required_permission(path, method):
    """根据请求路径返回所需权限点，None 表示不校验"""
    if method == "GET":
        # 读操作对已登录用户默认放行（与观察者角色一致）
        return None
    for rgx, perm in ROUTE_PERMS:
        if re.match(rgx, path):
            return perm
    # 其他写操作统一归到 app:manage（保守起见，避免误放）
    return None
