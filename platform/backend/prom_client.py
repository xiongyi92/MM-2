# -*- coding: utf-8 -*-
"""Prometheus / Alertmanager HTTP API 客户端"""
import time

import settings
from util import HttpError, http_json, qs, utc_to_local


def _prom(path, params=None):
    base = settings.get("prom_url") or ""
    return http_json(base.rstrip("/") + path + qs(params), timeout=15)


def query(expr, ts=None):
    d = _prom("/api/v1/query", {"query": expr, "time": ts})
    return d.get("data", {}).get("result", []) if d else []


def query_value(expr, default=0.0):
    try:
        r = query(expr)
        if r:
            return float(r[0]["value"][1])
    except Exception:
        pass
    return default


def query_range(expr, start, end, step="60s"):
    d = _prom("/api/v1/query_range", {"query": expr, "start": start, "end": end, "step": step})
    res = d.get("data", {}).get("result", []) if d else []
    out = []
    for r in res:
        vals = [[int(float(t) * 1000), round(float(v), 4)] for t, v in r.get("values", []) if v not in ("NaN", "+Inf", "-Inf")]
        out.append({"metric": r.get("metric", {}), "values": vals})
    return out


def targets():
    d = _prom("/api/v1/targets", {"state": "active"})
    out = []
    for t in (d or {}).get("data", {}).get("activeTargets", []):
        labels = t.get("labels", {})
        out.append({"job": labels.get("job", ""), "instance": labels.get("instance", ""),
                    "health": t.get("health", ""), "lastError": t.get("lastError", ""),
                    "scrapeUrl": t.get("scrapeUrl", ""),
                    "lastScrape": utc_to_local(t.get("lastScrape", ""))})
    out.sort(key=lambda x: (x["job"], x["instance"]))
    return out


def rules():
    d = _prom("/api/v1/rules")
    out = []
    for g in (d or {}).get("data", {}).get("groups", []):
        for r in g.get("rules", []):
            if r.get("type") != "alerting":
                continue
            out.append({"group": g.get("name", ""), "name": r.get("name", ""),
                        "state": r.get("state", ""), "health": r.get("health", ""),
                        "duration": r.get("duration", 0), "query": r.get("query", ""),
                        "severity": (r.get("labels") or {}).get("severity", ""),
                        "summary": (r.get("annotations") or {}).get("summary", ""),
                        "alerts": len(r.get("alerts", []))})
    return out


def _am(path, method="GET", body=None):
    base = settings.get("am_url") or ""
    return http_json(base.rstrip("/") + path, method=method, body=body, timeout=15)


def am_alerts():
    d = _am("/api/v2/alerts?active=true&silenced=true&inhibited=true&unprocessed=true") or []
    out = []
    for a in d:
        labels = a.get("labels", {})
        ann = a.get("annotations", {})
        st = a.get("status", {})
        out.append({
            "fingerprint": a.get("fingerprint", ""),
            "alertname": labels.get("alertname", ""),
            "severity": labels.get("severity", "info"),
            "instance": labels.get("instance", labels.get("job", "")),
            "job": labels.get("job", ""),
            "summary": ann.get("summary", ann.get("description", "")),
            "description": ann.get("description", ""),
            "state": st.get("state", "active"),
            "silenced": bool(st.get("silencedBy")),
            "inhibited": bool(st.get("inhibitedBy")),
            "startsAt": utc_to_local(a.get("startsAt", "")),
            "endsAt": utc_to_local(a.get("endsAt", "")),
            "labels": labels,
        })
    out.sort(key=lambda x: x["startsAt"], reverse=True)
    return out


def am_silences():
    d = _am("/api/v2/silences") or []
    out = []
    for s in d:
        st = s.get("status", {})
        matchers = []
        for m in s.get("matchers", []):
            is_regex = bool(m.get("isRegex"))
            is_equal = m.get("isEqual", True)
            op = "=~" if (is_regex and is_equal) else ("!~" if is_regex else ("=" if is_equal else "!="))
            matchers.append("%s%s%s" % (m.get("name", ""), op, m.get("value", "")))
        out.append({"id": s.get("id", ""), "state": st.get("state", ""),
                    "matchers": matchers, "startsAt": utc_to_local(s.get("startsAt", "")),
                    "endsAt": utc_to_local(s.get("endsAt", "")),
                    "createdBy": s.get("createdBy", ""), "comment": s.get("comment", "")})
    out.sort(key=lambda x: x["startsAt"], reverse=True)
    return out


def am_create_silence(matchers, duration_seconds, comment, created_by="cloudops"):
    """matchers: [{name, value, isRegex:False}]"""
    starts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ends = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + int(duration_seconds)))
    body = {
        "matchers": [{"name": m["name"], "value": m["value"], "isRegex": bool(m.get("isRegex", False)), "isEqual": True}
                     for m in matchers],
        "startsAt": starts, "endsAt": ends, "createdBy": created_by, "comment": comment or "CloudOps 平台静默",
    }
    return _am("/api/v2/silences", method="POST", body=body)


def am_delete_silence(sid):
    return _am("/api/v2/silence/" + sid, method="DELETE")
