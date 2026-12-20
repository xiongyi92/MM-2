<script setup>
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, auth, setAuth, toast } from './api';
import { branding, loadBranding } from './branding';
import { routes } from './router';
import { locale, toggleLocale } from './i18n';
import { playAlertSound, unlockAudio } from './sound';
import ToastHost from './components/ToastHost.vue';

const route = useRoute();
const router = useRouter();
const refreshTick = ref(0);
provide('refreshTick', refreshTick);

const isLogin = computed(() => route.path === '/login');
const pageTitle = computed(() => (route.meta && route.meta.title) || '');
const pageSub = computed(() => (route.meta && route.meta.sub) || '');
const avatarText = computed(() => (auth.user || 'admin').slice(0, 1).toUpperCase());
const brandLogo = computed(() => branding.logo || 'CO');
const brandName = computed(() => branding.name || 'CloudOps');
const brandSub = computed(() => branding.subtitle || '云管平台');
const brandFooter = computed(() => branding.footer || 'IaaS · PaaS · SaaS 统一管理');

/* ---------------- 主题（深色 / 浅色） ---------------- */
const theme = ref(localStorage.getItem('cloudops_theme') || 'dark');
function applyTheme(t) {
  theme.value = t === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme.value;
  localStorage.setItem('cloudops_theme', theme.value);
}
function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark');
}
// 供设置页同步（同一页面内修改主题）
provide('setTheme', applyTheme);

/* ---------------- 告警提示音 ---------------- */
const storedSound = localStorage.getItem('cloudops_sound');
const soundOn = ref(storedSound === null ? true : storedSound === '1');
watch(soundOn, v => localStorage.setItem('cloudops_sound', v ? '1' : '0'));
provide('soundOn', soundOn);
function toggleSound() {
  soundOn.value = !soundOn.value;
  if (soundOn.value) { unlockAudio(); playAlertSound('info', true); toast('告警提示音已开启', 'ok'); }
  else toast('告警提示音已关闭', 'info');
}

/* ---------------- 全局配置（主题/提示音默认值） ---------------- */
let settingsLoaded = false;
async function loadPlatformSettings() {
  if (!auth.token) return;
  try {
    const s = await api('/api/settings');
    const p = s.platform || {};
    // 主题：本地未显式选择过时使用平台默认
    if (!localStorage.getItem('cloudops_theme') && p.theme) applyTheme(p.theme);
    // 提示音：本地未设置过时使用平台默认
    if (localStorage.getItem('cloudops_sound') === null && typeof p.sound === 'boolean') soundOn.value = p.sound;
    settingsLoaded = true;
  } catch (e) { /* 忽略：登录页或暂时不可用 */ }
}

/* ---------------- 全局告警轮询：新告警提示音 ---------------- */
const knownFp = new Set();
let fpInit = false;
let alertTimer = null;
const activeCount = ref(0);
let failCount = 0;

async function pollAlerts() {
  if (!auth.token) return;
  try {
    const d = await api('/api/alerts');
    failCount = 0;
    const list = (d.alerts || []).filter(a => a && !a.silenced && !a.inhibited && (a.state || 'active') === 'active');
    activeCount.value = list.length;
    const cur = new Set(list.map(a => a.fingerprint || (a.alertname + '|' + a.instance)));
    if (!fpInit) {
      // 首次仅建立基线，不发声
      cur.forEach(x => knownFp.add(x));
      fpInit = true;
      return;
    }
    const fresh = list.filter(a => !knownFp.has(a.fingerprint || (a.alertname + '|' + a.instance)));
    // 清理已恢复的告警指纹（再次触发时可再次提示）
    for (const fp of Array.from(knownFp)) if (!cur.has(fp)) knownFp.delete(fp);
    cur.forEach(x => knownFp.add(x));
    if (fresh.length) {
      // 取最高级别
      const rank = { critical: 3, warning: 2, info: 1 };
      let top = 'info';
      fresh.forEach(a => { if ((rank[a.severity] || 0) > (rank[top] || 0)) top = a.severity; });
      playAlertSound(top, soundOn.value);
      fresh.slice(0, 3).forEach(a => {
        toast(`新告警 [${a.severity}] ${a.alertname}${a.instance ? ' @ ' + a.instance : ''}`, a.severity === 'critical' ? 'err' : 'warn');
      });
      if (fresh.length > 3) toast(`另有 ${fresh.length - 3} 条新告警`, 'warn');
    }
  } catch (e) {
    failCount++;
    // 连续失败（如登出/过期）停止轮询
    if (failCount >= 5) stopAlerts();
  }
}

function startAlerts() {
  if (alertTimer) return;
  fpInit = false; knownFp.clear();
  pollAlerts();
  alertTimer = setInterval(pollAlerts, 15000);
}
function stopAlerts() {
  if (alertTimer) { clearInterval(alertTimer); alertTimer = null; }
  fpInit = false; knownFp.clear(); activeCount.value = 0;
}

/* 首次用户交互解锁音频上下文（浏览器自动播放策略） */
function onFirstInteract() {
  unlockAudio();
  window.removeEventListener('pointerdown', onFirstInteract, true);
  window.removeEventListener('keydown', onFirstInteract, true);
}

// 按分组组织侧边导航
const navGroups = computed(() => {
  const groups = [];
  routes.forEach(r => {
    if (!r.meta || !r.meta.group) return;
    let g = groups.find(x => x.name === r.meta.group);
    if (!g) { g = { name: r.meta.group, items: [] }; groups.push(g); }
    g.items.push(r);
  });
  return groups;
});

/* ---------------- 侧边栏分组层级展开 / 折叠（持久化） ---------------- */
const NAV_COLLAPSE_KEY = 'cloudops_nav_collapsed';
function loadCollapsedGroups() {
  try {
    const arr = JSON.parse(localStorage.getItem(NAV_COLLAPSE_KEY) || '[]');
    return new Set(Array.isArray(arr) ? arr : []);
  } catch (e) { return new Set(); }
}
const collapsedGroups = ref(loadCollapsedGroups());
const activeGroup = computed(() => (route.meta && route.meta.group) || '');

function persistCollapsed() {
  localStorage.setItem(NAV_COLLAPSE_KEY, JSON.stringify(Array.from(collapsedGroups.value)));
}
function isGroupCollapsed(name) {
  return collapsedGroups.value.has(name);
}
function toggleGroup(name) {
  const next = new Set(collapsedGroups.value);
  if (next.has(name)) next.delete(name);
  else next.add(name);
  collapsedGroups.value = next;
  persistCollapsed();
}
function expandGroup(name) {
  if (!name || !collapsedGroups.value.has(name)) return;
  const next = new Set(collapsedGroups.value);
  next.delete(name);
  collapsedGroups.value = next;
  persistCollapsed();
}
const allGroupsCollapsed = computed(() =>
  navGroups.value.length > 0 && navGroups.value.every(g => collapsedGroups.value.has(g.name)));
function toggleAllGroups() {
  collapsedGroups.value = allGroupsCollapsed.value
    ? new Set()
    : new Set(navGroups.value.map(g => g.name));
  persistCollapsed();
}
// 路由切换时自动展开当前页面所在分组
watch(() => route.path, () => expandGroup(activeGroup.value));

function refresh() {
  refreshTick.value++;
}

async function logout() {
  try { await api('/api/logout', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
  setAuth('', '');
  stopAlerts();
  router.push('/login');
}

watch(() => route.path, (p) => {
  if (p === '/login') stopAlerts();
  else if (auth.token) startAlerts();
});

watch(() => auth.token, (t) => {
  if (t) { if (route.path !== '/login') startAlerts(); }
  else stopAlerts();
});

onMounted(async () => {
  window.addEventListener('pointerdown', onFirstInteract, true);
  window.addEventListener('keydown', onFirstInteract, true);
  // 加载平台品牌与默认主题（无需登录）
  await loadBranding();
  if (!localStorage.getItem('cloudops_theme') && branding.theme) applyTheme(branding.theme);
  else applyTheme(theme.value);
  if (localStorage.getItem('cloudops_sound') === null && typeof branding.sound === 'boolean') soundOn.value = branding.sound;
  if (!auth.token) return;
  try {
    const me = await api('/api/me');
    auth.user = me.user || auth.user;
  } catch (e) {
    setAuth('', '');
    router.push('/login');
    return;
  }
  await loadPlatformSettings();
  if (route.path !== '/login') startAlerts();
});

onBeforeUnmount(() => {
  stopAlerts();
  window.removeEventListener('pointerdown', onFirstInteract, true);
  window.removeEventListener('keydown', onFirstInteract, true);
});
</script>

<template>
  <template v-if="isLogin">
    <router-view />
  </template>

  <div v-else id="app" class="app">
    <aside class="sidebar">
      <div class="brand">
        <span class="logo-mark" id="brand-logo">{{ brandLogo }}</span>
        <div>
          <div class="brand-name" id="brand-name">{{ brandName }}</div>
          <div class="brand-sub" id="brand-sub">{{ brandSub }}</div>
        </div>
      </div>
      <nav id="nav" class="nav">
        <div class="nav-toolbar">
          <button type="button" class="nav-collapse-all" :title="allGroupsCollapsed ? '展开全部分组' : '折叠全部分组'" @click="toggleAllGroups">
            <span>{{ allGroupsCollapsed ? '展开全部' : '折叠全部' }}</span>
          </button>
        </div>
        <div v-for="g in navGroups" :key="g.name" class="nav-group-wrap" :class="{ active: activeGroup === g.name }">
          <button type="button" class="nav-group" :aria-expanded="!isGroupCollapsed(g.name)" @click="toggleGroup(g.name)">
            <span class="nav-group-caret">{{ isGroupCollapsed(g.name) ? '▸' : '▾' }}</span>
            <span class="nav-group-name">{{ g.name }}</span>
            <span class="nav-group-count">{{ g.items.length }}</span>
          </button>
          <div v-show="!isGroupCollapsed(g.name)" class="nav-group-items">
            <router-link
              v-for="r in g.items" :key="r.path" :to="r.path"
              class="nav-item" :class="{ active: route.path === r.path }"
              :data-path="r.path.slice(1)"
            >
              <span class="ico">{{ r.meta.icon }}</span><span>{{ r.meta.title }}</span>
            </router-link>
          </div>
        </div>
      </nav>
      <div class="side-foot">
        <div class="side-host" id="side-footer">{{ brandFooter }}</div>
        <div class="side-ver">v3.0 · Vue 3 · K8s</div>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div class="topbar-left">
          <h2 id="page-title">{{ pageTitle }}</h2>
          <span id="page-sub" class="page-sub">{{ pageSub }}</span>
        </div>
        <div class="topbar-right">
          <router-link to="/alerts" class="icon-btn" :class="{ on: activeCount > 0 }" title="活跃告警" id="btn-alerts-top">
            ⚑<span v-if="activeCount > 0" class="dot-badge"></span>
          </router-link>
          <button class="icon-btn" :class="soundOn ? 'on' : 'off'" id="btn-sound" :title="soundOn ? '告警提示音：已开启（点击关闭）' : '告警提示音：已关闭（点击开启）'" @click="toggleSound">
            {{ soundOn ? '🔔' : '🔕' }}
          </button>
          <button class="icon-btn" id="btn-lang" title="Language" @click="toggleLocale">
            {{ locale === 'zh' ? 'EN' : 'ZH' }}
          </button>
          <button class="icon-btn" id="btn-theme" :title="theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'" @click="toggleTheme">
            {{ theme === 'dark' ? '☀' : '☾' }}
          </button>
          <button class="btn btn-ghost btn-sm" id="btn-refresh" title="刷新当前页面" @click="refresh">↻ 刷新</button>
          <span class="user-chip"><span class="avatar">{{ avatarText }}</span><span id="user-name">{{ auth.user || 'admin' }}</span></span>
          <button class="btn btn-ghost btn-sm" id="btn-logout" @click="logout">退出</button>
        </div>
      </header>
      <main id="content" class="content">
        <router-view :key="route.path + ':' + refreshTick" />
      </main>
    </div>
  </div>

  <ToastHost />
</template>
