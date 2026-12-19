import { reactive } from 'vue';

/* ---------------- 认证状态 ---------------- */
export const auth = reactive({
  token: localStorage.getItem('cloudops_token') || '',
  user: localStorage.getItem('cloudops_user') || '',
});

export function setAuth(token, user) {
  auth.token = token || '';
  auth.user = user || '';
  if (token) {
    localStorage.setItem('cloudops_token', token);
    localStorage.setItem('cloudops_user', user || '');
  } else {
    localStorage.removeItem('cloudops_token');
    localStorage.removeItem('cloudops_user');
  }
}

/* ---------------- Toast 状态 ---------------- */
export const toasts = reactive([]);
let toastSeq = 0;

export function toast(msg, type = 'info') {
  const id = ++toastSeq;
  toasts.push({ id, msg: String(msg == null ? '' : msg), type });
  setTimeout(() => {
    const i = toasts.findIndex(t => t.id === id);
    if (i >= 0) toasts.splice(i, 1);
  }, type === 'err' ? 4500 : 2800);
}

/* ---------------- API 请求 ---------------- */
export async function api(path, opts = {}) {
  const headers = { Accept: 'application/json' };
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (auth.token) headers.Authorization = 'Bearer ' + auth.token;

  let res;
  try {
    res = await fetch(path, {
      method: opts.method || 'GET',
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch (e) {
    throw new Error('网络请求失败，请检查平台服务');
  }

  if (res.status === 401) {
    setAuth('', '');
    if (location.hash !== '#/login') location.hash = '#/login';
    throw new Error('登录已过期，请重新登录');
  }

  let j;
  try {
    j = await res.json();
  } catch (e) {
    throw new Error('响应解析失败');
  }
  if (j.code !== 0) throw new Error(j.msg || '请求失败');
  return j.data;
}
