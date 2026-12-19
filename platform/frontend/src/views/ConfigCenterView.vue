<script setup>
import { computed, onMounted, ref } from 'vue';
import { api, toast, downloadAndSave } from '../api';
import { loadBranding } from '../branding';

const schema = ref({ groups: [], templates: [], schema_version: 1 });
const loading = ref(true);
const activeGroup = ref('');
const saving = ref(false);
const dirty = ref({}); // key -> value（仅改动项）
const testResult = ref(null);
const testing = ref(false);

async function load() {
  loading.value = true;
  try {
    schema.value = await api('/api/config/schema');
    if (!activeGroup.value && schema.value.groups.length) activeGroup.value = schema.value.groups[0].key;
    dirty.value = {};
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { loading.value = false; }
}
onMounted(load);

const group = computed(() => schema.value.groups.find(g => g.key === activeGroup.value) || null);
const dirtyCount = computed(() => Object.keys(dirty.value).length);

function val(item) {
  return Object.prototype.hasOwnProperty.call(dirty.value, item.key) ? dirty.value[item.key] : item.value;
}
function setVal(item, v) { dirty.value[item.key] = v; }
function resetItem(item) { delete dirty.value[item.key]; }

async function save() {
  if (!dirtyCount.value) { toast('没有待保存的修改', 'info'); return; }
  saving.value = true;
  try {
    const r = await api('/api/config/values', { method: 'PUT', body: { values: dirty.value } });
    toast(`已保存 ${r.updated.length} 项配置`, 'ok');
    await loadBranding();
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { saving.value = false; }
}

async function testGroup() {
  testing.value = true; testResult.value = null;
  try { testResult.value = await api('/api/config/test/' + activeGroup.value); }
  catch (e) { toast(e.message || String(e), 'err'); }
  finally { testing.value = false; }
}
async function testAll() {
  testing.value = true;
  try {
    const r = await api('/api/config/test');
    const ok = r.results.filter(x => x.ok).length;
    toast(`连接测试：${ok}/${r.total} 组通过`, ok === r.total ? 'ok' : 'warn');
    testResult.value = { group: 'all', checks: r.results.flatMap(x => x.checks), ok: ok === r.total };
  } catch (e) { toast(e.message || String(e), 'err'); }
  finally { testing.value = false; }
}

async function applyTemplate(key) {
  try {
    const r = await api(`/api/config/templates/${key}/apply`, { method: 'POST', body: {} });
    toast(`已套用「${r.name}」模板（${r.applied.length} 项）`, 'ok');
    await load();
  } catch (e) { toast(e.message || String(e), 'err'); }
}

async function exportConfig(secrets) {
  try {
    const url = '/api/config/export?format=yaml&secrets=' + (secrets ? '1' : '0');
    const res = await fetch(url, { headers: { Authorization: 'Bearer ' + localStorage.getItem('cloudops_token') } });
    if (!res.ok) throw new Error('导出失败');
    const blob = await res.blob();
    downloadAndSave(blob, secrets ? 'cloudops-config-full.yaml' : 'cloudops-config.yaml');
    toast(secrets ? '已导出完整配置（含密钥，请妥善保管）' : '已导出配置（密钥已脱敏）', 'ok');
  } catch (e) { toast(e.message || String(e), 'err'); }
}

const importText = ref('');
const importModal = ref(false);
async function doImport() {
  try {
    const r = await api('/api/config/import', { method: 'POST', body: { content: importText.value, format: 'auto' } });
    toast(`已导入 ${r.updated.length} 项配置`, 'ok');
    importModal.value = false; importText.value = '';
    await loadBranding(); await load();
  } catch (e) { toast(e.message || String(e), 'err'); }
}
function onImportFile(e) {
  const f = e.target.files[0];
  if (!f) return;
  const rd = new FileReader();
  rd.onload = () => { importText.value = rd.result; };
  rd.readAsText(f);
}

function sourceBadge(s) {
  const m = { database: { t: '已配置', c: 'ok' }, env: { t: '环境变量', c: 'info' }, default: { t: '默认', c: 'muted' } };
  const x = m[s] || m.default;
  return `<span class="badge badge-${x.c}">${x.t}</span>`;
}
</script>

<template>
  <div v-if="loading" class="loading"><span class="spinner"></span>加载配置...</div>
  <template v-else>
    <div class="config-hero">
      <div>
        <div class="hero-title">配置中心</div>
        <div class="hero-sub">平台设置 · 环境模板 · 配置字典 · 一键迁移（配置优先于环境变量，改完即时生效）</div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" :disabled="testing" @click="testAll">{{ testing ? '测试中...' : '全部连接测试' }}</button>
        <button class="btn btn-sm" @click="exportConfig(false)">导出配置（脱敏）</button>
        <button class="btn btn-sm" @click="exportConfig(true)">导出完整配置</button>
        <button class="btn btn-primary btn-sm" @click="importModal = true">导入配置</button>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>环境模板（一键切换部署形态）</div><span class="card-hint">套用后只需再填各组件地址/口令</span></div>
      <div class="card-body">
        <div class="tpl-grid">
          <div v-for="t in schema.templates" :key="t.key" class="tpl-card">
            <div class="tpl-name">{{ t.name }}</div>
            <div class="tpl-desc muted small">{{ t.desc }}</div>
            <button class="btn btn-sm" @click="applyTemplate(t.key)">套用</button>
          </div>
        </div>
      </div>
    </div>

    <div class="config-layout">
      <div class="card config-nav">
        <div class="card-head"><div class="card-title"><span class="bar"></span>配置分组</div></div>
        <div class="card-body no-pad">
          <button v-for="g in schema.groups" :key="g.key" class="cfg-group" :class="{ on: activeGroup === g.key }" @click="activeGroup = g.key">
            <span class="cfg-ico">{{ g.icon }}</span>
            <span><b>{{ g.name }}</b><small class="muted">{{ g.items.length }} 项</small></span>
          </button>
        </div>
      </div>

      <div class="card config-form">
        <div class="card-head">
          <div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#22d3ee,#3b82f6)"></span>{{ group ? group.name : '' }}</div>
          <div style="display:flex;gap:8px">
            <button class="btn btn-sm" :disabled="testing" @click="testGroup">{{ testing ? '测试中...' : '测试本组连接' }}</button>
            <button class="btn btn-primary btn-sm" id="btn-save-config" :disabled="saving || !dirtyCount" @click="save">{{ saving ? '保存中...' : `保存${dirtyCount ? ' (' + dirtyCount + ')' : ''}` }}</button>
          </div>
        </div>
        <div class="card-body">
          <p v-if="group" class="hint" style="margin-top:0">{{ group.desc }}</p>
          <div v-if="group" v-for="item in group.items" :key="item.key" class="cfg-field">
            <div class="cfg-field-head">
              <label>{{ item.label }} <span v-if="item.required" style="color:var(--red)">*</span></label>
              <span v-html="sourceBadge(item.source)"></span>
              <button v-if="Object.prototype.hasOwnProperty.call(dirty, item.key)" class="btn btn-ghost btn-xs" @click="resetItem(item)">撤销</button>
            </div>
            <select v-if="item.type === 'select'" class="inp" :value="val(item)" @input="setVal(item, $event.target.value)">
              <option v-for="o in item.options" :key="o" :value="o">{{ o }}</option>
            </select>
            <div v-else-if="item.type === 'bool'" class="check-item">
              <input type="checkbox" :checked="val(item) === '1' || val(item) === 'true'" @change="setVal(item, $event.target.checked ? '1' : '0')" /> 启用
            </div>
            <input v-else class="inp" :type="item.type === 'password' ? 'password' : 'text'" :value="val(item)" :placeholder="item.secret ? (item.value ? '****** 表示保持原值' : '留空表示未配置') : ''" @input="setVal(item, $event.target.value)" />
            <div v-if="item.desc" class="muted small" style="margin-top:3px">{{ item.desc }}</div>
          </div>

          <div v-if="testResult" class="test-panel" :class="testResult.ok ? 'ok' : 'err'">
            <div class="test-panel-title">{{ testResult.ok ? '✓ 连接正常' : '✗ 部分连接失败' }}</div>
            <div v-for="(c, i) in testResult.checks" :key="i" class="test-check">
              <span :class="c.ok ? 'dot-ok' : 'dot-err'"></span>
              <b>{{ c.name }}</b><span class="muted small">{{ c.detail }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </template>

  <!-- 导入弹窗 -->
  <div v-if="importModal" class="modal-mask" @mousedown.self="importModal = false">
    <div class="modal" style="width:600px">
      <div class="modal-head"><h3>导入配置</h3><button class="modal-x" @click="importModal = false">×</button></div>
      <div class="modal-body">
        <p class="hint" style="margin-top:0">粘贴之前导出的 CloudOps 配置（JSON / YAML），或选择配置文件。密钥显示为 ****** 的项将保持原值不变。</p>
        <div class="bundle-row" style="margin-bottom:10px"><input type="file" accept=".yaml,.yml,.json,.txt" @change="onImportFile" /></div>
        <textarea v-model="importText" class="inp code" rows="14" placeholder="在此粘贴配置内容..."></textarea>
      </div>
      <div class="modal-foot">
        <button class="btn" @click="importModal = false">取消</button>
        <button class="btn btn-primary" id="btn-do-import" @click="doImport">导入并应用</button>
      </div>
    </div>
  </div>
</template>
