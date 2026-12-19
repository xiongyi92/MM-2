'use strict';
/* S 层：数据库管理、中间件管理 */

function miniStat(label, value, sub) {
  return `<div class="card" style="padding:12px 14px"><div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value" style="font-size:20px;margin-top:2px">${value}</div>
    <div class="kpi-sub">${sub || ''}</div></div>`;
}

/* ---------------- 数据库管理 ---------------- */
Views.saasDatabase = async function (el) {
  const seq = App.seq;
  el.innerHTML = `<div class="loading"><span class="spinner"></span>加载数据库状态...</div>`;

  async function openTables(db) {
    try {
      const rows = await api('/api/saas/database/tables?db=' + encodeURIComponent(db));
      openModal({
        title: `数据表 · ${db}`, width: '780px', hideOk: true, cancelText: '关闭',
        body: `<div class="card" style="box-shadow:none;border:none"><div class="card-body no-pad">${table([
          { title: '表名', render: r => `<b class="mono">${esc(r.name)}</b>` },
          { title: '行数（估算）', render: r => fmtNum(r.rows) },
          { title: '大小', render: r => r.size_mb.toFixed(2) + ' MB' },
          { title: '引擎', render: r => `<span class="chip">${esc(r.engine || '-')}</span>` },
          { title: '排序规则', render: r => `<span class="dim small">${esc(r.collation || '-')}</span>` },
        ], rows, '该库暂无表')}</div></div>`,
      });
    } catch (e) { toast(e.message, 'err'); }
  }

  function backupDb(db) {
    openModal({
      title: `备份数据库 · ${db}`, width: '480px', okText: '开始备份', busyText: '备份中...',
      body: `<div style="font-size:13px;line-height:1.8">使用 <span class="mono">mysqldump</span> 将数据库 <b>${esc(db)}</b> 导出到主机 <span class="mono">/data/backup/</span> 目录。<br><span class="muted small">导出过程使用 --single-transaction，不影响业务读写。</span></div>`,
      onOk: async () => {
        const r = await api('/api/saas/database/backup', { method: 'POST', body: { db } });
        toast(`备份完成：${r.name}（${fmtBytes(r.size)}，耗时 ${r.duration}s）`, 'ok');
        load();
      },
    });
  }

  function render(d, trend) {
    const s = d.status || {};
    const connPct = s.max_connections ? s.threads_connected / s.max_connections * 100 : 0;
    const dbs = d.databases || [];
    const backups = d.backups || [];

    const topCards = `<div class="grid grid-4">
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">MariaDB 实例</span>${s.active === 'active' ? badge('运行中', 'ok') : badge('异常', 'err')}</div>
        <div class="kpi-value" style="font-size:19px">${esc(s.version || '-')}</div>
        <div class="kpi-sub"><span>端口 <b>${s.port || 3306}</b></span><span>运行 <b>${fmtUptime(s.uptime)}</b></span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">连接数</span><span class="kpi-ico" style="background:rgba(34,211,238,.13);color:#22d3ee">⇄</span></div>
        <div class="kpi-value">${s.threads_connected ?? '-'}<small> / ${s.max_connections || '-'} 最大</small></div>
        <div class="kpi-sub" style="display:block">${progressHtml(connPct)}<span style="margin-top:4px;display:block">活跃线程 <b>${s.threads_running ?? '-'}</b> · 历史峰值 <b>${s.max_used_connections ?? '-'}</b></span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">查询性能</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">⚡</span></div>
        <div class="kpi-value">${s.qps ?? '-'}<small> QPS</small></div>
        <div class="kpi-sub"><span>慢查询 <b style="color:${s.slow_queries ? '#fbbf24' : '#4ade80'}">${s.slow_queries ?? 0}</b></span><span>表锁等待 <b>${s.table_locks_waited ?? 0}</b></span></div>
      </div>
      <div class="card kpi">
        <div class="kpi-top"><span class="kpi-label">存储与缓冲池</span><span class="kpi-ico" style="background:rgba(167,139,250,.15);color:#c4b5fd">⛁</span></div>
        <div class="kpi-value" style="font-size:21px">${fmtBytes(s.datadir_size)}</div>
        <div class="kpi-sub" style="display:block">${progressHtml(s.buffer_pool_used_pct)}<span style="margin-top:4px;display:block">InnoDB 缓冲池使用率 <b>${s.buffer_pool_used_pct ?? 0}%</b> · 打开表 <b>${s.open_tables ?? 0}</b></span></div>
      </div>
    </div>`;

    const trendHtml = `<div class="grid grid-2">
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>连接数趋势（近 60 分钟）</div><span class="card-hint">采样间隔 30s</span></div>
        <div class="card-body"><div id="ch-conn"></div></div></div>
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>QPS 趋势（近 60 分钟）</div><span class="card-hint">Queries 增量 / 秒</span></div>
        <div class="card-body"><div id="ch-qps"></div></div></div>
    </div>`;

    const dbTbl = `<div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>数据库列表</div><span class="card-hint">共 ${dbs.length} 个库</span></div>
      <div class="card-body no-pad">${table([
        { title: '数据库', render: r => `<b class="mono">${esc(r.name)}</b> ${r.system ? '<span class="badge badge-muted">系统库</span>' : '<span class="badge badge-info">业务库</span>'}` },
        { title: '表数量', render: r => r.tables },
        { title: '占用空间', render: r => `<div class="prog-cell" style="min-width:160px">${progressHtml(Math.min(100, r.size_mb / 20 * 100))}<span>${r.size_mb.toFixed(2)} MB</span></div>` },
        { title: '操作', cls: 'actions', render: r => `<button class="btn-link" data-dbop="tables" data-db="${esc(r.name)}">查看表</button>${r.system ? '' : `<button class="btn-link" data-dbop="backup" data-db="${esc(r.name)}">立即备份</button>`}` },
      ], dbs, '暂无数据库')}</div>
    </div>`;

    const backupTbl = `<div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>备份记录</div><span class="card-hint">存放于主机 /data/backup/ · 共 ${backups.length} 份</span></div>
      <div class="card-body no-pad">${table([
        { title: '备份文件', render: r => `<span class="mono">${esc(r.name)}</span>` },
        { title: '大小', render: r => fmtBytes(r.size) },
        { title: '备份时间', render: r => `<span class="muted">${esc(r.created_at)}</span>` },
      ], backups, '暂无备份，点击上方数据库行的「立即备份」创建')}</div>
    </div>`;

    el.innerHTML = topCards + trendHtml + dbTbl + backupTbl;

    const m = trend.metrics || {};
    lineChart($('#ch-conn'), { series: [{ name: '连接数', color: '#22d3ee', points: m.mariadb_conn || [] }], height: 170, unit: ' 个' });
    lineChart($('#ch-qps'), { series: [{ name: 'QPS', color: '#a78bfa', points: m.mariadb_qps || [] }], height: 170 });

    $$('[data-dbop]').forEach(b => b.onclick = () => {
      if (b.dataset.dbop === 'tables') openTables(b.dataset.db);
      else backupDb(b.dataset.db);
    });
  }

  async function load() {
    let d, trend;
    try {
      [d, trend] = await Promise.all([api('/api/saas/database'), api('/api/saas/trend?minutes=60')]);
    } catch (e) { if (seq === App.seq) el.innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render(d, trend);
  }
  await load();
  setTimer(load, 30000, seq);
};

/* ---------------- 中间件管理 ---------------- */
Views.saasMiddleware = async function (el) {
  const seq = App.seq;
  let tab = 'rabbitmq', data = null;

  el.innerHTML = `<div class="tabs" id="mw-tabs">
      <div class="tab active" data-tab="rabbitmq">RabbitMQ</div>
      <div class="tab" data-tab="memcached">Memcached</div>
      <div class="tab" data-tab="ovs">Open vSwitch</div>
      <div class="tab" data-tab="services">系统服务</div>
    </div>
    <div id="mw-body"><div class="loading"><span class="spinner"></span>加载中间件信息...</div></div>`;

  function renderRabbit() {
    const r = data.rabbitmq || {};
    if (r.error) return `<div class="banner banner-err">RabbitMQ 管理接口不可用：${esc(r.error)}</div>`;
    const ot = r.object_totals || {}, qt = r.queue_totals || {};
    const queues = r.queues || [], conns = r.connections || [];
    return `<div class="grid grid-4" style="margin-bottom:16px">
      ${miniStat('RabbitMQ 版本', esc(r.version || '-'), `Erlang ${esc(r.erlang || '')} · 运行 ${fmtUptime((r.uptime || 0) / 1000)}`)}
      ${miniStat('队列 / 消费者', `${ot.queues ?? 0}<small> 队列</small>`, `消费者 <b>${ot.consumers ?? 0}</b> · 通道 <b>${ot.channels ?? 0}</b>`)}
      ${miniStat('连接 / 交换机', `${ot.connections ?? 0}<small> 连接</small>`, `交换机 <b>${ot.exchanges ?? 0}</b>`)}
      ${miniStat('消息总数', `${qt.messages ?? 0}`, `就绪 <b>${qt.messages_ready ?? 0}</b> · 未确认 <b>${qt.messages_unacknowledged ?? 0}</b>`)}
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>队列</div>
        <button class="btn btn-primary btn-sm" id="btn-rmq-new">＋ 创建队列</button></div>
      <div class="card-body no-pad">${table([
        { title: '队列名称', render: q => `<b class="mono">${esc(q.name)}</b>` },
        { title: 'VHost', render: q => `<span class="chip">${esc(q.vhost)}</span>` },
        { title: '消息数', render: q => `<b>${q.messages}</b> <span class="dim small">就绪 ${q.messages_ready} / 未确认 ${q.messages_unacked}</span>` },
        { title: '消费者', render: q => q.consumers },
        { title: '状态', render: q => badge(q.state || '-', q.state === 'running' ? 'ok' : 'muted') },
        { title: '持久化', render: q => q.durable ? badge('持久化', 'cyan') : badge('临时', 'muted') },
        { title: '操作', cls: 'actions', render: q => `<button class="btn-link warn" data-rmq="purge" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">清空</button><button class="btn-link danger" data-rmq="delete" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">删除</button>` },
      ], queues, '暂无队列')}</div>
    </div>
    <div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>连接</div><span class="card-hint">${conns.length} 个活动连接</span></div>
      <div class="card-body no-pad">${table([
        { title: '连接', render: c => `<span class="mono small">${esc((c.name || '').slice(0, 42))}</span>` },
        { title: '用户', render: c => esc(c.user) },
        { title: 'VHost', render: c => `<span class="chip">${esc(c.vhost)}</span>` },
        { title: '状态', render: c => badge(c.state || '-', c.state === 'running' ? 'ok' : 'warn') },
        { title: '通道', render: c => c.channels },
        { title: '对端', render: c => `<span class="mono small">${esc(c.peer || '-')}</span>` },
        { title: '连接时间', render: c => `<span class="muted small nowrap">${esc(c.connected_at || '-')}</span>` },
      ], conns, '暂无连接')}</div>
    </div>`;
  }

  function renderMemcached() {
    const m = data.memcached || {};
    if (m.error) return `<div class="banner banner-err">Memcached 信息不可用：${esc(m.error)}</div>`;
    return `<div class="grid grid-4" style="margin-bottom:16px">
      ${miniStat('Memcached', m.active === 'active' ? badge('运行中', 'ok') : badge('异常', 'err'), `版本 ${esc(m.version || '-')} · 运行 ${fmtUptime(m.uptime)}`)}
      ${miniStat('缓存对象', `${m.curr_items ?? 0}<small> 项</small>`, `累计写入 <b>${fmtNum(m.total_items)}</b> · 驱逐 <b>${m.evictions ?? 0}</b>`)}
      ${miniStat('当前连接', `${m.curr_connections ?? 0}`, `累计连接 <b>${fmtNum(m.total_connections)}</b> · 线程 <b>${m.threads ?? 0}</b>`)}
      ${miniStat('命中率', `${m.hit_rate ?? 0}<small>%</small>`, `get <b>${fmtNum(m.cmd_get)}</b> · set <b>${fmtNum(m.cmd_set)}</b>`)}
    </div>
    <div class="grid grid-2">
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>内存使用</div><span class="card-hint">${fmtBytes(m.bytes)} / ${fmtBytes(m.limit_maxbytes)}</span></div>
        <div class="card-body">${progressHtml(m.usage_pct)}<div class="kpi-sub" style="margin-top:8px">使用率 <b>${m.usage_pct ?? 0}%</b> · 命中 <b>${fmtNum(m.get_hits)}</b> 次 · 未命中 <b>${fmtNum(m.get_misses)}</b> 次</div></div></div>
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>操作</div></div>
        <div class="card-body"><div class="flex flex-wrap" style="gap:10px">
          <button class="btn btn-danger btn-sm" id="btn-mc-flush">清空全部缓存</button>
          <span class="muted small">flush_all 会立即使所有缓存失效，请确认业务可接受。</span>
        </div></div></div>
    </div>`;
  }

  function renderOvs() {
    const o = data.ovs || {};
    if (o.error) return `<div class="banner banner-err">OVS 信息不可用：${esc(o.error)}</div>`;
    const bridges = o.bridges || [];
    return `<div class="card" style="margin-bottom:16px"><div class="card-head"><div class="card-title"><span class="bar"></span>Open vSwitch 网桥</div><span class="card-hint">${esc(o.version || '')} · ${bridges.length} 个网桥</span></div>
      <div class="card-body"><div class="grid grid-2" style="margin-bottom:0">
        ${bridges.map(b => `<div class="card" style="box-shadow:none"><div class="card-body">
          <div class="flex" style="justify-content:space-between"><b>${esc(b.name)}</b>${badge(b.flows + ' 条流表', 'info')}</div>
          <div class="sec-title">端口（${b.ports.length}）</div>
          <div>${b.ports.map(p => `<span class="chip mono">${esc(p)}</span>`).join('') || '<span class="dim">无</span>'}</div>
        </div></div>`).join('') || '<div class="empty">未发现网桥</div>'}
      </div></div></div>`;
  }

  function renderServices() {
    const svcs = data.services || [];
    if (data.services_error) return `<div class="banner banner-err">服务信息不可用：${esc(data.services_error)}</div>`;
    return `<div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>主机系统服务</div>
        <span class="card-hint">${svcs.filter(s => s.state === 'active').length} / ${svcs.length} 运行中</span></div>
      <div class="card-body no-pad">${table([
        { title: '服务', render: s => `<b class="mono">${esc(s.name)}</b>` },
        { title: '说明', render: s => `<span class="small muted">${esc(s.desc || '')}</span>` },
        { title: '状态', render: s => s.state === 'active' ? badge('active', 'ok') : badge(s.active || 'inactive', 'err') },
        { title: 'PID', render: s => `<span class="mono small">${s.pid || '-'}</span>` },
        { title: '启动时间', render: s => `<span class="small muted nowrap">${esc((s.since || '').slice(0, 19))}</span>` },
        { title: '操作', cls: 'actions', render: s => `<button class="btn-link warn" data-svc="${esc(s.name)}" data-svcd="${esc(s.desc || '')}">重启</button>` },
      ], svcs, '暂无服务信息')}</div></div>`;
  }

  function render() {
    const body = $('#mw-body');
    if (!body || !data) return;
    if (tab === 'rabbitmq') body.innerHTML = renderRabbit();
    else if (tab === 'memcached') body.innerHTML = renderMemcached();
    else if (tab === 'ovs') body.innerHTML = renderOvs();
    else body.innerHTML = renderServices();
    bind();
  }

  function bind() {
    const nr = $('#btn-rmq-new');
    if (nr) nr.onclick = () => openModal({
      title: '创建 RabbitMQ 队列', width: '460px', okText: '创建',
      body: `<label class="field"><span>队列名称</span><input id="q-name" type="text" placeholder="如 task.queue"></label>
        <label class="field"><span>VHost</span><input id="q-vhost" type="text" value="/"></label>
        <label class="field"><span><input id="q-durable" type="checkbox" checked style="width:auto;height:auto"> 持久化（durable）</span></label>`,
      onOk: async () => {
        const name = $('#q-name').value.trim();
        if (!name) throw new Error('请输入队列名称');
        await api('/api/saas/rabbitmq/queues', { method: 'POST', body: { name, vhost: $('#q-vhost').value.trim() || '/', durable: $('#q-durable').checked } });
        toast(`队列 ${name} 已创建`, 'ok');
        load();
      },
    });
    $$('[data-rmq]').forEach(b => b.onclick = () => {
      const { rmq, vhost, name } = b.dataset;
      const base = `/api/saas/rabbitmq/queues/${encodeURIComponent(vhost)}/${encodeURIComponent(name)}`;
      if (rmq === 'purge') {
        confirmDialog('清空队列', `确认清空队列 <b>${esc(name)}</b> 中的所有消息？`, async () => {
          await api(base + '/purge', { method: 'POST', body: {} });
          toast(`已清空队列 ${name}`, 'ok'); load();
        }, { okText: '确认清空' });
      } else {
        confirmDialog('删除队列', `确认删除队列 <b>${esc(name)}</b>？`, async () => {
          await api(base, { method: 'DELETE' });
          toast(`已删除队列 ${name}`, 'ok'); load();
        }, { okText: '确认删除' });
      }
    });
    const mf = $('#btn-mc-flush');
    if (mf) mf.onclick = () => confirmDialog('清空 Memcached', '确认执行 <b>flush_all</b>？所有缓存数据将立即失效，业务可能出现短暂回源压力。', async () => {
      await api('/api/saas/memcached/flush', { method: 'POST', body: {} });
      toast('Memcached 已清空', 'ok'); load();
    }, { okText: '确认清空' });
    $$('[data-svc]').forEach(b => b.onclick = () => {
      const name = b.dataset.svc;
      confirmDialog('重启系统服务', `确认重启服务 <b class="mono">${esc(name)}</b>（${esc(b.dataset.svcd)}）？<br><span class="muted small">重启期间该服务短暂不可用，OpenStack / 监控相关服务可能受影响。</span>`, async () => {
        const r = await api('/api/saas/services/restart', { method: 'POST', body: { name } });
        toast(r.active === 'active' ? `${name} 重启成功（耗时 ${r.duration}s）` : `${name} 重启后状态：${r.active}`, r.active === 'active' ? 'ok' : 'warn');
        load();
      }, { okText: '确认重启' });
    });
  }

  async function load() {
    try { data = await api('/api/saas/middleware'); }
    catch (e) { if (seq === App.seq) $('#mw-body').innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render();
  }

  $('#mw-tabs').addEventListener('click', e => {
    const t = e.target.closest('.tab');
    if (!t) return;
    $$('#mw-tabs .tab').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    tab = t.dataset.tab;
    render();
  });

  await load();
  setTimer(load, 20000, seq);
};
