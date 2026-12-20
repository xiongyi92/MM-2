# 流水线与 DevOps

## 1. 部署流水线（`/pipelines`）

后端 `platform/backend/pipelines.py` 提供通用流水线引擎，支持两种类型：

| 类型 | 说明 |
|---|---|
| `deploy` | 部署流水线，将应用或部署包发布到 K8s |
| `upgrade` | 升级流水线，用于镜像版本升级与回滚 |

### 1.1 应用模式与部署包模式

- **应用模式**：配置名称、Deployment/StatefulSet、命名空间、镜像、副本数、端口、Service 类型、环境变量等，由引擎生成默认步骤。
- **部署包模式**：上传部署包（裸 YAML、Helm Chart `.tgz`、ZIP/TAR 清单包），引擎渲染后按资源类型顺序应用。
- **自定义步骤**：通过 `steps` JSON 数组覆盖默认步骤，支持动作包括 `apply_bundle`、`apply_yaml`、`deploy`、`statefulset`、`service`、`scale`、`image`、`rollout` 等。

### 1.2 部署包管理（`bundles.py`）

- 支持 `.yaml/.yml`、Chart `.tgz/.tar.gz`、`.zip/.tar/.tar.gz`，上限 20 MB（解压后 80 MB）。
- 轻量模板渲染支持 `{{ .Values.key }}`、嵌套值、`{{ .Release.Name }}`、`{{ .Release.Namespace }}`、`{{ .Chart.Name }}`、`{{ .Chart.Version }}`、`{{ default "x" .Values.key }}`。
- values 优先级：平台传入覆盖值 > 包内 `values.yaml` > 内置默认值。
- 资源应用顺序：Namespace → ServiceAccount → ConfigMap/Secret → PVC/StorageClass/PV → RBAC → Service → 工作负载 → Job/CronJob → Ingress/HPA/NetworkPolicy。

相关 API：`/api/bundles`（列表/上传/详情/下载/删除）、`/api/bundles/preview`。

### 1.3 版本历史与回滚

- 每次升级记录到 `app_versions`，流水线运行记录在 `pipeline_runs`，步骤明细在 `pipeline_steps`。
- 工作负载历史可通过 `/api/k8s/workloads/{kind}/{ns}/{name}/history` 查询。
- 失败可自动回滚，也可在升级流水线/工作负载页面手动回滚（Deployment/StatefulSet `rollout undo`）。

相关 API：`/api/pipelines`、`/api/pipelines/{id}/run`、`/api/pipelines/runs`、`/api/pipelines/runs/{id}`、`/api/pipelines/meta`。

## 2. 升级流水线（`/upgrades`）

- 以应用视角列出 Deployment/StatefulSet，选择镜像版本后自动创建或复用升级流水线并执行。
- 展示版本历史、执行状态与一键回滚入口。

## 3. 应用视角（`/applications`）

`platform/backend/applications.py` 聚合 K8s Deployment/StatefulSet：

- 应用列表/详情、副本就绪状态、镜像；
- 关联版本数（`app_versions`）与最近流水线运行（`pipeline_runs`）；
- 按 Namespace 匹配项目空间归属。

相关 API：`/api/applications`、`/api/applications/stats`、`/api/applications/{ns}/{name}`。

## 4. DevOps 流水线（`/devops`）

`platform/backend/devops.py` 提供 SCM 仓库与 CI 构建：

- **SCM 仓库**：名称、URL、分支、凭据（脱敏）、Dockerfile、镜像、描述；支持仓库连接测试（`git ls-remote`）。
- **构建任务**：可在 K8s Job 中使用 kaniko 构建并推送镜像（镜像仓库与 builder 可配置）；无集群或未配置 builder 时退化为记录式构建（校验仓库可达、生成 tag/日志），供后续部署流水线消费镜像地址。
- **构建记录**：保存在 `builds` 表，支持构建日志查看与联动部署。

相关 API：`/api/devops/stats`、`/api/devops/repos`、`/api/devops/repos/{id}/test`、`/api/devops/builds`。

## 5. 推荐交付流程

```text
SCM 仓库登记 → 触发构建生成镜像 → 选择应用/部署包创建流水线
→ 执行部署 → 查看步骤日志与版本记录 → 升级镜像/回滚
```

- 流水线结束时由通知模块触发 `pipeline.success` / `pipeline.failed` 通知。
- 所有写操作（创建/执行/回滚）会写入审计日志 `audit_logs`。
