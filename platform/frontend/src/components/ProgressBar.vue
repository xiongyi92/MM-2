<script setup>
import { computed } from 'vue';

const props = defineProps({
  value: { type: [Number, String], default: 0 },
});

const p = computed(() => Math.max(0, Math.min(100, Number(props.value) || 0)));
const cls = computed(() => (p.value >= 90 ? 'err' : p.value >= 75 ? 'warn' : ''));
</script>

<template>
  <div class="prog" :class="cls"><i :style="{ width: p.toFixed(1) + '%' }"></i></div>
</template>
