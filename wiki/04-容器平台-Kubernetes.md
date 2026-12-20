# 容器平台：Kubernetes

## 1. 集群概览

| 项 | 值 |
|---|---|
| 版本 | Kubernetes v1.30.14（kubeadm） |
| 节点 | `k8s-master`、`k8s-worker1`、`k8s-worker2`，Ubuntu 24.04.5，均 Ready |
| 容器运行时 | containerd 2.2.1 |
| 网络 | Flannel v0.25.5（Pod CIDR `10.244.0.0/16`） |
| CoreDNS | `10.96.0.10` |
| API Server | `https://192.168.43.5:16443`（端口映射到 master `6443`） |
| kubeconfig | 主机 `/root/kubeconfig`；仓库 `config/k8s-admin-local.conf`（走 `16443`） |
| Dashboard | NodePort `30443`，admin-user 绑定 cluster-admin；metrics-server v0.7.1 |

## 2. 访问方式

```bash
# 在控制主机上
export KUBECONFIG=/root/kubeconfig
kubectl get nodes -o wide
kubectl get pods -A
kubectl top nodes

# 本地通过映射端口访问
export KUBECONFIG=config/k8s-admin-local.conf
kubectl get ns

# SSH 到节点
ssh -i ~/.ssh/k8s_key -p 2223 ubuntu@192.168.43.5
```

Dashboard Token 可通过以下命令临时获取（不随仓库分发）：

```bash
kubectl -n kubernetes-dashboard create token admin-user --duration=8760h
```

## 3. 部署流程

`scripts/deploy-k8s-openstack.sh` 共 9 步，主要阶段：

1. 创建 3 台虚拟机（`mm-2` 项目，ubuntu-24.04-cloud 镜像，`k8s.node` flavor）；
2. 节点初始化：主机名、hosts、内核模块/sysctl、关闭 swap、安装 containerd；
3. 安装 kubeadm/kubelet/kubectl 并初始化控制面；
4. 安装 Flannel，加入 worker 节点；
5. 配置本地 kubeconfig、Dashboard 与示例应用 `web`（NodePort 30080）；
6. 验证节点 Ready、Pod 运行与 HTTP 访问。

## 4. CloudOps 对 P 层的管理

| 页面 | 路由 | 能力 |
|---|---|---|
| 集群节点 | `/paas/nodes` | 节点状态/资源/版本、命名空间列表 |
| 工作负载 | `/paas/workloads` | Deployment/StatefulSet 扩缩容、重启、镜像升级、回滚、删除；Pod（含指标）与 Service |
| 集群事件 | `/paas/events` | K8s Events 持久化历史、命名空间/类型筛选、关键字搜索、自动刷新 |
| 应用管理 | `/applications` | 以应用为中心聚合 Deployment/StatefulSet、版本历史与流水线 |
| 多集群纳管 | `/clusters` | 集群登记、连接测试、节点/命名空间视图 |

相关后端模块：`k8s_client.py`（核心客户端）、`k8s_ext.py`（扩展操作）、`clusters.py`（多集群）、`applications.py`（应用视角）。

## 5. 集群事件持久化

Kubernetes Events 默认仅保留约 1 小时（由 apiserver TTL 控制），因此平台增加了持久化层：

- 表：`k8s_event_history`（SQLite 与 MariaDB 均支持），字段包括 `event_key / type / reason / message / namespace / object / event_count / first_seen / last_seen / updated_at`。
- 归档：后台采样线程 `sampler.py` 每 30 秒抓取集群事件，按 `namespace + object + reason + message` 聚合 upsert；API 查询时也会顺带归档实时事件。
- 查询：`GET /api/k8s/events?limit=120&namespace=...` 优先返回持久化历史（按 `last_seen DESC`），并回退到实时事件；监控接口 `/api/monitor/layers` 的 `paas.warning_events` 同样取自实时+历史。
- 保留：`K8S_EVENT_RETENTION_DAYS` 默认 7 天，采样线程每小时清理过期历史。
- 页面：`/paas/events` 显示类型/原因/对象/消息/次数/最近时间，支持 Warning/Normal 筛选、关键字搜索、手动刷新与历史说明。

## 6. 常用运维命令

```bash
# 工作负载
kubectl get deploy,sts,pod,svc -A
kubectl -n default scale deploy/web --replicas=3
kubectl -n default rollout restart deploy/web
kubectl -n default rollout undo deploy/web

# 日志与事件
kubectl -n cloudops logs deploy/cloudops-platform --tail=100
kubectl get events -A --sort-by=.lastTimestamp | tail -30

# 节点资源
kubectl describe node k8s-master
kubectl top pod -A --sort-by=cpu
```

## 7. 排障要点

- **节点 NotReady**：检查 `systemctl status containerd kubelet`、Flannel Pod、节点 `/etc/resolv.conf` 与磁盘/内存。
- **Pod Pending**：检查资源请求、nodeSelector/taints（CloudOps 固定调度到 `k8s-master` 并容忍 control-plane taint）。
- **NodePort 不通**：检查 `fip-nat.sh` 映射与主机防火墙/firewalld。
- **集群事件页面为空**：新部署集群若近期无事件会为空；确认采样线程已运行、`K8S_EVENT_RETENTION_DAYS` 生效，以及 `kubectl get events -A` 是否有活跃事件。
- **API Server 证书**：本地 kubeconfig 使用 `192.168.43.5:16443`，需保证证书 SAN 与端口映射正确。
