# -*- coding: utf-8 -*-
"""主机 Agent 客户端"""
import settings
from util import http_json


def _url(path):
    return (settings.get("agent_url") or "").rstrip("/") + path


def _headers():
    return {"X-Agent-Token": settings.get("agent_token") or ""}


def resolve_target(host=None):
    """解析主机 Agent 的 (base_url, token)。
    host 为空或未配置 agent_url 时回退到全局配置；仅有 address 时默认 http://address:9199。
    """
    if not isinstance(host, dict):
        return (settings.get("agent_url") or "").rstrip("/"), settings.get("agent_token") or ""
    url = str(host.get("agent_url") or "").strip()
    addr = str(host.get("address") or "").strip()
    if not url:
        if addr:
            url = "http://%s:9199" % addr
        else:
            url = settings.get("agent_url") or ""
    token = str(host.get("agent_token") or "").strip() or (settings.get("agent_token") or "")
    return url.rstrip("/"), token


def get(path, timeout=20):
    return http_json(_url(path), method="GET", headers=_headers(), timeout=timeout)


def post(path, body=None, timeout=60):
    return http_json(_url(path), method="POST", headers=_headers(), body=body or {}, timeout=timeout)


def get_for(host, path, timeout=20):
    base, token = resolve_target(host)
    return http_json(base + path, method="GET", headers={"X-Agent-Token": token}, timeout=timeout)


def post_for(host, path, body=None, timeout=60):
    base, token = resolve_target(host)
    return http_json(base + path, method="POST", headers={"X-Agent-Token": token}, body=body or {}, timeout=timeout)
