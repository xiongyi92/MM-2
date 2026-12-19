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
  { key: 'sts', label: 'StatefulSet' },
  { key: 'pod', label: 'Pod' },
  { key: 'svc', label: 'Service' },
];

const tab = ref('deploy');
const nsFilter = ref('');
const namespaces = ref([]);
const rows = ref([]);
const loading = ref(true);
const error = ref('');
const readyTick = ref(0);   // 操作后延迟刷新

async function load() {
  try {
    const q = nsFilter.value ? '?namespace=' + encodeURIComponent(nsFilter.value) : '';
    const path = { deploy: '/api/k8s/deployments', sts: '/api/k8s/statefulsets', pod: '/api/k8s/pods', svc: '/api/k8s/services' }[tab.value];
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
  if (tab.value === 'sts') return `共 ${rows.value.length} 个 StatefulSet`;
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
      <button class="btn-link" data-hist="1" data-hkind="Deployment" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">修订历史</button>
      <button class="btn-link danger" data-dact="delete" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">删除</button>`,
  },
];
const stsCols = [
  { title: '名称', html: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
  { title: '就绪', html: r => badge(`${r.ready}/${r.replicas}`, r.ready === r.replicas && r.replicas > 0 ? 'ok' : (r.replicas === 0 ? 'muted' : 'warn')) },
  { title: '镜像', html: r => (r.containers || []).map(c => `<div class="mono small">${esc(c.image)}</div>`).join('') || '<span class="dim">-</span>' },
  { title: '端口', html: r => (r.containers || []).map(c => (c.ports || []).map(p => `<span class="chip">${p}</span>`).join('')).join('') || '<span class="dim">-</span>' },
  { title: 'Headless Service', html: r => `<span class="mono small">${esc(r.service_name || '-')}</span>` },
  { title: '存储卷', html: r => (r.volumes && r.volumes.length) ? r.volumes.map(v => `<span class="chip mono" style="font-size:10.5px">${esc(v)}</span>`).join('') : '<span class="dim">-</span>' },
  { title: '修订', html: r => `<span class="muted">v${esc(r.revision ?? 1)}</span>` },
  { title: '创建时间', html: r => `<span class="muted small nowrap">${esc(fmtTime(r.created))}</span>` },
  {
    title: '操作', cls: 'actions',
    html: r => `
      <button class="btn-link" data-sact="scale" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-replicas="${r.replicas}">扩缩容</button>
      <button class="btn-link" data-sact="restart" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">重启</button>
      <button class="btn-link" data-sact="image" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-image="${esc((r.images && r.images[0]) || '')}">升级</button>
      <button class="btn-link" data-sact="history" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">修订历史</button>
      <button class="btn-link danger" data-sact="delete" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">删除</button>`,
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
const cols = computed(() => ({ deploy: deployCols, sts: stsCols, pod: podCols, svc: svcCols }[tab.value]));
const emptyText = computed(() => ({ deploy: '暂无 Deployment', sts: '暂无 StatefulSet', pod: '暂无 Pod', svc: '暂无 Service' }[tab.value]));

/* ---------- 操作弹窗 ---------- */
const showScale = ref(false);
const scaleTarget = reactive({ ns: '', name: '', replicas: 1, kind: 'Deployment' });
const scaleVal = ref(1);

const showRestart = ref(false);
const restartTarget = reactive({ ns: '', name: '' });
const restartAction = ref(null);

const showImage = ref(false);
const imageTarget = reactive({ ns: '', name: '', image: '', kind: 'Deployment' });
const imageVal = ref('');

const showRollback = ref(false);
const rbTarget = reactive({ ns: '', name: '' });
const rbRows = ref([]);
const rbBusy = ref(null);

const showDelete = ref(false);
const deleteTarget = reactive({ ns: '', name: '', kind: 'Deployment' });
const deleteAction = ref(null);

function onTableClick(e) {
  const btn = e.target.closest('[data-dact]');
  if (btn) { onDeployAction(btn.dataset); return; }
  const sbtn = e.target.closest('[data-sact]');
  if (sbtn) onStsAction(sbtn.dataset);
  const hbtn = e.target.closest('[data-hist]');
  if (hbtn) openHistory(hbtn.dataset.hkind, hbtn.dataset.ns, hbtn.dataset.name);
}

/* ---------- StatefulSet 操作 ---------- */
function onStsAction(ds) {
  const { sact, ns, name, replicas, image } = ds;
  if (sact === 'scale') {
    Object.assign(scaleTarget, { ns, name, replicas: Number(replicas) || 0, kind: 'StatefulSet' });
    scaleVal.value = Number(replicas) || 0;
    showScale.value = true;
    return;
  }
  if (sact === 'restart') {
    Object.assign(restartTarget, { ns, name });
    restartAction.value = async () => {
      await api(`/api/k8s/statefulsets/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/restart`, { method: 'POST', body: {} });
      toast(`已触发 ${name} 滚动重启`, 'ok');
      setTimeout(load, 1000);
    };
    showRestart.value = true;
    return;
  }
  if (sact === 'image') {
    Object.assign(imageTarget, { ns, name, image: image || '', kind: 'StatefulSet' });
    imageVal.value = image || '';
    showImage.value = true;
    return;
  }
  if (sact === 'history') { openHistory('StatefulSet', ns, name); return; }
  if (sact === 'delete') {
    Object.assign(deleteTarget, { ns, name, kind: 'StatefulSet' });
    deleteAction.value = async () => {
      await api(`/api/k8s/statefulsets/${encodeURIComponent(ns)}/${encodeURIComponent(name)}?with_service=1`, { method: 'DELETE' });
      toast(`已删除 StatefulSet ${name}`, 'ok');
      setTimeout(load, 1000);
    };
    showDelete.value = true;
  }
}

/* ---------- 修订历史（Deployment / StatefulSet） ---------- */
const showHistory = ref(false);
const histState = reactive({ kind: '', ns: '', name: '', loading: false, error: '', rows: [], undoBusy: null });
async function openHistory(kind, ns, name) {
  Object.assign(histState, { kind, ns, name, loading: true, error: '', rows: [], undoBusy: null });
  showHistory.value = true;
  try { histState.rows = await api(`/api/k8s/workloads/${kind}/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/history`); }
  catch (e) { histState.error = e.message || String(e); } finally { histState.loading = false; }
}
async function undoRevision(rev) {
  if (histState.kind !== 'Deployment') return;
  histState.undoBusy = rev.revision;
  try {
    await api(`/api/k8s/workloads/Deployment/${encodeURIComponent(histState.ns)}/${encodeURIComponent(histState.name)}/rollout-undo`, { method: 'POST', body: { revision: rev.revision } });
    toast(`已回滚 ${histState.name} 到修订版本 v${rev.revision}（${(rev.images || []).join(', ')}）`, 'ok');
    const kind = histState.kind, ns = histState.ns, name = histState.name;
    await openHistory(kind, ns, name);
    load();
  } catch (e) { toast(e.message || String(e), 'err'); } finally { histState.undoBusy = null; }
}

function onDeployAction(ds) {
  const { dact, ns, name, replicas, image } = ds;
  if (dact === 'scale') {
    Object.assign(scaleTarget, { ns, name, replicas: Number(replicas) || 0, kind: 'Deployment' });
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
    Object.assign(imageTarget, { ns, name, image: image || '', kind: 'Deployment' });
    imageVal.value = image || '';
    showImage.value = true;
    return;
  }
  if (dact === 'rollback') {
    openRollback(ns, name);
    return;
  }
  if (dact === 'history') {
    openHistory('Deployment', ns, name);
    return;
  }
  if (dact === 'delete') {
    Object.assign(deleteTarget, { ns, name, kind: 'Deployment' });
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
  const { ns, name, kind } = scaleTarget;
  const base = kind === 'StatefulSet' ? '/api/k8s/statefulsets' : '/api/k8s/deployments';
  await api(`${base}/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/scale`, { method: 'POST', body: { replicas: n } });
  toast(`已调整 ${name} 副本数为 ${n}`, 'ok');
  setTimeout(load, 800);
}

async function submitImage() {
  const { ns, name, image, kind } = imageTarget;
  const img = imageVal.value.trim();
  if (!img || img === image) throw new Error('请输入与当前不同的目标镜像');
  const base = kind === 'StatefulSet' ? '/api/k8s/statefulsets' : '/api/k8s/deployments';
  const r = await api(`${base}/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/image`, { method: 'POST', body: { image: img } });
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

  <Modal v-model="showScale" :title="`扩缩容 · ${scaleTarget.kind} ${scaleTarget.ns}/${scaleTarget.name}`" width="420px" ok-text="应用" :action="submitScale">
    <label class="field"><span>目标副本数（0~20）</span><input v-model="scaleVal" type="number" min="0" max="20"></label>
  </Modal>

  <ConfirmModal
    v-model="showRestart" title="重启应用" :danger="false" ok-text="确认重启" :action="restartAction"
    :message="`确认对 <b>${esc(restartTarget.ns)}/${esc(restartTarget.name)}</b> 执行滚动重启？<br><span class='muted small'>将逐个重建 Pod，期间服务可能有短暂抖动。</span>`"
  />

  <Modal v-model="showImage" :title="`升级镜像 · ${imageTarget.kind} ${imageTarget.ns}/${imageTarget.name}`" width="520px" ok-text="开始升级" busy-text="滚动更新中..." :action="submitImage">
    <label class="field"><span>当前镜像</span><input type="text" :value="imageTarget.image" disabled></label>
    <label class="field">
      <span>目标镜像</span>
      <input v-model="imageVal" type="text" :placeholder="imageTarget.image || '如 nginx:1.27-alpine'">
      <div class="hint">将更新 {{ imageTarget.kind }} 镜像并等待滚动发布完成（最长约 3 分钟），版本变更会自动记录；Deployment 可在「修订历史」中回滚到任意修订版本。</div>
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
    :message="`确认删除 ${esc(deleteTarget.kind)} <b>${esc(deleteTarget.ns)}/${esc(deleteTarget.name)}</b> 及其 Service？<br><span class='muted small'>对应 Pod 将被终止并删除{{ deleteTarget.kind === 'StatefulSet' ? '，StatefulSet 创建的 PVC 数据卷会保留' : '' }}。</span>`"
  />

  <Modal v-model="showHistory" :title="`修订历史 · ${histState.kind} ${histState.ns}/${histState.name}`" width="760px" hide-ok cancel-text="关闭">
    <div v-if="histState.loading" class="loading" style="padding:30px 0"><span class="spinner"></span>加载修订历史...</div>
    <div v-else-if="histState.error" class="banner banner-err">{{ histState.error }}</div>
    <template v-else>
      <div class="muted small" style="margin-bottom:8px">来自 <code>kubectl rollout history</code>（ReplicaSet / ControllerRevision 注解），共 {{ histState.rows.length }} 个修订版本，按版本号倒序。</div>
      <div v-if="!histState.rows.length" class="empty">暂无修订历史</div>
      <div v-else class="table-wrap" style="border:1px solid var(--border);border-radius:9px;max-height:460px;overflow:auto">
        <table class="tbl">
          <thead><tr><th>修订版本</th><th>镜像</th><th>副本 (就绪)</th><th>创建时间</th><th>变更原因</th><th></th></tr></thead>
          <tbody>
            <tr v-for="h in histState.rows" :key="h.revision">
              <td><b class="mono">v{{ h.revision }}</b></td>
              <td><div v-for="(im, ii) in (h.images || [])" :key="ii" class="mono small">{{ im }}</div><span v-if="!(h.images || []).length" class="dim">-</span></td>
              <td class="mono">{{ h.replicas }} <span class="dim">({{ h.ready }})</span></td>
              <td><span class="small muted nowrap">{{ fmtTime(h.created) }}</span></td>
              <td><span class="small muted">{{ h.change_cause || '-' }}</span></td>
              <td>
                <button v-if="histState.kind === 'Deployment'" class="btn-link warn" :disabled="histState.undoBusy === h.revision" @click="undoRevision(h)">{{ histState.undoBusy === h.revision ? '回滚中...' : '回滚到此修订' }}</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="muted small" style="margin-top:8px">{{ histState.kind === 'Deployment' ? '「回滚到此修订」将执行 kubectl rollout undo 并等待滚动完成，旧 ReplicaSet 会被复用（其修订号会变为最新）。' : 'StatefulSet 不支持自动回滚到历史 ControllerRevision，可通过「升级」操作将镜像改回旧版本。' }}</div>
    </template>
  </Modal>
</template>
