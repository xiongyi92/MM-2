# 第 22 章 Kubernetes Event 机制与持久化历史

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

Event（事件）是 Kubernetes 中最贴近"运行现场"的一类资源，它以时间序列的方式记录调度、拉取镜像、挂载存储、探针失败、扩缩容、节点状态变化等关键动作。与指标（Metrics）刻画数值趋势、日志（Logs）记录进程输出不同，事件回答的是"集群刚刚发生了什么以及为什么"。然而，Kubernetes 默认只为事件提供很短的保留窗口，kube-apiserver 借助 TTL 机制自动清理过期事件，导致发布失败、Pod 反复重启等异常在事后排查时往往已经无从查证。本章先剖析 Event 的资源模型、事件生成与聚合路径以及 TTL 限制的由来，再完整讲解 CloudOps 平台如何通过 `k8s_event_history` 表、MD5 事件键、UPSERT 聚合、后台采样归档与合并查询接口构建事件持久化能力，最后分析事件页与监控预警卡片的消费方式及运维验证方法。

学习目标：

- 理解 Kubernetes Event 的核心字段、事件类型、计数语义与生命周期；
- 说明各类控制面组件与 kubelet 如何生成事件，以及事件聚合与 TTL 清理机制；
- 掌握 CloudOps 事件持久化的双通道归档模型与整体数据流；
- 掌握 `k8s_event_history` 表结构、MD5 事件键的构造方式与 UPSERT 聚合规则；
- 理解采样线程的归档周期、清理策略与保留期配置；
- 掌握 `/api/k8s/events` 的参数、合并查询逻辑与降级行为；
- 能够解释前端事件页的筛选、搜索、空态提示及监控预警卡片的取数链路。

关键词：Event；事件聚合；TTL；k8s_event_history；事件键；UPSERT；采样归档；合并查询

## 22.1 Event 资源模型与生命周期

Kubernetes 的 Event 是 `core/v1` 中的命名空间级资源，同时在 `events.k8s.io/v1` 组中提供了结构更现代的同名资源。它描述的是某个对象在某个时刻发生的一次状态变化或一次动作结果，核心字段围绕"谁、对谁、做了什么、结果如何、发生了几次"组织。表 22-1 列出了主要字段及其含义。

表 22-1 Kubernetes Event 核心字段

| 字段 | 所属结构 | 含义 |
|---|---|---|
| metadata.name | 对象元数据 | 事件名称，通常为 `<对象名>.<十六进制后缀>` |
| metadata.namespace | 对象元数据 | 事件所属命名空间，与关联对象一致 |
| involvedObject | core/v1 | 事件关联的对象，含 kind、name、namespace、uid、apiVersion 等 |
| regarding | events.k8s.io/v1 | 新版 API 中对应 involvedObject 的字段 |
| reason | 事件主体 | 简短的原因标识，如 Scheduled、FailedScheduling、BackOff |
| message | 事件主体 | 面向人的详细描述，通常包含镜像名、节点名、错误信息 |
| type | 事件主体 | 事件类型，取值 Normal 或 Warning |
| source / reportingComponent | 事件主体 | 事件上报组件，如 kubelet、default-scheduler、kube-controller-manager |
| firstTimestamp | core/v1 | 该聚合事件首次发生的时间 |
| lastTimestamp | core/v1 | 该聚合事件最近一次发生的时间 |
| count | core/v1 | 相同事件被聚合的次数 |
| eventTime / series | 新版 API | 微秒级事件时间与序列信息，series 内含 count 与 lastObservedTime |

在 core/v1 模型中，同一事件源对同一对象的相同原因与消息会被合并为一条 Event 记录，每发生一次就递增 `count` 并更新 `lastTimestamp`。这就是为什么 `kubectl get events` 看到的一行"BackOff"事件可能对应容器几十次重启，而 `FIRST SEEN` 与 `LAST SEEN` 列之间可能相隔数分钟。`events.k8s.io/v1` 引入了 `eventTime` 与 `series` 字段，把时间精度提升到微秒，并把重复事件的序列信息显式放进 `series`，以缓解高频事件对 etcd 的写入压力；不过许多组件与客户端仍同时在 core/v1 与 events.k8s.io/v1 上写入或读取，二者通过 apiserver 的兼容转换保持语义一致。

事件的生命周期与普通对象不同：它由写入方创建，由 apiserver 的过期清理机制按时间删除，一般不会被用户主动更新或删除。事件没有 OwnerReference 链式回收，也不会因为关联 Pod 被删除而立即消失，而是在保留窗口内继续存在直至过期。事件与对象状态之间也没有强一致保证：事件可能因为写入失败、限流或聚合窗口而丢失个别条目，因此事件适合用于解释现象与辅助排障，不应被当作审计账本或精确的计费依据；需要可靠审计时，应使用 Kubernetes Audit Log 或平台自身的审计表。

在 API 演进方面，`events.k8s.io/v1` 自 Kubernetes 1.19 起提供稳定版本，`core/v1` 事件仍然保留以兼容既有客户端；两个组的事件对象共享同一份底层存储，通过 apiserver 的转换逻辑保持字段对应关系。运维排查时如果使用较新的 `kubectl events` 命令，看到的是 `events.k8s.io/v1` 语义下的输出；而 CloudOps 通过 REST 读取的是 `/api/v1/events`，字段命名采用 core/v1 风格（`involvedObject`、`lastTimestamp`、`count`），因此平台侧的字段裁剪逻辑需要与所选 API 组保持一致。当前实现选择 core/v1，是因为其字段稳定且所有受支持版本的 kube-apiserver 均提供该端点；若未来需要读取 `series` 或微秒级 `eventTime`，可以在 `k8s_client.events()` 中扩展抓取路径与时间提取优先级，而持久化层与接口层的数据结构无需大改。

从使用角度看，事件最常见的消费路径是 `kubectl describe` 与 `kubectl get events`。`kubectl describe pod` 会列出与 Pod 直接相关的事件表，按时间从早到晚排列；`kubectl get events -A` 则列出集群范围内的事件，可通过 `--sort-by=.lastTimestamp` 按最近时间排序、通过 `--field-selector type=Warning` 过滤异常事件。CloudOps 平台通过 REST API 读取事件，不依赖 kubectl，但字段语义与 kubectl 所见基本一致，只是在服务端做了字段裁剪与时间格式统一。

## 22.2 事件生成、聚合与 kube-apiserver 的 TTL 限制

事件的生产者分布在 Kubernetes 的各个组件中。kube-scheduler 在成功为 Pod 选定节点后发出 `Scheduled` 事件，在没有节点满足条件时发出 `FailedScheduling` 事件；kubelet 在 Pod 生命周期中发出 `Pulled`、`Created`、`Started`、`BackOff`、`Unhealthy`、`ErrImagePull`、`ImagePullBackOff`、`FailedMount` 等事件；kube-controller-manager 中的 Deployment 控制器发出 `ScalingReplicaSet`，ReplicaSet 控制器发出 `SuccessfulCreate`、`SuccessfulDelete`，HorizontalPodAutoscaler 控制器发出 `SuccessfulRescale`，Node 控制器在节点失联时发出 `NodeNotReady` 等事件；此外，ServiceAccount 与 endpoint 相关控制器、GC 控制器、认证或准入插件也可能发出各自的事件。所有这些组件通常通过 client-go 的 EventRecorder 接口上报事件，由 `EventSink` 发送到 apiserver 的 `/api/v1/namespaces/{ns}/events` 或 events.k8s.io 端点。

客户端侧的 EventRecorder 并不是简单地把每次事件直接写入 apiserver。client-go 内置事件聚合器，会在内存中按时间窗口对"同源、同对象、同原因、同消息、同类型"的事件做合并，只有首次发生与达到若干次聚合上限时才真正提交或更新对象，从而把高频重复事件压缩为少量写入请求。事件聚合与 apiserver 侧的计数更新共同作用，使得事件对象天然具有"计数器 + 首末时间"的形态。对于运维而言，这意味着事件的 `count` 反映的是聚合后的次数，不同组件、不同版本或经过不同上报路径的事件，其 count 增长速度可能存在差异。

kube-apiserver 对事件设置 TTL 的直接原因是存储压力。Pod、Deployment、Service 等对象数量相对有限，而事件数量与集群活动量近似成正比：一次滚动发布、一台节点失联、一批 Pod 重启，都可能在短时间内产生数百上千条事件。etcd 作为强一致键值存储，对写入吞吐与数据量都很敏感，如果事件无限期保留，etcd 的数据目录会持续膨胀，watch 与 List 请求的负载也会显著增加。为此，kube-apiserver 提供了 `--event-ttl` 参数，默认值为 1 小时，并有一个后台控制器周期性地删除超过 TTL 的事件；同时 etcd 自身的压缩与碎片整理也会回收历史版本空间。TTL 的具体清理时刻并不是精确到秒的，还受清理周期影响，因此在事件刚过期或刚好接近过期时，不同时刻查询到的结果可能存在短暂差异。

在 apiserver 内部，事件清理并不是精确的定时任务。apiserver 启动时会初始化事件过期控制器，按照一定周期扫描并删除超过 TTL 的事件对象；不同版本中扫描间隔与批量处理策略有所差异，因此事件从最后一次写入到真正不可见之间可能略长于 TTL 配置值。此外，事件写入会经过 apiserver 的优先级与限流机制（APF），在集群繁忙时可能被延迟；`kubectl describe` 展示的事件来自实时 API 查询，并非缓存，所以任何限流或清理都会立即反映在查询结果中。对于排障者而言，最稳妥的做法是不要依赖事件"应该还在"，而是在问题发生后尽快采集，或依靠平台的持久化历史。

一小时左右的默认窗口对于实时观察足够，却难以支撑事后复盘。设想排障场景：某天凌晨平台发布失败并自动回滚，运维人员上午上班后登录集群，使用 `kubectl get events -A` 已经看不到发布期间的事件，因为全部被 apiserver 清理；`kubectl describe pod` 中只剩当前事件。再如节点磁盘压力导致 Pod 被驱逐，等到运维介入时 Pod 可能已经重建并稳定运行，只有平台提前归档的事件还能还原"何时、哪个对象、为何被驱逐"。正因如此，CloudOps 在平台侧引入事件历史表，把事件保留周期从"小时级"提升到"天级可配置"，并将查询入口放到事件页面与监控总览中。

## 22.3 持久化需求与双通道归档设计

CloudOps 事件持久化需求可以归纳为四点：第一，归档必须自动进行，不依赖人工触发；第二，归档必须持续覆盖实时事件，避免在两次查询之间发生的短命事件被 TTL 清理；第三，存储应跟随平台的数据后端，支持 SQLite 与 MariaDB 双后端；第四，查询时应优先返回历史数据，同时兼容实时读取失败或历史为空的情况。围绕这些需求，平台采用了"实时查询时顺带归档 + 后台采样线程定时归档"的双通道设计，其总体流程如图 22-1 所示。

![图 22-1 Kubernetes Event 持久化与合并查询流程](../figures/fig-09-01-event-persistence-flow.svg)

图 22-1 Kubernetes Event 持久化与合并查询流程

双通道设计的分工可以概括为：后台通道由 `platform/backend/sampler.py` 中的采样循环承担，无论前端是否有人访问，每 30 秒抓取一次集群事件并写入历史表，保证归档的连续性；查询通道由 `platform/backend/server.py` 中的 `_k8s_events_merged()` 承担，在每次调用事件接口或监控分层接口时先读取实时事件并尝试归档，再查询历史表，既增加了归档频次，又在历史表异常或为空时提供回退。两条通道最终都调用 `store.record_k8s_events()`，因此聚合与去重规则完全一致，不会产生双份记录。

归档写入采用 MD5 事件键作为主键，把"命名空间 + 对象 + 原因 + 消息"相同的事件始终映射到同一行，通过 UPSERT 语义更新计数与最近时间；清理则由采样循环每小时执行一次，删除超过保留期的行。保留期由环境变量 `K8S_EVENT_RETENTION_DAYS` 控制，`config.py` 中默认值为 7 天，设置时取 `int(_env("K8S_EVENT_RETENTION_DAYS", "7"))`，即通过环境变量注入即可调整，无须修改代码。与之配套的采样周期 `SAMPLE_INTERVAL` 默认 30 秒，指标采样保留 `SAMPLE_RETENTION_HOURS` 默认 48 小时，三者在同一轮采样循环中协同工作。

两条归档通道的触发时机、抓取规模与容错方式存在差异，对比如表 22-2 所示。

表 22-2 双通道归档对比

| 维度 | 后台采样通道 | 查询时归档通道 |
|---|---|---|
| 触发时机 | 采样循环每 30 秒执行一次 | 每次调用 `/api/k8s/events` 或 `/api/monitor/layers` |
| 抓取规模 | 固定最多 300 条集群事件 | `max(200, min(limit×2, 500))` 条，可按命名空间抓取 |
| 写入方式 | `store.record_k8s_events(evs)` | 查询前先调用同一写入函数 |
| 异常影响 | 记录到 `sample errors`，不中断其他采样 | 归档失败仅写日志，查询继续回退/读取历史 |
| 主要价值 | 无人访问时持续归档 | 提高归档频次，并在历史为空时保障可用 |

需要明确的是，这套机制属于"应用层补偿归档"，而不是修改 Kubernetes 本身的 TTL。它不改变 kube-apiserver 的事件清理行为，也不向 etcd 增加额外对象；归档数据存放在 CloudOps 自有数据库中，保留期由平台决定。它与直接调大 `--event-ttl` 相比更可控：调大 TTL 会同时增加 etcd 存储压力与 apiserver 清理成本，而应用层归档可以自定义聚合键、去重粒度、查询接口与保留策略，还可以把事件与监控、告警、审计关联起来。当然，应用层归档也存在自身边界：如果归档线程长时间停止、或事件在两次采样间隔内产生又被迅速清理、或历史表所在数据库不可用，仍可能出现事件缺口，这一点将在后文的故障排查中讨论。

## 22.4 k8s_event_history 表结构与双后端兼容

事件历史表定义在 `platform/backend/store.py` 中，SQLite 与 MariaDB 各自维护一份建表语句。SQLite 的 `SCHEMA` 中使用 TEXT、INTEGER 类型，MariaDB 的 `_MYSQL_TYPES` 中使用 VARCHAR 与 MEDIUMTEXT，并通过 `DATA_TABLES` 列表纳入跨后端迁移范围。SQLite 下的建表语句如下：

```sql
CREATE TABLE IF NOT EXISTS k8s_event_history(
  event_key TEXT PRIMARY KEY,
  type TEXT DEFAULT 'Normal', reason TEXT DEFAULT '', message TEXT DEFAULT '',
  namespace TEXT DEFAULT '', object TEXT DEFAULT '', event_count INTEGER DEFAULT 1,
  first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
```

MariaDB 对应定义为：`event_key VARCHAR(64) PRIMARY KEY`、`type VARCHAR(32)`、`reason VARCHAR(255)`、`message MEDIUMTEXT`、`namespace VARCHAR(128)`、`object VARCHAR(512)`、`event_count INT`、`first_seen`/`last_seen`/`updated_at` 均为 `VARCHAR(32)`，表引擎为 InnoDB、字符集 utf8mb4。字段含义与来源如表 22-3 所示。

表 22-3 k8s_event_history 字段说明

| 字段 | 类型（SQLite / MariaDB） | 来源与写入规则 |
|---|---|---|
| event_key | TEXT / VARCHAR(64) | MD5 十六进制摘要，作为主键唯一标识一类事件 |
| type | TEXT / VARCHAR(32) | 事件类型，截断至 32 字符，默认 Normal |
| reason | TEXT / VARCHAR(255) | 事件原因，截断至 255 字符 |
| message | TEXT / MEDIUMTEXT | 事件消息，保留完整文本 |
| namespace | TEXT / VARCHAR(128) | 事件命名空间，截断至 128 字符 |
| object | TEXT / VARCHAR(512) | 关联对象，格式为 `Kind/name`，截断至 512 字符 |
| event_count | INTEGER / INT | 聚合次数，取数据库中已有值与新值中的较大者 |
| first_seen | TEXT / VARCHAR(32) | 首次归档时事件的本地时间字符串 |
| last_seen | TEXT / VARCHAR(32) | 最近一次事件时间，采用单调更新保留较大值 |
| updated_at | TEXT / VARCHAR(32) | 最近一次归档写入的服务器当前时间 |

表结构没有设置除主键之外的第二索引，历史查询按 `last_seen` 过滤并按 `last_seen` 降序排序，在数据量增长后会逐渐退化为扫描配合排序。考虑到保留期默认为 7 天、事件经过聚合后条目数量有限，在当前实验环境中影响不大；若未来接入高频事件的业务集群，建议在 `last_seen` 上增加索引，或按 `namespace`、`last_seen` 建立联合索引，把清理与查询的代价控制在稳定范围内。这属于合理的扩展建议，而非现有实现已经具备的能力。

在初始化流程上，`store.py` 首次连接 SQLite 时会依次执行建表脚本、本地配置表脚本与列迁移检查，`k8s_event_history` 作为内置业务表随 `SCHEMA` 一起创建，不需要额外的版本升级脚本；对于在此功能加入之前已经部署的旧数据库，`CREATE TABLE IF NOT EXISTS` 会在启动时补建该表，历史记录从补建之后开始积累，之前的实时事件无法追溯。MariaDB 模式下同样按 `_MYSQL_TYPES` 执行 `CREATE TABLE IF NOT EXISTS`，平台启动与后端切换都会触发初始化。由于表中没有外键约束，事件历史与集群、命名空间等对象之间不存在级联关系，删除集群登记或命名空间不会影响已归档事件，这有利于事后审计，但也意味着清理只能依靠保留期策略。

双后端兼容方面，`store.py` 在初始化阶段为 SQLite 执行 `SCHEMA` 脚本，为 MariaDB 按 `_MYSQL_TYPES` 创建对应表；`DATA_TABLES` 已显式包含 `"k8s_event_history"`，因此当平台通过 `/api/system/db-switch` 从 SQLite 切换到 MariaDB 时，该表的数据会被纳入迁移流程，不会因为切换后端而丢失已有事件历史。SQL 语句统一使用 `?` 占位符，由存储层在 MariaDB 模式下转换为对应方言；`k8s_event_history` 使用的 INSERT 与 UPDATE 语句不涉及 LIMIT 参数或保留字冲突，兼容成本较低。时间字段全部以本地时间字符串存储，格式为 `YYYY-MM-DD HH:MM:SS`，字符串比较与时间先后顺序一致，因此 `last_seen > ?` 这类比较可以直接用于"取较大值"与"是否过期"的判断。

## 22.5 MD5 事件键与 UPSERT 聚合策略

事件键的构造由 `store.py` 中的 `_k8s_event_key()` 完成，其输入是包含 namespace、object、reason、message 四个字段的字典：

```python
def _k8s_event_key(ev):
    raw = "%s|%s|%s|%s" % (ev.get("namespace", ""), ev.get("object", ""),
                           ev.get("reason", ""), ev.get("message", ""))
    return hashlib.md5(raw.encode("utf-8")).hexdigest()
```

选择这四个字段作为事件身份，原因在于它们共同刻画了"某个命名空间中的某个对象因某个原因报告了某条消息"。事件类型 type 没有进入键，是因为同一原因与消息通常不会在 Normal 与 Warning 之间来回变化；count 与时间不进入键，是因为它们正是需要被聚合更新的可变属性。如果 message 中包含动态内容（例如错误信息里带有时间戳、IP 或镜像摘要），同一类事件会因消息不同而被视为不同键，从而产生多行记录；这是基于消息的精确去重策略的固有特征，在可读性与聚合度之间取得了平衡。

归档入口 `record_k8s_events(events)` 首先对输入字段做长度截断与默认值处理：namespace 截断到 128 字符、object 截断到 512 字符、reason 截断到 255 字符、type 截断到 32 字符，message 保持不变，count 通过 `int()` 转换并保证至少为 1，若转换失败则回退为 1。`last_seen` 优先取事件自带的 time 字段并截断到 32 字符，若缺失则使用当前时间字符串。值得注意的是，事件键是在字段截断之后计算的，这意味着超长字段被截断后的事件会与截断前内容相同的另一事件归入同一键，避免了键与存储字段不一致的问题。

写入逻辑是"先查后写"的 UPSERT。代码先执行 `SELECT event_count, first_seen FROM k8s_event_history WHERE event_key=?`，若不存在则 INSERT，将 first_seen 与 last_seen 都设为事件时间，updated_at 设为当前时间；若 INSERT 因并发写入触发主键冲突而抛出异常，则退化为 UPDATE，更新 type、event_count、last_seen 与 updated_at。若查询已存在记录，则执行 UPDATE，其关键片段如下：

```sql
UPDATE k8s_event_history
SET type=?, event_count=?, last_seen=CASE WHEN last_seen>? THEN last_seen ELSE ? END, updated_at=?
WHERE event_key=?
```

聚合规则有两个细节值得强调。其一是计数使用 `max(db_cnt, cnt)` 而不是累加：Kubernetes 自身的 count 是同一事件对象上的累计值，每次采样读到的都是"到目前为止的总次数"，因此数据库保留两者中的较大值即可，若错误地累加会在每次采样时重复计数。其二是 last_seen 使用 `CASE WHEN` 取较大值，保证乱序到达的旧事件不会把最近时间回退；由于已经统一为本地时间字符串，字典序比较等价于时间比较。first_seen 在后续更新中不再修改，从而保留该事件首次被平台观测到的时间；但如果记录因超过保留期被清理后事件再次出现，新行会重新记录 first_seen，历史起点相应后移，这是清理策略的必然结果。

UPSERT 的并发安全性由主键约束与异常回退共同保证。后台采样线程与 API 查询可能同时归档同一条事件，二者都先 SELECT 到不存在，随后一方 INSERT 成功、另一方 INSERT 失败进入异常分支执行 UPDATE，最终结果仍然收敛为一条记录，不会出现重复行。异常分支的 UPDATE 同样遵循计数取最大、时间取较大的原则，只是语句更简短，没有对 last_seen 做 CASE 比较，直接以本次事件时间覆盖；在并发冲突场景下，后到者通常持有相近或更新的时间，因此这一简化在实践中影响有限。`record_k8s_events` 每处理一条事件就递增 saved 计数并返回，供调用方判断是否有事件被处理；不过采样线程并未使用返回值，只以其是否抛出异常判断归档是否成功。

在扩展建议层面，可以在归档入口增加消息归一化步骤，把明显随时间变化的片段（如日期时间、十六进制资源后缀）替换为占位符后再计算事件键，从而提升同类事件的聚合度；但归一化也会把本应区分的事件合并，需要以实际事件样本评估。还可以在 `last_seen` 上增加数据库索引以优化查询与清理，或为事件历史提供按原因、对象维度的统计接口，供监控趋势与审计回看使用。这些都属于在现有双通道框架上的增量演进，不影响现有接口契约。

最后需要明确事件键与清理之间的关系。由于键不包含日期，同一事件在保留期内无论何时再次出现都会命中同一行并更新 last_seen，从而延长该行的存活时间；只有某类事件在超过保留期的时间段内完全没有再发生，其 last_seen 才会早于清理截止时间而被删除。因此，对于偶尔重复出现的周期性告警类事件，只要它每隔数天出现一次，就能长期保留在历史表中；而对于真正一次性出现的故障事件，它会在保留期结束后自然退出历史。这一语义与"保留最近 7 天的事件"的产品表述一致。
## 22.6 采样归档、清理与保留策略

后台归档由 `platform/backend/sampler.py` 中的采样线程负责。线程以守护线程方式在 `start()` 中启动，循环体每一轮调用 `sample_once()` 完成主机、多物理主机、MariaDB、RabbitMQ、Memcached、告警历史与 Kubernetes 事件的采集，随后判断是否需要执行小时级清理，最后按 `config.SAMPLE_INTERVAL` 休眠。事件归档位于 `sample_once()` 的末尾，代码逻辑如下：

```python
# K8s 事件持久化（K8s 默认仅保留约 1 小时，需定期归档避免过期丢失）
try:
    evs = k8s_client.get_k8s().events(limit=300)
    if evs:
        store.record_k8s_events(evs)
except Exception as e:
    errors.append("k8s_events: %s" % e)
```

这里每次抓取最多 300 条实时事件，调用 `k8s_client.get_k8s().events(limit=300)`。该方法默认请求 `/api/v1/events`（未指定命名空间时为集群范围），从每条事件中提取 type、reason、message、namespace、object（`Kind/name`）、count 与 time，按原始时间字符串降序排序后返回前 300 条。若集群当下没有事件，返回空列表，采样线程跳过写入；若 kube-apiserver 不可达或返回错误，异常被捕获并追加到本轮 `errors` 列表，最终由 `log("sample errors: ...")` 输出，但不会中断线程，也不会影响同一轮其他指标的采样。这种隔离设计保证 K8s 侧故障不会拖垮主机与中间件监控采样。

清理逻辑位于采样循环内，通过 `time.time() - last_clean > 3600` 控制频率，即首次采样后立即执行一次，此后约每小时执行一次。清理同时处理三件事：`store.cleanup_samples(config.SAMPLE_RETENTION_HOURS)` 删除超过指标保留期的采样行并清理过期会话，`store.cleanup_k8s_events(config.K8S_EVENT_RETENTION_DAYS)` 删除过期事件历史。事件清理函数本身非常简洁：

```python
def cleanup_k8s_events(days=7):
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(now_ts() - max(1, int(days)) * 86400))
    execute("DELETE FROM k8s_event_history WHERE last_seen < ?", (cutoff,))
```

截止时间基于服务器本地时间计算，`days` 至少为 1，避免误配为 0 或负数导致清理掉全部数据；删除条件使用严格小于，因此恰好等于截止时间的记录会再保留一个清理周期。保留期由 `config.py` 从环境变量读取：`K8S_EVENT_RETENTION_DAYS = int(_env("K8S_EVENT_RETENTION_DAYS", "7"))`。部署时可在 `platform/k8s/platform.yaml` 的容器 env 中增加该变量，或在主机侧注入后重建 Pod；由于读取发生在模块导入时，修改环境变量需要重启进程才能生效，而通过配置中心运行的参数无法覆盖这一常量，这是一个实现边界。采样周期 `SAMPLE_INTERVAL` 默认 30 秒，意味着正常情况下单条事件的归档延迟最多约为一个采样周期加上抓取与写入耗时；对于在 30 秒内产生并被 apiserver 清理的极端短命事件，或恰好在两次采样之间被 TTL 清理且从未被 API 查询触及的事件，仍存在少量漏归档的可能。

采样循环对异常的处理遵循"分段隔离、整体兜底"的原则。`sample_once()` 内部为每个采集源分别包裹 try/except，主机、多物理主机、MariaDB、RabbitMQ、Memcached、告警历史与 K8s 事件互不阻塞，出错只把错误摘要加入列表并在本轮结束时统一打印日志。线程主循环外层再包一层 try/except，捕获诸如清理 SQL 执行失败等未预期异常并打印堆栈摘要，随后继续休眠进入下一轮，从而保证守护线程不会因单次异常退出。由于 `record_k8s_events()` 在写入单条事件时已对插入冲突做了异常回退，常规的并发冲突不会冒泡为采样错误；只有在数据库文件损坏、磁盘写满或表结构缺失等情况下，`sample errors` 中才会持续出现 `k8s_events:` 相关记录，此时应优先检查平台数据目录的磁盘空间与 SQLite 文件权限。

从容量角度看，事件历史表的行数上限约等于"保留期内出现过的不同事件键数量"。由于相同键会被聚合为一行，稳定运行的集群中大多数事件（如周期性的探针失败、节点心跳类事件）只占一行并持续刷新 last_seen；真正增长较快的是消息内容每次不同的事件，例如包含不同镜像摘要的拉取失败或包含不同 Pod 名称的重建事件。在 7 天保留期与实验集群规模下，表体积通常保持在较小量级，不会对 SQLite 或 MariaDB 造成明显负担。若未来将保留期调大或接入大规模集群，应同步评估索引与清理频率，避免每小时一次的全表删除造成长事务。

## 22.7 合并查询接口与 API 契约

事件查询的核心函数是 `server.py` 中的 `_k8s_events_merged(ns=None, limit=80, only_warning=False)`。它把"实时读取并归档"与"读取历史表"组合为一次调用，返回统一结构的事件列表。函数首先计算实时抓取条数 `fetch_limit = max(200, min(limit * 2, 500))`，即至少抓 200 条、最多抓 500 条，并保证不少于请求条数的两倍，以便在历史表为空需要回退时尽可能覆盖请求范围；随后调用 `get_k8s().events(ns, fetch_limit)`，成功且有数据时立即调用 `store.record_k8s_events(live)` 归档，归档失败只记录日志而不影响查询返回。接着调用 `store.list_k8s_event_history(ns=ns, limit=limit, days=config.K8S_EVENT_RETENTION_DAYS, only_warning=only_warning)` 查询历史；若历史查询有结果则直接返回历史，否则在实时结果上按 `only_warning` 过滤并截取前 `limit` 条，实时也失败时返回空列表。

这一"历史优先、实时回退"的顺序有一个直接后果：只要历史表中存在任意一条满足条件的记录，接口就会返回历史结果，而不会把历史上没有、仅存在于实时接口中的新事件合并进返回列表。由于查询通道在返回前已经先把实时事件归档，新的实时事件在本次调用中已经写入历史表，因此正常路径下不会因为"先查后写"而丢失；但如果历史表写入失败而读取成功，且历史表仍有旧数据，本次返回就可能遗漏最新事件，直到写入恢复后的下一次查询。理解这一实现细节，有助于解释为什么个别时刻事件页显示的列表比 `kubectl get events` 略旧或缺少最新一条。

`store.list_k8s_event_history()` 负责最终的数据整形：它把 `limit` 强制转换并裁剪到 1 至 500 之间，计算 `days` 天前的本地时间截止点，拼接可选的 `namespace` 过滤与 `only_warning` 条件（`type <> 'Normal'`，即除 Normal 之外的类型都视为预警类，而不仅是 Warning），按 `last_seen DESC` 排序后取前 limit 条。返回时把数据库字段映射为前端约定字段：`event_count` 转为 `count`、`last_seen` 转为 `time`，同时保留 `first_seen`，并输出 type、reason、message、namespace、object。实时事件与历史事件的返回结构在前端使用的字段上保持一致，只是实时事件没有 `first_seen`，历史事件没有未映射的内部字段，因此前端无需区分数据来自哪条通道。

对外暴露的 HTTP 接口是 `GET /api/k8s/events`，定义在 `server.py` 中。它从查询字符串读取可选的 `namespace` 参数与 `limit` 参数，`limit` 解析失败时回退为 80，并裁剪到 1 至 500 之间，然后调用 `_k8s_events_merged(ns=ns, limit=limit)`；该路由不透传 `only_warning`，因此事件页始终能拿到 Normal 与 Warning 两类事件。接口遵循平台统一响应格式，成功时返回 `{"code": 0, "data": [...]}`，失败时由统一异常处理返回非 0 错误码。其参数与行为可归纳为表 22-4。

表 22-4 GET /api/k8s/events 参数与行为

| 参数 | 类型 | 默认值 | 约束 | 说明 |
|---|---|---|---|---|
| namespace | 字符串 | 空 | 可选 | 为空时查询全部命名空间的事件 |
| limit | 整数 | 80 | 解析失败回退 80，最终裁剪到 1～500 | 返回的最大事件条数 |
| fetch_limit（内部） | 整数 | 由 limit 推导 | max(200, min(limit×2, 500)) | 实时抓取条数，不对外暴露 |

从接口返回结构看，历史记录的典型条目形如：`{"type":"Warning","reason":"BackOff","message":"Back-off restarting failed container ...","namespace":"default","object":"Pod/web-xxxx","count":12,"time":"2026-12-20 10:15:30","first_seen":"2026-12-20 10:02:11"}`。其中 `time` 对应最近一次发生时间，`first_seen` 帮助判断问题首次出现的时间窗口，`count` 反映聚合次数。实时回退返回的条目字段基本相同，只是不包含 `first_seen`，其 `time` 由事件原始时间经 `utc_to_local()` 转换而来。前端与监控卡片都不依赖 `first_seen` 渲染，但在排障时结合首末时间判断"问题是刚出现还是持续存在"非常有价值。

除了事件专用接口，监控分层接口 `GET /api/monitor/layers` 也消费同一套合并查询。在该路由处理函数中，`pa["warning_events"] = _k8s_events_merged(limit=25, only_warning=True)`，即只取最近 25 条非 Normal 事件用于平台监控总览的异常提示；若调用抛出异常，则将 `warning_events` 置为空列表并写入 `events_error` 字段，保证整个监控接口不会因事件查询失败而整体报错。`only_warning=True` 在历史分支中翻译为 `type <> 'Normal'`，在实时回退分支中翻译为过滤 `type != "Normal"`，两条路径语义一致。

## 22.8 前端事件页与监控预警消费

事件页面位于前端路由 `/paas/events`，对应 `platform/frontend/src/views/PaasEventsView.vue`。页面加载时并行做两件事：调用 `/api/k8s/namespaces` 获取命名空间下拉选项（失败静默忽略），以及调用 `load()` 请求 `/api/k8s/events?limit=120`，若选择了命名空间则追加 `&namespace=` 参数。页面通过 `useAutoRefresh(load, 20000)` 注册自动刷新，每 20 秒重新拉取一次数据；同时提供手动"刷新"按钮，刷新期间按钮禁用并显示"刷新中..."。

页面顶部的工具栏包含命名空间下拉、类型下拉（全部、Warning、Normal）与关键字搜索框，右侧显示统计摘要。摘要文本为 `共 ${rows.length} 条事件 · Warning ${warningCount} · 保留最近 7 天`，其中 Warning 数量由当前返回数据中 `type === 'Warning'` 的行计数得到。类型筛选与关键字搜索均在浏览器端完成：筛选逻辑先按 `typeFilter` 精确匹配事件类型，再把关键字转为小写，依次在 `reason`、`object`、`namespace`、`message` 四个字段中做包含匹配，任一字段命中即保留。由于数据源只取了最近 120 条，关键字搜索的作用范围也限于这 120 条，而不是全量历史；这是前端过滤的固有限制，若需要全量检索，应在后端增加关键字查询参数。

表格列包括类型、原因、对象、消息、次数与最近时间。类型列使用 `badge()` 渲染，Warning 使用警告样式、其他类型使用信息样式；对象列展示 `object` 并在下方以较小字号展示 `namespace`；次数列显示 `count`，缺省显示 1；最近时间列通过 `fmtTime()` 格式化 `time` 字段。表格所有动态文本均经过 `esc()` 转义后再拼接 HTML，避免事件消息中的尖括号或脚本片段造成 XSS。空态文案根据是否处于筛选状态区分：若设置了类型筛选或输入了关键字，提示"没有符合筛选条件的事件"；否则提示"暂无事件（集群当前无事件，后续事件会自动归档保留 7 天）"。页面顶部还有一条信息横幅，说明"Kubernetes 事件默认仅保留约 1 小时，平台每 30 秒自动归档并持久化最近 7 天历史，已过期事件仍可查询"。这两处文案中的"7 天"是硬编码文字，并未读取后端实际生效的 `K8S_EVENT_RETENTION_DAYS`；若通过环境变量把保留期改为其他天数，页面提示仍会显示 7 天，属于需要在后续版本中改为配置化文案的一致性问题。

监控总览页面 `/monitor` 在"平台监控"的 Kubernetes 区域同样展示异常事件。`MonitorView.vue` 通过 `/api/monitor/layers?range=...` 获取分层数据，取 `layers.paas.warning_events` 渲染事件表，表头包含类型、原因、对象、消息、次数、时间；类型为 Warning 时显示黄色警告徽标，其他非 Normal 类型显示为错误样式徽标；消息列截断到 120 个字符以控制行高；无数据时显示"暂无异常事件"。该卡片与事件页共享同一份历史数据源，区别在于它只取 25 条非 Normal 事件且不提供筛选与搜索，定位是"总览中的异常提示"，详细分析则跳转到事件页完成。

交互细节上，命名空间下拉切换时会立即重新调用 `load()` 拉取对应命名空间的事件，而类型筛选与关键字输入只触发客户端计算属性重算，不会重新请求接口，因此响应即时但受限于已加载的数据窗口。页面在加载初始阶段显示"加载事件..."与旋转指示器；若接口返回错误，则在卡片内以错误横幅展示错误信息，并保留工具栏可用，便于用户调整筛选或重试。手动刷新通过给 `load(true)` 传入标记控制按钮状态，避免自动刷新与手动刷新同时进行造成重复请求。需要留意的是，`load()` 在异常路径下同样会把 `loading` 置为 false，但只有在成功时才清空 `error`，因此一次失败后需要下一次成功刷新才能恢复错误提示的消失。

从权限与安全角度看，事件读取接口属于只读 GET，`iam.py` 的 `ROUTE_PERMS` 只为写操作前缀配置权限点，未列出的 GET 默认放行给已登录用户，因此观察者角色也能查看事件页与监控总览；`/api/monitor/layers` 同样未在路由权限表中限制。这与事件数据本身属于运行观测信息的定位一致。事件消息可能包含镜像地址、节点名称、错误堆栈片段等内部信息，在生产环境对外暴露平台时应结合前端访问控制与网络边界一并考虑。

## 22.9 运维验证与故障排查

验证事件归档是否正常，应从集群实时事件、平台接口与数据库三个层面逐一对齐。首先在宿主侧确认集群当前确实存在事件，并且 apiserver 可访问：

```bash
# 查看集群实时事件（按最近时间排序）
kubectl get events -A --sort-by=.lastTimestamp | tail -30

# 调用平台接口查看合并查询结果（先登录获取 Token）
curl -s -X POST http://192.168.43.5:30888/api/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<PLACEHOLDER>"}'
curl -s "http://192.168.43.5:30888/api/k8s/events?limit=5&namespace=cloudops" \
  -H "Authorization: Bearer <TOKEN>"

# 在平台 Pod 内直接查看 SQLite 事件历史表
kubectl -n cloudops exec deploy/cloudops-platform -- \
  python3 -c "import sqlite3;c=sqlite3.connect('/data/platform.db');print(c.execute('select count(*), max(last_seen) from k8s_event_history').fetchone())"

# 检查采样线程日志与近期归档错误
kubectl -n cloudops logs deploy/cloudops-platform --tail=200 | grep -i "sample errors\|k8s_events"
```

冒烟测试脚本 `scripts/test_platform_api.py` 也覆盖了事件接口与分层监控的读取，其中 `check("k8s events", "/api/k8s/events?limit=5", ...)` 用于确认接口返回可解析的事件列表，监控与告警部分会访问 `/api/monitor/layers` 与 `/api/alerts` 等接口。若这些检查通过但事件页仍为空，应区分是"集群确实没有事件"还是"有事件但未归档"：前者在新部署、刚启动的集群中很常见，因为还没有产生调度、拉取镜像或探针检查；后者的典型原因是平台 Pod 无权限读取集群事件、kubeconfig 失效或网络不可达，可通过查看 `sample errors` 日志中的 `k8s_events:` 前缀定位。

表 22-5 事件持久化常见问题与排查方向

| 现象 | 可能原因 | 排查手段 |
|---|---|---|
| 事件页为空但实时事件存在 | 归档写入失败；历史查询条件过滤掉了数据；保留期配置过短 | 查看采样日志；直接查询历史表；检查 K8S_EVENT_RETENTION_DAYS 与容器时间 |
| 事件页缺少最新事件 | 实时接口失败导致本次未归档；刚产生的事件尚未到刷新周期 | 对比 kubectl 与接口返回；手动刷新；确认 apiserver 连通性 |
| 同一类事件出现多行 | message 中包含动态字段（时间戳、Pod 名、镜像摘要） | 核对事件消息差异，必要时在采集侧归一化消息模板 |
| 次数不随故障持续增长 | 实时抓取条数上限截断；事件已被 apiserver 清理；count 字段未按预期更新 | 调大 limit 验证；查看 kubectl 中 count 变化；核对采样周期 |
| 切换 MariaDB 后历史丢失或报错 | 迁移未包含该表；表字段类型不匹配 | 检查 DATA_TABLES 与 _MYSQL_TYPES；重建后重新归档 |
| 页面提示"保留 7 天"与实际不符 | 前端提示文案硬编码 | 核对后端环境变量，必要时修改前端文案 |

还需要注意时间与时区问题。`k8s_client.events()` 使用 `utc_to_local()` 把事件时间转换为 `YYYY-MM-DD HH:MM:SS` 本地字符串；`record_k8s_events()` 写入的 `updated_at` 使用 `now_str()` 生成的服务器本地时间；`list_k8s_event_history()` 与 `cleanup_k8s_events()` 计算 cutoff 时同样使用本地时间。只有数据库容器、平台容器与 kube-apiserver 所在节点的时区与时钟保持一致，`last_seen` 的比较与"最近 7 天"的截止判断才准确。若平台容器运行在 UTC 而集群节点使用本地时区，两者相差数小时可能导致新事件被误判为过期而清理，或在查询窗口中遗漏。部署时应确认容器时区或统一使用 UTC，并在排查"刚归档的事件查不到"时首先核对时间基准。

## 本章小结

本章围绕 Kubernetes Event 从原理到工程实现展开。Event 以 involvedObject、reason、message、type、count 与时间字段描述集群中的关键动作，由各控制面组件与 kubelet 通过事件记录器上报，并在客户端聚合与服务端计数更新的配合下形成"首次时间、最近时间、累计次数"的记录形态。受 etcd 存储压力与事件高频写入特性影响，kube-apiserver 默认将事件保留约 1 小时，过期即清理，无法满足事后复盘需要。CloudOps 通过 `k8s_event_history` 表把事件保留期延长到可配置的天级，采用 `namespace|object|reason|message` 的 MD5 键作为主键，以计数取最大、最近时间取较大的 UPSERT 规则聚合重复事件；后台采样线程每 30 秒抓取最多 300 条事件归档、每小时清理过期记录，查询接口在读取实时事件时顺带归档，并优先返回历史、必要时回退实时列表；监控分层接口复用同一逻辑生成异常事件卡片。前端事件页提供命名空间筛选、类型筛选、关键字搜索、自动刷新与区分场景的空态提示，与监控页共同构成事件观测入口。

## 思考与实践

1. 为什么 kube-apiserver 默认只保留约 1 小时的事件？如果直接把 `--event-ttl` 调大到 7 天，会带来哪些存储与性能影响？
2. 说明事件键为什么由 `namespace + object + reason + message` 组成，而不包含 type、count 与时间；当消息中包含变化的错误时间戳时会产生什么后果？
3. 为什么 `event_count` 在 UPSERT 时取最大值而不是累加？结合采样线程每 30 秒抓取一次实时事件的机制加以解释。
4. 阅读 `_k8s_events_merged()` 的实现，分析"历史优先、实时回退"在什么情况下可能返回略旧的数据，并给出一种改进方案。
5. 实践任务：在集群中人为制造一组 Pod 镜像拉取失败事件，观察 `kubectl get events`、`/api/k8s/events` 与 `k8s_event_history` 表三者的变化，记录 count 与 last_seen 的更新过程。
6. 实践任务：将 `K8S_EVENT_RETENTION_DAYS` 调整为较小值并重启平台，验证清理逻辑与前端提示文案是否一致，并提出前端文案配置化的修改思路。

