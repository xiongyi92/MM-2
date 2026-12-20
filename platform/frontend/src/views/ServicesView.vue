<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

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
    instances.value = ins;
    stats.value = st;
    projects.value = prj || [];
    loadErr.value = '';
  } catch (e) {
    loadErr.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 30000);

const typeMap = computed(() => {
  const m = {};
  (catalog.value.types || []).forEach(t => { m[t.type] = t; });
  return m;
});
const filtered = computed(() => instances.value);
const byType = computed(() => stats.value.by_type || {});
const dbCount = computed(() => (byType.value.mysql || 0) + (byType.value.pgsql || 0) + (byType.value.gaussdb || 0));
const mqCount = computed(() => (byType.value.rabbitmq || 0) + (byType.value.kafka || 0));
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

/* 订阅/编辑表单 */
const showForm = ref(false);
const editing = ref(null);
const form = reactive({ name: '', type: '', project: '', status: 'active', description: '', params: {}, projectList: [] });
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
  showForm.value = true;
}
function onTypeChange() {
  const defs = paramDefaults(form.type);
  const merged = Object.assign({}, form.params);
  form.params = Object.assign(defs, Object.fromEntries(Object.entries(merged).filter(([k]) => k in defs)));
}
async function submitForm() {
  formErr.value = '';
  if (!form.name.trim()) { formErr.value = '请输入服务名称'; return false; }
  if (!form.type) { formErr.value = '请选择服务类型'; return false; }
  try {
    const body = {
      name: form.name.trim(), type: form.type, project: form.project,
      status: form.status, description: form.description, params: form.params,
      projects: form.projectList,
    };
    if (editing.value) await api(`/api/services/instances/${editing.value}`, { method: 'PUT', body });
    else await api('/api/services/instances', { method: 'POST', body });
    toast(editing.value ? '服务订阅已更新' : '服务订阅已创建', 'ok');
    showForm.value = false;
    await load();
  } catch (e) {
    formErr.value = e.message || String(e);
    return false;
  }
}

/* 详情 / 连接测试 */
const showDetail = ref(false);
const detail = ref(null);
async function openDetail(inst) {
  try { detail.value = await api(`/api/services/instances/${inst.id}`); showDetail.value = true; }
  catch (e) { toast(e.message, 'err'); }
}
const testBusy = ref(0);
const testResult = reactive({ id: 0, ok: false, detail: '' });
async function testConn(iid) {
  testBusy.value = iid;
  testResult.id = 0;
  try {
    const r = await api(`/api/services/instances/${iid}/test`, { method: 'POST', body: {} });
    Object.assign(testResult, { id: iid, ok: r.ok, detail: r.detail });
    toast(r.ok ? '连接成功：' + r.detail : '连接失败：' + r.detail, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message, 'err'); }
  finally { testBusy.value = 0; }
}
async function refreshDetail(inst) {
  try { detail.value = await api(`/api/services/instances/${inst.id}`); } catch (e) { /* ignore */ }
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
    await load();
  } catch (e) { toast(e.message, 'err'); return false; }
}
async function bindFromDetail() {
  if (!bindProject.value.trim()) { toast('请选择项目', 'warn'); return; }
  if (!detail.value) return;
  try {
    await api(`/api/services/instances/${detail.value.id}/bind`, { method: 'POST', body: { project: bindProject.value.trim(), alias: bindAlias.value } });
    toast('已绑定项目 ' + bindProject.value, 'ok');
    await refreshDetail(detail.value);
    await load();
    bindProject.value = '';
    bindAlias.value = '';
  } catch (e) { toast(e.message, 'err'); }
}
async function doUnbind(inst, project) {
  try {
    await api(`/api/services/instances/${inst.id}/unbind`, { method: 'POST', body: { project } });
    toast('已解绑项目 ' + project, 'ok');
    await load();
    if (showDetail.value && detail.value) await refreshDetail(detail.value);
  } catch (e) { toast(e.message, 'err'); }
}

/* 删除确认 */
const confirmDel = ref(false);
const delInst = ref(null);
function askDelete(inst) { delInst.value = inst; confirmDel.value = true; }
async function doDelete() {
  await api(`/api/services/instances/${delInst.value.id}`, { method: 'DELETE' });
  toast('已删除服务订阅 ' + delInst.value.name, 'ok');
  await load();
}

const cols = [
  { title: '服务名称', html: r => `<b>${esc(r.name)}</b><div class="dim" style="font-size:10.5px">${esc(r.description || '')}</div>` },
  { title: '类型', html: r => `<span class="svc-type" style="--svc:${typeColor(r.type)}"><span class="svc-ico">${typeIcon(r.type)}</span>${esc(typeName(r.type))}</span>` },
  { title: '连接目标', html: r => `<span class="mono small">${esc(previewParams(r.params))}</span>` },
  { title: '归属项目', html: r => r.project ? `<span class="chip">${esc(r.project)}</span>` : '<span class="dim">全部</span>' },
  { title: '绑定项目', html: r => (r.bindings || []).length ? `<span class="badge badge-info">${r.bindings.length} 个项目</span>` : '<span class="dim">—</span>' },
  { title: '状态', html: r => r.status === 'active' ? '<span class="badge badge-ok">已启用</span>' : '<span class="badge badge-muted">已停用</span>' },
  { title: '操作', cls: 'actions', html: r => `<button class="btn-link" data-op="detail" data-id="${r.id}">详情</button><button class="btn-link" data-op="test" data-id="${r.id}">测试连接</button><button class="btn-link" data-op="bind" data-id="${r.id}">绑定项目</button><button class="btn-link" data-op="edit" data-id="${r.id}">编辑</button><button class="btn-link danger" data-op="del" data-id="${r.id}">删除</button>` },
];

function onTableClick(e) {
  const b = e.target.closest('[data-op]');
  if (!b) return;
  const inst = instances.value.find(x => x.id === Number(b.dataset.id));
  if (!inst) return;
  const op = b.dataset.op;
  if (op === 'detail') openDetail(inst);
  else if (op === 'test') testConn(inst.id);
  else if (op === 'bind') openBind(inst);
  else if (op === 'edit') openEdit(inst);
  else if (op === 'del') askDelete(inst);
}
</script>

<template>
  <div class="services-page">
    <div v-if="loadErr" class="banner banner-err">{{ loadErr }}</div>

    <!-- 统计 KPI -->
    <div class="svc-kpis">
      <div class="kpi"><div class="kpi-ico">▦</div><div><div class="kpi-val">{{ stats.total }}</div><div class="kpi-label">订阅服务总数</div></div></div>
      <div class="kpi"><div class="kpi-ico">✓</div><div><div class="kpi-val">{{ stats.active }}</div><div class="kpi-label">启用中</div></div></div>
      <div class="kpi"><div class="kpi-ico">⛁</div><div><div class="kpi-val">{{ dbCount }}</div><div class="kpi-label">数据库服务</div></div></div>
      <div class="kpi"><div class="kpi-ico">⇄</div><div><div class="kpi-val">{{ mqCount }}</div><div class="kpi-label">消息队列</div></div></div>
      <div class="kpi"><div class="kpi-ico">◎</div><div><div class="kpi-val">{{ msCount }}</div><div class="kpi-label">微服务中间件</div></div></div>
      <div class="kpi"><div class="kpi-ico">⊞</div><div><div class="kpi-val">{{ stats.bindings || 0 }}</div><div class="kpi-label">项目绑定数</div></div></div>
    </div>

    <!-- 服务目录（快速订阅） -->
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>服务目录 <span class="card-hint">点击卡片创建订阅，配置参数后可供项目使用</span></div></div>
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
        <div class="card-hint">共 {{ instances.length }} 项</div>
      </div>
      <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
      <div v-else class="card-body no-pad" @click="onTableClick">
        <DataTable :columns="cols" :rows="filtered" empty="还没有订阅服务，点击上方服务卡片创建" />
      </div>
    </div>

    <!-- 订阅/编辑弹窗 -->
    <Modal v-model="showForm" :title="editing ? '编辑服务订阅' : '新建服务订阅'" width="720px"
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
      <div class="sec-title" style="margin-top:16px">配置参数 <span class="dim small">（按服务类型定义）</span></div>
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

    <ConfirmModal v-model="confirmDel" title="删除服务订阅"
      :message="`确认删除服务订阅 <b>${esc((delInst || {}).name || '')}</b>？绑定关系将一并移除。`"
      ok-text="确认删除" :action="doDelete" />
  </div>
</template>

<style scoped>
.svc-kpis { grid-template-columns: repeat(6, 1fr); }
@media (max-width: 1200px) { .svc-kpis { grid-template-columns: repeat(3, 1fr); } }
@media (max-width: 760px) { .svc-kpis { grid-template-columns: repeat(2, 1fr); } }
</style>
