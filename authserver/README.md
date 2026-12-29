# authserver

独立的**权限/令牌服务**。用私钥签发 RS256 JWT，只保存用户**敏感身份信息**
（用户名 / 邮箱 / 口令哈希 / 角色 / 状态），不接触业务库与系统库。

> 整体设计（架构 / 数据模型 / 访问控制 / 流程）见 [`../docs/auth.md`](../docs/auth.md)。

- 资源服务器（主后端）只通过 `GET /auth/.well-known/jwks.json` 拿**公钥**验签，
  私钥永不外泄；token 无状态、可本地校验。
- 用户一般信息（性别 / 生日 / 描述等）存放于主后端的系统库 `mysql_sys`，
  两者通过 **uid** 关联（跨库、无外键、不 JOIN）。
- 主后端通过 `/auth/internal/*`（携带共享 service token）调用本服务做用户管理聚合。

## 目录结构

```
authserver/
├── server.py            # 入口：FastAPI 应用与全部路由
├── auth_config.py       # 配置加载与校验
├── db.py                # auth 库引擎与表结构
├── security.py          # 密钥、口令哈希、JWT 签发/校验、JWKS
├── mailer.py            # 邮箱验证邮件的 SMTP 发送（标准库 smtplib）
├── auth_config.example.yaml  # 配置模板（占位符；可提交）
├── auth_config.docker.example.yaml  # Docker 场景的配置参考
├── auth_config.yaml     # 本地真实配置（含 auth 库 DSN；已 .gitignore，勿提交）
├── requirements.txt
├── keys/                # RS256 密钥对（首次启动自动生成；.gitignore）
├── auth_service_token.txt  # 与主后端共享的内部凭证（.gitignore）
├── auth_smtp_password.txt  # 邮箱验证用的 SMTP 密码/授权码（.gitignore）
└── README.md
```

## 安装与启动

```bash
cd authserver
cp auth_config.example.yaml auth_config.yaml   # Windows: copy auth_config.example.yaml auth_config.yaml
# 编辑 auth_config.yaml，填入 auth_mysql 连接串等真实值
pip install -r requirements.txt
python server.py            # 监听 auth_config.yaml 的 server.host/port
```

首次启动会自动：
1. 生成 RS256 密钥对到 `keys/`（若不存在）；
2. **若 `auth_mysql` 指向的库不存在则创建它**（`CREATE DATABASE IF NOT EXISTS ... utf8mb4`；若账号无建库权限则需先手动建库）；
3. 在库中创建 `auth_user` / `refresh_token` / `admin_audit` / `email_verification` / `email_blacklist` 表；
4. 若库中没有任何 admin，按 `bootstrap_admin` 种子创建一个（**首登强制改密**）。

## 配置 `auth_config.yaml`

真实配置 `auth_config.yaml` 由模板 `auth_config.example.yaml` 复制而来（**已 .gitignore，不要提交**；Docker 场景以 `auth_config.docker.example.yaml` 为参考）。

- `auth_mysql`：敏感身份库连接串。**只在本文件出现**，主后端不持有。
- `jwt.algorithm`：默认 `RS256`；`access_ttl` 默认 900（15 分钟），`refresh_ttl` 默认 7 天。
- `service_token_file`：与主后端共享的内部凭证文件，内容须**两端一致**。
- `login_max_failures` / `login_lockout_seconds`：登录失败锁定。
- `register_max_requests` / `register_window_seconds`：按**客户端 IP** 的注册限流。
- `trust_proxy`：当 authserver **只**经可信反向代理链（`front.py` / Docker nginx → 主后端的 `/auth/*` 透明反代）访问时设为 `true`，注册限流改用代理在 `X-Forwarded-For` **追加的真实客户端地址**（右端项）；否则所有客户端共用代理 IP 的同一份额度（`false` 时改用 `request.client.host`，即直连方 IP）。直连暴露时保持 `false`，避免伪造该头绕过限流。

### 邮箱注册验证 `email_verification`

业务完全在本服务闭环：发码、校验、退订、黑名单都在 authserver 内，主后端与前端无需改动（新增端点仍走 `/auth/*` 通配反代）。

- `enabled`：**总开关**。为 `false` 时服务行为与旧版**完全一致**（注册不需要验证码、也不查黑名单）；为 `true` 时注册需要邮箱验证码。
- `on_smtp_error`：**发信失败策略**。`allow` = 回退到关闭（该邮箱本次免验证即可注册）；`block` = 发信失败时拒绝注册并返回 `502`。
- `smtp_host` / `smtp_port` / `smtp_encryption`（`ssl`|`starttls`|`none`）/ `smtp_username` / `smtp_from_address` / `smtp_from_name`：SMTP 服务信息，由你的邮件服务商提供。
- `smtp_password_file`：**SMTP 密码/授权码**，与 service token 一样从 txt 文件读取（默认 `auth_smtp_password.txt`，已 `.gitignore`）；**不要**写进 YAML。
- `code_ttl_seconds` / `code_length` / `max_send_per_email` / `send_window_seconds` / `max_verify_attempts`：验证码有效期、位数、每邮箱发送上限与错误尝试上限。
- `unsubscribe_base_url`：邮件里**退订链接**的公开基址（即主后端对外的 `/auth/*` 入口，例如 `https://your.host`）。

注册流程：`POST /auth/email/verification-code` 取码（**限流**：每邮箱 + 每 IP）→ 邮件含验证码与退订链接 → `POST /auth/register` 携带 `email_code` 完成注册。退订点 `GET /auth/email/unsubscribe` 即把该邮箱加入黑名单。

**邮箱找回密码**复用同一总开关 `email_verification.enabled` 与同一张 `email_verification` 表（`purpose="reset"`），验证码 TTL/位数/限流/错误次数上限沿用上述配置（无需新增配置项）：`POST /auth/password/forgot`（`{email}`，取码；**无论账号是否存在恒返回通用结果**、**忽略 `on_smtp_error`**，发信失败只记日志，避免以 502 泄露账号是否注册）→ `POST /auth/password/reset`（`{email,code,new_password}`，核销验证码后改密并使账号 `token_version+1`、吊销全部 refresh；**不签发令牌**）。重置流程**绝不写 `bypass`**（必须持有验证码才能改密）。邮件主题/正文定义在 `mailer.py` 顶部的 `RESET_SUBJECT` / `RESET_TEXT_BODY` / `RESET_HTML_BODY`（事务性邮件，无退订链接）。

**邮件内容（主题/正文）**：定义在 `mailer.py` **文件顶部**的三个常量，中英双语、英文在前：

- `SUBJECT`：邮件主题；
- `TEXT_BODY`：纯文本版正文；
- `HTML_BODY`：HTML 版正文（与纯文本组成 multipart/alternative）。

占位符 `{greeting}`（可选的问候语，填了 `username` 时为 `Hi <用户名>,`，否则为空）、`{code}`（验证码）、`{minutes}`（有效期分钟）、`{unsubscribe_url}`（退订链接）由发送逻辑自动填充。**改文案只动这三个常量**（无模板文件、无 YAML 项），改完**重启 authserver** 生效。`{unsubscribe_url}` 的域名前缀来自配置项 `unsubscribe_base_url`。取码请求 `POST /auth/email/verification-code` 可带可选字段 `username`（前端取注册时填的用户名），用于在邮件里问候收件人。

## 端点

| 方法 | 路径 | 说明 | 鉴权 |
|------|------|------|------|
| POST | `/auth/register` | 自助注册（role=user，注册即登录；开启邮箱验证时需 `email_code`） | 无 |
| POST | `/auth/email/verification-code` | 发送注册验证码（仅在 `email_verification.enabled` 时存在） | 无 |
| POST | `/auth/password/forgot` | 请求邮箱找回密码验证码（同一开关；恒返回通用结果，防枚举） | 无 |
| POST | `/auth/password/reset` | 用验证码重置密码并使该账号全部会话失效（同一开关，不签发令牌） | 无 |
| GET | `/auth/email/unsubscribe` | 退订（把邮箱加入黑名单） | 无（签名链接） |
| POST | `/auth/login` | 登录 | 无 |
| POST | `/auth/refresh` | 刷新（轮换） | 无 |
| POST | `/auth/logout` | 登出（吊销 refresh） | 无 |
| GET | `/auth/me` | 当前用户 | Bearer |
| POST | `/auth/change-password` | 自助改密 | Bearer |
| GET | `/auth/.well-known/jwks.json` | 公钥集 | 无 |
| GET | `/auth/internal/users` | 列用户（管理聚合） | service token 或 admin JWT |
| GET | `/auth/internal/users/{uid}` | 单用户 | 同上 |
| GET | `/auth/internal/token-state/{uid}` | token_version/status（吊销检查） | 同上 |
| POST | `/auth/internal/users` | 建用户 | 同上 |
| PATCH | `/auth/internal/users/{uid}` | 改身份字段 | 同上 |
| DELETE | `/auth/internal/users/{uid}` | 删用户 | 同上 |
| POST | `/auth/internal/users/{uid}/password` | 重置口令 | 同上 |
| POST | `/auth/internal/users/{uid}/status` | 启停 | 同上 |
| GET | `/auth/internal/email-blacklist` | 列邮箱黑名单 | service token 或 admin JWT |
| POST | `/auth/internal/email-blacklist` | 加邮箱黑名单（body: `{email, reason?}`） | 同上 |
| DELETE | `/auth/internal/email-blacklist/{email}` | 移除邮箱黑名单 | 同上 |
| GET | `/health` | 健康检查 | 无 |

## 安全说明

- `keys/*.pem`、`auth_service_token.txt`、`auth_smtp_password.txt` 与 `auth_config.yaml` 已被 `.gitignore` 忽略，**不要提交**。
- 生产环境应在 authserver 前终止 TLS；当前方案按内网 HTTP 部署。
- 敏感字段（邮箱 / 口令哈希）**不进 JWT**；JWT 只承载 uid/username/role/token_version。
