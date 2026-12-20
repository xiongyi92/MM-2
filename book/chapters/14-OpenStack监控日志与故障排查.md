# 第 14 章 OpenStack 监控日志与故障排查

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

前面各章分别介绍了 OpenStack 各组件的架构、配置与数据面，但真实运维中最常面对的并不是"如何部署"，而是"出问题了怎么快速定位"。一个单机 All-in-One 环境同时运行着七个 MariaDB 数据库、一个 RabbitMQ、一个 Memcached、十余个 systemd 服务、四个 Neutron 代理与一个 httpd 进程组，任何一环异常都可能以"实例起不来""控制台打不开""网络不通"这类笼统现象呈现。能够把这些现象快速收敛到具体组件、具体日志行、具体配置项，是平台工程师的核心能力。

本章围绕"可观测性"与"排障方法"两条主线展开。可观测性方面，本环境包含三层数据：其一是日志，包括各 OpenStack 服务自行写入的文件日志、systemd 捕获的 journald 日志、基础组件日志与 Web 访问日志；其二是指标，由 node_exporter、openstack-exporter、blackbox_exporter 采集并由 Prometheus 存储、Alertmanager 告警、Grafana 展示；其三是平台侧的统一视图，由 CloudOps 的日志中心、告警管理、监控采样与主机 Agent 提供。排障方法方面，本章提出"分层确认、证据优先、先通后优"的系统化流程，并针对服务无法启动、实例进入 ERROR、网络不通、认证失败、镜像上传失败五类高频故障给出可执行的检查顺序与判据。

**学习目标**

1. 掌握本环境全部关键日志的位置与用途，理解文件日志与 journald 日志的分工，能够用 `journalctl` 与 `tail` 高效检索。
2. 掌握 MariaDB、RabbitMQ、Memcached、Open vSwitch 与 systemd 单元的健康检查方法，能够判断基础服务是否处于可用状态。
3. 理解 openstack-exporter 的部署形态、指标语义与受限项，掌握 Prometheus 抓取目标、告警规则与 Grafana 仪表盘的对应关系。
4. 掌握"分层确认、分段验证"的系统化排障方法，能够把"不通"类现象拆解为若干可验证的假设。
5. 能够独立处理服务起不来、实例 ERROR、网络不通、认证失败、镜像上传失败五类故障，并给出预防措施。
6. 了解 CloudOps 日志中心与告警、采样模块如何把主机侧证据汇聚为统一视图，并能够结合项目真实踩坑案例进行复盘。

**关键词**：可观测性；journald；MariaDB；RabbitMQ；Memcached；openstack-exporter；Prometheus；Alertmanager；Grafana；blackbox_exporter；故障排查；根因分析

## 14.1 日志体系与可观测性总览

### 14.1.1 三类日志来源

本环境的日志可以按"产生方式"分为三类。第一类是 OpenStack 服务自行管理的文件日志：Keystone 通过 `log_dir = /var/log/keystone` 写入 `keystone.log`；Glance 通过 `log_file = /var/log/glance/api.log` 写入单个文件；Nova 通过 `log_dir = /var/log/nova` 为 `nova-api`、`nova-scheduler`、`nova-conductor`、`nova-compute` 等进程分别生成同名日志；Neutron 在 `neutron.conf` 中配置 `log_file = /var/log/neutron/server.log`，各代理也各自写入 `/var/log/neutron/` 下的日志；Placement 与 httpd 同样有各自的日志目录。这类日志的优点是结构化程度高、按组件隔离清晰，缺点是"绕过 systemd 直接写文件"，`journalctl` 只能看到进程的标准输出与退出信息，看不到详细的业务日志。第二类是 systemd 捕获的 journald 日志：所有由 systemd 管理的单元（包括 MariaDB、RabbitMQ、Memcached、libvirtd、openvswitch、ovs-provider、cloudops-agent 等）的标准输出、错误输出与退出码都会进入 journald，适合排查"服务为什么起不来""退出码是什么""OOM 是否被杀"这类进程级问题。第三类是内核与系统日志：`/var/log/messages` 由 rsyslog 汇总，libvirt 与 OVS 的底层错误、内核的 conntrack 表满、OOM Killer 记录通常出现在这里；`/var/log/secure` 与 `audit` 相关日志则记录登录与权限变更。

| 组件 / 类别 | 日志位置 | 主要关注点 |
|---|---|---|
| Keystone | `/var/log/keystone/keystone.log` | 认证失败、Token 签发、Fernet 密钥加载、数据库连接 |
| Glance | `/var/log/glance/api.log` | 镜像上传/下载、后端存储写入、数据库错误 |
| Nova API / Scheduler / Conductor | `/var/log/nova/nova-api.log`、`nova-scheduler.log`、`nova-conductor.log` | API 请求、调度决策（NoValidHost）、数据库与 RPC 错误 |
| Nova Compute | `/var/log/nova/nova-compute.log` | 实例启动失败、libvirt/QEMU 错误、镜像下载、端口绑定 |
| Neutron Server | `/var/log/neutron/server.log` | API 校验、插件异常、端口/路由状态变更 |
| Neutron Agents | `/var/log/neutron/openvswitch-agent.log`、`l3-agent.log`、`dhcp-agent.log`、`metadata-agent.log` | 流表下发、命名空间创建、dnsmasq 异常、元数据代理失败 |
| Placement | `/var/log/placement/`（及 httpd 错误日志） | 数据库连接、迁移、资源分配查询 |
| Horizon | `/var/log/httpd/openstack-dashboard-error_log`、`openstack-dashboard-access_log` | WSGI 异常、静态资源 404、上传 413、登录与重定向 |
| Keystone / Placement WSGI | httpd 错误日志与各自服务日志 | `Listen 5000/8778` 未加载、WSGI 守护进程启动失败 |
| 基础服务 | `journalctl -u mariadb`、`-u rabbitmq-server`、`-u memcached`、`-u openvswitch` | 启动失败、认证失败、内存与文件描述符限制 |
| 系统与内核 | `/var/log/messages`、`journalctl -k` | libvirt/QEMU 报错、libvirt 权限、OOM、conntrack 表满 |
| 部署脚本 | `/var/log/openstack-aio-*.log`、`/var/log/deploy-monitoring-*.log` | 每一步的执行输出与失败原因 |
| 平台与 Agent | CloudOps 审计/日志中心、`journalctl -u cloudops-agent` | 操作留痕、主机指标采集、告警通知 |

### 14.1.2 日志排查的基本方法

日志排查的关键是"先缩小时间窗口，再缩小组件范围"。很多故障在发生瞬间会在多个组件留下痕迹，但由于排查往往滞后，日志中混杂着大量正常请求，直接 `tail` 容易淹没关键信息。推荐的做法是：第一，明确故障发生的大致时间点，用 `journalctl --since "2026-12-19 10:00:00" --until "10:10:00"` 或 `tail -n 500` 限定范围；第二，按"症状对应的组件"优先看最可能的日志，例如实例创建失败优先看 `nova-compute.log` 与 `nova-scheduler.log`，登录失败优先看 `keystone.log` 与 httpd 错误日志；第三，关注日志中的错误级别与关键词，如 `ERROR`、`Traceback`、`NoValidHost`、`Unable to find`、`413`、`401`、`Timeout`；第四，把日志与配置、状态命令交叉印证，避免仅凭一行报错下结论。此外，服务日志的 `DEBUG` 级别在本项目中未开启（默认 `INFO` 左右），若需要更详细的上下文，可在维护窗口临时调低日志级别并重启对应服务，排障完成后必须恢复，以免日志量激增占用磁盘。

### 14.1.3 日志容量与清理纪律

日志既是证据，也是磁盘吞食者。本环境的根分区只有 30 GB，而 `/var/log` 下同时存在 OpenStack 服务日志、httpd 访问日志、libvirt/QEMU 日志、`/var/log/messages` 以及部署脚本生成的 `/var/log/openstack-aio-*.log` 与 `/var/log/deploy-monitoring-*.log`。其中部署日志与应用日志多数不参与自动轮转，长时间运行后单项即可达到数百 MB；`/var/log/libvirt/qemu/` 下每个实例的日志在实例删除后也不会自动消失。因此需要建立清理纪律：一是定期用 `du -sh /var/log/*`、`du -sh /var/log/libvirt/qemu` 与 `df -h /` 检查占用；二是确认 `/etc/logrotate.d/` 中相关配置已生效，必要时用 `logrotate -d` 预演；三是清理时遵循"先归档后删除"，对尚未复盘的故障日志先 `tar czf` 备份到 `/data` 再清空，避免把唯一的根因证据删掉；四是把磁盘水位与 `HostDiskSpaceLow` 告警一起看待，告警触发时首先检查是否是日志或 QEMU 进程把根分区写满，因为磁盘写满会连锁导致 MariaDB 写入失败、服务无法启动等更复杂的故障。

## 14.2 journald 与日志查看方法

### 14.2.1 journalctl 的常用姿势

journald 统一收集 systemd 单元的日志，是排查"服务起不来"的第一工具。常用选项包括：`-u <unit>` 指定单元，`-p err` 只看错误及以上级别，`-n 100` 看最近 100 行，`-f` 持续跟踪，`--since`/`--until` 限定时间窗，`-o json-pretty` 输出完整结构化字段（含 `_PID`、`_EXIT_CODE`、`_SYSTEMD_UNIT` 等），`--disk-usage` 查看占用，`--vacuum-time=7d` 清理旧日志。`systemctl status <unit>` 的输出尾部实际上就是最近若干行 journald 日志，因此它常常能第一时间给出"为什么退出"的线索，例如 `status=1/FAILURE`、`Main process exited, code=exited`、`Failed with result 'exit-code'`、`start request repeated too quickly`。需要强调的是，对于配置了 `log_file` 或 `log_dir` 的 OpenStack 服务，journald 中通常只有启动阶段的输出，业务错误必须去文件日志里找。

```bash
# 服务状态与最近日志
systemctl status openstack-nova-compute --no-pager
journalctl -u openstack-nova-compute -n 80 --no-pager
journalctl -u httpd -p err --since "today" --no-pager

# 排查"反复重启"（start-limit-hit）
journalctl -u neutron-openvswitch-agent --since "-30min" | grep -E "Failed|Started|Stopped|start request"

# 查看内核与 OOM 记录
journalctl -k --since "-1h" | grep -iE "oom|conntrack|kvm|libvirt"
journalctl --disk-usage

# 文件日志的常用检索
tail -f /var/log/nova/nova-compute.log
grep -nE "ERROR|Traceback|NoValidHost" /var/log/nova/nova-scheduler.log | tail -20
grep -n "413" /var/log/httpd/openstack-dashboard-access_log | tail -10
```

### 14.2.2 journald 的容量与持久化

journald 的日志默认保存在 `/run/log/journal`（内存）或 `/var/lib/systemd/journal`（磁盘，取决于 `/etc/systemd/journald.conf` 的 `Storage` 设置）。在默认配置下，若未持久化，主机重启后 journald 日志会丢失，只保留本次启动以来的记录；而文件日志则持久保存在 `/var/log` 下。这一差异在"重启后查询重启前的报错"时尤为关键：若需要保留上次启动的 journald 日志，应把 `Storage` 设为 `persistent` 并适当限制 `SystemMaxUse`，例如 500M，以免挤占本就紧张的根分区。本项目曾在部署与验证过程中依赖 `/var/log/messages` 与文件日志定位 libvirt/QEMU 问题，原因正是这些日志持久化且覆盖面广；对于 cloudops-agent 这类只有 journald 日志的单元，则应在故障发生后及时导出 `journalctl -u cloudops-agent -n 200 --no-pager` 的输出，避免被后续日志覆盖。

## 14.3 基础服务健康检查

### 14.3.1 MariaDB：数据可用性的地基

MariaDB 10.5.24 承载七个数据库：`keystone`（身份与服务目录）、`glance`（镜像元数据）、`placement`（资源库存）、`nova_api`（API 层与 instance mappings）、`nova` 与 `nova_cell0`（实例与 cell）、`neutron`（网络资源）。数据库不可用时，所有 API 服务都会在日志中报连接错误或认证错误，但根因只有一个。检查方法分三层：进程层用 `systemctl is-active mariadb` 与 `journalctl -u mariadb -n 50`；连接层用 `mysqladmin --protocol=socket -uroot ping`（返回 `mysqld is alive`）与 `mysql --protocol=socket -uroot -e "SHOW DATABASES;"` 确认七个库存在；运行层用 `mysql --protocol=socket -uroot -e "SHOW GLOBAL STATUS LIKE 'Threads_connected'; SHOW GLOBAL VARIABLES LIKE 'max_connections';"` 确认连接数未逼近 `max_connections`（本项目配置为 1000）。由于 `/etc/my.cnf.d/openstack.cnf` 把 `bind-address` 设为 `192.168.43.5`，各服务通过管理网地址连接数据库，因此当管理网地址变化或 MariaDB 仅监听回环时，会出现"本机 mysql 命令正常、OpenStack 服务却报连接失败"的现象。若怀疑慢查询或锁等待，可执行 `SHOW FULL PROCESSLIST` 观察长时间处于 `Locked` 或 `Sending data` 的会话，并用 `SHOW ENGINE INNODB STATUS` 查看最近死锁；在本项目中，数据库本身通常不是性能瓶颈，真正需要警惕的是磁盘写满、误删库与未备份，因此运维上应保证清理操作前先备份，例如 `mysqldump --protocol=socket -uroot --single-transaction --databases keystone glance placement nova_api nova nova_cell0 neutron > /data/backup/openstack-db-<date>.sql`，并在恢复演练中验证备份可用。

### 14.3.2 RabbitMQ：RPC 总线的健康

RabbitMQ 3.9.23 承载 Nova、Neutron、Glance 的事件与 RPC 通信，队列积压或消费者掉线会直接表现为"操作提交了但一直没有结果"，例如创建实例后长期停在 BUILD。检查方法包括：`rabbitmqctl status` 查看节点与运行状态；`rabbitmqctl list_vhosts`、`rabbitmqctl list_users` 确认用户与权限；`rabbitmqctl list_queues name messages messages_ready messages_unacknowledged consumers` 查看各队列的积压与消费者数量；`rabbitmqctl list_connections` 查看客户端连接来源。本项目在部署脚本中启用了 `rabbitmq_management` 插件，管理页面监听 `15672` 端口，CloudOps 后台也使用 `RMQ_URL=http://192.168.43.5:15672` 与该管理 API 对接，用于展示队列、连接并支持创建、清空、删除队列。若 `nova-compute` 的 `consumers` 为 0，说明计算节点没有连上 RabbitMQ，可能是 `transport_url` 中的用户名口令错误、vhost 不对，或 `rabbitmq-server` 刚重启导致客户端尚未重连；用 `journalctl -u rabbitmq-server -n 80` 与 `nova-compute.log` 中的 `AMQP` 关键字可以交叉验证。

### 14.3.3 Memcached 与 OVS

Memcached 1.6.22 一方面为 Keystone 提供 Token 缓存，另一方面为 Horizon 提供 Django 会话存储，其启动参数在 `/etc/sysconfig/memcached` 中配置为 `OPTIONS="-l 127.0.0.1,192.168.43.5 -m 512 -c 4096"`，即同时监听回环与管理网、分配 512 MB 内存、最多 4096 个连接。检查方法为 `echo stats | nc 127.0.0.1 11211` 或 `systemctl status memcached`，重点观察 `curr_items`、`bytes`、`evictions` 与 `curr_connections`。本书前文说明过，Memcached 重启会导致所有 Horizon 会话失效，并在短时间内使 Token 校验退化到直连 Keystone，表现为"CLI 变慢但可用、Web 控制台需重新登录"，识别这一组合症状可避免误判。Open vSwitch 的检查则以 `systemctl status openvswitch`、`ovs-vsctl show`、`ovs-ofctl dump-flows br-int` 为主，详细方法已在第 12 章讨论，此处不再重复。

```bash
# 基础服务"一眼看全"
systemctl is-active mariadb rabbitmq-server memcached openvswitch httpd \
  openstack-glance-api openstack-nova-api openstack-nova-scheduler \
  openstack-nova-conductor openstack-nova-compute neutron-server \
  neutron-openvswitch-agent neutron-dhcp-agent neutron-l3-agent \
  neutron-metadata-agent ovs-provider

# MariaDB
mysqladmin --protocol=socket -uroot ping
mysql --protocol=socket -uroot -e "SHOW DATABASES;" | tr '\n' ' '; echo

# RabbitMQ
rabbitmqctl list_queues name messages consumers | sed -n '1,20p'
curl -s -u guest:<RMQ_GUEST_PASS> http://127.0.0.1:15672/api/overview | head -c 200

# Memcached
echo stats | nc -w1 127.0.0.1 11211 | grep -E 'uptime|curr_items|bytes|evictions'

# 端口总览：API、数据库、消息、缓存、Web
ss -lntp | grep -E ':(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)\b'
```

## 14.4 openstack-exporter 与 Prometheus 监控栈

### 14.4.1 采集架构

本项目的可观测性栈由 `scripts/deploy-monitoring.sh` 一键部署，包含 Prometheus 2.53.3（9090）、Alertmanager 0.26.0（9093）、Grafana 9.2.10（3000）、node_exporter 1.7.0（9100）、blackbox_exporter 0.24.0（9115）与 openstack-exporter 1.7.0（9180）。其中 openstack-exporter 是官方 Go 二进制，以 `prometheus` 用户运行在独立的 systemd 单元中，通过 `/etc/openstack-exporter/clouds.yaml`（权限 640，属主 `root:prometheus`）中的 `admin` 凭据向 Keystone 认证，再以 REST API 方式遍历 Nova、Neutron、Glance、Placement、Keystone 的资源，输出以 `openstack_` 为前缀的指标。

```text
                         ┌─────────────────────────────────────────┐
                         │           Prometheus :9090              │
                         │  scrape 30s（exporter 60s）/ 保留 15 天   │
                         └───┬──────────┬──────────┬──────────┬────┘
                             │          │          │          │
              ┌──────────────┘          │          │          └──────────────┐
              ▼                         ▼          ▼                         ▼
   ┌────────────────────┐   ┌──────────────────┐ ┌──────────────────┐ ┌──────────────────┐
   │ node_exporter:9100 │   │ openstack-exporter│ │ blackbox_exporter│ │ prometheus 自身   │
   │ 主机 CPU/内存/磁盘  │   │ :9180（60s）      │ │ :9115 /probe     │ │ :9090            │
   └────────────────────┘   └─────────┬────────┘ └────────┬─────────┘ └──────────────────┘
                                      │ OpenStack API     │ HTTP / TCP 探测
                                      ▼                   ▼
                         Keystone:5000 / Nova:8774   HTTP: 5000/v3、8774/v2.1、8778、
                         Neutron:9696 / Glance:9292  9292、9696、/dashboard/auth/login/
                         Placement:8778              TCP :3306、5672、11211、6080、127.0.0.1:6640

   Prometheus ──(规则评估)──► Alertmanager :9093（默认仅 UI 展示）
   Grafana :3000 ──(数据源 http://127.0.0.1:9090)──► Prometheus
```

*图 14-1 OpenStack 单节点监控采集架构（ASCII 示意）*

这一架构有两个值得注意的设计。第一，openstack-exporter 不直连数据库，而是走 OpenStack 公有 API，因此它反映的是"用户视角的资源状态"，与 `openstack` CLI 的结论一致，避免了绕过 API 层权限与缓存逻辑带来的偏差。第二，exporter 启动时通过参数禁用了未部署服务（`volume`、`object-store`、`load-balancer`、`container-infra`、`dns`、`baremetal`、`gnocchi`、`database`、`orchestration`）以及两个会报错的指标：`nova-running_vms`（无 KVM 时 `cpu_info` 为空导致解析异常）与 `nova-security_groups`（Nova 的 `os-security-groups` 接口返回 404，安全组已由 Neutron 指标覆盖）。这些参数不是"裁剪功能"，而是让采集器与本环境实际部署的服务范围对齐，避免产生无意义的目标失败与告警噪声。

### 14.4.2 指标、目标与告警

Prometheus 共抓取 14 个目标：自身 1 个、node_exporter 1 个、openstack-exporter 1 个、blackbox HTTP 探测 6 个（Keystone、Nova、Placement、Glance、Neutron、Horizon 登录页）、blackbox TCP 探测 5 个（MariaDB、RabbitMQ、Memcached、noVNC、OVSDB）。其中 HTTP 探测接受 `200`、`300`、`401` 三种状态码，因为 Glance 根路径返回 300、未认证 API 返回 401 都说明服务在监听；时序数据保留 15 天，`/etc/default/prometheus` 中开启了 `--web.enable-lifecycle` 以便热加载。告警规则共 3 个规则组 10 条，是最需要在排障时结合查看的"第一手结论"。

| 规则组 | 告警名称 | 表达式要点 | 持续时间 | 级别 |
|---|---|---|---|---|
| openstack.yml | `OpenStackExporterDown` | `up{job="openstack-exporter"} == 0` | 3m | critical |
| openstack.yml | `OpenStackServiceDown` | 五个 `openstack_*_up == 0` 之一 | 3m | critical |
| openstack.yml | `OpenStackNovaAgentDown` | `openstack_nova_agent_state == 0` | 2m | warning |
| openstack.yml | `OpenStackNeutronAgentDown` | `openstack_neutron_agent_state == 0` | 2m | warning |
| host.yml | `NodeExporterDown` | `up{job="node"} == 0` | 2m | critical |
| host.yml | `HostHighCpuLoad` | CPU 使用率超过 90% | 10m | warning |
| host.yml | `HostMemoryLow` | 可用内存低于 10% | 5m | warning |
| host.yml | `HostDiskSpaceLow` | 根分区可用低于 15% | 5m | warning |
| host.yml | `HostFilesystemReadOnly` | `node_filesystem_readonly == 1` | 1m | critical |
| blackbox.yml | `EndpointProbeFailed` | `probe_success == 0` | 2m | critical |

对排障而言，这十条规则的价值在于"秒级缩小范围"：若 `OpenStackServiceDown` 触发，可直接执行 `openstack_nova_up`、`openstack_neutron_up` 等查询判断具体是哪一个 API 不可用；若 `OpenStackExporterDown` 与 `OpenStackServiceDown` 同时触发，则更可能是认证凭据或网络问题导致 exporter 本身失败，而非五个服务同时宕机；若仅有 `EndpointProbeFailed` 而 `openstack_*_up` 正常，说明某个探测端口的可用性下降但业务 API 仍然正常，例如 noVNC 的 6080 端口异常只影响控制台。Grafana 的 `openstack-aio` 仪表盘（29 个面板）把这些指标按"概览、计算、网络、主机资源、可用性探测"组织，适合巡检使用；`Node Exporter Full`（面板 28 个）则提供更细的主机视角。需要注意的是，当前 Alertmanager 只配置了默认接收器 `default`，告警只在 9093 页面可见，外部通知渠道（邮件、企业微信、钉钉）需另行配置；CloudOps 的通知管理模块通过其告警历史与 Webhook 能力补上了这一环，详见第 14.8 节。排障时最常用的几个查询可以直接在 Prometheus 页面或 API 中执行，用来把告警名称还原成具体对象：

```promql
up == 0                                    # 哪些抓取目标不可达
probe_success == 0                         # blackbox HTTP/TCP 探测失败项
openstack_nova_up == 0                     # Nova API 是否可用（其余服务同名模式）
openstack_neutron_agent_state == 0         # Neutron 代理是否 alive
node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"} < 0.15
node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes < 0.10
```

## 14.5 系统化排障方法论

### 14.5.1 五层模型

面对"实例起不来"或"页面打不开"这类复合故障，最忌讳的是"看到什么报错就改什么配置"。本章推荐使用"五层模型"自外向内逐层确认：第一层是入口与网络，确认管理机能到达主机、目标端口在监听或被映射；第二层是进程与服务，确认相关 systemd 单元为 active、未处于反复重启；第三层是依赖与中间件，确认 MariaDB、RabbitMQ、Memcached 可用；第四层是认证与配置，确认 Keystone 可认证、服务账号口令与配置文件权限正确；第五层是业务与数据面，即具体的 API 调用、调度结果、端口绑定与网络转发。每一层只回答"是否正常"这一件事，并在正常后向下一层推进，避免在同一时间尝试多个变量。

| 层次 | 检查目标 | 典型命令 | 异常时的落点 |
|---|---|---|---|
| 入口与网络 | 端口监听、映射、路由可达 | `ss -lntp`、`curl`、`iptables -t nat -S` | 防火墙、端口映射、服务未监听 |
| 进程与服务 | 单元状态、重启次数、退出码 | `systemctl status`、`journalctl -u` | 配置语法、权限、依赖未就绪 |
| 依赖与中间件 | 数据库/消息/缓存可用性 | `mysqladmin ping`、`rabbitmqctl`、`memcached stats` | 连接数、监听地址、认证 |
| 认证与配置 | Token、端点、共享密钥、文件权限 | `openstack token issue`、`openstack endpoint list`、`grep` | 口令、域名、`AVAILABLE_REGIONS`、`640` 权限 |
| 业务与数据面 | 调度、端口、命名空间、流表 | `server show`、`port show`、`ip netns`、`ovs-ofctl dump-flows` | 资源不足、镜像、安全组、NAT、绑定 |

### 14.5.2 排障流程与证据链

在五层模型之上，可以把单次排障抽象为六个动作：确认范围（是单个实例、单个项目、整个服务，还是一台主机）、收集证据（状态命令输出、日志片段、时间点、复现步骤）、形成假设（结合五层模型判断最可能的层次）、验证假设（执行只读命令或最小改动验证，不做破坏性操作）、修复并验证（修复后用同一复现步骤确认现象消失，并回归相关功能）、记录复盘（把根因、修复、预防措施写入文档或故障库）。项目提供的 `scripts/09-verify.sh` 实际上是把"证据收集"固定化：它依次验证 Web 登录、服务清单、计算服务、网络代理、虚拟化平台、实例与网络、systemd 开机自启、端口与资源占用，把一份标准化的"体检报告"输出到终端。在遇到问题时先跑一遍该脚本，往往能在几分钟内定位到大方向。

```bash
# 快速体检：认证、服务、代理、实例、端口
source /root/admin-openrc
openstack token issue -f value -c id | head -c 16; echo " <- token"
openstack compute service list -f value -c Binary -c Host -c State -c Status
openstack network agent list -f value -c "Agent Type" -c Alive -c State
openstack hypervisor list
openstack server list
openstack image list -f value -c Name -c Status
ss -lntp | grep -E ':(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)\b'
```

证据链意识还包括"保留现场"：在重启服务之前先保存其日志与配置（`cp` 备份或 `journalctl -u <unit> > /tmp/<unit>.log`），在修改 iptables 或 OVS 之前先导出规则（`iptables-save > /tmp/iptables.bak`、`ovs-ofctl dump-flows br-int > /tmp/br-int.flows`）。这样即便修复未生效，也还能回溯原始状态；反之，若一上来就重启、清空或改配置，很容易让根因证据消失，导致问题反复出现而无法根治。

### 14.5.3 三种常见反模式

排障中有三种反模式最容易把简单问题复杂化。第一是"重启一切"：把所有 OpenStack 服务与中间件逐个重启，看似能"消掉异常状态"，实则可能触发新一轮连锁反应，例如 Memcached 重启令所有 Web 会话失效、Neutron 代理重启导致流表重算、`ovs-provider` 顺序错乱令外部网络暂时中断，更糟的是把真正的原因掩盖，令问题在几小时后又出现。第二是"照抄报错改配置"：看到 `NoValidHost` 就改调度器权重，看到 413 就改 Glance 配置，看到 401 就重设口令，而不先确认报错发生在哪一层；正确做法是先读完整日志上下文，再检查与报错直接相关的两三项配置，每次只改一个变量并记录改动。第三是"不看时间线"：忽略"问题发生前做过什么"，而绝大多数突发故障都对应着一次变更——改过 `nova.conf`、执行过 `fip-nat.sh`、重启过主机、清理过 `/data`、更新过包版本。把变更记录（包括 CloudOps 的审计日志与部署脚本日志）与故障时间点对齐，往往比逐层排查更快得到答案。

## 14.6 故障专题一：服务起不来

### 14.6.1 统一的检查顺序

"服务起不来"是排障中信息最充分的故障：systemd 已经记录了退出码与失败原因，只要按顺序读取即可。第一，确认是"未启动""启动后退出"还是"反复重启"：`systemctl is-enabled` 区分是否设置了开机自启，`systemctl status` 中的 `Active: active (running)`、`inactive (dead)`、`activating (auto-restart)`、`failed` 直接给出结论；若出现 `start request repeated too quickly`，说明进程在短时间内反复退出并触发了 `StartLimitBurst`，此时必须先解决退出原因，单纯 `systemctl restart` 无效，必要时用 `systemctl reset-failed <unit>` 清除计数后再试。第二，读取退出码与最近的 journald：`Result=exit-code` 表示进程主动退出且返回非零，`Result=signal` 或状态中的 `code=killed, signal=KILL` 常见于内存不足被 OOM Killer 杀掉，`Result=timeout` 则是启动超过 `TimeoutStartSec`。第三，核对依赖与配置：`systemctl list-dependencies <unit>` 查看前置单元，配置权限是否为服务运行用户可读（典型如 `/etc/openstack-exporter/clouds.yaml` 为 640 `root:prometheus`、`/root/admin-openrc` 为 600），以及配置语法是否通过（httpd 用 `httpd -t`，systemd 单元改动后先 `systemctl daemon-reload`）。第四，检查端口占用与地址绑定：`ss -lntp | grep <port>` 若发现端口被其他进程占用或根本无人监听，可迅速定位是"起不来"还是"起了但监听在别处"。

| 现象（status / journal 关键字） | 常见原因 | 检查与修复 |
|---|---|---|
| `Result=exit-code`，日志含 `Address already in use` | 端口被旧进程或冲突服务占用 | `ss -lntp` 找到占用者，清理或停止冲突服务后重启 |
| `Result=exit-code`，日志含 `Can't locate` / `ModuleNotFound` / `ImportError` | Python 依赖或 WSGI 入口路径错误 | 核对 httpd WSGI 配置中的脚本路径与包名，检查对应 RPM 是否完整 |
| `Result=exit-code`，日志含 `Access denied` / `Authentication failed` | 服务账号口令、`transport_url`、数据库凭据与初始化不一致 | 与部署脚本中的占位口令比对，`grep` 各配置文件；必要时重新 sync 数据库与账号 |
| `Result=exit-code`，日志含 `Connection refused` 指向 3306/5672/11211 | 基础服务未启动或监听地址不符 | 先按 14.3 节检查 MariaDB/RabbitMQ/Memcached 的 `is-active` 与 `ss -lntp` |
| `Result=exit-code`，日志含 `Permission denied` | 配置文件、密钥、日志目录或数据目录权限错误 | 检查属主与模式，如 `/etc/keystone/fernet-keys`、`/data/glance`、`/var/log/nova` |
| `Result=signal`，`code=killed, signal=KILL`，内核日志有 `Out of memory` | 内存不足，QEMU 或服务被 OOM Killer 选中 | `journalctl -k` 中检索 oom、`free -h`；减少并发实例或增加 swap，调整启动顺序 |
| `start request repeated too quickly` | 进程反复退出触发启动限速 | 先解决真实退出原因，再 `systemctl reset-failed` 并启动 |
| `Active: active` 但接口不可用 | 监听在回环/错误地址，或 WSGI 未加载虚拟主机 | `ss -lntp` 核对监听地址，`curl -v` 访问真实端点，检查 httpd 错误日志 |

### 14.6.2 按组件定位

**Keystone、Glance、Placement 三者的 API 均由同一个 httpd 承载。** 因此当这三个 API 同时不可用时，应优先检查 httpd，而不是分别去查三个服务：`systemctl status httpd`、`httpd -t`、`journalctl -u httpd -n 80`，以及 `/var/log/httpd/error_log`。常见原因是端口配置片段未被加载（`Listen 5000`、`WSGI` 配置未包含在 `conf.d` 中）、WSGI 守护进程启动失败、或对应服务的数据目录与日志目录权限不足。需要注意 Glance 与 Nova 的镜像、实例数据目录通过 bind mount 指向 `/data`（`/var/lib/glance/images`、`/var/lib/nova/instances`），若 `/data` 未挂载或挂载丢失，服务进程仍可能启动，但后续写入会失败，因此"服务 active、功能报错"时也要回头确认挂载点。

**Nova 计算节点**的启动依赖 libvirtd 与 QEMU。本环境运行在 VMware 虚拟机中，未暴露 `/dev/kvm`，因此必须在 `nova.conf` 中设置 `[libvirt] virt_type = qemu`；若被误改回 `kvm`，`nova-compute` 往往能启动，但每次创建实例都会因无法打开 `/dev/kvm` 而失败。此外 `nova-compute` 首次启动还会执行主机初始化，日志中的 `Loading compute driver`、`Starting nova-compute`、`Successfully connected to RabbitMQ` 是判断其是否真正就绪的三个节点；若在 RabbitMQ 处报错，回到 14.3.2 节检查消息队列。

**Neutron 各代理**的依赖顺序是"openvswitch 先于 openvswitch-agent"。`ovs-vsctl show` 若报数据库连接失败，说明 `openvswitch` 服务未启动；`openvswitch-agent.log` 中若出现 `Bridge br-ex does not exist` 或 `Unable to map physical network provider to bridge br-ex`，则与 `bridge_mappings = provider:br-ex` 不匹配——`br-ex` 及 `veth-host` 由 `ovs-provider-up.sh` 与 `ovs-provider.service` 创建，必须在 openvswitch 启动后执行。`l3-agent` 起不来的典型原因是数据库中的代理本身不可用或 `l3_agent.ini` 中的 `interface_driver`、`external_network_bridge` 配置错误。`metadata-agent` 则要求 `nova_metadata_host` 与 `nova.conf` 中 `[neutron] metadata_proxy_shared_secret` 完全一致，否则启动不报错、但实例内访问元数据服务会返回 403 或超时。

```bash
# 典型排障序列：以 neutron-openvswitch-agent 为例
systemctl is-active openvswitch neutron-openvswitch-agent
journalctl -u neutron-openvswitch-agent -n 60 --no-pager
grep -nE "bridge_mappings|tunnel_types|local_ip|firewall_driver" /etc/neutron/plugins/ml2/openvswitch_agent.ini
ovs-vsctl show | head -30
tail -n 40 /var/log/neutron/openvswitch-agent.log

# 以 httpd 承载的 API 为例
httpd -t
systemctl status httpd --no-pager
ss -lntp | grep -E ':(5000|8778|80)\b'
tail -n 40 /var/log/httpd/error_log
```

## 14.7 故障专题二：实例 ERROR、网络不通、认证失败、镜像上传失败

### 14.7.1 实例创建失败与 ERROR

实例创建是一个横跨 Keystone、Glance、Placement、Nova API、Nova Scheduler、Nova Compute、Neutron、RabbitMQ 的长流程。排障的第一步不是看日志，而是看 Nova 记录在实例上的 `fault` 字段：`openstack server show <vm> -c status -c fault -c task_state -c power_state`（或 `openstack server list --long` 的 `Status` 与 `Fault` 列）。`fault` 中的 `message` 通常直接指向失败环节，例如 `No valid host was found. There are not enough hosts available.` 指向调度失败，`Build of instance ... aborted: Failed to allocate the network` 指向端口绑定或 DHCP。第二步再按消息去对应日志取证：调度问题看 `nova-scheduler.log` 中的过滤原因（如 `Filter ComputeFilter returned 0 hosts`），执行问题看 `nova-compute.log` 与 `/var/log/libvirt/qemu/<instance>.log`。

| fault / 日志关键字 | 含义 | 本项目中的常见根因与处理 |
|---|---|---|
| `NoValidHost` / `not enough hosts available` | 调度器找不到满足规格的主机 | 无 KVM 时 CPU/内存/磁盘超卖比过小；已调整 `cpu_allocation_ratio=4.0`、`disk_allocation_ratio=3.0`，剩余资源确实不足时需清理实例或降低规格 |
| `Unable to open /dev/kvm` | 虚拟化类型与硬件不匹配 | `nova.conf` 的 `virt_type` 应为 `qemu`；构建更大规格实例需 2 vCPU 以上，注意 4 vCPU 宿主机的并发上限 |
| `Failed to allocate the network` / `No available IPs` | 端口绑定或 DHCP 分配失败 | 检查 Neutron 代理是否 alive、子网地址池是否耗尽、DHCP 代理配置是否正确 |
| `ImageNotFound` / `Failed to download image` | 计算节点无法获取镜像 | `openstack image show` 确认状态为 active；确认 `glance-api` 可达与镜像实际存在 |
| `insufficient memory` / `OOM` | 宿主内存不足（无 KVM 时 QEMU 纯软件模拟内存开销大） | `free -h`、`journalctl -k` 中检索 oom；减少并行创建，利用已有 6 GB swap，避免同时运行多个大镜像实例 |
| `Instance ... failed to spawn` 且 libvirt 报错 | QEMU 启动失败 | 查看 `/var/log/libvirt/qemu/<instance>.log` 与 `journalctl -u libvirtd`，常见为磁盘后端权限、网络 tap 创建失败 |
| 实例长期 `BUILD` 无变化 | 消息队列或消费者掉线 | `rabbitmqctl list_queues` 看 `nova` 队列积压与消费者；`nova-compute.log` 是否停止输出 |

对于已经进入 `ERROR` 且无法自愈的实例，可清理重试：先用 `openstack server delete <vm>` 观察是否删除干净；若状态卡在 `deleting`/`error` 无法删除，可使用 `nova reset-state --active <vm>` 把状态复位为 `active` 后再删，或按需加 `--hard` 强制重置；这属于维护操作，执行前应确认该实例没有需要保留的卷或数据。另一个值得记住的宿主级配置是 `[DEFAULT] resume_guests_state_on_host_boot = True`：宿主机重启后，libvirt 会把运行过的实例重新拉起，但若该配置缺失，重启后实例在 Nova 中仍为 `ACTIVE`、实际上并未运行，表现为"控制台打不开、SSH 不通"，此时 `virsh list --all` 与 `openstack server list` 的对比是决定性证据。除了 Nova 与 libvirt 日志，实例自身的控制台输出也是重要证据：`virsh console <instance>`（或 `openstack console log show <vm>`）可以看到 cloud-init 阶段的启动信息，对于以 ubuntu-24.04-cloud 这类云镜像创建的节点，若系统启动正常但网络未配置、密钥未注入，问题往往出在 cloud-init 读取元数据服务失败，应回查 `metadata-agent` 与 `nova_metadata_host`；若控制台停在引导阶段或内核报错，则与镜像格式、磁盘后端或宿主机软件模拟性能有关，而不是 Nova 调度问题。把"平台侧证据（fault 与日志）"和"客户机侧证据（控制台输出）"分开看，可以避免把应用层问题误判为平台故障。

### 14.7.2 网络不通

网络不通的排查应严格按数据面自内向外推进，每步只验证一件事。第一步，实例内部：是否有期望的 IP、路由与 DNS（`ip addr`、`ip route`、`cat /etc/resolv.conf`），租户网为 `10.0.0.0/24`、网关 `10.0.0.1`，外部网为 `192.168.100.0/24`、网关 `192.168.100.1`；若实例为 DHCP 获取地址，检查是否拿到 `10.0.0.x`（本项目测试实例固定为 `10.0.0.89`）。第二步，端口与绑定：`openstack port list --server <vm>` 确认端口存在且状态为 `ACTIVE`，`openstack port show <port>` 查看 `binding:vif_type`；若绑定为 `binding_failed`，回到 `neutron-openvswitch-agent.log` 与 `ovs-vsctl show` 检查 `br-int` 上是否有对应的 `tap` 接口。第三步，二层与三层转发：`ip netns list` 应能看到 `qdhcp-<net-id>`、`qrouter-<router-id>` 等命名空间，`ip netns exec <ns> ip addr` 查看 `qg`/`qr` 地址，`ip netns exec qrouter-<id> ip route` 确认直连租户网与默认路由。第四步，浮动 IP 与 NAT：`openstack floating ip list` 确认 FIP-端口绑定关系；`iptables -t nat -S | grep 192.168.100.150` 应能看到 `fip-nat.sh` 写入的 DNAT 与 MASQUERADE 规则，并且 DNAT 同时出现在 `PREROUTING` 与 `OUTPUT` 两条链中。第五步，宿主机侧：`sysctl net.ipv4.ip_forward` 应为 1，`iptables -t nat -S` 中应有 `192.168.100.0/24` 到 `ens33` 的 MASQUERADE，`/etc/openstack-fip-nat.rules` 与 `ovs-provider.service` 状态用于确认宿主机重启后规则是否被重放；若 `ovs-provider` 未运行，`veth-host` 与 `br-ex` 缺失，所有外部网络访问都会中断。

| 检查点 | 命令 | 期望结果 |
|---|---|---|
| 实例 IP 与路由 | `ip addr`、`ip route` | 有 `10.0.0.x/24` 与默认路由（或静态 IP） |
| DHCP 租约 | `openstack port show <port> -c fixed_ips -c status` | 端口 `ACTIVE` 且分配了固定 IP |
| OVS 端口 | `ovs-vsctl list-ports br-int` | 存在 `tap<id>`，`external_ids:iface-id` 与端口 ID 一致 |
| 路由命名空间 | `ip netns list`；`ip netns exec <ns> ip addr` | `qrouter-*`、`qdhcp-*` 存在，`qg` 有 `192.168.100.x/24` |
| 浮动 IP 规则 | `iptables -t nat -S` 中过滤 `192.168.100.150` | `PREROUTING` 与 `OUTPUT` 均有 DNAT，`POSTROUTING` 有 MASQUERADE |
| 宿主机转发 | `sysctl net.ipv4.ip_forward`；查看 NAT 表中的 `192.168.100.0` 规则 | 值为 1；存在到 `ens33` 的 MASQUERADE |
| 引导与服务 | `systemctl is-active ovs-provider`；`ip link show veth-host` | active；`veth-host` 存在且配置了 `192.168.100.1/24` |

还需注意两个常被忽略的点。一是"能 ping 通则说明路由与 NAT 正常，但应用不通要看端口与监听地址"：例如实例内 sshd 未启动、防火墙未放行，或服务的监听地址是 `127.0.0.1`。二是本项目对 Neutron 的安全组驱动配置为 `NoopFirewallDriver`（`nova.conf` 中为 `nova.virt.firewall.NoopFirewallDriver`），安全组规则并不会被真正下发到数据面；如果现象是"安全组里未放行某端口但仍能访问"或"配置了安全组却拦截无效"，这不是故障而是当前架构的已知缺口，详见第 12.6 节。反过来说，也不应把"安全组已放行"当作可达依据，而应以实例内监听与宿主机网络转发为准。

### 14.7.3 认证失败

认证失败在 CLI 与 Web 两侧表现不同：CLI 常返回 `The request you have made requires authentication`（HTTP 401）或 `Unable to establish connection to http://...:5000/v3/auth/tokens`，Horizon 则表现为登录页提示无法认证或直接 500。排查顺序为：第一，环境变量是否正确加载——`env | grep OS_` 确认 `OS_AUTH_URL=http://192.168.43.5:5000/v3`、`OS_USER_DOMAIN_NAME=Default`、`OS_PROJECT_DOMAIN_NAME=Default`；本项目通过 `/root/admin-openrc`（600 权限）与 `/etc/profile.d/openstack-admin.sh`（并在 `/root/.bashrc` 中 source、同时设置 `BASH_ENV`）保证登录即具备管理环境，但若非交互 shell（如某些脚本、cron、systemd）未继承 `BASH_ENV`，就会出现"手工能跑、脚本报 401"的怪现象，此时应在脚本内显式 `source /root/admin-openrc`。第二，凭据本身：口令错误、项目名或用户域名写错都会返回 401，`keystone.log` 中通常有更明确的 `Invalid user credentials` 或 `Could not find project`。第三，服务端：`ss -lntp | grep 5000` 与 `systemctl status httpd` 确认 Keystone 在监听；`openstack token issue -f value -c id` 是最小验证。第四，时间与缓存：Token 有有效期，各服务的时钟偏差会导致签发或校验异常，项目安装并启用了 `chronyd`，可用 `chronyc tracking` 检查；Memcached 被清空或重启后，缓存的 Token 失效，会表现为"CLI 短暂变慢但能自愈、Web 需重新登录"。第五，WSGI 侧：Horizon 若配置了 `OPENSTACK_KEYSTONE_URL` 或 `AVAILABLE_REGIONS` 不当，会在页面上报 `Invalid region` 一类错误，此时看 `/var/log/httpd/openstack-dashboard-error_log` 比看 Keystone 日志更直接。

```bash
# 认证链分层验证
env | grep -E '^OS_' | sort
source /root/admin-openrc && openstack token issue -f value -c id -c expires_at
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.43.5:5000/v3
curl -s -X POST http://192.168.43.5:5000/v3/auth/tokens -H 'Content-Type: application/json' \
  -d '{"auth":{"identity":{"methods":["password"],"password":{"user":{"name":"admin","domain":{"id":"default"},"password":"<ADMIN_PASS>"}}},"scope":{"project":{"name":"admin","domain":{"id":"default"}}}}}' \
  -D - -o /dev/null | grep -i '^x-subject-token' | cut -c1-32
grep -nE "401|Invalid|Unauthorized|Credentials" /var/log/keystone/keystone.log | tail -10
chronyc tracking | grep -E 'System time|Leap status'
```

### 14.7.4 镜像上传失败

镜像上传涉及 Horizon（浏览器到 httpd）、Glance API（httpd 到 `glance-api`）、存储后端（文件存储位于 `/var/lib/glance/images`，实际落在 `/data/glance/images` 的 bind mount 上）。按"失败发生在哪一段"可分为四类。第一类是请求在 Web 层就被拒绝：上传约 1 GiB 的大镜像时出现 413，或前端只显示 `TypeError: Cannot read properties of undefined (reading 'data')` 这类看似无关的脚本错误，根因是 httpd 默认请求体限制，需在 Horizon 的 WSGI 配置中设置 `LimitRequestBody 0` 与 `WSGIChunkedRequest On`（第 13 章给出了完整位置与原因）；判据是 `/var/log/httpd/openstack-dashboard-access_log` 中的 413 记录。第二类是 Glance API 报错：`glance-api.log` 中出现存储写入失败、`Invalid image format`、checksum 不匹配等；若上传状态停在 `saving` 再转为 `killed`，常见原因是后端写入失败或进程重启。第三类是存储空间：`df -h /data /var/lib/glance/images` 与 `du -sh /var/lib/glance/images`，根分区与数据盘容量不足都会导致上传中断，本项目把镜像目录绑定到 `/data` 就是为了规避 30 GB 根分区不足。第四类是镜像本身：若直接从镜像站下载后再上传，需要确认文件完整——项目在拉取 Cirrus 镜像时曾遇到下载被截断、文件异常偏小的情况，因此在脚本中增加了文件大小校验（小于 5 MB 视为下载失败），本地校验可用 `qemu-img info` 与 `sha256sum`；此外，镜像格式（qcow2/raw）与 `--disk-format` 声明不一致也会导致实例启动失败，此时错误往往不在上传阶段，而在 `nova-compute` 的镜像下载或 QEMU 启动阶段。

| 失败阶段 | 典型现象 | 判据位置 | 处理要点 |
|---|---|---|---|
| 浏览器到 httpd | 大镜像 413、前端脚本报 undefined | `openstack-dashboard-access_log` | `LimitRequestBody 0`、`WSGIChunkedRequest On`，重载 httpd 并重新 `collectstatic`/`compress` |
| httpd 到 Glance API | 500 / 502、`glance-api.log` 异常 | `/var/log/glance/api.log` | 检查 `glance-api` 状态、`glance.conf` 的存储后端与凭据 |
| Glance 到存储 | 状态 `saving` 后 `killed`，磁盘告警 | `df -h /data`、`journalctl -u openstack-glance-api` | 清理废弃镜像与快照，确认 `/data` 挂载与权限，核对 `HostDiskSpaceLow` 告警 |
| 镜像文件本身 | 上传成功但实例启动失败、QEMU 报格式错误 | `qemu-img info <file>`、`sha256sum <file>` | 校验大小与哈希，确认 `--disk-format` 与真实格式一致 |
| 认证与配额 | 401 / 403 | `keystone.log`、项目配额 | 重新 source 凭据，检查项目镜像配额与 `openstack image list` |

## 14.8 自动化巡检与告警联动

### 14.8.1 CloudOps 日志中心：把主机证据汇聚为统一视图

主机侧日志分散在多个文件与 journald 中，适合定位细节但不便于横向巡检；CloudOps 的日志中心（`logcenter.py`）把这些证据汇聚为统一结构 `{time, source, level, message, meta}`，并支持按来源、关键字、级别、时间范围过滤，单次返回上限 1000 条。其四类来源与采集方式如下：**容器日志**通过 Kubernetes API 的 `pods/{pod}/log?tailLines=...&timestamps=true` 直接拉取，默认遍历前 20 个 Pod 的每个容器，供查看 CloudOps 自身及集群内工作负载的近期输出；**平台审计**读取 SQLite 的 `audit_logs` 表（`ts`、`user`、`action`、`target`、`detail`），记录"谁在什么时间对什么资源做了什么"；**数据库日志**并非直接读文件，而是调用主机 Agent 的 `/mariadb/logs?type=error|slow|general&lines=...` 接口（Agent 以 HTTP 方式暴露在 `192.168.43.5:9199`，通过 `agent_client` 访问）；**告警历史**读取 `alert_history` 表，按严重级别映射 `critical` 为 error、`warning` 为 warning，其余为 info。级别的判定是对文本做关键字匹配（包含 `FATAL`、`CRITICAL`、`ERROR`、`PANIC`、`FAIL` 归一为 error，`WARN` 为 warning，`DEBUG` 为 debug），因此它适合"粗筛加关键字检索"，精确定位仍应回到原始日志。

| 日志来源 | 采集通道 | 关键参数 / 字段 | 适用场景 |
|---|---|---|---|
| 容器日志 | K8s API `pods/{pod}/log` | `namespace`、`pod`、`container`、`tail`（20–2000） | CloudOps 部署、构建流水线与集群事件排查 |
| 平台审计 | SQLite `audit_logs` | `user`、`action`、`target`、`detail` | 操作追溯、变更审计、导出 CSV |
| 数据库日志 | 主机 Agent `/mariadb/logs` | `db_type`：error / slow / general | MariaDB 错误与慢查询分析，无需登录主机 |
| 告警历史 | SQLite `alert_history` | `alertname`、`instance`、`summary`、`severity`、`status` | 与 Prometheus/Alertmanager 联动的告警回溯 |

### 14.8.2 告警、采样与巡检验证脚本

CloudOps 的监控链路与主机侧 Prometheus 是"双轨互补"关系：Prometheus 负责时序指标与规则评估，CloudOps 通过 `prom_client.py` 拉取 Prometheus/Alertmanager 查询与告警历史，通过 `sampler.py` 启动后台采样线程，以固定周期（约 30 秒）调用主机 Agent 采集 MariaDB、RabbitMQ、Memcached 与系统资源指标并写入 SQLite，供平台总览与主机详情页展示；同时 `agent.py` 提供主机侧的聚合接口。通知方面，CloudOps 支持 webhook 与邮件两类渠道，但由于 Alertmanager 当前只有默认接收器，实际生产中常见的做法是"Prometheus 告警到 Alertmanager，再由 Webhook 转发到 CloudOps 通知渠道"，或由 CloudOps 定期轮询 Alertmanager 的告警历史再触发通知。部署本项目监控栈时，`scripts/deploy-monitoring.sh` 会同时部署 `verify_monitoring.py` 与 `verify_grafana.py` 两个验证脚本，前者检查各 exporter 指标可抓取、Prometheus 规则已加载、目标状态正常，后者校验 Grafana 数据源与仪表盘存在；这两个脚本与 `scripts/09-verify.sh` 一起构成了"部署后即验证"的习惯。

```bash
# Prometheus 侧巡检
curl -s 'http://127.0.0.1:9090/api/v1/targets?state=active' | python3 -c \
  "import sys,json; d=json.load(sys.stdin)['data']['activeTargets']; print(len(d),'targets'); [print(t['labels']['job'], t['labels'].get('instance'), t['health']) for t in d]"
curl -s 'http://127.0.0.1:9090/api/v1/alerts' | python3 -c \
  "import sys,json; a=json.load(sys.stdin)['data']['alerts']; print(len(a),'firing/pending'); [print(x['state'], x['labels']['alertname']) for x in a]"
curl -s 'http://127.0.0.1:9090/api/v1/query?query=count(openstack_nova_up)' | head -c 200; echo
curl -s -u admin:<GRAFANA_PASS> http://127.0.0.1:3000/api/search | head -c 300; echo

# 主机 Agent 侧观测（供 CloudOps 采样与日志中心使用）
curl -s http://127.0.0.1:9199/health | head -c 200; echo
systemctl status cloudops-agent --no-pager | head -12
```

巡检需要节奏而非灵感，建议按三个周期执行。每日巡检：看 Prometheus 告警与目标健康度、`df -h` 与内存水位、`rabbitmqctl list_queues` 是否有积压、`openstack compute service list` 与 `openstack network agent list` 是否全部 up；每周巡检：检查 `/var/log` 与 `/data` 占用趋势、核对最近一次数据库备份是否成功并可恢复、检查 `chronyc tracking` 时间偏差、确认 `ovs-provider` 等 oneshot 单元状态；故障后巡检：补充探针或告警规则、把排查命令写进验证脚本、在故障库记录根因与修复，并复查是否存在同类隐患（例如两处配置中的口令不一致、脚本中残留硬编码地址）。这套节奏的价值在于把"被动救火"转为"主动发现"，因为大部分严重故障在发生前都会以磁盘水位上升、队列积压、代理短暂掉线等边缘信号提前显现。

## 14.9 故障案例复盘

项目在从裸机部署到整仓联调的过程中积累了一批真实问题，它们比教科书示例更有参考价值，因为它们同时包含了"症状的误导性"和"根因的隐蔽性"。下表选取典型案例，按"现象—误导性判断—真实根因—修复与预防"整理，读者可以把它当作排障直觉的训练材料。

| 现象 | 容易误判的方向 | 真实根因 | 修复与预防 |
|---|---|---|---|
| 创建实例报 `NoValidHost`，但 `free -h` 显示内存尚有余量 | 以为镜像或网络故障 | 无 KVM 环境下调度器按 `cpu_allocation_ratio=1.0`、`disk_allocation_ratio=1.0` 判定 4 vCPU 宿主机无空闲 | 调整 `cpu_allocation_ratio=4.0`、`disk_allocation_ratio=3.0` 并重启 `nova-scheduler`，监控 `HostHighCpuLoad` |
| 宿主机重启后实例在面板为 ACTIVE 但无法 SSH | 以为网络或安全组问题 | 实例未自动恢复，`resume_guests_state_on_host_boot` 未启用 | 启用该配置；重启后用 `virsh list --all` 与 `openstack server list` 对比 |
| 从外部访问浮动 IP 不通，但同网段能通 | 以为是路由或实例防火墙 | `fip-nat.sh` 的 DNAT 只写在 `PREROUTING`，本机发起的访问不经过该链 | 同时在 `OUTPUT` 链写入 DNAT，并持久化到 `/etc/openstack-fip-nat.rules` 由 `ovs-provider.service` 重放；用 `iptables -t nat -S` 复核 |
| 重启后外部网络整体不通 | 以为是 `br-ex` 或物理网卡故障 | `veth-host`/`br-ex` 与 NAT 规则在重启后丢失，`ovs-provider.service` 未执行 | `systemctl enable --now ovs-provider`，检查 `After=openvswitch.service` 与脚本幂等性 |
| 从镜像站下载的 Cirrus 镜像上传后无法启动 | 以为是 Glance 或 Nova 问题 | 下载被截断，文件小于 5 MB，实际不是完整镜像 | 脚本增加最小文件大小校验，上传前 `qemu-img info` 与 `sha256sum` |
| Horizon 上传约 1 GiB 镜像报 413，前端显示 `Cannot read properties of undefined` | 以为前端或 JS 资源损坏 | httpd 默认请求体限制，前端错误处理掩盖了真实 HTTP 状态码 | 在 Horizon WSGI 配置加入 `LimitRequestBody 0` 与 `WSGIChunkedRequest On`，并清理浏览器缓存 |
| Horizon 页面样式错乱、图标缺失 | 以为浏览器缓存未刷新 | 系统 Font Awesome 6.2.1 与 Horizon 引用的 FA4 SCSS 路径不一致 | 建立 scss 软链接并复制字体文件，再 `collectstatic --clear` 与 `compress --force` |
| Horizon 登录后报 `Invalid region None` | 以为是 Keystone 或会话异常 | `local_settings.py` 未配置 `AVAILABLE_REGIONS` | 配置 `AVAILABLE_REGIONS = [(url, "RegionOne")]`，重启 httpd |
| 实例 `ACTIVE` 但控制台无法打开 | 以为实例系统故障 | `novncproxy_base_url` 仍为默认的 `controller:6080`，浏览器无法解析该主机名 | 改为 `http://192.168.43.5:6080/vnc_auto.html`，重启相关服务，用 blackbox 探测 6080 |
| 并发创建三个 2 vCPU/2 GB 实例后主机极慢、SSH 卡顿 | 以为 qemu 进程异常 | 无 KVM 时三个 QEMU 进程常驻内存合计约 12 GB，超出 15 GB 物理内存 | 启用 swap（/swapfile 6 GB）、控制并发、启用 `HostMemoryLow` 告警并观察 swap 使用 |
| 部署脚本在 openEuler 上安装软件包失败 | 以为是镜像源网络问题 | 镜像源与系统版本（24.03 LTS-SP2）不匹配 | 使用与版本一致的仓库配置，部署前 `dnf repolist` 校验；脚本保留日志 `/var/log/openstack-aio-*.log` |
| 系统出现两个 `identity` 服务端点导致客户端异常 | 以为是客户端缓存 | 早期手工初始化残留的重复服务/端点记录 | `openstack service list` 与 `openstack endpoint list` 去重，初始化脚本改为幂等；变更前导出清单 |

复盘的价值不止于"记住修法"，更在于把个案转化为机制：例如在 `09-verify.sh` 中固化登录、服务、代理、实例、网络、端口与资源的检查项；在探针中覆盖 3306/5672/11211/6080 与 OVSDB 本机 6640 这类"服务在但端口不通"的场景；在部署脚本中记录每一步输出并保留时间戳日志；在 CloudOps 审计中记录资源变更。这些机制使得同类问题在下次出现时能在更短时间内被识别，而不是重新从零排起。

## 本章小结

本章从"日志、指标、平台视图"三个维度构建了本环境的可观测性体系，并给出了一套可复用的排障方法。日志方面，需要牢记三类来源的分工：OpenStack 服务自行写入 `/var/log` 的文件日志承载业务错误；journald 承载进程启动、退出码与崩溃原因；`/var/log/messages` 与内核日志承载 libvirt、QEMU、OOM 等底层事件。基础服务方面，MariaDB 的七个库、RabbitMQ 的队列与消费者、Memcached 的监听与内存、OVS 的网桥与流表是任何 OpenStack 故障都要先排除的"地基"；`ss -lntp` 与 `systemctl is-active` 的一行组合往往就能给出大方向。监控方面，openstack-exporter 通过 OpenStack 公有 API 暴露 85 项指标，与 node_exporter、blackbox_exporter 一起被 Prometheus 以 14 个目标和 10 条告警规则持续评估；其禁用服务与两个问题指标的参数是与本环境实际范围对齐的结果，Grafana 的 `openstack-aio` 与 `Node Exporter Full` 仪表盘分别承担平台视角与主机视角的巡检。排障方法方面，"五层模型"（入口与网络、进程与服务、依赖与中间件、认证与配置、业务与数据面）与"六个动作"（确认范围、收集证据、形成假设、验证假设、修复验证、记录复盘）把复杂的复合故障拆解为有序的验证步骤，而"先备份再动手"的证据链意识可以避免破坏现场。最后，五类高频故障的检查顺序与真实案例复盘表明：多数故障的根因不在报错的那一行，而在于被忽略的配置默认值、被中断的前置步骤或架构上的已知缺口；把修复沉淀为脚本、探针与验证项，才能让下一次故障更快被收敛。

## 思考与实践

1. **日志定位练习**：假设用户报告"创建实例后一直处于 BUILD，最终变为 ERROR，但 Horizon 页面只显示创建失败"，请写出你的检查顺序，并说明在 `nova-api`、`nova-scheduler`、`nova-compute`、`neutron-server` 四个日志中分别要检索哪些关键字、各自能证明或排除什么假设。

2. **监控规则验证**：请构造一个实验，使 `EndpointProbeFailed` 触发而 `OpenStackServiceDown` 不触发。提示：考虑 blackbox 的 TCP 探针覆盖了哪些端口、哪些端口的异常不会影响 `openstack_*_up`。实验完成后，说明为什么这两类告警同时出现或单独出现能够指向不同根因。

3. **openstack-exporter 受限项分析**：为什么 `nova-running_vms` 在无 KVM 环境下会报错，而 `openstack_nova_up`、`openstack_neutron_agent_state` 等指标仍然可用？如果要恢复对"运行中实例数量"的监控，你会用哪条替代指标或哪一种查询方式？请给出一个可行方案并说明其局限。

4. **网络故障分层**：一台测试实例（固定 IP `10.0.0.89`、浮动 IP `192.168.100.150`）从宿主机以外无法 SSH，但在宿主机上通过 SSH 映射端口 `2222` 访问 `192.168.100.150` 正常。请按第 14.7.2 节的检查点，解释为什么会出现这种差异，并给出定位根因的命令组合。

5. **证据链与安全操作**：在修改 `ovs-provider.service` 或重写 `/etc/openstack-fip-nat.rules` 之前，你会保存哪些现场证据？为什么"直接重启并清空规则重新生成"在生产环境可能带来比故障本身更大的风险？

6. **把排障沉淀为机制**：参考本章的案例，为你的环境设计一个新的巡检项或探针（要求至少覆盖一个现有 14 个目标未覆盖的检查点），并说明它对应的告警表达式、持续时间与可能的误报来源。
