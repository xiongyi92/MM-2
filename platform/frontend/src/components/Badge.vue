<script setup>
defineProps({
  text: { type: [String, Number], default: '' },
  kind: { type: String, default: 'muted' },
});
</script>

<template>
  <span class="badge" :class="'badge-' + kind">{{ text }}</span>
</template>
