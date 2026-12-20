# 第 3 章 openEuler 与 Linux 系统工程基础

> 所属篇章：第一篇 基础与环境（第 1–5 章）

## 本章导读

第 1 章与第 2 章分别回答了“平台由哪些层次构成”与“平台部署在怎样的机器和网络上”两个问题。本章把视角下沉到操作系统层，讨论所有上层组件共同依赖的 Linux 系统基础：系统基线如何确定、主机名与时间如何配置、软件仓库为何必须与系统小版本匹配、systemd 如何托管 OpenStack 与监控服务、内核模块与 sysctl 参数如何支撑网桥转发、单网卡主机如何构建 provider 网络、防火墙与 SELinux 应如何处理、凭证与配置文件权限如何收敛，以及磁盘、挂载、交换空间与资源限制如何规划。这些内容看似零散，实际上构成了后续所有组件能够稳定启动、互相通信并在重启后恢复的共同底座。

本章的讨论始终围绕两条主线展开。第一条主线是“原理”，即 Linux 系统机制本身，例如 systemd 的单元类型与依赖排序、netfilter 的链与钩子、sysctl 参数与内核模块的关系、文件权限与最小权限原则。第二条主线是“落地”，即本项目脚本如何把这些机制固化为可重复执行的步骤，重点对照 `scripts/deploy-openstack-aio.sh`、`scripts/01-prep.sh`、`scripts/02-infra.sh`、`scripts/ovs-provider-up.sh`、`scripts/k8s/common.sh`、`platform/k8s/cloudops-agent.service` 等真实文件。两条主线相互印证，使读者既能在原理层面解释现象，又能在代码层面定位问题。

**学习目标**

- 掌握 openEuler 24.03 LTS-SP2 的系统基线识别方法，理解仓库小版本不匹配引发的依赖冲突根因。
- 理解 systemd 单元的常见类型与依赖关系，能够解释 `ovs-provider.service` 与 `cloudops-agent.service` 的设计意图。
- 掌握 `br_netfilter`、`overlay` 内核模块以及 `ip_forward`、`rp_filter`、`bridge-nf-call-iptables` 等 sysctl 参数在虚拟网络与容器网络中的作用。
- 理解单网卡条件下通过 OVS 网桥、veth 对与 iptables 构建 provider 网络与 NAT 的完整数据路径。
- 掌握防火墙、SELinux、文件权限与访问控制的实验环境策略，并清楚其与生产安全基线的差距。
- 能够依据脚本与系统命令排查主机名解析、时间同步、端口监听、挂载失效与资源不足等系统层问题。

**关键词**：openEuler 24.03、systemd、dnf 仓库、SP 小版本、内核模块、sysctl、网桥、openvswitch、SELinux、firewalld、chrony、文件权限、挂载、交换空间

## 3.1 操作系统基线与版本识别

本项目选择 openEuler 24.03 LTS-SP2 作为物理主机的操作系统，内核版本为 `6.6.0-98.0.0.103.oe2403sp2.x86_64`，主机名为 `openstack.localdomain`，管理地址为 `192.168.43.5/24`，网卡名为 `ens33`。`scripts/deploy-openstack-aio.sh` 的文件头说明其面向“openEuler 24.03 LTS（含 SP1/SP2/SP3）”单机 All-in-One 部署，这意味着脚本并非只服务于单一小版本，而是需要在多个 LTS 小版本之间自适应。理解这一点非常关键，因为 openEuler 的仓库按“大版本 + 小版本”组织目录，例如 `openEuler-24.03-LTS-SP2`、`openEuler-24.03-LTS`，不同小版本之间的基础库版本并不完全兼容。

openEuler 的仓库布局大致分为三层：`OS` 目录提供核心系统软件包，`everything` 目录提供完整软件集合，`EPOL/main` 提供扩展软件包，其中 EPOL 的 `multi_version` 子目录承载 OpenStack 等独立生命周期的组件版本。对于 OpenStack Antelope（2023.1），本项目使用的仓库地址形如 `https://<MIRROR>/openeuler/<REPO_BASE>/EPOL/multi_version/OpenStack/Antelope/<ARCH>`。RPM 之间的依赖是严格版本化的，如果系统安装的是 SP2 的 `systemd`，却从 base LTS 仓库安装 `libvirt-daemon-driver-qemu`，包管理器会尝试安装 base LTS 版本的 `systemd-container`，与已安装的 SP2 `systemd` 发生版本冲突，表现为整批事务失败、Nova 或 libvirt 组件装不上。

项目对这一问题的处理方式是“识别系统小版本，再选择仓库根目录”。脚本中的 `detect_repo_base()` 函数首先执行 `rpm -q --qf '%{VERSION}' systemd`，读取 `systemd` 包版本号；在 openEuler 24.03 上该版本号形如 `255-43.oe2403sp2`，带有 `sp1`、`sp2`、`sp3` 之类的小版本后缀。函数根据后缀拼接候选仓库列表：SP3 依次尝试 `openEuler-24.03-LTS-SP3`、`openEuler-24.03-LTS-SP2`、`openEuler-24.03-LTS`；SP2 依次尝试 `openEuler-24.03-LTS-SP2`、`openEuler-24.03-LTS`；SP1 依次尝试 `openEuler-24.03-LTS-SP1`、`openEuler-24.03-LTS`；无法判断时依次尝试 `openEuler-24.03-LTS` 与 `openEuler-24.03-LTS-SP2`。随后函数使用 `curl -sfI --max-time 10` 检查候选仓库的 `repodata/repomd.xml` 是否存在，第一个可访问的候选即为选定的仓库根目录。这种“先探测可用性、再回退”的策略，使同一份脚本能够覆盖多个小版本环境。

| 基线项 | 当前实验环境取值 | 识别或验证方法 | 工程意义 |
|---|---|---|---|
| 操作系统 | openEuler 24.03 LTS-SP2 | `cat /etc/openEuler-release`、`hostnamectl` | 决定 dnf 仓库路径与软件包基线 |
| 内核版本 | `6.6.0-98.0.0.103.oe2403sp2.x86_64` | `uname -r` | 决定可用内核模块与网络特性 |
| systemd 包版本 | 形如 `255-43.oe2403sp2` | `rpm -q --qf '%{VERSION}' systemd` | `detect_repo_base()` 的判定依据 |
| 架构 | `x86_64` | `uname -m`、脚本变量 `ARCH` | 拼接仓库 URL 的架构段 |
| 主机名与管理 IP | `openstack.localdomain` / `192.168.43.5` | `hostname -f`、`ip route get 1.1.1.1` | 所有服务 endpoint 与控制面地址 |
| 虚拟化能力 | 无 `/dev/kvm` | `ls -l /dev/kvm`、`grep -E '(vmx\|svm)' /proc/cpuinfo` | 决定 Nova 使用 `qemu` 还是 `kvm` |
| 安全状态 | firewalld 关闭、SELinux permissive | `systemctl is-active firewalld`、`getenforce` | 实验环境策略，生产需重新评估 |
| 时间同步 | chronyd 运行 | `systemctl is-active chronyd`、`chronyc tracking` | 保障 Token 与服务签名有效 |

表 3-1 操作系统基线与识别方法

在实际操作中，版本识别还可以借助一组常用命令完成。下面的命令覆盖发行版、内核、systemd、仓库与网络接口等基础信息，建议在接管任何一台机器时首先执行并留存输出：

```bash
# 发行版与架构
cat /etc/openEuler-release 2>/dev/null || cat /etc/os-release
uname -a; uname -m

# 包管理器与 systemd 版本（仓库小版本判定依据）
rpm -q --qf 'systemd version: %{VERSION}\n' systemd
dnf --version
rpm -qi openstack-nova-compute 2>/dev/null | head -8

# 主机名、地址与路由
hostnamectl
hostname -f
ip -4 -br addr
ip route get 1.1.1.1

# 虚拟化与安全状态
ls -l /dev/kvm 2>/dev/null || echo "NO /dev/kvm"
getenforce 2>/dev/null || echo "SELinux status unavailable"
systemctl is-active firewalld 2>/dev/null || true
```

需要强调的是，版本基线并不是一个静态事实，而是一个需要在部署前主动确认、部署后持续核对的前提。仓库小版本错配、内核升级导致模块路径变化、`dnf update` 意外升级了运行中的 `libvirt` 或 `qemu` 包，都会让原本正常的平台出现异常。因此脚本在仓库配置完成后并未直接进入安装，而是通过 `dnf list --available openstack-keystone` 做了一次“仓库里确实存在目标包”的校验，失败即中止并提示仓库地址可能不对。这种“在安装前验证软件源可用性”的思路，值得在其他自动化脚本中复用。

## 3.2 系统预配：主机名、时间、依赖与软件源

系统预配位于一键脚本的第 2/9 步“系统环境准备（主机名/SELinux/防火墙/内核参数/依赖）”，同时也在 `scripts/01-prep.sh` 中以独立脚本的形式存在。预配的核心目标是让主机具备“可被 OpenStack 正确识别、能够解析自身名称、服务之间时间一致、配置文件权限可控、网络转发能力就绪”的基础状态。本节先讨论主机名与名称解析、时间同步与基础依赖，软件源的组织方式在上一节已经说明，此处只补充备份与缓存清理的操作细节。

主机名通过 `hostnamectl set-hostname "$HOST_FQDN"` 设置，默认值为 `openstack.localdomain`，可通过环境变量 `HOST_FQDN` 覆盖。设置主机名并不等于名称可解析，脚本随后检查 `/etc/hosts` 中是否存在该 FQDN 的映射，若不存在则追加一行 `${MGMT_IP} ${HOST_FQDN} openstack`，在实验环境中即 `192.168.43.5 openstack.localdomain openstack`。这一步看似简单，却直接影响 Keystone、Nova、Neutron、Glance 等组件的服务注册与回调：所有 endpoint 都指向 `http://192.168.43.5:端口`，而服务进程在内部通信或生成链接时可能使用主机名，若本机无法解析自身 FQDN，就会出现认证地址不可达、元数据服务访问失败或仪表盘跳转异常。脚本使用 `grep -qE "[[:space:]]${HOST_FQDN}([[:space:]]|$)"` 判断已有条目，避免把注释行或前缀相同的其他主机名误判为已存在，也避免了重复执行时不断追加重复行。

时间同步由 chrony 提供。脚本执行 `dnf install -y chrony` 并 `systemctl enable --now chronyd`，`scripts/01-prep.sh` 中也保留了相同的步骤，验证清单 `scripts/09-verify.sh` 的 systemd 自启检查列表里同样包含 `chronyd`。OpenStack 的 Keystone 令牌带有签发与过期时间，Nova、Neutron 等服务的签名与消息队列通信也依赖时间戳一致；如果主机时间偏差过大，可能出现令牌刚签发即过期、服务间签名校验失败等难以定位的问题。在物理主机上，所有服务与虚拟机运行在同一台主机内，主机与客户机的时间一致性主要取决于主机自身时间是否准确；因此保持 chronyd 运行并定期执行 `chronyc tracking` 查看偏移，是成本最低的预防措施。

基础依赖的安装需要特别留意 openEuler 仓库中缺失的软件包。一键脚本中的 `BASE_PKGS` 变量包含 `python3`、`python3-devel`、`python3-pip`、`gcc`、`make`、`libffi-devel`、`openssl-devel`、`wget`、`curl`、`tar`、`vim`、`net-tools`、`iproute`、`iputils`、`bridge-utils`、`conntrack-tools`、`ipset`、`python3-PyMySQL`、`python3-mod_wsgi` 与 `qemu-img`，脚本随后通过 `rpm -q python3 python3-mod_wsgi` 校验两个必需包是否安装成功，其余缺失只做告警并继续。这里有一个被仓库文档反复强调的细节：openEuler 源中没有 `crudini` 包，而 `crudini` 是许多 OpenStack 文档中用于读写 ini 配置的常用工具；如果把它放进同一条 `dnf install` 命令，包管理器会因为无法满足某个包名而让整批事务失败，导致本应安装成功的依赖也全部未安装。一键脚本因此完全移除了 `crudini`，所有 ini 配置都改用 heredoc 直接覆盖写入，并用 shell 变量在写入时替换密码、地址等参数。早期分步脚本 `scripts/01-prep.sh` 的安装列表里仍然保留了 `crudini`，并在命令末尾加了 `|| true`；这也解释了为什么在只有分步脚本的环境里需要额外确认依赖是否真的安装成功。对读者的启示是：自动化脚本中的“忽略错误”必须谨慎使用，`|| true` 适用于确实可选的包，而不适用于可能连带让整批事务失败的可选包。

`conntrack-tools` 与 `ipset` 是 Neutron 的常用依赖，`python3-mod_wsgi` 是 Apache httpd 承载 Python Web 服务的基础，`qemu-img` 用于镜像处理与配置盘构建。若某个命令提示 `command not found`，可回到这个包列表判断是哪一项依赖缺失。

软件源配置的持久化与清理同样由脚本完成。脚本在写入新仓库文件前，会创建 `/etc/yum.repos.d/backup` 目录，并把原有的 `/etc/yum.repos.d/openEuler.repo` 移动到该目录下并附加时间戳后缀，避免覆盖用户原有配置；随后写入 `/etc/yum.repos.d/openEuler.repo` 与 `/etc/yum.repos.d/openstack-antelope.repo` 两个文件，前者包含 `openEuler`、`openEuler-everything`、`openEuler-EPOL` 三个仓库段，后者只包含 `openEuler-OpenStack-Antelope` 一个仓库段。默认镜像站为 `https://mirrors.huaweicloud.com`，可通过环境变量 `MIRROR` 覆盖；如果镜像站不可用，脚本会回退到 `https://repo.openeuler.org`；如果 Antelope 仓库在选定小版本下不存在，还会尝试回退到 base LTS 的 EPOL 目录。仓库文件写入后执行 `dnf clean all` 清理缓存，再执行 `dnf makecache -y` 重新拉取元数据，最后用 `openstack-keystone` 是否存在做一次快速验证。脚本生成的仓库配置中 `gpgcheck=0` 是为了在实验环境中避免 GPG 密钥导入问题；在生产环境中应改为 `gpgcheck=1` 并导入可信公钥，这一点在 3.6 节还会从安全基线角度讨论。

```ini
# /etc/yum.repos.d/openEuler.repo（由 deploy-openstack-aio.sh 生成，此处省略 MIRROR 具体值）
[openEuler]
name=openEuler openEuler-24.03-LTS-SP2
baseurl=https://<MIRROR>/openeuler/openEuler-24.03-LTS-SP2/OS/x86_64/
enabled=1
gpgcheck=0

[openEuler-EPOL]
name=openEuler openEuler-24.03-LTS-SP2 EPOL
baseurl=https://<MIRROR>/openeuler/openEuler-24.03-LTS-SP2/EPOL/main/x86_64/
enabled=1
gpgcheck=0

# /etc/yum.repos.d/openstack-antelope.repo
[openEuler-OpenStack-Antelope]
name=openEuler OpenStack Antelope
baseurl=https://<MIRROR>/openeuler/openEuler-24.03-LTS-SP2/EPOL/multi_version/OpenStack/Antelope/x86_64/
enabled=1
gpgcheck=0
```

## 3.3 systemd 服务模型与关键单元

本项目的所有常驻组件都以 systemd 单元的形式管理，理解 systemd 是读懂部署脚本与排查服务故障的前提。systemd 以单元（unit）为管理对象，常见类型包括：`.service` 表示后台服务或一次性任务；`.target` 表示同步点或状态集合（如 `multi-user.target`、`network-online.target`）；`.socket` 表示套接字激活；`.timer` 表示定时任务；`.mount` 表示挂载点；`.path` 表示路径监控。每个单元由 `[Unit]`、`[Service]`（或对应类型段）与 `[Install]` 三个主要段落构成，分别描述“依赖与排序关系”“如何启动与停止”“如何被 enable”。

systemd 的依赖关系由 `Requires`、`Wants`、`BindsTo` 等指令表达，排序关系由 `After`、`Before` 表达。需要区分二者：`Wants` 只表示“希望同时启动”，即使被依赖单元启动失败也不会阻止当前单元；`Requires` 则更强，被依赖单元失败会导致当前单元失败；`After` 只决定启动顺序，不决定是否启动。`scripts/deploy-openstack-aio.sh` 生成的 `ovs-provider.service` 是一个很好的例子：它声明 `After=openvswitch.service network-online.target`，含义是等 Open vSwitch 与网络就绪之后再执行；“就绪”本身由 `Wants=network-online.target` 推动网络等待目标。由于该单元只负责一次性配置网桥、veth 对、地址与 iptables 规则，因此使用 `Type=oneshot`，并设置 `RemainAfterExit=yes`，使脚本执行完毕后 systemd 仍将其视为 active，便于统一检查状态，也避免 dependent 单元误以为它已退出。`[Install]` 段中的 `WantedBy=multi-user.target` 表示当执行 `systemctl enable` 时，unit 会被链接到 `multi-user.target.wants` 目录，从而在开机进入多用户模式时自动启动。

| 单元名称 | 类型/关键指令 | 作用 | 关键配置或位置 |
|---|---|---|---|
| `mariadb` | 常驻服务 | OpenStack 各服务数据库（7 个库） | `/etc/my.cnf.d/openstack.cnf`，监听 `192.168.43.5:3306` |
| `rabbitmq-server` | 常驻服务 | 服务间消息队列 | 管理插件 `rabbitmq_management`，端口 15672 |
| `memcached` | 常驻服务 | Keystone Token 等缓存 | `/etc/sysconfig/memcached`，`-m 512 -c 4096` |
| `httpd` | 常驻服务 | 承载 Keystone(5000)、Placement(8778)、Horizon(80) | `/etc/httpd/conf.d/wsgi-keystone.conf` 等 |
| `openvswitch` | 常驻服务 | 提供 `br-int`、`br-ex` 与 OVS 流表 | OVS 3.2.1 |
| `ovs-provider` | oneshot，`RemainAfterExit=yes` | 重建 provider 网络与重放端口映射 | `/usr/local/sbin/ovs-provider-up.sh`、`/etc/openstack-fip-nat.rules` |
| `libvirtd` | 常驻服务 | 管理 QEMU 虚拟机生命周期 | `virt_type=qemu`、`cpu_mode=none` |
| `openstack-nova-api` 等 5 个 Nova 单元 | 常驻服务 | 计算 API、调度、编排、VNC 代理、计算代理 | `/etc/nova/nova.conf`，8774/8775/6080 |
| `neutron-server`、`neutron-openvswitch-agent`、`neutron-dhcp-agent`、`neutron-l3-agent`、`neutron-metadata-agent` | 常驻服务 | 网络 API 与四类网络代理 | `/etc/neutron/neutron.conf`、`ml2_conf.ini` 等 |
| `openstack-glance-api` | 常驻服务 | 镜像上传与下载 | `file` 后端，`/var/lib/glance/images`，9292 |
| `chronyd` | 常驻服务 | 时间同步 | 开机自启 |
| `prometheus`、`alertmanager`、`grafana-server`、`node_exporter`、`openstack-exporter` 等 | 常驻服务 | 监控、告警、可视化与指标采集 | `/etc/prometheus/`、9090/9093/3000/9100/9180 |
| `cloudops-agent` | 常驻服务，`Restart=always`、`RestartSec=3` | 主机侧指标采集、日志聚合与备份管理 | `/opt/cloudops-agent/agent.py`，9199，`AGENT_TOKEN` 鉴权 |

表 3-2 关键 systemd 单元一览

监控栈与云管平台的单元设计同样值得说明。监控组件中，Prometheus、Alertmanager、Grafana 由 RPM 包自带或脚本生成的 unit 托管，node_exporter 与 openstack-exporter 则以 systemd 服务常驻，开机自启；openstack-exporter 还通过启动参数显式禁用了未部署的服务（如 volume、object-store、load-balancer 等），避免它在抓取时反复报错。云管平台的主机 Agent 不在 Kubernetes 内运行，而是以 `platform/k8s/cloudops-agent.service` 安装为 systemd 服务，其单元声明 `After=network.target mariadb.service rabbitmq-server.service`，含义是在网络与两项基础中间件之后启动；服务类型为 `Type=simple`，设置 `Restart=always` 与 `RestartSec=3`，意味着 Agent 进程异常退出后 3 秒自动重启，具备基本的自愈能力；环境变量中指定 `AGENT_PORT=9199`、`BACKUP_DIR=/data/backup` 以及用于接口鉴权的 `AGENT_TOKEN`（仓库中为占位配置，部署时应替换为真实密钥，本书不展示具体值）。Agent 的安装与启动由 `platform/deploy-platform.sh` 第 2 步完成，脚本在复制程序与 unit 文件后执行 `systemctl daemon-reload`、`systemctl enable --now cloudops-agent`，并通过调用本机健康接口确认服务可用。

与 systemd 配合最频繁的两条排障命令是 `systemctl` 与 `journalctl`。`systemctl status <unit>` 显示单元当前状态、主进程、最近日志与启用状态；`systemctl is-enabled` 与 `systemctl is-active` 分别回答“是否开机自启”和“当前是否运行”，脚本 `scripts/09-verify.sh` 正是用这两个命令的组合对 19 个关键单元做了一次总览。需要注意，`is-active` 返回 `active` 只代表服务进程在运行，并不代表服务已完成初始化或接口可用：例如 Nova Compute 需要在启动后向 Placement 完成资源提供者上报、向消息队列注册并加入 cell，Neutron Agent 需要完成心跳上报后才在 `openstack network agent list` 中显示 `alive`。因此脚本在 `systemctl start` 之后往往配合端口探测、HTTP 探测或数据库/消息队列探活循环，而不是只检查 systemd 状态。

```bash
# 查看单元启用状态与运行状态（scripts/09-verify.sh 的方式）
for s in mariadb rabbitmq-server memcached httpd openvswitch ovs-provider \
         neutron-server neutron-openvswitch-agent neutron-dhcp-agent neutron-l3-agent neutron-metadata-agent \
         libvirtd openstack-nova-api openstack-nova-scheduler openstack-nova-conductor openstack-nova-novncproxy openstack-nova-compute \
         openstack-glance-api chronyd; do
  printf '%-38s %s\n' "$s" "$(systemctl is-enabled $s 2>/dev/null)/$(systemctl is-active $s 2>/dev/null)"
done

# 查看单元定义与依赖（以 ovs-provider 为例）
systemctl cat ovs-provider.service
systemctl list-dependencies ovs-provider.service

# 查看启动失败原因与日志
systemctl status openstack-nova-compute --no-pager
journalctl -u openstack-nova-compute -n 80 --no-pager
journalctl -u ovs-provider -b --no-pager
journalctl -p err -b --no-pager | tail -50
```

当修改了 unit 文件（例如调整 `cloudops-agent.service` 的环境变量）后，必须先执行 `systemctl daemon-reload` 让 systemd 重新读取磁盘上的定义，再执行 `systemctl restart`；如果只用 `restart` 而不 `daemon-reload`，旧定义仍会留在内存中，这是实际排障中非常容易忽略的细节。此外，`systemctl enable` 只创建开机启动链接，不会立即启动服务；`systemctl enable --now` 才等价于同时 enable 与 start。脚本中大量使用 `enable --now` 并把输出重定向到日志，正是为了让服务在安装完成的那一刻就进入运行并开机自启的状态。

## 3.4 内核模块与 sysctl 参数

Linux 内核通过可加载模块扩展功能，网络虚拟化尤其依赖 `br_netfilter`、`overlay`、`veth`、`8021q` 等模块。在 OpenStack All-in-One 主机上，Neutron 使用 Linux bridge 与 Open vSwitch 的混合数据路径，L3 与 DHCP 命名空间需要三层转发，iptables 需要过滤经过网桥的流量，因此必须确保相应模块已加载且参数正确。脚本 `scripts/deploy-openstack-aio.sh` 与 `scripts/01-prep.sh` 采用同一组配置：写入 `/etc/sysctl.d/99-openstack.conf`，加载 `br_netfilter` 并记录到 `/etc/modules-load.d/openstack.conf`，最后执行 `sysctl --system` 使全部 sysctl 配置文件生效，并检查 `/proc/sys/net/ipv4/ip_forward` 是否等于 `1`。

这组配置包含五个参数，各自解决不同问题。`net.ipv4.ip_forward = 1` 开启 IPv4 转发，是路由器命名空间、浮动 IP 转发与主机充当网关的基础；没有它，即使 iptables 规则正确，内核也不会转发不属于本机的数据包。`net.ipv4.conf.all.rp_filter = 0` 与 `net.ipv4.conf.default.rp_filter = 0` 关闭反向路径过滤；在存在非对称路由或多网卡、多网桥的环境中，反向路径过滤会检查入包源地址是否可通过入接口回程，若不通过则丢弃数据包，而租户网络经 VXLAN、provider 网络经 veth 与网桥转发，路径并非总是对称的，关闭该选项可以避免正常流量被误丢弃。`net.bridge.bridge-nf-call-iptables = 1` 与 `net.bridge.bridge-nf-call-ip6tables = 1` 开启“桥接流量经过 iptables 过滤”的能力，使 iptables 的 FORWARD 与 nat 规则能够作用于二层网桥转发报文；其中 `br_netfilter` 模块必须先行加载，否则 `/proc/sys/net/bridge/` 目录不存在，这两个 sysctl 键无法写入，配置会静默失败。

`br_netfilter` 的加载顺序在脚本中被明确处理：先 `modprobe br_netfilter`，再把模块名写入 `/etc/modules-load.d/openstack.conf`，最后执行 `sysctl --system`。前者只影响当前运行的内核，后者才能保证重启后内核在启动早期自动加载模块，使两个 bridge sysctl 键可以正常写入。对于 `overlay` 模块，容器运行时 containerd 与 Kubernetes 的 overlayfs 存储驱动依赖它，Ubuntu 节点上的 `scripts/k8s/common.sh` 因此显式执行 `modprobe overlay` 与 `modprobe br_netfilter`，再执行 `sysctl --system`，部署后可用 `sysctl net.ipv4.ip_forward net.bridge.bridge-nf-call-iptables` 核对实际取值。

| 参数或模块 | 推荐值/状态 | 主要用途 | 不生效时的典型现象 |
|---|---|---|---|
| `br_netfilter` 模块 | 已加载，`modules-load.d/openstack.conf` 持久化 | 让网桥流量进入 iptables 过滤 | `bridge-nf-call-iptables` 键不存在，Neutron 安全组与 NAT 行为异常 |
| `overlay` 模块 | 已加载 | 容器分层文件系统 | containerd 或 kubelet 启动时报 overlay 存储驱动错误 |
| `net.ipv4.ip_forward` | `1` | 三层转发与路由 | 路由器命名空间、浮动 IP、NAT 均无法转发 |
| `net.ipv4.conf.all.rp_filter` / `default.rp_filter` | `0` | 关闭反向路径校验 | 非对称路径流量被丢弃，表现为“偶发不通” |
| `net.bridge.bridge-nf-call-iptables` | `1` | 桥接报文经过 iptables | 桥接口上的 FORWARD/nat 规则不命中 |
| `net.bridge.bridge-nf-call-ip6tables` | `1` | 桥接 IPv6 报文经过 ip6tables | 与上一条同理，涉及 IPv6 时出现 |

表 3-3 关键内核模块与 sysctl 参数

Kubernetes 节点的网络参数还包含一项与 OpenStack 主机不同的设置：swap 必须关闭。kubelet 默认要求节点禁用 swap，否则可能直接启动失败或行为不稳定；`scripts/k8s/common.sh` 因此执行 `swapoff -a`，并用 `sed -i '/swap/d' /etc/fstab` 删除 fstab 中的 swap 条目，防止重启后 swap 重新启用。这里的对比很有价值：物理主机需要 swap 来缓冲 15 GB 内存下多个 QEMU 进程的压力，而 Kubernetes 节点是运行在 QEMU 内的虚拟机，其自身系统盘与内存由主机侧统一调度，节点内关闭 swap 既符合 kubelet 要求，也避免了嵌套换页带来的性能灾难。与此同时，`common.sh` 还关闭了 Ubuntu 默认的 ufw 防火墙（`systemctl disable --now ufw`），因为 Kubernetes 所需的 FORWARD、CNI 与 Service 转发规则与 ufw 的默认策略容易冲突，容器网络的规则应由 kube-proxy、Flannel 与 iptables 统一管理。

验证内核参数时，应同时检查运行时取值与持久化配置，避免重启后失效。下面的命令可用于主机侧的快速核对：

```bash
# 运行时取值
sysctl net.ipv4.ip_forward \
       net.ipv4.conf.all.rp_filter \
       net.ipv4.conf.default.rp_filter \
       net.bridge.bridge-nf-call-iptables \
       net.bridge.bridge-nf-call-ip6tables

# 持久化配置与模块
cat /etc/sysctl.d/99-openstack.conf
cat /etc/modules-load.d/openstack.conf
lsmod | grep -E '^(br_netfilter|overlay|openvswitch|vxlan)'

# 若某一项未生效，手动加载模块并重放 sysctl
modprobe br_netfilter && sysctl --system | tail -20
# 查看是否有配置项被忽略或写入失败
sysctl --system 2>&1 | grep -iE 'error|cannot|unknown' || true
```

需要提醒的是，`sysctl --system` 会按目录与文件名顺序加载 `/etc/sysctl.d/` 下的所有配置，后加载的同名键会覆盖先加载的值，因此排障时应以 `sysctl <key>` 的运行时取值为准，必要时用 `systemd-sysctl --cat-config` 查看完整的生效配置来源。

## 3.5 单网卡下的 provider 网络工程

OpenStack 的标准部署通常要求至少两块物理网卡，一块用于管理网，一块作为 provider 网络或外部网络的物理出口。本项目只有一块网卡 `ens33`，它承载管理网 `192.168.43.0/24`，虚拟机与管理机之间的 SSH、Horizon、监控访问都依赖它。如果为了构建 provider 网络而把 `ens33` 直接加入 OVS 网桥 `br-ex`，主机自身的 IP 地址就需要迁移到网桥上，管理连接会中断，且 OVS 配置出错时容易把主机“锁”在网络之外。项目的方案是“不动物理网卡，用 veth 对构造虚拟上联口”：`br-ex` 是一个独立的 OVS 网桥，`veth-ex` 加入 `br-ex` 作为网桥的上联端口，`veth-host` 是与 `veth-ex` 成对的内核侧接口，由内核持有 provider 网络网关地址 `192.168.100.1/24`。这样数据面在 OVS 侧完成虚拟二层交换，三层路由与 NAT 由 Linux 内核承担，物理网卡 `ens33` 完全不受影响。

```text
                 物理主机（管理网 192.168.43.5/24，ens33）
 ┌───────────────────────────────────────────────────────────────────┐
 │  管理机/外网                                                        │
 │      │                                                             │
 │      │  192.168.43.5:2223 / 16443 / 30080 / 30443 / 30888 (DNAT)    │
 │      ▼                                                             │
 │  内核 netfilter（nat PREROUTING/OUTPUT/POSTROUTING + FORWARD）      │
 │      │                                                             │
 │      │  MASQUERADE（192.168.100.0/24 -> ens33）                     │
 │      ▼                                                             │
 │  veth-host (192.168.100.1/24)  <── veth pair ──>  veth-ex           │
 │                                                   │                │
 │                                        OVS 网桥 br-ex               │
 │                                                   │                │
 │                                 Neutron OVS Agent: br-int <-> br-ex │
 │                                                   │                │
 │                       虚拟机网卡 tap（三台 K8s 节点 / test-vm）      │
 └───────────────────────────────────────────────────────────────────┘
```

*图 3-1 单网卡 provider 网络拓扑*

上述结构由 `/usr/local/sbin/ovs-provider-up.sh` 落地，脚本的每一步都是幂等的：`ovs-vsctl br-exists br-ex || ovs-vsctl add-br br-ex` 确保网桥存在；`ip link show veth-ex || ip link add veth-ex type veth peer name veth-host` 创建 veth 对并设 up；`ovs-vsctl list-ports br-ex | grep -qx veth-ex || ovs-vsctl add-port br-ex veth-ex` 把 `veth-ex` 加入网桥，注意这里用 `grep -qx` 做整行精确匹配而不是子串匹配，避免把名字含 `veth-ex` 的其他端口误判为已存在；`ip addr show veth-host | grep -q 192.168.100.1/24 || ip addr add 192.168.100.1/24 dev veth-host` 配置网关地址；随后写入 `POSTROUTING` 的 MASQUERADE 规则，把源地址属于 `192.168.100.0/24` 且目的地址不在该网段的流量伪装为 `ens33` 的地址发出，并在 `FORWARD` 链双向放行该网段；最后读取 `/etc/openstack-fip-nat.rules` 重放端口映射。结合 3.4 节开启的 `ip_forward = 1`，一个报文从虚拟机发出后，会依次经过 veth 对进入内核、命中 MASQUERADE 后从 `ens33` 发出；反向流量则由 conntrack 自动做连接跟踪与反向转换。

在 Neutron 侧，provider 网络通过配置与控制面命令完成映射。`/etc/neutron/plugins/ml2/ml2_conf.ini` 中设置 `type_drivers = flat,vlan,vxlan`、`tenant_network_types = vxlan`、`mechanism_drivers = openvswitch`、`flat_networks = provider`、`vni_ranges = 1:1000`；`/etc/neutron/plugins/ml2/openvswitch_agent.ini` 中设置 `bridge_mappings = provider:br-ex`、`local_ip = 192.168.43.5`、`tunnel_types = vxlan`。这意味着名为 `provider` 的物理网络被映射到 OVS 网桥 `br-ex`，而租户网络使用 VXLAN 隧道，隧道端点地址由 `local_ip` 指定，在本机就是管理地址 `192.168.43.5`，VXLAN 端口 4789 的流量经 `ens33` 发出。控制面上，脚本执行 `openstack network create --share --external --provider-physical-network provider --provider-network-type flat provider` 创建共享的外部扁平网络，再用 `openstack subnet create --network provider --no-dhcp --subnet-range 192.168.100.0/24 --gateway 192.168.100.1 --allocation-pool start=192.168.100.100,end=192.168.100.200 provider-subnet` 创建关闭 DHCP 的子网，地址池专供浮动 IP 与路由器网关端口使用。关闭 DHCP 是有意为之：provider 网络是手工规划的静态地址段，虚拟机创建时通过固定 IP 明确指定地址，不需要 dnsmasq 分配，从而避免 DHCP 服务意外分配出与规划冲突的地址。

浮动 IP 与端口映射的配合是这一网络工程的延伸。租户虚拟机（如 `test-vm`）位于 VXLAN 租户网络 `10.0.0.0/24`，通过名为 `router` 的路由器接入外部网络 `provider`，路由器的外部网关端口会从地址池中占用一个地址；`openstack floating ip create provider` 再从池中分配一个浮动 IP（如 `192.168.100.150`）并关联到实例，Neutron 的 L3 Agent 负责在路由器命名空间中完成浮动 IP 的 DNAT/SNAT。管理员在主机上执行 `/usr/local/sbin/fip-nat.sh 192.168.100.150 2222 22` 后，`fip-nat.sh` 同时向 `PREROUTING` 与 `OUTPUT` 链写入主机侧 DNAT 规则、在 `POSTROUTING` 为目标写 MASQUERADE、在 `FORWARD` 放行目标端口，并把映射记录到 `/etc/openstack-fip-nat.rules`。这里存在两层 NAT：主机层把 `192.168.43.5:2222` 转换到浮动 IP 的 22 端口，Neutron 路由器再把发往浮动 IP 的流量转换到实例的固定 IP；两层转换叠加后，管理机就能通过主机端口直接登录租户网络内的虚拟机。由于 L3 Agent 配置中 `external_network_bridge =` 为空、`agent_mode = legacy`，外部网络流量由路由器命名空间与 OVS 流表处理，不需要在 `br-ex` 上预留专属的网关端口，这也是单网卡扁平网络配置相对简洁的原因。

```bash
# 查看 OVS 网桥、端口与 veth 对状态
ovs-vsctl show
ovs-vsctl list-ports br-ex
ip -d link show veth-ex; ip -d link show veth-host
ip -4 addr show veth-host

# 查看 provider 网络地址与内核转发表
ip route show dev veth-host
iptables -t nat -S POSTROUTING | grep 192.168.100.0/24
iptables -S FORWARD | grep 192.168.100.0/24
sysctl net.ipv4.ip_forward

# 手工重放 provider 网络（修改网桥或规则后可执行）
sudo /usr/local/sbin/ovs-provider-up.sh
sudo systemctl restart ovs-provider.service

# 从云资源侧确认网络与路由器
source /root/admin-openrc
openstack network list
openstack subnet list
openstack router list
openstack port list --router router
openstack floating ip list
```

排障时常见的几类现象都与这条路径有关：如果虚拟机可以 ping 通网关 `192.168.100.1` 但无法访问管理网，应检查 `ip_forward` 与 `POSTROUTING` 的 MASQUERADE 规则；如果主机自身无法通过映射端口访问虚拟机，应检查 `OUTPUT` 链的 DNAT 规则是否同时存在；如果 `ovs-vsctl show` 中 `br-ex` 缺少 `veth-ex` 端口，通常说明主机重启后 `ovs-provider.service` 未执行或执行失败，可通过 `systemctl status ovs-provider` 与 `journalctl -u ovs-provider -b` 查看原因；如果 `veth-host` 丢失了 `192.168.100.1/24` 地址，则 Neutron 路由器无法与外部网络通信，浮动 IP 和端口映射都会失效。需要再次强调，当前环境的主机层转发依赖 iptables，而 firewalld 已关闭，任何重新启用 firewalld 的操作都会改变 FORWARD 与 nat 链的默认行为，必须同步调整策略。

## 3.6 防火墙、SELinux 与安全基线

实验环境在安全策略上做了一个明确的取舍：关闭 firewalld，将 SELinux 调整为 permissive。脚本中的注释直接说明了理由——firewalld 会拦截 VXLAN、OVS 流量与服务端口，而单机实验环境下网络规则统一交给 iptables 管理；OpenStack 在 SELinux Enforcing 模式下会出现大量路径权限受限的问题，例如各服务对 `/var/lib/*`、`/var/log/*`、`/etc/*` 的访问与上下文不匹配，导致进程无法启动或运行中报权限拒绝。这一取舍降低了实验环境的排障噪声，但不适用于生产环境。

SELinux 的调整通过两处完成：`sed -i 's/^SELINUX=enforcing/SELINUX=permissive/' /etc/selinux/config` 修改配置文件，使重启后仍保持 permissive；`setenforce 0` 立即将当前运行模式切换为 permissive，脚本对它加了 `2>/dev/null || true` 以兼容已经处于 permissive 或系统未安装 SELinux 工具的情况。需要区分 permissive 与 disabled 的差别：permissive 模式下 SELinux 仍会加载策略、计算访问决策并记录 AVC 拒绝日志，只是不实际阻止操作。这带来一个好处——通过 `ausearch -m AVC -ts recent` 或 `/var/log/audit/audit.log` 仍可观察哪些访问会被 Enforcing 拒绝，为将来启用宽松度更低的策略提供依据。如果希望向生产基线靠拢，可以把以下内容作为扩展建议：保持 SELinux 为 Enforcing，结合 `audit2allow` 生成针对性策略模块，或使用 openEuler 提供的容器化与虚拟化相关策略包；同时记录并验证所有 AVC 拒绝，而不是简单地把模式切换为 disabled。

firewalld 的处理同样需要理解其影响范围。`systemctl disable --now firewalld` 同时停止了当前运行的服务并取消开机自启，脚本对其输出重定向并允许失败，以兼容未安装 firewalld 的系统。firewalld 关闭后，主机 INPUT 链的默认策略取决于 iptables 与内核的初始状态，实验中实际依赖的是“无主机防火墙拦截”的前提；所有外部可达端口的控制完全通过“是否监听在可达地址 + 是否存在 DNAT 规则”来实现。这对实验环境是可控的，因为主机位于 VMware NAT 之后，外部网络无法直接路由到 `192.168.43.5`；但在真实网络中，如果主机直接暴露在办公网或公网，就应当恢复主机防火墙，并把第 2 章表 2-5 中列出的端口逐项放行：管理访问 22、Horizon 80、Keystone 5000、Nova 8774/8775/6080、Placement 8778、Glance 9292、Neutron 9696、Dashboard 30443、CloudOps 30888、监控 9090/9093/3000/9199/15672 等，同时为 OVS 与 VXLAN 流量保留必要的转发链路，更稳妥的做法是使用 firewalld 的 zone 与 rich rule 精确放行。

文件权限是安全基线中最容易被忽视、也最容易被脚本破坏的一环。OpenStack 的配置文件普遍包含数据库密码、消息队列密码、服务账号密码与 metadata 共享密钥，一旦权限过宽，任何本地用户都可能读取这些凭据。脚本对每类文件都做了属主与权限设置：Keystone、Glance、Placement、Nova 的主配置文件统一为 `root:<服务组>` 且权限 `640`，即只有 root 与对应服务组可读；`/root/admin-openrc` 为 `600`，仅 root 可读写；存放环境变量加载脚本的 `/etc/profile.d/openstack-admin.sh` 为 `644`，因为它本身不含任何密码，只负责在 root 登录时读取 `/root/admin-openrc`。监控侧的 openstack-exporter 需要读取 OpenStack 凭据，脚本将 `/etc/openstack-exporter` 目录设为 `root:prometheus`、`750`，将 `clouds.yaml` 设为 `root:prometheus`、`640`，使 exporter 进程能够读取而其他用户不能；Grafana 的 provisioning 配置文件同样采用 `root:grafana` 与 `640`。Kubernetes 侧，master 节点的 `/root/.kube/config` 被设置为 `600`，复制到物理主机的 `/root/kubeconfig` 也应保持仅 root 可读。

| 文件或目录 | 属主与权限 | 内容与风险 | 设置位置 |
|---|---|---|---|
| `/etc/keystone/keystone.conf` | `root:keystone` 640 | 数据库、RabbitMQ、服务账号密码 | `deploy-openstack-aio.sh` Step 4 |
| `/etc/glance/glance-api.conf` | `root:glance` 640 | 数据库、Keystone 凭据、镜像路径 | Step 5 |
| `/etc/placement/placement.conf` | `root:placement` 640 | 数据库与 Keystone 凭据 | Step 6 |
| `/etc/nova/nova.conf` | `root:nova` 640 | 数据库、消息队列、Neutron、metadata 密钥 | Step 6 |
| `/root/admin-openrc` | `root` 600 | admin 密码与认证地址 | Step 4 |
| `/etc/profile.d/openstack-admin.sh` | `root` 644 | 仅加载逻辑，无明文凭据 | Step 4 |
| `/etc/openstack-exporter`、`clouds.yaml` | `root:prometheus` 750 / 640 | OpenStack admin 凭据 | `deploy-monitoring.sh` |
| `/etc/grafana/provisioning/...` | `root:grafana` 640 | 数据源与仪表盘配置 | `deploy-monitoring.sh` |
| `/root/.kube/config`（master）、`/root/kubeconfig`（主机） | `root` 600 | 集群 admin 凭据 | `deploy-k8s-openstack.sh` Step 8/9 |
| `/opt/cloudops-agent/agent.py` 与 unit 环境 | root 运行，环境变量提供 Token（占位） | 主机 Agent 接口鉴权 | `deploy-platform.sh`、`cloudops-agent.service` |
| `/etc/openstack-fip-nat.rules` | root 可写 | 端口映射清单，不含凭据 | `fip-nat.sh` |

表 3-4 文件与目录权限基线

凭据管理方面，仓库中的部署脚本为便于一键演示，在脚本顶部设置了默认密码变量（例如 `ADMIN_PASS` 与 `META_SECRET`），分步脚本与 `rsh.py` 中也存在硬编码的示例口令。本书一律使用占位符表示这些敏感值，例如 `<ADMIN_PASS>`、`<META_SECRET>`、`<AGENT_TOKEN>`、`<NODE_ROOT_PASS>`、`<PLATFORM_PASS>`，读者在复现时应通过环境变量覆盖或部署后立即修改，切勿沿用示例值。具体而言，`deploy-openstack-aio.sh` 支持在运行前通过 `ADMIN_PASS='<ADMIN_PASS>' META_SECRET='<META_SECRET>' HOST_FQDN=openstack.localdomain MGMT_IP=192.168.43.5 bash deploy-openstack-aio.sh` 传入自定义凭据，脚本随后把这些变量写入各服务配置、`/root/admin-openrc`、数据库账号与 RabbitMQ 用户；需要注意，已有环境中修改 `ADMIN_PASS` 后重新执行脚本，并不会自动同步更新已经创建的数据库账号、Keystone 用户与已写入的配置文件中的全部引用，因此更变凭据应按“修改配置—更新服务账号—重启服务—验证认证”的顺序逐项处理。CloudOps 平台的配置中心支持“数据库 settings 表优先于环境变量、环境变量优先于默认值”的分层优先级，平台侧凭据与集成本可以在界面中维护并持久化到 SQLite 数据库，但这也意味着数据库文件本身应纳入权限保护范围，`/opt/cloudops/data` 所在目录不应允许无关用户读取。

除了权限与凭据，实验环境还依赖一组基础访问控制约定：部署脚本均要求 root 身份执行，SSH 访问主机与节点使用 root 用户与密钥对（如 `mykey` 对应的 `/root/.ssh/id_rsa`），CloudOps 平台通过 `X-Agent-Token` 请求头访问主机 Agent 的 9199 端口，未携带正确 Token 的请求会被拒绝。作为扩展建议，生产化时可以考虑以下加固方向：为部署与运维创建专用账号，通过 sudo 规则授权必要命令，并在 sshd 配置中禁用 root 密码登录；为 K8s 节点的 SSH 访问配置密钥认证并限制来源地址；把 CloudOps 与数据库凭据迁移到 Kubernetes Secret 或外部密钥管理服务，避免明文写入 `platform.yaml` 或环境变量；启用 GPG 仓库校验、auditd 审计与日志集中收集；对 9199、15672 等管理接口只监听在受信网段或改为通过 SSH 隧道访问。

## 3.7 存储、挂载、交换空间与资源限制

存储与资源限制是系统层与上层组件之间的交汇点。第 2 章已经从容量规划的角度给出了目录布局，本节侧重 Linux 层的实现机制与资源约束方法。实验环境的核心矛盾是：三台 2C/2 GB/20 GB 的 Kubernetes 节点虚拟机与两个镜像文件（Ubuntu 24.04 云镜像约 580 MB、Cirros 镜像约 21 MB）需要持续写入磁盘，而主机根分区只有 30 GB，`/var` 约 9.8 GB。如果不做处理，Nova 实例磁盘写入 `/var/lib/nova/instances`、Glance 镜像写入 `/var/lib/glance/images` 会很快耗尽 `/var`。项目的做法是把这两个目录迁移到位于根分区上、空间更充裕的 `/data` 下，再通过 bind mount 映射回原路径：`mount --bind /data/nova-instances /var/lib/nova/instances` 与 `mount --bind /data/glance-images /var/lib/glance/images`。bind mount 的优点是“对上层完全透明”：Nova、libvirt、Glance 的配置路径不需要修改，而目录实际存储在 `/data` 下；同时可以把两项挂载写入 `/etc/fstab`，使其在重启后自动恢复。

`/etc/fstab` 中与部署相关的条目通常包括三类：两条 bind 挂载（`/data/nova-instances` 到 `/var/lib/nova/instances`、`/data/glance-images` 到 `/var/lib/glance/images`，类型为 `none`，选项为 `bind`）、新增的交换文件 `/swapfile`，以及文件系统本身原有的根分区挂载项。需要注意，写入 fstab 的 bind 挂载在重启时依赖源目录先存在，因此在手动添加条目时应确保 `/data/nova-instances` 与 `/data/glance-images` 已创建并修正属主（分别为 `nova:nova` 与 `glance:glance`）；如果 fstab 条目写错导致系统进入紧急模式，需要在单用户或救援模式下注释错误行后再启动。迁移脚本 `scripts/migrate-var-storage.sh` 的校验步骤值得仔细体会：它在 `cp -a` 之后执行 `diff -r` 比较源目录与目标目录，只有完全一致才继续执行改名与挂载，`diff -r` 返回非零时会因脚本的错误处理而中止，此时应保留现场、检查差异文件并重新复制，而不是强行继续，因为半迁移状态可能同时留下两套数据和不一致的属主。

交换空间是另一项关键的系统层配置。主机原有约 2 GB swap，部署后又新增了一个 4 GB 的 `/swapfile` 并写入 `/etc/fstab`，合计约 6 GB。创建交换文件的步骤包括：用 `dd if=/dev/zero of=/swapfile bs=1M count=4096` 生成文件（或使用 `fallocate`，但在某些文件系统与旧内核组合下 `dd` 更稳妥）、`chmod 600 /swapfile` 收紧权限、`mkswap /swapfile` 写入交换区签名、`swapon /swapfile` 启用、`grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | tee -a /etc/fstab` 持久化。权限 `600` 不是可有可无的细节：交换文件可能包含内存中的密码与密钥，必须仅 root 可读写。需要理解 swap 与虚拟内存对性能的影响：当三个 QEMU 进程与 OpenStack、监控服务同时运行导致物理内存紧张时，内核会把不活跃页换出到 swap，保证关键进程不被 OOM 终止，但虚拟机内存换出会显著拖慢其 CPU 执行速度（TCG 模拟本身就慢），因此 swap 是“稳定性的保险”，不是“性能的扩容”。如果发现 `free -h` 中 swap 持续大量占用且 `vmstat 1` 的 `si`/`so` 长期非零，应考虑减少实例数量、跳过 Horizon 或 Grafana 等非关键组件，而不是继续扩大 swap。仓库未显式调整 `vm.swappiness`，作为扩展建议，可以适度降低该值让内核优先使用物理内存、仅在必要时换页，但具体取值需结合压测结果确定。

内存与连接数层面的组件级限制在服务配置中已有体现：MariaDB 在 `/etc/my.cnf.d/openstack.cnf` 中设置 `max_connections = 1000`、`innodb_file_per_table = on`、`default-storage-engine = innodb` 与 `utf8mb4` 字符集，`max_connections` 保障多个服务并发连接时不会因默认上限过小而拒绝连接；Memcached 在 `/etc/sysconfig/memcached` 中设置 `OPTIONS="-l 127.0.0.1,192.168.43.5 -m 512 -c 4096"`，即只监听本机回环与管理地址、内存上限 512 MB、最大连接数 4096，避免 Memcached 无限制占用内存；RabbitMQ 创建了 `openstack` 用户并赋予全权限，启用管理插件便于在 15672 端口观察队列与连接状态，脚本通过等待循环确保 RabbitMQ 就绪后再继续。容器侧的资源配置体现在 `platform/k8s/platform.yaml` 中：`cloudops-platform` Deployment 的容器设置 `requests.cpu: 50m`、`requests.memory: 96Mi`、`limits.cpu: 500m`、`limits.memory: 384Mi`，使调度器在资源紧张的集群上仍能为它找到位置，同时限制其失控时对节点的影响；该 Deployment 通过 `nodeSelector` 固定调度到 `k8s-master`，并配置对应 toleration 以容忍控制面节点的污点，这在资源规划中属于“以可预期性换灵活性的显式选择”。

| 资源项 | 限制值或配置 | 实现位置 | 作用 |
|---|---|---|---|
| MariaDB 连接数 | `max_connections = 1000` | `/etc/my.cnf.d/openstack.cnf` | 支撑多服务并发连接 |
| Memcached 内存与连接 | `-m 512 -c 4096`，监听回环与管理 IP | `/etc/sysconfig/memcached` | 限制缓存占用与监听面 |
| Nova vCPU 分配比例 | `cpu_allocation_ratio = 4.0` | `/etc/nova/nova.conf` `[DEFAULT]` | 允许 4 vCPU 记账 16 vCPU |
| Nova 磁盘分配比例 | `disk_allocation_ratio = 3.0` | `/etc/nova/nova.conf` `[DEFAULT]` | 允许 `local_gb=29` 记账 87 GB |
| 交换空间 | 约 2 GB 原有 swap + 4 GB `/swapfile` | `/etc/fstab`、`swapon` | 防 OOM、兜底内存压力 |
| 实例目录挂载 | bind 到 `/data/nova-instances` | `/etc/fstab`、`migrate-var-storage.sh` | 缓解 `/var` 空间不足 |
| 镜像目录挂载 | bind 到 `/data/glance-images` | 同上 | 同上 |
| CloudOps Pod 资源 | 请求 50m/96Mi，上限 500m/384Mi | `platform/k8s/platform.yaml` | 保障调度与限制资源占用 |
| Prometheus 数据保留 | 15 天 | `/etc/prometheus/prometheus.yml` 启动参数 | 控制 TSDB 磁盘占用 |

表 3-5 组件级资源限制与配额

这里需要澄清 Nova 分配比例的真实含义。Placement 中记录的 `VCPU`、`MEMORY_MB`、`DISK_GB` 总量来自计算节点上报的物理/虚拟化可见容量，调度器计算可用量时使用 `total × allocation_ratio - used`，因此设置 `cpu_allocation_ratio = 4.0` 与 `disk_allocation_ratio = 3.0` 之后，三台 2C/20 GB 的实例才能同时通过调度检查；但查看 `openstack resource provider inventory list` 时 `total` 仍显示原始容量，`allocation_ratio` 才能在 `openstack resource provider show --inventory` 或 `openstack resource provider inventory class` 相关输出中看到，`openstack hypervisor stats show` 则会显示按比例放大后的统计值。超卖是一种记账手段而非物理扩容，实际资源仍受 4 vCPU、15 GB 物理内存与 30 GB 磁盘约束，因此必须结合 2.4 节的估算与本章的 swap、磁盘挂载措施一起理解。脚本在 `deploy-k8s-openstack.sh` 第 3 步设置这两个比例时采用 `grep -q '^cpu_allocation_ratio' ... || sed -i '/^\[DEFAULT\]/a cpu_allocation_ratio = 4.0' ...` 的幂等写法，并在有修改时置位 `NEED_RESTART`，随后重启 `openstack-nova-compute` 与 `openstack-nova-scheduler` 使配置生效——这一步提醒我们，修改 `[DEFAULT]` 段资源参数后必须重启相关服务，且 Placement 的 inventory 与 Nova 的调度缓存会在一段时间内完成刷新。

系统层的日志空间管理同样属于资源限制的一部分。部署脚本的日志写入 `/var/log/openstack-aio-<时间戳>.log`，监控脚本写入 `/var/log/deploy-monitoring-<时间戳>.log`，每次执行都会生成新文件；OpenStack 各服务日志位于 `/var/log/nova`、`/var/log/neutron`、`/var/log/glance`、`/var/log/keystone` 等目录；Prometheus TSDB 位于 `/var/lib/prometheus/data` 并保留 15 天。在 30 GB 磁盘上限下，建议作为扩展建议配置 logrotate 轮转与压缩、定期清理旧部署日志与未使用镜像，并将 `/var/log` 与 `/data` 使用率纳入监控告警。

## 3.8 系统层排障方法与脚本对应关系

系统层排障应遵循“自底向上、逐层收敛”的方法：先确认系统与虚拟化基线，再确认内核模块与 sysctl，再确认网络接口与转发路径，再确认 systemd 单元与日志，最后才进入服务 API 与云资源。之所以强调顺序，是因为下层异常常常表现为上层报错：例如 `/var` 写满时 Nova 创建实例失败，日志中可能只显示镜像格式或磁盘错误；`br_netfilter` 未加载时 Neutron 代理可能正常启动但网络不通；`chronyd` 停止时 Keystone 可能报告令牌无效；`ovs-provider.service` 未执行时端口映射全部失效而 Kubernetes 集群本身仍然健康。按层排查可以把“看似复杂的多组件故障”快速收敛到某一层的具体配置。第一层是系统基线检查，关注 `/etc/openEuler-release`、`uname -r`、`rpm -q systemd`、`dnf repolist` 与磁盘空间。若 `dnf makecache` 失败或安装 `openstack-nova-compute` 时报依赖冲突，应回看 3.1 节与 3.2 节的仓库选择逻辑，检查 `detect_repo_base()` 选出的 `REPO_BASE` 是否与系统小版本一致，检查 `MIRROR` 是否可访问，必要时用 `dnf repolist -v` 与 `curl -I <repo>/repodata/repomd.xml` 验证。第二层是内核与系统参数，关注 `lsmod`、`sysctl` 运行时值、`/proc/sys/net/ipv4/ip_forward` 与 `/etc/sysctl.d/99-openstack.conf`，若发现配置未生效，检查是否存在文件名排序更靠后的同名配置覆盖、模块是否加载。第三层是网络路径，关注 `ip -br addr`、`ip route`、`ovs-vsctl show`、`iptables -t nat -S`、`iptables -S` 与 `ss -lntp`，结合第 2 章表 2-5 的端口清单逐一确认监听地址与 DNAT 规则。第四层是 systemd 与服务日志，使用 `systemctl status`、`journalctl -u <unit>` 与各服务自己的日志目录；第五层是 OpenStack 客户端与容器平台查询。

| 脚本或配置文件 | 对应的系统机制 | 主要作用 | 本书章节 |
|---|---|---|---|
| `scripts/01-prep.sh` | 主机名、SELinux、firewalld、chrony、sysctl、基础依赖 | 分步式环境准备脚本 | 3.2、3.4、3.6 |
| `deploy-openstack-aio.sh` Step 1 | dnf 仓库与 SP 小版本探测 | 软件源基线与备份 | 3.1、3.2 |
| `deploy-openstack-aio.sh` Step 2 | 主机名、SELinux、防火墙、时间、内核参数、依赖 | 一键式系统环境准备 | 3.2、3.4、3.6 |
| `deploy-openstack-aio.sh` Step 3 | MariaDB/RabbitMQ/Memcached 配置与 systemd 启动 | 基础中间件与资源限制 | 3.3、3.7 |
| `/usr/local/sbin/ovs-provider-up.sh` | OVS 网桥、veth、iptables、规则重放 | 单网卡 provider 网络管道 | 3.5 |
| `scripts/fip-nat.sh` | iptables nat 与 filter 链 | 端口映射与持久化 | 3.5 |
| `scripts/ovs-provider.service` | systemd oneshot + `RemainAfterExit` | 开机恢复网络与映射 | 3.3、3.5 |
| `scripts/migrate-var-storage.sh` | bind mount、fstab、属主与数据一致性 | 存储迁移 | 3.7 |
| `platform/k8s/cloudops-agent.service` | systemd 服务托管、环境变量、自动重启 | 主机 Agent 常驻 | 3.3、3.6 |
| `scripts/k8s/common.sh` | DNS、hosts、swapoff、内核模块、ufw、containerd、kubelet | K8s 节点系统初始化 | 3.4 |

表 3-6 系统机制与项目脚本对应关系

下面的命令组合可作为系统层排障的“第一步”，建议在遇到任何组件异常时先执行一遍，并把输出附在问题记录中，以便区分“系统层问题”与“组件层问题”：

```bash
# A. 基线
cat /etc/openEuler-release; uname -r; rpm -q --qf '%{VERSION}\n' systemd
df -h / /var /data; free -h; findmnt /var/lib/nova/instances /var/lib/glance/images || true

# B. 内核与参数
lsmod | grep -E '^(br_netfilter|overlay|openvswitch|vxlan)'
sysctl net.ipv4.ip_forward net.ipv4.conf.all.rp_filter net.bridge.bridge-nf-call-iptables

# C. 网络与监听
ip -br addr; ip route | head -10
ovs-vsctl show | head -40
ss -lntp | grep -E ':(3306|5672|11211|80|5000|8774|8775|8778|9292|9696|6080|9090|3000|30888)\b'
iptables -t nat -S | grep -E 'DNAT|MASQUERADE' | head -20

# D. 服务与日志
systemctl --failed --no-pager
journalctl -p err -b --no-pager | tail -30
for u in mariadb rabbitmq-server memcached httpd openvswitch ovs-provider libvirtd \
         openstack-nova-compute openstack-nova-api openstack-glance-api \
         neutron-server neutron-openvswitch-agent neutron-l3-agent; do
  printf '%-32s %s\n' "$u" "$(systemctl is-active $u 2>/dev/null)"
done
```

在使用这些命令时，还应结合几个容易被误判的点。第一，`systemctl --failed` 为空并不代表没有失败的服务，`Type=oneshot` 的单元执行完毕后状态为 `active (exited)`，如果脚本中途失败但退出码被 `|| true` 吞掉，systemd 仍可能显示成功，因此对 `ovs-provider` 这类单元还需要直接检查其效果（网桥、veth、地址、iptables 规则）而不是只看状态。第二，`ss -lntp` 看到的监听地址需要逐项核对，例如 Memcached 只监听 `127.0.0.1` 与 `192.168.43.5`，如果只看到 `127.0.0.1` 说明 `/etc/sysconfig/memcached` 未生效或服务未重启；MariaDB 的 `bind-address` 同样是 `192.168.43.5`。第三，`chronyc tracking` 中的 `System time` 偏移值与 `Leap status` 可以快速判断时间同步是否正常，如果偏移持续增大，应检查 `chronyc sources -v` 与主机所在网络是否限制了 NTP 端口。第四，`hostname -f` 依赖 `/etc/hosts` 与 `/etc/nsswitch.conf`，如果返回的不是 `openstack.localdomain`，应检查 `/etc/hosts` 是否存在重复或冲突条目。第五，任何手工修改（临时 bind 挂载、临时 iptables 规则、临时 `swapoff`）都应在验证后同步到 `/etc/fstab`、`/etc/sysctl.d/`、`ovs-provider-up.sh` 或 `fip-nat.sh` 等持久化位置，否则主机重启后问题会再次出现。

## 本章小结

本章围绕 openEuler 24.03 LTS-SP2 主机，梳理了支撑 OpenStack、Kubernetes、Prometheus 与 CloudOps 四层平台的 Linux 系统基础。系统基线方面，主机内核为 `6.6.0-98.0.0.103.oe2403sp2.x86_64`，仓库必须与 SP 小版本匹配，`detect_repo_base()` 通过读取 systemd 包版本号并探测 `repomd.xml` 可用性自动选择仓库根目录，避免了 base LTS 与 SP2 混用导致的 systemd/libvirt 依赖冲突；基础依赖安装中要留意 openEuler 源缺少 `crudini`，配置写入采用 heredoc 方式而非依赖外部 ini 工具。主机名、`/etc/hosts` 解析与 chronyd 时间同步分别保障了服务地址可达与令牌有效性。

在服务管理方面，systemd 以单元为核心组织所有常驻组件，`ovs-provider.service` 用 `Type=oneshot` 与 `RemainAfterExit=yes` 托管一次性网络配置，`cloudops-agent.service` 用 `Restart=always` 提供进程级自愈；理解 `Wants`/`After` 与 `enable --now` 的语义、掌握 `systemctl` 与 `journalctl` 的排障组合，是定位服务启动问题的基础。内核层方面，`br_netfilter` 与 `overlay` 模块以及 `ip_forward`、`rp_filter`、`bridge-nf-call-iptables` 等 sysctl 参数构成了桥接、转发与容器存储的前提；物理主机依赖 swap 缓冲内存压力，而 Kubernetes 节点则按 kubelet 要求关闭 swap 与 ufw。

网络工程方面，本章详细拆解了单网卡条件下的 provider 网络实现：不动物理网卡 `ens33`，用 `br-ex`、`veth-ex`、`veth-host` 构造虚拟上联与网内网关，配合 MASQUERADE、`ip_forward` 与 `fip-nat.sh` 的两层 NAT，实现租户实例、浮动 IP 与主机端口映射之间的连通，并通过 `ovs-provider.service` 与 `/etc/openstack-fip-nat.rules` 完成重启恢复。安全方面，实验环境采用 firewalld 关闭、SELinux permissive 的简化策略，通过 `root:<服务组> 640`、`admin-openrc 600` 等权限收敛与占位凭据管理降低风险，同时明确了生产环境应向 Enforcing、端口白名单与密钥管理服务演进。资源方面，bind mount 到 `/data` 缓解 `/var` 空间不足，6 GB 交换空间兜底内存压力，Nova 分配比例、Memcached 内存上限与 CloudOps Pod 的 requests/limits 共同构成多层次的资源约束。最后，本章把系统机制与仓库脚本一一对应，给出了自底向上的排障顺序，为后续章节深入虚拟化、网络、存储与容器平台提供了系统层的参照框架。

## 思考与实践

1. **仓库小版本判定实践**：阅读 `detect_repo_base()` 函数，假设你拿到一台新的 openEuler 主机，其 `systemd` 版本号为 `255-50.oe2403sp1`，但仓库镜像站上只存在 `openEuler-24.03-LTS` 与 `openEuler-24.03-LTS-SP2` 两个目录。请写出函数最终会选择的 `REPO_BASE`，并分析这种回退可能带来哪些依赖风险；如果要让脚本优先选择与系统最接近且可用的仓库，你会如何修改候选列表的构造逻辑。

2. **systemd 单元设计**：`ovs-provider.service` 与 `cloudops-agent.service` 分别使用 `Type=oneshot` 与 `Type=simple`。请解释两种类型的适用场景与状态含义，说明为什么前者需要 `RemainAfterExit=yes`，以及如果把它改成 `Type=simple` 可能出现什么现象。进一步思考：如果希望 `ovs-provider.service` 在 `fip-nat.sh` 被手工修改后自动重新执行，可以设计怎样的 systemd 机制（提示：`.path` 单元或 timer）。

3. **网络参数实验**：在实验主机上把 `net.ipv4.conf.all.rp_filter` 临时改为 `1`，观察 Kubernetes 节点、`test-vm` 与主机 30888 端口映射的连通性是否受到影响；随后恢复为 `0`。请结合本章关于反向路径过滤与 VXLAN、veth 转发路径的说明，解释观察到的现象，并说明为什么脚本使用 “先 `-C` 再 `-A`” 的 iptables 写法和幂等的 `modprobe` 写法很重要。

4. **权限审计**：使用 `stat -c '%a %U:%G %n'` 检查表 3-4 中列出的文件在当前环境中的实际权限（至少检查 6 项），并与脚本设置值对照。若发现 `/etc/nova/nova.conf` 为 `644` 或 `/root/admin-openrc` 为 `644`，请说明分别可能造成什么风险、应如何修正，以及修正后是否需要重启对应服务。

5. **存储迁移推演**：在测试环境中按 `scripts/migrate-var-storage.sh` 的步骤手动执行到 `diff -r` 一步，故意在目标目录中删除一个文件，观察 `diff -r` 的输出与脚本退出行为。请说明此时系统可能处于什么状态、原目录是否已被改名、是否已有 bind mount，并给出一份安全的恢复步骤。

6. **系统层综合排障**：某次主机重启后，`kubectl --kubeconfig /root/kubeconfig get nodes` 可正常返回，但 `curl http://192.168.43.5:30888/api/health` 连接被拒绝。请只使用本章与第 2 章提供的系统层命令，列出至少 8 个检查步骤，覆盖 systemd 服务状态、端口监听、iptables NAT 规则、`/etc/openstack-fip-nat.rules`、`veth-host` 地址、`ip_forward`、CloudOps Pod 状态与节点端口映射，并指出如何从输出中判断问题位于系统网络层还是 Kubernetes 服务层。
