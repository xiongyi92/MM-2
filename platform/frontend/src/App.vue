<script setup>
import { computed, onMounted, provide, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, auth, setAuth } from './api';
import { routes } from './router';
import ToastHost from './components/ToastHost.vue';

const route = useRoute();
const router = useRouter();
const refreshTick = ref(0);
provide('refreshTick', refreshTick);

const isLogin = computed(() => route.path === '/login');
const pageTitle = computed(() => (route.meta && route.meta.title) || '');
const pageSub = computed(() => (route.meta && route.meta.sub) || '');
const avatarText = computed(() => (auth.user || 'admin').slice(0, 1).toUpperCase());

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

function refresh() {
  refreshTick.value++;
}

async function logout() {
  try { await api('/api/logout', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
  setAuth('', '');
  router.push('/login');
}

onMounted(async () => {
  if (!auth.token) return;
  try {
    const me = await api('/api/me');
    auth.user = me.user || auth.user;
  } catch (e) {
    setAuth('', '');
    router.push('/login');
  }
});
</script>

<template>
  <template v-if="isLogin">
    <router-view />
  </template>

  <div v-else id="app" class="app">
    <aside class="sidebar">
      <div class="brand">
        <span class="logo-mark">CO</span>
        <div>
          <div class="brand-name">CloudOps</div>
          <div class="brand-sub">云管平台</div>
        </div>
      </div>
      <nav id="nav" class="nav">
        <template v-for="g in navGroups" :key="g.name">
          <div class="nav-group">{{ g.name }}</div>
          <router-link
            v-for="r in g.items" :key="r.path" :to="r.path"
            class="nav-item" :class="{ active: route.path === r.path }"
            :data-path="r.path.slice(1)"
          >
            <span class="ico">{{ r.meta.icon }}</span><span>{{ r.meta.title }}</span>
          </router-link>
        </template>
      </nav>
      <div class="side-foot">
        <div class="side-host"><span class="dot dot-ok"></span> 192.168.43.5</div>
        <div class="side-ver">v2.0.0 · Vue 3 · K8s</div>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div class="topbar-left">
          <h2 id="page-title">{{ pageTitle }}</h2>
          <span id="page-sub" class="page-sub">{{ pageSub }}</span>
        </div>
        <div class="topbar-right">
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
