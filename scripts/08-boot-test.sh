#!/bin/bash
# 08-boot-test.sh
. /root/admin-openrc

openstack image delete cirros 2>/dev/null || true
sleep 2
openstack image create --disk-format qcow2 --container-format bare --file /root/cirros.img --public cirros
openstack image list

NET_ID=$(openstack network show selfservice -f value -c id)
echo "selfservice net: $NET_ID"

openstack server delete test-vm 2>/dev/null || true
sleep 3
openstack server create --flavor m1.tiny --image cirros --nic net-id=$NET_ID \
  --security-group default --key-name mykey test-vm

echo "=== waiting for ACTIVE (max 8min, qemu TCG 无硬件加速) ==="
for i in $(seq 1 48); do
  ST=$(openstack server show test-vm -f value -c status 2>/dev/null)
  echo "[$i] status=$ST"
  [ "$ST" = "ACTIVE" ] && break
  [ "$ST" = "ERROR" ] && { openstack server show test-vm; break; }
  sleep 10
done

echo "=== server detail ==="
openstack server show test-vm -f value -c name -c status -c addresses -c "OS-EXT-SRV-ATTR:host"
