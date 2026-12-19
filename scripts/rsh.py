#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal SSH runner for the lab host. Usage: python rsh.py "cmd" [timeout_sec]"""
import sys, paramiko

HOST = "192.168.43.5"
USER = "root"
PWD  = "Xiong#123456"

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "true"
    tmo = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(HOST, port=22, username=USER, password=PWD,
                timeout=20, banner_timeout=30, auth_timeout=30,
                look_for_keys=False, allow_agent=False)
    tr = cli.get_transport()
    tr.set_keepalive(30)
    chan = tr.open_session()
    chan.settimeout(tmo)
    chan.get_pty(width=200, height=50)
    chan.exec_command(cmd)
    out = b""
    while True:
        if chan.recv_ready():
            out += chan.recv(65536)
        elif chan.exit_status_ready():
            while chan.recv_ready():
                out += chan.recv(65536)
            break
        else:
            import time; time.sleep(0.05)
    code = chan.recv_exit_status()
    sys.stdout.write(out.decode("utf-8", "replace"))
    sys.stdout.write("\n[EXIT=%d]\n" % code)
    cli.close()

if __name__ == "__main__":
    main()
