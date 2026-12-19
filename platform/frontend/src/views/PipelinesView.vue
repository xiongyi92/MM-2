<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, runBadge, typeBadge, appTypeBadge, appTypeText } from '../utils';
import DataTable from '../components/DataTable.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import Modal from '../components/Modal.vue';
import RunModal from '../components/RunModal.vue';
import PipelineFormModal from '../components/PipelineFormModal.vue';

const pipelines = ref([]);
const runs = ref([]);
const typeFilter = ref('all');
const appFilter = ref('all');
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

function appKind(p) {
  if (p.bundle) return 'bundle';
  return p.app_type || 'deploy';
}
const list = computed(() => pipelines.value.filter(p =>
  (typeFilter.value === 'all' || p.type === typeFilter.value) &&
  (appFilter.value === 'all' || appKind(p) === appFilter.value)));
const plSummary = computed(() => `共 ${list.value.length} 条 · 部署 ${pipelines.value.filter(p => p.type === 'deploy').length} · 升级 ${pipelines.value.filter(p => p.type === 'upgrade').length} · 部署包 ${pipelines.value.filter(p => p.bundle).length}`);
const rnSummary = computed(() => `最近 ${runs.value.length} 次运行`);

function stepCount(p) {
  let st = p.steps;
  if (typeof st === 'string') { try { st = st.trim() ? JSON.parse(st) : []; } catch (e) { st = []; } }
  return Array.isArray(st) ? st.length : 0;
}
function parseParams(r) {
  let v = r.params;
  if (typeof v === 'string') { try { v = v.trim() ? JSON.parse(v) : {}; } catch (e) { v = {}; } }
  return v && typeof v === 'object' ? v : {};
}

const plCols = [
  { title: '流水线', html: p => `<b>${esc(p.name)}</b><div class="dim small">${esc(p.description || '')}${stepCount(p) ? ` · 自定义 ${stepCount(p)} 步` : ''}</div>` },
  {
    title: '类型', html: p => `${typeBadge(p.type)} ${appTypeBadge(p.app_type, p.bundle)}` +
      (p.bundle ? `<div class="mono small dim" style="margin-top:3px" title="部署包">${esc(p.bundle)}</div>` : ''),
  },
  { title: '应用', html: p => (p.app ? `<span class="mono small">${esc(p.namespace)}/${esc(p.app)}</span>` : `<span class="mono small">${esc(p.namespace)}/</span><span class="dim small">（清单内定义）</span>`) },
  {
    title: '镜像 / 部署包', html: p => (p.image ? `<span class="mono small">${esc(p.image)}</span>` : '<span class="dim small">-</span>') +
      (p.bundle ? `<div class="small muted">包 <span class="mono">${esc(p.bundle)}</span></div>` : ''),
  },
  {
    title: '配置', html: p => (p.bundle || p.app_type === 'custom'
      ? `<span class="small muted">${p.bundle ? '按部署包渲染' : '自定义步骤'} · ns ${esc(p.namespace)}</span>`
      : `<span class="small muted">${p.replicas} 副本 · 端口 ${p.port} · ${esc(p.service_type)}</span>`),
  },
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
  {
    title: '类型', html: r => {
      const pm = parseParams(r);
      return `${typeBadge(r.type)} ${appTypeBadge(pm.app_type, pm.bundle)}`;
    },
  },
  { title: '应用', html: r => `<span class="mono small">${esc(r.namespace)}/</span><span class="mono small">${esc(r.app || '-')}</span>` },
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

/* 运行参数弹窗：部署包 values 覆盖与 release 名称 */
const showStart = ref(false);
const startForm = reactive({ id: 0, name: '', app_type: 'deploy', bundle: '', values: '{}', release_name: '', busy: false, error: '' });
function openStart(p) {
  Object.assign(startForm, {
    id: p.id, name: p.name, app_type: p.app_type || 'deploy', bundle: p.bundle || '',
    values: '{}', release_name: p.bundle ? (p.app || '') : '', busy: false, error: '',
  });
  showStart.value = true;
}
async function submitStart() {
  startForm.error = '';
  let values = {};
  const txt = (startForm.values || '').trim();
  if (txt) {
    try {
      values = JSON.parse(txt);
      if (!values || typeof values !== 'object' || Array.isArray(values)) throw new Error('values 需为 JSON 对象');
    } catch (e) {
      startForm.error = 'values 解析失败：' + e.message;
      return false;
    }
  }
  const body = {};
  if (Object.keys(values).length) body.values = values;
  if (startForm.release_name.trim()) body.release_name = startForm.release_name.trim();
  startForm.busy = true;
  try {
    const r = await api(`/api/pipelines/${startForm.id}/run`, { method: 'POST', body });
    toast(`流水线「${startForm.name}」已开始执行`, 'ok');
    showStart.value = false;
    openRun(r.run_id);
  } catch (ex) {
    startForm.error = ex.message;
    toast(ex.message, 'err');
    return false;
  } finally {
    startForm.busy = false;
  }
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
    // 部署包或有步骤的流水线允许运行时覆盖参数；其余直接执行
    openStart(p);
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
    <label>流水线类型</label>
    <select v-model="typeFilter">
      <option value="all">全部</option>
      <option value="deploy">部署流水线</option>
      <option value="upgrade">升级流水线</option>
    </select>
    <label>部署模式</label>
    <select id="pl-app-filter" v-model="appFilter">
      <option value="all">全部</option>
      <option value="deploy">Deployment</option>
      <option value="sts">StatefulSet</option>
      <option value="bundle">部署包</option>
      <option value="custom">自定义</option>
    </select>
    <span class="spacer"></span>
    <button class="btn btn-primary btn-sm" id="btn-new-pipeline" @click="openNew">＋ 新建流水线</button>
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
  <Modal v-model="showStart" :title="`执行流水线 · ${startForm.name}`" width="600px" ok-text="▶ 开始执行" :action="submitStart">
    <div class="run-params">
      <div class="flex" style="gap:6px;flex-wrap:wrap">
        <span v-html="typeBadge('deploy')"></span>
        <span v-html="appTypeBadge(startForm.app_type, startForm.bundle)"></span>
        <span v-if="startForm.bundle" class="mono small muted">{{ startForm.bundle }}</span>
      </div>
      <div v-if="startForm.error" class="banner banner-err" id="pl-start-error">{{ startForm.error }}</div>
      <label class="field" v-if="startForm.bundle">
        <span>Release 名称（渲染 <code v-pre>{{ .Release.Name }}</code>，可选）</span>
        <input id="pl-start-release" v-model="startForm.release_name" type="text" placeholder="默认取应用名或流水线名" />
      </label>
      <label class="field">
        <span>values 覆盖（JSON 对象，可选）</span>
        <textarea id="pl-start-values" v-model="startForm.values" class="code" rows="5" spellcheck="false" placeholder='{"replicaCount": 2, "image": {"tag": "1.25"}}'></textarea>
      </label>
      <div class="hint">overrides 会与部署包内置 values.yaml / 步骤参数合并后渲染清单；留空则使用默认值。执行将在后台进行，可实时查看步骤进度。</div>
    </div>
  </Modal>
  <ConfirmModal
    v-model="showDel" title="删除流水线" ok-text="确认删除" :action="delAction"
    :message="`确认删除流水线 <b>${esc(delTarget.name)}</b>？<br><span class='muted small'>已有运行记录会保留。</span>`"
  />
</template>
