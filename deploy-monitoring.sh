#!/usr/bin/env bash
# =============================================================================
# OpenStack 单机监控一键部署脚本
#   Prometheus 2.53 + node_exporter + openstack-exporter 1.7.0
#   + blackbox_exporter + Alertmanager + Grafana 9.2
#
# 适用环境：openEuler 24.03 LTS (SP1/SP2/SP3) x86_64，OpenStack Antelope 单节点
# 用法：
#   bash deploy-monitoring.sh
#   MGMT_IP=192.168.43.5 OS_PASSWORD='Xiong123456' GRAFANA_ADMIN_PASS='Xiong123456' bash deploy-monitoring.sh
#   bash deploy-monitoring.sh --skip-grafana      # 不装/不配 Grafana
#   bash deploy-monitoring.sh --skip-probe        # 不配置 blackbox 探测
# =============================================================================
set -euo pipefail

MGMT_IP="${MGMT_IP:-192.168.43.5}"
OS_AUTH_URL="${OS_AUTH_URL:-http://${MGMT_IP}:5000/v3}"
OS_USERNAME="${OS_USERNAME:-admin}"
OS_PASSWORD="${OS_PASSWORD:-Xiong123456}"
OS_PROJECT_NAME="${OS_PROJECT_NAME:-admin}"
OS_REGION="${OS_REGION:-RegionOne}"
OSX_VERSION="${OSX_VERSION:-1.7.0}"
OSX_SHA256="${OSX_SHA256:-dfaa0d3dcff22e882d3f61c56bb9ac6f70790df9d67361464159bbb4c7223192}"
GRAFANA_ADMIN_PASS="${GRAFANA_ADMIN_PASS:-Xiong123456}"
GRAFANA_DASHBOARD_ID="${GRAFANA_DASHBOARD_ID:-1860}"   # Node Exporter Full
SKIP_GRAFANA=0
SKIP_PROBE=0
for a in "$@"; do
  case "$a" in
    --skip-grafana) SKIP_GRAFANA=1 ;;
    --skip-probe)   SKIP_PROBE=1 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "未知参数: $a"; exit 1 ;;
  esac
done

LOG="/var/log/deploy-monitoring-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG") 2>&1

step() { echo; echo "==================== $* ===================="; }
die()  { echo "ERROR: $*" >&2; exit 1; }
export LANG=en_US.UTF-8

[ "$(id -u)" = "0" ] || die "请用 root 执行"
step "0/8 环境检查"
echo "时间: $(date '+%F %T')  主机: $(hostname)  IP: ${MGMT_IP}"
grep -q "openEuler" /etc/os-release || echo "警告: 当前系统不是 openEuler，脚本按 openEuler 24.03 编写"
curl -s -o /dev/null -w "Keystone 可达性: HTTP %{http_code}\n" --max-time 8 "${OS_AUTH_URL}" || true
curl -s -o /dev/null -w "节点 exporter 端口(9180 前应无占用): %{http_code}\n" --max-time 2 http://127.0.0.1:9180/metrics || true

# ---------------------------------------------------------------------------
step "1/8 安装 RPM 组件包 (prometheus2 / node_exporter / blackbox_exporter / alertmanager / grafana)"
PKGS="prometheus2 node_exporter blackbox_exporter alertmanager"
[ "$SKIP_PROBE" = "1" ] && PKGS="prometheus2 node_exporter alertmanager"
[ "$SKIP_GRAFANA" = "1" ] || PKGS="$PKGS grafana"
MISSING=""
for p in $PKGS; do rpm -q "$p" >/dev/null 2>&1 || MISSING="$MISSING $p"; done
if [ -n "$MISSING" ]; then
  echo "需要安装:$MISSING"
  dnf install -y $MISSING || die "dnf 安装失败: $MISSING"
else
  echo "组件包均已安装"
fi
rpm -q $PKGS | sed 's/^/  /'

# ---------------------------------------------------------------------------
step "2/8 部署 openstack-exporter ${OSX_VERSION}"
if [ ! -x /usr/local/bin/openstack-exporter ]; then
  TARBALL="/tmp/openstack-exporter_${OSX_VERSION}_linux_amd64.tar.gz"
  URL="https://github.com/openstack-exporter/openstack-exporter/releases/download/v${OSX_VERSION}/openstack-exporter_${OSX_VERSION}_linux_amd64.tar.gz"
  OK=0
  for SRC in "$URL" "https://ghproxy.net/$URL" "https://gh-proxy.com/$URL"; do
    echo "下载: $SRC"
    if curl -fsSL --connect-timeout 15 --max-time 180 -o "$TARBALL" "$SRC"; then
      SUM=$(sha256sum "$TARBALL" | awk '{print $1}')
      if [ "$SUM" = "$OSX_SHA256" ]; then OK=1; break; fi
      echo "  校验和不匹配 ($SUM)，换下一个源"
    fi
  done
  [ "$OK" = "1" ] || die "openstack-exporter 下载失败（GitHub 及镜像均不可达或校验失败）"
  tar xzf "$TARBALL" -C /tmp openstack-exporter
  install -m 755 /tmp/openstack-exporter /usr/local/bin/openstack-exporter
  rm -f /tmp/openstack-exporter "$TARBALL"
fi
/usr/local/bin/openstack-exporter --version 2>&1 | head -1

mkdir -p /etc/openstack-exporter
cat > /etc/openstack-exporter/clouds.yaml <<EOF
clouds:
  openstack:
    region_name: ${OS_REGION}
    auth:
      auth_url: ${OS_AUTH_URL}
      username: ${OS_USERNAME}
      password: ${OS_PASSWORD}
      project_name: ${OS_PROJECT_NAME}
      user_domain_name: Default
      project_domain_name: Default
    identity_api_version: 3
    image_api_version: 2
EOF
chown root:prometheus /etc/openstack-exporter /etc/openstack-exporter/clouds.yaml
chmod 750 /etc/openstack-exporter
chmod 640 /etc/openstack-exporter/clouds.yaml

cat > /etc/systemd/system/openstack-exporter.service <<'EOF'
[Unit]
Description=Prometheus OpenStack Exporter
Documentation=https://github.com/openstack-exporter/openstack-exporter
After=network-online.target openstack-keystone.service openstack-nova-api.service
Wants=network-online.target

[Service]
Type=simple
User=prometheus
Group=prometheus
ExecStart=/usr/local/bin/openstack-exporter \
  --os-client-config=/etc/openstack-exporter/clouds.yaml \
  --web.listen-address=:9180 \
  --log.level=error \
  --disable-service.volume \
  --disable-service.object-store \
  --disable-service.load-balancer \
  --disable-service.container-infra \
  --disable-service.dns \
  --disable-service.baremetal \
  --disable-service.gnocchi \
  --disable-service.database \
  --disable-service.orchestration \
  --disable-metric nova-running_vms \
  --disable-metric nova-security_groups \
  openstack
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now openstack-exporter.service
systemctl restart openstack-exporter.service
echo "openstack-exporter: $(systemctl is-active openstack-exporter.service)"

# ---------------------------------------------------------------------------
if [ "$SKIP_PROBE" = "0" ]; then
step "3/8 配置 blackbox_exporter（HTTP/TCP 端点探测）"
cat > /etc/prometheus/blackbox.yml <<'EOF'
modules:
  http_2xx:
    prober: http
    timeout: 5s
    http:
      valid_http_versions: ["HTTP/1.1", "HTTP/2.0"]
      valid_status_codes: [200, 300, 401]   # Glance 根路径返回 300，未认证 API 返回 401 也说明服务存活
      method: GET
      preferred_ip_protocol: ip4
      follow_redirects: true
  tcp_connect:
    prober: tcp
    timeout: 5s
    tcp:
      preferred_ip_protocol: ip4
EOF
chmod 644 /etc/prometheus/blackbox.yml
systemctl enable --now blackbox_exporter.service
systemctl restart blackbox_exporter.service
echo "blackbox_exporter: $(systemctl is-active blackbox_exporter.service)"
else
step "3/8 跳过 blackbox_exporter (--skip-probe)"
fi

# ---------------------------------------------------------------------------
step "4/8 配置 Alertmanager"
cat > /etc/prometheus/alertmanager.yml <<'EOF'
global:
  resolve_timeout: 5m

# 默认路由：告警只进 Alertmanager UI（http://<host>:9093）。
# 需要邮件/钉钉/企微通知时，在 receivers 下加对应配置并改 route.receiver。
route:
  receiver: default
  group_by: ['alertname', 'instance']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h

receivers:
  - name: default
EOF
chmod 644 /etc/prometheus/alertmanager.yml
mkdir -p /var/lib/prometheus/alertmanager
chown -R prometheus:prometheus /var/lib/prometheus/alertmanager
systemctl enable --now alertmanager.service
systemctl restart alertmanager.service
echo "alertmanager: $(systemctl is-active alertmanager.service)"

# ---------------------------------------------------------------------------
step "5/8 配置 Prometheus 抓取与告警规则"
mkdir -p /etc/prometheus/rules

HTTP_TARGETS="        - http://${MGMT_IP}:5000/v3          # Keystone
        - http://${MGMT_IP}:8774/v2.1        # Nova
        - http://${MGMT_IP}:8778/            # Placement
        - http://${MGMT_IP}:9292/            # Glance
        - http://${MGMT_IP}:9696/            # Neutron
        - http://${MGMT_IP}/dashboard/auth/login/   # Horizon"
TCP_TARGETS="        - ${MGMT_IP}:3306     # MariaDB
        - ${MGMT_IP}:5672     # RabbitMQ AMQP
        - ${MGMT_IP}:11211    # Memcached
        - 127.0.0.1:6640      # OVSDB（ovsdb-server 仅监听本机 127.0.0.1）
        - ${MGMT_IP}:6080     # nova-novncproxy"

PROBE_JOBS=""
if [ "$SKIP_PROBE" = "0" ]; then
PROBE_JOBS=$(cat <<EOF
  - job_name: blackbox-http
    metrics_path: /probe
    params:
      module: [http_2xx]
    static_configs:
      - targets:
${HTTP_TARGETS}
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: 127.0.0.1:9115

  - job_name: blackbox-tcp
    metrics_path: /probe
    params:
      module: [tcp_connect]
    static_configs:
      - targets:
${TCP_TARGETS}
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: 127.0.0.1:9115
EOF
)
fi

cat > /etc/prometheus/prometheus.yml <<EOF
global:
  scrape_interval: 30s
  evaluation_interval: 30s
  scrape_timeout: 10s
  external_labels:
    cluster: openstack-aio
    host: $(hostname)

alerting:
  alertmanagers:
    - static_configs:
        - targets: ['127.0.0.1:9093']

rule_files:
  - /etc/prometheus/rules/*.yml

scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['127.0.0.1:9090']

  - job_name: node
    static_configs:
      - targets: ['127.0.0.1:9100']
        labels:
          instance: '${MGMT_IP}'

  - job_name: openstack-exporter
    scrape_interval: 60s
    scrape_timeout: 50s
    static_configs:
      - targets: ['127.0.0.1:9180']
        labels:
          service: openstack

${PROBE_JOBS}
EOF

cat > /etc/prometheus/rules/openstack.yml <<'EOF'
groups:
  - name: openstack
    interval: 30s
    rules:
      - alert: OpenStackExporterDown
        expr: up{job="openstack-exporter"} == 0
        for: 3m
        labels:
          severity: critical
        annotations:
          summary: "openstack-exporter 失联"
          description: "Prometheus 连续 3 分钟抓不到 openstack-exporter，OpenStack 业务指标已中断。检查 systemctl status openstack-exporter 与 journalctl -u openstack-exporter。"

      - alert: OpenStackServiceDown
        expr: >-
          openstack_nova_up == 0 or openstack_neutron_up == 0 or openstack_glance_up == 0
          or openstack_identity_up == 0 or openstack_placement_up == 0
        for: 3m
        labels:
          severity: critical
        annotations:
          summary: "OpenStack 服务 API 不可用: {{ $labels.__name__ }}"
          description: "openstack-exporter 报告 {{ $labels.__name__ }} = 0，对应服务 API 已不可用（Keystone/Nova/Neutron/Glance/Placement 之一）。"

      - alert: OpenStackNovaAgentDown
        expr: openstack_nova_agent_state == 0
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Nova 服务异常: {{ $labels.service }} ({{ $labels.hostname }})"
          description: "{{ $labels.service }} 在 {{ $labels.hostname }} 上不是 up/enabled 状态。检查 systemctl status openstack-{{ $labels.service }}。"

      - alert: OpenStackNeutronAgentDown
        expr: openstack_neutron_agent_state == 0
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Neutron agent 异常: {{ $labels.service }} ({{ $labels.hostname }})"
          description: "{{ $labels.service }} 在 {{ $labels.hostname }} 上状态非 up。检查 openstack network agent list 与对应 systemctl 服务。"
EOF

cat > /etc/prometheus/rules/host.yml <<'EOF'
groups:
  - name: host
    interval: 30s
    rules:
      - alert: NodeExporterDown
        expr: up{job="node"} == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "node_exporter 失联 ({{ $labels.instance }})"
          description: "Prometheus 无法抓取主机指标，检查 systemctl status node_exporter。"

      - alert: HostHighCpuLoad
        expr: 100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100) > 90
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "主机 CPU 使用率持续超过 90%"
          description: "当前 CPU 使用率 {{ $value }}%，已持续 10 分钟。4 核主机上虚机为纯软件模拟(qemu)，CPU 容易打满。"

      - alert: HostMemoryLow
        expr: (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) < 0.10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "主机可用内存不足 10%"
          description: "可用内存比例 {{ $value | humanizePercentage }}，OpenStack 服务存在被 OOM kill 的风险。"

      - alert: HostDiskSpaceLow
        expr: >-
          (node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}
          / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}) < 0.15
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "根分区可用空间低于 15%"
          description: "根分区剩余 {{ $value | humanizePercentage }}。镜像、实例磁盘和 Prometheus TSDB 都在根分区，空间不足会导致创建实例失败。"

      - alert: HostFilesystemReadOnly
        expr: node_filesystem_readonly == 1
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "文件系统只读: {{ $labels.mountpoint }}"
          description: "挂载点 {{ $labels.mountpoint }} 变为只读，检查磁盘错误 (dmesg)。"
EOF

if [ "$SKIP_PROBE" = "0" ]; then
cat > /etc/prometheus/rules/blackbox.yml <<'EOF'
groups:
  - name: blackbox
    interval: 30s
    rules:
      - alert: EndpointProbeFailed
        expr: probe_success == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "端点探测失败: {{ $labels.instance }}"
          description: "blackbox_exporter 连续 2 分钟无法正常访问 {{ $labels.instance }} (job={{ $labels.job }})，检查对应服务与端口。"
EOF
fi

# 校验配置后再启动
promtool check config /etc/prometheus/prometheus.yml || die "prometheus.yml 校验失败"
for f in /etc/prometheus/rules/*.yml; do promtool check rules "$f" || die "规则校验失败: $f"; done

cat > /etc/default/prometheus <<'EOF'
PROMETHEUS_OPTS='--config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/var/lib/prometheus/data --storage.tsdb.retention.time=15d --web.enable-lifecycle'
EOF
mkdir -p /var/lib/prometheus/data
chown -R prometheus:prometheus /var/lib/prometheus
systemctl enable --now prometheus.service
systemctl restart prometheus.service
systemctl enable --now node_exporter.service
echo "prometheus: $(systemctl is-active prometheus.service)  node_exporter: $(systemctl is-active node_exporter.service)"

# ---------------------------------------------------------------------------
if [ "$SKIP_GRAFANA" = "0" ]; then
step "6/8 配置 Grafana（数据源 + 仪表盘）"
mkdir -p /etc/grafana/provisioning/datasources /etc/grafana/provisioning/dashboards /var/lib/grafana/dashboards

cat > /etc/grafana/provisioning/datasources/prometheus.yml <<'EOF'
apiVersion: 1
datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus
    access: proxy
    url: http://127.0.0.1:9090
    isDefault: true
    editable: false
    jsonData:
      timeInterval: 30s
      httpMethod: POST
EOF

cat > /etc/grafana/provisioning/dashboards/openstack.yml <<'EOF'
apiVersion: 1
providers:
  - name: openstack
    orgId: 1
    folder: OpenStack
    type: file
    disableDeletion: false
    editable: true
    allowUiUpdates: true
    updateIntervalSeconds: 30
    options:
      path: /var/lib/grafana/dashboards
      foldersFromFilesStructure: false
EOF

# 自建 OpenStack 仪表盘（按本环境 openstack-exporter 实际指标定制）
cat > /var/lib/grafana/dashboards/openstack-aio.json <<'OPENSTACK_DASHBOARD_EOF'
{
  "annotations": {
    "list": [
      {
        "builtIn": 1,
        "datasource": {
          "type": "grafana",
          "uid": "-- Grafana --"
        },
        "enable": true,
        "hide": true,
        "iconColor": "rgba(0, 211, 255, 1)",
        "name": "Annotations & Alerts",
        "type": "dashboard"
      }
    ]
  },
  "editable": true,
  "fiscalYearStartMonth": 0,
  "graphTooltip": 1,
  "id": null,
  "links": [
    {
      "title": "Prometheus",
      "type": "link",
      "url": "http://192.168.43.5:9090",
      "icon": "doc",
      "targetBlank": true
    },
    {
      "title": "Alertmanager",
      "type": "link",
      "url": "http://192.168.43.5:9093",
      "icon": "alert",
      "targetBlank": true
    }
  ],
  "liveNow": false,
  "panels": [
    {
      "id": 1,
      "type": "row",
      "title": "概览",
      "collapsed": false,
      "gridPos": {
        "x": 0,
        "y": 0,
        "w": 24,
        "h": 1
      },
      "panels": []
    },
    {
      "id": 2,
      "type": "stat",
      "title": "OpenStack 核心服务状态",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 1,
        "w": 10,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [
            {
              "type": "value",
              "options": {
                "0": {
                  "text": "DOWN",
                  "color": "red",
                  "index": 0
                },
                "1": {
                  "text": "UP",
                  "color": "green",
                  "index": 1
                }
              }
            }
          ],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "red",
                "value": null
              },
              {
                "color": "green",
                "value": 1
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "background",
        "graphMode": "none",
        "textMode": "value_and_name",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "label_replace(openstack_nova_up, \"service\", \"nova\", \"\", \"\")",
          "legendFormat": "{{service}}",
          "refId": "A",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "label_replace(openstack_neutron_up, \"service\", \"neutron\", \"\", \"\")",
          "legendFormat": "{{service}}",
          "refId": "B",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "label_replace(openstack_glance_up, \"service\", \"glance\", \"\", \"\")",
          "legendFormat": "{{service}}",
          "refId": "C",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "label_replace(openstack_identity_up, \"service\", \"keystone\", \"\", \"\")",
          "legendFormat": "{{service}}",
          "refId": "D",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "label_replace(openstack_placement_up, \"service\", \"placement\", \"\", \"\")",
          "legendFormat": "{{service}}",
          "refId": "E",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 3,
      "type": "stat",
      "title": "实例总数",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 10,
        "y": 1,
        "w": 3,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "blue",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_total_vms",
          "legendFormat": "实例总数",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 4,
      "type": "stat",
      "title": "运行中实例",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 13,
        "y": 1,
        "w": 3,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "count(openstack_nova_server_status{status=\"ACTIVE\"})",
          "legendFormat": "ACTIVE",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 5,
      "type": "stat",
      "title": "镜像 / 网络 / 项目",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 16,
        "y": 1,
        "w": 4,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "purple",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "value_and_name",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_glance_images",
          "legendFormat": "镜像",
          "refId": "A",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_networks",
          "legendFormat": "网络",
          "refId": "B",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_identity_projects",
          "legendFormat": "项目",
          "refId": "C",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 6,
      "type": "stat",
      "title": "当前告警数",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 20,
        "y": 1,
        "w": 4,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [
            {
              "type": "value",
              "options": {
                "0": {
                  "text": "0",
                  "color": "green"
                }
              }
            }
          ],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              },
              {
                "color": "red",
                "value": 1
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "background",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "count(ALERTS{alertstate=\"firing\"}) or vector(0)",
          "legendFormat": "firing",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 7,
      "type": "row",
      "title": "计算 (Nova / Placement)",
      "collapsed": false,
      "gridPos": {
        "x": 0,
        "y": 7,
        "w": 24,
        "h": 1
      },
      "panels": []
    },
    {
      "id": 8,
      "type": "piechart",
      "title": "实例状态分布",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 8,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "short",
          "color": {
            "mode": "palette-classic"
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "pieType": "donut",
        "legend": {
          "displayMode": "table",
          "placement": "right",
          "values": [
            "value",
            "percent"
          ]
        },
        "tooltip": {
          "mode": "single"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "count(openstack_nova_server_status) by (status)",
          "legendFormat": "{{status}}",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 9,
      "type": "timeseries",
      "title": "各项目 vCPU 使用 / 配额",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 8,
        "y": 8,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "short",
          "custom": {
            "drawStyle": "line",
            "lineInterpolation": "linear",
            "lineWidth": 1,
            "fillOpacity": 8,
            "gradientMode": "none",
            "spanNulls": true,
            "showPoints": "never",
            "pointSize": 5,
            "stacking": {
              "mode": "none",
              "group": "A"
            },
            "axisPlacement": "auto",
            "axisSoftMin": 0
          }
        },
        "overrides": []
      },
      "options": {
        "legend": {
          "displayMode": "list",
          "placement": "bottom",
          "calcs": [
            "lastNotNull"
          ]
        },
        "tooltip": {
          "mode": "multi",
          "sort": "desc"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_limits_vcpus_used",
          "legendFormat": "{{tenant}} 已用",
          "refId": "A"
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_limits_vcpus_max",
          "legendFormat": "{{tenant}} 配额",
          "refId": "B"
        }
      ]
    },
    {
      "id": 10,
      "type": "timeseries",
      "title": "各项目内存使用 / 配额 (MB)",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 16,
        "y": 8,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "decmbytes",
          "custom": {
            "drawStyle": "line",
            "lineInterpolation": "linear",
            "lineWidth": 1,
            "fillOpacity": 8,
            "gradientMode": "none",
            "spanNulls": true,
            "showPoints": "never",
            "pointSize": 5,
            "stacking": {
              "mode": "none",
              "group": "A"
            },
            "axisPlacement": "auto",
            "axisSoftMin": 0
          }
        },
        "overrides": []
      },
      "options": {
        "legend": {
          "displayMode": "list",
          "placement": "bottom",
          "calcs": [
            "lastNotNull"
          ]
        },
        "tooltip": {
          "mode": "multi",
          "sort": "desc"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_limits_memory_used",
          "legendFormat": "{{tenant}} 已用",
          "refId": "A"
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_limits_memory_max",
          "legendFormat": "{{tenant}} 配额",
          "refId": "B"
        }
      ]
    },
    {
      "id": 11,
      "type": "table",
      "title": "Nova 服务状态 (1=UP)",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 15,
        "w": 10,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "custom": {
            "align": "auto",
            "displayMode": "auto"
          }
        },
        "overrides": []
      },
      "options": {
        "showHeader": true,
        "footer": {
          "show": false,
          "reducer": [
            "sum"
          ],
          "fields": ""
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_nova_agent_state",
          "legendFormat": "",
          "refId": "A",
          "instant": true,
          "range": false,
          "format": "table"
        }
      ]
    },
    {
      "id": 12,
      "type": "bargauge",
      "title": "Placement 资源分配",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 10,
        "y": 15,
        "w": 14,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "short",
          "min": 0,
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "blue",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "orientation": "horizontal",
        "displayMode": "gradient",
        "showUnfilled": true
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_placement_resource_usage",
          "legendFormat": "{{resourcetype}} 已用",
          "refId": "A",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_placement_resource_total",
          "legendFormat": "{{resourcetype}} 总量",
          "refId": "B",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 13,
      "type": "row",
      "title": "网络 (Neutron)",
      "collapsed": false,
      "gridPos": {
        "x": 0,
        "y": 22,
        "w": 24,
        "h": 1
      },
      "panels": []
    },
    {
      "id": 14,
      "type": "table",
      "title": "Neutron Agent 状态 (1=UP)",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 23,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "custom": {
            "align": "auto",
            "displayMode": "auto"
          }
        },
        "overrides": []
      },
      "options": {
        "showHeader": true,
        "footer": {
          "show": false,
          "reducer": [
            "sum"
          ],
          "fields": ""
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_agent_state",
          "legendFormat": "",
          "refId": "A",
          "instant": true,
          "range": false,
          "format": "table"
        }
      ]
    },
    {
      "id": 15,
      "type": "bargauge",
      "title": "子网 IP 使用 / 总量",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 8,
        "y": 23,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "short",
          "min": 0,
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "blue",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "orientation": "horizontal",
        "displayMode": "gradient",
        "showUnfilled": true
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_network_ip_availabilities_used",
          "legendFormat": "{{network_name}} 已用",
          "refId": "A",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_network_ip_availabilities_total",
          "legendFormat": "{{network_name}} 总量",
          "refId": "B",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 16,
      "type": "stat",
      "title": "浮动 IP",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 16,
        "y": 23,
        "w": 8,
        "h": 7
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "blue",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "value_and_name",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_floating_ips",
          "legendFormat": "浮动 IP 总数",
          "refId": "A",
          "instant": true,
          "range": false
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "openstack_neutron_floating_ips_associated_not_active",
          "legendFormat": "异常浮动 IP",
          "refId": "B",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 17,
      "type": "row",
      "title": "主机资源 (node_exporter)",
      "collapsed": false,
      "gridPos": {
        "x": 0,
        "y": 30,
        "w": 24,
        "h": 1
      },
      "panels": []
    },
    {
      "id": 18,
      "type": "stat",
      "title": "CPU 使用率",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 31,
        "w": 4,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "percent",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              },
              {
                "color": "yellow",
                "value": 70
              },
              {
                "color": "red",
                "value": 85
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "area",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "100 - (avg(rate(node_cpu_seconds_total{mode=\"idle\"}[5m])) * 100)",
          "legendFormat": "CPU",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 19,
      "type": "stat",
      "title": "内存使用率",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 4,
        "y": 31,
        "w": 4,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "percent",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              },
              {
                "color": "yellow",
                "value": 70
              },
              {
                "color": "red",
                "value": 85
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "area",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
          "legendFormat": "内存",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 20,
      "type": "stat",
      "title": "根分区使用率",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 8,
        "y": 31,
        "w": 4,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "percent",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              },
              {
                "color": "yellow",
                "value": 70
              },
              {
                "color": "red",
                "value": 85
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "area",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "100 * (1 - avg(node_filesystem_avail_bytes{mountpoint=\"/\"}) / avg(node_filesystem_size_bytes{mountpoint=\"/\"}))",
          "legendFormat": "根分区",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 21,
      "type": "timeseries",
      "title": "系统负载",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 12,
        "y": 31,
        "w": 6,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "short",
          "custom": {
            "drawStyle": "line",
            "lineInterpolation": "linear",
            "lineWidth": 1,
            "fillOpacity": 8,
            "gradientMode": "none",
            "spanNulls": true,
            "showPoints": "never",
            "pointSize": 5,
            "stacking": {
              "mode": "none",
              "group": "A"
            },
            "axisPlacement": "auto",
            "axisSoftMin": 0
          }
        },
        "overrides": []
      },
      "options": {
        "legend": {
          "displayMode": "list",
          "placement": "bottom",
          "calcs": [
            "lastNotNull"
          ]
        },
        "tooltip": {
          "mode": "multi",
          "sort": "desc"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "node_load1",
          "legendFormat": "1 分钟",
          "refId": "A"
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "node_load5",
          "legendFormat": "5 分钟",
          "refId": "B"
        }
      ]
    },
    {
      "id": 22,
      "type": "timeseries",
      "title": "网卡吞吐 (ens33)",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 18,
        "y": 31,
        "w": 6,
        "h": 6
      },
      "fieldConfig": {
        "defaults": {
          "unit": "Bps",
          "custom": {
            "drawStyle": "line",
            "lineInterpolation": "linear",
            "lineWidth": 1,
            "fillOpacity": 8,
            "gradientMode": "none",
            "spanNulls": true,
            "showPoints": "never",
            "pointSize": 5,
            "stacking": {
              "mode": "none",
              "group": "A"
            },
            "axisPlacement": "auto",
            "axisSoftMin": 0
          }
        },
        "overrides": []
      },
      "options": {
        "legend": {
          "displayMode": "list",
          "placement": "bottom",
          "calcs": [
            "lastNotNull"
          ]
        },
        "tooltip": {
          "mode": "multi",
          "sort": "desc"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "rate(node_network_receive_bytes_total{device=\"ens33\"}[5m])",
          "legendFormat": "入站",
          "refId": "A"
        },
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "rate(node_network_transmit_bytes_total{device=\"ens33\"}[5m])",
          "legendFormat": "出站",
          "refId": "B"
        }
      ]
    },
    {
      "id": 23,
      "type": "stat",
      "title": "镜像总容量",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 37,
        "w": 6,
        "h": 5
      },
      "fieldConfig": {
        "defaults": {
          "unit": "bytes",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "purple",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "sum(openstack_glance_image_bytes)",
          "legendFormat": "已存镜像",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 24,
      "type": "stat",
      "title": "根分区可用空间",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 6,
        "y": 37,
        "w": 6,
        "h": 5
      },
      "fieldConfig": {
        "defaults": {
          "unit": "bytes",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "node_filesystem_avail_bytes{mountpoint=\"/\"}",
          "legendFormat": "可用",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 25,
      "type": "stat",
      "title": "系统运行时间",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 12,
        "y": 37,
        "w": 6,
        "h": 5
      },
      "fieldConfig": {
        "defaults": {
          "unit": "s",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "green",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "node_time_seconds - node_boot_time_seconds",
          "legendFormat": "uptime",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 26,
      "type": "stat",
      "title": "主机总内存",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 18,
        "y": 37,
        "w": 6,
        "h": 5
      },
      "fieldConfig": {
        "defaults": {
          "unit": "bytes",
          "mappings": [],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "blue",
                "value": null
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "value",
        "graphMode": "none",
        "textMode": "auto",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "node_memory_MemTotal_bytes",
          "legendFormat": "总内存",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 27,
      "type": "row",
      "title": "可用性探测 (blackbox_exporter)",
      "collapsed": false,
      "gridPos": {
        "x": 0,
        "y": 42,
        "w": 24,
        "h": 1
      },
      "panels": []
    },
    {
      "id": 28,
      "type": "stat",
      "title": "HTTP / TCP 端点探测",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 0,
        "y": 43,
        "w": 12,
        "h": 8
      },
      "fieldConfig": {
        "defaults": {
          "unit": "none",
          "mappings": [
            {
              "type": "value",
              "options": {
                "0": {
                  "text": "DOWN",
                  "color": "red",
                  "index": 0
                },
                "1": {
                  "text": "UP",
                  "color": "green",
                  "index": 1
                }
              }
            }
          ],
          "thresholds": {
            "mode": "absolute",
            "steps": [
              {
                "color": "red",
                "value": null
              },
              {
                "color": "green",
                "value": 1
              }
            ]
          }
        },
        "overrides": []
      },
      "options": {
        "reduceOptions": {
          "calcs": [
            "lastNotNull"
          ],
          "fields": "",
          "values": false
        },
        "colorMode": "background",
        "graphMode": "none",
        "textMode": "value_and_name",
        "justifyMode": "auto",
        "orientation": "auto"
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "probe_success",
          "legendFormat": "{{instance}}",
          "refId": "A",
          "instant": true,
          "range": false
        }
      ]
    },
    {
      "id": 29,
      "type": "timeseries",
      "title": "探测耗时",
      "datasource": {
        "type": "prometheus",
        "uid": "prometheus"
      },
      "gridPos": {
        "x": 12,
        "y": 43,
        "w": 12,
        "h": 8
      },
      "fieldConfig": {
        "defaults": {
          "unit": "s",
          "custom": {
            "drawStyle": "line",
            "lineInterpolation": "linear",
            "lineWidth": 1,
            "fillOpacity": 8,
            "gradientMode": "none",
            "spanNulls": true,
            "showPoints": "never",
            "pointSize": 5,
            "stacking": {
              "mode": "none",
              "group": "A"
            },
            "axisPlacement": "auto",
            "axisSoftMin": 0
          }
        },
        "overrides": []
      },
      "options": {
        "legend": {
          "displayMode": "list",
          "placement": "bottom",
          "calcs": [
            "lastNotNull"
          ]
        },
        "tooltip": {
          "mode": "multi",
          "sort": "desc"
        }
      },
      "targets": [
        {
          "datasource": {
            "type": "prometheus",
            "uid": "prometheus"
          },
          "expr": "probe_duration_seconds",
          "legendFormat": "{{instance}}",
          "refId": "A"
        }
      ]
    }
  ],
  "refresh": "30s",
  "schemaVersion": 37,
  "style": "dark",
  "tags": [
    "openstack",
    "prometheus",
    "openstack-exporter"
  ],
  "templating": {
    "list": []
  },
  "time": {
    "from": "now-6h",
    "to": "now"
  },
  "timepicker": {},
  "timezone": "browser",
  "title": "OpenStack 单节点监控",
  "uid": "openstack-aio",
  "version": 1,
  "weekStart": ""
}
OPENSTACK_DASHBOARD_EOF

# Node Exporter Full（社区标准仪表盘，可选）
if curl -fsSL --max-time 30 -o /var/lib/grafana/dashboards/node-exporter-full.json \
     "https://grafana.com/api/dashboards/${GRAFANA_DASHBOARD_ID}/revisions/latest/download"; then
  echo "已导入 Node Exporter Full 仪表盘 (ID ${GRAFANA_DASHBOARD_ID})"
else
  echo "警告: Node Exporter Full 仪表盘下载失败（不影响自建仪表盘），可稍后从 Grafana UI 导入 ID ${GRAFANA_DASHBOARD_ID}"
  rm -f /var/lib/grafana/dashboards/node-exporter-full.json
fi

chown -R grafana:grafana /var/lib/grafana/dashboards
chmod 755 /var/lib/grafana/dashboards
chmod 644 /var/lib/grafana/dashboards/*.json 2>/dev/null || true
chown root:grafana /etc/grafana/provisioning/datasources/prometheus.yml /etc/grafana/provisioning/dashboards/openstack.yml
chmod 640 /etc/grafana/provisioning/datasources/prometheus.yml /etc/grafana/provisioning/dashboards/openstack.yml

systemctl enable --now grafana-server.service
# 重置 Grafana admin 密码（幂等）
/usr/sbin/grafana-cli --homepath /usr/share/grafana admin reset-admin-password "${GRAFANA_ADMIN_PASS}" >/dev/null 2>&1 || true
systemctl restart grafana-server.service
echo "grafana-server: $(systemctl is-active grafana-server.service)"
else
step "6/8 跳过 Grafana (--skip-grafana)"
fi

# ---------------------------------------------------------------------------
step "7/8 等待服务就绪并检查抓取目标"
sleep 8
python3 - <<'PY' || true
import json, time, urllib.request
deadline = time.time() + 90
last = None
while time.time() < deadline:
    try:
        with urllib.request.urlopen('http://127.0.0.1:9090/api/v1/targets', timeout=5) as r:
            data = json.load(r)['data']['activeTargets']
        last = data
        if data and all(t['health'] == 'up' for t in data):
            break
    except Exception as e:
        last = None
    time.sleep(5)
if not last:
    print('无法访问 Prometheus API')
else:
    bad = [t for t in last if t['health'] != 'up']
    print('抓取目标总数: %d  健康: %d  异常: %d' % (len(last), len(last) - len(bad), len(bad)))
    for t in last:
        print('  %-8s %-22s %-6s %s' % (t['health'], t['labels'].get('job', ''), t['labels'].get('instance', ''), t.get('lastError', '')[:60]))
PY

# ---------------------------------------------------------------------------
step "8/8 部署完成"
echo "监控入口（浏览器访问）："
echo "  Grafana      : http://${MGMT_IP}:3000   (admin / ${GRAFANA_ADMIN_PASS})"
echo "  Prometheus   : http://${MGMT_IP}:9090"
echo "  Alertmanager : http://${MGMT_IP}:9093"
echo "  openstack-exporter : http://${MGMT_IP}:9180/metrics"
echo "  node_exporter      : http://${MGMT_IP}:9100/metrics"
[ "$SKIP_PROBE" = "0" ] && echo "  blackbox_exporter  : http://${MGMT_IP}:9115"
echo
echo "服务状态："
for s in prometheus node_exporter alertmanager openstack-exporter blackbox_exporter grafana-server; do
  printf "  %-22s %s\n" "$s" "$(systemctl is-active $s 2>/dev/null || echo n/a)"
done
echo
echo "日志：$LOG"
echo "提示：Prometheus 数据保留 15 天，路径 /var/lib/prometheus/data"
