<script setup>
import { computed, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtNum, fmtTime, fmtUptime, badge, podBadge, progressHtml, serverBadge } from '../utils';
import LineChart from '../components/LineChart.vue';
import DataTable from '../components/DataTable.vue';
import Gauge from '../components/Gauge.vue';

const router = useRouter();
const tab = ref('iaas'); // iaas | paas | saas | prom
const range = ref('1h');
const loading = ref(true);
const refreshing = ref(false);

/* ---------------- I / P / S 三层监控 ---------------- */
const layers = ref({ iaas: {}, paas: {}, saas: {}, trend: {}, generated_at: '' });
const layersLoaded = ref(false);
const layerErr = ref('');

/* ---------------- Prometheus 趋势 / 目标 / 规则 ---------------- */
const series = ref({});
const step = ref('');
const metrics = ref([]);
const errors = ref({});
const custom = ref(false);
const targets = ref([]);
const rules = ref([]);
const promLoaded = ref(false);
const staticErr = ref('');

async function loadLayers() {
  try {
    const d = await api('/api/monitor/layers?range=' + range.value);
    layers.value = Object.assign({ iaas: {}, paas: {}, saas: {}, trend: {}, generated_at: '' }, d || {});
    layersLoaded.value = true;
    layerErr.value = '';
  } catch (e) {
    layerErr.value = e.message || String(e);
    toast('三层监控加载失败：' + layerErr.value, 'err');
  }
}

async function loadTrend() {
  try {
    const d = await api('/api/monitor/trend?range=' + range.value);
    series.value = d.series || {};
    step.value = d.step || '';
    metrics.value = d.metrics || [];
    errors.value = d.errors || {};
    custom.value = !!d.custom;
  } catch (e) {
    toast('监控趋势加载失败：' + e.message, 'err');
  }
}

async function loadStatic() {
  try {
    const [t, r] = await Promise.all([api('/api/monitor/targets'), api('/api/monitor/rules')]);
    targets.value = t;
    rules.value = r;
    staticErr.value = '';
  } catch (e) {
    staticErr.value = e.message || String(e);
  }
}

async function ensureProm(force = false) {
  if (promLoaded.value && !force) return;
  await Promise.all([loadTrend(), loadStatic()]);
  promLoaded.value = true;
}

async function load() {
  await loadLayers();
  if (tab.value === 'prom') await ensureProm(true);
  loading.value = false;
}
useAutoRefresh(load, 30000);

watch(tab, (t) => {
  if (t === 'prom') ensureProm(false);
});

async function manualRefresh() {
  if (refreshing.value) return;
  refreshing.value = true;
  try {
    await loadLayers();
    if (tab.value === 'prom') await ensureProm(true);
    else if (promLoaded.value) await loadTrend();
  } finally {
    refreshing.value = false;
  }
}

function onRangeChange() {
  loadLayers();
  if (promLoaded.value) loadTrend();
}

/* ---------------- 三层数据视图 ---------------- */
const ia = computed(() => layers.value.iaas || {});
const iaSum = computed(() => ia.value.summary || {});
const iaCounts = computed(() => ia.value.counts || {});
const iaHost = computed(() => ia.value.host || {});
const iaHosts = computed(() => ia.value.hosts || []);
const iaHostSum = computed(() => ia.value.host_summary || {});
const iaMultiHosts = computed(() => iaHosts.value.length > 0);
const hostDiskRoot = computed(() => (iaHost.value.disk && iaHost.value.disk['/']) || {});
const hostDiskData = computed(() => (iaHost.value.disk && iaHost.value.disk['/data']) || {});

const HOST_ROLE_NAMES = {
  general: '通用主机', 'openstack-control': '控制节点', 'openstack-compute': '计算节点',
  'k8s-node': 'K8s 节点', database: '数据库节点', middleware: '中间件节点',
  storage: '存储节点', network: '网络节点',
};
function hostRoleName(k) { return HOST_ROLE_NAMES[k] || k || '通用主机'; }

const pa = computed(() => layers.value.paas || {});
const paSum = computed(() => pa.value.summary || {});

const sa = computed(() => layers.value.saas || {});
const md = computed(() => sa.value.mariadb || {});
const mc = computed(() => sa.value.memcached || {});
const rmq = computed(() => sa.value.rabbitmq || {});
const sd = computed(() => sa.value.systemd || {});
const subs = computed(() => sa.value.subscriptions || {});
const ovs = computed(() => sa.value.ovs || {});
const trend = computed(() => layers.value.trend || {});

const iaTrendCards = computed(() => {
  const trends = layers.value.host_trends || {};
  const nameMap = {};
  for (const h of iaHosts.value) nameMap[String(h.id)] = h.name || h.hostname || ('主机 #' + h.id);
  const cards = [];
  for (const [hid, t] of Object.entries(trends)) {
    const lines = [
      { name: 'CPU %', color: '#22d3ee', points: (t && t.cpu) || [] },
      { name: '内存 %', color: '#f59e0b', points: (t && t.mem) || [] },
      { name: '根分区 %', color: '#a78bfa', points: (t && t.disk) || [] },
    ];
    if (!lines.some(l => l.points.length)) continue;
    cards.push({
      key: 'host-' + hid,
      title: `${nameMap[hid] || ('主机 #' + hid)} 资源趋势`,
      hint: 'CPU / 内存 / 根分区', pct: true, unit: '', lines,
    });
  }
  if (cards.length) return cards;
  const t = trend.value;
  const lines = [
    { name: 'CPU %', color: '#22d3ee', points: t.host_cpu || [] },
    { name: '内存 %', color: '#f59e0b', points: t.host_mem || [] },
    { name: '根分区 %', color: '#a78bfa', points: t.host_disk_root || [] },
  ];
  if (!lines.some(l => l.points.length)) return [];
  return [{ key: 'host', title: '物理主机资源使用率趋势', hint: 'CPU / 内存 / 根分区', pct: true, unit: '', lines }];
});

const saTrendCards = computed(() => {
  const t = trend.value;
  const defs = [
    { key: 'db_conn', title: 'MariaDB 连接数', lines: [{ name: '连接数', color: '#22d3ee', points: t.mariadb_conn || [] }], pct: false, unit: '' },
    { key: 'db_qps', title: 'MariaDB QPS', lines: [{ name: 'QPS', color: '#34d399', points: t.mariadb_qps || [] }], pct: false, unit: '' },
    { key: 'db_bp', title: 'MariaDB 缓冲池使用率', lines: [{ name: '缓冲池 %', color: '#a78bfa', points: t.mariadb_bp || [] }], pct: true, unit: '' },
    { key: 'rmq_msg', title: 'RabbitMQ 队列 / 消息', lines: [{ name: '消息数', color: '#f59e0b', points: t.rmq_messages || [] }, { name: '队列数', color: '#60a5fa', points: t.rmq_queues || [] }], pct: false, unit: '' },
    { key: 'mc_hit', title: 'Memcached 命中率', lines: [{ name: '命中率 %', color: '#34d399', points: t.mc_hit_rate || [] }], pct: true, unit: '' },
    { key: 'mc_usage', title: 'Memcached 内存使用率', lines: [{ name: '使用率 %', color: '#f472b6', points: t.mc_usage || [] }], pct: true, unit: '' },
  ];
  return defs.filter(c => c.lines.some(l => l.points.length));
});

const iaServerCols = [
  { title: '虚拟机', html: s => `<b>${esc(s.name)}</b><div class="dim small mono">${esc((s.id || '').slice(0, 8))}</div>` },
  { title: '项目', html: s => `<span class="chip">${esc(s.project || '-')}</span>` },
  { title: '状态', html: s => serverBadge(s.status) },
  { title: '规格', html: s => `<span class="small">${esc((s.flavor || {}).vcpus || 0)} vCPU · ${esc((s.flavor || {}).ram || 0)} MB · ${esc((s.flavor || {}).disk || 0)} GB</span>` },
  { title: 'IP', html: s => `<span class="mono small">${esc((s.ips || []).map(i => i.addr).join(', ') || '-')}</span>` },
  { title: '宿主机', html: s => `<span class="mono small">${esc(s.host || '-')}</span>` },
  { title: '创建时间', html: s => `<span class="small muted nowrap">${esc(fmtTime(s.created))}</span>` },
];

const iaHostCols = [
  {
    title: '主机',
    html: h => `<b>${esc(h.name || h.hostname)}</b><div class="dim small mono">${esc(h.address || h.agent_url || '')}</div>`,
  },
  {
    title: '状态',
    html: h => !h.enabled ? badge('已停用', 'muted') : (h.online ? badge('在线', 'ok') : badge('离线', 'err')),
  },
  { title: '角色', html: h => `<span class="small">${esc(hostRoleName(h.role))}</span>` },
  {
    title: 'CPU',
    html: h => (h.enabled && h.online)
      ? `<div class="prog-cell">${progressHtml(h.cpu_percent)}<span>${esc(h.cpu_percent)}%</span></div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '内存',
    html: h => (h.enabled && h.online)
      ? `<div class="prog-cell">${progressHtml(h.mem_percent)}<span>${esc(h.mem_percent)}%</span></div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '根分区',
    html: h => (h.enabled && h.online)
      ? `<div class="prog-cell">${progressHtml(h.disk_root_percent)}<span>${esc(h.disk_root_percent)}%</span></div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '负载 / 核数',
    html: h => (h.enabled && h.online)
      ? `<span class="mono small">${esc(Number(h.load1 || 0).toFixed(2))} / ${esc(h.cpu_count || '-')} 核</span>`
      : '<span class="dim">-</span>',
  },
  {
    title: '系统 / 运行时间',
    html: h => (h.enabled && h.online)
      ? `<span class="small">${esc(h.os || '-')}</span><div class="dim small">${esc(fmtUptime(h.uptime_seconds || 0))}</div>`
      : `<span class="dim small">${esc(h.enabled ? (h.error || '不可达') : '已停用')}</span>`,
  },
];

const pNodeCols = [
  { title: '节点', html: n => `<b>${esc(n.name)}</b><div class="dim small mono">${esc(n.ip || '')} ${esc(n.version || '')}</div>` },
  { title: '状态', html: n => (n.ready ? badge('Ready', 'ok') : badge('NotReady', 'err')) },
  { title: '角色', html: n => (n.roles || []).map(r => `<span class="tag-role">${esc(r)}</span>`).join(' ') },
  { title: 'CPU 使用', html: n => `<div class="prog-cell">${progressHtml(n.cpu_pct)}<span>${esc(n.cpu_pct)}%</span></div>` },
  { title: '内存使用', html: n => `<div class="prog-cell">${progressHtml(n.mem_pct)}<span>${esc(n.mem_pct)}%</span></div>` },
  { title: '容量 (CPU / Mem)', html: n => `<span class="small mono">${esc(n.cpu_capacity || '-')} 核 / ${esc(n.mem_capacity || '-')}</span>` },
];

const pPodCols = [
  { title: 'Pod', html: p => `<b>${esc(p.name)}</b>` },
  { title: '命名空间', html: p => `<span class="badge badge-muted">${esc(p.namespace)}</span>` },
  { title: '节点', html: p => `<span class="small mono">${esc(p.node || '-')}</span>` },
  { title: '状态', html: p => podBadge(p.status) },
  { title: '重启', html: p => `<span class="small">${esc(p.restarts)}</span>` },
  { title: 'CPU', html: p => `<span class="mono small">${esc(fmtNum(p.cpu, 3))}</span>` },
  { title: '内存', html: p => `<span class="mono small">${esc(fmtBytes(p.mem))}</span>` },
];

const pAbnormalCols = [
  { title: 'Pod', html: p => `<b class="small">${esc(p.name)}</b><div class="dim small mono">${esc(p.namespace)}${p.node ? ' · ' + esc(p.node) : ''}</div>` },
  { title: '状态', html: p => podBadge(p.status) },
  { title: '重启', html: p => `<span class="small">${esc(p.restarts)}</span>` },
  { title: 'CPU', html: p => `<span class="mono small">${esc(fmtNum(p.cpu, 3))}</span>` },
  { title: '内存', html: p => `<span class="mono small">${esc(fmtBytes(p.mem))}</span>` },
];

const pDepCols = [
  { title: 'Deployment', html: d => `<b>${esc(d.name)}</b>` },
  { title: '命名空间', html: d => `<span class="badge badge-muted">${esc(d.namespace)}</span>` },
  { title: '副本', html: d => `<span class="small">${esc(d.ready)} / ${esc(d.replicas)} Ready</span>` },
];

const pEventCols = [
  { title: '类型', html: e => (e.type === 'Warning' ? badge('Warning', 'warn') : badge(e.type || '-', 'err')) },
  { title: '原因', html: e => `<b class="small">${esc(e.reason)}</b>` },
  { title: '对象', html: e => `<span class="mono small">${esc(e.object)}</span>` },
  { title: '消息', html: e => `<span class="small">${esc((e.message || '').slice(0, 120))}</span>` },
  { title: '次数', html: e => `<span class="small">${esc(e.count)}</span>` },
  { title: '时间', html: e => `<span class="small muted nowrap">${esc(fmtTime(e.time))}</span>` },
];

const svcCols = [
  { title: '服务', html: s => `<b class="small">${esc(s.name)}</b>` },
  { title: '说明', html: s => `<span class="small muted">${esc(s.desc || '-')}</span>` },
  { title: '状态', html: s => (s.state === 'active' ? badge('active', 'ok') : badge(s.state || 'inactive', 'err')) },
  { title: 'PID', html: s => `<span class="mono small">${esc(s.pid || '-')}</span>` },
  { title: '启动时间', html: s => `<span class="small muted">${esc(s.since || '-')}</span>` },
];

/* ---------------- Prometheus 趋势 ---------------- */
function isNet(m) { return /^net_(rx|tx)$/.test(m.key); }
const netMerged = computed(() => {
  const keys = metrics.value.map(m => m.key);
  return keys.includes('net_rx') && keys.includes('net_tx');
});
const cards = computed(() => {
  const out = [];
  let netDone = false;
  for (const m of metrics.value) {
    if (isNet(m)) {
      if (netMerged.value) {
        if (netDone) continue;
        netDone = true;
        const rx = metrics.value.find(x => x.key === 'net_rx');
        const tx = metrics.value.find(x => x.key === 'net_tx');
        out.push({
          key: 'net', title: '网络吞吐', hint: 'rx / tx · Mbps', pct: false, unit: rx.unit || tx.unit || ' Mbps',
          lines: [
            { name: '接收', color: rx.color || '#34d399', points: series.value.net_rx || [] },
            { name: '发送', color: tx.color || '#f472b6', points: series.value.net_tx || [] },
          ],
          cols: [rx.key, tx.key],
        });
      } else {
        out.push(singleCard(m));
      }
      continue;
    }
    out.push(singleCard(m));
  }
  return out;
});
function singleCard(m) {
  return {
    key: m.key, title: m.title, hint: m.hint || m.key, pct: !!m.pct, unit: m.unit || '',
    lines: [{ name: m.title, color: m.color || '#22d3ee', points: series.value[m.key] || [] }],
    cols: [m.key],
  };
}
function cardError(c) {
  const errs = c.cols.map(k => errors.value[k]).filter(Boolean);
  return errs.length ? errs.join('；') : '';
}

const summary = computed(() => {
  const s = series.value || {};
  const cnt = metrics.value.filter(m => (s[m.key] || []).length).length;
  return `${metrics.value.length} 个指标中 ${cnt} 个有数据 · step ${step.value}${custom.value ? ' · 已自定义' : ''}`;
});
const targetSummary = computed(() => `${targets.value.filter(t => t.health === 'up').length} / ${targets.value.length} UP`);
const ruleSummary = computed(() => `${rules.value.length} 条规则 · 告警中 ${rules.value.filter(r => r.state === 'firing').length}`);

const targetCols = [
  { title: 'Job', html: t => `<b class="small">${esc(t.job)}</b>` },
  { title: '目标', html: t => `<span class="mono small">${esc(t.instance)}</span>` },
  { title: '状态', html: t => (t.health === 'up' ? badge('UP', 'ok') : badge(t.health || 'down', 'err')) },
  { title: '最近抓取', html: t => `<span class="small muted nowrap">${esc(fmtTime(t.lastScrape))}</span>` },
];
const ruleCols = [
  { title: '规则名称', html: r => `<b class="small">${esc(r.name)}</b><div class="dim small">${esc(r.group)}</div>` },
  { title: '级别', html: r => badge(r.severity || '-', r.severity === 'critical' ? 'err' : (r.severity === 'warning' ? 'warn' : 'info')) },
  { title: '状态', html: r => badge(r.state, r.state === 'firing' ? 'err' : (r.state === 'pending' ? 'warn' : 'muted')) },
  { title: '持续', html: r => `<span class="small muted">${esc(r.duration)}s</span>` },
];

function goConfig() {
  router.push({ path: '/settings', query: { tab: 'metrics' } });
}
</script>

<template>
  <div class="mon-tabs">
    <button :class="['tab', { active: tab === 'iaas' }]" @click="tab = 'iaas'">I 层 · 基础设施</button>
    <button :class="['tab', { active: tab === 'paas' }]" @click="tab = 'paas'">P 层 · 容器平台</button>
    <button :class="['tab', { active: tab === 'saas' }]" @click="tab = 'saas'">S 层 · 服务与中间件</button>
    <button :class="['tab', { active: tab === 'prom' }]" @click="tab = 'prom'">Prometheus 指标趋势</button>
  </div>

  <div class="toolbar">
    <label>时间范围</label>
    <select id="mon-range" v-model="range" @change="onRangeChange">
      <option value="1h">最近 1 小时</option>
      <option value="6h">最近 6 小时</option>
      <option value="24h">最近 24 小时</option>
    </select>
    <span class="spacer"></span>
    <span v-if="tab === 'prom'" class="card-hint" id="mon-summary">{{ summary }}</span>
    <span v-else class="card-hint">数据更新：{{ layers.generated_at || '-' }}</span>
    <button class="btn btn-sm" id="btn-mon-refresh" :disabled="refreshing" @click="manualRefresh">{{ refreshing ? '刷新中...' : '↻ 刷新' }}</button>
    <button v-if="tab === 'prom'" class="btn btn-sm" id="btn-mon-config" @click="goConfig">⚙ 配置监控指标</button>
  </div>

  <!-- ==================== I 层 · 基础设施 ==================== -->
  <template v-if="tab === 'iaas'">
    <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载三层监控数据...</div>
    <template v-else>
      <div v-if="layerErr" class="banner banner-err">三层监控加载失败：{{ layerErr }}</div>
      <div v-if="ia.error" class="banner banner-err">I 层 OpenStack 数据获取失败：{{ ia.error }}</div>

      <div class="svc-kpis mon-kpis">
        <div class="kpi"><div class="kpi-ico">▣</div><div><div class="kpi-val">{{ iaSum.servers_total ?? '-' }}</div><div class="kpi-label">虚拟机总数</div></div></div>
        <div class="kpi"><div class="kpi-ico">▶</div><div><div class="kpi-val">{{ iaSum.servers_active ?? '-' }}</div><div class="kpi-label">运行中 (ACTIVE)</div></div></div>
        <div class="kpi"><div class="kpi-ico">■</div><div><div class="kpi-val">{{ iaSum.servers_shutoff ?? '-' }}</div><div class="kpi-label">已关机 (SHUTOFF)</div></div></div>
        <div class="kpi"><div class="kpi-ico">⚠</div><div><div class="kpi-val">{{ iaSum.servers_error ?? '-' }}</div><div class="kpi-label">异常 (ERROR)</div></div></div>
        <div class="kpi"><div class="kpi-ico">⬡</div><div><div class="kpi-val">{{ iaCounts.networks ?? '-' }}</div><div class="kpi-label">网络 / 路由 {{ iaCounts.routers ?? '-' }}</div></div></div>
        <div class="kpi"><div class="kpi-ico">◈</div><div><div class="kpi-val">{{ iaCounts.images ?? '-' }}</div><div class="kpi-label">镜像数量</div></div></div>
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>计算资源池（Hypervisor）</div>
            <span class="card-hint">运行虚拟机 {{ iaSum.running_vms ?? '-' }} 台</span>
          </div>
          <div class="card-body">
            <div class="gauges mon-gauges">
              <Gauge :value="iaSum.cpu_pct || 0" label="vCPU 使用率" :sub="`${iaSum.vcpus_used || 0} / ${iaSum.vcpus || 0} vCPU`" />
              <Gauge :value="iaSum.mem_pct || 0" label="内存使用率" :sub="`${((iaSum.mem_used_mb || 0) / 1024).toFixed(1)} / ${((iaSum.mem_mb || 0) / 1024).toFixed(1)} GB`" />
              <Gauge :value="iaSum.disk_pct || 0" label="磁盘使用率" :sub="`${iaSum.disk_used_gb || 0} / ${iaSum.disk_gb || 0} GB`" />
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>{{ iaMultiHosts ? '物理主机监控' : ('物理主机 ' + (iaHost.hostname || '')) }}</div>
            <span v-if="iaMultiHosts" class="card-hint">在线 {{ iaHostSum.online ?? 0 }} / {{ iaHostSum.total ?? iaHosts.length }} 台 · 停用 {{ iaHostSum.disabled ?? 0 }}</span>
            <span v-else-if="!iaHost.error" class="card-hint">
              {{ iaHost.os || '' }} · {{ iaHost.cpu_count || '-' }} 核 · 负载 {{ iaHost.load ? iaHost.load['1'] : '-' }} · 已运行 {{ fmtUptime(iaHost.uptime_seconds || 0) }}
            </span>
          </div>
          <div class="card-body">
            <template v-if="iaMultiHosts">
              <div class="gauges mon-gauges">
                <Gauge :value="iaHostSum.cpu_avg || 0" label="平均 CPU" :sub="`${iaHostSum.online || 0} 台在线`" />
                <Gauge :value="iaHostSum.mem_avg || 0" label="平均内存" :sub="`离线 ${iaHostSum.offline || 0} 台`" />
                <Gauge :value="iaHostSum.disk_avg || 0" label="平均根分区" :sub="`停用 ${iaHostSum.disabled || 0} 台`" />
              </div>
              <div class="host-mini-list">
                <div v-for="h in iaHosts" :key="h.id" class="host-mini-item">
                  <span class="dot" :class="!h.enabled ? 'dot-muted' : (h.online ? 'dot-ok' : 'dot-err')"></span>
                  <b class="small">{{ h.name }}</b>
                  <span class="dim small mono">{{ h.address || h.agent_url || '-' }}</span>
                  <span class="small" style="margin-left:auto;text-align:right">
                    {{ h.enabled && h.online ? `CPU ${h.cpu_percent}% · 内存 ${h.mem_percent}% · 磁盘 ${h.disk_root_percent}%` : (h.enabled ? (h.error || '离线') : '已停用') }}
                  </span>
                </div>
              </div>
              <div class="host-mini-foot">
                <router-link class="btn-link" to="/iaas/hosts">管理物理主机 / 批量导入 →</router-link>
              </div>
            </template>
            <template v-else>
              <div v-if="iaHost.error" class="banner banner-err mb-0">主机 Agent 不可用：{{ iaHost.error }}</div>
              <div v-else class="gauges mon-gauges">
                <Gauge :value="iaHost.cpu_percent || 0" label="CPU" :sub="`${iaHost.cpu_count || '-'} 核`" />
                <Gauge :value="iaHost.mem ? iaHost.mem.percent : 0" label="内存" :sub="`${fmtBytes(iaHost.mem ? iaHost.mem.used : 0)} / ${fmtBytes(iaHost.mem ? iaHost.mem.total : 0)}`" />
                <Gauge :value="hostDiskRoot.percent || 0" label="根分区 /" :sub="`${fmtBytes(hostDiskRoot.used || 0)} / ${fmtBytes(hostDiskRoot.total || 0)}`" />
                <Gauge :value="hostDiskData.percent || 0" label="数据分区 /data" :sub="`${fmtBytes(hostDiskData.used || 0)} / ${fmtBytes(hostDiskData.total || 0)}`" />
                <Gauge :value="iaHost.swap ? iaHost.swap.percent : 0" label="Swap" :sub="`${fmtBytes(iaHost.swap ? iaHost.swap.used : 0)} / ${fmtBytes(iaHost.swap ? iaHost.swap.total : 0)}`" />
              </div>
            </template>
          </div>
        </div>
      </div>

      <div v-if="iaMultiHosts" class="card" style="margin-top:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>物理主机实时监控</div>
          <router-link class="btn btn-ghost btn-sm" to="/iaas/hosts">查看 / 管理主机 →</router-link>
        </div>
        <div class="card-body no-pad">
          <div v-if="ia.hosts_error" class="banner banner-err" style="margin:12px">获取物理主机列表失败：{{ ia.hosts_error }}</div>
          <DataTable v-else :columns="iaHostCols" :rows="iaHosts" empty="暂无物理主机" />
        </div>
      </div>

      <div v-if="iaTrendCards.length" class="grid grid-2" style="margin-top:16px">
        <div v-for="c in iaTrendCards" :key="c.key" class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>{{ c.title }}</div>
            <span class="card-hint">
              <span v-for="l in c.lines" :key="l.name" style="margin-left:8px"><i class="m-swatch" :style="{ display: 'inline-block', background: l.color, marginRight: '4px' }"></i>{{ l.name }}</span>
            </span>
          </div>
          <div class="card-body"><LineChart :series="c.lines" :pct="c.pct" :height="180" /></div>
        </div>
      </div>
      <div v-else class="card" style="margin-top:16px">
        <div class="card-body"><div class="empty small">暂无主机采样趋势数据（等待采样器写入 host_cpu / host_mem / host_disk_root 或按主机采样）</div></div>
      </div>

      <div class="card" style="margin-top:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>虚拟机实例监控</div>
          <span class="card-hint">共 {{ (ia.servers || []).length }} 台</span>
        </div>
        <div class="card-body no-pad">
          <DataTable :columns="iaServerCols" :rows="ia.servers || []" empty="暂无虚拟机实例" />
        </div>
      </div>
    </template>
  </template>

  <!-- ==================== P 层 · 容器平台 ==================== -->
  <template v-else-if="tab === 'paas'">
    <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载三层监控数据...</div>
    <template v-else>
      <div v-if="layerErr" class="banner banner-err">三层监控加载失败：{{ layerErr }}</div>
      <div v-if="pa.error" class="banner banner-err">P 层 Kubernetes 数据获取失败：{{ pa.error }}</div>

      <div class="svc-kpis mon-kpis">
        <div class="kpi"><div class="kpi-ico">⬢</div><div><div class="kpi-val">{{ paSum.nodes_ready ?? '-' }}<small style="font-size:13px"> / {{ paSum.nodes ?? '-' }}</small></div><div class="kpi-label">节点就绪</div></div></div>
        <div class="kpi"><div class="kpi-ico">▤</div><div><div class="kpi-val">{{ paSum.pods_running ?? '-' }}<small style="font-size:13px"> / {{ paSum.pods ?? '-' }}</small></div><div class="kpi-label">Pod Running</div></div></div>
        <div class="kpi"><div class="kpi-ico">⚠</div><div><div class="kpi-val">{{ paSum.pods_abnormal ?? '-' }}</div><div class="kpi-label">异常 Pod</div></div></div>
        <div class="kpi"><div class="kpi-ico">⇪</div><div><div class="kpi-val">{{ paSum.deployments ?? '-' }}</div><div class="kpi-label">Deployment</div></div></div>
        <div class="kpi"><div class="kpi-ico">!</div><div><div class="kpi-val">{{ paSum.deployments_unready ?? '-' }}</div><div class="kpi-label">未就绪部署</div></div></div>
        <div class="kpi"><div class="kpi-ico">◈</div><div><div class="kpi-val">{{ paSum.namespaces ?? '-' }}</div><div class="kpi-label">命名空间</div></div></div>
      </div>

      <div class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>节点资源监控</div>
          <span class="card-hint">CPU / 内存使用率来自 metrics-server</span>
        </div>
        <div class="card-body no-pad">
          <DataTable :columns="pNodeCols" :rows="pa.nodes || []" empty="暂无节点数据" />
        </div>
      </div>

      <div class="grid grid-2" style="margin-top:16px">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>异常 Pod</div>
            <span class="card-hint">{{ (pa.abnormal_pods || []).length }} 个</span>
          </div>
          <div class="card-body no-pad">
            <DataTable :columns="pAbnormalCols" :rows="pa.abnormal_pods || []" empty="无异常 Pod" />
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>未就绪 Deployment</div>
            <span class="card-hint">{{ (pa.unready_deployments || []).length }} 个</span>
          </div>
          <div class="card-body no-pad">
            <DataTable :columns="pDepCols" :rows="pa.unready_deployments || []" empty="所有 Deployment 副本均已就绪" />
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>CPU 占用 Top 10 Pod</div>
        </div>
        <div class="card-body no-pad">
          <DataTable :columns="pPodCols" :rows="pa.top_pods || []" empty="暂无 Pod 指标" />
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>集群 Warning / Error 事件</div>
          <span class="card-hint">{{ (pa.warning_events || []).length }} 条</span>
        </div>
        <div class="card-body no-pad">
          <DataTable :columns="pEventCols" :rows="pa.warning_events || []" empty="暂无异常事件" />
        </div>
      </div>
    </template>
  </template>

  <!-- ==================== S 层 · 服务与中间件 ==================== -->
  <template v-else-if="tab === 'saas'">
    <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载三层监控数据...</div>
    <template v-else>
      <div v-if="layerErr" class="banner banner-err">三层监控加载失败：{{ layerErr }}</div>

      <div class="svc-kpis mon-kpis">
        <div class="kpi"><div class="kpi-ico">⚙</div><div><div class="kpi-val">{{ sd.active ?? '-' }}<small style="font-size:13px"> / {{ sd.total ?? '-' }}</small></div><div class="kpi-label">系统服务正常</div></div></div>
        <div class="kpi"><div class="kpi-ico">⛁</div><div><div class="kpi-val">{{ md.threads_connected ?? '-' }}</div><div class="kpi-label">MariaDB 连接 · QPS {{ md.qps ?? '-' }}</div></div></div>
        <div class="kpi"><div class="kpi-ico">⇄</div><div><div class="kpi-val">{{ rmq.queues_count ?? '-' }}</div><div class="kpi-label">RabbitMQ 队列 · {{ rmq.messages ?? 0 }} 消息</div></div></div>
        <div class="kpi"><div class="kpi-ico">▤</div><div><div class="kpi-val">{{ mc.hit_rate ?? '-' }}%</div><div class="kpi-label">Memcached 命中率</div></div></div>
        <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-val">{{ subs.total ?? '-' }}</div><div class="kpi-label">服务订阅 · {{ subs.active ?? 0 }} 启用</div></div></div>
        <div class="kpi"><div class="kpi-ico">⬡</div><div><div class="kpi-val">{{ (ovs.bridges || []).length }}</div><div class="kpi-label">OVS 网桥</div></div></div>
      </div>

      <div class="grid grid-3">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>MariaDB 数据库</div>
            <span v-if="!md.error" class="card-hint">{{ md.version || '' }} · 已运行 {{ fmtUptime(md.uptime || 0) }}</span>
          </div>
          <div class="card-body">
            <div v-if="md.error" class="banner banner-err mb-0">MariaDB 监控不可用：{{ md.error }}</div>
            <template v-else>
              <div class="gauges mon-gauges-sm">
                <Gauge :value="md.buffer_pool_used_pct || 0" label="缓冲池使用率" :sub="`${md.open_tables ?? '-'} 张打开表`" />
                <Gauge :value="md.max_connections ? Math.round((md.threads_connected || 0) / md.max_connections * 1000) / 10 : 0" label="连接使用率" :sub="`${md.threads_connected || 0} / ${md.max_connections || 0}`" color="#22d3ee" />
              </div>
              <div class="stat-grid">
                <div><span class="dim small">QPS</span><b>{{ md.qps ?? '-' }}</b></div>
                <div><span class="dim small">活跃线程</span><b>{{ md.threads_running ?? '-' }}</b></div>
                <div><span class="dim small">慢查询</span><b>{{ md.slow_queries ?? '-' }}</b></div>
                <div><span class="dim small">中止连接</span><b>{{ md.aborted_connects ?? '-' }}</b></div>
                <div><span class="dim small">数据目录</span><b>{{ fmtBytes(md.datadir_size || 0) }}</b></div>
                <div><span class="dim small">表锁等待</span><b>{{ md.table_locks_waited ?? '-' }}</b></div>
              </div>
            </template>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>RabbitMQ 消息队列</div>
            <span v-if="!rmq.error" class="card-hint">{{ rmq.version || '' }}</span>
          </div>
          <div class="card-body">
            <div v-if="rmq.error" class="banner banner-err mb-0">RabbitMQ 监控不可用：{{ rmq.error }}</div>
            <template v-else>
              <div class="stat-grid">
                <div><span class="dim small">队列数</span><b>{{ rmq.queues_count ?? 0 }}</b></div>
                <div><span class="dim small">总消息</span><b>{{ rmq.messages ?? 0 }}</b></div>
                <div><span class="dim small">Ready</span><b>{{ rmq.messages_ready ?? 0 }}</b></div>
                <div><span class="dim small">Unacked</span><b>{{ rmq.messages_unacked ?? 0 }}</b></div>
                <div><span class="dim small">连接数</span><b>{{ rmq.connections ?? 0 }}</b></div>
                <div><span class="dim small">消费者</span><b>{{ rmq.consumers ?? 0 }}</b></div>
              </div>
              <div class="sec-title" style="margin-top:12px">队列消息 Top</div>
              <div class="q-list">
                <div v-for="q in (rmq.queues || [])" :key="(q.vhost || '/') + '/' + q.name" class="q-item">
                  <div class="q-main">
                    <b class="mono small ellipsis" :title="q.name">{{ q.name }}</b>
                    <span class="dim small mono">{{ q.vhost || '/' }} · 消费者 {{ q.consumers }}</span>
                  </div>
                  <span class="badge" :class="q.messages > 0 ? 'badge-warn' : 'badge-muted'">{{ q.messages }} 消息</span>
                </div>
                <div v-if="!(rmq.queues || []).length" class="empty small">暂无队列</div>
              </div>
            </template>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>Memcached 缓存</div>
            <span v-if="!mc.error" class="card-hint">{{ mc.version || '' }} · 已运行 {{ fmtUptime(mc.uptime || 0) }}</span>
          </div>
          <div class="card-body">
            <div v-if="mc.error" class="banner banner-err mb-0">Memcached 监控不可用：{{ mc.error }}</div>
            <template v-else>
              <div class="gauges mon-gauges-sm">
                <Gauge :value="mc.hit_rate || 0" label="缓存命中率" :sub="`命中 ${mc.get_hits ?? 0} / 未命中 ${mc.get_misses ?? 0}`" color="#34d399" />
                <Gauge :value="mc.usage_pct || 0" label="内存使用率" :sub="`${fmtBytes(mc.bytes || 0)} / ${fmtBytes(mc.limit_maxbytes || 0)}`" />
              </div>
              <div class="stat-grid">
                <div><span class="dim small">条目数</span><b>{{ mc.curr_items ?? '-' }}</b></div>
                <div><span class="dim small">当前连接</span><b>{{ mc.curr_connections ?? '-' }}</b></div>
                <div><span class="dim small">累计连接</span><b>{{ mc.total_connections ?? '-' }}</b></div>
                <div><span class="dim small">驱逐次数</span><b>{{ mc.evictions ?? '-' }}</b></div>
              </div>
            </template>
          </div>
        </div>
      </div>

      <div class="grid grid-2" style="margin-top:16px">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>系统服务状态</div>
            <span class="card-hint">{{ sd.active ?? '-' }} / {{ sd.total ?? '-' }} active <template v-if="(sd.down || []).length"> · 异常：{{ (sd.down || []).join(', ') }}</template></span>
          </div>
          <div class="card-body no-pad">
            <div v-if="sa.systemd_error" class="banner banner-err" style="margin:12px">主机服务查询失败：{{ sa.systemd_error }}</div>
            <DataTable v-else :columns="svcCols" :rows="sa.services || []" empty="暂无系统服务数据" />
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>Open vSwitch 与订阅概览</div>
            <span class="card-hint">{{ ovs.version || '' }}</span>
          </div>
          <div class="card-body">
            <div v-if="ovs.error" class="banner banner-err">OVS 信息获取失败：{{ ovs.error }}</div>
            <div v-else-if="(ovs.bridges || []).length" class="stat-grid">
              <div v-for="b in ovs.bridges" :key="b.name">
                <span class="dim small">网桥 {{ b.name }}</span>
                <b>{{ b.flows ?? 0 }} 条流表 · {{ (b.ports || []).length }} 端口</b>
              </div>
            </div>
            <div v-else class="dim small" style="margin-bottom:10px">未检测到 OVS 网桥</div>
            <div class="sec-title" style="margin-top:10px">服务订阅统计</div>
            <div class="stat-grid">
              <div><span class="dim small">订阅总数</span><b>{{ subs.total ?? 0 }}</b></div>
              <div><span class="dim small">启用中</span><b>{{ subs.active ?? 0 }}</b></div>
              <div><span class="dim small">项目绑定</span><b>{{ subs.bindings ?? 0 }}</b></div>
              <div><span class="dim small">系统服务异常</span><b>{{ (sd.down || []).length }}</b></div>
            </div>
          </div>
        </div>
      </div>

      <template v-if="saTrendCards.length">
        <div class="sec-title" style="margin:18px 0 10px">中间件指标采样趋势</div>
        <div class="grid grid-2">
          <div v-for="c in saTrendCards" :key="c.key" class="card">
            <div class="card-head">
              <div class="card-title"><span class="bar" :style="{ background: c.lines[0].color }"></span>{{ c.title }}</div>
              <span v-if="c.lines.length > 1" class="card-hint">
                <span v-for="l in c.lines" :key="l.name" style="margin-left:8px"><i class="m-swatch" :style="{ display: 'inline-block', background: l.color, marginRight: '4px' }"></i>{{ l.name }}</span>
              </span>
            </div>
            <div class="card-body"><LineChart :series="c.lines" :pct="c.pct" :unit="c.unit" :height="165" /></div>
          </div>
        </div>
      </template>
      <div v-else class="card" style="margin-top:16px">
        <div class="card-body"><div class="empty small">暂无中间件采样趋势数据（等待采样器写入 MariaDB / RabbitMQ / Memcached 指标）</div></div>
      </div>
    </template>
  </template>

  <!-- ==================== Prometheus 趋势 ==================== -->
  <template v-else>
    <div v-if="loading && !promLoaded" class="loading"><span class="spinner"></span>加载监控趋势...</div>
    <template v-else>
      <div v-if="!cards.length" class="card">
        <div class="card-body">
          <div class="empty">尚未配置监控指标，<a href="#/settings?tab=metrics" @click.prevent="goConfig">前往系统配置 › 监控指标</a> 添加。</div>
        </div>
      </div>
      <div v-else class="grid grid-2 metrics-grid" id="mon-cards">
        <div v-for="c in cards" :key="c.key" class="card" :data-metric="c.key">
          <div class="card-head">
            <div class="card-title">
              <span class="bar" :style="{ background: c.lines[0].color }"></span>{{ c.title }}
            </div>
            <span v-if="c.lines.length > 1" class="card-hint">
              <span v-for="(l, li) in c.lines" :key="li" style="margin-left:8px"><i class="m-swatch" :style="{ display: 'inline-block', background: l.color, marginRight: '4px' }"></i>{{ l.name }}</span>
            </span>
            <span v-else class="card-hint">{{ c.hint }}</span>
          </div>
          <div class="card-body">
            <LineChart :series="c.lines" :pct="c.pct" :unit="c.pct ? '' : c.unit" :height="180" />
            <div v-if="cardError(c)" class="m-err">查询失败：{{ cardError(c) }}</div>
          </div>
        </div>
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>Prometheus 抓取目标</div>
            <span class="card-hint">{{ targetSummary }}</span>
          </div>
          <div class="card-body no-pad">
            <div v-if="loading" class="loading">加载中...</div>
            <div v-else-if="staticErr" class="banner banner-err">加载失败：{{ staticErr }}</div>
            <DataTable v-else :columns="targetCols" :rows="targets" empty="暂无抓取目标" />
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>告警规则</div>
            <span class="card-hint">{{ ruleSummary }}</span>
          </div>
          <div class="card-body no-pad">
            <div v-if="loading" class="loading">加载中...</div>
            <div v-else-if="staticErr" class="banner banner-err">加载失败：{{ staticErr }}</div>
            <DataTable v-else :columns="ruleCols" :rows="rules" empty="暂无告警规则" />
          </div>
        </div>
      </div>
    </template>
  </template>
</template>

<style scoped>
.mon-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
.tab {
  background: transparent; border: 1px solid var(--border); color: var(--muted);
  padding: 7px 13px; border-radius: 9px; cursor: pointer; font-size: 13px;
}
.tab:hover { color: var(--text); border-color: var(--primary); }
.tab.active { background: var(--primary-soft, rgba(59, 130, 246, .15)); color: var(--primary); border-color: var(--primary); font-weight: 600; }
.mon-kpis { grid-template-columns: repeat(6, 1fr); }
.mon-gauges { justify-content: space-around; flex-wrap: wrap; }
.mon-gauges-sm { justify-content: space-around; margin-bottom: 10px; }
.stat-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; }
.stat-grid > div { display: flex; flex-direction: column; gap: 2px; padding: 7px 9px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel-2); min-width: 0; }
.stat-grid b { font-size: 14px; font-variant-numeric: tabular-nums; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.q-list { max-height: 360px; overflow-y: auto; border: 1px solid var(--border); border-radius: 8px; }
.q-item { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 10px; border-bottom: 1px solid var(--border); }
.q-item:last-child { border-bottom: none; }
.q-main { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.q-main b { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.host-mini-list { margin-top: 12px; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.host-mini-item { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-bottom: 1px solid var(--border); font-size: 12px; min-width: 0; }
.host-mini-item:last-child { border-bottom: none; }
.host-mini-item .dot-muted { background: var(--dim); }
.host-mini-foot { margin-top: 10px; }
@media (max-width: 1200px) { .mon-kpis { grid-template-columns: repeat(3, 1fr); } }
@media (max-width: 760px) { .mon-kpis { grid-template-columns: repeat(2, 1fr); } }
</style>
