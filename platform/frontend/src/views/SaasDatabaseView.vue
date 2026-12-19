<script setup>
import { computed, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtNum, fmtUptime, badge, progressHtml } from '../utils';
import Badge from '../components/Badge.vue';
import ProgressBar from '../components/ProgressBar.vue';
import LineChart from '../components/LineChart.vue';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';

const data = ref(null);
const trend = ref({ metrics: {} });
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    const [d, t] = await Promise.all([api('/api/saas/database'), api('/api/saas/trend?minutes=60')]);
    data.value = d;
    trend.value = t;
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 30000);

const s = computed(() => (data.value && data.value.status) || {});
const dbs = computed(() => (data.value && data.value.databases) || []);
const backups = computed(() => (data.value && data.value.backups) || []);
const connPct = computed(() => (s.value.max_connections ? s.value.threads_connected / s.value.max_connections * 100 : 0));
const metrics = computed(() => trend.value.metrics || {});

const showTables = ref(false);
const tablesDb = ref('');
const tablesRows = ref([]);

async function openTables(db) {
  try {
    tablesRows.value = await api('/api/saas/database/tables?db=' + encodeURIComponent(db));
    tablesDb.value = db;
    showTables.value = true;
  } catch (e) {
    toast(e.message, 'err');
  }
}

const showBackup = ref(false);
const backupDb = ref('');
function openBackup(db) {
  backupDb.value = db;
  showBackup.value = true;
}
async function doBackup() {
  const r = await api('/api/saas/database/backup', { method: 'POST', body: { db: backupDb.value } });
  toast(`备份完成：${r.name}（${fmtBytes(r.size)}，耗时 ${r.duration}s）`, 'ok');
  load();
}

const tableCols = [
  { title: '表名', html: r => `<b class="mono">${esc(r.name)}</b>` },
  { title: '行数（估算）', html: r => fmtNum(r.rows) },
  { title: '大小', html: r => r.size_mb.toFixed(2) + ' MB' },
  { title: '引擎', html: r => `<span class="chip">${esc(r.engine || '-')}</span>` },
  { title: '排序规则', html: r => `<span class="dim small">${esc(r.collation || '-')}</span>` },
];

const dbCols = [
  { title: '数据库', html: r => `<b class="mono">${esc(r.name)}</b> ${r.system ? '<span class="badge badge-muted">系统库</span>' : '<span class="badge badge-info">业务库</span>'}` },
  { title: '表数量', html: r => r.tables },
  { title: '占用空间', html: r => `<div class="prog-cell" style="min-width:160px">${progressHtml(Math.min(100, r.size_mb / 20 * 100))}<span>${r.size_mb.toFixed(2)} MB</span></div>` },
  {
    title: '操作', cls: 'actions',
    html: r => `<button class="btn-link" data-dbop="tables" data-db="${esc(r.name)}">查看表</button>${r.system ? '' : `<button class="btn-link" data-dbop="backup" data-db="${esc(r.name)}">立即备份</button>`}`,
  },
];

const backupCols = [
  { title: '备份文件', html: r => `<span class="mono">${esc(r.name)}</span>` },
  { title: '大小', html: r => fmtBytes(r.size) },
  { title: '备份时间', html: r => `<span class="muted">${esc(r.created_at)}</span>` },
];

function onDbTableClick(e) {
  const btn = e.target.closest('[data-dbop]');
  if (!btn) return;
  if (btn.dataset.dbop === 'tables') openTables(btn.dataset.db);
  else openBackup(btn.dataset.db);
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载数据库状态...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else>
    <div class="grid grid-4">
      <div class="card kpi">
        <div class="kpi-top">
          <span class="kpi-label">MariaDB 实例</span>
          <Badge :text="s.active === 'active' ? '运行中' : '异常'" :kind="s.active === 'active' ? 'ok' : 'err'" />
        </div>
        <div class="kpi-value" style="font-size:19px">{{ s.version || '-' }}</div>
        <div class="kpi-sub"><span>端口 <b>{{ s.port || 3306 }}</b></span><span>运行 <b>{{ fmtUptime(s.uptime) }}</b></span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">连接数</span><span class="kpi-ico" style="background:rgba(34,211,238,.13);color:#22d3ee">⇄</span></div>
        <div class="kpi-value">{{ s.threads_connected ?? '-' }}<small> / {{ s.max_connections || '-' }} 最大</small></div>
        <div class="kpi-sub" style="display:block">
          <ProgressBar :value="connPct" />
          <span style="margin-top:4px;display:block">活跃线程 <b>{{ s.threads_running ?? '-' }}</b> · 历史峰值 <b>{{ s.max_used_connections ?? '-' }}</b></span>
        </div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">查询性能</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">⚡</span></div>
        <div class="kpi-value">{{ s.qps ?? '-' }}<small> QPS</small></div>
        <div class="kpi-sub">
          <span>慢查询 <b :style="{ color: s.slow_queries ? '#fbbf24' : '#4ade80' }">{{ s.slow_queries ?? 0 }}</b></span>
          <span>表锁等待 <b>{{ s.table_locks_waited ?? 0 }}</b></span>
        </div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">存储与缓冲池</span><span class="kpi-ico" style="background:rgba(167,139,250,.15);color:#c4b5fd">⛁</span></div>
        <div class="kpi-value" style="font-size:21px">{{ fmtBytes(s.datadir_size) }}</div>
        <div class="kpi-sub" style="display:block">
          <ProgressBar :value="s.buffer_pool_used_pct" />
          <span style="margin-top:4px;display:block">InnoDB 缓冲池使用率 <b>{{ s.buffer_pool_used_pct ?? 0 }}%</b> · 打开表 <b>{{ s.open_tables ?? 0 }}</b></span>
        </div>
      </div>
    </div>

    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>连接数趋势（近 60 分钟）</div><span class="card-hint">采样间隔 30s</span></div>
        <div class="card-body">
          <LineChart :series="[{ name: '连接数', color: '#22d3ee', points: metrics.mariadb_conn || [] }]" :height="170" unit=" 个" />
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>QPS 趋势（近 60 分钟）</div><span class="card-hint">Queries 增量 / 秒</span></div>
        <div class="card-body">
          <LineChart :series="[{ name: 'QPS', color: '#a78bfa', points: metrics.mariadb_qps || [] }]" :height="170" />
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>数据库列表</div>
        <span class="card-hint">共 {{ dbs.length }} 个库</span>
      </div>
      <div class="card-body no-pad" @click="onDbTableClick">
        <DataTable :columns="dbCols" :rows="dbs" empty="暂无数据库" />
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>备份记录</div>
        <span class="card-hint">存放于主机 /data/backup/ · 共 {{ backups.length }} 份</span>
      </div>
      <div class="card-body no-pad">
        <DataTable :columns="backupCols" :rows="backups" empty="暂无备份，点击上方数据库行的「立即备份」创建" />
      </div>
    </div>
  </template>

  <Modal v-model="showTables" :title="`数据表 · ${tablesDb}`" width="780px" hide-ok cancel-text="关闭">
    <div class="card" style="box-shadow:none;border:none">
      <div class="card-body no-pad">
        <DataTable :columns="tableCols" :rows="tablesRows" empty="该库暂无表" />
      </div>
    </div>
  </Modal>

  <Modal v-model="showBackup" :title="`备份数据库 · ${backupDb}`" width="480px" ok-text="开始备份" busy-text="备份中..." :action="doBackup">
    <div style="font-size:13px;line-height:1.8">
      使用 <span class="mono">mysqldump</span> 将数据库 <b>{{ backupDb }}</b> 导出到主机 <span class="mono">/data/backup/</span> 目录。<br>
      <span class="muted small">导出过程使用 --single-transaction，不影响业务读写。</span>
    </div>
  </Modal>
</template>
