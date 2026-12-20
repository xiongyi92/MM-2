<script setup>
import { onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const users = ref([]);
const roles = ref([]);
const permissions = ref([]);
const loading = ref(true);
const tab = ref('users');

async function load() {
  loading.value = true;
  try {
    const [u, r] = await Promise.all([api('/api/users'), api('/api/roles')]);
    users.value = u; roles.value = r.roles; permissions.value = r.permissions;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

/* ---------- 用户 ---------- */
const userModal = ref(false);
const userEditing = ref(null);
const userForm = ref({ username: '', display_name: '', email: '', password: '', status: 'active', is_admin: false, role_ids: [] });
function openUser(u) {
  userEditing.value = u ? u.id : null;
  userForm.value = u
    ? { username: u.username, display_name: u.display_name, email: u.email, password: '', status: u.status, is_admin: u.is_admin, role_ids: roleIdByName(u.roles) }
    : { username: '', display_name: '', email: '', password: '', status: 'active', is_admin: false, role_ids: [] };
  userModal.value = true;
}
function roleIdByName(names) {
  return (names || []).map(n => roles.value.find(r => r.name === n)).filter(Boolean).map(r => r.id);
}
async function saveUser() {
  if (!userEditing.value && !userForm.value.username.trim()) { toast('请填写用户名', 'err'); return false; }
  if (!userEditing.value && userForm.value.password.length < 6) { toast('密码至少 6 位', 'err'); return false; }
  const body = Object.assign({}, userForm.value);
  if (!body.password) delete body.password;
  if (userEditing.value) await api(`/api/users/${userEditing.value}`, { method: 'PUT', body });
  else await api('/api/users', { method: 'POST', body });
  toast('已保存', 'ok'); await load();
}

/* ---------- 角色 ---------- */
const roleModal = ref(false);
const roleEditing = ref(null);
const roleForm = ref({ name: '', display_name: '', description: '', permissions: [] });
function openRole(r) {
  roleEditing.value = r ? r.id : null;
  roleForm.value = r
    ? { name: r.name, display_name: r.display_name, description: r.description, permissions: [...r.permissions] }
    : { name: '', display_name: '', description: '', permissions: [] };
  roleModal.value = true;
}
async function saveRole() {
  if (!roleForm.value.name.trim()) { toast('请填写角色标识', 'err'); return false; }
  if (roleEditing.value) await api(`/api/roles/${roleEditing.value}`, { method: 'PUT', body: roleForm.value });
  else await api('/api/roles', { method: 'POST', body: roleForm.value });
  toast('已保存', 'ok'); await load();
}
function togglePerm(p) {
  const i = roleForm.value.permissions.indexOf(p);
  if (i >= 0) roleForm.value.permissions.splice(i, 1);
  else roleForm.value.permissions.push(p);
}

/* ---------- 删除 ---------- */
const confirm = ref({ show: false, type: '', obj: null });
function askDelete(type, obj) { confirm.value = { show: true, type, obj }; }
async function doDelete() {
  const { type, obj } = confirm.value;
  try {
    await api(`/api/${type === 'user' ? 'users' : 'roles'}/${obj.id}`, { method: 'DELETE' });
    toast('已删除', 'ok'); await load();
  } catch (e) { toast(e.message || String(e), 'err'); return false; }
}

const userCols = [
  { title: '用户', html: u => `<b>${esc(u.display_name || u.username)}</b> ${u.is_admin ? '<span class="badge badge-purple">管理员</span>' : ''}` },
  { title: '用户名', html: u => `<span class="mono">${esc(u.username)}</span>` },
  { title: '邮箱', html: u => `<span class="muted small">${esc(u.email || '-')}</span>` },
  { title: '角色', html: u => (u.roles || []).map(r => `<span class="badge badge-info">${esc(r)}</span>`).join(' ') || '<span class="muted">-</span>' },
  { title: '状态', html: u => `<span class="badge badge-${u.status === 'active' ? 'ok' : 'err'}">${u.status === 'active' ? '正常' : '禁用'}</span>` },
  { title: '操作', html: u => `<button class="btn btn-ghost btn-xs" data-act="user-edit" data-id="${u.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="user-del" data-id="${u.id}">删除</button>` },
];
const roleCols = [
  { title: '角色', html: r => `<b>${esc(r.display_name || r.name)}</b> ${r.builtin ? '<span class="badge badge-muted">内置</span>' : ''}` },
  { title: '标识', html: r => `<span class="mono">${esc(r.name)}</span>` },
  { title: '描述', html: r => `<span class="muted small">${esc(r.description || '-')}</span>` },
  { title: '权限', html: r => r.permissions.includes('*') ? '<span class="badge badge-purple">全部权限</span>' : `<span class="badge badge-info">${r.permissions.length} 项</span>` },
  { title: '用户数', key: 'user_count' },
  { title: '操作', html: r => `<button class="btn btn-ghost btn-xs" data-act="role-edit" data-id="${r.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="role-del" data-id="${r.id}" ${r.builtin ? 'disabled' : ''}>删除</button>` },
];
function onUserClick(e) {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const u = users.value.find(x => x.id === Number(b.dataset.id));
  if (b.dataset.act === 'user-edit') openUser(u); else askDelete('user', u);
}
function onRoleClick(e) {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const r = roles.value.find(x => x.id === Number(b.dataset.id));
  if (b.dataset.act === 'role-edit') openRole(r); else askDelete('role', r);
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <template v-else>
    <div class="card">
      <div class="card-head">
        <div class="tabs-inline">
          <button class="tab-btn" :class="{ on: tab === 'users' }" @click="tab = 'users'">用户管理 ({{ users.length }})</button>
          <button class="tab-btn" :class="{ on: tab === 'roles' }" @click="tab = 'roles'">角色管理 ({{ roles.length }})</button>
        </div>
        <button v-if="tab === 'users'" class="btn btn-primary btn-sm" id="btn-add-user" @click="openUser(null)">+ 新建用户</button>
        <button v-else class="btn btn-primary btn-sm" id="btn-add-role" @click="openRole(null)">+ 新建角色</button>
      </div>
      <div class="card-body no-pad">
        <div v-if="tab === 'users'" @click="onUserClick"><DataTable :columns="userCols" :rows="users" empty="暂无用户" /></div>
        <div v-else @click="onRoleClick"><DataTable :columns="roleCols" :rows="roles" empty="暂无角色" /></div>
      </div>
    </div>
  </template>

  <Modal v-model="userModal" :title="userEditing ? '编辑用户' : '新建用户'" :action="saveUser">
    <div class="form-row"><label>用户名</label><input v-model="userForm.username" class="inp" :disabled="!!userEditing" placeholder="alice" /></div>
    <div class="form-row"><label>显示名称</label><input v-model="userForm.display_name" class="inp" /></div>
    <div class="form-row"><label>邮箱</label><input v-model="userForm.email" class="inp" /></div>
    <div class="form-row"><label>密码</label><input v-model="userForm.password" type="password" class="inp" :placeholder="userEditing ? '留空表示不修改' : '至少 6 位'" /></div>
    <div class="form-row"><label>状态</label><select v-model="userForm.status" class="inp"><option value="active">正常</option><option value="disabled">禁用</option></select></div>
    <div class="form-row"><label>角色</label>
      <div class="check-list">
        <label v-for="r in roles" :key="r.id" class="check-item"><input type="checkbox" :value="r.id" v-model="userForm.role_ids" /> {{ r.display_name || r.name }}</label>
      </div>
    </div>
    <div class="form-row"><label class="check-item"><input type="checkbox" v-model="userForm.is_admin" /> 设为平台管理员（拥有全部权限）</label></div>
  </Modal>

  <Modal v-model="roleModal" :title="roleEditing ? '编辑角色' : '新建角色'" :action="saveRole" width="640px">
    <div class="form-grid-2">
      <div class="form-row"><label>角色标识</label><input v-model="roleForm.name" class="inp" :disabled="!!roleEditing" placeholder="devops" /></div>
      <div class="form-row"><label>显示名称</label><input v-model="roleForm.display_name" class="inp" /></div>
    </div>
    <div class="form-row"><label>描述</label><input v-model="roleForm.description" class="inp" /></div>
    <div class="sub-title">权限</div>
    <div class="check-list grid">
      <label v-for="p in permissions" :key="p.value" class="check-item"><input type="checkbox" :checked="roleForm.permissions.includes(p.value)" @change="togglePerm(p.value)" /> {{ p.label }} <span class="muted small mono">{{ p.value }}</span></label>
    </div>
  </Modal>

  <ConfirmModal v-model="confirm.show" title="确认删除"
    :message="`确定删除「${esc(confirm.obj ? (confirm.obj.display_name || confirm.obj.name) : '')}」吗？`"
    danger ok-text="删除" :action="doDelete" />
</template>
