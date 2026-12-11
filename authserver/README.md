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
├── auth_config.example.yaml  # 配置模板（占位符；可提交）
├── auth_config.docker.example.yaml  # Docker 场景的配置参考
├── auth_config.yaml     # 本地真实配置（含 auth 库 DSN；已 .gitignore，勿提交）
├── requirements.txt
├── keys/                # RS256 密钥对（首次启动自动生成；.gitignore）
├── auth_service_token.txt  # 与主后端共享的内部凭证（.gitignore）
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
3. 在库中创建 `auth_user` / `refresh_token` / `admin_audit` 表；
4. 若库中没有任何 admin，按 `bootstrap_admin` 种子创建一个（**首登强制改密**）。

## 配置 `auth_config.yaml`

真实配置 `auth_config.yaml` 由模板 `auth_config.example.yaml` 复制而来（**已 .gitignore，不要提交**；Docker 场景以 `auth_config.docker.example.yaml` 为参考）。

- `auth_mysql`：敏感身份库连接串。**只在本文件出现**，主后端不持有。
- `jwt.algorithm`：默认 `RS256`；`access_ttl` 默认 900（15 分钟），`refresh_ttl` 默认 7 天。
- `service_token_file`：与主后端共享的内部凭证文件，内容须**两端一致**。
- `login_max_failures` / `login_lockout_seconds`：登录失败锁定。
- `register_max_requests` / `register_window_seconds`：按**客户端 IP** 的注册限流。
- `trust_proxy`：当 authserver **只**经可信反向代理链（`front.py` / Docker nginx → 主后端的 `/auth/*` 透明反代）访问时设为 `true`，注册限流改用代理在 `X-Forwarded-For` **追加的真实客户端地址**（右端项）；否则所有客户端共用代理 IP 的同一份额度（`false` 时改用 `request.client.host`，即直连方 IP）。直连暴露时保持 `false`，避免伪造该头绕过限流。

## 端点

| 方法 | 路径 | 说明 | 鉴权 |
|------|------|------|------|
| POST | `/auth/register` | 自助注册（role=user，注册即登录） | 无 |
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
| GET | `/health` | 健康检查 | 无 |

## 安全说明

- `keys/*.pem`、`auth_service_token.txt` 与 `auth_config.yaml` 已被 `.gitignore` 忽略，**不要提交**。
- 生产环境应在 authserver 前终止 TLS；当前方案按内网 HTTP 部署。
- 敏感字段（邮箱 / 口令哈希）**不进 JWT**；JWT 只承载 uid/username/role/token_version。
