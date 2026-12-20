<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtUptime, badge, progressHtml } from '../utils';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import DataTable from '../components/DataTable.vue';
import Gauge from '../components/Gauge.vue';

const rows = ref([]);
const summary = ref({});
const meta = ref({ roles: [], envs: [], default_agent_port: 9199 });
const loading = ref(true);
const refreshing = ref(false);
const err = ref('');

const kw = ref('');
const fRole = ref('');
const fEnv = ref('');
const fStatus = ref('');

const testingId = ref(0);

async function load() {
  try {
    const d = await api('/api/hosts/overview');
    rows.value = d.rows || [];
    summary.value = d.summary || {};
    if (d.meta) meta.value = d.meta;
    err.value = '';
  } catch (e) {
    err.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 30000);

async function refresh() {
  if (refreshing.value) return;
  refreshing.value = true;
  try { await load(); } finally { refreshing.value = false; }
}

function roleInfo(key) {
  return (meta.value.roles || []).find(r => r.key === key) || { key, label: key || '通用主机', icon: '▥', color: '#94a3b8' };
}
function envInfo(key) {
  return (meta.value.envs || []).find(e => e.key === key) || { key, label: key || '生产', color: '#94a3b8' };
}
function roleBadge(key) {
  const r = roleInfo(key);
  return `<span class="badge" style="color:${esc(r.color)};background:rgba(148,163,184,.12)">${esc(r.icon)} ${esc(r.label)}</span>`;
}
function envBadge(key) {
  const e = envInfo(key);
  return `<span class="badge" style="color:${esc(e.color)};background:rgba(148,163,184,.12)">${esc(e.label)}</span>`;
}
function tokenSourceText(h) {
  if (h.token_source === 'custom') return '主机独立 Token';
  if (h.token_source === 'global') return '全局默认 Token';
  return '未配置 Token';
}
function fmtLoad(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(2) : '-';
}

const filteredRows = computed(() => {
  const key = kw.value.trim().toLowerCase();
  return rows.value.filter(r => {
    if (fRole.value && r.role !== fRole.value) return false;
    if (fEnv.value && r.env !== fEnv.value) return false;
    if (fStatus.value === 'online' && !(r.enabled && r.online)) return false;
    if (fStatus.value === 'offline' && !(r.enabled && !r.online)) return false;
    if (fStatus.value === 'disabled' && r.enabled) return false;
    if (key) {
      const hay = [r.name, r.hostname, r.address, r.agent_url, r.description, r.os, r.role, r.env].join(' ').toLowerCase();
      if (!hay.includes(key)) return false;
    }
    return true;
  });
});

const cols = computed(() => [
  {
    title: '主机',
    html: r => `<b>${esc(r.name)}</b>` +
      `<div class="dim small">${r.hostname && r.hostname !== r.name ? esc(r.hostname) + ' · ' : ''}${esc(r.description || '')}</div>`,
  },
  { title: '角色', html: r => roleBadge(r.role) },
  { title: '环境', html: r => envBadge(r.env) },
  {
    title: '地址 / Agent',
    html: r => `<span class="mono small">${esc(r.address || '-')}</span>` +
      `<div class="dim small mono" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.agent_url || '')}">${esc(r.agent_url || '-')}</div>`,
  },
  {
    title: '状态',
    html: r => {
      if (!r.enabled) return badge('已停用', 'muted');
      if (r.online) return `${badge('在线', 'ok')} <span class="dim small">${esc(r.latency_ms || 0)} ms</span>`;
      return `${badge('离线', 'err')}<div class="dim small" style="max-width:180px;white-space:normal">${esc(r.error || '不可达')}</div>`;
    },
  },
  {
    title: 'CPU',
    html: r => (r.enabled && r.online)
      ? `<div class="prog-cell">${progressHtml(r.cpu_percent)}<span>${esc(r.cpu_percent)}%</span></div><div class="dim small">${esc(r.cpu_count || '-')} 核</div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '内存',
    html: r => (r.enabled && r.online)
      ? `<div class="prog-cell">${progressHtml(r.mem_percent)}<span>${esc(r.mem_percent)}%</span></div>` +
        `<div class="dim small">${esc(fmtBytes((r.mem || {}).used || 0))} / ${esc(fmtBytes((r.mem || {}).total || 0))}</div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '根分区',
    html: r => (r.enabled && r.online)
      ? `<div class="prog-cell">${progressHtml(r.disk_root_percent)}<span>${esc(r.disk_root_percent)}%</span></div>` +
        `<div class="dim small">${esc(fmtBytes((r.disk_root || {}).used || 0))} / ${esc(fmtBytes((r.disk_root || {}).total || 0))}</div>`
      : '<span class="dim">-</span>',
  },
  {
    title: '负载 / 系统',
    html: r => (r.enabled && r.online)
      ? `<span class="mono small">${esc(fmtLoad(r.load1))}</span><div class="dim small">${esc(r.os || '-')}</div>`
      : `<span class="dim">${esc(r.os || '-')}</span>`,
  },
  {
    title: '运行时间',
    html: r => (r.enabled && r.online)
      ? `<span class="small nowrap">${esc(fmtUptime(r.uptime_seconds || 0))}</span>`
      : '<span class="dim">-</span>',
  },
  {
    title: '操作',
    cls: 'actions',
    html: r =>
      `<button class="btn btn-xs" data-act="detail" data-id="${r.id}">详情</button> ` +
      `<button class="btn btn-xs" data-act="test" data-id="${r.id}" ${testingId.value === r.id ? 'disabled' : ''}>${testingId.value === r.id ? '测试中...' : '测试'}</button> ` +
      `<button class="btn btn-xs" data-act="edit" data-id="${r.id}">编辑</button> ` +
      `<button class="btn btn-xs" data-act="toggle" data-id="${r.id}">${r.enabled ? '停用' : '启用'}</button> ` +
      `<button class="btn btn-xs btn-danger" data-act="del" data-id="${r.id}">删除</button>`,
  },
]);

/* ---------------- 添加 / 编辑 ---------------- */
const showForm = ref(false);
const editingId = ref(null);
const editingRow = computed(() => editingId.value ? rows.value.find(r => r.id === editingId.value) : null);
const form = reactive({ name: '', address: '', agent_url: '', agent_token: '', role: 'general', env: 'production', description: '', enabled: true });
const formErr = ref('');
const tokenPlaceholder = computed(() => {
  if (!editingId.value) return '留空使用系统全局 Token';
  const r = editingRow.value || {};
  if (r.token_source === 'custom') return `已配置 ${r.agent_token_masked || ''}（留空不修改）`;
  if (r.token_source === 'global') return `使用全局 Token ${r.agent_token_masked || ''}（留空不修改）`;
  return '未配置（可使用全局 Token）';
});

function openForm(row) {
  editingId.value = row ? row.id : null;
  Object.assign(form, {
    name: row ? row.name : '',
    address: row ? row.address : '',
    agent_url: row ? (row.agent_url_custom ? row.agent_url : '') : '',
    agent_token: '',
    role: row ? row.role : 'general',
    env: row ? row.env : 'production',
    description: row ? row.description : '',
    enabled: row ? !!row.enabled : true,
  });
  formErr.value = '';
  showForm.value = true;
}

async function save() {
  formErr.value = '';
  if (!form.name.trim() && !form.address.trim() && !form.agent_url.trim()) {
    formErr.value = '请填写主机名称与地址（或 Agent 地址）';
    return false;
  }
  if (!form.address.trim() && !form.agent_url.trim()) {
    formErr.value = '请填写主机地址或 Agent 地址';
    return false;
  }
  try {
    const body = {
      name: form.name.trim(), address: form.address.trim(), agent_url: form.agent_url.trim(),
      role: form.role, env: form.env, description: form.description.trim(), enabled: !!form.enabled,
    };
    if (form.agent_token.trim()) body.agent_token = form.agent_token.trim();
    if (editingId.value) await api('/api/hosts/' + editingId.value, { method: 'PUT', body });
    else await api('/api/hosts', { method: 'POST', body });
    toast(editingId.value ? '物理主机已更新' : '物理主机已添加', 'ok');
    showForm.value = false;
    await load();
    return true;
  } catch (e) {
    formErr.value = e.message || String(e);
    return false;
  }
}

/* ---------------- 测试 / 启停 / 删除 ---------------- */
async function testHost(row) {
  if (testingId.value) return;
  testingId.value = row.id;
  try {
    const r = await api('/api/hosts/' + row.id + '/test', { method: 'POST', body: {} });
    if (r.ok) toast(`连接成功：${r.hostname || row.name}（${r.latency_ms} ms）`, 'ok');
    else toast('连接失败：' + (r.detail || '未知错误'), 'err');
    await load();
  } catch (e) {
    toast(e.message || String(e), 'err');
  } finally {
    testingId.value = 0;
  }
}

async function toggleHost(row) {
  try {
    await api('/api/hosts/' + row.id, { method: 'PUT', body: { enabled: !row.enabled } });
    toast(row.enabled ? `已停用主机「${row.name}」` : `已启用主机「${row.name}」`, 'ok');
    await load();
  } catch (e) {
    toast(e.message || String(e), 'err');
  }
}

const confirmDel = ref(null);
const confirmOpen = computed({ get: () => !!confirmDel.value, set: v => { if (!v) confirmDel.value = null; } });
async function doDelete() {
  if (!confirmDel.value) return false;
  try {
    await api('/api/hosts/' + confirmDel.value.id, { method: 'DELETE' });
    toast('物理主机已删除', 'ok');
    confirmDel.value = null;
    await load();
  } catch (e) {
    toast(e.message || String(e), 'err');
    return false;
  }
}

function onAction(ev) {
  const b = ev.target.closest('button[data-act]');
  if (!b) return;
  const row = rows.value.find(x => x.id === Number(b.dataset.id));
  if (!row) return;
  const act = b.dataset.act;
  if (act === 'detail') openDetail(row);
  else if (act === 'test') testHost(row);
  else if (act === 'edit') openForm(row);
  else if (act === 'toggle') toggleHost(row);
  else if (act === 'del') confirmDel.value = row;
}

/* ---------------- 批量导入 ---------------- */
const importOpen = ref(false);
const importText = ref('');
const importMode = ref('skip');
const importResult = ref(null);
const importErr = ref('');
const importFileName = ref('');

const SAMPLE_CSV = `name,address,role,env,agent_token,description
compute-01,192.168.43.11,openstack-compute,production,,计算节点 01
compute-02,192.168.43.12,openstack-compute,production,,计算节点 02
k8s-node-01,192.168.43.21,k8s-node,lab,,Kubernetes 工作节点
db-01,192.168.43.31,database,production,,数据库节点`;

const SAMPLE_JSON = JSON.stringify({
  items: [
    { name: 'compute-01', address: '192.168.43.11', role: 'openstack-compute', env: 'production', description: '计算节点 01' },
    { name: 'k8s-node-01', address: '192.168.43.21', role: 'k8s-node', env: 'lab', description: 'Kubernetes 工作节点' },
    { name: 'db-01', address: '192.168.43.31', agent_url: 'http://192.168.43.31:9199', role: 'database', env: 'production', enabled: true },
  ],
}, null, 2);

function openImport() {
  importText.value = '';
  importMode.value = 'skip';
  importResult.value = null;
  importErr.value = '';
  importFileName.value = '';
  importOpen.value = true;
}

function fillSample(kind) {
  importText.value = kind === 'json' ? SAMPLE_JSON : SAMPLE_CSV;
  importFileName.value = kind === 'json' ? '示例 JSON' : '示例 CSV';
  importErr.value = '';
}

function onImportFile(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = '';
  if (!file) return;
  if (file.size > 2 * 1024 * 1024) {
    importErr.value = '文件过大（最大 2MB），请拆分后导入';
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    importText.value = String(reader.result || '');
    importFileName.value = file.name;
    importErr.value = '';
  };
  reader.onerror = () => { importErr.value = '文件读取失败'; };
  reader.readAsText(file, 'utf-8');
}

const importCols = [
  { title: '#', html: r => `<span class="dim small">${esc(r.index)}</span>` },
  { title: '主机', html: r => `<b>${esc(r.name || '-')}</b>` },
  {
    title: '结果',
    html: r => {
      const map = { created: ['新建', 'ok'], updated: ['更新', 'info'], skipped: ['跳过', 'warn'], failed: ['失败', 'err'] };
      const m = map[r.result] || ['未知', 'muted'];
      return badge(m[0], m[1]);
    },
  },
  { title: '说明', html: r => `<span class="small">${esc(r.reason || r.error || (r.id ? 'ID ' + r.id : '-'))}</span>` },
];

async function importAction() {
  if (importResult.value) {
    importOpen.value = false;
    return true;
  }
  importErr.value = '';
  if (!importText.value.trim()) {
    importErr.value = '请粘贴导入内容或选择文件';
    return false;
  }
  try {
    const r = await api('/api/hosts/import', { method: 'POST', body: { text: importText.value, mode: importMode.value } });
    importResult.value = r;
    const okCount = (r.created || 0) + (r.updated || 0);
    toast(`导入完成：新建 ${r.created || 0} / 更新 ${r.updated || 0} / 跳过 ${r.skipped || 0} / 失败 ${r.failed || 0}`, r.failed ? 'err' : 'ok');
    load();
    return false;
  } catch (e) {
    importErr.value = e.message || String(e);
    return false;
  }
}

/* ---------------- 主机详情 ---------------- */
const detail = ref(null);
const detailLoading = ref(false);
const detailOpen = computed({ get: () => !!detail.value, set: v => { if (!v) detail.value = null; } });
const dHost = computed(() => (detail.value && detail.value.host) || {});
const dProbe = computed(() => (detail.value && detail.value.probe) || {});
const dMd = computed(() => (detail.value && detail.value.mariadb) || {});
const dMc = computed(() => (detail.value && detail.value.memcached) || {});
const dOvs = computed(() => (detail.value && detail.value.ovs) || {});
const dRole = computed(() => roleInfo(dHost.value.role));
const dEnv = computed(() => envInfo(dHost.value.env));
const dDiskData = computed(() => {
  const disk = dProbe.value.disk || {};
  return disk['/data'] || {};
});
const dLoad = computed(() => {
  const l = dProbe.value.load || {};
  return ['1', '5', '15'].map(k => (l[k] === undefined || l[k] === null ? '-' : Number(l[k]).toFixed(2))).join(' / ');
});

const svcCols = [
  { title: '服务', html: s => `<b class="mono">${esc(s.name)}</b>` },
  { title: '状态', html: s => badge(s.state || s.active || '-', s.state === 'active' ? 'ok' : 'warn') },
  { title: 'PID', html: s => `<span class="mono small">${esc(s.pid || '-')}</span>` },
  { title: '描述', html: s => `<span class="small dim">${esc(s.desc || '-')}</span>` },
];

async function openDetail(row) {
  detail.value = { host: row };
  detailLoading.value = true;
  try {
    detail.value = await api('/api/hosts/' + row.id);
  } catch (e) {
    toast(e.message || String(e), 'err');
    detail.value = null;
  } finally {
    detailLoading.value = false;
  }
}

async function refreshDetail() {
  if (detailLoading.value || !detail.value) return;
  const h = detail.value.host || detail.value;
  await openDetail(h);
  load();
}
</script>

<template>
  <div class="page">
    <div class="hero">
      <div>
        <h2>物理主机</h2>
        <p class="muted">多主机统一纳管 · Agent 配置 · 批量导入 · 实时资源与服务监控</p>
      </div>
      <div class="hero-actions">
        <button class="btn btn-sm" :disabled="refreshing" @click="refresh">{{ refreshing ? '刷新中...' : '↻ 刷新' }}</button>
        <button class="btn btn-sm" id="btn-host-import" @click="openImport">⇪ 批量导入</button>
        <button class="btn btn-primary" id="btn-host-add" @click="openForm(null)">＋ 添加主机</button>
      </div>
    </div>

    <div class="svc-kpis hosts-kpis">
      <div class="kpi">
        <div class="kpi-ico">▥</div>
        <div><div class="kpi-label">物理主机总数</div><div class="kpi-val">{{ summary.total ?? rows.length }}</div></div>
      </div>
      <div class="kpi">
        <div class="kpi-ico" style="color:#4ade80;background:rgba(34,197,94,.12)">✓</div>
        <div><div class="kpi-label">在线主机</div><div class="kpi-val">{{ summary.online ?? '-' }}</div></div>
      </div>
      <div class="kpi">
        <div class="kpi-ico" style="color:#f87171;background:rgba(239,68,68,.12)">!</div>
        <div><div class="kpi-label">离线主机</div><div class="kpi-val">{{ summary.offline ?? '-' }}</div></div>
      </div>
      <div class="kpi">
        <div class="kpi-ico" style="color:#94a3b8;background:rgba(148,163,184,.12)">■</div>
        <div><div class="kpi-label">已停用</div><div class="kpi-val">{{ summary.disabled ?? '-' }}</div></div>
      </div>
      <div class="kpi">
        <div class="kpi-ico">∿</div>
        <div><div class="kpi-label">平均 CPU</div><div class="kpi-val">{{ summary.cpu_avg ?? 0 }}<small>%</small></div><div class="kpi-sub">内存 {{ summary.mem_avg ?? 0 }}% · 磁盘 {{ summary.disk_avg ?? 0 }}%</div></div>
      </div>
    </div>

    <div v-if="err" class="banner banner-err">获取物理主机数据失败：{{ err }}</div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>主机列表</div>
        <span class="card-hint">显示 {{ filteredRows.length }} / {{ rows.length }} 台 · 每 30 秒自动探测</span>
      </div>
      <div class="card-body">
        <div class="filters">
          <input v-model="kw" type="search" placeholder="搜索名称 / 地址 / Agent / 系统" />
          <select v-model="fRole">
            <option value="">全部角色</option>
            <option v-for="r in (meta.roles || [])" :key="r.key" :value="r.key">{{ r.icon }} {{ r.label }}</option>
          </select>
          <select v-model="fEnv">
            <option value="">全部环境</option>
            <option v-for="e in (meta.envs || [])" :key="e.key" :value="e.key">{{ e.label }}</option>
          </select>
          <select v-model="fStatus">
            <option value="">全部状态</option>
            <option value="online">在线</option>
            <option value="offline">离线</option>
            <option value="disabled">已停用</option>
          </select>
          <button v-if="kw || fRole || fEnv || fStatus" class="btn-link" @click="kw = ''; fRole = ''; fEnv = ''; fStatus = ''">清空筛选</button>
        </div>
      </div>
      <div class="card-body no-pad" @click="onAction">
        <div v-if="loading && !rows.length" class="loading"><span class="spinner"></span>正在探测物理主机...</div>
        <DataTable v-else :columns="cols" :rows="filteredRows" empty="暂无物理主机，点击右上角添加或批量导入" />
      </div>
    </div>

    <!-- 添加 / 编辑主机 -->
    <Modal v-model="showForm" :title="editingId ? '编辑物理主机' : '添加物理主机'" width="660px"
      :ok-text="editingId ? '保存' : '添加'" :action="save">
      <div class="form">
        <div class="form-grid">
          <label class="field">
            <span>主机名称</span>
            <input v-model="form.name" placeholder="如 compute-01（留空自动使用地址）" />
          </label>
          <label class="field">
            <span>主机地址（IP / 主机名）*</span>
            <input v-model="form.address" placeholder="如 192.168.43.11" />
          </label>
          <label class="field">
            <span>角色</span>
            <select v-model="form.role">
              <option v-for="r in (meta.roles || [])" :key="r.key" :value="r.key">{{ r.icon }} {{ r.label }}</option>
            </select>
          </label>
          <label class="field">
            <span>环境</span>
            <select v-model="form.env">
              <option v-for="e in (meta.envs || [])" :key="e.key" :value="e.key">{{ e.label }}</option>
            </select>
          </label>
          <label class="field full">
            <span>Agent 地址</span>
            <input v-model="form.agent_url" :placeholder="editingId ? '留空表示不修改已配置的 Agent 地址' : '留空则自动使用 http://地址:' + (meta.default_agent_port || 9199)" />
            <div class="hint">可填写完整地址，如 http://192.168.43.11:9199；留空时按主机地址与默认端口自动生成</div>
          </label>
          <label class="field full">
            <span>Agent Token</span>
            <input v-model="form.agent_token" type="password" :placeholder="tokenPlaceholder" autocomplete="new-password" />
            <div class="hint">留空时使用系统配置的全局 Agent Token{{ editingId ? '；编辑时留空表示不修改' : '' }}</div>
          </label>
          <label class="field full">
            <span>说明</span>
            <input v-model="form.description" placeholder="用途、机房位置等备注" />
          </label>
        </div>
        <label class="check-line"><input v-model="form.enabled" type="checkbox" /> <span>启用该主机（纳入定时探测与监控采样）</span></label>
        <div v-if="formErr" class="err">{{ formErr }}</div>
      </div>
    </Modal>

    <!-- 批量导入 -->
    <Modal v-model="importOpen" :title="importResult ? '批量导入结果' : '批量导入物理主机'" width="800px"
      :ok-text="importResult ? '完成' : '开始导入'" busy-text="导入中..." :action="importAction">
      <template v-if="importResult">
        <div class="result-chips">
          <span class="badge badge-info">共 {{ importResult.total }} 条</span>
          <span class="badge badge-ok">新建 {{ importResult.created }}</span>
          <span class="badge badge-cyan">更新 {{ importResult.updated }}</span>
          <span class="badge badge-warn">跳过 {{ importResult.skipped }}</span>
          <span class="badge" :class="importResult.failed ? 'badge-err' : 'badge-muted'">失败 {{ importResult.failed }}</span>
          <span class="badge badge-muted">模式 {{ importResult.mode === 'update' ? '更新' : '跳过重复' }}</span>
        </div>
        <DataTable :columns="importCols" :rows="importResult.results || []" empty="无导入明细" />
      </template>
      <div v-else class="form">
        <div class="hint-box">
          <div>支持 CSV（首行表头，逗号或 Tab 分隔）、JSON 数组 / <code>items</code> / <code>hosts</code>、JSON Lines。表头支持中英文别名：名称(name)、地址(ip/host/地址)、角色(role/角色)、环境(env/环境)、Agent 地址(agent_url/url)、Token、说明(description/说明)、启用(enabled/状态)。</div>
          <div>未填写 Agent 地址时自动按 <code>http://地址:{{ meta.default_agent_port || 9199 }}</code> 生成；Token 留空时回退系统全局 Token；重复主机按名称或 Agent 地址识别。</div>
        </div>
        <div class="toolbar" style="margin-bottom:10px">
          <button class="btn btn-sm" type="button" @click="fillSample('csv')">填充 CSV 示例</button>
          <button class="btn btn-sm" type="button" @click="fillSample('json')">填充 JSON 示例</button>
          <label class="btn btn-sm" style="cursor:pointer;position:relative">
            选择文件
            <input type="file" accept=".csv,.json,.jsonl,.txt" style="display:none" @change="onImportFile" />
          </label>
          <span v-if="importFileName" class="dim small">已读取：{{ importFileName }}</span>
        </div>
        <label class="field">
          <span>导入内容 *</span>
          <textarea v-model="importText" rows="11" class="mono" placeholder="粘贴 CSV / JSON 内容，或点击上方选择文件"></textarea>
        </label>
        <label class="field" style="max-width:300px">
          <span>重复主机处理方式</span>
          <select v-model="importMode">
            <option value="skip">跳过已存在的主机（skip）</option>
            <option value="update">更新已存在的主机（update）</option>
          </select>
        </label>
        <div v-if="importErr" class="err">{{ importErr }}</div>
      </div>
    </Modal>

    <!-- 主机详情监控 -->
    <Modal v-model="detailOpen" :title="'主机详情 · ' + (dHost.name || '')" width="880px" hide-ok cancel-text="关闭">
      <div v-if="detailLoading" class="loading"><span class="spinner"></span>正在采集主机监控数据...</div>
      <div v-else-if="detail" class="host-detail">
        <div class="detail-meta">
          <span v-if="!detail.disabled && detail.online" class="badge badge-ok">在线</span>
          <span v-else-if="detail.disabled" class="badge badge-muted">已停用</span>
          <span v-else class="badge badge-err">离线</span>
          <span class="badge" :style="{ color: dRole.color, background: 'rgba(148,163,184,.12)' }">{{ dRole.icon }} {{ dRole.label }}</span>
          <span class="badge" :style="{ color: dEnv.color, background: 'rgba(148,163,184,.12)' }">{{ dEnv.label }}</span>
          <span v-if="detail.online" class="badge badge-muted">延迟 {{ dProbe.latency_ms || 0 }} ms</span>
          <button class="btn btn-sm" style="margin-left:auto" :disabled="detailLoading" @click="refreshDetail">↻ 刷新数据</button>
        </div>
        <div class="detail-sub mono small dim">
          地址 {{ dHost.address || '-' }} · Agent {{ dHost.agent_url || '-' }} · Token {{ dHost.agent_token_masked || '未配置' }}（{{ tokenSourceText(dHost) }}）
        </div>

        <div v-if="detail.error" class="banner banner-err" style="margin-top:12px">主机 Agent 调用失败：{{ detail.error }}</div>

        <template v-if="detail.online">
          <div class="gauges detail-gauges">
            <Gauge :value="dProbe.cpu_percent || 0" label="CPU" :sub="`${dProbe.cpu_count || '-'} 核`" />
            <Gauge :value="dProbe.mem_percent || 0" label="内存" :sub="`${fmtBytes((dProbe.mem || {}).used || 0)} / ${fmtBytes((dProbe.mem || {}).total || 0)}`" />
            <Gauge :value="dProbe.disk_root_percent || 0" label="根分区 /" :sub="`${fmtBytes((dProbe.disk_root || {}).used || 0)} / ${fmtBytes((dProbe.disk_root || {}).total || 0)}`" />
            <Gauge v-if="dDiskData.total" :value="dDiskData.percent || 0" label="数据分区 /data" :sub="`${fmtBytes(dDiskData.used || 0)} / ${fmtBytes(dDiskData.total || 0)}`" />
            <Gauge :value="dProbe.swap_percent || 0" label="Swap" :sub="`${fmtBytes((dProbe.swap || {}).used || 0)} / ${fmtBytes((dProbe.swap || {}).total || 0)}`" />
          </div>
          <div class="info-grid">
            <div><span>主机名</span><b>{{ dProbe.hostname || '-' }}</b></div>
            <div><span>操作系统</span><b>{{ dProbe.os || '-' }}</b></div>
            <div><span>内核版本</span><b class="mono">{{ dProbe.kernel || '-' }}</b></div>
            <div><span>CPU 型号</span><b>{{ dProbe.cpu_model || '-' }}</b></div>
            <div><span>负载 (1 / 5 / 15 分钟)</span><b>{{ dLoad }}</b></div>
            <div><span>运行时间</span><b>{{ fmtUptime(dProbe.uptime_seconds || 0) }}</b></div>
            <div><span>网络 RX / TX</span><b>{{ fmtBytes((dProbe.net || {}).rx_bytes || 0) }} / {{ fmtBytes((dProbe.net || {}).tx_bytes || 0) }}</b></div>
            <div><span>Agent 采样时间</span><b>{{ dProbe.agent_time || '-' }}</b></div>
          </div>

          <h4>系统服务 <span class="dim small">{{ (detail.systemd || {}).active || 0 }} / {{ (detail.systemd || {}).total || 0 }} 运行中</span></h4>
          <div v-if="(detail.errors || {}).services" class="banner banner-err">{{ detail.errors.services }}</div>
          <DataTable v-else :columns="svcCols" :rows="detail.services || []" empty="暂无系统服务数据" />

          <h4>数据库 / 中间件 / 网络（主机 Agent 自动探测）</h4>
          <div class="mw-grid">
            <div class="mw-card">
              <div class="mw-head">
                <b>MariaDB</b>
                <span v-if="dMd.error" class="badge badge-err">异常</span>
                <span v-else class="badge" :class="dMd.active === 'active' ? 'badge-ok' : 'badge-muted'">{{ dMd.active || '-' }}</span>
              </div>
              <div v-if="dMd.error" class="dim small">{{ dMd.error }}</div>
              <template v-else>
                <div class="kv"><span>版本</span><b>{{ dMd.version || '-' }}</b></div>
                <div class="kv"><span>端口 / 连接数</span><b>{{ dMd.port || '-' }} / {{ dMd.threads_connected ?? '-' }}</b></div>
                <div class="kv"><span>QPS / 慢查询</span><b>{{ dMd.qps ?? '-' }} / {{ dMd.slow_queries ?? '-' }}</b></div>
                <div class="kv"><span>缓冲池使用率</span><b>{{ dMd.buffer_pool_used_pct ?? '-' }}%</b></div>
              </template>
            </div>
            <div class="mw-card">
              <div class="mw-head">
                <b>Memcached</b>
                <span v-if="dMc.error" class="badge badge-err">异常</span>
                <span v-else class="badge" :class="dMc.active === 'active' ? 'badge-ok' : 'badge-muted'">{{ dMc.active || '-' }}</span>
              </div>
              <div v-if="dMc.error" class="dim small">{{ dMc.error }}</div>
              <template v-else>
                <div class="kv"><span>版本</span><b>{{ dMc.version || '-' }}</b></div>
                <div class="kv"><span>缓存条目 / 连接数</span><b>{{ dMc.curr_items ?? '-' }} / {{ dMc.curr_connections ?? '-' }}</b></div>
                <div class="kv"><span>命中率</span><b>{{ dMc.hit_rate ?? '-' }}%</b></div>
                <div class="kv"><span>内存使用率</span><b>{{ dMc.usage_pct ?? '-' }}%</b></div>
              </template>
            </div>
            <div class="mw-card">
              <div class="mw-head">
                <b>Open vSwitch</b>
                <span v-if="dOvs.error" class="badge badge-err">异常</span>
                <span v-else class="badge" :class="dOvs.active || (dOvs.bridges || []).length ? 'badge-ok' : 'badge-muted'">{{ dOvs.active ? 'active' : '未启用' }}</span>
              </div>
              <div v-if="dOvs.error" class="dim small">{{ dOvs.error }}</div>
              <template v-else>
                <div class="kv"><span>版本</span><b>{{ dOvs.version || '-' }}</b></div>
                <div class="kv"><span>网桥数量</span><b>{{ (dOvs.bridges || []).length }}</b></div>
                <div v-for="b in (dOvs.bridges || [])" :key="b.name" class="bridge-item">
                  <b class="mono">{{ b.name }}</b>
                  <div class="dim small">端口 {{ (b.ports || []).length }} 个 · 流表 {{ b.flows ?? 0 }} 条</div>
                </div>
                <div v-if="!(dOvs.bridges || []).length" class="dim small">未发现 OVS 网桥</div>
              </template>
            </div>
          </div>
        </template>
      </div>
    </Modal>

    <ConfirmModal v-model="confirmOpen" title="删除物理主机"
      :message="confirmDel ? `确定删除物理主机「${esc(confirmDel.name)}」吗？删除后不再探测该主机。` : ''"
      :action="doDelete" />
  </div>
</template>

<style scoped>
.hero-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.hosts-kpis { grid-template-columns: repeat(5, 1fr); }
.filters { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.filters input[type="search"] { width: 240px; }
.filters select { min-width: 126px; }
.detail-meta { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.detail-sub { margin-top: 8px; word-break: break-all; }
.host-detail h4 { margin: 16px 0 8px; font-size: 13px; }
.detail-gauges { margin: 14px 0 6px; gap: 18px; }
.info-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px 12px; margin-top: 12px; }
.info-grid > div { background: rgba(148, 163, 184, .06); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; min-width: 0; }
.info-grid span { display: block; color: var(--muted); font-size: 11px; margin-bottom: 3px; }
.info-grid b { font-size: 12px; font-weight: 600; word-break: break-all; }
.mw-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.mw-card { background: rgba(148, 163, 184, .05); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; min-width: 0; }
.mw-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.kv { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; padding: 3px 0; }
.kv span { color: var(--muted); flex: none; }
.kv b { font-weight: 500; text-align: right; word-break: break-all; }
.bridge-item { border-top: 1px dashed var(--border); padding-top: 6px; margin-top: 6px; font-size: 12px; }
.hint-box { background: rgba(59, 130, 246, .08); border: 1px solid rgba(59, 130, 246, .25); border-radius: 9px; padding: 9px 12px; font-size: 12px; line-height: 1.7; color: var(--muted); margin-bottom: 12px; }
.hint-box code { color: var(--cyan); }
.check-line { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--muted); cursor: pointer; }
.err { color: #f87171; font-size: 12px; margin-top: 6px; }
.result-chips { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
@media (max-width: 1100px) {
  .hosts-kpis { grid-template-columns: repeat(3, 1fr); }
  .info-grid { grid-template-columns: repeat(2, 1fr); }
  .mw-grid { grid-template-columns: 1fr; }
}
</style>
