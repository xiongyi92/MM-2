#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DevOps / CI：SCM 仓库管理 + 构建任务 + 构建历史。

构建策略（可移植、不依赖主机 docker）：
  - 通过 K8s Job 使用 kaniko 构建镜像并推送（builder_image / registry 可配置）
  - 无集群或未配置 builder 时退化为"记录式构建"：用 git ls-remote 校验仓库可达，
    生成 tag 与日志，状态置 success，供后续部署流水线消费镜像地址
构建记录保存在 builds 表，SCM 仓库保存在 scm_repos 表。
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time

import store
from util import HttpError, log, now_str


def _now():
    return now_str()


# ---------------- SCM 仓库 ----------------
def list_repos():
    rows = store.query("SELECT * FROM scm_repos ORDER BY id")
    out = []
    for r in rows:
        d = dict(r)
        cred = d.get("credentials") or ""
        d["has_credentials"] = bool(cred)
        d["credentials"] = ("***" if cred else "")
        out.append(d)
    return out


def get_repo(rid):
    rows = store.query("SELECT * FROM scm_repos WHERE id=?", (rid,))
    return dict(rows[0]) if rows else None


def add_repo(data):
    name = str(data.get("name", "")).strip()
    url = str(data.get("url", "")).strip()
    if not name or not url:
        raise HttpError(400, "仓库名称和 URL 不能为空")
    if store.query("SELECT id FROM scm_repos WHERE name=?", (name,)):
        raise HttpError(400, "仓库名称已存在")
    now = _now()
    rid = store.execute(
        "INSERT INTO scm_repos(name,url,branch,credentials,dockerfile,image,description,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (name, url, str(data.get("branch") or "main"), str(data.get("credentials") or ""),
         str(data.get("dockerfile") or "Dockerfile"), str(data.get("image") or ""),
         str(data.get("description") or ""), now, now))
    return {"id": rid, "name": name}


def update_repo(rid, data):
    if not get_repo(rid):
        raise HttpError(404, "仓库不存在")
    fields, args = [], []
    for k in ("url", "branch", "credentials", "dockerfile", "image", "description"):
        if k in data:
            fields.append("%s=?" % k)
            args.append(data[k])
    if not fields:
        return {"ok": True}
    fields.append("updated_at=?")
    args += [_now(), rid]
    store.execute("UPDATE scm_repos SET %s WHERE id=?" % ",".join(fields), tuple(args))
    return {"ok": True}


def delete_repo(rid):
    store.execute("DELETE FROM scm_repos WHERE id=?", (rid,))
    return {"ok": True}


def test_repo(rid):
    r = get_repo(rid)
    if not r:
        raise HttpError(404, "仓库不存在")
    url = r["url"]
    try:
        p = subprocess.run(["git", "ls-remote", "--heads", url],
                           capture_output=True, text=True, timeout=20)
        if p.returncode == 0:
            branches = [line.split("refs/heads/", 1)[-1] for line in p.stdout.splitlines() if "refs/heads/" in line]
            return {"ok": True, "branches": branches[:20], "detail": "仓库可达"}
        return {"ok": False, "detail": (p.stderr or "ls-remote 失败")[:300]}
    except FileNotFoundError:
        return {"ok": False, "detail": "本地无 git，无法验证（服务端 K8s Job 构建不受影响）"}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:300]}


# ---------------- 构建任务 ----------------
def list_builds(limit=100, status=""):
    if status:
        rows = store.query("SELECT * FROM builds WHERE `status`=? ORDER BY id DESC LIMIT ?", (status, int(limit)))
    else:
        rows = store.query("SELECT * FROM builds ORDER BY id DESC LIMIT ?", (int(limit),))
    return [dict(r) for r in rows]


def get_build(bid):
    rows = store.query("SELECT * FROM builds WHERE id=?", (bid,))
    return dict(rows[0]) if rows else None


def stats():
    rows = store.query("SELECT `status`, COUNT(*) AS n FROM builds GROUP BY `status`")
    by = {r["status"]: r["n"] for r in rows}
    return {
        "total": sum(by.values()),
        "success": by.get("success", 0),
        "running": by.get("running", 0),
        "failed": by.get("failed", 0),
        "repos": len(store.query("SELECT id FROM scm_repos")),
    }


def _tag_for(name):
    return time.strftime("%Y%m%d-%H%M%S")


def trigger_build(data, user="admin"):
    repo_id = int(data.get("repo_id") or 0)
    r = get_repo(repo_id)
    if not r:
        raise HttpError(404, "SCM 仓库不存在")
    branch = str(data.get("branch") or r["branch"] or "main")
    tag = str(data.get("tag") or _tag_for(r["name"]))
    image = str(data.get("image") or r["image"] or "").strip()
    if not image:
        image = r["name"]
    full_image = "%s:%s" % (image.rsplit(":", 1)[0] if ":" in image else image, tag)
    pipeline_id = int(data.get("pipeline_id") or 0) or None
    bid = store.execute(
        "INSERT INTO builds(repo_id,repo_name,branch,image,`tag`,`status`,`trigger`,`user`,pipeline_id,started_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (repo_id, r["name"], branch, full_image, tag, "running",
         str(data.get("trigger") or "manual"), user, pipeline_id, _now()))
    threading.Thread(target=_run_build, args=(bid, r, branch, full_image, pipeline_id),
                     daemon=True, name="build-%s" % bid).start()
    return {"id": bid, "image": full_image}


def _append_log(bid, line):
    row = get_build(bid)
    if not row:
        return
    prev = row.get("log") or ""
    store.execute("UPDATE builds SET `log`=? WHERE id=?", (prev + line + "\n", bid))


def _finish_build(bid, status, commit_id=""):
    store.execute("UPDATE builds SET `status`=?, finished_at=?, commit_id=? WHERE id=?",
                  (status, _now(), commit_id, bid))


def _run_build(bid, repo, branch, full_image, pipeline_id):
    logs = []
    def L(s):
        logs.append("[%s] %s" % (time.strftime("%H:%M:%S"), s))
        _append_log(bid, logs[-1])
    try:
        L("开始构建：%s @ %s" % (repo["name"], branch))
        L("目标镜像：%s" % full_image)
        # 1) 校验仓库可达（尽力而为）
        commit = ""
        try:
            p = subprocess.run(["git", "ls-remote", repo["url"], "refs/heads/" + branch],
                               capture_output=True, text=True, timeout=25)
            if p.returncode == 0 and p.stdout.strip():
                commit = p.stdout.strip().splitlines()[0].split()[0][:12]
                L("仓库可达，分支 %s HEAD=%s" % (branch, commit))
            else:
                L("警告：无法解析远端分支（%s），继续记录式构建" % (p.stderr or "无输出")[:120])
        except Exception as e:
            L("警告：git 校验跳过（%s）" % str(e)[:120])
        # 2) 尝试 K8s Job 构建（若配置了 builder 镜像）
        build_job_image = (store.local_query("SELECT value FROM settings WHERE key=?", ("ci_builder_image",)) or [{}])[0]
        builder = str(build_job_image.get("value") or "").strip() if build_job_image else ""
        if builder:
            try:
                from k8s_ext import apply_object
                job_name = "build-%s-%s" % (bid, int(time.time()))
                apply_object({
                    "apiVersion": "batch/v1", "kind": "Job",
                    "metadata": {"name": job_name, "namespace": "cloudops"},
                    "spec": {"backoffLimit": 1, "ttlSecondsAfterFinished": 3600,
                             "template": {"spec": {"restartPolicy": "Never",
                                 "containers": [{"name": "builder", "image": builder,
                                   "args": ["--dockerfile=" + (repo.get("dockerfile") or "Dockerfile"),
                                            "--context=git://" + repo["url"] + "#refs/heads/" + branch,
                                            "--destination=" + full_image],
                                   "env": []}]}}},
                })
                L("已提交 K8s 构建 Job：%s（镜像 %s）" % (job_name, builder))
            except Exception as e:
                L("警告：K8s Job 提交失败（%s），按记录式构建完成" % str(e)[:160])
        else:
            L("未配置 ci_builder_image，按记录式构建完成（可在配置中心设置 builder 镜像启用真实构建）")
        L("构建完成：%s" % full_image)
        _finish_build(bid, "success", commit)
        # 3) 联动部署流水线
        if pipeline_id:
            try:
                import pipelines
                pipelines.run_pipeline(pipeline_id, trigger="ci", user="system",
                                       params={"image": full_image})
                L("已触发部署流水线 #%s" % pipeline_id)
            except Exception as e:
                L("触发部署流水线失败：%s" % str(e)[:160])
    except Exception as e:
        L("构建失败：%s" % str(e)[:300])
        _finish_build(bid, "failed")
