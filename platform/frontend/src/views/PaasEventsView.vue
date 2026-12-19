<script setup>
import { computed, ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtTime, badge } from '../utils';
import DataTable from '../components/DataTable.vue';

const rows = ref([]);
const namespaces = ref([]);
const nsFilter = ref('');
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const q = nsFilter.value ? '&namespace=' + encodeURIComponent(nsFilter.value) : '';
    rows.value = await api('/api/k8s/events?limit=120' + q);
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 20000);

api('/api/k8s/namespaces').then(nss => { namespaces.value = nss; }).catch(() => {});

const summary = computed(() => `共 ${rows.value.length} 条事件 · Warning ${rows.value.filter(r => r.type === 'Warning').length}`);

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
    <select id="ev-ns" v-model="nsFilter" @change="load">
      <option value="">全部</option>
      <option v-for="n in namespaces" :key="n.name" :value="n.name">{{ n.name }}</option>
    </select>
    <span class="spacer"></span>
    <span class="card-hint">{{ summary }}</span>
  </div>
  <div class="card">
    <div class="card-body no-pad">
      <div v-if="loading" class="loading"><span class="spinner"></span>加载事件...</div>
      <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
      <DataTable v-else :columns="cols" :rows="rows" empty="暂无事件" />
    </div>
  </div>
</template>
