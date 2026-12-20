# 第 7 章 Keystone 身份认证与多租户模型

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

在 OpenStack 的联邦式架构中，Keystone 是所有协作关系的起点：任何一次 API 调用都以令牌为凭据，任何一次服务发现都以服务目录为依据，任何一项资源归属都以项目为边界。Keystone 的官方名称是 OpenStack Identity 服务，但它承担的职责远不止“校验用户名密码”，而是提供了一套完整的多租户身份模型：域（Domain）划分命名空间，项目（Project）承载资源与配额，用户（User）代表操作主体，角色（Role）决定操作权限，三者之间的绑定关系构成授权事实。理解这套模型，才能解释为什么同一个管理员在不同项目中看到不同的实例列表，为什么每个服务都需要自己的账号，为什么删除一个用户之前必须先清理它的角色分配。

本章以本项目部署在 `192.168.43.5` 的 Keystone 23.0.1（Antelope）为样本，先梳理 Identity 服务的定位与 API 演进，再逐一解析 Domain、Project、User、Role 四个核心对象及其关系表，然后深入 Identity API v3 的认证交互、令牌结构、Fernet 令牌的加解密与轮换机制，随后讲解服务目录、服务账号与令牌校验的完整授权链，最后结合 CloudOps 云管平台的多项目令牌缓存实现，讨论多租户隔离的工程实践与常见故障的排查方法，并给出面向生产的加固建议。

**学习目标：**

1. 理解 Domain、Project、User、Role 与 Role Assignment 的语义及相互关系，能够独立设计一个多租户项目的身份结构。
2. 掌握 Identity API v3 的认证请求格式、作用域（Scope）语义与响应头 `X-Subject-Token` 的作用。
3. 理解 Fernet 令牌的格式、密钥仓库组织与轮换机制，能够解释“校验令牌不查令牌表”的原理。
4. 掌握服务目录、服务账号与 `keystone_authtoken` 中间件的协作方式，能够沿认证链路定位 401 与 403 故障。
5. 能够针对实验环境与生产环境分别提出 Keystone 的安全加固措施。

**关键词：** Keystone；Identity API v3；Domain；Project；User；Role；Fernet；Token；Service Catalog；多租户

## 7.1 Identity 服务的定位与 API 演进

Keystone 是 OpenStack 的身份服务（Identity Service），它解决三个问题：你是谁（认证，Authentication）、你能做什么（授权，Authorization）、其他服务在哪里（服务发现，Service Discovery）。在 OpenStack 早期，身份校验逻辑由 Nova 内置实现，2012 年前后社区将其剥离为独立项目 Keystone，以便所有服务共享同一套身份源。这个决定奠定了此后十余年 OpenStack 的认证模型：控制面中的每个服务都不自行保存用户与密码，只信任 Keystone 签发的令牌。

Keystone 的 API 经历了两个大版本。Identity API v2.0 以租户（Tenant）为核心概念，仅支持单一命名空间，无法表达“同名用户分属不同组织”这类场景，也难以支持联邦认证；Identity API v3 自 Havana 版本引入并沿用至今，核心变化是引入域（Domain）作为命名空间隔离单位，把“租户”这一历史术语统一为项目（Project），并把令牌的作用域（Scope）显式化——同一用户可以在一个域中认证，却把令牌的作用范围限定到某个项目、某个域，甚至整个系统。v2.0 已长期处于弃用状态，本项目在 `admin-openrc` 中显式设置 `OS_IDENTITY_API_VERSION=3`，并把认证地址配置为 `http://192.168.43.5:5000/v3`，所有服务也只使用 v3 端点，因此本章讨论的全部内容都以 v3 为准。

除基本的密码认证外，Antelope 版本的 Keystone 还支持若干扩展能力：应用凭据（Application Credential）允许为自动化脚本签发受限的长期凭据，避免在脚本中保存用户密码；信任（Trust）允许把部分权限委托给另一个用户；凭证（Credential）存储支持 EC2 兼容的访问密钥；联邦（Federation）支持以 SAML 或 OpenID Connect 对接外部身份提供方。这些能力在本项目中均未启用，但在生产实践中常用于 CI/CD 流水线、单点登录与临时授权，属于可以按需扩展的方向。

在部署形态上，本项目的 Keystone 由 Apache httpd 与 mod_wsgi 承载，`/etc/httpd/conf.d/wsgi-keystone.conf` 将其挂载到 5000 端口；数据持久化在 MariaDB 的 `keystone` 库中，令牌校验结果与令牌数据缓存在 Memcached。这种形态决定了 Keystone 的可用性与 httpd 强绑定：`systemctl status httpd` 是认证排障的第一条命令，而“所有 OpenStack 命令同时报 401”这类全局性故障，往往意味着 Keystone 服务本身不可用，而不是某个用户或项目的权限出错。

## 7.2 身份对象模型：Domain、Project、User、Role

要真正理解 Keystone，需要把五个对象及其关系放在一起看：域提供命名空间，项目提供资源边界，用户提供操作主体，角色提供权限集合，角色分配（Role Assignment）把用户、角色与项目（或域）绑定在一起。Keystone 本身并不解释“admin 角色能做什么”，它只负责回答“某用户在某个项目上拥有哪些角色”，至于这些角色是否允许执行某个动作，则交由各服务的策略文件决定。这一分工是理解 OpenStack 授权机制的关键。

域是最高层的命名空间，域与域之间的用户、项目、角色名互不冲突。多组织场景下，每个组织可以拥有独立域，用户登录时需同时提供域名与用户名。本项目只使用默认域 Default，所有 `openstack user create`、`openstack project create` 命令都带 `--domain default`。

项目（Project）是资源的归属单位与配额边界。每一台云主机、每一个镜像、每一个网络端口都记录着自己所属的项目 ID，实例列表默认只返回当前令牌作用域项目下的资源。项目同时也决定配额：Nova 的实例数、vCPU 数、内存总量，Neutron 的网络、子网、路由、浮动 IP 数量，都是以项目为单位配置的。本项目存在三个项目：`admin` 为管理员默认项目，由 `keystone-manage bootstrap` 自动创建；`service` 为服务项目，承载 glance、placement、nova、neutron 四个服务账号；`mm-2` 为业务项目，三台 Kubernetes 节点虚拟机与测试实例均由各自的部署脚本在该项目下创建。

用户（User）是认证主体，可以是人，也可以是服务账号。用户归属于某个域，凭据（密码、应用凭据、凭证密钥）存储在 Keystone 中，默认密码以加盐哈希形式保存。用户本身不拥有资源，也不直接拥有权限，它的能力完全来自角色分配。

角色（Role）是权限的抽象名称，本质上是一个字符串标签。Antelope 中 `keystone-manage bootstrap` 只创建 `admin` 角色，其余角色（如 `member`、`reader`）需要按需创建。各服务的策略文件把角色名映射到操作权限，例如 `admin` 通常可以执行全部操作，而只读角色只能执行查询类操作。角色的作用范围有两种：绑定到项目时表示在该项目中拥有这些权限；绑定到域时表示在该域范围内拥有这些权限（常用于管理域内项目与用户的管理员）。

角色分配是用户、角色与目标（项目或域）之间的三元组。授权判断时，服务把令牌中的角色集合与目标项目、请求动作一起送入策略引擎，得出允许或拒绝的结论。因此，撤销权限的正确做法是删除角色分配，而不是删除用户；调整权限的正确做法是增删角色分配，而不是修改用户的密码。

| 对象 | 语义 | 关键属性 | 本项目实例 |
|---|---|---|---|
| Domain | 最高层命名空间，隔离用户、项目、角色名 | id、name、enabled | `Default`（唯一域） |
| Project | 资源归属单位与配额边界，对应旧称“租户” | id、name、domain_id、enabled、parent_id、is_domain | `admin`、`service`、`mm-2` |
| User | 认证主体，可以是人或服务账号 | id、name、domain_id、enabled、password | `admin` 与 `glance`、`placement`、`nova`、`neutron` |
| Role | 权限名称标签，由各服务策略解释 | id、name | `admin` |
| Role Assignment | 用户与角色在项目或域上的绑定关系 | user_id、project_id 或 domain_id、role_id | 四个服务账号在 `service` 项目上的 `admin` 角色 |
| Service | 服务目录条目，表示一个 OpenStack 服务 | id、name、type | `keystone`、`glance`、`placement`、`nova`、`neutron` |
| Endpoint | 服务的访问地址，按接口类型与区域区分 | id、service_id、interface、url、region | 每个服务三个接口，均位于 `RegionOne` |

表 7-1 Keystone 身份对象模型与本项目实例

对象之间的层级关系可以用一句话概括：域包含项目与用户，项目是资源的容器，用户通过角色分配获得在项目上的权限。需要特别注意的是，项目之间默认完全隔离：`admin` 项目中的实例不会出现在 `mm-2` 项目的实例列表中，除非操作者拥有跨项目查询的特权（例如管理员角色配合 `--all-projects` 参数）。CloudOps 云管平台展示“跨项目实例列表”，本质上是以管理员身份遍历项目并分别查询的结果，而不是 OpenStack 提供了某种全局视图。

需要补充的是，Keystone 的数据模型中项目还带有父项目字段，理论上可以构成项目层级树，用于表达“部门—子部门”这类多级组织；但层级项目要真正发挥作用，还需要各服务在配额继承、资源可见性与策略判断上做相应支持，配置复杂且容易产生歧义，本项目未采用层级结构，三个项目彼此平级，全部位于 `Default` 域之下。另一个容易混淆的字段是 `enabled`：域、项目、用户都有启用状态，禁用一个项目会使其下所有资源对普通成员不可见，但不会删除资源；禁用一个用户会使其所有凭据失效，但已有的令牌在过期前仍可能被校验通过（除非触发撤销），因此禁用账号后仍需撤销其令牌才能真正切断访问。

```bash
# 查看本项目身份对象的常用命令（凭据均为占位符）
source /root/admin-openrc
openstack domain list
openstack project list --long
openstack user list --domain Default
openstack role list
openstack role assignment list --names --project service
openstack project show mm-2 -f json | head -20
```

## 7.3 Identity API v3 认证交互与令牌结构

Identity API v3 的认证入口是 `POST /v3/auth/tokens`。请求体以 `auth` 为顶层键，包含身份与作用域两部分：`identity` 声明认证方法与凭据，例如 `methods: ["password"]` 以及 `password.user` 中的用户名、域名与密码；`scope` 声明令牌的作用范围，可以是某个项目、某个域，也可以省略以获取未限定作用域的令牌。认证成功后，Keystone 在响应头 `X-Subject-Token` 中返回令牌字符串，在响应体中返回令牌的元数据，包括签发时间、过期时间、认证方法、用户、角色、项目以及服务目录。

```json
POST /v3/auth/tokens
Content-Type: application/json

{
  "auth": {
    "identity": {
      "methods": ["password"],
      "password": {
        "user": {
          "name": "admin",
          "domain": { "name": "Default" },
          "password": "<ADMIN_PASSWORD>"
        }
      }
    },
    "scope": {
      "project": { "name": "admin", "domain": { "name": "Default" } }
    }
  }
}
```

响应体中的 `token` 对象包含若干与服务消费相关的字段：`expires_at` 与 `issued_at` 采用 UTC 时间戳，用于判断有效期；`methods` 记录认证方式；`user` 与 `project` 记录身份主体与作用域；`roles` 列出该用户在该项目上的角色；`catalog` 是按服务组织的端点列表；`audit_ids` 用于把一次认证与后续审计日志关联。客户端后续调用任何服务时，把 `X-Subject-Token` 的值放入 `X-Auth-Token` 请求头即可，服务端会重新校验令牌并根据令牌中的作用域做权限判断。

作用域的选择直接决定了令牌能访问什么。未限定作用域（Unscoped）的令牌不包含项目与角色，也不能携带服务目录，主要用于“先认证、再选择项目”的交互流程：用户先证明身份，然后查询自己可以访问哪些项目，最后换取限定到目标项目的作用域令牌。限定到项目的作用域令牌是绝大多数操作使用的形式，它携带该项目的角色与目录。限定到域的作用域令牌用于域级管理操作，例如在域内创建项目与用户。系统作用域（System）是较新的机制，用于执行跨项目的系统级管理动作，例如查看全部计算服务状态，本项目未使用该机制。

| 作用域类型 | 请求写法 | 是否返回服务目录 | 典型用途 |
|---|---|---|---|
| 无作用域 | 省略 `auth.scope` | 否 | 查询可访问的项目列表、换取项目作用域令牌 |
| 项目作用域 | `scope.project` | 是 | 日常资源操作，如创建实例、上传镜像、管理网络 |
| 域作用域 | `scope.domain` | 是 | 域内项目与用户管理、角色分配 |
| 系统作用域 | `scope.system` | 是 | 跨项目系统级管理（新版特性，本项目未启用） |

表 7-2 令牌作用域类型与用途

CloudOps 云管平台的认证实现完整复现了项目作用域的交互过程。`platform/backend/os_client.py` 中的 `_auth(project)` 方法把项目名作为参数，构造与上例一致的请求体提交到 `${OS_AUTH_URL}/auth/tokens`，取响应头得到令牌、取响应体得到目录与项目 ID，随后以项目名为键写入内存缓存；缓存条目记录令牌、目录、项目 ID、估算过期时间以及认证参数指纹。指纹的设计解决了一个常见问题：当管理员在配置中心修改了 Keystone 地址、用户名、密码或域名后，下一次调用会发现指纹不匹配并自动重新认证，无需重启进程。

```python
# platform/backend/os_client.py（节选，行内注释为笔者所加）
def _auth(self, project=None):
    os_cfg = settings.section("openstack")
    auth_url = os_cfg["os_auth_url"] or ""
    project = project or os_cfg["os_project_name"] or "admin"
    ck = (auth_url, os_cfg["os_username"], os_cfg["os_password"],
          os_cfg["os_user_domain"], os_cfg["os_project_domain"])   # 认证参数指纹
    with self._lock:
        c = self._cache.get(project)
        if c and c["expires"] > time.time() + 60 and c.get("ck") == ck:
            return c                                                # 提前 60 秒续期
    body = {"auth": {
        "identity": {"methods": ["password"], "password": {"user": {
            "name": os_cfg["os_username"],
            "domain": {"name": os_cfg["os_user_domain"]},
            "password": os_cfg["os_password"]}}},
        "scope": {"project": {"name": project,
                              "domain": {"name": os_cfg["os_project_domain"]}}}}}
    # POST ${auth_url}/auth/tokens，令牌取自响应头 X-Subject-Token
    ...
    c = {"token": token, "catalog": catalog, "project_id": pid,
         "expires": time.time() + 3600, "ck": ck}
    with self._lock:
        self._cache[project] = c
    return c
```

这段代码有两处值得注意的工程细节。第一，过期时间按固定 3600 秒估算，与 Keystone 的默认令牌有效期一致，提前 60 秒续期；如果通过 `[token] expiration` 调大或调小了有效期，这个硬编码值就需要同步调整，否则可能出现“客户端认为没过期、服务端已经拒绝”的 401 现象。第二，令牌按项目分别缓存并加锁，多个线程并发访问同一项目时只会触发一次认证；`flush()` 方法在配置变更后被调用，用于清空令牌、flavor 与项目缓存，保证配置修改即时生效。

## 7.4 Token 机制与 Fernet 令牌实现

令牌（Token）是 Keystone 签发的短期凭据，其设计目标是在保证安全性的前提下让校验尽可能廉价。早期版本使用基于数据库的 UUID 令牌，每次校验都要查询令牌表，无法水平扩展；随后出现基于公钥基础设施（PKI）的签名令牌，虽然可以本地校验，但密钥管理与令牌体积都较重；最终社区把 Fernet 设为默认令牌提供者。本项目在 `/etc/keystone/keystone.conf` 中显式配置 `[token] provider = fernet`，部署脚本随后执行了三条与令牌相关的初始化命令：`keystone-manage fernet_setup` 生成令牌密钥仓库，`keystone-manage credential_setup` 生成凭据加密密钥仓库，`keystone-manage bootstrap` 初始化默认域、管理员用户、管理员项目、管理员角色以及服务目录。

Fernet 是一种对称加密规范，令牌在发送给客户端之前被完整加密并签名，客户端无法读取也无法篡改其内容。一个 Fernet 令牌由五部分拼接后做 Base64url 编码构成：版本字节（固定值 `0x80`）、8 字节时间戳、16 字节随机初始向量、使用 AES-128-CBC 与 PKCS7 填充加密的密文、对前面四部分计算的 HMAC-SHA256 签名。Keystone 在密文中放入一个 JSON 载荷，记录用户标识、认证方法、过期时间、审计 ID 以及作用域等关键信息。由于令牌是密文，客户端无法从令牌中读取任何身份信息，也不能通过修改令牌获得更多权限。

校验令牌的过程可以分解为四步。第一步，Keystone 从 `/etc/keystone/fernet-keys/` 目录读取密钥仓库，目录中的文件名是非负整数，编号最大的文件是当前主密钥（primary key），用于加密新令牌；其余密钥用于解密历史令牌。第二步，使用所有可用密钥依次尝试解密与验签，HMAC 不匹配或解密失败则表示令牌被篡改或密钥已不匹配。第三步，检查载荷中的过期时间，若已过期则直接拒绝。第四步，依据载荷中的用户、作用域从数据库读取角色分配与项目信息，组装成服务端需要的令牌元数据，并在满足条件时写入缓存。整个校验过程不需要维护一张“已签发令牌表”，这解释了为什么 Fernet 令牌可以在多控制器之间无状态校验：只要所有控制器共享同一组密钥，就能各自完成解密。

密钥仓库中编号为 0 的文件具有特殊地位，它被称为储备密钥（stash key），不用于令牌的加密与解密，而是与凭据加密机制配合使用，因此即使密钥轮换频繁，编号 0 的文件也会长期保留。默认情况下，Keystone 在 `[fernet_tokens]` 段中把 `max_active_keys` 设为 3，即仓库中最多保留三个密钥文件（含 0 号）；超过上限的旧密钥会在轮换时被清理，这意味着使用旧密钥加密、且在三个轮换周期内仍未过期的令牌将无法再被校验。

密钥轮换通过 `keystone-manage fernet_rotate` 完成。执行后，现有密钥的编号整体加一，生成一份新的主密钥存放在最高编号，超出 `max_active_keys` 的最旧密钥被删除；此后新签发的令牌使用新主密钥加密，而此前签发的令牌仍可用旧密钥解密，直到过期或被清理。生产环境通常以定时任务每周轮换一次，并保证 `max_active_keys` 与最大令牌有效期匹配；多控制器部署时，密钥文件必须在所有控制器之间保持一致，否则同一令牌在不同控制器上会出现“此处能用、彼处 401”的随机故障。

```bash
# Fernet 密钥仓库与令牌相关运维命令（仅示意，敏感文件权限应保持最小化）
ls -l /etc/keystone/fernet-keys/          # 0 为储备密钥，编号最大者为主密钥
ls -l /etc/keystone/credential-keys/      # 凭据加密密钥仓库
grep -n "^provider\|^expiration\|max_active_keys" /etc/keystone/keystone.conf
openstack token issue -f value -c id      # 签发一个令牌，观察其长度远大于 UUID 令牌
openstack token issue -f json | head -30  # 查看令牌元数据（有效期、项目、角色）
keystone-manage fernet_rotate             # 轮换（生产环境建议按周期执行）
```

从安全视角看，Fernet 令牌有两个必须正视的性质。其一，令牌在有效期内等同于用户凭据，任何窃取了令牌的人都可以在该令牌的作用域内执行操作，因此令牌有效期不宜设置过长，本项目沿用默认的 3600 秒，生产环境可以缩短到 900 至 1800 秒，代价是客户端需要更频繁地重新认证。其二，密钥仓库是控制面最高等级的机密，读取它等于可以伪造任意用户的令牌，因此 `/etc/keystone/fernet-keys` 与 `/etc/keystone/credential-keys` 的权限必须限制为仅 keystone 服务用户可读，并纳入备份与审计范围。此外，令牌有效期依赖时间判断，控制面各节点必须配置时间同步，时钟偏差过大会导致令牌被误判为过期或尚未生效。

令牌的撤销是另一个必须理解的机制。Fernet 令牌本身不落库，因此撤销不能通过“删除令牌记录”实现，Keystone 采用撤销事件（revocation event）的方式：当执行 `openstack token issue` 后的 `openstack token revoke`、用户被禁用、密码被修改、角色分配被移除等操作发生时，Keystone 会写入一条撤销事件，记录被撤销令牌的审计 ID、签发时间与过期时间；此后各服务在缓存未命中时重新校验令牌，Keystone 会在校验过程中比对撤销事件，判断该令牌是否已被撤销。这也解释了为什么修改密码后旧令牌可能在缓存有效期内短暂可用、随后突然失效——缓存与撤销检查之间存在一个很小的时间窗口，生产环境中应把这一窗口纳入安全评估。

## 7.5 服务目录、端点与区域

服务目录（Service Catalog）是 Keystone 在令牌元数据中返回的服务清单，它把“服务名称、服务类型、访问地址”三者绑定在一起。目录中的每一项对应一个服务（Service）实体，服务实体下的端点（Endpoint）按接口类型与区域区分。客户端拿到令牌后，不需要预先知道任何服务的地址，只需在目录中按类型查找即可——这就是第六章所说的“无集中式 API 网关”的实现基础。

端点的三个接口类型分别服务于不同网络平面：public 供外部客户端与云管平台访问，internal 供控制面内部组件互访，admin 供管理员维护使用。区域（Region）用于标识一套独立部署的资源池，在多数据中心部署中，客户端通过选择区域决定资源创建的位置。Keystone 的项目创建、角色分配等操作与区域无关，而 Nova、Neutron、Glance 中的资源则绑定在发起请求的端点上，因此模板、镜像与 flavor 往往需要在多个区域分别维护。

本项目在部署脚本中提供了一个幂等的服务登记函数，对每个服务依次创建服务实体，并在 `RegionOne` 上注册 public、internal、admin 三个端点；随后它专门清理了 `keystone-manage bootstrap` 自动创建但没有任何端点的重复 `keystone` 服务。这一细节说明，服务目录的初始化并不像看上去那样“跑一遍就行”：重复项会破坏客户端按类型查找的唯一性假设，而缺少端点的服务会引发“目录里明明有、就是连不上”的困惑。

| 服务名称 | 类型 | 端点地址 | 区域 | 接口类型 | 本项目用途 |
|---|---|---|---|---|---|
| keystone | identity | `http://192.168.43.5:5000/v3/` | RegionOne | public、internal、admin | 认证、项目查询、目录查询 |
| glance | image | `http://192.168.43.5:9292` | RegionOne | public、internal、admin | 镜像列表、上传与下载 |
| placement | placement | `http://192.168.43.5:8778` | RegionOne | public、internal、admin | 调度候选查询、库存与分配 |
| nova | compute | `http://192.168.43.5:8774/v2.1` | RegionOne | public、internal、admin | 实例生命周期、规格、密钥对、配额 |
| neutron | network | `http://192.168.43.5:9696` | RegionOne | public、internal、admin | 网络、子网、端口、路由、浮动 IP |

表 7-3 本项目服务目录与端点配置

服务目录与令牌作用域强绑定：未限定作用域的令牌不返回目录，项目作用域与域作用域的令牌才返回。因此，一个常见的排错误区是“拿着未限定作用域的令牌去访问 Nova”，此时客户端根本不会得到 compute 端点，只能报出“未找到端点”而不是“无权限”。正确地使用目录有两个要点：先确认令牌包含 catalog，再确认目录中目标服务的端点带有预期的接口类型、地址与区域。命令行中 `openstack catalog list` 与 `openstack endpoint list` 分别展示这两层信息，`openstack token issue -f json` 则可以直接观察令牌响应中的目录内容。

端点地址的拼接规则也值得留意。Nova 的端点通常以 `/v2.1` 结尾，而项目级资源需要访问 `/v2.1/{project_id}/servers`，客户端必须在端点后追加项目 ID；Neutron 的端点一般不包含版本前缀，客户端需要补上 `/v2.0`；Glance 的端点不包含版本，镜像接口使用 `/v2/images`；Placement 的端点直接以 `/resource_providers` 等路径访问。CloudOps 的 `_call()` 正是按这一规则对 compute 与 network 两类服务做了路径补齐，其他服务则直接拼接路径。若在自建客户端时漏掉这些前缀，通常会得到 404 或 400，而不是认证错误，排查时应当优先核对最终请求的完整 URL。

## 7.6 服务账号与令牌校验：请求如何被授权

OpenStack 中的每个服务既是令牌校验者，也是令牌持有者。作为校验者，它需要判断调用方是谁、拥有哪些角色；作为持有者，它在处理请求过程中需要调用其他服务（例如 nova-compute 调用 Glance 下载镜像、nova-scheduler 调用 Placement 查询候选、nova-compute 调用 Neutron 创建端口），因此也必须拥有自己的身份。这正是本项目在 `service` 项目中创建 glance、placement、nova、neutron 四个用户，并统一授予 `admin` 角色的原因。

服务账号的工作方式由各配置文件中的 `[keystone_authtoken]` 段驱动。以 Glance 为例，`www_authenticate_uri` 指向 Keystone 的 5000 端口，用于校验调用方提交的令牌；`auth_url` 同样指向 Keystone，用于 Glance 以自身账号密码换取令牌；`username = glance`、`project_name = service`、`project_domain_name = Default`、`user_domain_name = Default`、`auth_type = password` 描述了服务账号的认证参数；`memcached_servers` 指定校验结果的缓存位置。`www_authenticate_uri` 与 `auth_url` 的区别是初学者最容易混淆的地方：前者是“我用来验证别人令牌的地址”，后者是“我用来给自己换令牌的地址”。

各服务都通过 `keystonemiddleware` 的 auth_token 中间件完成令牌校验。中间件从请求头取出客户端令牌，连同中间件自身持有的服务令牌一起提交给 Keystone 的校验接口；校验成功后，Keystone 返回令牌对应的用户、项目与角色，中间件把这些信息写入 WSGI 请求环境变量（如用户 ID、项目 ID、角色列表），后续的策略引擎再依据这些变量与服务的策略文件判断动作是否被允许。校验结果按令牌缓存到 Memcached，缓存键通常是令牌的摘要，缓存有效期取令牌剩余有效期与配置上限中的较小值，因此高频调用不会让 Keystone 成为瓶颈。

```text
 客户端（CLI / Horizon / CloudOps）
   │  X-Auth-Token: <Fernet 令牌>
   ▼
 服务 API（Nova / Neutron / Glance / Placement）
   │  keystonemiddleware.auth_token：
   │   ① 取请求头令牌，查 Memcached 校验缓存
   │   ② 未命中 → GET {www_authenticate_uri}/v3/auth/tokens
   │      （同时携带中间件自身的服务令牌）
   ▼
 Keystone :5000 ──► 用本地 Fernet 密钥解密验签 → 查库补全角色/项目/目录
   │   ③ 返回令牌元数据（用户、项目、角色、过期时间）
   │   ④ 中间件注入 X-User-Id / X-Project-Id / X-Roles 到请求环境
   ▼
 策略引擎（policy.yaml）：角色 + 动作 + 目标项目 → 允许 / 403
   │
   ▼
 服务内部逻辑：校验请求体 → 读写自身数据库 → 投递 RPC 或调用下游服务
   │  下游调用（如 nova-compute → Glance）：以自身服务账号换取令牌后发起
   ▼
 其他服务 API
```

图 7-1 令牌校验与授权决策流程

图中的授权决策一步，需要结合各服务的策略文件理解。策略文件以“动作: 规则”的形式描述哪些角色可以执行哪些操作，例如创建实例、删除网络、上传镜像都对应独立的动作名称。策略规则通常包含角色判断、目标项目判断与属性判断，管理员可以在策略中表达“仅 admin 角色可删除实例”“仅项目成员可读取自有镜像”等要求。这一层的修改会影响所有服务，风险较高，本项目保持默认策略；在生产环境中若需要精细化权限，应通过 `policy.yaml` 覆盖而非直接修改默认策略文件。

服务账号的引入也带来一个容易被忽视的风险：由于四个服务账号都在 `service` 项目上拥有 `admin` 角色，一旦某个服务的配置文件泄露，攻击者就获得了一个具备管理员权限的账号。因此，服务配置文件必须设置为仅服务用户可读（本项目统一采用 `chown root:<service>` 与 `chmod 640`），并且服务账号的密码应与管理员密码区分管理；生产环境中还可以结合应用凭据为每个服务签发受限凭据，进一步缩小泄露后的影响范围。

## 7.7 多租户隔离模型与 CloudOps 的工程实践

多租户隔离在 OpenStack 中不是单一机制，而是由多个层次叠加而成。身份层用项目划分资源边界，令牌中的项目 ID 决定请求可见的资源集合；资源层在每个资源上记录 `project_id`，实例、镜像、网络、端口、浮动 IP 都归属于某个项目；配额层以项目为单位限制资源总量；策略层通过角色与策略规则控制谁能在哪些项目上执行什么动作；网络层则通过租户网络、路由与安全组实现数据面的隔离。理解这一叠加结构，才能准确回答“为什么两个项目互相看不到对方的实例”“为什么管理员能看到全部实例”这类问题。

本项目存在三类访问模式。第一种是管理员在 `admin` 项目中执行日常运维，通过命令行与 Horizon 直接操作；第二种是业务项目 `mm-2`，三台 Kubernetes 节点虚拟机由 `deploy-k8s-openstack.sh` 在脚本中切换 `OS_PROJECT_NAME=mm-2` 后创建，实例资源归属于该项目；第三种是 CloudOps 云管平台，它以配置中指定的管理员凭据访问多个项目，在页面上展示“全部项目”的实例，并在创建实例时允许选择目标项目。第三种模式对身份处理提出了额外要求：同一个平台要同时持有多个项目的令牌，并正确处理某个项目不可访问的情况。

CloudOps 的 Solution 是按项目缓存令牌。`os_client.py` 中的 `_cache` 以项目名为键，保存每个项目的令牌、目录与项目 ID；`servers()` 在需要时按项目获取令牌并调用 `/servers/detail?all_tenants=1`，默认使用配置中的项目；`server_action()`、`vnc_console()` 等方法接受项目参数，从而对指定项目的实例执行操作；`floatingips_all()` 则遍历全部项目，对每个项目分别获取令牌查询浮动 IP，再按 ID 去重合并结果。这种设计避免了“用一个项目令牌查询全部项目”在权限模型上的含糊之处，也让无权限的项目可以在调用时被自然跳过。

项目可用性的探测同样体现了多租户隔离。`projects()` 方法在列出项目后，对每个项目尝试调用一次 `_auth(项目名)`，成功则标记为可访问，失败则标记为不可访问；结果缓存 60 秒。这样，前端在展示项目下拉框时可以区分“存在但当前账号无权访问”与“网络或凭据错误”两种情况。当某个项目的认证失败返回 401 时，CloudOps 的 `_os_error()` 会把原始英文错误翻译为“Keystone 认证失败：当前账号无权访问该项目，请选择其他项目”，把底层细节转换成可操作的提示，这是云管平台封装 OpenStack 错误信息的一个良好示例。

| 访问场景 | 令牌作用域 | 可见资源范围 | 本项目实现路径 |
|---|---|---|---|
| 管理员运维 | `admin` 项目 | `admin` 项目内资源，配合 `--all-projects` 可查看全部 | `/root/admin-openrc` 与命令行 |
| 业务项目部署 | `mm-2` 项目 | `mm-2` 项目内资源 | `deploy-k8s-openstack.sh` 切换项目环境变量 |
| 云管平台列表 | 按项目分别获取 | 逐个项目的并集，无权限项目自动跳过 | `os_client.servers()` 与 `_auth()` 缓存 |
| 云管平台跨项目浮动 IP | 按项目分别获取 | 各项目浮动 IP 合并去重 | `os_client.floatingips_all()` |
| 项目配额查询 | 目标项目 | 该项目 Nova 配额与 Neutron 配额 | `/api/iaas/quotas?project=mm-2` |

表 7-4 本项目多租户访问模式与令牌作用域

从工程实践角度看，多项目令牌缓存需要处理三类边界情况。其一是令牌生命周期管理：缓存过期后必须重新认证，且要避免并发情况下的“惊群”——多个线程同时发现缓存失效并各自发起认证；本项目通过加锁与指纹校验保证同一项目只认证一次。其二是配置热更新：当管理员在配置中心修改 Keystone 地址或凭据后，旧令牌仍然在内存缓存中有效，必须显式调用 `flush()` 清空，否则会出现“配置已改、行为未变”的假象。其三是错误语义的保留：把 401 归类为权限问题、把连接失败归类为地址或网络问题，分别映射为不同的提示，避免把所有失败都提示为“认证失败”。

## 7.8 常见故障排查与安全加固

Keystone 相关的故障在表现形式上高度相似——大多是 401 未授权、403 禁止访问，或者命令行卡住后报超时——但根因可能分布在凭据、作用域、服务目录、令牌密钥、缓存与时钟六个不同的位置。有效的排查方法是按“先认证后授权、先本机后跨服务”的顺序分段验证：先用 `openstack token issue` 确认能否签发令牌，再用 `openstack catalog list` 确认服务目录，接着访问具体服务的 API，最后检查目标资源所属项目与角色分配。

| 现象 | 可能原因 | 排查方法 |
|---|---|---|
| 所有命令同时报 401 | Keystone 不可用、httpd 未运行、数据库连接失败 | `systemctl status httpd`、`tail /var/log/keystone/keystone.log`、检查 `mysql+pymysql` 连接串 |
| 单个项目报 401，其他项目正常 | 账号在该项目上没有角色分配，或项目名、域名拼写错误 | `openstack role assignment list --names --user <user> --project <project>` |
| 提示“未找到服务目录中的端点” | 服务未登记、端点缺失、存在重复服务 | `openstack service list`、`openstack endpoint list`、清理无端点的重复服务 |
| 仅某个服务连接报认证失败 | 该服务的 `[keystone_authtoken]` 中服务账号密码与 Keystone 不一致 | 核对 `username`、`project_name`、密码；检查 `/var/log/<service>/` |
| 令牌偶发失效、多机行为不一致 | 各节点 Fernet 密钥仓库不同步、时钟偏差过大 | 比对 `/etc/keystone/fernet-keys/` 内容、检查时间同步 |
| 登录后提示区域无效或目录为空 | 令牌未限定作用域、Horizon 缺少可用区域配置、目录未返回 | 检查 `openstack token issue -f json` 的 catalog 与区域配置 |
| 修改密码后旧 CLI 会话立即失效 | 令牌撤销事件生效、或缓存中的令牌被判定失效 | 重新 `source` 凭据文件；等待缓存过期或清理 Memcached |

表 7-5 Keystone 常见故障与排查方法

在排查手段上，日志是第一手证据。Keystone 日志位于 `/var/log/keystone/keystone.log`，认证失败通常会记录请求路径、客户端地址与失败原因（凭据错误、令牌过期、令牌无效、角色不足等）。各服务侧的日志则会记录中间件校验令牌失败的原因，例如 `www_authenticate_uri` 不可达导致的连接错误。Memcached 是第二手证据：如果怀疑缓存导致的“改了权限不生效”，可以临时重启 Memcached 验证行为是否恢复，但生产环境应优先通过正确的缓存失效路径解决，而不是依赖重启。

```bash
# 认证链路分段排查（示例）
export OS_AUTH_URL=http://192.168.43.5:5000/v3
export OS_IDENTITY_API_VERSION=3
openstack --os-username admin --os-password '<ADMIN_PASSWORD>' \
  --os-user-domain-name Default --os-project-name admin \
  --os-project-domain-name Default token issue          # 1. 能否签发项目作用域令牌
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.43.5:5000/v3   # 2. 5000 端口是否响应
openstack role assignment list --names --project service               # 3. 服务账号角色
openstack endpoint list -f value -c 'Service Name' -c Interface -c URL # 4. 端点完整性
rabbitmqctl list_queues name messages consumers                         # 5. 消息是否堆积
```

安全加固应覆盖凭据、令牌、传输、权限与审计五个方面。凭据方面，管理员与所有用户都应使用高强度随机密码，避免在脚本、镜像或文档中明文保存；Keystone 提供 `[security_compliance]` 配置段，可设置密码复杂度正则、密码过期天数、禁止复用最近若干次密码、登录失败锁定次数与锁定时长等策略，生产环境应当启用。本项目通过 `/root/admin-openrc`（权限 600）集中管理管理员环境变量，并通过 `/etc/profile.d/openstack-admin.sh`、`/root/.bashrc` 与 `/etc/environment` 中的 `BASH_ENV` 三层机制自动加载，其安全性完全依赖文件权限，任何扩大可读范围的操作都应被禁止。

令牌方面，应把有效期设置在安全与性能的平衡点，避免长期有效的令牌；定期轮换 Fernet 密钥并保护密钥仓库；不再需要时使用 `openstack token revoke` 撤销令牌；对已泄露的账号及时禁用，而非只重置密码。传输方面，本项目的 API 均以 HTTP 明文监听在管理地址上，仅适用于隔离实验环境；生产环境应在 httpd 上配置 TLS 证书终止，把 5000、8774、9696、9292、8778 等端口收敛到内网或经反向代理统一暴露，并配置防火墙仅放行必要来源。权限方面，服务账号只用于服务自身调用，不应用于人工运维；四个服务账号在 `service` 项目上拥有 `admin` 角色是社区默认做法，若需更严格的最小权限，可结合策略文件为服务账号限定动作范围；不在使用的用户、项目与角色应及时清理。审计方面，应关注 Keystone 日志中的认证失败事件与权限变更事件，并结合 CloudOps 的审计日志（记录用户、动作、目标与时间）形成完整的操作追溯链。

本项目实验环境为“能跑通”采取了若干放宽配置：SELinux 为 permissive，firewalld 处于关闭状态，安全组规则仅做 API 层记录而不做流量过滤。这些配置在隔离实验环境中可以接受，但不应作为生产基线；生产环境需要恢复 SELinux 的策略模式、按端口逐条放行防火墙、启用真正的安全组驱动，并对所有组件之间的通信启用 TLS 与可信证书。

## 本章小结

本章围绕“身份—令牌—授权—隔离”四个关键词展开。首先说明了 Keystone 的定位与 API 演进，指出 Identity API v3 以域为命名空间、以项目为资源与配额边界、以令牌作用域显式表达授权范围；随后解析了 Domain、Project、User、Role 与 Role Assignment 五个对象的关系，并结合本项目的 `Default` 域、`admin`、`service`、`mm-2` 三个项目以及 `glance`、`placement`、`nova`、`neutron` 四个服务账号给出了直观对照。在令牌部分，说明了 v3 认证请求的结构、`X-Subject-Token` 响应头的语义、四种作用域及其是否返回服务目录，并深入 Fernet 令牌的格式、密钥仓库、解密验签流程、密钥轮换与安全边界。在授权部分，通过图 7-1 展示了 auth_token 中间件、Memcached 缓存、策略引擎与服务账号之间的协作关系，解释了服务目录与端点地址拼接规则。最后结合 CloudOps 的按项目令牌缓存、项目可访问性探测、错误语义映射与配置指纹失效机制，给出了多租户隔离的工程实现方法，并总结了六类常见故障的排查路径与五个方面的安全加固建议。

## 思考与实践

1. 解释为什么 `www_authenticate_uri` 与 `auth_url` 都需要配置，且不能简单合并为同一个地址。如果只配置了前者，Glance 调用 Nova 或 Keystone 时会出现什么问题？
2. 某用户报告“登录后看不到任何实例”，但其账号在 `mm-2` 项目中确实创建过实例。请列出至少四种可能原因（涉及令牌作用域、角色分配、项目选择、缓存过期），并给出对应的验证命令。
3. 结合 Fernet 令牌的校验流程，说明为什么在三个控制节点组成的生产集群中，只要有一个节点的密钥仓库落后一轮轮换就会出现间歇性 401；如果 `max_active_keys` 设置为 3，令牌有效期 3600 秒，轮换周期应如何设计才安全？
4. 实践：在实验环境中用 `openstack token issue -f json` 观察令牌响应，记录 `catalog` 中 compute 服务的端点地址；然后用未限定作用域的认证方式（去掉 `auth.scope`）签发令牌，比较两次响应的差异并解释原因。
5. 实践：阅读 `platform/backend/os_client.py` 中的 `_auth()`、`projects()` 与 `_endpoint()`，说明若把 Keystone 的令牌有效期改为 86400 秒，CloudOps 的行为会出现什么偏差；再说明如何用三行代码修复这个问题。

