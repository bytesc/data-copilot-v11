# 认证与权限（登录 / 非对称 Token）

本文是登录与权限机制的**总览**。端点细节见 [`api.md`](api.md) §11；authserver 的安装/端点见
[`../authserver/README.md`](../authserver/README.md)；部署见 [`deployment.md`](deployment.md)；
配置字段见 [`config_and_models.md`](config_and_models.md)。

---

## 1. 目标与原则

- **匿名可聊**：未登录用户也能 Chat（Agent 全流程、只读查数）。登录不是聊天的前置条件。
- **编辑仅 admin**：数据/知识编辑、上传、用户管理一律要求 **admin**。
- **敏感/一般信息分离**：用户名/邮箱/口令哈希/角色/状态只存在**独立鉴权服务 authserver** 的
  鉴权库；显示名/性别/生日/描述等一般信息存在主后端系统库 `mysql_sys` 的 `user_profile`，
  两者用 **uid** 关联。
- **主后端只持公钥**：authserver 用私钥签发 RS256 token；主后端仅通过 JWKS 拿公钥本地验签，
  永不接触鉴权库。
- **可回退**：`enable_auth: false` 时完全等同改造前行为（无登录、所有人是 guest）。

---

## 2. 架构

```mermaid
flowchart LR
  FE["浏览器 SPA<br/>localStorage 存 access/refresh"]
  NG["网关 nginx / front.py<br/>/auth 与 /api 全部 → 主后端"]
  AUTH["authserver :9001<br/>持私钥，签/验 token"]
  SYS["主后端 :8019 (sys 服务器)<br/>持公钥验签 + 聚合用户管理 + /auth/* 透明转发"]
  ADB[("鉴权库<br/>data_copilot_v11_land_auth")]
  SDB[("系统库 mysql_sys<br/>user_profile")]

  FE --> NG
  NG --> SYS
  SYS -->|"/auth/* 透明转发"| AUTH
  AUTH --> ADB
  SYS --> SDB
  SYS -.->|"首次验签时拉取 JWKS 并缓存"| AUTH
  SYS -.->|"service token 调 /auth/internal/*"| AUTH
  ADB -. "uid（跨库/跨主机，无外键、不 JOIN）" .- SDB
```

- 两个进程、两个（或更多）库；**三个数据库可在不同主机**，故一切跨库关联都在应用层用 uid 完成。
- **前端只连后端**：浏览器只访问主后端；`/auth/*`（登录/注册/刷新/登出/改密/JWKS）由主后端
  **透明转发**到 authserver（`main.py` 的 `proxy_auth` 路由），authserver 不暴露给浏览器。
- 服务端之间：主后端 → authserver 用共享 **service token**（配置在文件里，不进浏览器）。

---

## 3. 数据模型

**鉴权库**（authserver，敏感信息；库名默认 `data_copilot_v11_land_auth`，缺失时自动创建）：

| 表 | 关键列 |
|----|--------|
| `auth_user` | `uid`(PK,UUID)、`username`、`email`、`password_hash`(argon2id)、`role`、`status`、`token_version`、`must_change_password`、时间戳 |
| `refresh_token` | `jti`(PK)、`uid`、`token_hash`(sha256)、`expires_at`、`revoked` |
| `admin_audit` | `id`、`actor_uid`、`action`、`target_uid`、`detail`、`created_at` |
| `email_verification` | `id`(PK)、`email`(索引)、`purpose`、`code_hash`(sha256)、`expires_at`、`attempts`、`consumed`、`bypass`、`created_at`——注册邮箱验证码；`bypass=1` 表示发信失败且策略为 allow 的免验回退记录 |
| `email_blacklist` | `email`(PK)、`reason`(`unsubscribe`/`admin`)、`created_at`——退订或管理员拉黑的邮箱 |

> 全部鉴权表由 authserver 启动时的 `create_all` 自动创建（详见 §8），无需手工迁移；`email_verification` / `email_blacklist` 即使功能关闭也会建好备用。

**系统库**（主后端，一般信息）：

| 表 | 关键列 |
|----|--------|
| `user_profile` | `uid`(PK，与 `auth_user.uid` 同值)、`display_name`、`description`、`gender`、`birthday`、`avatar`、时间戳 |

- uid 由 authserver 生成；profile 在首次访问 `/api/profile` 时**懒创建**空行。
- 跨库**无外键、无 JOIN、无跨库事务**。
- **归属列**：系统库的会话/日志表（`observe_session_log`、`session_operation_log`、
  `report_generation_log`、`llm_log`、`web_access_log`）在 `session_id` 后带 `uid` 列记录「主人」，
  由请求级上下文（`utils/request_context.py`，中间件从 token 解析）自动写入；匿名/游客与旧数据为
  `NULL`。**游客会话也会落库**（`uid = NULL`），列表仍按 `uid` 归属过滤，单条会话按随机
  `session_id` 授权访问（见 §5「历史归属」）。
- 默认库名：系统库 `data_copilot_v11_land_sys`、鉴权库 `data_copilot_v11_land_auth`（均可在配置中改）。

---

## 4. 令牌方案（RS256）

| | Access Token | Refresh Token |
|---|---|---|
| 形式 | JWT（RS256 非对称签名） | 不透明随机串 |
| 有效期 | 默认 900s（15 分钟） | 默认 604800s（7 天） |
| 存储 | 浏览器 `localStorage` | 浏览器 `localStorage` |
| 用途 | 每次 API 请求 `Authorization: Bearer <access>` | 换新 access，**轮换**（旧 refresh 即刻失效） |
| 状态 | 无状态（本地验签） | 有状态（鉴权库存哈希，可吊销） |

- **claims**：`iss`、`aud`、`sub`(uid)、`username`、`role`、`tv`(token_version)、`iat`、`exp`、`jti`。
  **敏感字段（email）不进 JWT**。
- **公钥分发**：`GET /auth/.well-known/jwks.json`（含 `kid`）；主后端缓存 JWKS，按 `kid` 选键。
- **吊销**：停用/改密使 `token_version+1`（角色在创建时固定、不可更改，故不构成吊销触发）；主后端对**编辑类**请求缓存 45s 校验
  `token_version`/`status`。authserver 不可达时 fail-open（签名已验，风险由短 TTL 兜底）。
- **登录限流**：连续失败 N 次（authserver 配置）锁定一段时间。
- **注册限流**：按客户端 IP 限制单位时间内的注册次数。经 `front.py`/nginx 反代时，
  authserver 将 `trust_proxy` 设为 `true`，取 `X-Forwarded-For` **最右端**（由可信代理追加、
  不可伪造）作为客户端 IP；`false` 时改用 `request.client.host`（直连方 IP），否则所有客户端会共用代理 IP 的同一份额度。
- **邮箱注册验证（可选，`email_verification`）**：authserver 配置项 `email_verification.enabled`
  为**总开关**，为 `false` 时行为与改造前**完全一致**（注册不需要验证码、不查黑名单）。开启后注册需邮箱验证码：
  取码按**每邮箱 + 每 IP** 双重限流；发信失败由 `on_smtp_error` 决定回退到关闭（`allow`，该邮箱本次免验）
  还是拒绝注册（`block`，返回 `502`）。邮件含验证码与**退订链接**（`GET /auth/email/unsubscribe`，HMAC 签名，点即入黑名单）；
  管理员可经 `/auth/internal/email-blacklist` 增删查黑名单。前端是否显示验证码输入由后端 `/api/config` 下发的
  `email_verification` 决定（后端从 authserver `GET /auth/email/status` 取，失败按关闭处理）。
  同一开关也控制**邮箱找回密码**：`POST /auth/password/forgot`（取码，恒返回通用结果防枚举）与
  `POST /auth/password/reset`（用码改密，成功后账号全线下线、不签发令牌），关闭时两者均 `404`。

---

## 5. 访问控制

| 能力 | 匿名/guest | 登录 user | admin |
|------|:---------:|:---------:|:-----:|
| Chat / Agent 流 / 只读查数 | ✅ | ✅ | ✅ |
| 会话列表 / Web 历史（按 `uid` 归属） | ❌ 401 | 仅自己（不含已删除） | 全部（`include_deleted=true` 时含已删除） |
| 单会话历史 / Files / 大纲列表（按 `session_id`） | 仅 `uid=NULL` 的访客会话 | 仅自己 | 全部 |
| 本人资料 `/api/profile/` | ❌ 401 | ✅ | ✅ |
| 编辑类（`/api/db-overview/`、`/api/table/*`、`/api/comment-manage/*`、`/upload-csv/`、`/upload-txt/`、`/api/sys-knowledge/*`、`/api/admin/*`） | ❌ 401 | ❌ 403 | ✅ |

- **历史归属**：会话/日志表带 `uid`；游客会话也以 `uid=NULL` 落库。**列表类**（`/api/sessions/`、`/api/web-access-logs/`、删除/恢复）均**需登录**：普通用户只能访问自己的（他人会话返回 `404`）且**看不到已删除的会话**（`include_deleted` 对普通用户无效），admin 看**全部**（是否含已删除由 `include_deleted` 决定，默认 `false` 即不含），游客 `401`。**按 `session_id` 读取单会话**（`/api/session/*/history`、`/api/session/*/generated-files`、`/api/session/*/outlines`）**无需登录**：admin 可读任意会话，登录用户只读自己的（他人 `404`），游客只能读 `uid=NULL` 的访客会话（其余 `404`）——因此游客不能枚举历史，但凭已知的随机 `session_id` 可继续自己的对话（见 `main.py` 的 `_can_read_session` 与 `utils/auth.py` 的 `require_viewer_or_guest`）。
- **身份不可切换**：`role` 创建时固定，无改角色接口。
- **admin 自我保护**：admin **不能删除自己**（`DELETE` 返回 `403`）、**不能停用自己**（`status=disabled` 返回 `403`）。

- 编辑类由 `main.py` 中间件 `enforce_auth_policy` 统一强制 admin（前缀清单见
  `utils/auth.py` 的 `_EDIT_PATH_PREFIXES`），并与 `enable_edit` 配置总开关**叠加**。
- **`allow_guest: false`（强制登录）**：同一中间件对**所有** chat/查询/上传接口（`/api/*` 除
  `/api/config`、`/api/models/`、文档工作区**按精确文件名读取**接口 `/api/doc-workspace/file/*`
  ——该接口与 `GET /tmp_imgs/{filename}` 一致，只有给出完整文件名才可读、不可枚举，
  见 `utils/auth.py` 的 `_PUBLIC_API_PREFIXES`——以及
  `/upload-csv|txt/`）要求有效 token，游客返回 `401`
  （`code: login_required`）；前端守卫在 `allow_guest=false` 且未登录时把任何页面重定向到 `/login`。
- `/api/config` 的 `enable_edit` 是**调用者的有效值**：auth 开启时 `= 配置 && 是 admin`；
  auth 关闭时 `= enable_edit`（原行为）。匿名/非 admin 看到 `false`，前端据此隐藏编辑入口。

---

## 6. 主要流程

**登录**
1. `POST /auth/login {username|email, password}` → 主后端透明转发到 authserver 校验口令、发 access + refresh
   （浏览器只连主后端，不直连 authserver）。
2. 前端 `auth.js` 存 localStorage；之后每个请求由 fetch 拦截器加 `Authorization: Bearer`。
3. `GET /api/config`（带 token）返回 `role`/`is_admin`/有效 `enable_edit`，前端显示对应导航。

**刷新**
- `/api/*` 返回 401 → 前端调 `POST /auth/refresh {refresh_token}`（经主后端转发）→ 拿新 access(+新 refresh) → 重试原请求；
  失败则清空会话并跳 `/login`。

**编辑鉴权**
- 编辑类请求经中间件：无 token → 401；非 admin → 403；admin 且 `token_version`/`status` 有效 → 放行。

**用户管理（admin 聚合）**
- 前端只调主后端 `/api/admin/users*`（需 admin）。
- 主后端：身份字段经 `service token` 调 authserver `/auth/internal/users*`；profile 字段读写本地
  `user_profile`；按 uid 在应用层合并返回。

**邮箱注册验证（可选，`email_verification.enabled=true`）**
1. 前端经主后端 `POST /auth/email/verification-code {email,username}` 取码（authserver 校验黑名单/未注册、双限流、发信、落哈希；`username` 可选，用于邮件问候语）。
2. 用户点邮件里的退订链接 `GET /auth/email/unsubscribe`（`unsubscribe_base_url` 指向主后端入口）→ 邮箱入黑名单。
3. 前端 `POST /auth/register {username,email,password,email_code}`；authserver 核销验证码后建号（`bypass` 回退记录可免码）。
4. 前端是否渲染验证码输入：启动时 `GET /api/config` 返回 `email_verification`（后端从 authserver `GET /auth/email/status` 取，60s 缓存，失败按关闭）。
5. 管理员在主后端聚合的 admin 接口之外，可直调 authserver `/auth/internal/email-blacklist`（GET/POST/DELETE，service token 或 admin JWT）。

**邮箱找回密码（同开关 `email_verification.enabled`）**
1. 前端 `/forgot-password` 页经主后端 `POST /auth/password/forgot {email}` 取重置码（authserver 校验开关/黑名单/双限流后，仅在账号存在且激活时发信；**无论结果如何恒返回 `{sent,expires_in}`**，且**忽略 `on_smtp_error`**，发信失败只记日志——避免以 502 泄露账号是否存在）。
2. 用户收到重置码后填码 + 新密码：`POST /auth/password/reset {email,code,new_password}`。authserver 核销 `purpose="reset"` 的验证码（`consumed` 一次性、限制错误次数、**绝不 `bypass`**），改密并使该账号 `token_version+1`、吊销全部 refresh；**不签发令牌**，前端提示成功后跳 `/login` 重新登录。任一失败（无码/过期/码错/账号不存在或停用）返回**同一** `400`，不区分账号。
3. 入口仅当 `/api/config` 的 `email_verification.enabled=true` 时显示（登录页“Forgot password?”链接；`allow_guest=false` 时 `/forgot-password` 亦在登录守卫白名单内）。

---

## 7. 配置

**主后端 `config/config.yaml`**

```yaml
enable_auth: true                 # false = 完全无登录（guest，等同改造前）
allow_guest: true                 # false = 强制登录：chat/查询接口也需登录，游客被拒
auth:
  base_url: "http://127.0.0.1:9001"
  jwks_url: "http://127.0.0.1:9001/auth/.well-known/jwks.json"
  issuer: "data-copilot-auth"
  audience: "data-copilot-api"
  service_token_file: "auth_service_token.txt"   # 与 authserver 两端一致（.gitignore）
  timeout: 5
```

**authserver `authserver/auth_config.yaml`**：`server`、`auth_mysql`、`jwt.*`（算法/TTL/密钥路径）、
`service_token_file`、`bootstrap_admin`、`login_max_failures`/`login_lockout_seconds`，以及可选的
`email_verification`（总开关 `enabled`、发信失败策略 `on_smtp_error`=`allow`/`block`、SMTP 主机/端口/加密/账号/发件地址、
`SMTP 密码文件 smtp_password_file`、验证码 TTL/位数/限流、`unsubscribe_base_url`）——详见 [`authserver/README.md`](../authserver/README.md)。

**共享凭证**：仓库根 `auth_service_token.txt` ↔ `authserver/auth_service_token.txt`，内容必须一致。
（邮箱验证的 SMTP 密码/授权码单独存 `authserver/auth_smtp_password.txt`，同样 `.gitignore`，不进 YAML。）

---

## 8. 启动与部署

```bash
cd authserver && pip install -r requirements.txt && python server.py   # :9001
python main.py                                                        # :8019
```

- **启动顺序：先 authserver（`:9001`）、再主后端（`main.py`）。** 主后端启动时若 `enable_auth=true` 会探一次
  `auth.jwks_url`：不可达时 `allow_guest=false`（强制登录）**直接启动失败**，`allow_guest=true`（默认）只打
  `[ERROR] authserver JWKS is not reachable at startup` 并继续启动（游客仍可聊天）。取到公钥前所有需登录的
  `/api/*` 都是 401（游客路径不验签，故「能聊天、登录后 401」即此）。公钥按需重建（authserver 可用后
  **自动恢复**，无需重启后端）。
- authserver 首启：生成 RS256 密钥 → 建鉴权库（缺失时）→ 建表 → 种子 admin（首登强制改密）。
- Docker：`docker/docker-compose.auth.yml` 单独跑 `auth` 容器、前端 `nginx` 将 `/auth/` 反代到
  `host.docker.internal:8019`（主后端），主后端再透明转发到 authserver
  （`host.docker.internal:9001`）；后端镜像构建时把 `auth.base_url` / `auth.jwks_url` 里的 loopback 主机
  改写为 `host.docker.internal`（端口照抄，改 authserver 端口无需动 `Dockerfile.backend`）。
- 回退：`enable_auth: false` 后重启主后端。

---

## 9. 安全说明

- **当前按内网 HTTP 部署**：token 明文过网、localStorage 可被 XSS 读取。缓解：access 短 TTL、
  refresh 轮换、快速吊销、登录限流、敏感信息不进 JWT。**建议生产加 TLS**（nginx 加证书即可，代码零改）。
- 主后端**不持有鉴权库凭证**，降低横向风险；authserver 只连鉴权库。
- 游客会话以 `uid=NULL` 落库：会话**列表**需登录，**单会话**读取需持有随机 `session_id`，且游客仅能读到 `uid=NULL` 的访客会话；登录用户与 admin 按 `uid` 归属隔离。仅编辑类与用户管理受 admin 保护。

---

## 10. 涉及代码（速查）

| 区域 | 文件 |
|------|------|
| 鉴权服务 | `authserver/{server,auth_config,db,security,mailer}.py`、`authserver/auth_config.yaml`、`authserver/auth_smtp_password.txt`、`authserver/README.md` |
| 后端验签/授权 | `utils/auth.py`（含 `email_verification_status()`：转述 authserver 的邮箱验证开关给 `/api/config`）、`utils/auth_client.py` |
| 后端中间件/配置 | `main.py`（`enforce_auth_policy` 中间件、`/api/config`）、`config/get_config.py` |
| 本人资料 | `agent/profile_router.py`、`data_access/user_profile_db.py` |
| 用户管理聚合 | `agent/admin_users_router.py` |
| 前端 | `vue-front/src/utils/auth.js`、`src/main.js`、`src/router/index.js`、`src/App.vue`、`src/pages/{LoginPage,ProfilePage,UserManagePage}.vue`、`src/utils/api.js`、`src/utils/config.js` |
| 网关/部署 | `front.py`、`docker/nginx.conf`、`docker/docker-compose.{auth,backend,frontend}.yml`、`docker/docker-compose.{querydb,sysdb,authdb}.yml`、`docker/Dockerfile.{backend,auth,frontend}`、`docker/docker-init.{querydb,sysdb,authdb}.sql`、`init.sql` |
