# 后端架构与 API

## 1. 技术栈与设计

- Python 3.12 标准库：`http.server.ThreadingHTTPServer`、`urllib.request`、`sqlite3`、`smtplib` 等，默认零第三方依赖（MariaDB 后端使用部署时准备的纯 Python `PyMySQL` wheel）。
- 统一响应：成功 `{ "code": 0, "data": ... }`；失败返回非 0 `code` 与 `msg`，HTTP 状态码由 `ApiError / HttpError` 处理。
- 认证：`POST /api/login` 返回随机会话 Token（存 `sessions` 表，24h 有效），后续请求使用 `Authorization: Bearer <token>`。
- 路由：`@route(method, pattern)` 装饰器注册正则路由，`server.py` 负责分发、权限校验与静态资源托管。

## 2. 后端模块

| 模块 | 职责 |
|---|---|
| `server.py` | HTTP 服务、REST API、路由与权限中间件、静态前端托管 |
| `config.py` | 环境变量配置与默认值 |
| `util.py` | JSON HTTP 客户端、时间、错误类型、日志 |
| `store.py` | SQLite/MariaDB 双后端持久化、表结构与迁移、审计、告警历史、K8s 事件历史 |
| `settings.py` | 系统配置读写与默认值 |
| `os_client.py` | OpenStack Keystone/Nova/Neutron/Glance 客户端 |
| `k8s_client.py` / `k8s_ext.py` | Kubernetes 客户端与扩展工作负载操作 |
| `clusters.py` | 多集群登记、连接测试与访问 |
| `prom_client.py` | Prometheus / Alertmanager 客户端 |
| `agent_client.py` / `agent.py` | 主机 Agent 客户端与独立 Agent 服务 |
| `sampler.py` | 30 秒后台采样线程（主机/MariaDB/RabbitMQ/Memcached/告警/K8s 事件） |
| `services.py` / `service_discovery.py` | 服务订阅目录、实例/绑定、连接测试、自动发现与批量导入 |
| `appstore.py` | Helm 仓库、模板与应用实例 |
| `applications.py` | 应用视角聚合 |
| `pipelines.py` / `bundles.py` | 流水线引擎与部署包解析渲染 |
| `devops.py` | SCM 仓库与 CI 构建 |
| `workspaces.py` | 工作空间/项目/成员/配额 |
| `iam.py` | 用户、角色、RBAC 与密码哈希 |
| `audit_center.py` | 审计日志查询、统计、导出 |
| `logcenter.py` | 统一日志中心 |
| `notify.py` | 通知渠道、规则、发送 |
| `config_center.py` | 配置中心 schema、模板、导入导出、连接测试 |
| `hosts.py` | 多物理主机纳管与外部主机监控 |
| `network_topology.py` | OpenStack 网络拓扑发现与 OVS 实时流量 |
| `yaml_lite.py` | 部署包/配置导入所需的轻量 YAML 解析 |

## 3. 数据存储

### 3.1 双后端

- **SQLite**（默认）：`/data/platform.db`，WAL 模式，hostPath 持久化。
- **MariaDB**：平台数据存入 MariaDB `cloudops` 库；通过 `/api/system/db-test` 测试、`/api/system/db-switch` 切换并迁移。
- `settings` 表始终保存在本地 SQLite，保证切换后端时配置不丢失。
- SQL 使用 `?` 占位符；`store.py` 内部转换为 MariaDB 方言（`INSERT OR REPLACE`、`LIMIT` 参数、反引号保留字等）。新增业务表需同时补充 SQLite `SCHEMA`、MariaDB `_MYSQL_TYPES` 与 `DATA_TABLES`。

### 3.2 业务表

| 领域 | 表 |
|---|---|
| 流水线与版本 | `pipelines`、`pipeline_runs`、`pipeline_steps`、`app_versions` |
| 审计与监控 | `audit_logs`、`metric_samples`、`alert_history`、`k8s_event_history` |
| 会话 | `sessions` |
| 服务订阅 | `service_instances`、`service_bindings` |
| 多租户与权限 | `workspaces`、`projects`、`project_members`、`users`、`roles`、`role_bindings` |
| 通知 | `notification_channels`、`notification_rules`、`notification_history` |
| 应用商店 | `app_stores`、`app_templates`、`app_instances` |
| 基础设施 | `k8s_clusters`、`hosts`、`scm_repos`、`builds` |
| 平台配置 | `settings`（本地 SQLite） |

## 4. API 分组速览

| 分组 | 前缀 | 说明 |
|---|---|---|
| 系统/认证 | `/api/health`、`/api/login`、`/api/logout`、`/api/me`、`/api/overview` | 健康检查、登录、总览 |
| I 层 | `/api/iaas/*` | 虚拟机、镜像、规格、网络、浮动 IP、路由、配额、拓扑、控制台 |
| P 层 | `/api/k8s/*` | 节点、命名空间、Pod、Deployment、StatefulSet、Service、事件、版本、扩缩容/重启/升级/回滚/删除 |
| S 层 | `/api/saas/*` | 数据库、中间件、RabbitMQ 队列、Memcached、OVS 流表、趋势 |
| 监控告警 | `/api/monitor/*`、`/api/alerts/*` | 趋势、目标、规则、分层监控、外部监控、告警与静默 |
| 物理主机 | `/api/hosts/*` | 主机列表、元数据、概览、增删改、批量导入、测试 |
| 多集群 | `/api/clusters/*` | 集群登记、统计、连接测试、节点/命名空间 |
| 配置中心 | `/api/config/*`、`/api/settings/*` | 品牌、schema、配置值、模板、导入导出、连接测试 |
| 存储切换 | `/api/system/db-*` | 状态、测试、切换后端 |
| 应用商店 | `/api/appstore/*` | 仓库、chart、模板、实例、统计 |
| 应用视角 | `/api/applications/*` | 应用列表、统计、详情 |
| 服务订阅 | `/api/services/*` | 目录、实例、绑定、测试、发现、批量导入 |
| 流水线 | `/api/pipelines/*`、`/api/bundles/*` | CRUD、执行、运行记录、部署包管理 |
| DevOps | `/api/devops/*` | SCM 仓库、构建任务、日志 |
| 用户/角色 | `/api/users`、`/api/roles` | 用户与角色管理、权限绑定 |
| 多租户 | `/api/workspaces/*`、`/api/projects/*` | 工作空间、项目、成员、配额下发 |
| 日志与通知 | `/api/logs/*`、`/api/notifications/*` | 统一日志检索、渠道、规则、历史 |
| 审计 | `/api/audit/*` | 日志、统计、筛选面、CSV 导出 |

完整路由定义见 `platform/backend/server.py` 中的 `@route(...)` 声明；测试可参考 `scripts/test_platform_api.py`。

## 5. 审计与安全约定

- 写操作统一记录审计日志（用户、动作、对象、时间、结果），可在审计页检索与导出。
- 敏感字段（密码、Token、密钥）返回前端时脱敏为 `***` / `******`，编辑时留空或占位值表示保留原值。
- 路由权限由 `iam.ROUTE_PERMS` 匹配写操作前缀，观察者角色无法执行修改类接口。
- 前端 `v-html` 渲染均通过 `esc()` 显式转义，避免 XSS。
