from pathlib import Path
from html import escape
import re

OUT = Path(__file__).parent / "figures"
OUT.mkdir(parents=True, exist_ok=True)

W, H = 1280, 760
FONT = "Microsoft YaHei, SimSun, Noto Sans CJK SC, sans-serif"


def svg(title, subtitle, body):
    title = re.sub(r"^图 \d+-\d+\s*", "", title)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
  <rect width="{W}" height="{H}" fill="#ffffff"/>
  <defs>
    <marker id="arrow" markerWidth="10" markerHeight="10" refX="9" refY="3" orient="auto" markerUnits="strokeWidth">
      <path d="M0,0 L0,6 L9,3 z" fill="#111"/>
    </marker>
  </defs>
  <text x="40" y="46" font-family="{FONT}" font-size="26" font-weight="700" fill="#111">{escape(title)}</text>
  <text x="40" y="76" font-family="{FONT}" font-size="15" fill="#444">{escape(subtitle)}</text>
  <line x1="40" y1="92" x2="1240" y2="92" stroke="#111" stroke-width="2"/>
  {body}
  <text x="40" y="738" font-family="{FONT}" font-size="12" fill="#666">CloudOps 云原生私有云平台 · 黑白印刷插图</text>
</svg>
'''


def box(x, y, w, h, title, sub="", fs=18, dash=False):
    da = ' stroke-dasharray="8 5"' if dash else ''
    parts = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="#fff" stroke="#111" stroke-width="2"{da}/>']
    ty = y + h / 2 - (8 if sub else -6)
    parts.append(f'<text x="{x+w/2}" y="{ty}" text-anchor="middle" font-family="{FONT}" font-size="{fs}" font-weight="700" fill="#111">{escape(title)}</text>')
    if sub:
        lines = sub.split("\n")
        for i, line in enumerate(lines):
            parts.append(f'<text x="{x+w/2}" y="{y+h/2+18+i*17}" text-anchor="middle" font-family="{FONT}" font-size="13" fill="#333">{escape(line)}</text>')
    return "\n".join(parts)


def band(y, h, label):
    return f'''<rect x="30" y="{y}" width="1220" height="{h}" rx="10" fill="none" stroke="#777" stroke-width="1.5" stroke-dasharray="4 4"/>
  <text x="44" y="{y+24}" font-family="{FONT}" font-size="14" font-weight="700" fill="#333">{escape(label)}</text>'''


def arrow(x1, y1, x2, y2, label="", bidir=False):
    start = ' marker-start="url(#arrow)"' if bidir else ''
    p = [f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#111" stroke-width="2" marker-end="url(#arrow)"{start}/>']
    if label:
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        p.append(f'<rect x="{mx-44}" y="{my-24}" width="88" height="20" fill="#fff" stroke="none"/>')
        p.append(f'<text x="{mx}" y="{my-9}" text-anchor="middle" font-family="{FONT}" font-size="12" fill="#111">{escape(label)}</text>')
    return "\n".join(p)


def path_line(points, label="", lx=None, ly=None):
    d = " ".join([f"{'M' if i == 0 else 'L'}{x},{y}" for i, (x, y) in enumerate(points)])
    out = [f'<path d="{d}" fill="none" stroke="#111" stroke-width="2" marker-end="url(#arrow)"/>']
    if label:
        x = lx if lx is not None else points[-1][0]
        y = ly if ly is not None else points[-1][1]
        out.append(f'<rect x="{x-55}" y="{y-22}" width="110" height="20" fill="#fff"/>')
        out.append(f'<text x="{x}" y="{y-8}" text-anchor="middle" font-family="{FONT}" font-size="12" fill="#111">{escape(label)}</text>')
    return "\n".join(out)


def text(x, y, s, fs=14, weight="400", anchor="start"):
    return f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{fs}" font-weight="{weight}" text-anchor="{anchor}" fill="#111">{escape(s)}</text>'


def rlist(x, y, items, gap=34, fs=15):
    out = []
    for i, s in enumerate(items):
        out.append(f'<circle cx="{x}" cy="{y+i*gap-5}" r="3" fill="#111"/>')
        out.append(text(x + 14, y + i * gap, s, fs))
    return "\n".join(out)


def save(name, title, subtitle, body):
    (OUT / name).write_text(svg(title, subtitle, body), encoding="utf-8")


# 1 overall architecture
b = []
b.append(band(110, 110, "用户与接入层"))
b.append(box(80, 145, 260, 55, "浏览器 / Web 控制台", "Vue 3 + Vite SPA"))
b.append(box(420, 145, 260, 55, "运维 CLI / OpenStack CLI", "kubectl / openstack"))
b.append(box(760, 145, 420, 55, "外部系统接入", "SCM / Webhook / 外部集群 / 物理主机"))
b.append(band(240, 150, "CloudOps 云管平台（K8s 命名空间 cloudops）"))
b.append(box(70, 280, 250, 80, "前端 SPA", "Hash 路由 · i18n · 主题"))
b.append(box(360, 280, 300, 80, "Python 标准库后端", "REST API · RBAC · 审计"))
b.append(box(700, 280, 250, 80, "主机 Agent", "9199 · 指标/日志/服务"))
b.append(box(990, 280, 200, 80, "后台采样线程", "30s 采样 · 归档"))
b.append(band(410, 150, "P 层：Kubernetes 容器平台（1 master + 2 worker）"))
b.append(box(80, 450, 220, 80, "控制面", "kube-apiserver / etcd\nscheduler / controller"))
b.append(box(340, 450, 220, 80, "网络与入口", "Flannel VXLAN\nCoreDNS / kube-proxy"))
b.append(box(600, 450, 220, 80, "工作负载", "Deployment / StatefulSet\nJob / DaemonSet"))
b.append(box(860, 450, 330, 80, "可观测性", "Prometheus · Alertmanager · Grafana"))
b.append(band(580, 130, "I 层：OpenStack Antelope All-in-One（openEuler 24.03）"))
b.append(box(70, 615, 180, 65, "Keystone", "身份认证", 16))
b.append(box(270, 615, 180, 65, "Nova / Placement", "计算与调度", 16))
b.append(box(470, 615, 180, 65, "Neutron / OVS", "网络与路由", 16))
b.append(box(670, 615, 180, 65, "Glance", "镜像服务", 16))
b.append(box(870, 615, 160, 65, "MariaDB", "RabbitMQ", 16))
b.append(box(1050, 615, 160, 65, "KVM / libvirt", "计算虚拟化", 16))
b.append(arrow(215, 360, 360, 320, "HTTPS/JSON"))
b.append(arrow(510, 360, 510, 450, "REST"))
b.append(arrow(700, 360, 700, 450, "kubeconfig"))
b.append(arrow(990, 360, 900, 360, "写入", True))
b.append(arrow(360, 530, 235, 615, "OpenStack API"))
save("fig-01-01-overall-architecture.svg", "图 1-1 CloudOps 一体化平台总体架构", "I 层 OpenStack、P 层 Kubernetes、S 层中间件与 CloudOps 管理面分层协作", "\n".join(b))

# 2 deployment topology
b = []
b.append(box(60, 120, 260, 95, "运维/控制主机", "192.168.43.5 · root\n仓库 scripts/ 与 platform/"))
b.append(box(60, 260, 260, 95, "物理主机 openEuler 24.03", "OpenStack AIO + 监控栈"))
b.append(box(60, 400, 260, 80, "外部访问入口", "浏览器 → 192.168.43.5:30888"))
b.append(box(420, 120, 250, 95, "provider 网络", "192.168.100.0/24\nOVS br-ex 扁平网络"))
b.append(box(420, 260, 250, 95, "浮动 IP 与端口映射", "FIP 192.168.100.150\n2223-2225 / 16443 / 30888"))
b.append(box(420, 400, 250, 95, "租户 VXLAN 网络", "10.0.0.0/24 · router\n虚拟机与 K8s 节点"))
b.append(box(800, 120, 390, 120, "Kubernetes 集群", "master 192.168.100.101 · worker1 .102 · worker2 .103\nPod CIDR 10.244.0.0/16 · Service 10.96.0.0/12"))
b.append(box(800, 280, 390, 95, "CloudOps 运行时", "Deployment cloudops-platform\nhostPath /opt/cloudops/{app,data}\nNodePort 30888 → 宿主 192.168.43.5:30888"))
b.append(box(800, 420, 390, 80, "主机 Agent", "systemd cloudops-agent\n0.0.0.0:9199 · X-Agent-Token"))
b.append(arrow(320, 168, 420, 168, "SSH/rsync"))
b.append(arrow(670, 168, 800, 168, "kubectl/API"))
b.append(arrow(670, 308, 800, 308, "NodePort 映射"))
b.append(arrow(670, 448, 800, 448, "Agent HTTP"))
b.append(arrow(190, 355, 420, 308, "API/监控"))
save("fig-02-01-deployment-topology.svg", "图 2-1 实验环境网络与部署拓扑", "控制主机、物理主机、provider/租户网络与 Kubernetes 集群的地址规划", "\n".join(b))

# 3 OpenStack architecture
b = []
b.append(box(480, 110, 320, 65, "Horizon / CLI / CloudOps", "统一 API 入口"))
b.append(box(480, 215, 320, 55, "Keystone", "认证 · 服务目录 · 项目/角色"))
comps = [("Nova", "计算实例"), ("Glance", "镜像"), ("Neutron", "网络"), ("Placement", "资源供给"), ("Cinder*", "块存储扩展")]
x = 70
for name, sub in comps:
    b.append(box(x, 330, 210, 80, name, sub, 18))
    b.append(arrow(640, 270, x + 105, 330))
    x += 240
b.append(box(180, 470, 380, 85, "消息队列 RabbitMQ", "RPC 异步任务 · 服务解耦"))
b.append(box(700, 470, 380, 85, "关系数据库 MariaDB", "服务状态 · 元数据 · API/Grants"))
b.append(box(180, 600, 900, 65, "虚拟化与网络数据面", "KVM/QEMU · libvirt · Linux Bridge/OVS · VXLAN · iptables NAT", 17))
for xx in (280, 520, 760, 1000):
    b.append(arrow(xx, 410, 380 if xx < 640 else 880, 470))
b.append(arrow(380, 555, 520, 600))
b.append(arrow(880, 555, 700, 600))
save("fig-03-01-openstack-architecture.svg", "图 3-1 OpenStack 核心组件调用关系", "API 服务通过 Keystone 认证、通过消息队列与数据库协作，最终落到虚拟化与网络数据面", "\n".join(b))

# 4 OVS path
b = []
b.append(box(40, 300, 170, 80, "虚拟机 eth0", "192.168.100.x", 16))
b.append(box(260, 290, 230, 100, "linux bridge / tap", "qvo · qbr · qvb\n安全组过滤"))
b.append(box(550, 270, 240, 140, "OVS 集成网桥 br-int", "VXLAN 隧道端点\n流表规则 · 租户隔离"))
b.append(box(850, 270, 170, 140, "OVS br-ex", "provider 网桥\n隧道对端", 17))
b.append(box(1080, 300, 150, 80, "外部网络", "192.168.43.0/24", 16))
b.append(box(470, 530, 380, 70, "外部 router 命名空间", "iptables SNAT/DNAT · 浮动 IP"))
b.append(path_line([(210, 340), (260, 340)]))
b.append(path_line([(490, 340), (550, 340)]))
b.append(path_line([(790, 340), (850, 340)]))
b.append(path_line([(1020, 340), (1080, 340)]))
b.append(arrow(670, 410, 660, 530, "路由/SNAT"))
b.append(arrow(670, 530, 670, 410, "FIP DNAT"))
b.append(box(70, 110, 1140, 100, "数据包关键路径", "VM → tap → linux bridge(安全组) → br-int → br-ex/隧道 → 物理网络；浮动 IP 与 NAT 在 qrouter 命名空间完成", 17))
save("fig-04-01-ovs-network-path.svg", "图 4-1 Open vSwitch 虚拟机网络数据包路径", "从实例网卡到 provider 网络及浮动 IP NAT 的典型转发链路", "\n".join(b))

# 5 K8s architecture
b = []
b.append(band(110, 120, "控制面（master 192.168.100.101）"))
b.append(box(70, 150, 220, 60, "kubectl / Dashboard", "API 客户端"))
b.append(box(340, 150, 220, 60, "kube-apiserver", "认证/REST/准入"))
b.append(box(610, 150, 180, 60, "etcd", "集群状态"))
b.append(box(840, 150, 180, 60, "scheduler", "调度决策"))
b.append(box(1070, 150, 160, 60, "controller-manager", "控制器循环", 15))
b.append(arrow(560, 180, 610, 180, "持久化"))
b.append(band(270, 280, "工作节点（worker1 / worker2）"))
b.append(box(70, 320, 210, 80, "kubelet", "Pod 生命周期", 17))
b.append(box(320, 320, 210, 80, "containerd", "镜像与容器运行时", 16))
b.append(box(570, 320, 210, 80, "kube-proxy", "Service iptables/IPVS", 15))
b.append(box(820, 320, 200, 80, "Flannel", "VXLAN Pod 网络", 17))
b.append(box(1060, 320, 160, 80, "CoreDNS", "服务发现", 17))
b.append(box(240, 445, 800, 70, "业务工作负载", "Deployment · StatefulSet · DaemonSet · Job · Service · ConfigMap/Secret"))
for xx in (175, 425, 675, 920):
    b.append(arrow(xx, 210, xx, 320, "watch" if xx in (175, 425) else "同步"))
save("fig-05-01-kubernetes-architecture.svg", "图 5-1 Kubernetes 集群控制面与工作节点架构", "声明式 API、调度器、控制器与节点组件共同驱动期望状态收敛", "\n".join(b))

# 6 Prometheus observability
b = []
b.append(box(60, 150, 230, 95, "采集目标 Targets", "node_exporter · openstack-exporter\nblackbox · kube-state-metrics", 16))
b.append(box(380, 140, 260, 115, "Prometheus Server", "scrape → TSDB → rule eval\nPull 模型 · 时间序列存储", 16))
b.append(box(730, 130, 220, 80, "Alertmanager", "分组 · 抑制 · 静默 · 路由"))
b.append(box(1010, 130, 200, 80, "通知渠道", "Email · Webhook"))
b.append(box(360, 330, 300, 95, "Grafana", "仪表盘 · 多数据源 · 变量", 17))
b.append(box(730, 330, 460, 95, "CloudOps 监控中心", "平台自身监控 layers / 外部接入 external\n采样趋势 · 告警历史 · 事件归档", 16))
b.append(box(360, 500, 300, 80, "PromQL 查询", "api/v1/query · query_range", 16))
b.append(box(730, 500, 460, 80, "Alertmanager API", "/api/v1/alerts · /api/v1/silences", 16))
b.append(arrow(290, 198, 380, 198, "HTTP pull"))
b.append(arrow(640, 180, 730, 170, "告警规则"))
b.append(arrow(950, 170, 1010, 170, "通知"))
b.append(arrow(510, 235, 510, 330, "数据源"))
b.append(arrow(640, 225, 760, 330, "查询/接收告警"))
b.append(arrow(200, 245, 420, 500, "指标暴露"))
b.append(arrow(900, 425, 900, 500, "轮询/静默"))
save("fig-06-01-prometheus-observability.svg", "图 6-1 Prometheus 可观测性体系", "采集、存储、查询、告警与可视化链路，以及 CloudOps 的聚合方式", "\n".join(b))

# 7 CloudOps backend architecture
b = []
b.append(box(40, 120, 260, 560, "前端与外部调用", "浏览器 SPA\nOpenStack/K8s CLI\n外部监控目标", 16, True))
b.append(box(350, 140, 320, 100, "HTTP 入口层", "ThreadingHTTPServer\n@route 正则路由\n静态资源托管", 16))
b.append(box(350, 280, 320, 100, "横切能力", "Bearer 会话 · RBAC\n统一响应 · ApiError\n审计/脱敏", 16))
b.append(box(350, 420, 320, 100, "业务服务层", "Iaas/Paas/Saas · AppStore\nServices · Pipelines · DevOps\nMonitor · Hosts", 15))
b.append(box(720, 140, 240, 100, "外部客户端", "os_client · k8s_client\nprom_client · agent_client", 15))
b.append(box(720, 280, 240, 100, "存储与配置", "store.py 双后端\nsettings/config_center\nsampler 后台线程", 15))
b.append(box(720, 420, 240, 120, "持久化", "SQLite /data/platform.db\nMariaDB cloudops\nsettings 本地 SQLite", 15))
b.append(box(1010, 140, 220, 100, "OpenStack", "Keystone/Nova\nNeutron/Glance", 16))
b.append(box(1010, 280, 220, 100, "Kubernetes", "API Server\n多集群 kubeconfig", 16))
b.append(box(1010, 420, 220, 100, "主机 Agent", "9199 REST\n指标/日志/服务", 16))
b.append(box(1010, 560, 220, 80, "Prometheus", "PromQL / Alertmanager", 15))
b.append(arrow(300, 190, 350, 190, "HTTP"))
b.append(arrow(510, 240, 510, 280))
b.append(arrow(510, 380, 510, 420))
b.append(arrow(670, 470, 720, 470, "DAO/HTTP"))
b.append(arrow(840, 240, 1010, 190, "REST"))
b.append(arrow(840, 330, 1010, 330, "REST"))
b.append(arrow(720, 470, 1010, 470, "Agent"))
b.append(arrow(720, 330, 1010, 600, "PromQL"))
save("fig-07-01-cloudops-architecture.svg", "图 7-1 CloudOps 后端分层架构", "标准库 HTTP 服务、业务层、外部客户端与双后端存储的依赖关系", "\n".join(b))

# 8 monitor layers
b = []
b.append(box(60, 120, 520, 240, "平台自身监控 /api/monitor/layers", "", 18))
b.append(rlist(90, 175, ["I 层：OpenStack 服务健康与实例/网络指标", "P 层：K8s 节点、Pod、Deployment 与 Warning 事件", "S 层：MariaDB/RabbitMQ/Memcached/OVS", "平台服务与默认主机", "Prometheus 目标状态"], 36, 15))
b.append(box(680, 120, 540, 240, "外部接入监控 /api/monitor/external", "", 18))
b.append(rlist(710, 175, ["纳管的外部物理主机（Agent/SSH）", "服务订阅实例：数据库、缓存、MQ、Web", "并发实时探测 TCP/HTTP/Redis 等协议", "状态：online / offline / disabled", "与平台默认主机隔离，避免数据混淆"], 36, 15))
b.append(box(60, 430, 520, 160, "外部服务发现", "按类型 + host:port 去重\n默认端口探测 · 标记 imported\n支持批量 CSV 导入"))
b.append(box(680, 430, 540, 160, "告警与历史", "Alertmanager 活跃告警\nmetric_samples 趋势采样\nalert_history 告警历史\nk8s_event_history 事件归档", 17))
b.append(arrow(320, 360, 320, 430, "发现/探测"))
b.append(arrow(950, 360, 950, 430, "告警/历史"))
save("fig-08-01-monitor-layers.svg", "图 8-1 CloudOps 监控分层：平台自身与外部接入", "两条监控链路边界清晰、数据来源独立、统一在监控总览中呈现", "\n".join(b))

# 9 event persistence flow
b = []
b.append(box(40, 130, 230, 95, "Kubernetes Events", "默认 TTL 约 1 小时\n按 namespace 分布", 16))
b.append(box(350, 130, 250, 95, "实时 API 抓取", "events(limit=300)\n/api/k8s/events 查询时触发", 16))
b.append(box(700, 130, 250, 95, "聚合与去重", "MD5(namespace|object|reason|message)\ncount 取最大 · last_seen 取新", 16))
b.append(box(1030, 130, 200, 95, "k8s_event_history", "event_key 主键\n保留 7 天可配置", 16))
b.append(box(350, 330, 250, 95, "sampler 采样线程", "每 30 秒执行\n每小时清理过期记录", 16))
b.append(box(700, 330, 250, 95, "合并查询接口", "优先历史表\n空/失败回退实时表", 16))
b.append(box(1030, 330, 200, 95, "CloudOps 展示", "事件页筛选/搜索\n监控 Warning 事件卡", 16))
b.append(box(350, 530, 880, 90, "设计价值", "突破 K8s Event 短 TTL 限制；发布、扩缩容、重启期间的异常事件可回看，支撑告警复盘与审计取证", 17))
b.append(arrow(270, 177, 350, 177, "GET"))
b.append(arrow(600, 177, 700, 177, "归一化"))
b.append(arrow(950, 177, 1030, 177, "UPSERT"))
b.append(arrow(475, 225, 475, 330, "30s"))
b.append(arrow(600, 377, 700, 377))
b.append(arrow(950, 377, 1030, 377))
b.append(arrow(1130, 225, 1130, 330, "SQL 查询"))
save("fig-09-01-event-persistence-flow.svg", "图 9-1 Kubernetes Event 持久化与合并查询流程", "实时接口与后台采样双通道归档，MD5 事件键聚合，API 优先返回历史记录", "\n".join(b))

# 10 service discovery flow
b = []
b.append(box(50, 130, 220, 95, "服务目录", "数据库/缓存/MQ/Web\n微服务全家桶", 16))
b.append(box(350, 130, 250, 95, "默认端口探测", "3306 5432 6379 5672 11211\n9092 8848 2181 8091 80", 14))
b.append(box(700, 130, 250, 95, "纳管物理主机 / Agent", "并发执行\nTCP/HTTP/Redis 探测", 15))
b.append(box(1030, 130, 200, 95, "发现结果", "type + host:port 去重\nimported 标记", 15))
b.append(box(350, 330, 250, 95, "单条导入", "POST /api/services/instances\n绑定凭据与连接参数", 15))
b.append(box(700, 330, 250, 95, "批量 CSV 导入", "预校验 · 逐行处理\n错误行汇总反馈", 15))
b.append(box(1030, 330, 200, 95, "外部监控联动", "online/offline/disabled\n实时探测与告警", 15))
b.append(box(350, 530, 880, 90, "使用价值", "将已部署但难以管理的中间件自动纳入服务目录和服务订阅，形成部署—发现—监控—告警闭环", 17))
b.append(arrow(270, 177, 350, 177, "遍历"))
b.append(arrow(600, 177, 700, 177, "探测"))
b.append(arrow(950, 177, 1030, 177, "汇总"))
b.append(arrow(640, 420, 640, 480, "导入"))
b.append(arrow(950, 377, 1030, 377, "监控"))
save("fig-10-01-service-discovery-flow.svg", "图 10-1 服务自动发现、批量导入与监控联动流程", "以默认端口扫描与协议探测发现中间件，经去重和导入纳入统一服务订阅", "\n".join(b))

# 11 pipeline engine
b = []
b.append(box(50, 130, 240, 100, "流水线定义", "名称 · 类型 · 变量\n步骤列表 · 审批/触发", 16))
b.append(box(360, 130, 260, 100, "执行引擎 pipelines.py", "创建 pipeline_run\n顺序/并行执行步骤", 16))
b.append(box(690, 130, 250, 100, "部署包 bundles.py", "YAML/Helm TGZ/ZIP\n安全命名 · 模板渲染", 16))
b.append(box(1010, 130, 220, 100, "目标环境", "K8s 多集群\n命名空间/工作负载", 16))
b.append(box(360, 330, 260, 100, "状态机", "pending → running\nsuccess / failed / rolled_back", 15))
b.append(box(690, 330, 250, 100, "版本与回滚", "app_versions\n快照 · 一键回滚", 16))
b.append(box(1010, 330, 220, 100, "DevOps 构建", "scm_repos · builds\nkaniko Job", 16))
b.append(box(360, 530, 870, 90, "工程化要点", "执行记录、步骤日志、失败重试、审计留痕；升级流水线与部署流水线复用版本快照实现可追溯发布", 17))
b.append(arrow(290, 180, 360, 180, "触发"))
b.append(arrow(620, 180, 690, 180, "渲染"))
b.append(arrow(940, 180, 1010, 180, "apply"))
b.append(arrow(490, 230, 490, 330, "状态"))
b.append(arrow(620, 380, 690, 380, "记录"))
b.append(arrow(940, 380, 1010, 380, "镜像"))
save("fig-11-01-pipeline-engine.svg", "图 11-1 部署/升级流水线与 DevOps 构建引擎", "流水线定义、执行状态机、部署包渲染、版本快照与回滚的协作关系", "\n".join(b))

# 12 frontend architecture
b = []
b.append(box(50, 130, 250, 120, "入口与 Shell", "main.js · App.vue\n侧边栏/顶栏/路由出口\n全局告警轮询 15s", 16))
b.append(box(380, 130, 250, 120, "路由层", "router.js\nHash 路由 · meta 分组\n登录守卫", 16))
b.append(box(710, 130, 250, 120, "API 层", "api.js fetch 封装\nBearer Token · Toast\n上传下载 · 401 跳转", 16))
b.append(box(1040, 130, 190, 170, "后端 /api", "统一响应\n{code,data,msg}", 16))
b.append(box(50, 340, 250, 150, "视图层", "28 个业务页面\nscript setup\nuseAutoRefresh", 16))
b.append(box(380, 340, 250, 150, "组件层", "DataTable · Modal\nLineChart · Gauge\nBadge · Pager · ToastHost", 15))
b.append(box(710, 340, 250, 150, "横切能力", "branding.js 品牌\ni18n.js DOM 翻译\nsound.js 提示音\ntheme CSS Variables", 15))
b.append(box(50, 560, 1180, 80, "构建与发布", "Vite 6 构建 → dist/assets + index.html → 上传 master /opt/cloudops/app/frontend/dist → Python 后端静态托管", 17))
b.append(arrow(300, 190, 380, 190))
b.append(arrow(630, 190, 710, 190))
b.append(arrow(960, 190, 1040, 190))
b.append(arrow(175, 250, 175, 340))
b.append(arrow(505, 250, 505, 340))
b.append(arrow(835, 250, 835, 340))
save("fig-12-01-frontend-architecture.svg", "图 12-1 CloudOps 前端工程架构", "Vue 3 单页应用的入口、路由、API、视图、组件与横切能力分层", "\n".join(b))

print("generated", len(list(OUT.glob("*.svg"))), "svg figures")
