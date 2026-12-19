<script setup>
import { computed, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import LineChart from '../components/LineChart.vue';
import DataTable from '../components/DataTable.vue';

const range = ref('1h');
const series = ref({});
const step = ref('');
const targets = ref([]);
const rules = ref([]);
const loading = ref(true);
const error = ref('');

async function loadTrend() {
  try {
    const d = await api('/api/monitor/trend?range=' + range.value);
    series.value = d.series || {};
    step.value = d.step;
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

const summary = computed(() => {
  const s = series.value || {};
  const cnt = Object.values(s).filter(a => a && a.length).length;
  return `${Object.keys(s).length} 个指标中 ${cnt} 个有数据 · step ${step.value}`;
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
    <span class="card-hint">{{ summary }}</span>
  </div>

  <div class="grid grid-2">
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>CPU 使用率</div><span class="card-hint">node_exporter</span></div>
      <div class="card-body">
        <LineChart :series="[{ name: 'CPU %', color: '#22d3ee', points: series.cpu || [] }]" pct :height="180" />
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>内存使用率</div><span class="card-hint">MemAvailable / MemTotal</span></div>
      <div class="card-body">
        <LineChart :series="[{ name: '内存 %', color: '#3b82f6', points: series.mem || [] }]" pct :height="180" />
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>根分区 / 磁盘使用率</div><span class="card-hint">filesystem avail / size</span></div>
      <div class="card-body">
        <LineChart :series="[{ name: '磁盘 %', color: '#a78bfa', points: series.disk || [] }]" pct :height="180" />
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>系统负载 load1</div><span class="card-hint">1 分钟平均负载</span></div>
      <div class="card-body">
        <LineChart :series="[{ name: 'load1', color: '#fbbf24', points: series.load1 || [] }]" :height="180" />
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>网络吞吐</div><span class="card-hint">rx / tx · Mbps</span></div>
      <div class="card-body">
        <LineChart
          :series="[
            { name: '接收', color: '#34d399', points: series.net_rx || [] },
            { name: '发送', color: '#f472b6', points: series.net_tx || [] },
          ]"
          :height="180" unit=" Mbps"
        />
      </div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>Swap 使用率</div><span class="card-hint">SwapFree / SwapTotal</span></div>
      <div class="card-body">
        <LineChart :series="[{ name: 'Swap %', color: '#f87171', points: series.swap || [] }]" pct :height="180" />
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
