# 部署指南

全部服务拆成 **6 个完全独立的单容器部署**，彼此无共享网络，全部通过**宿主机发布端口**互访：

| 容器 | compose 文件 | 容器内端口 | 宿主发布端口 | 作用 |
|------|--------------|-----------|--------------|------|
| querydb | `docker/docker-compose.querydb.yml` | 3306 | **3307** | 查询/业务库 `singapore_land_2` |
| sysdb | `docker/docker-compose.sysdb.yml` | 3306 | **3308** | 系统库 `data_copilot_v11_land_sys` |
| authdb | `docker/docker-compose.authdb.yml` | 3306 | **3309** | 鉴权库 `data_copilot_v11_land_auth` |
| authserver | `docker/docker-compose.auth.yml` | 9001 | **9001** | 权限/令牌服务 |
| backend | `docker/docker-compose.backend.yml` | 8019 | **8019** | 后端 FastAPI |
| frontend | `docker/docker-compose.frontend.yml` | 8020 | **8020** | nginx 前端 |

每个文件只跑**一个**容器，可单独启停 / 重建 / 换机器。

> 拓扑：**前端只连后端**。nginx 把 `/auth/*` 与 `/api/*`、`/upload-*`、`/tmp_imgs/*` 都反代到
> `backend`；`backend` 再把 `/auth/*` 透明转发给 `authserver`（见 `main.py` 的 `proxy_auth` 路由）。
> 因此 `authserver` 不直连前端容器，只被 `backend` 访问。

**前置**：模型密钥放到 `agent/utils/llm_access/<key_file>`（默认 `api_key_openai.txt`）。Docker 部署下该目录**不打进镜像**（见 `.dockerignore`），而是由 `docker-compose.backend.yml` 只读挂载，因此密钥在容器 `up` 前就位即可（无需为了改密钥重建镜像）。

> **鉴权**：项目使用独立 **authserver** 签发非对称（RS256）token。它存敏感身份信息
> （用户名/邮箱/口令），主后端只持公钥验签；用户一般信息（性别/生日/描述）存主后端系统库
> `mysql_sys` 的 `user_profile` 表，用 **uid** 关联。**authserver 必须部署**，
> 否则登录不可用、编辑类接口全部 401/403。详见 [`authserver/README.md`](../authserver/README.md)。

---

## 一键启动（可选，零改动）

仓库根目录提供 **`start-all.ps1`**（Windows）与 **`start-all.sh`**（Linux/macOS），把上面这组
「各自独立 project」的命令按 `querydb → sysdb → authdb → auth → backend → frontend` 顺序串起来执行。

它只调用现有的 `docker compose -f <文件> -p <project> …` 命令，**不新增/修改任何 compose 文件、
不合并 project、不引入共享网络**，因此完全保留「6 个独立单容器、走宿主机发布端口互访」的现有模型；
单个服务仍可用原命令单独启停 / 重建 / 换机器。

```powershell
# Windows
.\start-all.ps1                 # 一键启动（不重建镜像）
.\start-all.ps1 -Build          # 一键启动并重建 auth / backend / frontend 镜像
.\start-all.ps1 -Action status  # 只看 6 个容器状态
.\start-all.ps1 -Action logs    # 看每个 stack 最近日志
.\start-all.ps1 -Action down    # 一键停止（反序）
.\start-all.ps1 -Action restart # 一键重启
```

```bash
# Linux / macOS
./start-all.sh                  # 一键启动（不重建镜像）
./start-all.sh up build         # 一键启动并重建 auth / backend / frontend 镜像
./start-all.sh status           # 只看 6 个容器状态
./start-all.sh logs             # 看每个 stack 最近日志
./start-all.sh down             # 一键停止（反序）
./start-all.sh restart [build]  # 一键重启
```

> 前置条件与手动部署完全一致：先按 Docker 端口改好 `config/config.yaml` 与
> `authserver/auth_config.yaml`，并放置两份内容一致的 `auth_service_token.txt`；脚本会先检查凭证文件缺失并给出可读报错。

---

## Docker 配置文件

Docker 是**备用部署方式**，不要求开箱即用：Docker 镜像用的就是项目里的
`config/config.yaml` 与 `authserver/auth_config.yaml`（auth 镜像由 `Dockerfile.auth` 的 `COPY authserver/ .`
带入；后端镜像由 `Dockerfile.backend` 只拷贝运行时目录 `config/ agent/ utils/ data_access/ mcpserver/ assets/`
与 `main.py`，不含 `authserver/`、`token_proxy/`、`front.py`，代码**不会**复制任何 `*.example.yaml`）。
**运行 Docker 前，请先按下面的“参考示例”改好这两份配置**，再 `--build`。

> 敏感文件不打进任何镜像（见 `.dockerignore`），由运行期只读挂载提供：`authserver/keys`（RS256 私钥）、
> `token_proxy/keys`、`*_service_token.txt`、`authserver/auth_smtp_password.txt`、
> `agent/utils/llm_access/*.txt`（LLM 密钥）。即在源码目录里也存在这些文件，但它们不会出现在镜像层里。

> `*.example.yaml` 只是**给人看的模板**，永远不会被代码复制或读取：
> - `config/config.example.yaml`、`authserver/auth_config.docker.example.yaml`（后者是 Docker 场景的参考）
> - `config/config.docker.example.yaml`（后端 Docker 场景的参考，库地址用宿主发布端口）

**参考 Docker 示例改 `config/config.yaml`**（本机 docker 库写 `localhost:<宿主发布端口>`，端口照抄）：

```yaml
mysql: "mysql+pymysql://root:123456@localhost:3307/singapore_land_2"
mysql_readonly: "mysql+pymysql://readonly:123456@localhost:3307/singapore_land_2"
mysql_sys: "mysql+pymysql://root:123456@localhost:3308/data_copilot_v11_land_sys"
auth:
  base_url: "http://127.0.0.1:9001"
  jwks_url: "http://127.0.0.1:9001/auth/.well-known/jwks.json"
```

**参考 `authserver/auth_config.docker.example.yaml` 改 `authserver/auth_config.yaml`**：

```yaml
auth_mysql: "mysql+pymysql://root:123456@localhost:3309/data_copilot_v11_land_auth"
```

构建时只把主机名 `localhost` 换写成 `host.docker.internal`（端口沿用配置里的值）；auth 的
`auth.base_url` / `auth.jwks_url` 里的 loopback 主机同样换成 `host.docker.internal`（端口照抄，
与具体端口无关，改 authserver 端口无需动 `Dockerfile.backend`）。库地址（querydb 3307 / sysdb 3308 / authdb 3309）
就是三个库容器的宿主发布端口。

- **改了配置就要重建镜像**：`config.yaml` / `auth_config.yaml` 是构建时打进镜像的（非挂载），改后 `--build`。

---

## 端口与互联

容器之间不共享 Docker 网络，一律走宿主机发布端口（容器内用 `host.docker.internal`）：

```
backend   -> host.docker.internal:3307 (querydb) / :3308 (sysdb) / :9001 (authserver)
authserver-> host.docker.internal:3309 (authdb)
frontend  -> host.docker.internal:8019 (backend; /auth/* 也发给 backend，再由 backend 转发 authserver)
```

> 每个 compose 文件都带 `extra_hosts: host.docker.internal:host-gateway`；Docker Desktop 自带该名字，
> Linux 由 host-gateway 提供。nginx 在启动时按 `/etc/hosts` 解析该名字（host-gateway 的 IP 在容器生命周期内稳定）。

---

## authserver（权限/令牌服务，必装）

独立容器，只连**鉴权库**（authdb，宿主 3309），不接触业务库/系统库。

**首次启动自动完成**：生成 RS256 密钥对到 `authserver/keys/`；在鉴权库建表
（`auth_user` / `refresh_token` / `admin_audit` / `email_verification` / `email_blacklist`）；
若库内无 admin，按示例 config 的 `bootstrap_admin` 建一个**首登强制改密**的 admin。

**必须两端一致的文件**：`authservice token`
- `authserver/auth_service_token.txt`（authserver 侧）
- `auth_service_token.txt`（主后端侧，仓库根目录）

两文件内容须相同（主后端→authserver 内部调用凭证）；均已被 `.gitignore` 忽略。

**邮箱注册验证（可选）**：由 `authserver/auth_config.yaml` 的 `email_verification` 控制
（Docker 参考 `authserver/auth_config.docker.example.yaml`）。`enabled=false` 时与改造前完全一致；开启后注册需邮箱验证码、
邮件含退订链接、管理员可管黑名单。SMTP 密码/授权码存 `authserver/auth_smtp_password.txt`
（与 service token 同样 `.gitignore`，**不进 YAML**）。

- **非容器**：编辑 `auth_config.yaml` 的 `email_verification` 与 `auth_smtp_password.txt`，重启 authserver 生效。
- **Docker**：`auth_config.yaml` 与 `auth_smtp_password.txt` 由 `Dockerfile.auth` 的 `COPY authserver/ .`
  在 `--build` 时打进镜像——**请在 build 前放好** `authserver/auth_smtp_password.txt`（可空）。该文件同时以
  **只读 bind mount** 挂入（`docker-compose.auth.yml`，与 service token 一样设 `create_host_path: false`，
  **宿主缺文件时 `up` 直接报错**）。启用后 auth 容器需能**出站**访问 `email_verification.smtp_port`（如 465/587）。

**改 `authserver/auth_config.yaml`**（Docker 参考 `authserver/auth_config.docker.example.yaml`）：

```yaml
auth_mysql: "mysql+pymysql://root:<密码>@localhost:3309/data_copilot_v11_land_auth"
jwt:
  access_ttl: 900        # 15min
  refresh_ttl: 604800    # 7d
bootstrap_admin:
  username: "admin"
  password: "<初始口令>"
```

**改 `config/config.yaml`**（主后端侧）：

```yaml
enable_auth: true
auth:
  base_url: "http://127.0.0.1:9001"
  jwks_url: "http://127.0.0.1:9001/auth/.well-known/jwks.json"
  issuer: "data-copilot-auth"
  audience: "data-copilot-api"
  service_token_file: "auth_service_token.txt"
```

> 后端镜像构建时会把 `auth.base_url` / `auth.jwks_url` 里的 loopback 主机名改写为 `host.docker.internal`
> （端口沿用配置里的值，即 authserver 的宿主发布端口，默认 9001；改 authserver 端口无需动 `Dockerfile.backend`）。
> 后端用同一份 `auth.base_url` 把自己的 `/auth/*` 透明反代到 authserver。

非容器启动（用本地 `authserver/auth_config.yaml`，端口仍写你的库地址，如 3306）：

```bash
cd authserver && pip install -r requirements.txt && python server.py   # 监听 :9001
```

> **启动顺序：先起 authserver，再起主后端**（`python main.py`）。主后端只持公钥、本地验签；若它启动时
> authserver 不可达，会在启动日志打印 `[ERROR] authserver JWKS is not reachable at startup`（`allow_guest=false`
> 时直接启动失败），此后取到公钥前所有 `/api/*` 都会是 401（能聊天是因为游客路径不验签）。后端会在
> authserver 可用后**按需重建公钥、自动恢复**，不必再重启后端。

```bash
docker compose -f docker/docker-compose.auth.yml -p dc-auth up -d --build   # 容器
docker compose -f docker/docker-compose.auth.yml -p dc-auth logs auth
docker compose -f docker/docker-compose.auth.yml -p dc-auth down
```

回退（临时关闭鉴权）：改示例或本地 `config/config.yaml` 的 `enable_auth: false`，主后端恢复旧行为
（无登录；编辑仅由 `enable_edit` 控制）。

---

## App 部署

### Docker

三个独立容器：`backend`（`docker-compose.backend.yml`）、`frontend`（`docker-compose.frontend.yml`）、
`auth`（`docker-compose.auth.yml`）。前端多阶段构建，无需预构建 `vue-front/dist`。

改 `config/config.yaml`（**Docker 部署前按 Docker 端口改；参考 `config/config.docker.example.yaml`**）：

```yaml
static_path: "http://<IP>:8020/"
mysql: "mysql+pymysql://root:<密码>@localhost:3307/singapore_land_2"
mysql_readonly: "mysql+pymysql://readonly:<密码>@localhost:3307/singapore_land_2"
mysql_sys: "mysql+pymysql://root:<密码>@localhost:3308/data_copilot_v11_land_sys"
```

连本机 docker 库：`<host>:<端口>` 写 `localhost:<宿主发布端口>`（querydb=3307、sysdb=3308；构建时 `localhost` 换成 `host.docker.internal`，端口照抄）；连外部库写真实地址。

> 代码执行沙箱的资源上限、文件访问与网络白名单在 **`config/sandbox.yaml`**（与 `config.yaml` 分离，随
> 镜像的 `config/` 目录一并打包，由 `config/sandbox_config.py` 加载）。改该文件同样需 `--build` 重建后端镜像。
> Docker 下沙箱网络白名单会自动追加只读库主机（改写后的 `host.docker.internal`）及其端口，无需手改。

```bash
docker compose -f docker/docker-compose.backend.yml -p dc-backend up -d --build    # 首次 / 改示例 config 后
docker compose -f docker/docker-compose.backend.yml -p dc-backend logs backend
docker compose -f docker/docker-compose.frontend.yml -p dc-frontend up -d --build  # 首次
docker compose -f docker/docker-compose.frontend.yml -p dc-frontend logs frontend
docker compose -f docker/docker-compose.backend.yml -p dc-backend down
docker compose -f docker/docker-compose.frontend.yml -p dc-frontend down
```

> 首次 `build` 前准备共享凭证：根目录 `auth_service_token.txt` 与 `authserver/auth_service_token.txt`，**内容一致**；
> 若用邮箱注册验证，再放 `authserver/auth_smtp_password.txt`（不启用时可空）。
> `authserver/keys/` 会以卷持久化到宿主机（首启自动生成密钥）。前端 nginx 将 `/auth/`、`/api/`、`/upload-*`、
> `/tmp_imgs/` **全部**反代到 `host.docker.internal:8019`（backend）；`/auth/*` 再由 backend 透明转发到 authserver。
>
> 三个凭证文件（`auth_service_token.txt`（authserver 侧）、`auth_smtp_password.txt`）以 `create_host_path: false`
> 的只读 bind mount 挂入容器：**文件缺失时 `up` 会直接报错**（`bind source path does not exist`），不会像默认行为
> 那样在宿主机静默创建一个同名**目录**。若宿主机已存在同名**目录**，请先删掉该目录、放入真正的文件，再重新 `up`。

**不改端口（默认）** —— 各 compose 文件与 `docker/nginx.conf` 用现有默认值，不用改：

```yaml
# docker/docker-compose.frontend.yml
ports: ["8020:8020"]
# docker/docker-compose.backend.yml
ports: ["8019:8019"]
# docker/docker-compose.auth.yml
ports: ["9001:9001"]
```

```nginx
# docker/nginx.conf（容器内固定端口）
listen 8020;
proxy_pass http://host.docker.internal:8019;   # backend（含 /auth/*）
```

**改端口** —— 同步改对应 compose 文件的 `ports`；改后端/ authserver 端口时同时改 `docker/nginx.conf` 的
`host.docker.internal:<后端端口>` 与示例 config 的 `auth.*`、各库 DSN。

> 三个服务端口（前端 / 后端 / authserver）的**逐文件改动清单**见文末 [「端口与默认值（均可修改）」](#端口与默认值均可修改)。

> 前端只改宿主发布端口（映射左侧，容器内仍为 8020）时，`nginx.conf` 的 `listen` 不用动。

前端 `http://localhost:8020/`，后端 `http://localhost:8019/`。

### front.py + main.py

`python main.py`（后端）+ `python front.py`（前端静态 + 反向代理）。前置：先构建前端产物（见 [`vue-front/README.md`](../vue-front/README.md)）。

改 `config/config.yaml`（**本地运行用这份**）：`static_path`、`mysql` / `mysql_readonly` / `mysql_sys`（写你本地库地址，如 `localhost:3306`）。

```bash
python main.py      # 后端（另一个终端）
python front.py     # 前端 → http://localhost:<前端端口>/
```

> **顺序**：`python main.py` 前先确认 authserver（`:9001`）已在运行（见上）；否则主后端取不到验签公钥，登录后 `/api/*` 会一直 401（能聊天是因为游客路径不验签）。

**不改端口（默认）** —— `front.py` 顶部常量用默认值，不用改：

```python
# front.py
BACKEND_URL = ""        # 留空 → 按 config.yaml 的 server_host / server_port 推导
FRONT_PORT = 8020
```

**改端口** —— 改 `front.py` 的 `FRONT_PORT`：

```python
# front.py
FRONT_PORT = <前端端口>
```

> 这里指前端端口；后端端口只需改 `config.yaml` 的 `server_port`，`BACKEND_URL` 留空会自动跟随。
>
> 三个服务端口（前端 / 后端 / authserver）的**逐文件改动清单**见文末 [「端口与默认值（均可修改）」](#端口与默认值均可修改)。

改 `config.yaml` 后重启 `python main.py`。

---

## MySQL 部署

三个独立 MySQL 容器（querydb / sysdb / authdb），各自首次启动执行对应初始化脚本：

| 容器 | 初始化脚本 | 建的东西 |
|------|-----------|----------|
| querydb(3307) | `docker/docker-init.querydb.sql` | 业务库 `singapore_land_2` + 只读账号 `readonly` |
| sysdb(3308) | `docker/docker-init.sysdb.sql` | 系统库 `data_copilot_v11_land_sys`（含系统表、`user_profile`、`brief_info` 占位） |
| authdb(3309) | `docker/docker-init.authdb.sql` | 鉴权库 `data_copilot_v11_land_auth`（建库；其表由 authserver 启动时创建） |

改（按需）：

```yaml
# docker/docker-compose.{querydb,sysdb,authdb}.yml
MYSQL_ROOT_PASSWORD: "<密码>"      # 与示例 config（或 auth 示例）一致
ports:
  - "<宿主发布端口>:3306"
```

```sql
-- docker/docker-init.querydb.sql
CREATE DATABASE IF NOT EXISTS singapore_land_2 ...                 -- 库名，与示例 config 一致
CREATE USER IF NOT EXISTS 'readonly'@'%' IDENTIFIED BY '<密码>';  -- 与示例 config 的 mysql_readonly 一致
```

```bash
docker compose -f docker/docker-compose.querydb.yml -p dc-querydb up -d
docker compose -f docker/docker-compose.sysdb.yml   -p dc-sysdb   up -d
docker compose -f docker/docker-compose.authdb.yml  -p dc-authdb  up -d
docker compose -f docker/docker-compose.sysdb.yml   -p dc-sysdb   logs sysdb
docker compose -f docker/docker-compose.querydb.yml -p dc-querydb down        # 停止
docker compose -f docker/docker-compose.querydb.yml -p dc-querydb down -v     # 删数据卷、重建空库（慎用）
```

### 非容器

已装好的 MySQL + 仓库根目录 `init.sql`（只建系统表 + `brief_info`，不建库、不建只读账号）。

改 `config/config.yaml` 的 `mysql` / `mysql_readonly` / `mysql_sys` 指向该库（本地运行用这份）。

```bash
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS singapore_land_2 DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS data_copilot_v11_land_sys DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS data_copilot_v11_land_auth DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
mysql -u root -p data_copilot_v11_land_sys < init.sql
mysql -u root -p -e "CREATE USER IF NOT EXISTS 'readonly'@'%' IDENTIFIED BY '123456'; GRANT SELECT, SHOW VIEW ON singapore_land_2.* TO 'readonly'@'%'; FLUSH PRIVILEGES;"
```

> `readonly` 用于只读查询（`exe_sql` 及探索类读取），`init.sql` 不建，需自行执行；`main.py` 启动时也会自动补建缺失的系统表。

---

## 端口与默认值（均可修改）

对外只有**三个服务端口**（数据库端口属数据层，见本节末尾）：

- 前端 `8020`、后端 `8019`、authserver `9001`。
- 数据流：`前端 → 后端 → authserver`（前端不直连 authserver）。

| 服务 | 默认端口 | 对外地址示例 |
|------|----------|--------------|
| 前端 | **8020** | `http://localhost:8020/` |
| 后端 | **8019** | `http://localhost:8019/` |
| authserver | **9001** | 仅后端访问（`http://127.0.0.1:9001`） |

下面按“改哪个端口要动哪些文件”列出（只列运行时真正读取的文件；`Docker` 行仅容器部署需同步，`仅 dev` 行只在 `npm run dev` 时需要）。

### 改「后端端口」（默认 8019）

| 文件 | 改什么 | 场景 |
|------|--------|------|
| `config/config.yaml` | `server_port` | 必改（生效点；直跑与 `front.py` 都读它） |
| `config/config.yaml` | `static_path` | 若对外经后端端口访问；若只经前端暴露则填前端端口 |
| `docker/docker-compose.backend.yml` | `ports: "8019:8019"` + healthcheck 里的 `127.0.0.1:8019` | Docker |
| `docker/nginx.conf` | 5 处 `proxy_pass http://host.docker.internal:8019;`（`/auth/`、`/api/`、`/upload-csv/`、`/upload-txt/`、`/tmp_imgs/`） | Docker |
| `vue-front/.env` | `DEV_PROXY_TARGET=http://127.0.0.1:<后端端口>` | 仅 dev |
| `docker/Dockerfile.backend` | `EXPOSE 8019` | Docker（声明性，可改可不改） |

> `front.py` **不用改**：`BACKEND_URL` 留空时按 `config.yaml` 的 `server_host` / `server_port` 自动推导。

### 改「前端端口」（默认 8020）

| 文件 | 改什么 | 场景 |
|------|--------|------|
| `front.py` | `FRONT_PORT = 8020` | 直跑 |
| `docker/nginx.conf` | `listen 8020;` | Docker |
| `docker/docker-compose.frontend.yml` | `ports: "8020:8020"` | Docker |
| `config/config.yaml` | `static_path` | 若对外经前端端口访问，须与前端端口一致 |

> `docker/nginx.conf` 里的 `proxy_pass ...:8019` 是**后端**端口，不随前端端口改动。

### 改「authserver 端口」（默认 9001）

| 文件 | 改什么 | 场景 |
|------|--------|------|
| `authserver/auth_config.yaml` | `server.port` | 必改（生效点） |
| `config/config.yaml` | `auth.base_url` + `auth.jwks_url` | 必改（后端唯一指向 authserver 处） |
| `docker/docker-compose.auth.yml` | `ports: "9001:9001"` + healthcheck `127.0.0.1:9001/health` | Docker |
| `docker/Dockerfile.auth` | `EXPOSE 9001` | Docker（声明性） |

> 前端侧（`docker/nginx.conf` / `front.py` / `vue-front/.env` / `vue-front/vite.config.js`）**一概不动**——前端不直连 authserver。

> **Docker 注意**：以上 `config.yaml` / `auth_config.yaml` / `nginx.conf` 都是构建时打进镜像的，改端口后必须 `--build` 重建对应镜像并重建容器（`restart` 不会生效）。

### 数据库端口（属数据层，与上面三个服务端口相互独立）

| 端口 | 默认 | 改哪里 |
|------|------|--------|
| querydb 宿主发布 | `3307` | `docker/docker-compose.querydb.yml` 的 `ports`（同步 `config/config.yaml` 的 `mysql` / `mysql_readonly` DSN 端口） |
| sysdb 宿主发布 | `3308` | `docker/docker-compose.sysdb.yml` 的 `ports`（同步 `config/config.yaml` 的 `mysql_sys` DSN 端口） |
| authdb 宿主发布 | `3309` | `docker/docker-compose.authdb.yml` 的 `ports`（同步 `authserver/auth_config.yaml` 的 `auth_mysql` DSN 端口） |
| MySQL 容器内 | `3306` | 三个库 compose 文件的 `ports` 右侧 |

---

## 故障排查

| 现象 | 原因 / 处理 |
|------|------|
| 前端页面 404 / 空白 | `vue-front/dist` 未构建。Docker 走多阶段构建不受影响；front.py + main.py 需先构建前端产物（见 [`vue-front/README.md`](../vue-front/README.md)） |
| SSE 逐字输出卡顿/一次性出现 | 反向代理缓冲未关闭。Docker 需 `proxy_buffering off;`（`docker/nginx.conf` 已配置）；front.py 已设 `X-Accel-Buffering: no` |
| 聊天里的图片 / 下载 / 交互链接点不开（指向 `localhost` / `127.0.0.1`） | 这些 URL 基于 `config/config.yaml` 的 `static_path`；设为浏览器可达的前端地址（如 `http://<服务器IP>:8020/`） |
| 上传报 `413 Request Entity Too Large` | nginx 请求体上限，`docker/nginx.conf` 已设 `client_max_body_size 60m;`（≥ 后端上限 CSV 50MB / 文档 20MB） |
| 上传文档无响应 / 504 | `/upload-txt/` 做 LLM 注释生成，`docker/nginx.conf` 的 `/upload-txt/` 已设 `proxy_read_timeout 600s` |
| SSE / 长任务超过 10 分钟被中断 | `proxy_read_timeout` / `PROXY_TIMEOUT` 默认 600s；分别改 `docker/nginx.conf`、`front.py` 文件开头的 `PROXY_TIMEOUT` |
| 前端 nginx 502 / 后端不可达 | 确认 backend 容器已起且 8019 已发布；前端容器能解析 `host.docker.internal`（compose 已含 extra_hosts）；同时确认该容器已连宿主机 8019 端口 |
| 后端连不上库 | 确认对应库容器已起且端口已发布（querydb 3307 / sysdb 3308）；示例 config 的 DSN 端口写的是宿主发布端口 |
| 接口返回 `429`（响应体 `code: llm_token_limit`） | 触发了 LLM token 限额（`enable_llm_token_limit`）：调用方近 24 小时（滚动窗口）`llm_log` 的 token 用量已达其限额（登录用户为 `user_profile.token_limit` 或 config `llm_token_limit_default`；游客为 `llm_token_limit_guest`）。调大对应限额、关闭 `enable_llm_token_limit`，或等待滚动窗口滑出。仅调用 LLM 的接口会出现，前端按 interrupt 暂停 |
| 后端一直卡在 `Waiting for MySQL to be ready` | 确认查询库（querydb 3307）可达且示例 config 的 DSN 端口写对（本机 docker 库写宿主发布端口）；库名与 `docker-init.querydb.sql` 一致；必要时 `docker compose -f docker/docker-compose.querydb.yml -p dc-querydb down -v` 重初始化 |
| 登录/编辑接口返回 401（`code: unauthorized`） | 未携带或 token 失效。确认已登录；主后端能否访问 `auth.jwks_url`；token 是否过期（access 15min，会自动刷新） |
| **能聊天（游客）、但登录后所有 `/api/*` 一直 401** | **authserver 未就绪**：主后端只持公钥本地验签，取不到公钥就把每个 token 当成无效（静默 401）。**先起 authserver、再起后端**（启动顺序见上）；后端会在 authserver 可用后按需重建验签公钥、**自动恢复**，无需再重启后端。启动日志出现 `[ERROR] authserver JWKS is not reachable at startup` 或 `[authserver] JWKS ...` 即此。authserver 侧依赖（如缺 `argon2-cffi`）会让 authserver 启动即崩，需在 authserver 自己的环境 `pip install -r authserver/requirements.txt` |
| 编辑类接口返回 403（`code: forbidden`） | 当前账号不是 admin。用 admin 登录；`enable_edit` 总开关也须为 true |
| 用户管理接口返回 503 / `Auth service is not configured` | 示例 config 的 `auth.base_url` 或 `auth_service_token_file` 缺失/不符；确认 authserver 容器已起（9001 已发布）、两端 service token 内容一致 |
| 容器 `up` 报 `bind source path does not exist`，或宿主机出现 `auth_service_token.txt` 目录 | 共享凭证文件未放置。放好根目录 `auth_service_token.txt` 与 `authserver/auth_service_token.txt`（内容一致）；若宿主机已存在同名**目录**，先删除该目录再重试（挂载已设 `create_host_path: false`，缺失时直接报错而非建目录） |
| authserver 连不上鉴权库 | 确认 authdb 容器已起且 3309 已发布；`authserver/auth_config.yaml` 的 `auth_mysql` 端口写 3309；authserver 容器能解析 `host.docker.internal` |
| authserver 启动报 `Unknown database` | 正常情况下 authserver 会**自动建库**；仅当该账号无 `CREATE DATABASE` 权限时才需手动 `CREATE DATABASE IF NOT EXISTS data_copilot_v11_land_auth DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci`（Docker 由 `docker-init.authdb.sql` 建） |
| authserver 退出 / 复用旧 admin 口令 | 删掉 `authserver/keys/` 会换密钥（旧 token 全失效）；忘记 admin 口令可清空 `auth_user` 表后重启，按 `bootstrap_admin` 重建 |
| LLM 调用鉴权失败 | 缺少 `agent/utils/llm_access/<key_file>`；该目录是只读挂载，补上后**重启/重建容器**即可（Docker 无需 `--build` 重建镜像），非 Docker 场景重启后端 |
| 改了示例 config 后容器行为未变 | 容器用的是构建时打包的示例 config，需 `docker compose -f docker/docker-compose.backend.yml -p dc-backend up -d --build` 重建后端镜像 |
| 街景/静态地图截图失败 | 后端镜像 `playwright install` 有 120s 超时，超时被跳过（构建日志有 WARNING），该功能运行时不可用；另需沙箱资源够用（`config/sandbox.yaml` 的 `code_exec.max_memory_mb` / `max_processes`），过小会导致 Chromium 启动即被 `TargetClosedError` 杀掉 |
