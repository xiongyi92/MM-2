<script setup>
import { onMounted, ref, computed } from 'vue';
import { useRouter } from 'vue-router';
import { api, setAuth } from '../api';
import { branding, loadBranding } from '../branding';

const router = useRouter();
const brandName = computed(() => branding.name || 'CloudOps');
const brandSub = computed(() => branding.subtitle || '云管平台');
const brandLogo = computed(() => branding.logo || 'CO');
const username = ref('admin');
const password = ref('');
const error = ref('');
const submitting = ref(false);
const passRef = ref(null);

async function doLogin() {
  error.value = '';
  submitting.value = true;
  try {
    const d = await api('/api/login', {
      method: 'POST',
      body: { username: username.value.trim(), password: password.value },
    });
    setAuth(d.token, d.user);
    password.value = '';
    router.push('/overview');
  } catch (ex) {
    error.value = (ex && ex.message) || '登录失败';
  } finally {
    submitting.value = false;
  }
}

onMounted(() => {
  loadBranding();
  setTimeout(() => { if (passRef.value) passRef.value.focus(); }, 60);
});
</script>

<template>
  <div id="login-page" class="login-page">
    <div class="login-card">
      <div class="login-logo"><span class="logo-mark" id="login-logo">{{ brandLogo }}</span></div>
      <h1 id="login-brand">{{ brandName }} {{ brandSub }}</h1>
      <p class="login-sub">I 层 OpenStack · P 层 Kubernetes · S 层服务与中间件</p>
      <form id="login-form" autocomplete="off" @submit.prevent="doLogin">
        <label class="field">
          <span>用户名</span>
          <input id="login-user" v-model="username" type="text" autocomplete="username">
        </label>
        <label class="field">
          <span>密码</span>
          <input id="login-pass" ref="passRef" v-model="password" type="password" autocomplete="current-password" placeholder="请输入密码">
        </label>
        <div id="login-err" class="login-err">{{ error }}</div>
        <button type="submit" class="btn btn-primary btn-block" id="login-btn" :disabled="submitting">
          {{ submitting ? '登录中...' : '登 录' }}
        </button>
      </form>
      <div class="login-foot">{{ brandName }} Platform v3.0 · Vue 3 · 运行于 Kubernetes</div>
    </div>
  </div>
</template>
