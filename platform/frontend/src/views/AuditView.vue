<script setup>
import { computed, reactive, ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';

const rows = ref([]);
const stats = ref({ total: 0, users: 0, actions: 0, top_actions: [], top_users: [], by_day: [] });
const facets = ref({ users: [], actions: [] });
const loading = ref(true);
const error = ref('');
const filters = reactive({ user: '', action: '', target: '', keyword: '', since: '', until: '' });
const limit = ref(200);
const offset = ref(0);

function qs() {
  const p = new URLSearchParams();
  Object.entries(filters).forEach(([k, v]) => { if (v) p.set(k, v); });
  p.set('limit', String(limit.value));
  p.set('offset', String(offset.value));
  return p.toString();
}

async function load() {
  try {
    const [q, s, f] = await Promise.all([
      api('/api/audit?' + qs()),
      api('/api/audit/stats?' + qs()),
      facets.value.users.length ? Promise.resolve(null) : api('/api/audit/facets'),
    ]);
    rows.value = Array.isArray(q) ? q : (q.rows || []);
    stats.value = s;
    if (f) facets.value = f;
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 30000);

function apply() { offset.value = 0; load(); }
function reset() {
  Object.keys(filters).forEach(k => { filters[k] = ''; });
  offset.value = 0; load();
}
function exportCsv() {
  const p = new URLSearchParams();
  Object.entries(filters).forEach(([k, v]) => { if (v) p.set(k, v); });
  window.location.href = '/api/audit/export?' + p.toString();
}

const hasFilter = computed(() => Object.values(filters).some(Boolean));
const topActions = computed(() => (stats.value.top_actions || []).slice(0, 6));
const maxAction = computed(() => Math.max(1, ...topActions.value.map(x => x.count)));

const cols = [
  { title: '时间', width: '160px', html: r => `<span class="muted nowrap">${esc(r.ts)}</span>` },
  { title: '用户', width: '120px', html: r => `<span class="badge badge-muted">${esc(r.user)}</span>` },
  { title: '操作', html: r => `<b>${esc(r.action)}</b>` },
  { title: '对象', html: r => `<span class="mono">${esc(r.target)}</span>` },
  { title: '详情', html: r => `<span class="muted small">${esc(r.detail)}</span>` },
];
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>审计日志</h2>
        <p class="muted">平台操作记录 · 多维检索 / 统计 / 导出（KubeSphere 风格）</p>
      </div>
      <div class="hero-actions">
        <button class="btn" @click="reset">重置</button>
        <button class="btn btn-primary" @click="exportCsv">导出 CSV</button>
      </div>
    </div>

    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">☰</div><div><div class="kpi-label">操作总数</div><div class="kpi-val">{{ stats.total }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">☺</div><div><div class="kpi-label">活跃用户</div><div class="kpi-val">{{ stats.users }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">⚙</div><div><div class="kpi-label">操作类型</div><div class="kpi-val">{{ stats.actions }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">▤</div><div><div class="kpi-label">当前结果</div><div class="kpi-val">{{ rows.length }}</div></div></div>
    </div>

    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>检索过滤</div></div>
      <div class="card-body">
        <div class="filter-grid">
          <label class="field"><span>用户</span>
            <input v-model="filters.user" list="audit-users" placeholder="全部用户" @keyup.enter="apply" />
            <datalist id="audit-users"><option v-for="u in facets.users" :key="u" :value="u" /></datalist>
          </label>
          <label class="field"><span>操作</span>
            <input v-model="filters.action" list="audit-actions" placeholder="如：创建虚拟机" @keyup.enter="apply" />
            <datalist id="audit-actions"><option v-for="a in facets.actions" :key="a" :value="a" /></datalist>
          </label>
          <label class="field"><span>对象</span><input v-model="filters.target" placeholder="资源 / 目标" @keyup.enter="apply" /></label>
          <label class="field"><span>关键字</span><input v-model="filters.keyword" placeholder="操作 / 对象 / 详情" @keyup.enter="apply" /></label>
          <label class="field"><span>开始日期</span><input v-model="filters.since" type="date" /></label>
          <label class="field"><span>结束日期</span><input v-model="filters.until" type="date" /></label>
        </div>
        <div class="filter-actions">
          <button class="btn btn-primary btn-sm" @click="apply">查询</button>
          <span class="muted small">{{ hasFilter ? '已应用过滤条件' : '显示全部记录' }}</span>
        </div>
      </div>
    </div>

    <div v-if="topActions.length" class="card audit-dist">
      <div class="card-head"><div class="card-title"><span class="bar"></span>操作分布（Top 6）</div></div>
      <div class="card-body">
        <div v-for="a in topActions" :key="a.name" class="dist-row">
          <span class="dist-name">{{ a.name }}</span>
          <span class="dist-bar"><span :style="{ width: (a.count / maxAction * 100) + '%' }"></span></span>
          <span class="dist-count">{{ a.count }}</span>
        </div>
      </div>
    </div>

    <div v-if="error" class="banner banner-err">加载失败：{{ error }}</div>
    <div v-else class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>操作明细</div>
        <span class="card-hint">共 {{ stats.total }} 条，当前 {{ rows.length }} 条</span>
      </div>
      <div class="card-body no-pad">
        <DataTable :columns="cols" :rows="rows" empty="暂无操作记录" />
        <div class="pager">
          <button class="btn btn-xs" :disabled="offset <= 0" @click="offset = Math.max(0, offset - limit); load()">上一页</button>
          <span class="muted small">{{ offset + 1 }} - {{ offset + rows.length }}</span>
          <button class="btn btn-xs" :disabled="rows.length < limit" @click="offset += limit; load()">下一页</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.filter-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
.filter-actions { display: flex; align-items: center; gap: 10px; margin-top: 12px; }
.audit-dist .dist-row { display: flex; align-items: center; gap: 10px; margin-bottom: 7px; }
.dist-name { width: 160px; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dist-bar { flex: 1; height: 8px; background: var(--border); border-radius: 4px; overflow: hidden; }
.dist-bar > span { display: block; height: 100%; background: var(--primary); border-radius: 4px; }
.dist-count { width: 44px; text-align: right; font-size: 12px; color: var(--muted); }
.pager { display: flex; align-items: center; justify-content: flex-end; gap: 10px; padding: 10px 14px; }
@media (max-width: 900px) { .filter-grid { grid-template-columns: 1fr; } }
</style>
