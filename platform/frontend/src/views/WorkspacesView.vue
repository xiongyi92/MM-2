<script setup>
import { computed, onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const stats = ref({ workspaces: 0, projects: 0, members: 0, active_projects: 0 });
const workspaces = ref([]);
const projects = ref([]);
const users = ref([]);
const loading = ref(true);
const activeWs = ref(null);
const detail = ref(null);
const detailOpen = computed({ get: () => !!detail.value, set: v => { if (!v) detail.value = null; } });

async function load() {
  loading.value = true;
  try {
    const [s, ws, ps, us] = await Promise.all([
      api('/api/workspaces/stats'), api('/api/workspaces'), api('/api/projects'), api('/api/users'),
    ]);
    stats.value = s; workspaces.value = ws; projects.value = ps; users.value = us;
    if (!activeWs.value && ws.length) activeWs.value = ws[0].id;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

const filteredProjects = computed(() => activeWs.value ? projects.value.filter(p => p.workspace_id === activeWs.value) : projects.value);
const currentWs = computed(() => workspaces.value.find(w => w.id === activeWs.value));

/* ---------- 工作空间表单 ---------- */
const wsModal = ref(false);
const wsForm = ref({ name: '', display_name: '', description: '' });
const wsEditing = ref(null);
function openWs(w) {
  wsEditing.value = w ? w.id : null;
  wsForm.value = w ? { name: w.name, display_name: w.display_name, description: w.description } : { name: '', display_name: '', description: '' };
  wsModal.value = true;
}
async function saveWs() {
  if (!wsForm.value.name.trim()) { toast('请填写工作空间标识', 'err'); return false; }
  if (wsEditing.value) await api(`/api/workspaces/${wsEditing.value}`, { method: 'PUT', body: wsForm.value });
  else await api('/api/workspaces', { method: 'POST', body: wsForm.value });
  toast('已保存', 'ok'); await load();
}

/* ---------- 项目表单 ---------- */
const projModal = ref(false);
const projForm = ref({ name: '', display_name: '', namespace: '', description: '', workspace_id: null, quota: { cpu: '4', memory: '8Gi', pods: '20', services: '10' } });
const projEditing = ref(null);
function openProj(p) {
  projEditing.value = p ? p.id : null;
  projForm.value = p ? {
    name: p.name, display_name: p.display_name, namespace: p.namespace, description: p.description || '',
    workspace_id: p.workspace_id, quota: Object.assign({ cpu: '4', memory: '8Gi', pods: '20', services: '10' }, p.quota || {}),
  } : { name: '', display_name: '', namespace: '', description: '', workspace_id: activeWs.value, quota: { cpu: '4', memory: '8Gi', pods: '20', services: '10' } };
  projModal.value = true;
}
async function saveProj() {
  if (!projForm.value.name.trim()) { toast('请填写项目标识', 'err'); return false; }
  if (!projForm.value.workspace_id) { toast('请选择工作空间', 'err'); return false; }
  if (projEditing.value) await api(`/api/projects/${projEditing.value}`, { method: 'PUT', body: projForm.value });
  else await api('/api/projects', { method: 'POST', body: projForm.value });
  toast('已保存', 'ok'); await load();
}

/* ---------- 项目详情 / 成员 ---------- */
async function openDetail(p) {
  try { detail.value = await api(`/api/projects/${p.id}`); }
  catch (e) { toast(e.message || String(e), 'err'); }
}
const memberForm = ref({ user_id: '', role: 'viewer' });
async function addMember() {
  if (!memberForm.value.user_id) { toast('请选择用户', 'err'); return; }
  try {
    await api(`/api/projects/${detail.value.id}/members`, { method: 'POST', body: { user_id: Number(memberForm.value.user_id), role: memberForm.value.role } });
    toast('成员已添加', 'ok'); memberForm.value = { user_id: '', role: 'viewer' };
    detail.value = await api(`/api/projects/${detail.value.id}`);
  } catch (e) { toast(e.message || String(e), 'err'); }
}
async function setMember(m, role) {
  try { await api(`/api/projects/members/${m.id}`, { method: 'PUT', body: { role } }); detail.value = await api(`/api/projects/${detail.value.id}`); }
  catch (e) { toast(e.message || String(e), 'err'); }
}
async function removeMember(m) {
  try { await api(`/api/projects/members/${m.id}`, { method: 'DELETE' }); detail.value = await api(`/api/projects/${detail.value.id}`); toast('已移除', 'ok'); }
  catch (e) { toast(e.message || String(e), 'err'); }
}
async function applyQuota() {
  try { const r = await api(`/api/projects/${detail.value.id}/quota/apply`, { method: 'POST', body: {} }); toast(`配额已下发到 ${r.namespace}`, 'ok'); }
  catch (e) { toast(e.message || String(e), 'err'); }
}

/* ---------- 删除 ---------- */
const confirm = ref({ show: false, type: '', obj: null });
function askDelete(type, obj) { confirm.value = { show: true, type, obj }; }
async function doDelete() {
  const { type, obj } = confirm.value;
  try {
    await api(`/api/${type === 'ws' ? 'workspaces' : 'projects'}/${obj.id}`, { method: 'DELETE' });
    toast('已删除', 'ok'); if (type === 'ws' && activeWs.value === obj.id) activeWs.value = null;
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}

const wsCols = [
  { title: '工作空间', html: w => `<b>${esc(w.display_name || w.name)}</b> <span class="badge badge-info mono">${esc(w.name)}</span>` },
  { title: '项目数', key: 'project_count' },
  { title: '成员数', key: 'member_count' },
  { title: '状态', html: w => `<span class="badge badge-${w.status === 'active' ? 'ok' : 'muted'}">${w.status === 'active' ? '正常' : esc(w.status)}</span>` },
  { title: '操作', html: w => `<button class="btn btn-ghost btn-xs" data-act="ws-projects" data-id="${w.id}">项目</button> <button class="btn btn-ghost btn-xs" data-act="ws-edit" data-id="${w.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="ws-del" data-id="${w.id}">删除</button>` },
];
const projCols = [
  { title: '项目', html: p => `<b>${esc(p.display_name || p.name)}</b> <span class="mono muted small">${esc(p.name)}</span>` },
  { title: '命名空间', html: p => `<span class="mono">${esc(p.namespace)}</span>` },
  { title: '配额', html: p => `<span class="muted small">CPU ${esc((p.quota || {}).cpu || '-')} · 内存 ${esc((p.quota || {}).memory || '-')} · Pod ${esc((p.quota || {}).pods || '-')}</span>` },
  { title: '成员/服务', html: p => `${p.member_count || 0} / ${p.service_count || 0}` },
  { title: '操作', html: p => `<button class="btn btn-ghost btn-xs" data-act="proj-detail" data-id="${p.id}">详情</button> <button class="btn btn-ghost btn-xs" data-act="proj-edit" data-id="${p.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="proj-del" data-id="${p.id}">删除</button>` },
];

function onTableClick(e, kind) {
  const b = e.target.closest('button[data-act]');
  if (!b) return;
  const id = Number(b.dataset.id);
  const act = b.dataset.act;
  if (kind === 'ws') {
    if (act === 'ws-projects') activeWs.value = id;
    else if (act === 'ws-edit') openWs(workspaces.value.find(w => w.id === id));
    else if (act === 'ws-del') askDelete('ws', workspaces.value.find(w => w.id === id));
  } else {
    const p = projects.value.find(x => x.id === id);
    if (act === 'proj-detail') openDetail(p);
    else if (act === 'proj-edit') openProj(p);
    else if (act === 'proj-del') askDelete('proj', p);
  }
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <template v-else>
    <div class="grid grid-4" style="margin-bottom:16px">
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">工作空间</span><span class="kpi-ico">▦</span></div><div class="kpi-value">{{ stats.workspaces }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">项目</span><span class="kpi-ico">⬡</span></div><div class="kpi-value">{{ stats.projects }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">活跃项目</span><span class="kpi-ico">◉</span></div><div class="kpi-value">{{ stats.active_projects }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">项目成员</span><span class="kpi-ico">☺</span></div><div class="kpi-value">{{ stats.members }}</div></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>工作空间</div>
        <button class="btn btn-primary btn-sm" id="btn-add-ws" @click="openWs(null)">+ 新建工作空间</button>
      </div>
      <div class="card-body no-pad" @click="onTableClick($event, 'ws')">
        <DataTable :columns="wsCols" :rows="workspaces" empty="暂无工作空间，点击右上角新建" />
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#22d3ee,#3b82f6)"></span>项目{{ currentWs ? ' · ' + (currentWs.display_name || currentWs.name) : '' }}</div>
        <div style="display:flex;gap:8px;align-items:center">
          <select v-model="activeWs" class="inp" style="width:180px">
            <option :value="null">全部工作空间</option>
            <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.display_name || w.name }}</option>
          </select>
          <button class="btn btn-primary btn-sm" id="btn-add-proj" @click="openProj(null)">+ 新建项目</button>
        </div>
      </div>
      <div class="card-body no-pad" @click="onTableClick($event, 'proj')">
        <DataTable :columns="projCols" :rows="filteredProjects" empty="该工作空间暂无项目" />
      </div>
    </div>
  </template>

  <!-- 工作空间表单 -->
  <Modal v-model="wsModal" :title="wsEditing ? '编辑工作空间' : '新建工作空间'" :action="saveWs">
    <div class="form-row"><label>标识</label><input v-model="wsForm.name" class="inp" placeholder="team-a" :disabled="!!wsEditing" /></div>
    <div class="form-row"><label>显示名称</label><input v-model="wsForm.display_name" class="inp" placeholder="A 团队" /></div>
    <div class="form-row"><label>描述</label><textarea v-model="wsForm.description" class="inp" rows="3"></textarea></div>
    <p class="hint">标识需为小写字母/数字/短横线，创建后不可修改。</p>
  </Modal>

  <!-- 项目表单 -->
  <Modal v-model="projModal" :title="projEditing ? '编辑项目' : '新建项目'" :action="saveProj" width="640px">
    <div class="form-grid-2">
      <div class="form-row"><label>项目标识</label><input v-model="projForm.name" class="inp" placeholder="app-prod" :disabled="!!projEditing" /></div>
      <div class="form-row"><label>显示名称</label><input v-model="projForm.display_name" class="inp" /></div>
      <div class="form-row"><label>命名空间</label><input v-model="projForm.namespace" class="inp" placeholder="默认同项目标识" /></div>
      <div class="form-row"><label>工作空间</label>
        <select v-model="projForm.workspace_id" class="inp"><option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.display_name || w.name }}</option></select>
      </div>
    </div>
    <div class="form-row"><label>描述</label><input v-model="projForm.description" class="inp" /></div>
    <div class="sub-title">资源配额</div>
    <div class="form-grid-4">
      <div class="form-row"><label>CPU</label><input v-model="projForm.quota.cpu" class="inp" placeholder="4" /></div>
      <div class="form-row"><label>内存</label><input v-model="projForm.quota.memory" class="inp" placeholder="8Gi" /></div>
      <div class="form-row"><label>Pod 数</label><input v-model="projForm.quota.pods" class="inp" placeholder="20" /></div>
      <div class="form-row"><label>Service 数</label><input v-model="projForm.quota.services" class="inp" placeholder="10" /></div>
    </div>
  </Modal>

  <!-- 项目详情 -->
  <Modal v-model="detailOpen" :title="detail ? '项目详情 · ' + (detail.display_name || detail.name) : ''" width="720px" hide-ok cancel-text="关闭">
    <template v-if="detail">
      <div class="sub-title">项目信息</div>
      <div class="kv">
        <span>命名空间</span><b class="mono">{{ detail.namespace }}</b>
        <span>工作空间</span><b>{{ detail.workspace_name }}</b>
        <span>状态</span><b>{{ detail.status }}</b>
      </div>
      <div class="sub-title" style="display:flex;justify-content:space-between;align-items:center">
        <span>资源配额</span><button class="btn btn-sm" @click="applyQuota">下发到 K8s ResourceQuota</button>
      </div>
      <div class="kv">
        <span>CPU / 内存</span><b>{{ detail.quota.cpu || '-' }} / {{ detail.quota.memory || '-' }}</b>
        <span>Pod / Service</span><b>{{ detail.quota.pods || '-' }} / {{ detail.quota.services || '-' }}</b>
      </div>
      <div class="sub-title">成员</div>
      <div v-if="detail.members && detail.members.length" class="member-list">
        <div v-for="m in detail.members" :key="m.id" class="member-item">
          <span class="avatar member-avatar">{{ (m.display_name || m.username || '?').slice(0,1).toUpperCase() }}</span>
          <span class="member-name"><b>{{ m.display_name || m.username }}</b><span class="muted small"> {{ m.email }}</span></span>
          <select class="inp" style="width:110px" :value="m.role" @change="setMember(m, $event.target.value)">
            <option v-for="r in ['owner','admin','editor','viewer']" :key="r" :value="r">{{ r }}</option>
          </select>
          <button class="btn btn-ghost btn-xs" @click="removeMember(m)">移除</button>
        </div>
      </div>
      <div v-else class="empty small">暂无成员</div>
      <div class="add-member">
        <select v-model="memberForm.user_id" class="inp" style="width:200px">
          <option value="">选择用户</option>
          <option v-for="u in users" :key="u.id" :value="u.id">{{ u.display_name || u.username }}</option>
        </select>
        <select v-model="memberForm.role" class="inp" style="width:120px">
          <option v-for="r in ['owner','admin','editor','viewer']" :key="r" :value="r">{{ r }}</option>
        </select>
        <button class="btn btn-primary btn-sm" @click="addMember">添加成员</button>
      </div>
      <div class="sub-title">绑定服务（{{ (detail.services || []).length }}）</div>
      <div class="muted small" v-if="(detail.services || []).length">
        <span v-for="s in detail.services" :key="s.id" class="badge badge-info" style="margin-right:6px">{{ s.name }} ({{ s.type }})</span>
      </div>
      <div v-else class="empty small">暂无绑定服务</div>
    </template>
  </Modal>

  <ConfirmModal v-model="confirm.show" :title="confirm.type === 'ws' ? '删除工作空间' : '删除项目'"
    :message="`确定删除「${esc(confirm.obj ? (confirm.obj.display_name || confirm.obj.name) : '')}」吗？此操作会一并删除其下的项目/成员关系。`"
    danger ok-text="删除" :action="doDelete" />
</template>
