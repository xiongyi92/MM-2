<script setup>
import { computed, onMounted, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { esc } from '../utils';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import DataTable from '../components/DataTable.vue';

const stats = ref({ total: 0, active: 0 });
const clusters = ref([]);
const loading = ref(true);

const detail = ref(null);
const detailOpen = computed({ get: () => !!detail.value, set: v => { if (!v) detail.value = null; } });
const detailLoading = ref(false);

const showForm = ref(false);
const editing = ref(null);
const form = reactive({ name: '', display_name: '', api_server: '', token: '', kubeconfig: '', description: '' });
const formErr = ref('');

const testing = ref(0);
const testResult = ref(null);
const confirmDel = ref(null);
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });

async function load() {
  loading.value = true;
  try {
    const r = await api('/api/clusters');
    clusters.value = r.rows || [];
    stats.value = r.stats || stats.value;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

function openForm(c) {
  editing.value = c ? c.id : null;
  Object.assign(form, {
    name: c ? c.name : '', display_name: c ? c.display_name : '',
    api_server: c ? c.api_server : '', token: '', kubeconfig: c ? c.kubeconfig : '',
    description: c ? c.description : '',
  });
  formErr.value = '';
  showForm.value = true;
}

async function save() {
  formErr.value = '';
  if (!form.name.trim()) { formErr.value = '集群名称不能为空'; return false; }
  if (!form.api_server.trim() && !form.kubeconfig.trim() && !editing.value) {
    formErr.value = '请填写 API Server 或 kubeconfig 路径'; return false;
  }
  try {
    const body = { ...form };
    if (editing.value && !body.token) delete body.token; // 空 token 表示不修改
    if (editing.value) await api('/api/clusters/' + editing.value, { method: 'PUT', body });
    else await api('/api/clusters', { method: 'POST', body });
    toast(editing.value ? '集群已更新' : '集群已添加', 'ok');
    showForm.value = false;
    await load();
    return true;
  } catch (e) { formErr.value = e.message || String(e); return false; }
}

async function testCluster(c) {
  if (testing.value) return;
  testing.value = c.id;
  testResult.value = null;
  try {
    const r = await api('/api/clusters/' + c.id + '/test', { method: 'POST', body: {} });
    testResult.value = r;
    toast(r.ok ? '连接成功：' + r.version : '连接失败：' + r.detail, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { testing.value = 0; }
}

async function openDetail(c) {
  detail.value = c;
  detailLoading.value = true;
  try {
    const d = await api('/api/clusters/' + c.id);
    detail.value = { ...c, ...d };
  } catch (e) { toast(e.message || String(e), 'err'); detail.value = null; }
  finally { detailLoading.value = false; }
}

async function doDelete() {
  if (!confirmDel.value) return false;
  try {
    await api('/api/clusters/' + confirmDel.value.id, { method: 'DELETE' });
    toast('集群已删除', 'ok');
    confirmDel.value = null;
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}

const nodeCols = [
  { title: '节点', html: n => `<b>${esc(n.name)}</b>` },
  { title: '角色', html: n => (n.roles || []).map(r => `<span class="badge badge-info">${esc(r)}</span>`).join(' ') },
  { title: '状态', html: n => n.ready ? '<span class="badge badge-ok">Ready</span>' : '<span class="badge badge-err">NotReady</span>' },
  { title: '版本', html: n => `<span class="small">${esc(n.version)}</span>` },
  { title: 'CPU', html: n => `<span class="mono small">${esc(n.cpu)}</span>` },
];

const cols = [
  { title: '集群', html: c => `<b>${esc(c.display_name || c.name)}</b><div class="muted small mono">${esc(c.name)}</div>` },
  { title: 'API Server', html: c => `<span class="mono small">${esc(c.api_server || c.kubeconfig || '当前上下文')}</span>` },
  { title: '凭据', html: c => `<span class="mono small">${esc(c.token_masked || '-')}</span>` },
  { title: '状态', html: c => c.is_active ? '<span class="badge badge-ok">启用</span>' : '<span class="badge badge-muted">停用</span>' },
  { title: '操作', cls: 'actions', html: c =>
      `<button class="btn btn-xs" data-act="detail" data-id="${c.id}">详情</button> ` +
      `<button class="btn btn-xs" data-act="test" data-id="${c.id}" ${testing.value === c.id ? 'disabled' : ''}>${testing.value === c.id ? '测试中...' : '测试'}</button> ` +
      `<button class="btn btn-xs" data-act="edit" data-id="${c.id}">编辑</button> ` +
      `<button class="btn btn-xs btn-danger" data-act="del" data-id="${c.id}">删除</button>` },
];

function onAction(ev) {
  const b = ev.target.closest('button[data-act]');
  if (!b) return;
  const c = clusters.value.find(x => x.id === Number(b.dataset.id));
  if (!c) return;
  if (b.dataset.act === 'detail') openDetail(c);
  else if (b.dataset.act === 'test') testCluster(c);
  else if (b.dataset.act === 'edit') openForm(c);
  else if (b.dataset.act === 'del') confirmDel.value = c;
}
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>多集群纳管</h2>
        <p class="muted">登记多个 Kubernetes 集群 · 连接测试 / 节点与命名空间视图</p>
      </div>
      <div class="hero-actions">
        <button class="btn btn-primary" @click="openForm(null)">＋ 添加集群</button>
      </div>
    </div>

    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">⬢</div><div><div class="kpi-label">集群总数</div><div class="kpi-val">{{ stats.total }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-label">启用中</div><div class="kpi-val">{{ stats.active }}</div></div></div>
      <div class="kpi"><div class="kpi-ico">◈</div><div><div class="kpi-label">当前列表</div><div class="kpi-val">{{ clusters.length }}</div></div></div>
    </div>

    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>集群列表</div></div>
      <div class="card-body no-pad" @click="onAction">
        <DataTable :columns="cols" :rows="clusters" empty="暂无集群，点击右上角添加" />
      </div>
    </div>

    <div v-if="testResult" class="card test-panel">
      <div :class="['banner', testResult.ok ? 'banner-ok' : 'banner-err']">
        {{ testResult.ok ? '连接成功' : '连接失败' }}：{{ testResult.version || testResult.detail }}
      </div>
    </div>

    <!-- 添加/编辑集群 -->
    <Modal v-model="showForm" :title="editing ? '编辑集群' : '添加集群'" width="560px"
      :ok-text="editing ? '保存' : '添加'" :action="save">
      <div class="form">
        <label class="field"><span>集群名称 *</span><input v-model="form.name" placeholder="如 prod-cluster" :disabled="!!editing" /></label>
        <label class="field"><span>显示名称</span><input v-model="form.display_name" placeholder="生产集群" /></label>
        <label class="field"><span>API Server</span><input v-model="form.api_server" placeholder="https://192.168.43.5:6443" /></label>
        <label class="field"><span>Token</span><input v-model="form.token" type="password" :placeholder="editing ? '留空表示不修改' : 'ServiceAccount Token'" /></label>
        <label class="field"><span>kubeconfig 路径</span><input v-model="form.kubeconfig" placeholder="/root/.kube/config（可选，与 API Server 二选一）" /></label>
        <label class="field"><span>说明</span><input v-model="form.description" placeholder="用途备注" /></label>
        <div v-if="formErr" class="err">{{ formErr }}</div>
      </div>
    </Modal>

    <!-- 集群详情 -->
    <Modal v-model="detailOpen" :title="'集群详情 · ' + (detail ? (detail.display_name || detail.name) : '')" width="720px" hide-ok cancel-text="关闭">
      <div v-if="detailLoading" class="loading"><span class="spinner"></span>加载中...</div>
      <div v-else-if="detail" class="cluster-detail">
        <div class="detail-meta">
          <span class="badge badge-info">版本 {{ detail.version || '-' }}</span>
          <span class="badge badge-ok">节点 {{ detail.ready_count || 0 }}/{{ detail.node_count || 0 }} Ready</span>
          <span class="badge badge-muted">命名空间 {{ detail.ns_count || 0 }}</span>
        </div>
        <h4>节点</h4>
        <DataTable :columns="nodeCols" :rows="detail.nodes || []" empty="暂无节点" />
        <h4>命名空间</h4>
        <div class="ns-grid">
          <span v-for="n in detail.namespaces" :key="n.name" class="badge badge-muted">{{ n.name }}</span>
        </div>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmOpen" title="删除集群"
      :message="confirmDel ? `确定删除集群「${esc(confirmDel.display_name || confirmDel.name)}」吗？` : ''"
      :action="doDelete" />
  </div>
</template>

<style scoped>
.test-panel { margin-top: 14px; }
.cluster-detail h4 { margin: 14px 0 8px; font-size: 13px; }
.detail-meta { display: flex; gap: 8px; flex-wrap: wrap; }
.ns-grid { display: flex; gap: 6px; flex-wrap: wrap; }
</style>
