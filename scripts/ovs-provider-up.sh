#!/bin/bash
# ovs-provider-up.sh — provider 网络管道（br-ex + veth + NAT），开机由 systemd 调用
# 最后一段重放 /etc/openstack-fip-nat.rules 里保存的端口映射

ovs-vsctl br-exists br-ex || ovs-vsctl add-br br-ex
ip link show veth-ex >/dev/null 2>&1 || ip link add veth-ex type veth peer name veth-host
ip link set veth-ex up
ip link set veth-host up
ovs-vsctl list-ports br-ex | grep -qx veth-ex || ovs-vsctl add-port br-ex veth-ex
ip addr show veth-host | grep -q 192.168.100.1/24 || ip addr add 192.168.100.1/24 dev veth-host

iptables -t nat -C POSTROUTING -s 192.168.100.0/24 ! -d 192.168.100.0/24 -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -s 192.168.100.0/24 ! -d 192.168.100.0/24 -j MASQUERADE
iptables -C FORWARD -s 192.168.100.0/24 -j ACCEPT 2>/dev/null || iptables -A FORWARD -s 192.168.100.0/24 -j ACCEPT
iptables -C FORWARD -d 192.168.100.0/24 -j ACCEPT 2>/dev/null || iptables -A FORWARD -d 192.168.100.0/24 -j ACCEPT

# 重放端口映射（iptables 规则重启即丢，靠这里恢复）
if [ -s /etc/openstack-fip-nat.rules ]; then
  while read -r fip hport vport; do
    [ -z "$fip" ] && continue
    /usr/local/sbin/fip-nat.sh "$fip" "$hport" "${vport:-22}" >/dev/null 2>&1 || true
  done < /etc/openstack-fip-nat.rules
fi
