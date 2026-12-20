import { createRouter, createWebHashHistory } from 'vue-router';
import { auth } from './api';
import { setRawTitle } from './i18n';

import OverviewView from './views/OverviewView.vue';
import AuditView from './views/AuditView.vue';
import IaasServersView from './views/IaasServersView.vue';
import IaasHostsView from './views/IaasHostsView.vue';
import IaasResourcesView from './views/IaasResourcesView.vue';
import IaasTopologyView from './views/IaasTopologyView.vue';
import PaasNodesView from './views/PaasNodesView.vue';
import PaasWorkloadsView from './views/PaasWorkloadsView.vue';
import PaasEventsView from './views/PaasEventsView.vue';
import SaasDatabaseView from './views/SaasDatabaseView.vue';
import SaasMiddlewareView from './views/SaasMiddlewareView.vue';
import MonitorView from './views/MonitorView.vue';
import AlertsView from './views/AlertsView.vue';
import PipelinesView from './views/PipelinesView.vue';
import UpgradesView from './views/UpgradesView.vue';
import LoginView from './views/LoginView.vue';
import SettingsView from './views/SettingsView.vue';
import WorkbenchView from './views/WorkbenchView.vue';
import ApplicationsView from './views/ApplicationsView.vue';
import WorkspacesView from './views/WorkspacesView.vue';
import AppStoreView from './views/AppStoreView.vue';
import ClustersView from './views/ClustersView.vue';
import DevopsView from './views/DevopsView.vue';
import AccessView from './views/AccessView.vue';
import LogsView from './views/LogsView.vue';
import NotificationsView from './views/NotificationsView.vue';
import ConfigCenterView from './views/ConfigCenterView.vue';

export const routes = [
  { path: '/login', name: 'login', component: LoginView, meta: { title: '登录', public: true } },
  { path: '/', redirect: '/workbench' },
  { path: '/workbench', name: 'workbench', component: WorkbenchView, meta: { title: '工作台', sub: '企业级云管门户 · 全局概览与快捷入口', group: '总览', icon: '◈' } },
  { path: '/overview', name: 'overview', component: OverviewView, meta: { title: '资源总览', sub: 'I / P / S 三层资源全局视图', group: '总览', icon: '▧' } },
  { path: '/iaas/servers', name: 'iaas-servers', component: IaasServersView, meta: { title: '虚拟机', sub: 'OpenStack 实例管理', group: 'I 层 · 基础设施', icon: '▣' } },
  { path: '/iaas/hosts', name: 'iaas-hosts', component: IaasHostsView, meta: { title: '物理主机', sub: '多主机纳管 · Agent 配置 · 批量导入 · 主机运行监控', group: 'I 层 · 基础设施', icon: '▥' } },
  { path: '/iaas/resources', name: 'iaas-resources', component: IaasResourcesView, meta: { title: '网络与镜像', sub: '镜像 / 网络 / 子网 / 浮动 IP / 路由 / 配额', group: 'I 层 · 基础设施', icon: '⬡' } },
  { path: '/iaas/topology', name: 'iaas-topology', component: IaasTopologyView, meta: { title: '网络拓扑', sub: 'OpenStack 网络拓扑自动发现与实时流量监控', group: 'I 层 · 基础设施', icon: '◈' } },
  { path: '/paas/nodes', name: 'paas-nodes', component: PaasNodesView, meta: { title: '集群节点', sub: 'Kubernetes 节点与命名空间', group: 'P 层 · 容器平台', icon: '⬢' } },
  { path: '/paas/workloads', name: 'paas-workloads', component: PaasWorkloadsView, meta: { title: '工作负载', sub: 'Deployment / StatefulSet / Pod / Service 管理', group: 'P 层 · 容器平台', icon: '▤' } },
  { path: '/paas/events', name: 'paas-events', component: PaasEventsView, meta: { title: '集群事件', sub: 'Kubernetes Events', group: 'P 层 · 容器平台', icon: '⚑' } },
  { path: '/applications', name: 'applications', component: ApplicationsView, meta: { title: '应用管理', sub: '应用视角统一管理 Deployment / StatefulSet / 版本 / 流水线', group: 'P 层 · 容器平台', icon: '▤' } },
  { path: '/saas/database', name: 'saas-database', component: SaasDatabaseView, meta: { title: '数据库管理', sub: 'MariaDB 监控 / 数据查询 / 变量配置 / 日志 / 备份', group: 'S 层 · 服务与中间件', icon: '⛁' } },
  { path: '/saas/middleware', name: 'saas-middleware', component: SaasMiddlewareView, meta: { title: '中间件管理', sub: 'RabbitMQ 消息 / Memcached 键值 / Open vSwitch 流表 / 系统服务', group: 'S 层 · 服务与中间件', icon: '⚙' } },
  { path: '/services', redirect: { path: '/appstore', query: { tab: 'services' } } },
  { path: '/workspaces', name: 'workspaces', component: WorkspacesView, meta: { title: '项目空间', sub: '工作空间 / 项目 / 成员角色 / 资源配额（多租户）', group: '服务目录', icon: '⌂' } },
  { path: '/appstore', name: 'appstore', component: AppStoreView, meta: { title: '应用商店', sub: 'Helm 仓库 / 应用模板 / 应用实例发布 / 服务订阅与中间件', group: '服务目录', icon: '▦' } },
  { path: '/clusters', name: 'clusters', component: ClustersView, meta: { title: '多集群纳管', sub: '集群登记 / 连接测试 / 节点与命名空间视图', group: 'P 层 · 容器平台', icon: '⬢' } },
  { path: '/monitor', name: 'monitor', component: MonitorView, meta: { title: '性能监控', sub: 'I / P / S 三层监控 · Prometheus 指标趋势 · 抓取目标与告警规则', group: '监控与告警', icon: '∿' } },
  { path: '/alerts', name: 'alerts', component: AlertsView, meta: { title: '告警管理', sub: 'Alertmanager 告警 / 静默 / 规则 / 历史', group: '监控与告警', icon: '⚠' } },
  { path: '/logs', name: 'logs', component: LogsView, meta: { title: '日志中心', sub: '容器 / 审计 / 数据库 / 告警日志统一检索', group: '监控与告警', icon: '☰' } },
  { path: '/notifications', name: 'notifications', component: NotificationsView, meta: { title: '通知管理', sub: 'Webhook / 邮件渠道、通知规则、告警联动', group: '监控与告警', icon: '✉' } },
  { path: '/devops', name: 'devops', component: DevopsView, meta: { title: 'DevOps 流水线', sub: 'SCM 仓库 / CI 构建 / 构建日志 / 联动部署', group: '流水线', icon: '⚒' } },
  { path: '/pipelines', name: 'pipelines', component: PipelinesView, meta: { title: '部署流水线', sub: '通用流水线（Deployment / StatefulSet / 部署包 / 自定义步骤）', group: '流水线', icon: '⇪' } },
  { path: '/upgrades', name: 'upgrades', component: UpgradesView, meta: { title: '升级流水线', sub: '应用版本升级、历史与回滚', group: '流水线', icon: '⇧' } },
  { path: '/config-center', name: 'config-center', component: ConfigCenterView, meta: { title: '配置中心', sub: '平台设置 / 环境模板 / 配置字典 / 导入导出（可移植）', group: '系统', icon: '⚙' } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '系统配置', sub: '组件连接 / 监控指标 / 告警规则 / 数据存储', group: '系统', icon: '☸' } },
  { path: '/audit', name: 'audit', component: AuditView, meta: { title: '审计日志', sub: '平台操作记录', group: '系统', icon: '☰' } },
  { path: '/access', name: 'access', component: AccessView, meta: { title: '用户与角色', sub: '用户管理 / 角色定义 / 权限绑定（RBAC）', group: '系统', icon: '☺' } },
  { path: '/:pathMatch(.*)*', redirect: '/overview' },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
});

router.beforeEach((to) => {
  if (!to.meta.public && !auth.token) return '/login';
  if (to.path === '/login' && auth.token) return '/overview';
  return true;
});

router.afterEach((to) => {
  const t = to.meta.title ? to.meta.title + ' · CloudOps 云管平台' : 'CloudOps 云管平台';
  setRawTitle(t);
});

export default router;
