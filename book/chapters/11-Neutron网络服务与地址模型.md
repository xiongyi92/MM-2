# 第 11 章 Neutron 网络服务与地址模型

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

在 OpenStack 的六个核心服务中，Neutron（代号 Networking，2023.1 Antelope 版本为 22.1.0）承担着把"网络"从物理设备抽象为可编程资源的关键职责。它向上以 REST API 的形式暴露网络、子网、端口、路由、浮动 IP 与安全组，向下通过插件与代理把抽象模型翻译成 Open vSwitch 流表、Linux 网络命名空间、dnsmasq 进程和 iptables 规则。如果说 Nova 决定了"计算在哪里发生"，那么 Neutron 就决定了"计算如何互联"。理解 Neutron，既是理解私有云东西向与南北向流量的前提，也是后续学习 Open vSwitch 数据面、容器网络与云管平台拓扑可视化的基础。

本章以本项目单机 All-in-One 环境（主机 `192.168.43.5`，openEuler 24.03 LTS-SP2）为真实案例展开。该环境只使用一块物理网卡 `ens33`，因此没有采用传统的"把物理网卡桥接到 br-ex"的做法，而是用一对 veth 设备构造出独立的 provider 网络 `192.168.100.0/24`，再借助 iptables MASQUERADE 借用管理网出口；租户侧则使用 VXLAN 类型的自服务网络 `10.0.0.0/24`，通过路由器与外部网络互通。这套"扁平外部网络 + 覆盖租户网络"的组合，覆盖了 Neutron 最典型的两类地址模型，也集中暴露了单机实验环境特有的工程取舍。

**学习目标**

1. 理解 Neutron 的 API 层、插件层与代理层三层架构，掌握 `neutron-server` 与四类代理进程的职责边界。
2. 掌握 network、subnet、port、router、floating IP、security group 六大资源对象的字段语义与相互关系，建立完整的地址模型。
3. 理解 ML2 插件中 type driver 与 mechanism driver 的分工，能够读懂 `ml2_conf.ini` 与 `openvswitch_agent.ini` 的关键配置项。
4. 掌握本项目 provider 扁平网络 `192.168.100.0/24` 与租户 VXLAN 网络 `10.0.0.0/24` 的设计依据、创建命令与地址规划。
5. 理解 DHCP 代理、元数据代理与 L3 代理在 Linux 网络命名空间中的实现机制，能够进入命名空间排查问题。
6. 能够结合 `openstack network agent list`、`ip netns`、OVS 命令与 Neutron 日志，对实例无地址、元数据不可达、路由端口异常等故障进行系统化定位。

**关键词**：Neutron；ML2；type driver；mechanism driver；provider 网络；VXLAN；DHCP 代理；元数据代理；网络命名空间；浮动 IP；安全组

## 11.1 Neutron 的定位与三层架构

### 11.1.1 为什么需要独立的网络服务

在 Neutron 出现之前，OpenStack 的网络能力由 Nova 内置的 `nova-network` 提供，只支持扁平网络和 VLAN 两种简单模型，既无法为租户提供自定义拓扑，也难以对接异构的物理网络设备。Neutron 把网络能力从计算服务中剥离出来，形成独立的"网络即服务"组件，其设计目标可以概括为三点：第一，用一套统一的资源模型描述二层网络与三层路由；第二，用插件机制屏蔽底层网络设备的差异，使同一套 API 既能驱动 Open vSwitch，也能驱动厂商的硬件交换机；第三，让租户在项目范围内自助创建网络、划分子网、配置路由与安全策略，而无需管理员逐台修改设备。

对本项目而言，Neutron 的价值尤为直观：平台同时需要一张"虚拟机可以直连的扁平等价网络"（承载三台 Kubernetes 节点 `192.168.100.101`～`192.168.100.103`）和一张"隔离的租户自服务网络"（承载 `test-vm`，固定 IP `10.0.0.89`，并通过浮动 IP `192.168.100.150` 对外暴露）。这两类网络恰好对应 Neutron 的 flat 与 vxlan 两种 type driver，也对应 provider 网络与 tenant 网络两种角色。

### 11.1.2 三层架构：API、插件与代理

Neutron 的进程模型可以划分为三层。上层是 `neutron-server`，它监听 9696 端口，加载 ML2 核心插件与 router 服务插件，对外提供 REST API；请求先经 Keystone 校验 `X-Auth-Token`，再写入 MariaDB 中的 `neutron` 库。中层是"插件与驱动"的逻辑层，包括 ML2 的 type driver（负责 flat、vlan、vxlan 等网络类型）和 mechanism driver（负责把端口绑定下发给具体的转发实现），在本项目中 mechanism driver 为 `openvswitch`。下层是运行在主机上的四类代理：`neutron-openvswitch-agent` 负责与 OVSDB 交互、下发流表；`neutron-dhcp-agent` 负责在命名空间中运行 dnsmasq 分配地址；`neutron-l3-agent` 负责路由器命名空间与 NAT；`neutron-metadata-agent` 负责把实例对 `169.254.169.254` 的请求代理到 Nova 的元数据服务。

`neutron-server` 与各代理之间并不直接建立连接，而是通过 RabbitMQ 的 RPC 总线通信：服务端把网络、子网、端口、路由的变更事件投递到 `neutron` 交换机，代理消费后执行实际配置并回报状态。代理的存活状态由周期性的心跳 RPC 维持，管理员执行 `openstack network agent list` 时看到的 `Alive` 字段即为心跳判定结果。除此之外，`neutron-server` 还配置了 `notify_nova_on_port_status_changes = true` 与 `notify_nova_on_port_data_changes = true`，当端口状态变化时会回调 Nova API 的 `/os-server-external-events` 接口，使实例的网络状态与计算状态保持一致。这条反向通知链路解释了为什么"端口从 ACTIVE 变为 DOWN"会在实例事件中留下痕迹。

```text
                     ┌──────────────────────────────────────────────┐
                     │  Neutron REST API  (neutron-server :9696)    │
                     │  core_plugin=ml2   service_plugins=router    │
                     └───────┬───────────────┬──────────────┬───────┘
                             │ SQL           │ AMQP RPC     │ WSGI 校验
                             ▼               ▼              ▼
                    ┌──────────────┐  ┌────────────┐  ┌──────────────┐
                    │ MariaDB      │  │ RabbitMQ   │  │ Keystone     │
                    │ neutron 库   │  │ :5672      │  │ :5000        │
                    └──────────────┘  └─────┬──────┘  └──────────────┘
                                            │ 分发配置
              ┌──────────────┬──────────────┼──────────────┬──────────────────┐
              ▼              ▼              ▼              ▼                  ▼
      ┌─────────────┐ ┌─────────────┐ ┌─────────────┐ ┌────────────────┐
      │ OVS agent   │ │ DHCP agent  │ │ L3 agent    │ │ Metadata agent │
      │ br-int/br-ex│ │ qdhcp-* ns  │ │ qrouter-* ns│ │ unix socket    │
      │ VXLAN 隧道  │ │ dnsmasq     │ │ iptables NAT│ │ → nova :8775   │
      └─────────────┘ └─────────────┘ └─────────────┘ └────────────────┘
```

*图 11-1 Neutron 三层架构与代理分工示意*

### 11.1.3 本项目的进程与端口

在本项目中，Neutron 相关组件由 `scripts/06-neutron.sh` 与一键脚本 `scripts/deploy-openstack-aio.sh` 的第 7 步共同部署。`neutron-server` 的 `bind_host` 绑定在管理网地址 `192.168.43.5`、`bind_port = 9696`，日志写入 `/var/log/neutron/server.log`；四个代理作为独立的 systemd 单元运行，状态目录为 `/var/lib/neutron`，锁目录为 `/var/lib/neutron/tmp`。下表汇总了本环境的 Neutron 进程与对应配置。

| systemd 单元 | 进程角色 | 关键配置 | 作用 |
|---|---|---|---|
| `neutron-server` | API 与插件 | `/etc/neutron/neutron.conf`、`/etc/neutron/plugin.ini` | 提供 9696 REST API，读写 `neutron` 库，向代理下发配置 |
| `neutron-openvswitch-agent` | L2 代理 | `/etc/neutron/plugins/ml2/openvswitch_agent.ini` | 管理 br-int/br-ex 端口，下发流表，维护 VXLAN 隧道 |
| `neutron-dhcp-agent` | 地址分配 | `/etc/neutron/dhcp_agent.ini` | 在每个租户网络的 `qdhcp-*` 命名空间中运行 dnsmasq |
| `neutron-l3-agent` | 三层与 NAT | `/etc/neutron/l3_agent.ini` | 创建 `qrouter-*` 命名空间，配置 `qg-`/`qr-` 接口与 SNAT/DNAT |
| `neutron-metadata-agent` | 元数据代理 | `/etc/neutron/metadata_agent.ini` | 把实例请求转发到 Nova metadata（`192.168.43.5:8775`） |
| `ovs-provider.service` | 自建基础设施 | `/usr/local/sbin/ovs-provider-up.sh` | 幂等创建 br-ex、veth 对、NAT 规则并重放端口映射 |

值得注意的是，`/etc/neutron/plugin.ini` 是指向 `/etc/neutron/plugins/ml2/ml2_conf.ini` 的符号链接，`neutron-db-manage` 在升级数据库时需要同时传入 `neutron.conf` 与 `ml2_conf.ini` 两个配置文件，这正是部署脚本中该命令的写法来源。`ovs-provider.service` 并不属于 Neutron 包，而是本项目为单网卡环境补充的 oneshot 单元，它排在 `openvswitch.service` 之后启动，保证 br-ex 与 veth 在 OVS 就绪后立即存在，否则 OVS agent 会因为 `bridge_mappings` 指向的网桥不存在而无法绑定 provider 网络。

## 11.2 核心资源对象与地址模型

### 11.2.1 六大资源对象的语义

Neutron 的数据模型以"网络—子网—端口"为核心，再叠加"路由—浮动 IP—安全组"扩展能力。network 表示一个二层隔离域，它决定了广播域的边界；subnet 表示一个 IPv4/IPv6 地址段，承载 CIDR、网关、地址池与 DNS 等配置；port 表示网络上的一个可插拔接入点，是实例、路由接口、DHCP 服务、浮动 IP 真正占用的对象；router 通过若干 `router_interface` 端口把多个子网连接起来，并通过 `router_gateway` 端口接入外部网络；floating IP 是挂在外部网络上的可漂移地址，通过 DNAT/SNAT 与某个端口绑定；security group 则是一组作用于端口的规则集合。理解这些对象的字段语义，是阅读 API 返回值和定位"地址为什么不按预期分配"的基础。

| 资源对象 | 命令入口 | 关键字段 | 本项目实例 |
|---|---|---|---|
| network | `openstack network create/show/list` | `provider:network_type`、`provider:physical_network`、`router:external`、`shared`、`status` | `provider`（flat、外部、共享）、`selfservice`（vxlan、租户） |
| subnet | `openstack subnet create/show` | `cidr`、`gateway_ip`、`allocation_pool`、`dns_nameservers`、`enable_dhcp`、`ip_version` | `provider-subnet`（192.168.100.0/24，关闭 DHCP）、`selfservice-subnet`（10.0.0.0/24，DNS 223.5.5.5） |
| port | `openstack port create/show` | `mac_address`、`fixed_ips`、`device_id`、`device_owner`、`binding:vif_type`、`status` | 实例端口（`compute:nova`）、DHCP 端口（`network:dhcp`）、路由接口与网关端口 |
| router | `openstack router create/show` | `admin_state_up`、`external_gateway_info`、`status`、`distributed` | `router`（外部网关指向 `provider`，接口挂 `selfservice-subnet`） |
| floating ip | `openstack floating ip create/list` | `floating_ip_address`、`fixed_ip_address`、`port_id`、`status` | `192.168.100.150` 绑定 `test-vm` 的固定 IP `10.0.0.89` |
| security group | `openstack security group rule create` | `direction`、`protocol`、`port_range_min/max`、`remote_ip_prefix`、`security_group_id` | `default` 组内 icmp 与 tcp/22 放行规则 |

### 11.2.2 地址分配的两条主线：fixed IP 与 floating IP

Neutron 的地址模型有两条主线。第一条是"固定 IP"（fixed IP），它是实例端口在所属子网内由 Neutron 自动从地址池中分配的地址，也是实例真正的配置地址。第二条是"浮动 IP"（floating IP），它是从外部网络子网的地址池中分配的地址，本身并不配置在实例内部，而是通过 L3 代理的 NAT 规则映射到某个固定 IP。因此同一台实例在网络中会同时呈现两个身份：对内的 `10.0.0.89` 和对外的 `192.168.100.150`。这一设计牺牲了一定的地址效率，换来了租户地址空间与物理地址空间彻底解耦的好处：不同租户的 `10.0.0.0/24` 可以重叠，只要它们不接入同一个路由或通过 NAT 出入口，正如本环境 `neutron.conf` 中 `allow_overlapping_ips = true` 所允许的那样。

固定 IP 的分配遵循"先到先得 + 最久未使用"的顺序：Neutron 为每个新建子网维护一个分配池列表，创建端口时从中挑选可用地址，删除端口后地址释放但不会立刻被复用。这也解释了一个常见现象：反复创建删除实例后，新实例拿到的 IP 会跳到 `10.0.0.89` 这类较高的地址，而非从 `10.0.0.2` 重新开始。本环境中 `provider-subnet` 明确把地址池限定为 `start=192.168.100.100,end=192.168.100.200`，原因是 `192.168.100.1` 已经被内核侧的 `veth-host` 占用作为网关，`192.168.100.101`～`103` 由三台 Kubernetes 节点以静态方式占用，把浮动 IP 与未使用的地址区间限定在 100～200 可以避免与这些已知地址冲突。

### 11.2.3 端口是数据面的落脚点

在所有资源对象中，port 是最接近数据面的一个。每一个 port 都有一个由 Neutron 生成的 MAC 地址和一个或多个 fixed IP，并带有 `device_owner` 标记其使用者。`device_owner` 的取值决定了端口由谁创建、由谁绑定、可以在哪里看到它：`compute:nova` 是实例端口；`network:dhcp` 是 DHCP 代理为分配地址而创建的端口；`network:router_interface` 是路由器接入租户子网的内部端口（对应命名空间中的 `qr-*`）；`network:router_gateway` 是路由器接入外部网络的外部端口（对应 `qg-*`）；`network:floatingip` 则是浮动 IP 在外部网络上的占位端口。CloudOps 的网络拓扑模块正是按照 `device_owner` 对这些端口分类，再与实例、网络、路由节点组装成图的。

端口的 `status` 字段有 `ACTIVE`、`DOWN`、`BUILD`、`ERROR` 四种取值，它反映的是端口是否已成功绑定到计算节点与虚拟交换机。创建实例后端口长期停留在 `DOWN`，通常意味着 `neutron-openvswitch-agent` 没有收到绑定事件，或者计算节点的 `vif_type` 与 OVS 端口类型不匹配；此时实例可能已经处于 ACTIVE，但对外表现为网络不通。把 `openstack port show <id>` 中的 `binding:host_id`、`binding:vif_type` 与 OVS 的 `ovs-vsctl show` 对照，是定位这类问题的第一手方法。

## 11.3 ML2 插件与 mechanism driver

### 11.3.1 type driver 与 mechanism driver 的分工

ML2（Modular Layer 2）是 Neutron 的默认核心插件，它把原本耦合在单一插件里的"网络类型"与"实现方式"拆成两个正交维度。type driver 负责管理某一种二层网络类型的语义，例如 flat 类型只有 `physical_network` 一个标签，vlan 类型需要分配 VLAN ID，vxlan 类型需要分配 24 位的 VNI；mechanism driver 负责把 Neutron 的资源模型翻译为具体转发设备的配置，例如 `openvswitch` 驱动把端口映射为 br-int 上的 OVS 端口并下发流表，`linuxbridge` 驱动则映射为 Linux 网桥。二者组合，才构成一个可运行的网络实现。

这种拆分带来的直接好处是"租户网络类型"与"承载机制"可以独立选择。本项目在 `ml2_conf.ini` 中写的是：

```ini
[ml2]
type_drivers = flat,vlan,vxlan
tenant_network_types = vxlan
mechanism_drivers = openvswitch
extension_drivers = port_security

[ml2_type_flat]
flat_networks = provider

[ml2_type_vxlan]
vni_ranges = 1:1000

[securitygroup]
enable_security_group = true
firewall_driver = neutron.agent.firewall.NoopFirewallDriver
```

这段配置可以逐行解读：`type_drivers` 启用了三种类型驱动，但 `tenant_network_types` 限定租户在创建网络时默认只能选择 `vxlan`；`mechanism_drivers` 只启用 `openvswitch`，因此所有端口绑定都通过 OVS 完成；`extension_drivers = port_security` 开启端口安全扩展，使每个端口可以携带 MAC/IP 白名单属性（尽管在 Noop 防火墙驱动下这些属性不会被强制执行）；`flat_networks = provider` 声明系统中存在名为 `provider` 的扁平物理网络；`vni_ranges = 1:1000` 把可用的 VXLAN 网络标识限制在 1 到 1000 之间。

### 11.3.2 从配置到端口的绑定链

当管理员创建一个 VXLAN 租户网络时，ML2 会从 `vni_ranges` 中分配一个 VNI（本项目第一个租户网络分配的 VNI 为 1），并把它写入数据库。当 Nova 创建实例、Neutron 为实例创建端口时，`neutron-server` 向 `neutron-openvswitch-agent` 发送端口配置 RPC，代理在本地执行的逻辑包括：确认 `bridge_mappings` 中声明的物理网络映射存在，为二层的"网络分段"建立或复用本地 OVS 端口，为目标实例端口准备接入位置；如果是 VXLAN 网络，还要根据 `local_ip` 计算出本机的隧道端点，并把远端 VTEP 信息写入隧道表。代理执行完成后回报端口状态，Neutron 再把状态同步给 Nova。

`openvswitch_agent.ini` 中的三个配置项与上述过程直接相关：

```ini
[ovs]
bridge_mappings = provider:br-ex
local_ip = 192.168.43.5

[agent]
tunnel_types = vxlan
l2_population = false
```

`bridge_mappings = provider:br-ex` 表示"逻辑物理网络 `provider` 由 OVS 网桥 `br-ex` 承载"，这与 `ml2_conf.ini` 中的 `flat_networks = provider` 以及创建外部网络时的 `--provider-physical-network provider` 三处名称必须严格一致，任何一处不一致都会导致端口绑定失败并报 "Unable to find physical network" 或端口停留在 DOWN。`local_ip = 192.168.43.5` 指定本机 VXLAN 隧道端点地址；`tunnel_types = vxlan` 声明本代理承接 VXLAN 类型；`l2_population = false` 表示关闭 L2 Population，此时广播、未知单播与组播流量需要依赖组播组或泛洪传播，而不是通过控制面预先下发 FDB 表项。在单机环境下没有远端 VTEP，这个选项的差异不会体现；一旦扩展为多计算节点，关闭 L2 Population 会带来更明显的泛洪开销，届时需要把本项改为 `true` 并确保各节点 `local_ip` 互通，这属于本书第 12 章讨论的数据面扩展内容。

### 11.3.3 扩展驱动与陷阱

`extension_drivers = port_security` 是 ML2 常用的扩展，它为端口增加了 `port_security_enabled`、`security_groups` 等属性，并与后面的安全组机制联动。需要注意的是，扩展驱动只负责"让 API 接受并保存这些属性"，真正的流量过滤由防火墙驱动完成。本项目的 `firewall_driver` 配置为 `neutron.agent.firewall.NoopFirewallDriver`，且 Nova 侧的 `nova.conf` 同样配置了 `nova.virt.firewall.NoopFirewallDriver`，两者配合的语义是"安全组规则可以创建、查询、绑定，但不做实际的包过滤"。这是实验环境为了保证无 KVM 条件下链路连通而做的妥协，其后果与恢复方法将在 11.5 节与第 15 章详细讨论。

## 11.4 本项目的网络设计与地址模型

### 11.4.1 单网卡约束下的设计选择

本项目的物理主机是一台 VMware 虚拟机，只有一块网卡 `ens33`，地址为 `192.168.43.5`，这块网卡同时承载 SSH 管理连接、Horizon 访问、Kubernetes API 端口映射等全部入口流量。如果按照标准做法把 `ens33` 桥接到 OVS 的 `br-ex`，一旦网桥配置错误，主机就会失去网络连接，只能通过 VMware 控制台恢复，风险不可接受。为此项目选择了"不动物理网卡"的方案：用 `ip link add veth-ex type veth peer name veth-host` 创建一对 veth 设备，把 `veth-ex` 挂到 `br-ex` 上，把 `veth-host` 留在内核协议栈中并配置 `192.168.100.1/24`。这样 `br-ex` 一侧构成了一张完全独立的扁平网络 `192.168.100.0/24`，其网关就是内核侧 `veth-host` 上的 `192.168.100.1`，而该网段访问 `192.168.43.0/24` 或其他网段时，由主机上的 iptables `POSTROUTING MASQUERADE` 借用 `ens33` 出口。

这一设计带来了三个直接后果，需要在地址规划时明确。第一，provider 网络的网段与管理网无关，因此不能把 `ens33` 的地址直接当作浮动 IP 使用，跨网段访问浮动 IP 必须在主机上做端口映射（详见第 12 章的 `fip-nat.sh`）。第二，`192.168.100.0/24` 的默认网关 `192.168.100.1` 由 `veth-host` 持有，所以创建子网时把网关显式设为 `192.168.100.1`，并把地址池避开 1～99 区间，以免与主机地址冲突。第三，由于 provider 子网关闭了 DHCP，实例若直接接入该网络，必须由镜像或配置管理系统注入静态地址；本项目中的三台 Kubernetes 节点正是通过 cloud-init 的静态网络配置接入 `192.168.100.101`～`103`。

### 11.4.2 provider 外部网络：扁平 192.168.100.0/24

provider 网络承担"外部网络"的角色，既用于浮动 IP 的分配，也用于承载需要直接暴露的实例。它的创建命令来自 `scripts/07-network-image.sh` 与一键脚本第 9 步，核心参数如下：

```bash
# 1) 创建共享的外部扁平网络，物理网络名为 provider，对应 br-ex
openstack network create --share --external \
  --provider-physical-network provider --provider-network-type flat provider

# 2) 创建子网：关闭 DHCP，指定网段、网关与浮动 IP 分配池
openstack subnet create --network provider --no-dhcp \
  --subnet-range 192.168.100.0/24 --gateway 192.168.100.1 \
  --allocation-pool start=192.168.100.100,end=192.168.100.200 provider-subnet
```

这里 `--share` 让网络对所有项目可见，`--external` 把网络标记为 `router:external`，这是路由器能够把外部网关挂在上面的前提；`--no-dhcp` 则避免 Neutron 在这张扁平网络上启动 dnsmasq。之所以要关闭 DHCP，是因为扁平网络上可能同时存在主机地址、Kubernetes 节点地址等"非 Neutron 分配"的地址，如果 Neutron 再启动一个 DHCP 服务去分配 100～200 区间，会与人工规划的地址产生冲突，也会在 `br-ex` 上引入额外的 `qdhcp-*` 命名空间。浮动 IP 的地址池限定在 `.100`～`.200`，本环境实际使用的浮动 IP 是 `192.168.100.150`。

### 11.4.3 租户自服务网络：VXLAN 10.0.0.0/24

租户网络用于验证 Neutron 的覆盖网络能力，也是 `test-vm` 所接入的网络。创建时不需要指定 provider 属性，Neutron 会按 `tenant_network_types = vxlan` 自动选择 VXLAN 类型，并从 `vni_ranges` 中分配 VNI：

```bash
# 3) 租户自服务网络（默认走 VXLAN，VNI 由 vni_ranges 自动分配）
openstack network create selfservice
openstack subnet create --network selfservice \
  --subnet-range 10.0.0.0/24 --gateway 10.0.0.1 \
  --dns-nameserver 223.5.5.5 selfservice-subnet

# 4) 路由器：外部网关挂在 provider 上，把 selfservice 子网接入路由
openstack router create router
openstack router set router --external-gateway provider
openstack router add subnet router selfservice-subnet
```

子网的 DNS 服务器显式指定为 `223.5.5.5`，实例启动后通过 DHCP 获得地址、网关与 DNS，从而可以解析外网域名。路由器 `router` 的设置分两步：`--external-gateway provider` 在 provider 网络上创建 `router_gateway` 端口（命名空间中的 `qg-*`），`add subnet` 在 `selfservice-subnet` 上创建 `router_interface` 端口并占用 `10.0.0.1`（命名空间中的 `qr-*`）。这两步完成后，路由器的 `status` 变为 `ACTIVE`，租户网络的实例才具备访问外部网络的基础。

### 11.4.4 地址规划总表与冲突边界

把上述设计汇总为地址规划表，可以清晰看到不同网络段之间的职责与边界，也为后续排查地址冲突提供了依据。

| 网络 / 网段 | 类型 | 网关 | 地址池 / 已用地址 | 用途与边界说明 |
|---|---|---|---|---|
| `192.168.43.0/24` | 管理网（ens33） | 上游 VMware NAT | 主机 `192.168.43.5` | 管理入口；不归 Neutron 管理 |
| `192.168.100.0/24` | provider（flat，br-ex） | `192.168.100.1`（veth-host） | 浮动 IP 池 `.100`～`.200`；节点 `.101`～`.103`；test-vm 浮动 IP `.150` | 外部网络；关闭 DHCP；节点使用静态地址 |
| `10.0.0.0/24` | selfservice（VXLAN，VNI=1） | `10.0.0.1`（qr-*） | DHCP 由 `qdhcp-*` 分配；test-vm 固定 IP `10.0.0.89` | 租户网络；需经 router 才能出网 |
| `169.254.169.254/32` | 元数据链路本地地址 | — | — | 由命名空间内 iptables 重定向到元数据代理 |
| `10.244.0.0/16` | Kubernetes Pod CIDR（Flannel） | — | 节点上 Pod 地址 | 位于虚拟机内部，与 Neutron 无直接关系 |
| `10.96.0.0/12` | Kubernetes Service CIDR | — | ClusterIP | 同上，由 kube-proxy 实现 |

从表中可以看出一个值得强调的边界：provider 网络与浮动 IP 池虽然处于 `192.168.100.0/24`，但真正对外可路由的地址是管理网的 `192.168.43.5`。外部主机想访问浮动 IP `192.168.100.150`，必须先由主机把某个端口映射过去，这一映射在 11.8 节与第 12 章给出完整说明。另外，租户网络与 Kubernetes Service CIDR 都使用 `10.x` 私网地址，但二者位于不同的隔离域（前者在 Neutron 的 VXLAN 与路由命名空间中，后者在虚拟机的 kube-proxy 规则中），只要不发生路由泄露就不会冲突；如果将来把两者打通，需要重新审视地址规划。

### 11.4.5 扁平网络与租户网络的能力对比

两种网络在能力上的差异，决定了它们在本项目中的分工，也决定了排障时的关注点不同。

| 对比维度 | provider（flat） | selfservice（VXLAN） |
|---|---|---|
| 二层隔离 | 无，共享同一广播域 | 按 VNI 隔离，租户网络彼此独立 |
| 地址分配方式 | 关闭 DHCP，由使用方静态配置或由 Neutron 直接分配 | DHCP 代理自动分配，支持 DNS 下发 |
| 是否经过路由器 | 不必须；可直连实例 | 东西向同网段不经过路由器；南北向必须经过 |
| 数据面路径 | 实例 → br-int → br-ex → veth | 实例 → br-int →（VXLAN 封装）→ qr-* → qrouter → qg-* → br-ex |
| 本环境用途 | 浮动 IP 池、Kubernetes 节点网络 | `test-vm` 固定地址网络、验证 ML2 覆盖网络 |
| 扩展性 | 受物理网络 VLAN 规划限制 | 单机无隧道流量；多节点时隧道端点互通即可扩展 |

这一对比也说明了为什么本项目用两种网络而不是只用一种：Kubernetes 节点需要的是稳定的、可直接互通的三层地址（静态 `192.168.100.101`～`103`），扁平网络最直接；而 `test-vm` 需要验证租户自助、DHCP、路由与浮动 IP 的完整链路，VXLAN 自服务网络更贴近真实私有云的租户模型。

## 11.5 DHCP、元数据与 L3 代理

### 11.5.1 DHCP 代理与 qdhcp 命名空间

租户网络上的实例之所以能"开机即有地址"，依赖的是 `neutron-dhcp-agent`。该代理为每一个开启 DHCP 的子网创建一个独立的 Linux 网络命名空间，命名为 `qdhcp-<网络 ID>`，在命名空间中放入一个 tap 设备接入 OVS 的 `br-int`，并启动一个 `dnsmasq` 进程监听 67/68 端口。由于每个命名空间拥有独立的网络栈，dnsmasq 只能看到自己所属的那张网络，不同租户网络的 DHCP 广播不会相互干扰，这正是"用命名空间替代 VLAN 实现隔离"的典型做法。

本项目的 `dhcp_agent.ini` 只有四项配置，但每一項都影响行为：

```ini
[DEFAULT]
interface_driver = openvswitch
dhcp_driver = neutron.agent.linux.dhcp.Dnsmasq
enable_isolated_metadata = true
force_metadata = true
```

`interface_driver = openvswitch` 表示 DHCP 端口的 tap 设备直接由 OVS 驱动挂到 `br-int`，而不是挂到 Linux 网桥；`dhcp_driver` 指定使用 dnsmasq 作为地址服务实现；`enable_isolated_metadata = true` 允许未连接路由器的隔离网络也能获得元数据服务；`force_metadata = true` 则强制 DHCP 代理为网络提供元数据通道，即使该网络已经接入路由器也不跳过。对于本项目这类"路由器 + DHCP 并存"的典型拓扑，正是 `force_metadata = true` 保证了 `test-vm` 能通过 DHCP 命名空间拿到注入的 SSH 公钥。若该项为 `false` 且网络已挂路由，元数据请求会交给 L3 命名空间处理，两种路径本身都能工作，但排障时观察到的命名空间会不同，所以本项目将其显式固定为 `true` 并实测通过。

dnsmasq 的运行时文件位于 `/var/lib/neutron/dhcp/<网络 ID>/` 目录，其中 `opts` 记录下发给实例的 DHCP 选项（租约时长、网关、DNS、元数据主机路由等），`leases` 记录已分配的租约与到期时间。检查某个网络的 DHCP 是否正常，可以执行 `ip netns exec qdhcp-<ID> ps -ef | grep dnsmasq` 确认进程存在，再查看 `opts` 文件确认 121 类无类别静态路由是否指向 `169.254.169.254`。如果实例已进入 ACTIVE 却没有地址，首先应确认 `neutron-dhcp-agent` 是否处于 `:-)` 状态，其次检查 `qdhcp-*` 命名空间内的 tap 端口是否 UP，最后核对子网的 `enable_dhcp` 是否为真。本项目的 `provider-subnet` 显式关闭了 DHCP，因此不会出现 `qdhcp-*` 命名空间，这一"没有命名空间"的预期行为不应被误判为故障。

### 11.5.2 元数据链路：从 169.254.169.254 到 Nova

实例启动时，cloud-init 会向 `http://169.254.169.254/openstack/latest/meta_data.json` 请求实例元数据，以获取主机名、SSH 公钥、网络配置等信息。这个链路本地地址在实例内部看起来是"网络中某一台服务器"，实际上没有任何物理设备持有它，而是由 Neutron 在命名空间层面做透明重定向。完整链路可以拆成六跳：实例发出对 `169.254.169.254:80` 的 TCP 请求；请求经实例网卡与 `br-int` 到达 `qdhcp-*` 命名空间；命名空间内的 iptables 规则把目标地址重定向到本地元数据代理端点（本项目文档将其描述为指向 Unix socket `/var/lib/neutron/metadata_proxy`）；`neutron-metadata-agent` 校验请求来源网络的合法性后，以 HTTP 客户端身份访问 `http://192.168.43.5:8775/openstack/latest/meta_data.json`；Nova 的 metadata API 根据请求头中的 `X-Metadata-Proxy-Shared-Secret` 与实例 ID 返回对应实例的数据；响应沿原路返回实例。

这条链路最容易被忽略的配置是两个共享密钥必须一致：`nova.conf` 的 `[neutron]` 段中 `service_metadata_proxy = true` 与 `metadata_proxy_shared_secret`，必须与 `metadata_agent.ini` 中的 `metadata_proxy_shared_secret` 完全相同。部署脚本用同一个 `META_SECRET` 变量同时写入两个文件，避免了人工维护时的漂移。如果两者不一致，元数据请求会被 Nova 以 401 拒绝，`neutron-metadata-agent` 的日志会出现与 Nova 通信失败的记录，而实例侧的表现则是"密钥对已绑定、实例已启动，但 SSH 公钥没有被注入，无法用私钥登录"。这类故障在实例内部往往没有任何报错，需要从服务端日志反查。验证元数据链路是否工作的直接方法是在实例内执行 `curl -s http://169.254.169.254/openstack/latest/meta_data.json | head`，或者从主机侧查看 `qdhcp-*` 命名空间的 iptables 规则与 `br-int` 上的 DHCP 端口。

### 11.5.3 L3 代理与 qrouter 命名空间

租户网络与外部网络之间隔着 `neutron-l3-agent`。本项目的 `l3_agent.ini` 配置为：

```ini
[DEFAULT]
interface_driver = openvswitch
external_network_bridge =
agent_mode = legacy
```

`external_network_bridge` 留空是一个关键细节：留空意味着由 L3 代理自己把 `qg-*` 端口作为 OVS 端口直接挂到 `br-int`，再依靠 OpenFlow 规则把外部网段的流量引导到 br-ex，而不是像旧版本那样把 `qg-*` 挂到某个固定的外部网桥。这一写法与 ML2/OVS 机制一致，避免出现"qg 端口在其他网桥上、br-ex 看不到浮动的流量"这类问题。`agent_mode = legacy` 表示使用传统的命名空间路由模式而非 DVR（分布式虚拟路由），这与单机环境完全匹配——所有路由器都集中在一台主机上，没有必要引入 DVR 的额外复杂性。

当路由器被创建并配置外部网关后，L3 代理会创建 `qrouter-<路由器 ID>` 命名空间。该命名空间内有两个关键接口：`qr-*` 是接入租户子网的内部口，地址为 `10.0.0.1`；`qg-*` 是接入 provider 网络的外部口，地址是路由器在 `192.168.100.0/24` 上占用的一个地址。命名空间同时还承载路由表与 iptables 的 nat/filter 表：南北向访问浮动 IP 时，`PREROUTING` 链中的 DNAT 规则把目的地址从浮动 IP 改写为实例的固定 IP；回程流量在 `float-snat` 链中被交回；租户实例主动访问外网时，`POSTROUTING` 链把源地址转换为 `qg-*` 的地址（或经主机 MASQUERADE 继续转换）。这些规则统一以 `neutron-l3-agent-` 前缀命名，因此可以用 `ip netns exec qrouter-<ID> iptables -t nat -L -n` 一次性观察全部转换规则，再用 `conntrack -L` 观察连接跟踪状态。第 12 章将从数据面的角度重新审视这一段路径。

## 11.6 端口、安全组与防火墙驱动

### 11.6.1 安全组的工作模型

安全组是 Neutron 在实例端口上提供的、有状态的包过滤能力。每个端口可以绑定一个或多个安全组，规则的匹配维度包括方向（ingress/egress）、协议（tcp/udp/icmp/any）、端口范围、远端 IP 前缀，以及远端安全组 ID。由于其"有状态"特性，只需放行请求方向的流量，回程会被连接跟踪自动允许，无需为每个规则配置双向放行。一个新建项目自带一个名为 `default` 的安全组，初始规则是"允许同组内所有成员互相访问"以及"禁止其他所有入方向流量、允许所有出方向流量"，这正是为什么两台属于同一安全组的实例默认可以互访。

本项目在 `scripts/07-network-image.sh` 中为 `default` 组追加了两条入方向规则：放行任意来源的 ICMP，以及放行任意来源的 TCP 22 端口。这样 `test-vm` 与三台 Kubernetes 节点在规则层面具备"可被 ping、可被 SSH"的授权。执行 `openstack security group rule list default` 可以看到这些规则的完整字段；执行 `openstack port show <端口>` 可以看到端口上的 `security_group_ids` 与 `port_security_enabled`。需要强调的是，规则的"存在"与规则的"生效"是两个不同层次的事实，中间由防火墙驱动衔接，这正是本项目最需要讲清的工程边界。

### 11.6.2 NoopFirewallDriver：现状、原因与边界

本项目的 Neutron 两侧配置文件（`ml2_conf.ini` 的 `[securitygroup]` 段和 `openvswitch_agent.ini` 的 `[securitygroup]` 段）都写着 `firewall_driver = neutron.agent.firewall.NoopFirewallDriver`，同时 `enable_security_group = true`。这一组合的含义是：API 层完整保留安全组对象的创建、查询与绑定，代理层却用一个"什么都不做"的驱动替代实际过滤。之所以采用它，是项目在无 KVM、纯软件模拟、单机 OVS 的条件下优先保证二三层链路可达：OVS 防火墙驱动依赖 `conntrack` 与 `ipset` 在 `br-int` 上安装大量流表，在性能受限且早期调试阶段容易与 MTU、分片、conntrack 模块状态相互影响；而 Nova 侧同样配置了 `nova.virt.firewall.NoopFirewallDriver`，避免 Nova 自带的过滤再叠加一层。需要澄清的是，自 Mitaka 版本起安全组的数据面实现已完全移交给 Neutron，`nova.conf` 的 `firewall_driver` 只影响 Nova 自身的过滤需求，真正决定安全组是否生效的是 Neutron 配置。

这一选择带来的直接后果必须在运维中显式认知：其一，所有实例端口默认全通，包括未被任何规则放行的端口，规则表只具备"文档"价值；其二，`port_security` 扩展所承诺的反欺骗能力（禁止实例伪造源 MAC/IP、限制允许的地址对）同样不被执行，租户内实例在理论上可以伪造地址；其三，本环境不能对外提供"安全组作为东西向隔离手段"的承诺。在第 15 章的安全治理中，会给出把 `firewall_driver` 切回 `openvswitch`、重启 `neutron-openvswitch-agent` 并验证流表与连接跟踪的完整步骤；在切换之前，任何依赖安全组的安全假设都应视为不成立。

## 11.7 配置体系、启动顺序与状态核验

### 11.7.1 配置文件清单

Neutron 的配置分散在多个文件中，每个文件对应一个组件或一次数据库迁移。下表列出本项目中实际存在的配置及其关键段落，便于按图索骥。

| 配置文件 | 关键段落 / 配置项 | 作用 |
|---|---|---|
| `/etc/neutron/neutron.conf` | `[DEFAULT] core_plugin=ml2`、`service_plugins=router`、`transport_url`、`state_path`、`notify_nova_on_port_*`；`[database]`；`[keystone_authtoken]`；`[nova]` | 定义核心插件、服务插件、RPC、数据库与认证；`[nova]` 用于把端口状态回调 Nova |
| `/etc/neutron/plugin.ini` | 指向 `plugins/ml2/ml2_conf.ini` 的符号链接 | 让 `neutron-server` 通过统一的 `plugin.ini` 找到 ML2 配置 |
| `/etc/neutron/plugins/ml2/ml2_conf.ini` | `[ml2]`、`[ml2_type_flat]`、`[ml2_type_vxlan]`、`[securitygroup]` | 声明网络类型、物理网络名、VNI 范围与防火墙驱动 |
| `/etc/neutron/plugins/ml2/openvswitch_agent.ini` | `[ovs] bridge_mappings`、`local_ip`；`[agent] tunnel_types`、`l2_population` | 声明物理网络到 OVS 网桥的映射、隧道端点与隧道类型 |
| `/etc/neutron/dhcp_agent.ini` | `interface_driver`、`dhcp_driver`、`enable_isolated_metadata`、`force_metadata` | 控制 DHCP 命名空间与元数据通道 |
| `/etc/neutron/l3_agent.ini` | `interface_driver`、`external_network_bridge`、`agent_mode` | 控制路由器命名空间与外部网桥挂载方式 |
| `/etc/neutron/metadata_agent.ini` | `nova_metadata_host`、`nova_metadata_port`、`metadata_proxy_shared_secret` | 控制元数据代理的上游地址与共享密钥 |
| `/usr/local/sbin/ovs-provider-up.sh` | br-ex、veth 对、iptables NAT、端口映射重放 | 单网卡环境下的 provider 网络基础设施（非 Neutron 包自带） |

其中 `neutron.conf` 的 `[keystone_authtoken]` 与 `[database]` 段落是实现"无状态 API 层"的关键：前者使 9696 端口收到的每个请求都带 `X-Auth-Token` 回调 Keystone 校验（校验结果经 Memcached 11211 缓存以降低 Keystone 压力），后者让所有资源对象持久化在 MariaDB 的 `neutron` 库中。`allow_overlapping_ips = true` 则允许不同项目的子网使用重叠地址段，这是租户模型能够成立的技术基础之一。

### 11.7.2 数据库迁移与启动顺序

Neutron 的首次部署需要执行数据库迁移。脚本中的写法是把两个配置文件一起传给 `neutron-db-manage`：

```bash
# 以 neutron 用户执行数据库迁移（需同时指定核心配置与 ML2 配置）
su -s /bin/sh -c "neutron-db-manage \
  --config-file /etc/neutron/neutron.conf \
  --config-file /etc/neutron/plugins/ml2/ml2_conf.ini \
  upgrade head" neutron
```

迁移完成后才能启动 `neutron-server` 与各代理。启动顺序上存在一条隐含依赖链：MariaDB、RabbitMQ、Memcached 必须先就绪；Keystone 必须可达，否则所有代理在启动握手时都会因无法认证而反复重启；`openvswitch.service` 必须先于 `neutron-openvswitch-agent` 运行，否则 OVSDB 连接失败；`ovs-provider.service` 必须在 OVS agent 之前或同时把 `br-ex` 建好，否则 `bridge_mappings` 指向的网桥不存在，代理初始化失败。部署脚本通过 `After=openvswitch.service network-online.target` 与 oneshot 单元保证这一点，并在启动四个代理后等待 15 秒再检查 `openstack network agent list`。

### 11.7.3 核验命令与预期输出

核验 Neutron 健康状态的标准动作是查看代理列表与路由状态：

```bash
source /root/admin-openrc
openstack network agent list \
  -f value -c "Agent Type" -c Alive -c State -c Binary
# 预期四行：Open vSwitch agent / DHCP agent / L3 agent / Metadata agent，
# Alive 均为 :-)，State 均为 UP

openstack router list -f value -c Name -c Status
# 预期 router 为 ACTIVE

# 主机侧状态目录与命名空间
ls -l /var/lib/neutron/tmp
ip netns list
# 预期包含 qdhcp-<selfservice 网络 ID> 与 qrouter-<router ID>
```

如果某个代理的 `Alive` 为 `XXX` 或 `State` 为 `DOWN`，应先看对应的 systemd 单元状态与 `/var/log/neutron/` 下同名日志，再检查上述隐含依赖链中最靠前的一环。`openstack network agent list` 返回空或报错，则问题多半在 API 层或认证层，而不是代理本身。CloudOps 的"网络与镜像"页面通过后端 `os_client.py` 调用相同 API 展示网络、子网、浮动 IP 与路由，数据与 CLI 一致；其监控采样则通过 openstack-exporter 把 `openstack_neutron_agents`、`openstack_neutron_agent_state` 等指标写入 Prometheus，使"代理失联"能进入告警体系（详见第 14 章）。

## 11.8 从数据面到平台：拓扑发现与端口映射

### 11.8.1 拓扑发现的数据来源

CloudOps 平台的"网络拓扑"页面（前端路由 `/iaas/topology`）由后端 `platform/backend/network_topology.py` 实现，它把 Neutron 与 Nova 的资源拼装为"节点 + 链路 + 指标"的有向图。该模块的 `get_topology()` 用一个 8 线程的线程池并发调用 `os_client` 的 `networks()`、`subnets()`、`routers()`、`ports()`、`servers()`、`floatingips_all()`、`projects()` 七个接口，并同时触发一次 OVS 接口统计采样；其中网络与实例两类数据被视为"核心数据"，获取失败会直接抛出 `HttpError` 返回友好错误，其余数据获取失败则降级为空列表并在 `issues` 中追加告警。这种"核心强依赖、辅助可降级"的并发设计，让页面在 Neutron 或 Nova 任一服务短暂异常时仍能给出部分信息与明确的失败原因。

### 11.8.2 节点与链路的构造规则

模块把资源对象映射为三类节点：网络节点（`type=network`）按 `router:external` 区分为外部或租户，携带子网 CIDR 列表；路由节点（`type=router`）携带外部网关信息、接口列表与是否启用 SNAT；实例节点（`type=instance`）携带固定 IP、浮动 IP、所属主机与规格。链路则由端口推导：`device_owner` 为 `compute:nova` 的端口生成"实例—网络"链路，`network:router_interface` 生成"路由—网络"链路，`network:router_gateway` 生成"路由—外部网络"链路，浮动 IP 则生成"实例—外部网络"链路并标注 `→ 固定 IP`。下表汇总了这些映射关系，它同时也是阅读数据库或 API 数据时的对照表。

| 平台元素 | 数据来源 | 判定条件 | 页面含义 |
|---|---|---|---|
| 外部网络节点 | `networks` | `router:external` 为真 | 汇总浮动 IP 数量 |
| 租户网络节点 | `networks` | 非外部网络 | 汇总实例数、路由接口数、DHCP 端口 |
| 路由节点 | `routers` | 无 | 展示网关 IP、是否分布式、是否启用 SNAT |
| 实例节点 | `servers` | 无 | 展示状态、固定/浮动 IP、宿主 |
| 实例链路 | `ports` | `device_owner=compute:nova` | 携带该端口的实时速率 |
| 路由接口链路 | `ports` | `device_owner=network:router_interface` | 标注子网 CIDR |
| 路由网关链路 | `ports` 或 `routers.external_gateway_info` | `device_owner=network:router_gateway` 或网关兜底 | 标注外部网关 IP |
| 浮动 IP 链路 | `floatingips` | 已绑定 `port_id` | 展示浮动 IP 与固定 IP 的对应关系 |
| DHCP 服务端口 | `ports` | `device_owner=network:dhcp` | 标记网络具备 DHCP |

### 11.8.3 实时流量与健康检查

链路上的实时速率来自主机侧的 `cloudops-agent`：后端调用 Agent 的 `/network/ifstats` 接口（超时 8 秒），Agent 读取 OVS 各接口的字节计数器并连同 `external_ids.iface-id` 一起返回。后端以 `iface-id` 为主键匹配 Neutron 端口 ID，若匹配不到则退而使用 `tap<端口 ID 前 8 字节>` 前缀在接口名中查找，这一兜底逻辑对应了 OVS 端口命名规则。速率按"两次采样字节差 × 8 ÷ 时间差"计算，结果缓存在内存中，最小刷新间隔 0.8 秒；首次采样时若缓存为空，会短暂休眠 0.35 秒再采一次，以保证首屏就能得到非零速率。历史序列最多保留 60 个采样点，供前端绘制近一分钟的趋势曲线。

模块还内置了基于规则的健康检查，把"租户网络未连接路由""路由未配置外部网关""浮动 IP 未绑定""实例端口异常""路由端口异常""实例非运行状态"等情况归入 `issues`，按 `err`、`warn`、`info` 排序后最多返回 30 条。这些规则恰好对应本章前面讨论的典型故障：租户网络没有 `router_interface`，实例就只能停留在隔离网络内；浮动 IP 若 `status` 不是 `ACTIVE`，其 DNAT 规则可能尚未安装完成。运维人员在页面上看到这些提示时，可以按第 11.9 节的步骤进一步下钻。

### 11.8.4 主机端口映射：Neutron 之外的最后一跳

由于 provider 网络的 `192.168.100.0/24` 与管理网 `192.168.43.0/24` 不在同一网段，外部主机即便知道浮动 IP，也无法直接路由到它。为此主机上部署了 `/usr/local/sbin/fip-nat.sh`，把"主机 IP 的某个端口"DNAT 到"浮动 IP 的某个端口"，并同时写入 `PREROUTING` 与 `OUTPUT` 两条链（前者服务外部进入的流量，后者服务主机自身发起的访问，缺少后者会出现"别人能连、本机连不上"的现象）。映射关系记录在 `/etc/openstack-fip-nat.rules`，由 `ovs-provider.service` 在开机时重放。本项目当前生效的映射包括：`2222→192.168.100.150:22`（test-vm）、`2223/2224/2225→192.168.100.101/102/103:22`、`16443→192.168.100.101:6443`、`30080→192.168.100.101:30080`、`30443→192.168.100.101:30443`、`30888→192.168.100.101:30888`。这些映射描述的是主机内核 iptables 与 provider 网络的关系，其数据面细节在第 12 章展开。

## 11.9 Neutron 故障排查方法

### 11.9.1 分层定位法

Neutron 的故障往往表现为"实例不通"，但根因可能分布在代理、数据库、命名空间、OVS、iptables 任意一层。推荐按"自顶向下确认对象、自底向上确认转发"的顺序定位：先用 `openstack network agent list` 确认四个代理存活；再用 `openstack port list --server <实例>` 与 `openstack port show` 确认端口存在、`status` 为 ACTIVE、`binding:host_id` 指向本机；然后检查该网络是否启用 DHCP 及其命名空间是否存在；接着进入 `qdhcp-*` 与 `qrouter-*` 命名空间检查进程、接口与 iptables；最后回到主机层面用 `ovs-vsctl show` 与日志确认 OVS 端口与流表。每一步都应以"预期值"为标准做比对，而不是只看命令是否返回成功。

```bash
# 1) 对象层：代理、端口、路由
openstack network agent list
openstack port list --server test-vm -f value -c id -c "Fixed IP Addresses" -c Status
openstack floating ip list

# 2) 命名空间层：DHCP 进程与路由 NAT
ip netns list
ip netns exec qdhcp-<net_id> ip addr show
ip netns exec qdhcp-<net_id> ps -ef | grep dnsmasq
ip netns exec qrouter-<router_id> ip addr show
ip netns exec qrouter-<router_id> iptables -t nat -L neutron-l3-agent-PREROUTING -n -v

# 3) 主机层：OVS 与日志
ovs-vsctl show
ovs-vsctl list-ports br-int | head
tail -n 50 /var/log/neutron/openvswitch-agent.log
tail -n 50 /var/log/neutron/l3-agent.log
tail -n 50 /var/log/neutron/server.log
```

### 11.9.2 常见故障与判据

| 现象 | 高概率根因 | 关键判据与修复 |
|---|---|---|
| 实例 ACTIVE 但无 IP 地址 | DHCP 代理异常、子网关闭了 DHCP、`qdhcp-*` 命名空间不存在 | `openstack subnet show selfservice-subnet` 看 `enable_dhcp`；`ip netns list`；`systemctl restart neutron-dhcp-agent` |
| 实例拿不到 SSH 公钥 | 元数据密钥不一致、`force_metadata` 未开、Nova metadata 未监听 8775 | 比对 `nova.conf` 与 `metadata_agent.ini` 的共享密钥；`ss -lnt | grep 8775`；`journalctl -u neutron-metadata-agent` |
| 浮动 IP ping 不通 | FIP 未绑定、`qg-*` 未挂到 br-ex、L3 命名空间缺少 DNAT | `openstack floating ip list`；`ovs-vsctl list-ports br-ex`；`ip netns exec qrouter-* iptables -t nat -L -n` |
| 租户网络无法访问外网 | 路由未设置外部网关或未 add subnet；SNAT 禁用 | `openstack router show router`；平台拓扑页会给出"租户网络未连接路由"提示 |
| 端口长期 DOWN | OVS agent 失联、`bridge_mappings` 与物理网络名不一致、tap 未创建 | `openstack network agent list`；核对三处 `provider` 名称；`ovs-vsctl show` |
| 创建 VXLAN 网络报错 | VNI 区间 1:1000 耗尽、`tenant_network_types` 限制、后端驱动未启用 | `openstack network list` 统计已有网络数；核对 `ml2_conf.ini` |
| 安全组规则不生效 | 防火墙驱动为 Noop | `grep firewall_driver` 两处配置；如需强制过滤按第 15 章切换 |
| 平台拓扑页无流量 | 主机 Agent 未启动或 OVS 不可读 | 访问 `http://192.168.43.5:9199/network/ifstats`；`systemctl status cloudops-agent` |

需要特别指出的是，该表中大多数"网络不通"类故障都可以通过 `ip netns exec qrouter-*` 与 `ovs-vsctl show` 两条主线收敛。前者回答"路由与 NAT 规则是否正确"，后者回答"二层端口与网桥是否连通"。两者都正常而实例仍不通时，才需要进一步怀疑实例内部配置（如镜像没有正确配置 DHCP 客户端、MTU 不一致、防火墙软件在实例内拦截）。掌握这种"先排除 Neutron 侧、再验证实例侧"的顺序，可以避免在错误的层次上耗费时间。

## 本章小结

本章从 Neutron 的三层架构出发，系统梳理了网络资源对象与地址模型，并结合本项目单机环境给出了两套网络的完整设计。Neutron 以 `neutron-server` 承载 REST API，以 ML2 的 type driver 与 mechanism driver 分离网络类型与转发实现，以四类代理把配置落到 OVS、命名空间与 dnsmasq 上；资源层面，network、subnet、port 构成二层模型，router 与 floating IP 构成三层与 NAT 模型，security group 提供访问控制语义。本项目在单网卡约束下用 veth 构造 provider 扁平网络 `192.168.100.0/24`，用 VXLAN 构造租户网络 `10.0.0.0/24`，两者通过 router 连接，浮动 IP 池限定在 `.100`～`.200`；DHCP、元数据与 L3 代理分别以 `qdhcp-*`、Unix socket 与 `qrouter-*` 命名空间的方式落地；防火墙驱动为 Noop 是实验环境的工程妥协，必须在安全假设中显式扣减；平台侧通过 `network_topology.py` 把 Neutron 与 Nova 数据组装为可观测的拓扑，并以主机端口映射补齐跨网段访问的最后一跳。下一章将进入数据面，从 OVS 的网桥、流表、VXLAN 封装与 NAT 路径继续深入。

## 思考与实践

1. 阅读 `scripts/06-neutron.sh` 与 `scripts/deploy-openstack-aio.sh` 中 Neutron 部分，找出所有涉及物理网络名 `provider` 的配置项，并解释为什么三处命名必须一致；如果不一致，`openstack network agent list` 与端口状态会分别呈现什么现象？
2. 在本环境中执行 `ip netns list`，进入 `qrouter-*` 命名空间查看 `ip addr` 与 `iptables -t nat -L -n`，记录浮动 IP 的 DNAT 规则与租户出网的 SNAT 规则，并说明当浮动 IP 未绑定时这些规则如何变化。
3. 若要把现有 provider 子网的地址池从 `.100`～`.200` 调整为 `.120`～`.220`，需要执行哪些命令？调整后已分配的浮动 IP 是否会受影响，为什么？
4. 结合 `platform/backend/network_topology.py`，列举它判定"租户网络未连接路由"的代码逻辑，并设计一个实验：人为删除路由器的子网接口后，观察拓扑页 `issues` 列表的变化。
5. 假设将 `l2_population` 改为 `true` 并新增第二台计算节点，VXLAN 数据面需要哪些前提条件？请从 `local_ip`、隧道端点互通、VNI 分配三个方面给出检查清单。
