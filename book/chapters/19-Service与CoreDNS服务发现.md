# 第 19 章 Service 与 CoreDNS 服务发现

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

前一章说明了 Pod 与控制器如何保证“有一定数量的副本在运行”，但没有回答一个同样关键的问题：当副本在不同节点上被重建、Pod IP 不断变化时，客户端如何找到它？Kubernetes 的回答分为两层：四层的 Service 抽象为一个逻辑服务提供稳定的虚拟地址与负载均衡，七层的 Ingress 为 HTTP 流量提供基于域名与路径的路由；二者共同依赖集群 DNS（本项目为 CoreDNS）把服务名解析到虚拟地址。本项目集群中，`web` 应用的 NodePort 30080 是读者最先接触的入口，Dashboard 的 30443 与 CloudOps 的 30888 也以同样方式暴露；CoreDNS 持有固定地址 `10.96.0.10`，整个 Service 网段占用 `10.96.0.0/12`，这些数字与第 17 章的 `--service-cluster-ip-range` 默认值、第 20 章的 Pod 网段一起构成集群的网络坐标。理解 Service 的四种类型、Endpoints/EndpointSlice 的生成逻辑、kube-proxy 在 iptables 与 IPVS 两种模式下的数据面行为、CoreDNS 的解析链路，以及 Ingress 与 NetworkPolicy 的适用边界，是排查“服务访问不通”“域名解析失败”“端口暴露异常”这类高频问题的前提。

本章学习目标包括：（1）说明 Service 存在的必要性及 ClusterIP、NodePort、LoadBalancer、ExternalName 与 Headless 五种形态的差异；（2）理解 Endpoints 与 EndpointSlice 的生成条件与字段结构；（3）描述 kube-proxy 的 iptables 与 IPVS 模式在数据面上的实现差异与性能取舍；（4）能够画出从外部经 NodePort 到 Pod 的完整转发路径，并与主机端口映射区分；（5）解释 CoreDNS Corefile 的插件链与 Pod 内域名解析的完整过程；（6）理解 Ingress 与 NetworkPolicy 的作用边界，并掌握 Service 与 DNS 的排障方法。

**关键词**：Service；ClusterIP；NodePort；LoadBalancer；ExternalName；Endpoints；EndpointSlice；kube-proxy；iptables；IPVS；CoreDNS；Ingress；NetworkPolicy

## 19.1 为什么需要 Service

Pod 的生命周期是短暂的：滚动更新会替换 Pod，节点故障会驱逐 Pod，扩缩容会增删 Pod。每一次重建，Pod 都会获得新的 IP 地址（在本项目中由 Flannel 从节点子网分配，见第 20 章），而 Pod 名称在 Deployment 管理的场景下同样带有随机后缀。如果客户端直接以 Pod IP 作为访问目标，就必须自行维护一份会持续变化的地址清单，并在访问层实现健康检查与负载均衡，这显然不是应用应该承担的复杂度。Service 正是为解决这一问题而设计的稳定抽象：它通过标签选择器圈定一组后端 Pod，为其分配一个在整个集群生命周期内保持不变的虚拟地址（ClusterIP）或一组约定的接入方式（NodePort 等），并把发往虚拟地址的连接按规则分发到就绪的后端。

Service 的核心约定可以概括为“三稳定”：地址稳定（ClusterIP 不随后端变化）、名称稳定（服务名作为 DNS 记录的主机名）、端口稳定（Service 端口对客户端保持不变，映射到后端的 `targetPort` 可随应用调整）。与之配套的是“两动态”：后端集合动态（由 EndpointSlice 控制器随 Pod 就绪状态更新）、转发规则动态（kube-proxy 监听 Service 与 EndpointSlice 变化并重写节点上的规则）。因此 Service 并不是一个真实的进程或虚拟设备，在 iptables 模式下也没有任何监听 ClusterIP 的套接字；它完全由分布在各节点上的 packet filter 规则实现。理解这一事实可以避免许多误判，例如“Service 的 ClusterIP 为什么 ping 不通”其实属于正常现象（ICMP 不经过 TCP/UDP 规则匹配），或者“Service 挂了重启 kube-proxy 是否有效”要取决于规则是否未生成而不是进程是否存活。

本项目在 `default` 命名空间中部署了 `web` 服务（NodePort 30080，后端为两个 nginx Pod，实测 Pod IP 分别为 10.244.1.2 与 10.244.2.2，分别位于两台 worker），在 `cloudops` 命名空间中部署了 `cloudops-platform` 服务（NodePort 30888，`port: 80`，`targetPort: 8080`），`kubernetes-dashboard` 命名空间的服务被补丁修改为 NodePort 30443（`port: 443`，`targetPort: 8443`），`kube-system` 中的 `kube-dns` 服务以 ClusterIP 方式提供 `10.96.0.10`。这些对象覆盖了 NodePort 与 ClusterIP 两种主要形态，也是本章分析的数据来源。

从数据模型上看，Service 与后端集合构成一对“声明—观测”关系：Service 是用户声明的稳定入口，EndpointSlice 是控制器根据 Pod 实际状态观测生成的后端清单。这一分工使得“是否接流量”与“在哪里运行”解耦：扩缩容只改变后端集合，入口地址不变；就绪探针失败只把 Pod 从后端集合摘除，Service 对象不变。CloudOps 的 `k8s_client.services()` 返回的正是 Service 声明侧的信息（类型、ClusterIP、端口、节点端口、选择器），而它的 `service_health()` 通过 ClusterIP 探测则间接验证了“入口—后端集合—Pod 监听”整条链路；如果平台页面显示服务存在、类型与端口正确，但健康探测失败，通常意味着后端集合为空或应用未监听，而不是 Service 定义有误。这种把“声明”与“观测”分开观察的方式，是后续排障表格中判断故障层次的基本方法。

## 19.2 Service 类型与端口模型

### 19.2.1 五种形态

Service 的 `spec.type` 决定其暴露方式。ClusterIP 是默认类型，分配一个来自 Service CIDR 的虚拟 IP，仅集群内部可达；集群内的 Pod 通过该地址访问服务，节点上的进程也可以经由 OUTPUT 链的规则访问。NodePort 在 ClusterIP 的基础上，再在每个节点的固定端口范围（默认 30000 至 32767）内分配一个端口，任何到达节点该端口的流量都会被 kube-proxy 规则 DNAT 到后端，无论后端 Pod 是否在本节点。LoadBalancer 在 NodePort 之上再向云平台的负载均衡器申请外部地址，需要 cloud-controller-manager 或相应的实现（例如 MetalLB 一类的软件负载均衡扩展）配合；本项目未部署 cloud-controller-manager，因此未使用这一类型，平台代码中读取的 `status.loadBalancer.ingress` 在本集群内恒为空。ExternalName 是一种“DNS 别名”，不分配 ClusterIP，也不经过 kube-proxy，只在集群 DNS 中把服务名 CNAME 到指定的外部域名，适用于将集群内访问重定向到外部托管服务的场景。Headless（无头服务）在 `spec.clusterIP: None` 时出现，它不分配虚拟地址，集群 DNS 直接返回后端 Pod 的地址列表，常用于 StatefulSet 的稳定网络标识或需要客户端自行发现后端的场景。

| 类型 | 是否分配 ClusterIP | 访问来源 | 是否需要外部组件 | 本项目中的实例 |
|---|---|---|---|---|
| ClusterIP | 是 | 仅集群内部 | 否 | `kube-system/kube-dns`（10.96.0.10） |
| NodePort | 是（同时分配节点端口） | 集群内外均可经节点端口访问 | 否 | `default/web`（30080）、`cloudops/cloudops-platform`（30888）、`kubernetes-dashboard`（30443） |
| LoadBalancer | 是（同时分配节点端口） | 外部（由负载均衡器转发） | 是（cloud-controller-manager 或等价实现） | 未使用（无云控制器） |
| ExternalName | 否 | 集群内通过 DNS 别名访问外部域名 | 否 | 未使用 |
| Headless（clusterIP: None） | 否 | 集群内通过 DNS 获得后端地址列表 | 否 | 未部署（平台支持创建） |

表 19-1 Service 类型对比与本项目使用情况

### 19.2.2 端口模型与对象结构

Service 的端口由 `spec.ports` 列表定义，每个条目包含 `name`、`protocol`（TCP/UDP/SCTP，默认 TCP）、`port`、`targetPort` 与可选的 `nodePort`。`port` 是 Service 虚拟地址上的端口，`targetPort` 是后端 Pod 容器实际监听的端口，二者不必相同：CloudOps 平台的 Service 以 80 端口对外、后端容器监听 8080，正是这种解耦的体现；Dashboard 以 443 对应后端的 8443。`targetPort` 可以是数字，也可以是容器端口中定义的名称（如 `http`），使用命名端口的好处是容器监听端口变化时只需修改镜像与端口名，Service 不必改动。当 Service 定义多个端口时必须为每个端口命名，否则 API 校验会拒绝。`nodePort` 若不指定则由 apiserver 从范围内随机分配，指定时必须在该范围内且未被占用。

选择器 `spec.selector` 只支持等值形式，例如 `app: web`；Service 的 `spec.type` 可在 ClusterIP、NodePort、LoadBalancer 之间转换而不改变 ClusterIP，但 ExternalName 与其他类型之间不能直接互转。此外还有若干影响行为的字段：`sessionAffinity` 可设为 `ClientIP` 以保持同一客户端的会话黏性；`externalTrafficPolicy` 取 `Cluster` 时节点接收的流量会再经一次源地址伪装转发到任意后端（源 IP 丢失），取 `Local` 时只转发到本节点上的后端（保留源地址，但本节点无后端时会丢包）；`internalTrafficPolicy` 控制集群内流量是否优先本节点后端；`publishNotReadyAddresses` 用于让未就绪的 Pod 也被发布到 DNS，常见于 Headless 服务配合有状态集群的引导阶段。这些字段在实验环境中多数保持默认值，但在生产调优时都会涉及。

以集群 DNS 服务 `kube-dns` 为例，它可以展示一个多端口 Service 的完整定义：端口 53 以 UDP 与 TCP 各声明一条（同名的 `dns` 端口分别对应不同协议，这是 DNS 在大响应时回退到 TCP 的标准要求），另外还有 9153 端口的 TCP 用于暴露指标；其选择器指向带 `k8s-app: kube-dns` 标签的 CoreDNS Pod。由于端口不止一个，每条端口都必须命名。这一服务属于 ClusterIP 类型，不分配节点端口，因此集群外无法直接访问它，验证 DNS 必须从集群内的 Pod 发起。与之对照，`web` 服务只有一个端口，命名可以省略，其 `nodePort: 30080` 由清单显式指定而非随机分配，这让主机侧的端口映射成为确定性的：脚本只需固定映射 30080，不必每次去查询分配结果。工程上建议对需要外部映射的 NodePort 服务一律显式指定端口，并在命名空间的资源配额中为 NodePort 数量设限，避免多个服务随机占用端口后彼此难以追踪。

CloudOps 的 `k8s_client.apply_service` 封装了 Service 的创建与更新：它以传入的名称与标签构造 `spec.selector`，以 `port` 与 `target_port`（缺省同 port）构造端口条目，端口名固定为 `http`、协议为 TCP；当类型为 NodePort 且传入 `node_port` 时写入 `nodePort`。若对象已存在，则采用 strategic merge patch 更新 `type`、`selector` 与端口定义，从而在不删除重建的前提下完成端口与类型的调整。读取侧 `k8s_client.services` 会返回类型、ClusterIP、端口列表、节点端口、选择器与创建时间，并尝试从 `status.loadBalancer.ingress` 取外部地址。平台的 `service_health` 方法则直接对 `ClusterIP:port` 发起 HTTP 请求以判断服务是否可用，这说明在平台进程可访问集群网络的前提下可以通过 ClusterIP 进行探测；对于 Headless 或 ExternalName 服务该方法会返回“Service 无 ClusterIP”的提示，属于已知的实现边界。

```yaml
# 三种常用 Service 的对象形态（示意，namespace 与端口为占位或示例值）
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: default
spec:
  type: NodePort
  selector:
    app: web
  ports:
  - port: 80
    targetPort: 80
    nodePort: 30080
---
apiVersion: v1
kind: Service
metadata:
  name: db-external
  namespace: default
spec:
  type: ExternalName
  externalName: db.internal.example.com
---
apiVersion: v1
kind: Service
metadata:
  name: db-headless
  namespace: default
spec:
  clusterIP: None
  selector:
    app: db
  ports:
  - name: mysql
    port: 3306
    targetPort: 3306
```

## 19.3 Endpoints 与 EndpointSlice

### 19.3.1 从选择器到后端集合

Service 只描述“如何访问”，真正记录“访问谁”的是后端集合对象。在较早的版本中这一对象是 Endpoints，与 Service 同名同命名空间，其 `subsets` 列表包含一组地址与端口；自 Kubernetes 1.21 起，EndpointSlice 成为默认且推荐的后端表示，kube-proxy 默认监听 EndpointSlice。Endpoints（以及 EndpointSlice）由 kube-controller-manager 中的 EndpointSlice 控制器维护，其更新触发条件包括：Service 创建或变更、选择器匹配到新的 Pod、Pod 进入或退出就绪状态、Pod 删除或终止。规则的核心是“只发布就绪的后端”：Pod 的 `Ready` 条件为真（即所有容器就绪探针通过且未处于终止过程中）时才会被加入可服务列表；这解释了为什么就绪探针配置错误的 Pod 虽然处于 Running，但 Service 的流量永远到不了它。若 Service 未定义选择器（例如手工管理的静态后端或 ExternalName），控制器不会生成对应的 EndpointSlice，此时需要管理员自行创建 Endpoints 或 EndpointSlice 对象。

一个常被忽略的细节是 `targetPort` 与后端端口的关系：当 Service 的 `targetPort` 为数字时，EndpointSlice 中记录的端口即该数字；当 `targetPort` 为命名端口时，控制器从 Pod 的容器端口声明中按名称解析实际数值，若 Pod 未声明同名端口则该后端不会被加入。这一解析逻辑决定了“改了容器端口却忘了改端口名”会导致后端为空。

### 19.3.2 EndpointSlice 的结构与优势

EndpointSlice 把后端信息切分为多个对象，每个对象最多包含 100 个端点，通过标签 `kubernetes.io/service-name` 关联 Service，通过 `addressType` 标明地址族（IPv4、IPv6 或 FQDN），每个端点包含地址与 `conditions`（ready、serving、terminating）以及可选的节点名为 `nodeName`、可用区 `zone` 等拓扑信息，`ports` 列表则统一记录端口名、协议与端口号。相比单一 Endpoints 对象，切片化的好处是：大规模后端集合的变更只需更新受影响的切片，降低单个对象的体积与 apiserver 的写放大；切片可携带拓扑与终止状态，为拓扑感知路由和优雅终止提供依据；多个控制器可以分别管理不同的切片而不会相互覆盖。在本项目中，后端数量最多的服务也只有两个副本，切片化带来的规模收益并不明显，但理解 `conditions.terminating` 对解释“滚动更新期间新旧 Pod 同时在 EndpointSlice 中出现”很有帮助：处于终止过程中的 Pod 其 ready 可能为 false 而 serving 为 true，kube-proxy 是否继续转发取决于具体模式的实现，而就绪探针与 preStop 钩子的配合决定了流量摘除与进程退出之间的时序。

```bash
# 查看 Service 与后端集合
kubectl -n default get svc,endpoints,endpointslice
kubectl -n default describe endpoints web | head -20
kubectl -n default get endpointslice -l kubernetes.io/service-name=web \
  -o custom-columns=NAME:.metadata.name,ADDR:.endpoints[*].addresses,PORT:.ports[*].port,READY:.endpoints[*].conditions.ready

# 对照 Pod 就绪状态与标签
kubectl -n default get pod -l app=web -o wide --show-labels
```

## 19.4 kube-proxy 数据面：iptables 模式与 IPVS 模式

### 19.4.1 iptables 模式的工作方式

kube-proxy 在 iptables 模式下不创建虚拟网卡，也不监听任何端口，它的全部工作是把 Service 与 EndpointSlice 的变化翻译成节点上的 netfilter 规则。规则以几组自定义链组织：`KUBE-SERVICES` 链挂在 nat 表的 `PREROUTING` 与 filter 表的 `INPUT`、`OUTPUT` 等位置，用于匹配目的地址为某个 Service ClusterIP 的流量；每条 Service 对应一条形如 `KUBE-SVC-<哈希>` 的链，链中用 `statistic --mode random --probability` 的匹配概率实现近似等概率的负载均衡，把流量分流到各后端对应的 `KUBE-SEP-<哈希>` 链；后端链中以 `DNAT --to-destination <PodIP>:<端口>` 完成地址转换，并记录连接跟踪信息，使同一连接的所有报文都转发到同一后端。NodePort 类型额外在 `KUBE-NODEPORTS` 链中为节点端口生成匹配规则；`externalTrafficPolicy: Cluster` 时还会在 POSTROUTING 链对发往后端的报文做源地址伪装，使回包能原路返回。当后端数量较多时，单条 Service 的随机分流依赖链式匹配，规则数量随 Service 与后端线性增长，规则更新时需要全量替换由 kube-proxy 管理的规则段，因此在大规模集群中 iptables 模式的全量同步耗时与匹配延迟都会成为瓶颈。这也是 IPVS 模式被引入的原因。顺带说明 Service CIDR 的规模含义：`10.96.0.0/12` 覆盖从 10.96.0.0 到 10.111.255.255 共约一百万个地址，远超实验集群的需求，但为集群长期运行与服务静态分配留足余量；kube-apiserver 以 `--service-cluster-ip-range` 参数声明该网段，并在分配 ClusterIP 时避开网络地址与广播地址，kube-proxy 则按每个已分配的 ClusterIP 生成 `KUBE-SERVICES` 中的匹配规则。凡是与 10.96.0.0/12 重叠的物理网络或 Pod 网段都会导致路由歧义，因此在规划跨环境访问时就应核对网段；本项目的 Pod 网段 10.244.0.0/16、虚拟机网段 192.168.100.0/24、租户网段 10.0.0.0/24 与之均无重叠。

### 19.4.2 IPVS 模式的对比

IPVS 模式利用内核的 IPVS（IP Virtual Server）子系统，在名为 `kube-ipvs0` 的 dummy 网卡上为每个 Service 的 ClusterIP 绑定地址，并为该地址创建 IPVS 虚拟服务与真实服务器（real server）列表，转发决策由内核哈希表完成，复杂度为常数级，调度算法可选轮询（rr）、加权轮询（wrr）、最小连接（lc）、源地址哈希（sh）等。IPVS 模式仍需 iptables 处理少量辅助工作：用 ipset（如 `KUBE-CLUSTER-IP`、`KUBE-NODE-PORT-TCP`）配合 MASQUERADE 处理 SNAT；同时为了支持存活检测与指标暴露，kube-proxy 会在 10256 端口提供健康检查与指标。两种模式的差异决定了选型：规则规模大、Service 数量多的集群更适合 IPVS；节点内核模块受限或追求与 kubeadm 默认行为一致的实验环境则保持 iptables。

| 对比维度 | iptables 模式 | IPVS 模式 |
|---|---|---|
| 转发实现 | netfilter 规则链 DNAT | 内核 IPVS 虚拟服务与真实服务器 |
| 转发复杂度 | 随规则数量线性增长 | 哈希查找，常数级 |
| 负载均衡算法 | 随机概率（statistic） | rr、wrr、lc、sh 等可选 |
| 规则/对象规模 | 每条 Service、每个后端各若干规则 | 每条 Service 一个虚拟服务，后端为 real server |
| 额外依赖 | 无需额外内核模块 | 需要 ip_vs、ip_vs_rr 等内核模块，节点上存在 kube-ipvs0 |
| 变更生效方式 | 全量同步替换规则段 | 增量更新虚拟服务与后端 |
| 本项目实际情况 | kubeadm 默认采用，未显式修改 kube-proxy 配置 | 未启用 |

表 19-2 kube-proxy 的 iptables 与 IPVS 模式对比

确定当前模式的方法是查看 kube-proxy 的 ConfigMap：`kubectl -n kube-system get cm kube-proxy -o yaml` 中的 `mode` 字段若为空或为 `iptables`，即为 iptables 模式；若为 `ipvs`，则节点上应存在 `kube-ipvs0` 网卡且可用 `ipvsadm -Ln` 查看虚拟服务表。默认情况下 kubeadm 在 `kube-system` 命名空间中部署 `kube-proxy` ConfigMap 与 DaemonSet，本项目未修改其配置，因此走 iptables 模式。需要提醒的是 kube-proxy 的健康检查端口与指标端口均由 DaemonSet 的容器直接绑定到节点网络（hostNetwork），若该 Pod 未运行，节点上新 Service 的规则不会生成，节点上的规则将停留在旧状态。

```bash
# 确认 kube-proxy 运行模式与工作状态
kubectl -n kube-system get cm kube-proxy -o jsonpath='{.data.config\.yaml}' | grep -E "^mode|scheduler"
kubectl -n kube-system get ds kube-proxy -o wide
kubectl -n kube-system logs ds/kube-proxy --tail=40
# 查看某条 Service 在节点上的 iptables 规则（节点上执行）
iptables-save -t nat | grep -E "KUBE-SERVICES|KUBE-SVC" | head -20
iptables -t nat -L KUBE-SERVICES -n | head -20
```

## 19.5 Service 流量路径与本项目端口映射实例

### 19.5.1 从浏览器到 Pod：NodePort 的完整路径

本项目测试应用的访问入口是 `http://192.168.43.5:30080/`。这个请求要经过三层转换才能到达 nginx 容器：第一层是主机上的端口映射，`fip-nat.sh` 在主机 iptables 中写入 DNAT 规则，把目的地址 `192.168.43.5:30080` 改为 `192.168.100.101:30080`；第二层是 kube-proxy 在 master 节点上生成的 NodePort 规则，`KUBE-NODEPORTS` 匹配到目的端口 30080 后跳转到 `web` 服务对应的 `KUBE-SVC-<哈希>` 链；第三层是后端选择，`KUBE-SVC` 链按概率选中某个 `KUBE-SEP` 链并 DNAT 到该后端的 `PodIP:80`，若选中的 Pod 在本节点则经 cni0 二层到达，若在另一节点则经 flannel.1 封装后跨节点转发。三层转换各由不同组件负责，排障时必须先界定故障发生在哪一层：主机本地执行 `curl http://192.168.100.101:30080/` 能通则说明 kube-proxy 与后端正常、问题在主机映射层；不能通而 `curl http://10.96.x.x:80`（ClusterIP）在 Pod 内能通则说明后端与 Service 正常、问题在 NodePort 或节点防火墙。

```text
本地浏览器 ── http://192.168.43.5:30080 ──> 主机 192.168.43.5
                                              │ iptables nat PREROUTING（fip-nat.sh 写入）
                                              │ DNAT → 192.168.100.101:30080
                                              ▼
                                  k8s-master 192.168.100.101
                                  ① KUBE-SERVICES / KUBE-NODEPORTS 匹配 :30080
                                  ② KUBE-SVC-<hash>  --statistic random-->  选后端
                                  ③ KUBE-SEP-<hash>  DNAT → <PodIP>:80
                                      ├─ 后端在本节点：veth → cni0 → 容器
                                      └─ 后端在他节点：路由 → flannel.1 → VXLAN(UDP 8472) → 对端节点
                                              ▼
                                   nginx Pod（10.244.1.2 或 10.244.2.2）:80
```

图 19-1 NodePort 访问路径上的三次转换（主机映射 → NodePort 规则 → 后端 DNAT）

同一路径上的另外两个入口可以互相印证。Dashboard 的 Service 通过补丁把 `type` 改为 NodePort、`port: 443`、`targetPort: 8443`，并把 `nodePort` 定为 30443，主机侧再映射 30443 到 master 的 30443，因此浏览器访问 `https://192.168.43.5:30443/` 时，kube-proxy 把 443 端口的请求转到 Dashboard 容器的 8443 端口（服务端为自签证书，浏览器会提示不安全）。CloudOps 平台的 Service 以 `port: 80`、`targetPort: 8080`、`nodePort: 30888` 暴露，主机侧映射 30888 后，访问 `http://192.168.43.5:30888` 的请求被转到平台容器的 8080 端口，而平台容器内探测的 `/api/health` 也正是通过该端口提供。这两个例子说明了 `port` 与 `targetPort` 解耦的实际价值：对外端口与容器监听端口可以按需独立规划。此外还要与 **16443 映射**区分：`192.168.43.5:16443` 经主机 DNAT 直接指向 master 的 6443 端口，那是 kube-apiserver 的端口，不经过 kube-proxy，也不属于任何 Service；把三种映射（SSH 22、API 6443、NodePort）混为一谈是初学者常见的误解。

从可用性角度看，本项目的端口映射全部指向 master 的 192.168.100.101，这意味着即使 worker 上的 Pod 正常、NodePort 在三个节点上都成立，一旦 master 宕机或端口映射规则丢失，外部访问仍会失败；而在集群内部直接访问任意节点的 NodePort 并不依赖 master。这一差异在规划高可用入口时很重要，扩展建议是通过负载均衡或虚拟 IP 把入口分散到多节点，或部署 Ingress 控制器并让外部映射指向 Ingress 入口。

### 19.5.2 源地址与回包路径

在默认的 `externalTrafficPolicy: Cluster` 下，到达节点的 NodePort 流量被 DNAT 到后端后，若后端在其他节点，还需要对报文做源地址伪装，使后端看到的源地址是节点地址，从而保证回包能经由同一路径返回并经过 conntrack 修正。这一处理带来两个后果：后端应用看到的客户端源地址不是真实客户端而是节点地址（需要日志中记录真实来源时应改用 Local 策略或借助代理协议）；节点到后端之间多了一次 NAT，规则链更长。Cluster 策略的优势是“任意节点均可接入且后端均匀分布”，Local 策略的优势是“保留源地址并减少一跳”，代价是本节点没有就绪后端时流量会被丢弃，需要外部负载均衡配合健康检查。本实验环境使用默认值，理解这一取舍有助于解释在 `describe` 或抓包中看到的源地址与预期不一致的现象。

## 19.6 CoreDNS 与集群内域名解析

### 19.6.1 CoreDNS 的部署形态与配置

kubeadm 在 `addon` 阶段部署 CoreDNS：`kube-system` 命名空间下的 Deployment `coredns`（本项目为两个副本）加上名为 `kube-dns` 的 Service（ClusterIP 为 `10.96.0.10`，暴露 53 端口的 TCP 与 UDP）；之所以服务名为 `kube-dns`，是为了兼容早期 kube-dns 时代的客户端与配置约定。CoreDNS 的行为完全由 ConfigMap `kube-system/coredns` 中的 Corefile 决定。kubeadm 生成的默认 Corefile 包含一条服务器块，声明监听 53 端口，并串联一组插件：`errors` 记录错误日志、`health` 在 8080 端口提供健康检查、`ready` 在 8181 端口报告就绪、`kubernetes cluster.local in-addr.arpa ip6.arpa` 处理集群域名与反向解析（启用 `pods` 模式以支持 Pod 级 A 记录、并以 `fallthrough` 把不属于集群域名的查询交给后续插件）、`prometheus` 在 9153 端口暴露指标、`forward . /etc/resolv.conf` 把其余查询转发到节点的上游解析器、`cache 30` 缓存 30 秒、`loop` 检测转发环路、`reload` 支持 Corefile 热加载、`loadbalance` 在多个 A 记录间轮转。插件按声明顺序执行，`kubernetes` 之后紧跟 `forward`，因此“集群内名字本地应答、外部名字转发上游”的分流是清晰且可预测的。

从运行保障角度看，CoreDNS 作为 Deployment 具备副本冗余与滚动更新能力，但其可用性仍受两个因素影响：一是调度分布，若两个副本都被安排在同一个节点上，节点故障会同时带走全部 DNS 能力；二是配置正确性，Corefile 由 ConfigMap 提供，修改后依赖 `reload` 插件热加载，若配置语法错误，CoreDNS 会拒绝重载并在日志中报错，原配置继续生效，因此排查时看到的日志与 ConfigMap 内容可能不一致，应先确认 `kubectl -n kube-system logs deploy/coredns` 中是否有配置解析相关的记录。指标端口 9153 提供的 `coredns_dns_requests_total`、`coredns_dns_responses_total` 等指标可以通过 Prometheus 抓取，为解析失败率、缓存命中率提供量化依据；本项目的监控栈面向 OpenStack 与主机侧，未将 CoreDNS 指标纳入抓取目标，若后续要把可观测性扩展到平台层，CoreDNS 的 9153 端口会是一个低成本的切入点。

```yaml
# kube-system/coredns ConfigMap 中的 Corefile（kubeadm v1.30 默认结构示意）
.:53 {
    errors
    health {
        lameduck 5s
    }
    ready
    kubernetes cluster.local in-addr.arpa ip6.arpa {
        pods insecure
        fallthrough in-addr.arpa ip6.arpa
        ttl 30
    }
    prometheus :9153
    forward . /etc/resolv.conf {
        max_concurrent 1000
    }
    cache 30
    loop
    reload
    loadbalance
}
```

CoreDNS Pod 的 `dnsPolicy` 为 Default，也就是继承所在节点的 `/etc/resolv.conf`；在启用了 systemd-resolved 的 Ubuntu 24.04 节点上，kubelet 会识别本机 127.0.0.53 这一 stub 监听并改用 `/run/systemd/resolve/resolv.conf` 作为上游文件，避免把查询发回节点本地造成环路。本项目 `common.sh` 通过 `/etc/systemd/resolved.conf.d/dns.conf` 把节点 DNS 设为 223.5.5.5、8.8.8.8、114.114.114.114，因此集群内对外部域名的解析最终走上游公共 DNS。这一链路可以解释一类典型现象：集群内 `web.default.svc.cluster.local` 等内部名字解析正常，但 `mirrors.aliyun.com` 等外部名字解析失败，原因通常在节点解析器或上游网络，而不在 CoreDNS 的 kubernetes 插件。

### 19.6.2 Pod 内的解析过程

kubelet 在创建 Pod 时写入 `/etc/resolv.conf`，其中 `nameserver` 指向 `10.96.0.10`（来自 kubelet 配置中的 `clusterDNS`），`search` 列表为 `<命名空间>.svc.cluster.local`、`svc.cluster.local`、`cluster.local`，`options` 为 `ndots:5`。解析器处理一个名字时遵循如下规则：若名字中的点号数量少于 ndots（5），则依次用 search 列表中的每个后缀拼接后查询，全部失败后再按原名作为绝对名查询；若点号数量不少于 ndots，则先查询原名再尝试 search 列表；以点号结尾的名字是绝对名，直接查询不拼接后缀。因此：

- `web` 只有一个点号（0 个点），会依次尝试 `web.default.svc.cluster.local`（命中）等；
- `web.default` 会先尝试 `web.default.default.svc.cluster.local`（失败）再尝试 `web.default.svc.cluster.local`（命中）；
- `web.default.svc.cluster.local` 有 4 个点，仍少于 5，因此会先拼接 search 列表产生两次无意义的查询，最后才按绝对名命中。这就是为什么在 Pod 内建议使用带结尾点号的 FQDN（`web.default.svc.cluster.local.`）或缩到最短的服务名，以 `ndots:5` 带来的额外查询在外部域名上表现为可感知的首包延迟。同样的规则也解释了跨命名空间访问的写法：在 `cloudops` 命名空间的 Pod 中访问 `web.default`，解析器依次尝试 `web.default.cloudops.svc.cluster.local`（失败）与 `web.default.svc.cluster.local`（命中），因此“服务名.命名空间”这种两段式名字在任意命名空间内都可用；而只写 `web` 时只会解析到本命名空间内的同名服务，不会自动回落到其他命名空间，这是“同名服务为什么访问到了另一个”类问题的根源。

kubernetes 插件对不同类型的 Service 给出不同的记录：普通 ClusterIP 服务返回一个 A 记录指向 ClusterIP；Headless 服务返回所有就绪后端的 A 记录，允许客户端自行选择；此外还为已命名端口生成 SRV 记录（形如 `_http._tcp.web.default.svc.cluster.local`），为 ClusterIP 与 Pod IP 生成 `in-addr.arpa` 反向记录；ExternalName 服务返回一条 CNAME 指向外部域名，由上游继续解析。对 StatefulSet 而言，若其 `serviceName` 指向一个 Headless 服务，则每个 Pod 还可以通过 `<Pod名>.<Service名>.<命名空间>.svc.cluster.local` 被单独解析，例如 `db-0.db-headless.demo.svc.cluster.local`，这正是 StatefulSet 稳定网络标识的 DNS 实现。第 16 章提到的 `kube-dns` 服务自身的 ClusterIP（10.96.0.10）也由同一机制分配，进一步印证了 Service 网段 10.96.0.0/12 的规划。

```bash
# 在集群内验证 DNS 链路（临时 Pod，运行后自动删除）
kubectl run dnsutils --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'nslookup kubernetes.default; nslookup web.default.svc.cluster.local; nslookup kube-dns.kube-system.svc.cluster.local; cat /etc/resolv.conf'

# 查看 CoreDNS 状态、配置与日志
kubectl -n kube-system get deploy,pod,svc -l k8s-app=kube-dns -o wide
kubectl -n kube-system get cm coredns -o yaml | sed -n '1,40p'
kubectl -n kube-system logs deploy/coredns --tail=50
kubectl -n kube-system get endpointslice -l kubernetes.io/service-name=kube-dns
```

## 19.7 Ingress 概念与七层入口

Service 工作在传输层（TCP/UDP），它能看到的是“IP 与端口”，无法根据 HTTP 的主机名与路径做路由，也无法在同一个端口上终止多个域名的 TLS。Ingress 是 Kubernetes 对七层 HTTP/HTTPS 路由的声明式抽象：一个 Ingress 对象由 `ingressClassName`、`rules`（每个 rule 包含 `host` 与一组 `path` 到后端 Service 的映射）以及 `tls`（证书引用的 Secret 列表）组成，规则可表达“把 `web.example.com/` 转到 `web` 服务的 80 端口”、“把 `/api` 前缀转到 `cloudops-platform` 服务的 80 端口”。Ingress 只是声明，必须由 Ingress 控制器（如 ingress-nginx、Traefik、HAProxy Ingress 等）监听 Ingress、Service、EndpointSlice 与 Secret 的变化，并翻译成自身的反向代理配置；控制器本身通常以 Deployment 或 DaemonSet 运行，并通过 NodePort 或 LoadBalancer 暴露，再由外部映射到控制器入口。

本项目的实际暴露方式并未使用 Ingress：`web`、Dashboard 与 CloudOps 分别占用 30080、30443、30888 三个 NodePort，配合主机端口映射对外提供服务。这种方式在本实验环境中足够简单，但也带来三个限制：端口分散、无法按域名复用 80/443、TLS 终止只能由各应用自行处理。因此把 Ingress 列为扩展建议：部署 ingress-nginx 控制器，将 `web`、CloudOps、Dashboard 以 host 或 path 规则收敛到同一入口，再由 `fip-nat.sh` 映射 80/443 即可获得更接近生产形态的接入层。需要注意的是，`k8s_ext.py` 的 `KIND_MAP` 已经登记了 `Ingress`（`networking.k8s.io/v1`）的路径，平台可以创建与删除 Ingress 对象，但在没有控制器的集群里创建它不会产生任何数据面效果，这与 NetworkPolicy 的情形类似，属于“API 接受、数据面无实现”的边界。

在容器化平台中，Ingress 控制器的部署形态主要有两种：以 Deployment 运行若干副本并通过 NodePort 或 LoadBalancer 暴露，适合副本数可调、入口流量经再次转发的场景；或以 DaemonSet 配合 hostNetwork 在每台节点直接监听 80/443，适合希望减少一跳、借助外部负载均衡做四层转发的场景。前者的优点是副本与端口管理统一在 Kubernetes 内完成，缺点是外部流量经 NodePort 后多一次 DNAT；后者的优点是路径短，但控制器的副本数受节点数限制，且需处理端口占用。选择形态时应结合现有的主机端口映射方式评估，若沿用本项目的 `fip-nat.sh`，把 80/443 直接映射到控制器的 NodePort 即可完成对接；启用 TLS 时则需为证书创建 Secret 并在 Ingress 的 `tls` 段引用，证书的签发与轮换属于另一个运维主题，本书不展开。

| 对比维度 | ClusterIP | NodePort | Ingress | LoadBalancer |
|---|---|---|---|---|
| 工作层次 | 四层（TCP/UDP） | 四层 | 七层（HTTP/HTTPS） | 四层 |
| 路由依据 | 无（单一服务） | 节点端口 | 域名、路径、请求头 | 无（由外部 LB 决定） |
| 外部可达性 | 不可 | 可（需节点地址可达） | 取决于控制器暴露方式 | 可 |
| 典型端口 | Service 端口 | 30000–32767 | 80/443 | 任意 |
| 关键组件 | kube-proxy | kube-proxy | kube-proxy + Ingress 控制器 | kube-proxy + 外部负载均衡 |
| 本项目状态 | 使用（kube-dns） | 使用（web、cloudops、dashboard） | 未部署控制器 | 未使用 |

表 19-3 Service、Ingress 与 LoadBalancer 暴露方式对比

```yaml
# Ingress 声明示意（扩展建议，需先部署 Ingress 控制器才会生效）
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: web-ingress
  namespace: default
spec:
  ingressClassName: nginx
  rules:
  - host: web.local
    http:
      paths:
      - path: /
        pathType: Prefix
        backend:
          service:
            name: web
            port:
              number: 80
```

## 19.8 NetworkPolicy 与集群网络边界

Kubernetes 的 Pod 网络默认是“全通”的：不同命名空间、不同节点上的任意两个 Pod 都可以互相访问，Service 的选择器只负责“流量往哪去”，并不构成访问控制。NetworkPolicy 是集群层面对 Pod 流量进行 L3/L4 访问控制的声明对象，它位于命名空间内，通过 `podSelector` 选中一组 Pod，再以 `policyTypes` 声明约束方向（Ingress 入站、Egress 出站），并以 `ingress.from`、`egress.to` 规则列出允许的来源与目标：来源可以是同一命名空间内的 Pod（`podSelector`）、其他命名空间中的 Pod（`namespaceSelector`）或 CIDR 网段（`ipBlock`），并可按端口与协议细化。其语义是“默认允许、选中后白名单”：一个 Pod 一旦被任何 NetworkPolicy 在某个方向上选中，该方向就只允许被规则匹配的流量通过；未被任何策略选中的 Pod 则保持全通。此外，NetworkPolicy 只约束 Pod 之间的流量，节点自身的进程与 hostNetwork 模式 Pod 发出的流量通常不受其约束，具体行为取决于网络插件的实现。

最关键的一点是：**NetworkPolicy 的执行依赖 CNI 插件**，apiserver 只做对象存储与校验，kube-proxy 只负责 Service 转发，它们都不实施策略。Flannel 的设计目标是提供简洁的三层网络，并不实现 NetworkPolicy；Calico 与 Cilium 等插件才具备策略执行能力。本项目采用 Flannel v0.25.5 的 VXLAN 后端，因此尽管 `k8s_ext.py` 的资源映射表中包含 `NetworkPolicy`（`networking.k8s.io/v1`），平台也可以成功创建策略对象，但集群数据面并不会据此拦截任何流量。这一事实具有直接的安全含义：当前实验环境不能依赖 NetworkPolicy 实现命名空间隔离或最小权限通信，`kubernetes-dashboard` 命名空间中绑定了 `cluster-admin` 的 `admin-user` 账号、`cloudops` 命名空间中绑定 `cluster-admin` 的服务账号都拥有极高的集群权限，环境的安全边界主要依靠隔离的实验网络与访问凭据管理，而非网络策略。若要在平台化后补齐东西向访问控制，扩展建议是替换为支持策略执行的 CNI（或在其上部署支持 NetworkPolicy 的执行层），并通过策略先收敛数据库、控制面等敏感组件的入站来源。

若未来引入具备执行能力的插件，策略设计通常采用“默认拒绝、逐条放行”的方式：先创建一条选中命名空间内全部 Pod 且不包含任何允许规则的策略实现默认拒绝，再按业务依赖逐条添加放行规则，例如允许同命名空间内前端访问后端、允许所有 Pod 访问 `kube-system` 中 `kube-dns` 的 53 端口、允许监控组件抓取指标端口、放行应用所需的外部出口。设计过程中必须显式考虑 DNS 与探针流量，否则默认拒绝会直接导致集群瘫痪：Pod 发往 `10.96.0.10:53` 的查询属于出站流量，kubelet 对 Pod 发起的 HTTP 探针属于从节点到 Pod 的入站流量，二者在“默认拒绝”语义下的处理方式不同，需要在测试环境中验证。在 Flannel 环境下进行这类验证是没有意义的，因为策略对象虽然存在却不会生效；这一点必须写入运维文档，避免后来者误以为“已经配置了隔离”。

```yaml
# NetworkPolicy 声明示例（当前 Flannel 环境下不会被强制执行）
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-web-only
  namespace: default
spec:
  podSelector:
    matchLabels:
      app: web
  policyTypes: ["Ingress"]
  ingress:
  - from:
    - podSelector:
        matchLabels:
          app: cloudops-platform
    ports:
    - protocol: TCP
      port: 80
```

## 19.9 Service 与 DNS 排障

Service 访问异常与 DNS 解析失败是两类最常见的问题，两者的排查顺序都是从“后端是否正确”走向“入口是否正确”。对 Service 而言，第一步确认对象与端口：`kubectl get svc <名>` 查看类型、ClusterIP、端口；第二步确认后端集合：`kubectl get endpoints <名>` 与 `kubectl get endpointslice -l kubernetes.io/service-name=<名>`，若为空或没有 READY 端点，问题在 Pod 就绪或选择器；第三步确认 Pod 本身：标签是否匹配选择器、就绪探针是否通过、容器是否监听 `targetPort`；第四步确认节点数据面：`kube-proxy` Pod 是否运行、节点上是否存在对应的 `KUBE-SVC` 链、规则计数是否增长；第五步区分访问入口：ClusterIP、NodePort 与主机映射各自的故障域不同，应逐层用集群内 Pod、节点本地、主机本地三个位置交叉验证。

| 现象 | 优先检查 | 常见原因 | 处置 |
|---|---|---|---|
| Service 的 Endpoints 为空 | `get endpoints -o yaml`；`get pod --show-labels` | 选择器与 Pod 标签不匹配；Pod 未就绪；命名空间不一致 | 修正标签或选择器；先让 Pod Ready |
| Pod 内访问 ClusterIP 超时 | 访问目标端口、Pod 是否监听 `0.0.0.0`、`targetPort` | `targetPort` 写错；应用只监听回环地址；NetworkPolicy 误以为生效 | 修正端口映射；应用监听全地址 |
| 节点访问 NodePort 失败 | `iptables-save -t nat | grep KUBE`、kube-proxy 日志 | kube-proxy 未运行或规则未同步；节点防火墙 | 重启或重调度 kube-proxy；停用防火墙 |
| 主机访问 `192.168.43.5:30080` 失败，集群内正常 | 主机 iptables 与 `fip-nat.sh` 规则 | 端口映射缺失或未重放 | 重新执行 `fip-nat.sh` 并核对规则 |
| 集群内服务名解析失败 | Pod 的 `/etc/resolv.conf`、CoreDNS Pod 状态与日志 | CoreDNS 未运行；`kube-dns` Service 或 EndpointSlice 异常 | 恢复 CoreDNS 副本；核对 ConfigMap |
| 集群内名字可解析、外部域名失败 | 节点解析器、CoreDNS `forward` 上游 | 节点 `/etc/resolv.conf` 或 systemd-resolved 配置异常 | 恢复节点 DNS，重启 CoreDNS 验证 |
| 外部域名偶发数秒延迟 | 客户端解析器 ndots 与 search 列表 | `ndots:5` 导致先尝试内部搜索域 | 使用 FQDN（结尾点号）或缩短 search 列表 |
| 滚动更新期间偶发连接失败 | EndpointSlice 的 terminating 状态、preStop 与就绪探针 | 后端摘除与进程终止存在时间窗 | 配置 preStop 等待、适当增加宽限期 |

表 19-4 Service 与 DNS 常见故障对照

下面把上述方法固化为一段可重复执行的诊断脚本。该脚本以 `web` 服务为例，先验证 Service 与后端集合，再在集群内用临时 Pod 验证 ClusterIP 与 DNS 解析，最后在节点与主机上验证 NodePort 与端口映射。需要注意，临时 Pod 依赖镜像拉取，若节点镜像加速配置异常，诊断本身也会失败，此时应先以 `crictl pull` 确认 `busybox` 可用，或直接进入已有 Pod 执行 `wget`。

```bash
# 1) 对象与后端
kubectl -n default get svc web -o wide
kubectl -n default get endpointslice -l kubernetes.io/service-name=web -o wide
kubectl -n default get pod -l app=web -o wide --show-labels

# 2) 集群内：ClusterIP 与 DNS
kubectl run netshoot --rm -it --restart=Never --image=busybox:1.36 -- sh -c '
  wget -qO- -T 3 http://10.96.x.x:80/ | head -3;      # 替换为 web 的实际 ClusterIP
  nslookup web.default.svc.cluster.local;
  wget -qO- -T 3 http://web.default.svc.cluster.local/ | head -3
'

# 3) 节点与主机：NodePort 与映射
curl -s -o /dev/null -w "master NodePort -> HTTP %{http_code}\n" --max-time 5 http://192.168.100.101:30080/
curl -s -o /dev/null -w "host mapped  -> HTTP %{http_code}\n" --max-time 5 http://192.168.43.5:30080/
# 4) 规则与连接跟踪（在节点执行）
iptables -t nat -L KUBE-SERVICES -n -v | grep -E "30080|web" | head
conntrack -L 2>/dev/null | grep 30080 | head
```

在排障中还应把握两个“不要”：不要用 `ping` 判断 Service 是否可用，ClusterIP 是虚拟地址，iptables 模式下没有实体响应 ICMP，正确方法是 `curl`、`wget`、`nc` 等 TCP/UDP 探测；不要忽略 DNS 的依赖链，CoreDNS 的两个副本若都被调度到同一节点，该节点异常会导致集群内全部名字解析失败，而 Service 的 IP 直连仍可工作，现象表现为“服务能通但名字不通”。这一情形在本项目三节点、两副本的规模下并不罕见，可通过反亲和性或 `kubectl -n kube-system get pod -o wide -l k8s-app=kube-dns` 观察副本分布，必要时以拓扑分散作为扩展建议加入调度约束。

还有一类容易被误判为“网络故障”的现象与连接跟踪有关。kube-proxy 的 DNAT 依赖 conntrack 记录，已建立连接的后续报文按 conntrack 中的转换结果转发，而不重新走规则匹配；因此当后端 Pod 被替换、Service 端口被修改或规则被重建时，旧连接仍可能指向已不存在的 Pod，表现为“规则已更新但个别长连接仍然超时”，直到连接超时或客户端重连。使用 `conntrack -L` 查看相关条目、在客户端侧主动重连即可确认。需要避免的操作是在未确认原因的情况下反复重启 kube-proxy 或清空 conntrack 表，这会让所有正在连接的会话同时中断；正确的做法是先确认 Service、EndpointSlice 与 Pod 状态均正确，再结合 `iptables -t nat -L -v -n` 的计数增长判断新连接是否被正确分流。另外，节点重启后如果 kube-proxy 尚未就绪，节点上可能暂时没有完整的规则集，此时新 Service 不可达而旧 Service 的既有规则仍然可用；等待 kube-proxy Pod Running 并观察其日志确认同步完成后，再用 `iptables-save` 核对规则数量，是比直接测试业务更快的手段。

## 本章小结

本章围绕“集群内如何找到并访问服务”展开。Service 以标签选择器圈定后端，提供稳定的 ClusterIP 与端口映射，按类型分为 ClusterIP、NodePort、LoadBalancer、ExternalName 与 Headless 五种形态；本项目使用 ClusterIP 形式的 `kube-dns`（10.96.0.10）以及 NodePort 形式的 `web`（30080）、Dashboard（30443）与 CloudOps（30888），Service 网段规划为 10.96.0.0/12。后端集合由 EndpointSlice 控制器依据 Pod 就绪状态生成，只有 Ready 的 Pod 才进入服务列表，命名端口需与 Pod 端口名一致；EndpointSlice 以切片和条件字段支持大规模场景与终止过程的表达。kube-proxy 在 iptables 模式下以 `KUBE-SERVICES`、`KUBE-SVC`、`KUBE-SEP` 三级链与随机概率完成 DNAT 分流，在 IPVS 模式下以 kube-ipvs0 与虚拟服务实现常数级转发；本项目采用 kubeadm 默认的 iptables 模式。外部访问 NodePort 的完整路径包含主机端口映射、NodePort 规则与后端 DNAT 三次转换，其中 16443 映射属于 API Server 直连而不经过 kube-proxy，不可混淆。CoreDNS 由 ConfigMap 中的 Corefile 驱动，kubernetes 插件负责集群域名、forward 插件负责外部域名，Pod 内的 `/etc/resolv.conf` 以 `10.96.0.10` 为 nameserver 并带 `ndots:5`，理解解析顺序有助于解释延迟与失败；Headless 与 StatefulSet 组合提供稳定的 Pod 级域名。Ingress 与 NetworkPolicy 分别代表七层入口与 Pod 级访问控制的声明能力，二者都需要相应实现才能生效：本项目未部署 Ingress 控制器，所用 Flannel 也不执行 NetworkPolicy，因此它们属于平台的扩展面而非当前已生效的能力。排障时应沿“对象—后端集合—Pod 就绪—kube-proxy 规则—DNS 链路—主机映射”的顺序逐层定位，并在集群内、节点本地与主机本地三个位置交叉验证。

## 思考与实践

1. 查看 `default/web`、`cloudops/cloudops-platform` 与 `kubernetes-dashboard` 三个 Service 的 YAML，列出各自的 `type`、`port`、`targetPort`、`nodePort` 与选择器，并解释三者端口映射设计上的差异。
2. 在 master 上执行 `iptables-save -t nat | grep KUBE-SVC`，找出 `web` 服务对应的链，结合 `KUBE-SEP` 链中 DNAT 的目标地址说明两个后端分别是哪个 Pod；再把 `web` 缩容为 1 个副本，观察规则与 EndpointSlice 的变化。
3. 构造一个故障实验：把 `web` 的 Service 选择器改为 `app: web2`，观察 `kubectl get endpoints web` 与 `curl http://192.168.43.5:30080/` 的结果，说明故障定位的完整思路，然后恢复正确配置。
4. 在集群内分别解析 `web`、`web.default`、`web.default.svc`、`web.default.svc.cluster.local` 与 `web.default.svc.cluster.local.`，记录解析结果与耗时差异，并结合 Pod 的 `/etc/resolv.conf` 与 `ndots:5` 解释原因。
5. 本项目采用 iptables 模式，若要在不改变现有工作负载的前提下切换为 IPVS 模式，需要做哪些准备工作、修改哪个对象、如何在节点上验证切换成功？请写出步骤与验证命令。
6. 假设要在本集群中以 Ingress 统一暴露 `web` 与 CloudOps，请设计 Ingress 控制器的部署方式（镜像、暴露端口、主机映射）、Ingress 规则与域名方案，并说明在 Flannel 环境下为什么不能同时依靠 NetworkPolicy 限制 Dashboard 的访问来源。
