# 《云原生私有云平台工程实践》目录规划

- 书名：云原生私有云平台工程实践——OpenStack、Kubernetes、Prometheus 与 CloudOps
- 目标篇幅：50 章，约 50 万中文字符
- 版式：黑白印刷，图文并茂（矢量插图 + 表格 + 代码/配置示例）

## 第一篇 基础与环境（第 1–5 章）
1. 项目背景与总体架构 —— `chapters/01-项目背景与总体架构.md`（插图 fig-01-01-overall-architecture.svg）
2. 实验环境、资源规划与部署拓扑 —— `chapters/02-实验环境、资源规划与部署拓扑.md`（插图 fig-02-01-deployment-topology.svg）
3. openEuler 与 Linux 系统工程基础 —— `chapters/03-openEuler与Linux系统工程基础.md`
4. 虚拟化原理与 QEMU/libvirt 实践 —— `chapters/04-虚拟化原理与QEMU-libvirt实践.md`
5. 自动化部署与脚本工程 —— `chapters/05-自动化部署与脚本工程.md`

## 第二篇 OpenStack 基础设施层（第 6–15 章）
6. OpenStack 架构与组件协作 —— `chapters/06-OpenStack架构与组件协作.md`（插图 fig-03-01-openstack-architecture.svg）
7. Keystone 身份认证与多租户模型 —— `chapters/07-Keystone身份认证与多租户模型.md`
8. Glance 镜像服务 —— `chapters/08-Glance镜像服务.md`
9. Nova 计算服务与实例生命周期 —— `chapters/09-Nova计算服务与实例生命周期.md`
10. Placement 资源调度与配额 —— `chapters/10-Placement资源调度与配额.md`
11. Neutron 网络服务与地址模型 —— `chapters/11-Neutron网络服务与地址模型.md`
12. Open vSwitch 与云网络数据面 —— `chapters/12-Open-vSwitch与云网络数据面.md`（插图 fig-04-01-ovs-network-path.svg）
13. Horizon 控制台与 Nginx/httpd 入口 —— `chapters/13-Horizon控制台与Web入口.md`
14. OpenStack 监控、日志与故障排查 —— `chapters/14-OpenStack监控日志与故障排查.md`
15. OpenStack 安全加固与运维治理 —— `chapters/15-OpenStack安全加固与运维治理.md`

## 第三篇 Kubernetes 容器平台（第 16–25 章）
16. 容器运行时与 Kubernetes 架构 —— `chapters/16-容器运行时与Kubernetes架构.md`（插图 fig-05-01-kubernetes-architecture.svg）
17. kubeadm 集群部署与控制面 —— `chapters/17-kubeadm集群部署与控制面.md`
18. Pod、Deployment 与工作负载控制器 —— `chapters/18-Pod与工作负载控制器.md`
19. Service、Ingress 与 CoreDNS 服务发现 —— `chapters/19-Service与CoreDNS服务发现.md`
20. Flannel 网络与集群通信 —— `chapters/20-Flannel网络与集群通信.md`
21. 存储、调度与资源管理 —— `chapters/21-存储调度与资源管理.md`
22. Kubernetes Event 机制与持久化历史 —— `chapters/22-KubernetesEvent机制与持久化历史.md`（插图 fig-09-01-event-persistence-flow.svg）
23. Dashboard、metrics-server 与集群可视化 —— `chapters/23-Dashboard与集群可视化.md`
24. 多集群纳管与可移植接入 —— `chapters/24-多集群纳管与可移植接入.md`
25. Kubernetes 安全与运维实践 —— `chapters/25-Kubernetes安全与运维实践.md`

## 第四篇 可观测性体系（第 26–31 章）
26. Prometheus 架构与指标模型 —— `chapters/26-Prometheus架构与指标模型.md`（插图 fig-06-01-prometheus-observability.svg）
27. Exporter 与 OpenStack/主机指标采集 —— `chapters/27-Exporter与指标采集.md`
28. PromQL、告警规则与阈值设计 —— `chapters/28-PromQL与告警规则.md`
29. Alertmanager 告警路由、静默与通知 —— `chapters/29-Alertmanager告警治理.md`
30. Grafana 仪表盘与可视化 —— `chapters/30-Grafana仪表盘与可视化.md`
31. 日志、采样与统一可观测性 —— `chapters/31-日志采样与统一可观测性.md`

## 第五篇 CloudOps 后端架构（第 32–40 章）
32. Python 标准库 HTTP 服务与路由 —— `chapters/32-Python标准库HTTP服务与路由.md`（插图 fig-07-01-cloudops-architecture.svg）
33. 认证、会话与 RBAC 权限体系 —— `chapters/33-认证会话与RBAC权限体系.md`
34. SQLite/MariaDB 双后端存储与迁移 —— `chapters/34-双后端存储与迁移.md`
35. OpenStack/Kubernetes 客户端封装 —— `chapters/35-OpenStack与Kubernetes客户端封装.md`
36. 多物理主机 Agent 与纳管 —— `chapters/36-多物理主机Agent与纳管.md`
37. 监控采样、告警历史与事件归档 —— `chapters/37-监控采样告警历史与事件归档.md`（插图 fig-08-01-monitor-layers.svg）
38. 服务订阅、自动发现与批量导入 —— `chapters/38-服务订阅自动发现与批量导入.md`（插图 fig-10-01-service-discovery-flow.svg）
39. 应用商店与部署包引擎 —— `chapters/39-应用商店与部署包引擎.md`
40. 流水线、升级回滚与 DevOps 构建 —— `chapters/40-流水线升级回滚与DevOps构建.md`（插图 fig-11-01-pipeline-engine.svg）

## 第六篇 CloudOps 前端与交互（第 41–45 章）
41. Vue 3 + Vite 前端工程 —— `chapters/41-Vue3与Vite前端工程.md`（插图 fig-12-01-frontend-architecture.svg）
42. 路由、布局与通用组件体系 —— `chapters/42-路由布局与通用组件体系.md`
43. 仪表盘与数据可视化交互 —— `chapters/43-仪表盘与数据可视化交互.md`
44. 主题、国际化与品牌定制 —— `chapters/44-主题国际化与品牌定制.md`
45. 页面功能与用户体验设计 —— `chapters/45-页面功能与用户体验设计.md`

## 第七篇 平台治理与运维（第 46–49 章）
46. 多租户、项目空间与资源配额 —— `chapters/46-多租户项目空间与资源配额.md`
47. 通知、日志中心与审计治理 —— `chapters/47-通知日志中心与审计治理.md`
48. 配置中心与可移植部署 —— `chapters/48-配置中心与可移植部署.md`
49. 性能容量、可靠性与安全治理 —— `chapters/49-性能容量可靠性与安全治理.md`

## 第八篇 综合实践与展望（第 50 章）
50. 综合实战、故障案例库与演进路线 —— `chapters/50-综合实战与演进路线.md`
