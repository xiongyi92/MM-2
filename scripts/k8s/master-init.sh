#!/bin/bash
# 在 k8s-master (192.168.100.101) 上执行 kubeadm init
set -euo pipefail
K8SV=v1.30.14
REPO=registry.aliyuncs.com/google_containers
SOCK=unix:///run/containerd/containerd.sock

echo "=== [1/3] pull images $(date)"
kubeadm config images pull --image-repository $REPO --kubernetes-version $K8SV --cri-socket $SOCK

echo "=== [2/3] kubeadm init $(date)"
kubeadm init \
  --apiserver-advertise-address=192.168.100.101 \
  --image-repository $REPO \
  --kubernetes-version $K8SV \
  --pod-network-cidr=10.244.0.0/16 \
  --cri-socket $SOCK 2>&1 | tee /root/k8s-init.log

mkdir -p /root/.kube
cp -f /etc/kubernetes/admin.conf /root/.kube/config
chmod 600 /root/.kube/config
echo "=== [3/3] done $(date)"
