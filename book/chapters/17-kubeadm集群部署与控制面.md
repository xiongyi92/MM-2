# 第 17 章 kubeadm 集群部署与控制面

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

前一章从原理层面说明了控制面与节点组件各自的职责，本章转入工程落地：如何在三台由 OpenStack 创建的 Ubuntu 24.04 虚拟机上，用 kubeadm 从零构建一个 v1.30.14、containerd 2.2.1、Flannel v0.25.5 的三节点集群。本项目并未手工拼装 systemd 单元与证书，而是把整个流程收敛为三个脚本：`scripts/k8s/userdata-k8s-*.yaml` 负责虚拟机首次启动时的主机名、hosts、内核模块与 sysctl 配置；`scripts/k8s/common.sh` 完成 DNS、软件源、containerd 与 kubeadm/kubelet/kubectl 的安装；`scripts/k8s/master-init.sh` 在控制面节点执行镜像预拉取与 `kubeadm init`；随后由 `deploy-k8s-openstack.sh` 的第 7、8 步下发 Flannel 并生成 join 命令把两台工作节点纳入集群。掌握这条流水线中每一步的产物与前置条件，是复现集群、定位初始化故障以及在需要时改造部署参数的基础。

本章学习目标包括：（1）列出 kubeadm 部署的前置条件，并说明每一条条件背后的技术原因；（2）读懂节点初始化脚本对 containerd 的改造，理解 `--cri-socket` 的作用；（3）描述 `kubeadm init` 各阶段的输入与产物，包括证书、kubeconfig、静态 Pod 与附加组件；（4）理解 kubelet 的配置落点与静态 Pod 运行机制，掌握节点加入与令牌机制；（5）说明证书目录与 kubeconfig 的组织方式，包括本项目如何通过 `tls-server-name` 与端口映射实现本地访问；（6）归纳集群验证方法与常见初始化故障的排查路径。

**关键词**：kubeadm；preflight；criSocket；kubeconfig；静态 Pod；kubelet；证书；join；CNI；初始化故障

## 17.1 部署拓扑与前置条件

### 17.1.1 节点拓扑与资源约束

本项目在单台 openEuler 24.03 主机的 OpenStack Antelope 单机环境中创建三台虚拟机：k8s-master（192.168.100.101，control-plane）、k8s-worker1（192.168.100.102，worker）与 k8s-worker2（192.168.100.103，worker）。三台虚拟机规格一致，均为 flavor `k8s.node` 定义的 2 vCPU、2048 MB 内存、20 GB 磁盘，镜像为 Glance 中的 `ubuntu-24.04-cloud`（qcow2 格式的 Ubuntu 24.04.5 LTS 云镜像）。三台虚拟机归属 `mm-2` 项目，直接接入 provider 扁平网络 `192.168.100.0/24`，使用固定 IP，而非租户 VXLAN 网络。该子网的 `enable_dhcp=False`，因此创建虚拟机时必须显式指定 `v4-fixed-ip`，云主机内部的网络配置由 cloud-init 通过 config-drive 中的 network_data 生成静态 netplan 配置。网关 `192.168.100.1` 即主机的 `veth-host` 接口。

这一拓扑带来两个与 Kubernetes 部署相关的前置工程量。其一是 Nova 账本容量：主机 4 核、`local_gb=29`，若按默认记账比例无法同时容纳三台 2C/20G 实例，调度器在创建第二、三台时报 `NoValidHost`。部署脚本在 `/etc/nova/nova.conf` 的 `[DEFAULT]` 段增加 `cpu_allocation_ratio = 4.0` 与 `disk_allocation_ratio = 3.0` 后调度恢复，原理在于调度按 `total × ratio - used` 计算可用量，而 Placement 中显示的 inventory 总量保持不变。其二是存储空间：主机 `/var` 分区仅 9.8 GB，而 nova 实例目录与 glance 镜像目录都在 `/var` 下，脚本在空间不足时先把 `/var/lib/nova/instances` 与 `/var/lib/glance/images` 迁移到 `/` 分区的 `/data/` 下，再用 bind mount 保留原路径并写入 `/etc/fstab`，对 Nova、libvirt 与 Glance 完全透明。

### 17.1.2 kubeadm 需要的节点前置条件

kubeadm 与 kubelet 对节点提出了一组硬性前置条件，每一项都对应具体的失败表现。集中列示如下表。

| 前置条件 | 配置方式 | 不满足时的表现 | 技术原因 |
|---|---|---|---|
| 关闭 swap | `swapoff -a`，删除 `/etc/fstab` 中 swap 行 | kubelet 启动失败；kubeadm preflight 报 swap 相关错误 | kubelet 默认要求禁用交换分区，以保证内存限制与 QoS 语义可预测 |
| 加载 `overlay` 模块 | `/etc/modules-load.d/k8s.conf` 与 `modprobe` | 容器无法创建快照，Pod 停留在 ContainerCreating | containerd 默认 snapshotter 为 overlayfs，依赖内核 overlay 模块 |
| 加载 `br_netfilter` 模块 | 同上 | Service 访问异常、跨网桥流量不被 iptables 处理 | kube-proxy 的 iptables 规则需要对经过网桥的报文生效 |
| 开启 IP 转发 | `net.ipv4.ip_forward = 1` | 跨节点 Pod 通信与 Service 转发失败 | Pod 流量在宿主机上路由转发，需内核开启转发 |
| 网桥流量经 iptables | `net.bridge.bridge-nf-call-iptables = 1` 及 ip6tables 对应项 | Service 规则不生效、访问 ClusterIP 失败 | 让二层桥接流量经过 netfilter 链 |
| 唯一主机名并可解析 | `/etc/hosts` 写入三节点映射 | kubelet 注册节点失败或名称冲突 | kubelet 以 hostname 作为节点名，集群成员需能互相解析 |
| 关闭防火墙 | `systemctl disable --now ufw` | 节点间 6443、10250、8472 等端口不通 | 实验环境不做复杂端口放行，直接停用 ufw |
| 时间同步与唯一机器标识 | 云镜像自带；由 hypervisor 提供唯一 MAC、product_uuid | kubeadm preflight 报 machine ID 冲突（克隆场景） | kubeadm 以 machine-id、product_uuid 作为节点唯一性判断依据 |
| 可用的容器运行时 | 安装 containerd 并写入配置 | kubeadm 报 runtime 未就绪 | kubeadm 需要探测 CRI 套接字以确定版本与配置 |
| 可达的镜像与软件源 | 阿里云镜像仓库与软件源 | 镜像拉取超时、apt 安装失败 | 镜像与内核组件安装必须能从网络中获取 |

表 17-1 kubeadm 节点前置条件与失败表现对照

在 cloud-init 层面，三份 `userdata-k8s-*.yaml` 各司其职：设置主机名与 `preserve_hostname: false`、注入 root 登录公钥并允许密码认证、通过 `write_files` 下发 `/etc/hosts`、`/etc/modules-load.d/k8s.conf` 与 `/etc/sysctl.d/99-k8s.conf`，再通过 `runcmd` 执行 `swapoff`、删除 swap 挂载、`modprobe`、`sysctl --system`、停用 ufw 与设置主机名。cloud-init 默认未向虚拟机下发 DNS，导致虚拟机内无法解析 `mirrors.aliyun.com` 与镜像仓库域名，部署脚本因此在 `common.sh` 中单独写入 `/etc/systemd/resolved.conf.d/dns.conf`，把 DNS 指向 223.5.5.5、8.8.8.8 与 114.114.114.114，并用 `getent hosts mirrors.aliyun.com` 做显式校验——这一步失败则整个初始化脚本立即退出，避免在无法联网的节点上继续执行后续安装。

从 OpenStack 视角看，三台节点之所以能够“开机即进入可配置状态”，依赖的是 config-drive 而不是 DHCP 与元数据服务。provider 子网关闭 DHCP 后，Nova 通过 `--config-drive True` 把 network_data、user-data 与实例元数据注入云主机，cloud-init 读取后生成静态 netplan 配置并执行 user-data 中的 `runcmd`。因此排查节点初始化异常时应区分两类问题：若虚拟机根本没有拿到正确主机名或 IP，说明 config-drive 注入或 cloud-init 执行失败，可在虚拟机内执行 `cloud-init status --long` 与 `cloud-init analyze show` 查看；若网络与 hosts 正常但后续安装失败，则应查看 `/root/common.log` 与系统日志。项目记录中还有一条 Ubuntu 云镜像的已知现象：cloud-init 的 `set_passwords` 阶段对默认 `ubuntu` 用户的 `chpasswd` 可能因 PAM 策略失败，导致 `cloud-init status` 显示 error，但 root 口令已单独设置成功、SSH 公钥登录不受影响；此时应结合 `cloud-init status --long` 输出的具体阶段判断是否属于可忽略的错误，而不应仅凭状态字样就重建虚拟机。

## 17.2 节点初始化：从 cloud-init 到内核参数

### 17.2.1 初始化脚本的六个阶段

`common.sh` 在每台节点上以 root 身份执行，共六个阶段，每个阶段都有明确的成功标志，使其适合被部署脚本以日志关键字判断进度。第一阶段配置 systemd-resolved 的 DNS 片段并重启服务，确认解析可用；第二阶段重写 `/etc/hosts`，关闭 swap 及其 fstab 项，加载 `overlay` 与 `br_netfilter`，执行 `sysctl --system`，停用 ufw；第三阶段切换 apt 源、安装 `apt-transport-https`、`ca-certificates`、`curl`、`gnupg` 与 `containerd`；第四阶段生成并改写 `/etc/containerd/config.toml`，启用 containerd 并重启；第五阶段添加阿里云 Kubernetes 软件源、安装并锁定 kubelet/kubeadm/kubectl，启用 kubelet 服务；第六阶段打印主机名与 kubeadm 版本作为完成标志。部署脚本以 `grep -qF '=== [6/6] done'` 轮询 `/root/common.log`，超时则输出最后二十行日志并中断，这一设计把三台节点并行执行的等待逻辑与失败定位结合起来。

```bash
# /etc/sysctl.d/99-k8s.conf（由 cloud-init 写入）
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
net.ipv4.ip_forward = 1
```

### 17.2.2 内核模块与 sysctl 的作用机制

`overlay` 模块是 overlayfs 的前提，containerd 的 overlayfs snapshotter 在准备容器根文件系统时执行挂载，若模块未加载，镜像层无法解压为快照，表现为 Pod 在 `ContainerCreating` 状态徘徊，`crictl` 或 kubelet 日志中会出现与 snapshotter、mount 相关的错误。`br_netfilter` 模块使经过网桥（如 Flannel 的 cni0、默认 docker0）的 IPv4/IPv6 帧被 netfilter 的 FORWARD 链处理；没有它，`bridge-nf-call-iptables` 这个 sysctl 参数根本不会出现在 `/proc/sys/net/bridge/` 下，kube-proxy 写入 FORWARD 链的规则形同虚设，表现为同一节点上 Pod 之间能通信、但访问 Service 的 ClusterIP 超时。

`net.ipv4.ip_forward = 1` 需要常驻，因为它决定了宿主机是否转发不属于本机的目的地址报文。Pod 的地址属于 Flannel 分配的 10.244.0.0/16 网段，网关指向节点上的 cni0（同节点）或 flannel.1（跨节点），宿主机内核必须以路由器身份转发这些报文并施加 POSTROUTING 的源地址伪装。需要说明的是 sysctl 参数只在当前内核生效，重启后需重新应用，因此脚本把模块与 sysctl 都写入持久化配置文件，并额外在 `runcmd` 中立即执行一次，保证首次启动后无须等待重启即可进入安装流程。

### 17.2.3 软件源与包版本锁定

Ubuntu 24.04 默认的 apt 源在国内访问缓慢，cloud-init 已把 `ubuntu.sources` 指向 `mirrors.aliyun.com/ubuntu`，脚本中再以 `sed` 兜底替换一次。Kubernetes 软件包来自阿里云镜像的 `https://mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/` 仓库：先下载 `Release.key` 并用 `gpg --dearmor` 转为二进制密钥环 `/etc/apt/keyrings/kubernetes-apt-keyring.gpg`，再把带 `signed-by` 的源写入 `/etc/apt/sources.list.d/kubernetes.list`。安装完成后执行 `apt-mark hold kubelet kubeadm kubectl` 锁定版本为 1.30.x，防止后续 `apt upgrade` 意外升级造成 kubelet 与 kube-apiserver 之间的版本偏斜。安装后 `systemctl enable kubelet` 只是设置开机自启，此时 kubelet 尚未获得配置与集群信息，会反复重启，这属于正常现象，直到 `kubeadm init` 或 `kubeadm join` 写入配置后才进入正常工作状态。节点初始化结束时，脚本以 `kubeadm version -o short` 打印版本、以 `hostname` 打印主机名，并在有条件时打印 `crictl --version`，这三项输出是后续在多节点并行部署中确认各节点身份与工具版本是否一致的最简凭证；维护窗口前也可执行 `apt-mark showhold` 复核锁定项是否仍然生效。

## 17.3 容器运行时配置与 criSocket

### 17.3.1 为 kubeadm 准备 containerd

`common.sh` 先用 `containerd config default > /etc/containerd/config.toml` 生成默认配置，再用内嵌的 Python 脚本做三处改写：把 `SystemdCgroup = false` 改为 `true`，使其与 kubelet 的 systemd cgroup 驱动一致；把沙箱镜像替换为 `registry.aliyuncs.com/google_containers/pause:3.9`；调整镜像仓库的解析配置。如第 16 章所述，`common.sh` 中内嵌的第一版逻辑面向 containerd 1.x 字段（`sandbox_image` 与 `registry.mirrors`），在 Ubuntu 24.04 自带的 containerd 2.2.1 上并不会命中，因此仓库另附 `scripts/k8s/fix-containerd.sh` 对 2.x 的 `sandbox = '...'` 字段进行规范化，并把镜像加速迁移到 `/etc/containerd/certs.d/docker.io/hosts.toml`；`deploy-k8s-openstack.sh` 内嵌的最终版脚本已把这三项改写合并为一次替换，同时把 `config_path` 重写为单一目录 `/etc/containerd/certs.d`。这一细节说明了工程脚本文档化的价值：当上游软件发生 schema 变化时，脚本必须显式记录版本适配逻辑，否则“静默失效”的替换语句会成为最隐蔽的故障源。

### 17.3.2 criSocket 的意义

kubeadm 在 preflight 阶段会自动探测节点上已安装并运行的容器运行时。在同时安装 docker、containerd 或 CRI-O 的节点上，探测结果可能与预期不符，因此项目在所有 kubeadm 命令中都显式传入 `--cri-socket unix:///run/containerd/containerd.sock`。该参数出现在三处：`kubeadm config images pull`（拉取控制面镜像时指定运行时）、`kubeadm init`（把套接字信息写入 kubelet 启动参数与集群配置）以及 `kubeadm reset` 或节点修复场景。kubeadm 会把它写入 `/var/lib/kubelet/kubeadm-flags.env` 中的 `KUBELET_KUBEADM_ARGS`，从而保证即使节点上存在其他运行时，kubelet 也只通过该套接字与 containerd 通信。在排查 `kubeadm join` 失败时，检查该文件中的 `--container-runtime-endpoint` 与 `--pod-infra-container-image` 是否与本项目预期一致，是验证节点是否以正确运行时加入的快捷方法。

```bash
# 查看 kubeadm 写入 kubelet 的参数（在任一节点执行，路径为 Ubuntu 官方包约定）
cat /var/lib/kubelet/kubeadm-flags.env
# 预期包含：--container-runtime-endpoint=unix:///run/containerd/containerd.sock
#           --pod-infra-container-image=registry.aliyuncs.com/google_containers/pause:3.9

# 验证运行时与 Kubelet 配置一致（cgroupDriver 应为 systemd）
crictl info | grep -E '"cgroupDriver"|"sandboxImage"' | head
grep -E 'cgroupDriver|staticPodPath|clusterDNS|rotateCertificates' /var/lib/kubelet/config.yaml

# 检查运行时健康状态
systemctl status containerd --no-pager -l | head -12
crictl version
```

### 17.3.3 运行时故障的典型特征

若 containerd 未启动或套接字不可达，`kubeadm init` 在 preflight 阶段即会退出并提示未能检测到运行中的容器运行时；若 containerd 正常运行但配置错误，故障会推迟到控制面 Pod 拉取阶段暴露——kubelet 无法拉起 `kube-apiserver` 与 `etcd` 静态 Pod，kubeadm 在等待控制面就绪时超时退出，节点上执行 `crictl pods` 只能看到空列表或反复重建的沙箱。此时应检查 `journalctl -u containerd -n 100 --no-pager` 是否有配置解析错误，检查 `journalctl -u kubelet -n 100 --no-pager` 是否有拉取镜像失败的信息，并用 `crictl pull` 单独验证镜像路径。若沙箱镜像能拉取但 Pod 仍无法启动，则应检查 cgroup 驱动不一致：kubelet 日志中会出现明确提示，指出 kubelet 与运行时的 cgroup driver 不匹配，此时回到 `/etc/containerd/config.toml` 核对 `SystemdCgroup` 即可。

## 17.4 kubeadm init 的完整流程

### 17.4.1 命令与产物

`master-init.sh` 分两步执行控制面初始化：先以 `kubeadm config images pull --image-repository registry.aliyuncs.com/google_containers --kubernetes-version v1.30.14 --cri-socket unix:///run/containerd/containerd.sock` 预拉取全部控制面镜像，把网络不确定性隔离在初始化之前；再执行 `kubeadm init`，参数包括 `--apiserver-advertise-address=192.168.100.101`、`--image-repository`、`--kubernetes-version`、`--pod-network-cidr=10.244.0.0/16` 与 `--cri-socket`，输出以 `tee` 写入 `/root/k8s-init.log`。初始化成功后脚本把 `/etc/kubernetes/admin.conf` 复制到 `/root/.kube/config` 并设为 600 权限，使 root 用户可直接使用 kubectl。`kubeadm config images pull` 会列出并拉取 kube-apiserver、kube-controller-manager、kube-scheduler、kube-proxy、etcd 与 CoreDNS 六类镜像，前五类版本号与 Kubernetes 版本一致或由 kubeadm 内置映射决定，CoreDNS 使用 kubeadm 内置的配套版本。

以下为 init 的核心命令与服务端参数的对应关系。参数 `--apiserver-advertise-address` 决定 kube-apiserver 对外通告的地址，也决定 etcd 的监听地址与证书 SAN；`--pod-network-cidr` 会被传给 kube-controller-manager 的 `--cluster-cidr` 并写入集群配置，是 Flannel 与节点字节分配的依据；`--service-cluster-ip-range` 未显式指定时采用默认值 10.96.0.0/12，与本项目的 ClusterIP 网段和 `10.96.0.10` 的 CoreDNS 地址一致。生产环境更推荐以 `kubeadm config` 生成 `InitConfiguration` 与 `ClusterConfiguration` 的 YAML 文件，以便版本化管理与复用，本项目为便于在脚本中直接执行而采用命令行参数，两种方式等价。

```bash
# 控制面初始化（与 scripts/k8s/master-init.sh 一致）
K8SV=v1.30.14
REPO=registry.aliyuncs.com/google_containers
SOCK=unix:///run/containerd/containerd.sock
kubeadm config images pull --image-repository $REPO --kubernetes-version $K8SV --cri-socket $SOCK
kubeadm init \
  --apiserver-advertise-address=192.168.100.101 \
  --image-repository $REPO \
  --kubernetes-version $K8SV \
  --pod-network-cidr=10.244.0.0/16 \
  --cri-socket $SOCK 2>&1 | tee /root/k8s-init.log
mkdir -p /root/.kube && cp -f /etc/kubernetes/admin.conf /root/.kube/config && chmod 600 /root/.kube/config
```

### 17.4.2 阶段拆解与执行顺序

kubeadm 把初始化拆成一系列可单独调用的阶段（phase），理解这些阶段的顺序与产物，是分析初始化日志的关键。下表给出主阶段的职责与落地文件。

| 阶段 | 主要动作 | 关键产物 | 失败时的排查方向 |
|---|---|---|---|
| preflight | 检查系统版本、端口占用、swap、运行时、cgroup、主机名解析、Firewalld 等 | 无（只校验） | 按报错项逐条修正；必要时 `--ignore-preflight-errors` 仅用于已知风险场景 |
| certs | 生成 CA、apiserver、etcd、front-proxy、kubelet-client 等全部证书 | `/etc/kubernetes/pki/` 目录树 | 目录已有残留证书导致不匹配时先 `kubeadm reset` |
| kubeconfig | 生成各组件用的 kubeconfig | `/etc/kubernetes/*.conf` | 检查 server 地址与证书 SAN 是否与 advertise 地址一致 |
| kubelet-start | 写入 kubelet 配置与环境文件，启动 kubelet | `/var/lib/kubelet/config.yaml`、`kubeadm-flags.env` | 查看 `journalctl -u kubelet` 与 cgroup 驱动 |
| etcd | 生成 etcd 静态 Pod 清单并等待其就绪 | `/etc/kubernetes/manifests/etcd.yaml`、`/var/lib/etcd` | etcd 日志、数据目录权限、2380 端口冲突 |
| control-plane | 生成 apiserver、controller-manager、scheduler 静态 Pod 清单并等待 apiserver 健康 | `/etc/kubernetes/manifests/kube-apiserver.yaml` 等 | `crictl pods`、镜像拉取、6443 监听 |
| upload-config | 把 kubeadm-config 与 kubelet-config 写入 ConfigMap | `kube-system/kubeadm-config`、`kube-system/kubelet-config` | apiserver 未就绪时此阶段超时 |
| upload-certs | 上传控制面证书（仅在多控制面或指定时使用） | `kubeadm-certs` Secret | 本项目单控制面，不涉及 |
| mark-control-plane | 给节点打角色标签并添加污点 | 节点标签与 `NoSchedule` 污点 | 污点误删会导致业务 Pod 调度到控制面 |
| bootstrap-token | 创建引导令牌与 cluster-info ConfigMap | `kube-system/bootstrap-token-*`、`kube-public/cluster-info` | 节点 join 失败时检查令牌与 CA 哈希 |
| kubelet-finalize | 完成 kubelet 客户端证书轮换配置并重启 kubelet | `kubelet.conf` 与 `/var/lib/kubelet` | 证书轮换相关字段 |
| addon | 部署 CoreDNS 与 kube-proxy | `kube-system/coredns`、`kube-system/kube-proxy` | CNI 未装时 CoreDNS 处于 Pending |

表 17-2 kubeadm init 阶段、产物与排查方向

把阶段顺序串起来，可以看到控制面“自举”的因果链：证书先于 kubeconfig，kubeconfig 先于静态 Pod；kubelet 必须先启动才能拉起静态 Pod，而静态 Pod 中的 etcd 与 apiserver 必须先就绪，后续阶段才能通过 API 写入 ConfigMap、令牌、污点与附加组件。因此初始化卡住时，定位问题的方法是自下而上确认：kubelet 是否在跑、静态 Pod 容器是否已创建、etcd 是否监听 2379、apiserver 是否通过健康检查、最后才是附加组件为何 Pending。

```text
kubeadm init
  ├─ preflight ───────────── 环境校验（端口/swap/运行时/cgroup）
  ├─ certs ──────────────── /etc/kubernetes/pki/*（CA、APIServer、ETCD、Front-Proxy、SA）
  ├─ kubeconfig ─────────── admin.conf / super-admin.conf / controller-manager.conf / scheduler.conf / kubelet.conf
  ├─ kubelet-start ──────── /var/lib/kubelet/config.yaml + kubeadm-flags.env → systemctl enable/start kubelet
  ├─ etcd ───────────────── /etc/kubernetes/manifests/etcd.yaml ──> kubelet 拉起 etcd（127.0.0.1:2379）
  ├─ control-plane ──────── apiserver / controller-manager / scheduler 静态 Pod ──> 等待 :6443 /healthz
  ├─ upload-config ──────── kube-system/kubeadm-config、kubelet-config ConfigMap
  ├─ mark-control-plane ─── 标签 node-role.kubernetes.io/control-plane + 污点 NoSchedule
  ├─ bootstrap-token ────── bootstrap-token-xxxxxx Secret + kube-public/cluster-info
  ├─ kubelet-finalize ───── 开启并确认 kubelet 客户端证书轮换
  └─ addon ──────────────── CoreDNS（Deployment，2 副本）+ kube-proxy（DaemonSet）
                                │
                        用户后续步骤：kubectl apply -f kube-flannel.yml → kubeadm token create --print-join-command
```

图 17-1 kubeadm init 的阶段顺序与产物

### 17.4.3 初始化输出的解读

`kubeadm init` 成功时会打印一段提示，其中包含三层信息：第一层是如何配置本地 kubectl，即把 `/etc/kubernetes/admin.conf` 复制到 `$HOME/.kube/config`；第二层是安装 Pod 网络插件的提示，即“部署任何 CNI 插件之前集群不会处于完全可用状态”；第三层是加入工作节点的命令模板，包含 `--discovery-token-ca-cert-hash`。这段输出应完整保存在日志中，本项目通过 `--cri-socket` 与主机的 `192.168.43.5:16443` 端口映射，使主机侧的 kubectl 通过 `/root/kubeconfig` 访问集群；`deploy-k8s-openstack.sh` 在初始化完成后并未直接使用输出中的 join 命令，而是在第 8 步重新执行 `kubeadm token create --print-join-command` 生成一条默认有效期 24 小时的新命令下发给两台 worker，避免令牌过期导致后续重试失败。引导令牌的格式为六位标识加十六位密钥（以点号分隔），在集群内以 `kube-system` 命名空间下名为 `bootstrap-token-<六位标识>` 的 Secret 保存，可使用 `kubeadm token list` 查看有效期与用途。

当需要更精细地控制初始化行为时，推荐改用配置文件方式。`kubeadm config print init-defaults` 可输出一份默认的 `InitConfiguration` 与 `ClusterConfiguration` 模板，修改 `localAPIEndpoint.advertiseAddress`、`clusterConfiguration.kubernetesVersion`、`imageRepository`、`networking.podSubnet`、`networking.serviceSubnet` 等字段后以 `kubeadm init --config kubeadm-config.yaml --cri-socket ...` 执行。配置文件方式的优势在于可以版本化管理、可读性更强，也便于在多控制面场景中加入 `controlPlaneEndpoint` 与 `apiServer.certSANs`。下面给出与本项目命令行参数等价的配置骨架，字段取值与 `master-init.sh` 保持一致，读者可据此把实验脚本迁移为声明式配置。

```yaml
# kubeadm-config.yaml（与本项目命令行参数等价的最小骨架）
apiVersion: kubeadm.k8s.io/v1beta3
kind: InitConfiguration
localAPIEndpoint:
  advertiseAddress: 192.168.100.101
  bindPort: 6443
nodeRegistration:
  criSocket: unix:///run/containerd/containerd.sock
---
apiVersion: kubeadm.k8s.io/v1beta3
kind: ClusterConfiguration
kubernetesVersion: v1.30.14
imageRepository: registry.aliyuncs.com/google_containers
networking:
  podSubnet: 10.244.0.0/16
  serviceSubnet: 10.96.0.0/12
```

## 17.5 静态 Pod、kubelet 配置与节点加入

### 17.5.1 静态 Pod 的运行机制

静态 Pod 是由 kubelet 直接管理的 Pod，其清单文件放在节点本地目录（本项目为 `/etc/kubernetes/manifests/`，由 kubelet 配置文件中的 `staticPodPath` 指定）。kubelet 周期性扫描该目录，发现新增或修改的 YAML 即根据其中的容器定义，经 CRI 在本地拉起容器；删除文件则停止并清理容器。静态 Pod 不经过调度器，也不受 Deployment 等控制器管理，但 kubelet 会在 apiserver 可用时为其创建一个镜像 Pod（mirror Pod）对象，名称附加节点名后缀，例如在 master 上看到的 `kube-apiserver-k8s-master`、`etcd-k8s-master`、`kube-controller-manager-k8s-master` 与 `kube-scheduler-k8s-master`。镜像 Pod 只用于展示与统一查询，对它的修改不会回写到静态清单，删除它也不会停止实际容器；真正生效的是 `/etc/kubernetes/manifests/` 下的文件。这一机制的价值在于“控制面可以自举”：apiserver、etcd 这些组件无法依赖 Kubernetes 自身来调度，只能由节点代理 kubelet 直接守护，且 kubelet 本身又由 systemd 守护，形成“systemd → kubelet → 静态 Pod → 控制面 → 调度业务 Pod”的启动链。

静态 Pod 的排障路径与普通 Pod 不同。若修改某个清单后组件起不来，最直接的观察点是 `journalctl -u kubelet` 与 `crictl ps`：kubelet 会把清单解析或拉取失败的原因写入日志，但不会在 apiserver 的事件中出现（因为事件本身依赖 apiserver）。若 apiserver 已挂而磁盘上当天的 `crictl pods` 仍显示沙箱反复重建，多数是镜像拉取、证书文件缺失、端口冲突或磁盘空间问题。另一个容易忽略的点是静态 Pod 与节点污点的关系：kubelet 运行静态 Pod 时若节点带有 `node.kubernetes.io/not-ready` 等污点，需要通过清单中的 tolerations 显式容忍，kubeadm 生成的清单已包含对应容忍项。

### 17.5.2 kubelet 的配置落点

kubeadm 在 `kubelet-start` 阶段写入两份文件：`/var/lib/kubelet/config.yaml` 记录 KubeletConfiguration，关键字段包括 `cgroupDriver: systemd`、`clusterDNS: [10.96.0.10]`、`clusterDomain: cluster.local`、`staticPodPath: /etc/kubernetes/manifests`、`authentication.x509.clientCAFile: /etc/kubernetes/pki/ca.crt`、`authorization.mode: Webhook`、`rotateCertificates: true` 以及驱逐阈值等；`/var/lib/kubelet/kubeadm-flags.env` 记录以环境变量形式追加的命令行参数，包括 CRI 套接字与 pause 镜像。kubelet 的 systemd 单元由软件包提供，并通过 `/etc/systemd/system/kubelet.service.d/10-kubeadm.conf` 注入 `--config` 参数指向上述配置文件，从而由 kubeadm 接管参数管理。理解这一布局的实际意义是：升级 kubelet 行为配置应修改 config.yaml 并重启 kubelet，而不是编辑 systemd 单元；且修改后执行 `systemctl daemon-reload` 与 `systemctl restart kubelet` 才会生效。

### 17.5.3 节点加入与 TLS 引导

工作节点加入集群的命令由控制面生成，形态为 `kubeadm join 192.168.100.101:6443 --token <token> --discovery-token-ca-cert-hash sha256:<hash>`。`kubeadm join` 的流程较 init 简洁：先执行 preflight 校验与本机运行时探测，随后在 `kubelet-start` 阶段写入本节点的 kubelet 配置，并启动 kubelet 进入 TLS 引导（TLS bootstrap）。TLS 引导解决的是“新节点如何在不预先分发客户端证书的前提下获得可信身份”这一问题，其步骤为：kubelet 使用引导令牌（TokenReview 鉴权）向 apiserver 证明自己是合法加入者，并按 cluster-info ConfigurationMap 中公布的 CA 信息校验 apiserver 身份；随后在本地生成私钥与证书签名请求（CSR），提交给 apiserver；controller-manager 中的 csr 批准控制器依据身份与组（`system:node:<节点名>`）自动批准请求，由 apiserver 按 CSR 签发客户端证书；kubelet 将该证书保存到 `/var/lib/kubelet/pki/` 并用于后续认证，同时按 `rotateCertificates` 的约定在临期前自动续签。节点注册成功后，kubelet 周期性上报状态，节点进入 Ready 的前置条件是网络插件就绪。工作节点默认不带角色标签，因此 `kubectl get nodes` 的 ROLES 列显示 `<none>`，这与本项目验证输出一致；角色标签只影响展示与运维习惯，不影响调度。扩展建议是在需要扩容控制面时使用 `kubeadm join ... --control-plane --certificate-key <key>` 加入新的控制面节点，其中证书密钥来自 `kubeadm init --upload-certs` 或 `kubeadm init phase upload-certs --upload-certs` 生成的 `kubeadm-certs` Secret，该流程要求初始化阶段已通过 `--control-plane-endpoint` 指定统一接入地址，本项目未采用这一参数，若后续改造应重新规划证书 SAN 与入口负载均衡。

```bash
# 在 master 上生成新的 join 命令（默认令牌有效期 24 小时）
kubeadm token create --print-join-command
# 输出示例（令牌与哈希为占位符）：
# kubeadm join 192.168.100.101:6443 --token abcdef.0123456789abcdef \
#   --discovery-token-ca-cert-hash sha256:<ca-cert-hash>

# 查看令牌与节点
kubeadm token list
kubectl get nodes -o wide

# 若需为工作节点补充角色标签（不影响调度，仅改善展示）
kubectl label node k8s-worker1 node-role.kubernetes.io/worker=
```

## 17.6 证书体系与 kubeconfig 访问

### 17.6.1 PKI 目录结构

kubeadm 把所有 PKI 资产集中在 `/etc/kubernetes/pki/`。其中 `ca.crt` 与 `ca.key` 是集群根 CA，签发 apiserver 服务端证书、apiserver 访问 kubelet 的客户端证书以及 kubelet 客户端证书；`apiserver.crt` 的 SAN 包含 `kubernetes`、`kubernetes.default`、`kubernetes.default.svc`、`kubernetes.default.svc.cluster.local`、服务网段首个地址 `10.96.0.1` 以及 kubeadm 自动探测到的节点地址（本项目为 192.168.100.101 与主机名 k8s-master 等）；`front-proxy-ca.crt` 用于 API 聚合层（如 metrics-server 的 APIService）双向认证；`sa.key` 与 `sa.pub` 是 ServiceAccount 令牌的签名密钥对；`etcd/` 子目录单独维护 etcd 的 CA、服务端证书、对等证书与健康检查客户端证书。理解 SAN 是理解后文端口映射访问的前提：如果服务端证书的 SAN 中不包含客户端实际访问的地址，TLS 校验就会失败，必须通过 `tls-server-name` 或重新签发证书解决。

| 文件或目录 | 用途 | 使用方 |
|---|---|---|
| `pki/ca.crt`、`pki/ca.key` | 集群根 CA，签发集群组件与客户端证书 | kube-apiserver、kubelet、kube-controller-manager |
| `pki/apiserver.crt`、`.key` | apiserver 服务端证书，含 SAN | kube-apiserver |
| `pki/apiserver-kubelet-client.crt` | apiserver 访问 kubelet API 的客户端证书 | kube-apiserver |
| `pki/apiserver-etcd-client.crt` | apiserver 连接 etcd 的客户端证书 | kube-apiserver |
| `pki/front-proxy-ca.crt`、`front-proxy-client.crt` | 聚合层代理双向 TLS | kube-apiserver、metrics-server 的 APIService |
| `pki/sa.key`、`pki/sa.pub` | ServiceAccount 令牌签名与校验 | kube-apiserver、controller-manager |
| `pki/etcd/ca.crt`、`server.crt`、`peer.crt`、`healthcheck-client.crt` | etcd 集群自身 TLS | etcd |
| `admin.conf`、`super-admin.conf` | 管理员 kubeconfig（客户端证书属于 `system:masters`） | 运维人员、主机侧 kubectl |
| `controller-manager.conf`、`scheduler.conf` | 控制面组件身份 | 对应静态 Pod |
| `kubelet.conf` | 节点 kubelet 初始身份（TLS 引导后以 `/var/lib/kubelet/pki/kubelet-client-current.pem` 为准） | kubelet |

表 17-3 kubeadm 生成的证书与 kubeconfig 清单

### 17.6.2 kubeconfig 文件的结构

kubeconfig 是客户端配置，由三个列表与一个当前上下文指针组成：`clusters` 描述 API Server 地址与 CA 数据，`users` 描述客户端凭据（客户端证书与私钥，或 Bearer 令牌），`contexts` 把集群与用户绑定并可附加默认命名空间，`current-context` 指向当前使用的上下文。kubeadm 生成的 `admin.conf` 内嵌 `kubernetes-admin` 客户端证书，该证书的主题组为 `system:masters`，在 RBAC 中天然拥有 `cluster-admin` 权限。由于 kubeconfig 内嵌私钥或令牌，属于敏感凭据，本书示例一律以占位符表示，仓库中的 `config/k8s-admin*.conf` 仅适用于隔离实验环境。

在多集群或多环境运维中，kubectl 支持通过环境变量 `KUBECONFIG` 以冒号（Windows 为分号）拼接多个 kubeconfig 文件并在读取时合并，同名的上下文以先出现的文件为准。本项目主机侧使用单一 `/root/kubeconfig`，通过 `/etc/profile.d/k8s.sh` 与 `/root/.bashrc` 导出变量；本地 Windows 则按命令显式传入 `--kubeconfig` 参数，避免与个人其他集群配置互相干扰。理解合并规则的意义在于，当后续需要同时管理本集群与其他纳入平台的外部集群时，可以把各自的 kubeconfig 分别保存并在会话中切换上下文，配合 `kubectl config get-contexts` 与 `kubectl config use-context` 完成环境切换，而不必反复覆盖同一个文件。

```yaml
# kubeconfig 结构示意（凭据以占位符表示）
apiVersion: v1
kind: Config
clusters:
- name: kubernetes
  cluster:
    server: https://192.168.100.101:6443
    certificate-authority-data: <BASE64-CA-CERT>
    # 本地映射访问时用于指定 TLS 校验使用的主机名：
    tls-server-name: 192.168.100.101
users:
- name: kubernetes-admin
  user:
    client-certificate-data: <BASE64-CLIENT-CERT>
    client-key-data: <BASE64-CLIENT-KEY>
contexts:
- name: kubernetes-admin@kubernetes
  context:
    cluster: kubernetes
    user: kubernetes-admin
current-context: kubernetes-admin@kubernetes
```

### 17.6.3 端口映射场景下的 kubeconfig 调整

本项目的主机 192.168.43.5 与三台虚拟机的服务网段之间通过 `fip-nat.sh` 建立的 iptables DNAT 规则互通，其中 `192.168.43.5:16443` 映射到 `192.168.100.101:6443`。由于 apiserver 证书的 SAN 中并不包含 `192.168.43.5`，本地 kubectl 若直接以 `https://192.168.43.5:16443` 为 server，TLS 校验会因主机名不匹配而失败。解决办法是在 kubeconfig 的 cluster 段加入 `tls-server-name: 192.168.100.101`：客户端仍然连接 192.168.43.5 的 16443 端口，但以 192.168.100.101 作为 SNI 与证书主机名校验依据，与证书 SAN 一致即可通过校验，CA 校验仍照常进行。仓库中的 `config/k8s-admin-local.conf` 即按此方式修改，`config/k8s-admin.conf` 则保留 server 为 `https://192.168.100.101:6443` 的原始形态，供主机与虚拟机网段内使用。注意这与 CloudOps 后端解析 kubeconfig 的方式可以互相印证：`k8s_client.py` 以正则从文件中提取 `server:`、`token:`、`client-certificate-data:` 与 `client-key-data:` 字段，对 `tls-server-name` 不做特殊处理，因此平台若以 kubeconfig 方式接入外部集群，应确保 server 地址与证书 SAN 直接匹配，或在必要时使用 API Server 加令牌方式接入并跳过证书校验。分布式系统里“凭据与地址解耦”的第二个手段是 `kubectl proxy` 或端口转发，但其适用范围与端口映射方案各自有边界，读者可结合第 24 章的集群登记设计作进一步比较。

认证方式方面还须区分两类凭据。第一类是 kubeconfig 中内嵌的长期客户端证书，其身份取决于证书主题，例如 `kubernetes-admin` 属于 `system:masters` 组，天然拥有最高权限，因此 admin.conf 一旦泄露等价于集群管理员权限失守，生产环境应限制其分发范围或为其设置证书轮换。第二类是 ServiceAccount 令牌，集群内工作负载（如 CloudOps 的 `cloudops` 服务账号）默认通过投射卷获得短期、绑定受众的 JWT，kubelet 定期刷新文件内容；管理员也可以执行 `kubectl -n kubernetes-dashboard create token admin-user --duration=8760h` 为某个 ServiceAccount 显式生成指定有效期的令牌，本项目 Dashboard v2.7.0 即采用这种方式登录，生成的令牌保存在节点 `/root/k8s/dashboard-token.txt` 与本地 `config/k8s-dashboard-token.txt`，不随仓库分发。两类凭据在 apiserver 处的鉴权路径相同，都会转换为用户或组后进入 RBAC 判定，区别在于生命周期与用途：证书适合人与管理工具，令牌适合工作负载与需要撤销、过期语义的访问。

```bash
# 查看证书有效期与 SAN（在 master 上执行）
kubeadm certs check-expiration
openssl x509 -in /etc/kubernetes/pki/apiserver.crt -noout -text | grep -A1 "Subject Alternative Name"

# 续期并由 kubelet 重启静态 Pod
kubeadm certs renew all
crictl ps | grep -E "kube-apiserver|etcd|controller|scheduler"
```

## 17.7 CNI 前置条件与 Flannel 安装次序

kubeadm 不内置任何 CNI 插件，只完成基础设施与附加组件的部署。因此 `kubeadm init` 完成后、CNI 安装之前的这段时间里，集群处于“控制面可用但节点不可用”的中间状态：节点 `Ready` 条件的 `NetworkReady` 为 false，`kubectl get nodes` 显示 NotReady，事件或节点描述中的消息为“container runtime network not ready: NetworkReady=false reason:NetworkPluginNotReady message:Network plugin returns error: cni plugin not initialized”；同时 CoreDNS 的两个副本因为没有可用的 Pod 网络而停留在 Pending。这一状态并非故障，而是 kubeadm 的设计约定，提示语也明确告知需先部署网络插件。真正的约束是：所装 CNI 的 Pod 网段必须与 `--pod-network-cidr` 一致，否则节点分配到的 `podCIDR` 与 CNI 期望的网段冲突，表现为 Pod 拿到错误网段地址或无法分配地址。

本项目的安装次序是：先 `kubeadm init`，随即从 `gh-proxy.com` 下载 Flannel v0.25.5 的 `kube-flannel.yml` 并 `kubectl apply -f`，确认 `kube-flannel` 命名空间下的 DaemonSet 在三个节点全部 Running、三节点 Ready 之后，再生成 join 命令让两台 worker 加入。这一顺序的考虑是：Flannel 以 DaemonSet 形态运行，其 Pod 清单自带对 `node.kubernetes.io/not-ready` 等污点的容忍，新节点加入后会自动被调度并拉起，无须再次手工干预；而如果先 join 后装 CNI，工作节点会在更长时间内保持 NotReady，容易误判为加入失败。Flannel 镜像 `docker.io/flannel/*` 的拉取依赖第 16 章所述的 containerd 镜像加速配置，若在 `kube-flannel` 命名空间看到 `ImagePullBackOff`，应先用 `crictl pull` 验证镜像路径是否可用。

两个与网络相关的参数需要在初始化时就确定并且之后不宜更改：Pod CIDR（`10.244.0.0/16`）与 Service CIDR（默认 `10.96.0.0/12`）。前者决定了 Flannel 的 `net-conf.json` 与节点 `/24` 子网切分，后者决定了 Service 的 ClusterIP 分配空间以及 CoreDNS 的地址 `10.96.0.10`。这两个字段被写入节点 `spec.podCIDR`、kube-controller-manager 参数、kube-apiserver 参数与 ConfigMap 中，事后修改需要重建集群，因此在规划阶段应与 OpenStack 侧的网段（本项目为 `192.168.100.0/24` 与租户 `10.0.0.0/24`）以及办公网段逐一比对，避免地址重叠。第 20 章将进一步分析 Flannel 的配置结构与数据面。

节点字节的分配过程值得在此说明。`kubeadm init` 把 `10.244.0.0/16` 写入 kube-controller-manager 的 `--cluster-cidr`，并把 `--node-cidr-mask-size` 采用默认值 24（IPv4），于是每个节点从大网段中依次切出一个 /24，写入 Node 对象的 `spec.podCIDR`。本项目三个节点分别持有 10.244.0.0/24、10.244.1.0/24 与 10.244.2.0/24 三个子网，实测业务 Pod 的地址 10.244.1.2 与 10.244.2.2 即落在不同节点的子网中。Flannel 的 DaemonSet 启动时读取该字段（同时结合 kube-subnet-mgr 获取节点子网信息），在本节点配置 cni0 网桥地址、写入 `/run/flannel/subnet.env` 供 CNI 插件分配地址。因此可以用 `kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name} {.spec.podCIDR}{"\n"}{end}'` 与节点上的 `ip -4 addr show cni0` 互相校验：若 Node 的 podCIDR 与 cni0 地址不在同一子网，基本可以断定节点加入时集群参数被改动过或存在残留网络配置，需要清理后重新加入。

## 17.8 集群验证与常见初始化故障

### 17.8.1 验证清单

集群建成后应按从控制面到业务、从状态到数据的顺序验证。基础状态验证包括：`kubectl get nodes -o wide` 应显示三个节点均为 Ready、版本 v1.30.14、运行时 containerd://2.2.1，控制面节点角色为 control-plane，worker 节点角色为空（`<none>`）；`kubectl get pods -A -o wide` 应显示 `kube-system` 下 apiserver、etcd、controller-manager、scheduler 各一个 Running，kube-proxy 三个 Running，CoreDNS 两个 Running；`kube-flannel` 命名空间下三个 Flannel Pod Running；`kubernetes-dashboard` 与 `kube-system/metrics-server` 就绪（若已安装附加组件）。功能验证包括：部署测试应用 `web`（nginx:alpine 两副本）后两个 Pod 分别落在两台 worker 上并处于 Running；`kubectl get svc web` 显示 ClusterIP 与 NodePort 30080；主机上 `curl http://192.168.43.5:30080/` 返回 nginx 欢迎页；`kubectl top nodes` 能返回指标，说明 metrics-server 与 kubelet Summary API 链路正常。数据面与控制面分离验证包括：在 Pod 内解析 `kubernetes.default.svc` 验证 CoreDNS，跨节点 Pod 互通验证 Flannel。

| 验证项 | 命令 | 期望结果 |
|---|---|---|
| 节点就绪 | `kubectl get nodes -o wide` | 3 个节点 Ready，v1.30.14，containerd://2.2.1 |
| 控制面静态 Pod | `kubectl -n kube-system get pods -o wide` | etcd、apiserver、scheduler、controller-manager 均 1/1 Running |
| 网络插件 | `kubectl -n kube-flannel get pods -o wide` | 每节点一个 Flannel Pod，Running |
| 集群 DNS | `kubectl -n kube-system get deploy,svc coredns kube-dns` | 2/2 可用，ClusterIP 为 10.96.0.10 |
| 示例应用 | `kubectl -n default get deploy,pod,svc -l app=web -o wide` | 2 个 Pod Running，NodePort 30080 |
| 外部访问 | `curl -I http://192.168.43.5:30080/` | HTTP 200，返回 nginx 页面 |
| 资源指标 | `kubectl top nodes` | 返回三节点 CPU 与内存用量 |
| 节点字节分配 | `kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name} {.spec.podCIDR}{"\n"}{end}'` | 每节点一个 10.244.x.0/24 子网 |

表 17-4 集群验证清单

### 17.8.2 常见初始化故障与处置

初始化阶段的故障有较强的规律性，按“现象—原因—处置”整理如下表，并在表后补充几类项目实际遇到的案例。

| 现象 | 常见原因 | 处置方法 |
|---|---|---|
| preflight 报 swap 相关错误 | 节点未关闭 swap 或 fstab 未清理 | `swapoff -a`，删除 `/etc/fstab` 中 swap 行后重试 |
| preflight 报端口占用 | 6443、10250、2379、2380 被旧进程占用 | `ss -lntp` 定位进程，必要时 `kubeadm reset` 后重启 |
| 未检测到容器运行时 | containerd 未启动、套接字路径不符 | 核查 `systemctl status containerd`，显式传 `--cri-socket` |
| 控制面 Pod 反复 `ImagePullBackOff` | 沙箱镜像、控制面镜像仓库不可达；containerd 2.x 配置字段不匹配 | 检查 `crictl pull` 与 `containerd config dump`，按 2.x 字段修正 |
| `kubeadm init` 等待控制面超时 | 静态 Pod 起不来：镜像、证书、端口、磁盘空间之一 | 查看 `/root/k8s-init.log`、`crictl ps`、`journalctl -u kubelet` |
| 节点 NotReady，NetworkPluginNotReady | 未部署 CNI，或 Flannel Pod 未能运行 | 安装 Flannel 并检查其 Pod 日志与镜像拉取 |
| CoreDNS 长期 Pending | CNI 缺失、节点带污点无可调度资源 | 先确保 CNI 与节点 Ready，再查调度事件 |
| `kubeadm join` 报令牌无效或过期 | 引导令牌超过 24 小时 | 在 master 上重新 `kubeadm token create --print-join-command` |
| `kubeadm join` 报 CA 哈希不匹配 | 哈希来自其他集群或证书已重建 | 使用 `--discovery-token-ca-cert-hash` 的当前值 |
| join 时连接 6443 超时 | 节点间网络不通、防火墙拦截、apiserver 异常 | 在 worker 上 `curl -k https://192.168.100.101:6443/healthz` 验证 |
| 重复 init 失败 | `/etc/kubernetes`、etcd 数据或 CNI 配置残留 | `kubeadm reset --cri-socket ...` 并清理残留后重试 |
| 重启后节点异常 | swap 恢复、服务未自启、挂载缺失 | 检查 fstab、`systemctl is-enabled containerd kubelet` |

表 17-5 常见初始化故障与处置对照

第一类值得展开的是镜像相关故障。在无稳定国际网络的实验环境中，kubeadm 默认使用的 `registry.k8s.io` 往往不可达，若不指定 `--image-repository`，preflight 之后的拉取阶段就会超时；同样，默认沙箱镜像 `registry.k8s.io/pause` 不可达会使所有 Pod 沙箱无法创建，此时即便控制面镜像已经通过阿里云仓库拉取成功，节点上依旧没有任何 Pod 能启动。项目采取的对策是双管齐下：控制面镜像经 `--image-repository registry.aliyuncs.com/google_containers` 拉取；沙箱镜像在 containerd 配置中固定为同仓库的 `pause:3.9`；其余 docker.io 镜像经 `certs.d/docker.io/hosts.toml` 走加速端点。这套组合在 `fix-containerd.sh` 中被固化，并在文档中作为“复现注意事项”列出，因为只要漏掉其中任何一项，故障都会以“镜像拉取超时”这一相同的外在形式呈现，必须逐一核对才能区分。

第二类是 cgroup 驱动与运行时配置不一致。Ubuntu 24.04 自带的 containerd 默认配置中 `SystemdCgroup` 的取值与 kubelet 的期望并不总是一致，若脚本替换失效（例如受字段名变化影响），kubelet 日志会输出 cgroup driver 不匹配的明确提示。处置上不需要重装组件，改写配置并重启 containerd 与 kubelet 后，等待静态 Pod 重新拉起即可；但若该错误发生在 init 中途，建议完整 reset 后重跑初始化，以免半成品状态遗留。

第三类是环境性的“假故障”。本项目虚拟机运行在无 KVM 的 QEMU TCG 模拟之上，三节点并行 apt 安装约需十分钟，`kubeadm init` 约两分钟，`kubeadm join` 亦明显慢于物理机。部署脚本通过轮询日志完成标志而非固定等待来适应这种延迟，操作者在控制台手工复现时也应理解这一点，不要因阶段性无输出就误判为卡死，可以用 `openstack console log show <节点名> | tail -20` 与节点上的 `/root/common.log`、`/root/k8s-init.log` 交叉确认进度。

第四类是集群访问层面的故障。主机侧 kubectl 通过 `/root/kubeconfig` 访问 `192.168.100.101:6443`；本地 Windows 通过 `config/k8s-admin-local.conf` 访问 `192.168.43.5:16443`，依赖 `fip-nat.sh` 写入的 DNAT 规则。若 `kubectl get nodes` 报连接被拒绝或超时，应先确认 apiserver 静态 Pod 是否运行，再确认主机 iptables 规则是否被重放、端口映射是否生效，最后核对 kubeconfig 中的 server 地址与 `tls-server-name`。端口映射规则由 `ovs-provider.service` 在主机重启后重放，这一链路在第 5 章与第 13 章已有说明，Kubernetes 章节只需记住：凡是“集群内部正常、主机或本地访问异常”的现象，几乎都可以归结为映射层而非集群层。

### 17.8.3 一次完整的初始化排障演练

把上述方法组织成固定顺序，可以在面对任意初始化异常时快速收敛。第一步，确认节点底层状态：`systemctl is-active containerd kubelet`、`free -m`、`df -h / /var`，排除运行时停止、内存不足与磁盘写满三类“基础环境故障”。第二步，确认 kubelet 视角的本地事实：`crictl pods` 看沙箱列表、`journalctl -u kubelet -n 80 --no-pager` 看拉取与挂载错误，这一步不依赖 apiserver，因此在控制面完全不可用时仍然有效。第三步，确认静态 Pod 容器是否出现且处于运行态，结合对应容器的日志定位 etcd 或 apiserver 的启动参数、证书与端口问题。第四步，确认 apiserver 是否健康：`curl -k https://192.168.100.101:6443/healthz` 返回 ok 说明控制面入口可用，此时才轮到用 kubectl 查看 ConfigMap、事件与节点状态。第五步，按事件时间线回看：`kubectl get events -A --sort-by=.lastTimestamp | tail -40`，在 CNI 与工作负载层面找原因。整个过程遵循“越靠近节点的证据越可靠、越依赖 API 的证据越晚采集”的原则，避免在 apiserver 已故障时反复重试 kubectl 而浪费时间。

```bash
# 五步排障的最小命令集（在异常节点与 master 上分别执行）
systemctl is-active containerd kubelet; free -m; df -h / /var
crictl pods; journalctl -u kubelet -n 80 --no-pager
crictl ps -a | head -20; crictl logs <container-id> 2>&1 | tail -40
curl -sk https://192.168.100.101:6443/healthz; echo
kubectl get events -A --sort-by=.lastTimestamp | tail -40
```

## 17.9 主机侧收尾与运维脚本体系

`deploy-k8s-openstack.sh` 的第 9 步完成主机侧的可用性配置。它把 master 上的 `/usr/bin/kubectl` 复制到主机 `/usr/local/bin/kubectl`，把 `/root/.kube/config` 复制为主机 `/root/kubeconfig`，并在 `/etc/profile.d/k8s.sh` 与 `/root/.bashrc` 中写入 `KUBECONFIG=/root/kubeconfig`，使主机上的 kubectl 无须额外参数即可操作集群。随后通过 `fip-nat.sh` 建立五条端口映射：2223、2224、2225 分别对应三台虚拟机的 22 端口，16443 对应 master 的 6443，30080 对应 master 的 30080。Dashboard 安装脚本 `scripts/k8s/install-dashboard.sh` 在完成部署后也会调用 `fip-nat.sh` 添加 30443 的映射，CloudOps 部署时按 README 约定使用 30888。最后脚本在 master 上写入测试应用清单 `web-demo.yaml`（Deployment 两副本加 NodePort Service），等待两个 Pod Running 后用 `curl` 检查 30080 返回码，完成从“集群可用”到“应用可达”的闭环验证。

| 部署脚本步骤 | 对应脚本或命令 | 落地产物 |
|---|---|---|
| Step 4 生成 user-data | `deploy-k8s-openstack.sh` 内嵌生成 | `/root/k8s/userdata-k8s-*.yaml`、`common.sh` |
| Step 6 节点初始化 | `common.sh`（并行执行） | containerd 配置、kubeadm/kubelet/kubectl 1.30.14 |
| Step 7 控制面与 CNI | `master-init.sh` 逻辑 + `kubectl apply -f kube-flannel.yml` | `/etc/kubernetes/*`、`kube-flannel` 命名空间 |
| Step 8 工作节点加入 | `kubeadm token create --print-join-command` + `kubeadm join` | 三节点 Ready |
| Step 9 主机侧配置 | scp、`fip-nat.sh`、`web-demo.yaml` | `/root/kubeconfig`、端口映射、`web` 应用 |
| 附加组件 | `install-dashboard.sh`、`kubectl apply -f metrics-server.yaml` | Dashboard v2.7.0、metrics-server v0.7.1 |

表 17-6 部署脚本步骤与产物对照

日常运维中与本章内容最相关的命令集中在证书、令牌、节点与组件状态四类：`kubeadm certs check-expiration` 查看证书剩余有效期；`kubeadm token create --print-join-command` 生成新令牌以扩容节点；`kubectl get nodes -o wide` 与 `kubectl describe node <name>` 查看节点条件与资源；`kubectl -n kube-system logs <静态 Pod 名>` 或节点上的 `journalctl -u kubelet` 定位组件异常；`kubeadm reset --cri-socket unix:///run/containerd/containerd.sock` 用于清洗失败节点以便重新加入。需要提醒的是，`kubeadm reset` 会移除本机上的控制面配置与部分网络规则，但不会自动清理所有 CNI 残留配置与 etcd 数据目录，在生产或复用环境的操作前应确认备份与影响范围，实验环境则可结合 OpenStack 快照（如项目环境中的云主机镜像）快速回滚。

主机重启后的恢复链路也应纳入这一体系的日常检查。主机重启时，Nova 依据 `resume_guests_state_on_host_boot = True` 自动拉起三台虚拟机，虚拟机内 `containerd` 与 `kubelet` 均为开机自启，kubelet 启动后从 `/etc/kubernetes/manifests/` 拉起控制面静态 Pod，apiserver、etcd 就绪后 kubelet 重新注册节点，Flannel 与 kube-proxy 按持久化配置恢复数据面规则。因此重启后只需在主机上执行 `kubectl get nodes` 等待三节点 Ready，并用 `curl http://192.168.43.5:30080/` 验证 NodePort 映射，即可确认整条链路恢复；若节点长时间 NotReady，应登录虚拟机检查 `systemctl status kubelet containerd` 与 `cloud-init` 注入的 sysctl 是否仍在生效，而不是首先怀疑控制面。端口映射方面，`ovs-provider.service` 负责重放 `/etc/openstack-fip-nat.rules` 中的规则，它属于 OpenStack 层的开机依赖，若重启后主机侧 kubectl 或 NodePort 不通而集群内互访正常，应优先检查该服务是否完成重放。

## 本章小结

本章沿着项目的部署脚本完整走了一遍 kubeadm 集群的构建路径。前置条件方面，关闭 swap、加载 overlay 与 br_netfilter、开启 IP 转发与网桥 netfilter、配置可用的 hosts 与 DNS、提供正确的容器运行时配置，是节点能够加入并保持 Ready 的基础。节点初始化脚本把 DNS、软件源、containerd 改造、软件包安装与版本锁定串成六个可观测阶段，其中 containerd 2.2.1 的 version 3 配置字段差异是必须正视的工程细节。`kubeadm init` 是一次由证书到控制面、再到附加组件的自举过程，理解各阶段产物有助于在超时时快速定位；`--cri-socket`、`--image-repository`、`--pod-network-cidr` 与 `--apiserver-advertise-address` 四个参数直接决定了集群的运行时接入、镜像来源与两个网段。kubelet 通过 `/etc/kubernetes/manifests` 承载静态 Pod，通过 TLS 引导与 `rotateCertificates` 维护节点身份；kubeconfig 的集群—用户—上下文结构，以及端口映射场景下的 `tls-server-name` 调整，是远程访问集群的关键。CNI 是 kubeadm 之外的必装项，Flannel 安装的先后次序与参数一致性决定了节点何时真正可用。最后，本章把验证清单与常见故障的处置路径固化为可复用的排障手册，为后续章节讨论工作负载、Service 与网络数据面奠定了环境认知基础。

## 思考与实践

1. 在三台节点上分别执行 `sysctl net.ipv4.ip_forward net.bridge.bridge-nf-call-iptables` 与 `lsmod | grep -E "overlay|br_netfilter"`，说明每一项取值对 Pod 网络与 Service 转发的作用；若其中一项为 0，预测会出现什么故障现象。
2. 阅读 `scripts/k8s/common.sh` 与 `scripts/k8s/fix-containerd.sh`，指出两者在 containerd 2.2.1 配置上处理的字段差异，并写出在 `fix-containerd.sh` 执行前后分别用 `crictl pull` 拉取 `docker.io/flannel/flannel:v0.25.5` 的预期结果。
3. 在 master 上执行 `kubectl -n kube-system get pod kube-apiserver-k8s-master -o yaml` 与 `kubectl -n kube-system get pod etcd-k8s-master -o yaml`，列出三到五个关键启动参数，并说明其中哪一项来自 `kubeadm init --pod-network-cidr`、哪一项来自 `--apiserver-advertise-address`。
4. 模拟一次失败的节点加入：在 worker1 上使用过期令牌或错误的 CA 哈希执行 `kubeadm join`，记录报错信息；随后从 master 重新生成命令并完成加入，比较前后 `kubectl get nodes` 的变化。
5. 解释为什么 `admin.conf` 可以直接获得集群管理员权限，以及为什么在 kubeconfig 中增加 `tls-server-name` 能解决端口映射后的证书校验问题；若要禁止使用 `admin.conf` 而改用最小权限账号访问，你会如何设计 ServiceAccount 与 RBAC 绑定。
6. 以本项目环境为基础，写一份“新增一台 worker 节点”的操作清单：包括在 OpenStack 创建虚拟机时的参数（flavor、镜像、固定 IP、user-data）、节点加入命令、验证步骤以及失败回滚方式。