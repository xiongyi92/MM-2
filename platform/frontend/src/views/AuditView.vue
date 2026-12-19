<script setup>
import { ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc } from '../utils';
import DataTable from '../components/DataTable.vue';

const rows = ref([]);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    rows.value = await api('/api/audit?limit=120');
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 30000);

const cols = [
  { title: '时间', width: '150px', html: r => `<span class="muted nowrap">${esc(r.ts)}</span>` },
  { title: '用户', html: r => esc(r.user) },
  { title: '操作', html: r => `<b>${esc(r.action)}</b>` },
  { title: '对象', html: r => `<span class="mono">${esc(r.target)}</span>` },
  { title: '详情', html: r => `<span class="muted small">${esc(r.detail)}</span>` },
];
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <div v-else class="card">
    <div class="card-head">
      <div class="card-title"><span class="bar"></span>平台操作审计</div>
      <span class="card-hint">最近 {{ rows.length }} 条</span>
    </div>
    <div class="card-body no-pad">
      <DataTable :columns="cols" :rows="rows" empty="暂无操作记录" />
    </div>
  </div>
</template>
