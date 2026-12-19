// 用 Chrome headless + CDP 验证 KubeSphere 风格增强页面渲染与交互并截图
const { spawn } = require('child_process');
const http = require('http');
const fs = require('fs');
const path = require('path');

const CHROME = fs.existsSync('C:/Program Files/Google/Chrome/Application/chrome.exe')
  ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PORT = 9355;
const OUT = 'downloads/ui';
const BASE = 'http://192.168.43.5:30888';
const pages = ['workbench', 'applications', 'workspaces', 'logs', 'notifications', 'access'];

function getJSON(url) {
  return new Promise((res, rej) => {
    http.get(url, r => { let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } }); }).on('error', rej);
  });
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const proc = spawn(CHROME, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--remote-debugging-port=' + PORT, '--user-data-dir=' + path.resolve('downloads/chrome-profile-ks'),
    '--window-size=1440,900', 'about:blank'], { stdio: 'ignore' });
  try {
    let target;
    for (let i = 0; i < 40; i++) {
      try { const list = await getJSON('http://127.0.0.1:' + PORT + '/json/list'); target = list.find(t => t.type === 'page'); if (target) break; } catch (e) {}
      await sleep(500);
    }
    if (!target) throw new Error('no CDP target');
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    let id = 0; const pending = new Map(); const errors = [];
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else {
        if (m.method === 'Runtime.exceptionThrown') errors.push(JSON.stringify(m.params.exceptionDetails.text || m.params.exceptionDetails.exception || ''));
        if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push(m.params.entry.text);
      }
    };
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    const send = (method, params = {}) => new Promise(res => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
    const evalJs = async (expression, wait = 300) => { const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }); await sleep(wait); return r.result && r.result.result && r.result.result.value; };

    await send('Page.enable'); await send('Runtime.enable'); await send('Log.enable');
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: BASE + '/' });
    await sleep(2500);
    await evalJs(`(async()=>{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:'Xiong123456'})});const j=await r.json();if(j.code===0){localStorage.setItem('cloudops_token',j.data.token);localStorage.setItem('cloudops_user',j.data.user);location.reload();}return j.code;})()`, 4000);

    const checks = {};
    for (const p of pages) {
      await evalJs(`location.hash = '#/${p}'`, (p==='workbench'||p==='applications') ? 6500 : 3200);
      const shot = await send('Page.captureScreenshot', { format: 'png' });
      fs.writeFileSync(`${OUT}/ks-${p}.png`, Buffer.from(shot.result.data, 'base64'));
      const info = await evalJs(`(function(){const c=document.getElementById('content');return {title:document.getElementById('page-title').textContent,len:c.innerHTML.length,err:c.querySelectorAll('.banner-err').length,loading:c.querySelectorAll('.loading').length,text:c.innerText.slice(0,60).replace(/\\s+/g,' ')}})()`, 50);
      console.log(p, JSON.stringify(info));
      checks[p] = info;
    }

    // 交互：工作台收藏
    await evalJs(`location.hash = '#/workbench'`, 6500);
    checks.shortcuts = await evalJs(`document.querySelectorAll('.shortcut-item').length`, 50);
    checks.kpiCards = await evalJs(`document.querySelectorAll('.kpi-link').length`, 50);
    checks.favToggle = await evalJs(`(function(){const b=document.querySelector('.fav-btn');if(b){b.click();return true;}return false;})()`, 400);

    // 交互：项目空间 - 新建工作空间弹窗
    await evalJs(`location.hash = '#/workspaces'`, 2600);
    checks.wsKpis = await evalJs(`document.querySelectorAll('.grid-4 .kpi').length`, 50);
    checks.newWsModal = await evalJs(`(function(){const b=document.getElementById('btn-add-ws');if(b){b.click();return true;}return false;})()`, 500);
    checks.wsModalTitle = await evalJs(`(function(){const h=document.querySelector('.modal-head h3');return h?h.textContent:null;})()`, 50);
    await evalJs(`(function(){const b=document.querySelector('.modal-x');if(b)b.click();})()`, 400);

    // 交互：通知 - tab 切换
    await evalJs(`location.hash = '#/notifications'`, 2600);
    checks.notifyKpis = await evalJs(`document.querySelectorAll('.grid-5 .kpi').length`, 50);
    await evalJs(`(function(){const b=[...document.querySelectorAll('.tab-btn')].find(x=>x.textContent.includes('通知规则'));if(b)b.click();})()`, 500);
    checks.ruleTabText = await evalJs(`document.getElementById('content').innerText.includes('事件')`, 50);

    // 交互：日志 - 查询
    await evalJs(`location.hash = '#/logs'`, 2600);
    checks.logSources = await evalJs(`document.querySelectorAll('.filter-item').length`, 50);
    await evalJs(`(function(){const b=document.getElementById('btn-log-query');if(b)b.click();})()`, 2000);
    checks.logLines = await evalJs(`document.querySelectorAll('.log-line').length`, 50);

    // 交互：访问 - tab 切换
    await evalJs(`location.hash = '#/access'`, 2600);
    checks.accessUserRows = await evalJs(`document.querySelectorAll('.tbl tbody tr').length`, 50);
    checks.newUserModal = await evalJs(`(function(){const b=document.getElementById('btn-add-user');if(b){b.click();return true;}return false;})()`, 500);
    checks.userModalTitle = await evalJs(`(function(){const h=document.querySelector('.modal-head h3');return h?h.textContent:null;})()`, 50);

    console.log('\nCHECKS', JSON.stringify(checks, null, 2));
    console.log('JS_ERRORS', errors.length, errors.slice(0, 5).join(' | '));
  } finally {
    proc.kill();
  }
})().catch(e => { console.error('FATAL', e); process.exit(1); });
