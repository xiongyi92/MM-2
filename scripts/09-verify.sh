#!/bin/bash
# 09-verify.sh — 最终验收
. /root/admin-openrc
B=http://192.168.43.5

echo "########## 1. Web 登录验证 ##########"
rm -f /tmp/ck.txt
CSRF=$(curl -s -c /tmp/ck.txt $B/dashboard/auth/login/ | grep -oE 'name="csrfmiddlewaretoken" value="[^"]+"' | sed 's/.*value="//;s/"//')
echo "csrf token len=${#CSRF}"
CODE=$(curl -s -b /tmp/ck.txt -c /tmp/ck.txt -o /tmp/after.html -w "%{http_code}" \
  -e $B/dashboard/auth/login/ \
  -d "csrfmiddlewaretoken=${CSRF}&username=admin&password=Xiong123456&region=RegionOne" \
  $B/dashboard/auth/login/)
echo "login POST -> HTTP $CODE"
grep -qE "Overview|Compute|实例|overview" /tmp/after.html && echo "dashboard content: OK (已进入控制台)" || echo "dashboard content: 未确认"

echo
echo "########## 2. 服务清单 ##########"
openstack service list -f value -c Name -c Type
echo "--- compute ---"
openstack compute service list -f value -c Binary -c Host -c State -c Status
echo "--- network agent ---"
openstack network agent list -f value -c "Agent Type" -c Alive -c State
echo "--- hypervisor ---"
openstack hypervisor list

echo
echo "########## 3. 实例与网络 ##########"
openstack server list
openstack floating ip list -f value -c "Floating IP Address" -c "Fixed IP Address"
openstack image list -f value -c Name -c Status

echo
echo "########## 4. systemd 开机自启 ##########"
for s in mariadb rabbitmq-server memcached httpd openvswitch ovs-provider \
         neutron-server neutron-openvswitch-agent neutron-dhcp-agent neutron-l3-agent neutron-metadata-agent \
         libvirtd openstack-nova-api openstack-nova-scheduler openstack-nova-conductor openstack-nova-novncproxy openstack-nova-compute \
         openstack-glance-api chronyd; do
  printf "%-38s %s\n" "$s" "$(systemctl is-enabled $s 2>/dev/null)/$(systemctl is-active $s 2>/dev/null)"
done

echo
echo "########## 5. 端口 ##########"
ss -lntp 2>/dev/null | awk '{print $4}' | grep -E ":(80|5000|8774|8775|8778|9292|9696|6080|3306|5672|11211)$" | sort -u | tr '\n' ' '
echo
echo "########## 6. 资源占用 ##########"
free -h | head -2
df -h / /var | tail -2
