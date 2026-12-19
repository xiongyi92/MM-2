<script setup>
import { computed, reactive, ref, watch } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtNum, fmtUptime, badge, progressHtml } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import MiniStat from '../components/MiniStat.vue';
import Badge from '../components/Badge.vue';
import ProgressBar from '../components/ProgressBar.vue';

const tabs = [
  { key: 'rabbitmq', label: 'RabbitMQ' },
  { key: 'memcached', label: 'Memcached' },
  { key: 'ovs', label: 'Open vSwitch' },
  { key: 'services', label: '系统服务' },
];

const tab = ref('rabbitmq');
const data = ref(null);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    data.value = await api('/api/saas/middleware');
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 20000);

const rmq = computed(() => (data.value && data.value.rabbitmq) || {});
const mc = computed(() => (data.value && data.value.memcached) || {});
const ovs = computed(() => (data.value && data.value.ovs) || {});
const svcs = computed(() => (data.value && data.value.services) || []);

/* 通用确认弹窗 */
const showConfirm = ref(false);
const confirmState = reactive({ title: '', message: '', okText: '确认', action: null, danger: true });
function openConfirm(title, message, okText, action, danger = true) {
  Object.assign(confirmState, { title, message, okText, action, danger });
  showConfirm.value = true;
}

/* ==================== RabbitMQ ==================== */
const queueCols = [
  { title: '队列名称', html: q => `<b class="mono">${esc(q.name)}</b>` },
  { title: 'VHost', html: q => `<span class="chip">${esc(q.vhost)}</span>` },
  { title: '消息数', html: q => `<b>${q.messages}</b> <span class="dim small">就绪 ${q.messages_ready} / 未确认 ${q.messages_unacked}</span>` },
  { title: '消费者', html: q => q.consumers },
  { title: '状态', html: q => badge(q.state || '-', q.state === 'running' ? 'ok' : 'muted') },
  { title: '持久化', html: q => (q.durable ? badge('持久化', 'cyan') : badge('临时', 'muted')) },
  {
    title: '操作', cls: 'actions',
    html: q => `<button class="btn-link" data-rmq="peek" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}" title="查看队列中的消息内容">消息</button>`
      + `<button class="btn-link" data-rmq="edit" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}" title="动态调整队列参数">参数</button>`
      + `<button class="btn-link warn" data-rmq="purge" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">清空</button>`
      + `<button class="btn-link danger" data-rmq="delete" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">删除</button>`,
  },
];
const connCols = [
  { title: '连接', html: c => `<span class="mono small">${esc(String(c.name || '').slice(0, 42))}</span>` },
  { title: '用户', html: c => esc(c.user) },
  { title: 'VHost', html: c => `<span class="chip">${esc(c.vhost)}</span>` },
  { title: '状态', html: c => badge(c.state || '-', c.state === 'running' ? 'ok' : 'warn') },
  { title: '通道', html: c => c.channels },
  { title: '对端', html: c => `<span class="mono small">${esc(c.peer || '-')}</span>` },
  { title: '连接时间', html: c => `<span class="muted small nowrap">${esc(c.connected_at || '-')}</span>` },
];

/* ---------- 创建队列 ---------- */
const showQueue = ref(false);
const queueForm = reactive({ name: '', vhost: '/', durable: true, auto_delete: false, x_message_ttl: '', x_max_length: '' });
function openQueue() {
  Object.assign(queueForm, { name: '', vhost: '/', durable: true, auto_delete: false, x_message_ttl: '', x_max_length: '' });
  showQueue.value = true;
}
async function submitQueue() {
  const name = queueForm.name.trim();
  if (!name) throw new Error('请输入队列名称');
  const body = { name, vhost: queueForm.vhost.trim() || '/', durable: !!queueForm.durable, auto_delete: !!queueForm.auto_delete };
  if (String(queueForm.x_message_ttl).trim() !== '') body.x_message_ttl = parseInt(queueForm.x_message_ttl, 10);
  if (String(queueForm.x_max_length).trim() !== '') body.x_max_length = parseInt(queueForm.x_max_length, 10);
  await api('/api/saas/rabbitmq/queues', { method: 'POST', body });
  toast(`队列 ${name} 已创建`, 'ok');
  load();
}

/* ---------- 查看队列消息 ---------- */
const showPeek = ref(false);
const peekState = reactive({ vhost: '/', name: '', count: 10, ackmode: 'ack_requeue_true', loading: false, error: '', data: null });
async function fetchPeek() {
  peekState.loading = true; peekState.error = '';
  try {
    const r = await api(`/api/saas/rabbitmq/queues/${encodeURIComponent(peekState.vhost)}/${encodeURIComponent(peekState.name)}/messages`, {
      method: 'POST', body: { count: peekState.count, ackmode: peekState.ackmode },
    });
    peekState.data = r;
  } catch (e) { peekState.error = e.message || String(e); peekState.data = null; } finally { peekState.loading = false; }
}
function openPeek(vhost, name) {
  Object.assign(peekState, { vhost, name, count: 10, ackmode: 'ack_requeue_true', error: '', data: null });
  showPeek.value = true;
  fetchPeek();
}
function confirmPeek() {
  if (peekState.ackmode === 'ack_requeue_false') {
    openConfirm('消费并移除消息', `当前为 <b>ack_requeue_false</b> 模式：将从队列 <b class="mono">${esc(peekState.name)}</b> 取出最多 <b>${peekState.count}</b> 条消息并从队列中<b>移除</b>，消费者将无法再收到这些消息。确认继续？`, '确认取出', () => {
      showPeek.value = true;   // 确认框关闭后由 Modal 栈恢复展示
      return fetchPeek();
    });
    return;
  }
  fetchPeek();
}
function fmtPayload(m) {
  if (m.payload === undefined || m.payload === null) return '(无内容)';
  if (m.format === 'json' && m.payload_json !== undefined) {
    try { return JSON.stringify(m.payload_json, null, 2); } catch (e) { return String(m.payload); }
  }
  return String(m.payload == null ? '' : m.payload);
}
function payloadText(m) {
  const s = fmtPayload(m);
  return s.length > 4000 ? s.slice(0, 4000) + '\n…（已截断，共 ' + s.length + ' 字符）' : s;
}
function propsSummary(p) {
  if (!p) return '';
  const parts = [];
  if (p.content_type) parts.push('content_type=' + p.content_type);
  if (p.delivery_mode !== undefined && p.delivery_mode !== null) parts.push('delivery_mode=' + p.delivery_mode);
  if (p.correlation_id) parts.push('correlation_id=' + p.correlation_id);
  if (p.timestamp) parts.push('timestamp=' + p.timestamp);
  if (p.headers && Object.keys(p.headers).length) parts.push('headers=' + JSON.stringify(p.headers));
  return parts.join(' · ');
}

/* ---------- 编辑队列参数 ---------- */
const showEdit = ref(false);
const editForm = reactive({ vhost: '/', name: '', durable: true, auto_delete: false, x_message_ttl: '', x_max_length: '' });
function openEdit(q) {
  Object.assign(editForm, { vhost: q.vhost, name: q.name, durable: !!q.durable, auto_delete: !!q.auto_delete, x_message_ttl: '', x_max_length: '' });
  showEdit.value = true;
}
async function submitEdit() {
  const body = { confirm: true, durable: !!editForm.durable, auto_delete: !!editForm.auto_delete };
  if (String(editForm.x_message_ttl).trim() !== '') body.x_message_ttl = parseInt(editForm.x_message_ttl, 10);
  if (String(editForm.x_max_length).trim() !== '') body.x_max_length = parseInt(editForm.x_max_length, 10);
  const vhost = editForm.vhost, name = editForm.name;
  openConfirm('重建队列以应用新参数', `RabbitMQ 不支持原地修改队列属性。将<b>删除队列 <b class="mono">${esc(name)}</b> 并按新参数重建</b>，队列中未消费的消息会丢失，消费者需要重新订阅。确认继续？`, '确认重建', async () => {
    const r = await api(`/api/saas/rabbitmq/queues/${encodeURIComponent(vhost)}/${encodeURIComponent(name)}`, { method: 'PUT', body });
    if (r.changed === false) toast(r.message || '参数未变化，未做调整', 'info');
    else toast(r.message || `队列 ${name} 已按新参数重建`, 'ok');
    load();
  });
  return false; // 不关闭编辑弹窗，由确认框接管
}

/* ==================== Memcached ==================== */
const mcCfg = ref(null);
const mcCfgLoading = ref(false);
const mcCfgErr = ref('');
async function loadMcCfg() {
  mcCfgLoading.value = true; mcCfgErr.value = '';
  try { mcCfg.value = await api('/api/saas/memcached/config'); }
  catch (e) { mcCfgErr.value = e.message || String(e); mcCfg.value = null; } finally { mcCfgLoading.value = false; }
}
const mcKeys = ref([]);
const mcKeysTotal = ref(0);
const mcKeysLimit = ref(200);
const mcKeysLoading = ref(false);
const mcKeysErr = ref('');
async function loadMcKeys() {
  mcKeysLoading.value = true; mcKeysErr.value = '';
  try {
    const r = await api('/api/saas/memcached/keys?limit=' + mcKeysLimit.value);
    mcKeys.value = r.keys || [];
    mcKeysTotal.value = r.total ?? mcKeys.value.length;
  } catch (e) { mcKeysErr.value = e.message || String(e); mcKeys.value = []; } finally { mcKeysLoading.value = false; }
}
const mcKeyCols = [
  { title: 'Key', html: k => `<b class="mono">${esc(k.key)}</b>` },
  { title: '大小', html: k => fmtBytes(k.size) },
  { title: 'Slab', html: k => `<span class="chip mono">${k.cls}</span>` },
  { title: '过期', html: k => (k.exp < 0 ? '<span class="dim">永不过期</span>' : `<span class="small">${esc(k.exp)}</span>`), },
  { title: '最近访问', html: k => `<span class="small muted nowrap">${k.la > 0 ? esc(new Date(k.la * 1000).toLocaleString()) : '-'}</span>` },
  {
    title: '操作', cls: 'actions',
    html: k => `<button class="btn-link" data-mck="get" data-key="${esc(k.key)}">查看</button><button class="btn-link warn" data-mck="edit" data-key="${esc(k.key)}">修改</button><button class="btn-link danger" data-mck="del" data-key="${esc(k.key)}">删除</button>`,
  },
];
const slabCols = [
  { title: 'Class', html: r => `<span class="chip mono">${r.class}</span>` },
  { title: 'Chunk 大小', html: r => fmtBytes(r.chunk_size) },
  { title: '每页 Chunk', html: r => r.chunks_per_page },
  { title: '已分配页', html: r => r.total_pages },
  { title: '总 Chunk', html: r => r.total_chunks },
  { title: '已用 / 空闲', html: r => `<b>${r.used_chunks}</b> <span class="dim">/ ${r.free_chunks}</span>` },
  { title: '已用内存', html: r => fmtBytes(r.mem_requested) },
];
const itemCols = [
  { title: 'Class', html: r => `<span class="chip mono">${r.class}</span>` },
  { title: '条目数', html: r => r.number },
  { title: '最老条目年龄', html: r => r.age ? fmtUptime(r.age) : '-' },
  { title: '被驱逐', html: r => (r.evicted ? `<span class="badge badge-warn">${r.evicted}</span>` : '0') },
];
const settingEntries = computed(() => Object.entries((mcCfg.value && mcCfg.value.settings) || {}));
const SETTING_HINT = { maxbytes: '内存上限', maxconns: '最大连接', tcpport: 'TCP 端口', udpport: 'UDP 端口', num_threads: '工作线程', item_size_max: '单条上限', evictions: '驱逐策略', growth_factor: 'Slab 增长因子', chunk_size: 'Chunk 增长步长', lru_crawler: 'LRU 爬虫', binding_protocol: '绑定协议', verbosity: '日志级别' };

const showGet = ref(false);
const getState = reactive({ loading: false, error: '', data: null });
async function fetchGet(key) {
  getState.loading = true; getState.error = ''; getState.data = null;
  try { getState.data = await api('/api/saas/memcached/get?key=' + encodeURIComponent(key)); }
  catch (e) { getState.error = e.message || String(e); } finally { getState.loading = false; }
}
function openGet(key) { showGet.value = true; fetchGet(key); }

const showSet = ref(false);
const setForm = reactive({ key: '', value: '', exptime: 0, editing: false });
function openSet(key, value) {
  const k = key || '';
  Object.assign(setForm, { key: k, value: value || '', exptime: 0, editing: !!key });
  showSet.value = true;
}
async function submitSet() {
  const key = setForm.key.trim();
  if (!key) throw new Error('请输入 key');
  if (/\s/.test(key)) throw new Error('key 不能包含空格');
  const r = await api('/api/saas/memcached/set', { method: 'POST', body: { key, value: setForm.value, exptime: parseInt(setForm.exptime, 10) || 0 } });
  toast(`已写入 ${r.key}（${r.size} 字节，过期 ${r.exptime} 秒）`, 'ok');
  loadMcKeys(); loadMcCfg(); load();
}
async function editKey(key) {
  // 读取当前值后放入编辑弹窗
  try {
    const d = await api('/api/saas/memcached/get?key=' + encodeURIComponent(key));
    openSet(key, d.found ? d.value : '');
    if (!d.found) toast('该 key 已过期或不存在，将作为新增写入', 'info');
  } catch (e) { toast(e.message, 'err'); }
}
function delKey(key) {
  openConfirm('删除 Memcached 键', `确认从 Memcached 删除 key <b class="mono">${esc(key)}</b>？`, '确认删除', async () => {
    const r = await api('/api/saas/memcached/delete', { method: 'POST', body: { key } });
    toast(r.ok ? `已删除 ${key}` : `未找到 ${key}（可能已过期）`, r.ok ? 'ok' : 'info');
    loadMcKeys(); loadMcCfg(); load();
  });
}
function fmtMcValue(d) {
  if (!d) return '';
  if (d.format === 'json') { try { return JSON.stringify(JSON.parse(d.value), null, 2); } catch (e) { return d.value; } }
  return String(d.value == null ? '' : d.value);
}
function flushMemcached() {
  openConfirm('清空 Memcached', '确认执行 <b>flush_all</b>？所有缓存数据将立即失效，业务可能出现短暂回源压力。', '确认清空', async () => {
    await api('/api/saas/memcached/flush', { method: 'POST', body: {} });
    toast('Memcached 已清空', 'ok');
    load(); loadMcKeys(); loadMcCfg();
  });
}

/* ==================== Open vSwitch ==================== */
const showFlows = ref(false);
const flowsState = reactive({ bridge: '', loading: false, error: '', data: null });
const flowCols = [
  { title: 'Table', html: f => `<span class="chip mono">${f.table}</span>` },
  { title: '优先级', html: f => f.priority },
  { title: '匹配条件 (match)', html: f => `<span class="mono" style="font-size:11.5px">${esc(f.match || '*')}</span>` },
  { title: '动作 (actions)', html: f => `<span class="mono" style="font-size:11.5px">${esc(f.actions)}</span>` },
  { title: '包 / 字节', html: f => `${fmtNum(f.packets)} <span class="dim">/ ${fmtBytes(f.bytes)}</span>` },
  { title: '存活时间', html: f => `<span class="small muted nowrap">${fmtUptime(f.duration)}</span>` },
  { title: '操作', cls: 'actions', html: f => `<button class="btn-link danger" data-fdel="1" data-match="${esc(f.match || '')}" data-priority="${f.priority}" data-table="${f.table}">删除</button>` },
];
async function loadFlows(bridge) {
  flowsState.bridge = bridge; flowsState.loading = true; flowsState.error = '';
  try { flowsState.data = await api('/api/saas/ovs/flows?bridge=' + encodeURIComponent(bridge)); }
  catch (e) { flowsState.error = e.message || String(e); flowsState.data = null; } finally { flowsState.loading = false; }
}
function openFlows(bridge) {
  flowsState.data = null;
  showFlows.value = true;
  loadFlows(bridge);
}
function onFlowsClick(e) {
  const btn = e.target.closest('[data-fdel]');
  if (!btn) return;
  const match = btn.dataset.match || '';
  const priority = parseInt(btn.dataset.priority, 10);
  const table = parseInt(btn.dataset.table, 10);
  openConfirm('删除 OVS 流表', `确认从网桥 <b>${esc(flowsState.bridge)}</b> 删除流表项？<br><span class="mono small">table=${table}, priority=${priority}${match ? ', ' + esc(match) : ''}</span><br><span class="muted small">将匹配并删除所有满足该条件的流表项，可能影响网络转发。</span>`, '确认删除', async () => {
    const r = await api('/api/saas/ovs/flows/delete', { method: 'POST', body: { bridge: flowsState.bridge, match, priority, table } });
    toast(`已删除流表：${r.spec || ''}`, 'ok');
    loadFlows(flowsState.bridge); load();
  });
}
const showAddFlow = ref(false);
const flowForm = reactive({ bridge: '', match: '', actions: 'normal', priority: 100, table: 0 });
function openAddFlow(bridge) {
  Object.assign(flowForm, { bridge: bridge || ((ovs.value.bridges || [])[0] || {}).name || '', match: '', actions: 'normal', priority: 100, table: 0 });
  showAddFlow.value = true;
}
async function submitFlow() {
  if (!flowForm.bridge) throw new Error('请选择网桥');
  if (!String(flowForm.actions).trim()) throw new Error('actions 不能为空');
  const r = await api('/api/saas/ovs/flows', { method: 'POST', body: { bridge: flowForm.bridge, match: flowForm.match.trim(), actions: flowForm.actions.trim(), priority: parseInt(flowForm.priority, 10) || 0, table: parseInt(flowForm.table, 10) || 0 } });
  toast(`已添加流表：${r.flow}`, 'ok');
  load();
  if (showFlows.value && flowsState.bridge === flowForm.bridge) loadFlows(flowForm.bridge);
}

/* ==================== 系统服务 ==================== */
const svcCols = [
  { title: '服务', html: s => `<b class="mono">${esc(s.name)}</b>` },
  { title: '说明', html: s => `<span class="small muted">${esc(s.desc || '')}</span>` },
  { title: '状态', html: s => (s.state === 'active' ? badge('active', 'ok') : badge(s.active || 'inactive', 'err')) },
  { title: 'PID', html: s => `<span class="mono small">${s.pid || '-'}</span>` },
  { title: '启动时间', html: s => `<span class="small muted nowrap">${esc((s.since || '').slice(0, 19))}</span>` },
  { title: '操作', cls: 'actions', html: s => `<button class="btn-link warn" data-svc="${esc(s.name)}" data-svcd="${esc(s.desc || '')}">重启</button>` },
];

function onBodyClick(e) {
  const qbtn = e.target.closest('[data-rmq]');
  if (qbtn) {
    const { rmq: op, vhost, name } = qbtn.dataset;
    const base = `/api/saas/rabbitmq/queues/${encodeURIComponent(vhost)}/${encodeURIComponent(name)}`;
    if (op === 'peek') { openPeek(vhost, name); return; }
    if (op === 'edit') {
      const q = (rmq.value.queues || []).find(x => x.name === name && x.vhost === vhost);
      if (q) openEdit(q);
      return;
    }
    if (op === 'purge') {
      openConfirm('清空队列', `确认清空队列 <b>${esc(name)}</b> 中的所有消息？`, '确认清空', async () => {
        await api(base + '/purge', { method: 'POST', body: {} });
        toast(`已清空队列 ${name}`, 'ok');
        load();
      });
    } else if (op === 'delete') {
      openConfirm('删除队列', `确认删除队列 <b>${esc(name)}</b>？`, '确认删除', async () => {
        await api(base, { method: 'DELETE' });
        toast(`已删除队列 ${name}`, 'ok');
        load();
      });
    }
    return;
  }
  const mck = e.target.closest('[data-mck]');
  if (mck) {
    const key = mck.dataset.key;
    if (mck.dataset.mck === 'get') openGet(key);
    else if (mck.dataset.mck === 'del') delKey(key);
    else editKey(key);
    return;
  }
  const sbtn = e.target.closest('[data-svc]');
  if (sbtn) {
    const name = sbtn.dataset.svc;
    openConfirm('重启系统服务', `确认重启服务 <b class="mono">${esc(name)}</b>（${esc(sbtn.dataset.svcd)}）？<br><span class="muted small">重启期间该服务短暂不可用，OpenStack / 监控相关服务可能受影响。</span>`, '确认重启', async () => {
      const r = await api('/api/saas/services/restart', { method: 'POST', body: { name } });
      toast(r.active === 'active' ? `${name} 重启成功（耗时 ${r.duration}s）` : `${name} 重启后状态：${r.active}`, r.active === 'active' ? 'ok' : 'warn');
      load();
    });
  }
}

/* 切换 Tab 时按需加载扩展数据 */
watch(tab, (k, old) => {
  if (k === 'memcached' && old === 'memcached') return;
  if (k === 'memcached') { loadMcCfg(); loadMcKeys(); }
});
</script>

<template>
  <div class="tabs">
    <div v-for="t in tabs" :key="t.key" class="tab" :class="{ active: tab === t.key }" :data-mtab="t.key" @click="tab = t.key">{{ t.label }}</div>
  </div>

  <div v-if="loading" class="loading"><span class="spinner"></span>加载中间件信息...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else-if="data">
    <!-- RabbitMQ -->
    <template v-if="tab === 'rabbitmq'">
      <div v-if="rmq.error" class="banner banner-err">RabbitMQ 管理接口不可用：{{ rmq.error }}</div>
      <template v-else>
        <div class="grid grid-4" style="margin-bottom:16px">
          <MiniStat label="RabbitMQ 版本">
            <template #value>{{ rmq.version || '-' }}</template>
            <template #sub>Erlang {{ rmq.erlang || '' }} · 运行 {{ fmtUptime((rmq.uptime || 0) / 1000) }}</template>
          </MiniStat>
          <MiniStat label="队列 / 消费者">
            <template #value>{{ (rmq.object_totals || {}).queues ?? 0 }}<small> 队列</small></template>
            <template #sub>消费者 <b>{{ (rmq.object_totals || {}).consumers ?? 0 }}</b> · 通道 <b>{{ (rmq.object_totals || {}).channels ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="连接 / 交换机">
            <template #value>{{ (rmq.object_totals || {}).connections ?? 0 }}<small> 连接</small></template>
            <template #sub>交换机 <b>{{ (rmq.object_totals || {}).exchanges ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="消息总数">
            <template #value>{{ (rmq.queue_totals || {}).messages ?? 0 }}</template>
            <template #sub>就绪 <b>{{ (rmq.queue_totals || {}).messages_ready ?? 0 }}</b> · 未确认 <b>{{ (rmq.queue_totals || {}).messages_unacknowledged ?? 0 }}</b></template>
          </MiniStat>
        </div>

        <div class="card" style="margin-bottom:16px">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>队列</div>
            <button class="btn btn-primary btn-sm" @click="openQueue">＋ 创建队列</button>
          </div>
          <div class="card-body no-pad" @click="onBodyClick">
            <DataTable :columns="queueCols" :rows="rmq.queues || []" empty="暂无队列" />
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>连接</div>
            <span class="card-hint">{{ (rmq.connections || []).length }} 个活动连接</span>
          </div>
          <div class="card-body no-pad">
            <DataTable :columns="connCols" :rows="rmq.connections || []" empty="暂无连接" />
          </div>
        </div>
      </template>
    </template>

    <!-- Memcached -->
    <template v-else-if="tab === 'memcached'">
      <div v-if="mc.error" class="banner banner-err">Memcached 信息不可用：{{ mc.error }}</div>
      <template v-else>
        <div class="grid grid-4" style="margin-bottom:16px">
          <MiniStat label="Memcached">
            <template #value><Badge :text="mc.active === 'active' ? '运行中' : '异常'" :kind="mc.active === 'active' ? 'ok' : 'err'" /></template>
            <template #sub>版本 {{ mc.version || '-' }} · 运行 {{ fmtUptime(mc.uptime) }}</template>
          </MiniStat>
          <MiniStat label="缓存对象">
            <template #value>{{ mc.curr_items ?? 0 }}<small> 项</small></template>
            <template #sub>累计写入 <b>{{ fmtNum(mc.total_items) }}</b> · 驱逐 <b>{{ mc.evictions ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="当前连接">
            <template #value>{{ mc.curr_connections ?? 0 }}</template>
            <template #sub>累计连接 <b>{{ fmtNum(mc.total_connections) }}</b> · 线程 <b>{{ mc.threads ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="命中率">
            <template #value>{{ mc.hit_rate ?? 0 }}<small>%</small></template>
            <template #sub>get <b>{{ fmtNum(mc.cmd_get) }}</b> · set <b>{{ fmtNum(mc.cmd_set) }}</b></template>
          </MiniStat>
        </div>
        <div class="grid grid-2">
          <div class="card">
            <div class="card-head">
              <div class="card-title"><span class="bar"></span>内存使用</div>
              <span class="card-hint">{{ fmtBytes(mc.bytes) }} / {{ fmtBytes(mc.limit_maxbytes) }}</span>
            </div>
            <div class="card-body">
              <ProgressBar :value="mc.usage_pct" />
              <div class="kpi-sub" style="margin-top:8px">
                使用率 <b>{{ mc.usage_pct ?? 0 }}%</b> · 命中 <b>{{ fmtNum(mc.get_hits) }}</b> 次 · 未命中 <b>{{ fmtNum(mc.get_misses) }}</b> 次
              </div>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><div class="card-title"><span class="bar"></span>操作</div></div>
            <div class="card-body">
              <div class="flex flex-wrap" style="gap:10px">
                <button class="btn btn-primary btn-sm" id="btn-mc-set" @click="openSet('', '')">＋ 写入缓存</button>
                <button class="btn btn-danger btn-sm" @click="flushMemcached">清空全部缓存</button>
                <span class="muted small">flush_all 会立即使所有缓存失效，请确认业务可接受。</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 键管理 -->
        <section class="card" style="margin-top:16px">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>键管理（KV 查看 / 写入 / 删除）</div>
            <div class="flex">
              <span class="card-hint">共 {{ mcKeysTotal }} 个 key，显示前 {{ mcKeys.length }} 个</span>
              <select v-model.number="mcKeysLimit" @change="loadMcKeys" style="height:28px;font-size:12px">
                <option :value="100">100</option><option :value="200">200</option><option :value="500">500</option><option :value="1000">1000</option>
              </select>
              <button class="btn btn-sm" :disabled="mcKeysLoading" @click="loadMcKeys">{{ mcKeysLoading ? '加载中...' : '↻ 刷新' }}</button>
            </div>
          </div>
          <div class="card-body no-pad" @click="onBodyClick">
            <div v-if="mcKeysErr" class="banner banner-err" style="margin:10px 14px">{{ mcKeysErr }}</div>
            <DataTable v-else :columns="mcKeyCols" :rows="mcKeys" empty="当前没有缓存键（可通过「写入缓存」或业务访问产生）" />
          </div>
        </section>

        <!-- 配置与 Slab -->
        <section class="card" style="margin-top:16px">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>Memcached 配置与内存分配（stats settings / slabs / items）</div>
            <button class="btn btn-sm" :disabled="mcCfgLoading" @click="loadMcCfg">{{ mcCfgLoading ? '加载中...' : '↻ 刷新' }}</button>
          </div>
          <div class="card-body">
            <div v-if="mcCfgErr" class="banner banner-err">{{ mcCfgErr }}</div>
            <div v-else-if="!mcCfg && mcCfgLoading" class="loading" style="padding:20px 0"><span class="spinner"></span>加载配置...</div>
            <template v-else-if="mcCfg">
              <div class="sec-title" style="margin-top:0">运行参数（stats settings）</div>
              <div class="flex flex-wrap" style="gap:6px 10px;margin-bottom:6px">
                <span v-for="[k, v] in settingEntries" :key="k" class="chip" :title="SETTING_HINT[k] || k"><span class="dim">{{ k }}</span> = <b class="mono">{{ v }}</b></span>
              </div>
              <div class="sec-title">Slab 分配（stats slabs）</div>
              <div class="table-wrap" style="border:1px solid var(--border);border-radius:9px;overflow:auto;max-height:300px;margin-bottom:6px">
                <DataTable :columns="slabCols" :rows="mcCfg.slabs || []" empty="当前未分配任何 slab（无缓存数据）" />
              </div>
              <div class="sec-title">按 Class 统计（stats items）</div>
              <div class="table-wrap" style="border:1px solid var(--border);border-radius:9px;overflow:auto">
                <DataTable :columns="itemCols" :rows="mcCfg.items || []" empty="暂无条目统计" />
              </div>
            </template>
          </div>
        </section>
      </template>
    </template>

    <!-- Open vSwitch -->
    <template v-else-if="tab === 'ovs'">
      <div v-if="ovs.error" class="banner banner-err">OVS 信息不可用：{{ ovs.error }}</div>
      <template v-else>
        <div class="toolbar">
          <span class="muted small">Open vSwitch {{ ovs.version || '' }} · {{ (ovs.bridges || []).length }} 个网桥 · 可查看 / 添加 / 删除 OpenFlow13 流表</span>
          <span class="spacer"></span>
          <button class="btn btn-primary btn-sm" id="btn-ovs-add" @click="openAddFlow('')">＋ 添加流表</button>
        </div>
        <div class="card" style="margin-bottom:16px">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>Open vSwitch 网桥</div>
            <span class="card-hint">{{ (ovs.bridges || []).length }} 个网桥</span>
          </div>
          <div class="card-body">
            <div class="grid grid-2" style="margin-bottom:0">
              <div class="card" style="box-shadow:none" v-for="b in (ovs.bridges || [])" :key="b.name">
                <div class="card-body">
                  <div class="flex" style="justify-content:space-between">
                    <b>{{ b.name }}</b>
                    <div class="flex">
                      <Badge :text="b.flows + ' 条流表'" kind="info" />
                      <button class="btn btn-sm" :data-ovs-flows="b.name" @click="openFlows(b.name)">查看流表</button>
                      <button class="btn btn-sm" :data-ovs-add="b.name" @click="openAddFlow(b.name)">添加流表</button>
                    </div>
                  </div>
                  <div class="sec-title">端口（{{ b.ports.length }}）</div>
                  <div>
                    <span class="chip mono" v-for="p in b.ports" :key="p">{{ p }}</span>
                    <span v-if="!b.ports.length" class="dim">无</span>
                  </div>
                </div>
              </div>
              <div v-if="!(ovs.bridges || []).length" class="empty">未发现网桥</div>
            </div>
          </div>
        </div>
      </template>
    </template>

    <!-- 系统服务 -->
    <template v-else>
      <div v-if="data.services_error" class="banner banner-err">服务信息不可用：{{ data.services_error }}</div>
      <div v-else class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>主机系统服务</div>
          <span class="card-hint">{{ svcs.filter(s => s.state === 'active').length }} / {{ svcs.length }} 运行中</span>
        </div>
        <div class="card-body no-pad" @click="onBodyClick">
          <DataTable :columns="svcCols" :rows="svcs" empty="暂无服务信息" />
        </div>
      </div>
    </template>
  </template>

  <!-- ==================== 弹窗 ==================== -->
  <!-- 创建队列 -->
  <Modal v-model="showQueue" title="创建 RabbitMQ 队列" width="480px" ok-text="创建" :action="submitQueue">
    <label class="field"><span>队列名称</span><input v-model="queueForm.name" type="text" placeholder="如 task.queue"></label>
    <label class="field"><span>VHost</span><input v-model="queueForm.vhost" type="text"></label>
    <div class="form-grid">
      <label class="field"><span><input v-model="queueForm.durable" type="checkbox" style="width:auto;height:auto"> 持久化（durable）</span></label>
      <label class="field"><span><input v-model="queueForm.auto_delete" type="checkbox" style="width:auto;height:auto"> 自动删除（auto_delete）</span></label>
      <label class="field"><span>x-message-ttl（毫秒，可选）</span><input v-model="queueForm.x_message_ttl" type="number" min="0" placeholder="消息过期时间，如 60000"></label>
      <label class="field"><span>x-max-length（条数，可选）</span><input v-model="queueForm.x_max_length" type="number" min="0" placeholder="队列最大消息数，如 10000"></label>
    </div>
  </Modal>

  <!-- 查看队列消息 -->
  <Modal v-model="showPeek" :title="`队列消息 · ${peekState.name}`" width="820px" hide-ok cancel-text="关闭">
    <div class="toolbar" style="margin-bottom:10px">
      <span class="chip">vhost: {{ peekState.vhost }}</span>
      <label>条数</label>
      <select v-model.number="peekState.count" @change="fetchPeek" style="width:80px">
        <option :value="1">1</option><option :value="5">5</option><option :value="10">10</option><option :value="20">20</option><option :value="50">50</option>
      </select>
      <label>取出模式</label>
      <select v-model="peekState.ackmode" id="peek-ackmode" @change="confirmPeek">
        <option value="ack_requeue_true">ack_requeue_true（仅查看，消息放回队列）</option>
        <option value="ack_requeue_false">ack_requeue_false（取出并移除消息）</option>
      </select>
      <span class="spacer"></span>
      <button class="btn btn-sm" :disabled="peekState.loading" @click="fetchPeek">↻ 刷新</button>
    </div>
    <div v-if="peekState.ackmode === 'ack_requeue_false'" class="banner banner-warn" style="margin-bottom:10px">⚠ 当前为取出并移除模式：查看后这些消息将从队列中删除，消费者不会再收到。</div>
    <div v-if="peekState.loading" class="loading" style="padding:40px 0"><span class="spinner"></span>读取队列消息...</div>
    <div v-else-if="peekState.error" class="banner banner-err">读取失败：{{ peekState.error }}</div>
    <template v-else-if="peekState.data">
      <div class="muted small" style="margin-bottom:10px">本次返回 <b>{{ peekState.data.count }}</b> 条消息（模式 {{ peekState.data.ackmode }}）</div>
      <div v-if="!peekState.data.messages.length" class="empty"><span class="empty-ico">✉</span>队列中没有消息</div>
      <div v-for="(m, i) in peekState.data.messages" :key="i" class="msg-card" :data-msg="i">
        <div class="msg-head">
          <b>#{{ i + 1 }}</b>
          <span class="badge" :class="m.format === 'json' ? 'badge-info' : 'badge-muted'">{{ m.format || 'text' }}</span>
          <span class="chip">{{ fmtBytes(m.payload_bytes) }}</span>
          <span class="chip mono" v-if="m.exchange">exchange: {{ m.exchange }}</span>
          <span class="chip" v-if="m.routing_key">routing_key: {{ m.routing_key }}</span>
          <span class="badge badge-warn" v-if="m.redelivered">redelivered</span>
          <span class="dim small" style="margin-left:auto">队列剩余 {{ m.message_count }}</span>
        </div>
        <div class="msg-meta">
          <span v-if="propsSummary(m.properties)">{{ propsSummary(m.properties) }}</span>
          <span v-else>无消息属性</span>
        </div>
        <pre class="code-block msg-payload" style="max-height:260px;margin:0">{{ payloadText(m) }}</pre>
      </div>
    </template>
  </Modal>

  <!-- 编辑队列参数 -->
  <Modal v-model="showEdit" :title="`队列参数 · ${editForm.name}`" width="500px" ok-text="应用参数" :action="submitEdit">
    <div class="banner banner-warn" style="margin-bottom:12px">RabbitMQ 不支持原地修改队列属性：应用新参数时将<b>删除并重建队列</b>，队列内未消费消息会丢失。</div>
    <div class="form-grid">
      <label class="field full"><span>VHost / 队列</span><input type="text" :value="editForm.vhost + ' / ' + editForm.name" disabled></label>
      <label class="field"><span><input v-model="editForm.durable" type="checkbox" style="width:auto;height:14px"> 持久化（durable）</span></label>
      <label class="field"><span><input v-model="editForm.auto_delete" type="checkbox" style="width:auto;height:14px"> 自动删除（auto_delete）</span></label>
      <label class="field"><span>x-message-ttl（毫秒，留空保持不变）</span><input v-model="editForm.x_message_ttl" type="number" min="0" placeholder="如 60000"></label>
      <label class="field"><span>x-max-length（条数，留空保持不变）</span><input v-model="editForm.x_max_length" type="number" min="0" placeholder="如 10000"></label>
    </div>
  </Modal>

  <!-- Memcached 查看 -->
  <Modal v-model="showGet" :title="`缓存值 · ${getState.data?.key || ''}`" width="720px" hide-ok cancel-text="关闭">
    <div v-if="getState.loading" class="loading" style="padding:40px 0"><span class="spinner"></span>读取缓存...</div>
    <div v-else-if="getState.error" class="banner banner-err">读取失败：{{ getState.error }}</div>
    <template v-else-if="getState.data">
      <template v-if="getState.data.found">
        <div class="result-meta">
          <span class="badge" :class="getState.data.format === 'json' ? 'badge-info' : 'badge-muted'">{{ getState.data.format }}</span>
          <span>大小 <b>{{ fmtBytes(getState.data.size) }}</b></span>
          <span>flags <b>{{ getState.data.flags }}</b></span>
          <span>CAS <b class="mono">{{ getState.data.cas }}</b></span>
          <span v-if="getState.data.exp !== undefined && getState.data.exp !== null">过期 <b>{{ getState.data.exp }}</b></span>
        </div>
        <pre class="code-block" style="max-height:460px;margin:0" id="mc-get-value">{{ fmtMcValue(getState.data) }}</pre>
        <div class="flex" style="margin-top:10px;justify-content:flex-end">
          <button class="btn btn-sm" @click="openSet(getState.data.key, getState.data.value)">修改此值</button>
        </div>
      </template>
      <div v-else class="empty"><span class="empty-ico">∅</span>key <b class="mono">{{ getState.data.key }}</b> 不存在或已过期</div>
    </template>
  </Modal>

  <!-- Memcached 写入/修改 -->
  <Modal v-model="showSet" :title="setForm.editing ? `修改缓存 · ${setForm.key}` : '写入缓存'" width="600px" ok-text="写入" :action="submitSet">
    <label class="field"><span>Key（不含空格，最长 240 字节）</span><input v-model="setForm.key" type="text" :disabled="setForm.editing" placeholder="如 session:user:1001"></label>
    <label class="field"><span>Value（文本或 JSON）</span><textarea id="mc-set-value" v-model="setForm.value" rows="8" class="mono" placeholder='例如 {"name":"demo","count":1} 或纯文本'></textarea></label>
    <label class="field"><span>过期时间 exptime（秒，0 表示永不过期）</span><input v-model="setForm.exptime" type="number" min="0"></label>
    <div class="muted small">写入时间与大小会记录到审计日志；值最大 8MB。</div>
  </Modal>

  <!-- OVS 流表 -->
  <Modal v-model="showFlows" :title="`流表 · ${flowsState.bridge}`" width="1000px" hide-ok cancel-text="关闭">
    <div class="toolbar" style="margin-bottom:10px">
      <span class="muted small">OpenFlow13 流表（ovs-ofctl dump-flows {{ flowsState.bridge }}）</span>
      <span class="spacer"></span>
      <button class="btn btn-sm" :disabled="flowsState.loading" @click="loadFlows(flowsState.bridge)">↻ 刷新</button>
      <button class="btn btn-sm btn-primary" @click="openAddFlow(flowsState.bridge)">＋ 添加流表</button>
    </div>
    <div v-if="flowsState.loading" class="loading" style="padding:40px 0"><span class="spinner"></span>读取流表...</div>
    <div v-else-if="flowsState.error" class="banner banner-err">读取失败：{{ flowsState.error }}</div>
    <template v-else-if="flowsState.data">
      <div class="muted small" style="margin-bottom:8px">共 <b>{{ flowsState.data.count }}</b> 条流表项</div>
      <div class="table-wrap" style="border:1px solid var(--border);border-radius:9px;max-height:520px;overflow:auto" @click="onFlowsClick">
        <DataTable :columns="flowCols" :rows="flowsState.data.flows || []" empty="该网桥暂无流表项" />
      </div>
    </template>
  </Modal>

  <!-- OVS 添加流表 -->
  <Modal v-model="showAddFlow" title="添加 OVS 流表" width="560px" ok-text="添加" :action="submitFlow">
    <div class="form-grid">
      <label class="field"><span>网桥</span>
        <select id="flow-bridge" v-model="flowForm.bridge">
          <option v-for="b in (ovs.bridges || [])" :key="b.name" :value="b.name">{{ b.name }}</option>
        </select>
      </label>
      <label class="field"><span>Table（0~254）</span><input v-model="flowForm.table" type="number" min="0" max="254"></label>
      <label class="field full"><span>Match（匹配条件，留空匹配所有）</span><input id="flow-match" v-model="flowForm.match" type="text" class="mono" placeholder="如 in_port=2,dl_type=0x0800,nw_proto=6,nw_dst=192.168.43.5"></label>
      <label class="field full"><span>Actions（动作）</span><input id="flow-actions" v-model="flowForm.actions" type="text" class="mono" placeholder="如 normal / drop / output:1 / resubmit(,2)"></label>
      <label class="field"><span>Priority（优先级 0~65535）</span><input id="flow-priority" v-model="flowForm.priority" type="number" min="0" max="65535"></label>
    </div>
    <div class="muted small">将执行 <code>ovs-ofctl -O OpenFlow13 add-flow &lt;bridge&gt; table=…,priority=…,&lt;match&gt;,actions=&lt;actions&gt;</code>。添加会影响真实网络转发，请谨慎操作。</div>
  </Modal>

  <ConfirmModal v-model="showConfirm" :title="confirmState.title" :message="confirmState.message" :ok-text="confirmState.okText" :action="confirmState.action" :danger="confirmState.danger" />
</template>
