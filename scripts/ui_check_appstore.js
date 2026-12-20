// 无头 Chrome + CDP 验证应用商店分页/搜索/层级树与侧边栏折叠
const { spawn } = require('child_process');
const http = require('http');
const fs = require('fs');
const path = require('path');

const CHROME = fs.existsSync('C:/Program Files/Google/Chrome/Application/chrome.exe')
  ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PORT = 9377;
const OUT = 'downloads/ui';
const BASE = 'http://192.168.43.5:30888';

const getJSON = url => new Promise((res, rej) => http.get(url, r => {
  let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } });
}).on('error', rej));
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const proc = spawn(CHROME, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--remote-debugging-port=' + PORT, '--remote-allow-origins=*', '--user-data-dir=' + path.resolve('downloads/chrome-profile-appstore'),
    '--window-size=1440,900', 'about:blank',
  ], { stdio: 'ignore' });
  const checks = {};
  const errors = [];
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
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    let id = 0; const pending = new Map();
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else {
        if (m.method === 'Runtime.exceptionThrown') errors.push(String(m.params.exceptionDetails.text || ''));
        if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push(m.params.entry.text);
      }
    };
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    const send = (method, params = {}) => new Promise(res => {
      const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params }));
    });
    const evalJs = async (expression, wait = 300) => {
      const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
      await sleep(wait);
      return r.result && r.result.result && r.result.result.value;
    };

    await send('Page.enable'); await send('Runtime.enable'); await send('Log.enable');
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: BASE + '/' });
    await sleep(2200);
    await evalJs(`(async()=>{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:'Xiong123456'})});const j=await r.json();if(j.code===0){localStorage.setItem('cloudops_token',j.data.token);localStorage.setItem('cloudops_user',j.data.user);localStorage.removeItem('cloudops_nav_collapsed');}return j.code;})()`, 500);
    await send('Page.navigate', { url: BASE + '/#/appstore' });
    await sleep(3000);

    // 准备临时模板/实例数据用于分页与搜索验证
    const created = await evalJs(`(async()=>{
      const tk=localStorage.getItem('cloudops_token');
      const h={'Content-Type':'application/json',Authorization:'Bearer '+tk};
      const tids=[], iids=[];
      for(let i=1;i<=11;i++){
        const r=await fetch('/api/appstore/templates',{method:'POST',headers:h,body:JSON.stringify({name:'ui-tpl-'+i,chart:'nginx',version:'1.'+i,description:'ui test',values:'{}'})});
        const j=await r.json(); if(j.code===0&&j.data&&j.data.id) tids.push(j.data.id);
      }
      for(let i=1;i<=11;i++){
        const r=await fetch('/api/appstore/instances',{method:'POST',headers:h,body:JSON.stringify({name:'ui-inst-'+i,chart:'nginx',version:'1.0',namespace:'default',values:'{}'})});
        const j=await r.json(); if(j.code===0&&j.data&&j.data.id) iids.push(j.data.id);
      }
      return {tids,iids};
    })()`, 800);
    checks.created = { templates: (created.tids || []).length, instances: (created.iids || []).length };

    await evalJs(`location.hash='#/workbench'`, 300);
    await evalJs(`location.hash='#/appstore'`, 2600);
    for (let i = 0; i < 20; i++) {
      const ready = await evalJs(`document.querySelectorAll('.store-card').length > 0`, 250);
      if (ready) break;
    }

    // 基础信息 + 无旧品牌字样
    checks.base = await evalJs(`(function(){
      const t=document.body.innerText||'';
      return {
        oldBrand:/kube\s*sphere/i.test(t),
        tabs:[...document.querySelectorAll('.tab')].map(x=>x.textContent.trim()),
        cards:document.querySelectorAll('.store-card').length,
        pager:(document.querySelector('.store-main .pager-info')||{}).textContent,
        treeRepos:document.querySelectorAll('.tree-node').length,
        navGroups:document.querySelectorAll('.nav-group').length,
      };
    })()`, 100);

    // 图表分页：下一页
    const firstChart = await evalJs(`document.querySelector('.store-card b').textContent`, 50);
    await evalJs(`(function(){const b=[...document.querySelectorAll('.store-main .pager-btns button')].find(x=>x.textContent.trim()==='下一页');if(b)b.click();})()`, 900);
    checks.chartPage2 = await evalJs(`(function(){return {
      pager:(document.querySelector('.store-main .pager-info')||{}).textContent,
      cards:document.querySelectorAll('.store-card').length,
      first:document.querySelector('.store-card b').textContent,
      changed:document.querySelector('.store-card b').textContent!==${JSON.stringify(firstChart)}
    };})()`, 50);

    // 图表搜索
    await evalJs(`(function(){const i=document.querySelector('.store-main .search-inp');const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;s.call(i,'nginx');i.dispatchEvent(new Event('input',{bubbles:true}));})()`, 1000);
    checks.chartSearch = await evalJs(`(function(){return {
      pager:(document.querySelector('.store-main .pager-info')||{}).textContent,
      cards:document.querySelectorAll('.store-card').length,
      hasNginx:[...document.querySelectorAll('.store-card')].every(x=>/nginx/i.test(x.textContent))
    };})()`, 100);
    await evalJs(`document.querySelector('.store-main .search-clear').click()`, 1000);
    checks.chartClear = await evalJs(`(document.querySelector('.store-main .pager-info')||{}).textContent`, 50);

    // 左侧仓库层级树展开 / 折叠
    await evalJs(`(function(){const b=document.querySelector('.tree-caret-btn');if(b)b.click();})()`, 900);
    checks.treeExpand = await evalJs(`(function(){return {
      leaves:document.querySelectorAll('.tree-sub .leaf-chart').length,
      expanded:document.querySelector('.tree-caret-btn').textContent.trim()==='▾'
    };})()`, 50);
    await evalJs(`document.querySelector('.tree-root-row').click()`, 300);
    checks.treeRootCollapsed = await evalJs(`(function(){const c=document.querySelector('.tree-children');return c?getComputedStyle(c).display==='none':null;})()`, 50);
    await evalJs(`document.querySelector('.tree-root-row').click()`, 300);
    checks.treeRootExpanded = await evalJs(`(function(){const c=document.querySelector('.tree-children');return c?getComputedStyle(c).display!=='none':null;})()`, 50);

    // 全局侧边栏分组折叠 + 持久化
    checks.sidebar = await evalJs(`(async function(){
      const wait=ms=>new Promise(r=>setTimeout(r,ms));
      const g=document.querySelectorAll('.nav-group')[0];
      const items=g.parentElement.querySelector('.nav-group-items');
      const before=getComputedStyle(items).display!=='none';
      g.click();
      await wait(80);
      const collapsed=getComputedStyle(items).display==='none';
      const stored=localStorage.getItem('cloudops_nav_collapsed')||'';
      g.click();
      await wait(80);
      const restored=getComputedStyle(items).display!=='none';
      return {before,collapsed,stored,restored};
    })()`, 100);

    // 模板分页 + 搜索
    await evalJs(`(function(){const b=[...document.querySelectorAll('.tab')].find(x=>x.textContent.includes('应用模板'));if(b)b.click();})()`, 1100);
    checks.tplPage1 = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);
    await evalJs(`(function(){const b=[...document.querySelectorAll('.pager-btns button')].find(x=>x.textContent.trim()==='下一页');if(b)b.click();})()`, 900);
    checks.tplPage2 = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);
    await evalJs(`(function(){const i=document.querySelector('.list-toolbar .search-inp');const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;s.call(i,'ui-tpl-11');i.dispatchEvent(new Event('input',{bubbles:true}));})()`, 1000);
    checks.tplSearch = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);

    // 实例分页 + 搜索
    await evalJs(`(function(){const b=[...document.querySelectorAll('.tab')].find(x=>x.textContent.includes('应用实例发布'));if(b)b.click();})()`, 1200);
    checks.instPage1 = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);
    await evalJs(`(function(){const b=[...document.querySelectorAll('.pager-btns button')].find(x=>x.textContent.trim()==='下一页');if(b)b.click();})()`, 900);
    checks.instPage2 = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);
    await evalJs(`(function(){const i=document.querySelector('.list-toolbar .search-inp');const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;s.call(i,'ui-inst-11');i.dispatchEvent(new Event('input',{bubbles:true}));})()`, 1000);
    checks.instSearch = await evalJs(`(function(){return {
      rows:document.querySelectorAll('.tbl tbody tr').length,
      pager:(document.querySelector('.pager-info')||{}).textContent
    };})()`, 50);

    // 截图
    await evalJs(`(function(){const b=[...document.querySelectorAll('.tab')].find(x=>x.textContent.includes('Helm'));if(b)b.click();})()`, 900);
    const shot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(`${OUT}/appstore-helm.png`, Buffer.from(shot.result.data, 'base64'));

    // 各页面无旧品牌字样
    const pages = ['workbench', 'applications', 'audit', 'clusters', 'devops', 'appstore', 'overview', 'settings'];
    checks.ksFree = {};
    for (const p of pages) {
      await evalJs(`location.hash='#/${p}'`, p === 'appstore' ? 1600 : 900);
      checks.ksFree[p] = await evalJs(`!/kube\\s*sphere/i.test(document.body.innerText||'')`, 30);
    }

    // 清理测试数据
    await evalJs(`(async()=>{
      const tk=localStorage.getItem('cloudops_token');const h={'Content-Type':'application/json',Authorization:'Bearer '+tk};
      for(const id of ${JSON.stringify(created.tids || [])}){await fetch('/api/appstore/templates/'+id,{method:'DELETE',headers:h});}
      for(const id of ${JSON.stringify(created.iids || [])}){await fetch('/api/appstore/instances/'+id,{method:'DELETE',headers:h});}
      return 'cleaned';
    })()`, 500);

    console.log(JSON.stringify({ checks, jsErrors: errors.length, errors: errors.slice(0, 5) }, null, 2));
  } finally {
    proc.kill();
  }
})().catch(e => { console.error('FATAL', e); process.exit(1); });
