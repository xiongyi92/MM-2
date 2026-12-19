# -*- coding: utf-8 -*-
"""Check Grafana provisioning / dashboards / datasource proxy and exporter health."""
import base64
import json
import urllib.parse
import urllib.request

GF = 'http://127.0.0.1:3000'
AUTH = 'Basic ' + base64.b64encode(b'admin:Xiong123456').decode()


def gf(path):
    req = urllib.request.Request(GF + path, headers={'Authorization': AUTH})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def prom(q):
    url = 'http://127.0.0.1:9090/api/v1/query?' + urllib.parse.urlencode({'query': q})
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)['data']['result']


for uid in ('openstack-aio', 'rYdddlPWk'):
    d = gf('/api/dashboards/uid/' + uid)['dashboard']
    print('dashboard %-14s title=%s panels=%d version=%s' % (uid, d['title'], len(d['panels']), d['version']))

# Query through Grafana's datasource proxy (same path the panels use)
q = urllib.parse.urlencode({'query': 'openstack_nova_total_vms'})
req = urllib.request.Request(GF + '/api/datasources/proxy/uid/prometheus/api/v1/query?' + q,
                             headers={'Authorization': AUTH})
with urllib.request.urlopen(req, timeout=10) as r:
    res = json.load(r)['data']['result']
print('grafana datasource proxy query ->', res[0]['value'][1] if res else 'EMPTY')

for label, expr in [
    ('probe 127.0.0.1:6640', 'probe_success{instance="127.0.0.1:6640"}'),
    ('probe glance', 'probe_success{instance="http://192.168.43.5:9292/"}'),
    ('probe fail count', 'count(probe_success == 0)'),
    ('alerts firing/pending', 'ALERTS'),
]:
    r = prom(expr)
    vals = [(x['metric'].get('instance', x['metric'].get('alertname', '')), x['value'][1]) for x in r]
    print('%-22s -> %s' % (label, vals if vals else 'EMPTY'))
