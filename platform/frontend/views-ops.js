'use strict';
/* 性能监控 + 告警管理 */

Views.monitor = async function (el) {
  const seq = App.seq;
  let range = '1h';

  const chartCard = (id, title, hint) => `<div class="card">
    <div class="card-head"><div class="card-title"><span class="bar"></span>${title}</div><span class="card-hint">${hint || ''}</span></div>
    <div class="card-body"><div id="${id}"></div></div></div>`;

  el.innerHTML = `<div class="toolbar">
      <label>时间范围</label>
      <select id="mon-range"><option value="1h">最近 1 小时</option><option value="6h">最近 6 小时</option><option value="24h">最近 24 小时</option></select>
      <span class="spacer"></span><span class="card-hint" id="mon-sum"></span>
    </div>
    <div class="grid grid-2">
      ${chartCard('mc-cpu', 'CPU 使用率', 'node_exporter')}
      ${chartCard('mc-mem', '内存使用率', 'MemAvailable / MemTotal')}
      ${chartCard('mc-disk', '根分区 / 磁盘使用率', 'filesystem avail / size')}
      ${chartCard('mc-load', '系统负载 load1', '1 分钟平均负载')}
      ${chartCard('mc-net', '网络吞吐', 'rx / tx · Mbps')}
      ${chartCard('mc-swap', 'Swap 使用率', 'SwapFree / SwapTotal')}
    </div>
    <div class="grid grid-2">
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>Prometheus 抓取目标</div><span class="card-hint" id="tg-sum"></span></div>
        <div class="card-body no-pad" id="tg-body"><div class="loading">加载中...</div></div></div>
      <div class="card"><div class="card-head"><div class="card-title"><span class="bar"></span>告警规则</div><span class="card-hint" id="rl-sum"></span></div>
        <div class="card-body no-pad" id="rl-body"><div class="loading">加载中...</div></div></div>
    </div>`;

  async function loadTrend() {
    let d;
    try { d = await api('/api/monitor/trend?range=' + range); }
    catch (e) { if (seq === App.seq) toast('监控趋势加载失败：' + e.message, 'err'); return; }
    if (seq !== App.seq) return;
    const s = d.series || {};
    lineChart($('#mc-cpu'), { series: [{ name: 'CPU %', color: '#22d3ee', points: s.cpu || [] }], pct: true, height: 180 });
    lineChart($('#mc-mem'), { series: [{ name: '内存 %', color: '#3b82f6', points: s.mem || [] }], pct: true, height: 180 });
    lineChart($('#mc-disk'), { series: [{ name: '磁盘 %', color: '#a78bfa', points: s.disk || [] }], pct: true, height: 180 });
    lineChart($('#mc-load'), { series: [{ name: 'load1', color: '#fbbf24', points: s.load1 || [] }], height: 180 });
    lineChart($('#mc-net'), { series: [
      { name: '接收', color: '#34d399', points: s.net_rx || [] },
      { name: '发送', color: '#f472b6', points: s.net_tx || [] },
    ], height: 180, unit: ' Mbps' });
    lineChart($('#mc-swap'), { series: [{ name: 'Swap %', color: '#f87171', points: s.swap || [] }], pct: true, height: 180 });
    const cnt = Object.values(s).filter(a => a && a.length).length;
    $('#mon-sum').textContent = `${Object.keys(s).length} 个指标中 ${cnt} 个有数据 · step ${d.step}`;
  }

  async function loadStatic() {
    let targets, rules;
    try { [targets, rules] = await Promise.all([api('/api/monitor/targets'), api('/api/monitor/rules')]); }
    catch (e) { if (seq === App.seq) { $('#tg-body').innerHTML = errBanner(e.message); $('#rl-body').innerHTML = errBanner(e.message); } return; }
    if (seq !== App.seq) return;
    const up = targets.filter(t => t.health === 'up').length;
    $('#tg-sum').textContent = `${up} / ${targets.length} UP`;
    $('#tg-body').innerHTML = table([
      { title: 'Job', render: t => `<b class="small">${esc(t.job)}</b>` },
      { title: '目标', render: t => `<span class="mono small">${esc(t.instance)}</span>` },
      { title: '状态', render: t => t.health === 'up' ? badge('UP', 'ok') : badge(t.health || 'down', 'err') },
      { title: '最近抓取', render: t => `<span class="small muted nowrap">${esc(fmtTime(t.lastScrape))}</span>` },
    ], targets, '暂无抓取目标');
    $('#rl-sum').textContent = `${rules.length} 条规则 · 告警中 ${rules.filter(r => r.state === 'firing').length}`;
    $('#rl-body').innerHTML = table([
      { title: '规则名称', render: r => `<b class="small">${esc(r.name)}</b><div class="dim small">${esc(r.group)}</div>` },
      { title: '级别', render: r => badge(r.severity || '-', r.severity === 'critical' ? 'err' : (r.severity === 'warning' ? 'warn' : 'info')) },
      { title: '状态', render: r => badge(r.state, r.state === 'firing' ? 'err' : (r.state === 'pending' ? 'warn' : 'muted')) },
      { title: '持续', render: r => `<span class="small muted">${esc(r.duration)}s</span>` },
    ], rules, '暂无告警规则');
  }

  $('#mon-range').onchange = e => { range = e.target.value; loadTrend(); };
  await Promise.all([loadTrend(), loadStatic()]);
  setTimer(() => { loadTrend(); loadStatic(); }, 30000, seq);
};

/* ---------------- 告警管理 ---------------- */
Views.alerts = async function (el) {
  const seq = App.seq;
  el.innerHTML = `<div class="loading"><span class="spinner"></span>加载告警信息...</div>`;

  function silenceDialog(alert) {
    openModal({
      title: `静默告警 · ${alert.alertname}`, width: '480px', okText: '创建静默',
      body: `<div class="kv" style="margin-bottom:12px"><dt>告警名称</dt><dd class="mono">${esc(alert.alertname)}</dd><dt>实例</dt><dd class="mono">${esc(alert.instance || '-')}</dd><dt>摘要</dt><dd>${esc(alert.summary || '-')}</dd></div>
        <label class="field"><span>静默时长</span><select id="sil-dur"><option value="3600">1 小时</option><option value="14400">4 小时</option><option value="86400" selected>24 小时</option><option value="604800">7 天</option></select></label>
        <label class="field"><span>备注</span><input id="sil-comment" type="text" placeholder="如：计划内维护"></label>`,
      onOk: async () => {
        const duration = parseInt($('#sil-dur').value, 10);
        const comment = $('#sil-comment').value.trim() || 'CloudOps 平台静默';
        await api('/api/alerts/silences', { method: 'POST', body: { alertname: alert.alertname, instance: alert.instance || '', duration, comment } });
        toast(`已创建静默规则（${duration / 3600} 小时）`, 'ok');
        load();
      },
    });
  }

  function render(d) {
    const alerts = d.alerts || [], silences = d.silences || [], rules = d.rules || [], history = d.history || [];
    const active = alerts.filter(a => a.state === 'active' && !a.silenced);
    const silencedCnt = alerts.filter(a => a.silenced).length;

    const top = `<div class="grid grid-3">
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">活跃告警</span><span class="kpi-ico" style="background:rgba(239,68,68,.15);color:#f87171">⚠</span></div>
        <div class="kpi-value" style="color:${active.length ? '#f87171' : '#4ade80'}">${active.length}<small> 条</small></div>
        <div class="kpi-sub"><span>已静默 <b>${silencedCnt}</b></span><span>全部 <b>${alerts.length}</b></span></div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">静默规则</span><span class="kpi-ico" style="background:rgba(34,211,238,.13);color:#22d3ee">◌</span></div>
        <div class="kpi-value">${silences.filter(s => s.state === 'active').length}<small> 条生效</small></div>
        <div class="kpi-sub"><span>历史记录 <b>${history.length}</b> 条</span></div></div>
      <div class="card kpi"><div class="kpi-top"><span class="kpi-label">告警规则</span><span class="kpi-ico" style="background:rgba(59,130,246,.16);color:#60a5fa">≡</span></div>
        <div class="kpi-value">${rules.length}<small> 条</small></div>
        <div class="kpi-sub"><span>firing <b>${rules.filter(r => r.state === 'firing').length}</b></span><span>pending <b>${rules.filter(r => r.state === 'pending').length}</b></span></div></div>
    </div>`;

    const alertTbl = `<div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar" style="background:linear-gradient(180deg,#f87171,#f59e0b)"></span>活跃告警</div>
        <span class="card-hint">来自 Alertmanager · 自动刷新</span></div>
      <div class="card-body no-pad">${table([
        { title: '级别', render: a => badge(a.severity || 'info', a.severity === 'critical' ? 'err' : (a.severity === 'warning' ? 'warn' : 'info')) },
        { title: '告警名称', render: a => `<b>${esc(a.alertname)}</b>` },
        { title: '实例', render: a => `<span class="mono small">${esc(a.instance || '-')}</span>` },
        { title: '摘要', render: a => `<span class="small muted">${esc(a.summary || '')}</span>` },
        { title: '开始时间', render: a => `<span class="small muted nowrap">${esc(fmtTime(a.startsAt))}</span>` },
        { title: '状态', render: a => a.silenced ? badge('已静默', 'cyan') : (a.inhibited ? badge('已抑制', 'muted') : badge('Firing', 'err')) },
        { title: '操作', cls: 'actions', render: a => `<button class="btn-link warn" data-sil="${esc(a.fingerprint)}">静默</button>` },
      ], alerts, '当前没有活跃告警 🎉')}</div>
    </div>`;

    const silTbl = `<div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>静默规则</div><span class="card-hint">${silences.length} 条</span></div>
      <div class="card-body no-pad">${table([
        { title: '匹配条件', render: s => s.matchers.map(m => `<span class="chip mono">${esc(m)}</span>`).join(' ') || '-' },
        { title: '状态', render: s => badge(s.state, s.state === 'active' ? 'ok' : (s.state === 'pending' ? 'warn' : 'muted')) },
        { title: '开始时间', render: s => `<span class="small muted nowrap">${esc(s.startsAt)}</span>` },
        { title: '结束时间', render: s => `<span class="small muted nowrap">${esc(s.endsAt)}</span>` },
        { title: '创建人 / 备注', render: s => `<span class="small">${esc(s.createdBy || '')}</span><div class="dim small">${esc(s.comment || '')}</div>` },
        { title: '操作', cls: 'actions', render: s => `<button class="btn-link danger" data-delsil="${esc(s.id)}">删除</button>` },
      ], silences, '暂无静默规则')}</div>
    </div>`;

    const histTbl = `<div class="card" style="margin-bottom:16px">
      <div class="card-head"><div class="card-title"><span class="bar"></span>告警历史</div><span class="card-hint">平台采样记录，保留最近 ${history.length} 条</span></div>
      <div class="card-body no-pad">${table([
        { title: '告警名称', render: h => `<b class="small">${esc(h.alertname)}</b>` },
        { title: '级别', render: h => badge(h.severity || '-', h.severity === 'critical' ? 'err' : (h.severity === 'warning' ? 'warn' : 'info')) },
        { title: '实例', render: h => `<span class="mono small">${esc(h.instance || '-')}</span>` },
        { title: '开始', render: h => `<span class="small muted nowrap">${esc(h.starts_at || '-')}</span>` },
        { title: '最后出现', render: h => `<span class="small muted nowrap">${esc(h.last_seen || '-')}</span>` },
        { title: '恢复时间', render: h => `<span class="small muted nowrap">${esc(h.ends_at || '-')}</span>` },
        { title: '状态', render: h => h.status === 'firing' ? badge('触发中', 'err') : badge('已恢复', 'ok') },
      ], history, '暂无告警历史')}</div>
    </div>`;

    const ruleTbl = `<div class="card">
      <div class="card-head"><div class="card-title"><span class="bar"></span>告警规则（Prometheus）</div><span class="card-hint">${rules.length} 条</span></div>
      <div class="card-body no-pad">${table([
        { title: '规则名称', render: r => `<b class="small">${esc(r.name)}</b><div class="dim small">${esc(r.group)}</div>` },
        { title: '级别', render: r => badge(r.severity || '-', r.severity === 'critical' ? 'err' : (r.severity === 'warning' ? 'warn' : 'info')) },
        { title: '状态', render: r => badge(r.state, r.state === 'firing' ? 'err' : (r.state === 'pending' ? 'warn' : 'muted')) },
        { title: '持续', render: r => `<span class="small muted">${esc(r.duration)}s</span>` },
        { title: '摘要', render: r => `<span class="small muted">${esc(r.summary || '')}</span>` },
      ], rules, '暂无告警规则')}</div>
    </div>`;

    el.innerHTML = top + alertTbl + silTbl + histTbl + ruleTbl;

    $$('[data-sil]').forEach(b => b.onclick = () => {
      const a = alerts.find(x => x.fingerprint === b.dataset.sil);
      if (a) silenceDialog(a);
    });
    $$('[data-delsil]').forEach(b => b.onclick = () => {
      confirmDialog('删除静默规则', `确认删除静默规则 <span class="mono">${esc(b.dataset.delsil.slice(0, 8))}…</span>？`, async () => {
        await api('/api/alerts/silences/' + encodeURIComponent(b.dataset.delsil), { method: 'DELETE' });
        toast('静默规则已删除', 'ok');
        load();
      }, { okText: '确认删除' });
    });
  }

  async function load() {
    let d;
    try { d = await api('/api/alerts'); }
    catch (e) { if (seq === App.seq) el.innerHTML = errBanner(e.message); return; }
    if (seq !== App.seq) return;
    render(d);
  }
  await load();
  setTimer(load, 20000, seq);
};
