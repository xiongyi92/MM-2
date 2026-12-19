# -*- coding: utf-8 -*-
"""主机 Agent 客户端"""
import settings
from util import http_json


def _url(path):
    return (settings.get("agent_url") or "").rstrip("/") + path


def _headers():
    return {"X-Agent-Token": settings.get("agent_token") or ""}


def get(path, timeout=20):
    return http_json(_url(path), method="GET", headers=_headers(), timeout=timeout)


def post(path, body=None, timeout=60):
    return http_json(_url(path), method="POST", headers=_headers(), body=body or {}, timeout=timeout)
