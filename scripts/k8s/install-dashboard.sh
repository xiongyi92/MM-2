#!/usr/bin/env bash
# 在 K8s 集群上部署官方 Kubernetes Dashboard v2.7.0（NodePort 30443 + admin-user Token 登录）
set -euo pipefail
export KUBECONFIG=${KUBECONFIG:-/root/kubeconfig}
DASH_VER=${DASH_VER:-v2.7.0}
NODE_PORT=${NODE_PORT:-30443}
MANIFEST=/root/k8s/dashboard-recommended.yaml
mkdir -p /root/k8s

echo "=== [1/5] 下载 Dashboard 清单 ${DASH_VER}"
if [ ! -s "$MANIFEST" ]; then
  curl -fsSL --max-time 60 -o "$MANIFEST" \
    "https://gh-proxy.com/https://raw.githubusercontent.com/kubernetes/dashboard/${DASH_VER}/aio/deploy/recommended.yaml" \
  || curl -fsSL --max-time 60 -o "$MANIFEST" \
    "https://raw.githubusercontent.com/kubernetes/dashboard/${DASH_VER}/aio/deploy/recommended.yaml"
fi
grep -E 'image:' "$MANIFEST"

echo "=== [2/5] 应用清单"
kubectl apply -f "$MANIFEST"

echo "=== [3/5] Service 改为 NodePort ${NODE_PORT}"
kubectl -n kubernetes-dashboard patch svc kubernetes-dashboard --type merge \
  -p "{\"spec\":{\"type\":\"NodePort\",\"ports\":[{\"port\":443,\"targetPort\":8443,\"nodePort\":${NODE_PORT}}]}}"

echo "=== [4/5] 创建管理员账号 admin-user（cluster-admin）"
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: ServiceAccount
metadata:
  name: admin-user
  namespace: kubernetes-dashboard
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: dashboard-admin-user
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: cluster-admin
subjects:
- kind: ServiceAccount
  name: admin-user
  namespace: kubernetes-dashboard
EOF

echo "=== [5/5] 等待 Pod 就绪并生成 Token"
kubectl -n kubernetes-dashboard rollout status deploy/kubernetes-dashboard --timeout=420s
kubectl -n kubernetes-dashboard rollout status deploy/dashboard-metrics-scraper --timeout=180s
kubectl -n kubernetes-dashboard create token admin-user --duration=8760h > /root/k8s/dashboard-token.txt
chmod 600 /root/k8s/dashboard-token.txt

# 主机端口映射（若已有 fip-nat.sh）
if [ -x /usr/local/sbin/fip-nat.sh ]; then
  /usr/local/sbin/fip-nat.sh 192.168.100.101 "$NODE_PORT" "$NODE_PORT"
fi

echo "=== 完成"
kubectl -n kubernetes-dashboard get pods -o wide
kubectl -n kubernetes-dashboard get svc
echo "URL: https://192.168.43.5:${NODE_PORT}/"
echo "Token 文件: /root/k8s/dashboard-token.txt"
