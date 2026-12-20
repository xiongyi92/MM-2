# 第 30 章 Grafana 仪表盘与可视化

> 所属篇章：第四篇 可观测性体系（第 26–31 章）

## 本章导读

Prometheus 提供了强大的查询能力，但直接阅读原始时间序列并不适合大多数运维与业务人员。Grafana 是云原生领域广泛使用的可视化平台，它通过数据源插件连接 Prometheus 等后端，以 Dashboard（仪表盘）、Panel（面板）、Variable（变量）等抽象组织查询与图表，把指标转化为趋势线、状态卡、表格、仪表盘与拓扑视图。Grafana 本身不存储指标，也不评估 PromQL 告警规则（本项目采用 Prometheus 规则加 Alertmanager 的模式），它负责的是“查询编排、可视化与交互”：用户在浏览器中选择时间范围与筛选条件，Grafana 将面板中的 PromQL 请求发送到数据源，再把返回的时间序列渲染为图表。

本项目部署 Grafana 9.2.10，通过 RPM 包 `grafana` 安装，systemd 单元为 `grafana-server.service`，监听 3000 端口，访问地址为 `http://192.168.43.5:3000`。部署脚本 `scripts/deploy-monitoring.sh` 使用文件 provisioning 方式自动配置 Prometheus 数据源与仪表盘目录，写入自建仪表盘 `openstack-aio`（29 个面板）并尝试下载社区标准的 Node Exporter Full（仪表盘 ID 1860，uid `rYdddlPWk`，28 个面板）。项目还提供 `scripts/gen_grafana_dashboard.py` 生成仪表盘 JSON、`config/grafana-openstack-dashboard.json` 保存 JSON 源文件、`scripts/verify_grafana.py` 验证仪表盘加载与数据源代理查询。本章将讲解 Grafana 9.2.10 的部署结构、数据源 provisioning、Dashboard/Panel/Variable 的 JSON 模型、PromQL 查询配置、图表选型、告警状态面板、仪表盘 JSON 的版本化管理、项目部署与验证脚本，以及面向黑白印刷的可视化设计原则。

**学习目标：**

1. 理解 Grafana 的进程结构、数据存储与文件 provisioning 机制。
2. 掌握 Prometheus 数据源配置与 Grafana 数据源代理查询链路。
3. 理解 Dashboard、Panel、Variable 与 JSON 模型的关键字段。
4. 掌握面板中 PromQL 的 instant/range 查询配置与图表选型方法。
5. 掌握告警状态面板、阈值映射与状态可视化方法。
6. 能够管理仪表盘 JSON 的生成、导入、导出与版本化。
7. 掌握本项目的部署、验证脚本与故障排查方法，并遵循黑白印刷友好的可视化原则。

**关键词：** Grafana；数据源；Provisioning；Dashboard；Panel；Variable；PromQL；仪表盘 JSON；可视化；黑白印刷

## 30.1 Grafana 9.2.10 架构与部署

Grafana 9.2.10 以前后端一体的方式运行：后端由 Go 编写，负责 HTTP 服务、认证鉴权、数据源代理、仪表盘存储、告警评估（统一告警，本项目未使用）等；前端由 TypeScript/React 构建的静态资源提供浏览器界面，用户访问 3000 端口时加载前端资源，前端再通过 `/api/*` 与后端交互。Grafana 默认使用内嵌的 SQLite 数据库保存用户、组织、数据源、仪表盘元数据、偏好设置等，数据库文件位于 `/var/lib/grafana/grafana.db`；它不保存 Prometheus 的指标数据，面板查询结果由数据源实时返回。Grafana 的配置文件通常为 `/etc/grafana/grafana.ini`，本项目未对其做大量定制，主要依赖部署脚本写入的 provisioning 文件完成数据源与仪表盘加载。

文件 provisioning 是 Grafana 推荐的声明式配置方式：管理员把数据源与仪表盘的 YAML 配置文件放在 `/etc/grafana/provisioning/` 下的对应目录，Grafana 启动时自动读取并应用；仪表盘 JSON 文件放在 provisioning 配置指定的目录（本项目为 `/var/lib/grafana/dashboards/`），Grafana 按 `updateIntervalSeconds` 周期性扫描文件变化并加载。Provisioning 的优点是配置可版本化、可随部署脚本重建、无需手工在 UI 中点击；缺点是默认情况下通过 UI 修改的 Provisioned 数据源不可持久化（或需要关闭 `editable`），仪表盘的 UI 修改是否回写 JSON 取决于 provider 的 `allowUiUpdates` 配置。本项目将数据源设置为 `editable: false`，仪表盘 provider 设置为 `editable: true`、`allowUiUpdates: true`、`disableDeletion: false`，即允许在 UI 中临时调整面板并保存到 Grafana 数据库，但如果 JSON 文件被重新写入，文件内容会覆盖数据库中的版本。理解“文件源”与“数据库副本”的关系，是管理仪表盘变更的关键。

| 项目 | 配置/路径 | 说明 |
|---|---|---|
| 版本与安装 | Grafana 9.2.10，RPM 包 `grafana` | 由 `deploy-monitoring.sh` 安装，`systemctl enable --now grafana-server` |
| 监听端口 | 3000 | 访问地址 `http://192.168.43.5:3000`，默认管理员账号 `admin` |
| 配置目录 | `/etc/grafana/`、`/etc/grafana/provisioning/` | 主配置与 provisioning 目录 |
| 数据源配置 | `/etc/grafana/provisioning/datasources/prometheus.yml` | 名称 `Prometheus`，uid `prometheus`，地址 `http://127.0.0.1:9090` |
| 仪表盘 provider | `/etc/grafana/provisioning/dashboards/openstack.yml` | 文件夹 `OpenStack`，扫描间隔 30 秒，允许 UI 更新 |
| 仪表盘目录 | `/var/lib/grafana/dashboards/` | 存放 `openstack-aio.json` 与 `node-exporter-full.json` |
| 验证脚本 | `scripts/verify_grafana.py` | 检查仪表盘、数据源代理、探测与告警查询 |
| 生成工具 | `scripts/gen_grafana_dashboard.py` | 生成 `config/grafana-openstack-dashboard.json` |

表 30-1 本项目 Grafana 部署要点

部署脚本每次执行都会用 `grafana-cli --homepath /usr/share/grafana admin reset-admin-password` 重置管理员密码（密码取自环境变量 `GRAFANA_ADMIN_PASS`），因此修改过密码后再次执行脚本会把密码恢复为脚本配置值，这一点在部署文档中被列为注意事项。由于 Grafana 9190 等需要登录的接口默认使用 HTTP 明文，且默认管理员密码若未修改会带来风险，暴露到不可信网络前应配置 HTTPS、修改默认密码、接入 LDAP/OIDC 或反向代理认证，并通过防火墙限制 3000 端口访问范围。

## 30.2 数据源配置与查询链路

数据源（Data Source）是 Grafana 连接后端存储的抽象，每个数据源有唯一 uid、类型、访问地址、认证方式与查询选项。本项目的数据源配置由部署脚本写入 `/etc/grafana/provisioning/datasources/prometheus.yml`：

```yaml
apiVersion: 1
datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus
    access: proxy
    url: http://127.0.0.1:9090
    isDefault: true
    editable: false
    jsonData:
      timeInterval: 30s
      httpMethod: POST
```

其中 `name` 是界面显示名称，`uid` 是稳定标识，仪表盘 JSON 中的面板通过 `datasource.uid: "prometheus"` 引用数据源，因此 uid 一旦确定不应随意修改，否则所有面板都需要同步更新。`access: proxy` 表示浏览器把查询请求发给 Grafana 后端，由 Grafana 后端代理转发到 Prometheus，这样可以避免浏览器直接访问 Prometheus（尤其是 Prometheus 仅监听内网或被防火墙保护时），也便于统一处理 CORS 与认证；相对的 `access: direct` 由浏览器直连数据源，适用于数据源对用户浏览器可达的场景。`url` 使用 `http://127.0.0.1:9090`，因为 Grafana 与 Prometheus 同机部署，走本机回环最直接；如果 Grafana 部署在 Kubernetes 或另一台主机，需要改为对应可达地址。`isDefault: true` 使新建面板默认选择该数据源；`editable: false` 防止在 UI 中误改后被文件覆盖；`timeInterval: 30s` 告诉 Grafana Prometheus 的抓取间隔，用于范围查询的步长计算与 `$__rate_interval` 等变量的推导；`httpMethod: POST` 让查询请求以 POST 方式发送，适合较长 PromQL 表达式。

```text
  浏览器 (用户)
     │  HTTPS/HTTP :3000
     ▼
  ┌─────────────────────────────────────────────┐
  │ Grafana 9.2.10 后端 (:3000)                 │
  │  ├─ 认证/会话                                │
  │  ├─ Dashboard / Panel / Variable 渲染        │
  │  ├─ 数据源配置 (provisioning, uid=prometheus)│
  │  └─ 数据源代理 /api/datasources/proxy/uid/...│
  └───────────────────┬─────────────────────────┘
                      │ HTTP POST /api/v1/query 或 query_range
                      ▼
  ┌─────────────────────────────────────────────┐
  │ Prometheus 2.53.3 (:9090)                   │
  │  ├─ PromQL 解析与求值                        │
  │  ├─ TSDB 查询 (Head + Blocks)                │
  │  └─ /api/v1/query, /api/v1/query_range, ...  │
  └───────────────────┬─────────────────────────┘
                      │ 读取时序样本
                      ▼
              /var/lib/prometheus/data
```

*图 30-1 Grafana 数据源代理查询链路与 provisioning 加载路径*

验证数据源是否可用有多种方式。最直接的是在 Grafana 界面进入 Configuration → Data sources，选择 Prometheus 点击 Save & test；也可以调用 Grafana 的代理接口，以面板实际使用的路径查询 Prometheus，例如 `GET /api/datasources/proxy/uid/prometheus/api/v1/query?query=openstack_nova_total_vms`，该接口需要管理员认证（Basic Auth 或 API Token）。`scripts/verify_grafana.py` 正是使用 Basic Auth 访问这个代理接口，确认返回结果非空，从而验证“Grafana 到 Prometheus 的代理链路”而不仅仅是 Prometheus 本身可用。如果直接访问 Prometheus 正常但 Grafana 面板无数据，优先检查数据源 `url` 是否可在 Grafana 所在网络访问、uid 是否与面板引用一致、`httpMethod` 与代理是否被中间件拦截、查询时间范围与面板时区是否正确。

## 30.3 Dashboard、Panel 与 Variable 模型

Grafana 的仪表盘在存储层是一个 JSON 文档，顶层包含元数据与面板数组。`title`、`uid`、`tags`、`timezone`、`schemaVersion`、`version` 描述仪表盘身份与版本；`time` 定义默认时间范围（本项目 `now-6h` 到 `now`），`refresh` 定义自动刷新间隔（本项目 `30s`）；`links` 定义外部链接（本项目自建仪表盘添加了 Prometheus 与 Alertmanager 两个链接）；`annotations` 定义事件标注源；`templating.list` 定义变量；`panels` 是面板与行（row）的数组。面板通过 `gridPos` 在 24 列网格上定位，`x`、`y` 为起始列与行，`w`、`h` 为宽与高；`type` 决定面板类型，如 `stat`、`timeseries`、`table`、`bargauge`、`piechart`、`row`；`datasource` 指定数据源 uid；`targets` 是查询列表，每个查询有 `refId`、`expr`、`legendFormat`、`instant`、`range` 等字段；`fieldConfig` 定义单位、阈值、数值映射、自定义绘制样式；`options` 定义图例、提示、方向、颜色模式等交互与显示选项。

```json
{
  "id": 6,
  "type": "stat",
  "title": "当前告警数",
  "datasource": { "type": "prometheus", "uid": "prometheus" },
  "gridPos": { "x": 20, "y": 1, "w": 4, "h": 6 },
  "fieldConfig": {
    "defaults": {
      "unit": "none",
      "thresholds": {
        "mode": "absolute",
        "steps": [
          { "color": "green", "value": null },
          { "color": "red", "value": 1 }
        ]
      }
    },
    "overrides": []
  },
  "options": {
    "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false },
    "colorMode": "background",
    "graphMode": "none",
    "textMode": "auto"
  },
  "targets": [
    {
      "refId": "A",
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "expr": "count(ALERTS{alertstate=\"firing\"}) or vector(0)",
      "legendFormat": "firing",
      "instant": true,
      "range": false
    }
  ]
}
```

以上片段来自本项目自建仪表盘中的“当前告警数”面板（略去部分顶层字段）。它使用 `stat` 类型、瞬时查询 `instant: true`、`reduceOptions.calcs: ["lastNotNull"]` 取最后一个非空值，阈值 0 为绿色、1 及以上为红色，`colorMode: background` 以背景色突出状态。这个例子说明了面板 JSON 的几个关键点：`instant` 与 `range` 决定查询模式，stat 类面板通常使用瞬时查询，timeseries 面板通常使用范围查询；`expr` 中的双引号需要 JSON 转义；`legendFormat` 支持模板变量如 `{{tenant}}`、`{{service}}`，用于把返回序列的标签渲染为图例名称；`fieldConfig.defaults.unit` 决定数值格式化方式，例如 `percent`、`bytes`、`Bps`、`s`、`decmbytes`、`short`；`thresholds.steps` 按值区间配置颜色，但在黑白印刷或色觉障碍场景下不应仅依赖颜色传达含义，后文会专门讨论。

变量（Variable）用于让仪表盘支持交互式筛选，例如按实例、项目、服务、挂载点切换数据。变量定义在 `templating.list` 中，支持 `query`（通过数据源查询标签值，例如 `label_values(node_load1, instance)`）、`custom`（手工候选值）、`constant`、`datasource` 等类型，可以配置 `multi`、`includeAll`、`regex`、`sort`、`refresh` 等选项；在面板的 PromQL 中通过 `$variable` 或 `${variable:regex}` 引用。本项目自建 `openstack-aio` 仪表盘面向固定的单节点环境，`templating.list` 为空，没有配置变量；社区仪表盘 Node Exporter Full 则内置了 job、instance 等变量，可切换节点查看。增加变量时应注意：变量查询依赖数据源可用，若数据源响应慢会导致仪表盘加载变慢；`includeAll` 生成的 `All` 值在 PromQL 中通常配合正则匹配使用，需要设置合适的 `allValue`（如 `.*`）；变量值中若包含特殊字符，应使用正则转义或 `:regex` 格式，避免注入或查询失败。

## 30.4 PromQL 面板查询与图表选型

面板查询的核心是 `targets` 数组。每个 target 至少包含 `refId` 与 `expr`（PromQL），可选 `legendFormat`、`instant`、`range`、`format`、`interval`、`step` 等。对于 `timeseries`、`bargauge`、`piechart` 等范围面板，通常让 `instant` 为 false、`range` 为 true（或直接省略，由面板类型与查询编辑器决定），Grafana 会把面板时间范围与步长传给 Prometheus 的 `/api/v1/query_range`；对于 `stat`、`table` 等需要当前值或快照的面板，通常使用 `instant: true`、`range: false`，Grafana 调用 `/api/v1/query` 取当前时刻（或时间范围末端）的值。`format: "table"` 会把查询结果以表格形式返回，适合 `table` 面板展示多标签列；`legendFormat` 决定图例文本，例如 `{{tenant}} 已用` 会把序列的 `tenant` 标签值渲染到图例中；如果表达式返回多条序列但未设置 legendFormat，图例会显示完整标签集合，通常过于冗长。查询中还应注意 `interval` 与 `step` 的控制：Grafana 默认根据时间范围与面板像素宽度自动计算步长，并结合数据源的 `timeInterval` 避免过密采样；如果需要固定步长，可在查询选项中设置 `Min step` 或 `interval`，但要确保步长不小于抓取间隔，否则会出现重复点或阶梯状曲线。

图表选型应服务于要回答的问题。状态类问题（服务是否 UP、告警数量、当前实例数）适合 `stat` 面板，用大号数字与文字映射表达；趋势类问题（CPU 随时间变化、网络吞吐、队列积压）适合 `timeseries` 折线图；分布与构成类问题（实例状态占比）适合 `piechart` 环形图或 `bargauge` 条形图，但饼图不适合精确比较多个相近数值，类别过多时应改用条形图或表格；精确明细与多标签属性（Nova 服务状态表、Neutron agent 状态表）适合 `table` 面板；资源配额与使用量的对比适合 `bargauge` 或带阈值线的 `timeseries`；行分隔用 `row` 面板把仪表盘划分为“概览、计算、网络、主机资源、可用性探测”等区域，提升可读性。自建 `openstack-aio` 仪表盘共 29 个面板条目，其中 5 个 row、14 个 stat、5 个 timeseries、2 个 table、2 个 bargauge、1 个 piechart，这种以 stat 总览加分区明细为主的结构适合日常巡检。

| 面板类型 | 适用问题 | 本项目示例 | 使用注意 |
|---|---|---|---|
| `stat` | 当前状态、计数、比例 | 核心服务 UP/DOWN、实例总数、当前告警数、CPU/内存/根分区使用率 | 配置单位、阈值与数值映射；无数据时用 `or vector(0)` 兜底 |
| `timeseries` | 随时间变化的趋势 | CPU/内存/根分区趋势、vCPU 与内存配额、系统负载、网卡吞吐、探测耗时 | 合理设置图例、填充与坐标轴；控制序列数量 |
| `table` | 多列明细与状态清单 | Nova 服务状态、Neutron Agent 状态 | 使用 `format: "table"` 与瞬时查询；列宽与排序 |
| `bargauge` | 配额与实际用量对比 | Placement 资源分配、子网 IP 使用/总量 | 设置 `min: 0`、方向与显示模式；颜色外还要有数值标签 |
| `piechart` | 构成占比 | 实例状态分布环形图 | 类别少时使用；图例显示值与百分比，避免仅靠颜色区分 |
| `row` | 分区与折叠 | 概览、计算、网络、主机资源、可用性探测 | 用标题分组，保持面板顺序与阅读路径一致 |

表 30-2 常用面板类型与本项目应用

在 PromQL 与面板的配合上，有几个来自本项目仪表盘的具体模式值得参考。第一，“核心服务状态”面板使用 5 条 target，每条 target 的表达式为 `label_replace(openstack_nova_up, "service", "nova", "", "")` 等，把五个不同指标名统一补充 `service` 标签，`legendFormat` 为 `{{service}}`，配合数值映射 1→UP、0→DOWN，在一个 stat 面板中展示五项服务状态。第二，“各项目 vCPU 使用 / 配额”面板使用两条范围查询，分别查询 `openstack_nova_limits_vcpus_used` 与 `openstack_nova_limits_vcpus_max`，图例分别为 `{{tenant}} 已用` 与 `{{tenant}} 配额`，用同一条时间轴展示用量与上限。第三，“Placement 资源分配”面板用 `openstack_placement_resource_usage` 与 `openstack_placement_resource_total` 两条瞬时查询，图例分别为 `{{resourcetype}} 已用` 与 `{{resourcetype}} 总量`。第四，“根分区使用率”面板使用 `100 * (1 - avg(node_filesystem_avail_bytes{mountpoint="/"}) / avg(node_filesystem_size_bytes{mountpoint="/"}))`，在单机场景下简洁有效，但扩展到多机时应注意前文提到的聚合偏差。第五，“Nova 服务状态”与“Neutron Agent 状态”表格直接查询 `openstack_nova_agent_state` 与 `openstack_neutron_agent_state`，`format: "table"`、瞬时查询，让 Prometheus 返回的标签（service、hostname、adminState 等）自动成为表格列，再在 Grafana 中通过字段覆盖或列配置调整显示。这些模式说明，面板设计的第一步是确定问题与图形，第二步才是写 PromQL 与配置 JSON，而不是反过来。

### 30.4.1 变量、链接与时间控制的配置要点

Variable 让仪表盘从“固定视图”变为“可筛选视图”。Grafana 变量按来源可分为查询变量（`query`，从数据源查询标签值）、自定义变量（`custom`，逗号分隔的候选值）、间隔变量（`interval`，用于刷新步长）、数据源变量（`datasource`）、常量变量（`constant`）与文本变量（`textbox`）；按取值可分为单选与多选，多选时还支持 `includeAll`。查询变量通常写成 `label_values(up, job)` 或 `label_values(node_cpu_seconds_total, instance)`，并可用 `regex` 过滤、用 `sort` 排序、用 `refresh` 控制何时重新取值（页面加载、时间范围变化或从不刷新）。在面板表达式中使用 `$instance` 或 `${instance:regex}` 引用变量，多选时 Grafana 会自动展开为 `a|b|c` 形式，适合配合 `=~` 正则匹配。本项目自建仪表盘 `openstack-aio` 的 `templating.list` 为空，查询直接面向单节点固定实例，因此没有变量；当平台扩展到多台物理主机或多套 OpenStack 集群时，建议引入 `instance`、`job`、`tenant` 等变量，并让所有面板表达式与图例统一引用这些变量，避免复制多份仪表盘。使用变量时要注意查询变量本身的基数与耗时，候选值过多时应加过滤条件或改用 `custom` 变量，防止下拉框加载缓慢。

Dashboard 的交互还可以通过链接、时间控制与注释来增强。`links` 定义仪表盘级链接，本项目把 Prometheus 与 Alertmanager 地址放在顶部，方便从监控视图跳转到查询与告警治理界面；面板级 `links` 可以进一步下钻到具体查询或日志系统，链接 URL 中也可以携带 `${__from}`、`${__to}`、`${__url_time_range}`、`$instance` 等变量，实现时间范围与筛选条件的传递。时间控制方面，仪表盘保存默认时间范围（如 `now-6h`）与刷新间隔，Grafana 会把时间范围转换为 `start`/`end` 参数传给 Prometheus；跨时区协作时应在组织设置中明确时区，避免“本地时间”与“浏览器时间”不一致导致曲线解读偏差。Annotations 即注释层，可以把告警事件、部署变更或外部事件叠加到时间轴上，帮助解释指标突变；本项目未配置注释查询。以下 JSON 片段展示了变量与仪表盘链接的典型写法，可作为扩展参考：

```json
{
  "templating": {
    "list": [
      {
        "name": "instance",
        "label": "实例",
        "type": "query",
        "datasource": { "type": "prometheus", "uid": "prometheus" },
        "query": { "query": "label_values(node_load1, instance)", "refId": "A" },
        "refresh": 1,
        "includeAll": true,
        "multi": true,
        "sort": 1
      }
    ]
  },
  "links": [
    { "title": "Prometheus 查询", "type": "link", "url": "http://192.168.43.5:9090" },
    { "title": "Alertmanager 告警", "type": "link", "url": "http://192.168.43.5:9093" }
  ]
}
```

## 30.5 告警面板、阈值映射与状态表达

Grafana 虽然具备统一告警（Unified Alerting）能力，但本项目采用 Prometheus 规则评估加 Alertmanager 通知的方案，Grafana 不承担告警计算与发送职责，而是通过查询 Prometheus 自动生成的 `ALERTS` 时间序列来展示当前告警状态。Prometheus 在告警规则求值时会维护 `ALERTS` 序列，标签 `alertstate` 取值 `pending` 或 `firing`，并保留告警的 `alertname`、`severity`、`instance`、`job` 等标签；同时维护 `ALERTS_FOR_STATE` 用于记录 pending 起始时间。因此，查询 `count(ALERTS{alertstate="firing"})` 可以得到当前 firing 告警数量，查询 `ALERTS{alertstate="firing"}` 可以列出具体告警序列。自建仪表盘“当前告警数”面板使用 `count(ALERTS{alertstate="firing"}) or vector(0)`，当没有告警时 `count` 返回空向量，`or vector(0)` 将其补为 0，阈值设置为 0 绿色、1 及以上红色，颜色模式为背景，使状态一眼可见。这种“兜底 + 阈值”的组合是告警统计面板的标准写法，避免把“无数据”误显示为空或报错。

状态类面板常使用数值映射（Value Mapping）把布尔或枚举值转换为可读文本。例如“OpenStack 核心服务状态”面板把 1 映射为 `UP`、0 映射为 `DOWN`；“HTTP / TCP 端点探测”面板同样把 `probe_success` 的 1 映射为 `UP`、0 映射为 `DOWN`，`legendFormat` 为 `{{instance}}`，从而在一个 stat 面板中按端点展示 11 个探测结果。数值映射与阈值可以配合使用：映射负责把原始数值翻译为文字，阈值负责决定背景色或文字色。需要注意的是，阈值颜色在黑白打印或灰度屏幕中会退化为不同深浅的灰色，单靠红绿区分状态并不可靠，因此映射文本 `UP`/`DOWN`、面板标题、图例名称与数值本身应当承担主要的信息表达。对于表格形式的状态面板（Nova 服务状态、Neutron Agent 状态），可以直接显示 `openstack_nova_agent_state` 的数值 0/1 或通过字段覆盖映射为文字，但表格本身已经提供了服务名、主机名等上下文，即使灰度打印也能读懂。

“告警面板”还应包括告警明细与跳转入口。自建仪表盘在顶部定义了 `links`，分别跳转到 `http://192.168.43.5:9090` 与 `http://192.168.43.5:9093`，使值班人员可以从仪表盘直接进入 Prometheus 查看规则与告警，或进入 Alertmanager 查看分组、静默与通知状态。若需要更丰富的告警视图，可以增加一个 `table` 面板查询 `ALERTS{alertstate=~"firing|pending"}`，显示 `alertname`、`severity`、`instance`、`job` 等列，并配合 `ALERTS_FOR_STATE` 计算持续时长；也可以通过 Grafana 的 Dashboard 变量筛选告警级别。需要注意，`ALERTS` 序列只存在于告警处于 pending 或 firing 状态时，告警恢复后该序列会在 lookback 窗口后消失，因此表格面板在无告警时显示“无数据”是正常现象，必要时可用 `or vector(0)` 与占位文本处理。关于是否启用 Grafana 统一告警：当前项目没有配置 Grafana 告警规则，告警的唯一来源是 Prometheus 规则与 Alertmanager；若未来有场景需要在 Grafana 内直接基于数据源告警（例如对非 Prometheus 数据源的告警，或希望使用 Grafana 的告警静默与联系点），可以作为扩展方案评估，但应避免与 Prometheus/Alertmanager 形成两套并行告警体系导致口径分裂。

## 30.6 仪表盘 JSON 管理与版本化

仪表盘是重要的运维资产，其查询语句、阈值、面板布局与单位配置都应当像代码一样被管理和审查。Grafana 的仪表盘本质上是 JSON 文档，天然适合用 Git 做版本控制；但仅有 Git 还不够，需要明确“唯一事实来源”以及“文件、生成器、部署脚本”之间的关系。本项目中与仪表盘相关的资产包括三类：`config/grafana-openstack-dashboard.json` 是自建仪表盘的 JSON 源文件，`scripts/gen_grafana_dashboard.py` 是生成该 JSON 的脚本，`scripts/deploy-monitoring.sh` 中又以 heredoc 形式内嵌了一份仪表盘 JSON 并在部署时写入 `/var/lib/grafana/dashboards/openstack-aio.json`；此外，部署脚本会尝试从 grafana.com 下载 Node Exporter Full 到 `/var/lib/grafana/dashboards/node-exporter-full.json`。这种多处副本的现状需要运维人员保持同步：修改面板时，应优先修改生成脚本，重新生成 `config/grafana-openstack-dashboard.json`，再同步更新部署脚本中的内嵌 JSON；否则直接执行部署脚本会用旧版本覆盖 UI 中的修改，造成“改完又变回去”的现象。

| 资产 | 路径 | 作用 | 变更建议 |
|---|---|---|---|
| 仪表盘 JSON 源文件 | `config/grafana-openstack-dashboard.json` | 自建仪表盘完整定义，便于版本管理与审阅 | 变更后与生成器、部署脚本同步；提交前检查 diff |
| 生成脚本 | `scripts/gen_grafana_dashboard.py` | 以代码生成面板与查询，降低手写 JSON 出错 | 修改布局/查询/阈值优先改生成器 |
| 部署脚本内嵌 JSON | `scripts/deploy-monitoring.sh`（第 6 步） | 部署时写入 `/var/lib/grafana/dashboards/openstack-aio.json` | 与源文件保持一致，避免覆盖 UI 修改 |
| Provisioning 配置 | `/etc/grafana/provisioning/dashboards/openstack.yml` | 指定扫描目录、文件夹、更新间隔与 UI 更新策略 | 由部署脚本生成，修改需评估覆盖行为 |
| 运行时仪表盘 | `/var/lib/grafana/dashboards/*.json` | Grafana 实际读取的 JSON 文件 | 可手工导入/替换，重启或等待 30 秒生效 |
| 社区仪表盘 | `/var/lib/grafana/dashboards/node-exporter-full.json` | Node Exporter Full（ID 1860，uid `rYdddlPWk`） | 下载失败可手工导入；建议固定版本（扩展建议） |

表 30-3 本项目仪表盘相关资产与变更建议

JSON 版本化的关键在于稳定标识与可比较的差异。`uid` 是仪表盘在 Grafana 中的唯一标识，面板链接、告警通知、API 调用都可能引用它，因此不应随意修改自建仪表盘的 `uid: "openstack-aio"`；`title` 可以调整，但 `uid` 变化会导致按 uid 查询的脚本（如 `verify_grafana.py`）失效。JSON 中的 `id` 字段在导入时由 Grafana 分配，导出时可能为 `null`，版本化时应避免依赖 `id`；`version` 字段在 UI 保存时递增，用于并发更新冲突检测，通过 HTTP API 导入仪表盘时可以设置 `overwrite: true` 覆盖同名 uid 的仪表盘。Grafana 提供仪表盘导出 API 与导入 API，可以用于备份、迁移与自动化发布：

```bash
# 导出仪表盘 JSON（使用管理员 Basic Auth；口令用占位符表示）
curl -s -u admin:<GRAFANA_ADMIN_PASS> \
  http://127.0.0.1:3000/api/dashboards/uid/openstack-aio \
  | python3 -c "import sys,json; print(json.dumps(json.load(sys.stdin)['dashboard'], ensure_ascii=False, indent=2))" \
  > openstack-aio-backup.json

# 查看当前仪表盘元数据与版本
curl -s -u admin:<GRAFANA_ADMIN_PASS> \
  http://127.0.0.1:3000/api/dashboards/uid/openstack-aio \
  | python3 -c "import sys,json; d=json.load(sys.stdin)['dashboard']; print(d['title'], d['uid'], d['version'], len(d['panels']))"

# 通过 HTTP API 覆盖导入（folderUid 可通过 /api/folders 查询）
curl -s -X POST -u admin:<GRAFANA_ADMIN_PASS> \
  -H 'Content-Type: application/json' \
  http://127.0.0.1:3000/api/dashboards/db \
  -d '{"dashboard":'"$(cat config/grafana-openstack-dashboard.json)"',"overwrite":true,"folderUid":"<FOLDER_UID>"}'
```

在版本化流程上，建议每次仪表盘变更都描述“改了哪个面板、为什么改、查询或阈值如何变化、如何在灰度环境验证”，提交前用 JSON 格式化工具保证缩进一致，避免无关空白造成 diff 噪声；发布前先导出当前版本备份，发布后调用 `/api/dashboards/uid/<uid>` 核对面板数量、版本与关键查询。对于 Node Exporter Full 这类社区仪表盘，部署脚本当前从 `https://grafana.com/api/dashboards/1860/revisions/latest/download` 下载最新修订版，网络不可达时只打印警告并继续，不影响自建仪表盘；在生产环境中建议固定修订版本号或把 JSON 纳入仓库，避免上游更新导致面板结构或查询变化。需要注意，社区仪表盘的 JSON 体量较大，直接提交到仓库前应确认其中不包含敏感信息（如数据源 URL 中的内网地址、注释中的凭据），必要时做脱敏处理。

## 30.7 本项目仪表盘部署与验证脚本

Grafana 的部署集成在 `scripts/deploy-monitoring.sh` 的第 6 步。脚本首先创建 `/etc/grafana/provisioning/datasources`、`/etc/grafana/provisioning/dashboards` 与 `/var/lib/grafana/dashboards` 目录，写入数据源 provisioning 文件与仪表盘 provider 配置，然后通过 heredoc 把自建仪表盘 JSON 写入 `/var/lib/grafana/dashboards/openstack-aio.json`；接着尝试下载 Node Exporter Full，下载失败只输出警告并删除不完整文件；之后把仪表盘目录属主设置为 `grafana:grafana`、权限设置为目录 755、JSON 文件 644，把 provisioning 文件属主设置为 `root:grafana`、权限 640；最后启用并启动 `grafana-server.service`，用 `grafana-cli` 重置管理员密码并重启服务使其生效。仪表盘 provider 的 `updateIntervalSeconds: 30` 意味着 Grafana 每 30 秒扫描一次目录，文件更新后会自动重新加载；也可以重启服务立即生效。使用 `--skip-grafana` 参数时，脚本不会安装 Grafana、不会写 provisioning 与仪表盘文件，第 6 步会打印跳过提示，适合只部署 Prometheus 与 Exporters 的场景。

部署完成后的验证由 `scripts/verify_grafana.py` 完成。该脚本使用 Python 标准库，向 `http://127.0.0.1:3000` 发起请求，使用管理员账号的 Basic Auth（账号密码写在脚本中，部署到新环境时应按实际密码修改，书籍示例以占位符表示）；它依次执行三类检查：第一，按 uid 读取 `openstack-aio` 与 `rYdddlPWk` 两个仪表盘，打印标题、面板数量与版本，预期自建仪表盘标题为“OpenStack 单节点监控”、面板数 29，Node Exporter Full 面板数约 28；第二，通过 Grafana 数据源代理路径 `/api/datasources/proxy/uid/prometheus/api/v1/query` 查询 `openstack_nova_total_vms`，验证 Grafana 到 Prometheus 的代理链路与数据源配置；第三，直接查询 Prometheus 验证关键探测与告警数据，包括 OVSDB 端点 `probe_success{instance="127.0.0.1:6640"}`、Glance 端点 `probe_success{instance="http://192.168.43.5:9292/"}`、探测失败计数 `count(probe_success == 0)` 与 `ALERTS` 序列。脚本输出中，代理查询应返回实例总数，探测成功值应为 1，失败计数应为 0，`ALERTS` 在无活跃告警时应为空。若某项检查异常，可以结合下表逐项排查。

| 验证项 | 预期结果 | 异常时的排查方向 |
|---|---|---|
| 访问 `:3000` | 返回登录页或首页 HTML | `systemctl status grafana-server`、`ss -lntp | grep 3000`、日志 `journalctl -u grafana-server` |
| 读取 `openstack-aio` | 存在，标题“OpenStack 单节点监控”，面板数 29 | 检查 `/var/lib/grafana/dashboards/openstack-aio.json` 是否写入、provider 路径与权限、日志中的 provision 错误 |
| 读取 `rYdddlPWk` | 存在，约 28 个面板 | 检查 Node Exporter Full 下载是否失败；失败时自建仪表盘不受影响，可手工导入 |
| 数据源代理查询 | 返回 `openstack_nova_total_vms` 数值 | 检查 provisioning 数据源 `url`、uid、Grafana 到 127.0.0.1:9090 的连通性、Prometheus 是否有数据 |
| `probe_success` 检查 | OVSDB 与 Glance 探测值为 1 | 检查 blackbox_exporter 与对应端点，是否会因服务重启短暂为 0 |
| `ALERTS` 检查 | 无活跃告警时为空 | 有告警时核对 Prometheus `/api/v1/alerts` 与 Alertmanager，属正常现象 |
| 登录与密码 | 可用管理员账号登录 | 使用 `grafana-cli --homepath /usr/share/grafana admin reset-admin-password` 重置并重启 |

表 30-4 Grafana 部署验证项与排查方向

除了运行验证脚本，日常运维还可以使用 Grafana 的健康检查与搜索 API：`GET /api/health` 返回数据库与服务状态，`GET /api/search?query=OpenStack` 列出文件夹与仪表盘，`GET /api/datasources` 查看数据源配置（需管理员认证）。查看 provisioning 日志时，可使用 `journalctl -u grafana-server -n 100 | grep -i provision`，常见错误包括 JSON 语法错误、panel id 重复、数据源 uid 不存在、文件权限不足导致 grafana 用户无法读取等。如果修改了 provisioning 文件（例如数据源地址），需要重启 Grafana 或等待重新加载；如果只修改了仪表盘 JSON 文件，等待 30 秒扫描周期即可，也可通过界面或 API 触发重新加载。修改密码后不要把界面保存与脚本部署混用：脚本每次部署都会重置管理员密码为环境变量值，如果希望保留自定义密码，应在部署时传入 `GRAFANA_ADMIN_PASS` 或不执行密码重置逻辑（扩展建议）。

从交付验收的角度，建议把验证分为“服务可用、配置生效、查询可用、展示可用”四步，并保存验证输出作为部署记录。服务可用通过 `systemctl is-active grafana-server`、`ss -lntp` 与 `curl -sf http://127.0.0.1:3000/api/health` 判断；配置生效通过读取 `/api/dashboards/uid/openstack-aio` 与日志中的 provisioning 信息判断；查询可用通过数据源代理查询与 `/api/datasources` 判断；展示可用则需要人工打开仪表盘，确认核心面板有数据、状态映射正确、阈值符合预期、图例与单位清晰。脚本自动检查可以覆盖前三步的大部分内容，但“面板是否真正回答运维问题”“图例与阈值在灰度下是否可读”仍需要人工评审。每次升级 Grafana、调整 Prometheus 指标或变更 Exporters 后，都应重新执行这套验证并对比前后结果，避免因模板、查询或标签变化导致面板在无声无息中失效。对于验收记录，至少保留 Grafana 版本、仪表盘 uid 与版本号、验证时间、关键查询结果与异常项处理结论，便于回溯与交接。

## 30.8 黑白印刷友好可视化原则

本书采用黑白印刷，插图与图表以灰度和线型表达信息，不依赖颜色语义。这一约束不仅服务于印刷，也符合可访问性设计：约有一定比例的读者存在色觉障碍，投影仪、打印件或低质量显示器也会让颜色区分失效。因此，Grafana 仪表盘设计应遵循“形状与文字优先、颜色辅助”的原则。具体而言，状态不能只用红绿表达，应在数值映射中写明 `UP`/`DOWN`、`正常`/`异常`，或使用不同图标、不同面板位置与文字摘要；折线图不能只靠颜色区分多条序列，应使用不同线型、数据点标记、直接标注或分离面板，并保证图例名称清晰；饼图与条形图应显示数值与百分比标签，类别较多时改用排序后的表格或条形图；阈值信息应同时出现在数字、单位、标题或注释中，而不是仅靠背景色。

在布局与信息密度上，应保持“一屏回答核心问题、分区展开细节”的阅读路径。本项目自建仪表盘按“概览—计算—网络—主机资源—可用性探测”组织，顶部概览区放置核心服务状态、实例总数、运行中实例、镜像/网络/项目数量与当前告警数，后续分区逐层展开，读者不需要在多个页面间跳转即可完成巡检；面板按 24 列网格对齐，同一行面板高度一致，标题直接说明指标与单位（如“各项目内存使用 / 配额 (MB)”）。时间范围与刷新间隔应统一（本项目默认最近 6 小时、30 秒刷新），避免同一屏幕上不同面板使用不同时间窗口造成误判；坐标轴应设置合理的下限（如 `axisSoftMin: 0`）与单位（percent、bytes、Bps、s、decmbytes），避免使用截断坐标轴夸大波动；折线样式保持简洁（`drawStyle: line`、`lineWidth: 1`、`fillOpacity` 较低、`gradientMode: none`、`spanNulls: true`），避免渐变与 3D 效果在黑白打印中变成难以分辨的灰块。表格应保留表头、对齐数字、限制列宽，图例放在底部或右侧并显示最后一个非空值，方便读者不悬停也能读出关键数值。

| 设计维度 | 推荐做法 | 应避免的做法 |
|---|---|---|
| 状态表达 | 文字映射（UP/DOWN）+ 数值 + 位置/图标 | 只靠红绿颜色区分正常/异常 |
| 多条序列区分 | 线型、标记点、直接标注、分面板、图例 | 仅靠颜色区分，图例过长或名称模糊 |
| 数值格式 | 明确单位（%、bytes、Bps、s、MB）与小数位 | 单位缺失、比例与百分数混用、科学计数法难读 |
| 图形选择 | 趋势用折线、构成用少量扇区或条形、明细用表格 | 3D 饼图、类别过多饼图、仅靠面积比较 |
| 布局 | 24 列网格、分区行、标题即结论、统一时间范围 | 面板随意堆叠、时间范围不一致、刷新周期混乱 |
| 对比度 | 深色线条、浅色背景、足够字号与留白 | 低对比度渐变、密集网格线、过小字体 |
| 交互与钻取 | 面板链接、图例数值、阈值说明、跳转 Prometheus/Alertmanager | 只能悬停查看、缺少上下文与排障入口 |

表 30-5 黑白印刷与可访问性友好的可视化设计清单

在 Grafana 中落实这些原则，需要利用好面板选项与字段配置。`fieldConfig.defaults.unit` 负责单位格式化，`decimals` 控制小数位，`thresholds` 控制分档，`mappings` 负责状态文字转换；`options.legend` 的 `displayMode`、`placement` 与 `calcs` 决定图例信息量，`tooltip.mode`（`single` 或 `multi`）决定交互提示；`custom.spanNulls: true` 避免缺失数据被连线造成误读，`stacking` 只在确实需要表达构成时使用。对于需要打印的仪表盘，可以在设计时预览灰度效果（将截图转为灰度或打印预览），检查文字是否可读、线条是否可区分、阈值是否仍有意义。更重要的是，仪表盘只是可观测性的“展示层”，每个面板都应有清晰的数据来源与查询语义，链接能够下钻到 Prometheus 查询或 Alertmanager 告警；无法解释含义、长期无人查看或数据不可信的面板应及时删除或改造，避免仪表盘变成“看起来很专业但没人使用”的装饰。

## 30.9 故障排查与常见问题

Grafana 的故障通常集中在“访问与登录”“provisioning 加载”“数据源查询”“面板渲染”四个层面。访问与登录问题先检查服务状态、端口监听、进程日志与管理员密码；provisioning 问题检查文件路径、YAML/JSON 语法、文件权限与日志中的 provision 错误；数据源问题先用数据源代理接口验证 Grafana 到 Prometheus 的链路，再回到 Prometheus 侧检查目标与指标；面板渲染问题则检查查询表达式、时间范围、时区、变量取值、单位与阈值配置。按照“从外到内、从配置到数据”的顺序排查，可以避免在错误的层次反复尝试。

| 现象 | 可能原因 | 排查与处理 |
|---|---|---|
| 无法访问 `:3000` | 服务未启动、端口冲突、防火墙 | `systemctl status grafana-server`、`journalctl -u grafana-server -n 100`、`ss -lntp | grep 3000` |
| 无法登录 | 密码被修改或重置脚本未生效 | `grafana-cli --homepath /usr/share/grafana admin reset-admin-password` 后重启服务 |
| 仪表盘列表为空 | JSON 文件未写入、provider 路径错误、权限不足 | 检查 `/var/lib/grafana/dashboards`、provider 的 `options.path`、文件属主 `grafana`、日志中的 provision 错误 |
| 仪表盘 JSON 未生效 | JSON 语法错误、uid 冲突、panel id 重复、等待时间未到 | `python3 -m json.tool` 校验、等待 30 秒扫描或重启、查看日志 |
| 面板显示 No data | 数据源不可达、时间范围无数据、查询表达式错误、变量为空 | 先调数据源代理接口；再在 Prometheus 查询同一表达式；检查时间范围与变量 |
| 所有面板都无数据 | 数据源 `url` 错误、Prometheus 不可达、uid 引用错误 | 检查 provisioning 数据源配置与 Prometheus 状态；保存并测试数据源 |
| UI 修改被还原 | 文件 provisioning 覆盖了数据库版本 | 确认 provider 的 `allowUiUpdates`；把最终修改回写到生成器/JSON 源文件；或调整部署流程 |
| 仪表盘加载缓慢 | 面板查询过多、时间范围过长、序列基数高 | 减少面板查询数、缩短时间范围、使用记录规则或提高步长、限制变量查询范围 |
| 社区仪表盘缺失 | 下载失败（网络受限） | 查看部署日志警告；从 Grafana UI 导入 ID 1860 或手工放置 JSON 后重启 |

表 30-6 Grafana 常见故障与排查

需要特别注意“文件 provisioning 与 UI 修改”的冲突。本项目 provider 配置为 `editable: true`、`allowUiUpdates: true`、`disableDeletion: false`，运维人员可以直接在 UI 中调整面板并保存，Grafana 会把修改保存到数据库；但只要部署脚本再次执行，`/var/lib/grafana/dashboards/openstack-aio.json` 会被重新覆盖写入，Grafana 在扫描文件时检测到变化，又会用文件内容覆盖数据库中的版本。因此，任何希望长期保留的 UI 修改都必须回写到生成脚本与 JSON 源文件，并同步到部署脚本；否则应把 `allowUiUpdates` 设为 false 或关闭文件覆盖策略。类似地，若通过 API 导入同名 uid 的仪表盘，应确保 `overwrite: true` 且文件夹 uid 正确，导入后核对版本与面板数量；备份文件应保存在仓库之外或受控目录，避免把包含内网地址与账号信息的导出 JSON 提交到公开仓库。

最后，从系统运维角度，Grafana 的账号与访问安全应与监控栈整体考虑。默认管理员账号仅用于实验环境，生产环境应修改默认密码、启用 HTTPS、限制 3000 端口的访问来源、配置组织与团队权限、按角色分配查看与编辑权限，并定期审计数据源与仪表盘变更。由于 Grafana 数据源代理会代表用户访问 Prometheus，数据源权限实际上等价于对 Prometheus 数据的访问权限；如果 Prometheus 本身无认证，Grafana 的认证就只能保护“界面入口”，不能保护底层 API。因此，完整的加固应同时覆盖 Grafana、Prometheus、Alertmanager 与 Exporters，这与前几章提到的“无认证暴露”限制相呼应，是实验环境走向生产环境时必须补齐的一环。

## 本章小结

本章围绕 Grafana 9.2.10 讲解了从部署、配置、查询到可视化治理的完整链路。Grafana 不存储指标，而是通过数据源配置连接 Prometheus，以 Dashboard、Panel、Variable 组织查询与展示；文件 provisioning 把数据源、仪表盘目录与扫描策略声明化，本项目通过 `/etc/grafana/provisioning/datasources/prometheus.yml` 配置 uid 为 `prometheus` 的代理数据源，通过 `openstack.yml` 以 30 秒扫描间隔加载 `/var/lib/grafana/dashboards/` 下的 JSON，自建仪表盘 `openstack-aio` 含 29 个面板，社区仪表盘 Node Exporter Full 提供节点级明细。Dashboard JSON 由元数据、面板数组、查询目标、字段配置与选项组成，理解 `gridPos`、`type`、`targets`、`fieldConfig`、`instant`/`range` 与 `legendFormat` 是编写和审阅面板的基础；PromQL 与面板类型要匹配问题，stat 看状态、timeseries 看趋势、table 看明细、bargauge 看配额对比、piechart 看少量构成、row 做分区。

告警展示依赖 Prometheus 的 `ALERTS` 序列，本项目用 `count(ALERTS{alertstate="firing"}) or vector(0)` 与阈值、数值映射展示当前告警，Grafana 本身不承担告警评估与发送。仪表盘资产应像代码一样版本化，明确生成器、JSON 源文件、部署脚本内嵌 JSON 与运行时文件之间的关系，避免 UI 修改被部署覆盖；`verify_grafana.py` 通过仪表盘 API、数据源代理与关键 PromQL 验证部署结果，结合日志、健康检查与故障表可快速定位问题。可视化设计应遵循黑白印刷与可访问性原则：状态用文字与位置表达、序列用线型与标注区分、单位与阈值清晰、布局分区统一、避免仅靠颜色与 3D 效果；同时重视 Grafana 与数据源的访问安全。只有把“配置可重建、数据可验证、图形可读、访问可控制”落在日常运维中，仪表盘才能真正成为平台可观测性的入口。

## 思考与实践

1. 请说明 Grafana 数据源配置中 `access: proxy` 与 `direct` 的区别，以及 `uid`、`isDefault`、`editable`、`timeInterval`、`httpMethod` 分别起什么作用；如果 Grafana 迁移到另一台主机，哪些字段需要修改？
2. 阅读自建仪表盘 `openstack-aio` 的面板结构，统计 stat、timeseries、table、bargauge、piechart 与 row 的数量，并说明“核心服务状态”“实例状态分布”“Nova 服务状态”三个面板为什么分别选择 stat、piechart 与 table。
3. 某面板的查询 `count(ALERTS{alertstate="firing"})` 在没有告警时显示 No data，请解释原因并给出两种修复方式；`ALERTS` 序列在告警恢复后为什么还会短暂存在？
4. 说明文件 provisioning 与 UI 修改之间的覆盖关系。如果你在 Grafana UI 中调整了一个面板并希望长期保留，需要修改哪些文件、遵循什么流程？如何用 API 导出与导入仪表盘进行备份和恢复？
5. `verify_grafana.py` 检查了哪些内容？如果脚本报告 `openstack-aio` 不存在、但 `:3000` 可以正常登录，请列出你的排查步骤与需要查看的日志、文件与权限。
6. 选择一个你熟悉的业务场景（例如“判断根分区是否即将写满”），设计一个黑白印刷友好的 Grafana 面板：说明面板类型、PromQL、单位、阈值、图例、文字映射与布局，并解释如何在灰度打印条件下保证信息不丢失。
