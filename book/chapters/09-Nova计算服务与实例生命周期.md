# 第 9 章 Nova 计算服务与实例生命周期

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

计算是云平台最核心的资源，也是控制面链路最长的操作。用户在页面上点击“创建虚拟机”之后，请求要经过认证、策略检查、配额检查、调度选主机、资源占用、网络端口绑定、镜像下载、磁盘准备、元数据注入与虚拟化启动等十余个环节，任何一个环节出错都会以“实例卡在 BUILD”或“实例进入 ERROR”的形式呈现给用户。Nova（OpenStack Compute）就是编排这条链路的服务：它由 api、conductor、scheduler、compute 与 novncproxy 等多个进程组成，通过消息队列与数据库协作，把用户的意图转化为 libvirt 与 QEMU 上真实运行的虚拟机。

本章以本项目部署的 Nova 27.3.0（Antelope）为样本，先拆解各组件的职责与引入原因，再分析 nova-api 的请求入口、微版本与数据库分工；随后以图 9-1 的时序为主线完整讲解实例创建流程，逐一剖析 flavor、keypair 与安全组的作用，以及调度器如何借助 Placement 完成选主机与资源占用；接着深入计算节点，说明 libvirt 驱动的配置项、QEMU 软件模拟与 KVM 硬件加速的差异、实例目录结构，以及实例状态机的状态划分与生命周期操作；最后介绍冷迁移与热迁移的基本概念，并结合本项目日志给出分阶段排障的方法。

**学习目标：**

1. 理解 nova-api、nova-conductor、nova-scheduler、nova-compute 与 nova-novncproxy 的职责边界及引入背景。
2. 掌握实例创建请求在各组件之间的完整流转路径，能够对应到 `task_state` 与日志。
3. 理解 flavor、keypair、security group 的数据归属与作用机制，掌握本项目中的实际配置。
4. 理解调度器的过滤与权重思路，以及资源超分比例对调度结果的影响。
5. 理解 libvirt 驱动、`virt_type` 与 `images_type` 的配置含义，能够描述实例磁盘与目录布局。
6. 掌握实例状态机的状态划分、常见生命周期操作以及冷迁移与热迁移的概念差异。
7. 能够按阶段定位实例创建失败的原因，并给出修复建议。

**关键词：** Nova；nova-api；nova-conductor；nova-scheduler；nova-compute；libvirt；flavor；keypair；安全组；状态机；迁移

## 9.1 Nova 的职责与组件分解

Nova 是 OpenStack 的计算服务，承担虚拟机（在 Nova 术语中称为实例，Instance 或 Server）的全生命周期管理：创建、启动、停止、重启、暂停、调整规格、重建、快照、迁移与删除。它不直接实现虚拟化，而是通过虚拟化驱动（Virt Driver）调用底层虚拟化技术，本项目使用的是 libvirt 驱动，由 libvirt 管理 QEMU 进程；它也不直接实现网络与存储，而是调用 Neutron 创建端口、调用 Glance 获取镜像、在部署了 Cinder 时调用 Cinder 挂载卷。

Nova 由多个进程组成，各进程通过消息队列与数据库协作。理解“为什么需要这么多进程”，比记住进程名更重要。

nova-api 是唯一的对外 HTTP 入口，监听 8774 端口的 `/v2.1` 路径，并在同一进程中通过 `enabled_apis = osapi_compute,metadata` 提供 8775 端口的元数据服务。它负责解析请求、校验令牌、执行策略检查、检查项目配额，把实例创建等耗时请求写入 `nova_api` 数据库后投递 RPC，随后立即返回 202 表示“已受理”。nova-api 不执行任何虚拟化操作，也不直接操作用户的实例状态表。

nova-conductor 是 Nova 架构中一个看似冗余、实则关键的组件。它充当 api 与 compute 之间、以及 compute 与数据库之间的代理：compute 进程不持有数据库凭据、不直接连接数据库，它对实例状态的读写都通过 RPC 请求 conductor 完成。引入 conductor 有三重动机：第一是安全隔离，计算节点被攻破时攻击者拿不到控制面数据库凭据；第二是对象版本兼容，在多版本滚动升级期间，API 与 compute 可能运行不同版本的 Nova，由 conductor 在中间做对象版本转换，减少升级窗口期的兼容问题；第三是跨 Cell 协调，conductor 知道实例属于哪个 cell，能够把请求路由到正确的数据库与消息队列。

nova-scheduler 负责“选主机”。它接收来自 api 或 conductor 的调度请求，携带实例规格、镜像属性、可用区与亲和性等约束，先向 Placement 查询满足资源需求的候选主机，再结合 Nova 侧的过滤器与权重做出选择，最后把资源占用写入 Placement，并把选中的主机返回给调用方。调度器本身不直接操作虚拟化，也不写入实例明细。

nova-compute 运行在计算节点上，是真正执行虚拟化操作的进程。它通过 RPC 消费任务，调用虚拟化驱动完成实例的创建、启动、停止、删除，调用网络 API 完成端口绑定，调用镜像服务获取镜像，并把执行结果与实例状态回写。值得一提的是，nova-compute 不主动从数据库拉取任务，而是被动消费队列；每次任务完成后，它会周期性地向数据库上报自身状态与实例状态，这一“被动执行加周期上报”的设计让计算节点在短暂失联后能够自行恢复一致。

服务状态与心跳是理解这一上报机制的入口。nova-compute、nova-scheduler 与 nova-conductor 都会周期性地把自身状态写入数据库，`openstack compute service list` 中的 `State` 列反映服务是否处于启用状态，`Status` 列反映心跳是否在有效期内，`Zone` 与 `Host` 列标识所属可用区与主机。当 compute 进程异常退出或与消息队列断连时，其心跳停止更新，`Status` 会在一段时间后变为 `down`，此时调度器的 `ComputeFilter` 会把该主机过滤掉，新的实例不会再被放上去；但已经运行的实例并不会因此被停止，它们仍由 QEMU 进程继续运行，这也是为什么“计算服务 down”不等于“云主机挂了”。管理员可以手工 `openstack compute service set --disable <host> nova-compute` 把主机标记为禁用，使调度器停止向它分配新实例，同时保留已有实例运行，这是硬件维护前的标准动作。

nova-novncproxy 提供控制台代理，监听 6080 端口。它把虚拟机 VNC 服务端的原始 VNC 协议转换为 WebSocket，使浏览器可以通过 noVNC 访问实例画面。由于 NTP 时钟、控制台密码等机制，控制台地址通常带有有效期，本项目 CloudOps 的 `vnc_console()` 在每次打开控制台时实时获取地址，并在获取失败时给出“请确认实例已启动，且 nova-novncproxy 服务正常”的提示。

| 组件 | 本项目单元 | 端口 | 核心职责 | 是否直接访问数据库 |
|---|---|---|---|---|
| nova-api | `openstack-nova-api` | 8774、8775 | 请求入口、鉴权、策略、配额检查、投递 RPC | 是（`nova_api` 库与全局视图） |
| nova-conductor | `openstack-nova-conductor` | 无 | 代理数据库访问、协调对象版本、跨 cell 路由 | 是（cell 库） |
| nova-scheduler | `openstack-nova-scheduler` | 无 | 过滤与加权选主机、向 Placement 申请资源 | 否（通过 conductor 与 Placement） |
| nova-compute | `openstack-nova-compute` | 无 | 调用 libvirt 与各服务 API 执行实例操作 | 否（经 conductor） |
| nova-novncproxy | `openstack-nova-novncproxy` | 6080 | VNC 转 WebSocket 的控制台代理 | 否 |
| libvirtd | `libvirtd` | 本地 unix socket | 管理 QEMU 进程与虚拟设备 | 否 |

表 9-1 Nova 组件职责与本项目部署形态

## 9.2 nova-api 的请求入口、微版本与数据库分工

nova-api 基于 WSGI 实现，请求处理管线由 Paste 配置与中间件组成：最外层是 Keystone 认证中间件，校验 `X-Auth-Token` 并把身份信息注入请求环境；随后是策略中间件，依据策略文件与请求上下文决定是否允许；再往后进入各资源的控制器，由控制器完成参数校验、配额检查与业务处理。理解这条管线，可以解释两个常见现象：一是令牌无效时请求在进入控制器之前就被拒绝，返回 401 且日志中看不到业务逻辑；二是角色不足时请求被策略层拒绝，返回 403，与资源是否存在无关。

Nova API 的 URL 带有项目 ID：`/v2.1/{project_id}/servers`。对于普通用户，URL 中的项目 ID 必须与令牌作用域中的项目一致，否则会被拒绝；对于拥有管理员角色的用户，可以访问其他项目的资源，也可以使用 `all_tenants` 查询参数一次性列出所有项目的实例。CloudOps 的 `servers()` 方法正是以管理员凭据访问 `/servers/detail?all_tenants=1`，再结合项目 ID 与项目名的映射关系，向页面输出带项目归属的实例列表；如果凭据不具备管理员角色，这一请求会因权限不足而失败，页面会提示认证或权限错误。

微版本（Microversion）是 Nova API 的另一个重要机制。服务端把接口版本从 2.1 起按“微版本号”递增发布，客户端在请求头 `X-OpenStack-Nova-API-Version` 中声明自己期望的版本，服务端按该版本返回字段与行为，从而实现“小步演进、向后兼容”。例如早期获取远程控制台的动作为 `os-getVNCConsole`，较新的接口为 `remote-consoles`，CloudOps 的 `vnc_console()` 先尝试旧动作，在收到 400 或 409 时回退到新接口，正是为了同时兼容不同版本的服务端。命令行中可以通过 `--os-compute-api-version` 指定版本，调试接口差异时非常有用。

数据库方面，Nova 使用三个库：`nova_api` 保存 API 层与全局索引数据，包括实例到 cell 的映射表 `instance_mappings`、调度请求规格表 `request_specs` 与主机映射表 `host_mappings`；`nova` 保存 cell1 中的实例明细、服务心跳、计算节点、配额、flavor、密钥对与安全组；`nova_cell0` 用于接收调度失败的实例映射。nova-api 在实例创建时首先向 `nova_api` 写入映射与规格，再由调度器选出目标 cell 与主机；实例明细则写入目标 cell 的数据库。这一分工解释了为什么在 `nova` 库中查不到刚失败实例的记录——它可能在 `nova_cell0`，也可能只存在于 `nova_api` 的映射表里。

```json
POST /v2.1/{project_id}/servers
X-Auth-Token: <TOKEN>
Content-Type: application/json

{
  "server": {
    "name": "test-vm",
    "imageRef": "<IMAGE_ID>",
    "flavorRef": "1",
    "networks": [{ "uuid": "<NETWORK_ID>" }],
    "key_name": "mykey",
    "security_groups": [{ "name": "default" }]
  }
}

# 成功受理的响应为 202，响应体中的 server 带有 id、名称与 adminPass，
# 此时实例尚未运行；客户端需要轮询 GET /v2.1/{project_id}/servers/{id}
# 直到 status 变为 ACTIVE 或 ERROR。
```

## 9.3 实例创建的完整流程

把 9.1 与 9.2 的内容串起来，就得到实例创建的完整链路。下图以“提交创建请求”为起点，以“实例进入 ACTIVE”为终点，标出了每一步的执行主体、关键动作与状态变化。

```text
 ① 客户端 → nova-api         POST /v2.1/{project_id}/servers
 ② nova-api 校验             令牌 / 策略 / keypair / image / flavor / network
 ③ nova-api 配额检查         实例数、vCPU、内存（按项目）
 ④ nova-api 写 nova_api 库   instance_mappings、request_specs
                             实例状态：vm_state=building, task_state=scheduling
 ⑤ nova-api ──RPC cast──► nova-scheduler
 ⑥ scheduler → Placement     GET /allocation_candidates?resources=VCPU:1,MEMORY_MB:512,DISK_GB:1
 ⑦ scheduler 过滤与加权       ComputeFilter / ImagePropertiesFilter / 亲和性等
 ⑧ scheduler → Placement     PUT /allocations/{instance_uuid}（占用资源）
 ⑨ scheduler ──RPC──► nova-conductor ──► nova-compute（目标主机）
                             实例状态：task_state=spawning
 ⑩ compute → Neutron         创建 port、更新 binding:host_id 与 vif_type
 ⑪ compute → Glance          下载镜像到 instances/_base/
 ⑫ compute 准备磁盘          创建 qcow2 覆盖层、注入 keypair / user-data / config-drive
 ⑬ compute → libvirt         定义域并启动，QEMU 进程运行
 ⑭ compute 回写状态          vm_state=active, task_state=None, power_state=Running
 ⑮ Neutron agent 异步收敛     OVS 流表、DHCP 固定 IP、metadata 代理
```

图 9-1 实例创建流程与各阶段的执行主体

第一步到第三步发生在 nova-api 内部。请求体中的每一项引用都要做归属与状态校验：密钥对必须属于当前项目，镜像必须处于 `active` 状态且对当前项目可见，flavor 必须存在，网络必须属于当前项目或被共享；随后检查项目配额，包括实例总数、vCPU 总数与内存总量。配额检查通过后，nova-api 在 `nova_api` 库中登记实例映射与请求规格，并把实例初始状态写为 `vm_state=building`、`task_state=scheduling`，然后通过 RPC cast 投递给调度器并返回 202。

第四步到第七步是调度阶段。调度器把规格换算为 Placement 的资源类与数量，向 Placement 请求分配候选，返回结果中每个候选都对应一个计算节点的资源提供者与可用容量；调度器再在 Nova 侧按过滤器逐项筛选：计算服务是否处于 up 且 enabled、镜像属性对应的 trait 是否满足、是否违反服务器组亲和或反亲和规则等；通过过滤的候选按权重排序，排在最前的成为目标主机。若没有任何候选通过，调度器会在重试若干次后抛出 `NoValidHost`，实例被置为 ERROR 并记录到 `nova_cell0`。

第八步到第九步是资源占用与任务下发。调度器向 Placement 写入以实例 UUID 为消费者、以目标资源提供者为对象的分配记录，把 vCPU、内存与磁盘的占用正式登记，使并发请求能够看到这部分容量已被占用；随后通过 conductor 把创建任务连同实例规格、块设备映射、网络信息一起下发给目标计算节点，实例状态转为 `task_state=spawning`。conductor 在此过程中承担了“对象版本适配 + 数据库协调”的角色，它可能还需要查询 cell 数据库补全实例的持久化字段。

第十步到第十三步是计算节点执行阶段，也是耗时最长、最容易失败的阶段。nova-compute 首先向 Neutron 为实例创建端口并更新端口绑定信息，使网络侧知道这个端口属于哪台主机、使用哪种 VIF 类型；接着向 Glance 下载镜像，若 `_base` 中已存在同一镜像的基础文件则可直接复用；随后准备实例磁盘，在 qcow2 模式下创建以基础镜像为后端的覆盖层，并把密钥对公钥、user-data 或配置盘数据注入实例；最后通过 libvirt 定义域并启动，QEMU 进程开始运行并引导系统。启动完成后，compute 把实例状态回写为 `vm_state=active`、`task_state=None`，并上报电源状态为运行。

第十四步是网络侧的异步收敛。compute 创建端口后，Neutron 的 agent 会异步完成 OVS 流表下发、DHCP 地址分配与元数据代理配置，因此即使实例已经 ACTIVE，网络也可能在数秒后才完全可用；在 QEMU 软件模拟的慢速环境中，这一延迟更明显。若实例进入 ACTIVE 但网络不通，应当检查 Neutron agent 日志、路由器命名空间中的 NAT 规则与 OVS 流表，而不是继续在 Nova 侧寻找原因。

| 阶段 | 执行主体 | 关键动作 | 实例状态变化 | 失败时的典型去向 |
|---|---|---|---|---|
| 受理与校验 | nova-api | 令牌、策略、引用校验、配额检查 | building / scheduling | 4xx 直接返回，不创建实例 |
| 调度 | nova-scheduler 与 Placement | 取候选、过滤、占用资源 | building / scheduling | `NoValidHost`，实例进入 `nova_cell0` 并置 ERROR |
| 下发 | nova-conductor | 组装任务、写 cell 库 | building / spawning | compute 队列积压，实例长期停在 BUILD |
| 网络 | nova-compute 与 Neutron | 创建 port、绑定 VIF | building / networking | 端口冲突或配额不足，compute 日志报错 |
| 镜像与磁盘 | nova-compute 与 Glance | 下载镜像、创建覆盖层、注入数据 | building / block_device_mapping | 磁盘空间不足、镜像不可用 |
| 启动 | nova-compute 与 libvirt | 定义域、启动 QEMU | active / None（或 ERROR） | libvirt 报错，查看 QEMU 日志 |

表 9-2 实例创建各阶段的执行主体、状态与失败表现

## 9.4 Flavor、Keypair 与安全组

实例创建请求中引用的三类对象——flavor、keypair 与安全组——分别描述了实例的“规格”“登录方式”与“网络访问策略”。三者都与项目相关，理解它们的归属关系与约束条件，是正确使用 Nova 的基础。

Flavor 是实例的规格模板，定义了 vCPU 数量、内存大小、根盘大小，以及可选的交换分区、临时磁盘、网络收发因子与扩展规格（extra_specs）。Flavor 在数据库中由 Nova 维护，默认对所有项目可见，也可以通过 flavor 访问控制限定为私有。需要强调的是，flavor 只描述规格，不决定实际性能：在 QEMU 软件模拟环境中，2 vCPU 的实例最终还是由宿主机 CPU 时间片模拟执行，性能远低于同等规格的物理机。扩展规格（extra_specs）可以承载额外的调度与虚拟化要求，例如 CPU 绑定策略、硬件加速要求等，并会影响调度过滤与镜像属性匹配，本项目未使用扩展规格。

| Flavor | vCPU | 内存 | 根盘 | 可见性 | 本项目用途 |
|---|---|---|---|---|---|
| `m1.tiny` | 1 | 512 MB | 1 GB | public | 带固定 ID 1，用于 cirros 测试实例 test-vm |
| `k8s.node` | 2 | 2048 MB | 20 GB | public，描述为“K8s node 2C/2G/20G” | 用于 mm-2 项目的三台 Kubernetes 节点 |

表 9-3 本项目使用的 flavor

Keypair 是 SSH 密钥对，Nova 数据库中只保存公钥与指纹，从不保存私钥。密钥对归属于创建它的项目（更细地说归属于用户与项目），因此同一个项目内的成员可以共享，跨项目则不可见。创建实例时指定 `key_name` 后，Nova 会把公钥注入实例：注入路径取决于实例是否开启配置盘，未开启时通过元数据服务提供，开启时写入配置盘的 `meta_data.json`；cloud-init 在首次启动时把公钥写入指定用户的 `~/.ssh/authorized_keys`。本项目在部署脚本中生成 `/root/.ssh/id_rsa` 并把公钥创建为名为 `mykey` 的密钥对，test-vm 与后续节点均使用该公钥；私钥始终保留在主机上，不进入镜像也不经过网络传输。

安全组是一组允许或拒绝流量的规则集合，默认情况下每个项目拥有一个名为 `default` 的安全组。本项目在部署脚本中为 `default` 组添加了两条规则：允许来自任意地址的 ICMP，以及允许来自任意地址的 TCP 22 端口。需要特别指出的是，受限于无 KVM 环境下 OVS 防火墙驱动与 conntrack 的兼容问题，本项目在 Nova 与 Neutron 两侧都把防火墙驱动配置为 `NoopFirewallDriver`，因此安全组规则只在 API 与数据库层面存在，不会对实例流量产生实际过滤效果。这一点在文档中被明确列为已知限制：实例端口默认全通，若需要真正的访问控制，应把驱动改为 `openvswitch` 并重启相关 agent，再验证连通性与规则生效情况。理解这一限制很重要，否则会把“安全组配了但不生效”误判为配置错误。

```bash
# Flavor、密钥对与安全组的常用操作
openstack flavor list --all
openstack flavor show k8s.node -f value -c vcpus -c ram -c disk
openstack flavor create --id 1 --vcpus 1 --ram 512 --disk 1 m1.tiny
openstack keypair list
openstack keypair create --public-key /root/.ssh/id_rsa.pub mykey
openstack keypair show mykey -f value -c fingerprint
openstack security group rule list default
openstack security group rule create --proto tcp --dst-port 22 --remote-ip 0.0.0.0/0 default
```

## 9.5 调度与过滤

调度是 Nova 决定“实例放在哪台主机上”的过程。在 Antelope 中，调度由 Placement 与 nova-scheduler 共同完成：Placement 负责“哪些主机的库存能满足资源需求”，nova-scheduler 负责“在这些主机中按策略挑选一台”。这一分工的界限在第六章已经指出，此处从 Nova 侧展开。

调度请求进入调度器后，先被转换为资源需求。Nova 把 flavor 与镜像的要求映射为 Placement 的资源类与数量，例如一台 `m1.tiny` 实例对应 `VCPU:1`、`MEMORY_MB:512`、`DISK_GB:1`，若 flavor 定义了临时磁盘或交换分区，还会追加对应的资源类。随后调度器调用 Placement 的 `GET /allocation_candidates` 接口，请求参数包括资源需求、必须满足的特征（required traits）、禁止的主机（forbidden）与要求所属的聚合（member_of）等。Placement 返回若干“分配候选”，每个候选描述了一组资源提供者及其可用容量，对于简单场景就是一台计算节点。

拿到候选之后，调度器执行 Nova 侧的过滤器。过滤器按主机维度做进一步筛选，典型的有：`ComputeFilter` 检查计算服务是否处于 up 且 enabled；`ImagePropertiesFilter` 把镜像属性（如 `hw_disk_bus`、`os_type`）转换为 trait 要求，核对主机是否满足；`ServerGroupAffinityFilter` 与 `ServerGroupAntiAffinityFilter` 实现服务器组的亲和与反亲和约束；`PciPassthroughFilter` 与 `NUMATopologyFilter` 用于 PCI 直通与 NUMA 拓扑场景；聚合相关过滤器用于按主机聚合施加额外约束。早期版本中用于按剩余 CPU、内存、磁盘过滤的 `CoreFilter`、`RamFilter`、`DiskFilter` 已经被移除或弃用，容量判断统一交给 Placement，这一点在排查“过滤器为什么没有再排除超售主机”时特别容易造成困惑。

| 过滤器 | 作用 | 依赖数据 | 本项目是否相关 |
|---|---|---|---|
| `ComputeFilter` | 主机上的计算服务必须 up 且 enabled | Nova 服务状态 | 是，计算服务异常时直接无候选 |
| `ImagePropertiesFilter` | 镜像属性转换为 trait 需求并校验主机 | 镜像元数据与 Placement traits | 是，镜像属性需与主机能力匹配 |
| `ServerGroupAffinityFilter` | 同一服务器组的实例尽量/必须同主机 | 服务器组成员 | 未使用 |
| `ServerGroupAntiAffinityFilter` | 同一服务器组的实例不得同主机 | 服务器组成员 | 未使用 |
| `PciPassthroughFilter` | 按请求的 PCI 设备筛选主机 | PCI 设备白名单 | 未使用 |
| `NUMATopologyFilter` | 按 NUMA 拓扑与 flavor 要求筛选 | NUMA 拓扑与 extra_specs | 未使用 |
| `AggregateInstanceExtraSpecsFilter` | 按主机聚合的扩展规格限制放置 | 聚合元数据与 flavor extra_specs | 未使用 |

表 9-4 调度器常用过滤器

通过过滤的候选按权重排序，权重用于在多个可行主机之间表达偏好。近几个版本中，与资源余量相关的权重计算被大幅精简，调度结果在很大程度上取决于 Placement 返回的候选顺序与可用容量。若需要影响放置结果，应通过 `[filter_scheduler]` 中的 `enabled_filters` 与 `weight_classes` 显式配置，并结合 `nova-scheduler.log` 中的过滤统计信息验证效果，而不是假设某些旧版本中存在的过滤器或权重仍然生效。

调度失败后的重试行为同样需要理解。调度器在得不到可用主机时并不会无限重试，它按 `[scheduler] max_attempts`（默认 3 次）与 `[filter_scheduler]` 相关配置决定重试次数与间隔，全部失败后把异常返回给调用方；重试的意义在于应对短暂的资源竞争与计算服务瞬时失联，但它无法解决容量本身不足的问题。排查 `NoValidHost` 时，`nova-scheduler.log` 中的过滤统计会列出每台主机被哪个过滤器拒绝、拒绝了多少次，这是最直接的证据；若统计中所有主机都因同一个过滤器被拒，问题往往集中在某一项配置或属性（例如镜像属性要求的 trait 主机并不具备），而不是容量不足。把“容量不足”与“约束不满足”区分开，是调度排障的关键一步。

本项目最典型的一次调度调整发生在创建 Kubernetes 节点时。三台节点使用 `k8s.node` flavor，每台需要 2 vCPU、2048 MB 内存、20 GB 根盘，合计 6 vCPU、6 GB 内存、60 GB 磁盘；而宿主机只有 4 vCPU、15 GB 内存、约 29 GB 可记账磁盘，按默认比例计算根本无法放下三台实例，创建请求因此返回 `NoValidHost`。宿主机内存相对充裕（15 GB × 默认内存超分比例 1.5 后约 22 GB 可记账），瓶颈在 CPU 与磁盘。部署脚本的处理方式是在 `/etc/nova/nova.conf` 的 `[DEFAULT]` 段追加 `cpu_allocation_ratio = 4.0` 与 `disk_allocation_ratio = 3.0`，随后重启 `openstack-nova-compute` 与 `openstack-nova-scheduler`，使新的比例上报到 Placement 并生效。调整后 CPU 可记账容量为 4 × 4 = 16 vCPU，磁盘可记账容量约为 29 × 3 = 87 GB，三台实例合计占用 6 vCPU 与 60 GB，调度得以成功。这一案例生动地说明：`NoValidHost` 并不总是“机器坏了”，它经常是容量账本与需求之间的算术问题，而超分比例正是调节这本账的旋钮。超分本质上是用同一份物理资源承诺给租户多份逻辑资源，换来更高的资源利用率，代价是并发峰值时可能出现 CPU 争抢与 I/O 延迟；生产环境应结合实例的实际负载类型谨慎设定，并对超分带来的性能抖动做容量与性能验证。

## 9.6 计算节点：libvirt 驱动与虚拟化

nova-compute 是 Nova 中唯一直接与虚拟化层交互的组件。它通过配置项 `compute_driver = libvirt.LibvirtDriver` 选择 libvirt 驱动，经由本地 unix socket 与 libvirtd 通信，由 libvirtd 负责启动、停止与监控 QEMU 进程。这条链路意味着“实例能不能启动”最终取决于 libvirt 与 QEMU 是否正常：`systemctl status libvirtd`、`virsh list --all` 与 QEMU 的日志，是计算侧排障绕不开的工具。

本项目的计算节点配置有几个关键项，每一项都对应明确的工程背景。`virt_type` 由部署脚本在运行期自动探测：存在 `/dev/kvm` 且 CPU 支持 vmx 或 svm 时使用 `kvm` 并设置 `cpu_mode = host-passthrough`，否则退化为 `qemu` 并把 `cpu_mode` 设为 `none`。本项目所处的 VMware 虚拟机未开启虚拟化 Intel VT-x/EPT 透传，因此 `/dev/kvm` 不存在，实际运行在 QEMU 的纯软件模拟模式（TCG）下。TCG 用软件翻译指令，不依赖硬件虚拟化扩展，功能上足以运行 cirros 与 Ubuntu 等主流系统，但性能只有硬件加速的一小部分，这正是 Kubernetes 节点 cloud-init 初始化耗时较长、实例启动较慢的根本原因。若后续在 VMware 中开启虚拟化透传，只需把 `virt_type` 改为 `kvm`、`cpu_mode` 改为 `host-passthrough` 并重启计算服务，无需重装 OpenStack。

`images_type = qcow2` 决定实例磁盘使用 qcow2 覆盖层，其原理已在第八章说明。`state_path = /var/lib/nova` 与 `instances_path = /var/lib/nova/instances` 定义实例数据目录，`lock_path = /var/lib/nova/tmp` 提供文件锁，用于在多个请求并发操作同一实例时串行化。`resume_guests_state_on_host_boot = True` 使宿主机重启后自动拉起重启前处于运行态的实例，这是因为 Nova 默认并不接管“重启前遗留的虚拟机”。`firewall_driver = nova.virt.firewall.NoopFirewallDriver` 是当前实验环境的妥协配置，与 Neutron 侧的 Noop 驱动共同导致安全组不生效。

实例在计算节点上的目录组织值得熟悉。每个实例在 `instances_path` 下有一个以其 UUID 命名的目录，其中 `disk` 是实例磁盘（qcow2 覆盖层），`disk.info` 记录磁盘的后端类型与路径信息，`libvirt.xml` 是最近一次定义的域 XML，`console.log` 是串口或控制台日志；`_base` 子目录保存从 Glance 下载的基础镜像文件，由使用同一镜像的实例共享。QEMU 进程的日志在 `/var/log/libvirt/qemu/<域名>.log`，Nova 在 libvirt 中的域名格式为 `instance-` 加 8 位十六进制的内部 ID，因此在 `virsh list --all` 中看到的是 `instance-00000001` 这类名称，而 `openstack server list` 中看到的是用户命名的实例名，两者通过数据库中的实例记录对应。

```bash
# 计算节点侧的检查命令
ls -lh /var/lib/nova/instances/                       # 每个实例一个 UUID 目录
ls -lh /var/lib/nova/instances/_base/                 # 共享的基础镜像
virsh list --all                                      # 域名为 instance-xxxxxxxx
virsh dumpxml instance-00000001 | head -40            # 域定义（磁盘、网卡、元数据）
virsh dominfo instance-00000001
tail -50 /var/log/libvirt/qemu/instance-00000001.log  # QEMU 与引导日志
grep -i "error\|fail" /var/log/nova/nova-compute.log | tail -20
```

## 9.7 实例状态机与生命周期操作

Nova 用三组状态描述实例：`vm_state` 表示稳定的虚拟机状态，`task_state` 表示正在进行的临时任务，`power_state` 表示电源状态。这种“稳定态加任务态”的双层设计，使 Nova 能够表达“实例在停止过程中”“实例在重建过程中”这类中间状态，也使用户能够在界面上看到实例正在做什么。理解状态机的意义在于：很多操作之所以被拒绝并返回 409 冲突，正是因为实例当前正处于某个 `task_state`，必须先等待任务完成或纠正卡住的任务。

`vm_state` 的常见取值包括 `building`（正在创建）、`active`（运行中）、`stopped`（已关机）、`paused`（暂停）、`suspended`（挂起）、`resized`（已调整规格等待确认）与 `error`（出错）。`task_state` 的常见取值包括 `scheduling`（等待调度）、`block_device_mapping`（准备块设备）、`networking`（准备网络）、`spawning`（创建虚拟机）、`migrating`（迁移中）、`live_migrating`（热迁移中）、`rebuilding`（重建中）、`rebooting`（重启中）、`resizing`（调整规格中）与 `image_snapshot`（创建快照中），空闲时为 `None`。`power_state` 是一个整型枚举，`0` 表示未定义，`1` 表示运行，`3` 表示暂停，`4` 表示关机，`6` 表示崩溃，`7` 表示挂起。

```text
                 创建请求
                    │
                    ▼
              ┌───────────┐  调度/执行失败   ┌────────┐
              │ building  │────────────────►│ error  │
              └─────┬─────┘                 └───┬────┘
                   │ 启动成功                   │ 重建/删除恢复
                   ▼                            │
   stop ┌─────► ┌────────┐  start  ┌────────────┘
        │       │ active │◄────────┤
        │       └───┬────┘         │
        │           │ pause        │
        │           ▼              │
        │       ┌────────┐ unpause │
        │       │ paused │─────────┘
        │       └────────┘
        │           ▲
        └──── ► ┌─────────┐ suspend  ┌───────────┐
                │ stopped │◄─────────│ suspended │
                └─────────┘  resume  └───────────┘
```

图 9-2 实例稳定状态之间的迁移关系（`vm_state` 视角）

生命周期操作围绕状态机展开。启动与停止通过 `POST /servers/{id}/action` 提交 `os-start` 或 `os-stop` 动作，分别驱动实例从 stopped 到 active、从 active 到 stopped；重启分为软重启（`SOFT`，向操作系统发送 ACPI 关机信号后重新引导）与硬重启（`HARD`，直接复位虚拟机），前者依赖实例内操作系统响应，后者更接近“断电重启”，在实例卡死时更可靠；暂停（pause）冻结虚拟机的 vCPU 执行，挂起（suspend）则把实例状态保存到磁盘并释放内存；重建（rebuild）用指定镜像重新铺设根盘，常用于系统损坏后的恢复，但会丢失实例内的全部修改；删除（delete）会依次清理虚拟机、端口、资源分配与数据库记录，并释放配额。

CloudOps 云管平台对实例提供了启动、停止、重启与删除四类操作，其实现位于 `os_client.server_action()`：删除映射为 `DELETE /servers/{id}`，启动与停止映射为 `os-start` 与 `os-stop` 动作，重启映射为 `reboot` 动作且类型固定为 `SOFT`。这种映射方式说明云管平台在操作语义上做了简化：它没有暴露硬重启、暂停、挂起、重建等更细粒度的动作，若运维需要，仍应通过命令行执行。另需注意，CloudOps 对实例状态只做展示与简单操作，不会自动在实例进入 ERROR 后执行清理，因此失败实例的端口与资源分配可能残留，需要手工删除或使用管理命令清理。

对于本项目未验证的操作，应保持审慎态度。调整规格（resize）需要目标主机具备足够容量，默认配置下不允许在同一主机上原地调整，单节点环境通常需要把 `allow_resize_to_same_host` 设为 True 才能完成，这属于扩展建议而非已验证能力；创建快照需要 Glance 配合且对实例状态有要求；挂起（shelve）在概念上会把实例磁盘转存为镜像并释放计算资源，同样依赖 Glance 与镜像流程，本项目未做验证。验证这些操作时，建议先对非关键实例执行，并在操作前后记录 `openstack server show` 的状态与资源分配，以便在失败时分析原因。

## 9.8 迁移：冷迁移与热迁移概念

迁移是把实例从一台计算节点转移到另一台的过程，在多节点集群中用于负载均衡、硬件维护与故障规避。本项目是单节点 All-in-One 部署，只有一台计算节点，因此迁移在生产意义上的前提并不存在；但理解迁移的两种基本形态，对理解 Nova 的架构边界与未来扩展方向仍然必要。

冷迁移（Cold Migration）要求实例先关机，然后把实例磁盘与配置转移到目标主机并重新启动。它的实现有两种存储前提：如果两台计算节点共享存储（例如共享的 NFS、Ceph RBD 或共享卷），迁移只需在目标主机上重新定义域并启动，磁盘文件原地不动；如果没有共享存储，则需要把实例磁盘通过网络复制到目标主机，这一过程称为块迁移（Block Migration）。冷迁移的停机时间等于关机、复制与启动的总和，磁盘越大、网络越慢，停机越久，但它实现简单、兼容性好，对内存状态没有要求。

热迁移（Live Migration）在实例持续运行的前提下迁移，是虚拟化平台最具吸引力的能力之一。以 libvirt 与 QEMU 的默认实现为例，热迁移采用预拷贝（Pre-copy）策略：目标主机先为实例分配内存，源主机在实例继续运行的同时反复扫描并复制被修改过的内存页；随着迭代进行，脏页速率下降，剩余未同步的内存页减少到阈值以内时，源主机短暂暂停虚拟机，把最后一小批内存页与设备状态迁移过去，然后在目标主机恢复运行。停机时间因此被压缩到毫秒至百毫秒级，但迁移期间对网络带宽与存储性能的要求较高。若脏页速率始终高于复制速率，迁移可能无法收敛；QEMU 与 libvirt 提供了自动收敛（Auto-converge，适度降低 vCPU 速率以帮助收敛）与后拷贝（Post-copy，先迁移 CPU 状态再按需拉取内存页）等机制，Nova 中对应的开关为 `live_migration_permit_auto_converge` 与 `live_migration_permit_post_copy`，默认均不开启。

| 维度 | 冷迁移 | 热迁移（预拷贝） |
|---|---|---|
| 实例状态 | 必须关机 | 保持运行，仅在切换瞬间短暂停顿 |
| 停机时间 | 数秒到数分钟，取决于磁盘大小与网络 | 通常毫秒到百毫秒级 |
| 存储要求 | 共享存储，或开启块迁移复制磁盘 | 共享存储或块迁移，共享存储下最稳定 |
| 内存状态 | 不迁移，重新引导 | 迭代复制内存页，最后切换 |
| 主要风险 | 复制耗时、复制期间磁盘变更 | 脏页速率高导致不收敛、切换失败需回滚 |
| 本项目适用性 | 单节点，不适用 | 单节点，不适用 |

表 9-5 冷迁移与热迁移的对比

在需要扩展为多节点时，迁移的准备工作包括：统一各计算节点的 Nova 版本与配置；共享密钥与镜像缓存，使目标主机能够快速获取镜像；配置 libvirt 监听地址与迁移通道（如 `live_migration_uri` 与 `live_migration_inbound_addr`），并保证计算节点之间在管理网与存储网互通；统一 CPU 模型（同构 CPU 可用 `host-model` 或 `custom`），避免迁移后因指令集不同导致实例崩溃；保证时间同步与消息队列可达。完成这些准备后，`openstack server migrate --host <目标主机>` 用于冷迁移，`openstack server migrate --live <目标主机>` 用于热迁移，操作前应通过 `openstack server show` 确认实例没有正在进行的任务，并观察 `nova-compute.log` 中的迁移进度与回滚信息。

## 9.9 日志排障实践

Nova 的排障可以概括为“看状态、看日志、看虚拟化”。状态来自 `openstack server show`：`status` 给出对外的实例状态，`OS-EXT-STS:task_state` 给出正在进行的任务，`OS-EXT-STS:power_state` 给出电源状态，`OS-EXT-SRV-ATTR:host` 给出所在主机，`OS-EXT-SRV-ATTR:instance_name` 给出 libvirt 域名；此外 `fault` 字段会在实例失败时记录简要原因，是定位失败阶段的第一手线索。日志分布在 `/var/log/nova/nova-api.log`、`nova-scheduler.log`、`nova-conductor.log` 与 `nova-compute.log`，同一次请求在这些日志中带有相同的请求标识或实例 UUID，按 UUID 串联即可还原完整过程。虚拟化层则依赖 `virsh`、`/var/log/libvirt/qemu/<域名>.log` 与 `journalctl -u libvirtd`。

一个细节是，`openstack server show` 的 `fault` 字段只保留最近一次错误信息，且过于简略，例如只写“No valid host was found”，真正的细节在 `nova-scheduler.log` 的过滤统计与 `nova-api.log` 的异常栈中。因此，排障时不能只看 `fault`，要把状态字段与三处日志结合起来。若实例在 compute 侧失败，`nova-compute.log` 中通常会记录明确的异常类型，例如镜像下载超时、磁盘空间不足、libvirt 定义失败、网络端口绑定失败等；若失败原因是 QEMU 或 libvirtd 层面的，Nova 日志只能给出“libvirtError”这类笼统信息，必须继续查看 QEMU 日志与 libvirtd 的日志才能得到根因。

CloudOps 云管平台对 Nova 的错误做了分类翻译，这一段代码很能代表“云管平台如何把底层错误转成可操作提示”的工程思路。当 Nova 返回 403 并包含 `quota` 或 `exceeded` 字样时，平台提示“项目配额不足”；当返回 503 且包含 `no valid host`、`not enough hosts` 或 `no hosts available` 时，平台提示“计算节点资源不足（CPU / 内存 / 磁盘），请选择更小规格或释放资源后重试”；当错误信息中出现 `key_name` 或 `keypair` 时，提示“SSH 密钥不存在，请重新选择或留空”；当状态码为 401 时，提示 Keystone 认证失败并要求检查项目选择。

```python
# platform/backend/server.py 中的 _os_error()（节选，注释为笔者所加）
if e.status == 401 or "requires authentication" in low or "unauthorized" in low:
    msg = "Keystone 认证失败：当前账号无权访问该项目，请选择其他项目"
elif "key_name" in low or "keypair" in low:
    msg = "SSH 密钥不存在，请重新选择或留空"
elif "no valid host" in low or "not enough hosts" in low or "no hosts available" in low:
    msg = "计算节点资源不足（CPU / 内存 / 磁盘），请选择更小规格或释放资源后重试"
elif "quota" in low or "exceeded" in low:
    msg = "项目配额不足：" + msg
elif "network" in low and ("not found" in low or "could not be found" in low):
    msg = "所选网络不存在或不属于当前项目：" + msg
return ApiError((prefix + msg)[:400])
```

| 现象 | 常见根因 | 排查入口与处理 |
|---|---|---|
| 创建请求返回 `NoValidHost` | 资源不足、过滤器不匹配、计算服务 down、超分比例过低 | `nova-scheduler.log` 过滤统计、Placement 库存与用量、`openstack compute service list` |
| 实例长期停在 BUILD，task_state 为 `scheduling` | 调度器未消费任务、消息队列积压 | `rabbitmqctl list_queues`、`nova-scheduler.log`、检查 scheduler 服务 |
| 实例停在 BUILD，task_state 为 `spawning` | 镜像下载、磁盘创建或 libvirt 启动失败 | `nova-compute.log`、QEMU 日志、`/data` 空间与 `_base` 目录 |
| 实例进入 ERROR，`fault` 提示镜像问题 | 镜像非 active、不可见、`min_disk` 超限 | `openstack image show`、核对 flavor 与镜像元数据 |
| 实例 ACTIVE 但无法登录 | 公钥未注入、metadata 共享密钥不一致、安全组规则与登录方式不匹配 | `nova-compute.log` 的注入记录、`metadata_proxy_shared_secret`、网络连通性 |
| 重启宿主机后实例全部 SHUTOFF | 未设置 `resume_guests_state_on_host_boot` | 确认配置并重启 `openstack-nova-compute` |
| 控制台打开失败或 502 | `novncproxy` 未运行、实例未启动、令牌过期 | `systemctl status openstack-nova-novncproxy`、重新获取控制台地址 |
| 删除实例返回 409 | 实例正处于其他任务，或存在残留端口与资源分配 | 等待任务结束；必要时清理端口与 Placement 分配 |

表 9-6 Nova 常见故障现象、根因与排查入口

日志排查还需要一些量化的耐心。本项目在 QEMU 软件模拟环境下创建 Ubuntu 节点，cloud-init 完成初始化可能需要十余分钟，期间实例状态可能长时间停留在 BUILD 或刚进入 ACTIVE 而 SSH 尚未就绪；这类“慢”并非故障，此时正确的做法是观察 `nova-compute.log` 是否仍在推进、QEMU 进程 CPU 是否活跃、`virsh list` 中实例是否持续运行，并通过 `virsh console` 或控制台查看引导进度，而不是反复重建实例。区分“慢”与“错”，是慢速实验环境中最重要的一项排障素养。

## 本章小结

本章从组件分解、请求入口、创建流程、规格对象、调度机制、计算节点、状态机、迁移概念与日志排障九个方面系统剖析了 Nova。Nova 通过 api、conductor、scheduler、compute 与 novncproxy 五个进程分工协作：api 负责受理与校验，conductor 负责数据库代理与版本协调，scheduler 负责选主机并向 Placement 申请资源，compute 负责调用 libvirt 执行虚拟化操作，novncproxy 负责控制台代理。实例创建是一条跨越认证、配额、调度、资源占用、网络、镜像、磁盘与虚拟化的长链路，每一阶段都对应明确的 `task_state` 与日志位置，图 9-1 与表 9-2 给出了对照关系。flavor 定义规格，keypair 定义登录方式，安全组定义访问策略，本项目在 `m1.tiny` 与 `k8s.node` 两个规格、`mykey` 密钥对与 `default` 安全组上的配置，以及 Noop 防火墙驱动带来的限制，都构成了理解平台行为的具体背景。控制台链路也值得补充：浏览器请求 noVNC 页面后，由 6080 端口的 nova-novncproxy 代理到计算节点上该实例的 VNC 端口，再由 libvirt 与 QEMU 呈现画面；因此控制台打不开时，依次应检查实例是否正在运行、novncproxy 是否存活、`[vnc]` 配置中的监听地址与代理地址是否与访问路径一致。本项目把 `novncproxy_base_url` 配置为 `http://192.168.43.5:6080/vnc_auto.html`，并把 `server_listen` 与 `server_proxyclient_address` 都指向管理地址，使控制台能在单机环境下正常工作。调度部分说明了 Placement 与 Nova 过滤器的分工，以及通过调整超分比例解决 `NoValidHost` 的真实案例；计算节点部分解释了 `virt_type=qemu` 的由来、`images_type=qcow2` 的磁盘组织与实例目录布局；状态机部分给出了 `vm_state`、`task_state`、`power_state` 三组状态与生命周期操作的对应关系；迁移部分对比了冷迁移与热迁移的前提、机制与风险。最后，本章以日志与错误映射为例，给出了按状态与日志阶段化排障的方法。

## 思考与实践

1. 结合图 9-1 与表 9-2，说明当实例停留在 `task_state=spawning` 时，至少有哪些不同的根因；分别写出它们在 `nova-compute.log` 中可能出现的错误关键字，以及在虚拟化层可用于确认的证据。
2. 解释为什么 nova-compute 不直接访问数据库而是通过 nova-conductor 代理。如果为了提高性能把 compute 改为直连数据库，会带来哪些安全与升级方面的风险？
3. 在 4 vCPU、15 GB 内存、29 GB 可记账磁盘的主机上，`cpu_allocation_ratio=4.0`、`disk_allocation_ratio=3.0`、内存采用默认比例时，最多可以创建多少台 `k8s.node`（2 vCPU / 2 GB / 20 GB）实例？请分别按 CPU、内存、磁盘三个维度计算并取最小值，再讨论该结果与实例实际性能之间的关系。
4. 实践：在实验环境中创建一台 `m1.tiny` 实例，观察 `openstack server show` 中 `vm_state`、`task_state`、`power_state` 的变化；然后执行一次软重启，并用 `virsh list --all` 与 `virsh dumpxml` 记录实例域名与关键配置。
5. 实践：阅读 `platform/backend/os_client.py` 中的 `server_action()` 与 `vnc_console()`，说明云管平台支持的操作集合与 Nova 实际支持的操作集合有何差异；如果要为平台增加硬重启与暂停能力，需要修改哪些函数与接口。

