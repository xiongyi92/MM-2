# 第 13 章 Horizon 控制台与 Web 入口

> 所属篇章：第二篇 OpenStack 基础设施层（第 6–15 章）

## 本章导读

前面几章分别讨论了 OpenStack 的计算、网络与镜像能力，但这些能力最终要以"人可以使用"的形式呈现：管理员需要看到实例列表、上传镜像、调整安全组，租户需要自助创建网络与浮动 IP，开发者需要打开实例的 VNC 控制台。Horizon（openEuler 包名为 `openstack-dashboard`，本项目版本 23.1.0）正是 OpenStack 的官方 Web 控制台，它以 Django 应用的形式运行在 Apache httpd 的 WSGI 容器中，通过 Keystone 完成登录认证，再以登录用户持有的 Token 调用 Nova、Neutron、Glance、Placement 等服务的 REST API。理解 Horizon 的架构，实际上是在理解"浏览器会话—Keystone Token—后端 API"这条完整的委托链。

本章的另一个重点是"Web 入口"。在单机 All-in-One 环境中，同一台主机同时运行多个 Web 服务：Horizon 的 `/dashboard` 与 Keystone 的 5000 端口、Placement 的 8778 端口都由同一个 `httpd` 进程承载；noVNC 代理监听 6080；监控栈的 Prometheus、Alertmanager、Grafana 分别监听 9090、9093、3000；Kubernetes Dashboard 通过 NodePort 30443 暴露；CloudOps 云管平台通过 NodePort 30888 暴露。这些入口有的直接绑定在主机上，有的位于虚拟机内部再由主机的 `fip-nat.sh` 做端口映射，理解它们的差异与访问链路，是运维与故障排查的基本功。

**学习目标**

1. 理解 Horizon 的 Django 架构、模块划分与配置体系，掌握 `local_settings` 中与认证、会话、网络相关的关键配置项。
2. 掌握 Django 会话与 Keystone 的集成机制，理解 Token 获取、会话存储到 Memcached、CSRF 校验与 `AVAILABLE_REGIONS` 的作用。
3. 理解 Apache httpd 与 mod_wsgi 承载 Horizon、Keystone、Placement 的方式，掌握 `LimitRequestBody` 与 `WSGIChunkedRequest` 解决大文件上传 413 的原理。
4. 掌握本项目全部 Web 入口的端口、协议与访问链路，能够对比直接访问、浮动 IP 访问与主机端口映射三种方式。
5. 理解本项目未使用 Nginx 而由 httpd 与 K8s Service/NodePort 承担入口转发的原因，并能够给出引入 Nginx 反向代理的扩展设计方案。
6. 掌握 Horizon 静态资源编译流程与字体缺失、图标空白、缓存残留等故障的修复方法。
7. 能够定位登录失败、区域下拉异常、CSRF 拒绝、会话丢失、502 等入口层问题，并对比 CloudOps 平台的 Web 入口实现。

**关键词**：Horizon；Django；openstack_auth；WSGI；mod_wsgi；httpd；会话；Memcached；CSRF；静态资源；noVNC；反向代理；NodePort；CloudOps

## 13.1 Horizon 的架构与模块体系

### 13.1.1 从 Django 应用到 OpenStack 控制台

Horizon 本质上是一个 Django 项目，遵循经典的 MTV（Model–Template–View，模型—模板—视图）组织方式：`openstack_dashboard` 是主应用，负责 URL 路由、设置加载与基础模板；各功能模块以 dashboard 的形式组织在 `openstack_dashboard/dashboards/` 目录下，包括面向租户的 `project`、面向管理员的 `admin`、身份管理 `identity` 与设置 `settings`；每个 dashboard 下又由若干 panel（面板）组成，panel 内有 tab（标签页）与表格、表单、视图片段；与 OpenStack 各服务交互的逻辑则集中在 `openstack_dashboard/api/` 下的客户端封装中，它们通过 `keystoneauth1` 组装会话，再调用各服务的 REST API。这一结构与 Neutron、Nova 的"API 优先"设计相匹配：Horizon 不直接读写任何数据库，所有操作都是"以当前登录用户的 Token 调用后端 API"，因此权限判定、配额检查与审计留痕都由 OpenStack 各服务自身完成，Horizon 只负责呈现与提交。在界面层面，面向租户的 `project` 面板提供"概览、计算、网络、对象存储、编排"等日常自助入口，面向管理员的 `admin` 面板额外提供"系统、实例、卷、网络、身份"等跨项目视图，`identity` 面板用于管理用户、项目与角色。管理员与普通租户看到的菜单差异并不来自 Horizon 自身的权限表，而是由登录 Token 所携带的角色与 Keystone 返回的可用服务目录动态生成的：若某个服务未在 Keystone 注册或用户角色不具备对应权限，相应菜单会隐藏或点击后返回 403/404。理解这一点，能帮助运维人员在"某个菜单消失"时优先去检查 `openstack service list`、`openstack endpoint list` 与用户的角色绑定，而不是怀疑控制台模板损坏。

在运行形态上，Horizon 并不是一个长期驻留的独立守护进程，而是由 `httpd` 通过 mod_wsgi 加载的 WSGI 应用。`httpd` 的 `WSGIDaemonProcess` 启动若干守护进程，`WSGIProcessGroup horizon` 指定该虚拟主机的请求由这组进程处理。这一选择的好处是复用 Apache 成熟的连接管理、静态文件服务与日志体系；代价是配置与静态资源都更加"贴近系统包"，任何模板语法或 CSS 编译错误都会直接导致 httpd 启动失败或 502，这一点在本项目的部署过程中得到了充分印证。

### 13.1.2 配置的分层与覆盖

Horizon 的配置来自三个层次：Django 的默认设置、`openstack_dashboard/settings.py` 中的包级设置、以及 `/etc/openstack-dashboard/local_settings`（以及可选的 `local_settings.d/` 目录）中的站点设置。项目采用的是"末尾追加、幂等检测"的方式：部署脚本先备份原文件，再用 `grep` 判断是否已写入标记 `openEuler all-in-one overrides`，若未写入则以 heredoc 追加一段覆盖配置。这种做法避免了依赖 `crudini` 等工具（openEuler 24.03 的仓库中并无该包），也保证重复执行不会产生重复段落。以下列出本项目实际写入的关键配置及其作用：

| 配置项 | 本项目取值 | 作用与影响 |
|---|---|---|
| `DEBUG` | `False` | 关闭调试页面，避免泄露内部堆栈与配置 |
| `ALLOWED_HOSTS` | `["*"]` | 允许以 IP 或域名访问；实验环境取值宽松，生产应限定主机名 |
| `WEBROOT` | `"/dashboard/"` | 控制台挂载路径，所有 URL 以 `/dashboard/` 为前缀 |
| `TIME_ZONE` / `USE_TZ` | `"Asia/Shanghai"` / `True` | 页面时间统一按东八区显示，存储仍使用 UTC |
| `OPENSTACK_HOST` | `"192.168.43.5"` | 默认主机地址，部分 URL 生成逻辑会引用 |
| `OPENSTACK_KEYSTONE_URL` | `"http://192.168.43.5:5000/v3"` | 登录时向 Keystone v3 发起认证的目标地址 |
| `OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT` | `False` | 登录表单不显示域输入框，固定使用默认域 `Default` |
| `OPENSTACK_API_VERSIONS` | `identity:3, image:2, volume:3, compute:2` | 指定各服务 API 版本，`image:2` 与 Glance v2 匹配 |
| `OPENSTACK_KEYSTONE_DEFAULT_DOMAIN` | `"Default"` | 登录与创建资源时的默认域 |
| `OPENSTACK_KEYSTONE_DEFAULT_ROLE` | `"member"` | 向项目添加用户时的默认角色 |
| `AVAILABLE_REGIONS` | `[(OPENSTACK_KEYSTONE_URL, "RegionOne")]` | 登录页区域下拉的数据来源，缺失会报 `Invalid region None` |
| `SESSION_ENGINE` | `django.contrib.sessions.backends.cache` | 会话保存在缓存后端而非数据库 |
| `CACHES.default` | `PyMemcacheCache` → `192.168.43.5:11211` | 会话与部分缓存写入 Memcached |
| `OPENSTACK_NEUTRON_NETWORK` | 启用 router/quotas，关闭 HA/DVR/LB/FW/VPN | 控制界面中显示哪些网络功能入口 |
| `SESSION_COOKIE_SECURE` / `CSRF_COOKIE_SECURE` | `False` / `False` | 允许在 HTTP 下工作；改为 HTTPS 后应置为 `True` |

其中 `OPENSTACK_NEUTRON_NETWORK` 的取值与本项目的 Neutron 配置一一对应：由于本项目只启用了 `router` 服务插件，未部署 LBaaS、FWaaS、VPNaaS，也没有配置 HA 路由器与 DVR，所以相应开关全部为 `False`，避免界面展示"点了会报错"的功能。这是"界面能力必须与实际后端能力对齐"的一个好例子：控制台不是独立产品，它的每个按钮背后都对应一个真实的服务端能力，配置漂移会让用户看到无法使用甚至报错的功能。

## 13.2 Django 会话与 Keystone 集成

### 13.2.1 登录流程与 Token 委托链

用户在 `/dashboard/auth/login/` 页面提交用户名、密码与区域后，请求进入 Horizon 的登录视图，由 `openstack_auth` 插件向 Keystone 的 `/v3/auth/tokens` 接口发起认证。认证请求中包含用户域、项目域、项目名、用户名与密码；Keystone 校验通过后返回一个 Fernet Token 以及服务目录（catalog）。Horizon 从服务目录中解析出各服务的 endpoint，初始化 `keystoneauth1` 的会话对象，并把 Token、用户信息、项目信息、区域等写入 Django 会话。此后浏览器发出的每个请求只需携带会话 Cookie，Horizon 从会话中取出 Token，再代表用户调用 Nova、Neutron 等 API。由于 Keystone 签发的 Fernet Token 携带了完整的身份声明且由本地密钥签名，各 API 服务收到 `X-Auth-Token` 后可以直接在本地或借助 Memcached 缓存完成校验，不必每次回查数据库，这就是第 11 章所述"每个服务都回调 Keystone 校验"背后的性能基础。

这种"会话保存 Token"的模型有两个重要的行为特征。第一，Token 有过期时间（本项目沿用默认设置），过期后 Horizon 会用会话中的凭据重新申请 Token，或引导用户重新登录；如果 Keystone 不可达或用户凭据被修改，用户会在下一个操作时被重定向回登录页，表现为"突然退出"。第二，Horizon 的所有操作都以"当前用户"身份执行，因此管理员在 Horizon 中看到的是管理员项目（`admin`）下的资源，要查看其他项目的资源需要切换项目或使用管理员面板；这与 CLI 中使用 `admin-openrc` 的行为一致，也是"跨项目实例列表"在 CloudOps 中另行实现的原因。此外，Horizon 的 Token 过期与续期行为还会受到部署脚本中 `chronyd` 时间同步状态的影响：Keystone 的 Fernet Token 带有签发与过期时间戳，若主机时钟漂移过大，可能出现"刚登录就被判定过期"或"Token 校验失败"的现象，因此 `timedatectl`、`chronyc tracking` 与 `journalctl -u chronyd` 应纳入登录类故障的常规检查项；在虚拟机环境中，宿主机挂起后恢复导致时钟跳变是这类问题的常见诱因。

### 13.2.2 会话存储与 Memcached

本项目把 `SESSION_ENGINE` 设置为 `django.contrib.sessions.backends.cache`，并把默认缓存后端指向 `192.168.43.5:11211` 的 Memcached（`PyMemcacheCache`）。这一选择的直接原因是：Horizon 运行在多个 WSGI 守护进程之中，若使用 Django 默认的数据库或文件会话，多个进程之间的会话共享需要额外协调，而公共缓存天然支持多进程共享，同时 Memcached 也是 Keystone Token 校验缓存的同一实例，减少了组件数量。代价是 Memcached 成为会话链路的单点：Memcached 重启或内存被清空后，所有已登录会话都会失效，用户需要重新登录；Memcached 不可达时，登录请求会在写入会话阶段报错，页面可能直接返回 500 或停留在登录页。排查"能打开登录页但登录后立刻跳回登录页"的问题时，`systemctl status memcached`、`ss -lntp | grep 11211` 与 `/var/log/httpd/openstack-dashboard-error_log` 是三个必查点。

`SESSION_COOKIE_SECURE`、`CSRF_COOKIE_SECURE` 与 `CSRF_COOKIE_HTTPONLY` 在本项目中均为 `False`。这是为了在纯 HTTP 的访问方式（`http://192.168.43.5/dashboard`）下让 Cookie 能够正常下发与回传：若把 `SESSION_COOKIE_SECURE` 设为 `True` 而仍通过 HTTP 访问，浏览器不会在非安全连接中回传会话 Cookie，用户将表现为"登录成功但瞬间退出"。这一配置与前文 Keystone 的 HTTP 端点、后文第 15 章的 TLS 改造构成一条完整的约束链：只有在前面加上 HTTPS 之后，才应把这两个开关改为 `True`。

### 13.2.3 CSRF 与登录表单

Django 的跨站请求伪造（CSRF）保护要求所有 POST 请求携带令牌。登录页在渲染时会在表单中嵌入隐藏字段 `csrfmiddlewaretoken`，并下发对应 Cookie；提交时两者必须匹配。本项目验证脚本 `scripts/09-verify.sh` 正是按这一机制模拟登录：先用 `curl -c cookiejar` 访问 `/dashboard/auth/login/` 取得 CSRF 令牌，再带 `-b/-c` 复用 Cookie、带 `-e` 设置 Referer、以表单方式 POST 提交 `csrfmiddlewaretoken`、`username`、`password`、`region` 四个字段，最后检查返回页面是否包含控制台内容。区域字段提交的是 `RegionOne`，与 `AVAILABLE_REGIONS` 中的定义一致。该脚本的存在说明：即便不使用浏览器，只要遵循会话与 CSRF 规则，也可以对 Horizon 进行自动化健康检查，这对于部署后的回归验证与入口层监控都很有价值。

## 13.3 Apache httpd 与 WSGI 承载

### 13.3.1 一个 httpd 承载三个 WSGI 应用

本项目只运行一个 `httpd` 实例（2.4.58），却同时承载了三个 OpenStack Web 应用：Horizon 通过 80 端口下的 `/dashboard/` 路径访问，Keystone 通过 `Listen 5000` 独立端口访问，Placement 通过 8778 端口访问。三者的配置均以片段文件的形式放在 `/etc/httpd/conf.d/` 下：Keystone 的配置由 `/usr/share/keystone/wsgi-keystone.conf` 复制而来，命名 `wsgi-keystone.conf`，其中包含 `Listen 5000`、`WSGIDaemonProcess keystone` 与指向 Keystone WSGI 入口的 `WSGIScriptAlias`；Horizon 的配置由 `openstack-dashboard` 包提供，命名 `openstack-dashboard.conf`，内含 `WSGIScriptAlias /dashboard`、`WSGIDaemonProcess horizon` 与 `WSGIProcessGroup horizon`；Placement 的配置同样由 `openstack-placement-api` 包安装。多个 WSGI 应用共享同一个 httpd 进程组，互不干扰，各自以独立的系统用户运行守护进程，这是 openEuler 上 OpenStack 采用 RPM 原生安装的典型形态。

| 承载应用 | 监听 | 配置来源 | 关键指令 | 日志 |
|---|---|---|---|---|
| Horizon | `80`，路径 `/dashboard/` | `/etc/httpd/conf.d/openstack-dashboard.conf` | `WSGIScriptAlias`、`WSGIProcessGroup horizon`、`LimitRequestBody 0`、`WSGIChunkedRequest On` | `openstack-dashboard-access_log` / `openstack-dashboard-error_log` |
| Keystone | `5000` | `/etc/httpd/conf.d/wsgi-keystone.conf`（复制自 `/usr/share/keystone/wsgi-keystone.conf`） | `Listen 5000`、`WSGIDaemonProcess keystone` | `keystone_wsgi_main_access_log` / `keystone_wsgi_main_error_log`（以发行版默认命名为准） |
| Placement | `8778` | 由 `openstack-placement-api` 包安装的 WSGI 配置片段 | `Listen 8778`、`WSGIProcessGroup placement` | `/var/log/placement/` 与 httpd 错误日志 |

### 13.3.2 大文件上传与请求体限制

Horizon 的镜像上传功能默认把浏览器选择的文件通过 POST 请求提交到后端视图，再由后端转发给 Glance。Apache 对请求体大小有一项默认限制（`LimitRequestBody`，许多发行版默认值为 1 GiB 左右），超过限制的请求会被直接以 HTTP 413 拒绝，请求根本不会进入 Python 应用。本项目在首次上传较大镜像时即遇到该问题，而 Horizon 的前端错误处理没有把 413 正确呈现，导致浏览器控制台最终显示的是 `TypeError: Cannot read properties of undefined (reading 'data')` 这类与真实原因无关的脚本错误。定位该问题的关键证据来自 `openstack-dashboard-access_log` 中目的路径为 `/dashboard/api/glance/images/` 的 `413` 响应记录。

修复方式是在 `openstack-dashboard.conf` 中放开请求体限制并启用分块传输：部署脚本在 `WSGIProcessGroup horizon` 指令之后插入 `LimitRequestBody 0` 与 `WSGIChunkedRequest On`，前者把请求体上限设为无限制，后者允许使用 `Transfer-Encoding: chunked` 的流式上传，从而避免浏览器或代理层为整包分配内存。这一改动与第 14 章"镜像上传失败"的排障条目直接对应，也提示了一个更普遍的工程原则：当 Web 应用报出看似"前端 Bug"的错误时，应先看 Web 服务器的访问日志与状态码，再判断是否是应用层问题。

### 13.3.3 进程模型与配置核验

`httpd` 的全局配置位于 `/etc/httpd/conf/httpd.conf`，其中 `IncludeOptional conf.d/*.conf` 使上述片段生效。核验配置是否被正确加载，可使用 `httpd -S`（查看虚拟主机与监听配置）与 `httpd -M`（查看已加载模块，确认 `wsgi_module`、`alias_module`、`dir_module` 等存在）；核验端口占用可使用 `ss -lntp | grep httpd` 或 `ss -lntp | grep -E ':(80|5000|8778)'`。由于 mod_wsgi 的守护进程在 httpd 重启时才重新加载 Python 代码与配置，任何对 `local_settings` 的修改都必须执行 `systemctl restart httpd` 才能生效；而仅修改静态模板或 CSS 时，若启用了 `collectstatic` 与 `compress` 的产物，则还需要重新编译并重启。与之相对，`systemctl reload httpd` 只是平滑重载配置，对于某些 WSGI 守护进程参数与模块级配置并不充分，因此本项目的部署脚本统一使用 `systemctl restart httpd`，并在重启后轮询 `/dashboard/auth/login/` 直到返回 200 才继续。对于"修改配置后 httpd 起不来"的情况，建议按"先校验、再重启、后验证"的顺序处理：执行 `httpd -t` 做语法检查并观察输出，若语法无误再看 `journalctl -u httpd -n 80` 中的启动错误；重启完成后用 `ss -lntp | grep -E ':(80|5000|8778)'` 确认三个端口都已监听，最后用 `curl` 请求登录页确认返回 200。若 `httpd -t` 通过但端口未全部监听，多因某个 `<VirtualHost>` 或 `Listen` 指令与已有服务冲突，可借助 `httpd -S` 查看实际生效的监听与虚拟主机列表，再逐个排查。

## 13.4 访问入口与端口规划

### 13.4.1 全部 Web 入口清单

把本平台所有面向浏览器的入口汇总起来，可以清晰看到"控制面入口"与"平台入口"的分层关系。

| 入口 | 地址 | 协议 | 认证方式 | 承载者 | 备注 |
|---|---|---|---|---|---|
| Horizon 控制台 | `http://192.168.43.5/dashboard` | HTTP/80 | Keystone 用户名密码 + 会话 Cookie | httpd + mod_wsgi | 主控制台 |
| Keystone API | `http://192.168.43.5:5000/v3` | HTTP/5000 | Token | httpd + mod_wsgi | 认证与服务目录 |
| Placement API | `http://192.168.43.5:8778` | HTTP/8778 | Token | httpd + mod_wsgi | 资源库存 |
| noVNC 控制台 | `http://192.168.43.5:6080/vnc_auto.html` | HTTP/6080 | 一次性 Token | `openstack-nova-novncproxy` | Horizon 以 iframe 嵌入 |
| Prometheus | `http://192.168.43.5:9090` | HTTP/9090 | 无 | `prometheus.service` | 内网实验环境 |
| Alertmanager | `http://192.168.43.5:9093` | HTTP/9093 | 无 | `alertmanager.service` | 内网实验环境 |
| Grafana | `http://192.168.43.5:3000` | HTTP/3000 | 本地账号 | `grafana-server.service` | 仪表盘 |
| CloudOps 云管平台 | `http://192.168.43.5:30888` | HTTP/30888（映射） | 平台账号 + Bearer Token | K8s NodePort → Pod:8080 | 经 `fip-nat.sh` 映射到 `192.168.100.101:30888` |
| Kubernetes Dashboard | `https://192.168.43.5:30443` | HTTPS/30443（映射） | ServiceAccount Token | K8s NodePort → Dashboard Pod | 自签证书 |
| 测试应用 `web` | `http://192.168.43.5:30080` | HTTP/30080（映射） | 无 | K8s NodePort → nginx Pod | 演示用途 |

这张表揭示了一个分层事实：Horizon、Keystone、Placement、noVNC 与监控组件全部直接监听在主机 `192.168.43.5` 上，属于"主机层服务"，访问它们不需要经过端口映射；而 CloudOps、Kubernetes Dashboard 与测试应用运行在 OpenStack 虚拟机内部，其服务端口位于 `192.168.100.101`，必须由主机的 `fip-nat.sh` 把 `192.168.43.5:<端口>` DNAT 到虚拟机，管理机才能访问。这正是第 12 章所述"两层 NAT"在 Web 入口上的体现。由此可以归纳出三种访问方式及其适用场景：第一种是在主机本机（或经 SSH 登录到主机后）直接访问 `http://192.168.43.5/...` 或 `http://192.168.100.101:30888`，不经过任何端口映射，适合排障与内部操作；第二种是从管理机经管理网访问主机暴露的端口，由 `fip-nat.sh` 的 DNAT 规则转发到虚拟机内部或浮动 IP，这是日常使用方式；第三种是当某台服务的端口未做映射时，通过 `ssh -L <本地端口>:<目标地址>:<目标端口> root@192.168.43.5` 建立本地端口转发，绕开映射直接访问，适合临时调试而不想改动主机规则。三种方式的共同点是最终都落到主机的 IP 与端口上，因此入口排障的第一步永远是确认"主机端口是否处于监听或被映射"。

### 13.4.2 从浏览器到 Horizon 的请求路径

浏览器访问 Horizon 时，请求链路相对简单但包含两段关键依赖：

```text
浏览器 (管理机)
   │  GET http://192.168.43.5/dashboard/auth/login/
   ▼
主机 httpd :80  ──WSGIScriptAlias /dashboard──►  WSGI 守护进程 (horizon 组)
   │                                               │
   │  渲染登录模板（含 csrfmiddlewaretoken）          │ 会话读写
   ▼                                               ▼
浏览器（提交用户名/密码/区域）                 Memcached 192.168.43.5:11211
   │  POST /dashboard/auth/login/                 ▲
   ▼                                               │ 写入 Token 与项目信息
httpd ──► openstack_auth ──► Keystone http://192.168.43.5:5000/v3/auth/tokens
                                    │
                                    ▼
                         服务目录（Nova/Neutron/Glance/Placement）
                                    │
                                    ▼
                         登录成功，302 跳转至 /dashboard/project/overview/
```

在登录成功后，页面上的每个操作（例如创建实例）都会由 Horizon 后端以当前用户的 Token 调用对应服务的 API。由于 Keystone 使用 Fernet Token，Token 本身可以离线验签，各服务只需在需要时解析或借助 Memcached 缓存，因此这条链路的性能瓶颈通常不在 Keystone，而在后端 API 与数据库。这也解释了为什么在部署脚本的验收环节，`curl` 请求 `/dashboard/auth/login/` 返回 200 只是必要条件，还需要确认 Keystone 的 5000 端口可达、`openstack token issue` 能成功，Horizon 才能真正可用。

### 13.4.3 noVNC 与实例控制台

实例的图形控制台在 Horizon 中以 iframe 形式嵌入，其地址来自 `nova.conf` 的 `[vnc]` 段：`novncproxy_base_url = http://192.168.43.5:6080/vnc_auto.html`，`server_listen = 192.168.43.5`，`server_proxyclient_address = 192.168.43.5`。`openstack-nova-novncproxy` 服务扮演 WebSocket 到 VNC 的转换代理：Horizon 先向 Nova 申请一个带一次性 Token 的控制台 URL，浏览器打开该 URL 后，noVNC 前端通过 WebSocket 连接 6080 端口，代理再连接本机 `libvirt` 暴露的 VNC 端口（5900 起）。这说明控制台访问依赖三个环节同时正常：Nova 的 `os-console-auth-tokens` 接口可用、novncproxy 的 6080 端口可达、实例对应的 QEMU 进程的 VNC 监听正常。如果 Horizon 中点击"控制台"后 iframe 一直空白，通常应按这三步排查；如果 iframe 显示连接被拒绝，则多因 6080 端口被防火墙拦截或 `novncproxy_base_url` 中的地址不可从浏览器访问。本项目在 6080 端口上未使用 TLS，这也是第 15 章 TLS 改造中需要纳入的入口之一。需要注意的是，`novncproxy_base_url` 中的地址必须是"浏览器能够访问到的地址"而非"主机内部自认为的地址"：如果 Horizon 通过管理网的 `192.168.43.5` 访问，该地址就是正确的；若将来通过域名或反向代理访问 Horizon，则应把该 URL 同步改为浏览器可达的 HTTPS 地址，否则会出现"控制台页面能打开、iframe 却指向一个不可达地址"的隐蔽故障。

## 13.5 反向代理与 Nginx 的关系

### 13.5.1 本项目没有 Nginx：由 httpd 兼任入口

一个常见的疑问是："Horizon 前面是否需要 Nginx？"在本项目中答案是"没有部署 Nginx，也不需要为当前形态部署 Nginx"。原因在于 Apache httpd 已经同时承担了静态资源服务、WSGI 应用容器与虚拟主机路由三项职责：Horizon 的 `/dashboard/` 由 `WSGIScriptAlias` 与 `Alias` 指向静态目录，Keystone 与 Placement 则由独立的 `Listen` 端口承载。在这种形态下再引入 Nginx 作为前置代理，只是把"浏览器直连 httpd"变成"浏览器 → Nginx → httpd"，在没有 TLS 终止、统一域名、多后端分流等需求时属于纯增益有限、复杂度上升的改动。项目在安装依赖时明确使用 `python3-mod_wsgi` 与 `httpd`，并未安装 Nginx 包；Kubernetes 侧的入口同样没有部署 Ingress Controller，而是使用 Service 的 NodePort 直接暴露，由 kube-proxy 完成四层转发。需要区分的是，项目中确实出现了 `nginx:alpine` 镜像，但它仅作为 Kubernetes 示例应用 `web` 与部署流水线演示 `cloudops-demo` 的工作负载镜像，用于验证 NodePort 发布与滚动升级，并不承担任何入口代理职责；把"业务镜像中出现 nginx"与"平台部署了 Nginx 入口"混为一谈，是阅读架构图时常见的误解。

| 入口形态 | 本项目实现 | 优点 | 局限 |
|---|---|---|---|
| httpd + mod_wsgi | Horizon/Keystone/Placement 同进程组承载 | 组件少、包管理一体化、静态资源由 Apache 直接服务 | 三者共享进程组，模板或压缩错误会导致整体 502；无统一 TLS |
| K8s Service（NodePort） | CloudOps 30888、Dashboard 30443、应用 30080 | 无需额外组件，端口映射后即可访问 | 端口号不友好；无七层路由与主机名分流；无自动证书 |
| Nginx 反向代理 | 未部署 | 可做 TLS 终止、按路径/域名分流、限流与统一日志 | 引入新组件与配置面，需要额外证书管理 |
| Ingress Controller | 未部署（扩展建议见第 14 章） | 在 K8s 内提供基于主机名/路径的七层入口 | 需要 NodePort/LoadBalancer 或 HostNetwork，集群资源更紧张 |

### 13.5.2 引入 Nginx 的扩展设计（扩展建议）

当平台需要从实验环境走向长期运行，引入 Nginx 作为统一入口就具有明确收益：它可以在 443 端口终止 TLS，把 HTTP 请求 301 重定向到 HTTPS；可以按路径把 `/dashboard/` 转发到 `127.0.0.1:80`、把 `/vnc/` 转发到 `127.0.0.1:6080`、把 `/api/` 转发到 CloudOps 或监控组件；可以为不同组件设置不同的超时与请求体上限（例如镜像上传路径放宽 `client_max_body_size`）；还可以统一记录访问日志，便于审计。需要强调的是，这属于本书给出的扩展建议，而非当前项目的既有能力；若实施，应同步调整第 13.2 节提到的安全 Cookie 配置，并保持 `fip-nat` 与后端端口映射关系清晰。一个示意性的配置骨架如下（仅作参考，部署前需按实际证书路径与后端地址调整）：

```nginx
# 扩展建议：Nginx 统一入口（当前项目未部署，仅作改造参考）
server {
    listen 443 ssl;
    server_name cloud.example.internal;
    ssl_certificate     /etc/pki/tls/certs/cloud.crt;
    ssl_certificate_key /etc/pki/tls/private/cloud.key;

    location /dashboard/ {
        proxy_pass http://127.0.0.1:80;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
    location /vnc/ {
        proxy_pass http://127.0.0.1:6080/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

这里最关键的一点是，noVNC 使用 WebSocket，反向代理必须显式转发 `Upgrade` 与 `Connection` 头，否则会出现"能打开页面但控制台画面不刷新"的现象；同时应把 `client_max_body_size` 设为足够大的值或 0，避免重演 413 问题。此外，HTTPS 启用后，Horizon 的 `SESSION_COOKIE_SECURE` 与 `CSRF_COOKIE_SECURE` 应改为 `True`，`CSRF_COOKIE_HTTPONLY` 可保持 `False` 以兼容前端脚本读取 CSRF 令牌的用法；Apache 侧可用 `X-Forwarded-Proto` 识别原始协议，也可直接关闭 httpd 对外的 80 监听而仅监听回环地址。只有把"代理层 TLS、应用层 Cookie 安全属性、端口暴露面"三者作为一次完整的改造一起实施，才能既提升安全性又不引入新的登录故障。

## 13.6 静态资源编译与前端故障

### 13.6.1 collectstatic 与 compress 流水线

Horizon 的界面由 Django 模板、Python 视图与大量静态资源（CSS、JavaScript、字体、图片）组成，其中 CSS 与 JavaScript 采用 django-pipeline 组织，通过 `compress` 命令把分散的源文件合并压缩为带哈希的产物，从而减少浏览器请求数并避免缓存问题。由于 `DEBUG = False`，页面引用的是压缩产物而非源文件，因此任何模板引用的资源如果无法编译，整个页面甚至整个 WSGI 应用都会加载失败。标准流程包含两步：先执行 `python3 manage.py collectstatic --noinput --clear`，把各应用与各 XStatic 包中的静态文件汇总到统一目录；再执行 `python3 manage.py compress --force`，强制重新编译，生成新的压缩包与清单文件。这两条命令都在 `/usr/share/openstack-dashboard` 目录下以 `python3` 执行，执行完成后必须 `systemctl restart httpd` 使新的静态文件清单生效。

部署脚本（`scripts/deploy-openstack-aio.sh` 第 8 步）对这两步做了差异化处理：`collectstatic` 失败只记为告警并继续，因为该命令在部分资源权限或软链场景下可能返回非零但产物可用；`compress --force` 失败则直接终止部署，原因是它一旦失败，Horizon 页面将无法正常渲染，网络与镜像等后续步骤也就失去了验收手段。这一"关键步骤失败即停、可容忍步骤降级告警"的处理方式，体现了脚本对"失败影响面"的判断，也提示运维人员在手工修复时应把 `compress` 的退出码作为判断 Horizon 是否可用的前置条件。

### 13.6.2 Font Awesome 版本冲突与图标空白

本项目在 Horizon 部署中遇到的最典型问题来自字体库的版本错配。openEuler 24.03 仓库中的 `XStatic-Font-Awesome` 为 6.x 版本，目录结构与样式组织遵循 Font Awesome 6 的约定，不再提供名为 `font-awesome.scss` 的文件；而 Horizon 23.1 的 SCSS 源码是按 Font Awesome 4 的目录结构编写的，会引用 `font-awesome.scss` 及 `fonts/fontawesome-webfont.*` 系列字体。其直接后果是 `compress` 编译失败、httpd 无法加载 Horizon，或者编译虽然成功但图标渲染为空白方块。项目的修复分两步：第一，定位 XStatic 包的静态数据目录（脚本通过 `python3` 导入 `xstatic.pkg.font_awesome` 并读取其 `data` 路径），把已有的 `scss` 目录改名备份为 `scss.fa6.bak`，再将 `/usr/share/font-awesome-web/scss`（由 FA4 兼容包提供）软链为 `scss`；第二，把 `/usr/share/fonts/fontawesome/` 下的 `fontawesome-webfont.eot`、`.ttf`、`.woff`、`.woff2` 与 `FontAwesome.otf` 五个文件复制到 XStatic 包的 `fonts` 目录，补齐 CSS 引用的字体文件。

```bash
# 定位 XStatic Font Awesome 数据目录
XD=$(python3 -c "import os, xstatic.pkg.font_awesome as f; print(os.path.join(os.path.dirname(f.__file__), 'data'))")

# 1) 用 FA4 的 scss 替换 FA6 的目录（保留原目录备份）
mv "$XD/scss" "$XD/scss.fa6.bak" 2>/dev/null || true
ln -s /usr/share/font-awesome-web/scss "$XD/scss"

# 2) 补齐 FA4 字体文件（仅有编译产物而缺字体时图标显示为空白方块）
mkdir -p "$XD/fonts"
for f in fontawesome-webfont.eot fontawesome-webfont.ttf fontawesome-webfont.woff \
         fontawesome-webfont.woff2 FontAwesome.otf; do
  cp -f "/usr/share/fonts/fontawesome/$f" "$XD/fonts/"
done

# 3) 重新编译静态资源并重启
cd /usr/share/openstack-dashboard
python3 manage.py collectstatic --noinput --clear -v0
python3 manage.py compress --force -v0
systemctl restart httpd
```

这一案例包含三个可复用的经验：其一，静态资源故障要区分"编译期错误"与"运行期 404"，前者表现为 httpd 起不来或页面报错，后者表现为布局正常但图标或样式缺失；其二，浏览器会缓存 404 的字体响应，修复后需要强制刷新（Ctrl+F5 或清除缓存）才能看到效果，否则会误以为修复无效；其三，此类问题的根因在发行版包之间的版本兼容性，属于"打包差异"而非配置错误，因此排查时应优先核对 `rpm -q` 的版本与文件是否存在，而不是反复修改 `local_settings`。

### 13.6.3 静态资源故障判据

| 现象 | 高概率根因 | 检查与修复 |
|---|---|---|
| 页面无样式、纯文本 | `compress` 产物缺失或清单过期 | 在 `/usr/share/openstack-dashboard` 执行 `compress --force`，重启 httpd |
| 图标显示为空白方块 | FA4 字体文件未复制到 XStatic 的 `fonts` 目录 | 检查 `ls $XD/fonts | grep woff2`，补拷 5 个字体文件后重新编译 |
| 修复后界面仍异常 | 浏览器缓存了旧的 404 响应或旧 CSS | 强制刷新或清缓存，必要时换无痕窗口验证 |
| httpd 启动失败 | SCSS 编译错误、模板语法错误 | 看 `openstack-dashboard-error_log` 首段堆栈，检查 scss 软链是否生效 |
| 日志持续报 `default_policies` 相关 ERROR | `default_policies/` 目录未被发行版打包，策略校验不生效 | 已知问题，不影响基本功能；生产应补齐策略目录或升级发行版包 |

最后一行提到的 `default_policies/` 缺失是项目文档记录在案的已知限制：Horizon 启动或运行时会在日志中留下与默认策略目录相关的 ERROR，但控制台基本功能不受影响。之所以把它明确列为"已知限制"而不是"已修复"，是因为这类问题在当前版本组合下需要改动发行版包内容才能彻底解决，超出了实验环境的维护范围；在运维中应通过日志关键字过滤把它与真正的故障区分开，避免误报。

## 13.7 登录与会话故障排查

### 13.7.1 登录链路的五个检查点

一次登录失败可能发生在五个环节：网络可达性、httpd 与 WSGI 应用状态、Django 会话存储、Keystone 认证、浏览器 Cookie 与 CSRF。按这五个检查点依次验证，可以最快收敛问题。网络可达性用 `curl -s -o /dev/null -w '%{http_code}' http://192.168.43.5/dashboard/auth/login/` 确认，返回 200 说明 httpd 与 Horizon 已正常渲染登录页；返回 502 或 503 说明 WSGI 守护进程未启动或应用加载失败；返回 301/302 需检查是否被重定向到其他地址。应用状态用 `systemctl status httpd` 与 `tail -n 50 /var/log/httpd/openstack-dashboard-error_log` 确认。会话存储用 `systemctl status memcached` 与 `ss -lntp | grep 11211` 确认，必要时可用 `telnet 127.0.0.1 11211` 或 Python 脚本执行 `stats` 命令。Keystone 认证用 `curl -s http://192.168.43.5:5000/v3` 与 `openstack token issue` 确认。最后，浏览器侧的问题需要检查 Cookie 是否被禁用、是否因 HTTPS/HTTP 混用而丢失、时间是否偏差过大导致 Token 校验失败。在实际操作中，还可以用 `echo stats | nc 127.0.0.1 11211 | grep -E 'curr_items|bytes|evictions'` 观察 Memcached 的条目数、内存占用与淘汰计数，若 `evictions` 持续增长，说明缓存容量不足导致会话或 Token 被淘汰，此时应调大 `memcached` 的 `-m` 参数并重启服务。

### 13.7.2 典型故障与处理

| 现象 | 根因 | 处理 |
|---|---|---|
| 登录页可打开，提交后提示 `Invalid region None` | `local_settings` 缺少 `AVAILABLE_REGIONS`，区域下拉没有取值 | 追加 `AVAILABLE_REGIONS = [(OPENSTACK_KEYSTONE_URL, "RegionOne")]` 后重启 httpd |
| 访问 `/dashboard/` 返回 502 | `compress` 未成功或 WSGI 守护进程崩溃 | 查看 httpd 错误日志；重新执行 `collectstatic` 与 `compress`，重启 httpd |
| 登录提示用户名或密码错误，但 CLI 可认证 | 登录默认域或项目不对；提交的 `region` 不匹配 | 确认固定使用 `Default` 域、区域为 `RegionOne`；核对 `OPENSTACK_KEYSTONE_DEFAULT_DOMAIN` |
| 登录成功瞬间又回到登录页 | Memcached 不可用导致会话无法写入；`SESSION_COOKIE_SECURE=True` 但用 HTTP 访问 | `systemctl status memcached`；将 `SESSION_COOKIE_SECURE` 设为 `False` 或改用 HTTPS |
| 提交表单报 CSRF 校验失败（403） | Cookie 未回传、页面停留过久令牌过期、反向代理改写了 Host | 清 Cookie 重试；确认 `CSRF_COOKIE_SECURE` 与协议匹配；代理配置需透传 Host |
| 所有会话突然失效 | Memcached 重启或内存被清空 | 属预期行为；登录即可恢复，频繁发生时应评估增加内存或改用数据库会话 |
| 实例控制台 iframe 空白 | novncproxy 未运行、6080 端口不可达、VNC 端口异常 | `systemctl status openstack-nova-novncproxy`；`ss -lntp | grep 6080`；检查 `novncproxy_base_url` |
| 页面时间偏差 | 时区或系统时间不对 | 确认 `TIME_ZONE="Asia/Shanghai"`、`chronyd` 运行、`timedatectl` 正确 |

其中"Memcached 不可用导致会话丢失"值得特别说明：由于本项目把会话存储在 Memcached 中，Memcached 既是 Keystone Token 缓存的承载者，也是 Horizon 会话的承载者，它挂掉时会出现"CLI 与 API 调用仍可工作（只是变慢，因为 Token 校验退化到直连 Keystone），但 Web 控制台无法保持登录"的组合症状。识别这一组合症状可以快速把问题定位到缓存层，而不是误判为 Keystone 或数据库故障。这也提示了一个改进方向：若希望 Web 会话在缓存重启后不丢失，可把 `SESSION_ENGINE` 改为数据库或文件后端，代价是增加数据库或磁盘的会话读写；本项目选择缓存的理由是降低数据库压力并简化多进程共享，属于典型权衡。

### 13.7.3 无浏览器验证登录

在没有图形界面的服务器上，可以用与 `scripts/09-verify.sh` 相同的思路验证登录链路是否完整：

```bash
B=http://192.168.43.5
rm -f /tmp/ck.txt
# 1) 取登录页并提取 CSRF 令牌
CSRF=$(curl -s -c /tmp/ck.txt $B/dashboard/auth/login/ \
  | grep -oE 'name="csrfmiddlewaretoken" value="[^"]+"' | sed 's/.*value="//;s/"//')
echo "csrf token len=${#CSRF}"
# 2) 复用 Cookie 提交登录表单（口令用占位符代替）
CODE=$(curl -s -b /tmp/ck.txt -c /tmp/ck.txt -o /tmp/after.html -w "%{http_code}" \
  -e $B/dashboard/auth/login/ \
  -d "csrfmiddlewaretoken=${CSRF}&username=admin&password=<ADMIN_PASS>&region=RegionOne" \
  $B/dashboard/auth/login/)
echo "login POST -> HTTP $CODE"
grep -qE "Overview|Compute|overview" /tmp/after.html && echo "dashboard: OK" || echo "dashboard: 未确认"
```

该脚本的价值在于把"登录"拆成"取令牌"与"提交表单"两个可观察的步骤：若第一步取不到令牌，说明 httpd 没有返回登录页（可能是 502 或重定向）；若第二步返回 200 但内容不含控制台关键字，说明认证失败或跳转异常；若两步都成功，则说明从 httpd、Django、会话到 Keystone 的整条链路是通的。把它纳入部署后的例行检查，可以在用户反馈之前发现入口层故障。

## 13.8 CloudOps Web 入口与 Horizon 的对比

### 13.8.1 CloudOps 的入口实现

CloudOps 云管平台的 Web 入口与 Horizon 走的是完全不同的技术路线。平台前端是 Vue 3 + Vite 构建的单页应用（hash 路由），构建产物 `frontend/dist` 由后端的 Python 标准库 HTTP 服务器直接托管；后端 `server.py` 基于 `http.server.ThreadingHTTPServer` 提供 REST API 与静态文件服务，Pod 内监听 8080 端口；Kubernetes 中通过 `cloudops` 命名空间下的 `cloudops-platform` Deployment 提供服务，Service 以 NodePort 形式把节点 30888 端口映射到 Pod 的 8080 端口；由于 Service 位于虚拟机内的 Kubernetes 集群，管理机访问时还需要主机 `fip-nat.sh` 把 `192.168.43.5:30888` 映射到 `192.168.100.101:30888`。整个链路中既没有 Nginx，也没有 Apache，更没有 Django：入口逻辑被拆分为"主机端口映射（四层）→ kube-proxy（四层）→ Python HTTP 服务（七层，含静态资源与 API）"。

平台部署脚本 `platform/deploy-platform.sh` 把上述入口串进了流程：第 5 步调用 `fip-nat.sh 192.168.100.101 30888 30888` 并写入持久化规则，第 6 步循环探测 `http://192.168.43.5:30888/api/health` 直到成功；前端开发模式下 Vite 的 `vite.config.js` 把 `/api` 代理到 `192.168.43.5:30888`，使本地开发与线上访问保持一致。健康检查路径 `/api/health` 同时被用作 Pod 的 readinessProbe 与 livenessProbe，这意味着入口层的一次 200 响应实际上同时验证了主机端口映射、Service、Pod 与后端进程四层通路。与 Horizon 相比，CloudOps 的静态资源处理也更简单：前端产物在构建阶段已经完成打包与哈希命名，后端只负责按路径返回文件与 `index.html`，不需要运行 `collectstatic` 之类的命令，也不依赖任何外部 CDN，因此"编译期错误"被前移到 `npm run build` 阶段，而线上故障更多集中在"构建产物是否被完整同步到 hostPath"与"Pod 是否完成重启"。平台更新采用 `deploy-platform.sh --sync-only` 同步代码并滚动重启，正是利用了这一特性：更新前端只需替换 `dist` 并重启 Pod，而不必重建镜像。

### 13.8.2 两种控制台入口的系统对比

| 对比维度 | Horizon 控制台 | CloudOps 云管平台 |
|---|---|---|
| 运行位置 | OpenStack 主机（192.168.43.5） | Kubernetes 集群 Pod（调度到 k8s-master） |
| 访问地址 | `http://192.168.43.5/dashboard` | `http://192.168.43.5:30888` |
| Web 容器 | Apache httpd 2.4.58 + mod_wsgi | Python `ThreadingHTTPServer`（进程内） |
| 应用框架 | Django + `openstack_auth` | 原生 HTTP 路由 + 自定义分发器 |
| 前端形态 | 服务端渲染模板 + 静态资源 | Vue 3 SPA（hash 路由），由后端托管 `dist` |
| 认证方式 | Keystone 用户名密码 → Token → 会话 Cookie | 平台账号（PBKDF2 哈希）→ Bearer Token（存 SQLite，24 小时） |
| 会话存储 | Memcached 11211 | SQLite `sessions` 表（hostPath 持久化） |
| 入口转发 | httpd 直接监听 80 | NodePort 30888 → Service → Pod:8080，再经 `fip-nat` 映射 |
| 反向代理 / TLS | 无（HTTP） | 无（HTTP）；K8s Dashboard 另有自签 HTTPS |
| 管理范围 | OpenStack I 层资源 | I 层（OpenStack）+ P 层（K8s）+ S 层（数据库、中间件、主机服务） |
| 入口依赖 | httpd、Memcached、Keystone | `cloudops-agent`（9199）、OpenStack API、K8s API、Prometheus |

从表中可以看出两者是互补关系而非替代关系：Horizon 面向 OpenStack 租户与云管理员，覆盖虚拟机、镜像、网络、配额等标准 IaaS 操作，其价值在于与 Keystone 权限模型深度集成；CloudOps 则面向平台工程师，把这些资源与 Kubernetes、数据库、中间件、监控告警、流水线整合到一个视图内，并通过主机 Agent 获取 OVS、MariaDB、RabbitMQ 等主机侧状态。两者共用同一个 Keystone 认证源（CloudOps 后端通过 `OS_AUTH_URL` 等环境变量以 `admin` 身份调用 OpenStack API）与同一套 `fip-nat` 映射机制，因此在入口层排障时，"主机端口是否可达 → 服务进程是否存活 → 认证是否成功 → 后端 API 是否可达"这一顺序对两个平台完全通用。

## 13.9 入口层运维与排障清单

日常巡检与故障定位可以围绕"端口—进程—日志—链路"四个维度展开，下表与命令块给出了可直接复用的动作。

```bash
# 1) 端口监听：哪些进程占用了 Web 入口
ss -lntp | grep -E ':(80|5000|8778|6080|9090|9093|3000|30888)\b'

# 2) 主机层服务状态
systemctl status httpd memcached --no-pager
systemctl is-active httpd memcached mariadb rabbitmq-server

# 3) httpd 配置与模块核验
httpd -S
httpd -M | grep -E 'wsgi|ssl|alias|dir'
grep -n "LimitRequestBody\|WSGIChunkedRequest\|Listen" /etc/httpd/conf.d/*.conf

# 4) 入口状态码快速探测
for u in http://192.168.43.5/dashboard/auth/login/ \
         http://192.168.43.5:5000/v3 \
         http://192.168.43.5:6080/vnc_auto.html \
         http://192.168.43.5:30888/api/health; do
  printf "%-52s %s\n" "$u" "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$u")"
done

# 5) 日志
tail -n 50 /var/log/httpd/openstack-dashboard-error_log
tail -n 50 /var/log/httpd/openstack-dashboard-access_log
journalctl -u httpd -n 50 --no-pager

# 6) 端口映射与平台入口
cat /etc/openstack-fip-nat.rules
iptables -t nat -S | grep -E '30888|30443|30080|16443|2222'
```

| 入口层症状 | 优先检查 | 判据 |
|---|---|---|
| `/dashboard` 无法打开或连接被拒 | `ss -lntp | grep :80`、`systemctl status httpd` | httpd 未运行或 80 未监听 |
| `/dashboard` 返回 502/503 | httpd 错误日志、静态资源产物 | WSGI 守护进程启动失败、compress 失败 |
| Keystone 5000 无响应 | `ss -lntp | grep 5000`、`openstack token issue` | wsgi-keystone 配置未加载或 httpd 未重启 |
| Placement 8778 无响应 | `ss -lntp | grep 8778`、placement 日志 | 包安装后未重启 httpd |
| 控制台（noVNC）空白 | 6080 监听、`novncproxy_base_url` | 代理未运行或地址不可达 |
| CloudOps 30888 不通 | `fip-nat` 规则、K8s Service、Pod 就绪 | 映射缺失、Pod 未就绪、Service 端口错误 |
| Dashboard 30443 无法登录 | 映射规则、自签证书、Token 是否过期 | 证书信任问题或 Token 失效 |
| 监控页面无数据 | 9090/9093/3000 监听、Prometheus target 状态 | 服务未启动或抓取目标异常 |

最后需要提醒的是入口层的"连锁故障"特征：由于 Horizon、Keystone、Placement 共享同一个 httpd 进程组，任何导致 httpd 无法启动的改动（错误的 WSGI 配置、编译失败的静态资源、端口冲突）都会同时影响三者，表现为"认证也不通、控制台也打不开、调度也失败"的整体故障。此时不要被多个症状分散注意力，而应直接把 `httpd` 的配置校验与错误日志作为第一落点：先用 `httpd -t` 验证配置语法，再用 `systemctl restart httpd` 观察启动输出，最后用 `httpd -S` 确认虚拟主机与监听端口符合预期。把入口层风险控制在"一个进程组"之内是当前单机架构的必然结果，也正是第 15 章生产化改造建议中提出拆分 Web 入口与引入统一代理的动因。在自动化巡检方面，本项目的监控栈已经把入口可用性纳入探测：`scripts/deploy-monitoring.sh` 配置的 `blackbox-http` 任务对 Keystone `/v3`、Nova `/v2.1`、Placement、Glance、Neutron 以及 Horizon 的 `/dashboard/auth/login/` 发起 HTTP 探测，`valid_status_codes` 接受 200、300、401，因为未认证的 API 返回 401 同样说明端口与进程存活；`blackbox-tcp` 任务则探测 MariaDB 3306、RabbitMQ 5672、Memcached 11211、noVNC 6080 与仅监听本机的 OVSDB 6640。配合告警规则 `EndpointProbeFailed`（`probe_success == 0` 持续 2 分钟），入口层故障可以在人工发现之前进入告警列表；Grafana 的"可用性探测"面板则把各入口的探测结果与耗时集中展示，成为巡检的第一站。需要说明的是，HTTP 探测返回 200/300/401 只能说明"入口存活"，不能证明业务可用，业务层面的健康仍由 `openstack_*_up` 等指标与实例状态覆盖，二者应结合使用。

## 本章小结

本章以 Horizon 为核心，完整分析了 OpenStack Web 控制台的运行机理与入口体系。Horizon 是一个运行在 Apache httpd + mod_wsgi 之上的 Django 应用，通过 `openstack_auth` 与 Keystone v3 完成认证，把 Token 与会话信息保存到 Memcached，再以当前用户身份调用各服务 API；`local_settings` 中的 `WEBROOT`、`AVAILABLE_REGIONS`、`OPENSTACK_API_VERSIONS`、`SESSION_ENGINE`、`CACHES` 与 Cookie 安全属性共同决定了登录、会话与界面能力。httpd 在同一进程组中承载 Horizon、Keystone 与 Placement，`LimitRequestBody 0` 与 `WSGIChunkedRequest On` 解决了大镜像上传被 413 拒绝的问题；静态资源依赖 `collectstatic` 与 `compress` 流水线，Font Awesome 4 与 6 的目录差异是图标空白与编译失败的根因，需要通过 scss 软链与字体补齐来修复。入口层面，本项目未部署 Nginx 与 Ingress Controller，主机侧由 httpd 直接监听，虚拟机内部的服务通过 NodePort 与 `fip-nat.sh` 映射到主机端口；CloudOps 以 Python HTTP 服务托管 Vue SPA，与 Horizon 形成互补。排查入口故障时应遵循"端口—进程—日志—链路"的顺序，并牢记 httpd 进程组带来的连锁影响。

## 思考与实践

1. 对比 `local_settings` 中 `SESSION_ENGINE = "django.contrib.sessions.backends.cache"` 与 Django 默认数据库会话的差异，说明 Memcached 重启后用户会看到什么现象，并给出两种避免会话丢失的方案及其代价。
2. 在本环境执行 `curl` 登录脚本（将口令替换为实际值），分别在"停止 memcached"与"停止 httpd"两种情况下运行，记录返回码与错误日志，归纳两种故障在现象上的区别。
3. 阅读 `scripts/deploy-openstack-aio.sh` 第 8 步中关于 Font Awesome 的处理逻辑，解释为什么要同时做"scss 软链"与"字体复制"两件事；若只做前者，页面会出现什么现象？
4. 假设你要把 Horizon 迁移到 HTTPS 访问，请列出需要修改的配置项（`local_settings`、httpd 虚拟主机、端口映射、`AVAILABLE_REGIONS` 与 Keystone 端点 URL），并说明修改顺序为什么很重要。
5. 参考 13.5 节的扩展建议，设计一个 Nginx 统一入口方案：要求同时代理 Horizon、noVNC 与 CloudOps，并支持 WebSocket；请写出关键的 `location` 块并说明每个 `proxy_set_header` 的作用。
6. 对比 Horizon 与 CloudOps 的会话存储与认证方式，分析 CloudOps 将 Token 保存在 SQLite 中 24 小时的设计在"多副本部署"场景下会遇到什么问题，并给出改进建议。
