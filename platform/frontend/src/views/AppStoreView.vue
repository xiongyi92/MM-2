<script setup>
import { computed, onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { esc, fmtTime } from '../utils';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import DataTable from '../components/DataTable.vue';

const stats = ref({ stores: 0, templates: 0, instances: 0, running: 0 });
const repos = ref([]);
const charts = ref([]);
const activeRepo = ref(null);
const templates = ref([]);
const instances = ref([]);
const loading = ref(true);
const tab = ref('store'); // store | templates | instances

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

const confirmDel = ref(null); // { type, id, name }
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });

async function load() {
  loading.value = true;
  try {
    const [s, r, t, i] = await Promise.all([
      api('/api/appstore/stats'), api('/api/appstore/repos'),
      api('/api/appstore/templates'), api('/api/appstore/instances'),
    ]);
    stats.value = s; repos.value = r; templates.value = t; instances.value = i;
    if (repos.value.length && !activeRepo.value) activeRepo.value = repos.value[0];
    if (activeRepo.value) await loadCharts(activeRepo.value.id);
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}

async function loadCharts(repoId) {
  try {
    charts.value = await api(`/api/appstore/repos/${repoId}/charts`);
    const r = repos.value.find(x => x.id === repoId);
    if (r) activeRepo.value = r;
  } catch (e) { charts.value = []; }
}

async function selectRepo(r) {
  activeRepo.value = r;
  await loadCharts(r.id);
}

async function doAddRepo() {
  repoErr.value = '';
  if (!repoForm.value.name || !repoForm.value.url) { repoErr.value = '仓库名称和地址不能为空'; return; }
  try {
    await api('/api/appstore/repos', { method: 'POST', body: repoForm.value });
    toast('应用仓库已添加', 'ok');
    showRepo.value = false;
    repoForm.value = { name: '', display_name: '', url: '', description: '' };
    await load();
  } catch (e) { repoErr.value = e.message || String(e); }
}

async function refreshRepo(r) {
  refreshing.value = r.id;
  try {
    const res = await api(`/api/appstore/repos/${r.id}/refresh`, { method: 'POST' });
    toast(`已刷新，共 ${res.chart_count || 0} 个 chart`, 'ok');
    await load();
    if (activeRepo.value && activeRepo.value.id === r.id) await loadCharts(r.id);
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
    let values = tplForm.value.values || '{}';
    JSON.parse(values);
    await api('/api/appstore/templates', {
      method: 'POST',
      body: { ...tplForm.value, repo_id: tplRepo.value ? tplRepo.value.id : null },
    });
    toast('应用模板已保存', 'ok');
    showTpl.value = false;
    await load();
    tab.value = 'templates';
  } catch (e) { tplErr.value = e.message || String(e); }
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
  if (!deployForm.value.name || !deployForm.value.chart) { deployErr.value = '应用名称和 chart 不能为空'; return; }
  try {
    const res = await api('/api/appstore/instances', { method: 'POST', body: deployForm.value });
    toast(res.status === 'deployed' ? '应用已发布' : '应用发布失败，请查看状态', res.status === 'deployed' ? 'ok' : 'warn');
    showDeploy.value = false;
    await load();
    tab.value = 'instances';
  } catch (e) { deployErr.value = e.message || String(e); }
}

async function doDelete() {
  const c = confirmDel.value;
  if (!c) return;
  try {
    if (c.type === 'repo') await api(`/api/appstore/repos/${c.id}`, { method: 'DELETE' });
    else if (c.type === 'template') await api(`/api/appstore/templates/${c.id}`, { method: 'DELETE' });
    else await api(`/api/appstore/instances/${c.id}`, { method: 'DELETE' });
    toast('已删除', 'ok');
    confirmDel.value = null;
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); }
}

const chartCols = [
  { title: 'Chart', html: c => `<b>${esc(c.name)}</b><div class="muted small">${esc(c.display_name || '')}</div>` },
  { title: '版本', html: c => `<span class="badge badge-info">${esc(c.version || '-')}</span>` },
  { title: '应用版本', html: c => `<span class="mono muted">${esc(c.app_version || '-')}</span>` },
  { title: '说明', html: c => `<span class="muted small">${esc((c.description || '').slice(0, 60) || '-')}</span>` },
];
const tplCols = [
  { title: '模板名称', html: t => `<b>${esc(t.name)}</b>` },
  { title: 'Chart', html: t => `<span class="mono">${esc(t.chart)}</span> <span class="muted small">${esc(t.version || '')}</span>` },
  { title: '来源仓库', html: t => `<span class="badge badge-muted">${esc(t.repo_name || '-')}</span>` },
  { title: '说明', html: t => `<span class="muted small">${esc((t.description || '').slice(0, 50) || '-')}</span>` },
];
const instCols = [
  { title: '应用', html: i => `<b>${esc(i.name)}</b><div class="muted small mono">${esc(i.chart)} ${esc(i.version || '')}</div>` },
  { title: '命名空间', html: i => `<span class="badge badge-info">${esc(i.namespace || 'default')}</span>` },
  { title: '状态', html: i => {
      const m = { deployed: 'ok', deploying: 'info', failed: 'err' };
      return `<span class="badge badge-${m[i.status] || 'muted'}">${esc(i.status || '-')}</span>`;
    } },
  { title: '发布时间', html: i => `<span class="muted small nowrap">${esc(fmtTime(i.created_at))}</span>` },
];

function rowActions(type, item) {
  if (type === 'repo') return `<button class="btn btn-xs" data-act="refresh">刷新</button> <button class="btn btn-xs btn-danger" data-act="del">删除</button>`;
  if (type === 'template') return `<button class="btn btn-xs btn-danger" data-act="del">删除</button>`;
  return `<button class="btn btn-xs btn-danger" data-act="del">删除</button>`;
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>应用商店</h2>
        <p class="muted">Helm 仓库管理 · 应用模板 · 应用实例发布（KubeSphere 风格 App Store）</p>
      </div>
      <div class="hero-actions">
        <button class="btn btn-primary" @click="showRepo = true">＋ 添加仓库</button>
      </div>
    </div>

    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-label">应用仓库</div><div class="kpi-val">{{ stats.stores || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">☰</div><div><div class="kpi-label">应用模板</div><div class="kpi-val">{{ stats.templates || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">⇪</div><div><div class="kpi-label">应用实例</div><div class="kpi-val">{{ stats.instances || 0 }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-label">已部署</div><div class="kpi-val">{{ stats.running || 0 }}</div></div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="tabs">
          <button :class="['tab', { active: tab === 'store' }]" @click="tab = 'store'">应用仓库</button>
          <button :class="['tab', { active: tab === 'templates' }]" @click="tab = 'templates'">应用模板</button>
          <button :class="['tab', { active: tab === 'instances' }]" @click="tab = 'instances'">应用实例</button>
        </div>
      </div>

      <div v-if="tab === 'store'" class="card-body no-pad">
        <div class="store-layout">
          <div class="store-side">
            <div class="store-side-title">仓库列表</div>
            <div v-if="!repos.length" class="empty small">暂无仓库，请先添加</div>
            <div v-for="r in repos" :key="r.id" :class="['store-repo', { active: activeRepo && activeRepo.id === r.id }]" @click="selectRepo(r)">
              <div class="store-repo-top">
                <b>{{ r.display_name || r.name }}</b>
                <span class="badge badge-muted">{{ r.chart_count || 0 }}</span>
              </div>
              <div class="muted small mono ellipsis">{{ r.url }}</div>
              <div class="store-repo-actions">
                <button class="btn btn-xs" :disabled="refreshing === r.id" @click.stop="refreshRepo(r)">{{ refreshing === r.id ? '刷新中...' : '刷新' }}</button>
                <button class="btn btn-xs btn-danger" @click.stop="confirmDel = { type: 'repo', id: r.id, name: r.display_name || r.name }">删除</button>
              </div>
            </div>
          </div>
          <div class="store-main">
            <div v-if="activeRepo" class="store-main-head">
              <div>
                <b>{{ activeRepo.display_name || activeRepo.name }}</b>
                <span class="muted small mono">{{ activeRepo.url }}</span>
              </div>
              <button class="btn btn-sm" :disabled="refreshing === activeRepo.id" @click="refreshRepo(activeRepo)">刷新索引</button>
            </div>
            <DataTable v-if="charts.length" :columns="chartCols" :rows="charts" />
            <div v-else class="empty">暂无 chart，点击「刷新索引」拉取</div>
            <div v-if="charts.length" class="store-grid">
              <div v-for="c in charts" :key="c.name" class="store-card">
                <div class="store-card-head">
                  <b class="ellipsis">{{ c.name }}</b>
                  <span class="badge badge-info">{{ c.version || '-' }}</span>
                </div>
                <div class="muted small store-card-desc">{{ c.description || '暂无说明' }}</div>
                <div class="store-card-actions">
                  <button class="btn btn-xs btn-primary" @click="openDeploy(c)">发布</button>
                  <button class="btn btn-xs" @click="openTplFromChart(c)">存为模板</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-else-if="tab === 'templates'" class="card-body no-pad">
        <DataTable v-if="templates.length" :columns="tplCols" :rows="templates" />
        <div v-else class="empty">暂无应用模板</div>
      </div>

      <div v-else class="card-body no-pad">
        <DataTable v-if="instances.length" :columns="instCols" :rows="instances" />
        <div v-else class="empty">暂无应用实例</div>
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
      :message="confirmDel ? `确定删除「${confirmDel.name}」吗？` : ''" :action="doDelete" />
  </div>
</template>

<style scoped>
.store-layout { display: grid; grid-template-columns: 260px 1fr; gap: 16px; padding: 16px; }
.store-side { border-right: 1px solid var(--border); padding-right: 14px; }
.store-side-title { color: var(--muted); font-size: 12px; margin-bottom: 8px; }
.store-repo { border: 1px solid var(--border); border-radius: 9px; padding: 10px; margin-bottom: 8px; cursor: pointer; transition: border-color .15s; }
.store-repo:hover, .store-repo.active { border-color: var(--primary); }
.store-repo-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 4px; }
.store-repo-actions { display: flex; gap: 6px; margin-top: 8px; }
.store-main { min-width: 0; }
.store-main-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.store-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; margin-top: 14px; }
.store-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 6px; }
.store-card-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.store-card-desc { min-height: 32px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.store-card-actions { display: flex; gap: 6px; margin-top: 4px; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tabs { display: flex; gap: 6px; }
.tab { background: transparent; border: 1px solid transparent; color: var(--muted); padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; }
.tab.active { background: var(--primary-soft, rgba(59,130,246,.15)); color: var(--primary); border-color: var(--primary); }
</style>
