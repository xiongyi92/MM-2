<script setup>
import { computed, ref } from 'vue';
import { useRouter } from 'vue-router';
import { api, toast } from '../api';
import { esc, fmtTime } from '../utils';
import { useAutoRefresh } from '../composables/useAutoRefresh';

const router = useRouter();
const data = ref(null);
const loading = ref(true);
const err = ref('');

async function load() {
  try {
    const [ov, apps, runs, alerts] = await Promise.all([
      api('/api/overview'), api('/api/applications/stats'),
      api('/api/pipelines/runs?limit=5'), api('/api/alerts'),
    ]);
    const audit = await api('/api/audit?limit=6');
    data.value = { ov, apps, runs, alerts: (alerts.alerts || []).filter(a => !a.silenced && !a.inhibited && (a.state || 'active') === 'active'), audit };
    err.value = '';
  } catch (e) { err.value = e.message || String(e); }
  finally { loading.value = false; }
}
useAutoRefresh(load, 30000);

const user = computed(() => data.value ? (data.value.ov && data.value.ov._user) || 'admin' : 'admin');
const kpis = computed(() => {
  if (!data.value) return [];
  const { ov, apps } = data.value;
  const ia = ov.iaas || {}, k8 = ov.k8s || {}, sa = ov.saas || {}, mo = ov.monitor || {};
  return [
    { label: '云主机', value: `${ia.servers_active || 0}/${ia.servers_total || 0}`, sub: '运行中 / 总计', icon: '▣', to: '/iaas/servers', color: '#60a5fa' },
    { label: 'K8s 节点', value: `${k8.nodes_ready || 0}/${k8.nodes || 0}`, sub: `Pod ${k8.pods_running || 0}/${k8.pods || 0}`, icon: '⬢', to: '/paas/nodes', color: '#22d3ee' },
    { label: '应用', value: apps.total || 0, sub: `运行 ${apps.running || 0}`, icon: '▤', to: '/applications', color: '#a78bfa' },
    { label: '服务订阅', value: (ov.services && ov.services.length) || '-', sub: '数据库 / 中间件', icon: '▦', to: '/appstore?tab=services', color: '#34d399' },
    { label: '活跃告警', value: data.value.alerts.length, sub: `抓取目标 ${mo.targets_up || 0}/${mo.targets || 0} UP`, icon: '⚠', to: '/alerts', color: data.value.alerts.length ? '#f87171' : '#4ade80' },
  ];
});

const shortcuts = [
  { label: '部署应用', sub: '新建流水线', icon: '⇪', to: '/pipelines', color: '#3b82f6' },
  { label: '创建虚拟机', sub: 'OpenStack', icon: '▣', to: '/iaas/servers', color: '#0ea5e9' },
  { label: '物理主机', sub: '多主机监控与导入', icon: '▥', to: '/iaas/hosts', color: '#14b8a6' },
  { label: '服务订阅', sub: '数据库/中间件', icon: '▦', to: '/appstore?tab=services', color: '#8b5cf6' },
  { label: '项目空间', sub: '多租户管理', icon: '⌂', to: '/workspaces', color: '#10b981' },
  { label: '日志检索', sub: '统一日志中心', icon: '☰', to: '/logs', color: '#f59e0b' },
  { label: '通知配置', sub: '渠道与规则', icon: '✉', to: '/notifications', color: '#ec4899' },
  { label: '用户角色', sub: '访问控制', icon: '☺', to: '/access', color: '#6366f1' },
  { label: '系统配置', sub: '平台偏好', icon: '⚙', to: '/settings', color: '#64748b' },
];

const favoritesKey = 'cloudops_favorites';
const favorites = ref(JSON.parse(localStorage.getItem(favoritesKey) || '[]'));
function toggleFav(to) {
  const i = favorites.value.indexOf(to);
  if (i >= 0) favorites.value.splice(i, 1); else favorites.value.push(to);
  localStorage.setItem(favoritesKey, JSON.stringify(favorites.value));
  toast(i >= 0 ? '已取消收藏' : '已加入收藏', 'ok');
}
const favItems = computed(() => favorites.value.map(to => shortcuts.find(s => s.to === to)).filter(Boolean));

function runBadge(s) {
  const m = { success: 'ok', running: 'info', failed: 'err', pending: 'muted' };
  return `<span class="badge badge-${m[s] || 'muted'}">${esc(s || '-')}</span>`;
}
const runCols = [
  { title: '流水线', html: r => `<b>${esc(r.pipeline_name)}</b>` },
  { title: '应用', html: r => `<span class="mono">${esc(r.namespace)}/${esc(r.app)}</span>` },
  { title: '状态', html: r => runBadge(r.status) },
  { title: '时间', html: r => `<span class="muted small">${esc(fmtTime(r.started_at))}</span>` },
];
const auditCols = [
  { title: '时间', html: a => `<span class="muted small nowrap">${esc((a.ts || '').slice(5, 16))}</span>` },
  { title: '操作', html: a => `<b>${esc(a.action)}</b> <span class="muted small">${esc(a.target || '')}</span>` },
  { title: '用户', html: a => `<span class="badge badge-info">${esc(a.user)}</span>` },
];
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <div v-else-if="err" class="banner banner-err">加载失败：{{ err }}</div>
  <template v-else>
    <div class="workbench-hero">
      <div>
        <div class="hero-title">工作台</div>
        <div class="hero-sub">欢迎回来，{{ user }} · 云管平台全局概览与快捷入口</div>
      </div>
      <div class="hero-time">{{ new Date().toLocaleString('zh-CN', { hour12: false }) }}</div>
    </div>

    <div class="grid grid-5" style="margin-bottom:16px">
      <router-link v-for="k in kpis" :key="k.label" :to="k.to" class="card kpi kpi-link">
        <div class="kpi-top"><span class="kpi-label">{{ k.label }}</span><span class="kpi-ico" :style="{ background: k.color + '22', color: k.color }">{{ k.icon }}</span></div>
        <div class="kpi-value" :style="{ color: k.color }">{{ k.value }}</div>
        <div class="kpi-sub"><span>{{ k.sub }}</span></div>
      </router-link>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>快捷入口</div><span class="card-hint">点击 ☆ 收藏到常用</span></div>
      <div class="card-body">
        <div class="shortcut-grid">
          <div v-for="s in shortcuts" :key="s.to" class="shortcut-item" @click="router.push(s.to)">
            <span class="shortcut-ico" :style="{ background: s.color + '1f', color: s.color }">{{ s.icon }}</span>
            <span class="shortcut-label"><b>{{ s.label }}</b><span class="muted small">{{ s.sub }}</span></span>
            <button class="fav-btn" :class="{ on: favorites.includes(s.to) }" :title="favorites.includes(s.to) ? '取消收藏' : '收藏'" @click.stop="toggleFav(s.to)">{{ favorites.includes(s.to) ? '★' : '☆' }}</button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="favItems.length" class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#fbbf24,#f59e0b)"></span>我的常用</div></div>
      <div class="card-body">
        <div class="shortcut-grid">
          <div v-for="s in favItems" :key="s.to" class="shortcut-item" @click="router.push(s.to)">
            <span class="shortcut-ico" :style="{ background: s.color + '1f', color: s.color }">{{ s.icon }}</span>
            <span class="shortcut-label"><b>{{ s.label }}</b><span class="muted small">{{ s.sub }}</span></span>
          </div>
        </div>
      </div>
    </div>

    <div class="grid grid-2-1">
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>待我关注 · 活跃告警</div><router-link class="btn btn-ghost btn-sm" to="/alerts">全部 →</router-link></div>
        <div class="card-body" style="max-height:260px;overflow-y:auto">
          <div v-if="data.alerts.length" v-for="(a, i) in data.alerts" :key="i" class="alert-item">
            <span class="sev" :class="'sev-' + (a.severity === 'critical' ? 'err' : 'warn')"></span>
            <div style="flex:1;min-width:0"><div class="a-name">{{ a.alertname }}</div><div class="a-meta">{{ a.instance || '' }} {{ a.summary ? '· ' + a.summary : '' }}</div></div>
            <span class="a-time">{{ fmtTime(a.startsAt) }}</span>
          </div>
          <div v-else class="empty"><span class="empty-ico">✓</span>暂无活跃告警</div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#a78bfa,#6366f1)"></span>最近操作</div><router-link class="btn btn-ghost btn-sm" to="/audit">审计日志 →</router-link></div>
        <div class="card-body" style="max-height:260px;overflow-y:auto">
          <div v-for="(a, i) in data.audit" :key="i" class="audit-mini"><span class="dot"></span><b>{{ a.action }}</b> <span class="muted small">{{ a.target }}</span></div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>最近流水线运行</div><router-link class="btn btn-ghost btn-sm" to="/pipelines">流水线 →</router-link></div>
      <div class="card-body no-pad">
        <div v-if="data.runs.length" class="table-wrap"><table class="tbl"><thead><tr><th v-for="c in runCols" :key="c.title">{{ c.title }}</th></tr></thead><tbody><tr v-for="(r, i) in data.runs" :key="i"><td v-for="(c, j) in runCols" :key="j"><span v-html="c.html(r)"></span></td></tr></tbody></table></div>
        <div v-else class="empty">暂无流水线运行记录</div>
      </div>
    </div>
  </template>
</template>
