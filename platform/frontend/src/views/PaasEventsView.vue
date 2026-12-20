<script setup>
import { computed, ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import DataTable from '../components/DataTable.vue';

const rows = ref([]);
const namespaces = ref([]);
const nsFilter = ref('');
const typeFilter = ref('');
const keyword = ref('');
const loading = ref(true);
const refreshing = ref(false);
const error = ref('');

async function load(manual = false) {
  if (manual) refreshing.value = true;
  try {
    const q = nsFilter.value ? '&namespace=' + encodeURIComponent(nsFilter.value) : '';
    rows.value = await api('/api/k8s/events?limit=120' + q);
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
    refreshing.value = false;
  }
}
useAutoRefresh(load, 20000);

api('/api/k8s/namespaces').then(nss => { namespaces.value = nss; }).catch(() => {});

const warningCount = computed(() => rows.value.filter(r => r.type === 'Warning').length);
const summary = computed(() => `共 ${rows.value.length} 条事件 · Warning ${warningCount.value} · 保留最近 7 天`);

const filteredRows = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return rows.value.filter(r => {
    if (typeFilter.value && r.type !== typeFilter.value) return false;
    if (!kw) return true;
    return [r.reason, r.object, r.namespace, r.message].some(v => String(v || '').toLowerCase().includes(kw));
  });
});

const emptyText = computed(() => {
  if (typeFilter.value || keyword.value.trim()) return '没有符合筛选条件的事件';
  return '暂无事件（集群当前无事件，后续事件会自动归档保留 7 天）';
});

const cols = [
  { title: '类型', html: r => badge(r.type, r.type === 'Warning' ? 'warn' : 'info') },
  { title: '原因', html: r => `<b>${esc(r.reason)}</b>` },
  { title: '对象', html: r => `<span class="mono small">${esc(r.object)}</span><div class="dim small">${esc(r.namespace)}</div>` },
  { title: '消息', html: r => `<span class="small muted">${esc(r.message)}</span>` },
  { title: '次数', html: r => `<span class="small">${r.count || 1}</span>` },
  { title: '最近时间', html: r => `<span class="small muted nowrap">${esc(fmtTime(r.time))}</span>` },
];
</script>

<template>
  <div class="toolbar">
    <label>命名空间</label>
    <select id="ev-ns" v-model="nsFilter" @change="load()">
      <option value="">全部</option>
      <option v-for="n in namespaces" :key="n.name" :value="n.name">{{ n.name }}</option>
    </select>
    <label>类型</label>
    <select id="ev-type" v-model="typeFilter">
      <option value="">全部</option>
      <option value="Warning">Warning</option>
      <option value="Normal">Normal</option>
    </select>
    <input id="ev-kw" v-model="keyword" type="search" placeholder="搜索原因 / 对象 / 消息" style="width: 200px" />
    <button class="btn btn-sm" :disabled="refreshing" @click="load(true)">{{ refreshing ? '刷新中...' : '↻ 刷新' }}</button>
    <span class="spacer"></span>
    <span class="card-hint">{{ summary }}</span>
  </div>
  <div class="banner banner-info" style="margin-bottom: 12px">
    Kubernetes 事件默认仅保留约 1 小时，平台每 30 秒自动归档并持久化最近 7 天历史，已过期事件仍可查询。
  </div>
  <div class="card">
    <div class="card-body no-pad">
      <div v-if="loading" class="loading"><span class="spinner"></span>加载事件...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="cols" :rows="filteredRows" :empty="emptyText" />
    </div>
  </div>
</template>
