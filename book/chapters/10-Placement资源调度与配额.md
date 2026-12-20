# 第 10 章 Placement 资源调度与配额

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

在虚拟化平台中，“这台机器上还能不能再放一台虚拟机”这个问题看似简单，真正做起来却牵涉三类信息：物理主机有多少 CPU、内存、磁盘，已经承诺给租户多少，以及单次分配需要满足什么粒度约束。早期 Nova 把这些信息保存在计算节点上报的静态字段与数据库的用量统计中，随着调度、迁移、重建、删除等操作交错发生，账目逐渐难以对平，超分比例也难以在多个服务之间保持一致。Placement 正是为解决这一问题而独立出来的服务：它以资源提供者为对象，把“库存”和“分配”建模为可查询、可审计、可并发控制的账本，成为 OpenStack 中资源容量的单一事实来源。

本章以本项目部署的 Placement 9.0.0（Antelope）为样本，先回顾 Placement 从 Nova 内部接口演变为独立服务的过程，再逐一解析资源提供者、资源类、库存、分配与特征五个核心概念及其 API 形态；随后讨论库存字段、预留与资源超分比例的计算方式，并结合本项目 4 vCPU、15 GB 内存、约 29 GB 可记账磁盘的主机，演示三台 `k8s.node` 实例如何通过调整超分比例被成功放置；接着分析分配的生命周期、消费者与乐观并发控制；再说明 Placement 与 Nova 调度器的协作流程，辨析项目配额与主机容量两类约束的分工，最后给出容量评估方法与常见 allocation 故障的修复手段。

**学习目标：**

1. 理解 Placement 的定位与引入动机，明确它与 Nova 调度器、数据库之间的职责边界。
2. 掌握资源提供者、资源类、库存、分配、特征五个实体的语义及对应 API 路径。
3. 理解库存字段 total、reserved、min_unit、max_unit、step_size、allocation_ratio 的作用，能够手工计算可分配容量。
4. 掌握分配记录的生命周期、消费者标识与 generation 乐观并发控制，能够解释 409 冲突。
5. 理解 Nova 调度器如何通过 `/allocation_candidates` 获取候选并完成占用。
6. 能够区分项目配额不足与主机容量不足两类失败，并独立完成容量评估与常见故障修复。

**关键词：** Placement；资源提供者；资源类；库存；分配；特征；超分；配额；allocation_candidates；容量评估

## 10.1 Placement 的由来与定位

理解 Placement 最直接的方式，是先看没有它时的问题。在 Placement 独立之前，Nova 自己维护着两套彼此耦合的信息：一套是各个计算节点周期性上报的“可用资源”，包括 vCPU、内存、磁盘的总量与当前使用量；另一套是数据库中记录的实例与 flavor，用来推算逻辑上的消耗。调度器把两者相减得到“剩余容量”，再按超分比例换算，从而决定能否放置新实例。这套做法在简单场景下工作正常，一旦遇到多种资源类（例如 PCI 设备、vGPU）、嵌套的资源关系、多个服务共享同一主机资源（例如 Nova 与 Neutron 共享 SR-IOV 网卡）、或者实例在不同主机之间迁移与重建，账目就很容易出现偏差：一边是调度器认为还有空间，另一边是计算节点上报用量与数据库记录不一致。

Placement 的引入把资源容量从“由使用方各自推算”改为“由账本统一记录”。它最早以 Nova 内部的一组 API 形式出现，随后从 Nova 代码树中剥离为独立项目，自 Stein 版本起独立发布并拥有独立的数据库与 API 端点。在 Antelope 中，Placement 是一个由 httpd 以 WSGI 方式承载的服务，监听 8778 端口，数据存储在 MariaDB 的 `placement` 库中，认证同样依赖 Keystone 令牌。它的客户端主要是 Nova：nova-compute 负责写入库存，nova-scheduler 负责查询候选并写入分配，nova-api 在查询配额与容量时也可能读取相关数据；除此之外，其他服务（例如 Neutron 在绑定 SR-IOV 端口时、Cyborg 在管理加速器时）也可以作为资源消费者与 Placement 交互。

Placement 的定位可以概括为三个“只做”：只做资源建模与账本记录，不做调度决策，不管理虚拟化资源本身。它回答的问题是“哪些资源提供者能满足这组资源需求、满足后剩余多少、某个消费者占用了哪些资源”；它不回答“应该选哪台主机”，这仍然由 Nova 调度器的过滤与加权策略决定。明确这一点，就不会误以为“Placement 是一个调度器”，也不会在调度结果不符合预期时只盯着 Placement 找原因。

在数据模型上，Placement 把每一个可提供资源的实体抽象为资源提供者（Resource Provider）。在 Nova 的语境下，一台计算节点对应一个资源提供者；在更复杂的部署中，同一台主机上的 NUMA 节点、GPU、FPGA、共享存储池都可以建模为独立的提供者，并通过父子关系组成嵌套结构。本项目为单节点部署，只有一台计算节点，因此 Placement 中只有一个由 nova-compute 上报的资源提供者，其 UUID 与 Nova 数据库中计算节点记录的 UUID 一致。

## 10.2 资源提供者模型：五个核心概念

Placement 的数据模型由五个核心概念组成：资源提供者、资源类、库存、分配与特征。它们之间的关系是：资源提供者“拥有”若干资源类的库存，库存描述每种资源的总量与分配规则；消费者（通常是实例）通过分配记录“占用”某个资源提供者上若干单位的资源；特征描述资源提供者“具备什么能力”，调度时可以作为必须满足或禁止满足的约束。

资源提供者（Resource Provider）是资源的拥有者，由 UUID 与名称标识，名称通常与计算节点主机名一致。它可以选择一个父提供者，从而构成树形嵌套结构，用于表达“NUMA 节点属于主机”“GPU 属于 NUMA 节点”这类归属关系。本项目只有一个单层提供者，名称即计算节点的主机名。

资源类（Resource Class）是资源种类的枚举，内置的标准类包括 `VCPU`、`MEMORY_MB`、`DISK_GB`、`PCI_DEVICE`、`SRIOV_NET_VF`、`VGPU`、`VGPU_DISPLAY_HEAD`、`FPGA` 等；自定义资源类必须以 `CUSTOM_` 前缀开头，以区别于标准类并避免命名冲突。Nova 在放置实例时最常用的是前三个：`VCPU` 对应 flavor 的 vCPU 数，`MEMORY_MB` 对应内存兆字节数，`DISK_GB` 对应根盘与临时磁盘的吉字节数。

库存（Inventory）是某个资源提供者上某个资源类的数量描述，包含总量、预留量、单次分配的最小单位、最大单位、步长与分配比例。分配（Allocation）是消费者与资源提供者之间的占用记录，记录某个消费者在某个资源类上占用了多少单位，并携带消费者所属的项目与用户，便于按项目统计。特征（Trait）是资源提供者的能力标签，既可以是标准特征（例如表示支持某种 CPU 特性的特征），也可以是以 `CUSTOM_` 前缀开头的自定义特征；调度时可以把特征作为必须满足的条件，要求候选提供者具备全部指定特征，或用禁止条件排除具备某些特征的主机。

| 概念 | 语义 | 关键字段 | Placement API 路径（v1） |
|---|---|---|---|
| 资源提供者 | 提供资源的实体，可嵌套 | uuid、name、parent_provider_id、generation | `GET/POST /resource_providers`、`GET /resource_providers/{uuid}` |
| 资源类 | 资源种类枚举 | name（标准类或 `CUSTOM_` 前缀） | `GET/POST /resource_classes` |
| 库存 | 某提供者某资源类的数量与规则 | total、reserved、min_unit、max_unit、step_size、allocation_ratio | `GET/PUT /resource_providers/{uuid}/inventories` |
| 分配 | 消费者占用的资源记录 | consumer_uuid、project_id、user_id、allocated 额度、generation | `GET/PUT/DELETE /allocations/{consumer_uuid}`、`POST /allocations` |
| 特征 | 提供者的能力标签 | name、associated traits | `GET/PUT /resource_providers/{uuid}/traits` |
| 用量 | 某提供者已分配的资源统计 | usage（各资源类已分配数量） | `GET /resource_providers/{uuid}/usages` |
| 分配候选 | 满足需求的一组提供者组合 | allocation_requests、provider_summaries | `GET /allocation_candidates` |

表 10-1 Placement 核心概念与 API 路径

需要说明的是，资源提供者、库存与分配都带有 generation（代次）字段。每次修改都会使该对象的 generation 递增，客户端在写入时必须携带读取时看到的 generation，服务端比对一致才执行更新，否则返回 409 冲突。这是 Placement 实现乐观并发控制的方式，它使多个并发的调度请求不会同时“抢到”同一份资源，也让客户端能够在冲突时重新读取并重试。

除了上述五个概念，Placement 还提供聚合（Aggregate）作为资源提供者的分组机制。一个聚合是若干资源提供者的集合，可以携带若干特征，例如把若干主机划入同一个可用区或同一个主机聚合，并声明它们共同具备某项能力；调度时的 `member_of` 参数即用于限定候选必须属于某个聚合。聚合本身不改变库存与分配，它只是给提供者打上可查询的归属标记，从而把“资源在哪”与“资源能做什么”解耦。在 Antelope 中，Nova 会把自身管理的主机聚合同步到 Placement，管理员在 Nova 侧创建或修改主机聚合后，可以使用 `nova-manage placement sync_aggregates` 完成同步并核对结果。

## 10.3 库存、预留与资源超分

库存是 Placement 中最贴近物理资源的对象，也是理解容量计算的入口。一个库存记录由六个关键字段构成：`total` 表示资源总量，通常由计算节点上报的物理容量换算得到；`reserved` 表示预留量，这部分容量不参与分配，例如为宿主机自身保留的内存；`min_unit` 表示单次分配的最小单位，`max_unit` 表示单次分配的最大单位，`step_size` 表示分配数量必须是它的整数倍；`allocation_ratio` 即分配比例，也就是通常所说的超分比例。这六个字段共同决定了一个资源提供者对一个资源类的“可服务能力”。

超分比例的计算方式并不复杂：Placement 在评估容量时，以 `total` 乘以 `allocation_ratio` 得到可承诺给租户的容量上限，再扣除已分配的数量，得到剩余可分配空间；`reserved` 不参与乘法，它从总量中被排除。举例来说，某主机上报 `total = 4` 的 `VCPU` 库存，当 `allocation_ratio = 4.0` 时，对租户承诺的 vCPU 总数为 16；上报 `total = 29` 的 `DISK_GB` 库存，当 `allocation_ratio = 3.0` 时可承诺的磁盘为 87 GB。这正是资源超分的会计含义：同一份物理资源被承诺给租户的份额可以大于物理容量，超分倍数就是承诺份额与物理容量之比。

| 资源类 | 主机实际上报口径 | 本项目配置 | 可承诺容量 | 说明 |
|---|---|---|---|---|
| VCPU | 4 vCPU | `cpu_allocation_ratio = 4.0` | 16 vCPU | 创建节点时由部署脚本追加到 `nova.conf` 并重启计算与调度服务 |
| MEMORY_MB | 主机内存扣除预留后上报 | 采用默认比例（1.5） | 约 20 GB 量级 | 预留量由 Nova 的 `reserved_host_memory_mb` 等参数控制，本项目未显式调整 |
| DISK_GB | 约 29 GB 可记账磁盘 | `disk_allocation_ratio = 3.0` | 约 87 GB | 与磁盘分区、`/data` 绑定挂载相关，按实际可用空间计算 |

表 10-2 本项目 Placement 库存口径与超分比例

超分比例的来源需要说清楚。Nova 的计算节点周期性地把主机资源上报给 Placement，上报时会把 `cpu_allocation_ratio`、`ram_allocation_ratio`、`disk_allocation_ratio` 等配置换算进库存的 `allocation_ratio` 字段；因此在本项目中，修改 `/etc/nova/nova.conf` 的 `[DEFAULT]` 段并重启 `openstack-nova-compute`，是让新比例生效的正确路径，直接修改 Placement 中的库存虽然在 API 层面可行，但会在下一次计算节点上报时被覆盖。CPU 的默认比例在不同版本中有“自动计算”的行为，内存默认比例为 1.5，磁盘默认比例为 1.0；本项目显式设置 CPU 为 4.0、磁盘为 3.0 而不显式设置内存，正是为了在不增加内存超分风险的前提下把 CPU 与磁盘的账做平。

为什么不能无限制超分？因为超分只是账面上的承诺，物理资源并不会凭空增加。当实例并发执行 CPU 密集型任务时，超分后的多个 vCPU 会在物理核上争抢时间片，表现为延迟上升与吞吐下降；当超分后的磁盘总承诺超过物理可用空间时，若所有实例同时写满磁盘，宿主机将面临空间耗尽，进而导致实例写入失败甚至文件系统异常。因此超分比例的设定应遵循“按负载类型分层”的原则：CPU 对突发型负载可以适度超分，对计算密集型负载应保守；内存通常不超分或只做小幅超分，因为它直接决定实例能否被调度与运行；磁盘的超分则依赖于对“实际写入量远小于分配量”的假设，一旦假设不成立，后果由宿主机承担。本项目的比例是为“在一台 4 核 15 GB 的实验机上放下三台 Kubernetes 节点”这一目标服务的，属于以功能验证为目的的选择，不应直接照搬到生产环境。

超分比例还会影响用户体验与故障表现。在超分较高的主机上，单个实例的启动速度、磁盘写入延迟与网络时延都可能明显劣化，且不同时刻的表现不一致；当宿主机内存压力升高时，内核的交换与回收行为会让运行中的实例出现卡顿，甚至触发组件超时。因此，超分比例不是越高越好，它与“资源使用率”之间是收益递减关系：适度超分提高利用率，过度超分则把超支转化为不可预期的性能抖动。合理的做法是先按默认比例运行并采集一段时间的真实使用率，再依据实例负载类型（突发型、常驻型、计算密集型、I/O 密集型）逐类调整比例，并在调整后观察实例启动成功率与延迟指标是否出现回归。

库存中的 `min_unit`、`max_unit` 与 `step_size` 三个字段在本项目采用默认值（最小单位为 1、最大单位等于总量、步长为 1），因此在单机环境下通常不会成为瓶颈；但在 GPU、FPGA 或整卡分配的模型中，它们用于保证分配粒度符合硬件约束，例如某个 PCI 设备只能整卡分配时，`max_unit` 与 `step_size` 会被设置为大于 1 的值。理解这三个字段的存在，可以解释为什么某些复杂环境中会出现“明明总容量够，但就是分配不出去”的现象——单次请求的数量、提交的步长与库存约束不匹配时，Placement 会直接判定无候选。

## 10.4 分配（Allocation）的生命周期与并发控制

库存描述的是“有多少”，分配描述的是“给了谁”。在 Placement 中，分配是以消费者为中心的记录：一个消费者（consumer）由 UUID 标识，通常是实例的 UUID；每条分配记录说明该消费者在某个资源提供者上占用了哪些资源类的多少单位。消费者还携带 `project_id` 与 `user_id`，用于按项目与用户归集资源占用，这是 Placement 支持按项目统计用量的基础。

分配的生命周期与实例的生命周期一一对应。调度成功时，调度器把以实例 UUID 为消费者的分配记录写入 Placement，表示实例已经“预订”了目标主机的资源；实例在计算节点上完成创建后，这份分配保持不变，直到实例被删除、迁移或规格调整；删除实例时，compute 或 conductor 会删除该消费者的分配记录，从而释放容量；迁移实例时，会为目标主机创建新的分配并删除源主机的旧分配，两个动作的语义由调度器协调完成。如果在实例删除过程中途失败，分配记录可能残留，形成“孤儿分配”（orphan allocation），表现为容量被占用但实例已不存在，这是实际运维中最常见的一类账目偏差。

Placement 的写入接口有两种形态。`PUT /allocations/{consumer_uuid}` 用于整体替换某个消费者的全部分配，语义是“把这个消费者的占用设为这些值”，省略的提供者视为不再占用；`POST /allocations` 用于一次性提交多个消费者的分配，适合在需要原子性保障的场景（例如多消费者的批量预留），请求中每个消费者可以携带自己的 generation。删除使用 `DELETE /allocations/{consumer_uuid}`，会同时删除该消费者在所有提供者上的分配。查询方面，`GET /allocations/{consumer_uuid}` 查看某个消费者占用了什么，`GET /resource_providers/{uuid}/allocations` 查看某个提供者被谁占用，`GET /resource_providers/{uuid}/usages` 查看某个提供者各类资源的已用量。

并发控制是分配写入的关键。由于调度可能同时为多个实例选同一台主机，若两个请求都读到“剩余 1 vCPU”然后各自写入 1 vCPU，就会导致超卖。Placement 通过 generation 字段与原子校验避免这种情况：资源提供者在读取库存时返回一个 generation，客户端在提交分配时携带该 generation，服务端在事务中核对当前 generation 是否仍与提交值一致，一致则写入并递增 generation，不一致则拒绝并返回 409。客户端通常会在收到 409 后重新获取候选并重试，Nova 调度器即采用这种“读取—计算—条件写入—冲突重试”的模式。对运维而言，409 并不表示系统故障，它表示“在你操作期间账本变了”，适当地重试即可；但若在日志中频繁看到 409，说明调度并发较高或存在异常的重试环，值得进一步分析。

```bash
# 从命令行观察 Placement 中的资源账本（需要安装 python3-osc-placement）
source /root/admin-openrc
openstack resource provider list
RP_ID=$(openstack resource provider list -f value -c uuid | head -1)
openstack resource provider inventory list "$RP_ID"
openstack resource provider usage show "$RP_ID"
openstack resource provider trait list "$RP_ID"
openstack resource provider allocation show "$RP_ID"
openstack resource class list | head -20
openstack allocation candidate list --resource VCPU=1 --resource MEMORY_MB=512 --resource DISK_GB=1
```

上述命令构成了理解 Placement 的最小工具集：`resource provider list` 确认提供者是否已注册，`inventory list` 确认库存口径与超分比例，`usage show` 确认已分配量，`allocation show` 确认占用者，`allocation candidate list` 则直接模拟一次调度查询，返回满足需求的候选组合。当 Nova 报出 `NoValidHost` 时，按“提供者是否存在、库存是否非零、用量是否已满、候选查询是否为空”的顺序执行这几条命令，通常就能把问题收敛到具体原因。

## 10.5 与 Nova 调度器的协作

Placement 与 Nova 的协作关系可以用“上报—查询—占用—释放”四个动作概括。上报由 nova-compute 完成：计算节点启动后，资源跟踪器把主机的 vCPU、内存、磁盘等物理容量换算为库存，调用 `PUT /resource_providers/{uuid}/inventories` 写入 Placement，并在之后的每个周期重复上报以保持同步；如果主机资源发生变化（例如管理员调整了超分比例、增加了磁盘），下一次上报就会更新库存。查询与占用由 nova-scheduler 完成：调度请求到来时，它以资源需求与约束向 Placement 请求分配候选，从中选出主机后写入分配记录。释放由 nova-compute 与 conductor 在实例删除或失败回滚时完成。

在配置层面，计算节点与调度器都通过 `nova.conf` 中的 `[placement]` 段访问 Placement，该段包含认证地址、服务项目与用户名、域信息、密码、区域与接口类型等键，其中用户名与密码对应 Keystone 中服务项目下的 `placement` 用户。本项目在部署脚本中专门为该服务账号授予了服务项目内的 admin 角色，原因就在于 Placement 的库存与分配写入并非匿名可做，而是要求调用方在服务项目内具备相应权限；同理，Keystone 认证失败也会让计算节点上报库存与调度器查询候选同时失效，现象虽然表现为“Placement 没有容量”，根因却在认证配置。调度器侧使用 `filter_scheduler` 驱动时，会先向 Placement 拉取满足条件的候选主机及其资源提供者标识，再在本地执行 Nova 过滤器，因此 Placement 的候选列表与最终选中的主机并不总是一一对应，这一差异在排查“候选存在却调度失败”时尤其重要。

除了库存与分配，Nova 还会周期性地把计算节点状态、主机聚合与实例的分配关系同步到 Placement，并在启动、迁移与删除等关键动作后主动更新分配。若某一轮上报因 Placement 暂时不可用而失败，计算节点会在后续周期重试；这也是为什么修复服务异常后通常只需重启计算服务并稍作等待，库存就会自动恢复，而不需要手工在 Placement 中插入库存记录。理解这种“以 Nova 为源、以 Placement 为账”的单向同步关系，有助于避免在两侧同时手工修改造成数据冲突，也提示管理员在修改 `nova.conf` 的超分比例或磁盘配置后，必须让计算节点重新上报，账本才会反映新的容量口径。

```text
 nova-api ──RPC──► nova-scheduler
                     │ ① 把 flavor + 镜像要求换算为资源需求：
                     │    resources=VCPU:2,MEMORY_MB:2048,DISK_GB:20
                     │ ② GET /allocation_candidates?resources=...&required=...&limit=...
                     ▼
                 Placement :8778
                     │ 读取 resource_providers / inventories / traits / aggregates
                     │ 返回 allocation_requests（候选提供者组合）+ provider_summaries
                     ▼
                 nova-scheduler
                     │ ③ Nova 侧过滤：ComputeFilter、ImagePropertiesFilter、
                     │    ServerGroup 亲和/反亲和、PCI、NUMA 等
                     │ ④ 加权排序，选出一个 allocation_request
                     │ ⑤ PUT /allocations/{instance_uuid}
                     │    body 含 project_id、user_id、consumer_generation（若存在）、
                     │    allocations: {rp_uuid: {VCPU: 2, MEMORY_MB: 2048, DISK_GB: 20}}
                     ▼
                 Placement（校验 generation → 写入 → 递增 generation）
                     │ ⑥ 成功后调度器把目标主机返回给调用方，失败（409）则重试
                     ▼
                 nova-conductor ──► nova-compute（目标主机）
                     │ ⑦ 实例创建失败或实例删除时：DELETE /allocations/{consumer_uuid}
                     ▼
                 Placement（释放容量）
```

图 10-1 Nova 调度器与 Placement 的交互流程

候选查询的参数反映了调度需求的结构。`resources` 是必须满足的资源总量，以“资源类:数量”的形式重复出现；`required` 是必须同时具备的特征集合，常用于匹配镜像属性或 flavor 扩展规格；`forbidden` 是禁止具备的特征集合；`member_of` 用于限定候选必须属于某个聚合（例如某个可用区或主机聚合）；`limit` 限制返回候选的数量，避免在高并发下返回过大的响应。Placement 返回的 `allocation_requests` 中，每个请求描述了一组提供者及其需要分配的数量，对于单层模型就是一台主机；`provider_summaries` 则给出每个候选提供者的容量摘要，供调度器做进一步判断与展示。

调度器在拿到候选后执行 Nova 侧的过滤，这一点已在第九章说明。需要再次强调的是分工：容量相关的判断（是否有足够的 vCPU、内存、磁盘）由 Placement 的候选查询承担，Nova 的过滤器不再重复计算这些数字，而是关注可用性、镜像属性对应的特征、亲和性与特殊硬件等约束。因此，当调度失败时，判断问题出在哪一侧的方法很直接：如果 `openstack allocation candidate list` 本身返回空，问题在 Placement 侧的容量或约束；如果候选非空但 Nova 仍然报 `NoValidHost`，问题在 Nova 侧的过滤器，应查看 `nova-scheduler.log` 的过滤统计。

调度器写入分配的请求中，消费者是实例的 UUID，`project_id` 与 `user_id` 来自实例归属，因此从分配记录上就能追溯“哪个项目的哪台实例占用了哪台主机的多少资源”。在 Nova 一侧，计算节点的数据库记录中的 UUID 与 Placement 中资源提供者的 UUID 是同一个值，这使得从 `openstack hypervisor list` 到 `openstack resource provider show` 可以无缝对应；如果两者不一致（例如重装过计算节点后重新注册），就会出现“库存存在但没有主机使用它”或“主机存在但库存为空”的异常，这类问题通常通过重新执行主机发现与等待资源上报解决。

在持久化与修复层面，Nova 提供了若干管理命令用于对齐账本。`nova-manage placement heal_allocations` 用于为缺失分配的实例补建分配，适用于从旧版本升级或数据库修复后的场景；`nova-manage placement sync_aggregates` 用于把 Nova 的主机聚合同步到 Placement 的聚合，使基于聚合的候选约束能够生效；`nova-manage placement audit` 则用于审计分配与实例记录的对应关系，发现孤儿分配或消费者缺失。这些命令属于修复工具而非日常操作，执行前应备份数据库并确认当前没有正在进行的调度。

## 10.6 配额与容量：两层约束的分工

初学者最容易混淆的一对概念是“配额”与“容量”。两者都会导致实例创建失败，但失败原因、检查位置、修复手段完全不同。配额（Quota）是项目级的逻辑上限，由 Nova、Neutron 等服务在各自的数据库中维护，在 API 层检查；容量（Capacity）是主机级的物理账面，由 Placement 维护，在调度层检查。配额回答“这个项目被允许用多少”，容量回答“整个平台现在还能给出多少”。

| 维度 | 项目配额（Quota） | 主机容量（Capacity） |
|---|---|---|
| 管理对象 | 项目（Project） | 资源提供者（计算节点） |
| 维护者 | Nova、Neutron、Cinder 等各自维护 | Placement 统一维护 |
| 检查时机 | API 层受理请求时 | 调度层查询候选与占用时 |
| 典型限制项 | 实例数、vCPU 数、内存、浮动 IP、网络、端口 | vCPU、内存、磁盘及扩展资源类的库存 |
| 超限时的返回 | 403 Forbidden，错误信息含 quota 或 exceeded | 503 Service Unavailable，错误信息含 NoValidHost |
| 典型修复 | `openstack quota set` 调整项目配额 | 释放资源、调整超分比例、扩容主机、修正孤儿分配 |
| 本项目查询入口 | `/api/iaas/quotas?project=mm-2`、`openstack quota show` | `/api/iaas/stats`、Placement 命令 |

表 10-3 项目配额与主机容量的对比

Nova 的配额检查发生在 API 层，检查的维度包括实例数量、vCPU 总数、内存总量、密钥对、安全组与安全组规则等；Neutron 的配额检查发生在网络 API 层，维度包括网络、子网、路由、浮动 IP、端口、安全组与规则。两类配额都以项目为单位配置，管理员可以通过 `openstack quota set` 为某个项目单独设定上限，也可以在配置文件中修改默认值。配额的作用是防止单一项目耗尽平台资源，它与超分比例配合使用：超分决定了平台“账面上有多少可分配资源”，配额决定了“单个项目最多能拿多少”。

Nova 的默认配额定义在 `nova.conf` 的 `[quota]` 段中，常见项包括 `instances`（默认 10）、`cores`（默认 20）、`ram`（默认 51200 MB）、`key_pairs`（默认 100）以及注入文件、元数据等条目；Neutron 的默认配额则定义在 `neutron.conf` 的 `[quotas]` 段中，涵盖网络、子网、端口、路由与浮动 IP。默认值对所有未单独设置的项目生效，而 `openstack quota set` 写入的是某个项目的个体配额，优先于默认值。因此在规划多项目共享的私有云时，应做到“默认值保守、个别项目按需提升”：先给出能防止误用的基线，再为经过了容量审批的项目单独放开，例如为测试项目 `mm-2` 提高 vCPU 与内存上限，同时保持浮动 IP 数量受控，因为浮动 IP 是公共地址池中的稀缺资源。

CloudOps 云管平台的配额页把两类信息聚合在一个视图中。`os_client.quotas()` 方法分别调用 Neutron 的 `/quotas/{project_id}` 与 Nova 的 `/limits` 接口，前者返回该项目的网络类配额，后者返回 Nova 的绝对限额与已用量；接口 `/api/iaas/quotas?project=mm-2` 把结果返回给前端，前端按“计算（Nova）配额”与“网络（Neutron）配额”两组字段展示。需要注意的是，`/limits` 返回的是“绝对限额”视图：字段名以 `maxTotal` 开头的表示上限，以 `total` 开头并带 `Used` 后缀的表示已用量，二者相减即为该项目的剩余配额。这套视图只反映项目配额，不反映主机容量；要回答“平台还能不能再放一台机器”，需要查看 Placement 的库存与用量，或查看 `/api/iaas/stats` 返回的虚拟化平台统计。

```python
# platform/backend/os_client.py 中的 quotas()（节选，注释为笔者所加）
def quotas(self, project=None):
    c = self._auth(project)
    pid = c["project_id"]
    out = {}
    try:
        d = self._call("network", "/quotas/%s" % pid, project=project)
        q = d.get("quota", {})
        out["neutron"] = {k: q.get(k) for k in ("network", "subnet", "router", "floatingip",
                                                 "port", "security_group", "security_group_rule")}
    except HttpError:
        out["neutron"] = {}
    try:
        d = self._call("compute", "/limits", project=project)
        lim = d.get("limits", {}).get("absolute", {})
        out["nova"] = {k: lim.get(k) for k in ("maxTotalCores", "maxTotalRAMSize", "maxTotalInstances",
                                                "maxTotalFloatingIps", "totalCoresUsed", "totalRAMUsed",
                                                "totalInstancesUsed", "totalFloatingIpsUsed")}
    except HttpError:
        out["nova"] = {}
    return out
```

这段实现有两个值得借鉴的设计：一是两类配额分别捕获异常，某一类接口失败时另一类仍然返回，避免单点故障导致整个配额页不可用；二是只挑选并返回与配额展示相关的字段，而不是把原始响应整包透传，既减少了响应体积，也稳定了前端的数据契约。其局限也很明显：`/limits` 中的 `maxTotalFloatingIps` 等字段在新版 Nova 中已逐步弱化，浮动 IP 的真实配额以 Neutron 为准，前端展示时应以网络配额组为主、计算配额组为辅。

```bash
# 配额与限额的查看方式
openstack quota show mm-2                 # 项目配额（需要管理员权限）
openstack quota show mm-2 -f json | head -40
openstack limits show --absolute 2>/dev/null || true   # 若版本支持，查看当前令牌的绝对限额
openstack hypervisor stats show           # 物理口径的虚拟化平台统计
openstack hypervisor list                 # 计算节点清单
```

## 10.7 容量评估方法与实践

容量评估的目标是回答三个问题：平台当前还能承载多少台指定规格的实例、已经承诺出去的资源与物理资源之间的差距有多大、下一次扩容或调整比例的触发条件是什么。在 Placement 时代，这三个问题都可以通过账面数据直接计算：可承诺容量等于库存的 `total` 乘以 `allocation_ratio`（再按 `min_unit`、`max_unit`、`step_size` 校验单次分配是否合法），已用量等于该提供者上所有分配记录在该资源类上的总和，剩余可分配量等于可承诺容量减去已用量；把这个剩余量按 flavor 的需求分别除以 vCPU、内存与磁盘，取三个维度的最小值，就是还能创建的实例数量上限。

需要注意两个口径的区别。Placement 的口径是“承诺口径”，反映了超分之后的可分配容量，是调度真正使用的口径；Nova 的 `/os-hypervisors/statistics` 与 `openstack hypervisor stats show` 返回的是“物理口径”，其中的 `vcpus`、`memory_mb`、`local_gb` 是主机的物理总量，`vcpus_used`、`memory_mb_used`、`local_gb_used` 是按 flavor 汇总的已占用，`running_vms` 是运行中的实例数，这些数字不乘超分比例，适合用来观察物理资源的真实压力与超分程度。CloudOps 的 `/api/iaas/stats` 接口直接返回 `/os-hypervisors/statistics` 的结果，用于概览展示；要做“还能放几台”的判断，则应当以 Placement 为准。

| 资源类 | 可承诺容量（账面） | 已分配（三台节点加测试实例） | 剩余可分配 | 还能放几台 `k8s.node` |
|---|---|---|---|---|
| VCPU | 4 × 4.0 = 16 vCPU | 3 × 2 + 1 = 7 vCPU | 9 vCPU | 按 CPU 可放 4 台 |
| MEMORY_MB | 约 14.5 GB × 1.5 ≈ 21.7 GB | 3 × 2048 MB + 512 MB ≈ 6.5 GB | 约 15 GB | 按内存可放 7 台 |
| DISK_GB | 29 × 3.0 = 87 GB | 3 × 20 + 1 = 61 GB | 26 GB | 按磁盘可放 1 台 |
| 综合 | 三维度取最小 | — | — | 约 1 台（实际以 Placement 上报为准） |

表 10-4 本项目容量测算示例

表 10-4 的数字是按本章的账面口径推算的示例，实际值受主机内存预留、磁盘实际可用空间、临时磁盘与交换分区、以及 Placement 上报时点的影响，应以 `openstack resource provider inventory list` 与 `usage show` 的输出为准。这个测算揭示了一个重要的工程事实：在本项目中，限制实例数量的第一瓶颈是磁盘而不是 CPU，因为每个节点需要 20 GB 根盘，而物理磁盘的账面容量决定了最多只能放四台左右。理解瓶颈在哪里，扩容与优化才有方向：若需要更多节点，可以增大数据盘并调整 `disk_allocation_ratio`，或者为 flavor 减小根盘需求并配合精简镜像，而不是盲目调大 CPU 超分比例。

容量评估应当形成周期性习惯。可行的做法是每周采集一次 Placement 的库存、用量与各 flavor 的实例数量，计算各资源类的承诺率（已分配除以可承诺容量），当任一维度的承诺率超过预设阈值（例如 70% 至 80%）时触发扩容评估；同时对比物理口径的 CPU、内存与磁盘使用率，若物理使用率长期接近饱和而承诺率尚有余量，说明超分假设正在被打破，需要重新审视比例设置。这一方法把“拍脑袋扩容”变成了有数据支撑的决策，也为后续章节的监控告警（例如基于 openstack-exporter 与 node_exporter 的容量类告警）提供了指标设计思路。需要说明的是，本项目当前的监控以服务状态与主机资源为主，Placement 层面的容量指标并未单独采集，容量评估目前依赖命令行与 API 查询，若要长期运行，建议将 Placement 的库存与用量纳入常规监控（属于扩展建议）。

## 10.8 常见 allocation 故障与修复

与 Placement 相关的故障大多表现为实例创建失败（`NoValidHost`）或容量账目异常（显示已满但实际空闲、或已空闲但仍被占用）。这两类现象的排查路径不同：前者要确认“需求与库存是否匹配”，后者要确认“分配记录与实例是否一致”。

第一类问题中最常见的是库存未上报或上报为零。计算节点首次加入或重装后，需要 nova-compute 正常启动并把库存写入 Placement；如果 Placement 服务不可用、计算节点的 `[placement]` 认证配置错误、或者数据库未同步，库存就为空，调度候选中没有可用主机。排查顺序是：确认 `placement` 服务健康（`openstack resource provider list` 有输出），确认计算节点的资源提供者存在，确认其库存不为零，再确认候选查询的结果。若资源提供者缺失，应检查计算节点的日志中是否有向 Placement 上报失败的错误，修复后重启 `openstack-nova-compute` 等待下一轮上报。

第二类常见问题是超分比例未生效。修改 `nova.conf` 中的 `cpu_allocation_ratio` 或 `disk_allocation_ratio` 后，必须重启 `openstack-nova-compute` 让新的比例上报，并重启 `openstack-nova-scheduler` 使缓存刷新；本项目在执行三台节点的创建脚本时，正是先写入配置、再重启 compute 与 scheduler、等待十余秒后才继续创建实例。如果忘记重启，或者只重启了 scheduler 而没重启 compute，Placement 中的比例仍然是旧值，候选查询仍会因容量不足返回空。判断方法是直接查看库存中的 `allocation_ratio` 字段，与配置文件中的值逐一比对。

第三类问题是孤儿分配。实例在调度成功后如果创建阶段失败、或者删除过程中途被强制中断，可能出现实例已不存在但 Placement 中仍保留其分配记录的情况，表现为库存显示已满而实际上没有实例占用。排查方法是把 Placement 中的消费者列表与 Nova 的实例列表进行比对：`openstack resource provider allocation show <RP_ID>` 列出所有消费者，逐个核对是否有对应的实例；对确认无实例的消费者，可以用 `DELETE /allocations/{consumer_uuid}` 删除其分配，或者运行 `nova-manage placement heal_allocations --verbose` 让 Nova 依据实例记录重建分配，再删除多余项。执行修复前应确认没有正在进行的调度与创建任务，避免与并发写入冲突。

第四类问题是并发写入冲突与 API 异常。409 冲突通常不需要修复，重试即可；但若 Placement 的 httpd 承载进程异常（例如 httpd 被重新加载配置或内存不足），调度会因无法查询候选而失败，此时应检查 `systemctl status httpd`、Placement 的 WSGI 配置与 `/var/log/placement/` 下的日志，并在数据库升级后执行 `placement-manage db sync`。Nova 侧的 `nova-manage placement audit` 可以辅助发现分配与实例记录不匹配的情况，`placement-status upgrade check` 用于在升级后检查服务状态。

如果只顾排查 Placement 而忽略 Nova 侧的过滤器，就会在“候选存在却仍然失败”的现象上绕圈子，因此正确的方法是分层定位而不是只盯着一处日志。

在实际运维中，还应养成保留现场的习惯：出现 `NoValidHost` 时，第一时间记录请求的 flavor 规格、项目与用户、发生时间，并保存 `nova-scheduler.log` 与 `nova-compute.log` 中对应时间窗的片段，再抓取 Placement 的库存与用量快照。原因是库存与分配是动态变化的，事后再查询往往已经因其他实例的创建、删除或宿主机重启而失真，只有把“失败瞬间”的账目与日志固定下来，才能判断究竟是容量真的不足、比例尚未生效，还是某个过滤器排除了唯一可用的主机。对于反复出现且难以复现的问题，可以临时提高 Nova 与 Placement 的日志级别为 `DEBUG`，复现后立即恢复，避免长期开启影响磁盘与性能。

| 现象 | 可能原因 | 排查与修复 |
|---|---|---|
| 调度返回 `NoValidHost`，候选查询为空 | 库存为零、资源提供者缺失、超分比例未生效、用量已满 | 依次检查 `resource provider list`、`inventory list`、`usage show`；重启 compute 与 scheduler |
| 候选非空，但 Nova 仍报 `NoValidHost` | Nova 侧过滤器拒绝（计算服务 down、镜像特征不满足、亲和性冲突） | 查看 `nova-scheduler.log` 过滤统计；`openstack compute service list` |
| 库存显示已满，实际无对应实例 | 孤儿分配、实例删除中断 | 比对消费者与实例列表，删除多余分配或执行 `heal_allocations` |
| 调度或分配写入返回 409 | 并发请求导致 generation 变化 | 属于正常冲突，客户端重试；频繁出现时分析并发与重试逻辑 |
| Placement 接口连接失败或 5xx | httpd 异常、数据库连接失败、未执行数据库升级 | 检查 `httpd` 状态与 8778 端口；`placement-manage db sync`；`placement-status upgrade check` |
| 实例创建报配额错误 403 | 项目配额不足，与 Placement 无关 | `openstack quota show <项目>`，必要时 `openstack quota set` 调整 |
| 迁移后目标主机无容量或源主机容量未释放 | 迁移中断、分配未正确转移 | 核对两端的 `resource provider allocation show`，必要时清理残留分配 |
| 重装计算节点后出现重复资源提供者 | 旧提供者未清理，新提供者重新注册 | 确认无实例占用后清理旧提供者的库存与分配，再重启 compute 重新上报 |

表 10-5 Placement 与 allocation 相关常见故障

```bash
# 定位一次 NoValidHost 的标准动作
source /root/admin-openrc
openstack compute service list                       # 1. 计算服务是否 up/enabled
openstack resource provider list                     # 2. 资源提供者是否存在
openstack resource provider inventory list <RP_ID>   # 3. 库存口径与 allocation_ratio
openstack resource provider usage show <RP_ID>       # 4. 已分配多少
openstack allocation candidate list \
  --resource VCPU=2 --resource MEMORY_MB=2048 --resource DISK_GB=20   # 5. 模拟调度查询
grep -i "no valid host\|filter" /var/log/nova/nova-scheduler.log | tail -20
```

## 本章小结

本章从 Placement 的引入背景出发，说明了它作为“资源账本”的定位：它不负责选主机，而是统一记录资源提供者的库存与消费者的分配，使容量成为可查询、可审计、可并发控制的事实。在模型部分，逐一解析了资源提供者、资源类、库存、分配与特征五个概念及对应的 API 路径，说明了嵌套提供者与 generation 字段的作用。在库存与超分部分，解释了 total、reserved、min_unit、max_unit、step_size、allocation_ratio 六个字段的语义，指出可承诺容量等于 total 乘以 allocation_ratio、超分比例由 Nova 配置上报并在重启后生效，并结合本项目 4 vCPU、15 GB 内存、约 29 GB 可记账磁盘的主机，给出了 CPU 4.0 倍、磁盘 3.0 倍超分使三台 `k8s.node` 实例得以放置的计算过程。在分配部分，说明了消费者标识、项目与用户字段、整体替换与批量提交两种写入语义、删除与释放的时机，以及 409 冲突背后的乐观并发控制。在协作部分，以图 10-1 串联了需求换算、候选查询、Nova 过滤、占用写入、失败回滚的完整流程，并介绍了 `heal_allocations`、`sync_aggregates`、`audit` 等修复工具。在配额与容量部分，用表 10-3 对比了两类约束的管理对象、检查时机、错误码与修复手段，并解读了 CloudOps 的配额聚合实现。最后，本章给出了可操作的容量评估方法、基于表 10-4 的本项目测算示例，以及围绕库存为零、超分未生效、孤儿分配、并发冲突、服务异常与配额不足六类问题的排查与修复方案。

## 思考与实践

1. 某主机库存为 `VCPU total=4, allocation_ratio=2.0`，已分配 6 vCPU；若把比例调整为 4.0 而不重启任何服务，调度器看到的可承诺容量是多少？要让它生效需要重启哪些服务，为什么？
2. 解释为什么资源提供者、库存与分配都需要 generation 字段。假设去掉这一字段，两个并发的调度请求同时争抢最后 1 vCPU 会出现什么后果？请描述一种在客户端侧应对 409 的重试策略。
3. 某项目报告“配额显示还有 10 个实例的名额，但创建实例始终报 NoValidHost”。请分别从项目配额与主机容量两个角度列出排查步骤，并说明如何用表 10-4 的方法计算当前剩余容量。
4. 实践：在本项目主机上执行 `openstack resource provider list`、`inventory list` 与 `usage show`，记录 CPU、内存、磁盘三项库存的总量、比例与已用量，并据此计算还能创建多少台 `m1.tiny` 实例；再执行 `openstack allocation candidate list --resource VCPU=1 --resource MEMORY_MB=512 --resource DISK_GB=1` 验证你的计算。
5. 实践：阅读 `scripts/deploy-k8s-openstack.sh` 中准备 flavor 与调整超分比例的步骤，说明脚本为什么在写入配置后要同时重启 `openstack-nova-compute` 与 `openstack-nova-scheduler`，并分析若只重启其中一个会在 Placement 中观察到什么现象。

