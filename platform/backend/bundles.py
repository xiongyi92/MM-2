# -*- coding: utf-8 -*-
"""部署包管理：上传/列表/删除/解析渲染（仅标准库）

支持的部署包类型（按文件名后缀与内容自动识别）：
  - 裸 YAML 清单：.yaml / .yml（可多文档，--- 分隔），内容即 K8s 资源清单
  - Helm Chart 包：.tgz / .tar.gz，含 Chart.yaml 与 templates/*.yaml / *.tpl
  - 目录/清单压缩包：.zip / .tar / .tgz，含 *.yaml / *.yml 清单（及可选 values.yaml）
渲染规则：简单模板替换，支持 {{ .Values.key }}、{{ .Values.nested.key }}、{{ .Release.Name }}、
{{ .Release.Namespace }}、{{ .Chart.Name }}、{{ .Chart.Version }} 与 {{ default "x" .Values.key }}；
values 优先级：平台传入 overrides > 包内 values.yaml（Chart 包）或 values.yml > 内置默认值。
"""
import io
import json
import os
import re
import shutil
import tarfile
import time
import zipfile

import config
import yaml_lite
from util import now_str

MAX_BUNDLE_BYTES = 20 * 1024 * 1024
MAX_UNPACK_BYTES = 80 * 1024 * 1024
# workload 资源先于 Service 等资源应用
_KIND_ORDER = {"Namespace": 0, "ServiceAccount": 1, "ConfigMap": 2, "Secret": 3, "PersistentVolumeClaim": 4,
               "StorageClass": 4, "PersistentVolume": 4, "Role": 5, "RoleBinding": 5, "ClusterRole": 5,
               "ClusterRoleBinding": 5, "Service": 6, "Deployment": 10, "StatefulSet": 10, "DaemonSet": 10,
               "Job": 11, "CronJob": 11, "Ingress": 12, "HorizontalPodAutoscaler": 12, "NetworkPolicy": 12}


def bundle_dir():
    d = config.BUNDLE_DIR or os.path.join(config.DATA_DIR, "bundles")
    os.makedirs(d, exist_ok=True)
    return d


def _safe_name(name):
    name = os.path.basename(str(name or "").strip())
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    if not name or name in (".", "..") or len(name) > 120:
        raise ValueError("部署包名称不合法（仅支持字母、数字、点、下划线、中划线，最长 120）")
    return name


def _meta_path(name):
    return os.path.join(bundle_dir(), _safe_name(name) + ".meta.json")


def _is_chart_name(name):
    low = name.lower()
    return low.endswith(".tgz") or low.endswith(".tar.gz")


def _is_zip_name(name):
    return name.lower().endswith(".zip")


def _is_yaml_name(name):
    low = name.lower()
    return low.endswith((".yaml", ".yml"))


def _load_meta(name):
    p = _meta_path(name)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_meta(name, meta):
    p = _meta_path(name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    os.replace(tmp, p)


def _bundle_path(name):
    name = _safe_name(name)
    p = os.path.join(bundle_dir(), name)
    if not os.path.isfile(p):
        raise ValueError("部署包不存在：%s" % name)
    return p


def detect_type(name):
    if _is_chart_name(name):
        return "chart"
    if _is_zip_name(name):
        return "zip"
    if _is_yaml_name(name):
        return "yaml"
    return "other"


# ---------------- 模板渲染 ----------------
_VAR_RE = re.compile(r"\{\{-?\s*(.*?)\s*-?\}\}")


def _lookup(values, expr):
    expr = expr.strip()
    if not expr:
        return ""
    if expr.startswith("."):
        expr = expr[1:]
    cur = values
    for part in expr.split("."):
        part = part.strip()
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _to_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _render_expr(expr, ctx):
    """渲染单个 {{ ... }} 内的表达式"""
    m = re.match(r'^default\s+"([^"]*)"\s+(.+)$', expr)
    if m:
        v = _lookup(ctx, m.group(2))
        return m.group(1) if v is None or v == "" else _to_text(v)
    m = re.match(r"^default\s+'([^']*)'\s+(.+)$", expr)
    if m:
        v = _lookup(ctx, m.group(2))
        return m.group(1) if v is None or v == "" else _to_text(v)
    m = re.match(r'^"([^"]*)"\s*\|\s*default\s+"([^"]*)"$', expr)
    if m:
        v = _lookup(ctx, m.group(1))
        return m.group(2) if v is None or v == "" else _to_text(v)
    if re.match(r"^\.Values\.[A-Za-z0-9_.]+$", expr):
        v = _lookup(ctx, expr)
        return "" if v is None else _to_text(v)
    if re.match(r"^\.Release\.[A-Za-z]+$", expr):
        v = _lookup(ctx, expr)
        return "" if v is None else _to_text(v)
    if re.match(r"^\.Chart\.[A-Za-z]+$", expr):
        v = _lookup(ctx, expr)
        return "" if v is None else _to_text(v)
    return None


def render_text(text, ctx):
    """替换文本中的模板表达式；不支持的表达式原样保留"""
    def rep(m):
        expr = m.group(1).strip()
        v = _render_expr(expr, ctx)
        return m.group(0) if v is None else v
    out = _VAR_RE.sub(rep, text)
    # 渲染过程中 values 内含模板（例如 {{ .Values.image.repository }}:{{ .Values.image.tag }}）
    if "{{" in out:
        out = _VAR_RE.sub(rep, out)
    return out


def _render_obj(obj, ctx):
    """递归渲染对象中的字符串值"""
    if isinstance(obj, str):
        if "{{" in obj:
            # 整个字符串就是一个表达式且结果是 dict/list 时，保持结构
            m = re.match(r"^\{\{-?\s*(.*?)\s*-?\}\}$", obj.strip())
            if m:
                expr = m.group(1)
                if re.match(r"^\.Values\.[A-Za-z0-9_.]+$", expr):
                    v = _lookup(ctx, expr)
                    if isinstance(v, (dict, list)):
                        return _render_obj(v, ctx)
            return render_text(obj, ctx)
        return obj
    if isinstance(obj, dict):
        if "tpl" in obj and isinstance(obj["tpl"], str) and len(obj) == 1:
            return render_text(obj["tpl"], ctx)
        return {k: _render_obj(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_render_obj(v, ctx) for v in obj]
    return obj


# ---------------- 读取包内容 ----------------
def _read_text(raw):
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def _safe_rel(path):
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    if p.startswith("../") or "/../" in p:
        return None
    return p


def _read_members(name):
    """读取部署包为 {相对路径: bytes}"""
    p = _bundle_path(name)
    members = {}
    total = 0
    if _is_chart_name(name) or name.lower().endswith((".tar", ".tar.gz")):
        try:
            with tarfile.open(p, "r:*") as tf:
                for m in tf.getmembers():
                    if not m.isfile():
                        continue
                    rel = _safe_rel(m.name)
                    if not rel:
                        continue
                    f = tf.extractfile(m)
                    if f is None:
                        continue
                    data = f.read(MAX_UNPACK_BYTES - total)
                    total += len(data)
                    if total > MAX_UNPACK_BYTES:
                        raise ValueError("部署包解压后内容过大")
                    members[rel] = data
        except tarfile.TarError as e:
            raise ValueError("无法解析 tar/tgz 部署包: %s" % str(e)[:200])
    elif _is_zip_name(name):
        try:
            with zipfile.ZipFile(p) as zf:
                for zi in zf.infolist():
                    if zi.is_dir():
                        continue
                    rel = _safe_rel(zi.filename)
                    if not rel:
                        continue
                    data = zf.read(zi)
                    total += len(data)
                    if total > MAX_UNPACK_BYTES:
                        raise ValueError("部署包解压后内容过大")
                    members[rel] = data
        except zipfile.BadZipFile as e:
            raise ValueError("无法解析 zip 部署包: %s" % str(e)[:200])
    else:
        with open(p, "rb") as f:
            data = f.read()
        if len(data) > MAX_UNPACK_BYTES:
            raise ValueError("部署包内容过大")
        members[name] = data
    return members


def _find_chart_root(members):
    """chart 根目录在压缩包内的前缀（如 mychart/Chart.yaml -> 'mychart/'）"""
    for rel in members:
        if rel == "Chart.yaml" or rel.endswith("/Chart.yaml"):
            root = rel[:-len("Chart.yaml")]
            if root.count("/") <= 1:
                return root
    return ""


def _collect(chart_name, members, values=None, release_name="release", namespace="default"):
    """解析部署包为 (docs, ctx, summary)。docs 为渲染后的 K8s 资源对象列表"""
    values = dict(values or {})
    ctx = {"Values": dict(values), "Release": {"Name": release_name, "Namespace": namespace},
           "Chart": {"Name": chart_name, "Version": ""}}
    docs = []
    is_chart = bool(_find_chart_root(members))
    if is_chart:
        root = _find_chart_root(members)
        meta = yaml_lite.parse(_read_text(members.get(root + "Chart.yaml", b""))) or {}
        ctx["Chart"] = {"Name": meta.get("name", chart_name), "Version": str(meta.get("version", ""))}
        merged = dict(meta.get("baseValues") or {}) if isinstance(meta.get("baseValues"), dict) else {}
        for vn in ("values.yaml", "values.yml"):
            if root + vn in members:
                v = yaml_lite.parse(_read_text(members[root + vn]))
                if isinstance(v, dict):
                    _deep_merge(merged, v)
        _deep_merge(merged, values)
        ctx["Values"] = merged
        tpl_files = []
        for rel in sorted(members):
            if not rel.startswith(root + "templates/"):
                continue
            sub = rel[len(root + "templates/"):]
            if "/" in sub or sub.startswith("_"):
                continue  # 只处理 templates 根目录下的文件，_helpers.tpl 等辅助模板跳过
            if not rel.lower().endswith((".yaml", ".yml", ".tpl")):
                continue
            txt = render_text(_read_text(members[rel]), ctx)
            tpl_files.append((sub, txt))
            if rel.lower().endswith((".yaml", ".yml")):
                try:
                    for d in yaml_lite.parse_all(txt):
                        if isinstance(d, dict) and d.get("kind"):
                            docs.append(d)
                except yaml_lite.YamlError as e:
                    raise ValueError("模板 %s 渲染后无法解析: %s" % (sub, str(e)[:200]))
        summary = {"type": "chart", "chart": ctx["Chart"]["Name"], "version": ctx["Chart"]["Version"],
                   "templates": [t[0] for t in tpl_files], "kind_counts": _kind_counts(docs)}
        return docs, ctx, summary
    # 普通清单包
    vals_file = None
    for rel in sorted(members):
        if rel in ("values.yaml", "values.yml"):
            vals_file = rel
    if vals_file:
        v = yaml_lite.parse(_read_text(members[vals_file]))
        merged = dict(v) if isinstance(v, dict) else {}
        _deep_merge(merged, values)
        ctx["Values"] = merged
    files = []
    for rel in sorted(members):
        if rel == vals_file:
            continue
        if not rel.lower().endswith((".yaml", ".yml")):
            continue
        if "/" in rel and rel.split("/")[0] in (".github", "ci"):
            continue
        txt = _read_text(members[rel])
        if "{{" in txt:
            txt = render_text(txt, ctx)
        try:
            for d in yaml_lite.parse_all(txt):
                if isinstance(d, dict):
                    if not d.get("kind"):
                        raise ValueError("清单 %s 中存在缺少 kind 的文档" % rel)
                    docs.append(d)
        except yaml_lite.YamlError as e:
            raise ValueError("清单 %s 解析失败: %s" % (rel, str(e)[:200]))
        files.append(rel)
    summary = {"type": "manifests", "files": files, "kind_counts": _kind_counts(docs)}
    return docs, ctx, summary


def _kind_counts(docs):
    out = {}
    for d in docs:
        k = d.get("kind", "?")
        out[k] = out.get(k, 0) + 1
    return out


def _deep_merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def _sort_docs(docs):
    return sorted(enumerate(docs), key=lambda x: (_KIND_ORDER.get(x[1].get("kind", ""), 50), x[0]))


def _obj_label(d):
    md = d.get("metadata") or {}
    return "%s %s/%s" % (d.get("kind", "?"), md.get("namespace", "default") if d.get("kind") not in ("Namespace", "ClusterRole", "ClusterRoleBinding", "StorageClass", "PersistentVolume") else "-", md.get("name", "?"))


# ---------------- 对外 API ----------------
def save_bundle(name, raw):
    """保存上传的部署包（raw bytes）并解析元信息"""
    name = _safe_name(name)
    if not raw:
        raise ValueError("部署包内容为空")
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("部署包过大（最大 %d MB）" % (MAX_BUNDLE_BYTES // (1024 * 1024)))
    btype = detect_type(name)
    if btype == "other":
        # 允许上传但要求为 chart 包：自动改名为 .tgz
        if len(raw) > 2 and raw[:2] == b"\x1f\x8b":
            name = name + ".tgz"
            btype = "chart"
        else:
            raise ValueError("不支持的部署包类型（支持 .yaml/.yml/.zip/.tgz/.tar.gz）")
    p = os.path.join(bundle_dir(), name)
    tmp = p + ".uploading"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, p)
    meta = {"name": name, "type": btype, "size": len(raw), "uploaded_at": now_str(),
            "summary": {}, "error": "", "values": {}}
    try:
        docs, ctx, summary = _collect(name, _read_members(name))
        md = (docs[0].get("metadata") or {}) if docs else {}
        summary["app_name"] = md.get("name", "") if docs and docs[0].get("kind") in ("Deployment", "StatefulSet") else ""
        summary["resources"] = ["%s/%s" % (d.get("kind", "?"), (d.get("metadata") or {}).get("name", "?")) for d in docs][:80]
        meta["summary"] = summary
        meta["values"] = ctx["Values"] if isinstance(ctx.get("Values"), dict) else {}
        meta["app_type"] = "sts" if summary.get("kind_counts", {}).get("StatefulSet") else ("deploy" if summary.get("kind_counts", {}).get("Deployment") else "")
    except Exception as e:
        meta["error"] = str(e)[:300]
    _save_meta(name, meta)
    return meta


def list_bundles():
    d = bundle_dir()
    out = []
    for fn in sorted(os.listdir(d)):
        if fn.endswith((".meta.json", ".uploading", ".tmp")):
            continue
        p = os.path.join(d, fn)
        if not os.path.isfile(p):
            continue
        meta = _load_meta(fn)
        meta.update({"name": fn, "size": os.path.getsize(p), "type": meta.get("type") or detect_type(fn)})
        out.append(meta)
    out.sort(key=lambda x: x.get("uploaded_at", ""), reverse=True)
    return out


def get_bundle_meta(name):
    name = _safe_name(name)
    _bundle_path(name)
    meta = _load_meta(name)
    meta.update({"name": name, "type": meta.get("type") or detect_type(name)})
    return meta


def delete_bundle(name):
    name = _safe_name(name)
    p = os.path.join(bundle_dir(), name)
    if not os.path.isfile(p):
        raise ValueError("部署包不存在：%s" % name)
    os.remove(p)
    mp = _meta_path(name)
    if os.path.isfile(mp):
        os.remove(mp)
    return {"ok": True, "name": name}


def bundle_path(name):
    return _bundle_path(name)


def render_bundle(name, values=None, release_name="release", namespace="default"):
    """解析并渲染部署包，返回 (docs, meta)。docs 中 namespace 未指定的命名空间级资源默认填为 namespace"""
    name = _safe_name(name)
    _bundle_path(name)
    members = _read_members(name)
    docs, ctx, summary = _collect(name, members, values=values, release_name=release_name, namespace=namespace)
    for d in docs:
        md = d.get("metadata") or {}
        if not md.get("name"):
            raise ValueError("%s 缺少 metadata.name" % d.get("kind"))
        if d.get("kind") not in ("Namespace", "ClusterRole", "ClusterRoleBinding", "StorageClass", "PersistentVolume"):
            md.setdefault("namespace", namespace)
    docs = [d for _, d in _sort_docs(docs)]
    return docs, {"summary": summary, "values": ctx["Values"], "release": ctx["Release"], "chart": ctx["Chart"]}


def bundle_manifests(name, values=None, namespace="default"):
    """返回渲染后的清单文本（用于预览）"""
    name = _safe_name(name)
    docs, meta = render_bundle(name, values=values, namespace=namespace)
    text = "\n---\n".join(json.dumps(d, ensure_ascii=False, indent=2) for d in docs)
    meta["yaml"] = text
    meta["docs"] = docs
    return meta
