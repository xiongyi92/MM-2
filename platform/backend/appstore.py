# -*- coding: utf-8 -*-
"""应用商店：Helm 仓库管理、chart 索引、应用模板、应用实例发布。

设计为平台内置的轻量实现，不依赖 helm 二进制：
- 应用商店仓库：保存 Helm repository 的 name / url / 描述 / 认证，并拉取 index.yaml 解析 chart 列表
- 应用模板：从仓库 chart 中保存可一键部署的模板（含 values 字段）
- 应用实例：通过流水线/部署包下发到 K8s，并记录发布历史
"""
import json
import time
import urllib.parse

import store
from util import HttpError, http_json, now_str


def _now():
    return now_str()


def _paginate(base_sql, args, keyword="", search_cols=(), order="", limit=50, offset=0):
    """通用分页 + 关键字搜索。返回 {rows, total, limit, offset}。

    base_sql 不含 ORDER BY / LIMIT；order 为 "ORDER BY ..." 片段；
    search_cols 为参与 LIKE 的列名（调用方保证列安全）。
    """
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    where, wargs = "", list(args or ())
    kw = str(keyword or "").strip()
    if kw and search_cols:
        cond = " OR ".join("%s LIKE ?" % c for c in search_cols)
        where = (" AND " if " WHERE " in base_sql.upper() else " WHERE ") + "(" + cond + ")"
        wargs = wargs + ["%" + kw + "%"] * len(search_cols)
    filtered = base_sql + where
    try:
        total = store.query("SELECT COUNT(*) AS c FROM (" + filtered + ") AS _t", tuple(wargs))[0]["c"]
    except Exception:
        total = 0
    paged = filtered + (" " + order if order else "") + " LIMIT %d OFFSET %d" % (limit, offset)
    rows = store.query(paged, tuple(wargs))
    return {"rows": [dict(r) for r in rows], "total": int(total), "limit": limit, "offset": offset}


def _slug(s):
    s = str(s or "").strip().lower()
    out = "".join(c if c.isalnum() or c in "-_." else "-" for c in s)
    return out.strip("-")[:60] or "repo"


# ---------------- 商店仓库 ----------------
def list_repos(keyword="", limit=0, offset=0, paged=False):
    if not paged:
        rows = store.query("SELECT * FROM app_stores ORDER BY id")
        for r in rows:
            r["charts"] = int(r.get("chart_count") or 0)
        return rows
    res = _paginate("SELECT * FROM app_stores", (), keyword,
                    ("name", "display_name", "url", "description"),
                    "ORDER BY id DESC", limit, offset)
    for r in res["rows"]:
        r["charts"] = int(r.get("chart_count") or 0)
    return res


def _parse_index(repo_url, data):
    """轻量解析 Helm index.yaml，返回 chart 条目列表。"""
    charts = []
    if not isinstance(data, dict):
        return charts
    entries = data.get("entries") or {}
    for name, vers in entries.items():
        if not isinstance(vers, list):
            continue
        latest = vers[0] if vers else {}
        charts.append({
            "name": name,
            "display_name": latest.get("description") or name,
            "version": latest.get("version", ""),
            "app_version": latest.get("appVersion", ""),
            "description": latest.get("description", ""),
            "home": latest.get("home", ""),
            "icon": latest.get("icon", ""),
            "maintainers": [m.get("name", "") for m in (latest.get("maintainers") or []) if isinstance(m, dict)],
            "versions": [str(v.get("version", "")) for v in vers if isinstance(v, dict)][:40],
            "urls": [u for u in (latest.get("urls") or []) if u][:5],
        })
    charts.sort(key=lambda x: x["name"])
    return charts


def refresh_repo(repo_id):
    rows = store.query("SELECT * FROM app_stores WHERE id=?", (repo_id,))
    if not rows:
        raise HttpError(404, "应用仓库不存在")
    repo = rows[0]
    url = (repo.get("url") or "").rstrip("/")
    if not url:
        raise HttpError(400, "仓库地址为空")
    index_url = url + "/index.yaml"
    # 先按 JSON 尝试（部分私有仓库暴露 JSON 索引），否则拉取 YAML 文本做轻量解析
    raw = None
    charts = []
    try:
        raw = http_json(index_url, raw=True, timeout=15)
    except Exception as e:
        raise HttpError(502, "拉取仓库索引失败：%s" % str(e)[:160])
    try:
        # util.http_json 对 YAML 会返回文本
        text = raw if isinstance(raw, str) else json.dumps(raw)
        charts = _parse_index_text(text)
    except Exception as e:
        raise HttpError(502, "解析仓库索引失败：%s" % str(e)[:160])
    store.execute("UPDATE app_stores SET chart_count=?, charts_json=?, updated_at=? WHERE id=?",
                  (len(charts), json.dumps(charts, ensure_ascii=False), _now(), repo_id))
    return {"id": repo_id, "chart_count": len(charts), "charts": charts}


def _parse_index_text(text):
    """极简 YAML 解析：提取 entries -> chart -> 首个版本的关键字段。"""
    charts = []
    if not text:
        return charts
    lines = text.splitlines()
    in_entries = False
    cur_name = None
    cur = None
    for line in lines:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        s = line.strip()
        if s.startswith("entries:"):
            in_entries = True
            continue
        if in_entries and indent == 0 and not s.startswith("-"):
            in_entries = False
        if not in_entries:
            continue
        if indent == 2 and s.endswith(":"):
            cur_name = s[:-1].strip().strip('"')
            cur = {"name": cur_name, "display_name": cur_name, "version": "", "app_version": "",
                   "description": "", "home": "", "icon": "", "maintainers": [], "versions": [], "urls": []}
            charts.append(cur)
            continue
        if cur is not None and s.startswith("- "):
            # 新版本条目：只取首个版本的字段
            if cur["version"]:
                cur = None
            continue
        if cur is None:
            continue
        if ":" in s:
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "version" and not cur["version"]:
                cur["version"] = v
                cur["versions"] = [v]
            elif k == "appVersion" and not cur["app_version"]:
                cur["app_version"] = v
            elif k == "description" and not cur["description"]:
                cur["description"] = v
            elif k == "home" and not cur["home"]:
                cur["home"] = v
            elif k == "icon" and not cur["icon"]:
                cur["icon"] = v
    return charts


def add_repo(data):
    name = str(data.get("name", "")).strip()
    url = str(data.get("url", "")).strip()
    if not name or not url:
        raise HttpError(400, "仓库名称和地址不能为空")
    if not url.startswith("http"):
        raise HttpError(400, "仓库地址必须以 http/https 开头")
    if store.query("SELECT id FROM app_stores WHERE name=?", (name,)):
        raise HttpError(400, "仓库名称已存在")
    rid = store.execute(
        "INSERT INTO app_stores(name,url,display_name,description,auth_user,auth_pass,chart_count,charts_json,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (name, url, str(data.get("display_name") or name), str(data.get("description") or ""),
         str(data.get("auth_user") or ""), str(data.get("auth_pass") or ""), 0, "[]", _now(), _now()))
    try:
        refresh_repo(rid)
    except Exception:
        pass
    return {"id": rid}


def delete_repo(repo_id):
    store.execute("DELETE FROM app_stores WHERE id=?", (repo_id,))
    store.execute("DELETE FROM app_templates WHERE repo_id=?", (repo_id,))
    return {"ok": True}


def get_repo_charts(repo_id, keyword="", limit=0, offset=0, paged=False):
    rows = store.query("SELECT * FROM app_stores WHERE id=?", (repo_id,))
    if not rows:
        raise HttpError(404, "应用仓库不存在")
    r = rows[0]
    try:
        charts = json.loads(r.get("charts_json") or "[]")
    except Exception:
        charts = []
    if not paged:
        return charts
    kw = str(keyword or "").strip().lower()
    if kw:
        fields = ("name", "display_name", "version", "app_version", "description")
        charts = [c for c in charts
                  if any(kw in str(c.get(f) or "").lower() for f in fields)]
    limit = max(1, min(int(limit or 12), 200))
    offset = max(0, int(offset or 0))
    return {"rows": charts[offset:offset + limit], "total": len(charts),
            "limit": limit, "offset": offset}


# ---------------- 应用模板 ----------------
def list_templates(keyword="", limit=0, offset=0, paged=False):
    sql = ("SELECT t.*, s.name AS repo_name FROM app_templates t "
           "LEFT JOIN app_stores s ON s.id=t.repo_id")
    if not paged:
        return store.query(sql + " ORDER BY t.id DESC")
    return _paginate(sql, (), keyword,
                     ("t.name", "t.chart", "t.version", "t.description", "s.name"),
                     "ORDER BY t.id DESC", limit, offset)


def add_template(data):
    name = str(data.get("name", "")).strip()
    chart = str(data.get("chart", "")).strip()
    if not name or not chart:
        raise HttpError(400, "模板名称和 chart 名称不能为空")
    tid = store.execute(
        "INSERT INTO app_templates(name,repo_id,chart,version,description,values_json,created_at) VALUES(?,?,?,?,?,?,?)",
        (name, data.get("repo_id"), chart, str(data.get("version") or ""),
         str(data.get("description") or ""), json.dumps(data.get("values") or {}, ensure_ascii=False), _now()))
    return {"id": tid}


def delete_template(tpl_id):
    store.execute("DELETE FROM app_templates WHERE id=?", (tpl_id,))
    return {"ok": True}


def get_template(tpl_id):
    rows = store.query("SELECT * FROM app_templates WHERE id=?", (tpl_id,))
    if not rows:
        raise HttpError(404, "应用模板不存在")
    r = rows[0]
    try:
        r["values"] = json.loads(r.get("values_json") or "{}")
    except Exception:
        r["values"] = {}
    return r


# ---------------- 应用实例（发布记录） ----------------
def list_instances(keyword="", limit=0, offset=0, paged=False):
    if not paged:
        return store.query("SELECT * FROM app_instances ORDER BY id DESC")
    return _paginate("SELECT * FROM app_instances", (), keyword,
                     ("name", "chart", "namespace", "status", "version"),
                     "ORDER BY id DESC", limit, offset)


def deploy_instance(data):
    name = str(data.get("name", "")).strip()
    chart = str(data.get("chart", "")).strip()
    if not name or not chart:
        raise HttpError(400, "应用名称和 chart 不能为空")
    ns = str(data.get("namespace") or "default").strip()
    values = data.get("values") or {}
    if isinstance(values, str):
        try:
            values = json.loads(values)
        except Exception:
            raise HttpError(400, "values 必须是合法 JSON")
    iid = store.execute(
        "INSERT INTO app_instances(name,repo_id,template_id,chart,version,namespace,status,values_json,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (name, data.get("repo_id"), data.get("template_id"), chart, str(data.get("version") or ""),
         ns, "deploying", json.dumps(values, ensure_ascii=False), _now(), _now()))
    # 轻量发布：把 values 作为 ConfigMap 下发到目标命名空间，便于接入后续流水线
    try:
        from k8s_ext import apply_object
        apply_object({
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": "app-%s-values" % _slug(name), "namespace": ns,
                         "labels": {"cloudops.io/app": _slug(name), "cloudops.io/store": "true"}},
            "data": {"values.json": json.dumps(values, ensure_ascii=False),
                     "chart": chart, "version": str(data.get("version") or "")},
        }, default_ns=ns)
        status = "deployed"
    except Exception:
        status = "failed"
    store.execute("UPDATE app_instances SET status=?, updated_at=? WHERE id=?", (status, _now(), iid))
    return {"id": iid, "status": status}


def delete_instance(iid):
    rows = store.query("SELECT * FROM app_instances WHERE id=?", (iid,))
    if rows:
        r = rows[0]
        try:
            from k8s_ext import delete_resource
            delete_resource("ConfigMap", r.get("namespace") or "default", "app-%s-values" % _slug(r.get("name", "")))
        except Exception:
            pass
    store.execute("DELETE FROM app_instances WHERE id=?", (iid,))
    return {"ok": True}


def stats():
    stores = store.query("SELECT COUNT(*) AS c FROM app_stores")[0]["c"]
    tpls = store.query("SELECT COUNT(*) AS c FROM app_templates")[0]["c"]
    inst = store.query("SELECT COUNT(*) AS c FROM app_instances")[0]["c"]
    running = store.query("SELECT COUNT(*) AS c FROM app_instances WHERE status=?", ("deployed",))[0]["c"]
    return {"stores": stores, "templates": tpls, "instances": inst, "running": running}
