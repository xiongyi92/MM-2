#!/bin/bash
# 05-placement-nova.sh
set -e
MGMT=192.168.43.5
PASS='Xiong123456'
META_SECRET='XiongMeta2026'
CTRL="http://${MGMT}"
. /root/admin-openrc

########## Placement ##########
mkdir -p /var/log/placement
chown placement:placement /var/log/placement

cat > /etc/placement/placement.conf <<EOF
[DEFAULT]
debug = false

[placement_database]
connection = mysql+pymysql://placement:${PASS}@${MGMT}/placement

[api]
auth_strategy = keystone

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = placement
password = ${PASS}
EOF
chmod 640 /etc/placement/placement.conf
chown root:placement /etc/placement/placement.conf

su -s /bin/sh -c "placement-manage db sync" placement
systemctl restart httpd
sleep 6
echo "--- placement ---"
openstack resource provider list

########## Nova ##########
mkdir -p /var/lib/nova/tmp /var/log/nova
chown -R nova:nova /var/lib/nova /var/log/nova

cat > /etc/nova/nova.conf <<EOF
[DEFAULT]
log_dir = /var/log/nova
state_path = /var/lib/nova
instances_path = /var/lib/nova/instances
transport_url = rabbit://openstack:${PASS}@${MGMT}:5672/
my_ip = ${MGMT}
use_neutron = true
firewall_driver = nova.virt.firewall.NoopFirewallDriver
enabled_apis = osapi_compute,metadata
metadata_listen = ${MGMT}
metadata_listen_port = 8775
compute_driver = libvirt.LibvirtDriver

[api]
auth_strategy = keystone

[api_database]
connection = mysql+pymysql://nova:${PASS}@${MGMT}/nova_api

[database]
connection = mysql+pymysql://nova:${PASS}@${MGMT}/nova

[glance]
api_servers = ${CTRL}:9292

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = nova
password = ${PASS}

[oslo_concurrency]
lock_path = /var/lib/nova/tmp

[placement]
region_name = RegionOne
project_domain_name = Default
project_name = service
auth_type = password
user_domain_name = Default
auth_url = ${CTRL}:5000/v3
username = placement
password = ${PASS}

[neutron]
auth_type = password
auth_url = ${CTRL}:5000
project_domain_name = Default
user_domain_name = Default
region_name = RegionOne
project_name = service
username = neutron
password = ${PASS}
service_metadata_proxy = true
metadata_proxy_shared_secret = ${META_SECRET}

[vnc]
enabled = true
server_listen = ${MGMT}
server_proxyclient_address = ${MGMT}
novncproxy_base_url = http://${MGMT}:6080/vnc_auto.html

[libvirt]
virt_type = qemu
cpu_mode = none
images_type = qcow2
EOF
chmod 640 /etc/nova/nova.conf
chown root:nova /etc/nova/nova.conf

su -s /bin/sh -c "nova-manage api_db sync" nova
su -s /bin/sh -c "nova-manage cell_v2 create_cell --name=cell1 --verbose" nova || true
su -s /bin/sh -c "nova-manage db sync" nova

systemctl enable --now libvirtd
for s in openstack-nova-api openstack-nova-scheduler openstack-nova-conductor openstack-nova-novncproxy openstack-nova-compute; do
  systemctl enable --now $s
done
sleep 12
su -s /bin/sh -c "nova-manage cell_v2 discover_hosts --verbose" nova || true
sleep 5

echo "=== nova services ==="
openstack compute service list
echo "=== cell ==="
su -s /bin/sh -c "nova-manage cell_v2 list_cells" nova
echo "PLACEMENT_NOVA_DONE"
