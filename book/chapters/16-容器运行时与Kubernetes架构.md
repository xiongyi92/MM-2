# 第 16 章 容器运行时与 Kubernetes 架构

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

在私有云平台的分层架构中，OpenStack 提供的是虚拟机粒度的资源抽象，Kubernetes 在其之上提供的是以容器为粒度的编排能力。本书所依托的实验平台在单机 OpenStack Antelope 之上，通过 kubeadm 部署了 Kubernetes v1.30.14 集群，节点容器运行时为 containerd 2.2.1，Pod 网络由 Flannel v0.25.5 的 VXLAN 后端承载。要理解这个集群为何能够持续把实际状态拉向期望状态、为何某个 Pod 会停留在 Pending、为何修改一个镜像版本会引发一串对象变更，必须回到三类基础知识：容器隔离的内核机制、镜像的分层存储与 OCI 规范、控制面与节点组件之间的职责划分和声明式 API 协作范式。

本章的学习目标包括：（1）说明 namespace 与 cgroup 各自解决什么问题，以及运行时如何把二者组合成“容器”；（2）描述 OCI 镜像规范与运行时规范的关系，解释镜像层、overlayfs 与容器可写层的工作方式；（3）结合本项目 `/etc/containerd/config.toml` 的配置要点，说明 containerd 2.2.1 作为 CRI 运行时在集群中的地位；（4）阐述 kube-apiserver、etcd、kube-scheduler、kube-controller-manager 与 kubelet、kube-proxy、CNI 插件之间的调用链；（5）理解声明式 API 的资源对象结构、乐观并发控制与 LIST/WATCH 机制；（6）建立集群高可用的基本概念，并能指出本实验环境在可用性上的现实边界。

**关键词**：namespace；cgroup；OCI 镜像规范；containerd；CRI；声明式 API；watch；控制面；etcd；高可用

## 16.1 容器隔离的技术基础：namespace 与 cgroup

容器并不是独立于操作系统之外的“轻量虚拟机”。从内核视角看，容器是若干普通进程，加上一组限制其可见范围与资源消耗的内核机制，再由用户态运行时给这些机制配上一份镜像文件系统。理解这一点，就能理解容器为何启动迅速、为何与宿主机共享内核，也能理解为何宿主机内核版本、cgroup 版本与内核模块加载状态会直接影响 Kubernetes 集群能否正常工作。

### 16.1.1 视图隔离：namespace

Linux namespace 把全局系统资源包装成每个进程各自可见的独立视图。容器运行时在创建容器时调用 `clone(2)` 配合 `CLONE_NEW*` 系列标志，或调用 `unshare(2)`、`setns(2)` 建立并进入这些命名空间。与容器关系最紧密的有六类。pid namespace 让容器内进程只能看到同一命名空间中的进程，容器内的 1 号进程对应宿主机上的某个普通进程，因此容器内对 1 号进程发送信号不会波及宿主机的 init 进程。mount namespace 隔离挂载表，运行时正是借助它构造以镜像内容为根的文件系统视图。network namespace 隔离网络协议栈，每个网络命名空间拥有独立的网卡、IP 地址、路由表、iptables 规则与端口空间，Pod 的 IP 地址本质上就是某个网络命名空间内网卡的地址。uts namespace 隔离主机名与域名，容纳容器内修改 hostname 的操作。ipc namespace 隔离 System V IPC 与 POSIX 消息队列。user namespace 隔离用户与组 ID 的映射关系，可在缺少特权的情况下实现一定程度的权限隔离。此外还有 cgroup namespace（隐藏宿主机 cgroup 路径）与 time namespace（Linux 5.6 引入，隔离时钟偏移）。

在 Kubernetes 的 Pod 抽象中，namespace 的组织方式颇具特点：同一个 Pod 内的多个容器共享同一个 network namespace、ipc namespace 与 uts namespace，而各自拥有独立的 pid 与 mount 命名空间。这一共享关系由一个称为 pause 的沙箱容器维持。kubelet 通过 CRI 接口请求运行时创建 Pod 沙箱时，运行时首先启动 pause 容器，由它创建并持有网络命名空间、承接 Pod 的 IP 地址配置，随后业务容器以加入的方式共享该网络命名空间。因此，Pod 内容器可以通过 `127.0.0.1` 互访、共享端口空间并共享 Pod 级别的卷，而 Pod 与 Pod 之间必须借助 CNI 插件打通各自独立的网络命名空间。本项目在 containerd 配置中把沙箱镜像固定为 `registry.aliyuncs.com/google_containers/pause:3.9`，原因正是该镜像需要从国内可达的镜像仓库拉取，而默认的 `registry.k8s.io/pause` 在当前网络条件下不可达。

### 16.1.2 资源限制：cgroup

namespace 只决定“看得见什么”，不决定“用得了多少”。cgroup（control group，控制组）以层次树的形式组织进程，并在树的节点上挂载控制器来计量与限制资源。cpu 控制器负责带宽分配与配额，配合 CFS 调度器实现 requests 对应的 shares 与 limits 对应的 quota；cpuset 控制器负责 CPU 核绑定；memory 控制器限制内存用量并在超限时触发 OOM Killer；io 控制器限制块设备吞吐；pids 控制器限制进程数量，用于抑制 fork 炸弹；hugetlb、rdma 等控制器面向特定资源。Linux 内核提供两代接口：cgroup v1 的各控制器独立挂载、语义不统一；cgroup v2 采用单一统一层次树，挂载于 `/sys/fs/cgroup`，语义更一致，并支持线程粒度的控制与 PSI 压力指标。

本项目三台节点的操作系统为 Ubuntu 24.04.5 LTS，默认启用 cgroup v2；Kubernetes v1.30.14 对 cgroup v2 提供稳定支持，kubelet 通过 `cpu.max`、`memory.max`、`pids.max` 等接口文件落实 Pod 的 requests 与 limits。在节点上执行 `mount | grep cgroup` 或查看 `/proc/self/cgroup` 是确认当前 cgroup 版本的直接方法。cgroup v1 在较新的 Kubernetes 版本中已进入维护模式，新环境应默认按 v2 规划，扩展建议是在集群扩容时统一节点内核与 cgroup 版本，避免混合环境带来行为差异。

### 16.1.3 cgroup 驱动必须前后一致

kubelet 与容器运行时各自都需要选择 cgroup 驱动。cgroupfs 模式直接操作 cgroup 文件系统；systemd 模式把每个 Pod 抽象为 systemd 的 scope 单元，例如 kubepods-burstable.slice 之下的 `cri-containerd-<容器ID>.scope`，由 systemd 统一管理 cgroup 的生命周期。kubeadm 部署的 kubelet 默认使用 systemd 驱动。若 containerd 仍停留在 cgroupfs，则同一个 Pod 下的容器进程会被登记在两套不同的层次中，表现为节点资源统计失真、Pod 无法启动或 kubelet 反复重启。

本项目的节点初始化脚本显式把 `SystemdCgroup = false` 替换为 `SystemdCgroup = true`，正是为了消除这种不一致。排查此类问题时，可对照 `/var/lib/kubelet/config.yaml` 中的 `cgroupDriver` 字段与 `/etc/containerd/config.toml` 中的 `SystemdCgroup` 取值，并检索 kubelet 日志中是否出现与 cgroup 管理相关的错误。两者一致是节点进入 Ready 状态的前提条件之一，这一点在 Ubuntu 24.04 自带的 containerd 2.x 上尤其需要注意，因为其默认生成的配置与 kubeadm 的默认约定并不完全对齐。

### 16.1.4 其余隔离与加固手段

除 namespace 与 cgroup 之外，容器运行时还通过 capability 白名单收敛容器内 root 的权限，默认丢弃除少量必要能力之外的全部 capability；通过 seccomp 过滤系统调用集合；通过 AppArmor 或 SELinux 施加强制访问控制；通过只读根文件系统、禁止提权标志等手段缩小攻击面。这些手段共同构成容器安全基线，Kubernetes 通过在 Pod 的 `securityContext` 中声明相关字段，把需求经 kubelet 与 CRI 传递给运行时执行。第 25 章将在集群安全与运维实践的语境下继续讨论这些配置的组合方式。

| 隔离维度 | 内核机制 / 技术 | Kubernetes 中的载体 | 典型观察命令 |
|---|---|---|---|
| 进程视图 | pid namespace | 容器内 PID 1、各容器独立 | `crictl inspect <id>` 查看 pid |
| 挂载视图 | mount namespace + overlayfs | 容器根文件系统 | `ls /proc/<pid>/mountinfo` |
| 网络视图 | network namespace | Pod 沙箱、Pod IP | `ip netns`、`crictl inspect` |
| 主机名与 IPC | uts、ipc namespace | Pod 内容器共享 | `hostname`、`ipcs` |
| CPU / 内存 / 进程数 | cgroup v2 控制器 | Pod 与容器的 requests/limits | `systemd-cgls`、`/sys/fs/cgroup` |
| 权限与系统调用 | capability、seccomp、LSM | Pod `securityContext` | `crictl inspect` 中 security 字段 |

表 16-1 容器隔离机制与 Kubernetes 中的对应关系

### 16.1.5 在节点上观察隔离与限制

理论机制需要落到可观察的证据上。在 Ubuntu 24.04 节点上，`lsns` 可以列出系统中全部命名空间及其进程数，`nsenter -t <pid> -n` 可以进入某个容器的网络命名空间查看其网卡与路由（这正是 `crictl exec` 不便使用时的替代手段）。对于 cgroup，`systemd-cgls` 会按 systemd 层次展示 `kubepods.slice` 及其子 slice，配合 `systemd-cgtop` 可以实时看到各 slice 的 CPU 与内存消耗；直接读取 `/sys/fs/cgroup/kubepods.slice/.../cpu.max`、`memory.max` 也能验证 Pod 的 limits 是否已落实。`crictl inspect` 的输出中包含 pid、rootfs 挂载、security 字段（capabilities、seccomp 配置）与环境变量，是核对某个容器“到底被赋予了什么”的最直接依据。理解这些命令还有一个收益：当 Pod 内进程异常、需要确认它是否被 OOM Killer 终止时，可以在 `dmesg` 中检索 `Memory cgroup out of memory`，再对照该 Pod 的 `limits.memory` 与 `status.containerStatuses[].lastState.terminated.reason`，这一排障路径将在第 18 章反复使用。

## 16.2 镜像分层、OCI 规范与运行时调用链

### 16.2.1 OCI 规范体系

在 OCI（Open Container Initiative，开放容器倡议）成立之前，容器镜像与运行时的格式由单一厂商主导。OCI 把这一领域拆成三个相互独立的规范：image-spec 定义镜像的静态格式，包括 manifest、image config 与层文件系统；runtime-spec 定义运行时的配置与生命周期，即一个 bundle 目录下的 `config.json` 描述如何创建容器，以及 create、start、kill、delete 等状态转换；distribution-spec 定义镜像仓库的 API。runc 是 runtime-spec 的参考实现，containerd 则是位于 CRI 与 runc 之间的运行时管理器。

一个镜像由 manifest、config 与若干层组成。manifest 是一个 JSON 文档，包含指向 config 的 descriptor、按顺序排列的层 descriptor 以及可选的注解；每个 descriptor 由媒体类型、大小与内容摘要（digest）构成。image config 记录了容器启动所需的默认配置，如环境变量、入口命令与参数、工作目录、暴露端口、用户，以及关键的 `rootfs.diff_ids` 字段，即每个层解压后内容 tar 包的摘要。层文件本身是压缩后的 tar 包，按从底到顶的顺序堆叠，上层文件覆盖下层同名文件。因为每一层都用内容摘要标识，相同的层在不同镜像、不同节点之间可以完全复用，这一内容寻址设计正是镜像分发可以做到增量拉取与本地缓存命中的原因。

镜像引用遵循标准化的解析规则。以本项目测试应用使用的 `nginx:alpine` 为例，它会被解析为 `docker.io/library/nginx:alpine`，即默认仓库 `docker.io`、官方镜像默认命名空间 `library`、默认标签 `latest`；平台清单中显式写出的 `docker.io/library/python:3.12-slim` 则是完整形式。标签指向的 manifest 可以在仓库中被重新推送覆盖，而摘要一旦固定便不可更改，因此在生产环境建议在清单中以摘要引用关键镜像，保证可重现部署。镜像的构建方式同样影响运行效率：把不常变化的依赖安装放在下层、把频繁变化的业务代码放在上层，可以最大化层缓存命中；减少层数与体积既缩短拉取时间，也降低节点磁盘压力。本书实验环境未部署私有镜像仓库，镜像来源包括阿里云容器镜像服务、docker.io 加速端点与官方仓库的代理下载，这在上手阶段足够，但若要把平台推广到无法访问公网的隔离环境，扩展建议是先搭建内网仓库，再把全部清单中的镜像引用改为内网地址。

### 16.2.2 镜像拉取与存储

镜像拉取过程由 CRI 运行时的镜像服务完成，其底层与 distribution-spec 定义的仓库 API 交互：先向 `/v2/` 探测仓库能力，再按引用请求 manifest，若得到的是 manifest list（多架构索引），则按节点平台选择 `linux/amd64` 对应的 manifest，随后并行拉取缺失的 config 与层 blob，逐层校验摘要，解压后写入快照器。本地存储位于 `/var/lib/containerd/io.containerd.snapshotter.v1.overlayfs`，层内容不可变，同一层只存一份。

overlayfs 用 lowerdir、upperdir、workdir 三个目录构造联合挂载，lowerdir 是一组只读层，upperdir 是容器的可写层，merged 目录是容器看到的最终根文件系统。当容器修改 lowerdir 中的文件时，overlayfs 触发写时复制（copy-up），把文件复制到 upperdir 后再修改；删除 lowerdir 中的文件则在 upperdir 中写入白化文件（whiteout）标记。这一机制有两个重要的工程后果：其一，容器的可写层随容器生命周期而生灭，容器重建后写入的应用数据即丢失，因此有状态数据必须落到 Kubernetes 卷或外部存储；其二，可写层在宿主机磁盘上的空间消耗由解压后的内容决定，大量镜像与频繁重建容器时需要关注 `/var/lib/containerd` 的容量，本项目节点磁盘仅 20 GB，更应以精简基础镜像为主。

### 16.2.3 从 kubelet 到进程：CRI 调用链

kubelet 不直接调用 runc，而是通过容器运行时接口 CRI（Container Runtime Interface）以 gRPC 与运行时通信，默认套接字为 `unix:///run/containerd/containerd.sock`。project 的 `master-init.sh` 与 `deploy-k8s-openstack.sh` 在调用 kubeadm 时都显式传入了 `--cri-socket unix:///run/containerd/containerd.sock`，正是为了让 kubeadm 在探测与生成 kubelet 配置时明确选择 containerd 而非其他运行时。

调用链自下而上为：kubelet 读取 Pod 清单（来自 apiserver，或来自本机静态 Pod 目录），经由 CRI 的 RuntimeService 与 ImageService 请求创建 Pod 沙箱、拉取镜像、创建并启动容器；containerd 的 cri 插件接收请求后，通过 snapshotter 准备根文件系统，调用 shim（`containerd-shim-runc-v2`）拉起容器进程；shim 再调用 runc 完成命名空间建立、cgroup 配置与根文件系统切换，runc 随容器启动结束而退出，shim 则继续驻留，负责转发标准输入输出、上报退出码并在 containerd 重启时保持容器存活。这种分层设计的价值在于把“容器进程的生命周期”与“运行时守护进程的生命周期”解耦。

```text
kubelet ──CRI gRPC──> containerd (cri plugin)
                         │  ImageService: 拉取/解压镜像层
                         │  RuntimeService: 创建 Pod 沙箱、容器、exec、port-forward
                         ▼
                  containerd-shim-runc-v2 ──> runc ──(clone/unshare + cgroup + overlayfs)──> 容器进程
                         ▲
                  退出码 / stdio / 日志转发（containerd 重启不终止容器）
```

图 16-1 kubelet 经由 CRI、containerd、shim 到 runc 的容器创建调用链

需要注意的是，containerd 内部以命名空间隔离对象视图：CRI 使用的命名空间是 `k8s.io`，而命令行工具 `ctr` 默认命名空间是 `default`，因此直接执行 `ctr images ls` 看不到 Kubernetes 的镜像，必须附加 `-n k8s.io`；`crictl` 走 CRI 接口，所见即 kubelet 所见，是排查节点容器问题的首选工具。两者的差异在本项目的踩坑记录中有明确记载：`ctr` 的镜像解析配置与 CRI 的镜像解析配置相互独立，验证镜像加速是否生效应以 `crictl pull` 为准。

```bash
# 节点上（k8s-master / worker）以 CRI 视角检查运行中的沙箱与容器
crictl pods                                  # 查看 Pod 沙箱
crictl ps                                    # 查看容器（含 kube-system 的静态 Pod 容器）
crictl images | grep -E "pause|flannel|coredns"
crictl pull docker.io/flannel/flannel:v0.25.5   # 以 CRI 路径验证镜像加速是否生效
crictl inspect <container-id> | grep -E '"pid"|"logPath"'

# 以 containerd 原生视角查看（注意命名空间必须是 k8s.io）
ctr -n k8s.io images ls | head
ctr -n k8s.io snapshots ls | head
```

镜像的日常管理同样绕不开上述调用链。在离线或受限网络环境中，可以在一台可联网的机器上 `docker pull` 或 `crictl pull` 目标镜像，再用 `ctr -n k8s.io images export` 导出为 tar 包，拷贝到节点后 `ctr -n k8s.io images import` 导入，从而绕开仓库访问；由于 Kubernetes 在创建容器时会检查本地镜像并与 `imagePullPolicy` 比较，导入后的镜像可以被直接使用。查看某个镜像的分层结构可以借助 `ctr -n k8s.io images ls` 观察目标摘要，`crictl inspecti` 查看详情；删除不再使用的镜像用 `crictl rmi`，但需注意正在被 Pod 引用的镜像删除后仍会被已运行容器持有，直到容器被重建。清理无用的悬空层与快照时，应通过 `ctr -n k8s.io snapshots prune` 等命令并谨慎评估，避免误删正在使用的层导致容器无法重启。对于大镜像的拉取超时问题，`imagePullPolicy`、节点磁盘剩余空间与镜像仓库可达性是需要依次排除的三项因素；本项目节点磁盘为 20 GB，操作系统与运行时本身已占用可观空间，因此测试应用刻意选用 `nginx:alpine` 这类小体积镜像。

## 16.3 containerd 2.2.1 的配置要点与 2.x 差异

本项目节点运行 Ubuntu 24.04.5 LTS，其软件仓库提供的 containerd 版本为 2.2.1，而非多数教材示例中使用的 1.7 系列。版本跃迁带来的直接变化是配置文件的 schema 版本：containerd 2.x 执行 `containerd config default` 生成的是 `version = 3` 格式，原先在 1.x 中使用的 `[plugins."io.containerd.grpc.v1.cri"]` 插件路径被拆分为镜像服务插件 `io.containerd.cri.v1.images` 与运行时插件 `io.containerd.cri.v1.runtime`，沙箱镜像字段也不再叫 `sandbox_image`，而位于 `pinned_images` 之下、字段名为 `sandbox`。如果沿用 1.x 的正则脚本去替换，替换会静默失效，集群启动时沙箱镜像仍指向不可达的默认仓库，Pod 将停留在 `ContainerCreating`。

| 配置项 | containerd 1.x 写法 | containerd 2.2.1（version 3）写法 | 本项目处理方式 |
|---|---|---|---|
| CRI 插件根路径 | `plugins."io.containerd.grpc.v1.cri"` | `plugins.'io.containerd.cri.v1.images'` 与 `...runtime` | 由 `containerd config default` 生成 |
| 沙箱镜像 | `sandbox_image = "..."` | `pinned_images.sandbox = '...'` | 改为 `registry.aliyuncs.com/google_containers/pause:3.9` |
| 仓库镜像加速 | `registry.mirrors."docker.io"` 内联 endpoint | `registry.config_path` + `/etc/containerd/certs.d/<host>/hosts.toml` | 单路径 `config_path = "/etc/containerd/certs.d"` |
| cgroup 驱动 | `SystemdCgroup = false` | `SystemdCgroup = true`（runc 选项下） | 脚本全局替换为 `true` |
| 配置文件版本 | `version = 2` | `version = 3` | 重新生成，不手工拼写 |

表 16-2 containerd 1.x 与 2.2.1 关键配置差异对照

`scripts/k8s/common.sh` 中保留的是第一版处理逻辑，它对 `sandbox_image`、`SystemdCgroup` 与 `registry.mirrors` 做字符串级替换；仓库随后补充了 `scripts/k8s/fix-containerd.sh` 作为 2.x 的修正脚本，将 `sandbox = '...'` 规范为阿里云 pause 镜像，移除失效的 mirrors 片段，并生成 `certs.d/docker.io/hosts.toml`。`scripts/deploy-k8s-openstack.sh` 内嵌的 `common.sh` 已经是合并后的版本，同时把 `config_path` 重写为单一目录。这一演进过程本身就是很有价值的工程经验：镜像拉取类故障必须先用 `crictl pull` 从 CRI 路径复现，再对照 `containerd config dump` 的实际生效配置定位，而不能仅凭 1.x 的文档推测字段。

```toml
# /etc/containerd/config.toml（节选，version 3）
version = 3

[plugins]
  [plugins.'io.containerd.cri.v1.images']
    snapshotter = 'overlayfs'
    [plugins.'io.containerd.cri.v1.images'.pinned_images]
      sandbox = 'registry.aliyuncs.com/google_containers/pause:3.9'
    [plugins.'io.containerd.cri.v1.images'.registry]
      # 注意：CRI 实测不识别冒号分隔的多路径，此处必须是单一目录
      config_path = "/etc/containerd/certs.d"

  [plugins.'io.containerd.cri.v1.runtime']
    [plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runc.options]
      SystemdCgroup = true
```

```toml
# /etc/containerd/certs.d/docker.io/hosts.toml
server = "https://registry-1.docker.io"

[host."https://docker.m.daocloud.io"]
  capabilities = ["pull", "resolve"]

[host."https://docker.1ms.run"]
  capabilities = ["pull", "resolve"]
```

`hosts.toml` 的语义是：以 `server` 作为基准仓库，按顺序尝试后续声明的镜像端点，`capabilities` 限定该端点允许的操作。对 `docker.io` 下的镜像（例如 Flannel 的 `flannel/flannel`、Flannel 插件镜像、`python:3.12-slim`），containerd 先访问加速端点，失败后再回退到基准仓库。项目在踩坑记录中特别注明：`ctr --hosts-dir` 与 CRI 的配置解析路径相互独立，前者验证通过不代表后者生效。对 kubeadm 拉取的控制面镜像（kube-apiserver、etcd、coredns 等），项目则通过 `--image-repository registry.aliyuncs.com/google_containers` 直接指向阿里云镜像仓库，绕开 docker.io 解析问题。

## 16.4 Kubernetes 控制面组件与职责

下图给出本项目集群的整体架构。控制面（master，192.168.100.101）运行 kube-apiserver、etcd、kube-scheduler 与 kube-controller-manager；两张工作节点（worker1 192.168.100.102、worker2 192.168.100.103）运行 kubelet、containerd、kube-proxy 与 Flannel。kubectl、Dashboard 以及部署在集群内的 CloudOps 平台均以 API 客户端身份访问 apiserver，所有组件围绕“watch 同一份状态”协作。

![图 16-2 Kubernetes 集群控制面与工作节点架构](../figures/fig-05-01-kubernetes-architecture.svg)

图 16-2 Kubernetes 集群控制面与工作节点架构

**kube-apiserver。** apiserver 是集群唯一允许读写 etcd 的组件，也是所有组件的交互枢纽。它以 REST 方式对外暴露资源，核心资源位于 `/api/v1`，具名 API 组位于 `/apis/<group>/<version>`，例如 Deployment 位于 `/apis/apps/v1/deployments`、metrics-server 注册的指标接口位于 `/apis/metrics.k8s.io/v1beta1`。每个请求进入 apiserver 后依次经过四个阶段：认证（客户端证书、ServiceAccount 持有者令牌、加入集群用的引导令牌等）、鉴权（RBAC、Node 授权器等，决定该主体是否对该资源执行该动作）、准入（先执行变更类准入插件改写对象，再执行校验类准入插件决定接受或拒绝，如默认资源配额、补充 ServiceAccount、执行 LimitRanger 默认值），最后才是校验与持久化。apiserver 本身无状态，客户端状态与集群元数据都保存在 etcd，因此它可以水平扩展，而本项目出于实验条件只部署了一个实例。聚合层（APIService）允许外部 API 服务器挂载到 apiserver 之下，本项目部署的 metrics-server 即以此方式提供资源指标，Dashboard 与 CloudOps 的 `kubectl top` 等价能力都依赖它。

**etcd。** etcd 是保存集群全部状态的分布式键值存储，采用 Raft 共识算法保证强一致。Kubernetes 对象在 etcd 中的键以 `/registry` 为前缀，按资源类型与命名空间组织，例如 `/registry/deployments/<ns>/<name>`。etcd 只保证“所写即所读”，本身不做业务语义校验，因此 etcd 数据损坏无法经 apiserver 修复，只能借助快照恢复。项目中 kubeadm 以静态 Pod 方式在 master 上运行单实例 etcd，属于典型的堆叠式（stacked）拓扑：etcd 与控制面组件同机部署，证书位于 `/etc/kubernetes/pki/etcd/`。Events 资源在 apiserver 层设有 TTL，默认约一小时，这也是本书第 22 章与 CloudOps 的 `k8s_event_history` 表要对事件持久化的根本原因。

**kube-scheduler。** 当用户创建 Deployment 后，由控制器生成的 Pod 对象中 `spec.nodeName` 为空，kube-scheduler 通过 watch 感知这类未调度 Pod，执行过滤（节点资源是否足够、端口是否冲突、污点能否容忍、亲和性是否满足）与打分（负载均衡、镜像本地性等）后，通过 Pod 的 binding 子资源把决策写回 apiserver。调度决策是纯状态计算，不直接命令节点；如果绑定失败，Pod 会被重新放回队列。项目中 CloudOps 平台通过 `nodeSelector: kubernetes.io/hostname: k8s-master` 与对 `node-role.kubernetes.io/control-plane` 污点的容忍，把自身固定调度到控制面节点，这是调度器读取 Pod 声明、结合节点污点做功的一次具体实践。

**kube-controller-manager。** 控制器管理器把大量独立的控制循环编译进同一进程，包括 Deployment、ReplicaSet、StatefulSet、DaemonSet、Job、CronJob、Node、Endpoint、EndpointSlice、Namespace、ServiceAccount、垃圾回收器等控制器。它同时承担集群 CIDR 的分配职责：kubeadm 在初始化时根据 `--pod-network-cidr=10.244.0.0/16` 为 kube-controller-manager 传入 `--cluster-cidr` 与 `--allocate-node-cidrs`，控制器随之把 10.244.0.0/16 切分为若干 /24 子网写入每个节点的 `spec.podCIDR`，Flannel 再据此配置本节点网络。集群未部署 cloud-controller-manager，因为实验环境的节点虽然运行在 OpenStack 虚拟机内，但 Kubernetes 侧并未对接 OpenStack 的负载均衡与存储接口；若需要在生产中实现 LoadBalancer 型 Service 或动态块存储，扩展建议是部署 OpenStack cloud-controller-manager 与对应的 Cinder CSI 驱动。

控制面组件之间以 TLS 保护的端口互联，熟悉这些端口对排障与网络安全加固都十分必要：kube-apiserver 的对外安全端口是 6443（本项目主机侧 16443 映射到该端口）；etcd 的客户端端口为 2379、对等端口为 2380；kube-scheduler 与 kube-controller-manager 分别以 10259 与 10257 提供安全的指标与健康检查端口；kubelet 的 API 端口是 10250。定位控制面问题时，先执行 `kubectl -n kube-system get pods` 确认四个静态 Pod 处于 Running，再用 `kubectl -n kube-system logs kube-apiserver-k8s-master --tail=100` 或 `crictl logs` 查看具体组件日志；若 apiserver 本身不可用导致 kubectl 无法连接，则应直接登录 master，用 `crictl ps` 与 `journalctl -u kubelet` 判断是静态 Pod 未能拉起还是证书、端口占用、etcd 连接等运行时故障。由于静态 Pod 由 kubelet 直接管理，其 YAML 位于 `/etc/kubernetes/manifests/`，修改该目录下的文件会被 kubelet 自动感知并重建对应 Pod，这一机制将在下一章与 kubeadm 初始化流程一起讨论。

## 16.5 节点组件与协作关系

**kubelet。** kubelet 是节点上的“节点代理”，以 systemd 服务形式运行，kubeadm 生成的配置位于 `/var/lib/kubelet/config.yaml`，其中记录了 cgroupDriver、集群 DNS 地址、认证方式、静态 Pod 目录等参数。kubelet 的职责包括：向 apiserver 注册 Node 对象并持续上报状态（节点状态通过 `kube-node-lease` 命名空间下的 Lease 对象心跳，默认每 10 秒续约，条件字段则按节点状态更新频率刷新）；watch 绑定到本节点的 Pod；经由 CRI 拉起沙箱与容器；挂载卷；执行存活探针与就绪探针；依据 cgroup 数据执行驱逐；运行 `/etc/kubernetes/manifests` 下的静态 Pod。kubelet 还内嵌 cAdvisor 采集节点与容器指标，经 `/metrics`、`/metrics/resource` 暴露，metrics-server 正是周期性抓取 kubelet 的 Summary API 才得到 `kubectl top` 的数据。节点是否 Ready 并非单一信号，而是 kubelet 上报的一组条件的综合结果：Ready 表示节点健康且可接收 Pod；MemoryPressure 表示节点内存不足，可能触发 Pod 驱逐；DiskPressure 表示镜像层或容器可写层所在文件系统空间或 inode 不足；PIDPressure 表示进程数接近上限。在 20 GB 磁盘的实验节点上，DiskPressure 是最可能出现的一项，它由 kubelet 的镜像垃圾回收阈值（imageGCHighThresholdPercent 等）与 evictionHard 信号共同决定，因此当节点显示 NotReady 且事件中出现与磁盘相关的信息时，应先检查 `/var/lib/containerd` 与 `/var/lib/kubelet` 的占用，再清理悬空镜像或扩容磁盘，而不是急于重启 kubelet。

**kube-proxy。** kube-proxy 以 DaemonSet 形式运行在 `kube-system`，每个节点一个实例，以 hostNetwork + privileged 模式运行。它 watch Service 与 EndpointSlice 的变化，在节点上维护 iptables 或 IPVS 规则，把发往 ClusterIP 的流量 DNAT 到后端 Pod。kube-proxy 不转发数据包，只编程数据面，这一点在第 19 章会结合 Service 类型与 iptables 链结构详细展开。

**CNI 插件与集群 DNS。** 节点上还需部署网络插件，本项目为 `kube-flannel` 命名空间下的 DaemonSet，每节点一个 Flannel Pod，负责为 Pod 分配 IP 并打通跨节点通信（第 20 章）。CoreDNS 以 Deployment 形式在 `kube-system` 运行两个副本，持有固定 ClusterIP `10.96.0.10`，为集群内 Service 与 Pod 提供域名解析（第 19 章）。这两类组件都不是控制面的一部分，但缺少任何一个，业务 Pod 都会处于无法通信或无法解析域名的状态。

| 组件 | 运行形态 | 所在节点 | 本集群中的标识 | 核心职责 |
|---|---|---|---|---|
| kube-apiserver | 静态 Pod | k8s-master | `kube-system/kube-apiserver-k8s-master` | 唯一 API 入口与状态网关 |
| etcd | 静态 Pod | k8s-master | `kube-system/etcd-k8s-master` | 持久化集群状态（Raft） |
| kube-scheduler | 静态 Pod | k8s-master | `kube-system/kube-scheduler-k8s-master` | 为新 Pod 选择节点 |
| kube-controller-manager | 静态 Pod | k8s-master | `kube-system/kube-controller-manager-...` | 各类控制器循环、节点 CIDR 分配 |
| kubelet | systemd 服务 | 三节点 | 无 Pod 标识 | 节点代理、Pod 生命周期执行者 |
| kube-proxy | DaemonSet | 三节点 | `kube-system/kube-proxy-*` | Service 数据面规则 |
| Flannel | DaemonSet | 三节点 | `kube-flannel/kube-flannel-ds-*` | CNI 与 Pod 跨节点网络 |
| CoreDNS | Deployment | 调度到可用节点 | `kube-system/coredns-*`（2 副本） | 集群内域名解析 |

表 16-3 集群组件清单与运行形态

集群的命名空间划分体现了“系统与业务分离”的治理思路。`kube-system` 存放控制面与集群级系统组件；`kube-public` 仅含一个供客户端引导读取的 `cluster-info` ConfigMap，所有用户可读；`kube-node-lease` 存放每个节点的 Lease 心跳对象，用于把高频心跳与低频状态更新分离，减轻 apiserver 与 etcd 的写入压力；`default` 是未指定命名空间时的落点，本项目的测试应用 `web` 即部署于此；`kube-flannel`、`kubernetes-dashboard` 是附加组件各自创建的命名空间；`cloudops` 由平台清单 `platform/k8s/platform.yaml` 声明创建，承载 CloudOps 云管平台。命名空间不仅是名称作用域，也是配额（ResourceQuota）、默认限制（LimitRange）与网络策略的作用范围，这一点决定了生产环境应按业务线或项目划分命名空间，而不是把所有应用堆放在 default 中。CloudOps 的多租户项目空间在第 46 章将进一步说明其如何借助命名空间与 ResourceQuota 把云管平台的租户模型映射到集群资源上。

## 16.6 声明式 API 与 watch 机制

### 16.6.1 资源对象与期望状态

Kubernetes 采用声明式 API：用户提交的是“期望状态”，而不是“执行步骤”。每个资源对象都是结构化的 JSON/YAML，由四个顶层字段构成：`apiVersion` 与 `kind` 指明对象的类型和所属 API 组版本；`metadata` 记录名称、命名空间、标签、注解、所有者引用、finalizer，以及 apiserver 维护的 `uid`、`resourceVersion`、`generation`、`creationTimestamp`、`managedFields`；`spec` 是用户书写的期望状态；`status` 由控制器或 kubelet 回写，表示观测到的实际状态。系统的工作方式可以概括为一个不断重复的调谐循环：控制器比较 `spec` 与 `status`（或下游对象的实际状态），向 apiserver 提交变更，直到二者一致。`generation` 在 `spec` 变化时递增，`observedGeneration` 由控制器在完成一次调谐后回写，两者相等意味着控制器已处理过最新规格。

这一模型带来了幂等与自愈：Pod 被误删后，ReplicaSet 控制器发现副本不足，会立即补建；节点失联后，Node 控制器把节点标记为 NotReady 并打上污点，相关 Pod 被驱逐并在其他节点重建。它也带来了操作方式的改变：运维不再写“依次执行 A、B、C”的脚本，而是持续修改并应用声明文件。CloudOps 的部署与升级流水线在第 40 章会看到，其“应用—等待就绪—回滚”的流程正是对声明式语义的封装。

### 16.6.2 一次写请求的完整链路

```text
kubectl apply / CloudOps POST
        │  HTTPS + 客户端证书或 Bearer Token
        ▼
┌──────────────────────── kube-apiserver ────────────────────────┐
│ 1 认证 AuthN ──> 2 鉴权 AuthZ(RBAC/Node) ──> 3 准入 Admission   │
│                                        变异(Mutating) → 校验(Validating)│
│ 4  Schema 校验与默认值填充                                     │
│ 5  持久化 etcd（乐观并发：resourceVersion 不匹配返回 409）       │
└───────────────────────────────┬────────────────────────────────┘
                                │  生成 watch 事件（ADDED/MODIFIED/DELETED）
        ┌───────────────────────┼────────────────────────┐
        ▼                       ▼                        ▼
 kube-controller-manager    kube-scheduler            kubelet / kube-proxy
 创建 ReplicaSet、Pod       绑定 nodeName              拉起容器 / 更新转发规则
        │                       │                        │
        └─────────── 回写 status，进入下一轮调谐 ◄────────┘
```

图 16-3 声明式 API 的写请求处理与事件分发链路

图中每一环节都可以在排障时被观察到：认证失败返回 401，鉴权失败返回 403，准入拒绝会在错误消息中给出插件名，乐观并发冲突返回 409，而对象被接受之后的“不一致”往往源于控制器或节点组件未能完成调谐，需要查看 Events、组件日志与对象 `status`。

### 16.6.3 LIST/WATCH 与乐观并发

Kubernetes 所有组件之间的状态同步都依赖 LIST 与 WATCH 两种操作。客户端先以 LIST 获取某类资源的全量快照并记下 `resourceVersion`，随后携带该值发起 `?watch=1` 的长连接请求；apiserver 以 HTTP 分块编码持续推送增量事件，事件类型包括 ADDED、MODIFIED、DELETED 与 BOOKMARK。`resourceVersion` 是 etcd 修改序号上的全局偏序，客户端据此判断事件是否连续，并在连接中断后从上次的版本继续 watch。若客户端持有的版本过旧已被压缩清理，apiserver 返回 410 Gone，客户端必须重新 LIST 再恢复 watch。

在 Kubernetes 自身实现中，这套模式被封装为 Reflector、DeltaFIFO 与 Informer 组成的共享缓存：同一进程内多个控制器共享一份本地缓存，减少对 apiserver 的压力。理解这一点有助于正确看待一致性：watch 通道保证的是最终一致，控制器幂等重试可以容忍事件重复与乱序。CloudOps 的定位不同，它是对外的管理平台而非集群内控制器，因此其 `k8s_client.py` 采用周期性 REST 轮询而非长连接 watch：例如采样线程每 30 秒拉取一次 `/api/v1/events` 聚合写入 `k8s_event_history`，Dashboard 页面按需发起一次 GET。两种模式各有代价与收益：轮询实现简单、无状态、跨重启无恢复成本，代价是秒级时效与更高的 apiserver 请求量；在中小规模集群与低频率管理操作场景下，这一取舍是合理的。扩展建议是当管理对象规模上升后，为平台后端引入 watch 或间隔自适应刷新，以降低高峰期 apiserver 的并发压力。

```bash
# 1) 取全量并记录 resourceVersion，再以 watch 方式观察增量事件（需替换占位令牌）
TOKEN="<serviceaccount-token>"
RV=$(curl -sk -H "Authorization: Bearer $TOKEN" \
  https://192.168.100.101:6443/api/v1/namespaces/default/pods \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["metadata"]["resourceVersion"])')
curl -skN -H "Authorization: Bearer $TOKEN" \
  "https://192.168.100.101:6443/api/v1/namespaces/default/pods?watch=1&resourceVersion=$RV"

# 2) 观察某个对象被写入后的 generation 变化与 status 回写
kubectl -n cloudops get deploy cloudops-platform -o jsonpath='{.metadata.generation} {.status.observedGeneration}{"\n"}'
kubectl -n cloudops get deploy cloudops-platform -o jsonpath='{.status.unavailableReplicas}{"\n"}'

# 3) 在集群内查询当前注册的聚合 API（metrics-server 提供 v1beta1.metrics.k8s.io）
kubectl get apiservice v1beta1.metrics.k8s.io -o wide
```

### 16.6.4 标签、注解与 Server-Side Apply 的边界

`metadata.labels` 是供选择器匹配的结构化键值对，`metadata.annotations` 用于存放不参与选择、不要求索引的附加信息，二者在控制器过滤与声明式对象所有权中都扮演关键角色。`kubectl apply` 通过比较用户声明、上次应用记录（`last-applied-configuration` 注解）与集群现状计算补丁；而 server-side apply 把字段归属记录到 `managedFields`，由 apiserver 完成合并，适合多控制器共同维护同一对象字段。CloudOps 后端的实现选择了第三条路径：`k8s_client._patch` 发送 `application/strategic-merge-patch+json` 补丁，`k8s_ext.apply_object` 则先 GET，存在则 PUT 整体替换、不存在则 POST 创建，以有限的语义模拟 apply。这一取舍使得平台不依赖 kubectl 二进制，但在多字段并发修改时需要由平台自身保证不覆盖他人字段，工程上应尽量用最少字段的补丁代替整对象替换。

对象的生命周期还受到两个字段的约束：`metadata.ownerReferences` 与 `metadata.finalizers`。所有者引用把子对象与父对象关联起来，垃圾回收控制器据此实施级联删除——删除 Deployment 时其 ReplicaSet 与 Pod 随之清理，具体是后台删除、前台删除还是仅删除父对象保留子对象，由删除请求的传播策略决定；这也解释了为什么单独删除一个由 ReplicaSet 管理的 Pod 后，该 Pod 会被重新创建。finalizer 则是一个“删除闸门”：带有 finalizer 的对象在收到删除请求时只会被写入 `deletionTimestamp`，只有当各控制器的清理逻辑完成并把对应条目从 finalizer 列表中移除后，对象才会真正消失。这一机制在排查“命名空间长期处于 Terminating”“PVC 删除后卡住”等故障时尤为关键，此时对象描述中的 Events 通常会直接指出是哪个控制器、哪条 finalizer 阻塞了删除。

```bash
# 观察对象的所有者关系与 finalizer（以 cloudops 命名空间为例）
kubectl -n cloudops get deploy,rs,pod -o wide
kubectl -n cloudops get pod -l app=cloudops-platform -o jsonpath='{.items[0].metadata.ownerReferences}{"\n"}'
kubectl -n cloudops get deploy cloudops-platform -o jsonpath='{.metadata.annotations}{"\n"}'

# 删除一个由 ReplicaSet 管理的 Pod，观察其被立即重建（自愈）
POD=$(kubectl -n default get pod -l app=web -o jsonpath='{.items[0].metadata.name}')
kubectl -n default delete pod "$POD"
kubectl -n default get pod -l app=web -o wide --watch
```

## 16.7 集群高可用的基本概念与本环境的边界

高可用首先要区分“哪些组件会丢状态”。etcd 是唯一持有状态的关键组件，其一致性依赖 Raft 多数派：一个 N 节点的 etcd 集群可以容忍 ⌊(N-1)/2⌋ 个节点故障，因此规模通常取奇数，三节点容忍一个故障，五节点容忍两个。生产环境的控制面高可原则在此基础上展开：三台或更多控制面主机，每台运行 apiserver、scheduler、controller-manager 与 etcd（堆叠式），或在外部独立部署三节点 etcd（外部 etcd 模式）；前端通过 keepalived 虚拟 IP、HAProxy 或 kube-vip 提供统一的 `--control-plane-endpoint` 接入点，kubeadm 以该端点生成证书 SAN 与 kubeconfig；scheduler 与 controller-manager 通过选主机制保证同一时刻只有一实例工作，其余待命。kubeadm 提供了 `--control-plane-endpoint` 与 `--upload-certs` 参数来支撑多控制面部署，本项目未启用这两项，`--apiserver-advertise-address` 直接指向 master 的 192.168.100.101。

需要特别说明的是“节点或控制面故障时集群会怎样”。若 kubelet 与 apiserver 失联，kubelet 进入独立（Standalone）模式，已运行的容器与静态 Pod 不会被停止，节点上的服务继续承载流量；但调度器无法获知节点状态，新的 Pod 不会被调度到该节点，控制器可能在其他节点重建 Pod。控制面不可用时，已配置好的 kube-proxy iptables 规则仍在节点上生效，已建立的连接不受影响，受影响的是“变更类操作”——扩缩容、滚动更新、创建 Service 都会失败。

本实验环境在可用性上有明确边界：单台物理主机、单台 master、无负载均衡虚拟 IP、虚拟机运行在无 KVM 的 QEMU TCG 模拟之上，属于学习环境而非生产拓扑。可用性改善应从成本最低的措施起步：对 etcd 做定期快照并异地保存，备份 `/etc/kubernetes/pki` 与 `/etc/kubernetes/*.conf`；在主机侧确认 Nova 的 `resume_guests_state_on_host_boot = True`、`containerd` 与 `kubelet` 服务开机自启、`/data` 绑挂载与端口映射规则能够重放；扩展建议是在资源允许时用 kubeadm 扩容到三控制面，并在 kubeadm 配置文件中提前规划 `controlPlaneEndpoint`，以免后期更换证书 SAN。

在集群级能力上还有两点工程约定值得注意。其一是版本偏斜（version skew）策略：kubelet 的版本允许落后于 kube-apiserver 一至三个次版本，但不得高于 apiserver，因此升级顺序必须是先控制面后节点，降级则相反；本项目通过 `apt-mark hold kubelet kubeadm kubectl` 锁定 1.30.14，正是为了避免节点在维护窗口之外被动升级造成偏斜。其二是证书有效期：kubeadm 生成的 CA 证书有效期为十年，而 apiserver、kubelet 等组件证书为一年，kubelet 客户端证书支持自动轮换，控制面静态 Pod 证书的续期需要执行 `kubeadm certs renew` 并重启对应静态 Pod。虽然实验环境不追求长期运行，但在规划从学习环境向准生产环境过渡时，证书到期时间、版本升级窗口与 etcd 快照策略是必须写入运维手册的三项基础约定。

```bash
# etcd 快照备份（在 k8s-master 上执行；输出目录需已存在且空间充足）
mkdir -p /root/etcd-backup
kubectl -n kube-system exec etcd-k8s-master -- etcdctl \
  --endpoints=https://127.0.0.1:2379 \
  --cacert=/etc/kubernetes/pki/etcd/ca.crt \
  --cert=/etc/kubernetes/pki/etcd/server.crt \
  --key=/etc/kubernetes/pki/etcd/server.key \
  snapshot save /var/lib/etcd/snapshot-$(date +%Y%m%d).db
kubectl -n kube-system exec etcd-k8s-master -- etcdctl \
  --endpoints=https://127.0.0.1:2379 \
  --cacert=/etc/kubernetes/pki/etcd/ca.crt \
  --cert=/etc/kubernetes/pki/etcd/server.crt \
  --key=/etc/kubernetes/pki/etcd/server.key \
  snapshot status /var/lib/etcd/snapshot-$(date +%Y%m%d).db

# 控制面静态 Pod 清单与 kubelet 配置
ls /etc/kubernetes/manifests/
grep -E "cgroupDriver|staticPodPath|clusterDNS" /var/lib/kubelet/config.yaml
```
表 16-4 可用性组件的影响分析

| 故障对象 | 直接影响 | 已运行 Pod 的行为 | 恢复手段 |
|---|---|---|---|
| etcd 单实例（本环境） | 所有读写失败、集群冻结 | 容器继续运行，watch 中断 | 从快照恢复或重建控制面 |
| kube-apiserver | 变更操作全部失败 | 继续运行，现有转发规则不变 | 重启静态 Pod（kubelet 自动拉起） |
| kube-scheduler | 新 Pod 停留在 Pending | 已有 Pod 不受影响 | 重启 scheduler 进程或静态 Pod |
| controller-manager | 副本补建、滚动更新停滞 | 已有 Pod 不受影响 | 重启控制器管理器 |
| 单个 worker 失联 | 节点 NotReady 并被打污点 | 节点容器继续运行；Pod 被驱逐重建 | 恢复节点后 `uncordon` |
| 主机重启 | 全部节点短暂不可达 | 随虚拟机与 kubelet 自启恢复 | 等待三节点 Ready，核对端口映射 |

## 16.8 版本基线、接入方式与平台视角

下表汇总本项目 Kubernetes 层的版本与环境基线。这些取值在后续各章的清单、脚本与命令示例中保持一致，读者在复现时应同步调整镜像源与网络地址。

| 项目 | 取值 |
|---|---|
| Kubernetes 版本 | v1.30.14（kubeadm / kubelet / kubectl，apt-mark hold 锁定） |
| 容器运行时 | containerd 2.2.1（systemd cgroup，沙箱镜像 pause:3.9） |
| 网络插件 | Flannel v0.25.5，VXLAN 后端，Pod CIDR `10.244.0.0/16` |
| Service CIDR | `10.96.0.0/12`，kube-dns ClusterIP `10.96.0.10` |
| 节点系统 | Ubuntu 24.04.5 LTS，2 vCPU / 2 GB 内存 / 20 GB 磁盘 |
| 节点地址 | k8s-master 192.168.100.101、k8s-worker1 192.168.100.102、k8s-worker2 192.168.100.103 |
| API 接入 | 内网 `https://192.168.100.101:6443`；主机映射 `https://192.168.43.5:16443` |
| 软件包源 | `mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/`；镜像仓库 `registry.aliyuncs.com/google_containers` |
| 附加组件 | metrics-server v0.7.1、Kubernetes Dashboard v2.7.0、CloudOps（`cloudops` 命名空间） |

表 16-5 本项目 Kubernetes 层版本与环境基线

**接入路径。** 集群建成后存在多条访问路径：主机 192.168.43.5 上通过 `KUBECONFIG=/root/kubeconfig` 使用 kubectl；本地 Windows 使用 `config/k8s-admin-local.conf`，其 server 指向 `https://192.168.43.5:16443` 并设置 `tls-server-name: 192.168.100.101`，以解决证书 SAN 与实际访问地址不一致的问题；三台虚拟机通过端口 2223 至 2225 映射 SSH；Dashboard 通过 `30443` 端口映射访问；测试应用与 CloudOps 分别通过 NodePort `30080` 与 `30888` 暴露。第 17 章将结合 kubeconfig 结构解释 `tls-server-name` 的作用。

**CloudOps 的接入抽象。** 平台后端 `platform/backend/k8s_client.py` 中的 `K8sClient._load` 按优先级选择接入方式：配置中心 `settings` 表中的 `k8s_api_server` 与 `k8s_token` 优先级最高，用于纳管外部集群；若进程运行在 Pod 内且存在 `KUBERNETES_SERVICE_HOST` 环境变量，则读取 `/var/run/secrets/kubernetes.io/serviceaccount/token` 与 `ca.crt` 使用集群内身份；最后才回退到 `k8s_kubeconfig` 配置项或 `KUBECONFIG` 环境变量指向的 kubeconfig 文件，解析其中的 server、token 或客户端证书。这一“三种接入方式”使同一套代码既能部署在集群内管理本集群，也能作为外置管理面接入其他集群，是第 24 章多集群纳管与第 35 章客户端封装的基础。平台对 API 数据的处理也与本章原理直接相关：节点容量与可分配量取自 `status.capacity/allocatable`，`Ready` 条件取自 `status.conditions`，角色取自标签前缀 `node-role.kubernetes.io/`，Pod 显示状态则结合 `phase`、`containerStatuses[].ready` 与 `state.waiting.reason` 推导；CPU 与内存用量经 `parse_cpu`、`parse_mem` 将 `m`、`n`、`Ki`、`Mi` 等单位换算为核与字节后再计算占用率。

从 kubectl 到 REST 路径的对应关系，是把本书原理与平台代码连起来的又一座桥梁。`kubectl get nodes` 对应 `GET /api/v1/nodes`；`kubectl get pods -A` 对应 `GET /api/v1/pods`，指定命名空间时变为 `GET /api/v1/namespaces/<ns>/pods`；Deployment 位于 `/apis/apps/v1`；`kubectl scale` 是对 `deployments/<name>` 的 `spec.replicas` 打补丁；kubeadm 定义的静态 Pod 同样以普通 Pod 形式出现在 `kube-system` 命名空间，只是其名称带有节点名后缀，且不受 Deployment 管理。可以做一个简单验证：在主机上执行 `kubectl get --raw='/api/v1/namespaces/default/services/web'`，返回的 JSON 与 `kubectl -n default get svc web -o json` 一致；再执行 `kubectl get --raw='/apis/metrics.k8s.io/v1beta1/nodes'`，可以看到 metrics-server 聚合后的节点用量。这种“命令行只是 API 的薄封装”的认识，是理解 CloudOps 为何能够仅用 Python 标准库便实现对集群的完整管理的关键：平台没有调用 kubectl，而是直接按上述路径发起 HTTPS 请求，并使用与 kubectl 相同的认证凭据。

## 本章小结

本章从容器隔离的内核机制出发，建立了理解 Kubernetes 运行机制的完整链条。namespace 提供视图隔离，其中网络命名空间在 Pod 沙箱中被同 Pod 容器共享；cgroup 提供资源计量与限制，cgroup v2 已成为 Ubuntu 24.04 与 Kubernetes v1.30 的默认基础，而 kubelet 与 containerd 的 cgroup 驱动必须统一为 systemd。镜像以 OCI 规范组织为 manifest、config 与不可变层，overlayfs 通过写时复制提供容器可写层，因此有状态数据必须外置。kubelet 通过 CRI 与 containerd 交互，containerd 经 shim 调用 runc，本项目 containerd 2.2.1 的 version 3 配置在沙箱镜像、镜像加速与 cgroup 驱动三处有明确的工程处理。控制面以 apiserver 为唯一状态网关，etcd 持久化，scheduler 决策，controller-manager 调谐；节点侧 kubelet、kube-proxy、CNI 与 CoreDNS 共同把声明变成运行态。声明式 API 依靠 spec/status、generation 与 LIST/WATCH 实现最终一致，而高可用能力取决于 etcd 的多数派与控制面的冗余度，本实验环境的单控制面、单主机形态决定了它只适用于学习与验证，生产化需按本章给出的路径扩容与备份。

## 思考与实践

1. 在某节点上执行 `kubectl describe node k8s-worker1`，找出 `Ready` 条件、`Capacity`、`Allocatable` 三类字段，说明为什么可分配量小于总容量，并计算 2 GB 内存节点在扣除系统开销后还能容纳多少个 `requests.memory` 为 256Mi 的 Pod。
2. 编写一段脚本，分别输出 `/etc/containerd/config.toml` 中的 `SystemdCgroup`、`sandbox` 与 `config_path` 三项，并与 `/var/lib/kubelet/config.yaml` 的 `cgroupDriver` 比对；若二者不一致，描述节点会出现哪些现象以及修复步骤。
3. 在 master 上执行 `kubectl -n kube-system get pod kube-apiserver-k8s-master -o yaml`，列出其中的启动参数，至少解释 `--service-cluster-ip-range`、`--etcd-servers`、`--secure-port` 与 `--authorization-mode` 的作用。
4. 说明为什么同样是容器，Pod 内容器能通过 `127.0.0.1` 通信，而不同 Pod 的容器不能；结合 pause 容器与 CNI 插件的职责回答。
5. 以本项目环境为例，设计一份 etcd 与控制面配置的备份方案（备份对象、频率、保存位置、恢复验证步骤），并指出单控制面拓扑下无法通过备份消除的风险。
6. 阅读 `platform/backend/k8s_client.py` 的 `_load` 与 `pods`、`nodes` 方法，说明平台判断一个 Pod 状态为 `NotReady` 或 `CrashLoopBackOff` 的依据分别来自哪些字段，并结合本章的声明式 API 内容解释为何平台无需知道控制器的存在。
