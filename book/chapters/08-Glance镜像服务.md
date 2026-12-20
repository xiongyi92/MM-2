# 第 8 章 Glance 镜像服务

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

镜像是虚拟机能够被克隆、批量创建与快速交付的前提。把一台已经安装好操作系统与基础软件的虚拟机磁盘保存为镜像，再以镜像为模板创建任意数量的实例，正是云计算区别于传统虚拟化的核心能力之一。Glance（OpenStack Image Service）承担的正是这一职责：它维护镜像的元数据，管理镜像数据在存储后端中的存放与读取，向 Nova、Cinder 等调用方提供统一的镜像服务接口。Glance 本身并不运行虚拟机，也不理解操作系统，它关心的是“这份磁盘映像是什么格式、属于谁、谁能看见、内容是否完整、可以装进多大的根盘”。

本章以本项目部署的 Glance 26.0.0（Antelope）为样本，围绕“格式、架构、流程、元数据、制作、协作、排障”七个方面展开：先区分镜像数据与镜像元数据，比较 qcow2 与 raw 两种主流磁盘格式的内部结构与适用场景；再剖析 glance-api 进程、数据库与存储后端三层结构，说明 `glance_store` 如何抽象多种后端；随后完整讲解镜像从创建记录、上传数据、校验到进入 active 状态的全过程，以及可见性与元数据的组织方式；接着结合本项目导入 cirros 与 Ubuntu 24.04 云镜像的真实过程，讨论 cloud-init 注入与 virtio 驱动的工程细节；最后分析 Glance 与 Nova、Cinder 的协作关系，并总结容量规划、常见故障排查与安全实践。

**学习目标：**

1. 理解镜像数据与镜像元数据的概念区分，掌握 Glance 在 OpenStack 中的职责边界。
2. 掌握 qcow2 与 raw 两种磁盘格式的结构差异、容量语义与选择原则。
3. 理解 glance-api、Glance 数据库与存储后端的协作方式，能够配置并解释 `glance_store` 后端选项。
4. 掌握镜像上传的两步流程、状态机与校验机制，能够定位上传失败与状态异常。
5. 理解镜像可见性模型与常用元数据属性，能够独立制作带 cloud-init 与 virtio 配置的云镜像。
6. 能够解释 Nova 使用 qcow2 镜像启动实例时的磁盘组织方式，并排查镜像相关故障。

**关键词：** Glance；镜像；qcow2；raw；container_format；glance_store；cloud-init；virtio；元数据；可见性

## 8.1 Glance 的定位与基本概念

在 OpenStack 的语境中，镜像（Image）是一个包含操作系统引导所需内容的虚拟磁盘文件及其属性描述。首次创建实例时，Nova 需要从镜像获取系统盘内容，再在其上叠加实例自己的可写层；重建实例、创建快照、批量扩容节点，都依赖同一份镜像。Glance 就是管理这些镜像的服务，它的 API 监听 9292 端口，元数据存放在 MariaDB 的 `glance` 数据库中，镜像本体则存放在存储后端——本项目为本地文件系统的 `/var/lib/glance/images` 目录。

理解 Glance 的第一个关键是区分“镜像数据”与“镜像元数据”。镜像数据是磁盘映像本身，可能小到二十余兆字节的 cirros，也可能达到数十吉字节的通用云镜像，它体积大、读写吞吐高，放在文件系统、对象存储或分布式块存储中更合适；镜像元数据是描述这份数据的结构化信息，包括名称、格式、大小、校验值、最小磁盘与内存要求、可见性、所属项目、自定义属性与标签，它体积小、需要按条件查询与权限过滤，放在关系数据库中更合适。Glance 的设计正是把两者分开：API 进程负责元数据的增删改查与访问控制，`glance_store` 负责数据的读写与定位，二者通过镜像 ID 关联。

第二个关键是理解 Glance 的角色边界。Glance 不是文件服务器，也不是镜像转换工具：它不会把 qcow2 转换成 raw，也不会修改镜像内容，上传什么就保存什么；它不负责决定镜像能不能启动，`min_disk`、`min_ram` 等约束的检查发生在 Nova 创建实例时；它也不负责镜像的分发加速，实例创建时由 nova-compute 主动向 Glance 请求镜像数据并保存到本地。明确这些边界，可以避免把“镜像无法启动”“实例磁盘太小”“上传速度慢”等问题错误地归咎于 Glance。

第三个关键是与相邻服务的关系。Nova 是 Glance 最主要的调用方：实例创建、重建、快照（`openstack server image create`）、挂起时都可能读取或写入镜像。Cinder 是第二个调用方：创建带镜像来源的云硬盘时，Cinder 会从 Glance 读取镜像并写入卷。Horizon 与 CloudOps 则作为管理入口，提供镜像列表、上传与删除能力。本项目中上述角色分别由 Nova、Horizon 与 CloudOps 后端承担，Cinder 尚未部署。

本项目在部署脚本中为 Glance 写入了极简的配置：`[glance_store]` 指定 `stores = file,http`、`default_store = file`、`filesystem_store_datadir = /var/lib/glance/images`；`[database]` 指向 `glance` 库；`[keystone_authtoken]` 以 `service` 项目中的 `glance` 账号校验令牌；`[paste_deploy]` 指定 `flavor = keystone`，即所有请求都必须经过 Keystone 认证。这套配置对应了 Glance 最典型的单机部署形态，也是后续所有原理分析的原型。

## 8.2 镜像格式：qcow2、raw 与容器格式

镜像格式由两个维度描述：磁盘格式（`disk_format`）说明虚拟磁盘映像的编码方式，容器格式（`container_format`）说明镜像是否被额外封装。磁盘格式决定了 Nova 如何解释这份文件、libvirt 如何把它挂载给虚拟机、以及这份文件具备哪些高级特性；容器格式在早期用于区分 bare（裸磁盘映像）、ovf（开放虚拟化格式封装包）、ova（OVF 归档）以及内核与初始化镜像的组合（aki、ari、ami），在 Antelope 中它主要用于兼容旧客户端与格式校验，实际使用中绝大多数镜像都是 `bare`。

qcow2 是 QEMU 的写时复制（Copy-On-Write）磁盘格式，也是云镜像最常用的格式。它把一个虚拟磁盘切分为固定大小的簇（cluster，默认 64 KiB），通过两级映射表（L1 表与 L2 表）把虚拟地址翻译为文件偏移。未写入的簇在映射表中标记为零，因此一个声明为 20 GiB 的 qcow2 文件实际可能只占用几百兆字节；当虚拟磁盘被写入新数据时，QEMU 才分配新的簇并更新映射。qcow2 还维护引用计数表，用于支持内部快照与镜像叠加；文件头部可以记录后端文件（backing file）路径，从而形成“基础镜像只读、实例磁盘写时复制”的层叠结构。此外，qcow2 支持压缩、加密与一致性检查等特性。

raw 是最简单的磁盘格式：文件内容与虚拟磁盘的字节布局一一对应，虚拟磁盘的第 N 个扇区就是文件的第 N 个扇区。raw 的优点是结构简单、没有元数据开销、支持稀疏文件与直接 I/O，性能路径最短，也最容易被其他工具理解；缺点是没有元数据描述虚拟容量，无法描述后端文件，也不支持快照。需要注意的是，raw 文件同样可以是稀疏的，因此“逻辑大小”和“实际占用空间”在 raw 上也可能不同；虚拟化平台对 raw 镜像的虚拟容量判断，通常依赖镜像元数据中的 `virtual_size` 字段而非文件大小。

| 维度 | qcow2 | raw | 说明 |
|---|---|---|---|
| 元数据 | 有文件头、L1/L2 映射表、引用计数表 | 无 | qcow2 可承载虚拟容量、后端文件等描述信息 |
| 写时复制 | 支持，可由后端文件叠加覆盖层 | 不直接支持 | 快照与创建实例的磁盘组织依赖此特性 |
| 快照 | 支持内部快照与外部快照 | 仅支持外部快照 | 生产环境更常用的仍是存储层快照 |
| 稀疏存储 | 以簇为单位按需分配 | 依赖文件系统稀疏支持 | 两者都能节省初始占用 |
| 压缩与加密 | 支持 | 不支持 | 压缩适合归档镜像，不适合追求 I/O 的实例盘 |
| I/O 路径 | 需查映射表，略有开销 | 路径最短 | 大吞吐场景 raw 更有优势，但差异有限 |
| 常用场景 | 公共云镜像、实例根盘、镜像分发 | 要求性能的实例盘、配合 RBD/Cinder 使用 | Nova 的 `images_type` 决定实例盘格式 |
| 本项目状态 | 主要格式，cirros 与 Ubuntu 镜像均为 qcow2 | 未作为导入格式使用 | `nova.conf` 中 `images_type = qcow2` |

表 8-1 qcow2 与 raw 磁盘格式对比

除了这两种，Glance 还支持 vmdk（VMware 虚拟磁盘）、vhd 与 vhdx（Hyper-V 虚拟磁盘）、vdi（VirtualBox 虚拟磁盘）以及 iso（光盘映像）。这些格式主要服务于混合虚拟化环境，在本项目中并未使用。理解格式的关键不是记住全部名字，而是记住两个事实：第一，镜像的 `disk_format` 必须与文件真实格式一致，否则 Nova 下载后可能无法启动，错误往往表现为 libvirt 报出一句含糊的“格式无法识别”；第二，格式转换应当在上传之前完成，Glance 不负责转换。

```bash
# 检查镜像文件格式、虚拟容量与实际占用空间
qemu-img info /root/downloads/ubuntu-24.04-cloudimg-amd64.img
# 输出示例（节选）：
#   file format: qcow2
#   virtual size: 3.5 GiB (3758096384 bytes)
#   disk size: 600 MiB
#   cluster_size: 65536

# 把 raw 转换为压缩的 qcow2，或反向转换，便于归档或导入
qemu-img convert -p -O qcow2 -c disk.raw disk.qcow2
qemu-img convert -p -O raw disk.qcow2 disk.raw
qemu-img check disk.qcow2              # 检查 qcow2 一致性

# 查看镜像元数据中的格式、大小与校验值
source /root/admin-openrc
openstack image show ubuntu-24.04-cloud -f json | head -40
```

镜像的容量语义有三个常用字段。`size` 是镜像数据在存储后端占用的字节数，上传完成后由 Glance 计算；`virtual_size` 是镜像展开后的虚拟磁盘容量，对 qcow2 可从文件头读取，对 raw 则需由用户在上传时声明或由工具推断；`min_disk` 是创建实例所需的最小根盘容量，若 flavor 的 `disk` 小于它，Nova 会拒绝创建；`min_ram` 是所需最小内存。本项目导入镜像时只指定了格式与可见性，没有指定 `min_disk` 与 `min_ram`，因此这两个值默认为零，由 flavor 的规格决定实例资源。

## 8.3 Glance 架构：glance-api、数据库与存储后端

Glance 的架构经历了一次显著的简化。早期版本由 glance-api 与 glance-registry 两个进程组成：前者负责对外提供 API 并读写镜像数据，后者负责封装对元数据库的访问，API 通过内部调用向 registry 查询与写入元数据。这种拆分在逻辑上清晰，但带来了额外的网络跳数与部署复杂度，因此社区把元数据访问逻辑合并进 glance-api，glance-registry 被标记为弃用，新部署不再启用。本项目只启动了 `openstack-glance-api` 一个单元，监听 9292 端口，所有请求都由它处理。

glance-api 是一个 WSGI 应用，其内部按请求处理阶段可分为几层。最外层是认证与策略层，通过 Paste 部署管线加载 `keystone` 中间件，校验 `X-Auth-Token`，再由策略引擎判断当前角色是否允许执行对应动作；第二层是 API 控制器层，负责解析 `/v2/images`、`/v2/images/{id}/file`、`/v2/images/{id}/members` 等路径上的请求，做参数校验与状态机检查；第三层是领域逻辑层，实现镜像创建、更新、导入、删除等业务规则；最内层是存储访问层 `glance_store`，它按 `default_store` 把读写请求分派给具体后端驱动。数据库访问也属于这一层，通过 SQLAlchemy 访问 `glance` 库中的镜像表、属性表、标签表、成员表与位置表。

`glance_store` 的抽象是 Glance 可适配多种存储的关键。Glance 并不假设镜像数据在哪里，而是把“位置”（location）记录在数据库中，每个位置由存储后端类型与后端内部定位信息组成；读取镜像时，API 先根据位置列表选择可用的后端，再委托该后端驱动读取数据。常见的后端包括本地文件系统、对象存储 Swift、分布式块存储 Ceph RBD、Cinder 块存储以及只读的 HTTP 存储等。

| 存储后端 | 配置标识 | 数据位置 | 适用场景 | 本项目 |
|---|---|---|---|---|
| 本地文件系统 | `file` | `filesystem_store_datadir` 目录下的镜像 ID 文件 | 单机或共享存储挂载的环境，部署简单 | 已启用，为默认后端 |
| HTTP 只读 | `http` | 外部可访问的 URL | 引用公开镜像仓库，避免重复存储 | 已登记但未使用 |
| Swift 对象存储 | `swift` | 对象存储容器 | 大规模、多副本、与对象存储整合 | 未部署 |
| Ceph RBD | `rbd` | Ceph 存储池中的镜像 | 与 Cinder、Nova 共用 Ceph 集群 | 未部署 |
| Cinder 块存储 | `cinder` | 卷快照或卷 | 已有 Cinder 环境，镜像以卷形式保存 | 未部署 |
| S3 兼容对象存储 | `s3` | 对象桶 | 公有云或第三方对象存储 | 未部署 |

表 8-2 Glance 常用存储后端对比

本项目的 Glance 配置体现了文件后端的典型写法，值得逐项理解：`stores = file,http` 声明本节点可用的后端类型列表，`default_store = file` 指定新上传镜像默认写入的后端，`filesystem_store_datadir = /var/lib/glance/images` 指定文件后端的根目录。当一个镜像通过文件后端上传时，Glance 会把数据写入该目录下的一个以镜像 UUID 命名的文件，并在数据库的位置表中记录一条类型为 file、URI 指向该文件的记录。目录所属用户与组设置为 glance，权限为仅服务用户可读写，因此 Nova 并不会直接读取这个目录，而是通过 Glance API 下载镜像数据，这一点与很多人的直觉相反。

从数据模型看，`glance` 库中的表围绕镜像实体展开：镜像主表保存名称、状态、格式、大小、校验值、可见性、归属项目与保护标记；属性表以“镜像 ID 加属性名”为键保存自定义属性；标签表保存标签；成员表保存共享关系与接受状态；位置表保存镜像数据在存储后端中的位置记录，一个镜像可以有多个位置以支持多后端冗余。多后端场景下，`glance-api.conf` 需要通过 `enabled_backends` 为每个后端分配独立配置段，并在创建镜像时指定目标后端；本项目只启用单一文件后端，位置表中每个镜像恰好对应一条记录。理解这一表结构，有助于在数据库层面确认“镜像记录是否存在、位置是否完整、成员是否接受”，也是排查状态与实际文件不一致问题时的重要依据。

```ini
# /etc/glance/glance-api.conf（本项目配置，凭据以占位符表示）
[DEFAULT]
transport_url = rabbit://openstack:<RABBIT_PASSWORD>@192.168.43.5:5672/
bind_host = 192.168.43.5
bind_port = 9292
log_file = /var/log/glance/api.log

[database]
connection = mysql+pymysql://glance:<GLANCE_DB_PASSWORD>@192.168.43.5/glance

[keystone_authtoken]
www_authenticate_uri = http://192.168.43.5:5000
auth_url = http://192.168.43.5:5000
memcached_servers = 192.168.43.5:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = glance
password = <SERVICE_PASSWORD>

[paste_deploy]
flavor = keystone

[glance_store]
stores = file,http
default_store = file
filesystem_store_datadir = /var/lib/glance/images
```

从这份配置可以看出几个工程要点。`bind_host` 绑定在管理地址 `192.168.43.5` 而非所有地址，减少暴露面；`transport_url` 指向本机 RabbitMQ，用于镜像事件通知；`[keystone_authtoken]` 中的服务账号密码与 Keystone 中 `glance` 用户的密码必须一致，否则所有镜像操作都会因令牌校验失败而返回 401；`[glance_store]` 中同时登记了 `http` 后端，是因为部分场景下需要引用外部镜像位置，但本项目实际只使用 `file` 后端。配置文件的属主与权限被设置为 `root:glance` 与 `640`，确保只有服务进程能读取其中的数据库与服务账号密码。

## 8.4 镜像上传、校验与状态机

镜像在 Glance 中不是一次性“写入”的对象，而是经历多个状态、由多次 API 调用推进的实体。理解这一流程，是排查“上传失败”“镜像状态异常”“镜像一直处于 queued”等问题的基础。Image API v2 把创建镜像拆成两步：第一步通过 `POST /v2/images` 在数据库中创建镜像记录，此时镜像状态为 `queued`，还不能用于创建实例；第二步通过 `PUT /v2/images/{id}/file` 上传镜像数据，请求体是二进制流，请求头需要携带 `Content-Type: application/octet-stream`。上传过程中镜像状态短暂变为 `saving`，上传完成且校验无误后变为 `active`。

```text
  POST /v2/images  ──►  queued  ──►  PUT /v2/images/{id}/file
                                        │
                                        ▼
                                     saving ──► 校验大小与摘要 ──► active
                                        │                          │
                                        │ 上传中断／校验失败        │ 删除（受保护时拒绝）
                                        ▼                          ▼
                                     killed                   pending_delete ──► deleted
```

图 8-1 镜像上传过程与状态流转

数据写入的具体路径与存储后端有关。以文件后端为例，glance-api 接收上传流时不会直接写入最终目录，而是先写入暂存位置，待数据完整接收后计算校验值、核对大小，再把文件移动到 `/var/lib/glance/images/<image-uuid>`，最后在数据库中把镜像状态更新为 `active`，写入 `size`、`checksum` 与位置记录。这种“先暂存、后转正”的做法保证了 `active` 状态的镜像一定是完整可用的；如果上传中途断开，镜像会转入 `killed` 状态，而不会以不完整的文件对外提供服务。校验值方面，Glance 默认计算 MD5 摘要写入 `checksum` 字段，同时计算 SHA-512 摘要写入 `os_hash_value`，算法名称记录在 `os_hash_algo` 字段中；客户端也可以在上传时提供预期的校验值，Glance 会在完成时进行比对，不一致则拒绝激活镜像。

除逐一上传之外，Antelope 还提供镜像导入（Image Import）接口。调用方先通过 `POST /v2/images/{id}/import` 提交通知，声明导入方法与目标后端，再用 `web-download` 方法由 Glance 从给定 URL 拉取镜像，或用 `glance-direct` 方法在两步流程中完成数据上传与校验。导入接口的优势在于把“下载、校验、激活”收敛为一次可跟踪的任务，状态与错误信息可以通过接口查询；传统的 `PUT .../file` 接口仍然保留并继续被命令行客户端与多数工具使用。本项目导入 cirros 与 Ubuntu 镜像时，使用的就是 `openstack image create --file` 所对应的创建加逐流上传流程。

```bash
# 方式一：命令行一步完成创建与上传（内部仍是先建记录、再上传数据）
source /root/admin-openrc
openstack image create --disk-format qcow2 --container-format bare \
  --file /root/downloads/ubuntu-24.04-cloudimg-amd64.img --public ubuntu-24.04-cloud

# 方式二：两步法，先建记录再上传数据（便于分块续传或自定义校验）
openstack image create --disk-format qcow2 --container-format bare --public myimg
curl -s -X PUT -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/octet-stream" \
  --data-binary @disk.qcow2 http://192.168.43.5:9292/v2/images/<IMAGE_ID>/file

# 上传后核对状态、大小与校验值
openstack image show ubuntu-24.04-cloud -f value -c status -c size -c checksum
openstack image save --file /tmp/back.img ubuntu-24.04-cloud   # 导出以核对内容
md5sum /root/downloads/ubuntu-24.04-cloudimg-amd64.img        # 与 checksum 字段比对
```

上传过程的日志位于 `/var/log/glance/api.log`，其中的错误通常能够区分三类问题：一类是存储问题，例如目标目录不存在、属主不正确、磁盘空间不足；一类是请求问题，例如镜像格式与文件内容不符、上传体积超过限制；还有一类是认证与状态问题，例如令牌无效、对 `active` 镜像重复上传、对受保护镜像执行删除。需要提醒的是，命令行客户端在创建镜像时若指定了 `--file`，实际上仍会先把镜像记录创建为 `queued`，随后流式上传数据；因此如果上传被中途中断，数据库中也会留下一个 `queued` 或 `killed` 状态的记录，需要手工清理。

## 8.5 镜像元数据、可见性与保护

镜像元数据决定了镜像“如何被理解”与“被谁看见”。Glance 的元数据分为三类：系统字段由服务自身维护，如 `id`、`status`、`size`、`checksum`、`os_hash_value`、`created_at`、`updated_at`、`owner`、`visibility`；用户可写的标准字段包括 `name`、`disk_format`、`container_format`、`min_disk`、`min_ram`、`protected`；自定义属性（property）则是键值对，用于表达与镜像相关的约束或提示，既可以是通用的业务标记，也可以是 Nova 能够识别并转化为虚拟化配置的专用属性。三类字段共同构成实例创建时 Nova 判断“能否用这个镜像创建实例、应如何配置虚拟硬件”的依据。

自定义属性的命名空间约定值得了解。以 `hw_` 开头的属性通常被 Nova 的 libvirt 驱动解释为虚拟硬件参数，例如 `hw_disk_bus` 指定磁盘总线类型（virtio、scsi、ide），`hw_scsi_model` 指定 SCSI 控制器模型，`hw_vif_model` 指定网卡模型（virtio、e1000、rtl8139），`hw_machine_type` 指定虚拟机的机器类型，`hw_rng_model` 指定随机数设备，`hw_qemu_guest_agent` 声明镜像内已安装 QEMU Guest Agent；以 `os_` 开头的属性用于描述操作系统，例如 `os_type`（linux 或 windows）、`os_distro`、`os_require_quiesce`。这些属性不会改变镜像内容，但会影响实例启动时的设备模型，进而影响驱动兼容性与 I/O 性能。本项目导入镜像时未设置任何自定义属性，实例使用 Nova 与 libvirt 的默认设备模型；在追求性能与可预期的生产环境中，建议在镜像上显式声明 `hw_disk_bus=virtio` 与 `hw_vif_model=virtio`，避免默认值在不同版本间发生变化。

| 元数据类别 | 代表字段 | 写入方 | 作用 |
|---|---|---|---|
| 系统字段 | `id`、`status`、`size`、`checksum`、`os_hash_algo`、`os_hash_value` | Glance 自动维护 | 标识镜像与校验数据完整性 |
| 归属与权限 | `owner`、`visibility`、`protected`、成员列表 | 用户通过 API 设置 | 控制镜像可见范围与删除保护 |
| 规格约束 | `min_disk`、`min_ram`、`disk_format`、`container_format` | 用户设置 | Nova 创建实例时进行规格校验 |
| 硬件属性 | `hw_disk_bus`、`hw_vif_model`、`hw_scsi_model`、`hw_machine_type`、`hw_rng_model` | 用户设置 | 影响 libvirt 生成的设备模型 |
| 系统标识 | `os_type`、`os_distro`、`os_require_quiesce`、`hw_qemu_guest_agent` | 用户设置 | 描述操作系统特征与代理能力 |
| 标签与业务属性 | `tags`、自定义键值对 | 用户设置 | 检索、分类、计费或平台侧业务标记 |

表 8-3 镜像元数据的主要类别

可见性是镜像多租户隔离的核心。Glance 定义了四种可见性：私有（private）镜像仅对所属项目可见；共享（shared）镜像对所属项目以及被显式授予成员资格的项目可见，接收方需要在自身项目内接受该共享后才可使用；公共（public）镜像对所有项目可见，任何项目都可以用它创建实例；社区（community）镜像对所有项目可见，但只有所属项目可以修改，社区属性用于表达“由某个组织维护并开放使用”。除此之外还有 `shared` 的细化控制：镜像所有者通过成员 API 把镜像共享给指定项目，被共享项目的成员可以看到镜像并接受或拒绝，只有接受后才真正出现在其镜像列表中。

| 可见性 | 可见范围 | 可写方 | 本项目使用情况 |
|---|---|---|---|
| private | 仅所属项目 | 所属项目 | 默认值，未主动使用 |
| shared | 所属项目与被接受的成员项目 | 所属项目 | 未使用 |
| public | 所有项目 | 所属项目 | cirros 与 ubuntu-24.04-cloud 均为 public |
| community | 所有项目可见，仅所属项目可写 | 所属项目 | 未使用 |

表 8-4 镜像可见性模型

`protected` 是另一个实用字段。被设置为受保护的镜像不允许删除，API 会返回 403；这一机制用于防止误删关键基础镜像。解除保护需要显式执行 `openstack image set --unprotected`。在公共镜像被广泛引用的情况下，保护与权限控制共同构成防误操作的第一道防线。此外，Glance 支持给镜像打标签（tag），标签是轻量级的分类标记，可以被客户端用于过滤，例如 `openstack image list --tag ubuntu`；与自定义属性相比，标签更适合表达“可枚举的分类”，属性更适合表达“带语义的参数”。

```bash
# 元数据与可见性操作示例
openstack image set --min-disk 20 --min-ram 2048 ubuntu-24.04-cloud
openstack image set --property hw_disk_bus=virtio --property hw_vif_model=virtio ubuntu-24.04-cloud
openstack image set --property os_type=linux --property os_distro=ubuntu ubuntu-24.04-cloud
openstack image set --protected ubuntu-24.04-cloud          # 防止被误删
openstack image set --unprotected ubuntu-24.04-cloud        # 解除保护后才能删除
openstack image add project cirros <TARGET_PROJECT_ID>      # 共享给指定项目（配合 shared 可见性）
openstack image list --public --tag ubuntu
```

## 8.6 镜像制作与 cloud-init 实践

公共云镜像之所以能够“开机即用”，依赖两个条件：镜像内已经安装并启用了 cloud-init（或同类初始化代理），以及 Nova 能够向实例注入初始化数据。cloud-init 是事实标准的云实例初始化程序，它在实例首次启动时执行一系列阶段：识别数据源（datasource），拉取元数据（meta-data）与用户数据（user-data），配置主机名、网络、SSH 密钥、用户与密码，执行用户脚本，最后写入完成标记。数据源主要有两种：一种是配置盘（config-drive），Nova 把一个带有 `config-2` 卷标的小型镜像挂载为光驱或磁盘，cloud-init 从中读取 `meta_data.json`、`user_data` 与 `network_data.json`；另一种是元数据服务，cloud-init 访问 `http://169.254.169.254/openstack/latest/meta_data.json`，请求经 Neutron 的元数据代理转发到 Nova 的 8775 端口。

两种数据源在本项目的两类实例上都有体现。测试实例 test-vm 创建时未开启配置盘，其公钥通过元数据服务注入：实例访问 `169.254.169.254`，请求被 DHCP 命名空间中的 iptables 规则重定向到本地 unix socket，再由 neutron-metadata-agent 转发给 Nova 的 metadata 服务，并携带共享密钥 `metadata_proxy_shared_secret` 进行校验；如果 Nova 侧的 `metadata_proxy_shared_secret` 与 `metadata_agent.ini` 中的配置不一致，实例就取不到公钥，表现为“密钥注入成功但无法登录”。三台 Kubernetes 节点则在创建时显式开启了配置盘，同时通过 `--user-data` 传入 cloud-config，用户数据随实例一起被写入配置盘，cloud-init 在首次启动时直接应用，无需依赖元数据服务的网络可达性。

本项目为 Kubernetes 节点编写的 user-data 是一份典型的 cloud-config。它设置主机名、关闭主机名保留、允许 root 登录并写入公钥，通过 `write_files` 写入 `/etc/hosts`、内核模块列表与 sysctl 参数，通过 `chpasswd` 设置 root 密码（实际工程中应避免在 user-data 中明文写密码，此处仅为实验环境复现所需，正式环境应改为密钥登录并按需禁用密码），最后通过 `runcmd` 关闭 swap、加载 `overlay` 与 `br_netfilter` 模块并应用 sysctl。这份 user-data 把“节点初始化”的静态部分提前到了首次启动阶段，后续脚本 `common.sh` 再完成 DNS、软件源、容器运行时与 Kubernetes 组件的安装，两者分工明确：前者保证节点一开机就具备正确的网络与内核参数，后者负责需要网络访问的软件安装。

```yaml
# scripts/deploy-k8s-openstack.sh 生成的 user-data（节选，敏感值已替换为占位符）
#cloud-config
hostname: k8s-master
preserve_hostname: false
manage_etc_hosts: false
disable_root: false
ssh_pwauth: true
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
      net.ipv4.ip_forward = 1
runcmd:
  - [ sh, -c, "swapoff -a; sed -i '/swap/d' /etc/fstab" ]
  - [ sh, -c, "modprobe overlay; modprobe br_netfilter; sysctl --system" ]
```

对应的创建命令会在节点虚拟机上挂载配置盘：`openstack server create --flavor k8s.node --image ubuntu-24.04-cloud --nic net-id=<网络 ID>,v4-fixed-ip=<固定 IP> --config-drive True --user-data <user-data 文件> --property role=<角色> <主机名>`。其中 `v4-fixed-ip` 指定固定地址，使节点在创建时就获得规划好的 `192.168.100.101` 至 `192.168.100.103`；`--config-drive True` 触发配置盘注入；`--property` 设置实例属性便于检索。创建完成后，脚本通过 SSH 探测 `cloud-init status` 是否到达 done 或 error，确认初始化完成后再开始安装 Kubernetes 组件；在 QEMU 软件模拟环境下，这一等待可能长达十余分钟。

制作一个可供 OpenStack 使用的自定义镜像，一般遵循以下步骤，每一步都对应着实践中容易踩到的坑。第一步是准备基础云镜像，优先选择官方发布的 cloud image（例如 Ubuntu Cloud Images、Debian Cloud Images、cirros），这类镜像已内置 cloud-init、cloud 用户与 SSH 公钥注入逻辑；本项目使用的 `ubuntu-24.04-cloudimg-amd64.img` 即为官方 qcow2 云镜像，cirros 0.6.2 是用于连通性验证的微型镜像。第二步是按需定制，可以启动一台临时实例安装软件包、调整配置，然后对实例执行清理：删除 SSH 主机密钥、清空 `/etc/machine-id`、执行 `cloud-init clean --logs`、清空日志与命令历史、删除临时文件与用户。第三步是生成镜像文件，可以用 `openstack server image create` 对实例做快照（需要 Glance 与 Nova 配合），也可以在实例关机后用 `qemu-img convert` 从实例磁盘导出并压缩。第四步是上传与标注元数据，指定正确的 `disk_format`、`container_format`、`min_disk`、`min_ram`、硬件属性与可见性，并核对校验值。第五步是在目标 flavor 上启动测试实例，验证登录、网络、时间同步与 cloud-init 日志（`/var/log/cloud-init-output.log`）。

驱动方面的关键点是 virtio。virtio 是半虚拟化设备框架，虚拟机内的驱动与宿主机 QEMU/Hypervisor 协作，以更少的模拟开销完成磁盘、网络、内存气球等 I/O，Linux 内核自 2.6 起内置 virtio 驱动，现代发行版云镜像默认都会以 virtio 方式挂载根盘；Windows 镜像则需要在制作时注入 virtio-win 驱动，否则会出现“安装程序找不到磁盘”的经典问题。本环境使用 QEMU 软件模拟（无 KVM），virtio 带来的性能收益依然存在，因此在自定义镜像时显式声明并验证 virtio 设备是有价值的工程习惯。此外，镜像中的根分区应能在更大规格的 flavor 上自动扩展（cloud-init 的 growpart 模块），否则用 20 GB flavor 启动一个 3.5 GB 的镜像时，根文件系统仍只有 3.5 GB，剩余空间无法使用。

## 8.7 与 Nova、Cinder 的协作

镜像最终要服务于实例创建，因此 Glance 与 Nova 的协作方式最值得深入。Nova 在 `/etc/nova/nova.conf` 中通过 `[glance] api_servers = http://192.168.43.5:9292` 指定 Glance 地址，通过 `[libvirt] images_type = qcow2` 指定实例磁盘的格式。当创建实例时，nova-compute 会向 Glance 请求镜像数据，并把结果保存到实例目录的 `_base` 子目录中，文件名以镜像与容量信息标识；随后在实例目录 `instances/<实例 UUID>/` 下创建 qcow2 覆盖层 `disk`，该覆盖层以 `_base` 中的镜像文件为后端文件。实例运行时，所有读操作优先命中只读的基础镜像，写操作触发写时复制，新簇被分配到覆盖层中。同一台主机上使用同一镜像创建的多个实例共享同一个基础文件，这既节省磁盘空间，也加快了第二次及以后的实例创建速度——因为基础文件已存在，无需再次从 Glance 下载。

```bash
# 观察实例磁盘与基础镜像的叠加关系
ls -lh /var/lib/nova/instances/_base/                 # 基础镜像文件（只读层）
ls -lh /var/lib/nova/instances/<INSTANCE_UUID>/       # disk、disk.info、libvirt.xml 等
qemu-img info --backing-chain /var/lib/nova/instances/<INSTANCE_UUID>/disk
virsh list --all
virsh dumpxml <INSTANCE_UUID> | grep -E "source file|driver type|backingStore" -n
```

如果 `images_type` 被设置为 `raw` 或 `flat`，Nova 的行为会变成把镜像直接下载或转换为原始磁盘文件，每个实例独立持有一份完整磁盘，启动路径更短但空间占用更大，也不再共享基础文件。本项目保持 qcow2 这一默认选择，它与“多台同镜像实例”的使用方式契合。Nova 还支持镜像缓存（image cache）机制，可以把基础镜像提前缓存到本地并由周期性任务清理，但本项目未启用该机制，`_base` 中的基础文件是在首次使用该镜像创建实例时按需生成的。

镜像在实例生命周期中还会被多次使用。重建实例（rebuild）会用指定镜像替换实例根盘，要求镜像与实例当前状态兼容，否则可能因分区或引导方式不同而无法启动；创建实例快照（`openstack server image create`）会把实例磁盘在某个时刻的完整状态写入 Glance 成为新镜像，需要实例处于运行或关机状态并配合 Glance 完成写入；挂起实例（shelve）在概念上会把实例磁盘转为镜像保存，以便释放计算资源，属于需要通过 Glance 配合的流程，本项目未对 shelve 做过验证，建议在需要时先在测试实例上确认行为。这些场景的共同要求是：镜像状态必须为 `active`，否则 Nova 会以“镜像不可用”为由拒绝执行。

与 Cinder 的协作对本项目而言属于“已理解但未部署”的部分。当 Cinder 部署后，创建带镜像来源的卷（`openstack volume create --image <镜像> --size <容量>`）会由 Cinder 的卷服务通过 Glance API 下载镜像数据并写入卷，或者借助镜像缓存、克隆优化减少下载量；此后实例可以直接引导自该卷，也可以继续由镜像引导再挂载云硬盘。本项目的主机磁盘未预留独立分区或 LVM 卷组，因而未部署 Cinder，实例仅使用 flavor 定义的本地根盘。如果后续扩展，建议按“准备独立磁盘或分区—创建卷组—安装 cinder-api、scheduler、volume 并配置 LVM 后端—在 Glance 中按需启用 cinder 或 rbd 后端”的顺序推进，其中最后一步应谨慎评估：同时存在文件后端与块存储后端时，镜像位置与存储后端选择的组合会带来额外的运维复杂度。

## 8.8 工程实践：容量、排障与安全

镜像管理与容量规划密不可分。本项目主机根分区 30 GB，`/var` 分区约 9.8 GB，若把镜像与实例磁盘都放在默认位置，几个 20 GB 的实例就会耗尽空间。解决方案是把 `/var/lib/glance/images` 与 `/var/lib/nova/instances` 都通过 bind mount 指向 `/data`，并写入 fstab 持久化。这样做使 Glance 与 Nova 完全无感知地使用更大分区，服务配置无需修改；代价是挂载顺序必须可靠，如果 `/data` 挂载失败，服务会写入根分区上的空目录，排查时会看到“镜像或实例磁盘莫名消失”。因此建议在变更 fstab 后执行一次重启演练，并用 `df -h /var/lib/glance/images /var/lib/nova/instances` 确认挂载已经生效。

第二个工程要点是接入层的请求体限制。本项目在 Horizon 中上传较大镜像时曾遇到前端报出 `TypeError: Cannot read properties of undefined (reading 'data')` 的错误，表面上看是前端脚本异常，实际原因是 httpd 以 413 拒绝了上传请求，而前端没有正确处理该错误。根因链是：Horizon 的后端把浏览器上传的镜像代理到 Glance，而 httpd 默认对请求体大小有限制，超出后返回 413；修复方法是在 dashboard 的虚拟主机配置中加入 `LimitRequestBody 0` 与 `WSGIChunkedRequest On`，前者取消单请求体大小上限，后者允许分块传输编码的上传请求。排查此类问题的正确顺序是：先看 httpd 的访问日志确认是否存在 413，再检查虚拟主机配置，最后才怀疑 Glance 或镜像本身。命令行客户端直接连接 Glance 的 9292 端口，不经过 httpd，因此同样的镜像用命令行上传可能完全正常，这一对比可以作为快速判断故障位置的依据。

第三个工程要点是镜像来源的可靠性。本项目导入 cirros 镜像时遇到过官方下载站不稳定、部分镜像源返回伪 HTML 页面的情况，部署脚本的处理方式是依次尝试三个下载地址，并检查下载文件大小是否大于 5 MB 才认定下载成功，随后再执行导入。这一做法体现了镜像获取的两个原则：源不可靠时要有多源回退，下载完成后要做基本校验（大小、格式、摘要），不能把“HTTP 200”当作“下载成功”。同样的原则适用于 Ubuntu 云镜像；在离线环境中，建议把镜像文件与校验值一并归档，并记录来源与版本。

第四个工程要点是可观测与管理入口。CloudOps 云管平台的镜像列表通过 `os_client.images()` 调用 Glance 的 `GET /v2/images?limit=100` 接口，提取 `id`、`name`、`status`、`size`、`disk_format`、`visibility` 与创建时间，按名称排序后返回给前端，用于创建虚拟机时的镜像选择。需要注意该接口只取单页最多 100 条记录，若镜像数量超过 100，需要结合 `next` 链接分页处理，这属于当前实现的已知边界；同时它没有返回 `min_disk`、`min_ram` 与校验值，若前端需要展示更完整的元数据，可以直接读取详情接口。

| 现象 | 可能原因 | 排查与处理方法 |
|---|---|---|
| Horizon 上传大镜像失败，前端报脚本异常 | httpd 返回 413，前端未处理 | 查看 `openstack-dashboard-access_log` 是否有 413；在虚拟主机配置中加 `LimitRequestBody 0` 与 `WSGIChunkedRequest On` |
| 镜像长期处于 `queued` | 只创建了记录，数据上传未完成或中断 | 补上传 `PUT /v2/images/{id}/file`，或删除后重新创建 |
| 镜像变为 `killed` | 上传中断、校验值不匹配、存储空间不足或写入失败 | 查看 `/var/log/glance/api.log`，检查 `/data` 剩余空间与目录权限 |
| 删除镜像返回 403 | 镜像处于 `protected` 状态或角色权限不足 | `openstack image set --unprotected <镜像>` 后再删除 |
| 创建实例报镜像不可用 | 镜像不是 `active`、所属项目不可见、`min_disk` 或 `min_ram` 超限 | `openstack image show` 核对状态与可见性；核对 flavor 规格 |
| 实例启动失败且日志提示格式错误 | `disk_format` 与文件实际格式不符、文件损坏 | `qemu-img info` 检查真实格式；`qemu-img check` 校验完整性 |
| 上传成功但实例内磁盘容量未扩展 | 镜像未安装或未启用 growpart，根分区未自动扩展 | 制作镜像时安装 cloud-init 与 cloud-utils-growpart，启动后检查 `df -h` |
| 磁盘空间告警 | 镜像与实例磁盘写入根分区 | `df -h` 与 `mount` 确认 bind mount 生效，必要时清理无用镜像 |

表 8-5 镜像相关常见故障与处理方法

安全方面，镜像是最容易被忽视的攻击面之一。公共镜像对所有项目可见，如果镜像中残留了制作人的 SSH 公钥、密码、历史命令、临时证书或私有软件源凭据，任何使用该镜像的实例都会继承这些敏感信息，因此制作镜像前的清理步骤必须严格执行。对于生产环境，建议只允许管理员角色创建与修改 `public` 可见性的镜像，普通项目只能使用 `private` 或 `shared` 镜像；对关键镜像设置 `protected`；对上传的数据做摘要校验并记录来源；把 Glance 的存储目录权限收紧到 `glance` 用户，配置文件权限保持 `640`；同时结合 `glance` 数据库的备份策略，确保镜像元数据与镜像文件能够一致恢复。日志方面，Glance 日志记录了每次创建、上传、更新、删除的操作者与对象，配合 Keystone 的审计信息，可以还原镜像的完整变更历史。

## 本章小结

本章围绕 Glance 的目标——让镜像“存得住、找得到、验得真、用得对”——展开分析。首先确立了镜像数据与镜像元数据的分离：数据由 `glance_store` 写入存储后端，元数据由 Glance API 维护在 `glance` 数据库中；随后比较了 qcow2 与 raw 的结构差异，说明了 `disk_format`、`container_format`、`size`、`virtual_size`、`min_disk`、`min_ram` 等字段的含义，以及 `qemu-img` 在格式检查与转换中的作用。在架构部分，说明了 glance-registry 弃用后 glance-api 单进程形态下的四层结构与 `glance_store` 后端抽象，并逐项解读了本项目的 `glance-api.conf`。在流程部分，以图 8-1 的状态机串起创建记录、上传数据、暂存校验与激活的过程，解释了校验值与 `killed` 状态的由来，并补充了镜像导入接口。在元数据部分，梳理了系统字段、规格约束、硬件属性与标签的用途，剖析了 public、private、shared、community 四种可见性以及 `protected` 的保护作用。在实践部分，结合测试实例与 Kubernetes 节点的两种镜像注入方式说明了 cloud-init 的数据源机制，讨论了 virtio 与根分区扩展对镜像制作的要求，最后从 Nova 的 `_base` 与覆盖层结构出发解释了 qcow2 镜像在实例创建中的使用方式，并给出了容量、413 错误、来源校验与安全清理等工程经验。

## 思考与实践

1. 说明为什么一个声明为 20 GiB 的 qcow2 镜像实际只占用数百兆字节，而基于它创建的实例在写入数据后占用空间逐渐增大；如果 `images_type` 改为 `raw`，同一镜像创建的多个实例在磁盘占用与首次启动耗时上会有什么变化？
2. 某镜像在命令行上传成功，但在 Horizon 上传同一文件时失败且前端提示脚本异常。请根据第八章的分析列出完整的排查步骤，并说明为什么两者行为不同。
3. 结合 cloud-init 的两种数据源，解释 test-vm（未开启配置盘）与 Kubernetes 节点（开启配置盘）在公钥注入路径上的差异；如果实例拿不到公钥，应依次检查哪些配置与日志？
4. 实践：使用 `qemu-img info` 与 `qemu-img convert` 将一个 raw 格式测试镜像转换为压缩的 qcow2，导入 Glance 并在 `m1.tiny` 规格上启动实例，记录 `min_disk` 校验对创建结果的影响，最后核对镜像的 `checksum` 与本地磁盘摘要是否一致。
5. 实践：阅读 `platform/backend/os_client.py` 中的 `images()` 方法，指出它只取了哪些字段、存在哪些分页局限；假设前端需要按 `min_disk` 过滤镜像，请给出扩展该接口的实现思路。

