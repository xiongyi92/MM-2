#!/bin/bash
# 04-glance.sh
set -e
MGMT=192.168.43.5
PASS='Xiong123456'
CTRL="http://${MGMT}"
. /root/admin-openrc

# --- 清理重复的 keystone 服务 ---
for id in $(openstack service list -f value -c ID -c Name | awk '$2=="keystone"{print $1}'); do
  n=$(openstack endpoint list --service "$id" -f value -c ID 2>/dev/null | wc -l)
  if [ "$n" -eq 0 ]; then openstack service delete "$id"; echo "removed dup service $id"; fi
done

# --- Glance ---
cat > /etc/glance/glance-api.conf <<EOF
[DEFAULT]
transport_url = rabbit://openstack:${PASS}@${MGMT}:5672/
bind_host = ${MGMT}
bind_port = 9292
log_file = /var/log/glance/api.log

[database]
connection = mysql+pymysql://glance:${PASS}@${MGMT}/glance

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = glance
password = ${PASS}

[paste_deploy]
flavor = keystone

[glance_store]
stores = file,http
default_store = file
filesystem_store_datadir = /var/lib/glance/images
EOF
chown root:glance /etc/glance/glance-api.conf
chmod 640 /etc/glance/glance-api.conf

mkdir -p /var/lib/glance/images
chown -R glance:glance /var/lib/glance
su -s /bin/sh -c "glance-manage db_sync" glance
systemctl enable --now openstack-glance-api
sleep 6

systemctl is-active openstack-glance-api
openstack image list
echo "GLANCE_DONE"
