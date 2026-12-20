#!/usr/bin/env python3
"""Build the frontend zh->en dictionary used by src/i18n.js.

The dictionary has three layers:
  1. exact: full UI strings and messages with hand-written translations
  2. phrases: domain vocabulary and common fragments for composition
  3. chars: last-resort single-character fallbacks (unknown Chinese is dropped)
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXACT_TEXT = """
状态|Status
操作|Action
删除|Delete
加载中...|Loading...
关闭|Close
全部|All
端口|Port
镜像|Image
命名空间|Namespace
密码|Password
用户名|Username
确认删除|Confirm delete
类型|Type
项目|Project
应用|App
编辑|Edit
↻ 刷新|Refresh
主机地址|Host
时间|Time
流水线|Pipeline
级别|Level
创建时间|Created at
名称|Name
已保存|Saved
说明|Description
云管平台|Cloud management platform
大小|Size
工作空间|Workspace
条|records
活跃告警|Active alerts
测试中...|Testing...
监控与告警|Monitoring & Alerts
详情|Details
重启|Restart
开始时间|Start time
描述|Description
显示名称|Display name
服务健康检查|Service health check
用户|User
系统|System
平台|Platform
当前镜像|Current image
摘要|Summary
数据库|Database
数据库名|Database name
暂无数据|No data
服务目录|Service catalog
服务订阅|Service subscriptions
未配置地址|No address configured
浮动 IP|Floating IP
渠道|Channel
规则名称|Rule name
角色|Role
部署流水线|Deployment pipeline
默认主题|Default theme
上移|Move up
下移|Move down
保存|Save
信息|Info
修订历史|Revision history
全部命名空间|All namespaces
创建|Create
升级|Upgrade
参数|Parameters
取消|Cancel
回滚|Rollback
子网|Subnet
存储|Storage
审计日志|Audit log
对象|Object
导入配置|Import config
工作台|Workbench
已停用|Disabled
已启用|Enabled
平台偏好|Platform preferences
平台管理员|Platform admin
开始|Start
开始升级|Start upgrade
归属项目|Project
总览|Overview
慢查询|Slow query
成功|Success
扩缩容|Scale
持久化|Persistent
提交中...|Submitting...
操作失败: %s|Operation failed: %s
数据库日志|Database logs
无工作负载需要等待|No workload to wait for
暂无告警规则|No alert rules
暂无流水线运行记录|No pipeline runs
暂无节点|No nodes
暂无运行记录|No runs
最大连接数|Max connections
最近流水线运行|Recent pipeline runs
服务名称|Service name
权限|Permissions
条数|Count
标识|Key
测试连接|Test connection
消息|Message
消息队列|Message queue
消费者|Consumer
添加 OVS 流表|Add OVS flow
清空 Memcached|Flush Memcached
用户域|User domain
用途说明|Description
监控指标最多 24 个|Maximum 24 metrics
确认清空|Confirm flush
确认重启|Confirm restart
移除|Remove
等待滚动发布就绪|Waiting for rollout
等待超时|Timeout
系统配置|System settings
统一日志中心|Unified log center
自定义|Custom
自定义告警规则|Custom alert rule
节点|Node
规则不存在|Rule not found
警告|Warning
请选择项目|Select a project
读取日志文件...|Reading log file...
资源配额|Resource quota
路由|Route
过期|Expired
选择项目|Select project
通知渠道|Notification channel
邮箱|Email
部署包|Bundle
配置|Config
配置中心|Config center
配置参数|Parameters
配额|Quota
错误日志|Error log
队列|Queue
队列名称|Queue name
静默|Silence
静默规则|Silence rule
项目域|Project domain
项目空间|Project space
默认开启告警提示音|Enable alert sound by default
默认项目|Default project
确认|Confirm
绑定项目|Bind project
网络|Network
查看|View
查询|Query
查询数据|Query data
查询结果|Query result
数据查询|Data query
数据库管理|Database management
中间件管理|Middleware management
服务订阅|Service subscription
性能监控|Performance monitoring
告警管理|Alert management
日志中心|Log center
通知管理|Notification management
升级流水线|Upgrade pipeline
用户与角色|Users & roles
退出|Logout
刷新|Refresh
语言|Language
登录|Login
登 录|Sign in
登录中...|Signing in...
登录失败|Login failed
登录平台|Sign in to platform
登录成功|Signed in
无|None
正常|Normal
失败|Failed
删除失败: %s|Delete failed: %s
连接失败: %s|Connection failed: %s
测试失败：|Test failed:
测试成功：|Test succeeded:
上传中...|Uploading...
上传失败|Upload failed
上传部署包|Upload bundle
主机|Host
时间范围|Time range
来源|Source
关键字|Keyword
日志级别|Log level
日志类型|Log type
搜索日志内容|Search logs
导出|Export
导入|Import
套用|Apply
下载|Download
查看日志|View logs
查看表|View tables
查看步骤|View steps
查看监控|View monitoring
查看流表|View flows
查看网桥流表|View bridge flows
查看详情 →|View details →
返回|Back
告警提示音已开启|Alert sound enabled
告警提示音已关闭|Alert sound disabled
另有 ${fresh.length - 3} 条新告警|${fresh.length - 3} more new alerts
服务实例不存在|Service instance not found
项目不存在|Project not found
流水线不存在|Pipeline not found
应用不存在|Application not found
用户不存在|User not found
角色不存在|Role not found
工作空间不存在|Workspace not found
用户名或密码错误|Invalid username or password
登录已过期，请重新登录|Session expired, please sign in again
未登录或登录已过期|Not logged in or session expired
权限不足：需要「%s」权限|Insufficient permission: requires "%s"
SQL 不能为空|SQL cannot be empty
请选择数据库并填写 SQL|Select a database and enter SQL
请选择数据库|Select a database
请输入 SQL 语句|Please enter SQL
请输入 key|Please enter key
请输入新镜像|Please enter a new image
请输入变量值|Please enter a value
请输入密码|Please enter password
请输入服务名称|Please enter service name
请输入虚拟机名称|Please enter VM name
请输入队列名称|Please enter queue name
请填写用户名|Please enter username
请至少选择一个通知渠道|Please select at least one notification channel
用户名已存在|Username already exists
密码至少 6 位|Password must be at least 6 characters
端口必须为整数|Port must be an integer
端口范围 1~65535|Port range 1-65535
副本数必须为整数|Replicas must be an integer
副本数范围 0~20|Replicas range 0-20
镜像地址不能为空且不能含空格|Image address cannot be empty or contain spaces
目标副本数（0~20）|Target replicas (0-20)
新镜像与当前镜像相同|New image is the same as the current image
当前镜像已是 %s，无需回滚|Current image is already %s, no rollback needed
确认切换|Confirm switch
确认执行|Confirm execute
确认取出|Confirm fetch
确认重建|Confirm recreate
确认开启|Confirm enable
确认关闭|Confirm disable
确定|OK
处理中...|Processing...
查询中...|Querying...
执行中...|Executing...
切换中...|Switching...
备份中...|Backing up...
导出中...|Exporting...
运行中|Running
异常|Abnormal
就绪|Ready
未确认|Unacked
可达|Reachable
内置|Built-in
系统库|System DB
业务库|Business DB
管理员|Admin
项目管理员|Project admin
编辑者|Editor
只读观察者|Read-only observer
全部权限|All permissions
启用|Enable
停用|Disable
测试|Test
复制|Copy
清空|Clear
启动|Start
停止|Stop
部署|Deploy
执行|Run
搜索|Search
绑定|Bind
解绑|Unbind
收藏|Favorite
取消收藏|Unfavorite
已收藏|Favorited
已取消收藏|Unfavorited
已加入收藏|Added to favorites
已移除|Removed
已加载|Loaded
已刷新|Refreshed
已执行|Executed
已记录|Recorded
已同步|Synchronized
已热加载|Hot-reloaded
已复制|Copied
已导出|Exported
已导入|Imported
已应用|Applied
已配置|Configured
已连接|Connected
已发送|Sent
已回滚|Rolled back
已升级|Upgraded
已扩容|Scaled
已保存并应用|Saved and applied
已创建|Created
已更新|Updated
已重启|Restarted
已停止|Stopped
已启动|Started
已清空|Cleared
已绑定|Bound
已解绑|Unbound
已恢复|Restored
已关闭慢查询日志|Slow query log disabled
已开启慢查询日志（SET GLOBAL slow_query_log = ON）|Slow query log enabled (SET GLOBAL slow_query_log = ON)
请求失败|Request failed
网络请求失败，请检查平台服务|Network request failed, please check platform service
企业级云管门户 · 全局概览与快捷入口|Enterprise cloud portal · global overview and shortcuts
资源总览|Resource overview
I / P / S 三层资源全局视图|Global view of I/P/S layers
虚拟机|Virtual machines
OpenStack 实例管理|OpenStack instance management
网络与镜像|Networks & images
镜像 / 网络 / 子网 / 浮动 IP / 路由 / 配额|Images / networks / subnets / floating IPs / routers / quotas
集群节点|Cluster nodes
Kubernetes 节点与命名空间|Kubernetes nodes and namespaces
工作负载|Workloads
Deployment / StatefulSet / Pod / Service 管理|Deployment / StatefulSet / Pod / Service management
集群事件|Cluster events
应用管理|Application management
应用视角统一管理 Deployment / StatefulSet / 版本 / 流水线|Unified app-centric management of Deployments / StatefulSets / versions / pipelines
MariaDB 监控 / 数据查询 / 变量配置 / 日志 / 备份|MariaDB monitoring / query / variables / logs / backup
RabbitMQ 消息 / Memcached 键值 / Open vSwitch 流表 / 系统服务|RabbitMQ messages / Memcached KV / OVS flows / system services
数据库 / 消息队列 / 缓存 / Web 服务目录与项目订阅|Database / MQ / cache / web service catalog and project subscriptions
数据库 / 消息队列 / 缓存 / 微服务中间件 / Web 服务目录与项目订阅|Database / MQ / cache / microservice middleware / web service catalog and project subscriptions
微服务全家桶|Microservice Suite
微服务中间件|Microservice Middleware
Nacos 注册中心 / 配置中心，支持服务发现与动态配置|Nacos registry and config center with service discovery and dynamic configuration
ZooKeeper 分布式协调服务，服务注册 / 分布式锁 / 配置管理|ZooKeeper distributed coordination service for registration, locks and configuration management
Seata 分布式事务协调器（TC），提供 AT / TCC / Saga / XA 事务模式|Seata distributed transaction coordinator (TC) with AT / TCC / Saga / XA transaction modes
Spring Cloud 微服务|Spring Cloud Microservices
Spring Cloud 微服务应用与网关，集成 Nacos / Seata / ZooKeeper 全家桶|Spring Cloud microservices and gateway with Nacos / Seata / ZooKeeper suite integration
上下文路径|Context path
分组|Group
根路径（Chroot）|Root path (Chroot)
会话超时（毫秒）|Session timeout (ms)
权限模式|Auth scheme
TC 端口|TC port
控制台端口|Console port
事务分组|Transaction group
事务存储模式|Transaction store mode
健康检查路径|Health check path
环境|Profile
注册中心|Registry
工作空间 / 项目 / 成员角色 / 资源配额（多租户）|Workspaces / projects / members & roles / quotas (multi-tenancy)
Prometheus 指标趋势（可配置）与抓取目标|Prometheus metric trends (configurable) and scrape targets
Alertmanager 告警 / 静默 / 规则 / 历史|Alertmanager alerts / silences / rules / history
容器 / 审计 / 数据库 / 告警日志统一检索|Unified search across container / audit / database / alert logs
Webhook / 邮件渠道、通知规则、告警联动|Webhook / email channels, notification rules, alert integration
通用流水线（Deployment / StatefulSet / 部署包 / 自定义步骤）|Generic pipeline (Deployment / StatefulSet / bundle / custom steps)
应用版本升级、历史与回滚|Application version upgrades, history and rollback
平台设置 / 环境模板 / 配置字典 / 导入导出（可移植）|Platform settings / environment templates / config dictionary / import-export (portable)
组件连接 / 监控指标 / 告警规则 / 数据存储|Component connections / metrics / alert rules / data storage
用户管理 / 角色定义 / 权限绑定（RBAC）|User management / role definition / permission binding (RBAC)
总览|Overview
监控与告警|Monitoring & alerts
流水线|Pipelines
系统|System
服务目录|Service catalog
I 层 · 基础设施|Layer I · Infrastructure
P 层 · 容器平台|Layer P · Container platform
S 层 · 服务与中间件|Layer S · Services & middleware
集群|Cluster
环境变量|Environment variables
版本|Version
版本历史|Version history
历史记录|History
变更原因|Reason
来源|Source
目标|Target
当前值|Current value
新值|New value
格式|Format
单位|Unit
颜色|Color
标题|Title
描述|Description
备注|Remark
别名|Alias
名称|Name
值|Value
列|Column
行|Row
条|records
个|items
项|items
台|hosts
次|times
秒|seconds
分钟|minutes
小时|hours
天|days
字节|bytes
无内容|No content
暂无|No
应用商店|App Store
应用仓库|App Repositories
应用模板|App Templates
应用实例|App Instances
已部署|Deployed
添加仓库|Add Repository
添加应用仓库|Add App Repository
保存为应用模板|Save as App Template
发布应用|Deploy App
仓库列表|Repository List
仓库名称|Repository Name
仓库地址|Repository URL
仓库说明|Repository Description
显示名称|Display Name
来源仓库|Source Repository
应用版本|App Version
应用名称|App Name
模板名称|Template Name
发布时间|Release Time
版本|Version
说明|Description
命名空间|Namespace
Helm 仓库管理 · 应用模板 · 应用实例发布|Helm repository management · app templates · app instance deployment
Helm 仓库|Helm Repositories
应用实例发布|App Instances
发布|Deploy
共|Total
每页|Per page
首页|First
末页|Last
展开全部|Expand All
折叠全部|Collapse All
展开|Expand
折叠|Collapse
展开全部分组|Expand all groups
折叠全部分组|Collapse all groups
全部仓库|All Repositories
未找到匹配的仓库|No matching repositories
未找到匹配的 Chart|No matching Charts
未找到匹配的模板|No matching templates
未找到匹配的实例|No matching instances
请选择左侧仓库查看 Chart|Select a repository on the left to view Charts
加载失败|Load failed
暂无 chart|No charts
搜索仓库名称 / 地址 / 说明|Search repository name / URL / description
搜索 Chart 名称 / 版本 / 说明|Search Chart name / version / description
搜索模板名称 / Chart / 仓库 / 说明|Search template name / Chart / repository / description
搜索应用名称 / Chart / 命名空间 / 状态|Search app name / Chart / namespace / status
＋ 添加仓库|+ Add Repository
应用列表（统一应用视角）|Application list (unified app view)
平台操作记录 · 多维检索 / 统计 / 导出|Platform operation records · multi-dimensional search / statistics / export
登记多个 Kubernetes 集群 · 连接测试 / 节点与命名空间视图|Register multiple Kubernetes clusters · connection test / node and namespace views
SCM 仓库 / CI 构建 / 构建日志 / 联动部署|SCM repositories / CI builds / build logs / linked deployment
暂无仓库，请先添加|No repositories yet, please add one first
暂无应用模板|No app templates
暂无应用实例|No app instances
暂无 chart，点击「刷新索引」拉取|No charts, click "Refresh Index" to fetch
暂无说明|No description
刷新索引|Refresh Index
刷新中...|Refreshing...
存为模板|Save as Template
仓库名称和地址不能为空|Repository name and URL are required
应用仓库已添加|App repository added
应用模板已保存|App template saved
应用名称和 chart 不能为空|App name and chart are required
应用已发布|App deployed
应用发布失败，请查看状态|App deployment failed, please check status
审计日志|Audit Log
审计中心|Audit Center
平台操作记录|Platform operation records
多维检索|Multi-dimensional search
多维检索 / 统计 / 导出|Multi-dimensional search / statistics / export
检索过滤|Search & Filter
操作分布|Operation Distribution
操作明细|Operation Details
开始日期|Start Date
结束日期|End Date
当前结果|Current Results
操作总数|Total Operations
活跃用户|Active Users
操作类型|Operation Types
全部用户|All Users
全部记录|All Records
查询|Query
重置|Reset
导出|Export
上一页|Previous
下一页|Next
已应用过滤条件|Filters applied
显示全部记录|Show all records
多集群纳管|Multi-Cluster Management
集群登记|Cluster Registration
集群列表|Cluster List
集群总数|Total Clusters
启用中|Active
集群名称|Cluster Name
集群名称不能为空|Cluster name is required
连接测试|Connection Test
连接成功|Connection successful
连接失败|Connection failed
集群详情|Cluster Details
添加集群|Add Cluster
编辑集群|Edit Cluster
删除集群|Delete Cluster
集群已添加|Cluster added
集群已更新|Cluster updated
集群已删除|Cluster deleted
命名空间|Namespaces
节点|Nodes
版本|Version
角色|Role
状态|Status
凭据|Credentials
显示名称|Display Name
说明|Description
API Server|API Server
当前上下文|Current Context
启用|Enabled
停用|Disabled
kubeconfig 路径|kubeconfig Path
留空表示不修改|Leave empty to keep unchanged
与 API Server 二选一|Choose either this or API Server
DevOps 流水线|DevOps Pipeline
SCM 仓库|SCM Repository
SCM 仓库|SCM Repositories
构建记录|Build Records
构建日志|Build Log
构建总数|Total Builds
触发构建|Trigger Build
开始构建|Start Build
构建已触发|Build triggered
构建中|Building
构建成功|Build succeeded
构建失败|Build failed
构建任务|Build Job
仓库|Repository
仓库列表|Repository List
仓库地址|Repository URL
仓库可达|Repository reachable
仓库不可达|Repository unreachable
仓库名称|Repository Name
仓库名称不能为空|Repository name is required
仓库已添加|Repository added
仓库已更新|Repository updated
仓库已删除|Repository deleted
仓库已存在|Repository already exists
Git URL|Git URL
分支|Branch
目标镜像|Target Image
分支|Branches
凭据（Token）|Credential (Token)
添加 SCM 仓库|Add SCM Repository
编辑 SCM 仓库|Edit SCM Repository
触发 CI 构建|Trigger CI Build
镜像 Tag|Image Tag
分支|Branch
构建后部署流水线|Deploy pipeline after build
不联动|No linkage
留空自动生成时间戳|Leave empty to auto-generate timestamp
留空使用仓库默认分支|Leave empty to use repository default branch
留空使用仓库目标镜像|Leave empty to use repository target image
请选择 SCM 仓库|Please select an SCM repository
查看日志|View Log
无|None
已配置|Configured
成功|Success
失败|Failed
提交|Commit
开始时间|Start Time
构建通过 K8s Job（kaniko）执行；未配置 builder 镜像时按记录式构建生成镜像地址，供部署流水线消费。|Builds run via K8s Job (kaniko); without a builder image, a record-mode build generates the image address for the deploy pipeline.
创建虚拟机|Create VM
刷新状态|Refresh Status
刷新虚拟机状态|Refresh VM status
Nova 未返回控制台地址|Nova did not return a console URL
▶ 触发构建|▶ Trigger Build
仓库名称 *|Repository Name *
仓库名称和 URL 不能为空|Repository name and URL are required
暂无构建记录|No build records yet
用途备注|Description / Notes
耗时|Duration
规格|Flavor
触发|Trigger
默认分支|Default branch
CI 联动|CI linked
IP 地址|IP Address
SCM 仓库 *|SCM Repository *
SSH 密钥（可选）|SSH Key (optional)
↗ 新窗口打开|↗ Open in new window
↻ 重新获取地址|↻ Refresh URL
▶ 构建|▶ Build
下载日志|Download Log
不可达|Unreachable
不注入密钥|No key injected
仓库 / 分支|Repository / Branch
仓库不可达：|Repository unreachable:
仓库可达：|Repository reachable:
全部构建记录|All Build Records
全部项目|All Projects
分支 / 构建配置|Branch / Build Config
删除仓库|Delete Repository
删除后实例及其磁盘将被释放，不可恢复。|The instance and its disks will be released and cannot be recovered.
删除虚拟机|Delete VM
刷新数据|Refresh Data
加载虚拟机列表...|Loading VMs...
去添加仓库|Add Repository
名称支持中文、字母、数字及 . _ -；虚拟机创建后将接入所选网络，可在控制台或通过浮动 IP 访问。使用 cloud-init 镜像可自动注入密钥。|Name supports Chinese, letters, digits and . _ -; the VM will attach to the selected network and can be accessed via console or floating IP. Cloud-init images support SSH key injection.
复制失败，请手动选择日志文本|Copy failed, please select log text manually
复制日志|Copy Log
如 my-app|e.g. my-app
如 vm-web-01|e.g. vm-web-01
实时刷新中|Live refresh
实时自动刷新|Live auto-refresh
宿主机|Host
已接入代码仓库|Connected Repositories
开始时间 / 耗时|Start Time / Duration
手动|Manual
控制台通过 Nova os-getVNCConsole 获取一次性令牌并由 noVNC（192.168.43.5:6080）提供图形界面；黑屏表示虚拟机未运行、未安装图形环境或尚未完成启动，可先点击「启动」或等待系统引导。|The console obtains a one-time token via Nova os-getVNCConsole and renders in noVNC (192.168.43.5:6080); a black screen means the VM is stopped, has no graphical environment, or is still booting—try Start or wait for boot.
搜索仓库 / 分支 / 镜像 / 提交|Search repository / branch / image / commit
搜索仓库名称 / URL / 分支 / 镜像|Search repository name / URL / branch / image
支持 HTTPS / SSH Git 地址；镜像仓库地址留空时使用仓库名称作为镜像名。|Supports HTTPS / SSH Git URLs; if the image repository is empty, the repository name is used as the image name.
日志已复制|Log copied
暂无 SCM 仓库|No SCM repositories yet
暂无日志|No logs yet
暂无日志可复制|No logs to copy
暂无虚拟机|No VMs yet
未测试|Not tested
构建失败次数|Failed Builds
构建已触发：|Build triggered:
构建成功次数|Successful Builds
正在向 Nova 申请 VNC 控制台令牌...|Requesting VNC console token from Nova...
没有匹配的仓库|No matching repositories
没有匹配的构建记录|No matching build records
浮动|Floating
添加 Git 仓库后，可测试连通性、触发 CI 构建并联动部署流水线|Add a Git repository to test connectivity, trigger CI builds and link deploy pipelines
添加 SCM 仓库并触发一次构建，构建日志会显示在这里|Add an SCM repository and trigger a build; logs will appear here
清除搜索|Clear Search
清除筛选|Clear Filters
留空使用默认分支|Leave empty to use default branch
联动流水线|Linked Pipeline
获取 VNC 控制台失败：|Failed to get VNC console:
虚拟机名称|VM Name
触发 / 流水线|Trigger / Pipeline
试试更换关键词|Try different keywords
试试更换关键词或状态筛选|Try different keywords or status filters
还没有 SCM 仓库|No SCM repositories yet
还没有可用的 SCM 仓库，|No available SCM repository yet,
连通性|Connectivity
（共享）| (shared)
（外部）| (external)
＋ 创建虚拟机|＋ Create VM
网络拓扑|Network Topology
OpenStack 网络拓扑自动发现与实时流量监控|Auto-discovery and live traffic monitoring for OpenStack networks
自动刷新已暂停|Auto refresh paused
实时监控中|Live monitoring
· 每 3 秒采样 OVS 端口流量|· Samples OVS port traffic every 3 seconds
更新于|Updated at
▶ 继续刷新|▶ Resume Refresh
⏸ 暂停刷新|⏸ Pause Refresh
刷新中...|Refreshing...
↻ 刷新拓扑|↻ Refresh Topology
正在发现 OpenStack 网络拓扑...|Discovering OpenStack network topology...
网络拓扑加载失败|Failed to load network topology
重试|Retry
外部|External
租户|Tenant
路由|Router
虚拟机|Virtual Machine
发现端口|Discovered ports
运行实例|Running Instances
实例端口按 OVS 映射|Instance ports mapped via OVS
拓扑链路|Topology Links
活跃链路|Active links
实例接收速率|Instance RX Rate
实例发送速率|Instance TX Rate
OVS 实时接口统计|OVS live interface stats
流量采集不可用|Traffic collection unavailable
采样|Sampling
接口|interfaces
未发现网络拓扑资源|No network topology resources discovered
请确认 OpenStack Neutron / Nova 已配置且可访问|Make sure OpenStack Neutron / Nova is configured and reachable
空闲|Idle
外部网络|External Network
租户网络|Tenant Network
路由链路|Router Link
接收流量|Receive traffic
发送流量|Send traffic
点击节点或链路查看详情|Click a node or link to view details
实时流量采集不可用：|Live traffic collection unavailable:
无法连接主机 Agent 或 OVS 统计不可用|Unable to reach host Agent or OVS stats unavailable
发现摘要|Discovery Summary
采集来源|Traffic Source
采样接口|Sampled Interfaces
拓扑端口|Topology Ports
更新时间|Updated At
实时流量趋势|Live Traffic Trend
实例端口 · bps|Instance ports · bps
等待流量采样...|Waiting for traffic samples...
活跃链路 Top|Top Active Links
当前无活跃流量，触发网络访问后将实时显示|No active traffic now; live rates appear once network traffic is generated
发现提示|Discovery Insights
正常|Normal
✓ 拓扑连接完整，未发现异常|✓ Topology complete, no anomalies found
← 返回概览|← Back to Overview
清除选择|Clear Selection
接收速率|Receive Rate
累计|Total
发送速率|Send Rate
基本信息|Basic Info
网络类型|Network Type
所属项目|Project
共享网络|Shared Network
已启用|Enabled
未启用|Disabled
关联实例|Attached Instances
路由接口|Router Interface
浮动 IP|Floating IP
管理状态|Admin State
启用|Enabled
禁用|Disabled
路由模式|Router Mode
分布式|Distributed
集中式|Centralized
高可用 HA|High Availability HA
外部网关|External Gateway
未配置外部网关|No external gateway configured
宿主机|Host
规格|Flavor
固定 IP|Fixed IP
创建时间|Created At
子网|Subnets
未配置子网|No subnets configured
未命名子网|Unnamed Subnet
网关|Gateway
未发现内部接口|No internal interfaces found
关联链路|Related Links
暂无关联链路|No related links
链路详情|Link Details
链路类型|Link Type
源节点|Source Node
目标节点|Target Node
地址 / 标签|Address / Label
端口 ID|Port ID
MAC 地址|MAC Address
采集接口|Sampled Interface
接收包数|RX Packets
发送包数|TX Packets
浮动 IP 链路复用实例端口流量统计，用于展示浮动 IP 绑定关系|Floating IP links reuse instance port stats to visualize the binding
链路|Link
节点|Node
无子网|No subnet
无 IP|No IP
分布式路由|Distributed Router
实例端口|Instance Port
路由网关|Router Gateway
刷新拓扑失败：|Failed to refresh topology:
外部网络 / 直连实例|Routers / Direct Instances
路由 / 直连实例|Routers / Direct Instances
虚拟机实例|VM Instances
接收|Receive
发送|Send
不可用|Unavailable
Open vSwitch 实时统计|Open vSwitch live stats
实例端口异常|Instance port anomaly
路由端口异常|Router port anomaly
浮动 IP 未绑定|Floating IP unbound
浮动 IP 状态异常|Floating IP status anomaly
租户网络未连接路由|Tenant network not connected to router
路由未配置外部网关|Router has no external gateway
实例非运行状态|Instance not in running state
实例未发现网络端口|No network port found for instance
拓扑数据获取失败|Failed to fetch topology data
实时流量采集不可用|Live traffic collection unavailable
流量采集提示|Traffic collection notice
监控总览 · 平台自身服务监控 · 外部接入服务监控|Monitoring Overview · Platform Monitoring · External Monitoring
监控总览|Monitoring Overview
平台自身与外部接入一屏总览|Single-pane view of platform and external services
平台自身服务|Platform Services
OpenStack / K8s / 平台主机与中间件|OpenStack / K8s / platform host & middleware
外部接入服务|External Services
外部物理主机与服务订阅实例|External hosts and subscribed services
监控 / 平台自身服务|Monitoring / Platform Services
监控 / 外部接入服务|Monitoring / External Services
外部探测更新：|External probe updated:
平台数据更新：|Platform data updated:
加载监控总览...|Loading monitoring overview...
平台监控加载失败：|Failed to load platform monitoring:
外部接入监控加载失败：|Failed to load external monitoring:
平台自身服务监控|Platform Service Monitoring
平台内置组件：OpenStack、Kubernetes、平台默认物理主机、系统服务与 MariaDB / RabbitMQ / Memcached / OVS；点击卡片可下钻|Built-in components: OpenStack, Kubernetes, default platform host, system services, MariaDB / RabbitMQ / Memcached / OVS. Click a card to drill down.
进入平台自身监控 →|Open platform monitoring →
外部接入服务监控|External Service Monitoring
通过纳管接入的外部物理主机，以及「应用商店 → 服务订阅」中的外部服务实例（平台默认主机与平台内置中间件不计入此处）|Managed external hosts and external service instances from App Store → Service Subscriptions (default platform host and built-in middleware excluded)
进入外部接入监控 →|Open external monitoring →
平台物理主机|Platform Host
平台系统服务|Platform System Services
平台 MariaDB|Platform MariaDB
平台 RabbitMQ|Platform RabbitMQ
平台 Memcached|Platform Memcached
Open vSwitch 网络|Open vSwitch Network
OpenStack 云平台|OpenStack Cloud
Kubernetes 容器平台|Kubernetes Platform
运行正常|Healthy
存在异常|Has issues
负载偏高|High load
缓冲池偏高|High buffer pool
未检测到网桥|No bridge detected
检测中...|Checking...
正常服务|Active services
异常服务|Failed services
采样服务|Sampled services
平台内置系统服务全部 active|All built-in platform services are active
暂无可用指标|No metrics available
外部主机探测失败：|External host probe failed:
正在探测外部主机...|Probing external hosts...
外部服务探测失败：|External service probe failed:
正在探测外部服务...|Probing external services...
暂无外部接入主机（平台默认主机不计入）|No external hosts (default platform host excluded)
添加 / 导入外部主机|Add / Import External Hosts
管理物理主机 / 批量导入 →|Manage / Import Hosts →
暂无外部接入服务，请先在应用商店「服务订阅」中添加服务实例|No external services. Add service instances in App Store → Service Subscriptions first.
前往服务订阅|Go to Service Subscriptions
管理服务订阅 →|Manage Service Subscriptions →
外部物理主机|External Hosts
基础设施（OpenStack）|Infrastructure (OpenStack)
容器平台（Kubernetes）|Container Platform (Kubernetes)
平台服务（中间件与系统服务）|Platform Services (Middleware & System)
指标趋势与抓取（Prometheus）|Metrics & Scraping (Prometheus)
加载平台监控数据...|Loading platform monitoring data...
OpenStack 数据获取失败：|Failed to fetch OpenStack data:
Kubernetes 数据获取失败：|Failed to fetch Kubernetes data:
管理物理主机配置 →|Manage Host Configuration →
外部接入主机请在「外部接入服务 → 外部物理主机」查看|View external hosts in External Services → External Hosts
暂无平台主机采样趋势数据（等待采样器写入 host_cpu / host_mem / host_disk_root）|No platform host trend yet (waiting for sampler to write host_cpu / host_mem / host_disk_root)
平台中间件指标采样趋势|Platform Middleware Metric Trends
平台内置 MariaDB / RabbitMQ / Memcached / 系统服务属于平台自身监控；外部订阅服务请前往「外部接入服务 → 外部接入服务」查看连通性探测。|Built-in MariaDB / RabbitMQ / Memcached / system services belong to platform monitoring; view external subscribed service connectivity under External Services → External Services.
外部主机总数|External Hosts
平均探测延迟|Avg probe latency
外部物理主机实时监控|External Host Live Monitoring
搜索主机名称 / 地址 / 系统|Search host name / address / OS
全部状态|All statuses
清空筛选|Clear filters
暂无外部接入主机，可在物理主机页添加或批量导入（平台默认主机不计入）|No external hosts. Add or bulk import on the Hosts page (default platform host excluded).
外部主机资源趋势|External Host Resource Trends
暂无外部主机采样趋势（等待采样器写入 host_<主机ID>_cpu/mem/disk 指标）|No external host trend yet (waiting for sampler to write host_<id>_cpu/mem/disk metrics)
仅监控通过物理主机页纳管的外部主机；平台默认主机|Only external hosts managed on the Hosts page are monitored; the default platform host
自动归入「平台自身服务 → 基础设施」。外部主机 Agent 需提供 |is included in Platform Services → Infrastructure. External host Agent must expose
管理 / 批量导入主机 →|Manage / Import Hosts →
监控对象来自「应用商店 → 服务订阅」中的外部服务实例；每 30 秒自动并发探测连通性，不包含平台自身 MariaDB / RabbitMQ / Memcached 等内置组件。|Monitors external service instances from App Store → Service Subscriptions with concurrent probes every 30s; built-in MariaDB / RabbitMQ / Memcached components are excluded.
外部服务总数|External Services
外部接入服务连通性监控|External Service Connectivity Monitoring
搜索服务名称 / 地址 / 项目|Search service name / address / project
全部类型|All types
延迟|Latency
检测结果|Probe result
项目 / 绑定|Project / Bindings
全局|Global
连接成功：|Connection succeeded:
连接失败：|Connection failed:
连接测试失败：|Connection test failed:
在线|Online
离线|Offline
搜索原因 / 对象 / 消息|Search reason / object / message
Kubernetes 事件默认仅保留约 1 小时，平台每 30 秒自动归档并持久化最近 7 天历史，已过期事件仍可查询。|Kubernetes events are retained for about 1 hour by default; the platform archives and persists the last 7 days every 30 seconds so expired events remain searchable.
没有符合筛选条件的事件|No events match the filters
暂无事件（集群当前无事件，后续事件会自动归档保留 7 天）|No events yet (no active cluster events; new events will be archived and retained for 7 days)
""".strip()

PHRASES_TEXT = """
保留最近 7 天|retained for last 7 days
条事件|events
不能为空|cannot be empty
不能包含空格|cannot contain spaces
不存在|does not exist
不合法|invalid
不支持|not supported
不允许|not allowed
不能修改|cannot be changed
不能删除|cannot be deleted
不能为空且不能含空格|cannot be empty or contain spaces
需要整数|must be an integer
需要数字|must be a number
必须为整数|must be an integer
必须为数组|must be an array
必须为对象|must be an object
需为整数|must be an integer
需为数组|must be an array
需为 JSON 数组|must be a JSON array
需为 JSON 对象|must be a JSON object
需以字母开头|must start with a letter
范围|range
取值|value
最大值|max
最小值|min
最多|maximum
至少|at least
超过|exceeds
上限|limit
下限|minimum
已存在|already exists
已删除|deleted
已创建|created
已更新|updated
已保存|saved
已启用|enabled
已停用|disabled
已连接|connected
已断开|disconnected
已过期|expired
已恢复|restored
已取消|cancelled
已完成|completed
已开始|started
已结束|finished
已失败|failed
已成功|succeeded
已回滚|rolled back
已升级|upgraded
已部署|deployed
已应用|applied
已绑定|bound
已解绑|unbound
已清空|flushed
已移除|removed
已添加|added
已发送|sent
已接收|received
已加载|loaded
已刷新|refreshed
已同步|synchronized
已记录|recorded
已执行|executed
已选择|selected
未配置|not configured
未设置|not set
未找到|not found
未绑定|unbound
未确认|unacked
未开启|disabled
未启用|not enabled
未登录|not logged in
未指定|not specified
未实现|not implemented
未解析|not parsed
无法解析|cannot parse
无法连接|cannot connect
无法读取|cannot read
无法写入|cannot write
无法执行|cannot execute
请填写|Please enter
请输入|Please enter
请选择|Please select
请确认|Please confirm
请检查|Please check
请先|Please first
请勿|Please do not
是否|whether
确定|confirm
确认|confirm
取消|cancel
关闭|close
删除|delete
编辑|edit
创建|create
新建|create
添加|add
移除|remove
清空|flush
保存|save
提交|submit
执行|execute
运行|run
启动|start
停止|stop
重启|restart
回滚|rollback
升级|upgrade
部署|deploy
应用|apply
绑定|bind
解绑|unbind
测试|test
连接|connect
断开|disconnect
查询|query
搜索|search
过滤|filter
导出|export
导入|import
套用|apply
切换|switch
刷新|refresh
重试|retry
返回|back
查看|view
详情|details
复制|copy
上传|upload
下载|download
收藏|favorite
取消收藏|unfavorite
上移|move up
下移|move down
启用|enable
停用|disable
开启|enable
禁用|disable
恢复默认|restore defaults
重置|reset
继续|continue
完成|complete
跳过|skip
等待|wait
超时|timeout
失败|failed
成功|success
错误|error
警告|warning
信息|info
严重|critical
正常|normal
异常|abnormal
健康|healthy
可用|available
不可用|unavailable
就绪|ready
活跃|active
作用中|active
过期|expired
有效|valid
无效|invalid
只读|read-only
持久化|persistent
临时|temporary
动态|dynamic
静态|static
本地|local
外部|external
共享|shared
私有|private
公开|public
内置|built-in
自定义|custom
默认|default
可选|optional
必填|required
当前|current
目标|target
新|new
旧|old
前|previous
后|next
上|up
下|down
开始|start
结束|end
最小|min
最大|max
总计|total
合计|total
平均|average
峰值|peak
使用率|usage
命中率|hit rate
连接数|connections
查询数|queries
线程数|threads
缓存|cache
缓冲池|buffer pool
流表|flow
网桥|bridge
交换机|switch
主机|host
服务|service
系统服务|system service
消息队列|message queue
数据库|database
中间件|middleware
工作负载|workload
应用|application
项目|project
工作空间|workspace
命名空间|namespace
集群|cluster
节点|node
容器|container
镜像|image
网络|network
子网|subnet
路由|router
安全组|security group
实例|instance
虚拟机|virtual machine
云主机|cloud host
配额|quota
权限|permission
角色|role
用户|user
成员|member
事件|event
日志|log
审计|audit
告警|alert
静默|silence
通知|notification
渠道|channel
规则|rule
指标|metric
监控|monitoring
流水线|pipeline
步骤|step
版本|version
修订|revision
副本|replicas
端口|port
地址|address
协议|protocol
参数|parameter
配置|config
设置|settings
平台|platform
系统|system
资源|resource
状态|status
操作|action
类型|type
名称|name
时间|time
值|value
描述|description
备注|remark
标识|key
标签|tag
来源|source
结果|result
摘要|summary
原因|reason
耗时|duration
大小|size
条数|count
行数|rows
时间范围|time range
关键字|keyword
级别|level
列|column
行|row
个| 
项| 
条| 
台| 
次| 
位| 
秒|s
分钟|min
小时|h
天|d
字节|bytes
层|Layer
的| 
了| 
和|and
与|and
或|or
及|and
在|in
从|from
到|to
为|to
是|is
不|not
可|can
已| 
未|not 
将|will 
请|Please 
如|e.g. 
把| 
按|by
该|this 
此|this 
其|its 
它|it
我|my
你|you
们|s
吗|?
呢|?
吧| 
了| 
着| 
过| 
很|very 
最|most 
更|more 
再|again 
也|also 
都|all 
只|only 
就|then 
而|and 
但|but 
因|because 
所以|so 
如果|if 
否则|otherwise 
并且|and
或者|or
以及|and
对于|for
关于|about
通过|via
使用|use
用于|for
可以|can
应该|should
需要|need
必须|must
可能|may
已经| 
正在|ing 
之后|after
之前|before
其中|among
同时|also
另外|also
例如|e.g.
等等|etc.
新告警|New alert
无需|no need
已是|is
原地|in place
队列属性|queue properties
并按|and
新参数|new parameters
重建|rebuild
确定删除|Confirm delete
多租户|multi-tenant
达到上限|limit reached
结果已截断|result truncated
立即|immediately
可选|optional
必填|required
值不合法|invalid value
格式不合法|invalid format
健康检查|health check
滚动更新|rolling update
滚动发布|rollout
资源配额|resource quota
无状态应用|stateless application
有状态应用|stateful application
应用视角|application view
版本记录|version record
回滚到|roll back to
升级到|upgrade to
部署到|deploy to
执行时间|execution time
当前会话|current sessions
累计|total
增量|delta
瞬时|instant
连接状态|connection status
服务发现|service discovery
环境模板|environment template
导入导出|import/export
配置项|config item
配置分组|config group
配置文档|config document
密钥|secret
脱敏|masked
保留原值|keep original
留空|leave blank
仅|only
同时|also
默认开启|enabled by default
默认使用|uses by default
登录后|after login
浏览器|browser
顶栏|top bar
侧边栏|sidebar
页面|page
卡片|card
表格|table
弹窗|modal
按钮|button
提示|tip
副标题|subtitle
页脚|footer
主题切换|theme switch
提示音|notification sound
告警规则|alert rule
告警历史|alert history
抓取目标|scrape target
指标趋势|metric trend
通知规则|notification rule
发送历史|send history
渠道类型|channel type
邮件|email
网关|gateway
端口探测|port probe
服务可用性|service availability
唯一标识|unique key
项目标识|project key
工作空间标识|workspace key
角色标识|role key
内置角色|built-in role
权限点|permission
权限不足|insufficient permission
资源类型|resource type
操作记录|operation record
最近操作|recent operations
日志检索|log search
日志来源|log source
节点状态|node status
三层|three layers
基础设施|infrastructure
容器平台|container platform
服务与中间件|services and middleware
多租户项目空间|Multi-tenant project spaces
队列|queue
空间|space
自动|auto
清理|clean
降级|downgrade
组通过|groups passed
通过|passed
吗？|?
删除队列|delete queue
创建队列|create queue
修改队列|modify queue
清空队列|purge queue
队列参数|queue parameters
队列消息|queue messages
消费者|consumer
消息数|messages
消息内容|message content
未消费消息|unconsumed messages
重建队列|recreate queue
按新参数|with new parameters
原地修改|modify in place
将删除|will delete
需要确认|requires confirmation
确认继续|confirm to continue
条构建记录| build records
个仓库| repositories
台 · 运行 | VMs · running 
 台| VMs
测试中...|Testing...
已提交创建 |Creation submitted: 
，正在后台构建|, building in background
已提交删除 |Deletion submitted: 
的端口| port 
的网关端口| gateway port 
状态为| status 
已禁用|disabled
未发现|not found
绑定到| bound to 
尚未绑定实例端口| is not bound to an instance port
未发现路由接口| no router interface found
实例可能无法访问外部网络| the instance may not reach the external network
可能未接入网络| may not be attached to a network
端口流量可能中断| port traffic may be interrupted
网络拓扑|Network Topology
运行实例|Running Instances
拓扑链路|Topology Links
发现端口|Discovered ports
活跃链路|Active links
实例接收速率|Instance RX Rate
实例发送速率|Instance TX Rate
更新于|Updated at
采样接口|Sampled Interfaces
拓扑端口|Topology Ports
更新时间|Updated At
采样|Sampling
接口|interfaces
外部|external
租户|tenant
累计|total
条|links
项异常|issues
网关|Gateway
路由接口|router interface
浮动 IP|floating IP
实例端口|instance port
路由网关|router gateway
链路|link
节点|node
无子网|no subnet
无 IP|no IP
分布式路由|distributed router
未配置外部网关|no external gateway configured
继续刷新|Resume Refresh
暂停刷新|Pause Refresh
平均 CPU · 内存|Avg CPU · Memory
平均 CPU|Avg CPU
正常|healthy
在线|online
离线|offline
停用|disabled
检测 |Checked 
绑定项目|Bound projects
平台默认主机|default platform host
自动归入|included in
等待采样器写入|waiting for sampler to write
外部接入主机|external hosts
外部接入服务|external services
平台自身|platform
外部主机|external host
外部服务|external service
""".strip()

CHARS_TEXT = """
的| 
了| 
和| and 
与| and 
或| or 
及| and 
在| in 
从| from 
到| to 
为| to 
是| is 
不| not 
可| can 
已| 
未| not 
将| will 
请| Please 
如| e.g. 
把| 
按| by 
该| this 
此| this 
其| its 
它| it 
我| my 
你| you 
们| s 
吗| ? 
呢| ? 
吧| 
着| 
过| 
很| very 
最| most 
更| more 
再| again 
也| also 
都| all 
只| only 
就| then 
而| and 
但| but 
因| because 
所| so 
如| e.g. 
并| and 
或| or 
以| with 
对| for 
关| about 
通| via 
用| use 
于| for 
可| can 
应| should 
需| need 
必| must 
可| may 
已| 
正| 
之| of 
后| after 
前| before 
其| its 
中| in 
同| also 
另| also 
例| e.g. 
等| etc. 
个| 
项| 
条| 
台| 
次| 
位| 
秒| s 
分| min 
时| h 
天| d 
层| Layer 
上| up 
下| down 
左| left 
右| right 
大| large 
小| small 
多| multi 
少| less 
无| no 
有| has 
好| OK 
新| new 
旧| old 
高| high 
低| low 
长| long 
短| short 
快| fast 
慢| slow 
真| true 
假| false 
空| empty 
满| full 
开| on 
关| off 
是| yes 
否| no 
，|, 
。|. 
；|; 
：|: 
？|? 
！|! 
「|" 
」|" 
（|( 
）|) 
【|[ 
】|] 
、|, 
·| · 
…|... 
—| - 
～|~ 
""".strip()


def parse(block: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '|' not in line:
            continue
        zh, en = line.split('|', 1)
        zh = zh.strip()
        en = en.strip()
        if zh and en:
            out[zh] = en
    return out


def main() -> int:
    exact = parse(EXACT_TEXT)
    phrases = parse(PHRASES_TEXT)
    chars = parse(CHARS_TEXT)
    payload = {
        "exact": exact,
        "phrases": phrases,
        "chars": chars,
        "phrase_keys": sorted(phrases, key=len, reverse=True),
    }
    out = ROOT / "platform" / "frontend" / "src" / "i18n" / "zh-en.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"dictionary written: {out}")
    print(f"  exact={len(exact)} phrases={len(phrases)} chars={len(chars)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
