<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { fmtBytes } from '../utils';
import { translate as tr } from '../i18n';
import LineChart from '../components/LineChart.vue';

const NODE_W = 190;
const NODE_H = 68;
const COL_X = [112, 392, 672, 952];
const VIEW_W = 1064;
const TOP = 44;
const HEAD_H = 20;
const ROW_H = 94;

const data = ref(null);
const loading = ref(true);
const refreshing = ref(false);
const manualRefreshing = ref(false);
const error = ref('');
const paused = ref(false);
const selected = ref(null);
const hover = ref(null);
let timer = null;
let alive = true;

async function load(manual = false) {
  if (!manual && paused.value) return;
  if (refreshing.value) return;
  refreshing.value = true;
  if (manual) manualRefreshing.value = true;
  try {
    const d = await api('/api/iaas/topology');
    if (!alive) return;
    data.value = d;
    error.value = '';
    if (selected.value) {
      const list = selected.value.kind === 'node' ? (d.nodes || []) : (d.links || []);
      if (!list.some(x => x.id === selected.value.id)) selected.value = null;
    }
  } catch (e) {
    if (!alive) return;
    const msg = (e && e.message) || String(e);
    if (!data.value) error.value = msg;
    else if (manual) toast('刷新拓扑失败：' + msg, 'err');
  } finally {
    refreshing.value = false;
    if (manual) manualRefreshing.value = false;
    loading.value = false;
  }
}

function togglePause() {
  paused.value = !paused.value;
  if (!paused.value) load(true);
}

onMounted(() => {
  load(true);
  timer = setInterval(() => load(false), 3000);
});
onBeforeUnmount(() => {
  alive = false;
  clearInterval(timer);
});

/* ---------------- 格式化 ---------------- */
function fmtBps(v) {
  v = Number(v) || 0;
  if (v < 1000) return v.toFixed(0) + ' bps';
  if (v < 1e6) return (v / 1e3).toFixed(v < 1e4 ? 1 : 0) + ' Kbps';
  if (v < 1e9) return (v / 1e6).toFixed(v < 1e7 ? 2 : 1) + ' Mbps';
  return (v / 1e9).toFixed(2) + ' Gbps';
}

function fmtChart(v) {
  v = Number(v) || 0;
  if (v >= 1e9) return (v / 1e9).toFixed(1) + 'G';
  if (v >= 1e6) return (v / 1e6).toFixed(1) + 'M';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
  return v.toFixed(0);
}

function trunc(s, n) {
  s = String(s == null ? '' : s);
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
}

const summary = computed(() => (data.value && data.value.summary) || null);
const issues = computed(() => (data.value && data.value.issues) || []);
const talkers = computed(() => (data.value && data.value.talkers) || []);

const updatedText = computed(() => {
  const ts = summary.value && summary.value.timestamp;
  if (!ts) return '-';
  const d = new Date(ts);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
});

const sourceText = computed(() => {
  const s = summary.value;
  if (!s) return '-';
  if (!s.traffic_available) return tr('不可用');
  return s.traffic_source === 'ovs' ? tr('Open vSwitch 实时统计') : String(s.traffic_source);
});

const trendSeries = computed(() => {
  const h = (data.value && data.value.history) || [];
  return [
    { name: tr('接收'), color: '#22d3ee', points: h.map(x => [x.t, x.rx]) },
    { name: tr('发送'), color: '#34d399', points: h.map(x => [x.t, x.tx]) },
  ];
});

/* ---------------- 节点/链路语义 ---------------- */
const KIND_LABEL = { external: '外部网络', tenant: '租户网络', router: '路由', vm: '虚拟机' };
const KIND_ICON = { external: '⇄', tenant: '⬡', router: '⇄', vm: '▣' };
const LINK_LABEL = { instance: '实例端口', router_interface: '路由接口', router_gateway: '路由网关', floating_ip: '浮动 IP' };

function nodeKind(n) {
  if (!n) return 'vm';
  if (n.type === 'network') return n.kind === 'external' ? 'external' : 'tenant';
  if (n.type === 'router') return 'router';
  return 'vm';
}
function nodeTypeLabel(n) { return tr(KIND_LABEL[nodeKind(n)] || '节点'); }
function linkTypeLabel(l) { return tr(LINK_LABEL[l && l.type] || '链路'); }

function statusTone(st) {
  const u = String(st || '').toUpperCase();
  if (u === 'ACTIVE' || u === 'UP') return 'ok';
  if (u === 'DOWN' || u === 'ERROR') return 'err';
  if (u === 'SHUTOFF' || u === 'PAUSED' || u === 'SUSPENDED') return 'warn';
  return 'muted';
}
function linkTone(l) {
  if (String(l.status || '').toUpperCase() !== 'ACTIVE' || l.admin_state_up === false) return 'down';
  if (l.type === 'floating_ip') return 'fip';
  if (l.type === 'router_interface' || l.type === 'router_gateway') return 'router';
  return 'instance';
}
function linkColor(l) {
  const t = linkTone(l);
  if (t === 'down') return '#ef4444';
  if (t === 'fip') return '#f59e0b';
  if (t === 'router') return '#a78bfa';
  return '#3b82f6';
}

function nodeSub(n) {
  const d = n.data || {};
  if (n.type === 'network') {
    const cidr = d.cidr || tr('无子网');
    return trunc(cidr, 24);
  }
  if (n.type === 'router') {
    const ip = d.gateway && d.gateway.ip;
    if (ip) return trunc(tr('网关') + ' ' + ip, 23);
    return tr(d.distributed ? '分布式路由' : '未配置外部网关');
  }
  const ips = d.fixed_ips || [];
  const fips = d.floating_ips || [];
  return trunc(ips[0] || fips[0] || tr('无 IP'), 24);
}

function linkText(l) {
  const v = String(l.label || '').trim();
  if (v && !/[\u4e00-\u9fff]/.test(v)) return v;
  if (l.type === 'floating_ip') return l.floating_ip || 'floating_ip';
  if (l.type === 'router_interface') return tr('路由接口');
  if (l.type === 'router_gateway') return tr('路由网关');
  if (l.type === 'instance') return tr('实例端口');
  return v || tr('链路');
}

function flowStyle(l, dir) {
  const bps = Number(dir === 'rx' ? l.rx_bps : l.tx_bps) || 0;
  const speed = Math.max(0.5, 1.55 - Math.min(1.05, Math.log10(1 + bps / 800) / 5.2));
  return {
    stroke: dir === 'rx' ? '#22d3ee' : '#34d399',
    strokeWidth: l.primary ? (bps > 2e6 ? 3.2 : bps > 2e5 ? 2.6 : 2.1) : 1.8,
    opacity: bps > 5e6 ? 0.95 : bps > 5e5 ? 0.82 : 0.66,
    animationDuration: speed.toFixed(2) + 's',
  };
}

/* ---------------- 拓扑布局 ---------------- */
const layout = computed(() => {
  const d = data.value;
  if (!d) return { nodes: [], links: [], width: VIEW_W, height: 360 };
  const byId = {};
  (d.nodes || []).forEach(n => { byId[n.id] = n; });
  const linkTypes = {};
  (d.links || []).forEach(l => {
    if (l.type === 'floating_ip') return;
    (linkTypes[l.source] = linkTypes[l.source] || []).push(l);
    (linkTypes[l.target] = linkTypes[l.target] || []).push(l);
  });

  const directExternal = node => {
    if (node.type !== 'instance') return false;
    const inst = (linkTypes[node.id] || []).filter(l => l.type === 'instance');
    if (!inst.length) return false;
    return inst.every(l => {
      const other = byId[l.source === node.id ? l.target : l.source];
      return other && other.type === 'network' && other.kind === 'external';
    });
  };

  const cols = [[], [], [], []];
  (d.nodes || []).forEach(n => {
    let ci;
    if (n.type === 'network') ci = n.kind === 'external' ? 0 : 2;
    else if (n.type === 'router') ci = 1;
    else ci = directExternal(n) ? 1 : 3;
    cols[ci].push(n);
  });
  const rank = { router: 0, instance: 1 };
  cols[1].sort((a, b) => (rank[a.type] ?? 2) - (rank[b.type] ?? 2) || String(a.name).localeCompare(String(b.name)));
  [0, 2, 3].forEach(ci => cols[ci].sort((a, b) => String(a.name).localeCompare(String(b.name))));

  const maxRows = Math.max(1, ...cols.map(c => c.length));
  const pos = {};
  cols.forEach((list, ci) => {
    list.forEach((n, i) => {
      pos[n.id] = { x: COL_X[ci], y: TOP + HEAD_H + (i + 0.5) * ROW_H, col: ci };
    });
  });
  const hasFloating = (d.links || []).some(l => l.type === 'floating_ip');
  const height = TOP + HEAD_H + maxRows * ROW_H + 16 + (hasFloating ? 62 : 0);

  const edge = (from, to) => {
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const hw = NODE_W / 2 + 5;
    const hh = NODE_H / 2 + 5;
    const k = Math.min(1, 1 / Math.max(Math.abs(dx) / hw, Math.abs(dy) / hh, 0.0001));
    return { x: from.x + dx * k, y: from.y + dy * k };
  };

  const links = (d.links || []).map(l => {
    const s = pos[l.source];
    const t = pos[l.target];
    if (!s || !t) return { ...l, path: '', visible: false, labelX: 0, labelY: 0, midX: 0, midY: 0 };
    const p1 = edge(s, t);
    const p2 = edge(t, s);
    let path, midX, midY, labelX, labelY;
    if (l.type === 'floating_ip') {
      const cy1 = height - 30;
      const cy2 = height - 30;
      path = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${p1.x.toFixed(1)} ${cy1}, ${p2.x.toFixed(1)} ${cy2}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
      midX = (p1.x + p2.x) / 2;
      midY = 0.125 * p1.y + 0.375 * cy1 + 0.375 * cy2 + 0.125 * p2.y;
      labelX = midX;
      labelY = midY - 6;
    } else {
      const mx = (p1.x + p2.x) / 2;
      path = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${mx.toFixed(1)} ${p1.y.toFixed(1)}, ${mx.toFixed(1)} ${p2.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
      midX = mx;
      midY = (p1.y + p2.y) / 2;
      labelX = midX;
      labelY = midY - 6;
    }
    return { ...l, path, visible: true, labelX, labelY, midX, midY };
  });

  const nodes = (d.nodes || []).map(n => ({
    ...n,
    ...(pos[n.id] || { x: 0, y: 0 }),
    kindKey: nodeKind(n),
    tone: statusTone(n.status),
  }));
  return { nodes, links, width: VIEW_W, height };
});

const columnHeaders = computed(() => [
  { x: COL_X[0], text: tr('外部网络') },
  { x: COL_X[1], text: tr('路由 / 直连实例') },
  { x: COL_X[2], text: tr('租户网络') },
  { x: COL_X[3], text: tr('虚拟机实例') },
]);

/* ---------------- 选择与高亮 ---------------- */
const nodeMap = computed(() => {
  const m = {};
  if (data.value) (data.value.nodes || []).forEach(n => { m[n.id] = n; });
  return m;
});

const selectedNode = computed(() => {
  if (!selected.value || selected.value.kind !== 'node' || !data.value) return null;
  return (data.value.nodes || []).find(n => n.id === selected.value.id) || null;
});
const selectedLink = computed(() => {
  if (!selected.value || selected.value.kind !== 'link' || !data.value) return null;
  return (data.value.links || []).find(l => l.id === selected.value.id) || null;
});
const selectedLinkInfo = computed(() => {
  const l = selectedLink.value;
  if (!l) return null;
  return {
    ...l,
    sourceNode: nodeMap.value[l.source] || null,
    targetNode: nodeMap.value[l.target] || null,
  };
});

const relatedLinks = computed(() => {
  const n = selectedNode.value;
  if (!n || !data.value) return [];
  return (data.value.links || [])
    .filter(l => l.source === n.id || l.target === n.id)
    .map(l => ({
      ...l,
      peer: nodeMap.value[l.source === n.id ? l.target : l.source] || null,
    }));
});

const highlight = computed(() => {
  const f = hover.value || selected.value;
  if (!f || !data.value) return null;
  if (f.kind === 'link') {
    const l = (data.value.links || []).find(x => x.id === f.id);
    if (!l) return null;
    return { links: new Set([l.id]), nodes: new Set([l.source, l.target]) };
  }
  const links = new Set();
  const nodes = new Set([f.id]);
  (data.value.links || []).forEach(l => {
    if (l.source === f.id || l.target === f.id) {
      links.add(l.id);
      nodes.add(l.source);
      nodes.add(l.target);
    }
  });
  return { links, nodes };
});

function selectNode(id) { selected.value = { kind: 'node', id }; }
function selectLink(id) { selected.value = { kind: 'link', id }; }
function linkIsSelected(l) { return selected.value && selected.value.kind === 'link' && selected.value.id === l.id; }
function nodeIsSelected(n) { return selected.value && selected.value.kind === 'node' && selected.value.id === n.id; }
function linkAlive(l) { return (Number(l.rx_bps) || 0) + (Number(l.tx_bps) || 0) > 0; }
</script>

<template>
  <div class="topo-page">
    <div class="topo-toolbar">
      <div class="live-state" :class="{ paused }">
        <span class="pulse"></span>
        <span class="live-text">{{ paused ? '自动刷新已暂停' : '实时监控中' }}</span>
        <span class="dim">· 每 3 秒采样 OVS 端口流量</span>
      </div>
      <div class="toolbar-actions">
        <span v-if="summary" class="updated-at">更新于 {{ updatedText }}</span>
        <button class="btn btn-sm" @click="togglePause">{{ paused ? '继续刷新' : '暂停刷新' }}</button>
        <button class="btn btn-sm btn-primary" :disabled="manualRefreshing" @click="load(true)">
          {{ manualRefreshing ? '刷新中...' : '↻ 刷新拓扑' }}
        </button>
      </div>
    </div>

    <div v-if="loading && !data" class="topo-state">
      <span class="spinner"></span>
      <span>正在发现 OpenStack 网络拓扑...</span>
    </div>

    <div v-else-if="error && !data" class="topo-state err">
      <b>网络拓扑加载失败</b>
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-primary" @click="load(true)">重试</button>
    </div>

    <template v-else-if="data">
      <div v-if="summary" class="topo-kpis">
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">网络</span>
            <span class="kpi-ico ico-cyan">⬡</span>
          </div>
          <div class="kpi-value">{{ summary.networks }}</div>
          <div class="kpi-sub">外部 {{ summary.external_networks }} · 租户 {{ summary.tenant_networks }}</div>
        </div>
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">路由</span>
            <span class="kpi-ico ico-purple">⇄</span>
          </div>
          <div class="kpi-value">{{ summary.routers }}</div>
          <div class="kpi-sub">发现端口 <b>{{ summary.ports }}</b></div>
        </div>
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">运行实例</span>
            <span class="kpi-ico ico-blue">▣</span>
          </div>
          <div class="kpi-value">{{ summary.instances_up }}<small> / {{ summary.instances }}</small></div>
          <div class="kpi-sub">实例端口按 OVS 映射</div>
        </div>
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">拓扑链路</span>
            <span class="kpi-ico ico-green">⇢</span>
          </div>
          <div class="kpi-value">{{ summary.links }}</div>
          <div class="kpi-sub">活跃链路 <b>{{ summary.active_links }}</b></div>
        </div>
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">实例接收速率</span>
            <span class="kpi-ico ico-cyan">↓</span>
          </div>
          <div class="kpi-value kpi-rate rx">{{ fmtBps(summary.rx_bps) }}</div>
          <div class="kpi-sub">{{ summary.traffic_available ? 'OVS 实时接口统计' : '流量采集不可用' }}</div>
        </div>
        <div class="topo-kpi">
          <div class="kpi-top">
            <span class="kpi-label">实例发送速率</span>
            <span class="kpi-ico ico-green">↑</span>
          </div>
          <div class="kpi-value kpi-rate tx">{{ fmtBps(summary.tx_bps) }}</div>
          <div class="kpi-sub">采样 {{ summary.sample_dt }}s · 接口 <b>{{ summary.interface_count }}</b></div>
        </div>
      </div>

      <div class="topo-grid">
        <div class="topo-canvas">
          <div v-if="!(layout.nodes || []).length" class="topo-empty">
            <b>未发现网络拓扑资源</b>
            <span>请确认 OpenStack Neutron / Nova 已配置且可访问</span>
          </div>
          <template v-else>
            <svg :viewBox="`0 0 ${layout.width} ${layout.height}`" role="img" aria-label="OpenStack network topology">
              <defs>
                <pattern id="topoGrid" width="24" height="24" patternUnits="userSpaceOnUse">
                  <circle cx="1.5" cy="1.5" r="1" fill="rgba(148,163,184,.16)" />
                </pattern>
              </defs>
              <rect class="topo-bg" x="0" y="0" :width="layout.width" :height="layout.height" fill="url(#topoGrid)" @click="selected = null" />
              <text
                v-for="c in columnHeaders"
                :key="c.text"
                class="col-head"
                :x="c.x" y="26" text-anchor="middle"
              >{{ c.text }}</text>

              <g
                v-for="l in layout.links"
                :key="l.id"
                v-show="l.visible"
                class="topo-link"
                :class="[
                  'tone-' + linkTone(l),
                  {
                    selected: linkIsSelected(l),
                    hi: highlight && highlight.links.has(l.id),
                    dim: highlight && !highlight.links.has(l.id),
                  },
                ]"
                @click.stop="selectLink(l.id)"
                @mouseenter="hover = { kind: 'link', id: l.id }"
                @mouseleave="hover = null"
              >
                <path class="link-hit" :d="l.path" />
                <path class="link-base" :d="l.path" :style="{ stroke: linkColor(l) }" />
                <path
                  v-if="Number(l.rx_bps) > 0"
                  class="link-flow rx"
                  :d="l.path"
                  :style="flowStyle(l, 'rx')"
                />
                <path
                  v-if="Number(l.tx_bps) > 0"
                  class="link-flow tx"
                  :d="l.path"
                  :style="flowStyle(l, 'tx')"
                />
                <text class="link-label" :x="l.labelX" :y="l.labelY" text-anchor="middle">{{ linkText(l) }}</text>
                <text
                  v-if="linkAlive(l) || linkIsSelected(l)"
                  class="link-rate"
                  :x="l.midX" :y="l.midY + 13" text-anchor="middle"
                >↓ {{ fmtBps(l.rx_bps) }} ↑ {{ fmtBps(l.tx_bps) }}</text>
              </g>

              <g
                v-for="n in layout.nodes"
                :key="n.id"
                class="topo-node"
                :class="[
                  'k-' + n.kindKey,
                  'tone-' + n.tone,
                  {
                    selected: nodeIsSelected(n),
                    hi: highlight && highlight.nodes.has(n.id),
                    dim: highlight && !highlight.nodes.has(n.id),
                  },
                ]"
                :transform="`translate(${n.x - NODE_W / 2}, ${n.y - NODE_H / 2})`"
                @click.stop="selectNode(n.id)"
                @mouseenter="hover = { kind: 'node', id: n.id }"
                @mouseleave="hover = null"
              >
                <rect class="node-bg" :width="NODE_W" :height="NODE_H" rx="11" />
                <rect class="node-accent" x="0" y="12" width="4" :height="NODE_H - 24" rx="2" />
                <circle class="node-ico-bg" cx="27" cy="34" r="15" />
                <text class="node-ico" x="27" y="39" text-anchor="middle">{{ KIND_ICON[n.kindKey] }}</text>
                <text class="node-name" x="50" y="25">{{ trunc(n.name, 16) }}</text>
                <text class="node-sub" x="50" y="42">{{ nodeSub(n) }}</text>
                <text v-if="Number(n.rx_bps) + Number(n.tx_bps) > 0" class="node-rate" x="50" y="58">
                  ↓ {{ fmtBps(n.rx_bps) }} ↑ {{ fmtBps(n.tx_bps) }}
                </text>
                <text v-else class="node-idle" x="50" y="58">{{ tr('空闲') }}</text>
                <circle class="node-dot" :class="n.tone" cx="177" cy="14" r="4" />
              </g>
            </svg>
            <div class="topo-legend">
              <span><i class="lg-dot ext"></i>外部网络</span>
              <span><i class="lg-dot tenant"></i>租户网络</span>
              <span><i class="lg-dot router"></i>路由</span>
              <span><i class="lg-dot vm"></i>虚拟机</span>
              <span class="sep"></span>
              <span><i class="lg-line inst"></i>实例端口</span>
              <span><i class="lg-line router"></i>路由链路</span>
              <span><i class="lg-line fip"></i>浮动 IP</span>
              <span class="sep"></span>
              <span><i class="lg-flow rx"></i>接收流量</span>
              <span><i class="lg-flow tx"></i>发送流量</span>
              <span class="hint">点击节点或链路查看详情</span>
            </div>
          </template>
          <div v-if="summary && !summary.traffic_available" class="canvas-warn">
            实时流量采集不可用：{{ summary.traffic_source === 'none' ? '无法连接主机 Agent 或 OVS 统计不可用' : summary.traffic_source }}
          </div>
        </div>

        <aside class="topo-side">
          <template v-if="!selected">
            <div class="side-card">
              <div class="side-title"><span class="bar"></span>发现摘要</div>
              <div class="sum-grid">
                <div><span>采集来源</span><b>{{ sourceText }}</b></div>
                <div><span>采样接口</span><b>{{ summary.interface_count }}</b></div>
                <div><span>拓扑端口</span><b>{{ summary.ports }}</b></div>
                <div><span>更新时间</span><b>{{ updatedText }}</b></div>
              </div>
            </div>

            <div class="side-card">
              <div class="side-head">
                <div class="side-title"><span class="bar"></span>实时流量趋势</div>
                <span class="side-hint">实例端口 · bps</span>
              </div>
              <LineChart
                :series="trendSeries"
                :height="132"
                :fmt="fmtChart"
                :min-top="2000"
                empty="等待流量采样..."
              />
            </div>

            <div class="side-card">
              <div class="side-head">
                <div class="side-title"><span class="bar"></span>活跃链路 Top</div>
                <span class="side-hint">{{ talkers.length }} 条</span>
              </div>
              <div v-if="!talkers.length" class="side-empty">
                当前无活跃流量，触发网络访问后将实时显示
              </div>
              <div v-else class="talker-list">
                <button v-for="(t, i) in talkers" :key="t.id" class="talker" @click="selectLink(t.id)">
                  <span class="talker-rank" :class="{ top: i < 3 }">{{ i + 1 }}</span>
                  <span class="talker-main">
                    <b>{{ t.name }}</b>
                    <small>{{ t.label }} · {{ linkTypeLabel({ type: t.type }) }}</small>
                  </span>
                  <span class="talker-rate">
                    <em class="rx">↓ {{ fmtBps(t.rx_bps) }}</em>
                    <em class="tx">↑ {{ fmtBps(t.tx_bps) }}</em>
                  </span>
                </button>
              </div>
            </div>

            <div class="side-card">
              <div class="side-head">
                <div class="side-title"><span class="bar"></span>发现提示</div>
                <span class="badge" :class="issues.length ? 'badge-warn' : 'badge-ok'">
                  {{ issues.length ? issues.length + ' 项异常' : '正常' }}
                </span>
              </div>
              <div v-if="!issues.length" class="issue-ok">✓ 拓扑连接完整，未发现异常</div>
              <div v-else class="issue-list">
                <div v-for="(it, i) in issues" :key="i" class="issue" :class="it.level">
                  <b>{{ it.title }}</b>
                  <span>{{ it.detail }}</span>
                </div>
              </div>
            </div>
          </template>

          <template v-else-if="selectedNode">
            <div class="detail-head">
              <button class="btn btn-sm btn-ghost" @click="selected = null">← 返回概览</button>
              <button class="btn btn-sm btn-ghost" title="清除选择" @click="selected = null">✕</button>
            </div>
            <div class="side-card">
              <div class="detail-title">
                <span class="detail-ico" :class="'k-' + nodeKind(selectedNode)">{{ KIND_ICON[nodeKind(selectedNode)] }}</span>
                <div class="detail-name">
                  <h3>{{ selectedNode.name }}</h3>
                  <p>{{ nodeTypeLabel(selectedNode) }} · <span class="mono">{{ selectedNode.id }}</span></p>
                </div>
                <span class="status-pill" :class="statusTone(selectedNode.status)">{{ selectedNode.status }}</span>
              </div>
              <div class="traffic-panel">
                <div class="tp-cell">
                  <span>接收速率</span>
                  <b class="rx">{{ fmtBps(selectedNode.rx_bps) }}</b>
                  <small>累计 {{ fmtBytes(selectedNode.rx_bytes) }}</small>
                </div>
                <div class="tp-cell">
                  <span>发送速率</span>
                  <b class="tx">{{ fmtBps(selectedNode.tx_bps) }}</b>
                  <small>累计 {{ fmtBytes(selectedNode.tx_bytes) }}</small>
                </div>
              </div>
            </div>

            <div class="side-card">
              <div class="side-title"><span class="bar"></span>基本信息</div>

              <dl v-if="selectedNode.type === 'network'" class="kv">
                <dt>网络类型</dt>
                <dd>{{ selectedNode.kind === 'external' ? '外部网络' : '租户网络' }}</dd>
                <dt>所属项目</dt>
                <dd>{{ selectedNode.data.project || '-' }}<span v-if="!selectedNode.data.project && selectedNode.data.project_id" class="mono dim"> {{ selectedNode.data.project_id.slice(0, 8) }}</span></dd>
                <dt>共享网络</dt>
                <dd>{{ selectedNode.data.shared ? '是' : '否' }}</dd>
                <dt>DHCP</dt>
                <dd>{{ selectedNode.data.dhcp ? '已启用' : '未启用' }}</dd>
                <dt>关联实例</dt>
                <dd>{{ selectedNode.data.instance_count }} 台</dd>
                <dt>路由接口</dt>
                <dd>{{ selectedNode.data.router_count }}</dd>
                <dt>浮动 IP</dt>
                <dd>{{ selectedNode.data.floating_count }}</dd>
              </dl>

              <dl v-else-if="selectedNode.type === 'router'" class="kv">
                <dt>所属项目</dt>
                <dd>{{ selectedNode.data.project || '-' }}</dd>
                <dt>管理状态</dt>
                <dd>{{ selectedNode.data.admin_state_up ? '启用' : '禁用' }}</dd>
                <dt>路由模式</dt>
                <dd>{{ selectedNode.data.distributed ? '分布式' : '集中式' }}</dd>
                <dt>高可用 HA</dt>
                <dd>{{ selectedNode.data.ha ? '是' : '否' }}</dd>
                <dt>外部网关</dt>
                <dd>
                  <template v-if="selectedNode.data.gateway && selectedNode.data.gateway.network">
                    {{ selectedNode.data.gateway.network }}
                    <span v-if="selectedNode.data.gateway.ip" class="mono"> · {{ selectedNode.data.gateway.ip }}</span>
                  </template>
                  <template v-else>未配置外部网关</template>
                </dd>
                <dt>SNAT</dt>
                <dd>{{ selectedNode.data.gateway && selectedNode.data.gateway.network ? (selectedNode.data.enable_snat ? '已启用' : '未启用') : '-' }}</dd>
              </dl>

              <dl v-else class="kv">
                <dt>所属项目</dt>
                <dd>{{ selectedNode.data.project || '-' }}</dd>
                <dt>宿主机</dt>
                <dd>{{ selectedNode.data.host || '-' }}</dd>
                <dt>规格</dt>
                <dd>{{ selectedNode.data.flavor?.vcpus || 0 }} vCPU / {{ selectedNode.data.flavor?.ram || 0 }} MB / {{ selectedNode.data.flavor?.disk || 0 }} GB</dd>
                <dt>镜像</dt>
                <dd>{{ selectedNode.data.image?.name || '-' }}</dd>
                <dt>固定 IP</dt>
                <dd class="mono">{{ (selectedNode.data.fixed_ips || []).join(', ') || '-' }}</dd>
                <dt>浮动 IP</dt>
                <dd class="mono">{{ (selectedNode.data.floating_ips || []).join(', ') || '-' }}</dd>
                <dt>创建时间</dt>
                <dd>{{ selectedNode.data.created || '-' }}</dd>
              </dl>
            </div>

            <div v-if="selectedNode.type === 'network'" class="side-card">
              <div class="side-title"><span class="bar"></span>子网</div>
              <div v-if="!(selectedNode.data.subnets || []).length" class="side-empty">未配置子网</div>
              <div v-else class="mini-list">
                <div v-for="s in selectedNode.data.subnets" :key="s.id" class="mini-item">
                  <b>{{ s.name || '未命名子网' }}</b>
                  <span class="mono">{{ s.cidr }}</span>
                  <small>网关 {{ s.gateway_ip || '-' }}</small>
                </div>
              </div>
            </div>

            <div v-if="selectedNode.type === 'router'" class="side-card">
              <div class="side-title"><span class="bar"></span>路由接口</div>
              <div v-if="!(selectedNode.data.interfaces || []).length" class="side-empty">未发现内部接口</div>
              <div v-else class="mini-list">
                <div v-for="it in selectedNode.data.interfaces" :key="it.port_id" class="mini-item">
                  <b>{{ it.network }}</b>
                  <span class="mono">{{ it.ip || '-' }}<template v-if="it.subnet_cidr"> · {{ it.subnet_cidr }}</template></span>
                  <small>端口 {{ it.port_id.slice(0, 13) }}… · {{ it.status }}</small>
                </div>
              </div>
            </div>

            <div class="side-card">
              <div class="side-title"><span class="bar"></span>关联链路</div>
              <div v-if="!relatedLinks.length" class="side-empty">暂无关联链路</div>
              <div v-else class="rel-list">
                <button v-for="l in relatedLinks" :key="l.id" class="rel-item" @click="selectLink(l.id)">
                  <span class="rel-main">
                    <b>{{ linkTypeLabel(l) }} · {{ linkText(l) }}</b>
                    <small>{{ l.peer ? l.peer.name : '-' }} · {{ l.status }}</small>
                  </span>
                  <span class="rel-rate">
                    <em class="rx">↓ {{ fmtBps(l.rx_bps) }}</em>
                    <em class="tx">↑ {{ fmtBps(l.tx_bps) }}</em>
                  </span>
                </button>
              </div>
            </div>
          </template>

          <template v-else-if="selectedLinkInfo">
            <div class="detail-head">
              <button class="btn btn-sm btn-ghost" @click="selected = null">← 返回概览</button>
              <button class="btn btn-sm btn-ghost" title="清除选择" @click="selected = null">✕</button>
            </div>
            <div class="side-card">
              <div class="detail-title">
                <span class="detail-ico" :class="'lk-' + linkTone(selectedLinkInfo)">⇢</span>
                <div class="detail-name">
                  <h3>{{ linkTypeLabel(selectedLinkInfo) }}</h3>
                  <p class="mono">{{ selectedLinkInfo.label }}</p>
                </div>
                <span class="status-pill" :class="statusTone(selectedLinkInfo.status)">{{ selectedLinkInfo.status }}</span>
              </div>
              <div class="traffic-panel">
                <div class="tp-cell">
                  <span>接收速率</span>
                  <b class="rx">{{ fmtBps(selectedLinkInfo.rx_bps) }}</b>
                  <small>累计 {{ fmtBytes(selectedLinkInfo.rx_bytes) }}</small>
                </div>
                <div class="tp-cell">
                  <span>发送速率</span>
                  <b class="tx">{{ fmtBps(selectedLinkInfo.tx_bps) }}</b>
                  <small>累计 {{ fmtBytes(selectedLinkInfo.tx_bytes) }}</small>
                </div>
              </div>
            </div>

            <div class="side-card">
              <div class="side-title"><span class="bar"></span>链路详情</div>
              <dl class="kv">
                <dt>链路类型</dt>
                <dd>{{ linkTypeLabel(selectedLinkInfo) }}</dd>
                <dt>源节点</dt>
                <dd>
                  <button v-if="selectedLinkInfo.sourceNode" class="node-link" @click="selectNode(selectedLinkInfo.sourceNode.id)">
                    {{ selectedLinkInfo.sourceNode.name }} <span class="dim">({{ nodeTypeLabel(selectedLinkInfo.sourceNode) }})</span>
                  </button>
                  <template v-else>-</template>
                </dd>
                <dt>目标节点</dt>
                <dd>
                  <button v-if="selectedLinkInfo.targetNode" class="node-link" @click="selectNode(selectedLinkInfo.targetNode.id)">
                    {{ selectedLinkInfo.targetNode.name }} <span class="dim">({{ nodeTypeLabel(selectedLinkInfo.targetNode) }})</span>
                  </button>
                  <template v-else>-</template>
                </dd>
                <dt>地址 / 标签</dt>
                <dd class="mono">{{ selectedLinkInfo.label }}<template v-if="selectedLinkInfo.subtitle"> {{ selectedLinkInfo.subtitle }}</template></dd>
                <dt>端口 ID</dt>
                <dd class="mono small-id">{{ selectedLinkInfo.port_id || '-' }}</dd>
                <dt>MAC 地址</dt>
                <dd class="mono">{{ selectedLinkInfo.mac || '-' }}</dd>
                <dt>所属项目</dt>
                <dd>{{ selectedLinkInfo.project || (selectedLinkInfo.sourceNode && selectedLinkInfo.sourceNode.data && (selectedLinkInfo.sourceNode.data.project || selectedLinkInfo.sourceNode.data.project_id)) || '-' }}</dd>
                <dt>采集接口</dt>
                <dd class="mono">{{ selectedLinkInfo.iface || '-' }}</dd>
                <dt>接收包数</dt>
                <dd>{{ Number(selectedLinkInfo.rx_packets || 0).toLocaleString() }}</dd>
                <dt>发送包数</dt>
                <dd>{{ Number(selectedLinkInfo.tx_packets || 0).toLocaleString() }}</dd>
              </dl>
              <div v-if="selectedLinkInfo.type === 'floating_ip'" class="detail-note">
                浮动 IP 链路复用实例端口流量统计，用于展示浮动 IP 绑定关系
              </div>
            </div>
          </template>
        </aside>
      </div>
    </template>
  </div>
</template>

<style scoped>
.topo-page { display: flex; flex-direction: column; gap: 14px; }
.topo-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.live-state { display: inline-flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12.5px; }
.live-state .pulse {
  width: 8px; height: 8px; border-radius: 50%; background: var(--green);
  box-shadow: 0 0 0 0 rgba(34, 197, 94, .5); animation: topoPulse 1.8s infinite;
}
.live-state.paused .pulse { background: var(--amber); animation: none; }
.live-text { color: var(--text); font-weight: 600; }
.live-state .dim { color: var(--dim); }
.toolbar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.updated-at { color: var(--dim); font-size: 11.5px; margin-right: 4px; font-variant-numeric: tabular-nums; }

.topo-state {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
  min-height: 300px; color: var(--muted); background: var(--panel); border: 1px solid var(--border);
  border-radius: var(--radius); font-size: 13px;
}
.topo-state.err b { color: #fca5a5; }
.topo-state.err span { color: #fca5a5; max-width: 560px; text-align: center; }

.topo-kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; }
.topo-kpi {
  background: linear-gradient(180deg, var(--panel), var(--panel-2));
  border: 1px solid var(--border); border-radius: var(--radius); padding: 13px 14px 12px;
  min-width: 0;
}
.topo-kpi .kpi-value { white-space: nowrap; }
.topo-kpi .kpi-rate { font-size: 20px; }
.kpi-sub { color: var(--muted); font-size: 11px; margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.kpi-sub b { color: var(--text); font-weight: 600; }
.ico-cyan { background: rgba(34, 211, 238, .14); color: var(--cyan); }
.ico-blue { background: rgba(59, 130, 246, .16); color: #60a5fa; }
.ico-purple { background: rgba(167, 139, 250, .16); color: var(--purple); }
.ico-green { background: rgba(52, 211, 153, .14); color: #34d399; }

.topo-grid { display: grid; grid-template-columns: minmax(0, 1fr) 342px; gap: 14px; align-items: start; }
.topo-canvas {
  position: relative; background: linear-gradient(180deg, var(--panel), var(--bg-2));
  border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 10px 0; overflow: hidden;
}
.topo-canvas svg { width: 100%; height: auto; display: block; user-select: none; }
.topo-empty { min-height: 320px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; color: var(--muted); }
.topo-empty b { color: var(--text); }

.col-head { fill: var(--dim); font-size: 11px; letter-spacing: .12em; font-weight: 600; }

.topo-link { cursor: pointer; }
.link-hit { fill: none; stroke: transparent; stroke-width: 16; pointer-events: stroke; }
.link-base { fill: none; stroke-width: 2; opacity: .38; stroke-linecap: round; transition: opacity .18s; }
.topo-link.hi .link-base { opacity: .95; stroke-width: 2.7; }
.topo-link.selected .link-base { opacity: 1; stroke-width: 3; filter: drop-shadow(0 0 5px rgba(34, 211, 238, .35)); }
.topo-link.tone-down .link-base { stroke-dasharray: 4 5; opacity: .85; }
.topo-link.tone-fip .link-base { stroke-dasharray: 7 5; }
.topo-link.dim { opacity: .18; }
.topo-link { transition: opacity .18s; }

.link-flow {
  fill: none; stroke-linecap: round; pointer-events: none;
  animation-name: topoFlow; animation-timing-function: linear; animation-iteration-count: infinite;
}
.link-flow.rx { animation-direction: normal; }
.link-flow.tx { animation-direction: reverse; }

.link-label {
  fill: var(--muted); font-size: 10px; pointer-events: none;
  paint-order: stroke; stroke: var(--bg-2); stroke-width: 3px; stroke-linejoin: round;
  font-family: "Cascadia Code", Consolas, monospace;
}
.topo-link.hi .link-label, .topo-link.selected .link-label { fill: var(--text); }
.link-rate {
  fill: var(--cyan); font-size: 9.5px; font-weight: 700; pointer-events: none;
  paint-order: stroke; stroke: var(--bg-2); stroke-width: 3px; stroke-linejoin: round;
  font-variant-numeric: tabular-nums;
}

.topo-node { cursor: pointer; transition: opacity .18s; }
.node-bg { fill: var(--panel-2); stroke: var(--border-2); stroke-width: 1.2; transition: stroke .15s, fill .15s; }
.topo-node:hover .node-bg { fill: var(--panel-3); stroke: var(--primary); }
.topo-node.hi .node-bg { stroke: var(--primary); }
.topo-node.selected .node-bg { stroke: var(--cyan); stroke-width: 2; filter: drop-shadow(0 0 7px rgba(34, 211, 238, .32)); }
.topo-node.dim { opacity: .26; }

.k-external .node-accent { fill: var(--amber); }
.k-external .node-ico-bg { fill: rgba(245, 158, 11, .15); }
.k-external .node-ico { fill: var(--amber); }
.k-tenant .node-accent { fill: var(--cyan); }
.k-tenant .node-ico-bg { fill: rgba(34, 211, 238, .14); }
.k-tenant .node-ico { fill: var(--cyan); }
.k-router .node-accent { fill: var(--purple); }
.k-router .node-ico-bg { fill: rgba(167, 139, 250, .16); }
.k-router .node-ico { fill: var(--purple); }
.k-vm .node-accent { fill: var(--primary); }
.k-vm .node-ico-bg { fill: rgba(59, 130, 246, .17); }
.k-vm .node-ico { fill: #60a5fa; }

.node-ico { font-size: 14px; font-weight: 700; }
.node-name { fill: var(--text); font-size: 12.5px; font-weight: 650; }
.node-sub { fill: var(--muted); font-size: 10px; }
.node-rate { fill: var(--cyan); font-size: 9.5px; font-weight: 600; font-variant-numeric: tabular-nums; }
.node-idle { fill: var(--dim); font-size: 9.5px; }
.node-dot.ok { fill: var(--green); }
.node-dot.warn { fill: var(--amber); }
.node-dot.err { fill: var(--red); }
.node-dot.muted { fill: #64748b; }

.topo-legend {
  display: flex; align-items: center; gap: 8px 14px; flex-wrap: wrap;
  padding: 10px 6px 12px; color: var(--muted); font-size: 11px;
}
.topo-legend .sep { width: 1px; height: 12px; background: var(--border-2); }
.topo-legend .hint { margin-left: auto; color: var(--dim); }
.lg-dot { display: inline-block; width: 9px; height: 9px; border-radius: 3px; margin-right: 5px; vertical-align: -1px; }
.lg-dot.ext { background: var(--amber); }
.lg-dot.tenant { background: var(--cyan); }
.lg-dot.router { background: var(--purple); }
.lg-dot.vm { background: #60a5fa; }
.lg-line { display: inline-block; width: 18px; height: 0; border-top: 2px solid #3b82f6; margin-right: 5px; vertical-align: 3px; }
.lg-line.router { border-color: var(--purple); }
.lg-line.fip { border-color: var(--amber); border-top-style: dashed; }
.lg-flow { display: inline-block; width: 16px; height: 0; margin-right: 5px; vertical-align: 3px; border-top: 2px dashed; }
.lg-flow.rx { border-color: var(--cyan); }
.lg-flow.tx { border-color: #34d399; }
.canvas-warn {
  position: absolute; left: 16px; bottom: 12px; padding: 4px 9px; border-radius: 7px;
  background: rgba(245, 158, 11, .13); border: 1px solid rgba(245, 158, 11, .35);
  color: #fbbf24; font-size: 11px; max-width: 75%;
}

.topo-side { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.side-card {
  background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 13px 14px; min-width: 0;
}
.side-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.side-title { display: flex; align-items: center; gap: 8px; font-weight: 650; font-size: 13px; }
.side-title .bar { width: 3px; height: 13px; border-radius: 2px; background: linear-gradient(180deg, var(--cyan), var(--primary)); }
.side-hint { color: var(--dim); font-size: 11px; }
.side-empty { color: var(--dim); font-size: 12px; padding: 10px 2px 4px; text-align: center; }
.sum-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 9px 12px; margin-top: 10px; }
.sum-grid > div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.sum-grid span { color: var(--muted); font-size: 11px; }
.sum-grid b { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

.talker-list { display: flex; flex-direction: column; gap: 4px; }
.talker {
  display: flex; align-items: center; gap: 9px; width: 100%; text-align: left; font-family: inherit;
  background: transparent; border: 1px solid transparent; border-radius: 9px; padding: 7px 8px; color: var(--text);
  cursor: pointer; transition: background .15s, border-color .15s;
}
.talker:hover { background: var(--panel-2); border-color: var(--border-2); }
.talker-rank {
  width: 20px; height: 20px; flex: 0 0 20px; border-radius: 6px; display: grid; place-items: center;
  background: var(--panel-3); color: var(--muted); font-size: 10.5px; font-weight: 700;
}
.talker-rank.top { background: rgba(34, 211, 238, .15); color: var(--cyan); }
.talker-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.talker-main b { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.talker-main small { color: var(--dim); font-size: 10.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.talker-rate { display: flex; flex-direction: column; align-items: flex-end; gap: 1px; flex: 0 0 auto; font-size: 10px; font-variant-numeric: tabular-nums; }
.talker-rate em, .rel-rate em { font-style: normal; }
.rx { color: var(--cyan); }
.tx { color: #34d399; }

.issue-ok { color: #34d399; font-size: 12px; padding: 3px 0; }
.issue-list { display: flex; flex-direction: column; gap: 7px; }
.issue {
  display: flex; flex-direction: column; gap: 2px; padding: 8px 10px; border-radius: 9px;
  background: var(--panel-2); border-left: 3px solid var(--border-2); font-size: 11.5px;
}
.issue b { font-weight: 600; color: var(--text); }
.issue span { color: var(--muted); line-height: 1.45; word-break: break-word; }
.issue.warn { border-left-color: var(--amber); }
.issue.warn b { color: #fbbf24; }
.issue.err { border-left-color: var(--red); }
.issue.err b { color: #f87171; }
.issue.info { border-left-color: var(--cyan); }

.detail-head { display: flex; justify-content: space-between; align-items: center; }
.detail-title { display: flex; align-items: flex-start; gap: 10px; margin-bottom: 12px; }
.detail-ico {
  width: 36px; height: 36px; flex: 0 0 36px; border-radius: 10px; display: grid; place-items: center;
  font-size: 16px; font-weight: 700; background: var(--panel-3); color: var(--text);
}
.detail-ico.k-external, .detail-ico.lk-fip { background: rgba(245, 158, 11, .15); color: var(--amber); }
.detail-ico.k-tenant { background: rgba(34, 211, 238, .14); color: var(--cyan); }
.detail-ico.k-router, .detail-ico.lk-router { background: rgba(167, 139, 250, .16); color: var(--purple); }
.detail-ico.k-vm, .detail-ico.lk-instance { background: rgba(59, 130, 246, .17); color: #60a5fa; }
.detail-ico.lk-down { background: rgba(239, 68, 68, .16); color: #f87171; }
.detail-name { flex: 1; min-width: 0; }
.detail-name h3 { margin: 0; font-size: 15.5px; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.detail-name p { margin: 2px 0 0; color: var(--muted); font-size: 10.5px; word-break: break-all; }
.status-pill {
  flex: 0 0 auto; padding: 2px 8px; border-radius: 999px; font-size: 10.5px; font-weight: 650;
  border: 1px solid var(--border-2); color: var(--muted); background: var(--panel-2);
}
.status-pill.ok { color: #34d399; border-color: rgba(52, 211, 153, .4); background: rgba(52, 211, 153, .1); }
.status-pill.warn { color: #fbbf24; border-color: rgba(245, 158, 11, .4); background: rgba(245, 158, 11, .1); }
.status-pill.err { color: #f87171; border-color: rgba(239, 68, 68, .4); background: rgba(239, 68, 68, .1); }

.traffic-panel { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.tp-cell { background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; padding: 9px 11px; min-width: 0; }
.tp-cell span { display: block; color: var(--muted); font-size: 11px; }
.tp-cell b { display: block; font-size: 15px; margin: 2px 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-variant-numeric: tabular-nums; }
.tp-cell small { color: var(--dim); font-size: 10.5px; }

.kv { display: grid; grid-template-columns: 78px 1fr; gap: 7px 10px; margin: 10px 0 0; font-size: 12px; }
.kv dt { color: var(--muted); }
.kv dd { margin: 0; color: var(--text); word-break: break-word; min-width: 0; }
.kv dd.mono, .mono { font-family: "Cascadia Code", Consolas, monospace; font-size: 11.5px; }
.small-id { font-size: 10.5px; word-break: break-all; }

.mini-list, .rel-list { display: flex; flex-direction: column; gap: 6px; margin-top: 9px; }
.mini-item { background: var(--panel-2); border: 1px solid var(--border); border-radius: 9px; padding: 8px 10px; display: flex; flex-direction: column; gap: 2px; }
.mini-item b { font-size: 12px; font-weight: 600; }
.mini-item span { color: var(--muted); font-size: 11px; }
.mini-item small { color: var(--dim); font-size: 10.5px; }

.rel-item {
  display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%;
  background: var(--panel-2); border: 1px solid var(--border); border-radius: 9px; padding: 8px 10px;
  color: var(--text); font-family: inherit; text-align: left; cursor: pointer; transition: border-color .15s, background .15s;
}
.rel-item:hover { border-color: var(--primary); background: var(--panel-3); }
.rel-main { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.rel-main b { font-size: 11.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rel-main small { color: var(--dim); font-size: 10.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rel-rate { display: flex; flex-direction: column; align-items: flex-end; gap: 1px; flex: 0 0 auto; font-size: 10px; font-variant-numeric: tabular-nums; }

.node-link {
  background: transparent; border: none; padding: 0; color: var(--cyan); font-family: inherit;
  font-size: 12px; cursor: pointer; text-align: left;
}
.node-link:hover { text-decoration: underline; }
.detail-note {
  margin-top: 10px; padding: 8px 10px; border-radius: 8px; font-size: 11px; line-height: 1.5;
  background: rgba(245, 158, 11, .09); border: 1px solid rgba(245, 158, 11, .28); color: #fbbf24;
}

.spinner {
  width: 22px; height: 22px; border-radius: 50%; border: 2px solid var(--border-2);
  border-top-color: var(--cyan); animation: topoSpin .8s linear infinite;
}

@keyframes topoFlow { from { stroke-dashoffset: 0; } to { stroke-dashoffset: -32; } }
@keyframes topoPulse {
  0% { box-shadow: 0 0 0 0 rgba(34, 197, 94, .5); }
  70% { box-shadow: 0 0 0 7px rgba(34, 197, 94, 0); }
  100% { box-shadow: 0 0 0 0 rgba(34, 197, 94, 0); }
}
@keyframes topoSpin { to { transform: rotate(360deg); } }

@media (max-width: 1280px) {
  .topo-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 1180px) {
  .topo-grid { grid-template-columns: 1fr; }
}
@media (max-width: 720px) {
  .topo-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .topo-legend .hint { margin-left: 0; }
}

:root[data-theme="light"] .topo-canvas { background: linear-gradient(180deg, #ffffff, #f8fafc); }
:root[data-theme="light"] .topo-kpi,
:root[data-theme="light"] .side-card { background: #ffffff; }
:root[data-theme="light"] .node-bg { fill: #ffffff; stroke: #cbd5e1; }
:root[data-theme="light"] .topo-node:hover .node-bg { fill: #f1f5f9; stroke: var(--primary); }
:root[data-theme="light"] .node-sub,
:root[data-theme="light"] .link-label { fill: #55698a; }
:root[data-theme="light"] .link-label,
:root[data-theme="light"] .link-rate { stroke: #f8fafc; }
:root[data-theme="light"] .col-head { fill: #64748b; }
:root[data-theme="light"] .tp-cell,
:root[data-theme="light"] .mini-item,
:root[data-theme="light"] .rel-item,
:root[data-theme="light"] .issue,
:root[data-theme="light"] .talker:hover { background: #f8fafc; }
:root[data-theme="light"] .topo-side .badge { background: #f1f5f9; }
:root[data-theme="light"] .rx { color: #0891b2; }
:root[data-theme="light"] .tx { color: #059669; }
:root[data-theme="light"] .issue.warn b,
:root[data-theme="light"] .status-pill.warn,
:root[data-theme="light"] .detail-note,
:root[data-theme="light"] .canvas-warn { color: #b45309; }
:root[data-theme="light"] .status-pill.ok,
:root[data-theme="light"] .issue-ok { color: #15803d; }
</style>
