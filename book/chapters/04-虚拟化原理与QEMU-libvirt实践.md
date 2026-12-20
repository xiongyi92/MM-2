# 第 4 章 虚拟化原理与 QEMU-libvirt 实践

> 所属篇章：第一篇 基础与环境（第 1–5 章）

## 本章导读

OpenStack 三大核心资源是计算、网络与存储，其中“计算”最终落在虚拟化层：Nova 并不直接运行虚拟机，而是把实例的生命周期交给 libvirt，再由 libvirt 调用 QEMU 启动和管理虚拟机进程。理解这一层的原理与工具，是读懂 Nova 配置、定位实例创建失败、分析性能瓶颈以及规划资源超卖的基础。本章从虚拟化的基本分类讲起，逐步深入 KVM/QEMU/libvirt 的协作关系、CPU 与内存虚拟化机制、IO 虚拟化与 virtio 设备模型、qcow2 镜像格式与镜像链、libvirt 域 XML 与 virsh 运维、cloud-init 与 config-drive 配置注入，以及 NUMA、绑核与超分等性能话题，最后把这些知识与本项目的 OpenStack 计算节点实现一一对应。

本项目的一个鲜明特点是物理主机没有 `/dev/kvm`，只能使用 QEMU 的 TCG 软件模拟，因此本章在介绍标准虚拟化机制的同时，会反复对照“有 KVM”与“无 KVM”两种情形下 Nova 配置、设备模型、性能特征与排障手段的差异。读者将看到：为什么脚本会检测 `/dev/kvm` 并据此选择 `virt_type = qemu` 与 `cpu_mode = none`；为什么三台 2C/2 GB 的 Ubuntu 节点在 TCG 模式下启动与安装软件需要如此长的时间；为什么必须通过 `--config-drive True` 注入 user-data 才能让节点获得静态 IP、主机名、hosts、内核模块与 sysctl 配置；以及当宿主机具备硬件虚拟化能力时，如何平滑切换到 KVM 与 `host-passthrough` 以释放性能。本章涉及的所有配置项、镜像名称、路径与命令均来自仓库实际实现，未配置的优化项会明确标注为“扩展建议”，避免把通用最佳实践误认为本项目现状。

**学习目标**

- 理解虚拟化的分类与全虚拟化原理，掌握 KVM、QEMU、libvirt 三者的职责边界与调用关系。
- 掌握 CPU 与内存虚拟化的关键机制，包括硬件辅助虚拟化、TCG 模拟、内存超额分配与内存气球的基本概念。
- 理解 IO 虚拟化与 virtio 半虚拟化设备模型，能够解释虚拟机网卡与磁盘从客户机到 OVS 网桥的数据路径。
- 掌握 qcow2 镜像格式的核心特性与镜像链分析工具，理解 Glance 与 Nova 之间镜像的流转方式。
- 能够阅读 libvirt 域 XML，使用 virsh 与 OpenStack 命令完成实例生命周期管理与故障定位。
- 理解 cloud-init 的分阶段执行模型与 config-drive 的工作原理，能够编写并排障 cloud-init user-data。
- 了解 NUMA、CPU 绑核、超分与 TCG 性能优化的适用条件，能够结合本项目给出改进建议。

**关键词**：KVM、QEMU、TCG、libvirt、virtio、qcow2、backing file、virsh、domain XML、cloud-init、config-drive、NUMA、超分、overcommit

## 4.1 虚拟化分类与 KVM/QEMU/libvirt 架构

从实现方式看，虚拟化技术通常分为几类：全虚拟化（Full Virtualization）由虚拟机监控器（Hypervisor）为客机呈现完整的虚拟硬件，客户机操作系统无需修改即可运行；半虚拟化（Paravirtualization）要求客户机感知自身运行在虚拟化环境中，通过特权调用（hypercall）与虚拟设备接口提升效率；操作系统级虚拟化（容器化）不虚拟硬件，而是通过命名空间与控制组隔离进程，共享宿主内核；硬件辅助虚拟化则利用 CPU 的 VT-x/AMD-V 与 EPT/NPT 等扩展，把敏感指令与页表转换交给硬件处理，大幅降低陷入与模拟开销。OpenStack 的虚拟机属于全虚拟化，客户机看到的是 QEMU 模拟出来的主板、CPU、内存、磁盘控制器、网卡、串口与显卡等设备；而 Kubernetes 属于操作系统级虚拟化，两者在本项目中形成“虚拟机中跑容器”的嵌套结构。

需要区分三个容易混淆的名词。QEMU 是一个用户态的机器模拟器，它可以纯软件模拟整个计算机（TCG，Tiny Code Generator），也可以借助 KVM 把 CPU 执行交给硬件虚拟化；KVM 是 Linux 内核的一个模块，启用后把 Linux 变成 Type 2 型 Hypervisor，提供 vCPU 调度、内存虚拟化、中断注入等能力；libvirt 则是管理层的抽象库与守护进程，它定义统一的域模型与 XML 描述，屏蔽不同虚拟化后端的差异，提供 `virsh` 命令行、remote API、认证与事件机制，并为上层 OpenStack、oVirt、OpenNebula 等平台提供稳定接口。用一句话概括：Nova 调 libvirt，libvirt 管 QEMU，QEMU 在 KVM 加速下运行客机，没有 KVM 时 QEMU 退化为纯软件模拟。

这一协作关系在本项目的计算节点上体现得十分具体。`/etc/nova/nova.conf` 中 `compute_driver = libvirt.LibvirtDriver` 指定 Nova 计算服务通过 libvirt 驱动管理虚拟机；`[libvirt]` 段的 `virt_type` 决定 libvirt 创建的域类型——检测到 `/dev/kvm` 且 `/proc/cpuinfo` 中出现 `vmx` 或 `svm` 时为 `kvm`，否则为 `qemu`；`cpu_mode` 跟随设置为 `host-passthrough` 或 `none`；`images_type = qcow2` 指定实例磁盘采用 qcow2 格式。Nova 计算服务通过 `/var/run/libvirt/libvirt-sock` 与 `libvirtd` 通信，`libvirtd` 再以 QEMU 进程的形式启动名为 `instance-<实例 UUID>` 的域，每个域对应一个 QEMU 进程，其配置可用 `virsh dumpxml` 查看。

```text
  Horizon / openstack CLI / CloudOps
              │  Keystone 认证（Token）
              ▼
   nova-api (8774) ── 持久化 ── MariaDB（nova_api / nova / nova_cell0）
        │
        ▼
   nova-conductor ── RabbitMQ(5672) ── nova-compute
                                          │
                     Placement(8778) ◀────┤ 查询与占用 vCPU/MEMORY_MB/DISK_GB
                                          │
                                          ▼
                              libvirt API（/var/run/libvirt/libvirt-sock）
                                          │
                                          ▼
                                     libvirtd
                                          │
                          ┌───────────────┼────────────────┐
                          ▼               ▼                ▼
                   QEMU 进程(TCG)   qcow2 实例盘      tap 网卡 → OVS
                   instance-<uuid>  backing 链        br-int/br-ex/VXLAN
                          │
                          ├─ 串口/控制台 → console.log（openstack console log show）
                          └─ VNC 127.0.0.1:5900+ ← nova-novncproxy（6080，noVNC）
```

*图 4-1 Nova 到 libvirt/QEMU 的调用链与组件关系*

上图中还存在若干辅助组件：Horizon 或 OpenStack CLI 通过 Keystone 获取令牌后调用 Nova API；Nova API 将资源申请写入数据库并把调度与启动任务经 RabbitMQ 下发给 Nova Conductor 与 Nova Compute；调度阶段通过 Placement 检查库存；Nova Compute 为实例准备磁盘、网络端口与配置盘，再通过 libvirt 启动域。网络侧的 tap 设备由 Neutron OVS Agent 与 Nova 协作插入 OVS 网桥，最终连接到 provider 的 `br-ex` 或租户 VXLAN 隧道。控制台方面，串口输出被 libvirt 重定向到实例目录下的控制台日志文件，可通过 `openstack console log show` 读取；图形控制台由 QEMU 提供本地 VNC 端口（5900 起，仅监听本机），再经 `nova-novncproxy` 在 6080 端口转为浏览器可访问的 noVNC 页面。

| 层次/组件 | 角色与职责 | 本项目中的具体表现 | 交互接口或路径 |
|---|---|---|---|
| Nova API / Conductor / Scheduler | 接收请求、编排流程、调度选点 | openstack-nova-api(8774)、conductor、scheduler、novncproxy(6080) | REST API、RabbitMQ、MariaDB |
| Nova Compute | 在计算节点落地实例、准备磁盘与网络 | `openstack-nova-compute`，`compute_driver = libvirt.LibvirtDriver` | libvirt API、`/var/log/nova/nova-compute.log` |
| libvirtd | 域生命周期管理、XML 抽象、事件与认证 | `libvirtd` 9.10，开机自启 | `/var/run/libvirt/libvirt-sock`、`virsh` |
| QEMU | 模拟 CPU、内存与各类外设，执行客机代码 | 无 `/dev/kvm`，以 TCG 运行；每个实例一个进程 | 由 libvirt 拉起，日志 `/var/log/libvirt/qemu/*.log` |
| KVM（缺失） | 提供硬件辅助执行与内存虚拟化 | 当前环境未启用，脚本自动退化到 `virt_type=qemu` | `/dev/kvm`、`vmx`/`svm` CPU 标志 |
| Glance / 镜像文件 | 提供 qcow2 基础镜像 | file 后端 `/var/lib/glance/images`，如 `ubuntu-24.04-cloud` | Glance API 9292 |
| Neutron / OVS | 为实例提供 tap 端口与二层/三层网络 | `br-int`、`br-ex`、VXLAN `local_ip` | OVS 流表、tap 设备、DHCP/L3 命名空间 |

表 4-1 虚拟化层次与组件职责

理解这一架构对于排障尤为重要：当实例创建停留在 `BUILD` 或进入 `ERROR` 时，问题可能出在调度（Placement 无库存、返回 `NoValidHost`）、镜像（下载失败或格式不对）、网络（端口绑定失败、固定 IP 不可用）、配置盘生成，或者 libvirt/QEMU 启动失败（权限、磁盘空间、XML 不被接受）。只有清楚每一层的职责与日志位置，才能沿着“API 请求—调度—资源准备—libvirt—QEMU—客机 cloud-init”的链路逐段定位，而不是把所有问题都归因于“OpenStack 起不来”。

## 4.2 CPU 与内存虚拟化

CPU 虚拟化是虚拟机执行效率的核心。在硬件辅助虚拟化方案中，CPU 提供根模式与非根模式两套特权级，Hypervisor 运行在根模式，客户机运行在非根模式；客户机执行敏感指令时会触发 VM Exit，由 KVM 决定是模拟执行还是交给硬件处理。为减少 VM Exit 次数，硬件还提供了 EPT（Intel）或 NPT（AMD）二级页表，使客户机物理地址到宿主机物理地址的转换在硬件中完成，避免影子页表的复杂维护。KVM 本身不负责设备模拟，它只提供 CPU 与内存虚拟化的内核能力，设备模拟仍由 QEMU 完成，二者通过 ioctl 等机制协作，这就是“QEMU 进程 + KVM 加速”的常见形态。在本项目中，由于物理主机运行在 VMware 虚拟机内且未暴露嵌套虚拟化扩展，`/dev/kvm` 不存在，脚本检测逻辑走的是另一条分支：`VIRT_TYPE=qemu`、`CPU_MODE=none`，QEMU 以 TCG 方式把客机指令逐块翻译为宿主指令执行。

TCG 的执行模型决定了它与 KVM 在性能上的数量级差异。TCG 采用“翻译块缓存”的方式：QEMU 把客机代码按基本块翻译为宿主指令并缓存，遇到自修改代码或新代码时再重新翻译；每个客机的敏感操作、中断与外设访问都需要软件模拟。它的优势是跨架构与不依赖硬件扩展，且对宿主机环境没有特殊要求；劣势是解释与翻译开销大、缓存占用高、多 vCPU 并行效率受限。这直接解释了本项目的若干现象：三台 Ubuntu 24.04 节点并行执行 `apt-get update && apt-get install` 约需 10 分钟，`kubeadm init` 约需 2 分钟；虚拟机首次启动、cloud-init 执行、containerd 初始化都明显慢于物理机；在 TCG 环境下 QEMU 进程的实际内存占用往往高于客机规格，需要依赖主机约 6 GB 的交换空间兜底。排障时要建立“TCG 慢是正常，长时间无输出不等于卡死”的判断标准，通过控制台日志、节点内 `/root/common.log` 与主机 `/root/k8s/*.log` 观察进展，避免频繁重启导致重复耗时。

CPU 模型的选择与 `cpu_mode` 紧密相关。KVM 环境下使用 `host-passthrough` 可以让客机看到与宿主几乎一致的 CPU 特性（包括指令集扩展与缓存拓扑），性能最好，但会带来迁移兼容性问题；使用 `custom` 或命名模型则便于在异构宿主机之间迁移。QEMU TCG 环境下 `cpu_mode = none` 表示不额外指定 CPU 模型，由 libvirt 与 QEMU 使用默认的模拟 CPU 模型，客机只能看到 QEMU 模拟出的通用特性集，因此像 AVX、AES-NI 等扩展指令集通常不可用，依赖这些指令的软件可能报 `Illegal instruction` 或运行缓慢。这一差异在把节点迁移到 KVM 时尤为重要：升级 `virt_type` 到 `kvm` 之后，客机 CPU 特性会发生变化，必要时需评估应用兼容性与热迁移策略。

内存虚拟化在 KVM 下依赖 EPT/NPT 实现客户机物理地址到宿主物理地址的映射；在 TCG 下则通过软件方式模拟页表与地址转换，性能开销同样显著。内存分配方面，每个实例按 flavor 获得虚拟内存大小：`k8s.node` 为 2048 MB、`m1.tiny` 为 512 MB，三台 Kubernetes 节点共申请 6 GB 客机内存，`test-vm` 申请 512 MB，合计约 6.5 GB；但 QEMU 进程除客机内存外还需要 TCG 翻译缓存、设备模拟数据与 libvirt 管理开销，实际占用可能接近客机内存的两倍，这正是第 2 章估算中“三个 QEMU 进程约 12 GB”的来源。宿主机总内存 15 GB，叠加 OpenStack 服务约 7 GB、监控栈约 0.5～0.7 GB 与 CloudOps Pod 后，必须依赖约 6 GB 的交换空间避免 OOM，同时在调度层面通过 `cpu_allocation_ratio = 4.0` 与 `disk_allocation_ratio = 3.0` 放宽记账限制，而内存分配比例 `ram_allocation_ratio` 保持默认值 1.5 未作修改——因为内存超卖受物理内存与 swap 的硬约束，盲目放大只会导致频繁换页。

内存气球（Memory Ballooning）是另一种常见的内存调节机制：通过在客机中提供 virtio-balloon 设备，宿主机可以在一定范围内回收或归还客机内存页，配合 `virsh dommemstat` 观察、`virsh setmem --live` 动态调整。需要说明的是，本项目并未启用或验证基于气球的内存超分策略，上述机制属于原理介绍；作为扩展建议，如果未来在支持 KVM 的环境中运行多实例，可以在镜像属性与 `nova.conf` 中评估 `hw_mem_page_size`、内存气球与 overcommit 的组合，并配合监控确认客机不会因内存回收出现抖动。需要同时记住，内存超分与 CPU 超分一样都是记账手段而非真实资源扩容，超分收益必须建立在可观测与压力可控的前提上。

## 4.3 IO 虚拟化与 virtio 设备模型

相对于 CPU 与内存，IO 虚拟化的历史更复杂，因为磁盘、网络、显卡等设备种类繁多，完全模拟真实硬件会带来频繁的陷入与寄存器访问。常见 IO 虚拟化方案有三类：一是全模拟（Emulation），QEMU 模拟真实的 IDE、e1000、rtl8139 等设备，兼容性最好但每次寄存器访问都要经过翻译；二是半虚拟化（Paravirtualization），通过 virtio 标准让客户机使用专门的驱动与宿主协作，virtio 设备通常基于环形队列（virtqueue）与通知机制，把批量 IO 请求放入共享环，由宿主侧的 QEMU 或内核模块处理，大幅减少陷入次数；三是设备直通（Passthrough），借助 IOMMU 把物理设备直接分配给客机，性能接近原生，但需要硬件支持且影响迁移。本项目使用 QEMU TCG，无法依赖硬件直通，实例的磁盘与网络主要采用 virtio 半虚拟化设备，兼顾性能与兼容性。

virtio 是一组设备规范，常见设备包括：`virtio-net` 虚拟网卡，宿主机侧通常映射到 tap 设备或 vhost-net 后端；`virtio-blk` 与 `virtio-scsi` 存储控制器，前者结构简单、性能好，后者支持更多设备与 SCSI 命令集；`virtio-balloon` 用于内存气球；`virtio-rng` 提供熵源；`virtio-serial` 用于串口类通信。virtio 的核心组件是前端驱动（位于客机内核，如 `virtio_net`、`virtio_blk`）与后端设备（位于 QEMU 或内核 vhost 模块，如 `vhost-net`、`vhost-scsi`），两者通过 virtqueue 交换请求与完成状态，并通过中断或事件通知对方。virtio 只描述“队列与设备模型”，具体传输仍走内存，因此在大页内存与 NUMA 亲和配置下还能进一步降低开销。

网络 IO 的数据路径尤其值得结合本项目分析。实例创建时，Neutron 在主机上创建 tap 设备并通过 OVS 流表把 tap 接入 `br-int`；Nova 在生成域 XML 时为实例添加 virtio 网卡，示意 XML 形如 `<interface type='bridge'>` 或 OVS 场景下的桥接配置，网卡模型为 `<model type='virtio'/>`，客机 MAC 地址由 Neutron 端口分配。客体发出的报文经 `virtio-net` 前端写入 virtqueue，由 QEMU 后端读出并写入 tap，进入 OVS `br-int`；若目标位于同一租户网络，流表直接转发或经 VXLAN 封装发送；若目标在外部或另一网段，则经 `br-int` 与 `br-ex` 之间的桥接、路由器命名空间或 provider 转发。在本项目中，三台 Kubernetes 节点的网卡直接连接到 provider 扁平网络 `192.168.100.0/24`，因此其流量路径为“virtio-net → tap → br-int → br-ex → veth-ex → veth-host → 主机路由/NAT → ens33”，而 `test-vm` 位于 VXLAN 租户网络，其路径还会经过 VXLAN 隧道与 Neutron 路由器。无论哪种路径，virtio 前端与 tap/OVS 的协作都是性能与连通性的关键环节。

磁盘 IO 方面，Nova 创建的实例磁盘通常以 virtio-blk 或 virtio-scsi 控制器挂载 qcow2 镜像盘；如果 flavor 或镜像指定了额外卷、配置盘等，则会以更多磁盘设备呈现。配置盘（config drive）本质上是一个小型的 FAT 或 ISO9660 卷，在实例首次启动时由 cloud-init 读取，后面 4.6 节会展开。与磁盘 IO 相关的宿主机因素是存储目录所在文件系统的性能与空间：本项目把 `/var/lib/nova/instances` 与 `/var/lib/glance/images` 通过 bind mount 迁移到 `/data`，因此实例磁盘的实际路径在 `/data/nova-instances/<实例 UUID>/` 下；如果磁盘空间不足或挂载未生效，即使虚拟机进程能启动，磁盘写入也会失败。此外，`[libvirt] images_type = qcow2` 使实例盘具备写时复制与快照能力，这与下一节的镜像链直接相关。

| 设备类型 | 常见实现 | 宿主侧后端 | 本项目中的使用情况 |
|---|---|---|---|
| 磁盘控制器 | `virtio-blk` / `virtio-scsi`（也可全模拟 IDE） | QEMU 块设备层、qcow2 文件、镜像缓存 `_base` | 实例系统盘为 qcow2，放置于 `/data/nova-instances` |
| 网卡 | `virtio-net`（全模拟可用 e1000、rtl8139） | tap 设备、OVS 网桥、vhost-net（KVM 下） | 三节点接 provider，`test-vm` 接 VXLAN 租户网络 |
| 配置盘 | 小型 FAT/ISO 卷（随 `--config-drive True` 生成） | Nova 生成配置映像并作为磁盘挂载 | 三台 K8s 节点通过配置盘注入 user-data 与网络数据 |
| 内存气球 | `virtio-balloon` | QEMU 内存管理 | 仓库未启用，属于扩展建议 |
| 串口/控制台 | 模拟串口 + pty | libvirt 重定向到控制台日志 | `openstack console log show <name>` 查看云镜像日志 |
| 显卡/显示 | QXL、VGA、virtio-gpu 等 | VNC/SPICE 服务 | nova-novncproxy 6080 提供 Web 控制台 |

表 4-2 实例设备模型与后端关系

排查 IO 与设备问题时，`virsh dumpxml <域>` 是最直接的手段，可以看到实际生效的磁盘总线、网卡模型、MAC 地址、VNC 监听地址与串口配置；`openstack server show` 与 `openstack port show` 可核对 flavor、镜像、网络与端口绑定；`ip link`、`ovs-vsctl show` 与 `ovs-vsctl list-interface` 可核对 tap 与网桥关系；`/var/log/libvirt/qemu/<实例>.log` 记录 QEMU 启动参数与错误；`/var/log/nova/nova-compute.log` 记录 Nova 侧的磁盘准备、配置盘生成与 libvirt 调用结果。需要特别提醒本项目的一项已知限制：Neutron 与 Nova 两侧的防火墙驱动均配置为 `NoopFirewallDriver`（见 `neutron.conf` 与 `ml2_conf.ini`、`openvswitch_agent.ini`），安全组规则在 API 层可以创建与查询，但不会在数据面实际过滤，实例端口默认全通。文档给出的原因是无 KVM 的 OVS 环境中 openvswitch 与 hybrid 防火墙驱动容易与 conntrack 冲突，先用 noop 保证链路通畅；生产化时应改为 `openvswitch` 驱动并验证安全组策略。

## 4.4 qcow2 镜像格式与镜像链

qcow2（QEMU Copy-On-Write version 2）是 QEMU 原生支持的磁盘镜像格式，也是本项目 Glance 与 Nova 统一使用的格式。它的基本结构包括：镜像头（记录版本、虚拟磁盘大小、簇大小、L1 表位置等元数据）；一级与二级索引表（L1/L2 table），把虚拟偏移映射到物理簇；数据簇（默认簇大小通常为 64 KiB）；以及可选的 L2 引用计数表（refcount table）、快照表（snapshot table）与扩展属性。与 raw 镜像相比，qcow2 的优势是：稀疏分配，只有写入的数据才真正占空间；写时复制，可作为另一个镜像的覆盖层（overlay）；支持内部快照；支持压缩与加密；可通过 backing file 字段形成镜像链。这些特性使其非常适合云环境中的快速克隆与模板化部署，但也会带来额外开销：每次读写需要查表与引用计数维护，碎片化后性能下降，因此对数据库等 IO 敏感型业务往往需要评估是否使用 raw 卷或预分配。

镜像链（backing chain）是 qcow2 最具特色的机制。当创建一个以基础镜像为后端的覆盖层时，覆盖层文件中只记录变更的簇，未修改的簇从 backing file 读取；删除覆盖层不会影响基础镜像，多个覆盖层可以共享同一基础镜像，从而节省磁盘空间并加快实例创建。使用 `qemu-img info --backing-chain` 可以查看完整链条与每层路径、格式、虚拟大小与实际占用。需要理解的是，镜像链越长、基础镜像越分散，IO 路径越长，且基础镜像一旦损坏或被误删，所有上层覆盖层都会失效。因此生产中通常会对镜像链长度做限制、对基础镜像做只读保护，并在必要时执行合并（`qemu-img commit`）或转换。

在本项目中，Glance 使用 file 后端，镜像文件存储在 `/var/lib/glance/images/<镜像 UUID>` 路径下（该目录由 bind mount 指向 `/data/glance-images`）。创建镜像的命令是 `openstack image create --disk-format qcow2 --container-format bare --file <文件> --public <名称>`，例如 `ubuntu-24.04-cloud` 来自 Ubuntu 官方云镜像 `noble-server-cloudimg-amd64.img`（约 580 MB），`cirros` 来自 Cirros 0.6.2 的 qcow2 镜像（约 21 MB）。Nova 侧 `[libvirt] images_type = qcow2`，在启动实例时由 libvirt 驱动准备实例磁盘：默认情况下 Nova 使用镜像缓存机制，在 `/var/lib/nova/instances/_base/` 下保存基础镜像的缓存副本，每个实例目录（`/var/lib/nova/instances/<实例 UUID>/`）中的 `disk` 文件通常是以后端镜像为基础的 qcow2 覆盖层，因此常可观察到“实例盘实际占用远小于 flavor 磁盘大小，且随写入增长”的现象。与 `--config-drive True` 配合时，实例目录中还会出现配置盘映像，作为额外的小磁盘被附加给实例。

| 镜像/文件 | 来源与格式 | 大小或规格 | 存放路径与用途 |
|---|---|---|---|
| `ubuntu-24.04-cloud` | Ubuntu 24.04 云镜像 `noble-server-cloudimg-amd64.img`，qcow2 | 约 580 MB | Glance file 后端，ID `a87d216b-f0ae-4b3d-9537-75b5b40bea3b`；三台 K8s 节点系统盘基镜像 |
| `cirros` | Cirros 0.6.2 云镜像，qcow2 | 约 21 MB | Glance file 后端；`test-vm` 测试镜像 |
| `/var/lib/glance/images/<image-uuid>` | Glance 实际文件（bind mount 至 `/data/glance-images`） | 取决于镜像 | 镜像上传、下载的持久化存储 |
| `/var/lib/nova/instances/_base/` | Nova 镜像缓存基础镜像 | 对应被使用过的镜像 | 作为实例盘 backing file，共享只读基础层 |
| `/var/lib/nova/instances/<instance-uuid>/disk` | 实例系统盘，qcow2 覆盖层（bind mount 至 `/data/nova-instances`） | 虚拟大小等于 flavor 磁盘 20 GB / 1 GB，实际按写入增长 | libvirt 挂载给实例的磁盘 |
| `/var/lib/nova/instances/<instance-uuid>/disk.config` 等 | 配置盘映像（启用 config-drive 时） | 通常为数十 MB 以内 | 供 cloud-init 读取元数据与 user-data |

表 4-3 镜像与实例磁盘文件

下面的命令演示了 qcow2 镜像的查看、校验与镜像链分析，以及本项目环境下从 Glance 到 Nova 的磁盘文件核对方法。示例中的 `<实例 UUID>`、`<镜像 UUID>` 需替换为实际值：

```bash
# 查看镜像格式、虚拟大小、实际占用与后端镜像（--backing-chain 可展开整条链）
qemu-img info --backing-chain /data/glance-images/<镜像 UUID>
qemu-img check /data/glance-images/<镜像 UUID>

# 在 Glance 下载的镜像与本地文件之间转换、压缩（仅作示例，实际按需使用）
qemu-img convert -p -O qcow2 -c src.img dst.qcow2

# 查看三台节点与 test-vm 的实例 UUID
source /root/admin-openrc
openstack server list --all-projects -f table -c ID -c Name -c Status

# 查看实例目录与磁盘文件（注意路径经 bind mount 指向 /data/nova-instances）
ls -lh /var/lib/nova/instances/<实例 UUID>/
qemu-img info /var/lib/nova/instances/<实例 UUID>/disk
qemu-img info --backing-chain /var/lib/nova/instances/<实例 UUID>/disk

# 查看 Nova 镜像缓存与磁盘占用
du -sh /var/lib/nova/instances/_base /var/lib/nova/instances /data/nova-instances
findmnt /var/lib/nova/instances /var/lib/glance/images

# 在 Glance 中核对镜像属性
openstack image list
openstack image show ubuntu-24.04-cloud -c id -c name -c disk_format -c size -c status
```

在镜像使用中还要注意几个工程细节。第一，Glance 镜像的大小与 flavor 的磁盘大小不一定相等，Nova 会按 flavor 的 `disk` 值扩展实例盘虚拟大小，因此一个 580 MB 的云镜像可以启动为 20 GB 虚拟盘，实际占用随写入增加；这只在 qcow2 稀疏分配下才高效，如果转换为 raw 或预分配会立即占用大量空间，在本项目 30 GB 磁盘上应谨慎。第二，`qemu-img check` 可以发现镜像内部元数据错误，当实例启动报磁盘损坏时可先用它检查基础镜像与实例盘，同时用 `df -h` 确认磁盘未满——磁盘写满往往表现为 qcow2 元数据写入失败或镜像损坏。第三，镜像缓存 `_base` 会在实例创建时生成并长期占用空间，删除镜像后缓存不会自动清理，在空间紧张时可通过 `openstack image set` 与缓存管理命令或手动清理未被引用的缓存（务必确认没有实例以该基础镜像为 backing file，否则会导致上层实例盘不可读）。第四，导出或备份实例时应同时考虑 backing file 依赖，直接复制实例 `disk` 文件到其他环境可能无法启动，需要 `qemu-img convert` 生成独立镜像或连同 `_base` 一并保留。第五，修改镜像格式或压缩会影响客户机首次启动，云镜像通常已针对 virtio 驱动做过定制（Ubuntu 云镜像内置 virtio 驱动），若使用非云镜像或自制镜像，应确认内核包含 virtio-blk、virtio-net、virtio-scsi 等驱动，否则实例可能卡在引导阶段并只能通过 VNC 观察。

## 4.5 libvirt 域 XML 与 virsh 运维

libvirt 用域（domain）描述一台虚拟机，其核心是一份 XML 文档。域 XML 的主要结构包括：`<domain type='...'>` 指定虚拟化类型，本项目为 `qemu`，具备 KVM 时为 `kvm`；`<name>` 为域名称，Nova 创建的域通常命名为 `instance-<实例 UUID>`；`<memory>` 与 `<vcpu>` 描述内存与虚拟 CPU 数量；`<os>` 描述引导方式（如 `hvm` 与 BIOS/UEFI 固件）；`<devices>` 列出磁盘、网卡、串口、控制台、图形、输入设备等；`<seclabel>` 等描述安全标签。需要强调，Nova 管理的域属于 Nova 的“领地”，域 XML 是 Nova 根据数据库、flavor、镜像、网络端口与 libvirt 配置动态生成的，排障时可以 `virsh dumpxml` 只读查看，但不应手工编辑后 `virsh define` 回写，否则下一次实例启停或迁移时 Nova 会以自身模型重新生成，造成状态不一致。

下面对域 XML 做简化示意，字段语义与典型取值均对应本项目的运行环境，但不同版本 libvirt 与不同镜像的实际输出会包含更多细节，请始终以 `virsh dumpxml` 的实际结果为准：

```xml
<domain type='qemu'>                     <!-- 无 /dev/kvm 时为 qemu，有 KVM 时为 kvm -->
  <name>instance-<实例UUID></name>
  <memory unit='KiB'>2097152</memory>     <!-- 2 GB，对应 flavor k8s.node -->
  <vcpu placement='static'>2</vcpu>
  <os>
    <type arch='x86_64' machine='pc-i440fx-...'>hvm</type>
    <boot dev='hd'/>
  </os>
  <devices>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2'/>
      <source file='/var/lib/nova/instances/<实例UUID>/disk'/>
      <target dev='vda' bus='virtio'/>
    </disk>
    <!-- 启用 config-drive 时可见配置盘设备（bus 可能为 virtio 或 ide） -->
    <!-- 网卡：MAC 来自 Neutron 端口，模型为 virtio 或仿真网卡 -->
    <interface type='bridge'>
      <mac address='fa:16:3e:xx:xx:xx'/>
      <source bridge='br-int'/>          <!-- 实际网桥与 OVS 端口以本机为准 -->
      <model type='virtio'/>
    </interface>
    <serial type='pty'>                  <!-- 串口输出用于控制台日志 -->
      <target port='0'/>
    </serial>
    <console type='pty'><target type='serial' port='0'/></console>
    <graphics type='vnc' port='-1' autoport='yes' listen='192.168.43.5'/>
    <emulator>/usr/bin/qemu-system-x86_64</emulator>
  </devices>
</domain>
```

`virsh` 是 libvirt 的命令行客户端，默认连接本机系统级 libvirtd，也可通过 `virsh -c qemu:///system` 显式指定。对于 Nova 托管的实例，`virsh list --all` 能看到 `instance-<UUID>` 域，但实例名称、状态、规格、IP 等信息仍应以 OpenStack 命令为主：`virsh` 适合排查“虚拟机进程与设备层面”的问题，`openstack server` 适合排查“云资源与调度层面”的问题。两者的对应关系是：`openstack server show <name>` 中的实例 ID 即域名称中的 UUID；`virsh` 看到的状态 `running`、`shut off`、`paused`、`crashed` 与 Nova 状态 `ACTIVE`、`SHUTOFF`、`ERROR` 并非一一对应，例如 Nova 侧可能仍显示 `ACTIVE`，而域已经 `shut off`（客户机内核崩溃或 QEMU 异常退出）。这种状态不一致往往需要在 `nova-compute.log` 与 `/var/log/libvirt/qemu/<域名称>.log` 中寻找原因。

| 目的 | 命令示例 | 说明 |
|---|---|---|
| 列出所有域 | `virsh list --all` | 包含运行与关闭的 `instance-<UUID>` 域 |
| 查看域摘要与状态 | `virsh dominfo instance-<UUID>`、`virsh domstate instance-<UUID>` | 状态、CPU、内存、自动启动等 |
| 查看完整 XML | `virsh dumpxml instance-<UUID>` | 只读排障；不要手工编辑回写 |
| 查看磁盘与网卡 | `virsh domblklist <域>`、`virsh domiflist <域>` | 核对磁盘路径、tap/网桥关系 |
| 启停与重启 | `virsh start <域>`、`virsh shutdown <域>`、`virsh reboot <域>`、`virsh destroy <域>` | `destroy` 为强制断电，Nova 环境慎用 |
| 生命周期中的恢复/挂起 | `virsh suspend <域>`、`virsh resume <域>` | 对应暂停与恢复 |
| 查看 VNC 显示 | `virsh vncdisplay <域>` | 本地 VNC 端口信息 |
| 内存/CPU 统计与亲和 | `virsh dommemstat <域>`、`virsh vcpupin <域>`、`virsh emulatorpin <域>` | 用于性能分析与扩展优化 |
| 查看能力与宿主拓扑 | `virsh capabilities`、`virsh nodeinfo`、`virsh domcapabilities` | 判断宿主机支持的特性与 CPU 模型 |
| 连接与日志位置 | `virsh -c qemu:///system`、`/var/log/libvirt/qemu/<域名称>.log` | QEMU 启动参数与错误输出 |

表 4-4 virsh 常用命令

在 OpenStack 环境中使用 `virsh` 有一条重要原则：只做只读诊断或与 Nova 协同的安全操作，不要绕过 Nova 直接启停或修改由 Nova 管理的域。原因在于 Nova 的数据库保存了实例状态、任务状态与资源占用，如果直接 `virsh start` 一个 Nova 认为处于 `SHUTOFF` 的实例，Nova 仍会认为它未运行，后续调度、计费、控制台与删除操作都可能异常；如果直接 `virsh destroy`，Nova 轮询发现域消失后可能把实例标记为 `ERROR` 或触发重建流程。正确的操作路径是：常规启停与重启通过 `openstack server start/stop/reboot` 或 Horizon；当实例确实卡死且 Nova 操作无效时，应先记录 `virsh dumpxml` 与日志，再在确认影响后使用 `virsh` 做临时处置，并同步核对 `openstack server show`、`nova-compute.log` 与实例最终状态。下面的命令组合适合在一次故障排查中按顺序执行：

```bash
# 1) OpenStack 侧：实例状态、故障信息与控制台输出
source /root/admin-openrc
openstack server list --all-projects
openstack server show k8s-master -c status -c task_state -c fault -c addresses -c flavor
openstack console log show k8s-master | tail -50

# 2) libvirt/QEMU 侧：域状态、XML 与 QEMU 日志
UUID=$(openstack server show k8s-master -f value -c id)
sudo virsh -c qemu:///system list --all | grep -i "${UUID:0:8}" || true
sudo virsh dominfo "instance-${UUID}" || true
sudo virsh dumpxml "instance-${UUID}" | head -60
sudo tail -80 "/var/log/libvirt/qemu/instance-${UUID}.log"

# 3) Nova 计算服务日志与实例目录
sudo tail -120 /var/log/nova/nova-compute.log | grep -iE "error|libvirt|instance-${UUID:0:8}" | tail -40
sudo ls -lh "/var/lib/nova/instances/${UUID}/"
sudo tail -60 "/var/lib/nova/instances/${UUID}/console.log" 2>/dev/null || true
```

## 4.6 cloud-init 与 config-drive 配置注入

云镜像（cloud image）为了避免每次部署都手工初始化，通常预置了 cloud-init 服务，但镜像本身不包含具体实例的主机名、SSH 公钥、网络配置与用户密码。实例首次启动时，cloud-init 需要从数据源获取元数据（meta-data）、用户数据（user-data）与网络数据（network-data），然后完成主机名设置、用户与密钥注入、网络配置、软件包安装、文件写入与命令执行。OpenStack 为 cloud-init 提供两种主要数据源：一种是元数据服务（Metadata Service，Nova 的 8775 端口经 Neutron metadata-agent 代理，客户机通过 `169.254.169.254` 访问）；另一种是配置盘（Config Drive），由 Nova 在创建实例时生成一个只读的小型磁盘或光驱挂载给实例。本项目明确选择 `--config-drive True`：provider 子网关闭了 DHCP，实例使用固定 IP，不依赖 DHCP 选项下发元数据地址，配置盘方式更直接可靠，也避免元数据服务链路受网络配置错误影响。

配置盘的生成与挂载流程可以概括为：Nova 在创建实例阶段收集实例元数据、user-data 与 Neutron 提供的网络数据，生成一个包含 `meta_data.json`、`user_data`、`network_data.json` 等文件的卷（通常为 FAT 或 ISO 格式），写入实例目录（如 `disk.config`）并在域 XML 中作为额外磁盘附加。实例启动后，cloud-init 的 NoCloud 数据源扫描本地块设备或光驱中的 `meta-data`/`user-data` 文件，读取后发现是 OpenStack 注入的数据，便按 cloud-init 的配置阶段依次执行。需要注意的是，配置盘大小与内容会影响实例创建耗时，user-data 过大或写入失败会导致实例进入 `ERROR`；此外，`--config-drive True` 是 `openstack server create` 的参数，如果遗漏，实例不会获得 user-data，裸云镜像可能因没有 SSH 公钥或网络配置而无法登录，造成“实例 ACTIVE 但完全无法访问”的假象。

cloud-init 的执行通常分为几个阶段：`local` 阶段在早期读取数据源并配置网络；`init` 阶段处理主机名、用户、SSH 密钥与基础配置；`config` 阶段处理 `write_files`、软件源、sysctl 等；`final` 阶段执行 `runcmd`、`bootcmd` 等命令。Ubuntu 24.04 上可用 `cloud-init status --long` 查看各阶段结果与错误，用 `cloud-init query` 或 `/var/lib/cloud/instance/` 目录检查实际收到的元数据与 user-data。本项目由 `scripts/deploy-k8s-openstack.sh` 第 4 步生成三节点的 `userdata-k8s-*.yaml`，其结构包含：主机名设置（`hostname`、`preserve_hostname: false`）；是否管理 `/etc/hosts`（`manage_etc_hosts: false`，由 `write_files` 显式写入，避免 cloud-init 自动生成内容覆盖节点规划）；root 用户与 SSH 公钥注入（`users` 段的 `ssh_authorized_keys`，来自主机的 `/root/.ssh/id_rsa.pub`）；密码设置（示例脚本通过 `chpasswd` 设置 root 与 ubuntu 用户口令，本书中以占位符 `<NODE_ROOT_PASS>` 表示，复现时不要沿用仓库中的示例值）；`write_files` 写入 `/etc/hosts`、`/etc/modules-load.d/k8s.conf` 与 `/etc/sysctl.d/99-k8s.conf`；`runcmd` 执行 `swapoff -a` 与删除 fstab 中 swap 条目、加载 `overlay` 与 `br_netfilter` 模块并 `sysctl --system`、关闭 `ufw` 以及 `hostnamectl set-hostname`。这些内容与第 3 章讨论的内核模块、sysctl、swap 与主机名配置相互呼应，只是从“主机脚本”变成了“实例首次启动时的云初始化”。

```yaml
#cloud-config
# 示意：与 scripts/deploy-k8s-openstack.sh 生成结构一致的 user-data（敏感值用占位符）
hostname: k8s-master
preserve_hostname: false
manage_etc_hosts: false
disable_root: false
ssh_pwauth: true
chpasswd:
  expire: false
  list: |
    root:<NODE_ROOT_PASS>
    ubuntu:<NODE_ROOT_PASS>
users:
  - name: root
    lock_passwd: false
    ssh_authorized_keys:
      - <SSH_PUBLIC_KEY>
write_files:
  - path: /etc/hosts
    content: |
      127.0.0.1 localhost
      192.168.100.101 k8s-master
      192.168.100.102 k8s-worker1
      192.168.100.103 k8s-worker2
  - path: /etc/modules-load.d/k8s.conf
    content: |
      overlay
      br_netfilter
  - path: /etc/sysctl.d/99-k8s.conf
    content: |
      net.bridge.bridge-nf-call-iptables = 1
      net.bridge.bridge-nf-call-ip6tables = 1
      net.ipv4.ip_forward = 1
runcmd:
  - [ sh, -c, "swapoff -a; sed -i '/swap/d' /etc/fstab" ]
  - [ sh, -c, "modprobe overlay; modprobe br_netfilter; sysctl --system" ]
  - [ sh, -c, "systemctl disable --now ufw || true" ]
  - [ sh, -c, "hostnamectl set-hostname k8s-master" ]
```

在实际使用中，本项目总结了若干与 cloud-init 相关的注意事项。第一，静态网络依赖配置盘：provider 子网为 `enable_dhcp=False`，Neutron 不下发 DHCP，必须使用 `--nic net-id=<网络ID>,v4-fixed-ip=<IP>` 指定固定地址，并配合 `--config-drive True` 让 cloud-init 根据配置盘中的网络数据生成静态 netplan 配置；缺一不可。第二，DNS 需要单独处理：项目遇到 cloud-init 未下发 DNS 导致节点内无法解析域名、apt 源不可达的问题，因此在节点初始化脚本 `scripts/k8s/common.sh` 中写入 `/etc/systemd/resolved.conf.d/dns.conf`（`DNS=223.5.5.5 8.8.8.8 114.114.114.114`，`FallbackDNS=223.6.6.6`）并重启 `systemd-resolved`，再用 `getent hosts mirrors.aliyun.com` 验证解析是否成功。第三，`chpasswd` 可能在对 `ubuntu` 用户设置密码时因 PAM 策略报错，导致 `cloud-init status` 显示 `error`，但 root 密码与 SSH 公钥注入通常已经成功，不影响后续部署；因此脚本把 `cloud-init status` 包含 `done` 或 `error` 都视为“已完成初始化”的信号，而把真正决定后续步骤的是 SSH 可达性与 `/root/common.log` 中的阶段标记。第四，Ubuntu 24.04 的 SSH 服务默认由 `ssh.socket` 按需激活，直接执行 `systemctl is-active sshd` 可能显示 `inactive`，这属于正常现象，不应误判为 SSH 故障；验证 SSH 应直接使用 `ssh` 连接或检查 22 端口。第五，修改 user-data 后已创建的实例不会自动重新执行，需要重建实例或进入实例内清理 cloud-init 状态后重跑，因此在批量创建前应先在一台实例上验证 user-data 的语法与效果。

## 4.7 NUMA、CPU 绑核、超分与性能优化

性能优化要建立在对瓶颈的判断之上。本项目的瓶颈首先是“没有 KVM”，所有 CPU 执行都经过 TCG 翻译，这是数量级上的差距，优化 TCG 参数的收益远小于切换到 KVM。因此性能优化的第一优先级是评估能否开启嵌套虚拟化：项目文档给出的路径是在 VMware 中关机后进入虚拟机设置，在 CPU 选项中勾选“虚拟化 Intel VT-x/EPT”（AMD 平台对应 AMD-V/RVI），开机后确认 `/dev/kvm` 存在且 `/proc/cpuinfo` 中出现 `vmx` 或 `svm`；随后把 `/etc/nova/nova.conf` 中 `[libvirt]` 的 `virt_type` 改为 `kvm`、`cpu_mode` 改为 `host-passthrough`，并执行 `systemctl restart openstack-nova-compute`。需要说明的是，`scripts/deploy-openstack-aio.sh` 在部署时已经内置了检测逻辑，若部署前就已开启嵌套虚拟化，脚本会自动写入 `virt_type = kvm` 与 `cpu_mode = host-passthrough`；对于已经以 `qemu` 类型创建的实例，切换配置后其运行中的域不会自动变为 KVM 域，通常需要规划停机窗口，通过重启、重建或重新创建实例使其以 KVM 类型启动，并验证实际生效的域类型可用 `virsh dumpxml` 中的 `<domain type='kvm'>` 确认。

在具备 KVM 的前提下，CPU 与内存的性能优化才有意义，常见手段包括 NUMA 亲和、CPU 绑核、大页内存与设备中断优化。NUMA 架构下每个 CPU 插槽有本地内存，跨节点访问延迟更高；可通过 `virsh nodeinfo`、`virsh capabilities` 与 `lscpu` 查看宿主机 NUMA 拓扑（本项目主机为 4 vCPU、无 NUMA 相关配置记录，当前未启用任何 NUMA 调优）。Nova 侧通过镜像属性或 flavor 额外规格（extra specs）表达调度与放置要求，例如 `hw:cpu_policy=dedicated` 表示专用 CPU、`hw:cpu_thread_policy` 控制超线程策略、`hw:mem_page_size` 指定大页、`hw:emulator_threads_policy=isolate` 隔离模拟器线程；这些属性需要配合 `nova.conf` 中 `[libvirt]` 段的相关 CPU 模型与 `cpu_dedicated_set` 等配置，并由 Placement 的定制资源（如 `CUSTOM_PINNED_CPU`）参与调度。由于本项目资源规模小、且运行在 TCG 模式下，引入绑核与专用 CPU 的收益有限，反而可能因资源碎片导致调度失败，因此仓库未启用这些配置；读者若在更大规模或 KVM 环境中实践，应将其视为扩展建议并结合压测验证。

超分方面，本项目的实际配置是 `cpu_allocation_ratio = 4.0`、`disk_allocation_ratio = 3.0`，`ram_allocation_ratio` 保持默认（未在脚本中设置，Nova 默认值为 1.5）。这两个比例的设置动因在第 2 章与第 3 章已经说明：4 vCPU 与 `local_gb=29` 的记账容量无法容纳三台 2C/20 GB 实例同时创建，调度会返回 `NoValidHost`；调整比例后调度器按 `total × ratio - used` 计算可用量，三台实例得以落地。这里从虚拟化角度再强调三点：其一，CPU 超分依赖的“分时复用”在 TCG 模式下效率远低于 KVM，vCPU 越多，QEMU 翻译与调度开销越大，因此 vCPU 超分比例在 TCG 环境应保守；其二，磁盘超分只在 qcow2 稀疏分配与按需写入的前提下成立，若实例大量写满磁盘，物理空间仍会耗尽；其三，内存超分与 swap 是一对伴生关系，本主机 6 GB 交换空间是为了避免 OOM，而不是鼓励长期换页，扩展建议是在 KVM 环境中再考虑内存气球与更低比例的 `ram_allocation_ratio`，并配合 Prometheus 对 `node_memory_MemAvailable`、swap 使用率与 QEMU 进程 RSS 建立告警观察。

除虚拟化层参数外，本项目还可以从系统与调度层面做不改变架构的优化，以下均属于扩展建议：在节点初始化阶段减少不必要的并行度，避免三台 TCG 虚拟机同时执行 apt 下载与安装导致磁盘与 CPU 争抢；对 `kubeadm init` 与镜像拉取设置合理的超时与重试，而不是误判为失败反复重启；调整 `vm.swappiness`、为 QEMU 进程设置合适的 OOM 优先级，避免内存紧张时关键进程被误杀；在监控中观察 QEMU 进程 CPU 使用率、主机负载、磁盘 IO 等待与网络吞吐，建立“TCG 基线性能”参照，从而在后续切换 KVM 后量化性能提升。优化必须遵循“先测量、再调整、后验证”的闭环，任何未经验证的参数都不应直接带入生产。

| 优化方向 | 当前项目状态 | 适用条件 | 建议（扩展） |
|---|---|---|---|
| 硬件虚拟化加速 | 未启用，`virt_type = qemu` | 宿主机暴露 VT-x/AMD-V 且存在 `/dev/kvm` | 开启嵌套虚拟化后改为 `kvm` 与 `host-passthrough` |
| CPU 模型 | `cpu_mode = none` | TCG 模式 | 切 KVM 后使用 `host-passthrough`，必要时评估迁移兼容性 |
| NUMA 与 CPU 绑核 | 未配置 | 多路 NUMA 宿主机、KVM 模式、低延迟业务 | 使用 `hw:cpu_policy=dedicated`、`hw:mem_page_size` 等并压测 |
| CPU/磁盘超分 | CPU 4.0、磁盘 3.0 | 调度记账不足时 | 保持保守，按实际使用率调整并监控 |
| 内存超分与气球 | 未配置，`ram_allocation_ratio` 默认 | KVM 环境且内存压力可控 | 评估气球机制与内存告警后再启用 |
| 磁盘与镜像缓存 | qcow2 + bind mount 至 `/data` | 当前环境 | 关注 `_base` 缓存与实例盘增长，定期清理无引用缓存 |
| 性能观测 | Prometheus + node_exporter + Grafana | 已有 | 增设 QEMU 进程、swap、IO 等待的基线与告警 |

表 4-5 虚拟化性能优化现状与扩展建议

## 4.8 与 OpenStack 计算节点的集成

把上述虚拟化知识与 OpenStack 结合，最直接的落点就是 `/etc/nova/nova.conf`。本项目由脚本生成的配置中，与虚拟化密切相关的字段包括：`[DEFAULT]` 段的 `compute_driver = libvirt.LibvirtDriver`、`instances_path = /var/lib/nova/instances`、`state_path = /var/lib/nova`、`resume_guests_state_on_host_boot = True`、`firewall_driver = nova.virt.firewall.NoopFirewallDriver`，以及调度脚本追加的 `cpu_allocation_ratio = 4.0` 与 `disk_allocation_ratio = 3.0`；`[libvirt]` 段的 `virt_type`、`cpu_mode`、`images_type = qcow2`；`[vnc]` 段的 `enabled = true`、`server_listen = 192.168.43.5`、`server_proxyclient_address = 192.168.43.5`、`novncproxy_base_url = http://192.168.43.5:6080/vnc_auto.html`；`[neutron]` 段的 `service_metadata_proxy = true` 与 `metadata_proxy_shared_secret`（实际值以占位符 `<META_SECRET>` 表示）；`[glance]` 段的 `api_servers = http://192.168.43.5:9292`。这些配置共同决定了实例由谁启动、用什么磁盘格式、暴露哪些设备、如何获取元数据以及如何被外部访问。

```ini
# /etc/nova/nova.conf 中与虚拟化相关的关键片段（示意，敏感值使用占位符）
[DEFAULT]
compute_driver = libvirt.LibvirtDriver
instances_path = /var/lib/nova/instances
state_path = /var/lib/nova
resume_guests_state_on_host_boot = True
firewall_driver = nova.virt.firewall.NoopFirewallDriver
cpu_allocation_ratio = 4.0
disk_allocation_ratio = 3.0
# 以下为脚本在有/无 KVM 时写入的变量取值
# 无 /dev/kvm: virt_type = qemu; cpu_mode = none
# 有 /dev/kvm: virt_type = kvm;  cpu_mode = host-passthrough

[libvirt]
virt_type = qemu
cpu_mode = none
images_type = qcow2

[vnc]
enabled = true
server_listen = 192.168.43.5
server_proxyclient_address = 192.168.43.5
novncproxy_base_url = http://192.168.43.5:6080/vnc_auto.html

[neutron]
service_metadata_proxy = true
metadata_proxy_shared_secret = <META_SECRET>

[glance]
api_servers = http://192.168.43.5:9292
```

从实例创建流程看，一次完整的计算请求会经历以下环节：`openstack server create` 携带 flavor、镜像、网络、固定 IP、config-drive 与 user-data 参数调用 Nova API；Nova API 在数据库中创建实例记录并依次经历调度、网络端口绑定（Neutron 分配固定 IP 与端口）、块设备准备、配置盘生成、libvirt 域定义与启动；调度阶段 Placement 按 flavor 与分配比例检查库存，如果库存不足会返回 `NoValidHost`；启动阶段 Nova Compute 调用 libvirt 定义域，libvirt 拉起 QEMU 进程并把实例磁盘、配置盘与虚拟网卡接入；实例启动后 cloud-init 读取配置盘完成初始化，Neutron 的 OVS Agent 把 tap 接到 `br-int` 并完成与 `br-ex` 或 VXLAN 的连通。三台 Kubernetes 节点的创建命令正是这一流程的实例：它们位于 `mm-2` 项目，使用 `k8s.node`（2C/2048 MB/20 GB）规格、`ubuntu-24.04-cloud` 镜像、provider 网络固定 IP `192.168.100.101`～`103`，并通过 `--property role=master` 或 `role=worker` 标注角色；`test-vm` 则使用 `m1.tiny`（1C/512 MB/1 GB）与 `cirros` 镜像，固定 IP `10.0.0.89` 并绑定浮动 IP `192.168.100.150`。

```bash
# 示意：三台 K8s 节点的实例创建命令（与 scripts/deploy-k8s-openstack.sh 第 5 步等价）
source /root/admin-openrc
export OS_PROJECT_NAME=mm-2
NET_ID=$(openstack network show provider -f value -c id)

for pair in "k8s-master:192.168.100.101:master" "k8s-worker1:192.168.100.102:worker" "k8s-worker2:192.168.100.103:worker"; do
  h=${pair%%:*}; rest=${pair#*:}; ip=${rest%%:*}; role=${rest##*:}
  openstack server create --flavor k8s.node --image ubuntu-24.04-cloud \
    --nic net-id="${NET_ID}",v4-fixed-ip="${ip}" --config-drive True \
    --user-data "/root/k8s/userdata-${h}.yaml" --property role="${role}" "$h"
done

# 验证虚拟化层与云资源状态
openstack server list --all-projects
openstack server show k8s-master -c status -c addresses -c properties -c flavor
openstack hypervisor list
openstack hypervisor stats show
openstack resource provider list
virsh -c qemu:///system list --all

# 主机重启后，实例自动恢复与节点状态检查
openstack server list --all-projects
sudo virsh -c qemu:///system list --all | grep instance- || true
kubectl --kubeconfig /root/kubeconfig get nodes -o wide
```

集成实践中还有几项已知限制与行为需要纳入运维预期。第一，`resume_guests_state_on_host_boot = True` 只对主机重启前处于 `RUNNING` 状态的实例生效，原本关机的实例不会被拉起；该配置默认值为 `False`，若不设置，主机重启后实例会全部变为 `SHUTOFF` 而不会自动恢复。第二，当前环境中的安全组不生效（`NoopFirewallDriver`），实例端口默认全通，网络访问控制主要依赖网络分段与主机侧 iptables；第三，单机 All-in-One 无高可用，主机也是单点，任何硬件或虚拟化平台故障都会导致所有实例与云服务同时不可用，适合实验与教学而不适合承载生产业务；第四，实例状态在 Nova 与 libvirt 两侧可能暂时不一致，排障时需同时核对 OpenStack 侧与 `virsh` 侧的输出，并查看 `/var/log/nova/nova-compute.log`、`/var/log/libvirt/qemu/<域名称>.log`、实例目录下的 `console.log`；第五，在 TCG 模式下，所有性能相关操作（如并行 apt 安装、kubeadm init、容器镜像拉取）的时间预期都应显著放宽，节点初始化脚本通过“后台 nohup 执行 + 日志标记轮询 + SSH 可达性”来适配这种慢速环境，而不是依赖固定等待时间。理解这些限制并结合第 2、3 章的资源配置与恢复机制，读者就能形成对虚拟化层“能做什么、不能做什么、如何验证”的完整认识。

## 本章小结

本章从虚拟化基本原理出发，逐层剖析了 OpenStack 计算节点背后的 QEMU、libvirt 与 cloud-init 体系。虚拟化分类部分明确了全虚拟化、半虚拟化、操作系统级虚拟化与硬件辅助虚拟化的区别，并厘清了 QEMU、KVM、libvirt 三者的职责：QEMU 负责模拟机器与设备，KVM 提供硬件辅助执行与内存虚拟化，libvirt 提供统一的域模型与管理接口；Nova 通过 `libvirt.LibvirtDriver` 调用 libvirt，libvirt 拉起名为 `instance-<UUID>` 的 QEMU 进程。本项目物理主机缺少 `/dev/kvm`，脚本自动选择 `virt_type = qemu` 与 `cpu_mode = none`，以 TCG 纯软件模拟运行实例，这一约束决定了性能预期、排障节奏与优化优先级。

CPU 与内存部分解释了硬件辅助虚拟化中的根/非根模式、VM Exit 与 EPT/NPT，以及 TCG 的翻译块缓存模型，指出 TCG 环境 QEMU 进程的内存开销可能显著高于客机规格，这正是 6 GB 交换空间与 `cpu_allocation_ratio = 4.0`、`disk_allocation_ratio = 3.0` 等资源配置的虚拟化背景。IO 部分重点介绍了 virtio 半虚拟化设备模型及其前后端协作方式，并结合本项目的 virtio 磁盘、virtio 网卡、tap/OVS 数据路径、串口控制台与 noVNC 图形控制台，说明了设备从客户机到宿主网络与存储的实际路径，同时提醒读者当前环境的 `NoopFirewallDriver` 限制。

镜像与配置注入部分讲解了 qcow2 的稀疏分配、写时复制、快照与 backing file 镜像链，说明了 Glance file 后端与 Nova `images_type = qcow2` 下的镜像缓存与实例盘关系，并给出 `qemu-img info --backing-chain`、`qemu-img check` 等运维手段；cloud-init 部分则结合配置盘与 user-data，解释了主机名、用户密钥、hosts、内核模块、sysctl、swap 关闭与静态网络的注入过程，总结了 DNS 缺失、`chpasswd` PAM 报错、`ssh.socket` 状态、配置盘遗漏等典型坑点。最后，本章讨论了 NUMA、绑核、超分与切换 KVM 等性能优化方向，明确区分“项目已实现”与“扩展建议”，并把虚拟化配置与 Nova 的计算节点集成、实例创建流程、主机重启恢复和已知限制串联起来，为后续云原生组件与平台层的深入实践奠定基础。

## 思考与实践

1. **架构辨析**：有同学认为“OpenStack 的虚拟机是 Docker 容器，所以不需要 QEMU”，也有同学认为“libvirt 就是虚拟机本身”。请结合本章对 QEMU、KVM、libvirt、Nova 职责的描述，分别指出这两种说法的错误之处，并画出或写出从 `openstack server create` 到 QEMU 进程启动的调用链。

2. **TCG 与 KVM 对比实验**：在不改变现有三台节点的前提下，查看 `/dev/kvm`、`/proc/cpuinfo` 中的 `vmx`/`svm` 标志以及 `/etc/nova/nova.conf` 中 `[libvirt]` 段配置，记录当前 `virt_type` 与 `cpu_mode`。阅读 `scripts/deploy-openstack-aio.sh` 第 6/9 步中的检测逻辑，说明如果未来开启了嵌套虚拟化，脚本会自动写入哪些值；如果手工把 `virt_type` 改为 `kvm`，需要重启哪些服务，以及已有实例可能需要怎样处理才能在 `virsh dumpxml` 中看到 `<domain type='kvm'>`。

3. **镜像链排查**：进入 `k8s-master` 对应的实例目录，使用 `qemu-img info --backing-chain disk` 查看镜像链，记录 `disk` 的虚拟大小、实际占用与 backing file 路径；解释为什么一个 20 GB 虚拟盘的 `disk` 文件只占用几 GB 甚至更少，以及如果误删 `/var/lib/nova/instances/_base/` 下的基础镜像会产生什么后果。再思考：若要导出一个不依赖 `_base` 的独立镜像，应使用什么命令。

4. **cloud-init 排障**：在 `k8s-worker1` 上执行 `cloud-init status --long`、`cloud-init query --all`（或查看 `/var/lib/cloud/instance/`），找出主机名、SSH 公钥、`/etc/hosts`、`/etc/modules-load.d/k8s.conf`、`/etc/sysctl.d/99-k8s.conf` 分别是哪些 user-data 字段产生的。若某次重装节点后发现 `/etc/hosts` 没有被写入，你会优先检查哪些环节（`--config-drive True`、user-data 文件是否存在、`manage_etc_hosts`、cloud-init 日志、配置盘内容）？

5. **性能与资源权衡**：假设把 `k8s.node` 规格从 2C/2 GB/20 GB 调整为 2C/4 GB/20 GB，请结合主机 15 GB 内存、约 6 GB 交换空间、三个 QEMU 进程在 TCG 下较高的内存开销，以及 `ram_allocation_ratio` 默认值未被修改等事实，估算是否可行；如果不可行，给出至少两种替代方案，并说明每种方案对超分比例、swap、实例数量或部署参数（如 `--skip-horizon`、`--skip-grafana`）的影响。

6. **综合运维（选做）**：在实验环境中模拟“实例在 OpenStack 侧显示 `ACTIVE`，但 `virsh list --all` 中对应域已关闭”的场景（可通过合适方式暂停或关闭域，并注意恢复），记录 `openstack server show`、`virsh dominfo`、`nova-compute.log` 与 QEMU 日志中的关键信息，说明你会如何安全恢复实例并避免绕过 Nova 造成状态不一致。随后总结一份“虚拟化层排障检查清单”，至少包含 OpenStack 侧、libvirt 侧、QEMU 进程与日志、实例目录与磁盘、网络端口五个方面。
