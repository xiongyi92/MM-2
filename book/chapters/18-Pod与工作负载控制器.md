# 第 18 章 Pod 与工作负载控制器

> 所属篇章：第三篇 Kubernetes 容器平台

## 本章导读

集群建成之后，平台上运行的不再是抽象的“容器”，而是被 Kubernetes 对象模型封装过的计算单元：Pod 是最小调度单位，Deployment、StatefulSet、DaemonSet、Job 与 CronJob 是围绕 Pod 生命周期的控制器。日常运维中的绝大多数现象——Pod 起不来、反复重启、更新卡在半途、节点资源不足导致驱逐、删除后仍残留对象——都需要在“Pod 状态机 + 控制器调谐循环 + 资源与驱逐机制”这三条线索里寻找答案。本章以本项目实际部署的两个工作负载为观察对象：一个是部署脚本在 `default` 命名空间创建的 `web`（nginx:alpine 两副本加 NodePort 30080），另一个是 CloudOps 云管平台自身在 `cloudops` 命名空间中的 `cloudops-platform`（单副本、Recreate 策略、绑定控制面节点、配置就绪与存活探针）。同时结合 `platform/backend/k8s_client.py` 与 `k8s_ext.py` 的实现，说明云管平台如何以 REST 方式完成扩缩容、镜像升级、重启与回滚，以及它判断“滚动完成”的依据。

本章学习目标包括：（1）解释 Pod 的组成、共享关系与调度单位属性；（2）描述 Pod 生命周期各阶段与容器状态，掌握三类探针的作用与参数；（3）熟练使用标签与选择器，理解所有者引用与级联删除；（4）说明 Deployment 与 ReplicaSet 的滚动更新机制、版本记录与回滚方式；（5）理解 StatefulSet 的稳定标识与顺序语义，掌握 DaemonSet、Job、CronJob 的适用场景；（6）解释 requests/limits、QoS 类别与节点驱逐的关系，掌握优雅终止流程与工作负载排障方法。

**关键词**：Pod；探针；Deployment；ReplicaSet；滚动更新；StatefulSet；DaemonSet；Job；QoS；驱逐；优雅终止

## 18.1 Pod 模型与运行机制

### 18.1.1 Pod 的组成与共享关系

Pod 是 Kubernetes 中能够被调度、部署、扩缩的最小单元，它由一个或多个容器组成，这些容器共享同一个网络命名空间、IPC 命名空间、UTS 命名空间以及同一组卷。共享网络命名空间意味着 Pod 内所有容器共用 IP 地址与端口空间，容器之间通过 `127.0.0.1` 互访，因此同一 Pod 内两个容器不能监听相同端口；共享卷意味着容器之间可以通过挂载同一卷交换文件，这是“边车（Sidecar）”模式的基础，例如一个容器负责写日志，另一个容器负责把日志目录转发出去。Pod 内各容器仍拥有独立的进程与挂载命名空间，因此进程互不可见、文件系统互不干扰（除共享卷之外）。

从运行时角度看，Pod 的实现依赖第 16 章介绍的 pause 沙箱容器：kubelet 请求运行时先创建沙箱并配置 Pod 的 IP 地址，再把业务容器加入沙箱的命名空间。Pod 中的业务容器在概念上属于“应用容器”，加入沙箱的容器由 CRI 接口的 PodSpec 描述；除此之外还有两类特殊容器：初始化容器（initContainer）在主容器启动之前按声明顺序逐个执行并等待成功，常用于配置预生成、依赖等待、权限初始化；临时容器（ephemeral container）可在 Pod 运行期间注入，用于 `kubectl debug` 一类排障场景，其声明不进入 PodSpec 的常规重启逻辑。

Pod 的资源需求通常由多个字段共同描述：`containers` 定义主容器列表，`initContainers` 定义初始化容器，`volumes` 定义卷，`restartPolicy` 定义重启策略，`serviceAccountName` 指定运行时身份，`nodeSelector`、`affinity`、`tolerations` 影响调度，`securityContext` 定义权限与系统调用约束，`terminationGracePeriodSeconds` 定义终止宽限期，`dnsPolicy` 决定 DNS 配置方式。这些字段在创建后被调度器与 kubelet 消费：调度器只关心与节点选择相关的字段和资源请求，kubelet 关心运行时、卷、探针与资源限制，二者通过 `spec.nodeName` 这个写入点衔接。

### 18.1.2 Pod 不是自愈单位

单独创建的 Pod（裸 Pod）一旦被删除或被节点驱逐就不会被重建，因为集群中没有“应该有多少个”的期望值。要让 Pod 具备自愈能力，必须交给控制器声明副本数。本项目的 `web` 应用通过 Deployment 声明两副本，任何一个 Pod 被删除都会由 ReplicaSet 立即补建，第 16 章图 16-3 之后给出的“删除 Pod 观察自愈”命令正可验证这一点。CloudOps 平台本身同样以 Deployment 方式部署，其 `platform/k8s/platform.yaml` 声明了副本数、更新策略、探针与资源配额，属于一个完整的工作负载定义。只有像调试工具、一次性迁移这类生命周期极短的场景，才会使用裸 Pod；即使在这种情况下，也应记录其创建来源，避免出现“无人管理的僵尸 Pod”占用节点资源。

```yaml
# 本项目测试应用 web（由 deploy-k8s-openstack.sh 第 9 步写入 /root/web-demo.yaml）
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: default
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
      - name: nginx
        image: nginx:alpine
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: default
spec:
  type: NodePort
  selector:
    app: web
  ports:
  - port: 80
    targetPort: 80
    nodePort: 30080
```

## 18.2 Pod 生命周期、探针与重启策略

### 18.2.1 阶段与容器状态

Pod 的 `status.phase` 只有五个取值：Pending 表示 Pod 已被 API 接受但尚未在节点上完成创建（包括调度未完成、镜像未拉取、卷未挂载等前置步骤）；Running 表示 Pod 已绑定到节点且所有容器均已创建，至少一个容器在运行或正在启动/重启；Succeeded 表示所有容器成功结束且不会再重启，常见于 Job；Failed 表示所有容器已结束且至少一个异常结束；Unknown 表示与节点通信失败无法取得状态。除阶段之外，Pod 条件（conditions）提供更细的观测点：PodScheduled 表示已调度、Initialized 表示所有初始化容器已成功、ContainersReady 表示所有容器就绪、Ready 表示 Pod 已可接收流量。对于工程排障而言，阶段与条件的信息量往往不足以定位问题，真正的细节在 `status.containerStatuses` 中：每个容器有 `state`（running、waiting、terminated 三选一）、`lastState`（上一次终止状态）与 `restartCount`。waiting 状态的 `reason` 直接指出等待原因：`ContainerCreating` 表示正在准备沙箱、卷与镜像，`ImagePullBackOff` 表示镜像拉取失败进入退避，`CrashLoopBackOff` 表示容器反复退出进入退避。terminated 状态的 `reason` 常见 `Completed`、`Error`、`OOMKilled`，其中 `OOMKilled` 说明容器触及内存限制被内核终止。

CloudOps 的 Pod 列表逻辑就是对这些字段的工程化归并：`k8s_client.py` 中先取 `phase`，若阶段为 Running 但就绪容器数小于容器总数则显示为 `NotReady`，若任一容器处于 waiting 且带原因则以该原因覆盖显示值。这样处理后，平台页面可以直接展示业务读者关心的 `CrashLoopBackOff`、`ImagePullBackOff`、`NotReady`，而不是笼统的 Running。这也解释了为什么同一问题在 `kubectl` 与平台中看到的描述可能不同：前者展示原始阶段，后者做了面向操作的归并，排障时应以 `kubectl describe pod` 的事件与容器状态为准。

| phase | 含义 | 伴随的典型 reason | 本项目可能出现的场景 |
|---|---|---|---|
| Pending | 尚未完成创建 | Unschedulable、ImagePullBackOff、ContainerCreating | 节点资源不足、控制面污点未容忍、镜像不可达 |
| Running | 已创建并运行 | 就绪容器不足时平台显示 NotReady | 探针未通过、应用启动慢于就绪探针 |
| Succeeded | 全部容器成功退出 | Completed | 一次性任务正常结束 |
| Failed | 至少一个容器异常退出 | Error、OOMKilled | 应用崩溃、内存超限 |
| Unknown | 节点失联无法获知 | NodeLost 等事件 | 虚拟机异常断电、kubelet 停止 |

表 18-1 Pod 阶段与常见原因对照

### 18.2.2 重启策略与退避

`restartPolicy` 在 Pod 级别声明，默认值为 Always，也是 Deployment、ReplicaSet、DaemonSet、StatefulSet 管理的 Pod 唯一允许的取值；Job 允许 OnFailure 或 Never。策略决定“同一 Pod 内容器退出后是否原地重启”：Always 表示无论退出码都重启，OnFailure 表示非零退出才重启，Never 表示不重启。这里的“重启”只发生在容器粒度，Pod 本身不重建，Pod IP 与所在节点保持不变。若重启仍失败，kubelet 采用指数退避，间隔从 10 秒起逐次倍增，上限 5 分钟，并在容器状态中体现为 `CrashLoopBackOff`。退避的存在意味着“容器刚崩了马上又崩”的故障在观察上会表现为重启次数不断增长、等待间隔逐渐拉长，因此排障时应计算出实际启动次数与时间线，而不是只看一个时点的状态。

### 18.2.3 三类探针

探针由 kubelet 从所在节点发起，直接影响 Pod 能否接收流量以及是否需要被重启。存活探针（livenessProbe）判断容器是否处于健康运行状态，连续失败达到阈值后 kubelet 会杀死容器并按重启策略重启；就绪探针（readinessProbe）判断容器是否已准备好处理请求，未就绪的 Pod 会被从对应 Service 的后端列表中摘除，但不会被重启；启动探针（startupProbe）面向启动缓慢的应用，在它成功之前存活探针与就绪探针不会执行，因此可以给应用较长的启动时间而不必牺牲存活检测的灵敏度。三种探针支持相同的检测机制：httpGet 对指定路径与端口发起 HTTP GET，2xx 与 3xx 视为成功；tcpSocket 检查端口能否建立连接；exec 在容器内执行命令并以退出码判定；gRPC 通过 gRPC 健康检查协议探测（1.24 引入）。除 exec 之外，探测由 kubelet 向 Pod IP 发起，因此注意区分“节点发起的探测”与“Pod 内应用自身的健康接口”，二者的网络路径不同。

| 参数 | 默认值 | 作用 | 调优要点 |
|---|---|---|---|
| initialDelaySeconds | 0 | 容器启动后延迟多久开始探测 | 存活探针应大于应用启动时间，否则冷启动即被误杀 |
| periodSeconds | 10 | 探测周期 | 业务高峰时可适度放宽，降低 kubelet 压力 |
| timeoutSeconds | 1 | 单次探测超时 | 依赖外部服务的就绪探针应放宽，避免误判 |
| successThreshold | 1 | 判定成功所需的连续成功次数 | 存活与启动探针必须为 1 |
| failureThreshold | 3 | 判定失败所需的连续失败次数 | 存活探针过小会放大误杀，过大则故障恢复慢 |
| terminationGracePeriodSeconds | 继承 Pod 值 | 探针触发终止时的宽限期 | 需要优雅退出的服务应与应用关闭耗时匹配 |

表 18-2 探针通用参数

本项目的 CloudOps 平台为其主容器配置了基于 HTTP 的两类探针：就绪探针访问 `/api/health` 的 8080 端口，初始延迟 3 秒、周期 10 秒；存活探针同样访问 `/api/health`，初始延迟 15 秒、周期 30 秒。这一设置的思路是：就绪探针要尽早发现服务可用以便接入流量，存活探针则等到应用完成启动后再开始判断，避免早期的短暂不可用被当作故障而反复重启。对于本项目这种运行在无 KVM 虚拟机上的平台，周期放宽还可以减少不必要的探测流量。

```yaml
# platform/k8s/platform.yaml 中 cloudops-platform 的探针片段
readinessProbe:
  httpGet:
    path: /api/health
    port: 8080
  initialDelaySeconds: 3
  periodSeconds: 10
livenessProbe:
  httpGet:
    path: /api/health
    port: 8080
  initialDelaySeconds: 15
  periodSeconds: 30
```

需要提醒的是，探针的 HTTP 请求不携带认证信息，因此应用的健康接口应当免认证且轻量，只检查关键依赖的可用性。若把数据库查询放进存活探针，一旦数据库出现瞬时抖动就会导致所有副本被同时重启，形成雪崩；正确做法是让存活探针只反映进程自身状态，把外部依赖的检查放进就绪探针。这一设计原则与 CloudOps 实现中 `/api/health` 的定位一致。探针配置是否生效，可以从事件中直接观察：存活探针连续失败时，`kubectl describe pod` 的 Events 会出现类似 `Liveness probe failed: HTTP probe failed with statuscode: 404` 或 `Readiness probe failed: dial tcp ...: connect: connection refused` 的记录，据此即可区分是路径写错、端口写错还是应用尚未监听；在容器内以 `curl` 或 `wget` 手工验证同一地址，也能快速排除“探针配置正确但应用确实未就绪”的情形。对于监听地址仅绑定到 `127.0.0.1` 的应用，还需要注意 kubelet 的探测是从节点侧访问 Pod IP，若应用只监听回环地址，探测会失败，此时应将应用监听地址改为 `0.0.0.0` 或使用 exec 方式探测。

## 18.3 标签选择器、所有者引用与对象关系

### 18.3.1 标签与选择器

标签是附加在对象上的键值对，用于选择与分组；注解同样存储键值对，但不参与选择，常用于记录变更原因、配置摘要、平台自定义元数据。Kubernetes 提供两类选择器：基于等值的 `k=v`、`k!=v` 与基于集合的 `k in (v1,v2)`、`k notin (...)`、`exists`。在 API 对象中，Deployment、ReplicaSet、StatefulSet、DaemonSet 的 `spec.selector` 以 `matchLabels` 与 `matchExpressions` 表达；Service 的 `spec.selector` 只支持等值匹配的键值对；`nodeSelector` 是作用在节点标签上的等值约束；字段选择器（field selector）则用于按 `metadata.name`、`status.phase` 等内建字段过滤，例如 `kubectl get pods --field-selector status.phase=Running`。

本项目在多处依赖标签实现关联：`web` 应用的 Deployment、Pod 模板与 Service 都携带 `app: web`，因此 Service 可以通过选择器自动找到后端 Pod；CloudOps 平台的 Deployment、Pod 与 Service 携带 `app: cloudops-platform`；系统组件则以 `k8s-app`、`app` 等标签组织，例如 Dashboard 与 metrics-server 各自的 `k8s-app` 标签。排障时应建立这样的直觉：当一个 Service 没有后端、一个 Deployment 没有接管某个 Pod，第一件要检查的事情就是选择器是否与目标对象的标签完全匹配——少一个标签或键名拼写差异都会导致关联失败且不报错。

### 18.3.2 所有者引用与级联删除

控制器创建子对象时会在子对象的 `metadata.ownerReferences` 中记录父对象的 `apiVersion`、`kind`、`name` 与 `uid`。Deployment 创建 ReplicaSet，ReplicaSet 创建 Pod，形成明确的父子链；垃圾回收控制器按照所有者引用清理孤儿对象，并按 propagationPolicy 决定级联方式：Background 表示先删除父对象再由回收器异步清理子对象，Foreground 表示先带删除标记删除子对象，待子对象清空后父对象才真正消失，Orphan 表示仅删除父对象而保留子对象。理解这一链路解释了若干常见现象：删除 Deployment 后 Pod 会被清理；直接删除 Pod 会被 ReplicaSet 重建；把 Pod 的 `ownerReferences` 去掉就得到“孤儿 Pod”，节点上仍会运行，但不再受控制器管理，成为排查问题的干扰源。

不可变字段是另一条必须记住的约束：Deployment 的 `spec.selector`、StatefulSet 的 `spec.selector` 与 `spec.serviceName` 在创建后不可修改，尝试修改会得到校验错误。这一设计的理由是选择器与所有者关系的语义一旦变动，现有子对象的归属就难以确定，因此 Kubernetes 选择“不可变 + 重建”。`k8s_client.apply_deployment` 在更新已有 Deployment 时特意只提交 `spec.replicas` 与 `spec.template.spec.containers`，注释中写明“避免 selector 不可变问题”，正是对这一约束的工程回避。

```bash
# 选择器的常用写法
kubectl -n default get pods -l app=web -o wide
kubectl -n cloudops get pods -l 'app=cloudops-platform'
kubectl get pods -A --field-selector status.phase=Pending
kubectl get deploy,rs,pod -n default --show-labels

# 查看 ReplicaSet 的模板哈希标签与版本注解（ReplicaSet 名称后缀即 pod-template-hash）
kubectl -n default get rs -o custom-columns=NAME:.metadata.name,REV:.metadata.annotations.deployment\\.kubernetes\\.io/revision,DESIRED:.spec.replicas,READY:.status.readyReplicas
```

## 18.4 Deployment、ReplicaSet 与滚动更新

### 18.4.1 三层对象模型

Deployment 是对“无状态应用副本集合”的声明，它本身不直接管理 Pod，而是管理 ReplicaSet，再由 ReplicaSet 通过选择器管理 Pod。每一轮 Pod 模板变更都会生成一个新的 ReplicaSet，并以 `pod-template-hash` 标签与其名称后缀标识模板版本；旧的 ReplicaSet 不删除，而是把副本数缩到 0 并保留，以便回滚。历史版本数量由 `revisionHistoryLimit` 控制，默认保留 10 个。Deployment 的 `status` 中，`replicas` 是当前存在的 Pod 总数，`updatedReplicas` 是已采用新模板的 Pod 数，`readyReplicas` 是就绪数，`availableReplicas` 是可用数（就绪且超过 minReadySeconds），`observedGeneration` 表示控制器已处理到的对象代数。判断一次更新是否完成，工程上常用的判定是：`observedGeneration` 不小于 `metadata.generation`，且期望副本数等于 `updatedReplicas`、`availableReplicas` 与 `replicas`。CloudOps 的 `deployment_status` 正是按此规则计算 `done` 字段，`wait_rollout` 则每 3 秒轮询一次、持续 240 秒，超时后返回包含期望、就绪、更新、可用与当前镜像的详细信息，供流水线做失败判定与自动回滚决策。

```text
Deployment/web (replicas=2, template v2, generation=3)
 ├── ReplicaSet/web-6f9b8c7d5   [revision=2, 新模板]  desired=2  ready=2
 │     ├── Pod/web-6f9b8c7d5-abc12  node=k8s-worker1  podIP=10.244.x.y
 │     └── Pod/web-6f9b8c7d5-xyz34  node=k8s-worker2  podIP=10.244.x.z
 └── ReplicaSet/web-5d4c3b2a1   [revision=1, 旧模板]  desired=0  （保留用于回滚）

滚动更新过程（maxSurge=1, maxUnavailable=0 时）：
 旧RS 2 → 新RS 0 起步
 ① 新RS 扩到 1（总数 3 ≤ 2+1），等待新 Pod 就绪
 ② 旧RS 缩到 1（可用数不低于 2-0），新RS 再扩到 2
 ③ 旧RS 缩到 0，更新完成
```

图 18-1 Deployment、ReplicaSet、Pod 的层级关系与滚动更新示意

### 18.4.2 更新策略与参数

Deployment 的 `spec.strategy` 支持 RollingUpdate 与 Recreate 两种类型，默认 RollingUpdate。RollingUpdate 由两个参数控制节奏：`maxSurge` 表示更新期间允许超出期望副本数的 Pod 上限（可以是整数或百分比，默认 25%），`maxUnavailable` 表示更新期间允许不可用的 Pod 上限（同样默认 25%，两者不能同时为 0）；此外 `minReadySeconds` 要求新 Pod 就绪后持续稳定该时长才计为可用，`progressDeadlineSeconds` 限定更新无进展的容忍时间，超时后 Deployment 的 Progressing 条件会被置为 False 并给出原因，便于平台据此判定更新失败。Recreate 则先删除全部旧 Pod 再创建新 Pod，更新期间服务完全中断，但能保证新旧版本不重叠运行。

本项目 CloudOps 平台采用 Recreate 策略，这是一个与存储模型直接相关的工程决策。平台清单中主容器通过 hostPath 把宿主机上的 `/opt/cloudops/app` 与 `/opt/cloudops/data` 直接挂载到容器内，数据的后端默认为 SQLite 文件，应用同时监听固定端口；若使用 RollingUpdate，新旧两个 Pod 会在更新期间同时存在并且可能同时读写同一份 SQLite 数据文件，还会争用同一数据目录，风险远大于收益。采用 Recreate 后，更新时先停止旧 Pod 再启动新 Pod，配合单副本与 `nodeSelector: kubernetes.io/hostname: k8s-master`，可以将平台的数据一致性风险控制在最低。这体现了“策略选择应服务于应用的存储与并发模型”的原则：无状态、可水平扩展的服务应选择 RollingUpdate；单实例、共享卷或独占资源的服务应选择 Recreate 或主动使用 StatefulSet 类控制器。

```bash
# 常用更新与观察命令
kubectl -n default set image deploy/web nginx=nginx:1.27-alpine
kubectl -n default rollout status deploy/web --timeout=180s
kubectl -n default rollout history deploy/web
kubectl -n default annotate deploy/web kubernetes.io/change-cause="upgrade nginx to 1.27-alpine"
kubectl -n default rollout restart deploy/web          # 通过 restartedAt 注解触发新模板
kubectl -n default rollout undo deploy/web             # 回滚到上一版本（旧 ReplicaSet）
kubectl -n default scale deploy/web --replicas=3
kubectl -n default describe deploy/web | tail -20      # 查看 Conditions 与 Events
```

当滚动更新长时间无法完成时，`rollout status` 会持续输出“Waiting for deployment ... rollout to finish”，此时应转向观察 Conditions：Progressing 条件若变为 False 并带有 `ProgressDeadlineExceeded` 原因，说明控制器在 `progressDeadlineSeconds`（默认 600 秒）内未观察到进展，通常意味着新 ReplicaSet 的 Pod 无法就绪——可能是镜像地址错误、资源不足无法调度、就绪探针永不通过或节点被污点隔离。定位方法是直接查看新 ReplicaSet 下的 Pod 事件与日志，而不是反复执行 `rollout status`；在确认新版本不可用时，执行 `rollout undo` 回到上一版本即可恢复服务，同时保留失败现场供后续分析。若更新本身不需要修改模板（例如仅希望触发重建），`rollout restart` 通过写入 `kubectl.kubernetes.io/restartedAt` 注解改变模板哈希，行为与修改镜像一致，但不会改变实际运行参数，适合在配置挂载为 ConfigMap 且需要重新加载时使用。

### 18.4.3 CloudOps 对 Deployment 的操作与回滚实现

`k8s_client.py` 中对 Deployment 的写操作都采用最小补丁：`scale` 只修改 `spec.replicas`；`update_image` 先读取当前清单，取第一个容器（或指定容器）后只提交 `containers` 中该容器的 `name` 与 `image`；`restart` 在 Pod 模板上写入 `kubectl.kubernetes.io/restartedAt` 注解，使模板哈希变化从而创建新 ReplicaSet，这与 `kubectl rollout restart` 的机制一致；`apply_deployment` 在创建时还会填入默认资源配额 `requests: 20m/32Mi` 与 `limits: 500m/256Mi`，避免平台创建的应用没有任何资源约束而影响节点稳定性。

回滚方面，`k8s_ext.py` 的 `deployment_revisions` 以 `labelSelector=app=<name>` 列出 ReplicaSet，再按 Deployment 的 `spec.selector.matchLabels` 过滤，提取每个 ReplicaSet 的 revision 注解、镜像、副本数与 `kubernetes.io/change-cause`；`rollout_undo` 的实现是找到目标 revision 对应 ReplicaSet 的镜像，然后调用 `update_image` 把当前 Deployment 的镜像切换过去，使更新重新触发一次滚动。这一实现与 `kubectl rollout undo`（直接回退到旧模板）在语义上有细微差别：平台的做法是“以历史镜像发起一次新的前向更新”，旧版本记录会以新 revision 的形式出现，而 kubectl 的撤销会把旧 ReplicaSet 重新扩起来并消耗上一 revision。两者的最终效果都是运行历史版本的镜像，但审计记录不同，读者在阅读第 40 章流水线时应注意这一点。对于 StatefulSet，`rollout_history_all` 只返回一条伪历史记录（其镜像来自当前模板，并附 `currentRevision` 与 `updateRevision`），因为 StatefulSet 的版本管理依赖 ControllerRevision，平台当前未做逐版本展开，这是已知的实现范围边界。

## 18.5 StatefulSet 与有状态工作负载

StatefulSet 解决的是“需要稳定身份与稳定存储的副本集合”问题。与 Deployment 相比，它有三个本质差异。第一是稳定的网络标识：StatefulSet 要求配合一个 Headless Service（`clusterIP: None`）声明 `serviceName`，每个 Pod 按序号获得确定性名称，如 `mysql-0`、`mysql-1`，并拥有稳定 DNS 名 `mysql-0.<serviceName>.<namespace>.svc.cluster.local`，即使 Pod 被重建，名称与 DNS 名也保持不变。第二是稳定的存储：通过 `volumeClaimTemplates` 为每个 Pod 声明专属 PVC，PVC 名称为“模板名-StatefulSet 名-序号”，Pod 重建后仍绑定原来的卷，数据得以保留。第三是有序的创建、扩缩与滚动：默认的 OrderedReady 策略下，Pod 按序号从小到大依次创建，前一个 Ready 之后才开始下一个；缩容时逆序；滚动更新时按序号从大到小逐个进行，并由 `partition` 字段支持灰度（只更新序号大于等于 partition 的 Pod）。这些特性使 StatefulSet 适合数据库、消息队列、分布式协调服务等对身份与顺序有要求的有状态应用。需要注意的是 StatefulSet 本身不保证高可用与共识，它提供的是稳定身份，副本间的数据同步与故障切换仍由应用自身（例如主从复制或 Raft）完成。

```yaml
# StatefulSet 最小骨架（Headless Service 与 volumeClaimTemplates）
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: db
  namespace: demo
spec:
  serviceName: db-headless
  replicas: 2
  selector:
    matchLabels: { app: db }
  template:
    metadata:
      labels: { app: db }
    spec:
      containers:
      - name: mysql
        image: mysql:8.0
        ports:
        - containerPort: 3306
        volumeMounts:
        - name: data
          mountPath: /var/lib/mysql
  volumeClaimTemplates:
  - metadata:
      name: data
    spec:
      accessModes: ["ReadWriteOnce"]
      resources:
        requests:
          storage: 5Gi
---
apiVersion: v1
kind: Service
metadata:
  name: db-headless
  namespace: demo
spec:
  clusterIP: None
  selector: { app: db }
  ports:
  - port: 3306
    targetPort: 3306
```

上例中的 PVC 若未指定 `storageClassName`，需要集群存在默认 StorageClass 才能动态供给；本实验环境未部署存储驱动，平台清单采用 hostPath 卷正是为了避免依赖动态存储，这一点在规划有状态服务时应予考虑。存储与调度的完整讨论留待第 21 章展开，本章关注控制器语义。CloudOps 的 `k8s_ext.py` 对 StatefulSet 提供了列表、读取、扩缩容、修改镜像、重启、删除与等待就绪等操作，其等待逻辑与 Deployment 类似，额外检查 `updateRevision` 与 `currentRevision` 是否一致，以确认滚动更新已完成。在使用 StatefulSet 时还有两点生命周期细节需要留意：其一，删除 StatefulSet 对象默认不会删除由 `volumeClaimTemplates` 创建的 PVC，这是为了防止误删数据，重建同名 StatefulSet 时新 Pod 会重新绑定到原有 PVC，如需彻底清理应手工删除对应 PVC；其二，缩容时被删除的高序号 Pod 所对应的 PVC 同样保留，再次扩容时新 Pod 会沿用旧数据，这在“扩缩容即清空状态”的场景下可能造成意外，需要在运维规范中明确 PVC 的回收责任。

## 18.6 DaemonSet、Job 与 CronJob

### 18.6.1 DaemonSet：每个节点一个实例

DaemonSet 保证在集群中符合条件的节点上各运行一个 Pod 副本，节点加入时自动补充、节点移除时自动清理。它适用于“节点级守护进程”类负载：网络插件（Flannel）、服务代理（kube-proxy）、日志采集代理、节点指标采集器都属于这一范畴。自 Kubernetes 1.12 起，DaemonSet 的 Pod 由默认调度器调度，通过节点亲和性与节点名绑定，因此同样遵循资源请求、污点与容忍等调度规则，不再绕过调度器。DaemonSet 的更新策略有两种：RollingUpdate 在每个节点上逐个替换 Pod，`maxUnavailable` 默认值为 1，可设为百分比；OnDelete 则要求手工删除旧 Pod 后才创建新 Pod，适用于需要人工控制节奏的节点级组件。

本项目中，`kube-system` 命名空间下的 `kube-proxy` 与 `kube-flannel` 命名空间下的 `kube-flannel-ds` 都是 DaemonSet。两者都在三台节点上各有一个 Pod，验证输出中“3 个 kube-proxy”“3 个 flannel”即来源于此。Flannel 的 DaemonSet 需要容忍控制面污点才能在 master 上运行，其清单中的 tolerations 对 `node-role.kubernetes.io/control-plane:NoSchedule` 与多种节点异常污点做了声明；这也是为什么本项目集群中控制面节点同样运行了 Flannel 与 kube-proxy。编排节点级组件时有一个常见误区：DaemonSet 只保证“每个合格节点一个”，并不保证这些节点上的 Pod 就绪；若需要滚动更新时先检查新 Pod 是否就绪再继续下一个节点，应确保 Readiness 探针存在并使 `maxUnavailable` 足够小，否则可能出现全部节点组件同时异常的情况。在生产环境中，节点级组件还会与“节点故障时的容忍时间”配合（例如 not-ready 污点自动执行的容忍秒数），本项目保持默认值，未做额外调优。

### 18.6.2 Job 与 CronJob：批处理与定时任务

Job 管理“运行至完成”的 Pod。与长期运行的服务不同，Job 的 Pod 在完成工作后以退出码 0 结束并进入 Succeeded 阶段，不再重启。Job 的常用字段包括：`completions` 表示需要成功完成的 Pod 总数，`parallelism` 表示允许并发运行的 Pod 数上限，`backoffLimit` 表示失败重试上限（默认 6），`activeDeadlineSeconds` 限制整个 Job 的最长运行时间，`ttlSecondsAfterFinished` 在完成后自动清理 Job 对象及其 Pod。Job 的 `restartPolicy` 只能为 OnFailure 或 Never，前者在同一 Pod 内重启，后者会创建新的 Pod。排障时可以观察 Job 的 `status.active`、`status.succeeded`、`status.failed` 与 Conditions，并关注 Pod 的终止原因与日志；若 Job 的 Pod 反复失败，达到 `backoffLimit` 后 Job 会被标记为 Failed，且不再重试。

CronJob 在 Job 之上按 cron 表达式定时创建 Job，其 `jobTemplate` 描述 Job 模板，`schedule` 使用标准 cron 语法，`concurrencyPolicy` 决定并发策略：Allow 允许上一次未结束时再启动新任务，Forbid 跳过本次调度，Replace 终止旧任务后启动新任务；`startingDeadlineSeconds` 限定调度延迟容忍，`successfulJobsHistoryLimit` 与 `failedJobsHistoryLimit` 控制保留的历史 Job 数量（默认分别为 3 与 1）。CronJob 的调度由 kube-controller-manager 中的定时任务控制器完成，其时间基准取控制面节点时间，因此节点时间偏差会直接影响触发时刻，这一点在做定时备份、定时清理与定时统计时应予关注；若环境采用实验化的手动时钟，触发行为可能与预期不符。

CloudOps 的通用资源映射 `KIND_MAP` 已经为 `Job` 与 `CronJob` 注册了 `batch/v1` 的列表与命名空间路径（以及 `Ingress`、`NetworkPolicy`、`HorizontalPodAutoscaler`、`StorageClass` 等类型），因此平台可以通过统一的“资源 apply/patch/delete”接口操作这两类对象；需要说明的是，当前项目清单中实际部署的定时任务类对象为零，这一能力属于平台扩展面而非本实验环境已运行的功能。若后续需要在平台上引入数据库定时备份、证书巡检或数据清理，可直接用 CronJob 承载并把日志接入统一日志中心。

| 控制器 | 管理对象 | 典型场景 | 关键字段 | 本项目中实例 |
|---|---|---|---|---|
| Deployment | ReplicaSet → Pod | 无状态服务、Web API | replicas、strategy、maxSurge、maxUnavailable | `default/web`、`cloudops/cloudops-platform` |
| StatefulSet | 带序号的 Pod + PVC | 数据库、消息队列、协调服务 | serviceName、volumeClaimTemplates、partition | 未部署（平台已支持操作） |
| DaemonSet | 每节点一个 Pod | CNI、kube-proxy、日志与指标采集 | updateStrategy、tolerations | `kube-flannel/kube-flannel-ds`、`kube-system/kube-proxy` |
| Job | 运行至完成的 Pod | 数据迁移、一次性计算 | completions、parallelism、backoffLimit | 未部署（平台已支持操作） |
| CronJob | 定时创建的 Job | 定时备份、定时巡检 | schedule、concurrencyPolicy、historyLimit | 未部署（平台已支持操作） |

表 18-3 五类工作负载控制器对比

## 18.7 资源 requests/limits、QoS 与节点驱逐

### 18.7.1 requests 与 limits 的语义差别

容器资源声明分为 requests 与 limits 两组。requests 是“调度预留”，调度器据此判断节点是否有足够可分配资源，只有请求总量不超过节点 Allocatable 的 Pod 才能放上去；limits 是“运行上限”，由运行时写入 cgroup 生效。两类资源的行为并不对称：CPU 是压缩型资源，超出请求但未超限时仍可继续使用空闲 CPU，达到 limits 后被 CFS 配额节流（表现为响应变慢而非被杀）；内存是不可压缩型资源，超限会触发 cgroup 级 OOM Killer，容器被杀死并记为 `OOMKilled`。因此对延迟敏感的服务，应给出与 limits 接近或相等的 requests，避免“请求很低、抢占式使用”的 Pod 在高峰被节流；对内存敏感的服务，limits 应留出余量，过紧的限制会导致应用在正常负载下被误杀。

资源量的书写单位也是工程细节：CPU 以核为单位，允许小数或毫后缀，如 `0.5` 等价于 `500m`，`100n` 表示十亿分之一核；内存以字节为基准，支持二进制后缀 `Ki`、`Mi`、`Gi`、`Ti` 与十进制后缀 `K`、`M`、`G`、`T`，两者存在约 2.4%（1024 与 1000 的比值）差异，配额核算时应统一口径。CloudOps 的 `parse_cpu` 与 `parse_mem` 正是为此而写：前者把 `m`、`n` 换算为核，后者按后缀累乘为字节，再与 kubelet 上报的可分配量相除，得到节点与 Pod 的占用率，供 `/paas/nodes` 与监控层展示。

```yaml
# 资源声明示例：本项目 CloudOps 平台的资源配置
resources:
  requests:
    cpu: 50m
    memory: 96Mi
  limits:
    cpu: 500m
    memory: 384Mi

# 平台 apply_deployment 创建应用时填入的默认资源（k8s_client.py）
# requests: {cpu: 20m, memory: 32Mi}；limits: {cpu: 500m, memory: 256Mi}
```

### 18.7.2 QoS 类别与 OOM 评分

Kubernetes 根据容器的资源声明为 Pod 分配三种服务质量（QoS）类别。Guaranteed 要求 Pod 内每个容器都同时设置了 CPU 与内存的 requests 与 limits，且二者相等；Burstable 表示至少有一个容器设置了 requests 或 limits 但未达到 Guaranteed 条件，绝大多数业务 Pod 属于此类；BestEffort 表示所有容器都没有设置任何 requests 与 limits。QoS 直接影响节点压力下容器的 OOM 评分与驱逐优先级：内存紧张时内核杀死容器时，BestEffort 容器的 OOM 评分最高、最先被杀；Burstable 中超出 requests 越多的容器评分越高；Guaranteed 容器评分最低。cgroup 层次也按 QoS 组织，kubelet 在 `kubepods.slice` 下建立 `kubepods-besteffort.slice`、`kubepods-burstable.slice`、`kubepods-guaranteed.slice` 三个父 slice，容器再按 Pod 挂载到对应的 Pod 级 slice 下。理解这一点，当节点内存告警时就能预判哪些业务会先受影响，进而提前调整资源声明或迁移负载。

| QoS 类别 | 判定规则 | 驱逐优先级 | 典型使用者 |
|---|---|---|---|
| Guaranteed | 所有容器 CPU 与内存均设置 requests=limits | 最低（最后被驱逐） | 核心数据库、关键中间件 |
| Burstable | 设置了部分 requests/limits 但不满足 Guaranteed | 中等，超出 requests 越多越靠前 | 大多数业务服务、CloudOps 平台 |
| BestEffort | 所有容器均未设置 requests 与 limits | 最高（最先被驱逐） | 临时测试 Pod、调试工具 |

表 18-4 QoS 类别与驱逐优先级

### 18.7.3 节点可分配量、驱逐与配额

节点 Capacity 是节点上报的总资源，Allocatable 则是扣除 kube-reserved、system-reserved 与 evictionHard 预留后的可分配量，调度器只使用 Allocatable 判断能否容纳 Pod。以本项目的 2 vCPU / 2 GB 节点为例，`kubectl describe node` 中 Capacity 与 Allocatable 的 CPU 均为 2，而内存可分配量会略低于 2 GB 总量，这部分差额就是系统预留；CloudOps 的节点页面以 `allocatable` 作为分母计算占用率，而不是 Capacity，避免了分母偏大导致占用率被低估。当节点资源使用接近阈值时，kubelet 依据驱逐信号（如 memory.available、nodefs.available、imagefs.available、pid.available）开始驱逐 Pod：硬阈值立即触发，软阈值在宽限期内持续超限后触发；驱逐顺序按“BestEffort 优先、Burstable 超出请求多者优先、Guaranteed 最后”排序，并参考优先级类。被驱逐的 Pod 会在事件中记录 `Evicted` 原因与具体信号，例如节点磁盘可用率低于阈值时会记录磁盘压力信息，这与第 16 章提到的 20 GB 磁盘上限风险相呼应。

```bash
# 查看节点的容量、可分配量与已分配请求
kubectl describe node k8s-worker1 | sed -n '/Allocatable/,/Events/p'
kubectl describe node k8s-worker1 | grep -A10 "Allocated resources"
# 查看各 Pod 的 QoS 类别与资源声明
kubectl -n cloudops get pod -l app=cloudops-platform \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.qosClass}{"\t"}{.spec.containers[0].resources}{"\n"}{end}'
# 查看最近一次被驱逐的 Pod 与事件
kubectl get events -A --field-selector reason=Evicted
```

命名空间层面的治理则通过 ResourceQuota 与 LimitRange 实现：ResourceQuota 限制一个命名空间中可声明的资源总量、对象数量与 Pod 数量，并由准入控制器在创建时校验；LimitRange 为未声明资源的容器提供默认 requests/limits 并限定单项的上下界。CloudOps 多租户项目空间正是把“项目配额”映射为命名空间的 ResourceQuota 来落地的，这一机制将在第 46 章与配额管理一起展开。对于单实例、固定节点的平台组件，配额的意义在于防止误操作或批处理任务挤占控制面节点资源；本项目由于控制面与平台组件同处 master 节点，更应通过明确的 requests 与合理的 limits 限制平台自身的资源占用，其实例中 50m/96Mi 与 500m/384Mi 的声明就是这一考虑的结果。

## 18.8 优雅终止与工作负载排障

### 18.8.1 终止流程与宽限期

删除一个 Pod 时，apiserver 先在其上写入 `deletionTimestamp` 与宽限期，随后多个动作并行发生：EndpointSlice 控制器把该 Pod 标记为未就绪并从 Service 后端移除，使其不再接收新流量；kubelet 在节点上执行终止流程，先运行 `preStop` 钩子（exec 或 httpGet），再向容器主进程（PID 1）发送 SIGTERM，等待 `terminationGracePeriodSeconds`（默认 30 秒）；若超过宽限期进程仍未退出，kubelet 发送 SIGKILL 强制终止；最后 kubelet 向 apiserver 报告终止完成，Pod 对象被移除，ReplicaSet 减少计数并在需要时创建替代 Pod。这一流程中有两个常被忽略的细节：其一，从后端移除与进程收到 SIGTERM 是并行的，存在短暂的“流量仍被转发到已开始终止的容器”窗口，因此需要无损下线的服务应配置 preStop 钩子（如 sleep 数秒或等待连接排空），让 kubelet 的 SIGTERM 晚于后端摘除生效；其二，`terminationGracePeriodSeconds` 必须大于应用的排空耗时，否则 SIGKILL 会直接切断正在处理的请求。

容器内的 PID 1 是否处理 SIGTERM 取决于镜像的启动方式。以 shell 形式（如 `CMD python app.py`）启动时，PID 1 是 shell，信号不会自动转发给子进程，表现为终止时先卡满宽限期再由 SIGKILL 杀掉；采用 exec 形式（如 `command: ["python3", "/app/backend/server.py"]`）则 PID 1 直接是应用进程，能收到 SIGTERM 并按需退出。本项目的 CloudOps 平台清单正是采用 exec 形式的 `command` 字段启动 Python 后端，具备优雅退出的前提条件。对于挂载 hostPath 且以 SQLite 为存储后端的单实例应用，优雅终止尤为重要：SIGKILL 可能使写入中的数据库文件处于不一致状态，而 Recreate 策略与充足的宽限期把这一风险降到最低。

```text
kubectl delete pod / Deployment 缩容 / 节点驱逐
        │
        ▼  apiserver: 写入 deletionTimestamp（宽限期 T）
        ├──────────────► EndpointSlice: Pod 标记未就绪，从 Service 后端摘除（新流量止步）
        ▼  kubelet 开始终止
   ① preStop 钩子（exec / httpGet，可 sleep 等待摘除生效）
   ② SIGTERM → 容器 PID 1（应用自行排空、关闭连接、落盘）
   ③ 进程退出 → kubelet 上报，Pod 删除，ReplicaSet 补建新 Pod
   ④ 超过宽限期仍未退出 → SIGKILL（强制），可能丢数据
```

图 18-2 Pod 终止流程与关键时间窗

### 18.8.2 常见状态的排障路径

工作负载排障遵循“看状态、看事件、看日志、看资源”的顺序。状态来自 `kubectl get pods` 的 STATUS 列与 `kubectl describe pod` 的容器状态，事件来自 `kubectl describe` 末尾的 Events 或 `kubectl get events`，日志来自 `kubectl logs`（容器已重启时用 `--previous` 查看上一次），资源来自 `kubectl describe node` 与 `kubectl top`。下表按常见现象整理排查要点。

| 现象 | 首先查看 | 常见原因 | 处置方向 |
|---|---|---|---|
| Pending | `describe pod` 的 Events（FailedScheduling） | 资源不足、nodeSelector/污点不匹配、PVC 未绑定 | 调整请求、补标签或容忍、检查存储供应 |
| ContainerCreating / ImagePullBackOff | Events 中拉取错误；`crictl pull` | 镜像名错误、网络不可达、镜像仓库配置问题 | 修正镜像、检查 containerd 解析与凭据 |
| CrashLoopBackOff | `logs --previous`、退出码、`lastState` | 启动参数错误、依赖不可用、配置缺失 | 修正应用或配置；必要时用启动探针争取启动时间 |
| OOMKilled | `describe pod` 中 reason、`dmesg` | 内存 limits 过小、应用内存泄漏 | 提高 limits 或修复泄漏；复核 QoS |
| Running 但 NotReady | `describe pod` 就绪探针失败事件 | 探针路径/端口错误、应用未就绪、依赖慢 | 修正探针配置、优化启动流程 |
| Evicted | 事件中驱逐信号与 Message | 节点内存/磁盘压力 | 释放节点资源、调整请求、清理镜像与日志 |
| 滚动更新卡住 | `rollout status`、`describe deploy` 的 Conditions | 新版本起不来、maxSurge/maxUnavailable 限制、镜像错误 | 查看新 RS 的 Pod 事件，必要时回滚 |
| 删除后长期 Terminating | `describe pod` 的 finalizers 与 Events | finalizer 阻塞、节点失联、mount 残留 | 清理控制器、恢复节点、核对卷挂载 |
| 访问 Service 无响应 | `get endpoints/endpointslice`、Pod 就绪状态 | 选择器不匹配、Pod 未 Ready、targetPort 错误 | 修正标签或端口，先保证后端就绪 |

表 18-5 工作负载常见现象与排障路径

CloudOps 平台的事件持久化机制为这类排障提供了历史证据。Kubernetes 事件默认由 apiserver 保留约一小时，若故障发生在夜间或需要回溯“两次升级之间发生过什么”，实时事件可能已被清理。平台通过 `sampler.py` 后台线程每 30 秒抓取集群事件，按“命名空间 + 对象 + 原因 + 消息”聚合 upsert 到 `k8s_event_history` 表，查询接口优先返回历史并按最近出现时间倒序，页面 `/paas/events` 支持按类型与关键字筛选，保留期由 `K8S_EVENT_RETENTION_DAYS` 控制（默认 7 天）。这一设计与 `kubectl get events --sort-by=.lastTimestamp` 形成互补：前者提供跨重启的历史轨迹，后者提供当前时刻的即时视图。

```bash
# 排障常用命令组合
kubectl -n default describe pod -l app=web | sed -n '/Events/,$p'
kubectl -n cloudops logs deploy/cloudops-platform --tail=100
kubectl -n cloudops logs deploy/cloudops-platform --previous --tail=100
kubectl -n cloudops get pod -l app=cloudops-platform \
  -o jsonpath='{range .items[*].status.containerStatuses[*]}{.name}{" restarts="}{.restartCount}{" last="}{.lastState.terminated.reason}{"\n"}{end}'
kubectl -n cloudops rollout status deploy/cloudops-platform --timeout=60s
kubectl get events -A --sort-by=.lastTimestamp | tail -30
kubectl top pod -A --sort-by=memory | head -10
```

需要强调的是，排障时不要急于“重启或重建”。Kubernetes 的控制器具备自愈能力，多数临时性故障（依赖瞬时不可达、节点短暂压力）会在数次重试后自行恢复；真正需要人工介入的是配置性、容量性与代码性缺陷。判断的方法是看事件是否在重复出现、看重启次数是否持续增长、看 Pending 是否伴随调度失败的具体原因。平台侧页面中的 Pod 状态、事件历史与资源占用三组信息，正是按这一判断路径组织的。

## 本章小结

本章围绕 Pod 与工作负载控制器建立了从对象模型到运行语义的完整认识。Pod 是调度与运行的最小单元，通过 pause 沙箱共享网络与 IPC 命名空间，共享卷连接同 Pod 容器；裸 Pod 不具备自愈能力，必须由控制器声明期望副本数。Pod 的阶段、条件与容器状态共同描述其运行状况，waiting 与 terminated 的原因字段是排障的首要入口；存活、就绪与启动三类探针分别服务于重启决策、流量接入与慢启动保护，本项目 CloudOps 平台以 HTTP 探针访问 `/api/health`，并为就绪与存活设置了不同的延迟与周期。标签与选择器把控制器、Service 与 Pod 关联起来，所有者引用与级联删除解释了对象清理的行为，选择器的不可变约束则约束了平台更新 Deployment 的方式。Deployment 通过 ReplicaSet 实现滚动更新与历史保留，maxSurge、maxUnavailable、progressDeadlineSeconds 决定更新节奏与失败判定；CloudOps 平台以最小补丁完成扩缩容、镜像升级与重启，并以 observedGeneration 与副本计数判断更新是否完成，其回滚逻辑选取历史版本的镜像发起新的前向更新。StatefulSet 提供稳定标识与稳定存储，DaemonSet 覆盖节点级守护场景，Job 与 CronJob 面向批处理与定时任务。资源管理方面，requests 决定调度、limits 决定运行时上限，QoS 类别影响 OOM 评分与驱逐顺序，节点可分配量与驱逐信号是容量规划的输入。最后，优雅终止依赖 preStop、SIGTERM 处理与足够的宽限期，排障应遵循看状态、看事件、看日志、看资源的顺序，并结合平台的事件持久化形成可回溯的证据链。

## 思考与实践

1. 查看 `web` 与 `cloudops-platform` 两个 Deployment 的 YAML，比较两者的更新策略、副本数、探针与资源配置差异，说明 CloudOps 平台选择 Recreate 策略的两个理由。
2. 在一次测试中把 `web` 的 `livenessProbe` 配置为访问不存在的路径，观察容器重启计数与 `CrashLoopBackOff` 的出现过程；再改回正确配置，记录从故障到恢复的时间线，并解释退避机制的作用。
3. 在 `default` 命名空间为 `web` 编写一个 StatefulSet 替代方案（含 Headless Service 与 volumeClaimTemplates），说明在没有动态存储供应的本实验环境中该方案会遇到什么问题，可采取哪些变通。
4. 使用 `kubectl describe node k8s-worker1` 计算该节点当前已分配的 CPU requests 与内存 requests 总和，判断还能容纳多少个 `requests.cpu=100m、requests.memory=128Mi` 的 Pod；若把该 Pod 的 limits 设为 `500m/256Mi`，会触发什么样的运行时行为差异。
5. 选择一个由 Deployment 管理的 Pod 执行删除，提前打开 `kubectl get pods -w` 与 `kubectl get endpointslice -w`，记录“后端摘除—容器终止—新 Pod 就绪—重新加入后端”的先后顺序，并说明 preStop 钩子在其中能起到什么作用。
6. 结合 `platform/backend/k8s_ext.py` 的 `deployment_revisions` 与 `rollout_undo`，分析“回滚”为何会产生新的 revision 记录；若你希望实现与 `kubectl rollout undo` 完全等价的语义，应如何在平台侧调用 API 或引入哪些对象。