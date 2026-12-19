# -*- coding: utf-8 -*-
"""CloudOps 平台配置（全部可通过环境变量覆盖）"""
import os


def _env(key, default=""):
    return os.environ.get(key, default)


# ---- OpenStack ----
OS_AUTH_URL = _env("OS_AUTH_URL", "http://192.168.43.5:5000/v3")
OS_USERNAME = _env("OS_USERNAME", "admin")
OS_PASSWORD = _env("OS_PASSWORD", "Xiong123456")
OS_USER_DOMAIN = _env("OS_USER_DOMAIN_NAME", "Default")
OS_PROJECT_DOMAIN = _env("OS_PROJECT_DOMAIN_NAME", "Default")
OS_PROJECT_NAME = _env("OS_PROJECT_NAME", "admin")

# ---- Prometheus / Alertmanager ----
PROM_URL = _env("PROM_URL", "http://192.168.43.5:9090")
AM_URL = _env("AM_URL", "http://192.168.43.5:9093")

# ---- RabbitMQ Management ----
RMQ_URL = _env("RMQ_URL", "http://192.168.43.5:15672")
RMQ_USER = _env("RMQ_USER", "guest")
RMQ_PASS = _env("RMQ_PASS", "guest")

# ---- 主机 Agent ----
AGENT_URL = _env("AGENT_URL", "http://192.168.43.5:9199")
AGENT_TOKEN = _env("AGENT_TOKEN", "cloudops-agent-2026")

# ---- 平台自身 ----
DATA_DIR = _env("DATA_DIR", "/data")
DB_PATH = _env("DB_PATH", os.path.join(DATA_DIR, "platform.db"))
PLATFORM_USER = _env("PLATFORM_USER", "admin")
PLATFORM_PASS = _env("PLATFORM_PASS", "Xiong123456")
SESSION_TTL = int(_env("SESSION_TTL", str(24 * 3600)))
SAMPLE_INTERVAL = int(_env("SAMPLE_INTERVAL", "30"))
SAMPLE_RETENTION_HOURS = int(_env("SAMPLE_RETENTION_HOURS", "48"))
LISTEN_PORT = int(_env("LISTEN_PORT", "8080"))
# 前端为 Vue 3 + Vite 工程，后端托管其构建产物 dist/ 目录
FRONTEND_DIR = _env("FRONTEND_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist"))
