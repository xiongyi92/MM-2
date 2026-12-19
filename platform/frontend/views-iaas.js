'use strict';
/* I 层：OpenStack 虚拟机与资源 */

Views.iaasServers = async function (el) {
  const seq = App.seq;
  let servers = [], projects = [], filter = 'all';
  el.innerHTML = `<div class="toolbar">
      <label>项目</label><select id="srv-proj"><option value="all">全部项目</option></select>
      <span class="spacer"></span>
      <span class="card-hint" id="srv-sum"></span>
      <button class="btn btn-primary btn-sm" id="btn-create">＋ 创建虚拟机</button>
    </div>
    <div class="card"><div class="card-body no-pad" id="srv-tbl"><div class="loading"><span class="spinner"></span>加载虚拟机列表...</div></div></div>`;

  function renderTable() {
    const rows = servers.filter(s => filter === 'all' || s.project === filter);
    $('#srv-sum').textContent = `共 ${rows.length} 台 · 运行 ${rows.filter(s => s.status === 'ACTIVE').length} 台`;
    $('#srv-tbl').innerHTML = table([
      { title: '名称', render: s => `<b>${esc(s.name)}</b><div class="dim mono" style="font-size:10.5px">${esc(s.id.slice(0, 8))}</div>` },
      { title: '状态', render: s => serverBadge(s.status) },
      { title: '项目', render: s => `<span class="chip">${esc(s.project)}</span>` },
      { title: '规格', render: s => `<span class="small">${esc(s.flavor.name || '-')}</span><div class="dim small">${s.flavor.vcpus} vCPU / ${s.flavor.ram} MB / ${s.flavor.disk} GB</div>` },
      { title: 'IP 地址', render: s => (s.ips || []).map(i => `<span class="mono">${esc(i.addr)}</span> ${i.type === 'floating' ? '<span class="badge badge-cyan">浮动</span>' : ''}<div class="dim" style="font-size:10.5px">${esc(i.net)}</div>`).join('') || '<span class="dim">-</span>' },
      { title: '宿主机', render: s => `<span class="small muted">${esc(s.host || '-')}</span>` },
      { title: '创建时间', render: s => `<span class="muted small nowrap">${esc(fmtTime(s.created))}</span>` },
      { title: '操作', cls: 'actions', render: s => {
          let btns = '';
          if (s.status === 'ACTIVE') btns += `<button class="btn-link warn" data-act="stop" data-id="${s.id}">停止</button><button class="btn-link" data-act="reboot" data-id="${s.id}">重启</button>`;
          if (s.status === 'SHUTOFF') btns += `<button class="btn-link" data-act="start" data-id="${s.id}">启动</button>`;
          btns += `<button class="btn-link danger" data-act="delete" data-id="${s.id}">删除</button>`;
          return btns;
        } },
    ], rows, '暂无虚拟机');
    $$('#srv-tbl [data-act]').forEach(b => b.onclick = () => onAction(b.dataset.id, b.dataset.act));
  }

  async function load() {
    try {
      const res = await Promise.all([api('/api/iaas/servers'), api('/api/iaas/projects')]);
      servers = res[0]; projects = res[1];
    } catch (e) { if (seq === App.seq) $('#srv-tbl').innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    const sel = $('#srv-proj');
    if (sel && sel.options.length <= 1) {
      sel.innerHTML = `<option value="all">全部项目</option>` + projects.map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('');
      sel.onchange = () => { filter = sel.value; renderTable(); };
    }
    renderTable();
  }

  async function onAction(id, act) {
    const s = servers.find(x => x.id === id);
    if (!s) return;
    if (act === 'delete') {
      return confirmDialog('删除虚拟机', `确认删除虚拟机 <b>${esc(s.name)}</b>（项目 <span class="chip">${esc(s.project)}</span>）？<br><span class="muted small">删除后实例及其磁盘将被释放，不可恢复。</span>`,
        async () => {
          await api(`/api/iaas/servers/${s.id}/action`, { method: 'POST', body: { action: 'delete', project: s.project, name: s.name } });
          toast(`已提交删除 ${s.name}`, 'ok');
          setTimeout(load, 1500);
        }, { okText: '确认删除' });
    }
    try {
      await api(`/api/iaas/servers/${s.id}/action`, { method: 'POST', body: { action: act, project: s.project, name: s.name } });
      toast(`已提交 ${s.name} 的「${({ start: '启动', stop: '停止', reboot: '重启' })[act]}」操作`, 'ok');
      setTimeout(load, 1200);
    } catch (e) { toast(e.message, 'err'); }
  }

  async function openCreate() {
    let imgs, flavs, nets, projs;
    try {
      [imgs, flavs, nets, projs] = await Promise.all([
        api('/api/iaas/images'), api('/api/iaas/flavors'), api('/api/iaas/networks'), api('/api/iaas/projects')]);
    } catch (e) { return toast(e.message, 'err'); }
    const activeImgs = imgs.filter(i => i.status === 'active');
    openModal({
      title: '创建虚拟机', width: '620px', okText: '创建', busyText: '提交中...',
      body: `<div class="form-grid">
        <label class="field"><span>项目</span><select id="f-project">${projs.map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('')}</select></label>
        <label class="field"><span>虚拟机名称</span><input id="f-name" type="text" placeholder="如 vm-web-01"></label>
        <label class="field"><span>镜像</span><select id="f-image">${activeImgs.map(i => `<option value="${esc(i.id)}">${esc(i.name)}（${esc(i.disk_format)} · ${fmtBytes(i.size)}）</option>`).join('')}</select></label>
        <label class="field"><span>规格</span><select id="f-flavor">${flavs.map(f => `<option value="${esc(f.id)}">${esc(f.name)}（${f.vcpus}C / ${f.ram}MB / ${f.disk}GB）</option>`).join('')}</select></label>
        <label class="field"><span>网络</span><select id="f-net">${nets.map(n => `<option value="${esc(n.id)}">${esc(n.name)}${n['router:external'] ? '（外部）' : ''}${n.shared ? '（共享）' : ''}</option>`).join('')}</select></label>
        <label class="field"><span>SSH 密钥名称（可选）</span><input id="f-key" type="text" placeholder="留空表示不注入密钥"></label>
        <div class="field full"><div class="hint">虚拟机创建后将接入所选网络，可在控制台或通过浮动 IP 访问。使用 cloud-init 镜像可自动注入密钥。</div></div>
      </div>`,
      onOk: async () => {
        const body = {
          project: $('#f-project').value, name: $('#f-name').value.trim(), image_id: $('#f-image').value,
          flavor_id: $('#f-flavor').value, network_id: $('#f-net').value, key_name: $('#f-key').value.trim(),
        };
        if (!body.name) throw new Error('请输入虚拟机名称');
        const r = await api('/api/iaas/servers', { method: 'POST', body });
        toast(`已提交创建 ${r.name}，正在后台构建`, 'ok');
        setTimeout(load, 1500);
      },
    });
  }

  $('#btn-create').onclick = openCreate;
  await load();
  setTimer(load, 15000, seq);
};

/* ---------------- 网络与镜像 ---------------- */
Views.iaasResources = async function (el) {
  const seq = App.seq;
  let tab = 'images';
  el.innerHTML = `<div class="tabs" id="res-tabs">
      <div class="tab active" data-tab="images">镜像</div>
      <div class="tab" data-tab="networks">网络与子网</div>
      <div class="tab" data-tab="fips">浮动 IP</div>
      <div class="tab" data-tab="routers">路由</div>
      <div class="tab" data-tab="quotas">配额</div>
    </div>
    <div id="res-body"><div class="loading"><span class="spinner"></span>加载中...</div></div>`;

  async function load() {
    const body = $('#res-body');
    if (!body) return;
    try {
      if (tab === 'images') {
        const rows = await api('/api/iaas/images');
        if (seq !== App.seq) return;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '镜像名称', render: r => `<b>${esc(r.name)}</b><div class="dim mono" style="font-size:10.5px">${esc(r.id.slice(0, 8))}</div>` },
          { title: '格式', render: r => `<span class="chip">${esc(r.disk_format)}</span>` },
          { title: '大小', render: r => fmtBytes(r.size) },
          { title: '可见性', render: r => badge(r.visibility, r.visibility === 'public' ? 'cyan' : 'muted') },
          { title: '状态', render: r => badge(r.status, r.status === 'active' ? 'ok' : 'warn') },
          { title: '创建时间', render: r => `<span class="muted small">${esc(fmtTime(r.created))}</span>` },
        ], rows, '暂无镜像')}</div></div>`;
      } else if (tab === 'networks') {
        const rows = await api('/api/iaas/networks');
        if (seq !== App.seq) return;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '网络名称', render: r => `<b>${esc(r.name)}</b> <span class="dim mono" style="font-size:10.5px">${esc(r.id.slice(0, 8))}</span>` },
          { title: '状态', render: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'warn') },
          { title: '类型', render: r => `${r['router:external'] ? badge('外部网络', 'cyan') : badge('租户网络', 'info')} ${r.shared ? badge('共享', 'purple') : ''}` },
          { title: '子网', render: r => (r.subnet_detail || []).map(s => `<div><span class="mono">${esc(s.name || '-')}</span> <span class="muted">${esc(s.cidr)}</span> <span class="dim small">gw ${esc(s.gateway_ip || '-')}</span></div>`).join('') || '<span class="dim">-</span>' },
        ], rows, '暂无网络')}</div></div>`;
      } else if (tab === 'fips') {
        const rows = await api('/api/iaas/floatingips');
        if (seq !== App.seq) return;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '浮动 IP', render: r => `<b class="mono">${esc(r.floating_ip_address)}</b>` },
          { title: '绑定固定 IP', render: r => r.fixed_ip_address ? `<span class="mono">${esc(r.fixed_ip_address)}</span>` : '<span class="dim">未绑定</span>' },
          { title: '状态', render: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'muted') },
          { title: '项目', render: r => `<span class="chip">${esc(r.project)}</span>` },
          { title: '端口', render: r => `<span class="dim mono">${r.port_id ? esc(r.port_id.slice(0, 13)) + '…' : '-'}</span>` },
        ], rows, '暂无浮动 IP')}</div></div>`;
      } else if (tab === 'routers') {
        const rows = await api('/api/iaas/routers');
        if (seq !== App.seq) return;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '路由名称', render: r => `<b>${esc(r.name || '-')}</b>` },
          { title: '状态', render: r => badge(r.status, r.status === 'ACTIVE' ? 'ok' : 'warn') },
          { title: '管理状态', render: r => r.admin_state_up ? badge('UP', 'ok') : badge('DOWN', 'muted') },
        ], rows, '暂无路由')}</div></div>`;
      } else if (tab === 'quotas') {
        const projs = await api('/api/iaas/projects');
        if (seq !== App.seq) return;
        body.innerHTML = `<div class="toolbar"><label>项目</label><select id="q-proj">${projs.map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('')}</select></div><div id="q-body"><div class="loading">加载配额...</div></div>`;
        const loadQ = async () => {
          const proj = $('#q-proj').value;
          try {
            const q = await api('/api/iaas/quotas?project=' + encodeURIComponent(proj));
            if (seq !== App.seq) return;
            const nv = q.nova || {}, nt = q.neutron || {};
            const bar = (used, max, unit) => {
              const pct = max > 0 ? used / max * 100 : 0;
              return `<div class="res-item"><div class="res-top"><span>${used} / ${max} ${unit || ''}</span><b>${pct.toFixed(0)}%</b></div>${progressHtml(pct)}</div>`;
            };
            $('#q-body').innerHTML = `<div class="grid grid-2">
              <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>计算（Nova）配额</div></div><div class="card-body">
                <div class="node-res" style="grid-template-columns:1fr 1fr">
                  ${bar(nv.totalCoresUsed || 0, nv.maxTotalCores || 0, 'vCPU')}
                  ${bar(nv.totalRAMUsed || 0, nv.maxTotalRAMSize || 0, 'MB')}
                  ${bar(nv.totalInstancesUsed || 0, nv.maxTotalInstances || 0, '台')}
                  ${bar(nv.totalFloatingIpsUsed || 0, nv.maxTotalFloatingIps || 0, '个')}
                </div></div></div>
              <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>网络（Neutron）配额</div></div><div class="card-body">
                <div class="kv">
                  <dt>网络</dt><dd>${nt.network ?? '-'}</dd>
                  <dt>子网</dt><dd>${nt.subnet ?? '-'}</dd>
                  <dt>路由</dt><dd>${nt.router ?? '-'}</dd>
                  <dt>浮动 IP</dt><dd>${nt.floatingip ?? '-'}</dd>
                  <dt>端口</dt><dd>${nt.port ?? '-'}</dd>
                  <dt>安全组</dt><dd>${nt.security_group ?? '-'}</dd>
                </div></div></div>
            </div>`;
          } catch (e) { $('#q-body').innerHTML = errBanner(e.message); }
        };
        $('#q-proj').onchange = loadQ;
        await loadQ();
      }
    } catch (e) { if (seq === App.seq) body.innerHTML = errBanner(e.message); }
  }

  $('#res-tabs').addEventListener('click', e => {
    const t = e.target.closest('.tab');
    if (!t) return;
    $$('#res-tabs .tab').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    tab = t.dataset.tab;
    $('#res-body').innerHTML = `<div class="loading"><span class="spinner"></span>加载中...</div>`;
    load();
  });
  await load();
};
