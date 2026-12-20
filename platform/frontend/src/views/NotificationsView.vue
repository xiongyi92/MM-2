<script setup>
import { onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const catalog = ref({ channel_types: [], events: [], severities: [] });
const stats = ref({ channels: 0, enabled_channels: 0, rules: 0, sent: 0, failed: 0 });
const channels = ref([]);
const rules = ref([]);
const history = ref([]);
const loading = ref(true);
const tab = ref('channels');

async function load() {
  loading.value = true;
  try {
    const [c, s, ch, r, h] = await Promise.all([
      api('/api/notifications/catalog'), api('/api/notifications/stats'),
      api('/api/notifications/channels'), api('/api/notifications/rules'), api('/api/notifications/history'),
    ]);
    catalog.value = c; stats.value = s; channels.value = ch; rules.value = r; history.value = h;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

/* ---------- 渠道 ---------- */
const chModal = ref(false);
const chEditing = ref(null);
const chForm = ref({ name: '', type: 'webhook', enabled: true, config: {} });
function chFields() {
  const t = catalog.value.channel_types.find(x => x.value === chForm.value.type);
  return t ? t.fields : [];
}
function openChannel(c) {
  chEditing.value = c ? c.id : null;
  chForm.value = c ? { name: c.name, type: c.type, enabled: c.enabled, config: Object.assign({}, c.config) } : { name: '', type: 'webhook', enabled: true, config: {} };
  chModal.value = true;
}
async function saveChannel() {
  if (!chForm.value.name.trim()) { toast('请填写渠道名称', 'err'); return false; }
  if (chEditing.value) await api(`/api/notifications/channels/${chEditing.value}`, { method: 'PUT', body: chForm.value });
  else await api('/api/notifications/channels', { method: 'POST', body: chForm.value });
  toast('已保存', 'ok'); await load();
}
async function testChannel(c) {
  try { const r = await api(`/api/notifications/channels/${c.id}/test`, { method: 'POST', body: {} }); toast(r.ok ? '测试成功：' + r.detail : '测试失败：' + r.detail, r.ok ? 'ok' : 'err'); await load(); }
  catch (e) { toast(e.message || String(e), 'err'); }
}

/* ---------- 规则 ---------- */
const ruleModal = ref(false);
const ruleEditing = ref(null);
const ruleForm = ref({ name: '', event: 'alert.firing', severity: '', channel_ids: [], enabled: true });
function openRule(r) {
  ruleEditing.value = r ? r.id : null;
  ruleForm.value = r ? { name: r.name, event: r.event, severity: r.severity || '', channel_ids: [...r.channel_ids], enabled: r.enabled } : { name: '', event: 'alert.firing', severity: '', channel_ids: [], enabled: true };
  ruleModal.value = true;
}
async function saveRule() {
  if (!ruleForm.value.name.trim()) { toast('请填写规则名称', 'err'); return false; }
  if (!ruleForm.value.channel_ids.length) { toast('请至少选择一个通知渠道', 'err'); return false; }
  if (ruleEditing.value) await api(`/api/notifications/rules/${ruleEditing.value}`, { method: 'PUT', body: ruleForm.value });
  else await api('/api/notifications/rules', { method: 'POST', body: ruleForm.value });
  toast('已保存', 'ok'); await load();
}
function toggleChannel(id) {
  const i = ruleForm.value.channel_ids.indexOf(id);
  if (i >= 0) ruleForm.value.channel_ids.splice(i, 1); else ruleForm.value.channel_ids.push(id);
}

/* ---------- 删除 ---------- */
const confirm = ref({ show: false, type: '', obj: null });
function askDelete(type, obj) { confirm.value = { show: true, type, obj }; }
async function doDelete() {
  const { type, obj } = confirm.value;
  try { await api(`/api/notifications/${type === 'ch' ? 'channels' : 'rules'}/${obj.id}`, { method: 'DELETE' }); toast('已删除', 'ok'); await load(); }
  catch (e) { toast(e.message || String(e), 'err'); return false; }
}

const chCols = [
  { title: '渠道', html: c => `<b>${esc(c.name)}</b>` },
  { title: '类型', html: c => `<span class="badge badge-info">${esc(c.type)}</span>` },
  { title: '配置', html: c => `<span class="muted small mono">${esc(c.type === 'webhook' ? (c.config.url || '-') : (c.config.smtp_host || '-'))}</span>` },
  { title: '状态', html: c => `<span class="badge badge-${c.enabled ? 'ok' : 'muted'}">${c.enabled ? '启用' : '停用'}</span>` },
  { title: '操作', html: c => `<button class="btn btn-ghost btn-xs" data-act="test" data-id="${c.id}">测试</button> <button class="btn btn-ghost btn-xs" data-act="edit" data-id="${c.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="del" data-id="${c.id}">删除</button>` },
];
const ruleCols = [
  { title: '规则', html: r => `<b>${esc(r.name)}</b>` },
  { title: '事件', html: r => `<span class="mono small">${esc(r.event)}</span>` },
  { title: '级别', html: r => r.severity ? `<span class="badge badge-${r.severity === 'critical' ? 'err' : 'warn'}">${esc(r.severity)}</span>` : '<span class="muted">全部</span>' },
  { title: '渠道', html: r => (r.channel_names || []).map(n => `<span class="badge badge-info">${esc(n)}</span>`).join(' ') },
  { title: '状态', html: r => `<span class="badge badge-${r.enabled ? 'ok' : 'muted'}">${r.enabled ? '启用' : '停用'}</span>` },
  { title: '操作', html: r => `<button class="btn btn-ghost btn-xs" data-act="edit" data-id="${r.id}">编辑</button> <button class="btn btn-ghost btn-xs" data-act="del" data-id="${r.id}">删除</button>` },
];
const histCols = [
  { title: '时间', html: h => `<span class="muted small nowrap">${esc(h.sent_at)}</span>` },
  { title: '渠道', html: h => esc(h.channel_name) },
  { title: '事件', html: h => `<span class="mono small">${esc(h.event)}</span>` },
  { title: '主题', html: h => `<b>${esc(h.subject)}</b>` },
  { title: '结果', html: h => `<span class="badge badge-${h.status === 'ok' ? 'ok' : 'err'}">${h.status === 'ok' ? '成功' : '失败'}</span>` },
  { title: '详情', html: h => `<span class="muted small">${esc((h.content || h.error || '').slice(0, 100))}</span>` },
];
function onChClick(e) {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const c = channels.value.find(x => x.id === Number(b.dataset.id));
  if (b.dataset.act === 'test') testChannel(c); else if (b.dataset.act === 'edit') openChannel(c); else askDelete('ch', c);
}
function onRuleClick(e) {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const r = rules.value.find(x => x.id === Number(b.dataset.id));
  if (b.dataset.act === 'edit') openRule(r); else askDelete('rule', r);
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <template v-else>
    <div class="grid grid-5" style="margin-bottom:16px">
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">通知渠道</span><span class="kpi-ico">⇪</span></div><div class="kpi-value">{{ stats.channels }}</div><div class="kpi-sub">启用 {{ stats.enabled_channels }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">通知规则</span><span class="kpi-ico">⚙</span></div><div class="kpi-value">{{ stats.rules }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">已发送</span><span class="kpi-ico">✉</span></div><div class="kpi-value">{{ stats.sent }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">发送失败</span><span class="kpi-ico">⚠</span></div><div class="kpi-value" :style="{color: stats.failed ? '#f87171' : ''}">{{ stats.failed }}</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="tabs-inline">
          <button class="tab-btn" :class="{ on: tab === 'channels' }" @click="tab = 'channels'">通知渠道 ({{ channels.length }})</button>
          <button class="tab-btn" :class="{ on: tab === 'rules' }" @click="tab = 'rules'">通知规则 ({{ rules.length }})</button>
          <button class="tab-btn" :class="{ on: tab === 'history' }" @click="tab = 'history'">发送历史 ({{ history.length }})</button>
        </div>
        <button v-if="tab === 'channels'" class="btn btn-primary btn-sm" id="btn-add-channel" @click="openChannel(null)">+ 新建渠道</button>
        <button v-else-if="tab === 'rules'" class="btn btn-primary btn-sm" id="btn-add-rule" @click="openRule(null)">+ 新建规则</button>
      </div>
      <div class="card-body no-pad">
        <div v-if="tab === 'channels'" @click="onChClick"><DataTable :columns="chCols" :rows="channels" empty="暂无通知渠道" /></div>
        <div v-else-if="tab === 'rules'" @click="onRuleClick"><DataTable :columns="ruleCols" :rows="rules" empty="暂无通知规则" /></div>
        <div v-else><DataTable :columns="histCols" :rows="history" empty="暂无发送记录" /></div>
      </div>
    </div>
  </template>

  <Modal v-model="chModal" :title="chEditing ? '编辑通知渠道' : '新建通知渠道'" :action="saveChannel">
    <div class="form-row"><label>名称</label><input v-model="chForm.name" class="inp" /></div>
    <div class="form-row"><label>类型</label><select v-model="chForm.type" class="inp" :disabled="!!chEditing" @change="chForm.config = {}"><option v-for="t in catalog.channel_types" :key="t.value" :value="t.value">{{ t.label }}</option></select></div>
    <div class="sub-title">{{ chForm.type === 'webhook' ? 'Webhook 配置' : 'SMTP 配置' }}</div>
    <div v-for="f in chFields()" :key="f" class="form-row"><label>{{ f }}</label><input v-model="chForm.config[f]" class="inp" :type="f === 'password' || f === 'secret' ? 'password' : 'text'" /></div>
    <div class="form-row"><label class="check-item"><input type="checkbox" v-model="chForm.enabled" /> 启用</label></div>
    <p class="hint">密码类字段显示 ****** 表示保留原值。Webhook 支持企业微信/钉钉/飞书机器人地址。</p>
  </Modal>

  <Modal v-model="ruleModal" :title="ruleEditing ? '编辑通知规则' : '新建通知规则'" :action="saveRule">
    <div class="form-row"><label>规则名称</label><input v-model="ruleForm.name" class="inp" /></div>
    <div class="form-grid-2">
      <div class="form-row"><label>事件</label><select v-model="ruleForm.event" class="inp"><option v-for="e in catalog.events" :key="e.value" :value="e.value">{{ e.label }}</option></select></div>
      <div class="form-row"><label>级别过滤</label><select v-model="ruleForm.severity" class="inp"><option value="">全部</option><option v-for="s in catalog.severities" :key="s.value" :value="s.value">{{ s.label }}</option></select></div>
    </div>
    <div class="form-row"><label>通知渠道</label>
      <div class="check-list"><label v-for="c in channels" :key="c.id" class="check-item"><input type="checkbox" :checked="ruleForm.channel_ids.includes(c.id)" @change="toggleChannel(c.id)" /> {{ c.name }} <span class="muted small">({{ c.type }})</span></label></div>
    </div>
    <div class="form-row"><label class="check-item"><input type="checkbox" v-model="ruleForm.enabled" /> 启用</label></div>
  </Modal>

  <ConfirmModal v-model="confirm.show" title="确认删除" :message="`确定删除「${esc(confirm.obj ? confirm.obj.name : '')}」吗？`" danger ok-text="删除" :action="doDelete" />
</template>
