# 配置与模型格式

## 1. 系统配置 `config/config.yaml`

```yaml
# 服务端口与绑定地址
server_port: 8019
server_host: "0.0.0.0"

# 用户业务数据库（用于查询分析，同时供需修改数据库的功能使用，如建表、改注释、导入）
mysql: "mysql+pymysql://root:123456@localhost:3306/singapore_land_2"

# 业务数据库只读用户（可选）：exe_sql 执行 SELECT/SHOW 等只读 SQL 时使用该账号，
# 仅需 SELECT、SHOW VIEW 权限（可 show 表与视图）；留空或删除则不再启用只读查询（不会回退到 mysql，exe_sql 将被禁用）。
mysql_readonly: "mysql+pymysql://readonly:123456@localhost:3306/singapore_land_2"

# 系统数据库（会话日志、知识库、操作审计）
mysql_sys: "mysql+pymysql://root:123456@localhost:3306/data_copilot_v11_land_sys"

# 单条 SQL 超时秒数（业务库）：限制一条 SELECT 的最长执行时间，防止失控查询长期占用连接。
# 对只读 engine（exe_sql / 结构探索，含沙箱内）与特权 engine 都生效（MySQL 会话级 max_execution_time，仅 SELECT）。
# 设为 0 或删除则关闭。
sql_query_timeout: 60

# 业务库连接的 socket 读写超时秒数：与单条查询超时相互独立，专防“卡死”的连接，不打断正常的慢查询。
# 缺省（未配置）时取代码默认值 300；设为 0 则关闭。
sql_socket_timeout: 300

# 静态文件 URL 前缀（部署时改为服务器实际地址，如 http://your-server-ip:8020/）
# 以本文件为唯一来源；主进程不读取任何环境变量（唯一例外是沙箱子进程，经 CODE_EXEC_CONFIG 读取瘦身配置，见下）。
static_path: "http://127.0.0.1:8019/"
# 静态文件固定存储在项目根目录 tmp_imgs/ 下（不可配置）

# 大模型（多模型配置，前端可选择切换，列表第一个为默认）
llm_models:
  - id: "deepseek-v4.1-flash"            # 唯一标识（默认取 name），供前端切换接口引用
    name: "DeepSeek V4.1 Flash"          # 自定义模型名称（前端下拉框显示）
    model: "deepseek-v4.1-flash"         # 实际调用的模型名称
    url: "https://tokenhub.tencentmaas.com/v1"  # OpenAI 兼容接口地址
    key_file: "api_key_openai.txt"       # key 文件名（agent/utils/llm_access/ 目录下），不填用默认 api_key_openai.txt
    supports_images: true                # 是否支持图片多模态输入；为 true 时会把 blackboard recent_generated_images / selected_images 区域的图片随请求上传
    reasoning_effort: ["none", "low", "high", "max"]  # 前端 Depth 下拉选项，默认选中第一个；不填/[] 则该项不可用
    style_temperature: {Formal: 0.2, Casual: 0.7, Technical: 0.1}  # 前端 Style 下拉，默认 Default；不填/{} 则该项不可用
    extra_params: {"max_tokens": 393216}  # 该模型专属额外请求参数
  - id: "deepseek-v4-flash"
    name: "DeepSeek V4 Flash"
    model: "deepseek-v4-flash"
    url: "https://tokenhub.tencentmaas.com/v1"
    key_file: "api_key_openai.txt"
    supports_images: false
    reasoning_effort: ["none", "low", "high", "max"]
    style_temperature: {Formal: 0.2, Casual: 0.7, Technical: 0.1}
    extra_params: {"max_tokens": 393216}
  - id: "glm-5.3-flash"
    name: "glm5.3 flash"
    model: "glm-5.3-flash"
    url: "https://tokenhub.tencentmaas.com/v1"
    key_file: "api_key_openai.txt"
    supports_images: true
    style_temperature: {Formal: 0.2, Casual: 0.7, Technical: 0.1}
    extra_params: {}                     # {} 或删除表示使用模型默认行为；无对应选项时下拉禁用
  - id: "glm-5.3-flashx"
    name: "glm5.3 flashx"
    model: "glm-5.3-flashx"
    url: "https://tokenhub.tencentmaas.com/v1"
    key_file: "api_key_openai.txt"
    supports_images: true
    reasoning_effort: ["low", "high", "max"]
    extra_params: {}

# Depth 默认选中列表第一个，Style 默认选中 Default（不额外上传 reasoning_effort/temperature）。
# extra_params 若也含 reasoning_effort 或 temperature，最终合并时以 extra_params 为准。
# supports_images 未配置时默认 false；为 true 时前端 Images 开关可用且默认开启，
# 请求会把 blackboard recent_generated_images / selected_images 区域中的图片作为 image_url 内容提交给模型（recent_generated_images 在前，selected_images 在后；selected_images 含 `select_images` 选中与用户上传的图片）。
# 请求 meta.use_images=false 可临时关闭图片提交；不支持的模型开关置灰且始终不提交图片。

# extra_params 说明（各模型单独配置，透传给 OpenAI 兼容接口的扩展字段）：
# DeepSeek 官方文档（api-docs.deepseek.com/zh-cn/guides/thinking_mode）：
#   关闭思考  -> {"thinking": {"type": "disabled"}}
#   思考强度  -> reasoning_effort: "none" / "low" / "high" / "max"
# 其他厂商（参数各不相同，网关可能透传/忽略/报错）：
#   GLM-5.3          -> {"thinking": {"type": "enabled"}, "reasoning_effort": "low"|"high"|"max"}（默认 max）
#   OpenAI gpt-5/o 系-> 无法完全关闭，用 {"reasoning_effort": "low"}
# 设 {} 或删除该项则保持模型默认行为

# 功能开关
enable_mcp: true              # MCP 外部工具
enable_base_knowledge: true   # 基础知识库检索
enable_target_knowledge: false # 目标文档模板知识（target_knowledge.md）注入 Think/Observe/代码生成等提示词
enable_web_search: true       # 联网搜索
enable_fetch_url: true        # 网页内容抓取
enable_web_access_log: true    # 记录 web_search / fetch_webpage 调用到系统库 web_access_log 表（session_id、关键词/URL、成功与否、耗时、结果 JSON）
enable_edit: true             # 数据/知识编辑（设为 false 时前端隐藏 Data、Knowledge 页面，后端对应接口返回 403）
enable_auth: true             # 鉴权总开关：true 时编辑类接口需 admin 登录；false 回退旧行为（仅受 enable_edit 控制）
allow_guest: true             # false 时强制登录：所有 chat/查询/上传接口都需登录，游客被拒（401/跳 /login）；enable_auth=false 时忽略
auth:                         # 鉴权服务集成（enable_auth=true 时 jwks_url/issuer/audience/service_token_file 四项必填；base_url 缺失不中止启动，但内部调用会 503，建议填）
  base_url: "http://127.0.0.1:9001"                       # authserver 地址（内部调用 + /auth/* 透明反代目标）
  jwks_url: "http://127.0.0.1:9001/auth/.well-known/jwks.json"  # 公钥集（本地验签）
  issuer: "data-copilot-auth"
  audience: "data-copilot-api"
  service_token_file: "auth_service_token.txt"            # 与 authserver 共享的内部凭证
  timeout: 5                                              # 内部调用超时（秒）
max_steps: 999                # 前端 Agent 循环步数上限（0 表示不限制；由前端按本值控制，后端仅返回该配置）
enable_code_sandbox: true     # LLM 生成代码是否走沙箱子进程（true，推荐）；false=主进程直接 exec（旧行为，无隔离）
image_downsample: "except_observe"  # 多模态图片降采样策略：all=所有阶段降；except_observe=除 observe 阶段外都降（默认）；generated_only=只降上一次代码执行生成的图片，select/上传的图片不降；none=全部不降
image_max_dimension: 1568      # 降采样后图片长边上限（px，保持宽高比）；<=0 时等效不降
enable_perf_log: true          # 写接口性能指标到 perf_log.csv
enable_llm_log: true           # 记录每次 LLM 调用到系统库 llm_log 表（时间、session_id、去除图片base64的输入JSON、输出、token 统计、首字符延迟、总耗时）
enable_llm_token_limit: false  # 开启 LLM token 限额（按调用方近 24h 用量，超限接口返回 429）
llm_token_limit_default: 1000000000  # 登录用户默认限额（近 24h token 数；本人 user_profile.token_limit 未设置时生效；0=不限）
llm_token_limit_guest: 1000000000    # 游客（uid=NULL）固定限额（对所有游客会话的合并用量；0=不限）
enable_sandbox_log: true       # 写沙箱审计日志到 sandbox_audit.log（每次沙箱启动/每次拒绝，含时间戳与 session_id）
```

> 下列示例中的取值（如 `enable_mcp`、`enable_target_knowledge`、`max_steps`、`enable_llm_token_limit`、`image_downsample`、`llm_models` 清单等）仅为**示例**，实际以仓库中的 `config/config.yaml` 为准（如已启用的模型数量、`image_downsample` 档位等可能与示例不同）。

> 图片能力需以模型供应商实际支持为准。当前仓库配置中 `deepseek-v4.1-flash`、`glm-5.3-flash`、`glm-5.3-flashx` 已开启 `supports_images: true`；`deepseek-v4-flash` 为 `false`。

### 多模态图片降采样（`image_downsample` / `image_max_dimension`）

提交给支持多模态的模型前，对**本地加载**的图片（`tmp_imgs` 文件名 / 本机 `/tmp_imgs/` URL）按长边做等比降采样，以削减视觉 token 成本；**只改变发给模型的字节，不改磁盘文件**。外部 `http(s)` 与 `data:` 图片原样透传（不下载、不重解码）。

- `image_downsample`：四档策略
  - `"all"`：think/action/act/observe/文档生成所有阶段都降采样；
  - `"except_observe"`（默认）：除 `observe` 阶段外都降采样——observe 复盘执行结果，保留全分辨率；其余阶段用缩小图；
  - `"generated_only"`：按图片来源逐张判断——只降采样黑板 `recent_generated_images` 区域（上一次代码执行生成）的图片，`selected_images` 区域（`select_images` 选中或用户上传）的图片保持原分辨率；同一图片同时存在于两个区域时以 `selected_images` 为准（不压缩）；
  - `"none"`：永不降采样（原分辨率提交）。其他/缺失值按 `except_observe` 处理。
- `image_max_dimension`：降采样后长边上限（px，默认 1568）；图片长边已不大于该值时原样提交；设为 `0`（或 `image_downsample: "none"`）等效关闭降采样。JPEG 保持 JPEG（质量 85），其余转为 PNG。
- 仅当模型 `supports_images: true` 且请求 `meta.use_images` 开启时，上述策略才生效。
- 当前阶段由 HTTP 中间件按请求路径（`/api/<phase>/...`）写入上下文（`agent/utils/llm_access/LLM.py` 的 `set_current_phase`/`get_current_phase`）；实现见 `agent/utils/llm_access/image_input.py` 的 `resolve_image_max_dimension` 与 `_downscale_image_bytes`。

### LLM token 限额（`enable_llm_token_limit` / `llm_token_limit_default` / `llm_token_limit_guest`）

- **数据源**：`llm_log` 表（`total_tokens`、`created_at`）。窗口为**滚动 24 小时**（当前时刻往前 24h），阈值在 Python 侧按本地时间计算（与写入一致）。
- **限额来源**：
  - 登录用户：本人生效限额 = `user_profile.token_limit`（若已设置），否则 config `llm_token_limit_default`；
  - 游客（`uid=NULL`）：config `llm_token_limit_guest`，**对全体游客会话的合并用量**判定（游客之间不区分）。
  - `0` 表示不限（跳过检查）。
- **检查粒度**：仅在**调用 LLM 的接口**入口检查**一次**（`enable_llm_log` 为 false 时直接放行）。同一次 API 请求内部的多次 LLM 调用/重试**不再检查**，但仍照常计入 `llm_log`、算进这 24 小时的总量。
- **生效范围**：仅这些接口被拦截（前缀匹配）：`/api/think/stream/`、`/api/action/stream/`、`/api/act/stream/`、`/api/observe/stream/`、`/api/generate-and-execute/stream/`、`/api/plain-chat/stream/`、`/api/generate-document/stream/`（含 `/unified/`、`/from-yaml/`）、`/api/generate-document/generate-yaml-outline/`、`/upload-txt/`。不调用 LLM 的接口（`exe-sql`、`db-*`、`finalize`、`yaml-to-prompt`、注释管理等）完全不受影响。
- **超限响应**：`HTTP 429`，响应体 `{"error": "...", "code": "llm_token_limit"}`，在 SSE 开始之前返回。前端把该错误当作 interrupt 处理（暂停当前轮，展示报错，可 Continue），不会终止会话。
- **限额维护**：`user_profile.token_limit`（`INT NULL`）为每用户值，`NULL`＝用 config 默认，`0`＝不限；admin 经 `PATCH /api/admin/users/{uid}` 或 `POST /api/admin/users/` 设置，用户本人在 `/api/profile/` 只能查看（`token_limit_effective`）。
- **性能**：`llm_log.created_at` 由模型声明 `index=True`（索引名 `ix_llm_log_created_at`），新建库时由 `create_all` 创建。
- **边界**：查询失败/系统库不可用时 fail-open（放行）；日志在调用结束后才写入，因此并发或边界请求可能略微超出阈值；依赖 `enable_llm_log=true`。

**DSN 格式**: `mysql+pymysql://用户名:密码@主机:端口/数据库名`

> **只读用户说明**：`mysql_readonly` 用于**所有只读查询**——既包括 `exe_sql` 执行的 SELECT/SHOW，也包括探索类读取（`explore_schema` 的库结构/样例、字段筛选、`plain_chat` 等）以及会发起只读查询的自定义函数，均通过 `read_only_engine` 走该账号；建表、改注释、导入等改库功能仍使用 `mysql`。当 `mysql_readonly` 缺失时 `exe_sql` 被禁用（不回退特权账号），但 `read_only_engine` 会回退到主账号 `mysql` 以保证探索类读取仍可用。
> 创建只读账号（仅需可 show 表和视图）：
> ```sql
> CREATE USER 'readonly'@'%' IDENTIFIED BY '123456';
> GRANT SELECT, SHOW VIEW ON singapore_land_2.* TO 'readonly'@'%';
> FLUSH PRIVILEGES;
> ```
> `SELECT` 覆盖查询与 `SHOW TABLES/COLUMNS`，`SHOW VIEW` 覆盖视图定义（`SHOW CREATE VIEW`）。

**单一来源**：以上配置项**只**来自本文件，主进程不读取任何环境变量；唯一例外是**沙箱子进程的配置路径**可由环境变量 `CODE_EXEC_CONFIG` 覆盖（由 `config/get_config.py` 读取、`sandbox/executor.py` 每次执行前注入并指向临时生成的瘦身配置；主进程从不设置它，详见 `docs/code_execution_sandbox.md`）。`static_path`、`server_host`/`server_port`、`mysql*` 等如需变更，请直接修改本文件并重启（Docker 部署需重建镜像）。

### 认证鉴权（`enable_auth` / `auth`）

- **令牌模型**：authserver 用私钥签发 **RS256** JWT（`access_ttl` 默认 900s，`refresh_ttl` 默认 604800s）。
  主后端只持公钥（`jwks_url`），本地验签；不接触鉴权库。
- **数据分离**：敏感身份信息（用户名/邮箱/口令/角色/状态）只在 authserver 的 `auth_mysql` 库；
  一般信息（`user_profile`：display_name/description/gender/birthday/avatar）在主后端系统库 `mysql_sys`，
  用 **uid** 关联（跨库无外键，可能在**不同主机**，故不做 JOIN）。
- **`enable_auth=false`**：主后端不验签、`/api/profile` 与 `/api/admin/*` 不可用（401），编辑类仅受 `enable_edit` 控制——用于回退。
- **`allow_guest`（默认 `true`）**：`false` 时**强制登录**——所有 chat/查询/上传接口都要求有效 token（游客 `401` `code: login_required`），仅 `/api/config`、`/api/models/` 保持公开供前端启动并跳转 `/login`；`enable_auth=false` 时该项无效（此时人人都是 guest）。
- **校验**：`enable_auth=true` 时 `auth.jwks_url`/`issuer`/`audience`/`service_token_file` 缺失会**中止启动**（`config/get_config.py`）。`auth.base_url` **不在该必填校验内**（缺失不会中止启动），但主后端据此向 authserver 发起内部调用（`/api/admin/*` 用户管理聚合），缺失时相关接口运行期返回 `503`，故 `enable_auth=true` 时仍应配置。
- **吊销**：停用/改密使 `token_version+1`（角色在创建时固定、不可更改，故不构成吊销触发）；主后端对编辑类请求缓存 45s 校验 `token_version`/`status`，authserver 不可达时 fail-open（token 密钥仍已验签，风险由短 TTL 兜底）。
- **authserver 自身配置**：独立文件 `authserver/auth_config.yaml`（含 `auth_mysql`、`jwt.*`、`bootstrap_admin`、`login_max_failures`，以及可选的 `email_verification`），详见 [`authserver/README.md`](../authserver/README.md)。
- **邮箱注册验证（`email_verification`，authserver 侧）**：`enabled` 总开关（`false` 时注册行为与改造前完全一致）、`on_smtp_error` 发信失败策略（`allow` 回退关闭 / `block` 拒绝注册）、SMTP 主机/端口/加密/账号/发件地址、`smtp_password_file`（密码/授权码存 txt，与 service token 同样 `.gitignore`）、验证码 TTL/位数/限流、`unsubscribe_base_url`。主后端**不读该文件**，而是经 `auth.base_url` 请求 authserver `GET /auth/email/status`，转述为 `/api/config` 的 `email_verification` 字段（60s 缓存，失败按关闭）供前端决定是否渲染验证码输入。

### LLM 代码执行沙箱 `config/sandbox.yaml`

沙箱（执行 LLM 生成代码的一次性子进程）的设置**独立于此文件**（由 `config/sandbox_config.py`
加载），与主配置分离；**代码内不写默认值**，缺必需键会以 `SandboxError(kind="config_error")` 报错。

```yaml
code_exec:            # 资源上限
  timeout: 600        # 总超时秒数
  max_memory_mb: 8192 # 内存上限（POSIX RLIMIT_AS / Windows Job Object）
  cpu_rate: 120       # CPU 秒上限（POSIX RLIMIT_CPU）
  max_processes: 512  # 进程/线程上限（POSIX RLIMIT_NPROC）
  max_file_mb: 64     # 单文件大小上限（POSIX RLIMIT_FSIZE）
  max_df_rows: 50000  # DataFrame 超过则截断
  max_line_mb: 20     # 单条协议行上限

file_access:          # 运行期文件访问白名单（子进程 audit hook）
  allow_write_dirs: ["tmp_imgs"]   # 可读写目录
  allow_read_dirs: ["assets"]      # 只读目录（写被拒）
  allow_read_files: ["config/mcp_servers.yaml"]  # 只读文件
  deny_paths:                      # 一律拒绝（读+写，优先级最高），支持 glob
    - "config/config.yaml"
    - "config/sandbox.yaml"
    - "agent/utils/llm_access/*.txt"
  code_exts: [".py", ".pyc", ".pyd", ".so", ".dll", ".whl"]  # 项目根内源码后缀（只读，供 import）
  python_libs: true      # 允许读 Python 安装目录（stdlib/site-packages，import 必需）
  matplotlib_cache: true # 允许读写 matplotlib 缓存目录
  temp_dir: true         # 允许读写 OS 临时目录（Playwright 截图、asyncio 自管道等依赖；设 false 则禁止）

network:              # 运行期网络白名单（子进程 audit hook）
  allow_hosts: ["localhost", "127.0.0.1", "onemap.gov.sg", "openstreetmap.org", "streetdirectory.com", "duckduckgo.com"]
  allow_ports: [80, 443, 3306]
  allow_loopback: true   # true 时 loopback（localhost/127.0.0.1/::1）不受 allow_ports 端口门禁；false 则一并按端口过滤
```

- `allow_hosts` / `allow_ports` 支持 `"*"`（放行全部）；运行期自动追加只读库、各 LLM API、SSE MCP
  的主机与端口；`fetch_webpage` 抓取的任意外部站点需手动加入 `allow_hosts`。
- `allow_loopback` 为 true（默认）时 loopback 目标不受 `allow_ports` 端口门禁（子进程类工具如
  Playwright/asyncio 的自管道会用随机临时端口），是否可达仍由 `allow_hosts` 决定；设为 false 则
  loopback 也按 `allow_ports` 过滤。
- 此白名单**只作用于沙箱内运行的代码**；`web_search` / `fetch_webpage` 作为 action 在主进程运行，不受限。
- 子进程**不持有 API key**：LLM 调用由子进程经协议回传父进程，父进程用 key 真调（见 `docs/code_execution_sandbox.md`）。
- 沙箱审计日志由主配置 `enable_sandbox_log` 控制：每次沙箱**启动**与每次**拒绝**（运行期文件/网络拦截、或 AST 策略拒绝）都会以 JSON 行追加到 `sandbox_audit.log`（含时间戳与 `session_id`）。详见 `docs/code_execution_sandbox.md`。
- 详见 `docs/code_execution_sandbox.md` 与 `docs/sandbox_init_and_lifecycle.md`。

---

## 2. 前端环境变量 `vue-front/.env`

```env
VITE_API_BASE=/api
DEV_PROXY_TARGET=http://127.0.0.1:8019
```

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `VITE_API_BASE` | `/api` | API 路径前缀（`VITE_` 前缀会被注入到客户端产物） |
| `DEV_PROXY_TARGET` | `http://127.0.0.1:8019` | **仅** `npm run dev` 的 Vite 反向代理目标；非 `VITE_` 前缀，不注入客户端。可用同名进程环境变量覆盖（容器内 dev 用，见 [`../vue-front/docker.md`](../vue-front/docker.md) 的 `Dockerfile.dev`） |

`vite.config.js` 将 `/api`、`/upload-csv`、`/upload-txt`、`/tmp_imgs` 与 `/auth` 全部代理到 `DEV_PROXY_TARGET`
指定的后端；`/auth/*` 再由后端透明转发给 authserver。生产环境由 `front.py` 或 nginx 承担相同代理职责，浏览器端一律使用**同源相对
地址**（`window.location.origin`），因此**不会把后端地址固化进产物**，无需为不同服务器重新构建。
后端生成的绝对 URL（文档下载链接、聊天正文中的图表图片、交互图/CSV 链接、静态地图等）由后端
`static_path` 拼接、经 SSE 下发后由前端渲染，部署时须把 `config/config.yaml` 的 `static_path` 设为
浏览器可达的前端地址（nginx 与 front.py 均透传 `/tmp_imgs/`）。

---

## 3. MCP 服务器

配置与启动详见独立文档 [MCP 服务器指南](mcp_servers.md)（`config/mcp_servers.yaml`、`mcpserver/` 下的启动方式与新增步骤）。

---

## 4. 请求模型（Pydantic Schemas）

### 统一请求信封

JSON `POST/PUT/PATCH` 的 HTTP 请求体**必须**使用 `{meta, data}` 信封（模型调用选项只能通过信封传入）；缺少 `meta`(对象) 或 `data` 字段的 JSON 请求返回 `400`（`code` 为 `envelope_required`）。携带信封时请求体为：

```json
{
  "meta": {
    "model": "glm-5.3-flash",
    "reasoning_effort": "max",
    "style": "Casual",
    "use_images": true
  },
  "data": {
    "question": "分析上个月销售趋势",
    "session_id": "xxx"
  }
}
```

- `meta` 只包含模型调用选择：`model`、`reasoning_effort`、`style`、`use_images`；为空字符串表示 `Default`。
- `use_images` 控制是否随请求上传 blackboard 图片，仅对 `supports_images` 为 true 的模型生效；未携带时按模型能力取默认值（支持则为 true，不支持则为 false）。前端 Images 开关的状态会缓存在 localStorage 并随每次请求发送。
- 后端中间件读取 `meta` 后只把 `data` 交给原 Pydantic 接口，因此下文各请求模型的示例均表示 `data` 内容。
- 缺少 `{meta, data}` 信封的 JSON POST/PUT/PATCH 请求会被拒绝（HTTP 400，`code` 为 `envelope_required`）；旧的普通 JSON 请求体不再兼容，也没有 header 回退。唯一例外是 `POST /api/doc-workspace/save/{filename}`：该路由豁免信封，裸 `{"content": ...}` 与信封两种格式均接受。
- 后端不保存用户选择；浏览器用 localStorage 的 `data-copilot-llm-config` 缓存模型配置列表和当前选择，并在每次请求中发送。
- 启动时从后端动态获取配置列表；若与浏览器缓存不一致，或选择的模型/Depth/Style 已无效，则回退默认值（第一个模型、第一个 Depth、`Default` Style）。
- GET/DELETE 没有请求体，不使用信封。
- Multipart 上传使用 `meta` 表单字段，目前仅 `/upload-txt/` 读取并用于 LLM 注释生成。

### AgentInput — 通用 Agent 请求

```json
{
  "question": "分析上个月销售趋势",
  "tables": ["orders", "products"],
  "selected_fields": {"orders": ["amount", "date"]},
  "selected_functions": ["exe_sql", "get_save_image_path"],
  "session_id": "xxx"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `question` | string | 是 | 用户问题 |
| `tables` | string[] | 否 | 限定查询的表 |
| `selected_fields` | object | 否 | 过滤后的字段字典 |
| `selected_functions` | string[] | 否 | 限定的函数列表 |
| `session_id` | string | 否 | 会话 ID |

**用于**: `POST /api/generate-and-execute/stream/`、`POST /api/plain-chat/stream/`、`POST /api/exe-sql/`

### ThinkInput

```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [
    {"role": "assistant", "type": "think", "content": {...}}
  ]
}
```

**用于**: `POST /api/think/stream/`

### ActInput

```json
{
  "question": "分析上个月销售趋势",
  "action": "explore_schema",
  "session_id": "xxx",
  "conversation_history": [...],
  "params": {"keyword": "sales"}
}
```

`action` 可选值: `explore_schema`, `explore_functions`, `generate_and_execute`, `ask_question`, `ask_choice`, `summary_and_pause`, `attempt_completion`, `generate_document`, `select_images`；以及按配置开关追加的 `explore_base_knowledge`（`enable_base_knowledge`）、`web_search`（`enable_web_search`）、`fetch_webpage`（`enable_fetch_url`）、`explore_mcp` / `exe_mcp`（`enable_mcp`）。

**用于**: `POST /api/act/stream/`

### ActionInput

```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [...]
}
```

**用于**: `POST /api/action/stream/`

### ObserveInput

```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [...]
}
```

**用于**: `POST /api/observe/stream/`

### CommentUpdate

```json
{
  "comment": "新的表注释"
}
```

**用于**: `PUT /api/comment-manage/{table_name}/table-comment`、`PUT /api/comment-manage/{table_name}/column/{column_name}/comment`

### KnowledgeEntry

```json
{
  "key": "数据库命名规范",
  "value": "表名使用小写蛇形命名"
}
```

**用于**: `POST /api/sys-knowledge/{resource}/`（所有 CRUD 资源）

### KnowledgeUpdate

```json
{
  "key": "新键名",
  "value": "新值"
}
```

两个字段可选，只更新提供的字段。

**用于**: `PUT /api/sys-knowledge/{resource}/{item_id}`

### BriefInfoUpdate

```json
{
  "value": "PostgreSQL"
}
```

**用于**: `PUT /api/sys-knowledge/brief-info/{attr}`

### DocumentInput

```json
{
  "conversation_history": [...],
  "session_id": "xxx"
}
```

**用于**: `POST /api/generate-document/stream/`、`POST /api/generate-document/stream/unified/`

### YamlOutlineInput

```json
{
  "conversation_history": [...],
  "session_id": "xxx",
  "user_prompt": "生成一份关于销售分析的报告"
}
```

**用于**: `POST /api/generate-document/generate-yaml-outline/`

### YamlDocumentInput

```json
{
  "conversation_history": [...],
  "yaml_outline": "title: ...\nsections: [...]",
  "session_id": "xxx",
  "section_index": null,
  "confirmed_sections": [],
  "yaml_base": "outline_xxx"
}
```

`yaml_outline` 为 YAML 文本字符串（字段类型 `str`，即上面 JSON 示例中的字符串值）；`section_index` 为 `null` 时生成全部章节。

**用于**: `POST /api/generate-document/stream/from-yaml/`

### FinalizeInput

```json
{
  "markdown_content": "# 报告\n...",
  "session_id": "xxx",
  "yaml_base": "outline_xxx",
  "conversation_history": [...]
}
```

**用于**: `POST /api/generate-document/finalize/`

---

## 5. 数据库日志表结构

> **`uid` 归属列**：启用鉴权（`enable_auth=true`）后，下列用户/会话日志表在 `session_id` 之后
> 均带一列 `uid VARCHAR(36)`，由请求级上下文（`utils/request_context.py`，中间件从
> token 解析）自动写入当前登录用户；匿名/游客与旧数据为 `NULL`。它既**记录主人**，也参与
> 会话/日志的可见性控制：会话列表、删除/恢复与 Web 历史**需登录**并按 `uid` 过滤（普通用户仅见
> 自己的）；按 `session_id` 读取单会话/文件时，登录用户仅能读自己的，游客仅能读 `uid=NULL`
> 的游客会话。详见 [`auth.md`](auth.md) §5 与 [`api.md`](api.md) §11。
>
> **`uid` 索引说明**：只有 `session_operation_log`、`observe_session_log` 在 `init.sql` /
> `docker/docker-init.sysdb.sql` 中建了 `idx_uid` 索引（会话列表、删除/恢复等按 `uid` 过滤的查询实际用到）。
> `report_generation_log`、`llm_log`、`web_access_log` 的 `uid` 列**未在这两个初始化脚本中建索引**
> ——仅当表由 SQLAlchemy 全新建表时，模型里的 `index=True` 才会生成索引，而 `main.py` 的
> `create_all` 对已存在的表是空操作；这三张表当前的查询也不按 `uid` 过滤（`llm_log` 按
> `created_at`/`session_id`，`report_generation_log` 按 `session_id`，`web_access_log` 列表虽支持按
> `uid` 过滤但走 `created_at` 倒序扫描）。

### session_operation_log — 操作日志

```sql
id            INT AUTO_INCREMENT PRIMARY KEY
session_id    VARCHAR(255)
uid           VARCHAR(36)    -- 所属用户uid（游客/旧数据为NULL）
api_endpoint  VARCHAR(255)
question      LONGTEXT       -- 用户问题
ans           LONGTEXT       -- 返回结果
code          LONGTEXT       -- 生成的代码
result_type   VARCHAR(50)    -- success / error
msg           VARCHAR(512)   -- 结果描述
prompt_length INT            -- prompt 长度（字符数，作为 token 的粗略估算）
created_at    DATETIME
```

### observe_session_log — 会话级观察日志

```sql
id                   INT AUTO_INCREMENT PRIMARY KEY
session_id           VARCHAR(255)
uid                  VARCHAR(36)      -- 所属用户uid（游客/旧数据为NULL）
question             LONGTEXT         -- 用户初始问题
status               VARCHAR(50)      -- 会话状态
conversation_history LONGTEXT         -- 完整历史（JSON 数组，含 blackboard）
trimmed_context      LONGTEXT         -- 裁剪后的普通上下文（JSON 数组，不含 blackboard）
deleted              TINYINT          -- 是否已软删除（1=已删除,0=未删除）；History 页面可恢复
created_at           DATETIME
updated_at           DATETIME
```

> `session_id` 上有唯一索引 `uniq_observe_session_id`（模型 / `init.sql` 均声明）：think/action/act/observe 各阶段按「INSERT，遇重复键则按归属 UPDATE」写入同一行，该唯一索引是并发去重的唯一保障。

### report_generation_log — 文档生成日志

```sql
id          INT AUTO_INCREMENT PRIMARY KEY
session_id  VARCHAR(255)
uid         VARCHAR(36)     -- 所属用户uid（游客/旧数据为NULL）
file_name   VARCHAR(512)    -- 生成的文件名
chat_history LONGTEXT       -- 输入的对话历史（JSON）
outline     LONGTEXT        -- 生成的大纲
full_text   LONGTEXT        -- 生成的完整文本
created_at  DATETIME
```

### llm_log — LLM 调用日志

每次 LLM 调用一行，由 `data_access/llm_log.py` 写入（开关 `enable_llm_log`）。覆盖 `call_llm`/流式 `call_llm_stream*`（think/action/act/observe/文档生成等全部走此层）以及沙箱内的 LLM 代理调用。该表同时是 **LLM token 限额**（`enable_llm_token_limit`）与**用户/游客 token 用量展示**的统计来源；`created_at` 建有索引 `ix_llm_log_created_at`（模型 `index=True`），用于滚动窗口 `SUM(total_tokens)` 查询。

```sql
id                INT AUTO_INCREMENT PRIMARY KEY
session_id        VARCHAR(255)  -- 会话ID（可能为空，来自请求体）
uid               VARCHAR(36)   -- 所属用户uid（游客/旧数据为NULL）
input             LONGTEXT      -- 输入消息 JSON 字符串；已去除 content 中的图片 image_url(base64)，保留含图片文件名的 text 片段
output            LONGTEXT      -- 输出文本
prompt_tokens     INT           -- prompt token 数
completion_tokens INT           -- completion token 数
total_tokens      INT           -- 总 token 数
reasoning_tokens  INT           -- reasoning token 数（如有）
first_token_ms    INT           -- 首字符响应延迟(ms)；非流式调用为 NULL
duration_ms       INT           -- 本次调用总耗时(ms)
created_at        DATETIME      -- 记录时间
```

### web_access_log — Web 搜索/抓取日志

每次 `web_search` / `fetch_webpage` action 调用一行，由 `data_access/web_access_log.py` 写入（开关 `enable_web_access_log`，默认开）。记录点在 `agent/act.py` 的 `_act_web_search` / `_act_fetch_webpage`，耗时用 `time.perf_counter()` 测量，`result` 为该次工具调用的**原始 JSON 字符串**。写入为 best-effort，异常只打印、不影响工具返回。

```sql
id           INT AUTO_INCREMENT PRIMARY KEY
session_id   VARCHAR(255)  -- 会话ID（可能为空）
uid          VARCHAR(36)   -- 所属用户uid（游客/旧数据为NULL）
access_type  VARCHAR(50)   -- 行为类型：web_search / fetch_webpage
query        LONGTEXT      -- 搜索关键词（web_search）
urls         LONGTEXT      -- 抓取的URL列表(JSON数组，fetch_webpage)
success      TINYINT(1)    -- 是否成功；fetch 全失败或顶层 error 记为 0，部分失败写 error 摘要
error        VARCHAR(1024) -- 失败原因
duration_ms  INT           -- 本次访问耗时(ms)
result       LONGTEXT      -- 工具返回的原始结果(JSON字符串)
created_at   DATETIME      -- 记录时间
```

### 系统库知识表

系统库另含 3 张键值对知识表：`base_knowledge`、`db_query_guide`、`guide`。其中 `base_knowledge` / `db_query_guide` 结构为 `id` INT 主键、`key` TEXT、`value` LONGTEXT；`guide` 为统一指南表（承载 code/think/doc/action/observe 各类指南），结构为 `id` INT 主键、`type` TEXT、`key` TEXT、`value` LONGTEXT（`init.sql` 与 `docker/docker-init.sysdb.sql` 均已包含这 3 张表）。

---

## 6. 依赖说明 `requirement.txt`

| 库 | 用途 |
|---|------|
| `fastapi` | HTTP 框架 |
| `uvicorn` | ASGI 服务器 |
| `pydantic` | 请求/响应模型校验 |
| `SQLAlchemy` + `PyMySQL` + `cryptography` | MySQL 数据库 ORM |
| `openai` | LLM API 调用 |
| `httpx` | HTTP 客户端（`front.py` 反向代理、文档图片下载、`fetch_webpage` 抓取；MCP 客户端使用标准库 `urllib.request`）|
| `pandas` | 数据处理 |
| `matplotlib` + `seaborn` | 图表绘制 |
| `Pillow` | 图片处理 |
| `PyPDF2` + `python-docx` | PDF/DOCX 文档解析 |
| `trafilatura` | 网页正文抽取（`fetch_webpage` 主内容提取，去除导航/页脚等噪声，依赖 lxml）|
| `ddgs` | DuckDuckGo 搜索 |
| `mcp` | MCP 官方 SDK（测试服务器用）|
| `PyYAML` | YAML 配置文件读取 |
| `numpy` | 数值计算（pandas / matplotlib 依赖）|
| `requests` | HTTP 请求 |
| `greenlet` | SQLAlchemy 运行依赖 |
| `PyJWT` | JWT 本地验签（`utils/auth.py` 校验 `Authorization: Bearer` 的 access token） |
| `python-multipart` | 文件上传 |
| `pygwalker` | 交互式可视化 |
| `markdown-pdf` | MD → PDF 转换 |
| `playwright` | 无头浏览器（供需要网页截图的自定义函数使用，需本机安装 Chrome）|
| `starlette` | FastAPI 底层 |

---

## 7. 前端构建配置

### `vue-front/package.json` scripts

| 命令 | 说明 |
|------|------|
| `npm run dev` | 启动 Vite 开发服务器，端口 5173，HMR 热更新 |
| `npm run build` | 构建生产包到 `dist/` |
| `npm run preview` | 本地预览构建后的 `dist/` |

### `vue-front/vite.config.js` 开发代理

| 前缀 | 代理目标 |
|------|----------|
| `/api` | `DEV_PROXY_TARGET`（`vue-front/.env` 中配置为 `http://127.0.0.1:8019`）|
| `/upload-csv` | 同上 |
| `/upload-txt` | 同上 |
| `/tmp_imgs` | 同上 |
| `/auth` | 同上（发给后端，由后端再透明转发给 authserver；前端不直连 authserver）|

路径别名: `@` → `./src`

---

## 8. `front.py` 轻量部署

替代 nginx 的开发/生产部署方案，详见 `front.py`。

**前置条件**：`front.py` 只提供静态文件与反向代理，后端必须另行启动；且必须先构建前端产物，否则 `vue-front/dist/` 不存在、页面返回 404：

```bash
# 1) 构建前端产物
cd vue-front && npm install && npm run build && cd ..

# 2) 启动后端（另开一个终端）
python main.py

# 3) 启动前端反代
python front.py
```

**配置**（直接修改 `front.py` 文件开头的常量，不读取环境变量）：

| 常量 | 默认 | 说明 |
|------|------|------|
| `BACKEND_URL` | `""` | 后端服务地址；留空则按 `config/config.yaml` 的 `server_host`/`server_port` 推导（`0.0.0.0`/`::`/空 host 按 `127.0.0.1` 处理，即默认配置下为 `http://127.0.0.1:8019`） |
| `FRONT_HOST` | `"0.0.0.0"` | 监听地址 |
| `FRONT_PORT` | `8020` | 监听端口 |
| `PROXY_TIMEOUT` | `600.0` | 反代到后端的超时秒数（含 SSE 流） |

> 文档下载链接由后端 `static_path` 生成。用 `front.py` 部署时应把 `config/config.yaml` 的 `static_path` 设为 `http://<本机地址>:<FRONT_PORT>/`（端口与 `front.py` 的 `FRONT_PORT` 一致），否则下载链接指向后端 8019 端口。

**功能**:
- 从 `vue-front/dist/` 提供静态文件
- 代理 `/api`、`/upload-csv`、`/upload-txt`、`/tmp_imgs`、`/auth/*` **全部**到后端（`BACKEND_URL`）；`/auth/*` 再由后端透明转发给 authserver
- SSE 流式响应透传：凡是路径含 `/stream/` 的都按流式转发；文档生成中不以 `/stream/` 结尾的流式路由（`generate-yaml-outline`、`finalize`）在 `front.py` 显式列出
- SPA fallback 到 `index.html`