'use strict';
/* 总览 + 审计日志 */

function _gaugeBox(pct, label, sub) {
  const p = Number(pct) || 0;
  return `<div class="gauge-box">${gaugeHtml(p)}<div class="gauge-info">
    <div class="g-val">${esc(label)}</div><div class="g-sub">${esc(sub)}</div></div></div>`;
}

Views.overview = async function (el) {
  const seq = App.seq;
  el.innerHTML = `<div class="loading"><span class="spinner"></span>正在加载全局数据...</div>`;

  function render(d) {
    const ia = d.iaas || {}, k8 = d.k8s || {}, sa = d.saas || {}, mo = d.monitor || {}, al = d.alerts || {}, host = d.host || {};
    const md = sa.mariadb || {}, mc = sa.memcached || {}, rmq = sa.rabbitmq || {};

    const kpis = `
      <div class="grid grid-4">
        <div class="card kpi">
          <div class="kpi-top"><span class="kpi-label">I 层 · 计算资源（OpenStack）</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">▣</span></div>
          <div class="kpi-value">${ia.error ? '—' : `${ia.servers_active || 0}<small> / ${ia.servers_total || 0} 台运行</small>`}</div>
          <div class="kpi-sub">${ia.error ? `<span style="color:#f87171">${esc(ia.error)}</span>` : `
            <span>vCPU <b>${ia.vcpus_used || 0}</b>/${ia.vcpus || 0}</span>
            <span>内存 <b>${((ia.mem_used_mb || 0) / 1024).toFixed(1)}</b>/${((ia.mem_mb || 0) / 1024).toFixed(0)} GB</span>
            <span>磁盘 <b>${ia.disk_used_gb || 0}</b>/${ia.disk_gb || 0} GB</span>`}</div>
        </div>
        <div class="card kpi">
          <div class="kpi-top"><span class="kpi-label">P 层 · 容器平台（Kubernetes）</span><span class="kpi-ico" style="background:rgba(34,211,238,.14);color:#22d3ee">⬢</span></div>
          <div class="kpi-value">${k8.error ? '—' : `${k8.nodes_ready || 0}<small> / ${k8.nodes || 0} 节点就绪</small>`}</div>
          <div class="kpi-sub">${k8.error ? `<span style="color:#f87171">${esc(k8.error)}</span>` : `
            <span>Pod <b>${k8.pods_running || 0}</b>/${k8.pods || 0} Running</span>
            <span>Deployment <b>${k8.deployments || 0}</b></span>
            <span>Namespace <b>${k8.namespaces || 0}</b></span>`}</div>
        </div>
        <div class="card kpi">
          <div class="kpi-top"><span class="kpi-label">S 层 · 服务与中间件</span><span class="kpi-ico" style="background:rgba(167,139,250,.15);color:#c4b5fd">⛁</span></div>
          <div class="kpi-value">${sa.error ? '—' : `${sa.services_active || 0}<small> / ${sa.services_total || 0} 服务正常</small>`}</div>
          <div class="kpi-sub">${sa.error ? `<span style="color:#f87171">${esc(sa.error)}</span>` : `
            <span>MariaDB 连接 <b>${md.threads_connected ?? '-'}</b> · QPS <b>${md.qps ?? '-'}</b></span>
            <span>RabbitMQ 队列 <b>${rmq.queues ?? '-'}</b> · 消息 <b>${rmq.messages ?? '-'}</b></span>
            <span>Memcached 命中 <b>${mc.hit_rate ?? '-'}%</b></span>`}</div>
        </div>
        <div class="card kpi">
          <div class="kpi-top"><span class="kpi-label">监控与告警</span><span class="kpi-ico" style="background:rgba(245,158,11,.15);color:#fbbf24">⚠</span></div>
          <div class="kpi-value" style="color:${al.active ? '#f87171' : '#4ade80'}">${al.active || 0}<small> 条活跃告警</small></div>
          <div class="kpi-sub">${mo.error ? `<span style="color:#f87171">${esc(mo.error)}</span>` : `
            <span>抓取目标 <b>${mo.targets_up || 0}</b>/${mo.targets || 0} UP</span>
            <span>告警规则 <b>${mo.rules || 0}</b> 条</span>
            <span>静默 <b>${al.silenced || 0}</b> 条</span>`}</div>
        </div>
      </div>`;

    const hostCard = host.error
      ? `<div class="card" style="margin-bottom:16px"><div class="card-body"><div class="banner banner-err mb-0">主机 Agent 不可用：${esc(host.error)}</div></div></div>`
      : `<div class="card" style="margin-bottom:16px">
          <div class="card-head"><div class="card-title"><span class="bar"></span>物理主机 ${esc(host.hostname || '')}</div>
            <span class="card-hint">${esc(host.os || '')} · 内核 ${esc(host.kernel || '')} · ${esc(host.cpu_model || '')} · ${host.cpu_count || '-'} 核 · 负载 ${host.load ? host.load['1'] : '-'} / ${host.load ? host.load['5'] : '-'} / ${host.load ? host.load['15'] : '-'} · 已运行 ${fmtUptime(host.uptime_seconds)}</span></div>
          <div class="card-body">
            <div class="gauges" style="justify-content:space-between">
              ${_gaugeBox(host.cpu_percent, 'CPU 使用率', `${host.cpu_count || '-'} 核 · 负载 ${host.load ? host.load['1'] : '-'}`)}
              ${_gaugeBox(host.mem ? host.mem.percent : 0, '内存使用率', `${fmtBytes(host.mem ? host.mem.used : 0)} / ${fmtBytes(host.mem ? host.mem.total : 0)}`)}
              ${_gaugeBox(host.disk && host.disk['/'] ? host.disk['/'].percent : 0, '根分区 /', `${fmtBytes(host.disk && host.disk['/'] ? host.disk['/'].used : 0)} / ${fmtBytes(host.disk && host.disk['/'] ? host.disk['/'].total : 0)}`)}
              ${_gaugeBox(host.disk && host.disk['/data'] ? host.disk['/data'].percent : 0, '数据分区 /data', `${fmtBytes(host.disk && host.disk['/data'] ? host.disk['/data'].used : 0)} / ${fmtBytes(host.disk && host.disk['/data'] ? host.disk['/data'].total : 0)}`)}
              ${_gaugeBox(host.swap ? host.swap.percent : 0, 'Swap', `${fmtBytes(host.swap ? host.swap.used : 0)} / ${fmtBytes(host.swap ? host.swap.total : 0)}`)}
            </div>
          </div>
        </div>`;

    const nodeTbl = k8.error ? `<div class="banner banner-err mb-0">${esc(k8.error)}</div>` : table([
      { title: '节点', render: n => `<b>${esc(n.name)}</b> ${n.roles.map(r => `<span class="tag-role">${esc(r)}</span>`).join(' ')}` },
      { title: '状态', render: n => n.ready ? badge('Ready', 'ok') : badge('NotReady', 'err') },
      { title: 'CPU 使用', render: n => `<div class="prog-cell">${progressHtml(n.cpu_pct)}<span>${n.cpu_pct}%</span></div>` },
      { title: '内存使用', render: n => `<div class="prog-cell">${progressHtml(n.mem_pct)}<span>${n.mem_pct}%</span></div>` },
    ], k8.nodes_detail || [], '暂无节点');

    const alertList = (al.list && al.list.length)
      ? al.list.map(a => `<div class="alert-item"><span class="sev sev-${sevKind(a.severity)}"></span>
          <div style="flex:1;min-width:0"><div class="a-name">${esc(a.alertname)}</div>
          <div class="a-meta">${esc(a.instance || '')}${a.summary ? ' · ' + esc(a.summary) : ''}</div></div>
          <span class="a-time">${esc(fmtTime(a.startsAt))}</span></div>`).join('')
      : `<div class="empty"><span class="empty-ico">✓</span>当前无活跃告警</div>`;

    const runs = (d.runs || []);
    const runTbl = table([
      { title: '流水线', render: r => `<b>${esc(r.pipeline_name)}</b> <span class="badge badge-${r.type === 'upgrade' ? 'purple' : 'info'}">${r.type === 'upgrade' ? '升级' : '部署'}</span>` },
      { title: '应用', render: r => `<span class="mono">${esc(r.namespace)}/${esc(r.app)}</span>` },
      { title: '状态', render: r => runBadge(r.status) },
      { title: '开始时间', render: r => `<span class="muted">${esc(fmtTime(r.started_at))}</span>` },
    ], runs, '暂无流水线运行记录');

    el.innerHTML = `${kpis}${hostCard}
      <div class="grid grid-2-1">
        <div class="card">
          <div class="card-head"><div class="card-title"><span class="bar"></span>Kubernetes 节点状态</div>
            <a class="btn btn-ghost btn-sm" href="#/paas/nodes">查看详情 →</a></div>
          <div class="card-body no-pad">${nodeTbl}</div>
        </div>
        <div class="card">
          <div class="card-head"><div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#f87171,#f59e0b)"></span>活跃告警</div>
            <a class="btn btn-ghost btn-sm" href="#/alerts">告警管理 →</a></div>
          <div class="card-body" style="max-height:260px;overflow-y:auto">${alertList}</div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div class="card-title"><span class="bar"></span>最近流水线运行</div>
          <a class="btn btn-ghost btn-sm" href="#/pipelines">流水线 →</a></div>
        <div class="card-body no-pad">${runTbl}</div>
      </div>`;
  }

  async function load() {
    let d;
    try { d = await api('/api/overview'); } catch (e) { if (seq === App.seq) el.innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render(d);
  }
  await load();
  setTimer(load, 20000, seq);
};

/* ---------------- 审计日志 ---------------- */
Views.audit = async function (el) {
  const seq = App.seq;
  el.innerHTML = `<div class="loading"><span class="spinner"></span>加载中...</div>`;
  async function load() {
    let rows;
    try { rows = await api('/api/audit?limit=120'); } catch (e) { el.innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    el.innerHTML = `<div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>平台操作审计</div><span class="card-hint">最近 ${rows.length} 条</span></div>
      <div class="card-body no-pad">${table([
        { title: '时间', render: r => `<span class="muted nowrap">${esc(r.ts)}</span>`, width: '150px' },
        { title: '用户', render: r => esc(r.user) },
        { title: '操作', render: r => `<b>${esc(r.action)}</b>` },
        { title: '对象', render: r => `<span class="mono">${esc(r.target)}</span>` },
        { title: '详情', render: r => `<span class="muted small">${esc(r.detail)}</span>` },
      ], rows, '暂无操作记录')}</div>
    </div>`;
  }
  await load();
  setTimer(load, 30000, seq);
};
