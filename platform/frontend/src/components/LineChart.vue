<script setup>
import { computed, ref } from 'vue';
import { fmtNum } from '../utils';

const CHART_COLORS = ['#22d3ee', '#3b82f6', '#a78bfa', '#34d399', '#fbbf24', '#f87171'];
let chartSeq = 0;

const props = defineProps({
  series: { type: Array, default: () => [] },
  height: { type: Number, default: 190 },
  pct: { type: Boolean, default: false },
  unit: { type: String, default: '' },
  yMin: { type: Number, default: undefined },
  yMax: { type: Number, default: undefined },
  minTop: { type: Number, default: 0 },
  fmt: { type: Function, default: null },
  area: { type: Boolean, default: true },
  empty: { type: String, default: '暂无数据' },
});

const wrapRef = ref(null);
const svgRef = ref(null);
const hover = ref(null);

const geo = computed(() => {
  const W = 640, H = props.height;
  const padL = 46, padR = 12, padT = 12, padB = 22;
  const iw = W - padL - padR, ih = H - padT - padB;
  const list = (props.series || []).filter(s => s.points && s.points.length);
  const fmtV = props.fmt || (v => (props.pct ? v.toFixed(0) + '%' : fmtNum(v)) + (props.unit || ''));

  if (!list.length) {
    return { W, H, padL, padR, padT, padB, iw, ih, series: [], grid: [], xTicks: [], tmin: 0, tmax: 1, yMin: 0, yMax: 1, fmtV };
  }

  let tmin = Infinity, tmax = -Infinity, vmax = -Infinity, vmin = Infinity;
  list.forEach(s => s.points.forEach(p => {
    if (p[0] < tmin) tmin = p[0];
    if (p[0] > tmax) tmax = p[0];
    if (p[1] > vmax) vmax = p[1];
    if (p[1] < vmin) vmin = p[1];
  }));
  if (tmax === tmin) tmax = tmin + 60000;

  let yMin = props.yMin !== undefined ? props.yMin : 0;
  let yMax = props.yMax !== undefined ? props.yMax : Math.max(vmax * 1.2, props.minTop || 0);
  if (props.pct) { yMin = 0; yMax = 100; }
  if (yMax <= yMin) yMax = yMin + 1;

  const X = t => padL + (t - tmin) / (tmax - tmin) * iw;
  const Y = v => padT + (1 - (v - yMin) / (yMax - yMin)) * ih;

  // 网格与 Y 轴刻度
  const grid = [];
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = yMin + (yMax - yMin) * (ticks - i) / ticks;
    const yy = padT + ih * i / ticks;
    grid.push({ y: yy, label: fmtV(val) });
  }

  // X 轴时间刻度
  const tLabel = t => {
    const d = new Date(t);
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  };
  const ts = [tmin, tmin + (tmax - tmin) / 2, tmax];
  const xTicks = ts.map((t, i) => ({
    x: X(t),
    label: tLabel(t),
    anchor: i === 0 ? 'start' : i === ts.length - 1 ? 'end' : 'middle',
  }));

  // 折线
  const series = list.map((s, si) => {
    const color = s.color || CHART_COLORS[si % CHART_COLORS.length];
    const pts = s.points;
    let d = '';
    pts.forEach((p, i) => { d += (i === 0 ? 'M' : 'L') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1) + ' '; });
    const base = Y(Math.max(yMin, 0));
    const areaPath = d + `L${X(pts[pts.length - 1][0]).toFixed(1)} ${base} L${X(pts[0][0]).toFixed(1)} ${base} Z`;
    return {
      name: s.name || '',
      color,
      d,
      areaPath,
      uid: 'g' + (++chartSeq),
      points: pts,
      srcIndex: si,
    };
  });

  return { W, H, padL, padR, padT, padB, iw, ih, series, grid, xTicks, tmin, tmax, yMin, yMax, fmtV, X, Y };
});

const hasData = computed(() => geo.value.series.length > 0);

function onMove(ev) {
  const g = geo.value;
  if (!hasData.value || !svgRef.value) return;
  const rect = svgRef.value.getBoundingClientRect();
  const px = (ev.clientX - rect.left) / rect.width * g.W;
  if (px < g.padL || px > g.W - g.padR) { hover.value = null; return; }

  const t = g.tmin + (px - g.padL) / g.iw * (g.tmax - g.tmin);
  const rows = [];
  let bestT = null, bestY = null;

  g.series.forEach(s => {
    let best = null, bd = Infinity;
    s.points.forEach(p => {
      const dd = Math.abs(p[0] - t);
      if (dd < bd) { bd = dd; best = p; }
    });
    if (!best) return;
    if (bestT === null) { bestT = best[0]; bestY = g.Y(best[1]); }
    rows.push({ name: s.name, color: s.color, value: g.fmtV(best[1]) });
  });
  if (bestT === null) { hover.value = null; return; }

  const wrapRect = wrapRef.value.getBoundingClientRect();
  let left = ev.clientX - wrapRect.left + 14;
  if (left + 180 > wrapRect.width) left = ev.clientX - wrapRect.left - 190;
  hover.value = {
    x: g.X(bestT),
    y: bestY,
    time: new Date(bestT).toLocaleString('zh-CN', { hour12: false }),
    rows,
    tipLeft: Math.max(4, left),
  };
}
</script>

<template>
  <div class="chart-wrap" ref="wrapRef">
    <svg
      v-if="hasData"
      ref="svgRef"
      :viewBox="`0 0 ${geo.W} ${geo.H}`"
      @mousemove="onMove"
      @mouseleave="hover = null"
    >
      <defs>
        <linearGradient v-for="(s, i) in geo.series" :key="'g' + i" :id="s.uid" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" :stop-color="s.color" stop-opacity=".28" />
          <stop offset="100%" :stop-color="s.color" stop-opacity="0" />
        </linearGradient>
      </defs>

      <template v-for="(g, i) in geo.grid" :key="'gr' + i">
        <line :x1="geo.padL" :y1="g.y" :x2="geo.W - geo.padR" :y2="g.y" stroke="rgba(148,163,184,.13)" stroke-width="1" />
        <text :x="geo.padL - 7" :y="g.y + 3.5" text-anchor="end" font-size="10" fill="#7d93b2">{{ g.label }}</text>
      </template>

      <text
        v-for="(xt, i) in geo.xTicks" :key="'xt' + i"
        :x="xt.x" :y="geo.H - 6" :text-anchor="xt.anchor" font-size="10" fill="#7d93b2"
      >{{ xt.label }}</text>

      <template v-for="(s, i) in geo.series" :key="'s' + i">
        <path v-if="area" :d="s.areaPath" :fill="`url(#${s.uid})`" />
        <path :d="s.d" fill="none" :stroke="s.color" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" />
      </template>

      <template v-if="hover">
        <line :x1="hover.x" :x2="hover.x" :y1="geo.padT" :y2="geo.H - geo.padB" stroke="rgba(226,238,251,.35)" stroke-width="1" stroke-dasharray="3 3" />
        <circle :cx="hover.x" :cy="hover.y" r="3.5" fill="#fff" />
      </template>

      <rect :x="geo.padL" :y="geo.padT" :width="geo.iw" :height="geo.ih" fill="transparent" />
    </svg>
    <div v-else class="chart-empty">{{ empty }}</div>

    <div v-if="hover" class="chart-tip" :style="{ display: 'block', left: hover.tipLeft + 'px', top: '8px' }">
      <div class="tt-t">{{ hover.time }}</div>
      <div class="tt-row" v-for="(r, i) in hover.rows" :key="i">
        <span class="tt-dot" :style="{ background: r.color }"></span>
        <span style="color:#8ea6c4">{{ r.name }}</span>
        <b style="margin-left:auto">{{ r.value }}</b>
      </div>
    </div>

    <div v-if="geo.series.length > 1" class="chart-legend">
      <span class="lg" v-for="(s, i) in geo.series" :key="i">
        <i :style="{ background: s.color }"></i>{{ s.name }}
      </span>
    </div>
  </div>
</template>
