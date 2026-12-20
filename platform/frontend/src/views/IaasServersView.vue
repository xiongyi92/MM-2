<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtTime, serverBadge } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const servers = ref([]);
const projects = ref([]);
const filter = ref('all');
const loading = ref(true);
const refreshing = ref(false);
const error = ref('');

const showCreate = ref(false);
const showConfirm = ref(false);
const showVnc = ref(false);
const vnc = reactive({ url: '', name: '', project: '', server_id: '', loading: false, error: '' });
const vncBusy = ref('');
const confirmState = reactive({ title: '', message: '', okText: '确认', action: null });
const createForm = reactive({ project: '', name: '', image_id: '', flavor_id: '', network_id: '', key_name: '' });
const createErr = ref('');
const options = reactive({ images: [], flavors: [], networks: [], projects: [], keypairs: [] });

async function load() {
  try {
    const res = await Promise.all([api('/api/iaas/servers'), api('/api/iaas/projects')]);
    servers.value = res[0];
    projects.value = res[1];
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 15000);

async function refresh() {
  if (refreshing.value) return;
  refreshing.value = true;
  try {
    await load();
  } finally {
    refreshing.value = false;
  }
}

const rows = computed(() => servers.value.filter(s => filter.value === 'all' || s.project === filter.value));
const summary = computed(() => `共 ${rows.value.length} 台 · 运行 ${rows.value.filter(s => s.status === 'ACTIVE').length} 台`);

const cols = [
  { title: '名称', html: s => `<b>${esc(s.name)}</b><div class="dim mono" style="font-size:10.5px">${esc(String(s.id).slice(0, 8))}</div>` },
  { title: '状态', html: s => serverBadge(s.status) },
  { title: '项目', html: s => `<span class="chip">${esc(s.project)}</span>` },
  { title: '规格', html: s => `<span class="small">${esc(s.flavor.name || '-')}</span><div class="dim small">${s.flavor.vcpus} vCPU / ${s.flavor.ram} MB / ${s.flavor.disk} GB</div>` },
  { title: 'IP 地址', html: s => (s.ips || []).map(i => `<span class="mono">${esc(i.addr)}</span> ${i.type === 'floating' ? '<span class="badge badge-cyan">浮动</span>' : ''}<div class="dim" style="font-size:10.5px">${esc(i.net)}</div>`).join('') || '<span class="dim">-</span>' },
  { title: '宿主机', html: s => `<span class="small muted">${esc(s.host || '-')}</span>` },
  { title: '创建时间', html: s => `<span class="muted small nowrap">${esc(fmtTime(s.created))}</span>` },
  {
    title: '操作', cls: 'actions',
    html: s => {
      let btns = '';
      if (s.status === 'ACTIVE') btns += `<button class="btn-link warn" data-act="stop" data-id="${esc(s.id)}">停止</button><button class="btn-link" data-act="reboot" data-id="${esc(s.id)}">重启</button>`;
      if (s.status === 'SHUTOFF') btns += `<button class="btn-link" data-act="start" data-id="${esc(s.id)}">启动</button>`;
      btns += `<button class="btn-link" data-act="vnc" data-id="${esc(s.id)}" title="通过 noVNC 打开图形控制台">VNC</button>`;
      btns += `<button class="btn-link danger" data-act="delete" data-id="${esc(s.id)}">删除</button>`;
      return btns;
    },
  },
];

function onTableClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  onAction(btn.dataset.id, btn.dataset.act);
}

async function onAction(id, act) {
  const s = servers.value.find(x => x.id === id);
  if (!s) return;
  if (act === 'vnc') { return openVnc(s); }
  if (act === 'delete') {
    Object.assign(confirmState, {
      title: '删除虚拟机',
      message: `确认删除虚拟机 <b>${esc(s.name)}</b>（项目 <span class="chip">${esc(s.project)}</span>）？<br><span class="muted small">删除后实例及其磁盘将被释放，不可恢复。</span>`,
      okText: '确认删除',
      action: async () => {
        await api(`/api/iaas/servers/${s.id}/action`, { method: 'POST', body: { action: 'delete', project: s.project, name: s.name } });
        toast(`已提交删除 ${s.name}`, 'ok');
        setTimeout(load, 1500);
      },
    });
    showConfirm.value = true;
    return;
  }
  try {
    await api(`/api/iaas/servers/${s.id}/action`, { method: 'POST', body: { action: act, project: s.project, name: s.name } });
    toast(`已提交 ${s.name} 的「${{ start: '启动', stop: '停止', reboot: '重启' }[act]}」操作`, 'ok');
    setTimeout(load, 1200);
  } catch (e) {
    toast(e.message, 'err');
  }
}

/* ---------- noVNC 图形控制台 ---------- */
async function openVnc(s) {
  if (vncBusy.value) return;
  vncBusy.value = s.id;
  Object.assign(vnc, { url: '', name: s.name, project: s.project, server_id: s.id, loading: true, error: '' });
  showVnc.value = true;
  try {
    const r = await api(`/api/iaas/servers/${encodeURIComponent(s.id)}/console?project=${encodeURIComponent(s.project)}&name=${encodeURIComponent(s.name)}`);
    if (!r || !r.url) throw new Error('Nova 未返回控制台地址');
    vnc.url = r.url;
  } catch (e) {
    vnc.error = e.message || String(e);
    toast('获取 VNC 控制台失败：' + vnc.error, 'err');
  } finally {
    vnc.loading = false;
    vncBusy.value = '';
  }
}
function refreshVnc() {
  const s = servers.value.find(x => x.id === vnc.server_id);
  if (s) openVnc(s);
}

async function loadOptions(project = '') {
  const url = '/api/iaas/keypairs' + (project ? '?project=' + encodeURIComponent(project) : '');
  try {
    options.keypairs = await api(url);
  } catch (e) {
    options.keypairs = [];
  }
  if (createForm.key_name && !options.keypairs.some(k => k.name === createForm.key_name)) {
    createForm.key_name = '';
  }
}

async function openCreate() {
  createErr.value = '';
  try {
    const [imgs, flavs, nets, projs] = await Promise.all([
      api('/api/iaas/images'), api('/api/iaas/flavors'), api('/api/iaas/networks'), api('/api/iaas/projects'),
    ]);
    options.images = imgs.filter(i => i.status === 'active');
    options.flavors = flavs;
    options.networks = nets;
    options.projects = projs.filter(p => p.accessible !== false);
    if (!options.projects.length) options.projects = projs;
  } catch (e) {
    return toast(e.message, 'err');
  }
  Object.assign(createForm, {
    project: options.projects.length ? options.projects[0].name : '',
    name: '',
    image_id: options.images.length ? options.images[0].id : '',
    flavor_id: options.flavors.length ? options.flavors[0].id : '',
    network_id: options.networks.length ? options.networks[0].id : '',
    key_name: '',
  });
  await loadOptions(createForm.project);
  showCreate.value = true;
}

async function submitCreate() {
  createErr.value = '';
  try {
    const body = {
      project: createForm.project, name: createForm.name.trim(), image_id: createForm.image_id,
      flavor_id: createForm.flavor_id, network_id: createForm.network_id, key_name: createForm.key_name,
    };
    if (!body.name) throw new Error('请输入虚拟机名称');
    const r = await api('/api/iaas/servers', { method: 'POST', body });
    toast(`已提交创建 ${r.name}，正在后台构建`, 'ok');
    setTimeout(load, 1500);
  } catch (e) {
    createErr.value = e.message || String(e);
    throw e;
  }
}
</script>

<template>
  <div class="toolbar">
    <label>项目</label>
    <select id="srv-proj" v-model="filter">
      <option value="all">全部项目</option>
      <option v-for="p in projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option>
    </select>
    <span class="spacer"></span>
    <span class="card-hint">{{ summary }}</span>
    <button class="btn btn-sm" :disabled="refreshing || loading" title="刷新虚拟机状态" @click="refresh">
      {{ refreshing ? '刷新中...' : '↻ 刷新状态' }}
    </button>
    <button class="btn btn-primary btn-sm" @click="openCreate">＋ 创建虚拟机</button>
  </div>

  <div class="card">
    <div class="card-body no-pad" @click="onTableClick">
      <div v-if="loading" class="loading"><span class="spinner"></span>加载虚拟机列表...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="cols" :rows="rows" empty="暂无虚拟机" />
    </div>
  </div>

  <Modal v-model="showCreate" title="创建虚拟机" width="620px" ok-text="创建" busy-text="提交中..." :action="submitCreate">
    <div v-if="createErr" class="banner banner-err" style="margin:0 0 12px">{{ createErr }}</div>
    <div class="form-grid">
      <label class="field"><span>项目</span>
        <select v-model="createForm.project" @change="loadOptions(createForm.project)">
          <option v-for="p in options.projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option>
        </select>
      </label>
      <label class="field"><span>虚拟机名称</span><input v-model="createForm.name" type="text" placeholder="如 vm-web-01" maxlength="63"></label>
      <label class="field"><span>镜像</span>
        <select v-model="createForm.image_id">
          <option v-for="i in options.images" :key="i.id" :value="i.id">{{ i.name }}（{{ i.disk_format }} · {{ fmtBytes(i.size) }}）</option>
        </select>
      </label>
      <label class="field"><span>规格</span>
        <select v-model="createForm.flavor_id">
          <option v-for="f in options.flavors" :key="f.id" :value="f.id">{{ f.name }}（{{ f.vcpus }}C / {{ f.ram }}MB / {{ f.disk }}GB）</option>
        </select>
      </label>
      <label class="field"><span>网络</span>
        <select v-model="createForm.network_id">
          <option v-for="n in options.networks" :key="n.id" :value="n.id">{{ n.name }}{{ n['router:external'] ? '（外部）' : '' }}{{ n.shared ? '（共享）' : '' }}</option>
        </select>
      </label>
      <label class="field"><span>SSH 密钥（可选）</span>
        <select v-model="createForm.key_name">
          <option value="">不注入密钥</option>
          <option v-for="k in options.keypairs" :key="k.name" :value="k.name">{{ k.name }}</option>
        </select>
      </label>
      <div class="field full"><div class="hint">名称支持中文、字母、数字及 . _ -；虚拟机创建后将接入所选网络，可在控制台或通过浮动 IP 访问。使用 cloud-init 镜像可自动注入密钥。</div></div>
    </div>
  </Modal>

  <ConfirmModal v-model="showConfirm" :title="confirmState.title" :message="confirmState.message" :ok-text="confirmState.okText" :action="confirmState.action" />

  <Modal v-model="showVnc" :title="`VNC 控制台 · ${vnc.name}`" width="1080px" hide-ok cancel-text="关闭" @close="vnc.url = ''">
    <div class="vnc-bar">
      <span class="chip">{{ vnc.project }}</span>
      <span class="mono dim" style="font-size:11px">{{ vnc.server_id }}</span>
      <span class="spacer" style="flex:1"></span>
      <button class="btn btn-sm" :disabled="vnc.loading" @click="refreshVnc">↻ 重新获取地址</button>
      <a v-if="vnc.url" class="btn btn-sm" :href="vnc.url" target="_blank" rel="noopener">↗ 新窗口打开</a>
    </div>
    <div v-if="vnc.loading" class="loading" style="padding:120px 0"><span class="spinner"></span>正在向 Nova 申请 VNC 控制台令牌...</div>
    <div v-else-if="vnc.error" class="banner banner-err" style="margin:0">无法打开控制台：{{ vnc.error }}</div>
    <iframe v-else-if="vnc.url" id="vnc-frame" class="vnc-frame" :src="vnc.url" allowfullscreen allow="clipboard-read; clipboard-write; fullscreen"></iframe>
    <div class="muted small" style="margin-top:8px">控制台通过 Nova os-getVNCConsole 获取一次性令牌并由 noVNC（192.168.43.5:6080）提供图形界面；黑屏表示虚拟机未运行、未安装图形环境或尚未完成启动，可先点击「启动」或等待系统引导。</div>
  </Modal>
</template>
