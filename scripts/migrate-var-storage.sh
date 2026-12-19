#!/bin/bash
# 把 /var 分区上的 nova 实例目录与 glance 镜像目录迁移到 / 分区的 /data 下，
# 原路径用 bind mount 保留，对 nova/libvirt/glance 完全透明。
set -euo pipefail

echo "== 当前空间"
df -h / /var | sed -n '1,3p'

if mountpoint -q /var/lib/nova/instances; then
  echo "instances 已经是独立挂载点，跳过迁移"
else
  mkdir -p /data/nova-instances /data/glance-images
  systemctl stop openstack-nova-compute openstack-glance-api || true
  echo "== 复制 instances"
  cp -a /var/lib/nova/instances/. /data/nova-instances/
  diff -r /var/lib/nova/instances /data/nova-instances
  chown nova:nova /data/nova-instances
  mv /var/lib/nova/instances /var/lib/nova/instances.bak
  mkdir -p /var/lib/nova/instances
  mount --bind /data/nova-instances /var/lib/nova/instances

  echo "== 复制 glance images"
  cp -a /var/lib/glance/images/. /data/glance-images/
  diff -r /var/lib/glance/images /data/glance-images
  chown glance:glance /data/glance-images
  mv /var/lib/glance/images /var/lib/glance/images.bak
  mkdir -p /var/lib/glance/images
  mount --bind /data/glance-images /var/lib/glance/images

  grep -q '^/data/nova-instances ' /etc/fstab || echo '/data/nova-instances /var/lib/nova/instances none bind 0 0' >> /etc/fstab
  grep -q '^/data/glance-images ' /etc/fstab || echo '/data/glance-images /var/lib/glance/images none bind 0 0' >> /etc/fstab

  systemctl start openstack-glance-api openstack-nova-compute
fi

echo "== 结果"
findmnt /var/lib/nova/instances /var/lib/glance/images
df -h / /var | sed -n '1,3p'
systemctl is-active openstack-nova-compute openstack-glance-api
openstack image list
