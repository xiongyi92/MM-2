# 第 29 章 Alertmanager 告警治理

> 所属篇章：第四篇 可观测性体系（第 26–31 章）

## 本章导读

Prometheus 负责判断“条件是否满足”，Alertmanager 负责决定“这条告警要不要通知、通知给谁、什么时候通知、以什么频率重复通知”。二者职责分离是 Prometheus 生态的重要设计：规则评估关注指标与阈值，告警治理关注通知的聚合、去重、抑制、静默与路由。没有 Alertmanager，每条告警都会变成一条孤立通知，运维人员很快会被重复、关联、瞬时的消息淹没；有了 Alertmanager，告警可以按 `alertname` 与 `instance` 分组，等待一段时间合并同类项，按照严重级别路由到不同接收器，在维护窗口内静默，在上游故障时抑制下游连锁告警，从而把“告警数量”转化为“可处理的事件”。

本项目部署 Alertmanager 0.26.0，监听 9093 端口，配置文件为 `/etc/prometheus/alertmanager.yml`，数据目录为 `/var/lib/prometheus/alertmanager`，由 systemd 单元 `alertmanager.service` 管理。当前配置采用最简形式：全局 `resolve_timeout: 5m`，默认路由接收器 `default`，`group_by: ['alertname', 'instance']`，`group_wait: 30s`、`group_interval: 5m`、`repeat_interval: 4h`，未配置外部通知渠道与抑制规则，告警主要在 9093 的 Web UI 与 CloudOps 平台的告警管理页面查看。CloudOps 通过 Alertmanager API v2 读取告警、静默与状态，提供告警列表、状态标记（Firing、已静默、已抑制）、静默创建与删除、告警历史归档与通知联动。本章将从 Alertmanager 的架构与告警生命周期入手，讲解路由树、分组策略、抑制规则、静默、Gossip 高可用、Webhook/Email 集成、CloudOps 告警接口以及通知降噪的工程实践。

**学习目标：**

1. 理解 Prometheus 与 Alertmanager 的职责边界与告警状态流转。
2. 掌握 Alertmanager 0.26.0 的组件架构、API 与配置文件结构。
3. 掌握路由树、`group_by`、`group_wait`、`group_interval`、`repeat_interval` 的语义。
4. 理解 `inhibit_rules` 与静默的差异及适用场景。
5. 理解 Alertmanager 高可用的 Gossip 集群机制与限制。
6. 掌握 Webhook/Email 接收器配置与 CloudOps 告警查询、静默接口。
7. 能够设计降噪策略并排查告警不触发、不通知、不恢复等问题。

**关键词：** Alertmanager；路由树；分组；抑制；静默；Gossip；Webhook；Email；降噪；CloudOps

## 29.1 告警生命周期与职责边界

要理解 Alertmanager，首先需要厘清一条告警从产生到恢复的完整生命周期。Prometheus 按 `evaluation_interval` 周期求值告警规则：当表达式返回某条序列时，对应告警实例进入 pending 状态；持续满足 `for` 时长后进入 firing 状态，并通过通知模块发送给 Alertmanager。发送的告警包含标签集合（其中 `alertname` 为告警名称，另有 `severity`、`instance`、`job` 等）、注解（`summary`、`description`）、`startsAt` 与 `endsAt`。当表达式不再返回该序列时，Prometheus 将该告警标记为 resolved，并以 `endsAt` 为恢复时间再次发送给 Alertmanager；对于仍在 firing 的告警，Prometheus 会持续发送更新，以保证 Alertmanager 侧的告警状态与 Prometheus 一致。

Alertmanager 收到告警后，并不会立即发送通知。它先根据路由规则找到目标接收器，再通过抑制规则判断该告警是否被其他告警抑制，通过静默规则判断是否处于静默窗口，然后将剩余告警放入分组等待队列。对于每个分组，Alertmanager 在首次收到告警后等待 `group_wait` 时间，把同一时间窗口内到达的同类告警合并为一条通知；之后在 `group_interval` 内如果有新告警加入或状态变化，会再次发送更新；如果分组持续处于 firing 状态且没有变化，则按 `repeat_interval` 周期性重复通知，提醒运维人员仍有未处理告警。当归组中所有告警都恢复且超过 `resolve_timeout` 后，Alertmanager 认为该告警已失效，发送恢复通知并结束该分组。

由此可以明确职责边界：Prometheus 负责“事实判断”，包括阈值、持续时间、指标缺失与序列陈旧；Alertmanager 负责“通知治理”，包括分组、去重、抑制、静默、路由与发送。二者通过 HTTP API 解耦，Prometheus 只需要知道 Alertmanager 地址，Alertmanager 不需要了解 PromQL。这种解耦带来的直接好处是，可以独立调整通知策略而不改动规则表达式，也可以在多个 Prometheus 实例前共享同一套 Alertmanager 集群。需要注意的是，Alertmanager 的静默与抑制只影响通知，不会改变 Prometheus 侧告警的 firing 状态；因此在 Prometheus `/api/v1/alerts` 中仍能看到告警，只是在 Alertmanager 侧被标记为 silenced 或 inhibited。CloudOps 的 `prom_client.am_alerts()` 正是通过读取 Alertmanager 返回的 `status.silencedBy` 与 `status.inhibitedBy` 字段，把告警归一化为 `silenced` 与 `inhibited` 布尔值，前端据此显示“已静默”“已抑制”状态。

| 阶段 | 负责组件 | 状态/动作 | 关键参数 | 观测方式 |
|---|---|---|---|---|
| 规则求值 | Prometheus | 表达式命中，进入 pending | `evaluation_interval` | `/api/v1/rules` |
| 持续满足 | Prometheus | pending 转为 firing | `for` | `/api/v1/alerts` |
| 发送告警 | Prometheus Notifier | 推送 firing/resolved 到 Alertmanager | Alertmanager 地址、重试 | Prometheus 日志、Alertmanager API |
| 分组等待 | Alertmanager | 按 `group_by` 聚合，等待更多告警 | `group_wait` | 通知时间、UI 分组 |
| 抑制/静默判定 | Alertmanager | 命中抑制或静默则不通知，但保留告警 | `inhibit_rules`、silences | API 中 `status.silencedBy/inhibitedBy` |
| 通知发送 | Alertmanager | 路由到接收器，按周期重复 | `group_interval`、`repeat_interval` | 接收器日志、通知记录 |
| 恢复 | Prometheus + Alertmanager | endsAt 更新，发送恢复通知 | `resolve_timeout` | 告警消失、历史状态 resolved |

表 29-1 告警生命周期各阶段与职责

理解这一生命周期，对配置与排障都非常重要。例如“告警在 Prometheus 中已经 firing，但 Alertmanager 中看不到”，可能是 Prometheus 的 `alerting.alertmanagers` 配置错误或网络不通；“Alertmanager 中能看到告警，但通知渠道没有消息”，可能是路由未匹配、被静默或抑制、或者接收器配置错误；“服务已经恢复，但告警还在”，可能是 Prometheus 仍在返回序列、序列处于 lookback 残留期、或者 `for` 与 `resolve_timeout` 尚未走完。按阶段排查，可以快速定位问题所在层次。

## 29.2 Alertmanager 0.26.0 架构与运行

Alertmanager 0.26.0 以单进程运行，内部由 API、路由与分发器、告警提供者、静默提供者、抑制器、通知管道、接收器与集群模块组成。API 模块对外提供 v1 与 v2 两套 HTTP 接口以及 Web UI；分发器（Dispatcher）维护路由树，负责把进入的告警匹配到对应接收器；告警提供者（Alerts Provider）保存当前活跃告警，并处理 Prometheus 发来的告警增删改；静默提供者（Silences Provider）保存静默规则，判断某条告警是否被静默；抑制器（Inhibitor）根据 `inhibit_rules` 判断告警之间的抑制关系；通知管道（Notification Pipeline）把告警转换为通知，执行分组、去重与限流；接收器（Receivers）负责实际发送，例如 Email、Webhook、企业聊天工具等；集群模块通过 Gossip 协议在多个 Alertmanager 实例之间同步告警、静默与通知日志，避免重复通知。

本项目通过 RPM 包 `alertmanager` 安装 0.26.0，systemd 单元为 `alertmanager.service`，默认读取 `/etc/prometheus/alertmanager.yml`，监听 9093 端口，数据目录 `/var/lib/prometheus/alertmanager` 由部署脚本创建并设置为 `prometheus:prometheus` 属主。部署脚本写入的初始配置如下：

```yaml
global:
  resolve_timeout: 5m

route:
  receiver: default
  group_by: ['alertname', 'instance']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h

receivers:
  - name: default
```

这段配置的含义是：所有告警都路由到名为 `default` 的接收器；分组键为 `alertname` 与 `instance`，即同一条规则作用于同一实例的告警会归为一组；首次通知等待 30 秒以合并同时到达的告警；同一分组在 5 分钟内如有更新则发送更新通知；若分组持续 firing 且无变化，每 4 小时重复通知一次。`default` 接收器没有任何通知方式配置，因此告警不会发送到外部，只在 Alertmanager 的 Web UI（`http://<host>:9093`）与 API 中可见。文档中明确建议，需要邮件、企业微信或钉钉通知时，在 `receivers` 下增加对应配置并修改 `route.receiver`，然后执行 `amtool check-config` 校验并重载服务。

在运维接口方面，Alertmanager 提供 `/-/healthy`、`/-/ready` 健康检查端点，`/api/v2/status` 返回当前配置原文、集群状态与版本信息，`/api/v2/alerts` 返回活跃告警，`/api/v2/silences` 与 `/api/v2/silence/{id}` 管理静默，`/api/v2/receivers` 返回接收器信息。`verify_monitoring.py` 通过 `/-/ready` 检查进程就绪，通过 `/api/v2/status` 读取原始配置前 120 个字符并打印，用于确认配置已加载。由于当前部署未开启任何认证，任何能访问 9093 的主机都可以查看告警、创建或删除静默；这在隔离实验环境中可以接受，但生产环境必须通过反向代理、TLS 与认证加以保护。

## 29.3 路由树与分组策略

路由树（Route Tree）是 Alertmanager 通知策略的核心。顶层 `route` 是根路由，所有告警从根路由开始匹配；每个路由可以配置一组匹配条件（`matchers`，0.26 版本推荐使用字符串数组形式，如 `severity="critical"`、`service=~"nova|neutron"`）、接收器 `receiver`、是否继续匹配子路由 `continue`，以及分组与时间参数。Alertmanager 按深度优先顺序评估路由：如果当前路由的匹配条件全部满足，则使用该路由的接收器；若 `continue` 为 `false`（默认），停止继续匹配；若为 `true`，则继续评估后续子路由。如果没有任何子路由匹配，告警回落到根路由的接收器。理解“首匹配即停止、`continue` 决定是否继续”的规则，是避免告警被错误路由或重复发送的关键。

```yaml
route:
  receiver: default
  group_by: ['alertname', 'instance']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
  routes:
    - matchers:
        - severity="critical"
      receiver: oncall-critical
      group_wait: 10s
      group_interval: 2m
      repeat_interval: 1h
      continue: true
    - matchers:
        - service=~"nova|neutron|glance|keystone|placement"
      receiver: openstack-team
      group_by: ['alertname', 'service']
      repeat_interval: 2h
    - matchers:
        - severity="warning"
      receiver: ops-warning
      group_by: ['alertname']
      repeat_interval: 6h
```

以上示例演示了常见的分级路由：critical 告警走值班接收器，等待时间更短、重复更频繁，并通过 `continue: true` 继续匹配后续路由，使 OpenStack 相关的 critical 告警同时进入 `openstack-team` 分组；OpenStack 服务相关告警按 `service` 分组；warning 告警按告警名称分组、降低重复频率。需要注意，本项目的实际配置只有根路由，没有子路由与外部接收器，上述内容属于配置方法示例与扩展建议，不应误认为当前已生效。编写路由时，应确保每条告警最终有明确的接收器，避免因匹配条件写错而落入无人查看的 `default`；同时要控制 `continue` 的使用，过多 `continue` 会让同一告警触发多个接收器，造成通知放大。

| 参数 | 作用 | 本项目取值 | 调优建议 |
|---|---|---|---|
| `group_by` | 按哪些标签把告警合并为一个通知分组 | `['alertname', 'instance']` | 根据通知对象调整；同一故障跨实例时可减少 `instance`，按服务聚合 |
| `group_wait` | 分组首次通知前等待新告警加入的时间 | `30s` | critical 可缩短到 10–30 秒；批量场景可适当加大 |
| `group_interval` | 同一分组在已有通知后，再次发送更新通知的最小间隔 | `5m` | 与告警变化频率匹配，过短会造成刷屏 |
| `repeat_interval` | 分组持续 firing 且无变化时，重复通知的间隔 | `4h` | 按严重级别差异化，critical 更短、warning 更长 |
| `resolve_timeout` | 多久未收到告警更新后认为其已恢复（全局） | `5m` | 与 Prometheus 抓取/求值周期匹配，不宜过短 |

表 29-2 路由与分组关键参数

分组策略需要结合组织架构与故障传播规律设计。以本项目为例，`group_by: ['alertname', 'instance']` 意味着同一实例上的同一类告警会合并；如果一次主机故障同时触发 CPU 高、内存低、磁盘低等多个不同告警，由于 `alertname` 不同，它们仍会分成多条通知。若希望“同一实例的所有告警合并为一条”，可把 `group_by` 调整为 `['instance']` 或 `['host']`；若希望“同一种告警跨实例合并”，可只保留 `['alertname']`。分组过粗会把不相关故障混在一起，导致恢复通知难以判断；分组过细则接近逐条通知，失去降噪意义。实践中可以先按服务或告警类别分组，再配合抑制规则处理同一故障的衍生告警。

路由匹配还应注意标签的来源与规范化。本项目的告警标签来自规则定义：`severity` 在每条规则的 `labels` 中显式指定；`instance`、`job` 来自被监控目标；`service` 来自抓取配置或规则标签（例如 `OpenStackNovaAgentDown` 的标签中包含 `service` 与 `hostname`，来自 openstack-exporter 样本）。如果规则表达式中聚合掉了某个标签，告警实例就不会带该标签，路由中的 `service=~"nova"` 也就无法匹配。因此，规则设计、分组键与路由匹配必须一起考虑：想让路由依据某个标签分流，就必须确保该标签保留在告警结果中；反之，如果某个高基数标签不应用作路由依据，应在规则中聚合掉或通过 `group_by` 忽略。

## 29.4 抑制规则与静默机制

抑制（Inhibition）与静默（Silence）是 Alertmanager 两种不同的降噪手段，容易混淆但语义不同。抑制规则是“当某条告警存在时，自动压制另一类告警的通知”，用于处理故障传播中的因果链；静默是“在指定时间窗口内，匹配某些标签的告警不发送通知”，用于计划内维护或已知问题的临时屏蔽。两类机制都只影响通知，不会删除告警。

抑制规则由 `source_matchers`、`target_matchers` 与 `equal` 组成：当至少一条源告警处于 firing 状态，且目标告警与源告警在 `equal` 列出的标签上取值相同，则目标告警被抑制。例如“主机宕机时，抑制该主机上所有其他告警”“Exporter 失联时，抑制依赖该 Exporter 的业务告警”都是典型场景。配置示例如下：

```yaml
inhibit_rules:
  - source_matchers:
      - severity="critical"
      - alertname="NodeExporterDown"
    target_matchers:
      - severity=~"warning|critical"
    equal: ['instance']
  - source_matchers:
      - alertname="OpenStackExporterDown"
    target_matchers:
      - alertname=~"OpenStackServiceDown|OpenStackNovaAgentDown|OpenStackNeutronAgentDown"
```

第一条规则表示：当某实例的 `NodeExporterDown`（critical）触发时，同一 `instance` 上其他 warning/critical 告警被抑制，因为主机监控都失联了，其他基于主机指标的告警已不可信；第二条规则表示：当 `openstack-exporter` 整体失联时，抑制由其衍生的一系列 OpenStack 服务告警，避免一次抓取中断引发大量连锁通知。当前本项目尚未配置任何 `inhibit_rules`，上述内容属于扩展建议。编写抑制规则时应特别注意 `equal` 标签的选择：如果源告警与目标告警没有共同标签，抑制不会生效；如果 `equal` 使用了高基数或不稳定标签（如 `pod`、`container`），可能导致该抑制的没有抑制。还要避免“循环抑制”与“过度抑制”，例如用范围过宽的 `target_matchers` 把不同故障一并压制，导致真实故障被掩盖。Alertmanager 0.26 也提供了基于时间区间（`time_intervals`）的抑制与静默能力，可用于只在夜间或维护窗口生效的策略，本项目同样未启用。

静默通过匹配器（Matchers）定义作用范围，并带有明确的开始时间 `startsAt`、结束时间 `endsAt`、创建者 `createdBy` 与备注 `comment`。静默在到期后自动失效，不需要手工删除，但也可以提前通过 API 或 `amtool silence expire <id>` 撤销。静默的创建方式有多种：Alertmanager Web UI、`amtool silence add` 命令行、Alertmanager API `POST /api/v2/silences`、以及 CloudOps 页面的“静默”按钮。由于静默匹配的是告警标签，创建时必须确保匹配器能覆盖目标告警，例如只按 `alertname` 匹配会静默该规则在所有实例上的告警，若只想静默某一实例，需要同时添加 `instance="..."` 匹配器。CloudOps 的静默接口正是这样设计的：`POST /api/alerts/silences` 接收 `alertname`、可选 `instance`、`duration`（秒）与 `comment`，构造精确匹配器并调用 Alertmanager API v2；前端提供 1 小时、4 小时、24 小时、7 天四档时长，默认 24 小时，默认备注为“CloudOps 平台静默”。

静默与抑制的差异可以总结为：抑制是“由其他告警动态决定”，静默是“由人工或自动化按时间窗口预先设置”；抑制通常用于已知的因果链，静默通常用于维护、演练或已知且短时间无法修复的问题。二者也可能叠加：一条告警可能既被抑制又在静默窗口内，此时 API 会同时返回 `inhibitedBy` 与 `silencedBy`，通知被压制一次。工程上应避免用静默“永久解决”持续误报的规则，静默到期后问题会再次暴露；正确做法是修正规则阈值或表达式，只在明确的维护窗口使用静默，并在备注中写明工单号、原因与预期恢复时间，便于审计与交接。

## 29.5 高可用与 Gossip 集群

Alertmanager 自身也可能成为单点：如果只部署一个实例，当其进程崩溃、主机宕机或网络中断时，Prometheus 发出的告警将无人接收，恢复后也无法补发期间的告警。因此生产环境通常部署多个 Alertmanager 实例组成集群。Alertmanager 0.26.0 的集群能力基于 Gossip 协议（内部使用 memberlist 库），集群成员之间周期性交换存活信息，并同步告警状态、静默规则与通知日志，从而在多个实例之间实现通知去重：同一分组告警即使被所有实例收到，也只由其中一个实例发出通知，其余实例通过通知日志知道该通知已发送。

集群相关的启动参数包括 `--cluster.listen-address`（默认 `0.0.0.0:9094`，用于监听集群通信）、`--cluster.advertise-address`（对外宣告的集群地址）、`--cluster.peer`（初始集群成员地址，可重复指定）以及若干超时与重试参数。部署多实例时，每个实例需要设置不同的 `--web.listen-address` 与 `--cluster.listen-address`，并在各实例中把其他实例的集群地址写入 `--cluster.peer`，形成完整拓扑；也可以借助 DNS 或服务发现动态加入。Prometheus 侧的 `alerting.alertmanagers` 应列出所有 Alertmanager 实例的 API 地址，Prometheus 会向每个实例发送告警，由集群内部完成去重。若把 `--cluster.listen-address` 设为空字符串，则关闭集群功能，适用于单实例部署。需要注意的是，Gossip 同步的是告警与通知状态，不是高可用存储复制：静默规则与通知日志会通过集群传播，但配置变更（`alertmanager.yml`）不会自动同步，仍需通过配置管理工具统一分发到每个实例。

```text
                 ┌──────────────────────────────┐
                 │        Prometheus            │
                 │ 告警规则 firing / resolved    │
                 └───────┬──────────────┬───────┘
                         │              │
              ┌──────────▼──────┐  ┌────▼────────────┐
              │ Alertmanager A  │  │ Alertmanager B  │
              │ API :9093       │  │ API :9093       │
              │ 路由/抑制/静默   │  │ 路由/抑制/静默   │
              │ 分组/通知日志    │  │ 分组/通知日志    │
              └────────┬────────┘  └────────┬────────┘
                       │  Gossip 集群 :9094  │
                       └─────────┬──────────┘
                                 │ 通知日志同步与去重
                                 ▼
                    ┌────────────────────────┐
                    │ Email / Webhook 接收器  │
                    └────────────────────────┘
```

*图 29-1 Alertmanager 多实例 Gossip 集群与通知去重示意*

在本项目中，Alertmanager 为单实例部署，监听 `127.0.0.1:9093`，Prometheus 的 `alerting.alertmanagers` 配置为 `targets: ['127.0.0.1:9093']`，未设置 `--cluster.peer`，也不存在多实例去重需求。这一现状与“单节点监控、无高可用”的已知限制一致：宿主机宕机时，Prometheus、Alertmanager 与 OpenStack 同时不可用，监控系统无法从外部发现故障。若未来要提升可用性，可把 Alertmanager 与 Prometheus 迁移到独立监控节点，部署两个 Alertmanager 实例组成 Gossip 集群，Prometheus 同时向两个实例发送告警，并在两个实例上使用相同配置；同时需要在监控节点外部增加一个独立的 blackbox 探测或带外告警通道，用于发现“监控系统自身失联”。以上均为扩展建议，当前仓库未提供多实例部署脚本或配置。

## 29.6 通知渠道集成：Webhook 与 Email

Alertmanager 的通道路由由接收器（Receiver）定义，一个接收器可以包含多种通知配置，例如 `email_configs`、`webhook_configs`、`slack_configs`、`pagerduty_configs` 等。当前本项目只定义了空的 `default` 接收器，文档中给出的扩展方式是：在 `/etc/prometheus/alertmanager.yml` 的 `receivers` 下增加对应配置并修改 `route.receiver`（或增加子路由），执行 `amtool check-config` 校验后运行 `systemctl reload alertmanager` 或重启服务。以下示例展示 Email 与 Webhook 两种常见接收器的配置骨架，口令与地址均使用占位符：

```yaml
global:
  resolve_timeout: 5m
  smtp_smarthost: 'smtp.example.com:587'
  smtp_from: 'alertmanager@example.com'
  smtp_auth_username: 'alertmanager@example.com'
  smtp_auth_password_file: '/etc/alertmanager/smtp_password'

route:
  receiver: default
  group_by: ['alertname', 'instance']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
  routes:
    - matchers:
        - severity="critical"
      receiver: oncall-webhook
      continue: true
    - matchers:
        - severity=~"warning|critical"
      receiver: ops-email

receivers:
  - name: default
  - name: ops-email
    email_configs:
      - to: 'ops@example.com'
        send_resolved: true
        require_tls: true
  - name: oncall-webhook
    webhook_configs:
      - url: 'http://chat-gateway.example.com/hooks/alert'
        send_resolved: true
```

Email 接收器通过 SMTP 服务器发送邮件，`to` 为收件人，`send_resolved` 控制是否发送恢复通知，`require_tls` 强制使用加密连接；密码建议通过 `auth_password_file` 指向受保护的文件，而不是明文写入 YAML。Webhook 接收器把告警以 JSON POST 发送到指定 URL，适合对接企业微信、钉钉、飞书机器人或自有告警网关；接收端需要根据 Alertmanager 的 JSON 结构解析 `alerts` 数组、`status`、`labels`、`annotations`、`startsAt`、`endsAt` 等字段。使用第三方即时通讯机器人时，往往需要把 Alertmanager 的 JSON 转换为机器人要求的消息格式，例如 `msgtype: text`，因此通常会在中间部署一个轻量网关或使用社区适配器，而不是直接把机器人 Webhook 填到 `webhook_configs.url`。此外，Alertmanager 的模板机制允许自定义通知标题与正文，但模板语法错误会导致通知渲染失败，修改后应通过 `amtool check-config` 与测试告警验证。

除了 Alertmanager 自身的接收器，CloudOps 平台也实现了独立的通知管理模块，用于把告警与流水线事件推送到 Webhook 或邮件。该模块位于 `platform/backend/notify.py`，支持两类渠道：Webhook（配置字段 `url` 与 `secret`，发送时在请求头附带 `X-CloudOps-Token`，请求体包含 `msgtype: text`、`text.content`、`subject`、`severity`、`content`，兼容企业微信、钉钉、飞书机器人或任意 HTTP 接收端）与邮件 SMTP（字段 `smtp_host`、`smtp_port`、`username`、`password`、`from_addr`、`to_addr`、`use_tls`；`use_tls` 为真时使用 SMTP_SSL，否则使用 STARTTLS，默认端口 465，超时 15 秒）。通知规则绑定事件、严重级别过滤条件与渠道列表，事件类型包括 `alert.firing`、`alert.resolved`、`pipeline.failed`、`pipeline.success`、`system.error`，严重级别包括 `critical`、`warning`、`info`。当事件发生时，`notify.fire()` 查询启用的规则，按事件与严重级别匹配，逐渠道发送并写入 `notification_history`（记录渠道、事件、标题、内容、状态、错误与发送时间），敏感字段在接口返回时脱敏为 `******`，编辑时保留原值。平台还提供渠道测试功能，可发送一条“CloudOps 测试通知”验证连通性。

在告警联动方面，`sampler.py` 每 30 秒执行一次 `sample_once()`，其中会调用 `prom_client.am_alerts()` 读取 Alertmanager 活跃告警，通过 `store.upsert_alert_history()` 按 `fingerprint` 写入或更新 `alert_history` 表，并将不再出现的 firing 告警标记为 resolved；同时用 `_notified_fps` 集合记录已通知过的告警指纹，首次采样只建立基线而不重复通知历史遗留告警，后续新出现的 firing 告警会调用 `notify.fire("alert.firing", ...)` 按渠道规则发送。需要如实说明的是，通知模块虽然定义了 `alert.resolved` 事件，但当前采样线程只对 `alert.firing` 调用通知发送，恢复通知尚未通过该路径接入；`alert_history` 表会记录 resolved 状态，前端可在告警历史中查看恢复记录。若需要恢复通知，可在采样线程中对比前后状态并调用 `notify.fire("alert.resolved", ...)`，属于明确的扩展建议。

## 29.7 云平台告警查询与静默接口

CloudOps 平台通过 `platform/backend/prom_client.py` 封装了对 Alertmanager API v2 的访问，并在 `server.py` 中暴露面向前端的告警接口。`am_alerts()` 请求 `/api/v2/alerts?active=true&silenced=true&inhibited=true&unprocessed=true`，把 Alertmanager 返回的每条告警归一化为统一的字典：保留 `fingerprint`、`alertname`、`severity`（缺失时默认 `info`）、`instance`（缺失时回退到 `job`）、`job`、`summary`（缺失时回退到 `description`）、`description`、`state`（默认 `active`），并根据 `status.silencedBy` 与 `status.inhibitedBy` 是否非空生成 `silenced` 与 `inhibited` 布尔值，同时把 `startsAt`、`endsAt` 从 UTC 转换为本地时间，最后按开始时间倒序排列。`am_silences()` 请求 `/api/v2/silences`，把每条静默的匹配器格式化为 `name=value`、`name=~value` 等可读表达式，并返回状态、起止时间、创建者与备注；`am_create_silence()` 构造 `matchers`（含 `isRegex` 与 `isEqual`）、UTC 起止时间、`createdBy` 与 `comment`，POST 到 `/api/v2/silences`；`am_delete_silence()` 调用 `DELETE /api/v2/silence/{id}`。

| 接口 | 方法 | 作用 | 关键参数/返回 |
|---|---|---|---|
| `/api/alerts` | GET | 聚合告警页数据 | `alerts`、`silences`、`rules`、`history`（最近 60 条告警历史） |
| `/api/alerts/silences` | POST | 通过平台创建静默 | `alertname` 必填，`instance` 可选，`duration` 秒（默认 3600），`comment`；返回静默 ID 与匹配器 |
| `/api/alerts/silences/{sid}` | DELETE | 删除指定静默 | 调用 Alertmanager 删除接口并写审计日志 |
| `/api/monitor/alert-rules` | GET/PUT | 读取/保存自定义告警规则 | 规则数组经校验后写入 `cloudops-rules.yml` 并热加载 |
| `/api/monitor/rules` | GET | 读取 Prometheus 告警规则状态 | 归一化规则组、状态、健康度、查询、级别、摘要与告警数 |
| `/api/monitor/layers` | GET | 平台自身三层监控与告警摘要 | 包含 `targets` 总数/健康数、`rules` 数、活跃与静默告警数及前 8 条活跃告警 |

表 29-3 CloudOps 告警相关接口

在权限与审计方面，`platform/backend/iam.py` 把 `^/api/alerts/silences` 与 `^/api/monitor/alert-rules` 映射到 `alert:manage` 权限，意味着创建静默、删除静默、保存自定义规则需要具备告警管理权限的账号，而只读查看告警列表可由普通登录用户访问。创建与删除静默、保存规则都会写入审计日志，内容包括操作用户、动作、目标、时长与备注；创建静默时 `createdBy` 使用当前登录用户名，便于在 Alertmanager 侧追溯来源。前端告警管理页（`AlertsView.vue`）展示活跃告警、静默规则、通知历史与规则，活跃告警按 `state === 'active'` 且未静默计数，列表状态列对已静默显示“已静默”、对已抑制显示“已抑制”、其余显示“Firing”，并提供“静默”操作打开弹窗选择 1 小时、4 小时、24 小时或 7 天时长与备注；应用外壳（`App.vue`）全局轮询告警，过滤掉已静默、已抑制且非 active 的项，发现新告警时播放提示音，浏览器需要用户首次交互后才能解锁音频播放。

以下命令演示了如何直接用 Alertmanager API 与 `amtool` 完成查询与静默操作，可与 CloudOps 页面操作相互印证：

```bash
# 校验配置并重载 Alertmanager
amtool check-config /etc/prometheus/alertmanager.yml
systemctl reload alertmanager

# 查询活跃告警与静默
curl -s http://127.0.0.1:9093/api/v2/alerts | python3 -m json.tool
amtool --alertmanager.url=http://127.0.0.1:9093 alert query
amtool --alertmanager.url=http://127.0.0.1:9093 silence query

# 手工创建静默：只静默 HostHighCpuLoad 在 192.168.43.5 上的告警，持续 1 小时
amtool --alertmanager.url=http://127.0.0.1:9093 silence add \
  alertname=HostHighCpuLoad instance=192.168.43.5 \
  --duration=1h --comment="计划内压测" --author=ops

# 通过 Alertmanager API 创建静默（CloudOps 内部即调用类似请求）
curl -s -X POST http://127.0.0.1:9093/api/v2/silences \
  -H 'Content-Type: application/json' \
  -d '{"matchers":[{"name":"alertname","value":"HostHighCpuLoad","isRegex":false,"isEqual":true}],
       "startsAt":"2026-01-01T00:00:00Z","endsAt":"2026-01-01T01:00:00Z",
       "createdBy":"ops","comment":"计划内压测"}'

# 删除指定静默
curl -s -X DELETE http://127.0.0.1:9093/api/v2/silence/<SILENCE_ID>
```

跨接口核对时要注意，CloudOps 的 `/api/alerts` 返回的 `silences` 包含已过期与活跃的静默，前端通过 `state === 'active'` 统计生效数量；Alertmanager API 返回的时间为 UTC，CloudOps 做了本地时区转换，而手工 `curl` 看到的是原始 UTC 时间，比较时不要误判为时间不一致。创建静默后，Alertmanager 需要经过一个同步周期才会在 `/api/v2/alerts` 中把对应告警标记为 silenced；如果立即查询未看到状态变化，可稍等数秒再查。删除静默后，如果告警条件仍满足，通知会在下一个分组周期按路由规则重新发送。

## 29.8 通知降噪与治理实践

告警治理的目标不是“把所有异常都通知到人”，而是“让需要人处理的事件及时、准确、可执行地送达”。告警数量过多会导致告警疲劳，运维人员逐渐忽略通知；告警数量过少则会漏掉真实故障。有效的降噪体系通常由规则质量、分组、抑制、静默、路由分级与流程制度共同构成，单一手段无法解决所有问题。

| 降噪手段 | 作用机制 | 适用场景 | 风险与注意事项 |
|---|---|---|---|
| 合理的 `for` 与阈值 | 在 Prometheus 侧过滤瞬时抖动 | 资源使用率、延迟等易波动指标 | `for` 过长会延迟真实故障发现 |
| 分组 `group_by` | 把同类告警合并为一条通知 | 同一规则多实例、同一故障多指标 | 分组过粗会掩盖个别实例的差异 |
| `group_wait`/`group_interval` | 控制通知的合并窗口与更新频率 | 批量告警同时到达 | 过大会延迟 critical 告警送达 |
| 抑制 `inhibit_rules` | 上游故障时压制下游衍生告警 | 主机失联、Exporter 失联、网络中断 | 匹配过宽会掩盖真实故障 |
| 静默 `silences` | 在时间窗口内屏蔽匹配告警通知 | 计划维护、演练、已知短时问题 | 长期静默会掩盖未修复问题，需备注与到期 |
| 路由分级 | critical/warning/info 走不同接收器与频率 | 值班、群组、邮件等不同响应渠道 | 路由写错会落入无人查看的接收器 |
| 重复间隔 `repeat_interval` | 控制未恢复告警的提醒频率 | 长时间未处理的故障持续提醒 | 过短造成刷屏，过长导致遗忘 |
| 通知渠道去重/限流 | 网关或平台侧按指纹与时间窗口去重 | 多渠道同时通知、重复触发 | 去重窗口过大会漏掉状态变化 |

表 29-4 常用通知降噪手段对比

在治理流程上，建议为每条告警建立“告警—原因—动作—恢复条件”的对应关系，并在 `annotations` 中写入可执行的排查命令与影响说明。本项目内置规则的注解已经体现了这一点：`OpenStackExporterDown` 提示检查 `systemctl status openstack-exporter` 与 `journalctl -u openstack-exporter`；`OpenStackNovaAgentDown` 提示检查 `systemctl status openstack-<service>`；`HostFilesystemReadOnly` 提示检查 `dmesg`。这些“可操作注解”比单纯说“服务异常”更有价值，能显著缩短平均修复时间。对于计划内维护，应提前通过 CloudOps 或 `amtool` 创建带备注的静默，并在维护结束后确认静默到期或被删除；对于反复误报的规则，应记录误报次数、触发条件与当时指标曲线，通过调整阈值、窗口、`for` 或表达式消除根因，而不是用长期静默掩盖。对于告警风暴，应先确保抑制规则覆盖主要因果链，再检查是否存在同一表达式返回过多序列（高基数标签）、同一个故障被多条规则重复表达等问题；必要时使用记录规则预聚合，减少规则数量与评估开销。

在可观测性指标方面，可以统计每日 firing 告警数、静默覆盖率、重复通知次数、通知发送成功率与恢复通知比例，作为治理效果的量化依据。CloudOps 的 `alert_history` 表按 `fingerprint` 聚合告警，记录 `alertname`、`severity`、`summary`、`instance`、`starts_at`、`last_seen`、`ends_at` 与 `status`，可用于分析高频告警与长期未恢复告警；`notification_history` 记录每次通知的渠道、事件、状态与错误，可用于排查通知失败。需要提醒的是，这两个表由平台自有数据库保存，与 Prometheus TSDB 和 Alertmanager 数据相互独立，分析时应以告警指纹、告警名称与实例作为关联键，并注意采样周期（默认 30 秒）与清理策略（指标采样保留 48 小时、K8s 事件保留 7 天，告警历史当前只做更新与查询，未见自动清理逻辑）带来的数据边界。相关清理策略如未来需要调整，应结合数据库容量与审计要求统一规划。

### 29.8.1 计划内维护与静默窗口管理

计划内维护是静默机制最正当的使用场景，但如果没有流程约束，静默很容易演变为“临时屏蔽一切”的习惯。建议的维护流程包括：第一步，评估影响范围，明确哪些主机、服务或告警会在维护期间受影响，例如升级 OpenStack 服务时应静默对应的 `OpenStackNovaAgentDown`、`EndpointProbeFailed` 与相关主机告警，而不是一条 `severity=~".*"` 的全局静默。第二步，在维护开始前创建静默，匹配器尽量精确到 `alertname`、`instance`、`job` 或 `service`，时长覆盖维护窗口并留出少量缓冲，备注中写明工单号、变更内容、负责人与预期恢复时间。第三步，维护期间不要同时关闭监控或删除告警规则，以便在异常扩大时仍能通过 Prometheus 与历史数据回溯；静默只压制通知，规则评估与告警历史应继续工作。第四步，维护结束后主动检查静默是否到期，并核对维护前被压制的告警是否已经恢复，避免“静默到期后告警风暴”或“静默未到期导致真实故障被忽略”。第五步，复盘维护期间的通知与告警记录，确认静默范围是否准确、是否遗漏关联告警、是否产生误抑制。

对于批量或频繁的维护，可以在 Alertmanager 0.26 中使用时间区间（`time_intervals`）配合路由的 `active_time_intervals`/`mute_time_intervals` 实现按时间段生效的路由策略，也可以由自动化平台在变更系统中创建与清理静默。本项目当前仅通过 CloudOps 告警页与 `amtool` 手工创建静默，未配置时间区间，也没有变更系统自动联动；在实验环境中，手工创建并备注已足够，但在生产环境中应把静默创建纳入变更审批，并设置最长静默时长与到期提醒。CloudOps 的静默接口默认时长为 3600 秒，前端提供 1 小时至 7 天四档，所有创建与删除动作都会写入审计日志，这为后续审计与追责提供了基础。需要提醒的是，静默的匹配器由 `alertname` 与可选 `instance` 组成，如果告警因聚合或标签变化导致 `instance` 值不同，静默可能覆盖不到目标告警；创建后应在 Alertmanager 或 CloudOps 页面确认目标告警已显示“已静默”，而不是仅凭创建成功的提示就认为生效。

## 29.9 验证、排障与常见问题

Alertmanager 的验证可以分为配置校验、进程就绪、API 查询、通知链路四个层次。配置校验使用 `amtool check-config /etc/prometheus/alertmanager.yml`，它能在不重启服务的情况下发现 YAML 语法、路由引用不存在接收器、接收器缺少名称、匹配器格式错误等问题；进程就绪通过 `systemctl status alertmanager`、`curl http://127.0.0.1:9093/-/ready` 与 `/-/healthy` 检查；API 查询通过 `/api/v2/status`、`/api/v2/alerts`、`/api/v2/silences` 核对配置与状态；通知链路则需要在测试环境触发一条告警，观察 Alertmanager 日志、接收端响应以及 CloudOps 的 `notification_history` 记录。对于本项目当前只有 `default` 接收器的配置，通知链路验证的重点是“告警能出现在 Alertmanager 与 CloudOps 页面”，而不是外部消息送达。

| 现象 | 可能原因 | 排查与处理 |
|---|---|---|
| Prometheus 中告警 firing，Alertmanager 中看不到 | `alerting.alertmanagers` 地址错误、Alertmanager 未启动、网络不通 | 检查 `prometheus.yml` 的 `alerting` 配置、`systemctl status alertmanager`、`curl :9093/-/ready`、Prometheus 日志 |
| Alertmanager 有告警，但外部渠道无消息 | 路由匹配不到带通知的接收器、被静默或抑制、`group_wait` 未到、接收器配置错误 | 用 `amtool alert query` 查看告警的接收器与状态；检查 `silencedBy/inhibitedBy`；检查接收器日志 |
| 告警长期 pending 不进入 firing | `for` 未满足、表达式时有时无、序列消失 | 查看 `/api/v1/alerts` 的 state 与 activeAt；核对规则 `for` 与指标波动 |
| 服务恢复后告警不消失 | 序列处于 lookback 残留期、告警规则仍命中、`resolve_timeout` 未到 | 等待抓取周期；查看 `/api/v1/alerts` 与规则状态；检查表达式是否持续返回序列 |
| 恢复后仍收到重复通知 | 分组仍有其他 firing 告警、`repeat_interval` 未到但组内有更新、路由 `continue` 导致多渠道发送 | 查看分组内告警列表；核对 `continue` 与接收器；检查是否多实例未去重 |
| 静默没有生效 | 匹配器标签值不匹配、时长已过期、静默创建失败 | 用 `amtool silence query` 核对匹配器与起止时间；用 `curl /api/v2/alerts` 查看 `silencedBy` |
| 修改配置后未生效 | 未重载/重启、配置校验失败、运行实例未读取新文件 | `amtool check-config`、`systemctl reload alertmanager`、查看 `journalctl -u alertmanager` |
| 多个 Alertmanager 重复通知 | 未组成 Gossip 集群、集群地址配置错误、Prometheus 发送到非集群实例 | 检查各实例 `--cluster.peer`、集群状态 `/-/status` 或日志；确认 Prometheus 目标列表 |

表 29-5 Alertmanager 常见故障与排查

在排查方法上，建议遵循“先看告警是否到达 Alertmanager，再看路由与静默，最后看接收器”的顺序。告警未到达时，问题在 Prometheus 到 Alertmanager 的链路；告警已到达但通知被压制时，通过 API 中的 `status.silencedBy` 与 `status.inhibitedBy` 可以快速判断是静默还是抑制，再用 `amtool silence query` 或抑制规则配置定位具体条目；告警既未静默也未抑制却仍未通知时，检查路由匹配结果、分组等待时间与接收器配置，必要时临时把 `group_wait` 调小、把接收器换成测试用的 Webhook 进行隔离验证。排障过程中应保持配置变更可回滚，避免为了快速验证而长期放宽路由或删除抑制规则。

最后需要强调，Alertmanager 的治理能力建立在“规则质量”之上。如果 Prometheus 规则本身误报频繁，再精巧的分组、抑制与静默也只能掩盖问题；如果告警注解缺少可执行信息，再及时的通知也无法缩短修复时间。因此，告警治理应把 PromQL 规则评审、阈值设计、Alertmanager 降噪配置与 CloudOps 的告警管理、通知渠道、审计记录作为一个整体持续迭代，定期回顾告警历史与通知记录，清理无效规则与过期静默，让每一条真正需要通知的告警都能准确送达并得到处理。对于实验环境，还应在每次调整 Alertmanager 配置或静默策略后重新运行健康检查与告警查询，确认服务可正常加载配置、活跃告警与静默状态符合预期。

在跨组件联调时，还应关注告警“端到端”的一致性：Prometheus 的规则状态、Alertmanager 的接收与分组、CloudOps 告警页的展示与 `alert_history` 的归档是否指向同一条告警。由于 CloudOps 通过后台采样线程按 30 秒周期拉取 Alertmanager API，页面上的告警数量与状态可能存在最多一个采样周期的延迟，排障时不能把“页面未变化”直接等同于“告警未触发”；同时，手动删除静默后也应刷新页面确认最新状态。若未来扩展通知渠道，建议先在测试接收器上验证分组、静默、抑制与恢复通知，再逐步替换或新增路由，确保变更过程可回滚、可观测、可审计。

## 本章小结

本章围绕 Alertmanager 0.26.0 讲解了告警治理的完整链路。Prometheus 负责规则求值与 firing/resolved 判定，Alertmanager 负责分组、抑制、静默、路由与通知；告警从 pending 到 firing 再到 resolved 的生命周期中，`for`、`group_by`、`group_wait`、`group_interval`、`repeat_interval` 与 `resolve_timeout` 共同决定了通知的时机与频率。Alertmanager 内部由 API、分发器、告警/静默提供者、抑制器、通知管道、接收器与集群模块组成；路由树按匹配条件与 `continue` 决定接收器，分组键决定告警如何聚合，抑制规则按 `source_matchers`、`target_matchers` 与 `equal` 处理因果链，静默按匹配器与时间窗口屏蔽通知。Gossip 集群通过成员间同步告警、静默与通知日志实现高可用与通知去重，但配置本身仍需统一分发。

本项目当前采用最简 Alertmanager 配置：`default` 接收器、按 `alertname` 与 `instance` 分组、30 秒等待、5 分钟更新、4 小时重复、5 分钟恢复超时，未配置外部通知与抑制规则，告警通过 9093 UI 与 CloudOps 平台查看；文档给出了接入 Email/Webhook 的扩展方式。CloudOps 通过 `prom_client.py` 封装 Alertmanager API v2，提供告警聚合、静默创建/删除、自定义规则管理、告警历史归档与通知管理（Webhook/Email 渠道、事件与级别规则、发送历史），并对静默与规则操作实施 `alert:manage` 权限与审计。通知降噪需要规则质量、分组、抑制、静默、路由分级与流程制度协同；排障应按“告警是否到达—是否被抑制/静默—路由与接收器—通知渠道”的顺序逐层定位。掌握这些机制，才能让告警真正成为可靠运维的抓手，而不是噪声来源。

## 思考与实践

1. 请画出告警从 Prometheus 规则命中到 Alertmanager 发送通知、再到恢复的完整状态迁移图，并标出 `for`、`group_wait`、`group_interval`、`repeat_interval` 与 `resolve_timeout` 各自作用的阶段。
2. 某运维人员希望“同一台主机上的所有告警合并为一条通知”，应如何调整 `group_by`？如果同时希望按严重级别路由到不同接收器，路由与分组应如何配合？
3. 解释抑制规则与静默的差异。假设 `NodeExporterDown` 触发后希望抑制同一实例上的所有 warning 告警，请写出 `inhibit_rules` 配置，并说明 `equal` 标签选择不当可能导致的问题。
4. 阅读 `platform/backend/prom_client.py` 中的 `am_alerts()` 与 `am_create_silence()`，说明 CloudOps 如何把 Alertmanager 告警归一化为前端所需字段，以及创建静默时如何构造匹配器与时间；如果只想静默某个实例上的告警，需要如何传参？
5. 当前项目只配置了空的 `default` 接收器。请设计一套扩展方案：critical 告警走 Webhook 值班群，warning 告警走邮件，要求写出路由树与接收器配置骨架，并说明如何避免重复通知与密钥泄露。
6. 某天运维人员发现 Alertmanager 中告警已恢复，但值班群仍收到重复通知。请列出至少四种可能原因，并给出对应的排查命令与验证方法。
