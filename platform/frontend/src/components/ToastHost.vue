<script setup>
import { toasts } from '../api';

const ico = t => (t === 'ok' ? '✓' : t === 'err' ? '✕' : t === 'warn' ? '!' : 'i');
</script>

<template>
  <div id="toast-wrap" class="toast-wrap">
    <div v-for="t in toasts" :key="t.id" class="toast" :class="t.type">
      <span style="font-weight:700">{{ ico(t.type) }}</span>
      <span>{{ t.msg }}</span>
    </div>
  </div>
</template>
