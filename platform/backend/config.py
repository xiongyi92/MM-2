# -*- coding: utf-8 -*-
"""CloudOps 平台配置（通用默认值 + 环境变量覆盖 + 配置中心优先级最高）。

通用化说明：本文件不再写死任何具体环境的 IP / 口令。所有外部组件地址与凭据
默认留空，由部署时注入环境变量，或在平台「配置中心」中在线填写（数据库优先）。
移植到新环境只需：① 导入配置模板 ② 填写各组件地址/口令，无需改动代码。
"""
import os


def _env(key, default=""):
    return os.environ.get(key, default)


# ---- OpenStack（通用默认，地址/口令留空，由环境变量或配置中心提供）----
OS_AUTH_URL = _env("OS_AUTH_URL", "")
OS_USERNAME = _env("OS_USERNAME", "admin")
OS_PASSWORD = _env("OS_PASSWORD", "")
OS_USER_DOMAIN = _env("OS_USER_DOMAIN_NAME", "Default")
OS_PROJECT_DOMAIN = _env("OS_PROJECT_DOMAIN_NAME", "Default")
OS_PROJECT_NAME = _env("OS_PROJECT_NAME", "admin")

# ---- Prometheus / Alertmanager ----
PROM_URL = _env("PROM_URL", "")
AM_URL = _env("AM_URL", "")

# ---- RabbitMQ Management ----
RMQ_URL = _env("RMQ_URL", "")
RMQ_USER = _env("RMQ_USER", "guest")
RMQ_PASS = _env("RMQ_PASS", "")

# ---- 主机 Agent ----
AGENT_URL = _env("AGENT_URL", "")
AGENT_TOKEN = _env("AGENT_TOKEN", "")

# ---- 平台自身 ----
DATA_DIR = _env("DATA_DIR", "/data")
DB_PATH = _env("DB_PATH", os.path.join(DATA_DIR, "platform.db"))
PLATFORM_USER = _env("PLATFORM_USER", "admin")
PLATFORM_PASS = _env("PLATFORM_PASS", "admin123456")
SESSION_TTL = int(_env("SESSION_TTL", str(24 * 3600)))
SAMPLE_INTERVAL = int(_env("SAMPLE_INTERVAL", "30"))
SAMPLE_RETENTION_HOURS = int(_env("SAMPLE_RETENTION_HOURS", "48"))
K8S_EVENT_RETENTION_DAYS = int(_env("K8S_EVENT_RETENTION_DAYS", "7"))
LISTEN_PORT = int(_env("LISTEN_PORT", "8080"))
# 前端为 Vue 3 + Vite 工程，后端托管其构建产物 dist/ 目录
FRONTEND_DIR = _env("FRONTEND_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist"))

# ---- 扩展配置（可在平台「系统配置」中动态修改并持久化） ----
# Prometheus 规则文件目录（平台写入 cloudops-rules.yml，Prometheus 需在 rule_files 中加载）
PROM_RULE_DIR = _env("PROM_RULE_DIR", os.path.join(DATA_DIR, "prom-rules"))
# 可选：promtool 路径（存在时保存自定义告警规则会先校验）
PROMTOOL_BIN = _env("PROMTOOL_BIN", "")
# 平台数据存储后端：sqlite | mariadb（mariadb 使用平台数据所在 MariaDB 实例的 cloudops 库，需 pymysql）
DATA_BACKEND = _env("DATA_BACKEND", "sqlite")
# 平台数据使用 MariaDB 时的连接参数（与主机 Agent 同机；MariaDB 监听 192.168.43.5:3306）
PLATFORM_DB_HOST = _env("PLATFORM_DB_HOST", AGENT_URL.replace("http://", "").split("/")[0].split(":")[0])
PLATFORM_DB_PORT = int(_env("PLATFORM_DB_PORT", "3306"))
PLATFORM_DB_USER = _env("PLATFORM_DB_USER", "cloudops")
PLATFORM_DB_PASS = _env("PLATFORM_DB_PASS", "")
PLATFORM_DB_NAME = _env("PLATFORM_DB_NAME", "cloudops")
# 部署包存放目录（/data 下，hostPath 持久化）
BUNDLE_DIR = _env("BUNDLE_DIR", os.path.join(DATA_DIR, "bundles"))
