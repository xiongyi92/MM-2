#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审计中心：多维查询、统计聚合与 CSV 导出。

基于 store.audit_logs 表，提供 KubeSphere 风格的审计能力：
  - query(): 按用户 / 动作 / 对象 / 关键字 / 时间范围过滤，分页返回
  - stats(): 操作总数、活跃用户数、按动作 TopN、按用户 TopN、按天趋势
  - export_csv(): 按当前过滤条件导出 CSV
"""
from __future__ import annotations

import csv
import io
from collections import Counter

import store
from util import now_str as _now_str


def _build_where(user="", action="", target="", keyword="", since="", until=""):
    """构造过滤 SQL 与参数（SQLite / MariaDB 通用）。"""
    clauses = []
    args = []
    if user:
        clauses.append("`user` = ?")
        args.append(user)
    if action:
        clauses.append("`action` LIKE ?")
        args.append("%" + action + "%")
    if target:
        clauses.append("`target` LIKE ?")
        args.append("%" + target + "%")
    if keyword:
        clauses.append("(`action` LIKE ? OR `target` LIKE ? OR `detail` LIKE ? OR `user` LIKE ?)")
        kw = "%" + keyword + "%"
        args.extend([kw, kw, kw, kw])
    if since:
        clauses.append("ts >= ?")
        args.append(since)
    if until:
        clauses.append("ts <= ?")
        args.append(until + " 23:59:59" if len(until) == 10 else until)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, args


def query(user="", action="", target="", keyword="", since="", until="",
          limit=200, offset=0, order="desc"):
    where, args = _build_where(user, action, target, keyword, since, until)
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    # 通过 store.query 走方言适配；LIMIT/OFFSET 用 _inline_limit 处理
    sql = ("SELECT id,ts,`user`,`action`,`target`,`detail` FROM audit_logs%s "
           "ORDER BY id %s LIMIT %d OFFSET %d") % (where, direction, int(limit), int(offset))
    rows = store.query(sql, tuple(args))
    return {"rows": [dict(r) for r in rows], "limit": int(limit), "offset": int(offset)}


def users():
    rows = store.query("SELECT DISTINCT `user` FROM audit_logs WHERE `user` IS NOT NULL AND `user` != '' ORDER BY `user`")
    return [r["user"] for r in rows]


def actions():
    rows = store.query("SELECT DISTINCT `action` FROM audit_logs WHERE `action` IS NOT NULL AND `action` != '' ORDER BY `action`")
    return [r["action"] for r in rows]


def stats(user="", action="", target="", keyword="", since="", until=""):
    where, args = _build_where(user, action, target, keyword, since, until)
    total = store.query("SELECT COUNT(*) AS n FROM audit_logs" + where, tuple(args))
    total_n = total[0]["n"] if total else 0
    all_rows = store.query("SELECT ts,`user`,`action` FROM audit_logs" + where, tuple(args))
    by_action = Counter((r["action"] or "-") for r in all_rows)
    by_user = Counter((r["user"] or "-") for r in all_rows)
    by_day = Counter((r["ts"] or "")[:10] for r in all_rows if r["ts"])
    return {
        "total": total_n,
        "users": len(by_user),
        "actions": len(by_action),
        "top_actions": [{"name": k, "count": v} for k, v in by_action.most_common(10)],
        "top_users": [{"name": k, "count": v} for k, v in by_user.most_common(10)],
        "by_day": [{"day": k, "count": v} for k, v in sorted(by_day.items())],
    }


def export_csv(user="", action="", target="", keyword="", since="", until="", max_rows=5000):
    where, args = _build_where(user, action, target, keyword, since, until)
    sql = "SELECT ts,`user`,`action`,`target`,`detail` FROM audit_logs%s ORDER BY id DESC LIMIT %d" % (where, int(max_rows))
    rows = store.query(sql, tuple(args))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["时间", "用户", "操作", "对象", "详情"])
    for r in rows:
        writer.writerow([r["ts"] or "", r["user"] or "", r["action"] or "",
                         r["target"] or "", r["detail"] or ""])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM 便于 Excel 打开
    filename = "cloudops-audit-%s.csv" % _now_str().replace(" ", "_").replace(":", "-")
    return {"__bytes__": ("text/csv; charset=utf-8", data, filename)}
