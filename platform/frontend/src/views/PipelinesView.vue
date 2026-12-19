<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, runBadge, typeBadge } from '../utils';
import DataTable from '../components/DataTable.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import RunModal from '../components/RunModal.vue';
import PipelineFormModal from '../components/PipelineFormModal.vue';

const pipelines = ref([]);
const runs = ref([]);
const typeFilter = ref('all');
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const res = await Promise.all([api('/api/pipelines'), api('/api/pipelines/runs?limit=30')]);
    pipelines.value = res[0];
    runs.value = res[1];
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 15000);

const list = computed(() => pipelines.value.filter(p => typeFilter.value === 'all' || p.type === typeFilter.value));
const plSummary = computed(() => `共 ${list.value.length} 条 · 部署 ${pipelines.value.filter(p => p.type === 'deploy').length} · 升级 ${pipelines.value.filter(p => p.type === 'upgrade').length}`);
const rnSummary = computed(() => `最近 ${runs.value.length} 次运行`);

const plCols = [
  { title: '流水线', html: p => `<b>${esc(p.name)}</b><div class="dim small">${esc(p.description || '')}</div>` },
  { title: '类型', html: p => typeBadge(p.type) },
  { title: '应用', html: p => `<span class="mono small">${esc(p.namespace)}/${esc(p.app)}</span>` },
  { title: '镜像', html: p => `<span class="mono small">${esc(p.image)}</span>` },
  { title: '配置', html: p => `<span class="small muted">${p.replicas} 副本 · 端口 ${p.port} · ${esc(p.service_type)}</span>` },
  { title: '更新时间', html: p => `<span class="muted small nowrap">${esc(fmtTime(p.updated_at))}</span>` },
  {
    title: '操作', cls: 'actions',
    html: p => `
      <button class="btn-link" data-pl="run" data-id="${p.id}">▶ 执行</button>
      <button class="btn-link" data-pl="edit" data-id="${p.id}">编辑</button>
      <button class="btn-link danger" data-pl="del" data-id="${p.id}">删除</button>`,
  },
];
const rnCols = [
  { title: 'ID', html: r => `<span class="mono">#${r.id}</span>` },
  { title: '流水线', html: r => `<b>${esc(r.pipeline_name)}</b>` },
  { title: '类型', html: r => typeBadge(r.type) },
  { title: '应用', html: r => `<span class="mono small">${esc(r.namespace)}/${esc(r.app)}</span>` },
  { title: '状态', html: r => runBadge(r.status) },
  { title: '触发', html: r => `<span class="small muted">${r.trigger === 'manual' ? '手动' : esc(r.trigger)}</span>` },
  { title: '开始时间', html: r => `<span class="small muted nowrap">${esc(fmtTime(r.started_at))}</span>` },
  { title: '操作', cls: 'actions', html: r => `<button class="btn-link" data-run="${r.id}">查看步骤</button>` },
];

const showRun = ref(false);
const runId = ref(null);
function openRun(id) {
  runId.value = id;
  showRun.value = true;
}
function onRunFinished() {
  load();
}

const showForm = ref(false);
const editing = ref(null);
function openNew() {
  editing.value = null;
  showForm.value = true;
}
function openEdit(p) {
  editing.value = p;
  showForm.value = true;
}
function onSaved() {
  showForm.value = false;
  load();
}

const showDel = ref(false);
const delTarget = reactive({ id: 0, name: '' });
const delAction = ref(null);

async function onPlClick(e) {
  const btn = e.target.closest('[data-pl]');
  if (!btn) return;
  const id = Number(btn.dataset.id);
  const p = pipelines.value.find(x => x.id === id);
  if (!p) return;
  if (btn.dataset.pl === 'run') {
    btn.disabled = true;
    btn.textContent = '提交中...';
    try {
      const r = await api(`/api/pipelines/${id}/run`, { method: 'POST', body: {} });
      toast(`流水线「${p.name}」已开始执行`, 'ok');
      openRun(r.run_id);
    } catch (ex) {
      toast(ex.message, 'err');
    }
    btn.disabled = false;
    btn.textContent = '▶ 执行';
  } else if (btn.dataset.pl === 'edit') {
    openEdit(p);
  } else {
    Object.assign(delTarget, { id, name: p.name });
    delAction.value = async () => {
      await api('/api/pipelines/' + id, { method: 'DELETE' });
      toast('流水线已删除', 'ok');
      load();
    };
    showDel.value = true;
  }
}

function onRunClick(e) {
  const btn = e.target.closest('[data-run]');
  if (btn) openRun(Number(btn.dataset.run));
}
</script>

<template>
  <div class="toolbar">
    <label>类型</label>
    <select v-model="typeFilter">
      <option value="all">全部</option>
      <option value="deploy">部署流水线</option>
      <option value="upgrade">升级流水线</option>
    </select>
    <span class="spacer"></span>
    <button class="btn btn-primary btn-sm" @click="openNew">＋ 新建流水线</button>
  </div>

  <div class="card" style="margin-bottom:16px">
    <div class="card-head">
      <div class="card-title"><span class="bar"></span>流水线定义</div>
      <span class="card-hint">{{ plSummary }}</span>
    </div>
    <div class="card-body no-pad" @click="onPlClick">
      <div v-if="loading" class="loading">加载中...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="plCols" :rows="list" empty="暂无流水线，点击右上角「新建流水线」创建" />
    </div>
  </div>

  <div class="card">
    <div class="card-head">
      <div class="card-title"><span class="bar"></span>运行历史</div>
      <span class="card-hint">{{ rnSummary }}</span>
    </div>
    <div class="card-body no-pad" @click="onRunClick">
      <div v-if="loading" class="loading">加载中...</div>
      <DataTable v-else :columns="rnCols" :rows="runs" empty="暂无运行记录" />
    </div>
  </div>

  <RunModal v-model="showRun" :run-id="runId" @finished="onRunFinished" />
  <PipelineFormModal v-model="showForm" :pipeline="editing" @saved="onSaved" />
  <ConfirmModal
    v-model="showDel" title="删除流水线" ok-text="确认删除" :action="delAction"
    :message="`确认删除流水线 <b>${esc(delTarget.name)}</b>？<br><span class='muted small'>已有运行记录会保留。</span>`"
  />
</template>
