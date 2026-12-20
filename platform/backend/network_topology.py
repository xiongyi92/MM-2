# -*- coding: utf-8 -*-
"""OpenStack 网络拓扑发现与实时流量监控。

拓扑发现：Neutron 网络/子网/路由/端口 + Nova 实例 + 浮动 IP 自动组装节点与链路。
实时流量：主机 Agent /network/ifstats 采集 OVS Interface 字节计数，按 Neutron 端口
（external_ids.iface-id）映射到链路并计算两次采样之间的 bps 速率。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import agent_client
from os_client import os_client
from util import HttpError, log, now_str

_RATE_LOCK = threading.Lock()
_RATE_CACHE = {"ts": 0.0, "data": None}
_RATE_MIN_INTERVAL = 0.8
_SAMPLE = {"ts": 0.0, "bytes": {}, "history": []}
_MAX_HISTORY = 60

_ZERO_METRICS = {
    "rx_bps": 0.0, "tx_bps": 0.0,
    "rx_bytes": 0, "tx_bytes": 0,
    "rx_packets": 0, "tx_packets": 0,
    "iface": "", "iface_id": "",
}


def _short(text, n=24):
    s = str(text or "")
    return s if len(s) <= n else s[:n - 1] + "…"


def _first_ip(port):
    for fi in (port or {}).get("fixed_ips") or []:
        if fi.get("ip_address"):
            return fi["ip_address"]
    return ""


def _fetch_ifstats():
    res = agent_client.get("/network/ifstats", timeout=8)
    if isinstance(res, dict) and isinstance(res.get("data"), dict):
        return res["data"]
    return res if isinstance(res, dict) else {}


def _bytes_map(snap):
    out = {}
    for it in snap.get("interfaces") or []:
        pid = str(it.get("iface_id") or "")
        name = str(it.get("name") or "")
        key = pid or ("name:" + name)
        if not name and not pid:
            continue
        out[key] = {
            "rx_bytes": int(it.get("rx_bytes") or 0),
            "tx_bytes": int(it.get("tx_bytes") or 0),
            "rx_packets": int(it.get("rx_packets") or 0),
            "tx_packets": int(it.get("tx_packets") or 0),
            "rx_errors": int(it.get("rx_errors") or 0),
            "tx_errors": int(it.get("tx_errors") or 0),
            "name": name, "iface_id": pid,
            "vm_id": str(it.get("vm_id") or ""), "mac": str(it.get("mac") or ""),
        }
    return out


def _sample_ifstats():
    """采样 Agent OVS 接口计数并计算与上次采样之间的速率（bps）"""
    now = time.time()
    with _RATE_LOCK:
        cached = _RATE_CACHE.get("data")
        if cached is not None and now - _RATE_CACHE["ts"] < _RATE_MIN_INTERVAL:
            return cached

        err = ""
        try:
            snap = _fetch_ifstats()
        except Exception as e:
            snap = {}
            err = str(e)[:160]
        if not snap or not snap.get("interfaces"):
            if not err:
                err = str(snap.get("error") or "Agent 未返回网卡统计")[:160]
            data = {"available": False, "source": "none", "error": err or "无法获取接口统计",
                    "rates": {}, "ts": now, "interface_count": 0, "dt": 0.0, "bridges": []}
            _RATE_CACHE.update(ts=now, data=data)
            return data

        ts1 = float(snap.get("ts") or now)
        cur1 = _bytes_map(snap)
        prev = _SAMPLE["bytes"]
        prev_ts = _SAMPLE["ts"]
        if not prev:
            # 首次采样：短暂间隔后再采一次，保证首屏即可得到速率
            time.sleep(0.35)
            try:
                snap2 = _fetch_ifstats()
                if snap2.get("interfaces"):
                    snap = snap2
                    err = ""
            except Exception as e:
                err = err or str(e)[:160]
            ts_cur = float(snap.get("ts") or time.time())
            cur = _bytes_map(snap)
            prev, prev_ts = cur1, ts1
        else:
            ts_cur = ts1 if ts1 > prev_ts else now
            cur = cur1

        rates = {}
        dt = 0.0
        if prev and prev_ts:
            dt = max(ts_cur - prev_ts, 0.001)
            for key, c in cur.items():
                p = prev.get(key)
                if not p:
                    continue
                drx = max(0, c["rx_bytes"] - p["rx_bytes"])
                dtx = max(0, c["tx_bytes"] - p["tx_bytes"])
                rates[key] = {
                    "rx_bps": round(drx * 8.0 / dt, 2),
                    "tx_bps": round(dtx * 8.0 / dt, 2),
                    "rx_bytes": c["rx_bytes"], "tx_bytes": c["tx_bytes"],
                    "rx_packets": c["rx_packets"], "tx_packets": c["tx_packets"],
                    "rx_errors": c["rx_errors"], "tx_errors": c["tx_errors"],
                    "iface": c["name"], "iface_id": c["iface_id"],
                    "vm_id": c["vm_id"], "mac": c["mac"],
                }

        _SAMPLE["bytes"] = cur
        _SAMPLE["ts"] = ts_cur
        ovs_err = str(snap.get("error") or "").strip()
        data = {
            "available": True,
            "source": snap.get("source") or "ovs",
            "error": ovs_err or err,
            "rates": rates,
            "ts": ts_cur,
            "interface_count": len(cur),
            "dt": round(dt, 2),
            "bridges": snap.get("bridges") or [],
        }
        _RATE_CACHE.update(ts=now, data=data)
        return data


def _metrics_for_port(port_id, rates):
    out = dict(_ZERO_METRICS)
    if not port_id:
        return out
    r = rates.get(port_id)
    if not r:
        prefix = "tap" + port_id[:8]
        for v in rates.values():
            if str(v.get("iface") or "").startswith(prefix) or str(v.get("iface_id") or "") == port_id:
                r = v
                break
    if not r:
        return out
    out.update({
        "rx_bps": float(r.get("rx_bps") or 0),
        "tx_bps": float(r.get("tx_bps") or 0),
        "rx_bytes": int(r.get("rx_bytes") or 0),
        "tx_bytes": int(r.get("tx_bytes") or 0),
        "rx_packets": int(r.get("rx_packets") or 0),
        "tx_packets": int(r.get("tx_packets") or 0),
        "iface": r.get("iface") or "",
        "iface_id": r.get("iface_id") or port_id,
    })
    return out


def _append_history(ts_sec, rx_bps, tx_bps):
    ts_ms = int(float(ts_sec or time.time()) * 1000)
    with _RATE_LOCK:
        hist = _SAMPLE["history"]
        if not hist or ts_ms - hist[-1]["t"] >= 800:
            hist.append({"t": ts_ms, "rx": round(rx_bps, 1), "tx": round(tx_bps, 1)})
            if len(hist) > _MAX_HISTORY:
                del hist[:-_MAX_HISTORY]
        return list(hist)


def get_topology():
    with ThreadPoolExecutor(max_workers=8) as ex:
        f_net = ex.submit(os_client.networks)
        f_sub = ex.submit(os_client.subnets)
        f_rtr = ex.submit(os_client.routers)
        f_ports = ex.submit(os_client.ports)
        f_srv = ex.submit(os_client.servers)
        f_fip = ex.submit(os_client.floatingips_all)
        f_proj = ex.submit(os_client.projects)
        f_if = ex.submit(_sample_ifstats)

        # 核心数据获取失败时直接返回友好错误
        for label, fut in (("网络", f_net), ("实例", f_srv)):
            try:
                fut.result(timeout=30)
            except HttpError as e:
                raise HttpError(e.status or 0, "获取 OpenStack %s失败：%s" % (label, str(e.body or e)[:300]))
            except Exception as e:
                raise HttpError(0, "获取 OpenStack %s失败：%s" % (label, str(e)[:300]))

        errors = []

        def _res(fut, label):
            try:
                return fut.result(timeout=30)
            except Exception as e:
                errors.append("%s 获取失败：%s" % (label, str(getattr(e, "body", "") or e)[:160]))
                return []

        networks = f_net.result()
        servers = f_srv.result()
        subnets = _res(f_sub, "子网")
        routers = _res(f_rtr, "路由")
        ports = _res(f_ports, "端口")
        fips = _res(f_fip, "浮动 IP")
        projects = _res(f_proj, "项目")
        try:
            stats = f_if.result(timeout=30)
        except Exception as e:
            stats = {"available": False, "source": "none", "error": str(e)[:160],
                     "rates": {}, "ts": time.time(), "interface_count": 0, "dt": 0.0}

    pmap = {p["id"]: p["name"] for p in projects}
    subnet_by_id = {s["id"]: s for s in subnets}
    port_by_id = {p["id"]: p for p in ports}
    rates = stats.get("rates") or {}
    issues = []

    nodes = {}
    node_order = []

    def add_node(node):
        if node["id"] in nodes:
            return nodes[node["id"]]
        node.setdefault("rx_bps", 0.0)
        node.setdefault("tx_bps", 0.0)
        node.setdefault("rx_bytes", 0)
        node.setdefault("tx_bytes", 0)
        nodes[node["id"]] = node
        node_order.append(node["id"])
        return node

    # ---------- 网络节点 ----------
    for n in networks:
        subs = [s for s in subnets if s.get("network_id") == n["id"]]
        cidrs = [s.get("cidr") for s in subs if s.get("cidr")]
        external = bool(n.get("router:external"))
        name = n.get("name") or n["id"][:8]
        sub = (" / ".join(cidrs) if cidrs else "无子网") + (" · 外部网络" if external else " · 租户网络")
        add_node({
            "id": "net:" + n["id"], "type": "network",
            "kind": "external" if external else "tenant",
            "name": name, "label": name,
            "status": n.get("status") or "ACTIVE",
            "subtitle": _short(sub, 26),
            "data": {
                "network_id": n["id"], "cidr": ", ".join(cidrs), "cidrs": cidrs,
                "subnets": [{"id": s["id"], "name": s.get("name", ""), "cidr": s.get("cidr", ""),
                             "gateway_ip": s.get("gateway_ip", "")} for s in subs],
                "external": external, "shared": bool(n.get("shared")),
                "project_id": n.get("project_id", ""),
                "project": pmap.get(n.get("project_id", ""), ""),
                "dhcp": False, "service_ports": [], "instance_count": 0,
                "router_count": 0, "floating_count": 0,
            },
        })

    # ---------- 路由节点 ----------
    routers_by_id = {}
    for r in routers:
        routers_by_id[r["id"]] = r
        gw = r.get("external_gateway_info") or {}
        gw_ips = [x.get("ip_address") for x in gw.get("external_fixed_ips") or [] if x.get("ip_address")]
        st = "ACTIVE" if (r.get("admin_state_up", True) and str(r.get("status") or "ACTIVE").upper() == "ACTIVE") else (r.get("status") or "DOWN")
        if gw_ips:
            sub = "网关 " + ", ".join(gw_ips)
        elif r.get("distributed"):
            sub = "分布式路由"
        else:
            sub = "未配置外部网关"
        name = r.get("name") or r["id"][:8]
        add_node({
            "id": "router:" + r["id"], "type": "router", "kind": "router",
            "name": name, "label": name, "status": st,
            "subtitle": _short(sub, 24),
            "data": {
                "router_id": r["id"],
                "project_id": r.get("project_id", ""),
                "project": pmap.get(r.get("project_id", ""), ""),
                "admin_state_up": r.get("admin_state_up", True),
                "distributed": bool(r.get("distributed")),
                "ha": bool(r.get("ha")),
                "interfaces": [], "gateway": {},
                "enable_snat": bool(gw.get("enable_snat", True)),
            },
        })

    # ---------- 实例节点 ----------
    for s in servers:
        ips = s.get("ips") or []
        fixed = [x["addr"] for x in ips if x.get("type", "fixed") == "fixed" and x.get("addr")]
        float_ips = [x["addr"] for x in ips if x.get("type") == "floating" and x.get("addr")]
        ip_txt = fixed[0] if fixed else (float_ips[0] if float_ips else "无 IP")
        host = s.get("host") or ""
        name = s.get("name") or s["id"][:8]
        add_node({
            "id": "vm:" + s["id"], "type": "instance", "kind": "vm",
            "name": name, "label": name, "status": s.get("status") or "UNKNOWN",
            "subtitle": _short(ip_txt + (" · " + host if host else ""), 26),
            "data": {
                "server_id": s["id"],
                "project": s.get("project", ""), "project_id": s.get("project_id", ""),
                "host": host, "flavor": s.get("flavor") or {}, "image": s.get("image") or {},
                "fixed_ips": fixed, "floating_ips": float_ips,
                "created": s.get("created", ""), "power_state": s.get("power_state", 0),
            },
        })

    # ---------- 链路 ----------
    links = []
    link_ids = set()

    def add_link(link):
        if link["id"] in link_ids:
            return None
        link_ids.add(link["id"])
        links.append(link)
        return link

    compute_links = []
    for p in ports:
        if p.get("device_owner") != "compute:nova":
            continue
        sid = p.get("device_id") or ""
        vnode = nodes.get("vm:" + sid)
        netnode = nodes.get("net:" + p.get("network_id", ""))
        if not vnode or not netnode:
            continue
        ip = _first_ip(p)
        m = _metrics_for_port(p["id"], rates)
        link = {
            "id": "port:" + p["id"], "type": "instance",
            "source": vnode["id"], "target": netnode["id"],
            "port_id": p["id"], "name": p.get("name") or "compute:nova",
            "label": ip or "实例端口", "subtitle": "",
            "status": p.get("status") or "ACTIVE", "primary": True,
            "mac": p.get("mac_address", ""), "admin_state_up": p.get("admin_state_up", True),
            "host": p.get("binding_host_id", ""),
            **m,
        }
        add_link(link)
        compute_links.append(link)
        netnode["data"]["instance_count"] += 1
        if str(p.get("status") or "").upper() != "ACTIVE" or not p.get("admin_state_up", True):
            issues.append({
                "level": "warn", "title": "实例端口异常",
                "detail": "%s 的端口 %s 状态为 %s%s" % (
                    vnode["name"], _short(p["id"], 13), p.get("status") or "UNKNOWN",
                    "" if p.get("admin_state_up", True) else "（已禁用）"),
            })

    # 路由接口 / 外部网关端口
    gw_done = set()
    for p in ports:
        owner = p.get("device_owner") or ""
        if owner not in ("network:router_interface", "network:router_gateway"):
            continue
        rid = p.get("device_id") or ""
        rnode = nodes.get("router:" + rid)
        netnode = nodes.get("net:" + p.get("network_id", ""))
        if not rnode or not netnode:
            continue
        ip = _first_ip(p)
        fi = (p.get("fixed_ips") or [{}])[0]
        sub = subnet_by_id.get(fi.get("subnet_id") or "", {})
        ltype = "router_interface" if owner == "network:router_interface" else "router_gateway"
        m = _metrics_for_port(p["id"], rates)
        link = {
            "id": "port:" + p["id"], "type": ltype,
            "source": rnode["id"], "target": netnode["id"],
            "port_id": p["id"], "name": p.get("name") or owner,
            "label": ip or ("路由接口" if ltype == "router_interface" else "外部网关"),
            "subtitle": sub.get("cidr") or "",
            "status": p.get("status") or "ACTIVE", "primary": True,
            "mac": p.get("mac_address", ""), "admin_state_up": p.get("admin_state_up", True),
            **m,
        }
        add_link(link)
        if ltype == "router_interface":
            rnode["data"]["interfaces"].append({
                "port_id": p["id"], "network_id": p.get("network_id", ""),
                "network": netnode["name"], "ip": ip,
                "subnet_cidr": sub.get("cidr", ""), "mac": p.get("mac_address", ""),
                "status": p.get("status") or "ACTIVE", "subnet_id": fi.get("subnet_id", ""),
            })
            netnode["data"]["router_count"] += 1
        else:
            gw_done.add(rid)
            rnode["data"]["gateway"] = {
                "network_id": p.get("network_id", ""), "network": netnode["name"],
                "ip": ip, "port_id": p["id"], "status": p.get("status") or "ACTIVE",
                "mac": p.get("mac_address", ""),
            }
        if str(p.get("status") or "").upper() != "ACTIVE" or not p.get("admin_state_up", True):
            issues.append({
                "level": "warn", "title": "路由端口异常",
                "detail": "路由 %s 的%s端口 %s 状态为 %s" % (
                    rnode["name"], "接口" if ltype == "router_interface" else "网关",
                    _short(p["id"], 13), p.get("status") or "UNKNOWN"),
            })

    # 路由网关兜底（external_gateway_info 存在但端口未列出时）
    for rid, r in routers_by_id.items():
        if rid in gw_done:
            continue
        rnode = nodes.get("router:" + rid)
        if not rnode:
            continue
        gw = r.get("external_gateway_info") or {}
        ext_id = gw.get("network_id") or ""
        if not ext_id:
            continue
        netnode = nodes.get("net:" + ext_id)
        if not netnode:
            continue
        ips = [x.get("ip_address") for x in gw.get("external_fixed_ips") or [] if x.get("ip_address")]
        ip = ips[0] if ips else ""
        m = _metrics_for_port("", rates)
        add_link({
            "id": "gw:" + rid, "type": "router_gateway",
            "source": rnode["id"], "target": netnode["id"],
            "port_id": "", "name": "external_gateway",
            "label": ip or "外部网关", "subtitle": "",
            "status": rnode["status"], "primary": True,
            "mac": "", "admin_state_up": True, **m,
        })
        rnode["data"]["gateway"] = {
            "network_id": ext_id, "network": netnode["name"], "ip": ip,
            "port_id": "", "status": rnode["status"], "mac": "",
        }
        gw_done.add(rid)

    # DHCP / 浮动 IP 服务端口
    floating_ports = {}
    for p in ports:
        owner = p.get("device_owner") or ""
        if owner == "network:dhcp":
            nn = nodes.get("net:" + p.get("network_id", ""))
            if nn:
                nn["data"]["dhcp"] = True
                nn["data"]["service_ports"].append({
                    "id": p["id"], "type": "dhcp", "ip": _first_ip(p),
                    "mac": p.get("mac_address", ""), "status": p.get("status", ""),
                })
        elif owner == "network:floatingip":
            floating_ports[p.get("device_id") or ""] = p

    # 浮动 IP 链路
    for f in fips:
        fid = f["id"]
        fipaddr = f.get("floating_ip_address") or ""
        cport = port_by_id.get(f.get("port_id") or "")
        vnode = nodes.get("vm:" + (cport.get("device_id", "") if cport else "")) if cport else None
        fport = floating_ports.get(fid)
        ext_net_id = fport.get("network_id", "") if fport else ""
        if not ext_net_id:
            for n in networks:
                if n.get("router:external"):
                    ext_net_id = n["id"]
                    break
        netnode = nodes.get("net:" + ext_net_id) if ext_net_id else None
        if not f.get("port_id") or not cport:
            issues.append({"level": "info", "title": "浮动 IP 未绑定",
                           "detail": "浮动 IP %s 尚未绑定实例端口" % (fipaddr or _short(fid, 13))})
            continue
        if not vnode or not netnode:
            continue
        m = _metrics_for_port(cport["id"], rates)
        add_link({
            "id": "fip:" + fid, "type": "floating_ip",
            "source": vnode["id"], "target": netnode["id"],
            "port_id": cport["id"], "name": "floating_ip",
            "label": fipaddr, "subtitle": "→ " + (f.get("fixed_ip_address") or ""),
            "status": f.get("status") or "ACTIVE", "primary": False, "shared_stats": True,
            "floating_ip": fipaddr, "fixed_ip": f.get("fixed_ip_address") or "",
            "project": f.get("project", ""),
            "mac": cport.get("mac_address", ""), "admin_state_up": True, **m,
        })
        netnode["data"]["floating_count"] += 1
        if str(f.get("status") or "").upper() != "ACTIVE":
            issues.append({"level": "warn", "title": "浮动 IP 状态异常",
                           "detail": "浮动 IP %s 绑定到 %s，状态为 %s" % (fipaddr, vnode["name"], f.get("status") or "UNKNOWN")})

    # ---------- 节点流量汇总（浮动 IP 链路复用实例端口，不重复累计） ----------
    for l in links:
        if l["type"] == "floating_ip":
            continue
        for end in (l["source"], l["target"]):
            nd = nodes.get(end)
            if nd:
                nd["rx_bps"] += l["rx_bps"]
                nd["tx_bps"] += l["tx_bps"]
                nd["rx_bytes"] += l["rx_bytes"]
                nd["tx_bytes"] += l["tx_bytes"]
    for nd in nodes.values():
        nd["rx_bps"] = round(nd["rx_bps"], 1)
        nd["tx_bps"] = round(nd["tx_bps"], 1)
    for l in links:
        l["rx_bps"] = round(l["rx_bps"], 1)
        l["tx_bps"] = round(l["tx_bps"], 1)

    # ---------- 状态检查与异常汇总 ----------
    for nid, nd in nodes.items():
        if nd["type"] == "network":
            if nd["kind"] == "tenant" and nd["data"]["router_count"] == 0 and not any(
                    l["type"] == "router_interface" and l["target"] == nid for l in links):
                issues.append({"level": "warn", "title": "租户网络未连接路由",
                               "detail": "网络 %s 未发现路由接口，实例可能无法访问外部网络" % nd["name"]})
        elif nd["type"] == "router":
            if not nd["data"]["gateway"]:
                issues.append({"level": "info", "title": "路由未配置外部网关",
                               "detail": "路由 %s 未发现外部网关端口" % nd["name"]})
        elif nd["type"] == "instance":
            if str(nd["status"]).upper() != "ACTIVE":
                issues.append({"level": "warn", "title": "实例非运行状态",
                               "detail": "实例 %s 状态为 %s，端口流量可能中断" % (nd["name"], nd["status"])})
            elif not any(l["type"] == "instance" and l["source"] == nid for l in links):
                issues.append({"level": "warn", "title": "实例未发现网络端口",
                               "detail": "实例 %s 未发现 compute 端口，可能未接入网络" % nd["name"]})

    for e in errors:
        issues.insert(0, {"level": "warn", "title": "拓扑数据获取失败", "detail": e})
    if not stats.get("available"):
        issues.insert(0, {"level": "warn", "title": "实时流量采集不可用",
                          "detail": stats.get("error") or "无法连接主机 Agent 或 OVS 不可用"})
    elif stats.get("error"):
        issues.insert(0, {"level": "info", "title": "流量采集提示", "detail": stats.get("error")})

    lvl = {"err": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda x: lvl.get(x.get("level"), 3))
    issues = issues[:30]

    # ---------- KPI / 趋势 / Top 流量 ----------
    vm_links = [l for l in links if l["type"] == "instance"]
    vm_rx = sum(l["rx_bps"] for l in vm_links)
    vm_tx = sum(l["tx_bps"] for l in vm_links)
    history = _append_history(stats.get("ts") or time.time(), vm_rx, vm_tx) if stats.get("available") else list(_SAMPLE["history"])
    active_links = len([l for l in links if (l["rx_bps"] + l["tx_bps"]) > 0])

    talkers = []
    for l in links:
        total = l["rx_bps"] + l["tx_bps"]
        if total <= 0:
            continue
        src = nodes.get(l["source"]) or {}
        dst = nodes.get(l["target"]) or {}
        talkers.append({
            "id": l["id"], "type": l["type"],
            "name": "%s → %s" % (src.get("name", "?"), dst.get("name", "?")),
            "label": l["label"], "rx_bps": l["rx_bps"], "tx_bps": l["tx_bps"],
            "total_bps": round(total, 1),
        })
    talkers.sort(key=lambda x: x["total_bps"], reverse=True)
    talkers = talkers[:12]

    network_nodes = [n for n in nodes.values() if n["type"] == "network"]
    router_nodes = [n for n in nodes.values() if n["type"] == "router"]
    vm_nodes = [n for n in nodes.values() if n["type"] == "instance"]

    summary = {
        "networks": len(network_nodes),
        "external_networks": len([n for n in network_nodes if n["kind"] == "external"]),
        "tenant_networks": len([n for n in network_nodes if n["kind"] == "tenant"]),
        "routers": len(router_nodes),
        "instances": len(vm_nodes),
        "instances_up": len([n for n in vm_nodes if str(n["status"]).upper() == "ACTIVE"]),
        "links": len(links),
        "active_links": active_links,
        "ports": len(ports),
        "rx_bps": round(vm_rx, 1),
        "tx_bps": round(vm_tx, 1),
        "traffic_available": bool(stats.get("available")),
        "traffic_source": stats.get("source") or "none",
        "interface_count": int(stats.get("interface_count") or 0),
        "sample_dt": float(stats.get("dt") or 0),
        "updated_at": now_str(),
        "timestamp": int(time.time() * 1000),
        "issues": len(issues),
    }

    log("topology: networks=%s routers=%s instances=%s links=%s issues=%s" % (
        summary["networks"], summary["routers"], summary["instances"], summary["links"], summary["issues"]))

    return {
        "generated_at": summary["updated_at"],
        "summary": summary,
        "nodes": [nodes[k] for k in node_order],
        "links": links,
        "talkers": talkers,
        "issues": issues,
        "history": history,
    }
