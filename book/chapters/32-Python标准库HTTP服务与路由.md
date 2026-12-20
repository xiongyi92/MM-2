# 第 32 章 Python 标准库 HTTP 服务与路由

> 所属篇章：第五篇 CloudOps 后端架构（第 32–40 章）

## 本章导读

从本章开始进入 CloudOps 云管平台的后端架构。整个平台后端仅由 Python 3.12 标准库构成，没有 Flask、FastAPI、Tornado 等任何 Web 框架，也没有 SQLAlchemy、requests 等常用库；除 MariaDB 存储后端可选地使用一份纯 Python 的 `pymysql` 外，其余能力全部来自标准库。这一取向带来两个直接后果：一方面，后端可被完整地放进 `python:3.12-slim` 镜像、通过 hostPath 挂载运行，在离线环境中无需联网安装依赖即可部署；另一方面，路由分发、请求解析、参数校验、统一响应、错误处理、鉴权拦截、静态文件托管这些通常由框架提供的“基础设施代码”，都必须由平台自行实现并保证正确。本章的任务就是把 `server.py` 中这部分基础设施逐层拆开，讲清它如何用约两千五百行代码支撑起 206 个 REST 端点，以及这种“手写框架”的工程边界在哪里。

本章的学习目标如下：

1. 理解选择标准库 `ThreadingHTTPServer` 的工程理由与代价，能描述进程启动顺序与后台采样线程的关系。
2. 掌握 `@route(method, pattern)` 装饰器如何把正则编译进全局路由表，以及分发时“先方法、后正则、命名分组转关键字参数”的匹配规则。
3. 掌握请求解析的完整路径：`urlparse` 拆分路径与查询串、`parse_qs` 生成列表字典、按 `Content-Length` 读取请求体、JSON 解析失败静默降级为空对象，以及部署包上传的二进制特例。
4. 掌握统一响应契约 `{code, data, msg}` 在不同场景下的 HTTP 状态码选择，以及 `__file__`、`__bytes__` 两条“下载指令”旁路。
5. 掌握 `ApiError`、`HttpError`、`ValueError` 与兜底 `Exception` 四层错误处理，以及 `_agent_error`、`_os_error` 如何把上游服务的晦涩错误翻译成可读提示。
6. 掌握鉴权中间件与 RBAC 拦截点的执行顺序、静态资源托管的路径穿越防护，并能从超时矩阵、请求体上限、传输加密、限流等角度评估安全边界。

本章关键词：ThreadingHTTPServer、正则路由、统一响应、ApiError、HttpError、静态资源托管、鉴权中间件、并发模型、超时、安全边界。

下图给出了 CloudOps 后端的整体分层：本章关注其中最上方的“HTTP 入口层”与横切的“统一响应 / ApiError”部分，业务服务层与存储层分别在第 34、35 章及后续章节展开。

![图 32-1 CloudOps 后端分层架构](../figures/fig-07-01-cloudops-architecture.svg)

图 32-1 CloudOps 后端分层架构（HTTP 入口层、横切能力、业务服务层、外部客户端与双后端存储的依赖关系）

## 32.1 设计取向：零依赖服务端与框架责任的再分配

在常规 Web 工程中，一个 REST 服务通常由框架负责路由、JSON 编解码、异常映射、请求上下文、静态资源与中间件链。CloudOps 主动放弃了这些“免费能力”，原因可以归纳为三点。

第一是**部署确定性**。平台的目标运行环境是 Kubernetes 集群内部，镜像为 `docker.io/library/python:3.12-slim`，启动命令为 `python3 /app/backend/server.py`，工作目录 `/app/backend`，应用代码经 hostPath 从宿主机 `/opt/cloudops/app` 挂载。整个部署不执行 `pip install`，也不依赖 PyPI 可达。在隔离实验环境中，这一点至关重要：一旦网络受限，任何需要安装依赖的方案都会在部署阶段失败。唯一的第三方依赖 `pymysql` 也只在选择 MariaDB 后端时才需要，且部署脚本会预先在宿主机尝试下载其纯 Python wheel 并解压到 `/opt/cloudops/app/pylibs`，由 `server.py` 开头把 `/app/pylibs` 与相对路径 `pylibs` 插入 `sys.path`。由于 `pymysql` 是纯 Python 实现（`py3-none-any`），它不绑定 Python 小版本或 CPU 架构，这也是平台选择它而非 `mysqlclient` 的原因。

第二是**代码可移植与可审计**。平台本身是一个“云管平台”教学与实验项目，运维人员需要能读懂每一处行为。使用标准库意味着不存在“框架魔法”：请求怎么进来、路由怎么匹配、异常怎么变成响应，全部在 `server.py` 里以过程式代码呈现。对读者而言，这恰好构成了一份可逐行分析的 HTTP 服务实现样本。

第三是**代价可控**。手写框架的代价集中在四个方面：并发模型的选择、路由匹配性能、请求体解析与校验、错误语义一致性。前两者在本平台的规模下风险很小：`ThreadingHTTPServer` 为每个连接起一个线程，而平台的负载是典型的管理面负载（几十个并发请求、每个请求以等待上游为主），线程模型足够；路由数 206 条、每条一个 `re.match`，线性扫描的开销在微秒级。真正需要工程投入的是后两者：请求体被解析为“任意字典”后，字段校验全靠各处理函数自行完成；错误语义则被收敛为两层异常加一套约定的响应结构。

需要明确的是，平台并未实现框架常见的若干能力：没有中间件洋葱模型（鉴权、权限、审计都写在同一个 `_handle` 方法里），没有请求级依赖注入（`ctx` 字典显式传递），没有自动生成的 OpenAPI 文档（接口清单以 `@route` 声明为准），也没有统一的字段校验器（各 handler 用 `str(b.get(...))`、正则、范围判断手写校验）。这些缺失在第 32.9 节作为安全与工程边界统一评估。

## 32.2 启动流程与 ThreadingHTTPServer 并发模型

`server.py` 的入口 `main()` 只有十几行，但顺序经过精心安排：

```python
def main():
    store.query("SELECT 1")
    iam.init()
    settings.invalidate()
    try:
        # 启动时：按 settings 中的告警规则写一次规则文件（保持与 Prometheus 同步）
        if settings.is_set("alert_rules"):
            settings.write_rules_file(settings.alert_rules())
    except Exception as e:
        log("write rules on startup: %s" % str(e)[:200])
    log("storage backend=%s prom_rules_dir=%s" % (store.backend(), settings.rule_files_dir()))
    sampler.start()
    srv = ThreadingHTTPServer(("0.0.0.0", config.LISTEN_PORT), Handler)
    log("CloudOps platform listening on 0.0.0.0:%d" % config.LISTEN_PORT)
    srv.serve_forever()
```

这段代码包含六步语义。其一，`store.query("SELECT 1")` 不是真的为了查数，而是触发 `store._ensure_init()` 的一次性初始化：建立 SQLite 连接并执行 WAL 等 PRAGMA、执行 `SCHEMA` 与 `LOCAL_SCHEMA` 建表脚本、补齐 `MIGRATIONS` 新增列、清理采样表脏数据、根据 `settings.db_backend` 或环境变量 `DATA_BACKEND` 决定业务后端。这一步之所以放在最前面，是为了让后续任何模块的首次数据库访问都落在已初始化的库上。其二，`iam.init()` 以幂等方式补齐四个内置角色与默认平台管理员账号，并把内置角色权限刷新到当前版本定义。其三，`settings.invalidate()` 清空配置缓存，确保 `settings` 表的最新值在后续读取时生效。其四，若用户自定义过告警规则，启动时把 `settings.alert_rules()` 重新渲染写入 `cloudops-rules.yml`，让 Prometheus 的规则文件与平台数据库保持一致——这是一个“文件型外部契约”，必须在启动阶段完成同步，避免平台与 Prometheus 规则漂移。其五，`sampler.start()` 启动守护采样线程（第 31 章已详述）。其六，绑定 `0.0.0.0` 的 `LISTEN_PORT`（默认 8080，由 `config.py` 读取环境变量）并进入 `serve_forever()`。

`ThreadingHTTPServer` 是标准库 `http.server` 中“多线程版 HTTPServer”，其继承关系可理解为 `ThreadingHTTPServer → ThreadingMixIn + HTTPServer → TCPServer`。`ThreadingMixIn.process_request` 为每个到达的连接创建一个新线程执行 `process_request_thread`，默认 `daemon_threads = True`，因此这些工作线程不会阻止进程退出。结合 `BaseHTTPRequestHandler` 的默认行为，每个连接由工作线程读取请求行与头部、根据请求方法分派到 `do_GET`/`do_POST`/`do_PUT`/`do_DELETE`，由 `Handler._handle(method)` 完成全部业务处理，随后默认关闭连接（HTTP/1.0 语义，未设置 `protocol_version = "HTTP/1.1"`）。

这一并发模型的性质可以从三个角度分析。

**吞吐与阻塞**。每个请求占用一个线程，线程在等待上游 HTTP 响应（OpenStack、Kubernetes、Prometheus、主机 Agent）时处于阻塞状态。由于平台绝大多数接口都是“同步代理 + 少量数据库读写”，GIL 并不构成瓶颈：瓶颈在外部服务响应时间，而阻塞期间线程会让出 GIL。以 31 章的 `logcenter.query(source=all)` 为例，一次查询可能触发二十多个串行上游请求，若每个 100 毫秒，则单次请求耗时两三秒，但仍只占用一个线程。真正会引发问题的是“长轮询或大量并发慢请求”：ThreadingHTTPServer 没有线程池上限，也没有请求队列，线程数随并发连接数线性增长；每个 Python 线程默认预留较大的栈空间，数百并发已属危险。因此平台的使用场景被限定为“管理面、低并发”，这一点在容量规划（第 49 章）中应作为前提写明。

**共享状态与线程安全**。多线程模型把线程安全责任推给了各模块，平台的处理方式有三种：其一，`store.py` 使用 `threading.local()` 为每个线程保存独立的 SQLite 连接（`_local.sqlite_conn`）与 MariaDB 连接（`_local.mysql_conn`），并用 `check_same_thread=False` 与 `busy_timeout=15000` 容忍 SQLite 的并发写；其二，`settings.py` 用全局 `threading.RLock()` 保护进程内缓存字典 `_cache`，`os_client` 用 `self._lock` 保护令牌缓存 `_cache`；其三，`k8s_client.get_k8s()`、`store._ensure_init()` 采用“双检锁”或无锁的懒加载单例。需要留意的是，懒加载单例在极端并发下可能被构造两次（`get_k8s()` 先检查 `k8s_client is None` 再赋值，中间没有锁），不过 `K8sClient.__init__` 只读取配置，重复构造不会造成实质错误；这是一个可接受但不严谨的细节。

**进程级单实例假设**。平台把若干状态放在进程内存中：采样线程的告警通知基线 `_notified_fps`、`settings` 的 30 秒 TTL 缓存、`os_client` 的令牌缓存、`k8s_client` 单例。Kubernetes 清单中 Deployment 的 `replicas: 1` 且 `strategy.type: Recreate`，正是为了配合这一假设：若横向扩展到多个副本，每个副本都会启动自己的采样线程（造成重复采样与重复通知），缓存也会互相不一致。因此平台的高可用路径不是“多副本”，而是“快速重建 + 数据落在 hostPath 与外部 MariaDB”。

与 Kubernetes 的集成体现在探针上：`readinessProbe` 以 `GET /api/health` 探测，`initialDelaySeconds: 3`、`periodSeconds: 10`；`livenessProbe` 同一路径，`initialDelaySeconds: 15`、`periodSeconds: 30`。`/api/health` 是白名单路径、无需鉴权，直接返回 `{"status": "ok", "time": ...}`，因此它只证明“HTTP 线程池能响应”，不证明“存储可用”或“采样线程存活”。若需要更强的健康语义，可在其中加入 `store.status()` 摘要与采样心跳，这属于第 31 章提到的扩展建议。

## 32.3 @route 正则路由：注册、匹配与参数抽取

路由机制的全部实现只有七行，却支撑了 206 个端点：

```python
ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco
```

模块导入时，每个被装饰的函数都会把三元组 `(方法, 编译后的正则, 函数对象)` 追加到全局列表 `ROUTES`。注意正则在注册时就被 `"^" + pattern + "$"` 包裹并 `re.compile`，因此模式必须写“路径中段”的匹配式，不需要自带锚点；同时这意味着路由是**完整匹配**而非前缀匹配，`/api/k8s/pods` 不会匹配 `/api/k8s/pods/foo`，需要后者就必须单独声明模式。

分发发生在 `_handle()` 的尾部：

```python
for m, rx, fn in ROUTES:
    if m != method:
        continue
    mt = rx.match(path)
    if mt:
        data = fn(ctx, **mt.groupdict())
        ...
        return self._send_json(200, {"code": 0, "data": data})
```

匹配规则可以精确表述为：先按 HTTP 方法过滤，再按注册顺序逐个尝试正则，第一个完整匹配者胜出；命名分组 `(?P<name>...)` 通过 `mt.groupdict()` 收集为字典，并以关键字参数形式传给处理函数，处理函数的签名因此写作 `def handler(ctx, name)`，与分组名一一对应。由于是线性扫描且“先注册先匹配”，路由的书写顺序就具有语义：越宽泛的模式越应该靠后。

平台在模式设计上有几类典型写法，表 32-1 给出归纳。

表 32-1 路由模式写法与参数抽取示例

| 写法 | 示例模式 | 匹配路径 | 处理函数接收 |
|---|---|---|---|
| 静态路径 | `/api/k8s/nodes` | `/api/k8s/nodes` | 仅 `ctx` |
| 单段通配 | `/api/bundles/(?P<name>[^/]+)` | `/api/bundles/app.zip` | `name="app.zip"`（随后自行 `unquote`） |
| 数字约束 | `/api/pipelines/(?P<pid>\d+)` | `/api/pipelines/12` | `pid="12"`，函数内 `int(pid)` |
| 多段命名 | `/api/k8s/deployments/(?P<ns>[^/]+)/(?P<name>[^/]+)/scale` | `/api/k8s/deployments/default/web/scale` | `ns="default", name="web"` |
| 枚举式通配 | `/api/k8s/workloads/(?P<kind>[^/]+)/(?P<ns>[^/]+)/(?P<name>[^/]+)/rollout-undo` | `/api/k8s/workloads/Deployment/default/web/rollout-undo` | `kind` 在函数内再做白名单校验 |
| 受限段 | `/api/config/templates/(?P<tpl>[a-z-]+)/apply` | `/api/config/templates/openstack-aio/apply` | `tpl="openstack-aio"` |

有两个设计细节值得强调。第一，**数字约束与类型转换分离**：`\d+` 只保证路由能匹配，处理函数仍需 `int(pid)`；若路径传入超长数字串（例如 30 位），`int` 转换不会失败，但随后 SQL 绑定参数可能超出 SQLite 整数范围而抛异常，最终由兜底异常处理返回“服务器内部错误”。这种“路由层不做业务校验”的分层是清晰的，但要求调用方对边界有自觉。第二，**路径保持原样，不做统一解码**：`_handle()` 中 `path = parsed.path`，注释明确写着“保留 %2F 等编码，由各 handler 自行 unquote 参数”。这样做的原因在于，部署包名称可能包含中文或特殊字符，客户端会以 `%XX` 形式编码；如果在路由前统一 `unquote`，`%2F` 会被解成 `/` 从而改变路径段数、破坏匹配。因此 `api_bundle_detail(ctx, name)` 等函数在函数体内调用 `urllib.parse.unquote(name)`，而模式 `[^/]+` 匹配的是编码后的字符串。这一约定也带来一个反例：若某个名称编码后本身包含 `%2F`，`[^/]+` 仍能匹配（因为 `%2F` 是三个普通字符），解码后得到带斜杠的名称，交由 `bundles` 模块的路径安全检查处理。

路由与模块划分之间是“薄控制器、厚服务”的关系。`server.py` 中的处理函数通常只有三到十行：取 `ctx["body"]` 或 `ctx["query"]`、做少量必填与范围校验、调用业务模块、写一条审计、返回结果。以服务订阅的绑定为例：

```python
@route("POST", "/api/services/instances/(?P<iid>\d+)/bind")
def api_services_bind(ctx, iid):
    return services.bind_project(int(iid), ctx["body"].get("project", ""), ctx["body"].get("alias", ""), ctx["user"])
```

业务规则（项目是否存在、别名是否冲突、写绑定表）全部在 `services.py`；`server.py` 只承担协议层职责。正因如此，同一个模式可以被多个方法共用，例如 `/api/k8s/deployments/{ns}/{name}` 既有 `POST .../scale|restart|image|rollback` 扩展后的独立路由，也有 `DELETE /api/k8s/deployments/(?P<ns>...)/(?P<name>...)` 直接删除；方法不同，路由项不同，`ROUTES` 中以方法优先过滤保证了它们互不干扰。

## 32.4 请求解析：路径、查询串、请求体与上传特例

`_handle(method)` 是所有 HTTP 方法的唯一入口，`do_GET`/`do_POST`/`do_PUT`/`do_DELETE` 四个方法各自只有一行，转调 `self._handle("GET")` 等。请求进入 `_handle` 后的第一件事是拆分 URL：

```python
parsed = urllib.parse.urlparse(self.path)
path = parsed.path  # 保留 %2F 等编码，由各 handler 自行 unquote 参数
query = urllib.parse.parse_qs(parsed.query)
if not path.startswith("/api/"):
    return self._static(path)
```

`urlparse` 把请求目标拆为 scheme、netloc、path、params、query、fragment；对源服务器请求，`self.path` 通常只有路径与查询串。`parse_qs` 返回“键 → 列表”的字典，例如 `?project=admin&source=all` 得到 `{"project": ["admin"], "source": ["all"]}`，且默认 `keep_blank_values=False`——这意味着 `?keyword=` 这样的空值参数会被整个丢弃。这一点与 `ctx["query"].get(k, [d])[0]` 的取值方式配合得很好：键缺失和键为空都得到默认值。查询串不做任何解码以外的处理，`+` 与 `%20` 由 `parse_qs` 统一还原为空格。

判断 `path` 不以 `/api/` 开头时，请求被直接交给 `_static(path)`，不再读取请求体、不做认证。这形成了两个互不重叠的命名空间：`/api/` 之下是 JSON API，之外是前端构建产物。需要说明的是，这个判断只看前缀，因此形如 `/api/` 的路径（仅前缀、无具体端点）会进入 API 分支并在路由表落空后返回 404 JSON；而形如 `/api/../etc/passwd` 的路径在 `urlparse` 之后仍以 `/api/` 开头，会进入 API 分支，在路由表里找不到任何匹配，同样返回 404，而不会落到静态文件处理——这从侧面提升了路径穿越的安全性（32.8 节仍会分析静态分支自身的防护）。

接下来是请求体读取。代码先取 `Content-Length` 头并转为整数，缺省为 0；只有在长度大于 0 时才读取。这里分为两种情况：

```python
is_upload = (method == "POST" and path == "/api/bundles/upload")
length = int(self.headers.get("Content-Length", "0") or 0)
if length > 0:
    if is_upload:
        if length > bundles.MAX_BUNDLE_BYTES:
            return self._send_json(413, {"code": 413, "msg": "部署包过大（最大 %d MB）" % (bundles.MAX_BUNDLE_BYTES // (1024 * 1024))})
        raw_body = self.rfile.read(length)
    else:
        raw = self.rfile.read(min(length, 4 * 1024 * 1024))
        try:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
```

部署包上传是一个**协议特例**：它的请求体是文件原始字节，不是 JSON，文件名通过查询串 `?name=xxx` 传入，因此该路径跳过 JSON 解析，把原始字节存入 `ctx["raw"]` 交给 `bundles.save_bundle(name, raw)`；同时它是唯一在“读取前”检查体积上限的接口，超过 `MAX_BUNDLE_BYTES` 直接返回 HTTP 413 与 `{"code": 413, "msg": ...}`。其余所有接口则把请求体视为 JSON，最多读取 4 MB；若声明长度超过 4 MB，超出部分不会被读取（连接随后关闭），若 JSON 解析失败或解析结果不是对象，`body` 静默退化为空字典 `{}`。这种“解析失败即空对象”的策略让处理函数只需写 `b.get("x", default)`，不必判空；代价是客户端传了格式错误的 JSON 时，错误信息表现为“缺少必填字段”而不是“JSON 格式错误”，排障时需意识到这一点。

`ctx` 是贯穿整个处理链的请求上下文，其字段在认证之后组装：

```python
ctx = {"user": user, "token": token, "body": body, "query": query, "raw": raw_body,
       "headers": self.headers, "client": self.client_address[0] if self.client_address else ""}
```

表 32-2 给出各字段的来源与典型用法。可以看到，`ctx` 是一个普通的字典，没有请求对象封装，也没有依赖注入；这降低了理解成本，但也意味着处理函数必须显式从 `ctx` 中取用，`ctx["user"]` 在被调用模块中是通过参数传入（如 `services.bind_project(..., ctx["user"])`）而不是隐式获取的——审计留痕所需的操作者因此总能在调用点被看见。

表 32-2 `ctx` 请求上下文字段

| 字段 | 类型 | 来源 | 典型用途 |
|---|---|---|---|
| `user` | str / None | `store.check_session(token)` 的结果 | 审计留痕、权限校验、告警静默的 `createdBy` |
| `token` | str | `Authorization: Bearer <token>` 去掉前缀 | `/api/logout` 删除会话 |
| `body` | dict | JSON 请求体，失败时为 `{}` | POST/PUT 的业务参数 |
| `query` | dict[str, list] | `parse_qs` 结果 | GET 的筛选与分页参数，统一用 `[0]` 取首值 |
| `raw` | bytes | 仅部署包上传时填充 | `bundles.save_bundle` |
| `headers` | `HTTPMessage` | 原始请求头 | 少数需要读取自定义头的处理 |
| `client` | str | `self.client_address[0]` | 预留用于来源记录，当前未写入审计 |

参数校验的“手写模式”在各处理函数中反复出现，典型形式是先取字段、再判必填、再用正则约束格式、最后用数值范围约束。例如创建虚拟机的 `iaas_create_server` 要求 `name`、`image_id`、`flavor_id`、`network_id` 均非空，并用 `^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]*$` 与长度 63 限制名称；扩展副本数的 `k8s_sts_scale` 要求 `int(ctx["body"].get("replicas"))` 不得抛异常，且范围在 0～20；创建静默的 `alert_create_silence` 要求 `alertname` 非空，`duration` 通过 `int(...)` 转换。这些校验失败统一 `raise ApiError("中文提示")`，由统一错误处理转成 `{"code": 1, "msg": ...}`。阅读代码时可以观察到一种稳定的写作习惯：**凡是用户可修正的问题，都抛 `ApiError` 并给中文可读提示；凡是程序性问题，让异常自然冒泡到兜底处理。**

## 32.5 统一响应契约 `{code, data, msg}`

平台对外的 JSON 响应遵循三条规则：

- 成功：HTTP 200，`{"code": 0, "data": <任意 JSON 值>}`，其中 `data` 可以是对象、数组、布尔、字符串或 `null`。
- 业务失败：绝大多数场景下 HTTP 200，`{"code": 1, "msg": "<中文提示>"}`。
- 协议级失败：仅在少数场景返回非 200 状态码，包括未登录/会话过期（401）、接口不存在（404）、部署包过大（413）、静态文件不存在或越界（404/403）。

`_send_json(code, payload)` 负责把 payload 序列化并以 `application/json; charset=utf-8` 写出，附带 `Content-Length` 与 `Cache-Control: no-store`。其响应头不包含 CORS 相关字段，也不包含 `Set-Cookie`——会话完全靠前端在请求头里携带 `Authorization: Bearer`，属于无状态风格的令牌认证。`no-store` 确保浏览器和任何中间缓存都不会缓存 API 响应，这对包含凭据、告警与日志的接口是必要的。

表 32-3 汇总了不同场景下的响应形态，可以当作排查前端提示来源的对照表。

表 32-3 响应形态与触发场景

| 场景 | HTTP 状态 | 响应体 | 触发位置 |
|---|---|---|---|
| 正常返回 | 200 | `{"code":0,"data":...}` | `_handle` 匹配成功后的统一包装 |
| 业务校验失败 | 200 | `{"code":1,"msg":"名称、镜像、规格、网络均为必填项"}` | `ApiError(msg)`（默认 `http=200`） |
| 上游 OpenStack/K8s 错误 | 200 | `{"code":1,"msg":"上游服务错误: ..."}` 或翻译后的中文提示 | `HttpError` 分支或 `_os_error` |
| 权限不足 | 200 | `{"code":1,"msg":"权限不足：需要「app:manage」权限"}` | RBAC 拦截分支 |
| 未登录/会话过期 | 401 | `{"code":401,"msg":"未登录或登录已过期"}` | 认证分支 |
| 接口不存在 | 404 | `{"code":404,"msg":"接口不存在: POST /api/xxx"}` | 路由未命中 |
| 部署包超限 | 413 | `{"code":413,"msg":"部署包过大（最大 N MB）"}` | 上传体积检查 |

“业务失败仍返回 HTTP 200”是一个有争议的设计选择。它的优点是前端只需一套拦截逻辑：解析 JSON，判断 `code`，非 0 时弹出 `msg`，不必为 4xx/5xx 分别编写 `catch` 分支；对 `fetch` 而言也不会因为非 2xx 而进入拒绝路径。缺点是破坏了 HTTP 语义，网关、监控与日志系统无法仅凭状态码统计错误率；平台当前的折中是把 401/404/413 这三类“传输层或路由层错误”保留为真实状态码，把“业务层与上游层错误”压成 200 + code。另一个需要注意的后果是：如果上游（例如 OpenStack）返回 401，平台不会把它透传为 401，而是经 `_os_error` 翻译成“Keystone 认证失败：当前账号无权访问该项目，请选择其他项目”并附 `code: 1`、HTTP 200 返回——这避免了前端误以为“CloudOps 登录过期”而跳回登录页。

除了 JSON 包装，平台为文件下载设计了两条**旁路指令**。处理函数可以返回 `{"__file__": "/abs/path"}`，由分发层调用 `_send_download` 以 `application/octet-stream` 与 `Content-Disposition: attachment; filename="..."` 输出文件；也可以返回 `{"__bytes__": (content_type, raw_bytes, filename)}`，直接把内存中的字节以附件形式写出。审计 CSV 导出就是后者的典型：

```python
data = ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM 便于 Excel 打开
filename = "cloudops-audit-%s.csv" % _now_str().replace(" ", "_").replace(":", "-")
return {"__bytes__": ("text/csv; charset=utf-8", data, filename)}
```

这里使用 UTF-8 BOM 是为了让 Excel 正确识别中文表头；文件名中的空格与冒号被替换为下划线、短横线，避免在 `Content-Disposition` 头中出现非法字符。`_handle()` 在拿到处理函数返回值后会先检查这两个特殊键，再走 JSON 包装；`_send_json()` 内部也重复实现了同样的检查，因此即使某条路径直接调用 `_send_json` 传入这类字典也能正确输出。这种“双处检查”是历史演进的痕迹，功能上无害，但从代码整洁角度可以合并为一处。

对调用方而言，一个典型的成功请求与失败请求如下（以审计查询为例）：

```bash
# 成功：未带过滤参数且带 limit 时返回行数组
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://<cloudops-host>:30888/api/audit?limit=2"

# 带过滤参数时返回 {rows, limit, offset}
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://<cloudops-host>:30888/api/audit?action=登录平台&limit=50&offset=0"

# 业务失败示例（缺必填字段）
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":""}' "http://<cloudops-host>:30888/api/pipelines"
# => {"code":1,"msg":"..."}
```

可以看到，`/api/audit` 对“旧调用”保留了兼容分支：无过滤参数、带 `limit` 且不带 `offset` 时直接返回行数组；否则返回分页结构。这种“同一端点两种返回形状”的兼容策略在平台中不止一处，编写前端或脚本时必须按参数组合判断返回类型。

## 32.6 错误处理分层：ApiError、HttpError 与上游错误翻译

平台把错误分成四类，`_handle()` 的 `try` 块外层按“由具体到宽泛”的顺序捕获：

```python
except ApiError as e:
    return self._send_json(e.http, {"code": 1, "msg": e.msg})
except HttpError as e:
    return self._send_json(200, {"code": 1, "msg": "上游服务错误: %s" % str(e.body)[:300]})
except ValueError as e:
    return self._send_json(200, {"code": 1, "msg": str(e)[:400]})
except Exception as e:
    log("API error %s %s:\n%s" % (method, self.path, traceback.format_exc()[:1500]))
    return self._send_json(200, {"code": 1, "msg": "服务器内部错误: %s" % str(e)[:300]})
```

**`ApiError`** 定义在 `server.py`，携带 `msg` 与 `http`（默认 200）两个属性，代表“已经知道原因、可以直接告诉用户”的业务错误。绝大多数处理函数与部分业务模块通过 `raise ApiError(...)`（在 `server.py` 中）或 `raise ValueError(...)`（在 `audit_center`、`services` 等模块中，由处理函数捕获后转 `ApiError`）表达校验失败。注意 `ApiError` 可以携带非 200 的 HTTP 状态，但当前代码中几乎没有这样做——只有创建它的默认值 200 被使用，401/404/413 都是直接调用 `_send_json` 而非抛异常。

**`HttpError`** 定义在 `util.py`，是整个后端对外发送 HTTP 请求时的统一异常类型，属性为 `status`（HTTP 状态码，连接失败时为 0）、`body`（响应体文本或描述）、`url`。`http_json()` 在收到非 2xx 响应时读取错误体并抛出 `HttpError(e.code, err_body, url)`，在连接失败时抛出 `HttpError(0, "连接失败: ...", url)`。由于 `k8s_client`、`os_client`、`agent_client`、`prom_client` 全部把错误归口到这一类型，`_handle` 只需要一个 `except HttpError` 就能兜住所有上游失败。`ValueError` 则用于业务模块主动抛出的校验错误（如 `iam.create_user` 的“用户名已存在”），以及 `int()` 转换失败等 Python 内置错误；把它统一映射为 `code: 1` 可以避免用户输入导致的 500。最后的 `Exception` 兜底会以 `log()` 打印方法、路径与最多 1500 字符的堆栈，响应里只给 `服务器内部错误: <str(e)[:300]>`，兼顾排障与信息泄露控制。

仅有兜底还不够，平台还对两类高频上游做了**错误语义翻译**。`_agent_error(e, prefix)` 处理主机 Agent 的错误：Agent 的业务错误统一以 HTTP 400 + `{"code":1,"msg":"..."}` 返回，因此该函数尝试把 `e.body` 解析为 JSON 取出 `msg`，若状态码是 400 就直接作为 `ApiError` 的消息，否则包装为“主机 Agent 调用失败(状态码): 消息”。`_os_error(e, prefix)` 面向 OpenStack：它的错误体常常是多层嵌套 JSON（如 `{"error": {"message": "..."}}` 或 `{"itemNotFound": {"message": "..."}}`），该函数实现了一个递归 `find()` 深度优先搜索任意层级的 `message` 键，取到第一个非空值；随后按关键字做语义归类：

| 上游特征 | 翻译后的提示 |
|---|---|
| 状态 401，或消息含 `requires authentication` / `unauthorized` | Keystone 认证失败：当前账号无权访问该项目，请选择其他项目 |
| 消息含 `key_name` 或 `keypair` | SSH 密钥不存在，重新选择或留空 |
| 消息含 `no valid host` / `not enough hosts` / `no hosts available` | 计算节点资源不足（CPU / 内存 / 磁盘），请选择更小规格或释放资源后重试 |
| 消息含 `quota` 或 `exceeded` | 项目配额不足：原文 |
| 消息含 `network` 且含 `not found` | 所选网络不存在或不属于当前项目：原文 |

表 32-4 异常类型与处理策略对照

| 异常类型 | 来源 | 响应 HTTP | 响应 code | 是否记录日志 |
|---|---|---|---|---|
| `ApiError` | `server.py` 处理函数显式抛出 | `e.http`（默认 200） | 1 | 否 |
| `HttpError`（已被翻译） | `_agent_error`/`_os_error` 转成 `ApiError` | 200 | 1 | 否 |
| `HttpError`（未翻译） | `util.http_json` 直接冒泡 | 200 | 1，`上游服务错误: ...` | 否 |
| `ValueError` | 业务模块校验失败、类型转换失败 | 200 | 1 | 否 |
| `Exception` | 其他未预期错误 | 200 | 1，`服务器内部错误: ...` | 是，`API error` 堆栈 |

这种翻译层的价值在排障时体现得非常直接：用户看到“计算节点资源不足（CPU / 内存 / 磁盘）”而不是一段出自 Nova 的英文嵌套 JSON；运维在平台日志里则仍能看到原始错误体（通过 `_agent_error` 的包装或 31 章的统一日志），保持了“用户可读、运维可查”的双重目标。需要指出的是，翻译依赖关键字匹配，属于启发式规则：如果 OpenStack 版本变更了错误措辞（例如把 `No valid host was found` 改为其他表达），翻译将失效并退回到“原错误体截断 300 字符”的行为，这不会导致功能故障，只是提示变差。

## 32.7 鉴权中间件与拦截点

平台没有中间件框架，但 `_handle()` 中有一段固定顺序的“横切逻辑”，其效果等价于三层中间件：认证 → 授权 → 路由。顺序不可调换，因为授权需要知道当前用户，而路由处理需要 `user` 写审计。

认证段的代码如下：

```python
token = ""
auth = self.headers.get("Authorization", "")
if auth.startswith("Bearer "):
    token = auth[7:].strip()
user = None
if path not in ("/api/login", "/api/health", "/api/config/branding"):
    user = store.check_session(token)
    if not user:
        return self._send_json(401, {"code": 401, "msg": "未登录或登录已过期"})
```

可以读出四个要点。第一，**令牌提取只认 `Bearer ` 前缀**（注意 `"Bearer "` 末尾有一个空格，切片从第 7 个字符开始），其他形式（如 `Token xxx`、查询串 `?token=`）一律视为未提供。第二，**白名单采用精确路径匹配**，只有 `/api/login`、`/api/health`、`/api/config/branding` 三条路径免认证；品牌配置免认证是为了让登录页在未登录时就能读取平台名称、Logo、主题与副标题（`config_center.branding()` 只返回展示信息，不包含凭据）。第三，**会话校验即查库**：`store.check_session(token)` 执行 `SELECT user, expires FROM sessions WHERE token=?`，若 `expires < now_ts()` 则删除该行并返回 `None`，因此“过期即失效”是服务端强制的，而不是依赖前端定时器。第四，未通过认证直接返回 HTTP 401 与 `{"code": 401, "msg": "未登录或登录已过期"}`，这是平台少数几个使用真实 HTTP 状态码的场合。

授权段紧随其后：

```python
required = iam.required_permission(path, method)
if required and not iam.has_permission(user, required):
    return self._send_json(200, {"code": 1, "msg": "权限不足：需要「%s」权限" % required})
```

`iam.required_permission(path, method)` 对 GET 请求一律返回 `None`（读操作对所有已登录用户放行），对写请求按 `ROUTE_PERMS` 列表中的正则顺序匹配，命中则返回所需权限点；`iam.has_permission(user, perm)` 会先取该用户的权限集合（管理员 `is_admin=1` 直接得到 `{"*"}`，否则汇总其所有 `scope='platform'` 角色绑定的 `permissions` 数组），再判断 `*` 或目标权限是否在集合中。权限不足时返回 HTTP 200 与 `code: 1`，而不是 403，前端据此弹出“权限不足：需要「app:manage」权限”的提示。需要注意该拦截只覆盖“已定义权限点的写接口”，`ROUTE_PERMS` 未列出的写路径不会被拦截，这一权衡及其风险在第 33 章详细分析。

值得一提的是，白名单与权限表都只对“进入 API 分支”的请求生效：静态资源路径在认证之前就已返回，因此任何未登录用户都可以获取 `index.html` 与前端静态文件（这是 SPA 应用的正常需要）。而 `/api/config/branding` 既然免认证，其返回值就必须严格限于展示字段——当前 `branding()` 只返回 `name`、`subtitle`、`logo`、`footer`、`theme`、`sound` 六项，未泄露任何地址或凭据，符合这一约束。

## 32.8 静态资源托管与路径穿越防护

前端由 Vue 3 + Vite 构建，产物位于 `frontend/dist`（容器内由环境变量 `FRONTEND_DIR=/app/frontend/dist` 指定）。后端对非 `/api/` 路径提供三段逻辑：

```python
def _static(self, path):
    if path in ("/", "/index.html"):
        return self._send_file(os.path.join(config.FRONTEND_DIR, "index.html"))
    if path == "/favicon.ico":
        self.send_response(204)
        self.end_headers()
        return
    rel = path.lstrip("/")
    if rel.startswith("static/"):
        rel = rel[len("static/"):]
    full = os.path.normpath(os.path.join(config.FRONTEND_DIR, rel))
    if not full.startswith(os.path.normpath(config.FRONTEND_DIR)):
        return self.send_error(403)
    return self._send_file(full)
```

第一，根路径与 `/index.html` 映射到 `dist/index.html`，由后者加载带哈希的静态脚本；第二，`/favicon.ico` 直接返回 204 空响应，避免浏览器控制台出现 404 噪声（同时也省了一次文件查找）；第三，其余路径在剥离前导 `/` 之后，若以 `static/` 开头则去掉该前缀——这是为了兼容“构建产物资源前缀为 `/static/`”与“直接以根为前缀”两种部署形态。随后用 `os.path.normpath` 规范化 `os.path.join` 的结果，并用 `startswith` 与规范化的前端目录前缀比较，若越界则返回 403。

这一防护针对的是经典的路径穿越（Path Traversal）攻击：例如请求 `/../../etc/passwd` 或经过 URL 编码的 `/%2e%2e/%2e%2e/etc/passwd`。`urlparse` 不会自动解码路径中的 `%2e`，所以 `os.path.normpath` 看到的是字面量 `%2e%2e`，不会发生上跳；若客户端直接发送 `../`，`normpath` 会把它规约成前端目录之外的真实路径，`startswith` 检查随即失败并返回 403。这里的实现依赖一个前提：`FRONTEND_DIR` 的规范化路径本身不带结尾斜杠，因此 `startswith` 的字符串前缀比较是可靠的；若目录配置成 `/app/frontend/dist/`（带结尾斜杠），`normpath` 会去掉它，仍然安全。更严格的写法是使用 `os.path.commonpath([full, base]) == base` 或在比较时补一个 `os.sep`，可以避免“`/app/frontend/dist2` 被误判为在 `/app/frontend/dist` 之下”的边界情况；当前部署路径固定为 `dist`，不存在这一同名兄弟目录，因此未构成实际风险。

`_send_file(path)` 负责实际输出：文件不存在时 `send_error(404)`；存在时用 `mimetypes.guess_type` 推断内容类型，对 `text/*`、`application/javascript`、`application/json` 追加 `; charset=utf-8`，这一点对中文界面很关键，缺少 `charset` 会让浏览器按历史编码渲染导致乱码；响应头带 `Cache-Control: no-cache`，让浏览器每次协商缓存——由于 Vite 产物文件名带内容哈希，`no-cache` 并不影响加载速度，却保证了重新部署后 `index.html` 立即更新。

还需要说明一个常见问题：单页应用通常需要“history 模式回退”，即任何未知路径都返回 `index.html`。平台没有做这个回退，原因在于前端使用 **hash 路由**：`platform/frontend/src/router.js` 中调用的是 `createWebHashHistory()`，所有页面路径形如 `/#/monitor`，浏览器实际请求的路径始终是 `/`，因此不需要服务端回退规则。如果未来前端切换为 history 模式，就必须在 `_static` 中增加“文件不存在时回退 `index.html`”的分支，否则刷新任意子页面会得到 404。这不仅是一个实现细节，也体现了前后端契约的耦合：路由模式的选择直接决定后端静态托管的复杂度。

## 32.9 并发模型、超时矩阵、安全边界与路由组织

将前面的机制合在一起，一次 API 请求的完整生命周期可以表示为下面的流程。

```
客户端请求
   │
   ▼
ThreadingHTTPServer ── accept ──▶ 新线程执行 Handler.do_GET/POST/PUT/DELETE
   │
   ▼
_handle(method)
   ├─ urlparse → path / query（parse_qs）
   ├─ path 不以 /api/ 开头 ──▶ _static → _send_file / 403 / 404
   ├─ 读取 Content-Length
   │    ├─ /api/bundles/upload：检查 MAX_BUNDLE_BYTES → raw_body
   │    └─ 其他：读取 ≤4MB → json.loads → body（失败则 {}）
   ├─ Bearer 提取 → 白名单判断 → store.check_session ∩ 失败 → 401
   ├─ iam.required_permission(path, method) ∩ has_permission 失败 → 200 code=1
   ├─ 遍历 ROUTES：方法过滤 → 正则匹配 → fn(ctx, **groupdict)
   │    ├─ 返回 {"__file__"} → _send_download
   │    ├─ 返回 {"__bytes__"} → 附件字节输出
   │    └─ 其他 → _send_json(200, {code:0, data})
   ├─ 路由未命中 → _send_json(404, {code:404, msg})
   └─ 异常：ApiError → HttpError → ValueError → Exception(log+500msgs)
```

图 32-2 一次 API 请求在 `_handle()` 中的处理流程（ASCII 示意图）

**超时矩阵**。后端调用上游全部经由 `util.http_json(url, method, headers, body, timeout, verify, raw)`，其默认超时为 15 秒，各客户端在调用点按操作性质覆盖。表 32-5 汇总了主要的超时设置。

表 32-5 上游调用超时矩阵

| 调用方 | 目标 | 超时 | 说明 |
|---|---|---|---|
| `os_client` 认证 | Keystone `/auth/tokens` | 15s | 令牌缓存 3600s，到期前 60s 刷新 |
| `os_client._call` | Nova/Neutron/Glance | 20s（创建虚拟机 30s） | 查询类操作 20s |
| `os_client` / `server._rmq` | RabbitMQ 管理 API | 10s | 队列操作与概览 |
| `k8s_client._req` | K8s API Server | 20s | 列表/读取/写操作统一 20s |
| `logcenter._raw_log` | K8s Pod 日志 | 20s | 每 Pod 每容器一次 |
| `prom_client._prom` / `_am` | Prometheus / Alertmanager | 15s | query、query_range、告警、静默 |
| `agent_client.get` / `post` | 主机 Agent | 20s / 60s | 查询 20s，备份、重启等操作 60s |
| `logcenter._database_logs` | Agent `/mariadb/logs` | 30s | 读日志文件 |
| `sampler` 采样 | Agent / RabbitMQ | 默认 20s 与 8s | 采样线程串行执行，慢会导致周期漂移 |
| `util.http_json` 默认 | 任意 | 15s | 未显式覆盖时的兜底 |

超时的设置并非随意：它遵循“管理操作 > 查询操作 > 内部采样”的递减原则。备份、重启这类操作需要 60 秒；查询类 15～20 秒；采样线程里的 RabbitMQ 概览只给 8 秒，因为它是周期任务，宁可失败等下一轮也不要拖长周期。这里潜伏着一个值得注意的放大效应：`logcenter.query(source=all)` 的容器分支最多 20 个 Pod、每个 Pod 可能多容器，且 `_raw_log` 每次 20 秒——最坏情况是 20×N 次超时叠加，一次 HTTP 请求可能持续数分钟。实际上单 Pod 超时的概率较低，且 Pod 列表为实时获取，但这一结构性风险应通过“把日志读取改为并发”或“降低 Pod 上限”来消除，属于扩展建议。

**安全边界**。从攻击面角度审视这个 HTTP 服务，可以列出以下要点及现状：

1. **监听范围**：`ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT))` 监听所有网卡。在 Kubernetes 中这是 Pod 内可见的最小范围，外部只能通过 Service 的 NodePort 30888 访问；但 Pod 内其他容器共享网络命名空间时可直接访问 8080，这属于集群内信任假设。
2. **传输加密**：平台自身不提供 TLS，NodePort 暴露的是明文 HTTP。README 中的访问地址为 `http://<host>:30888`。在隔离实验环境中可接受，生产环境应在前面加 Ingress/反向代理做 TLS 终止，并关闭 NodePort 的直连；否则会话 Token 会以明文经过网络。
3. **会话令牌强度**：`secrets.token_hex(24)` 产生 24 字节（192 位）随机数，十六进制编码为 48 字符，存于 `sessions.token` 主键。Token 无刷新机制，24 小时后需重新登录，登出会删除对应行。因为没有绑定来源 IP 或 User-Agent，令牌一旦泄露即可在任何网络位置使用；这是无状态令牌的固有取舍。
4. **请求体上限**：普通 JSON 请求最多读取 4 MB（超出部分不读）；部署包上传按 `MAX_BUNDLE_BYTES` 限制并在超限时返回 413。但注意“只读 min(length, 4MB)”不会拒绝超长请求，只是忽略后续字节，服务端仍会在响应后关闭连接，不会造成内存膨胀。
5. **响应头**：未设置 `X-Content-Type-Options`、`X-Frame-Options`、`Content-Security-Policy` 等安全头。由于 API 返回 JSON 且前端所有 `v-html` 渲染都经 `esc()` 转义，当前风险主要在于点击劫持与 MIME 嗅探；建议在 `_send_json`/`_send_file` 中统一追加 `X-Content-Type-Options: nosniff` 与 `X-Frame-Options: DENY`（扩展建议）。
6. **无速率限制与无请求体签名校验**：登录接口 `/api/login` 没有失败次数限制或指数退避，也没有验证码，理论上可被在线爆破；这是最值得优先加固的点。建议在 `api_login` 中按 `username` + 客户端 IP 记录失败计数（可存于进程内字典或 `settings`），达到阈值后延时或锁定，并记录失败审计。
7. **日志中的敏感信息**：`Handler.log_message` 被重写为 `pass`，即关闭了标准库默认的逐请求访问日志，避免把查询串（可能含关键词、路径参数）刷到容器标准输出；同时 `log()` 输出的内容均来自代码中的固定格式与 `str(e)[:N]` 截断，不包含 Token 与密码。API 异常堆栈会记录到容器日志（`log("API error ...")`），其中可能包含堆栈片段，需确保容器日志的访问权限受控。
8. **请求方法**：只实现了 GET/POST/PUT/DELETE 四个 `do_*`。其他方法（如 PATCH、OPTIONS）会走 `BaseHTTPRequestHandler` 的默认 501 响应，这符合“平台不使用 PATCH 语义”的一致约定（Kubernetes 的 PATCH 由后端内部发起，不经平台 HTTP 层）。

**路由组织**。`server.py` 的约 2500 行按业务域顺序排列：模块导入与辅助函数 → 认证（`/api/health`、`/api/login`、`/api/logout`、`/api/me`）→ 总览 → I 层（`/api/iaas/*`）→ P 层（`/api/k8s/*`）→ S 层（`/api/saas/*`）→ 存储切换（`/api/system/db-*`）→ 部署包 → 工作负载扩展（StatefulSet 与通用 rollout）→ 监控与告警（`/api/monitor/*`、`/api/alerts/*`）→ 系统设置与配置中心（`/api/settings`、`/api/config/*`）→ 流水线与运行记录 → 审计 → 服务订阅 → 用户角色 → 工作空间与项目 → 统一日志中心 → 通知 → 应用视角 → 应用商店 → 物理主机 → 多集群 → DevOps → HTTP 分发。表 32-6 按前缀统计了路由分布，可以直观看出复杂度集中在哪些域。

表 32-6 路由分组与前缀分布（按 `@route` 声明统计）

| 前缀分组 | 代表路径 | 主要方法 | 说明 |
|---|---|---|---|
| `/api/health`、`/api/login`、`/api/logout`、`/api/me` | 认证与会话 | GET/POST | 会话生命周期 |
| `/api/iaas/*` | `/api/iaas/servers`、`/api/iaas/topology` | GET/POST | OpenStack 云主机、镜像、规格、网络、配额、控制台 |
| `/api/k8s/*` | `/api/k8s/deployments/{ns}/{name}/scale` | GET/POST/DELETE | 节点、Pod、工作负载、扩缩容、重启、回滚 |
| `/api/saas/*` | `/api/saas/database/query`、`/api/saas/rabbitmq/queues` | GET/POST/PUT/DELETE | 数据库只读查询、变量、日志、备份；中间件与 OVS |
| `/api/system/db-*` | `/api/system/db-status|db-test|db-switch` | GET/POST | 存储状态、连接测试、后端切换 |
| `/api/monitor/*`、`/api/alerts/*` | `/api/monitor/layers`、`/api/alerts/silences` | GET/POST/PUT/DELETE | 趋势、目标、规则、分层/外部监控、告警与静默 |
| `/api/settings`、`/api/config/*` | `/api/config/schema`、`/api/config/export` | GET/POST/PUT | 系统配置、配置中心、模板、导入导出 |
| `/api/pipelines/*`、`/api/bundles/*` | `/api/pipelines/{pid}/run` | GET/POST/PUT/DELETE | 流水线 CRUD/执行、部署包上传与渲染 |
| `/api/users`、`/api/roles`、`/api/workspaces/*`、`/api/projects/*` | 用户角色与多租户 | GET/POST/PUT/DELETE | RBAC 与工作空间/项目/成员/配额 |
| `/api/services/*`、`/api/appstore/*`、`/api/applications/*` | 服务订阅、应用商店、应用视角 | GET/POST/PUT/DELETE | 目录、实例、绑定、发现导入、Helm 仓库 |
| `/api/hosts/*`、`/api/clusters/*`、`/api/devops/*` | 主机、多集群、CI | GET/POST/PUT/DELETE | 纳管、连接测试、仓库与构建 |
| `/api/logs/*`、`/api/notifications/*`、`/api/audit/*` | 日志中心、通知、审计 | GET/POST/PUT/DELETE | 统一日志、渠道规则、审计检索与导出 |

这种“单文件集中声明 + 模块内业务实现”的组织方式有利有弊：优点是全部接口在一处可检索、鉴权与响应规则天然统一；缺点是文件较大（`server.py` 约 9.6 万字节），多人协作时容易产生合并冲突。若后续接口继续增长，可按前缀拆分为 `api_iaas.py`、`api_k8s.py` 等模块，仅把 `route` 装饰器与 `ROUTES` 抽成公共模块，各模块在导入时自行注册——由于 `ROUTES` 是模块级列表、注册发生在导入期，这种拆分在不改动分发逻辑的前提下即可完成，是低风险的演进路径。

## 本章小结

本章系统剖析了 CloudOps 后端基于 Python 3.12 标准库的 HTTP 服务实现。首先说明了“零第三方依赖”的取向及其代价：镜像不需要安装依赖、代码可逐行审计，但路由、解析、校验、响应、鉴权、静态托管都必须自研。随后沿请求生命周期逐层展开：`ThreadingHTTPServer` 为每个连接创建线程、`main()` 按“存储初始化 → 权限初始化 → 配置缓存失效 → 规则文件同步 → 启动采样线程 → 监听端口”的顺序启动；`@route(method, pattern)` 在导入期把 `(方法, 编译正则, 函数)` 追加进 `ROUTES`，分发时先按方法过滤再按注册顺序完整匹配，命名分组经 `groupdict` 转成关键字参数；路径参数保持 URL 编码由各 handler 自行 `unquote`，避免 `%2F` 破坏路径分段。

在请求解析上，`_handle` 用 `urlparse` 与 `parse_qs` 拆分请求行，请求体按 `Content-Length` 分为“部署包上传的原始字节（有 413 上限）”与“普通 JSON（最多 4 MB、解析失败静默为空对象）”两条路径，并组装包含 `user`、`token`、`body`、`query`、`raw`、`headers`、`client` 的 `ctx`。响应契约统一为成功 `{code:0, data}`、业务失败 `{code:1, msg}`（HTTP 200），仅未登录、路由不存在、上传超限分别使用 401、404、413；文件与字节两类下载通过 `{"__file__"}` 与 `{"__bytes__"}` 指令旁路 JSON 包装。错误处理分为 `ApiError`、`HttpError`、`ValueError` 与兜底 `Exception` 四层，并通过 `_agent_error` 与 `_os_error` 递归提取上游错误体的 `message`、按关键字翻译为中文提示。鉴权按“认证 → 授权 → 路由”顺序执行，白名单精确匹配三条路径，授权由 `iam.required_permission` 与 `has_permission` 完成。静态托管对路径做 `normpath` 与 `startswith` 防护，并用 `no-cache` 与 `charset=utf-8` 保证更新与中文显示；前端采用 hash 路由因此无需 SPA 回退。最后从并发模型、上游超时矩阵与八个安全边界要点评估了这套手写框架的工程定位，并给出安全头、登录限流、日志并发化与路由拆分等改进方向。

## 思考与实践

1. **机制分析题**：`ROUTES` 是模块级列表且按注册顺序匹配。请构造一个会被“顺序”影响的例子（提示：考虑 `/api/pipelines/(?P<pid>\d+)`、`/api/pipelines/meta`、`/api/pipelines/runs` 三条 GET 路由），说明为何当前实现不会误匹配，以及如果将来新增 `GET /api/pipelines/(?P<name>[^/]+)` 会带来什么后果、应放在什么位置。

2. **协议设计题**：平台把绝大多数业务错误映射为 HTTP 200 + `code: 1`，只保留 401/404/413 为真实状态码。请列举这一设计对前端拦截器、网关日志与监控告警统计的利弊；如果要在“不破坏现有前端 `code` 语义”的前提下恢复 HTTP 状态码，你会如何设计兼容方案？

3. **安全实践题**：对照 32.9 节列出的八个安全边界要点，选择三个在实验环境中可复现的问题（如登录无限尝试、缺少 `X-Content-Type-Options`、NodePort 明文传输），分别写出验证方法（curl 命令或脚本）与最小修复补丁（可用伪代码描述），并说明修复后对 `scripts/test_platform_api.py` 等既有测试的影响。

4. **代码改造题**：`logcenter.query(source=all)` 会串行读取最多 20 个 Pod 的日志，单次 `_raw_log` 超时 20 秒。请设计一个基于 `concurrent.futures.ThreadPoolExecutor` 的并发改造方案，要求：保持返回结果结构与排序不变、为整个容器分支设置总超时预算、失败 Pod 记日志但不影响其他 Pod，并给出关键代码片段。

5. **排障实践**：在实验环境中部署后，故意向平台发送一个格式错误的 JSON 请求体与一个超过 4 MB 的 JSON 请求体，观察返回的 `msg` 与耗时差异；再发送一个 `/api/../etc/passwd` 与 `/%2e%2e/etc/passwd` 请求，记录各自的状态码与响应体，并结合 `_handle` 与 `_static` 的代码解释结果。
