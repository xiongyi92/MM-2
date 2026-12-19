/* 通用格式化与 HTML 片段辅助（表格单元格内使用，所有外部数据均已转义） */

export function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function fmtBytes(n) {
  if (n == null || isNaN(n)) return '-';
  n = Number(n);
  if (n < 1024) return n + ' B';
  const u = ['KB', 'MB', 'GB', 'TB'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return n.toFixed(n >= 100 ? 0 : 1) + ' ' + u[i];
}

export function fmtNum(n, d) {
  if (n == null || isNaN(n)) return '-';
  const v = Number(n);
  if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (Math.abs(v) >= 1e4) return (v / 1e3).toFixed(1) + 'k';
  return d === undefined ? (Math.round(v * 100) / 100).toString() : v.toFixed(d);
}

export function fmtUptime(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return d + ' 天 ' + h + ' 小时';
  if (h > 0) return h + ' 小时 ' + m + ' 分';
  return m + ' 分钟';
}

export function fmtTime(s) {
  if (!s) return '-';
  s = String(s);
  return s.length >= 19 ? s.slice(5, 19) : s;
}

export function timeAgo(s) {
  if (!s) return '';
  const t = new Date(String(s).replace(' ', 'T')).getTime();
  if (isNaN(t)) return '';
  const diff = Math.max(0, (Date.now() - t) / 1000);
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
  return Math.floor(diff / 86400) + ' 天前';
}

/* ---------------- 徽标 / 进度条 HTML 片段 ---------------- */
export function badge(text, kind) {
  return `<span class="badge badge-${kind || 'muted'}">${esc(text)}</span>`;
}

export function serverBadge(st) {
  const map = { ACTIVE: 'ok', SHUTOFF: 'muted', ERROR: 'err', BUILD: 'info', REBOOT: 'warn', HARD_REBOOT: 'warn', PAUSED: 'warn', SUSPENDED: 'warn', DELETED: 'muted' };
  return badge(st, map[st] || 'info');
}

export function podBadge(st) {
  const ok = ['Running', 'Succeeded'];
  if (ok.includes(st)) return badge(st, st === 'Running' ? 'ok' : 'info');
  if (['Pending', 'ContainerCreating', 'NotReady', 'PodInitializing'].includes(st)) return badge(st, 'warn');
  return badge(st, 'err');
}

export function runBadge(st) {
  const map = { success: 'ok', failed: 'err', running: 'cyan', pending: 'muted' };
  const txt = { success: '成功', failed: '失败', running: '运行中', pending: '等待中' }[st] || st;
  return badge(txt, map[st] || 'muted');
}

export function stepBadge(st) {
  const map = { success: 'ok', failed: 'err', running: 'cyan', pending: 'muted' };
  const txt = { success: '成功', failed: '失败', running: '执行中', pending: '等待' }[st] || st;
  return badge(txt, map[st] || 'muted');
}

export function typeBadge(type) {
  return `<span class="badge badge-${type === 'upgrade' ? 'purple' : 'info'}">${type === 'upgrade' ? '升级' : '部署'}</span>`;
}

/* 流水线部署模式：deploy（Deployment）/ sts（StatefulSet）/ custom（自定义清单） */
export function appTypeBadge(at, bundle) {
  if (bundle) return `<span class="badge badge-cyan" title="部署包模式：${esc(bundle)}">部署包</span>`;
  if (at === 'sts') return '<span class="badge badge-cyan">StatefulSet</span>';
  if (at === 'custom') return '<span class="badge badge-purple">自定义</span>';
  return '<span class="badge badge-info">Deployment</span>';
}

export function appTypeText(at, bundle) {
  if (bundle) return '部署包';
  if (at === 'sts') return 'StatefulSet';
  if (at === 'custom') return '自定义';
  return 'Deployment';
}

export function bundleBadge(type) {
  const t = String(type || '').toLowerCase();
  if (t === 'chart') return '<span class="badge badge-purple">Chart</span>';
  if (t === 'zip' || t === 'tar' || t === 'tgz' || t === 'gz') return '<span class="badge badge-cyan">归档包</span>';
  return '<span class="badge badge-info">YAML</span>';
}

export function sevKind(sev) {
  if (sev === 'critical' || sev === 'error') return 'critical';
  if (sev === 'warning' || sev === 'warn') return 'warning';
  return 'info';
}

export function progressHtml(pct) {
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  const cls = p >= 90 ? 'err' : p >= 75 ? 'warn' : '';
  return `<div class="prog ${cls}"><i style="width:${p.toFixed(1)}%"></i></div>`;
}
