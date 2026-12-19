# -*- coding: utf-8 -*-
"""OpenStack REST 客户端（Keystone v3 密码认证 + Nova/Neutron/Glance/Placement）"""
import json
import threading
import time

import config
from util import HttpError, http_json, qs, to_float, utc_to_local


class OSClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._cache = {}  # project -> dict(token, expires, catalog, project_id)
        self._flavor_cache = (0, {})
        self._proj_cache = (0, [])

    # ---------- 认证 ----------
    def _auth(self, project=None):
        project = project or config.OS_PROJECT_NAME
        with self._lock:
            c = self._cache.get(project)
            if c and c["expires"] > time.time() + 60:
                return c
        body = {
            "auth": {
                "identity": {
                    "methods": ["password"],
                    "password": {"user": {
                        "name": config.OS_USERNAME,
                        "domain": {"name": config.OS_USER_DOMAIN},
                        "password": config.OS_PASSWORD,
                    }},
                },
                "scope": {"project": {"name": project, "domain": {"name": config.OS_PROJECT_DOMAIN}}},
            }
        }
        import urllib.request
        import urllib.error
        req = urllib.request.Request(
            config.OS_AUTH_URL.rstrip("/") + "/auth/tokens",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8"))
                token = r.headers.get("X-Subject-Token")
        except urllib.error.HTTPError as e:
            raise HttpError(e.code, "Keystone 认证失败: %s" % e.read().decode("utf-8", "replace")[:300], config.OS_AUTH_URL)
        except urllib.error.URLError as e:
            raise HttpError(0, "无法连接 Keystone: %s" % getattr(e, "reason", e), config.OS_AUTH_URL)
        tok = data["token"]
        catalog = tok.get("catalog", [])
        pid = tok.get("project", {}).get("id", "")
        c = {"token": token, "catalog": catalog, "project_id": pid,
             "expires": time.time() + 3600}
        with self._lock:
            self._cache[project] = c
        return c

    @staticmethod
    def _endpoint(catalog, service_type):
        for svc in catalog:
            if svc.get("type") == service_type:
                eps = svc.get("endpoints", [])
                for ep in eps:
                    if ep.get("interface") == "public":
                        return ep["url"].rstrip("/")
                if eps:
                    return eps[0]["url"].rstrip("/")
        raise HttpError(0, "服务目录中未找到 %s 端点" % service_type)

    def _call(self, service, path, method="GET", body=None, project=None, timeout=20):
        c = self._auth(project)
        ep = self._endpoint(c["catalog"], service)
        if service == "compute" and ep.endswith("/v2.1"):
            # nova endpoint 为 .../v2.1，需拼 project_id
            ep = ep + "/" + c["project_id"]
        if service == "network" and not ep.endswith("/v2.0"):
            ep = ep + "/v2.0"
        url = ep + path
        headers = {"X-Auth-Token": c["token"]}
        return http_json(url, method=method, headers=headers, body=body, timeout=timeout)

    # ---------- 项目 ----------
    def projects(self, refresh=False):
        ts, cached = self._proj_cache
        if cached and not refresh and ts > time.time() - 60:
            return cached
        d = self._call("identity", "/projects", project=config.OS_PROJECT_NAME)
        out = [{"id": p["id"], "name": p["name"], "enabled": p.get("enabled", True),
                "description": p.get("description", "")} for p in d.get("projects", [])]
        self._proj_cache = (time.time(), out)
        return out

    # ---------- 计算 ----------
    def flavors(self):
        ts, cached = self._flavor_cache
        if cached and ts > time.time() - 120:
            return cached
        d = self._call("compute", "/flavors/detail")
        out = [{"id": f["id"], "name": f["name"], "vcpus": f.get("vcpus", 0), "ram": f.get("ram", 0),
                "disk": f.get("disk", 0), "is_public": f.get("os-flavor-access:is_public", True)}
               for f in d.get("flavors", [])]
        self._flavor_cache = (time.time(), out)
        return out

    def servers(self, project=None):
        d = self._call("compute", "/servers/detail?all_tenants=1", project=project or config.OS_PROJECT_NAME)
        pmap = {p["id"]: p["name"] for p in self.projects()}
        fmap = {f["id"]: f for f in self.flavors()}
        out = []
        for s in d.get("servers", []):
            ips = []
            for net, addrs in (s.get("addresses") or {}).items():
                for a in addrs:
                    ips.append({"net": net, "addr": a.get("addr"), "type": a.get("OS-EXT-IPS:type", "fixed")})
            f = fmap.get(s.get("flavor", {}).get("id"), {})
            out.append({
                "id": s["id"], "name": s["name"], "status": s["status"],
                "project": pmap.get(s.get("tenant_id"), s.get("tenant_id", "")),
                "project_id": s.get("tenant_id", ""),
                "flavor": {"id": s.get("flavor", {}).get("id"), "name": f.get("name", s.get("flavor", {}).get("original_name", "")),
                           "vcpus": f.get("vcpus", 0), "ram": f.get("ram", 0), "disk": f.get("disk", 0)},
                "image": {"id": (s.get("image") or {}).get("id", ""), "name": (s.get("image") or {}).get("name", "")},
                "ips": ips, "created": utc_to_local(s.get("created", "")),
                "host": s.get("OS-EXT-SRV-ATTR:host", ""),
                "power_state": s.get("OS-EXT-STS:power_state", 0),
            })
        out.sort(key=lambda x: (x["project"], x["name"]))
        return out

    def server_action(self, project, server_id, action):
        """action: start / stop / reboot / delete"""
        if action == "delete":
            return self._call("compute", "/servers/%s" % server_id, method="DELETE", project=project)
        if action == "start":
            body = {"os-start": None}
        elif action == "stop":
            body = {"os-stop": None}
        elif action == "reboot":
            body = {"reboot": {"type": "SOFT"}}
        else:
            raise HttpError(400, "不支持的实例操作: %s" % action)
        return self._call("compute", "/servers/%s/action" % server_id, method="POST", body=body, project=project)

    def create_server(self, project, name, image_id, flavor_id, network_id, key_name=""):
        body = {
            "server": {
                "name": name, "imageRef": image_id, "flavorRef": flavor_id,
                "networks": [{"uuid": network_id}],
            }
        }
        if key_name:
            body["server"]["key_name"] = key_name
        return self._call("compute", "/servers", method="POST", body=body, project=project, timeout=30)

    def hypervisor_stats(self):
        d = self._call("compute", "/os-hypervisors/statistics")
        return d.get("hypervisor_statistics", d) if isinstance(d, dict) else {}

    def limits(self, project=None):
        return self._call("compute", "/limits", project=project or config.OS_PROJECT_NAME)

    # ---------- 镜像 ----------
    def images(self, project=None):
        d = self._call("image", "/v2/images?limit=100", project=project or config.OS_PROJECT_NAME)
        out = []
        for i in d.get("images", []):
            out.append({"id": i["id"], "name": i.get("name", ""), "status": i.get("status", ""),
                        "size": i.get("size", 0), "disk_format": i.get("disk_format", ""),
                        "visibility": i.get("visibility", ""), "created": utc_to_local(i.get("created_at", ""))})
        out.sort(key=lambda x: x["name"])
        return out

    # ---------- 网络 ----------
    def networks(self, project=None):
        d = self._call("network", "/networks", project=project or config.OS_PROJECT_NAME)
        return [{"id": n["id"], "name": n.get("name", ""), "shared": n.get("shared", False),
                 "status": n.get("status", ""), "subnets": n.get("subnets", []),
                 "project_id": n.get("project_id", ""), "router:external": n.get("router:external", False)}
                for n in d.get("networks", [])]

    def subnets(self, project=None):
        d = self._call("network", "/subnets", project=project or config.OS_PROJECT_NAME)
        return [{"id": s["id"], "name": s.get("name", ""), "cidr": s.get("cidr", ""),
                 "gateway_ip": s.get("gateway_ip", ""), "ip_version": s.get("ip_version", 4),
                 "network_id": s.get("network_id", "")} for s in d.get("subnets", [])]

    def routers(self, project=None):
        d = self._call("network", "/routers", project=project or config.OS_PROJECT_NAME)
        return [{"id": r["id"], "name": r.get("name", ""), "status": r.get("status", ""),
                 "admin_state_up": r.get("admin_state_up", True)} for r in d.get("routers", [])]

    def floatingips_all(self):
        """遍历所有项目收集浮动 IP（每个项目单独 token），按 id 去重"""
        out = []
        seen = set()
        for p in self.projects():
            try:
                d = self._call("network", "/floatingips", project=p["name"])
            except HttpError:
                continue
            for f in d.get("floatingips", []):
                if f["id"] in seen:
                    continue
                seen.add(f["id"])
                out.append({"id": f["id"], "floating_ip_address": f.get("floating_ip_address", ""),
                            "fixed_ip_address": f.get("fixed_ip_address", ""),
                            "status": f.get("status", ""), "port_id": f.get("port_id", ""),
                            "project": p["name"]})
        return out

    def quotas(self, project=None):
        project = project or config.OS_PROJECT_NAME
        c = self._auth(project)
        pid = c["project_id"]
        out = {}
        try:
            d = self._call("network", "/quotas/%s" % pid, project=project)
            q = d.get("quota", {})
            out["neutron"] = {k: q.get(k) for k in ("network", "subnet", "router", "floatingip", "port", "security_group", "security_group_rule")}
        except HttpError:
            out["neutron"] = {}
        try:
            d = self._call("compute", "/limits", project=project)
            lim = d.get("limits", {}).get("absolute", {})
            out["nova"] = {k: lim.get(k) for k in ("maxTotalCores", "maxTotalRAMSize", "maxTotalInstances",
                                                   "maxTotalFloatingIps", "totalCoresUsed", "totalRAMUsed",
                                                   "totalInstancesUsed", "totalFloatingIpsUsed")}
        except HttpError:
            out["nova"] = {}
        return out


os_client = OSClient()
