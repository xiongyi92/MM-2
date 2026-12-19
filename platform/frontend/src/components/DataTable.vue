<script setup>
defineProps({
  columns: { type: Array, default: () => [] },
  rows: { type: Array, default: () => [] },
  empty: { type: String, default: '暂无数据' },
});
</script>

<template>
  <div v-if="!rows || !rows.length" class="empty">
    <span class="empty-ico">∅</span>{{ empty }}
  </div>
  <div v-else class="table-wrap">
    <table class="tbl">
      <thead>
        <tr>
          <th v-for="(c, i) in columns" :key="i" :style="c.width ? { width: c.width } : null">{{ c.title }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(r, i) in rows" :key="i">
          <td v-for="(c, j) in columns" :key="j" :class="c.cls">
            <span v-if="c.html" class="cell-html" v-html="c.html(r)"></span>
            <template v-else>{{ r[c.key] }}</template>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
