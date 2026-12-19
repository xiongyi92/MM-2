#!/bin/bash
# 03-keystone.sh
set -e
MGMT=192.168.43.5
PASS='Xiong123456'
CTRL="http://${MGMT}"

cat > /etc/keystone/keystone.conf <<EOF
[DEFAULT]
log_dir = /var/log/keystone

[database]
connection = mysql+pymysql://keystone:${PASS}@${MGMT}/keystone
max_retries = -1

[token]
provider = fernet

[cache]
enabled = true
backend = oslo_cache.memcache_pool
memcache_servers = ${MGMT}:11211
EOF

chown root:keystone /etc/keystone/keystone.conf
chmod 640 /etc/keystone/keystone.conf

su -s /bin/sh -c "keystone-manage db_sync" keystone
keystone-manage fernet_setup --keystone-user keystone --keystone-group keystone
keystone-manage credential_setup --keystone-user keystone --keystone-group keystone

keystone-manage bootstrap \
  --bootstrap-password "${PASS}" \
  --bootstrap-admin-url ${CTRL}:5000/v3/ \
  --bootstrap-internal-url ${CTRL}:5000/v3/ \
  --bootstrap-public-url ${CTRL}:5000/v3/ \
  --bootstrap-region-id RegionOne

# Apache WSGI
cp /usr/share/keystone/wsgi-keystone.conf /etc/httpd/conf.d/wsgi-keystone.conf
sed -i 's/^Listen 5000/Listen 5000/' /etc/httpd/conf.d/wsgi-keystone.conf
systemctl enable --now httpd
sleep 5

# admin openrc
cat > /root/admin-openrc <<EOF
export OS_PROJECT_DOMAIN_NAME=Default
export OS_USER_DOMAIN_NAME=Default
export OS_PROJECT_NAME=admin
export OS_USERNAME=admin
export OS_PASSWORD=${PASS}
export OS_AUTH_URL=${CTRL}:5000/v3
export OS_IDENTITY_API_VERSION=3
export OS_IMAGE_API_VERSION=2
EOF
chmod 600 /root/admin-openrc
. /root/admin-openrc

openstack token issue -f value -c id | head -c 40; echo " <- token ok"

# service project
openstack project create --domain default --description "Service Project" service 2>/dev/null || true

create_user() {
  local name=$1
  openstack user create --domain default --password "${PASS}" "${name}" 2>/dev/null || openstack user set --password "${PASS}" "${name}"
  openstack role add --project service --user "${name}" admin
}
for u in glance placement nova neutron; do create_user $u; done

# endpoints
mk() { # name type url
  openstack service create --name "$1" --description "$1" "$2" 2>/dev/null || true
  for iface in public internal admin; do
    openstack endpoint create --region RegionOne "$2" $iface "$3" 2>/dev/null || true
  done
}
mk keystone identity      ${CTRL}:5000
mk glance   image         ${CTRL}:9292
mk placement placement    ${CTRL}:8778
mk nova     compute       ${CTRL}:8774/v2.1
mk neutron  network       ${CTRL}:9696

echo "=== services ==="
openstack service list
echo "=== endpoints ==="
openstack endpoint list -f value -c "Service Name" -c Interface -c URL
echo "KEYSTONE_DONE"
