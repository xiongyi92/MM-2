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
const group = ref('overview'); // overview | platform | external
const platformTab = ref('infra'); // infra | paas | services | prom
const externalTab = ref('hosts'); // hosts | services
const range = ref('1h');
const loading = ref(true);
const refreshing = ref(false);

/* ---------------- 平台自身监控：I / P / S 三层 + 趋势 ---------------- */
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

/* ---------------- 外部接入监控 ---------------- */
const ext = ref({
  hosts: [], host_summary: {}, host_trends: {}, services: [], service_summary: {},
  hosts_error: '', services_error: '', platform_host_count: 0, generated_at: '',
});
const externalLoaded = ref(false);
const extLoading = ref(false);
const extErr = ref('');
const extHostKw = ref('');
const extHostStatus = ref('');
const extSvcKw = ref('');
const extSvcType = ref('');
const extSvcStatus = ref('');
const testingSvcId = ref(0);

async function loadLayers() {
  try {
    const d = await api('/api/monitor/layers?range=' + range.value);
    layers.value = Object.assign({ iaas: {}, paas: {}, saas: {}, trend: {}, generated_at: '' }, d || {});
    layersLoaded.value = true;
    layerErr.value = '';
  } catch (e) {
    layerErr.value = e.message || String(e);
    if (!layersLoaded.value) toast('平台监控加载失败：' + layerErr.value, 'err');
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

async function loadExternal() {
  if (extLoading.value) return;
  extLoading.value = true;
  try {
    const d = await api('/api/monitor/external?range=' + range.value);
    ext.value = {
      hosts: (d && d.hosts) || [],
      host_summary: (d && d.host_summary) || {},
      host_trends: (d && d.host_trends) || {},
      services: (d && d.services) || [],
      service_summary: (d && d.service_summary) || {},
      hosts_error: (d && d.hosts_error) || '',
      services_error: (d && d.services_error) || '',
      platform_host_count: (d && d.platform_host_count) || 0,
      generated_at: (d && d.generated_at) || '',
    };
    externalLoaded.value = true;
    extErr.value = '';
  } catch (e) {
    extErr.value = e.message || String(e);
    if (!externalLoaded.value) toast('外部接入监控加载失败：' + extErr.value, 'err');
  } finally {
    extLoading.value = false;
  }
}

async function load() {
  const jobs = [loadLayers()];
  if (group.value === 'overview' || group.value === 'external') jobs.push(loadExternal());
  if (group.value === 'platform' && platformTab.value === 'prom') jobs.push(ensureProm(true));
  await Promise.all(jobs);
  loading.value = false;
}
useAutoRefresh(load, 30000);

watch([group, platformTab], ([g, pt]) => {
  if (g === 'external' && !externalLoaded.value) loadExternal();
  if (g === 'platform' && pt === 'prom') ensureProm(false);
});

async function manualRefresh() {
  if (refreshing.value) return;
  refreshing.value = true;
  try {
    const jobs = [loadLayers()];
    if (group.value === 'overview' || group.value === 'external') jobs.push(loadExternal());
    if (group.value === 'platform' && platformTab.value === 'prom') jobs.push(ensureProm(true));
    else if (promLoaded.value) jobs.push(loadTrend());
    await Promise.all(jobs);
  } finally {
    refreshing.value = false;
  }
}

function onRangeChange() {
  const jobs = [loadLayers()];
  if (group.value === 'overview' || group.value === 'external') jobs.push(loadExternal());
  if (promLoaded.value) jobs.push(loadTrend());
  Promise.all(jobs);
}

function goPlatform(tabName) {
  group.value = 'platform';
  platformTab.value = tabName;
}
function goExternal(tabName) {
  group.value = 'external';
  externalTab.value = tabName;
}

/* ---------------- 平台自身数据视图 ---------------- */
const ia = computed(() => layers.value.iaas || {});
const iaSum = computed(() => ia.value.summary || {});
const iaCounts = computed(() => ia.value.counts || {});
const iaHost = computed(() => ia.value.host || {});
const hostDiskRoot = computed(() => (iaHost.value.disk && iaHost.value.disk['/']) || {});
const hostDiskData = computed(() => (iaHost.value.disk && iaHost.value.disk['/data']) || {});

const pa = computed(() => layers.value.paas || {});
const paSum = computed(() => pa.value.summary || {});

const sa = computed(() => layers.value.saas || {});
const md = computed(() => sa.value.mariadb || {});
const mc = computed(() => sa.value.memcached || {});
const rmq = computed(() => sa.value.rabbitmq || {});
const sd = computed(() => sa.value.systemd || {});
const ovs = computed(() => sa.value.ovs || {});
const trend = computed(() => layers.value.trend || {});
const ovsBridges = computed(() => ovs.value.bridges || []);
const ovsFlowTotal = computed(() => ovsBridges.value.reduce((a, b) => a + (b.flows || 0), 0));
const ovsPortTotal = computed(() => ovsBridges.value.reduce((a, b) => a + (b.ports || []).length, 0));

const platformHostTrendCards = computed(() => {
  const t = trend.value;
  const lines = [
    { name: 'CPU %', color: '#22d3ee', points: t.host_cpu || [] },
    { name: '内存 %', color: '#f59e0b', points: t.host_mem || [] },
    { name: '根分区 %', color: '#a78bfa', points: t.host_disk_root || [] },
  ];
  if (!lines.some(l => l.points.length)) return [];
  return [{ key: 'host', title: '平台物理主机资源使用率趋势', hint: 'CPU / 内存 / 根分区', pct: true, unit: '', lines }];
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

/* ---------------- 总览健康检查 ---------------- */
const openstackCheck = computed(() => {
  const e = ia.value.error || '';
  const s = iaSum.value || {};
  const errCnt = s.servers_error || 0;
  const state = e ? 'err' : (errCnt > 0 ? 'warn' : 'ok');
  return {
    key: 'openstack', icon: '▣', title: 'OpenStack 云平台', tab: 'infra', state,
    status: e ? '不可用' : (state === 'warn' ? `${errCnt} 实例异常` : '运行正常'),
    metrics: e ? [] : [
      { label: '运行中实例', value: `${s.servers_active ?? '-'}/${s.servers_total ?? '-'}` },
      { label: 'vCPU', value: `${s.cpu_pct ?? 0}%` },
      { label: '内存', value: `${s.mem_pct ?? 0}%` },
    ],
    hint: e || `运行中 ${s.servers_active ?? 0} 台 · 已关机 ${s.servers_shutoff ?? 0} · 异常 ${errCnt}`,
  };
});

const k8sCheck = computed(() => {
  const e = pa.value.error || '';
  const s = paSum.value || {};
  const notReady = Math.max(0, (s.nodes || 0) - (s.nodes_ready || 0));
  const abnormal = s.pods_abnormal || 0;
  const unreadyDep = s.deployments_unready || 0;
  const hasIssue = notReady > 0 || abnormal > 0 || unreadyDep > 0;
  const state = e ? 'err' : (hasIssue ? 'warn' : 'ok');
  return {
    key: 'k8s', icon: '⬢', title: 'Kubernetes 容器平台', tab: 'paas', state,
    status: e ? '不可用' : (hasIssue ? '存在异常' : '运行正常'),
    metrics: e ? [] : [
      { label: '节点就绪', value: `${s.nodes_ready ?? '-'}/${s.nodes ?? '-'}` },
      { label: 'Running Pod', value: `${s.pods_running ?? '-'}/${s.pods ?? '-'}` },
      { label: '异常 Pod', value: `${abnormal}` },
    ],
    hint: e || `节点 ${s.nodes ?? 0} 个 · Deployment ${s.deployments ?? 0} 个 · 未就绪 ${unreadyDep} 个`,
  };
});

const platformHostCheck = computed(() => {
  const h = iaHost.value || {};
  const e = h.error || '';
  const memPct = (h.mem && h.mem.percent) || 0;
  const diskPct = hostDiskRoot.value.percent || 0;
  const high = (h.cpu_percent || 0) >= 85 || memPct >= 85 || diskPct >= 85;
  const state = e ? 'err' : (high ? 'warn' : 'ok');
  return {
    key: 'host', icon: '▥', title: '平台物理主机', tab: 'infra', state,
    status: e ? '不可用' : (high ? '负载偏高' : '运行正常'),
    metrics: e ? [] : [
      { label: 'CPU', value: `${h.cpu_percent ?? 0}%` },
      { label: '内存', value: `${memPct}%` },
      { label: '根分区', value: `${diskPct}%` },
    ],
    hint: e || `${h.hostname || '-'} · ${h.os || 'Linux'} · ${h.cpu_count || '-'} 核 · 已运行 ${fmtUptime(h.uptime_seconds || 0)}`,
  };
});

const systemdCheck = computed(() => {
  const e = sa.value.systemd_error || '';
  const down = sd.value.down || [];
  const state = e ? 'err' : (down.length ? 'warn' : 'ok');
  return {
    key: 'systemd', icon: '⚙', title: '平台系统服务', tab: 'services', state,
    status: e ? '不可用' : (down.length ? `${down.length} 项异常` : '运行正常'),
    metrics: e ? [] : [
      { label: '正常服务', value: `${sd.value.active ?? '-'}/${sd.value.total ?? '-'}` },
      { label: '异常服务', value: `${down.length}` },
      { label: '采样服务', value: `${(sa.value.services || []).length}` },
    ],
    hint: e || (down.length ? `异常：${down.join(', ')}` : '平台内置系统服务全部 active'),
  };
});

const mariadbCheck = computed(() => {
  const e = md.value.error || '';
  const high = (md.value.buffer_pool_used_pct || 0) >= 90;
  const state = e ? 'err' : (high ? 'warn' : 'ok');
  return {
    key: 'mariadb', icon: '⛁', title: '平台 MariaDB', tab: 'services', state,
    status: e ? '不可用' : (high ? '缓冲池偏高' : '运行正常'),
    metrics: e ? [] : [
      { label: '连接 / QPS', value: `${md.value.threads_connected ?? '-'} / ${md.value.qps ?? '-'}` },
      { label: '缓冲池', value: `${md.value.buffer_pool_used_pct ?? '-'}%` },
      { label: '数据目录', value: fmtBytes(md.value.datadir_size || 0) },
    ],
    hint: e || `${md.value.version || 'MariaDB'} · 已运行 ${fmtUptime(md.value.uptime || 0)}`,
  };
});

const rabbitmqCheck = computed(() => {
  const e = rmq.value.error || '';
  return {
    key: 'rabbitmq', icon: '⇄', title: '平台 RabbitMQ', tab: 'services', state: e ? 'err' : 'ok',
    status: e ? '不可用' : '运行正常',
    metrics: e ? [] : [
      { label: '队列数', value: `${rmq.value.queues_count ?? '-'}` },
      { label: '消息数', value: `${rmq.value.messages ?? '-'}` },
      { label: '消费者', value: `${rmq.value.consumers ?? '-'}` },
    ],
    hint: e || `${rmq.value.version || 'RabbitMQ'} · 连接数 ${rmq.value.connections ?? 0}`,
  };
});

const memcachedCheck = computed(() => {
  const e = mc.value.error || '';
  return {
    key: 'memcached', icon: '▤', title: '平台 Memcached', tab: 'services', state: e ? 'err' : 'ok',
    status: e ? '不可用' : '运行正常',
    metrics: e ? [] : [
      { label: '命中率', value: `${mc.value.hit_rate ?? '-'}%` },
      { label: '内存使用', value: `${mc.value.usage_pct ?? '-'}%` },
      { label: '条目数', value: `${mc.value.curr_items ?? '-'}` },
    ],
    hint: e || `${mc.value.version || 'Memcached'} · 已运行 ${fmtUptime(mc.value.uptime || 0)}`,
  };
});

const ovsCheck = computed(() => {
  const e = ovs.value.error || '';
  const hasBridges = ovsBridges.value.length > 0;
  const state = e ? 'err' : (hasBridges ? 'ok' : 'muted');
  return {
    key: 'ovs', icon: '⬡', title: 'Open vSwitch 网络', tab: 'services', state,
    status: e ? '不可用' : (hasBridges ? '运行正常' : '未检测到网桥'),
    metrics: e ? [] : [
      { label: '网桥', value: `${ovsBridges.value.length}` },
      { label: '流表', value: `${ovsFlowTotal.value}` },
      { label: '端口', value: `${ovsPortTotal.value}` },
    ],
    hint: e || `${ovs.value.version || 'OVS'}${hasBridges ? ' · ' + ovsBridges.value.map(b => b.name).join(', ') : ''}`,
  };
});

const platformChecks = computed(() => [
  openstackCheck.value, k8sCheck.value, platformHostCheck.value, systemdCheck.value,
  mariadbCheck.value, rabbitmqCheck.value, memcachedCheck.value, ovsCheck.value,
]);
const platformHealthyCount = computed(() => platformChecks.value.filter(c => c.state === 'ok').length);
const platformIssueCount = computed(() => platformChecks.value.filter(c => c.state === 'warn' || c.state === 'err').length);

/* ---------------- 外部接入数据视图 ---------------- */
const extHosts = computed(() => ext.value.hosts || []);
const extHostSum = computed(() => ext.value.host_summary || {});
const extServices = computed(() => ext.value.services || []);
const extSvcSum = computed(() => ext.value.service_summary || {});
const extHostEnabled = computed(() => extHostSum.value.enabled ?? extHostSum.value.total ?? 0);

const extSvcTypes = computed(() => {
  const seen = {};
  for (const s of extServices.value) {
    if (s.type) seen[s.type] = s.type_name || s.type;
  }
  return Object.entries(seen).map(([value, label]) => ({ value, label }));
});
const extSvcCategoryList = computed(() => Object.entries(extSvcSum.value.by_category || {}).map(([key, v]) => ({
  key, name: (v && v.name) || key, total: (v && v.total) || 0, online: (v && v.online) || 0,
})));

function extHostState(h) { return !h.enabled ? 'disabled' : (h.online ? 'online' : 'offline'); }
const filteredExtHosts = computed(() => {
  const q = extHostKw.value.trim().toLowerCase();
  return extHosts.value.filter(h => {
    if (extHostStatus.value && extHostState(h) !== extHostStatus.value) return false;
    if (!q) return true;
    return [h.name, h.hostname, h.address, h.agent_url, h.os, h.error, h.role]
      .some(v => String(v || '').toLowerCase().includes(q));
  });
});

const filteredExtServices = computed(() => {
  const q = extSvcKw.value.trim().toLowerCase();
  return extServices.value.filter(s => {
    if (extSvcType.value && s.type !== extSvcType.value) return false;
    if (extSvcStatus.value && s.state !== extSvcStatus.value) return false;
    if (!q) return true;
    return [s.name, s.endpoint, s.host, s.project, s.description, s.detail, s.type_name, s.category_name]
      .some(v => String(v || '').toLowerCase().includes(q));
  });
});

function extSvcBadge(s) {
  if (s.state === 'online') return badge('在线', 'ok');
  if (s.state === 'disabled') return badge('已停用', 'muted');
  return badge('离线', 'err');
}
function svcLatency(s) {
  return (s.state === 'online' && s.latency_ms != null) ? `${s.latency_ms} ms` : '-';
}

const externalHostTrendCards = computed(() => {
  const trends = ext.value.host_trends || {};
  const nameMap = {};
  for (const h of extHosts.value) nameMap[String(h.id)] = h.name || h.hostname || ('主机 #' + h.id);
  const out = [];
  for (const [hid, t] of Object.entries(trends)) {
    const lines = [
      { name: 'CPU %', color: '#22d3ee', points: (t && t.cpu) || [] },
      { name: '内存 %', color: '#f59e0b', points: (t && t.mem) || [] },
      { name: '根分区 %', color: '#a78bfa', points: (t && t.disk) || [] },
    ];
    if (!lines.some(l => l.points.length)) continue;
    out.push({ key: 'ext-host-' + hid, title: `${nameMap[hid] || ('主机 #' + hid)} 资源趋势`, hint: 'CPU / 内存 / 根分区', pct: true, unit: '', lines });
  }
  return out;
});

const overviewKpis = computed(() => {
  const h = iaHost.value || {};
  const hErr = !!h.error;
  const hostMem = (h.mem && h.mem.percent) || 0;
  const hostDisk = hostDiskRoot.value.percent || 0;
  const ps = paSum.value || {};
  const is = iaSum.value || {};
  const showExt = externalLoaded.value;
  const extHint = extLoading.value ? '检测中...' : '未加载';
  return [
    {
      key: 'platform', group: 'platform', tab: 'infra', icon: '◈', color: '#60a5fa', label: '平台自身服务',
      value: layersLoaded.value ? `${platformHealthyCount.value}/${platformChecks.value.length}` : '-',
      sub: layersLoaded.value ? (platformIssueCount.value ? `告警/异常 ${platformIssueCount.value} 项` : '全部运行正常') : '加载中...',
    },
    {
      key: 'host', group: 'platform', tab: 'infra', icon: '▥', color: '#22d3ee', label: '平台物理主机',
      value: !layersLoaded.value ? '-' : (hErr ? '异常' : `${h.cpu_percent ?? 0}%`),
      sub: !layersLoaded.value ? '加载中...' : (hErr ? (h.error || '不可用').slice(0, 28) : `内存 ${hostMem}% · 根分区 ${hostDisk}%`),
    },
    {
      key: 'openstack', group: 'platform', tab: 'infra', icon: '▣', color: '#3b82f6', label: 'OpenStack 运行中',
      value: layersLoaded.value ? `${is.servers_active ?? '-'}/${is.servers_total ?? '-'}` : '-',
      sub: layersLoaded.value ? `已关机 ${is.servers_shutoff ?? 0} · 异常 ${is.servers_error ?? 0}` : '加载中...',
    },
    {
      key: 'k8s', group: 'platform', tab: 'paas', icon: '⬢', color: '#a78bfa', label: 'K8s 节点就绪',
      value: layersLoaded.value ? `${ps.nodes_ready ?? '-'}/${ps.nodes ?? '-'}` : '-',
      sub: layersLoaded.value ? `Running Pod ${ps.pods_running ?? '-'} · 异常 ${ps.pods_abnormal ?? 0}` : '加载中...',
    },
    {
      key: 'exthost', group: 'external', tab: 'hosts', icon: '▥', color: '#14b8a6', label: '外部物理主机',
      value: showExt ? `${extHostSum.value.online ?? 0}/${extHostEnabled.value}` : '-',
      sub: showExt ? `离线 ${extHostSum.value.offline ?? 0} · 停用 ${extHostSum.value.disabled ?? 0}` : extHint,
    },
    {
      key: 'extsvc', group: 'external', tab: 'services', icon: '▦', color: '#f59e0b', label: '外部接入服务',
      value: showExt ? `${extSvcSum.value.online ?? 0}/${extSvcSum.value.enabled ?? extSvcSum.value.total ?? 0}` : '-',
      sub: showExt ? `离线 ${extSvcSum.value.offline ?? 0} · 停用 ${extSvcSum.value.disabled ?? 0}` : extHint,
    },
  ];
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

const extSvcCols = [
  { title: '服务', html: s => `<b class="small">${esc(s.name)}</b><div class="dim small mono">${esc(s.endpoint || '-')}</div>` },
  { title: '类型', html: s => `<span class="chip">${esc(s.type_name || s.type)}</span><div class="dim small">${esc(s.category_name || '')}</div>` },
  { title: '状态', html: s => extSvcBadge(s) },
  { title: '延迟', html: s => `<span class="mono small">${esc(svcLatency(s))}</span>` },
  { title: '检测结果', html: s => `<span class="small ${s.state === 'offline' ? 'text-err' : 'muted'}">${esc(s.detail || s.error || '-')}</span><div class="dim small">${s.checked_at ? '检测 ' + esc(fmtTime(s.checked_at)) : ''}</div>` },
  { title: '项目 / 绑定', html: s => `<span class="small">${esc(s.project || '全局')}</span><div class="dim small">绑定项目 ${esc(s.bindings ?? 0)} 个</div>` },
  {
    title: '操作',
    html: s => `<button class="btn btn-sm" data-test-svc="${esc(s.id)}" ${testingSvcId.value === s.id ? 'disabled' : ''}>${testingSvcId.value === s.id ? '测试中...' : '测试连接'}</button>`,
  },
];

async function testExternalService(id) {
  if (testingSvcId.value) return;
  testingSvcId.value = id;
  try {
    const r = await api(`/api/services/instances/${id}/test`, { method: 'POST', body: {} });
    if (r && r.ok) toast(`连接成功：${(r.detail || '').slice(0, 80)}`, 'ok');
    else toast(`连接失败：${((r && r.detail) || '不可达').slice(0, 120)}`, 'err');
    await loadExternal();
  } catch (e) {
    toast('连接测试失败：' + (e.message || e), 'err');
  } finally {
    testingSvcId.value = 0;
  }
}
function onExtSvcAction(e) {
  const btn = e.target && e.target.closest ? e.target.closest('[data-test-svc]') : null;
  if (!btn || btn.disabled) return;
  const id = Number(btn.getAttribute('data-test-svc'));
  if (id) testExternalService(id);
}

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
  <div class="mon-groups">
    <button :class="['mon-group', { active: group === 'overview' }]" data-mon-group="overview" @click="group = 'overview'">
      <span class="mg-ico">◈</span>
      <span class="mg-text"><b>监控总览</b><small>平台自身与外部接入一屏总览</small></span>
    </button>
    <button :class="['mon-group', { active: group === 'platform' }]" data-mon-group="platform" @click="group = 'platform'">
      <span class="mg-ico">▣</span>
      <span class="mg-text"><b>平台自身服务</b><small>OpenStack / K8s / 平台主机与中间件</small></span>
      <span v-if="layersLoaded" class="mg-badge" :class="{ warn: platformIssueCount > 0 }">{{ platformHealthyCount }}/{{ platformChecks.length }} 正常</span>
    </button>
    <button :class="['mon-group', { active: group === 'external' }]" data-mon-group="external" @click="group = 'external'">
      <span class="mg-ico">⇄</span>
      <span class="mg-text"><b>外部接入服务</b><small>外部物理主机与服务订阅实例</small></span>
      <span v-if="externalLoaded" class="mg-badge">{{ (extHostSum.online || 0) + (extSvcSum.online || 0) }} 在线</span>
    </button>
  </div>

  <div class="toolbar">
    <span v-if="group === 'platform'" class="mon-breadcrumb">监控 / 平台自身服务</span>
    <span v-else-if="group === 'external'" class="mon-breadcrumb">监控 / 外部接入服务</span>
    <label>时间范围</label>
    <select id="mon-range" v-model="range" @change="onRangeChange">
      <option value="1h">最近 1 小时</option>
      <option value="6h">最近 6 小时</option>
      <option value="24h">最近 24 小时</option>
    </select>
    <span class="spacer"></span>
    <span v-if="group === 'platform' && platformTab === 'prom'" class="card-hint" id="mon-summary">{{ summary }}</span>
    <span v-else-if="group === 'external'" class="card-hint">外部探测更新：{{ ext.generated_at || '-' }}</span>
    <span v-else class="card-hint">平台数据更新：{{ layers.generated_at || '-' }}</span>
    <button class="btn btn-sm" id="btn-mon-refresh" :disabled="refreshing" @click="manualRefresh">{{ refreshing ? '刷新中...' : '↻ 刷新' }}</button>
    <button v-if="group === 'platform' && platformTab === 'prom'" class="btn btn-sm" id="btn-mon-config" @click="goConfig">⚙ 配置监控指标</button>
  </div>

  <!-- ==================== 监控总览 ==================== -->
  <template v-if="group === 'overview'">
    <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载监控总览...</div>
    <template v-else>
      <div v-if="layerErr" class="banner banner-err">平台监控加载失败：{{ layerErr }}</div>
      <div v-if="extErr" class="banner banner-err">外部接入监控加载失败：{{ extErr }}</div>

      <div class="ov-kpis">
        <button v-for="k in overviewKpis" :key="k.key" class="ov-kpi" :data-ov-kpi="k.key"
          @click="k.group === 'platform' ? goPlatform(k.tab) : goExternal(k.tab)">
          <span class="ov-kpi-top">
            <span class="ov-kpi-ico" :style="{ color: k.color, background: k.color + '1f' }">{{ k.icon }}</span>
            <span class="ov-kpi-label">{{ k.label }}</span>
          </span>
          <b class="ov-kpi-val">{{ k.value }}</b>
          <span class="ov-kpi-sub" :title="k.sub">{{ k.sub }}</span>
        </button>
      </div>

      <div class="sec-head">
        <div>
          <div class="sec-title" style="margin:0">平台自身服务监控</div>
          <div class="dim small">平台内置组件：OpenStack、Kubernetes、平台默认物理主机、系统服务与 MariaDB / RabbitMQ / Memcached / OVS；点击卡片可下钻</div>
        </div>
        <button class="btn btn-sm" @click="goPlatform('infra')">进入平台自身监控 →</button>
      </div>
      <div class="ov-grid">
        <div v-for="c in platformChecks" :key="c.key" class="ov-card" :class="'state-' + c.state" :data-ov-card="c.key" @click="goPlatform(c.tab)">
          <div class="ov-card-head">
            <span class="ov-ico">{{ c.icon }}</span>
            <b>{{ c.title }}</b>
            <span class="ov-status" :class="'st-' + c.state">{{ c.status }}</span>
          </div>
          <div v-if="c.metrics.length" class="ov-metrics">
            <div v-for="m in c.metrics" :key="m.label">
              <span class="dim small">{{ m.label }}</span>
              <b>{{ m.value }}</b>
            </div>
          </div>
          <div v-else class="ov-no-metric dim small">暂无可用指标</div>
          <div class="ov-hint" :title="c.hint">{{ c.hint }}</div>
        </div>
      </div>

      <div class="sec-head">
        <div>
          <div class="sec-title" style="margin:0">外部接入服务监控</div>
          <div class="dim small">通过纳管接入的外部物理主机，以及「应用商店 → 服务订阅」中的外部服务实例（平台默认主机与平台内置中间件不计入此处）</div>
        </div>
        <button class="btn btn-sm" @click="goExternal('hosts')">进入外部接入监控 →</button>
      </div>
      <div class="grid grid-2">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#2dd4bf,#0d9488)"></span>外部物理主机</div>
            <span class="card-hint">{{ externalLoaded ? `在线 ${extHostSum.online ?? 0} / ${extHostEnabled} · 离线 ${extHostSum.offline ?? 0} · 停用 ${extHostSum.disabled ?? 0}` : (extLoading ? '检测中...' : '-') }}</span>
          </div>
          <div class="card-body">
            <div v-if="extLoading && !externalLoaded" class="loading"><span class="spinner"></span>正在探测外部主机...</div>
            <template v-else>
              <div v-if="ext.hosts_error" class="banner banner-err" style="margin-bottom:10px">外部主机探测失败：{{ ext.hosts_error }}</div>
              <div v-if="extHosts.length" class="ov-ext-list">
                <div v-for="h in extHosts.slice(0, 5)" :key="h.id" class="ov-ext-row">
                  <span class="dot" :class="!h.enabled ? 'dot-muted' : (h.online ? 'dot-ok' : 'dot-err')"></span>
                  <b class="small">{{ h.name }}</b>
                  <span class="dim small mono">{{ h.address || h.agent_url || '-' }}</span>
                  <span class="small ov-ext-meta">{{ !h.enabled ? '已停用' : (h.online ? `CPU ${h.cpu_percent}% · 内存 ${h.mem_percent}% · 磁盘 ${h.disk_root_percent}%` : (h.error || '离线')) }}</span>
                </div>
                <div v-if="extHosts.length > 5" class="dim small" style="margin-top:6px">还有 {{ extHosts.length - 5 }} 台外部主机，进入外部接入监控查看全部</div>
              </div>
              <div v-else class="empty small">
                暂无外部接入主机（平台默认主机不计入）
                <div class="empty-actions"><router-link class="btn btn-sm btn-primary" to="/iaas/hosts">添加 / 导入外部主机</router-link></div>
              </div>
              <div class="ov-ext-foot"><router-link class="btn-link" to="/iaas/hosts">管理物理主机 / 批量导入 →</router-link></div>
            </template>
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#fbbf24,#f59e0b)"></span>外部接入服务</div>
            <span class="card-hint">{{ externalLoaded ? `在线 ${extSvcSum.online ?? 0} / ${extSvcSum.enabled ?? extSvcSum.total ?? 0} · 离线 ${extSvcSum.offline ?? 0} · 停用 ${extSvcSum.disabled ?? 0}` : (extLoading ? '检测中...' : '-') }}</span>
          </div>
          <div class="card-body">
            <div v-if="extLoading && !externalLoaded" class="loading"><span class="spinner"></span>正在探测外部服务...</div>
            <template v-else>
              <div v-if="ext.services_error" class="banner banner-err" style="margin-bottom:10px">外部服务探测失败：{{ ext.services_error }}</div>
              <div v-if="extServices.length" class="ov-ext-list">
                <div v-for="s in extServices.slice(0, 5)" :key="s.id" class="ov-ext-row">
                  <span class="dot" :class="s.state === 'online' ? 'dot-ok' : (s.state === 'disabled' ? 'dot-muted' : 'dot-err')"></span>
                  <b class="small">{{ s.name }}</b>
                  <span class="dim small mono">{{ s.endpoint || '-' }}</span>
                  <span class="small ov-ext-meta">{{ s.state === 'disabled' ? '已停用' : (s.state === 'online' ? `${svcLatency(s)} · ${s.detail || '在线'}` : (s.detail || '离线')) }}</span>
                </div>
                <div v-if="extServices.length > 5" class="dim small" style="margin-top:6px">还有 {{ extServices.length - 5 }} 个外部服务，进入外部接入监控查看全部</div>
              </div>
              <div v-else class="empty small">
                暂无外部接入服务，请先在应用商店「服务订阅」中添加服务实例
                <div class="empty-actions"><router-link class="btn btn-sm btn-primary" :to="{ path: '/appstore', query: { tab: 'services' } }">前往服务订阅</router-link></div>
              </div>
              <div class="ov-ext-foot"><router-link class="btn-link" :to="{ path: '/appstore', query: { tab: 'services' } }">管理服务订阅 →</router-link></div>
            </template>
          </div>
        </div>
      </div>
    </template>
  </template>

  <!-- ==================== 平台自身服务 ==================== -->
  <template v-else-if="group === 'platform'">
    <div class="sub-tabs">
      <button :class="['sub-tab', { active: platformTab === 'infra' }]" data-ptab="infra" @click="platformTab = 'infra'">▣ 基础设施（OpenStack）</button>
      <button :class="['sub-tab', { active: platformTab === 'paas' }]" data-ptab="paas" @click="platformTab = 'paas'">⬢ 容器平台（Kubernetes）</button>
      <button :class="['sub-tab', { active: platformTab === 'services' }]" data-ptab="services" @click="platformTab = 'services'">⚙ 平台服务（中间件与系统服务）</button>
      <button :class="['sub-tab', { active: platformTab === 'prom' }]" data-ptab="prom" @click="platformTab = 'prom'">∿ 指标趋势与抓取（Prometheus）</button>
    </div>

    <!-- 平台 · 基础设施 -->
    <template v-if="platformTab === 'infra'">
      <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载平台监控数据...</div>
      <template v-else>
        <div v-if="layerErr" class="banner banner-err">平台监控加载失败：{{ layerErr }}</div>
        <div v-if="ia.error" class="banner banner-err">OpenStack 数据获取失败：{{ ia.error }}</div>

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
              <div class="card-title"><span class="bar"></span>平台物理主机 {{ iaHost.hostname || '' }}</div>
              <span v-if="!iaHost.error && !iaHost.loading" class="card-hint">
                {{ iaHost.os || '' }} · {{ iaHost.cpu_count || '-' }} 核 · 负载 {{ iaHost.load ? iaHost.load['1'] : '-' }} · 已运行 {{ fmtUptime(iaHost.uptime_seconds || 0) }}
              </span>
            </div>
            <div class="card-body">
              <div v-if="iaHost.error" class="banner banner-err mb-0">平台主机 Agent 不可用：{{ iaHost.error }}</div>
              <div v-else class="gauges mon-gauges">
                <Gauge :value="iaHost.cpu_percent || 0" label="CPU" :sub="`${iaHost.cpu_count || '-'} 核`" />
                <Gauge :value="iaHost.mem ? iaHost.mem.percent : 0" label="内存" :sub="`${fmtBytes(iaHost.mem ? iaHost.mem.used : 0)} / ${fmtBytes(iaHost.mem ? iaHost.mem.total : 0)}`" />
                <Gauge :value="hostDiskRoot.percent || 0" label="根分区 /" :sub="`${fmtBytes(hostDiskRoot.used || 0)} / ${fmtBytes(hostDiskRoot.total || 0)}`" />
                <Gauge :value="hostDiskData.percent || 0" label="数据分区 /data" :sub="`${fmtBytes(hostDiskData.used || 0)} / ${fmtBytes(hostDiskData.total || 0)}`" />
                <Gauge :value="iaHost.swap ? iaHost.swap.percent : 0" label="Swap" :sub="`${fmtBytes(iaHost.swap ? iaHost.swap.used : 0)} / ${fmtBytes(iaHost.swap ? iaHost.swap.total : 0)}`" />
              </div>
              <div class="host-mini-foot">
                <router-link class="btn-link" to="/iaas/hosts">管理物理主机配置 →</router-link>
                <span class="dim small" style="margin-left:8px">外部接入主机请在「外部接入服务 → 外部物理主机」查看</span>
              </div>
            </div>
          </div>
        </div>

        <div v-if="platformHostTrendCards.length" class="grid grid-2" style="margin-top:16px">
          <div v-for="c in platformHostTrendCards" :key="c.key" class="card">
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
          <div class="card-body"><div class="empty small">暂无平台主机采样趋势数据（等待采样器写入 host_cpu / host_mem / host_disk_root）</div></div>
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

    <!-- 平台 · 容器平台 -->
    <template v-else-if="platformTab === 'paas'">
      <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载平台监控数据...</div>
      <template v-else>
        <div v-if="layerErr" class="banner banner-err">平台监控加载失败：{{ layerErr }}</div>
        <div v-if="pa.error" class="banner banner-err">Kubernetes 数据获取失败：{{ pa.error }}</div>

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

    <!-- 平台 · 平台服务 -->
    <template v-else-if="platformTab === 'services'">
      <div v-if="loading && !layersLoaded" class="loading"><span class="spinner"></span>加载平台监控数据...</div>
      <template v-else>
        <div v-if="layerErr" class="banner banner-err">平台监控加载失败：{{ layerErr }}</div>

        <div class="svc-kpis mon-kpis">
          <div class="kpi"><div class="kpi-ico">⚙</div><div><div class="kpi-val">{{ sd.active ?? '-' }}<small style="font-size:13px"> / {{ sd.total ?? '-' }}</small></div><div class="kpi-label">系统服务正常</div></div></div>
          <div class="kpi"><div class="kpi-ico">⛁</div><div><div class="kpi-val">{{ md.threads_connected ?? '-' }}</div><div class="kpi-label">MariaDB 连接 · QPS {{ md.qps ?? '-' }}</div></div></div>
          <div class="kpi"><div class="kpi-ico">⇄</div><div><div class="kpi-val">{{ rmq.queues_count ?? '-' }}</div><div class="kpi-label">RabbitMQ 队列 · {{ rmq.messages ?? 0 }} 消息</div></div></div>
          <div class="kpi"><div class="kpi-ico">▤</div><div><div class="kpi-val">{{ mc.hit_rate ?? '-' }}%</div><div class="kpi-label">Memcached 命中率</div></div></div>
          <div class="kpi"><div class="kpi-ico">⬡</div><div><div class="kpi-val">{{ ovsBridges.length }}</div><div class="kpi-label">OVS 网桥 · {{ ovsPortTotal }} 端口</div></div></div>
          <div class="kpi"><div class="kpi-ico">≋</div><div><div class="kpi-val">{{ ovsFlowTotal }}</div><div class="kpi-label">OVS 流表</div></div></div>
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
              <div class="card-title"><span class="bar"></span>Open vSwitch 网络</div>
              <span class="card-hint">{{ ovs.version || '' }} · {{ ovsBridges.length }} 网桥 / {{ ovsPortTotal }} 端口 / {{ ovsFlowTotal }} 流表</span>
            </div>
            <div class="card-body">
              <div v-if="ovs.error" class="banner banner-err mb-0">OVS 信息获取失败：{{ ovs.error }}</div>
              <div v-else-if="ovsBridges.length" class="stat-grid">
                <div v-for="b in ovsBridges" :key="b.name">
                  <span class="dim small">网桥 {{ b.name }}</span>
                  <b>{{ b.flows ?? 0 }} 条流表 · {{ (b.ports || []).length }} 端口</b>
                </div>
              </div>
              <div v-else class="empty small">未检测到 OVS 网桥</div>
              <div class="hint-box" style="margin:12px 0 0">
                平台内置 MariaDB / RabbitMQ / Memcached / 系统服务属于平台自身监控；外部订阅服务请前往「外部接入服务 → 外部接入服务」查看连通性探测。
              </div>
            </div>
          </div>
        </div>

        <template v-if="saTrendCards.length">
          <div class="sec-title" style="margin:18px 0 10px">平台中间件指标采样趋势</div>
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

    <!-- 平台 · Prometheus -->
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

  <!-- ==================== 外部接入服务 ==================== -->
  <template v-else>
    <div class="sub-tabs">
      <button :class="['sub-tab', { active: externalTab === 'hosts' }]" data-etab="hosts" @click="externalTab = 'hosts'">▥ 外部物理主机</button>
      <button :class="['sub-tab', { active: externalTab === 'services' }]" data-etab="services" @click="externalTab = 'services'">▦ 外部接入服务</button>
    </div>

    <div v-if="extErr" class="banner banner-err">外部接入监控加载失败：{{ extErr }}</div>

    <!-- 外部 · 物理主机 -->
    <template v-if="externalTab === 'hosts'">
      <div class="hint-box ext-note">
        <span>仅监控通过物理主机页纳管的外部主机；平台默认主机{{ ext.platform_host_count ? `（${ext.platform_host_count} 台）` : '' }}自动归入「平台自身服务 → 基础设施」。外部主机 Agent 需提供 <code>/host/overview</code> 接口。</span>
        <router-link class="btn btn-sm" to="/iaas/hosts">管理 / 批量导入主机 →</router-link>
      </div>
      <div v-if="extLoading && !externalLoaded" class="loading"><span class="spinner"></span>正在探测外部物理主机...</div>
      <template v-else>
        <div v-if="ext.hosts_error" class="banner banner-err">外部主机探测失败：{{ ext.hosts_error }}</div>
        <div class="svc-kpis ext-kpis">
          <div class="kpi"><div class="kpi-ico">▥</div><div><div class="kpi-val">{{ extHostSum.total ?? 0 }}</div><div class="kpi-label">外部主机总数</div></div></div>
          <div class="kpi"><div class="kpi-ico">●</div><div><div class="kpi-val">{{ extHostSum.online ?? 0 }}</div><div class="kpi-label">在线</div></div></div>
          <div class="kpi"><div class="kpi-ico">○</div><div><div class="kpi-val">{{ extHostSum.offline ?? 0 }}</div><div class="kpi-label">离线</div></div></div>
          <div class="kpi"><div class="kpi-ico">⏸</div><div><div class="kpi-val">{{ extHostSum.disabled ?? 0 }}</div><div class="kpi-label">已停用</div></div></div>
          <div class="kpi"><div class="kpi-ico">◔</div><div><div class="kpi-val">{{ extHostSum.cpu_avg ?? 0 }}%</div><div class="kpi-label">平均 CPU · 内存 {{ extHostSum.mem_avg ?? 0 }}% · 磁盘 {{ extHostSum.disk_avg ?? 0 }}%</div></div></div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#2dd4bf,#0d9488)"></span>外部物理主机实时监控</div>
            <span class="card-hint">显示 {{ filteredExtHosts.length }} / {{ extHosts.length }} 台{{ extHostSum.latency_avg ? ` · 平均探测延迟 ${extHostSum.latency_avg} ms` : '' }}</span>
          </div>
          <div class="card-body">
            <div class="filters">
              <input v-model="extHostKw" type="search" placeholder="搜索主机名称 / 地址 / 系统" />
              <select v-model="extHostStatus">
                <option value="">全部状态</option>
                <option value="online">在线</option>
                <option value="offline">离线</option>
                <option value="disabled">已停用</option>
              </select>
              <button v-if="extHostKw || extHostStatus" class="btn-link" @click="extHostKw = ''; extHostStatus = ''">清空筛选</button>
            </div>
          </div>
          <div class="card-body no-pad">
            <DataTable :columns="iaHostCols" :rows="filteredExtHosts" empty="暂无外部接入主机，可在物理主机页添加或批量导入（平台默认主机不计入）" />
          </div>
        </div>

        <template v-if="externalHostTrendCards.length">
          <div class="sec-title" style="margin:18px 0 10px">外部主机资源趋势</div>
          <div class="grid grid-2">
            <div v-for="c in externalHostTrendCards" :key="c.key" class="card">
              <div class="card-head">
                <div class="card-title"><span class="bar"></span>{{ c.title }}</div>
                <span class="card-hint">
                  <span v-for="l in c.lines" :key="l.name" style="margin-left:8px"><i class="m-swatch" :style="{ display: 'inline-block', background: l.color, marginRight: '4px' }"></i>{{ l.name }}</span>
                </span>
              </div>
              <div class="card-body"><LineChart :series="c.lines" :pct="c.pct" :height="165" /></div>
            </div>
          </div>
        </template>
        <div v-else-if="extHosts.length" class="card" style="margin-top:16px">
          <div class="card-body"><div class="empty small">暂无外部主机采样趋势（等待采样器写入 host_&lt;主机ID&gt;_cpu/mem/disk 指标）</div></div>
        </div>
      </template>
    </template>

    <!-- 外部 · 接入服务 -->
    <template v-else>
      <div class="hint-box ext-note">
        <span>监控对象来自「应用商店 → 服务订阅」中的外部服务实例；每 30 秒自动并发探测连通性，不包含平台自身 MariaDB / RabbitMQ / Memcached 等内置组件。</span>
        <router-link class="btn btn-sm" :to="{ path: '/appstore', query: { tab: 'services' } }">管理服务订阅 →</router-link>
      </div>
      <div v-if="extLoading && !externalLoaded" class="loading"><span class="spinner"></span>正在探测外部服务...</div>
      <template v-else>
        <div v-if="ext.services_error" class="banner banner-err">外部服务探测失败：{{ ext.services_error }}</div>
        <div class="svc-kpis ext-kpis">
          <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-val">{{ extSvcSum.total ?? 0 }}</div><div class="kpi-label">外部服务总数</div></div></div>
          <div class="kpi"><div class="kpi-ico">●</div><div><div class="kpi-val">{{ extSvcSum.online ?? 0 }}</div><div class="kpi-label">在线</div></div></div>
          <div class="kpi"><div class="kpi-ico">○</div><div><div class="kpi-val">{{ extSvcSum.offline ?? 0 }}</div><div class="kpi-label">离线</div></div></div>
          <div class="kpi"><div class="kpi-ico">⏸</div><div><div class="kpi-val">{{ extSvcSum.disabled ?? 0 }}</div><div class="kpi-label">已停用</div></div></div>
          <div class="kpi"><div class="kpi-ico">⚡</div><div><div class="kpi-val">{{ extSvcSum.latency_avg ?? 0 }} ms</div><div class="kpi-label">平均探测延迟</div></div></div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#fbbf24,#f59e0b)"></span>外部接入服务连通性监控</div>
            <span class="card-hint">显示 {{ filteredExtServices.length }} / {{ extServices.length }} 项 · 检测更新 {{ ext.generated_at || '-' }}</span>
          </div>
          <div class="card-body">
            <div class="filters">
              <input v-model="extSvcKw" type="search" placeholder="搜索服务名称 / 地址 / 项目" />
              <select v-model="extSvcType">
                <option value="">全部类型</option>
                <option v-for="t in extSvcTypes" :key="t.value" :value="t.value">{{ t.label }}</option>
              </select>
              <select v-model="extSvcStatus">
                <option value="">全部状态</option>
                <option value="online">在线</option>
                <option value="offline">离线</option>
                <option value="disabled">已停用</option>
              </select>
              <button v-if="extSvcKw || extSvcType || extSvcStatus" class="btn-link" @click="extSvcKw = ''; extSvcType = ''; extSvcStatus = ''">清空筛选</button>
            </div>
            <div v-if="extSvcCategoryList.length" class="cat-chips">
              <span v-for="c in extSvcCategoryList" :key="c.key" class="cat-chip">{{ c.name }} <b>{{ c.online }}</b>/{{ c.total }}</span>
            </div>
          </div>
          <div class="card-body no-pad" @click="onExtSvcAction">
            <DataTable :columns="extSvcCols" :rows="filteredExtServices" empty="暂无外部接入服务，请先在应用商店「服务订阅」中添加" />
          </div>
        </div>
      </template>
    </template>
  </template>
</template>

<style scoped>
.mon-groups { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
.mon-group {
  display: flex; align-items: center; gap: 10px; text-align: left; padding: 10px 12px;
  background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
  color: var(--muted); cursor: pointer; font-family: inherit; min-width: 0; transition: border-color .15s, background .15s;
}
.mon-group:hover { border-color: var(--primary); color: var(--text); }
.mon-group.active { border-color: var(--primary); background: var(--primary-soft, rgba(59, 130, 246, .12)); color: var(--text); box-shadow: inset 0 0 0 1px rgba(59, 130, 246, .22); }
.mg-ico { font-size: 17px; width: 30px; height: 30px; display: inline-flex; align-items: center; justify-content: center; border-radius: 8px; background: var(--panel-2); flex: none; }
.mon-group.active .mg-ico { color: var(--primary); }
.mg-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.mg-text b { font-size: 13.5px; color: var(--text); }
.mg-text small { font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.mg-badge { margin-left: auto; font-size: 11px; padding: 2px 8px; border-radius: 999px; background: rgba(34, 197, 94, .14); color: #4ade80; border: 1px solid rgba(34, 197, 94, .28); white-space: nowrap; flex: none; }
.mg-badge.warn { background: rgba(245, 158, 11, .14); color: #fbbf24; border-color: rgba(245, 158, 11, .3); }
.mon-breadcrumb { font-size: 12px; color: var(--muted); margin-right: 6px; }
.sub-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
.sub-tab { background: transparent; border: 1px solid var(--border); color: var(--muted); padding: 6px 11px; border-radius: 8px; cursor: pointer; font-size: 12.5px; font-family: inherit; }
.sub-tab:hover { color: var(--text); border-color: var(--primary); }
.sub-tab.active { background: var(--primary-soft, rgba(59, 130, 246, .15)); color: var(--primary); border-color: var(--primary); font-weight: 600; }

.ov-kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; margin-bottom: 6px; }
.ov-kpi {
  background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px;
  text-align: left; cursor: pointer; display: flex; flex-direction: column; gap: 5px; color: var(--text);
  font-family: inherit; min-width: 0; transition: border-color .15s, transform .15s;
}
.ov-kpi:hover { border-color: var(--primary); transform: translateY(-1px); }
.ov-kpi-top { display: flex; align-items: center; gap: 7px; min-width: 0; }
.ov-kpi-ico { width: 25px; height: 25px; border-radius: 7px; display: inline-flex; align-items: center; justify-content: center; font-size: 13px; flex: none; }
.ov-kpi-label { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ov-kpi-val { font-size: 21px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.2; }
.ov-kpi-sub { font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

.sec-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 12px; margin: 18px 0 10px; flex-wrap: wrap; }
.ov-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.ov-card {
  background: var(--panel); border: 1px solid var(--border); border-left: 3px solid var(--border); border-radius: 10px;
  padding: 12px; cursor: pointer; display: flex; flex-direction: column; gap: 8px; min-width: 0; transition: border-color .15s, transform .15s;
}
.ov-card:hover { border-color: var(--primary); transform: translateY(-1px); }
.ov-card.state-ok { border-left-color: #22c55e; }
.ov-card.state-warn { border-left-color: #f59e0b; }
.ov-card.state-err { border-left-color: #ef4444; }
.ov-card.state-muted { border-left-color: #64748b; }
.ov-card-head { display: flex; align-items: center; gap: 6px; min-width: 0; }
.ov-card-head b { font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ov-ico { flex: none; width: 22px; text-align: center; opacity: .85; }
.ov-status { margin-left: auto; font-size: 11px; padding: 2px 7px; border-radius: 999px; white-space: nowrap; flex: none; }
.st-ok { background: rgba(34, 197, 94, .14); color: #4ade80; }
.st-warn { background: rgba(245, 158, 11, .14); color: #fbbf24; }
.st-err { background: rgba(239, 68, 68, .14); color: #f87171; }
.st-muted { background: rgba(148, 163, 184, .14); color: #94a3b8; }
.ov-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.ov-metrics > div { display: flex; flex-direction: column; gap: 1px; padding: 5px 7px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel-2); min-width: 0; }
.ov-metrics b { font-size: 12.5px; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ov-no-metric { padding: 5px 0; }
.ov-hint { font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

.ov-ext-list { border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.ov-ext-row { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-bottom: 1px solid var(--border); min-width: 0; font-size: 12px; }
.ov-ext-row:last-child { border-bottom: none; }
.ov-ext-row b { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 26%; flex: none; }
.ov-ext-row .mono { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 32%; }
.ov-ext-meta { margin-left: auto; text-align: right; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 48%; }
.ov-ext-foot { margin-top: 10px; }
.empty-actions { margin-top: 8px; display: flex; gap: 8px; justify-content: center; flex-wrap: wrap; }
.dot-muted { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: var(--dim, #64748b); flex: none; }
.text-err { color: #f87171; }

.mon-kpis { grid-template-columns: repeat(6, 1fr); }
.ext-kpis { grid-template-columns: repeat(5, minmax(0, 1fr)); }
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
.host-mini-foot { margin-top: 10px; display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.filters { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.filters input[type="search"] { width: 240px; }
.filters select { min-width: 126px; }
.cat-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
.cat-chip { font-size: 11.5px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border); background: var(--panel-2); color: var(--muted); }
.cat-chip b { color: #4ade80; }
.hint-box { background: rgba(59, 130, 246, .08); border: 1px solid rgba(59, 130, 246, .25); border-radius: 9px; padding: 9px 12px; font-size: 12px; line-height: 1.7; color: var(--muted); margin-bottom: 12px; }
.hint-box code { color: var(--cyan); }
.ext-note { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.ext-note > span { flex: 1; min-width: 240px; }
.ext-note .btn { flex: none; }

@media (max-width: 1250px) {
  .mon-kpis { grid-template-columns: repeat(3, 1fr); }
  .ext-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .ov-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .ov-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 900px) {
  .mon-groups { grid-template-columns: 1fr; }
  .mg-text small { display: none; }
}
@media (max-width: 760px) {
  .mon-kpis, .ext-kpis, .ov-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .ov-grid { grid-template-columns: 1fr; }
  .filters input[type="search"] { width: 100%; }
}
</style>
