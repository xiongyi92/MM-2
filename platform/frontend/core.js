'use strict';
/* CloudOps 前端核心：状态、API、组件、图表 */
const App = {
  token: localStorage.getItem('cloudops_token') || '',
  user: localStorage.getItem('cloudops_user') || '',
  timers: [],
  seq: 0,
};
const Views = {};

function $(sel, root) { return (root || document).querySelector(sel); }
function $$(sel, root) { return Array.from((root || document).querySelectorAll(sel)); }

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function fmtBytes(n) {
  if (n == null || isNaN(n)) return '-';
  n = Number(n);
  if (n < 1024) return n + ' B';
  const u = ['KB', 'MB', 'GB', 'TB'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return n.toFixed(n >= 100 ? 0 : 1) + ' ' + u[i];
}
function fmtNum(n, d) {
  if (n == null || isNaN(n)) return '-';
  const v = Number(n);
  if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (Math.abs(v) >= 1e4) return (v / 1e3).toFixed(1) + 'k';
  return d === undefined ? (Math.round(v * 100) / 100).toString() : v.toFixed(d);
}
function fmtUptime(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d > 0) return d + ' 天 ' + h + ' 小时';
  if (h > 0) return h + ' 小时 ' + m + ' 分';
  return m + ' 分钟';
}
function fmtTime(s) {
  if (!s) return '-';
  s = String(s);
  return s.length >= 19 ? s.slice(5, 19) : s;
}
function timeAgo(s) {
  if (!s) return '';
  const t = new Date(String(s).replace(' ', 'T')).getTime();
  if (isNaN(t)) return '';
  const diff = Math.max(0, (Date.now() - t) / 1000);
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
  return Math.floor(diff / 86400) + ' 天前';
}

/* ---------------- API ---------------- */
async function api(path, opts = {}) {
  const headers = { 'Accept': 'application/json' };
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (App.token) headers['Authorization'] = 'Bearer ' + App.token;
  let res;
  try {
    res = await fetch(path, {
      method: opts.method || 'GET', headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch (e) { throw new Error('网络请求失败，请检查平台服务'); }
  if (res.status === 401) {
    if (typeof window.showLogin === 'function') window.showLogin();
    throw new Error('登录已过期，请重新登录');
  }
  let j;
  try { j = await res.json(); } catch (e) { throw new Error('响应解析失败'); }
  if (j.code !== 0) throw new Error(j.msg || '请求失败');
  return j.data;
}

/* ---------------- Toast ---------------- */
function toast(msg, type = 'info') {
  const wrap = document.getElementById('toast-wrap');
  const el = document.createElement('div');
  el.className = 'toast ' + type;
  const ico = type === 'ok' ? '✓' : type === 'err' ? '✕' : type === 'warn' ? '!' : 'i';
  el.innerHTML = `<span style="font-weight:700">${ico}</span><span>${esc(msg)}</span>`;
  wrap.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; setTimeout(() => el.remove(), 320); }, type === 'err' ? 4500 : 2800);
}

/* ---------------- Modal ---------------- */
function openModal(opts) {
  const root = document.getElementById('modal-root');
  const width = opts.width || '560px';
  root.innerHTML = `<div class="modal-mask" id="modal-mask">
    <div class="modal" style="width:${width}">
      <div class="modal-head"><h3>${esc(opts.title || '')}</h3><button class="modal-x" id="modal-x">×</button></div>
      <div class="modal-body">${opts.body || ''}</div>
      <div class="modal-foot">
        ${opts.hideCancel ? '' : `<button class="btn" id="modal-cancel">${esc(opts.cancelText || '取消')}</button>`}
        ${opts.hideOk ? '' : `<button class="btn ${opts.danger ? 'btn-danger' : 'btn-primary'}" id="modal-ok">${esc(opts.okText || '确定')}</button>`}
      </div>
    </div></div>`;
  const mask = $('#modal-mask');
  const close = () => { root.innerHTML = ''; if (opts.onClose) opts.onClose(); };
  $('#modal-x').onclick = close;
  if ($('#modal-cancel')) $('#modal-cancel').onclick = close;
  mask.addEventListener('mousedown', e => { if (e.target === mask && !opts.noMaskClose) close(); });
  if ($('#modal-ok')) {
    $('#modal-ok').onclick = async () => {
      if (!opts.onOk) return close();
      const btn = $('#modal-ok'); btn.disabled = true;
      const old = btn.textContent; btn.textContent = opts.busyText || '处理中...';
      try {
        const ret = await opts.onOk();
        if (ret === false) { btn.disabled = false; btn.textContent = old; return; }
        close();
      } catch (e) { toast(e.message || String(e), 'err'); btn.disabled = false; btn.textContent = old; }
    };
  }
  return { close };
}
function closeModal() { document.getElementById('modal-root').innerHTML = ''; }
function confirmDialog(title, html, onOk, opts = {}) {
  return openModal({ title, body: `<div style="font-size:13px;line-height:1.75">${html}</div>`, width: opts.width || '440px', okText: opts.okText || '确认', danger: opts.danger !== false, onOk });
}

/* ---------------- 小部件 ---------------- */
function badge(text, kind) { return `<span class="badge badge-${kind || 'muted'}">${esc(text)}</span>`; }
function serverBadge(st) {
  const map = { ACTIVE: 'ok', SHUTOFF: 'muted', ERROR: 'err', BUILD: 'info', REBOOT: 'warn', HARD_REBOOT: 'warn', PAUSED: 'warn', SUSPENDED: 'warn', DELETED: 'muted' };
  return badge(st, map[st] || 'info');
}
function podBadge(st) {
  const ok = ['Running', 'Succeeded'];
  if (ok.includes(st)) return badge(st, st === 'Running' ? 'ok' : 'info');
  if (['Pending', 'ContainerCreating', 'NotReady', 'PodInitializing'].includes(st)) return badge(st, 'warn');
  return badge(st, 'err');
}
function runBadge(st) {
  const map = { success: 'ok', failed: 'err', running: 'cyan', pending: 'muted' };
  const txt = { success: '成功', failed: '失败', running: '运行中', pending: '等待中' }[st] || st;
  return badge(txt, map[st] || 'muted');
}
function stepBadge(st) {
  const map = { success: 'ok', failed: 'err', running: 'cyan', pending: 'muted' };
  const txt = { success: '成功', failed: '失败', running: '执行中', pending: '等待' }[st] || st;
  return badge(txt, map[st] || 'muted');
}
function sevKind(sev) {
  if (sev === 'critical' || sev === 'error') return 'critical';
  if (sev === 'warning' || sev === 'warn') return 'warning';
  return 'info';
}
function progressHtml(pct) {
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  const cls = p >= 90 ? 'err' : p >= 75 ? 'warn' : '';
  return `<div class="prog ${cls}"><i style="width:${p.toFixed(1)}%"></i></div>`;
}
function gaugeHtml(pct, opts = {}) {
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  const r = 32, c = 2 * Math.PI * r;
  const off = c * (1 - p / 100);
  const color = opts.color || (p >= 90 ? '#ef4444' : p >= 75 ? '#f59e0b' : '#22d3ee');
  return `<svg viewBox="0 0 84 84" class="gauge">
    <circle cx="42" cy="42" r="${r}" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="7"/>
    <circle cx="42" cy="42" r="${r}" fill="none" stroke="${color}" stroke-width="7" stroke-linecap="round"
      stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}" transform="rotate(-90 42 42)"/>
    <text x="42" y="47" text-anchor="middle" font-size="17" font-weight="700" fill="#e6eefb">${p.toFixed(0)}<tspan font-size="9" fill="#8ea6c4">%</tspan></text>
  </svg>`;
}
function table(cols, rows, empty) {
  if (!rows || !rows.length) return `<div class="empty"><span class="empty-ico">∅</span>${esc(empty || '暂无数据')}</div>`;
  const head = cols.map(c => `<th${c.width ? ` style="width:${c.width}"` : ''}>${esc(c.title)}</th>`).join('');
  const body = rows.map((r, i) => `<tr>${cols.map(c => `<td class="${c.cls || ''}">${c.render ? c.render(r, i) : esc(r[c.key])}</td>`).join('')}</tr>`).join('');
  return `<div class="table-wrap"><table class="tbl"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}
function errBanner(msg) {
  return `<div class="banner banner-err">加载失败：${esc(msg)}</div>`;
}

/* ---------------- 折线图（SVG，自绘） ---------------- */
const CHART_COLORS = ['#22d3ee', '#3b82f6', '#a78bfa', '#34d399', '#fbbf24', '#f87171'];
let _chartUid = 0;

function lineChart(el, opts) {
  const series = (opts.series || []).filter(s => s.points && s.points.length);
  if (!series.length) {
    el.innerHTML = `<div class="chart-empty">${esc(opts.empty || '暂无数据')}</div>`;
    return;
  }
  const W = 640, H = opts.height || 190;
  const padL = 46, padR = 12, padT = 12, padB = 22;
  const iw = W - padL - padR, ih = H - padT - padB;
  let tmin = Infinity, tmax = -Infinity, vmax = -Infinity, vmin = Infinity;
  series.forEach(s => s.points.forEach(p => {
    if (p[0] < tmin) tmin = p[0];
    if (p[0] > tmax) tmax = p[0];
    if (p[1] > vmax) vmax = p[1];
    if (p[1] < vmin) vmin = p[1];
  }));
  if (tmax === tmin) tmax = tmin + 60000;
  let yMin = opts.yMin !== undefined ? opts.yMin : 0;
  let yMax = opts.yMax !== undefined ? opts.yMax : Math.max(vmax * 1.2, opts.minTop || 0);
  if (opts.pct) { yMin = 0; yMax = 100; }
  if (yMax <= yMin) yMax = yMin + 1;
  const X = t => padL + (t - tmin) / (tmax - tmin) * iw;
  const Y = v => padT + (1 - (v - yMin) / (yMax - yMin)) * ih;
  const fmtV = opts.fmt || (v => (opts.pct ? v.toFixed(0) + '%' : fmtNum(v)) + (opts.unit || ''));

  // 网格 + Y 轴
  let grid = '';
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = yMin + (yMax - yMin) * (ticks - i) / ticks;
    const yy = padT + ih * i / ticks;
    grid += `<line x1="${padL}" y1="${yy}" x2="${W - padR}" y2="${yy}" stroke="rgba(148,163,184,.13)" stroke-width="1"/>`;
    grid += `<text x="${padL - 7}" y="${yy + 3.5}" text-anchor="end" font-size="10" fill="#7d93b2">${esc(fmtV(val))}</text>`;
  }
  // X 轴时间
  const tLabel = t => { const d = new Date(t); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  const xTicks = [tmin, tmin + (tmax - tmin) / 2, tmax];
  xTicks.forEach((t, i) => {
    const anchor = i === 0 ? 'start' : i === xTicks.length - 1 ? 'end' : 'middle';
    grid += `<text x="${X(t)}" y="${H - 6}" text-anchor="${anchor}" font-size="10" fill="#7d93b2">${tLabel(t)}</text>`;
  });

  // 折线
  let paths = '';
  const defs = [];
  series.forEach((s, si) => {
    const color = s.color || CHART_COLORS[si % CHART_COLORS.length];
    const pts = s.points;
    let d = '';
    pts.forEach((p, i) => { d += (i === 0 ? 'M' : 'L') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1) + ' '; });
    const uid = 'g' + (++_chartUid);
    if (opts.area !== false) {
      defs.push(`<linearGradient id="${uid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${color}" stop-opacity=".28"/><stop offset="100%" stop-color="${color}" stop-opacity="0"/></linearGradient>`);
      const base = Y(Math.max(yMin, 0));
      const area = d + `L${X(pts[pts.length - 1][0]).toFixed(1)} ${base} L${X(pts[0][0]).toFixed(1)} ${base} Z`;
      paths += `<path d="${area}" fill="url(#${uid})"/>`;
    }
    paths += `<path d="${d}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>`;
  });

  el.innerHTML = `<div class="chart-wrap">
    <svg viewBox="0 0 ${W} ${H}" data-w="${W}" data-h="${H}" data-pl="${padL}" data-pr="${padR}" data-pt="${padT}" data-pb="${padB}">
      <defs>${defs.join('')}</defs>
      ${grid}
      ${paths}
      <line class="vline" x1="0" y1="${padT}" x2="0" y2="${H - padB}" stroke="rgba(226,238,251,.35)" stroke-width="1" stroke-dasharray="3 3" style="display:none"/>
      <circle class="hover-dot" r="3.5" fill="#fff" style="display:none"/>
      <rect class="hover-rect" x="${padL}" y="${padT}" width="${iw}" height="${ih}" fill="transparent"/>
    </svg>
    <div class="chart-tip"></div>
    ${series.length > 1 ? `<div class="chart-legend">${series.map((s, i) => `<span class="lg"><i style="background:${s.color || CHART_COLORS[i % CHART_COLORS.length]}"></i>${esc(s.name || '')}</span>`).join('')}</div>` : ''}
  </div>`;

  // hover 交互
  const wrap = el.querySelector('.chart-wrap');
  const svg = wrap.querySelector('svg');
  const tip = wrap.querySelector('.chart-tip');
  const vline = wrap.querySelector('.vline');
  const dot = wrap.querySelector('.hover-dot');
  const hoverRect = wrap.querySelector('.hover-rect');
  function onMove(ev) {
    const rect = svg.getBoundingClientRect();
    const px = (ev.clientX - rect.left) / rect.width * W;
    if (px < padL || px > W - padR) { tip.style.display = 'none'; vline.style.display = 'none'; dot.style.display = 'none'; return; }
    const t = tmin + (px - padL) / iw * (tmax - tmin);
    let rows = '', bestT = null, bestY = null;
    series.forEach((s, si) => {
      let best = null, bd = Infinity;
      s.points.forEach(p => { const dd = Math.abs(p[0] - t); if (dd < bd) { bd = dd; best = p; } });
      if (!best) return;
      const color = s.color || CHART_COLORS[si % CHART_COLORS.length];
      if (bestT === null) { bestT = best[0]; bestY = Y(best[1]); }
      rows += `<div class="tt-row"><span class="tt-dot" style="background:${color}"></span><span style="color:#8ea6c4">${esc(s.name || '')}</span><b style="margin-left:auto">${esc(fmtV(best[1]))}</b></div>`;
    });
    if (bestT === null) return;
    const cx = X(bestT), cy = Y(series[0].points.reduce((a, p) => Math.abs(p[0] - bestT) < Math.abs(a[0] - bestT) ? p : a)[1]);
    vline.setAttribute('x1', cx); vline.setAttribute('x2', cx); vline.style.display = '';
    dot.setAttribute('cx', cx); dot.setAttribute('cy', cy); dot.style.display = '';
    tip.innerHTML = `<div class="tt-t">${esc(new Date(bestT).toLocaleString('zh-CN', { hour12: false }))}</div>${rows}`;
    tip.style.display = 'block';
    const rect2 = wrap.getBoundingClientRect();
    let left = ev.clientX - rect2.left + 14;
    if (left + tip.offsetWidth > rect2.width) left = ev.clientX - rect2.left - tip.offsetWidth - 12;
    tip.style.left = Math.max(4, left) + 'px';
    tip.style.top = '8px';
  }
  hoverRect.addEventListener('mousemove', onMove);
  hoverRect.addEventListener('mouseleave', () => { tip.style.display = 'none'; vline.style.display = 'none'; dot.style.display = 'none'; });
}

/* 页面定时刷新辅助：视图捕获 App.seq，切换页面后自动失效 */
function setTimer(fn, ms, seq) {
  const id = setInterval(() => { if (seq !== undefined && seq !== App.seq) { clearInterval(id); return; } fn(); }, ms);
  App.timers.push(id);
  return id;
}
function clearTimers() { App.timers.forEach(clearInterval); App.timers = []; }
