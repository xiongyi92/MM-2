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
  'saas/database', 'saas/middleware', 'services', 'monitor', 'alerts', 'pipelines', 'upgrades', 'audit'];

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
    // ---------- 交互检查（Vue 组件：Tab / 弹窗 / 表单 / 图表 hover）----------
    const evalJs = async (expression, wait = 300) => {
      const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
      await sleep(wait);
      return r.result && r.result.result && r.result.result.value;
    };
    const goto = async p => { await evalJs(`location.hash = '#/${p}'`, 2600); };
    const clickText = async (sel, text) => evalJs(`(function(){const el=[...document.querySelectorAll(${JSON.stringify(sel)})].find(x=>x.textContent.trim()===${JSON.stringify(text)});if(el){el.click();return true;}return false;})()`, 1800);
    const closeModal = async () => evalJs(`(function(){const b=document.querySelector('.modal-x');if(b){b.click();return true;}return false;})()`, 400);
    const modalTitle = () => evalJs(`(function(){const h=document.querySelector('.modal .modal-head h3');return h?h.textContent:null;})()`, 50);

    const checks = {};
    await goto('paas/workloads');
    await clickText('.tab', 'Pod');
    checks.workloadsPodTab = await evalJs(`document.getElementById('content').innerText.includes('Pod IP')`, 50);
    await clickText('.tab', 'Deployment');
    await evalJs(`document.querySelector('[data-dact="scale"]').click()`, 500);
    checks.scaleModal = await modalTitle();
    await closeModal();
    checks.modalClosed = await evalJs(`!document.querySelector('.modal-mask')`, 50);

    await goto('saas/middleware');
    await clickText('.tab', 'Memcached');
    checks.mwMemcached = await evalJs(`document.getElementById('content').innerText.includes('缓存对象')`, 50);
    await clickText('.tab', 'Open vSwitch');
    checks.mwOvs = await evalJs(`document.getElementById('content').innerText.includes('Open vSwitch 网桥')`, 50);
    await clickText('.tab', '系统服务');
    checks.mwServices = await evalJs(`document.getElementById('content').innerText.includes('主机系统服务')`, 50);
    await clickText('.tab', 'RabbitMQ');
    await evalJs(`(function(){const b=[...document.querySelectorAll('#content button')].find(x=>x.textContent.includes('创建队列'));b.click();})()`, 500);
    checks.queueModal = await modalTitle();
    await closeModal();

    await goto('pipelines');
    await evalJs(`document.querySelector('[data-run]').click()`, 2200);
    checks.runModal = await modalTitle();
    checks.runTimeline = await evalJs(`document.querySelectorAll('.modal .tl-item').length`, 50);
    await closeModal();

    await goto('iaas/servers');
    await evalJs(`(function(){const b=[...document.querySelectorAll('#content button')].find(x=>x.textContent.includes('创建虚拟机'));if(b)b.click();return !!b;})()`, 2500);
    checks.createVmModal = await modalTitle();
    checks.createVmFields = await evalJs(`document.querySelectorAll('.modal .form-grid .field').length`, 50);
    await closeModal();

    await goto('alerts');
    await evalJs(`document.querySelector('[data-sil]').click()`, 500);
    checks.silenceModal = await modalTitle();
    await closeModal();

    await goto('iaas/resources');
    await clickText('.tab', '配额');
    checks.quotaTab = await evalJs(`document.getElementById('content').innerText.includes('计算（Nova）配额')`, 50);

    await goto('monitor');
    await evalJs(`(function(){const s=document.querySelector('#content svg');const r=s.getBoundingClientRect();s.dispatchEvent(new MouseEvent('mousemove',{clientX:r.left+r.width*0.5,clientY:r.top+r.height*0.5,bubbles:true}));return true;})()`, 300);
    checks.chartTooltip = await evalJs(`(function(){const t=document.querySelector('.chart-tip');return t&&t.style.display==='block'?t.innerText.replace(/\\s+/g,' ').slice(0,40):null;})()`, 50);

    // ---------- 新增功能交互（R1-R6）----------
    await goto('paas/workloads');
    await clickText('.tab', 'StatefulSet');
    checks.stsTab = await evalJs(`document.getElementById('content').innerText.includes('StatefulSet')`, 50);

    await goto('iaas/servers');
    checks.vncBtn = await evalJs(`(function(){const b=document.querySelector('[data-act="vnc"]');if(!b)return false;b.click();return true;})()`, 3500);
    checks.vncModal = await modalTitle();
    checks.vncIframe = await evalJs(`(function(){const f=document.querySelector('#vnc-frame');return f?f.getAttribute('src').slice(0,60):null;})()`, 50);
    const vncShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/iaas-vnc-modal.png`, Buffer.from(vncShot.result.data, 'base64'));
    await closeModal();

    await goto('saas/database');
    await evalJs(`document.querySelector('[data-dbtab="query"]').click()`, 1200);
    checks.dbQueryTab = await evalJs(`document.getElementById('content').innerText.includes('执行')`, 50);
    // 执行查询并验证结果单元格展开弹窗
    await evalJs(`(function(){const b=document.getElementById('btn-q-run');if(b)b.click();})()`, 2600);
    checks.qrTable = await evalJs(`document.querySelectorAll('.qr-table .qr-cell').length`, 50);
    checks.qrSingleLine = await evalJs(`(function(){const c=document.querySelector('.qr-cell');if(!c)return null;const cs=getComputedStyle(c.querySelector('.mono'));return cs.whiteSpace;})()`, 50);
    if (checks.qrTable > 0) {
      await evalJs(`document.querySelector('.qr-cell').click()`, 500);
      checks.cellModal = await evalJs(`(function(){const h=document.querySelector('.modal .modal-head h3');return h?h.textContent:null;})()`, 50);
      checks.cellDetail = await evalJs(`!!document.querySelector('.qr-detail')`, 50);
      await closeModal();
    }
    await evalJs(`document.querySelector('[data-dbtab="logs"]').click()`, 2200);
    checks.dbLogsTab = await evalJs(`document.getElementById('content').innerText.includes('慢查询')||document.getElementById('content').innerText.includes('错误日志')`, 50);
    const logShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/saas-database-logs.png`, Buffer.from(logShot.result.data, 'base64'));

    await goto('services');
    checks.svcCards = await evalJs(`document.querySelectorAll('.svc-card').length`, 50);
    checks.svcKpis = await evalJs(`document.querySelectorAll('.svc-kpis .kpi').length`, 50);
    checks.svcInstances = await evalJs(`(function(){const t=document.getElementById('content').innerText;return t.includes('prod-mysql-01')||t.includes('服务订阅');})()`, 50);
    const svcShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/services.png`, Buffer.from(svcShot.result.data, 'base64'));
    await evalJs(`document.querySelector('.svc-card').click()`, 800);
    checks.svcFormModal = await modalTitle();
    checks.svcParamFields = await evalJs(`document.querySelectorAll('.modal .form-grid .field').length`, 50);
    await closeModal();

    await goto('pipelines');
    await evalJs(`(function(){const b=[...document.querySelectorAll('#content button')].find(x=>x.textContent.includes('新建流水线')||x.textContent.includes('设计流水线'));if(b)b.click();})()`, 1200);
    checks.pipelineForm = await modalTitle();
    const plShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/pipelines-form.png`, Buffer.from(plShot.result.data, 'base64'));
    await closeModal();

    await goto('settings');
    await evalJs(`document.querySelector('[data-stab="platform"]').click()`, 800);
    checks.settingsSwatch = await evalJs(`document.querySelectorAll('.theme-swatch .sw').length`, 50);
    await evalJs(`document.querySelector('[data-theme-opt="light"]').click()`, 400);
    checks.themeAfterLight = await evalJs(`document.documentElement.getAttribute('data-theme')`, 50);
    await evalJs(`(function(){const b=document.getElementById('btn-save-platform');if(b)b.click();})()`, 1500);
    checks.themeAfterSaveLight = await evalJs(`document.documentElement.getAttribute('data-theme')`, 50);
    const lightShot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/theme-light-settings.png`, Buffer.from(lightShot.result.data, 'base64'));
    await goto('overview');
    const lightOverview = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/theme-light-overview.png`, Buffer.from(lightOverview.result.data, 'base64'));
    checks.themePersisted = await evalJs(`document.documentElement.getAttribute('data-theme')`, 50);
    // 切回深色
    await goto('settings');
    await evalJs(`document.querySelector('[data-stab="platform"]').click()`, 800);
    await evalJs(`document.querySelector('[data-theme-opt="dark"]').click()`, 400);
    await evalJs(`(function(){const b=document.getElementById('btn-save-platform');if(b)b.click();})()`, 1500);
    checks.themeBackDark = await evalJs(`document.documentElement.getAttribute('data-theme')`, 50);

    console.log('interactions:', JSON.stringify(checks, null, 1));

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
