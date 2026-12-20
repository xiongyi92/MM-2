# 第 26 章 Prometheus 架构与指标模型

> 所属篇章：第四篇 可观测性体系（第 26–31 章）

## 本章导读

在现代云原生平台中，系统的可靠性越来越依赖于对运行状态的持续度量。当一台物理主机同时承载 OpenStack 控制面、Kubernetes 集群与 CloudOps 云管平台时，仅凭人工登录主机执行 `top`、`df`、`systemctl status` 已经无法回答“服务当前是否健康”“资源还剩多少余量”“故障是从哪一层开始扩散”等问题。可观测性体系正是为解决这类问题而建立的方法论与工具集合，其中指标（Metrics）以低成本、可聚合、可长期存储的特点，成为监控与告警的第一手数据来源。Prometheus 是云原生基金会（CNCF）毕业项目，也是本项目可观测性栈的核心：它以周期性的 HTTP 拉取方式从各类目标收集时间序列，写入内置的时序数据库，通过 PromQL 提供查询能力，并按规则评估生成告警，最终交由 Alertmanager 完成分组、抑制、静默与通知。

本章从可观测性的基本概念出发，系统讲解 Prometheus 的 Pull 采集模型、2.53.3 版本的组件构成、TSDB 时序存储与预写日志（WAL）机制、Counter/Gauge/Histogram/Summary 四种指标类型、标签设计与基数控制、抓取任务与服务发现、联邦与高可用概念，以及 Pull 与 Push 两种采集模式的工程权衡。结合本项目在 `192.168.43.5` 主机上部署的 Prometheus 2.53.3、14 个抓取目标、3 个规则组共 10 条告警规则，读者将理解监控系统“如何看到平台”，并为后续章节的 Exporter 采集、PromQL 编写、告警治理与 Grafana 可视化打下模型基础。

**学习目标：**

1. 理解指标、日志、链路追踪三类可观测性数据的差异，明确指标在监控体系中的定位。
2. 掌握 Prometheus 的 Pull 模型、抓取生命周期与组件职责边界。
3. 理解 TSDB 的内存块、持久化块、WAL、压缩与保留策略。
4. 掌握四种指标类型的语义、命名规范与适用场景。
5. 能够设计低基数标签，编写 `scrape_configs`、`relabel_configs` 与服务发现配置。
6. 理解联邦、高可用、远程存储与 Push 模式的适用边界。

**关键词：** Prometheus；Pull 模型；TSDB；WAL；指标类型；标签基数；服务发现；Relabel；联邦；高可用

## 26.1 可观测性三支柱与指标定位

可观测性（Observability）通常被拆解为指标（Metrics）、日志（Logs）与链路追踪（Traces）三个支柱。三者并不是互相替代的关系，而是从不同粒度回答不同问题。指标是对系统状态按固定时间间隔采样得到的数值序列，擅长回答“现在是否异常”“趋势如何”“资源消耗增长多快”，其存储开销小、查询延迟低，适合长期保留与聚合运算；日志是离散的事件记录，擅长回答“那一刻具体发生了什么”，信息丰富但体积庞大、检索成本高；链路追踪记录一次请求在多个服务之间的调用路径与耗时分布，擅长回答“慢在哪里”“哪个下游服务导致超时”。在一个完整的平台中，三者应通过统一的时间戳、实例标识与标签体系相互关联，形成从“指标发现异常”到“日志定位细节”再到“链路还原调用”的排查路径。

本项目在可观测性建设上采取了分层策略。基础设施层由 OpenStack 各服务与宿主机组成，其状态通过 openstack-exporter、node_exporter 与 blackbox_exporter 转为指标；平台层由 Kubernetes 集群组成，节点与 Pod 的资源用量由 metrics-server 提供，事件则由 CloudOps 后台线程归档；平台自身的 MariaDB、RabbitMQ、Memcached 等中间件指标，一部分由主机 Agent 采集并经 `sampler.py` 写入 SQLite，一部分通过外部端点暴露供 Prometheus 抓取。Prometheus 作为统一指标中枢，既服务于 Grafana 仪表盘，也服务于自身告警规则评估；Alertmanager 负责告警生命周期管理；Grafana 负责面向人的可视化；CloudOps 则通过 Prometheus 与 Alertmanager 的 HTTP API 将监控数据、告警与静默能力聚合到云管平台页面中。这种“专业组件各司其职、云管平台统一编排”的结构，是本项目可观测性设计的主线。

| 维度 | 指标 Metrics | 日志 Logs | 链路追踪 Traces |
|---|---|---|---|
| 数据形态 | 数值 + 标签 + 时间戳 | 带时间戳的文本/结构化事件 | 带父子关系的 Span 树 |
| 采样方式 | 固定周期采样 | 事件发生时写入 | 请求经过时埋点 |
| 存储成本 | 低，可长期保留 | 高，通常需分级与清理 | 中，通常按比例采样 |
| 典型查询 | 聚合、速率、分位数、预测 | 关键字、字段过滤、上下文检索 | 调用链还原、耗时分解 |
| 本项目载体 | Prometheus TSDB、SQLite 采样表 | journald、CloudOps 日志中心 | 暂未部署专用追踪后端（扩展建议） |
| 主要用途 | 监控、告警、容量趋势 | 故障定位、审计、合规 | 性能分析、依赖梳理 |

表 26-1 可观测性三支柱对比

需要强调的是，指标的本质是有损压缩。它只保留预先设计好的数值维度，无法还原某个请求的完整上下文，因此指标设计必须围绕“需要回答的问题”展开：CPU 使用率、可用内存比例、根分区剩余空间、实例数量、服务存活状态、端点探测耗时，这些问题都可以用少量时间序列稳定表达；而“某个用户的某次 API 调用为何失败”则不适合用指标回答，应交给日志或追踪。理解这一点，可以避免把大量高基数、低价值的维度塞进标签，从而保护 TSDB 的稳定性。

## 26.2 Pull 采集模型与组件协作

Prometheus 最显著的设计特征是 Pull（拉取）模型。与许多传统监控系统由 Agent 主动向服务端推送数据不同，Prometheus Server 周期性地向被抓取目标发起 HTTP `GET` 请求，默认访问目标的 `/metrics` 路径，解析响应中的文本格式指标，并写入本地时序数据库。每个被抓取的对象称为目标（Target），一组具有相同采集配置的目标构成抓取任务（Job）。目标地址既可以在配置文件中静态声明，也可以通过服务发现机制动态获得。

一次完整的抓取生命周期包含以下步骤。第一，服务发现模块根据 `scrape_configs` 中的配置生成目标列表，每个目标在内部有一组以双下划线开头的元标签，例如 `__address__` 表示目标地址，`__scheme__` 表示协议，`__metrics_path__` 表示指标路径。第二，重标记（Relabeling）阶段对元标签进行过滤、改写、增删，决定哪些目标需要抓取、最终使用什么地址与标签；这一步在建立连接之前完成，因此可以避免对已知无效目标的无效请求。第三，抓取调度器为每个目标按 `scrape_interval` 设定定时器，并在启动时加入随机偏移，避免同一任务内大量目标在同一秒集中请求。第四，到达抓取时刻后，Prometheus 向目标发送 HTTP 请求，受到 `scrape_timeout` 约束，超时即判定本次抓取失败。第五，响应体被解析为样本（Sample），随后执行指标重标记（`metric_relabel_configs`），用于丢弃不需要的指标或改写标签。第六，样本写入 TSDB，同时生成本次抓取的内建指标，例如 `up`（1 表示成功，0 表示失败）、`scrape_duration_seconds`、`scrape_samples_scraped` 等。第七，规则管理器按 `evaluation_interval` 对告警规则与记录规则求值。

![图 26-1 Prometheus 可观测性体系](../figures/fig-06-01-prometheus-observability.svg)

*图 26-1 Prometheus 可观测性体系：采集、存储、查询、告警与可视化链路，以及 CloudOps 的聚合方式*

图 26-1 展示了本项目的整体可观测性链路。左侧采集目标包括 node_exporter、openstack-exporter、blackbox_exporter 等；Prometheus Server 通过 HTTP pull 抓取这些目标并存入 TSDB，同时按规则评估产生告警；告警发送至 Alertmanager，经分组、抑制、静默与路由后送达通知渠道；Grafana 通过数据源读取 Prometheus；CloudOps 平台则通过 PromQL 查询接口读取趋势，通过 Alertmanager API 接收告警并创建静默，从而将底层监控能力封装为平台页面。

在 Pull 模型下，目标只需要暴露一个 HTTP 端点，不需要知道 Prometheus 的地址，也不需要实现复杂的重试与缓冲逻辑。这种“被监控方被动暴露、监控方主动决定抓谁”的设计带来了几个直接好处。其一，监控系统掌握采集节奏，能够统一控制采样间隔与超时；其二，目标的健康状态可以直接由 `up` 指标表达，抓取失败本身就是一条可告警的信号；其三，多个 Prometheus 实例可以同时抓取同一个目标，便于高可用部署与迁移；其四，服务发现与重标记让新增节点无需修改目标端配置，降低了运维耦合。当然，Pull 也有其限制：目标必须能被 Prometheus 网络可达，位于 NAT 后或只在短时间内存在的任务不适合直接拉取，这正是 Pushgateway 与 Agent 模式要解决的问题，后文会进一步比较。

在拓扑上，Prometheus 通常与抓取目标保持网络方向的单向可达。本项目中所有组件部署在同一台 openEuler 主机上，Prometheus 抓取 `127.0.0.1:9090`、`127.0.0.1:9100`、`127.0.0.1:9180`、`127.0.0.1:9115` 等本地端点，黑盒探测目标则覆盖本机上的 OpenStack API、数据库、消息队列与 OVSDB 端口；CloudOps 运行在 Kubernetes 的 `cloudops` 命名空间中，通过 `PROM_URL=http://192.168.43.5:9090` 与 `AM_URL=http://192.168.43.5:9093` 访问宿主机上的监控服务。这种跨网络域的访问在实验环境中依赖扁平网络互通，在生产环境中则应通过反向代理、TLS 与认证进行加固。

## 26.3 Prometheus 2.53.3 组件构成与职责

本项目使用的 Prometheus 版本为 2.53.3，通过 openEuler 仓库的 `prometheus2` RPM 包安装，由 systemd 单元 `prometheus.service` 管理，监听 9090 端口。Prometheus 以单一静态二进制运行，内部由若干逻辑模块组成，理解这些模块有助于定位问题与规划容量。

服务发现模块（Service Discovery）负责维护目标集合。它支持静态配置、文件、DNS、Kubernetes、Consul 等多种发现机制，并把发现结果统一转换为带元标签的目标。抓取模块（Scraper）按任务划分抓取池，每个抓取池维护自己的目标列表、抓取间隔与并发控制；同一任务内的目标并发抓取，不同任务之间也可以并行。存储模块（TSDB）负责样本追加、查询与块管理，是 Prometheus 的资源消耗主体。HTTP API 模块对外提供 `/api/v1/query`、`/api/v1/query_range`、`/api/v1/series`、`/api/v1/labels`、`/api/v1/targets`、`/api/v1/rules`、`/api/v1/alerts`、`/api/v1/status` 等接口，Grafana、CloudOps 以及自动化脚本都通过它访问数据。规则管理器（Rule Manager）按规则组周期求值，告警规则产生活跃告警并同步给通知模块，记录规则把计算结果写回 TSDB。通知模块（Notifier）负责把 firing/resolved 告警推送到 Alertmanager，并处理重试队列。此外，Prometheus 还内置了 Web UI（9090 根路径）与控制台模板，便于直接查看 Targets、Rules、Alerts 与 Graph。

在 2.53.3 版本中，`--web.enable-lifecycle` 选项允许通过 HTTP `POST /-/reload` 触发热加载，而无需重启进程。本项目的部署脚本 `/etc/default/prometheus` 中配置了 `PROMETHEUS_OPTS`，包含 `--config.file=/etc/prometheus/prometheus.yml`、`--storage.tsdb.path=/var/lib/prometheus/data`、`--storage.tsdb.retention.time=15d` 与 `--web.enable-lifecycle`。热加载只重新读取配置文件和规则文件，不会清空已有数据；但某些参数（例如存储路径、保留时间）属于启动参数，修改后仍需重启服务。规则热加载失败时，Prometheus 会保留上一次成功加载的配置并在日志中报告错误，因此变更前使用 `promtool` 校验是必要的工程习惯。

| 组件 | 版本 | 监听端口 | 配置文件/数据目录 | 在本项目中的职责 |
|---|---|---|---|---|
| Prometheus | 2.53.3 | 9090 | `/etc/prometheus/prometheus.yml`、`/var/lib/prometheus/data` | 抓取、存储、PromQL 查询、规则评估 |
| Alertmanager | 0.26.0 | 9093 | `/etc/prometheus/alertmanager.yml` | 告警分组、抑制、静默、路由与通知 |
| Grafana | 9.2.10 | 3000 | `/etc/grafana/provisioning/`、`/var/lib/grafana/dashboards` | 仪表盘可视化与数据源代理 |
| node_exporter | 1.7.0 | 9100 | 由 systemd 单元管理 | 宿主机 CPU、内存、磁盘、网络指标 |
| openstack-exporter | 1.7.0 | 9180 | `/etc/openstack-exporter/clouds.yaml` | 通过 OpenStack API 采集业务指标 |
| blackbox_exporter | 0.24.0 | 9115 | `/etc/prometheus/blackbox.yml` | HTTP/TCP 端点可用性与耗时探测 |
| metrics-server | 0.7.1 | 集群内 Service | `kube-system` | Kubernetes 节点与 Pod 资源用量 |

表 26-2 本项目可观测性组件清单与职责

需要区分“Prometheus 自身组件”与“Prometheus 生态组件”。Alertmanager 是独立进程，负责告警的后处理，Prometheus 只负责评估规则并把告警推给它；Grafana 是独立的可视化系统，Prometheus 只是其数据源之一；Exporter 是独立的目标端程序，Prometheus 通过通用 HTTP 协议抓取它们。把这些组件拆开的好处是职责清晰、可独立升级与扩展，例如可以替换 Grafana 而不影响告警，也可以在多个 Prometheus 实例前共享同一套 Alertmanager 集群。

## 26.4 TSDB 存储模型与 WAL 机制

Prometheus 的时序数据库（TSDB）是专为时间序列设计的单机嵌入式存储，不依赖外部数据库。理解其存储结构，对于容量规划、查询性能分析与故障恢复非常重要。TSDB 中的基本数据单元是样本，一个样本由时间序列标识（指标名与标签集合）、毫秒级时间戳与 64 位浮点数值组成。所有同名同标签的样本构成一条时间序列（Series），在内存中由倒排索引与标签哈希定位。

在写入路径上，新样本首先进入内存中的 Head Block。Head 保存最近一段时间的数据（默认覆盖约 2 小时范围），同时把每次追加操作写入预写日志（Write-Ahead Log，WAL）。WAL 由多个分段文件组成，每个分段默认最大 128 MB，写入时顺序追加并周期性执行 fsync；当 WAL 累积到一定大小后，Prometheus 会执行检查点（Checkpoint），把较旧的 WAL 内容压缩为检查点记录，从而控制重启回放时间。WAL 的作用是崩溃恢复：进程异常退出后重启，会先重放 WAL 中尚未落盘到持久化块的数据，尽量保证已接收样本不丢失。需要注意，WAL 只能保护进程崩溃场景，不能替代副本或远程存储；如果宿主机磁盘损坏或整机宕机导致数据目录不可用，本地数据仍会丢失。

当 Head 中的数据达到时间范围阈值后，Prometheus 将其切分为不可变的持久化块（Block），每个块通常覆盖 2 小时，目录名以时间范围命名。每个块内部包含数据块文件（chunks）、索引文件（index）与元数据文件（meta.json），并带有用于删除标记的 tombstone 文件。后台压缩器会持续把相邻的小块合并为更大的块，默认的块范围序列为 2 小时、6 小时、18 小时、54 小时，通过多级合并减少文件数量、提升查询效率并回收被删除序列占用的空间。保留策略（Retention）按时间或大小清理过期块：本项目通过 `--storage.tsdb.retention.time=15d` 设置保留 15 天，未显式设置大小上限；过期块被删除后，磁盘空间才会真正释放。

查询路径同时覆盖 Head 与持久化块。对于近期查询，Prometheus 直接从内存 Head 读取，并结合 WAL 之外的已加载块；对较长时间范围的查询，则按时间范围定位相关块，利用索引中的标签倒排表与时间索引定位 chunk，再在内存中按选择器过滤并计算。PromQL 的区间向量函数（如 `rate`）需要读取区间内所有原始样本，因此查询时间范围越大、序列越多，内存与 CPU 开销越高。理解这一点，可以解释为什么高基数标签会显著放大内存占用：每条时间序列都需要在 Head 中维护索引、标签集合与样本缓冲，序列数量爆炸会直接导致内存压力与抓取变慢。

| 存储结构 | 作用 | 关键参数/默认值 | 工程含义 |
|---|---|---|---|
| Head Block | 承载最近写入的内存块 | 约 2 小时范围 | 内存占用的主要来源，受活跃序列数影响 |
| WAL | 顺序记录追加操作，用于崩溃恢复 | 分段约 128 MB，周期检查点 | 重启时回放，影响恢复时间；不防整机丢失 |
| 持久化 Block | 不可变的时间块 | 初始 2 小时，压缩至 6/18/54 小时 | 查询按块裁剪，压缩降低文件数 |
| Tombstone | 记录被删除的序列区间 | 随块管理 | 删除不会立即释放磁盘，需等待压缩或清理 |
| Retention | 按时间或大小清理旧数据 | 本项目 15 天 | 需与磁盘容量、业务留存要求匹配 |

表 26-3 TSDB 核心存储结构与关键参数

在容量规划上，可以用“活跃序列数 × 采样频率 × 单样本字节数 × 保留时间”进行粗略估算。Prometheus 实际存储采用压缩编码，单样本在磁盘上的平均占用通常明显小于内存中的原始结构，但索引、标签字符串、块元数据与 WAL 都会带来额外开销。以本项目为例，14 个抓取目标中 openstack-exporter 暴露约 85 条 OpenStack 指标（每条指标还可能带多个标签组合），叠加 node_exporter 与黑盒探测指标，整体序列规模在数千条量级，15 天保留时间下磁盘占用可以通过 `du -sh /var/lib/prometheus/data` 观察；如果未来接入更多 OpenStack 项目或多台计算节点，序列数会随租户、实例、网络等维度增长，届时应重新评估保留天数与抓取间隔。文档中给出的经验是：`openstack-exporter` 的抓取间隔可从 60 秒调到 120 秒，以降低采集开销与存储增长速度。

## 26.5 指标模型与四种指标类型

Prometheus 的数据模型可以概括为“指标名 + 标签集合 + 时间戳 + 数值”。指标名（Metric Name）描述被度量的对象或事件，例如 `node_cpu_seconds_total`、`openstack_nova_total_vms`、`probe_success`；标签（Label）是键值对，用于区分同一指标下的不同维度，例如 `instance="192.168.43.5:9100"`、`job="node"`、`mode="idle"`、`mountpoint="/"`。在内部，指标名也以特殊标签 `__name__` 存储，因此 `http_requests_total{job="api"}` 与 `{__name__="http_requests_total",job="api"}` 是等价的。每个样本由时间戳与浮点数值构成，Prometheus 默认以抓取时刻作为样本时间戳（除非目标通过 `honor_timestamps` 提供自身时间戳）。

指标命名遵循一套约定：名称通常由“子系统/对象 + 度量维度 + 单位后缀”组成，统一使用小写字母、数字与下划线，例如以 `_total` 结尾表示 Counter，以 `_seconds`、`_bytes`、`_bytes_total` 表示单位；不要在同一指标中混用单位与量纲。良好的命名不仅提高可读性，也让告警规则与仪表盘的查询更稳定。更重要的是，指标名应当描述“稳定的事实”，而不是“变化过快的值”，否则会让时间序列失去可聚合性。

Counter（计数器）是只增不减的累积值，典型场景包括 CPU 时间累计、网络字节累计、请求总数、磁盘读写次数。Counter 在进程重启时会归零，因此原始值本身没有直接意义，必须配合 `rate()`、`increase()`、`irate()` 等函数在区间上计算增长速率或增量；这些函数会自动处理归零导致的回落。本项目中 `node_cpu_seconds_total`、`node_network_receive_bytes_total`、`node_disk_read_bytes_total` 都是 Counter，Grafana 面板中的 CPU 使用率、网卡吞吐均通过 `rate()` 计算得到。

Gauge（仪表盘）是可增可减的瞬时值，例如当前内存可用字节数、系统负载、当前运行的实例数、服务是否存活（0 或 1）、探测耗时、队列中消息数量。Gauge 直接反映某一时刻的状态，通常不需要 `rate()`；它可以直接比较阈值、计算比例、做最大值最小值聚合。本项目中 `node_memory_MemAvailable_bytes`、`node_load1`、`openstack_nova_total_vms`、`probe_success`、`probe_duration_seconds` 都属于 Gauge。需要警惕的是，不要对 Gauge 使用 `rate()`：对已经表示“瞬时速率”的值再做一次差分，会得到没有物理意义的二阶变化率。

Histogram（直方图）用于统计观测值的分布，例如请求延迟、响应大小。它由客户端按预设桶边界（Bucket）累积计数，暴露为三类序列：`_bucket{le="0.1"}`、`_sum` 与 `_count`，其中 `_bucket` 标签 `le` 表示“小于等于该边界的观测数量”，`+Inf` 桶计数等于总观测次数。Histogram 的核心优势是可在服务端聚合：多个实例的桶可以直接相加，再通过 `histogram_quantile()` 计算全局分位数，例如根据请求延迟估算 P95、P99。其代价是分位数精度受桶边界限制，边界越密存储开销越大，因此客户端应结合业务目标设计桶，而不是盲目使用默认值。

Summary（摘要）同样用于统计分布，但它在客户端计算分位数并直接暴露为带 `quantile` 标签的序列，例如 `rpc_duration_seconds{quantile="0.95"}`，同时提供 `_sum` 与 `_count`。Summary 的优点是分位数由客户端精确计算，缺点是分位数不可跨实例聚合：把多个实例的 P95 相加或取平均得不到全局 P95，只能对 `_sum` 与 `_count` 计算平均响应时间。因此，当需要跨实例、跨 Pod 汇总分位数时，应优先选择 Histogram；当单实例延迟分位数极为重要且无需聚合时，可考虑 Summary。

| 类型 | 值的变化 | 命名特征 | 典型函数 | 可聚合性 | 本项目示例/说明 |
|---|---|---|---|---|---|
| Counter | 只增，重启归零 | 常以 `_total` 结尾 | `rate`、`increase`、`irate` | 可相加，再求速率 | `node_cpu_seconds_total`、`node_network_receive_bytes_total` |
| Gauge | 可增可减 | 常带单位后缀或状态名 | 比较、比例、`max`、`min` | 可直接聚合 | `node_load1`、`probe_success`、`openstack_glance_images` |
| Histogram | 桶计数累积 | `_bucket`、`_sum`、`_count` | `histogram_quantile`、`rate` | 桶可相加，分位数可汇总 | 适用于延迟/大小分布；当前告警规则未使用 |
| Summary | 客户端分位数 | `{quantile="..."}`、`_sum`、`_count` | `quantile_over_time`、均值 | 分位数不可聚合 | 适用于单实例精确分位数场景 |

表 26-4 四种指标类型对比

选择指标类型时应回到问题本身：需要回答“累计发生了多少次”就用 Counter；需要回答“现在是多少”就用 Gauge；需要回答“分布在什么区间、多少比例低于阈值”就用 Histogram；需要回答“单个实例的精确分位数”且明确不跨实例聚合时才考虑 Summary。很多监控系统的误区是把所有数值都做成 Gauge，导致无法正确计算速率与增量；或者在 Counter 上直接设置“大于某绝对值”的告警，重启归零后立刻误报。类型语义决定了查询方式，也决定了告警规则是否可靠。

## 26.6 标签设计与基数控制

标签是 Prometheus 最强大的能力，也是其最常见的风险来源。标签的目标是提供“用于筛选、聚合、分组与告警路由的维度”，而不是存放任意业务数据。判断一个字段是否适合作为标签，可以从三个问题出发：它是否在时间上相对稳定？它是否需要被用于查询过滤或聚合分组？它的取值范围是否有限且可控？如果答案是否定的，这个字段大概率不应成为标签，而应放在日志中，或者通过 Recording Rules 预聚合后丢弃原始维度。

基数（Cardinality）指的是某个指标下不同标签组合形成的时间序列数量。基数不是标签个数的简单相加，而是各标签取值数量的乘积：例如一个指标有 `project`（20 个取值）与 `instance`（100 个取值）两个标签，就可能产生 2000 条序列；如果再加入 `request_id`（每次请求不同），序列数量将随请求量无限增长。高基数会带来一系列连锁问题：Head 内存膨胀、抓取解析变慢、WAL 与块体积增长、查询扫描序列过多导致超时、告警规则求值延迟，最终可能使 Prometheus 因内存不足而崩溃。因此，基数控制是 Prometheus 运维的首要纪律。

在本项目中，需要重点关注的标签维度包括实例地址 `instance`、任务名 `job`、服务名 `service`、主机名 `hostname`、租户 `tenant`、实例状态 `status`、挂载点 `mountpoint`、设备 `device`、CPU 模式 `mode`、资源类型 `resourcetype`、网络名称 `network_name` 等。这些标签大多取值有限，适合用于筛选与分组；但 `openstack_nova_server_status` 这类带实例名称标签的指标会随实例数量增长，`openstack_nova_limits_*` 会随项目数量增长，在实例规模扩大后需要评估序列总量。相对危险的做法是把实例名称、IP 端口、URL 路径、容器 ID、用户名等直接作为标签附加到高频采集的 Counter 上；更安全的做法是保留有限维度，把明细信息放到日志或按需生成的 Recording Rules 中。

| 标签设计反例 | 产生的问题 | 推荐做法 |
|---|---|---|
| 把 `request_id` 作为标签 | 每次请求生成新序列，基数无上限 | 写入日志或追踪系统，指标只保留路径/状态码等有限维度 |
| 把完整 URL 作为标签 | 路径参数导致取值爆炸 | 路由模板归一化，如 `/api/v1/servers/{id}` |
| 把用户 ID、邮箱作为标签 | 序列数随用户数增长，且涉及隐私 | 仅按角色/租户等有限维度聚合 |
| 把时间戳写入标签值 | 每次抓取产生新序列 | 时间信息由样本时间戳天然表达 |
| 对磁盘设备名不做过滤 | 虚拟设备、临时挂载点制造噪声 | `metric_relabel_configs` 丢弃无关设备或挂载点 |
| 标签值大小写、空值不统一 | 同一维度被拆成多条序列 | 在 Exporter 或重标记阶段规范化 |

表 26-5 常见标签设计问题与改进方式

在工程手段上，Prometheus 提供了多层防线。第一层是 Exporter 侧的采集配置，例如 node_exporter 可以通过 `--collector.filesystem.fs-types-exclude` 排除虚拟文件系统，通过 `--collector.netdev.device-exclude` 排除虚拟网卡；openstack-exporter 可以通过 `--disable-metric` 关闭已知问题指标与不需要的指标。第二层是抓取配置中的 `metric_relabel_configs`，在样本入库前按正则丢弃整个指标或改写标签，例如丢弃 `openstack_nova_server_status` 中的实例名字标签、删除高基数 URL 路径。第三层是抓取配置中的限额参数，例如 `sample_limit`、`target_limit`、`label_limit`、`label_name_length_limit`、`label_value_length_limit`，超过限制时本次抓取标记失败，从而避免异常目标拖垮整个 Server。第四层是监控自身，通过 `prometheus_tsdb_head_series`、`prometheus_target_scrapes_sample_duplicate_timestamp_total` 等内部指标观察序列增长趋势，在基数异常上升时及时告警。

还需要区分两类标签：一类是目标标签，由服务发现、`static_configs`、`relabel_configs` 产生，附加到该目标抓取的所有样本上，例如 `job`、`instance`、`service`；另一类是样本标签，来自 Exporter 暴露的原始指标，例如 `mode`、`mountpoint`、`status`。`relabel_configs` 作用于抓取前，适合根据目标元信息决定抓不抓、抓到哪、附加什么标签；`metric_relabel_configs` 作用于抓取后，适合按照样本指标名与标签删除或改写数据。两者时机不同，不能混用：例如 `up{job="node"}` 中的 `job` 标签无法通过 `metric_relabel_configs` 删除，因为它属于目标标签体系；而删除某个不需要的 `node_*` 指标则只能在 `metric_relabel_configs` 中完成。

## 26.7 抓取任务、服务发现与重标记

Prometheus 的主配置文件由全局配置、告警配置、规则文件列表与抓取配置四部分组成。全局配置定义默认抓取间隔、评估间隔、抓取超时与外部标签；`alerting` 指定 Alertmanager 地址；`rule_files` 指定规则文件路径模式；`scrape_configs` 定义一个或多个抓取任务。本项目的 `/etc/prometheus/prometheus.yml` 由 `scripts/deploy-monitoring.sh` 生成，其核心内容如下（省略黑盒任务的完整目标列表）：

```yaml
global:
  scrape_interval: 30s
  evaluation_interval: 30s
  scrape_timeout: 10s
  external_labels:
    cluster: openstack-aio
    host: k8s-master

alerting:
  alertmanagers:
    - static_configs:
        - targets: ['127.0.0.1:9093']

rule_files:
  - /etc/prometheus/rules/*.yml

scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['127.0.0.1:9090']

  - job_name: node
    static_configs:
      - targets: ['127.0.0.1:9100']
        labels:
          instance: '192.168.43.5'

  - job_name: openstack-exporter
    scrape_interval: 60s
    scrape_timeout: 50s
    static_configs:
      - targets: ['127.0.0.1:9180']
        labels:
          service: openstack

  - job_name: blackbox-http
    metrics_path: /probe
    params:
      module: [http_2xx]
    static_configs:
      - targets:
        - http://192.168.43.5:5000/v3
        - http://192.168.43.5:8774/v2.1
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: 127.0.0.1:9115
```

这段配置体现了几个关键实践。第一，`scrape_interval` 与 `evaluation_interval` 统一为 30 秒，符合实验环境资源有限的特点；`openstack-exporter` 因为一次全量采集需要调用多个 OpenStack API、耗时约 1.3 秒，单独调整为 60 秒抓取、50 秒超时，避免与其他任务争夺资源。第二，`static_configs` 中的 `labels` 可以覆盖默认的 `instance` 标签，项目把 node_exporter 的 `instance` 改写为宿主机 IP `192.168.43.5`，而非 `127.0.0.1:9100`，这样仪表盘与告警中展示的实例地址更符合运维语义。第三，`external_labels` 为所有对外发送的数据附加 `cluster=openstack-aio` 与 `host=<hostname>`，在多集群联邦或远程存储场景中用于区分数据来源。

服务发现方面，静态配置适合节点数量少、变化不频繁的环境；当目标数量增加或生命周期短暂（例如 Kubernetes Pod）时，应使用动态发现。Prometheus 支持 `file_sd_configs`（读取 JSON/YAML 目标文件，文件变化自动生效）、`dns_sd_configs`（按 DNS SRV/A 记录发现）、`kubernetes_sd_configs`（按 node、pod、service、endpoints、ingress 等角色发现集群资源）、`consul_sd_configs`、`http_sd_configs` 等。以 `kubernetes_sd_configs` 为例，当角色为 `node` 时，Prometheus 会为每个节点生成目标，并附带 `__meta_kubernetes_node_name`、`__meta_kubernetes_node_address_InternalIP` 等元标签；运维人员通过 `relabel_configs` 把这些元标签映射为 `instance`、`node` 等业务标签，并过滤掉不健康或不需要的节点。这种“发现产生元标签、重标记决定最终标签”的模式，是 Prometheus 适配动态基础设施的核心机制。

重标记（Relabeling）的动作包括 `replace`、`keep`、`drop`、`hashmod`、`labelmap`、`labeldrop`、`labelkeep`。其中 `keep` 与 `drop` 按正则匹配结果保留或丢弃整个目标/指标；`replace` 用正则捕获组替换目标标签；`hashmod` 常用于分片，将目标按哈希值分配给多个 Prometheus 实例；`labelmap` 把一组元标签映射为普通标签；`labeldrop` 与 `labelkeep` 用于裁剪标签集合。黑盒探测任务的重标记链是理解这一机制的经典案例：`static_configs.targets` 中配置的是被探测的 URL 或地址，Prometheus 默认会把它当作抓取目标，但真正要抓取的是 blackbox_exporter 的 `/probe` 接口。因此第一步把原始 `__address__` 复制到 `__param_target`，让请求带上 `target` 参数；第二步把 `__param_target` 复制到 `instance`，保留被探测对象的身份；第三步把 `__address__` 改写为 `127.0.0.1:9115`，使请求真正发往 blackbox_exporter。与此同时，`params.module` 指定使用 `http_2xx` 或 `tcp_connect` 模块。经过这三步，Prometheus 抓取的是 exporter 的探测结果，而样本上的 `instance` 仍然指向被探测端点，仪表盘与告警便可以直接按端点展示。

当需要纳管多台物理主机时，可以把节点目标从主配置中拆出，交给 `file_sd_configs` 动态读取：目标文件变更后无需重载 Prometheus，下一次刷新即可生效。例如：

```yaml
scrape_configs:
  - job_name: node
    file_sd_configs:
      - files:
          - /etc/prometheus/targets/nodes.yml
        refresh_interval: 1m
```

对应的目标文件可写成如下形式，每个条目可携带自己的 `labels`，用于区分主机角色或环境：

```yaml
- targets: ['192.168.43.5:9100']
  labels:
    role: controller
- targets: ['192.168.43.6:9100']
  labels:
    role: compute
```

这种拆分使主机清单可以独立维护，也为后续按 `role` 分组告警与筛选仪表盘留出了标签基础。

| job | 目标数量 | 抓取间隔 | 抓取路径/模块 | 关键标签与说明 |
|---|---|---|---|---|
| `prometheus` | 1 | 30s | `/metrics` | `127.0.0.1:9090`，采集自身运行指标 |
| `node` | 1 | 30s | `/metrics` | `127.0.0.1:9100`，`instance` 覆盖为 `192.168.43.5` |
| `openstack-exporter` | 1 | 60s | `/metrics` | `127.0.0.1:9180`，附加 `service=openstack`，超时 50s |
| `blackbox-http` | 6 | 30s | `/probe`，模块 `http_2xx` | Keystone、Nova、Placement、Glance、Neutron、Horizon |
| `blackbox-tcp` | 5 | 30s | `/probe`，模块 `tcp_connect` | MariaDB、RabbitMQ、Memcached、OVSDB、novncproxy |

表 26-6 本项目 5 个抓取任务与 14 个目标的配置概览

## 26.8 联邦、高可用与远程存储

当监控规模从单机扩展到多集群时，单个 Prometheus 实例会面临存储容量、查询压力与单点故障三重限制。Prometheus 生态为此提供了联邦、高可用、远程存储与 Agent 模式等机制，理解这些概念有助于在实验环境之外规划生产架构。

联邦（Federation）允许一个 Prometheus 实例从另一个 Prometheus 实例抓取聚合后的指标。上级 Prometheus 配置一个指向下级 `/federate` 端点的任务，通过 `params.match[]` 指定需要拉取的指标集合，通常只拉取由 Recording Rules 预聚合的少量指标，而不是全部原始数据。联邦适合“分级汇总”场景：边缘集群保留明细数据，中心集群只汇总集群级容量与健康指标，从而控制跨集群传输量与中心存储规模。使用联邦时应注意，`/federate` 默认会返回匹配序列的当前值，抓取频率与 `match[]` 设计不当会导致中心数据不完整或冗余；一般建议下级先用 Recording Rules 生成稳定的聚合指标，再以较长间隔联邦到上级。

高可用（HA）部署通常采用两个配置相同的 Prometheus 实例同时抓取相同目标，各自独立存储与评估规则。由于两个实例都会发送告警，Alertmanager 需要通过集群机制对告警去重，避免重复通知；查询侧则需要通过支持去重的查询层（例如 Thanos Query、Thanos Querier 或兼容的网关）合并结果。Prometheus 本身不提供自动选主或副本复制，两个实例的本地数据可能因抓取时刻、失败重试而略有差异，因此高可用方案的重点是“告警不丢不重”与“查询可合并”，而不是追求两份 WAL 完全一致。对于需要长期保存与跨实例查询的场景，可以启用远程写（Remote Write），把样本实时发送到远程存储系统，例如 Thanos、VictoriaMetrics、Mimir 或云厂商托管时序服务；远程读（Remote Read）则允许 Prometheus 查询远程历史数据，但并非所有查询都支持远端下推，需评估兼容性。Thanos Sidecar 模式则把 Prometheus 的持久化块上传到对象存储，并提供全局查询与降采样能力，适合多集群长期保留。

Agent 模式是 Prometheus 面向大规模采集场景的轻量运行方式：它保留服务发现、抓取、WAL 与远程写能力，但关闭本地查询与规则评估，从而降低资源占用，常作为边缘采集器把数据发往中心存储。需要注意的是，Agent 模式依赖远程写，且不提供本地 PromQL 查询，因此不适合完全没有中心存储的独立部署。

回到本项目，当前环境是单节点实验环境，Prometheus 与 OpenStack 部署在同一台主机上，既没有远程存储，也没有多副本与联邦。这带来两个已知限制：第一，宿主机宕机时监控系统与业务系统会同时不可用，无法通过外部监控发现主机失联；第二，本地 TSDB 保留 15 天，历史数据无法跨实例共享。文档中已明确把“单节点监控、无远程存储、无认证暴露”列为已知限制。若未来需要增强，可按以下方向扩展：将 Prometheus 迁移到独立监控节点并配置外部 blackbox 探测，以区分“被监控主机宕机”与“监控系统宕机”；部署两个 Prometheus 实例并接入 Alertmanager 集群与 Thanos Query，实现告警去重与统一查询；通过 Remote Write 将关键聚合指标写入长期存储；为 9090、9093、3000 等端口增加反向代理、TLS 与访问认证。以上均属于扩展建议，当前仓库未实现，不应在运维文档中当作已有能力描述。

## 26.9 Pull 与 Push 模式的工程对比

在监控系统设计中，Pull 与 Push 的争论长期存在。Pull 模式由监控服务端主动拉取，目标只需暴露 HTTP 端点；Push 模式由目标主动把指标发送到服务端或网关。两种模式各有适用边界，不能简单地说哪一种更先进。

| 对比维度 | Pull 模式 | Push 模式 |
|---|---|---|
| 发起方 | Prometheus Server | 被监控目标/Agent |
| 目标要求 | 暴露 HTTP `/metrics` 端点 | 实现推送协议或接入客户端库 |
| 网络方向 | 监控端到目标端可达 | 目标到监控端可达 |
| 采集节奏控制 | 监控端统一控制间隔与超时 | 目标自行决定发送频率，易失控 |
| 目标健康判断 | 通过 `up` 指标直接判断 | 需额外依赖“最近上报时间”判断 |
| 动态环境适配 | 依赖服务发现与重标记 | 新实例启动后自行注册，天然适配 |
| 典型风险 | NAT/防火墙后目标不可达；短生命周期任务抓不到 | 指标洪泛、重复上报、网关成为状态瓶颈 |
| 典型代表 | Prometheus 抓取 Exporter | Pushgateway、StatsD、OTLP 推送 |

表 26-7 Pull 与 Push 模式对比

Prometheus 生态并非完全排斥 Push。对于批处理任务（Batch Job）、定时备份脚本、短暂存在的 Container Job 等生命周期短于抓取间隔的目标，Prometheus 往往来不及抓取任务就结束了；此时可以使用 Pushgateway：任务结束后把最终指标推送到网关，Prometheus 再周期性抓取网关。Pushgateway 的语义与直接抓取不同，它会“记住”每个分组最后推送的值，不会因为任务结束而自动过期，因此需要在任务结束或定时清理时主动删除对应分组，否则会留下陈旧数据导致误告警。此外，Pushgateway 会把推送时间记录为 `push_time_seconds`，但样本时间戳默认是 Prometheus 抓取时刻而非推送时刻（除非显式携带时间戳并开启相应配置），这会影响速率函数的计算，使用时应确保推送的是适合作为快照的 Gauge 值，而不是依赖精确时间间隔的 Counter 速率。

在本项目中，长期运行的服务与主机全部通过 Pull 方式采集：node_exporter、openstack-exporter、blackbox_exporter 均暴露稳定的 HTTP 端点，由 Prometheus 统一抓取，抓取间隔与超时集中管理，目标健康状态通过 `up` 指标与告警规则监控。CloudOps 的 `sampler.py` 则采用另一种“应用侧主动采样”的方式：后台线程每 30 秒调用主机 Agent、MariaDB、RabbitMQ、Memcached 接口，把结果写入 SQLite 采样表，用于平台页面趋势展示与告警历史同步。这种应用侧采样与 Prometheus 拉取并存的设计，原因在于 CloudOps 需要展示的数据并不全部由 Prometheus 采集，且平台希望把采样结果保存在自有数据库中以便统一查询与清理；但它也带来了数据口径差异，例如同一台主机的 CPU 使用率在 CloudOps 采样表与 Prometheus TSDB 中分别计算，运维排查时应注意区分数据来源与采样时刻。

工程选择上，可以遵循一个简单原则：长期运行、可被监控端访问的服务优先使用 Pull，配合 Exporter 与服务发现；无法被监控端访问、位于 NAT 后或生命周期短暂的任务，使用 Pushgateway 或 Agent 主动推送；需要跨集群长期保留与全局查询时，在 Pull 基础之上叠加远程写与联邦。无论采用哪种模式，都应坚持“指标类型语义正确、标签基数可控、采集间隔与超时匹配、告警规则可验证”这四条底线，否则采集方式再灵活也无法形成可靠的监控体系。

## 本章小结

本章围绕 Prometheus 的架构与指标模型展开，从可观测性三支柱出发，说明了指标在监控体系中的定位与边界。Prometheus 采用 Pull 模型，通过服务发现获取目标、通过重标记决定抓取对象与标签、按任务周期发起 HTTP 抓取，并以 `up` 等内建指标反映抓取健康度。Prometheus 2.53.3 以单进程集成服务发现、抓取、TSDB、PromQL 查询、规则评估与告警通知等模块，本项目通过 RPM 安装并监听 9090，配置 30 秒全局抓取间隔、15 天本地保留、5 个抓取任务共 14 个目标。

在存储层面，TSDB 由内存 Head、持久化块、WAL、检查点、压缩与保留策略构成，WAL 保障进程崩溃恢复，持久化块通过多级压缩控制文件数量，保留策略决定磁盘占用上限。在指标模型层面，Counter、Gauge、Histogram、Summary 四种类型具有不同的语义与查询方式，类型选择错误会直接导致告警误判；标签是 Prometheus 的维度表达能力所在，但高基数会引发内存、存储与查询问题，需要通过命名规范、采集端过滤、`metric_relabel_configs` 与限额参数进行治理。

在扩展能力层面，联邦用于分级汇总，高可用通过多副本加去重实现，远程存储与 Agent 模式解决长期保留与大规模采集问题；本项目当前为单节点部署，存在监控与业务同机、无远程存储、无认证暴露等限制，相关改进应作为扩展建议明确标注。最后，Pull 与 Push 各有适用场景，长期服务优先 Pull，短生命周期任务可借助 Pushgateway，但都要保证指标语义正确与基数可控。掌握这些模型与权衡，是后续编写 Exporter、PromQL、告警规则与仪表盘的基础。

## 思考与实践

1. 为什么 Prometheus 选择 Pull 模型？请结合目标发现、健康判断、采集节奏控制与网络可达性四个方面，说明 Pull 的优势与至少两个局限。
2. 某监控系统把用户 ID 作为标签附加到所有 HTTP 请求计数指标上，请分析这会对 TSDB 的内存、存储、查询与告警产生什么影响，并给出三种降低基数的改造方案。
3. 阅读本项目的 `/etc/prometheus/prometheus.yml`，说明 `blackbox-http` 任务中三条 `relabel_configs` 各自的作用；如果要把探测目标从 6 个扩展到 10 个，需要修改哪些部分？
4. 解释 Counter 与 Gauge 的语义差异。为什么 `node_cpu_seconds_total` 的告警必须使用 `rate()` 而不能直接设置绝对值阈值？如果进程重启导致 Counter 归零，`rate()` 如何处理？
5. 假设需要把本项目的单节点 Prometheus 改造为双副本高可用架构，请画出组件拓扑（可用文字或 ASCII 图），说明两个实例的抓取配置、`external_labels`、Alertmanager 集群与查询去重分别应如何设计。
6. 结合本项目实际，列举 `openstack-exporter` 抓取间隔被设置为 60 秒、超时 50 秒的原因；如果主机规格较低且 OpenStack API 响应变慢，应如何调整并验证调整效果？
