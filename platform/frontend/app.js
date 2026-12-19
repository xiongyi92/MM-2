'use strict';
/* CloudOps 启动、导航与路由 */

const ROUTES_DEF = [
  { path: 'overview', title: '总览', sub: 'I / P / S 三层资源全局视图', view: 'overview', group: '总览', icon: '◈' },
  { path: 'iaas/servers', title: '虚拟机', sub: 'OpenStack 实例管理', view: 'iaasServers', group: 'I 层 · 基础设施', icon: '▣' },
  { path: 'iaas/resources', title: '网络与镜像', sub: '镜像 / 网络 / 子网 / 浮动 IP / 路由 / 配额', view: 'iaasResources', group: 'I 层 · 基础设施', icon: '⬡' },
  { path: 'paas/nodes', title: '集群节点', sub: 'Kubernetes 节点与命名空间', view: 'paasNodes', group: 'P 层 · 容器平台', icon: '⬢' },
  { path: 'paas/workloads', title: '工作负载', sub: 'Deployment / Pod / Service 管理', view: 'paasWorkloads', group: 'P 层 · 容器平台', icon: '▤' },
  { path: 'paas/events', title: '集群事件', sub: 'Kubernetes Events', view: 'paasEvents', group: 'P 层 · 容器平台', icon: '⚑' },
  { path: 'saas/database', title: '数据库管理', sub: 'MariaDB 状态监控 / 库表 / 备份', view: 'saasDatabase', group: 'S 层 · 服务与中间件', icon: '⛁' },
  { path: 'saas/middleware', title: '中间件管理', sub: 'RabbitMQ / Memcached / Open vSwitch / 系统服务', view: 'saasMiddleware', group: 'S 层 · 服务与中间件', icon: '⚙' },
  { path: 'monitor', title: '性能监控', sub: 'Prometheus 指标趋势与抓取目标', view: 'monitor', group: '监控与告警', icon: '∿' },
  { path: 'alerts', title: '告警管理', sub: 'Alertmanager 告警 / 静默 / 规则 / 历史', view: 'alerts', group: '监控与告警', icon: '⚠' },
  { path: 'pipelines', title: '部署流水线', sub: '应用部署流水线与运行记录', view: 'pipelines', group: '流水线', icon: '⇪' },
  { path: 'upgrades', title: '升级流水线', sub: '应用版本升级、历史与回滚', view: 'upgrades', group: '流水线', icon: '⇧' },
  { path: 'audit', title: '审计日志', sub: '平台操作记录', view: 'audit', group: '系统', icon: '☰' },
];

function buildNav() {
  const nav = document.getElementById('nav');
  let html = '', lastGroup = '';
  ROUTES_DEF.forEach(r => {
    if (r.group !== lastGroup) { html += `<div class="nav-group">${esc(r.group)}</div>`; lastGroup = r.group; }
    html += `<a class="nav-item" data-path="${r.path}" href="#/${r.path}"><span class="ico">${r.icon}</span><span>${esc(r.title)}</span></a>`;
  });
  nav.innerHTML = html;
}

function parseHash() {
  const h = (location.hash || '#/overview').replace(/^#\/?/, '');
  return h.split('?')[0] || 'overview';
}

function currentRoute() {
  const path = parseHash();
  return ROUTES_DEF.find(r => r.path === path) || ROUTES_DEF[0];
}

function navigate() {
  clearTimers();
  App.seq++;
  const r = currentRoute();
  document.getElementById('page-title').textContent = r.title;
  document.getElementById('page-sub').textContent = r.sub || '';
  document.title = r.title + ' · CloudOps 云管平台';
  $$('#nav .nav-item').forEach(a => a.classList.toggle('active', a.dataset.path === r.path));
  const content = document.getElementById('content');
  content.innerHTML = '';
  const fn = Views[r.view];
  if (!fn) { content.innerHTML = `<div class="empty">页面未实现</div>`; return; }
  Promise.resolve(fn(content, r)).catch(e => {
    content.innerHTML = `<div class="banner banner-err">页面渲染失败：${esc(e && e.message ? e.message : e)}</div>`;
  });
}

function showLogin() {
  clearTimers();
  App.token = ''; App.user = '';
  localStorage.removeItem('cloudops_token');
  localStorage.removeItem('cloudops_user');
  closeModal();
  document.getElementById('app').style.display = 'none';
  document.getElementById('login-page').style.display = 'flex';
  setTimeout(() => { const el = document.getElementById('login-pass'); if (el) el.focus(); }, 60);
}

function showApp() {
  document.getElementById('login-page').style.display = 'none';
  document.getElementById('app').style.display = 'flex';
  document.getElementById('user-name').textContent = App.user || 'admin';
  buildNav();
  if (!location.hash || location.hash === '#/') {
    location.hash = '#/overview';
  } else {
    navigate();
  }
}

async function doLogin(e) {
  e.preventDefault();
  const err = document.getElementById('login-err');
  err.textContent = '';
  const btn = document.getElementById('login-btn');
  btn.disabled = true; btn.textContent = '登录中...';
  try {
    const d = await api('/api/login', {
      method: 'POST',
      body: { username: document.getElementById('login-user').value.trim(), password: document.getElementById('login-pass').value },
    });
    App.token = d.token; App.user = d.user;
    localStorage.setItem('cloudops_token', d.token);
    localStorage.setItem('cloudops_user', d.user);
    document.getElementById('login-pass').value = '';
    showApp();
  } catch (ex) {
    err.textContent = ex.message || '登录失败';
  }
  btn.disabled = false; btn.textContent = '登 录';
}

window.showLogin = showLogin;

window.addEventListener('hashchange', () => { if (App.token) navigate(); });

window.addEventListener('DOMContentLoaded', async () => {
  document.getElementById('login-form').addEventListener('submit', doLogin);
  document.getElementById('btn-refresh').onclick = () => navigate();
  document.getElementById('btn-logout').onclick = async () => {
    try { await api('/api/logout', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
    showLogin();
  };
  if (App.token) {
    try {
      const me = await api('/api/me');
      App.user = me.user;
      showApp();
    } catch (e) { showLogin(); }
  } else {
    showLogin();
  }
});
