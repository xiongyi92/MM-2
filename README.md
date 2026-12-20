# MM-2：OpenStack + Kubernetes + Prometheus 一体化实验平台

在单台 openEuler 24.03 LTS-SP2 主机（VMware 虚拟机）上构建的私有云实验平台：**I 层（基础设施层）使用 OpenStack**，**P 层（平台层）使用 Kubernetes**，并配套 **Prometheus / Grafana / Alertmanager** 可观测性栈与全流程一键部署脚本。

![部署架构](docs/OpenStack-K8s部署架构.png)

## 架构概览

| 层次 | 技术组件 | 版本 |
|---|---|---|
| 基础设施 / IaaS | OpenStack Antelope：Keystone、Nova、Neutron、Glance、Placement、Horizon | 2023.1 |
| 平台依赖 | MariaDB 10.5.24、RabbitMQ 3.9.23、Memcached 1.6.22、Open vSwitch 3.2.1、httpd 2.4.58 | — |
| 虚拟化 | libvirt 9.10 + QEMU（TCG 纯软件模拟，无 KVM） | — |
| 容器平台 / PaaS | Kubernetes（kubeadm）、containerd、Flannel、CoreDNS | K8s v1.30.14 / containerd 2.2.1 / Flannel v0.25.5 |
| 集群控制台 | Kubernetes Dashboard（NodePort 30443，Token 登录）、metrics-server | v2.7.0 / v0.7.1 |
| 可观测性 | Prometheus、Grafana、Alertmanager、openstack-exporter、node_exporter、blackbox_exporter | 2.53.3 / 9.2.10 / 0.26.0 / v1.7.0 / 1.7.0 / 0.24.0 |
| 云管平台 | CloudOps（Python 3.12 标准库后端 + Vue 3 / Vite 前端，部署在 K8s `cloudops` 命名空间） | — |

- **虚拟机（mm-2 项目）**：`k8s-master`（192.168.100.101）、`k8s-worker1`（192.168.100.102）、`k8s-worker2`（192.168.100.103），规格 2 vCPU / 2 GB / 20 GB，Ubuntu 24.04.5 LTS。
- **网络**：provider 扁平网 192.168.100.0/24（OVS br-ex）、租户 VXLAN 10.0.0.0/24、Pod CIDR 10.244.0.0/16、Service CIDR 10.96.0.0/12；主机 `192.168.43.5` 通过 `fip-nat.sh` 做端口映射（2223-2225 SSH、16443→6443、30080→NodePort）。
- **示例应用**：`web` Deployment（nginx:alpine ×2）+ NodePort 30080。
- **Kubernetes Dashboard**：https://192.168.43.5:30443/ （Token 登录，`admin-user` 绑定 `cluster-admin`；`metrics-server` 提供 CPU/内存指标）。Token 通过 `kubectl -n kubernetes-dashboard create token admin-user --duration=8760h` 获取，不随仓库分发。
- **监控**：14 个抓取目标全部 UP、3 个规则组共 10 条告警规则、2 套 Grafana 仪表盘（自建 `openstack-aio` 29 面板 + Node Exporter Full）。
- **云管平台 CloudOps**：http://192.168.43.5:30888 （`admin` / `Xiong123456`），统一管理 I 层（OpenStack 云主机/镜像/网络/配额）、P 层（K8s 节点/工作负载/扩缩容/滚动升级/回滚）、S 层（MariaDB 数据库查询/变量/日志/备份、RabbitMQ/Memcached/OVS 等中间件、systemd 服务）、**服务订阅**（MySQL/PostgreSQL/高斯数据库/Redis/RabbitMQ/Kafka/Nginx 目录，参数配置与项目绑定）、性能监控（Prometheus 趋势图）、告警管理（Alertmanager 告警与静默、提示音）、部署/升级流水线（Deployment/StatefulSet/部署包、可视化步骤、版本历史、失败自动回滚）、主题切换与审计日志。平台数据支持 SQLite / MariaDB 双后端切换。部署于 K8s `cloudops` 命名空间，主机侧配套 `cloudops-agent` systemd 服务。
- **企业级能力增强（v3.0）**：新增**工作台门户**（KPI/快捷入口收藏/待办/最近操作）、**多租户项目空间**（工作空间→项目→成员角色→ResourceQuota 配额）、**统一日志中心**（容器/审计/数据库/告警四类日志聚合检索）、**通知管理**（Webhook/邮件渠道 + 告警/流水线事件联动）、**用户与角色 RBAC**（PBKDF2 密码哈希、内置 4 角色 + 自定义、写操作权限校验）、**应用视角管理**（Deployment/StatefulSet 聚合版本与流水线）。
- **通用化 / 可移植（v3.1）**：新增**配置中心**（分组配置 / 密钥脱敏 / 来源标识 / 环境模板 / 连接测试 / 配置导入导出），所有组件地址凭据不再写死在代码中，改由环境变量或配置中心在线管理；平台名称/Logo/主题可自定义；K8s 支持 incluster / kubeconfig / API Server+Token 三种接入方式，可移植到任意环境。详见 [可移植部署说明.md](docs/可移植部署说明.md)。

## 文档（docs/）

| 文档 | 内容 |
|---|---|
| [项目总体说明.md](docs/项目总体说明.md) | 项目概述、总体架构、组件清单、数据流、自动化、踩坑记录、验证结果、已知限制 |
| [OpenStack部署说明.md](docs/OpenStack部署说明.md) | OpenStack 单机部署结果、地址端口、网络设计、已知限制、排障 |
| [OpenStack架构与通讯说明.md](docs/OpenStack架构与通讯说明.md) | 分层架构、组件通讯矩阵、网络数据面路径、systemd 单元、开机行为 |
| [Prometheus监控说明.md](docs/Prometheus监控说明.md) | 监控入口、抓取任务、指标、告警规则、仪表盘与运维 |
| [K8s集群部署说明.md](docs/K8s集群部署说明.md) | K8s 集群概览、访问方式、部署流程、踩坑记录、运维命令 |
| [云管平台说明.md](docs/云管平台说明.md) | CloudOps 平台功能总览、架构、部署运维、流水线引擎、服务订阅、Agent 接口、API 清单、验证结果、已知限制 |
| [可移植部署说明.md](docs/可移植部署说明.md) | 通用化改造、配置中心使用、环境模板、配置导入导出、移植到新环境的步骤 |
| **访问凭据清单.xlsx** | 各组件名称、访问地址、端口、账号密码一览表（在主机/本地生成，含明文口令，不入 git） |

## Wiki 文档（wiki/）

完整 Wiki 文档集见 [wiki/Home.md](wiki/Home.md)，按主题组织，适合开发与运维快速查阅：

| 页面 | 内容 |
|---|---|
| [Wiki 首页](wiki/Home.md) | 平台定位、导航与当前核心能力 |
| [架构总览](wiki/01-架构总览.md) | 分层架构、组件、网络与访问链路 |
| [快速部署](wiki/02-快速部署.md) | 一键部署、环境变量、构建与增量同步 |
| [基础设施层-OpenStack](wiki/03-基础设施层-OpenStack.md) | OpenStack 组件、网络与排障 |
| [容器平台-Kubernetes](wiki/04-容器平台-Kubernetes.md) | 集群、Dashboard、事件持久化 |
| [监控告警体系](wiki/05-监控告警体系.md) | 平台自身/外部监控、告警与通知 |
| [CloudOps平台功能](wiki/06-CloudOps平台功能.md) | 页面功能地图与核心模块 |
| [应用商店与服务订阅](wiki/07-应用商店与服务订阅.md) | Helm 商店、服务目录、自动发现与批量导入 |
| [流水线与DevOps](wiki/08-流水线与DevOps.md) | 部署/升级流水线、部署包、构建 |
| [后端架构与API](wiki/09-后端架构与API.md) | 模块、数据表、API 分组 |
| [前端架构与路由](wiki/10-前端架构与路由.md) | Vue 工程、路由、组件、i18n/主题 |
| [运维与排障](wiki/11-运维与排障.md) | 日常检查与常见问题处理 |

## 专著（book/）

围绕本项目撰写的黑白印刷版技术专著《云原生私有云平台工程实践——OpenStack、Kubernetes、Prometheus 与 CloudOps》位于 [`book/`](book/README.md)：

| 文件 | 说明 |
|---|---|
| [book/README.md](book/README.md) | 图书简介、篇章结构、打印与构建说明 |
| [book/00-前言与阅读指南.md](book/00-前言与阅读指南.md) | 前言、写作方法、全书结构、阅读路线与约定 |
| [book/OUTLINE.md](book/OUTLINE.md) | 8 篇 50 章规划与插图映射 |
| [book/目录.md](book/目录.md) | 详细目录（章与小节） |
| [book/chapters/](book/chapters/) | 50 章正文 Markdown 源文件（约 51.2 万中文字符） |
| [book/figures/](book/figures/) | 12 幅黑白矢量 SVG 插图（由 `book/gen_figures.py` 生成） |
| [book/99-附录A-术语表.md](book/99-附录A-术语表.md) / [book/99-附录B-参考文献.md](book/99-附录B-参考文献.md) | 术语表与常用命令速查、参考文献 |
| [book/dist/云原生私有云平台工程实践-黑白印刷版.pdf](book/dist/云原生私有云平台工程实践-黑白印刷版.pdf) | 排版成品 PDF（A4 黑白，367 页，63 个书签） |

构建命令（校验 / HTML / PDF）：

```bash
python book/build_book.py --check   # 校验篇章节数、字数与图片引用
python book/build_book.py --html    # 生成 book/dist/body.html
python book/build_book.py --pdf     # 生成 A4 黑白印刷 PDF
```

## 一键部署脚本（scripts/）

| 脚本 | 说明 |
|---|---|
| [scripts/deploy-openstack-aio.sh](scripts/deploy-openstack-aio.sh) | OpenStack 单机 All-in-One 一键部署（9 步，自动探测 SP/KVM，含全部修复） |
| [scripts/deploy-monitoring.sh](scripts/deploy-monitoring.sh) | Prometheus 监控栈一键部署（8 步，仪表盘 JSON 内嵌，幂等） |
| [scripts/deploy-k8s-openstack.sh](scripts/deploy-k8s-openstack.sh) | 创建 3 台虚拟机并部署 Kubernetes 集群（9 步） |
| [platform/deploy-platform.sh](platform/deploy-platform.sh) | CloudOps 云管平台一键部署（6 步：主机 Agent → 同步代码到 master → apply 到 K8s → NodePort 映射 → 健康检查；`--sync-only` 仅同步并重启） |

分步脚本与辅助工具见 [`scripts/`](scripts/)（含 `gen_architecture.py`、`gen_grafana_dashboard.py`、`fip-nat.sh`、`scripts/k8s/*` 等）。K8s 集群建好后可继续执行：

| 脚本 | 说明 |
|---|---|
| [`scripts/k8s/install-dashboard.sh`](scripts/k8s/install-dashboard.sh) | 部署 Kubernetes Dashboard v2.7.0（NodePort 30443 + admin-user + Token + 端口映射） |
| [`scripts/k8s/metrics-server.yaml`](scripts/k8s/metrics-server.yaml) | metrics-server v0.7.1（`kubectl apply -f`），为 Dashboard 与 `kubectl top` 提供指标 |

## 目录结构

```
.
├── README.md                    # 项目总入口（本文档）
├── .gitignore / .gitattributes
├── wiki/                        # 【Wiki 文档集】架构/部署/功能/API/运维排障
├── book/                        # 【技术专著】8 篇 50 章、12 幅黑白插图与印刷版 PDF
├── docs/                        # 【说明文档】专项说明 + 部署架构图
│   ├── 项目总体说明.md
│   ├── OpenStack部署说明.md
│   ├── OpenStack架构与通讯说明.md
│   ├── Prometheus监控说明.md
│   ├── K8s集群部署说明.md
│   ├── 云管平台说明.md
│   └── OpenStack-K8s部署架构.png
├── scripts/                     # 【脚本】一键部署 + 分步部署 + 校验/生成工具
│   ├── deploy-openstack-aio.sh  # OpenStack 一键部署
│   ├── deploy-monitoring.sh     # 监控栈一键部署
│   ├── deploy-k8s-openstack.sh  # K8s 集群一键部署
│   ├── rsh.py / rup.py          # paramiko 远程执行 / 上传工具
│   ├── askpass.sh               # git SSH 密码辅助脚本
│   ├── k8s/                     # cloud-init userdata 与节点初始化脚本
│   ├── test_platform_api.py     # 平台 API 只读冒烟测试
│   ├── test_platform_flows.py   # 平台端到端写操作测试
│   ├── test_platform_r1_r7.py   # R1–R7 增强功能专项验证
│   ├── test_platform_enhance.py     # 增强功能专项验证（31 项）
│   ├── ui_check.js              # 无头 Chrome 页面渲染/交互检查
│   ├── ui_check_enhance.js      # 增强页面无头 UI 检查
│   └── ...(gen_*/verify_*/diag_* 等工具脚本)
├── config/                      # 【配置与凭据】（含明文口令，勿外泄）
│   ├── grafana-openstack-dashboard.json
│   ├── k8s-admin.conf           # 主机内 kubeconfig
│   ├── k8s-admin-local.conf     # 本地 kubeconfig（走 192.168.43.5:16443）
│   ├── k8s_key.pub              # K8s 节点 SSH 公钥（私钥 k8s_key 不入库）
│   ├── k8s-dashboard-token.txt  # Dashboard Token（不入库）
│   └── cloudops-config.template.yaml  # 通用配置模板（可移植，导入配置中心）
├── platform/                    # 【平台代码】CloudOps 云管平台
│   ├── backend/                 # Python 标准库后端（含 services.py 服务订阅）
│   ├── frontend/                # Vue 3 + Vite 前端（含 ServicesView.vue）
│   ├── k8s/                     # K8s 清单
│   └── deploy-platform.sh       # 平台一键部署
└── downloads/ui/                # UI 验证截图（access/服务订阅/查询单元格等）
```

## 说明与注意

- 本项目为**实验/学习环境**，单点部署、无高可用；宿主机无 KVM，虚拟机以 QEMU TCG 模拟运行，性能较低。
- 文档与配置中包含实验环境的明文口令与凭据（如 `admin-openrc`、`config/k8s-admin*.conf`），仅适用于该隔离实验环境；`config/k8s_key` 私钥未提交到仓库。
- 复现前请根据实际环境修改 IP、密码、镜像源等参数。
- 若从旧版本升级，注意文件已按 `docs/`、`scripts/`、`config/` 归类，文档内相对路径引用已同步更新。
