'use strict';
/* 流水线：部署流水线 + 升级流水线 */

function renderRunHtml(run) {
  const steps = run.steps || [];
  return `<div class="flex" style="justify-content:space-between;margin-bottom:12px;flex-wrap:wrap;gap:8px">
      <div class="flex">${runBadge(run.status)} <b>${esc(run.pipeline_name)}</b>
        <span class="badge badge-${run.type === 'upgrade' ? 'purple' : 'info'}">${run.type === 'upgrade' ? '升级' : '部署'}</span></div>
      <span class="muted small">${esc(run.namespace)}/${esc(run.app)} · ${esc(run.started_at || '')}${run.finished_at ? ' → ' + esc(run.finished_at.slice(11)) : ''}</span>
    </div>
    <div class="timeline">${steps.map(s => `<div class="tl-item ${s.status}">
        <div class="tl-name">${esc(s.name)} ${stepBadge(s.status)} <span class="tl-time">${esc(fmtTime(s.started_at))}</span></div>
        ${s.detail ? `<div class="tl-detail">${esc(s.detail)}</div>` : ''}
      </div>`).join('') || '<div class="empty">等待步骤执行...</div>'}</div>`;
}

function openRunModal(runId, onDone) {
  let stopped = false;
  let doneCalled = false;
  const finish = () => { if (!doneCalled) { doneCalled = true; if (onDone) onDone(); } };
  openModal({
    title: `流水线运行 #${runId}`, width: '680px', hideOk: true, cancelText: '关闭',
    body: `<div id="run-body"><div class="loading"><span class="spinner"></span>加载运行详情...</div></div>`,
    onClose: () => { stopped = true; finish(); },
  });
  async function tick() {
    if (stopped) return;
    const body = document.getElementById('run-body');
    if (!body) { stopped = true; finish(); return; }
    let run;
    try { run = await api('/api/pipelines/runs/' + runId); }
    catch (e) { body.innerHTML = errBanner(e.message); return; }
    const b2 = document.getElementById('run-body');
    if (b2) b2.innerHTML = renderRunHtml(run);
    if (run.status === 'running' || run.status === 'pending') setTimeout(tick, 1500);
    else finish();
  }
  tick();
}

function openPipelineForm(p, onSaved) {
  const isEdit = !!p;
  p = p || { name: '', type: 'deploy', app: '', namespace: 'default', image: '', replicas: 1, port: 80, service_type: 'ClusterIP', env: '', description: '' };
  openModal({
    title: isEdit ? `编辑流水线 · ${p.name}` : '新建流水线', width: '640px', okText: isEdit ? '保存' : '创建',
    body: `<div class="form-grid">
      <label class="field"><span>流水线名称</span><input id="pf-name" type="text" value="${esc(p.name)}" placeholder="如 部署-web"></label>
      <label class="field"><span>类型</span><select id="pf-type">
        <option value="deploy" ${p.type === 'deploy' ? 'selected' : ''}>部署流水线（创建/更新 Deployment + Service）</option>
        <option value="upgrade" ${p.type === 'upgrade' ? 'selected' : ''}>升级流水线（更新镜像并支持回滚）</option></select></label>
      <label class="field"><span>应用名（小写字母/数字/中划线）</span><input id="pf-app" type="text" value="${esc(p.app)}" placeholder="如 web"></label>
      <label class="field"><span>命名空间</span><input id="pf-ns" type="text" value="${esc(p.namespace)}" placeholder="default"></label>
      <label class="field full"><span>镜像地址</span><input id="pf-image" type="text" value="${esc(p.image)}" placeholder="如 nginx:alpine"></label>
      <label class="field"><span>副本数</span><input id="pf-replicas" type="number" min="0" max="20" value="${p.replicas}"></label>
      <label class="field"><span>容器/服务端口</span><input id="pf-port" type="number" min="1" max="65535" value="${p.port}"></label>
      <label class="field"><span>Service 类型</span><select id="pf-svc">
        ${['ClusterIP', 'NodePort', 'LoadBalancer'].map(t => `<option value="${t}" ${p.service_type === t ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      <label class="field"><span>描述（可选）</span><input id="pf-desc" type="text" value="${esc(p.description || '')}"></label>
      <label class="field full"><span>环境变量（每行 KEY=VALUE，可选）</span><textarea id="pf-env" rows="3" placeholder="APP_ENV=prod">${esc(p.env || '')}</textarea></label>
      <div class="field full"><div class="hint">部署流水线会依次执行：校验集群 → 应用 Deployment → 应用 Service → 等待滚动就绪 → 健康检查 → 记录版本；升级流水线会记录旧镜像，失败时自动回滚。</div></div>
    </div>`,
    onOk: async () => {
      const body = {
        name: $('#pf-name').value.trim(), type: $('#pf-type').value, app: $('#pf-app').value.trim().toLowerCase(),
        namespace: $('#pf-ns').value.trim() || 'default', image: $('#pf-image').value.trim(),
        replicas: parseInt($('#pf-replicas').value, 10), port: parseInt($('#pf-port').value, 10),
        service_type: $('#pf-svc').value, env: $('#pf-env').value, description: $('#pf-desc').value.trim(),
      };
      if (isEdit) await api('/api/pipelines/' + p.id, { method: 'PUT', body });
      else await api('/api/pipelines', { method: 'POST', body });
      toast(isEdit ? '流水线已保存' : '流水线已创建', 'ok');
      onSaved();
    },
  });
}

Views.pipelines = async function (el) {
  const seq = App.seq;
  let pipelines = [], runs = [], typeFilter = 'all';

  el.innerHTML = `<div class="toolbar">
      <label>类型</label>
      <select id="pl-type"><option value="all">全部</option><option value="deploy">部署流水线</option><option value="upgrade">升级流水线</option></select>
      <span class="spacer"></span>
      <button class="btn btn-primary btn-sm" id="btn-pl-new">＋ 新建流水线</button>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>流水线定义</div><span class="card-hint" id="pl-sum"></span></div>
      <div class="card-body no-pad" id="pl-body"><div class="loading">加载中...</div></div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>运行历史</div><span class="card-hint" id="rn-sum"></span></div>
      <div class="card-body no-pad" id="rn-body"><div class="loading">加载中...</div></div>
    </div>`;

  function render() {
    const list = pipelines.filter(p => typeFilter === 'all' || p.type === typeFilter);
    $('#pl-sum').textContent = `共 ${list.length} 条 · 部署 ${pipelines.filter(p => p.type === 'deploy').length} · 升级 ${pipelines.filter(p => p.type === 'upgrade').length}`;
    $('#pl-body').innerHTML = table([
      { title: '流水线', render: p => `<b>${esc(p.name)}</b><div class="dim small">${esc(p.description || '')}</div>` },
      { title: '类型', render: p => `<span class="badge badge-${p.type === 'upgrade' ? 'purple' : 'info'}">${p.type === 'upgrade' ? '升级' : '部署'}</span>` },
      { title: '应用', render: p => `<span class="mono small">${esc(p.namespace)}/${esc(p.app)}</span>` },
      { title: '镜像', render: p => `<span class="mono small">${esc(p.image)}</span>` },
      { title: '配置', render: p => `<span class="small muted">${p.replicas} 副本 · 端口 ${p.port} · ${esc(p.service_type)}</span>` },
      { title: '更新时间', render: p => `<span class="muted small nowrap">${esc(fmtTime(p.updated_at))}</span>` },
      { title: '操作', cls: 'actions', render: p => `
          <button class="btn-link" data-pl="run" data-id="${p.id}">▶ 执行</button>
          <button class="btn-link" data-pl="edit" data-id="${p.id}">编辑</button>
          <button class="btn-link danger" data-pl="del" data-id="${p.id}">删除</button>` },
    ], list, '暂无流水线，点击右上角「新建流水线」创建');

    $('#rn-sum').textContent = `最近 ${runs.length} 次运行`;
    $('#rn-body').innerHTML = table([
      { title: 'ID', render: r => `<span class="mono">#${r.id}</span>` },
      { title: '流水线', render: r => `<b>${esc(r.pipeline_name)}</b>` },
      { title: '类型', render: r => `<span class="badge badge-${r.type === 'upgrade' ? 'purple' : 'info'}">${r.type === 'upgrade' ? '升级' : '部署'}</span>` },
      { title: '应用', render: r => `<span class="mono small">${esc(r.namespace)}/${esc(r.app)}</span>` },
      { title: '状态', render: r => runBadge(r.status) },
      { title: '触发', render: r => `<span class="small muted">${r.trigger === 'manual' ? '手动' : esc(r.trigger)}</span>` },
      { title: '开始时间', render: r => `<span class="small muted nowrap">${esc(fmtTime(r.started_at))}</span>` },
      { title: '操作', cls: 'actions', render: r => `<button class="btn-link" data-run="${r.id}">查看步骤</button>` },
    ], runs, '暂无运行记录');

    $$('[data-pl]').forEach(b => b.onclick = async () => {
      const id = Number(b.dataset.id);
      const p = pipelines.find(x => x.id === id);
      if (b.dataset.pl === 'run') {
        b.disabled = true; b.textContent = '提交中...';
        try {
          const r = await api(`/api/pipelines/${id}/run`, { method: 'POST', body: {} });
          toast(`流水线「${p.name}」已开始执行`, 'ok');
          openRunModal(r.run_id, () => load());
        } catch (e) { toast(e.message, 'err'); }
        b.disabled = false; b.textContent = '▶ 执行';
      } else if (b.dataset.pl === 'edit') {
        openPipelineForm(p, load);
      } else {
        confirmDialog('删除流水线', `确认删除流水线 <b>${esc(p.name)}</b>？<br><span class="muted small">已有运行记录会保留。</span>`, async () => {
          await api('/api/pipelines/' + id, { method: 'DELETE' });
          toast('流水线已删除', 'ok'); load();
        }, { okText: '确认删除' });
      }
    });
    $$('[data-run]').forEach(b => b.onclick = () => openRunModal(Number(b.dataset.run)));
  }

  async function load() {
    try {
      const res = await Promise.all([api('/api/pipelines'), api('/api/pipelines/runs?limit=30')]);
      pipelines = res[0]; runs = res[1];
    } catch (e) { if (seq === App.seq) $('#pl-body').innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render();
  }

  $('#pl-type').onchange = e => { typeFilter = e.target.value; render(); };
  $('#btn-pl-new').onclick = () => openPipelineForm(null, load);
  await load();
  setTimer(load, 15000, seq);
};

/* ---------------- 升级流水线 ---------------- */
Views.upgrades = async function (el) {
  const seq = App.seq;
  let deps = [], versions = [];

  el.innerHTML = `<div class="banner banner-info">升级流水线：选择应用 → 输入新镜像 → 自动执行「校验 → 更新镜像 → 等待滚动更新 → 健康检查 → 记录版本」，失败时自动回滚到旧版本；历史版本可随时手动回滚。</div>
    <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>应用列表（Deployment）</div><span class="card-hint" id="up-sum"></span></div>
    <div class="card-body no-pad" id="up-body"><div class="loading"><span class="spinner"></span>加载应用...</div></div></div>`;

  function render() {
    $('#up-sum').textContent = `共 ${deps.length} 个应用`;
    $('#up-body').innerHTML = table([
      { title: '应用', render: d => `<b>${esc(d.name)}</b><div class="dim small">${esc(d.namespace)}</div>` },
      { title: '当前镜像', render: d => d.containers.map(c => `<div class="mono small">${esc(c.image)}</div>`).join('') },
      { title: '状态', render: d => badge(`${d.ready}/${d.replicas}`, d.ready === d.replicas && d.replicas > 0 ? 'ok' : 'warn') },
      { title: '修订', render: d => `<span class="muted">v${esc(d.revision)}</span>` },
      { title: '最近变更', render: d => { const v = versions.find(x => x.app === d.name && x.namespace === d.namespace); return v ? `<span class="small muted">${esc(fmtTime(v.created_at))}</span><div class="dim small">${esc((v.note || '').slice(0, 30))}</div>` : '<span class="dim small">-</span>'; } },
      { title: '操作', cls: 'actions', render: d => `
          <button class="btn-link" data-up="upgrade" data-ns="${esc(d.namespace)}" data-name="${esc(d.name)}" data-image="${esc(d.images[0] || '')}">↑ 升级</button>
          <button class="btn-link" data-up="history" data-ns="${esc(d.namespace)}" data-name="${esc(d.name)}">版本历史</button>` },
    ], deps, '暂无 Deployment 应用');

    $$('[data-up]').forEach(b => b.onclick = () => {
      if (b.dataset.up === 'upgrade') openUpgradeDialog(b.dataset);
      else openHistory(b.dataset.ns, b.dataset.name);
    });
  }

  function openUpgradeDialog(ds) {
    openModal({
      title: `升级应用 · ${ds.ns}/${ds.name}`, width: '520px', okText: '开始升级', busyText: '提交中...',
      body: `<label class="field"><span>当前镜像</span><input type="text" value="${esc(ds.image)}" disabled></label>
        <label class="field"><span>新镜像</span><input id="up-image" type="text" value="${esc(ds.image)}" placeholder="如 nginx:1.27-alpine">
        <div class="hint">将自动创建/复用名为「升级-${esc(ds.name)}」的升级流水线并执行，完成后可在运行详情中查看每一步结果。</div></label>
        <label class="field"><span>升级备注（可选）</span><input id="up-note" type="text" placeholder="如：修复安全漏洞"></label>`,
      onOk: async () => {
        const img = $('#up-image').value.trim();
        if (!img) throw new Error('请输入新镜像');
        if (img === ds.image) throw new Error('新镜像与当前镜像相同');
        const pls = await api('/api/pipelines');
        let pl = pls.find(x => x.type === 'upgrade' && x.app === ds.name && x.namespace === ds.ns);
        const body = {
          name: `升级-${ds.name}`, type: 'upgrade', app: ds.name, namespace: ds.ns, image: img,
          replicas: 1, port: 80, service_type: 'ClusterIP', description: $('#up-note').value.trim() || '应用镜像升级',
        };
        if (pl) pl = await api('/api/pipelines/' + pl.id, { method: 'PUT', body });
        else pl = await api('/api/pipelines', { method: 'POST', body });
        const r = await api(`/api/pipelines/${pl.id}/run`, { method: 'POST', body: {} });
        toast('升级流水线已启动', 'ok');
        setTimeout(() => openRunModal(r.run_id, () => load()), 250);
      },
    });
  }

  async function openHistory(ns, name) {
    let rows;
    try { rows = await api(`/api/k8s/versions?app=${encodeURIComponent(name)}&namespace=${encodeURIComponent(ns)}`); }
    catch (e) { return toast(e.message, 'err'); }
    const html = rows.length ? `<div class="card" style="box-shadow:none;border:none"><div class="card-body no-pad">${table([
      { title: '时间', render: v => `<span class="small muted nowrap">${esc(fmtTime(v.created_at))}</span>` },
      { title: '镜像', render: v => `<div class="mono small">${esc(v.image)}</div>${v.previous_image ? `<div class="dim small">← ${esc(v.previous_image)}</div>` : ''}` },
      { title: '状态', render: v => badge(v.status, v.status === 'active' ? 'ok' : 'err') },
      { title: '说明', render: v => `<span class="small muted">${esc(v.note || '')}</span>` },
      { title: '', render: v => `<button class="btn-link" data-rbimg="${esc(v.image)}">回滚到此版本</button>` },
    ], rows)}</div></div>` : `<div class="empty">暂无版本记录，执行一次升级后会自动记录</div>`;
    openModal({ title: `版本历史 · ${ns}/${name}`, width: '740px', hideOk: true, cancelText: '关闭', body: html });
    $$('#modal-root [data-rbimg]').forEach(b => b.onclick = async () => {
      const img = b.dataset.rbimg;
      b.disabled = true; b.textContent = '回滚中...';
      try {
        const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/rollback`, { method: 'POST', body: { image: img } });
        toast(r.ok ? `回滚成功：${r.detail}` : `回滚未就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
        closeModal(); load();
      } catch (e) { toast(e.message, 'err'); b.disabled = false; b.textContent = '回滚到此版本'; }
    });
  }

  async function load() {
    try {
      const res = await Promise.all([api('/api/k8s/deployments'), api('/api/k8s/versions?limit=100')]);
      deps = res[0]; versions = res[1];
    } catch (e) { if (seq === App.seq) $('#up-body').innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render();
  }
  await load();
  setTimer(load, 15000, seq);
};
