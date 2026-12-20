<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc } from '../utils';
import DataTable from './DataTable.vue';
import Modal from './Modal.vue';
import ConfirmModal from './ConfirmModal.vue';

const emit = defineEmits(['changed']);

const catalog = ref({ types: [], categories: [] });
const instances = ref([]);
const stats = ref({ total: 0, active: 0, by_type: {}, bindings: 0 });
const projects = ref([]);
const loading = ref(true);
const loadErr = ref('');

async function load() {
  try {
    const [cat, ins, st, prj] = await Promise.all([
      api('/api/services/catalog'),
      api('/api/services/instances'),
      api('/api/services/stats'),
      api('/api/iaas/projects').catch(() => []),
    ]);
    catalog.value = cat;
    instances.value = ins || [];
    stats.value = st || stats.value;
    projects.value = prj || [];
    loadErr.value = '';
  } catch (e) {
    loadErr.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
async function reloadAll() {
  await load();
  emit('changed');
}
useAutoRefresh(load, 30000);

const typeMap = computed(() => {
  const m = {};
  (catalog.value.types || []).forEach(t => { m[t.type] = t; });
  return m;
});
const byType = computed(() => stats.value.by_type || {});
const dbCount = computed(() => (byType.value.mysql || 0) + (byType.value.pgsql || 0) + (byType.value.gaussdb || 0));
const mqCount = computed(() => (byType.value.rabbitmq || 0) + (byType.value.kafka || 0));
const cacheCount = computed(() => (byType.value.redis || 0) + (byType.value.memcached || 0));
const msCount = computed(() => (byType.value.nacos || 0) + (byType.value.zookeeper || 0) + (byType.value.seata || 0) + (byType.value.springcloud || 0));

function typeIcon(t) { return (typeMap.value[t] || {}).icon || '▦'; }
function typeName(t) { return (typeMap.value[t] || {}).name || t; }
function typeColor(t) { return (typeMap.value[t] || {}).color || '#64748b'; }
function previewParams(params) {
  if (!params || !Object.keys(params).length) return '—';
  const p = params;
  const host = p.host || p.bootstrap || '';
  const port = p.port || '';
  return host ? `${host}${port ? ':' + port : ''}` : Object.values(p).slice(0, 3).join(' · ');
}
function schemaKeys(typ) {
  return new Set(((typeMap.value[typ] || {}).params || []).map(p => p.key));
}

/* 搜索与过滤 */
const instKeyword = ref('');
const instType = ref('');
const instStatus = ref('');
const filtered = computed(() => {
  const kw = instKeyword.value.trim().toLowerCase();
  return instances.value.filter(r => {
    if (instType.value && r.type !== instType.value) return false;
    if (instStatus.value && r.status !== instStatus.value) return false;
    if (!kw) return true;
    const hay = [r.name, r.type, typeName(r.type), r.project, r.description,
      previewParams(r.params), (r.bindings || []).map(b => b.project).join(' ')].join(' ').toLowerCase();
    return hay.includes(kw);
  });
});

/* 订阅/编辑表单 */
const showForm = ref(false);
const editing = ref(null);
const form = reactive({ name: '', type: '', project: '', status: 'active', description: '', params: {}, projectList: [], extras: [] });
const formErr = ref('');

function paramDefaults(typ) {
  const t = typeMap.value[typ];
  const out = {};
  if (t) (t.params || []).forEach(p => { out[p.key] = p.default !== undefined ? p.default : ''; });
  return out;
}
function openCreate(typ) {
  editing.value = null;
  formErr.value = '';
  form.name = '';
  form.type = typ || ((catalog.value.types || [])[0] || {}).type || '';
  form.project = '';
  form.status = 'active';
  form.description = '';
  form.params = paramDefaults(form.type);
  form.projectList = [];
  form.extras = [];
  showForm.value = true;
}
function openEdit(inst) {
  editing.value = inst.id;
  formErr.value = '';
  form.name = inst.name;
  form.type = inst.type;
  form.project = inst.project || '';
  form.status = inst.status || 'active';
  form.description = inst.description || '';
  form.params = Object.assign(paramDefaults(inst.type), inst.params || {});
  form.projectList = (inst.bindings || []).map(b => b.project);
  const keys = schemaKeys(inst.type);
  form.extras = Object.keys(inst.params || {}).filter(k => !keys.has(k)).map(k => ({ key: k, value: inst.params[k] }));
  showForm.value = true;
}
function onTypeChange() {
  const defs = paramDefaults(form.type);
  const merged = Object.assign({}, form.params);
  form.params = Object.assign(defs, Object.fromEntries(Object.entries(merged).filter(([k]) => k in defs)));
}
function addExtra() { form.extras.push({ key: '', value: '' }); }
function removeExtra(i) { form.extras.splice(i, 1); }
async function submitForm() {
  formErr.value = '';
  if (!form.name.trim()) { formErr.value = '请输入服务名称'; return false; }
  if (!form.type) { formErr.value = '请选择服务类型'; return false; }
  const params = Object.assign({}, form.params);
  for (const e of form.extras || []) {
    const k = String(e.key || '').trim();
    if (k) params[k] = e.value;
  }
  try {
    const body = {
      name: form.name.trim(), type: form.type, project: form.project,
      status: form.status, description: form.description, params,
      projects: form.projectList,
    };
    if (editing.value) await api(`/api/services/instances/${editing.value}`, { method: 'PUT', body });
    else await api('/api/services/instances', { method: 'POST', body });
    toast(editing.value ? '服务订阅已更新' : '服务订阅已创建', 'ok');
    showForm.value = false;
    await reloadAll();
  } catch (e) {
    formErr.value = e.message || String(e);
    return false;
  }
}

/* 详情 / 连接测试 / 动态启停 */
const showDetail = ref(false);
const detail = ref(null);
async function openDetail(inst) {
  try { detail.value = await api(`/api/services/instances/${inst.id}`); showDetail.value = true; }
  catch (e) { toast(e.message, 'err'); }
}
const testBusy = ref(0);
const testResult = reactive({ id: 0, ok: false, detail: '' });
async function testConn(iid) {
  if (testBusy.value) return;
  testBusy.value = iid;
  testResult.id = 0;
  try {
    const r = await api(`/api/services/instances/${iid}/test`, { method: 'POST', body: {} });
    Object.assign(testResult, { id: iid, ok: r.ok, detail: r.detail });
    toast(r.ok ? '连接成功：' + r.detail : '连接失败：' + r.detail, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { testBusy.value = 0; }
}
async function refreshDetail(inst) {
  try { detail.value = await api(`/api/services/instances/${inst.id}`); } catch (e) { /* ignore */ }
}
const toggleBusy = ref(0);
async function toggleStatus(inst) {
  if (toggleBusy.value) return;
  toggleBusy.value = inst.id;
  const next = inst.status === 'active' ? 'disabled' : 'active';
  try {
    await api(`/api/services/instances/${inst.id}`, { method: 'PUT', body: { status: next } });
    toast(next === 'active' ? '已启用 ' + inst.name : '已停用 ' + inst.name, 'ok');
    await reloadAll();
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { toggleBusy.value = 0; }
}

/* 项目绑定 */
const showBind = ref(false);
const bindInst = ref(null);
const bindProject = ref('');
const bindAlias = ref('');
function openBind(inst) {
  bindInst.value = inst;
  bindProject.value = '';
  bindAlias.value = '';
  showBind.value = true;
}
async function doBind() {
  if (!bindProject.value.trim()) { toast('请选择项目', 'warn'); return false; }
  try {
    await api(`/api/services/instances/${bindInst.value.id}/bind`, { method: 'POST', body: { project: bindProject.value.trim(), alias: bindAlias.value } });
    toast('已绑定项目 ' + bindProject.value, 'ok');
    showBind.value = false;
    await reloadAll();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}
async function bindFromDetail() {
  if (!bindProject.value.trim()) { toast('请选择项目', 'warn'); return; }
  if (!detail.value) return;
  try {
    await api(`/api/services/instances/${detail.value.id}/bind`, { method: 'POST', body: { project: bindProject.value.trim(), alias: bindAlias.value } });
    toast('已绑定项目 ' + bindProject.value, 'ok');
    await refreshDetail(detail.value);
    await reloadAll();
    bindProject.value = '';
    bindAlias.value = '';
  } catch (e) { toast(e.message || String(e), 'err'); }
}
async function doUnbind(inst, project) {
  try {
    await api(`/api/services/instances/${inst.id}/unbind`, { method: 'POST', body: { project } });
    toast('已解绑项目 ' + project, 'ok');
    await reloadAll();
    if (showDetail.value && detail.value) await refreshDetail(detail.value);
  } catch (e) { toast(e.message || String(e), 'err'); }
}

/* 删除确认 */
const confirmDel = ref(false);
const delInst = ref(null);
function askDelete(inst) { delInst.value = inst; confirmDel.value = true; }
async function doDelete() {
  if (!delInst.value) return false;
  try {
    await api(`/api/services/instances/${delInst.value.id}`, { method: 'DELETE' });
    toast('已删除服务订阅 ' + delInst.value.name, 'ok');
    confirmDel.value = false;
    await reloadAll();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}

/* ---------------- 自动发现 ---------------- */
const showDiscover = ref(false);
const discovering = ref(false);
const discoverErr = ref('');
const discovered = ref([]);
const discoverMeta = ref({ sources: {}, errors: [], generated_at: '', host: '' });
const discoverSel = reactive(new Set());
const discoverProject = ref('');
const discoverFilter = ref('pending');
const importing = ref(false);
const discoverResult = ref(null);

const discoveredFiltered = computed(() => discovered.value.filter(it => {
  if (discoverFilter.value === 'pending') return !it.imported;
  if (discoverFilter.value === 'imported') return it.imported;
  return true;
}));
const pendingList = computed(() => discovered.value.filter(it => !it.imported));
const discoverSelectedCount = computed(() => discovered.value.filter(it => discoverSel.has(it.key) && !it.imported).length);
const allPendingSelected = computed(() => pendingList.value.length > 0 && pendingList.value.every(it => discoverSel.has(it.key)));

function openDiscover() {
  showDiscover.value = true;
  discoverErr.value = '';
  discoverResult.value = null;
  discoverSel.clear();
  scanDiscover();
}
async function scanDiscover(keepResult = false) {
  if (discovering.value) return;
  discovering.value = true;
  discoverErr.value = '';
  if (!keepResult) discoverResult.value = null;
  try {
    const res = await api('/api/services/discover');
    discovered.value = res.items || [];
    discoverMeta.value = {
      sources: res.sources || {}, errors: res.errors || [],
      generated_at: res.generated_at || '', host: res.host || '',
    };
  } catch (e) {
    discoverErr.value = e.message || String(e);
    toast('自动发现失败：' + discoverErr.value, 'err');
  } finally {
    discovering.value = false;
  }
}
function toggleDiscoverSel(it) {
  if (it.imported) return;
  if (discoverSel.has(it.key)) discoverSel.delete(it.key);
  else discoverSel.add(it.key);
}
function toggleAllPending() {
  if (allPendingSelected.value) discoverSel.clear();
  else pendingList.value.forEach(it => discoverSel.add(it.key));
}
async function doImportDiscover() {
  if (importing.value) return false;
  if (!discoverSelectedCount.value) { toast('请先勾选待导入的发现项', 'warn'); return false; }
  importing.value = true;
  discoverErr.value = '';
  discoverResult.value = null;
  try {
    const items = discovered.value.filter(it => discoverSel.has(it.key) && !it.imported).map(it => ({
      name: it.name, type: it.type, params: it.params, description: it.description,
      project: discoverProject.value,
    }));
    const res = await api('/api/services/discover/import', { method: 'POST', body: { items, mode: 'skip' } });
    discoverResult.value = res;
    toast(`导入完成：新建 ${res.created}，跳过 ${res.skipped}，失败 ${res.failed}`, res.failed ? 'warn' : 'ok');
    await reloadAll();
    discoverSel.clear();
    await scanDiscover(true);
    return false;
  } catch (e) {
    discoverErr.value = e.message || String(e);
    toast('导入失败：' + discoverErr.value, 'err');
    return false;
  } finally {
    importing.value = false;
  }
}

/* ---------------- 批量导入 ---------------- */
const showImport = ref(false);
const importText = ref('');
const importMode = ref('skip');
const importErr = ref('');
const batchResult = ref(null);
const CSV_SAMPLE = 'name,type,host,port,project,username,password\nprod-mysql,mysql,192.168.43.5,3306,default,root,ChangeMe\nprod-redis,redis,192.168.43.5,6379,default,,\nprod-nacos,nacos,192.168.43.5,8848,default,nacos,';
const JSON_SAMPLE = JSON.stringify([
  { name: 'prod-mysql', type: 'mysql', project: 'default', host: '192.168.43.5', port: 3306, username: 'root', password: 'ChangeMe' },
  { name: 'prod-rabbitmq', type: 'rabbitmq', project: 'default', host: '192.168.43.5', port: 5672, mgmt_port: 15672 },
], null, 2);

function openImport() {
  showImport.value = true;
  importText.value = '';
  importMode.value = 'skip';
  importErr.value = '';
  batchResult.value = null;
}
function fillSample(kind) {
  importText.value = kind === 'json' ? JSON_SAMPLE : CSV_SAMPLE;
  importErr.value = '';
}
function onImportFile(e) {
  const f = e.target.files && e.target.files[0];
  if (!f) return;
  const reader = new FileReader();
  reader.onload = () => { importText.value = String(reader.result || ''); importErr.value = ''; };
  reader.readAsText(f, 'utf-8');
  e.target.value = '';
}
async function doBatchImport() {
  importErr.value = '';
  batchResult.value = null;
  if (!importText.value.trim()) { importErr.value = '请粘贴导入内容或选择 CSV / JSON 文件'; return false; }
  try {
    const res = await api('/api/services/import', { method: 'POST', body: { text: importText.value, mode: importMode.value } });
    batchResult.value = res;
    toast(`批量导入完成：新建 ${res.created}，更新 ${res.updated}，跳过 ${res.skipped}，失败 ${res.failed}`, res.failed ? 'warn' : 'ok');
    await reloadAll();
    if (res.failed > 0 || res.skipped > 0) return false;
    return undefined;
  } catch (e) {
    importErr.value = e.message || String(e);
    return false;
  }
}

/* ---------------- 表格 ---------------- */
const cols = [
  { title: '服务名称', html: r => `<b>${esc(r.name)}</b><div class="dim" style="font-size:10.5px">${esc(r.description || '')}</div>` },
  { title: '类型', html: r => `<span class="svc-type" style="--svc:${typeColor(r.type)}"><span class="svc-ico">${typeIcon(r.type)}</span>${esc(typeName(r.type))}</span>` },
  { title: '连接目标', html: r => `<span class="mono small">${esc(previewParams(r.params))}</span>` },
  { title: '归属项目', html: r => r.project ? `<span class="chip">${esc(r.project)}</span>` : '<span class="dim">全部</span>' },
  { title: '绑定项目', html: r => (r.bindings || []).length ? `<span class="badge badge-info">${r.bindings.length} 个项目</span>` : '<span class="dim">—</span>' },
  { title: '状态', html: r => r.status === 'active' ? '<span class="badge badge-ok">已启用</span>' : '<span class="badge badge-muted">已停用</span>' },
  { title: '操作', cls: 'actions', html: r =>
      `<button class="btn-link" data-op="detail" data-id="${r.id}">详情</button>` +
      `<button class="btn-link" data-op="test" data-id="${r.id}">${testBusy.value === r.id ? '测试中...' : '测试连接'}</button>` +
      `<button class="btn-link" data-op="toggle" data-id="${r.id}">${r.status === 'active' ? '停用' : '启用'}</button>` +
      `<button class="btn-link" data-op="bind" data-id="${r.id}">绑定项目</button>` +
      `<button class="btn-link" data-op="edit" data-id="${r.id}">编辑</button>` +
      `<button class="btn-link danger" data-op="del" data-id="${r.id}">删除</button>` },
];

function onTableClick(e) {
  const b = e.target.closest('[data-op]');
  if (!b) return;
  const inst = instances.value.find(x => x.id === Number(b.dataset.id));
  if (!inst) return;
  const op = b.dataset.op;
  if (op === 'detail') openDetail(inst);
  else if (op === 'test') testConn(inst.id);
  else if (op === 'toggle') toggleStatus(inst);
  else if (op === 'bind') openBind(inst);
  else if (op === 'edit') openEdit(inst);
  else if (op === 'del') askDelete(inst);
}
</script>

<template>
  <div class="services-panel">
    <div v-if="loadErr" class="banner banner-err">{{ loadErr }}</div>

    <!-- 统计 KPI -->
    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-val">{{ stats.total }}</div><div class="kpi-label">订阅服务总数</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-val">{{ stats.active }}</div><div class="kpi-label">启用中</div></div></div>
      <div class="kpi"><div class="kpi-ico">⛁</div><div><div class="kpi-val">{{ dbCount }}</div><div class="kpi-label">数据库服务</div></div></div>
      <div class="kpi"><div class="kpi-ico">⇄</div><div><div class="kpi-val">{{ mqCount + cacheCount }}</div><div class="kpi-label">消息队列 / 缓存</div></div></div>
      <div class="kpi"><div class="kpi-ico">◎</div><div><div class="kpi-val">{{ msCount }}</div><div class="kpi-label">微服务中间件</div></div></div>
      <div class="kpi"><div class="kpi-ico">⊞</div><div><div class="kpi-val">{{ stats.bindings || 0 }}</div><div class="kpi-label">项目绑定数</div></div></div>
    </div>

    <!-- 服务目录（快速订阅） -->
    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>服务目录 <span class="card-hint">点击卡片创建订阅，配置参数后可供项目使用</span></div>
        <div class="panel-tools">
          <button class="btn btn-sm" data-act="discover" @click="openDiscover">◎ 自动发现</button>
          <button class="btn btn-sm" data-act="import" @click="openImport">⇪ 批量导入</button>
          <button class="btn btn-sm btn-primary" data-act="create" @click="openCreate('')">＋ 新建订阅</button>
        </div>
      </div>
      <div class="card-body">
        <div v-for="cat in (catalog.categories || [])" :key="cat.key" class="svc-cat">
          <div class="sec-title">{{ cat.name }}</div>
          <div class="svc-cards">
            <div v-for="t in (catalog.types || []).filter(x => x.category === cat.key)" :key="t.type"
                 class="svc-card" :style="{ '--svc': t.color }" @click="openCreate(t.type)">
              <div class="svc-card-top"><span class="svc-card-ico">{{ t.icon }}</span><span class="svc-add">＋订阅</span></div>
              <div class="svc-card-name">{{ t.name }}</div>
              <div class="svc-card-desc">{{ t.desc }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 订阅列表 -->
    <div class="card" style="margin-top:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>我的服务订阅</div>
        <div class="card-hint">共 {{ instances.length }} 项，当前显示 {{ filtered.length }} 项</div>
      </div>
      <div class="list-toolbar panel-filter">
        <div class="search-box">
          <span class="search-ico">⌕</span>
          <input v-model="instKeyword" class="inp search-inp" placeholder="搜索服务名称 / 类型 / 地址 / 项目 / 说明" />
          <button v-if="instKeyword" class="search-clear" title="清空" @click="instKeyword = ''">×</button>
        </div>
        <select v-model="instType" class="mon-sel">
          <option value="">全部类型</option>
          <option v-for="t in (catalog.types || [])" :key="t.type" :value="t.type">{{ t.name }}</option>
        </select>
        <select v-model="instStatus" class="mon-sel">
          <option value="">全部状态</option>
          <option value="active">已启用</option>
          <option value="disabled">已停用</option>
        </select>
      </div>
      <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
      <div v-else class="card-body no-pad" @click="onTableClick">
        <DataTable :columns="cols" :rows="filtered" empty="还没有订阅服务，点击上方服务卡片创建，或使用「自动发现 / 批量导入」" />
      </div>
    </div>

    <!-- 订阅/编辑弹窗 -->
    <Modal v-model="showForm" :title="editing ? '编辑服务订阅 · 动态配置' : '新建服务订阅'" width="720px"
           ok-text="保存" :action="submitForm">
      <div v-if="formErr" class="banner banner-err" style="margin-bottom:10px">{{ formErr }}</div>
      <div class="form-grid">
        <label class="field"><span>服务名称 <b class="req">*</b></span><input v-model="form.name" type="text" placeholder="例如 prod-mysql-01"></label>
        <label class="field"><span>服务类型 <b class="req">*</b></span>
          <select v-model="form.type" :disabled="!!editing" @change="onTypeChange">
            <option v-for="t in (catalog.types || [])" :key="t.type" :value="t.type">{{ t.name }}</option>
          </select>
        </label>
        <label class="field"><span>归属项目</span>
          <select v-model="form.project">
            <option value="">全部项目（不限制）</option>
            <option v-for="p in projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option>
          </select>
        </label>
        <label class="field"><span>状态</span>
          <select v-model="form.status"><option value="active">启用</option><option value="disabled">停用</option></select>
        </label>
        <label class="field full"><span>说明</span><input v-model="form.description" type="text" placeholder="用途描述"></label>
      </div>
      <div class="sec-title" style="margin-top:16px">配置参数 <span class="dim small">（按服务类型动态定义，修改后即时生效）</span></div>
      <div class="form-grid">
        <label v-for="p in ((typeMap[form.type] || {}).params || [])" :key="p.key" class="field">
          <span>{{ p.label }} <b v-if="p.required" class="req">*</b></span>
          <select v-if="p.type === 'select'" v-model="form.params[p.key]">
            <option v-for="o in (p.options || [])" :key="o" :value="o">{{ o }}</option>
          </select>
          <input v-else :type="p.type === 'password' ? 'password' : (p.type === 'number' ? 'number' : 'text')"
                 v-model="form.params[p.key]" :placeholder="p.placeholder || ''" autocomplete="off">
        </label>
      </div>
      <div class="sec-title" style="margin-top:16px">动态扩展参数 <span class="dim small">（自由增删 params 键值，支持运行时动态配置）</span></div>
      <div v-if="form.extras.length" class="extras">
        <div v-for="(e, i) in form.extras" :key="i" class="extra-row">
          <input class="inp" v-model="e.key" placeholder="参数名，如 max_connections" />
          <input class="inp" v-model="e.value" placeholder="参数值" />
          <button class="btn btn-xs btn-danger" type="button" @click="removeExtra(i)">移除</button>
        </div>
      </div>
      <button class="btn btn-xs" type="button" @click="addExtra">＋ 添加动态参数</button>
      <div class="banner banner-info" style="margin-top:12px">
        可订阅给多个项目使用：保存后在「详情」中为实例绑定项目，或直接设置上方「归属项目」。
      </div>
    </Modal>

    <!-- 详情弹窗 -->
    <Modal v-model="showDetail" :title="`服务详情 · ${(detail || {}).name || ''}`" width="760px" hide-ok cancel-text="关闭">
      <template v-if="detail">
        <div class="toolbar" style="margin-bottom:12px">
          <span class="svc-type"><span class="svc-ico">{{ typeIcon(detail.type) }}</span>{{ typeName(detail.type) }}</span>
          <span v-if="detail.status === 'active'" class="badge badge-ok">已启用</span>
          <span v-else class="badge badge-muted">已停用</span>
          <span class="spacer"></span>
          <button class="btn btn-sm" :disabled="testBusy === detail.id" @click="testConn(detail.id)">{{ testBusy === detail.id ? '测试中...' : '⇄ 测试连接' }}</button>
        </div>
        <div v-if="testResult.id === detail.id" class="banner" :class="testResult.ok ? 'banner-info' : 'banner-err'" style="margin-bottom:12px">
          连接测试：{{ testResult.detail }}
        </div>
        <div class="sec-title">配置参数</div>
        <table class="tbl"><thead><tr><th>参数</th><th>值</th></tr></thead><tbody>
          <tr v-for="(val, key) in (detail.params || {})" :key="key"><td><span class="mono">{{ key }}</span></td><td><span class="mono">{{ String(key).toLowerCase().includes('password') ? '••••••' : val }}</span></td></tr>
        </tbody></table>
        <div class="sec-title" style="margin-top:16px">已绑定项目</div>
        <div v-if="(detail.bindings || []).length" class="flex flex-wrap" style="gap:8px">
          <span v-for="b in detail.bindings" :key="b.id" class="chip">
            {{ b.project }} <button class="btn-link danger" style="margin-left:6px" @click="doUnbind(detail, b.project)">解绑</button>
          </span>
        </div>
        <div v-else class="dim small">尚未绑定项目</div>
        <div class="toolbar" style="margin-top:16px">
          <select v-model="bindProject" style="max-width:200px"><option value="">选择项目</option><option v-for="p in projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option></select>
          <input v-model="bindAlias" type="text" placeholder="别名（可选）" style="max-width:180px">
          <button class="btn btn-sm btn-primary" @click="bindFromDetail">绑定项目</button>
        </div>
      </template>
    </Modal>

    <!-- 单独绑定弹窗（列表快捷入口） -->
    <Modal v-model="showBind" :title="`绑定项目 · ${(bindInst || {}).name || ''}`" width="480px" ok-text="绑定" :action="doBind">
      <div class="form-grid">
        <label class="field"><span>项目</span><select v-model="bindProject"><option value="">选择项目</option><option v-for="p in projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option></select></label>
        <label class="field"><span>别名（可选）</span><input v-model="bindAlias" type="text" placeholder="项目内引用的别名"></label>
      </div>
    </Modal>

    <!-- 自动发现 -->
    <Modal v-model="showDiscover" title="自动发现服务与中间件" width="940px" ok-text="导入所选" cancel-text="关闭"
           :busy-text="importing ? '导入中...' : '处理中...'" :action="doImportDiscover">
      <div class="disc-head">
        <div class="disc-meta muted small">
          <span>扫描主机：<b class="mono">{{ discoverMeta.host || '-' }}</b></span>
          <span v-if="discoverMeta.sources.agent" class="disc-src">主机服务 {{ discoverMeta.sources.agent.ok ? (discoverMeta.sources.agent.count || 0) : '不可用' }}</span>
          <span v-if="discoverMeta.sources.port_scan" class="disc-src">开放端口 {{ (discoverMeta.sources.port_scan.open || []).length }}</span>
          <span v-if="discoverMeta.sources.k8s" class="disc-src">K8s 服务 {{ discoverMeta.sources.k8s.ok ? (discoverMeta.sources.k8s.count || 0) : '不可用' }}</span>
          <span v-if="discoverMeta.generated_at">· {{ discoverMeta.generated_at }}</span>
        </div>
        <div class="panel-tools">
          <select v-model="discoverFilter" class="mon-sel">
            <option value="pending">待导入 ({{ pendingList.length }})</option>
            <option value="all">全部 ({{ discovered.length }})</option>
            <option value="imported">已导入 ({{ discovered.length - pendingList.length }})</option>
          </select>
          <select v-model="discoverProject" class="mon-sel" title="导入后归属项目">
            <option value="">导入项目：默认</option>
            <option v-for="p in projects" :key="p.id || p.name" :value="p.name">导入到 {{ p.name }}</option>
          </select>
          <button class="btn btn-sm" :disabled="discovering" @click="scanDiscover()">{{ discovering ? '扫描中...' : '↻ 重新扫描' }}</button>
          <button class="btn btn-sm" :disabled="!pendingList.length" @click="toggleAllPending">{{ allPendingSelected ? '取消全选' : '全选待导入' }}</button>
        </div>
      </div>
      <div v-if="discoverErr" class="banner banner-err">{{ discoverErr }}</div>
      <div v-if="discoverMeta.errors && discoverMeta.errors.length" class="banner banner-warn">
        {{ discoverMeta.errors.join('；') }}
      </div>
      <div v-if="discoverResult" class="banner" :class="discoverResult.failed ? 'banner-warn' : 'banner-info'">
        本次导入：新建 {{ discoverResult.created }} · 跳过 {{ discoverResult.skipped }} · 失败 {{ discoverResult.failed }}
        <span v-if="discoverResult.results && discoverResult.results.length">
          （{{ discoverResult.results.filter(r => r.result === 'failed').map(r => r.name + '：' + r.error).slice(0, 3).join('；') }}）
        </span>
      </div>
      <div v-if="discovering" class="loading"><span class="spinner"></span>正在扫描主机 Agent、端口与 Kubernetes 服务...</div>
      <div v-else-if="!discovered.length" class="empty">未发现可导入的服务或中间件</div>
      <div v-else class="disc-table-wrap">
        <table class="tbl disc-tbl">
          <thead>
            <tr>
              <th style="width:34px"></th>
              <th>候选名称 / 连接目标</th>
              <th>类型</th>
              <th>来源</th>
              <th>探测状态</th>
              <th>实例状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="it in discoveredFiltered" :key="it.key" :class="{ 'disc-imported': it.imported }">
              <td><input type="checkbox" :checked="discoverSel.has(it.key)" :disabled="it.imported" @change="toggleDiscoverSel(it)"></td>
              <td>
                <b>{{ it.name }}</b>
                <div class="dim small mono">{{ it.host }}:{{ it.port }}</div>
                <div class="dim small">{{ (it.evidence || []).join('；') }}</div>
              </td>
              <td><span class="svc-type" :style="{ '--svc': it.color }"><span class="svc-ico">{{ it.icon }}</span>{{ it.type_name }}</span></td>
              <td><span v-for="s in (it.sources || [])" :key="s" class="badge badge-muted" style="margin-right:4px">{{ s }}</span></td>
              <td><span v-if="it.active" class="badge badge-ok">运行中</span><span v-else class="badge badge-warn">未运行</span></td>
              <td>
                <span v-if="it.imported" class="badge badge-info">已导入 · {{ it.instance_name }}</span>
                <span v-else class="badge badge-muted">待导入</span>
              </td>
            </tr>
            <tr v-if="!discoveredFiltered.length">
              <td colspan="6" class="empty small">当前筛选下暂无记录</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="dim small" style="margin-top:8px">
        已勾选 <b>{{ discoverSelectedCount }}</b> 项待导入；导入时按「类型 + 地址:端口」自动去重，已存在的实例会跳过并保留原有配置。
      </div>
    </Modal>

    <!-- 批量导入 -->
    <Modal v-model="showImport" title="批量导入服务与中间件" width="780px" ok-text="开始导入" :busy-text="'导入中...'" :action="doBatchImport">
      <div v-if="importErr" class="banner banner-err">{{ importErr }}</div>
      <div class="form-grid">
        <label class="field"><span>导入模式</span>
          <select v-model="importMode">
            <option value="skip">跳过已存在（按类型 + 地址:端口去重）</option>
            <option value="update">覆盖更新已存在实例的配置</option>
          </select>
        </label>
        <label class="field"><span>选择文件（CSV / JSON / TXT）</span>
          <input type="file" accept=".csv,.json,.txt,text/csv,application/json" @change="onImportFile" />
        </label>
      </div>
      <div class="toolbar" style="margin:10px 0 6px">
        <span class="sec-title" style="margin:0">导入内容</span>
        <span class="spacer"></span>
        <button class="btn btn-xs" type="button" @click="fillSample('csv')">填入 CSV 示例</button>
        <button class="btn btn-xs" type="button" @click="fillSample('json')">填入 JSON 示例</button>
      </div>
      <textarea v-model="importText" rows="12" class="mono import-ta"
        placeholder="支持 CSV（表头：name,type,host,port,project,username,password，其余列自动作为 params）或 JSON 数组 / {&quot;items&quot;:[...]} / JSON Lines"></textarea>
      <div class="dim small" style="margin-top:8px">
        支持类型：MySQL/MariaDB、PostgreSQL、openGauss、Redis、Memcached、RabbitMQ、Kafka、Nacos、ZooKeeper、Seata、Spring Cloud、Nginx、WAP 网关。
      </div>
      <div v-if="batchResult" class="batch-result">
        <div class="banner" :class="batchResult.failed ? 'banner-warn' : 'banner-info'" style="margin:10px 0 6px">
          共 {{ batchResult.total }} 条：新建 {{ batchResult.created }} · 更新 {{ batchResult.updated }} · 跳过 {{ batchResult.skipped }} · 失败 {{ batchResult.failed }}
        </div>
        <div v-if="batchResult.results && batchResult.results.length" class="batch-lines">
          <div v-for="r in batchResult.results" :key="r.index" class="batch-line">
            <span class="mono">#{{ r.index }}</span>
            <b>{{ r.name }}</b>
            <span class="badge" :class="r.result === 'created' ? 'badge-ok' : (r.result === 'failed' ? 'badge-err' : (r.result === 'updated' ? 'badge-info' : 'badge-muted'))">{{ r.result }}</span>
            <span class="dim small">{{ r.error || r.reason || '' }}</span>
          </div>
        </div>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmDel" title="删除服务订阅"
      :message="`确认删除服务订阅 <b>${esc((delInst || {}).name || '')}</b>？绑定关系将一并移除。`"
      ok-text="确认删除" :action="doDelete" />
  </div>
</template>

<style scoped>
.panel-tools { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.panel-filter { padding: 12px 14px; border-bottom: 1px solid var(--border); }
.panel-filter .search-box { width: 360px; max-width: 100%; }
.mon-sel { min-width: 128px; }
.search-box { position: relative; display: flex; align-items: center; }
.search-ico { position: absolute; left: 10px; color: var(--dim); font-size: 14px; pointer-events: none; }
.search-inp { width: 100%; padding-left: 28px; padding-right: 28px; }
.search-clear { position: absolute; right: 6px; width: 20px; height: 20px; border: none; border-radius: 50%; background: transparent; color: var(--muted); cursor: pointer; line-height: 1; font-size: 15px; }
.search-clear:hover { background: rgba(59, 130, 246, .15); color: var(--text); }
.extras { display: flex; flex-direction: column; gap: 8px; margin-bottom: 8px; }
.extra-row { display: grid; grid-template-columns: 1fr 1fr auto; gap: 8px; align-items: center; }
.extra-row .inp { width: 100%; }
.disc-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.disc-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.disc-src { padding: 2px 8px; border-radius: 999px; background: rgba(59, 130, 246, .12); color: var(--primary); font-size: 11px; }
.disc-table-wrap { max-height: 360px; overflow: auto; border: 1px solid var(--border); border-radius: 9px; }
.disc-tbl { margin: 0; }
.disc-tbl td { vertical-align: top; }
.disc-tbl tr.disc-imported { opacity: .62; }
.import-ta { width: 100%; min-height: 200px; resize: vertical; }
.batch-lines { max-height: 180px; overflow: auto; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; gap: 4px; }
.batch-line { display: flex; align-items: center; gap: 8px; font-size: 12px; flex-wrap: wrap; }
@media (max-width: 760px) { .extra-row { grid-template-columns: 1fr; } }
</style>
