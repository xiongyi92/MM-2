# -*- coding: utf-8 -*-
"""Verify the monitoring stack on the OpenStack host (run on the host itself)."""
import json
import urllib.parse
import urllib.request

PROM = 'http://127.0.0.1:9090'
AM = 'http://127.0.0.1:9093'


def get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


print('=== Prometheus 规则 ===')
rules = get(PROM + '/api/v1/rules')['data']['groups']
for g in rules:
    print('  group=%-10s rules=%d health=%s' % (g['name'], len(g['rules']), sorted({r['health'] for r in g['rules']})))
    for r in g['rules']:
        print('     -', r['name'], '| state=', r.get('state'), '| for=', r.get('duration'))

print('\n=== 关键指标查询 ===')
queries = [
    ('openstack_nova_up', 'Nova up'),
    ('openstack_neutron_up', 'Neutron up'),
    ('openstack_glance_up', 'Glance up'),
    ('openstack_identity_up', 'Keystone up'),
    ('openstack_placement_up', 'Placement up'),
    ('openstack_nova_total_vms', '实例总数'),
    ('count(openstack_nova_server_status{status="ACTIVE"})', 'ACTIVE 实例数'),
    ('count(openstack_nova_agent_state == 1)', 'Nova agent 正常数'),
    ('count(openstack_neutron_agent_state == 1)', 'Neutron agent 正常数'),
    ('openstack_glance_images', '镜像数'),
    ('sum(openstack_glance_image_bytes)', '镜像总字节'),
    ('openstack_neutron_networks', '网络数'),
    ('openstack_neutron_floating_ips', '浮动 IP 数'),
    ('openstack_identity_projects', '项目数'),
    ('openstack_identity_users', '用户数'),
    ('sum(openstack_placement_resource_usage{resourcetype="VCPU"})', 'Placement 已用 vCPU'),
    ('count(probe_success == 1)', '探测成功数'),
    ('count(probe_success == 0)', '探测失败数'),
    ('node_load1', 'load1'),
    ('100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)', 'CPU 使用率 %'),
    ('100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)', '内存使用率 %'),
    ('100 * (1 - avg(node_filesystem_avail_bytes{mountpoint="/"}) / avg(node_filesystem_size_bytes{mountpoint="/"}))', '根分区使用率 %'),
]
for q, label in queries:
    url = PROM + '/api/v1/query?' + urllib.parse.urlencode({'query': q})
    try:
        res = get(url)['data']['result']
        val = res[0]['value'][1] if res else '-'
        print('  %-34s %-8s series=%-3d value=%s' % (label, 'OK' if res else 'EMPTY', len(res), val))
    except Exception as e:
        print('  %-34s ERROR %s' % (label, e))

print('\n=== 当前告警 ===')
alerts = get(PROM + '/api/v1/alerts')['data']['alerts']
print('  active:', len(alerts))
for a in alerts:
    print('   ', a['labels'].get('alertname'), a['state'], a['labels'].get('instance', ''))

print('\n=== Alertmanager ===')
try:
    with urllib.request.urlopen(AM + '/-/ready', timeout=5) as r:
        print('  /-/ready ->', r.status)
    st = get(AM + '/api/v2/status')
    print('  config route receiver:', st['config']['original'][:120].replace('\n', ' '))
except Exception as e:
    print('  ERROR', e)

print('\n=== 抓取目标健康 ===')
tgs = get(PROM + '/api/v1/targets')['data']['activeTargets']
by_job = {}
for t in tgs:
    by_job.setdefault(t['labels']['job'], []).append(t['health'])
for job, hs in sorted(by_job.items()):
    print('  %-20s %d/%d up' % (job, sum(1 for h in hs if h == 'up'), len(hs)))
