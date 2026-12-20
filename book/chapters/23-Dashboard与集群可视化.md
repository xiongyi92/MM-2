# 第 23 章 Dashboard、metrics-server 与集群可视化

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

集群可视化解决的是"运维人员如何以较低成本观察与操作集群状态"的问题。Kubernetes 的 API 已经提供了完整的资源读取能力，但直接使用 kubectl 需要记忆大量资源类型与字段；而 Prometheus 等时序监控擅长趋势与告警，却不适合管理 Deployment、Pod 这类对象。为此，本平台在同一集群内组合了三类可视化入口：官方 Kubernetes Dashboard 提供原生 Web 控制台，metrics-server 通过聚合 API 提供 CPU 与内存的实时用量指标，CloudOps 平台则把 Kubernetes 数据与管理动作、监控告警、事件历史整合进统一的云管界面。本章依次讲解 Dashboard v2.7.0 的部署与 Token 认证、metrics-server v0.7.1 的指标采集链路与资源监控原理、CloudOps 节点与工作负载页面的数据消费方式，并给出安全暴露建议与排障方法。

学习目标：

- 理解 Kubernetes Dashboard、metrics-server、Prometheus 与 CloudOps 在可视化体系中的分工；
- 掌握 Dashboard v2.7.0 的部署流程、NodePort 暴露方式与组件组成；
- 理解基于 ServiceAccount Token 的登录机制及其背后的 RBAC 鉴权过程；
- 掌握 metrics-server 的聚合 API 注册方式、RBAC 依赖与采集参数含义；
- 理解从 kubelet 采集用量指标到 `kubectl top` 与 CloudOps 百分比展示的换算链路；
- 掌握 CloudOps 节点页、工作负载页与事件页的数据来源、刷新策略与展示逻辑；
- 能够评估将 Dashboard 与云管平台暴露到外部网络时的安全风险并给出加固建议。

关键词：Dashboard；NodePort；Token；RBAC；metrics-server；聚合 API；资源指标；可视化；安全暴露

## 23.1 集群可视化的层次与组件分工

集群可视化并不是一个单一工具能够覆盖的问题。从观测对象看，至少存在四个层次：集群对象与配置状态的可视化、资源用量实时指标的可视化、指标趋势与告警的可视化、以及面向管理动作的业务视图可视化。相应地，本平台采用了四类组件协同：kubectl 与 Kubernetes Dashboard 面向集群原生对象；metrics-server 提供轻量的实时资源用量 API；Prometheus 与 Grafana 面向时序趋势与仪表盘；CloudOps 云管平台则把 IaaS、PaaS、SaaS 资源管理、监控、事件、流水线聚合在统一的后端与前端。各组件分工如表 23-1 所示。

表 23-1 集群可视化组件分工

| 组件 | 版本/形态 | 主要数据来源 | 核心能力 | 在本项目中的位置 |
|---|---|---|---|---|
| Kubernetes Dashboard | v2.7.0，Web 控制台 | kube-apiserver、metrics-server | 查看与操作各类集群对象、查看 CPU/内存用量 | kubernetes-dashboard 命名空间，NodePort 30443 |
| metrics-server | v0.7.1，聚合 API 服务 | kubelet 暴露的资源指标 | 提供 metrics.k8s.io 实时指标，支撑 kubectl top 与 Dashboard 图表 | kube-system 命名空间 |
| Prometheus 与 Grafana | 2.53.3 / 9.2.10 | exporter、node_exporter、blackbox_exporter | 长期时序存储、PromQL 查询、仪表盘与告警 | 主机侧部署，CloudOps 通过 HTTP 读取 |
| CloudOps 平台 | Python 后端 + Vue3 前端 | kube-apiserver、metrics-server、SQLite/MariaDB、事件历史表 | 节点与工作负载管理、扩缩容与回滚、事件历史、监控总览 | cloudops 命名空间，NodePort 30888 |

从日常使用体验看，kubectl、Dashboard 与 CloudOps 适合不同粒度的任务。kubectl 是排障与自动化脚本的首选，输出精确、可管道处理，还能访问任意资源与子资源，但需要使用者熟悉资源名称与字段路径；Dashboard 适合不熟悉命令行的使用者快速浏览对象关系、查看 Pod 日志与进入容器终端，但其界面按上游版本迭代，定制空间有限；CloudOps 则把 Kubernetes 操作封装为受审计的业务动作，把指标、事件、流水线与权限统一在一个界面中，适合平台管理员进行日常运维。三者并存并非重复建设，而是覆盖了从底层原始操作到上层流程治理的不同层次。

四类组件的定位差异决定了它们不能简单互相替代。Dashboard 的优势是完整覆盖 Kubernetes 原生资源，几乎每个版本的新对象都能在 UI 中查看与编辑，适合集群原生运维；但它的认证体系与集群账号强绑定，且对多集群、业务流水线、平台级审计没有原生支持。metrics-server 只保留最近约 15 秒到数十秒的实时指标，不提供历史查询与长期存储，因此不能替代 Prometheus，但它的部署成本极低、接口标准统一，是 HPA、`kubectl top` 与 Dashboard 资源用量图的共同基础。Prometheus 提供长期趋势与强大查询语言，却需要为每一项指标设计查询与面板，不适合直接作为对象管理入口。CloudOps 平台在管理维度上补齐了多集群登记、扩缩容、镜像升级、回滚、事件持久化与审计，在监控维度上通过读取 Prometheus 与 metrics-server 形成聚合视图，因此更适合作为日常运维的统一入口。

需要补充的是，kubectl 本身也提供了若干轻量可视化与调试能力，例如 `kubectl get -o wide` 查看节点与 Pod 的分布、`kubectl describe` 查看对象事件与状态、`kubectl logs -f` 跟踪日志、`kubectl port-forward` 临时把集群内 Service 映射到本地端口、`kubectl proxy` 在本地开启访问 apiserver 的代理。当 Dashboard 或 CloudOps 页面无法访问时，`kubectl port-forward` 常被用于绕开 NodePort 与主机映射，直接验证 Service 与 Pod 是否正常；而 `kubectl get --raw` 则可以在不依赖任何 UI 的情况下检查聚合 API 与原始资源响应。掌握这些原生命令，可以在可视化组件出现问题时快速判断故障位于网络层、认证层还是展示层。

从数据流角度看，四类组件共享同一份集群事实来源，即 kube-apiserver。Dashboard 与 CloudOps 都是 API 客户端，直接或间接读取 apiserver；metrics-server 通过 APIService 机制把自己注册为 apiserver 的一个扩展 API 组，使 `kubectl top` 与 Dashboard 能像访问原生资源一样访问 `metrics.k8s.io`；Prometheus 则通过抓取 exporter 与 kubelet 指标端点获得另一套更细粒度的时间序列数据。理解这一共同源头，有助于在出现"某个界面数据缺失"时快速判断是 apiserver 访问问题、metrics-server 聚合问题，还是前端展示与刷新问题。

## 23.2 Kubernetes Dashboard v2.7.0 部署实践

Kubernetes Dashboard 是官方提供的通用 Web 控制台，项目以 `kubernetes/dashboard` 仓库维护，发布物中包含用于部署的推荐清单 `recommended.yaml`。本平台选用稳定版本 v2.7.0，部署脚本为 `scripts/k8s/install-dashboard.sh`，脚本共分五步：下载清单、应用清单、把 Service 改为 NodePort、创建管理员 ServiceAccount 与集群角色绑定、等待就绪并生成 Token，最后在条件允许时调用主机的端口映射脚本。

脚本以环境变量 `KUBECONFIG`（默认 `/root/kubeconfig`）、`DASH_VER`（默认 `v2.7.0`）与 `NODE_PORT`（默认 `30443`）参数化，清单缓存在 `/root/k8s/dashboard-recommended.yaml`。下载优先走 `gh-proxy.com` 代理访问 GitHub 原始文件，失败时回退到 `raw.githubusercontent.com` 直连，以适配实验环境访问 GitHub 不稳定或受限的网络条件。应用清单后，脚本通过 `kubectl patch svc kubernetes-dashboard --type merge` 把 Service 类型改为 NodePort，端口映射为 `port 443 -> targetPort 8443 -> nodePort 30443`。核心步骤可概括为如下命令序列：

```bash
export KUBECONFIG=/root/kubeconfig
DASH_VER=v2.7.0
NODE_PORT=30443

# 1. 下载并应用官方推荐清单
curl -fsSL -o /root/k8s/dashboard-recommended.yaml \
  "https://gh-proxy.com/https://raw.githubusercontent.com/kubernetes/dashboard/${DASH_VER}/aio/deploy/recommended.yaml"
kubectl apply -f /root/k8s/dashboard-recommended.yaml

# 2. 将 Service 暴露为 NodePort
kubectl -n kubernetes-dashboard patch svc kubernetes-dashboard --type merge \
  -p "{\"spec\":{\"type\":\"NodePort\",\"ports\":[{\"port\":443,\"targetPort\":8443,\"nodePort\":${NODE_PORT}}]}}"

# 3. 创建管理员 ServiceAccount 并绑定 cluster-admin
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: ServiceAccount
metadata:
  name: admin-user
  namespace: kubernetes-dashboard
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: dashboard-admin-user
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: cluster-admin
subjects:
- kind: ServiceAccount
  name: admin-user
  namespace: kubernetes-dashboard
EOF

# 4. 等待 Deployment 就绪并生成有效期 1 年的 Token
kubectl -n kubernetes-dashboard rollout status deploy/kubernetes-dashboard --timeout=420s
kubectl -n kubernetes-dashboard rollout status deploy/dashboard-metrics-scraper --timeout=180s
kubectl -n kubernetes-dashboard create token admin-user --duration=8760h > /root/k8s/dashboard-token.txt
chmod 600 /root/k8s/dashboard-token.txt
```

应用官方清单后，`kubernetes-dashboard` 命名空间中会运行两个 Deployment：`kubernetes-dashboard` 提供 Web 前端与 API 代理，镜像为 `kubernetesui/dashboard:v2.7.0`；`dashboard-metrics-scraper` 负责从 metrics-server 拉取指标并转换为 Dashboard 前端所需的接口格式，镜像为 `kubernetesui/metrics-scraper:v1.0.8`。二者配合后，Dashboard 才能在节点与 Pod 详情页展示 CPU、内存的实时用量与历史曲线。脚本等待这两个 Deployment 滚动完成，超时分别设为 420 秒与 180 秒，以适配实验环境在 QEMU TCG 软件模拟下较慢的镜像拉取与容器启动速度。

官方 `recommended.yaml` 除两个 Deployment 外，还包含 `kubernetes-dashboard` 命名空间、供控制台与指标抓取组件使用的 ServiceAccount 与权限对象、以及监听 8443 端口的 Service。脚本刻意没有修改这份清单中控制台自身的默认权限，而是额外创建具备集群最高权限的 `admin-user`，这是因为官方推荐的默认账号权限较为有限，直接用它登录会出现大量资源不可见。部署完成后，可通过 `kubectl -n kubernetes-dashboard get pods,svc` 确认两个 Pod 均为 Running、Service 已显示 `nodePort: 30443`，再在浏览器打开地址并使用 Token 文件中完整的字符串登录。若脚本重复执行，下载步骤会因清单文件已存在而跳过，`kubectl apply` 与 patch 操作具备幂等性，可安全用于修复被误改的 Service 类型或重新生成 Token。需要注意 Token 文件在每次脚本执行时都会被重新生成并覆盖，已经分发给其他人的旧 Token 不会立即失效，只是在有效期届满后失效；如怀疑泄露，应删除并重建 `admin-user` 或显式撤销其绑定。

Dashboard 的 Service 默认使用自签名证书暴露 8443 端口，脚本将其映射到 NodePort 30443 后，访问入口为 `https://<主机地址>:30443/`。在本项目中，主机侧的 `/usr/local/sbin/fip-nat.sh` 会把 `192.168.43.5:30443` 映射到 `192.168.100.101:30443`，因此本地浏览器访问 `https://192.168.43.5:30443/` 即可打开登录页；由于证书为自签名，浏览器首次访问会提示证书不受信任，需要手动确认继续访问。脚本末尾会在 `fip-nat.sh` 可执行时自动添加端口映射，并打印访问 URL、Token 文件位置与 Pod、Service 状态，便于部署后立即验收。表 23-2 汇总了 Dashboard 相关对象与端口。

表 23-2 Dashboard 部署对象与端口

| 对象/配置 | 值 | 说明 |
|---|---|---|
| 命名空间 | kubernetes-dashboard | 官方清单创建的独立命名空间 |
| Deployment | kubernetes-dashboard | 控制台前端与 API 代理，镜像 kubernetesui/dashboard:v2.7.0 |
| Deployment | dashboard-metrics-scraper | 指标抓取服务，镜像 kubernetesui/metrics-scraper:v1.0.8 |
| Service | kubernetes-dashboard | 由 ClusterIP 补丁为 NodePort，443 映射至容器 8443 |
| NodePort | 30443 | 主机映射后通过 https://192.168.43.5:30443/ 访问 |
| ServiceAccount | admin-user | 位于 kubernetes-dashboard 命名空间 |
| ClusterRoleBinding | dashboard-admin-user | 将 admin-user 绑定到 cluster-admin |
| Token 文件 | /root/k8s/dashboard-token.txt | 权限 600，有效期 8760 小时，不入仓库 |

## 23.3 Dashboard 认证、Token 与 RBAC

Kubernetes Dashboard 支持两种登录方式：Kubeconfig 与 Token。Kubeconfig 方式要求用户把包含集群地址、CA 证书与用户凭据的 kubeconfig 内容粘贴到登录页，适合临时从受控终端访问；Token 方式则粘贴一个 ServiceAccount 的 Bearer Token 或用户 Token。Dashboard 后端并不维护独立用户体系，而是把用户提交的凭据附加到对 kube-apiserver 的请求上，由 apiserver 完成认证，再由 Kubernetes RBAC 判定该身份是否具备查看或操作资源的权限。因此，Dashboard 中能看到什么、能修改什么，完全取决于 Token 对应身份所绑定的 Role 或 ClusterRole。

本项目的做法是在 `kubernetes-dashboard` 命名空间创建 ServiceAccount `admin-user`，并通过名为 `dashboard-admin-user` 的 ClusterRoleBinding 将其绑定到内置 ClusterRole `cluster-admin`。随后使用 `kubectl -n kubernetes-dashboard create token admin-user --duration=8760h` 生成有效期为一年的 Token，保存到 `/root/k8s/dashboard-token.txt` 并设置 600 权限。这一组合的优点是开箱即用，登录后可以查看与操作整个集群的所有资源，适合单管理员实验环境；缺点是权限过大且凭据生命周期长，一旦 Token 文件泄露，攻击者即可获得集群最高权限。仓库的 `.gitignore` 已忽略 Token 文件，README 也明确说明 Token 不随仓库分发，复现时需要现场生成。

从认证链路看，`kubectl create token` 生成的是绑定到该 ServiceAccount 的 JWT，包含签发者、受众、过期时间与 ServiceAccount 标识等声明；Dashboard 前端将其保存在会话中并在后续请求的 `Authorization` 头中以 Bearer 形式发送，Dashboard 服务端再把请求转发给 apiserver。apiserver 通过 ServiceAccount 的签名密钥校验 Token 合法性，将其解析为用户名 `system:serviceaccount:kubernetes-dashboard:admin-user` 及对应组，随后进入 RBAC 授权：由于该 ServiceAccount 通过 ClusterRoleBinding 拥有 cluster-admin 角色，几乎所有资源请求都会被允许。反之，如果只把 Token 绑定到某个命名空间的只读 Role，用户登录后只能看到该命名空间的有限资源，访问其他资源时会在界面中收到 Forbidden 错误。

使用 Kubeconfig 方式登录时，登录页接受的是完整 YAML 文本，内容包括集群的 `server` 地址、`certificate-authority-data` 以及用户凭据（客户端证书与私钥，或 Token）。Dashboard 会把其中的凭据用于构造对 apiserver 的请求，因此该方式下用户的权限完全取决于 kubeconfig 中所选用户的身份。在本地通过端口映射 `192.168.43.5:16443` 访问集群时，kubeconfig 中的 `server` 需要指向映射地址，并配合 `tls-server-name` 匹配证书中的名称，否则浏览器粘贴后可能因证书校验失败而无法加载资源。相比之下，Token 方式不需要暴露 CA 与客户端私钥，更适合在共享终端上临时使用，但 Token 本身等同于该 ServiceAccount 的完整权限载体，应像口令一样妥善保管。无论采用哪种方式，Dashboard 都不会在服务端保存集群凭据，会话状态由浏览器侧维护，退出登录或清除站点数据即可移除。

在生产化演进中，建议按最小权限原则改造 Dashboard 的账号体系。例如为只读运维创建仅含 `get`、`list`、`watch` 权限的 ClusterRole 并绑定到专用 ServiceAccount；为需要管理特定命名空间的团队创建 Role 与 RoleBinding，限制在命名空间范围内；需要与外部身份系统集成时，可借助 apiserver 的 OIDC 或 Webhook 认证接入企业单点登录，再通过 RBAC 组映射实现细粒度授权。Token 的有效期也应缩短，配合定期轮换或按需临时签发，而不是长期保存在固定文件中。下面的只读角色示例可作为改造起点：

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: dashboard-viewer
rules:
- apiGroups: ["", "apps", "batch", "networking.k8s.io", "storage.k8s.io"]
  resources: ["pods", "services", "nodes", "namespaces", "deployments", "statefulsets", "replicasets", "jobs", "cronjobs", "ingresses", "persistentvolumeclaims"]
  verbs: ["get", "list", "watch"]
- apiGroups: ["metrics.k8s.io"]
  resources: ["nodes", "pods"]
  verbs: ["get", "list"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: dashboard-viewer-binding
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: dashboard-viewer
subjects:
- kind: ServiceAccount
  name: viewer-user
  namespace: kubernetes-dashboard
```

## 23.4 metrics-server v0.7.1 与指标链路

metrics-server 是 Kubernetes 官方维护的集群级资源指标聚合器，它周期性从每个节点的 kubelet 采集 Pod 与节点的 CPU、内存用量，并通过 Kubernetes 聚合 API（API Aggregation）机制以 `metrics.k8s.io` 组对外提供服务。本项目使用 `scripts/k8s/metrics-server.yaml` 部署 v0.7.1，镜像为 `registry.aliyuncs.com/google_containers/metrics-server:v0.7.1`，部署在 `kube-system` 命名空间。整个清单由 ServiceAccount、ClusterRole、ClusterRoleBinding、RoleBinding、Service、Deployment 与 APIService 多类对象组成，它们共同构成了一条从权限、网络到 API 注册的完整链路。

在权限方面，清单为 `metrics-server` ServiceAccount 准备了四组绑定：ClusterRole `system:metrics-server` 允许读取节点的 `nodes/metrics` 子资源以及 list、watch、get 节点与 Pod；ClusterRoleBinding `metrics-server:system:auth-delegator` 绑定内置的 `system:auth-delegator`，使 metrics-server 能以调用者身份向 apiserver 做认证委托；RoleBinding `metrics-server-auth-reader` 绑定 `kube-system` 中的 `extension-apiserver-authentication-reader` 角色，用于读取扩展 apiserver 的认证配置；此外清单还定义了带聚合标签的 `system:aggregated-metrics-reader` ClusterRole，通过 `aggregate-to-view`、`aggregate-to-edit`、`aggregate-to-admin` 标签自动合并进 Kubernetes 内置的 view、edit、admin 角色，从而让这些角色天然拥有读取 `metrics.k8s.io` 的权限。缺少其中任何一项，都可能表现为 APIService 不可用或 `kubectl top` 返回 Forbidden。

在采集参数方面，metrics-server 的容器启动参数直接决定其与 kubelet 的交互方式：`--cert-dir=/tmp` 指定自签证书与临时文件目录，配合只读根文件系统与挂载在 `/tmp` 的 emptyDir 卷使用；`--secure-port=10250` 指定自身对外服务端口；`--kubelet-preferred-address-types=InternalIP` 指定访问 kubelet 时优先使用节点 InternalIP，避免 DNS 解析问题；`--kubelet-use-node-status-port` 使用节点状态中记录的 kubelet 端口；`--metric-resolution=15s` 将指标采集与缓存刷新周期设为 15 秒；`--kubelet-insecure-tls` 允许跳过对 kubelet 服务端证书的校验，这是在实验环境中 kubelet 使用自签证书且不具备节点 IP SAN 时保证采集成功的常见折中，但在生产环境中应配置可信证书并去掉该参数。容器还声明了 readinessProbe 与 livenessProbe 分别访问 HTTPS 的 `/readyz` 与 `/livez`，资源请求为 CPU 50m、内存 64Mi，并以非 root 用户 1000 运行、只读根文件系统、禁止特权升级、丢弃全部 Linux capabilities 的安全上下文运行，体现了该组件对最小权限的约束。

APIService 注册是整条链路的关键一环。清单末尾定义了名为 `v1beta1.metrics.k8s.io` 的 APIService，指定组为 `metrics.k8s.io`、版本为 `v1beta1`、后端 Service 为 `kube-system/metrics-server`，并设置 `insecureSkipTLSVerify: true` 与优先级 100。注册成功后，kube-apiserver 会把发往 `/apis/metrics.k8s.io/v1beta1/...` 的请求代理给 metrics-server，由 metrics-server 返回节点或 Pod 的用量数据。可用下面的命令验证注册状态与链路是否通畅：

```bash
# 查看 APIService 是否 Available
kubectl get apiservice v1beta1.metrics.k8s.io -o wide

# 直接通过聚合 API 查询节点指标（绕开 kubectl top）
kubectl get --raw /apis/metrics.k8s.io/v1beta1/nodes | head -c 400

# 查看 metrics-server 运行状态与日志
kubectl -n kube-system get pod,svc -l k8s-app=metrics-server
kubectl -n kube-system logs deploy/metrics-server --tail=50

# 通过 kubectl top 验证
kubectl top nodes
kubectl top pods -A --sort-by=cpu
```

聚合 API 的工作机制值得进一步说明。APIService 对象向 kube-apiserver 声明"当请求路径匹配某一 API 组与版本时，将请求转发给指定的后端 Service"；apiserver 在内存中维护聚合层代理，将 `/apis/metrics.k8s.io/v1beta1/...` 的请求通过服务网络转发到 `kube-system` 中的 metrics-server，并把调用者身份一并传递。APIService 的 `status.conditions` 中会显示 `Available` 是否为 True 以及最近一次状态转换时间；当 metrics-server Pod 未就绪、Service 端点为空或证书握手失败时，Available 会变为 False，kube-apiserver 对相应路径返回 503 Service Unavailable，`kubectl top` 随之报错。由于聚合层代理依赖集群内服务发现与网络插件，Flannel 或 CoreDNS 异常同样会波及指标接口，因此排查 metrics 问题时应把 CNI 与 DNS 纳入检查范围。

metrics-server 在生产部署时还可以通过 `--kubelet-certificate-authority` 指定校验 kubelet 证书的 CA，或通过节点地址类型参数调整访问方式；本项目实验环境使用 `--kubelet-insecure-tls` 是对自签证书与缺少 SAN 的现实折中。此外，metrics-server 默认高可用能力有限，单副本重启期间指标接口短暂不可用；若 HPA 对指标连续性要求较高，可部署多副本并结合 `--metric-resolution` 与节点本地缓存降低抖动。需要注意区分 metrics-server 提供的 `metrics.k8s.io` 与自定义指标 API：前者只有资源用量，后者需要部署 Prometheus Adapter 等适配器，将 PromQL 结果注册为 `custom.metrics.k8s.io` 或 `external.metrics.k8s.io`。本项目已部署 Prometheus，但未部署指标适配器，因此外部指标驱动的 HPA 尚未启用。

metrics-server 的内部实现可以概括为"定时抓取、内存存储、按需服务"：它按照 `--metric-resolution` 周期向每个 kubelet 的 `/metrics/resource` 端点抓取指标，汇总为 NodeMetrics 与 PodMetrics 对象保存在内存中，默认只保留最近若干个采样点，不写入 etcd，也不提供历史查询。因此，当 metrics-server 刚启动时，`kubectl top` 可能短暂返回"metrics not available yet"，等待一个采集周期后即恢复；当 metrics-server 重启时，历史用量曲线会重置，Dashboard 的图表也会从新的采样点重新开始。这一特性决定了 metrics-server 适合支撑实时用量与 HPA 的短周期决策，而长期趋势必须交给 Prometheus 等时序系统。
## 23.5 资源监控原理与指标换算

Kubernetes 的实时资源用量指标有清晰的产生与流转路径。每个节点上的 kubelet 内置 cAdvisor 采集容器级 CPU、内存、文件系统与网络统计，并通过节点侧的资源指标接口对外暴露聚合后的用量数据；metrics-server 定期访问各节点 kubelet 的指标端点，把结果整理为 NodeMetrics 与 PodMetrics 两类聚合 API 对象；kube-apiserver 将这些对象通过 `metrics.k8s.io/v1beta1` 组暴露给客户端；`kubectl top`、HorizontalPodAutoscaler 控制器、Dashboard 的 metrics-scraper 以及 CloudOps 后端都作为客户端读取这份数据。其流转关系可以用下面的示意图概括。

图 23-1 Kubernetes 资源指标采集与流转链路

```text
┌──────────────────────┐    /metrics/resource     ┌─────────────────────┐
│ kubelet (每节点)      │ ◄──── HTTPS 10250 ───── │ metrics-server      │
│  cAdvisor 采集容器    │      --metric-resolution │ 定期抓取、内存缓存   │
│  CPU / 内存 / 网络    │      = 15s               │ Deployment 1 副本    │
└──────────┬───────────┘                          └──────────┬──────────┘
           │ 节点状态、Pod 列表等原生资源                       │ 注册 APIService
           ▼                                                  ▼
┌────────────────────────────────────────────── kube-apiserver ──────────────────────────────┐
│  /api/v1/... 原生资源            /apis/metrics.k8s.io/v1beta1/... 聚合指标（代理至 metrics-server）│
└───────────┬───────────────────────────────┬───────────────────────────────┬───────────────┘
            │                               │                               │
            ▼                               ▼                               ▼
   Kubernetes Dashboard              kubectl top / HPA              CloudOps 后端 k8s_client
   (dashboard-metrics-scraper)      (实时用量、扩缩容决策)          (节点百分比、Pod 用量、监控总览)
```

在这个链路中，最需要理解的是指标的计量单位与换算方式。CPU 在 Kubernetes 中以核为单位，允许使用 `m`（毫核，1/1000 核）或纳核 `n` 表示；metrics-server 返回的用量通常是纳核形式的整数字符串。内存以字节为单位，允许使用二进制单位 `Ki`、`Mi`、`Gi`、`Ti` 或十进制单位 `K`、`M`、`G`、`T` 表示。CloudOps 后端在 `platform/backend/k8s_client.py` 中实现了两个解析函数：`parse_cpu()` 把以 `m` 结尾的字符串除以 1000、以 `n` 结尾的字符串除以 10 亿、无单位字符串直接转为浮点核数；`parse_mem()` 则按后缀依次匹配 `Ki`、`Mi`、`Gi`、`Ti` 与 `K`、`M`、`G`、`T`，乘以对应的 1024 幂或 1000 幂后取整为字节。这两个函数同时用于解析节点 `allocatable`、节点 metrics 用量与 Pod metrics 用量，是前后端数值一致性的基础。

节点资源的计算逻辑位于 `K8sClient.nodes()`。该方法先请求 `/api/v1/nodes` 获取节点列表，再尝试请求 `/apis/metrics.k8s.io/v1beta1/nodes` 获取各节点用量；对于每个节点，它从 `status.allocatable` 中取出可分配 CPU 与内存，经解析函数转换为核数与字节数，从 metrics 结果中取出已用 CPU 与内存，然后计算 `cpu_pct = cpu_used / cpu_alloc * 100` 与 `mem_pct = mem_used / mem_alloc * 100`，两者均保留一位小数。这里使用可分配量而非容量作为分母，是因为调度器与 kubelet 实际可用的是 `allocatable`，它已经扣除了系统预留；如果使用 `capacity` 作分母，百分比会被系统性低估。方法还提取角色标签、节点 IP、操作系统、架构、Pod 容量、创建时间与污点键，并将控制面或 master 角色排在最前，便于页面稳定展示。需要留意的是，metrics 请求被包裹在 try/except 中，一旦 metrics-server 不可用，异常被静默吞掉，节点仍会返回，但 `cpu_used`、`mem_used` 为 0，百分比也显示为 0；因此页面上出现"所有节点 CPU 与内存都是 0"往往意味着指标链路异常，而不是集群真的空闲。

Pod 指标的合并逻辑位于 `K8sClient.pods()`。该方法根据是否传入命名空间选择集群级或命名空间级 Pod 路径，再尝试读取对应范围的 `/apis/metrics.k8s.io/v1beta1/.../pods`，以"命名空间 + Pod 名称"为键缓存每个容器的用量。遍历 Pod 时，它把各容器 CPU 与内存相加作为 Pod 总量，同时从 `status.containerStatuses` 汇总就绪容器数、重启次数，并根据容器 `state.waiting.reason` 推导展示状态：当 Pod 处于 Running 但就绪容器数少于容器总数时展示为 NotReady，当某个容器处于等待状态且带有原因时优先展示该原因，例如 ImagePullBackOff、CrashLoopBackOff 等。这种状态推导比单纯使用 `phase` 更贴近页面使用者的直觉，因为调度与镜像拉取阶段的状态更值得在列表里被直接看到。与节点类似，Pod metrics 请求失败也会被忽略，Pod 列表仍可返回，只是 CPU 与内存显示为 0。

需要区分"用量"与"请求/限额"三类数值。metrics-server 返回的是实际使用量，节点侧的 `allocatable` 是可被 Pod 请求使用的上限，容器清单中的 `requests` 与 `limits` 则是声明值。CloudOps 节点页把实际用量与可分配量相除得到百分比，Pod 列表展示实际用量，而工作负载视图中的副本数与就绪数来自 Deployment 或 StatefulSet 的 status 字段，与资源指标无关。由于 metrics-server 采集的是 kubelet 上报的瞬时用量，它不反映 CPU 节流次数、内存工作集与缓存差异，也不提供按时间范围的聚合；Prometheus 通过 cAdvisor 暴露的容器 CPU 使用率、内存工作集、节流统计等指标更适合定位"为什么变慢"这类问题。两类数据互为补充：metrics-server 回答"现在用了多少"，Prometheus 回答"过去一段时间如何变化、是否触发告警"。

从刷新节奏看，metrics-server 默认每 15 秒采集一次，CloudOps 节点页每 15 秒自动刷新一次，工作负载页与事件页也有各自的自动刷新间隔。由于 metrics-server 是内存缓存且存在采集延迟，CloudOps 页面显示的用量与 `kubectl top` 之间可能相差一个采集周期，属于正常现象。若需要更细粒度或更长周期的分析，应使用 Prometheus 中的 node_exporter、cAdvisor 或 kube-state-metrics 指标，而不是期望 metrics-server 承担时序存储职责。

## 23.6 CloudOps 页面如何消费集群数据

CloudOps 前端为 Kubernetes（P 层）提供了节点、工作负载与事件三个主要页面，它们共享同一套后端接口，但消费的数据维度与交互方式各不相同。节点页对应路由 `/paas/nodes`，组件为 `PaasNodesView.vue`；页面挂载后并行调用 `/api/k8s/nodes` 与 `/api/k8s/namespaces`，并以 `useAutoRefresh(load, 15000)` 每 15 秒自动刷新。节点以卡片网格形式展示，每张卡片包含节点名、角色标签（来自以 `node-role.kubernetes.io/` 为前缀的标签，缺省显示 worker）、Ready 或 NotReady 徽标、节点 IP、kubelet 版本、架构与操作系统、CPU 已用/可分配核数及百分比进度条、内存已用/可分配 GB（前端以字节数除以 1073741824 换算并保留两位或一位小数）及百分比进度条，以及 Pod 容量与创建时间。页面下方列出命名空间芯片，非 Active 状态的命名空间会附带状态提示。加载中与加载失败分别显示加载指示与错误横幅，节点为空时显示"暂无节点"。

工作负载页对应路由 `/paas/workloads`，组件为 `PaasWorkloadsView.vue`。它同时呈现 Deployment、StatefulSet、Pod 与 Service 四类资源：Deployment 与 StatefulSet 视图支持扩缩容、重启、升级镜像，Deployment 还支持回滚，StatefulSet 支持查看修订历史；Pod 视图展示所在节点、就绪数、重启次数、IP、镜像与来自 metrics-server 的 CPU/内存用量，重启次数大于零时以醒目颜色提示；Service 视图展示类型、ClusterIP、端口与 NodePort 等信息。页面动作最终调用后端 `server.py` 中的 P 层接口：Deployment 扩缩容、重启、升级镜像、回滚分别对应 `/api/k8s/deployments/{ns}/{name}/scale|restart|image|rollback`，StatefulSet 对应 `/api/k8s/statefulsets/{ns}/{name}/scale|restart|image`，修订历史对应 `/api/k8s/workloads/{kind}/{ns}/{name}/history`，回调逻辑由 `k8s_ext.py` 完成。所有写操作在 `iam.py` 的路由权限表中被归入 `app:manage` 权限点，执行后写入审计日志，观察者角色无法调用。

事件页对应路由 `/paas/events`，已在第 22 章详细剖析，其数据消费路径是：页面每 20 秒调用 `/api/k8s/events?limit=120` 并在选择命名空间时附加过滤参数，后端通过 `_k8s_events_merged()` 先抓取实时事件归档、再优先从 `k8s_event_history` 表按最近时间返回持久化历史，因此页面既能看到当前活跃事件，也能回看保留期内已过期的历史事件。

除了三个专用页面，监控总览的"平台监控"页签也会调用 `/api/monitor/layers` 获取 `paas` 段数据：后端通过 `k8s.nodes()`、`k8s.pods()`、`k8s.deployments()` 与 `k8s.namespaces()` 聚合出节点就绪数、Pod 运行数、异常 Pod 列表、未就绪 Deployment 列表、按 CPU 排序的 Top Pod，并追加由 `_k8s_events_merged(limit=25, only_warning=True)` 得到的异常事件列表。由于该接口同时聚合了 IaaS、PaaS、SaaS 与趋势数据，单次请求耗时较长，页面仅在切换页签或手动刷新时加载。自动刷新机制由前端组合式函数 `useAutoRefresh` 统一提供，它在组件挂载时启动定时器，在组件卸载时清理定时器，避免页面切换后残留轮询请求；各页面只需传入加载函数与间隔毫秒数即可获得定时刷新能力，节点页的 15 秒与事件页的 20 秒均通过该函数声明。由于刷新期间不显示全屏加载态，页面以静默更新数据并保留旧内容的方式减少闪烁；首次加载仍会展示加载指示，接口出错时展示错误横幅并保留上一次成功的数据或空态。理解这一模式有助于判断页面数据"多久会更新一次"以及为什么手动操作后通常还需要等待一次刷新或由操作回调主动触发加载。

除了这些直接读取 Kubernetes 的页面，CloudOps 还有"应用管理"与"流水线"等上层视图，它们并不直接展示原始集群对象，而是以应用为中心聚合同名 Deployment 或 StatefulSet 的版本记录、发布流水线与回滚历史。后端 `/api/k8s/versions` 路由把版本查询委托给 `pipelines.list_versions()`，按应用名与命名空间返回版本列表；`applications.py` 则把工作负载、版本与运行记录组合为应用视角。这类视图的数据一部分来自平台数据库，一部分来自集群实时状态，理解其混合来源有助于判断"应用页显示的副本数与集群不一致"究竟是同步延迟还是查询范围不同。在工作负载页执行扩缩容、重启或升级镜像后，前端会重新加载对应列表，后端同时写入审计日志，使可视化操作与审计追溯形成闭环。

表 23-3 汇总了主要页面与后端接口的对应关系。

表 23-3 CloudOps 可视化页面与数据接口

| 页面/视图 | 前端路由与组件 | 主要后端接口 | 刷新方式 | 关键展示内容 |
|---|---|---|---|---|
| 集群节点 | /paas/nodes，PaasNodesView.vue | /api/k8s/nodes、/api/k8s/namespaces | 每 15 秒自动刷新 | 节点状态、角色、版本、CPU/内存用量与百分比、Pod 容量、命名空间列表 |
| 工作负载 | /paas/workloads，PaasWorkloadsView.vue | /api/k8s/deployments、/api/k8s/statefulsets、/api/k8s/pods、/api/k8s/services 及写操作接口 | 页面加载与操作后刷新 | Deployment/StatefulSet 管理、Pod 指标、Service 端口、扩缩容与回滚 |
| 集群事件 | /paas/events，PaasEventsView.vue | /api/k8s/events、/api/k8s/namespaces | 每 20 秒自动刷新 | 事件历史、类型筛选、关键字搜索、次数与最近时间 |
| 集群详情（多集群） | /clusters 详情弹窗，ClustersView.vue | /api/clusters/{id} | 打开弹窗时加载 | 集群版本、节点列表、命名空间列表与就绪统计 |
| 平台监控 | /monitor 平台监控页签，MonitorView.vue | /api/monitor/layers | 切换/手动加载 | 节点与 Pod 汇总、异常 Pod、未就绪 Deployment、Top Pod、异常事件 |

从实现侧看，CloudOps 后端并没有为 Dashboard 或 Prometheus 做"二次代理"，而是直接调用 kube-apiserver 原生 API 与 metrics.k8s.io 聚合 API，把返回的 JSON 裁剪为前端需要的字段。这种设计的优点是链路短、字段可控、便于与平台自身的事件归档和审计衔接；缺点是 Kubernetes 新版本新增的字段不会自动出现在页面上，需要后端显式补充解析代码。对于以管理常用资源为目标的云管平台，这是合理的取舍；对于需要查看任意 CRD 或复杂资源详情的场景，仍应使用 Dashboard 或 kubectl。

## 23.7 安全暴露与访问控制建议

本项目的可视化入口主要通过 NodePort 加主机端口映射对外提供。Dashboard 的 Service 被补丁为 NodePort 30443，主机映射把 `192.168.43.5:30443` 转发到 `192.168.100.101:30443`；CloudOps 平台通过 NodePort 30888 暴露，示例应用 `web` 通过 NodePort 30080 暴露；kube-apiserver 则通过主机映射 `192.168.43.5:16443` 转发到 `192.168.100.101:6443`。这些端口使本地浏览器和 kubectl 能够访问隔离虚拟机网络中的服务，但也意味着任何能访问主机对应端口的人都能够触达这些入口。实验环境通过防火墙与网络隔离控制访问范围，但若直接照搬到可路由的公网或办公网，会带来显著风险。

Dashboard 侧的主要风险集中在三点。其一是凭据权限过大：`admin-user` 绑定的是 `cluster-admin`，拥有集群全部读写权限，Token 有效期为 8760 小时，一旦泄露等同于集群管理员权限失守。其二是传输安全：Service 使用自签名证书且通过 HTTPS 暴露，浏览器每次需要手动信任，用户容易养成忽略证书告警的习惯，也难以防范中间人篡改。其三是暴露面：NodePort 在所有节点上监听，若主机防火墙未限制来源地址，内网任意主机均可访问登录页。CloudOps 平台侧的风险类似：平台自身使用 PBKDF2 口令哈希与会话 Token 认证，但 NodePort 30888 同样依赖网络边界防护；平台环境变量中还保存了 OpenStack、Agent、MariaDB 等组件的连接凭据，容器以默认用户运行，应结合第 25 章的安全实践整体加固。

针对上述风险，建议按以下方向加固。第一，收紧网络边界：通过主机防火墙或云安全组限制 30443、30888、30080、16443 等映射端口的来源地址，仅允许运维网段访问；在集群内部使用 NetworkPolicy（需 CNI 支持）限制非必要的东西向流量。第二，避免直接暴露 NodePort：改为 `kubectl port-forward` 临时访问，或通过 Ingress 加上受信任 TLS 证书与统一认证代理对外发布，Dashboard 本身不建议长期暴露在不可信网络。第三，最小化权限与凭据生命周期：为 Dashboard 创建只读或命名空间级账号，缩短 Token 有效期并定期轮换；CloudOps 平台通过 RBAC 控制页面操作权限，应确保默认口令与初始化口令被替换为强口令，敏感配置优先使用配置中心或 Secret 管理。第四，完善可观测与审计：保留平台审计日志与 Kubernetes 审计日志，关注异常登录、批量删除、权限变更等高风险操作。第五，非必要时停用组件：若已使用 CloudOps 统一管理，可在实验演示之外删除 Dashboard 的 admin-user 绑定或直接不部署 Dashboard，减少攻击面。

从网络路径看，外部请求先到达物理主机的映射端口，由主机转发到 `k8s-master` 的 NodePort，再由 kube-proxy 在节点上把 NodePort 流量负载均衡到 Service 后端 Pod。这条路径上的每一跳都可能成为故障点：主机防火墙未放行、映射规则未写入或被清空、节点上的 kube-proxy 规则未同步、Service 选择器与 Pod 标签不匹配、Pod 未就绪被移出 Endpoints。排障时可以从内向外逐跳验证：先在集群内用 `curl` 访问 Service 的 ClusterIP 与端口，再在节点上访问 `NodePort`，最后在外部访问主机映射端口，从而定位断点。若未来改用 Ingress 暴露 Dashboard 或 CloudOps，需要部署 Ingress Controller 并准备受信任证书，Ingress 资源本身只描述路由规则，不负责流量转发；同时应在 Ingress 层增加认证与访问控制，避免把集群管理入口直接暴露给未受控客户端。

还需要强调的是，平台容器的凭据配置同样属于暴露面的一部分。`platform/k8s/platform.yaml` 通过环境变量注入 OpenStack、RabbitMQ、MariaDB 与主机 Agent 的连接信息，这些环境变量在容器内可见；虽然实验仓库中的清单内容仅用于隔离环境，但在实际部署中应使用占位符并在部署时替换，或改为从配置中心与 Secret 注入，避免镜像、清单或日志中残留真实口令。对于 Dashboard 与本平台这类管理入口，建议统一纳入堡垒机或运维网关管理，配合来源 IP 白名单、访问日志与定期凭据轮换，形成完整的访问控制闭环。

需要强调的是，NodePort 的端口范围由 kube-apiserver 的 `--service-node-port-range` 决定，默认 30000 至 32767，30443、30888、30080 均落在该区间内；主机侧映射由 `/etc/openstack-fip-nat.rules` 记录并由 `ovs-provider.service` 开机重放。调整暴露方式时，应同步清理不再使用的映射规则，避免留下"僵尸端口"。

## 23.8 可视化链路故障排查

可视化故障通常表现为"页面打不开""能打开但登录失败""能登录但没有资源"或"资源列表正常但没有用量数据"四类。排查时应先确认网络与端口映射，再确认认证与授权，最后检查具体数据链路。常用检查命令如下：

```bash
# 确认 Dashboard 与 metrics-server 运行状态
kubectl -n kubernetes-dashboard get deploy,pod,svc -o wide
kubectl -n kube-system get deploy,pod,svc -l k8s-app=metrics-server -o wide

# 查看日志定位认证、代理或指标抓取错误
kubectl -n kubernetes-dashboard logs deploy/kubernetes-dashboard --tail=50
kubectl -n kubernetes-dashboard logs deploy/dashboard-metrics-scraper --tail=50
kubectl -n kube-system logs deploy/metrics-server --tail=50

# 校验 Token 身份与权限
kubectl auth can-i list pods --as=system:serviceaccount:kubernetes-dashboard:admin-user
kubectl -n kubernetes-dashboard create token admin-user --duration=2h

# 校验聚合 API 与 kubelet 指标端点
kubectl get apiservice v1beta1.metrics.k8s.io -o yaml | grep -A3 conditions
kubectl get --raw /apis/metrics.k8s.io/v1beta1/nodes
```

对于端口与证书问题，应检查主机侧端口映射是否生效、目标端口是否与 Service 的 NodePort 一致、kube-apiserver 证书的 SAN 是否包含实际访问地址。例如本地 kubeconfig 通过 `192.168.43.5:16443` 访问集群时，配置中设置了 `tls-server-name: 192.168.100.101` 以匹配证书中的服务端名称；若该字段缺失或被修改，就会出现证书校验失败。Dashboard 浏览器端访问自签名证书时，若未信任证书，部分浏览器会阻止 WebSocket 连接，表现为登录后页面一直加载或指标区域空白，此时应检查浏览器控制台与证书状态。

表 23-4 可视化链路常见故障与排查方向

| 故障现象 | 常见原因 | 排查与处理 |
|---|---|---|
| 浏览器无法打开 Dashboard | NodePort 未生效；主机端口映射缺失；防火墙拦截 | 检查 Service 类型与 nodePort；核对 fip-nat 规则；在主机上 curl 测试 |
| 登录提示未授权或无效 Token | Token 过期或被截断；复制时带入换行；ServiceAccount 被删除 | 重新执行 create token；确认 Token 完整；检查 admin-user 与绑定是否存在 |
| 登录成功但列表全部 Forbidden | Token 对应身份缺少 RBAC 权限 | 用 auth can-i 验证权限；检查 RoleBinding/ClusterRoleBinding 的命名空间与主体 |
| Dashboard 无 CPU/内存曲线 | dashboard-metrics-scraper 未就绪；metrics-server 不可用 | 查看 scraper 与 metrics-server 日志；检查 APIService 状态 |
| kubectl top 报 metrics 不可用 | APIService 未 Available；metrics-server 刚启动；kubelet 证书校验失败 | 检查 `v1beta1.metrics.k8s.io` 条件；等待采集周期；核对 `--kubelet-insecure-tls` 参数 |
| CloudOps 节点用量全为 0 | metrics 接口请求失败被静默忽略 | 在平台 Pod 内探测 `/apis/metrics.k8s.io/v1beta1/nodes`；检查平台凭据权限 |
| 页面数据滞后 | metrics-server 采集周期与前端刷新周期叠加 | 对比 kubectl top 与页面时间；必要时手动刷新并等待一个采集周期 |

在排障工具层面，还可以直接通过平台后端暴露的接口交叉验证。例如访问 `/api/monitor/layers` 可同时获取 IaaS、PaaS、SaaS 的聚合视图与错误字段，当 `paas.error` 非空时，说明后端在读取节点、Pod、Deployment 或命名空间时抛出异常，错误摘要会直接指出是连接失败、认证失败还是字段缺失；当 `paas.warning_events` 为空但 `events_error` 非空时，说明问题集中在事件查询链路。对于多集群场景，应确认当前主工作上下文是否为目标集群，而不是只看多集群登记表中的测试结果，因为主工作上下文由 `k8s_client` 的接入优先级决定，与登记表相互独立。这种"接口字段级"的排查方式比反复刷新页面更高效，也便于把结果记录到故障工单中。

浏览器侧的问题也常被误判为集群故障。当 Dashboard 登录后页面元素加载不全时，应打开浏览器开发者工具，查看 Network 面板中请求的状态码与响应体，以及 Console 面板是否有证书错误、跨域错误或脚本异常；若静态资源正常但数据接口返回 401 或 403，问题在凭据或 RBAC；若数据接口超时或 502，问题在 Dashboard 后端到 apiserver 的代理链路；若 WebSocket 连接失败，多见于自签名证书未被信任或代理层不支持升级协议。对于 CloudOps 平台，还应检查登录会话是否过期（会话默认有效期为 24 小时，过期后接口返回未认证错误），以及前端构建产物与后端接口版本是否匹配，例如后端已升级但 `frontend/dist` 未重新构建同步时，页面可能仍调用旧路径或无法解析新字段。通过"浏览器网络请求—平台后端日志—kubectl 原始输出"三者对照，可以快速把问题归位到前端、平台后端或集群本身。

最后需要区分两类"空数据"：一类是集群本身没有产生该类数据，例如新集群尚无事件或没有 Pod 用量；另一类是采集或权限链路失败导致的数据缺失。判断方法是对照 kubectl 与原始 API：若 `kubectl get events` 有数据而页面为空，问题在归档或前端接口；若 `kubectl top nodes` 正常而 CloudOps 节点用量为 0，问题在平台侧的指标请求（通常是权限、网络或字段解析）；若 `kubectl top` 本身报错，则问题集中在 metrics-server 与其 APIService 注册。逐层对照可以避免在错误的方向上反复修改配置。

## 本章小结

本章围绕集群可视化讲解了四类组件的协作关系。Kubernetes Dashboard v2.7.0 通过官方推荐清单部署在 `kubernetes-dashboard` 命名空间，由控制台与 metrics-scraper 两个 Deployment 组成，Service 被改为 NodePort 30443 并经主机映射对外提供访问；用户通过 ServiceAccount Token 登录，Dashboard 将凭据转发给 kube-apiserver 完成认证，再由 RBAC 决定权限，本项目以 `admin-user` 绑定 `cluster-admin` 实现全权限访问。metrics-server v0.7.1 通过 APIService 注册为 `metrics.k8s.io/v1beta1` 聚合 API，周期性从 kubelet 抓取 CPU 与内存用量并在内存中缓存，为 `kubectl top`、HPA 与 Dashboard 提供实时指标。CloudOps 后端直接消费原生 API 与聚合 API，通过 `parse_cpu()`、`parse_mem()` 完成单位换算，按可分配量计算节点百分比，按容器汇总 Pod 用量，并向节点、工作负载、事件与监控总览页面提供数据。安全方面，NodePort 暴露、自签名证书、长期高权限 Token 是主要风险点，应通过限制来源、改用 port-forward 或 Ingress、最小权限与短周期凭据加以缓解；排障时应先区分网络、认证授权与指标链路三类问题，逐层对照 kubectl 与原始 API 输出。

## 思考与实践

1. 说明 Dashboard、metrics-server、Prometheus 与 CloudOps 在可视化体系中的分工，并解释为什么 metrics-server 不能替代 Prometheus。
2. 为什么 CloudOps 计算节点 CPU/内存百分比时以 `allocatable` 而不是 `capacity` 作为分母？如果误用 `capacity` 会产生什么偏差？
3. metrics-server 清单中的 `--kubelet-insecure-tls` 参数解决了什么问题？在生产环境中应如何替代它？
4. 某次登录 Dashboard 后所有资源列表都显示 Forbidden，请给出从 Token、ServiceAccount、RBAC 到 apiserver 认证的完整排查步骤。
5. 实践任务：使用 `kubectl create token` 为 Dashboard 创建一个有效期 2 小时的只读账号，验证其只能查看资源而无法删除 Deployment。
6. 实践任务：在实验环境中停止 metrics-server Pod，观察 `kubectl top`、Dashboard 与 CloudOps 节点页分别出现什么现象，恢复后再验证数据是否重新出现。

