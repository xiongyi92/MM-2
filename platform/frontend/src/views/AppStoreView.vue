<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, toast } from '../api';
import { esc, fmtTime } from '../utils';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import DataTable from '../components/DataTable.vue';
import Pager from '../components/Pager.vue';
import ServiceSubscriptionPanel from '../components/ServiceSubscriptionPanel.vue';

const route = useRoute();
const router = useRouter();
const VALID_TABS = ['store', 'templates', 'instances', 'services'];
const initTab = VALID_TABS.includes(String(route.query.tab || '')) ? String(route.query.tab) : 'store';
const stats = ref({ stores: 0, templates: 0, instances: 0, running: 0 });
const svcStats = ref({ total: 0, active: 0 });
const tab = ref(initTab); // store | templates | instances | services
const activeRepo = ref(null);

const repoS = reactive({ rows: [], total: 0, limit: 6, offset: 0, keyword: '', loading: true });
const chartS = reactive({ rows: [], total: 0, limit: 12, offset: 0, keyword: '', loading: false });
const tplS = reactive({ rows: [], total: 0, limit: 10, offset: 0, keyword: '', loading: false });
const instS = reactive({ rows: [], total: 0, limit: 10, offset: 0, keyword: '', loading: false });

const treeOpen = ref(localStorage.getItem('cloudops_store_tree') !== '0');
const expandedRepos = reactive(new Set());
const repoChildren = reactive({});

const showRepo = ref(false);
const repoForm = ref({ name: '', display_name: '', url: '', description: '' });
const repoErr = ref('');
const refreshing = ref(0);

const showTpl = ref(false);
const tplForm = ref({ name: '', chart: '', version: '', description: '', values: '{}' });
const tplRepo = ref(null);
const tplErr = ref('');

const showDeploy = ref(false);
const deployForm = ref({ name: '', chart: '', version: '', namespace: 'default', values: '{}' });
const deployErr = ref('');

const confirmDel = ref(null);
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });

function qs(obj) {
  const p = new URLSearchParams();
  Object.entries(obj).forEach(([k, v]) => {
    if (v !== '' && v !== null && v !== undefined) p.set(k, String(v));
  });
  return p.toString();
}

/* ---------------- 统计 ---------------- */
async function loadStats() {
  try {
    const [a, b] = await Promise.all([
      api('/api/appstore/stats'),
      api('/api/services/stats').catch(() => ({ total: 0, active: 0 })),
    ]);
    stats.value = a;
    svcStats.value = b || { total: 0, active: 0 };
  } catch (e) { toast(e.message || String(e), 'err'); }
}

/* ---------------- 仓库分页列表 + 左侧层级树 ---------------- */
let repoSeq = 0;
let lastRepoKw = '';
async function loadRepos() {
  const seq = ++repoSeq;
  lastRepoKw = repoS.keyword;
  repoS.loading = true;
  try {
    const res = await api('/api/appstore/repos?' + qs({
      paged: 1, keyword: repoS.keyword, limit: repoS.limit, offset: repoS.offset,
    }));
    if (seq !== repoSeq) return;
    const rows = res.rows || [];
    const total = res.total || 0;
    if (!rows.length && total > 0 && repoS.offset > 0) {
      repoS.offset = Math.max(0, Math.floor((total - 1) / repoS.limit) * repoS.limit);
      return loadRepos();
    }
    repoS.rows = rows;
    repoS.total = total;
    if (rows.length) {
      const cur = activeRepo.value && rows.find(x => x.id === activeRepo.value.id);
      if (cur) activeRepo.value = cur;
      else await selectRepo(rows[0]);
    } else {
      activeRepo.value = null;
      chartS.rows = [];
      chartS.total = 0;
    }
  } catch (e) {
    if (seq === repoSeq) { repoS.rows = []; repoS.total = 0; }
    toast(e.message || String(e), 'err');
  } finally {
    if (seq === repoSeq) repoS.loading = false;
  }
}

const allReposExpanded = computed(() => repoS.rows.length > 0 && repoS.rows.every(r => expandedRepos.has(r.id)));

function isRepoExpanded(id) {
  return expandedRepos.has(id);
}

async function loadRepoChildren(repoId, force = false) {
  const cur = repoChildren[repoId];
  if (!force && cur && (cur.loading || cur.rows)) return;
  repoChildren[repoId] = { loading: true, rows: null, error: false };
  try {
    const all = await api(`/api/appstore/repos/${repoId}/charts`);
    repoChildren[repoId] = { loading: false, rows: Array.isArray(all) ? all : [], error: false };
  } catch (e) {
    repoChildren[repoId] = { loading: false, rows: null, error: true };
  }
}

async function toggleRepo(r) {
  if (expandedRepos.has(r.id)) { expandedRepos.delete(r.id); return; }
  expandedRepos.add(r.id);
  await loadRepoChildren(r.id);
}

async function toggleAllRepos() {
  if (allReposExpanded.value) { expandedRepos.clear(); return; }
  repoS.rows.forEach(r => expandedRepos.add(r.id));
  await Promise.all(repoS.rows.map(r => loadRepoChildren(r.id)));
}

function toggleTree() {
  treeOpen.value = !treeOpen.value;
  localStorage.setItem('cloudops_store_tree', treeOpen.value ? '1' : '0');
}

async function onRepoPage({ offset, limit }) {
  repoS.offset = offset;
  repoS.limit = limit;
  await loadRepos();
}

/* ---------------- Chart 分页列表 ---------------- */
let chartSeq = 0;
let chartLoadedId = null;
let lastChartKw = '';
async function loadCharts() {
  if (!activeRepo.value) return;
  const rid = activeRepo.value.id;
  const seq = ++chartSeq;
  lastChartKw = chartS.keyword;
  chartS.loading = true;
  try {
    const res = await api(`/api/appstore/repos/${rid}/charts?` + qs({
      paged: 1, keyword: chartS.keyword, limit: chartS.limit, offset: chartS.offset,
    }));
    if (seq !== chartSeq) return;
    const rows = res.rows || [];
    const total = res.total || 0;
    if (!rows.length && total > 0 && chartS.offset > 0) {
      chartS.offset = Math.max(0, Math.floor((total - 1) / chartS.limit) * chartS.limit);
      return loadCharts();
    }
    chartS.rows = rows;
    chartS.total = total;
    chartLoadedId = rid;
  } catch (e) {
    if (seq === chartSeq) { chartS.rows = []; chartS.total = 0; }
    toast(e.message || String(e), 'err');
  } finally {
    if (seq === chartSeq) chartS.loading = false;
  }
}

async function selectRepo(r) {
  if (!r) return;
  const same = activeRepo.value && activeRepo.value.id === r.id && chartLoadedId === r.id;
  activeRepo.value = r;
  if (same) return;
  clearTimeout(chartKwTimer);
  chartS.keyword = '';
  chartS.offset = 0;
  await loadCharts();
}

async function onChartPage({ offset, limit }) {
  chartS.offset = offset;
  chartS.limit = limit;
  await loadCharts();
}

/* ---------------- 模板 / 实例分页列表 ---------------- */
let tplSeq = 0;
let lastTplKw = '';
async function loadTemplates() {
  const seq = ++tplSeq;
  lastTplKw = tplS.keyword;
  tplS.loading = true;
  try {
    const res = await api('/api/appstore/templates?' + qs({
      paged: 1, keyword: tplS.keyword, limit: tplS.limit, offset: tplS.offset,
    }));
    if (seq !== tplSeq) return;
    const rows = res.rows || [];
    const total = res.total || 0;
    if (!rows.length && total > 0 && tplS.offset > 0) {
      tplS.offset = Math.max(0, Math.floor((total - 1) / tplS.limit) * tplS.limit);
      return loadTemplates();
    }
    tplS.rows = rows;
    tplS.total = total;
  } catch (e) {
    if (seq === tplSeq) { tplS.rows = []; tplS.total = 0; }
    toast(e.message || String(e), 'err');
  } finally {
    if (seq === tplSeq) tplS.loading = false;
  }
}

async function onTplPage({ offset, limit }) {
  tplS.offset = offset;
  tplS.limit = limit;
  await loadTemplates();
}

let instSeq = 0;
let lastInstKw = '';
async function loadInstances() {
  const seq = ++instSeq;
  lastInstKw = instS.keyword;
  instS.loading = true;
  try {
    const res = await api('/api/appstore/instances?' + qs({
      paged: 1, keyword: instS.keyword, limit: instS.limit, offset: instS.offset,
    }));
    if (seq !== instSeq) return;
    const rows = res.rows || [];
    const total = res.total || 0;
    if (!rows.length && total > 0 && instS.offset > 0) {
      instS.offset = Math.max(0, Math.floor((total - 1) / instS.limit) * instS.limit);
      return loadInstances();
    }
    instS.rows = rows;
    instS.total = total;
  } catch (e) {
    if (seq === instSeq) { instS.rows = []; instS.total = 0; }
    toast(e.message || String(e), 'err');
  } finally {
    if (seq === instSeq) instS.loading = false;
  }
}

async function onInstPage({ offset, limit }) {
  instS.offset = offset;
  instS.limit = limit;
  await loadInstances();
}

/* ---------------- 搜索防抖 ---------------- */
let repoKwTimer = null;
let chartKwTimer = null;
let tplKwTimer = null;
let instKwTimer = null;

watch(() => repoS.keyword, () => {
  clearTimeout(repoKwTimer);
  repoKwTimer = setTimeout(() => {
    if (repoS.keyword === lastRepoKw) return;
    repoS.offset = 0;
    loadRepos();
  }, 280);
});
watch(() => chartS.keyword, () => {
  clearTimeout(chartKwTimer);
  chartKwTimer = setTimeout(() => {
    if (chartS.keyword === lastChartKw) return;
    chartS.offset = 0;
    loadCharts();
  }, 280);
});
watch(() => tplS.keyword, () => {
  clearTimeout(tplKwTimer);
  tplKwTimer = setTimeout(() => {
    if (tplS.keyword === lastTplKw) return;
    tplS.offset = 0;
    loadTemplates();
  }, 280);
});
watch(() => instS.keyword, () => {
  clearTimeout(instKwTimer);
  instKwTimer = setTimeout(() => {
    if (instS.keyword === lastInstKw) return;
    instS.offset = 0;
    loadInstances();
  }, 280);
});

watch(tab, (t) => {
  if (t === 'templates') { if (!tplS.rows.length) loadTemplates(); }
  else if (t === 'instances') { if (!instS.rows.length) loadInstances(); }
  else if (t === 'store' && activeRepo.value && chartLoadedId !== activeRepo.value.id) loadCharts();
  if (String(route.query.tab || 'store') !== t) {
    router.replace({ path: '/appstore', query: { ...route.query, tab: t } });
  }
});

watch(() => route.query.tab, (v) => {
  const t = VALID_TABS.includes(String(v || '')) ? String(v) : 'store';
  if (tab.value !== t) tab.value = t;
});

/* ---------------- 仓库 / 模板 / 实例操作 ---------------- */
function openRepoModal() {
  repoErr.value = '';
  showRepo.value = true;
}

async function doAddRepo() {
  repoErr.value = '';
  if (!repoForm.value.name || !repoForm.value.url) { repoErr.value = '仓库名称和地址不能为空'; return false; }
  try {
    const res = await api('/api/appstore/repos', { method: 'POST', body: repoForm.value });
    toast('应用仓库已添加', 'ok');
    showRepo.value = false;
    repoForm.value = { name: '', display_name: '', url: '', description: '' };
    clearTimeout(repoKwTimer);
    repoS.keyword = '';
    repoS.offset = 0;
    await Promise.all([loadStats(), loadRepos()]);
    const created = res && res.id ? repoS.rows.find(x => x.id === res.id) : null;
    if (created) await selectRepo(created);
  } catch (e) { repoErr.value = e.message || String(e); return false; }
}

async function refreshRepo(r) {
  refreshing.value = r.id;
  try {
    const res = await api(`/api/appstore/repos/${r.id}/refresh`, { method: 'POST' });
    toast(`已刷新，共 ${res.chart_count || 0} 个 chart`, 'ok');
    delete repoChildren[r.id];
    await Promise.all([loadStats(), loadRepos()]);
    if (activeRepo.value && activeRepo.value.id === r.id) {
      if (expandedRepos.has(r.id)) await loadRepoChildren(r.id, true);
      await loadCharts();
    }
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { refreshing.value = 0; }
}

function openTplFromChart(c) {
  tplRepo.value = activeRepo.value;
  tplForm.value = {
    name: c.name, chart: c.name, version: c.version || '',
    description: c.description || '', values: '{}',
  };
  tplErr.value = '';
  showTpl.value = true;
}

async function doAddTpl() {
  tplErr.value = '';
  try {
    const values = tplForm.value.values || '{}';
    JSON.parse(values);
    await api('/api/appstore/templates', {
      method: 'POST',
      body: { ...tplForm.value, repo_id: tplRepo.value ? tplRepo.value.id : null },
    });
    toast('应用模板已保存', 'ok');
    showTpl.value = false;
    clearTimeout(tplKwTimer);
    tplS.keyword = '';
    tplS.offset = 0;
    tab.value = 'templates';
    await Promise.all([loadStats(), loadTemplates()]);
  } catch (e) { tplErr.value = e.message || String(e); return false; }
}

function openDeploy(c) {
  deployForm.value = {
    name: c.name, chart: c.name, version: c.version || '',
    namespace: 'default', values: '{}',
  };
  deployErr.value = '';
  showDeploy.value = true;
}

async function doDeploy() {
  deployErr.value = '';
  if (!deployForm.value.name || !deployForm.value.chart) { deployErr.value = '应用名称和 chart 不能为空'; return false; }
  try {
    const res = await api('/api/appstore/instances', { method: 'POST', body: deployForm.value });
    toast(res.status === 'deployed' ? '应用已发布' : '应用发布失败，请查看状态', res.status === 'deployed' ? 'ok' : 'warn');
    showDeploy.value = false;
    clearTimeout(instKwTimer);
    instS.keyword = '';
    instS.offset = 0;
    tab.value = 'instances';
    await Promise.all([loadStats(), loadInstances()]);
  } catch (e) { deployErr.value = e.message || String(e); return false; }
}

function askDelete(type, id, name) {
  confirmDel.value = { type, id, name };
}

function onTplClick(e) {
  const btn = e.target.closest('button[data-act="del-tpl"]');
  if (!btn) return;
  askDelete('template', Number(btn.dataset.id), btn.dataset.name || '');
}

function onInstClick(e) {
  const btn = e.target.closest('button[data-act="del-inst"]');
  if (!btn) return;
  askDelete('instance', Number(btn.dataset.id), btn.dataset.name || '');
}

async function doDelete() {
  const c = confirmDel.value;
  if (!c) return false;
  try {
    if (c.type === 'repo') {
      await api(`/api/appstore/repos/${c.id}`, { method: 'DELETE' });
      if (activeRepo.value && activeRepo.value.id === c.id) { activeRepo.value = null; chartLoadedId = null; }
      delete repoChildren[c.id];
      expandedRepos.delete(c.id);
    } else if (c.type === 'template') {
      await api(`/api/appstore/templates/${c.id}`, { method: 'DELETE' });
    } else {
      await api(`/api/appstore/instances/${c.id}`, { method: 'DELETE' });
    }
    toast('已删除', 'ok');
    confirmDel.value = null;
    if (c.type === 'repo') { await Promise.all([loadStats(), loadRepos()]); }
    else if (c.type === 'template') { await Promise.all([loadStats(), loadTemplates()]); }
    else { await Promise.all([loadStats(), loadInstances()]); }
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}

/* ---------------- 表格列 ---------------- */
const tplCols = [
  { title: '模板名称', html: t => `<b>${esc(t.name)}</b>` },
  { title: 'Chart', html: t => `<span class="mono">${esc(t.chart)}</span> <span class="muted small">${esc(t.version || '')}</span>` },
  { title: '来源仓库', html: t => `<span class="badge badge-muted">${esc(t.repo_name || '-')}</span>` },
  { title: '说明', html: t => `<span class="muted small">${esc((t.description || '').slice(0, 50) || '-')}</span>` },
  { title: '操作', width: '76px', html: t => `<button class="btn btn-xs btn-danger" data-act="del-tpl" data-id="${esc(t.id)}" data-name="${esc(t.name)}">删除</button>` },
];
const instCols = [
  { title: '应用', html: i => `<b>${esc(i.name)}</b><div class="muted small mono">${esc(i.chart)} ${esc(i.version || '')}</div>` },
  { title: '命名空间', html: i => `<span class="badge badge-info">${esc(i.namespace || 'default')}</span>` },
  { title: '状态', html: i => {
      const m = { deployed: 'ok', deploying: 'info', failed: 'err' };
      return `<span class="badge badge-${m[i.status] || 'muted'}">${esc(i.status || '-')}</span>`;
    } },
  { title: '发布时间', html: i => `<span class="muted small nowrap">${esc(fmtTime(i.created_at))}</span>` },
  { title: '操作', width: '76px', html: i => `<button class="btn btn-xs btn-danger" data-act="del-inst" data-id="${esc(i.id)}" data-name="${esc(i.name)}">删除</button>` },
];

onMounted(async () => {
  await Promise.all([loadStats(), loadRepos()]);
});

onBeforeUnmount(() => {
  clearTimeout(repoKwTimer);
  clearTimeout(chartKwTimer);
  clearTimeout(tplKwTimer);
  clearTimeout(instKwTimer);
});
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>应用商店</h2>
        <p class="muted">Helm 仓库管理 · 应用模板 · 应用实例发布 · 服务订阅与中间件管理</p>
      </div>
      <div class="hero-actions">
        <button v-if="tab === 'store'" class="btn btn-primary" @click="openRepoModal">＋ 添加仓库</button>
        <button v-else-if="tab === 'services'" class="btn" @click="tab = 'store'">← 返回 Helm 仓库</button>
      </div>
    </div>

    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-label">Helm 仓库</div><div class="kpi-val">{{ stats.stores || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">☰</div><div><div class="kpi-label">应用模板</div><div class="kpi-val">{{ stats.templates || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">⇪</div><div><div class="kpi-label">应用实例</div><div class="kpi-val">{{ stats.instances || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-label">已部署</div><div class="kpi-val">{{ stats.running || 0 }}</div></div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="tabs">
          <button :class="['tab', { active: tab === 'store' }]" @click="tab = 'store'">Helm 仓库</button>
          <button :class="['tab', { active: tab === 'templates' }]" @click="tab = 'templates'">应用模板 <span class="tab-count">{{ stats.templates || 0 }}</span></button>
          <button :class="['tab', { active: tab === 'instances' }]" @click="tab = 'instances'">应用实例发布 <span class="tab-count">{{ stats.instances || 0 }}</span></button>
          <button :class="['tab', { active: tab === 'services' }]" @click="tab = 'services'">服务订阅 <span class="tab-count">{{ svcStats.total || 0 }}</span></button>
        </div>
      </div>

      <!-- Helm 仓库 -->
      <div v-if="tab === 'store'" class="card-body no-pad">
        <div class="store-layout">
          <aside class="store-side">
            <div class="store-side-head">
              <div class="store-side-title"><span>仓库列表</span><span class="badge badge-muted">{{ repoS.total }}</span></div>
              <button class="btn btn-xs btn-ghost" :disabled="!repoS.rows.length" @click="toggleAllRepos">{{ allReposExpanded ? '折叠全部' : '展开全部' }}</button>
            </div>
            <div class="search-box">
              <span class="search-ico">⌕</span>
              <input v-model="repoS.keyword" class="inp search-inp" placeholder="搜索仓库名称 / 地址 / 说明" />
              <button v-if="repoS.keyword" class="search-clear" title="清空" @click="repoS.keyword = ''">×</button>
            </div>
            <div class="tree-root">
              <button class="tree-root-row" :aria-expanded="treeOpen" @click="toggleTree">
                <span class="tree-caret">{{ treeOpen ? '▾' : '▸' }}</span>
                <span class="tree-root-label">全部仓库</span>
                <span class="badge badge-muted">{{ repoS.total }}</span>
              </button>
              <div v-show="treeOpen" class="tree-children">
                <div v-if="repoS.loading && !repoS.rows.length" class="empty small">加载中...</div>
                <div v-else-if="!repoS.rows.length" class="empty small">{{ repoS.keyword ? '未找到匹配的仓库' : '暂无仓库，请先添加' }}</div>
                <div v-for="r in repoS.rows" :key="r.id" class="tree-node" :class="{ active: activeRepo && activeRepo.id === r.id }">
                  <div class="tree-row" @click="selectRepo(r)">
                    <button class="tree-caret-btn" :title="isRepoExpanded(r.id) ? '折叠' : '展开'" @click.stop="toggleRepo(r)">
                      {{ isRepoExpanded(r.id) ? '▾' : '▸' }}
                    </button>
                    <div class="tree-main">
                      <div class="tree-title">
                        <b class="ellipsis">{{ r.display_name || r.name }}</b>
                        <span class="badge badge-muted">{{ r.chart_count || 0 }}</span>
                      </div>
                      <div class="muted small mono ellipsis">{{ r.url }}</div>
                    </div>
                  </div>
                  <div class="tree-actions">
                    <button class="btn btn-xs" :disabled="refreshing === r.id" @click.stop="refreshRepo(r)">{{ refreshing === r.id ? '刷新中...' : '刷新' }}</button>
                    <button class="btn btn-xs btn-danger" @click.stop="askDelete('repo', r.id, r.display_name || r.name)">删除</button>
                  </div>
                  <div v-show="isRepoExpanded(r.id)" class="tree-sub">
                    <div v-if="repoChildren[r.id] && repoChildren[r.id].loading" class="tree-leaf muted small">加载中...</div>
                    <div v-else-if="repoChildren[r.id] && repoChildren[r.id].error" class="tree-leaf muted small">加载失败</div>
                    <template v-else-if="repoChildren[r.id] && repoChildren[r.id].rows">
                      <div v-if="!repoChildren[r.id].rows.length" class="tree-leaf muted small">暂无 chart</div>
                      <button v-for="c in repoChildren[r.id].rows.slice(0, 8)" :key="c.name" class="tree-leaf leaf-chart" :title="c.description || c.name" @click.stop="openDeploy(c)">
                        <span class="mono ellipsis">{{ c.name }}</span>
                        <span class="muted small">{{ c.version || '-' }}</span>
                      </button>
                      <div v-if="repoChildren[r.id].rows.length > 8" class="tree-leaf muted small">+{{ repoChildren[r.id].rows.length - 8 }} Chart</div>
                    </template>
                  </div>
                </div>
                <div v-if="repoS.loading && repoS.rows.length" class="tree-leaf muted small">加载中...</div>
                <Pager v-if="repoS.total > repoS.limit" compact :total="repoS.total" :limit="repoS.limit" :offset="repoS.offset" @change="onRepoPage" />
              </div>
            </div>
          </aside>

          <section class="store-main">
            <template v-if="activeRepo">
              <div class="store-main-head">
                <div class="store-main-title">
                  <b>{{ activeRepo.display_name || activeRepo.name }}</b>
                  <span class="badge badge-info">{{ activeRepo.chart_count || 0 }} Chart</span>
                  <span class="muted small mono ellipsis">{{ activeRepo.url }}</span>
                </div>
                <div class="store-main-tools">
                  <div class="search-box main-search">
                    <span class="search-ico">⌕</span>
                    <input v-model="chartS.keyword" class="inp search-inp" placeholder="搜索 Chart 名称 / 版本 / 说明" />
                    <button v-if="chartS.keyword" class="search-clear" title="清空" @click="chartS.keyword = ''">×</button>
                  </div>
                  <button class="btn btn-sm" :disabled="refreshing === activeRepo.id" @click="refreshRepo(activeRepo)">{{ refreshing === activeRepo.id ? '刷新中...' : '刷新索引' }}</button>
                </div>
              </div>
              <div class="store-chart-meta muted small">
                <span>共</span> <b>{{ chartS.total }}</b> <span>条</span>
              </div>
              <div v-if="chartS.loading && !chartS.rows.length" class="empty">加载中...</div>
              <div v-else-if="chartS.rows.length" class="store-grid">
                <div v-for="c in chartS.rows" :key="c.name" class="store-card">
                  <div class="store-card-head">
                    <b class="ellipsis" :title="c.name">{{ c.name }}</b>
                    <span class="badge badge-info">{{ c.version || '-' }}</span>
                  </div>
                  <div class="muted small store-card-desc">{{ c.description || '暂无说明' }}</div>
                  <div v-if="c.app_version" class="store-card-meta muted small"><span>应用版本</span> <span class="mono">{{ c.app_version }}</span></div>
                  <div class="store-card-actions">
                    <button class="btn btn-xs btn-primary" @click="openDeploy(c)">发布</button>
                    <button class="btn btn-xs" @click="openTplFromChart(c)">存为模板</button>
                  </div>
                </div>
              </div>
              <div v-else class="empty">{{ chartS.keyword ? '未找到匹配的 Chart' : '暂无 chart，点击「刷新索引」拉取' }}</div>
              <Pager v-if="chartS.total > 0" :total="chartS.total" :limit="chartS.limit" :offset="chartS.offset" :page-sizes="[12, 24, 48]" @change="onChartPage" />
            </template>
            <div v-else class="empty">请选择左侧仓库查看 Chart</div>
          </section>
        </div>
      </div>

      <!-- 应用模板 -->
      <div v-else-if="tab === 'templates'" class="card-body no-pad">
        <div class="list-toolbar">
          <div class="search-box">
            <span class="search-ico">⌕</span>
            <input v-model="tplS.keyword" class="inp search-inp" placeholder="搜索模板名称 / Chart / 仓库 / 说明" />
            <button v-if="tplS.keyword" class="search-clear" title="清空" @click="tplS.keyword = ''">×</button>
          </div>
          <span class="muted small"><span>共</span> <b>{{ tplS.total }}</b> <span>条</span></span>
        </div>
        <div @click="onTplClick">
          <div v-if="tplS.loading && !tplS.rows.length" class="empty">加载中...</div>
          <DataTable v-else-if="tplS.rows.length" :columns="tplCols" :rows="tplS.rows" />
          <div v-else class="empty">{{ tplS.keyword ? '未找到匹配的模板' : '暂无应用模板' }}</div>
        </div>
        <Pager v-if="tplS.total > 0" :total="tplS.total" :limit="tplS.limit" :offset="tplS.offset" @change="onTplPage" />
      </div>

      <!-- 服务订阅（合并自原服务订阅页：目录 / 订阅 / 自动发现 / 批量导入 / 动态配置） -->
      <div v-else-if="tab === 'services'" class="card-body">
        <ServiceSubscriptionPanel @changed="loadStats" />
      </div>

      <!-- 应用实例发布 -->
      <div v-else class="card-body no-pad">
        <div class="list-toolbar">
          <div class="search-box">
            <span class="search-ico">⌕</span>
            <input v-model="instS.keyword" class="inp search-inp" placeholder="搜索应用名称 / Chart / 命名空间 / 状态" />
            <button v-if="instS.keyword" class="search-clear" title="清空" @click="instS.keyword = ''">×</button>
          </div>
          <span class="muted small"><span>共</span> <b>{{ instS.total }}</b> <span>条</span></span>
        </div>
        <div @click="onInstClick">
          <div v-if="instS.loading && !instS.rows.length" class="empty">加载中...</div>
          <DataTable v-else-if="instS.rows.length" :columns="instCols" :rows="instS.rows" />
          <div v-else class="empty">{{ instS.keyword ? '未找到匹配的实例' : '暂无应用实例' }}</div>
        </div>
        <Pager v-if="instS.total > 0" :total="instS.total" :limit="instS.limit" :offset="instS.offset" @change="onInstPage" />
      </div>
    </div>

    <!-- 添加仓库 -->
    <Modal v-model="showRepo" title="添加应用仓库" width="520px" ok-text="添加" :action="doAddRepo">
      <div class="form">
        <label class="field"><span>仓库名称 *</span><input v-model="repoForm.name" placeholder="例如 bitnami" /></label>
        <label class="field"><span>显示名称</span><input v-model="repoForm.display_name" placeholder="例如 Bitnami Charts" /></label>
        <label class="field"><span>仓库地址 *</span><input v-model="repoForm.url" placeholder="https://charts.bitnami.com/bitnami" /></label>
        <label class="field"><span>说明</span><input v-model="repoForm.description" placeholder="仓库说明" /></label>
        <div v-if="repoErr" class="err">{{ repoErr }}</div>
      </div>
    </Modal>

    <!-- 保存模板 -->
    <Modal v-model="showTpl" title="保存为应用模板" width="560px" ok-text="保存" :action="doAddTpl">
      <div class="form">
        <label class="field"><span>模板名称 *</span><input v-model="tplForm.name" /></label>
        <label class="field"><span>Chart *</span><input v-model="tplForm.chart" /></label>
        <label class="field"><span>版本</span><input v-model="tplForm.version" /></label>
        <label class="field"><span>说明</span><input v-model="tplForm.description" /></label>
        <label class="field"><span>values (JSON)</span><textarea v-model="tplForm.values" rows="5" class="mono"></textarea></label>
        <div v-if="tplErr" class="err">{{ tplErr }}</div>
      </div>
    </Modal>

    <!-- 发布应用 -->
    <Modal v-model="showDeploy" title="发布应用" width="560px" ok-text="发布" :action="doDeploy">
      <div class="form">
        <label class="field"><span>应用名称 *</span><input v-model="deployForm.name" /></label>
        <label class="field"><span>Chart *</span><input v-model="deployForm.chart" /></label>
        <label class="field"><span>版本</span><input v-model="deployForm.version" /></label>
        <label class="field"><span>命名空间</span><input v-model="deployForm.namespace" /></label>
        <label class="field"><span>values (JSON)</span><textarea v-model="deployForm.values" rows="5" class="mono"></textarea></label>
        <div v-if="deployErr" class="err">{{ deployErr }}</div>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmOpen" title="删除确认"
      :message="confirmDel ? `确定删除「${esc(confirmDel.name)}」吗？` : ''" :action="doDelete" />
  </div>
</template>

<style scoped>
.store-layout { display: grid; grid-template-columns: 292px 1fr; gap: 16px; padding: 16px; align-items: start; }
.store-side { border-right: 1px solid var(--border); padding-right: 14px; min-width: 0; }
.store-side-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.store-side-title { display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 12px; font-weight: 600; }
.search-box { position: relative; display: flex; align-items: center; }
.search-ico { position: absolute; left: 10px; color: var(--dim); font-size: 14px; pointer-events: none; }
.search-inp { width: 100%; padding-left: 28px; padding-right: 28px; }
.search-clear {
  position: absolute; right: 6px; width: 20px; height: 20px; border: none; border-radius: 50%;
  background: transparent; color: var(--muted); cursor: pointer; line-height: 1; font-size: 15px;
}
.search-clear:hover { background: rgba(59, 130, 246, .15); color: var(--text); }
.tree-root { margin-top: 10px; }
.tree-root-row {
  display: flex; align-items: center; gap: 7px; width: 100%; padding: 7px 8px; border: 1px solid var(--border);
  border-radius: 8px; background: var(--panel-2); color: var(--text); cursor: pointer; font-size: 12.5px; font-weight: 600;
}
.tree-root-row:hover { border-color: var(--primary); }
.tree-root-label { flex: 1; text-align: left; }
.tree-caret { width: 12px; text-align: center; color: var(--muted); font-size: 11px; }
.tree-children { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; max-height: 560px; overflow-y: auto; padding-right: 2px; }
.tree-node { border: 1px solid var(--border); border-radius: 9px; background: var(--panel-2); overflow: hidden; transition: border-color .15s; }
.tree-node:hover, .tree-node.active { border-color: var(--primary); }
.tree-node.active { box-shadow: inset 3px 0 0 var(--primary); }
.tree-row { display: flex; align-items: flex-start; gap: 4px; padding: 8px 8px 4px; cursor: pointer; min-width: 0; }
.tree-main { flex: 1; min-width: 0; }
.tree-title { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 2px; }
.tree-caret-btn {
  width: 18px; height: 20px; flex: none; border: none; background: transparent; color: var(--muted);
  cursor: pointer; font-size: 11px; padding: 0; border-radius: 4px;
}
.tree-caret-btn:hover { background: rgba(59, 130, 246, .14); color: var(--text); }
.tree-actions { display: flex; gap: 6px; padding: 0 8px 8px 28px; }
.tree-sub { border-top: 1px dashed var(--border); padding: 5px 8px 7px 28px; display: flex; flex-direction: column; gap: 2px; }
.tree-leaf { padding: 3px 4px; border-radius: 5px; font-size: 11.5px; text-align: left; }
.leaf-chart {
  display: flex; align-items: center; justify-content: space-between; gap: 6px; width: 100%;
  border: none; background: transparent; color: var(--text); cursor: pointer;
}
.leaf-chart:hover { background: rgba(59, 130, 246, .12); color: var(--primary); }
.store-main { min-width: 0; }
.store-main-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px; flex-wrap: wrap; }
.store-main-title { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.store-main-title .mono { max-width: 320px; }
.store-main-tools { display: flex; align-items: center; gap: 8px; }
.main-search { width: 290px; }
.store-chart-meta { margin-bottom: 10px; }
.store-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
.store-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 6px; background: var(--panel-2); }
.store-card-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.store-card-desc { min-height: 32px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.store-card-meta { display: flex; gap: 5px; align-items: center; }
.store-card-actions { display: flex; gap: 6px; margin-top: 4px; }
.list-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 14px; border-bottom: 1px solid var(--border); }
.list-toolbar .search-box { width: 340px; max-width: 100%; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tabs { display: flex; gap: 6px; flex-wrap: wrap; }
.tab { background: transparent; border: 1px solid transparent; color: var(--muted); padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; display: inline-flex; align-items: center; gap: 6px; }
.tab.active { background: var(--primary-soft, rgba(59, 130, 246, .15)); color: var(--primary); border-color: var(--primary); }
.tab-count { font-size: 10.5px; padding: 1px 6px; border-radius: 999px; background: rgba(59, 130, 246, .16); color: var(--primary); font-variant-numeric: tabular-nums; }
@media (max-width: 1000px) {
  .store-layout { grid-template-columns: 1fr; }
  .store-side { border-right: none; border-bottom: 1px solid var(--border); padding-right: 0; padding-bottom: 12px; }
  .main-search { width: 100%; }
  .store-main-tools { width: 100%; flex-wrap: wrap; }
}
</style>
