import { reactive } from 'vue';

/* 平台品牌/外观（从配置中心读取，无需登录） */
export const branding = reactive({
  name: 'CloudOps',
  subtitle: '云管平台',
  logo: 'CO',
  footer: 'IaaS · PaaS · SaaS 统一管理',
  theme: 'dark',
  sound: true,
});

export async function loadBranding() {
  try {
    const r = await fetch('/api/config/branding');
    const j = await r.json();
    if (j.code === 0 && j.data) {
      Object.assign(branding, j.data);
      document.title = branding.name + ' · ' + branding.subtitle;
    }
  } catch (e) { /* 忽略：使用默认品牌 */ }
  return branding;
}
