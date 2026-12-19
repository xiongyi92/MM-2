#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upload a local file to the host: python rup.py <local> <remote> [mode]"""
import sys, paramiko

HOST, USER, PWD = "192.168.43.5", "root", "Xiong#123456"

local, remote = sys.argv[1], sys.argv[2]
mode = int(sys.argv[3], 8) if len(sys.argv) > 3 else 0o644

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(HOST, 22, USER, PWD, timeout=20, look_for_keys=False, allow_agent=False)
sftp = c.open_sftp()
sftp.put(local, remote)
sftp.chmod(remote, mode)
print("uploaded %s -> %s (%d bytes)" % (local, remote, sftp.stat(remote).st_size))
sftp.close(); c.close()
