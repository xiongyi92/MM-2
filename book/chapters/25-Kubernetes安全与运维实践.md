# 第 25 章 Kubernetes 安全与运维实践

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

前面几章围绕存储调度、事件持久化、集群可视化与多集群接入，讨论了 Kubernetes 作为容器编排平台的核心能力。然而，一个能够稳定运行且可以被放心托管的集群，不能只关注"功能是否可用"，还必须回答两个问题：谁能对集群做什么，以及发生故障或误操作后如何以最小代价恢复。本章从安全与运维两个相辅相成的视角展开，先分析 Kubernetes 的认证、授权、Secret 管理、Pod 安全与准入控制、镜像供应链等安全机制，再讨论 etcd 备份恢复、证书轮换、节点维护、集群升级与开机自恢复等日常运维动作，最后结合本项目单机控制面、OpenStack 虚机节点与 CloudOps 平台的真实部署方式，给出故障排查清单与分层加固基线。

学习目标：

- 理解 Kubernetes 的 4C 安全模型，以及 API Server 在认证、授权与准入链条中的核心作用；
- 掌握 X.509 客户端证书、ServiceAccount Token、kubeconfig 等认证方式与 RBAC 的授权模型；
- 结合本项目分析 ServiceAccount 绑定 `cluster-admin` 的便利性与风险，理解平台侧 RBAC 与集群侧 RBAC 的关系；
- 掌握 Secret 的存储本质、访问边界与敏感信息保护措施，能够识别环境变量与配置文件中的凭据暴露面；
- 理解 Pod 安全上下文、Pod Security Admission、资源准入与 NetworkPolicy 的作用，并说明 Flannel 下网络策略的限制；
- 了解镜像供应链与运行时安全的关键环节，能够独立完成 etcd 备份、恢复演练和 kubeadm 证书轮换；
- 掌握节点维护、集群升级的标准流程，能够根据项目已知限制制定加固基线与故障处置预案。

关键词：认证授权；RBAC；ServiceAccount；Secret；Pod Security Admission；NetworkPolicy；etcd 备份；证书轮换；节点维护；安全基线

## 25.1 Kubernetes 安全模型与集群威胁面

云原生计算基金会提出的 4C 安全模型把容器系统的防护划分为 Cloud（云基础设施）、Cluster（集群）、Container（容器）与 Code（代码）四个层次。Cloud 层关注物理机、虚拟机、网络与虚拟化平台的安全；Cluster 层关注 API Server、etcd、认证授权、准入控制与网络策略；Container 层关注镜像来源、运行时隔离、Pod 安全上下文与资源限制；Code 层关注应用代码、依赖与配置的安全。四层之间逐层依赖：底层失守，上层措施将失去意义；上层配置错误，也会放大底层暴露的入口。在本项目这种 OpenStack、Kubernetes 与 CloudOps 叠加的单机环境中，每一层既是基础设施也是攻击面。

Kubernetes 集群的安全边界高度集中在 kube-apiserver。kubectl、Dashboard、CloudOps 平台、kubelet、控制器管理器、调度器以及各类准入 Webhook，最终都通过 kube-apiserver 读写集群状态；而集群状态几乎全部保存在 etcd 中。因此，保护 API Server 的监听地址、证书、身份凭据与 etcd 数据目录是集群安全的第一要务。攻击者一旦获得权限足够的凭据，即可通过创建特权 Pod、挂载宿主机目录、读取 Secret 或修改工作负载扩大控制范围，因此 RBAC 必须遵循最小权限原则。

本项目的真实部署呈现出若干明显的实验环境特征，这些特征构成了本章讨论威胁面的事实基础。第一，控制面只有一台节点 k8s-master，etcd 以静态 Pod 形式与其同机运行，没有高可用副本；第二，三个节点都是运行在 OpenStack 上的 QEMU TCG 虚机，没有 KVM 硬件虚拟化，性能与隔离性都弱于生产环境；第三，实验环境的 OpenStack Neutron 使用 `NoopFirewallDriver`，安全组规则不生效，网络边界主要依赖主机上的 iptables 端口映射与隔离网段；第四，集群中存在 `cluster-admin` 级别的高权限 ServiceAccount，CloudOps 平台与 Dashboard 均以此访问集群；第五，平台清单、部署脚本、文档与工作目录中存在明文口令、kubeconfig、私钥与 Token 文件；第六，容器镜像依赖第三方仓库与镜像加速站，Flannel 清单还经由代理站点下载；第七，监控告警未配置外发通道，主机重启后的可恢复性依赖 systemd 与开机脚本。这些问题在项目文档中已有如实记录，本章重点解释其安全后果与缓解措施。

从威胁建模的角度，可以把本项目面临的风险归为六类。其一是未授权访问，包括弱口令、长有效期 Token、kubeconfig 与私钥文件泄露、管理端口直接暴露在共享网络等。其二是权限提升，包括使用 `cluster-admin`、允许特权容器、挂载 hostPath、开启 hostNetwork 或 hostPID、运行 root 用户容器等。其三是敏感信息泄露，包括 Secret 以 base64 明文存储、清单中以环境变量注入口令、日志或错误信息回显凭据、平台配置导出时带出密钥等。其四是横向移动，包括 Pod 之间默认互通、缺少 NetworkPolicy 隔离、平台 ServiceAccount 可读取全部命名空间的 Secret 等。其五是供应链风险，包括镜像标签漂移、第三方镜像仓库与加速站的可信度、依赖包未校验哈希或签名等。其六是可用性与数据风险，包括单点 etcd 损坏、`/var` 分区容量不足、误删命名空间或 PVC、集群升级失败、宿主机重启后端口映射丢失等。

图 25-1 以 ASCII 示意的方式给出了本项目 Kubernetes 安全分层与信任边界，后续各节将沿着这张图自上而下展开。

图 25-1 Kubernetes 安全分层与信任边界

```text
┌──────────────────────────────────────────────────────────────────┐
│ Code 代码与配置                                                  │
│   平台后端 / 前端 dist / YAML 清单 / 环境变量 / 部署脚本         │
├──────────────────────────────────────────────────────────────────┤
│ Container 容器与 Pod                                             │
│   镜像来源与标签 / securityContext / PSA / 资源限制 / 运行时隔离  │
├──────────────────────────────────────────────────────────────────┤
│ Cluster 集群控制面                                               │
│   kube-apiserver → 认证 → 授权(RBAC) → 准入(PSA/配额/Webhook)    │
│   etcd（状态与 Secret）/ ServiceAccount / NetworkPolicy          │
├──────────────────────────────────────────────────────────────────┤
│ Cloud 基础设施                                                   │
│   OpenStack 虚机 / OVS 网络 / iptables 端口映射 / 宿主机文件系统  │
│   管理入口：16443(API)、30443(Dashboard)、30888(CloudOps)        │
└──────────────────────────────────────────────────────────────────┘
```

安全措施必须与信任边界匹配。本项目把 kubeconfig、Dashboard Token 与平台口令分散保存在宿主机和工作目录中，任一文件泄露都可能让攻击者绕过上层应用校验直接操作集群。因此加固应从清点凭据、收紧权限、缩短有效期与确保备份可用开始，再逐步引入镜像签名、准入策略与网络隔离。

## 25.2 认证、授权与 ServiceAccount

Kubernetes 的访问控制由认证（Authentication）、授权（Authorization）和准入（Admission）三个串联阶段组成。认证解决"请求者是谁"，授权解决"请求者能做什么"，准入解决"请求的内容是否符合集群策略"。任何请求进入 kube-apiserver 后，先经过认证模块确定用户身份与所属用户组，再由授权模块依据 RBAC 等策略判定是否允许，最后经过若干准入控制器检查与变更对象，才被持久化到 etcd。

在 kubeadm 部署的集群中，最常用的认证方式包括 X.509 客户端证书、ServiceAccount Token 与引导 Token（Bootstrap Token）。管理员使用的 kubeconfig 通常内嵌由集群 CA 签发的客户端证书，证书主体为 `kubernetes-admin`，用户组为 `system:masters`，该用户组默认通过 `system:masters` 绑定获得 `cluster-admin` 权限；kubelet 使用独立的客户端证书向 API Server 汇报节点与 Pod 状态；Pod 内的进程则通过投射卷获得 ServiceAccount Token，由 kubelet 自动刷新。引导 Token 只在 `kubeadm join` 时使用，不应长期保留。现代 Kubernetes 默认通过投射卷发放带受众与有效期的 ServiceAccount Token，并由 kubelet 自动刷新，但仍需配合最小权限的 RBAC 绑定。

本项目在节点初始化脚本 `scripts/k8s/master-init.sh` 中执行 `kubeadm init`，生成的 `/etc/kubernetes/admin.conf` 被复制为 `/root/.kube/config` 并设置 `chmod 600`，随后脚本再把管理凭据复制到宿主机 `/root/kubeconfig`，供宿主机上的 kubectl 与 CloudOps 平台使用。本地开发环境则通过 `config/k8s-admin-local.conf` 访问集群，该文件把 `server` 指向 `https://192.168.43.5:16443`，并设置 `tls-server-name: 192.168.100.101`，从而在不匹配证书 SAN 的情况下完成 TLS 校验。其中端口 16443 由 `fip-nat.sh` 映射到 k8s-master 的 6443。kubeconfig 内嵌的证书等同于集群管理员口令，一旦工作目录、备份磁盘或聊天记录泄露，攻击者即可直接以 `system:masters` 身份操作集群；本项目把原始与本地 kubeconfig、SSH 私钥和 Dashboard Token 一并放在 `config/` 目录中，仅适用于隔离实验网络。

RBAC 是 Kubernetes 授权机制的核心。它把权限定义为"对哪些资源执行哪些动作"，通过 Role 或 ClusterRole 描述权限集合，再通过 RoleBinding 或 ClusterRoleBinding 把权限授予用户、组或 ServiceAccount。Role 与 RoleBinding 作用于命名空间，ClusterRole 与 ClusterRoleBinding 作用于集群范围。Kubernetes 内置了 `cluster-admin`、`admin`、`edit`、`view` 等 ClusterRole，其中 `cluster-admin` 通过通配符授予几乎所有资源的全部动作，包括创建特权工作负载与读取 Secret。下面这张表汇总了本项目当前最关键的几组 RBAC 绑定及其实际影响。

表 25-1 本项目关键 RBAC 绑定与权限范围

| 主体 | 绑定方式 | 有效权限 | 主要风险与建议 |
|---|---|---|---|
| `cloudops` ServiceAccount | `ClusterRoleBinding` 绑定 `cluster-admin` | 集群内全部资源的读写与执行 | 平台后端因此可读写 Secret、创建特权 Pod；生产环境应拆分为只读集群级权限与按命名空间授予的写权限 |
| `admin-user` ServiceAccount | Dashboard 安装脚本绑定 `cluster-admin` | 通过 Token 登录 Dashboard 后拥有集群管理员能力 | Token 有效期长达 8760 小时且为静态文件；应缩短有效期或改用统一身份认证，并在非必要时撤销 |
| `metrics-server` ServiceAccount | 多项最小权限绑定：读取节点与 Pod、读取 `metrics.k8s.io`、认证委托与扩展 API 认证读取 | 仅读取指标相关资源并完成聚合 API 认证 | 属于最小权限的正面示例，可作为拆分 CloudOps 权限的参考模板 |
| kubelet 节点身份 | 节点客户端证书加入 `system:nodes` | 上报节点与 Pod 状态、读取挂载所需 Secret 等 | 证书由 kubelet 自动轮换，但节点被入侵即等于凭据泄露，应隔离节点并及时吊销 |
| CloudOps 平台登录用户 | 平台应用层 RBAC，非集群 RBAC | 依据角色权限调用平台接口 | 平台使用 `cluster-admin` 后，平台管理员实际上可间接获得集群管理员能力，需要限制平台管理员数量 |

Dashboard 安装脚本 `scripts/k8s/install-dashboard.sh` 执行 `kubectl -n kubernetes-dashboard create token admin-user --duration=8760h`，把结果写入 `/root/k8s/dashboard-token.txt` 并设置 `chmod 600`。Token 自签发起一年内有效，文件一旦被误拷贝或宿主机被入侵，攻击者便可在有效期内持续访问 Dashboard。把 `admin-user` 绑定到 `cluster-admin` 只是实验演示做法，生产环境应创建只读或命名空间级角色绑定，并优先接入 OIDC 等外部身份源；Dashboard 仅通过 NodePort 30443 暴露且使用自签名证书，应限制在堡垒机或 VPN 网段访问。

与前面几组"大权限"形成对照的是 metrics-server 的 RBAC 配置。`scripts/k8s/metrics-server.yaml` 中为 `metrics-server` ServiceAccount 创建了 `system:metrics-server` ClusterRole，只允许读取节点的 `metrics` 子资源以及 Pod、Node 的列表与监听；通过聚合标签绑定 `system:aggregated-metrics-reader`，仅允许读取 `metrics.k8s.io` 下的 Pod 与 Node 指标；同时绑定 `system:auth-delegator` 以委托认证，并通过 `RoleBinding` 授予 kube-system 中 `extension-apiserver-authentication-reader` 角色，使其能够读取认证配置。这套配置权限边界清晰，说明最小权限并不等于功能不可用，而是需要按实际 API 调用逐项授予。CloudOps 平台需要调用节点、命名空间、Pod、Deployment、StatefulSet、Service、Event、指标及多种通用资源接口，直接绑定 `cluster-admin` 会扩大攻击面；可行方案是把集群级只读资源放入只读 ClusterRole，把命名空间内写操作通过 RoleBinding 授予平台，并排除跨命名空间的 Secret 读取。由于平台还支持通用资源应用、部署包解析与回滚，拆分权限时必须结合实际功能逐项验证。

平台应用层的 RBAC 同样值得关注。`platform/backend/iam.py` 使用 PBKDF2-HMAC-SHA256 加盐哈希存储口令，迭代 120000 次，登录成功后生成随机会话 Token；内置平台管理员、项目管理员、编辑者与只读观察者四类角色，平台管理员拥有通配权限。非 GET 路由通过 `ROUTE_PERMS` 做路径正则匹配并校验权限点，例如 `/api/clusters` 与 `/api/settings` 需要 `system:manage`，`/api/k8s/*/scale|restart|image|rollback|delete` 需要 `app:manage`，未列出的 GET 请求默认放行给已登录用户。需要改进的是：密码策略只要求不少于 6 位且没有失败锁定与多因素认证；部分读接口对所有登录用户开放，而平台后端持有高权限集群凭据，低权限用户可能读取超出职责范围的信息。应用层应补强认证与审计并按项目过滤数据，集群层则应拆分 ServiceAccount 权限并限制 Secret 读取。

平台自身用于接入外部集群的凭据也常被忽视。CloudOps 把外部集群的 API Server 地址、Token 与 kubeconfig 路径保存在 `k8s_clusters` 表中，列表接口对 Token 做首尾保留脱敏；`k8s_client.py` 支持 API Server 加 Token、kubeconfig 与 Pod 内 ServiceAccount 三种接入方式，其中 kubeconfig 的客户端证书与私钥会被解码写入临时文件供 TLS 握手使用。登记的外部集群越多，需要保护的 Token 与 kubeconfig 就越多，任何一条记录泄露都可能牵连对应集群。建议为 CloudOps 创建专用最小权限 ServiceAccount、定期轮换 Token、避免在 kubeconfig 中嵌入长期客户端证书，并对 `k8s_clusters` 的访问修改留存审计。

## 25.3 Secret 管理与敏感信息保护

Secret 是 Kubernetes 用于保存口令、Token、证书与私钥等敏感数据的资源对象。理解 Secret 的第一条原则是：它并不是加密存储。Secret 的 `data` 字段只是把原始字节做 Base64 编码，任何能够读取该 Secret 对象或访问 etcd 的人都可以还原出明文；`stringData` 字段只是在写入时把明文字符串编码进 `data`，方便清单书写，并不提供额外保护。默认情况下，kube-apiserver 未配置静态加密时，Secret 在 etcd 中以明文存储（虽然存储在磁盘上的形式可能受 etcd 自身或文件系统保护，但不应被视为加密）。因此，保护 Secret 实际上依赖三层措施：限制谁能够通过 API 读取 Secret、保护 etcd 与宿主机磁盘、以及在需要时启用 etcd 静态加密或外部密钥管理系统。

Secret 可以通过环境变量注入，也可以卷文件形式挂载。环境变量书写简单，但容易随调试信息、崩溃转储或日志泄露，容器内进程也可通过 `/proc` 读取自身环境，且更新 Secret 后已创建的 Pod 不会自动获得新值。卷文件方式可设置 `defaultMode` 限制权限，更新后 kubelet 会逐步同步（`subPath` 挂载除外），更适合证书与配置文件。Secret 还支持 `immutable: true` 以降低误改风险，但轮换时需创建新对象并滚动更新引用方。无论哪种方式，都不应把 Secret 内容写入日志或返回前端。

回到本项目，敏感信息的分布相当分散，既有 Kubernetes 资源层面的，也有平台配置与工作目录层面的。`platform/k8s/platform.yaml` 把 OpenStack 认证口令、RabbitMQ 口令、Agent Token、平台管理员口令以及平台数据库口令全部以明文形式写在 Deployment 的 `env` 字段里；`k8s_clusters` 表保存外部集群 Token，列表接口使用 `_mask` 做首尾保留脱敏，但数据库内仍是明文；平台配置中心对声明为 `secret` 的字段在页面与接口返回中使用 `******` 掩码，导出配置时默认不包含密钥，但显式传入 `secrets=1` 时仍会导出；kubeconfig 路径由平台配置项引用，宿主机上的 kubeconfig 文件本身包含客户端证书与私钥；Dashboard 的 `admin-user` Token 保存在 `/root/k8s/dashboard-token.txt`；主机 Agent 通过 `AGENT_TOKEN` 进行认证，令牌在 HTTP 头中传输。表 25-2 对这些位置进行了归纳。

表 25-2 本项目凭据存储位置与保护现状

| 凭据或敏感数据 | 存储位置 | 当前保护方式 | 主要风险与建议 |
|---|---|---|---|
| OpenStack、RabbitMQ、Agent、平台数据库口令 | `platform/k8s/platform.yaml` 的 `env` | 明文清单注入，随 Deployment 存在于集群状态与 etcd | 改为 Secret 或外部密钥管理，入库前替换为占位符并轮换已泄露口令，避免 `kubectl describe` 与日志回显 |
| 平台管理员初始口令 | 环境变量 `PLATFORM_USER`、`PLATFORM_PASS` 与 `config.py` 默认值 | 首次启动写入 users 表，数据库存 PBKDF2 哈希 | 禁止使用内置默认值；部署时注入独立强口令并要求首次修改 |
| 平台登录会话 Token | 后端生成的随机会话与 `sessions` 表 | 随机 Token，登录校验 | 加强会话过期与并发控制，限制管理员账号数量，操作留痕 |
| 外部集群 Token、地址与 kubeconfig 路径 | `k8s_clusters` 表 | 接口列表脱敏，数据库明文 | 为多集群接入使用专用最小权限账号，限制表访问，定期轮换，必要时加密存储 |
| kubeconfig 与客户端证书私钥 | 宿主机 `/root/kubeconfig`、本地 `config/k8s-admin*.conf` | 文件权限与本地工作目录管理 | 禁止进入版本库与共享目录，改用临时凭据或 OIDC，控制可读取文件的系统账号 |
| Dashboard Token | 宿主机 `/root/k8s/dashboard-token.txt` | `chmod 600`，有效期 8760 小时 | 缩短有效期，非必要时删除 `admin-user` 绑定，限制 30443 端口访问来源 |
| 主机 Agent Token | 平台配置与 Agent 端 `AGENT_TOKEN` | 请求头校验 | 限制来源网段，逐步启用 TLS，定期轮换，不在日志中打印 |
| 配置中心密钥 | 平台 `settings` 表与环境变量 | 页面与导出默认掩码/脱敏 | 完整导出需二次确认与审计，限制配置导出权限，数据库与备份文件按敏感数据保护 |

配置脱敏不能替代底层保护。`platform/backend/config_center.py` 对带 `secret` 标记的字段返回固定掩码，保存时遇到掩码保留原值，导出时默认不含明文；但数据库 `settings` 表与容器环境变量仍是明文，拥有数据库或文件权限的人依然能获得密钥。类似地，`clusters.py` 仅在列表接口用 `_mask` 隐藏 Token 中间部分，新增、修改与连接测试仍需使用完整 Token。因此保护重点应放在数据库文件、备份文件、平台 Pod 访问权限及集群管理接口角色上。

保护敏感信息可以从五个方面着手。第一，清理明文配置：把 `platform.yaml` 中的口令改为引用 Secret，Secret 内容由受控渠道注入，仓库内只保留占位符；对已进入版本历史的真实凭据应视为泄露并及时轮换。第二，收紧访问权限：避免给普通用户或业务 ServiceAccount 授予 `get/list/watch secrets`，若 CloudOps 只需管理特定命名空间，应通过 RoleBinding 限制范围并排除 Secret 读取。第三，启用静态加密与磁盘保护：在 kube-apiserver 中配置 `EncryptionConfiguration`，使用 `aescbc` 或 `kms` 提供方加密 Secret，并控制 etcd 数据目录与备份文件的访问权限。第四，规范注入与消费方式：优先使用卷挂载并设置 `defaultMode`，避免把敏感值写入镜像、命令行参数、ConfigMap 或日志。第五，建立轮换与审计机制：为高权限 Token、Agent Token、数据库口令和平台管理员口令设定轮换周期，记录配置导出、集群凭据修改与 Secret 读取行为，在人员变动或疑似泄露时立即轮换。

下面给出使用占位符声明 Secret 并以只读卷挂载的示例。示例中的 `stringData` 仅作结构演示，真实部署应由受控渠道注入，不要把真实值提交到仓库。

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: cloudops-credentials
  namespace: cloudops
type: Opaque
stringData:
  os_password: "<OS_PASSWORD_PLACEHOLDER>"
  rmq_password: "<RMQ_PASSWORD_PLACEHOLDER>"
  agent_token: "<AGENT_TOKEN_PLACEHOLDER>"
---
# 在 Deployment 中以只读文件方式引用
# volumes:
# - name: creds
#   secret:
#     secretName: cloudops-credentials
#     defaultMode: 0400
# volumeMounts:
# - name: creds
#   mountPath: /run/secrets/cloudops
#   readOnly: true
```

若平台后端需要环境变量，可在启动阶段读取挂载的 Secret 文件再导出给 Python 进程，减少 Secret 直接出现在 Pod `env` 字段中的机会；但容器内环境变量对拥有容器访问权限的人仍可见，真正的保护仍依赖权限隔离与宿主机访问控制。

## 25.4 Pod 安全、准入控制与工作负载隔离

Pod 安全上下文（SecurityContext）是约束容器运行身份与内核能力的主要手段。`Pod.spec.securityContext` 可以设置 Pod 级别的运行用户、用户组、文件系统组、seccomp 与 AppArmor 配置；容器级 `securityContext` 则进一步控制是否以 root 运行、是否允许提权、根文件系统是否只读、Linux Capabilities 的增删、特权模式以及主机命名空间的使用。常用字段中，`runAsNonRoot: true` 要求镜像以非 root 用户运行，若镜像未声明非 root 用户则 Pod 启动失败；`runAsUser` 与 `runAsGroup` 指定 UID 与 GID；`readOnlyRootFilesystem: true` 把容器根文件系统挂载为只读，需要配合可写的临时目录卷；`allowPrivilegeEscalation: false` 禁止通过 setuid 等方式获得额外权限；`capabilities.drop: ["ALL"]` 丢弃全部 Linux 能力，必要时再按需添加；`seccompProfile.type: RuntimeDefault` 启用运行时默认的系统调用过滤。对于真正敏感的内核级场景，Kubernetes 还提供 `hostNetwork`、`hostPID`、`hostIPC` 与 `privileged` 等开关，但这些开关会显著削弱隔离，普通工作负载不应使用。

本项目 `scripts/k8s/metrics-server.yaml` 展示了较完整的安全上下文配置：容器以 `runAsNonRoot: true`、`runAsUser: 1000` 运行，设置 `readOnlyRootFilesystem: true` 与 `allowPrivilegeEscalation: false`，丢弃全部能力，同时把 `/tmp` 挂载为 emptyDir 以满足只读根文件系统下临时文件的写入需求。与它形成对比的是 `platform/k8s/platform.yaml`：CloudOps 平台的容器没有声明任何 `securityContext`，运行基础镜像 `python:3.12-slim` 的默认用户（通常为 root），并通过 hostPath 挂载了宿主机 `/opt/cloudops/app` 与 `/opt/cloudops/data`。这种配置在实验环境中降低了权限与目录准备成本，但也意味着平台进程一旦被远程代码执行漏洞攻破，攻击者将获得容器内 root 身份，能够修改宿主机的应用代码与数据目录、读取 Pod 内的环境变量凭据，并可能借助挂载目录或内核漏洞进一步影响宿主机。由于宿主机的 `/opt/cloudops/app` 是平台代码目录，修改该目录下的 Python 文件还可直接影响后续启动的平台进程，风险不可低估。改进方向包括：让镜像以非 root 用户运行并声明 `runAsNonRoot`；把 `/opt/cloudops/app` 改为只读挂载，仅对数据目录保留写权限；开启只读根文件系统并把临时目录挂到 emptyDir；把明文环境变量改为 Secret 文件挂载；条件成熟时把 hostPath 迁移到 PVC 或独立存储。

除了工作负载配置，集群还应通过准入控制执行安全底线。准入控制器在对象持久化前运行，可以修改或拒绝请求；Pod Security Admission（PSA）是内置的 Pod 安全标准实现，通过在命名空间上打标签生效。Pod Security Standards 定义三个级别：`privileged` 不限制，面向系统组件与受信任基础设施；`baseline` 禁止特权容器、主机命名空间、hostPath 与危险能力等明显越权配置；`restricted` 进一步要求非 root、禁止提权、启用 seccomp 并裁剪能力，适用于普通业务负载。命名空间可通过 `pod-security.kubernetes.io/enforce`、`warn` 与 `audit` 标签分别设置强制、告警与审计级别。未设置 PSA 标签的命名空间不受额外限制，效果等价于 `privileged`；本项目目前没有为 `cloudops`、`default` 等命名空间设置标签，不会自动拦截特权 Pod。若要对普通业务启用 `baseline` 或 `restricted`，应先在测试命名空间验证；CloudOps 平台使用 hostPath、以 root 运行且未设置安全上下文，直接启用 `restricted` 会导致 Pod 创建被拒绝，需在重构工作负载或为确需例外的负载划分受控命名空间之间取舍。

表 25-3 汇总了 Pod Security Standards 三个级别的主要差异及其对本项目工作负载的影响，便于制定分阶段的准入策略。

表 25-3 Pod Security Standards 级别对比与项目适配

| 级别 | 核心限制 | 适用对象 | 对本项目的影响 |
|---|---|---|---|
| privileged | 不限制，允许特权容器、hostPath、主机命名空间等 | 系统组件、受信任基础设施 | 当前未打标签的命名空间实际接近此级别，CloudOps 平台与 metrics-server 均可创建 |
| baseline | 禁止特权容器、hostPath、hostNetwork/hostPID/hostIPC、危险能力等，允许默认用户与部分卷 | 普通业务工作负载的起点 | CloudOps 平台因 hostPath 卷无法通过；普通无状态应用通常可以通过 |
| restricted | 在 baseline 基础上要求非 root、禁止提权、drop ALL 能力、启用 seccomp、限制卷类型等 | 对安全要求较高的业务 | metrics-server 的配置接近该级别，但平台需要先完成非 root、只读根文件系统与 hostPath 迁移 |

LimitRange 与 ResourceQuota 也是常用的内置准入机制：前者为命名空间设置默认 requests 与 limits，避免用户遗漏；后者限制命名空间内 CPU、内存、Pod 与 PVC 等资源总量。从安全视角看，它们可缓解拒绝服务风险——若没有配额，被入侵或配置错误的 Deployment 可创建大量 Pod 或申请超大资源，耗尽节点内存甚至拖垮控制面。本项目默认命名空间未设置 ResourceQuota 与 LimitRange，平台清单自身只声明了容器级 requests 与 limits；多人共享或对外开放的集群应为业务命名空间设置配额与默认限额，并为系统命名空间保留余量。第 21 章已从调度角度介绍 QoS 与配额，本节强调其在多租户隔离中的准入价值。

网络隔离方面，Kubernetes 通过 NetworkPolicy 描述 Pod 的入站与出站规则。没有策略时 Pod 间可自由通信；一旦 Pod 被策略选中，未允许的流量将被拒绝。常见基线是在业务命名空间配置"默认拒绝入站、按需放行"，只允许 Ingress 控制器、监控系统、同命名空间服务与必要的 DNS 流量。但 NetworkPolicy 只是 API 对象，必须由支持策略执行的 CNI 实现。本项目安装的 Flannel 不强制执行 NetworkPolicy；虽然 `k8s_ext.py` 的 `KIND_MAP` 已登记 `NetworkPolicy`，在当前集群创建该对象并不会阻断流量。启用网络隔离需引入 Calico 或 Cilium 等 CNI；切换 CNI 会影响现有 Pod 网络、Flannel 配置与已部署服务，应先在测试环境验证，并梳理 CoreDNS、监控抓取与 Service 访问等必要流量。

在更复杂的组织中，还可以引入准入 Webhook 与策略引擎，例如 Open Policy Agent Gatekeeper、Kyverno，或 Kubernetes 内置的 ValidatingAdmissionPolicy，实现"禁止使用 latest 标签""必须声明 resources""禁止 hostPath""要求镜像来自指定仓库"等组织级策略。这类策略应先以告警或审计模式运行一段时间，观察现有负载的违规情况，再逐步切换为拒绝模式，避免策略上线即造成大面积部署失败。对项目而言，可先从最容易落地的约束开始：为新建命名空间统一添加 PSA 标签，要求新建 Deployment 声明 resources 与 healthProbe，要求镜像使用固定标签或摘要，禁止非系统命名空间创建特权容器与主机命名空间；待平台清单改造完成后再提高强度。

## 25.5 镜像供应链与运行时安全

镜像供应链安全贯穿"构建、分发、拉取、运行"四个环节。本项目节点初始化脚本 `scripts/k8s/common.sh` 安装 Ubuntu 24.04 仓库中的 containerd 2.2.1，并把 `SystemdCgroup` 改为 `true`、把 sandbox 镜像设为 `registry.aliyuncs.com/google_containers/pause:3.9`；控制面镜像统一来自 `registry.aliyuncs.com/google_containers`；`metrics-server` 使用 `registry.aliyuncs.com/google_containers/metrics-server:v0.7.1`；Flannel 清单经代理站点下载；`docker.io` 镜像则通过 `/etc/containerd/certs.d/docker.io/hosts.toml` 指向 `docker.m.daocloud.io` 与 `docker.1ms.run` 两个加速站。脚本还特别修正了 containerd 2.x 的 `config_path`，因为 CRI 实测不识别冒号分隔的多路径，必须改为单路径 `"/etc/containerd/certs.d"`，否则拉取仍会直连已被网络限制的 `registry-1.docker.io`。这套方案解决了实验环境的镜像可达性，但也引入第三方信任依赖：加速站、代理站点或上游仓库一旦被污染，节点拉取的镜像就可能与预期不一致。平台清单中的 `docker.io/library/python:3.12-slim` 使用浮动标签且 `imagePullPolicy: IfNotPresent`，标签内容随上游变化，本地缓存也不会主动校验。

供应链加固应从可复现与可验证两个目标出发。可复现要求固定版本与摘要：为镜像使用不可变标签并记录内容摘要（digest），在部署清单中优先以 `@sha256:...` 形式引用；固定基础镜像与依赖版本，保留构建记录与软件物料清单（SBOM）。可验证要求建立信任链：在受控环境中构建自有镜像并推送到内部镜像仓库，为仓库启用 TLS 与访问认证，对镜像进行漏洞扫描，并使用签名机制（如 Sigstore/Cosign 等）对镜像签名，再通过准入策略校验签名与仓库来源。对第三方镜像与加速站应明确信任级别，生产环境不应依赖公共加速站直接向核心节点供像；若必须使用外部镜像，应先同步到内部仓库再分发。运行时层面，容器默认以非 root 用户启动、开启 seccomp/AppArmor、只读根文件系统、丢弃全部能力，可以显著降低镜像漏洞被利用后的影响；对于高风险负载，还可以评估 gVisor、Kata Containers 等隔离更强的运行时。实验环境的虚拟机以 QEMU TCG 运行，cloud-init 配置开启了 root 密码登录与密码认证，节点脚本还关闭了 ufw，这些设置便于实验调试，却绝不应照搬到联网环境；生产环境应改用 SSH 密钥登录、禁用密码认证、启用主机防火墙并按最小暴露面开放端口。

审计与可观测性同样是安全体系的一部分。kubeadm 生成的 kube-apiserver 静态 Pod 默认未配置审计策略文件，集群层面的 API 调用审计能力有限；CloudOps 平台的审计日志记录的是平台自身写操作，无法覆盖绕过平台直接使用 kubectl 或 Dashboard 的操作。建议在生产化改造时为 kube-apiserver 配置审计策略与日志输出，至少记录身份认证失败、Secret 读取、RBAC 变更、特权工作负载创建与删除操作，并把审计日志发送到集群外的只追加存储；同时结合 Prometheus 告警监控异常镜像拉取、频繁重启与节点资源异常。审计日志本身可能包含敏感信息，应控制访问权限并设置保留周期。

## 25.6 etcd 备份、恢复与证书轮换

etcd 保存着集群的全部状态对象，包括 Secret、ServiceAccount、RoleBinding 与工作负载定义，是 Kubernetes 最关键的持久化数据。本项目控制面为单节点，etcd 以静态 Pod 形式运行在 kube-system 命名空间，Pod 名称为 `etcd-k8s-master`，数据目录为 `/var/lib/etcd`，与 kube-apiserver 共用 k8s-master 节点。单成员 etcd 没有副本冗余，磁盘损坏、误删数据目录或宿主机故障都会造成控制面数据丢失，因此备份不是可选项而是必需项。备份时可通过 `kubectl exec` 在 etcd 容器内执行 `etcdctl snapshot save`，将快照写入挂载到宿主机的 `/var/lib/etcd` 目录，再把快照复制到集群外的备份位置。需要特别注意，etcd 快照只包含 etcd 数据，不包含 `/etc/kubernetes/pki` 下的证书私钥、`/etc/kubernetes/*.conf` 配置与 kubeconfig，也不包含 CloudOps 平台 `/opt/cloudops/data` 下的平台数据库，这些内容必须分别备份。

下面给出一组适用于本项目的备份命令示例。命令中的集群为单节点 etcd，证书路径为 kubeadm 默认路径；实际执行前应先确认 etcd 静态 Pod 名称与证书路径。备份文件建议按日期命名、设置仅 root 可读权限，并复制到宿主机之外的受控存储。

```bash
# 1. 导出 etcd 快照（快照写入容器内的 /var/lib/etcd，即宿主机同一目录）
TS=$(date +%Y%m%d%H%M%S)
kubectl -n kube-system exec etcd-k8s-master -- etcdctl \
  --endpoints=https://127.0.0.1:2379 \
  --cacert=/etc/kubernetes/pki/etcd/ca.crt \
  --cert=/etc/kubernetes/pki/etcd/server.crt \
  --key=/etc/kubernetes/pki/etcd/server.key \
  snapshot save /var/lib/etcd/snapshot-${TS}.db

# 2. 在宿主机校验快照并复制到备份目录
ls -lh /var/lib/etcd/snapshot-${TS}.db
mkdir -p /root/etcd-backup && cp /var/lib/etcd/snapshot-${TS}.db /root/etcd-backup/
chmod 600 /root/etcd-backup/snapshot-${TS}.db

# 3. 单独备份证书、静态 Pod 清单与 kubeconfig
tar czf /root/etcd-backup/pki-${TS}.tar.gz /etc/kubernetes/pki /etc/kubernetes/manifests
```

恢复演练必须先在实验环境验证流程。基本步骤是：停止向集群写入并保存当前状态，把当前 `/var/lib/etcd` 目录改名留存；停止控制面静态 Pod（可临时移出 `/etc/kubernetes/manifests` 下的清单），使用与集群版本兼容的 `etcdctl` 或 `etcdutl` 执行 `snapshot restore`，并把恢复出的数据目录内容放到 `/var/lib/etcd`；移回静态 Pod 清单，等待 etcd 与 kube-apiserver 重建；最后用 `kubectl get nodes`、`kubectl get pods -A` 以及关键命名空间资源验证数据一致性。需要注意的是，etcd 3.5 之后更推荐使用 `etcdutl snapshot restore`，不同版本镜像内可用的工具名可能不同；恢复目标目录必须为空，恢复后的数据目录权限应属于 etcd 运行用户；对于单节点集群，恢复期间控制面不可用，应安排在维护窗口内执行。日常应把备份配置为定时任务，保留多份历史快照并至少保留一份异地副本，同时定期做恢复演练，否则"备份文件存在"并不等于"可以恢复"。此外，本项目根分区与 `/var` 空间有限，etcd 数据与快照都位于 `/var/lib/etcd`，应监控磁盘使用率并配置 etcd 压缩与碎片整理（`etcdctl compact` 与 `etcdctl defrag`），避免空间耗尽导致 etcd 无法写入；碎片整理有性能影响，应在低峰期逐个成员执行，并在操作前做好备份。

证书轮换是另一项关键的周期性运维任务。kubeadm 默认的集群 CA 证书有效期为 10 年，而工作节点证书、apiserver 证书、etcd 证书与 kubeconfig 中的客户端证书等叶证书通常为 1 年，控制面证书到期前必须续期。可以使用 `kubeadm certs check-expiration` 查看所有证书的到期时间，使用 `kubeadm certs renew all` 续期控制面与管理证书；续期后需要重启控制面静态 Pod 让新证书生效，例如临时移出并移回 `/etc/kubernetes/manifests` 下对应清单或停止对应容器由 kubelet 重建。`/root/.kube/config` 与 `/etc/kubernetes/*.conf` 会被命令同步更新，但本项目另外复制的宿主机 `/root/kubeconfig`、本地工作目录中的 `config/k8s-admin-local.conf` 等文件不会自动刷新，需要重新生成或同步，否则外部访问可能因证书过期而失败。ServiceAccount 签名密钥 `sa.key` 与 `sa.pub` 的轮换会使已签发 Token 失效，属于高风险操作，应先把 Dashboard 的 `admin-user` Token 与外部集群登记凭据纳入更新计划；Pod 内投射的 ServiceAccount Token 由 kubelet 自动刷新，通常无需手工干预。建议把证书到期检查纳入例行巡检与监控告警，预留充足续期窗口。

## 25.7 节点维护、集群升级与开机自恢复

节点维护的标准动作是"封锁、驱逐、维护、恢复"。`kubectl cordon k8s-worker1` 把节点标记为不可调度，防止新 Pod 落到维护节点；`kubectl drain k8s-worker1 --ignore-daemonsets --delete-emptydir-data` 驱逐节点上的普通 Pod 并忽略 DaemonSet 管理的 Pod，其中 `--delete-emptydir-data` 会清理 emptyDir 数据，必须确认没有依赖本地临时数据的有状态负载。维护完成后执行 `kubectl uncordon k8s-worker1` 恢复调度，并检查节点状态与 Pod 分布。需要特别注意，hostPath 数据不会随 Pod 迁移，驱逐只改变调度位置；CloudOps 平台通过 `nodeSelector` 固定调度到 k8s-master 并容忍控制面污点，对 k8s-master 执行 drain 时平台 Pod 会被驱逐且因无其他满足条件的节点而保持 Pending，服务随之中断。因此控制面节点维护前应安排停机窗口并评估平台 Recreate 策略的单副本中断；Dashboard 与 metrics-server 也不应在 Pod 未恢复时继续执行破坏性操作。

集群升级应遵循"备份、阅读发布说明、逐节点、逐小版本"的原则。本项目通过阿里云 Kubernetes APT 源安装 v1.30 版本的 `kubelet`、`kubeadm` 与 `kubectl`，并在安装后立即执行 `apt-mark hold` 锁定版本，避免系统例行更新意外升级组件。升级前应完成 etcd 快照、证书与清单备份，必要时通过 OpenStack 对控制面虚机做快照以便快速回退，同时确认目标版本的 containerd 兼容性、Flannel/CoreDNS/metrics-server/Dashboard 等组件的兼容版本，并阅读 Kubernetes 发布说明中的废弃项与行为变更。升级控制面时，先解除 `kubeadm` 的 hold 并安装目标版本，执行 `kubeadm upgrade plan` 查看可升级版本，再执行 `kubeadm upgrade apply vX.Y.Z`；随后解除 `kubelet` 与 `kubectl` 的 hold，安装与目标控制面匹配的版本并重启 kubelet，最后重新 hold 住三个包。工作节点应逐台执行：先 drain，解除 hold 并升级 `kubeadm`，执行 `kubeadm upgrade node`，再升级 `kubelet` 与 `kubectl` 并重启 kubelet，确认节点 Ready 后 uncordon。升级只能逐个小版本推进，且 kubelet 版本不应高于 kube-apiserver；在单控制面环境下 `kubeadm upgrade apply` 期间 API 会短暂不可用，QEMU TCG 虚机执行升级也较慢，应预留足够的维护时间。

开机自恢复能力对这套"全栈运行在单台宿主机上"的实验环境尤为重要。宿主机重启后，依赖多项机制恢复：OpenStack 通过 `resume_guests_state_on_host_boot = True` 自动拉起虚机；端口映射记录在 `/etc/openstack-fip-nat.rules`，由 `ovs-provider.service` 开机重放 DNAT/SNAT 规则并拉起 br-ex 与 veth；`/etc/profile.d/k8s.sh` 与 `/root/.bashrc` 导出 `KUBECONFIG=/root/kubeconfig`；`/data` 的 bind mount 与 4 GB `/swapfile` 写入 `/etc/fstab`；Prometheus、Grafana、Alertmanager、CloudOps Agent 等以 systemd 服务启用开机自启。每次宿主机重启后应逐项核验：`systemctl status ovs-provider` 与 `iptables -t nat -S` 中的端口映射是否存在，`kubectl get nodes` 是否全部 Ready，`kubectl get pods -A` 中 etcd、apiserver、CoreDNS、Flannel、Dashboard、metrics-server 与 CloudOps 是否正常，监控目标是否恢复为 UP。如果发现虚机没有自动恢复，需要检查 Nova 配置是否生效以及虚机状态；如果端口映射丢失，应重新执行 `fip-nat.sh` 并确认规则已写入持久化文件。需要再次说明，这些恢复机制并未改变单点架构的本质，也不能替代备份与高可用建设。

## 25.8 故障排查与安全事件处置

故障排查应遵循"先确认范围、再定位层级、后验证修复"的顺序。Kubernetes 的故障往往跨越多个层次：宿主机网络映射、虚拟机状态、kubelet 与 containerd、控制面组件、CNI、CoreDNS、工作负载配置乃至平台自身，需要结合 `kubectl` 事件、节点状态、组件日志与平台监控逐层缩小范围。表 25-4 汇总了本项目最常见的故障现象、可能原因与处理要点。

表 25-4 常见故障排查清单

| 现象 | 可能原因 | 排查与处理要点 |
|---|---|---|
| 本地 16443 无法访问 API | 宿主机重启后端口映射丢失、k8s-master 虚机未启动、kube-apiserver 或 etcd 异常 | 检查 `ovs-provider.service` 与 nat 规则；虚机状态与 SSH；在 master 上查看 etcd、apiserver 静态 Pod 与 `journalctl -u kubelet` |
| 节点 NotReady | kubelet 或 containerd 停止、swap 未关闭、CNI Pod 异常、磁盘或内存压力 | 节点上执行 `systemctl status kubelet containerd`、`journalctl -u kubelet`、`crictl ps`；检查 `kubectl describe node` 压力条件 |
| Pod 处于 ImagePullBackOff | 镜像加速站不可用、containerd `config_path` 配置错误、DNS 解析失败、仓库鉴权失败 | 检查 `/etc/containerd/certs.d` 与 `sandbox` 配置，`crictl pull` 测试拉取，确认 `/etc/systemd/resolved.conf.d` 的 DNS 与网络可达性 |
| Pod CrashLoopBackOff 或启动失败 | 应用配置错误、依赖服务不可达、资源不足、healthProbe 失败 | 查看 `kubectl logs` 与 `kubectl describe pod` 事件；检查 requests/limits、环境变量与配置挂载 |
| 集群内 DNS 解析异常 | CoreDNS Pod 异常、kube-proxy 规则异常、Service CIDR 冲突 | 检查 `kubectl -n kube-system get pods -l k8s-app=kube-dns`、CoreDNS 日志与 Service 状态，核对 Pod/Service CIDR |
| NodePort 服务无法访问 | 宿主机映射未配置、防火墙或 ACL 阻断、Pod 未就绪、Service 选择器不匹配 | 在节点本地测试 NodePort，再测试宿主机映射；核对 Service endpoints 与 Pod 标签；检查 iptables 与主机网络 |
| CloudOps 平台异常或数据缺失 | 平台 Pod 未调度、hostPath 目录权限或内容异常、配置中心密钥错误、依赖服务不可达 | 检查 `kubectl -n cloudops get pods` 与日志；核对 `/opt/cloudops/app`、`/opt/cloudops/data` 与探针路径；确认配置与依赖地址 |
| etcd 异常或控制面写入失败 | etcd 数据目录损坏、`/var` 磁盘空间耗尽、证书过期、单成员故障 | 查看 etcd 日志与磁盘空间，检查 `kubeadm certs check-expiration`；从快照恢复前先完整备份现状 |

日常排查可以准备一组高频命令，分别覆盖控制面健康、节点与 Pod、组件日志与网络规则。下例中的命令均应在确认对应节点或 Pod 存在后执行。

```bash
# 控制面与节点健康
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl get --raw='/readyz?verbose'
kubectl -n kubernetes-dashboard get pods,svc
kubectl -n cloudops get pods,deploy,svc
kubectl top nodes

# 节点与组件日志（在 k8s-master 或对应 worker 执行）
systemctl status kubelet containerd
journalctl -u kubelet -n 100 --no-pager
crictl ps -a | head -30
crictl images | head -30
kubectl -n kube-system logs -l component=etcd --tail=50
```

安全事件的处置与普通故障不同，首要目标是止损与保留证据，其次才是恢复。发现可疑访问、异常 Pod、特权容器、未知 ServiceAccount 或异常镜像拉取时，应先在网络层限制受影响节点或管理端口的访问，必要时封锁节点并保留现场；然后保存 etcd 快照、kube-apiserver 与 kubelet 日志、平台审计日志以及相关 Pod 清单与镜像摘要，避免直接清理导致证据丢失；接着评估影响范围，重点检查现有 RoleBinding/ClusterRoleBinding、新增的 Secret 与 ServiceAccount、hostPath 或特权 Pod、CronJob 与 DaemonSet、对外 NodePort 以及外部集群登记记录；随后执行凭据轮换，包括重建 Dashboard 的 `admin-user` 或移除其绑定、轮换 CloudOps 平台的环境变量口令与数据库口令、重新签发证书、更新外部集群 Token，必要时吊销可疑节点证书；如果控制面数据被破坏或篡改，应使用经过校验的快照恢复到独立环境验证后再回切。处置完成后应形成事件报告，明确根因、影响、处置过程与改进项，并把缺失的监控与审计项转化为后续加固任务。需要认识到，本项目平台审计日志存储在应用数据库中，拥有数据库权限的人可能修改记录，且无法覆盖直接针对 API Server 的调用，因此它只能作为辅助证据，不能替代集群级审计与外部日志汇聚。

## 25.9 加固基线与运维规范

安全加固不应追求一次性到位，而应按风险优先级分阶段推进：先处理凭据暴露与权限过大这类高风险问题，再补齐备份与证书管理，最后引入准入策略、网络隔离与供应链验证等结构性改造。表 25-5 给出了面向本项目的 K8s 加固基线，左列是当前实验环境的现状，右列是面向共享或生产环境的建议目标，便于读者对照评估差距。

表 25-5 本项目 K8s 加固基线对照

| 领域 | 当前实验环境 | 面向生产的建议 |
|---|---|---|
| API 与管理入口 | 16443、30443、30888、30080 经宿主机端口映射暴露，多为 HTTP 或自签名证书 | 管理入口收敛到堡垒机或 VPN，统一 HTTPS 反向代理，关闭不必要的 NodePort 与测试应用 |
| 认证与授权 | `admin-user` 与 `cloudops` 绑定 `cluster-admin`，Dashboard Token 有效期 8760 小时 | 为平台拆分最小权限 ClusterRole/RoleBinding，Dashboard 改用最小权限账号或 OIDC，缩短并轮换 Token |
| 凭据与 Secret | 清单、数据库、Token 文件存在明文凭据，配置中心仅做展示脱敏 | 使用 Secret 或外部密钥管理，启用 etcd 静态加密，限制 Secret 读取并定期轮换，清理仓库历史凭据 |
| Pod 安全 | 平台容器无 `securityContext` 且以 root 运行，hostPath 挂载，命名空间无 PSA 标签 | 平台改非 root、非特权、只读根文件系统，迁出 hostPath，为业务命名空间启用 baseline/restricted |
| 网络隔离 | Flannel 不执行 NetworkPolicy，Pod 间默认互通，Neutron 使用 NoopFirewallDriver | 替换为支持策略的 CNI，配置默认拒绝策略并放行必要流量，启用云安全组与主机防火墙 |
| 镜像供应链 | 依赖公共镜像仓库与第三方加速站，镜像标签浮动 | 使用内部镜像仓库并固定摘要，扫描漏洞并校验签名，准入控制限制镜像来源 |
| 备份与证书 | 具备 etcd 快照命令基础，但缺少自动化、异地副本与定期恢复演练 | 定时快照并异地保存，备份证书与平台数据，定期恢复演练，证书到期监控与到期前续期 |
| 运维规范 | 升级依赖手动步骤与 `apt-mark hold`，宿主机重启依赖开机脚本恢复 | 建立变更窗口、升级前备份与回退预案，定期巡检节点、磁盘、证书与组件版本，固化操作手册 |

运维规范的核心是"变更可控、状态可查、故障可回退"。任何影响控制面、存储或网络配置的变更，都应先在实验环境验证，再记录操作步骤、影响范围与回退方法，并避开业务高峰执行；变更前至少完成 etcd 快照与关键数据备份，变更后按核验清单确认节点、控制面、DNS、监控与平台状态。日常巡检应覆盖节点 Ready 状态与资源压力、`/var` 与根分区磁盘使用率、etcd 数据库大小与快照时间、证书剩余有效期、Pod 重启次数、镜像拉取失败事件以及 Token 文件权限。平台侧可结合第 21 至 24 章介绍的存储、事件、可视化与多集群能力，把容量趋势、Warning 事件、节点指标与外部集群连接状态纳入统一视图。规范的备份与严格的权限控制相辅相成，共同构成集群长期稳定运行的基础。

## 本章小结

本章围绕 Kubernetes 的安全与运维实践，从 4C 安全模型出发梳理了认证、授权、准入、Secret、Pod 安全、网络隔离与镜像供应链等安全机制，并结合本项目单控制面、OpenStack 虚机节点与 CloudOps 平台的部署进行了分析。认证授权方面，kubeadm 生成的 kubeconfig、Dashboard 的 `admin-user` 与 CloudOps 的 `cloudops` ServiceAccount 均具备管理员级能力，凭据泄露影响巨大，而 metrics-server 的最小权限绑定展示了权限拆分的可行方向。敏感信息保护方面，Secret 只是编码而非加密，平台清单中的明文环境变量、`k8s_clusters` 表中的 Token、kubeconfig 与长期有效 Token 都需要优先治理。运行时与准入方面，安全上下文、Pod Security Admission、LimitRange/ResourceQuota 与 NetworkPolicy 从不同角度提供约束，其中 Flannel 不执行 NetworkPolicy 需特别注意。运维方面，etcd 快照与恢复演练、证书轮换、节点 cordon/drain/uncordon、逐小版本升级与开机自恢复核验构成可靠性的基本动作。最后给出了故障排查清单、安全事件处置步骤与分层加固基线，强调安全与运维需要持续治理并定期演练。

## 思考与实践

1. 为什么说 kubeconfig 中内嵌的客户端证书等同于集群管理员口令？请结合本项目 `/root/kubeconfig`、`config/k8s-admin-local.conf` 与 Dashboard Token 的存放方式，设计一套凭据清点与轮换方案。
2. `cloudops` ServiceAccount 当前绑定 `cluster-admin`。请根据 CloudOps 后端用到的 Kubernetes 资源接口，尝试拆分出集群级只读权限与命名空间级写权限，并说明拆分过程中最容易遗漏或产生副作用的接口有哪些。
3. 假设需要为普通业务命名空间启用 Pod Security Admission 的 `restricted` 级别，当前 CloudOps 平台清单会遇到哪些阻碍？请给出改造清单，并说明是否应为平台保留例外命名空间及理由。
4. 本项目集群安装 Flannel 后创建 NetworkPolicy 并不会真正阻断流量。请解释原因，并设计一次从 Flannel 迁移到支持 NetworkPolicy 的 CNI 的验证步骤，包括需要提前梳理的必要流量。
5. 请按照 25.6 节给出的命令完成一次 etcd 快照备份，并在测试环境演练恢复流程。恢复后至少验证哪些资源对象与证书文件，如何确认恢复的是预期时间点的数据？
6. 结合表 25-5，从"高风险优先"的角度为本项目制定一个分三阶段的加固计划，说明每个阶段的目标、验证方式以及可能引入的业务中断风险。
