#!/bin/bash
# =============================================================================
#  deploy-openstack-aio.sh
#  openEuler 24.03 LTS (含 SP1/SP2/SP3) 单机 All-in-One OpenStack 一键部署
#
#  OpenStack 版本 : Antelope (2023.1) —— openEuler EPOL multi_version 仓库
#  安装方式       : RPM 原生安装（非容器），比 Kolla 省 2~3G 内存
#  硬件要求       : CPU 4C+ / 内存 >= 8G（16G 舒适）/ 磁盘 >= 30G
#
#  用法:
#     bash deploy-openstack-aio.sh                 # 完整部署（含测试虚机）
#     bash deploy-openstack-aio.sh --skip-vm       # 只装云，不起测试虚机
#     bash deploy-openstack-aio.sh --skip-horizon  # 不装 Web 控制台（省内存）
#
#  可覆盖的环境变量:
#     MGMT_IP     管理网 IP（默认自动探测）
#     ADMIN_PASS  admin / 各服务数据库密码（默认 Xiong123456）
#     META_SECRET metadata 代理共享密钥
#     HOST_FQDN   主机名（默认 openstack.localdomain）
#     MIRROR      镜像站（默认 mirrors.huaweicloud.com）
#
#  幂等性: 可重复执行，已完成的步骤会自动跳过或覆盖配置。
#  日志  : /var/log/openstack-aio-<时间戳>.log
# =============================================================================
set -uo pipefail

########## 0. 参数与全局变量 ###################################################
ADMIN_PASS="${ADMIN_PASS:-Xiong123456}"
META_SECRET="${META_SECRET:-XiongMeta2026}"
HOST_FQDN="${HOST_FQDN:-openstack.localdomain}"
MIRROR="${MIRROR:-https://mirrors.huaweicloud.com}"
MIRROR_BAK="https://repo.openeuler.org"

PROV_BR=br-ex
PROV_GW=192.168.100.1
PROV_CIDR=192.168.100.0/24
PROV_POOL_START=192.168.100.100
PROV_POOL_END=192.168.100.200
TENANT_CIDR=10.0.0.0/24
TENANT_GW=10.0.0.1
TENANT_NET=selfservice

SKIP_VM=0
SKIP_HORIZON=0
for a in "$@"; do
  case "$a" in
    --skip-vm)      SKIP_VM=1 ;;
    --skip-horizon) SKIP_HORIZON=1 ;;
    -h|--help)      sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "未知参数: $a"; exit 1 ;;
  esac
done

ARCH=$(uname -m)
TS=$(date +%Y%m%d-%H%M%S)
LOG=/var/log/openstack-aio-${TS}.log
STEP="init"

########## 1. 工具函数 #########################################################
c_ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
c_warn() { printf '\033[33m%s\033[0m\n' "$*"; }
c_err()  { printf '\033[31m%s\033[0m\n' "$*"; }
log()    { echo "[$(date +%H:%M:%S)] $*"; }
step()   { STEP="$1"; echo; echo "=============================================================="; echo "== $1"; echo "=============================================================="; }
die()    { c_err "!! 部署失败（$STEP）: $*"; c_err "!! 日志: $LOG"; exit 1; }
need_ok(){ [ $? -eq 0 ] || die "$1"; }

if [ "$(id -u)" != "0" ]; then echo "请用 root 运行"; exit 1; fi
exec > >(tee -a "$LOG") 2>&1

# 探测管理网 IP
if [ -z "${MGMT_IP:-}" ]; then
  MGMT_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')
  [ -z "$MGMT_IP" ] && MGMT_IP=$(ip -4 -br addr | awk '/UP/ && $2!~/^127/{sub("/.*","",$3); print $3; exit}')
fi
[ -n "$MGMT_IP" ] || { echo "无法探测管理网 IP，请用 MGMT_IP=x.x.x.x 指定"; exit 1; }
CTRL="http://${MGMT_IP}"

log "管理网 IP : $MGMT_IP"
log "架构      : $ARCH"
log "日志      : $LOG"

########## 2. 仓库配置（关键：必须匹配 SP 小版本） #############################
step "1/9 配置软件仓库"

# openEuler 的 systemd 版本号形如 255-43.oe2403sp2，据此判断 SP 级别。
# 若仓库指向 base LTS 而系统是 SP2，libvirt 依赖的 systemd-container 会冲突装不上。
detect_repo_base() {
  local rel cands=() c
  rel=$(rpm -q --qf '%{VERSION}' systemd 2>/dev/null || echo "")
  case "$rel" in
    *sp3*) cands=("openEuler-24.03-LTS-SP3" "openEuler-24.03-LTS-SP2" "openEuler-24.03-LTS") ;;
    *sp2*) cands=("openEuler-24.03-LTS-SP2" "openEuler-24.03-LTS") ;;
    *sp1*) cands=("openEuler-24.03-LTS-SP1" "openEuler-24.03-LTS") ;;
    *)     cands=("openEuler-24.03-LTS" "openEuler-24.03-LTS-SP2") ;;
  esac
  for c in "${cands[@]}"; do
    if curl -sfI --max-time 10 "${MIRROR}/openeuler/${c}/OS/${ARCH}/repodata/repomd.xml" >/dev/null 2>&1; then
      echo "$c"; return 0
    fi
  done
  echo "${cands[0]}"
}

REPO_BASE=$(detect_repo_base)
log "系统 systemd 版本: $(rpm -q --qf '%{VERSION}' systemd 2>/dev/null)"
log "选用仓库根目录  : ${REPO_BASE}"

# 镜像站不可用时回退官方源
if ! curl -sfI --max-time 10 "${MIRROR}/openeuler/${REPO_BASE}/OS/${ARCH}/repodata/repomd.xml" >/dev/null 2>&1; then
  c_warn "镜像站不可用，回退 $MIRROR_BAK"
  MIRROR="$MIRROR_BAK"
fi

mkdir -p /etc/yum.repos.d/backup
[ -f /etc/yum.repos.d/openEuler.repo ] && mv -f /etc/yum.repos.d/openEuler.repo /etc/yum.repos.d/backup/openEuler.repo.${TS}

cat > /etc/yum.repos.d/openEuler.repo <<EOF
[openEuler]
name=openEuler ${REPO_BASE}
baseurl=${MIRROR}/openeuler/${REPO_BASE}/OS/${ARCH}/
enabled=1
gpgcheck=0

[openEuler-everything]
name=openEuler ${REPO_BASE} everything
baseurl=${MIRROR}/openeuler/${REPO_BASE}/everything/${ARCH}/
enabled=1
gpgcheck=0

[openEuler-EPOL]
name=openEuler ${REPO_BASE} EPOL
baseurl=${MIRROR}/openeuler/${REPO_BASE}/EPOL/main/${ARCH}/
enabled=1
gpgcheck=0
EOF

# OpenStack Antelope 在 EPOL/multi_version 下
OS_BASE="${MIRROR}/openeuler/${REPO_BASE}/EPOL/multi_version/OpenStack/Antelope/${ARCH}"
if ! curl -sfI --max-time 10 "${OS_BASE}/repodata/repomd.xml" >/dev/null 2>&1; then
  c_warn "Antelope 仓库在 ${REPO_BASE} 下不可用，尝试 base LTS"
  OS_BASE="${MIRROR}/openeuler/openEuler-24.03-LTS/EPOL/multi_version/OpenStack/Antelope/${ARCH}"
fi

cat > /etc/yum.repos.d/openstack-antelope.repo <<EOF
[openEuler-OpenStack-Antelope]
name=openEuler OpenStack Antelope
baseurl=${OS_BASE}/
enabled=1
gpgcheck=0
EOF

dnf clean all >/dev/null 2>&1
dnf makecache -y >/dev/null 2>&1 || die "仓库元数据拉取失败，检查网络或 MIRROR"
dnf list --available openstack-keystone >/dev/null 2>&1 || die "仓库中找不到 openstack-keystone，仓库地址可能不对"
c_ok "仓库就绪"

########## 3. 系统环境准备 #####################################################
step "2/9 系统环境准备（主机名/SELinux/防火墙/内核参数/依赖）"

hostnamectl set-hostname "$HOST_FQDN"
grep -qE "[[:space:]]${HOST_FQDN}([[:space:]]|$)" /etc/hosts || \
  echo "${MGMT_IP} ${HOST_FQDN} openstack" >> /etc/hosts

# OpenStack 在 SELinux Enforcing 下大量路径权限受限，实验环境统一调 permissive
sed -i 's/^SELINUX=enforcing/SELINUX=permissive/' /etc/selinux/config
setenforce 0 2>/dev/null || true

# firewalld 会拦截 VXLAN/OVS/服务端口；单机实验直接关闭，规则交给 iptables 自己管
systemctl disable --now firewalld >/dev/null 2>&1 || true

# 时间同步（Keystone token 与各服务签名对时间敏感）
dnf install -y chrony >/dev/null 2>&1 || true
systemctl enable --now chronyd >/dev/null 2>&1 || true

# 内核参数：Neutron 转发与网桥过滤
cat > /etc/sysctl.d/99-openstack.conf <<'EOF'
net.ipv4.ip_forward = 1
net.ipv4.conf.all.rp_filter = 0
net.ipv4.conf.default.rp_filter = 0
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
EOF
modprobe br_netfilter 2>/dev/null || true
echo "br_netfilter" > /etc/modules-load.d/openstack.conf
sysctl --system >/dev/null 2>&1
[ "$(cat /proc/sys/net/ipv4/ip_forward)" = "1" ] || die "IPv4 转发未开启"

# 基础依赖（注意：openEuler 源里没有 crudini，配置一律用 heredoc 直写）
BASE_PKGS="python3 python3-devel python3-pip gcc make libffi-devel openssl-devel
           wget curl tar vim net-tools iproute iputils bridge-utils conntrack-tools ipset
           python3-PyMySQL python3-mod_wsgi qemu-img"
# shellcheck disable=SC2086
dnf install -y $BASE_PKGS >/dev/null 2>&1 || c_warn "部分基础依赖安装失败，继续（多为可选包）"
for p in python3 python3-mod_wsgi; do
  rpm -q "$p" >/dev/null 2>&1 || die "必需依赖 $p 未安装"
done
c_ok "系统环境就绪"

########## 4. 基础服务：MariaDB / RabbitMQ / Memcached ##########################
step "3/9 部署基础服务（MariaDB / RabbitMQ / Memcached）"

dnf install -y mariadb-server mariadb rabbitmq-server memcached >/dev/null 2>&1 || die "基础服务安装失败"

# ---- MariaDB ----
mkdir -p /etc/my.cnf.d
cat > /etc/my.cnf.d/openstack.cnf <<EOF
[mysqld]
bind-address = ${MGMT_IP}
default-storage-engine = innodb
innodb_file_per_table = on
max_connections = 1000
collation-server = utf8mb4_general_ci
character-set-server = utf8mb4
EOF

systemctl enable --now mariadb >/dev/null 2>&1
for i in $(seq 1 30); do mysqladmin ping >/dev/null 2>&1 && break; sleep 2; done
mysqladmin ping >/dev/null 2>&1 || die "MariaDB 未启动"

mysql --protocol=socket -uroot <<SQL
CREATE DATABASE IF NOT EXISTS keystone;
CREATE DATABASE IF NOT EXISTS glance;
CREATE DATABASE IF NOT EXISTS placement;
CREATE DATABASE IF NOT EXISTS nova_api;
CREATE DATABASE IF NOT EXISTS nova;
CREATE DATABASE IF NOT EXISTS nova_cell0;
CREATE DATABASE IF NOT EXISTS neutron;
GRANT ALL PRIVILEGES ON keystone.*   TO 'keystone'@'localhost'  IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON keystone.*   TO 'keystone'@'%'          IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON glance.*     TO 'glance'@'localhost'    IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON glance.*     TO 'glance'@'%'            IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON placement.*  TO 'placement'@'localhost' IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON placement.*  TO 'placement'@'%'         IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova_api.*   TO 'nova'@'localhost'      IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova_api.*   TO 'nova'@'%'              IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova.*       TO 'nova'@'localhost'      IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova.*       TO 'nova'@'%'              IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova_cell0.* TO 'nova'@'localhost'      IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON nova_cell0.* TO 'nova'@'%'              IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON neutron.*    TO 'neutron'@'localhost'   IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON neutron.*    TO 'neutron'@'%'           IDENTIFIED BY '${ADMIN_PASS}';
GRANT ALL PRIVILEGES ON *.*          TO 'root'@'${MGMT_IP%.*}.%' IDENTIFIED BY '${ADMIN_PASS}' WITH GRANT OPTION;
FLUSH PRIVILEGES;
SQL
need_ok "数据库/账号创建失败"

# ---- RabbitMQ ----
systemctl enable --now rabbitmq-server >/dev/null 2>&1
for i in $(seq 1 40); do rabbitmqctl status >/dev/null 2>&1 && break; sleep 2; done
rabbitmqctl add_user openstack "$ADMIN_PASS" >/dev/null 2>&1 || rabbitmqctl change_password openstack "$ADMIN_PASS" >/dev/null 2>&1
rabbitmqctl set_permissions openstack ".*" ".*" ".*" >/dev/null 2>&1
rabbitmq-plugins enable rabbitmq_management >/dev/null 2>&1 || true

# ---- Memcached ----
if [ -f /etc/sysconfig/memcached ]; then
  sed -i "s|^OPTIONS=.*|OPTIONS=\"-l 127.0.0.1,${MGMT_IP} -m 512 -c 4096\"|" /etc/sysconfig/memcached
  grep -q '^OPTIONS' /etc/sysconfig/memcached || \
    echo "OPTIONS=\"-l 127.0.0.1,${MGMT_IP} -m 512 -c 4096\"" >> /etc/sysconfig/memcached
fi
systemctl enable --now memcached >/dev/null 2>&1
need_ok "Memcached 启动失败"

ss -lntp 2>/dev/null | grep -q ":3306" || die "3306 未监听"
ss -lntp 2>/dev/null | grep -q ":5672" || die "5672 未监听"
ss -lntp 2>/dev/null | grep -q ":11211" || die "11211 未监听"
c_ok "基础服务就绪（3306 / 5672 / 11211）"

########## 5. Keystone 认证服务 ################################################
step "4/9 部署 Keystone 认证服务"

dnf install -y openstack-keystone python3-openstackclient python3-osc-placement >/dev/null 2>&1 || die "Keystone 安装失败"

cat > /etc/keystone/keystone.conf <<EOF
[DEFAULT]
log_dir = /var/log/keystone

[database]
connection = mysql+pymysql://keystone:${ADMIN_PASS}@${MGMT_IP}/keystone
max_retries = -1

[token]
provider = fernet

[cache]
enabled = true
backend = oslo_cache.memcache_pool
memcached_servers = ${MGMT_IP}:11211
EOF
chown root:keystone /etc/keystone/keystone.conf
chmod 640 /etc/keystone/keystone.conf

su -s /bin/sh -c "keystone-manage db_sync" keystone || die "keystone db_sync 失败"
keystone-manage fernet_setup --keystone-user keystone --keystone-group keystone
keystone-manage credential_setup --keystone-user keystone --keystone-group keystone

keystone-manage bootstrap \
  --bootstrap-password "$ADMIN_PASS" \
  --bootstrap-admin-url    "${CTRL}:5000/v3/" \
  --bootstrap-internal-url "${CTRL}:5000/v3/" \
  --bootstrap-public-url   "${CTRL}:5000/v3/" \
  --bootstrap-region-id RegionOne || die "keystone bootstrap 失败"

# Apache + mod_wsgi 承载
cp -f /usr/share/keystone/wsgi-keystone.conf /etc/httpd/conf.d/wsgi-keystone.conf
systemctl enable --now httpd >/dev/null 2>&1
systemctl restart httpd
for i in $(seq 1 20); do curl -s -o /dev/null "${CTRL}:5000/v3" && break; sleep 2; done
curl -s -o /dev/null -w "" "${CTRL}:5000/v3" || die "Keystone 未响应 5000"

cat > /root/admin-openrc <<EOF
export OS_PROJECT_DOMAIN_NAME=Default
export OS_USER_DOMAIN_NAME=Default
export OS_PROJECT_NAME=admin
export OS_USERNAME=admin
export OS_PASSWORD=${ADMIN_PASS}
export OS_AUTH_URL=${CTRL}:5000/v3
export OS_IDENTITY_API_VERSION=3
export OS_IMAGE_API_VERSION=2
EOF
chmod 600 /root/admin-openrc

# 环境变量自动加载：登录 shell / 交互 shell / 非交互 ssh 三种场景都覆盖
cat > /etc/profile.d/openstack-admin.sh <<'EOS'
# OpenStack 管理环境变量：登录 shell 自动加载 admin-openrc
# 仅对 root 生效，且只在凭据文件可读时加载；已设置过则不重复覆盖
if [ "$(id -u)" = "0" ] && [ -r /root/admin-openrc ] && [ -z "${OS_AUTH_URL:-}" ]; then
    . /root/admin-openrc
fi
EOS
chmod 644 /etc/profile.d/openstack-admin.sh
# .bash_profile 会加载 .bashrc，因此交互式与登录式一并覆盖
grep -q "admin-openrc" /root/.bashrc || cat >> /root/.bashrc <<'EOS'

# OpenStack 管理环境（自动加载 admin-openrc）
[ -r /root/admin-openrc ] && [ -z "${OS_AUTH_URL:-}" ] && . /root/admin-openrc
EOS
# 非交互式 ssh（ssh root@host "openstack ..."）不读 .bashrc，用 BASH_ENV 兜底
grep -q "^BASH_ENV=" /etc/environment 2>/dev/null || echo "BASH_ENV=/etc/profile.d/openstack-admin.sh" >> /etc/environment
# shellcheck disable=SC1091
. /root/admin-openrc
openstack token issue -f value -c id >/dev/null 2>&1 || die "admin 取 token 失败"

# 服务项目 + 各服务账号
openstack project create --domain default --description "Service Project" service >/dev/null 2>&1 || true
for u in glance placement nova neutron; do
  openstack user create --domain default --password "$ADMIN_PASS" "$u" >/dev/null 2>&1 || \
    openstack user set --password "$ADMIN_PASS" "$u" >/dev/null 2>&1
  openstack role add --project service --user "$u" admin >/dev/null 2>&1 || true
done

# 服务与 endpoint（幂等）
mk_service() {  # $1=name $2=type $3=url
  openstack service create --name "$1" --description "$1" "$2" >/dev/null 2>&1 || true
  for iface in public internal admin; do
    openstack endpoint create --region RegionOne "$2" "$iface" "$3" >/dev/null 2>&1 || true
  done
}
mk_service keystone  identity  "${CTRL}:5000"
mk_service glance    image     "${CTRL}:9292"
mk_service placement placement "${CTRL}:8778"
mk_service nova      compute   "${CTRL}:8774/v2.1"
mk_service neutron   network   "${CTRL}:9696"

# 清掉 bootstrap 自动创建但无 endpoint 的重复 identity 服务
for id in $(openstack service list -f value -c ID -c Name 2>/dev/null | awk '$2=="keystone"{print $1}'); do
  n=$(openstack endpoint list --service "$id" -f value -c ID 2>/dev/null | wc -l)
  [ "$n" -eq 0 ] && openstack service delete "$id" >/dev/null 2>&1 && log "清理重复服务 $id"
done

c_ok "Keystone 就绪，服务目录已注册"

########## 6. Glance 镜像服务 ##################################################
step "5/9 部署 Glance 镜像服务"

dnf install -y openstack-glance >/dev/null 2>&1 || die "Glance 安装失败"

cat > /etc/glance/glance-api.conf <<EOF
[DEFAULT]
transport_url = rabbit://openstack:${ADMIN_PASS}@${MGMT_IP}:5672/
bind_host = ${MGMT_IP}
bind_port = 9292
log_file = /var/log/glance/api.log

[database]
connection = mysql+pymysql://glance:${ADMIN_PASS}@${MGMT_IP}/glance

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT_IP}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = glance
password = ${ADMIN_PASS}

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
su -s /bin/sh -c "glance-manage db_sync" glance || die "glance db_sync 失败"
systemctl enable --now openstack-glance-api >/dev/null 2>&1
for i in $(seq 1 20); do ss -lnt | grep -q ":9292" && break; sleep 2; done
ss -lnt | grep -q ":9292" || die "Glance 9292 未监听"
c_ok "Glance 就绪（file 后端，/var/lib/glance/images）"

########## 7. Placement + Nova #################################################
step "6/9 部署 Placement 与 Nova 计算服务"

dnf install -y openstack-placement-api >/dev/null 2>&1 || die "Placement 安装失败"
mkdir -p /var/log/placement && chown placement:placement /var/log/placement

cat > /etc/placement/placement.conf <<EOF
[DEFAULT]
debug = false

[placement_database]
connection = mysql+pymysql://placement:${ADMIN_PASS}@${MGMT_IP}/placement

[api]
auth_strategy = keystone

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT_IP}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = placement
password = ${ADMIN_PASS}
EOF
chown root:placement /etc/placement/placement.conf
chmod 640 /etc/placement/placement.conf

su -s /bin/sh -c "placement-manage db sync" placement || die "placement db sync 失败"
systemctl restart httpd
for i in $(seq 1 20); do ss -lnt | grep -q ":8778" && break; sleep 2; done
ss -lnt | grep -q ":8778" || die "Placement 8778 未监听"

dnf install -y openstack-nova-api openstack-nova-conductor openstack-nova-scheduler \
               openstack-nova-novncproxy openstack-nova-compute >/dev/null 2>&1 || \
  die "Nova 安装失败（常见原因：仓库 SP 版本与系统不匹配，导致 systemd/libvirt 依赖冲突）"

# 有 KVM 用硬件加速，没有则退化为纯软件模拟（QEMU TCG，性能低但能跑）
if [ -e /dev/kvm ] && grep -qE '(vmx|svm)' /proc/cpuinfo; then
  VIRT_TYPE=kvm; CPU_MODE=host-passthrough
  c_ok "检测到 KVM，启用硬件加速"
else
  VIRT_TYPE=qemu; CPU_MODE=none
  c_warn "未检测到 /dev/kvm，退化为 QEMU 软件模拟（virt_type=qemu）"
fi

mkdir -p /var/lib/nova/tmp /var/log/nova
chown -R nova:nova /var/lib/nova /var/log/nova

cat > /etc/nova/nova.conf <<EOF
[DEFAULT]
log_dir = /var/log/nova
state_path = /var/lib/nova
instances_path = /var/lib/nova/instances
transport_url = rabbit://openstack:${ADMIN_PASS}@${MGMT_IP}:5672/
my_ip = ${MGMT_IP}
use_neutron = true
firewall_driver = nova.virt.firewall.NoopFirewallDriver
enabled_apis = osapi_compute,metadata
metadata_listen = ${MGMT_IP}
metadata_listen_port = 8775
compute_driver = libvirt.LibvirtDriver
# 宿主机重启后自动把之前运行的实例拉起来（默认 False，不设的话重启后实例全是 SHUTOFF）
resume_guests_state_on_host_boot = True

[api]
auth_strategy = keystone

[api_database]
connection = mysql+pymysql://nova:${ADMIN_PASS}@${MGMT_IP}/nova_api

[database]
connection = mysql+pymysql://nova:${ADMIN_PASS}@${MGMT_IP}/nova

[glance]
api_servers = ${CTRL}:9292

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT_IP}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = nova
password = ${ADMIN_PASS}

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
password = ${ADMIN_PASS}

[neutron]
auth_type = password
auth_url = ${CTRL}:5000
project_domain_name = Default
user_domain_name = Default
region_name = RegionOne
project_name = service
username = neutron
password = ${ADMIN_PASS}
service_metadata_proxy = true
metadata_proxy_shared_secret = ${META_SECRET}

[vnc]
enabled = true
server_listen = ${MGMT_IP}
server_proxyclient_address = ${MGMT_IP}
novncproxy_base_url = http://${MGMT_IP}:6080/vnc_auto.html

[libvirt]
virt_type = ${VIRT_TYPE}
cpu_mode = ${CPU_MODE}
images_type = qcow2
EOF
chown root:nova /etc/nova/nova.conf
chmod 640 /etc/nova/nova.conf

su -s /bin/sh -c "nova-manage api_db sync" nova || die "nova api_db sync 失败"
su -s /bin/sh -c "nova-manage cell_v2 create_cell --name=cell1 --verbose" nova >/dev/null 2>&1 || true
su -s /bin/sh -c "nova-manage db sync" nova || die "nova db sync 失败"
su -s /bin/sh -c "nova-manage cell_v2 map_cell0" nova >/dev/null 2>&1 || true

systemctl enable --now libvirtd >/dev/null 2>&1
for s in openstack-nova-api openstack-nova-scheduler openstack-nova-conductor \
         openstack-nova-novncproxy openstack-nova-compute; do
  systemctl enable --now "$s" >/dev/null 2>&1
done

# 等 compute 注册到 cell1 后再发现主机
for i in $(seq 1 30); do
  openstack compute service list -f value -c Binary 2>/dev/null | grep -q nova-compute && break
  sleep 4
done
su -s /bin/sh -c "nova-manage cell_v2 discover_hosts --verbose" nova >/dev/null 2>&1 || true

for p in 8774 8775 6080; do
  ss -lnt | grep -q ":${p}" || c_warn "端口 ${p} 未监听，请检查 Nova 日志"
done
c_ok "Placement / Nova 就绪"

########## 8. Neutron 网络（ML2 + OVS） ########################################
step "7/9 部署 Neutron 网络服务（ML2 + OVS）"

dnf install -y openstack-neutron openstack-neutron-ml2 openstack-neutron-openvswitch dnsmasq \
               conntrack-tools ipset >/dev/null 2>&1 || die "Neutron 安装失败"

# ---- OVS provider 桥 + veth 对（不动物理网卡 ens33）----
# 思路：br-ex 与 veth-ex 组成 OVS 侧，veth-host 是内核侧并持有网关 IP。
#       物理网卡保持原样，南北向流量经 iptables MASQUERADE 借用管理网出口。
systemctl enable --now openvswitch >/dev/null 2>&1
sleep 3

cat > /usr/local/sbin/ovs-provider-up.sh <<EOF
#!/bin/bash
ovs-vsctl br-exists ${PROV_BR} || ovs-vsctl add-br ${PROV_BR}
ip link show veth-ex >/dev/null 2>&1 || ip link add veth-ex type veth peer name veth-host
ip link set veth-ex up
ip link set veth-host up
ovs-vsctl list-ports ${PROV_BR} | grep -qx veth-ex || ovs-vsctl add-port ${PROV_BR} veth-ex
ip addr show veth-host | grep -q "${PROV_GW}/24" || ip addr add ${PROV_GW}/24 dev veth-host
iptables -t nat -C POSTROUTING -s ${PROV_CIDR} ! -d ${PROV_CIDR} -j MASQUERADE 2>/dev/null || \\
  iptables -t nat -A POSTROUTING -s ${PROV_CIDR} ! -d ${PROV_CIDR} -j MASQUERADE
iptables -C FORWARD -s ${PROV_CIDR} -j ACCEPT 2>/dev/null || iptables -A FORWARD -s ${PROV_CIDR} -j ACCEPT
iptables -C FORWARD -d ${PROV_CIDR} -j ACCEPT 2>/dev/null || iptables -A FORWARD -d ${PROV_CIDR} -j ACCEPT
# 重放 fip-nat.sh 记录下来的端口映射（iptables 规则重启即丢，靠这里恢复）
if [ -s /etc/openstack-fip-nat.rules ]; then
  while read -r fip hport vport; do
    [ -z "\$fip" ] && continue
    /usr/local/sbin/fip-nat.sh "\$fip" "\$hport" "\${vport:-22}" >/dev/null 2>&1 || true
  done < /etc/openstack-fip-nat.rules
fi
EOF
chmod +x /usr/local/sbin/ovs-provider-up.sh

cat > /etc/systemd/system/ovs-provider.service <<'EOF'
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
EOF
systemctl daemon-reload
systemctl enable ovs-provider.service >/dev/null 2>&1
/usr/local/sbin/ovs-provider-up.sh || die "provider 网络搭建失败"

# ---- Neutron 配置 ----
ln -sf /etc/neutron/plugins/ml2/ml2_conf.ini /etc/neutron/plugin.ini

cat > /etc/neutron/neutron.conf <<EOF
[DEFAULT]
core_plugin = ml2
service_plugins = router
transport_url = rabbit://openstack:${ADMIN_PASS}@${MGMT_IP}:5672/
auth_strategy = keystone
state_path = /var/lib/neutron
allow_overlapping_ips = true
notify_nova_on_port_status_changes = true
notify_nova_on_port_data_changes = true
bind_host = ${MGMT_IP}
bind_port = 9696
log_file = /var/log/neutron/server.log

[database]
connection = mysql+pymysql://neutron:${ADMIN_PASS}@${MGMT_IP}/neutron

[keystone_authtoken]
www_authenticate_uri = ${CTRL}:5000
auth_url = ${CTRL}:5000
memcached_servers = ${MGMT_IP}:11211
auth_type = password
project_domain_name = Default
user_domain_name = Default
project_name = service
username = neutron
password = ${ADMIN_PASS}

[nova]
auth_type = password
auth_url = ${CTRL}:5000
project_domain_name = Default
project_name = service
user_domain_name = Default
region_name = RegionOne
username = nova
password = ${ADMIN_PASS}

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
bridge_mappings = provider:${PROV_BR}
local_ip = ${MGMT_IP}

[agent]
tunnel_types = vxlan
l2_population = false

[securitygroup]
firewall_driver = neutron.agent.firewall.NoopFirewallDriver
enable_security_group = true
EOF

cat > /etc/neutron/dhcp_agent.ini <<'EOF'
[DEFAULT]
interface_driver = openvswitch
dhcp_driver = neutron.agent.linux.dhcp.Dnsmasq
enable_isolated_metadata = true
force_metadata = true
EOF

cat > /etc/neutron/l3_agent.ini <<'EOF'
[DEFAULT]
interface_driver = openvswitch
external_network_bridge =
agent_mode = legacy
EOF

cat > /etc/neutron/metadata_agent.ini <<EOF
[DEFAULT]
nova_metadata_host = ${MGMT_IP}
nova_metadata_port = 8775
metadata_proxy_shared_secret = ${META_SECRET}
EOF

mkdir -p /var/lib/neutron/tmp /var/log/neutron
chown -R neutron:neutron /var/lib/neutron /var/log/neutron

su -s /bin/sh -c "neutron-db-manage --config-file /etc/neutron/neutron.conf \
  --config-file /etc/neutron/plugins/ml2/ml2_conf.ini upgrade head" neutron >/dev/null 2>&1 || \
  die "neutron db upgrade 失败"

for s in neutron-server neutron-openvswitch-agent neutron-dhcp-agent neutron-l3-agent neutron-metadata-agent; do
  systemctl enable --now "$s" >/dev/null 2>&1
done
sleep 20

ALIVE=$(openstack network agent list -f value -c Alive 2>/dev/null | grep -c True)
log "存活 neutron agent 数: ${ALIVE}/4"
[ "${ALIVE}" -ge 4 ] || c_warn "agent 未全部 UP，稍后可再执行 openstack network agent list 观察"
c_ok "Neutron 就绪"

########## 9. Horizon 控制台 ##################################################
if [ "$SKIP_HORIZON" = "0" ]; then
  step "8/9 部署 Horizon 控制台"

  dnf install -y openstack-dashboard >/dev/null 2>&1 || die "Horizon 安装失败"

  # 放开请求体体积限制：httpd 继承的限制会让大镜像（实测阈值 1GiB）上传直接返回 413，
  # 而 Horizon 前端的错误处理会把失败吞掉，最终误报成
  # "TypeError: Cannot read properties of undefined (reading 'data')"
  if ! grep -q "LimitRequestBody" /etc/httpd/conf.d/openstack-dashboard.conf 2>/dev/null; then
    sed -i '/WSGIProcessGroup horizon/a\    LimitRequestBody 0\n    WSGIChunkedRequest On' \
      /etc/httpd/conf.d/openstack-dashboard.conf
  fi

  cp -f /etc/openstack-dashboard/local_settings "/etc/openstack-dashboard/local_settings.bak.${TS}" 2>/dev/null || true

  # 覆盖式追加：全部用变量，避免依赖 crudini
  if ! grep -q "openEuler all-in-one overrides" /etc/openstack-dashboard/local_settings; then
    cat >> /etc/openstack-dashboard/local_settings <<EOF

# ================= openEuler all-in-one overrides =================
DEBUG = False
ALLOWED_HOSTS = ["*"]
WEBROOT = "/dashboard/"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True

OPENSTACK_HOST = "${MGMT_IP}"
OPENSTACK_KEYSTONE_URL = "${CTRL}:5000/v3"
OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT = False
OPENSTACK_API_VERSIONS = {"identity": 3, "image": 2, "volume": 3, "compute": 2}
OPENSTACK_KEYSTONE_DEFAULT_DOMAIN = "Default"
OPENSTACK_KEYSTONE_DEFAULT_ROLE = "member"

# 登录页的 region 下拉必须从这里取，缺失会报 "Invalid region None"
AVAILABLE_REGIONS = [(OPENSTACK_KEYSTONE_URL, "RegionOne")]

SESSION_ENGINE = "django.contrib.sessions.backends.cache"
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.memcached.PyMemcacheCache",
        "LOCATION": "${MGMT_IP}:11211",
    },
}

OPENSTACK_NEUTRON_NETWORK = {
    "enable_router": True,
    "enable_quotas": True,
    "enable_ipv6": False,
    "enable_distributed_router": False,
    "enable_ha_router": False,
    "enable_lb": False,
    "enable_firewall": False,
    "enable_vpn": False,
    "enable_fip_topology_check": True,
}

SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
CSRF_COOKIE_HTTPONLY = False
EOF
  fi

  # --- Font Awesome 4 兼容修正 ---
  # openEuler 自带 XStatic-Font-Awesome 6.x（无 font-awesome.scss），
  # 而 Horizon 23.1 的 scss 是按 FA4 目录结构写的，缺文件会导致 compress 失败、httpd 起不来。
  XD=$(python3 - <<'PY'
import os, xstatic.pkg.font_awesome as f
print(os.path.join(os.path.dirname(f.__file__), "data"))
PY
)
  if [ -d "$XD" ]; then
    if [ -d /usr/share/font-awesome-web/scss ]; then
      [ -d "$XD/scss" ] && [ ! -L "$XD/scss" ] && mv "$XD/scss" "$XD/scss.fa6.bak"
      [ -L "$XD/scss" ] || ln -s /usr/share/font-awesome-web/scss "$XD/scss"
      log "已把 xstatic font_awesome/scss 指向 FA4 版本"
    else
      c_warn "未找到 /usr/share/font-awesome-web/scss，若图标异常请手工处理"
    fi
    # CSS 编译好了但字体文件缺失时，图标会显示成空白方块，必须一并补齐
    mkdir -p "$XD/fonts"
    for f in fontawesome-webfont.eot fontawesome-webfont.ttf fontawesome-webfont.woff \
             fontawesome-webfont.woff2 FontAwesome.otf; do
      [ -f "/usr/share/fonts/fontawesome/$f" ] && cp -f "/usr/share/fonts/fontawesome/$f" "$XD/fonts/"
    done
    ls "$XD/fonts" | grep -q woff2 && log "已补齐 FA4 字体文件"
  fi

  # --- 编译静态资源（collectstatic + compress）---
  pushd /usr/share/openstack-dashboard >/dev/null
  python3 manage.py collectstatic --noinput --clear -v0 >/dev/null 2>&1 || c_warn "collectstatic 有告警"
  python3 manage.py compress --force -v0 >/dev/null 2>&1 || die "Horizon 静态资源压缩失败（检查 scss/字体）"
  popd >/dev/null

  systemctl restart httpd
  for i in $(seq 1 20); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "${CTRL}/dashboard/auth/login/")
    [ "$code" = "200" ] && break
    sleep 2
  done
  [ "$code" = "200" ] || die "Horizon 登录页返回 $code，检查 /var/log/httpd/openstack-dashboard-error_log"
  c_ok "Horizon 就绪: ${CTRL}/dashboard"
else
  step "8/9 跳过 Horizon（--skip-horizon）"
fi

########## 10. 网络 / 规格 / 密钥 / 镜像 #######################################
step "9/9 初始化云资源（网络/路由/规格/密钥/镜像）"

# 外部网络（provider / flat / br-ex）
openstack network show provider >/dev/null 2>&1 || \
  openstack network create --share --external \
    --provider-physical-network provider --provider-network-type flat provider >/dev/null
openstack subnet show provider-subnet >/dev/null 2>&1 || \
  openstack subnet create --network provider --no-dhcp \
    --subnet-range "${PROV_CIDR}" --gateway "${PROV_GW}" \
    --allocation-pool "start=${PROV_POOL_START},end=${PROV_POOL_END}" provider-subnet >/dev/null

# 租户网络（VXLAN）
openstack network show "${TENANT_NET}" >/dev/null 2>&1 || openstack network create "${TENANT_NET}" >/dev/null
openstack subnet show "${TENANT_NET}-subnet" >/dev/null 2>&1 || \
  openstack subnet create --network "${TENANT_NET}" \
    --subnet-range "${TENANT_CIDR}" --gateway "${TENANT_GW}" \
    --dns-nameserver 223.5.5.5 "${TENANT_NET}-subnet" >/dev/null

# 路由：把租户网接到外部网
openstack router show router >/dev/null 2>&1 || openstack router create router >/dev/null
openstack router set router --external-gateway provider >/dev/null 2>&1 || true
openstack router add subnet router "${TENANT_NET}-subnet" >/dev/null 2>&1 || true

# 规格
openstack flavor show m1.tiny >/dev/null 2>&1 || \
  openstack flavor create --id 1 --vcpus 1 --ram 512 --disk 1 m1.tiny >/dev/null

# 密钥对
[ -f /root/.ssh/id_rsa ] || ssh-keygen -t rsa -b 2048 -N "" -f /root/.ssh/id_rsa -q
openstack keypair show mykey >/dev/null 2>&1 || openstack keypair create --public-key /root/.ssh/id_rsa.pub mykey >/dev/null

# 安全组规则（防火墙驱动为 Noop，规则只做 API 层记录）
openstack security group rule create --proto icmp --remote-ip 0.0.0.0/0 default >/dev/null 2>&1 || true
openstack security group rule create --proto tcp --dst-port 22 --remote-ip 0.0.0.0/0 default >/dev/null 2>&1 || true

# 镜像：cirros 官方源常断连/返回假页面，这里按顺序探测真实大小
if ! openstack image show cirros >/dev/null 2>&1; then
  cd /root
  IMG_OK=0
  for u in \
    "https://github.com/cirros-dev/cirros/releases/download/0.6.2/cirros-0.6.2-x86_64-disk.img" \
    "https://tarballs.opendev.org/openstack/cirros/0.6.2/cirros-0.6.2-x86_64-disk.img" \
    "http://download.cirros-cloud.net/0.6.2/cirros-0.6.2-x86_64-disk.img"; do
    log "尝试下载: $u"
    curl -sL --max-time 600 -o cirros.img "$u" || continue
    # 正常镜像约 21MB，小于 5MB 说明拿到的是错误页
    if [ "$(stat -c%s cirros.img 2>/dev/null || echo 0)" -gt 5000000 ]; then IMG_OK=1; break; fi
  done
  [ "$IMG_OK" = "1" ] || c_warn "镜像下载失败，请手工 openstack image create 导入"
  if [ "$IMG_OK" = "1" ]; then
    openstack image create --disk-format qcow2 --container-format bare \
      --file /root/cirros.img --public cirros >/dev/null
    c_ok "镜像 cirros 已导入"
  fi
fi

# 端口映射工具：把 主机:端口 映射到 浮动IP:虚机端口
cat > /usr/local/sbin/fip-nat.sh <<'EOF'
#!/bin/bash
# 用法: fip-nat.sh <浮动IP> <主机端口> [虚机端口]
set -e
FIP=$1; HPORT=$2; VPORT=${3:-22}
HOSTIP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')
[ -z "$FIP" ] && { echo "usage: fip-nat.sh <floating_ip> <host_port> [vm_port]"; exit 1; }
# 外部进来的流量走 PREROUTING；本机自己访问走 OUTPUT，两条都要
for CH in PREROUTING OUTPUT; do
  iptables -t nat -C $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} -j DNAT --to-destination ${FIP}:${VPORT} 2>/dev/null || \
    iptables -t nat -A $CH -d ${HOSTIP}/32 -p tcp --dport ${HPORT} -j DNAT --to-destination ${FIP}:${VPORT}
done
iptables -t nat -C POSTROUTING -d ${FIP}/32 -p tcp --dport ${VPORT} -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -d ${FIP}/32 -p tcp --dport ${VPORT} -j MASQUERADE
iptables -C FORWARD -d ${FIP}/32 -p tcp --dport ${VPORT} -j ACCEPT 2>/dev/null || \
  iptables -A FORWARD -d ${FIP}/32 -p tcp --dport ${VPORT} -j ACCEPT
# 持久化：同一组映射只记一次，开机由 ovs-provider.service 重放
touch /etc/openstack-fip-nat.rules
grep -qxF "${FIP} ${HPORT} ${VPORT}" /etc/openstack-fip-nat.rules || \
  echo "${FIP} ${HPORT} ${VPORT}" >> /etc/openstack-fip-nat.rules
echo "OK: ${HOSTIP}:${HPORT} -> ${FIP}:${VPORT}"
EOF
chmod +x /usr/local/sbin/fip-nat.sh

########## 11. 测试虚机 ########################################################
if [ "$SKIP_VM" = "0" ] && openstack image show cirros >/dev/null 2>&1; then
  log "创建测试虚机 test-vm ..."
  NET_ID=$(openstack network show "${TENANT_NET}" -f value -c id)
  openstack server show test-vm >/dev/null 2>&1 && { openstack server delete test-vm; sleep 5; }
  openstack server create --flavor m1.tiny --image cirros --nic "net-id=${NET_ID}" \
    --security-group default --key-name mykey test-vm >/dev/null 2>&1 || c_warn "虚机创建请求失败"

  for i in $(seq 1 48); do
    ST=$(openstack server show test-vm -f value -c status 2>/dev/null)
    [ "$ST" = "ACTIVE" ] && { c_ok "test-vm ACTIVE"; break; }
    [ "$ST" = "ERROR" ] && { c_warn "test-vm 进入 ERROR，查看 /var/log/nova/nova-compute.log"; break; }
    sleep 10
  done

  if [ "$(openstack server show test-vm -f value -c status 2>/dev/null)" = "ACTIVE" ]; then
    FIP=$(openstack floating ip create provider -f value -c floating_ip_address 2>/dev/null | tail -1)
    openstack server add floating ip test-vm "$FIP" >/dev/null 2>&1 || true
    log "浮动 IP: ${FIP}"
  fi
fi

########## 12. 收尾汇总 ########################################################
echo
echo "=============================================================="
echo "== 部署完成"
echo "=============================================================="
. /root/admin-openrc

printf "%-24s %s\n" "控制台"      "${CTRL}/dashboard"
printf "%-24s %s\n" "账号"        "admin / ${ADMIN_PASS}（域 Default）"
printf "%-24s %s\n" "OpenStack"   "Antelope (2023.1) / RPM 原生安装"
printf "%-24s %s\n" "虚拟化"      "${VIRT_TYPE}（$([ "$VIRT_TYPE" = kvm ] && echo 硬件加速 || echo 软件模拟,性能较低)）"
echo
echo "--- 服务 ---"
openstack service list -f value -c Name -c Type 2>/dev/null | sed 's/^/  /'
echo "--- 计算节点 ---"
openstack compute service list -f value -c Binary -c State -c Status 2>/dev/null | sed 's/^/  /'
echo "--- 网络代理 ---"
openstack network agent list -f value -c "Agent Type" -c Alive 2>/dev/null | sed 's/^/  /'
echo "--- 实例 ---"
openstack server list 2>/dev/null | sed 's/^/  /'
echo "--- 端口 ---"
ss -lntp 2>/dev/null | awk '{print $4}' | grep -E ":(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)$" | sort -u | tr '\n' ' '
echo
echo "--- 资源 ---"
free -h | head -2 | sed 's/^/  /'
echo
echo "日志: $LOG"
echo "端口映射: /usr/local/sbin/fip-nat.sh <浮动IP> <主机端口> [虚机端口]"
echo "注意: iptables 规则重启后丢失，需重跑 /usr/local/sbin/ovs-provider-up.sh"
