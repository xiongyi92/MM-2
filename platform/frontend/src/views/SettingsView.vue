<script setup>
import { computed, inject, onMounted, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { playAlertSound, unlockAudio } from '../sound';
import { badge, esc, fmtBytes, fmtTime } from '../utils';
import ConfirmModal from '../components/ConfirmModal.vue';

const setTheme = inject('setTheme', null);
const soundOn = inject('soundOn', null);

const tab = ref('components');
const loading = ref(true);
const loadErr = ref('');

/* ==================== 1. 组件配置 ==================== */
const groups = ref([]);
const origValues = reactive({});     // 已保存值（用于比较改动）
const formValues = reactive({});     // 表单当前值
const metaInfo = reactive({});       // key -> {secret,label,group,default}
const GROUP_COMP = { 'OpenStack（I 层）': 'openstack', '监控（Prometheus / Alertmanager）': 'monitor', '中间件': 'rabbitmq', '主机 Agent': 'agent' };
const testResults = reactive({});    // comp -> {ok, detail, ms, testing}
const resetting = reactive({});      // key -> bool
const saving = ref(false);

function applySettingsData(s) {
  groups.value = s.groups || [];
  Object.keys(metaInfo).forEach(k => delete metaInfo[k]);
  groups.value.forEach(g => g.items.forEach(it => {
    metaInfo[it.key] = it;
    origValues[it.key] = it.value;
    formValues[it.key] = it.secret ? '' : (it.value || '');
  }));
  platform.sound = !!(s.platform || {}).sound;
  platform.theme = (s.platform || {}).theme || 'dark';
  havePlatform = true;
}

async function loadSettings() {
  try {
    const s = await api('/api/settings');
    applySettingsData(s);
  } catch (e) { loadErr.value = e.message || String(e); }
}

function dirtyKeys() {
  const out = {};
  Object.keys(formValues).forEach(k => {
    const m = metaInfo[k];
    if (!m) return;
    const cur = formValues[k];
    if (m.secret) {
      // 密钥：输入了且不是掩码才视为修改
      if (cur && cur !== '******' && cur !== origValues[k]) out[k] = cur;
    } else {
      const sv = cur == null ? '' : String(cur);
      if (sv !== String(origValues[k] == null ? '' : origValues[k])) out[k] = sv;
    }
  });
  return out;
}
const dirtyCount = computed(() => Object.keys(dirtyKeys()).length);

async function saveSettings() {
  const changes = dirtyKeys();
  if (!Object.keys(changes).length) { toast('没有需要保存的修改', 'info'); return; }
  saving.value = true;
  try {
    const r = await api('/api/settings', { method: 'PUT', body: { settings: changes } });
    toast(`已保存 ${r.updated.length} 项配置` + (r.updated.length ? '：' + r.updated.slice(0, 6).join(', ') : ''), 'ok');
    await loadSettings();
  } catch (e) { toast(e.message || String(e), 'err'); } finally { saving.value = false; }
}

async function resetKey(key) {
  resetting[key] = true;
  try {
    await api('/api/settings/reset', { method: 'POST', body: { keys: [key] } });
    toast(`已恢复「${metaInfo[key]?.label || key}」为环境变量默认值`, 'ok');
    await loadSettings();
  } catch (e) { toast(e.message || String(e), 'err'); } finally { resetting[key] = false; }
}

function groupCandidateValues(groupName) {
  // 收集该组表单当前值（含未保存的修改），用于即时测试
  const vals = {};
  (groups.value.find(g => g.group === groupName)?.items || []).forEach(it => {
    const cur = formValues[it.key];
    if (it.secret && (!cur || cur === '******')) return; // 未填写密钥则不覆盖
    vals[it.key] = cur;
  });
  return vals;
}

async function testGroup(groupName) {
  const comp = GROUP_COMP[groupName];
  if (!comp) return;
  testResults[comp] = Object.assign({}, testResults[comp], { testing: true });
  try {
    const r = await api('/api/settings/test', { method: 'POST', body: { component: comp, values: groupCandidateValues(groupName) } });
    const res = (r.results || {})[comp] || { ok: false, detail: '无返回' };
    testResults[comp] = { ok: res.ok, detail: res.detail || '', ms: res.ms || 0, testing: false };
    // 表单测试值已写入 settings，重新加载以同步
    await loadSettings();
  } catch (e) {
    testResults[comp] = { ok: false, detail: e.message || String(e), ms: 0, testing: false };
  }
}

async function testAll() {
  try {
    const r = await api('/api/settings/test', { method: 'POST', body: {} });
    Object.entries(r.results || {}).forEach(([k, v]) => { testResults[k] = { ok: v.ok, detail: v.detail || '', ms: v.ms || 0, testing: false }; });
    const okN = Object.values(r.results || {}).filter(x => x.ok).length;
    toast(`连通性测试完成：${okN}/${Object.keys(r.results || {}).length} 个组件正常`, okN === Object.keys(r.results || {}).length ? 'ok' : 'warn');
  } catch (e) { toast(e.message || String(e), 'err'); }
}

/* ==================== 2. 平台偏好 ==================== */
const platform = reactive({ sound: true, theme: 'dark' });
let havePlatform = false;
const savingPlatform = ref(false);

async function savePlatform() {
  savingPlatform.value = true;
  try {
    await api('/api/settings', { method: 'PUT', body: { settings: { theme: platform.theme, alert_sound: platform.sound ? '1' : '0' } } });
    if (setTheme) setTheme(platform.theme);
    if (soundOn) soundOn.value = platform.sound;
    localStorage.setItem('cloudops_theme', platform.theme);
    localStorage.setItem('cloudops_sound', platform.sound ? '1' : '0');
    toast('平台偏好已保存并应用', 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); } finally { savingPlatform.value = false; }
}

function previewSound(sev) {
  unlockAudio();
  if (!playAlertSound(sev, true)) toast('当前浏览器不支持音频合成', 'warn');
}

/* ==================== 3. 监控指标配置 ==================== */
const metrics = ref([]);
const metricsCustom = ref(false);
const metricsLoading = ref(false);
const metricsSaving = ref(false);
const METRIC_UNITS = [
  { v: '%', l: '% 百分比' }, { v: 'bytes/s', l: 'bytes/s' }, { v: 'count', l: 'count 数值' }, { v: 'load', l: 'load 负载' },
];
const COLOR_PRESETS = ['#22d3ee', '#3b82f6', '#a78bfa', '#34d399', '#fbbf24', '#f87171', '#f472b6', '#818cf8', '#2dd4bf', '#fb923c'];

async function loadMetrics() {
  metricsLoading.value = true;
  try {
    const r = await api('/api/monitor/metrics');
    metrics.value = (r.metrics || []).map(m => Object.assign({}, m));
    metricsCustom.value = !!r.custom;
  } catch (e) { toast(e.message || String(e), 'err'); } finally { metricsLoading.value = false; }
}
function addMetric() {
  if (metrics.value.length >= 24) { toast('监控指标最多 24 个', 'warn'); return; }
  const n = metrics.value.length + 1;
  metrics.value.push({ key: `metric_${n}`, title: `自定义指标 ${n}`, expr: '', unit: 'count', color: COLOR_PRESETS[metrics.value.length % COLOR_PRESETS.length], pct: false, hint: '' });
}
function moveMetric(i, d) {
  const j = i + d;
  if (j < 0 || j >= metrics.value.length) return;
  const arr = metrics.value;
  [arr[i], arr[j]] = [arr[j], arr[i]];
}
function removeMetric(i) { metrics.value.splice(i, 1); }
async function saveMetrics() {
  metricsSaving.value = true;
  try {
    const r = await api('/api/monitor/metrics', { method: 'PUT', body: { metrics: metrics.value } });
    metrics.value = (r.metrics || []).map(m => Object.assign({}, m));
    metricsCustom.value = !!r.custom;
    toast(`监控指标已保存（共 ${metrics.value.length} 项），性能监控页将立即生效`, 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); } finally { metricsSaving.value = false; }
}
async function resetMetrics() {
  metricsSaving.value = true;
  try {
    const r = await api('/api/monitor/metrics', { method: 'PUT', body: { reset: true } });
    metrics.value = (r.metrics || []).map(m => Object.assign({}, m));
    metricsCustom.value = !!r.custom;
    toast('已恢复默认监控指标', 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); } finally { metricsSaving.value = false; }
}

/* ==================== 4. 自定义告警规则 ==================== */
const rules = ref([]);
const rulesCustom = ref(false);
const rulesFile = ref('');
const rulesSaving = ref(false);
const rulesLoading = ref(false);
const lastSync = ref(null);       // {file, promtool_error, prometheus:{ok,reloaded,reload,file,bytes}, error, at}

async function loadRules() {
  rulesLoading.value = true;
  try {
    const r = await api('/api/monitor/alert-rules');
    rules.value = (r.rules || []).map(x => Object.assign({}, x));
    rulesCustom.value = !!r.custom;
    rulesFile.value = r.file || '';
  } catch (e) { toast(e.message || String(e), 'err'); } finally { rulesLoading.value = false; }
}
function addRule() {
  if (rules.value.length >= 60) { toast('自定义告警规则最多 60 条', 'warn'); return; }
  rules.value.push({ name: '', expr: '', duration: '5m', severity: 'warning', summary: '', description: '' });
}
function addRuleTpl(expr, name, sev, dur, summary) {
  rules.value.push({ name: name || '', expr: expr || '', duration: dur || '5m', severity: sev || 'warning', summary: summary || '', description: '' });
}
async function saveRules(reset) {
  rulesSaving.value = true;
  lastSync.value = null;
  try {
    const body = reset ? { reset: true } : { rules: rules.value };
    const r = await api('/api/monitor/alert-rules', { method: 'PUT', body });
    rules.value = (r.rules || []).map(x => Object.assign({}, x));
    rulesCustom.value = !!r.custom;
    const sync = r.sync || {};
    lastSync.value = Object.assign({ at: new Date().toLocaleString() }, sync);
    if (sync.error) toast('规则已保存，但同步 Prometheus 失败：' + sync.error, 'warn');
    else if ((sync.prometheus || {}).reloaded) toast(`告警规则已保存并热加载到 Prometheus（${rules.value.length} 条）`, 'ok');
    else toast('告警规则已保存', 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); } finally { rulesSaving.value = false; }
}

/* ==================== 5. 数据存储 ==================== */
const db = ref(null);
const dbLoading = ref(false);
const dbTesting = ref(false);
const dbTestRes = ref(null);
const switchForm = reactive({ backend: '', migrate: true });
const showSwitch = ref(false);
const switching = ref(false);
const lastSwitch = ref(null);

async function loadDb() {
  dbLoading.value = true;
  try {
    const r = await api('/api/system/db-status');
    db.value = r;
    if (!switchForm.backend) switchForm.backend = r.backend === 'sqlite' ? 'mariadb' : 'sqlite';
  } catch (e) { toast(e.message || String(e), 'err'); } finally { dbLoading.value = false; }
}
async function testDb() {
  dbTesting.value = true; dbTestRes.value = null;
  try { dbTestRes.value = await api('/api/system/db-test', { method: 'POST', body: {} }); }
  catch (e) { dbTestRes.value = { ok: false, detail: e.message || String(e) }; } finally { dbTesting.value = false; }
}
async function doSwitch() {
  switching.value = true;
  try {
    const r = await api('/api/system/db-switch', { method: 'POST', body: { backend: switchForm.backend, migrate: switchForm.migrate } });
    lastSwitch.value = r;
    toast(r.changed === false ? `当前已是 ${r.backend} 后端，无需切换` : `已切换到 ${r.backend} 后端并完成数据迁移`, 'ok');
    switchForm.backend = r.backend === 'sqlite' ? 'mariadb' : 'sqlite';
    await loadDb();
  } catch (e) { toast(e.message || String(e), 'err'); return false; } finally { switching.value = false; }
}

const dbTables = computed(() => db.value && db.value.tables ? Object.entries(db.value.tables) : []);
const TABS = [
  { k: 'components', l: '组件连接' },
  { k: 'platform', l: '平台偏好' },
  { k: 'metrics', l: '监控指标' },
  { k: 'rules', l: '自定义告警规则' },
  { k: 'storage', l: '平台数据存储' },
];
function addRuleTplDisk() {
  addRuleTpl('node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"} * 100 < 10', 'NodeFilesystemAlmostFull', 'warning', '5m', '主机根分区可用空间低于 10%');
}
function switchTab(k) {
  tab.value = k;
  if (k === 'metrics' && !metrics.value.length) loadMetrics();
  if (k === 'rules' && !rules.value.length) loadRules();
  if (k === 'storage') loadDb();
}

onMounted(async () => {
  try {
    await loadSettings();
  } finally { loading.value = false; }
  // 支持 ?tab=metrics 等直达：本地无路由库，直接解析 hash 查询串
  const m = /[?&]tab=([a-z]+)/.exec(location.hash || '');
  if (m && TABS.some(t => t.k === m[1])) switchTab(m[1]);
});
</script>

<template>
  <div class="settings-page">
    <div class="tabs">
      <div v-for="t in TABS" :key="t.k" class="tab" :class="{ active: tab === t.k }" :data-stab="t.k" @click="switchTab(t.k)">{{ t.l }}</div>
    </div>

    <div v-if="loading" class="loading"><span class="spinner"></span>加载配置中...</div>

    <!-- ==================== 组件连接 ==================== -->
    <template v-else-if="tab === 'components'">
      <div v-if="loadErr" class="banner banner-err">{{ loadErr }}</div>
      <div class="toolbar">
        <span class="muted small">配置各接入组件的连接地址与凭据，保存后立即生效（无需重启）；密钥类配置以掩码显示，留空表示不修改。</span>
        <span class="spacer"></span>
        <button class="btn" id="btn-test-all" @click="testAll">测试全部组件</button>
        <button class="btn btn-primary" id="btn-save-settings" :disabled="saving || dirtyCount === 0" @click="saveSettings">
          {{ saving ? '保存中...' : `保存配置${dirtyCount ? '（' + dirtyCount + ' 项修改）' : ''}` }}
        </button>
      </div>

      <div class="grid grid-2">
        <section v-for="g in groups" :key="g.group" class="card" :data-group="g.group">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>{{ g.group }}</div>
            <div class="flex">
              <button v-if="GROUP_COMP[g.group]" class="btn btn-sm" :data-test="GROUP_COMP[g.group]" :disabled="testResults[GROUP_COMP[g.group]]?.testing" @click="testGroup(g.group)">
                {{ testResults[GROUP_COMP[g.group]]?.testing ? '测试中...' : '测试连接' }}
              </button>
            </div>
          </div>
          <div class="card-body">
            <div class="form-grid">
              <label v-for="it in g.items" :key="it.key" class="field" :class="{ full: it.key === 'os_auth_url' || !groups.some(x => x.items.length > 1) }">
                <span>
                  {{ it.label }}
                  <span v-if="it.is_set" class="sec-badge" :data-isset="it.key" title="已在平台中显式配置（覆盖环境变量默认值）">已自定义</span>
                  <span v-if="it.secret" class="dim" style="font-size:11px">（密钥）</span>
                </span>
                <div class="flex" style="gap:6px">
                  <input
                    v-if="it.secret" type="password" autocomplete="new-password"
                    :data-skey="it.key"
                    :placeholder="it.is_set ? '已设置（******），留空保持不变' : (it.default_set ? '使用默认值（******），输入以覆盖' : '未设置')"
                    v-model="formValues[it.key]"
                  >
                  <input
                    v-else type="text"
                    :data-skey="it.key"
                    :placeholder="it.default_set ? '默认：' + it.default : '未设置'"
                    v-model="formValues[it.key]"
                  >
                  <button class="btn btn-sm" :data-reset="it.key" :disabled="!it.is_set || resetting[it.key]" :title="it.is_set ? '恢复为环境变量默认值' : '当前使用默认值'" @click="resetKey(it.key)">恢复默认</button>
                </div>
                <div class="hint">
                  <template v-if="it.is_set">来源：平台配置（数据库）</template>
                  <template v-else>来源：环境变量默认值{{ it.default_set && !it.secret ? '：' + it.default : '' }}</template>
                </div>
              </label>
            </div>
            <template v-if="GROUP_COMP[g.group] && testResults[GROUP_COMP[g.group]] && !testResults[GROUP_COMP[g.group]].testing">
              <div class="test-result" :class="testResults[GROUP_COMP[g.group]].ok ? 'ok' : 'err'" :data-testres="GROUP_COMP[g.group]">
                <b>{{ testResults[GROUP_COMP[g.group]].ok ? '✓ 连接正常' : '✕ 连接失败' }}</b>
                <span style="flex:1">{{ testResults[GROUP_COMP[g.group]].detail }}</span>
                <span class="dim small nowrap">{{ testResults[GROUP_COMP[g.group]].ms }} ms</span>
              </div>
            </template>
          </div>
        </section>
      </div>
      <div class="banner banner-info">
        测试连接会使用表单中当前填写的值（未保存时也会生效并保存）；「平台」分组中的默认主题、提示音与存储后端请在对应标签页中设置。
      </div>
    </template>

    <!-- ==================== 平台偏好 ==================== -->
    <template v-else-if="tab === 'platform'">
      <div class="grid grid-2">
        <section class="card">
          <div class="card-head"><div class="card-title"><span class="bar"></span>默认主题</div></div>
          <div class="card-body">
            <p class="muted small" style="margin-top:0">设置平台默认主题（未在本地手动切换过主题的浏览器将使用此默认值；顶栏 ☀/☾ 按钮可随时切换）。</p>
            <div class="theme-swatch">
              <div class="sw" :class="{ active: platform.theme === 'dark' }" data-theme-opt="dark" @click="platform.theme = 'dark'"><div class="pv dark"></div>深色（暗夜蓝）</div>
              <div class="sw" :class="{ active: platform.theme === 'light' }" data-theme-opt="light" @click="platform.theme = 'light'"><div class="pv light"></div>浅色（明亮白）</div>
            </div>
          </div>
        </section>
        <section class="card">
          <div class="card-head"><div class="card-title"><span class="bar"></span>默认告警提示音</div></div>
          <div class="card-body">
            <p class="muted small" style="margin-top:0">开启后，平台轮询发现新告警时在浏览器中播放提示音（critical 急促三连、warning 两声、info 单声），同时在右上角弹出提示。顶栏 🔔/🔕 可随时开关。</p>
            <label class="flex" style="cursor:pointer;margin-bottom:10px">
              <input type="checkbox" id="chk-sound" v-model="platform.sound" style="width:16px;height:16px">
              <span>默认开启告警提示音</span>
            </label>
            <div class="flex flex-wrap">
              <span class="muted small">试听：</span>
              <button class="btn btn-sm" @click="previewSound('critical')">critical</button>
              <button class="btn btn-sm" @click="previewSound('warning')">warning</button>
              <button class="btn btn-sm" @click="previewSound('info')">info</button>
            </div>
          </div>
        </section>
      </div>
      <div class="toolbar">
        <button class="btn btn-primary" id="btn-save-platform" :disabled="savingPlatform" @click="savePlatform">{{ savingPlatform ? '保存中...' : '保存平台偏好' }}</button>
      </div>
      <div class="banner banner-info">后端告警提示音开关同时保存在 settings 表中，用于新登录用户/新浏览器获取默认值。</div>
    </template>

    <!-- ==================== 监控指标 ==================== -->
    <template v-else-if="tab === 'metrics'">
      <div class="toolbar">
        <span class="badge" :class="metricsCustom ? 'badge-purple' : 'badge-muted'" id="metrics-custom-badge">{{ metricsCustom ? '自定义指标' : '默认指标' }}</span>
        <span class="muted small">共 {{ metrics.length }} 项（最多 24 项）。每个指标 = 一条 PromQL 表达式，将在性能监控页渲染为趋势图。</span>
        <span class="spacer"></span>
        <button class="btn" @click="addMetric">＋ 添加指标</button>
        <button class="btn" :disabled="metricsSaving" @click="resetMetrics">恢复默认（7 项）</button>
        <button class="btn btn-primary" id="btn-save-metrics" :disabled="metricsSaving" @click="saveMetrics">{{ metricsSaving ? '保存中...' : '保存指标' }}</button>
      </div>
      <section class="card">
        <div class="card-body" style="padding-top:12px">
          <div v-if="metricsLoading" class="loading"><span class="spinner"></span>加载中...</div>
          <div v-else-if="!metrics.length" class="empty">暂无指标，点击「添加指标」或「恢复默认」</div>
          <div v-else>
            <div class="metric-row metric-head">
              <span>标识 key</span><span>标题</span><span>单位</span><span>颜色</span><span>PromQL 表达式</span><span>百分比</span><span style="text-align:right">操作</span>
            </div>
            <div v-for="(m, i) in metrics" :key="i" class="metric-row" :data-metric-row="i">
              <input type="text" class="mono" v-model.trim="m.key" placeholder="如 cpu">
              <input type="text" v-model="m.title" placeholder="显示标题">
              <select v-model="m.unit">
                <option v-for="u in METRIC_UNITS" :key="u.v" :value="u.v">{{ u.l }}</option>
                <option v-if="!METRIC_UNITS.some(u => u.v === m.unit)" :value="m.unit">{{ m.unit }}</option>
              </select>
              <input type="color" class="m-color" v-model="m.color" style="height:30px;padding:0;border:1px solid var(--border-2);border-radius:6px;background:transparent">
              <input type="text" class="m-expr" v-model="m.expr" placeholder="PromQL 如 100 - (avg(irate(node_cpu_seconds_total{mode=&quot;idle&quot;}[5m])) * 100)">
              <label class="flex" style="justify-content:center"><input type="checkbox" v-model="m.pct" style="width:15px;height:15px"></label>
              <div class="m-ops">
                <button class="btn-link" title="上移" :disabled="i === 0" @click="moveMetric(i, -1)">↑</button>
                <button class="btn-link" title="下移" :disabled="i === metrics.length - 1" @click="moveMetric(i, 1)">↓</button>
                <button class="btn-link danger" title="删除" @click="removeMetric(i)">✕</button>
              </div>
            </div>
          </div>
        </div>
      </section>
      <div class="banner banner-info" style="margin-top:12px">
        常用表达式：CPU 使用率 <code>100 - (avg(irate(node_cpu_seconds_total{{'{'}}mode="idle"{'}'}}[5m])) * 100)</code>；
        内存使用率 <code>(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100</code>；
        磁盘使用率 <code>(1 - node_filesystem_avail_bytes{{'{'}}mountpoint="/"{'}'}} / node_filesystem_size_bytes{{'{'}}mountpoint="/"{'}'}}) * 100</code>
      </div>
    </template>

    <!-- ==================== 自定义告警规则 ==================== -->
    <template v-else-if="tab === 'rules'">
      <div class="toolbar">
        <span class="badge" :class="rulesCustom ? 'badge-purple' : 'badge-muted'" id="rules-custom-badge">{{ rulesCustom ? '自定义规则' : '默认（未配置）' }}</span>
        <span class="muted small">共 {{ rules.length }} 条（最多 60 条）。保存后写入规则文件并通过主机 Agent 校验（promtool）并热加载到 Prometheus。</span>
        <span class="spacer"></span>
        <button class="btn" @click="addRule">＋ 添加规则</button>
        <button class="btn" :disabled="rulesSaving" @click="saveRules(true)">清空并恢复默认</button>
        <button class="btn btn-primary" id="btn-save-rules" :disabled="rulesSaving" @click="saveRules(false)">{{ rulesSaving ? '保存并同步中...' : '保存并同步 Prometheus' }}</button>
      </div>
      <div v-if="rulesFile" class="muted small" style="margin-bottom:10px">规则文件：<code class="mono">{{ rulesFile }}</code></div>

      <div v-if="lastSync" class="banner" :class="lastSync.error || lastSync.promtool_error ? 'banner-warn' : 'banner-info'" id="rules-sync-result">
        <div><b>同步结果</b>（{{ lastSync.at }}）：</div>
        <div v-if="lastSync.file">规则文件：<code>{{ lastSync.file }}</code></div>
        <div v-if="lastSync.promtool_error">✕ promtool 校验：{{ lastSync.promtool_error }}</div>
        <div v-else>✓ promtool 语法校验通过</div>
        <template v-if="lastSync.prometheus">
          <div>✓ Prometheus 已加载：{{ lastSync.prometheus.file }}（{{ lastSync.prometheus.bytes }} 字节），热加载：{{ lastSync.prometheus.reloaded ? '成功' : '未确认' }}（{{ lastSync.prometheus.reload }}）</div>
        </template>
        <div v-if="lastSync.error" style="color:#fca5a5">✕ {{ lastSync.error }}</div>
      </div>

      <section class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>自定义告警规则</div>
          <div class="flex">
            <button class="btn btn-sm" @click="addRuleTplDisk()">＋ 模板：磁盘空间不足</button>
            <button class="btn btn-sm" @click="addRuleTpl('up == 0', 'TargetDown', 'critical', '2m', '抓取目标不可达')">＋ 模板：目标不可达</button>
          </div>
        </div>
        <div class="card-body" style="padding-top:10px">
          <div v-if="rulesLoading" class="loading"><span class="spinner"></span>加载中...</div>
          <div v-else-if="!rules.length" class="empty"><span class="empty-ico">⚠</span>暂未配置自定义告警规则，系统仍会加载 /etc/prometheus/rules 下的默认规则文件</div>
          <div v-else>
            <div class="rule-row metric-head">
              <span>规则名 (alert)</span><span>PromQL 表达式</span><span>持续时间</span><span>级别</span><span>摘要 summary</span><span>描述 description</span><span></span>
            </div>
            <div v-for="(r, i) in rules" :key="i" class="rule-row" :data-rule-row="i">
              <input type="text" class="mono" v-model.trim="r.name" placeholder="如 NodeHighCPU">
              <input type="text" class="r-expr" v-model="r.expr" placeholder="PromQL 表达式">
              <select v-model="r.duration">
                <option v-for="d in ['1m', '2m', '5m', '10m', '15m', '30m', '1h']" :key="d" :value="d">{{ d }}</option>
                <option v-if="!['1m', '2m', '5m', '10m', '15m', '30m', '1h'].includes(r.duration)" :value="r.duration">{{ r.duration }}</option>
              </select>
              <select v-model="r.severity">
                <option value="critical">critical</option><option value="warning">warning</option><option value="info">info</option>
              </select>
              <input type="text" v-model="r.summary" placeholder="告警摘要">
              <input type="text" v-model="r.description" placeholder="详细描述（可选）">
              <button class="btn-link danger" title="删除该规则" :data-delrule="i" @click="rules.splice(i, 1)">✕</button>
            </div>
          </div>
        </div>
      </section>
      <div class="banner banner-info" style="margin-top:12px">
        规则名需以字母或下划线开头、2~63 位；表达式单行不超过 1000 字符。自定义规则保存在平台数据存储（settings 表）中，同步后的文件位于 Prometheus 的 <code>/etc/prometheus/rules/cloudops-rules.yml</code>。
      </div>
    </template>

    <!-- ==================== 平台数据存储 ==================== -->
    <template v-else-if="tab === 'storage'">
      <div v-if="dbLoading && !db" class="loading"><span class="spinner"></span>加载存储状态...</div>
      <template v-else-if="db">
        <div class="grid grid-2">
          <section class="card">
            <div class="card-head">
              <div class="card-title"><span class="bar"></span>当前后端 <span class="badge" :class="db.backend === 'mariadb' ? 'badge-cyan' : 'badge-purple'" id="db-backend-badge">{{ db.backend }}</span></div>
              <div class="flex">
                <span class="badge" :class="db.ok ? 'badge-ok' : 'badge-err'">{{ db.ok ? '连接正常' : '连接异常' }}</span>
                <span v-if="db.writable === false" class="badge badge-err">只读</span>
              </div>
            </div>
            <div class="card-body">
              <dl class="kv">
                <dt>环境默认</dt><dd class="mono">{{ db.env_default }}</dd>
                <dt>SQLite</dt><dd><code class="mono">{{ db.sqlite.path }}</code> <span class="muted">（{{ fmtBytes(db.sqlite.size) }}）</span></dd>
                <dt>MariaDB</dt><dd>{{ db.mariadb.user }}@{{ db.mariadb.host }}:{{ db.mariadb.port }}/{{ db.mariadb.database }}</dd>
                <dt>MariaDB 连接</dt><dd><span class="badge" :class="db.mariadb.connected ? 'badge-ok' : 'badge-muted'">{{ db.mariadb.connected ? '已连接' : '驱动未就绪' }}</span> <span v-if="db.mariadb.server_version" class="muted small">v{{ db.mariadb.server_version }}</span></dd>
                <dt>采样最早时间</dt><dd>{{ db.samples_oldest || '-' }}</dd>
              </dl>
              <div v-if="db.error" class="banner banner-err" style="margin-top:10px;margin-bottom:0">{{ db.error }}</div>
              <div class="toolbar" style="margin:12px 0 0">
                <button class="btn" @click="loadDb">刷新状态</button>
                <button class="btn" id="btn-db-test" :disabled="dbTesting" @click="testDb">{{ dbTesting ? '测试中...' : '测试 MariaDB 连接' }}</button>
              </div>
              <div v-if="dbTestRes" class="test-result" :class="dbTestRes.ok ? 'ok' : 'err'" id="db-test-result">
                <b>{{ dbTestRes.ok ? '✓ 连接成功' : '✕ 连接失败' }}</b><span style="flex:1">{{ dbTestRes.detail }}</span>
              </div>
            </div>
          </section>

          <section class="card">
            <div class="card-head"><div class="card-title"><span class="bar"></span>切换存储后端</div></div>
            <div class="card-body">
              <p class="muted small" style="margin-top:0">
                平台默认使用 SQLite 文件存储（零依赖）。可切换为主机上的 MariaDB（库 <code>cloudops</code>，驱动 psycopg2，由主机 Agent 自动建库）。
                切换时可将现有数据（会话、告警历史、采样、流水线、版本、审计、配置）迁移到目标库；切换后立即生效并持久化。
              </p>
              <div class="form-grid">
                <label class="field">
                  <span>目标后端</span>
                  <select id="sel-db-backend" v-model="switchForm.backend">
                    <option value="sqlite">SQLite（本地文件）</option>
                    <option value="mariadb">MariaDB（192.168.43.5:3306 / cloudops）</option>
                  </select>
                </label>
                <label class="field">
                  <span>数据迁移</span>
                  <span class="flex" style="height:32px"><input type="checkbox" id="chk-db-migrate" v-model="switchForm.migrate" style="width:16px;height:16px"> 切换时将现有数据迁移到目标库</span>
                </label>
              </div>
              <button class="btn btn-primary" id="btn-db-switch" :disabled="switching || switchForm.backend === db.backend" @click="showSwitch = true">
                {{ switching ? '切换中...' : (switchForm.backend === db.backend ? '目标与当前后端相同' : '切换到 ' + switchForm.backend) }}
              </button>
              <div v-if="lastSwitch" class="banner banner-info" style="margin-top:12px;margin-bottom:0" id="db-switch-result">
                已从 <b>{{ lastSwitch.from }}</b> 切换到 <b>{{ lastSwitch.to }}</b>：
                <span v-if="lastSwitch.migrate_error" style="color:#fca5a5">迁移异常：{{ lastSwitch.migrate_error }}</span>
                <span v-else>各表迁移行数：<span v-for="(n, t) in (lastSwitch.migrated || {})" :key="t" class="chip mono">{{ t }}: {{ n }}</span></span>
              </div>
            </div>
          </section>
        </div>

        <section class="card">
          <div class="card-head"><div class="card-title"><span class="bar"></span>数据表行数</div><div class="card-hint">共 {{ dbTables.length }} 张表</div></div>
          <div class="card-body no-pad table-wrap">
            <table class="tbl">
              <thead><tr><th>数据表</th><th>说明</th><th class="right">当前行数</th></tr></thead>
              <tbody>
                <tr v-for="[t, n] in dbTables" :key="t">
                  <td class="mono">{{ t }}</td>
                  <td class="muted">{{ { sessions: '平台登录会话', alert_history: '告警历史', samples: '平台资源采样', pipelines: '流水线定义', pipeline_runs: '流水线运行记录', pipeline_steps: '流水线步骤执行记录', versions: '应用版本历史', audit: '审计日志', settings: '系统配置（本地 SQLite 固定存放）' }[t] || '' }}</td>
                  <td class="right mono">{{ n }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </template>

    <ConfirmModal
      v-model="showSwitch"
      title="确认切换存储后端"
      :danger="false"
      okText="确认切换"
      :action="doSwitch"
    >
      <div v-html="`<p style='margin-top:0'>将把平台数据后端从 <b>${esc(db?.backend || '')}</b> 切换为 <b>${esc(switchForm.backend)}</b>${switchForm.migrate ? '，并迁移现有数据' : '（不迁移数据）'}。</p><p class='muted small'>切换过程中新请求将使用目标库；若目标库连接失败会自动回退，不会丢失数据。</p>`"></div>
    </ConfirmModal>
  </div>
</template>
