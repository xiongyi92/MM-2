# 第 20 章 Flannel 网络与集群通信

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

第 19 章解决了“如何找到服务”的问题，本章回答更底层的问题：Pod 的数据包究竟如何从一台节点的容器出发，穿过宿主机内核，到达另一台节点的容器？Kubernetes 本身并不实现 Pod 网络，它只规定了接口：通过 CNI（Container Network Interface，容器网络接口）规范把网络配置交给插件，把节点 Pod 网段的分配交给控制器。本项目选用的插件是 Flannel v0.25.5，后端类型为 VXLAN，Pod 网段为 `10.244.0.0/16`，每节点切分一个 `/24` 子网；三台虚拟机接入 OpenStack 的 provider 扁平网络 `192.168.100.0/24`，因此 VXLAN 隧道的外层 UDP 报文直接在这张二层网络上传输。理解 Flannel 的组件分工、`/run/flannel/subnet.env` 与 CNI 插件链的关系、`flannel.1` 隧道设备的 FDB 与 ARP 表项、同节点与跨节点的转发差异，以及如何用 `tcpdump` 在隧道口与物理网卡上观察封装前后报文，是排查“同节点通、跨节点不通”“大包不通”“Pod 无法访问外部”等网络故障的根本能力。

本章学习目标包括：（1）说明 CNI 规范的调用模型与 Flannel 提供的插件链；（2）描述 Flannel 的组件构成、清单结构与关键配置；（3）解释 Pod CIDR 如何被切分为节点子网并写入节点对象；（4）掌握 VXLAN 设备、FDB、ARP 与路由表在数据面中的作用；（5）画出并解释同节点与跨节点的完整转发路径与封装过程；（6）能够设计抓包方案验证跨主机通信，并系统排查 Flannel 网络故障；（7）理解 Flannel 与 OpenStack 底层网络的叠加关系与 MTU 约束。

**关键词**：CNI；Flannel；VXLAN；Pod CIDR；subnet.env；flannel.1；cni0；FDB；ARP；VXLAN 封装；MTU

## 20.1 CNI 规范与插件链

### 20.1.1 CNI 的调用模型

CNI 是一份描述“容器运行时如何调用网络插件”的规范，其内容包含配置格式、插件二进制接口与生命周期操作三部分。运行时在创建 Pod 沙箱时，按以下顺序完成网络配置：读取节点上 `/etc/cni/net.d/` 目录中按文件名排序第一个合法的配置文件（`.conf`、`.conflist` 或 `.json`），其中包含 `cniVersion`、`name`、`type` 与插件特有字段；随后以子进程方式执行 `/opt/cni/bin/` 下名为 `type` 的插件二进制，并通过环境变量传入操作类型（`CNI_COMMAND` 取 ADD、DEL、CHECK、VERSION、STATUS）、容器 ID（`CNI_CONTAINERID`）、网络命名空间路径（`CNI_NETNS`）、容器内接口名（`CNI_IFNAME`）、附加参数（`CNI_ARGS`）与插件搜索路径（`CNI_PATH`）；插件在容器网络命名空间中创建接口、配置地址与路由，并以 JSON 形式把结果（接口列表、分配的 IP、路由、DNS 配置）返回给运行时。当 Pod 销毁时，运行时以 DEL 命令再次调用同一插件清理接口与地址分配。规范之所以把“参数通过环境变量传入、结果通过标准输出返回”，是为了让插件可以用任何语言实现而不依赖库绑定，这也是 Flannel 插件以独立二进制形式存在的原因。

`.conflist` 允许把多个插件串联成链：运行时依次调用列表中的插件，前一个插件的输出作为后一个插件的输入，从而把“创建接口与分配地址”（如 bridge + host-local）、“端口映射”（portmap）、“带宽限制”（bandwidth）、“防火墙规则”（firewall）等职责拆开。Kubernetes 的 kubelet 并不直接执行这些二进制，而是通过 CRI 请求 containerd 完成；containerd 的 CRI 插件内嵌了 CNI 库，负责读取配置、准备调用环境并汇总结果，若 CNI 配置缺失或插件执行失败，Pod 沙箱创建就会失败，事件中会出现与网络相关的错误，节点则因 `NetworkPluginNotReady` 而无法进入 Ready——这正是第 17 章强调 CNI 对节点可用性具有决定性影响的技术原因。

### 20.1.2 Flannel 的 CNI 插件链

Flannel 并非只提供一个插件，而是一组协作组件。其核心守护进程 `flanneld` 负责与集群控制面交互、确定本节点子网、建立隧道设备、维护路由与邻居表项，并把本节点的网络参数写入 `/run/flannel/subnet.env`，其中包含 `FLANNEL_NETWORK`、`FLANNEL_SUBNET`、`FLANNEL_MTU` 与 `FLANNEL_IPMASQ` 四项。CNI 侧的 `flannel` 插件二进制在收到 ADD 请求时读取该文件，据此构造一份“委托配置”，把实际接口创建与地址分配委托给标准的 `bridge`、`host-local` 与 `portmap` 等插件执行：`bridge` 插件创建 veth 对，一端放入容器作为 `eth0`，另一端连到宿主机的 `cni0` 网桥；`host-local` 插件从本节点子网中分配地址并记录在 `/var/lib/cni/networks/` 目录；`portmap` 插件处理 `hostPort` 映射。因此，从 CNI 视角看，Flannel 是“控制面子网管理 + 数据面委托给 bridge 与 host-local”的组合，它不自己实现网桥与地址池，而是复用标准插件，把差异化的部分集中在子网分配与跨节点转发上。

| CNI 操作 | 触发时机 | Flannel 链路中的执行者 | 结果 |
|---|---|---|---|
| ADD | 创建 Pod 沙箱 | flannel 插件 → bridge、host-local、portmap | 创建 veth、接入 cni0、分配子网地址、写入容器路由 |
| DEL | 销毁 Pod 沙箱 | 同上逆序清理 | 删除 veth、释放地址记录 |
| CHECK | 运行时校验网络状态 | flannel 插件转交委托插件 | 校验接口、地址与路由是否完整 |
| VERSION | 运行时探测插件版本 | flannel 插件 | 返回支持的 CNI 规范版本 |
| STATUS | 插件就绪度查询 | flannel 插件 | 报告插件是否可用 |

表 20-1 CNI 操作在 Flannel 链路中的执行关系

理解插件链的一个直接推论是：容器内的默认路由指向 `cni0` 的地址（即本节点子网的网关），而不是指向 `flannel.1`。容器到同节点其他 Pod 的流量经 `cni0` 二层直达；到跨节点 Pod 的流量则先到达宿主机，再由宿主机路由表决定从 `flannel.1` 发出。由此可知，Pod 的 MTU 受到隧道封装开销的约束，而容器内看到的网关地址正是节点子网的 `.1` 地址。

## 20.2 Flannel 的部署形态与关键配置

### 20.2.1 清单结构与运行组件

本项目使用 Flannel v0.25.5，清单 `kube-flannel.yml` 从项目发布地址经 `gh-proxy.com` 代理下载后由 `kubectl apply -f` 应用。清单包含五类对象：`kube-flannel` 命名空间；服务账号 `flannel` 及绑定到 `flannel` ClusterRole 的 ClusterRoleBinding，权限涵盖读取节点与 Pod、更新节点状态等；ConfigMap `kube-flannel-cfg`，其中同时保存 CNI 配置文件 `cni-conf.json` 与网络配置 `net-conf.json`；以及 DaemonSet `kube-flannel-ds`。DaemonSet 的每个 Pod 以 hostNetwork 模式运行，包含两个初始化容器与一个主容器：`install-cni-plugin` 把 Flannel 的 CNI 插件二进制安装到节点的 `/opt/cni/bin`；`install-cni` 把 `cni-conf.json` 写入节点的 `/etc/cni/net.d/10-flannel.conflist`；主容器 `kube-flannel` 以 `--ip-masq --kube-subnet-mgr` 参数启动 `flanneld`，通过挂载 `/run/flannel` 把子网参数暴露给宿主机与 CNI 插件，同时挂载 `/etc/cni/net.d`、`/opt/cni/bin` 与 xtables 锁文件等路径。初始化容器与主容器之间的分工意味着“CNI 配置与二进制”由 DaemonSet 自动分发到每个节点，这是 Flannel 相较手工安装 CNI 的便利之处。

`kube-subnet-mgr` 是 Flannel 与 Kubernetes 的集成点：flanneld 不再依赖独立的 etcd 存储子网信息，而是直接 watch 节点对象的 `spec.podCIDR` 与节点注解等数据，从中得知本节点子网与其他节点的子网列表。这一设计让 Pod 网段的唯一来源保持为 Kubernetes API —— 第 17 章介绍的 kube-controller-manager 分配结果，避免了“两套子网账本”不一致的问题。因此，若节点上 `spec.podCIDR` 为空（例如初始化时未传 `--pod-network-cidr` 或控制器参数被改动），flanneld 将无法确定本节点子网，Pod 会卡在创建阶段，这是排查 Flannel 启动失败时首先要确认的前置事实。

```json
// kube-flannel-cfg 中 net-conf.json（v0.25.5 默认结构）
{
  "Network": "10.244.0.0/16",
  "Backend": {
    "Type": "vxlan"
  }
}
```

清单中的 `net-conf.json` 只声明了总网段与后端类型，VXLAN 的 VNI 与端口沿用默认值：VNI 为 1，UDP 目的端口为 8472。后端配置还可以指定 `VNI`、`Port`、`DirectRouting`（在节点同子网时走直路由）、`GBP` 等扩展项，本项目保持默认，即纯 VXLAN 隧道，未启用 DirectRouting 优化。项目环境不涉及在节点间手工同步 Flannel 配置，全部通过 DaemonSet 自动下发；当需要调整后端参数时，应修改 `kube-flannel-cfg` 并滚动重启 DaemonSet，使新的 `net-conf.json` 生效，且变更需在所有节点一致，否则不同节点对隧道的理解不一致会导致互通失败。

### 20.2.2 节点上的文件落点

Flannel 在节点上留下的关键文件与目录可以用下表梳理。它们是排查网络的“地面线索”：当 Pod 网络异常时，依次确认这些文件是否存在、内容是否与预期一致，往往比直接翻阅日志更快。

| 路径 | 产生者 | 作用 | 异常时的表现 |
|---|---|---|---|
| `/etc/cni/net.d/10-flannel.conflist` | DaemonSet 的 `install-cni` 初始化容器 | 告知运行时使用 flannel 插件链 | 文件缺失则 Pod 沙箱创建失败，节点报 NetworkPluginNotReady |
| `/opt/cni/bin/flannel` 等 | `install-cni-plugin` 初始化容器（以及 containerd 自带插件） | CNI 插件二进制 | 缺失则 kubelet 报无法执行 CNI 插件 |
| `/run/flannel/subnet.env` | flanneld 主容器写入 | 本节点子网、MTU、IPMASQ 参数 | 缺失则 CNI 插件无法构造委托配置，Pod 无 IP |
| `/var/lib/cni/networks/` | host-local IPAM | 地址分配记录 | 残留记录可能造成地址冲突或释放失败 |
| `/etc/kube-flannel/`（容器内） | ConfigMap 挂载 | `cni-conf.json`、`net-conf.json` 来源 | 配置修改后未滚动重启则不生效 |
| 节点接口 `cni0`、`flannel.1` | flanneld 与委托插件 | 本机网桥与 VXLAN 隧道设备 | 缺失则同节点或跨节点不通 |

表 20-2 Flannel 在节点上的关键文件与设备

`subnet.env` 中的 `FLANNEL_MTU` 是影响“大包不通”类问题的关键参数。VXLAN 封装会在原始以太网帧之外增加外层 IP 头（20 字节）、外层 UDP 头（8 字节）与 VXLAN 头（8 字节），共约 50 字节开销；当底层网卡 MTU 为 1500 时，隧道设备与 Pod 接口的 MTU 会被设置为 1450，从而保证封装后的报文不超过 1500 字节、无需分片。flanneld 根据底层出口网卡的 MTU 自动推算该值，并写入 `subnet.env` 供 CNI 插件设置容器 `eth0` 与 `cni0` 的 MTU。如果底层网络的 MTU 低于 1500（例如再叠加一层 OpenStack 租户 VXLAN 隧道的虚拟机），flanneld 推算出的值会相应降低；反之若有人手工调整了网卡 MTU 而未重启 Flannel，Pod 与隧道设备的 MTU 可能不一致，表现为小包能通、大包（如 HTTP 大响应、TLS 握手后的数据传输）卡住或超时。

## 20.3 Pod CIDR 与节点子网分配

### 20.3.1 从集群网段到节点子网

集群创建时，`kubeadm init --pod-network-cidr=10.244.0.0/16` 把该网段写入控制面的配置，kube-controller-manager 以 `--cluster-cidr=10.244.0.0/16` 与 `--allocate-node-cidrs=true` 启动，并按 `--node-cidr-mask-size`（IPv4 默认 24）把大网段切成若干 `/24` 子网，依次分配给注册的节点，写入 `Node.spec.podCIDR`。本项目的三个节点分别获得 10.244.0.0/24、10.244.1.0/24 与 10.244.2.0/24。flanneld 启动后读取本节点的 `podCIDR`（以及集群中其他节点的子网列表），把节点子网写入 `subnet.env`，并在本机创建 `cni0` 网桥、为其配置该子网的 `.1` 地址作为 Pod 的网关；同时为每个其他节点的子网创建一条经由 `flannel.1` 的路由，并在 `flannel.1` 与本机节点子网之间建立 ARP 应答与 FDB 映射。至此，三台节点各自持有“本机子网 + 两条远端子网路由 + 一条隧道”的网络视图，整体上构成了一个所有 Pod 共享的扁平三层网络。

`10.244.0.0/16` 可切分为 256 个 `/24`，理论上足以容纳 256 个节点（受云平台与管理面的其他限制另论），对三节点实验集群而言余量充足。切分粒度与节点规模之间需要权衡：`/24` 适合节点数不多且每节点 Pod 数在数百以内的集群；若每节点需要运行超过 250 个 Pod，应缩小掩码位（例如 `/26` 表示每节点 64 个地址）或改用更大的总网段，但 `--node-cidr-mask-size` 需在初始化时指定且不能随意更改，说明 Pod 网段规划同样属于“一次规划、长期使用”的集群参数。

### 20.3.2 分配结果与平台展示的对应关系

验证分配结果的方法有多种：`kubectl get nodes -o jsonpath` 输出各节点 `spec.podCIDR`；在节点上执行 `ip -4 addr show cni0` 查看网桥地址；在 Pod 内执行 `ip addr show eth0` 查看实际获得的地址。本项目实测中，两个 `web` Pod 的地址为 10.244.1.2 与 10.244.2.2，分别落在两台 worker 的子网内，第三台节点 master 的 10.244.0.0/24 子网则承载 `kube-flannel-ds`、`kube-proxy`、`cloudops-platform` 等运行在 master 上的 Pod（平台以 `nodeSelector` 固定在 master，见第 18 章）。CloudOps 的 Pod 列表读取 `spec.nodeName`、`status.podIP` 并展示，与这些网段信息互相印证；其 `pods()` 方法同时读取 metrics.k8s.io 的容器用量，使平台可以按 Pod 维度展示 CPU 与内存，而网络维度的信息则主要依赖事件与日志。

需要强调的是子网分配的稳定性：Kubernetes 按“首次可用”的方式为节点分配子网，节点被删除后再次加入可能获得不同的子网号。对于依赖 Pod IP 稳定的场景（例如自行维护的白名单或防火墙规则），不应假设某个节点的子网固定，而应通过 Service 与 DNS 访问，或在确实需要固定拓扑时考虑静态子网方案。本项目未使用静态子网，节点子网以实际运行时的 `spec.podCIDR` 为准。

## 20.4 VXLAN 设备、FDB、ARP 与路由表

### 20.4.1 VXLAN 的基本原理

VXLAN（Virtual eXtensible LAN，虚拟可扩展局域网）用“MAC-in-UDP”的方式在现有三层网络上构造二层覆盖网络。每个 VXLAN 网络由 24 位的 VNI（VXLAN Network Identifier）标识，封装节点称为 VTEP（VXLAN Tunnel End Point，VXLAN 隧道端点），它在收到需要跨网段的以太网帧时，把整个原始帧作为 VXLAN 负载填入 UDP 报文中，外层 IP 头以本节点地址为源、对端节点地址为目的，端口为 8472，对端 VTEP 收到后剥去外层头并把原始帧注入对应的虚拟网络。Kubernetes 的 CNI 网络中，每个节点上的 `flannel.1` 就承担 VTEP 角色：它是一个 VXLAN 类型的虚拟网卡，内核在发送时自动完成“外层 IP + UDP + VXLAN 头”的封装，在接收时完成解封装并交付给路由系统，从而让 Pod 之间的以太网帧可以跨节点传输。VXLAN 的优点是二三层语义保持完整、可穿越不支持组播或特殊路由的底层网络；代价是额外的头部开销（约 50 字节）与对外层 UDP 端口的依赖。

### 20.4.2 flannel.1 的关键表项

仅有一个 VXLAN 设备还不足以转发，内核还需要三张表配合：路由表决定“这个目的地址从哪个接口出去”，邻居表（ARP）决定“目的 IP 对应的二层地址是什么”，FDB（转发数据库）决定“这个二层地址对应的远端 VTEP 地址与端口是什么”。在项目节点上，这三张表的形态可以通过命令直接观察。

```bash
# 1) 隧道设备与网桥（在 k8s-worker1 上执行，输出为结构示意）
ip -d link show flannel.1
#    flannel.1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1450 ... vxlan id 1 ... dstport 8472 ...
ip -4 addr show cni0
#    inet 10.244.x.1/24 scope global cni0
bridge fdb show dev flannel.1
#    <对端VTEP的MAC> dst <对端节点IP> self permanent

# 2) 路由与邻居表：远端节点子网 /24 经 flannel.1，网关为子网的 .0
ip route show | grep 10.244
#    10.244.1.0/24 dev cni0 proto kernel scope link src 10.244.1.1
#    10.244.0.0/24 via 10.244.0.0 dev flannel.1 onlink
#    10.244.2.0/24 via 10.244.2.0 dev flannel.1 onlink
ip neigh show dev flannel.1
#    10.244.2.0 lladdr <对端flannel.1的MAC> PERMANENT

# 3) 本机网桥成员与 veth
bridge link show | grep cni0
ip link show type veth | head
```

上述输出体现了 Flannel 为每个远端节点准备的静态映射：路由表把远端 `/24` 指向 `flannel.1`，下一跳写为该子网的第一个地址（`.0`）；邻居表中该“.0”地址的 MAC 被静态设置为对端 `flannel.1` 的 MAC，并标记为 PERMANENT，避免运行时反复做 ARP 广播；FDB 中该 MAC 被静态映射到对端节点的物理 IP，端口为 8472。三者共同构成“目的 Pod IP → 对端节点 IP”的查表链：内核查路由得出口 `flannel.1`，查邻居得目的 MAC，再由 VXLAN 设备查 FDB 得远端 VTEP 地址并封装。flanneld 在节点增加或删除时通过 netlink 增量更新这些表项，并发送免费 ARP（gratuitous ARP）一类通知，使对端尽快学习到本节点的 MAC 与地址对应关系；正因为表项是静态的，节点之间不需要运行任何路由协议，故障时也可以直接通过比较三张表定位“是路由缺失、邻居缺失还是 FDB 缺失”。

| 数据面对象 | 观察命令 | 关键内容 | 缺失时的现象 |
|---|---|---|---|
| 隧道设备 | `ip -d link show flannel.1` | VNI 1、dstport 8472、MTU 1450 | Pod 跨节点流量无法封装 |
| 本机网桥 | `ip -4 addr show cni0`、`bridge link show` | 本节点子网网关地址、veth 成员 | 同节点 Pod 通信异常 |
| 路由表 | `ip route show` | 本子网走 cni0，远端子网走 flannel.1 | 跨节点不通或走错接口 |
| 邻居表 | `ip neigh show dev flannel.1` | 远端 `.0` 地址 → 对端 MAC（PERMANENT） | 封装后目的 MAC 错误或缺失 |
| FDB | `bridge fdb show dev flannel.1` | 对端 MAC → 对端节点 IP:8472 | 外层目的地址未知，VXLAN 无法发送 |
| 子网参数 | `cat /run/flannel/subnet.env` | 本节点子网、MTU、IPMASQ | CNI 插件无法配置容器 |

表 20-3 Flannel 数据面对象与观察方法

## 20.5 同节点与跨节点转发路径

### 20.5.1 同节点 Pod 的通信路径

同一节点上的两个 Pod 进行通信时，转发完全停留在本机的二层范围。以 k8s-worker1 上的 Pod A（10.244.1.2）访问同节点的 Pod B（10.244.1.3）为例：Pod A 的路由表中只有默认路由（下一跳 10.244.1.1，即 cni0 的地址）与本节点子网的直连路由 10.244.1.0/24，因此到 10.244.1.3 的报文匹配直连路由。Pod A 先在 eth0 上广播 ARP 请求询问目的地址的 MAC，该广播帧经 veth 对进入 cni0 网桥，网桥是二层设备，会把广播泛洪到所有成员端口，Pod B 的 veth 收到后由 B 的内核应答，A 由此学得 B 的 MAC。之后 A 发出的以太网帧携带目的 MAC 为 B 的 veth，经 cni0 查自学习转发表直接转发到 B 的 veth 端口并交付给 B 的 eth0。整个过程中宿主机没有做三层路由，报文不经过 `flannel.1`，也不产生 VXLAN 封装，因此同节点通信的故障面集中在 veth、cni0 网桥与容器网络命名空间本身，而与隧道配置无关。需要说明的是，即使不封装，cni0 与 Pod 接口的 MTU 仍被设置为 1450，这是 CNI 统一配置的结果，并不代表同节点流量存在 50 字节开销。

```
          k8s-worker1（同一节点内，二层转发，不经过 flannel.1）
   Pod A 10.244.1.2 ── vethA ──┐
                               ├── cni0（10.244.1.1/24，网桥自学习转发表，MTU 1450）── vethB ── Pod B 10.244.1.3
   （默认路由指向 cni0；到同子网目的地址匹配直连路由，ARP 后直接二层交付）
```

图 20-2 同节点 Pod 通信路径

### 20.5.2 跨节点 Pod 通信的完整流程

跨节点通信是 Flannel 真正发挥作用的地方。以 k8s-worker1 上的 Pod A（10.244.1.2）访问 k8s-worker2 上的 Pod B（10.244.2.2）为例，按报文经过的设备顺序可分为八步：第一步，Pod A 匹配默认路由，将帧发往网关 10.244.1.1，目的 MAC 为 cni0 的 MAC；第二步，帧经 vethA 到达宿主机侧，进入 cni0 网桥；第三步，宿主机开启 IP 转发，内核查路由表，目的地址 10.244.2.2 命中 `10.244.2.0/24 via 10.244.2.0 dev flannel.1 onlink`，于是报文被交给 `flannel.1`，宿主机完成三层转发并把源 MAC 改写为 `flannel.1` 的 MAC、目的 MAC 改写为下一跳 10.244.2.0 对应的 MAC；第四步，邻居表给出 10.244.2.0 的链路层地址为对端 `flannel.1` 的 MAC（PERMANENT 项），无需现场 ARP；第五步，VXLAN 设备以该目的 MAC 查 FDB，得到“对端节点 192.168.100.103、端口 8472”，在内核中完成封装：原始以太网帧整体成为 VXLAN 负载（VNI 1），外层 UDP 源端口由内核按流哈希选取、目的端口 8472，外层 IP 源地址 192.168.100.102、目的地址 192.168.100.103；第六步，封装后的 UDP 报文从 `ens3` 发出，经 k8s-worker1 的虚拟网卡进入 OpenStack provider 扁平网络，租户侧二层交换设备（宿主机上的 OVS 网桥）直接按目的 MAC 把帧转发到 k8s-worker2 的网卡，全程不做地址转换；第七步，k8s-worker2 内核按外层 IP 与 UDP 端口 8472 收到报文，依据 VNI 1 交给本机 `flannel.1` 解封装，还原出内层帧，其目的 MAC 正是本机 `flannel.1` 的 MAC，因此被本地接收；第八步，k8s-worker2 再查路由表，10.244.2.2 命中 `10.244.2.0/24 dev cni0`，内核在 cni0 上解析 Pod B 的 MAC（必要时 ARP），把帧从 cni0 转发到 vethB，最终由 Pod B 的 eth0 收到。

```
   k8s-worker1 (192.168.100.102)                          k8s-worker2 (192.168.100.103)
 ┌──────────────────────────────────────┐               ┌──────────────────────────────────────┐
 │ Pod A  eth0 10.244.1.2/24            │               │             eth0 10.244.2.2/24  Pod B│
 │    │ veth                            │               │                          veth │      │
 │  cni0 10.244.1.1/24 (MTU 1450)       │               │       cni0 10.244.2.1/24 (MTU 1450)  │
 │    │ 路由: 10.244.2.0/24 via 10.244.2.0 dev flannel.1                     │                │
 │  flannel.1  VTEP  VNI 1  UDP 8472    │               │    flannel.1  VTEP  VNI 1  UDP 8472  │
 │    │ FDB: 对端VTEP MAC -> 192.168.100.103:8472    FDB: 对端VTEP MAC -> 192.168.100.102:8472 │
 │  ens3 192.168.100.102/24 (MTU 1500)  │               │       ens3 192.168.100.103/24 (MTU 1500)│
 └───────────────┬──────────────────────┘               └──────────────────┬───────────────────┘
                 │      OpenStack provider 扁平网络 192.168.100.0/24（OVS 二层直通，无 NAT）
                 └──── 外层: 192.168.100.102:随机端口 -> 192.168.100.103:8472 (VXLAN VNI 1) ────┘
                       内层: 10.244.1.2 -> 10.244.2.2  原始以太网帧（MTU 1450，封装后 1500）
```

图 20-1 Flannel VXLAN 跨节点转发与封装过程

这一流程揭示了几条重要结论。其一，Pod 之间互访时源地址与目的地址始终是 Pod 地址，没有 SNAT 或 DNAT，接收方看到的是真实源地址；回程报文由对端按对称的路由返回，因此可以对去程与回程分别抓包验证。其二，宿主机承担了三层路由职责，`net.ipv4.ip_forward` 必须开启，同时经网桥进入的流量在启用 br_netfilter 后会经过 iptables 的 FORWARD 链，这也是第 17 章把内核转发参数与 br_netfilter 列为节点前置条件的原因。其三，同节点与跨节点的分界点在宿主机的路由表上：目的地址落在本节点子网则走 cni0，落在其他节点子网则走 `flannel.1`，因此“跨节点不通”时首先应确认路由表中是否存在对应远端节点子网的路由，其次检查邻居表与 FDB 是否完整。

### 20.5.3 与 NodePort 访问路径的叠加

第 19 章的外部访问链在本章的数据面上还需要再补一段。外部客户端访问宿主机 `192.168.43.5:30080` 时，宿主机先通过 fip-nat 规则把目的地址转换为某台节点的 `192.168.100.10x:30080`；该节点上 kube-proxy 写入的 `KUBE-NODEPORTS` 规则再从 Service 的 EndpointSlice 中选中一个后端 Pod，把目的地址 DNAT 为 Pod IP 的 80 端口。此时出现分支：若选中的 Pod 恰好在本节点，报文经 cni0 二层直达；若选中的 Pod 在另一台 worker 上（本项目的两个 web Pod 分布在 k8s-worker1 与 k8s-worker2），报文就进入上一节的跨节点路径，需要经过 `flannel.1` 的 VXLAN 封装。由此得到一个很有用的排障推论：如果 Flannel 跨节点链路异常而本节点链路正常，访问 NodePort 时会表现为“间歇性成功”——当负载均衡选中本节点 Pod 时成功，选中远端 Pod 时失败；若把副本数缩为 1 并调度到本节点则完全正常，这是区分“Service 规则问题”与“Pod 网络跨节点问题”的快捷判据。

## 20.6 跨主机通信抓包分析

### 20.6.1 抓包方案设计

验证跨主机通信最直接的方式是在路径的关键接口上同时抓包并比对封装前后的报文。选择 k8s-worker1 上的一个具有 Shell 与 ping 的 Pod（例如 nginx:alpine 镜像内置 BusyBox 工具）作为源端，k8s-worker2 上运行的另一个 Pod 作为目的端，先用 `kubectl get pods -o wide` 确认两者的 IP。若节点未安装 tcpdump，可在实验环境通过 `apt-get install -y tcpdump` 安装。随后在节点上分别开启以下抓包窗口，再从源 Pod 执行 ping。

```bash
# 终端 1（k8s-worker1）：本机网桥，观察进入宿主机后的原始报文
tcpdump -i cni0 -nn -e -c 4 icmp

# 终端 2（k8s-worker1）：隧道设备，观察路由到 flannel.1 的报文
tcpdump -i flannel.1 -nn -c 4 icmp

# 终端 3（k8s-worker1）：物理网卡，只看 VXLAN 外层（UDP 8472）
tcpdump -i ens3 -nn -c 4 'udp port 8472'

# 终端 4（k8s-worker2）：远端物理网卡，确认 UDP 8472 到达
tcpdump -i ens3 -nn -c 4 'udp port 8472'

# 终端 5（k8s-worker2）：远端网桥，确认解封装后交付给 Pod
tcpdump -i cni0 -nn -e -c 4 icmp

# 触发流量（在源端执行；Windows 下的 kubectl 同样适用）
kubectl exec -it <源端 Pod 名称> -- ping -c 2 10.244.2.2
```

在 k8s-worker1 的物理网卡上，预期看到的输出形态如下：外层是节点地址之间的 UDP 报文，tcpdump 会识别出 VXLAN 头并打印 VNI 为 1，紧接着显示内层 IP 头与 ICMP 内容；回程报文则是方向相反、VNI 相同的封装报文。外层源端口通常是随机的高位端口（内核按内层流量哈希分配，以支持多流负载分担），目的端口固定为 8472；封装后的报文长度比内层报文多出约 50 字节。

```text
# k8s-worker1: tcpdump -i ens3 -nn -c 4 'udp port 8472' 的预期形态
IP 192.168.100.102.51234 > 192.168.100.103.8472: VXLAN, flags [I] (0x08), vni 1
    IP 10.244.1.2 > 10.244.2.2: ICMP echo request, id 3, seq 1, length 64
IP 192.168.100.103.52345 > 192.168.100.102.8472: VXLAN, flags [I] (0x08), vni 1
    IP 10.244.2.2 > 10.244.1.2: ICMP echo reply, id 3, seq 1, length 64
```

需要注意 tcpdump 在不同接口上的观察含义：在 `ens3` 上看到的是封装后的外层报文，能直接证明“隧道是否发出、外层地址是否正确、对端是否收到”；在 `cni0` 上看到的是封装前的内层报文，能证明“宿主机路由是否把报文送进了隧道或交付给了本机 Pod”；在 `flannel.1` 上，内核通常以解封装后的视角呈现内层报文，便于判断路由是否选中了隧道接口，而外层封装细节应以物理网卡上的抓包为准。将五个观察点按“封装前—隧道中—解封装后”的顺序对照，就能把故障定位到某一个环节，而不是停留在“网络不通”的笼统判断上。

### 20.6.2 大包与 MTU 的抓包验证

MTU 问题是隧道网络最容易被忽视的故障源。验证方法是在 k8s-worker1 上使用支持禁止分片（DF）标志的 iputils 版 ping，直接向远端 Pod 地址发送不同大小的报文：内层 IP 报文长度为数据长度加 28 字节（20 字节 IP 头与 8 字节 ICMP 头），隧道接口 MTU 为 1450，因此数据长度 1422 时恰好为 1450 字节，可以正常往返；数据长度 1423 时超过隧道 MTU，内核在 DF 标志下直接拒绝并提示报文过大，或表现为对端抓包完全看不到该报文。

```bash
# 在 k8s-worker1 节点上执行：1422+28=1450，正好达到隧道 MTU，应成功
ping -M do -s 1422 10.244.2.2
# 1423+28=1451，超过 flannel.1 的 MTU=1450，预期报 message too long / mtu=1450
ping -M do -s 1423 10.244.2.2
# 对照：同节点 Pod 不经过隧道，但接口 MTU 同样为 1450，因此边界值相同
ping -M do -s 1422 10.244.1.2
```

对 TCP 业务而言，连接建立时双方交换 MSS（最大报文段长度），通常按“MTU 减 40 字节”协商为 1410，因此 TCP 大数据传输不会依赖分片，正常场景下不应出现“小包通、大包卡”的现象；若应用使用 UDP 且上层未做分片或长度协商，超过隧道可用长度的报文就会被丢弃或触发分片策略问题。抓包时可在两端同时观察：如果在 `cni0` 上能看到完整的大报文而 `ens3` 上没有对应的 VXLAN 封装，说明内核因 MTU 与 DF 标志拒绝发送；如果 `ens3` 上出现的是被分片的两段 VXLAN 报文而远端没有正确重组，则应检查两端 MTU 设置与中间网络是否存在分片限制。

### 20.6.3 抓包结果的判读规则

将抓包结果与三张表项结合，可以形成一套稳定的判读规则：若源端 `cni0` 已收到内层报文而 `ens3` 没有 UDP 8472 报文，问题在源端隧道路由或 MTU；若源端 `ens3` 已发出 UDP 8472 而目的端 `ens3` 未收到，问题在底层网络（provider 网络连通性、网卡状态、防火墙）；若两端 `ens3` 都有报文而目的端 `cni0` 没有内层报文，问题在目的端解封装与路由（VNI 不一致多为配置被单边修改，邻居表或路由缺失会导致丢包）；若目的端 `cni0` 已出现报文而 Pod 无响应，问题在 Pod 侧（容器进程未监听、Pod 内防火墙、网络命名空间配置异常）。这套规则把抓包现象直接映射到可检查的表项与命令，避免盲目重启组件。

## 20.7 Flannel 配置管理与故障排查

### 20.7.1 自检命令清单

Flannel 的故障大体可分为三类：控制面未能把 Pod 网段下发到节点、节点上的 flanneld 未能成功运行、运行后数据面表项不完整。开始处置前，先按“先控制面、后节点、再数据面”的顺序执行自检命令，保留完整输出再动手修改。

```bash
# 控制面视角：节点是否就绪、是否已分配 podCIDR、flannel Pod 是否运行
kubectl get nodes -o wide
kubectl get node k8s-worker1 -o jsonpath='{.spec.podCIDR}{"\n"}'
kubectl get pods -n kube-flannel -o wide
kubectl -n kube-flannel logs ds/kube-flannel-ds --tail=50
# 正常日志中应能看到类似 "Subnet added: 10.244.1.0/24 via 192.168.100.102" 的远端子网记录

# 节点视角：CNI 配置、子网参数与数据面设备
ls -l /etc/cni/net.d/ && cat /etc/cni/net.d/10-flannel.conflist
cat /run/flannel/subnet.env
ip -d link show flannel.1
ip -4 addr show cni0
ip route show | grep 10.244
ip neigh show dev flannel.1
bridge fdb show dev flannel.1

# 转发与过滤：IP 转发开关、rp_filter、FORWARD 链与伪装规则
sysctl net.ipv4.ip_forward net.ipv4.conf.all.rp_filter
iptables -S FORWARD | head
iptables -t nat -S | grep -i -E 'flannel|masq'
journalctl -u kubelet --no-pager | grep -i -E 'cni|network' | tail
```

对输出的判断要点如下：`spec.podCIDR` 必须与 `subnet.env` 中的 `FLANNEL_SUBNET`、`cni0` 上的地址处于同一 `/24`，三者不一致是“Pod 拿到异常网段”或“Pod 无 IP”的典型原因；`flannel.1` 必须为 UP 状态且 MTU 与 `subnet.env` 的 `FLANNEL_MTU` 一致；路由表中应出现除本节点子网以外的每一条远端 `/24` 路由，数量与 `kubectl get nodes` 的节点数减一相等；邻居表与 FDB 中的条目应覆盖所有远端节点。若缺少某条远端记录，通常说明本机 flanneld 未能感知到该节点（日志中缺少对应的 Subnet added 记录），应回到控制面检查 flannel Pod 与 API 连通性。

### 20.7.2 常见故障与处置对照

| 现象 | 检查点 | 典型原因 | 处置 |
|---|---|---|---|
| 节点 NotReady，提示 NetworkPluginNotReady | `/etc/cni/net.d`、`kubelet` 日志、flannel 初始化容器 | CNI 配置未写入、插件二进制缺失、镜像拉取失败 | 修复镜像源或重新应用清单，确认初始化容器完成，重启 kubelet |
| kube-flannel Pod 反复重启 | flannel Pod 日志、节点 `spec.podCIDR` | 节点未分配 podCIDR、与 API 通信失败、RBAC 缺失 | 检查控制面 `--cluster-cidr` 与 `--allocate-node-cidrs`，确认命名空间内 RBAC 对象完整 |
| Pod 停在 ContainerCreating，事件报创建沙箱网络失败 | `/run/flannel/subnet.env`、flannel Pod 状态 | flanneld 尚未就绪导致 subnet.env 缺失 | 先让 flannel Pod 正常运行，再删除异常 Pod 触发重建 |
| cni0 地址与节点 podCIDR 不一致 | `ip -4 addr show cni0` 与 `podCIDR` 对比 | 节点曾以旧子网运行，残留网桥未清理 | 维护窗口内停止节点上 Flannel 与 Pod，删除 cni0 后由 flanneld 重建 |
| 同节点 Pod 互通，跨节点全不通 | 路由、邻居表、FDB、UDP 8472 抓包 | 远端路由缺失、FDB 为空、防火墙拦截 8472、FORWARD 丢弃 | 按 20.6.3 规则逐段定位；确认防火墙关闭且 `ip_forward=1` |
| 跨节点小包正常，大包超时或卡顿 | `ip link show` 各接口 MTU、DF ping | 隧道 MTU 被误改、底层 MTU 小于 1500 | 统一底层为 1500，或调整 Flannel MTU 并滚动重启 DaemonSet |
| Pod 不能访问集群外地址 | NAT 表伪装规则、节点到外网的连通性 | 源地址伪装缺失或被上层策略拦截 | 确认 flanneld 的 `--ip-masq` 参数与相关规则存在，检查节点出网 |
| NodePort 间歇性可用 | 后端 Pod 分布、跨节点链路 | 选中本节点 Pod 时成功，选中远端 Pod 时 VXLAN 异常 | 按跨节点故障排查，修复隧道后恢复稳定 |

表 20-4 Flannel 常见故障现象、原因与处置

### 20.7.3 典型排障演练：跨节点不通

假设现象为同节点 Pod 互通、跨节点不通，建议按以下五步推进，每一步都以命令输出为证。第一步，在控制面确认三台节点全部 Ready、`kube-flannel-ds` 三个 Pod 均处于 Running 且所在节点各一，排除“某个节点根本没有 flanneld”的情况。第二步，在源节点与目的节点分别执行 `ip route show | grep 10.244`，确认远端子网路由指向 `flannel.1`；若缺失则查看本机 flanneld 日志中是否有对应节点的 Subnet added 记录，若没有则检查 flannel 与 API 连接。第三步，在两端执行 `bridge fdb show dev flannel.1` 与 `ip neigh show dev flannel.1`，若 FDB 中没有对端节点 IP，说明隧道表项未建立，可重启该节点上的 flannel Pod（删除 Pod 由 DaemonSet 重建）后复查。第四步，在两端执行 `tcpdump -i ens3 -nn 'udp port 8472'` 并触发 ping，若源端有发出而目的端没有收到，检查 provider 网络连通性、节点防火墙（本项目部署脚本会关闭 ufw）与宿主侧转发策略；若目的端已收到却无回应，检查目的端解封装与路由。第五步，若前四步均正常而业务仍不通，回到应用侧检查 Pod 内进程监听地址（应为 0.0.0.0 而非 127.0.0.1）与端口是否一致。整个演练的重点在于“先证明报文到了哪一段”，再决定重启或修改配置，避免在没有任何证据时反复重建集群。

### 20.7.4 配置变更与日常运维注意

Flannel 的配置以 ConfigMap 为唯一入口，变更 `net-conf.json`（例如调整 MTU 或 VNI）后需要滚动重启 `kube-flannel-ds`，由重建的 flanneld 读取新配置并更新设备与表项，且必须保证全部节点一致；单边修改 VNI 或后端类型会导致隧道对端无法识别封装报文。节点子网由控制面分配，不应手工修改节点 `spec.podCIDR` 或在节点上强制重设 `cni0` 地址；集群扩容时新节点通过 `kubeadm join` 加入后会自动获得子网，其他节点的 flanneld 会自行发现并追加路由与 FDB 条目，无需人工干预。CloudOps 云管平台可以按 Pod 维度展示 `podIP`、所在节点以及事件与日志，便于快速确认某个 Pod 落在哪个子网、哪台节点，但平台未提供 CNI 配置的在线修改接口，涉及 Flannel 的变更仍应通过清单与集群命令完成。

此外，新增节点后的网络验收也应当形成固定动作：先用 `kubectl get node <新节点> -o jsonpath='{.spec.podCIDR}'` 确认控制面已分配子网，再在新节点上确认 `10-flannel.conflist`、`subnet.env`、`flannel.1` 与 `cni0` 均已生成，同时回到既有节点检查是否多出一条指向新节点子网的路由与对应的 FDB 条目；最后在新节点与既有节点上各选一个 Pod 互相访问，并附带一次大包测试，确认 MTU 链路完整。把这套验收步骤写入部署记录，可以避免扩容后出现“新节点 Pod 只能互访、无法访问旧节点 Pod”之类的隐蔽问题。

## 20.8 与 OpenStack 网络的叠加关系及扩展建议

### 20.8.1 两层网络的叠加结构

本项目集群运行在 OpenStack 的三个虚拟机上，节点地址 `192.168.100.101` 至 `.103` 来自 provider 扁平网络 `192.168.100.0/24`，该网络通过宿主机的 OVS 网桥与物理网络直通，虚拟机之间在同一二层广播域内，网关与地址由部署时静态规划（DHCP 关闭）。因此 Flannel 的 VXLAN 外层报文在这张网络上只是普通的 UDP 单播二层帧，由 OVS 直接按目的 MAC 转发到目标虚拟机，不会再经过任何隧道封装，也不做 NAT，底层 MTU 1500 得以完整保留。宿主机的 fip-nat 规则只服务于集群外部访问（SSH 端口映射、API Server 端口映射以及 NodePort 映射），与 Pod 之间的 VXLAN 通信无关。这一形态的优点是避免了“VXLAN 套 VXLAN”的双层封装开销，链路简单、便于抓包；同时它也提示了部署约束：所有节点必须处于同一可直通的二层网络，且节点间 UDP 8472 未被过滤，否则隧道无法建立。

### 20.8.2 端到端 MTU 链路

将前述开销逐层展开，本项目端到端的 MTU 关系可以整理为一条清晰的链条，它是理解“大包不通”类问题的依据。

| 层次 | 网络或接口 | MTU | 开销与说明 |
|---|---|---|---|
| 物理与宿主机 | provider 扁平网络（虚拟机网卡 ens3） | 1500 | OpenStack 扁平网络直通，无额外封装 |
| 隧道 | `flannel.1`（VXLAN，VNI 1，UDP 8472） | 1450 | 外层 IP 20 字节、UDP 8 字节、VXLAN 8 字节与内层以太网头重排，合计约 50 字节 |
| 节点内二层 | `cni0` 与各 Pod 的 veth 对 | 1450 | 由 CNI 插件按 `FLANNEL_MTU` 统一设置 |
| Pod 接口 | Pod 内 `eth0` | 1450 | 默认路由指向节点子网网关 `.1` 地址 |
| 传输层 | TCP MSS（IPv4） | 1410 | MTU 减 40 字节 IP 与 TCP 头，由内核在握手时通告 |

表 20-5 Flannel 环境端到端 MTU 链路

若把同一集群部署到 OpenStack 的租户 VXLAN 网络（节点网卡 MTU 通常为 1450），flanneld 会读取默认路由出口网卡的 MTU 并据此把隧道 MTU 降到 1400，Pod 接口与 `cni0` 随之调整为 1400，MTU 链条整体下移，仍然无需分片；真正需要警惕的是底层网卡、flannel 配置与容器网络参数三者被人为改成不一致的值，这种不一致在纯同节点流量下不会暴露，却会在跨节点大包传输时集中出现。

### 20.8.3 能力边界与扩展建议

明确 Flannel 的能力边界有助于合理规划后续演进。第一，Flannel 的 VXLAN 后端只解决 Pod 互通，不实现 NetworkPolicy 的访问控制执行，第 19 章给出的 NetworkPolicy 对象在本项目中可以被 API 接收与展示，但不会有组件实际执行其规则；若确实需要 Pod 间隔离，应引入支持策略执行的 CNI（例如 Calico 或 Cilium）替换 Flannel，替换涉及整集群 CNI 切换，必须在实验环境重新规划网段并重建集群。第二，当前 Flannel 未启用 DirectRouting 或 WireGuard 等加密选项，VXLAN 外层报文在 provider 网络上明文传输，适用于受控的教学实验网络；若跨越不受信任的网络，应评估加密方案。第三，监控面目前只通过 node_exporter 采集节点级网卡指标，`flannel.1` 与 `cni0` 的包量、丢包与错包会体现在节点网络指标中，但项目未部署 Flannel 专属告警；排障时可用 `ip -s link show flannel.1` 查看错包与丢包计数，判断是否存在持续异常。第四，若未来节点跨子网部署，必须在路由与安全策略中显式放通 UDP 8472，并重新评估 MTU 与路径分片，这已超出当前实验拓扑的范围。

### 20.8.4 综合案例：一次跨层排障

最后以一个端到端案例把本章与第 19 章的内容串联起来。某天实验人员反馈“访问 `http://192.168.43.5:30080` 时好时坏，多次刷新才偶尔出页面”，但直接在节点上执行 `curl http://192.168.100.102:30080` 与 `curl http://192.168.100.103:30080` 却都能得到响应。按层次拆解：首先确认两个 web Pod 均为 Running，且 EndpointSlice 中两个地址都已就绪，Service 端口映射 80 到容器的 80 端口正确，排除工作负载与 Service 定义问题；其次在宿主机与两台 worker 上检查 kube-proxy 的 `KUBE-NODEPORTS` 与 `KUBE-SVC` 规则，确认 NodePort 到 Pod 地址的 DNAT 规则在两个节点都存在且计数递增，排除 kube-proxy 规则缺失；接着注意到“节点上直接访问分别成功”只能证明“本节点 NodePort 到本节点 Pod”的通路正常，而外部访问经宿主机转发到某一个节点后，该节点 kube-proxy 选中的后端有约一半概率位于另一台 worker，于是问题收敛到跨节点隧道；最后在 k8s-worker1 上向 k8s-worker2 上的 Pod 地址执行 `ping -M do -s 1422` 失败，查看 `ip route show | grep 10.244` 发现缺少 `10.244.2.0/24 via 10.244.2.0 dev flannel.1` 这一条，`bridge fdb show dev flannel.1` 也只有本机条目，日志中没有对端节点的 Subnet added 记录，说明该节点 flanneld 与 API 的同步曾经中断；重启 k8s-worker2 上的 flannel Pod 使其重新发布子网信息，并删除 k8s-worker1 上卡住的 flannel Pod 触发重建，待日志重新出现 Subnet added、路由与 FDB 条目补齐后，外部访问恢复正常。这个案例说明：NodePort 问题的根因可能完全不在 Service 层，而要把“外部到节点”与“节点到 Pod”“Pod 到 Pod”三段分开验证；同时也说明平台虽能在监控与告警中把这一类间歇失败呈现出来，但定位仍然依赖对 Flannel 表项与抓包证据的逐层核对。

## 本章小结

本章从 CNI 规范出发，梳理了 Flannel v0.25.5 在项目集群中的完整工作方式。CNI 定义了运行时如何按配置调用插件并以 ADD、DEL 等操作管理容器网络，Flannel 以 `flannel` 插件配合 `bridge`、`host-local`、`portmap` 组成插件链，由 flanneld 负责子网管理与隧道维护，并把本节点子网参数写入 `/run/flannel/subnet.env`。集群以 `10.244.0.0/16` 为 Pod 网段，由控制面按 `/24` 分配给三台节点，网段来源是节点的 `spec.podCIDR`，flanneld 通过 kube-subnet-mgr 读取该信息并在各节点建立 `cni0` 网桥、`flannel.1` 隧道设备以及路由、邻居表与 FDB 表项。数据面上，同节点通信只经 `cni0` 二层转发；跨节点通信由宿主机路由到 `flannel.1`，按 FDB 以 VXLAN（VNI 1，UDP 8472）封装后经 provider 扁平网络送达对端，解封装后由对端 `cni0` 交付 Pod，整个过程 Pod 地址保持不变，封装开销约 50 字节，隧道 MTU 为 1450。借助多观察点 tcpdump 抓包、DF ping 探测与三张表项核对，可以把故障精确定位到控制面、源端路由、隧道、底层网络或目的端之一；本章同时明确了 Flannel 不执行 NetworkPolicy、未启用加密、不支持跨子网无配置直通等边界。

## 思考与实践

1. 在 k8s-worker1 上执行 `cat /run/flannel/subnet.env`、`ip -4 addr show cni0` 与 `kubectl get node k8s-worker1 -o jsonpath='{.spec.podCIDR}'`，说明三者之间的关系；如果发现 `cni0` 地址与节点 `podCIDR` 不在同一网段，可能发生了什么，你会如何在实验环境中安全修复？
2. 依据图 20-1 口述一次从 10.244.1.2 到 10.244.2.2 的完整转发过程，并指出其中发生 MAC 地址改写与 IP 地址改写的位置各是哪里；为什么 Pod 之间互访不会出现源地址被转换为节点地址的情况？
3. 设计一个抓包方案，用于区分“跨节点不通”是由源端 FDB 缺失、底层 UDP 8472 被拦截，还是目的端路由缺失引起的；列出每条命令与对应的判读依据。
4. 在实验集群中把 Flannel 的 MTU 调整为 1400 并滚动重启 DaemonSet，然后用 `ping -M do` 验证新的边界值（提示：1412 与 1413），最后恢复原值并说明为何必须保证所有节点配置一致。
5. 尝试删除 k8s-worker2 上的一个 Flannel Pod 并观察新 Pod 重建后节点上的路由、邻居表与 FDB 是否发生变化；结合 kube-subnet-mgr 的工作方式解释你观察到的现象。
6. 若团队要求对命名空间之间的 Pod 流量实施隔离，同时继续使用当前集群，请比较“保留 Flannel 并加装策略执行组件”与“整体替换为 Calico 或 Cilium”两种路线的风险与前置条件，并给出你的建议。