<script setup>
import { computed, onMounted, ref } from 'vue';
import { api, toast } from '../api';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';

const stats = ref({ total: 0, deployments: 0, statefulsets: 0, running: 0, with_versions: 0 });
const apps = ref([]);
const loading = ref(true);
const nsFilter = ref('');
const detail = ref(null);
const detailOpen = computed({ get: () => !!detail.value, set: v => { if (!v) detail.value = null; } });

async function load() {
  loading.value = true;
  try {
    const [s, a] = await Promise.all([api('/api/applications/stats'), api('/api/applications' + (nsFilter.value ? '?ns=' + encodeURIComponent(nsFilter.value) : ''))]);
    stats.value = s; apps.value = a;
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

async function openDetail(a) {
  try { detail.value = await api(`/api/applications/${encodeURIComponent(a.namespace)}/${encodeURIComponent(a.name)}`); }
  catch (e) { toast(e.message || String(e), 'err'); }
}

function runBadge(r) {
  if (!r) return '<span class="muted">-</span>';
  const m = { success: 'ok', running: 'info', failed: 'err', pending: 'muted' };
  return `<span class="badge badge-${m[r.status] || 'muted'}">${esc(r.status)}</span>`;
}
const cols = [
  { title: '应用', html: a => `<b>${esc(a.name)}</b> ${a.project ? `<span class="badge badge-purple">${esc(a.project)}</span>` : ''}` },
  { title: '命名空间', html: a => `<span class="mono">${esc(a.namespace)}</span>` },
  { title: '类型', html: a => `<span class="badge badge-${a.kind === 'StatefulSet' ? 'purple' : 'info'}">${esc(a.kind)}</span>` },
  { title: '副本', html: a => `${a.ready || 0} / ${a.replicas || 0}` },
  { title: '镜像', html: a => `<span class="mono small">${esc((a.image || '-').split('/').pop().slice(0, 40))}</span>` },
  { title: '版本', html: a => `<span class="badge badge-info">${a.versions || 0}</span>` },
  { title: '最近运行', html: a => `${runBadge(a.last_run)} ${a.last_run ? `<span class="muted small">${esc((a.last_run.at || '').slice(5, 16))}</span>` : ''}` },
  { title: '操作', html: a => `<button class="btn btn-ghost btn-xs" data-name="${esc(a.name)}" data-ns="${esc(a.namespace)}">详情</button>` },
];
const namespaces = () => [...new Set(apps.value.map(a => a.namespace))];
function onTableClick(e) {
  const b = e.target.closest('button[data-name]'); if (!b) return;
  const a = apps.value.find(x => x.name === b.dataset.name && x.namespace === b.dataset.ns);
  if (a) openDetail(a);
}

const verCols = [
  { title: '时间', html: v => `<span class="muted small nowrap">${esc(v.created_at)}</span>` },
  { title: '镜像', html: v => `<span class="mono small">${esc(v.image)}</span>` },
  { title: '前版本', html: v => `<span class="muted small">${esc(v.previous_image || '-')}</span>` },
  { title: '备注', html: v => esc(v.note || '-') },
];
const runCols = [
  { title: '流水线', html: r => `<b>${esc(r.pipeline_name)}</b>` },
  { title: '状态', html: r => runBadge(r) },
  { title: '开始', html: r => `<span class="muted small">${esc(r.started_at)}</span>` },
  { title: '结束', html: r => `<span class="muted small">${esc(r.finished_at || '-')}</span>` },
];
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <template v-else>
    <div class="grid grid-5" style="margin-bottom:16px">
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">应用总数</span><span class="kpi-ico">▤</span></div><div class="kpi-value">{{ stats.total }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">Deployment</span><span class="kpi-ico">⬢</span></div><div class="kpi-value">{{ stats.deployments }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">StatefulSet</span><span class="kpi-ico">⛁</span></div><div class="kpi-value">{{ stats.statefulsets }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">运行中</span><span class="kpi-ico">◉</span></div><div class="kpi-value" style="color:#4ade80">{{ stats.running }}</div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">有版本记录</span><span class="kpi-ico">⇧</span></div><div class="kpi-value">{{ stats.with_versions }}</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>应用列表（KubeSphere 应用视角）</div>
        <select v-model="nsFilter" class="inp" style="width:180px" @change="load"><option value="">全部命名空间</option><option v-for="n in namespaces()" :key="n" :value="n">{{ n }}</option></select>
      </div>
      <div class="card-body no-pad" @click="onTableClick"><DataTable :columns="cols" :rows="apps" empty="暂无应用（部署工作负载后显示）" /></div>
    </div>
  </template>

  <Modal v-model="detailOpen" :title="detail ? '应用详情 · ' + detail.name : ''" width="760px" hide-ok cancel-text="关闭">
    <template v-if="detail">
      <div class="kv">
        <span>命名空间</span><b class="mono">{{ detail.namespace }}</b>
        <span>类型</span><b>{{ detail.kind }}</b>
        <span>副本</span><b>{{ detail.ready || 0 }} / {{ detail.replicas || 0 }}</b>
        <span>镜像</span><b class="mono small">{{ detail.image }}</b>
      </div>
      <div class="sub-title">版本历史（{{ detail.versions.length }}）</div>
      <DataTable :columns="verCols" :rows="detail.versions" empty="暂无版本记录" />
      <div class="sub-title">流水线运行（{{ detail.runs.length }}）</div>
      <DataTable :columns="runCols" :rows="detail.runs" empty="暂无运行记录" />
    </template>
  </Modal>
</template>
