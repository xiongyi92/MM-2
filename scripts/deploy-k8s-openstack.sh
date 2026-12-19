#!/bin/bash
# =============================================================================
# deploy-k8s-openstack.sh
# 在 openEuler 24.03 LTS SP2 单机 OpenStack (Antelope) 上：
#   1) 为 mm-2 项目创建 3 台 K8s 节点虚拟机（1 master + 2 worker，直连 provider 网络）
#   2) 部署 Kubernetes v1.30（kubeadm + containerd + Flannel）
# 前置：OpenStack 已部署且 /root/admin-openrc 可用；/root/.ssh/id_rsa 存在；
#       主机可访问 mirrors.huaweicloud.com / mirrors.aliyun.com / gh-proxy.com
# 用法：bash deploy-k8s-openstack.sh
# =============================================================================
set -euo pipefail
export OS_PROJECT_NAME=mm-2

NET_NAME=provider
IMAGE_NAME=ubuntu-24.04-cloud
IMAGE_URL="https://mirrors.huaweicloud.com/ubuntu-cloud-images/noble/current/noble-server-cloudimg-amd64.img"
FLAVOR_NAME=k8s.node
K8S_REPO="registry.aliyuncs.com/google_containers"
K8S_MINOR="v1.30"
NODES=("k8s-master:192.168.100.101" "k8s-worker1:192.168.100.102" "k8s-worker2:192.168.100.103")
SSH_KEY=/root/.ssh/id_rsa
SSH_OPTS="-i ${SSH_KEY} -o StrictHostKeyChecking=no -o ConnectTimeout=8 -o BatchMode=yes"
WORKDIR=/root/k8s

log()  { echo -e "\n\033[1;32m[$(date +%H:%M:%S)] $*\033[0m"; }
warn() { echo -e "\033[1;33m[WARN] $*\033[0m"; }

# -----------------------------------------------------------------------------
log "Step 0/9 环境检查"
# -----------------------------------------------------------------------------
command -v openstack >/dev/null || { echo "缺少 openstack CLI"; exit 1; }
[ -f /root/admin-openrc ] && source /root/admin-openrc
export OS_PROJECT_NAME=mm-2
openstack token issue >/dev/null 2>&1 || { echo "OpenStack 认证失败，请检查 admin-openrc"; exit 1; }
[ -f "$SSH_KEY" ] || ssh-keygen -t rsa -N "" -f "$SSH_KEY" -q
NET_ID=$(openstack network show "$NET_NAME" -f value -c id)
echo "provider network id: $NET_ID"

# -----------------------------------------------------------------------------
log "Step 1/9 存储空间检查（/var 分区不足时把 nova/glance 数据目录迁到 /data 并 bind mount）"
# -----------------------------------------------------------------------------
if ! mountpoint -q /var/lib/nova/instances; then
  VAR_AVAIL_GB=$(df -BG --output=avail /var | tail -1 | tr -dc '0-9')
  if [ "${VAR_AVAIL_GB:-0}" -lt 15 ]; then
    echo "/var 可用 ${VAR_AVAIL_GB}G，迁移到 /data（/ 分区）..."
    mkdir -p /data/nova-instances /data/glance-images
    # 迁移前关闭运行中的实例，迁移后再恢复
    RUNNING=$(openstack server list --all-projects --status ACTIVE -f value -c Name || true)
    for s in $RUNNING; do openstack server stop "$s" || true; done
    for i in $(seq 1 30); do
      [ -z "$(openstack server list --all-projects --status ACTIVE -f value -c Name || true)" ] && break
      sleep 2
    done
    systemctl stop openstack-nova-compute openstack-glance-api || true
    cp -a /var/lib/nova/instances/. /data/nova-instances/
    diff -r /var/lib/nova/instances /data/nova-instances
    chown nova:nova /data/nova-instances
    mv /var/lib/nova/instances /var/lib/nova/instances.bak
    mkdir -p /var/lib/nova/instances
    mount --bind /data/nova-instances /var/lib/nova/instances
    cp -a /var/lib/glance/images/. /data/glance-images/
    diff -r /var/lib/glance/images /data/glance-images
    chown glance:glance /data/glance-images
    mv /var/lib/glance/images /var/lib/glance/images.bak
    mkdir -p /var/lib/glance/images
    mount --bind /data/glance-images /var/lib/glance/images
    grep -q '^/data/nova-instances ' /etc/fstab || echo '/data/nova-instances /var/lib/nova/instances none bind 0 0' >> /etc/fstab
    grep -q '^/data/glance-images ' /etc/fstab || echo '/data/glance-images /var/lib/glance/images none bind 0 0' >> /etc/fstab
    systemctl start openstack-glance-api openstack-nova-compute
    for s in $RUNNING; do openstack server start "$s" || true; done
  else
    echo "/var 可用 ${VAR_AVAIL_GB}G，无需迁移"
  fi
fi
df -h / /var | sed -n '1,3p'

# -----------------------------------------------------------------------------
log "Step 2/9 准备 Glance 镜像 $IMAGE_NAME"
# -----------------------------------------------------------------------------
if ! openstack image show "$IMAGE_NAME" >/dev/null 2>&1; then
  mkdir -p /root/downloads
  [ -s /root/downloads/ubuntu-24.04-cloudimg-amd64.img ] || \
    curl -sSL -o /root/downloads/ubuntu-24.04-cloudimg-amd64.img "$IMAGE_URL"
  openstack image create --disk-format qcow2 --container-format bare \
    --file /root/downloads/ubuntu-24.04-cloudimg-amd64.img --public "$IMAGE_NAME"
fi
for i in $(seq 1 60); do
  [ "$(openstack image show "$IMAGE_NAME" -f value -c status)" = active ] && break
  sleep 2
done
openstack image show "$IMAGE_NAME" -c name -c status -c size -c visibility

# -----------------------------------------------------------------------------
log "Step 3/9 准备 flavor $FLAVOR_NAME 与 Nova 资源超卖比例"
# -----------------------------------------------------------------------------
if ! openstack flavor show "$FLAVOR_NAME" >/dev/null 2>&1; then
  openstack flavor create --vcpus 2 --ram 2048 --disk 20 --public \
    --description 'K8s node 2C/2G/20G' "$FLAVOR_NAME"
fi
# 主机只有 4C / 29G 可记账磁盘，3 台 2C/20G 需要调整 allocation ratio
NEED_RESTART=0
grep -q '^cpu_allocation_ratio' /etc/nova/nova.conf || { sed -i '/^\[DEFAULT\]/a cpu_allocation_ratio = 4.0' /etc/nova/nova.conf; NEED_RESTART=1; }
grep -q '^disk_allocation_ratio' /etc/nova/nova.conf || { sed -i '/^\[DEFAULT\]/a disk_allocation_ratio = 3.0' /etc/nova/nova.conf; NEED_RESTART=1; }
if [ "$NEED_RESTART" = 1 ]; then
  systemctl restart openstack-nova-compute openstack-nova-scheduler
  sleep 15
fi

# -----------------------------------------------------------------------------
log "Step 4/9 生成 cloud-init user-data"
# -----------------------------------------------------------------------------
mkdir -p "$WORKDIR"
PUB=$(cat /root/.ssh/id_rsa.pub)
cat > "$WORKDIR/common.sh" <<'EOS'
#!/bin/bash
# K8s 节点通用初始化：DNS、apt 源、内核模块、containerd、kubelet/kubeadm/kubectl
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

echo "=== [3/6] apt sources & base packages"
export DEBIAN_FRONTEND=noninteractive
sed -i 's#http://archive.ubuntu.com/ubuntu#https://mirrors.aliyun.com/ubuntu#g; s#http://security.ubuntu.com/ubuntu#https://mirrors.aliyun.com/ubuntu#g' /etc/apt/sources.list.d/ubuntu.sources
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
s = re.sub(r"sandbox = '[^']*'", "sandbox = 'registry.aliyuncs.com/google_containers/pause:3.9'", s)
s = re.sub(r"config_path = '[^']*certs\.d[^']*'", 'config_path = "/etc/containerd/certs.d"', s)
open(p, 'w').write(s)
PY
mkdir -p /etc/containerd/certs.d/docker.io
cat > /etc/containerd/certs.d/docker.io/hosts.toml <<'EOF'
server = "https://registry-1.docker.io"

[host."https://docker.m.daocloud.io"]
  capabilities = ["pull", "resolve"]

[host."https://docker.1ms.run"]
  capabilities = ["pull", "resolve"]
EOF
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
EOS
chmod +x "$WORKDIR/common.sh"

for entry in "${NODES[@]}"; do
  h=${entry%%:*}; ip=${entry##*:}
  cat > "$WORKDIR/userdata-${h}.yaml" <<EOF
#cloud-config
hostname: ${h}
preserve_hostname: false
manage_etc_hosts: false
disable_root: false
ssh_pwauth: true
chpasswd:
  expire: false
  list: |
    root:Xiong#123456
users:
  - name: root
    lock_passwd: false
    ssh_authorized_keys:
      - ${PUB}
write_files:
  - path: /etc/hosts
    content: |
      127.0.0.1 localhost
      192.168.100.101 k8s-master
      192.168.100.102 k8s-worker1
      192.168.100.103 k8s-worker2
  - path: /etc/modules-load.d/k8s.conf
    content: |
      overlay
      br_netfilter
  - path: /etc/sysctl.d/99-k8s.conf
    content: |
      net.bridge.bridge-nf-call-iptables = 1
      net.bridge.bridge-nf-call-ip6tables = 1
      net.ipv4.ip_forward = 1
runcmd:
  - [ sh, -c, "swapoff -a; sed -i '/swap/d' /etc/fstab" ]
  - [ sh, -c, "modprobe overlay; modprobe br_netfilter; sysctl --system" ]
  - [ sh, -c, "systemctl disable --now ufw || true" ]
  - [ sh, -c, "hostnamectl set-hostname ${h}" ]
EOF
done

# -----------------------------------------------------------------------------
log "Step 5/9 在 mm-2 项目创建三台虚拟机（provider 网络，固定 IP）"
# -----------------------------------------------------------------------------
for entry in "${NODES[@]}"; do
  h=${entry%%:*}; ip=${entry##*:}
  if openstack server show "$h" >/dev/null 2>&1; then
    echo "$h 已存在，跳过创建"
    continue
  fi
  role=worker; [ "$h" = k8s-master ] && role=master
  openstack server create --flavor "$FLAVOR_NAME" --image "$IMAGE_NAME" \
    --nic net-id="${NET_ID}",v4-fixed-ip="${ip}" --config-drive True \
    --user-data "$WORKDIR/userdata-${h}.yaml" --property role="$role" "$h"
done
openstack server list

log "等待三台虚拟机 SSH 就绪（TCG 模拟较慢，请耐心）..."
for entry in "${NODES[@]}"; do
  h=${entry%%:*}; ip=${entry##*:}
  ok=0
  for i in $(seq 1 120); do
    if ssh $SSH_OPTS root@"$ip" 'cloud-init status 2>/dev/null | grep -qE "done|error"' 2>/dev/null; then ok=1; break; fi
    sleep 5
  done
  [ "$ok" = 1 ] || { echo "$h ($ip) SSH 超时"; exit 1; }
  echo "$h ($ip) SSH OK"
done

# -----------------------------------------------------------------------------
log "Step 6/9 三台节点并行初始化（containerd / kubelet / kubeadm / kubectl）"
# -----------------------------------------------------------------------------
for entry in "${NODES[@]}"; do
  ip=${entry##*:}
  scp -q -i "$SSH_KEY" -o StrictHostKeyChecking=no "$WORKDIR/common.sh" root@"$ip":/root/common.sh
  ssh $SSH_OPTS root@"$ip" 'nohup bash /root/common.sh > /root/common.log 2>&1 < /dev/null &' || true
done
for entry in "${NODES[@]}"; do
  h=${entry%%:*}; ip=${entry##*:}
  echo "等待 $h 初始化..."
  ok=0
  for i in $(seq 1 240); do
    if ssh $SSH_OPTS root@"$ip" "grep -qF '=== [6/6] done' /root/common.log 2>/dev/null"; then ok=1; break; fi
    sleep 5
  done
  if [ "$ok" != 1 ]; then
    echo "$h 初始化超时，日志："
    ssh $SSH_OPTS root@"$ip" 'tail -20 /root/common.log' || true
    exit 1
  fi
  echo "$h 初始化完成"
done

# -----------------------------------------------------------------------------
log "Step 7/9 初始化 K8s 控制面（kubeadm init + Flannel）"
# -----------------------------------------------------------------------------
K8SV=$(ssh $SSH_OPTS root@192.168.100.101 'kubeadm version -o short')
echo "Kubernetes 版本: $K8SV"
ssh $SSH_OPTS root@192.168.100.101 "kubeadm config images pull --image-repository $K8S_REPO --kubernetes-version $K8SV --cri-socket unix:///run/containerd/containerd.sock"
ssh $SSH_OPTS root@192.168.100.101 "kubeadm init --apiserver-advertise-address=192.168.100.101 --image-repository $K8S_REPO --kubernetes-version $K8SV --pod-network-cidr=10.244.0.0/16 --cri-socket unix:///run/containerd/containerd.sock"
ssh $SSH_OPTS root@192.168.100.101 'mkdir -p /root/.kube && cp -f /etc/kubernetes/admin.conf /root/.kube/config && chmod 600 /root/.kube/config'

curl -sSL --max-time 60 -o "$WORKDIR/kube-flannel.yml" \
  'https://gh-proxy.com/https://github.com/flannel-io/flannel/releases/download/v0.25.5/kube-flannel.yml'
scp -q -i "$SSH_KEY" -o StrictHostKeyChecking=no "$WORKDIR/kube-flannel.yml" root@192.168.100.101:/root/kube-flannel.yml
ssh $SSH_OPTS root@192.168.100.101 'KUBECONFIG=/root/.kube/config kubectl apply -f /root/kube-flannel.yml'

# -----------------------------------------------------------------------------
log "Step 8/9 两台 worker 加入集群"
# -----------------------------------------------------------------------------
JOIN_CMD=$(ssh $SSH_OPTS root@192.168.100.101 'kubeadm token create --print-join-command')
echo "$JOIN_CMD"
for entry in "${NODES[@]}"; do
  h=${entry%%:*}; ip=${entry##*:}
  [ "$h" = k8s-master ] && continue
  ssh $SSH_OPTS root@"$ip" "$JOIN_CMD"
done

echo "等待三节点 Ready..."
for i in $(seq 1 60); do
  ready=$(ssh $SSH_OPTS root@192.168.100.101 'KUBECONFIG=/root/.kube/config kubectl get nodes --no-headers 2>/dev/null | grep -c " Ready "' || true)
  [ "${ready:-0}" = 3 ] && break
  sleep 5
done
ssh $SSH_OPTS root@192.168.100.101 'KUBECONFIG=/root/.kube/config kubectl get nodes -o wide; KUBECONFIG=/root/.kube/config kubectl get pods -A -o wide'

# -----------------------------------------------------------------------------
log "Step 9/9 主机侧访问配置（kubectl / 端口映射 / 测试应用）"
# -----------------------------------------------------------------------------
scp -q -i "$SSH_KEY" -o StrictHostKeyChecking=no root@192.168.100.101:/usr/bin/kubectl /usr/local/bin/kubectl
chmod +x /usr/local/bin/kubectl
scp -q -i "$SSH_KEY" -o StrictHostKeyChecking=no root@192.168.100.101:/root/.kube/config /root/kubeconfig
echo 'export KUBECONFIG=/root/kubeconfig' > /etc/profile.d/k8s.sh
grep -q 'KUBECONFIG=/root/kubeconfig' /root/.bashrc || echo 'export KUBECONFIG=/root/kubeconfig' >> /root/.bashrc

# 主机端口映射：SSH / API / NodePort
if [ -x /usr/local/sbin/fip-nat.sh ]; then
  /usr/local/sbin/fip-nat.sh 192.168.100.101 2223 22
  /usr/local/sbin/fip-nat.sh 192.168.100.102 2224 22
  /usr/local/sbin/fip-nat.sh 192.168.100.103 2225 22
  /usr/local/sbin/fip-nat.sh 192.168.100.101 16443 6443
  /usr/local/sbin/fip-nat.sh 192.168.100.101 30080 30080
fi

# 测试应用（nginx 2 副本 + NodePort 30080）
ssh $SSH_OPTS root@192.168.100.101 'cat > /root/web-demo.yaml <<"EOF"
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: default
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
      - name: nginx
        image: nginx:alpine
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: default
spec:
  type: NodePort
  selector:
    app: web
  ports:
  - port: 80
    targetPort: 80
    nodePort: 30080
EOF
KUBECONFIG=/root/.kube/config kubectl apply -f /root/web-demo.yaml'

echo "等待测试应用就绪..."
for i in $(seq 1 60); do
  n=$(ssh $SSH_OPTS root@192.168.100.101 'KUBECONFIG=/root/.kube/config kubectl get pods -l app=web --no-headers 2>/dev/null | grep -c " Running "' || true)
  [ "${n:-0}" = 2 ] && break
  sleep 5
done

echo
echo "==================== 部署完成 ===================="
kubectl --kubeconfig /root/kubeconfig get nodes -o wide
kubectl --kubeconfig /root/kubeconfig get pods -A -o wide
curl -s -o /dev/null -w "测试应用 http://192.168.43.5:30080 -> HTTP %{http_code}\n" --max-time 10 http://192.168.43.5:30080/ || true
echo "主机 kubectl: kubectl get nodes（已写入 /root/.bashrc 的 KUBECONFIG）"
echo "SSH 映射: 2223/2224/2225 -> k8s-master/worker1/worker2:22"
echo "API 映射: 192.168.43.5:16443 -> 192.168.100.101:6443"
echo "NodePort: 192.168.43.5:30080 -> 192.168.100.101:30080"
