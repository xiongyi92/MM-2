#!/bin/bash
# fip-nat.sh <floating_ip> <host_port> [vm_port]
# 把 主机IP:<host_port> 映射到 <floating_ip>:<vm_port>，方便局域网直连虚机
# 映射关系会记入 /etc/openstack-fip-nat.rules，由 ovs-provider.service 在开机时重放
set -e
FIP=$1; HPORT=$2; VPORT=${3:-22}
RULES=/etc/openstack-fip-nat.rules
HOSTIP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')

[ -z "$FIP" ] && { echo "usage: fip-nat.sh <floating_ip> <host_port> [vm_port]"; exit 1; }
[ -z "$HOSTIP" ] && { echo "无法探测主机 IP"; exit 1; }

# 外部进来的流量走 PREROUTING；本机自己访问走 OUTPUT，两条都要
for CH in PREROUTING OUTPUT; do
  iptables -t nat -C $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} -j DNAT --to-destination ${FIP}:${VPORT} 2>/dev/null || \
    iptables -t nat -A $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} -j DNAT --to-destination ${FIP}:${VPORT}
done

iptables -t nat -C POSTROUTING -d ${FIP}/32 -p tcp --dport ${VPORT} -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -d ${FIP}/32 -p tcp --dport ${VPORT} -j MASQUERADE

iptables -C FORWARD -d ${FIP}/32 -p tcp --dport ${VPORT} -j ACCEPT 2>/dev/null || \
  iptables -A FORWARD -d ${FIP}/32 -p tcp --dport ${VPORT} -j ACCEPT

# 持久化：同一组映射只记一次
touch "$RULES"
grep -qxF "${FIP} ${HPORT} ${VPORT}" "$RULES" || echo "${FIP} ${HPORT} ${VPORT}" >> "$RULES"

echo "OK: ${HOSTIP}:${HPORT} -> ${FIP}:${VPORT}  (已记录到 ${RULES})"
