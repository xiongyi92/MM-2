<script setup>
defineProps({
  label: { type: String, default: '' },
});
</script>

<template>
  <div class="card" style="padding:12px 14px">
    <div class="kpi-label">{{ label }}</div>
    <div class="kpi-value" style="font-size:20px;margin-top:2px"><slot name="value" /></div>
    <div class="kpi-sub"><slot name="sub" /></div>
  </div>
</template>
