#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upload appstore-related files (backend + frontend view) to the lab host over SSH stdin."""
import base64
import os
import sys

import paramiko

HOST, USER, PWD = "192.168.43.5", "root", "Xiong#123456"
ROOT_LOCAL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sys.argv[1:] or [
    "platform/backend/appstore.py",
    "platform/backend/server.py",
    "platform/backend/store.py",
    "platform/backend/iam.py",
    "platform/frontend/src/views/AppStoreView.vue",
    "platform/frontend/src/router.js",
]


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, 22, USER, PWD, timeout=20, look_for_keys=False, allow_agent=False)
    for rel in FILES:
        local = os.path.join(ROOT_LOCAL, rel)
        remote = "/root/" + rel
        raw = open(local, "rb").read()
        b64 = base64.b64encode(raw).decode()
        cmd = "mkdir -p %s && echo %s | base64 -d > %s" % (os.path.dirname(remote), b64, remote)
        stdin, stdout, stderr = client.exec_command(cmd, timeout=60)
        rc = stdout.channel.recv_exit_status()
        print("uploaded", rel, "->", remote, len(raw), "rc=%s" % rc)
        if rc != 0:
            print(stderr.read().decode(errors="replace"))
            return 1
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
