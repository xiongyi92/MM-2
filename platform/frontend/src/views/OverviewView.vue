<script setup>
import { computed, ref } from 'vue';
import { api } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtTime, fmtUptime, progressHtml, runBadge, sevKind, badge } from '../utils';
import Gauge from '../components/Gauge.vue';
import ProgressBar from '../components/ProgressBar.vue';
import DataTable from '../components/DataTable.vue';

const data = ref(null);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    data.value = await api('/api/overview');
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 20000);

const ia = computed(() => (data.value && data.value.iaas) || {});
const k8 = computed(() => (data.value && data.value.k8s) || {});
const sa = computed(() => (data.value && data.value.saas) || {});
const mo = computed(() => (data.value && data.value.monitor) || {});
const al = computed(() => (data.value && data.value.alerts) || {});
const host = computed(() => (data.value && data.value.host) || {});
const md = computed(() => sa.value.mariadb || {});
const mc = computed(() => sa.value.memcached || {});
const rmq = computed(() => sa.value.rabbitmq || {});
const runs = computed(() => (data.value && data.value.runs) || []);

const nodeCols = [
  { title: '节点', html: n => `<b>${esc(n.name)}</b> ${(n.roles || []).map(r => `<span class="tag-role">${esc(r)}</span>`).join(' ')}` },
  { title: '状态', html: n => (n.ready ? badge('Ready', 'ok') : badge('NotReady', 'err')) },
  { title: 'CPU 使用', html: n => `<div class="prog-cell">${progressHtml(n.cpu_pct)}<span>${n.cpu_pct}%</span></div>` },
  { title: '内存使用', html: n => `<div class="prog-cell">${progressHtml(n.mem_pct)}<span>${n.mem_pct}%</span></div>` },
];

const runCols = [
  { title: '流水线', html: r => `<b>${esc(r.pipeline_name)}</b> <span class="badge badge-${r.type === 'upgrade' ? 'purple' : 'info'}">${r.type === 'upgrade' ? '升级' : '部署'}</span>` },
  { title: '应用', html: r => `<span class="mono">${esc(r.namespace)}/${esc(r.app)}</span>` },
  { title: '状态', html: r => runBadge(r.status) },
  { title: '开始时间', html: r => `<span class="muted">${esc(fmtTime(r.started_at))}</span>` },
];

const hostDiskRoot = computed(() => (host.value.disk && host.value.disk['/']) || {});
const hostDiskData = computed(() => (host.value.disk && host.value.disk['/data']) || {});
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>正在加载全局数据...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else>
    <div class="grid grid-4">
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">I 层 · 计算资源（OpenStack）</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">▣</span></div>
        <div class="kpi-value">
          <template v-if="ia.error">—</template>
          <template v-else>{{ ia.servers_active || 0 }}<small> / {{ ia.servers_total || 0 }} 台运行</small></template>
        </div>
        <div class="kpi-sub">
          <span v-if="ia.error" style="color:#f87171">{{ ia.error }}</span>
          <template v-else>
            <span>vCPU <b>{{ ia.vcpus_used || 0 }}</b>/{{ ia.vcpus || 0 }}</span>
            <span>内存 <b>{{ ((ia.mem_used_mb || 0) / 1024).toFixed(1) }}</b>/{{ ((ia.mem_mb || 0) / 1024).toFixed(0) }} GB</span>
            <span>磁盘 <b>{{ ia.disk_used_gb || 0 }}</b>/{{ ia.disk_gb || 0 }} GB</span>
          </template>
        </div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">P 层 · 容器平台（Kubernetes）</span><span class="kpi-ico" style="background:rgba(34,211,238,.14);color:#22d3ee">⬢</span></div>
        <div class="kpi-value">
          <template v-if="k8.error">—</template>
          <template v-else>{{ k8.nodes_ready || 0 }}<small> / {{ k8.nodes || 0 }} 节点就绪</small></template>
        </div>
        <div class="kpi-sub">
          <span v-if="k8.error" style="color:#f87171">{{ k8.error }}</span>
          <template v-else>
            <span>Pod <b>{{ k8.pods_running || 0 }}</b>/{{ k8.pods || 0 }} Running</span>
            <span>Deployment <b>{{ k8.deployments || 0 }}</b></span>
            <span>Namespace <b>{{ k8.namespaces || 0 }}</b></span>
          </template>
        </div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">S 层 · 服务与中间件</span><span class="kpi-ico" style="background:rgba(167,139,250,.15);color:#c4b5fd">⛁</span></div>
        <div class="kpi-value">
          <template v-if="sa.error">—</template>
          <template v-else>{{ sa.services_active || 0 }}<small> / {{ sa.services_total || 0 }} 服务正常</small></template>
        </div>
        <div class="kpi-sub">
          <span v-if="sa.error" style="color:#f87171">{{ sa.error }}</span>
          <template v-else>
            <span>MariaDB 连接 <b>{{ md.threads_connected ?? '-' }}</b> · QPS <b>{{ md.qps ?? '-' }}</b></span>
            <span>RabbitMQ 队列 <b>{{ rmq.queues ?? '-' }}</b> · 消息 <b>{{ rmq.messages ?? '-' }}</b></span>
            <span>Memcached 命中 <b>{{ mc.hit_rate ?? '-' }}%</b></span>
          </template>
        </div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">监控与告警</span><span class="kpi-ico" style="background:rgba(245,158,11,.15);color:#fbbf24">⚠</span></div>
        <div class="kpi-value" :style="{ color: al.active ? '#f87171' : '#4ade80' }">{{ al.active || 0 }}<small> 条活跃告警</small></div>
        <div class="kpi-sub">
          <span v-if="mo.error" style="color:#f87171">{{ mo.error }}</span>
          <template v-else>
            <span>抓取目标 <b>{{ mo.targets_up || 0 }}</b>/{{ mo.targets || 0 }} UP</span>
            <span>告警规则 <b>{{ mo.rules || 0 }}</b> 条</span>
            <span>静默 <b>{{ al.silenced || 0 }}</b> 条</span>
          </template>
        </div>
      </div>
    </div>

    <div v-if="host.error" class="card" style="margin-bottom:16px">
      <div class="card-body"><div class="banner banner-err mb-0">主机 Agent 不可用：{{ host.error }}</div></div>
    </div>
    <div v-else class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>物理主机 {{ host.hostname || '' }}</div>
        <span class="card-hint">
          {{ host.os || '' }} · 内核 {{ host.kernel || '' }} · {{ host.cpu_model || '' }} · {{ host.cpu_count || '-' }} 核 ·
          负载 {{ host.load ? host.load['1'] : '-' }} / {{ host.load ? host.load['5'] : '-' }} / {{ host.load ? host.load['15'] : '-' }} ·
          已运行 {{ fmtUptime(host.uptime_seconds) }}
        </span>
      </div>
      <div class="card-body">
        <div class="gauges" style="justify-content:space-between">
          <Gauge :value="host.cpu_percent" label="CPU 使用率" :sub="`${host.cpu_count || '-'} 核 · 负载 ${host.load ? host.load['1'] : '-'}`" />
          <Gauge :value="host.mem ? host.mem.percent : 0" label="内存使用率" :sub="`${fmtBytes(host.mem ? host.mem.used : 0)} / ${fmtBytes(host.mem ? host.mem.total : 0)}`" />
          <Gauge :value="hostDiskRoot.percent || 0" label="根分区 /" :sub="`${fmtBytes(hostDiskRoot.used || 0)} / ${fmtBytes(hostDiskRoot.total || 0)}`" />
          <Gauge :value="hostDiskData.percent || 0" label="数据分区 /data" :sub="`${fmtBytes(hostDiskData.used || 0)} / ${fmtBytes(hostDiskData.total || 0)}`" />
          <Gauge :value="host.swap ? host.swap.percent : 0" label="Swap" :sub="`${fmtBytes(host.swap ? host.swap.used : 0)} / ${fmtBytes(host.swap ? host.swap.total : 0)}`" />
        </div>
      </div>
    </div>

    <div class="grid grid-2-1">
      <div class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>Kubernetes 节点状态</div>
          <router-link class="btn btn-ghost btn-sm" to="/paas/nodes">查看详情 →</router-link>
        </div>
        <div class="card-body no-pad">
          <div v-if="k8.error" class="banner banner-err mb-0">{{ k8.error }}</div>
          <DataTable v-else :columns="nodeCols" :rows="k8.nodes_detail || []" empty="暂无节点" />
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#f87171,#f59e0b)"></span>活跃告警</div>
          <router-link class="btn btn-ghost btn-sm" to="/alerts">告警管理 →</router-link>
        </div>
        <div class="card-body" style="max-height:260px;overflow-y:auto">
          <template v-if="al.list && al.list.length">
            <div class="alert-item" v-for="(a, i) in al.list" :key="i">
              <span class="sev" :class="'sev-' + sevKind(a.severity)"></span>
              <div style="flex:1;min-width:0">
                <div class="a-name">{{ a.alertname }}</div>
                <div class="a-meta">{{ a.instance || '' }}{{ a.summary ? ' · ' + a.summary : '' }}</div>
              </div>
              <span class="a-time">{{ fmtTime(a.startsAt) }}</span>
            </div>
          </template>
          <div v-else class="empty"><span class="empty-ico">✓</span>当前无活跃告警</div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>最近流水线运行</div>
        <router-link class="btn btn-ghost btn-sm" to="/pipelines">流水线 →</router-link>
      </div>
      <div class="card-body no-pad">
        <DataTable :columns="runCols" :rows="runs" empty="暂无流水线运行记录" />
      </div>
    </div>
  </template>
</template>
