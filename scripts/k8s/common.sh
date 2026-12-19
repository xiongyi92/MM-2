#!/bin/bash
# K8s 节点通用初始化：DNS、内核模块、containerd、kubelet/kubeadm/kubectl（Ubuntu 24.04）
set -euo pipefail

echo "=== [1/6] DNS"
mkdir -p /etc/systemd/resolved.conf.d
printf '[Resolve]\nDNS=223.5.5.5 8.8.8.8 114.114.114.114\nFallbackDNS=223.6.6.6\n' > /etc/systemd/resolved.conf.d/dns.conf
systemctl restart systemd-resolved
sleep 1
getent hosts mirrors.aliyun.com >/dev/null || { echo "DNS 解析失败"; exit 1; }

echo "=== [2/6] hosts / swap / sysctl"
cat > /etc/hosts <<'EOF'
127.0.0.1 localhost
192.168.100.101 k8s-master
192.168.100.102 k8s-worker1
192.168.100.103 k8s-worker2
EOF
swapoff -a || true
sed -i '/swap/d' /etc/fstab
modprobe overlay
modprobe br_netfilter
sysctl --system >/dev/null
systemctl disable --now ufw 2>/dev/null || true

echo "=== [3/6] apt update & base packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y apt-transport-https ca-certificates curl gnupg containerd

echo "=== [4/6] containerd config"
mkdir -p /etc/containerd
containerd config default > /etc/containerd/config.toml
python3 - <<'PY'
import re
p = '/etc/containerd/config.toml'
s = open(p).read()
s = s.replace('SystemdCgroup = false', 'SystemdCgroup = true')
s = re.sub(r'sandbox_image = ".*"', 'sandbox_image = "registry.aliyuncs.com/google_containers/pause:3.9"', s)
key = '[plugins."io.containerd.grpc.v1.cri".registry.mirrors]'
add = ('\n  [plugins."io.containerd.grpc.v1.cri".registry.mirrors."docker.io"]'
       '\n    endpoint = ["https://docker.m.daocloud.io", "https://docker.1ms.run"]')
if 'registry.mirrors."docker.io"' not in s:
    if key in s:
        s = s.replace(key, key + add, 1)
    else:
        s += '\n' + key + add + '\n'
open(p, 'w').write(s)
PY
systemctl enable containerd
systemctl restart containerd

echo "=== [5/6] kubernetes repo & packages"
mkdir -p /etc/apt/keyrings
curl -fsSL https://mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/Release.key \
  | gpg --dearmor --yes -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg
echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://mirrors.aliyun.com/kubernetes-new/core/stable/v1.30/deb/ /" \
  > /etc/apt/sources.list.d/kubernetes.list
apt-get update -y
apt-get install -y kubelet kubeadm kubectl
apt-mark hold kubelet kubeadm kubectl
systemctl enable kubelet

echo "=== [6/6] done"
hostname
kubeadm version -o short
crictl --version || true
