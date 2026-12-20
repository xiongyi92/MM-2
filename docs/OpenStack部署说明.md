# openEuler 24.03 单机版 OpenStack 部署说明

> 📁 **文件位置**：本文档位于 `docs/`，对应的一键部署脚本在 `../scripts/deploy-openstack-aio.sh`。
> 部署时间：2026-12-13
> 主机：192.168.43.5（VMware 虚拟机，openEuler 24.03 LTS-SP2，内核 6.6）

---

## 一、部署结果概览

| 项目 | 内容 |
|---|---|
| OpenStack 版本 | **Antelope（2023.1）** |
| 部署方式 | openEuler 官方 EPOL 仓库 RPM 原生安装（非容器） |
| 控制台地址 | **http://192.168.43.5/dashboard** |
| 登录账号 | `admin` / `Xiong123456`（域 Default） |
| 组件版本 | keystone 23.0.1 · nova 27.3.0 · neutron 22.1.0 · glance 26.0.0 · placement 9.0.0 · horizon 23.1.0 |
| 已装组件 | Keystone、Glance、Placement、Nova、Neutron（ML2+OVS）、Horizon |

所有服务均已设置开机自启，重启后自动恢复。

---

## 二、地址与端口

| 服务 | 地址 |
|---|---|
| Horizon 控制台 | http://192.168.43.5/dashboard |
| Keystone（认证） | http://192.168.43.5:5000/v3 |
| Glance（镜像） | http://192.168.43.5:9292 |
| Placement | http://192.168.43.5:8778 |
| Nova API | http://192.168.43.5:8774/v2.1 |
| Neutron API | http://192.168.43.5:9696 |
| VNC 控制台 | http://192.168.43.5:6080 |
| MariaDB / RabbitMQ / Memcached | 3306 / 5672（管理台 15672）/ 11211 |

### MariaDB 远程访问

- MariaDB 通过 `/etc/my.cnf.d/openstack.cnf` 中 `bind-address = 192.168.43.5` 监听管理网地址，192.168.43.0/24 网段可直接连接 `192.168.43.5:3306`。
- `deploy-openstack-aio.sh` 与 `02-infra.sh` 在初始化数据库时创建 `root@'192.168.43.%'`（口令同 `ADMIN_PASS`，默认 `Xiong123456`，授予 `ALL PRIVILEGES ... WITH GRANT OPTION`）；`root@localhost` 仍为仅本机 socket 登录。
- `keystone`、`glance`、`placement`、`nova`、`neutron`、`cloudops` 账号已授权 `@'%'`，供 OpenStack 服务与 K8s 内的 CloudOps 访问。

```bash
# 从 192.168.43.0/24 网段的任意主机测试（如 Windows 管理机）
mysql -h 192.168.43.5 -P 3306 -u root -p -e "select current_user(), version();"
```

> 生产环境应改用强口令，并在防火墙只放行 192.168.43.0/24 及受信 K8s 节点到 3306 的访问。

---

## 三、命令行使用

```bash
# 加载管理员环境变量
source /root/admin-openrc

openstack service list          # 服务清单
openstack compute service list  # 计算节点
openstack network agent list    # 网络 agent
openstack hypervisor list       # 虚拟化平台
openstack server list           # 实例列表
openstack image list            # 镜像列表
```

---

## 四、网络设计（单网卡方案）

物理机只有一块网卡 `ens33`（192.168.43.5），为了不动管理网络，采用 veth + OVS 的方式构建外部网络：

```
ens33 192.168.43.5 ──(NAT)── veth-host 192.168.100.1 ── veth-ex ── br-ex(OVS)
                                                                      │
                                                             provider 网络 192.168.100.0/24
                                                                      │
                                                                    router
                                                                      │
                                                        selfservice 网络 10.0.0.0/24 (VXLAN)
```

| 网络 | 类型 | 网段 | 说明 |
|---|---|---|---|
| provider | flat（外部） | 192.168.100.0/24，网关 .1，浮动 IP 池 .100–.200 | 虚机出网 / 浮动 IP |
| selfservice | vxlan（租户） | 10.0.0.0/24 | 实例固定 IP |

- `br-ex` 与 veth 由 `ovs-provider.service` 负责创建，开机自动执行。
- 192.168.100.0/24 通过 MASQUERADE 借用 ens33 出网，虚机可访问外网。
- 浮动 IP 默认只能在 OpenStack 主机上访问；从局域网访问需做端口映射（见下）。

### 从局域网访问虚机

```bash
# 用法：fip-nat.sh <浮动IP> <主机端口> [虚机端口]
/usr/local/sbin/fip-nat.sh 192.168.100.150 2222 22

# 然后即可从 Windows/其他机器：
ssh -p 2222 cirros@192.168.43.5
```

> 当前 `192.168.100.150` 已映射到 `192.168.43.5:2222`。
> 注意：iptables 规则重启后会丢失，需要重新执行。

---

## 五、当前测试环境

| 项目 | 值 |
|---|---|
| 实例 | `test-vm`（ACTIVE） |
| 镜像 | cirros 0.6.2 |
| 规格 | m1.tiny（1 vCPU / 512MB / 1GB） |
| 固定 IP | 10.0.0.89 |
| 浮动 IP | 192.168.100.150 |
| 密钥对 | mykey（私钥 `/root/.ssh/id_rsa`） |
| 登录 | `ssh -i /root/.ssh/id_rsa cirros@192.168.100.150` 或 `ssh -p 2222 cirros@192.168.43.5` |

---

## 六、已知限制（重要）

1. **无硬件虚拟化加速**
   VMware 虚拟机未开启"虚拟化 Intel VT-x/EPT"，`/dev/kvm` 不存在。
   Nova 已配置 `virt_type=qemu`（纯软件模拟），实例能正常启动，但性能较低。
   如需加速：在 VMware 中关闭该虚拟机 → 编辑设置 → CPU → 勾选"虚拟化 Intel VT-x/EPT" → 开机后把
   `/etc/nova/nova.conf` 的 `virt_type` 改为 `kvm` 并重启 `openstack-nova-compute`。

2. **安全组未实际生效**
   为避免 OVS 防火墙驱动在无加速环境下产生兼容问题，配置为 `firewall_driver = NoopFirewallDriver`，
   即所有实例端口默认全通。安全组规则可正常创建（Horizon 里能加），但不做流量过滤。
   如需启用：把 `/etc/neutron/plugins/ml2/openvswitch_agent.ini` 与 `ml2_conf.ini` 中
   `firewall_driver` 改为 `openvswitch`，重启 neutron-openvswitch-agent。

3. **SELinux 已调为 permissive**
   `/etc/selinux/config` 中 `SELINUX=permissive`（OpenStack 在 Enforcing 下大量路径权限受限）。

4. **firewalld 已关闭**
   实验环境直接停用，未逐条放行端口。若要恢复，需放行上表中的所有端口。

5. **未部署 Cinder（块存储）**
   主机磁盘未预留独立分区/LVM 卷组。需要云硬盘时再补：创建 LVM VG 后安装
   `openstack-cinder-api/scheduler/volume` 并配置 `lvm` 后端。

---

## 七、常用排障

```bash
# 服务状态总览
systemctl status neutron-server openstack-nova-api openstack-glance-api httpd

# 日志
tail -f /var/log/neutron/server.log
tail -f /var/log/nova/nova-compute.log
tail -f /var/log/keystone/keystone.log
tail -f /var/log/glance/api.log
tail -f /var/log/httpd/openstack-dashboard-error_log

# 网络
ovs-vsctl show
ip netns list
openstack network agent list

# 实例起不来时
openstack server show <name>
virsh list --all
```

---

## 八、关键配置文件

| 文件 | 作用 |
|---|---|
| `/etc/keystone/keystone.conf` | 认证服务 |
| `/etc/glance/glance-api.conf` | 镜像服务 |
| `/etc/placement/placement.conf` | 资源调度 |
| `/etc/nova/nova.conf` | 计算服务（含 virt_type=qemu） |
| `/etc/neutron/neutron.conf` | 网络核心 |
| `/etc/neutron/plugins/ml2/ml2_conf.ini` | ML2 插件 |
| `/etc/neutron/plugins/ml2/openvswitch_agent.ini` | OVS agent |
| `/etc/openstack-dashboard/local_settings` | 控制台 |
| `/root/admin-openrc` | CLI 环境变量 |
| `/usr/local/sbin/ovs-provider-up.sh` | provider 网络自动配置 |
| `/usr/local/sbin/fip-nat.sh` | 浮动 IP 端口映射工具 |

---

## 九、部署过程中处理的问题（备查）

1. **仓库版本错配**：系统是 SP2，但默认仓库指向 base LTS，导致 `libvirt-daemon-driver-qemu` 依赖
   `systemd-container` 时与已装 `systemd-255-43.oe2403sp2` 冲突。已把所有仓库切换到
   `openEuler-24.03-LTS-SP2`。
2. **Horizon 静态资源编译失败**：openEuler 自带 `XStatic-Font-Awesome 6.2.1`（FA6 结构，无
   `font-awesome.scss`），而 Horizon 23.1 需要 FA4 的 scss。已把 xstatic 的 `scss` 目录指向
   `font-awesome-web` 提供的 FA4 scss，重新 `collectstatic` + `compress` 后恢复。
3. **控制台图标空白**：接上一条，编译出的 CSS 引用的是 FA4 字体
   `fonts/fontawesome-webfont.{woff2,woff,ttf,eot}`，但该目录为空，字体全部 404，导致图标显示为空白。
   已从 `fontawesome-fonts-4.7.0` 包（`/usr/share/fonts/fontawesome/`）把 4 个 webfont 文件 +
   `FontAwesome.otf` 拷入 `xstatic/pkg/font_awesome/data/fonts/`，重新编译后恢复正常。
   > 若浏览器仍显示旧样式，强制刷新一次（Ctrl+F5 / Ctrl+Shift+R），清掉缓存的 404 字体响应。
3. **Horizon 登录报 "Invalid region None"**：缺少 `AVAILABLE_REGIONS` 配置，已补充。
4. **cirros 镜像源**：`download.cirros-cloud.net` 不稳定，改用 GitHub release 下载。
