#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upload the i18n frontend files to the lab host over SSH stdin (no SFTP)."""
import base64
import os
import re
import sys

import paramiko

HOST, USER, PWD = "192.168.43.5", "root", "Xiong#123456"
ROOT_LOCAL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def bundle_files():
    html = open(os.path.join(ROOT_LOCAL, "platform/frontend/dist/index.html"), encoding="utf-8").read()
    js = re.search(r"assets/(index-[A-Za-z0-9_-]+\.js)", html).group(1)
    css = re.search(r"assets/(index-[A-Za-z0-9_-]+\.css)", html).group(1)
    return [
        "platform/frontend/src/App.vue",
        "platform/frontend/src/main.js",
        "platform/frontend/src/router.js",
        "platform/frontend/src/i18n.js",
        "platform/frontend/src/i18n/zh-en.json",
        "platform/frontend/dist/index.html",
        "platform/frontend/dist/assets/" + js,
        "platform/frontend/dist/assets/" + css,
    ]

FILES = bundle_files()


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, 22, USER, PWD, timeout=20, look_for_keys=False, allow_agent=False)
    transport = client.get_transport()
    for rel in FILES:
        local = os.path.join(ROOT_LOCAL, rel)
        remote = "/root/" + rel
        with open(local, "rb") as fh:
            payload = base64.b64encode(fh.read())
        chan = transport.open_session()
        chan.settimeout(120)
        chan.exec_command("mkdir -p '%s' && base64 -d > '%s'" % (os.path.dirname(remote), remote))
        chan.sendall(payload)
        chan.shutdown_write()
        err = b""
        while chan.recv_ready():
            chan.recv(65536)
        while chan.recv_stderr_ready():
            err += chan.recv_stderr(65536)
        code = chan.recv_exit_status()
        if code != 0:
            print("FAILED", rel, code, err.decode("utf-8", "replace"))
            return 1
        print("uploaded", rel, "->", remote, len(payload))
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
