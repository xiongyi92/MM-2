# 基础设施层：OpenStack

## 1. 部署形态

OpenStack Antelope（2023.1）以 **All-in-One 单机**方式部署在 `192.168.43.5`（openEuler 24.03 LTS-SP2），由 `scripts/deploy-openstack-aio.sh` 完成 9 步自动部署。

| 组件 | 作用 | 默认端口 |
|---|---|---|
| Keystone | 认证与项目/用户管理（v3） | 5000 |
| Nova | 虚拟机生命周期与调度 | 8774 |
| Neutron | 网络、子网、路由、浮动 IP | 9696 |
| Glance | 镜像仓库 | 9292 |
| Placement | 资源供给与配额跟踪 | 8778 |
| Horizon | Web 控制台 | 80（`/dashboard`） |
| MariaDB / RabbitMQ / Memcached | 数据、消息、缓存 | 3306 / 5672 / 11211 |
| Open vSwitch | br-int / br-ex / VXLAN 隧道 | OVSDB 6640 |

**MariaDB 远程访问**：MariaDB 监听管理网地址 `192.168.43.5:3306`（`openstack.cnf` 中 `bind-address` 设为管理网 IP），部署脚本已创建 `root@'192.168.43.%'` 远程账号（口令同 `ADMIN_PASS`，默认 `Xiong123456`，带 `GRANT OPTION`），192.168.43.0/24 网段可直接连接；`root@localhost` 仍仅限本机 socket 登录。

```bash
mysql -h 192.168.43.5 -P 3306 -u root -p -e "select current_user(), version();"
```

## 2. 虚拟化与主机资源

- 物理主机：4 vCPU / 15 GB 内存 / 30 GB 根分区（实验环境无 `/dev/kvm`，libvirt 使用 `virt_type=qemu` 纯软件模拟，性能有限）。
- 主机增加了 4 GB `/swapfile`，与原有 swap 合计约 6 GB。
- `/var/lib/nova/instances`、`/var/lib/glance/images` 通过 bind mount 指向 `/data`，避免根分区占满。
- 实验环境关闭 firewalld，SELinux 为 permissive。

## 3. 网络设计

```text
外部管理机/局域网
   │  192.168.43.5（fip-nat.sh 端口映射）
   ├─ 2222 → test-vm:22
   ├─ 2223/2224/2225 → k8s-master/worker1/worker2:22
   ├─ 16443 → k8s-master:6443
   ├─ 30080 → k8s-master:30080
   ├─ 30443 → k8s-master:30443
   └─ 30888 → k8s-master:30888（CloudOps）
```

| 网络 | 类型 | 网段 | 用途 |
|---|---|---|---|
| provider | flat（br-ex） | 192.168.100.0/24 | K8s 三节点直连，宿主机端口映射 |
| selfservice | VXLAN | 10.0.0.0/24 | 租户网络（挂 router/DHCP），test-vm 使用 |
| Pod CIDR | Flannel | 10.244.0.0/16 | K8s 容器 |
| Service CIDR | kube-proxy | 10.96.0.0/12 | ClusterIP |

主机端口映射规则写入 `/etc/openstack-fip-nat.rules`，由 `ovs-provider.service` 开机自动重放。

## 4. 虚拟机与项目

| 主机名 | 项目 | 角色 | 固定 IP | 规格 | 用途 |
|---|---|---|---|---|---|
| k8s-master | mm-2 | control-plane | 192.168.100.101 | 2C/2G/20G | K8s 控制面、CloudOps Pod |
| k8s-worker1 | mm-2 | worker | 192.168.100.102 | 2C/2G/20G | 工作节点 |
| k8s-worker2 | mm-2 | worker | 192.168.100.103 | 2C/2G/20G | 工作节点 |
| test-vm | admin | 测试实例 | 10.0.0.89（FIP 192.168.100.150） | 1C/512M/1G | Cirros 连通性验证 |

## 5. CloudOps 对 I 层的管理

| 页面 | 路由 | 能力 |
|---|---|---|
| 虚拟机 | `/iaas/servers` | 跨项目实例列表、创建、启动/停止/重启/删除、VNC 控制台 |
| 网络与镜像 | `/iaas/resources` | 镜像、网络/子网、浮动 IP、路由、配额 |
| 物理主机 | `/iaas/hosts` | 多物理主机纳管、Agent 配置、批量导入、实时监控 |
| 网络拓扑 | `/iaas/topology` | 自动发现 Neutron 端口/网络/实例拓扑与 OVS 流表实时流量 |

对应后端 API 主要位于 `/api/iaas/*`、`/api/hosts/*`，由 `server.py`、`os_client.py`、`hosts.py`、`network_topology.py` 实现。

## 6. 常用命令

```bash
# 加载 OpenStack 管理环境
source /root/admin-openrc
openstack service list
openstack server list --all-projects
openstack network list
openstack router list

# 主机端口映射
/usr/local/sbin/fip-nat.sh <浮动IP> <主机端口> [虚机端口]

# 状态与服务
systemctl status httpd mariadb rabbitmq-server memcached openvswitch
```

## 7. 排障要点

- **Horizon 上传镜像 413**：httpd 已设置 `LimitRequestBody 0`，若复现检查 httpd 配置是否生效。
- **实例无法启动**：检查 `/var/log/libvirt/qemu/<instance>.log`、`openstack server show`、Neutron 端口绑定。
- **磁盘不足**：确认 `/var/lib/nova/instances` 与 `/var/lib/glance/images` 的 bind mount 与 `/data` 空间。
- **端口映射失效**：确认 `fip-nat.sh` 规则存在、`ovs-provider.service` 已重放并检查 iptables/nftables 规则。
- **认证失败**：核对 `OS_AUTH_URL`、域名 `Default`、项目名与 `admin-openrc`。
