// 无头 Chrome 验证配置中心页面渲染与交互（含品牌动态生效）
const { spawn } = require('child_process');
const http = require('http');
const fs = require('fs');
const path = require('path');
const CHROME = fs.existsSync('C:/Program Files/Google/Chrome/Application/chrome.exe')
  ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const PORT = 9366, OUT = 'downloads/ui', BASE = 'http://192.168.43.5:30888';
const getJSON = url => new Promise((res, rej) => http.get(url, r => { let d=''; r.on('data',c=>d+=c); r.on('end',()=>{try{res(JSON.parse(d))}catch(e){rej(e)}}) }).on('error',rej));
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const proc = spawn(CHROME, ['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check',
    '--remote-debugging-port='+PORT,'--user-data-dir='+path.resolve('downloads/chrome-profile-cfg'),
    '--window-size=1440,900','about:blank'], { stdio:'ignore' });
  try {
    let target;
    for (let i=0;i<40;i++){ try{const l=await getJSON('http://127.0.0.1:'+PORT+'/json/list');target=l.find(t=>t.type==='page');if(target)break;}catch(e){} await sleep(500); }
    if(!target) throw new Error('no CDP target');
    const ws=new WebSocket(target.webSocketDebuggerUrl); let id=0; const pending=new Map(); const errors=[];
    ws.onmessage=ev=>{const m=JSON.parse(ev.data);if(m.id&&pending.has(m.id)){pending.get(m.id)(m);pending.delete(m.id);}else{
      if(m.method==='Runtime.exceptionThrown')errors.push(JSON.stringify(m.params.exceptionDetails.text||''));
      if(m.method==='Log.entryAdded'&&m.params.entry.level==='error')errors.push(m.params.entry.text);}};
    await new Promise((res,rej)=>{ws.onopen=res;ws.onerror=rej});
    const send=(method,params={})=>new Promise(res=>{const i=++id;pending.set(i,res);ws.send(JSON.stringify({id:i,method,params}))});
    const evalJs=async(e,w=300)=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true});await sleep(w);return r.result&&r.result.result&&r.result.result.value;};
    await send('Page.enable');await send('Runtime.enable');await send('Log.enable');
    await send('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
    await send('Page.navigate',{url:BASE+'/'});
    await sleep(2500);
    // 登录页品牌
    const loginBrand = await evalJs(`document.getElementById('login-brand')?document.getElementById('login-brand').textContent:null`,50);
    await evalJs(`(async()=>{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:'Xiong123456'})});const j=await r.json();if(j.code===0){localStorage.setItem('cloudops_token',j.data.token);localStorage.setItem('cloudops_user',j.data.user);location.reload();}return j.code;})()`,4000);
    // 侧边栏品牌
    const sidebarBrand = await evalJs(`document.getElementById('brand-name')?document.getElementById('brand-name').textContent:null`,50);
    await evalJs(`location.hash='#/config-center'`,3200);
    const info = await evalJs(`(function(){const c=document.getElementById('content');return {title:document.getElementById('page-title').textContent,len:c.innerHTML.length,err:c.querySelectorAll('.banner-err').length,loading:c.querySelectorAll('.loading').length,groups:c.querySelectorAll('.cfg-group').length,tpls:c.querySelectorAll('.tpl-card').length,fields:c.querySelectorAll('.cfg-field').length,text:c.innerText.slice(0,80).replace(/\\s+/g,' ')}})()`,50);
    const shot = await send('Page.captureScreenshot',{format:'png'});
    fs.writeFileSync(`${OUT}/ks-config-center.png`,Buffer.from(shot.result.data,'base64'));
    // 交互：切换分组
    await evalJs(`(function(){const b=[...document.querySelectorAll('.cfg-group')].find(x=>x.innerText.includes('OpenStack'));if(b){b.click();return true;}return false;})()`,600);
    const osFields = await evalJs(`document.querySelectorAll('.cfg-field').length`,50);
    // 交互：导入弹窗
    await evalJs(`(function(){const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('导入配置'));if(b){b.click();return true;}return false;})()`,500);
    const importModal = await evalJs(`!!document.querySelector('.modal-mask')`,50);
    console.log(JSON.stringify({loginBrand,sidebarBrand,config:info,osFields,importModal,jsErrors:errors.length,errors:errors.slice(0,3)},null,2));
  } finally { proc.kill(); }
})().catch(e=>{console.error('FATAL',e);process.exit(1)});
