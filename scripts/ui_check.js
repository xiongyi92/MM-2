// 用 Chrome/Edge headless + CDP 验证 CloudOps 前端各页面渲染并截图
const { spawn } = require('child_process');
const http = require('http');
const fs = require('fs');
const path = require('path');

const CHROME = fs.existsSync('C:/Program Files/Google/Chrome/Application/chrome.exe')
  ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PORT = 9333;
const OUT = 'downloads/ui';
const BASE = 'http://192.168.43.5:30888';
const pages = ['overview', 'iaas/servers', 'iaas/resources', 'paas/nodes', 'paas/workloads', 'paas/events',
  'saas/database', 'saas/middleware', 'monitor', 'alerts', 'pipelines', 'upgrades', 'audit'];

function getJSON(url) {
  return new Promise((res, rej) => {
    http.get(url, r => {
      let d = '';
      r.on('data', c => d += c);
      r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } });
    }).on('error', rej);
  });
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const proc = spawn(CHROME, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--remote-debugging-port=' + PORT, '--user-data-dir=' + path.resolve('downloads/chrome-profile'),
    '--window-size=1440,900', 'about:blank'], { stdio: 'ignore' });
  try {
    let target;
    for (let i = 0; i < 40; i++) {
      try {
        const list = await getJSON('http://127.0.0.1:' + PORT + '/json/list');
        target = list.find(t => t.type === 'page');
        if (target) break;
      } catch (e) { /* retry */ }
      await sleep(500);
    }
    if (!target) throw new Error('no CDP target');
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    let id = 0;
    const pending = new Map();
    const events = [];
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else events.push(m);
    };
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    const send = (method, params = {}) => new Promise(res => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });

    await send('Page.enable');
    await send('Runtime.enable');
    await send('Log.enable');
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

    await send('Page.navigate', { url: BASE + '/' });
    await sleep(2500);
    const loginShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/login.png`, Buffer.from(loginShot.result.data, 'base64'));

    const login = await send('Runtime.evaluate', {
      awaitPromise: true, returnByValue: true,
      expression: `(async()=>{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:'Xiong123456'})});const j=await r.json();if(j.code===0){localStorage.setItem('cloudops_token',j.data.token);localStorage.setItem('cloudops_user',j.data.user);location.reload();}return j.code;})()`,
    });
    console.log('login code:', login.result && login.result.result && login.result.result.value);
    await sleep(4000);

    for (const p of pages) {
      await send('Runtime.evaluate', { expression: `location.hash = '#/${p}'` });
      await sleep(p === 'overview' ? 4500 : 3000);
      const shot = await send('Page.captureScreenshot', { format: 'png' });
      fs.writeFileSync(`${OUT}/${p.replace('/', '-')}.png`, Buffer.from(shot.result.data, 'base64'));
      const info = await send('Runtime.evaluate', {
        returnByValue: true,
        expression: `(function(){const c=document.getElementById('content');return {title:document.getElementById('page-title').textContent,len:c.innerHTML.length,errBanners:c.querySelectorAll('.banner-err').length,loading:c.querySelectorAll('.loading').length,text:c.innerText.slice(0,70).replace(/\\s+/g,' ')}})()`,
      });
      console.log(p, JSON.stringify(info.result && info.result.result && info.result.result.value));
    }
    const errs = events.filter(e => e.method === 'Runtime.exceptionThrown' ||
      (e.method === 'Log.entryAdded' && e.params.entry.level === 'error') ||
      (e.method === 'Runtime.consoleAPICalled' && e.params.type === 'error'));
    console.log('JS errors:', errs.length);
    errs.slice(0, 12).forEach(e => console.log('  ', JSON.stringify(e.params).slice(0, 400)));
    ws.close();
  } finally {
    proc.kill();
  }
})().catch(e => { console.error('FATAL', e); process.exit(1); });
