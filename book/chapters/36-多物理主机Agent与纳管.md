# 第 36 章 多物理主机 Agent 与主机纳管

> 所属篇章：第五篇 CloudOps 后端架构（第 32–40 章）

## 本章导读

CloudOps 平台的后端以容器方式运行在 Kubernetes 集群的 `cloudops` 命名空间中，它可以通过 ServiceAccount 访问 Kubernetes API，也可以通过 HTTP 客户端访问 OpenStack、Prometheus 与 Alertmanager。然而，实验环境中真正承载业务的 OpenStack 控制服务、MariaDB、RabbitMQ、Memcached、OVS 以及各类 Exporter，都直接运行在物理主机 `192.168.43.5` 的操作系统之上。容器无法直接读取宿主机的 `/proc/stat`，无法调用 `systemctl`，也无法经本地套接字登录 MariaDB。如果平台后端绕过边界直接通过 SSH 操作物理机，那么密钥管理、命令注入防护、并发控制与审计都会变成一团乱麻。为此，项目设计了一个独立运行在物理主机上的轻量代理程序 `agent.py`，把主机层面的采集与受控写操作封装成一组带令牌鉴权的 HTTP 接口，再由后端中的 `agent_client.py` 统一调用。

主机纳管解决的是“一台还是多台”的问题。实验环境默认只有一台物理主机，但它既承担 OpenStack 与监控组件，又被平台当作自身运行环境的观测对象；当用户通过“物理主机”页面再添加若干台数据库节点、中间件节点或 K8s 节点时，平台必须把“默认主机”和“外部主机”在数据模型、探测路径、监控汇总与采样指标上清晰隔离，否则就会出现同一台机器被重复统计、监控总量翻倍、外部主机趋势覆盖平台指标等问题。本章围绕 Agent 与主机纳管这两条主线，逐层分析 `agent.py`、`agent_client.py`、`hosts.py`、`store.py` 中 `hosts` 表以及 `platform/k8s/cloudops-agent.service`、`platform/deploy-platform.sh` 的设计与实现边界。

本章的学习目标如下：

1. 理解主机 Agent 在 CloudOps 架构中的位置、部署形态与“只使用 Python 标准库”的工程约束，掌握 Agent 端口 `9199`、环境变量与 systemd 单元的组织方式。
2. 掌握 Agent 的 HTTP 路由表、`X-Agent-Token` 鉴权流程、统一响应包 `{code, msg, data}` 与错误语义，理解后端如何把 `unauthorized` 等底层错误翻译为可读提示。
3. 掌握 `/host/overview`、`/services`、`/mariadb/status`、`/mariadb/query`、`/mariadb/set-variable`、`/memcached`、`/ovs/*` 等接口的采集原理、参数约束与安全边界，尤其是只读 SQL 校验与 `RESTART_WHITELIST` 重启白名单的设计动机。
4. 掌握 `hosts` 表的关键字段、角色与环境枚举、字段归一化规则、令牌掩码与令牌来源判定，理解“默认主机”种子逻辑与 `_is_platform_host` 隔离机制。
5. 掌握主机在线探测、详情聚合、单机测试以及 CSV/JSON/JSONL 批量导入的完整流程，能够根据返回结果定位导入失败、探测超时与重复跳过等问题。
6. 能够依据安全加固要求，对 Agent 的监听范围、令牌管理、systemd 权限、SQL 权限与 Prometheus 规则文件写入提出可落地的改进方案。

本章关键词：主机 Agent、`X-Agent-Token`、`hosts` 表、默认主机、外部主机隔离、重启白名单、只读查询、批量导入、systemd、安全加固。

## 36.1 主机 Agent 的定位与总体架构

在讨论具体接口之前，需要先回答一个架构问题：为什么平台需要一个独立进程，而不是把采集逻辑直接写进后端？原因可以从运行边界、部署边界与方法论三个层面理解。

第一是运行边界。CloudOps 后端运行在 `cloudops-platform` Deployment 的容器中，基础镜像为 `python:3.12-slim`，通过 hostPath 挂载 `/opt/cloudops/app` 与 `/opt/cloudops/data`。容器拥有自己的 PID 命名空间、网络命名空间与文件系统视图，它看不到宿主机 systemd 管理的服务进程，读到的 `/proc/meminfo` 也是容器视角（在较新内核中虽可部分反映宿主机内存，但 CPU、磁盘、网络设备与 systemd 状态仍不完整）。虽然可以给 Pod 配置 `hostPID`、`hostNetwork` 或挂载 `/proc`，但这会把平台后端与宿主机内核接口强耦合，也不符合“平台通过 API 管理被管资源”的一般原则。

第二是部署边界。物理主机上的组件（MariaDB、RabbitMQ、Memcached、OVS、OpenStack 服务、Prometheus）属于 IaaS 与基础设施层，它们的安装、升级和运维由部署脚本独立完成；CloudOps 平台属于上层管理面，两者生命周期不同。用一个独立的 `cloudops-agent.service` 承载主机侧能力，意味着平台后端的升级不必重启数据库或监控组件，Agent 的升级也只需要替换一个 Python 文件并重启一个 systemd 单元。

第三是方法论层面。平台后端与 Agent 之间采用“HTTP + JSON + 共享令牌”的窄接口，所有能力都显式列在路由表中，天然形成最小权限面：Agent 只暴露 `ROUTES` 与 `POST_ROUTES` 中登记的操作，而不是提供一个可执行任意 shell 命令的通道。

Agent 在实现上仅依赖 Python 标准库（`http.server`、`subprocess`、`socket`、`urllib.request` 等），以 `ROUTES` 与 `POST_ROUTES` 两张路由表声明能力，经环境变量读取端口、令牌与备份目录，最终部署为物理主机上的单文件 `/opt/cloudops-agent/agent.py` 并由 systemd 管理。整体架构如图 36-1 所示。

```text
+--------------------- Kubernetes 集群（namespace: cloudops） ---------------------+
|  cloudops-platform Pod（python:3.12-slim）                                       |
|                                                                                 |
|   /api/hosts/*     /api/monitor/*     /api/saas/*     /api/k8s/*                |
|        |                  |                 |                |                   |
|     hosts.py         sampler.py        server.py         pipelines.py            |
|        |                  |                 |                                    |
|        +-----------+------+-----------------+                                    |
|                    v                                                             |
|             agent_client.py（settings：agent_url / agent_token）                 |
+--------------------|------------------------------------------------------------+
                     |  HTTP :9199   Header: X-Agent-Token: <AGENT_TOKEN>
                     v
+---------------- 物理主机 192.168.43.5（openEuler） -------------------------------+
|  cloudops-agent.service -> /usr/bin/python3 /opt/cloudops-agent/agent.py          |
|                                                                                 |
|  GET  /health /host/overview /services /mariadb/* /memcached /ovs /network/*     |
|  POST /service/restart /mariadb/query /mariadb/backup /memcached/* /ovs/*        |
|       /prometheus/rules-sync                                                     |
|                                                                                 |
|  采集源：/proc、systemd、mysql CLI、MariaDB Socket、127.0.0.1:11211、ovs-vsctl    |
+---------------------------------------------------------------------------------+
```

图 36-1 CloudOps 平台后端与主机 Agent 的交互架构（ASCII 示意）

Agent 的部署由 `platform/deploy-platform.sh` 统一下发。脚本在物理主机侧把 `agent.py` 安装到 `/opt/cloudops-agent/`，复制 `cloudops-agent.service` 到 systemd 目录，执行 `daemon-reload` 并启用、重启服务，随后用 `curl -H "X-Agent-Token: ..." http://127.0.0.1:9199/health` 做本机健康检查；脚本的后续步骤再通过 SSH 把后端与前端同步到 Kubernetes Master 节点的 `/opt/cloudops/app`，下载 `pymysql` wheel 到 `backend/pylibs`，应用 `platform.yaml` 并等待 `/api/health` 返回正常。也就是说，Agent 的安装、更新与验证完全纳入了一体化部署流程，而不是手工维护的孤岛。

## 36.2 Agent 的 HTTP 协议、鉴权与错误模型

Agent 的 HTTP 服务由 `ThreadingHTTPServer` 提供，绑定地址为 `0.0.0.0`，端口取自环境变量 `AGENT_PORT`（默认 `9199`）。选择线程模型而非单线程循环的原因是：一次 `/host/overview` 或 `/services` 请求会派生多个 `systemctl` 子进程，`/service/restart` 最长会阻塞约一分钟，`/mariadb/status` 需要执行多次 `mysql` 命令，如果串行处理，一个慢请求就会堵住采样线程与页面刷新。多线程模型让并发的探测请求互不阻塞，但也带来了新的约束：处理函数必须是只读的或做好临界区保护，例如 QPS 计算所用的 `_qps_cache` 只是一个字典赋值，在 CPython 解释器下可以接受，而备份文件写入与 Prometheus 规则写入则通过临时文件加原子替换来避免读到半成品。

所有路由都登记在两张表中，GET 路由通过查询参数传参，POST 路由通过 JSON 请求体传参。主要路由如表 36-1 所示。

表 36-1 Agent 主要 HTTP 路由

| 方法 | 路径 | 作用 | 关键参数或返回 |
| --- | --- | --- | --- |
| GET | `/health` | 存活检查 | 返回服务状态与版本信息 |
| GET | `/host/overview` | 主机资源总览 | CPU、内存、Swap、磁盘 `/` 与 `/data`、网络累计字节、负载、运行时长、内核与 CPU 型号 |
| GET | `/services` | systemd 服务清单 | 22 个受管服务的 active 状态、MainPID、启动时间 |
| GET | `/mariadb/status` | MariaDB 运行指标 | 连接数、QPS、慢查询、缓冲池命中、库目录大小等 |
| GET | `/mariadb/databases` | 数据库列表 | 库名、大小与是否系统库标记 |
| GET | `/mariadb/tables` | 表列表 | 指定数据库的表名、行数估算与大小 |
| GET | `/mariadb/backups` | 备份文件列表 | `BACKUP_DIR` 下 `*.sql` 的名称、大小与时间 |
| GET | `/mariadb/variables` | 动态参数视图 | 按分组返回白名单变量的当前值与可调范围 |
| GET | `/mariadb/logs` | 数据库日志尾部 | `error`、`slow`、`general` 三类，`tail` 行数有上限 |
| GET | `/memcached` | Memcached 统计 | 命中率、连接数、条目数、内存使用率等 |
| GET | `/ovs`、`/ovs/flows` | OVS 概览与流表 | 网桥、端口与流表条目 |
| GET | `/network/ifstats` | 网卡与虚机网络映射 | 结合 OVS `external_ids` 与 `/proc/net/dev` 的收发统计 |
| POST | `/service/restart` | 受控重启 systemd 服务 | 仅允许重启白名单中的服务单元 |
| POST | `/mariadb/query` | 只读 SQL 查询 | 单条 SELECT/SHOW/DESCRIBE/EXPLAIN，最多返回 500 行 |
| POST | `/mariadb/backup` | 逻辑备份 | 拒绝系统库，生成 `<db>_<ts>.sql` |
| POST | `/mariadb/set-variable` | 修改动态参数 | 白名单校验后 `SET GLOBAL` 并持久化 |
| POST | `/mariadb/slowlog`、`/mariadb/flush-logs` | 慢日志开关与日志轮转 | 对应慢日志控制与 `FLUSH LOGS` |
| POST | `/mariadb/ensure-db` | 初始化平台库 | 创建数据库、账号与授权，带名称与口令强度校验 |
| POST | `/memcached/set`、`/memcached/delete`、`/memcached/flush` | 缓存键管理与清空 | 原始文本协议操作 |
| POST | `/ovs/add-flow`、`/ovs/del-flows` | 流表增删 | 受控的流规则操作 |
| POST | `/prometheus/rules-sync` | 下发告警规则 | 校验规则文件、写入规则目录并触发重载 |

鉴权逻辑集中在 `Handler._auth_ok()` 中：它读取请求头 `X-Agent-Token`，与进程环境变量 `AGENT_TOKEN` 的值做字符串比较。任何一条路由（包括 `/health`）在没有携带正确令牌时都会得到 HTTP 401 与 `{"code": 1, "msg": "unauthorized"}`。这里没有采用 HTTP Basic、签名或 mTLS，原因是实验环境中最常见的使用者是同一主机上的 `deploy-platform.sh` 与集群内的后端 Pod，共享令牌已经能阻止同网段无关主机的误访问与扫描；但必须指出，明文 HTTP 加静态共享令牌并不是强安全模型，后文 36.8 节会给出面向生产的加固建议。

响应体统一采用 JSON 封装：成功时 `{"code": 0, "data": ...}`；处理函数抛出 `ValueError` 之类的参数错误时返回 HTTP 400，内部异常返回 HTTP 500，正文均为 `{"code": 1, "msg": "..."}`。平台后端一侧并不直接暴露这些英文错误，而是由 `hosts._err_text()` 等函数把 `unauthorized` 翻译为“Agent Token 无效或未授权”，再由 `test_host()` 的 `detail` 字段返回给前端。`Handler.log_message()` 被重写为空实现，Agent 不保留访问日志，请求审计依赖后端 `audit_logs` 中的业务审计记录；如需更强可追溯性，可扩展 Agent 侧轻量访问日志并配合 `logrotate` 管理。

Agent 的环境变量不多，但决定了部署形态与安全边界，典型配置如下：

```ini
# /etc/systemd/system/cloudops-agent.service（节选，令牌使用占位符）
[Service]
Type=simple
ExecStart=/usr/bin/python3 /opt/cloudops-agent/agent.py
Restart=always
RestartSec=3
Environment=AGENT_PORT=9199
Environment=AGENT_TOKEN=<AGENT_TOKEN>
Environment=BACKUP_DIR=/data/backup
```

在后端侧，验证 Agent 是否可达的最直接方式是携带令牌调用 `/host/overview`：

```bash
curl -s -H "X-Agent-Token: <AGENT_TOKEN>" \
  http://192.168.43.5:9199/host/overview | python3 -m json.tool | head -40
```

如果返回 `{"code": 1, "msg": "unauthorized"}`，说明请求到达了 Agent 但令牌不匹配；如果连接被拒绝或超时，则说明问题在防火墙、服务未启动或地址端口填写错误，排查路径完全不同，后文 36.8 节会给出对照表。

## 36.3 主机资源与系统服务采集

`/host/overview` 是 Agent 调用频率最高的接口：后端每次加载监控总览、打开物理主机页面、执行单机测试以及采样线程每 30 秒采样时都会调用它。该接口不依赖任何第三方库，而是直接读取 Linux 的虚拟文件系统，所有指标都来自内核暴露的只读文件，具体来源如表 36-2 所示。

表 36-2 `/host/overview` 的指标来源与计算方式

| 字段 | 来源 | 计算或说明 |
| --- | --- | --- |
| `hostname`、`kernel` | `socket.gethostname()`、`os.uname()` | 主机名与内核版本 |
| `os` | `/etc/openEuler-release`，回退 `/etc/os-release` | 发行版名称，优先匹配 openEuler |
| `cpu_model`、`cpu_count` | `/proc/cpuinfo`、`os.cpu_count()` | CPU 型号与逻辑核数 |
| `cpu_percent` | 两次读取 `/proc/stat` | 间隔 0.15 秒，按 `user/nice/system/idle/iowait/irq/softirq/steal` 差值计算忙碌占比 |
| `load` | `/proc/loadavg` | 1、5、15 分钟平均负载 |
| `uptime_seconds` | `/proc/uptime` | 系统运行秒数 |
| `mem` | `/proc/meminfo` | 优先以 `MemAvailable` 计算可用内存，缺失时回退 `MemFree` 或空闲加缓存估算 |
| `swap` | `/proc/meminfo` | `SwapTotal` 与 `SwapFree` 计算已用与占比 |
| `disk` | `shutil.disk_usage("/")` 与 `shutil.disk_usage("/data")` | 分别返回总量、已用、可用、使用率 |
| `net` | `/proc/net/dev` | 汇总除 `lo` 之外所有网卡的累计收发字节 |
| `time` | `time.time()` | 采样时刻，便于前端判断数据新鲜度 |

在实现细节上有几点值得注意。CPU 使用率采用“两次采样做差”的方法，是因为 `/proc/stat` 第一行给出的是开机以来的累计节拍，直接换算没有意义；0.15 秒的间隔既能让短时间窗口内出现可辨识的差值，又不会让接口延迟过大。内存可用量优先读取 `MemAvailable`，这是内核 3.14 之后提供的估算值，已经考虑了可回收的页缓存，比早期“`MemFree + Buffers + Cached`”的手工求和更接近真实可用内存；只有在老内核上才退回到 `MemFree` 或自行累加缓存与 `SReclaimable`。磁盘只采集 `/` 与 `/data` 两个挂载点，这与项目的数据布局对应：系统盘承载操作系统与 RPM 软件包，`/data` 承载备份、镜像与数据文件。网络统计返回的是自开机以来的累计收发字节，后端采样时写入 `metric_samples` 的是累计值本身，趋势图由前端或查询方按相邻点做差得到速率，这一点在阅读 `sampler.py` 时需要注意。

`/services` 返回的是物理主机上 22 个 systemd 单元的实时状态。`SERVICES` 列表覆盖了 Web 服务器 `httpd`、数据库 `mariadb`、消息队列 `rabbitmq-server`、缓存 `memcached`、虚拟交换 `openvswitch`，OpenStack 的 `openstack-nova-api`、`openstack-nova-compute`、`openstack-nova-conductor`、`openstack-nova-scheduler`、`neutron-server`、`neutron-openvswitch-agent`、`neutron-dhcp-agent`、`neutron-metadata-agent`、`neutron-l3-agent`、`openstack-glance-api`，以及监控栈的 `prometheus`、`alertmanager`、`grafana-server`、`node_exporter`、`blackbox_exporter`、`openstack-exporter`，最后是项目自建的 `ovs-provider` 服务。每个单元都配有中文描述，供前端直接展示。

状态采集由 `service_state(name)` 完成：先执行 `systemctl is-active <unit>` 判断激活状态，再执行 `systemctl show -p MainPID -p ActiveEnterTimestamp` 读取主进程号与进入当前状态的时间。`services()` 使用 `ThreadPoolExecutor(max_workers=8)` 并发查询这 22 个单元，原因是每次 `systemctl` 调用都是独立的进程启动，串行执行 44 次命令在负载较高的主机上可能耗时数秒，而并发度限制为 8 可以避免对 systemd 管理器造成明显压力。接口返回值同时给出每个服务的名称、描述、是否激活、主进程号与时间戳，以及一个汇总结构，供页面顶部的“服务总数/运行中/异常”卡片使用。

服务的重启属于写操作，因此 Agent 严格限制了可重启的范围，定义了 `RESTART_WHITELIST` 集合。白名单包含 17 个服务：`mariadb`、`rabbitmq-server`、`memcached`、`openvswitch`、`httpd`、`prometheus`、`alertmanager`、`grafana-server`、`openstack-nova-compute`、`neutron-server`、`openstack-nova-api`、`openstack-nova-conductor`、`openstack-nova-scheduler`、`openstack-glance-api`、`node_exporter`、`blackbox_exporter`、`openstack-exporter`。不在白名单中的典型服务包括 `neutron-openvswitch-agent`、`neutron-dhcp-agent`、`neutron-metadata-agent`、`neutron-l3-agent` 与 `ovs-provider`。白名单的设计动机是：一方面，这些服务在实验环境中被验证过可以安全重启，重启后能自行恢复；另一方面，Neutron 的若干代理与 OVS 数据面高度耦合，误重启可能造成虚机网络短时中断，因此只允许在服务列表里观察，而不开放一键重启。

`restart_service(name)` 在收到请求后先检查名称是否在白名单中，不在则直接返回失败并说明原因；在白名单中则执行 `systemctl restart <unit>`，子进程超时限制为 60 秒，返回后强制等待约 1.5 秒再查询服务状态，最终返回 `restart_code`（systemd 退出码）、`active`（重启后的激活状态）、`since`（新的状态进入时间）、`duration`（耗时）与 `error`。平台后端的 `POST /api/saas/services/restart` 路由会调用该接口，并在 `audit_logs` 中记录“重启服务”，`target` 为服务名，从而满足“谁在什么时间重启了哪个服务”的可追溯性要求。

除主机与 systemd 外，Agent 还承担 Prometheus 告警规则的下发入口 `/prometheus/rules-sync`。该接口接收规则文本或结构化规则，先写入 `/tmp/cloudops-rules.yml`，在主机存在 `/usr/bin/promtool` 时执行 `promtool check rules` 做语法校验；校验通过后把内容覆盖写入 `/etc/prometheus/rules/cloudops-rules.yml` 并设置权限为 `644`，随后按三级顺序触发重载：优先向 `http://127.0.0.1:9090/-/reload` 发送 POST，失败则执行 `systemctl reload prometheus`，再失败则向主进程发送 `SIGHUP`。规则统一放在 `cloudops-custom` 分组中并带有 `cloudops_custom: "true"` 标签；当传入规则为空时，Agent 会写入一条占位规则，保证规则文件始终存在且可被 `promtool` 解析。这一接口同时被第 37 章讨论的“监控指标与告警规则配置”以及第 31 章的告警体系使用。

## 36.4 数据库、缓存与虚拟交换运维接口

Agent 的半数以上路由与 MariaDB 相关，这并非偶然：在实验平台中，MariaDB 同时承载 OpenStack 各组件的业务库和 CloudOps 平台自身的持久化数据（当 `DATA_BACKEND=mariadb` 时），数据库的连接数、慢查询与缓冲池状态是日常巡检的重点。`/mariadb/status` 通过 `mysql` 命令行执行 `SHOW GLOBAL STATUS` 与 `SHOW GLOBAL VARIABLES`，把结果解析成键值对后计算出一组便于展示的指标：连接相关有 `threads_connected`、`threads_running`、`max_used_connections`、`max_connections`、`aborted_connects`；查询相关有 `queries`、`slow_queries`、`com_select/insert/update/delete`、`qps`；缓存与临时表相关有 `open_tables`、`table_locks_waited`；网络与存储相关有 `bytes_received`、`bytes_sent`、`buffer_pool_used_pct`，以及版本、端口、数据目录 `datadir` 与其大小。其中 QPS 并不是 MariaDB 直接给出的指标，而是 Agent 用 `_qps_cache` 保存上一次的 `Queries` 累计值与采样时间，用差值除以时间间隔得到瞬时 QPS；`buffer_pool_used_pct` 则用缓冲池已用页与总页的比值计算。数据目录大小通过 `du -sb` 获取，注意该操作在大数据目录上可能较慢，因此接口层面由后端设置了约 10 秒超时。

数据库对象管理接口遵循“先校验、后执行”的原则。`/mariadb/databases` 返回实例中的所有数据库，并用 `SYSTEM_DBS = {"information_schema", "performance_schema", "mysql", "sys"}` 标记系统库，前端据此禁止用户对系统库执行备份。`/mariadb/tables` 要求数据库名匹配 `^[A-Za-z0-9_]+$`，不满足则直接拒绝，这是防止命令参数注入的第一道防线。`/mariadb/backup` 同样先拒绝系统库，再调用 `mysqldump --single-transaction --routines --triggers --events` 做一致性逻辑备份：`--single-transaction` 保证 InnoDB 表在不锁表的情况下获得一致快照，`--routines`、`--triggers`、`--events` 保证存储过程、触发器与定时事件一并导出。备份文件命名为 `<db>_<timestamp>.sql` 并写入 `BACKUP_DIR`（默认 `/data/backup`），`/mariadb/backups` 扫描该目录返回文件列表与大小，供恢复演练和磁盘容量评估使用。平台后端会对备份接口设置 180 秒超时，因为大库的 `mysqldump` 耗时不可低估。

只读 SQL 查询 `/mariadb/query` 是 Agent 中安全设计最密集的接口。平台允许运维人员在页面上直接对业务库执行查询，这极大方便了排障，但也意味着必须防止误操作与注入。Agent 的 `_sql_validate` 采用了多层校验：第一步，去掉 SQL 中的字符串字面量、反引号标识符与注释，避免关键字出现在字符串或注释中造成误判；第二步，确认只剩一条语句，禁止用分号拼接多条 SQL；第三步，要求第一个关键字必须是 `SELECT`、`SHOW`、`DESCRIBE`、`DESC` 或 `EXPLAIN` 之一；第四步，用 `_SQL_FORBIDDEN` 正则检查写操作关键字，覆盖 `INSERT`、`UPDATE`、`DELETE`、`DROP`、`ALTER`、`CREATE`、`TRUNCATE`、`REPLACE`、`GRANT`、`REVOKE`、`SET`、`CALL`、`LOAD`、`INTO OUTFILE` 等；第五步，拒绝 `FOR UPDATE` 与 `LOCK IN SHARE MODE` 这类加锁读。对于 `SELECT` 与 `WITH`，执行时会再包一层 `SELECT * FROM (...) AS _cloudops_q LIMIT lim+1`，其中 `lim` 为 `QUERY_MAX_ROWS = 500`；多取一行的目的是判断结果是否被截断，返回体中包含 `columns`、`rows`、`rowcount`、`truncated`、`elapsed_ms`、`limit` 与规范化后的 `sql`。实际执行使用 `mysql --batch --raw -e`，子进程超时 30 秒，Agent 还实现了对输出中制表符转义序列（如 `\n`、`\t`、`\\`）的还原逻辑，以保证多行文本字段展示正确。

必须强调这一只读校验的应用层属性：它防止的是用户在界面上的误操作和简单的注入尝试，并不能替代数据库权限隔离。由于 Agent 通过本机 root 套接字执行 `mysql`，一旦服务端存在命令拼接缺陷或校验被绕过，攻击面仍然较大。在生产环境中，扩展建议是为 Agent 单独创建只有 `SELECT` 与 `SHOW VIEW` 权限的数据库账号，并在 MySQL 客户端配置中使用该账号，从而在数据库层形成第二道防线。

数据库动态参数管理同样采用白名单。`MARIADB_VAR_WHITELIST` 定义了 18 个可在线调整的变量及其类型与取值范围，例如 `max_connections` 为 10 到 100000，`slow_query_log` 只接受 `ON/OFF`，`long_query_time` 允许 0 到 3600 秒，其余包括 `max_allowed_packet`、`wait_timeout`、`interactive_timeout`、`innodb_buffer_pool_size`、`innodb_lock_wait_timeout`、`innodb_io_capacity`、`max_heap_table_size`、`tmp_table_size`、`table_open_cache`、`sort_buffer_size`、`join_buffer_size`、`query_cache_type`、`log_slow_admin_statements`、`log_queries_not_using_indexes`、`general_log`。这些变量归入 connections、performance、logging、character、network 五个分组，由 `/mariadb/variables` 按组返回当前值与元数据。修改走 `/mariadb/set-variable`，Agent 校验变量名与取值后执行 `SET GLOBAL`，并把变更追加写入 `/etc/my.cnf.d/cloudops-dynamic.cnf` 使其重启后仍然生效。需要注意，内存类参数对已有连接未必立即生效，部分参数在线调整代价较高，应结合业务低峰期评估。

日志接口 `/mariadb/logs` 支持读取 `error`、`slow`、`general` 三类日志，`tail` 行数受上限约束，读取时最多取文件尾部 512KB 并限制在 2000 行以内，避免一次性把巨大日志文件读入内存。`/mariadb/slowlog` 用于开关慢查询日志，`/mariadb/flush-logs` 执行 `FLUSH LOGS` 触发日志轮转。`/mariadb/ensure-db` 是平台部署时可选的初始化接口，用于创建数据库、账号与授权：它先校验库名与用户名是否符合正则、口令长度是否不少于 6 位，再通过本机 `mysql` 执行 `CREATE DATABASE`、`CREATE USER`、`GRANT` 等语句。该接口把口令作为请求参数，因此必须运行在受信网络并配合后端的审计与权限控制；示例中的口令一律使用占位符。

Memcached 的管理没有使用第三方客户端，而是直接通过 TCP 连接 `127.0.0.1:11211` 发送文本协议 `stats`，把返回的 `STAT key value` 解析为字典，再计算命中率 `hit_rate = get_hits / (get_hits + get_misses)` 与内存使用率 `usage_pct = bytes / limit_maxbytes`，最终返回版本、运行时长、当前连接数与总连接数、条目数、`cmd_get/cmd_set`、命中与未命中次数、淘汰次数 `evictions`、已用字节与上限、线程数等字段。`/memcached/config` 读取关键配置，`/memcached/keys` 列举键，`/memcached/get` 读取值，`/memcached/set`、`/memcached/delete`、`/memcached/flush` 执行写入与清空。需要提醒的是，`flush_all` 会清空整个实例缓存，虽然缓存可以重建，但瞬时回源压力可能压垮后端数据库，因此平台把“清空缓存”作为高风险操作单独确认，并记录审计。

OVS 与网络接口方面，Agent 提供 `/ovs`、`/ovs/flows`、`/ovs/add-flow`、`/ovs/del-flows` 与 `/network/ifstats`。前四个接口围绕 `ovs-vsctl` 与 `ovs-ofctl` 封装网桥信息与流表操作；`/network/ifstats` 则把两层数据合并：一层是 `ovs-vsctl` 以 JSON 格式输出的 Interface 表，从中提取 `external_ids` 里的 `iface-id`、`vm-uuid`、`attached-mac`，建立“虚机—网卡—OVS 接口”的映射；另一层是 `/proc/net/dev` 的收发字节计数，用来补齐每个接口的流量统计。两者结合后，平台即可在第 24 章讨论的网络拓扑页面中展示虚机网卡与 OVS 端口的对应关系。此外 POST 路由中还有 `/rabbitmq/peek`，用于通过 RabbitMQ 管理 API 查看队列或消息概况，它与后端 `server.py` 中直接访问 RabbitMQ 管理接口的监控路径并存。

## 36.5 Agent 客户端与多主机目标解析

平台后端不直接拼接 Agent 的 URL，而是通过 `agent_client.py` 统一封装。该文件只有几十行，职责清晰：从 `settings` 中读取全局的 `agent_url` 与 `agent_token`，构造请求头，再向指定路径发送 JSON 请求。它暴露的函数分为两组：

第一组是面向默认主机的 `get(path, timeout=20)` 与 `post(path, body=None, timeout=60)`。它们使用全局配置的 `agent_url` 与 `agent_token`，因此总是访问默认主机。监控总览的 IaaS 摘要、采样线程的第一、三、五段、SaaS 页面的 MariaDB/Memcached/OVS 概览等，都调用这一组函数。

第二组是面向指定主机的 `get_for(host, path, timeout=20)` 与 `post_for(host, path, body=None, timeout=60)`。它们先调用 `resolve_target(host)` 解析出本次请求应使用的基地址与令牌，再发起调用。`resolve_target` 的优先级规则是：如果传入了 `host` 字典且其中配置了 `agent_url`，则使用该 URL；否则如果 `host` 中存在 `address` 字段，则回退为 `http://<address>:9199`；两者都没有时使用全局 `agent_url`。令牌方面，若 `host["agent_token"]` 非空则优先使用主机自己的令牌，否则回退到全局 `agent_token`。最终返回 `(base_url.rstrip("/"), token)`，所有请求都经 `util.http_json` 发送，`X-Agent-Token` 头在 `_headers()` 中统一注入。

这一解析规则解释了纳管模型中的若干行为。第一，新增主机时如果只填写了 `address`，平台会在归一化阶段补全 `http://` 前缀与默认端口 `9199`，并在 `_row_out` 中返回 `agent_url_custom: false`；而如果显式填写了 `agent_url`，则 `agent_url_custom: true`，表示该主机的访问地址被单独指定，`address` 仅作展示。第二，新增主机时令牌留空是允许的，此时 `token_source` 为 `global`，意味着该主机与默认主机共享同一个 Agent 令牌；当物理主机使用独立令牌时，应为每台主机填写各自的 `agent_token`，此时 `token_source` 为 `custom`，且该令牌永远不会明文回传，接口只返回掩码。第三，对于默认主机本身，其种子记录中的令牌为空，正是依靠回退规则使用全局 `agent_token`；因此轮换全局令牌只需要修改后端配置（或 `settings`）与物理主机上的 systemd 环境，不需要修改 `hosts` 表中默认主机的记录。

从错误处理角度看，`agent_client` 把底层 HTTP 错误、超时与连接失败统一转换为带可读原因的异常，再由调用方决定是“标记主机离线”“返回字段级错误”还是“终止请求”。例如在 `hosts._probe_one` 中，任何异常都会被 `hosts._err_text` 转换：如果错误文本包含 `unauthorized`，则翻译为“Agent Token 无效或未授权”；如果包含连接拒绝或超时，则保留原始网络错误信息。`hosts.py` 中还有 `_agent_get` 之类的路由辅助函数位于 `server.py`，它们把 Agent 返回的 `code=1` 结果映射为平台的 `ApiError`，从而保持前端一致的错误结构。这种分层的价值在于：同一个 Agent 异常，在“测试主机”场景下被展示为一次失败的结果，在“加载主机详情”场景下被记录到 `errors` 列表，不会导致整个页面 500。

下面给出一段体现该客户端调用方式的示意代码，展示如何从主机记录出发访问指定主机的概览接口：

```python
# 示意图：agent_client 与 hosts 的调用关系（非仓库原文）
import agent_client

def probe_overview(host_row):
    base, token = agent_client.resolve_target(host_row)
    return agent_client.get_for(host_row, "/host/overview", timeout=5)
```

各调用点还会按操作类型指定差异化超时：探测概览 5 秒、测试主机 8 秒、服务清单与 MariaDB 状态各 10 秒、Memcached 6 秒、OVS 8 秒、重启服务 120 秒。这解释了“总览中显示离线、详情页却能看到部分数据”的现象：详情接口超时更长，且各组件独立容错。

## 36.6 多主机纳管模型与默认主机隔离

主机纳管的数据模型围绕 `hosts` 表展开，该表在 `store.py` 中定义，同时兼容 SQLite 与 MariaDB 两种后端。表结构不追求覆盖所有 CMDB 字段，而是聚焦“平台如何找到并认证这台主机”这一核心问题，关键字段如表 36-3 所示。

表 36-3 `hosts` 表关键字段与语义

| 字段 | 类型与约束 | 语义 |
| --- | --- | --- |
| `id` | 整型主键，自增 | 主机唯一标识 |
| `name` | 唯一，最长 128 字符 | 展示名称，未填写时由地址或主机名推导 |
| `address` | 可空 | 主机地址，可填 `host`、`host:port` 或完整 URL |
| `agent_url` | 唯一（非空时） | Agent 基地址，归一化后形如 `http://<host>:9199` |
| `agent_token` | 可空 | 该主机专用令牌，空表示回退全局令牌 |
| `role` | 角色枚举 | 主机角色，如通用、OpenStack 控制节点、K8s 节点等 |
| `env` | 环境枚举 | 所属环境，如生产、预发、测试、开发、实验 |
| `description` | 最长 500 字符 | 备注信息 |
| `enabled` | 布尔 | 是否启用，禁用后不参与在线探测 |
| `last_status` | 文本 | 最近一次探测结果，`online` 或 `offline` |
| `last_error` | 文本 | 最近一次探测失败原因 |
| `last_seen` | 时间戳 | 最近一次成功或失败探测的时间 |
| `last_hostname` | 文本 | 最近一次探测到的远端主机名 |
| `created_at`、`updated_at` | 时间戳 | 创建与更新时间 |

角色枚举定义了 8 个键：`general`（通用）、`openstack-control`（OpenStack 控制节点）、`openstack-compute`（OpenStack 计算节点）、`k8s-node`（Kubernetes 节点）、`database`（数据库）、`middleware`（中间件）、`storage`（存储）、`network`（网络）；环境枚举定义了 5 个键：`production`（生产）、`staging`（预发）、`test`（测试）、`dev`（开发）、`lab`（实验）。这些枚举在前端渲染为不同颜色的标签，但本章关注的是它们在后端的归一化：为方便手工导入，`hosts.py` 定义了 `ROLE_ALIASES` 与 `ENV_ALIASES`，允许用户输入“数据库”“db”“生产”“prod”等中英文别名，最终统一映射到规范键；如果别名也无法识别，则回退到默认值 `general` 与 `production`，而不是直接拒绝整条记录，这种“宽松归一化、严格唯一性校验”的策略提高了批量导入的容错性。

`_normalize_fields` 负责把用户输入整理成可入库的结构。它先处理 `address` 与 `agent_url` 的兼容关系：如果用户把 `http://192.168.43.6:9199` 或 `192.168.43.6:9199` 贴进了 `address`，函数会识别出协议与端口，把完整 URL 移到 `agent_url` 并把 `address` 规范为纯主机名；如果只填了 `192.168.43.6`，则自动补上 `http://` 与默认端口 `9199`，因为 `DEFAULT_AGENT_PORT` 为 9199。若 `address` 与 `agent_url` 都为空则报错；`name` 为空时依次用 `address` 或 `agent_url` 的主机名兜底；名称长度限制为 128，描述限制为 500，令牌限制为 512。角色与环境经别名归一化，`enabled` 支持布尔值、数字以及中文“是/否”、英文“true/false”等表示，统一转换为布尔。随后 `_ensure_unique` 校验名称唯一与 `agent_url` 唯一，避免两台主机指向同一个 Agent 造成监控数据混杂。

“默认主机”是整个多主机模型的锚点。`ensure_default_host()` 的逻辑是：读取本地 `settings` 中的 `_hosts_seeded` 标记，如果尚未执行过种子初始化且 `hosts` 表为空、同时全局 `agent_url` 已配置，则从 `agent_url` 解析出主机地址，向表中插入一条名为“默认主机”的记录，其 `agent_token` 为空（回退全局令牌）、角色为 `general`、环境为 `production`，描述由脚本自动生成；随后写入 `_hosts_seeded` 标记，防止后续被重复创建。这一设计的用意是保持向后兼容：在引入多主机纳管之前，平台只通过全局 `agent_url` 访问唯一一台物理主机；引入多主机后，这台主机需要出现在主机列表中，但其认证信息不应复制一份到数据库里，以免轮换令牌时出现两处配置不一致。因此默认主机在数据上是“轻记录”，真正的地址与令牌仍以全局配置为准。

由此引出了平台主机与外部主机的隔离机制。`_is_platform_host(row)` 把一条主机记录经 `resolve_target` 解析后的 URL 与全局 `agent_url` 做（忽略大小写的）比较，若相同则判定为平台主机，否则为外部主机。`_row_out` 为每条记录返回 `is_platform` 布尔值，前端据此在列表上给出标识，而监控接口则据此划分数据归属：`hosts.overview_external_payload()` 会遍历全部主机，把平台主机单独计数为 `platform_count`，仅把外部主机放入返回的 `rows` 与 `summary`；监控总览的 `/api/monitor/layers` 使用全局 Agent 采集的数据描述平台自身所在的 IaaS 主机，而 `/api/monitor/external` 展示外部主机。这种隔离避免了“同一台物理机既在平台自身监控中又在外部主机列表中”的重复统计，也使得外部主机列表的在线率、平均 CPU、平均内存等汇总值不会混入平台自身。采样线程同样遵循这一边界：第一段用全局客户端采集默认主机指标并写入 `host_cpu`、`host_mem` 等固定指标名；第二段遍历所有启用且在线的主机（含默认主机），按 `host_<id>_cpu`、`host_<id>_mem`、`host_<id>_disk` 写入带主机 ID 的动态指标名，其中外部主机的趋势由外部监控接口按 ID 读取，供前端为每台外部主机绘制独立趋势。

令牌管理在接口层做了最小化暴露。`_mask` 函数对令牌做掩码：长度足够时保留前 4 位与后 4 位，中间以 `***` 代替，较短时保留前 2 位；`_row_out` 只返回 `agent_token_masked` 与 `token_source`，从不返回原始令牌。`token_source` 有三个取值：主机配置了独立令牌时为 `custom`，回退全局令牌时为 `global`，两者都不存在时为 `none`。更新主机时，前端提交的令牌字段若为字符串 `"******"`，后端视为“未修改”并保留原值；若需要清空自定义令牌，则显式传入 `clear_token: true`，后端把 `agent_token` 置空，使其重新回退全局令牌。这个约定与第 47 章通知渠道密钥的掩码保留语义一致，都是为了避免“编辑其他字段时把密码覆盖成掩码字符串”的经典缺陷。

主机的增删改与批量启停都记录审计日志。新增主机记录“添加物理主机”，修改记录“修改物理主机”，删除记录“删除物理主机”；`batch_action(ids, action)` 支持 `enable`、`disable`、`delete` 三种动作，单次最多处理 200 台主机，并在校验后逐台执行、汇总成功与失败数量。禁用主机只是把 `enabled` 置为假，记录仍然保留，历史指标 `host_<id>_*` 也不会被立即删除；重新启用后采样线程会在下一轮恢复写入。真正删除主机后，其历史指标会随着 48 小时保留期自然消失，但 `hosts` 表记录不可恢复，因此删除动作需要谨慎。

## 36.7 在线探测、主机详情与批量导入

主机列表页每加载一次，都会触发一轮在线探测。`overview_all(timeout=5)` 先读取所有主机记录，再使用 `ThreadPoolExecutor` 并发探测，工作线程数取 `min(8, len(rows))`，对每条启用记录调用 `_probe_one(row, timeout=5)`，对禁用记录则不发起网络请求，直接以禁用状态构造结果。`_probe_one` 向目标主机请求 `/host/overview`，记录开始与结束时间计算 `latency_ms`；成功时返回 `online`、概览字段与延迟，失败时返回 `offline`、原始错误文本（经 `_err_text` 翻译）与延迟。无论成功失败，都会调用 `_persist_probe` 把 `last_status`、`last_error`、`last_seen` 写回 `hosts` 表，成功时还会更新 `last_hostname`，使页面在探测尚未完成或网络抖动时仍能展示最近一次已知状态。

`summarize` 对探测结果做聚合，返回 `total`（总数）、`enabled`（启用数）、`disabled`（禁用数）、`online`（在线数）、`offline`（离线数）以及 `cpu_avg`、`mem_avg`、`disk_avg`、`latency_avg` 四项平均值。平均值的计算只纳入在线主机，避免离线主机的零值拉低整体水位。`list_payload` 把这些结果组织为 `{rows, stats, meta, generated_at}` 四段，其中 `meta` 包含角色与环境的枚举定义，供前端渲染筛选器与标签，`generated_at` 用于展示数据新鲜度。外部监控接口 `overview_external_payload` 复用同一套探测逻辑，但只把非平台主机放入 `rows` 并返回 `platform_count`。

单机测试接口 `test_host(hid)` 与列表探测的差别在于目的与返回内容。它会针对指定主机调用 `/host/overview`（平台路由层超时约 8 秒），成功后更新持久化字段，记录审计动作“测试物理主机”，并返回一份摘要：`ok`、`detail`、`latency_ms`、`hostname`、`os`、`kernel`、`cpu_count`、`cpu_percent`、`mem_percent` 与 `time`；失败时返回 `ok: false` 与可读错误。测试的价值在于验证“地址、端口、令牌、防火墙”四项配置是否同时正确：如果连接被拒绝，通常是地址或端口错误；如果返回“Agent Token 无效或未授权”，说明网络可达但令牌不匹配；如果超时，则可能是防火墙丢包或主机自身负载过高无法在超时内响应。由于 `_probe_one` 与 Agent Think 都读取 `/host/overview`，单机测试成功基本可以确认后续详情采集的主机段与系统段可用。

主机详情 `host_detail(hid)` 则一次性并行获取五类信息，每类使用独立的超时与容错：`/host/overview`（约 8 秒）、`/services`（约 10 秒）、`/mariadb/status`（约 10 秒）、`/memcached`（约 6 秒）、`/ovs`（约 8 秒）。实现上使用线程池并发发起请求，把各段的成功结果与失败原因分别收集，最终组装出 `services` 列表、`systemd` 汇总（`total`、`active`、`down`）、`mariadb`、`memcached`、`ovs` 四个业务块、`errors` 列表与 `probe` 信息。关键在于“部分失败不拖垮整页”：例如某台外部主机没有安装 Memcached，则 `memcached` 字段为空、`errors` 中记录对应原因，但主机概览与 systemd 清单仍正常展示；而如果主机被禁用，接口直接返回空结构，避免对已下线主机发起无意义的网络请求。这种字段级降级与前文的分层监控思想一致。

批量导入是纳管几十台主机时最常用的入口。`parse_import_text(text)` 支持多种文本格式：标准 JSON 数组、带 `items` 或 `hosts` 键的 JSON 对象、单条 JSON 对象、每行一个 JSON 对象的 JSON Lines，以及 CSV/TSV 表格。对于表格格式，函数会先检测分隔符（制表符、逗号、分号），再用首行判断是否存在可识别的表头；表头通过 `FIELD_ALIASES` 映射到规范字段名，这些别名覆盖了中英文常见写法，例如“名称/主机名/name”“地址/主机地址/address”“Agent 地址/agent_url/url”“角色/role/类型”“环境/env”“令牌/token/agent_token”“描述/备注/description”“端口/port”等。如果首行中没有任何一个核心字段（名称、地址、Agent 地址）被识别为表头，则把整段文本视作无表头数据，按 `name, address, role, env, description` 的固定列序解析。解析出的每一行再经过 `normalize_import_item` 归一化，复用单条新增时的字段规则；格式错误或缺少地址的行会记录错误原因。

表 36-4 批量导入中的字段别名与归一化示例

| 规范字段 | 可识别的中英文别名（示例） | 归一化行为 |
| --- | --- | --- |
| `name` | 名称、主机名、主机名称、name、hostname | 去首尾空白，超长截断至 128；为空时由地址推导 |
| `address` | 地址、主机地址、IP、address、ip、host | 若含协议或端口则拆出 `agent_url`，否则补 `http://` 与 `:9199` |
| `agent_url` | Agent 地址、agent、agent_url、url、api | 校验 http/https，统一去掉末尾斜杠 |
| `agent_token` | 令牌、Token、agent_token、token | 原样保存，接口永不回显明文 |
| `role` | 角色、类型、role、type | 经 `ROLE_ALIASES` 映射，无法识别回退 `general` |
| `env` | 环境、env、environment | 经 `ENV_ALIASES` 映射，无法识别回退 `production` |
| `description` | 描述、备注、说明、description、remark | 截断至 500 字符 |

`batch_import(items, user, mode, max=500)` 是导入的执行层：限制单次最多 500 条，对批次内部按名称与 `agent_url` 去重，再与数据库已有记录按名称或 `agent_url` 匹配。匹配到已有记录时，`skip` 模式跳过，`update` 模式调用 `update_host` 更新字段（未提供令牌时保留原值）；未匹配则创建。完成后记录审计“批量导入物理主机”，详情形如“共 N 条：新建 x、更新 y、跳过 z、失败 w”，返回体包含逐条结果，便于前端展示失败原因。

下面是一份可直接导入的 CSV 示例，演示了中英文混合表头与占位符令牌的写法：

```csv
名称,地址,角色,环境,Token,描述
数据库节点-1,192.168.43.6:9199,数据库,生产,<AGENT_TOKEN_DB1>,MariaDB 从库
中间件节点-1,192.168.43.7,中间件,测试,,RabbitMQ 与 Memcached
```

这段 CSV 中，第一行经过别名映射得到 `name, address, role, env, agent_token, description`；第一条记录的地址包含端口，归一化后 `agent_url` 为 `http://192.168.43.6:9199`、`address` 为 `192.168.43.6`，令牌来源为 `custom`；第二条记录没有填写令牌，归一化后补全默认端口 9199，`token_source` 为 `global`，角色与环境分别映射为 `middleware` 与 `test`。需要提醒的是，示例中的令牌必须替换为真实环境的值，并且不要在共享文档或代码仓库中保存真实令牌。

## 36.8 systemd 部署、安全加固与故障排查

Agent 的部署依赖两个文件：物理主机上的 `/opt/cloudops-agent/agent.py` 与 systemd 单元 `cloudops-agent.service`。单元文件位于仓库的 `platform/k8s/cloudops-agent.service`，其核心配置为：`[Unit]` 段声明依赖网络目标以及 `mariadb.service`、`rabbitmq-server.service`，表示这些服务停止时 Agent 也随之停止或在其后启动；`[Service]` 段使用 `Type=simple`，执行 `/usr/bin/python3 /opt/cloudops-agent/agent.py`，配置 `Restart=always` 与 `RestartSec=3` 实现异常退出后的自动拉起，并通过 `Environment` 注入 `AGENT_PORT=9199`、`AGENT_TOKEN=<AGENT_TOKEN>`、`BACKUP_DIR=/data/backup`。注意仓库中的单元文件为了实验环境开箱可用，曾经写入过默认令牌；在正式环境与本书示例中必须替换为高强度随机值，并限制单元文件的读取权限（建议 `600`，属主为 root）。

`platform/deploy-platform.sh` 把部署过程串成固定步骤。脚本首先把 `agent.py` 与单元文件复制到物理主机的目标路径，执行 `systemctl daemon-reload` 并启用、重启 `cloudops-agent`，随后用 `curl` 携带令牌访问本机 `http://127.0.0.1:9199/health` 验证服务启动；在此基础上，脚本把后端、前端与 K8s 清单通过 `tar` 经 SSH 同步到 Kubernetes Master 的 `/opt/cloudops/app`，下载 `pymysql` 的离线 wheel 到 `backend/pylibs` 以支持 MariaDB 后端，按需更新 Agent，应用 `platform.yaml` 并等待 `NodePort 30888` 对应的 `/api/health` 返回正常。脚本还支持 `--sync-only` 模式，此时只同步代码并通过 `kubectl -n cloudops rollout restart deploy/cloudops-platform` 触发重建，适合不改动物理主机侧的快速迭代。整个流程意味着 Agent 与平台后端是分别部署、分别重启的：更新 Agent 只需替换文件并重启 systemd 单元，后端 Pod 无需滚动；更新后端只触发 Deployment 重建，不会中断主机上的数据库与监控进程。

在安全方面，现有实现已经具备几项基础控制，但仍需清醒认识其边界。已有的控制包括：除 `/health` 外的所有路由都要求 `X-Agent-Token`；服务重启采用白名单；SQL 查询做多层语法校验与行数限制；数据库名与表名校验正则；系统库禁止备份；动态参数采用 18 项白名单；路径参数与备份目录受控；所有来自平台的写操作在后端记录审计日志。仍存在的边界包括：Agent 以 root 身份运行（调用 `systemctl` 与 root 套接字登录 MySQL 所必需），一旦 Agent 代码存在命令注入漏洞影响较大；Agent 监听 `0.0.0.0:9199` 且使用明文 HTTP，令牌可能被同网段嗅探；只读 SQL 校验在应用层完成而非数据库权限层；`/prometheus/rules-sync` 可覆盖规则文件；`/mariadb/ensure-db` 可创建账号；Agent 默认令牌曾以明文写在仓库配置中。针对这些边界，可实施的加固措施如下，其中需要改动仓库之外配置的部分标注为“扩展建议”。

第一，网络层收敛。使用主机防火墙（如 `firewalld`）只允许 Kubernetes 节点与 Pod 网段访问 9199 端口，例如通过富规则限制来源网段，其他地址一律拒绝；同时把平台后端访问 Agent 的地址固定为物理主机的内网地址，而不是对外地址。对于跨网段或生产环境，扩展建议是在 Agent 前增加 Nginx 反向代理并启用 TLS 客户端证书或至少 HTTPS，Agent 继续只监听 `127.0.0.1`，由代理完成认证与加密；这样无需修改 `agent.py` 的协议，只需把 `agent_url` 改为代理地址并把证书校验逻辑加入 `agent_client`。

第二，令牌治理。为每台主机生成独立的随机令牌，避免“一机泄露、全网可用”；`hosts` 表只保存主机专属令牌，全局令牌仅作为默认主机与未单独配置主机时的回退。令牌通过 systemd 的 `EnvironmentFile`（权限 `600`）注入，避免出现在命令行与进程环境可见范围之外；定期轮换时可先在后端新增令牌列表或扩展 `X-Agent-Token` 支持双令牌过渡，这是扩展建议。严禁在脚本、文档、Git 仓库中使用真实令牌，所有示例使用 `<AGENT_TOKEN>` 占位符。

第三，最小权限运行。扩展建议为 Agent 创建专用系统用户 `cloudops`，把 systemd 单元改为 `User=cloudops`，并通过 sudoers 精确授予白名单单元的 `systemctl restart/is-active/show` 权限；MariaDB 侧配置只读账号与受限的 `mysqldump` 权限；对 `/etc/prometheus/rules/` 与 `/data/backup/` 设置目录权限与 SELinux/AppArmor 策略。还可在单元中加入 `NoNewPrivileges=true`、`PrivateTmp=true`、`ProtectSystem=strict` 与 `ReadWritePaths=/data/backup /etc/prometheus/rules /etc/my.cnf.d /var/lib/mysql` 等沙箱选项，但需逐项验证 `systemctl` 与 `mysql` 能否在沙箱内正常工作。

常见故障与排查路径可归纳为表 36-5。

表 36-5 主机 Agent 与纳管常见故障排查

| 现象 | 可能原因 | 排查与处理 |
| --- | --- | --- |
| 测试主机提示“Agent Token 无效或未授权” | 请求头令牌与 Agent 环境变量不一致；主机配置了错误的自定义令牌 | 核对 `hosts` 中 `token_source`，在物理主机执行 `systemctl show cloudops-agent` 检查环境；清空自定义令牌回退全局后重试 |
| 连接被拒绝（Connection refused） | Agent 未启动、端口错误、`agent_url` 缺少端口被归一化为默认 9199 但实际监听其他端口 | 在物理主机执行 `systemctl status cloudops-agent` 与 `ss -lntp \| grep 9199`，检查 `AGENT_PORT` 与防火墙 |
| 列表探测显示离线但网络可达 | 请求超时；主机负载高导致 `/host/overview` 或 `systemctl` 执行缓慢；令牌错误也会被归为失败 | 查看 `last_error`；提高 `/api/hosts/overview` 的 `timeout` 参数；单独调用 `/host/overview` 测量耗时 |
| 主机详情部分为空 | 对应组件未安装或接口超时 | 查看返回的 `errors` 列表；确认 Memcached、OVS、MariaDB 是否在该主机运行 |
| 重启服务被拒绝 | 服务名不在 `RESTART_WHITELIST` 中 | 检查服务名拼写；Neutron 各代理与 `ovs-provider` 设计上不支持一键重启 |
| SQL 查询返回参数错误 | 语句含写关键字、多条语句、以非查询关键字开头或使用加锁读 | 确认仅一条 SELECT/SHOW/DESCRIBE/EXPLAIN，去掉 `FOR UPDATE` 与分号拼接 |
| 数据库备份失败 | 目标是系统库；`BACKUP_DIR` 缺失或空间不足；`mysqldump` 超时 | 确认数据库非 `SYSTEM_DBS`；检查目录权限与磁盘余量；大库延长超时 |
| 批量导入全部被跳过 | 库中已存在同名或同 `agent_url` 主机，且 `mode=skip` | 查看导入结果中的 `action` 字段，改用 `mode=update` 或修改名称与地址 |
| 外部主机汇总数量少一台 | 该地址与全局 `agent_url` 相同，被判定为平台主机 | 查看记录的 `is_platform` 标志；这是预期隔离行为，不应重复纳管默认主机 |
| 监控页面看不到外部主机趋势 | 主机被禁用或离线；采样尚未积累足够点数 | 启用主机并等待至少两轮 30 秒采样；检查 `host_<id>_cpu` 是否写入 |

## 本章小结

本章围绕 CloudOps 的物理主机采集与纳管体系，先解释了主机 Agent 存在的必然性：平台后端运行在 Kubernetes Pod 中，无法直接观测宿主机 systemd、`/proc`、本地数据库套接字与 OVS 数据面；独立部署、仅依赖 Python 标准库、以声明式路由表暴露能力的 `agent.py` 在部署边界与最小权限面之间取得了平衡。随后剖析了 Agent 的通信模型：`ThreadingHTTPServer` 绑定 9199 端口，所有请求经 `X-Agent-Token` 校验，响应统一封装为 `{code, msg, data}`，非法令牌返回 401 与 `unauthorized`，后端再由 `_err_text` 翻译为可读提示。

在采集与运维接口层面，本章详细分析了 `/host/overview` 对 `/proc` 与磁盘、网卡统计的读取与计算，`/services` 对 22 个 systemd 单元的并发状态查询，重启白名单 `RESTART_WHITELIST` 的 17 个单元及其安全动机，以及 MariaDB 状态、库表枚举、`mysqldump` 备份、只读 SQL 五层校验、18 项动态参数白名单、日志读取、Memcached 文本协议统计与 OVS/网卡映射。`agent_client.py` 通过 `resolve_target` 实现了“主机专属优先、全局回退”的地址与令牌解析。

在纳管模型上，`hosts` 表以名称与 `agent_url` 双唯一约束组织多主机，角色与环境支持中英文别名归一化；`ensure_default_host` 以 `_hosts_seeded` 标记完成一次性种子初始化；`_is_platform_host` 通过解析后的 URL 对比把平台主机从外部主机中剥离，监控、采样与汇总均据此隔离。在线探测以最多 8 个并发线程请求 `/host/overview` 并持久化最近状态，单机测试与五路并发的详情聚合提供了字段级容错；批量导入支持 JSON、JSON Lines 与 CSV/TSV 多种格式、表头别名与无表头兜底，批内与库内双重去重，并提供跳过与更新两种模式。最后，本章对照现有安全控制与边界，从网络收敛、令牌治理、最小权限运行与审计补强四个方向提出了加固建议，并给出了按现象分类的故障排查表。

## 思考与实践

1. **架构分析题**：`agent.py` 采用“声明式路由表 + 单一 `Handler`”实现，而不是让后端通过 SSH 执行脚本。请从鉴权边界、命令注入风险、审计粒度、并发模型与部署复杂度五个维度比较两种方案的优劣，并说明如果保留 HTTP 方案但需要支持“执行只读诊断命令”，应如何设计才能避免退化为任意命令执行通道。

2. **机制推理题**：某运维人员修改了全局 `settings` 中的 `agent_url` 指向一台新主机，但没有修改 `hosts` 表中的“默认主机”记录。请结合 `ensure_default_host`、`_is_platform_host` 与 `resolve_target` 的实现，推断主机列表中默认主机的 `is_platform`、`token_source` 与测试结果会分别发生什么变化，以及外部主机列表是否会重复出现新主机；如果要让平台平滑迁移到新主机，需要执行哪些操作。

3. **安全实践题**：阅读 `agent.py` 中 `_sql_validate` 的校验流程，构造三条可能绕过该函数但最终被 MariaDB 拒绝或产生非预期结果的 SQL，说明如何通过数据库账号权限与 `SELECT` 子查询包装进一步收紧；再结合 `MARIADB_VAR_WHITELIST`，设计新增一个可调参数时需要补充的元数据与校验。

4. **故障排查题**：在实验环境中，主机列表显示一台外部主机“离线”，但直接在该主机上执行 `curl -H "X-Agent-Token: ..." http://127.0.0.1:9199/host/overview` 返回正常。请列出至少四种可能原因并给出验证命令或接口调用，并说明 `/api/hosts/{id}` 详情接口与 `/api/monitor/external` 对该主机的表现差异。

