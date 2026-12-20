# CloudOps 平台功能

CloudOps 采用左侧分组导航，按 I/P/S 三层 + 服务目录 + 监控告警 + 流水线 + 系统组织。入口地址 `http://<平台主机>:30888`，前端为 Vue 3 hash 路由 SPA。

## 1. 功能地图

| 分组 | 页面 | 路由 | 主要能力 |
|---|---|---|---|
| 总览 | 工作台 | `/workbench` | 全局 KPI、快捷入口与收藏、待办告警、最近操作/流水线 |
| 总览 | 资源总览 | `/overview` | I/P/S 三层资源全局视图与主机仪表盘 |
| I 层 | 虚拟机 | `/iaas/servers` | OpenStack 实例管理、创建、启停、控制台 |
| I 层 | 物理主机 | `/iaas/hosts` | 多主机纳管、Agent 配置、批量导入、运行监控 |
| I 层 | 网络与镜像 | `/iaas/resources` | 镜像/网络/子网/浮动 IP/路由/配额 |
| I 层 | 网络拓扑 | `/iaas/topology` | OpenStack 拓扑自动发现 + OVS 实时流量 |
| P 层 | 集群节点 | `/paas/nodes` | 节点资源、角色、版本、命名空间 |
| P 层 | 工作负载 | `/paas/workloads` | Deployment/StatefulSet/Pod/Service 管理 |
| P 层 | 集群事件 | `/paas/events` | K8s Events 持久化历史、筛选、搜索、刷新 |
| P 层 | 应用管理 | `/applications` | 应用视角聚合工作负载、版本与流水线 |
| P 层 | 多集群纳管 | `/clusters` | 多 K8s 集群登记、连接测试、节点/命名空间视图 |
| S 层 | 数据库管理 | `/saas/database` | MariaDB 状态/查询/变量/日志/备份/趋势 |
| S 层 | 中间件管理 | `/saas/middleware` | RabbitMQ/Memcached/OVS 流表/systemd 服务 |
| 服务目录 | 项目空间 | `/workspaces` | 工作空间 → 项目 → 成员角色 → 配额 |
| 服务目录 | 应用商店 | `/appstore` | Helm 仓库/模板/实例 + 服务订阅与中间件 |
| 监控告警 | 性能监控 | `/monitor` | 监控总览、平台自身服务、外部接入服务 |
| 监控告警 | 告警管理 | `/alerts` | 活跃告警、静默、规则、告警历史 |
| 监控告警 | 日志中心 | `/logs` | 容器/审计/数据库/告警日志统一检索 |
| 监控告警 | 通知管理 | `/notifications` | 渠道、规则、发送历史 |
| 流水线 | DevOps 流水线 | `/devops` | SCM 仓库、CI 构建、构建日志、联动部署 |
| 流水线 | 部署流水线 | `/pipelines` | 通用部署流水线与管理 |
| 流水线 | 升级流水线 | `/upgrades` | 应用镜像升级、版本历史与回滚 |
| 系统 | 配置中心 | `/config-center` | 平台设置、环境模板、配置字典、导入导出 |
| 系统 | 系统配置 | `/settings` | 组件连接、监控指标、告警规则、数据存储 |
| 系统 | 审计日志 | `/audit` | 写操作审计、统计、导出 CSV |
| 系统 | 用户与角色 | `/access` | 用户管理、角色定义、RBAC 绑定 |

## 2. 核心模块说明

### 2.1 工作台与资源总览

- 工作台提供登录落地页：KPI 卡片、快捷入口（可收藏，localStorage 持久化）、活跃告警待办、最近审计与流水线动态。
- 资源总览集中展示 I/P/S 三层资源数量与状态、K8s 节点、主机 CPU/内存/磁盘仪表盘。

### 2.2 物理主机多主机纳管

- `hosts` 表保存主机名称、地址、Agent URL/Token、角色（OpenStack 控制/计算、K8s 节点、数据库、中间件、存储、网络等）、环境（生产/预发/测试/开发/实验）。
- 支持单台新增、编辑、启用/停用、连接测试、CSV/表格批量导入；Agent 地址/Token 留空时回退全局默认配置。
- 平台默认主机自动标记 `is_platform`，归入平台自身监控，不重复计入外部接入主机。

### 2.3 网络拓扑与流量

- 后端 `network_topology.py` 读取 Neutron 网络/子网/路由/端口、Nova 实例与浮动 IP 自动组装拓扑。
- 通过 Agent `/network/ifstats` 采集 OVS Interface 字节计数，按 Neutron 端口 `external_ids.iface-id` 映射链路，计算两次采样间 bps 速率并缓存短时历史。

### 2.4 多租户项目空间

- 模型：`workspaces → projects → project_members`。
- 项目可绑定 K8s Namespace 与服务订阅；成员角色 owner/admin/editor/viewer；配额 JSON（CPU/内存/Pod/Service）可一键下发为 K8s `ResourceQuota`。

### 2.5 统一日志中心

聚合四类日志：容器日志（K8s Pod logs）、平台审计日志、MariaDB 日志、告警历史。统一输出 `{time, source, level, message, meta}`，支持来源/关键字/级别/时间范围筛选与导出。

### 2.6 通知管理

- 渠道：Webhook（企业微信/钉钉/飞书/任意 HTTP）与 SMTP 邮件，敏感字段脱敏返回。
- 规则：绑定事件类型与级别，可关联多个渠道；发送历史可查。

### 2.7 用户与角色（RBAC）

- 密码采用 PBKDF2-HMAC-SHA256 加盐哈希存储。
- 内置 4 角色：平台管理员（`*`）、项目管理员、编辑者、只读观察者；支持自定义角色与权限点（`resource:action`）。
- 写操作由路由权限表强制校验；会话 Token 存 `sessions` 表，默认 24h 过期。

### 2.8 配置中心与可移植

- 配置优先级：数据库 `settings` 表 > 环境变量 > 通用默认值。
- 分组：品牌外观、OpenStack、Kubernetes、监控、中间件、主机 Agent、数据存储。
- 能力：环境模板一键套用、连接测试、配置导入导出（YAML/JSON，密钥默认脱敏）、品牌/主题自定义。
- 数据后端切换：支持 SQLite 与 MariaDB 在线切换并迁移数据（`/api/system/db-test`、`/api/system/db-switch`）。

### 2.9 用户体验

- 深色/浅色主题切换并持久化；平台名称/Logo/页脚可由配置中心覆盖。
- 中英文国际化：前端通过词典（精确匹配 + 短语/字符组合）动态翻译 DOM，切换即时生效。
- 全局告警轮询与提示音、Toast 通知、自动刷新按钮与页面级轮询。
