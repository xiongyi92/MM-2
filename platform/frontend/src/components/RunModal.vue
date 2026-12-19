<script setup>
import { ref, watch, onUnmounted } from 'vue';
import Modal from './Modal.vue';
import { api } from '../api';
import { runBadge, stepBadge, fmtTime } from '../utils';

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  runId: { type: [Number, String], default: null },
});
const emit = defineEmits(['update:modelValue', 'finished']);

const run = ref(null);
const error = ref('');
let timer = null;
let stopped = false;
let doneCalled = false;

function stop() {
  stopped = true;
  if (timer) { clearTimeout(timer); timer = null; }
}

function finish() {
  if (!doneCalled) { doneCalled = true; emit('finished'); }
}

async function tick() {
  if (stopped) return;
  try {
    run.value = await api('/api/pipelines/runs/' + props.runId);
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
    return;
  }
  if (run.value.status === 'running' || run.value.status === 'pending') {
    timer = setTimeout(tick, 1500);
  } else {
    finish();
  }
}

watch(() => [props.modelValue, props.runId], ([show, id]) => {
  if (show && id) {
    stop();
    stopped = false;
    doneCalled = false;
    run.value = null;
    error.value = '';
    tick();
  } else {
    stop();
    finish();
  }
});

onUnmounted(stop);

function close() {
  emit('update:modelValue', false);
  stop();
  finish();
}
</script>

<template>
  <Modal :model-value="modelValue" @update:model-value="v => emit('update:modelValue', v)" @close="close" :title="`流水线运行 #${runId}`" width="680px" hide-ok cancel-text="关闭">
    <div v-if="error" class="banner banner-err">加载失败：{{ error }}</div>
    <div v-else-if="!run" class="loading"><span class="spinner"></span>加载运行详情...</div>
    <template v-else>
      <div class="flex" style="justify-content:space-between;margin-bottom:12px;flex-wrap:wrap;gap:8px">
        <div class="flex">
          <span v-html="runBadge(run.status)"></span>
          <b>{{ run.pipeline_name }}</b>
          <span class="badge" :class="run.type === 'upgrade' ? 'badge-purple' : 'badge-info'">{{ run.type === 'upgrade' ? '升级' : '部署' }}</span>
        </div>
        <span class="muted small">{{ run.namespace }}/{{ run.app }} · {{ run.started_at || '' }}<template v-if="run.finished_at"> → {{ String(run.finished_at).slice(11) }}</template></span>
      </div>
      <div class="timeline">
        <div v-for="(s, i) in (run.steps || [])" :key="i" class="tl-item" :class="s.status">
          <div class="tl-name">
            {{ s.name }} <span v-html="stepBadge(s.status)"></span>
            <span class="tl-time">{{ fmtTime(s.started_at) }}</span>
          </div>
          <div v-if="s.detail" class="tl-detail">{{ s.detail }}</div>
        </div>
        <div v-if="!(run.steps || []).length" class="empty">等待步骤执行...</div>
      </div>
    </template>
  </Modal>
</template>
