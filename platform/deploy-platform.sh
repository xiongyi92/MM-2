#!/bin/bash
# CloudOps 云管平台一键部署脚本（在物理主机 192.168.43.5 上执行）
# 用法：
#   bash deploy-platform.sh              # 全量部署（主机 Agent + 同步代码 + K8s 资源 + 端口映射）
#   bash deploy-platform.sh --sync-only  # 仅同步代码到 master 并重启平台 Pod（迭代开发用）
set -euo pipefail

PLATFORM_DIR=${PLATFORM_DIR:-/root/platform}
MASTER_IP=192.168.100.101
SSH_KEY=/root/.ssh/id_rsa
SSH_OPTS="-i $SSH_KEY -o StrictHostKeyChecking=no -o ConnectTimeout=8"
KUBECTL="kubectl --kubeconfig /root/kubeconfig"
NS=cloudops
APP_HOST=192.168.43.5
NODE_PORT=30888
AGENT_TOKEN=cloudops-agent-2026

log() { echo -e "\033[1;36m[$(date +%H:%M:%S)]\033[0m $*"; }

SYNC_ONLY=0
[ "${1:-}" = "--sync-only" ] && SYNC_ONLY=1

if [ "$SYNC_ONLY" = "0" ]; then
  log "[1/6] 检查依赖..."
  command -v kubectl >/dev/null || { echo "缺少 kubectl"; exit 1; }
  [ -f /root/kubeconfig ] || { echo "缺少 /root/kubeconfig"; exit 1; }
  [ -d "$PLATFORM_DIR/backend" ] || { echo "缺少 $PLATFORM_DIR/backend"; exit 1; }

  log "[2/6] 安装主机 Agent（端口 9199）..."
  mkdir -p /opt/cloudops-agent /data/backup
  cp -f "$PLATFORM_DIR/backend/agent.py" /opt/cloudops-agent/agent.py
  cp -f "$PLATFORM_DIR/k8s/cloudops-agent.service" /etc/systemd/system/cloudops-agent.service
  systemctl daemon-reload
  systemctl enable cloudops-agent >/dev/null 2>&1 || true
  systemctl restart cloudops-agent
  sleep 2
  systemctl is-active --quiet cloudops-agent || { echo "Agent 启动失败"; journalctl -u cloudops-agent -n 20 --no-pager; exit 1; }
  curl -s -H "X-Agent-Token: $AGENT_TOKEN" http://127.0.0.1:9199/health | grep -q '"ok"' || { echo "Agent 健康检查失败"; exit 1; }
  log "      Agent 已就绪：http://$APP_HOST:9199"
fi

log "[3/6] 同步平台代码到 master 节点（/opt/cloudops/app）..."
[ -f "$PLATFORM_DIR/frontend/dist/index.html" ] || { echo "缺少前端构建产物 $PLATFORM_DIR/frontend/dist/index.html，请先在 platform/frontend 执行 npm install && npm run build"; exit 1; }
ssh $SSH_OPTS root@$MASTER_IP "mkdir -p /opt/cloudops/app /opt/cloudops/data"
tar --exclude=node_modules -C "$PLATFORM_DIR" -czf - backend frontend k8s | ssh $SSH_OPTS root@$MASTER_IP "rm -rf /opt/cloudops/app/backend /opt/cloudops/app/frontend; tar -xzf - -C /opt/cloudops/app"
ssh $SSH_OPTS root@$MASTER_IP "ls /opt/cloudops/app/backend/server.py /opt/cloudops/app/frontend/dist/index.html >/dev/null"

if [ "$SYNC_ONLY" = "1" ]; then
  log "[sync] 重启平台 Deployment 使新代码生效..."
  $KUBECTL -n $NS rollout restart deploy/cloudops-platform
  $KUBECTL -n $NS rollout status deploy/cloudops-platform --timeout=120s
  log "完成，访问 http://$APP_HOST:$NODE_PORT"
  exit 0
fi

log "[4/6] 部署平台到 Kubernetes（命名空间 $NS）..."
$KUBECTL apply -f "$PLATFORM_DIR/k8s/platform.yaml"
$KUBECTL -n $NS rollout status deploy/cloudops-platform --timeout=180s

log "[5/6] 配置主机端口映射 $APP_HOST:$NODE_PORT -> $MASTER_IP:$NODE_PORT ..."
if [ -x /usr/local/sbin/fip-nat.sh ]; then
  /usr/local/sbin/fip-nat.sh $MASTER_IP $NODE_PORT $NODE_PORT || true
else
  echo "未找到 fip-nat.sh，跳过端口映射（可通过节点 IP:30888 访问）"
fi

log "[6/6] 验证平台..."
for i in $(seq 1 20); do
  if curl -s --max-time 5 "http://$APP_HOST:$NODE_PORT/api/health" | grep -q '"ok"'; then break; fi
  sleep 2
  if [ "$i" = "20" ]; then
    echo "健康检查失败"
    $KUBECTL -n $NS logs deploy/cloudops-platform --tail=30
    exit 1
  fi
done

echo
echo "=============================================="
echo " CloudOps 云管平台部署完成"
echo " 访问地址: http://$APP_HOST:$NODE_PORT"
echo " 默认账号: admin / Xiong123456"
echo "=============================================="
$KUBECTL -n $NS get pods -o wide
