<script setup>
import Modal from './Modal.vue';

defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '' },
  message: { type: String, default: '' },
  okText: { type: String, default: '确认' },
  width: { type: String, default: '440px' },
  danger: { type: Boolean, default: true },
  action: { type: Function, default: null },
});
const emit = defineEmits(['update:modelValue']);
</script>

<template>
  <Modal
    :model-value="modelValue"
    @update:model-value="v => emit('update:modelValue', v)"
    :title="title"
    :width="width"
    :ok-text="okText"
    :danger="danger"
    :action="action"
  >
    <div style="font-size:13px;line-height:1.75" v-html="message"></div>
  </Modal>
</template>
