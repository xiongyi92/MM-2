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
function authHeaders(extra) {
  const headers = Object.assign({ Accept: 'application/json' }, extra || {});
  if (auth.token) headers.Authorization = 'Bearer ' + auth.token;
  return headers;
}

function handle401() {
  setAuth('', '');
  if (location.hash !== '#/login') location.hash = '#/login';
  throw new Error('登录已过期，请重新登录');
}

export async function api(path, opts = {}) {
  const headers = authHeaders();
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';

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

  if (res.status === 401) handle401();

  let j;
  try {
    j = await res.json();
  } catch (e) {
    throw new Error('响应解析失败');
  }
  if (j.code !== 0) throw new Error(j.msg || '请求失败');
  return j.data;
}

/* 上传二进制内容（部署包等）：请求体为文件原始字节，文件名通过 ?name= 传入 */
export async function upload(path, blob, filename) {
  const sep = path.includes('?') ? '&' : '?';
  const url = path + sep + 'name=' + encodeURIComponent(filename);
  let res;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/octet-stream' }),
      body: blob,
    });
  } catch (e) {
    throw new Error('网络请求失败，请检查平台服务');
  }
  if (res.status === 401) handle401();
  let j;
  try {
    j = await res.json();
  } catch (e) {
    if (res.status === 413) throw new Error('部署包过大（最大 20 MB）');
    throw new Error('响应解析失败');
  }
  if (j.code !== 0) throw new Error(j.msg || '上传失败');
  return j.data;
}

/* 带认证下载文件（返回 Blob 与文件名） */
export async function download(path) {
  let res;
  try {
    res = await fetch(path, { headers: authHeaders() });
  } catch (e) {
    throw new Error('网络请求失败，请检查平台服务');
  }
  if (res.status === 401) handle401();
  if (!res.ok) throw new Error('下载失败：HTTP ' + res.status);
  const cd = res.headers.get('Content-Disposition') || '';
  const m = /filename="?([^";]+)"?/.exec(cd);
  const blob = await res.blob();
  return { blob, filename: m ? m[1] : '' };
}

export function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'download.bin';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 500);
}

export async function downloadAndSave(path, fallbackName, type) {
  const { blob, filename } = await download(path);
  const b = type ? new Blob([blob], { type }) : blob;
  saveBlob(b, filename || fallbackName);
}
