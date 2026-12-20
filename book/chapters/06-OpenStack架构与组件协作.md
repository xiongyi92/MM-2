# 第 6 章 OpenStack 架构与组件协作

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

OpenStack 是私有云与公有云基础设施领域应用最广泛的开源项目集合，它以一组松散耦合的 REST 服务，把计算、网络、镜像、身份与资源调度抽象为可编程的云资源。理解 OpenStack 的关键并不在于记住每条命令，而在于把握各服务之间“如何认证、如何通信、如何共享状态”这三条主线：几乎所有组件都依赖 Keystone 颁发的令牌，几乎所有耗时操作都经由 RabbitMQ 异步下发，几乎每个服务都拥有独立的数据库模式与账号。只有把这三条主线与一次真实请求的完整链路对应起来，后续对 Keystone、Glance、Nova、Placement 的深入分析才不会沦为孤立的知识点。

本章以本项目部署在 `192.168.43.5` 上的 Antelope（2023.1）单机 All-in-One 环境为样本，先说明 OpenStack 的版本体系与设计哲学，再按接入层、认证层、API 服务层、共享基础服务、计算与网络代理、数据面六层剖析整体架构，随后逐一讲解 REST 同步调用、AMQP 异步 RPC 与共享数据库三种协作机制，分析服务目录与端点的数据结构，最后沿一次虚拟机创建请求的完整链路，把各组件之间的调用关系、数据库分工、部署拓扑与排障方法串成整体。本章是第二篇的总纲，后续各章将分别展开身份认证、镜像、计算、调度、网络与控制台。

**学习目标：**

1. 掌握 OpenStack 的分层架构以及 Keystone、Nova、Neutron、Glance、Placement、Horizon 六大组件的职责边界。
2. 理解 REST 同步调用、AMQP 异步 RPC 与共享数据库三种协作机制的适用场景与失败表现。
3. 掌握服务目录（Service Catalog）与端点（Endpoint）的数据结构，能够解释命令行客户端与 CloudOps 后端如何发现服务。
4. 能够完整描述一次实例创建请求在控制面与数据面之间的流转路径，并据此划分故障排查的责任边界。
5. 了解本项目 All-in-One 部署拓扑、版本组合、内存与磁盘取舍以及开机的自恢复行为。

**关键词：** OpenStack Antelope；Keystone；Nova；Neutron；Glance；Placement；RabbitMQ；服务目录；All-in-One；组件协作

## 6.1 OpenStack 的定位、版本体系与设计哲学

OpenStack 是由 OpenInfra 基金会（原 OpenStack 基金会）治理的开源云操作系统项目集合，目标是以标准化 API 把数据中心内的计算、存储、网络资源池化，并通过身份认证、配额与调度实现多租户自服务。与商业虚拟化平台不同，OpenStack 不是单一二进制程序，而是由数十个相互独立的项目组成的联邦：每个项目拥有独立的代码仓库、发布节奏、数据库schema 与 API 端点，彼此通过约定的接口协作。计算项目 Nova 的早期代码源自美国国家航空航天局（NASA）的 Nebula 平台与 Rackspace 的对象存储项目，2010 年 10 月发布首个 Austin 版本；此后社区保持每六个月发布一个版本的节奏，以字母顺序命名，2023 年 3 月发布的 Antelope 是这一序列中的第 27 个版本，协调版本号为 2023.1。

OpenStack 采用“发布年份.序号”的协调版本号，而各组件自 Yoga 版本起统一采用“主版本号.次版本号.修订号”的独立版本号，并大致与协调版本同步递增。本项目部署的 Antelope 由 openEuler 24.03 LTS 的 EPOL multi_version 软件仓库提供，对应 keystone 23.0.1、nova 27.3.0、neutron 22.1.0、glance 26.0.0、placement 9.0.0、horizon 23.1.0 与 python3-openstackclient 6.2.0，全部以 RPM 原生方式安装，而不是采用 Kolla 容器化部署。这一取舍有明确的工程依据：实验主机总内存为 15 GB，RPM 方案的全部 OpenStack 进程常驻内存约 7 GB，而容器化方案需要 10 GB 以上，前者才能为同机运行的 Kubernetes 集群与监控栈留出空间。理解版本组合也有现实意义——openstack-exporter、CloudOps 客户端与各服务的 API 微版本行为都与版本强相关，排障时第一步就应确认“看到的现象是否属于该版本的已知行为”。

Antelope 是社区里的“旧版但稳定”的代表，OpenStack 的长期设计哲学在它身上体现得很完整，可以概括为以下四点。

第一，API 优先与契约稳定。全部能力以 REST/JSON 接口暴露，命令行客户端、Horizon 控制台与 CloudOps 云管平台都只是 API 的不同客户端，不存在“只有控制台才能完成”的操作，也不存在隐藏在进程内部的私有通道。Nova、Neutron、Cinder 等服务引入了微版本（microversion）机制，在 URL 主版本不变的前提下，通过请求头（例如 `X-OpenStack-Nova-API-Version`）协商字段集合与语义细节，从而让接口能够演进而不破坏既有客户端。

第二，服务无状态与状态外置。API 进程本身不保存会话与业务状态：身份与资源元数据存放在 MariaDB，异步任务经由 RabbitMQ 投递，令牌与配置等高频读取的数据缓存在 Memcached。由此带来的直接好处是 API 服务可以随时重启、可以水平扩展，本项目在 systemd 管理上也就简化为“改完配置重启对应单元”。

第三，松耦合与组件可替换。服务之间不共享内部实现，只通过 REST 调用与 RPC 消息交互；同一职责允许存在多种后端实现，例如 Neutron 在 ML2 插件框架下可以替换 Linux Bridge 或 Open vSwitch 代理，Glance 的存储后端可以在本地文件系统、Swift、Ceph RBD 等之间切换。本项目选择了 ML2 加 Open vSwitch 的组合以及文件系统后端。

第四，联邦式协作与显式依赖。一次请求往往跨越多个服务，但系统中没有任何“总控”进程，每个服务只依赖对方的公开 API，而不直接读写对方的数据库。这一约束是理解排障边界的基础：出现跨组件异常时，应当先确认是哪个服务的 API 返回了哪类错误码，再沿着调用链回溯，而不是凭猜测推断“内部状态不一致”。

| 组件 | 项目版本 | 进程或承载方式 | 监听端口 | 核心职责 |
|---|---|---|---|---|
| Keystone | 23.0.1 | httpd + mod_wsgi | 5000 | 身份认证、令牌签发、项目与角色管理、服务目录 |
| Glance | 26.0.0 | `openstack-glance-api` | 9292 | 镜像元数据注册、镜像数据存取与校验 |
| Placement | 9.0.0 | httpd + mod_wsgi | 8778 | 资源提供者库存与分配账本 |
| Nova | 27.3.0 | api、conductor、scheduler、compute、novncproxy | 8774、8775、6080 | 实例生命周期、调度、虚拟化编排与控制台代理 |
| Neutron | 22.1.0 | server 与 OVS、DHCP、L3、Metadata 四个 agent | 9696 | 网络、子网、端口、路由、浮动 IP 与安全组 API |
| Horizon | 23.1.0 | httpd + Django WSGI | 80（`/dashboard`） | Web 控制台 |
| 共享中间件 | MariaDB 10.5.24、RabbitMQ 3.9.23、Memcached 1.6.22 | 各 systemd 单元 | 3306、5672、11211 | 持久化、消息总线、令牌与页面会话缓存 |

表 6-1 本项目 OpenStack 组件版本、承载方式与端口

## 6.2 整体分层架构与组件职责

从运行时视角观察，OpenStack 的架构可以划分为六个层次：最上方是接入层，包括 Horizon 控制台、命令行客户端与 CloudOps 云管平台；其下是认证层 Keystone，负责为一切请求盖上“身份印章”；再往下是 API 服务层，包括 Nova API、Nova Metadata、Neutron Server、Glance API 与 Placement；第四层是共享基础服务，即 MariaDB、RabbitMQ 与 Memcached；第五层是运行在计算节点上的计算与网络代理，包括 nova-compute、neutron-openvswitch-agent、neutron-dhcp-agent、neutron-l3-agent、neutron-metadata-agent 以及被它们调用的 libvirtd 与 Open vSwitch；最底层是数据面，由虚拟机的 tap 设备、集成桥 br-int、路由器命名空间、外部桥 br-ex 与物理网卡构成。

![图 6-1 OpenStack 核心组件调用关系](../figures/fig-03-01-openstack-architecture.svg)

*图 6-1 OpenStack 核心组件调用关系：API 服务通过 Keystone 认证、通过消息队列与数据库协作，最终落到虚拟化与网络数据面*

图 6-1 展示了本项目的核心调用关系。图中横向的 API 服务层是整个控制面的主体，纵向则呈现两类通道：一类是以 Keystone 为中心的同步认证与目录查询，另一类是经由 RabbitMQ 与 MariaDB 连接各进程的异步协作通道，最终汇聚到以 KVM/QEMU、libvirt 与 OVS 为代表的虚拟化与网络数据面。图中把 Cinder 标注为扩展项，是因为本项目主机磁盘未预留独立分区或 LVM 卷组，暂未部署块存储服务，虚拟机的磁盘即 flavor 定义的本地根盘。

接入层的三个客户端共享同一套服务目录。Horizon 是一个 Django 应用，由 httpd 托管在 80 端口的 `/dashboard` 路径下，负责把页面操作翻译为对 Keystone 以及各服务 API 的调用，并把 Django 会话写入 Memcached；命令行客户端 `python3-openstackclient` 是管理员最常用的入口，配合 `/root/admin-openrc` 中导出的环境变量完成认证；CloudOps 云管平台的后端 `platform/backend/os_client.py` 则以纯 Python 标准库实现了 Keystone v3 密码认证、令牌缓存、服务目录查找与 Nova、Neutron、Glance 的若干接口，前端页面上的虚拟机列表、镜像列表与配额页都来自这里。三个客户端的差异只在于封装的便捷程度，它们能看到的数据集合由同一份服务目录与同一套权限策略决定。

认证层是 Keystone。需要特别指出的是，本项目中的 Keystone 并不是一个名为 `keystone` 的常驻进程，而是以 WSGI 应用的形式由 Apache httpd 加载，`/etc/httpd/conf.d/wsgi-keystone.conf` 将其挂载在 5000 端口；同理，Placement 在 Antelope 中也是 WSGI 应用，由同一个 httpd 在 8778 端口承载。这种部署方式减少了常驻进程数量，但也意味着 httpd 的配置、模块加载与重启会同时影响控制台、认证与资源调度三个服务，排障时必须意识到这一点。所有 API 服务收到请求后都会取出 `X-Auth-Token` 请求头，向 Keystone 校验或借助本地令牌密钥验签，并把校验结果缓存到 Memcached，因此 Keystone 的实际负载远低于“每个请求都查一次数据库”的直觉。

API 服务层只做请求解析、鉴权、策略检查、读写自身数据库与投递异步任务，不直接操作虚拟化或网络设备。Nova API 监听 8774 端口的 `/v2.1` 路径，同时以 `metadata` 服务监听 8775，向虚拟机提供元数据接口；Neutron Server 监听 9696，负责把网络意图写入数据库并通过 RPC 下发给各 agent；Glance API 监听 9292，负责镜像记录的维护与镜像数据的收发；Placement 监听 8778，向 Nova 调度器与计算节点提供资源库存与分配的查询和写入接口。

共享基础服务层是控制面的“底座”。MariaDB 承载全部服务的持久化数据，本项目为其创建了 keystone、glance、placement、nova_api、nova、nova_cell0、neutron 共七个库，并为每个库配置独立账号；RabbitMQ 承担服务之间的异步 RPC 与事件通知，Nova、Neutron、Glance 均以 `transport_url` 指向它；Memcached 为 Keystone 令牌校验结果、Horizon 会话提供缓存。计算与网络代理层运行在计算节点一侧（本项目为单机，控制面与计算面合一），nova-compute 通过 libvirt 驱动调用 libvirtd 与 QEMU 启动实例，neutron 的四个 agent 分别负责流表下发、DHCP 地址分配、路由与 NAT、元数据代理。

数据面是架构图中最容易被忽视、却决定了虚拟机“能不能通”的一层。虚拟机网卡在宿主机上表现为一个 tap 设备，接入 OVS 的集成桥 br-int；br-int 之上连接着租户路由器的内部端口，路由器以独立的网络命名空间实现，命名空间内还有一对外部端口连接外部桥 br-ex；br-ex 再通过一对 veth 设备把流量交给宿主机内核侧的网关 `192.168.100.1`，由 iptables 的 MASQUERADE 规则借用管理网卡出网。同网段的虚拟机之间，流量在 br-int 内部直接二层转发，不经过路由器，也不产生 VXLAN 封装；只有跨主机时才走 VXLAN 隧道。虚拟机访问元数据地址 `169.254.169.254` 时，DHCP 命名空间中的 iptables 规则会把请求重定向到本地 unix socket，再由 metadata agent 转发给 Nova 的 8775 端口，并校验共享密钥。这条“控制面下发配置、代理层落地、数据面转发”的链条，是第十二章网络数据面分析的对象。

## 6.3 三种协作机制：REST、AMQP 与共享数据库

OpenStack 服务之间的协作只有三类通道，边界非常清晰：需要立即拿到结果的操作用 REST 同步调用；耗时且允许异步完成的操作用 RabbitMQ 上的 AMQP 消息；需要持久保存与共享查询的状态写入 MariaDB。把某个功能归到哪一类通道，直接决定了它失败时的表现形式，也决定了排查问题时应先看哪一层。

REST 同步调用用于“调用方必须马上知道结果”的场景。典型例子包括：nova-scheduler 在选主机时向 Placement 查询候选资源提供者；nova-compute 创建实例时向 Glance 请求镜像数据；nova-compute 向 Neutron 创建并更新端口绑定；Neutron Server 在端口状态变化时回调 Nova 的 `/os-server-external-events` 接口。同步调用链路长、依赖强，任一环节超时都会以 HTTP 5xx 错误逐级向上冒泡，最终可能表现为用户侧 API 返回 500 或 503。因此这类调用必须配合理的超时与重试策略，在配置排查中也要关注 `api_servers`、`auth_url` 等指向是否正确可达。

AMQP 异步 RPC 用于“提交任务并稍后收敛”的场景。以创建实例为例，nova-api 把请求写入数据库后，通过 RPC 投递给 nova-scheduler 选主机，再投递给 nova-compute 执行；neutron-server 把网络配置下发给各 agent 也是同一模式。oslo.messaging 在 RabbitMQ 上以交换器（exchange）与路由键（routing key）组织消息，通常使用主题交换器（topic exchange）类型，消费者以队列订阅特定路由键。RPC 有两种调用模式：cast 是单向投递，不等待对端返回，适合“通知式”任务；call 会在消息中携带临时应答队列，调用方阻塞等待结果，超时时间由 `rpc_response_timeout` 控制（默认 60 秒），超时后抛出 `MessagingTimeout` 异常。此外还存在一种单向的“通知”（notification）消息，只发布不消费业务结果，用于记录资源生命周期事件，便于审计与外部系统订阅。

本项目三个主要服务共用同一个 RabbitMQ 实例，`transport_url` 统一形如 `rabbit://openstack:<占位符>@192.168.43.5:5672/`，其中 vhost 为 `/`，用户为 `openstack`。需要注意的是，Glance 虽然也配置了 `transport_url`，但它并不消费 RPC 任务队列，该配置主要用于发送镜像相关的事件通知；如果不清楚这一点，看到 Glance 日志里出现 AMQP 连接信息时容易误判为异常。

| 队列或交换器 | 生产者 | 消费者 | 作用 | 失败时的典型表现 |
|---|---|---|---|---|
| `compute`（nova exchange） | nova-api、nova-conductor | nova-compute | 下发创建、删除、迁移、挂载等实例操作 | 实例长时间停留在 BUILD 或中间任务状态 |
| `conductor`（nova exchange） | nova-api、nova-compute | nova-conductor | 代理 compute 访问 cell 数据库、跨 cell 查询 | 创建流程在调度后被阻塞，compute 日志报数据库访问失败 |
| `scheduler`（nova exchange） | nova-api、nova-conductor | nova-scheduler | 选主机请求 | 实例卡在 scheduling 任务状态 |
| `neutron`（neutron exchange） | neutron-server | OVS、DHCP、L3、Metadata 四个 agent | 下发端口、网络、路由配置 | agent 状态异常，实例拿不到地址或网络不通 |
| `nova`（neutron 到 nova 的通知） | neutron-server | nova-api | 端口状态变更与数据变更通知 | 实例网络信息更新滞后，绑定浮动 IP 后状态不同步 |
| `glance`（glance exchange） | glance-api | 无（事件通知） | 镜像创建、更新、删除事件 | 不影响业务功能，仅影响事件订阅方 |

表 6-2 RabbitMQ 中与 OpenStack 相关的主要队列与消息流向

共享数据库是被强调最多、也最容易被误解的协作方式。准确的说法是：各服务“共享同一个数据库实例”，但“各自拥有独立的库与账号”，服务只读写自己的模式，跨服务的数据库访问被严格禁止。本项目在部署脚本中用一段 SQL 一次性创建了七个库，并为 keystone、glance、placement、nova、neutron 等账号逐库授权，随后各服务通过 `mysql+pymysql://` 连接串访问各自的库。正因为如此，控制面的备份与迁移必须按库粒度安排，而排障时也不应指望从一个库里读到另一个服务的内部状态。

消息队列的可靠性直接映射为资源状态的一致性。RPC 消息在消费者确认后才从队列移除，因此消费者进程崩溃时消息会重新投递，这也是 nova-compute 重启后能够“自愈”部分未完成任务的机制；但如果消息在投递时计算节点尚未注册、或消费者长期不在线，消息就会在队列中堆积，表现为 API 已返回 202 而资源长期停留在中间状态。检查队列状态可以使用 `rabbitmqctl list_queues name messages consumers`，若发现某个队列消费者数量为零且消息数持续增长，说明对应的 agent 或 scheduler 进程已停止或与 RabbitMQ 断连。另一种常见情况是消息被反复重投又被拒绝，此时应关注服务日志中与 `oslo_messaging` 相关的连接错误、认证错误或超时信息，而不是反复重启 API 进程。

## 6.4 服务目录与端点（Service Catalog）

服务目录（Service Catalog）是 Keystone 提供的服务发现机制，也是 OpenStack“没有集中式 API 网关”的直接证据。每个服务在 Keystone 中登记一个服务（service）实体，包含名称与类型；再为该服务创建若干端点（endpoint），每个端点由接口类型（public、internal、admin）、URL 与所属区域（region）标识。客户端先用凭据向 Keystone 认证换取令牌，令牌响应中携带目录字段，客户端按服务类型在目录中找到目标 URL，然后直接向该 URL 发起调用。于是，服务的真实地址是运行时由目录动态决定的，而不是写死在客户端代码中的。

本项目在部署脚本中以幂等方式登记了五个服务，每个服务都在 `RegionOne` 区域注册了 public、internal、admin 三个接口，且三者 URL 相同。这种做法在单机环境下完全够用：外部访问、内部调用与管理操作都以 `192.168.43.5` 的对应端口为入口。在生产多节点环境中，通常会把 public 指向负载均衡或 VIP，把 internal 指向内网地址，把 admin 指向管理网段。

| 服务名称 | 服务类型 | 端点 URL（public/internal/admin 相同） | 区域 | 主要客户端 |
|---|---|---|---|---|
| keystone | identity | `http://192.168.43.5:5000/v3/` | RegionOne | 所有需要认证或查目录的组件 |
| glance | image | `http://192.168.43.5:9292` | RegionOne | nova-compute、Horizon、CloudOps |
| placement | placement | `http://192.168.43.5:8778` | RegionOne | nova-scheduler、nova-compute、nova-api |
| nova | compute | `http://192.168.43.5:8774/v2.1` | RegionOne | Horizon、CloudOps、neutron-server |
| neutron | network | `http://192.168.43.5:9696` | RegionOne | nova-compute、Horizon、CloudOps |

表 6-3 本项目注册的服务目录与端点

CloudOps 后端的服务发现逻辑集中在 `platform/backend/os_client.py`：`_auth()` 以密码方式向 `${OS_AUTH_URL}/auth/tokens` 提交认证请求，从响应头取出 `X-Subject-Token` 作为令牌，并把响应体中的 `catalog` 与项目 ID 一起按项目名缓存；`_endpoint()` 在目录中按服务类型匹配，优先返回 `interface` 为 `public` 的端点，若该服务缺少 public 端点则退回第一个端点，两者都不存在时抛出“服务目录中未找到端点”的错误；`_call()` 在此之上补齐路径前缀，例如 Nova 的端点以 `/v2.1` 结尾，需要再拼接 `/v2.1/{project_id}` 才能访问项目级资源，Neutron 端点需要补上 `/v2.0`。这段不足二十行的逻辑，实际上复现了 OpenStack 客户端发现服务的核心过程。

```python
# platform/backend/os_client.py（节选，注释为笔者所加）
@staticmethod
def _endpoint(catalog, service_type):
    for svc in catalog:
        if svc.get("type") == service_type:
            eps = svc.get("endpoints", [])
            for ep in eps:                      # 优先使用 public 接口
                if ep.get("interface") == "public":
                    return ep["url"].rstrip("/")
            if eps:                             # 退化：取该服务的第一个端点
                return eps[0]["url"].rstrip("/")
    raise HttpError(0, "服务目录中未找到 %s 端点" % service_type)

def _call(self, service, path, method="GET", body=None, project=None, timeout=20):
    c = self._auth(project)                     # 每个项目一份令牌，带缓存
    ep = self._endpoint(c["catalog"], service)  # 按类型查目录得到基址
    if service == "compute" and ep.endswith("/v2.1"):
        ep = ep + "/" + c["project_id"]         # Nova 项目路径 = endpoint + 项目 ID
    if service == "network" and not ep.endswith("/v2.0"):
        ep = ep + "/v2.0"                       # Neutron 需要显式补版本前缀
    url = ep + path
    headers = {"X-Auth-Token": c["token"]}
    return http_json(url, method=method, headers=headers, body=body, timeout=timeout)
```

服务目录的登记必须保证幂等，这一点在本项目的部署脚本中有过真实的教训。`keystone-manage bootstrap` 在初始化时会自动创建一个 identity 服务并为它注册端点；如果脚本随后又调用 `openstack service create --name keystone identity`，就会得到两条 identity 服务记录，其中一条没有任何端点。目录中出现重复服务时，客户端按类型匹配可能取到无端点的记录，从而报出难以理解的错误。部署脚本因此在登记完五个服务后，专门遍历了名为 `keystone` 的服务，删除其中端点数为零的重复项。

```bash
# 查看服务目录与端点，确认每个服务类型都有三个接口且指向正确地址
source /root/admin-openrc
openstack catalog list
openstack service list -f value -c Name -c Type
openstack endpoint list --service compute -f value -c Interface -c URL -c Region
openstack token issue -f json | head -40      # 令牌响应中包含 catalog 字段
```

当服务目录出现问题时，最典型的现象有三类：一是客户端报“服务目录中未找到端点”，说明服务未登记、类型拼写错误或端点缺失；二是访问 `/v2.1` 返回 404 或 400，说明端点 URL 缺少项目 ID 或版本前缀；三是 Horizon 登录后提示区域无效（本项目曾出现“Invalid region None”），原因是控制台配置中缺少可用区域列表，需要显式配置 `AVAILABLE_REGIONS`。这些问题的排查入口都相同：先确认令牌中的目录内容，再确认客户端如何拼接 URL，最后才怀疑网络与服务本身。

区域与接口类型是服务目录中两个容易被忽略的维度。区域用于标识一套独立部署的资源池，客户端在创建资源时可以选择目标区域，模板、镜像与 flavor 等资源默认在同一区域内可见；本项目只需一个 `RegionOne`，但脚本仍为每个服务显式指定该区域，并让 Horizon 的可用区域列表与之保持一致，否则登录后会出现无法选择区域的错误。接口类型则决定客户端走哪条网络路径：CLI 与 CloudOps 只读取 public 端点，计算节点与调度器使用 internal 端点，管理员维护工具使用 admin 端点。单机环境中三者合一没有问题，但在多网卡、多网段的生产部署中，如果把 internal 端点错误地注册为公网地址，既会绕开内网带宽，也会把管理面暴露在不可信网络中。

## 6.5 请求全链路：以创建虚拟机为例

孤立地记忆组件职责容易遗忘，把一次真实请求从头到尾走一遍，才能看清各层如何咬合。下面以命令行执行 `openstack server create --flavor m1.tiny --image cirros --nic net-id=<租户网络 ID> --security-group default --key-name mykey test-vm` 为例，说明 Antelope 单机环境下从请求进入到实例进入运行态的完整链路。这条链路在部署脚本的第 9 步以及后续创建 Kubernetes 节点的过程中被反复执行，也是 CloudOps“创建虚拟机”按钮背后实际发生的事情。

```text
 openstack CLI / Horizon / CloudOps
        │ ① POST /v3/auth/tokens（password + scope=project）
        ▼
   Keystone :5000 ──► 签发 Fernet 令牌 + 服务目录（缓存于 Memcached）
        │ ② POST /v2.1/{project_id}/servers   Header: X-Auth-Token
        ▼
   Nova API :8774
        │ ③ 校验令牌、检查策略、校验 keypair/image/flavor/network 是否属于本项目
        │ ④ 检查项目配额（实例数、vCPU、内存），写 nova_api 库：
        │    instance_mappings / request_specs，记录实例处于 scheduled 前状态
        │ ⑤ RPC cast → scheduler 队列
        ▼
   Nova Scheduler ──► Placement :8778  GET /allocation_candidates?resources=VCPU:1,MEMORY_MB:512,DISK_GB:1
        │ ⑥ 过滤（ComputeFilter、ImagePropertiesFilter、亲和性等）并加权，选定计算节点
        │ ⑦ 向 Placement 写入 allocation（消费者 = 实例 UUID），RPC → conductor
        ▼
   Nova Conductor ──► 读写 cell 数据库，协调 compute 与 API 之间的对象版本
        │ ⑧ RPC cast → compute 队列（携带 block_device_mapping、network 等信息）
        ▼
   Nova Compute（libvirt）
        │ ⑨ 调 Neutron :9696 创建 port 并更新 binding:host_id/vif_type
        │ ⑩ 调 Glance :9292 下载镜像（存入 instances/_base/<image_id>/）
        │ ⑪ 生成磁盘（qcow2 覆盖层）、注入 keypair / user-data / config-drive
        │ ⑫ virsh define + start；等待实例上报 power_state = Running
        │ ⑬ 回写实例状态为 ACTIVE，通过 RPC 通知 conductor 与 API
        ▼
   Neutron agent：OVS 流表下发、DHCP 分配固定 IP、Metadata 代理注入公钥
```

图 6-2 实例创建请求在 OpenStack 各组件之间的流转时序

第一步是认证。客户端以用户名、密码与项目作用域向 Keystone 提交认证请求，Keystone 校验凭据后签发令牌，响应头 `X-Subject-Token` 中携带令牌字符串，响应体包含令牌的过期时间、角色、项目以及服务目录。CLI 在解析到 compute 类型的 public 端点后，把请求发往 `http://192.168.43.5:8774/v2.1/{project_id}/servers`，并把令牌放进 `X-Auth-Token` 头。

第二步是 API 层校验。Nova API 通过 keystone 中间件验证令牌有效性并取出用户、项目与角色，再由策略引擎检查当前角色是否允许 `os_compute_api:servers:create`。随后它检查请求中引用的资源是否合法：密钥对是否属于当前项目、镜像是否存在且处于 active、flavor 是否存在且对该项目可见、网络是否属于该项目或被共享、镜像的 `min_disk` 与 `min_ram` 是否不超过 flavor 的定义。任何一项不满足都会直接返回 4xx 错误，而不会进入调度流程。

第三步是配额检查与请求入库。Nova API 在同一数据库事务中检查项目配额（实例总数、vCPU 总数、内存总量），检查通过后向 `nova_api` 库的 `instance_mappings` 表写入实例 UUID 与所属 cell 的映射，向 `request_specs` 表写入调度所需的规格快照，并把实例状态记为 `vm_state=building`、`task_state=scheduling`。这一步体现了 `nova_api` 与 cell 数据库的分工：API 层不直接写实例明细，而是先登记“全局索引”。

第四步是调度。请求通过 RPC cast 投递到 scheduler。调度器把需求换算为资源类与数量，向 Placement 请求分配候选，再叠加 Nova 侧的过滤器与权重，选定主机后执行“占用”，即把资源分配写入 Placement，使其他并发请求看到容量已被占用。调度失败会以 `NoValidHost` 异常返回，API 层把实例置为 `ERROR`，并在 `nova_cell0` 中留下记录以便审计。

第五步是编排与执行。conductor 承担 API 与 compute 之间的协调者角色：它读取 cell 数据库中的实例记录，组装块设备映射、网络信息与镜像属性，再通过 RPC 下发到目标计算节点的 compute 服务。compute 收到任务后依次完成网络端口创建与绑定、镜像下载、磁盘准备、元数据注入与域定义，最后启动 QEMU 进程。等待实例上报运行状态后，实例才真正进入 `ACTIVE`。整个过程的任何一步失败，实例都会落到 `ERROR` 状态，具体原因需回到对应组件的日志中查找。

这条链路上还有两个容易被忽略的细节。其一是微版本协商：Nova、Neutron 等服务的响应字段随微版本变化，客户端在请求头中声明版本，服务端返回与之匹配的字段集合，因此同一套 API 在不同版本组合下的输出可能存在差异；CloudOps 的 `vnc_console()` 先尝试旧式的 `os-getVNCConsole` 动作，遇到 400 或 409 再回退到 `remote-consoles` 接口，正是为了兼容不同版本的差异。其二是同步与异步的交界：从用户视角看，创建请求的 HTTP 响应返回 202 只表示“任务已被受理”，实例真正可用还要等待后续 RPC 流程完成，因此客户端必须轮询实例状态，而不能把 202 当作成功。本项目的部署脚本用循环查询实例状态并在 ACTIVE 或 ERROR 时退出，正是对这一语义的工程化处理。

## 6.6 数据库分工与 Cell 拓扑

本项目在 MariaDB 中创建的七个库，对应了 OpenStack 控制面最典型的数据划分方式。理解每个库存什么，可以直接把“数据不一致”类的故障缩小到具体组件。需要注意的是，Nova 使用了 `nova_api`、`nova` 与 `nova_cell0` 三个库，这不是历史遗留，而是 Cell v2 架构的必然结果。

| 数据库 | 所属服务 | 核心内容 | 典型排查用途 |
|---|---|---|---|
| `keystone` | Keystone | 域、项目、用户、角色、角色分配、服务目录、端点、令牌撤销事件 | 认证失败时确认项目、用户、角色是否存在 |
| `glance` | Glance | 镜像记录、属性、标签、成员权限；镜像本体不在库中 | 镜像状态异常、元数据缺失时核对 |
| `placement` | Placement | 资源提供者、资源类、库存、分配、特征（trait）、聚合 | 调度失败时核对库存与分配账本 |
| `nova_api` | Nova API | 全局实例映射（instance_mappings）、请求规格（request_specs）、主机映射 | 判断实例属于哪个 cell、请求处于哪个阶段 |
| `nova` | Nova cell1 | 实例明细、服务心跳、计算节点、配额、安全组、密钥对、flavor | 查看实例真实状态、计算服务是否 up |
| `nova_cell0` | Nova cell0 | 调度失败实例的映射记录 | 调度失败（NoValidHost）后确认实例去向 |
| `neutron` | Neutron | 网络、子网、端口、路由、浮动 IP、安全组与规则、agent 心跳 | 网络配置与端口绑定问题 |

表 6-4 本项目七个数据库的职责划分

Cell 是 Nova 为了支撑大规模部署而引入的横向扩展单元，每个 cell 拥有独立的数据库与消息队列，通常对应一个计算集群或一个故障域。Antelope 默认启用 Cell v2：`nova_api` 库作为全局数据库保存实例到 cell 的映射，`nova` 库作为 cell1 保存实际的计算资源状态，`nova_cell0` 是一个特殊的 cell，它不包含任何计算节点，专门用于记录调度失败或无法归属到任何 cell 的实例。本项目的部署脚本通过三条命令建立这套结构：先执行 `nova-manage api_db sync` 初始化全局库，用 `nova-manage cell_v2 create_cell --name=cell1` 注册 cell1，再用 `nova-manage db sync` 初始化 cell 库，并用 `nova-manage cell_v2 map_cell0` 映射 cell0，最后在 nova-compute 注册到 cell1 后执行 `nova-manage cell_v2 discover_hosts`，把计算节点自动归入 cell。

这套结构在实际排障中非常有用。例如出现 `NoValidHost` 时，实例记录并不在 `nova` 库中，而是在 `nova_cell0`；如果手工查询 `nova` 库里的 instances 表查不到记录，并不代表实例不存在，只是查错了库。又如 `openstack compute service list` 中 nova-compute 显示为 down，通常是 compute 服务到 cell 数据库或 RabbitMQ 的连接出了问题，而不是虚拟化层故障。掌握“API 库做索引、cell 库存明细、cell0 收容失败”这一分工，可以避免大量无效排查。

Cell 结构也决定了若干常用运维命令的语义。`nova-manage cell_v2 list_cells` 可以列出所有 cell 的名称、UUID、数据库连接与传输地址，用于确认 cell0 与 cell1 的映射是否完整；`nova-manage cell_v2 discover_hosts --verbose` 在新增计算节点后执行，把已注册但尚未归属的计算节点纳入某个 cell，本项目在 nova-compute 首次注册后即调用该命令；当存在映射缺失的历史实例时，可以使用 `nova-manage cell_v2 map_instances` 为实例补建映射。需要注意的是，cell 数据库的 `db sync` 必须在 cell 注册之后执行，否则会出现“有映射无表”的中间状态，这正是部署脚本严格遵循 api_db sync、create_cell、db sync、map_cell0 顺序的原因。

## 6.7 部署拓扑、进程单元与开机行为

本项目的 OpenStack 以 All-in-One 单机方式部署在 `192.168.43.5` 上，该主机是 VMware 虚拟机，运行 openEuler 24.03 LTS-SP2，配置为 4 vCPU、15 GB 内存、30 GB 根分区，并额外配置了 4 GB 的 `/swapfile` 以缓解内存压力。虚拟化层为 libvirt 9.10 加 QEMU，由于 VMware 未开启虚拟化 Intel VT-x/EPT 透传，`/dev/kvm` 不存在，Nova 自动退化为 `virt_type=qemu` 的纯软件模拟模式；这一点在部署脚本中被实现为一次运行期探测：检测到 `/dev/kvm` 且 CPU 支持 vmx/svm 时选用 kvm 与 host-passthrough，否则选用 qemu 与 cpu_mode=none。软件模拟可以完整验证功能，但性能明显低于硬件加速，它直接影响了后续三个 Kubernetes 节点的初始化耗时，这属于实验环境可接受的代价。

存储方面，根分区只有 30 GB，`/var` 分区约 9.8 GB，无法同时容纳多个 20 GB 的云主机磁盘与镜像。本项目把 `/var/lib/nova/instances` 与 `/var/lib/glance/images` 通过 bind mount 指向 `/data`，并写入 fstab 持久化，使服务仍按默认路径读写，而实际数据落到容量更大的分区上。这种做法的优点是无需修改 OpenStack 配置，缺点是必须保证挂载先于服务启动，否则服务会写入根分区上的空目录，造成“实例磁盘消失”的假象。

控制面的进程单元由 systemd 管理，网络数据面则由项目自建的 `ovs-provider.service` 负责。`ovs-provider.service` 是一个一次性（oneshot）单元，开机时创建 br-ex 桥与一对 veth 设备，在宿主机内核侧配置 `192.168.100.1` 作为 provider 网络的网关，并为 `192.168.100.0/24` 配置 MASQUERADE 借用管理网卡 `ens33` 出网，同时重放 `/etc/openstack-fip-nat.rules` 中记录的端口映射规则。正因为物理网卡没有被桥接，即使实验配置出错，也不会切断管理 SSH，这是单网卡环境下非常重要的安全边界。

围绕这块单网卡，本项目设计了两张虚拟网络。外部网络 provider 为扁平（flat）类型，承载在 br-ex 上，网段为 `192.168.100.0/24`，网关为 `192.168.100.1`，浮动 IP 分配池为 `192.168.100.100` 至 `192.168.100.200`，Kubernetes 的三个节点直接接入该网络并各占一个固定地址；租户网络 selfservice 为 VXLAN 类型，网段为 `10.0.0.0/24`，网关 `10.0.0.1`，测试实例 test-vm 使用该网络获得固定地址 `10.0.0.89`。两张网络通过名为 router 的租户路由器连通，路由器以 provider 作为外部网关，从而把租户网段的出向流量经 SNAT 送到 provider，把入向流量经 DNAT 指向浮动 IP。由于浮动 IP 位于 `192.168.100.0/24`，而实验者的终端位于 `192.168.43.0/24`，跨网段访问还需借助 `/usr/local/sbin/fip-nat.sh` 在宿主机上做一次端口映射，该脚本同时写入 PREROUTING 与 OUTPUT 两条链，避免出现“外部能连、本机连不上”的不对称现象。

| systemd 单元 | 端口 | 角色说明 |
|---|---|---|
| `httpd` | 80、5000、8778 | 同时承载 Horizon、Keystone WSGI 与 Placement WSGI |
| `mariadb` | 3306 | 七个 OpenStack 数据库 |
| `rabbitmq-server` | 5672、15672 | RPC 总线与管理界面 |
| `memcached` | 11211 | 令牌与页面会话缓存 |
| `openstack-glance-api` | 9292 | 镜像服务 |
| `openstack-nova-api` | 8774、8775 | 计算 API 与元数据服务 |
| `openstack-nova-scheduler`、`openstack-nova-conductor` | 无 | 调度与数据库协调，仅通过 RPC 工作 |
| `openstack-nova-compute` | 无 | 调用 libvirt 执行实例操作 |
| `openstack-nova-novncproxy` | 6080 | 把 VNC 转为 WebSocket 供浏览器访问 |
| `neutron-server` | 9696 | 网络 API |
| `neutron-openvswitch-agent`、`neutron-dhcp-agent`、`neutron-l3-agent`、`neutron-metadata-agent` | 无 | 流表、DHCP、路由 NAT、元数据代理 |
| `openvswitch`、`ovs-provider` | 6640 | OVSDB 与自建 provider 网络初始化 |

表 6-5 本项目 OpenStack 相关 systemd 单元与端口

开机行为是 All-in-One 环境最常见的困惑来源。全部 OpenStack 服务均已 `systemctl enable`，因此重启后控制面会自动恢复，br-ex、veth 与端口映射也会通过 `ovs-provider.service` 重建；MariaDB 中保存的控制台密码与浮动 IP 绑定关系同样不会丢失。但虚拟机本身默认不会自动拉起，因为 Nova 的 `resume_guests_state_on_host_boot` 默认为 False，表现为重启后 `openstack server list` 中所有实例都是 `SHUTOFF`。本项目已在 `/etc/nova/nova.conf` 中把该项设为 True，使重启前处于运行态的实例在宿主机启动后自动恢复运行，而重启前本就处于关机状态的实例不受影响。

整个部署过程被收敛为 `scripts/deploy-openstack-aio.sh` 的九个步骤：配置软件仓库、系统环境准备（主机名、SELinux、firewalld、内核转发参数）、基础服务（MariaDB 七库七账号、RabbitMQ 用户、Memcached）、Keystone、Glance、Placement 与 Nova、Neutron（ML2 加 OVS 与四个 agent）、Horizon、云资源与测试虚机。脚本的每一步都以端口监听、命令返回码或 API 可见性作为通过条件，失败即中止并打印日志路径，这种“以可观测结果而非退出码判定成功”的做法，是自动化部署脚本值得借鉴的工程经验。

## 6.8 协作链路的可观测性与故障定位

在六层架构下，故障定位的核心方法是“按链路分段验证、按错误码归类”。OpenStack 的错误码具有相对明确的语义：401 与 403 指向认证与授权，通常出现在 Keystone 与策略层；404 指向资源不存在或 URL 拼接错误；409 指向状态冲突，例如实例正在执行其他任务或并发更新冲突；413 指向请求体过大，本项目在 Horizon 上传大镜像时曾经遇到；500 指向服务内部异常，需要看日志；503 常与“没有可用主机”或下游服务不可用相关。先根据 HTTP 状态码确定嫌疑层，再进入该层日志与数据库，比盲目重启服务有效得多。

```bash
# 全链路自检：认证 → 服务注册 → 计算服务 → 虚拟化 → 网络代理 → 实例
source /root/admin-openrc
openstack token issue -f value -c id            # 1. 认证是否可用
openstack service list -f value -c Name -c Type  # 2. 服务目录是否完整
openstack compute service list                   # 3. nova-* 是否 up/enabled
openstack hypervisor list                        # 4. 计算节点是否被纳入 cell
openstack network agent list                     # 5. 四个网络 agent 是否 alive
openstack server list --all-projects              # 6. 实例状态
openstack resource provider list                 # 7. Placement 是否有资源提供者
ss -lntp | grep -E ':(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)'
```

日志是链路追踪的第二手资料。本项目各服务的日志位于 `/var/log/keystone/keystone.log`、`/var/log/glance/api.log`、`/var/log/nova/nova-api.log`、`nova-scheduler.log`、`nova-conductor.log`、`nova-compute.log`、`/var/log/neutron/server.log` 及各 agent 日志、`/var/log/httpd/openstack-dashboard-error_log`，底层虚拟化与网络错误则常见于 `/var/log/libvirt/qemu/<instance>.log` 与 `/var/log/messages`。同一次请求会在多个服务的日志中出现相同的请求标识或实例 UUID，按实例 UUID 串联日志，可以还原出“API 接受了请求、调度器选了主机、compute 在某个阶段失败”的完整过程。

一个可供复用的排障习惯是“先看状态字段，再看日志，最后看数据面”。状态字段包括 `openstack server show` 中的 `status`、`OS-EXT-STS:task_state`、`OS-EXT-STS:power_state` 与 `OS-EXT-SRV-ATTR:host`，它们分别回答实例处于哪个生命周期阶段、是否有未完成的任务、虚拟机是否在运行、被调度到了哪台主机；日志则回答“为什么”。当状态显示实例已经 ACTIVE 但网络不通时，问题通常已不在控制面，应转向路由器命名空间中的 NAT 规则、br-ex 上的端口与 OVS 流表；当状态停在 BUILD 且 task_state 为 `spawning` 时，则应当直接进入计算节点的日志寻找镜像下载、磁盘创建或 libvirt 定义的错误。这种分层判断可以显著缩短平均修复时间，也构成了后续各章排障案例的共同方法。

从可观测性体系看，本项目还通过 openstack-exporter v1.7.0 暴露 OpenStack 指标：该 exporter 使用 Keystone 凭据调用各服务 API，在 `:9180` 上输出 85 条指标，启动参数中禁用了未部署的卷、对象存储与负载均衡相关采集器，避免因服务不存在而持续报错。Prometheus 每 30 秒抓取一次，规律性指标（如服务存活、实例数量、配额使用）与日志结合，构成了第十四章故障排查与第二十七章指标采集的工程基础。

| 现象 | 首先怀疑的层次 | 优先检查点 |
|---|---|---|
| 命令行报 401 或“需要认证” | 认证层 | `admin-openrc` 中的地址、域名、项目名；Keystone 进程与令牌是否过期 |
| 实例长期停在 BUILD，最终 ERROR | 计算与调度链路 | `nova-compute.log`、镜像是否可下载、Placement 是否还有容量 |
| 创建实例直接返回 NoValidHost | 调度与资源账本 | 过滤器、Placement 库存与分配比例、主机是否 enabled |
| 云主机 ACTIVE 但 ping 不通 | 网络数据面 | Neutron agent 状态、路由器命名空间、OVS 流表、浮动 IP 绑定 |
| Horizon 返回 502 或图标空白 | 接入层 | httpd 是否正常、静态资源是否完成收集与压缩 |
| 上传镜像返回 413 或前端报脚本错误 | 接入层与镜像层 | httpd 的 `LimitRequestBody` 限制、Glance 状态与存储空间 |
| 宿主机重启后实例全部 SHUTOFF | 计算层配置 | `resume_guests_state_on_host_boot` 是否生效 |

表 6-6 按调用链路整理的常见故障定位表

## 本章小结

本章从版本体系与设计哲学入手，建立了 OpenStack 的整体认知：它是由多个独立项目组成的联邦，坚持 API 优先、状态外置、松耦合与显式依赖四项原则；在 Antelope 单机环境中，Keystone、Placement 与 Horizon 由同一个 httpd 以 WSGI 方式承载，Nova、Neutron、Glance 以独立进程运行，MariaDB、RabbitMQ 与 Memcached 构成共享底座。随后本章拆解了三种协作机制：需要即时结果的操作用 REST 同步调用，耗时任务用 RabbitMQ 上的 AMQP RPC（cast 与 call 两种模式），持久状态写入各自独立的数据库，并以七个库的分工和 Cell v2 结构说明了数据边界。服务目录部分解释了“无集中网关”的服务发现方式，并通过 CloudOps 的 `_endpoint` 与 `_call` 代码说明客户端如何按类型查目录、按项目拼接 URL。最后，本章沿一次实例创建请求走完全链路，给出了 systemd 单元清单、开机恢复行为以及按状态码分层定位故障的方法。后续各章将在这张“地图”上逐区展开：第七章讲令牌如何产生与校验，第八章讲镜像如何被制作、上传与下载，第九章讲实例生命周期的细节，第十章讲 Placement 的资源账本与配额。

## 思考与实践

1. 结合图 6-1 与图 6-2，说明在一次实例创建过程中，Keystone、RabbitMQ、MariaDB 分别被访问了哪些内容；如果 RabbitMQ 服务停止，哪些操作会立即失败，哪些操作会延迟表现为中间状态？
2. 假设 `openstack server create` 返回 500，而 `nova-api.log` 中记录了 `NoValidHost`，请从 API 层、调度层、资源账本层与数据库层分别列出至少一项需要核对的证据，并说明为什么该错误不会出现在 `nova` 库的实例表中。
3. 对比 REST 同步调用与 AMQP cast 在超时处理上的差异。若把 `rpc_response_timeout` 从 60 秒调小到 15 秒，在 QEMU 软件模拟的慢速环境中可能引发哪些误判？
4. 实践：在本项目主机上执行 6.8 节的自检命令，记录输出；然后手工删除服务目录中某个服务的 public 端点（可在测试后恢复），观察 `openstack` 命令与 CloudOps 接口的报错差异，并解释原因。
5. 实践：阅读 `scripts/deploy-openstack-aio.sh` 中步骤 4 至步骤 6，找出至少三处“幂等处理”，说明如果去掉这些处理，重复执行脚本可能出现什么后果。

