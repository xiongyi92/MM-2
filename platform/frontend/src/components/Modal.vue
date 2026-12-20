<script setup>
import { ref } from 'vue';
import { toast } from '../api';

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '' },
  width: { type: String, default: '560px' },
  okText: { type: String, default: '确定' },
  cancelText: { type: String, default: '取消' },
  busyText: { type: String, default: '处理中...' },
  danger: { type: Boolean, default: false },
  hideOk: { type: Boolean, default: false },
  hideCancel: { type: Boolean, default: false },
  noMaskClose: { type: Boolean, default: false },
  action: { type: Function, default: null },
});

const emit = defineEmits(['update:modelValue', 'close']);
const busy = ref(false);

function close() {
  if (busy.value) return;
  emit('update:modelValue', false);
  emit('close');
}

async function onOk() {
  if (!props.action) return close();
  busy.value = true;
  try {
    const ret = await props.action();
    if (ret === false) return;
    busy.value = false;
    close();
  } catch (e) {
    toast((e && e.message) || String(e), 'err');
  } finally {
    busy.value = false;
  }
}

function onMaskDown(e) {
  if (e.target === e.currentTarget && !props.noMaskClose) close();
}
</script>

<template>
  <Teleport to="body">
    <div v-if="modelValue" class="modal-mask" @mousedown="onMaskDown">
      <div class="modal" :style="{ width }">
        <div class="modal-head">
          <h3>{{ title }}</h3>
          <button class="modal-x" @click="close">×</button>
        </div>
        <div class="modal-body"><slot /></div>
        <div class="modal-foot">
          <button v-if="!hideCancel" class="btn" :disabled="busy" @click="close">{{ cancelText }}</button>
          <button v-if="!hideOk" class="btn" :class="danger ? 'btn-danger' : 'btn-primary'" :disabled="busy" @click="onOk">
            {{ busy ? busyText : okText }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
