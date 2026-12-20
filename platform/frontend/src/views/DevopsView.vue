<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { fmtTime, esc } from '../utils';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import DataTable from '../components/DataTable.vue';

const stats = ref({ total: 0, success: 0, running: 0, failed: 0, repos: 0 });
const repos = ref([]);
const builds = ref([]);
const pipelines = ref([]);
const loading = ref(true);
const refreshing = ref(false);
const tab = ref('builds');
const buildFilter = ref('all');
const buildKeyword = ref('');
const repoKeyword = ref('');
const testState = reactive({});
const testDetail = reactive({});

const statusFilters = [
  { key: 'all', label: '全部' },
  { key: 'success', label: '成功' },
  { key: 'running', label: '构建中' },
  { key: 'failed', label: '失败' },
];

let listTimer = null;
let detailTimer = null;

function syncPoll() {
  const hasRunning = builds.value.some(b => b.status === 'running');
  if (hasRunning && !listTimer) listTimer = setInterval(() => fetchData(true), 4000);
  if (!hasRunning && listTimer) { clearInterval(listTimer); listTimer = null; }
}

async function fetchData(silent = false) {
  if (!silent) loading.value = true;
  else refreshing.value = true;
  try {
    const [s, r, b, p] = await Promise.all([
      api('/api/devops/stats'), api('/api/devops/repos'),
      api('/api/devops/builds?limit=100'), api('/api/pipelines').catch(() => []),
    ]);
    stats.value = s || { total: 0, success: 0, running: 0, failed: 0, repos: 0 };
    repos.value = Array.isArray(r) ? r : [];
    builds.value = Array.isArray(b) ? b : [];
    pipelines.value = Array.isArray(p) ? p : [];
  } catch (e) {
    if (!silent) toast(e.message || String(e), 'err');
  } finally {
    loading.value = false;
    refreshing.value = false;
    syncPoll();
  }
}
function load() { return fetchData(false); }
onMounted(load);
onBeforeUnmount(() => {
  if (listTimer) { clearInterval(listTimer); listTimer = null; }
  stopDetailPoll();
});

/* ---------------- 筛选与统计 ---------------- */
const statusCounts = computed(() => {
  const c = { all: builds.value.length, success: 0, running: 0, failed: 0 };
  builds.value.forEach(b => { if (c[b.status] !== undefined) c[b.status] += 1; });
  return c;
});

const pipelineName = id => (pipelines.value.find(p => p.id === id) || {}).name || '';

const filteredBuilds = computed(() => {
  const kw = buildKeyword.value.trim().toLowerCase();
  return builds.value.filter(b => {
    if (buildFilter.value !== 'all' && b.status !== buildFilter.value) return false;
    if (!kw) return true;
    return [b.repo_name, b.branch, b.image, b.tag, b.commit_id, b.trigger, b.user, pipelineName(b.pipeline_id)]
      .some(v => String(v || '').toLowerCase().includes(kw));
  });
});

const filteredRepos = computed(() => {
  const kw = repoKeyword.value.trim().toLowerCase();
  if (!kw) return repos.value;
  return repos.value.filter(r =>
    [r.name, r.url, r.branch, r.image, r.dockerfile, r.description]
      .some(v => String(v || '').toLowerCase().includes(kw)));
});

function pickStatus(st) {
  tab.value = 'builds';
  buildFilter.value = st;
}
function pickRepos() {
  tab.value = 'repos';
}
function switchTab(t) {
  tab.value = t;
}
function clearBuildFilter() {
  buildFilter.value = 'all';
  buildKeyword.value = '';
}
function clearRepoFilter() {
  repoKeyword.value = '';
}

/* ---------------- 展示辅助 ---------------- */
const statusBadge = s => s === 'success' ? '<span class="badge badge-ok">成功</span>'
  : s === 'running' ? '<span class="badge badge-info">构建中</span>'
  : s === 'failed' ? '<span class="badge badge-err">失败</span>'
  : '<span class="badge badge-muted">' + esc(s || '-') + '</span>';

const triggerText = t => ({ manual: '手动', ci: 'CI 联动', system: '系统' }[t] || t || '-');

function buildDuration(b) {
  if (!b || !b.started_at) return '-';
  const start = new Date(String(b.started_at).replace(' ', 'T')).getTime();
  const end = b.finished_at ? new Date(String(b.finished_at).replace(' ', 'T')).getTime()
    : (b.status === 'running' ? Date.now() : NaN);
  if (isNaN(start) || isNaN(end) || end < start) return '-';
  const sec = Math.round((end - start) / 1000);
  if (sec < 60) return sec + ' 秒';
  if (sec < 3600) return Math.floor(sec / 60) + ' 分 ' + (sec % 60) + ' 秒';
  return Math.floor(sec / 3600) + ' 小时 ' + Math.floor((sec % 3600) / 60) + ' 分';
}

const testHtml = r => {
  const s = testState[r.id];
  if (s === 'testing') return '<span class="badge badge-info">测试中...</span>';
  if (s === 'ok') return '<span class="badge badge-ok">可达</span>';
  if (s === 'fail') return `<span class="badge badge-err" title="${esc(testDetail[r.id] || '仓库不可达')}">不可达</span>`;
  return '<span class="dim small">未测试</span>';
};

const buildCols = [
  { title: 'ID', width: '64px', html: b => `<span class="mono dim">#${b.id}</span>` },
  {
    title: '仓库 / 分支',
    html: b => `<b>${esc(b.repo_name)}</b><div class="repo-sub"><span class="mono">${esc(b.branch || '-')}</span></div>`,
  },
  {
    title: '镜像',
    html: b => `<span class="mono img-cell" title="${esc(b.image)}">${esc(b.image)}</span>`,
  },
  {
    title: '提交',
    html: b => b.commit_id
      ? `<span class="mono small commit-chip" title="${esc(b.commit_id)}">${esc(b.commit_id)}</span>`
      : '<span class="dim small">-</span>',
  },
  { title: '状态', html: b => statusBadge(b.status) },
  {
    title: '触发 / 流水线',
    html: b => {
      const pn = pipelineName(b.pipeline_id);
      const line = `<span class="small muted">${esc(triggerText(b.trigger))}${b.user ? ' · ' + esc(b.user) : ''}</span>`;
      if (!pn) return line;
      return `${line}<div class="small"><span class="badge badge-purple">${esc(pn)}</span></div>`;
    },
  },
  {
    title: '开始时间 / 耗时',
    html: b => `<span class="small nowrap">${esc(fmtTime(b.started_at))}</span><div class="dim small nowrap">${esc(buildDuration(b))}</div>`,
  },
  { title: '操作', cls: 'actions', html: b => `<button class="btn-link" data-build="${b.id}">查看日志</button>` },
];

const repoCols = [
  {
    title: '仓库',
    html: r => `<b>${esc(r.name)}</b><div class="muted small repo-desc">${esc(r.description || '—')}</div>`,
  },
  {
    title: 'Git URL',
    html: r => `<span class="mono img-cell" title="${esc(r.url)}">${esc(r.url)}</span>`,
  },
  {
    title: '分支 / 构建配置',
    html: r => `<span class="badge badge-muted">${esc(r.branch || 'main')}</span>` +
      `<div class="dim small mono" style="margin-top:3px">${esc(r.dockerfile || 'Dockerfile')}</div>`,
  },
  {
    title: '目标镜像',
    html: r => `<span class="mono small">${esc(r.image || r.name)}</span>`,
  },
  {
    title: '凭据',
    html: r => r.has_credentials ? '<span class="badge badge-ok">已配置</span>' : '<span class="badge badge-muted">无</span>',
  },
  { title: '连通性', html: r => testHtml(r) },
  {
    title: '操作', cls: 'actions',
    html: r =>
      `<button class="btn-link" data-repo-build="${r.id}">▶ 构建</button> ` +
      `<button class="btn-link" data-test="${r.id}">测试</button> ` +
      `<button class="btn-link" data-edit="${r.id}">编辑</button> ` +
      `<button class="btn-link warn" data-del="${r.id}">删除</button>`,
  },
];

function onTable(ev) {
  const t = ev.target.closest('[data-build],[data-test],[data-edit],[data-del],[data-repo-build]');
  if (!t) return;
  if (t.dataset.build) viewBuild(builds.value.find(x => x.id === Number(t.dataset.build)));
  else if (t.dataset.repoBuild) openBuild(repos.value.find(x => x.id === Number(t.dataset.repoBuild)));
  else if (t.dataset.test) testRepo(repos.value.find(x => x.id === Number(t.dataset.test)));
  else if (t.dataset.edit) openRepo(repos.value.find(x => x.id === Number(t.dataset.edit)));
  else if (t.dataset.del) confirmDel.value = repos.value.find(x => x.id === Number(t.dataset.del));
}

/* ---------------- SCM 仓库 ---------------- */
const showRepo = ref(false);
const editing = ref(null);
const repoForm = reactive({ name: '', url: '', branch: 'main', credentials: '', dockerfile: 'Dockerfile', image: '', description: '' });
const repoErr = ref('');

function openRepo(c) {
  editing.value = c ? c.id : null;
  Object.assign(repoForm, {
    name: c ? c.name : '', url: c ? c.url : '', branch: c ? c.branch : 'main',
    credentials: '', dockerfile: c ? c.dockerfile : 'Dockerfile',
    image: c ? c.image : '', description: c ? c.description : '',
  });
  repoErr.value = '';
  showRepo.value = true;
}

async function saveRepo() {
  repoErr.value = '';
  if (!repoForm.name.trim() || !repoForm.url.trim()) { repoErr.value = '仓库名称和 URL 不能为空'; return false; }
  try {
    const body = { ...repoForm };
    if (editing.value && !body.credentials) delete body.credentials;
    if (editing.value) await api('/api/devops/repos/' + editing.value, { method: 'PUT', body });
    else await api('/api/devops/repos', { method: 'POST', body });
    toast(editing.value ? '仓库已更新' : '仓库已添加', 'ok');
    showRepo.value = false;
    await load();
    return true;
  } catch (e) { repoErr.value = e.message || String(e); return false; }
}

async function testRepo(r) {
  if (!r) return;
  testState[r.id] = 'testing';
  testDetail[r.id] = '';
  try {
    const res = await api('/api/devops/repos/' + r.id + '/test', { method: 'POST', body: {} });
    testState[r.id] = res.ok ? 'ok' : 'fail';
    testDetail[r.id] = res.ok ? ((res.branches || []).slice(0, 3).join(', ') || '仓库可达') : (res.detail || '仓库不可达');
    toast(res.ok ? '仓库可达：' + (res.detail || '仓库可达') : '仓库不可达：' + (res.detail || ''),
      res.ok ? 'ok' : 'err');
  } catch (e) {
    testState[r.id] = 'fail';
    testDetail[r.id] = e.message || String(e);
    toast(e.message || String(e), 'err');
  }
}

/* ---------------- 触发构建 ---------------- */
const showBuild = ref(false);
const buildForm = reactive({ repo_id: 0, branch: '', tag: '', image: '', pipeline_id: 0 });
const buildErr = ref('');
const buildRepo = computed(() => repos.value.find(r => r.id === buildForm.repo_id) || null);

function openBuild(preset) {
  const id = preset && typeof preset === 'object' ? preset.id : (typeof preset === 'number' ? preset : (repos.value[0]?.id || 0));
  Object.assign(buildForm, { repo_id: id, branch: '', tag: '', image: '', pipeline_id: 0 });
  buildErr.value = '';
  showBuild.value = true;
}

async function submitBuild() {
  buildErr.value = '';
  if (!buildForm.repo_id) { buildErr.value = '请选择 SCM 仓库'; return false; }
  try {
    const r = await api('/api/devops/builds', { method: 'POST', body: buildForm });
    toast('构建已触发：' + r.image, 'ok');
    showBuild.value = false;
    tab.value = 'builds';
    await load();
    return true;
  } catch (e) { buildErr.value = e.message || String(e); return false; }
}

/* ---------------- 构建日志 ---------------- */
const detail = ref(null);
const detailOpen = computed({
  get: () => !!detail.value,
  set: v => { if (!v) { stopDetailPoll(); detail.value = null; } },
});
const detailLogLines = computed(() => {
  const raw = (detail.value && detail.value.log) || '';
  const lines = raw.replace(/\r/g, '').replace(/\n+$/, '').split('\n');
  return lines.length === 1 && lines[0] === '' ? [] : lines;
});

function stopDetailPoll() {
  if (detailTimer) { clearTimeout(detailTimer); detailTimer = null; }
}
function scheduleDetailPoll() {
  stopDetailPoll();
  if (!detail.value || detail.value.status !== 'running') return;
  detailTimer = setTimeout(async () => {
    if (!detail.value) return;
    const bid = detail.value.id;
    const prev = detail.value.status;
    try {
      const v = await api('/api/devops/builds/' + bid);
      if (detail.value && detail.value.id === bid) detail.value = v;
      const idx = builds.value.findIndex(x => x.id === bid);
      if (idx >= 0) builds.value[idx] = v;
      if (prev === 'running' && v.status !== 'running') fetchData(true);
    } catch (e) { /* 保留上次日志继续轮询 */ }
    scheduleDetailPoll();
  }, 2000);
}

async function viewBuild(b) {
  if (!b) return;
  stopDetailPoll();
  try {
    detail.value = await api('/api/devops/builds/' + b.id);
    scheduleDetailPoll();
  } catch (e) { toast(e.message || String(e), 'err'); }
}

async function copyLog() {
  const txt = (detail.value && detail.value.log) || '';
  if (!txt) return toast('暂无日志可复制', 'info');
  try {
    await navigator.clipboard.writeText(txt);
    toast('日志已复制', 'ok');
  } catch (e) { toast('复制失败，请手动选择日志文本', 'err'); }
}

function downloadLog() {
  if (!detail.value) return;
  const txt = detail.value.log || '';
  const blob = new Blob([txt], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'build-' + detail.value.id + '.log';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 500);
}

/* ---------------- 删除仓库 ---------------- */
const confirmDel = ref(null);
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });

async function doDelete() {
  if (!confirmDel.value) return false;
  try {
    await api('/api/devops/repos/' + confirmDel.value.id, { method: 'DELETE' });
    toast('仓库已删除', 'ok');
    delete testState[confirmDel.value.id];
    delete testDetail[confirmDel.value.id];
    confirmDel.value = null;
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}
</script>

<template>
  <div class="page devops-page">
    <div class="dev-hero">
      <div>
        <div class="dev-hero-title"><span class="dev-hero-ico">⚒</span>DevOps 流水线</div>
        <div class="dev-hero-sub">SCM 仓库 / CI 构建 / 构建日志 / 联动部署</div>
      </div>
      <div class="dev-hero-actions">
        <button class="btn btn-ghost btn-sm dev-refresh" :disabled="refreshing" title="刷新数据" @click="fetchData(true)">
          {{ refreshing ? '刷新中...' : '↻ 刷新' }}
        </button>
        <button class="btn btn-sm" :class="tab === 'repos' ? 'btn-primary' : ''" @click="openRepo(null)">＋ 添加仓库</button>
        <button class="btn btn-sm" :class="tab === 'builds' ? 'btn-primary' : ''" :disabled="!repos.length" :title="repos.length ? '触发一次 CI 构建' : '请先添加 SCM 仓库'" @click="openBuild()">▶ 触发构建</button>
      </div>
    </div>

    <div class="grid grid-5 dev-kpis">
      <button type="button" class="card kpi dev-kpi" :class="{ active: tab === 'builds' && buildFilter === 'all' }" @click="pickStatus('all')">
        <div class="kpi-top"><span class="kpi-label">构建总数</span><span class="kpi-ico" style="background: rgba(59,130,246,.16); color:#60a5fa">⇪</span></div>
        <div class="kpi-value" style="color:#60a5fa">{{ stats.total }}</div>
        <div class="kpi-sub"><span>全部构建记录</span></div>
      </button>
      <button type="button" class="card kpi dev-kpi" :class="{ active: tab === 'builds' && buildFilter === 'success' }" @click="pickStatus('success')">
        <div class="kpi-top"><span class="kpi-label">成功</span><span class="kpi-ico" style="background: rgba(34,197,94,.14); color:#4ade80">✓</span></div>
        <div class="kpi-value" style="color:#4ade80">{{ stats.success }}</div>
        <div class="kpi-sub"><span>构建成功次数</span></div>
      </button>
      <button type="button" class="card kpi dev-kpi" :class="{ active: tab === 'builds' && buildFilter === 'running' }" @click="pickStatus('running')">
        <div class="kpi-top"><span class="kpi-label">构建中</span><span class="kpi-ico" style="background: rgba(34,211,238,.13); color:#22d3ee">◌</span></div>
        <div class="kpi-value" style="color:#22d3ee">{{ stats.running }}</div>
        <div class="kpi-sub"><span>实时自动刷新</span></div>
      </button>
      <button type="button" class="card kpi dev-kpi" :class="{ active: tab === 'builds' && buildFilter === 'failed' }" @click="pickStatus('failed')">
        <div class="kpi-top"><span class="kpi-label">失败</span><span class="kpi-ico" style="background: rgba(239,68,68,.15); color:#f87171">✕</span></div>
        <div class="kpi-value" style="color:#f87171">{{ stats.failed }}</div>
        <div class="kpi-sub"><span>构建失败次数</span></div>
      </button>
      <button type="button" class="card kpi dev-kpi" :class="{ active: tab === 'repos' }" @click="pickRepos">
        <div class="kpi-top"><span class="kpi-label">SCM 仓库</span><span class="kpi-ico" style="background: rgba(167,139,250,.15); color:#c4b5fd">☍</span></div>
        <div class="kpi-value" style="color:#c4b5fd">{{ stats.repos }}</div>
        <div class="kpi-sub"><span>已接入代码仓库</span></div>
      </button>
    </div>

    <div class="card dev-card">
      <div class="card-head dev-head">
        <div class="tabs dev-tabs">
          <button type="button" :class="['tab', { active: tab === 'builds' }]" @click="switchTab('builds')">
            构建记录<span class="cnt">{{ stats.total }}</span>
          </button>
          <button type="button" :class="['tab', { active: tab === 'repos' }]" @click="switchTab('repos')">
            SCM 仓库<span class="cnt">{{ stats.repos }}</span>
          </button>
        </div>
        <span class="card-hint dev-head-hint">
          {{ tab === 'builds' ? `共 ${filteredBuilds.length} 条构建记录` : `共 ${filteredRepos.length} 个仓库` }}
        </span>
      </div>

      <div class="dev-toolbar">
        <div v-if="tab === 'builds'" class="search-box dev-search">
          <span class="search-ico">⌕</span>
          <input v-model="buildKeyword" class="search-inp" type="text" placeholder="搜索仓库 / 分支 / 镜像 / 提交" />
          <button v-if="buildKeyword" type="button" class="search-clear" title="清空" @click="buildKeyword = ''">×</button>
        </div>
        <div v-if="tab === 'builds'" class="status-pills">
          <button
            v-for="f in statusFilters" :key="f.key" type="button"
            class="status-pill" :class="{ on: buildFilter === f.key }" @click="buildFilter = f.key"
          >
            {{ f.label }}<b>{{ statusCounts[f.key] }}</b>
          </button>
        </div>

        <div v-else class="search-box dev-search">
          <span class="search-ico">⌕</span>
          <input v-model="repoKeyword" class="search-inp" type="text" placeholder="搜索仓库名称 / URL / 分支 / 镜像" />
          <button v-if="repoKeyword" type="button" class="search-clear" title="清空" @click="repoKeyword = ''">×</button>
        </div>
      </div>

      <div class="card-body no-pad" @click="onTable">
        <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>

        <template v-else-if="tab === 'builds'">
          <DataTable v-if="filteredBuilds.length" :columns="buildCols" :rows="filteredBuilds" empty="暂无构建记录" />
          <div v-else class="dev-empty">
            <div class="dev-empty-ico">{{ builds.length ? '⌕' : '⇪' }}</div>
            <div class="dev-empty-title">{{ builds.length ? '没有匹配的构建记录' : '暂无构建记录' }}</div>
            <div class="dev-empty-sub">{{ builds.length ? '试试更换关键词或状态筛选' : '添加 SCM 仓库并触发一次构建，构建日志会显示在这里' }}</div>
            <button v-if="builds.length" type="button" class="btn btn-sm" @click="clearBuildFilter">清除筛选</button>
            <button v-else-if="repos.length" type="button" class="btn btn-primary btn-sm" @click="openBuild()">▶ 触发构建</button>
            <button v-else type="button" class="btn btn-primary btn-sm" @click="openRepo(null)">＋ 添加仓库</button>
          </div>
        </template>

        <template v-else>
          <DataTable v-if="filteredRepos.length" :columns="repoCols" :rows="filteredRepos" empty="暂无 SCM 仓库" />
          <div v-else class="dev-empty">
            <div class="dev-empty-ico">{{ repos.length ? '⌕' : '☍' }}</div>
            <div class="dev-empty-title">{{ repos.length ? '没有匹配的仓库' : '还没有 SCM 仓库' }}</div>
            <div class="dev-empty-sub">{{ repos.length ? '试试更换关键词' : '添加 Git 仓库后，可测试连通性、触发 CI 构建并联动部署流水线' }}</div>
            <button v-if="repos.length" type="button" class="btn btn-sm" @click="clearRepoFilter">清除搜索</button>
            <button v-else type="button" class="btn btn-primary btn-sm" @click="openRepo(null)">＋ 添加仓库</button>
          </div>
        </template>
      </div>
    </div>

    <!-- 添加/编辑仓库 -->
    <Modal v-model="showRepo" :title="editing ? '编辑 SCM 仓库' : '添加 SCM 仓库'" width="620px"
      :ok-text="editing ? '保存' : '添加'" :action="saveRepo">
      <div class="form">
        <div class="form-grid">
          <label class="field"><span>仓库名称 *</span><input v-model="repoForm.name" placeholder="如 my-app" :disabled="!!editing" /></label>
          <label class="field"><span>默认分支</span><input v-model="repoForm.branch" placeholder="main" /></label>
          <label class="field full"><span>Git URL *</span><input v-model="repoForm.url" placeholder="https://github.com/org/repo.git" /></label>
          <label class="field"><span>Dockerfile</span><input v-model="repoForm.dockerfile" placeholder="Dockerfile" /></label>
          <label class="field"><span>目标镜像</span><input v-model="repoForm.image" placeholder="registry/repo（tag 自动生成）" /></label>
          <label class="field full"><span>凭据（Token）</span><input v-model="repoForm.credentials" type="password" :placeholder="editing ? '留空表示不修改' : '可选，用于私有仓库访问'" /></label>
          <label class="field full"><span>说明</span><input v-model="repoForm.description" placeholder="用途备注" /></label>
        </div>
        <div class="form-tip">支持 HTTPS / SSH Git 地址；镜像仓库地址留空时使用仓库名称作为镜像名。</div>
        <div v-if="repoErr" class="form-err">{{ repoErr }}</div>
      </div>
    </Modal>

    <!-- 触发构建 -->
    <Modal v-model="showBuild" title="触发 CI 构建" width="560px" ok-text="开始构建" busy-text="提交中..." :action="submitBuild">
      <div class="form">
        <label class="field"><span>SCM 仓库 *</span>
          <select v-if="repos.length" v-model.number="buildForm.repo_id"><option v-for="r in repos" :key="r.id" :value="r.id">{{ r.name }}</option></select>
          <div v-else class="form-empty">还没有可用的 SCM 仓库，<button type="button" class="btn-link" @click="showBuild = false; openRepo(null)">去添加仓库</button></div>
        </label>
        <div v-if="buildRepo" class="repo-brief">
          <div class="rb-item"><span>默认分支</span><b class="mono">{{ buildRepo.branch || 'main' }}</b></div>
          <div class="rb-item"><span>Dockerfile</span><b class="mono">{{ buildRepo.dockerfile || 'Dockerfile' }}</b></div>
          <div class="rb-item"><span>目标镜像</span><b class="mono">{{ buildRepo.image || buildRepo.name }}</b></div>
        </div>
        <div class="form-grid">
          <label class="field"><span>分支</span><input v-model="buildForm.branch" placeholder="留空使用默认分支" /></label>
          <label class="field"><span>镜像 Tag</span><input v-model="buildForm.tag" placeholder="留空自动生成时间戳" /></label>
          <label class="field"><span>目标镜像</span><input v-model="buildForm.image" placeholder="留空使用仓库目标镜像" /></label>
          <label class="field"><span>构建后部署流水线</span>
            <select v-model.number="buildForm.pipeline_id">
              <option :value="0">不联动</option>
              <option v-for="p in pipelines" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
          </label>
        </div>
        <div class="form-tip">构建通过 K8s Job（kaniko）执行；未配置 builder 镜像时按记录式构建生成镜像地址，供部署流水线消费。</div>
        <div v-if="buildErr" class="form-err">{{ buildErr }}</div>
      </div>
    </Modal>

    <!-- 构建日志 -->
    <Modal v-model="detailOpen" :title="detail ? `构建日志 #${detail.id}` : '构建日志'" width="780px" hide-ok cancel-text="关闭" @close="stopDetailPoll">
      <div v-if="detail" class="build-detail">
        <div class="bd-head">
          <div class="bd-status">
            <span v-html="statusBadge(detail.status)"></span>
            <span class="badge badge-muted">{{ detail.repo_name }} / {{ detail.branch || '-' }}</span>
            <span v-if="detail.status === 'running'" class="bd-live">实时刷新中</span>
          </div>
          <div class="bd-actions">
            <button type="button" class="btn btn-xs" @click="copyLog">复制日志</button>
            <button type="button" class="btn btn-xs" @click="downloadLog">下载日志</button>
          </div>
        </div>
        <div class="bd-meta">
          <div><span>目标镜像</span><b class="mono">{{ detail.image || '-' }}</b></div>
          <div><span>提交</span><b class="mono">{{ detail.commit_id || '-' }}</b></div>
          <div><span>触发</span><b>{{ triggerText(detail.trigger) }}{{ detail.user ? ' · ' + detail.user : '' }}</b></div>
          <div v-if="pipelineName(detail.pipeline_id)"><span>联动流水线</span><b>{{ pipelineName(detail.pipeline_id) }}</b></div>
          <div><span>开始时间</span><b>{{ detail.started_at || '-' }}</b></div>
          <div><span>耗时</span><b>{{ buildDuration(detail) }}</b></div>
        </div>
        <div class="log-box">
          <template v-if="detailLogLines.length">
            <div v-for="(line, i) in detailLogLines" :key="i" class="log-row">
              <span class="log-no">{{ i + 1 }}</span><span class="log-text">{{ line }}</span>
            </div>
          </template>
          <div v-else class="log-empty">暂无日志</div>
        </div>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmOpen" title="删除仓库"
      :message="confirmDel ? `确定删除仓库「${esc(confirmDel.name)}」吗？` : ''" :action="doDelete" />
  </div>
</template>

<style scoped>
.devops-page { padding-bottom: 8px; }
.dev-hero {
  display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
  padding: 18px 22px; margin-bottom: 16px; border-radius: var(--radius);
  background: linear-gradient(120deg, rgba(59,130,246,.16), rgba(34,211,238,.08) 55%, transparent);
  border: 1px solid var(--border-2);
}
.dev-hero-title { font-size: 20px; font-weight: 700; letter-spacing: .3px; display: flex; align-items: center; gap: 9px; }
.dev-hero-ico {
  width: 34px; height: 34px; border-radius: 10px; display: inline-flex; align-items: center; justify-content: center;
  background: rgba(59,130,246,.18); color: #93c5fd; font-size: 17px;
}
.dev-hero-sub { color: var(--muted); font-size: 12.5px; margin-top: 5px; }
.dev-hero-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.dev-refresh:disabled { opacity: .55; cursor: wait; }

.dev-kpis { margin-bottom: 16px; }
.dev-kpi {
  display: block; width: 100%; text-align: left; cursor: pointer; color: var(--text); font-family: inherit;
  transition: transform .14s, border-color .14s, box-shadow .14s;
}
.dev-kpi:hover { transform: translateY(-2px); border-color: rgba(59,130,246,.55); box-shadow: 0 12px 26px rgba(0,0,0,.28); }
.dev-kpi.active { border-color: var(--cyan); box-shadow: 0 0 0 1px rgba(34,211,238,.35), 0 10px 24px rgba(0,0,0,.22); }
.dev-kpi .kpi-value { font-variant-numeric: tabular-nums; }

.dev-card { overflow: hidden; }
.dev-head { padding: 0 16px; min-height: 45px; border-bottom: 1px solid var(--border); }
.dev-tabs { margin-bottom: 0; border-bottom: none; align-items: stretch; }
.dev-tabs .tab { background: transparent; border: none; border-bottom: 2px solid transparent; padding: 12px 14px 10px; font-family: inherit; font-size: 13px; }
.dev-tabs .tab.active { color: var(--text); border-bottom-color: var(--cyan); }
.dev-tabs .tab .cnt {
  display: inline-block; min-width: 18px; padding: 0 5px; margin-left: 5px; border-radius: 999px;
  background: rgba(148,163,184,.14); color: var(--muted); font-size: 10.5px; font-weight: 600; text-align: center;
}
.dev-tabs .tab.active .cnt { background: rgba(34,211,238,.16); color: var(--cyan); }
.dev-head-hint { white-space: nowrap; }

.dev-toolbar {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 12px 16px; border-bottom: 1px solid var(--border); background: rgba(12,24,43,.35);
}
.search-box { position: relative; display: flex; align-items: center; }
.dev-search { width: 290px; max-width: 100%; }
.search-ico { position: absolute; left: 10px; color: var(--dim); font-size: 14px; pointer-events: none; }
.search-inp { width: 100%; padding-left: 28px; padding-right: 28px; height: 31px; font-size: 12.5px; }
.search-clear {
  position: absolute; right: 6px; width: 20px; height: 20px; border: none; border-radius: 50%;
  background: transparent; color: var(--muted); cursor: pointer; line-height: 1; font-size: 15px;
}
.search-clear:hover { background: rgba(59,130,246,.15); color: var(--text); }

.status-pills { display: inline-flex; align-items: center; gap: 4px; padding: 3px; border-radius: 9px; background: rgba(12,24,43,.55); border: 1px solid var(--border); }
.status-pill {
  display: inline-flex; align-items: center; gap: 5px; height: 25px; padding: 0 10px;
  border: none; border-radius: 7px; background: transparent; color: var(--muted);
  font-family: inherit; font-size: 12px; cursor: pointer; white-space: nowrap;
}
.status-pill b { font-size: 10.5px; font-weight: 600; font-variant-numeric: tabular-nums; opacity: .8; }
.status-pill:hover { color: var(--text); background: rgba(59,130,246,.1); }
.status-pill.on { background: rgba(59,130,246,.2); color: #93c5fd; }
.status-pill.on b { opacity: 1; }

.repo-sub { margin-top: 2px; color: var(--muted); }
.repo-sub .mono { font-size: 11px; }
.img-cell { display: inline-block; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; }
.repo-desc { max-width: 240px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.commit-chip { display: inline-block; padding: 1px 6px; border-radius: 5px; background: rgba(148,163,184,.12); color: var(--muted); }

.dev-empty { padding: 46px 16px 52px; text-align: center; }
.dev-empty-ico {
  width: 52px; height: 52px; margin: 0 auto 12px; border-radius: 15px; display: grid; place-items: center;
  font-size: 24px; color: var(--cyan); background: rgba(34,211,238,.1); border: 1px solid rgba(34,211,238,.18);
}
.dev-empty-title { font-size: 14px; font-weight: 600; margin-bottom: 5px; }
.dev-empty-sub { color: var(--muted); font-size: 12.5px; max-width: 460px; margin: 0 auto 15px; line-height: 1.6; }

.form-tip { color: var(--muted); font-size: 11.5px; line-height: 1.6; padding: 8px 10px; border-radius: 8px; background: rgba(59,130,246,.07); border: 1px solid rgba(59,130,246,.14); }
.form-err { margin-top: 10px; padding: 8px 10px; border-radius: 8px; color: #f87171; font-size: 12px; background: rgba(239,68,68,.1); border: 1px solid rgba(239,68,68,.35); }
.form-empty { height: 32px; display: flex; align-items: center; padding: 0 2px; color: var(--muted); font-size: 12.5px; }

.repo-brief {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-bottom: 14px;
  padding: 10px 12px; border-radius: 9px; background: rgba(12,24,43,.45); border: 1px solid var(--border);
}
.rb-item { min-width: 0; }
.rb-item span { display: block; color: var(--dim); font-size: 10.5px; margin-bottom: 3px; }
.rb-item b { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; font-size: 11.5px; }

.build-detail { display: flex; flex-direction: column; gap: 10px; }
.bd-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.bd-status { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.bd-live { color: var(--cyan); font-size: 11.5px; }
.bd-actions { display: flex; gap: 6px; }
.bd-meta {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 14px;
  padding: 10px 12px; border-radius: 9px; background: rgba(12,24,43,.42); border: 1px solid var(--border);
}
.bd-meta > div { min-width: 0; }
.bd-meta span { display: block; color: var(--dim); font-size: 10.5px; margin-bottom: 2px; }
.bd-meta b { display: block; font-size: 12px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.log-box {
  background: #081221; border: 1px solid var(--border); border-radius: 9px; max-height: 430px; overflow: auto;
  font-family: "Cascadia Code", Consolas, "Courier New", monospace; font-size: 11.8px; line-height: 1.65; padding: 6px 0;
}
.log-row { display: flex; gap: 10px; padding: 0 12px; }
.log-row:hover { background: rgba(59,130,246,.08); }
.log-no { flex: none; width: 28px; text-align: right; color: var(--dim); user-select: none; }
.log-text { flex: 1; min-width: 0; white-space: pre-wrap; word-break: break-word; }
.log-empty { padding: 28px 12px; text-align: center; color: var(--dim); font-family: inherit; }

@media (max-width: 760px) {
  .dev-head { flex-wrap: wrap; padding: 0 10px; }
  .dev-head-hint { display: none; }
  .dev-toolbar { padding: 10px; }
  .dev-search { width: 100%; }
  .bd-meta { grid-template-columns: 1fr 1fr; }
  .repo-brief { grid-template-columns: 1fr; }
}

:root[data-theme="light"] .dev-hero { background: linear-gradient(120deg, rgba(37,99,235,.10), rgba(8,145,178,.05) 55%, transparent); }
:root[data-theme="light"] .dev-toolbar,
:root[data-theme="light"] .repo-brief,
:root[data-theme="light"] .bd-meta { background: rgba(241,245,249,.75); }
:root[data-theme="light"] .status-pills { background: #fff; }
:root[data-theme="light"] .status-pill.on { background: rgba(37,99,235,.12); color: #1d4ed8; }
:root[data-theme="light"] .log-box { background: #f8fafc; }
:root[data-theme="light"] .search-inp { background: #fff; }
:root[data-theme="light"] .dev-kpi:hover { box-shadow: 0 10px 24px rgba(30,58,110,.12); }
</style>
