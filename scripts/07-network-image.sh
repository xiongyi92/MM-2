#!/bin/bash
# 07-network-image.sh — 网络/路由/flavor/镜像/密钥
set -e
. /root/admin-openrc

# 1) provider 外部网络
openstack network show provider >/dev/null 2>&1 || \
  openstack network create --share --external \
    --provider-physical-network provider --provider-network-type flat provider
openstack subnet show provider-subnet >/dev/null 2>&1 || \
  openstack subnet create --network provider --no-dhcp \
    --subnet-range 192.168.100.0/24 --gateway 192.168.100.1 \
    --allocation-pool start=192.168.100.100,end=192.168.100.200 provider-subnet

# 2) 租户自服务网络（VXLAN）
openstack network show selfservice >/dev/null 2>&1 || openstack network create selfservice
openstack subnet show selfservice-subnet >/dev/null 2>&1 || \
  openstack subnet create --network selfservice \
    --subnet-range 10.0.0.0/24 --gateway 10.0.0.1 --dns-nameserver 223.5.5.5 selfservice-subnet

# 3) 路由
openstack router show router >/dev/null 2>&1 || openstack router create router
openstack router set router --external-gateway provider
openstack router add subnet router selfservice-subnet 2>/dev/null || true

# 4) flavor
openstack flavor show m1.tiny >/dev/null 2>&1 || \
  openstack flavor create --id 1 --vcpus 1 --ram 512 --disk 1 m1.tiny

# 5) 密钥
[ -f /root/.ssh/id_rsa ] || ssh-keygen -t rsa -b 2048 -N "" -f /root/.ssh/id_rsa -q
openstack keypair show mykey >/dev/null 2>&1 || openstack keypair create --public-key /root/.ssh/id_rsa.pub mykey

# 6) 安全组规则（防火墙驱动为 noop，仅保证 API 层规则完整）
for r in "icmp -1 -1 0.0.0.0/0" "tcp 22 22 0.0.0.0/0"; do
  set -- $r
  openstack security group rule create --proto $1 --dst-port $2:$3 --remote-ip $4 default 2>/dev/null || true
done

# 7) 镜像
if ! openstack image show cirros >/dev/null 2>&1; then
  cd /root
  if [ ! -f cirros.img ]; then
    curl -sL --max-time 300 -o cirros.img \
      http://download.cirros-cloud.net/0.6.2/cirros-0.6.2-x86_64-disk.img || \
    curl -sL --max-time 300 -o cirros.img \
      http://download.cirros-cloud.net/0.5.2/cirros-0.5.2-x86_64-disk.img
  fi
  ls -lh cirros.img
  openstack image create --disk-format qcow2 --container-format bare \
    --file cirros.img --public cirros
fi

echo "=== network list ==="
openstack network list
echo "=== subnet ==="
openstack subnet list
echo "=== router ==="
openstack router list -f value -c Name -c Status
echo "=== image ==="
openstack image list
echo "NET_IMG_DONE"
