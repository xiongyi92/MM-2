<script setup>
import { computed, reactive, ref, watch, onMounted } from 'vue';
import Modal from './Modal.vue';
import { api, toast, upload } from '../api';
import { fmtBytes, esc } from '../utils';

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  pipeline: { type: Object, default: null },
});
const emit = defineEmits(['update:modelValue', 'saved']);

const form = reactive({
  name: '', type: 'deploy', app_type: 'deploy', app: '', namespace: 'default', image: '',
  replicas: 1, port: 80, service_type: 'ClusterIP', env: '', description: '',
  bundle: '', steps: [],
});

const meta = reactive({ app_types: [], step_actions: [] });
const bundles = ref([]);
const bundleMeta = ref(null);
const uploading = ref(false);
const uploadingName = ref('');
const fileInput = ref(null);
const addStepSel = ref('health');

function fillStatefulsetTemplate() {
  form.app_type = 'sts';
  form.bundle = '';
  form.steps = [
    { name: '应用 StatefulSet', action: 'statefulset', params: { image: form.image || '', replicas: Number(form.replicas) || 1, port: Number(form.port) || 80 } },
    { name: '应用 Service', action: 'service', params: { port: Number(form.port) || 80, service_type: form.service_type || 'ClusterIP' } },
    { name: '等待滚动发布就绪', action: 'rollout', params: { kind: 'auto', timeout: 240 } },
    { name: '服务健康检查', action: 'health', params: {} },
    { name: '记录发布版本', action: 'version', params: { image: form.image || '' } },
  ];
  toast('已填入 StatefulSet 发布步骤模板，可按需修改参数', 'info');
}

/* 模板：步骤参数预填（按 action） */
const STEP_DEFAULTS = {
  apply_bundle: () => ({ bundle: form.bundle || '', values: {} }),
  apply_yaml: () => ({ yaml: '' }),
  deploy: () => ({ image: form.image || '', replicas: Number(form.replicas) || 1, port: Number(form.port) || 80 }),
  statefulset: () => ({ image: form.image || '', replicas: Number(form.replicas) || 1, port: Number(form.port) || 80 }),
  service: () => ({ port: Number(form.port) || 80, service_type: form.service_type || 'ClusterIP' }),
  scale: () => ({ replicas: Number(form.replicas) || 1, kind: 'auto' }),
  image: () => ({ image: form.image || '', kind: 'auto' }),
  rollout: () => ({ kind: 'auto', timeout: 240 }),
  health: () => ({}),
  version: () => ({ image: form.image || '' }),
  rollback: () => ({ image: form.image || '' }),
  wait: () => ({ seconds: 5 }),
};

const isEdit = computed(() => !!(props.pipeline && props.pipeline.id));
const actionLabel = a => (meta.step_actions.find(x => x.value === a) || {}).label || a;
const actionHint = a => (meta.step_actions.find(x => x.value === a) || {}).hint || '';
const isBundleMode = computed(() => !!form.bundle);
const isCustom = computed(() => form.app_type === 'custom' && !form.bundle);
const appTypeLabel = v => (meta.app_types.find(x => x.value === v) || {}).label || v;

async function loadMeta() {
  try {
    const m = await api('/api/pipelines/meta');
    meta.app_types = m.app_types || [];
    meta.step_actions = m.step_actions || [];
  } catch (e) { /* 忽略：仍可手动输入 action */ }
  try {
    bundles.value = await api('/api/bundles');
  } catch (e) { bundles.value = []; }
}

async function loadBundleMeta(name) {
  if (!name) { bundleMeta.value = null; return; }
  try { bundleMeta.value = await api('/api/bundles/' + encodeURIComponent(name)); }
  catch (e) { bundleMeta.value = { name, error: e.message }; }
}

onMounted(loadMeta);

watch(() => props.modelValue, async (show) => {
  if (!show) return;
  await loadMeta();
  const p = props.pipeline || {};
  form.app_type = p.app_type || 'deploy';
  form.bundle = p.bundle || '';
  Object.assign(form, {
    name: p.name || '',
    type: p.type || 'deploy',
    app: p.app || '',
    namespace: p.namespace || 'default',
    image: p.image || '',
    replicas: p.replicas ?? 1,
    port: p.port ?? 80,
    service_type: p.service_type || 'ClusterIP',
    env: p.env || '',
    description: p.description || '',
  });
  // 解析 steps（可能是 JSON 字符串或数组）
  let st = p.steps;
  if (typeof st === 'string') { try { st = st.trim() ? JSON.parse(st) : []; } catch (e) { st = []; } }
  if (!Array.isArray(st)) st = [];
  form.steps = st.filter(s => s && typeof s === 'object' && s.action).map(s => {
    const out = { name: s.name || '', action: s.action, params: {} };
    Object.keys(s).forEach(k => {
      if (k !== 'name' && k !== 'action') out.params[k] = s[k];
    });
    return out;
  });
  loadBundleMeta(form.bundle);
});

/* 部署包选择与上传 */
function pickBundle(name) {
  form.bundle = name || '';
  if (form.bundle) {
    if (form.app_type === 'custom') { /* 保持 custom */ } else if (form.app_type !== 'custom') { /* deploy/sts 也可用部署包 */ }
  }
  loadBundleMeta(form.bundle);
}
function bundleSummary(b) {
  if (!b) return '';
  const s = b.summary || {};
  const kc = s.kind_counts || {};
  const kinds = Object.keys(kc).map(k => k + '×' + kc[k]).join(' / ');
  return kinds || (b.error || '');
}
function bundleBadge(b) {
  if (!b) return '';
  if (b.error) return '<span class="badge badge-err">解析失败</span>';
  const t = b.type || '';
  const cls = t === 'chart' ? 'purple' : (t === 'zip' ? 'cyan' : 'info');
  return `<span class="badge badge-${cls}">${esc(t === 'chart' ? 'Chart' : (t === 'zip' ? '归档包' : 'YAML'))}</span>`;
}
async function onFilePicked(e) {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  if (f.size > 20 * 1024 * 1024) { toast('部署包过大（最大 20 MB）', 'err'); return; }
  uploading.value = true;
  uploadingName.value = f.name;
  try {
    const m = await upload('/api/bundles/upload', f, f.name);
    bundles.value = await api('/api/bundles');
    pickBundle(m.name);
    if (m.error) toast('部署包已上传，但解析存在问题：' + m.error, 'warn');
    else toast('部署包已上传：' + m.name, 'ok');
  } catch (ex) {
    toast('上传失败：' + ex.message, 'err');
  }
  uploading.value = false;
  uploadingName.value = '';
}

/* 步骤编辑 */
function addStep(action) {
  const act = action || 'health';
  form.steps.push({ name: actionLabel(act), action: act, params: (STEP_DEFAULTS[act] || (() => ({})))() });
}
function removeStep(i) { form.steps.splice(i, 1); }
function moveStep(i, d) {
  const j = i + d;
  if (j < 0 || j >= form.steps.length) return;
  const [x] = form.steps.splice(i, 1);
  form.steps.splice(j, 0, x);
}
function changeAction(s) {
  s.params = (STEP_DEFAULTS[s.action] || (() => ({})))();
  s.name = actionLabel(s.action);
}
function stepParamsText(s) {
  return JSON.stringify(s.params || {}, null, 0);
}
function setStepParams(s, text) {
  const t = String(text || '').trim();
  if (!t) { s.params = {}; return; }
  try {
    const v = JSON.parse(t);
    if (v && typeof v === 'object' && !Array.isArray(v)) { s.params = v; s._err = ''; }
    else s._err = '参数需为 JSON 对象，如 {"timeout": 120}';
  } catch (e) {
    s._err = 'JSON 解析失败：' + e.message;
  }
}
/* 默认步骤预览（与后端 _default_steps 一致，仅用于提示） */
const defaultStepsPreview = computed(() => {
  if (form.steps.length) return '';
  const at = form.app_type, typ = form.type;
  if (form.bundle) return '校验集群 → 应用部署包 → 等待就绪 → 健康检查 → 记录版本';
  if (at === 'custom') return '校验集群与命名空间（无自定义步骤，请配置步骤或选择部署包）';
  if (typ === 'upgrade') return at === 'sts'
    ? '校验集群/应用 → 更新 StatefulSet 镜像 → 等待滚动完成 → 健康检查 → 记录升级版本（失败自动回滚）'
    : '校验集群/应用 → 更新 Deployment 镜像 → 等待滚动完成 → 健康检查 → 记录升级版本（失败自动回滚）';
  return at === 'sts'
    ? '校验集群 → 应用 StatefulSet → 应用 Service → 等待就绪 → 健康检查 → 记录版本'
    : '校验集群 → 应用 Deployment → 应用 Service → 等待就绪 → 健康检查 → 记录版本';
});

async function save() {
  // 校验步骤 JSON
  for (let i = 0; i < form.steps.length; i++) {
    const s = form.steps[i];
    if (s._err) { toast(`第 ${i + 1} 个步骤参数错误：${s._err}`, 'err'); return false; }
  }
  const stepsOut = form.steps.map(s => {
    const o = { name: (s.name || '').trim() || s.action, action: s.action };
    Object.keys(s.params || {}).forEach(k => {
      if (k === 'name' || k === 'action') return;
      o[k] = s.params[k];
    });
    return o;
  });
  const body = {
    name: form.name.trim(),
    type: form.type,
    app_type: form.app_type,
    bundle: form.bundle || '',
    steps: stepsOut,
    app: form.app.trim().toLowerCase(),
    namespace: form.namespace.trim() || 'default',
    image: form.image.trim(),
    replicas: parseInt(form.replicas, 10) || 0,
    port: parseInt(form.port, 10) || 80,
    service_type: form.service_type,
    env: form.env,
    description: form.description.trim(),
  };
  if (isEdit.value) await api('/api/pipelines/' + props.pipeline.id, { method: 'PUT', body });
  else await api('/api/pipelines', { method: 'POST', body });
  toast(isEdit.value ? '流水线已保存' : '流水线已创建', 'ok');
  emit('saved');
}
</script>

<template>
  <Modal
    :model-value="modelValue"
    @update:model-value="v => emit('update:modelValue', v)"
    :title="isEdit ? `编辑流水线 · ${pipeline.name}` : '新建流水线'"
    width="860px"
    :ok-text="isEdit ? '保存' : '创建'"
    :action="save"
  >
    <div class="form-grid">
      <label class="field"><span>流水线名称</span><input v-model="form.name" type="text" placeholder="如 部署-web / 发布-mysql-chart"></label>
      <label class="field"><span>流水线类型</span>
        <select v-model="form.type">
          <option value="deploy">部署流水线（创建/更新工作负载 + Service）</option>
          <option value="upgrade">升级流水线（更新镜像，失败自动回滚）</option>
        </select>
      </label>
      <label class="field"><span>部署模式（app_type）</span>
        <select v-model="form.app_type" :disabled="isBundleMode">
          <option v-for="t in meta.app_types" :key="t.value" :value="t.value">{{ t.label }}</option>
          <option v-if="!meta.app_types.length" value="deploy">Deployment</option>
          <option v-if="!meta.app_types.length" value="sts">StatefulSet</option>
          <option v-if="!meta.app_types.length" value="custom">custom</option>
        </select>
      </label>
      <label class="field"><span>命名空间</span><input v-model="form.namespace" type="text" placeholder="default"></label>

      <template v-if="!isBundleMode && !isCustom">
        <label class="field"><span>应用名（小写字母/数字/中划线）</span><input v-model="form.app" type="text" placeholder="如 web"></label>
        <label class="field"><span>镜像地址</span><input v-model="form.image" type="text" placeholder="如 nginx:alpine"></label>
        <label class="field"><span>副本数</span><input v-model="form.replicas" type="number" min="0" max="20"></label>
        <label class="field"><span>容器/服务端口</span><input v-model="form.port" type="number" min="1" max="65535"></label>
        <label class="field"><span>Service 类型</span>
          <select v-model="form.service_type">
            <option v-for="t in ['ClusterIP', 'NodePort', 'LoadBalancer']" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
        <label class="field full"><span>环境变量（每行 KEY=VALUE，可选）</span><textarea v-model="form.env" rows="2" placeholder="APP_ENV=prod"></textarea></label>
      </template>
      <template v-else-if="isBundleMode">
        <label class="field"><span>Release 名称（模板 .Release.Name，默认取应用名或包名）</span><input v-model="form.app" type="text" placeholder="可选，如 my-release"></label>
        <label class="field"><span>副本数覆盖（部分清单使用）</span><input v-model="form.replicas" type="number" min="0" max="20"></label>
      </template>
      <template v-else>
        <div class="field full"><div class="banner banner-warn small">自定义模式（custom）：不使用内置 Deployment/StatefulSet 模板，请上传/选择部署包，或在下方配置自定义步骤（如 <code>apply_yaml</code> 内联 YAML）。</div></div>
      </template>

      <div class="field full">
        <span>部署包（YAML 清单 / zip / tar.gz / Helm chart .tgz）— 选择后以部署包渲染结果为准</span>
        <div class="bundle-row">
          <select id="pl-bundle" v-model="form.bundle" @change="pickBundle(form.bundle)">
            <option value="">不使用部署包（经典应用模式）</option>
            <option v-for="b in bundles" :key="b.name" :value="b.name">{{ b.name }} · {{ b.type }} · {{ fmtBytes(b.size) }}<template v-if="b.error">（解析失败）</template></option>
          </select>
          <button type="button" class="btn btn-sm" :disabled="uploading" @click="fileInput && fileInput.click()">{{ uploading ? '上传中...' : '＋ 上传部署包' }}</button>
          <input ref="fileInput" type="file" accept=".yaml,.yml,.zip,.tar,.gz,.tgz,.tgz" style="display:none" @change="onFilePicked" />
        </div>
        <div v-if="uploading" class="small muted" style="margin-top:6px">正在上传 {{ uploadingName }} ...</div>
        <div v-if="bundleMeta && form.bundle" class="bundle-meta" id="pl-bundle-meta">
          <div class="bm-row">
            <b class="mono">{{ bundleMeta.name }}</b>
            <span v-html="bundleBadge(bundleMeta)"></span>
            <span class="muted small">{{ fmtBytes(bundleMeta.size) }} · 上传于 {{ bundleMeta.uploaded_at || '-' }}</span>
          </div>
          <div v-if="bundleMeta.error" class="bm-row"><span class="badge badge-err">解析失败</span><span class="small" style="color:var(--red)">{{ bundleMeta.error }}</span></div>
          <div v-else class="bm-row small muted">
            <span>资源 {{ (bundleMeta.summary && bundleMeta.summary.resources) || (bundleMeta.manifests && bundleMeta.manifests.docs && bundleMeta.manifests.docs.length) || 0 }} 个</span>
            <span v-if="bundleMeta.summary && bundleMeta.summary.kind_counts" class="mono">{{ Object.entries(bundleMeta.summary.kind_counts).map(([k, v]) => k + '×' + v).join(' / ') }}</span>
            <span v-if="bundleMeta.app_name">应用 {{ bundleMeta.app_name }}</span>
            <span v-if="bundleMeta.values && Object.keys(bundleMeta.values).length">可覆盖参数 {{ Object.keys(bundleMeta.values).join(', ') }}（运行时可在「执行」弹窗填写）</span>
          </div>
        </div>
        <div v-else-if="bundles.length === 0" class="small dim" style="margin-top:6px">尚无部署包，点击「上传部署包」添加。</div>
      </div>

      <div class="field"><span>描述（可选）</span><input v-model="form.description" type="text" placeholder="用途说明"></div>
      <div class="field"><span>生效模式</span><div class="small muted" style="padding-top:8px">app_type = <b>{{ form.app_type }}</b>{{ isBundleMode ? ' · kind = yaml（部署包）' : ' · kind = app' }}</div></div>

      <div class="field full">
        <span>步骤编排（自定义步骤；留空则使用默认步骤）</span>
        <div v-if="form.steps.length" class="step-head">
          <div>#</div><div>步骤名称</div><div>动作 action</div><div>参数（JSON，留空用默认）</div><div></div>
        </div>
        <div class="step-list" id="pl-steps">
          <div v-for="(s, i) in form.steps" :key="i" class="step-row" data-step-row>
            <div class="step-idx">{{ i + 1 }}</div>
            <input class="step-name" v-model="s.name" type="text" :placeholder="actionLabel(s.action)" />
            <select v-model="s.action" @change="changeAction(s)">
              <option v-for="a in meta.step_actions" :key="a.value" :value="a.value">{{ a.label }}（{{ a.value }}）</option>
              <option v-if="!meta.step_actions.some(a => a.value === s.action)" :value="s.action">{{ s.action }}</option>
            </select>
            <textarea
              class="step-params" rows="1" :title="actionHint(s.action)"
              :value="stepParamsText(s)" @change="e => setStepParams(s, e.target.value)"
              :placeholder="actionHint(s.action) || '{}'"
            ></textarea>
            <div class="step-del flex" style="flex-direction:column;gap:0">
              <button type="button" class="btn-link" title="上移" @click="moveStep(i, -1)">↑</button>
              <button type="button" class="btn-link danger" title="删除" @click="removeStep(i)">×</button>
            </div>
            <div v-if="s._err" class="small" style="grid-column:2 / -1;color:var(--red)">{{ s._err }}</div>
            <div v-else class="small dim" style="grid-column:2 / -1">{{ actionHint(s.action) }}</div>
          </div>
        </div>
        <div class="flex" style="margin-top:8px;flex-wrap:wrap;gap:6px">
          <select id="pl-add-step-sel" v-model="addStepSel" style="width:auto;height:30px;font-size:12px">
            <option v-for="a in meta.step_actions" :key="a.value" :value="a.value">{{ a.label }}（{{ a.value }}）</option>
          </select>
          <button type="button" class="btn btn-sm" id="btn-add-step" @click="addStep(addStepSel)">＋ 添加步骤</button>
          <button type="button" class="btn btn-sm" id="btn-add-sts-steps" @click="fillStatefulsetTemplate">填入 StatefulSet 模板</button>
          <button type="button" class="btn btn-sm" @click="form.steps = []">清空步骤</button>
        </div>
        <div v-if="!form.steps.length" class="small muted" style="margin-top:8px">默认步骤：{{ defaultStepsPreview }}</div>
      </div>

      <div class="field full"><div class="hint">步骤按顺序执行，任一步骤失败即终止；<code>upgrade</code> 类型在更新镜像后失败会自动回滚旧镜像。部署包模式会依次执行：校验集群 → 应用部署包 → 等待就绪 → 健康检查 → 记录版本。</div></div>
    </div>
  </Modal>
</template>
