<script setup>
import { ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import ProgressBar from '../components/ProgressBar.vue';
import Badge from '../components/Badge.vue';

const nodes = ref([]);
const namespaces = ref([]);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const [n, ns] = await Promise.all([api('/api/k8s/nodes'), api('/api/k8s/namespaces')]);
    nodes.value = n;
    namespaces.value = ns;
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 15000);
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载节点信息...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else>
    <div class="grid grid-3" style="margin-bottom:16px">
      <div v-for="n in nodes" :key="n.name" class="card node-card">
        <div class="node-head">
          <div>
            <div class="node-name">
              {{ n.name }}
              <span class="tag-role" v-for="r in n.roles" :key="r">{{ r }}</span>
            </div>
            <div class="node-meta">{{ n.ip }} · {{ n.version }} · {{ n.arch || '' }} · {{ n.os || '' }}</div>
          </div>
          <Badge :text="n.ready ? 'Ready' : 'NotReady'" :kind="n.ready ? 'ok' : 'err'" />
        </div>
        <div class="node-res">
          <div class="res-item">
            <div class="res-top"><span>CPU 使用</span><b>{{ n.cpu_used }} / {{ n.cpu_alloc }} 核</b></div>
            <ProgressBar :value="n.cpu_pct" />
          </div>
          <div class="res-item">
            <div class="res-top"><span>内存使用</span><b>{{ (n.mem_used / 1073741824).toFixed(2) }} / {{ (n.mem_alloc / 1073741824).toFixed(1) }} GB</b></div>
            <ProgressBar :value="n.mem_pct" />
          </div>
        </div>
        <div class="node-meta" style="margin-top:11px">Pod 容量 {{ n.pods_capacity || '-' }} · 已运行 {{ n.created }}</div>
      </div>
      <div v-if="!nodes.length" class="empty">暂无节点</div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>命名空间</div>
        <span class="card-hint">共 {{ namespaces.length }} 个</span>
      </div>
      <div class="card-body">
        <span class="chip" style="margin:3px 6px 3px 0" v-for="n in namespaces" :key="n.name">
          {{ n.name }} <span v-if="n.status !== 'Active'" class="dim">({{ n.status }})</span>
        </span>
      </div>
    </div>
  </template>
</template>
