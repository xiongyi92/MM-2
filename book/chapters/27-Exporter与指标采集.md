# 第 27 章 Exporter 与指标采集

> 所属篇章：第四篇 可观测性体系（第 26–31 章）

## 本章导读

Prometheus 负责“拉”，但被拉取的目标必须先把内部状态转换为 Prometheus 能够理解的指标格式。Exporter 就是连接被监控系统与 Prometheus 的适配器：它周期性地从操作系统、数据库、消息队列、云平台 API 或网络端点采集原始数据，按照 Prometheus 文本暴露格式（Text Exposition Format）在 HTTP 端点输出，供 Prometheus 抓取。Exporter 的设计哲学是“薄适配、无状态、易部署”：大多数 Exporter 不保存历史数据，不执行复杂告警逻辑，只负责把目标系统已有的计数器、仪表值、状态信息翻译成标准指标；采集频率、存储、查询与告警均由 Prometheus 统一负责。

本项目在 OpenStack 宿主机 `192.168.43.5` 上部署了三类 Exporters：node_exporter 1.7.0 负责宿主机 CPU、内存、磁盘、网络等系统指标；openstack-exporter 1.7.0 通过 OpenStack 公有 API 采集 Nova、Neutron、Glance、Keystone、Placement 五个服务的业务指标；blackbox_exporter 0.24.0 负责从外部视角探测 HTTP 与 TCP 端点的可用性与耗时。此外，Kubernetes 集群中部署了 metrics-server v0.7.1，为 Dashboard、`kubectl top` 与 CloudOps 提供节点和 Pod 的资源用量。需要特别说明的是，kube-state-metrics 在概念上属于 Kubernetes 指标采集组件，但本项目当前并未部署它，本章会讲解其职责并与 metrics-server 对比，相关落地内容属于扩展建议。

本章将逐一剖析上述组件的采集原理、端点、常用指标、配置方式与探针机制，讲解 Prometheus 文本暴露格式的语法与转义规则，并结合 `scripts/deploy-monitoring.sh`、`scripts/verify_monitoring.py` 与部署文档，给出本项目的部署步骤、验证方法与排障清单。通过本章，读者应能够独立编写 Exporter 配置、判断某个指标来自哪个采集端点，并在目标 `DOWN` 或指标缺失时按层次定位问题。

**学习目标：**

1. 理解 Exporter 的适配器角色与 Prometheus 文本暴露格式。
2. 掌握 node_exporter 的采集原理、关键指标与常用参数。
3. 掌握 openstack-exporter 的认证方式、服务开关、指标分组与已知限制。
4. 理解 blackbox_exporter 的探针模型、模块配置与重标记调用链。
5. 区分 metrics-server 与 kube-state-metrics 的职责，理解本项目为何只部署前者。
6. 能够部署、验证并排障本项目的采集链路。

**关键词：** Exporter；文本暴露格式；node_exporter；openstack-exporter；blackbox_exporter；探针；metrics-server；kube-state-metrics

## 27.1 Exporter 模式与文本暴露格式

Exporter 通常以一个独立进程运行，监听本地端口，在 `/metrics` 路径暴露指标。它的工作方式可以分为“拉取式采集”和“推送式采集”两种：前者在每次 Prometheus 抓取请求到来时才去读取目标系统的状态，例如 node_exporter 收到请求后读取 `/proc` 与 `/sys`，openstack-exporter 收到请求后调用 OpenStack API；后者由 Exporter 后台定期采集并缓存结果，抓取时直接返回缓存。两种方式各有取舍：即时采集能保证数据新鲜，但抓取耗时受目标系统影响；缓存采集能降低抓取延迟与目标系统压力，但数据存在一定滞后。本项目中 openstack-exporter 的一次全量采集约需 1.3 秒，因此 Prometheus 对其设置了 60 秒抓取间隔与 50 秒超时，以容纳 API 调用的波动。

Prometheus 文本暴露格式是一套面向行的文本协议，媒体类型为 `text/plain; version=0.0.4; charset=utf-8`。每个指标样本占一行，格式为“指标名{标签键="标签值",...} 数值 [时间戳]”。指标名与标签键需符合正则 `[a-zA-Z_:][a-zA-Z0-9_:]*`，标签值使用双引号包裹，支持反斜杠、双引号与换行的转义；时间戳可选，单位为毫秒，通常由 Prometheus 抓取时刻决定，Exporter 一般不需要输出。指标名称前可以出现两类注释行：`# HELP 指标名 说明文本` 提供指标含义，`# TYPE 指标名 counter|gauge|histogram|summary|untyped` 声明指标类型。同一个指标的所有样本应共享同一类型与帮助文本，且应尽量分组连续输出，避免同一指标分散在多处导致解析问题。

```text
# HELP node_cpu_seconds_total Seconds the CPUs spent in each mode.
# TYPE node_cpu_seconds_total counter
node_cpu_seconds_total{cpu="0",mode="idle"} 12345.67
node_cpu_seconds_total{cpu="0",mode="system"} 234.56
# HELP node_memory_MemAvailable_bytes Memory information field MemAvailable_bytes.
# TYPE node_memory_MemAvailable_bytes gauge
node_memory_MemAvailable_bytes 3.145728e+09
# HELP probe_success Displays whether or not the probe was a success
# TYPE probe_success gauge
probe_success{instance="http://192.168.43.5:9292/",job="blackbox-http"} 1
```

以上示例展示了 Counter、Gauge 两类指标的典型输出。需要注意，Exporter 暴露的原始指标不应人为添加 `job`、`instance` 等目标标签，这些标签由 Prometheus 在抓取时根据抓取配置自动附加；如果 Exporter 自己输出了同名标签，Prometheus 会在冲突处理中保留抓取配置产生的标签（默认 `honor_labels: false` 时，目标标签会重命名为 `exported_instance` 等），因此 Exporter 应只输出与业务语义相关的样本标签，例如 `cpu`、`mode`、`mountpoint`、`device`。

在工程实现上，Exporter 通常提供三类配置入口：命令行参数（例如监听地址、采集器开关、过滤规则）、配置文件（例如 blackbox_exporter 的模块定义、openstack-exporter 的云凭证文件）以及环境变量（例如代理、日志级别、认证信息）。部署时应遵循最小权限原则：Exporter 所需凭证应放在权限受限的文件中，运行账户应使用专用低权限用户，监听地址应尽量限制在受信网络。本项目将 `/etc/openstack-exporter/clouds.yaml` 的权限设置为 `640 root:prometheus`，目录权限设置为 `750`，并由 `prometheus` 用户运行 openstack-exporter，这是值得沿用的实践。

## 27.2 node_exporter 1.7.0 与主机指标采集

node_exporter 是 Prometheus 官方提供的主机指标采集器，使用 Go 编写，以单个二进制运行。本项目通过 openEuler 仓库安装 `node_exporter` 1.7.0 RPM 包，由 systemd 单元 `node_exporter.service` 管理，默认监听 9100 端口，Prometheus 抓取地址为 `127.0.0.1:9100/metrics`。它并不直接读取内核内部结构，而是读取 Linux 暴露的 `/proc`、`/sys` 与部分系统调用结果，再翻译为 Prometheus 指标，因此具有跨发行版、低侵入、无 Agent 依赖的特点。

node_exporter 的采集能力按采集器（Collector）组织，包括 CPU、内存、磁盘、文件系统、网络、负载、系统启动时间、进程、中断、软中断、硬件温度、电源、RAID 等。1.7.0 版本默认启用一批常用采集器，也允许通过 `--collector.disable-defaults` 禁用默认集合并按需启用，或通过 `--collector.<name>`、`--no-collector.<name>` 单独控制。对于文件系统与网卡，node_exporter 提供了过滤参数，例如 `--collector.filesystem.mount-points-exclude`、`--collector.filesystem.fs-types-exclude`、`--collector.netdev.device-exclude`，用于排除虚拟文件系统、临时挂载点与虚拟网卡，控制指标基数。本项目的告警规则中专门使用了 `fstype!~"tmpfs|overlay"` 过滤根分区指标，说明在生产环境中虚拟文件系统带来的噪声必须在查询或采集层处理。

| 指标名 | 类型 | 含义 | 在本项目中的用途 |
|---|---|---|---|
| `node_cpu_seconds_total` | Counter | 各 CPU 在各模式下的累计时间 | 计算 CPU 使用率，支撑 `HostHighCpuLoad` 告警 |
| `node_load1` / `node_load5` | Gauge | 1/5 分钟平均负载 | 仪表盘系统负载面板 |
| `node_memory_MemTotal_bytes` | Gauge | 物理内存总量 | 内存使用率分母、主机总内存面板 |
| `node_memory_MemAvailable_bytes` | Gauge | 可用内存估算值 | 内存使用率计算，支撑 `HostMemoryLow` 告警 |
| `node_memory_SwapTotal_bytes` / `SwapFree_bytes` | Gauge | Swap 总量与空闲量 | Swap 使用率计算 |
| `node_filesystem_size_bytes` / `avail_bytes` | Gauge | 文件系统总容量与可用容量 | 根分区使用率、`HostDiskSpaceLow` 告警 |
| `node_filesystem_readonly` | Gauge | 文件系统是否只读（1/0） | 支撑 `HostFilesystemReadOnly` 告警 |
| `node_network_receive_bytes_total` / `transmit_bytes_total` | Counter | 网卡累计收发字节 | 计算 `ens33` 入站/出站吞吐 |
| `node_disk_read_bytes_total` / `written_bytes_total` | Counter | 磁盘累计读写字节 | 磁盘 IO 分析（Node Exporter Full 仪表盘） |
| `node_time_seconds` / `node_boot_time_seconds` | Gauge | 当前时间与启动时间 | 计算系统运行时间 |
| `node_uname_info` | Gauge | 主机名、内核版本等信息 | 机器信息展示与标签补充 |

表 27-1 node_exporter 常用指标与项目用途

CPU 使用率的计算是 node_exporter 指标最典型的应用。`node_cpu_seconds_total` 是 Counter，标签 `cpu` 表示逻辑核编号，`mode` 表示运行模式（`idle`、`user`、`system`、`iowait`、`irq`、`softirq`、`steal`、`nice` 等）。计算整体 CPU 使用率时，先对所有 CPU 的 `idle` 模式求区间速率，再取平均得到空闲比例，最后用 100 减去空闲比例：

```promql
100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)
```

这个表达式在本项目的告警规则 `HostHighCpuLoad` 与仪表盘“CPU 使用率”面板中均有使用。它隐含了几个假设：采样区间 5 分钟足以平滑短时毛刺；所有逻辑核权重相同；`idle` 之外的模式都视为“非空闲”。在虚拟化环境中，`steal` 时间表示被宿主机抢占的时间，严格来说不属于客户机主动消耗，但实验环境通常仍将其计入繁忙，以反映可用 CPU 不足。需要注意，rate 的时间窗口必须覆盖至少两个采样点，在 30 秒抓取间隔下，`[5m]` 窗口大约包含 10 个样本，能够较稳定地计算速率。

内存使用率则基于 `MemAvailable` 而非 `MemFree`。`MemFree` 只表示完全未使用的内存，Linux 会把大量空闲内存用于页缓存以提高性能，仅看 `MemFree` 会高估内存压力；`MemAvailable` 是内核估算的“在不触发交换的情况下可供新进程使用的内存”，更贴近实际可用余量。因此本项目使用 `(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)` 计算内存使用率，并以“可用内存低于 10%”作为 `HostMemoryLow` 告警条件，而不是简单判断某个绝对值。

文件系统指标同样需要标签过滤。容器环境中常见 `overlay` 文件系统，内存中有 `tmpfs`，这些挂载点的容量变化不能代表宿主机真实磁盘压力。本项目的 `HostDiskSpaceLow` 规则对 `mountpoint="/"` 与 `fstype!~"tmpfs|overlay"` 进行过滤，确保只对根分区真实文件系统告警；`HostFilesystemReadOnly` 则直接判断 `node_filesystem_readonly == 1`，用于发现磁盘错误导致的只读挂载，这类故障会迅速导致镜像写入、实例磁盘与 Prometheus 数据目录不可写，因此被列为 critical 级别并设置 1 分钟持续时间。

在运行形态上，node_exporter 由 RPM 包自带的 systemd 单元拉起，默认以低权限用户运行、监听 9100 端口，不依赖数据库或外部配置文件。它的资源开销主要来自抓取时的 `/proc`、`/sys` 读取与指标序列化，在 14 个抓取目标的实验环境中几乎可以忽略；但在物理机核心数很多、挂载点很多或网卡很多的场景下，`node_cpu_seconds_total` 会按“核心数 × 模式数”产生大量序列，`node_filesystem_*` 会按挂载点与设备产生大量序列，此时应通过采集器过滤参数裁剪无关维度。验证时可以直接访问 `curl -s http://127.0.0.1:9100/metrics`，确认返回内容包含 `node_cpu_seconds_total`、`node_memory_MemTotal_bytes`、`node_filesystem_size_bytes`、`node_network_receive_bytes_total` 等关键指标；如果该端点无法访问，应检查 `systemctl status node_exporter` 与端口监听情况，而不是先去排查 Prometheus。

## 27.3 openstack-exporter 1.7.0 与 OpenStack 业务指标

openstack-exporter 是社区维护的 OpenStack 指标导出器，它通过 OpenStack 各服务的公有 REST API 获取资源清单、配额、服务状态与资源提供者信息，并转换为 `openstack_` 前缀的指标。与直接查询数据库或读取服务内部文件相比，走公有 API 的优势是语义与 API 一致、不依赖数据库表结构、升级兼容性更好；代价是每次采集需要多次认证与 API 调用，采集耗时与 OpenStack API 的响应速度直接相关。

本项目的部署脚本 `scripts/deploy-monitoring.sh` 采用官方 Go 二进制方式安装 openstack-exporter 1.7.0 到 `/usr/local/bin/openstack-exporter`。脚本依次尝试 GitHub 官方地址、`ghproxy.net` 与 `gh-proxy.com` 镜像下载压缩包，并使用 SHA256 校验值 `dfaa0d3dcff22e882d3f61c56bb9ac6f70790df9d67361464159bbb4c7223192` 验证文件完整性；校验失败会切换下一个源，全部失败则终止部署。这种“多源下载 + 哈希校验”的模式适用于离线或网络受限环境，部署文档与脚本中给出的哈希值应保持一致，避免下载到被篡改的二进制。

认证配置位于 `/etc/openstack-exporter/clouds.yaml`，由部署脚本生成，包含 `region_name: RegionOne`、`auth_url: http://192.168.43.5:5000/v3`、用户名 `admin`、项目 `admin`、用户域与项目域 `Default`、`identity_api_version: 3` 与 `image_api_version: 2`。文件权限为 `640`、属主 `root:prometheus`，目录权限 `750`，保证只有 prometheus 用户可以读取凭证。示例中使用占位符表示口令，真实口令不应写入书籍或公开文档：

```yaml
clouds:
  openstack:
    region_name: RegionOne
    auth:
      auth_url: http://<mgmt-ip>:5000/v3
      username: admin
      password: <OS_PASSWORD>
      project_name: admin
      user_domain_name: Default
      project_domain_name: Default
    identity_api_version: 3
    image_api_version: 2
```

对应的 systemd 单元 `/etc/systemd/system/openstack-exporter.service` 以 `User=prometheus`、`Group=prometheus` 运行，启动命令指定 `--os-client-config=/etc/openstack-exporter/clouds.yaml`、`--web.listen-address=:9180`、`--log.level=error`，并通过一系列 `--disable-service.*` 与 `--disable-metric` 参数关闭未部署服务与已知问题指标。服务设置为 `Restart=always`、`RestartSec=5`，并声明在 `network-online.target` 与 Keystone、Nova API 之后启动，减少开机阶段因依赖未就绪导致的失败。需要强调的是，`openstack-exporter` 以 prometheus 用户运行，但 `ExecStart` 中的参数不包含任何口令，凭证完全来自受保护的 `clouds.yaml`，这是凭据管理的正确方式。

在指标覆盖上，本环境的 openstack-exporter 暴露约 85 条 OpenStack 指标，按服务分组如下表所示。由于未部署 Cinder、Swift、Octavia、Magnum、Designate、Ironic、Heat、Trove、Gnocchi 等服务，脚本通过 `--disable-service.volume`、`--disable-service.object-store`、`--disable-service.load-balancer`、`--disable-service.container-infra`、`--disable-service.dns`、`--disable-service.baremetal`、`--disable-service.gnocchi`、`--disable-service.database`、`--disable-service.orchestration` 关闭对应采集，既避免无意义报错，也减少 API 开销。

| 服务 | 代表性指标 | 含义 |
|---|---|---|
| Nova | `openstack_nova_up`、`openstack_nova_total_vms`、`openstack_nova_server_status` | 服务存活、实例总数、按状态/租户等维度的实例数量 |
| Nova | `openstack_nova_agent_state{service,hostname}`、`openstack_nova_limits_vcpus_used/max`、`openstack_nova_limits_memory_used/max`、`openstack_nova_limits_instances_used/max` | 计算服务 agent 状态、各项目配额与用量 |
| Nova | `openstack_nova_flavors`、`openstack_nova_availability_zones` | 规格数量、可用域数量 |
| Neutron | `openstack_neutron_up`、`openstack_neutron_agent_state{service}` | 网络服务存活、DHCP/L3/OVS/Metadata 等 agent 状态 |
| Neutron | `openstack_neutron_networks`、`subnets`、`ports`、`routers`、`floating_ips`、`security_groups` | 网络资源数量统计 |
| Neutron | `openstack_neutron_network_ip_availabilities_used/total` | 各子网 IP 已用与总量 |
| Glance | `openstack_glance_up`、`openstack_glance_images`、`openstack_glance_image_bytes{name}` | 镜像服务存活、镜像数量与容量 |
| Keystone | `openstack_identity_up`、`openstack_identity_projects`、`users`、`domains`、`regions` | 认证服务存活与身份资源统计 |
| Placement | `openstack_placement_up`、`openstack_placement_resource_usage{resourcetype}`、`openstack_placement_resource_total`、`openstack_placement_resource_allocation_ratio` | 资源提供者状态、VCPU/MEMORY_MB/DISK_GB 总量、已分配与分配比 |

表 27-2 openstack-exporter 主要指标分组

本项目主动禁用了两个 Nova 指标：`nova-running_vms` 与 `nova-security_groups`。前者是因为实验环境没有 KVM，虚拟机以 QEMU TCG 纯软件模拟运行（`virt_type=qemu`），hypervisor 的 `cpu_info` 为空，openstack-exporter 解析时抛出 `CPUInfo has unexpected type: <nil>`；后者是因为 Nova 的 `os-security-groups` 接口返回 404，安全组实际由 Neutron 提供，已由 `openstack_neutron_security_groups` 覆盖。这两个限制在部署文档中有明确记录，运维人员不应把它们误认为监控故障，也不应在未验证的情况下随意移除禁用参数。如果未来部署了 Cinder 等新服务，只需去掉对应的 `--disable-service.volume` 等参数并重启 openstack-exporter，即可纳入采集。

从采集性能看，openstack-exporter 单次全量采集约 1.3 秒，涉及 Keystone、Nova、Neutron、Glance、Placement 五个服务的多次 API 调用。Prometheus 为其配置了 60 秒抓取间隔与 50 秒超时，这个超时远大于平均采集耗时，能够容纳 OpenStack API 偶发抖动或某服务响应变慢的情况；同时，60 秒间隔也降低了 OpenStack 控制面的额外负载。需要注意，`scrape_timeout` 必须小于等于 `scrape_interval`，否则配置校验会失败；如果未来把抓取间隔缩短到 30 秒，超时也应根据实际采集耗时相应下调，避免多个抓取请求重叠。此外，openstack-exporter 的 `--log.level=error` 减少了日志噪声，排障时可临时提高日志级别或直接手工执行二进制观察输出，但修改 systemd 单元后需要 `systemctl daemon-reload` 并重启服务。

## 27.4 blackbox_exporter 0.24.0 与端点探针

如果说 node_exporter 与 openstack-exporter 回答的是“系统内部状态如何”，blackbox_exporter 回答的则是“从外部视角看，这个服务能不能访问、响应有多快”。它支持 HTTP、HTTPS、TCP、ICMP、DNS 等多种探针类型，通过模块（Module）定义探测行为，典型调用方式是 Prometheus 抓取 `http://<blackbox>:9115/probe?target=<被探测地址>&module=<模块名>`，blackbox_exporter 执行探测并返回以 `probe_` 开头的指标，其中 `probe_success`（1 成功、0 失败）与 `probe_duration_seconds`（探测耗时）是最核心的两个 Gauge。

本项目的 blackbox_exporter 通过 RPM 安装，版本 0.24.0，监听 9115 端口，配置文件为 `/etc/prometheus/blackbox.yml`。配置定义了两个模块：`http_2xx` 使用 `prober: http`、超时 5 秒，接受 HTTP/1.1 与 HTTP/2.0，`valid_status_codes` 设置为 `[200, 300, 401]`，方法为 GET，优先 IPv4，允许跟随重定向；`tcp_connect` 使用 `prober: tcp`、超时 5 秒，优先 IPv4。配置片段如下：

```yaml
modules:
  http_2xx:
    prober: http
    timeout: 5s
    http:
      valid_http_versions: ["HTTP/1.1", "HTTP/2.0"]
      valid_status_codes: [200, 300, 401]
      method: GET
      preferred_ip_protocol: ip4
      follow_redirects: true
  tcp_connect:
    prober: tcp
    timeout: 5s
    tcp:
      preferred_ip_protocol: ip4
```

对状态码的放宽是本项目的一个重要设计决策。Glance 根路径返回 300（重定向到版本信息），未认证的 OpenStack API 返回 401，这些状态码都说明服务进程正在监听并正确响应 HTTP 请求；如果把成功条件严格限制为 2xx，那么这些端点会持续报告 `probe_success=0`，产生大量误报。需要明确的是，放宽状态码后，探针只证明“端口与协议栈存活”，不证明“业务功能可用”；业务可用性由 openstack-exporter 的 `openstack_*_up` 指标与对应告警覆盖。这两类监控的语义不同：blackbox 探针发现的是端口不可达、进程崩溃、反向代理配置错误等问题；openstack-exporter 发现的是服务 API 内部错误、数据库连接失败、认证异常等问题。二者互补，不能互相替代。

在 Prometheus 侧，两个黑盒任务通过重标记把“被探测目标”与“实际抓取地址”分离。以 `blackbox-http` 为例：`static_configs.targets` 列出 Keystone `:5000/v3`、Nova `:8774/v2.1`、Placement `:8778/`、Glance `:9292/`、Neutron `:9696/`、Horizon `/dashboard/auth/login/` 六个 HTTP 目标；`metrics_path: /probe` 与 `params.module: [http_2xx]` 指定路径与模块；三条 `relabel_configs` 依次把原始 `__address__` 写入 `__param_target`、把 `__param_target` 写入 `instance`、把 `__address__` 改写为 `127.0.0.1:9115`。`blackbox-tcp` 同理，目标为 MariaDB `:3306`、RabbitMQ `:5672`、Memcached `:11211`、OVSDB `127.0.0.1:6640` 与 nova-novncproxy `:6080`。其中 OVSDB 只监听 `127.0.0.1`，因此目标必须写 `127.0.0.1:6640` 而不是管理 IP；如果写成管理 IP，探测会失败，这是网络监听地址与探测地址不一致导致的常见误配。

```text
                      ┌──────────────────────────────┐
                      │  Prometheus 抓取任务          │
                      │  blackbox-http / blackbox-tcp │
                      └──────────────┬───────────────┘
                                     │ GET /probe?target=URL&module=http_2xx
                                     │ (relabel: __address__ → 127.0.0.1:9115)
                                     ▼
                      ┌──────────────────────────────┐
                      │ blackbox_exporter :9115      │
                      │ 模块: http_2xx / tcp_connect  │
                      └───────┬──────────────┬───────┘
                              │ HTTP GET     │ TCP connect
                              ▼              ▼
              ┌──────────────────────┐  ┌──────────────────────────┐
              │ OpenStack API 端点    │  │ MariaDB:3306 / RabbitMQ   │
              │ Keystone/Nova/Neutron │  │ Memcached/OVSDB/novnc     │
              │ Glance/Placement/Horizon│ │                          │
              └──────────────────────┘  └──────────────────────────┘
              probe_success / probe_duration_seconds 返回给 Prometheus
```

*图 27-1 blackbox_exporter 探针调用链与重标记关系*

黑盒探测返回的指标中，`probe_success` 是告警规则 `EndpointProbeFailed` 的判断依据：`probe_success == 0` 持续 2 分钟即触发 critical 告警，并在注解中带上 `{{ $labels.instance }}` 与 `{{ $labels.job }}`，便于定位具体端点。`probe_duration_seconds` 在仪表盘中以时间序列展示，用于观察各端点响应时间的变化趋势；它本身不直接触发告警，但在服务逐渐变慢时可以提供早期信号。blackbox_exporter 还提供 `probe_http_status_code`、`probe_http_duration_seconds`、`probe_dns_lookup_time_seconds` 等细分指标，若未来需要分析 TLS 握手、DNS 解析或重定向耗时，可以扩展仪表盘与告警规则使用这些指标。

## 27.5 metrics-server 与 kube-state-metrics 的职责边界

Kubernetes 的指标采集可以分为两类：一类是资源用量指标（Resource Metrics），描述节点与 Pod 当前消耗了多少 CPU、内存；另一类是对象状态指标（Object/State Metrics），描述 Deployment 期望副本数、实际可用副本数、Pod 重启次数、Job 完成状态、PersistentVolume 绑定状态等声明式 API 对象的健康信息。metrics-server 与 kube-state-metrics 分别对应这两类能力，二者不是替代关系，而是互补关系。

metrics-server 是 Kubernetes 官方的资源指标聚合器，它定期从各节点的 kubelet 采集 CPU 与内存用量，通过 Kubernetes 聚合 API 以 `metrics.k8s.io/v1beta1` 暴露，供 HorizontalPodAutoscaler、`kubectl top` 与 Dashboard 使用。它不持久化历史数据，只保留最近一次采样结果，因此只适合回答“当前用了多少”，不适合做趋势图与历史告警。本项目的 `scripts/k8s/metrics-server.yaml` 部署 metrics-server v0.7.1，镜像来自 `registry.aliyuncs.com/google_containers/metrics-server:v0.7.1`，启动参数包含 `--kubelet-insecure-tls`（实验环境 kubelet 使用自签证书，需要跳过 TLS 校验），APIService `v1beta1.metrics.k8s.io` 状态为 Available。部署后 `kubectl top nodes` 与 `kubectl top pods` 可以正常返回资源用量；CloudOps 的 `k8s_client.py` 通过 `/apis/metrics.k8s.io/v1beta1/nodes` 与 `/apis/metrics.k8s.io/v1beta1/namespaces/.../pods` 读取用量，与节点、Pod 列表合并后展示在监控页的容器平台区域；Dashboard 的 CPU/内存曲线同样来自 metrics-server。

kube-state-metrics 则是 CNCF 生态中的对象状态导出器，它监听 Kubernetes API Server 的 List/Watch 事件，把集群对象的状态翻译为 `kube_*` 指标并以 Prometheus 格式暴露，例如 `kube_deployment_status_replicas_available`、`kube_deployment_spec_replicas`、`kube_pod_container_status_restarts_total`、`kube_node_status_condition`、`kube_persistentvolume_status_phase`、`kube_job_status_failed`。这些指标直接用于告警“Deployment 可用副本不足”“Pod 频繁重启”“节点 NotReady”“PV 处于 Failed 状态”等场景，是把 Kubernetes 声明式状态纳入 Prometheus 告警体系的关键组件。需要如实说明的是：本项目当前并未部署 kube-state-metrics，仓库中也没有对应清单；第 26 章图 26-1 作为概念示意图列出了 kube-state-metrics，但在当前实现中，Kubernetes 侧的监控数据主要来自 metrics-server（资源用量）与 CloudOps 对 Kubernetes Event 的归档（`k8s_event_history`，用于 Warning/Error 事件展示），并不包含 `kube_*` 对象状态指标。若后续需要为 Deployment、StatefulSet、Pod、Node 等对象建立 Prometheus 告警规则，应部署 kube-state-metrics，并在 Prometheus 中新增抓取任务；这是明确的扩展建议，而不是已有能力。

| 对比维度 | metrics-server v0.7.1（本项目已部署） | kube-state-metrics（本项目未部署，扩展建议） |
|---|---|---|
| 数据来源 | kubelet Summary API（节点与 Pod 资源用量） | Kubernetes API Server 中的对象状态 |
| 暴露方式 | 聚合 API `metrics.k8s.io/v1beta1` | Prometheus HTTP `/metrics` |
| 指标示例 | 节点/Pod 的 CPU、内存当前用量 | `kube_deployment_status_replicas_available`、`kube_pod_status_phase` 等 |
| 是否保留历史 | 否，仅最近采样 | 由 Prometheus 抓取后保留历史 |
| 主要消费者 | HPA、`kubectl top`、Dashboard、CloudOps | Prometheus 规则、Grafana、CloudOps 扩展面板 |
| 资源开销 | 低 | 随集群对象数量增长，需关注 Watch 与内存 |
| 当前项目状态 | `kube-system` 中运行，APIService Available | 未部署；监控页通过 K8s Event 归档补充事件信息 |

表 27-3 metrics-server 与 kube-state-metrics 对比

从兼容性角度看，metrics-server 与 kube-state-metrics 的版本需要与 Kubernetes 版本匹配。本项目 Kubernetes 为 v1.30.14，metrics-server 使用 v0.7.1，Dashboard 使用 v2.7.0，均已在部署文档中记录并验证。若未来升级 Kubernetes 或替换镜像源，应先在测试环境确认 APIService 注册成功、`kubectl top` 返回数据、CloudOps 的节点与 Pod 指标不出现空值，再变更生产配置。对于 `--kubelet-insecure-tls` 参数，它只应在实验环境或 kubelet 证书体系尚未完善的场景中使用；生产环境应配置正确的 kubelet 证书与 CA，避免中间人攻击风险。

## 27.6 本项目采集链路的部署流程

本项目的监控栈由 `scripts/deploy-monitoring.sh` 一键部署，脚本共 8 个步骤，支持 `--skip-grafana` 与 `--skip-probe` 两个参数，可重复执行并保持幂等。脚本使用 `set -euo pipefail`，所有输出通过 `tee` 写入 `/var/log/deploy-monitoring-<时间戳>.log`，便于失败后回溯。部署前应确认以 root 执行、openEuler 系统、Keystone 可达、9180 端口未被占用。各步骤的职责与产物如下表所示。

| 步骤 | 主要动作 | 产物/配置路径 |
|---|---|---|
| 0/8 环境检查 | 检查 root、系统类型、Keystone 可达性、9180 端口 | 日志 `/var/log/deploy-monitoring-*.log` |
| 1/8 安装 RPM | `dnf install prometheus2 node_exporter blackbox_exporter alertmanager grafana`（按参数裁剪） | 系统 RPM 包 |
| 2/8 部署 openstack-exporter | 多源下载 1.7.0 二进制、SHA256 校验、写 clouds.yaml 与 systemd 单元、启动 | `/usr/local/bin/openstack-exporter`、`/etc/openstack-exporter/clouds.yaml`、`/etc/systemd/system/openstack-exporter.service` |
| 3/8 配置 blackbox | 写 `/etc/prometheus/blackbox.yml`，启用并重启服务 | `/etc/prometheus/blackbox.yml` |
| 4/8 配置 Alertmanager | 写 `/etc/prometheus/alertmanager.yml`，创建数据目录并启动 | `/etc/prometheus/alertmanager.yml`、`/var/lib/prometheus/alertmanager` |
| 5/8 配置 Prometheus | 生成 `prometheus.yml` 与 3 组规则文件，`promtool` 校验，写 `/etc/default/prometheus`，启动服务 | `/etc/prometheus/prometheus.yml`、`/etc/prometheus/rules/*.yml`、`/var/lib/prometheus/data` |
| 6/8 配置 Grafana | 文件 provisioning 数据源与仪表盘，写入自建 JSON，尝试下载 Node Exporter Full，重置 admin 密码 | `/etc/grafana/provisioning/`、`/var/lib/grafana/dashboards/` |
| 7/8 等待就绪 | 轮询 `http://127.0.0.1:9090/api/v1/targets` 最多 90 秒，汇总目标健康数 | 终端输出目标健康统计 |
| 8/8 完成 | 打印访问入口、服务状态、日志路径与保留提示 | 部署摘要 |

表 27-4 deploy-monitoring.sh 八个部署步骤

在部署顺序上，脚本先安装并启动 exporter，再写 Prometheus 配置，最后等待目标健康，这是合理的依赖顺序。openstack-exporter 的 systemd 单元声明了 `After=network-online.target openstack-keystone.service openstack-nova-api.service`，但由于 `openstack-exporter.service` 是手工写入的自定义单元，`systemctl daemon-reload` 是使其生效的必要步骤，脚本在写入后执行了该命令。对于 blackbox_exporter 与 alertmanager，脚本使用 `systemctl enable --now` 后再 `restart`，确保配置变更被重新加载；对于 Prometheus，脚本先执行 `promtool check config` 与逐文件 `promtool check rules`，校验通过后才写入 `/etc/default/prometheus` 并重启，避免错误配置导致服务启动失败。

`/etc/default/prometheus` 的内容决定了 Prometheus 的运行参数：

```bash
PROMETHEUS_OPTS='--config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/var/lib/prometheus/data --storage.tsdb.retention.time=15d --web.enable-lifecycle'
```

其中 `--web.enable-lifecycle` 为 `POST /-/reload` 热加载提供了前提，也使得 CloudOps 在保存自定义告警规则后能够通过 HTTP 触发重新加载；如果该参数缺失，CloudOps 的 `agent.py` 会退回到 `systemctl reload` 或向 prometheus 进程发送 SIGHUP，但成功率与可观测性不如 HTTP 热加载。`--storage.tsdb.retention.time=15d` 控制本地数据保留 15 天，这是磁盘容量与历史可观测性的折中；如需调整保留期，应修改该文件并重启 Prometheus，同时评估根分区剩余空间，因为镜像、实例磁盘与 TSDB 都位于根分区。

脚本的幂等性体现在多个方面：RPM 包已安装则跳过；openstack-exporter 二进制已存在则跳过下载；配置文件和仪表盘 JSON 每次覆盖写入，确保与脚本版本一致；Grafana admin 密码每次执行都会重置为 `GRAFANA_ADMIN_PASS`（默认值见脚本，不在书中记录真实口令），因此修改过密码后不应再次执行脚本，除非同步修改环境变量。部署过程中若 `--skip-probe` 被指定，脚本不会安装 blackbox_exporter、不会写入探测任务与 `blackbox.yml`，`verify_monitoring.py` 中与探测相关的查询会返回空结果，这是预期行为而非故障。

脚本通过环境变量接收部署参数，常用的包括 `MGMT_IP`（管理 IP，默认 `192.168.43.5`）、`OS_AUTH_URL`（默认 `http://${MGMT_IP}:5000/v3`）、`OS_USERNAME`、`OS_PASSWORD`、`OS_PROJECT_NAME`、`OS_REGION`、`OSX_VERSION`、`GRAFANA_ADMIN_PASS` 与 `GRAFANA_DASHBOARD_ID`。这些变量只影响脚本生成的配置文件内容，不会写入仓库；在 CI/CD 或批量部署场景中，应通过受控的密钥管理系统注入 `OS_PASSWORD` 与 `GRAFANA_ADMIN_PASS`，而不是把它们写在命令行历史或脚本注释里。部署完成后，脚本在第 7 步用一个内嵌 Python 程序轮询 Prometheus 的 `/api/v1/targets`，最长等待 90 秒，直到所有目标 `health` 为 `up` 或超时，然后打印目标总数、健康数、异常数以及每个目标的 job、instance 与最近错误信息。如果目标在 90 秒内未全部健康，脚本不会失败退出，而是把异常信息留给运维人员判断；这是因为 openstack-exporter 首次启动需要完成认证，blackbox 探测也可能因某个 OpenStack 服务启动较慢而短暂失败，立即判定部署失败反而会掩盖真实的启动时序问题。

## 27.7 验证方法与常见故障排查

部署完成后，应从“服务是否运行、目标是否健康、指标是否有值、规则是否评估、告警是否可见”五个层面逐级验证。项目提供了 `scripts/verify_monitoring.py`（在主机上通常位于 `/root/verify_monitoring.py`），它只依赖 Python 标准库，通过 Prometheus 与 Alertmanager 的 HTTP API 完成以下检查：读取 `/api/v1/rules`，打印每个规则组的规则数、健康状态、规则名、状态与 `for` 时长；执行一组预定义 PromQL，验证 `openstack_nova_up`、`openstack_neutron_up`、`openstack_glance_up`、`openstack_identity_up`、`openstack_placement_up` 等关键指标；统计 `probe_success == 1` 与 `== 0` 的数量；计算 CPU、内存、根分区使用率；读取 `/api/v1/alerts` 打印活跃告警；访问 Alertmanager 的 `/-/ready` 与 `/api/v2/status`；最后按 job 汇总 `/api/v1/targets` 的健康比例。该脚本的检查逻辑与运维人员的排查顺序高度一致，适合作为部署后验收与日常巡检工具。

除了验证脚本，手工命令也是排障的基本功：

```bash
# 查看服务状态与最近日志
systemctl status prometheus node_exporter alertmanager openstack-exporter blackbox_exporter grafana-server --no-pager
journalctl -u openstack-exporter -n 50 --no-pager

# 检查 Prometheus 抓取目标与规则
curl -s http://127.0.0.1:9090/api/v1/targets | python3 -m json.tool | less
curl -s http://127.0.0.1:9090/api/v1/rules | python3 -m json.tool | less

# 直接检查 exporter 暴露的指标
curl -s http://127.0.0.1:9100/metrics | grep -E '^node_(cpu_seconds_total|memory_MemAvailable_bytes)' | head
curl -s http://127.0.0.1:9180/metrics | grep -E '^openstack_(nova|neutron|glance|identity|placement)_' | head -30
curl -s 'http://127.0.0.1:9115/probe?target=http://127.0.0.1:9292/&module=http_2xx' | grep -E '^probe_(success|duration_seconds)'

# 校验并热加载配置/规则
promtool check config /etc/prometheus/prometheus.yml
promtool check rules /etc/prometheus/rules/*.yml
curl -X POST http://127.0.0.1:9090/-/reload

# 手工执行 openstack-exporter 排查认证与 API 问题
sudo -u prometheus /usr/local/bin/openstack-exporter \
  --os-client-config=/etc/openstack-exporter/clouds.yaml openstack | head
```

执行上述命令时应注意几个细节。第一，`curl` 访问 Prometheus 与 exporter 默认无认证，实验环境可直接访问，但这也意味着任何能访问 9090/9093/9100/9180/9115 的主机都能读取监控数据，暴露到不可信网络前必须加反向代理、TLS 与认证。第二，`openstack-exporter` 手工排查应以 `prometheus` 用户执行，以验证文件权限与凭证读取是否正常；如果以 root 执行成功而服务失败，通常说明 `/etc/openstack-exporter/clouds.yaml` 的属主或权限配置有误。第三，`promtool check rules` 对通配符路径的展开依赖 shell，若规则文件较多，应逐个文件校验或使用支持通配的调用方式；校验通过后再热加载，可以避免把语法错误带入运行中的进程。

| 现象 | 可能原因 | 排查与处理 |
|---|---|---|
| 某 target `DOWN` | Exporter 未运行、端口未监听、防火墙拦截、路径/模块错误 | `systemctl status <服务>`、`journalctl -u <服务> -n 50`、`curl -v <target>/metrics` 或 `/probe?...` |
| openstack-exporter 启动即退出 | `clouds.yaml` 口令错误、Keystone 不可达、配置字段缺失 | 以 prometheus 用户手工执行二进制；核对 `auth_url`、用户名、项目与域；查看 `journalctl -u openstack-exporter` |
| `openstack_*_up` 为 0 | 对应 OpenStack API 故障 | `openstack token issue`、`systemctl status openstack-nova-api` 等逐服务检查 |
| 某个黑盒探测持续失败 | 目标地址/端口错误、服务未监听该地址、状态码不在白名单 | 核对目标的监听地址（如 OVSDB 仅监听 127.0.0.1）；用 `curl -v` 或 `nc -vz` 手工验证 |
| node_exporter 某些指标缺失 | 采集器被禁用、内核接口不可用、被 `metric_relabel_configs` 丢弃 | 查看 `curl :9100/metrics` 是否包含目标指标；检查 Exporter 参数与重标记规则 |
| 指标重复或标签冲突 | Exporter 自定义标签与目标标签同名 | 检查 `honor_labels` 设置与 Exporter 输出标签；必要时在 `metric_relabel_configs` 中处理 |
| 磁盘增长快 | 保留期过长、序列基数增长、块未及时清理 | `du -sh /var/lib/prometheus/data`；调整 `--storage.tsdb.retention.time`；评估抓取间隔与高基数指标 |
| 规则健康状态为 error | PromQL 语法错误、引用了不存在的指标/函数 | `promtool check rules`、查看 Prometheus Rules 页面错误信息、热加载日志 |

表 27-5 Exporter 采集链路常见故障与排查

在排障顺序上，建议遵循“先看目标、再看指标、后看规则”的原则。目标 `DOWN` 时，问题在采集链路而非 Prometheus 存储；目标 `UP` 但某个指标缺失时，问题在 Exporter 采集器、配置过滤或指标名称；指标存在但告警不触发时，问题在规则表达式、`for` 持续时间、标签匹配或告警状态；告警 firing 但收不到通知时，则要检查 Alertmanager 配置与通知渠道，这部分将在第 29 章展开。把问题分层可以避免在错误的组件上浪费时间。对于目标 `DOWN` 的具体判断，还可以查看 Prometheus API 返回的 `lastError` 字段，它会给出连接被拒绝、超时、HTTP 状态码异常或格式解析失败等线索；再结合 `journalctl` 中的 Exporter 日志，通常可以在数分钟内定位到是进程未启动、配置错误还是目标地址不可达。

## 27.8 采集口径校验与跨系统数据核对

同一种“CPU 使用率”在不同系统中出现不同数值，是监控运维中最常见也最容易引发争议的问题之一。其根源往往不是采集错误，而是口径不同：Prometheus 中的 CPU 使用率通常用 5 分钟或 2 分钟窗口的 `rate()` 计算，反映一段时间内的平均繁忙比例；CloudOps 主机 Agent 的 `/host/overview` 返回的是 Agent 在采样瞬间读取 `/proc/stat` 后计算的瞬时比例；`sampler.py` 每 30 秒调用一次 Agent 并写入 SQLite，平台页面展示的是采样点序列。三者的采集时刻、时间窗口与平滑方式不同，短时负载波动时数值出现几个百分点的差异属于正常现象。理解并记录这些口径差异，比追求“所有页面数字完全一致”更重要；真正需要一致的是同一指标在同一系统内的时间序列语义，以及与底层资源事实的一致性。

`verify_monitoring.py` 提供了一组覆盖面较广的核对查询，可以用来验证采集链路是否完整。该脚本包含 22 条关键查询：5 个 OpenStack 服务存活指标（Nova、Neutron、Glance、Keystone、Placement），实例总数与 ACTIVE 实例数，Nova 与 Neutron agent 正常数量，镜像数、镜像总字节、网络数、浮动 IP 数、项目数与用户数，Placement 已用 vCPU，探测成功数与失败数，load1，以及 CPU、内存、根分区使用率。验收时可以按照“指标存在、数值合理、与业务事实一致”三个层次判断：首先确认每条查询 `series` 数量非零，避免指标名拼写或 Exporter 禁用导致空结果；其次确认数值处于合理范围，例如服务存活指标应为 1、CPU 与内存使用率应在 0 到 100 之间、探测失败数在端点全部正常时应为 0；最后与 OpenStack 命令或系统命令交叉核对，例如用 `openstack server list --all-projects` 的实例数量核对 `openstack_nova_total_vms` 与 `openstack_nova_server_status` 的汇总，用 `openstack network list` 核对 `openstack_neutron_networks`，用 `openstack image list` 核对 `openstack_glance_images`，用 `ss -lntp` 核对 blackbox 探测的端口是否确实在监听。

在时间维度上，Prometheus 样本时间戳是 UTC 毫秒时间，Prometheus Web UI 与 Grafana 会按浏览器或配置时区展示，CloudOps 的 `prom_client.py` 在返回 targets 与告警时间时调用 `utc_to_local` 转换成本地时间，`query_range` 则把 Prometheus 返回的秒级时间戳转换为毫秒并四舍五入到 4 位小数，同时过滤掉 `NaN`、`+Inf`、`-Inf` 等无法绘图的特殊值。排查“图表时间对不上”时，应先确认浏览器时区、Grafana 时区设置与 `timezone: browser` 配置，再检查查询的 `start`/`end`/`step` 参数；Prometheus 的 `query_range` 会按 `step` 对齐求值点，如果 `step` 大于抓取间隔，曲线会丢失中间细节，如果 `step` 过小，返回点数会成倍增加并增加渲染负担。本项目 CloudOps 的趋势接口按时间范围选择步长：1 小时用 60 秒、6 小时用 300 秒、24 小时用 900 秒，既覆盖了抓取间隔，又控制了返回数据量。

还需要核对“序列是否存在”与“数值是否为零”。Prometheus 在目标停止被抓取后，旧序列不会立即消失，而是会在查询 lookback 窗口内继续返回最后一次样本，直到超过窗口或收到陈旧标记；因此服务刚停止时，某些指标可能仍显示旧值，`up` 指标则会在下一次抓取失败后变为 0。对于 `openstack_nova_up` 这类由 Exporter 在每次抓取时重新生成的 Gauge，如果 openstack-exporter 整体失联，指标会随着序列过期而消失，而不是变成 0，因此告警规则中同时需要 `up{job="openstack-exporter"} == 0` 与 `openstack_*_up == 0` 两类表达式，前者发现“Exporter 抓不到”，后者发现“Exporter 抓到了但服务不可用”。同理，blackbox 探测中如果目标被删除或配置被移除，`probe_success` 序列会消失而非归零，仪表盘上的 `count(probe_success == 0)` 会显示 0，但这并不代表所有端点都健康，还需要看 `count(probe_success == 1)` 是否与预期目标数一致；Grafana 面板用 `or vector(0)` 处理空结果，也是为了避免“无数据被误读为正常”。

最后，采集清单本身也需要版本化管理。本项目的采集目标、规则与仪表盘都由脚本生成或由部署脚本写入，`scripts/deploy-monitoring.sh` 与 `scripts/verify_monitoring.py` 应随代码仓库一起维护；每次新增或删除抓取目标、调整抓取间隔、修改 blackbox 模块时，都应同步更新验证脚本中的预期数量与查询列表，并在部署后重新运行验证。文档与脚本之间出现不一致时，应以仓库中的脚本与配置文件为准，并在变更记录中说明原因。只有把“采集配置—指标口径—验证脚本—运维文档”作为一组整体维护，监控数据才具备可信度，后续的告警治理与容量分析才有坚实基础。

## 27.9 采集质量、安全与扩展建议

采集链路的质量直接决定后续查询与告警的可靠性。首先是采样间隔与超时的匹配：本项目全局抓取间隔为 30 秒、超时 10 秒，openstack-exporter 为 60 秒/50 秒，blackbox 探测为 30 秒且模块超时 5 秒。选择间隔时需要在“数据分辨率”与“系统开销”之间权衡：间隔过短会增加目标负载与 TSDB 写入压力，间隔过长会降低告警灵敏度与趋势精度；在 CPU 为纯软件模拟、内存有限的实验环境中，30 秒与 60 秒是合理的折中。其次是时间窗口的一致性：第 28 章的 `rate()` 窗口、`for` 持续时间与抓取间隔应保持数量关系，一般要求区间窗口至少覆盖 2 到 4 个采样点，`for` 时长明显大于抓取间隔，以避免单个样本丢失造成告警抖动。

其次是采集安全。当前所有 Exporter 与 Prometheus 均以 HTTP 明文、无认证方式监听，且部分端口监听在 `0.0.0.0` 或管理 IP 上；openstack-exporter 的 `clouds.yaml` 保存了 OpenStack admin 凭证，虽然文件权限已限制为 `640 root:prometheus`，但一旦主机被入侵仍可能泄露。改进方向包括：使用专用只读 OpenStack 服务账号与最小权限项目，替代 admin 账号；通过防火墙或安全组限制 9090、9093、9100、9115、9180 仅允许管理网访问；在前端增加 Nginx 反向代理并启用 TLS 与 Basic Auth/OIDC；定期轮换凭证并审计 `clouds.yaml` 访问记录；对 Grafana 修改默认密码并接入统一认证。需要强调的是，这些是面向生产环境的加固建议，当前实验环境仅适合隔离网络使用，部署文档已明确说明“无认证暴露”的已知限制。

第三是采集扩展。若后续部署 Cinder、Heat、Octavia 等服务，应去掉 openstack-exporter 对应的 `--disable-service.*` 参数，并检查新指标是否带来高基数标签；若需要监控 Kubernetes 对象状态，应部署 kube-state-metrics 并配置抓取任务，同时评估其 Watch 连接数与内存占用；若需要监控多台物理主机，可在每台主机部署 node_exporter，并通过 `file_sd_configs` 或静态配置纳入 Prometheus；若需要探测外部服务或跨网络端点，可增加 blackbox 目标并复用现有 `http_2xx`/`tcp_connect` 模块。任何扩展都应伴随基数评估、抓取间隔设计与告警规则校验，避免“先采集再治理”导致 TSDB 膨胀。

最后需要理解 Exporter 的能力边界。Exporter 只负责暴露指标，不负责聚合与长期存储；它输出的指标可能包含业务语义，也可能包含实现细节，运维人员应在仪表盘与告警中优先使用稳定的高层指标，而不是依赖随时可能变化的底层标签。以 openstack-exporter 为例，`openstack_nova_total_vms`、`openstack_nova_server_status`、`openstack_nova_limits_*` 是对外稳定的业务视图，而某些 agent 状态指标的标签结构可能随版本变化，编写规则时应结合 `verify_monitoring.py` 的查询结果与 Prometheus 实际序列进行确认。只有建立“采集—验证—规则—可视化”的闭环，Exporter 的价值才能真正转化为可运营的监控能力。在实际运维中，还应把每次采集配置变更视为一次配置发布：记录变更内容、执行 `promtool` 校验、观察目标健康与关键指标数值、确认规则没有异常波动，必要时保留回滚方案。这样的流程化操作能够显著降低监控系统自身变更带来的风险。

此外，采集层的验证不应只在部署当天进行一次，而应纳入日常巡检与版本升级检查。Exporter 版本、OpenStack 自身版本以及 Prometheus 抓取配置变化，都可能改变指标名称、标签集合或取值含义；如果巡检脚本长期未更新，可能出现“查询有结果但语义已变”的隐性错误。建议把 `verify_monitoring.py` 中的关键查询、目标健康状态与采集耗时纳入定期检查，并对异常变化保留历史记录，使采集问题在影响告警与仪表盘之前被发现。

## 本章小结

本章以 Exporter 为核心，讲解了 Prometheus 指标从被监控系统到 TSDB 的“最后一公里”。Exporter 是薄适配器，按 Prometheus 文本暴露格式输出指标，不保存历史、不执行告警；文本格式以行为单位，包含 HELP、TYPE 注释与“指标名{标签} 数值”的样本行，标签与转义规则需要严格遵循。node_exporter 通过读取 `/proc`、`/sys` 提供主机 CPU、内存、文件系统、网络等指标，本项目的 CPU、内存、根分区使用率与只读文件系统告警均建立在其指标之上。openstack-exporter 通过 OpenStack 公有 API 采集 85 条业务指标，采用受保护的 `clouds.yaml` 认证，部署脚本通过 SHA256 校验与多源下载保证二进制完整性，并禁用未部署服务与两个已知问题指标。blackbox_exporter 通过 `/probe` 与模块配置实现 HTTP/TCP 探测，借助重标记把被探测目标与抓取地址分离，本项目设置 6 个 HTTP 目标与 5 个 TCP 目标，并放宽状态码白名单以避免 300/401 误报。

在 Kubernetes 侧，metrics-server v0.7.1 提供节点与 Pod 的资源用量，支撑 Dashboard、`kubectl top` 与 CloudOps 监控页；kube-state-metrics 提供对象状态指标，但本项目未部署，相关告警能力属于扩展建议。部署方面，`deploy-monitoring.sh` 以 8 个步骤完成 RPM 安装、二进制部署、配置生成、校验、启动与目标健康检查，`verify_monitoring.py` 与 `curl`/`promtool`/`journalctl` 构成了完整的验证与排障工具链。采集质量取决于抓取间隔与超时的匹配、标签基数的控制、凭证与端口的加固，以及“先看目标、再看指标、后看规则”的分层排障方法。掌握 Exporter 的原理与边界，是构建可靠可观测性体系的必要前提。

## 思考与实践

1. 请解释 Prometheus 文本暴露格式中 `# HELP`、`# TYPE` 与样本行各自的作用；为什么 Exporter 不应自行输出 `job` 与 `instance` 标签？
2. 在本项目中，`node_cpu_seconds_total{mode="idle"}` 与 `node_memory_MemAvailable_bytes` 分别属于什么指标类型？为什么 CPU 使用率要用 `rate()` 计算，而内存使用率可以直接做除法？
3. 阅读 `blackbox-http` 任务的配置，画出从 Prometheus 到 blackbox_exporter 再到 Keystone 端点的请求路径，并说明如果删除其中任意一条 `relabel_configs` 会发生什么。
4. 本项目为何禁用 `nova-running_vms` 与 `nova-security_groups`？如果未来环境启用了 KVM 并部署了 Cinder，应如何调整 openstack-exporter 的启动参数与验证步骤？
5. metrics-server 与 kube-state-metrics 的指标分别能回答什么问题？如果要在本项目中增加“Deployment 可用副本数低于期望值”的告警，需要补充哪些组件、抓取配置与 PromQL？
6. 假设某天 `openstack-exporter` 目标变为 `DOWN`，但 `node_exporter` 与 blackbox 探测正常，请列出你的排查步骤与使用的命令，并说明如何区分“Exporter 自身故障”与“OpenStack API 故障”。
