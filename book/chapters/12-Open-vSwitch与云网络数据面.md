# 第 12 章 Open-vSwitch 与云网络数据面

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

第 11 章从 API 与资源模型的角度讨论了 Neutron 如何描述网络，本章转向数据面，回答一个更接近本质的问题：一个从实例网卡发出的以太网帧，究竟经过哪些设备、匹配哪些规则、被改写了哪些字段，才最终到达另一台实例、路由器、浮动 IP 或外部网络。在基于 Open vSwitch（以下简称 OVS）的 OpenStack 部署中，这个问题的答案由三层共同决定：OVS 自身的网桥与流表、Neutron L3 代理在命名空间中维护的 iptables 与连接跟踪、以及主机内核的 iptables 与路由。本项目运行 OVS 3.2.1，使用 `br-int` 作为集成桥、`br-ex` 作为 provider 桥，并通过 `ovs-provider.service` 补充了一对 veth 设备与 MASQUERADE 规则，使单网卡主机也能拥有独立的 provider 网段；浮动 IP 与主机端口映射则构成"两层 NAT"的特殊路径。

本章的学习价值体现在两个方面。其一，它是理解后续 Kubernetes 网络、云管平台拓扑页实时流量、`fip-nat.sh` 端口映射等工程内容的共同基础；其二，OVS 流表与 `tcpdump` 是在"配置看起来都对、流量就是不通"时最有说服力的证据来源。本章将结合本项目的真实端口、网桥命名、流表结构与脚本，逐步建立"控制面配置—OVS 流表—内核 NAT—抓包验证"的完整闭环。

**学习目标**

1. 理解 OVS 的用户态守护进程、数据库服务与内核数据通路之间的分工，掌握 `ovs-vsctl`、`ovs-ofctl`、`ovs-appctl`、`ovs-dpctl` 的用途差异。
2. 掌握网桥、端口、流表、表号与动作的基本语义，能够读懂 `ovs-ofctl dump-flows` 的输出。
3. 理解 `br-int` 与 `br-ex` 的职责划分，掌握 `bridge_mappings` 如何把逻辑物理网络映射到 OVS 网桥。
4. 掌握实例网卡接入的 vNIC 模型，理解 tap、`qbr-*`、`qvb-*`、`qvo-*` 的命名与用途，并说明本项目 Noop 防火墙驱动下链路为何简化。
5. 理解 VXLAN 封装的关键参数与单机环境下隧道端口的行为，能够分析多节点扩展的前提条件。
6. 掌握 qrouter 命名空间中 NAT 规则的组成、浮动 IP 的转发路径与 `fip-nat.sh` 端口映射的工作方式。
7. 能够运用 OVS 流表计数、`tcpdump` 与 `conntrack` 对南北向、东西向故障进行分段定位。

**关键词**：Open vSwitch；ovs-vswitchd；OVSDB；br-int；br-ex；流表；VXLAN；qvo/qvb/qbr；安全组；qrouter；浮动 IP；端口映射；tcpdump

## 12.1 OVS 的架构与组件

### 12.1.1 用户态与内核态的三元结构

OVS 的逻辑结构由三个部分组成：`ovsdb-server` 是配置数据库服务，以 JSON 文件的形式持久化网桥、端口、接口、隧道等配置，通过 OVSDB 协议对外提供读写接口，在本项目中监听 `127.0.0.1:6640`（仅本机回环，Prometheus 的 blackbox 探测目标因此写为 `127.0.0.1:6640`）；`ovs-vswitchd` 是核心交换守护进程，它连接 OVSDB 读取配置、与内核数据通路同步流表、执行 OpenFlow 协议逻辑；内核模块 `openvswitch` 则负责真正的报文转发，它维护"datapath"（数据通路）与流表缓存，把首包上送到 `ovs-vswitchd` 做"慢路径"决策，把后续命中的包留在内核"快路径"转发。这种"用户态决策、内核态执行"的分离，使 OVS 既能灵活支持 OpenFlow 语义，又能在稳定流量下获得接近内核桥的性能。

在 systemd 层面，`openvswitch.service` 拉起上述用户态进程；`neutron-openvswitch-agent` 作为 OVS 的"控制面客户端"，通过 OVSDB 的 `Open_vSwitch` 表与 `Bridge`、`Port`、`Interface` 表来创建网桥、添加端口、写入 `external_ids` 等元数据，同时通过 OpenFlow 协议向 `ovs-vswitchd` 安装流表。因此排障时可以清楚地分层：`ovs-vsctl show` 反映的是 OVSDB 中的"期望配置"，`ovs-ofctl dump-flows` 反映的是 `ovs-vswitchd` 中"已安装的流表"，而 `ovs-appctl dpif/dump-flows` 或 `ovs-dpctl dump-flows` 反映的是内核数据通路中"当前生效的缓存流"。

| 组件 / 工具 | 角色 | 本项目中的观察点 |
|---|---|---|
| `ovsdb-server` | 配置数据库，OVSDB 协议服务 | 监听 `127.0.0.1:6640`；CloudOps 通过主机 Agent 读取网桥与端口 |
| `ovs-vswitchd` | 交换逻辑与 OpenFlow 处理 | 接收 neutron-openvswitch-agent 下发的流表 |
| 内核 datapath | 报文快路径转发 | 流缓存可用 `ovs-appctl dpif/dump-flows br-int` 查看 |
| `ovs-vsctl` | 读写 OVSDB，管理网桥与端口 | `ovs-vsctl show`、`list-ports br-int`、`br-exists br-ex` |
| `ovs-ofctl` | 查询 / 下发 OpenFlow 流表 | `dump-flows br-int`、`dump-ports br-int` |
| `ovs-appctl` | 查询 vswitchd 运行时状态 | `dpif/dump-flows`、`fdb/show`、`tunnel/show` |
| `ovs-tcpdump` | 在 OVS 端口上抓包 | 直接对 tap / veth / 隧道口抓包，等价于 tcpdump |
| `fip-nat.sh` | 主机侧端口映射 | 写入 iptables，独立于 OVS 但作用于同一路径 |

### 12.1.2 为什么云网络选择 OVS

传统 Linux 网桥（`bridge` 模块）只能完成二层转发，能力依赖 iptables 与 ebtables 叠加，难以精细表达"按租户 VNI 隔离、按端口方向改写、按流表计数"这类云网络需求。OVS 的吸引力在于：它以 OpenFlow 流表统一表达转发、改写、隧道封装与统计，并且通过 OVSDB 将配置结构化，使 Neutron 这类控制面可以用"声明式"的方式创建网桥与端口，而不必逐条拼装内核命令。本项目在 `ml2_conf.ini` 中选择 `mechanism_drivers = openvswitch`，正是看中它与 Neutron 的成熟集成；在单机实验环境中，OVS 还带来一个额外好处：`br-int` 与 `br-ex` 的配置被完整记录在 OVSDB 中，重启后只要 `ovs-provider.service` 重建 `br-ex` 与 veth，Neutron 代理就能恢复全部端口与流表，无需人工干预。

## 12.2 网桥、端口、流表与表号

### 12.2.1 对象层次

在 OVS 中，`Bridge` 是一个独立的二层交换实例，等价于一台虚拟交换机；`Port` 是网桥上的一个逻辑端口，它决定"报文从这个端口进出时如何被处理"；`Interface` 是 `Port` 所绑定的具体设备，类型可以是 `internal`（OVS 自己创建的内核接口，可用于命名空间或主机协议栈）、`tap`（连接虚拟机网卡）、`veth`、`patch`（两个网桥之间的逻辑连线）、`vxlan` / `geneve`（隧道）、`gre` 等。一个 `Port` 可以关联一个或多个 `Interface`，后者对应 LACP 绑定（bond）场景。理解这三层关系，才能读懂 `ovs-vsctl show` 的缩进结构：`Bridge` 下缩进一层是 `Port`，再缩进一层是 `Interface`，而 `options`、`fail_mode`、`external_ids` 等字段则描述该对象的属性。

Neutron 在 `br-int` 上会为每个接入的端口写入 `external_ids`，其中 `iface-id` 等于 Neutron 端口的 ID，`iface-status` 表示端口状态，`attached-mac` 记录 MAC。这是排障中极其重要的一条线索：CloudOps 的流量采集正是依赖 `iface-id` 把 OVS 接口的字节计数映射回 Neutron 端口（见第 11.8 节），而运维人员也可以用它反查"某个 OVS 端口对应哪个实例"。`br-int` 的 `fail_mode` 通常为 `secure`，含义是"流表不命中时不回退到传统 NORMAL 学习转发，而是按缺省丢弃处理"，这保证了只有明确安装的流表才会转发流量，从而实现租户隔离。与 `secure` 相对的是 `standalone` 模式，后者会像普通交换机一样自动学习 MAC 并泛洪未知单播，若被误设，租户隔离与安全组语义都会失效，因此在检查 `br-int` 属性时，`fail_mode` 是一个必须核对的字段；`ovs-vsctl get Bridge br-int fail_mode` 或 `ovs-vsctl show` 都能直接读出当前值。另外，`br-int` 上通常还会出现 `external_ids: bridge-id` 等 Neutron 写入的标识，以及每张网桥各自的 `other_config`，这些信息在排查"代理重启后网桥是否为同一张桥"时可以作为判断依据。

### 12.2.2 流表的匹配与动作

OpenFlow 流表由若干条流表项组成，每条包含"匹配字段 + 优先级 + 计数器 + 指令/动作"。常见匹配字段包括入端口 `in_port`、源/目的 MAC（`dl_src`/`dl_dst`）、以太类型 `dl_type`、VLAN 标签 `dl_vlan`、源/目的 IP（`nw_src`/`nw_dst`）、协议 `nw_proto`、传输层端口（`tp_src`/`tp_dst`）以及隧道 ID `tun_id`。常见动作包括 `output:<port>`、`normal`、`resubmit(,<table>)`、`goto_table:<n>`、`mod_dl_src`、`mod_dl_dst`、`strip_vlan`、`push_vlan`、`set_tunnel:<vni>`、`load:<value>->NXM_NX_REG0[]`（写入寄存器，用于在表间传递中间结果）以及 `drop`。表号（table）本质上是一个处理阶段：报文进入网桥后从 table 0 开始，按流表指令跳转到后续表，Neutron 的 OVS 流表通常会使用到 table 0 至 table 80 余个阶段，分别负责"从端口进入的分类""MAC 学习与查找""安全组""路由与隧道封装""ARP 抑制"等。

以 `br-int` 上常见的流表形式为例，`ovs-ofctl dump-flows br-int` 的输出大致呈现如下结构（字段为示意，具体 cookie 与优先级以本机实际输出为准）：

```text
cookie=0x..., duration=..., table=0, n_packets=..., n_bytes=..., priority=100,in_port=1 actions=load:0x1->NXM_NX_REG5[],resubmit(,10)
cookie=0x..., duration=..., table=0, n_packets=..., n_bytes=..., priority=0 actions=NORMAL
cookie=0x..., duration=..., table=10, n_packets=..., n_bytes=..., priority=100,dl_dst=fa:16:3e:..., actions=load:0x2->NXM_NX_REG6[],resubmit(,20)
cookie=0x..., duration=..., table=20, n_packets=..., n_bytes=..., priority=100,ip,nw_dst=10.0.0.89 actions=mod_dl_dst:...,resubmit(,30)
cookie=0x..., duration=..., table=30, n_packets=..., n_bytes=..., priority=100,tun_id=0x1 actions=set_tunnel:0x1,output:4
```

阅读这类输出时，应抓住四个要素：`table` 说明处理阶段，`priority` 说明匹配顺序（同表中高优先级先匹配），`n_packets`/`n_bytes` 说明该条规则被命中的次数，`actions` 说明报文下一步去向。`n_packets` 是定位故障最直接的证据：若一条本应命中的规则计数为 0，说明报文的匹配条件与预期不符（`in_port` 不对、VLAN 不匹配、MAC 未学到等）；若某条 `drop` 规则计数持续增长，则说明有流量被显式丢弃，需要检查该规则的来源（常见是安全组或反欺骗规则）。需要提醒的是，`ovs-ofctl dump-flows` 查看的是 `ovs-vswitchd` 中安装的流表，而内核快路径的流缓存可能与其不同步，必要时可用 `ovs-appctl dpif/dump-flows br-int` 交叉验证。这种"首包上送、后包缓存"的机制还解释了一个排障细节：当管理员修改了 `br-int` 上的流表或某个端口状态后，内核缓存中可能仍残留旧流，表现为"配置已改但流量行为未变"，此时 `ovs-appctl dpif/dump-flows br-int` 中会看到与用户态流表不一致的表项，等待缓存老化或重新触发连接通常可以消除；若怀疑存在持久残留，可在维护窗口内重启 `openvswitch` 服务，但需注意这会短暂中断全部实例网络。

## 12.3 br-int 与 br-ex：两张网桥的职责

### 12.3.1 集成桥与 provider 桥

`br-int` 是 OVS 的集成桥（integration bridge），所有"属于 Neutron 管理的端口"最终都会出现在这里：实例的网卡端口、DHCP 命名空间的端口、路由器的 `qr-*` 与 `qg-*` 端口、隧道端口以及通向 `br-ex` 的转发规则。`br-int` 不直接绑定物理网卡，它是一张纯粹的"软件交换矩阵"，依靠流表完成租户隔离、地址改写与隧道封装。`br-ex` 则是 provider 桥（external bridge），用于承载"逻辑物理网络"：在标准部署中，管理员会把物理网卡（如 `eth0`）从内核协议栈移出并加入 `br-ex`，再把主机管理地址配置在 `br-ex` 上或另留一张管理网卡。`br-ex` 与 `br-int` 之间通过流表或 `patch` 端口衔接，使来自租户侧、目的为外部网络的流量能够出现在物理网络上。

一张容易混淆的概念是 `bridge_mappings = provider:br-ex`。这行配置是 `openvswitch_agent.ini` 中唯一的物理网络声明，它的含义是"当 Neutron 需要把端口放入名为 `provider` 的物理网络时，请使用 `br-ex` 这张 OVS 网桥"。由此可以推出三条排障规则：第一，`openstack network create --provider-physical-network provider` 中的 `provider` 必须与 `bridge_mappings` 的键名一致；第二，`ml2_conf.ini` 的 `flat_networks = provider` 必须包含该名称，否则 ML2 不认可该物理网络；第三，`br-ex` 必须真实存在，否则代理在初始化时会报"桥不存在"并且无法绑定外部网络端口。三者构成一个严格的"名称三角形"，任何一角写错，表现都是端口无法绑定或浮动 IP 无法工作。

### 12.3.2 本项目的特殊做法：不动物理网卡

本项目的物理主机只有一块网卡 `ens33`（`192.168.43.5`），它承担 SSH、Horizon、端口映射等全部管理入口。若按标准做法把 `ens33` 桥接进 `br-ex`，一旦出错主机将失联。为此 `ovs-provider-up.sh` 采用了"veth 对 + 内核网关"的方案：`ip link add veth-ex type veth peer name veth-host` 创建一对互相连通的虚拟以太网设备；`veth-ex` 作为 OVS 端口加入 `br-ex`；`veth-host` 留在内核协议栈并配置 `192.168.100.1/24`。这样 `br-ex` 所代表的 provider 网络 `192.168.100.0/24` 在二层上可以通过 `veth-ex ↔ veth-host` 与内核通信，在三层上以 `veth-host` 作为网关；而需要离开 `192.168.100.0/24` 的流量则由内核路由与 `iptables -t nat -A POSTROUTING -s 192.168.100.0/24 ! -d 192.168.100.0/24 -j MASQUERADE` 借用 `ens33` 出网。`veth-host` 同时承载了"provider 网关"与"通往管理网的出口"两重角色，这也是为什么创建 `provider-subnet` 时必须把网关设为 `192.168.100.1`。

```text
   管理机 / 局域网 (192.168.43.0/24)
              │
              ▼
   ens33  192.168.43.5            ← 物理网卡，保持原样，不做桥接
              │  主机内核路由 + iptables MASQUERADE
              ▼
   veth-host 192.168.100.1  ◄──►  veth-ex            ← 一对 veth 设备
              │
              ▼
   br-ex (OVS, provider 桥)                          ← bridge_mappings = provider:br-ex
              │  流表中外部网段流量在 br-int ↔ br-ex 间转发
              ▼
   br-int (OVS, 集成桥)  ◄── qg-* / qr-*（路由器命名空间端口）
              │
              ▼
   tap<端口前缀>  →  实例 eth0（10.0.0.89 或 192.168.100.x）
```

*图 12-1 本项目单网卡条件下 OVS 数据面结构（ASCII 示意）*

这一方案有两个需要在运维中记住的推论。首先，`ens33` 上的抓包看不到实例的原始源地址，因为经过 `MASQUERADE` 后源地址已变为 `192.168.43.5`，要在原始地址层面观察流量，必须在 `br-int`、`br-ex` 或 `veth-host` 上抓包。其次，`ovs-provider.service` 是 oneshot 单元，开机时执行一次创建 veth 与 iptables 规则，如果 OVS 服务晚于它启动或被人为删除 `br-ex`，需要手工执行 `/usr/local/sbin/ovs-provider-up.sh` 恢复；脚本内部全程使用"存在则跳过、不存在则创建"的幂等写法，因此重复执行是安全的。

## 12.4 实例接入路径：tap、qvo、qvb 与 qbr

### 12.4.1 标准的 vNIC 模型

在基于 OVS 的 OpenStack 中，一台实例的网卡接入 OVS 的典型路径是：libvirt 为实例创建 tap 设备（命名为 `tap` 加 Neutron 端口 ID 的前若干位，受 Linux 接口名 15 字符上限约束），tap 的一端在 QEMU 进程内表现为实例的 `eth0`，另一端在主机上由 Neutron 的 OVS 代理接入转发面。为了在接入前提供过滤能力，历史实现会在 tap 与 OVS 之间插入一座 Linux 网桥 `qbr-<端口前缀>`：tap 接在 `qbr` 上，`qbr` 上再通过一对 veth 设备与 OVS 相连，其中 `qvb-<端口前缀>` 位于 Linux 网桥一侧，`qvo-<端口前缀>` 作为 OVS 端口接入 `br-int`。这样的路径是"实例 → tap → qbr（iptables 规则在此过滤）→ qvb → qvo → br-int"，防火墙驱动（iptables 或 hybrid）在 `qbr` 上安装规则。这张"qbr + qvb + qvo"的经典模型正是本书插图 `fig-04-01` 所描绘的形态。

| 设备 / 端口 | 所在位置 | 典型命名 | 用途 |
|---|---|---|---|
| 实例网卡 | QEMU 进程内 | `eth0` | 实例视角的网卡 |
| tap 设备 | 主机内核，libvirt 创建 | `tap<端口 ID 前缀>` | 连接 QEMU 与主机转发面 |
| Linux 网桥 | 主机内核 | `qbr-<端口 ID 前缀>` | 承载 iptables 安全组规则的过滤点 |
| veth 对（桥侧） | 主机内核 | `qvb-<端口 ID 前缀>` | 连接 `qbr` 与 `qvo` |
| veth 对（OVS 侧） | OVS 端口 | `qvo-<端口 ID 前缀>` | 把 veth 流量引入 `br-int` |
| 集成桥端口 | OVS | 由 OVS 代理创建 | `br-int` 上的租户侧转发 |

### 12.4.2 本项目为何只看到简化链路

本项目的 `openvswitch_agent.ini` 与 `ml2_conf.ini` 均将 `firewall_driver` 设为 `NoopFirewallDriver`。在这一配置下，Neutron 不再需要一段用于安装 iptables 规则的 Linux 网桥，因此不会创建 `qbr-*` 与 `qvb-*`，`interface_driver = openvswitch` 会直接让 OVS 代理把实例相关的 tap 端口作为 `br-int` 的端口管理。这使得本项目的实际接入路径简化为"实例 → tap → `br-int`"，相比标准模型少了 `qbr` 一跳，排障时需要观察的设备也相应减少：`ovs-vsctl list-ports br-int` 中看到的以 `tap` 开头的端口即为实例端口，其 `external_ids:iface-id` 等于 Neutron 端口 ID；`ip link show type bridge` 中不会出现 `qbr-*`。对于从标准教材迁移到本项目的读者，这一差异需要用"以实际配置推导实际拓扑"的方式理解，而不能机械地期待看到 qbr 设备。

需要补充的是，`qvo`、`qvb`、`qbr` 也并非只服务于安全组。在部分版本与驱动组合下，它们还承担 MTU 调整、VLAN 剥离、反欺骗规则安装等职责；当管理员按照第 15 章的建议把防火墙驱动切回 `openvswitch` 后，安全组会改为在 `br-int` 上以 OpenFlow 流表与 conntrack 实现，同样不会重新出现 `qbr`，但会出现大量与连接跟踪相关的流表。两种实现形态不同但目标一致：在数据面入口处完成准入控制。

### 12.4.3 从 OVS 端口反查实例

在实际排障中，经常需要回答"某个 OVS 端口对应哪个实例"或"某个实例的流量经过了哪个端口"。利用 `external_ids` 与 Neutron API 可以建立双向映射：执行 `ovs-vsctl --columns=name,external_ids list Interface`，找到 `iface-id` 等于目标 Neutron 端口 ID 的接口；再执行 `openstack port show <端口 ID>` 获取 `device_id`；最后用 `openstack server show <device_id>` 得到实例名称。反向过程同理。CloudOps 后端 `network_topology.py` 的 `_metrics_for_port` 函数正是这一映射的代码化：它优先以 `iface_id` 精确匹配，匹配不到时用 `tap` 加端口 ID 前 8 位前缀在接口名中模糊查找，以保证某些旧端口命名也能命中。若某实例的链路速率为 0 且平台给出"流量采集提示"，首先应检查该映射是否命中，而非直接怀疑实例没有流量。在主机上手工执行 `openstack port list --server test-vm -f value -c id -c "Fixed IP Addresses"` 可以拿到端口的固定 IP 与 ID，再执行 `ovs-vsctl --columns=name,external_ids list Interface | grep -A2 <端口ID>` 即可确认 `br-int` 上是否存在对应接口以及其 `iface-status` 是否为 `active`；若不存在，说明端口尚未被 OVS 代理绑定，应转而检查代理日志与 Nova 侧绑定事件。

## 12.5 VXLAN 封装与租户网络数据面

### 12.5.1 封装原理与关键参数

VXLAN 把二层以太网帧封装进 UDP 报文，外层使用 50 位目的地址（VTEP 的 IP）与 24 位 VNI 标识租户，默认 UDP 目的端口为 4789。对 Neutron 来说，`ml2_conf.ini` 中的 `vni_ranges = 1:1000` 决定了可分配的 VNI 范围，`openvswitch_agent.ini` 中的 `local_ip = 192.168.43.5` 决定了本机 VTEP 地址，`tunnel_types = vxlan` 决定了代理需要处理哪种隧道封装。当租户创建第二张 VXLAN 网络时，ML2 会从 1～1000 中分配下一个未使用的 VNI（本项目录入的第一张租户网络 `selfservice` 分配到的 VNI 为 1），并把 (VNI, 网络 ID) 的映射写入数据库；OVS 代理据此在流表中为不同租户的报文设置不同的 `tun_id`，并在入方向的隧道报文上根据 `tun_id` 识别归属，从而实现"同一张物理网络上多租户二层隔离"。

### 12.5.2 单机环境中的隧道端口

VXLAN 真正的价值在多计算节点时才体现：不同主机上的实例通过两颗 VTEP 之间的 UDP 隧道通信，VNI 相同则处于同一租户网络，VNI 不同则彼此不可见。本项目是单机 All-in-One，所有实例都在同一台主机上，同网段的实例流量在 `br-int` 内部即可完成二层转发，不产生任何 VXLAN 封装；因此 `ovs-vsctl show` 中可能观测到 `type=vxlan` 的隧道端口或相关配置，但其计数器不会出现实质流量。看到"隧道端口存在但计数为 0"是单机环境的正常现象，不应误判为隧道故障。相反，若未来增加第二台计算节点，则必须满足以下前提：各节点 `local_ip` 配置为本机可与对端互通的地址；节点之间 UDP 4789 端口可达；各节点的 VXLAN 隧道端口能够学习到远端 VTEP；若保持 `l2_population = false`，还需保证控制组播或泛洪路径可用。此外，VXLAN 封装会带来 50 字节左右的额外开销，实例网络与宿主机之间的 MTU 若未相应调整，容易出现"小包通、大包不通"的典型现象，此时可在实例内用 `ping -M do -s 1472` 逐级探测。按物理链路 MTU 1500 计算，VXLAN 场景下实例可用 MTU 一般取 1450 左右；Neutron 从较新版本起会依据 `[ml2]` 的 `path_mtu` 与 `advertise_mtu` 计算并下发 MTU 给 DHCP 与实例，本项目的单机环境没有真正的跨主机隧道，因此沿用默认值即可，只有扩展到多节点时才需要把 MTU 作为必检项。判断"大包不通"的方法很直接：在实例内先执行 `ping -s 1400 -M do <网关>`，再逐步增大到 1450 与 1472，若在某个尺寸开始丢包，就可以确定路径 MTU 不足，随后在同一路径上抓包即可观察到分片被丢弃或 ICMP"需要分片"报文。

### 12.5.3 租户隔离在数据面的落地

VXLAN 模式的租户隔离依赖三个层次的配合：在控制面，ML2 为不同租户网络分配不同的 VNI，同一 VNI 只在逻辑上属于同一广播域；在 OVS 流表，`tun_id` 作为匹配字段参与转发决策，来自隧道端口且 `tun_id=1` 的报文只会被送往属于 VNI 1 的端口；在隧道端口，`in_key=flow`、`out_key=flow` 等流表驱动的设置让封装参数由流表决定而非端口静态属性。由此可以理解为什么 `br-int` 的 `fail_mode` 必须是 `secure`：如果回退到 NORMAL 学习转发，不同租户之间的广播帧可能被错误地泛洪出去，隔离将被破坏。本项目由于只有一张租户网络（VNI=1），隔离语义不会产生可见差异，但在阅读流表时仍能看到 `tun_id=0x1` 的匹配与 `set_tunnel:0x1` 的动作，这是 VXLAN 数据面的典型特征。

## 12.6 安全组在数据面的实现与 Noop 缺口

### 12.6.1 三种防火墙驱动的实现差异

Neutron 的 OVS 代理支持三种防火墙驱动，它们在数据面的落点完全不同。`neutron.agent.linux.iptables_firewall.OVSHybridIptablesFirewallDriver`（简称 hybrid）通过前面介绍的 `qbr-*` Linux 网桥承载 iptables 规则，把过滤与 OVS 转发解耦；`neutron.agent.firewall.NoopFirewallDriver` 不安装任何规则，只保留 API 语义；而 `neutron.agent.ovs_firewall` 下的 `openvswitch` 驱动（配置中写作 `openvswitch`）则把安全组直接编译为 `br-int` 上的 OpenFlow 流表，并借助内核连接跟踪模块 `nf_conntrack` 与 `ipset` 完成"有状态"判定。第三种方式不引入额外的 Linux 网桥，性能与排障都更集中，是当前 ML2/OVS 部署推荐的选择，也是第 15 章安全治理中建议恢复的目标形态。

| 对比项 | NoopFirewallDriver | iptables / hybrid | openvswitch |
|---|---|---|---|
| 过滤落点 | 无 | `qbr-*` 上的 iptables | `br-int` 上的 OpenFlow 流表 |
| 额外内核对象 | 无 | `qbr`、`qvb`、iptables 规则 | `ipset`、`nf_conntrack` 流表 |
| 有状态判定 | 无 | conntrack | conntrack（`ct_state` 匹配） |
| 反欺骗（端口安全） | 不生效 | 生效 | 生效 |
| 本项目现状 | 启用 | 未使用 | 未启用 |
| 切换代价 | 仅需改配置并重启代理 | 重新出现 `qbr` 路径 | 产生较多流表，需观察 conntrack 内存占用 |

当 `openvswitch` 防火墙驱动启用时，`neutron-openvswitch-agent` 会为每个端口在 `br-int` 上安装若干组流表：第一组在 table 0 对入向报文按 `in_port` 分类；第二组在安全组表（通常是 table 70 之后的若干表）对报文的源 MAC、源 IP 做反欺骗校验，不符合端口允许地址对的报文被 `drop`；第三组借助连接跟踪状态决定新连接是否放行，匹配到放行规则的新连接会执行 `ct(commit)` 并把后续回程流交给已建立的连接；最后一组把允许的报文交回正常转发流水线。排查这类部署时，`ovs-ofctl dump-flows br-int | grep -E 'ct_state|ct\('` 可以观察到大量连接跟踪相关动作，`ipset list` 可以看到以端口或规则命名的地址集合。

### 12.6.2 本项目的数据面缺口

本项目的两处 `firewall_driver` 都是 `NoopFirewallDriver`，且 `enable_security_group = true`。在数据面上，这意味着 `br-int` 上不存在任何"因安全组而丢弃"的流表，实例之间、实例与外部之间的访问控制完全缺失；`port_security` 扩展所描述的反欺骗能力同样不生效，理论上实例可以伪造源 MAC 或源 IP 发送报文。与之对应，第 11 章中创建的 `default` 组规则（ICMP 与 TCP 22）只存在于数据库与 API 返回值中，对转发结果没有影响。这一缺口在设计实验时是优点——降低了单机环境排障的复杂度，避免了 conntrack 与无 KVM 环境下的兼容问题；但在对外提供服务的场景中就是明确的安全风险。正确的态度是把它作为"已知限制"记录在案，并在任何生产化改造中把恢复安全组列入必做项，而不是把"规则能创建"误认为"规则已生效"。验证这一缺口的方法并不复杂：在启用与未启用安全组两种状态下分别执行 `ovs-ofctl dump-flows br-int | grep -c ct`，统计值会出现数量级差异；也可以在 `default` 组删除全部入方向规则后，从另一台实例发起 TCP 连接，若仍能建立连接即可确认过滤未生效。CloudOps 的"中间件管理 → Open vSwitch"页面提供了网桥、端口与流表的只读视图，适合在不登录主机的情况下快速确认"流表是否含安全组相关规则"，但任何变更仍需回到主机执行并做好备份。

## 12.7 qrouter 命名空间的 NAT 与浮动 IP 路径

### 12.7.1 命名空间内的三层转发

`neutron-l3-agent` 为每个路由器创建 `qrouter-<路由器 ID>` 命名空间后，会在其中完成三类工作：地址配置，即 `qr-*`（租户侧，`10.0.0.1`）与 `qg-*`（外部侧，占用 provider 网段地址）两个接口的地址与路由；源地址转换，即租户实例主动访问外部网络时，把源地址 `10.0.0.x` 转换为 `qg-*` 的地址（配合主机侧的 MASQUERADE 最终借用 `ens33` 出口）；目的地址转换，即外部访问浮动 IP 时，把目的地址 `192.168.100.150` 改写为实例固定 IP `10.0.0.89`，并在回程时还原。这些规则以 `neutron-l3-agent-` 为前缀组织，例如 `neutron-l3-agent-PREROUTING`、`neutron-l3-agent-float-snat`、`neutron-l3-agent-snat`、`neutron-l3-agent-OUTPUT`、`neutron-l3-agent-FORWARD`、`neutron-l3-agent-INPUT`，并由命名空间内的 `ip route` 决定 `10.0.0.0/24` 与默认路由的走向。路由表并不复杂，却决定了"通与不通"：命名空间中通常有一条指向 `10.0.0.0/24` 的直连路由（经 `qr-*`），一条指向 `192.168.100.0/24` 的直连路由（经 `qg-*`），以及一条经 `qg-*` 网关的默认路由。租户实例访问外部地址时，报文先命中默认路由被送往 `qg-*` 对应的下一跳，再由主机内核继续转发；面向浮动 IP 的流量则由 `qg-*` 入站并命中 DNAT 规则。用 `ip netns exec qrouter-* ip route` 与 `ip route get 10.0.0.89` 可以核对路由是否符合预期，若缺少默认路由或直连路由被误删，症状通常是"部分网段通、外部全不通"，与 NAT 规则缺失的症状容易区分。

关于端口所在网桥，需要澄清一个容易产生误解的细节：在标准 ML2/OVS 实现中，`qg-*` 与 `qr-*` 都是 `br-int` 上的端口，L3 命名空间通过 OVS 内部端口看到它们；来自 `qg-*` 的外部网段流量由 `br-int` 中的流表（依据目的 MAC / 网段分类）输出到 `br-ex` 的相应端口，再由 `br-ex` 经 `veth-ex` 送往内核协议栈。项目架构文档中的链路示意图把 `qg-` 画在 `br-ex` 一侧，是为了强调其"逻辑上属于外部网络"的位置，排障时应以 `ovs-vsctl list-ports br-int` 与 `ovs-vsctl list-ports br-ex` 的真实输出为准，而不要预设某个端口一定挂在某张桥上。

### 12.7.2 南北向完整路径与插图

将上述环节串联，外部主机访问 `test-vm` 的完整路径可以分解为：外部流量进入 `ens33` → 主机 iptables 的 `fip-nat` 规则（若使用主机端口映射）把它 DNAT 为浮动 IP `192.168.100.150:22` → 内核经 `veth-host` 路由至 `192.168.100.0/24` → 从 `veth-ex` 进入 `br-ex` → 流表把目的为 `192.168.100.150` 的流量送入 `qrouter-*` 命名空间的 `qg-*` 接口 → 命名空间 iptables 把目的地址 DNAT 为 `10.0.0.89` → 经 `qr-*` 回到 `br-int` → 流表按实例端口 MAC 转发至 `tap*` → 实例 `eth0`。回程时报文按相反方向经过 `br-int`、`qr-*`，在命名空间内做 SNAT 还原为浮动 IP，再经 `qg-*`、`br-ex`、主机路由与 `fip-nat` 的 `MASQUERADE` 还原回外部主机。下图给出了与上述过程对应的数据包路径示意，其中包含从实例网卡到 provider 网络的典型转发链路与浮动 IP NAT 的位置关系。

![图 12-2 Open vSwitch 虚拟机网络数据包路径](../figures/fig-04-01-ovs-network-path.svg)

*图 12-2 Open vSwitch 虚拟机网络数据包路径*

为了便于逐段核对，下表把路径拆分为若干观察区间，并标明每一区间"应该看到什么"。

| 区间 | 观察对象 | 预期现象 | 异常时的含义 |
|---|---|---|---|
| 外部 → 主机端口映射 | `iptables -t nat -L PREROUTING -n` | 存在目的端口 DNAT 到浮动 IP 的规则 | 映射未建立或未重放 |
| 主机 → provider 网络 | `ip route get 192.168.100.150` | 经 `veth-host` 出，源地址 `192.168.100.1` | 路由或 veth 丢失 |
| `br-ex` → `br-int` | `ovs-ofctl dump-flows br-ex`、`br-int` 计数 | 与 `192.168.100.150` 相关的流表计数增长 | 外部网段流表未安装 |
| 路由命名空间 → 实例 | `ip netns exec qrouter-* iptables -t nat -L -n -v` | `PREROUTING` 中 DNAT 到 `10.0.0.89` 的计数增长 | 浮动 IP 未绑定或规则未下发 |
| `br-int` → 实例 | `ovs-ofctl dump-flows br-int` 中目的 MAC 匹配项 | 计数增长；`tap` 端口收包增长 | 端口 DOWN 或 MAC 未学习 |
| 回程 | `conntrack -L`、`dump-flows` 的 SNAT 规则 | 存在对应的已建立连接条目 | 非对称路由或 NAT 未还原 |

## 12.8 fip-nat 端口映射与两层 NAT

### 12.8.1 为什么需要主机端口映射

本环境中浮动 IP 位于 `192.168.100.0/24`，管理网位于 `192.168.43.0/24`，两者之间只有主机内核具备路由能力；外部管理机并不存在到 `192.168.100.0/24` 的路由。因此即使 `openstack floating ip create` 成功、浮动 IP 已绑定到 `test-vm`，从管理机直接 `ssh 192.168.100.150` 仍然不通，必须在主机上做一次端口映射。`fip-nat.sh` 的实现很短，但它精确覆盖了所有容易遗漏的环节：

```bash
#!/bin/bash
# 用法: fip-nat.sh <目标IP> <主机端口> [目标端口]
FIP=$1; HPORT=$2; VPORT=${3:-22}
HOSTIP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')

# 外部进入的流量走 PREROUTING，主机自身发起的访问走 OUTPUT
for CH in PREROUTING OUTPUT; do
  iptables -t nat -C $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} \
    -j DNAT --to-destination ${FIP}:${VPORT} 2>/dev/null || \
  iptables -t nat -A $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} \
    -j DNAT --to-destination ${FIP}:${VPORT}
done
iptables -t nat -A POSTROUTING -d ${FIP}/32 -p tcp --dport ${VPORT} -j MASQUERADE
iptables -A FORWARD -d ${FIP}/32 -p tcp --dport ${VPORT} -j ACCEPT
# 持久化到 /etc/openstack-fip-nat.rules，由 ovs-provider.service 开机重放
```

这段脚本的设计要点有四处。第一，`HOSTIP` 通过 `ip route get 1.1.1.1` 读取源地址得到，避免把主机地址写死；第二，同时写入 `PREROUTING` 与 `OUTPUT` 链，前者服务外部主机的入站访问，后者服务主机自身（或经主机本地路由发起的）访问，缺失 `OUTPUT` 时会出现"局域网其他机器能连、在主机上却连不上"的现象，这是项目早期实际遇到并修复的问题；第三，`POSTROUTING` 中对目的为 `FIP:VPORT` 的流量做 `MASQUERADE`，使得被 DNAT 后的报文携带一个在 `192.168.100.0/24` 中合法且可回程的源地址，避免实例看到"源地址来自陌生网段"而无法回包；第四，把三元组写入 `/etc/openstack-fip-nat.rules` 并保持幂等去重，开机时由 `ovs-provider.service` 逐条重放，因为 iptables 规则本身不持久。

### 12.8.2 两层 NAT 的叠加关系

当 `fip-nat.sh` 的目标 IP 是一个浮动 IP 时，路径上会出现两层目的地址转换：第一层在主机根命名空间，把 `192.168.43.5:2222` 改写为 `192.168.100.150:22`；第二层在 `qrouter-*` 命名空间，把 `192.168.100.150:22` 改写为 `10.0.0.89:22`。回程则依次在路由器命名空间把源地址还原为 `192.168.100.150`、在主机 `POSTROUTING` 中还原为 `192.168.43.5`（由 MASQUERADE 的连接跟踪完成）。这种叠加在功能上没有障碍，但会给排障带来一个要求：抓包时必须明确自己在哪一层，看到的目的地址是 `192.168.100.150` 还是 `10.0.0.89` 取决于抓包位置；同样，`iptables -t nat -L -n -v` 的计数也要分别在根命名空间与 `qrouter-*` 命名空间中分段核对。

当 `fip-nat.sh` 的目标 IP 是三台 Kubernetes 节点的 `192.168.100.101`～`103` 时，并不存在浮动 IP 这一层，第一层 DNAT 直接把主机端口映射到实例固定地址，随后由主机路由经 `veth-host` 送入 `br-ex` 与 `br-int`，再由 `br-int` 的流表送达实例。这正是本项目 K8s 节点 SSH（2223/2224/2225）、API Server（16443→6443）、NodePort（30080、30443）以及 CloudOps（30888→30888）的接入方式。下表汇总当前持久化的映射关系，规则的权威来源为 `/etc/openstack-fip-nat.rules`。

| 主机端口 | 目标 IP:端口 | 目标对象 | 典型用途 |
|---|---|---|---|
| 2222 | `192.168.100.150:22` | test-vm（经浮动 IP） | 测试实例 SSH |
| 2223 / 2224 / 2225 | `192.168.100.101/102/103:22` | K8s master / worker1 / worker2 | 节点 SSH 管理 |
| 16443 | `192.168.100.101:6443` | kube-apiserver | 本地 kubectl 接入 |
| 30080 | `192.168.100.101:30080` | NodePort `web` 服务 | 测试应用 HTTP 访问 |
| 30443 | `192.168.100.101:30443` | Kubernetes Dashboard | 集群控制台（HTTPS 自签） |
| 30888 | `192.168.100.101:30888` | CloudOps Service | 云管平台 Web 入口 |

### 12.8.3 使用边界与风险

端口映射虽然解决了可达性，但也引入了三类需要管理的风险。其一是暴露面扩大：`2222`～`2225` 把所有实例的 SSH 暴露在管理网上，且由于安全组为 Noop，映射端口一旦建立，任何能到达 `192.168.43.5` 的地址都可以尝试登录，只能依赖实例内的口令与密钥强度防护。其二是端口冲突：主机端口是全局命名空间中的单一资源，重复映射同一端口会被 `-C` 判断为已存在而静默跳过，导致"看似添加成功、实际指向旧目标"的隐患，添加前应先用 `iptables -t nat -L -n | grep <端口>` 核对现有规则。其三是持久化的依赖：`ovs-provider.service` 若被禁用或执行失败，映射会在重启后丢失；排查"昨天好用今天不通"时，应把"服务是否开机自启、规则文件是否存在、规则是否被重放"作为固定检查项。这些注意事项与第 15 章的端口治理、防火墙策略直接相关。日常清理映射时，应同时删除三个链上的规则并从 `/etc/openstack-fip-nat.rules` 中移除对应行，否则下次开机重放会让已废弃的映射"复活"；推荐把当前全部映射用 `iptables -t nat -S | grep DNAT` 与规则文件对照一次，形成"文件即事实来源"的管理习惯。此外，端口映射的变更属于跨层操作，建议在变更记录中注明目标 IP、主机端口、目标端口与业务用途，并与 CloudOps 审计日志中的操作时间相互印证，避免出现无人认领的映射长期暴露在管理网上。

## 12.9 OVS 流表与 tcpdump 排障

### 12.9.1 从流表计数定位丢包点

流表计数是 OVS 排障最有力的工具，使用方法是"先取样、再触发、后对比"。先执行 `ovs-ofctl dump-flows br-int` 记录基线，然后让问题流量重放一次（例如重新发起一次 SSH 连接），再次执行并对比 `n_packets` 的变化。若没有任何流表计数增长，说明报文根本没有到达 `br-int`，应回到上一层检查 tap 是否存在、实例是否真正发出报文（可在 tap 上抓包）、以及 `br-ex` 或隧道端口是否有入向计数；若计数增长到某一条 `drop` 规则，则根据该规则的位置判断是安全组、反欺骗还是 MTU 相关丢弃；若正常命中转发规则但实例仍无响应，则问题更可能在实例内部（例如实例防火墙、监听进程、IP 配置错误）。`ovs-ofctl dump-ports br-int` 可以给出每个端口的收发包与丢包计数，适合快速判断"是否到达该端口"。

```bash
# 1) 流表与端口计数
ovs-ofctl dump-flows br-int | wc -l
ovs-ofctl dump-flows br-int | grep -E "drop|ct_state" | head
ovs-ofctl dump-ports br-int
ovs-vsctl list-ports br-int
ovs-vsctl list-ports br-ex

# 2) 在内核数据通路层交叉验证
ovs-appctl dpif/dump-flows br-int | head -20
ovs-vsctl get Interface <端口名> statistics

# 3) 分段抓包：实例口 → 集成桥 → 路由命名空间 → provider → 物理口
tcpdump -n -e -i tap<前缀> host 10.0.0.89
ovs-tcpdump -i qr-<前缀> -n -e port 22
ip netns exec qrouter-<路由器ID> tcpdump -n -e -i qg-<前缀>
tcpdump -n -e -i veth-host port 22
tcpdump -n -e -i ens33 port 2222
```

### 12.9.2 分段抓包与命名空间观察

`tcpdump` 在 OVS 数据面上有若干"必须知道"的落点。实例的 tap 设备在根命名空间中可见，可以直接抓包，看到的是实例收发的原始以太网帧；`qvb`/`qvo` 若存在，同样可在根命名空间抓包；`qg-*` 与 `qr-*` 位于 `qrouter-*` 命名空间中，必须用 `ip netns exec` 进入命名空间才能看到接口与抓包；`veth-host` 与 `ens33` 位于根命名空间，分别代表 provider 网段的最外侧与主机出口。对隧道流量，若要验证 VXLAN 封装，可在承载隧道端点的接口上抓 UDP 4789 端口，并观察外层 IP 与 VNI（`tcpdump` 对 VXLAN 有解析支持时可以直接打印 VNI）。此外 `conntrack -L` 与 `ip netns exec qrouter-* conntrack -L` 能显示当前连接跟踪表项，对于排查"去程通、回程不通"的非对称路径问题非常有效。

| 现象 | 建议抓包 / 观察位置 | 判读要点 |
|---|---|---|
| 同网段实例互 ping 不通 | 两台实例的 tap、`br-int` 流表 | 是否学到目的 MAC；是否有 MAC 洪水限制或端口 DOWN |
| 实例访问外网失败 | tap → qrouter `qr-*` → `qg-*` → `veth-host` → `ens33` | 在哪一跳源地址未被 SNAT；`ip_forward` 是否为 1 |
| 浮动 IP 不通 | `br-ex` 流表、`qrouter-*` 的 nat 表、`conntrack` | FIP 是否绑定、DNAT/SNAT 规则是否存在、回程是否命中 |
| 主机端口映射不通 | 根命名空间 nat 表、`OUTPUT` 链、`FORWARD` 链 | 是否缺少 `OUTPUT` 规则；`FORWARD` 是否被默认策略丢弃 |
| 大包不通、小包正常 | 涉及接口的 MTU、`ping -M do -s` | VXLAN 封装开销导致路径 MTU 不足 |
| 隧道不通（多节点场景） | UDP 4789、`ovs-vsctl show` 的隧道端口 | `local_ip` 是否互通、远端 VTEP 是否可达 |

### 12.9.3 综合案例：浮动 IP 已绑定但仍不可达

设想如下现象：`openstack floating ip list` 显示 `192.168.100.150` 已绑定到 `10.0.0.89`，`openstack server list` 显示 `test-vm` 处于 ACTIVE，但在主机上执行 `ssh cirros@192.168.100.150` 超时。按照本章的方法，可以按以下顺序逐步收敛。第一步确认主机到浮动 IP 的路由与连通性：`ip route get 192.168.100.150` 应指向 `veth-host`，`ping 192.168.100.150` 是否通；若 `ping` 同样不通，问题在主机到 `qrouter` 之间，若 `ping` 通而 SSH 不通，则问题更可能在实例内部或端口映射。第二步检查 `qrouter-*` 命名空间：`ip netns list` 确认命名空间存在，`ip netns exec qrouter-* ip addr` 确认 `qr-*` 为 `10.0.0.1`、`qg-*` 位于 `192.168.100.0/24`；随后查看 `iptables -t nat -L -n -v`，若 `neutron-l3-agent-PREROUTING` 链中没有目的为 `192.168.100.150` 的 DNAT 规则，说明浮动 IP 绑定事件未被 L3 代理处理，可重启 `neutron-l3-agent` 后重试。第三步检查 OVS 端口：`ovs-vsctl list-ports br-ex` 是否包含 `veth-ex`，`ovs-vsctl list-ports br-int` 是否包含 `qg-*`、`qr-*` 与 `tap*`，并用 `ovs-ofctl dump-flows br-int` 观察是否有目的 MAC 匹配项且计数增长。第四步用 `conntrack -L | grep 192.168.100.150` 与命名空间内的 `conntrack -L` 判断是否存在单向连接条目，若只有去程而无回程，往往是 NAT 还原规则缺失或非对称路由所致。第五步在 `qg-*` 与 tap 上抓包，观察 SYN 是否到达实例、SYN-ACK 是否返回。多数情况下，这一流程会在第二或第三步找到根因；若五个步骤全部正常而仍不通，才需要进入实例内部检查其防火墙与 `sshd` 监听状态。

最后需要强调一条工程习惯：在做任何 OVS 流表或 iptables 修改之前，先保存当前状态（`ovs-ofctl dump-flows br-int > /tmp/br-int.flows.bak`、`iptables-save > /tmp/iptables.bak`），修改后用对比工具核验差异；不要在生产或实验环境直接执行 `ovs-ofctl del-flows br-int` 之类的清空操作，因为恢复依赖 `neutron-openvswitch-agent` 重新计算并下发，期间所有网络会短暂中断。把"可回滚"作为数据面操作的前提，是本章所有排障方法能够安全使用的基础。

## 本章小结

本章从数据面视角完整拆解了 OpenStack 基于 OVS 的转发体系。OVS 由 `ovsdb-server`、`ovs-vswitchd` 与内核数据通路组成，前者保存配置、中者决定流表、后者执行快路径转发；网桥、端口、流表与表号构成配置语言，`ovs-ofctl dump-flows` 的计数与动作是定位问题的第一手证据。`br-int` 承载全部 Neutron 管理端口，`br-ex` 承载逻辑物理网络，`bridge_mappings = provider:br-ex` 是二者之间的契约；本项目在单网卡约束下用 `veth-ex`/`veth-host` 对构造 provider 网络，并以 iptables `MASQUERADE` 借用 `ens33` 出口，使管理连接与云网络互不影响。实例接入在标准模型中经过 tap、`qbr-*`、`qvb-*`、`qvo-*`，在本项目 Noop 防火墙驱动下简化为 tap 直连 `br-int`；VXLAN 通过 VNI 与 `tun_id` 实现租户隔离，单机场景下隧道端口存在但不承载流量。`qrouter-*` 命名空间用 iptables 完成 SNAT 与浮动 IP DNAT，`fip-nat.sh` 再在主机层叠加一层端口映射，从而让管理网能够访问 `192.168.100.0/24` 内的浮动 IP 与节点地址；两层 NAT 的叠加要求排障时明确抓包层次。掌握流表计数、分段 `tcpdump`、命名空间内 `iptables` 与 `conntrack` 的联合观察方法，就能把"网络不通"从模糊现象收敛为确定的丢包位置，为第 13 章的 Web 入口分析与第 14 章的系统化排障奠定数据面基础。需要再次强调的是，数据面的所有结论都应以"命令输出与计数器变化"为依据，任何仅凭配置文件推断"应该能通"的判断都可能在多层 NAT 与桥接叠加的环境中被推翻。

## 思考与实践

1. 在本环境中执行 `ovs-vsctl show`，记录 `br-int` 与 `br-ex` 上的所有端口及其类型，指出哪些属于实例、哪些属于路由器、哪些属于隧道或 veth，并说明如何用 `external_ids` 把实例端口映射回 OpenStack 实例。
2. 选择 `test-vm` 与其浮动 IP，分别计算它在三层路径中被 DNAT 与 SNAT 改写的次数，画出一张包含源地址、目的地址随时间变化路径的表格，并标注每一层所在命名空间。
3. 在 `rhel` 或 `openEuler` 主机上执行 `iptables -t nat -L PREROUTING -n -v` 与 `ip netns exec qrouter-* iptables -t nat -L -n -v`，对比 `test-vm` 的一次 `ssh -p 2222` 连接前后哪些规则计数增长，据此判断是否存在"回程未还原"的问题。
4. 若将 `l2_population` 设为 `true` 并扩展到两台计算节点，请列出 OVS 流表与隧道端口需要满足的五个条件，并说明在第二台节点上执行 `ovs-vsctl show` 时预期看到哪些变化。
5. 设计一个实验验证 Noop 防火墙驱动的缺口：在 `default` 安全组中删除全部入方向规则后，从另一台实例访问 `test-vm` 的 22 端口，记录结果并解释原因；随后按第 15 章的方法把 `firewall_driver` 切换为 `openvswitch`，重复实验并对比流表差异。
6. 若主机重启后发现 `2222` 端口映射失效，请给出从"检查规则文件、检查 oneshot 单元、检查 iptables 规则、重新执行脚本"的完整恢复流程，并说明每一步的验证命令。
