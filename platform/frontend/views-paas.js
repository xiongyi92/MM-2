'use strict';
/* P 层：Kubernetes 节点、工作负载、事件 */

Views.paasNodes = async function (el) {
  const seq = App.seq;
  async function load() {
    let nodes, nss;
    try { [nodes, nss] = await Promise.all([api('/api/k8s/nodes'), api('/api/k8s/namespaces')]); }
    catch (e) { if (seq === App.seq) el.innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    const cards = nodes.map(n => `<div class="card node-card">
      <div class="node-head">
        <div>
          <div class="node-name">${esc(n.name)} ${n.roles.map(r => `<span class="tag-role">${esc(r)}</span>`).join(' ')}</div>
          <div class="node-meta">${esc(n.ip)} · ${esc(n.version)} · ${esc(n.arch || '')} · ${esc(n.os || '')}</div>
        </div>
        ${n.ready ? badge('Ready', 'ok') : badge('NotReady', 'err')}
      </div>
      <div class="node-res">
        <div class="res-item">
          <div class="res-top"><span>CPU 使用</span><b>${n.cpu_used} / ${n.cpu_alloc} 核</b></div>
          ${progressHtml(n.cpu_pct)}
        </div>
        <div class="res-item">
          <div class="res-top"><span>内存使用</span><b>${(n.mem_used / 1073741824).toFixed(2)} / ${(n.mem_alloc / 1073741824).toFixed(1)} GB</b></div>
          ${progressHtml(n.mem_pct)}
        </div>
      </div>
      <div class="node-meta" style="margin-top:11px">Pod 容量 ${esc(n.pods_capacity || '-')} · 已运行 ${esc(n.created)}</div>
    </div>`).join('');
    el.innerHTML = `<div class="grid grid-3" style="margin-bottom:16px">${cards || '<div class="empty">暂无节点</div>'}</div>
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>命名空间</div><span class="card-hint">共 ${nss.length} 个</span></div>
        <div class="card-body">
          ${nss.map(n => `<span class="chip" style="margin:3px 6px 3px 0">${esc(n.name)} ${n.status === 'Active' ? '' : `<span class="dim">(${esc(n.status)})</span>`}</span>`).join('')}
        </div>
      </div>`;
  }
  el.innerHTML = `<div class="loading"><span class="spinner"></span>加载节点信息...</div>`;
  await load();
  setTimer(load, 15000, seq);
};

Views.paasWorkloads = async function (el) {
  const seq = App.seq;
  let tab = 'deploy', nsFilter = '', namespaces = [];

  el.innerHTML = `<div class="toolbar">
      <label>命名空间</label><select id="wl-ns"><option value="">全部命名空间</option></select>
      <span class="spacer"></span>
      <span class="card-hint" id="wl-sum"></span>
    </div>
    <div class="tabs" id="wl-tabs">
      <div class="tab active" data-tab="deploy">Deployment</div>
      <div class="tab" data-tab="pod">Pod</div>
      <div class="tab" data-tab="svc">Service</div>
    </div>
    <div id="wl-body"><div class="loading"><span class="spinner"></span>加载中...</div></div>`;

  async function load() {
    const body = $('#wl-body');
    if (!body) return;
    const q = nsFilter ? '?namespace=' + encodeURIComponent(nsFilter) : '';
    try {
      if (tab === 'deploy') {
        const rows = await api('/api/k8s/deployments' + q);
        if (seq !== App.seq) return;
        $('#wl-sum').textContent = `共 ${rows.length} 个 Deployment`;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '名称', render: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
          { title: '就绪', render: r => badge(`${r.ready}/${r.replicas}`, r.ready === r.replicas && r.replicas > 0 ? 'ok' : (r.replicas === 0 ? 'muted' : 'warn')) },
          { title: '镜像', render: r => r.containers.map(c => `<div class="mono small">${esc(c.image)}</div>`).join('') },
          { title: '端口', render: r => r.containers.map(c => (c.ports || []).map(p => `<span class="chip">${p}</span>`).join('')).join('') || '<span class="dim">-</span>' },
          { title: '修订', render: r => `<span class="muted">v${esc(r.revision)}</span>` },
          { title: '创建时间', render: r => `<span class="muted small nowrap">${esc(fmtTime(r.created))}</span>` },
          { title: '操作', cls: 'actions', render: r => `
              <button class="btn-link" data-dact="scale" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-replicas="${r.replicas}">扩缩容</button>
              <button class="btn-link" data-dact="restart" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">重启</button>
              <button class="btn-link" data-dact="image" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}" data-image="${esc(r.images[0] || '')}">升级</button>
              <button class="btn-link" data-dact="rollback" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">回滚</button>
              <button class="btn-link danger" data-dact="delete" data-ns="${esc(r.namespace)}" data-name="${esc(r.name)}">删除</button>` },
        ], rows, '暂无 Deployment')}</div></div>`;
        $$('#wl-body [data-dact]').forEach(b => b.onclick = () => onDeployAction(b.dataset));
      } else if (tab === 'pod') {
        const rows = await api('/api/k8s/pods' + q);
        if (seq !== App.seq) return;
        $('#wl-sum').textContent = `共 ${rows.length} 个 Pod · Running ${rows.filter(p => p.status === 'Running').length}`;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '名称', render: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
          { title: '状态', render: r => podBadge(r.status) },
          { title: '就绪', render: r => `<span class="small">${esc(r.ready)}</span>` },
          { title: '重启', render: r => r.restarts ? `<span style="color:#fbbf24">${r.restarts}</span>` : '<span class="dim">0</span>' },
          { title: '节点', render: r => `<span class="small muted">${esc(r.node || '-')}</span>` },
          { title: 'Pod IP', render: r => `<span class="mono small">${esc(r.ip || '-')}</span>` },
          { title: 'CPU', render: r => `<span class="small">${(r.cpu * 1000).toFixed(0)} m</span>` },
          { title: '内存', render: r => `<span class="small">${fmtBytes(r.mem)}</span>` },
          { title: '镜像', render: r => `<span class="mono small dim">${esc((r.images[0] || '').slice(0, 46))}</span>` },
        ], rows, '暂无 Pod')}</div></div>`;
      } else {
        const rows = await api('/api/k8s/services' + q);
        if (seq !== App.seq) return;
        $('#wl-sum').textContent = `共 ${rows.length} 个 Service`;
        body.innerHTML = `<div class="card"><div class="card-body no-pad">${table([
          { title: '名称', render: r => `<b>${esc(r.name)}</b><div class="dim small">${esc(r.namespace)}</div>` },
          { title: '类型', render: r => badge(r.type, r.type === 'NodePort' ? 'cyan' : (r.type === 'LoadBalancer' ? 'purple' : 'info')) },
          { title: 'ClusterIP', render: r => `<span class="mono small">${esc(r.clusterIP || '-')}</span>` },
          { title: '端口', render: r => r.ports.map(p => `<span class="chip">${p.port}→${p.targetPort}${p.nodePort ? ' / NodePort ' + p.nodePort : ''}</span>`).join('') },
          { title: 'Selector', render: r => Object.entries(r.selector || {}).map(([k, v]) => `<span class="mono small">${esc(k)}=${esc(v)}</span>`).join(' ') || '<span class="dim">-</span>' },
          { title: '创建时间', render: r => `<span class="muted small nowrap">${esc(fmtTime(r.created))}</span>` },
        ], rows, '暂无 Service')}</div></div>`;
      }
    } catch (e) { if (seq === App.seq) body.innerHTML = errBanner(e.message); }
  }

  async function onDeployAction(ds) {
    const { dact, ns, name, replicas, image } = ds;
    if (dact === 'scale') {
      return openModal({
        title: `扩缩容 · ${ns}/${name}`, width: '420px', okText: '应用',
        body: `<label class="field"><span>目标副本数（0~20）</span><input id="f-replicas" type="number" min="0" max="20" value="${replicas}"></label>`,
        onOk: async () => {
          const n = parseInt($('#f-replicas').value, 10);
          if (isNaN(n) || n < 0 || n > 20) throw new Error('副本数需为 0~20 的整数');
          await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/scale`, { method: 'POST', body: { replicas: n } });
          toast(`已调整 ${name} 副本数为 ${n}`, 'ok');
          setTimeout(load, 800);
        },
      });
    }
    if (dact === 'restart') {
      return confirmDialog('重启应用', `确认对 <b>${esc(ns)}/${esc(name)}</b> 执行滚动重启？<br><span class="muted small">将逐个重建 Pod，期间服务可能有短暂抖动。</span>`,
        async () => {
          await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/restart`, { method: 'POST', body: {} });
          toast(`已触发 ${name} 滚动重启`, 'ok');
          setTimeout(load, 1000);
        }, { okText: '确认重启', danger: false });
    }
    if (dact === 'image') {
      return openModal({
        title: `升级镜像 · ${ns}/${name}`, width: '520px', okText: '开始升级', busyText: '滚动更新中...',
        body: `<label class="field"><span>当前镜像</span><input type="text" value="${esc(image)}" disabled></label>
          <label class="field"><span>目标镜像</span><input id="f-image" type="text" value="${esc(image)}" placeholder="如 nginx:1.27-alpine">
          <div class="hint">将更新 Deployment 镜像并等待滚动发布完成（最长约 3 分钟），版本变更会自动记录，可在「回滚」中恢复。</div></label>`,
        onOk: async () => {
          const img = $('#f-image').value.trim();
          if (!img || img === image) throw new Error('请输入与当前不同的目标镜像');
          const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/image`, { method: 'POST', body: { image: img } });
          toast(r.ok ? `升级成功：${r.detail}` : `升级未完全就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
          load();
        },
      });
    }
    if (dact === 'rollback') {
      let vers;
      try { vers = await api(`/api/k8s/versions?app=${encodeURIComponent(name)}&namespace=${encodeURIComponent(ns)}`); }
      catch (e) { return toast(e.message, 'err'); }
      const rows = vers.filter(v => v.status === 'active');
      const html = rows.length ? `<div class="card" style="box-shadow:none"><div class="card-body no-pad">${table([
        { title: '时间', render: v => `<span class="small muted nowrap">${esc(fmtTime(v.created_at))}</span>` },
        { title: '镜像', render: v => `<div class="mono small">${esc(v.image)}</div>${v.previous_image ? `<div class="dim small">← ${esc(v.previous_image)}</div>` : ''}` },
        { title: '说明', render: v => `<span class="small muted">${esc(v.note || '')}</span>` },
        { title: '', render: v => `<button class="btn-link" data-rb="${v.id}" data-img="${esc(v.image)}">回滚到此版本</button>` },
      ], rows)}</div></div>` : `<div class="empty">暂无历史版本记录（部署或升级后会自动记录）</div>`;
      openModal({ title: `版本历史 · ${ns}/${name}`, width: '680px', hideOk: true, cancelText: '关闭', body: html });
      $$('#modal-root [data-rb]').forEach(b => b.onclick = async () => {
        const img = b.dataset.img;
        b.disabled = true; b.textContent = '回滚中...';
        try {
          const r = await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/rollback`, { method: 'POST', body: { image: img } });
          toast(r.ok ? `回滚成功：${r.detail}` : `回滚未就绪：${r.detail}`, r.ok ? 'ok' : 'warn');
          closeModal(); load();
        } catch (e) { toast(e.message, 'err'); b.disabled = false; b.textContent = '回滚到此版本'; }
      });
      return;
    }
    if (dact === 'delete') {
      return confirmDialog('删除应用', `确认删除 Deployment <b>${esc(ns)}/${esc(name)}</b> 及其 Service？<br><span class="muted small">对应 Pod 将被终止并删除。</span>`,
        async () => {
          await api(`/api/k8s/deployments/${encodeURIComponent(ns)}/${encodeURIComponent(name)}?with_service=1`, { method: 'DELETE' });
          toast(`已删除 ${name}`, 'ok');
          setTimeout(load, 1000);
        }, { okText: '确认删除' });
    }
  }

  $('#wl-tabs').addEventListener('click', e => {
    const t = e.target.closest('.tab');
    if (!t) return;
    $$('#wl-tabs .tab').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    tab = t.dataset.tab;
    $('#wl-body').innerHTML = `<div class="loading"><span class="spinner"></span>加载中...</div>`;
    load();
  });

  // 初始化命名空间下拉
  api('/api/k8s/namespaces').then(nss => {
    if (seq !== App.seq) return;
    namespaces = nss;
    const sel = $('#wl-ns');
    if (!sel) return;
    sel.innerHTML = `<option value="">全部命名空间</option>` + nss.map(n => `<option value="${esc(n.name)}">${esc(n.name)}</option>`).join('');
    sel.onchange = () => { nsFilter = sel.value; $('#wl-body').innerHTML = `<div class="loading"><span class="spinner"></span>加载中...</div>`; load(); };
  }).catch(() => {});

  await load();
  setTimer(load, 15000, seq);
};

Views.paasEvents = async function (el) {
  const seq = App.seq;
  let nsFilter = '';
  el.innerHTML = `<div class="toolbar"><label>命名空间</label><select id="ev-ns"><option value="">全部</option></select><span class="spacer"></span><span class="card-hint" id="ev-sum"></span></div>
    <div class="card"><div class="card-body no-pad" id="ev-body"><div class="loading"><span class="spinner"></span>加载事件...</div></div></div>`;

  async function load() {
    let rows;
    try { rows = await api('/api/k8s/events?limit=120' + (nsFilter ? '&namespace=' + encodeURIComponent(nsFilter) : '')); }
    catch (e) { if (seq === App.seq) $('#ev-body').innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    $('#ev-sum').textContent = `共 ${rows.length} 条事件 · Warning ${rows.filter(r => r.type === 'Warning').length}`;
    $('#ev-body').innerHTML = table([
      { title: '类型', render: r => badge(r.type, r.type === 'Warning' ? 'warn' : 'info') },
      { title: '原因', render: r => `<b>${esc(r.reason)}</b>` },
      { title: '对象', render: r => `<span class="mono small">${esc(r.object)}</span><div class="dim small">${esc(r.namespace)}</div>` },
      { title: '消息', render: r => `<span class="small muted">${esc(r.message)}</span>` },
      { title: '次数', render: r => `<span class="small">${r.count || 1}</span>` },
      { title: '最近时间', render: r => `<span class="small muted nowrap">${esc(fmtTime(r.time))}</span>` },
    ], rows, '暂无事件');
  }

  api('/api/k8s/namespaces').then(nss => {
    if (seq !== App.seq) return;
    const sel = $('#ev-ns');
    if (!sel) return;
    sel.innerHTML = `<option value="">全部</option>` + nss.map(n => `<option value="${esc(n.name)}">${esc(n.name)}</option>`).join('');
    sel.onchange = () => { nsFilter = sel.value; load(); };
  }).catch(() => {});

  await load();
  setTimer(load, 20000, seq);
};
