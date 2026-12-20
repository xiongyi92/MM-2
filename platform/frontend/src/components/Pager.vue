<script setup>
import { computed } from 'vue';

const props = defineProps({
  total: { type: Number, default: 0 },
  limit: { type: Number, default: 10 },
  offset: { type: Number, default: 0 },
  pageSizes: { type: Array, default: () => [10, 20, 50] },
  compact: { type: Boolean, default: false },
});
const emit = defineEmits(['change']);

const pages = computed(() => Math.max(1, Math.ceil((Number(props.total) || 0) / (Number(props.limit) || 1))));
const page = computed(() => Math.max(1, Math.min(pages.value, Math.floor((Number(props.offset) || 0) / (Number(props.limit) || 1)) + 1)));
const start = computed(() => (props.total ? Number(props.offset) + 1 : 0));
const end = computed(() => Math.min(Number(props.total) || 0, Number(props.offset) + Number(props.limit)));

function go(p) {
  const target = Math.max(1, Math.min(pages.value, p));
  if (target === page.value) return;
  emit('change', { offset: (target - 1) * props.limit, limit: props.limit });
}
function changeSize(e) {
  const limit = Number(e.target.value) || props.limit;
  if (limit === props.limit) return;
  emit('change', { offset: 0, limit });
}
</script>

<template>
  <div class="pager" :class="{ compact }">
    <span class="pager-info">{{ start }}-{{ end }} / {{ total }}</span>
    <div class="pager-btns">
      <button v-if="!compact" class="btn btn-xs" :disabled="page <= 1" title="首页" @click="go(1)">«</button>
      <button class="btn btn-xs" :disabled="page <= 1" @click="go(page - 1)">上一页</button>
      <span v-if="!compact" class="pager-page">{{ page }} / {{ pages }}</span>
      <button class="btn btn-xs" :disabled="page >= pages" @click="go(page + 1)">下一页</button>
      <button v-if="!compact" class="btn btn-xs" :disabled="page >= pages" title="末页" @click="go(pages)">»</button>
      <label v-if="!compact && pageSizes.length" class="pager-size">
        <span>每页</span>
        <select class="inp pager-select" :value="limit" @change="changeSize">
          <option v-for="n in pageSizes" :key="n" :value="n">{{ n }}</option>
        </select>
      </label>
    </div>
  </div>
</template>

<style scoped>
.pager { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 14px; flex-wrap: wrap; }
.pager.compact { padding: 8px 0 0; justify-content: center; flex-direction: column; gap: 6px; }
.pager-info { color: var(--muted); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.pager-btns { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.pager-btns .btn { height: 26px; padding: 0 9px; font-size: 11.5px; }
.pager-page { color: var(--muted); font-size: 11.5px; min-width: 44px; text-align: center; font-variant-numeric: tabular-nums; }
.pager-size { display: inline-flex; align-items: center; gap: 5px; color: var(--muted); font-size: 11.5px; margin-left: 4px; }
.pager-select { width: 62px; height: 26px; padding: 0 4px; font-size: 11.5px; }
</style>
