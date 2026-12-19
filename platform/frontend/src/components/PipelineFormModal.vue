<script setup>
import { reactive, watch } from 'vue';
import Modal from './Modal.vue';
import { api, toast } from '../api';

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  pipeline: { type: Object, default: null },
});
const emit = defineEmits(['update:modelValue', 'saved']);

const form = reactive({
  name: '', type: 'deploy', app: '', namespace: 'default', image: '',
  replicas: 1, port: 80, service_type: 'ClusterIP', env: '', description: '',
});

watch(() => props.modelValue, (show) => {
  if (!show) return;
  const p = props.pipeline || {};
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
});

async function save() {
  const isEdit = !!(props.pipeline && props.pipeline.id);
  const body = {
    name: form.name.trim(),
    type: form.type,
    app: form.app.trim().toLowerCase(),
    namespace: form.namespace.trim() || 'default',
    image: form.image.trim(),
    replicas: parseInt(form.replicas, 10),
    port: parseInt(form.port, 10),
    service_type: form.service_type,
    env: form.env,
    description: form.description.trim(),
  };
  if (isEdit) await api('/api/pipelines/' + props.pipeline.id, { method: 'PUT', body });
  else await api('/api/pipelines', { method: 'POST', body });
  toast(isEdit ? '流水线已保存' : '流水线已创建', 'ok');
  emit('saved');
}
</script>

<template>
  <Modal
    :model-value="modelValue"
    @update:model-value="v => emit('update:modelValue', v)"
    :title="pipeline && pipeline.id ? `编辑流水线 · ${pipeline.name}` : '新建流水线'"
    width="640px"
    :ok-text="pipeline && pipeline.id ? '保存' : '创建'"
    :action="save"
  >
    <div class="form-grid">
      <label class="field"><span>流水线名称</span><input v-model="form.name" type="text" placeholder="如 部署-web"></label>
      <label class="field"><span>类型</span>
        <select v-model="form.type">
          <option value="deploy">部署流水线（创建/更新 Deployment + Service）</option>
          <option value="upgrade">升级流水线（更新镜像并支持回滚）</option>
        </select>
      </label>
      <label class="field"><span>应用名（小写字母/数字/中划线）</span><input v-model="form.app" type="text" placeholder="如 web"></label>
      <label class="field"><span>命名空间</span><input v-model="form.namespace" type="text" placeholder="default"></label>
      <label class="field full"><span>镜像地址</span><input v-model="form.image" type="text" placeholder="如 nginx:alpine"></label>
      <label class="field"><span>副本数</span><input v-model="form.replicas" type="number" min="0" max="20"></label>
      <label class="field"><span>容器/服务端口</span><input v-model="form.port" type="number" min="1" max="65535"></label>
      <label class="field"><span>Service 类型</span>
        <select v-model="form.service_type">
          <option v-for="t in ['ClusterIP', 'NodePort', 'LoadBalancer']" :key="t" :value="t">{{ t }}</option>
        </select>
      </label>
      <label class="field"><span>描述（可选）</span><input v-model="form.description" type="text"></label>
      <label class="field full"><span>环境变量（每行 KEY=VALUE，可选）</span><textarea v-model="form.env" rows="3" placeholder="APP_ENV=prod"></textarea></label>
      <div class="field full"><div class="hint">部署流水线会依次执行：校验集群 → 应用 Deployment → 应用 Service → 等待滚动就绪 → 健康检查 → 记录版本；升级流水线会记录旧镜像，失败时自动回滚。</div></div>
    </div>
  </Modal>
</template>
