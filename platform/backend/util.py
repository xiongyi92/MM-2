# -*- coding: utf-8 -*-
"""通用工具：HTTP JSON 请求、日志、时间"""
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

LOG_FILE = None


def now_ts():
    return int(time.time())


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ago_str(seconds):
    return (datetime.now() - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    line = "[%s] %s" % (now_str(), msg)
    try:
        print(line, flush=True)
    except Exception:
        pass


class HttpError(Exception):
    def __init__(self, status, body, url=""):
        self.status = status
        self.body = body
        self.url = url
        super().__init__("HTTP %s %s" % (status, str(body)[:300]))


_SSL_UNVERIFIED = ssl._create_unverified_context()


def http_json(url, method="GET", headers=None, body=None, timeout=15, verify=True, raw=False):
    """发送 JSON 请求，返回解析后的 JSON（或原始文本 raw=True）。失败抛出 HttpError。"""
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
            if "Content-Type" not in hdrs:
                hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    ctx = None if verify else _SSL_UNVERIFIED
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            text = resp.read().decode("utf-8", "replace")
            if raw:
                return text
            if not text.strip():
                return None
            try:
                return json.loads(text)
            except Exception:
                return text
    except urllib.error.HTTPError as e:
        try:
            err_body = e.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        raise HttpError(e.code, err_body, url)
    except urllib.error.URLError as e:
        raise HttpError(0, "连接失败: %s" % getattr(e, "reason", e), url)


def qs(params):
    if not params:
        return ""
    clean = {k: v for k, v in params.items() if v is not None}
    return "?" + urllib.parse.urlencode(clean) if clean else ""


def utc_to_local(s):
    """把 ISO8601 UTC 时间转成 'YYYY-MM-DD HH:MM:SS' 本地格式"""
    if not s:
        return ""
    try:
        t = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s


def to_float(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default
