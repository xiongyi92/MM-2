# -*- coding: utf-8 -*-
"""Generate a Grafana dashboard JSON tailored to the openstack-exporter metrics
exposed by this all-in-one OpenStack Antelope deployment."""
import json
import sys

DS = {"type": "prometheus", "uid": "prometheus"}
panels = []
_id = [0]


def nid():
    _id[0] += 1
    return _id[0]


def tgt(expr, legend="", ref="A", instant=False, fmt=None):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref}
    if instant:
        t["instant"] = True
        t["range"] = False
    if fmt:
        t["format"] = fmt
    return t


def stat(title, targets, x, y, w, h, unit="none", mappings=None, thresholds=None,
         color_mode="value", text_mode="auto", graph_mode="none", decimals=None):
    defaults = {"unit": unit, "mappings": mappings or [],
                "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "green", "value": None}]}}
    if decimals is not None:
        defaults["decimals"] = decimals
    panels.append({
        "id": nid(), "type": "stat", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": color_mode, "graphMode": graph_mode, "textMode": text_mode,
            "justifyMode": "auto", "orientation": "auto",
        },
        "targets": targets,
    })


def timeseries(title, targets, x, y, w, h, unit="short", minv=None, maxv=None,
               legend_mode="list", fill=8, decimals=None, stack=False):
    defaults = {"unit": unit, "custom": {
        "drawStyle": "line", "lineInterpolation": "linear", "lineWidth": 1,
        "fillOpacity": fill, "gradientMode": "none", "spanNulls": True,
        "showPoints": "never", "pointSize": 5, "stacking": {"mode": "normal" if stack else "none", "group": "A"},
        "axisPlacement": "auto", "axisSoftMin": 0,
    }}
    if minv is not None:
        defaults["min"] = minv
    if maxv is not None:
        defaults["max"] = maxv
    if decimals is not None:
        defaults["decimals"] = decimals
    panels.append({
        "id": nid(), "type": "timeseries", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "legend": {"displayMode": legend_mode, "placement": "bottom", "calcs": ["lastNotNull"]},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "targets": targets,
    })


def pie(title, targets, x, y, w, h, unit="short"):
    panels.append({
        "id": nid(), "type": "piechart", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "palette-classic"}}, "overrides": []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "pieType": "donut",
            "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]},
            "tooltip": {"mode": "single"},
        },
        "targets": targets,
    })


def bargauge(title, targets, x, y, w, h, unit="short", maxv=None):
    defaults = {"unit": unit, "min": 0,
                "thresholds": {"mode": "absolute", "steps": [{"color": "blue", "value": None}]}}
    if maxv is not None:
        defaults["max"] = maxv
    panels.append({
        "id": nid(), "type": "bargauge", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True,
        },
        "targets": targets,
    })


def table(title, targets, x, y, w, h):
    panels.append({
        "id": nid(), "type": "table", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "displayMode": "auto"}}, "overrides": []},
        "options": {"showHeader": True, "footer": {"show": False, "reducer": ["sum"], "fields": ""}},
        "targets": targets,
    })


def row(title, y):
    panels.append({
        "id": nid(), "type": "row", "title": title, "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": [],
    })


UP_DOWN = [{"type": "value", "options": {
    "0": {"text": "DOWN", "color": "red", "index": 0},
    "1": {"text": "UP", "color": "green", "index": 1},
}}]
TH_UP = {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}
TH_ALERT = {"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": 1}]}
PCT = {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                     {"color": "yellow", "value": 70}, {"color": "red", "value": 85}]}

# ============ Row: 概览 ============
row("概览", 0)
y = 1
stat("OpenStack 核心服务状态", [
    tgt('label_replace(openstack_nova_up, "service", "nova", "", "")', "{{service}}", "A", instant=True),
    tgt('label_replace(openstack_neutron_up, "service", "neutron", "", "")', "{{service}}", "B", instant=True),
    tgt('label_replace(openstack_glance_up, "service", "glance", "", "")', "{{service}}", "C", instant=True),
    tgt('label_replace(openstack_identity_up, "service", "keystone", "", "")', "{{service}}", "D", instant=True),
    tgt('label_replace(openstack_placement_up, "service", "placement", "", "")', "{{service}}", "E", instant=True),
], 0, y, 10, 6, mappings=UP_DOWN, thresholds=TH_UP, color_mode="background", text_mode="value_and_name")
stat("实例总数", [tgt("openstack_nova_total_vms", "实例总数", instant=True)], 10, y, 3, 6,
     thresholds={"mode": "absolute", "steps": [{"color": "blue", "value": None}]})
stat("运行中实例", [tgt('count(openstack_nova_server_status{status="ACTIVE"})', "ACTIVE", instant=True)], 13, y, 3, 6,
     thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}]})
stat("镜像 / 网络 / 项目", [
    tgt("openstack_glance_images", "镜像", "A", instant=True),
    tgt("openstack_neutron_networks", "网络", "B", instant=True),
    tgt("openstack_identity_projects", "项目", "C", instant=True),
], 16, y, 4, 6, text_mode="value_and_name", thresholds={"mode": "absolute", "steps": [{"color": "purple", "value": None}]})
stat("当前告警数", [tgt('count(ALERTS{alertstate="firing"}) or vector(0)', "firing", instant=True)], 20, y, 4, 6,
     mappings=[{"type": "value", "options": {"0": {"text": "0", "color": "green"}}}],
     thresholds=TH_ALERT, color_mode="background")

# ============ Row: 计算 ============
row("计算 (Nova / Placement)", 7)
y = 8
pie("实例状态分布", [tgt("count(openstack_nova_server_status) by (status)", "{{status}}", instant=True)], 0, y, 8, 7)
timeseries("各项目 vCPU 使用 / 配额", [
    tgt("openstack_nova_limits_vcpus_used", "{{tenant}} 已用", "A"),
    tgt("openstack_nova_limits_vcpus_max", "{{tenant}} 配额", "B"),
], 8, y, 8, 7, unit="short")
timeseries("各项目内存使用 / 配额 (MB)", [
    tgt("openstack_nova_limits_memory_used", "{{tenant}} 已用", "A"),
    tgt("openstack_nova_limits_memory_max", "{{tenant}} 配额", "B"),
], 16, y, 8, 7, unit="decmbytes")
y = 15
table("Nova 服务状态 (1=UP)", [tgt("openstack_nova_agent_state", "", "A", instant=True, fmt="table")], 0, y, 10, 7)
bargauge("Placement 资源分配", [
    tgt("openstack_placement_resource_usage", "{{resourcetype}} 已用", "A", instant=True),
    tgt("openstack_placement_resource_total", "{{resourcetype}} 总量", "B", instant=True),
], 10, y, 14, 7)

# ============ Row: 网络 ============
row("网络 (Neutron)", 22)
y = 23
table("Neutron Agent 状态 (1=UP)", [tgt("openstack_neutron_agent_state", "", "A", instant=True, fmt="table")], 0, y, 8, 7)
bargauge("子网 IP 使用 / 总量", [
    tgt("openstack_neutron_network_ip_availabilities_used", "{{network_name}} 已用", "A", instant=True),
    tgt("openstack_neutron_network_ip_availabilities_total", "{{network_name}} 总量", "B", instant=True),
], 8, y, 8, 7)
stat("浮动 IP", [
    tgt("openstack_neutron_floating_ips", "浮动 IP 总数", "A", instant=True),
    tgt("openstack_neutron_floating_ips_associated_not_active", "异常浮动 IP", "B", instant=True),
], 16, y, 8, 7, text_mode="value_and_name",
    thresholds={"mode": "absolute", "steps": [{"color": "blue", "value": None}]})

# ============ Row: 主机资源 ============
row("主机资源 (node_exporter)", 30)
y = 31
stat("CPU 使用率", [tgt('100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)', "CPU", "A", instant=True)],
     0, y, 4, 6, unit="percent", thresholds=PCT, color_mode="value", graph_mode="area")
stat("内存使用率", [tgt("100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)", "内存", "A", instant=True)],
     4, y, 4, 6, unit="percent", thresholds=PCT, color_mode="value", graph_mode="area")
stat("根分区使用率", [tgt('100 * (1 - avg(node_filesystem_avail_bytes{mountpoint="/"}) / avg(node_filesystem_size_bytes{mountpoint="/"}))', "根分区", "A", instant=True)],
     8, y, 4, 6, unit="percent", thresholds=PCT, color_mode="value", graph_mode="area")
timeseries("系统负载", [tgt("node_load1", "1 分钟", "A"), tgt("node_load5", "5 分钟", "B")], 12, y, 6, 6)
timeseries("网卡吞吐 (ens33)", [
    tgt('rate(node_network_receive_bytes_total{device="ens33"}[5m])', "入站", "A"),
    tgt('rate(node_network_transmit_bytes_total{device="ens33"}[5m])', "出站", "B"),
], 18, y, 6, 6, unit="Bps")
y = 37
stat("镜像总容量", [tgt("sum(openstack_glance_image_bytes)", "已存镜像", "A", instant=True)], 0, y, 6, 5,
     unit="bytes", thresholds={"mode": "absolute", "steps": [{"color": "purple", "value": None}]})
stat("根分区可用空间", [tgt('node_filesystem_avail_bytes{mountpoint="/"}', "可用", "A", instant=True)], 6, y, 6, 5,
     unit="bytes", thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}]})
stat("系统运行时间", [tgt("node_time_seconds - node_boot_time_seconds", "uptime", "A", instant=True)], 12, y, 6, 5,
     unit="s", thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}]})
stat("主机总内存", [tgt("node_memory_MemTotal_bytes", "总内存", "A", instant=True)], 18, y, 6, 5,
     unit="bytes", thresholds={"mode": "absolute", "steps": [{"color": "blue", "value": None}]})

# ============ Row: 可用性探测 ============
row("可用性探测 (blackbox_exporter)", 42)
y = 43
stat("HTTP / TCP 端点探测", [tgt("probe_success", "{{instance}}", "A", instant=True)], 0, y, 12, 8,
     mappings=UP_DOWN, thresholds=TH_UP, color_mode="background", text_mode="value_and_name")
timeseries("探测耗时", [tgt("probe_duration_seconds", "{{instance}}", "A")], 12, y, 12, 8, unit="s")

dashboard = {
    "annotations": {"list": [{
        "builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
        "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
        "name": "Annotations & Alerts", "type": "dashboard",
    }]},
    "editable": True,
    "fiscalYearStartMonth": 0,
    "graphTooltip": 1,
    "id": None,
    "links": [
        {"title": "Prometheus", "type": "link", "url": "http://192.168.43.5:9090", "icon": "doc", "targetBlank": True},
        {"title": "Alertmanager", "type": "link", "url": "http://192.168.43.5:9093", "icon": "alert", "targetBlank": True},
    ],
    "liveNow": False,
    "panels": panels,
    "refresh": "30s",
    "schemaVersion": 37,
    "style": "dark",
    "tags": ["openstack", "prometheus", "openstack-exporter"],
    "templating": {"list": []},
    "time": {"from": "now-6h", "to": "now"},
    "timepicker": {},
    "timezone": "browser",
    "title": "OpenStack 单节点监控",
    "uid": "openstack-aio",
    "version": 1,
    "weekStart": "",
}

out = sys.argv[1] if len(sys.argv) > 1 else "grafana-openstack-dashboard.json"
with open(out, "w", encoding="utf-8") as f:
    json.dump(dashboard, f, ensure_ascii=False, indent=2)
print("written", out, "panels:", len(panels))
