#!/bin/bash
# 02-infra.sh — MariaDB / RabbitMQ / Memcached
set -x
MGMT=192.168.43.5
PASS='Xiong123456'

dnf install -y mariadb-server mariadb rabbitmq-server memcached 2>&1 | tail -3

# ---------- MariaDB ----------
mkdir -p /etc/my.cnf.d
cat > /etc/my.cnf.d/openstack.cnf <<EOF
[mysqld]
bind-address = ${MGMT}
default-storage-engine = innodb
innodb_file_per_table = on
max_connections = 1000
collation-server = utf8mb4_general_ci
character-set-server = utf8mb4
EOF

systemctl enable --now mariadb
sleep 5

mysql --protocol=socket -uroot <<SQL
CREATE DATABASE IF NOT EXISTS keystone;
CREATE DATABASE IF NOT EXISTS glance;
CREATE DATABASE IF NOT EXISTS placement;
CREATE DATABASE IF NOT EXISTS nova_api;
CREATE DATABASE IF NOT EXISTS nova;
CREATE DATABASE IF NOT EXISTS nova_cell0;
CREATE DATABASE IF NOT EXISTS neutron;
GRANT ALL PRIVILEGES ON keystone.*  TO 'keystone'@'localhost'  IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON keystone.*  TO 'keystone'@'%'          IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON glance.*    TO 'glance'@'localhost'    IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON glance.*    TO 'glance'@'%'            IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON placement.* TO 'placement'@'localhost' IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON placement.* TO 'placement'@'%'         IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova_api.*  TO 'nova'@'localhost'      IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova_api.*  TO 'nova'@'%'              IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova.*      TO 'nova'@'localhost'      IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova.*      TO 'nova'@'%'              IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova_cell0.* TO 'nova'@'localhost'     IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON nova_cell0.* TO 'nova'@'%'             IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON neutron.*   TO 'neutron'@'localhost'   IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON neutron.*   TO 'neutron'@'%'           IDENTIFIED BY '${PASS}';
GRANT ALL PRIVILEGES ON *.*         TO 'root'@'${MGMT%.*}.%'   IDENTIFIED BY '${PASS}' WITH GRANT OPTION;
FLUSH PRIVILEGES;
SQL

# ---------- RabbitMQ ----------
systemctl enable --now rabbitmq-server
sleep 8
rabbitmqctl add_user openstack "${PASS}" 2>/dev/null || rabbitmqctl change_password openstack "${PASS}"
rabbitmqctl set_permissions openstack ".*" ".*" ".*"
rabbitmq-plugins enable rabbitmq_management 2>/dev/null | tail -2

# ---------- Memcached ----------
sed -i 's/^OPTIONS=.*/OPTIONS="-l 127.0.0.1,'"${MGMT}"' -m 512 -c 4096"/' /etc/sysconfig/memcached 2>/dev/null || true
grep -q '^OPTIONS' /etc/sysconfig/memcached || echo 'OPTIONS="-l 127.0.0.1,'"${MGMT}"' -m 512 -c 4096"' >> /etc/sysconfig/memcached
systemctl enable --now memcached

echo "=== verify ==="
systemctl is-active mariadb rabbitmq-server memcached
mysql --protocol=socket -uroot -e "show databases;" | tr '\n' ' '; echo
rabbitmqctl list_users 2>/dev/null | tail -4
ss -lntp 2>/dev/null | grep -E "3306|5672|11211"
echo "INFRA_DONE"
