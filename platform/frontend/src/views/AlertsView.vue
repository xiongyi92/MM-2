<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const data = ref(null);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    data.value = await api('/api/alerts');
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 20000);

const alerts = computed(() => (data.value && data.value.alerts) || []);
const silences = computed(() => (data.value && data.value.silences) || []);
const rules = computed(() => (data.value && data.value.rules) || []);
const history = computed(() => (data.value && data.value.history) || []);
const activeCount = computed(() => alerts.value.filter(a => a.state === 'active' && !a.silenced).length);
const silencedCount = computed(() => alerts.value.filter(a => a.silenced).length);

const alertCols = [
  { title: '级别', html: a => badge(a.severity || 'info', a.severity === 'critical' ? 'err' : (a.severity === 'warning' ? 'warn' : 'info')) },
  { title: '告警名称', html: a => `<b>${esc(a.alertname)}</b>` },
  { title: '实例', html: a => `<span class="mono small">${esc(a.instance || '-')}</span>` },
  { title: '摘要', html: a => `<span class="small muted">${esc(a.summary || '')}</span>` },
  { title: '开始时间', html: a => `<span class="small muted nowrap">${esc(fmtTime(a.startsAt))}</span>` },
  { title: '状态', html: a => (a.silenced ? badge('已静默', 'cyan') : (a.inhibited ? badge('已抑制', 'muted') : badge('Firing', 'err'))) },
  { title: '操作', cls: 'actions', html: a => `<button class="btn-link warn" data-sil="${esc(a.fingerprint)}">静默</button>` },
];
const silCols = [
  { title: '匹配条件', html: s => (s.matchers || []).map(m => `<span class="chip mono">${esc(m)}</span>`).join(' ') || '-' },
  { title: '状态', html: s => badge(s.state, s.state === 'active' ? 'ok' : (s.state === 'pending' ? 'warn' : 'muted')) },
  { title: '开始时间', html: s => `<span class="small muted nowrap">${esc(s.startsAt)}</span>` },
  { title: '结束时间', html: s => `<span class="small muted nowrap">${esc(s.endsAt)}</span>` },
  { title: '创建人 / 备注', html: s => `<span class="small">${esc(s.createdBy || '')}</span><div class="dim small">${esc(s.comment || '')}</div>` },
  { title: '操作', cls: 'actions', html: s => `<button class="btn-link danger" data-delsil="${esc(s.id)}">删除</button>` },
];
const histCols = [
  { title: '告警名称', html: h => `<b class="small">${esc(h.alertname)}</b>` },
  { title: '级别', html: h => badge(h.severity || '-', h.severity === 'critical' ? 'err' : (h.severity === 'warning' ? 'warn' : 'info')) },
  { title: '实例', html: h => `<span class="mono small">${esc(h.instance || '-')}</span>` },
  { title: '开始', html: h => `<span class="small muted nowrap">${esc(h.starts_at || '-')}</span>` },
  { title: '最后出现', html: h => `<span class="small muted nowrap">${esc(h.last_seen || '-')}</span>` },
  { title: '恢复时间', html: h => `<span class="small muted nowrap">${esc(h.ends_at || '-')}</span>` },
  { title: '状态', html: h => (h.status === 'firing' ? badge('触发中', 'err') : badge('已恢复', 'ok')) },
];
const ruleCols = [
  { title: '规则名称', html: r => `<b class="small">${esc(r.name)}</b><div class="dim small">${esc(r.group)}</div>` },
  { title: '级别', html: r => badge(r.severity || '-', r.severity === 'critical' ? 'err' : (r.severity === 'warning' ? 'warn' : 'info')) },
  { title: '状态', html: r => badge(r.state, r.state === 'firing' ? 'err' : (r.state === 'pending' ? 'warn' : 'muted')) },
  { title: '持续', html: r => `<span class="small muted">${esc(r.duration)}s</span>` },
  { title: '摘要', html: r => `<span class="small muted">${esc(r.summary || '')}</span>` },
];

/* ---------- 静默弹窗 ---------- */
const showSilence = ref(false);
const silenceTarget = reactive({ alertname: '', instance: '', summary: '', fingerprint: '' });
const silenceForm = reactive({ duration: 86400, comment: '' });

function onAlertClick(e) {
  const btn = e.target.closest('[data-sil]');
  if (!btn) return;
  const a = alerts.value.find(x => x.fingerprint === btn.dataset.sil);
  if (!a) return;
  Object.assign(silenceTarget, {
    alertname: a.alertname, instance: a.instance || '', summary: a.summary || '', fingerprint: a.fingerprint,
  });
  Object.assign(silenceForm, { duration: 86400, comment: '' });
  showSilence.value = true;
}

async function submitSilence() {
  const duration = parseInt(silenceForm.duration, 10);
  const comment = silenceForm.comment.trim() || 'CloudOps 平台静默';
  await api('/api/alerts/silences', {
    method: 'POST',
    body: { alertname: silenceTarget.alertname, instance: silenceTarget.instance || '', duration, comment },
  });
  toast(`已创建静默规则（${duration / 3600} 小时）`, 'ok');
  load();
}

const showDelSil = ref(false);
const delSilId = ref('');
const delSilAction = ref(null);

function onSilClick(e) {
  const btn = e.target.closest('[data-delsil]');
  if (!btn) return;
  const id = btn.dataset.delsil;
  delSilId.value = id;
  delSilAction.value = async () => {
    await api('/api/alerts/silences/' + encodeURIComponent(id), { method: 'DELETE' });
    toast('静默规则已删除', 'ok');
    load();
  };
  showDelSil.value = true;
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载告警信息...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else>
    <div class="grid grid-3">
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">活跃告警</span><span class="kpi-ico" style="background:rgba(239,68,68,.15);color:#f87171">⚠</span></div>
        <div class="kpi-value" :style="{ color: activeCount ? '#f87171' : '#4ade80' }">{{ activeCount }}<small> 条</small></div>
        <div class="kpi-sub"><span>已静默 <b>{{ silencedCount }}</b></span><span>全部 <b>{{ alerts.length }}</b></span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">静默规则</span><span class="kpi-ico" style="background:rgba(34,211,238,.13);color:#22d3ee">◌</span></div>
        <div class="kpi-value">{{ silences.filter(s => s.state === 'active').length }}<small> 条生效</small></div>
        <div class="kpi-sub"><span>历史记录 <b>{{ history.length }}</b> 条</span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">告警规则</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">≡</span></div>
        <div class="kpi-value">{{ rules.length }}<small> 条</small></div>
        <div class="kpi-sub"><span>firing <b>{{ rules.filter(r => r.state === 'firing').length }}</b></span><span>pending <b>{{ rules.filter(r => r.state === 'pending').length }}</b></span></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#f87171,#f59e0b)"></span>活跃告警</div>
        <span class="card-hint">来自 Alertmanager · 自动刷新</span>
      </div>
      <div class="card-body no-pad" @click="onAlertClick">
        <DataTable :columns="alertCols" :rows="alerts" empty="当前没有活跃告警 🎉" />
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>静默规则</div>
        <span class="card-hint">{{ silences.length }} 条</span>
      </div>
      <div class="card-body no-pad" @click="onSilClick">
        <DataTable :columns="silCols" :rows="silences" empty="暂无静默规则" />
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>告警历史</div>
        <span class="card-hint">平台采样记录，保留最近 {{ history.length }} 条</span>
      </div>
      <div class="card-body no-pad">
        <DataTable :columns="histCols" :rows="history" empty="暂无告警历史" />
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>告警规则（Prometheus）</div>
        <span class="card-hint">{{ rules.length }} 条</span>
      </div>
      <div class="card-body no-pad">
        <DataTable :columns="ruleCols" :rows="rules" empty="暂无告警规则" />
      </div>
    </div>
  </template>

  <Modal v-model="showSilence" :title="`静默告警 · ${silenceTarget.alertname}`" width="480px" ok-text="创建静默" :action="submitSilence">
    <dl class="kv" style="margin-bottom:12px">
      <dt>告警名称</dt><dd class="mono">{{ silenceTarget.alertname }}</dd>
      <dt>实例</dt><dd class="mono">{{ silenceTarget.instance || '-' }}</dd>
      <dt>摘要</dt><dd>{{ silenceTarget.summary || '-' }}</dd>
    </dl>
    <label class="field"><span>静默时长</span>
      <select v-model="silenceForm.duration">
        <option :value="3600">1 小时</option>
        <option :value="14400">4 小时</option>
        <option :value="86400">24 小时</option>
        <option :value="604800">7 天</option>
      </select>
    </label>
    <label class="field"><span>备注</span><input v-model="silenceForm.comment" type="text" placeholder="如：计划内维护"></label>
  </Modal>

  <ConfirmModal
    v-model="showDelSil" title="删除静默规则" ok-text="确认删除" :action="delSilAction"
    :message="`确认删除静默规则 <span class='mono'>${esc(String(delSilId).slice(0, 8))}…</span>？`"
  />
</template>
