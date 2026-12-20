# 第 28 章 PromQL 与告警规则

> 所属篇章：第四篇 可观测性体系（第 26–31 章）

## 本章导读

采集到的指标只有经过查询与判断才能转化为可行动的信息。PromQL（Prometheus Query Language）是 Prometheus 内置的声明式查询语言，它不面向“逐行处理”，而是面向“向量选择与变换”：用户描述想要的时间序列集合、时间范围与运算关系，Prometheus 负责从 TSDB 中取出原始样本并计算出结果。Grafana 面板、CloudOps 监控趋势、告警规则表达式，本质上都是 PromQL 查询，因此掌握 PromQL 的类型系统、函数语义与常见陷阱，是使用 Prometheus 的核心技能。

告警规则则是把“查询结果”转化为“告警事件”的桥梁。一条告警规则由告警名称、PromQL 表达式、持续时间 `for`、标签 `labels` 与注解 `annotations` 组成；当表达式返回非空结果并持续满足条件达到 `for` 时长后，告警从 pending 进入 firing，由 Prometheus 推送给 Alertmanager。规则写得不严谨，会导致告警风暴、漏报或长期 pending 不恢复；阈值定得不合理，会让运维人员对告警失去信任。本章将以 PromQL 语言机制为主线，结合本项目 `/etc/prometheus/rules/` 下的 `openstack.yml`、`host.yml`、`blackbox.yml` 三组共 10 条告警规则，以及 CloudOps 平台的自定义告警规则管理功能，讲解查询、聚合、速率计算、预测、分位数、记录规则、告警规则结构、阈值设计方法与规则测试手段。

**学习目标：**

1. 掌握 PromQL 四种表达式类型与求值时间、lookback、陈旧标记等基础概念。
2. 熟练使用选择器、标签匹配、区间向量与时间修饰符。
3. 理解 `rate`、`irate`、`increase` 的差异与 Counter 重置处理。
4. 掌握聚合运算、向量匹配、`topk`、预测与分位数函数。
5. 能够编写规范的 Recording Rules 与 Alerting Rules，并理解模板变量。
6. 掌握阈值设计方法、常见误判场景与 `promtool test rules` 规则测试。

**关键词：** PromQL；瞬时向量；区间向量；rate；聚合；Recording Rules；Alerting Rules；阈值设计；规则测试

## 28.1 PromQL 类型系统与求值基础

PromQL 的表达式求值结果分为四种类型。瞬时向量（Instant Vector）是在某一求值时刻，每个匹配的时间序列对应一个样本值，例如 `node_load1` 返回当前所有 `node_load1` 序列及其最新值；区间向量（Range Vector）是在某一求值时刻，每个匹配的时间序列对应一个时间区间内的多个样本，例如 `node_load1[5m]` 返回过去 5 分钟内的样本集合；标量（Scalar）是单一数值，例如 `100` 或 `vector(1)` 产生的单样本瞬时向量与标量的运算结果；字符串（String）主要用于函数参数或注解模板。绝大多数查询函数与聚合函数只接受瞬时向量，`rate`、`increase`、`avg_over_time` 等区间函数则必须接受区间向量，理解这一点可以避免大量“expected type range vector”之类错误。

Prometheus 的求值时刻由查询参数决定。即时查询 `/api/v1/query?query=...&time=...` 在指定时间点求值，时间省略时取当前时间；范围查询 `/api/v1/query_range` 在给定 `start`、`end` 与 `step` 下按步长对每个时间点分别求值。对于每个瞬时向量选择器，Prometheus 会在求值时刻向前查找最近的一个样本，默认最多回溯 5 分钟（lookback delta）。如果超过 5 分钟没有新样本，该序列不会出现在结果中；如果目标明确标记了陈旧（staleness），序列也会被排除。这个机制解释了为什么目标停止抓取后，相关指标还能“残留”一段时间：在 lookback 窗口内仍返回最后样本，超过窗口后消失。因此，使用 `up == 0` 判断目标失联比使用业务指标 `== 0` 更可靠，因为目标失联时业务指标可能直接消失，而不是变成 0。

PromQL 的另一个基础概念是时间序列的身份由指标名与完整标签集合共同决定。二元运算默认按标签集合完全匹配进行配对，标签不一致的序列不会参与计算，除非显式使用 `on`、`ignoring`、`group_left`、`group_right` 或先通过聚合消除标签。这一规则既是 PromQL 强大表达力的来源，也是许多“结果为空”“标签丢失”问题的根源：例如直接把 `node_filesystem_avail_bytes` 与 `node_filesystem_size_bytes` 相除，只有当两个指标的标签集合（除指标名外）完全一致时才能配对；如果其中一个指标多了或少了某个标签，结果就会为空。理解向量匹配，是写好复杂查询的前提。

## 28.2 选择器、标签匹配与时间修饰符

选择器用于从 TSDB 中筛选时间序列。最简单的形式是直接写指标名，例如 `node_load1`；也可以写 `{__name__="node_load1"}`。标签匹配支持四种运算符：`=` 表示相等，`!=` 表示不等，`=~` 表示正则匹配，`!~` 表示正则不匹配。正则匹配默认是“完全锚定”的，即 `job=~"node"` 等价于 `job=~"^node$"`，不会匹配 `node-exporter`；如果需要前缀匹配，应写成 `job=~"node.*"`。多个匹配条件之间是逻辑与关系，例如 `node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}` 同时限定了挂载点与文件系统类型。空字符串可以匹配没有该标签的序列，例如 `{service=""}` 会选中所有不含 `service` 标签的序列，这一点在排查“标签丢失”时经常用到。

选择器常与聚合、函数组合使用。例如 `count(openstack_nova_server_status{status="ACTIVE"})` 先筛选出状态为 ACTIVE 的实例状态序列，再计数；`sum(rate(node_network_receive_bytes_total{device!="lo"}[2m]))` 先排除回环网卡，再计算每条网卡的接收速率并求和。在使用正则时要注意拒绝服务风险：过于宽泛的正则（例如 `.*`）会扫描大量序列，增加查询耗时；在 Grafana 变量中，正则通常用于根据用户输入动态筛选，应配合变量查询与合理的序列规模使用。

时间修饰符用于调整选择器的时间参考。`offset` 可以把求值时间向前平移，例如 `node_load1 offset 1h` 返回一小时前的负载值；`@` 修饰符可以固定求值到某个 Unix 时间戳或 `start()`、`end()`，例如在范围查询中比较当前值与区间起点值。`offset` 支持负值，例如 `offset -5m` 表示向后看 5 分钟，但需要谨慎使用，因为它可能引入未来数据。子查询（Subquery）允许在区间向量上再应用表达式，例如 `max_over_time(rate(http_requests_total[5m])[1h:1m])` 表示过去 1 小时内每分钟计算一次 5 分钟速率，再取最大值。子查询适合计算“速率的最大值/波动范围”，但会增加查询开销，应控制外层区间与内层步长的乘积。

```promql
# 基础选择与标签过滤
node_load1
node_load1{instance="192.168.43.5", job="node"}

# 正则的完整锚定：只匹配 job 为 node 或 openstack-exporter 的序列
up{job=~"node|openstack-exporter"}

# 排除回环网卡与虚拟文件系统
node_network_receive_bytes_total{device!="lo"}
node_filesystem_avail_bytes{mountpoint="/", fstype!~"tmpfs|overlay"}

# 时间平移与固定求值时刻
node_memory_MemAvailable_bytes offset 30m
node_load1 @ 1734566400

# 子查询：过去 1 小时内 5 分钟速率的峰值
max_over_time(rate(node_cpu_seconds_total{mode="idle"}[5m])[1h:1m])
```

使用选择器时还应关注标签的“来源”。`job`、`instance` 是目标标签，由抓取配置产生；`service` 在本项目 openstack-exporter 任务中由 `static_configs.labels` 附加；`mountpoint`、`device`、`mode` 等来自 Exporter 原始样本。如果查询结果不符合预期，可以先用 `curl` 调用 `/api/v1/series?match[]=<selector>` 查看实际存在的序列与标签，再回头修正表达式；直接对空结果反复猜测通常效率很低。此外，PromQL 提供 `label_replace` 与 `label_join` 两个标签变换函数，前者按正则从某个标签提取内容写入新标签，后者把多个标签拼接为一个标签。本项目自建 Grafana 仪表盘的“核心服务状态”面板就使用 `label_replace(openstack_nova_up, "service", "nova", "", "")` 为每条服务存活序列补充统一的 `service` 标签，使五个不同指标名能够在同一个 stat 面板中按服务名展示。需要说明的是，`label_replace` 只改变查询结果中的标签，不会修改 TSDB 中的原始序列，也不会影响告警规则中的标签匹配；它适合在展示层统一标签结构，但不应滥用，否则会让查询结果与原始数据之间的对应关系变得难以追踪。

## 28.3 区间向量与速率函数

区间向量通过在瞬时向量选择器后追加方括号时间范围得到，例如 `node_cpu_seconds_total{mode="idle"}[5m]`。区间向量本身不能直接用于比较或算术运算，必须配合接受区间向量的函数，如 `rate`、`irate`、`increase`、`delta`、`idelta`、`deriv`、`avg_over_time`、`max_over_time`、`min_over_time`、`count_over_time`、`quantile_over_time`、`predict_linear` 等。区间范围的选择需要与抓取间隔匹配：如果抓取间隔为 30 秒，5 分钟窗口大约包含 10 个样本，足以计算稳定速率；如果窗口过短，例如在 30 秒抓取间隔下使用 `[30s]`，窗口内可能只有一个样本，`rate` 会返回空结果；一般建议窗口至少覆盖 2 个采样点，告警场景建议覆盖 4 个以上采样点以降低抖动。

`rate()` 用于计算 Counter 在区间内的平均每秒增长速率。它会自动处理 Counter 因进程重启导致的归零：当序列值下降时，Prometheus 认为发生了一次重置，把下降后的值加到之前的值上继续计算，从而得到合理的增量。`rate()` 还会把计算结果外推到区间的起点与终点：它根据窗口内第一个样本与最后一个样本的时间位置，估算窗口边界处的增长，使得不同对齐方式的查询结果更接近真实速率。这种外推在样本稀疏或窗口边界附近可能产生轻微偏差，因此不要用极短窗口计算速率。`irate()` 则只使用区间内最后两个样本计算瞬时速率，对突发变化更敏感，适合仪表盘观察瞬时抖动，但不适合告警，因为单个样本的毛刺可能触发误报。`increase()` 返回区间内的总增量（等价于 `rate` 乘以区间秒数并做外推），适合回答“过去一小时增长了多少次请求”。

对于 Gauge，不能使用 `rate()`，而应使用 `delta()`、`idelta()` 或 `deriv()`。`delta()` 计算区间内第一个样本与最后一个样本的差值，`idelta()` 计算最后两个样本的差值，`deriv()` 基于线性回归估计每秒斜率。例如磁盘可用空间的变化速率可以用 `deriv(node_filesystem_avail_bytes{mountpoint="/"}[1h])`，预测磁盘写满时间可以用 `predict_linear(node_filesystem_avail_bytes{mountpoint="/"}[6h], 4*3600) < 0`，表示按过去 6 小时趋势线性外推，4 小时后可用空间将小于 0。预测函数对突增突降敏感，适合作为提前预警而不是精确容量承诺，阈值与窗口需要结合业务写入模式调整。

需要特别提醒 Counter 的“重置”与“缺失”的区别。`rate()` 能处理值下降的重置，但不能凭空补齐缺失的样本；如果目标在区间中一段没有被抓取，`rate()` 仍会基于现有样本外推，可能在抓取恢复后给出偏高的速率。因此，在目标频繁上下线的环境中，应结合 `up` 指标或抓取间隔设置合理的恢复观察窗口。另一个常见错误是对 Counter 使用 `max_over_time` 或直接比较原始值：Counter 的绝对值只增不减，比较绝对值无法反映当前速率；只有经过 `rate()` 或 `increase()` 转换后，才具有业务含义。

## 28.4 聚合运算与向量匹配

聚合运算把多条时间序列按标签分组折叠为一条或少数几条序列。PromQL 支持的聚合运算符包括 `sum`、`min`、`max`、`avg`、`group`、`stddev`、`stdvar`、`count`、`count_values`、`bottomk`、`topk`、`quantile`。聚合语法为 `聚合运算符(表达式) by (标签列表)` 或 `聚合运算符(表达式) without (标签列表)`，其中 `by` 保留指定标签进行分组，`without` 删除指定标签后对其余标签分组。聚合会丢弃未保留的标签，这意味着聚合结果不能再直接与需要这些标签的序列做精确匹配，需要在设计查询时考虑标签保留策略。

`topk` 与 `bottomk` 用于返回分组内最大或最小的若干条序列，常用于“找出 CPU 使用率最高的三个项目”“找出实例数最多的五个租户”等场景。例如 `topk(3, sum by (tenant) (openstack_nova_limits_vcpus_used))` 先按租户汇总已用 vCPU，再取前三名。`quantile` 聚合用于计算分位数，例如 `quantile(0.95, rate(http_request_duration_seconds_sum[5m]))` 是对多条序列的值取分位数，而不是对单条序列的时间分布取分位数；后者应使用 `quantile_over_time(0.95, metric[1h])`。两者语义不同，混用会得到错误结果。

二元运算的向量匹配是 PromQL 的难点。默认情况下，PromQL 要求两侧序列的标签集合完全一致（忽略指标名），否则不匹配。为了表达“按某一个或几个标签匹配”，可以使用 `on(labels)` 或 `ignoring(labels)`；当左侧一条序列需要匹配右侧多条序列时，使用 `group_left`；右侧一条匹配左侧多条时使用 `group_right`。例如把实例数量按项目与配额关联时，如果一侧带 `tenant` 与 `instance`，另一侧只带 `tenant`，可以通过 `on(tenant) group_left(...)` 把右侧信息附加到左侧，并在 `group_left` 中声明要复制的标签（更高版本支持直接列出标签，旧写法在标签冲突时只写 `group_left`）。比较运算符默认用于过滤，只返回满足条件的左侧序列及其值；加上 `bool` 修饰符后，比较结果以 0/1 返回，便于做计数或后续运算。集合运算符 `and`、`or`、`unless` 用于按标签集合做交集、并集与差集，例如 `up{job="node"} == 0 or up{job="node-exporter"} == 0` 只要任一条件成立就返回对应序列。

```promql
# 按租户汇总已用 vCPU，并取前 3 名
topk(3, sum by (tenant) (openstack_nova_limits_vcpus_used))

# 按实例统计 ACTIVE 状态的数量
count(openstack_nova_server_status{status="ACTIVE"})

# 计算每个实例 CPU 使用率（排除 idle 之外的模式聚合）
100 - (avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)

# 统计各 job 的抓取目标总数与健康数
count by (job) (up)
sum by (job) (up)

# 向量匹配：将 up 与自定义标签按 instance/job 关联
up{job="node"} * on(instance, job) group_left group(node_load1)

# 比较运算返回 0/1，再按 job 计数
count by (job) (up == 0)

# 空结果兜底，避免面板显示 No data
count(probe_success == 0) or vector(0)
```

在实际查询中，聚合与匹配经常组合出现。本项目的仪表盘“实例状态分布”使用 `count(openstack_nova_server_status) by (status)`，先筛选全部实例状态序列，再按状态计数，得到 ACTIVE、SHUTOFF、ERROR 等分布；“当前告警数”使用 `count(ALERTS{alertstate="firing"}) or vector(0)`，当没有 firing 告警时 `count` 返回空向量，`or vector(0)` 将其补为 0，避免面板显示“无数据”。CloudOps 后端的 `verify_monitoring.py` 与默认趋势指标也大量使用聚合表达式，例如 `100 * (1 - avg(node_filesystem_avail_bytes{mountpoint="/"}) / avg(node_filesystem_size_bytes{mountpoint="/"}))` 先对可用空间与总空间分别取平均再相除，适用于单机场景；在多机场景中，更严谨的写法是先按实例计算比例再聚合，避免不同容量实例的加权偏差。这个例子说明，同一个指标在不同规模下需要选择不同的聚合方式，不能机械照搬单机表达式。

## 28.5 常用查询模式与本项目实例

在实际运维中，大部分 PromQL 查询可以归入几类固定模式：存活判断、资源利用率、容量余量、速率与吞吐、数量统计、分位数与预测。掌握这些模式后，再根据指标名与标签调整即可快速写出可用查询。存活判断通常使用 `up{job="..."} == 0` 或 `probe_success == 0`；资源利用率使用“总量减空闲再除以总量”的 Gauge 比例或对 Counter 求 `rate()` 后取反；容量余量直接比较 `avail / size`；速率与吞吐使用 `rate(counter[window])`，必要时乘以 8 换算为比特；数量统计使用 `count()` 或 `sum()` 并配合 `by` 分组；分位数使用 `histogram_quantile` 或 `quantile_over_time`；预测使用 `predict_linear` 或 `deriv`。

| 目标 | PromQL 模式 | 本项目示例 |
|---|---|---|
| 服务存活 | `up{job="..."} == 0` | `up{job="openstack-exporter"} == 0`、`up{job="node"} == 0` |
| 服务 API 存活 | `openstack_<svc>_up == 0` | `openstack_nova_up == 0 or openstack_neutron_up == 0 ...` |
| CPU 使用率 | `100 - avg(rate(idle[5m])) * 100` | `100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)` |
| 内存余量 | `MemAvailable / MemTotal` | `(node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) < 0.10` |
| 磁盘余量 | `avail / size` 并过滤文件系统 | 过滤 `mountpoint="/"` 与 `fstype!~"tmpfs|overlay"` 后判断 `< 0.15` |
| 文件系统只读 | Gauge 状态判断 | `node_filesystem_readonly == 1` |
| 网络吞吐 | `rate(bytes_total[window])` | 仪表盘使用 `rate(node_network_receive_bytes_total{device="ens33"}[5m])` |
| 数量统计 | `count()` / `sum()` | `count(openstack_nova_server_status{status="ACTIVE"})`、`sum(openstack_glance_image_bytes)` |
| 端点可用性 | `probe_success == 0` | `EndpointProbeFailed` 告警 |
| 空结果兜底 | `or vector(0)` | `count(ALERTS{alertstate="firing"}) or vector(0)` |
| 线性预测 | `predict_linear(gauge[window], seconds)` | 预测根分区在若干小时后是否写满（扩展查询） |
| 分位数 | `histogram_quantile(φ, sum by (le)(rate(bucket[5m])))` | 当前项目未使用 Histogram 指标，属于扩展模式 |

表 28-1 常用 PromQL 模式与本项目实例

这些模式中有几个细节值得展开。第一，内存与磁盘告警都使用“比例”而非“绝对值”，因为比例与机器规格无关，更易于跨环境复用；但比例阈值也要结合业务：根分区只剩 15% 时，对 20 GB 的实验机意味着约 3 GB 空间，而镜像、实例磁盘与 Prometheus 数据都在根分区，因此该阈值并非过于保守。第二，`openstack_nova_up` 等指标是 Gauge，`== 0` 判断成立的前提是序列存在；当 openstack-exporter 整体不可达时序列会消失，所以必须同时配置 `OpenStackExporterDown` 规则。第三，`probe_success` 的 `== 0` 判断同样依赖序列存在，若某个探测任务被误删，告警不会触发，因此规则测试与目标数量核对是必要的补充。第四，`count(ALERTS{...})` 在没有匹配序列时返回空向量，必须用 `or vector(0)` 才能在面板上显示 0，这是“无数据”与“零”之间差异的典型处理。

### 28.5.1 CloudOps 默认趋势指标与 PromQL 复用

CloudOps 平台在 `platform/backend/settings.py` 中定义了 7 条默认监控趋势指标，分别对应 CPU 使用率、内存使用率、根分区使用率、系统负载 load1、网络接收吞吐、网络发送吞吐与 Swap 使用率；每条指标包含 `key`、`title`、`expr`、`unit`、`color`、`hint` 与 `pct` 字段，平台通过 `GET /api/monitor/metrics` 读取，并允许管理员在页面中自定义覆盖。这些默认指标是 PromQL 在应用侧复用的典型例子：CPU 使用率使用 `100 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100`，比告警规则中的 5 分钟窗口更短，目的是让趋势图对短时变化更敏感；网络吞吐使用 `sum(rate(node_network_receive_bytes_total{device!="lo"}[2m])) * 8 / 1e6`，把字节速率乘以 8 再除以一百万换算为 Mbps，并排除回环网卡；Swap 使用率使用 `(1 - SwapFree / SwapTotal) * 100`。对比告警规则可以发现，同一语义在不同场景下的窗口与聚合方式可以不同：告警追求稳定、避免误报，趋势图追求灵敏、便于观察；但两者的基本公式应保持一致，否则会出现“图表显示 80%、告警却按 90% 判断”的困惑。CloudOps 的趋势查询通过 `prom_client.query_range` 调用 `/api/v1/query_range`，按 `range` 参数选择步长（1h 对应 60s、6h 对应 300s、24h 对应 900s），并把返回的时间戳转换为毫秒、数值保留 4 位小数，过滤 `NaN` 与正负无穷，保证前端图表能够稳定渲染。自定义指标时，平台会校验 `key` 格式、名称非空、PromQL 单行且不超过 1000 字符，并限制颜色、单位、提示的长度；这种校验属于结构性校验，不保证表达式业务含义正确，管理员仍应在 Prometheus 查询页面先行验证。

## 28.6 Recording Rules 与记录规则

记录规则（Recording Rule）把经常使用的查询或计算代价较高的表达式预先计算并保存为新的时间序列。它的价值有三点：第一，降低查询开销，Grafana 面板与告警规则直接读取预计算结果，不必每次扫描大量原始序列；第二，统一指标口径，把“CPU 使用率”这类公式固化为一个指标名，避免各处重复实现导致不一致；第三，为聚合、联邦与长期趋势提供稳定的高层指标。记录规则由 `groups` 组织，每个组有名称、求值间隔与规则列表，规则字段为 `record` 与 `expr`；组内还可以设置 `limit` 限制输出序列数，防止异常表达式产生过多序列。

记录规则的命名通常遵循 `level:metric:operations` 约定，例如 `instance:node_cpu_utilization:ratio` 表示实例级的主机 CPU 利用率比例，`job:targets_up:ratio` 表示按 job 统计的抓取目标健康比例，`tenant:nova_vcpus_used:sum` 表示按租户汇总的 vCPU 使用量。前缀表示聚合层级，中间是指标名，后缀是运算类型（如 `sum`、`avg`、`ratio`、`rate_5m`）。良好的命名能让使用者一眼看出指标含义与聚合维度，也能避免与原始 Exporter 指标混淆。记录规则产生的指标同样会写入 TSDB，占用存储空间，因此不宜把大量明细维度原样记录；通常应聚合到适合查询与告警的层级，保留有限标签。

```yaml
groups:
  - name: host-recording
    interval: 30s
    rules:
      - record: instance:node_cpu_utilization:ratio
        expr: 1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m]))
      - record: instance:node_memory_utilization:ratio
        expr: 1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes
      - record: job:targets_up:ratio
        expr: avg by (job) (up)
```

需要注意，记录规则求值存在时间对齐问题。记录规则的输出时间戳是该组的求值时刻，而表达式内部 `rate(...[5m])` 使用的是求值时刻之前的 5 分钟窗口，因此记录指标本身会滞后于原始指标一个求值间隔。如果告警规则再基于记录规则设置 `for`，总的检测延迟是“记录规则求值延迟 + 记录指标滞后 + 告警 for”，设计阈值与持续时间时应把这部分延迟计算在内。对于强实时性要求高的告警，可以直接基于原始指标编写规则，或者把记录规则间隔设置得更短；对于仪表盘与趋势分析，记录规则带来的少量延迟通常可以接受。当前本项目尚未配置记录规则，所有仪表盘与告警直接查询原始指标；在三组规则覆盖 14 个目标的规模下，这种直接查询足够高效，随着指标规模扩大再引入记录规则是合理的演进路径。若引入记录规则，还应把记录规则文件与告警规则文件放在同一 `rule_files` 匹配范围内，确保加载顺序与求值间隔符合预期，并通过 `/api/v1/rules` 的 `type: recording` 条目检查记录规则的 `health` 与最近求值时间；记录规则产生的指标名也应避免与 Exporter 原始指标重名，否则会在查询时造成序列混叠。

## 28.7 Alerting Rules 结构与模板

告警规则（Alerting Rule）在结构上与记录规则类似，同样归属于规则组，字段包括 `alert`、`expr`、`for`、`labels` 与 `annotations`。`expr` 的求值结果是一个瞬时向量，向量中的每一条序列都会独立形成一条告警实例；`for` 表示从表达式第一次返回该序列起，需要持续满足多长时间才从 pending 转为 firing；`labels` 用于附加或覆盖告警标签，最常用的是 `severity`，它决定 Alertmanager 的路由与通知级别；`annotations` 用于提供人类可读的摘要与描述，不会作为告警身份标签，支持 Go 模板变量，如 `{{ $labels.instance }}`、`{{ $labels.job }}`、`{{ $value }}` 以及 `{{ $value | humanizePercentage }}` 等。告警的身份由告警名称与标签集合共同决定，因此同一个表达式返回多条序列时会生成多条独立告警，这就是为什么给告警附加 `instance`、`service` 等标签很重要：它既能让通知带上具体对象，也会影响 Alertmanager 的分组与去重粒度。

```yaml
groups:
  - name: host
    interval: 30s
    rules:
      - alert: HostMemoryLow
        expr: (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) < 0.10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "主机可用内存不足 10%"
          description: "可用内存比例 {{ $value | humanizePercentage }}，OpenStack 服务存在被 OOM kill 的风险。"

      - alert: HostDiskSpaceLow
        expr: >-
          (node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}
          / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}) < 0.15
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "根分区可用空间低于 15%"
          description: "根分区剩余 {{ $value | humanizePercentage }}。镜像、实例磁盘和 Prometheus TSDB 都在根分区，空间不足会导致创建实例失败。"
```

告警状态机包含 inactive、pending、firing 与恢复过程。表达式首次返回某条序列时，告警进入 pending；在 `for` 时间内如果表达式持续返回该序列，则转为 firing 并推送给 Alertmanager；如果中途表达式不再返回该序列，pending 状态被清除，不会触发通知；对于已 firing 的告警，如果表达式不再返回该序列，Prometheus 会将其标记为 resolved 并通知 Alertmanager，Alertmanager 根据 `resolve_timeout` 发送恢复通知。自 Prometheus 2.42 起还支持 `keep_firing_for` 字段，用于在条件消失后继续维持 firing 一小段时间，避免指标短暂抖动导致告警频繁恢复又触发；使用时应根据业务容忍度设置，不要用过长的时间掩盖真实恢复。告警规则还可以使用模板函数对 `$value` 做格式化，例如百分比、字节、时间长度等，使通知内容更易读；但模板渲染失败会导致告警通知内容缺失，编写后应通过规则测试验证。

```text
            表达式首次命中                  持续满足 for                  条件消失
  inactive ──────────────▶ pending ───────────────────▶ firing ──────────────▶ resolved
     ▲                        │                            │                      │
     │  条件未满足或序列消失    │                            │ 条件消失但保留通知窗口   │
     └────────────────────────┘                            └──────────────────────┘
                     Prometheus 规则评估            推送 Alertmanager 分组/路由/通知
```

*图 28-1 告警规则状态迁移与 Alertmanager 协作关系*

本项目的告警规则分布在 `/etc/prometheus/rules/` 下的三个文件，共 10 条：`openstack.yml` 4 条，`host.yml` 5 条，`blackbox.yml` 1 条，规则组求值间隔均为 30 秒，与全局 `evaluation_interval` 一致。全部规则在部署后 `health=ok`，当前告警规则清单如下表所示。表中 `for` 与级别体现了不同故障的紧急程度：Exporter 失联、服务 API 不可用、文件系统只读、端点探测失败为 critical；agent 异常、CPU/内存/磁盘压力为 warning。注解中给出的排查建议（例如 `systemctl status openstack-exporter`、`dmesg`、`openstack network agent list`）把告警与具体操作连接起来，是告警可运维性的重要组成部分。

| 规则文件 | 告警名称 | 表达式要点 | for | 级别 |
|---|---|---|---|---|
| openstack.yml | `OpenStackExporterDown` | `up{job="openstack-exporter"} == 0` | 3m | critical |
| openstack.yml | `OpenStackServiceDown` | 五个 `openstack_*_up == 0` 的 `or` 组合 | 3m | critical |
| openstack.yml | `OpenStackNovaAgentDown` | `openstack_nova_agent_state == 0` | 2m | warning |
| openstack.yml | `OpenStackNeutronAgentDown` | `openstack_neutron_agent_state == 0` | 2m | warning |
| host.yml | `NodeExporterDown` | `up{job="node"} == 0` | 2m | critical |
| host.yml | `HostHighCpuLoad` | 5 分钟平均 CPU 使用率 > 90 | 10m | warning |
| host.yml | `HostMemoryLow` | 可用内存比例 < 10% | 5m | warning |
| host.yml | `HostDiskSpaceLow` | 根分区可用比例 < 15%（过滤 tmpfs/overlay） | 5m | warning |
| host.yml | `HostFilesystemReadOnly` | `node_filesystem_readonly == 1` | 1m | critical |
| blackbox.yml | `EndpointProbeFailed` | `probe_success == 0` | 2m | critical |

表 28-2 本项目内置 10 条告警规则

除内置规则外，CloudOps 平台提供了自定义告警规则管理能力。后端接口 `GET /api/monitor/alert-rules` 读取当前自定义规则、是否已自定义以及规则文件路径；`PUT /api/monitor/alert-rules` 接收规则数组或重置标志，经 `settings.set_alert_rules` 校验后，由主机 Agent 写入 `/etc/prometheus/rules/cloudops-rules.yml` 并热加载。校验规则包括：告警名称需匹配字母数字下划线且长度 2 到 63；名称不能重复；表达式不能为空、不能多行且不超过 1000 字符；`duration` 需形如 `30s`/`5m`/`1h`；`severity` 只能是 `critical`、`warning`、`info`；最多 60 条。生成的规则组名为 `cloudops-custom`，每条规则附加 `cloudops_custom: "true"` 标签，便于在 Prometheus 与 Alertmanager 中识别来源；当规则列表为空时，平台会写入一条永不触发的占位规则 `CloudOpsCustomRulePlaceholder`（表达式 `vector(0) > 1`），确保规则文件语法有效。同步阶段 Agent 先用 `promtool` 校验临时文件，再覆盖目标文件并尝试 `POST http://127.0.0.1:9090/-/reload`，失败时依次回退到 `systemctl reload prometheus` 与向 prometheus 进程发送 SIGHUP；保存动作会写入审计日志。这一设计让运维人员可以在云管平台页面维护规则而无需登录主机，但自定义规则仍应遵循本章后文的阈值设计与测试方法，平台只保证语法与热加载，不替代规则质量评审。

## 28.8 阈值设计方法论

阈值设计的目标不是“找一个看起来合理的数字”，而是让告警在“真正影响业务或即将耗尽余量”时触发，并且不因正常波动频繁误报。一个可操作的方法包含六个步骤。第一步，明确告警要保护的业务目标或资源约束，例如“避免 OpenStack 控制面服务不可用”“避免内存耗尽导致 OOM”“避免根分区写满导致实例创建失败”。第二步，观察历史基线，查看指标在正常业务周期内的分布，包括典型值、峰值、峰谷持续时间；在没有历史数据的新环境中，可以先只配置“失联类”告警，待积累至少一个业务周期的数据后再设置资源类阈值。第三步，区分症状与原因：服务不可用、端点探测失败、文件系统只读是直接影响业务的症状，应优先配置高优先级告警；CPU 高、内存低、磁盘余量低是容量与压力信号，应作为预警，阈值可以相对宽松并配合较长的 `for`。第四步，确定阈值与持续时间的组合，高阈值短时间适合突发故障，低阈值长时间适合趋势预警；`for` 的作用是过滤瞬时抖动，一般应明显大于抓取间隔与规则求值间隔。第五步，设置分级与抑制关系，critical 用于需要立即处理的故障，warning 用于需要关注的退化，info 用于提示；同一故障的多个相关告警应通过 Alertmanager 抑制规则或标签设计减少重复通知。第六步，持续复盘与调优，记录每次误报与漏报的原因，调整阈值、窗口或 `for`，并在变更前用规则测试或回放数据验证。

阈值设计还应遵循“可解释”原则：每条规则的表达式、阈值、持续时间与级别都应能对应到一段清晰的业务理由，并写入注解或运维文档。以本项目为例，`HostHighCpuLoad` 设置为 90% 持续 10 分钟，注解中说明“4 核主机上虚机为纯软件模拟（qemu），CPU 容易打满”；`HostMemoryLow` 使用可用内存低于 10% 持续 5 分钟，注解指出 OOM kill 风险；`HostDiskSpaceLow` 使用根分区可用低于 15% 持续 5 分钟，注解说明镜像、实例磁盘与 TSDB 都位于根分区；`HostFilesystemReadOnly` 不设长时间延迟，仅 1 分钟即触发 critical，因为只读挂载会立即导致写入失败；`EndpointProbeFailed` 持续 2 分钟，用于过滤服务重启瞬间的连接拒绝；`NodeExporterDown` 与 `OpenStackExporterDown` 分别持续 2 分钟和 3 分钟，既避免抓取偶发超时误报，又能在采集链路中断时及时通知。这些取值不是绝对的行业标准，而是结合本实验环境的资源规格、负载特征与故障影响做出的工程折中。

| 场景 | 推荐信号类型 | 阈值/持续时间设计要点 | 常见反例 |
|---|---|---|---|
| 服务或 Exporter 失联 | `up`、`probe_success` | 短 `for`（1–3 分钟），critical；同时覆盖 Exporter 与服务 API | 只监控业务指标 `== 0`，忽略序列消失 |
| CPU 饱和 | `rate` 后计算使用率 | 高阈值（如 85%–90%）+ 长 `for`（10 分钟以上）作为 warning | 5 秒窗口 + 1 分钟 `for`，毛刺触发风暴 |
| 内存不足 | `MemAvailable / MemTotal` | 低余量阈值（如 10%）+ 5 分钟；critical 可更低 | 用 `MemFree` 计算，缓存导致长期误报 |
| 磁盘空间 | `avail / size` | 结合磁盘用途设置余量（15%），过滤虚拟文件系统 | 不按挂载点过滤，tmpfs 波动触发告警 |
| 磁盘只读 | `readonly == 1` | 立即或 1 分钟 critical | 归入 warning 导致响应迟缓 |
| 写入耗尽预测 | `predict_linear` | 预测窗口覆盖业务周期，提前量按处理时长设置 | 对波动大的指标用短窗口预测，误报频繁 |

表 28-3 典型场景的阈值设计要点

## 28.9 常见误判与规则测试

即使表达式语法正确，告警规则仍可能因为语义误判而产生错误结论。第一类误判来自“缺失被当作零”。Prometheus 中不存在的序列不会参与比较，`metric == 0` 在序列消失时返回空而不是 true，因此“服务挂了但指标消失”的场景不会触发 `openstack_nova_up == 0`，必须配合 `up` 指标或 `absent()`。第二类误判来自 Counter 与 Gauge 混用，例如对 Gauge 使用 `rate()` 得到无意义的二阶变化，或对 Counter 直接比较绝对值。第三类误判来自窗口与抓取间隔不匹配，例如抓取间隔 30 秒却使用 `rate(...[30s])`，可能因窗口内样本不足而返回空；或者使用过短窗口导致速率抖动。第四类误判来自聚合维度的丢失，例如把带 `instance` 标签的指标与不带该标签的指标直接运算，结果为空；或者在多机环境中对比例先取平均再相除，导致加权偏差。第五类误判来自 `for` 与陈旧数据的交互：目标停止被抓取后序列会残留约 5 分钟，告警可能在这段时间仍显示 firing，恢复并非立即发生；反过来，短暂的重启抖动可能导致 pending 反复清除，需要合理设置 `for` 与 `keep_firing_for`。第六类误判来自正则未锚定或过于宽泛，`service=~"nova"` 不会匹配 `nova-api`，而 `service=~".*"` 会匹配一切，务必用 `/api/v1/series` 核对实际序列。第七类误判来自标注模板与值格式，例如把比例值直接展示为百分数却忘记乘以 100，或模板中引用不存在的标签导致通知为空。

规则测试是发现上述问题的最有效手段。Prometheus 提供 `promtool test rules <test.yml>`，通过人造的时间序列输入，在虚拟时间轴上按指定间隔求值，断言记录规则的输出样本或告警规则的触发结果。测试文件包含 `rule_files`、`evaluation_interval` 与若干 `tests`；每个测试定义 `interval` 表示输入序列的采样间隔，`input_series` 用紧凑表示法描述序列值（如 `0+60x15` 表示初值 0、每次增加 60、共 15 个步长），`promql_expr_test` 断言某个表达式的期望样本，`alert_rule_test` 断言某条告警在某个求值时刻的标签与注解。测试不仅能验证表达式是否按预期计算，还能验证 `for` 的时序、聚合标签与注解模板渲染是否正确；把测试文件与规则文件一起纳入版本管理，可以在变更规则前先跑测试，避免把错误规则热加载到生产环境。

```yaml
# host_rules_test.yml：验证 HostMemoryLow 在持续低内存时按预期触发
rule_files:
  - /etc/prometheus/rules/host.yml
evaluation_interval: 1m
tests:
  - interval: 1m
    input_series:
      - series: 'node_memory_MemTotal_bytes{instance="192.168.43.5",job="node"}'
        values: '1000+0x20'
      - series: 'node_memory_MemAvailable_bytes{instance="192.168.43.5",job="node"}'
        values: '50+0x20'
    alert_rule_test:
      - eval_time: 10m
        alertname: HostMemoryLow
        exp_alerts:
          - exp_labels:
              instance: 192.168.43.5
              job: node
              severity: warning
            exp_annotations:
              summary: "主机可用内存不足 10%"
              description: "可用内存比例 5%，OpenStack 服务存在被 OOM kill 的风险。"
```

在实际执行时，先使用 `promtool check rules /etc/prometheus/rules/*.yml` 做语法与表达式检查，再用 `promtool test rules host_rules_test.yml` 执行单元测试；测试失败会打印期望值与实际值的差异，便于定位是表达式、标签还是注解模板的问题。部署后还可以通过 `curl -s http://127.0.0.1:9090/api/v1/rules` 查看每条规则的 `health`、`state`、`alerts` 数量，通过 `/api/v1/alerts` 查看当前活跃告警，通过 `verify_monitoring.py` 一次性核对规则健康与关键指标。对于自定义规则，CloudOps 在保存时会调用 `promtool check rules` 校验临时文件，但该步骤只检查语法，不会验证阈值合理性与业务语义；建议把重要自定义规则纳入测试文件，并与内置规则一起评审。规则治理的最终目标，是让每一条告警都“有明确含义、有可执行动作、无明显噪声、能正确恢复”，这需要表达式编写、阈值设计、测试验证与 Alertmanager 降噪协同完成，下一章将继续讨论告警的后续治理。在实际落地中，还应把规则变更纳入版本管理与变更评审，保留变更前后的查询结果与测试记录，避免规则被无意修改后难以追溯。

### 28.9.1 规则评审与发布流程

规则变更属于监控系统自身的高风险变更，应建立轻量但完整的评审流程。第一步是需求与口径确认：明确告警要覆盖的故障场景、数据来源指标、聚合维度与级别，避免出现两条规则描述同一故障却给出不同阈值。第二步是查询验证：在 Prometheus 查询页面使用真实时间范围运行表达式，确认结果非空、标签符合预期、数值量纲正确，并观察最近 24 小时或 7 天的曲线，评估正常波动范围。第三步是规则编写与静态检查：按组写入规则文件，使用 `promtool check rules` 检查语法与表达式，必要时补充 `promtool test rules` 用例覆盖触发与不触发场景。第四步是发布与观察：将规则文件放入 `/etc/prometheus/rules/`，通过热加载生效，随后观察 `/api/v1/rules` 的 `health` 与 `state`、`/api/v1/alerts` 的活跃告警数量，确认没有产生大量 pending 或异常 firing。第五步是复盘与文档更新：记录本次变更的阈值依据、影响范围与回滚方式，若使用了 CloudOps 自定义规则，还应保存规则文本与审计记录，便于后续审计与迁移。

对于通过 CloudOps 平台维护的自定义规则，还需要注意平台规则与内置规则的关系。内置规则位于 `openstack.yml`、`host.yml`、`blackbox.yml`，由部署脚本生成；自定义规则写入独立的 `cloudops-rules.yml`，两者都被 `/etc/prometheus/prometheus.yml` 中的 `rule_files: /etc/prometheus/rules/*.yml` 加载。自定义规则不能与内置规则重名，否则 Prometheus 在加载阶段会因告警名称与标签冲突或规则重复而报错，`promtool` 校验与热加载日志是发现问题的关键。平台在保存规则时会写入审计日志，但不会自动覆盖内置规则文件；若需要修改内置阈值，应修改部署脚本并重新部署，而不是直接编辑主机上的文件，否则下一次部署会覆盖手工修改，造成配置漂移。理解“脚本生成内置规则、平台管理自定义规则”的边界，有助于保持规则来源清晰、可追溯、可重建。

规则发布后仍需持续治理。可以定期统计每条规则在过去一周的 pending 与 firing 次数、持续时长以及对应的处理结果，识别“从未触发且阈值明显偏离”的规则与“频繁触发但无人处理”的噪声规则；前者可能是阈值过于宽松或指标已失效，后者则需要重新审视窗口、`for`、标签维度与业务影响。对于已确认无效的规则，应及时删除或注释说明，避免规则组膨胀拖慢评估；对于依赖较多、查询复杂的规则，可先抽出记录规则再复用，并保持命名、标签与注释风格一致。规则评审记录、测试用例与部署脚本应一同纳入版本管理，使每次阈值调整都有据可查、可回滚。

## 本章小结

本章系统讲解了 PromQL 与告警规则。PromQL 的四种表达式类型决定了可用运算与函数：瞬时向量用于当前值查询，区间向量配合 `rate`、`increase`、`avg_over_time` 等函数计算区间统计，标量与字符串用于参数与模板。选择器通过标签精确或正则匹配定位序列，`offset`、`@` 与子查询提供时间维度上的灵活性。`rate` 计算 Counter 的平均速率并处理重置，`irate` 反映瞬时变化，`increase` 计算增量，Gauge 应使用 `delta`、`deriv` 或比例运算；聚合运算通过 `by`/`without` 折叠标签，向量匹配通过 `on`/`ignoring`/`group_left` 对齐标签，`topk`、分位数与预测函数满足排名与容量规划需求。

告警规则由 `alert`、`expr`、`for`、`labels` 与 `annotations` 组成，状态从 inactive 经 pending 到 firing 再到 resolved，`for` 过滤瞬时抖动，标签决定告警身份与路由，注解模板向通知注入上下文。记录规则把高频或复杂查询固化为新指标，命名遵循 `level:metric:operations`，但会引入求值延迟并占用存储。阈值设计应从业务目标出发，结合基线、症状与原因、持续时间、分级与复盘，避免把缺失当零、混用 Counter/Gauge、窗口不匹配、聚合丢标签、忽略陈旧数据等常见误判；`promtool check rules` 与 `promtool test rules` 构成了规则质量的第一道防线。本项目的 10 条内置规则与 CloudOps 的自定义规则同步机制，展示了从表达式到可运营告警的完整路径。

## 思考与实践

1. 请分别写出一个使用 `rate()`、一个使用 `deriv()`、一个使用 `histogram_quantile()` 的查询，并说明三者适用的指标类型与前提条件。
2. 为什么 `OpenStackServiceDown` 规则不能只写 `openstack_nova_up == 0`，而必须同时配置 `OpenStackExporterDown`？请从序列缺失与 lookback 机制的角度解释。
3. 分析表达式 `100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)` 的计算过程；如果主机有 4 个逻辑核，抓取间隔为 30 秒，这个查询在 5 分钟窗口内大约使用多少个样本？如果把窗口改为 `[30s]` 会发生什么？
4. 为 `HostDiskSpaceLow` 编写一条改进规则：在多台主机场景下按实例分别计算根分区可用比例，并过滤 `tmpfs` 与 `overlay`；说明为什么不能简单沿用 `avg` 后再相除的写法。
5. 某条告警在服务恢复后仍持续 firing 了几分钟才恢复，请结合抓取间隔、lookback、`for` 与 Alertmanager 的 `resolve_timeout` 分析可能原因，并提出缩短恢复延迟的方案。
6. 为“根分区将在 4 小时内写满”设计一条告警规则，要求使用 `predict_linear`，并编写对应的 `promtool test rules` 测试用例，至少覆盖“会写满”和“不会写满”两种情况。
