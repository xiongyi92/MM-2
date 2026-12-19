# OpenStack Antelope 单节点架构与组件通讯说明

> 📁 **文件位置**：本文档位于 `docs/`，架构图见同目录 `OpenStack-K8s部署架构.png`，部署脚本在 `../scripts/`。
> 环境：openEuler 24.03 LTS-SP2 / 192.168.43.5 / 单机 All-in-One
> 版本：OpenStack Antelope (2023.1)，RPM 原生安装（非容器）

---

## 一、分层架构

```
┌──────────────────────────────────────────────────────────────────────────┐
│ 接入层                                                                    │
│   Horizon 控制台 (httpd:80 /dashboard)        openstack CLI / REST 客户端   │
└───────────────────────────────┬──────────────────────────────────────────┘
                                │ HTTP :5000  /v3/auth/tokens
┌───────────────────────────────▼──────────────────────────────────────────┐
│ 认证层  Keystone :5000  (Fernet token · Apache + mod_wsgi)                │
└───────────────────────────────┬──────────────────────────────────────────┘
        ▲ token 校验（所有 API 都回调 Keystone）
┌───────┴──────────────────────────────────────────────────────────────────┐
│ API 服务层                                                                │
│   Nova API :8774/v2.1   Neutron :9696   Glance :9292   Placement :8778    │
│   Nova Metadata :8775   noVNC 代理 :6080                                  │
└───────┬──────────────────────────────────────────────────────────────────┘
        │ AMQP 5672 / SQL 3306 / memcache 11211
┌───────▼──────────────────────────────────────────────────────────────────┐
│ 共享基础服务   RabbitMQ :5672    Memcached :11211    MariaDB :3306         │
└───────┬──────────────────────────────────────────────────────────────────┘
        │ RPC 消费 / 状态上报
┌───────▼──────────────────────────────────────────────────────────────────┐
│ 计算与网络代理                                                            │
│   nova-compute (libvirt+QEMU)   OVS agent   DHCP/L3/Metadata agent        │
└───────┬──────────────────────────────────────────────────────────────────┘
┌───────▼──────────────────────────────────────────────────────────────────┐
│ 数据面   实例 (tap) → br-int → router (qg/qr) → br-ex → veth → ens33      │
└──────────────────────────────────────────────────────────────────────────┘
```

**为什么是 RPM 而不是 Kolla 容器**：openEuler 24.03 默认源里没有 OpenStack 包，
组件在 `EPOL/multi_version/OpenStack/Antelope`。RPM 方案常驻内存约 7G，
容器方案需 10G+，这台 16G 的机器上 RPM 更宽裕。

---

## 二、组件通讯矩阵

### 2.1 认证与 API 调用

| 源 | 目的 | 协议 / 端口 | 用途 | 相关配置项 |
|---|---|---|---|---|
| Horizon | Keystone | HTTP 5000 | 登录换 token、拉服务目录 | `OPENSTACK_KEYSTONE_URL` |
| Horizon | Nova / Neutron / Glance / Placement | HTTP 8774 / 9696 / 9292 / 8778 | 页面操作，走 endpoint catalog | `OPENSTACK_API_VERSIONS` |
| Horizon | Memcached | TCP 11211 | Django session 存储 | `CACHES.LOCATION` |
| Horizon | noVNC 代理 | HTTP 6080 | 内嵌 iframe 打开控制台 | `novncproxy_base_url` |
| CLI / SDK | Keystone | HTTP 5000 | 取 token | `OS_AUTH_URL` |
| **所有 API 服务** | **Keystone** | **HTTP 5000** | **校验 X-Auth-Token，返回 token 元数据** | `[keystone_authtoken] www_authenticate_uri` |
| 所有 API 服务 | Memcached | TCP 11211 | token 缓存（减少 Keystone 压力） | `memcached_servers` |

> 关键点：**没有哪个服务"信任"客户端**。每个 API 收到请求后都带 `X-Auth-Token`
> 回调 Keystone 校验，校验结果缓存在 Memcached 里。Keystone 本身不存会话，
> 只验签 Fernet token（本地密钥，无需查库）。

### 2.2 数据库与消息队列

| 源 | 目的 | 协议 / 端口 | 库 / 队列 | 说明 |
|---|---|---|---|---|
| Keystone | MariaDB | MySQL 3306 | `keystone` | 用户/项目/角色/服务目录 |
| Glance | MariaDB | MySQL 3306 | `glance` | 镜像元数据（镜像本体在文件系统） |
| Placement | MariaDB | MySQL 3306 | `placement` | 资源提供者、库存、分配 |
| Nova API | MariaDB | MySQL 3306 | `nova_api` | API 层数据、instance mappings |
| Nova（全组件） | MariaDB | MySQL 3306 | `nova` / `nova_cell0` | 实例、配额、cell 映射 |
| Neutron | MariaDB | MySQL 3306 | `neutron` | 网络/子网/端口/路由 |
| 所有服务 | RabbitMQ | AMQP 5672 | vhost `/`，user `openstack` | RPC 调用与事件通知 |

**RabbitMQ 上的主要队列**：

| 队列 | 生产者 | 消费者 | 作用 |
|---|---|---|---|
| `compute` | nova-api / nova-conductor | nova-compute | 创建/删除/迁移实例 |
| `conductor` | nova-api / nova-compute | nova-conductor | 代 compute 访问 DB、跨 cell 操作 |
| `scheduler` | nova-api | nova-scheduler | 选主机 |
| `neutron` | neutron-server | 各 neutron agent | 下发网络/端口/路由配置 |
| `nova` (exchange) | neutron-server | nova-api | 端口状态变更通知（`notify_nova_on_port_status_changes`） |
| `glance` | glance-api | — | 镜像事件通知 |

### 2.3 服务间直接调用

| 源 | 目的 | 协议 / 端口 | 接口 | 用途 |
|---|---|---|---|---|
| Nova API | Placement | HTTP 8778 | `GET /resource_providers` | 配额/容量查询 |
| Nova scheduler | Placement | HTTP 8778 | `GET /allocation_candidates` | 选主机时找可用资源 |
| Nova compute | Placement | HTTP 8778 | `PUT /allocations` | 绑定实例到资源提供者 |
| Nova compute | Glance | HTTP 9292 | `GET /v2/images/{id}/file` | 下载镜像到本地 |
| Nova compute | Neutron | HTTP 9696 | `GET /v2.0/ports`、`PUT /binding` | 拿端口信息、回写 VIF 绑定 |
| Neutron server | Nova API | HTTP 8774 | `POST /os-server-external-events` | 端口 up/down 通知 Nova |
| noVNC 代理 | libvirt | TCP 5900+ | VNC 协议（仅本机） | 取虚机画面 |
| Nova compute | libvirt | Unix socket `/var/run/libvirt/libvirt-sock` | libvirt API | 起停虚机、挂盘、注入配置 |
| OVS agent | OVSDB | TCP 6640（127.0.0.1） | OVSDB 协议 | 写流表、建端口 |
| OVS agent | neutron-server | AMQP 5672 | RPC | 上报端口状态、接收配置 |
| DHCP agent | dnsmasq | 本地进程 + 网络命名空间 | — | 分配 IP、下发 metadata 路由 |
| Metadata agent | Nova API | HTTP 8775 | `/openstack/latest/meta_data.json` | 代理虚机 metadata 请求 |

### 2.4 虚机 metadata 链路（容易被忽略的一环）

```
虚机 → 169.254.169.254:80
     → DHCP 命名空间里的 iptables 重定向
     → Unix socket /var/lib/neutron/metadata_proxy
     → neutron-metadata-agent
     → HTTP 192.168.43.5:8775  (nova-api metadata)
     → 校验 X-Metadata-Proxy-Shared-Secret
```

`nova.conf` 的 `metadata_proxy_shared_secret` 与 `metadata_agent.ini` 必须一致，
否则虚机拿不到 SSH 公钥（表现为"密钥注入了但登不上"）。

---

## 三、网络数据面路径

### 3.1 南北向（外部访问虚机）

```
外部主机 192.168.43.x
   │
   ▼
ens33  192.168.43.5            ← 物理网卡，未做任何改动
   │  iptables -t nat POSTROUTING MASQUERADE (源 192.168.100.0/24)
   ▼
veth-host 192.168.100.1  ⇄  veth-ex        ← 一对 veth，内核侧持有网关 IP
   │
   ▼
br-ex (OVS)                    ← provider 桥，bridge_mappings = provider:br-ex
   │
   ▼
qg-xxxx  (router 外部网关口, 浮动 IP 192.168.100.150)
   │  neutron-l3-agent：iptables DNAT/SNAT + 独立命名空间
   ▼
qr-xxxx  (router 内部口, 10.0.0.1)
   │
   ▼
br-int (OVS)                   ← 集成桥，VXLAN 隧道端点 local_ip=192.168.43.5
   │
   ▼
tapxxxxx  →  实例 eth0 10.0.0.89
```

**为什么不用桥接物理网卡**：这台机器只有一块 ens33 且是 VMware NAT 网卡，
改成 OVS 桥接会丢管理连接。所以用 `veth ↔ br-ex` 造了个独立的 provider 网络
（192.168.100.0/24），出口借 ens33 做 NAT。代价是浮动 IP 段与物理网段不同，
好处是改坏了也不影响 SSH 登录。

### 3.2 东西向（实例互访）

同网段（同为 10.0.0.0/24）的实例都挂在同一个 br-int 上，
OVS 流表直接二层转发，**不经过 router，也不产生 VXLAN 封装**。
只有跨主机才走 VXLAN（VNI 1:1000），单机环境下隧道口存在但不承载流量。

### 3.3 端口映射（局域网直连虚机）

浮动 IP 在 192.168.100.0/24，你的 Windows 在 192.168.43.0/24，
跨网段访问需要主机做一次 DNAT：

```bash
/usr/local/sbin/fip-nat.sh 192.168.100.150 2222 22
# 之后：ssh -p 2222 cirros@192.168.43.5
```

脚本同时写 `PREROUTING` 和 `OUTPUT` 两条链——从主机自己访问时走的是 OUTPUT，
只加 PREROUTING 会出现"别人能连、本机连不上"的怪现象。

---

## 四、进程与 systemd 单元

| 单元 | 端口 | 角色 |
|---|---|---|
| `httpd` | 80 / 5000 / 8778 | Horizon + Keystone WSGI + Placement WSGI（一个 httpd 扛三个） |
| `mariadb` | 3306 | 7 个库 |
| `rabbitmq-server` | 5672 / 15672 | RPC 总线（15672 是管理页面） |
| `memcached` | 11211 | token 与 session 缓存 |
| `openstack-glance-api` | 9292 | 镜像服务 |
| `openstack-nova-api` | 8774 / 8775 | 计算 API + metadata |
| `openstack-nova-scheduler` | — | 选主机 |
| `openstack-nova-conductor` | — | 数据库代理、跨 cell |
| `openstack-nova-compute` | — | 调 libvirt 起虚机 |
| `openstack-nova-novncproxy` | 6080 | VNC → WebSocket |
| `libvirtd` | — | 虚拟化层 |
| `neutron-server` | 9696 | 网络 API |
| `neutron-openvswitch-agent` | — | 流表下发 |
| `neutron-dhcp-agent` | — | dnsmasq 命名空间 |
| `neutron-l3-agent` | — | 路由/NAT 命名空间 |
| `neutron-metadata-agent` | — | metadata 代理 |
| `openvswitch` | 6640 | OVSDB |
| `ovs-provider` | — | 自建：br-ex + veth + NAT（oneshot） |

---

## 五、开机行为：环境变量与实例自恢复

### 5.1 环境变量自动加载（三层覆盖）

`/root/admin-openrc` 权限是 600，里面是 admin 凭据。为了不用每次手工 `source`，
装了三个入口，覆盖不同场景：

| 场景 | 触发文件 | 说明 |
|---|---|---|
| 登录 shell（`ssh root@host`、`su -`、控制台登录） | `/etc/profile.d/openstack-admin.sh` | 由 `/etc/profile` 加载 |
| 交互式 shell（`bash`、tmux 新窗口） | `/root/.bashrc` 末尾追加 | `.bash_profile` 也会加载它 |
| **非交互式 ssh（`ssh root@host "openstack ..."`）** | `/etc/environment` 里的 `BASH_ENV` | 这类 shell **不读** `.bashrc`，只能靠 `BASH_ENV` |

`/etc/profile.d/openstack-admin.sh` 内容：

```sh
if [ "$(id -u)" = "0" ] && [ -r /root/admin-openrc ] && [ -z "${OS_AUTH_URL:-}" ]; then
    . /root/admin-openrc
fi
```

三个条件缺一不可：只对 root 生效（普通用户即使被 `su` 继承环境也读不到 600 文件）、
文件存在才加载、已经设置过就不重复覆盖（避免子 shell 层层重载）。

验证方法：

```bash
ssh root@192.168.43.5 'openstack server list'        # 非交互式，应直接有输出
ssh root@192.168.43.5 'bash -lc "openstack token issue"'
```

### 5.2 重启后什么会自动恢复

| 项目 | 是否自动恢复 | 依赖 |
|---|---|---|
| 全部 systemd 服务（DB/MQ/API/agent） | 是 | `systemctl enable` |
| br-ex + veth + provider NAT | 是 | `ovs-provider.service`（oneshot） |
| 端口映射（fip-nat） | 是 | `/etc/openstack-fip-nat.rules` + `ovs-provider.service` 重放 |
| **之前运行的实例** | **是**（需配置） | `nova.conf` 里 `resume_guests_state_on_host_boot = True` |
| 控制台密码、浮动 IP 绑定关系 | 是 | 存在 MariaDB 里 |

关于实例恢复这条：Nova 的 `resume_guests_state_on_host_boot` **默认是 False**，
意思是"宿主机重启后不自动拉起之前的实例"。表现出来就是机器重启后
`openstack server list` 全是 `SHUTOFF`，得手工 `openstack server start`。
已在本环境改为 `True`，改完需 `systemctl restart openstack-nova-compute`。

注意：`True` 只对"重启前处于 RUNNING 状态"的实例生效，本来就是关机状态的不受影响。

---

## 六、本环境的三个已知限制

1. **无硬件虚拟化**：VMware 未勾选"虚拟化 Intel VT-x/EPT"，`/dev/kvm` 不存在，
   Nova 用 `virt_type=qemu`（纯软件模拟）。实例能跑但慢。
   开启方式：VMware 关机 → 设置 → CPU → 勾选该项 → 开机后把
   `/etc/nova/nova.conf` 的 `virt_type` 改为 `kvm`、`cpu_mode` 改为 `host-passthrough`，
   再 `systemctl restart openstack-nova-compute`。

2. **安全组不生效**：`firewall_driver = NoopFirewallDriver`（Neutron 与 Nova 两侧都是）。
   规则在 API 层能建、能查，但不做实际过滤，实例端口默认全通。
   原因是在无 KVM 的 OVS 环境里，`openvswitch` 防火墙驱动与 `hybrid` 驱动
   容易和 conntrack 打架，先用 noop 保证链路通。需要真过滤时改成
   `openvswitch` 并重启 agent。

3. **SELinux permissive + firewalld 关闭**：这是 OpenStack 在 openEuler 上跑通的前提。
   生产环境应改为 targeted 策略 + 显式放行端口。

---

## 七、一键部署脚本

`deploy-openstack-aio.sh` 把上述所有步骤串成一个可重复执行的脚本。

```bash
# 拷到目标机
scp deploy-openstack-aio.sh root@192.168.43.5:/root/

# 完整部署（约 20~40 分钟，取决于网速）
bash /root/deploy-openstack-aio.sh

# 只装云，不起测试虚机
bash /root/deploy-openstack-aio.sh --skip-vm

# 低内存机器，不装控制台
bash /root/deploy-openstack-aio.sh --skip-horizon

# 自定义参数
MGMT_IP=192.168.1.10 ADMIN_PASS='MyPass#2026' bash /root/deploy-openstack-aio.sh
```

**脚本内部按 9 步执行**，每步失败即中止并打印日志路径：

| 步骤 | 内容 | 关键点 |
|---|---|---|
| 1/9 | 配置仓库 | 自动探测系统 SP 级别（SP1/SP2/SP3），选对应仓库根目录 |
| 2/9 | 系统环境 | 主机名、SELinux、firewalld、ip_forward、br_netfilter、依赖 |
| 3/9 | 基础服务 | MariaDB 建 7 库 7 账号、RabbitMQ 建用户、Memcached 监听 |
| 4/9 | Keystone | Fernet token、bootstrap、服务项目、4 个服务账号、5 个服务目录 |
| 5/9 | Glance | file 后端，`/var/lib/glance/images` |
| 6/9 | Placement + Nova | 自动判断 KVM/qemu、cell1 + cell0、discover_hosts |
| 7/9 | Neutron | ML2+OVS、br-ex + veth + NAT、4 个 agent |
| 8/9 | Horizon | 覆盖配置 + **FA4 scss/字体修正** + collectstatic + compress |
| 9/9 | 云资源 | provider/tenant 网络、路由、flavor、密钥对、cirros、测试虚机 |

### 脚本里踩过的坑都做了处理

| 坑 | 脚本里的做法 |
|---|---|
| 系统是 SP2 但仓库指向 base LTS，libvirt 依赖 systemd 版本冲突 | `detect_repo_base()` 读 systemd 版本号判断 SP 级别 |
| 源里没有 `crudini`，一装就整批事务失败 | 全程用 heredoc 直写配置，不依赖 crudini |
| Horizon 的 scss 要 FA4，系统装的是 FA6 | 把 xstatic 的 `scss` 目录软链到 `font-awesome-web/scss` |
| CSS 编译成功但图标是空白方块（字体没拷进去） | 从 `/usr/share/fonts/fontawesome/` 拷 5 个字体文件进 xstatic |
| 大镜像上传被 httpd 以 413 拒绝，前端误报 `reading 'data'` | 给 dashboard vhost 加 `LimitRequestBody 0` 与 `WSGIChunkedRequest On` |
| 登录报 `Invalid region None` | 显式写 `AVAILABLE_REGIONS` |
| `openstack resource provider list` 报 unknown command | 装 `python3-osc-placement` |
| cirros 官方源断连 / 华为镜像返回假 HTML | 三个源依次试，用文件大小 >5MB 校验 |
| 本机访问端口映射不生效 | `fip-nat.sh` 同时写 PREROUTING 与 OUTPUT |

---

## 八、排障速查

```bash
# 全链路状态
. /root/admin-openrc
openstack token issue                      # 认证
openstack compute service list             # Nova 三个服务是否 up
openstack network agent list               # 四个 agent 是否 alive
openstack hypervisor list                  # 计算节点是否 up
openstack server list                      # 实例

# 端口
ss -lntp | grep -E ':(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)'

# 日志位置
/var/log/keystone/keystone.log
/var/log/glance/api.log
/var/log/nova/nova-api.log         nova-scheduler.log   nova-conductor.log
/var/log/nova/nova-compute.log     ← 起虚机失败先看这个
/var/log/neutron/server.log        openvswitch-agent.log  l3-agent.log
/var/log/httpd/openstack-dashboard-error_log
/var/log/messages                  ← libvirt / OVS 底层报错

# 网络数据面
ovs-vsctl show                     # br-int / br-ex / 端口
ip netns                           # qdhcp-* / qrouter-* 命名空间
ip netns exec qrouter-xxx iptables -t nat -L -n    # 看 DNAT/SNAT
```

常见故障对应关系：

| 现象 | 先看 |
|---|---|
| 实例卡在 BUILD / ERROR | `/var/log/nova/nova-compute.log`，多为镜像下载或 libvirt 权限 |
| 实例 ACTIVE 但 ping 不通 | `ip netns exec qrouter-* iptables -t nat -L`，检查 DNAT 与 FORWARD |
| 浮动 IP 绑了但访问不了 | `ovs-vsctl show` 看 qg- 口是否在 br-ex 上 |
| 虚机拿不到 SSH 公钥 | metadata secret 不一致 / `force_metadata` 未开 |
| 控制台 502 | `systemctl status httpd`，多半是 compress 失败 |
| 图标空白 | FA4 字体未拷进 xstatic，`ls xstatic/pkg/font_awesome/data/fonts` |
| **创建镜像报 `TypeError: Cannot read properties of undefined (reading 'data')`** | **不是 JS bug，是上传被 httpd 以 413 拒了**。看 `openstack-dashboard-access_log` 里有没有 `413 "POST /dashboard/api/glance/images/`；修法是给 vhost 加 `LimitRequestBody 0` |
