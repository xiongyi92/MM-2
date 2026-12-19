#!/bin/bash
# containerd 2.x 配置修正：sandbox 镜像换成阿里云、docker.io 走镜像加速
set -euo pipefail
python3 - <<'PY'
import re
p = '/etc/containerd/config.toml'
s = open(p).read()
s = re.sub(r"sandbox = '[^']*'", "sandbox = 'registry.aliyuncs.com/google_containers/pause:3.9'", s)
s = re.sub(
    r'\n\[plugins\."io\.containerd\.grpc\.v1\.cri"\.registry\.mirrors\]\n'
    r'(?:  \[plugins\."io\.containerd\.grpc\.v1\.cri"\.registry\.mirrors\."docker\.io"\]\n'
    r'    endpoint = \[[^\]]*\]\n)?', '\n', s)
open(p, 'w').write(s)
PY
mkdir -p /etc/containerd/certs.d/docker.io
cat > /etc/containerd/certs.d/docker.io/hosts.toml <<'EOF'
server = "https://registry-1.docker.io"

[host."https://docker.m.daocloud.io"]
  capabilities = ["pull", "resolve"]

[host."https://docker.1ms.run"]
  capabilities = ["pull", "resolve"]
EOF
systemctl restart containerd
sleep 2
systemctl is-active containerd
grep -n "sandbox =" /etc/containerd/config.toml
