<script setup>
import { computed, ref, watch } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtTime, badge, progressHtml } from '../utils';
import DataTable from '../components/DataTable.vue';
import ProgressBar from '../components/ProgressBar.vue';

const tabs = [
  { key: 'images', label: '镜像' },
  { key: 'networks', label: '网络与子网' },
  { key: 'fips', label: '浮动 IP' },
  { key: 'routers', label: '路由' },
  { key: 'quotas', label: '配额' },
];

const tab = ref('images');
const loading = ref(true);
const error = ref('');
const rows = ref([]);
const projects = ref([]);
const quotaProj = ref('');
const quota = ref(null);
const quotaLoading = ref(false);
const quotaError = ref('');

const imageCols = [
  { title: '镜像名称', html: r => `<b>${esc(r.name)}</b><div class="dim mono" style="font-size:10.5px">${esc(String(r.id).slice(0, 8))}</div>` },
  { title: '格式', html: r => `<span class="chip">${esc(r.disk_format)}</span>` },
  { title: '大小', html: r => fmtBytes(r.size) },
  { title: '可见性', html: r => badge(r.visibility, r.visibility === 'public' ? 'cyan' : 'muted') },
  { title: '状态', html: r => badge(r.status, r.status === 'active' ? 'ok' : 'warn') },
  { title: '创建时间', html: r => `<span class="muted small">${esc(fmtTime(r.created))}</span>` },
];
const networkCols = [
  { title: '网络名称', html: r => `<b>${esc(r.name)}</b> <span class="dim mono" style="font-size:10.5px">${esc(String(r.id).slice(0, 8))}</span>` },
  { title: '状态', html: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'warn') },
  { title: '类型', html: r => `${r['router:external'] ? badge('外部网络', 'cyan') : badge('租户网络', 'info')} ${r.shared ? badge('共享', 'purple') : ''}` },
  { title: '子网', html: r => (r.subnet_detail || []).map(s => `<div><span class="mono">${esc(s.name || '-')}</span> <span class="muted">${esc(s.cidr)}</span> <span class="dim small">gw ${esc(s.gateway_ip || '-')}</span></div>`).join('') || '<span class="dim">-</span>' },
];
const fipCols = [
  { title: '浮动 IP', html: r => `<b class="mono">${esc(r.floating_ip_address)}</b>` },
  { title: '绑定固定 IP', html: r => (r.fixed_ip_address ? `<span class="mono">${esc(r.fixed_ip_address)}</span>` : '<span class="dim">未绑定</span>') },
  { title: '状态', html: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'muted') },
  { title: '项目', html: r => `<span class="chip">${esc(r.project)}</span>` },
  { title: '端口', html: r => `<span class="dim mono">${r.port_id ? esc(String(r.port_id).slice(0, 13)) + '…' : '-'}</span>` },
];
const routerCols = [
  { title: '路由名称', html: r => `<b>${esc(r.name || '-')}</b>` },
  { title: '状态', html: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'warn') },
  { title: '管理状态', html: r => (r.admin_state_up ? badge('UP', 'ok') : badge('DOWN', 'muted')) },
];

const currentCols = computed(() => {
  if (tab.value === 'images') return imageCols;
  if (tab.value === 'networks') return networkCols;
  if (tab.value === 'fips') return fipCols;
  return routerCols;
});
const currentEmpty = computed(() => ({
  images: '暂无镜像', networks: '暂无网络', fips: '暂无浮动 IP', routers: '暂无路由',
}[tab.value] || '暂无数据'));

async function loadQuota() {
  if (!quotaProj.value) return;
  quotaLoading.value = true;
  try {
    quota.value = await api('/api/iaas/quotas?project=' + encodeURIComponent(quotaProj.value));
    quotaError.value = '';
  } catch (e) {
    quotaError.value = e.message || String(e);
  } finally {
    quotaLoading.value = false;
  }
}

async function load() {
  if (tab.value === 'quotas') {
    loading.value = false;
    try {
      if (!projects.value.length) projects.value = await api('/api/iaas/projects');
      if (!quotaProj.value && projects.value.length) quotaProj.value = projects.value[0].name;
      error.value = '';
      await loadQuota();
    } catch (e) {
      error.value = e.message || String(e);
    }
    return;
  }
  try {
    const path = { images: '/api/iaas/images', networks: '/api/iaas/networks', fips: '/api/iaas/floatingips', routers: '/api/iaas/routers' }[tab.value];
    rows.value = await api(path);
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}

watch(tab, () => {
  loading.value = true;
  error.value = '';
  rows.value = [];
  quota.value = null;
  quotaError.value = '';
  load();
});

useAutoRefresh(load, 0);

const novaBars = computed(() => {
  const nv = (quota.value && quota.value.nova) || {};
  const items = [
    { used: nv.totalCoresUsed || 0, max: nv.maxTotalCores || 0, unit: 'vCPU' },
    { used: nv.totalRAMUsed || 0, max: nv.maxTotalRAMSize || 0, unit: 'MB' },
    { used: nv.totalInstancesUsed || 0, max: nv.maxTotalInstances || 0, unit: '台' },
    { used: nv.totalFloatingIpsUsed || 0, max: nv.maxTotalFloatingIps || 0, unit: '个' },
  ];
  return items.map(it => ({ ...it, pct: it.max > 0 ? it.used / it.max * 100 : 0 }));
});
const neutronKv = computed(() => {
  const nt = (quota.value && quota.value.neutron) || {};
  return [
    ['网络', nt.network], ['子网', nt.subnet], ['路由', nt.router],
    ['浮动 IP', nt.floatingip], ['端口', nt.port], ['安全组', nt.security_group],
  ].map(([k, v]) => ({ k, v: v ?? '-' }));
});
</script>

<template>
  <div class="tabs">
    <div v-for="t in tabs" :key="t.key" class="tab" :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</div>
  </div>

  <div v-if="tab !== 'quotas'">
    <div v-if="loading" class="loading"><span class="spinner"></span>加载中...</div>
    <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
    <div v-else class="card">
      <div class="card-body no-pad">
        <DataTable :columns="currentCols" :rows="rows" :empty="currentEmpty" />
      </div>
    </div>
  </div>

  <div v-else>
    <div class="toolbar">
      <label>项目</label>
      <select id="q-proj" v-model="quotaProj" @change="loadQuota">
        <option v-for="p in projects" :key="p.id || p.name" :value="p.name">{{ p.name }}</option>
      </select>
    </div>
    <div v-if="quotaError" class="banner banner-err">加载失败：{{ quotaError }}</div>
    <div v-else-if="quotaLoading && !quota" class="loading">加载配额...</div>
    <div v-else-if="quota" class="grid grid-2">
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>计算（Nova）配额</div></div>
        <div class="card-body">
          <div class="node-res" style="grid-template-columns:1fr 1fr">
            <div class="res-item" v-for="(b, i) in novaBars" :key="i">
              <div class="res-top"><span>{{ b.used }} / {{ b.max }} {{ b.unit }}</span><b>{{ b.pct.toFixed(0) }}%</b></div>
              <ProgressBar :value="b.pct" />
            </div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>网络（Neutron）配额</div></div>
        <div class="card-body">
          <dl class="kv">
            <template v-for="item in neutronKv" :key="item.k">
              <dt>{{ item.k }}</dt><dd>{{ item.v }}</dd>
            </template>
          </dl>
        </div>
      </div>
    </div>
  </div>
</template>
