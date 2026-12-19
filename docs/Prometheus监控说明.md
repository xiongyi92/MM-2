# OpenStack 单节点 Prometheus 监控部署说明

> 📁 **文件位置**：本文档位于 `docs/`。仪表盘 JSON 在 `../config/grafana-openstack-dashboard.json`，部署脚本在 `../scripts/deploy-monitoring.sh`，生成工具在 `../scripts/gen_grafana_dashboard.py`。
> 主机：`192.168.43.5`（openEuler 24.03 LTS SP2，OpenStack Antelope 单机 all-in-one）
> 部署时间：2026-12-19

## 一、监控入口

| 组件 | 地址 | 账号 / 说明 |
|---|---|---|
| **Grafana** | http://192.168.43.5:3000 | `admin` / `Xiong123456`（仪表盘在 **OpenStack** 目录） |
| **Prometheus** | http://192.168.43.5:9090 | 无认证，Status → Targets 看抓取状态 |
| **Alertmanager** | http://192.168.43.5:9093 | 无认证，查看当前告警 |
| openstack-exporter | http://192.168.43.5:9180/metrics | OpenStack 业务指标（85 条） |
| node_exporter | http://192.168.43.5:9100/metrics | 主机 CPU / 内存 / 磁盘 / 网络 |
| blackbox_exporter | http://192.168.43.5:9115 | 端点探测（经 Prometheus `/probe` 调用） |

## 二、组件清单

| 组件 | 版本 | 安装方式 | 监听端口 | 作用 |
|---|---|---|---|---|
| Prometheus | 2.53.3 | RPM (`prometheus2`) | 9090 | 时序库 + 抓取 + 告警规则评估 |
| Alertmanager | 0.26.0 | RPM (`alertmanager`) | 9093 | 告警分组 / 静默 / 路由 |
| Grafana | 9.2.10 | RPM (`grafana`) | 3000 | 可视化仪表盘 |
| node_exporter | 1.7.0 | RPM (`node_exporter`) | 9100 | 宿主机指标 |
| blackbox_exporter | 0.24.0 | RPM (`blackbox_exporter`) | 9115 | HTTP/TCP 可用性探测 |
| openstack-exporter | 1.7.0 | 官方 Go 二进制 → `/usr/local/bin` | 9180 | OpenStack API 指标（Nova/Neutron/Glance/Keystone/Placement） |

资源占用：整套栈新增内存约 **0.5~0.7 GB**（部署前已用 5.9 GB → 部署后 6.4 GB / 15 GB），磁盘主要是 Prometheus TSDB（保留 15 天，`/var/lib/prometheus/data`）。

## 三、采集架构

```
                          ┌─────────────────────────────────────────┐
                          │            Prometheus :9090             │
                          │  scrape_interval 30s / 保留 15 天        │
                          └───┬─────────┬──────────┬──────────┬─────┘
                              │         │          │          │
              ┌───────────────┘         │          │          └────────────────┐
              ▼                         ▼          ▼                           ▼
   ┌────────────────────┐   ┌─────────────────┐  ┌──────────────────┐  ┌──────────────────┐
   │ node_exporter:9100 │   │ openstack-exp   │  │ blackbox_exp     │  │ prometheus self  │
   │ 宿主机指标          │   │ :9180 (60s)     │  │ :9115 /probe     │  │ :9090            │
   └────────────────────┘   └────────┬────────┘  └────────┬─────────┘  └──────────────────┘
                                     │ OpenStack API      │ HTTP / TCP
                                     ▼                    ▼
                 ┌───────────────────────────────┐   ┌──────────────────────────────┐
                 │ Keystone 5000 / Nova 8774     │   │ HTTP: 5000/v3, 8774/v2.1,    │
                 │ Neutron 9696 / Glance 9292    │   │   8778, 9292, 9696, /dashboard│
                 │ Placement 8778                │   │ TCP : 3306, 5672, 11211,     │
                 └───────────────────────────────┘   │   6080, 127.0.0.1:6640       │
                                                     └──────────────────────────────┘

   Prometheus ──(告警规则评估)──▶ Alertmanager :9093
   Grafana :3000 ──(数据源 http://127.0.0.1:9090)──▶ Prometheus
```

关键点：

- **openstack-exporter 走 OpenStack 公有 API**，使用 `admin` 账号（`/etc/openstack-exporter/clouds.yaml`，权限 640 root:prometheus）。不直连数据库，因此指标语义与 API 一致。
- 抓取间隔：openstack-exporter **60s**（单次全量采集约 1.3s，涉及 5 个服务的 API 调用），其余 30s。
- 黑盒探测从宿主机发起：HTTP 端点接受 `200/300/401` 视为存活（Glance 根路径返回 300，未认证的 API 返回 401 也说明服务在监听）；OVSDB 6640 仅监听 `127.0.0.1`，所以探测目标写的是 `127.0.0.1:6640`。

## 四、抓取任务（14 个目标）

| job | 目标 | 间隔 | 说明 |
|---|---|---|---|
| `prometheus` | `127.0.0.1:9090` | 30s | 自身 |
| `node` | `192.168.43.5:9100` | 30s | 主机资源 |
| `openstack-exporter` | `127.0.0.1:9180` | 60s | OpenStack 指标 |
| `blackbox-http` | `:5000/v3`、`:8774/v2.1`、`:8778/`、`:9292/`、`:9696/`、`/dashboard/auth/login/` | 30s | Keystone / Nova / Placement / Glance / Neutron / Horizon |
| `blackbox-tcp` | `:3306`、`:5672`、`:11211`、`:6080`、`127.0.0.1:6640` | 30s | MariaDB / RabbitMQ / Memcached / novncproxy / OVSDB |

## 五、OpenStack 指标（openstack-exporter，85 条）

按服务分组（`openstack_` 前缀）：

| 服务 | 主要指标 | 含义 |
|---|---|---|
| **Nova** | `openstack_nova_up`、`openstack_nova_total_vms`、`openstack_nova_server_status{name,status,...}`、`openstack_nova_agent_state{service,hostname}`、`openstack_nova_limits_vcpus_used/max`、`openstack_nova_limits_memory_used/max`、`openstack_nova_limits_instances_used/max`、`openstack_nova_flavors`、`openstack_nova_availability_zones` | 服务存活、实例数量与状态、nova-compute/conductor/scheduler 状态、各项目配额与用量 |
| **Neutron** | `openstack_neutron_up`、`openstack_neutron_agent_state{service}`、`openstack_neutron_networks`、`openstack_neutron_subnets`、`openstack_neutron_ports`、`openstack_neutron_routers`、`openstack_neutron_floating_ips`、`openstack_neutron_network_ip_availabilities_used/total`、`openstack_neutron_security_groups` | 网络/子网/端口/路由/浮动 IP 数量、4 个 agent 状态、子网 IP 余量 |
| **Glance** | `openstack_glance_up`、`openstack_glance_images`、`openstack_glance_image_bytes{name}` | 镜像服务存活、镜像数量与容量 |
| **Keystone** | `openstack_identity_up`、`openstack_identity_projects`、`openstack_identity_users`、`openstack_identity_domains`、`openstack_identity_regions`、`openstack_identity_project_info` | 认证服务存活、项目/用户/域数量 |
| **Placement** | `openstack_placement_up`、`openstack_placement_resource_usage{resourcetype}`、`openstack_placement_resource_total`、`openstack_placement_resource_allocation_ratio` | 资源提供者状态、VCPU/MEMORY_MB/DISK_GB 总量与已分配 |

**主动禁用的部分**（避免无意义的报错与开销）：

- 未部署的服务：`volume`(Cinder)、`object-store`(Swift)、`load-balancer`(Octavia)、`container-infra`(Magnum)、`dns`(Designate)、`baremetal`(Ironic)、`gnocchi`、`database`(Trove)、`orchestration`(Heat) —— 启动参数 `--disable-service.*`。
- `nova-running_vms`：本机无 KVM（`virt_type=qemu`），hypervisor 的 `cpu_info` 为空，openstack-exporter 解析时报 `CPUInfo has unexpected type: <nil>`，用 `--disable-metric nova-running_vms` 关闭。
- `nova-security_groups`：Nova 的 `os-security-groups` 接口返回 404（安全组由 Neutron 提供，已由 `openstack_neutron_security_groups` 覆盖），用 `--disable-metric nova-security_groups` 关闭。

## 六、告警规则（10 条）

配置文件 `/etc/prometheus/rules/*.yml`，全部 `health=ok`。

### openstack.yml（4 条）

| 告警 | 表达式 | 持续 | 级别 |
|---|---|---|---|
| `OpenStackExporterDown` | `up{job="openstack-exporter"} == 0` | 3m | critical |
| `OpenStackServiceDown` | `openstack_nova_up == 0 or openstack_neutron_up == 0 or openstack_glance_up == 0 or openstack_identity_up == 0 or openstack_placement_up == 0` | 3m | critical |
| `OpenStackNovaAgentDown` | `openstack_nova_agent_state == 0` | 2m | warning |
| `OpenStackNeutronAgentDown` | `openstack_neutron_agent_state == 0` | 2m | warning |

### host.yml（5 条）

| 告警 | 表达式 | 持续 | 级别 |
|---|---|---|---|
| `NodeExporterDown` | `up{job="node"} == 0` | 2m | critical |
| `HostHighCpuLoad` | CPU 使用率 > 90% | 10m | warning |
| `HostMemoryLow` | 可用内存 < 10% | 5m | warning |
| `HostDiskSpaceLow` | 根分区可用 < 15% | 5m | warning |
| `HostFilesystemReadOnly` | `node_filesystem_readonly == 1` | 1m | critical |

### blackbox.yml（1 条）

| 告警 | 表达式 | 持续 | 级别 |
|---|---|---|---|
| `EndpointProbeFailed` | `probe_success == 0` | 2m | critical |

### 告警通知

当前 Alertmanager 只配了默认接收器 `default`（不对外发通知，只在 :9093 UI 查看）。要接邮件 / 企业微信 / 钉钉，编辑 `/etc/prometheus/alertmanager.yml` 的 `receivers` 与 `route.receiver`，然后：

```bash
systemctl reload alertmanager   # 或 systemctl restart alertmanager
amtool check-config /etc/prometheus/alertmanager.yml
```

## 七、Grafana 仪表盘

两个仪表盘都通过文件 provisioning 自动加载（`/etc/grafana/provisioning/dashboards/openstack.yml`，文件目录 `/var/lib/grafana/dashboards/`，归属 **OpenStack** 文件夹）：

### 1. OpenStack 单节点监控（自建，uid `openstack-aio`，29 个面板）

按本环境实际指标定制，五块：

- **概览**：5 个核心服务 UP/DOWN（nova/neutron/glance/keystone/placement）、实例总数、运行中实例数、镜像/网络/项目数、当前 firing 告警数
- **计算 (Nova / Placement)**：实例状态分布环形图、各项目 vCPU / 内存 使用量与配额、Nova 服务状态表（service/hostname/adminState）、Placement 资源分配（已用 vs 总量）
- **网络 (Neutron)**：4 个 agent 状态表、各子网 IP 已用/总量、浮动 IP 总数与异常数
- **主机资源 (node_exporter)**：CPU/内存/根分区使用率、系统负载、ens33 吞吐、镜像总容量、根分区可用空间、运行时间、总内存
- **可用性探测 (blackbox_exporter)**：11 个 HTTP/TCP 端点的 probe_success（UP/DOWN 红绿）与探测耗时

### 2. Node Exporter Full（社区标准，ID 1860，uid `rYdddlPWk`，28 个面板）

从 grafana.com 导入，节点级详细指标（CPU 分核、内存明细、磁盘 IO、文件系统、网络、进程等）。

数据源：`Prometheus`（uid `prometheus`，`http://127.0.0.1:9090`，默认数据源，由 `/etc/grafana/provisioning/datasources/prometheus.yml` 管理）。

> 仪表盘 JSON 源文件也在交付目录里：`grafana-openstack-dashboard.json`（由 `scripts/gen_grafana_dashboard.py` 生成），需要改面板时改生成脚本后重新注入/导入即可。

## 八、常用运维操作

```bash
# 查看所有服务状态
systemctl status prometheus node_exporter alertmanager openstack-exporter blackbox_exporter grafana-server --no-pager

# 查看抓取目标（或浏览器打开 Prometheus → Status → Targets）
curl -s http://127.0.0.1:9090/api/v1/targets | python3 -m json.tool | less

# 查当前告警
curl -s http://127.0.0.1:9090/api/v1/alerts
curl -s http://127.0.0.1:9093/api/v2/alerts

# 改完 Prometheus 配置/规则后：先校验，再热加载（已开 --web.enable-lifecycle）
promtool check config /etc/prometheus/prometheus.yml
promtool check rules /etc/prometheus/rules/*.yml
curl -X POST http://127.0.0.1:9090/-/reload

# 查 openstack-exporter 实时指标
curl -s http://127.0.0.1:9180/metrics | grep -E "^openstack_(nova|neutron|glance|identity|placement)_" | head -30

# 日志
journalctl -u openstack-exporter -f
journalctl -u prometheus -f
journalctl -u grafana-server -f

# 调整数据保留期（默认 15 天）：改 /etc/default/prometheus 里 --storage.tsdb.retention.time，然后
systemctl restart prometheus
```

**验证脚本**（主机上 `/root/verify_monitoring.py`、`/root/verify_grafana.py`）：

```bash
python3 /root/verify_monitoring.py    # 规则健康、关键指标值、告警、目标健康
python3 /root/verify_grafana.py       # 仪表盘加载、数据源代理查询、探测状态
```

## 九、一键部署脚本

交付目录的 `deploy-monitoring.sh`（主机上也在 `/root/deploy-monitoring.sh`，本次即由它部署并重复执行验证过幂等）：

```bash
scp ../scripts/deploy-monitoring.sh root@192.168.43.5:/root/
bash /root/deploy-monitoring.sh                    # 完整部署（可重复执行）
bash /root/deploy-monitoring.sh --skip-grafana     # 不装/不配 Grafana
bash /root/deploy-monitoring.sh --skip-probe       # 不配 blackbox 探测
MGMT_IP=192.168.43.5 OS_PASSWORD='Xiong123456' GRAFANA_ADMIN_PASS='Xiong123456' bash /root/deploy-monitoring.sh
```

脚本做的事（8 步，日志写到 `/var/log/deploy-monitoring-<时间戳>.log`）：

1. 检查环境、Keystone 可达性
2. `dnf install` prometheus2 / node_exporter / blackbox_exporter / alertmanager / grafana（已装则跳过）
3. 安装 openstack-exporter 1.7.0（GitHub 直连失败自动走 `ghproxy.net` / `gh-proxy.com` 镜像，SHA256 校验 `dfaa0d3d...`），写 `clouds.yaml`（640 root:prometheus）和 systemd 单元（`prometheus` 用户运行，禁用未部署服务与两个报错指标）
4. 写 `blackbox.yml`（http_2xx 接受 200/300/401，tcp_connect）
5. 写 `alertmanager.yml`
6. 写 `prometheus.yml`（3 个基础 job + 2 个探测 job）、10 条告警规则，`promtool` 校验后启动；`/etc/default/prometheus` 加 15 天保留与 lifecycle
7. Grafana：文件 provisioning 数据源 + 仪表盘目录，写入自建仪表盘 JSON，下载 Node Exporter Full（失败只告警不影响自建仪表盘），重置 admin 密码
8. 等待 90s 轮询 `/api/v1/targets` 检查健康，打印入口与服务状态

## 十、已知限制与注意事项

1. **无认证暴露**：Prometheus / Alertmanager / exporter 均为 HTTP 无鉴权，Grafana 仅默认 admin 密码。当前仅内网实验环境可接受；要暴露到不可信网络需加反向代理 + TLS / 认证，并修改 Grafana 默认密码。
2. **单节点监控**：Prometheus 与 OpenStack 同机，宿主机宕机时监控也一起不可用；未配置远程存储（VictoriaMetrics/Thanos 等）。
3. **告警通知未接外部渠道**：默认只在 Alertmanager UI 可见，需按第六节配置 receiver。
4. **未覆盖的服务**：Cinder/Swift/Octavia/Heat/Magnum/Designate/Ironic/Trove 未部署，exporter 对应采集已禁用；如后续装了 Cinder，去掉 `--disable-service.volume` 并重启 openstack-exporter 即可。
5. **两个 Nova 指标被禁用**：`nova-running_vms`（无 KVM 导致 cpu_info 为空）和 `nova-security_groups`（Nova API 404），原因见第五节；不是故障。
6. **探测状态码放宽**：`http_2xx` 模块实际接受 `200/300/401`，因为 Glance 根路径返回 300、未认证 API 返回 401；这只说明端口/进程存活，业务可用性由 openstack-exporter 的 `openstack_*_up` 与告警覆盖。
7. **Grafana 密码**：`grafana-cli admin reset-admin-password` 在脚本中每次执行都会重置为 `GRAFANA_ADMIN_PASS`（默认 `Xiong123456`）；改过密码后不要再跑脚本或改环境变量。
8. **重启自恢复**：6 个服务均已 `systemctl enable`，宿主机重启后自动拉起；Prometheus 数据在 `/var/lib/prometheus/data` 持久化。

## 十一、排障速查

| 现象 | 排查 |
|---|---|
| 某 target `DOWN` | `systemctl status <服务>`、`journalctl -u <服务> -n 50`、`curl -v <target>/metrics` |
| openstack-exporter 启动即退出 | `journalctl -u openstack-exporter -n 30`；检查 `/etc/openstack-exporter/clouds.yaml` 密码与 `OS_AUTH_URL`；手工试 `sudo -u prometheus /usr/local/bin/openstack-exporter --os-client-config=/etc/openstack-exporter/clouds.yaml openstack` |
| 指标 `openstack_*_up` 为 0 | 对应 OpenStack API 挂了：`openstack token issue`、`systemctl status openstack-nova-api` 等 |
| Grafana 仪表盘无数据 | Grafana → Configuration → Data sources 测 Prometheus；确认时间范围与右上角时区；`journalctl -u grafana-server -n 50 | grep -i provision` |
| 告警 pending 不消失 | `for` 未到（2~10 分钟）或旧时间序列未过期（停止抓取后约 5 分钟才标记 stale）；`curl :9090/api/v1/alerts` 看状态 |
| 告警不发送 | 当前 `default` receiver 仅 UI 展示，需在 alertmanager.yml 配通知渠道 |
| Grafana 无法登录 | 重新执行 `grafana-cli --homepath /usr/share/grafana admin reset-admin-password 'Xiong123456'` 后 `systemctl restart grafana-server` |
| 磁盘增长快 | `du -sh /var/lib/prometheus/data`，调整 `/etc/default/prometheus` 的保留天数；`openstack-exporter` 抓取间隔可从 60s 调到 120s |
