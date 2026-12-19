<script setup>
import { onMounted, ref } from 'vue';
import { api, toast, downloadAndSave } from '../api';
import { esc } from '../utils';

const sources = ref([]);
const targets = ref({ pods: [] });
const rows = ref([]);
const total = ref(0);
const loading = ref(false);
const filters = ref({
  source: 'all', keyword: '', level: 'all', since: '', db_type: 'error',
  ns: '', pod: '', container: '', tail: '200', limit: '300',
});

async function loadMeta() {
  try {
    const [s, t] = await Promise.all([api('/api/logs/sources'), api('/api/logs/targets')]);
    sources.value = s; targets.value = t;
  } catch (e) { /* 忽略 */ }
}
async function query() {
  loading.value = true;
  try {
    const q = new URLSearchParams();
    Object.entries(filters.value).forEach(([k, v]) => { if (v !== '' && v != null) q.set(k, v); });
    const d = await api('/api/logs/query?' + q.toString());
    rows.value = d.rows || []; total.value = d.total || 0;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(async () => { await loadMeta(); await query(); });

const pods = () => targets.value.pods || [];
const namespaces = () => [...new Set(pods().map(p => p.namespace).filter(Boolean))];
const podsForNs = () => pods().filter(p => !filters.value.ns || p.namespace === filters.value.ns);
const containersForPod = () => {
  const p = pods().find(x => x.pod === filters.value.pod);
  return p ? p.containers || [] : [];
};
function onNsChange() { filters.value.pod = ''; filters.value.container = ''; }
function onPodChange() { filters.value.container = ''; }

function levelCls(l) { return l === 'error' ? 'err' : (l === 'warning' ? 'warn' : (l === 'debug' ? 'muted' : 'info')); }
function exportLog() {
  const text = rows.value.map(r => `${r.time || ''}\t[${r.source || ''}]\t[${r.level || ''}]\t${r.message || ''}`).join('\n');
  downloadAndSave(new Blob([text], { type: 'text/plain;charset=utf-8' }), 'cloudops-logs.txt');
}
</script>

<template>
  <div class="card">
    <div class="card-head">
      <div class="card-title"><span class="bar"></span>统一日志中心</div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-sm" @click="exportLog">导出</button>
        <button class="btn btn-primary btn-sm" id="btn-log-query" :disabled="loading" @click="query">{{ loading ? '查询中...' : '查询' }}</button>
      </div>
    </div>
    <div class="card-body">
      <div class="filter-bar">
        <div class="filter-item"><label>来源</label>
          <select v-model="filters.source" class="inp" style="width:130px">
            <option value="all">全部</option>
            <option v-for="s in sources" :key="s.key" :value="s.key">{{ s.name }}</option>
          </select>
        </div>
        <div class="filter-item"><label>关键字</label><input v-model="filters.keyword" class="inp" style="width:180px" placeholder="搜索日志内容" @keyup.enter="query" /></div>
        <div class="filter-item"><label>级别</label>
          <select v-model="filters.level" class="inp" style="width:100px">
            <option value="all">全部</option><option value="error">错误</option><option value="warning">警告</option><option value="info">信息</option><option value="debug">调试</option>
          </select>
        </div>
        <div class="filter-item"><label>起始时间</label><input v-model="filters.since" class="inp" style="width:160px" placeholder="2026-12-20 00:00:00" /></div>
        <div class="filter-item"><label>条数</label><input v-model="filters.limit" class="inp" style="width:80px" type="number" /></div>
      </div>
      <div v-if="filters.source === 'all' || filters.source === 'container'" class="filter-bar" style="margin-top:8px">
        <div class="filter-item"><label>命名空间</label>
          <select v-model="filters.ns" class="inp" style="width:150px" @change="onNsChange"><option value="">全部</option><option v-for="n in namespaces()" :key="n" :value="n">{{ n }}</option></select>
        </div>
        <div class="filter-item"><label>Pod</label>
          <select v-model="filters.pod" class="inp" style="width:180px" @change="onPodChange"><option value="">全部</option><option v-for="p in podsForNs()" :key="p.pod" :value="p.pod">{{ p.pod }}</option></select>
        </div>
        <div class="filter-item"><label>容器</label>
          <select v-model="filters.container" class="inp" style="width:140px"><option value="">全部</option><option v-for="c in containersForPod()" :key="c" :value="c">{{ c }}</option></select>
        </div>
        <div class="filter-item"><label>行数</label><input v-model="filters.tail" class="inp" style="width:80px" type="number" /></div>
      </div>
      <div v-if="filters.source === 'all' || filters.source === 'database'" class="filter-bar" style="margin-top:8px">
        <div class="filter-item"><label>日志类型</label>
          <select v-model="filters.db_type" class="inp" style="width:140px"><option value="error">错误日志</option><option value="slow">慢查询</option><option value="general">通用日志</option></select>
        </div>
      </div>
    </div>
    <div class="card-body no-pad">
      <div class="log-toolbar"><span class="muted small">共 {{ total }} 条{{ rows.length >= Number(filters.limit) ? '（已截断）' : '' }}</span></div>
      <div class="log-view" id="log-view">
        <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
        <div v-else-if="!rows.length" class="empty"><span class="empty-ico">∅</span>暂无匹配的日志</div>
        <div v-else>
          <div v-for="(r, i) in rows" :key="i" class="log-line">
            <span class="log-time">{{ esc(r.time || '-') }}</span>
            <span class="log-src" :class="'src-' + esc(r.source)">{{ esc(r.source) }}</span>
            <span class="log-level" :class="'lvl-' + levelCls(r.level)">{{ esc(r.level) }}</span>
            <span class="log-msg">{{ esc(r.message) }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
