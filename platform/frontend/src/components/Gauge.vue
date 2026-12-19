<script setup>
import { computed } from 'vue';

const props = defineProps({
  value: { type: [Number, String], default: 0 },
  label: { type: String, default: '' },
  sub: { type: String, default: '' },
  color: { type: String, default: '' },
});

const p = computed(() => Math.max(0, Math.min(100, Number(props.value) || 0)));
const r = 32;
const c = 2 * Math.PI * r;
const dash = computed(() => c.toFixed(1));
const offset = computed(() => (c * (1 - p.value / 100)).toFixed(1));
const stroke = computed(() => props.color || (p.value >= 90 ? '#ef4444' : p.value >= 75 ? '#f59e0b' : '#22d3ee'));
</script>

<template>
  <div class="gauge-box">
    <svg viewBox="0 0 84 84" class="gauge">
      <circle cx="42" cy="42" :r="r" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="7" />
      <circle
        cx="42" cy="42" :r="r" fill="none" :stroke="stroke" stroke-width="7" stroke-linecap="round"
        :stroke-dasharray="dash" :stroke-dashoffset="offset" transform="rotate(-90 42 42)"
      />
      <text x="42" y="47" text-anchor="middle" font-size="17" font-weight="700" fill="#e6eefb">
        {{ p.toFixed(0) }}<tspan font-size="9" fill="#8ea6c4">%</tspan>
      </text>
    </svg>
    <div class="gauge-info">
      <div class="g-val">{{ label }}</div>
      <div class="g-sub">{{ sub }}</div>
    </div>
  </div>
</template>
