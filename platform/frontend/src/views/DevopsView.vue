<script setup>
import { computed, onMounted, reactive, ref } from 'vue';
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
const tab = ref('builds');

const detail = ref(null);
const detailOpen = computed({ get: () => !!detail.value, set: v => { if (!v) detail.value = null; } });

const showRepo = ref(false);
const editing = ref(null);
const repoForm = reactive({ name: '', url: '', branch: 'main', credentials: '', dockerfile: 'Dockerfile', image: '', description: '' });
const repoErr = ref('');

const showBuild = ref(false);
const buildForm = reactive({ repo_id: 0, branch: '', tag: '', image: '', pipeline_id: 0 });
const buildErr = ref('');

const confirmDel = ref(null);
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });

async function load() {
  loading.value = true;
  try {
    const [s, r, b, p] = await Promise.all([
      api('/api/devops/stats'), api('/api/devops/repos'),
      api('/api/devops/builds?limit=100'), api('/api/pipelines').catch(() => []),
    ]);
    stats.value = s; repos.value = r; builds.value = b; pipelines.value = Array.isArray(p) ? p : [];
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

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
  try {
    const res = await api('/api/devops/repos/' + r.id + '/test', { method: 'POST', body: {} });
    toast(res.ok ? '仓库可达：' + (res.branches || []).slice(0, 3).join(', ') : '仓库不可达：' + res.detail,
      res.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message || String(e), 'err'); }
}

function openBuild() {
  Object.assign(buildForm, { repo_id: repos.value[0]?.id || 0, branch: '', tag: '', image: '', pipeline_id: 0 });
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
    await load();
    return true;
  } catch (e) { buildErr.value = e.message || String(e); return false; }
}

async function viewBuild(b) {
  try {
    detail.value = await api('/api/devops/builds/' + b.id);
  } catch (e) { toast(e.message || String(e), 'err'); }
}

async function doDelete() {
  if (!confirmDel.value) return;
  try {
    await api('/api/devops/repos/' + confirmDel.value.id, { method: 'DELETE' });
    toast('仓库已删除', 'ok');
    confirmDel.value = null;
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); }
}

const statusBadge = s => s === 'success' ? '<span class="badge badge-ok">成功</span>'
  : s === 'running' ? '<span class="badge badge-info">构建中</span>'
  : s === 'failed' ? '<span class="badge badge-err">失败</span>'
  : '<span class="badge badge-muted">' + esc(s || '-') + '</span>';

const buildCols = [
  { title: 'ID', width: '70px', html: b => `<span class="mono">#${b.id}</span>` },
  { title: '仓库 / 分支', html: b => `<b>${esc(b.repo_name)}</b><div class="muted small mono">${esc(b.branch)}</div>` },
  { title: '镜像', html: b => `<span class="mono small">${esc(b.image)}</span>` },
  { title: '提交', html: b => `<span class="mono small">${esc(b.commit_id || '-')}</span>` },
  { title: '状态', html: b => statusBadge(b.status) },
  { title: '触发', html: b => `<span class="small muted">${esc(b.trigger)} · ${esc(b.user || '')}</span>` },
  { title: '开始时间', html: b => `<span class="muted small nowrap">${esc(b.started_at || '')}</span>` },
  { title: '操作', cls: 'actions', html: b => `<button class="btn-link" data-build="${b.id}">查看日志</button>` },
];

const repoCols = [
  { title: '仓库', html: r => `<b>${esc(r.name)}</b><div class="muted small">${esc(r.description || '')}</div>` },
  { title: 'URL', html: r => `<span class="mono small">${esc(r.url)}</span>` },
  { title: '分支', html: r => `<span class="badge badge-muted">${esc(r.branch)}</span>` },
  { title: '目标镜像', html: r => `<span class="mono small">${esc(r.image || '-')}</span>` },
  { title: '凭据', html: r => r.has_credentials ? '<span class="badge badge-ok">已配置</span>' : '<span class="badge badge-muted">无</span>' },
  { title: '操作', cls: 'actions', html: r =>
      `<button class="btn-link" data-test="${r.id}">测试</button> ` +
      `<button class="btn-link" data-edit="${r.id}">编辑</button> ` +
      `<button class="btn-link warn" data-del="${r.id}">删除</button>` },
];

function onTable(ev) {
  const t = ev.target.closest('[data-build],[data-test],[data-edit],[data-del]');
  if (!t) return;
  if (t.dataset.build) viewBuild(builds.value.find(x => x.id === Number(t.dataset.build)));
  else if (t.dataset.test) testRepo(repos.value.find(x => x.id === Number(t.dataset.test)));
  else if (t.dataset.edit) openRepo(repos.value.find(x => x.id === Number(t.dataset.edit)));
  else if (t.dataset.del) confirmDel.value = repos.value.find(x => x.id === Number(t.dataset.del));
}
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>DevOps 流水线</h2>
        <p class="muted">SCM 仓库 / CI 构建 / 构建日志 / 联动部署（KubeSphere 风格 DevOps）</p>
      </div>
      <div class="hero-actions">
        <button v-if="tab === 'builds'" class="btn btn-primary" @click="openBuild">＋ 触发构建</button>
        <button v-else class="btn btn-primary" @click="openRepo(null)">＋ 添加仓库</button>
      </div>
    </div>

    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">⇪</div><div><div class="kpi-label">构建总数</div><div class="kpi-val">{{ stats.total }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-label">成功</div><div class="kpi-val">{{ stats.success }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">◌</div><div><div class="kpi-label">构建中</div><div class="kpi-val">{{ stats.running }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">⛁</div><div><div class="kpi-label">SCM 仓库</div><div class="kpi-val">{{ stats.repos }}</div></div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="tabs">
          <button :class="['tab', { active: tab === 'builds' }]" @click="tab = 'builds'">构建记录</button>
          <button :class="['tab', { active: tab === 'repos' }]" @click="tab = 'repos'">SCM 仓库</button>
        </div>
      </div>
      <div class="card-body no-pad" @click="onTable">
        <DataTable v-if="tab === 'builds'" :columns="buildCols" :rows="builds" empty="暂无构建记录" />
        <DataTable v-else :columns="repoCols" :rows="repos" empty="暂无 SCM 仓库" />
      </div>
    </div>

    <!-- 添加/编辑仓库 -->
    <Modal v-model="showRepo" :title="editing ? '编辑 SCM 仓库' : '添加 SCM 仓库'" width="560px"
      :ok-text="editing ? '保存' : '添加'" :action="saveRepo">
      <div class="form">
        <label class="field"><span>仓库名称 *</span><input v-model="repoForm.name" placeholder="如 my-app" :disabled="!!editing" /></label>
        <label class="field"><span>Git URL *</span><input v-model="repoForm.url" placeholder="https://github.com/org/repo.git" /></label>
        <label class="field"><span>分支</span><input v-model="repoForm.branch" placeholder="main" /></label>
        <label class="field"><span>Dockerfile</span><input v-model="repoForm.dockerfile" placeholder="Dockerfile" /></label>
        <label class="field"><span>目标镜像</span><input v-model="repoForm.image" placeholder="registry/repo（tag 自动生成）" /></label>
        <label class="field"><span>凭据（Token）</span><input v-model="repoForm.credentials" type="password" :placeholder="editing ? '留空表示不修改' : '可选'" /></label>
        <label class="field"><span>说明</span><input v-model="repoForm.description" placeholder="用途备注" /></label>
        <div v-if="repoErr" class="err">{{ repoErr }}</div>
      </div>
    </Modal>

    <!-- 触发构建 -->
    <Modal v-model="showBuild" title="触发 CI 构建" width="520px" ok-text="开始构建" :action="submitBuild">
      <div class="form">
        <label class="field"><span>SCM 仓库 *</span>
          <select v-model.number="buildForm.repo_id"><option v-for="r in repos" :key="r.id" :value="r.id">{{ r.name }}</option></select>
        </label>
        <label class="field"><span>分支</span><input v-model="buildForm.branch" placeholder="留空使用仓库默认分支" /></label>
        <label class="field"><span>镜像 Tag</span><input v-model="buildForm.tag" placeholder="留空自动生成时间戳" /></label>
        <label class="field"><span>目标镜像</span><input v-model="buildForm.image" placeholder="留空使用仓库目标镜像" /></label>
        <label class="field"><span>构建后部署流水线</span>
          <select v-model.number="buildForm.pipeline_id">
            <option :value="0">不联动</option>
            <option v-for="p in pipelines" :key="p.id" :value="p.id">{{ p.name }}</option>
          </select>
        </label>
        <div class="hint">构建通过 K8s Job（kaniko）执行；未配置 builder 镜像时按记录式构建生成镜像地址，供部署流水线消费。</div>
        <div v-if="buildErr" class="err">{{ buildErr }}</div>
      </div>
    </Modal>

    <!-- 构建日志 -->
    <Modal v-model="detailOpen" title="构建日志" width="720px" hide-ok cancel-text="关闭">
      <div v-if="detail" class="build-log">
        <div class="detail-meta">
          <span class="badge badge-info">#{{ detail.id }} {{ detail.repo_name }}</span>
          <span v-html="statusBadge(detail.status)"></span>
          <span class="badge badge-muted">{{ detail.image }}</span>
        </div>
        <pre>{{ detail.log || '暂无日志' }}</pre>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmOpen" title="删除仓库"
      :message="confirmDel ? `确定删除仓库「${esc(confirmDel.name)}」吗？` : ''" :action="doDelete" />
  </div>
</template>

<style scoped>
.hint { font-size: 12px; color: var(--muted); line-height: 1.5; }
.build-log pre { margin-top: 12px; padding: 12px; background: rgba(0,0,0,.25); border-radius: 8px; font-size: 12px; line-height: 1.6; white-space: pre-wrap; word-break: break-all; max-height: 420px; overflow: auto; }
.detail-meta { display: flex; gap: 8px; flex-wrap: wrap; }
</style>
