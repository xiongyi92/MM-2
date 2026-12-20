# 第 33 章 认证、会话与 RBAC 权限体系

> 所属篇章：第五篇 CloudOps 后端架构（第 32–40 章）

## 本章导读

第 32 章在 HTTP 处理链路中留下了两个“横切”的坑位：认证与授权。本章把它们填上，完整讨论 CloudOps 平台的身份体系。平台的用户体系并非简单的“用户名 + 口令 + 管理员标志”，而是分三层：最底层是 `users` 表承载的账号（含口令哈希、状态、是否管理员），中间层是 `roles` 表承载的角色（一组以 `resource:action` 形式表达的权限点，内置四个角色），最上层是 `role_bindings` 表承载的“用户—角色—作用域”绑定关系；此外还有 `project_members` 表用于项目级成员，服务于多租户空间。请求到达时，平台先用 `Authorization: Bearer` 中的会话令牌换取用户名，再用该用户的权限集合判断当前写操作是否被允许；所有成功与失败的访问都在审计日志中留下痕迹，密码类字段在返回前端前统一脱敏。

这套体系的设计目标可以概括为三条：**可解释**（任何一次拒绝都能说清缺少哪个权限点）、**可降级**（读操作放开、写操作按前缀收敛，避免因为权限配置不全导致平台不可用）、**可复用**（角色与权限点用数据库行 + JSON 数组表达，用户可以自定义角色而不改代码）。与此同时，它也带有明显的“实验环境取向”：会话令牌以明文入库、登录无失败限流、部分写接口未落入权限表、GET 接口不做权限区分。本章在讲清机制的同时，会把这些取舍逐条摆出来，并在最后一节给出演进建议。

本章学习目标如下：

1. 掌握 `POST /api/login` 的完整处理流程：认证 → 生成令牌 → 写入 `sessions` → 记录审计 → 返回令牌与脱敏后的用户档案。
2. 掌握会话的生命周期：`sessions` 表结构、`SESSION_TTL`（默认 24 小时）、`check_session` 的过期删除语义、`Bearer` 令牌解析与登出删除，以及过期会话的顺带清理。
3. 掌握密码存储方案：PBKDF2-HMAC-SHA256、每用户随机盐、120000 次迭代、`hmac.compare_digest` 恒定时间比较，以及用户创建/更新/删除的校验与保护规则。
4. 掌握角色与权限模型：四个内置角色、`*` 超级权限、11 个权限点的目录、自定义角色的增删改，以及内置角色在启动时被刷新权限的行为。
5. 掌握 `role_bindings` 的绑定语义、`is_admin` 快捷通道与 `project_members` 的区别与联系。
6. 掌握 `ROUTE_PERMS` 写操作前缀匹配表、`required_permission` 的“GET 放行、写操作按前缀收敛”策略，以及只读观察者（viewer）受限的实际范围与漏洞面。
7. 掌握敏感字段的脱敏位置与审计留痕的调用约定，并能够提出令牌存储、登录防爆破、默认拒绝、作用域化授权等安全改进方案。

本章关键词：认证、会话令牌、Bearer、PBKDF2、RBAC、角色绑定、权限点、ROUTE_PERMS、观察者、脱敏、审计。

## 33.1 认证与授权的总体模型

在安全工程中，“认证”（Authentication）回答“你是谁”，“授权”（Authorization）回答“你能做什么”。CloudOps 把两者分开实现：认证由 `iam.authenticate` 与会话模块承担，授权由 `iam.required_permission` 与 `iam.has_permission` 承担，二者唯一的交汇点是 `username`——一旦令牌被换成了用户名，后续所有权限判定都基于 `username` 查库计算，而不是基于令牌本身携带的声明。这种“服务端查库判定”的方式让权限变更可以立即生效（改角色后下一次请求即按新权限判断，无需等令牌过期），代价是每个写请求都要多几次数据库查询。

整个身份体系的数据结构包含四张表，表 33-1 给出它们的字段与职责。可以看到，`users` 与 `sessions` 属于“认证域”，`roles` 与 `role_bindings` 属于“授权域”，而 `project_members` 是并列的“项目域”成员关系，字段更简单（直接存 `role` 文本），并不参与平台级权限计算。

表 33-1 身份与权限相关表结构

| 表 | 关键字段 | 职责 | 备注 |
|---|---|---|---|
| `users` | `id`、`username`(唯一)、`display_name`、`email`、`password_hash`、`status`、`is_admin`、`created_at`、`updated_at` | 账号主体 | `status` 取 `active` 等值；`is_admin=1` 直接拥有全部权限 |
| `sessions` | `token`(主键)、`user`、`expires` | 会话令牌 | `expires` 为 epoch 秒；随业务后端切换而迁移 |
| `roles` | `id`、`name`(唯一)、`display_name`、`description`、`permissions`(JSON 数组)、`builtin`、`created_at` | 角色定义 | `builtin=1` 的角色不可删除，启动时由代码刷新 |
| `role_bindings` | `id`、`user_id`、`role_id`、`scope`、`scope_id`、`created_at` | 用户—角色绑定 | 当前仅使用 `scope='platform'`、`scope_id=0` |
| `project_members` | `project_id`、`user_id`、`role`、`created_at` | 项目成员 | 默认 `role='viewer'`，不参与 `ROUTE_PERMS` 判定 |

从判定角度看，一个写请求的授权结果由三件事共同决定：用户的 `is_admin` 标志、其平台级角色绑定的权限并集、以及请求路径是否命中 `ROUTE_PERMS` 中的某条规则。下面的 ASCII 图给出一次受保护请求的完整判定链。

```
客户端                          server._handle                        iam / store
  │ Bearer <token>                   │                                    │
  ├─────────────────────────────────▶│                                    │
  │                                  ├─ 白名单? 否 ──▶ check_session ────▶│ sessions
  │                                  │◀──── username / None ──────────────┤
  │◀── 401 {code:401,msg:未登录} ────┤ (None)                             │
  │                                  ├─ required_permission(path, method) │
  │                                  │      GET → None（放行）            │
  │                                  │      写 → 按 ROUTE_PERMS 正则匹配   │
  │                                  ├─ has_permission(user, perm) ──────▶│ users + role_bindings + roles
  │                                  │◀──── True / False ─────────────────┤
  │◀── 200 {code:1,msg:权限不足} ────┤ (False)                            │
  │                                  ├─ 路由分发 → handler(ctx) → 业务模块 │
  │◀── 200 {code:0,data} ────────────┤   └─ store.audit(user, action, …)  │ audit_logs
```

图 33-1 认证与授权判定链（ASCII 示意图）

## 33.2 登录流程与会话令牌

登录接口 `POST /api/login` 是平台对外暴露的第一个“可写”入口，也是唯一在未认证状态下接受 POST 的路径（`/api/login` 在 `_handle` 的白名单中）。其实现如下：

```python
@route("POST", "/api/login")
def api_login(ctx):
    b = ctx["body"]
    username = str(b.get("username", ""))
    password = str(b.get("password", ""))
    u = iam.authenticate(username, password)
    if not u:
        raise ApiError("用户名或密码错误")
    token = secrets.token_hex(24)
    store.create_session(token, u["username"])
    store.audit(u["username"], "登录平台", "platform", "登录成功")
    return {"token": token, "user": u["username"], "profile": u}
```

这段代码包含五个关键点。第一，**认证失败信息统一**：无论是用户不存在、账号被禁用还是口令错误，`iam.authenticate` 都返回 `None`，接口统一抛出“用户名或密码错误”。这种“不区分失败原因”的做法可以防止攻击者借错误提示枚举用户名，是安全实践中的常见做法；不过它也意味着合法用户无法从提示中得知“账号被禁用”，需要联系管理员。第二，**令牌由 `secrets.token_hex(24)` 生成**：`secrets` 使用操作系统的密码学安全随机源，24 字节熵（192 位）以十六进制表示即 48 个字符，作为 `sessions.token` 主键。第三，**会话写入数据库**：`store.create_session(token, u["username"])` 以 `expires = now_ts() + config.SESSION_TTL` 插入一行；默认 `SESSION_TTL = 24 * 3600`，即 24 小时。第四，**登录动作入审计**：`store.audit(username, "登录平台", "platform", "登录成功")`，使审计页可以按用户统计登录记录。第五，**返回值包含令牌与档案**：`token` 供前端保存，`user` 为用户名，`profile` 是 `iam._public_user()` 的结果，包含除 `password_hash` 外的所有用户字段以及 `roles` 数组（角色名字列表）。返回 `profile` 而非仅用户名的目的，是让前端登录后立即知道当前用户的显示名、是否管理员与所拥有的角色，从而渲染不同的菜单与按钮。

`iam.authenticate` 的实现同样是五步：

```python
def authenticate(username, password):
    u = store.query_one("SELECT * FROM users WHERE username=?", (username or "",))
    if not u:
        return None
    if u["status"] != "active":
        return None
    if not _verify_password(password, u["password_hash"]):
        return None
    return _public_user(u)
```

注意参数化查询的使用——`username` 被直接绑定为 SQL 参数，不存在拼接注入；同时 `username or ""` 保证 `None` 也能安全查询。`u["status"] != "active"` 的检查让管理员可以通过把用户状态改为非 `active` 来禁用账号，而无需删除用户（删除会丢失其角色绑定与审计关联）。

会话的另外两个接口是 `/api/logout` 与 `/api/me`。登出直接调用 `store.delete_session(ctx["token"])` 并返回 `True`；`/api/me` 则查询当前用户，返回 `user`、`display_name`、`is_admin` 与 `roles` 列表，供前端在页面刷新后恢复身份信息。值得留意的是，`/api/me` 使用的是 `ctx["user"]`（会话中的用户名）而不是用户提交的任何参数，且返回的 `roles` 通过 `role_bindings JOIN roles` 实时计算，不依赖登录时的快照。

前端使用方式可以用一段 curl 演示：

```bash
# 1) 登录，获取会话令牌
resp=$(curl -s -X POST -H "Content-Type: application/json" \
  -d '{"username":"<username>","password":"<password>"}' \
  "http://<cloudops-host>:30888/api/login")
TOKEN=$(echo "$resp" | python -c "import sys,json;print(json.load(sys.stdin)['data']['token'])")

# 2) 携带 Bearer 令牌访问受保护接口
curl -s -H "Authorization: Bearer $TOKEN" "http://<cloudops-host>:30888/api/me"

# 3) 登出，删除会话行
curl -s -X POST -H "Authorization: Bearer $TOKEN" "http://<cloudops-host>:30888/api/logout"
```

## 33.3 会话存储、24 小时过期与 Bearer 校验

会话表的定义只有三个字段：`token TEXT PRIMARY KEY`、`user TEXT`、`expires INTEGER`。SQLite 中建表语句为 `CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user TEXT, expires INTEGER)`，MariaDB 对应 `token VARCHAR(255) PRIMARY KEY, user VARCHAR(128), expires BIGINT`。表结构极简，换来的是会话判定的低成本和会话数据的可迁移性——由于 `sessions` 被列入 `DATA_TABLES`，在 SQLite 与 MariaDB 之间切换后端时，已登录用户的会话会被一并迁移，切换完成后无需重新登录。

`store` 模块提供四个会话函数，其语义如下：

```python
def create_session(token, user):
    expires = now_ts() + config.SESSION_TTL
    try:
        execute("INSERT INTO sessions(token,user,expires) VALUES(?,?,?)", (token, user, expires))
    except Exception:
        # MariaDB 方言无 OR REPLACE：冲突时先删后插
        execute("DELETE FROM sessions WHERE token=?", (token,))
        execute("INSERT INTO sessions(token,user,expires) VALUES(?,?,?)", (token, user, expires))


def check_session(token):
    if not token:
        return None
    row = query_one("SELECT user,expires FROM sessions WHERE token=?", (token,))
    if not row:
        return None
    if row["expires"] < now_ts():
        execute("DELETE FROM sessions WHERE token=?", (token,))
        return None
    return row["user"]
```

这里有三处值得深入分析。

**其一，令牌插入的幂等处理**。SQLite 中可以直接写 `INSERT OR REPLACE`，但 MariaDB 方言没有这一语法（`store._dialect_sql` 会把 `INSERT OR REPLACE` 改写为 `REPLACE INTO`，在没有显式改写时，`create_session` 选择“先 `INSERT`，异常则先删后插”的写法）。由于 `token_hex(24)` 的碰撞概率可以忽略，这条异常分支实际只在“同一令牌重复登录”或“方言不兼容”时触发，其存在主要是为了让同一份代码在两种后端下都能运行而不抛错。这也从侧面说明：平台在需要跨方言的写操作上，倾向于写“自愈式”的重试而不是依赖方言改写。

**其二，过期判定是严格小于**。`row["expires"] < now_ts()` 意味着当 `now == expires` 时令牌仍然有效，即有效期包含边界秒，实际有效期为 `SESSION_TTL + 1` 秒量级。这不是问题，但在精确测试（例如把 `SESSION_TTL` 调成 1 秒做自动化测试）时需要留意这个边界。过期的会话不是“返回 None 就完了”，而是同时 `DELETE` 该行——这让过期令牌立即失效，也避免过期行长期堆积。因此会话表的清理有两条路径：主动检查时删除、以及 `cleanup_samples` 中顺带执行的 `DELETE FROM sessions WHERE expires < ?`（每小时一次）。

**其三，会话是固定有效期而非滑动续期**。令牌从创建起满 `SESSION_TTL`（默认 24 小时）即失效，期间无论用户多么活跃都不会延长。`check_session` 只读不改，没有“每次访问刷新 `expires`”的逻辑。固定有效期降低了被长期滥用令牌的风险（令牌最多能活 24 小时），但用户体验上表现为“无论是否在用，第二天都需要重新登录”。若需要滑动续期，只需在 `check_session` 命中且距离过期不足某个阈值时 `UPDATE sessions SET expires=? WHERE token=?`，代价是每次请求多一次写库。

还有两个与部署相关的性质。第一，**会话随业务后端走**：`sessions` 表位于业务库，若平台从 SQLite 切到 MariaDB（第 34 章），会话被迁移，已登录用户不受影响；反之若 MariaDB 不可用，所有会话校验都会失败，用户会收到 401。第二，**令牌以明文存储**：数据库中的 `token` 列就是可用令牌本身，任何能读取业务库的人都可以直接冒用未过期会话。如果数据库文件（`/data/platform.db`）或 MariaDB 凭据泄露，会话也随之泄露。更稳妥的做法是存储令牌的 SHA-256 摘要（`token_hash`），请求到来时对 Bearer 值求摘要后查表——这样可以支持只存摘要的查询，但需要调整 `sessions` 的字段语义与迁移脚本。此点列入 33.9 节的改进建议。

在实际运维中，“登录成功但下一个请求就 401”是最常见的认证排障场景。按以下顺序核对通常能在两分钟内定位：其一，检查请求头是否严格形如 `Authorization: Bearer <token>`——前缀大小写、中间的空格都不能少，`server.py` 用固定前缀 `"Bearer "` 切片解析，缺少空格会得到空令牌；其二，检查调用的是否是正确的前端入口，经反向代理或 NodePort 转发时部分网关会过滤 `Authorization` 头，需要在代理配置中显式透传；其三，确认 `sessions` 表中是否存在该 `token` 且 `expires` 大于当前时间——注意 `expires` 存的是服务器 epoch 秒，容器与宿主机时区不影响该值，但时钟漂移会导致提前过期；其四，若最近做过后端切换，检查切换后的 MariaDB 中 `sessions` 是否已迁移，或者是否因目标库为空导致会话“消失”。前端侧还有一处容易误判：页面刷新后若未从本地存储恢复令牌，首个请求会自然 401 并跳转登录页，此时服务端日志并无异常。

## 33.4 用户模型、PBKDF2 口令哈希与账号约束

`users` 表的字段已由表 33-1 给出，其中最关键的是 `password_hash`。平台使用 Python 标准库 `hashlib.pbkdf2_hmac` 实现 PBKDF2-HMAC-SHA256，参数为每用户 16 字节随机盐与 120000 次迭代，存储格式为 `pbkdf2$<salt_hex>$<dk_hex>` 三段式字符串：

```python
def _hash_password(password, salt=None):
    salt = salt or os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000)
    return "pbkdf2$%s$%s" % (salt, dk.hex())


def _verify_password(password, stored):
    try:
        algo, salt, digest = str(stored).split("$", 2)
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000)
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False
```

这套方案包含四个值得说明的安全设计。第一，**盐值随机且唯一**：每次创建或修改口令都生成新的 `os.urandom(16).hex()`，即使两个用户口令相同，其哈希也不同，从而让预计算彩虹表失效，也让“哈希相同即口令相同”的横向推断失效。第二，**迭代次数足够高**：120000 次 HMAC-SHA256 迭代使单次校验在普通 CPU 上耗时数十毫秒，这既不影响正常登录，又把离线暴力破解的成本放大十万倍量级。第三，**恒定时间比较**：验证使用 `hmac.compare_digest` 而非 `==`，避免通过字符串比较的短路时序推断摘要前缀。第四，**格式自描述**：`pbkdf2$salt$digest` 前缀标识算法，未来若升级为 Argon2 或提高迭代次数，可以在验证时按前缀分派并“登录成功后透明重哈希”。需要注意的是，`_verify_password` 用 `split("$", 2)` 解析旧格式；如果历史数据的 `password_hash` 是空串或格式不符，会因 `ValueError` 被 `except` 捕获并返回 `False`，即“该用户无法登录但不会 500”。

用户管理由四个对外接口与 `iam` 中的六个函数组成：`list_users`、`get_user`、`create_user`、`update_user`、`delete_user`，以及负责脱敏的 `_public_user`。其关键规则如下：

- **用户名字符集**：`create_user` 用 `^[A-Za-z0-9_.-]{2,64}$` 校验，仅允许字母、数字、下划线、点、短横线，长度 2～64；同时检查唯一性，重名抛出“用户名已存在”。
- **口令长度**：创建与修改都要求至少 6 位（`len(pwd) < 6` 抛出“密码至少 6 位”）。更新时只有在 `data.get("password")` 非空时才重算哈希，因此前端“口令留空表示不修改”的约定可以成立。
- **初始管理员**：`iam.init()` 在平台启动时确保 `config.PLATFORM_USER`（默认 `admin`）存在，不存在则以 `config.PLATFORM_PASS` 的哈希创建，`is_admin=1`、`status='active'`，并绑定 `platform-admin` 角色；如果账号已存在则不做任何修改（不会重置口令）。**需要强调**：默认口令来自环境变量，示例清单中为占位值，生产部署必须改为强口令并在首次登录后修改；由于 `init()` 不覆盖既有账号，修改口令只需在平台内操作，不必改环境变量。
- **不可删除的保护**：`delete_user` 拒绝删除 `config.PLATFORM_USER` 对应的账号（“不能删除平台初始管理员账号”），防止误操作导致平台无人可管理；删除其他用户时会同时清理 `role_bindings` 与 `project_members` 中的关联行，避免悬挂引用。
- **脱敏输出**：`_public_user(u)` 做 `dict(u)` 后 `pop("password_hash")`，把 `is_admin` 转为布尔，并补一个 `roles` 名字数组。所有对外返回（`list_users`、`get_user`、`authenticate` 的返回值）都经过该函数，因此口令哈希不会出现在任何 API 响应中。

## 33.5 角色、权限点目录与内置 RBAC 策略

CloudOps 的授权模型属于 RBAC0（基础角色模型）的简化版：权限点用字符串 `resource:action` 表示，角色是权限点的集合，用户通过绑定获得角色的权限并集。平台没有定义“资源实例”级的 ACL，也没有继承关系，因此判定逻辑可以在十行内完成。这种“扁平模型”对于管理后台足够，且把复杂度留给了“路径—权限点”的映射规则。

`iam.py` 顶部定义了 `PERM_ALL = "*"` 与四个内置角色 `BUILTIN_ROLES`，同时通过 `permissions_catalog()` 向配置前端下发 11 个可勾选的权限点。表 33-2 与表 33-3 分别列出角色与权限点。

表 33-2 内置角色及其权限集合

| 角色名 | 显示名 | 说明 | 权限集合 |
|---|---|---|---|
| `platform-admin` | 平台管理员 | 拥有平台全部权限 | `*` |
| `project-admin` | 项目管理员 | 管理项目资源、成员与服务订阅 | `project:manage`、`pipeline:run`、`pipeline:manage`、`app:manage`、`service:manage`、`log:view`、`alert:manage`、`monitor:view` |
| `editor` | 编辑者 | 可运行流水线、管理应用，但不能改成员与系统配置 | `pipeline:run`、`app:manage`、`service:manage`、`log:view`、`monitor:view` |
| `viewer` | 只读观察者 | 仅查看资源与监控，不能执行写操作 | `monitor:view`、`log:view` |

表 33-3 权限点目录（`permissions_catalog()`）

| 权限点 | 前端标签 | 对应的写操作范围 |
|---|---|---|
| `project:manage` | 项目空间管理 | `/api/workspaces`、`/api/projects` |
| `pipeline:run` | 运行流水线 | `/api/pipelines/<id>/run` |
| `pipeline:manage` | 管理流水线 | `/api/pipelines`、`/api/devops` |
| `app:manage` | 管理工作负载/应用 | `/api/k8s/.../scale`、`restart`、`image`、`rollback`、`delete` 等动作，以及 `/api/k8s/deployments/<ns>/<name>`、`/api/bundles`、`/api/appstore` |
| `service:manage` | 管理服务订阅/中间件 | `/api/services/instances`、`import`、`discover/import`、`/api/saas/...` |
| `alert:manage` | 管理告警与静默 | `/api/alerts/silences`、`/api/monitor/alert-rules` |
| `monitor:view` | 查看监控 | 读操作（不计入 `ROUTE_PERMS`，作为只读者标识保留） |
| `log:view` | 查看日志 | 读操作（同上） |
| `notification:manage` | 管理通知渠道/规则 | `/api/notifications/channels`、`/api/notifications/rules` |
| `user:manage` | 管理用户与角色 | `/api/users`、`/api/roles` |
| `system:manage` | 系统配置/存储切换 | `/api/settings`、`/api/system/db-switch`、`/api/clusters`、`/api/hosts` |

从表 33-2 可以看出设计的“层级感”：`viewer` 只有两个 `*:view` 权限，`editor` 增加运行与部署，`project-admin` 再增加项目与告警管理，`platform-admin` 用通配符 `*` 覆盖全部。需要注意 `monitor:view` 与 `log:view` 目前**并不参与写操作判定**，它们的作用是指示性（便于前端菜单显隐和角色语义完整）；由于读接口对所有已登录用户放行（见 33.7 节），只读观察者的实际约束力完全来自“没有任何写权限点”。

内置角色的一个重要行为是**启动时刷新**。`iam.init()` 对每个内置角色执行“存在则 `UPDATE roles SET display_name=?, description=?, permissions=?, builtin=1`，不存在则 `INSERT`”。这带来两个后果：其一，平台升级时新增的权限点会自动补进内置角色，无需人工迁移；其二，管理员对内置角色权限的任何手工修改（例如试图给 `editor` 去掉 `app:manage`）会在下次重启后被覆盖回代码定义。因此**要定制权限必须新建自定义角色**，而不是修改内置角色。这一点常被忽略，排障时若发现“改了角色权限不生效，重启后又变回去了”，原因就在这里。

自定义角色通过 `/api/roles` 的 POST/PUT/DELETE 维护。`create_role` 校验名称非空且唯一、`permissions` 为字符串数组；`update_role` 更新显示名、描述、权限，但**保留 `builtin` 标志**；`delete_role` 拒绝删除 `builtin=1` 的角色，并清理该角色在 `role_bindings` 中的绑定行。删除角色不会删除用户，只会让绑定该角色的用户失去对应权限点；若某个用户因此变为“零权限”，其仍可登录并浏览只读页面，但所有受保护的写操作都会返回“权限不足：需要「xxx」权限”。

## 33.6 角色绑定、作用域与项目成员

`role_bindings` 表把“用户”与“角色”连接起来，并带有 `scope`（作用域类型）与 `scope_id`（作用域对象 ID）两个字段。这是典型的“全局角色 + 作用域绑定”建模方式，预留了未来把角色绑定到具体项目或工作空间的能力。**但在当前实现中，所有绑定的 `scope` 都是 `'platform'`、`scope_id` 都是 `0`**，`user_permissions` 也只查询 `b.scope='platform'` 的行；也就是说，作用域字段目前是“结构性预留”，并不产生实际的多租户隔离效果。诚实地认识这一点，对理解平台的安全边界很重要：拥有 `app:manage` 的用户可以对任意命名空间的应用执行扩缩容，而不是仅对自己项目内的应用。

绑定相关的写入路径有三条：`create_user` 在创建用户时接收 `role_ids` 数组，对每个角色 ID 插入一条 `scope='platform', scope_id=0` 的绑定；`update_user` 在收到 `role_ids` 时执行“先 `DELETE FROM role_bindings WHERE user_id=?`，再逐条重插”，即全量替换语义；`delete_user` 在删除用户前先删除其绑定与项目成员关系。`iam.init()` 另外负责为初始管理员绑定 `platform-admin`，并做了幂等检查（已存在绑定则不重复插入）。

权限计算函数 `user_permissions(username)` 是整个授权链路的核心，它只有两种返回：若用户 `is_admin` 为真，返回 `{"*"}`；否则把该用户所有 `scope='platform'` 绑定对应角色的 `permissions` 数组解析后求并集。`has_permission(username, perm)` 则简单地判断 `"*" in perms or perm in perms`。这意味着 `is_admin` 与“拥有 `platform-admin` 角色”在效果上等价，但两者来源不同：`is_admin` 是 `users` 表的列，`platform-admin` 角色是绑定关系。这种“双轨制”在排障时需要注意：一个用户可能没有绑定任何角色但 `is_admin=1`，仍然拥有全部权限；反过来给用户绑定 `platform-admin` 而不改 `is_admin` 列，也同样拥有全部权限。删除角色时若删除的是自定义角色无影响，但若某用户的权限来自 `is_admin`，删除任何角色都不会改变其权限。

与平台级 RBAC 并列的是 `project_members` 表，服务于“工作空间 → 项目 → 成员”的多租户组织。它只有 `project_id`、`user_id`、`role` 三个业务字段（另加 `created_at`），`role` 是文本，创建项目成员时默认 `viewer`，可选 `owner`、`admin`、`member`、`viewer` 之类的项目内角色。它**不参与** `ROUTE_PERMS` 判定——也就是说，“是不是项目成员”目前不影响能否调用 `/api/pipelines` 或 `/api/k8s/...`；项目成员关系用于界面展示、成员管理审计与未来的资源过滤。对读者而言，可以把两者理解为：平台级 RBAC 决定“能不能做这类操作”，项目成员关系记录“谁属于哪个项目”，后者尚未成为前者的约束条件。若要把项目成员角色变成实际授权依据，需要在业务模块中针对 `project_id`/`namespace` 参数增加“当前用户是否该项目成员”的二次校验，这属于可行的演进方向。

## 33.7 写操作接口的权限前缀匹配与观察者限制

平台有 206 个 `@route` 声明，若为每个接口单独挂权限点，维护成本高且容易遗漏。CloudOps 采用“路径前缀—权限点”的正则表 `ROUTE_PERMS`，在认证通过后、路由分发前统一计算所需权限。表 33-4 给出该表的完整内容（20 条）。为便于在正文表格中展示，正则中的竖线以 `\|` 转义。

表 33-4 `ROUTE_PERMS` 写操作权限映射表

| 序号 | 路径正则 | 所需权限点 |
|---|---|---|
| 1 | `^/api/(?:users\|roles)` | `user:manage` |
| 2 | `^/api/workspaces` | `project:manage` |
| 3 | `^/api/projects` | `project:manage` |
| 4 | `^/api/notifications/channels` | `notification:manage` |
| 5 | `^/api/notifications/rules` | `notification:manage` |
| 6 | `^/api/pipelines/\d+/run$` | `pipeline:run` |
| 7 | `^/api/pipelines` | `pipeline:manage` |
| 8 | `^/api/k8s/.*/(?:scale\|restart\|image\|rollback\|delete)$` | `app:manage` |
| 9 | `^/api/k8s/deployments/[^/]+/[^/]+$` | `app:manage` |
| 10 | `^/api/services/(?:instances\|import\|discover/import)` | `service:manage` |
| 11 | `^/api/saas/.*` | `service:manage` |
| 12 | `^/api/alerts/silences` | `alert:manage` |
| 13 | `^/api/monitor/alert-rules` | `alert:manage` |
| 14 | `^/api/settings` | `system:manage` |
| 15 | `^/api/system/db-switch` | `system:manage` |
| 16 | `^/api/bundles` | `app:manage` |
| 17 | `^/api/appstore` | `app:manage` |
| 18 | `^/api/clusters` | `system:manage` |
| 19 | `^/api/hosts` | `system:manage` |
| 20 | `^/api/devops` | `pipeline:manage` |

判定函数的逻辑简洁但语义微妙：

```python
def required_permission(path, method):
    """返回该请求需要的权限点；GET 返回 None 表示无需权限点。"""
    if method == "GET":
        # 读接口全部放行给已登录用户
        return None
    for rgx, perm in ROUTE_PERMS:
        if re.match(rgx, path):
            return perm
    # 未登记的写接口默认放行（代码注释曾提及 app:manage，实际返回 None）
    return None
```

三个要点需要逐一展开。

**第一，顺序敏感**。`re.match` 按列表顺序取第一条命中的规则，因此 `/api/pipelines/12/run` 会先匹配到第 6 条 `pipeline:run`，而不会被后续更宽的 `^/api/pipelines` 抢先判定为 `pipeline:manage`。这是把更具体的规则放在更前面带来的效果；若调整顺序，运行流水线的权限点就会被“管理流水线”吞掉，导致只有 `editor` 权限的用户无法运行流水线。维护 `ROUTE_PERMS` 时应遵循“具体在前、宽泛在后”的原则。

**第二，GET 全部放行**。`required_permission` 对 `GET` 直接返回 `None`，`server.py` 在拿到 `perm is None` 时跳过权限检查，只保留“已通过会话认证”这一前提。因此只读观察者（viewer）登录后可以访问所有读接口，包括查看用户列表、角色列表、审计日志、配置项、集群与主机信息、服务实例、流水线详情等。`PUT/POST/DELETE` 才是被限制的部分。

**第三，未登记的写接口默认放行**。当路径不匹配任何规则时函数返回 `None`，也就是说“漏登记的接口等于无权限要求”。例如若某个写接口挂在 `^/api/config/...` 或 `^/api/k8s/...` 的其他子路径下，它不会被拦截。作者在代码注释中曾写“未匹配的写接口保守起见按 `app:manage`”，但实际实现返回的是 `None`——这是一处**实现与注释不一致**。它带来的风险是：任何新增的写接口若忘记登记权限，只读观察者也能调用。为此，33.9 节建议把默认行为改为拒绝或至少记录告警。反过来看，在现有规则表下，观察者实际能被拦住的写操作恰好是表 33-4 覆盖的那些路径；而 `/api/login`、`/api/logout`、`/api/me` 等认证接口不需要权限点，任何已登录用户都可以登出自己。

权限失败时的响应形态也值得说明：`server.py` 在检查失败后返回 HTTP 200，JSON 体为 `{"code": 1, "msg": "权限不足：需要「user:manage」权限"}`，而不是 HTTP 403。这与平台“业务失败统一 200 + code 1”的约定一致，前端 `request()` 依据 `code != 0` 弹出错误提示。从纯粹的 HTTP 语义看，403 更规范，也便于网关层审计；但从“前端统一提示”的体验看，200 + 中文消息更直接。读者在对接平台 API 时应注意：**不能用 HTTP 状态码判断权限是否通过，要看响应体的 `code`**；只有未登录/会话过期（401）、路由不存在（404）、请求体过大（413）使用真实状态码。

最后给出一个验证观察者受限范围的命令序列：

```bash
# 以 viewer 登录后：
# 1) 读操作放行：应返回配置项列表（敏感字段已脱敏）
curl -s -H "Authorization: Bearer $VIEWER_TOKEN" "http://<host>:30888/api/settings"
# 2) 写操作被拦：HTTP 200，响应体 code=1，msg 为“权限不足：需要「user:manage」权限”
curl -s -X POST -H "Authorization: Bearer $VIEWER_TOKEN" -H "Content-Type: application/json" \
  -d '{"username":"t1","password":"<password>"}' "http://<host>:30888/api/users"
# 3) 未携带令牌：HTTP 401
curl -s -o /dev/null -w "%{http_code}\n" "http://<host>:30888/api/settings"
```

## 33.8 敏感字段脱敏与审计留痕

认证与授权解决“谁能进来、能做什么”，脱敏与审计解决“秘密不泄露、行为可追溯”。CloudOps 在这两个方向上采取的是“在出口统一处理”的策略：敏感数据在数据库与内存中保持原值（业务需要用它连接 OpenStack、MariaDB、Agent），只在返回给前端的边界上替换为固定掩码 `"******"`；所有登录、写操作与关键系统动作则调用 `store.audit` 追加到 `audit_logs`。

### 33.8.1 五处脱敏点

`settings.py` 的配置元数据 `META` 为每个配置项标注了 `secret` 布尔属性，`SECRET_KEYS = [k for k, m in META.items() if m["secret"]]` 由此派生，当前包括 OpenStack 管理员口令 `os_password`、RabbitMQ 口令 `rmq_pass` 与主机 Agent 通信令牌 `agent_token` 三项（口令类凭据在书中一律以占位符表示，不在正文复现具体值）。脱敏逻辑集中在 `server._mask_value`：

```python
def _mask_value(key, val):
    if key in settings.SECRET_KEYS and val:
        return "******"
    return val
```

`GET /api/settings` 在拼装每个分组时对每项调用该函数，并同时返回 `secret: true` 标记，供前端把输入框渲染为密码型；由于非空值统一变成 6 个星号，前端无法从长度推断口令强弱。写入侧的对称处理在 `PUT /api/settings`：遍历提交的键值，对属于 `SECRET_KEYS` 且值为 `"******"`、`null` 或空串的项**直接跳过**，保留数据库中的旧值；`db_backend` 键也被跳过，只能通过专用的 `/api/system/db-switch` 接口变更（第 34 章）。同一处理函数还有三条校验：`alert_sound` 被归一化为 `"0"`/`"1"`；`theme` 只接受 `dark` 与 `light`，否则抛出“主题只能是 dark 或 light”之类的 `ApiError`；`agent_token` 不允许设为空白并抛出“Agent Token 不能为空”。最后，当本次更新涉及 `openstack` 分组的配置项时，处理函数调用 `os_client.flush()` 清空 OpenStack 令牌与端点缓存，使新凭据立即生效；更新成功后写审计“修改平台设置”，`target` 为 `settings`，`detail` 为逗号分隔的键名列表（不包含值，避免口令进入审计）。

其余四处脱敏分别在配置中心、通知模块、集群模块与用户模块：

- **配置中心 `config_center.py`**：定义常量 `MASK = "******"`，`export_config` 默认对敏感键脱敏后导出，`validate_import` 在导入校验时忽略掩码值（不把星号当作真实配置写回）。这保证了“导出 → 修改 → 导入”的往返不会把口令替换成星号。
- **通知模块 `notify.py`**：`_mask_config` 对渠道配置中的 `secret` 与 `password` 字段脱敏，使 Webhook 签名密钥、SMTP 口令等不随渠道列表返回。
- **集群模块 `clusters.py`**：`_mask` 对 kubeconfig/token 一类长串采用“保留头尾”策略——长度不超过 8 时只显示前 2 位加 `***`，超过 8 时显示前 4 位、`***` 与后 4 位；`list_clusters` 在返回前 `pop` 掉明文 `token` 字段，只保留 `token_masked`。这样既能让管理员辨认是哪一份凭据，又不暴露完整值。
- **用户模块 `iam._public_user`**：移除 `password_hash`，并附加 `roles` 名字数组；所有用户相关的 API 输出都经过该函数。

表 33-5 敏感数据脱敏位置汇总

| 模块 | 敏感对象 | 脱敏方式 | 写入/导入保护 |
|---|---|---|---|
| `server._mask_value` + `settings.SECRET_KEYS` | `os_password`、`rmq_pass`、`agent_token` | 非空统一 `"******"` | 提交 `"******"`/空值保留原值；`agent_token` 禁止清空 |
| `config_center` | 配置中心中的敏感键 | `MASK = "******"` 导出脱敏 | 导入校验忽略掩码 |
| `notify._mask_config` | 通知渠道 `secret`、`password` | 替换为掩码 | 前端留空表示不改 |
| `clusters._mask` | 集群 `token`、kubeconfig 文本 | 前 2/前 4 + `***` + 后 4 | —— |
| `iam._public_user` | `password_hash` | 直接移除字段 | 修改密码必须提交新明文 |

脱敏并不能替代加密：配置值在 `settings` 表、SQLite 文件与 `pg_dump`/备份中仍是明文。若数据库文件或 MariaDB 被非授权读取，口令仍然暴露。因此生产部署应限制 `platform.db` 的文件权限（仅运行用户可读）、对 MariaDB 使用最小权限账号，并考虑把敏感配置迁移到 Kubernetes Secret 或外部密钥管理服务。

### 33.8.2 审计日志的写入约定

`store.audit` 是审计写入的唯一入口，函数体只有六行：

```python
def audit(user, action, target="", detail=""):
    try:
        execute("INSERT INTO audit_logs(ts,user,action,target,detail) VALUES(?,?,?,?,?)",
                (now_str(), user or "system", action, str(target), str(detail)[:1000]))
    except Exception:
        pass
```

三条约定值得注意。第一，**`detail` 截断为 1000 字符**，防止大对象（例如整份 YAML）把审计表撑爆；需要保留完整内容的场景应只记摘要或对象 ID。第二，**失败静默**：写入异常被 `except: pass` 吞掉，审计失败不会导致业务失败。这是可用性优先的取舍，但代价是审计可能“丢行”而无从察觉，33.9 节会讨论其改进方向。第三，**`user` 为空时记为 `system`**，用于后台线程、启动初始化与定时任务产生的记录，保证 `user` 列不为 NULL。

审计的调用点分布在平台各处，典型的几类包括：登录成功写入“登录平台”（`target='platform'`，`detail='登录成功'`）；用户与角色的创建、修改、删除由 `iam` 对应函数写入，`target` 为用户名或角色名；平台设置更新写入“修改平台设置”，`detail` 为变更键列表；数据库后端切换在 `api_system_db_switch` 中写入“切换平台数据后端”；流水线运行、应用部署、服务实例创建等业务操作也各自调用。审计日志的消费端是 `audit_center` 模块与 `/api/audit` 系列接口：列表支持按时间范围、用户、动作关键字、对象等条件过滤，统计接口按用户/动作聚合，导出接口生成带 UTF-8 BOM 的 CSV，列为“时间、用户、操作、对象、详情”，单次最多导出 5000 行。由于 `detail` 不记录敏感值，导出文件可以安全地交给审计人员。

从合规视角看，当前审计是**应用层自证**：`audit_logs` 与其他业务表同库同权限，具备数据库写权限的人理论上可以删改记录；且没有对登录失败、权限拒绝（`权限不足` 返回）写审计。对于实验平台这是合理的简化；若要用于生产审计，应至少做到三件事：把权限拒绝事件记录为 `denied` 类型、审计表只允许追加（应用账号仅 `INSERT`/`SELECT`）、定期把审计归档到只写存储或外部日志系统。

## 33.9 安全改进建议

前面各节在讲机制时已经点出了若干取舍。本节把它们系统化为七条改进建议，每条都给出触发场景与最小改动方案，便于读者在自己的项目中按优先级实施。

**建议一：令牌摘要存储与轮换。** 当前 `sessions.token` 存明文，数据库泄露即等于会话泄露。最小改动是新增 `token_hash` 概念：`create_session` 存 `sha256(token)`，`check_session`/`delete_session` 先对入参求摘要再查询，`logout` 与管理接口按新语义工作；同时把 `SESSION_TTL` 从 24 小时下调到 8 小时左右，并在 `check_session` 中对“剩余有效期不足 25%”的会话延期（滑动续期），兼顾安全与体验。注意此改动会破坏已有会话的兼容性，切换时应让所有用户重新登录一次。此外，`sessions` 表可增加 `(user)` 与 `(expires)` 索引，前者支持“踢出某用户全部会话”，后者支持清理扫描。

**建议二：登录防爆破与失败审计。** `POST /api/login` 目前没有任何频率限制，攻击者可以无限次尝试；认证失败分支也没有写审计。建议在 `api_login` 前增加基于 `username` 与来源 IP 的失败计数器（内存字典 + 窗口即可，例如 5 分钟内失败 5 次锁定 5 分钟），并记录“登录失败”审计（`target` 为用户提交的用户名，`detail` 为原因分类，注意不要把口令或口令前缀写入日志）。锁定策略应允许管理员手工解锁，避免被恶意锁定形成拒绝服务。

**建议三：默认拒绝未登记的写接口。** 如 33.7 节所述，`required_permission` 对未匹配的写路径返回 `None`，等于放行。建议改为返回一个兜底权限点（例如 `app:manage` 或新增 `write:any`），并把当前所有写路由补齐登记；落地方法可以是一个单元测试：枚举 `ROUTES` 中所有非 GET 的路由样例，断言 `required_permission(sample_path, method)` 不为 `None`。这样以后新增接口漏登记时测试会失败，而不是静默放行。

**建议四：读接口也要区分敏感度。** 目前任何已登录用户都可以 `GET /api/users`、`GET /api/audit`、`GET /api/settings`、`GET /api/clusters` 等。虽然返回内容已脱敏，但用户名列表、审计记录、集群地址仍属于内部信息。建议为读接口增加“读权限点”映射（`user:manage` 才能看用户列表，`log:view` 才能看审计与日志，`system:manage` 才能看设置与集群），并给 `viewer` 补充 `monitor:view`、`log:view` 之外的读权限，形成“读默认最小、写按需授予”的闭环。

**建议五：真正启用作用域与项目成员。** `role_bindings.scope/scope_id` 与 `project_members` 已经是现成的数据结构，缺的是在业务模块中校验。以应用管理为例：`scale/restart/delete` 处理函数已经拿到 `namespace` 与 `name`，可以在 `has_permission` 通过后追加“该用户是否在拥有该 namespace 的项目中具备 `member` 以上角色”的判断；对平台管理员与 `is_admin` 用户跳过。这一步完成后，`project-admin`“管理本项目资源”的描述才名副其实。

**建议六：口令策略与会话撤销。** 当前口令最短 6 位，无复杂度要求，修改口令后既有会话不会失效。建议把最小长度提高到 10 位并检查常见弱口令表；在 `update_user` 修改口令时执行 `DELETE FROM sessions WHERE user=?` 强制重新登录；在 `delete_user` 时同样清理该用户的会话；可选增加“首次登录强制改密”标志位（需要给 `users` 增加一列，走 `MIGRATIONS`）。

**建议七：响应头与静态资源安全。** 由于前端使用 Bearer 令牌而非 Cookie，CSRF 风险天然较低；但建议为所有响应增加 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer` 与合理的 `Content-Security-Policy`，防止点击劫持与内容嗅探。`_static` 已做 `normpath` + `startswith` 的路径穿越防护（第 32 章），但若未来托管上传的用户文件，需要单独目录并强制 `Content-Disposition: attachment`。

表 33-6 汇总了上述建议与风险、改动点的对应关系，可作为迭代计划的输入。

表 33-6 安全改进清单与优先级

| 建议 | 对应的当前风险 | 改动位置 | 优先级 |
|---|---|---|---|
| 令牌摘要存储、缩短 TTL、滑动续期 | 数据库泄露即会话泄露；24 小时固定有效期 | `store.create_session/check_session`、`config.SESSION_TTL` | 高 |
| 登录限流与失败审计 | 可无限次爆破口令；失败无痕迹 | `server.api_login`、`store.audit` | 高 |
| 未登记写接口默认拒绝 | 漏登记接口对观察者开放 | `iam.required_permission`、`ROUTE_PERMS` | 高 |
| 读接口权限点映射 | 观察者可读取用户/审计/配置 | `iam.required_permission`、`ROUTE_PERMS` | 中 |
| 启用作用域与项目成员校验 | 项目角色仅具展示意义 | 各业务模块 + `iam` | 中 |
| 口令策略与会话撤销 | 弱口令；改密不踢旧会话 | `iam.update_user`、`sessions` 清理 | 中 |
| 安全响应头与 CSP | 点击劫持、内容嗅探 | `server._send` 或统一响应封装 | 低 |

需要说明的是，这些建议并不否定现有设计。一个内部实验平台的核心诉求是“尽快可用、故障可查、权限不至于裸奔”，现有实现以约 200 行代码完成了认证、会话、角色、绑定、写操作收敛、脱敏与审计六件事，已经跨过了“无鉴权”的危险线。改进建议的正确用法是**按暴露面排序**：只要平台接入了企业网络或公网，建议一、二、三必须立即落地；仅在隔离的实验网段内使用，则可先做审计与监控。

从威胁建模的角度还可以补充一层判断：本章讨论的风险大多属于“已认证用户的越权”与“凭据外泄”，而不是“未认证用户的直接入侵”。换句话说，平台目前的防线是一道“单点门”——只要 `POST /api/login` 守得住、会话令牌不外泄，门后的读写差异就是可控的。因此对部署者而言，最高性价比的三件事依次是：把默认管理员口令换成强口令并限制 NodePort 30888 的来源网段、给 `platform.db` 与 MariaDB 设置仅运行用户可读的文件权限与最小权限数据库账号、定期检查 `audit_logs` 中是否存在异常的用户创建或角色变更。这三件事不需要改一行代码，却能把绝大多数现实风险挡在门外。

## 本章小结

本章沿着一次请求的判定顺序，把 CloudOps 的身份体系拆成了“认证—会话—角色—绑定—路径权限—脱敏—审计”七个环节。认证环节用 PBKDF2-HMAC-SHA256（每用户随机盐、120000 次迭代、恒定时间比较）保存口令，用 `secrets.token_hex(24)` 生成会话令牌，并把令牌写入 `sessions` 表，以 `SESSION_TTL=24h` 固定有效期；请求侧用 `Bearer` 前缀解析令牌，`check_session` 在过期时顺手删除会话行，`cleanup_samples` 每小时再清理一次残留的过期会话。授权环节采用扁平 RBAC：四个内置角色由代码定义并在每次启动时刷新，自定义角色可自由增删改；`user_permissions` 对 `is_admin` 用户返回 `{"*"}`，其余用户取平台级绑定角色的权限并集，`ROUTE_PERMS` 用“具体在前、宽泛在后”的正则列表把非 GET 请求映射到权限点，GET 请求与未登记路径一律放行。这一策略让读操作对任何已登录用户开放、写操作按前缀收敛，实现成本低、可解释性强，但也留下了“未登记写接口默认放行”“读接口不做权限区分”“作用域字段尚未生效”三处需要正视的边界。最后一节给出的七条改进建议——令牌摘要与滑动续期、登录限流与失败审计、默认拒绝兜底、读权限映射、启用项目成员校验、口令策略与会话撤销、安全响应头——都基于现有表结构即可实施，是读者把平台从“实验可用”推进到“生产可托付”的路线图。

概括为一句话：CloudOps 用最小的代码量建立了一条“默认对读友好、对写收敛”的权限通道，而它是否足够安全，取决于你是否把本章列出的边界当作已知风险来管理。

## 思考与实践

1. **令牌生命周期验证**。把 `config.SESSION_TTL` 临时改为 60 秒并重启平台，登录后分别在 30 秒与 70 秒调用 `/api/me`，观察响应差异；随后查询 `sessions` 表，验证过期行是在 `check_session` 时被删除还是被 `cleanup_samples` 清理。思考：如果希望在有效期过半时自动续期，应在哪个函数中改写哪几行？续期后如何避免每次请求都写库？
2. **观察者的真实权限边界**。以 `viewer` 账户登录，尝试对表 33-4 中的六类写接口各发一次请求，并额外找出一个“不在表中”的写接口（例如配置中心或通知测试相关的 POST 路径），验证它是否被放行。结合结果说明 `required_permission` 返回 `None` 的双重含义，并设计一条针对“所有非 GET 路由必须命中 `ROUTE_PERMS`”的自动化检查。
3. **内置角色与自定义角色的差异实验**。用 `platform-admin` 通过 `PUT /api/roles` 去掉内置角色 `editor` 的 `app:manage`，再用 `editor` 账户尝试部署操作；重启平台后重复同一操作，解释两次结果为何可能不同。随后新建一个只含 `pipeline:run` 与 `monitor:view` 的自定义角色并绑定给测试用户，验证其能运行流水线但不能扩缩容应用。
4. **脱敏往返测试**。先通过 `GET /api/settings` 读取 `os_password` 的返回值（应为 `"******"`），再以原样 `"******"` 提交 `PUT /api/settings`，确认数据库中的真实口令未被覆盖；最后提交一个空字符串，观察是否同样保留原值，并解释 `agent_token` 为何在置空时会抛出错误。
5. **审计链路排查**。执行一次登录、一次失败登录与一次被拒绝的写操作，查询 `audit_logs` 表并对照本章描述，指出哪些事件被记录、哪些没有；然后设计一个“登录失败也入审计、且不泄露口令”的字段约定（`action`、`target`、`detail` 各写什么）。
6. **安全改进方案设计**。任选 33.9 节中的两条高优先级建议，写出具体的 SQL 变更、函数改动点与兼容性影响（例如改变 `sessions` 语义后如何让在线用户平滑过渡），并说明如何验证改动没有破坏现有登录与登出流程。
