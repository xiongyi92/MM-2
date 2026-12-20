// 无头 Chrome 验证中英国际化：登录后切到 EN，逐页扫描中文残留，再切回 ZH。
const { spawn } = require('child_process');
const http = require('http');
const fs = require('fs');
const path = require('path');

const CHROME = fs.existsSync('C:/Program Files/Google/Chrome/Application/chrome.exe')
  ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PORT = 9369;
const OUT = 'downloads/ui';
const BASE = 'http://192.168.43.5:30888';
const PAGES = [
  'workbench', 'overview', 'iaas/servers', 'iaas/topology', 'paas/workloads', 'saas/database',
  'saas/middleware', 'services', 'monitor', 'alerts', 'logs', 'notifications',
  'pipelines', 'devops', 'config-center', 'settings', 'access', 'applications', 'workspaces', 'appstore', 'clusters',
];

const getJSON = url => new Promise((res, rej) => http.get(url, r => {
  let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } });
}).on('error', rej));
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  console.log('[i18n-check] start');
  fs.mkdirSync(OUT, { recursive: true });
  console.log('[i18n-check] spawning chrome', CHROME);
  const proc = spawn(CHROME, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--remote-debugging-port=' + PORT, '--remote-allow-origins=*', '--user-data-dir=' + path.resolve('downloads/chrome-profile-i18n'),
    '--window-size=1440,900', 'about:blank',
  ], { stdio: 'ignore' });
  try {
    let target;
    for (let i = 0; i < 40; i++) {
      try {
        const list = await getJSON('http://127.0.0.1:' + PORT + '/json/list');
        target = list.find(t => t.type === 'page');
        if (target) break;
      } catch (e) { /* not ready */ }
      await sleep(500);
    }
    if (!target) throw new Error('no CDP target');
    console.log('[i18n-check] CDP target ready');

    const ws = new WebSocket(target.webSocketDebuggerUrl);
    let id = 0;
    const pending = new Map();
    const errors = [];
    ws.onmessage = ev => {
      const raw = String(ev.data);
      if (raw.includes('targetCrashed') || raw.includes('consoleAPICalled') || raw.includes('exceptionThrown')) console.log('[cdp]', raw.slice(0, 1000));
      const m = JSON.parse(raw);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else {
        if (m.method === 'Runtime.exceptionThrown') errors.push(String(m.params.exceptionDetails.text || ''));
        if (m.method === 'Log.entryAdded') errors.push(m.params.entry.text);
        if (m.method === 'Runtime.consoleAPICalled') errors.push('console.' + m.params.type + ': ' + m.params.args.map(a => a.value || a.description || '').join(' '));
      }
    };
    await Promise.race([
      new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; }),
      sleep(8000).then(() => { throw new Error('CDP websocket open timeout'); }),
    ]);
    console.log('[i18n-check] CDP websocket open');
    const send = (method, params = {}) => new Promise(res => {
      const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params }));
    });
    const evalJs = async (expr, wait = 300) => {
      const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
      await sleep(wait);
      return r.result && r.result.result && r.result.result.value;
    };

    await send('Page.enable');
    await send('Runtime.enable');
    await send('Log.enable');
    console.log('[i18n-check] domains enabled');
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: BASE + '/' });
    console.log('[i18n-check] navigated to platform');
    await sleep(2200);

    console.log('[i18n-check] title=', await evalJs(`document.title`, 50));

    // 登录并写入英文偏好
    await evalJs(`(async()=>{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:'Xiong123456'})});const j=await r.json();if(j.code===0){localStorage.setItem('cloudops_token',j.data.token);localStorage.setItem('cloudops_user',j.data.user);localStorage.setItem('cloudops_locale','en');}return j.code;})()`, 800);
    await evalJs(`location.reload()`, 2800);
    console.log('[i18n-check] logged in and locale=en');

    const lang = await evalJs(`document.documentElement.lang`, 50);
    const button = await evalJs(`document.getElementById('btn-lang')?document.getElementById('btn-lang').textContent.trim():null`, 50);
    const results = [];
    for (const page of PAGES) {
      await evalJs(`location.hash='#/${page}'`, 1400);
      const info = await evalJs(`(function(){const t=document.body.innerText||'';const m=t.match(/[\\u4e00-\\u9fff]+/g)||[];return {title:document.title,chinese:m.length,sample:m.slice(0,5),text:t.slice(0,60).replace(/\\s+/g,' ')}})()`, 50);
      results.push({ page, ...info });
    }

    await evalJs(`location.hash='#/workbench'`, 1400);
    const shot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/i18n-en-workbench.png`, Buffer.from(shot.result.data, 'base64'));

    // 切回中文验证可逆
    await evalJs(`document.getElementById('btn-lang').click()`, 900);
    const zhBack = await evalJs(`(function(){const t=document.body.innerText||'';return {lang:document.documentElement.lang,button:document.getElementById('btn-lang').textContent.trim(),chinese:(t.match(/[\\u4e00-\\u9fff]+/g)||[]).length}})()`, 50);

    const totalChinese = results.reduce((n, r) => n + r.chinese, 0);
    console.log(JSON.stringify({
      lang, button, totalChinese,
      pages: results,
      zhBack,
      jsErrors: errors.length,
      errors: errors.slice(0, 3),
    }, null, 2));
    if (totalChinese > 0 || lang !== 'en' || errors.length > 0) process.exitCode = 1;
  } finally {
    proc.kill();
  }
})().catch(e => { console.error('FATAL', e); process.exit(1); });
