<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { api, saveBlob, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtNum, fmtUptime, progressHtml } from '../utils';
import Badge from '../components/Badge.vue';
import ProgressBar from '../components/ProgressBar.vue';
import LineChart from '../components/LineChart.vue';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';

const tab = ref('overview');

/* ==================== 概览 ==================== */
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
    html: r => `<button class="btn-link" data-dbop="tables" data-db="${esc(r.name)}">查看表</button><button class="btn-link" data-dbop="query" data-db="${esc(r.name)}">查询数据</button>${r.system ? '' : `<button class="btn-link" data-dbop="backup" data-db="${esc(r.name)}">立即备份</button>`}`,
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
  else if (btn.dataset.dbop === 'query') { qForm.db = btn.dataset.db; tab.value = 'query'; }
  else openBackup(btn.dataset.db);
}

/* ==================== 数据查询 ==================== */
const qForm = reactive({ db: '', sql: 'SHOW TABLES', limit: 200 });
const qBusy = ref(false);
const qExporting = ref(false);
const qErr = ref('');
const qRes = ref(null);          // {db, columns, rows, rowcount, truncated, elapsed_ms, limit, sql}
const SQL_SAMPLES = [
  { label: 'SHOW TABLES', sql: 'SHOW TABLES', needDb: true },
  { label: 'SHOW DATABASES', sql: 'SHOW DATABASES' },
  { label: 'SELECT user,host,plugin FROM mysql.user', sql: 'SELECT user, host, plugin FROM mysql.user', db: 'mysql' },
  { label: 'SHOW TABLE STATUS', sql: 'SHOW TABLE STATUS', needDb: true },
  { label: 'SHOW GLOBAL STATUS (连接/查询)', sql: "SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected','Threads_running','Queries','Slow_queries','Uptime')" },
  { label: 'PROCESSLIST（当前会话）', sql: 'SELECT id, user, host, db, command, time, state, LEFT(info, 80) AS info FROM information_schema.processlist ORDER BY time DESC' },
];
function defaultDb() {
  if (qForm.db) return qForm.db;
  const b = dbs.value.find(d => !d.system) || dbs.value[0];
  return b ? b.name : 'mysql';
}
async function runQuery() {
  if (qBusy.value) return;
  const db = defaultDb();
  const sql = (qForm.sql || '').trim();
  if (!sql) { toast('请输入 SQL 语句', 'warn'); return; }
  qBusy.value = true; qErr.value = '';
  try {
    const limit = parseInt(qForm.limit, 10);
    const r = await api('/api/saas/database/query', { method: 'POST', body: { db, sql, limit: isNaN(limit) ? 200 : limit } });
    qRes.value = r;
  } catch (e) {
    qErr.value = e.message || String(e);
    qRes.value = null;
  } finally { qBusy.value = false; }
}
async function exportCsv() {
  if (qExporting.value) return;
  const sql = (qRes.value && qRes.value.sql) || (qForm.sql || '').trim();
  if (!sql) { toast('请先执行查询', 'warn'); return; }
  const db = (qRes.value && qRes.value.db) || defaultDb();
  qExporting.value = true;
  try {
    const limit = parseInt(qForm.limit, 10);
    const exportLimit = isNaN(limit) ? 5000 : Math.min(5000, Math.max(1, limit));
    const r = await api('/api/saas/database/export', { method: 'POST', body: { db, sql, limit: exportLimit } });
    saveBlob(new Blob(['\ufeff' + r.csv], { type: 'text/csv;charset=utf-8' }), r.filename || 'query.csv');
    toast(`已导出 ${r.rowcount} 行到 ${r.filename}${r.truncated ? '（达到上限，结果已截断）' : ''}`, 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); } finally { qExporting.value = false; }
}
function useSample(sm) {
  if (sm.db) qForm.db = sm.db;
  else if (sm.needDb) qForm.db = defaultDb();
  qForm.sql = sm.sql;
  if (sm.needDb || sm.db) runQuery();
}
function cellText(v) { return v === null || v === undefined ? '' : String(v); }
/* ---- 查询结果单元格：长文本省略 + 点击查看详情（支持 JSON 格式化/复制）---- */
const cellModal = ref(false);
const cellDetail = reactive({ col: '', row: 0, raw: '', isJson: false });
const cellView = ref('pretty');           // pretty | raw
function isLongCell(v) { return cellText(v).length > 26 || cellText(v).includes('\n'); }
function looksJson(v) {
  const t = cellText(v).trim();
  if (!((t.startsWith('{') && t.endsWith('}')) || (t.startsWith('[') && t.endsWith(']')))) return false;
  try { JSON.parse(t); return true; } catch (e) { return false; }
}
function openCell(col, ri, v) {
  const raw = cellText(v);
  cellDetail.col = col || '';
  cellDetail.row = ri + 1;
  cellDetail.raw = raw;
  cellDetail.isJson = looksJson(raw);
  cellView.value = 'pretty';
  cellModal.value = true;
}
const cellDisplay = computed(() => {
  if (!cellDetail.isJson || cellView.value === 'raw') return cellDetail.raw;
  try { return JSON.stringify(JSON.parse(cellDetail.raw), null, 2); } catch (e) { return cellDetail.raw; }
});
async function copyCell() {
  try { await navigator.clipboard.writeText(cellDisplay.value); toast('已复制到剪贴板', 'ok'); }
  catch (e) { toast('复制失败，请手动选择文本', 'warn'); }
}
function sqlKeydown(e) {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); runQuery(); }
}

/* ==================== 变量配置 ==================== */
const vLoading = ref(false);
const vErr = ref('');
const vData = ref(null);          // {dynamic, groups, slow_queries, queries}
const vEdit = reactive({});       // name -> 新值
const vSaving = ref('');
async function loadVars() {
  vLoading.value = true; vErr.value = '';
  try {
    const r = await api('/api/saas/database/variables');
    vData.value = r;
    Object.keys(vEdit).forEach(k => delete vEdit[k]);
    (r.dynamic || []).forEach(d => { vEdit[d.name] = d.value; });
  } catch (e) { vErr.value = e.message || String(e); } finally { vLoading.value = false; }
}
function vDirty(d) { return String(vEdit[d.name] ?? '') !== String(d.value ?? ''); }
async function saveVar(d) {
  const val = vEdit[d.name];
  if (val === '' || val === null || val === undefined) { toast('请输入变量值', 'warn'); return; }
  vSaving.value = d.name;
  try {
    const r = await api('/api/saas/database/variables', { method: 'POST', body: { name: d.name, value: val } });
    toast(`${r.name} 已设置为 ${r.value}` + (r.persisted ? '（已持久化到 /etc/my.cnf.d/cloudops-dynamic.cnf）' : '（仅当前运行期生效）'), 'ok');
    await loadVars();
  } catch (e) { toast(e.message || String(e), 'err'); } finally { vSaving.value = ''; }
}
async function resetVarRow(d) { vEdit[d.name] = d.value; }
const VAR_LABELS = {
  max_connections: '最大连接数', slow_query_log: '慢查询日志开关', long_query_time: '慢查询阈值（秒）', max_allowed_packet: '最大数据包（字节）',
  wait_timeout: '空闲连接超时（秒）', interactive_timeout: '交互连接超时（秒）', innodb_buffer_pool_size: 'InnoDB 缓冲池（字节）',
  innodb_lock_wait_timeout: 'InnoDB 锁等待超时（秒）', innodb_io_capacity: 'InnoDB IOPS 上限', max_heap_table_size: '内存临时表上限（字节）',
  tmp_table_size: '内部临时表上限（字节）', table_open_cache: '表缓存数量', sort_buffer_size: '排序缓冲区（字节）', join_buffer_size: '连接缓冲区（字节）',
  query_cache_type: '查询缓存类型', log_slow_admin_statements: '记录慢管理语句', log_queries_not_using_indexes: '记录未用索引的查询', general_log: '通用日志开关',
};
const VAR_GROUP_LABELS = { connections: '连接与线程', performance: '性能与缓存', logging: '日志', character: '字符集与排序规则', network: '网络' };
const varRows = computed(() => (vData.value && vData.value.dynamic) || []);
const varGroups = computed(() => Object.entries((vData.value && vData.value.groups) || {}));

/* ==================== 数据库日志 ==================== */
const LOG_TYPES = [
  { k: 'error', l: '错误日志' },
  { k: 'slow', l: '慢查询日志' },
  { k: 'general', l: '通用查询日志' },
];
const lForm = reactive({ type: 'error', lines: 200 });
const lLoading = ref(false);
const lErr = ref('');
const lData = ref(null);          // {type, path, enabled, exists, lines:[], requested, size, slow_queries, datadir, updated_at}
let lTimer = null;
async function loadLogs() {
  lLoading.value = true; lErr.value = '';
  try {
    lData.value = await api(`/api/saas/database/logs?type=${lForm.type}&lines=${lForm.lines}`);
  } catch (e) { lErr.value = e.message || String(e); } finally { lLoading.value = false; }
}
function switchLogType(t) {
  lForm.type = t;
  lData.value = null;
  loadLogs();
}
const showSlowToggle = ref(false);
const slowAction = computed(() => (lData.value && lData.value.enabled ? 'disable' : 'enable'));
async function doSlowToggle() {
  const r = await api('/api/saas/database/logs/slow-log', { method: 'POST', body: { action: slowAction.value } });
  toast(r.action === 'enable' ? '已开启慢查询日志（SET GLOBAL slow_query_log = ON）' : '已关闭慢查询日志', 'ok');
  await loadLogs();
}
async function doFlushLogs() {
  const r = await api('/api/saas/database/logs/flush', { method: 'POST', body: {} });
  toast(`已刷新日志文件（${r.time || ''}）`, 'ok');
  await loadLogs();
}
function lineClass(t) {
  if (/\b(ERROR|FATAL|PANIC|Error)\b|\[ERROR\]/.test(t)) return 'err';
  if (/\b(WARNING|Warning)\b|\[Warning\]/.test(t)) return 'warn';
  return '';
}
const logLines = computed(() => (lData.value && lData.value.lines) || []);
const logFileLabel = computed(() => {
  const p = (lData.value && lData.value.path) || '';
  const m = p.match(/[^/\\]+$/);
  return m ? m[0] : p;
});

/* 切换 Tab 时按需加载 */
function switchTab(k) {
  tab.value = k;
  if (k === 'variables' && !vData.value && !vLoading.value) loadVars();
  if (k === 'logs' && !lData.value && !lLoading.value) loadLogs();
  if (k === 'logs' && !lTimer) lTimer = setInterval(() => { if (tab.value === 'logs' && !lLoading.value) loadLogs(); }, 15000);
  if (k !== 'logs' && lTimer) { clearInterval(lTimer); lTimer = null; }
}
onMounted(async () => {
  await load();
  if (!qForm.db) {
    const b = dbs.value.find(d => !d.system) || dbs.value[0];
    if (b) qForm.db = b.name;
  }
});
watch(() => qForm.db, (v) => { if (v && !qForm.sql.trim()) qForm.sql = 'SHOW TABLES'; });
</script>

<template>
  <div class="tabs">
    <div class="tab" :class="{ active: tab === 'overview' }" data-dbtab="overview" @click="switchTab('overview')">概览与备份</div>
    <div class="tab" :class="{ active: tab === 'query' }" data-dbtab="query" @click="switchTab('query')">数据查询</div>
    <div class="tab" :class="{ active: tab === 'variables' }" data-dbtab="variables" @click="switchTab('variables')">变量配置</div>
    <div class="tab" :class="{ active: tab === 'logs' }" data-dbtab="logs" @click="switchTab('logs')">数据库日志</div>
  </div>

  <!-- ==================== 概览 ==================== -->
  <template v-if="tab === 'overview'">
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
  </template>

  <!-- ==================== 数据查询 ==================== -->
  <template v-else-if="tab === 'query'">
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>SQL 查询</div>
        <span class="card-hint">只读查询（仅允许 SELECT / WITH / SHOW），Ctrl + Enter 执行</span>
      </div>
      <div class="card-body">
        <div class="toolbar" style="margin-bottom:10px">
          <label>数据库</label>
          <select id="q-db" v-model="qForm.db">
            <option v-for="d in dbs" :key="d.name" :value="d.name">{{ d.name }}{{ d.system ? '（系统）' : '' }}</option>
            <option v-if="!dbs.some(d => d.name === qForm.db)" :value="qForm.db">{{ qForm.db }}</option>
          </select>
          <label>最大行数</label>
          <input id="q-limit" type="number" min="1" max="2000" v-model="qForm.limit" style="width:86px">
          <span class="spacer"></span>
          <button class="btn btn-primary" id="btn-q-run" :disabled="qBusy" @click="runQuery">{{ qBusy ? '执行中...' : '▶ 执行 (Ctrl+Enter)' }}</button>
          <button class="btn" id="btn-q-export" :disabled="qExporting || !qForm.sql.trim()" @click="exportCsv">{{ qExporting ? '导出中...' : '⬇ 导出 CSV' }}</button>
        </div>
        <textarea id="q-sql" class="sql-editor" v-model="qForm.sql" spellcheck="false" placeholder="输入 SQL，例如：SELECT * FROM mysql.user LIMIT 20" @keydown="sqlKeydown"></textarea>
        <div class="sql-hint">
          <span class="dim small" style="line-height:27px">示例：</span>
          <button v-for="sm in SQL_SAMPLES" :key="sm.label" class="btn btn-sm" @click="useSample(sm)">{{ sm.label }}</button>
        </div>
      </div>
    </div>

    <div v-if="qErr" class="banner banner-err" id="q-error">✕ 查询失败：{{ qErr }}</div>

    <div v-if="qRes" class="card" id="q-result">
      <div class="card-head">
        <div class="card-title"><span class="bar"></span>查询结果 <span class="chip mono">{{ qRes.db }}</span></div>
        <div class="card-hint">
          <span class="result-meta" style="margin:0">
            <span>返回 <b>{{ qRes.rowcount }}</b> 行 / <b>{{ (qRes.columns || []).length }}</b> 列</span>
            <span>耗时 <b>{{ qRes.elapsed_ms }} ms</b></span>
            <span>行数上限 <b>{{ qRes.limit }}</b></span>
            <span v-if="qRes.truncated" class="badge badge-warn">结果已截断</span>
          </span>
        </div>
      </div>
      <div class="card-hint" style="padding:8px 14px 0;font-size:11.5px">
        <span class="dim">提示：单元格内容过长时单行省略，点击单元格可查看完整内容（JSON 自动格式化 / 一键复制）。</span>
      </div>
      <div class="card-body no-pad table-wrap qr-scroll" style="max-height:560px;overflow:auto">
        <table class="tbl qr-table" v-if="(qRes.columns || []).length">
          <thead><tr><th class="qr-idx">#</th><th v-for="c in qRes.columns" :key="c" :title="c"><span class="mono">{{ c }}</span></th></tr></thead>
          <tbody>
            <tr v-for="(row, ri) in qRes.rows" :key="ri">
              <td class="dim mono qr-idx">{{ ri + 1 }}</td>
              <td v-for="(v, ci) in row" :key="ci" :title="cellText(v)">
                <span v-if="v === null || v === undefined" class="dim mono">NULL</span>
                <button v-else class="qr-cell" :class="{ 'qr-cell-long': isLongCell(v) }" @click="openCell(qRes.columns[ci], ri, v)">
                  <span class="mono">{{ cellText(v) }}</span>
                  <span v-if="isLongCell(v)" class="qr-expand" title="查看完整内容">⤢</span>
                </button>
              </td>
            </tr>
            <tr v-if="!qRes.rows.length"><td :colspan="(qRes.columns || []).length + 1" class="empty">查询成功，无数据行返回</td></tr>
          </tbody>
        </table>
        <div v-else class="empty">语句执行成功，无结果集返回（影响 {{ qRes.rowcount }} 行）</div>
      </div>
    </div>

    <div v-else-if="!qErr" class="card"><div class="empty"><span class="empty-ico">⛁</span>选择数据库并输入 SQL 后点击「执行」，结果将以表格展示，可一键导出 CSV</div></div>

    <!-- 单元格完整内容弹窗 -->
    <Modal v-model="cellModal" :title="`单元格详情 · ${cellDetail.col}（第 ${cellDetail.row} 行）`" width="860px" hide-ok cancel-text="关闭">
      <div class="toolbar" style="margin-bottom:10px">
        <span class="chip mono">{{ cellDetail.col }}</span>
        <span class="dim small">{{ cellDisplay.length }} 字符</span>
        <span v-if="cellDetail.isJson" class="badge badge-purple">JSON</span>
        <span class="spacer"></span>
        <button v-if="cellDetail.isJson" class="btn btn-sm" :class="{ 'btn-primary': cellView === 'pretty' }" @click="cellView = 'pretty'">格式化</button>
        <button v-if="cellDetail.isJson" class="btn btn-sm" :class="{ 'btn-primary': cellView === 'raw' }" @click="cellView = 'raw'">原始</button>
        <button class="btn btn-sm" @click="copyCell">⧉ 复制</button>
      </div>
      <pre class="code-block qr-detail">{{ cellDisplay }}</pre>
    </Modal>
  </template>

  <!-- ==================== 变量配置 ==================== -->
  <template v-else-if="tab === 'variables'">
    <div class="toolbar">
      <span class="muted small">在线查看与修改 MariaDB 全局变量（<code>SET GLOBAL</code> 立即生效，并写入 <code>/etc/my.cnf.d/cloudops-dynamic.cnf</code> 持久化）。仅允许修改白名单内的安全变量。</span>
      <span class="spacer"></span>
      <button class="btn" :disabled="vLoading" @click="loadVars">↻ 刷新</button>
    </div>
    <div v-if="vErr" class="banner banner-err">加载失败：{{ vErr }}</div>
    <div v-if="vLoading && !vData" class="loading"><span class="spinner"></span>加载变量...</div>
    <template v-else-if="vData">
      <div class="grid grid-4" style="margin-bottom:16px">
        <div class="card kpi"><div class="kpi-top"><span class="kpi-label">累计查询数</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">Q</span></div><div class="kpi-value" style="font-size:22px">{{ fmtNum(vData.queries) }}</div><div class="kpi-sub">Queries 状态值</div></div>
        <div class="card kpi"><div class="kpi-top"><span class="kpi-label">慢查询数</span><span class="kpi-ico" style="background:rgba(245,158,11,.15);color:#fbbf24">⏱</span></div><div class="kpi-value" style="font-size:22px">{{ vData.slow_queries }}</div><div class="kpi-sub">慢查询日志：<b>{{ vEdit.slow_query_log || '-' }}</b></div></div>
        <div class="card kpi"><div class="kpi-top"><span class="kpi-label">最大连接数</span><span class="kpi-ico" style="background:rgba(34,211,238,.13);color:#22d3ee">⇄</span></div><div class="kpi-value" style="font-size:22px">{{ vEdit.max_connections || '-' }}</div><div class="kpi-sub">max_connections</div></div>
        <div class="card kpi"><div class="kpi-top"><span class="kpi-label">慢查询阈值</span><span class="kpi-ico" style="background:rgba(167,139,250,.15);color:#c4b5fd">s</span></div><div class="kpi-value" style="font-size:22px">{{ vEdit.long_query_time ?? '-' }}<small> 秒</small></div><div class="kpi-sub">long_query_time</div></div>
      </div>

      <section class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>可动态调整变量</div>
          <span class="card-hint">共 {{ varRows.length }} 项 · 修改后点击「保存」立即生效</span>
        </div>
        <div class="card-body no-pad table-wrap">
          <table class="tbl">
            <thead><tr><th>变量名</th><th>说明</th><th>当前值</th><th>新值</th><th style="width:150px">操作</th></tr></thead>
            <tbody>
              <tr v-for="d in varRows" :key="d.name" :data-var="d.name">
                <td><b class="mono">{{ d.name }}</b><div class="dim small">{{ d.type }}<template v-if="d.min !== null && d.min !== undefined"> · {{ d.min }} ~ {{ d.max }}</template></div></td>
                <td class="muted small">{{ VAR_LABELS[d.name] || '-' }}</td>
                <td class="mono">{{ d.value }}</td>
                <td>
                  <select v-if="d.type === 'enum'" v-model="vEdit[d.name]" :data-var-input="d.name" style="width:130px">
                    <option v-for="o in d.options" :key="o" :value="o">{{ o }}</option>
                  </select>
                  <input v-else-if="d.type === 'int'" type="number" step="1" :min="d.min" :max="d.max" v-model="vEdit[d.name]" :data-var-input="d.name" style="width:150px">
                  <input v-else type="number" step="0.1" :min="d.min" :max="d.max" v-model="vEdit[d.name]" :data-var-input="d.name" style="width:150px">
                  <div v-if="(d.max || 0) >= 1048576" class="dim small">{{ fmtBytes(Number(vEdit[d.name]) || 0) }}{{ d.name === 'innodb_buffer_pool_size' ? '' : '' }}</div>
                  <div v-else-if="d.max !== null && d.max !== undefined && d.max >= 3600" class="dim small">{{ fmtUptime(Number(vEdit[d.name]) || 0) }}</div>
                </td>
                <td>
                  <div class="actions">
                    <button class="btn btn-primary btn-sm" :data-var-save="d.name" :disabled="!vDirty(d) || vSaving === d.name" @click="saveVar(d)">{{ vSaving === d.name ? '保存中' : '保存' }}</button>
                    <button class="btn btn-sm" v-if="vDirty(d)" @click="resetVarRow(d)">还原</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="grid grid-2">
        <section v-for="[g, kv] in varGroups" :key="g" class="card">
          <div class="card-head"><div class="card-title"><span class="bar"></span>{{ VAR_GROUP_LABELS[g] || g }} <span class="dim mono small">{{ g }}</span></div></div>
          <div class="card-body">
            <dl class="kv">
              <template v-for="(v, k) in kv" :key="k"><dt class="mono" style="font-size:11.5px">{{ k }}</dt><dd class="mono">{{ v === '' ? '-' : v }}</dd></template>
            </dl>
          </div>
        </section>
      </div>
    </template>
  </template>

  <!-- ==================== 数据库日志 ==================== -->
  <template v-else-if="tab === 'logs'">
    <div class="toolbar">
      <div class="flex" style="gap:4px">
        <button v-for="lt in LOG_TYPES" :key="lt.k" class="btn btn-sm" :class="{ 'btn-primary': lForm.type === lt.k }" :data-log-type="lt.k" @click="switchLogType(lt.k)">{{ lt.l }}</button>
      </div>
      <label>显示行数</label>
      <select v-model.number="lForm.lines" @change="loadLogs">
        <option :value="100">最近 100 行</option><option :value="200">最近 200 行</option><option :value="500">最近 500 行</option>
        <option :value="1000">最近 1000 行</option><option :value="2000">最近 2000 行</option>
      </select>
      <button class="btn btn-sm" :disabled="lLoading" @click="loadLogs">↻ 刷新</button>
      <span class="spacer"></span>
      <template v-if="lForm.type === 'slow' && lData">
        <button class="btn btn-sm" :class="lData.enabled ? 'btn-danger' : 'btn-primary'" id="btn-slowlog" @click="showSlowToggle = true">{{ lData.enabled ? '关闭慢查询日志' : '开启慢查询日志' }}</button>
      </template>
      <button class="btn btn-sm" id="btn-flush-logs" @click="doFlushLogs">FLUSH LOGS（切分日志文件）</button>
    </div>

    <div v-if="lErr" class="banner banner-err">加载日志失败：{{ lErr }}</div>
    <template v-if="lData">
      <div class="card" style="margin-bottom:14px">
        <div class="card-body" style="padding-top:14px">
          <div class="flex flex-wrap" style="gap:8px 18px">
            <span class="badge" :class="lData.enabled ? 'badge-ok' : 'badge-muted'" id="log-enabled">{{ lData.enabled ? '日志已开启' : '日志未开启' }}</span>
            <span class="small muted">类型：<b>{{ (LOG_TYPES.find(x => x.k === lData.type) || {}).l }}</b></span>
            <span class="small muted">文件：<code class="mono">{{ lData.path }}</code></span>
            <span class="small muted">大小：<b>{{ fmtBytes(lData.size) }}</b></span>
            <span class="small muted">数据目录：<code class="mono">{{ lData.datadir }}</code></span>
            <span class="small muted">慢查询累计：<b>{{ lData.slow_queries }}</b></span>
            <span class="small dim" style="margin-left:auto">刷新于 {{ lData.updated_at }} · 每 15 秒自动刷新</span>
          </div>
        </div>
      </div>

      <div v-if="lForm.type !== 'error' && !lData.enabled" class="banner banner-warn">
        {{ lForm.type === 'slow' ? '慢查询日志当前未开启，日志文件中可能没有新记录。可点击右上角「开启慢查询日志」动态启用（slow_query_log = ON）。' : '通用查询日志当前未开启（general_log = OFF）。可在「变量配置」中将 general_log 设置为 ON 后查看。' }}
      </div>

      <div v-if="lLoading" class="loading"><span class="spinner"></span>读取日志文件...</div>
      <div v-else-if="!lData.exists" class="banner banner-info" id="log-no-file">
        日志文件尚不存在：<code>{{ lData.path }}</code>。{{ lForm.type === 'error' ? 'MariaDB 可能尚未写入错误日志。' : '开启对应日志并产生记录后即可在此查看。' }}
      </div>
      <div v-else-if="!logLines.length" class="card"><div class="empty"><span class="empty-ico">☰</span>日志文件为空（{{ logFileLabel }}）</div></div>
      <div v-else class="code-lines" id="log-lines">
        <div v-for="(ln, i) in logLines" :key="i" class="code-line" :class="lineClass(ln)">
          <span class="ln">{{ i + 1 }}</span><span class="tx">{{ ln }}</span>
        </div>
      </div>
      <div v-if="logLines.length" class="dim small" style="margin-top:6px">显示 {{ logLines.length }} 行（文件末尾最近内容，倒序读取自文件尾部），文件总大小 {{ fmtBytes(lData.size) }}</div>
    </template>
    <div v-else-if="lLoading" class="loading"><span class="spinner"></span>读取日志文件...</div>

    <ConfirmModal
      v-model="showSlowToggle"
      :title="slowAction === 'enable' ? '开启慢查询日志' : '关闭慢查询日志'"
      :danger="slowAction === 'disable'"
      :ok-text="slowAction === 'enable' ? '确认开启' : '确认关闭'"
      :message="slowAction === 'enable' ? '将执行 <code>SET GLOBAL slow_query_log = ON</code>，执行时间超过 <b>' + esc(vEdit.long_query_time ?? 10) + ' 秒</b> 的语句会记录到慢查询日志（<code>long_query_time</code> 可在「变量配置」中调整）。' : '将执行 <code>SET GLOBAL slow_query_log = OFF</code>，关闭后不再记录新的慢查询（已有日志文件保留）。'"
      :action="doSlowToggle"
    />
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
