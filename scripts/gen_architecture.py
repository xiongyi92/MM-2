# -*- coding: utf-8 -*-
"""生成 OpenStack + Kubernetes 部署架构图（PNG）。
用法: python gen_architecture.py [输出路径]
"""
import sys
from PIL import Image, ImageDraw, ImageFont

S = 2  # 超采样倍数
W, H = 1900, 1360

BG = "#F4F6FB"
TEXT = "#111827"
MUTED = "#64748B"
LINE = "#475569"

FONT_DIR = "C:/Windows/Fonts/"
FONT_FILES = {
    "r": FONT_DIR + "msyh.ttc",
    "b": FONT_DIR + "msyhbd.ttc",
    "m": FONT_DIR + "consola.ttf",
    "mb": FONT_DIR + "consolab.ttf",
}

img = Image.new("RGB", (W * S, H * S), BG)
d = ImageDraw.Draw(img)
_fcache = {}


def font(kind, size):
    key = (kind, size)
    if key not in _fcache:
        _fcache[key] = ImageFont.truetype(FONT_FILES[kind], int(round(size * S)))
    return _fcache[key]


def text(x, y, s, kind="r", size=16, fill=TEXT, anchor="lm", maxw=None):
    f = font(kind, size)
    if maxw is not None:
        w = d.textlength(s, font=f) / S
        if w > maxw:
            print(f"[WARN] text overflow {w:.0f}>{maxw}: {s}")
    d.text((x * S, y * S), s, font=f, fill=fill, anchor=anchor)
    return d.textlength(s, font=f) / S


def tw(s, kind="r", size=16):
    return d.textlength(s, font=font(kind, size)) / S


def box(x, y, w, h, fill, outline=None, radius=12, width=1.5):
    d.rounded_rectangle(
        [x * S, y * S, (x + w) * S, (y + h) * S],
        radius=radius * S,
        fill=fill,
        outline=outline,
        width=max(1, int(round(width * S))),
    )


def hline(x0, x1, y, color="#E2E8F0", width=1.2):
    d.line([(x0 * S, y * S), (x1 * S, y * S)], fill=color, width=max(1, int(width * S)))


def arrow_down(x, y0, y1, color=LINE, width=2.6, both=False):
    w = max(1, int(width * S))
    top = y0 + (9 if both else 0)
    bot = y1 - 9
    d.line([(x * S, top * S), (x * S, bot * S)], fill=color, width=w)
    d.polygon([((x - 7) * S, (y1 - 12) * S), ((x + 7) * S, (y1 - 12) * S), (x * S, y1 * S)], fill=color)
    if both:
        d.polygon([((x - 7) * S, (y0 + 12) * S), ((x + 7) * S, (y0 + 12) * S), (x * S, y0 * S)], fill=color)


def chip(x, y, w, h, title, sub, fill, border, tcolor, subcolor, tsize=15, ssize=12.5):
    box(x, y, w, h, fill, border, radius=9, width=1.2)
    if sub:
        text(x + 14, y + h / 2 - 9, title, "b", tsize, tcolor, "lm", maxw=w - 26)
        text(x + 14, y + h / 2 + 10, sub, "r", ssize, subcolor, "lm", maxw=w - 26)
    else:
        text(x + 14, y + h / 2, title, "b", tsize, tcolor, "lm", maxw=w - 26)


def pill(x_right, y, label, fill, fg, size=12, h=24):
    w = tw(label, "b", size) + 20
    box(x_right - w, y - h / 2, w, h, fill, None, radius=h / 2)
    text(x_right - w / 2, y, label, "b", size, fg, "mm")
    return w


# ============ 标题 ============
text(60, 46, "OpenStack 单机 + Kubernetes 集群 部署架构", "b", 38, "#0F172A")
text(60, 92, "openEuler 24.03 LTS-SP2 · 4 vCPU / 15 GB · VMware 虚拟机（无 KVM，QEMU TCG 模拟）· 物理主机 192.168.43.5", "r", 17.5, MUTED)
box(1566, 32, 274, 42, "#E0E7FF", None, radius=21)
text(1566 + 137, 53, "单机 All-in-One 部署", "b", 15, "#3730A3", "mm")

# ============ 本地管理机 ============
box(60, 126, 1780, 120, "#FFFFFF", "#CBD5E1", radius=16)
text(84, 150, "本地 Windows 管理机", "b", 19, TEXT)
text(84 + tw("本地 Windows 管理机", "b", 19) + 16, 151, "kubectl / 浏览器 / SSH 客户端", "r", 14.5, MUTED)

cw, cy, ch = 560, 172, 54
chip(84, cy, cw, ch, "kubectl  →  k8s-admin-local.conf", "server https://192.168.43.5:16443 · tls-server-name 192.168.100.101", "#FFFFFF", "#BFDBFE", "#1E40AF", "#64748B", 15, 12.5)
chip(660, cy, cw, ch, "浏览器", "Horizon :80 · Grafana :3000 · Prometheus :9090 · Alertmanager :9093", "#FFFFFF", "#BFDBFE", "#1E40AF", "#64748B", 15, 12.5)
chip(1236, cy, 580, ch, "SSH  →  192.168.43.5 :2223 / :2224 / :2225", "k8s_key（ed25519）· root@k8s-master / worker1 / worker2", "#FFFFFF", "#BFDBFE", "#1E40AF", "#64748B", 15, 12.5)

# ============ 访问通道箭头 ============
for x, label in (
    (300, "① 集群 API 16443→6443 · NodePort 30080→30080"),
    (860, "② 控制台/监控 :80 · :3000 · :9090 · :9093"),
    (1420, "③ SSH 2223/2224/2225 → 节点 22"),
):
    arrow_down(x, 246, 300, both=True)
    text(x + 18, 273, label, "r", 14, LINE, "lm", maxw=520)

# ============ 物理主机 ============
box(60, 300, 1780, 468, "#FFFFFF", "#2563EB", radius=18, width=2.2)
text(88, 329, "物理主机 · OpenStack 控制节点 + 监控节点", "b", 21, "#1E3A8A")
text(1812, 330, "ens33 192.168.43.5/24 · firewalld 关闭 · SELinux permissive", "r", 14.5, MUTED, "rm")

# -- OpenStack 控制面 --
box(88, 360, 880, 142, "#EFF6FF", "#93C5FD", radius=12)
text(106, 383, "OpenStack Antelope（2023.1）控制面", "b", 16, "#1E40AF")
os_chips = [
    ("Keystone", "5000 · 认证 / Token"),
    ("Nova", "8774/8775 · 计算调度"),
    ("Neutron", "9696 · 网络 / 端口"),
    ("Glance", "9292 · 镜像服务"),
    ("Placement", "8778 · 资源库存"),
    ("Horizon", "80 · Web 控制台"),
]
for i, (t, s) in enumerate(os_chips):
    r, c = divmod(i, 3)
    chip(106 + c * 282, 398 + r * 54, 268, 44, t, s, "#FFFFFF", "#BFDBFE", "#1E3A8A", "#64748B", 14.5, 12)

# -- 中间件 --
box(988, 360, 824, 142, "#F0FDF4", "#86EFAC", radius=12)
text(1006, 383, "基础中间件", "b", 16, "#166534")
mw_chips = [
    ("MariaDB", "3306 · Keystone / Nova / Neutron 元数据"),
    ("RabbitMQ", "5672 · Nova / Neutron / Keystone 消息总线"),
    ("Memcached", "11211 · Keystone Token 缓存"),
    ("Open vSwitch", "br-int / br-ex · 租户 VXLAN 与 provider 桥接"),
]
for i, (t, s) in enumerate(mw_chips):
    r, c = divmod(i, 2)
    chip(1006 + c * 400, 398 + r * 54, 386, 44, t, s, "#FFFFFF", "#BBF7D0", "#166534", "#64748B", 14.5, 12)

# -- 监控栈 --
box(88, 516, 880, 142, "#FFF7ED", "#FDBA74", radius=12)
text(106, 539, "Prometheus 监控栈（systemd 自启 · 10 条告警规则）", "b", 16, "#9A3412")
mon_chips = [
    ("Prometheus", "9090 · 指标采集 / 存储"),
    ("Alertmanager", "9093 · 告警路由（仅接收）"),
    ("Grafana", "3000 · 仪表盘 ×2"),
    ("openstack-exporter", "9180 · OpenStack 85 条指标"),
    ("node_exporter", "9100 · 主机 CPU/内存/磁盘"),
    ("blackbox_exporter", "9115 · 14 个端点 HTTP/OVSDB 探测"),
]
for i, (t, s) in enumerate(mon_chips):
    r, c = divmod(i, 3)
    chip(106 + c * 282, 554 + r * 54, 268, 44, t, s, "#FFFFFF", "#FED7AA", "#9A3412", "#64748B", 14.5, 11.5)

# -- 主机入口 / 端口映射 --
box(988, 516, 824, 142, "#FAF5FF", "#D8B4FE", radius=12)
text(1006, 539, "主机入口 · fip-nat.sh（iptables DNAT/SNAT + OUTPUT）", "b", 15, "#6B21A8")
for i, s in enumerate([
    "2223 / 2224 / 2225  →  192.168.100.101 / 102 / 103 : 22",
    "16443 → 192.168.100.101:6443      30080 → 192.168.100.101:30080",
    "2222 → test-vm（浮动 IP 192.168.100.150）: 22",
    "规则持久化 /etc/openstack-fip-nat.rules · ovs-provider.service 开机重放",
]):
    text(1006, 566 + i * 24, s, "r", 14 if i < 3 else 13.5, "#4C1D95" if i < 3 else "#64748B", "lm", maxw=800)

# -- 存储与内存 --
box(88, 674, 1724, 68, "#F8FAFC", "#CBD5E1", radius=10)
text(106, 693, "存储与内存", "b", 14.5, "#334155")
text(106, 719, "/var/lib/nova/instances、/var/lib/glance/images → bind mount 至 /data（fstab 持久化）  ·  /swapfile 4 GB（swap 共 6 GB，缓解 3 台 QEMU 内存压力）  ·  cpu/disk_allocation_ratio = 4.0 / 3.0", "r", 13.5, "#475569", "lm", maxw=1690)

# ============ 虚拟网络 ============
for x in (313, 779, 1245, 1649):
    arrow_down(x, 768, 800, both=True)

box(60, 800, 1780, 86, "#EEF2FF", "#A5B4FC", radius=14)
text(84, 833, "虚拟网络", "b", 17, "#3730A3")
text(84, 858, "OVS + Neutron", "r", 12.5, "#6366F1")
net_chips = [
    ("ens33 · 192.168.43.5/24", "物理出口（VMware 虚拟网卡）"),
    ("br-ex · provider 192.168.100.0/24", "OVS 网桥 · 虚拟机直连 flat 网络"),
    ("租户网络 VXLAN 10.0.0.0/24", "router + DHCP · test-vm 10.0.0.89"),
    ("浮动 IP 192.168.100.150", "DNAT ↔ test-vm · fip-nat.sh 维护"),
]
for i, (t, s) in enumerate(net_chips):
    chip(180 + i * 408, 816, 396, 54, t, s, "#FFFFFF", "#C7D2FE", "#312E81", "#64748B", 13.5, 12)

# ============ 虚拟机层 ============
for x in (313, 779, 1245, 1649):
    arrow_down(x, 886, 912, both=True)

box(60, 912, 1780, 352, "#FFFDF5", "#FCD34D", radius=16, width=1.8)
text(88, 938, "OpenStack 虚拟机 · mm-2 项目 · ubuntu-24.04-cloud 镜像 · k8s.node flavor（2 vCPU / 2 GB / 20 GB）· cloud-init + config-drive 注入", "b", 15.5, "#92400E")

nodes = [
    ("k8s-master", "control-plane", "#6D28D9", "#EDE9FE", "192.168.100.101", [
        "kube-apiserver :6443 · etcd · scheduler",
        "controller-manager · kubelet · kube-proxy",
        "containerd 2.2.1 · flannel pod · CoreDNS ×2",
        "标签 role=master · 同时是 kubectl 入口",
    ]),
    ("k8s-worker1", "worker", "#0F766E", "#CCFBF1", "192.168.100.102", [
        "kubelet · kube-proxy · containerd 2.2.1",
        "flannel pod（VXLAN 10.244.0.0/16）",
        "web pod（nginx:alpine，NodePort 30080）",
        "标签 role=worker",
    ]),
    ("k8s-worker2", "worker", "#0F766E", "#CCFBF1", "192.168.100.103", [
        "kubelet · kube-proxy · containerd 2.2.1",
        "flannel pod（VXLAN 10.244.0.0/16）",
        "web pod（nginx:alpine，NodePort 30080）",
        "标签 role=worker",
    ]),
    ("test-vm", "cirros 0.6.2", "#475569", "#E2E8F0", "10.0.0.89 · FIP 192.168.100.150", [
        "租户网络 VXLAN 10.0.0.0/24",
        "浮动 IP 192.168.100.150",
        "SSH：192.168.43.5:2222",
        "原始测试实例",
    ]),
]
xs = [88, 554, 1020, 1486]
ws = [450, 450, 450, 326]
for (name, role, accent, pill_bg, ip, bullets), x, w in zip(nodes, xs, ws):
    box(x, 960, w, 222, "#FFFFFF", "#FBBF24", radius=12, width=1.4)
    text(x + 18, 986, name, "b", 20, accent, "lm")
    pill(x + w - 16, 986, role, pill_bg, accent, 11.5, 24)
    text(x + 18, 1018, ip + (" · 2C / 2 GB / 20 GB" if w > 400 else ""), "r", 13.5, MUTED, "lm", maxw=w - 36)
    hline(x + 18, x + w - 18, 1038, "#E2E8F0", 1.2)
    for j, b in enumerate(bullets):
        yy = 1058 + j * 27
        d.ellipse([((x + 20) * S, (yy - 3) * S), ((x + 26) * S, (yy + 3) * S)], fill=accent)
        text(x + 36, yy, b, "r", 14.5, "#334155", "lm", maxw=w - 54)

# -- 集群信息条 --
box(88, 1196, 1724, 52, "#FEF3C7", "#FDE68A", radius=10)
text(950, 1222, "Kubernetes v1.30.14 · containerd 2.2.1 · Flannel v0.25.5（Pod CIDR 10.244.0.0/16）· CoreDNS ×2 · Service NodePort 30080 → web（nginx:alpine ×2，运行于 worker1 / worker2）", "r", 15, "#78350F", "mm", maxw=1690)

# ============ 脚注 ============
text(60, 1296, "说明：① 宿主机无 /dev/kvm，3 台节点以 QEMU TCG 纯软件模拟运行，功能完整但性能较低；② 虚拟机由 OpenStack 管理，宿主机重启后 resume_guests_state_on_host_boot=True 自动拉起；", "r", 13.5, MUTED, "lm", maxw=1790)
text(60, 1324, "③ admin 环境变量由 /etc/profile.d/openstack-admin.sh 自动加载，kubectl 通过 /etc/profile.d/k8s.sh 指向 /root/kubeconfig；④ 完整步骤见《K8s集群部署说明.md》与 deploy-k8s-openstack.sh。", "r", 13.5, MUTED, "lm", maxw=1790)

out = sys.argv[1] if len(sys.argv) > 1 else "OpenStack-K8s部署架构.png"
img.save(out, "PNG", optimize=True)
print("saved", out, img.size)
