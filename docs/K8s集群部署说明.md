# Kubernetes 集群部署说明（OpenStack 单机版 · mm-2 项目）

> 📁 **文件位置**：本文档位于 `docs/`。文中提到的部署脚本在 `../scripts/deploy-k8s-openstack.sh`，kubeconfig（`k8s-admin*.conf`）与 SSH 公钥在 `../config/`（本地 kubectl 命令请在该目录执行或写全路径）。
> 部署日期：2026-12-19
> 环境：openEuler 24.03 LTS SP2 单机 OpenStack Antelope（主机 192.168.43.5，4C / 15G 内存，无 KVM，QEMU TCG 模拟）
> 项目：`mm-2`（ID `b257e0a50ff9458e9f642afad2763a9a`）

---

## 一、集群概览

| 项目 | 值 |
|---|---|
| Kubernetes 版本 | v1.30.14（kubeadm / kubelet / kubectl） |
| 容器运行时 | containerd 2.2.1（systemd cgroup） |
| 网络插件 | Flannel v0.25.5（VXLAN，Pod CIDR `10.244.0.0/16`） |
| Service CIDR | `10.96.0.0/12` |
| 节点 OS | Ubuntu 24.04.5 LTS（glance 镜像 `ubuntu-24.04-cloud`） |
| 节点规格 | flavor `k8s.node`：2 vCPU / 2048 MB / 20 GB 磁盘 |

### 三台虚拟机（均属于 `mm-2` 项目）

| 主机名 | 角色 | 固定 IP | 浮动/映射访问 | 规格 | 状态 |
|---|---|---|---|---|---|
| k8s-master | control-plane | 192.168.100.101 | 192.168.43.5:2223 (SSH) | 2C/2G/20G | Ready |
| k8s-worker1 | worker | 192.168.100.102 | 192.168.43.5:2224 (SSH) | 2C/2G/20G | Ready |
| k8s-worker2 | worker | 192.168.100.103 | 192.168.43.5:2225 (SSH) | 2C/2G/20G | Ready |

- 网络：三台虚拟机直接接入 OpenStack 共享 provider 网络（`192.168.100.0/24`，flat，网关 `192.168.100.1` 即主机 `veth-host`），使用**固定 IP**（该子网 `enable_dhcp=False`）。
- cloud-init：通过 `--config-drive True` 注入 user-data（主机名、hosts、SSH 公钥、内核模块、sysctl、swap 关闭）。
- 镜像 ID：`a87d216b-f0ae-4b3d-9537-75b5b40bea3b`；flavor ID：`8793750c-fdf3-4c22-8c56-d1887fda4f3a`。

---

## 二、访问方式

### 1. SSH 登录虚拟机

**从本地 Windows（已放置私钥 `k8s_key`，与工作目录同目录）**：

```bash
ssh -i k8s_key -p 2223 root@192.168.43.5   # k8s-master  (192.168.100.101)
ssh -i k8s_key -p 2224 root@192.168.43.5   # k8s-worker1 (192.168.100.102)
ssh -i k8s_key -p 2225 root@192.168.43.5   # k8s-worker2 (192.168.100.103)
```

- 三台 VM 的 root 密码也已设置为 `Xiong#123456`（`PermitRootLogin yes`、`PasswordAuthentication yes`）。
- 也可以先登录主机 `192.168.43.5`（root / `Xiong#123456`），主机已信任三台 VM：`ssh root@192.168.100.101`。
- 端口映射由 `/usr/local/sbin/fip-nat.sh` 写入 `/etc/openstack-fip-nat.rules`，主机重启后由 `ovs-provider.service` 自动重放。

### 2. kubectl 访问集群

**在主机 192.168.43.5 上（推荐）**：

```bash
kubectl get nodes -o wide          # 已写入 /root/.bashrc 与 /etc/profile.d/k8s.sh（KUBECONFIG=/root/kubeconfig）
kubectl get pods -A -o wide
```

**在本地 Windows（kubectl 需自行安装）**：

工作目录中的 `k8s-admin-local.conf` 已把 server 改为 `https://192.168.43.5:16443` 并设置 `tls-server-name: 192.168.100.101`：

```bash
kubectl --kubeconfig ../config/k8s-admin-local.conf get nodes
```

- `192.168.43.5:16443` → `192.168.100.101:6443`（API Server 映射）。
- `k8s-admin.conf` 是原始 admin.conf（server 为 `https://192.168.100.101:6443`），供在主机或 VM 网段内使用。

### 3. 测试应用

已部署 `web`（nginx:alpine，2 副本，分别运行在 worker1 / worker2），NodePort `30080`：

```bash
curl http://192.168.43.5:30080/      # 本地或主机均可，返回 Welcome to nginx!
```

- NodePort 映射：`192.168.43.5:30080` → `192.168.100.101:30080`。

### 4. Kubernetes Dashboard（Web 控制台）

官方 **Kubernetes Dashboard v2.7.0** 部署在 `kubernetes-dashboard` 命名空间，Service 改为 NodePort `30443`，并映射到主机：

| 项目 | 值 |
|---|---|
| 访问地址 | https://192.168.43.5:30443/ （自签证书，浏览器首次提示不安全，选"继续访问"即可） |
| 登录方式 | **Token 登录**：粘贴 `k8s-dashboard-token.txt` 中的 JWT |
| 账号 | ServiceAccount `kubernetes-dashboard/admin-user`，绑定 `cluster-admin`，Token 有效期 1 年 |
| 端口映射 | `192.168.43.5:30443` → `192.168.100.101:30443`（`fip-nat.sh` 已记录，重启自动重放） |
| Pod | `kubernetes-dashboard`（1/1）、`dashboard-metrics-scraper`（1/1）；另有 `kube-system/metrics-server` v0.7.1（1/1） |

- **资源指标**：额外部署了 `metrics-server` v0.7.1（镜像 `registry.aliyuncs.com/google_containers/metrics-server:v0.7.1`，参数含 `--kubelet-insecure-tls`），Dashboard 里的 CPU/内存曲线以及 `kubectl top nodes|pods` 均来自它；API 注册对象 `v1beta1.metrics.k8s.io` 已 Available。
- **重新生成 Token**（主机上执行）：

  ```bash
  kubectl -n kubernetes-dashboard create token admin-user --duration=8760h
  ```

- **重新安装**（幂等，对应 `scripts/k8s/` 下同名脚本）：

  ```bash
  bash /root/k8s/install-dashboard.sh               # Dashboard 清单 + NodePort + admin-user + Token + 端口映射
  kubectl apply -f /root/k8s/metrics-server.yaml    # metrics-server
  ```

- **常用检查**：

  ```bash
  kubectl -n kubernetes-dashboard get pods,svc -o wide
  kubectl -n kubernetes-dashboard logs deploy/kubernetes-dashboard --tail=20
  kubectl top nodes
  ```

- 说明：Dashboard 清单 `recommended.yaml` 经 `gh-proxy.com` 从 GitHub 下载；镜像 `kubernetesui/dashboard:v2.7.0`、`kubernetesui/metrics-scraper:v1.0.8` 经 containerd 的 `docker.m.daocloud.io` 加速拉取。Token 文件不入公开仓库（`.gitignore` 已忽略 `k8s-dashboard-token.txt`）。

---

## 三、部署架构与流程

```
本地 Windows ──(2223/2224/2225 SSH, 16443 API, 30080 NodePort)──> 主机 192.168.43.5
                                                                     │
                         ┌───────────────────────────────────────────┴───────────────────────────┐
                         │ OpenStack (Antelope) · 项目 mm-2                                     │
                         │  provider 网络 192.168.100.0/24 (flat, 网关 192.168.100.1=veth-host)   │
                         │   ├─ k8s-master  192.168.100.101  (control-plane, API 6443)           │
                         │   ├─ k8s-worker1 192.168.100.102                                      │
                         │   └─ k8s-worker2 192.168.100.103                                      │
                         └───────────────────────────────────────────────────────────────────────┘
```

### 部署步骤（与 `deploy-k8s-openstack.sh` 对应）

1. **存储迁移**：主机 `/var` 分区仅 9.8G（nova 实例 + glance 镜像都在 `/var`），把 `/var/lib/nova/instances`、`/var/lib/glance/images` 迁到 `/` 分区的 `/data/` 下，原路径用 **bind mount** 保留（写入 `/etc/fstab`，重启自动挂载），对 Nova/libvirt/Glance 完全透明。
2. **镜像**：从华为云镜像站下载 Ubuntu 24.04 cloud image（`noble-server-cloudimg-amd64.img`，580 MB），创建 public glance 镜像 `ubuntu-24.04-cloud`（qcow2）。
3. **flavor**：新建 public flavor `k8s.node`（2 vCPU / 2048 MB / 20 GB）。
4. **Nova 资源比例**：主机 4 核 / `local_gb=29`，3 台 2C/20G 实例超出默认记账容量 → 在 `/etc/nova/nova.conf` `[DEFAULT]` 增加 `cpu_allocation_ratio = 4.0`、`disk_allocation_ratio = 3.0`，重启 nova-compute / nova-scheduler。
5. **创建虚拟机**：`OS_PROJECT_NAME=mm-2` 上下文创建三台 VM，`--nic net-id=<provider>,v4-fixed-ip=...`、`--config-drive True`、`--user-data userdata-*.yaml`。
6. **节点初始化（三台并行）**：
   - DNS 指向 `223.5.5.5 / 8.8.8.8 / 114.114.114.114`（cloud-init 未下发 DNS）
   - `/etc/hosts` 三节点互解析；关闭 swap；加载 `overlay`、`br_netfilter`；sysctl 开启 `ip_forward` 与 bridge-nf-call
   - apt 源切换阿里云（`mirrors.aliyun.com/ubuntu`）
   - 安装 containerd（Ubuntu 24.04 仓库版本 2.2.1），配置 `SystemdCgroup = true`、sandbox 镜像 `registry.aliyuncs.com/google_containers/pause:3.9`、docker.io 镜像加速（`/etc/containerd/certs.d/docker.io/hosts.toml`）
   - 添加阿里云 Kubernetes 源 `mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/`，安装并 hold `kubelet kubeadm kubectl`（1.30.14）
7. **控制面**：`kubeadm config images pull` + `kubeadm init`（`--apiserver-advertise-address=192.168.100.101 --image-repository registry.aliyuncs.com/google_containers --pod-network-cidr=10.244.0.0/16`），kubeconfig 复制到 `/root/.kube/config`。
8. **CNI**：应用 Flannel v0.25.5（`kube-flannel.yml` 经 `gh-proxy.com` 下载），镜像 `docker.io/flannel/*` 经 containerd 镜像加速拉取。
9. **Worker 加入**：`kubeadm token create --print-join-command` 生成 join 命令，两台 worker 执行后全部 Ready。
10. **主机侧收尾**：安装 kubectl 到 `/usr/local/bin/kubectl`、拷贝 `/root/kubeconfig`、配置端口映射、部署测试应用。

---

## 四、验证结果

```
$ kubectl get nodes -o wide
NAME          STATUS   ROLES           AGE   VERSION    INTERNAL-IP       OS-IMAGE             CONTAINER-RUNTIME
k8s-master    Ready    control-plane   4m    v1.30.14   192.168.100.101   Ubuntu 24.04.5 LTS  containerd://2.2.1
k8s-worker1   Ready    <none>          3m    v1.30.14   192.168.100.102   Ubuntu 24.04.5 LTS  containerd://2.2.1
k8s-worker2   Ready    <none>          3m    v1.30.14   192.168.100.103   Ubuntu 24.04.5 LTS  containerd://2.2.1

$ kubectl get pods -A
kube-flannel   kube-flannel-ds-*        1/1 Running   3 个（每节点一个）
kube-system    coredns-*                1/1 Running   2 个
kube-system    etcd-k8s-master          1/1 Running
kube-system    kube-apiserver-*         1/1 Running
kube-system    kube-controller-manager  1/1 Running
kube-system    kube-proxy-*             1/1 Running   3 个
kube-system    kube-scheduler-*         1/1 Running

$ kubectl get pods -l app=web -o wide
web-*  1/1 Running  (k8s-worker1, 10.244.2.2)
web-*  1/1 Running  (k8s-worker2, 10.244.1.2)

$ curl http://192.168.43.5:30080/
<title>Welcome to nginx!</title>
```

---

## 五、踩坑与关键配置（复现时注意）

1. **磁盘空间**：主机 `/var` 仅 9.8G，三台 20G qcow2 实例会撑爆；已迁移到 `/data` 并 bind mount。`/` 分区可用 23G，三台实例实际占用约 3G/台。
2. **Nova 调度 NoValidHost**：三台 2C/20G 实例同时创建时，第 2、3 台报 `NoValidHost`（Placement 无候选）。原因是 `local_gb=29`（按 `/var/lib/nova/instances` 所在文件系统总容量记账，flavor disk 全额计入）且 `vcpus=4`。调整 `cpu_allocation_ratio=4.0`、`disk_allocation_ratio=3.0` 后恢复。**注意**：Placement inventory 的 `total` 仍显示原始容量，但调度按 `total × ratio - used` 计算可用量。
3. **固定 IP 与 cloud-init**：provider 子网 `enable_dhcp=False`，Neutron 不下发 DHCP；必须 `--nic ...v4-fixed-ip=` 且 `--config-drive True`，cloud-init 通过 config-drive 的 network_data 生成静态 netplan 配置，并注入 user-data。
4. **DNS 缺失**：cloud-init 未下发 DNS，虚拟机内无法解析域名；已通过 `/etc/systemd/resolved.conf.d/dns.conf` 配置。一键脚本的 common.sh 里已包含。
5. **Ubuntu cloud-init `set_passwords` 报错**：`chpasswd` 对 `ubuntu` 用户 PAM 失败导致 cloud-init status 显示 error（root 密码已单独设置成功），不影响 SSH 公钥登录与后续部署。`ssh` 服务在 Ubuntu 24.04 为 socket 激活（`ssh.socket`），`systemctl is-active sshd` 显示 inactive 属正常。
6. **containerd 2.x 配置差异**（Ubuntu 24.04 仓库是 2.2.1，不是 1.7）：
   - 配置文件为 version 3 格式，sandbox 镜像在 `[plugins.'io.containerd.cri.v1.images'.pinned_images]` 下，字段名是 `sandbox`（不是 `sandbox_image`）。
   - `docker.io` 镜像加速用 `/etc/containerd/certs.d/docker.io/hosts.toml`（指向 `docker.m.daocloud.io`、`docker.1ms.run`）。
   - `[plugins.'io.containerd.cri.v1.images'.registry]` 的 `config_path` 默认是冒号分隔的 `/etc/containerd/certs.d:/etc/docker/certs.d`，**CRI 实测不识别多路径**，必须改成单路径 `"/etc/containerd/certs.d"`，否则 CRI 拉取 docker.io 镜像仍直连被墙的 registry-1.docker.io。
   - `ctr --hosts-dir` 与 CRI 的配置解析相互独立，验证时以 `crictl pull` 为准。
7. **K8s 镜像源**：`registry.aliyuncs.com/google_containers`（kubeadm `--image-repository`）；系统包源 `mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/`（`apt-mark hold` 锁定版本）。Flannel 清单经 `gh-proxy.com` 下载，镜像经 containerd mirror 拉取。
8. **无 KVM**：`virt_type=qemu`，TCG 模拟下三台虚拟机启动与 apt 安装较慢（三台并行 apt 下载约 10 分钟，kubeadm init 约 2 分钟），属正常现象；不要误判为卡死，可看 `openstack console log show <name>` 或 `/root/k8s/*.log`。
9. **主机重启恢复**：Nova 已配 `resume_guests_state_on_host_boot = True`，主机重启后三台 VM 自动恢复；VM 内 containerd / kubelet 为 enabled，开机自启；`/data` bind mount 由 `/etc/fstab` 持久化；端口映射由 `ovs-provider.service` 重放。重启后执行 `kubectl get nodes` 确认全部 Ready 即可。

---

## 六、常用运维命令

```bash
# 在主机上（KUBECONFIG 已配置）
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl -n kube-system logs <pod>
kubectl describe node k8s-worker1

# 在 master 上生成新的 worker join 命令
ssh root@192.168.100.101 'kubeadm token create --print-join-command'

# 重启某台虚拟机（OpenStack 侧）
OS_PROJECT_NAME=mm-2 openstack server reboot k8s-worker1
OS_PROJECT_NAME=mm-2 openstack server list

# 查看虚拟机控制台日志
OS_PROJECT_NAME=mm-2 openstack console log show k8s-master | tail -20

# 清理测试应用
kubectl delete -f /root/web-demo.yaml   # 在 master 上，或 kubectl delete deployment web svc web
```

---

## 七、交付文件清单

本地工作目录 `C:\Users\kexuexiong\WorkBuddy AI\2026-12-13-15-38-00\`：

| 文件 | 说明 |
|---|---|
| `deploy-k8s-openstack.sh` | 一键部署脚本（存储迁移 → 镜像/flavor → 三台 VM → 节点初始化 → kubeadm init → Flannel → join → 主机侧配置与测试应用） |
| `K8s集群部署说明.md` | 本文档 |
| `k8s-admin.conf` | 原始 admin kubeconfig（server `https://192.168.100.101:6443`） |
| `k8s-admin-local.conf` | 本地用 kubeconfig（server `https://192.168.43.5:16443`，`tls-server-name: 192.168.100.101`） |
| `k8s_key` / `k8s_key.pub` | 本地 SSH 专用 ed25519 密钥（已注入三台 VM 的 `/root/.ssh/authorized_keys`） |
| `scripts/k8s/userdata-k8s-*.yaml` | 三台 VM 的 cloud-init user-data |
| `scripts/k8s/common.sh` | 节点通用初始化脚本 |
| `scripts/k8s/fix-containerd.sh` | containerd 2.x 配置修正脚本（sandbox 镜像 + 镜像加速） |
| `scripts/k8s/master-init.sh` | master 上 kubeadm init 脚本 |
| `scripts/k8s/install-dashboard.sh` | Kubernetes Dashboard v2.7.0 部署脚本（NodePort 30443 + admin-user + Token） |
| `scripts/k8s/metrics-server.yaml` | metrics-server v0.7.1 清单（含 RBAC 与 APIService） |
| `k8s-dashboard-token.txt` | Dashboard 登录 Token（本地保存，已加入 `.gitignore`，不入库） |
| `scripts/migrate-var-storage.sh` | `/var` → `/data` 存储迁移脚本 |

主机 `192.168.43.5` 上对应副本：`/root/deploy-k8s-openstack.sh`、`/root/K8s集群部署说明.md`、`/root/kubeconfig`、`/root/k8s/`（userdata、common.sh、kube-flannel.yml、日志）。
