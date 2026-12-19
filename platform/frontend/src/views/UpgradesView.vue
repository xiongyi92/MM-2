<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import RunModal from '../components/RunModal.vue';

const deps = ref([]);
const versions = ref([]);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const res = await Promise.all([api('/api/k8s/deployments'), api('/api/k8s/versions?limit=100')]);
    deps.value = res[0];
    versions.value = res[1];
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 15000);

const summary = computed(() => `共 ${deps.value.length} 个应用`);

const cols = [
  { title: '应用', html: d => `<b>${esc(d.name)}</b><div class="dim small">${esc(d.namespace)}</div>` },
  { title: '当前镜像', html: d => d.containers.map(c => `<div class="mono small">${esc(c.image)}</div>`).join('') },
  { title: '状态', html: d => badge(`${d.ready}/${d.replicas}`, d.ready === d.replicas && d.replicas > 0 ? 'ok' : 'warn') },
  { title: '修订', html: d => `<span class="muted">v${esc(d.revision)}</span>` },
  {
    title: '最近变更',
    html: d => {
      const v = versions.value.find(x => x.app === d.name && x.namespace === d.namespace);
      return v
        ? `<span class="small muted">${esc(fmtTime(v.created_at))}</span><div class="dim small">${esc((v.note || '').slice(0, 30))}</div>`
        : '<span class="dim small">-</span>';
    },
  },
  {
    title: '操作', cls: 'actions',
    html: d => `
      <button class="btn-link" data-up="upgrade" data-ns="${esc(d.namespace)}" data-name="${esc(d.name)}" data-image="${esc((d.images && d.images[0]) || '')}">↑ 升级</button>
      <button class="btn-link" data-up="history" data-ns="${esc(d.namespace)}" data-name="${esc(d.name)}">版本历史</button>`,
  },
];

/* ---------- 升级弹窗 ---------- */
const showUpgrade = ref(false);
const upTarget = reactive({ ns: '', name: '', image: '' });
const upImage = ref('');
const upNote = ref('');

function onTableClick(e) {
  const btn = e.target.closest('[data-up]');
  if (!btn) return;
  const { up, ns, name, image } = btn.dataset;
  if (up === 'upgrade') {
    Object.assign(upTarget, { ns, name, image: image || '' });
    upImage.value = image || '';
    upNote.value = '';
    showUpgrade.value = true;
  } else {
    openHistory(ns, name);
  }
}

async function submitUpgrade() {
  const img = upImage.value.trim();
  if (!img) throw new Error('请输入新镜像');
  if (img === upTarget.image) throw new Error('新镜像与当前镜像相同');
  const { ns, name } = upTarget;
  const pls = await api('/api/pipelines');
  let pl = pls.find(x => x.type === 'upgrade' && x.app === name && x.namespace === ns);
  const body = {
    name: `升级-${name}`, type: 'upgrade', app: name, namespace: ns, image: img,
    replicas: 1, port: 80, service_type: 'ClusterIP', description: upNote.value.trim() || '应用镜像升级',
  };
  if (pl) pl = await api('/api/pipelines/' + pl.id, { method: 'PUT', body });
  else pl = await api('/api/pipelines', { method: 'POST', body });
  const r = await api(`/api/pipelines/${pl.id}/run`, { method: 'POST', body: {} });
  toast('升级流水线已启动', 'ok');
  showUpgrade.value = false;
  setTimeout(() => openRun(r.run_id), 250);
}

/* ---------- 版本历史弹窗 ---------- */
const showHistory = ref(false);
const histTarget = reactive({ ns: '', name: '' });
const histRows = ref([]);
const histBusy = ref(null);

async function openHistory(ns, name) {
  let rows;
  try {
    rows = await api(`/api/k8s/versions?app=${encodeURIComponent(name)}&namespace=${encodeURIComponent(ns)}`);
  } catch (e) {
    return toast(e.message, 'err');
  }
  Object.assign(histTarget, { ns, name });
  histRows.value = rows;
  histBusy.value = null;
  showHistory.value = true;
}

async function doRollback(v) {
  const { ns, name } = histTarget;
  histBusy.value = v.image;
  try {
    const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/rollback`, { method: 'POST', body: { image: v.image } });
    toast(r.ok ? `回滚成功：${r.detail}` : `回滚未就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
    showHistory.value = false;
    load();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    histBusy.value = null;
  }
}

/* ---------- 运行详情 ---------- */
const showRun = ref(false);
const runId = ref(null);
function openRun(id) {
  runId.value = id;
  showRun.value = true;
}
</script>

<template>
  <div class="banner banner-info">
    升级流水线：选择应用 → 输入新镜像 → 自动执行「校验 → 更新镜像 → 等待滚动更新 → 健康检查 → 记录版本」，失败时自动回滚到旧版本；历史版本可随时手动回滚。
  </div>

  <div class="card">
    <div class="card-head">
      <div class="card-title"><span class="bar"></span>应用列表（Deployment）</div>
      <span class="card-hint">{{ summary }}</span>
    </div>
    <div class="card-body no-pad" @click="onTableClick">
      <div v-if="loading" class="loading"><span class="spinner"></span>加载应用...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="cols" :rows="deps" empty="暂无 Deployment 应用" />
    </div>
  </div>

  <Modal v-model="showUpgrade" :title="`升级应用 · ${upTarget.ns}/${upTarget.name}`" width="520px" ok-text="开始升级" busy-text="提交中..." :action="submitUpgrade">
    <label class="field"><span>当前镜像</span><input type="text" :value="upTarget.image" disabled></label>
    <label class="field">
      <span>新镜像</span>
      <input v-model="upImage" type="text" :placeholder="upTarget.image || '如 nginx:1.27-alpine'">
      <div class="hint">将自动创建/复用名为「升级-{{ upTarget.name }}」的升级流水线并执行，完成后可在运行详情中查看每一步结果。</div>
    </label>
    <label class="field"><span>升级备注（可选）</span><input v-model="upNote" type="text" placeholder="如：修复安全漏洞"></label>
  </Modal>

  <Modal v-model="showHistory" :title="`版本历史 · ${histTarget.ns}/${histTarget.name}`" width="740px" hide-ok cancel-text="关闭">
    <div v-if="!histRows.length" class="empty">暂无版本记录，执行一次升级后会自动记录</div>
    <div v-else class="card" style="box-shadow:none;border:none">
      <div class="card-body no-pad">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>时间</th><th>镜像</th><th>状态</th><th>说明</th><th></th></tr></thead>
            <tbody>
              <tr v-for="v in histRows" :key="v.id">
                <td><span class="small muted nowrap">{{ fmtTime(v.created_at) }}</span></td>
                <td>
                  <div class="mono small">{{ v.image }}</div>
                  <div v-if="v.previous_image" class="dim small">← {{ v.previous_image }}</div>
                </td>
                <td><span v-html="badge(v.status, v.status === 'active' ? 'ok' : 'err')"></span></td>
                <td><span class="small muted">{{ v.note || '' }}</span></td>
                <td><button class="btn-link" :disabled="histBusy === v.image" @click="doRollback(v)">{{ histBusy === v.image ? '回滚中...' : '回滚到此版本' }}</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </Modal>

  <RunModal v-model="showRun" :run-id="runId" @finished="load" />
</template>
