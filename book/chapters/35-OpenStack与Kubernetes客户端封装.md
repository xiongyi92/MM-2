# 第 35 章 OpenStack 与 Kubernetes 客户端封装

> 所属篇章：第五篇 CloudOps 后端架构（第 32–40 章）

## 本章导读

CloudOps 平台本身不“拥有”任何虚拟机、容器或监控数据，它的能力来自对四类外部服务的编排：OpenStack（Keystone 认证，Nova 计算，Neutron 网络，Glance 镜像）、Kubernetes（通过 API Server 管理节点、命名空间、Pod、Deployment、StatefulSet、Service 及若干通用资源）、Prometheus 与 Alertmanager（查询指标、读取告警与静默、创建/删除静默）、以及运行在各主机上的 `cloudops-agent`（采集 MariaDB、RabbitMQ、Memcached 与系统指标）。把这些异构 API 收拢到后端的是五个“薄客户端”模块：`os_client.py`、`k8s_client.py`、`k8s_ext.py`、`prom_client.py`、`agent_client.py`，它们共用 `util.py` 中的 `http_json` 与 `HttpError`。

“薄”体现在三条设计取向上。第一，**只用标准库**：所有 HTTP 请求都基于 `urllib.request`，不依赖 `requests`、`kubernetes`、`openstacksdk` 等第三方库，因此后端镜像 `python:3.12-slim` 无需额外安装重型 SDK。第二，**只封装平台用到的动作**：每个模块的方法都对应一个或几个真实的业务页面，没有追求 SDK 的完整性；返回的是为前端“裁剪好”的扁平字典列表，而不是原始 API 响应。第三，**错误统一为 `HttpError(status, body, url)`**：连接失败用 `status=0` 表示，HTTP 错误保留状态码与响应体前段，路由层再把它们翻译成用户可读的中文提示（如“未找到 OpenStack 服务 compute 的端点”“K8s API 连接失败”）。

这种封装的收益是依赖少、可读性强、排障时“从路由到 URL”只有一两跳；代价是每个新需求都要手工补方法，且要自己处理各 API 的版本差异（例如 Nova 的 `os-getVNCConsole` 与 `remote-consoles`、Kubernetes 的 `/api/v1` 与 `/apis/{group}/{version}`、Kubeconfig 与应用凭据的多来源）。本章逐一剖析这五个模块，并用对照表把“方法 → 请求路径 → 超时/凭据 → 错误语义”固定下来，便于读者在二次开发或替换实现时保持契约一致。需要提前说明一点：`os_client.py` 的文件头注释提到了 Placement，但当前代码只实现了 Keystone、Nova、Neutron、Glance 四类调用，并没有独立的 Placement 封装方法，本章不会为它“补写”一个不存在的接口。

本章学习目标如下：

1. 理解客户端层在整体架构中的位置，以及五个模块共享的统一契约：`http_json`、`HttpError`、`qs`、`utc_to_local`、`to_float`。
2. 掌握 `OSClient` 的 Keystone v3 密码认证流程、`X-Subject-Token` 读取、令牌缓存（3600 秒、提前 60 秒过期、凭据指纹校验）、`threading.Lock` 保护与 `flush()` 失效机制。
3. 掌握 OpenStack 各服务的端点解析与路径拼接规则（Nova 补 `project_id`、Neutron 补 `/v2.0`）、多项目服务器列表的富化过程、VNC 控制台的两段回退，以及配额合并逻辑。
4. 掌握 `K8sClient` 的三种接入模式（API Server + Token、集群内 ServiceAccount、kubeconfig）、`_req` 的超时与错误处理、`allow_404` 语义与 strategic merge patch 的使用。
5. 掌握 Kubernetes 常用资源方法的 API 路径与返回字段，理解 `parse_cpu`/`parse_mem`、`deployment_status` 的“完成”判定、`apply_deployment` 的“查询后决定 POST 或 PATCH”逻辑。
6. 掌握 `k8s_ext` 的 `KIND_MAP`、`resource_path`、`apply_object`、StatefulSet 操作、Deployment 历史与回退的实现方式及其限制。
7. 掌握 Prometheus/Alertmanager 客户端的查询、告警、静默操作细节，以及 Agent 客户端的令牌头与多主机目标解析。
8. 能够为客户端层设计超时、重试、错误映射与测试方案，并指出当前实现中值得改进的地方。

本章关键词：OpenStack 客户端、Keystone v3、令牌缓存、Catalog、Kubernetes API、ServiceAccount、kubeconfig、Strategic Merge Patch、KIND_MAP、PromQL、Alertmanager、X-Agent-Token、HttpError、超时。

## 35.1 客户端层的整体结构

图 35-1 给出客户端层与外部系统的关系。左侧是平台业务模块（`server.py` 的路由处理函数、`sampler.py` 的采样线程、`logcenter.py` 的日志聚合等），它们不直接 `urllib.request.urlopen`，而是调用五个客户端模块中的函数或方法；右侧是五类外部服务。所有请求最终经过 `util.http_json`，所有失败最终表现为 `HttpError`。

```
 业务模块 / 路由处理函数 / sampler / logcenter / clusters / hosts …
        │                 │                 │                │                 │
        ▼                 ▼                 ▼                ▼                 ▼
  os_client.py     k8s_client.py ──▶ k8s_ext.py     prom_client.py     agent_client.py
  OSClient         K8sClient         KIND_MAP/apply  Prometheus/AM     主机 Agent
        │                 │                 │                │                 │
        └─────────────────┴────────┬────────┴────────────────┴─────────────────┘
                                   ▼
                         util.http_json (urllib.request)
                         ├─ 成功：返回 dict / list / 文本 / None
                         └─ 失败：raise HttpError(status, body, url)
                                   │
                                   ▼
                         server._handle 异常映射
                         ( _os_error / _agent_error 关键字翻译 → 中文提示 )
        ┌──────────────────┬───────────────┬──────────────┬────────────────────┐
        ▼                  ▼               ▼              ▼                    ▼
  Keystone v3        K8s API Server   Prometheus      Alertmanager      cloudops-agent
  Nova/Neutron/      /api/v1 /apis/*  /api/v1/query   /api/v2/alerts     :9199
  Glance             (3 种接入模式)    /query_range    /api/v2/silences   X-Agent-Token
```

图 35-1 客户端层与外部系统关系（ASCII 示意图）

五个模块的定位可以概括为：

- **`os_client.py`**：单例 `OSClient`，以 `settings.section("openstack")` 的配置为身份来源，面向“多项目”场景——一个管理员账号为不同项目分别换取令牌并访问该项目的资源，因此它的缓存键是项目名而不是单一的全局令牌。
- **`k8s_client.py`**：类 `K8sClient` 与单例获取函数 `get_k8s()`，面向“平台管理的那一个或几个 Kubernetes 集群”。它的接入方式在实例化时由环境与配置决定，之后所有方法通过 `_req` 访问 REST API。
- **`k8s_ext.py`**：不是独立的 HTTP 客户端，而是对 `k8s_client` 的扩展：用 `KIND_MAP` 把 22 种资源 kind 映射到 API 组、复数资源名与是否命名空间级，从而用同一套函数完成任意资源的查询、应用、删除，并补齐 StatefulSet 与 Deployment 版本历史等操作。
- **`prom_client.py`**：模块级函数，读 `settings` 中的 `prom_url` 与 `am_url`；把 PromQL/告警/静默 API 的响应裁剪成前端直接可用的字段，例如把 Prometheus 的 `[unix秒, "字符串值"]` 转成 `[毫秒, 四舍五入浮点]`。
- **`agent_client.py`**：模块级函数，读 `settings` 中的 `agent_url` 与 `agent_token`，并在多主机场景下支持“为某个主机解析独立的目标地址与令牌”（`resolve_target`），请求头使用 `X-Agent-Token`。

五个模块共享的“统一契约”有五条，后文会反复看到它们：

1. **返回值是 Python 原生对象**：JSON 响应解析为 `dict`/`list`；空响应体返回 `None`；`http_json(raw=True)` 返回原始文本。业务方法在此基础上再做字段裁剪与排序。
2. **失败抛 `HttpError`**：`status` 为 HTTP 状态码，网络层失败（DNS、连接拒绝、超时）统一包装为 `status=0`，`body` 为可读的错误描述，`url` 保留请求地址便于排障。
3. **超时显式可控**：每个客户端方法都有默认超时（`http_json` 默认 15 秒，`os_client._call` 默认 20 秒、创建虚拟机 30 秒，`k8s_client._req` 默认 20 秒，`agent_client.get` 20 秒、`post` 60 秒），并在个别重操作（例如 Agent 上的日志拉取、创建实例）单独放宽。
4. **时间与数值规范化**：外部返回的 ISO8601 UTC 时间经 `utc_to_local` 转为本地 `YYYY-MM-DD HH:MM:SS`；字符串数值经 `to_float` 安全转换，避免 `None` 或 `"NaN"` 导致异常。
5. **凭据不出模块**：令牌、kubeconfig 内容、Agent Token 只存在于客户端内部的请求头与缓存中，返回给路由层的字典里只包含业务字段；需要展示“凭据是否配置”时只返回掩码或布尔值（第 33、34 章关于脱敏的约定）。

## 35.2 通用 HTTP 工具层 `util.http_json`

`util.py` 中与客户端直接相关的是 `HttpError` 类、`http_json` 函数、`qs`、`utc_to_local` 与 `to_float`。`HttpError` 只有三个属性，但它的 `status` 语义被整个后端统一使用：

```python
class HttpError(Exception):
    def __init__(self, status, body, url=""):
        self.status = status
        self.body = body
        self.url = url
        super().__init__("HTTP %s %s" % (status, str(body)[:300]))
```

`http_json` 是五个客户端共同的地基，其完整逻辑如下：

```python
_SSL_UNVERIFIED = ssl._create_unverified_context()

def http_json(url, method="GET", headers=None, body=None, timeout=15, verify=True, raw=False):
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
            if "Content-Type" not in hdrs:
                hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    ctx = None if verify else _SSL_UNVERIFIED
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            text = resp.read().decode("utf-8", "replace")
            if raw:
                return text
            if not text.strip():
                return None
            try:
                return json.loads(text)
            except Exception:
                return text
    except urllib.error.HTTPError as e:
        try:
            err_body = e.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        raise HttpError(e.code, err_body, url)
    except urllib.error.URLError as e:
        raise HttpError(0, "连接失败: %s" % getattr(e, "reason", e), url)
```

这段代码有六个值得说明的设计点。**其一，请求体的三种形态**：`bytes` 原样发送（部署包上传等场景）、`str` 按 UTF-8 编码、其余对象按 JSON 序列化并自动补 `Content-Type: application/json`；调用方若已指定 `Content-Type`（例如 YAML 上传的 `application/yaml`），则不会被覆盖。**其二，响应解析的容错**：先按 UTF-8 解码（非法字节替换而不是抛错），空响应体返回 `None`，非 JSON 文本直接返回文本而不是异常——这让 `http_json` 既可调用返回 JSON 的 API，也能用于返回纯文本的探活或指标导出接口。**其三，错误分级**：`HTTPError` 保留状态码与响应体（截断到 300 字符），`URLError`（包括超时 `socket.timeout`、连接拒绝、DNS 失败）统一为 `status=0`，两者都带上 `url`。**其四，默认校验 TLS**，`verify=False` 时使用模块级缓存的未校验上下文 `_SSL_UNVERIFIED`——这样不必每次请求都新建 SSL 上下文。**其五，`qs` 负责查询串**：过滤掉值为 `None` 的键后 `urlencode`，因此可选参数可以直接传 `None`。**其六，超时是“单次 socket 操作”的超时**：`urlopen(timeout=...)` 的语义是连接与每次读写的超时，并非整个请求的总时长上限；对于返回大量数据的接口，总耗时可能大于 `timeout`。

`HttpError` 抛出之后，最终由 `server.py` 的异常处理统一转成 `ApiError` 或直接响应。路由层对客户端错误有一套“关键字翻译”逻辑：当 `HttpError` 的 `status` 为 0 或 `body` 包含特定英文片段时，把它转成更友好的中文提示。例如 OpenStack 相关错误中若出现连接失败、认证失败、`404`、`Timeout` 等关键字，会分别翻译为“无法连接 OpenStack，请检查认证地址与网络”“OpenStack 认证失败，请检查用户名、密码与域配置”之类的信息；Agent 相关错误则提示“主机 Agent 未启动或不可达”。这种“在边界翻译一次”的做法，避免了每个业务模块都去解析外部服务的错误文本。

表 35-1 汇总了客户端层的超时配置，便于评估慢请求与设置反向代理超时。

表 35-1 客户端超时矩阵

| 模块 / 方法 | 默认超时 | 说明 |
|---|---|---|
| `util.http_json` | 15 秒 | 通用默认值；`k8s_client` 与 `os_client._auth` 不直接使用默认值 |
| `OSClient._auth`（Keystone 认证） | 15 秒 | 直接 `urllib.request.urlopen(req, timeout=15)` |
| `OSClient._call`（Nova/Neutron/Glance 常规调用） | 20 秒 | 可通过参数覆盖 |
| `OSClient.create_server` | 30 秒 | 创建虚拟机为重操作，单独放宽 |
| `K8sClient._req` | 20 秒 | 所有 Kubernetes API 调用共用（包括 `k8s_ext` 的请求） |
| `K8sClient.service_health` | 5 秒 | 对 ClusterIP 发起 HTTP 探活 |
| `prom_client._prom` / `_am` | 15 秒 | Prometheus 与 Alertmanager 查询/写入 |
| `agent_client.get` / `get_for` | 20 秒 | 读取类接口 |
| `agent_client.post` / `post_for` | 60 秒 | 写入与重操作（如 ensure-db、拉取日志） |

## 35.3 OpenStack 客户端：Keystone v3 认证与令牌缓存

`os_client.py` 只有一个类 `OSClient` 和一个模块级单例 `os_client = OSClient()`。它的配置来源是平台配置中心的 `openstack` 分组（`settings.section("openstack")`），包含认证地址 `os_auth_url`、管理员用户名 `os_username`、口令 `os_password`（书中以 `<os-password>` 占位）、用户域 `os_user_domain`、项目域 `os_project_domain` 与默认项目 `os_project_name`（通常为 `admin`）。配置项在“平台设置”页面更新后，路由层会调用 `os_client.flush()` 清空缓存（第 33 章 33.8 节），使新凭据立即生效，无需重启。

认证由 `_auth(project=None)` 完成，它实现了 Keystone v3 的密码认证流程：

```python
def _auth(self, project=None):
    os_cfg = settings.section("openstack")
    auth_url = os_cfg["os_auth_url"] or ""
    project = project or os_cfg["os_project_name"] or "admin"
    ck = (auth_url, os_cfg["os_username"], os_cfg["os_password"],
          os_cfg["os_user_domain"], os_cfg["os_project_domain"])
    with self._lock:
        c = self._cache.get(project)
        if c and c["expires"] > time.time() + 60 and c.get("ck") == ck:
            return c
    body = {
        "auth": {
            "identity": {
                "methods": ["password"],
                "password": {"user": {
                    "name": os_cfg["os_username"],
                    "domain": {"name": os_cfg["os_user_domain"]},
                    "password": os_cfg["os_password"],
                }},
            },
            "scope": {"project": {"name": project, "domain": {"name": os_cfg["os_project_domain"]}}},
        }
    }
    # POST {os_auth_url}/auth/tokens，读取响应头 X-Subject-Token
    ...
    tok = data["token"]
    c = {"token": token, "catalog": tok.get("catalog", []), "project_id": tok.get("project", {}).get("id", ""),
         "expires": time.time() + 3600, "ck": ck}
    with self._lock:
        self._cache[project] = c
    return c
```

这段实现有八个要点，几乎每条都对应一个真实运维中会遇到的问题：

**第一，按项目缓存**。`self._cache` 是以项目名为键的字典，值为 `{token, catalog, project_id, expires, ck}`。因为 OpenStack 的令牌是“在某个项目作用域下”签发的，访问不同项目的虚拟机需要用不同项目重新认证，缓存也必须按项目分开。`admin` 项目的令牌通过 `all_tenants=1` 就能看到所有项目的服务器，但 Neutron 的浮动 IP、配额等接口在部分版本下按项目授权，因此代码中仍会逐项目认证。

**第二，令牌不是响应体里的字段而是响应头**。Keystone v3 的 `POST /auth/tokens` 返回 201，令牌值在响应头 `X-Subject-Token` 中，响应体是令牌的元数据（`token.catalog`、`token.project.id` 等）。代码正是分别从响应头与响应体取出 `token` 与 `data["token"]`，把后者中的 `catalog` 和 `project.id` 保存下来。这一细节是手工对接 Keystone v3 时最常见的坑（误把响应体当成令牌）。

**第三，缓存有效期是 3600 秒并提前 60 秒失效**。命中条件是 `c["expires"] > time.time() + 60`，即距离记录的过期时间不足 60 秒时不再复用，而是重新认证。这避免了“取出令牌后请求发出时恰好过期”的边界失败，代价是令牌实际可用时长比 OpenStack 签发的一小时略短。`expires` 是“本地获得令牌的时间 + 3600”，并没有解析 Keystone 返回的 `token.expires_at`，因此它依赖平台节点与 OpenStack 控制节点时钟大致同步。

**第四，凭据指纹 `ck` 防止“配置变了却用旧令牌”**。缓存项保存了生成时的 `(auth_url, username, password, user_domain, project_domain)` 五元组；命中缓存时不仅检查有效期，还要求 `c["ck"] == ck`。如果用户修改了 `os_auth_url` 或口令，下一次 `_auth` 会因为指纹不匹配而重新认证。`flush()` 也能清空缓存，两者构成双保险。

**第五，`threading.Lock` 的粒度**。锁只保护“读缓存”和“写缓存”两段短操作，认证请求本身在锁外执行，因此多个线程同时访问不同项目、或同时缓存未命中时不会互相阻塞（但可能出现重复认证，这是可接受的：缓存写入时后到者覆盖先到者，二者令牌等价）。注意 `_auth` 内部并没有对“同一项目的并发认证”做单飞合并，高频并发首次访问同一项目时可能向 Keystone 发出多次认证请求。

**第六，端点解析 `_endpoint(catalog, service_type)`**。遍历 catalog 找到 `type` 等于目标服务（`identity`、`compute`、`network`、`image`）的条目，在其 `endpoints` 中优先选择 `interface == "public"` 的地址，没有则取第一个；地址去掉尾部斜杠返回。端点缺失时抛出 `HttpError(0, "未找到 OpenStack 服务 %s 的端点", ...)`，这通常意味着服务未注册到 Keystone，或管理员账号在该项目下看不到该服务。由于每次 `_call` 都从缓存中的 catalog 解析端点，`flush()` 之后端点也会跟着刷新——如果 OpenStack 侧修改了服务地址，同样需要在平台上保存一次配置（或重启后端）来触发刷新。

**第七，路径拼接规则在 `_call` 中统一处理**。`_call(service, path, method="GET", body=None, project=None, timeout=20)` 先 `_auth(project)` 取得令牌与 catalog，再解析端点，然后做两处修正：若服务是 `compute` 且端点以 `/v2.1` 结尾，则追加 `/{project_id}`——这是因为 Nova 的 API 路径要求项目 ID；若服务是 `network` 且端点不以 `/v2.0` 结尾，则追加 `/v2.0`——兼容 Keystone 里只登记到根路径的 Neutron 端点。最后以 `X-Auth-Token` 头发起 `http_json` 调用。

**第八，配置缺失时的表现**。`os_cfg["os_auth_url"]` 为空字符串时，`_auth` 会尝试向 `/auth/tokens` 发请求，因相对 URL 无法打开而抛出 `status=0` 的 `HttpError`，经路由层翻译为“无法连接 OpenStack，请检查认证地址”。因此在全新部署、尚未配置 OpenStack 的情况下访问“虚拟机”页面，应看到明确的配置提示而不是 500。

## 35.4 OpenStack 资源访问：Nova、Neutron、Glance 与多项目编排

`OSClient` 的业务方法按服务分为四组：Keystone（`projects`）、Nova（`flavors`、`servers`、`server_action`、`vnc_console`、`create_server`、`keypairs`、`hypervisor_stats`、`limits`）、Glance（`images`）、Neutron（`networks`、`subnets`、`routers`、`ports`、`floatingips_all`）以及跨服务的 `quotas`。表 35-2 给出每个方法对应的 REST 路径与返回要点。

表 35-2 `OSClient` 方法、OpenStack API 与返回要点

| 方法 | 服务与路径 | 返回/说明 |
|---|---|---|
| `projects(refresh=False)` | Keystone `GET /projects` | `id`、`name`、`enabled`、`description`、`accessible`（逐个尝试在该项目下认证）；缓存 60 秒 |
| `flavors()` | Nova `GET /flavors/detail` | `id`、`name`、`vcpus`、`ram`、`disk`、`is_public`；缓存 120 秒 |
| `servers(project=None)` | Nova `GET /servers/detail?all_tenants=1` | 汇总 IP、规格、镜像名、项目名、主机、电源状态，按（项目, 名称）排序 |
| `server_action(project, id, action)` | Nova `POST /servers/{id}/action` 或 `DELETE /servers/{id}` | `start` → `{"os-start": null}`；`stop` → `{"os-stop": null}`；`reboot` → `{"reboot": {"type": "SOFT"}}`；`delete` |
| `vnc_console(project, id, type)` | Nova `POST /servers/{id}/action`（`os-getVNCConsole`），失败回退 `POST /servers/{id}/remote-consoles` | 返回 `{url, type, protocol}` |
| `create_server(...)` | Nova `POST /servers`（超时 30 秒） | 必填项目、名称、镜像、规格、网络，可选 `key_name` |
| `keypairs(project=None)` | Nova `GET /os-keypairs` | `name`、`fingerprint`，按名称排序 |
| `hypervisor_stats()` | Nova `GET /os-hypervisors/statistics` | 返回 `hypervisor_statistics` 字段 |
| `limits(project=None)` | Nova `GET /limits` | 原样返回 limits 结构 |
| `images(project=None)` | Glance `GET /v2/images?limit=100` | `id`、`name`、`status`、`size`、`disk_format`、`visibility`、`created` |
| `networks(project=None)` | Neutron `GET /networks` | 含 `shared`、`subnets`、`router:external` 等 |
| `subnets(project=None)` | Neutron `GET /subnets` | `cidr`、`gateway_ip`、`ip_version`、`network_id` |
| `routers(project=None)` | Neutron `GET /routers` | 含 `external_gateway_info`（`network_id`、`enable_snat`、`external_fixed_ips`） |
| `ports(project=None)` | Neutron `GET /ports?limit=500` | 含 `device_id`、`device_owner`、`mac_address`、`binding:host_id`、`fixed_ips` |
| `floatingips_all()` | 逐项目调用 Neutron `GET /floatingips` | 以 `id` 去重，附带所属项目名；单个项目失败被跳过 |
| `quotas(project=None)` | Neutron `GET /quotas/{project_id}` + Nova `GET /limits` | 返回 `{"neutron": {...}, "nova": {...}}`，两部分各自容错 |

几个方法的实现细节值得展开。

**`projects` 的 `accessible` 判定**。列表接口本身只能返回管理员可见的全部项目，无法说明“当前配置的管理员账号能否在该项目下拿到令牌”。代码对每个项目调用一次 `self._auth(item["name"])`，成功则 `accessible=True`，捕获 `HttpError` 则 `False`。这让前端可以标注哪些项目“有权限访问”、哪些只是“存在于 Keystone”。代价是首次查询项目列表会触发 N 次认证请求（每个项目一次），这也是项目列表缓存 60 秒的原因。`refresh=True` 可强制刷新。

**`servers` 的“富化”过程**。Nova 的 `/servers/detail` 返回的每台虚拟机只带 `flavor.id`、`image.id`、`tenant_id` 与 `addresses` 字典，直接展示对用户很不友好。`servers()` 先分别取 `projects()`（缓存 60 秒）与 `flavors()`（缓存 120 秒）建立 `id → name` 与 `id → 规格` 的映射，再对每台虚拟机做四步整理：把 `addresses` 展开为 `[{net, addr, type}]` 的扁平列表（`type` 取 `OS-EXT-IPS:type`，缺省为 `fixed`）；用 `fmap` 补全规格的 `name`/`vcpus`/`ram`/`disk`；用 `pmap` 把 `tenant_id` 换成项目名；用 `utc_to_local` 转换 `created`。最后取 `OS-EXT-SRV-ATTR:host` 为宿主机名、`OS-EXT-STS:power_state` 为电源状态。返回列表按 `(project, name)` 排序，保证前端展示顺序稳定。注意 `all_tenants=1` 是管理员视角参数，普通项目的令牌调用它只会返回自己的虚拟机，不会报错。

**`server_action` 的动作映射**。Nova 的服务器操作使用不同的“扩展体”：启动 `{"os-start": null}`、停止 `{"os-stop": null}`、软重启 `{"reboot": {"type": "SOFT"}}`（代码只实现软重启，没有硬重启选项），删除则不是 action 而是 `DELETE /servers/{id}`。不支持的 `action` 抛出 `HttpError(400, "不支持的操作: ...")`。这里没有“等待状态变化”的轮询，调用返回只说明 Nova 接受了请求，页面需要重新拉取 `servers` 才能看到 `ACTIVE`/`SHUTOFF` 等最终状态。

**`vnc_console` 的两段回退**。较老或兼容 2.1/2.6 风格的 Nova 接受 `POST /servers/{id}/action` 携带 `{"os-getVNCConsole": {"type": "novnc"}}`，响应为 `{"console": {"url": ..., "type": ..., "protocol": ...}}`；较新的微版本移除了该扩展，改用 `POST /servers/{id}/remote-consoles` 携带 `{"remote_console": {"protocol": "vnc", "type": "novnc"}}`，响应为 `{"remote_console": {...}}`。代码先尝试前者，若返回的 `HttpError.status` 不在 `(400, 409)`（例如 401 认证失败、404 服务器不存在、0 连接失败）就直接抛出，不掩盖真实错误；只有 400/409 或“响应里没有 url”才回退到 `remote-consoles`。这种“仅在语义上表示不支持时回退”的策略，比无差别重试更安全。

**`floatingips_all` 的逐项目聚合**。浮动 IP 的列表在部分 Neutron 版本中按项目隔离，因此代码遍历 `projects()`，对每个项目调用 `GET /floatingips`，单个项目失败（例如管理员在该项目无权限）则 `continue` 跳过，不中断整体；结果按浮动 IP 的 `id` 去重，并带上项目名。这条方法会触发“N 次项目认证 + N 次 Neutron 查询”，是 OpenStack 相关接口中最重的只读操作之一，前端应有加载状态提示，避免被误认为无响应。

**`quotas` 的合并与容错**。配额由两套系统分别管理：Neutron 的 `GET /quotas/{project_id}` 返回网络、子网、路由器、浮动 IP、端口、安全组数量；Nova 的 `GET /limits` 在 `limits.absolute` 中给出 `maxTotalCores`、`maxTotalRAMSize`、`maxTotalInstances`、`maxTotalFloatingIps` 及已用值 `totalCoresUsed` 等。方法先用 `_auth(project)` 取到 `project_id`，再分别请求两个接口，各自用 `try/except HttpError` 包裹，某一侧失败就把对应的子字典置空而不是让整个请求失败——这样即使用户在 Neutron 上没有配额查询权限，仍能看到 Nova 的配额信息。

**没有 Placement 封装**。Nova 从 Stein 之后把资源提供者、库存与分配迁移到了 Placement 服务，但在 `os_client.py` 中检索不到任何 `placement` 请求路径或方法（文件头注释中的服务清单是从 OpenStack 整体架构角度写的）。因此平台展示的“配额/使用量”来自 Nova 的 `limits` 与 Neutron 的 `quotas`，而不是 Placement 的 `resource_providers` 与 `usages`。读者若需要精确的“剩余可分配资源”，可以按同样的模式新增 `placement()` 方法：从 catalog 取 `type == "placement"` 的端点，调用 `/resource_providers` 与 `/resource_providers/{uuid}/inventories`，并把 `HttpError` 语义保持一致。

## 35.5 Kubernetes 客户端：三种接入模式

`k8s_client.py` 的配置读取函数 `_cfg(key, default="")` 与平台通用的 `settings.get` 不同：它直接 `store.local_query` 查本地 `settings` 表中的键，取不到就返回默认值并捕获所有异常。这样做的原因是 Kubernetes 接入配置（`k8s_api_server`、`k8s_token`、`k8s_kubeconfig`）需要独立于 OpenStack 等分组存在，且读取要尽量轻量、不在配置元数据白名单内。`K8sClient` 在实例化时调用 `_load()` 决定接入模式，优先级与细节如下：

```python
def _load(self):
    host = os.environ.get("KUBERNETES_SERVICE_HOST")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    api_server = _cfg("k8s_api_server").strip()
    api_token = _cfg("k8s_token").strip()
    if api_server:                                 # 模式一：API Server + Token
        self.base = api_server.rstrip("/")
        self.token = api_token or None
        self.ssl_ctx = ssl._create_unverified_context()
        return
    if host:                                       # 模式二：集群内 ServiceAccount
        self.base = "https://%s:%s" % (host, port)
        with open(os.path.join(SA_DIR, "token"), "r") as f:
            self.token = f.read().strip()
        ca = os.path.join(SA_DIR, "ca.crt")
        self.ssl_ctx = ssl.create_default_context(cafile=ca) if os.path.exists(ca) else ssl._create_unverified_context()
        return
    path = _cfg("k8s_kubeconfig").strip() or os.environ.get("KUBECONFIG", "")   # 模式三：kubeconfig
    if not path:
        raise HttpError(0, "未配置 API Server+Token 或 kubeconfig")
    text = open(path, "r", encoding="utf-8").read()
    m = re.search(r"server:\s*(\S+)", text)
    if not m:
        raise HttpError(0, "kubeconfig 缺少 server")
    self.base = m.group(1).rstrip("/")
    m = re.search(r"token:\s*(\S+)", text)
    if m:
        self.token = m.group(1)
        self.ssl_ctx = ssl._create_unverified_context()
        return
    mc = re.search(r"client-certificate-data:\s*(\S+)", text)
    mk = re.search(r"client-key-data:\s*(\S+)", text)
    if mc and mk:
        # base64 解码到临时文件，用 load_cert_chain 加载客户端证书
        ...
        return
    self.ssl_ctx = ssl._create_unverified_context()
```

表 35-3 对比了三种模式的适用场景与细节。

表 35-3 `K8sClient` 的三种接入模式

| 模式 | 触发条件（按优先级） | 认证方式 | TLS 校验 | 适用场景 |
|---|---|---|---|---|
| API Server + Token | 本地 `settings` 中 `k8s_api_server` 非空（可配 `k8s_token`） | 请求头 `Authorization: Bearer <token>`；token 为空时不带 | 未校验（`ssl._create_unverified_context()`） | 平台部署在集群外，或连接外部集群（如多云纳管的另一个 K3s/K8s） |
| 集群内 ServiceAccount | 环境变量 `KUBERNETES_SERVICE_HOST` 存在 | 读取 `/var/run/secrets/kubernetes.io/serviceaccount/token` | 优先用 `ca.crt` 建立默认信任链；文件不存在时不校验 | 平台以 Pod 形式运行在集群内（书中的默认部署方式） |
| kubeconfig 文件 | 以上皆不满足，取 `settings` 的 `k8s_kubeconfig` 或环境变量 `KUBECONFIG` | 正则提取 `token:`；否则解码 `client-certificate-data`/`client-key-data` 到临时文件做双向 TLS | token 方式不校验；证书方式设置 `check_hostname=False`、`CERT_NONE` 并加载客户端证书 | 单机脚本、开发调试、CI 中使用管理员 kubeconfig |

三点补充说明。第一，**优先级的用意**：显式配置（模式一）覆盖集群内自动发现（模式二），集群内自动发现覆盖文件（模式三），这样在集群内运行的 Pod 只要在平台设置里填了外部集群的 API Server 与 Token，就能“纳管外部集群”，而不受当前 Pod 所在集群的影响；反之什么都不填时，Pod 自动使用自己的 ServiceAccount。第二，**权限边界**：书中的 `platform/k8s/platform.yaml` 为后端创建了 ServiceAccount、ClusterRole 与 `ClusterRoleBinding`，绑定到内置的 `cluster-admin` 角色——这解释了为什么平台能够创建命名空间、部署 StatefulSet、读取节点与事件，也提醒部署者这等同于“平台后端拥有集群管理员权限”，必须用强口令保护平台管理员账号并限制 30888 端口的访问。第三，**TLS 校验的取舍**：三种模式中的 token 方式都使用了未校验的 SSL 上下文，这在实验环境中省去了证书分发，但在共享网络中存在中间人风险；证书方式虽然能通过客户端证书完成认证，也关闭了服务端主机名校验。生产环境应改为加载集群 CA 并开启 `check_hostname`（模式二已经这样做了）。

`_req` 是所有 Kubernetes API 请求的唯一出口：

```python
def _req(self, path, method="GET", body=None, content_type="application/json",
         timeout=20, allow_404=False):
    url = self.base + path
    headers = {"Accept": "application/json"}
    if self.token:
        headers["Authorization"] = "Bearer " + self.token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx) as r:
            text = r.read().decode("utf-8", "replace")
            return json.loads(text) if text.strip() else None
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", "replace")
        if allow_404 and e.code == 404:
            return None
        try:
            msg = json.loads(err).get("message", err)
        except Exception:
            msg = err
        raise HttpError(e.code, "K8s API %s %s: %s" % (method, path, str(msg)[:400]))
    except urllib.error.URLError as e:
        raise HttpError(0, "K8s API 连接失败: %s" % getattr(e, "reason", e))
```

这里有三条重要约定。其一，**`allow_404`**：Kubernetes 的“读取可能不存在的资源”大量使用 `GET` + 404 表示不存在（而不是列表后筛选），`allow_404=True` 让 404 返回 `None` 而不是抛异常，调用方据此决定“创建还是更新”。`apply_object`、`get_deployment`、`delete_resource`、`service_health` 等都依赖这一语义。其二，**错误信息提取**：Kubernetes 的错误响应体是 `{"kind":"Status","message":"...","code":404}` 结构，`_req` 会取其中的 `message` 拼成“K8s API METHOD path: message”，最多 400 字符；非 JSON 响应体则原样截断。例如对不存在的 Deployment 执行 `PATCH`，用户会看到“K8s API PATCH /apis/apps/v1/namespaces/default/deployments/foo: deployments.apps \"foo\" not found”。其三，**内容类型参数化**：默认 `application/json`，而 `_patch` 固定使用 `application/strategic-merge-patch+json`——这是 Kubernetes 的 Strategic Merge Patch，它按“列表合并键”（如 `containers` 按 `name` 合并）来合并字段，因此只提交 `{"spec": {"replicas": 3}}` 不会把 Deployment 的其他字段清空。

`get_k8s()` 是模块级单例获取函数：第一次调用时实例化 `K8sClient`（此时读取配置、加载证书），之后复用同一实例。这样做的收益是避免每个请求都重新读文件与建立 SSL 上下文；代价是**修改 Kubernetes 接入配置后需要重启后端 Pod 才能生效**（与 OpenStack 配置有 `flush()` 不同，Kubernetes 客户端没有提供 `flush()`，设置页保存后不会重建单例）。如果配置错误导致 `K8sClient()` 构造时抛出 `HttpError`，单例保持为 `None`，下次调用会重新尝试，因此“先报错、改配置、再刷新”的路径在未成功实例化之前是可以自愈的；一旦实例化成功，后续改配置就需要重启。

## 35.6 Kubernetes 常用资源操作

`K8sClient` 的只读方法返回的都是“裁剪后”的字段集合，写入方法则是对特定资源的 PATCH/POST/DELETE 封装。表 35-4 给出方法与 API 路径的对应关系。

表 35-4 `K8sClient` 方法与 Kubernetes API 路径

| 方法 | 方法与路径 | 返回/说明 |
|---|---|---|
| `nodes()` | `GET /api/v1/nodes`；另取 `GET /apis/metrics.k8s.io/v1beta1/nodes`（失败忽略） | 名称、Ready、角色、版本、IP、OS、架构、容量、可分配量、已用量、CPU/内存百分比、污点；控制平面节点排前 |
| `namespaces()` | `GET /api/v1/namespaces` | 命名空间列表 |
| `pods(ns=None)` | `GET /api/v1/pods` 或 `/api/v1/namespaces/{ns}/pods` | Pod 列表（含节点、状态、重启次数、所属工作负载等） |
| `deployments(ns=None)` | `GET /apis/apps/v1/deployments` 或带命名空间 | Deployment 列表 |
| `services(ns=None)` | `GET /api/v1/services` 或带命名空间 | Service 列表 |
| `events(ns=None, limit=80)` | `GET /api/v1/events`（按命名空间可选） | 事件列表，默认最近 80 条 |
| `get_deployment(ns, name)` | `GET /apis/apps/v1/namespaces/{ns}/deployments/{name}` | 不存在返回 `None` |
| `scale(ns, name, replicas)` | `PATCH`（strategic merge） | `{"spec": {"replicas": n}}` |
| `update_image(ns, name, image, container=None)` | `PATCH` | 先取 Deployment，定位容器（默认第一个），仅提交 `{name, image}` |
| `restart(ns, name)` | `PATCH` | 给 Pod 模板加 `kubectl.kubernetes.io/restartedAt` 注解触发滚动重启 |
| `delete_deployment` / `delete_service` | `DELETE` 对应路径 | 删除工作负载/服务 |
| `apply_deployment(...)` | 先 `GET`；存在则 `PATCH`，否则 `POST /apis/apps/v1/namespaces/{ns}/deployments` | 默认 requests 20m/32Mi、limits 500m/256Mi；返回创建或补丁后的对象 |
| `apply_service(...)` | 先 `GET`（`allow_404`）；存在则 `PATCH`，否则 `POST` | 支持 `ClusterIP` 与 `NodePort`（`nodePort` 可指定）；端口名固定 `http` |
| `ensure_namespace(ns)` | `GET /api/v1/namespaces/{ns}`；不存在则 `POST /api/v1/namespaces` | 幂等创建命名空间 |
| `deployment_status(ns, name)` | 基于 `get_deployment` 计算 | 见下文 `done` 判定 |
| `wait_rollout(ns, name, timeout=240, interval=3)` | 轮询 `deployment_status` | 返回 `(ok, detail)`，默认最长等 4 分钟 |
| `service_health(ns, name, timeout=5)` | 读 Service 取 `clusterIP` 与端口，再对其发起 HTTP GET | 返回 `(ok, detail)`；HTTP < 500 视为“进程存活” |

几个关键实现的分析如下。

**`parse_cpu` 与 `parse_mem`**。Kubernetes 的 CPU 用量字符串可能是 `123m`（毫核）、`0.5` 或 `1000000n`（纳核），`parse_cpu` 统一换算为“核”的浮点数（`m` 除以 1000，`n` 除以 1e9，否则按浮点解析）。内存字符串带二进制或十进制单位（`Ki`/`Mi`/`Gi`/`Ti` 与 `K`/`M`/`G`/`T`），`parse_mem` 按单位乘数换算为字节整数。这两个函数让 `nodes()` 能够计算 `cpu_pct = cpu_used / cpu_alloc * 100` 与 `mem_pct`，其中 `cpu_used`/`mem_used` 来自 metrics-server 的 `usage` 字段（未安装 metrics-server 时该请求失败被忽略，用量记为 0，节点仍可正常展示容量与可分配量）。需要注意 `parse_mem` 的循环顺序：字典中 `Ki` 排在 `K` 之前，`Mi` 排在 `M` 之前，因此 `"1024Ki"` 会先匹配 `Ki` 而不会误匹配 `K`，这个顺序是正确性的前提。

**`nodes()` 的排序与角色识别**。节点角色从标签 `node-role.kubernetes.io/<role>` 中提取，没有则记为 `worker`；排序时控制平面节点（角色包含 `control-plane` 或 `master`）排在最前，其余按名称排序。节点地址取 `InternalIP`，容量与可分配量分别给出原始字符串与换算后的数值，污点只列出键名。这些字段正好对应前端“集群节点”卡片的展示需求。

**`restart` 的实现方式**。Kubernetes 没有“重启 Deployment”的原生动作，`kubectl rollout restart` 的本质是修改 Pod 模板的注解，使模板哈希变化从而触发新的 ReplicaSet。代码正是这样做的：生成 UTC 时间字符串写入 `kubectl.kubernetes.io/restartedAt` 注解，通过 strategic merge PATCH 提交。由于只改注解不改容器定义，其他字段（包括之前 set 的镜像、环境变量、资源限制）都被保留。

**`apply_deployment` 的“存在则补丁、不存在则创建”**。这个方法被部署流水线与应用管理大量调用。创建时构造完整的 Deployment：`labels` 默认为 `{"app": name}`，容器名默认为资源名，端口取 `containerPort`，环境变量由字典转为 `[{name, value}]` 列表，资源限额固定为 requests `20m`/`32Mi`、limits `500m`/`256Mi`。已存在时，它**不提交完整的 Deployment 对象**，而是只提交 `{"spec": {"replicas": ..., "template": {"spec": {"containers": [container]}}}}` 一个 strategic merge patch。为什么不能直接 PUT 完整对象？因为 Deployment 的 `spec.selector` 在创建后不可变，而 `metadata` 中的 `resourceVersion` 等字段在 PUT 时需要匹配；用 strategic merge patch 只声明“要改的字段”，由 API Server 合并到现有对象，既避免了 `selector` 冲突，也避免了“未提交的字段被清空”的问题。需要注意：patch 中的 `containers` 列表按 `name` 合并，因此容器名必须与现有 Deployment 中的一致（默认都用 `name`，所以默认流程是自洽的；如果 Deployment 是用户手工创建且容器名不同，这里会新增一个容器而不是替换原容器，这是使用自定义 Deployment 时需要注意的边界）。

**`deployment_status` 的“完成”判定**。它返回 `replicas`（期望）、`ready`、`updated`、`available`、`total`、`generation`、`observedGeneration`、`image` 以及布尔量 `done`，其中：

```python
"done": (obs >= gen and want == st.get("updatedReplicas", 0)
         and want == st.get("availableReplicas", 0) and want == st.get("replicas", 0))
```

四个条件分别表示：API Server 已经观察到最新的 spec 变更（`observedGeneration >= generation`）；所有期望副本都已更新到新模板；所有期望副本都可用；当前总副本数等于期望值。`wait_rollout` 每 3 秒调用一次 `deployment_status`，在 240 秒内等到 `done` 为真返回 `(True, "就绪 n/n，镜像 xxx")`；超时返回 `(False, ...)` 并附上最后的副本统计，便于判断是“卡在更新中”还是“Pod 一直不可用”。轮询采用固定间隔而非指数退避，简单直观，但在副本多、镜像拉取慢时 240 秒可能不够，此时调用方（流水线步骤）可以把超时作为参数传入。

**`service_health` 的定位**。它先读取 Service 对象拿到 `clusterIP` 与第一个端口的 `port`，然后从后端 Pod 直接访问 `http://{clusterIP}:{port}/`。由于后端 Pod 运行在集群内（或能路由到 ClusterIP 的环境），这个请求能反映“服务是否有进程在监听并可返回 HTTP 响应”；返回 4xx 被视为 `ok=True`（服务活着，只是路径不存在或需要认证），5xx 或连接失败为 `False`。`Headless`（`clusterIP: None`）的 Service 会直接返回 `(False, "Service 无 ClusterIP")`。这是一个“粗粒度健康检查”，适合部署后快速确认服务已起来，不替代应用自身的 `/healthz` 探针。

## 35.7 动态资源与工作负载扩展：`k8s_ext.py`

`k8s_client.py` 提供的是“常用资源”的专用方法（节点、Pod、Deployment、Service），而 `k8s_ext.py` 要做的是两件更通用的事：**用一张映射表把任意 kind 变成合法的 API 路径**（支持应用部署包中的 YAML/Helm 渲染结果），以及**补齐 StatefulSet 与 Deployment 版本历史/回退**。它不新建 HTTP 客户端，而是复用 `get_k8s()` 的单例与 `_req`，因此继承同样的认证、TLS、超时与错误语义。

映射表 `KIND_MAP` 共 22 项，每项是 `kind → (group/version, plural, namespaced)`：

表 35-5 `KIND_MAP` 支持的资源类型

| API 组 | kind | plural | 命名空间级 |
|---|---|---|---|
| `apps/v1` | `Deployment`、`StatefulSet`、`DaemonSet`、`ReplicaSet` | `deployments`、`statefulsets`、`daemonsets`、`replicasets` | 是 |
| `v1` | `Service`、`ConfigMap`、`Secret`、`PersistentVolumeClaim`、`ServiceAccount`、`Pod` | `services`、`configmaps`、`secrets`、`persistentvolumeclaims`、`serviceaccounts`、`pods` | 是 |
| `v1` | `Namespace`、`PersistentVolume` | `namespaces`、`persistentvolumes` | 否 |
| `batch/v1` | `Job`、`CronJob` | `jobs`、`cronjobs` | 是 |
| `networking.k8s.io/v1` | `Ingress`、`NetworkPolicy` | `ingresses`、`networkpolicies` | 是 |
| `autoscaling/v2` | `HorizontalPodAutoscaler` | `horizontalpodautoscalers` | 是 |
| `rbac.authorization.k8s.io/v1` | `Role`、`RoleBinding`、`ClusterRole`、`ClusterRoleBinding` | `roles`、`rolebindings`、`clusterroles`、`clusterrolebindings` | Role/RoleBinding 是；Cluster 级否 |
| `storage.k8s.io/v1` | `StorageClass` | `storageclasses` | 否 |

`resource_path(kind, ns=None, name=None)` 是路径生成器：

```python
def resource_path(kind, ns=None, name=None):
    if kind not in KIND_MAP:
        raise ValueError("不支持的资源类型: %s" % kind)
    gv, plural, namespaced = KIND_MAP[kind]
    base = "/api/v1" if gv == "v1" else "/apis/" + gv
    if namespaced:
        if not ns:
            raise ValueError("资源 %s 需要命名空间" % kind)
        p = "%s/namespaces/%s/%s" % (base, ns, plural)
    else:
        p = "%s/%s" % (base, plural)
    if name:
        p += "/" + name
    return p
```

这段逻辑浓缩了 Kubernetes REST 路径的两类前缀规则：核心组（`v1`）走 `/api/v1`，其他 API 组走 `/apis/{group}/{version}`；命名空间级资源必须在路径中插入 `/namespaces/{ns}`，集群级资源（Namespace、PersistentVolume、ClusterRole、ClusterRoleBinding、StorageClass）则直接接资源复数名。`name` 存在时追加 `/{name}` 得到单资源路径，否则得到集合路径。两个防御性校验值得肯定：未知 kind 或需要命名空间却没给 `ns`，都抛 `ValueError`——路由层会把它转换为“业务失败”的中文响应，而不是让后端把请求发到一个拼错的 URL 上收到 404。需要注意 `KIND_MAP` 中的 `HorizontalPodAutoscaler` 使用的是 `autoscaling/v2`，如果你的集群较老只支持 `v2beta2`，需要在该表里调整版本；这是“硬编码版本”带来的升级成本。

`apply_object(obj, default_ns="default")` 是部署包渲染结果落地的主入口：

```python
def apply_object(obj, default_ns="default"):
    """应用单个 Kubernetes 资源对象：存在则 PUT，不存在则 POST"""
    if not isinstance(obj, dict) or not obj.get("kind"):
        raise ValueError("资源缺少 kind")
    kind = obj["kind"]
    meta = obj.get("metadata") or {}
    name = meta.get("name", "")
    if not name:
        raise ValueError("%s 缺少 metadata.name" % kind)
    ns = meta.get("namespace") or (default_ns if KIND_MAP.get(kind, ("", "", True))[2] else None)
    if KIND_MAP.get(kind, ("", "", True))[2]:
        meta["namespace"] = ns
    obj["metadata"] = meta
    k8s = get_k8s()
    path = resource_path(kind, ns, name)
    existing = k8s._req(path, allow_404=True)
    if existing is None:
        return k8s._req(resource_path(kind, ns), method="POST", body=obj)
    return k8s._req(path, method="PUT", body=obj)
```

它体现的思路是“读—判—写”三步：先根据 kind 与命名空间生成单资源路径，`GET` 并允许 404；不存在则向集合路径 `POST`，存在则向单资源路径 `PUT` 整个对象。与 `apply_deployment` 使用 strategic merge patch 不同，这里是完整对象 `PUT`（虽然函数文档注释里写着“server-side apply”，但实现并非 K8s 的 Server-Side Apply，而是 GET 后 PUT/POST）。这带来两个后果：一方面，对象必须以 YAML 原样提交，且后续更新时如果用户在集群侧手工修改过字段（例如用 `kubectl edit` 加了 limit），下次 `apply_object` 会用提交的对象覆盖这些手工修改；另一方面，`PUT` 要求 `metadata.resourceVersion` 在部分场景下匹配，而如果 `existing` 与提交对象有并发修改，可能收到 409 冲突。理解它是“声明式覆盖”而非“字段级合并”，对排查“部署包重新应用后手工改动丢失”非常重要。`get_resource(kind, ns, name)` 与 `delete_resource(kind, ns, name)` 则是同一套路径生成的两行封装，后者 `allow_404=True` 使“删除不存在的资源”也视为成功（幂等删除）。

StatefulSet 的支持从 `_sts_item` 开始：它把 StatefulSet 对象整理成与 Deployment 类似的字段集合，包括 `name`、`namespace`、`replicas`、`ready`（`readyReplicas`）、`current`、`updated`、`available`（优先 `availableReplicas`，缺省用 `readyReplicas`）、`service_name`（`spec.serviceName`）、`containers`（名称、镜像、端口）、`images`、`selector`、`volumes`（来自 `volumeClaimTemplates` 的名字列表）以及 `revision`（来自注解）。在此基础上提供 `statefulsets(ns=None)`、`get_statefulset(ns, name)`、`scale_statefulset`、`restart_statefulset`、`update_statefulset_image`、`delete_statefulset`。StatefulSet 的扩缩容与重启与 Deployment 同理，都是 strategic merge patch；删除则走 `DELETE`。需要注意，StatefulSet 的 `volumeClaimTemplates` 在创建后不可修改，因此“修改存储大小”不在这些方法的能力范围内。

滚动更新的等待被统一为 `wait_rollout(kind, ns, name, timeout=240, interval=3)`，内部调用 `_workload_status`：对 Deployment 复用 `k8s.get_deployment`，对 StatefulSet 用 `get_statefulset`；`done` 的判定条件在 Deployment 的基础上对 StatefulSet 多了一项 `detail = st.get("updateRevision") == st.get("currentRevision")`——因为 StatefulSet 是逐个 Pod 逆序更新的，只有当前版本与更新版本一致才说明所有 Pod 都已切到新模板。`_workload_status` 里还计算了 `status` 子路径（`.../deployments/{name}/status`）但实际未使用，属于预留。

版本历史与回退是本节最有意思的部分。`deployment_revisions(ns, name)` 先请求 `GET /apis/apps/v1/namespaces/{ns}/replicasets?labelSelector=app%3D{name}`（即 `app=<name>` 的标签选择器），再读取 Deployment 的 `spec.selector.matchLabels`，用它对返回的 ReplicaSet 标签做二次过滤——这是必要的，因为标签选择器 `app=<name>` 可能匹配到同名的其他 ReplicaSet 或用户手工创建的 ReplicaSet，只有与 Deployment 的 selector 完全匹配的才是它名下的历史版本。每个 ReplicaSet 读取注解 `deployment.kubernetes.io/revision` 得到修订号、`kubernetes.io/change-cause` 得到变更原因，并给出镜像列表、副本数、就绪数、创建时间，最后按修订号倒序返回。`rollout_undo(ns, name, revision)` 的实现不是调用任何“回滚”API，而是**遍历历史找到目标修订号对应的 ReplicaSet，取出其镜像，再调用 `k8s.update_image` 把镜像改回去**：

```python
def rollout_undo(ns, name, revision):
    """按修订号回退 Deployment：找到历史 ReplicaSet 的镜像并更新回去"""
    k8s = get_k8s()
    for r in deployment_revisions(ns, name):
        if r["revision"] == int(revision) and r["images"]:
            return k8s.update_image(ns, name, r["images"][0])
    raise ValueError("未找到修订版本 %s" % revision)
```

这种做法有两个局限：它只回退**第一个容器的镜像**，若两个版本之间还改了环境变量、资源限制、副本数或启动命令，这些变更不会被回退；它会把回退动作记为一个**新的修订号**（因为 `update_image` 是一次新的模板变更），而不是像 `kubectl rollout undo` 那样“复活旧 ReplicaSet”。对于以“镜像版本”为主要变更维度的连续部署场景，这种简化通常足够；若需要完整回滚，应改用 `PUT` 提交历史 ReplicaSet 的 Pod 模板（同时保留当前 selector）。`rollout_history_all(kind, ns, name)` 对 Deployment 直接返回 `deployment_revisions`；对 StatefulSet 则返回一条“伪历史”——`revision: 1`、当前镜像、当前副本与就绪数，并额外带上 `current_revision` 与 `update_revision` 两个字段，因为 StatefulSet 的 `ControllerRevision` 对象并不像 Deployment 的 ReplicaSet 那样容易枚举，代码选择了简化。`delete_workload(kind, ns, name, with_service=False)` 则统一了删除入口：StatefulSet 走 `delete_statefulset`、DaemonSet 走 `resource_path` 的 `DELETE`、其余走 `k8s.delete_deployment`，可选一并删除同名 Service。

## 35.8 Prometheus、Alertmanager 与 Agent 客户端

`prom_client.py` 与 `agent_client.py` 都是“模块级函数”风格，不定义类，配置从 `settings` 读取（`prom_url`、`am_url`、`agent_url`、`agent_token` 均为平台设置项；`agent_token` 属于 `SECRET_KEYS`，接口返回时脱敏，但客户端内部读到的是真实值）。两者的请求统一委托给 `http_json`，默认超时 15 秒（Agent 的 get/post 分别为 20/60 秒，显式传入）。表 35-6 汇总了这两个模块的方法、外部 API 与凭据方式。

表 35-6 Prometheus / Alertmanager / Agent 客户端方法一览

| 模块.方法 | 外部接口 | 凭据/头 | 返回处理 |
|---|---|---|---|
| `prom_client.query(expr, ts=None)` | Prometheus `GET /api/v1/query` | 无（依赖 `prom_url` 可达） | 返回 `data.result` 原始列表，异常由 `http_json` 抛出 |
| `prom_client.query_value(expr, default=0.0)` | 同上 | 同上 | 取第一个结果的 `value[1]` 转浮点，任何异常返回 `default` |
| `prom_client.query_range(expr, start, end, step="60s")` | Prometheus `GET /api/v1/query_range` | 同上 | 过滤 `NaN`/`+Inf`/`-Inf`，时间戳转毫秒整数，值保留 4 位小数 |
| `prom_client.targets()` | `GET /api/v1/targets?state=active` | 同上 | 裁剪为 `job`、`instance`、`health`、`lastError`、`scrapeUrl`、`lastScrape`（本地时间） |
| `prom_client.rules()` | `GET /api/v1/rules` | 同上 | 只保留 `type == "alerting"` 的规则，含状态、健康、严重级别、摘要与告警数 |
| `am_alerts()` | Alertmanager `GET /api/v2/alerts?active=true&silenced=true&inhibited=true&unprocessed=true` | 无（依赖 `am_url`） | 指纹、告警名、级别、实例、摘要、状态、是否被静默/抑制、起止时间（本地）、标签 |
| `am_silences()` | `GET /api/v2/silences` | 同上 | 把 matcher 格式化成 `name=value`、`name=~value`、`name!=value`、`name!~value` 字符串 |
| `am_create_silence(matchers, duration_seconds, comment, created_by="cloudops")` | `POST /api/v2/silences` | 同上 | `startsAt`/`endsAt` 以 UTC ISO8601（`...Z`）生成；`isEqual` 固定为 `True` |
| `am_delete_silence(sid)` | `DELETE /api/v2/silence/{sid}` | 同上 | 原样返回响应 |
| `agent_client.get/post` | `{agent_url}{path}` | `X-Agent-Token` 头 | 默认 20 秒 / 60 秒，返回 `http_json` 结果 |
| `agent_client.get_for/post_for` | `resolve_target(host) + path` | 主机级或平台级 `X-Agent-Token` | 面向多主机纳管：若主机记录有 `agent_url` 用其值，否则用 `http://{address}:9199` |

`prom_client` 的几处细节直接影响监控页面的正确性与性能。

**`query_range` 的数值清洗**。Prometheus 返回的时间序列是 `[[unix秒(浮点), "字符串值"], ...]`，图表组件需要 `[毫秒整数, 数字]`。代码把每个样本转成 `[int(float(t) * 1000), round(float(v), 4)]`，并且**过滤掉值为 `"NaN"`、`"+Inf"`、`"-Inf"` 的样本**——这些值在 PromQL 中合法（例如除以零或没有历史数据时），但 JSON 无法直接表达并被前端图表解析，过滤后曲线在该点断开而不是报错。`query_value` 则相反，它只需要一个标量：取第一条结果的 `value[1]` 转浮点，异常时返回默认值（默认 `0.0`），适合“监控总览”里那种“拿不到就显示 0”的卡片指标。两个函数一个严格、一个宽容，体现了“图表要真实断点、卡片要稳定显示”的不同取向。

**`_prom` 与 `_am` 的地址来源**。`settings.get("prom_url")` 每次调用都读配置（`settings.get` 内部有短缓存），因此修改 Prometheus 地址后无需重启即可生效，这与 Kubernetes 客户端需要重启不同。`_prom` 使用 `base.rstrip("/") + path + qs(params)` 拼接，`qs` 会丢掉值为 `None` 的参数（所以 `query(expr, ts=None)` 不会发出空 `time` 参数）。

**`am_silences` 的 matcher 格式化**。Alertmanager v2 的静默条件是一组 `{name, value, isRegex, isEqual}` 对象；列表页需要展示为人类可读的表达式。代码根据 `isRegex` 与 `isEqual` 两个布尔组合出四种运算符：正则且相等用 `=~`、正则且不等用 `!~`、非正则且相等用 `=`、非正则且不等用 `!=`，然后拼成 `name<op>value` 的字符串数组。`am_create_silence` 则相反：把前端传入的 `[{name, value, isRegex}]` 转回对象，`isEqual` 固定为 `True`，并生成 UTC 的 `startsAt`（当前时间）与 `endsAt`（当前时间加 `duration_seconds`）。**时间必须用 UTC 且带 `Z` 后缀**，因为 Alertmanager 按 RFC3339 解析，本地时间字符串会被错误理解。`createdBy` 默认 `"cloudops"`，`comment` 为空时也会补一个默认值，保证静默记录可追溯。

**Agent 客户端的令牌头与多主机解析**。Agent 的认证不是 Bearer 而是自定义头 `X-Agent-Token`，值来自平台设置 `agent_token`（第 33 章提到它不允许被设置为空）。`resolve_target(host)` 是多主机纳管的关键：平台支持在“物理主机/主机 Agent”页面登记多台主机，每条记录可能带有自己的 `agent_url` 与 `agent_token`；解析规则是——如果传入的不是字典（单主机场景）就返回平台级 `agent_url` 与 `agent_token`；如果是主机记录，优先用其中的 `agent_url`，为空但有 `address` 时拼成 `http://{address}:9199`（Agent 的默认 systemd 服务端口），仍为空则回退平台级 `agent_url`；令牌优先用主机记录中的 `agent_token`，为空回退平台级令牌。`get`/`post` 使用平台级目标，`get_for`/`post_for` 使用主机级目标，两套函数让“单主机 Agent”与“多主机采集”共用同一套接口。默认超时的差异（读 20 秒、写 60 秒）也反映了 Agent 接口的实际耗时特征：`/mariadb/ensure-db` 这类写操作需要在 MariaDB 上执行 DDL，耗时明显长于读取指标。

## 35.9 统一错误处理、超时与改进建议

客户端层的所有失败都以 `HttpError` 的形式向上冒泡，最终由 `server.py` 的异常处理分支转换为响应。对调用方面言，一次外部调用失败可能经历四层处理，表 35-7 给出每层的形态与职责。

表 35-7 客户端错误的分层与响应形态

| 层次 | 形态 | 典型来源 | 处理结果 |
|---|---|---|---|
| 网络/传输层 | `urllib.error.URLError`、超时 | 服务未启动、地址不可达、DNS 失败、TLS 握手失败 | 被 `http_json` 或 `_req` 包装为 `HttpError(0, "连接失败: ...")` |
| HTTP 协议层 | `urllib.error.HTTPError` | 401 认证失败、404 资源不存在、409 冲突、400 参数错误、5xx 服务端错误 | `HttpError(status, body, url)`；K8s 侧提取 `message`；`allow_404` 时 404 转为 `None` |
| 业务语义层 | `HttpError` 被再次抛出或包装 | `_endpoint` 找不到服务端点、`rollout_undo` 找不到修订号（实为 `ValueError`）、`resource_path` 不支持/缺命名空间（`ValueError`） | 路由层把 `ValueError` 转为 `ApiError`，把 `HttpError` 按关键字翻译为中文提示 |
| 前端呈现层 | `{"code": 1, "msg": "..."}`（HTTP 200） | 所有业务失败 | 前端弹出错误提示；仅未登录（401）与请求体过大（413）等少数情况使用真实状态码 |

这套分层的好处是“错误信息在正确的层被补充”：传输层只知道“连不上”，协议层知道“401 还是 404”，业务层知道“是端点缺失”，展示层知道“怎么说人话”。不便之处在于，`HttpError.status` 同时承载了 HTTP 状态码与“0 表示连接失败”两种语义，调用方若要区分“OpenStack 返回 404”与“OpenStack 连不上”，只能检查 `status == 0`；而且 `err_body` 在通用 `http_json` 中不做 JSON 解析（只有 K8s 客户端做了 `message` 提取），所以 OpenStack 的错误体通常是一段原始 JSON 文本，路由层的翻译只能依赖关键字匹配。这些是读代码时应有心理准备的“历史简化”。

结合前文各节，可以整理出六条面向维护者的改进建议，作为二次开发的起点。

**其一，Kubernetes 客户端支持配置热更新。** 目前 `get_k8s()` 单例在首次成功实例化后不会感知 `k8s_api_server`/`k8s_token`/`k8s_kubeconfig` 的变化，修改设置后需要重启 Pod；而 OpenStack 客户端有 `flush()`。可以在平台设置保存路由中增加“若变更包含 `k8s_*` 键则重置 `k8s_client = None`”，并在 `K8sClient` 中记录构造时的配置指纹，`get_k8s()` 每次比对指纹决定是否重建。同时 `_tmpfiles` 中保存的客户端证书临时文件在实例被替换时应删除，避免长期运行时在 `/tmp` 残留私钥文件。

**其二，为只读调用增加有限重试。** 五个客户端都没有自动重试，任何一次瞬时错误（连接被重置、API Server 重启中）都会直接冒泡为业务失败。可以为幂等的 `GET` 增加“最多重试 2 次、间隔 1 秒、仅对 `status` 为 0 或 5xx”的策略，而写操作（`POST`/`PATCH`/`DELETE`）保持不重试或使用幂等键，避免重复创建。`wait_rollout` 这种轮询本身已有“超时 + 间隔”语义，不需要外层重试。

**其三，收窄 TLS 校验的例外范围。** 当前 Kubernetes 的 token 方式、kubeconfig 的 token 方式以及 OpenStack 的认证与调用都使用了未校验的 SSL 上下文。建议在配置中增加“跳过证书校验”开关（默认关闭），或在文档中明确“仅实验环境可用”，并在生产部署时把集群 CA 与 OpenStack CA 挂载进容器。对于自签证书的内部集群，也可以提供 `ca_file` 配置项，用 `ssl.create_default_context(cafile=...)` 建立信任链。

**其四，统一超时配置并暴露到设置页。** 表 35-1 中的超时全部硬编码在函数签名里，遇到“镜像拉取慢导致 `wait_rollout` 240 秒不够”或“OpenStack 创建虚拟机超过 30 秒”时只能改代码。可以把 `http_json` 超时、`wait_rollout` 超时与轮询间隔做成平台设置项，并把它们纳入 `settings.META`（校验范围、脱敏不需要），同时在前端“系统设置”中展示，减少改代码重启的次数。

**其五，补齐在声明中出现但未实现的接口。** 最典型的是 Placement（`os_client.py` 文件头提到但没有任何方法），其次是 k8s_client 中 `_workload_status` 计算的 `status` 子路径未使用、`apply_object` 文档注释写“server-side apply”而实现是 GET 后 PUT。建议要么实现（Placement 查询资源提供者、`apply_object` 改用 `PATCH` + `application/apply-patch+yaml` 与 `fieldManager`），要么修正注释，避免后来者按注释误解行为。

**其六，为客户端增加契约测试。** 当前模块没有任何自动化测试，最容易出错的正是“外部 API 字段路径”与“方言/版本差异”。可以写一组不依赖真实集群的单元测试：用 `unittest.mock.patch` 替换 `util.http_json` 与 `K8sClient._req`，断言 `resource_path` 对 22 种 kind 的输出、`parse_cpu`/`parse_mem` 的边界值（`"0"`、`"100m"`、`"1Gi"`、`"1024Ki"`）、`query_range` 对 `NaN`/`+Inf` 的过滤、`am_silences` 的四种运算符格式化、`servers()` 在缺少 `flavor` 字段时不抛异常等。这类测试不需要 OpenStack 与 Kubernetes 环境，却能在重构时守住最容易被破坏的字段契约。

测试客户端还有一个实用技巧：由于所有方法最终都落到 `http_json` 或 `_req` 的两个入口，可以在调试时临时在这两个函数里打印“方法、URL、响应状态与耗时”（不打印请求头与响应体中的令牌），就能得到完整的调用轨迹；在生产环境则应避免打印包含 `Authorization`/`X-Auth-Token`/`X-Agent-Token` 的请求头，这与第 33 章“凭据不进日志”的约定一致。此外，排查外部接口问题时应按“先验证网络可达、再验证凭据、再验证资源路径”的顺序：用 `curl` 直接访问 OpenStack 的 `/v3/auth/tokens` 或 Kubernetes 的 `/api/v1/namespaces` 确认基础连通性，然后对照表 35-2 与表 35-4 的路径检查平台发出的请求，最后检查响应体字段是否符合代码读取的路径——大多数“页面报错但外部服务正常”的问题，都出在字段路径与版本差异上（例如不同 Nova 微版本下 `OS-EXT-SRV-ATTR:host` 是否存在）。

## 本章小结

本章剖析了 CloudOps 后端与四类外部系统交互的全部客户端代码。它们共享 `util.http_json` 与 `HttpError`：请求统一走 `urllib.request`，成功返回解析后的 JSON 或文本，失败以 `HttpError(status, body, url)` 冒泡，`status=0` 表示连接失败，`allow_404` 让 Kubernetes 的“不存在”以 `None` 表达；超时从 5 秒到 60 秒按操作轻重分级，见表 35-1。OpenStack 侧，`OSClient` 以 `settings` 的 `openstack` 分组为凭据，用 Keystone v3 密码认证在 `X-Subject-Token` 响应头中取令牌，按项目缓存 3600 秒并提前 60 秒过期，用凭据指纹与 `flush()` 保证配置变更即时生效；`_call` 统一处理 Nova 追加 `project_id` 与 Neutron 追加 `/v2.0`，`servers()` 把原始响应富化为带项目名、规格、IP 列表的展示结构，`vnc_console` 在 400/409 时回退新接口，`quotas` 合并 Neutron 与 Nova 两侧并各自容错；代码中没有 Placement 封装。Kubernetes 侧，`K8sClient` 按“API Server+Token → 集群内 ServiceAccount → kubeconfig”的优先级选择接入方式，`_req` 统一处理 Bearer 头、20 秒超时、`application/strategic-merge-patch+json` 与错误消息提取；节点、Pod、Deployment、Service、事件等只读方法输出裁剪字段，`apply_deployment` 以“存在则补丁、不存在则创建”避免 selector 冲突，`deployment_status` 用四个条件判定滚动完成；`k8s_ext` 用 `KIND_MAP` 覆盖 22 种资源，`resource_path` 生成核心组与 API 组路径，`apply_object` 采用 GET 后 POST/PUT，`rollout_undo` 通过回写历史镜像实现回退，`rollout_history_all` 对 StatefulSet 返回单条伪历史。Prometheus/Alertmanager 侧，`query_range` 清洗 `NaN`/`Inf` 并转为毫秒时间戳，静默的 matcher 在对象与可读字符串之间双向转换，创建静默使用 UTC 时间；Agent 侧使用 `X-Agent-Token` 头，`resolve_target` 支持多主机独立地址与令牌，读 20 秒、写 60 秒。最后给出的六条改进建议——Kubernetes 配置热更新与临时文件清理、只读重试、收窄 TLS 例外、超时可配置、补齐 Placement 与注释一致性、契约测试——覆盖了当前实现中最值得关注的短板。

## 思考与实践

1. **令牌缓存行为验证**。配置好 OpenStack 后访问一次虚拟机页面，观察后端日志中 Keystone 认证的次数；随后在“平台设置”中修改 `os_password` 并保存，再访问一次页面，验证是否重新发起了认证（提示：`flush()` 与凭据指纹 `ck` 两条路径都会导致重新认证）。思考：如果把 `expires` 改为直接解析 Keystone 返回的 `token.expires_at`，会带来什么好处与新的时区问题？
2. **VNC 回退逻辑实验**。在支持与不支持 `os-getVNCConsole` 的两套 Nova 版本上分别调用 `vnc_console`，对照返回字段 `url`/`type`/`protocol`；然后修改代码模拟第一种调用返回 401 或 404，验证它是否会错误地回退到 `remote-consoles`，并解释为什么只对 400/409 回退。
3. **Kubernetes 三模式切换**。分别以“集群内 Pod（不配置任何 `k8s_*` 设置）”“填写 `k8s_api_server` + `k8s_token`”“使用 `KUBECONFIG` 环境变量”三种方式启动后端，访问 `/api/k8s/nodes` 确认都能返回节点列表；记录每种方式下修改配置后是否需要重启后端才能生效，并据此解释 `get_k8s()` 单例的影响。
4. **KIND_MAP 与 apply_object 演练**。准备一个包含 `ConfigMap`、`Service`、`Deployment`、`PersistentVolumeClaim` 的多文档 YAML，写一段脚本解析后逐个调用 `resource_path` 与 `apply_object`，验证首次创建与再次应用（修改其中一个字段）时的行为。然后手工用 `kubectl edit` 修改该 Deployment 的资源限制，再执行一次 `apply_object`，观察手工修改是否被覆盖，并说明它与 `kubectl apply`（Server-Side Apply）的差异。
5. **静默与历史回退实验**。通过 `am_create_silence` 创建一个 5 分钟的静默（matcher 同时包含正则与非正则条件），用 `am_silences` 与 `am_alerts` 验证格式化结果与告警被静默的状态；随后对某 Deployment 连续两次修改镜像并用 `deployment_revisions` 与 `rollout_undo` 回退到第一版，检查是否产生了新的修订号、环境变量是否被保留。
6. **客户端契约测试编写**。用 `unittest.mock.patch` 替换 `util.http_json` 与 `K8sClient._req`，为 `resource_path`（覆盖命名空间级与集群级、缺少 ns 的报错）、`parse_cpu`/`parse_mem`、`query_range` 的 `NaN` 过滤、`am_silences` 的四种运算符、`servers()` 在缺少字段时的容错编写断言，并运行通过。思考：如果 OpenStack 升级后把 `OS-EXT-SRV-ATTR:host` 改名为 `spec.nodeName`，这些测试能否提前发现？
