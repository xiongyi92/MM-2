# 第 15 章 OpenStack 安全加固与运维治理

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

前十四章从部署、组件原理、数据面、入口与排障的角度完整构建了一个单机 All-in-One 的 OpenStack 环境。到这个阶段，平台已经"能用"，但距离"可长期、可信地使用"仍有明显差距：管理接口以明文 HTTP 暴露、防火墙处于关闭状态、安全组驱动是空实现、默认口令与占位口令分散在多个配置文件、备份仅覆盖部分数据、版本与容量缺乏治理机制。这些问题在实验环境中可以接受，但一旦承载真实业务或作为生产原型参考，就必须被识别、评估并有计划地处理。

本章的主题不是"给出一套空中楼阁的完美方案"，而是基于本项目的真实状态，区分"现状是什么""风险有多大""在既有架构下可以做什么""生产环境还应该补什么"。为此，本章先做威胁建模与现状评估，再依次讨论身份与最小权限、网络暴露面与防火墙、传输层加密、镜像与实例安全、安全组与租户隔离、审计与日志合规、备份恢复与业务连续性，最后落到容量、版本与治理机制，并给出一份分阶段的生产化加固清单。

**学习目标**

1. 能够识别本环境的关键资产、信任边界与主要威胁，理解"单机无 HA""管理网与业务网同址""默认口令与明文传输"带来的具体风险。
2. 掌握 Keystone 用户、角色、项目、服务账号与策略的最小权限实践，能够设计口令策略与 Fernet 密钥轮换流程。
3. 掌握端口暴露面的梳理方法，理解 `firewalld` 关闭与 `SELinux` permissive 现状的风险，能够给出基于来源网段的访问控制方案。
4. 理解在明文 HTTP 基础上引入 TLS 的可行路径，包括反向代理终止、端点重注册、Cookie 安全属性与 noVNC 的保护。
5. 掌握镜像校验、密钥注入、元数据保护与实例隔离的要点，能够说明 `NoopFirewallDriver` 缺口的真实影响与补偿措施。
6. 能够设计审计、备份与容量版本治理方案，并把加固项按短期、中期、长期排定优先级。

**关键词**：威胁建模；最小权限；Keystone；Fernet 密钥；端口暴露面；TLS；安全组；NoopFirewallDriver；审计日志；备份恢复；容量与版本治理

## 15.1 安全现状评估与威胁模型

### 15.1.1 关键资产与信任边界

讨论加固之前必须先回答"保护什么"。本环境的关键资产可以归为五类：第一类是**身份与凭据**，包括 Keystone 中的用户、项目、角色、服务账号、`/etc/keystone/fernet-keys` 下的令牌加密密钥、`/root/admin-openrc`、各服务的 `transport_url` 与数据库口令、`/etc/openstack-exporter/clouds.yaml`、CloudOps 的管理员口令与会话、主机 Agent 的访问令牌。第二类是**管理与数据平面**，包括各个 OpenStack API 端口、RabbitMQ 管理页面、MariaDB、Memcached、OVSDB、Prometheus 与 Grafana、CloudOps 与 Kubernetes API。第三类是**运行数据**，包括 Glance 镜像、Nova 实例磁盘与快照、CloudOps 的 SQLite 数据库与备份文件。第四类是**平台配置与日志**，包括 `/etc/nova`、`/etc/neutron`、`/etc/httpd` 等配置目录与 `/var/log` 中的审计痕迹。第五类是**可用性本身**，本环境单机承载所有控制面与计算面，任何一次误操作或资源耗尽都可能导致整个平台不可用。

信任边界方面，本环境可以划分为四个区域：宿主机上的管理区（`192.168.43.0/24`，OpenStack 管理网与 API 所在）、外部网络区（`192.168.100.0/24`，由 `br-ex`/`veth-host` 承载的 provider 网络与浮动 IP）、租户网络区（`10.0.0.0/24`，VXLAN 承载的自服务网络）以及运行在 OpenStack 之上的 Kubernetes 与 CloudOps 工作负载区（`k8s-master`、`k8s-worker1`、`k8s-worker2` 三台实例与其上的 Pod）。边界之间并非完全隔离：外部网络经 `veth-host`、`br-ex` 与 `br-int` 直通租户网络；CloudOps 运行在租户网内的 Kubernetes 上，却通过浮动 IP 对外暴露 `30888`，同时又要访问宿主机的 Keystone、Prometheus、Agent 与 Kubernetes API；主机 Agent 以 HTTP 方式暴露在管理网 `9199` 端口。理解这些跨边界连接是后续逐项加固的前提。

```text
                       ┌────────────────────────────────────────────┐
                       │  运维/管理终端（受信管理网段）             │
                       └───────────────┬────────────────────────────┘
                                       │ 访问 80 / 5000 / 8774 / 9696 / 6080
                                       │ 9090 / 3000 / 9180 / 9199 / 30888
┌──────────────────────────────────────▼───────────────────────────────────────┐
│                    宿主机 192.168.43.5（管理区，firewalld 关闭）             │
│   OpenStack API（HTTP，明文）  │  MariaDB 3306 / RabbitMQ 5672、15672 /      │
│   Memcached 11211               │  OVSDB 127.0.0.1:6640                       │
│   ──────────────────────────────────────────────────────────────────────      │
│   信任边界 B：br-ex / veth-host（192.168.100.1/24）+ fip-nat（DNAT/SNAT）     │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ 浮动 IP 192.168.100.150 / .101-.103
                                       │ 端口映射 2222、2223-2225、30888
┌──────────────────────────────────────▼───────────────────────────────────────┐
│   外部网络区 192.168.100.0/24（--share --external，池 .100-.200）             │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ qrouter 命名空间（NAT、浮动 IP）
┌──────────────────────────────────────▼───────────────────────────────────────┐
│   租户网络区 10.0.0.0/24（VXLAN，NoopFirewallDriver：安全组规则未下发）      │
│   test-vm（admin 项目，10.0.0.89）│ k8s-master/.101、worker1/.102、worker2/.103 │
│   └─ k8s-master 上的 CloudOps Pod、Dashboard:30443、Web:30080                 │
└──────────────────────────────────────────────────────────────────────────────┘
```

*图 15-1 本环境的安全域与信任边界（ASCII 示意）*

### 15.1.2 现状风险清单

把资产、边界与当前配置对照，可以得到一份真实的风险清单。需要强调的是，下表所述"现状"是项目的客观状态，而不是疏漏；在单机实验环境中，这些取舍换来了部署复杂度的大幅降低，但它们在生产化时必须被逐一处理。

| 风险项 | 现状 | 可能影响 | 加固方向 |
|---|---|---|---|
| 明文管理面 | 所有端点均为 `http://192.168.43.5:<port>`，Horizon 也是 HTTP | 口令、Token 与操作内容可被同网段嗅探 | 引入 TLS 终止（反向代理或 httpd `mod_ssl`），重注册 HTTPS 端点 |
| 防火墙关闭 | `firewalld` 已禁用，依赖 iptables 与 OVS 规则 | 任意可达主机都能访问 3306、5672、11211、15672、9199 等端口 | 启用主机防火墙或 nftables 白名单，只放行受信来源 |
| SELinux 宽松 | `SELinux` 为 permissive | 进程越权行为不被阻断，仅记录 | 生产改为 enforcing 并逐项排错 |
| 安全组空实现 | `NoopFirewallDriver`（`nova.conf` 与 Neutron 配置） | 租户网络内实例间无端口级隔离，安全组规则不生效 | 切换 OVS firewall driver 或接受风险并以网络分段补偿 |
| 默认与占位口令 | 初始化脚本使用统一占位口令，CloudOps 初始管理员口令写在配置中 | 弱口令或泄露后可获取管理员权限 | 首次登录强制修改，按服务拆分口令，禁止写入版本库 |
| RabbitMQ 管理页 | 管理插件监听 15672，CloudOps 以管理用户读取与操作队列 | 管理凭据泄露可读取全部队列并可创建/清空队列 | 限制来源、独立只读账号、定期轮换 |
| Memcached 无认证 | 监听 `127.0.0.1` 与 `192.168.43.5`，无 SASL | 同网段可读写缓存，会话与 Token 缓存存在被污染风险 | 收紧监听地址或用防火墙限制来源 |
| 单点无 HA | 控制面、数据库、消息队列、计算节点全在一台虚拟机 | 宿主故障即平台整体中断，备份是唯一恢复手段 | 备份验证 + 恢复演练；生产采用多节点与主备 |
| 备份不完整 | 数据库与平台数据有备份，但配置、Fernet 密钥、镜像、实例磁盘缺少统一策略 | 丢失 Fernet 密钥将导致全部 Token 失效；配置丢失难以重建 | 制定全量备份清单与周期，异地保存并演练恢复 |
| 版本与容量 | Antelope 系列 RPM、4 vCPU/15 GB/30 GB 单机，靠超卖比调度 | 版本停止维护后无安全补丁；资源耗尽将引发连锁故障 | 建立版本清单与升级评估，容量告警与扩容预案 |

### 15.1.3 威胁场景推演

为了使加固有针对性，可以推演三条典型攻击路径。**路径一：从租户实例到控制面。** 攻击者取得实例登录权限后，可尝试访问元数据服务获取信息（本项目以 `metadata-agent` 提供元数据，若 `metadata_proxy_shared_secret` 与管理网可达性未加限制，实例内任意进程都能访问），也可扫描管理网 `192.168.43.5` 上开放的 3306、5672、15672、11211、9199 等端口；由于外部网络经 `veth-host` 与 `br-ex` 可访问宿主机管理地址、租户网络经 `qrouter` 也能路由到外部网络，且防火墙关闭，这条路径是必须封堵的重点。

**路径二：从运维终端到平台。** 运维终端的浏览器会话或 SSH 私钥一旦泄露，攻击者可以直接使用 Horizon 或 CLI 以管理员身份操作；由于管理面是 HTTP，同网段的主机可以通过 ARP 欺骗或流量镜像获取管理员口令与 Token。**路径三：从平台组件到宿主机。** 组件以 root 或服务用户运行，若配置或日志目录权限过宽，攻击者可写入配置、篡改日志或替换镜像；`/data` 承载镜像与实例磁盘，权限不当也可能导致实例间数据泄露。三条路径对应网络访问控制、身份与传输保护、最小权限与审计三类加固，本章后续各节即按此展开。

## 15.2 最小权限与身份加固

### 15.2.1 Keystone 中的身份模型与最小权限

Keystone 的身份模型由域（Domain）、项目（Project）、用户（User）、角色（Role）与服务（Service）构成。本项目使用默认域 `Default`，为每个服务注册了独立的服务账号（如 `nova`、`neutron`、`glance`、`placement`）与 `service` 项目、`admin` 角色，管理用户 `admin` 属于 `admin` 项目，Horizon 的 `DEFAULT_ROLE` 为 `member`。这一结构本身符合最小权限的基本形态：各服务用自己的账号认证，而不是共用 `admin`；租户用户加入项目并获得 `member` 角色。但在实践中还有三点需要加强。

第一，**管理员账号的收敛**。`admin` 不应作为日常操作账号，应创建独立的运维账号并按需授予 `admin` 或自定义角色，做到"操作可追溯到人"；应急场景才使用 `admin`，并在使用后通过 CloudOps 审计与 Keystone 日志复核。第二，**服务账号隔离**。不要把同一个服务账号同时授予多个服务使用，也不要把服务账号加入无关项目；服务账号的口令应与 `admin` 口令不同，且仅保存在权限为 `640` 的配置文件中。第三，**策略覆盖**。Antelope 系列的策略默认值内置于代码，若需要收紧（例如禁止普通用户创建外部网络、限制项目创建、限制删除服务），应通过各服务的 `policy.yaml` 覆盖默认规则，并在变更前导出原有策略、在测试项目上验证，避免策略写错导致管理面自锁。

```bash
# 只读盘点身份模型（source /root/admin-openrc 后执行）
openstack domain list
openstack project list -f value -c Name -c Enabled
openstack user list -f value -c Name -c Enabled -c Domain
openstack role list -f value -c Name
openstack role assignment list --names --project admin | head -20
openstack service list
openstack endpoint list -f value -c "Service Name" -c "Interface" -c "Service Type" -c "URL"
```

### 15.2.2 口令策略与密钥轮换

口令是本环境最集中的风险点。项目为了部署可复现，在脚本中以占位口令统一初始化各服务，这必然导致"一个口令泄露即全盘失守"。生产化时应遵循以下原则：其一，**按服务拆分口令**。数据库口令、RabbitMQ 用户口令、Keystone 各服务账号口令、Horizon 管理员口令、CloudOps 管理员口令、Agent 令牌应彼此独立，长度不少于 16 位并包含大小写字母、数字与符号；其二，**不出现在仓库与日志中**。口令只以占位符形式出现在文档中，真实值保存在受控的密钥管理系统或至少是权限 `600` 的文件中；部署脚本不应把口令打印到标准输出，日志文件权限应受限；其三，**定期轮换与离岗回收**。管理员口令建议按季度或事件驱动轮换，服务口令按半年或组件升级时轮换，任何人离职或协作结束时立即回收账号与令牌。轮换时必须按依赖顺序执行：先改数据库与消息队列口令并同步各服务配置，再改 Keystone 服务账号口令，最后改 `admin` 与业务用户口令，每步都要验证认证可用后再继续。

Fernet 密钥是 Keystone 令牌体系的核心：`/etc/keystone/fernet-keys` 下保存了编号从 0 开始的密钥文件，其中编号最大的用于签发新令牌，编号较低但非 `0` 的用于校验，编号为 `0` 的是"暂存密钥"，用于平滑轮换。由于本环境启用了 Fernet Token 机制，**这些密钥必须与数据库同等重要地备份**；一旦密钥丢失，所有已签发 Token 立即失效，虽然用户可重新登录，但服务间凭据与自动化脚本也需要重建。轮换可用 `keystone-manage fernet_rotate` 完成，轮换后应先验证 `openstack token issue` 正常，再观察一段时间确认无异常，最后才允许清理旧密钥。不要直接删除 `fernet-keys` 下的文件，也不要在多节点间让密钥不同步，否则会出现"同一 Token 在 A 节点有效、在 B 节点 401"的诡异现象。

| 凭据对象 | 存放位置（示例） | 建议权限 | 轮换周期 | 备注 |
|---|---|---|---|---|
| 管理员口令（CLI） | `/root/admin-openrc` | `600` 仅 root | 季度或事件驱动 | 文档与脚本中仅保留占位符 |
| 服务账号口令 | `/etc/nova/nova.conf` 等的 `[keystone_authtoken]` | `640` 属主服务用户 | 半年或升级时 | 按服务拆分，不复用 |
| 数据库口令 | `/etc/my.cnf.d/openstack.cnf`、各服务配置 | `640` 属主服务用户 | 半年或升级时 | 区分 root 与各服务库账号（如启用） |
| RabbitMQ 口令 | `transport_url` 与 CloudOps 环境变量 | `640` | 半年 | 管理页使用独立只读账号更佳 |
| Fernet 密钥 | `/etc/keystone/fernet-keys/` | 目录 `700`，文件 `600` | 按需轮换 | 必须纳入备份 |
| clouds.yaml（exporter） | `/etc/openstack-exporter/clouds.yaml` | `640` `root:prometheus` | 跟随管理员口令 | 权限过宽会导致 exporter 启动失败或泄露 |
| 主机 Agent 令牌 | Agent 配置与 CloudOps 环境变量 | `600` / K8s Secret | 季度 | 由占位口令替换为随机强口令 |
| CloudOps 初始管理员 | 平台配置文件 / 环境变量 | 不落盘明文更佳 | 首次登录即改 | 部署后强制修改，避免沿用默认值 |

## 15.3 网络暴露面与防火墙

### 15.3.1 端口暴露面盘点

本环境的端口可以按"必须对谁开放"分为三档。**必须对所有终端开放**的只有 Horizon 的 `80`（若启用 TLS 则为 `443`）；**只应对运维网段与受信主机开放**的包括 Keystone `5000`、Nova API `8774`、Nova 元数据 `8775`、Placement `8778`、Glance `9292`、Neutron `9696`、noVNC `6080`、Prometheus `9090`、Alertmanager `9093`、Grafana `3000`、各 exporter 的 `9100/9115/9180`、CloudOps `30888`、Kubernetes API `6443`（或映射端口 `16443`）、Dashboard `30443` 与 Web NodePort `30080`、SSH `22` 与实例 SSH 映射 `2222–2225`；**只应对本机开放**的包括 MariaDB `3306`（虽然当前绑定在管理网地址，供各服务连接）、RabbitMQ `5672`、OVSDB `6640`、Memcached `11211` 与 `9199` 的主机 Agent 接口。RabbitMQ 管理页面 `15672` 与 MariaDB `3306` 是最容易被外部访问的"高价值端口"，Agent 的 `9199` 则因为以 HTTP 暴露且带固定令牌，最容易被低估。

| 端口 | 服务 | 当前暴露范围 | 建议暴露范围 |
|---|---|---|---|
| 80（建议 443） | Horizon | 所有可达主机 | 运维网段与受信终端 |
| 5000 / 8774 / 8778 / 9292 / 9696 | Keystone / Nova / Placement / Glance / Neutron | 管理网与可达网段 | 仅控制节点、运维网段与受信集成方 |
| 8775 | Nova 元数据代理 | 管理网 | 仅计算节点与 `metadata-agent` |
| 6080 | noVNC | 管理网与可达网段 | 运维网段；启用 TLS 后走 `https` |
| 3306 | MariaDB | 管理网（`bind-address`） | 仅宿主机控制面服务（回环或管理网白名单） |
| 5672 / 15672 | RabbitMQ / 管理页 | 管理网 | 5672 仅控制面服务；15672 仅运维网段或关闭 |
| 11211 | Memcached | `127.0.0.1` 与管理网 | 仅回环（如无跨机需求） |
| 6640 | OVSDB | `127.0.0.1` | 保持仅本机 |
| 9090 / 9093 / 3000 / 9100 / 9115 / 9180 | 监控栈 | 管理网 | 仅运维网段；Grafana 与 Prometheus 增加认证与 TLS |
| 9199 | 主机 Agent | 管理网 | 仅 CloudOps 所在主机（配合令牌与网络白名单） |
| 22 / 2222–2225 | SSH 与实例映射 | 管理网 / 外部网 | 仅运维跳板机；实例侧使用密钥登录 |
| 30888 / 30080 / 30443 / 6443（16443） | CloudOps / Web / Dashboard / K8s API | 外部网经浮动 IP | 仅按业务需要开放，Dashboard 与 K8s API 不应暴露公网 |

### 15.3.2 从"关闭防火墙"到"白名单放行"

项目部署时禁用了 `firewalld`，原因很直接：Neutron、OVS、fip-nat 与 Docker/Kubernetes 都会操作 iptables/nftables，与 firewalld 的默认区域规则叠加极易出现"规则互相覆盖""浮动 IP 不通""容器网络异常"等难排故障；在实验环境中，关闭防火墙是最省事的取舍。但生产环境不能停在这一点，推荐做法是"先梳理、后收紧、分阶段替换"：梳理阶段用 `ss -lntp` 导出全部监听端口与进程，结合上表确定每个端口的合法来源网段；收紧阶段优先在宿主机上增加明确的 `INPUT` 白名单规则（只允许管理网段访问管理端口、只允许特定主机访问 3306/5672/9199），并把这些规则持久化且可回退；替换阶段再考虑启用 `firewalld` 或纯 nftables，同时把 Neutron、fip-nat 与容器网络的规则纳入统一管理，避免双重规则打架。无论采用哪种方案，都要特别保护 `fip-nat` 写入的 `PREROUTING`/`OUTPUT`/`POSTROUTING` 规则，避免加固时误删导致外部网络与浮动 IP 中断。

```bash
# 盘点暴露面（只读）
ss -lntp | awk '{print $4, $6}' | sort -u
firewall-cmd --state 2>/dev/null || echo "firewalld not running"
getenforce
iptables -S INPUT | head -30
iptables -t nat -S | grep -E '192\.168\.100|openstack' | head -30

# 示例：以白名单方式保护高风险端口（占位网段，按实际调整；先保存备份）
iptables-save > /root/iptables.bak.$(date +%F-%H%M%S)
# 仅允许管理网段与指定主机访问 MariaDB / RabbitMQ 管理页 / 主机 Agent
# （演示思路：在实际环境中应写入独立的链并通过 systemd 单元或 iptables-services 持久化）
# iptables -A INPUT -p tcp -m multiport --dports 3306,15672,9199 -s 192.168.43.0/24 -j ACCEPT
# iptables -A INPUT -p tcp -m multiport --dports 3306,15672,9199 -j DROP
```

需要提醒的是，直接在生产上"边跑边加 DROP"风险很高：一条错误的规则可能立刻切断运维 SSH 或控制面通信。稳妥的做法是借助 `systemd-run` 或计划任务设置"回滚定时器"（例如 10 分钟后自动恢复备份规则），在窗口内完成验证后再取消回滚；同时优先从"限制高价值端口"入手，而不是先做全量默认拒绝。对于云内的 Kubernetes 与 CloudOps，还应结合安全组（在 OpenStack 侧或 Kubernetes NetworkPolicy 侧）实现工作负载级隔离，而不是只依赖主机防火墙。

## 15.4 TLS 与传输安全

### 15.4.1 明文传输的具体风险

本环境所有端点均以 HTTP 提供，包括 `http://192.168.43.5:5000/v3`、`http://192.168.43.5:8774/v2.1`、`http://192.168.43.5:9292`、`http://192.168.43.5:9696`、`http://192.168.43.5:6080/vnc_auto.html` 与 Horizon 的 80 端口；RabbitMQ 的 5672 与 MariaDB 的 3306 同样未启用 TLS。风险有三层：第一层是凭据泄露，Keystone 的密码认证请求体、Horizon 的会话 Cookie 与 CSRF Token、CloudOps 的 Bearer Token 都以明文经过网络；第二层是数据篡改与中间人，攻击者可在同网段伪造响应或注入脚本；第三层是完整性无法保证，例如镜像下载（计算节点从 Glance 拉取镜像）若走明文 HTTP 且无校验，可能被替换。内部网络并不可信。

### 15.4.2 引入 TLS 的可行路径

在现有单节点架构上引入 TLS，最现实的做法是**在入口层终止 TLS**，内部仍走回环或管理网的 HTTP，但对外只暴露 HTTPS。可选方案有两种：其一，用 Nginx 或 httpd 作为反向代理，在 443 上终止 TLS 后转发到 Horizon 的 80、Keystone 的 5000 等；其二，直接为承载 Keystone/Glance/Placement 的 httpd 增加 `mod_ssl` 虚拟主机监听 443。无论哪种方案，都需要连带完成五件事：一是申请或生成证书，实验环境可用自签 CA 并导入受信存储，生产必须使用受信 CA 签发；二是重注册端点，把 `public`（乃至 `internal`）接口的 URL 改为 `https://`，保留 `admin` 接口仅内网可达；三是更新各服务配置文件中的 `auth_url`、`www_authenticate_uri` 与计算节点 `novncproxy_base_url` 等地址；四是调整安全属性，Horizon 当前为配合 HTTP 将 `SESSION_COOKIE_SECURE`、`CSRF_COOKIE_SECURE`、`CSRF_COOKIE_HTTPONLY` 设为 `False`，切换 HTTPS 后应把 Secure 相关项改为 `True`，并考虑设置 `SESSION_COOKIE_HTTPONLY` 与 `CSRF_COOKIE_HTTPONLY`；五是验证 noVNC 与会话，确认浏览器不再出现混合内容告警、控制台可正常打开、黑盒探测由 HTTP 改为 HTTPS 并相应调整 `valid_status_codes`。

```nginx
# 示例：Nginx 反向代理终止 TLS（本仓库未部署；仅作为生产化扩展方案）
server {
    listen 443 ssl;
    server_name cloud.example.internal;
    ssl_certificate     /etc/pki/tls/certs/cloud.crt;
    ssl_certificate_key /etc/pki/tls/private/cloud.key;
    ssl_protocols TLSv1.2 TLSv1.3;

    location /dashboard/ {
        proxy_pass http://127.0.0.1:80/;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 300s;
        client_max_body_size 0;          # 大镜像上传，对应 httpd 的 LimitRequestBody 0
    }
    location /v3/ {
        proxy_pass http://127.0.0.1:5000/v3/;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

上面的配置只是示意，真正的落地要连同端点重注册一起做：执行 `openstack endpoint set --interface public --url https://cloud.example.internal/v3 <endpoint-id>` 后，CLI 与各服务都需要信任该证书（系统 CA 存储或 `REQUESTS_CA_BUNDLE`），否则会出现证书校验失败。若短期内无法完成全链路 HTTPS，至少应先保护 Horizon 与 Keystone：在专用网络或 VPN 内访问管理面、禁止管理端口从不受信网段访问、运维会话走加密通道（如跳板机与 SSH 隧道），并给 CloudOps 前置 TLS 终止。要清醒认识到，**"内部网络"不等于"安全网络"**，只靠网络隔离而不做加密，仍然无法抵御同网段的嗅探与中间人。

### 15.4.3 Cookie、会话与令牌的保护

Horizon 的会话存储在 Memcached 中，会话 Cookie 仅保存会话标识，但由于当前 `SESSION_COOKIE_SECURE=False`，Cookie 可能通过明文 HTTP 传输；`CSRF_COOKIE_HTTPONLY=False` 是 Horizon 为兼容前端脚本的设计，短期内不要随意改动以免破坏页面功能，应在 HTTPS 就绪后按官方建议评估。Keystone 的 Token 有有效期，管理操作应尽量使用项目范围的 Token 而非域管理员范围的 Token，自动化脚本通过应用凭据（Application Credential）而非长期口令认证可以显著降低泄露风险。CloudOps 侧使用 Bearer Token，服务端在 SQLite 中保存会话并设 24 小时有效期，口令采用 PBKDF2-HMAC-SHA256 存储；应确保 `platform.yaml` 或环境变量中的初始管理员口令在首次部署后立即修改，并避免把会话令牌写入日志或前端本地存储之外的位置。对静态敏感数据还应加密备份，包括 `clouds.yaml`、`admin-openrc`、Fernet 密钥与 CloudOps 数据库文件。

## 15.5 镜像与实例安全

### 15.5.1 镜像供应链：来源、校验与最小化

镜像是实例的"根文件系统"，其安全性直接决定实例的安全性。本环境使用两类镜像：用于快速验证的 `cirros` 0.6.2（测试实例 `test-vm` 使用）与用于 K8s 节点的 `ubuntu-24.04-cloud` 云镜像。镜像安全应覆盖四个环节：**来源可信**，只从官方或内部受控镜像库下载，记录来源 URL、下载时间与哈希；**完整性校验**，下载后核对 `sha256sum` 与官方公布值，上传前用 `qemu-img info` 确认格式与虚拟大小，项目在拉取 Cirrus 镜像时因下载截断出现过"文件异常偏小"的情况，因此脚本加入了最小文件大小校验（小于 5 MB 判为失败），这正是供应链校验朴素而有效的形式；**最小化与加固**，生产镜像应关闭不需要的服务、禁止 root 口令登录、启用强制访问控制与主机防火墙、安装监控与日志代理，并统一进行漏洞扫描；**版本与生命周期**，记录每个镜像的版本与用途，淘汰过期镜像，避免 `killed` 或 `queued` 的废弃镜像长期占用 `/data`。镜像上传到 Glance 后，建议对关键镜像设置"受保护"（protected），防止被误删；删除镜像前确认没有被实例或卷引用。

| 环节 | 检查项 | 本项目做法 / 建议 |
|---|---|---|
| 来源 | 官方或受控源 | 记录下载 URL 与版本；K8s 节点固定使用 `ubuntu-24.04-cloud` |
| 完整性 | 哈希与大小 | 上传前 `sha256sum` 校验；下载脚本校验文件大小下限（5 MB） |
| 格式 | 与 `--disk-format` 一致 | 用 `qemu-img info` 确认 qcow2/raw，避免实例启动失败 |
| 最小化 | 关闭多余服务与端口 | 测试镜像与生产镜像分离；生产镜像做 CIS 基线加固 |
| 访问 | 登录方式 | 使用 SSH 密钥注入，禁用口令登录；禁止镜像内硬编码凭据 |
| 生命周期 | 版本与清理 | 定期清理 `killed`/废弃镜像；关键镜像设 protected |

### 15.5.2 实例登录、元数据与隔离

实例的访问控制有三条主线。第一是**登录方式**：应通过 Nova 的密钥对注入（`openstack keypair create` 并在创建实例时指定）或 cloud-init 的 `ssh_authorized_keys` 配置公钥，禁止在镜像中设置固定口令或允许 root 口令登录；自建的 `test-vm` 使用 cirros 默认凭据仅用于连通性验证，不应作为生产模板。第二是**元数据保护**：实例通过 `169.254.169.254` 访问元数据服务，元数据中包含实例 ID、主机名、网络信息与注入的公钥，在启用 `config-drive` 或云平台凭据注入时还可能包含敏感内容。本环境通过 `metadata-agent` 与 `nova-metadata` 提供元数据，`metadata_proxy_shared_secret` 需与 `nova.conf` 一致；生产环境应限制元数据中可暴露的信息，对敏感场景使用 `config-drive`（把配置作为只读磁盘注入，避免经由网络提供），并在网络层面限制实例对 `169.254.169.254` 的访问范围。第三是**实例隔离**：同一宿主机上的多个实例共享 CPU、内存与磁盘 IO，当前以 QEMU 纯软件模拟运行，不存在硬件虚拟化漏洞的利用面，但也意味着性能较低，需要控制并发与内存超卖；如需更强隔离，可考虑为敏感实例启用独立项目、独立网络甚至独立宿主机，并在生产环境恢复 KVM 硬件辅助虚拟化。

### 15.5.3 安全组缺口的真实影响与补偿

第 12 章已经指出：本项目在 `ml2_conf.ini` 与 `openvswitch_agent.ini` 中配置了 `NoopFirewallDriver`，同时 `nova.conf` 中使用 `nova.virt.firewall.NoopFirewallDriver`，这意味着用户创建的 Neutron 安全组规则不会下发到数据面。其真实影响是：**同一租户网络（`10.0.0.0/24`）内的实例彼此之间没有任何端口级访问控制**，只要二层可达且实例内服务在监听，就可以互相访问；从外部经浮动 IP 访问实例时，也完全依赖实例内防火墙而非安全组。缓解措施有三层：其一，在实例内启用主机防火墙（如 firewalld/ufw/nftables）并按最小端口开放，这是当前最直接的补偿；其二，通过网络分段减少同网段暴露，例如把验证实例与 K8s 节点放在同一或不同子网按需隔离，敏感工作负载使用独立项目与独立网络；其三，在恢复 OVS 防火墙驱动前，不把"已配置安全组"作为验收依据。若决定启用 OVS 防火墙驱动，需要确认内核支持 conntrack 与 ipset、OVS 与 `openvswitch-agent` 配置一致（`firewall_driver = neutron.agent.linux.openvswitch_firewall.firewall.OVSFirewallDriver`），并规划好逐条验证安全组规则与回滚方案，因为驱动切换会影响所有既有端口的流表。

## 15.6 安全组与租户隔离治理

### 15.6.1 从"网络可达"到"按需可达"

安全组是 Neutron 提供的分布式虚拟防火墙能力，语义上作用于端口，规则按方向（入站/出站）、协议、端口范围与远端（CIDR 或安全组）定义。本项目已在 Neutron 与 Nova 中预留了安全组相关配置：Horizon 的 `OPENSTACK_NEUTRON_NETWORK` 中开启了 `enable_quotas`、`enable_ipv6` 等能力项，Nova 侧也配置了 `use_neutron = True` 与 `firewall_driver = nova.virt.firewall.NoopFirewallDriver`，但由于底层数据面的驱动为空实现，安全组规则不会生效。治理的第一步是"口径统一"：在平台文档中明确标注"本环境安全组不生效，访问控制以实例内防火墙与网络分段为准"，避免租户或使用者依据界面上的规则产生误解；第二步是"按需可达"：在实例内以最小开放原则配置主机防火墙，只放行必要端口（例如 K8s 节点之间只放行必要的 API、kubelet、CNI 与 etcd 端口），关闭调试端口与管理端口对外暴露；第三步是"边界收敛"：外部网络虽然承担浮动 IP 与对外发布职责，但不应成为所有实例的默认出口，验证实例与 K8s 节点的对外访问应尽量走受控路径并记录用途。

### 15.6.2 租户、项目与工作空间的隔离

本环境在 OpenStack 侧使用项目（Project）作为资源与配额隔离单元：`admin` 项目承载管理类实例（如 `test-vm`），`mm-2` 项目承载三台 K8s 节点；每个项目拥有独立的实例、网络、路由与配额。租户隔离的层次可以这样理解：**二层隔离**由 VXLAN 提供，不同租户网络的 VNI 不同，广播域互不可见；**三层隔离**由 `qrouter` 命名空间提供，跨租户流量必须经过外部网络或经路由器显式连通；**配额隔离**限制每个项目可申请的实例数、vCPU、内存、浮动 IP 与安全组数量，防止单一项目耗尽宿主资源；**管理隔离**则由 Keystone 的角色绑定保证，项目成员只能看到本项目资源（除非被授予管理员角色）。在单机 All-in-One 中，这些隔离均由软件实现，物理层面并无区别，因此宿主机文件系统权限（`/var/lib/nova/instances` 与 `/data` 的属主与权限）同样是隔离的一部分，不能被忽略。

| 隔离维度 | 实现机制 | 现状 | 治理要点 |
|---|---|---|---|
| 二层网络 | VXLAN（`tenant_network_types = vxlan`，VNI 1–1000） | 租户网络 `10.0.0.0/24` 使用独立 VNI | 规划 VNI 段，避免冲突；跨项目共享网络需显式授权 |
| 三层路由 | `qrouter` 命名空间 + 外部网络 | 外部网关 `192.168.100.1` 经 `veth-host` 到 `br-ex` | 路由与浮动 IP 变更留痕；禁止随意添加静态路由 |
| 端口级访问 | 安全组（当前 `NoopFirewallDriver`） | 规则不生效，为已知缺口 | 以实例内防火墙补偿；生产切换 OVS 防火墙驱动 |
| 资源配额 | Nova/Neutron 项目配额 | 依赖默认配额，未做逐项调整 | 按项目设定配额并监控使用率，防止资源耗尽 |
| 身份与视图 | Keystone 角色 + Horizon 项目切换 | `member` 与 `admin` 角色，`MULTIDOMAIN=False` | 按人分配账号，避免共享 `admin`；必要时启用多域 |
| 平台侧多租户 | CloudOps 工作空间到项目到成员 | 内置四类角色并支持自定义角色 | 按团队划分工作空间，成员权限最小化并定期复核 |
| 数据面宿主机 | 文件系统权限与目录隔离 | 实例磁盘与镜像集中在 `/data` | 严格控制 `/data` 权限与备份访问，防止跨实例读取 |

CloudOps 侧的隔离模型与 OpenStack 项目互为补充：它以"工作空间—项目—成员"三层结构组织资源，内置四类角色（管理员、项目管理员、开发者、只读类角色，支持自定义角色），并在每个请求上做 RBAC 校验；审计日志记录 `ts`、`user`、`action`、`target`、`detail`，支持多维查询、统计与 CSV 导出。落地时应遵循"一人一账号、最小角色、定期复核"的原则：不要让多人共用 `admin`，不要在非必要情况下把成员提升为工作空间管理员，人员变动后及时在 CloudOps 与 Keystone 两侧同步回收权限。CloudOps 运行在 `k8s-master` 之上并通过主机路径挂载 `/opt/cloudops/app` 与 `/opt/cloudops/data`，其数据库与数据文件（SQLite 文件或 MariaDB）应与 OpenStack 数据库同等保护。

## 15.7 审计、日志与合规

### 15.7.1 审计信息的三个来源

合格的审计要能回答四个问题：谁、在什么时间、对什么资源、做了什么。本环境可以从三个来源拼出完整链路。第一是 **CloudOps 审计日志**：记录平台用户的登录、资源变更、部署与发布操作，字段为 `ts`、`user`、`action`、`target`、`detail`，支持关键字、级别、时间过滤与 CSV 导出，覆盖"通过云管平台进行的操作"。第二是 **Keystone 与各服务日志**：`/var/log/keystone/keystone.log` 记录认证与 Token 签发，`nova-api.log` 记录实例与卷操作，`neutron/server.log` 记录网络资源变更，`glance/api.log` 记录镜像操作；这些日志覆盖"通过 API/CLI 直接进行的操作"，是绕过 CloudOps 时的唯一痕迹。第三是**系统与入口日志**：`/var/log/httpd/openstack-dashboard-access_log` 记录 Web 访问来源与状态码，`/var/log/secure` 与 journald 记录 SSH 登录、`sudo` 使用与服务启停，`/var/log/messages` 记录 libvirt/QEMU 与内核事件。三者结合才能形成"入口到资源、从平台到主机"的闭环，缺一不可。

| 审计来源 | 覆盖范围 | 保留与导出 | 局限 |
|---|---|---|---|
| CloudOps `audit_logs` | 平台登录、资源变更、部署与配置操作 | SQLite 持久化；支持查询统计与 CSV 导出；随备份保留 | 仅覆盖经平台发起的操作，且发生在应用层 |
| Keystone / Nova / Neutron / Glance 日志 | API 调用、认证、资源状态变更 | 文件日志，受磁盘与轮转策略约束 | 文本非结构化，需按时间与关键字检索；默认 INFO 级别 |
| httpd 访问/错误日志 | Web 入口访问、413/401/500 等状态 | 文件日志，需定期归档 | 不含业务语义，只能说明"谁从哪来访问了什么 URL" |
| 系统日志（secure/messages/journald） | SSH、sudo、服务启停、内核与 libvirt | journald 默认可能不持久化 | 重启后可能丢失；需配置持久化或集中转发 |

### 15.7.2 日志的保护、留存与集中

审计日志面临两个矛盾：既要在故障与追责时可查，又不能被攻击者篡改或删除。围绕这个矛盾，治理要点有四。**一是保护**：`/var/log` 下的关键日志与 CloudOps 的 `audit_logs` 应限制写权限，运维人员仅保留读取；CloudOps 的 SQLite 文件与备份目录不得对普通用户可写；避免把日志文件权限设置为全局可写，也不要让日志目录与 Web 可写目录重叠。**二是留存**：Prometheus 指标保留 15 天，日志则取决于磁盘与轮转策略。在 30 GB 根分区的约束下，建议把审计相关日志按周归档压缩到 `/data/backup/logs/`，至少保留 90 天以满足常见追溯需求；CloudOps 的 `audit_logs` 应通过备份长期保留，而不是无限增长在运行库中。**三是集中**：单机环境的日志分散在多个文件与 journald 中，可启用 journald 持久化（`Storage=persistent` 并设置 `SystemMaxUse`），或将关键日志通过 `rsyslog` 转发到外部日志服务器；CloudOps 的日志中心已经把容器日志、平台审计、数据库日志与告警历史汇聚为统一视图，可作为集中查询的入口，但要注意容器日志与数据库日志是通过 API 与 Agent 实时拉取，并不构成长期存储。**四是时间一致**：审计依赖时间线对齐，本项目安装并启用了 `chronyd`，应通过 `chronyc tracking` 定期确认时钟同步，避免出现"平台审计、服务日志、告警时间相互错位"导致无法还原事件顺序。

## 15.8 备份、恢复与业务连续性

### 15.8.1 需要备份的对象清单

在本环境中，"备份"绝不只是备份数据库。一个可以完整重建平台的备份集应包含六类内容：**数据库**，即 MariaDB 中 `keystone`、`glance`、`placement`、`nova_api`、`nova`、`nova_cell0`、`neutron` 七个库，以及 CloudOps 使用 MariaDB 时的 `cloudops` 库；**配置**，即 `/etc/keystone`、`/etc/glance`、`/etc/nova`、`/etc/neutron`、`/etc/placement`、`/etc/httpd`、`/etc/openvswitch`、`/etc/my.cnf.d`、`/etc/rabbitmq`、`/etc/sysconfig`、`/etc/openstack-exporter`、`/etc/openstack-fip-nat.rules`、`/root/admin-openrc` 与 `/usr/local/sbin` 下的自建脚本；**密钥**，尤其是 `/etc/keystone/fernet-keys` 与任何用于 TLS 的证书私钥；**数据**，即 `/var/lib/glance/images`（实际位于 `/data`）与 `/var/lib/nova/instances`；**平台数据**，即 CloudOps 的 SQLite 数据库、`/opt/cloudops/data` 与配置；**元数据**，即软件包清单、`ovs-vsctl show`、`ip netns`、`iptables-save` 与应用版本清单。缺少任何一类，恢复时都会付出额外代价：没有 Fernet 密钥，所有 Token 与会话失效；没有 `/etc` 配置，只能重新初始化；没有镜像与实例磁盘，数据即丢失。

| 备份对象 | 位置 | 建议方式与频率 | 恢复要点 |
|---|---|---|---|
| OpenStack 数据库 | MariaDB 七库 | 每日 `mysqldump --single-transaction` 或物理备份；变更前额外备份 | 恢复后核对各服务 `db sync` 状态与版本一致性 |
| CloudOps 数据库 | SQLite 文件或 MariaDB `cloudops` 库 | 每日备份；保留多版本；清理策略（当前项目备份存放于宿主机 `/data/backup/`，无自动清理） | 恢复后验证登录、应用清单与审计记录 |
| 配置与脚本 | `/etc`、`/usr/local/sbin` | 每次变更后打包；版本化保存 | 与软件包版本匹配，先恢复配置再启动服务 |
| Fernet 密钥与证书私钥 | `/etc/keystone/fernet-keys` 等 | 与数据库同频次；加密存放，异地副本 | 权限恢复为 `600`/`700`，属主正确 |
| 镜像 | `/data/glance/images` | 可按需备份或从源重新上传（需记录校验与格式） | 核对镜像元数据与 UUID；`openstack image list` 对齐 |
| 实例磁盘 | `/data/nova/instances`（`/var/lib/nova/instances`） | 停机后复制或 `virsh snapshot-create-as` / 备份快照；关键实例单列策略 | 需与 `nova` 数据库中的实例记录一致，避免孤儿目录或缺盘 |
| 平台数据 | `/opt/cloudops/data`、`/opt/cloudops/app` | 与 CloudOps 数据库一同备份 | 恢复后重启 `cloudops-platform` Deployment 并检查 `/api/health` |

### 15.8.2 恢复流程与演练

恢复应遵循"先基础、后平台、再数据、最后入口"的顺序，并把每一步的验证条件写清楚。第一步，重建宿主机基础环境：操作系统与软件包版本对齐、`/data` 挂载与目录结构恢复、`firewalld` 与 `SELinux` 状态与备份时一致（否则会引入权限问题）、网络与 `veth-host`/`br-ex`、`ovs-provider.service` 就绪。第二步，恢复基础服务与数据库：启动 MariaDB、RabbitMQ、Memcached，导入数据库备份，恢复 Fernet 密钥并确认权限，恢复 `/etc` 配置后启动 Keystone、Glance、Placement、Nova、Neutron，用 `openstack token issue`、`openstack service list`、`openstack compute service list`、`openstack network agent list` 验证认证与控制面。第三步，恢复数据文件：镜像目录与实例目录放回 `/data`（或对应挂载点），实例磁盘需与数据库记录一致；若实例已不存在于数据库，应清理而不是直接放回，否则会形成"目录孤岛"；恢复完成后核对 `virsh list --all` 与 `openstack server list`。第四步，恢复入口与监控：Horizon 静态资源、httpd 配置、Prometheus/Alertmanager/Grafana、exporter 与 `clouds.yaml` 权限、CloudOps 与主机 Agent、`fip-nat` 规则与端口映射，最后用 `scripts/09-verify.sh` 与监控验证脚本做整体验收。**没有演练的备份等于没有备份**：建议每季度在隔离环境做一次恢复演练，记录耗时与失败点，并据此修正清单；同时检查备份文件本身是否可读、是否被截断，尤其要注意 CloudOps 的备份目录没有自动清理策略，既要防止磁盘被占满，也要防止误删最新备份。

## 15.9 容量、版本与治理机制

### 15.9.1 容量治理：在 4 vCPU / 15 GB 上做取舍

本环境的物理资源是 4 vCPU、15 GB 内存、30 GB 根分区，另挂载 `/data` 并配置 6 GB swap。由于无 KVM，QEMU 以纯软件模拟运行，单个实例的启动与运行开销明显高于硬件虚拟化；实际观察中，三台 2 vCPU/2 GB 的 K8s 节点（`k8s-master`、`k8s-worker1`、`k8s-worker2`）常驻内存合计约 12 GB，已接近物理内存上限，必须依赖 swap 与内存压缩维持。因此容量治理的关键不是"多开"，而是"可控超卖 + 明确上限 + 持续观测"：调度侧通过 `cpu_allocation_ratio=4.0`、`disk_allocation_ratio=3.0` 允许一定超卖，避免因 4 vCPU 判定无空闲而无法调度小规格实例；内存侧不建议大幅超卖，并在并发创建实例前评估剩余内存；磁盘侧关注 `/data` 与根分区的使用趋势，避免镜像与实例磁盘写满；观测侧以 `HostHighCpuLoad`、`HostMemoryLow`、`HostDiskSpaceLow` 与 `HostFilesystemReadOnly` 告警为准，结合 Grafana 的 `openstack-aio` 与 `Node Exporter Full` 仪表盘识别趋势。容量变更（新增实例、上传大镜像、部署新工作负载）应遵循"先告警阈值、后执行变更、变更后观察 15 分钟"的节奏，而不是在告警已经触发时再叠加负载。

### 15.9.2 版本治理：建立清单与升级评估

版本治理的第一个动作是建立软件清单与出处。本环境的核心版本包括 Keystone 23.0.1、Nova 27.3.0、Neutron 22.1.0、Glance 26.0.0、Placement 9.0.0、Horizon 23.1.0，基础依赖为 MariaDB 10.5.24、RabbitMQ 3.9.23、Memcached 1.6.22、Open vSwitch 3.2.1、httpd 2.4.58；监控栈为 Prometheus 2.53.3、Grafana 9.2.10、Alertmanager 0.26.0、openstack-exporter 1.7.0、node_exporter 1.7.0、blackbox_exporter 0.24.0；容器侧为 Kubernetes v1.30.14、containerd 2.2.1、Flannel v0.25.5、Dashboard v2.7.0、metrics-server v0.7.1；CloudOps 后端为 Python 3.12 标准库、前端为 Vue 3 + Vite。第二个动作是跟踪生命周期：主要版本发布后都会经历功能更新、缺陷修复与安全支持阶段，进入维护后期后不再修复安全问题或只剩有限支持。对实验平台而言，可在维护窗口评估小版本升级；对生产原型而言，必须在下一次安全事件前完成升级路径验证。第三个动作是记录变更：每次升级前记录现状（版本、配置、数据库备份、验证脚本输出），升级后回归 `09-verify.sh` 与监控验证，升级失败可按第 15.8 节恢复。

| 治理领域 | 治理内容 | 频率 | 产出物 |
|---|---|---|---|
| 变更管理 | 变更申请、影响评估、回滚方案、窗口执行 | 每次变更 | 变更单、备份记录、验证输出 |
| 定期巡检 | 告警与目标健康、磁盘与内存水位、队列积压、代理状态 | 日/周 | 巡检记录（参考第 14.8 节） |
| 容量管理 | 资源使用趋势、超卖比评估、告警阈值复核 | 月度 | 容量报表与扩容计划 |
| 版本管理 | 版本清单、生命周期跟踪、升级与回滚演练 | 季度 | 版本台账、升级评估报告 |
| 备份恢复 | 备份完整性检查、恢复演练、清理策略核查 | 月度/季度 | 演练报告与修正后的备份清单 |
| 权限复核 | Keystone 角色、CloudOps 成员、服务账号与口令轮换 | 季度/人员变动时 | 权限复核表、轮换记录 |
| 安全评估 | 暴露面扫描、漏洞修复、配置基线核查 | 季度 | 加固清单与整改跟踪 |

### 15.9.3 生产化加固清单与推进节奏

把本章讨论的内容落到执行，可以按"短期可立即做、中期需规划、长期需架构调整"三个阶段推进。**短期（不改变架构，可在一至两个维护窗口完成）**：修改所有默认与统一口令为按服务拆分的强口令，首次登录后立即修改 CloudOps 管理员口令；把 `/root/admin-openrc`、`clouds.yaml`、Agent 令牌与备份目录权限复核到最小；为高价值端口（3306、5672、15672、11211、9199）增加来源白名单并设置自动回滚保护；在实例内启用主机防火墙并关闭不必要端口；验证并记录 Fernet 密钥、数据库与配置的备份，建立清理策略；确认 `chronyd` 同步、`ovs-provider` 自启与 `fip-nat` 规则持久化。**中期（需要变更配置与少量停服）**：为 Horizon 与 Keystone 引入 TLS 终止，逐步把端点切换到 `https` 并开启 Cookie Secure 属性；启用 journald 持久化与日志归档；把监控告警接入外部通知渠道（Webhook 或邮件），补齐 CloudOps 与 Alertmanager 的联动；细化项目配额与 CloudOps 角色权限；建立季度恢复演练制度；升级到受支持的稳定版本并回归验证。**长期（需要架构级投入）**：从单机 All-in-One 走向控制面与计算面分离的多节点架构，MariaDB 主备、RabbitMQ 集群、Keystone 多副本；恢复 KVM 硬件虚拟化并部署独立计算节点；启用 Neutron OVS 防火墙驱动并可验证安全组规则；引入集中日志与审计平台、集中身份（如 LDAP/AD 联邦）与密钥管理服务；把 CloudOps 的部署流水线、备份策略与合规检查纳入统一治理。

```text
生产化加固推进路线（建议）
┌──────────────────────────┬──────────────────────────┬──────────────────────────┐
│ 短期：收敛凭据与暴露面    │ 中期：补传输、审计与演练  │ 长期：改架构与引入平台   │
├──────────────────────────┼──────────────────────────┼──────────────────────────┤
│ 拆分并轮换全部口令        │ Horizon/Keystone 启用 TLS │ 多节点控制面与主备       │
│ 复核 600/640 权限         │ 端点切换 https、Secure    │ 恢复 KVM、独立计算节点   │
│ 3306/5672/15672/9199 白名单│ journald 持久化与日志归档 │ 集中日志/审计/身份联邦   │
│ 实例内防火墙与最小端口    │ 告警接入通知渠道          │ 启用并验证安全组         │
│ 备份清单与清理策略        │ 季度恢复演练、版本升级    │ 密钥管理与合规治理       │
└──────────────────────────┴──────────────────────────┴──────────────────────────┘
       每阶段完成标准：加固项有记录、有验证命令、有回滚方案、有责任人
```

*图 15-2 生产化加固的分阶段推进路线（ASCII 示意）*

需要强调"完成标准"：每一项加固都应同时具备四件事——记录（做了什么、改了哪些文件）、验证（用什么命令确认生效）、回滚（失败时如何恢复）、责任人（谁维护、下次何时复核）。缺少验证的加固容易变成"改完即忘"，缺少回滚的加固则可能在变更时制造新的故障；这与第 14 章排障方法中的"证据链"意识一脉相承，只是方向相反：排障是从现象回溯原因，加固是从风险推导控制措施。

## 本章小结

本章从威胁建模出发，系统梳理了本环境的安全现状、风险与治理路径。资产层面需要保护身份凭据、管理与数据平面、运行数据、配置日志以及平台可用性；信任边界上存在管理区、外部网络区、租户网络区与容器工作负载区的交错连接。现状风险集中在明文管理面、防火墙关闭、SELinux 宽松、安全组空实现、默认与统一口令、单点无 HA 与不完整备份，这些取舍在实验环境中换取了部署简洁，在生产化时必须逐项处理。身份与权限方面，应坚持按服务拆分凭据、服务账号隔离、管理员账号收敛与 Fernet 密钥同等级备份；暴露面方面，应按"必须对谁开放"梳理端口并对高风险端口实施来源白名单，同时不破坏 `fip-nat` 与 Neutron 规则；传输安全方面，最现实的是入口层 TLS 终止配合端点重注册与 Cookie 安全属性；实例与镜像方面，应做到来源可信、哈希与大小校验、密钥登录、保护元数据并按需使用 config-drive；安全组方面，必须正视 `NoopFirewallDriver` 缺口，以实例内防火墙与网络分段补偿而非依赖界面规则。审计与合规依赖 CloudOps 审计日志、各服务日志与系统日志三者互补，并通过权限保护、归档留存、集中查询与时间同步来保证可追溯；备份必须覆盖数据库、配置、密钥、镜像、实例磁盘与平台数据六类对象，并以定期恢复演练验证有效性；容量与版本治理则要求在 4 vCPU/15 GB 的约束下坚持可控超卖、明确上限与持续观测，建立版本清单并跟踪生命周期。最后，三阶段加固路线与"记录、验证、回滚、责任人"完成标准，使安全加固从一次性整改清单转变为可持续的治理机制。

## 思考与实践

1. **威胁建模练习**：基于图 15-1 的四个安全域，选择"从租户实例到控制面"这一路径，列出攻击者可能尝试的五个具体步骤（包括扫描的端口、利用的凭据或服务），并针对每一步给出你环境中最便宜且有效的阻断措施。说明哪些措施在短期可做、哪些必须改动架构。

2. **口令轮换演练**：假设需要把 RabbitMQ 用户 `openstack` 的口令与 Keystone 服务账号口令同时轮换，请写出完整的操作顺序（包括涉及哪些配置文件、按什么顺序重启服务、每一步如何验证、失败时如何回滚），并说明为什么顺序错误会导致控制面不可用。

3. **TLS 落地评估**：如果在 Horizon 与 Keystone 前引入 Nginx 终止 TLS，请列出需要修改的配置、需要重新注册的端点、需要调整的安全属性，以及 `scripts/09-verify.sh` 与 blackbox 探针中可能受影响的检查项。分析自签证书在多主机环境下可能带来的信任问题。

4. **安全组缺口的补偿设计**：在当前 `NoopFirewallDriver` 的前提下，请为 `mm-2` 项目中的三台 K8s 节点设计一套基于实例内防火墙的最小端口开放规则（至少列出节点间与对外两类），并说明如果未来切换到 OVS 防火墙驱动，哪些规则应迁移到 Neutron 安全组、哪些仍应留在实例内。

5. **备份与恢复推演**：假设 `/data` 磁盘损坏导致镜像目录与实例磁盘全部丢失，但数据库与配置备份完好。请按第 15.8.2 节的顺序列出恢复步骤，指出哪些对象无法从数据库备份恢复、需要另行重建，并估算恢复过程中需要验证的关键命令。

6. **治理机制设计**：参考第 15.9 节的治理表与三阶段路线，为你的团队制定一份为期一个季度的加固计划：明确每个阶段的目标、负责人、验收命令与回滚方式，并说明如何用 CloudOps 的审计、告警与流水线能力跟踪执行进度。
