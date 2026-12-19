<script setup>
import { computed, reactive, ref, watch } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtTime, badge, podBadge } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const tabs = [
  { key: 'deploy', label: 'Deployment' },
  { key: 'pod', label: 'Pod' },
  { key: 'svc', label: 'Service' },
];

const tab = ref('deploy');
const nsFilter = ref('');
const namespaces = ref([]);
const rows = ref([]);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const q = nsFilter.value ? '?namespace=' + encodeURIComponent(nsFilter.value) : '';
    const path = { deploy: '/api/k8s/deployments', pod: '/api/k8s/pods', svc: '/api/k8s/services' }[tab.value];
    rows.value = await api(path + q);
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 15000);

watch([tab, nsFilter], () => {
  loading.value = true;
  error.value = '';
  rows.value = [];
  load();
});

api('/api/k8s/namespaces').then(nss => { namespaces.value = nss; }).catch(() => {});

const summary = computed(() => {
  if (tab.value === 'deploy') return `共 ${rows.value.length} 个 Deployment`;
  if (tab.value === 'pod') return `共 ${rows.value.length} 个 Pod · Running ${rows.value.filter(p => p.status === 'Running').length}`;
  return `共 ${rows.value.length} 个 Service`;
});

const deployCols = [
  { title: '名称', html: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
  { title: '就绪', html: r => badge(`${r.ready}/${r.replicas}`, r.ready === r.replicas && r.replicas > 0 ? 'ok' : (r.replicas === 0 ? 'muted' : 'warn')) },
  { title: '镜像', html: r => r.containers.map(c => `<div class="mono small">${esc(c.image)}</div>`).join('') },
  { title: '端口', html: r => r.containers.map(c => (c.ports || []).map(p => `<span class="chip">${p}</span>`).join('')).join('') || '<span class="dim">-</span>' },
  { title: '修订', html: r => `<span class="muted">v${esc(r.revision)}</span>` },
  { title: '创建时间', html: r => `<span class="muted small nowrap">${esc(fmtTime(r.created))}</span>` },
  {
    title: '操作', cls: 'actions',
    html: r => `
      <button class="btn-link" data-dact="scale" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-replicas="${r.replicas}">扩缩容</button>
      <button class="btn-link" data-dact="restart" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">重启</button>
      <button class="btn-link" data-dact="image" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-image="${esc((r.images && r.images[0]) || '')}">升级</button>
      <button class="btn-link" data-dact="rollback" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">回滚</button>
      <button class="btn-link danger" data-dact="delete" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">删除</button>`,
  },
];
const podCols = [
  { title: '名称', html: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
  { title: '状态', html: r => podBadge(r.status) },
  { title: '就绪', html: r => `<span class="small">${esc(r.ready)}</span>` },
  { title: '重启', html: r => (r.restarts ? `<span style="color:#fbbf24">${r.restarts}</span>` : '<span class="dim">0</span>') },
  { title: '节点', html: r => `<span class="small muted">${esc(r.node || '-')}</span>` },
  { title: 'Pod IP', html: r => `<span class="mono small">${esc(r.ip || '-')}</span>` },
  { title: 'CPU', html: r => `<span class="small">${(r.cpu * 1000).toFixed(0)} m</span>` },
  { title: '内存', html: r => `<span class="small">${fmtBytes(r.mem)}</span>` },
  { title: '镜像', html: r => `<span class="mono small dim">${esc((r.images[0] || '').slice(0, 46))}</span>` },
];
const svcCols = [
  { title: '名称', html: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
  { title: '类型', html: r => badge(r.type, r.type === 'NodePort' ? 'cyan' : (r.type === 'LoadBalancer' ? 'purple' : 'info')) },
  { title: 'ClusterIP', html: r => `<span class="mono small">${esc(r.clusterIP || '-')}</span>` },
  { title: '端口', html: r => r.ports.map(p => `<span class="chip">${p.port}→${p.targetPort}${p.nodePort ? ' / NodePort ' + p.nodePort : ''}</span>`).join('') },
  { title: 'Selector', html: r => Object.entries(r.selector || {}).map(([k, v]) => `<span class="mono small">${esc(k)}=${esc(v)}</span>`).join(' ') || '<span class="dim">-</span>' },
  { title: '创建时间', html: r => `<span class="muted small nowrap">${esc(fmtTime(r.created))}</span>` },
];
const cols = computed(() => ({ deploy: deployCols, pod: podCols, svc: svcCols }[tab.value]));
const emptyText = computed(() => ({ deploy: '暂无 Deployment', pod: '暂无 Pod', svc: '暂无 Service' }[tab.value]));

/* ---------- 操作弹窗 ---------- */
const showScale = ref(false);
const scaleTarget = reactive({ ns: '', name: '', replicas: 1 });
const scaleVal = ref(1);

const showRestart = ref(false);
const restartTarget = reactive({ ns: '', name: '' });
const restartAction = ref(null);

const showImage = ref(false);
const imageTarget = reactive({ ns: '', name: '', image: '' });
const imageVal = ref('');

const showRollback = ref(false);
const rbTarget = reactive({ ns: '', name: '' });
const rbRows = ref([]);
const rbBusy = ref(null);

const showDelete = ref(false);
const deleteTarget = reactive({ ns: '', name: '' });
const deleteAction = ref(null);

function onTableClick(e) {
  const btn = e.target.closest('[data-dact]');
  if (btn) onDeployAction(btn.dataset);
}

function onDeployAction(ds) {
  const { dact, ns, name, replicas, image } = ds;
  if (dact === 'scale') {
    Object.assign(scaleTarget, { ns, name, replicas: Number(replicas) || 0 });
    scaleVal.value = Number(replicas) || 0;
    showScale.value = true;
    return;
  }
  if (dact === 'restart') {
    Object.assign(restartTarget, { ns, name });
    restartAction.value = async () => {
      await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/restart`, { method: 'POST', body: {} });
      toast(`已触发 ${name} 滚动重启`, 'ok');
      setTimeout(load, 1000);
    };
    showRestart.value = true;
    return;
  }
  if (dact === 'image') {
    Object.assign(imageTarget, { ns, name, image: image || '' });
    imageVal.value = image || '';
    showImage.value = true;
    return;
  }
  if (dact === 'rollback') {
    openRollback(ns, name);
    return;
  }
  if (dact === 'delete') {
    Object.assign(deleteTarget, { ns, name });
    deleteAction.value = async () => {
      await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}?with_service=1`, { method: 'DELETE' });
      toast(`已删除 ${name}`, 'ok');
      setTimeout(load, 1000);
    };
    showDelete.value = true;
  }
}

async function submitScale() {
  const n = parseInt(scaleVal.value, 10);
  if (isNaN(n) || n < 0 || n > 20) throw new Error('副本数需为 0~20 的整数');
  const { ns, name } = scaleTarget;
  await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/scale`, { method: 'POST', body: { replicas: n } });
  toast(`已调整 ${name} 副本数为 ${n}`, 'ok');
  setTimeout(load, 800);
}

async function submitImage() {
  const { ns, name, image } = imageTarget;
  const img = imageVal.value.trim();
  if (!img || img === image) throw new Error('请输入与当前不同的目标镜像');
  const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/image`, { method: 'POST', body: { image: img } });
  toast(r.ok ? `升级成功：${r.detail}` : `升级未完全就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
  load();
}

async function openRollback(ns, name) {
  let vers;
  try {
    vers = await api(`/api/k8s/versions?app=${encodeURIComponent(name)}&namespace=${encodeURIComponent(ns)}`);
  } catch (e) {
    return toast(e.message, 'err');
  }
  Object.assign(rbTarget, { ns, name });
  rbRows.value = vers.filter(v => v.status === 'active');
  rbBusy.value = null;
  showRollback.value = true;
}

async function doRollback(v) {
  const { ns, name } = rbTarget;
  rbBusy.value = v.id;
  try {
    const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/rollback`, { method: 'POST', body: { image: v.image } });
    toast(r.ok ? `回滚成功：${r.detail}` : `回滚未就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
    showRollback.value = false;
    load();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    rbBusy.value = null;
  }
}
</script>

<template>
  <div class="toolbar">
    <label>命名空间</label>
    <select id="wl-ns" v-model="nsFilter">
      <option value="">全部命名空间</option>
      <option v-for="n in namespaces" :key="n.name" :value="n.name">{{ n.name }}</option>
    </select>
    <span class="spacer"></span>
    <span class="card-hint">{{ summary }}</span>
  </div>

  <div class="tabs">
    <div v-for="t in tabs" :key="t.key" class="tab" :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</div>
  </div>

  <div class="card">
    <div class="card-body no-pad" @click="onTableClick">
      <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="cols" :rows="rows" :empty="emptyText" />
    </div>
  </div>

  <Modal v-model="showScale" :title="`扩缩容 · ${scaleTarget.ns}/${scaleTarget.name}`" width="420px" ok-text="应用" :action="submitScale">
    <label class="field"><span>目标副本数（0~20）</span><input v-model="scaleVal" type="number" min="0" max="20"></label>
  </Modal>

  <ConfirmModal
    v-model="showRestart" title="重启应用" :danger="false" ok-text="确认重启" :action="restartAction"
    :message="`确认对 <b>${esc(restartTarget.ns)}/${esc(restartTarget.name)}</b> 执行滚动重启？<br><span class='muted small'>将逐个重建 Pod，期间服务可能有短暂抖动。</span>`"
  />

  <Modal v-model="showImage" :title="`升级镜像 · ${imageTarget.ns}/${imageTarget.name}`" width="520px" ok-text="开始升级" busy-text="滚动更新中..." :action="submitImage">
    <label class="field"><span>当前镜像</span><input type="text" :value="imageTarget.image" disabled></label>
    <label class="field">
      <span>目标镜像</span>
      <input v-model="imageVal" type="text" :placeholder="imageTarget.image || '如 nginx:1.27-alpine'">
      <div class="hint">将更新 Deployment 镜像并等待滚动发布完成（最长约 3 分钟），版本变更会自动记录，可在「回滚」中恢复。</div>
    </label>
  </Modal>

  <Modal v-model="showRollback" :title="`版本历史 · ${rbTarget.ns}/${rbTarget.name}`" width="680px" hide-ok cancel-text="关闭">
    <div v-if="!rbRows.length" class="empty">暂无历史版本记录（部署或升级后会自动记录）</div>
    <div v-else class="card" style="box-shadow:none">
      <div class="card-body no-pad">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>时间</th><th>镜像</th><th>说明</th><th></th></tr></thead>
            <tbody>
              <tr v-for="v in rbRows" :key="v.id">
                <td><span class="small muted nowrap">{{ fmtTime(v.created_at) }}</span></td>
                <td>
                  <div class="mono small">{{ v.image }}</div>
                  <div v-if="v.previous_image" class="dim small">← {{ v.previous_image }}</div>
                </td>
                <td><span class="small muted">{{ v.note || '' }}</span></td>
                <td><button class="btn-link" :disabled="rbBusy === v.id" @click="doRollback(v)">{{ rbBusy === v.id ? '回滚中...' : '回滚到此版本' }}</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </Modal>

  <ConfirmModal
    v-model="showDelete" title="删除应用" ok-text="确认删除" :action="deleteAction"
    :message="`确认删除 Deployment <b>${esc(deleteTarget.ns)}/${esc(deleteTarget.name)}</b> 及其 Service？<br><span class='muted small'>对应 Pod 将被终止并删除。</span>`"
  />
</template>
