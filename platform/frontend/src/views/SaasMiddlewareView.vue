<script setup>
import { computed, reactive, ref } from 'vue';
import { api, toast } from '../api';
import { useAutoRefresh } from '../composables/useAutoRefresh';
import { esc, fmtBytes, fmtNum, fmtUptime, badge, progressHtml } from '../utils';
import DataTable from '../components/DataTable.vue';
import Modal from '../components/Modal.vue';
import ConfirmModal from '../components/ConfirmModal.vue';
import MiniStat from '../components/MiniStat.vue';
import Badge from '../components/Badge.vue';
import ProgressBar from '../components/ProgressBar.vue';

const tabs = [
  { key: 'rabbitmq', label: 'RabbitMQ' },
  { key: 'memcached', label: 'Memcached' },
  { key: 'ovs', label: 'Open vSwitch' },
  { key: 'services', label: '系统服务' },
];

const tab = ref('rabbitmq');
const data = ref(null);
const loading = ref(true);
const error = ref('');

async function load() {
  try {
    data.value = await api('/api/saas/middleware');
    error.value = '';
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
  }
}
useAutoRefresh(load, 20000);

const rmq = computed(() => (data.value && data.value.rabbitmq) || {});
const mc = computed(() => (data.value && data.value.memcached) || {});
const ovs = computed(() => (data.value && data.value.ovs) || {});
const svcs = computed(() => (data.value && data.value.services) || []);

/* ---------- RabbitMQ ---------- */
const queueCols = [
  { title: '队列名称', html: q => `<b class="mono">${esc(q.name)}</b>` },
  { title: 'VHost', html: q => `<span class="chip">${esc(q.vhost)}</span>` },
  { title: '消息数', html: q => `<b>${q.messages}</b> <span class="dim small">就绪 ${q.messages_ready} / 未确认 ${q.messages_unacked}</span>` },
  { title: '消费者', html: q => q.consumers },
  { title: '状态', html: q => badge(q.state || '-', q.state === 'running' ? 'ok' : 'muted') },
  { title: '持久化', html: q => (q.durable ? badge('持久化', 'cyan') : badge('临时', 'muted')) },
  {
    title: '操作', cls: 'actions',
    html: q => `<button class="btn-link warn" data-rmq="purge" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">清空</button><button class="btn-link danger" data-rmq="delete" data-vhost="${esc(q.vhost)}" data-name="${esc(q.name)}">删除</button>`,
  },
];
const connCols = [
  { title: '连接', html: c => `<span class="mono small">${esc(String(c.name || '').slice(0, 42))}</span>` },
  { title: '用户', html: c => esc(c.user) },
  { title: 'VHost', html: c => `<span class="chip">${esc(c.vhost)}</span>` },
  { title: '状态', html: c => badge(c.state || '-', c.state === 'running' ? 'ok' : 'warn') },
  { title: '通道', html: c => c.channels },
  { title: '对端', html: c => `<span class="mono small">${esc(c.peer || '-')}</span>` },
  { title: '连接时间', html: c => `<span class="muted small nowrap">${esc(c.connected_at || '-')}</span>` },
];

/* ---------- 系统服务 ---------- */
const svcCols = [
  { title: '服务', html: s => `<b class="mono">${esc(s.name)}</b>` },
  { title: '说明', html: s => `<span class="small muted">${esc(s.desc || '')}</span>` },
  { title: '状态', html: s => (s.state === 'active' ? badge('active', 'ok') : badge(s.active || 'inactive', 'err')) },
  { title: 'PID', html: s => `<span class="mono small">${s.pid || '-'}</span>` },
  { title: '启动时间', html: s => `<span class="small muted nowrap">${esc((s.since || '').slice(0, 19))}</span>` },
  { title: '操作', cls: 'actions', html: s => `<button class="btn-link warn" data-svc="${esc(s.name)}" data-svcd="${esc(s.desc || '')}">重启</button>` },
];

/* ---------- 弹窗 ---------- */
const showQueue = ref(false);
const queueForm = reactive({ name: '', vhost: '/', durable: true });

function openQueue() {
  Object.assign(queueForm, { name: '', vhost: '/', durable: true });
  showQueue.value = true;
}
async function submitQueue() {
  const name = queueForm.name.trim();
  if (!name) throw new Error('请输入队列名称');
  await api('/api/saas/rabbitmq/queues', { method: 'POST', body: { name, vhost: queueForm.vhost.trim() || '/', durable: queueForm.durable } });
  toast(`队列 ${name} 已创建`, 'ok');
  load();
}

const showConfirm = ref(false);
const confirmState = reactive({ title: '', message: '', okText: '确认', action: null });

function openConfirm(title, message, okText, action) {
  Object.assign(confirmState, { title, message, okText, action });
  showConfirm.value = true;
}

function onBodyClick(e) {
  const qbtn = e.target.closest('[data-rmq]');
  if (qbtn) {
    const { rmq: op, vhost, name } = qbtn.dataset;
    const base = `/api/saas/rabbitmq/queues/${encodeURIComponent(vhost)}/${encodeURIComponent(name)}`;
    if (op === 'purge') {
      openConfirm('清空队列', `确认清空队列 <b>${esc(name)}</b> 中的所有消息？`, '确认清空', async () => {
        await api(base + '/purge', { method: 'POST', body: {} });
        toast(`已清空队列 ${name}`, 'ok');
        load();
      });
    } else {
      openConfirm('删除队列', `确认删除队列 <b>${esc(name)}</b>？`, '确认删除', async () => {
        await api(base, { method: 'DELETE' });
        toast(`已删除队列 ${name}`, 'ok');
        load();
      });
    }
    return;
  }
  const sbtn = e.target.closest('[data-svc]');
  if (sbtn) {
    const name = sbtn.dataset.svc;
    openConfirm('重启系统服务', `确认重启服务 <b class="mono">${esc(name)}</b>（${esc(sbtn.dataset.svcd)}）？<br><span class="muted small">重启期间该服务短暂不可用，OpenStack / 监控相关服务可能受影响。</span>`, '确认重启', async () => {
      const r = await api('/api/saas/services/restart', { method: 'POST', body: { name } });
      toast(r.active === 'active' ? `${name} 重启成功（耗时 ${r.duration}s）` : `${name} 重启后状态：${r.active}`, r.active === 'active' ? 'ok' : 'warn');
      load();
    });
  }
}

function flushMemcached() {
  openConfirm('清空 Memcached', '确认执行 <b>flush_all</b>？所有缓存数据将立即失效，业务可能出现短暂回源压力。', '确认清空', async () => {
    await api('/api/saas/memcached/flush', { method: 'POST', body: {} });
    toast('Memcached 已清空', 'ok');
    load();
  });
}
</script>

<template>
  <div class="tabs">
    <div v-for="t in tabs" :key="t.key" class="tab" :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</div>
  </div>

  <div v-if="loading" class="loading"><span class="spinner"></span>加载中间件信息...</div>
  <div v-else-if="error" class="banner banner-err">加载失败：{{ error }}</div>
  <template v-else-if="data">
    <!-- RabbitMQ -->
    <template v-if="tab === 'rabbitmq'">
      <div v-if="rmq.error" class="banner banner-err">RabbitMQ 管理接口不可用：{{ rmq.error }}</div>
      <template v-else>
        <div class="grid grid-4" style="margin-bottom:16px">
          <MiniStat label="RabbitMQ 版本">
            <template #value>{{ rmq.version || '-' }}</template>
            <template #sub>Erlang {{ rmq.erlang || '' }} · 运行 {{ fmtUptime((rmq.uptime || 0) / 1000) }}</template>
          </MiniStat>
          <MiniStat label="队列 / 消费者">
            <template #value>{{ (rmq.object_totals || {}).queues ?? 0 }}<small> 队列</small></template>
            <template #sub>消费者 <b>{{ (rmq.object_totals || {}).consumers ?? 0 }}</b> · 通道 <b>{{ (rmq.object_totals || {}).channels ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="连接 / 交换机">
            <template #value>{{ (rmq.object_totals || {}).connections ?? 0 }}<small> 连接</small></template>
            <template #sub>交换机 <b>{{ (rmq.object_totals || {}).exchanges ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="消息总数">
            <template #value>{{ (rmq.queue_totals || {}).messages ?? 0 }}</template>
            <template #sub>就绪 <b>{{ (rmq.queue_totals || {}).messages_ready ?? 0 }}</b> · 未确认 <b>{{ (rmq.queue_totals || {}).messages_unacknowledged ?? 0 }}</b></template>
          </MiniStat>
        </div>

        <div class="card" style="margin-bottom:16px">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>队列</div>
            <button class="btn btn-primary btn-sm" @click="openQueue">＋ 创建队列</button>
          </div>
          <div class="card-body no-pad" @click="onBodyClick">
            <DataTable :columns="queueCols" :rows="rmq.queues || []" empty="暂无队列" />
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="bar"></span>连接</div>
            <span class="card-hint">{{ (rmq.connections || []).length }} 个活动连接</span>
          </div>
          <div class="card-body no-pad">
            <DataTable :columns="connCols" :rows="rmq.connections || []" empty="暂无连接" />
          </div>
        </div>
      </template>
    </template>

    <!-- Memcached -->
    <template v-else-if="tab === 'memcached'">
      <div v-if="mc.error" class="banner banner-err">Memcached 信息不可用：{{ mc.error }}</div>
      <template v-else>
        <div class="grid grid-4" style="margin-bottom:16px">
          <MiniStat label="Memcached">
            <template #value><Badge :text="mc.active === 'active' ? '运行中' : '异常'" :kind="mc.active === 'active' ? 'ok' : 'err'" /></template>
            <template #sub>版本 {{ mc.version || '-' }} · 运行 {{ fmtUptime(mc.uptime) }}</template>
          </MiniStat>
          <MiniStat label="缓存对象">
            <template #value>{{ mc.curr_items ?? 0 }}<small> 项</small></template>
            <template #sub>累计写入 <b>{{ fmtNum(mc.total_items) }}</b> · 驱逐 <b>{{ mc.evictions ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="当前连接">
            <template #value>{{ mc.curr_connections ?? 0 }}</template>
            <template #sub>累计连接 <b>{{ fmtNum(mc.total_connections) }}</b> · 线程 <b>{{ mc.threads ?? 0 }}</b></template>
          </MiniStat>
          <MiniStat label="命中率">
            <template #value>{{ mc.hit_rate ?? 0 }}<small>%</small></template>
            <template #sub>get <b>{{ fmtNum(mc.cmd_get) }}</b> · set <b>{{ fmtNum(mc.cmd_set) }}</b></template>
          </MiniStat>
        </div>
        <div class="grid grid-2">
          <div class="card">
            <div class="card-head">
              <div class="card-title"><span class="bar"></span>内存使用</div>
              <span class="card-hint">{{ fmtBytes(mc.bytes) }} / {{ fmtBytes(mc.limit_maxbytes) }}</span>
            </div>
            <div class="card-body">
              <ProgressBar :value="mc.usage_pct" />
              <div class="kpi-sub" style="margin-top:8px">
                使用率 <b>{{ mc.usage_pct ?? 0 }}%</b> · 命中 <b>{{ fmtNum(mc.get_hits) }}</b> 次 · 未命中 <b>{{ fmtNum(mc.get_misses) }}</b> 次
              </div>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><div class="card-title"><span class="bar"></span>操作</div></div>
            <div class="card-body">
              <div class="flex flex-wrap" style="gap:10px">
                <button class="btn btn-danger btn-sm" @click="flushMemcached">清空全部缓存</button>
                <span class="muted small">flush_all 会立即使所有缓存失效，请确认业务可接受。</span>
              </div>
            </div>
          </div>
        </div>
      </template>
    </template>

    <!-- Open vSwitch -->
    <template v-else-if="tab === 'ovs'">
      <div v-if="ovs.error" class="banner banner-err">OVS 信息不可用：{{ ovs.error }}</div>
      <div v-else class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>Open vSwitch 网桥</div>
          <span class="card-hint">{{ ovs.version || '' }} · {{ (ovs.bridges || []).length }} 个网桥</span>
        </div>
        <div class="card-body">
          <div class="grid grid-2" style="margin-bottom:0">
            <div class="card" style="box-shadow:none" v-for="b in (ovs.bridges || [])" :key="b.name">
              <div class="card-body">
                <div class="flex" style="justify-content:space-between"><b>{{ b.name }}</b><Badge :text="b.flows + ' 条流表'" kind="info" /></div>
                <div class="sec-title">端口（{{ b.ports.length }}）</div>
                <div>
                  <span class="chip mono" v-for="p in b.ports" :key="p">{{ p }}</span>
                  <span v-if="!b.ports.length" class="dim">无</span>
                </div>
              </div>
            </div>
            <div v-if="!(ovs.bridges || []).length" class="empty">未发现网桥</div>
          </div>
        </div>
      </div>
    </template>

    <!-- 系统服务 -->
    <template v-else>
      <div v-if="data.services_error" class="banner banner-err">服务信息不可用：{{ data.services_error }}</div>
      <div v-else class="card">
        <div class="card-head">
          <div class="card-title"><span class="bar"></span>主机系统服务</div>
          <span class="card-hint">{{ svcs.filter(s => s.state === 'active').length }} / {{ svcs.length }} 运行中</span>
        </div>
        <div class="card-body no-pad" @click="onBodyClick">
          <DataTable :columns="svcCols" :rows="svcs" empty="暂无服务信息" />
        </div>
      </div>
    </template>
  </template>

  <Modal v-model="showQueue" title="创建 RabbitMQ 队列" width="460px" ok-text="创建" :action="submitQueue">
    <label class="field"><span>队列名称</span><input v-model="queueForm.name" type="text" placeholder="如 task.queue"></label>
    <label class="field"><span>VHost</span><input v-model="queueForm.vhost" type="text"></label>
    <label class="field">
      <span><input v-model="queueForm.durable" type="checkbox" style="width:auto;height:auto"> 持久化（durable）</span>
    </label>
  </Modal>

  <ConfirmModal v-model="showConfirm" :title="confirmState.title" :message="confirmState.message" :ok-text="confirmState.okText" :action="confirmState.action" />
</template>
