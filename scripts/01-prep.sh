#!/bin/bash
# 01-prep.sh — openEuler 24.03 单节点 OpenStack 环境准备
set -x

HOSTNAME_FQDN="openstack.localdomain"

# 1) 主机名与 hosts
hostnamectl set-hostname ${HOSTNAME_FQDN}
grep -q "${HOSTNAME_FQDN}" /etc/hosts || echo "192.168.43.5 ${HOSTNAME_FQDN} openstack" >> /etc/hosts

# 2) SELinux 调为 permissive（OpenStack 在 Enforcing 下大量路径权限受限）
sed -i 's/^SELINUX=enforcing/SELINUX=permissive/' /etc/selinux/config
setenforce 0 || true

# 3) 关闭 firewalld（实验环境；后续如需可改用放行端口）
systemctl disable --now firewalld || true

# 4) 时间同步
dnf install -y chrony || true
systemctl enable --now chronyd || true

# 5) 基础依赖
dnf install -y python3 python3-devel python3-pip gcc make libffi-devel openssl-devel \
               crudini wget curl vim tar net-tools iproute iputils bridge-utils \
               python3-PyMySQL python3-mod_wsgi || true

# 6) 内核参数：开启 IPv4 转发与网桥相关模块（Neutron 需要）
cat > /etc/sysctl.d/99-openstack.conf <<'EOF'
net.ipv4.ip_forward = 1
net.ipv4.conf.all.rp_filter = 0
net.ipv4.conf.default.rp_filter = 0
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
EOF
modprobe br_netfilter || true
echo "br_netfilter" > /etc/modules-load.d/openstack.conf
sysctl --system >/dev/null 2>&1

# 7) 校验
getenforce
systemctl is-active firewalld || true
hostname -f
sysctl net.ipv4.ip_forward
echo "PREP_DONE"
