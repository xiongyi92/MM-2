#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upload KubeSphere-optimization files (audit/clusters/devops + frontend) over SSH stdin."""
import base64
import os
import sys

import paramiko

HOST, USER, PWD = "192.168.43.5", "root", "Xiong#123456"
ROOT_LOCAL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = [
    "platform/backend/audit_center.py",
    "platform/backend/clusters.py",
    "platform/backend/devops.py",
    "platform/backend/server.py",
    "platform/backend/store.py",
    "platform/backend/iam.py",
    "platform/frontend/src/router.js",
    "platform/frontend/src/views/AuditView.vue",
    "platform/frontend/src/views/ClustersView.vue",
    "platform/frontend/src/views/DevopsView.vue",
    "platform/frontend/dist/index.html",
    "platform/frontend/dist/assets/index-x39Kigrc.js",
    "platform/frontend/dist/assets/index-11lNvcKA.css",
]


def main():
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, 22, USER, PWD, timeout=20, look_for_keys=False, allow_agent=False)
    transport = client.get_transport()
    failed = False
    for rel in FILES:
        local = os.path.join(ROOT_LOCAL, rel)
        remote = "/root/" + rel
        if not os.path.exists(local):
            print("MISSING", rel)
            failed = True
            continue
        with open(local, "rb") as fh:
            payload = base64.b64encode(fh.read())
        chan = transport.open_session()
        chan.settimeout(120)
        chan.exec_command("mkdir -p '%s' && base64 -d > '%s'" % (os.path.dirname(remote), remote))
        chan.sendall(payload)
        chan.shutdown_write()
        while chan.recv_ready():
            chan.recv(65536)
        err = b""
        while chan.recv_stderr_ready():
            err += chan.recv_stderr(65536)
        code = chan.recv_exit_status()
        if code != 0:
            print("FAILED", rel, code, err.decode("utf-8", "replace"))
            failed = True
        else:
            print("uploaded", rel, len(payload))
    client.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
