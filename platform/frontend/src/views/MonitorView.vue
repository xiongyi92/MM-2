<script setup>
import { computed, ref } from 'vue';
import { useRouter } from 'vue-router';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import LineChart from '../components/LineChart.vue';
import DataTable from '../components/DataTable.vue';

const router = useRouter();
const range = ref('1h');
const series = ref({});
const step = ref('');
const metrics = ref([]);
const errors = ref({});
const custom = ref(false);
const targets = ref([]);
const rules = ref([]);
const loading = ref(true);
const error = ref('');

async function loadTrend() {
  try {
    const d = await api('/api/monitor/trend?range=' + range.value);
    series.value = d.series || {};
    step.value = d.step || '';
    metrics.value = d.metrics || [];
    errors.value = d.errors || {};
    custom.value = !!d.custom;
    error.value = '';
  } catch (e) {
    toast('监控趋势加载失败：' + e.message, 'err');
  }
}

async function loadStatic() {
  try {
    const [t, r] = await Promise.all([api('/api/monitor/targets'), api('/api/monitor/rules')]);
    targets.value = t;
    rules.value = r;
  } catch (e) {
    error.value = e.message || String(e);
  }
}

async function load() {
  await Promise.all([loadTrend(), loadStatic()]);
  loading.value = false;
}
useAutoRefresh(load, 30000);

/* 每个指标一个图表卡片；网络 rx/tx 默认合并为同一张图 */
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
  <div class="toolbar">
    <label>时间范围</label>
    <select id="mon-range" v-model="range" @change="loadTrend">
      <option value="1h">最近 1 小时</option>
      <option value="6h">最近 6 小时</option>
      <option value="24h">最近 24 小时</option>
    </select>
    <span class="spacer"></span>
    <span class="card-hint" id="mon-summary">{{ summary }}</span>
    <button class="btn btn-sm" id="btn-mon-config" @click="goConfig">⚙ 配置监控指标</button>
  </div>

  <div v-if="!loading && !cards.length" class="card">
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
        <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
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
        <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
        <DataTable v-else :columns="ruleCols" :rows="rules" empty="暂无告警规则" />
      </div>
    </div>
  </div>
</template>
