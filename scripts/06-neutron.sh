#!/bin/bash
# 06-neutron.sh — Neutron (ML2 + OVS) 单节点网络
set -e
MGMT=192.168.43.5
PASS='Xiong123456'
META_SECRET='XiongMeta2026'
CTRL="http://${MGMT}"
PROV_GW=192.168.100.1
PROV_CIDR=192.168.100.0/24
. /root/admin-openrc

########## 1. OVS 与 provider 桥接 ##########
systemctl enable --now openvswitch
sleep 3

# 幂等创建 br-ex + veth 对
ovs-vsctl br-exists br-ex || ovs-vsctl add-br br-ex
ip link show veth-ex >/dev/null 2>&1 || ip link add veth-ex type veth peer name veth-host
ip link set veth-ex up
ip link set veth-host up
ovs-vsctl list-ports br-ex | grep -qx veth-ex || ovs-vsctl add-port br-ex veth-ex
ip addr show veth-host | grep -q "${PROV_GW}/24" || ip addr add ${PROV_GW}/24 dev veth-host

# 持久化：veth/br-ex 与 NAT
cat > /usr/local/sbin/ovs-provider-up.sh <<'EOS'
#!/bin/bash
ovs-vsctl br-exists br-ex || ovs-vsctl add-br br-ex
ip link show veth-ex >/dev/null 2>&1 || ip link add veth-ex type veth peer name veth-host
ip link set veth-ex up; ip link set veth-host up
ovs-vsctl list-ports br-ex | grep -qx veth-ex || ovs-vsctl add-port br-ex veth-ex
ip addr show veth-host | grep -q 192.168.100.1/24 || ip addr add 192.168.100.1/24 dev veth-host
iptables -t nat -C POSTROUTING -s 192.168.100.0/24 ! -d 192.168.100.0/24 -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -s 192.168.100.0/24 ! -d 192.168.100.0/24 -j MASQUERADE
iptables -C FORWARD -s 192.168.100.0/24 -j ACCEPT 2>/dev/null || iptables -A FORWARD -s 192.168.100.0/24 -j ACCEPT
iptables -C FORWARD -d 192.168.100.0/24 -j ACCEPT 2>/dev/null || iptables -A FORWARD -d 192.168.100.0/24 -j ACCEPT
EOS
chmod +x /usr/local/sbin/ovs-provider-up.sh

cat > /etc/systemd/system/ovs-provider.service <<'EOS'
[Unit]
Description=OpenStack provider network plumbing (br-ex + veth + NAT)
After=openvswitch.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/ovs-provider-up.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOS
systemctl daemon-reload
systemctl enable ovs-provider.service
/usr/local/sbin/ovs-provider-up.sh

########## 2. Neutron 配置 ##########
ln -sf /etc/neutron/plugins/ml2/ml2_conf.ini /etc/neutron/plugin.ini

cat > /etc/neutron/neutron.conf <<EOF
[DEFAULT]
core_plugin = ml2
service_plugins = router
transport_url = rabbit://openstack:${PASS}@${MGMT}:5672/
auth_strategy = keystone
state_path = /var/lib/neutron
allow_overlapping_ips = true
notify_nova_on_port_status_changes = true
notify_nova_on_port_data_changes = true
bind_host = ${MGMT}
bind_port = 9696
log_file = /var/log/neutron/server.log

[database]
connection = mysql+pymysql://neutron:${PASS}@${MGMT}/neutron

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = neutron
password = ${PASS}

[nova]
auth_type = password
auth_url = ${CTRL}:5000
project_domain_name = Default
project_name = service
user_domain_name = Default
region_name = RegionOne
username = nova
password = ${PASS}

[oslo_concurrency]
lock_path = /var/lib/neutron/tmp
EOF

cat > /etc/neutron/plugins/ml2/ml2_conf.ini <<EOF
[ml2]
type_drivers = flat,vlan,vxlan
tenant_network_types = vxlan
mechanism_drivers = openvswitch
extension_drivers = port_security

[ml2_type_flat]
flat_networks = provider

[ml2_type_vxlan]
vni_ranges = 1:1000

[securitygroup]
enable_security_group = true
firewall_driver = neutron.agent.firewall.NoopFirewallDriver
EOF

cat > /etc/neutron/plugins/ml2/openvswitch_agent.ini <<EOF
[ovs]
bridge_mappings = provider:br-ex
local_ip = ${MGMT}

[agent]
tunnel_types = vxlan
l2_population = false

[securitygroup]
firewall_driver = neutron.agent.firewall.NoopFirewallDriver
enable_security_group = true
EOF

cat > /etc/neutron/dhcp_agent.ini <<EOF
[DEFAULT]
interface_driver = openvswitch
dhcp_driver = neutron.agent.linux.dhcp.Dnsmasq
enable_isolated_metadata = true
force_metadata = true
EOF

cat > /etc/neutron/l3_agent.ini <<EOF
[DEFAULT]
interface_driver = openvswitch
external_network_bridge =
agent_mode = legacy
EOF

cat > /etc/neutron/metadata_agent.ini <<EOF
[DEFAULT]
nova_metadata_host = ${MGMT}
nova_metadata_port = 8775
metadata_proxy_shared_secret = ${META_SECRET}
EOF

mkdir -p /var/lib/neutron/tmp /var/log/neutron
chown -R neutron:neutron /var/lib/neutron /var/log/neutron

########## 3. DB sync + 启动 ##########
su -s /bin/sh -c "neutron-db-manage --config-file /etc/neutron/neutron.conf --config-file /etc/neutron/plugins/ml2/ml2_conf.ini upgrade head" neutron 2>&1 | tail -3

for s in neutron-server neutron-openvswitch-agent neutron-dhcp-agent neutron-l3-agent neutron-metadata-agent; do
  systemctl enable --now $s
done
sleep 15

echo "=== agent list ==="
openstack network agent list
echo "NEUTRON_DONE"
