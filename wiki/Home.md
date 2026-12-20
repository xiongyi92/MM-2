# CloudOps 一体化实验平台 Wiki

本 Wiki 面向开发、部署与运维人员，说明 **OpenStack + Kubernetes + Prometheus + CloudOps 云管平台** 的整体架构、部署方式、功能模块与排障方法。

> 适用版本：CloudOps v3.x（2026-12-20）　|　主仓库：[xiongyi92/MM-2](https://github.com/xiongyi92/MM-2)

## 平台定位

在单台 openEuler 24.03 物理/虚拟机上构建三层私有云实验环境：

```text
接入层    浏览器 / kubectl / SSH
   │
控制面    CloudOps 云管平台（K8s cloudops 命名空间，NodePort 30888）
   │        ├─ I 层：OpenStack Antelope 2023.1
   │        ├─ P 层：Kubernetes v1.30 + Dashboard + metrics-server
   │        ├─ S 层：MariaDB / RabbitMQ / Memcached / OVS / 主机服务
   │        └─ 可观测：Prometheus / Grafana / Alertmanager + cloudops-agent
   │
计算层    3 × K8s 节点虚拟机 + 测试虚拟机（QEMU TCG）
```

## Wiki 导航

| 页面 | 内容 |
|---|---|
| [架构总览](01-架构总览.md) | 分层架构、组件清单、网络规划、访问链路 |
| [快速部署](02-快速部署.md) | 一键部署顺序、环境变量、前端构建、增量同步 |
| [基础设施层-OpenStack](03-基础设施层-OpenStack.md) | OpenStack 组件、网络设计、虚拟机与常用运维 |
| [容器平台-Kubernetes](04-容器平台-Kubernetes.md) | 集群信息、Dashboard、工作负载、事件持久化 |
| [监控告警体系](05-监控告警体系.md) | Prometheus 栈、平台自身/外部接入监控、告警与通知 |
| [CloudOps平台功能](06-CloudOps平台功能.md) | 工作台、I/P/S 管理、多租户、日志、RBAC、配置中心 |
| [应用商店与服务订阅](07-应用商店与服务订阅.md) | Helm 仓库、应用模板、服务目录、自动发现与批量导入 |
| [流水线与DevOps](08-流水线与DevOps.md) | 部署/升级流水线、步骤引擎、构建与回滚 |
| [后端架构与API](09-后端架构与API.md) | Python 标准库后端、数据表、双存储后端、API 分组 |
| [前端架构与路由](10-前端架构与路由.md) | Vue 3 工程结构、路由、通用组件、i18n 与主题 |
| [运维与排障](11-运维与排障.md) | 部署检查、日志、常见问题与恢复手册 |

## 当前核心能力

- **I 层管理**：OpenStack 虚拟机、镜像、网络/子网、浮动 IP、路由、配额、控制台与网络拓扑流量。
- **P 层管理**：K8s 节点/命名空间/工作负载/Service、扩缩容、滚动重启、镜像升级与回滚、多集群纳管、应用视角。
- **S 层管理**：MariaDB 监控/查询/变量/日志/备份、RabbitMQ/Memcached/OVS 流表与主机 systemd 服务。
- **平台与外部监控分离**：`/api/monitor/layers` 聚焦平台自身，`/api/monitor/external` 聚合外部主机与外部订阅服务实时探测。
- **K8s 事件持久化**：后台每 30 秒归档集群事件到 `k8s_event_history`，默认保留 7 天，避免事件 TTL 到期后页面为空。
- **多物理主机纳管**：支持多主机登记、Agent 配置、CSV/批量导入、运行监控与多主机指标趋势。
- **企业级能力**：工作空间/项目/成员/RBAC、统一日志中心、通知渠道与规则、配置中心、环境模板与配置导入导出。
- **应用交付**：应用商店（Helm 仓库/模板/实例）、服务订阅目录（数据库/缓存/MQ/Web/微服务全家桶）、部署/升级流水线与 DevOps 构建。

## 默认访问入口

| 组件 | 地址（示例环境） |
|---|---|
| CloudOps 云管平台 | `http://192.168.43.5:30888` |
| Kubernetes API | `https://192.168.43.5:16443` |
| Kubernetes Dashboard | `https://192.168.43.5:30443` |
| Prometheus / Alertmanager | `http://192.168.43.5:9090` / `http://192.168.43.5:9093` |
| Grafana | `http://192.168.43.5:3000` |
| OpenStack Horizon | `http://192.168.43.5/dashboard` |
| 测试应用 NodePort | `http://192.168.43.5:30080` |

登录凭据由部署清单 `platform/k8s/platform.yaml` 的环境变量注入，首次部署后请修改默认口令。
