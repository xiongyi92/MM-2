# 第 40 章 流水线、升级回滚与 DevOps 构建

> 所属篇章：第五篇 CloudOps 后端架构（第 32–40 章）

## 本章导读

前两章分别解决了“主机与平台内指标可被采集”和“应用与部署包可被描述”的问题，本章要回答的是最后一个、也是最贴近开发者日常的问题：如何把“部署一套新应用”“把已有应用升级到新镜像”“必要时回退到旧版本”“从源码仓库构建镜像并触发部署”这些动作，固化成可重复执行、可审计、可观察的自动化流程。CloudOps 平台用一个不依赖外部工作流引擎的自研执行器来完成这件事：`pipelines.py` 定义流水线与运行记录，用 Python 线程顺序执行步骤；`devops.py` 管理 SCM 仓库与构建记录，在配置了构建器镜像时向集群提交 kaniko Job，否则退化为记录式构建；两者共享 `app_versions` 表，把每一次镜像变更沉淀为版本快照，从而支撑手动与自动回滚。整个模块的设计风格与第 39 章的部署包引擎一致——只依赖标准库与平台已有的 Kubernetes 客户端，不引入 Argo Workflows、Tekton 或 Jenkins 这类重量级组件，把复杂度控制在“单进程、顺序步骤、明确状态”的范围内，便于在单机实验环境中理解、验证与排障。

阅读本章时应抓住三条主线：一是“定义与执行分离”，`pipelines` 保存可复用的流程定义，每次执行都在 `pipeline_runs` 与 `pipeline_steps` 中留下独立记录，修改定义不会篡改历史运行；二是“步骤即动作”，13 种步骤动作通过统一分发函数构造闭包，用同一套成功、失败、跳过规则处理异常；三是“版本与回滚”，升级失败时自动尝试回退旧镜像，`change_image`、`rollback_app` 与修订号回滚提供三种粒度不同的回退手段。本章也会如实说明实现限制，例如提交 kaniko Job 后不等待完成、CI 传入的镜像参数尚未被步骤读取、部署包模式升级不触发自动回滚等。

### 学习目标

- 掌握 `pipelines`、`pipeline_runs`、`pipeline_steps`、`app_versions` 四张表的字段与关系，理解 `deploy`/`upgrade`、`deploy`/`sts`/`custom`、`app`/`yaml` 三组模式字段的含义与校验规则。
- 理解流水线执行引擎的线程模型、步骤状态与运行状态迁移、失败停止、可选步骤跳过以及升级失败自动回滚的触发条件。
- 能够说明 13 种步骤动作的实现要点，尤其是 `apply_bundle` 与 `apply_yaml` 如何复用部署包渲染结果并补齐命名空间与顺序。
- 掌握版本快照、手动升级、手动回滚与修订号回滚的差异，理解 DevOps 构建任务从触发到 kaniko Job 提交、再到联动部署流水线的完整链路与边界。

**关键词**：部署流水线、升级流水线、步骤动作、状态机、版本快照、回滚、SCM 仓库、kaniko 构建

## 40.1 流水线的定位、模式组合与数据模型

流水线要同时服务三类用户场景：第一类是“从零部署”，用户给出应用名、镜像、副本数、端口和服务类型，流水线依次创建 Deployment 或 StatefulSet、创建 Service、等待就绪、做健康检查并记录版本；第二类是“部署包交付”，用户上传一个 YAML、zip 或 Helm tgz 部署包，流水线渲染部署包并逐一应用其中的资源，适用于资源种类较多、需要 ConfigMap 与 Service 配合的复合应用；第三类是“升级与回滚”，用户针对已经存在的工作负载更新镜像，等待滚动更新完成，记录新版本，失败时回退到旧镜像。为了在一张表里表达这些场景，`pipelines` 表引入了三组正交字段：`type` 表示部署或升级（`deploy`/`upgrade`）；`app_type` 表示工作负载类型（`deploy` 对应 Deployment、`sts` 对应 StatefulSet、`custom` 表示由部署包或自定义步骤决定，不限工作负载类型）；`bundle` 与 `kind` 表示是否使用部署包，当 `bundle` 非空时 `_validate_pipeline` 会把 `kind` 置为 `yaml`，否则置为 `app`。这三组字段与 `steps` 字段组合后，可以覆盖实验环境中绝大多数交付与升级需求。

从表结构看，`pipelines` 的 SQLite 初始建表语句只包含经典字段，`app_type`、`bundle`、`steps`、`kind` 四列是在后续版本中通过 `store.py` 的 `MIGRATIONS` 机制以 `ALTER TABLE` 自动补齐的；MariaDB 的建表语句则直接包含全部列，并在 `MIGRATIONS_MYSQL` 中保留同样的补列声明，使从旧库迁移到 MySQL 协议的 MariaDB 时不会缺列。“先建基线表、再声明增量列”保证了升级时不丢数据，也提醒阅读 `store.py` 时要结合 `MIGRATIONS` 才能得到完整表结构。表 40-1 汇总了本章涉及的四张核心表及 DevOps 两张表。

表 40-1 流水线、版本与 DevOps 相关表

| 表名 | 关键字段 | 说明 |
| --- | --- | --- |
| `pipelines` | `name`、`type`、`app_type`、`app`、`namespace`、`image`、`replicas`、`port`、`service_type`、`env` | 流水线定义：类型（`deploy`/`upgrade`）、模式（`deploy`/`sts`/`custom`）与经典参数 |
| `pipelines` | `bundle`、`steps`、`kind`、`description` | 部署包名（经 `_safe_name` 规范化）、步骤 JSON 文本、`app`/`yaml` 自动推导结果、描述 |
| `pipeline_runs` | `pipeline_id`、`pipeline_name`、`type`、`app`、`namespace`、`status`、`trigger`、`params` | 每次执行的快照：状态 `running`/`success`/`failed`（预留 `pending`），触发来源、参数摘要、起止时间 |
| `pipeline_steps` | `run_id`、`seq`、`name`、`status`、`detail`、`started_at`、`finished_at` | 运行中的步骤记录：状态 `running`/`success`/`failed`/`skipped`，`detail` 截断为 2000 字符 |
| `app_versions` | `app`、`namespace`、`image`、`previous_image`、`status`、`note`、`created_at` | 版本快照：新镜像、旧镜像、状态（`active`/`failed`）、备注，是手动与自动回滚的依据 |
| `scm_repos` | `name`（唯一）、`url`、`branch`、`credentials`、`dockerfile`、`image`、`description` | DevOps 源码仓库配置；`credentials` 在列表接口中以 `***` 脱敏返回 |
| `builds` | `repo_id`、`repo_name`、`branch`、`commit_id`、`image`、`tag`、`status`、`trigger`、`user`、`log`、`pipeline_id` | 构建记录：状态 `running`/`success`/`failed` 与逐行追加的构建日志，记录联动触发的流水线编号 |

`pipeline_runs` 中的 `params` 字段保存了本次运行的参数快照。`run_pipeline` 写入的内容包括流水线定义中的 `image`、`replicas`、`port`、`service_type`、`app_type`、`bundle`，以及本次运行传入的 `overrides`（请求体中的 `values`）与 `release_name`（请求体中的 `release_name`，缺省取流水线的 `app`，再缺省取 `name`）。把定义参数复制进运行记录，使事后排查不必担心流水线定义已被修改。需要注意，`app_versions` 只记录镜像维度的变化，不保存完整的 YAML 或 Helm values 快照，因此对部署包流水线而言，`version` 步骤写入的 `image` 字段实际会退化为部署包名称或空字符串，这是版本模型面向“镜像升级”场景设计的直接结果。

## 40.2 定义校验、模式推导与默认步骤生成

创建流水线的接口是 `POST /api/pipelines`，更新接口是 `PUT /api/pipelines/<pid>`，两者都先经过 `_clean_pipeline(data, partial)` 做字段清洗与单项校验，再由 `_validate_pipeline(c)` 做跨字段校验。`_clean_pipeline` 完整模式处理所有字段，部分更新模式只处理请求体出现的字段，合并到原记录后再做完整校验。字段级规则如下：`name` 不能为空；`type` 只能是 `deploy` 或 `upgrade`；`app_type` 缺省为 `deploy`，只能是 `deploy`、`sts`、`custom` 之一；`bundle` 非空时先经 `bundles._safe_name` 规范化，提前阻断非法文件名；`steps` 经 `_clean_steps` 清洗后以 JSON 文本入库；`app` 强制转为小写；`namespace` 缺省为 `default` 并须匹配 `^[a-z0-9]([-a-z0-9]{0,50}[a-z0-9])?$`；`replicas` 必须为 0 到 20 的整数；`port` 必须为 1 到 65535 的整数；`service_type` 只能是 `ClusterIP`、`NodePort`、`LoadBalancer`；`env` 允许传多行字符串或字典（字典会被拼成 `KEY=VALUE` 行）；`description` 截断为 300 字符。

`_clean_steps` 对步骤列表的清洗相对宽松但边界清晰：`steps` 为空字符串或 `null` 返回空数组；字符串先按 JSON 解析，解析失败抛出“steps 需为 JSON 数组”；不是数组同样报错；数组中的每一项必须是对象，否则抛出“第 N 个步骤格式错误”；`action` 必须在 `STEP_ACTIONS` 常量列出的 13 种动作之中，否则抛出“第 N 个步骤 action 不支持”；步骤的 `name` 缺省取 `action` 值并截断到 80 字符；除 `name`、`action` 之外的所有非空字段原样保留，因此 `image`、`replicas`、`timeout`、`required`、`bundle`、`yaml` 等动作私有参数都可以在步骤中自由声明，由执行阶段按动作解释。这种“通用结构 + 动作私有参数”的设计类似 CRD，新增动作只需在 `_build_action` 中增加分支。

`_validate_pipeline` 负责跨字段约束：对于 `custom` 模式，要求 `bundle` 与 `steps` 至少有一个非空，否则抛出“自定义模式（custom）需要上传部署包或配置步骤”，同时不要求 `app` 与 `image`；对于 `deploy` 与 `sts` 模式，要求 `app` 非空且符合命名规范，若 `bundle` 与 `steps` 都为空则必须提供 `image`，且 `image` 中不得包含空格，错误信息统一为“镜像地址不能为空且不能含空格”。校验的最后一步是根据 `bundle` 是否为空设置 `kind`：有部署包为 `yaml`，否则为 `app`，并在 `update_pipeline` 中把合并记录推导出的 `kind` 回填到待更新字段，保证局部更新不会让 `kind` 与 `bundle` 脱节。删除流水线时，`delete_pipeline` 会先删除其所有运行记录对应的步骤，再删除运行记录，最后删除流水线本身，避免遗留孤立的步骤行。所有写操作都会在路由层记录审计日志，动作分别为“创建流水线”“修改流水线”“删除流水线”“执行流水线”。

当流水线没有显式配置 `steps` 时，执行阶段会调用 `_default_steps(p)` 按模式自动生成步骤序列。表 40-2 给出了五种典型组合的默认步骤。默认步骤遵循统一节奏：校验集群与命名空间、执行核心动作、等待就绪、健康检查、记录版本。部署包模式步骤带 `bundle` 且 `rollout` 的 `kind` 为 `auto`，表示等待本次已应用的 Deployment 与 StatefulSet；健康检查设置 `"required": False`，失败只标 `skipped` 不中断流水线；升级模式第二步的额外 `noop-check` 校验目标存在并读取当前镜像，是自动回滚的前提。

表 40-2 按模式自动生成的默认步骤

| 流水线组合 | 生成的步骤序列（按顺序） |
| --- | --- |
| 任意模式 + 配置了 `bundle` | `noop-check` → `apply_bundle`（带 bundle）→ `rollout`（`kind: auto`，240 秒）→ `health`（`required: false`）→ `version`（带 bundle） |
| `deploy` + `app_type=deploy` | `noop-check` → `deploy` → `service` → `rollout`（240 秒）→ `health` → `version` |
| `deploy` + `app_type=sts` | `noop-check` → `statefulset` → `service` → `rollout`（240 秒）→ `health` → `version` |
| `upgrade` + `app_type=deploy` 或 `sts` | `noop-check` → `noop-check`（校验目标与旧镜像）→ `image`（`kind` 为 Deployment/StatefulSet）→ `rollout`（240 秒）→ `health` → `version`（`upgrade: true`） |
| `custom` 且无 `bundle` | 仅 `noop-check` |

显式配置步骤时，用户可以用细粒度的动作完全接管流程。下面是一个 StatefulSet 部署流水线的创建示例，五个步骤与仓库测试脚本 `scripts/test_platform_r1_r7.py` 中的用法一致，步骤中分别覆盖了副本数、端口与 `env`，并在 `rollout` 中显式指定等待 StatefulSet；请求体中的令牌为占位符。

```json
{
  "name": "验证-sts部署",
  "type": "deploy",
  "app_type": "sts",
  "app": "cloudops-sts-demo",
  "namespace": "default",
  "image": "nginx:alpine",
  "replicas": 1,
  "port": 80,
  "service_type": "ClusterIP",
  "steps": [
    {"name": "部署 StatefulSet", "action": "statefulset", "replicas": 1, "port": 80, "env": "MODE=sts"},
    {"name": "创建 Service", "action": "service", "port": 80, "target_port": 80, "service_type": "ClusterIP"},
    {"name": "等待就绪", "action": "rollout", "kind": "StatefulSet", "timeout": 240},
    {"name": "健康检查", "action": "health"},
    {"name": "记录版本", "action": "version"}
  ],
  "description": "演示：StatefulSet 部署流水线"
}
```

```bash
# 创建流水线并执行（run 请求体可为空；也可携带 release_name 与 values 覆盖）
curl -sS -X POST "http://192.168.43.5:30888/api/pipelines" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d @pipeline-sts.json
curl -sS -X POST "http://192.168.43.5:30888/api/pipelines/3/run" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" -d '{}'
# 返回 {"code":0,"data":{"run_id":12}}；再用 GET /api/pipelines/runs/12 查询步骤结果
```

`GET /api/pipelines/meta` 返回三种 `app_types` 与前端展示的 11 种 `step_actions`；`noop-check` 未列入其中，因为它是默认步骤内部使用的校验动作，但通过 API 提交包含它的步骤是合法的。测试脚本创建部署包流水线时曾提交 `"app_type": "bundle"` 并由脚本自行纠正为 `custom`，这也印证了 `app_type` 必须严格取 `deploy`、`sts`、`custom` 之一，部署包模式由 `bundle` 字段表达。

## 40.3 执行引擎、线程模型与运行状态机

执行入口 `run_pipeline(pid, trigger, user, params)` 的工作可以概括为“落一条运行记录、起一个守护线程、立刻返回运行编号”。它先按主键读取流水线定义，不存在则抛出 `ValueError("流水线不存在")`；随后向 `pipeline_runs` 插入记录，`status` 置为 `running`，`trigger` 取调用方传入的来源（手动为 `manual`，CI 联动为 `ci`），`started_at` 取当前时间，`params` 按上一节所述写入参数 JSON。接着创建名为 `pipeline-<run_id>` 的守护线程执行 `_exec(run_id, p, params)`，线程启动后立即返回 `run_id`。路由层把结果包装为 `{"run_id": run_id}` 并记录“执行流水线”审计日志。这种异步设计让接口快速返回，前端轮询 `GET /api/pipelines/runs/<rid>` 获取进度；代价是若后端进程在执行期间重启，残留运行记录会停留在 `running` 状态。

`_exec` 是线程体的最外层保护：它调用 `_exec_steps`，若捕获到任何未被内部处理的异常，会把完整堆栈截断到 1200 字符写入平台日志，并执行一条带条件的更新语句 `UPDATE pipeline_runs SET status='failed', finished_at=? WHERE id=? AND status='running'`。条件 `status='running'` 保证不会覆盖已经由内部逻辑写好的终态。`_exec_steps` 是引擎的主体：它先取得 Kubernetes 客户端与解析后的环境变量字典，读取流水线定义中的 `steps`，若为空或解析失败则回退到 `_default_steps(p)`；然后初始化上下文 `ctx`，包含 `old`（升级前旧镜像）、`old_image`、`ns`、`app`、`at`、`upgrade`（`type == "upgrade"`）、`applied`（已应用的工作负载列表）、`release`（发布名，取运行参数 `release_name`，否则 `app`，否则流水线名）、`overrides`（运行参数中的 `values`）；随后按步骤顺序遍历，每一步通过 `_build_action` 构造一个无参可调用对象，再交由内部函数 `run_step` 执行。

`run_step(name, fn, optional)` 实现了统一的步骤生命周期：序号加一，向 `pipeline_steps` 插入一条 `running` 记录并记录 `started_at`；调用 `fn()` 得到结果，若为字符串直接作为 `detail`，否则序列化为 JSON，然后把步骤更新为 `success` 并记录 `finished_at`；若 `fn()` 抛出异常，把异常信息截断到 600 字符，当 `optional` 为真时把步骤标记为 `skipped` 并返回“成功”，使流程继续；否则标记为 `failed` 并返回“失败”，外层循环会中断后续步骤。`optional` 的判定条件是步骤的 `required` 为 `False` 或 `optional` 为真，因此默认步骤中健康检查的 `"required": False` 才会生效。若 `_build_action` 构造阶段就抛出异常（如不支持的 `action`），引擎会将其包装为必然失败的步骤函数，同样经 `run_step` 落一条 `failed` 步骤。

失败后的处理分两条路径。如果失败发生在升级流水线的经典模式中，即 `type` 为 `upgrade`、`app_type` 为 `deploy` 或 `sts`、未使用 `bundle`，并且上下文中已经取得了旧镜像 `ctx["old"]`，引擎会设置 `auto_rollback = True`；循环结束后追加序号最大的一个步骤“失败自动回滚”，把镜像恢复到旧值并等待滚动完成。最后无论是否回滚，都会调用 `_finish_run(run_id, "failed")` 把运行标记为失败；如果全部步骤成功，则调用 `_finish_run(run_id, "success")`。`_finish_run` 在更新状态与结束时间之后，会尽力调用 `notify.fire` 发出 `pipeline.success` 或 `pipeline.failed` 事件，标题为“流水线成功/失败：名称”，正文包含“应用：命名空间/应用”与“运行 ID”，级别分别为 `info` 与 `critical`；通知发送失败被静默忽略，不会影响流水线结果。

图 40-1 给出各部分的协作关系，需要对照说明图中状态机与代码实现的对应：图中的状态机写作 `pending → running → success / failed / rolled_back`，其中 `pipeline_runs.status` 在代码中实际写入的初值是 `running`，终值是 `success` 或 `failed`，并没有单独的 `rolled_back` 终态；当升级失败触发自动回滚且回滚成功时，运行本身仍记为 `failed`，回滚动作以最后一条步骤“失败自动回滚”的 `success` 状态与新增的 `app_versions` 记录来体现。因此判断“是否回滚成功”需同时查看末尾步骤与版本表。

![图 40-1 部署/升级流水线与 DevOps 构建引擎](../figures/fig-11-01-pipeline-engine.svg)

图 40-1 部署/升级流水线、步骤动作、部署包渲染与 DevOps 构建的协作关系（据项目架构整理）

表 40-3 列出了运行记录与步骤记录在数据库中的状态取值及对应的流转规则，便于在排障时区分“运行失败”和“步骤失败”。

表 40-3 运行与步骤状态取值及流转

| 对象 | 状态值 | 何时写入 | 说明 |
| --- | --- | --- | --- |
| `pipeline_runs` | `running` | `run_pipeline` 插入记录 | 后台线程执行期间保持 |
| `pipeline_runs` | `success` | 所有步骤执行成功 | `_finish_run` 更新并发出成功通知 |
| `pipeline_runs` | `failed` | 任一步骤失败或线程异常 | 自动回滚成功后仍为 `failed` |
| `pipeline_runs` | `pending` | 表默认值，代码当前不写入 | 概念状态，保留给未来排队执行 |
| `pipeline_steps` | `running` | `run_step` 插入记录 | 携带 `started_at` |
| `pipeline_steps` | `success` | 步骤函数正常返回 | `detail` 记录结果摘要 |
| `pipeline_steps` | `failed` | 步骤抛异常且非可选 | 后续步骤不再执行 |
| `pipeline_steps` | `skipped` | 可选步骤抛异常 | 流水线继续执行 |
| `app_versions` | `active` | 版本记录且升级成功 | 回滚成功的记录也标为 `active` |
| `app_versions` | `failed` | 升级或回滚失败 | 保留失败痕迹供审计 |

运行记录的查询接口包括 `GET /api/pipelines/runs` 与 `GET /api/pipelines/runs/<rid>`。前者支持按 `pipeline_id` 过滤并按主键倒序返回，`limit` 被夹紧到 1 至 500，其实现里特别注释了 MariaDB 预处理语句不接受字符串形式的 `LIMIT` 参数，因此把已经校验为整数的 `limit` 内联进 SQL；后者在运行记录基础上按 `seq` 顺序附加全部步骤行，是观察执行过程最直接的接口。步骤 `detail` 写库时截断为 2000 字符、失败信息截断为 600 字符，步骤表只存摘要，深入排查应结合集群事件、工作负载详情与平台日志。

## 40.4 步骤动作总览与工作负载类步骤

`STEP_ACTIONS` 定义了 13 种动作：`apply_bundle`、`apply_yaml`、`deploy`、`statefulset`、`service`、`scale`、`image`、`rollout`、`health`、`version`、`wait`、`rollback`、`sleep`。其中 `sleep` 在集合中声明但 `_build_action` 并未实现对应分支，若在步骤中使用会抛出“不支持的步骤 action: sleep”，实际等待应使用 `wait` 动作；`noop-check` 作为内部校验动作未列入 `STEP_ACTIONS`，但默认步骤直接调用 `_build_action`，执行时是被支持的。可见 `STEP_ACTIONS` 主要约束用户提交步骤的清洗，默认步骤走内部路径。表 40-4 按用途归类。

表 40-4 步骤动作及关键参数

| 动作 | 用途 | 关键参数与缺省行为 |
| --- | --- | --- |
| `noop-check` | 校验集群有 Ready 节点并确保命名空间存在；升级模式下读取目标工作负载旧镜像 | 升级模式且无 `bundle` 时要求目标存在，否则报错 |
| `apply_bundle` | 渲染并应用部署包全部资源 | `bundle`（步骤未指定时取流水线 `bundle`）、`values`（与运行 `overrides` 深度合并） |
| `apply_yaml` | 解析并应用内联 YAML 清单 | `yaml` 或 `content`，支持 `@包名:子路径` 引用包内文件 |
| `deploy` | 应用 Deployment | `app`、`image`、`replicas`、`port`、`env`；`app_type=sts` 时禁用 |
| `statefulset` | 应用 StatefulSet（含 headless Service 声明） | `app`、`image`、`replicas`、`port`、`service_name`、`env` |
| `service` | 应用 Service | `port`、`target_port`、`service_type`、`node_port` |
| `scale` | 调整副本数 | `replicas`，`kind` 缺省按 `app_type` |
| `image` | 更新工作负载镜像并读取旧镜像 | `image`，`kind`（`auto` 按 `app_type` 推导） |
| `rollout` | 等待滚动更新就绪 | `kind`（`auto` 等待已应用工作负载）、`timeout` 缺省 240 秒 |
| `health` | 检查 Service 后端 Endpoints | `app`；部署包场景可按工作负载标签回退查找 Service |
| `version` | 写入 `app_versions` 版本记录 | `image`、`note`、`upgrade`；无镜像时记录部署包名 |
| `rollback` | 回滚部署 | `revision` 走修订号回滚，否则走 `rollback_app` 按镜像回滚 |
| `wait` | 等待指定秒数 | `seconds`，范围 1 至 60，缺省 5 |

先看最基础的 `noop-check`。它调用 `_check_cluster_and_ns(k8s, step_ns)` 读取集群节点列表，统计 `ready` 为真的节点，如果一个 Ready 节点都没有就抛出“集群没有 Ready 节点”，然后调用 `ensure_namespace` 确保命名空间存在，返回“集群节点 Ready x/y；命名空间 ns 已就绪”。在升级模式下（`ctx["upgrade"]` 为真且 `app_type` 为 `deploy` 或 `sts` 且未配置 `bundle`），它会额外读取目标工作负载：StatefulSet 走 `k8s_ext.get_statefulset`，Deployment 走 `k8s.get_deployment`，不存在则分别抛出“目标 StatefulSet ns/app 不存在，无法升级”或“目标 Deployment ns/app 不存在，无法升级”；存在则从 `spec.template.spec.containers[0].image` 取出当前镜像写入 `ctx["old"]`，并在返回信息中追加“当前镜像 X，目标镜像 Y”。这一步是自动回滚的前提：取到旧镜像，失败后才有回退目标，若删除或替换升级流水线的首个 `noop-check`，自动回滚将无法触发。

`deploy` 与 `statefulset` 是经典部署模式的两个核心动作。`deploy` 解析应用名（步骤的 `name_app` 或 `app`，否则流水线 `app`）、镜像（步骤 `image` 或流水线 `image`）、副本数与端口（步骤值优先，否则流水线值），合并步骤 `env` 与流水线 `env`（步骤覆盖同名键），并要求 `app_type` 不得为 `sts`，否则抛出“app_type=sts 时不支持 deploy 步骤，请使用 statefulset 步骤”；执行时调用 `k8s.apply_deployment`，并把 `("Deployment", 命名空间, 名称)` 追加到 `ctx["applied"]`、更新 `ctx["app"]`。`statefulset` 先调用 `build_statefulset` 构造 `apps/v1` 的 StatefulSet 对象（带 `app: <name>` 标签、`serviceName` 指向 headless Service、拉取策略 `IfNotPresent`、容器端口命名为 `http`），再 `ensure_namespace` 并调用 `k8s_ext.apply_object` 提交，同时记入 `ctx["applied"]`；Service 对象仍需搭配 `service` 步骤创建。

`service` 动作解析应用名、端口、目标端口（缺省等于端口）、Service 类型（步骤值或流水线 `service_type`）与可选的 `node_port`，调用 `k8s.apply_service` 下发，返回“Service ns/name 已应用（类型 X，端口 Y）”。`scale` 按 `kind`（步骤指定，否则按 `app_type` 推导）调用 `k8s_ext.scale_statefulset` 或 `k8s.scale`，返回“X ns/name 副本数调整为 N”。`image` 是升级流水线的核心动作：解析目标名、目标镜像与 `kind`（`auto` 时按 `app_type` 推导），StatefulSet 分支先用 `k8s_ext.get_statefulset` 确认存在并取出旧镜像再调用 `k8s_ext.update_statefulset_image`，Deployment 分支通过 `_update_image` 完成同样的事情；随后把旧镜像写入 `ctx["old"]`（若尚未有值）与 `ctx["old_image"]`，并返回“X 镜像已提交变更: 旧 → 新”。注意 `image` 只提交镜像字段更新，不等待滚动，等待由后续 `rollout` 负责；版本记录也由后续 `version` 动作或自动回滚写入，若只放 `image` 不放 `version`，升级不会产生版本快照。

`rollout` 支持三种目标确定方式：`kind` 为 `auto` 时优先使用 `ctx["applied"]` 中记录的所有已应用资源，若为空且流水线是 `deploy` 或 `sts` 模式且存在应用名，则回退为“按 `app_type` 推导的单个工作负载”；`kind` 显式指定为 `Deployment` 或 `StatefulSet` 时，目标为步骤的 `name_app` 或 `app`，否则流水线应用名。对每个目标调用 `k8s_ext.wait_rollout(kind, ns, name, timeout)`，任一未就绪即抛出“X ns/name 滚动未就绪: 详情”，全部就绪则拼接各详情返回；无工作负载时返回“无工作负载需要等待”。`health` 动作缺少应用名时直接返回“未指定应用，跳过健康检查”；否则调用 `k8s.service_health(ns, name)` 检查同名 Service 的后端 Endpoints，失败时用 `ctx["labels"]` 中工作负载的 Pod 模板标签遍历命名空间 Service，按 `selector` 包含关系匹配候选，没有候选则回退到同名 Service 重试，仍失败抛出“健康检查失败: 详情”。这一回退服务于部署包场景：包内 Service 名称常由 `{{ .Release.Name }}-svc` 之类模板决定，按标签匹配才能找到正确服务。`version` 动作在各工作负载动作都成功之后写入版本快照，其细节与回滚机制一起放在 40.6 节讨论。`wait` 动作把 `seconds` 夹紧到 1 至 60 后休眠指定秒数，适合在外部依赖尚未就绪时做简单串行等待。

## 40.5 部署包与 YAML 清单步骤

`apply_bundle` 是部署包流水线的主步骤，也是本章与第 39 章衔接最紧密的地方。构造阶段，它取步骤的 `bundle`（未配置时回退到流水线的 `bundle`），并把运行参数中的 `overrides` 与步骤自身的 `values` 依次深度合并，即步骤 `values` 优先于运行时 `overrides`，二者又优先于包内默认值。执行阶段调用 `_apply_bundle_docs(k8s, bname, step_ns, ctx, merged_vals, ctx["release"])`，后者再调用 `bundles.render_bundle` 得到已排序、已补齐命名空间的资源列表：`values` 传入合并结果，`release_name` 取上下文的 `release`，`namespace` 取步骤命名空间（缺省为流水线命名空间）。若渲染结果为空，抛出“部署包 X 未解析到任何 K8s 资源”；否则先 `ensure_namespace`，再逐个调用 `k8s_ext.apply_object(d, default_ns=ns)`。

应用循环中有三处值得注意的处理。第一，对 Deployment 文档，它把 `spec.replicas` 归一化为整数：取文档自身值，缺省取上下文 `replicas`，再缺省为 1，因此包里写明副本数时不会被流水线 `replicas` 覆盖。第二，每成功应用一个 Deployment、StatefulSet 或 DaemonSet，都会把 `(kind, metadata.namespace, metadata.name)` 记入 `ctx["applied"]`，并把其 Pod 模板的 `labels` 以“kind/ns/name”为键存入 `ctx["labels"]`，同时若 `ctx["app"]` 仍为空则把它设为该工作负载名，并更新 `ctx["replicas"]`；这两个上下文正是后续 `rollout` 的 `auto` 模式与 `health` 的标签回退所依赖的数据。第三，步骤返回的摘要统计各类资源数量，形如“部署包 X 已应用 N 个资源（ConfigMap×1、Deployment×1、Service×1）”，有 chart 信息时追加“Chart 名称 版本”。Deployment、StatefulSet、DaemonSet 之外的资源只记入摘要，不进入 `ctx["applied"]`，`rollout` 不会等待它们。

`apply_yaml` 用于直接应用内联的 YAML 清单，或通过 `@包名:子路径` 引用已上传部署包内的文件。构造阶段先取步骤的 `yaml` 或 `content`，如果文本去空白后以 `@` 开头且长度大于 1，则把去掉 `@` 的部分按第一个冒号拆成包名与子路径，调用 `bundles._read_members` 读取包成员，并按路径排序把所有“未指定子路径或路径以子路径结尾”的成员文本拼接起来作为清单内容；该读取发生在动作构造阶段，若引用的部署包不存在或无法解包，异常会被外层包装成一条 `failed` 步骤。随后调用 `_parse_yaml_docs(content)` 解析清单，它支持列表或字典对象、多文档 YAML、带 `kind` 的单文档以及 `kind: List` 清单（展开 `items`）；YAML 语法错误转换为“YAML 解析失败”，最终若没有任何有效资源则抛出“未解析到有效的 K8s 资源（需要 kind 字段）”。执行阶段用 `_sorted_docs` 复用 `bundles._KIND_ORDER` 排序，逐个校验 `kind` 与 `metadata.name`（缺失则抛出“YAML 清单缺少 kind/metadata.name”），为命名空间级资源补齐步骤命名空间，调用 `k8s_ext.apply_object` 应用并汇总为“已应用 YAML 资源: ...”的摘要；Deployment 与 StatefulSet 同样记入 `ctx["applied"]`，但 `apply_yaml` 不会采集标签，也不会修改 `ctx["app"]` 与 `ctx["replicas"]`，因此后续 `health` 在 YAML 模式下只能按同名 Service 检查。表 40-5 对三种资源下发类步骤做了对比。

表 40-5 经典工作负载步骤与部署包、YAML 步骤的对比

| 对比项 | `deploy` / `statefulset` | `apply_bundle` | `apply_yaml` |
| --- | --- | --- | --- |
| 资源来源 | 由步骤参数即时构造对象 | 渲染已上传的 YAML/zip/tgz 部署包 | 内联 YAML 或 `@包名:子路径` 引用包内文件 |
| 支持的资源类型 | 单一工作负载（StatefulSet 另需 `service` 步骤） | 部署包内任意种类，按 `_KIND_ORDER` 排序 | 清单内任意种类，按 `_KIND_ORDER` 排序 |
| values 覆盖 | 不涉及，直接使用步骤/流水线参数 | 步骤 `values` > 运行 `overrides` > 包内默认值 | 不涉及（可先用渲染结果或包内文件） |
| 命名空间处理 | 使用步骤或流水线命名空间 | `render_bundle` 补齐后再按 `step_ns` 应用 | 未指定命名空间的资源补为 `step_ns` |
| 上下文采集 | 记录 `applied`、`app`、`replicas` | 额外采集工作负载 Pod 模板标签供健康检查匹配 | 仅记录 `applied` |
| 版本记录 | `version` 步骤写入实际镜像 | `version` 步骤在无镜像时写入部署包名 | 同左，或显式在 `version` 步骤中写 `image` |

部署包流水线的运行时参数通过 `POST /api/pipelines/<pid>/run` 的请求体传入，只有 `release_name` 与 `values` 会被引擎消费：前者决定模板中 `{{ .Release.Name }}` 的取值与资源名前缀，后者作为 `overrides` 参与 values 合并。下面的命令与仓库测试脚本中的用法一致，运行后平台会用 `bundle-rel` 作为发布名，把镜像 tag 覆盖为 `1.27-alpine`，并把副本数覆盖为 1。

```bash
# 运行部署包流水线：覆盖 release_name 与 values
curl -sS -X POST "http://192.168.43.5:30888/api/pipelines/5/run" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"release_name":"bundle-rel","values":{"replicaCount":1,"image":{"tag":"1.27-alpine"}}}'

# 轮询运行详情，观察每个步骤的状态与摘要
curl -sS "http://192.168.43.5:30888/api/pipelines/runs/18" \
  -H "Authorization: Bearer <API_TOKEN>"
```

如果部署逻辑需要在部署包之外追加一份临时清单，可以在自定义步骤中混用 `apply_bundle` 与 `apply_yaml`；引用部署包中的某个子文件时可写成 `{"name":"应用包内清单","action":"apply_yaml","yaml":"@my-bundle.zip:templates/extra.yaml"}`。注意子路径匹配是字符串后缀比较，多个文件同后缀时会被一起拼接，可用更长后缀精确限定。

## 40.6 版本快照、手动升级、回滚与自动回滚

版本快照写入 `app_versions` 表，统一由内部函数 `_record_version(app, ns, image, prev, status, note)` 完成，字段包括应用名、命名空间、新镜像、旧镜像、状态（`active` 或 `failed`）、备注与创建时间。写入入口共有四处：`version` 步骤、镜像升级辅助函数 `change_image`、手动回滚 `rollback_app` 以及自动回滚分支。`version` 步骤的镜像优先取步骤 `image`，其次取流水线 `image`，都为空时回退为部署包名；备注缺省按“升级/部署流水线 <bundle> #运行号（流水线名）”拼接，可由步骤 `note` 覆盖。执行时目标应用取步骤的 `name_app` 或 `app`，否则取上下文中的实际应用名，再否则取流水线应用名；旧镜像取 `ctx["old_image"]` 或 `ctx["old"]`；最后写入一条 `status` 为 `active` 的记录并返回“已记录版本 X”。对升级流水线，`ctx["old"]` 由首个 `noop-check` 或 `image` 步骤填入，因此版本记录能完整地保留“从旧镜像到新镜像”的迁移轨迹；部署包流水线的版本记录以部署包名代替镜像，说明版本表面向镜像维度设计。

手动升级由两个接口触发：`POST /api/k8s/deployments/<ns>/<name>/image` 与 `POST /api/k8s/statefulsets/<ns>/<name>/image`，两者都校验 `image` 非空且不含空格，然后分别调用 `pipelines.change_image`。`change_image(ns, app, new_image, note, kind)` 的实现是同步的：按 `kind` 读取目标工作负载的当前对象，不存在则抛出 `ValueError`（如“Deployment ns/app 不存在”或“StatefulSet ns/app 不存在”），取出第一个容器的镜像作为旧值，提交镜像更新，然后以 180 秒超时调用 `wait_rollout` 等待滚动完成；无论等待成功与否都调用 `_record_version` 写入 `active` 或 `failed`，并返回包含 `ok`、`old_image`、`new_image`、`detail`、`kind` 的结果字典。路由层审计动作为“应用升级镜像”与“StatefulSet 升级镜像”。滚动未就绪时不抛 HTTP 错误而是返回 `ok: false` 并说明原因，调用方须检查 `ok`。

手动回滚针对 Deployment 提供了 `POST /api/k8s/deployments/<ns>/<name>/rollback` 接口，请求体可以给 `version_id` 或直接给 `image`。`rollback_app(ns, app, version_id, image, note)` 先读取 Deployment 对象，不存在则抛出“Deployment ns/app 不存在”，这一步也意味着该函数只支持 Deployment，StatefulSet 无法通过它回滚；若指定了 `version_id`，则在 `app_versions` 表中按主键、应用名与命名空间三重条件查找，找不到抛出“历史版本不存在”，找到后以记录中的 `image` 作为回滚目标；若既没有有效 `version_id` 也没有 `image`，抛出“未指定回滚镜像”；若目标镜像与当前镜像相同，抛出“当前镜像已是 X，无需回滚”，避免无意义的滚动与版本记录；通过校验后调用 `update_image` 并等待滚动（180 秒），写入一条状态为 `active` 或 `failed`、备注为“手动回滚”的版本记录，返回 `{"ok", "from_image", "to_image", "detail"}`。路由层审计动作是“应用回滚”，详情记录“旧镜像 -> 新镜像”。StatefulSet 的镜像回退应使用升级接口直接传入旧镜像；版本历史可从 `GET /api/k8s/versions?app=&namespace=` 查阅，该接口调用 `list_versions` 按应用与命名空间过滤、主键倒序返回，默认最多 100 条。

第三种回滚粒度是 Kubernetes 自身的修订号回滚。接口 `POST /api/k8s/workloads/<kind>/<ns>/<name>/rollout-undo` 接收整数 `revision`，对 Deployment 调用 `k8s_ext.rollout_undo(ns, name, revision)` 直接回退到指定的历史 ReplicaSet 修订，审计动作为“回滚到历史修订版本”；对 StatefulSet 则直接返回错误“仅 Deployment 支持回滚到历史修订版本；StatefulSet 请通过「升级镜像」回退”。`GET /api/k8s/workloads/<kind>/<ns>/<name>/history` 调用 `k8s_ext.rollout_history_all` 列出修订历史供界面选择。流水线的 `rollback` 步骤把这两种方式合在一起：步骤指定了 `revision` 时直接调用 `rollout_undo`，否则调用 `rollback_app` 并传入步骤的 `image`（缺省为空，此时会因缺少回滚镜像而失败）。因此 StatefulSet 升级流水线中配置 `rollback` 步骤并不可靠，稳妥做法是依赖自动回滚，或在 `image` 步骤写回旧镜像并搭配 `version`。

自动回滚是升级流水线失败处理的一部分，触发条件在 40.3 节已经给出：仅当 `type` 为 `upgrade`、`app_type` 为 `deploy` 或 `sts`、未配置 `bundle` 且 `ctx["old"]` 非空时才会发生。执行时，StatefulSet 走 `k8s_ext.update_statefulset_image` 加 `wait_rollout("StatefulSet", ..., 180)`，Deployment 走 `_update_image` 加 `wait_rollout(..., 180)`；回滚动作本身成功且滚动就绪时，写入一条“升级失败自动回滚（升级流水线 #运行号）”的 `active` 版本记录，步骤状态为 `success`，详情为“已回滚到 旧镜像；滚动结果”；若回滚成功但滚动未就绪，版本记录标为 `failed`，步骤也标为 `failed`；若回滚过程中抛出异常，则记录“回滚失败: 原因”，并追加一条“升级失败且回滚异常（#运行号）”的失败版本记录。自动回滚不改变运行记录的 `failed` 终态，也不会重试。表 40-6 汇总了三种回滚手段的差异。

表 40-6 手动升级、版本回滚与修订号回滚的对比

| 手段 | 入口 | 适用对象 | 回滚依据 | 是否写入版本记录 |
| --- | --- | --- | --- | --- |
| 手动升级镜像 | `POST /api/k8s/{deployments,statefulsets}/<ns>/<name>/image` → `change_image` | Deployment、StatefulSet | 请求体中的目标镜像 | 是，成功记 `active`，滚动未就绪记 `failed` |
| 版本回滚 | `POST /api/k8s/deployments/<ns>/<name>/rollback` → `rollback_app`；升级失败自动回滚 | 仅 Deployment（自动回滚支持 STS） | `app_versions` 记录中的镜像或请求体镜像 | 是，`from_image` 取当前容器镜像 |
| 修订号回滚 | `POST /api/k8s/workloads/Deployment/<ns>/<name>/rollout-undo`；流水线 `rollback` 步骤的 `revision` | 仅 Deployment | Deployment 的历史 ReplicaSet 修订号 | 否，仅操作集群对象 |

下面给出一次完整的手动升级与回滚命令序列，操作对象为演示用 Deployment `cloudops-demo`，令牌与镜像地址中的仓库仅作占位。

```bash
# 1) 查看版本历史
curl -sS "http://192.168.43.5:30888/api/k8s/versions?app=cloudops-demo&namespace=default" \
  -H "Authorization: Bearer <API_TOKEN>"

# 2) 手动升级镜像到占位的新版本
curl -sS -X POST "http://192.168.43.5:30888/api/k8s/deployments/default/cloudops-demo/image" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"image":"<IMAGE_REPO>/demo-app:1.27-alpine"}'

# 3) 按版本记录回滚（或直接传 image 回滚到上一版本）
curl -sS -X POST "http://192.168.43.5:30888/api/k8s/deployments/default/cloudops-demo/rollback" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"version_id":12}'

# 4) 查看 Deployment 修订历史并回退到指定修订号
curl -sS "http://192.168.43.5:30888/api/k8s/workloads/Deployment/default/cloudops-demo/history" \
  -H "Authorization: Bearer <API_TOKEN>"
curl -sS -X POST "http://192.168.43.5:30888/api/k8s/workloads/Deployment/default/cloudops-demo/rollout-undo" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" -d '{"revision":3}'
```

## 40.7 DevOps：SCM 仓库、构建任务与 kaniko Job

DevOps 子模块的定位是把“代码仓库—镜像构建—部署触发”串成一条最小可用链路，同时避免依赖宿主机 Docker。`devops.py` 的模块注释写明了构建策略的两条路径：配置了构建器镜像时，向集群提交基于 kaniko 的 Job 构建并推送镜像；未配置或提交失败时，退化为“记录式构建”，仅用 `git ls-remote` 校验仓库可达、生成 tag 与日志并把构建标记为成功，供后续部署流水线消费镜像地址。SCM 仓库管理包含五个函数：`list_repos` 返回全部仓库并把 `credentials` 替换为 `***`、附加 `has_credentials` 布尔字段；`add_repo` 校验名称与 URL 非空、名称唯一，缺省分支 `main`、Dockerfile 为 `Dockerfile`；`update_repo` 对 URL、分支、凭据、Dockerfile、镜像、描述做局部更新；`delete_repo` 直接按主键删除；`test_repo` 在服务端本地执行 `git ls-remote --heads <url>`，超时 20 秒，成功时返回最多 20 个分支名与“仓库可达”，失败时返回错误信息，容器内无 git 时提示“本地无 git，无法验证（服务端 K8s Job 构建不受影响）”。对应路由为 `/api/devops/repos` 及其子路径，写操作审计动作分别是“添加 SCM 仓库”“修改 SCM 仓库”“删除 SCM 仓库”，测试接口不写审计。

构建记录的模型比仓库复杂一些。`trigger_build(data, user)` 先按 `repo_id` 查找仓库，不存在抛出 404“SCM 仓库不存在”；分支取请求体、仓库配置或 `main`；tag 取请求体的 `tag`，否则用 `time.strftime("%Y%m%d-%H%M%S")` 生成时间戳式标签；镜像名取请求体 `image`、仓库 `image`，都为空时退回仓库名，随后与 tag 拼成完整镜像地址 `full_image`。拼接规则需要特别留意：代码写作“若 image 中含冒号则用 `rsplit(":", 1)[0]` 取前缀，再拼 `:` 与 tag；否则直接拼 `:` 与 tag”。因此带端口的仓库地址（如 `registry.example.com:5000/ns/app`）会被误截断，应使用不含端口的域名式地址，或在代码中改为只在最后一个斜杠之后判断冒号。请求体还可携带 `pipeline_id` 与 `trigger`；随后插入 `builds` 记录，状态置 `running`，记录 `user`、`repo_name`、`branch`、`image`、`tag`、`pipeline_id` 与 `started_at`，并启动名为 `build-<id>` 的守护线程执行 `_run_build`，接口立即返回 `{"id", "image": full_image}`，路由层追加“触发构建”审计日志。

`_run_build` 的执行分为“仓库校验—提交构建—联动流水线”三段，并通过内部函数 `L(s)` 把所有日志行以 `[HH:MM:SS] 内容` 的形式追加到 `builds.log`。追加实现是读出当前日志、拼接后整体写回，单线程下够用，但长日志会持续增大该字段。第一段尝试执行 `git ls-remote <url> refs/heads/<branch>`（超时 25 秒），成功且输出非空时取第一行第一列的前 12 个字符作为 `commit_id`，记录“仓库可达，分支 X HEAD=abc123”；若返回非零或输出为空，只记一条警告并继续；若服务端容器没有 git 或执行异常，同样记警告继续，不影响后续流程。第二段读取设置项 `ci_builder_image`（通过 `store.local_query` 查询 `settings` 表，确保在多后端切换时从本地库读取配置），若为空则记录“未配置 ci_builder_image，按记录式构建完成（可在配置中心设置 builder 镜像启用真实构建）”；若配置了构建器镜像，则调用 `k8s_ext.apply_object` 在 `cloudops` 命名空间提交一个 Job，Job 名为 `build-<构建号>-<秒级时间戳>`，`backoffLimit` 为 1、`ttlSecondsAfterFinished` 为 3600、Pod 重启策略为 `Never`，容器名 `builder`，镜像即构建器镜像，启动参数为 kaniko 风格的 `--dockerfile=<dockerfile>`、`--context=git://<仓库地址>#refs/heads/<分支>` 与 `--destination=<完整镜像>`，提交成功后记录“已提交 K8s 构建 Job：名称（镜像 X）”，若提交异常则记警告并继续按记录式构建收尾。第三段无论走哪条路径都会记录“构建完成：镜像”，调用 `_finish_build(bid, "success", commit)` 写入成功状态、结束时间与 commit_id；若请求指定了 `pipeline_id`，则调用 `pipelines.run_pipeline(pipeline_id, trigger="ci", user="system", params={"image": full_image})` 并记录“已触发部署流水线 #编号”，触发失败只记日志不改变构建状态。最外层捕获任何异常后记录“构建失败：原因”并把构建状态置为 `failed`。下面是从代码生成的 kaniko Job 结构示例，其中镜像地址、仓库地址与构建器镜像均为占位值。

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: build-7-1760000000
  namespace: cloudops
spec:
  backoffLimit: 1
  ttlSecondsAfterFinished: 3600
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: builder
          image: <KANIKO_EXECUTOR_IMAGE>
          args:
            - --dockerfile=Dockerfile
            - --context=git://<GIT_REPO_URL>#refs/heads/main
            - --destination=<IMAGE_REPO>/cloudops-demo:20250101-120000
          env: []
```

结合实现与 Kubernetes 运行机制，需要如实指出这条构建链路的若干边界。第一，提交 Job 后代码并不等待 Job 完成，构建记录几乎立即被标记为 `success`，因此界面上的“构建成功”只代表任务已提交（或退化为记录式构建），镜像是否真正推送成功必须到集群中查看 Job 与 Pod 的状态和日志；第二，Job 的容器没有挂载任何凭据 Secret，私有镜像仓库的推送认证、私有 Git 仓库的拉取认证都需要预先通过命名空间级的 ServiceAccount、Secret 或构建器镜像内预置配置解决，且 `git://` 上下文要求集群内能够访问该 Git 服务；第三，CI 联动调用 `run_pipeline` 只消费 `params` 中的 `values` 与 `release_name`，传入的 `image` 不覆盖流水线定义，若希望新 tag 自动部署，需在触发前更新流水线 `image`，或扩展引擎支持运行级镜像覆盖。表 40-7 列出 DevOps 相关接口及行为。

表 40-7 DevOps 接口与关键行为

| 接口 | 方法 | 行为要点 |
| --- | --- | --- |
| `/api/devops/stats` | GET | 返回构建总数、成功数、运行中数、失败数与仓库数 |
| `/api/devops/repos` | GET/POST | 列表脱敏 `credentials` 并给出 `has_credentials`；新增校验名称唯一 |
| `/api/devops/repos/<rid>` | PUT/DELETE | 局部更新可改 URL、分支、凭据、Dockerfile、镜像、描述；删除不清理历史构建 |
| `/api/devops/repos/<rid>/test` | POST | `git ls-remote --heads` 校验可达性，返回最多 20 个分支 |
| `/api/devops/builds` | GET/POST | 列表支持 `status` 过滤与 `limit`；触发时生成 tag、插入 `running` 记录并起线程构建 |
| `/api/devops/builds/<bid>` | GET | 返回单条构建记录，含逐行追加的 `log` 与 `commit_id` |

```bash
# 登记 SCM 仓库、测试可达性并触发构建（凭据使用占位符，实际不以明文写入仓库）
curl -sS -X POST "http://192.168.43.5:30888/api/devops/repos" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"name":"cloudops-demo-repo","url":"https://git.example.com/cloudops/demo.git",
       "branch":"main","dockerfile":"Dockerfile","image":"registry.example.com/cloudops/demo",
       "credentials":"<GIT_TOKEN_PLACEHOLDER>"}'
curl -sS -X POST "http://192.168.43.5:30888/api/devops/repos/1/test" \
  -H "Authorization: Bearer <API_TOKEN>"
curl -sS -X POST "http://192.168.43.5:30888/api/devops/builds" \
  -H "Authorization: Bearer <API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"repo_id":1,"branch":"main","tag":"1.27-alpine","pipeline_id":2}'
# 查看构建记录与日志
curl -sS "http://192.168.43.5:30888/api/devops/builds/7" -H "Authorization: Bearer <API_TOKEN>"
```

## 40.8 失败处理、审计、测试验证与故障排查

流水线与构建的失败处理构成一套分层容错设计。第一层是定义期校验：`_clean_pipeline` 与 `_validate_pipeline` 在创建与更新时拦截非法类型、非法命名、越界参数、缺失镜像与不支持的步骤动作，`ValueError` 在路由层转为 `ApiError`，不产生运行记录。第二层是执行期步骤隔离：每个步骤独立落库，失败信息截断保存，可选步骤降级为 `skipped`，非可选步骤失败即停止后续步骤。第三层是运行级兜底：`_exec` 捕获未处理异常并以带条件的更新把 `running` 收尾为 `failed`。第四层是升级补偿：满足条件时追加“失败自动回滚”步骤恢复旧镜像并写入版本记录。第五层是通知：`_finish_run` 在成功或失败时发出通知，通知异常被吞掉，不影响主流程。构建侧降级链：仓库校验失败只记警告，Job 提交失败回退记录式构建，流水线联动失败只记日志，仅最外层异常才标记 `failed`。

审计方面，流水线与 DevOps 的写操作都在路由层记录：流水线维度有“创建流水线”“修改流水线”“删除流水线”“执行流水线”；应用运维维度有“应用升级镜像”“StatefulSet 升级镜像”“应用回滚”“回滚到历史修订版本”；DevOps 维度有“添加 SCM 仓库”“修改 SCM 仓库”“删除 SCM 仓库”“触发构建”。创建与执行流水线的审计详情记录类型、模式、应用、部署包与镜像，执行流水线还写入 `run_id`，可直接跳到运行详情；镜像升级与回滚详情记录“旧镜像 -> 新镜像”，与 `app_versions` 互相印证。运行线程内部的步骤操作不再单独写审计，因为运行记录与步骤表已完整记录执行过程。

仓库自带的两组测试脚本对上述链路做了较完整的验证。`scripts/test_platform_r1_r7.py` 的 `t_pipeline` 用例先检查 `GET /api/pipelines/meta` 返回不少于 10 种步骤动作；然后动态构造 zip 部署包（`templates/app.yaml` 用模板表达式、`values.yaml` 提供 `replicaCount`、`env` 与 `image`），上传后校验摘要资源数不少于 3 且无错误；再上传单文件 ConfigMap YAML 验证 `yaml` 类型，并调用预览接口校验替换值后解析出 3 个文档；接着创建“验证-bundle部署”流水线（脚本会把不合法的 `app_type` 纠正为 `custom`），用 `GET /api/bundles/<name>` 校验渲染清单恰好 3 个文档且 Service 带 `selector`；运行时传入 `release_name=bundle-rel` 与 `values={"replicaCount":1,"image":{"tag":"1.27-alpine"}}`，结束后校验 Deployment `bundle-rel` 就绪副本为 1 且镜像包含 `1.27-alpine`，证明运行参数穿透到了渲染结果。脚本还创建带五个显式步骤的“验证-sts部署”流水线，校验 StatefulSet `cloudops-sts-demo` 就绪与修订历史，再升级镜像为 `nginx:1.27-alpine` 并扩缩容到 2。清理阶段删除“验证-”开头的流水线、测试工作负载与部署包，并提示部署包额外创建的 ConfigMap（如 `bundle-rel-cfg`）没有删除接口，需用 `kubectl -n default delete cm` 手工清理。

`scripts/test_platform_flows.py` 覆盖端到端写操作：运行部署流水线创建演示应用，创建并运行“升级-cloudops-demo”升级流水线（目标 `nginx:1.27-alpine`），查询 `/api/k8s/versions?app=cloudops-demo&namespace=default` 确认版本记录，最后以 `{"image":"nginx:alpine"}` 调用回滚接口。`scripts/test_ksoptimize.py` 验证 DevOps：读取统计、新增仓库、检索、测试接口、触发构建并轮询 `GET /api/devops/builds/<bid>` 直到状态不再是 `running`，最后删除仓库。排障时可按“定义校验—运行记录与步骤表—集群对象状态—构建日志与 Job 状态”的顺序逐层收敛。表 40-8 汇总常见故障。

表 40-8 流水线与 DevOps 常见故障排查

| 现象 | 可能原因 | 排查与处理 |
| --- | --- | --- |
| 创建/更新流水线返回“镜像地址不能为空且不能含空格” | `deploy`/`sts` 模式既无 `bundle` 也无 `steps` 时必须提供不含空格的镜像；或镜像字段为空 | 补齐 `image` 或改为部署包/自定义模式；检查应用名是否符合小写命名规则 |
| 创建返回“自定义模式（custom）需要上传部署包或配置步骤” | `custom` 模式未指定 `bundle` 且 `steps` 为空或非合法 JSON 数组 | 先上传部署包或提供至少一个步骤，并确认 `steps` 为 JSON 数组 |
| 升级流水线失败“目标 Deployment/StatefulSet 不存在，无法升级” | 应用名或命名空间写错，或目标尚未部署 | 核对流水线 `namespace` 与 `app`，确认集群中对应工作负载存在 |
| 部署包模式健康检查失败 | 包内 Service 名与工作负载名不同，标签未匹配；或 `health` 未标记为可选 | 检查模板中工作负载 `labels` 与 Service `selector`；必要时把 `health` 的 `required` 设为 `false`，并在 `rollout` 中确认已应用工作负载 |
| 升级失败但未自动回滚 | 使用了部署包模式或 `custom` 模式；首个 `noop-check` 被删除导致 `ctx.old` 为空；回滚步骤自身失败 | 查看末尾步骤与 `detail`（“回滚失败”说明回滚异常）；在步骤中保留首个 `noop-check` 或显式使用 `image` 读取旧值 |
| 部署包部署后的副本数或镜像与预期不符 | 运行参数只支持 `values` 与 `release_name`；副本数在包内已定义时不会被流水线 `replicas` 覆盖 | 通过 `values` 覆盖模板字段；核对步骤 `values` 优先于运行 `overrides` 的合并顺序 |
| 构建记录为 `success` 但镜像未出现在仓库 | 未配置 `ci_builder_image` 走了记录式构建；或 Job 提交后未等待完成即标记成功 | 在配置中心设置构建器镜像；到 `cloudops` 命名空间查看对应 Job 与 Pod 日志确认推送结果 |
| CI 触发的部署流水线使用了旧镜像 | `run_pipeline` 只消费 `params` 中的 `values` 与 `release_name`，传入的 `image` 不覆盖流水线定义 | 触发前先更新流水线 `image` 为构建产出的 tag，或扩展引擎支持运行级镜像覆盖 |

## 本章小结

本章完整梳理了 CloudOps 平台的交付自动化体系。数据模型上，`pipelines` 保存可复用的流程定义，通过 `type`、`app_type`、`bundle` 与 `kind` 表达不同交付模式，`pipeline_runs` 与 `pipeline_steps` 记录每次执行的参数快照、状态与步骤摘要，`app_versions` 记录镜像版本轨迹，四列的增量迁移保证了旧库升级的平滑。定义阶段，`_clean_pipeline` 与 `_validate_pipeline` 对名称、类型、模式、命名、副本数、端口、Service 类型、镜像格式与步骤动作做严格校验，`_default_steps` 按模式自动生成“校验—应用—等待—健康检查—记录版本”的标准步骤序列。执行阶段，`run_pipeline` 以守护线程异步执行，`run_step` 统一处理步骤生命周期，失败即停止、可选步骤可跳过，升级流水线在满足条件时追加“失败自动回滚”步骤恢复旧镜像并写入版本记录，`_finish_run` 负责收尾与通知；13 种步骤动作中，`apply_bundle` 复用第 39 章 `render_bundle` 的排序与命名空间补齐能力，并采集工作负载标签供健康检查匹配 Service。版本与回滚方面，本章对比了 `change_image`、`rollback_app` 与 `rollout_undo` 的适用对象、依据与是否写入版本记录，指出 StatefulSet 只能通过镜像方式回退，以及自动回滚的触发条件。DevOps 方面，`devops.py` 提供了脱敏的 SCM 仓库管理与基于 kaniko Job 的构建任务，未配置构建器镜像或提交失败时退化为记录式构建，构建完成后可联动触发流水线，但存在不等待 Job 完成、私仓凭据未注入、CI 传入镜像参数未被流水线消费等边界。理解这些细节与限制，读者就能有把握地设计部署与升级流水线，并在失败时按步骤表、版本表与集群状态逐层定位问题。

## 思考与实践

1. 某升级流水线在 `rollout` 步骤因镜像拉取失败而超时，最终步骤列表为 `noop-check`（成功）、第二个 `noop-check`（成功）、`image`（成功）、`rollout`（失败）、“失败自动回滚”（成功）。请根据执行引擎逻辑，说明 `ctx["old"]` 是在哪一步被赋值的、自动回滚为何被触发、`app_versions` 表会新增哪几条记录、它们的 `status` 与 `note` 分别是什么，以及运行记录的最终状态。
2. 对比 `change_image`、`rollback_app` 与 `rollout_undo` 三种回滚方式，分别针对 Deployment 与 StatefulSet 说明它们是否可用、依赖什么数据、是否产生版本快照；如果希望 StatefulSet 的流水线升级在失败时也能通过 `rollback` 步骤完成回滚，应如何修改 `_build_action` 中的 `rollback` 分支。
3. 一个部署包 `app.zip` 包含 `templates/deployment.yaml` 与 `templates/service.yaml`，流水线以 `apply_bundle` 步骤运行并传入 `values={"image":{"tag":"2.0"}}`，步骤自身又配置了 `values={"replicaCount":2}`。请说明最终渲染使用的 values 合并顺序与优先级，`_apply_bundle_docs` 如何决定 Deployment 的副本数，以及健康检查在 Service 名称与工作负载名不一致时如何找到对应的 Service。
4. 结合 `devops.py` 的实现，分析当 `ci_builder_image` 未配置、Job 提交失败、Job 提交成功但推送失败三种情况时，构建记录的状态、日志内容与最终镜像产物分别是什么；若要求“构建记录只有在 kaniko Job 真正成功后才标记为 success”，需要增加哪些查询逻辑与状态字段。
5. 参照 `scripts/test_platform_r1_r7.py` 的 `t_pipeline` 思路设计一组自测：创建包含 `apply_yaml` 与 `rollback` 步骤的自定义流水线，验证内联 YAML 的排序与命名空间补齐行为，并解释清理阶段为何需要额外用 `kubectl` 删除部署包创建的 ConfigMap。